"""工作区（Workspace）组织层：把会话按「企业网络 A / 实验环境 B」分组。

设计边界（重要）：
- 工作区只是**逻辑分组**，只存 sid 列表，不改 `session/<sid>/skill/` 的物理布局。
  MCP 子进程、设备手册、历史归档全部仍按 sid 定位，切工作区不需要重连或迁移文件。
- 会话本体仍由 ``gui/store.SessionStore`` 管（data/sessions.json）；本模块只管
  「哪个工作区含哪些 sid」，两侧通过 sid 关联，删除会话后自动清理悬空引用。
- 未显式分组的会话一律落在 ``default``（默认工作区），因此旧数据无需迁移：
  首次启动时它们自然出现在「默认工作区」下。

存储位置：``<BASE_DIR>/data/workspaces.json``，整体读写 + 原子替换（tmp + os.replace），
坏文件备份成 .bad-* 而不是静默清空（与 core/user_config.py 的约定一致）。
"""
from __future__ import annotations

import datetime
import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.paths import BASE_DIR

STORE_FILE = BASE_DIR / "data" / "workspaces.json"
DEFAULT_ID = "default"
DEFAULT_NAME = "默认工作区"


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _clean_name(name: str) -> str:
    return " ".join(str(name or "").split())


@dataclass
class Workspace:
    """一个工作区：名字 + 有序的会话 sid 列表。"""

    id: str
    name: str
    sessions: list[str] = field(default_factory=list)
    created: str = field(default_factory=_now)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name,
                "sessions": list(self.sessions), "created": self.created}

    @classmethod
    def from_dict(cls, data: dict) -> "Workspace":
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:8]),
            name=_clean_name(data.get("name")) or "未命名工作区",
            sessions=list(dict.fromkeys(str(s) for s in (data.get("sessions") or []) if s)),
            created=str(data.get("created") or _now()),
        )


class WorkspaceStore:
    """工作区集合的读写（量小，整体读写即可）。"""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else STORE_FILE
        self.workspaces: list[Workspace] = []
        self.load()

    # -------------------------------------------------- 读写
    def load(self) -> list[Workspace]:
        self.workspaces = []
        if self.path.is_file():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, UnicodeDecodeError):
                self._backup_bad()
                data = None
            if isinstance(data, dict):
                items = data.get("workspaces") or []
                self.workspaces = [
                    Workspace.from_dict(d) for d in items if isinstance(d, dict)
                ]
        self._ensure_default()
        return self.workspaces

    def _backup_bad(self) -> None:
        """坏文件留档，不静默清空用户的工作区分组。"""
        try:
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path.replace(self.path.with_suffix(f".bad-{stamp}.json"))
        except OSError:
            pass

    def _ensure_default(self) -> None:
        if not any(w.id == DEFAULT_ID for w in self.workspaces):
            self.workspaces.insert(0, Workspace(id=DEFAULT_ID, name=DEFAULT_NAME))
        else:
            default = next(w for w in self.workspaces if w.id == DEFAULT_ID)
            default.name = DEFAULT_NAME          # 默认工作区不允许改名
            self.workspaces.remove(default)
            self.workspaces.insert(0, default)

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "saved_at": _now(),
                       "workspaces": [w.to_dict() for w in self.workspaces]}
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass  # 存档失败不应影响正在进行的对话

    # -------------------------------------------------- 查询
    def get(self, ws_id: str) -> Workspace | None:
        return next((w for w in self.workspaces if w.id == ws_id), None)

    def all(self) -> list[Workspace]:
        return list(self.workspaces)

    def workspace_of(self, sid: str) -> str:
        """会话所属工作区 id；未分组/不存在都返回 default（旧数据零迁移）。"""
        for w in self.workspaces:
            if sid in w.sessions:
                return w.id
        return DEFAULT_ID

    def sessions_of(self, ws_id: str) -> list[str]:
        w = self.get(ws_id)
        return list(w.sessions) if w else []

    # -------------------------------------------------- 增删改
    def create(self, name: str, sessions: list[str] | None = None) -> Workspace | None:
        """新建工作区；重名返回 None（界面据此提示，不产生两个同名分组）。"""
        name = _clean_name(name)
        if not name or any(w.name == name for w in self.workspaces):
            return None
        ws = Workspace(id=uuid.uuid4().hex[:8], name=name,
                       sessions=list(dict.fromkeys(sessions or [])))
        self.workspaces.append(ws)
        self._detach(ws.id, ws.sessions)     # 一个会话只能属于一个工作区
        self.save()
        return ws

    def rename(self, ws_id: str, name: str) -> bool:
        name = _clean_name(name)
        if not name or ws_id == DEFAULT_ID:
            return False
        ws = self.get(ws_id)
        if ws is None or any(w.name == name and w.id != ws_id for w in self.workspaces):
            return False
        ws.name = name
        self.save()
        return True

    def delete(self, ws_id: str) -> bool:
        """删除工作区，里面的会话**回到默认工作区**，绝不连带删会话。"""
        if ws_id == DEFAULT_ID:
            return False
        ws = self.get(ws_id)
        if ws is None:
            return False
        default = self.get(DEFAULT_ID)
        if default is not None:
            default.sessions.extend(s for s in ws.sessions if s not in default.sessions)
        self.workspaces = [w for w in self.workspaces if w.id != ws_id]
        self.save()
        return True

    def move_session(self, sid: str, ws_id: str) -> bool:
        """把会话移到目标工作区（自动从原工作区摘除）。"""
        target = self.get(ws_id)
        if target is None:
            return False
        if sid not in target.sessions:
            target.sessions.append(sid)
        self._detach(ws_id, [sid])
        self.save()
        return True

    def remove_session(self, sid: str) -> None:
        """会话本体被删除时调用：清掉所有工作区里的悬空引用。"""
        for w in self.workspaces:
            w.sessions = [s for s in w.sessions if s != sid]
        self.save()

    def adopt(self, sids: list[str]) -> int:
        """把尚未归属任何工作区的会话认领到默认工作区（旧数据零迁移）。"""
        known = {s for w in self.workspaces for s in w.sessions}
        default = self.get(DEFAULT_ID)
        if default is None:
            return 0
        added = 0
        for sid in sids:
            if sid not in known:
                default.sessions.append(sid)
                known.add(sid)
                added += 1
        if added:
            self.save()
        return added

    def prune(self, valid_sids: list[str]) -> int:
        """清理不存在的 sid（会话被外部删除/JSON 被手工改过时用）。"""
        valid = set(valid_sids)
        removed = 0
        for w in self.workspaces:
            kept = [s for s in w.sessions if s in valid]
            removed += len(w.sessions) - len(kept)
            w.sessions = kept
        if removed:
            self.save()
        return removed

    def _detach(self, keep_id: str, sids: list[str]) -> None:
        wanted = set(sids)
        for w in self.workspaces:
            if w.id != keep_id:
                w.sessions = [s for s in w.sessions if s not in wanted]
