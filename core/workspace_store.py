"""工作区（Workspace）组织层：把会话按「企业网络 A / 实验环境 B」分组。

设计边界（重要）：
- 工作区只是**逻辑分组**，只存 sid 列表，不改 `session/<sid>/skill/` 的物理布局。
  MCP 子进程、设备手册、历史归档全部仍按 sid 定位，切工作区不需要重连或迁移文件。
- 会话本体仍由 ``gui/store.SessionStore`` 管（data/sessions.json）；本模块只管
  「哪个工作区含哪些 sid」，两侧通过 sid 关联，删除会话后自动清理悬空引用。
- 未显式分组的会话一律落在 ``default``（默认工作区），因此旧数据无需迁移：
  首次启动时它们自然出现在「默认工作区」下。

Phase 1 数据完整性（fixplan1）：
- 磁盘格式版本 2（新增 ``active_workspace_id``），v1 自动迁移；
- Workspace ID / Session ID 白名单校验与重复检测；异常字段类型不再是
  ``list("s1")`` 这种逐字符拆分，而是尽力抢救成合法值；
- 进程内 RLock + 跨进程文件锁；「读磁盘 → 改内存 → 写磁盘」在同一事务内完成；
- 同目录唯一 tmp + fsync + ``os.replace`` 原子写；写失败抛
  ``WorkspaceStorageError``，**不再静默吞掉**；
- 坏 JSON / 结构损坏留档 ``.bad-*``，可抢救字段照常加载，修复明细记入
  ``last_repair``，下一次保存时以 v2 规范化落盘。
"""
from __future__ import annotations

import contextlib
import copy
import datetime
import json
import os
import re
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.paths import BASE_DIR

STORE_FILE = BASE_DIR / "data" / "workspaces.json"
DEFAULT_ID = "default"
DEFAULT_NAME = "默认工作区"
FORMAT_VERSION = 2
_LEGACY_VERSION = 1

# sid 与 session_skills.safe_name() 的目录名白名单保持一致（含中文）。
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_SID_RE = re.compile(r"^[\w\-\u4e00-\u9fff.]{1,80}$")
_RESERVED = ({"con", "prn", "aux", "nul"}
             | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)})

# 进程级锁：同一进程内多个 WorkspaceStore 实例可能指向同一文件，
# 只靠实例锁挡不住；文件锁再负责跨进程互斥。
_PROCESS_LOCK = threading.RLock()


class WorkspaceStorageError(OSError):
    """工作区元数据读写失败。调用方必须显式处理，不允许静默吞掉。"""


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")


def _clean_name(name, what: str = "工作区名称") -> str:
    if not isinstance(name, str):
        return ""
    s = " ".join(name.split())
    if not s or len(s) > 80:
        return ""
    return s


def is_valid_sid(sid) -> bool:
    """会话标识白名单校验：拒绝路径分隔符、点开头与 Windows 保留名。"""
    if not isinstance(sid, str):
        return False
    s = sid.strip()
    return (bool(_SID_RE.match(s)) and not s.startswith(".")
            and s.lower() not in _RESERVED)


def _clean_sid(sid) -> str:
    return sid.strip() if is_valid_sid(sid) else ""


def _normalize_sids(value, repairs: list[str], label: str) -> list[str]:
    """把任意 JSON 字段规整成合法 sid 列表（重复只留第一次）。"""
    if value is None:
        return []
    if isinstance(value, str):
        sid = _clean_sid(value)
        if sid:
            repairs.append(f"{label}: sessions 被写成字符串，按单个 sid「{sid}」抢救")
        elif value.strip():
            repairs.append(f"{label}: sessions 字符串「{value.strip()}」非法，已丢弃")
        return [sid] if sid else []
    if not isinstance(value, list):
        repairs.append(f"{label}: sessions 类型是 {type(value).__name__}，已丢弃")
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str):
            sid = _clean_sid(item)
            if sid:
                out.append(sid)
            elif item.strip():
                repairs.append(f"{label}: 非法 sid「{item.strip()}」已丢弃")
        else:
            repairs.append(f"{label}: 非字符串 sid（{type(item).__name__}）已丢弃")
    return list(dict.fromkeys(out))


