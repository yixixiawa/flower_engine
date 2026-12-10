"""拓扑快照历史（fixplan2 Phase 10 / P10-04 的支撑）。

「变更前后比较」需要一份**变更前**的快照，而快照文件只有最新一份（覆盖写）。
本模块把每次参与分析的快照按内容指纹归档到会话目录：

    session/<sid>/topology_history/<时间戳>-<指纹前8位>.json

三个约束：

1. **只在本会话内**：归档目录在 ``session/<sid>/`` 下，删会话即随之清理，
   跨会话读不到（P10 测试第 6、7 条）。
2. **去重**：内容指纹相同的快照不重复归档——巡检跑十次没改拓扑，不该留十份。
3. **原有 ``_meta`` 不动**：归档是原样复制，读回来仍能过归属校验；
   额外写 ``_archive`` 段记录归档时间，不覆盖 ``_meta``。
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path

#: 每个会话保留的归档份数（超出删最旧）
KEEP = 12

ARCHIVE_KEY = "_archive"


def archive_dir(session: str) -> Path:
    from core.session_skills import session_dir

    return session_dir(session) / "topology_history"


def fingerprint(data: dict) -> str:
    """快照内容指纹：只看「拓扑事实」字段，忽略时间戳与说明文字。"""
    payload = {
        "devices": data.get("devices") or [],
        "links": sorted(
            ({"a": l.get("a_device"), "b": l.get("b_device"),
              "a_if": l.get("a_interface"), "b_if": l.get("b_interface")}
             for l in (data.get("links") or []) if isinstance(l, dict)),
            key=lambda x: (str(x["a"]), str(x["b"]), str(x["a_if"]), str(x["b_if"]))),
        "parents": data.get("parents") or {},
        "roles": data.get("roles") or {},
    }
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def _paths(session: str) -> list[Path]:
    d = archive_dir(session)
    if not d.exists():
        return []
    return sorted((p for p in d.glob("*.json") if p.is_file()),
                  key=lambda p: p.name, reverse=True)


def versions(session: str) -> list[dict]:
    """归档列表（新→旧），只回元信息，不读全文。"""
    out: list[dict] = []
    for path in _paths(session):
        try:
            stat = path.stat()
        except OSError:
            continue
        out.append({
            "name": path.name,
            "path": str(path),
            "archived_at": datetime.datetime.fromtimestamp(stat.st_mtime).strftime(
                "%Y-%m-%d %H:%M:%S"),
            "size": stat.st_size,
            "fingerprint": path.stem.split("-")[-1],
        })
    return out


def archive(data: dict, session: str) -> Path | None:
    """把快照归档一份；与最新归档指纹相同时跳过（返回 None）。"""
    if not session:
        return None
    fp = fingerprint(data)
    existing = _paths(session)
    if existing and existing[0].stem.endswith(fp[:8]):
        return None
    d = archive_dir(session)
    try:
        d.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        path = d / f"{stamp}-{fp[:8]}.json"
        payload = dict(data)
        payload[ARCHIVE_KEY] = {
            "archived_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "fingerprint": fp,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return None
    _prune(session)
    return path


def latest(session: str) -> tuple[Path | None, dict | None]:
    """最新一份归档；没有则返回 ``(None, None)``。"""
    for path in _paths(session):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return path, data
    return None, None


def purge(session: str) -> int:
    """删除本会话的全部归档（删会话时调用）。返回删除文件数。"""
    removed = 0
    for path in _paths(session):
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    d = archive_dir(session)
    try:
        if d.exists() and not any(d.iterdir()):
            d.rmdir()
    except OSError:
        pass
    return removed


def _prune(session: str) -> None:
    paths = _paths(session)
    for path in paths[KEEP:]:
        try:
            path.unlink()
        except OSError:
            continue
