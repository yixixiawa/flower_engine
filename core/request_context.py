"""请求级上下文（fixplan1 Phase 3）：把「谁在替哪个会话/工作区干活」冻结下来。

为什么需要这个模块
------------------
历史上 Agent 的会话身份靠 ``session_skills.current()`` 这个**进程级可变指针**
提供。GUI 一切会话就改指针，正在跑的请求下次读指针时身份就变了：
    · 系统提示词把**新会话**的设备手册注入到**旧会话**的请求里（串味）；
    · 命令历史、Wiki 段落可能写进错误的会话目录。

Phase 3 的强制规则（fixplan1 §Phase 3）：
    GUI 当前会话只负责展示，不负责改变运行中 Agent 的身份。
    每个 Agent Request 启动时创建一份**不可变** RequestContext，
    后续 Skill / MCP / Device Registry / Memory 全部继承它。

设计要点
--------
1. ``RequestContext`` 是 ``frozen=True`` 的 dataclass：字段一旦创建不可改。
   需要变更语义时**新建**一个 context（context_version 递增），而不是原地改。
2. 取消状态不放在 frozen 对象里，而按 ``request_id`` 存在模块级 registry。
   这样 ``cancel()`` 不必破坏不可变性，也不会互相干扰——这是「请求取消机制」
   的落点：取消 A 不影响 B。
3. workspace_id 由 ``device_registry.workspace_for_session()`` 推导（显式传入
   优先），与 Phase 2 的设备作用域解析保持同一套规则。
4. 无 Qt / 无网络依赖，仅复用 ``core.session_skills.SessionError``，便于单测与打包
   （需进 spec hiddenimports）。
"""
from __future__ import annotations

import itertools
import threading
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from core.session_skills import SessionError

if TYPE_CHECKING:
    from core.model_policy import RouteSnapshot

#: 进程内单调递增的上下文版本号。next() 在 CPython 下由 GIL 保证原子；
#: 即便未来换解释器，版本号只用于「判断是否同一请求」的比较，偶发重复无副作用。
_VERSION = itertools.count(1)


class RequestIdConflictError(SessionError):
    """request_id 冲突：同一 ID 已有活跃请求（P2-05）。

    继承 SessionError 以沿用项目既有身份错误的捕获口径；调用方不得把冲突当成
    普通取消吞掉——必须等原请求 release() 或换新 ID 再创建。
    """


@dataclass(slots=True)
class _Registration:
    """取消注册表登记项：事件 + 所有权令牌（P2-05）。

    token 在 create() 内新建，只保存在对应 RequestContext 与登记项中。
    release()/cancelled() 必须同时比对 token，保证旧 context 的迟到/重复调用
    不能删除或读取同 ID 新注册的取消状态。
    """

    token: object
    event: threading.Event


#: request_id -> 登记项。由 create() 注册活跃请求，终态 release() 移除；
#: 查询与取消都不再惰性创建条目，避免注册表随请求数无限增长（全局隔离 Phase 3）。
_REGISTRY_LOCK = threading.Lock()
_CANCEL_EVENTS: dict[str, _Registration] = {}


def _existing_event(request_id: str) -> threading.Event | None:
    """只读查询已登记的取消事件；绝不创建新条目。"""
    with _REGISTRY_LOCK:
        reg = _CANCEL_EVENTS.get(str(request_id))
        return reg.event if reg is not None else None


def cancel_request(request_id: str) -> None:
    """按 request_id 取消活跃请求（GUI 线程可直接调用，无需持有 context 对象）。

    只标记该请求的取消事件，不影响其它请求。语义（全局隔离 Phase 3）：
    - 空、未知或已 release 的 request_id 一律 no-op，不重建孤儿条目；
    - 因此不支持「先取消、后开始」，调用方须在请求创建后再取消。
    - P2-05：按 rid 定位「当前活跃登记项」，因此作用于该 ID 的最新活跃请求；
      旧代次调用方的迟到 cancel 无法区分代次（API 无 token）。这是按 ID 取消的
      固有语义，不新增第二套取消 API。
    """
    rid = str(request_id or "").strip()
    if not rid:
        return
    ev = _existing_event(rid)
    if ev is not None:
        ev.set()