@dataclass
class Workspace:
    """一个工作区：名字 + 有序的会话 sid 列表。"""

    id: str
    name: str
    sessions: list[str] = field(default_factory=list)
    created: str = field(default_factory=_now)
    updated: str = field(default_factory=_now)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name,
            "sessions": list(self.sessions),
            "created": self.created, "created_at": self.created,
            "updated": self.updated, "updated_at": self.updated,
        }

    @classmethod
    def from_dict(cls, data: dict, repairs: list[str] | None = None,
                  label: str = "工作区") -> "Workspace":
        """从一个 dict 构造；字段类型错误尽力抢救，不抛异常。"""
        repairs = repairs if repairs is not None else []
        raw_id = data.get("id", data.get("workspace_id"))
        wid = raw_id if isinstance(raw_id, str) and _ID_RE.match(raw_id) else ""
        name = _clean_name(data.get("name", data.get("title"))) or "未命名工作区"
        created = data.get("created", data.get("created_at"))
        updated = data.get("updated", data.get("updated_at"))
        return cls(
            id=wid,
            name=name,
            sessions=_normalize_sids(data.get("sessions"), repairs, label),
            created=created if isinstance(created, str) and created else _now(),
            updated=updated if isinstance(updated, str) and updated else (
                created if isinstance(created, str) and created else _now()),
        )


