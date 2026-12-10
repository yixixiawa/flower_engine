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
    1. 模型 token 走 on_think / on_answer 回调 → sig_think / sig_answer（打字机效果）
    2. 其余 print（检索过程、工具调用、警告）走 GUI 的 stdout 重定向 → 运行日志页签
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import queue
import time
import traceback
from dataclasses import dataclass, field

from PyQt6.QtCore import QThread, pyqtSignal

from core.agent import RequestCancelled, SessionDrifted, run_agent
from core.conversation_service import ConversationService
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

    sig_log = pyqtSignal(str)                 # 运行日志（含被重定向的 print）
    sig_state = pyqtSignal(str)               # 状态栏文字
    sig_ready = pyqtSignal(dict)              # 初始化完成（工具清单/提供方/服务状态）
    sig_think = pyqtSignal(str, str)          # (sid, 思考片段)
    sig_answer = pyqtSignal(str, str)         # (sid, 回答片段)
    sig_output_begin = pyqtSignal(str, str)   # (sid, "think" | "answer")
    sig_answer_done = pyqtSignal(str, dict)   # 最终回答 + 元信息
    sig_stats = pyqtSignal(dict)              # 一次生成的 token 统计
    sig_error = pyqtSignal(str)
    sig_confirmation_required = pyqtSignal(dict)
    sig_busy = pyqtSignal(bool)
    sig_result = pyqtSignal(str, str)         # (命令名, 文本结果) → 控制台
    sig_services = pyqtSignal(dict)           # 服务状态快照
    sig_providers = pyqtSignal(list)          # 提供方列表
    sig_topology = pyqtSignal(str)            # 自动拓扑巡检结果（显示为对话气泡）
    sig_devices = pyqtSignal(object, int)     # {"ok","devices","error"} + generation
    sig_topology_model = pyqtSignal(object)   # 拓扑图数据 {ok,nodes,edges,error}
    sig_compliance = pyqtSignal(object)       # 等保扫描报告 {results,errors,generated}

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
        self._stats_total = {"output_tokens": 0, "think": 0, "answer": 0}
        self.booted = False
        self._stop_requested = False
        self._confirmation_waiters: dict[str, asyncio.Future] = {}
        # 流式片段节流：模型 token 逐片段回调，若每片段都 emit 一个信号，GUI 主线程
        # 渲染卡顿时跨线程事件队列会堆积成百上千条（打字机滞后、事件泵高负载）。
        # 节流器把信号量从「与 token 数成正比」压到「与时间成正比」（50ms 一条封顶）。
        self._stream = StreamThrottle(
            self._emit_stream, interval=0.05,
            loop_fn=lambda: self._loop)

    def _emit_stream(self, sid: str, think: str, answer: str) -> None:
        if think:
            self.sig_think.emit(sid, think)
        if answer:
            self.sig_answer.emit(sid, answer)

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
            self.sig_error.emit(f"后台线程异常退出：{type(e).__name__}: {e}")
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
            self.sig_error.emit(f"初始化失败：{type(e).__name__}: {e}")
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
                    self.sig_error.emit(f"{type(e).__name__}: {e}")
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
            self.sig_providers.emit(provider_summary())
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
        self.sig_providers.emit(provider_summary())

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
        self.sig_ready.emit({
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
        self.sig_services.emit(await self._services_snapshot())

    # ------------------------------------------------------------ 流式回调
    def _on_think(self, sid: str, piece: str) -> None:
        self._stream.push(sid, "think", piece)

    def _on_answer(self, sid: str, piece: str) -> None:
        self._stream.push(sid, "answer", piece)

    def _on_stats(self, result: ChatResult) -> None:
        self._stats_total["output_tokens"] += result.output_tokens
        self._stats_total["think"] += result.think_chunks
        self._stats_total["answer"] += result.answer_chunks
        self.sig_stats.emit({
            "tag": result.tag,
            "output_tokens": result.output_tokens,
            "think": result.think_chunks,
            "answer": result.answer_chunks,
            "total_tokens": result.total_tokens,
            "server_side": bool(result.usage),
            "cumulative": dict(self._stats_total),
        })

    # ------------------------------------------------------------ 提问
    async def _ask(self, p: dict) -> None:
        text = (p.get("text") or "").strip()
        images = [str(i) for i in (p.get("images") or []) if i]
        if not text and not images:
            return

        self.sig_busy.emit(True)
        started = time.time()
        # 【任务上下文快照（传值冻结）】本轮任务从启动到结束只认这份快照：
        # 用户中途切模式 / 换提供方 / 切会话，改动的都是 GUI 侧状态，影响不到
        # 正在跑的这一轮——旧任务的 mode/provider/sid 不会污染新上下文，
        # 新选择也不会倒灌进旧任务（submit 时 payload 已是独立字典，这里再显式
        # 拍一份不可变快照，杜绝后续代码误用 p 里的可变引用）。
        ctx = {
            "sid": str(p.get("sid") or "default"),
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
        request_ctx: RequestContext | None = None
        route_snapshot = None
        self.sig_output_begin.emit(sid, "answer")
        # 【单一 try/finally 收口】从 get_provider 到视觉桥接到模型调用全部纳入保护。
        # 旧代码里 get_provider / 视觉桥接在 try 之外：一旦它们抛异常（提供方被删、
        # 视觉模型未就绪、退出时 CancelledError），finally 不执行 → sig_busy(False)
        # 永不发出 → 发送按钮永久禁用，用户只能重启程序。
        try:
            try:
                prov = get_provider(pname)
            except KeyError as e:
                self.sig_error.emit(str(e.args[0] if e.args else e))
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
                self.sig_error.emit(str(e))
                return
            route_snapshot = decision.snapshot()
            request_ctx = RequestContext.create(
                session=sid,
                workspace_id=str(p.get("workspace_id") or "") or None,
                route=route_snapshot,
            )

            # 不看图的提供方 + 有图片 → 先本地识图，把结论以文字形式注入（多模态桥接）
            if images and not prov.supports_vision:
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
                answer, meta = await self._run_parallel(sid, text, images, p, show_thinking)
            else:
                answer, meta = await self._run_single(
                    sid, text, images, p, mode, pname, show_thinking,
                    max_rounds=ctx["max_rounds"], context=request_ctx,
                    route_snapshot=route_snapshot)
        except RequestCancelled as e:
            # 显式取消：与「会话切换」分开记录，仍不写 history / 不发 answer_done。
            self.sig_log.emit(f"[取消] {e}")
            return
        except ProviderError as e:
            self.sig_error.emit(str(e))
            self.sig_log.emit("（本次不计入会话记录，可换提供方或检查密钥/网络后重试）")
            return
        except SessionDrifted as e:
            # 用户手动切会话导致的中止：不是故障，不当异常堆栈刷屏。
            # 关键：不写 history、不发 sig_answer_done —— 两处都会把中止文本
            # 当成该会话的正常回答存盘/注入模型上下文。
            self.sig_log.emit(f"[会话] {e}")
            return
        except Exception as e:
            self.sig_error.emit(f"{type(e).__name__}: {e}")
            self.sig_log.emit(traceback.format_exc())
            return
        finally:
            # 所有路径（成功/取消/ProviderError/其它异常/CancelledError）都收口：
            # 冲刷节流缓冲、复位发送按钮、恢复状态栏、释放本请求的取消条目。
            self._stream.flush(sid)
            self.sig_busy.emit(False)
            self.sig_state.emit("就绪")
            if request_ctx is not None:
                request_ctx.release()

        meta = {**meta, "elapsed": round(time.time() - started, 1),
            "mode": mode, "sid": sid, "question": text,
            "request_id": request_ctx.request_id,
            "context_version": request_ctx.context_version,
            "workspace_id": request_ctx.workspace_id,
            "route": route_snapshot.as_dict() if route_snapshot is not None else None}
        self._last_answer = answer
        self.sig_answer_done.emit(answer, meta)
        self.submit("services") if False else None

    async def _run_single(self, sid: str, text: str, images: list[str], p: dict, mode: str,
                          pname: str, show_thinking: bool,
                          max_rounds: int = 4,
                          context: RequestContext | None = None,
                          route_snapshot=None) -> tuple[str, dict]:
        service = ConversationService(self._hub)
        result = await service.run(
            text, mode=mode, provider=pname, history=self._history,
            images=images, max_rounds=max_rounds,
            show_thinking=show_thinking, session=sid, context=context,
            route_snapshot=route_snapshot,
            on_think=lambda piece: self._on_think(sid, piece),
            on_answer=lambda piece: self._on_answer(sid, piece),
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
        self.sig_confirmation_required.emit(pending)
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

        if find_mmproj() is None:
            self.sig_log.emit("[自动拓扑巡检] 未执行：" + mmproj_hint())
            return
        self.sig_log.emit(auto_topology.notice(keyword))
        self.sig_state.emit("自动拓扑巡检：截取窗口并识读…")
        try:
            await self._ensure_vision()
            result = await asyncio.to_thread(
                auto_topology.auto_inspect, keyword, None, force, False,
                None, None, session)
            self.sig_topology.emit(auto_topology.render_result(result))
        except Exception as e:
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
            self.sig_devices.emit({"ok": True, "devices": devices,
                                   "session": session, "error": ""}, gen)
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            self.sig_devices.emit({"ok": False, "devices": [], "error": msg}, gen)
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
        self.sig_topology_model.emit(model)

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
        self.sig_compliance.emit(report)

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
            self.sig_result.emit(result.name, result.text)
            if result.refresh_services:
                await self._emit_services()
        except Exception as e:
            self.sig_result.emit(name, f"命令执行失败：{type(e).__name__}: {e}")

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
            self.sig_error.emit(f"本地服务启动失败：{type(e).__name__}: {e}")
        await self._emit_services()

    def _set_provider(self, name: str) -> None:
        try:
            prov = set_active(name)
        except KeyError as e:
            self.sig_error.emit(str(e.args[0] if e.args else e))
            return
        # 记住选择：默认写 %USERPROFILE%\.networkclaw\networkclaw.json，重启自动还原
        try:
            from core import user_config

            user_config.set_active_model(prov.name)
        except OSError as e:
            self.sig_log.emit(f"[警告] 模型选择未能持久化：{e}")
        self.sig_log.emit(f"已切换到 {prov.label}（{prov.model}）")
        self.sig_providers.emit(provider_summary())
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
            self.sig_result.emit("key", "密钥为空，未做修改")
            return
        try:
            prov = get_provider(provider or "deepseek-flash")
        except KeyError:
            self.sig_result.emit("key", f"未知提供方 {provider}，密钥未保存")
            return
        if not prov.needs_key:
            self.sig_result.emit("key", f"{prov.label} 无需密钥，已忽略")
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
        self.sig_providers.emit(provider_summary())
        which = "/".join(x for x, ok in (("主 Key", key), ("备用 Key", alt_key)) if ok)
        self.sig_result.emit("key", f"已设置 {prov.name} 的 {which}（{saved}）")