@dataclass(frozen=True)
class RequestContext:
    """一次 Agent 请求的不可变身份。

    Attributes:
        workspace_id: 工作区作用域（Phase 1/2 的 id）。
        session_id: 会话标识；所有 Skill / 设备记忆路径都显式用它解析。
        request_id: 请求唯一 ID，取消机制与日志关联都靠它。
        context_version: 上下文版本；同一会话的两次请求版本不同。
        device_id: 可选，本轮聚焦的设备（工具/拓扑可据此过滤）。
    """

    workspace_id: str
    session_id: str
    request_id: str
    context_version: int
    device_id: str = ""
    #: Phase 5：请求启动时冻结的模型路由结论。None 表示调用方未冻结，
    #: 由 Agent 在进入模型调用前按当时的策略快照决定（兼容 CLI/旧调用方）。
    route: "RouteSnapshot | None" = None
    #: P2-05 注册所有权令牌：仅 create() 填写；直接构造的 context 不拥有注册项。
    _reg_token: object | None = field(default=None, repr=False, compare=False)

    @classmethod
    def create(cls, session: str = "", workspace_id: str | None = None,
               device_id: str = "", request_id: str = "",
               route: "RouteSnapshot | None" = None) -> "RequestContext":
        """创建一份新上下文（唯一入口）。

        workspace_id 未显式给出时，由 session 反查；查不到落到 default，
        与 Phase 2 ``workspace_for_session`` 的兜底一致，绝不隐式访问「全局设备」。

        活跃 request_id 必须唯一：同 ID 已有活跃请求时抛
        :class:`RequestIdConflictError`（不再 ``setdefault`` 复用同一 Event）。
        检查与注册在同一把锁内完成，并发创建同 ID 只有恰好一个成功。
        """
        sid = str(session or "").strip() or "default"
        ws = str(workspace_id).strip() if workspace_id else ""
        if not ws:
            try:
                from core.device_registry import workspace_for_session

                ws = workspace_for_session(sid)
            except Exception:  # noqa: BLE001  台账不可用不能阻断提问
                ws = "default"
        rid = str(request_id).strip() or uuid.uuid4().hex
        token = object()
        with _REGISTRY_LOCK:
            if rid in _CANCEL_EVENTS:
                raise RequestIdConflictError(
                    f"request_id 冲突：{rid!r} 已有活跃请求，拒绝复用取消状态；"
                    "请等待原请求释放或使用新的 request_id")
            _CANCEL_EVENTS[rid] = _Registration(token=token,
                                                event=threading.Event())
        return cls(
            workspace_id=ws or "default",
            session_id=sid,
            request_id=rid,
            context_version=next(_VERSION),
            device_id=str(device_id or "").strip(),
            route=route,
            _reg_token=token,
        )

    @property
    def scope(self) -> str:
        """可读的「工作区/会话」作用域标签（日志、报告用）。"""
        return f"{self.workspace_id}/{self.session_id}"

    def cancel(self) -> None:
        """请求取消：只影响本 request_id，不动其它请求，也不改自身字段。"""
        cancel_request(self.request_id)

    def cancelled(self) -> bool:
        """只读查询取消标志；已释放/未知/非本 context 所有者一律返回 False。

        P2-05：必须确认当前登记项仍属于本 context（token 一致）；若旧 context 已
        释放、同一 request_id 被新请求合法复用，旧 context 读到的是 False，
        不会串到新请求的取消状态，也绝不重建 Event。
        """
        with _REGISTRY_LOCK:
            reg = _CANCEL_EVENTS.get(self.request_id)
            owned = reg is not None and reg.token is self._reg_token
            return bool(owned and reg.event.is_set())

    def release(self) -> None:
        """请求结束后释放取消条目，避免 registry 随请求数无限增长（幂等）。

        P2-05：仅当登记项的所有权令牌与本 context 一致时才移除；旧 context 的
        迟到/重复 release 不会删除后来复用同一 request_id 的新注册。
        """
        with _REGISTRY_LOCK:
            reg = _CANCEL_EVENTS.get(self.request_id)
            if reg is not None and reg.token is self._reg_token:
                del _CANCEL_EVENTS[self.request_id]

    def as_dict(self) -> dict:
        return {
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "context_version": self.context_version,
            "device_id": self.device_id,
            "route": self.route.as_dict() if self.route is not None else None,
        }


def resolve_session(context: "RequestContext | None", session: str = "") -> str:
    """统一请求身份解析（全局隔离 Phase 2 / FixPlan §4.1）。

    - 有 ``context``：以冻结的 ``context.session_id`` 为唯一身份；若同时传入
      ``session`` 且非空，必须与之一致，否则抛 :class:`SessionError` 拒绝执行。
    - 无 ``context``：仅允许 CLI / 旧测试兼容路径，返回 ``session``（去空白）。

    禁止「context 优先于不一致 sid」：一部分链路认 context、另一部分认 sid，
    会让同一请求读写两个会话。GUI / Workflow 正常请求必须在更早入口冻结 context。
    """
    raw = str(session or "").strip()
    if context is None:
        return raw
    if raw and raw != context.session_id:
        raise SessionError(
            f"身份冲突：冻结 context.session_id={context.session_id!r} "
            f"与传入 session={raw!r} 不一致，拒绝混用两种请求身份")
    return context.session_id