class WorkspaceStore:
    """工作区集合的读写（量小，整体读写即可，但全程加锁）。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else STORE_FILE
        self.workspaces: list[Workspace] = []
        self.active_workspace_id: str = DEFAULT_ID
        self.version: int = FORMAT_VERSION
        self.last_repair: list[str] = []
        self.load()

    # -------------------------------------------------- 并发与落盘
    @contextlib.contextmanager
    def _exclusive(self):
        """进程内 RLock + 跨进程文件锁（Windows msvcrt / POSIX fcntl）。"""
        with _PROCESS_LOCK:
            lock_path = self.path.with_name(self.path.name + ".lock")
            try:
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                with open(lock_path, "a+b") as fh:
                    fh.seek(0, os.SEEK_END)
                    if fh.tell() == 0:       # msvcrt 不能锁零字节文件
                        fh.write(b"\0")
                        fh.flush()
                    fh.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        deadline = time.monotonic() + 5.0
                        while True:
                            try:
                                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                                break
                            except OSError:
                                if time.monotonic() >= deadline:
                                    raise WorkspaceStorageError(
                                        "工作区文件锁被其他进程占用（5 秒超时）")
                                time.sleep(0.02)
                        try:
                            yield
                        finally:
                            try:
                                fh.seek(0)
                                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                            except OSError:
                                pass
                    else:
                        import fcntl
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                        try:
                            yield
                        finally:
                            try:
                                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                            except OSError:
                                pass
            except WorkspaceStorageError:
                raise
            except OSError as exc:
                raise WorkspaceStorageError(f"无法获取工作区文件锁: {exc}") from exc

    @contextlib.contextmanager
    def _transaction(self):
        """读磁盘 → 改内存 → 写磁盘，全程持锁；失败回滚内存快照。"""
        with self._exclusive():
            snapshot = (copy.deepcopy(self.workspaces), self.active_workspace_id)
            self._load_unlocked(preserve=True)   # 多实例并发时以磁盘最新数据为准
            try:
                yield
                self._write_unlocked()
            except BaseException:
                self._restore(snapshot)
                raise

    def _restore(self, snapshot) -> None:
        """把内存回滚到事务前状态；保留对象身份的字段也一并回填。"""
        old_ws, old_active = snapshot
        old_by_id = {w.id: w for w in old_ws}
        for current in self.workspaces:
            old = old_by_id.get(current.id)
            if old is not None:
                current.name = old.name
                current.sessions = list(old.sessions)
                current.created = old.created
                current.updated = old.updated
        self.workspaces = old_ws
        self.active_workspace_id = old_active

    def _write_unlocked(self) -> None:
        """调用方必须已持有 _exclusive()。写失败抛错，绝不 pass。"""
        payload = {
            "version": FORMAT_VERSION,
            "saved_at": _now(),
            "active_workspace_id": self.active_workspace_id,
            "workspaces": [w.to_dict() for w in self.workspaces],
        }
        tmp = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
            self.version = FORMAT_VERSION
            # 目录项也同步；Windows 上打不开目录句柄属正常，忽略即可。
            try:
                dirfd = os.open(str(self.path.parent), os.O_RDONLY)
                try:
                    os.fsync(dirfd)
                finally:
                    os.close(dirfd)
            except OSError:
                pass
        except (OSError, TypeError, ValueError) as exc:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise WorkspaceStorageError(f"工作区数据写入失败: {exc}") from exc

    def save(self) -> None:
        """显式保存；失败抛 WorkspaceStorageError（调用方负责提示用户）。"""
        with self._exclusive():
            self._write_unlocked()

    # -------------------------------------------------- 读写与修复
    def load(self) -> list[Workspace]:
        with self._exclusive():
            self._load_unlocked()
        return self.workspaces

    def _load_unlocked(self, preserve: bool = False) -> None:
        """读盘并规范化。preserve=True 时按 id 就地更新，保留外部持有的对象引用。"""
        repairs: list[str] = []
        data = None
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                repairs.append(f"JSON 解析失败（{type(exc).__name__}），坏文件已留档")
                self._backup_bad(repairs)
                data = None

        workspaces: list[Workspace] = []
        active = DEFAULT_ID
        if isinstance(data, dict):
            raw_version = data.get("version", _LEGACY_VERSION)
            if isinstance(raw_version, bool) or not isinstance(raw_version, int):
                repairs.append("version 字段类型错误，按旧版 v1 处理")
                raw_version = _LEGACY_VERSION
            if raw_version != FORMAT_VERSION:
                repairs.append(f"数据版本 {raw_version} → {FORMAT_VERSION} 自动迁移")
            if raw_version < 1 or raw_version > FORMAT_VERSION:
                repairs.append(f"未知数据版本 {raw_version}，尽力抢救现有字段")
                self._backup_bad(repairs)

            raw_items = data.get("workspaces", [])
            if isinstance(raw_items, str):
                repairs.append("workspaces 被写成字符串，拒绝逐字符拆分，已视为空列表")
                self._backup_bad(repairs)
                raw_items = []
            elif not isinstance(raw_items, list):
                repairs.append(f"workspaces 类型是 {type(raw_items).__name__}，已视为空列表")
                self._backup_bad(repairs)
                raw_items = []

            seen_ids: set[str] = set()
            seen_sids: set[str] = set()
            for idx, item in enumerate(raw_items):
                if not isinstance(item, dict):
                    repairs.append(f"workspaces[{idx}] 不是对象，已跳过")
                    continue
                ws = Workspace.from_dict(item, repairs, label=f"workspaces[{idx}]")
                if not ws.id:
                    ws.id = self._new_id(seen_ids)
                    repairs.append(f"workspaces[{idx}] 缺少合法 id，已重生成 {ws.id}")
                elif ws.id in seen_ids:
                    old_id = ws.id
                    ws.id = self._new_id(seen_ids)
                    repairs.append(f"重复工作区 id「{old_id}」，第二个已改为 {ws.id}")
                seen_ids.add(ws.id)

                kept: list[str] = []
                for sid in ws.sessions:
                    if sid in seen_sids:
                        repairs.append(f"会话「{sid}」重复归属，仅保留首次出现的工作区")
                        continue
                    seen_sids.add(sid)
                    kept.append(sid)
                ws.sessions = kept
                workspaces.append(ws)

            raw_active = data.get("active_workspace_id")
            if isinstance(raw_active, str) and raw_active in seen_ids:
                active = raw_active
        elif data is not None:
            repairs.append("根节点不是对象，坏文件已留档")
            self._backup_bad(repairs)

        if preserve and self.workspaces:
            old_by_id = {w.id: w for w in self.workspaces}
            merged: list[Workspace] = []
            for ws in workspaces:
                old = old_by_id.get(ws.id)
                if old is None:
                    merged.append(ws)
                else:
                    old.name = ws.name
                    old.sessions = ws.sessions
                    old.created = ws.created
                    old.updated = ws.updated
                    merged.append(old)
            workspaces = merged
        self.workspaces = workspaces
        self._ensure_default()
        valid_ids = {w.id for w in self.workspaces}
        self.active_workspace_id = active if active in valid_ids else DEFAULT_ID
        self.version = FORMAT_VERSION
        self.last_repair = repairs

    def _backup_bad(self, repairs: list[str] | None = None) -> None:
        """坏文件留档，不静默清空用户的工作区分组。"""
        if not self.path.exists():
            return
        backup = self.path.with_name(
            f"{self.path.stem}.bad-{_stamp()}{self.path.suffix or '.json'}")
        try:
            self.path.replace(backup)
        except OSError as exc:
            if repairs is not None:
                repairs.append(f"坏文件留档失败: {exc}")

    def _ensure_default(self) -> None:
        default = next((w for w in self.workspaces if w.id == DEFAULT_ID), None)
        if default is None:
            self.workspaces.insert(0, Workspace(id=DEFAULT_ID, name=DEFAULT_NAME))
        else:
            default.name = DEFAULT_NAME          # 默认工作区不允许改名
            self.workspaces.remove(default)
            self.workspaces.insert(0, default)

    def _new_id(self, used: set[str] | None = None) -> str:
        used = used if used is not None else {w.id for w in self.workspaces}
        for _ in range(20):
            candidate = uuid.uuid4().hex[:8]
            if candidate != DEFAULT_ID and candidate not in used:
                return candidate
        # uuid4 被固定钉住时（测试/极端情况）也不能生成重复 id
        while True:
            candidate = f"ws_{secrets.token_hex(8)}"
            if candidate not in used:
                return candidate

    # -------------------------------------------------- 查询
    def get(self, ws_id: str) -> Workspace | None:
        return next((w for w in self.workspaces if w.id == ws_id), None)

    def all(self) -> list[Workspace]:
        return list(self.workspaces)

    def workspace_of(self, sid: str) -> str:
        """会话所属工作区 id；未分组/非法/不存在都返回 default（旧数据零迁移）。"""
        sid = _clean_sid(sid)
        if not sid:
            return DEFAULT_ID
        for w in self.workspaces:
            if sid in w.sessions:
                return w.id
        return DEFAULT_ID

    def sessions_of(self, ws_id: str) -> list[str]:
        w = self.get(ws_id)
        return list(w.sessions) if w else []

    # -------------------------------------------------- 增删改
    def create(self, name: str, sessions: list[str] | None = None) -> Workspace | None:
        """新建工作区；重名/空名返回 None（界面据此提示，不产生两个同名分组）。"""
        name = _clean_name(name)
        if not name:
            return None
        repairs: list[str] = []
        sids = _normalize_sids(sessions, repairs, "create.sessions")
        with self._transaction():
            if any(w.name == name for w in self.workspaces):
                return None
            ws = Workspace(
                id=self._new_id({w.id for w in self.workspaces}),
                name=name, sessions=sids,
            )
            self.workspaces.append(ws)
            self._detach(ws.id, sids)        # 一个会话只能属于一个工作区
        self.last_repair.extend(repairs)
        return ws

    def rename(self, ws_id: str, name: str) -> bool:
        name = _clean_name(name)
        if not name or ws_id == DEFAULT_ID:
            return False
        with self._transaction():
            ws = self.get(ws_id)
            if ws is None or any(w.name == name and w.id != ws_id
                                 for w in self.workspaces):
                return False
            ws.name = name
            ws.updated = _now()
        return True

    def delete(self, ws_id: str) -> bool:
        """删除工作区，里面的会话**回到默认工作区**，绝不连带删会话。"""
        if ws_id == DEFAULT_ID:
            return False
        with self._transaction():
            ws = self.get(ws_id)
            if ws is None:
                return False
            default = self.get(DEFAULT_ID)
            if default is not None:
                for sid in ws.sessions:
                    if sid not in default.sessions:
                        default.sessions.append(sid)
                default.updated = _now()
            self.workspaces = [w for w in self.workspaces if w.id != ws_id]
            if self.active_workspace_id == ws_id:
                self.active_workspace_id = DEFAULT_ID
        return True

    def move_session(self, sid: str, ws_id: str) -> bool:
        """把会话移到目标工作区（自动从原工作区摘除）。"""
        sid = _clean_sid(sid)
        if not sid:
            return False
        with self._transaction():
            target = self.get(ws_id)
            if target is None:
                return False
            if sid not in target.sessions:
                target.sessions.append(sid)
                self._detach(ws_id, [sid])
                target.updated = _now()
        return True

    def remove_session(self, sid: str) -> None:
        """会话本体被删除时调用：清掉所有工作区里的悬空引用。"""
        sid = _clean_sid(sid)
        if not sid:
            return
        with self._transaction():
            for w in self.workspaces:
                if sid in w.sessions:
                    w.sessions = [s for s in w.sessions if s != sid]
                    w.updated = _now()

    def adopt(self, sids: list[str]) -> int:
        """把尚未归属任何工作区的会话认领到默认工作区（旧数据零迁移）。"""
        repairs: list[str] = []
        sids = _normalize_sids(sids, repairs, "adopt")
        with self._transaction():
            known = {s for w in self.workspaces for s in w.sessions}
            default = self.get(DEFAULT_ID)
            if default is None:
                added = 0
            else:
                added = 0
                for sid in sids:
                    if sid not in known:
                        default.sessions.append(sid)
                        known.add(sid)
                        added += 1
                if added:
                    default.updated = _now()
        self.last_repair.extend(repairs)
        return added

    def prune(self, valid_sids: list[str]) -> int:
        """清理不存在的 sid（会话被外部删除/JSON 被手工改过时用）。"""
        repairs: list[str] = []
        valid = set(_normalize_sids(valid_sids, repairs, "prune"))
        with self._transaction():
            removed = 0
            for w in self.workspaces:
                kept = [s for s in w.sessions if s in valid]
                removed += len(w.sessions) - len(kept)
                if len(kept) != len(w.sessions):
                    w.sessions = kept
                    w.updated = _now()
        self.last_repair.extend(repairs)
        return removed

    def set_active(self, ws_id: str) -> bool:
        """设置当前工作区并持久化（Phase 1 起 active_workspace_id 入盘）。"""
        if not isinstance(ws_id, str):
            return False
        if (ws_id == self.active_workspace_id
                and (ws_id == DEFAULT_ID or self.get(ws_id) is not None)):
            return True
        with self._transaction():
            if ws_id != DEFAULT_ID and self.get(ws_id) is None:
                return False
            self.active_workspace_id = ws_id
        return True

    def _detach(self, keep_id: str, sids: list[str]) -> None:
        wanted = set(sids)
        for w in self.workspaces:
            if w.id != keep_id and any(s in wanted for s in w.sessions):
                w.sessions = [s for s in w.sessions if s not in wanted]
                w.updated = _now()
