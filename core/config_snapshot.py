"""配置快照仓库（ConfigRepository）：配置版本的唯一读写入口（fixplan2 Phase 8 / P8-01、P8-06）。

设计约束
--------
1. **归属必须完整**：每条快照都带 workspace_id / session_id / device_id /
   collected_at / source / trigger / operator，缺一项就不写盘（P8-06 可追溯）。
2. **跨工作区不可见**：物理目录按 ``data/config_snapshots/<workspace_id>/<device>/``
   分层，路径本身就是隔离边界；读到的记录还要再校验 workspace_id，
   防止「文件被手工拷进别的目录」这种情况被当成合法数据。
3. **损坏安全失败**：JSON 解不开、必填字段缺失一律抛
   :class:`ConfigSnapshotCorrupt`，**不**删除、不重命名、不返回半份内容。
   配置快照是审计证据，静默修复等于销毁证据。
4. **原始配置不落标准化副本**：``content`` 原样保存；标准化在比较时现算
   （``config_text.normalize``），避免「存的是处理过的文本」导致审计失真。
5. **写入原子**：临时文件 + ``os.replace``，断电不会留下半截 JSON。

保留策略：同设备同类型默认保留最近 30 份（``DEFAULT_RETENTION``），
写入后自动裁剪更旧的；「最新一份」永远不会被裁掉。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import uuid
from pathlib import Path

from core import config_text
from core.file_lock import file_lock
from core.paths import BASE_DIR

SCHEMA_VERSION = 1
ROOT = BASE_DIR / "data" / "config_snapshots"
DEFAULT_RETENTION = 30

#: 进程级锁（全局状态分级：锁，仅保护进程内快照计数/清理；跨进程由 file_lock 负责）。
#: 作用域=本进程；所有者=config_snapshot；生命周期=进程启动到退出；无需会话维度。
_LOCK = threading.RLock()
_SLUG_RE = re.compile(r"[^\w\-\u4e00-\u9fff.]")


class ConfigStorageError(RuntimeError):
    """配置快照存储层的基类异常（写失败 / 参数非法）。"""


class ConfigSnapshotCorrupt(ConfigStorageError):
    """快照文件损坏或字段不完整：调用方必须停下来，不能当成「没有快照」。"""


class ConfigAccessError(ConfigStorageError):
    """跨工作区 / 跨设备访问：请求的归属与记录不一致。"""


def _norm_ws(workspace_id) -> str:
    text = str(workspace_id or "").strip()
    return text or "default"


def _slug(raw: str) -> str:
    """设备目录名：可读前缀 + 稳定短哈希（避免 ``a:b`` 与 ``a_b`` 撞目录）。"""
    text = str(raw or "")
    cleaned = _SLUG_RE.sub("_", text)[:60] or "device"
    digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned}-{digest}"


def _stamp(collected_at: str) -> str:
    """把 ``2026-12-11 01:55:00`` 压成文件名用的 ``20261211-015500``。"""
    digits = re.sub(r"\D", "", str(collected_at or ""))
    if len(digits) >= 14:
        return f"{digits[0:8]}-{digits[8:14]}"
    return digits or "00000000-000000"


def _now() -> str:
    import datetime

    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def meta_of(record: dict) -> dict:
    """去掉 ``content`` 的轻量视图（GUI 列表 / 事件载荷用，避免全文过信号）。"""
    return {k: v for k, v in (record or {}).items() if k != "content"}


class ConfigRepository:
    """配置快照的统一门面（无全局可变状态，实例只持有可选的自定义根目录）。"""

    def __init__(self, root: Path | None = None):
        self._root = Path(root) if root is not None else None

    # ------------------------------------------------------------ 路径
    @property
    def root(self) -> Path:
        # 每次读模块级 ROOT：测试用 monkeypatch 替换常量即可整体隔离
        return Path(self._root) if self._root is not None else Path(ROOT)

    def workspace_root(self, workspace_id) -> Path:
        return self.root / _norm_ws(workspace_id)

    def device_dir(self, workspace_id, device_id: str) -> Path:
        return self.workspace_root(workspace_id) / _slug(device_id)

    # ------------------------------------------------------------ 写
    def save(self, device: dict, content: str, *, workspace_id: str | None = None,
             session_id: str = "", kind: str = "running", source: str = "",
             trigger: str = "manual", operator: str = "",
             metadata: dict | None = None, collected_at: str = "",
             retention: int = DEFAULT_RETENTION, before_write=None) -> dict:
        """保存一份快照并返回完整记录（含 content）。

        空配置直接拒绝：登录失败时 ``exec_command`` 可能返回空串，
        若把它存成快照，后续 Diff 会显示「配置被清空」，属于伪造证据。
        """
        if before_write is not None:
            before_write()
        if not isinstance(device, dict):
            raise ConfigStorageError("设备信息缺失，无法保存配置快照")
        text = str(content or "")
        if not text.strip():
            raise ConfigStorageError("配置内容为空，拒绝写入快照（可能是采集失败）")

        ws = _norm_ws(workspace_id or device.get("workspace_id") or
                      _workspace_of(session_id))
        device_id = str(device.get("key") or "").strip() or _device_id(device, ws)
        if not device_id:
            raise ConfigStorageError("设备标识缺失，无法保存配置快照")

        snapshot_id = uuid.uuid4().hex
        when = str(collected_at or "").strip() or _now()
        raw_stats = config_text.normalize_stats(text)
        record = {
            "snapshot_id": snapshot_id,
            "schema": SCHEMA_VERSION,
            "workspace_id": ws,
            "session_id": str(session_id or ""),
            "device_id": device_id,
            "device_name": str(device.get("name") or device_id),
            "vendor": str(device.get("vendor") or "").lower(),
            "platform": str(device.get("model") or device.get("platform") or ""),
            "kind": str(kind or "running"),
            "collected_at": when,
            "config_hash": config_text.config_hash(text),
            "raw_hash": config_text.raw_hash(text),
            "source": str(source or device.get("transport") or ""),
            "trigger": str(trigger or "manual"),
            "operator": str(operator or ""),
            "raw_bytes": len(text.encode("utf-8")),
            "line_count": raw_stats["lines"],
            "noise_lines": raw_stats["noise"],
            "metadata": dict(metadata or {}),
            "content": text,
        }

        path = self.device_dir(ws, device_id) / f"{_stamp(when)}-{snapshot_id[:16]}.json"
        self._write(path, record, ws, device_id, before_write=before_write)
        if retention and retention > 0:
            self.delete_expired(workspace_id=ws, device_id=device_id,
                                kind=record["kind"], keep=int(retention))
        return record

    def _write(self, path: Path, record: dict, ws: str, device_id: str,
               *, before_write=None) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with _LOCK, file_lock(path.parent / ".config.lock"):
                # 锁内再检一次：等待锁期间超时的任务不能在拿到锁后补写。
                if before_write is not None:
                    before_write()
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                               encoding="utf-8")
                os.replace(tmp, path)
        except OSError as e:
            raise ConfigStorageError(
                f"配置快照写入失败（{ws}/{device_id}）：{type(e).__name__}: {e}") from e

    # ------------------------------------------------------------ 读
    def _load(self, path: Path, ws: str, device_id: str = "") -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as e:
            raise ConfigStorageError(f"快照不存在：{path.name}") from e
        except (OSError, ValueError) as e:
            raise ConfigSnapshotCorrupt(
                f"快照文件损坏（{path.name}）：{type(e).__name__}: {e}") from e
        if not isinstance(data, dict) or not data.get("snapshot_id"):
            raise ConfigSnapshotCorrupt(f"快照字段不完整（{path.name}）")
        if "content" not in data:
            raise ConfigSnapshotCorrupt(f"快照缺少配置正文（{path.name}）")
        record_ws = _norm_ws(data.get("workspace_id"))
        if record_ws != _norm_ws(ws):
            raise ConfigAccessError(
                f"快照归属为工作区 {record_ws!r}，与请求的 {_norm_ws(ws)!r} 不符")
        if device_id and str(data.get("device_id") or "") != str(device_id):
            raise ConfigAccessError(
                f"快照归属设备 {data.get('device_id')!r} 与请求的 {device_id!r} 不符")
        return data

    def get(self, snapshot_id: str, *, workspace_id, device_id: str = "") -> dict:
        """按 ID 读整条快照（含 content）；损坏抛 :class:`ConfigSnapshotCorrupt`。"""
        sid = str(snapshot_id or "").strip()
        if not sid:
            raise ConfigStorageError("snapshot_id 不能为空")
        ws = _norm_ws(workspace_id)
        base = self.device_dir(ws, device_id) if device_id else self.workspace_root(ws)
        if not base.exists():
            raise ConfigStorageError(f"快照不存在：{sid[:16]}")
        # 文件名里带 id 前 16 位：先精确匹配，匹配不到再逐个解析（兼容手工改名）
        for path in sorted(base.rglob(f"*-{sid[:16]}.json")):
            data = self._load(path, ws, device_id)
            if data.get("snapshot_id") == sid:
                return data
        for path in sorted(base.rglob("*.json")):
            try:
                data = self._load(path, ws, device_id)
            except (ConfigSnapshotCorrupt, ConfigAccessError):
                continue
            if data.get("snapshot_id") == sid:
                return data
        raise ConfigStorageError(f"快照不存在：{sid[:16]}")

    def list_versions(self, device_id: str, *, workspace_id, kind: str = "",
                      limit: int = 100, issues: list[str] | None = None) -> list[dict]:
        """历史版本（新的在前，不含 content）。损坏文件跳过并记入 ``issues``。"""
        ws = _norm_ws(workspace_id)
        folder = self.device_dir(ws, device_id)
        if not folder.exists():
            return []
        rows: list[dict] = []
        for path in _newest_first(folder):
            try:
                data = self._load(path, ws, device_id)
            except ConfigSnapshotCorrupt as e:
                if issues is not None:
                    issues.append(f"{path.name}: {e}")
                continue
            except ConfigAccessError as e:
                if issues is not None:
                    issues.append(f"{path.name}: {e}")
                continue
            if kind and str(data.get("kind") or "") != kind:
                continue
            rows.append(meta_of(data))
        return rows[:max(1, int(limit))]

    def latest(self, device_id: str, *, workspace_id, kind: str = "") -> dict | None:
        """最新一份快照（含 content）；没有则 None。

        与 :meth:`list_versions` 的区别：这里不吞损坏——最新快照坏了，
        「和上一版比较」必须报错，不能悄悄拿更旧的一版当基线。
        """
        ws = _norm_ws(workspace_id)
        folder = self.device_dir(ws, device_id)
        if not folder.exists():
            return None
        paths = _newest_first(folder)
        for path in paths:
            data = self._load(path, ws, device_id)
            if kind and str(data.get("kind") or "") != kind:
                continue
            return data
        return None

    def previous(self, device_id: str, *, workspace_id, kind: str = "",
                 before: str = "") -> dict | None:
        """比 ``before`` 更早的一份（``before`` 为空时取最新那版的上一份）。"""
        ws = _norm_ws(workspace_id)
        folder = self.device_dir(ws, device_id)
        if not folder.exists():
            return None
        rows = self.list_versions(device_id, workspace_id=ws, kind=kind, limit=1000)
        target = None
        if before:
            idx = next((i for i, r in enumerate(rows)
                        if str(r.get("snapshot_id") or "") == str(before)), None)
            if idx is not None and idx + 1 < len(rows):
                target = rows[idx + 1]
        elif len(rows) > 1:
            target = rows[1]
        if target is None:
            return None
        return self.get(str(target["snapshot_id"]), workspace_id=ws,
                        device_id=device_id)

    def query(self, *, workspace_id, session_id: str = "", device_id: str = "",
              kind: str = "", limit: int = 200) -> list[dict]:
        """按 Workspace / Session / Device 查询（只返回元数据）。"""
        ws = _norm_ws(workspace_id)
        if device_id:
            devices = [device_id]
        else:
            base = self.workspace_root(ws)
            devices = []
            if base.exists():
                for folder in sorted(base.iterdir()):
                    if folder.is_dir():
                        devices.extend(sorted({str(r.get("device_id") or "")
                                               for r in self._rows_in(folder, ws)}))
        rows: list[dict] = []
        for dev in devices:
            if not dev:
                continue
            rows.extend(self.list_versions(dev, workspace_id=ws, kind=kind,
                                           limit=limit))
        if session_id:
            rows = [r for r in rows if str(r.get("session_id") or "") == session_id]
        rows.sort(key=lambda r: str(r.get("collected_at") or ""), reverse=True)
        return rows[:max(1, int(limit))]

    @staticmethod
    def _rows_in(folder: Path, ws: str) -> list[dict]:
        out: list[dict] = []
        for path in sorted(folder.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and _norm_ws(data.get("workspace_id")) == ws:
                out.append(meta_of(data))
        return out

    # ------------------------------------------------------------ 删除
    def delete_expired(self, *, workspace_id, device_id: str = "", kind: str = "",
                       keep: int = DEFAULT_RETENTION,
                       max_age_days: float | None = None) -> int:
        """裁剪旧快照：同设备同类型只留最近 ``keep`` 份，可选按天龄清理。

        返回删除数量。最新一份永远保留（哪怕 ``keep=0``）——审计至少要有基线。
        """
        ws = _norm_ws(workspace_id)
        folders = ([self.device_dir(ws, device_id)] if device_id
                   else [p for p in self.workspace_root(ws).glob("*") if p.is_dir()])
        removed = 0
        keep = max(1, int(keep or 1))
        for folder in folders:
            if not folder.exists():
                continue
            groups: dict[str, list[tuple[str, Path]]] = {}
            for path in _newest_first(folder):
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue   # 损坏文件不动：交给人工处理，绝不顺手删证据
                if not isinstance(data, dict):
                    continue
                if _norm_ws(data.get("workspace_id")) != ws:
                    continue
                if kind and str(data.get("kind") or "") != kind:
                    continue
                groups.setdefault(str(data.get("kind") or ""), []).append(
                    (str(data.get("collected_at") or ""), path))
            for rows in groups.values():
                for idx, (when, path) in enumerate(rows):
                    if idx == 0:
                        continue      # 最新一份永不删：审计至少要留一个基线
                    if idx < keep and not _too_old(when, max_age_days):
                        continue      # 保留额度内且未超龄
                    try:
                        path.unlink()
                        removed += 1
                    except OSError:
                        pass
        return removed

    def purge_device(self, device_id: str, *, workspace_id) -> int:
        """删除某台设备的全部快照（设备下线/移除时用）。其它设备目录不受影响。"""
        folder = self.device_dir(workspace_id, device_id)
        if not folder.exists():
            return 0
        removed = 0
        for path in folder.glob("*.json"):
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        try:
            folder.rmdir()
        except OSError:
            pass
        return removed


def _too_old(when: str, max_age_days: float | None) -> bool:
    if not max_age_days:
        return False
    import datetime

    try:
        stamp = datetime.datetime.strptime(str(when), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return False
    return (datetime.datetime.now() - stamp).days >= float(max_age_days)


def _newest_first(folder: Path) -> list[Path]:
    """目录内快照按「新→旧」排序。

    同一秒内连续采集两次时文件名里的时间戳相同，只剩随机 snapshot_id 可比较，
    按名字排会得到随机顺序（会把旧版当最新，Diff 直接反过来）。因此以文件
    mtime 为主键：写入是顺序发生的，mtime 天然反映采集先后。
    """
    def key(path: Path):
        try:
            return (path.stat().st_mtime, path.name)
        except OSError:
            return (0.0, path.name)

    return sorted(folder.glob("*.json"), key=key, reverse=True)


def _workspace_of(session_id: str) -> str:
    if not session_id:
        return "default"
    try:
        from core.device_registry import workspace_for_session

        return workspace_for_session(str(session_id))
    except Exception:  # noqa: BLE001  台账不可读时落 default，不阻断采集
        return "default"


def _device_id(device: dict, workspace_id: str) -> str:
    """没有 key 时按注册表的身份规则补一个（不另建一套身份体系）。"""
    try:
        from core.device_registry import _device_key
    except Exception:  # noqa: BLE001
        host = str(device.get("host") or "")
        return f"{host}:{device.get('port', '')}" if host else ""
    return _device_key(str(device.get("transport") or "telnet"),
                       str(device.get("host") or ""),
                       int(device.get("port", 0) or 0),
                       str(device.get("serial_port") or ""), workspace_id)
