"""GUI 事件的统一身份与请求状态机（fixplan2 Phase 6）。

为什么需要这个模块
------------------
Phase 3 已经让 Agent 拿到不可变的 ``RequestContext``，但 GUI 侧的事件通道仍是
「裸值」：``sig_busy(bool)``、``sig_error(str)``、``sig_answer_done(answer, meta)``。
线程池里排队的旧请求完成时，这些事件照样会打到界面上：

    · 用户从会话 A 切到 B，A 的流式片段继续往 B 的对话区追加；
    · A 失败时弹的错误气泡出现在 B 的聊天记录里；
    · A 结束时把 B 的 busy 状态清掉，发送按钮被误启用；
    · 两个请求的 token 统计写进同一个全局累计值。

本模块给出三件事：

1. ``EventScope``：事件身份（request_id / session_id / workspace_id）的不可变载体，
   与 ``RequestContext`` 一一对应，但**不依赖** core 里的其它模块（纯标准库）。
2. ``RequestState`` + ``RequestRegistry``：请求状态机。终态不可逆，
   任何「COMPLETED 之后再 RUNNING」「CANCELLED 之后覆盖成 COMPLETED」的转移一律拒绝。
3. ``GuiEvent``：事件信封。所有跨线程事件都装进它，GUI 侧按身份过滤。

设计边界
--------
- 本模块**不**持有 Qt 对象，也不做展示决策；只回答「这个事件属于谁、还该不该处理」。
- registry 是实例级的（Worker 一个、GUI 一个），刻意不用模块级单例：
  测试之间不会互相污染，将来多窗口也不会共享请求台账。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping


# ---------------------------------------------------------------- 事件类型
class EventType:
    """事件类型常量（字符串，方便日志检索与跨进程比对）。"""

    # 请求生命周期
    REQUEST_STARTED = "request_started"
    ANSWER_STARTED = "answer_started"
    TOKEN_UPDATE = "token_update"
    TOOL_STARTED = "tool_started"
    TOOL_FINISHED = "tool_finished"
    PROGRESS = "progress"
    STATS = "stats"
    ERROR = "error"
    CANCELLED = "cancelled"
    ANSWER_DONE = "answer_done"
    BUSY_CHANGED = "busy_changed"
    REQUEST_FINISHED = "request_finished"

    # 应用级（无 request_id）
    READY = "ready"
    PROVIDERS = "providers"
    SERVICES = "services"
    COMMAND_RESULT = "command_result"
    CONFIRMATION_REQUIRED = "confirmation_required"
    DEVICES = "devices"
    TOPOLOGY = "topology"
    TOPOLOGY_MODEL = "topology_model"
    COMPLIANCE = "compliance"
    CONFIG_SNAPSHOT = "config_snapshot"


#: 会改变请求状态的事件（用于审计「所有事件都能追溯到 request_id」）
REQUEST_EVENT_TYPES = frozenset({
    EventType.REQUEST_STARTED, EventType.ANSWER_STARTED, EventType.TOKEN_UPDATE,
    EventType.TOOL_STARTED, EventType.TOOL_FINISHED, EventType.PROGRESS,
    EventType.STATS, EventType.ERROR, EventType.CANCELLED, EventType.ANSWER_DONE,
    EventType.BUSY_CHANGED, EventType.REQUEST_FINISHED,
    EventType.CONFIRMATION_REQUIRED,
})


# ---------------------------------------------------------------- 事件身份
@dataclass(frozen=True)
class EventScope:
    """事件身份：这个事件是「谁的、在哪个作用域里」发生的。

    Attributes:
        request_id: 请求 ID；应用级事件为空串。
        session_id: 会话 ID；应用级但与会话相关时（设备探测、拓扑）会带上。
        workspace_id: 工作区 ID；同上。
        kind: ``"request"`` / ``"session"`` / ``"app"``，决定 GUI 的处理方式：
            请求事件按 request_id 过滤，会话事件按 session_id 过滤，
            应用级事件直接处理。
        created_at: 作用域创建时间（只用于日志排序，不参与判断）。
    """

    request_id: str = ""
    session_id: str = ""
    workspace_id: str = ""
    kind: str = "app"
    created_at: float = field(default_factory=time.time)

    @classmethod
    def app(cls) -> "EventScope":
        """应用级事件（启动就绪、服务状态、提供方清单…）。"""
        return cls(kind="app")

    @classmethod
    def for_session(cls, session_id: str, workspace_id: str = "") -> "EventScope":
        """会话级事件（设备探测、拓扑快照、自动巡检结果）。"""
        return cls(request_id="", session_id=str(session_id or ""),
                   workspace_id=str(workspace_id or ""), kind="session")

    @classmethod
    def for_request(cls, request_id: str, session_id: str,
                    workspace_id: str = "") -> "EventScope":
        return cls(request_id=str(request_id or ""),
                   session_id=str(session_id or ""),
                   workspace_id=str(workspace_id or ""), kind="request")

    @classmethod
    def from_context(cls, ctx: Any) -> "EventScope":
        """由 ``RequestContext`` 生成同身份的作用域（两者字段一一对应）。"""
        return cls.for_request(
            str(getattr(ctx, "request_id", "") or ""),
            str(getattr(ctx, "session_id", "") or ""),
            str(getattr(ctx, "workspace_id", "") or ""),
        )

    @property
    def is_request(self) -> bool:
        return self.kind == "request" and bool(self.request_id)

    @property
    def is_session(self) -> bool:
        return self.kind == "session" and bool(self.session_id)

    def as_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "workspace_id": self.workspace_id,
            "kind": self.kind,
            "created_at": self.created_at,
        }

    def __str__(self) -> str:  # 日志里一眼看清身份
        if self.is_request:
            return f"{self.request_id[:8]}@{self.workspace_id}/{self.session_id}"
        if self.is_session:
            return f"session@{self.workspace_id}/{self.session_id}"
        return "app"


# ---------------------------------------------------------------- 事件信封
@dataclass(frozen=True)
class GuiEvent:
    """跨线程事件的统一信封：payload 之外一定带身份与类型。"""

    scope: EventScope
    event_type: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)

    @classmethod
    def make(cls, event_type: str, payload: Mapping[str, Any] | None = None,
             scope: EventScope | None = None) -> "GuiEvent":
        # 复制一份 payload：调用方后续改自己的 dict 不会影响已入队的事件
        return cls(scope=scope or EventScope.app(), event_type=str(event_type),
                   payload=dict(payload or {}))

    @property
    def request_id(self) -> str:
        return self.scope.request_id

    @property
    def session_id(self) -> str:
        return self.scope.session_id

    @property
    def workspace_id(self) -> str:
        return self.scope.workspace_id

    def as_dict(self) -> dict:
        return {
            "scope": self.scope.as_dict(),
            "event_type": self.event_type,
            "timestamp": self.timestamp,
            "payload": dict(self.payload),
        }


# ---------------------------------------------------------------- 状态机
class RequestState(str, Enum):
    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (RequestState.COMPLETED, RequestState.FAILED,
                        RequestState.CANCELLED)

    def can_transition_to(self, target: "RequestState") -> bool:
        """终态不可逆：COMPLETED / FAILED / CANCELLED 之后不再接受任何转移。"""
        if self.terminal:
            return False
        if target is RequestState.CREATED:
            return False
        if self is RequestState.CREATED:
            return target in (RequestState.RUNNING, RequestState.COMPLETED,
                              RequestState.FAILED, RequestState.CANCELLED)
        # RUNNING
        return target in (RequestState.COMPLETED, RequestState.FAILED,
                          RequestState.CANCELLED)


@dataclass
class RequestRecord:
    """一条请求的运行台账（状态 + 身份 + 时间戳）。"""

    scope: EventScope
    state: RequestState = RequestState.CREATED
    seq: int = 0
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    last_event_at: float = field(default_factory=time.time)
    events: int = 0

    @property
    def request_id(self) -> str:
        return self.scope.request_id

    @property
    def session_id(self) -> str:
        return self.scope.session_id

    def as_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "session_id": self.session_id,
            "workspace_id": self.scope.workspace_id,
            "state": self.state.value,
            "seq": self.seq,
            "created_at": self.created_at,
            "finished_at": self.finished_at,
            "events": self.events,
        }


class RequestRegistry:
    """请求台账 + 状态机（线程安全，实例级）。

    Worker 线程与 GUI 线程都会访问（GUI 侧只读判断「这个 request_id 还有效吗」），
    因此所有操作都在同一把 RLock 下完成。
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._records: dict[str, RequestRecord] = {}
        self._latest: dict[str, tuple[int, str]] = {}   # session_id -> (seq, rid)
        self._seq = 0
        self._finished_order: list[str] = []

    # ------------------------------------------------------------ 登记
    def register(self, scope: EventScope,
                 state: RequestState = RequestState.CREATED) -> RequestRecord:
        """登记一次请求。同一 request_id 重复登记返回原记录（幂等）。"""
        with self._lock:
            existing = self._records.get(scope.request_id)
            if existing is not None:
                return existing
            self._seq += 1
            rec = RequestRecord(scope=scope, state=state, seq=self._seq)
            self._records[scope.request_id] = rec
            if scope.session_id:
                self._latest[scope.session_id] = (self._seq, scope.request_id)
            return rec

    def transition(self, request_id: str, target: RequestState) -> bool:
        """按状态机转移；非法转移返回 False 且**保持原状态**。"""
        with self._lock:
            rec = self._records.get(str(request_id or ""))
            if rec is None:
                return False
            if rec.state is target:
                return False
            if not rec.state.can_transition_to(target):
                return False
            rec.state = target
            rec.last_event_at = time.time()
            if target.terminal:
                rec.finished_at = rec.last_event_at
                self._finished_order.append(rec.request_id)
            return True

    def finish(self, request_id: str,
               state: RequestState = RequestState.COMPLETED) -> bool:
        """收口到终态；重复收口（幂等取消）不会改写已有终态。"""
        if not state.terminal:
            raise ValueError("finish 只能收口到终态")
        return self.transition(request_id, state)

    def note_event(self, request_id: str) -> None:
        """记一次事件计数（用于诊断「事件是否还在泄漏」）。"""
        with self._lock:
            rec = self._records.get(str(request_id or ""))
            if rec is not None:
                rec.events += 1
                rec.last_event_at = time.time()

    # ------------------------------------------------------------ 查询
    def get(self, request_id: str) -> RequestRecord | None:
        with self._lock:
            return self._records.get(str(request_id or ""))

    def state_of(self, request_id: str) -> RequestState | None:
        rec = self.get(request_id)
        return rec.state if rec is not None else None

    def is_active(self, request_id: str) -> bool:
        """请求是否仍可接受事件（已登记且未到终态）。"""
        rec = self.get(request_id)
        return rec is not None and not rec.state.terminal

    def is_terminal(self, request_id: str) -> bool:
        rec = self.get(request_id)
        return rec is not None and rec.state.terminal

    def latest_for_session(self, session_id: str) -> str:
        """该会话最近登记的 request_id（GUI 用它判断「旧请求事件」）。"""
        with self._lock:
            item = self._latest.get(str(session_id or ""))
            return item[1] if item else ""

    def requests_for_session(self, session_id: str) -> list[RequestRecord]:
        with self._lock:
            return [r for r in self._records.values()
                    if r.session_id == str(session_id or "")]

    def active_requests(self) -> list[RequestRecord]:
        with self._lock:
            return [r for r in self._records.values() if not r.state.terminal]

    # ------------------------------------------------------------ 清理
    def forget(self, request_id: str) -> None:
        with self._lock:
            self._records.pop(str(request_id or ""), None)
            for sid, (_, rid) in list(self._latest.items()):
                if rid == request_id:
                    self._latest.pop(sid, None)

    def purge_finished(self, keep: int = 32) -> int:
        """只保留最近 ``keep`` 条已收口请求，避免台账无限增长。"""
        with self._lock:
            done = [rid for rid in self._finished_order[:-keep]] if keep >= 0 else []
            for rid in done:
                self._records.pop(rid, None)
            keep_set = set(self._finished_order[-keep:]) if keep > 0 else set()
            self._finished_order = [r for r in self._finished_order if r in keep_set]
            return len(done)

    def purge_sessions(self, valid_sids: Iterable[str]) -> int:
        """会话被删除后清掉它的请求台账（迟到的终态事件无处可写）。"""
        valid = {str(s) for s in valid_sids}
        with self._lock:
            stale = [rid for rid, rec in self._records.items()
                     if rec.session_id and rec.session_id not in valid]
            for rid in stale:
                self._records.pop(rid, None)
            for sid in list(self._latest):
                if sid and sid not in valid:
                    self._latest.pop(sid, None)
            self._finished_order = [r for r in self._finished_order
                                    if r in self._records]
            return len(stale)

    def clear(self) -> None:
        with self._lock:
            self._records.clear()
            self._latest.clear()
            self._finished_order.clear()

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [rec.as_dict() for rec in
                    sorted(self._records.values(), key=lambda r: r.seq)]
