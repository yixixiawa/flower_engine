"""后台工作线程：把 asyncio 事件循环与常驻 MCP 连接封进一个 QThread。

为什么必须这么做：
    - Qt 的界面只能在主线程碰；而模型调用（requests 阻塞）与 MCP 通信（asyncio）
      都不能在界面线程里跑，否则窗口直接卡死。
    - MCP 服务端是 4 个常驻子进程，**不能每问一句就重连一次**（每次都要重新拉起
      4 个进程，代价极高），所以这里让一个线程长期持有事件循环与 McpHub。

结构：
    GUI 线程  --submit(Job)-->  线程安全队列  --call_soon_threadsafe 唤醒-->
    工作线程的事件循环  --处理任务-->  通过 Qt 信号把结果回传 GUI（跨线程自动排队）

任务类型（Job.kind）：
    ask          一次提问（agent / rag / parallel 三种模式）
    command      控制台命令（tools / call / audit / vision / rebuild / probe / …）
    start_local  启动本地 llama-server
    stop_local   关闭本地 llama-server
    set_provider 切换提供方
    set_key      设置 DeepSeek API Key
    services     刷新服务状态快照
    shutdown     退出（关闭 MCP 连接、回收自己拉起的本地服务）

流式输出的两种通道（缺一不可）：
    1. 模型 token 走 on_think / on_answer 回调 → sig_event 的 token_update
       事件（带 request_id，GUI 按身份决定是否画到当前对话区）
    2. 其余 print（检索过程、工具调用、警告）走 GUI 的 stdout 重定向 → 运行日志页签

事件身份（Phase 6）：
    所有状态类事件都是 GuiEvent 信封（见 core.event_identity），带
    request_id / session_id / workspace_id。Worker 侧维护一份请求台账
    （RequestRegistry），请求收口后再发的事件一律被丢弃——UI 不会被跑完的
    旧请求改写。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field, replace

from PyQt6.QtCore import QThread, pyqtSignal

from core.agent import RequestCancelled, SessionDrifted, run_agent
from core.conversation_service import ConversationService
from core.event_identity import (
    EventScope,
    EventType,
    GuiEvent,
    RequestRegistry,
    RequestState,
)
from core.llama_start import find_mmproj, is_server_running, mmproj_hint
from core.llm_client import ChatResult, ProviderError, set_stats_hook
from core.model_policy import load_policy
from core.model_router import RouteError, decide_route
from core.local_service import LocalService
from core.ollama_interface import check_embedder
from core.parallel import run_multimodal_parallel
from core.request_context import RequestContext, cancel_request
from core.providers import (
    active_name,
    configured_providers,
    describe_table,
    get_provider,
    list_providers,
    load_env_file,
    load_providers,
    probe,
    set_active,
)
from core.rag import ask as rag_ask
from core.rag import build_index as build_knowledge_index
from core.stream_throttle import StreamThrottle
from core.vision import describe_images, vision_status
from gui.command_dispatcher import CommandDispatcher
from gui.service_coordinator import ServiceCoordinator
from mcp_tools.client import DEFAULT_SERVERS, SEARCH_SERVER, McpHub


@dataclass
class Job:
    kind: str
    payload: dict = field(default_factory=dict)


def provider_summary() -> list[dict]:
    """提供方摘要（供界面下拉框与设置页展示）"""
    out: list[dict] = []
    for p in __import__("core.providers", fromlist=["list_providers"]).list_providers():
        out.append({
            "name": p.name,
            "label": p.label,
            "kind": p.kind,
            "model": p.model,
            "vision": bool(p.supports_vision),
            "tools": bool(p.supports_tools),
            "thinking": bool(p.supports_thinking),
            "configured": bool(p.is_configured),
            "needs_key": bool(p.needs_key),
            "key_env": p.api_key_env,
            "alt_key_env": p.api_key_alt_env,
            "alt_configured": bool(p.api_key_alt_value),
            "fallback": list(p.fallback),
            "note": p.note,
        })
    return out


class AgentWorker(QThread):
    """常驻后台线程（GUI 只通过信号与它交互）"""

    # Phase 6：状态类事件统一走 sig_event（GuiEvent 信封，带身份）。
    # sig_log / sig_state 仍是纯文本通道（运行日志、状态栏），不参与请求路由。
    sig_log = pyqtSignal(str)                 # 运行日志（含被重定向的 print）
    sig_state = pyqtSignal(str)               # 状态栏文字
    sig_event = pyqtSignal(object)            # GuiEvent：统一事件信封

    def __init__(self, options: dict | None = None, parent=None):
        super().__init__(parent)
        self.options = dict(options or {})
        self._inbox: queue.Queue[Job] = queue.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None
        self._done: asyncio.Event | None = None
        self._hub: McpHub | None = None
        self._local = LocalService(self.options.get("mmproj"))
        self._services = ServiceCoordinator(self._local)
        self._commands = CommandDispatcher(None, self._services)
        self._history: list[dict] = []
        self._last_answer = ""
        # 【P6-05】token 统计按 request_id 分开记：旧请求的迟到统计不会写进
        # 新请求的累计值，界面也不会显示别人的数字。
        self._stats_by_request: dict[str, dict] = {}
        # 【P6-01】请求台账：Worker 线程写，GUI 线程只读判断事件是否仍有效。
        self._events = RequestRegistry()
        self._scope: EventScope | None = None      # 当前正在跑的请求作用域
        self._scope_lock = threading.RLock()
        self.booted = False
        self._stop_requested = False
        self._confirmation_waiters: dict[str, asyncio.Future] = {}
        # 流式片段节流：模型 token 逐片段回调，若每片段都 emit 一个信号，GUI 主线程
        # 渲染卡顿时跨线程事件队列会堆积成百上千条（打字机滞后、事件泵高负载）。
        # 节流器把信号量从「与 token 数成正比」压到「与时间成正比」（50ms 一条封顶）。
        self._stream = StreamThrottle(
            self._emit_stream, interval=0.05,
            loop_fn=lambda: self._loop)

    # ------------------------------------------------------------ 事件通道
    def _emit(self, event_type: str, payload: dict | None = None,
              scope: EventScope | None = None, *, allow_terminal: bool = False) -> None:
        """发出一个带身份的事件。

        ``allow_terminal``：只有 request_finished / cancelled 这类「终态事件」才允许
        在请求已收口后继续发；其余事件一旦发现请求已到终态就丢弃，避免迟到的
        token / stats 覆盖新请求的状态。
        """
        sc = scope or self._scope or EventScope.app()
        if sc.is_request:
            if not allow_terminal and self._events.is_terminal(sc.request_id):
                return
            self._events.note_event(sc.request_id)
        self.sig_event.emit(GuiEvent.make(event_type, payload, sc))

    def _session_scope(self, sid: str) -> EventScope:
        """会话级事件作用域（设备/拓扑/巡检结果用）。"""
        sid = str(sid or "")
        if not sid:
            return EventScope.app()
        try:
            from core.device_registry import workspace_for_session

            ws = workspace_for_session(sid)
        except Exception:  # noqa: BLE001  台账不可用不该阻断界面
            ws = ""
        return EventScope.for_session(sid, ws)

    @property
    def events(self) -> RequestRegistry:
        """只读用途：GUI / 测试可查请求台账。"""
        return self._events

    def _emit_stream(self, sid: str, think: str, answer: str) -> None:
        scope = self._scope
        if scope is None or scope.session_id != sid:
            # 节流缓冲里的旧会话片段：仍带它自己的身份发出去，由 GUI 决定是否展示，
            # 绝不借用「当前请求」的身份（否则旧片段会被当成本轮输出）。
            scope = EventScope.for_session(sid)
        if think:
            self._emit(EventType.TOKEN_UPDATE, {"channel": "think", "text": think}, scope)
        if answer:
            self._emit(EventType.TOKEN_UPDATE, {"channel": "answer", "text": answer}, scope)

    # ------------------------------------------------------------ 对外接口
    def submit(self, kind: str, **payload) -> None:
        """从 GUI 线程投递一个任务"""
        self._inbox.put(Job(kind, payload))
        loop, wake = self._loop, self._wake
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(wake.set)

    def stop(self) -> None:
        """请求退出（幂等）"""
        self._stop_requested = True
        self.submit("shutdown")
        loop, done = self._loop, self._done
        if loop is not None and done is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(done.set)
                loop.call_soon_threadsafe(self._cancel_confirmations)

    def cancel_request(self, request_id: str) -> None:
        """取消一个正在运行的请求（GUI 线程可安全调用，无需碰事件循环）。

        fixplan1 Phase 3 的请求取消机制：只标记该 request_id 的取消事件，
        Agent 在下一轮工具调用前检查并抛 RequestCancelled。
        不影响其它会话/请求，也不改变运行中请求的身份。
        """
        if request_id:
            cancel_request(request_id)

    def resolve_confirmation(self, request_id: str, approved: bool) -> None:
        """Resolve a GUI confirmation prompt from the main Qt thread."""
        loop = self._loop
        if loop is not None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(self._finish_confirmation,
                                          request_id, approved)

    def _finish_confirmation(self, request_id: str, approved: bool) -> None:
        future = self._confirmation_waiters.get(request_id)
        if future is None or future.done():
            return
        token = None
        if approved:
            from core.confirmation import approve_request

            token = approve_request(request_id)
        future.set_result(token)

    def _cancel_confirmations(self) -> None:
        for future in self._confirmation_waiters.values():
            if not future.done():
                future.set_result(None)

    @property
    def last_answer(self) -> str:
        return self._last_answer

    @property
    def history(self) -> list[dict]:
        return self._history

    # ------------------------------------------------------------ 线程主体
    def run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as e:  # 线程级异常：报给界面，不要静默死掉
            self._emit(EventType.ERROR,
                       {"text": f"后台线程异常退出：{type(e).__name__}: {e}",
                        "fatal": True})
            self.sig_log.emit(traceback.format_exc())
        finally:
            set_stats_hook(None)
            self.sig_state.emit("已停止")

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._done = asyncio.Event()
        set_stats_hook(self._on_stats)

        pump = asyncio.create_task(self._pump())
        try:
            if not self._stop_requested:
                await self._boot()
        except Exception as e:
            self._emit(EventType.ERROR,
                       {"text": f"初始化失败：{type(e).__name__}: {e}", "fatal": True})
            self.sig_log.emit(traceback.format_exc())
            self.sig_state.emit("初始化失败（仍可尝试提问）")
            self.booted = True

        if self._stop_requested and self._done is not None:
            self._done.set()
        await self._done.wait()
        pump.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pump
        await self._teardown()

    async def _pump(self) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            while True:
                try:
                    job = self._inbox.get_nowait()
                except queue.Empty:
                    break
                if job.kind == "shutdown":
                    if self._done is not None:
                        self._done.set()
                    return
                try:
                    await self._handle(job)
                except Exception as e:
                    # 无请求作用域的兜底异常：算应用级错误，不冒充某个会话的失败。
                    self._emit(EventType.ERROR,
                               {"text": f"{type(e).__name__}: {e}", "fatal": False})
                    self.sig_log.emit(traceback.format_exc())

    async def _handle(self, job: Job) -> None:
        if job.kind == "ask":
            await self._ask(job.payload)
        elif job.kind == "command":
            await self._command(job.payload)
        elif job.kind == "set_provider":
            self._set_provider(job.payload.get("name", ""))
        elif job.kind == "set_key":
            self._set_key(job.payload.get("key", ""),
                          alt_key=job.payload.get("alt_key", ""),
                          provider=job.payload.get("provider", ""))
        elif job.kind == "start_local":
            await self._start_local(bool(job.payload.get("vision")))
        elif job.kind == "stop_local":
            await self._services.stop_local()
            await self._emit_services()
        elif job.kind == "auto_vision":
            await self._auto_vision(force=bool(job.payload.get("force")),
                                    keyword=job.payload.get("keyword") or None,
                                    session=str(job.payload.get("sid") or ""))
        elif job.kind == "reload_providers":
            load_providers(refresh=True)
            self._emit(EventType.PROVIDERS, {"providers": provider_summary()})
        elif job.kind == "services":
            # 侧边栏 10s 轮询：早期版本没有这个分支，每次轮询都落到「未知任务」，
            # 服务状态只能靠别的动作顺带刷新（界面长期显示过期状态）。
            await self._emit_services()
        elif job.kind == "restore_history":
            # 切换/启动恢复会话：把该会话的记录回灌成模型上下文，
            # 否则界面有气泡、模型却「失忆」（切换后追问接不上）
            from core.conversation_service import history_from_records

            self._history = history_from_records(job.payload.get("records") or [])
            self.sig_log.emit(f"[会话] 已恢复上下文 {len(self._history)} 条消息")
        elif job.kind == "device_probe":
            await self._device_probe(int(job.payload.get("gen") or 0),
                                     session=str(job.payload.get("session") or ""))
        elif job.kind == "topology_build":
            await self._topology_build(session=str(job.payload.get("session") or ""))
        elif job.kind == "compliance_scan":
            await self._compliance_scan(job.payload.get("keys") or [],
                                        session=str(job.payload.get("session") or ""))
        elif job.kind == "config_collect":
            await self._config_collect(job.payload)
        else:
            self.sig_log.emit(f"[警告] 未知任务：{job.kind}")

    # ------------------------------------------------------------ 初始化
    async def _boot(self) -> None:
        self.sig_state.emit("加载模型提供方配置…")
        await asyncio.to_thread(load_env_file)
        load_providers(refresh=True)
        if self.options.get("deepseek_key"):
            os.environ["DEEPSEEK_API_KEY"] = str(self.options["deepseek_key"]).strip()
            load_providers(refresh=True)
        if self.options.get("provider"):
            with contextlib.suppress(KeyError):
                set_active(self.options["provider"])
        self.sig_log.emit(describe_table(active=active_name()))
        self._emit(EventType.PROVIDERS, {"providers": provider_summary()})

        self.sig_state.emit("检查知识库索引…")
        try:
            count = await asyncio.to_thread(build_knowledge_index)
            self.sig_log.emit(f"知识库索引就绪（{count} 个文本块）")
        except Exception as e:
            self.sig_log.emit(f"[警告] 知识库索引不可用：{e}")
            self.sig_log.emit("[警告] 检索类工具会返回错误说明，但不影响对话；"
                              "修复 Ollama 后重启本程序即可")

        self.sig_state.emit("连接 MCP 服务端…")
        servers = dict(DEFAULT_SERVERS)
        if self.options.get("with_search"):
            servers.update(SEARCH_SERVER)
        self._hub = McpHub(servers)
        self._commands.hub = self._hub
        await self._hub.__aenter__()
        self._services.hub = self._hub
        self.sig_log.emit(f"MCP 服务端已连接：{', '.join(self._hub.connected_servers) or '无'}")
        if self._hub.failed_servers:
            self.sig_log.emit(f"[警告] MCP 连接失败：{', '.join(self._hub.failed_servers)}")
        self.sig_log.emit(self._hub.describe_tools())

        self.booted = True
        self._emit(EventType.READY, {
            "tools": [{"name": t["name"], "server": t["server"],
                       "description": t["description"],
                       "params": list((t["input_schema"].get("properties") or {}).keys())}
                      for t in self._hub.tools],
            "servers": self._hub.connected_servers,
            "failed": self._hub.failed_servers,
            "providers": provider_summary(),
            "active": active_name(),
            "services": await self._services_snapshot(),
        })
        self.sig_state.emit("就绪")

        # 自动拓扑巡检（默认开启，设置里可关）：先「看一眼」当前拓扑再开始对话。
        # 放在就绪之后投递，由任务队列接手，不阻塞界面。
        if self.options.get("auto_vision", True):
            self.submit("auto_vision", keyword=self.options.get("capture_keyword"))

    async def _teardown(self) -> None:
        self.sig_state.emit("正在关闭…")
        if self._hub is not None:
            with contextlib.suppress(Exception):
                await self._hub.__aexit__(None, None, None)
            self._hub = None
            self._services.hub = None
            self._commands.hub = None
        with contextlib.suppress(Exception):
            await self._services.stop_local()

    # ------------------------------------------------------------ 服务状态
    async def _services_snapshot(self) -> dict:
        snap = await self._services.services_snapshot()
        snap["active"] = active_name()
        return snap

    async def _emit_services(self) -> None:
        self._emit(EventType.SERVICES, {"services": await self._services_snapshot()})

    # ------------------------------------------------------------ 流式回调
    def _on_think(self, sid: str, piece: str) -> None:
        self._stream.push(sid, "think", piece)

    def _on_answer(self, sid: str, piece: str) -> None:
        self._stream.push(sid, "answer", piece)

    def _stats_bucket(self, request_id: str) -> dict:
        bucket = self._stats_by_request.get(request_id)
        if bucket is None:
            bucket = {"output_tokens": 0, "think": 0, "answer": 0}
            self._stats_by_request[request_id] = bucket
        return bucket

    def _on_stats(self, result: ChatResult) -> None:
        """token 统计：按 request_id 归档，不写全局累计值（P6-05）。

        统计钩子是进程级的，回调里拿不到 request_id；当前请求的作用域在
        ``self._scope``（Worker 串行执行，一个时刻只有一个请求在跑）。
        没有请求在跑时（例如启动期探测）归到应用级，不污染任何会话的数字。
        """
        scope = self._scope
        rid = scope.request_id if scope is not None and scope.is_request else ""
        bucket = self._stats_bucket(rid)
        bucket["output_tokens"] += result.output_tokens
        bucket["think"] += result.think_chunks
        bucket["answer"] += result.answer_chunks
        payload = {
            "tag": result.tag,
            "output_tokens": result.output_tokens,
            "think": result.think_chunks,
            "answer": result.answer_chunks,
            "total_tokens": result.total_tokens,
            "server_side": bool(result.usage),
            "cumulative": dict(bucket),
        }
        self._emit(EventType.STATS, payload, scope if rid else EventScope.app())

    # ------------------------------------------------------------ 提问
    async def _ask(self, p: dict) -> None:
        text = (p.get("text") or "").strip()
        images = [str(i) for i in (p.get("images") or []) if i]
        if not text and not images:
            return

        started = time.time()
        # 全局隔离 Phase 2：GUI 业务提问必须冻结真实会话身份，缺 sid 直接拒绝，
        # 不静默落 default（FixPlan §8 禁止空 session 静默回退）。
        raw_sid = str(p.get("sid") or "").strip()
        if not raw_sid:
            self.sig_log.emit("[请求] GUI 提问缺少会话标识（sid），已拒绝执行；"
                              "请先创建或选择一个会话。")
            self.sig_state.emit("就绪")
            return
        # 【任务上下文快照（传值冻结）】本轮任务从启动到结束只认这份快照：
        # 用户中途切模式 / 换提供方 / 切会话，改动的都是 GUI 侧状态，影响不到
        # 正在跑的这一轮——旧任务的 mode/provider/sid 不会污染新上下文，
        # 新选择也不会倒灌进旧任务（submit 时 payload 已是独立字典，这里再显式
        # 拍一份不可变快照，杜绝后续代码误用 p 里的可变引用）。
        ctx = {
            "sid": raw_sid,
            "mode": str(p.get("mode") or "agent"),
            "provider": str(p.get("provider") or "") or active_name(),
            "parallel": bool(p.get("parallel")),
            "max_rounds": int(p.get("max_rounds") or 4),
            "show_thinking": bool(p.get("show_thinking", True)),
        }
        sid = ctx["sid"]
        mode = ctx["mode"]
        pname = ctx["provider"]
        show_thinking = ctx["show_thinking"]
        # 【Phase 5 / P5-02】策略快照在请求启动时读一次并冻结：
        # 运行期间 GUI 改路由模式/云端许可，只影响下一轮，不影响本轮。
        policy_snapshot = load_policy()

        # 【P6-01】先建身份、再生事件：即便 get_provider 立刻失败，错误事件
        # 也带着 request_id / session_id / workspace_id，GUI 能判断它属于哪个
        # 会话、是不是当前界面的请求。路由结论稍后用 dataclasses.replace 补进去，
        # request_id / context_version 保持不变（同一请求不能换身份）。
        request_ctx = RequestContext.create(
            session=sid, workspace_id=str(p.get("workspace_id") or "") or None)
        scope = EventScope.from_context(request_ctx)
        self._events.register(scope)
        self._scope = scope
        route_snapshot = None
        final_state = RequestState.FAILED     # 默认：没走到 answer_done 就算失败
        error_text = ""
        cancel_text = ""

        # fixplan6 Phase 2：运行日志不再靠进程级 set_session 切换。身份随
        # request_ctx（冻结）经 Agent → stream_chat → run_log 显式传递，GUI 切会话
        # 不会影响正在跑的请求落盘归属。

        self._emit(EventType.REQUEST_STARTED,
                   {"question": text, "mode": mode, "provider": pname,
                    "images": len(images)}, scope)
        self._emit(EventType.BUSY_CHANGED, {"busy": True}, scope)
        self._emit(EventType.ANSWER_STARTED, {"kind": "answer"}, scope)
        if self._events.transition(scope.request_id, RequestState.RUNNING) is False:
            # 台账里已经收口（极端情况：同 request_id 被复用）→ 不发后续事件；
            # 此处已在 try/finally 之外，必须显式释放刚注册的取消条目（Phase 3）。
            self.sig_log.emit(f"[事件] 请求 {scope.request_id[:8]} 已收口，忽略本轮")
            request_ctx.release()
            return

        # 【单一 try/finally 收口】从 get_provider 到视觉桥接到模型调用全部纳入保护。
        # 任何一条路径（成功/取消/提供方错误/异常）都必须落到 finally：
        # 请求台账收口 + busy_changed(False) + 状态栏复位，少一步界面就永久卡住。
        try:
            try:
                prov = get_provider(pname)
            except KeyError as e:
                error_text = str(e.args[0] if e.args else e)
                return

            # 冻结路由决策：此时用户切模式/换模型已经影响不到本轮。
            # 用已解析的 Provider 对象喂给 Router，兼容测试替身与自定义提供方。
            try:
                decision = decide_route(
                    prov, policy=policy_snapshot,
                    mode_override=p.get("routing_mode") or "",
                    cloud_allowed=p.get("cloud_allowed"),
                )
            except RouteError as e:
                error_text = str(e)
                return
            route_snapshot = decision.snapshot()
            request_ctx = replace(request_ctx, route=route_snapshot)
            scope = EventScope.from_context(request_ctx)
            self._scope = scope

            # 不看图的提供方 + 有图片 → 先本地识图，把结论以文字形式注入（多模态桥接）
            if images and not prov.supports_vision:
                self._emit(EventType.PROGRESS, {"text": "本地视觉模型识读拓扑图…"}, scope)
                self.sig_state.emit("本地视觉模型识读拓扑图…")
                await self._ensure_vision()
                bridge = await asyncio.to_thread(
                    describe_images, images, text, None, show_thinking)
                if bridge:
                    text = f"{text}\n\n{bridge}".strip()
                    images = []
                else:
                    self.sig_log.emit("[警告] 识图未成功，本轮将忽略图片"
                                      "（请检查 mmproj 与本地模型）")
                    images = []

            if ctx["parallel"]:
                answer, meta = await self._run_parallel(sid, text, images, p,
                                                        show_thinking)
            else:
                answer, meta = await self._run_single(
                    sid, text, images, p, mode, pname, show_thinking,
                    max_rounds=ctx["max_rounds"], context=request_ctx,
                    route_snapshot=route_snapshot, scope=scope)

            meta = {**meta, "elapsed": round(time.time() - started, 1),
                    "mode": mode, "sid": sid, "question": text,
                    "request_id": request_ctx.request_id,
                    "context_version": request_ctx.context_version,
                    "workspace_id": request_ctx.workspace_id,
                    "route": (route_snapshot.as_dict()
                              if route_snapshot is not None else None)}
            self._last_answer = answer
            self._emit(EventType.ANSWER_DONE, {"answer": answer, "meta": meta}, scope)
            final_state = RequestState.COMPLETED
        except RequestCancelled as e:
            # 显式取消：与「会话切换」分开记录，仍不写 history / 不发 answer_done。
            cancel_text = str(e)
            final_state = RequestState.CANCELLED
            self.sig_log.emit(f"[取消] {e}")
        except ProviderError as e:
            error_text = str(e)
            final_state = RequestState.FAILED
            self.sig_log.emit("（本次不计入会话记录，可换提供方或检查密钥/网络后重试）")
        except SessionDrifted as e:
            # 用户手动切会话导致的中止：不是故障，不当异常堆栈刷屏。
            # 关键：不写 history、不发 answer_done —— 两者都会把中止文本
            # 当成该会话的正常回答存盘/注入模型上下文。
            cancel_text = str(e)
            final_state = RequestState.CANCELLED
            self.sig_log.emit(f"[会话] {e}")
        except Exception as e:
            error_text = f"{type(e).__name__}: {e}"
            final_state = RequestState.FAILED
            self.sig_log.emit(traceback.format_exc())
        finally:
            # 先冲刷节流缓冲（此时请求还是 RUNNING，片段不会被终态判断丢掉），
            # 再收口台账、发终态事件。
            self._stream.flush(sid)
            self._events.finish(scope.request_id, final_state)
            if final_state is RequestState.FAILED and error_text:
                self._emit(EventType.ERROR,
                           {"text": error_text, "fatal": False}, scope,
                           allow_terminal=True)
            if final_state is RequestState.CANCELLED:
                self._emit(EventType.CANCELLED,
                           {"reason": cancel_text or "已取消"}, scope,
                           allow_terminal=True)
            self._emit(EventType.REQUEST_FINISHED, {
                "state": final_state.value,
                "elapsed": round(time.time() - started, 1),
                "error": error_text,
                "reason": cancel_text,
            }, scope, allow_terminal=True)
            # busy 归属：载荷里带 request_id，GUI 只认自己那条请求的复位信号。
            self._emit(EventType.BUSY_CHANGED, {"busy": False}, scope,
                       allow_terminal=True)
            self.sig_state.emit("就绪")
            request_ctx.release()
            if self._scope is not None and self._scope.request_id == scope.request_id:
                self._scope = None
            self._events.purge_finished(keep=64)

    async def _run_single(self, sid: str, text: str, images: list[str], p: dict, mode: str,
                          pname: str, show_thinking: bool,
                          max_rounds: int = 4,
                          context: RequestContext | None = None,
                          route_snapshot=None,
                          scope: EventScope | None = None) -> tuple[str, dict]:
        service = ConversationService(self._hub)
        tool_scope = scope or EventScope.for_session(sid)

        def on_tool_start(info: dict) -> None:
            self._emit(EventType.TOOL_STARTED, {
                "round": info.get("round"),
                "tool": info.get("tool"),
                "args": info.get("args") or {},
            }, tool_scope)

        def on_tool_finished(info: dict) -> None:
            self._emit(EventType.TOOL_FINISHED, {
                "round": info.get("round"),
                "tool": info.get("tool"),
                "preview": str(info.get("output") or "")[:400],
            }, tool_scope)

        result = await service.run(
            text, mode=mode, provider=pname, history=self._history,
            images=images, max_rounds=max_rounds,
            show_thinking=show_thinking, session=sid, context=context,
            route_snapshot=route_snapshot,
            on_think=lambda piece: self._on_think(sid, piece),
            on_answer=lambda piece: self._on_answer(sid, piece),
            on_tool_start=on_tool_start, on_step=on_tool_finished,
            on_log=self.sig_log.emit, on_confirmation=self._request_confirmation)
        if result.meta.get("kind") in ("agent", "plan"):
            self._history += [{"role": "user", "content": text},
                              {"role": "assistant", "content": result.answer}]
            del self._history[:-8]
        return result.answer, result.meta

    async def _request_confirmation(self, pending: dict) -> str | None:
        request_id = str(pending.get("request_id", ""))
        if not request_id or self._loop is None:
            return None
        future = self._loop.create_future()
        self._confirmation_waiters[request_id] = future
        # 确认请求也带本轮身份：GUI 据此把弹窗归属到正确的会话/请求
        self._emit(EventType.CONFIRMATION_REQUIRED, dict(pending), self._scope)
        try:
            return await future
        finally:
            self._confirmation_waiters.pop(request_id, None)

    async def _run_parallel(self, sid: str, text: str, images: list[str], p: dict,
                            show_thinking: bool) -> tuple[str, dict]:
        service = ConversationService(self._hub)
        result = await service.run(
            text, provider=p.get("provider") or "", images=images,
            parallel_providers=p.get("parallel_providers") or None,
            show_thinking=show_thinking, parallel=True,
            session=sid,
            on_think=lambda piece: self._on_think(sid, piece),
            on_answer=lambda piece: self._on_answer(sid, piece),
            on_log=self.sig_log.emit)
        return result.answer, result.meta

    async def _ensure_vision(self) -> None:
        try:
            await self._services.ensure_vision()
        except Exception as e:
            self.sig_log.emit(f"[警告] 本地视觉服务启动失败：{type(e).__name__}: {e}")

    # ------------------------------------------------------------ 自动拓扑巡检
    async def _auto_vision(self, force: bool = False, keyword: str | None = None,
                           session: str = "") -> None:
        """启动时/手动触发的拓扑巡检：截图 → 本地识读 → 快照落盘 → 界面播报。

        透明化（用户要求）：执行前先把「要做什么、图存哪、怎么关」发到运行日志，
        结果以对话气泡呈现，用户始终知道程序看了什么、得出了什么结论。
        """
        from core import auto_topology
        from core.session_skills import SessionError, safe_name

        if find_mmproj() is None:
            self.sig_log.emit("[自动拓扑巡检] 未执行：" + mmproj_hint())
            return
        # 全局隔离 Phase 1：巡检快照必须归属某个会话；空身份不得截图/模型/写盘，
        # 也不得滚到全局 data/topology_snapshot.*。session 由主线程 submit 时冻结。
        raw_sid = str(session or "").strip()
        if not raw_sid:
            self.sig_log.emit("[自动拓扑巡检] 未执行：当前没有打开的会话（缺少会话标识，跳过）")
            return
        try:
            safe_name(raw_sid, "会话标识")
        except SessionError as e:
            self.sig_log.emit(f"[自动拓扑巡检] 未执行：{e}")
            return
        self.sig_log.emit(auto_topology.notice(keyword))
        self.sig_state.emit("自动拓扑巡检：截取窗口并识读…")
        scope = self._session_scope(session)
        try:
            await self._ensure_vision()
            result = await asyncio.to_thread(
                auto_topology.auto_inspect, keyword, None, force, False,
                None, None, session)
            # 会话级事件：GUI 只把结果贴到该会话；切走后不再往新会话的对话区写。
            self._emit(EventType.TOPOLOGY,
                       {"text": auto_topology.render_result(result)}, scope)
        except Exception as e:
            self._emit(EventType.ERROR,
                       {"text": f"[自动拓扑巡检] 失败：{type(e).__name__}: {e}"
                                "（不影响对话）", "fatal": False}, scope)
            self.sig_log.emit(f"[自动拓扑巡检] 失败：{type(e).__name__}: {e}（不影响对话）")
        finally:
            self.sig_state.emit("就绪")
            await self._emit_services()

    # ------------------------------------------------------------ 设备管理
    async def _device_probe(self, gen: int = 0, session: str = "") -> None:
        """设备清单 + 在线探测（只读 TCP/串口枚举），结果发设备页签。

        带上 generation：探测可能排队（自动刷新 + 手动刷新叠加），旧任务的结果
        会晚于新任务返回。界面只接受最新一代，否则会「刷新完又变回旧数据」。
        session 非空时只探测本会话的设备（会话隔离）；未打开会话返回空清单。
        """
        try:
            devices = await self._services.device_probe(session=session)
            self._emit(EventType.DEVICES,
                       {"ok": True, "devices": devices,
                        "session": session, "error": "", "gen": gen},
                       self._session_scope(session))
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            self._emit(EventType.DEVICES,
                       {"ok": False, "devices": [], "error": msg,
                        "session": session, "gen": gen},
                       self._session_scope(session))
            self.sig_log.emit(f"[设备管理] 探测失败：{msg}")

    # ------------------------------------------------------------ 拓扑 / 等保
    async def _topology_build(self, session: str = "") -> None:
        """合成拓扑图数据（读快照 + 设备注册表，只读本地文件，不连设备）。

        session 非空时优先读本会话的快照（session/<sid>/topology_discovered.json），
        并把节点过滤到本会话出现过的设备——拓扑页签是会话视图。
        """
        from core import topology_model

        try:
            model = await asyncio.to_thread(
                topology_model.load_topology_model, None, session)
        except Exception as e:  # noqa: BLE001
            model = {"ok": False, "nodes": [], "edges": [], "error":
                     f"{type(e).__name__}: {e}"}
        self._emit(EventType.TOPOLOGY_MODEL, {"model": model},
                   self._session_scope(session))

    async def _compliance_scan(self, keys: list, session: str = "") -> None:
        """一键安全检查：逐台拉配置跑 dengbao 规则（只读 display，线程池并发）。

        session 非空时设备池限定为本会话的 Telnet 设备（会话隔离），
        keys 是界面上选中的那批（通常就是本轮探测到的在线设备）。
        """
        from core import compliance, device_registry

        keys = {str(k) for k in keys}

        def run() -> dict:
            if session:
                devs = [d for d in device_registry.session_devices(session)
                        if d.get("transport") == "telnet" and d.get("host")]
            else:
                ws = device_registry.workspace_for_session(session)
                devs = [d for d in device_registry.list_devices(ws)
                        if d.get("transport") == "telnet"]
            if keys:
                picked = [d for d in devs
                          if (f"{d.get('host')}:{d.get('port')}" if d.get("host")
                              else d.get("key")) in keys]
                if picked:
                    devs = picked
            return compliance.scan_devices(devs)

        try:
            report = await asyncio.to_thread(run)
        except Exception as e:  # noqa: BLE001
            report = {"results": [], "errors": [f"{type(e).__name__}: {e}"],
                      "generated": ""}
            self.sig_log.emit(f"[等保检查] 失败：{type(e).__name__}: {e}")
        self._emit(EventType.COMPLIANCE, {"report": report},
                   self._session_scope(session))

    # ------------------------------------------------------------ 配置快照
    async def _config_collect(self, payload: dict) -> None:
        """采集一台设备的配置并落库（Phase 8 / P8-02）。

        设备必须在当前会话或当前工作区的清单里——不接受界面传来的任意地址，
        否则「配置快照」会变成一条可以写任意设备的后门。采集失败不产生文件，
        GUI 只拿到 error，不会看到「成功但内容为空」的假快照。
        """
        from core import config_collect, config_snapshot, device_registry

        key = str(payload.get("device") or "").strip()
        sid = str(payload.get("session") or "")
        kind = str(payload.get("config_kind") or "running")
        trigger = str(payload.get("trigger") or "gui")
        scope = self._session_scope(sid)

        def run() -> dict:
            if sid:
                devs = device_registry.session_devices(sid)
                if not devs:
                    devs = device_registry.list_devices(
                        device_registry.workspace_for_session(sid))
            else:
                devs = device_registry.list_devices(
                    device_registry.workspace_for_session(""))
            device = None
            for d in devs:
                if str(d.get("key") or "") == key:
                    device = d
                    break
            if device is None:
                for d in devs:
                    addr = (f"{d.get('host')}:{d.get('port')}" if d.get("host")
                            else str(d.get("serial_port") or ""))
                    if addr and addr == key:
                        device = d
                        break
            if device is None:
                raise LookupError(f"设备不在当前会话/工作区清单内：{key or '（未指定）'}")
            ws = str(device.get("workspace_id")
                     or device_registry.workspace_for_session(sid))
            repo = config_snapshot.ConfigRepository()
            return config_collect.collect_and_save(
                repo, device, workspace_id=ws, session_id=sid, kind=kind,
                trigger=trigger)

        self.sig_log.emit(f"[配置] 开始采集（{kind}）：{key or '未指定设备'}")
        try:
            record = await asyncio.to_thread(run)
        except Exception as e:  # noqa: BLE001  采集/落库失败都要让界面看到原因
            msg = f"{type(e).__name__}: {e}"
            self.sig_log.emit(f"[配置] 采集失败：{msg}")
            self._emit(EventType.CONFIG_SNAPSHOT,
                       {"ok": False, "device_key": key, "kind": kind,
                        "error": msg, "snapshot": None}, scope)
            return
        meta = config_snapshot.meta_of(record)
        self.sig_log.emit(f"[配置] 已保存快照 {meta['snapshot_id'][:8]}"
                          f"（{meta['line_count']} 行，{meta['source']}）")
        self._emit(EventType.CONFIG_SNAPSHOT,
                   {"ok": True, "device_key": meta["device_id"], "kind": kind,
                    "error": "", "snapshot": meta}, scope)

    # ------------------------------------------------------------ 控制台命令
    async def _command(self, p: dict) -> None:
        name = p.get("name", "")
        try:
            if name == "rebuild":
                self.sig_state.emit("重建索引…")
            result = await self._commands.dispatch(
                name, arg=p.get("arg", ""), tool=p.get("tool", ""),
                args=p.get("args") or {})
            if result.reset_history:
                self._history.clear()
                return
            self._emit(EventType.COMMAND_RESULT,
                       {"name": result.name, "text": result.text})
            if result.refresh_services:
                await self._emit_services()
        except Exception as e:
            self._emit(EventType.COMMAND_RESULT,
                       {"name": name,
                        "text": f"命令执行失败：{type(e).__name__}: {e}"})

    async def _vision_report(self) -> str:
        return await self._services.vision_report()

    async def _probe_report(self) -> str:
        return await self._services.provider_probe_report()

    # ------------------------------------------------------------ 其它
    async def _start_local(self, with_vision: bool) -> None:
        self.sig_state.emit("启动本地 llama-server（加载模型可能较慢）…")
        try:
            started, running = await self._services.start_local(with_vision)
            self.sig_log.emit("本地 llama-server 已就绪" if self._local.running
                              else "本地 llama-server 启动未成功")
            if not started and self._local.running:
                self.sig_log.emit("（复用了已在运行的实例）")
        except Exception as e:
            self._emit(EventType.ERROR,
                       {"text": f"本地服务启动失败：{type(e).__name__}: {e}",
                        "fatal": False})
        await self._emit_services()

    def _set_provider(self, name: str) -> None:
        try:
            prov = set_active(name)
        except KeyError as e:
            self._emit(EventType.ERROR,
                       {"text": str(e.args[0] if e.args else e), "fatal": False})
            return
        # 记住选择：默认写 %USERPROFILE%\.networkclaw\networkclaw.json，重启自动还原
        try:
            from core import user_config

            user_config.set_active_model(prov.name)
        except OSError as e:
            self.sig_log.emit(f"[警告] 模型选择未能持久化：{e}")
        self.sig_log.emit(f"已切换到 {prov.label}（{prov.model}）")
        self._emit(EventType.PROVIDERS, {"providers": provider_summary()})
        if prov.needs_key and not prov.api_key_value:
            self.sig_log.emit(f"[警告] 该提供方还没有 API Key，请设置环境变量 "
                              f"{prov.api_key_env or 'DEEPSEEK_API_KEY'}，或在设置里填写")
        if prov.kind == "local" and not self._local.running:
            self.sig_log.emit("[提示] 本地模型尚未启动，可在侧边栏点「启动本地模型」")

    def _set_key(self, key: str, alt_key: str = "", provider: str = "") -> None:
        """保存主 Key / 备用 Key：写入用户配置（持久化）并同步到进程环境变量。

        provider 为目标提供方（DeepSeek / 智谱 / Kimi 各存各的）；不传时按
        DeepSeek 处理，兼容旧调用点。
        """
        key = (key or "").strip()
        alt_key = (alt_key or "").strip()
        if not key and not alt_key:
            self._emit(EventType.COMMAND_RESULT, {"name": "key", "text": "密钥为空，未做修改"})
            return
        try:
            prov = get_provider(provider or "deepseek-flash")
        except KeyError:
            self._emit(EventType.COMMAND_RESULT, {"name": "key", "text": f"未知提供方 {provider}，密钥未保存"})
            return
        if not prov.needs_key:
            self._emit(EventType.COMMAND_RESULT, {"name": "key", "text": f"{prov.label} 无需密钥，已忽略"})
            return

        saved = "仅本次运行有效"
        try:
            from core import user_config

            path = None
            if key:
                path = user_config.set_api_key(prov.name, key,
                                               api_key_env=prov.api_key_env)
            if alt_key:
                path = user_config.set_api_key_alt(prov.name, alt_key,
                                                   api_key_alt_env=prov.api_key_alt_env)
            if path is not None:
                saved = f"已持久化到 {path}"
        except OSError as e:
            saved = f"持久化失败（{e}），仅本次运行有效"
        load_providers(refresh=True)
        self._emit(EventType.PROVIDERS, {"providers": provider_summary()})
        which = "/".join(x for x, ok in (("主 Key", key), ("备用 Key", alt_key)) if ok)
        self._emit(EventType.COMMAND_RESULT, {"name": "key", "text": f"已设置 {prov.name} 的 {which}（{saved}）"})
