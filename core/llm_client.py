"""LLM 客户端层：多提供方（本地 llama-server / DeepSeek 等）的流式对话调用。

职责：
- 统一 LLM 调用出口：端点、鉴权、请求体组装都按 core/providers.py 的 Provider 决定，
  其他模块不再各自硬编码 base_url / model 名
- 流式调用 chat/completions，实时打印「思考过程」与「回答」，并统计输出 token 数
- 支持 OpenAI 风格工具调用（tools / tool_calls），供 Agent 模式使用
- 提供 ThinkStreamSplitter：把 <think>...</think> 从正文流中拆出来
- 提供 run_parallel()：同一问题并行跑多个提供方（本地 + 云端 + 视觉），为「多模态并行」打底

被 core.rag（RAG 问答）、core.agent（工具调用循环）、core.vision（图像识别）共用。
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace

import requests

from core.model_router import FailureKind, classify_http
from core.providers import Provider, fallback_chain, fallback_enabled, get_provider

THINK_TAGS = ("<think>", "</think>")

#: 进程级能力探测缓存（全局状态分级：进程级基础设施缓存，非会话数据）。
#: 作用域=本进程；所有者=llm_client；生命周期=进程启动到退出；
#: 并发保护=GIL 下的 dict/set 原子读写；共享理由=只按 provider 名缓存端点与参数能力，
#: 键与值都不含 session_id、request_id 或会话内容，避免跨会话串味。
# 各提供方实际可用的请求地址（首次成功后缓存，避免每次都先撞 404）
_resolved_url: dict[str, str] = {}
# 记录哪些提供方不接受 stream_options.include_usage / temperature（400 回退后记住）
_no_stream_options: set[str] = set()
_no_sampling: set[str] = set()


class ProviderError(RuntimeError):
    """调用模型提供方失败，message 里带用户可读的原因与修复建议。

    额外带两个标记，供上层决定「要不要换个提供方再试」：
        retryable  换一条路（备用 Key / 备用提供方）有意义吗（鉴权、限流、
                   余额、连不上、5xx 都是 True；参数内容本身不合法也先试，由调用方决定）
        auth       是否属于密钥问题（主 Key 被拒时优先试备用 Key）
    """

    def __init__(self, message: str, *, status: int | None = None,
                 retryable: bool = True, auth: bool = False,
                 kind: FailureKind = FailureKind.UNKNOWN):
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.auth = auth
        #: Phase 5 / P5-05：失败分类。默认 UNKNOWN 保持旧调用方行为不变。
        self.kind = kind


#: 进程级统计钩子（全局状态分级：进程级基础设施，非会话数据）。
#: 作用域=本进程；所有者=GUI；生命周期=GUI 运行期注册/清除；
#: 并发保护=GUI 主线程单写；共享理由=回调只接收当次 ChatResult，
#: 事件本身带 request scope（见 core/event_identity.py），不记录当前会话指针。
# 统计钩子：GUI 用它在每次生成结束后拿到 token 统计，而不用解析 stdout
_stats_hook: "Callable[[ChatResult], None] | None" = None


def set_stats_hook(hook: "Callable[[ChatResult], None] | None") -> None:
    """注册/清除统计钩子（每进程一个，传 None 清除）"""
    global _stats_hook
    _stats_hook = hook


def _provider_tag(provider: Provider) -> str:
    return f"{provider.label}（{provider.model}）"


def _friendly_http_error(provider: Provider, status: int, body: str) -> ProviderError:
    """把 HTTP 错误翻译成可操作的提示（密钥、余额、限流、端点）"""
    snippet = (body or "").strip()[:300]
    if status in (401, 403):
        tip = (f"鉴权失败（HTTP {status}）。请检查 API Key：环境变量 "
               f"{provider.key_hint} 或 config/llm.json 中的 api_key。")
    elif status == 402:
        tip = "账户余额不足（HTTP 402），请到平台充值后重试。"
    elif status == 429:
        tip = "请求过于频繁（HTTP 429），请稍后重试或降低并发。"
    elif status == 404:
        tip = (f"接口地址不存在（HTTP 404）：{provider.chat_urls[0]}。"
               "请核对 config/llm.json 里的 base_url。")
    elif status == 400:
        tip = "请求被拒绝（HTTP 400），通常是参数不被该模型支持。"
    elif status >= 500:
        tip = f"服务端错误（HTTP {status}），可稍后重试。"
    else:
        tip = f"请求失败（HTTP {status}）。"
    kind = classify_http(status, snippet)
    # 参数类错误（上下文超限、请求本身不合法）换一家也不会变好，别再降级；
    # 鉴权/限流/超时/5xx 仍按原有策略允许重试（换 Key 或换备用提供方）。
    retryable = kind not in (FailureKind.CONTEXT_OVERFLOW,
                             FailureKind.INVALID_REQUEST,
                             FailureKind.UNSUPPORTED_TOOL)
    return ProviderError(f"{_provider_tag(provider)}：{tip}\n服务端返回：{snippet}",
                         status=status, auth=status in (401, 403, 402),
                         kind=kind, retryable=retryable)


class ThinkStreamSplitter:
    """把流式输出的 content 按 <think>...</think> 标签拆成「思考」与「回答」两部分。

    兼容标签被拆散在多个 chunk 之间的情况。
    """

    def __init__(self):
        self.in_think = False
        self._pending = ""  # 可能是不完整标签的尾巴

    def feed(self, text: str):
        """输入一段 content，返回 [(is_thinking, piece), ...]"""
        pieces = []
        buf = self._pending + text
        pos = 0
        while pos < len(buf):
            if self.in_think:
                idx = buf.find(THINK_TAGS[1], pos)
                if idx == -1:
                    # 没找到闭合标签；若尾部可能是不完整标签则先扣留
                    safe, hold = self._split_safe(buf, pos)
                    if safe:
                        pieces.append((True, safe))
                    self._pending = hold
                    return pieces
                if idx > pos:
                    pieces.append((True, buf[pos:idx]))
                self.in_think = False
                pos = idx + len(THINK_TAGS[1])
            else:
                idx = buf.find(THINK_TAGS[0], pos)
                if idx == -1:
                    safe, hold = self._split_safe(buf, pos)
                    if safe:
                        pieces.append((False, safe))
                    self._pending = hold
                    return pieces
                if idx > pos:
                    pieces.append((False, buf[pos:idx]))
                self.in_think = True
                pos = idx + len(THINK_TAGS[0])
        self._pending = ""
        return pieces

    @staticmethod
    def _split_safe(buf: str, start: int):
        """从 start 开始，把可能是不完整标签前缀的尾部扣留住"""
        tail_candidates = max(len(THINK_TAGS[1]), len(THINK_TAGS[0])) - 1
        end = len(buf)
        for k in range(1, min(tail_candidates, len(buf) - start) + 1):
            tail = buf[end - k:]
            if THINK_TAGS[0].startswith(tail) or THINK_TAGS[1].startswith(tail):
                end = end - k
                break
        if end <= start:
            return "", buf[start:]
        return buf[start:end], buf[end:]


@dataclass
class ChatResult:
    """一次（流式）对话的结果"""

    content: str
    tool_calls: list[dict]
    usage: dict | None
    think_chunks: int
    answer_chunks: int
    provider: str = ""          # 提供方标识（local / deepseek-flash / glm-4.6 …）
    model: str = ""             # 实际调用的模型名
    tools_dropped: bool = False  # 该提供方不支持工具调用，已忽略 tools 参数
    fallback_from: str = ""     # 非空表示「原提供方失败，已自动切到本提供方」
    key_slot: str = "主"        # 实际生效的密钥槽位：主 / 备用（本地提供方为「本地」）

    @property
    def output_tokens(self) -> int:
        """输出 token 数：优先服务端 usage，否则用输出块数近似"""
        if self.usage:
            return self.usage.get("completion_tokens", self.think_chunks + self.answer_chunks)
        return self.think_chunks + self.answer_chunks

    @property
    def total_tokens(self) -> int:
        if self.usage:
            return self.usage.get("total_tokens", 0) or 0
        return 0

    @property
    def stats_note(self) -> str:
        return "（服务端统计）" if self.usage else "（按输出块近似）"

    @property
    def tag(self) -> str:
        return f"{self.provider}/{self.model}" if self.provider else self.model


def _build_payload(messages: list[dict], provider: Provider, tools: list[dict] | None,
                   temperature: float | None, tools_dropped: list[bool]) -> dict:
    """按提供方能力组装请求体（不支持的能力一律不塞进去，避免 400）"""
    payload: dict = {
        "model": provider.model,
        "messages": messages,
        "stream": True,
    }
    if provider.supports_sampling and temperature is not None and provider.name not in _no_sampling:
        # 降低随机性，让回答更忠实于检索内容
        payload["temperature"] = temperature
    if provider.supports_stream_options and provider.name not in _no_stream_options:
        payload["stream_options"] = {"include_usage": True}

    if tools:
        if provider.supports_tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        else:
            tools_dropped.append(True)

    if provider.extra_body:
        for k, v in provider.extra_body.items():
            payload.setdefault(k, v)
    return payload


def _payload_variants(payload: dict, provider: Provider) -> list[dict]:
    """400 时的降级候选：先去掉 stream_options，再去掉 temperature，最后连 extra_body 也去掉。

    最后一步是给备用提供方兜底的：像 thinking / enable_thinking 这类厂商私有字段
    一旦不被接受就是 400，而模型本身完全可用——不能因为一个可选参数就判定整个
    提供方不可用。
    """
    variants = [payload]
    if "stream_options" in payload:
        v = {k: val for k, val in payload.items() if k != "stream_options"}
        variants.append(v)
    if "temperature" in payload:
        base = variants[-1]
        variants.append({k: val for k, val in base.items() if k != "temperature"})
    if provider.extra_body:
        base = variants[-1]
        dropped = {k: val for k, val in base.items()
                   if k not in (provider.extra_body or {})}
        variants.append(dropped)
    # 去重
    seen, out = set(), []
    for v in variants:
        key = json.dumps(sorted(v.keys()))
        if key not in seen:
            seen.add(key)
            out.append(v)
    return out


def _post_stream(provider: Provider, payload: dict, timeout: int):
    """带端点回退与参数降级的一次流式请求，返回已确认可用的响应对象"""
    urls = provider.chat_urls
    cached = _resolved_url.get(provider.name)
    if cached:
        urls = [cached] + [u for u in urls if u != cached]

    last_error: ProviderError | None = None
    for url in urls:
        variants = _payload_variants(payload, provider)
        for idx, body in enumerate(variants):
            try:
                resp = requests.post(url, json=body, headers=provider.headers(),
                                     stream=True, timeout=timeout)
            except requests.RequestException as e:
                hint = ""
                if provider.kind == "local":
                    hint = ("\n本地 llama-server 未启动？请运行 `python main.py`，"
                            "或先执行 `python -m core.llama_start` 启动服务。")
                kind = (FailureKind.TIMEOUT if isinstance(e, requests.Timeout)
                        else FailureKind.UNAVAILABLE)
                raise ProviderError(f"{_provider_tag(provider)}：连接失败 "
                                    f"{type(e).__name__}: {e}{hint}", kind=kind) from e

            if resp.status_code == 200:
                _resolved_url[provider.name] = url
                if idx > 0:  # 降级生效，记住别再塞不被支持的参数
                    if "stream_options" in payload and "stream_options" not in body:
                        _no_stream_options.add(provider.name)
                        print(f"[提示] {provider.name} 不接受 stream_options，已自动降级")
                    if "temperature" in payload and "temperature" not in body:
                        _no_sampling.add(provider.name)
                        print(f"[提示] {provider.name} 不接受 temperature，已自动降级")
                return resp

            text = ""
            try:
                text = resp.text
            except Exception:
                pass
            resp.close()

            if resp.status_code == 400 and idx < len(variants) - 1:
                continue  # 换一种参数组合再试
            if resp.status_code == 404 and url != urls[-1]:
                last_error = _friendly_http_error(provider, 404, text)
                break  # 换下一个端点
            raise _friendly_http_error(provider, resp.status_code, text)

    raise last_error or ProviderError(f"{_provider_tag(provider)}：没有可用的请求地址")


# 说明：这里曾有一个只有 docstring 的旧 stream_chat 定义（被下方同名函数覆盖），
# Phase 5 清理掉，避免维护时改错函数。真正的实现见本文件下方的 stream_chat。


def _provider_with_key(prov: Provider, slot: str) -> Provider:
    """把「主/备用」槽位的密钥固化进 Provider 副本。

    备用 Key 必须写进 api_key 并**清空 api_key_env**：`api_key_value` 是环境变量
    优先的，不清空的话主 Key（env）会把备用 Key 盖掉，切换等于没做。
    """
    if slot != "备用":
        return prov
    return replace(prov, api_key=prov.api_key_alt_value,
                   api_key_env="", api_key_alt="", api_key_alt_env="")


def _attempt_plan(prov: Provider, allow_fallback: bool) -> list[tuple[Provider, str]]:
    """算出尝试序列 [(提供方, 密钥槽位)]。

    槽位为 "" 表示「该提供方需要 Key 但一个都没有」——照样排进队列，轮到它时
    抛一条可读错误；这样「主提供方没配 Key 但有备用提供方」也不会被判死。
    """
    chain = [prov]
    if allow_fallback and fallback_enabled():
        chain.extend(fallback_chain(prov))
    plan: list[tuple[Provider, str]] = []
    for cand in chain:
        keys = cand.key_candidates()
        if not keys:
            plan.append((cand, "本地" if cand.kind == "local" else ""))
            continue
        plan.extend((cand, slot) for slot, _ in keys)
    return plan


def _short_reason(err: Exception) -> str:
    text = (str(err).strip().splitlines() or [""])[0]
    return text if len(text) <= 80 else text[:77] + "…"


def _aggregate_errors(prov: Provider, tried: list[str], errors: list[str]) -> ProviderError:
    """把多轮失败收敛成一条错误（单条时原样返回，免得信息被稀释）"""
    if len(errors) == 1:
        return ProviderError(errors[0], retryable=False)
    head = (f"{prov.label} 及其备用提供方全部调用失败"
            f"（依次尝试：{' → '.join(tried)}）")
    return ProviderError(head + "\n\n" + "\n\n".join(errors), retryable=False)


def _stream_once(messages: list[dict], prov: Provider, tools: list[dict] | None,
                 temperature: float | None, show_thinking: bool, show_answer: bool,
                 timeout: int,
                 on_think: "Callable[[str], None] | None",
                 on_answer: "Callable[[str], None] | None",
                 state: dict, fallback_from: str = "",
                 key_slot: str = "主", session_id: str = "",
                 request_id: str = "") -> ChatResult:
    """对一个具体提供方（已绑好密钥）跑一次流式请求。

    `state["emitted"]` 记账「已经吐给用户多少片」：中途失败时上层据此判断能否
    安全地换提供方重来（已经吐过字就不能重来，否则回答会拼接错乱）。
    """
    _started = time.time()
    tools_dropped: list[bool] = []
    payload = _build_payload(messages, prov, tools, temperature, tools_dropped)
    if tools_dropped:
        print(f"[提示] {prov.name} 不支持工具调用，本次已忽略 tools（将直接回答）")

    answer_parts: list[str] = []
    think_chunks = 0
    answer_chunks = 0
    usage = None
    tool_buf: dict[int, dict] = {}  # index -> {"id", "name", "arguments"}
    printed_header = {"think": False, "answer": False}
    tag_splitter = ThinkStreamSplitter()

    def _emit_thinking(piece: str):
        if not piece:
            return
        if on_think is not None:
            state["emitted"] += 1
            on_think(piece)
            return
        if not show_thinking:
            return
        if not printed_header["think"]:
            print("\n———— 模型思考过程 ————")
            printed_header["think"] = True
        state["emitted"] += 1
        print(piece, end="", flush=True)

    def _emit_answer(piece: str):
        if not piece:
            return
        if on_answer is not None:
            state["emitted"] += 1
            on_answer(piece)
            return
        if not show_answer:
            return
        if not printed_header["answer"]:
            print("\n\n———— 回答 ————" if printed_header["think"] else "\n———— 回答 ————")
            printed_header["answer"] = True
        state["emitted"] += 1
        print(piece, end="", flush=True)

    resp = _post_stream(prov, payload, timeout)
    with resp:
        # 流式响应头多为 text/event-stream 且不带 charset，requests 会按 ISO-8859-1 解码，
        # 导致中文（模型回答、思考过程、工具参数）全部乱码，因此这里按字节读取自行解码。
        for raw_line in resp.iter_lines(decode_unicode=False):
            if not raw_line:
                continue
            line = (raw_line.decode("utf-8", errors="replace")
                    if isinstance(raw_line, bytes) else raw_line)
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if data == "[DONE]":
                break
            try:
                chunk = json.loads(data)
            except json.JSONDecodeError:
                continue

            if chunk.get("usage"):
                usage = chunk["usage"]

            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}

            # 工具调用：流式分片累积（同一 index 的 arguments 需要拼接）
            for call in delta.get("tool_calls") or []:
                idx = call.get("index", 0)
                slot = tool_buf.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                if call.get("id"):
                    slot["id"] = call["id"]
                func = call.get("function") or {}
                if func.get("name"):
                    slot["name"] = func["name"]
                if func.get("arguments"):
                    slot["arguments"] += func["arguments"]

            # 方式一：reasoning_content 字段（DeepSeek / GLM / Kimi 思考模式、llama.cpp --jinja）
            reasoning = delta.get("reasoning_content")
            if reasoning:
                think_chunks += 1
                _emit_thinking(reasoning)

            content = delta.get("content")
            if content:
                # 方式二：思考内容以 <think>...</think> 内嵌在 content 中
                for is_think, piece in tag_splitter.feed(content):
                    if is_think:
                        think_chunks += 1
                        _emit_thinking(piece)
                    else:
                        answer_chunks += 1
                        answer_parts.append(piece)
                        _emit_answer(piece)

    tool_calls = [
        {
            "id": slot["id"] or f"call_{idx}",
            "type": "function",
            "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
        }
        for idx, slot in sorted(tool_buf.items())
        if slot["name"]
    ]

    result = ChatResult(
        content="".join(answer_parts),
        tool_calls=tool_calls,
        usage=usage,
        think_chunks=think_chunks,
        answer_chunks=answer_chunks,
        provider=prov.name,
        model=prov.model,
        tools_dropped=bool(tools_dropped),
        fallback_from=fallback_from,
        key_slot=key_slot,
    )

    # 运行日志：每次调用都留痕，供复盘与微调数据集导出（失败也要记）
    try:
        from core import run_log

        note = f"fallback_from={fallback_from}" if fallback_from else ""
        if key_slot == "备用":
            note = (note + " " if note else "") + "key=备用"
        run_log.log_call(session_id=session_id, request_id=request_id,
                         messages=messages, result=result,
                         elapsed=time.time() - _started, note=note)
    except Exception:
        pass  # 日志绝不能影响主流程
    return result


def stream_chat(messages: list[dict], tools: list[dict] | None = None,
                temperature: float | None = 0.1, show_thinking: bool = True,
                show_answer: bool = True, timeout: int | None = None,
                provider: str | Provider | None = None,
                on_think: "Callable[[str], None] | None" = None,
                on_answer: "Callable[[str], None] | None" = None,
                allow_fallback: bool = True, session_id: str = "",
                request_id: str = "") -> ChatResult:
    """流式对话调用（支持本地与云端提供方，失败时自动降级）。

    Args:
        messages: OpenAI 风格消息列表
        tools: OpenAI 风格工具定义；提供方不支持工具调用时会被忽略并置 tools_dropped
        temperature: 采样温度；None 或不支持采样的模型会省略该参数
        show_thinking: 是否实时打印思考过程（reasoning_content 字段或 <think> 标签）
        show_answer: 是否实时逐 token 打印回答正文（False 时只收集不打印）
        timeout: 请求超时秒数；默认取提供方配置
        provider: 提供方名称或对象；默认用当前激活的提供方
        on_think: 思考片段的回调（GUI 用）。**给了回调就不再往 stdout 打印**，
                  由调用方决定怎么呈现（避免同一份内容既上屏又进日志）
        on_answer: 回答片段的回调（GUI 用），语义同上
        allow_fallback: 是否允许在主提供方失败时自动换「备用 Key / 备用提供方」。
                  单次任务里显式指定了提供方且希望严格报错时可置 False。
        session_id / request_id: fixplan6 Phase 2 运行日志身份，由 Agent 从冻结的
                  RequestContext 透传；缺省为空表示 CLI / 辅助调用（日志安全落到
                  default），本模块绝不读进程级会话指针。

    Returns:
        ChatResult：最终回答文本、模型请求的工具调用、token 统计、提供方与模型名；
        发生过降级时 `fallback_from` / `key_slot` 会标出原提供方与实际用的密钥槽位。

    Raises:
        ProviderError: 全部路径都失败（含鉴权、余额、限流、端点、连接等可读原因）
    """
    prov = provider if isinstance(provider, Provider) else get_provider(provider)
    plan = _attempt_plan(prov, allow_fallback)
    errors: list[str] = []
    tried: list[str] = []

    for idx, (cand, slot) in enumerate(plan):
        actual = cand
        tried.append(cand.name + ("（备用 Key）" if slot == "备用" else ""))
        state = {"emitted": 0}
        try:
            if slot == "":
                raise ProviderError(
                    f"{_provider_tag(cand)}：未配置 API Key（需要 {cand.key_hint}），"
                    "可在设置里填写，或写进用户配置 / 环境变量", auth=True)
            actual = _provider_with_key(cand, slot)
            result = _stream_once(messages, actual, tools, temperature,
                                  show_thinking=show_thinking,
                                  show_answer=show_answer,
                                  timeout=timeout or cand.timeout,
                                  on_think=on_think, on_answer=on_answer,
                                  state=state,
                                  # 换 Key 不算换家：只有提供方真的换了才记 fallback_from
                                  fallback_from=(prov.name
                                                 if idx and cand.name != prov.name else ""),
                                  key_slot=slot or "主",
                                  session_id=session_id, request_id=request_id)
        except ProviderError as e:
            if state["emitted"]:
                # 已经流给用户看了：换模型重来会把两段回答拼在一起，只能如实报错
                raise
            errors.append(str(e))
            nxt = plan[idx + 1] if idx + 1 < len(plan) else None
            if not e.retryable or nxt is None:
                raise _aggregate_errors(prov, tried, errors) from e
            print(f"[降级] {actual.name} 调用失败（{_short_reason(e)}），"
                  f"改用 {nxt[0].name}"
                  + ("（备用 Key）" if nxt[1] == "备用" else ""))
            continue

        if idx:
            if cand.name != prov.name:
                print(f"[降级] 已自动切换：{prov.name} → {actual.name}")
            elif slot == "备用":
                print(f"[降级] 已改用 {actual.name} 的备用 Key")
        return result

    raise _aggregate_errors(prov, tried, errors)


# ---------------------------------------------------------------- 并行调用

@dataclass
class ParallelTask:
    """并行调用中的一路任务（一个提供方 + 一组消息）"""

    provider: str                      # 提供方名称
    messages: list[dict]
    label: str = ""                    # 结果展示用标题，默认取提供方名
    tools: list[dict] | None = None
    temperature: float | None = 0.1
    timeout: int | None = None
    _extra: dict = field(default_factory=dict)


@dataclass
class ParallelOutcome:
    """并行调用中一路的结果（成功或失败都在这）"""

    label: str
    provider: str
    model: str = ""
    result: ChatResult | None = None
    error: str = ""
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return self.result is not None


def chat_once(prompt: str | list[dict], provider: str | Provider | None = None,
              timeout: int | None = None, show_thinking: bool = False,
              temperature: float | None = 0.1, tools: list[dict] | None = None,
              show_answer: bool = False,
              on_think: "Callable[[str], None] | None" = None,
              on_answer: "Callable[[str], None] | None" = None) -> ParallelOutcome:
    """单次调用（默认不实时打印），任何异常都收敛进 ParallelOutcome，便于并行编排。

    Args:
        prompt: 纯文本问题，或完整的 OpenAI 风格消息列表
        provider: 提供方名称或对象；默认当前激活的
        on_think / on_answer: 流式片段回调，默认无（并行时多路输出会交错，通常不接）
    """
    messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
    label = provider if isinstance(provider, str) or provider is None else provider.name
    start = time.time()
    try:
        prov = provider if isinstance(provider, Provider) else get_provider(provider)
        label = prov.name
        res = stream_chat(messages, tools=tools, temperature=temperature,
                          show_thinking=show_thinking, show_answer=show_answer,
                          timeout=timeout, provider=prov,
                          on_think=on_think, on_answer=on_answer)
        return ParallelOutcome(label=label, provider=prov.name, model=prov.model,
                               result=res, elapsed=round(time.time() - start, 1))
    except Exception as e:
        return ParallelOutcome(label=str(label), provider=str(label), error=f"{type(e).__name__}: {e}",
                               elapsed=round(time.time() - start, 1))


def run_parallel(tasks: list[ParallelTask], max_workers: int | None = None,
                 show_thinking: bool = False) -> list[ParallelOutcome]:
    """并行调用多个提供方，返回与 tasks 顺序一致的结果列表。

    用于「多模态并行」：例如让本地视觉模型读拓扑图、同时让 DeepSeek 起草配置方案，
    两路互不阻塞。注意各路回答统一不实时打印（避免输出交错），由调用方按序渲染。
    """
    outcomes: list[ParallelOutcome | None] = [None] * len(tasks)

    def _run(i: int, task: ParallelTask) -> None:
        outcome = chat_once(task.messages, provider=task.provider, timeout=task.timeout,
                            tools=task.tools, temperature=task.temperature,
                            show_thinking=show_thinking)
        if not task.label:
            outcome.label = outcome.provider
        else:
            outcome.label = task.label
        outcomes[i] = outcome

    if not tasks:
        return []
    workers = max_workers or min(len(tasks), 4)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, task in enumerate(tasks):
            pool.submit(_run, i, task)
    return [o for o in outcomes if o is not None]


def render_parallel(outcomes: list[ParallelOutcome]) -> str:
    """把并行调用结果渲染成带标题的文本（供 main.py 打印/存档）"""
    blocks: list[str] = []
    for o in outcomes:
        head = f"———— [{o.label}] {o.provider}/{o.model or '?'} ｜ {o.elapsed}s ————"
        if not o.ok:
            blocks.append(f"{head}\n[失败] {o.error}")
            continue
        res = o.result
        body = (res.content or "").strip() or "（无内容）"
        if res.tools_dropped:
            body += "\n（注：该模型不支持工具调用，本轮未使用 MCP 工具）"
        if res.usage:
            body += (f"\n\n[token：输入 {res.usage.get('prompt_tokens', '?')} ＋ "
                     f"输出 {res.usage.get('completion_tokens', '?')} ＝ "
                     f"{res.usage.get('total_tokens', '?')}]")
        blocks.append(f"{head}\n{body}")
    return "\n\n".join(blocks)


def print_stats(result: ChatResult):
    """统一打印输出统计行（提供方 / 思考 / 回答 token 数）。

    同时触发可选的统计钩子：桌面端靠它拿到 token 数据直接显示在界面上，
    而不必去解析 stdout 文本（GUI 的 print 还会被重定向，解析不可靠）。
    """
    if _stats_hook is not None:
        try:
            _stats_hook(result)
        except Exception:
            pass  # 统计不该影响任何主流程
    tag = f"{result.tag} ｜ " if result.tag else ""
    print(
        f"\n\n[{tag}输出 token 数：{result.output_tokens}{result.stats_note}"
        f" ｜ 思考 {result.think_chunks} ＋ 回答 {result.answer_chunks}]"
    )


if __name__ == "__main__":
    # 单模型连通性自检（不启动 main.py，用来快速验证 DeepSeek 密钥是否可用）
    #   python -m core.llm_client --ask "你好"
    #   python -m core.llm_client --provider deepseek --ask "用一句话说明 VLAN 的作用"
    #   python -m core.llm_client --all --ask "1+1=?"        # 所有已配置的提供方各问一次
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="LLM 单模型自检（验证提供方与密钥）")
    parser.add_argument("--provider", default=None, help="提供方名称，默认当前激活项")
    parser.add_argument("--all", action="store_true", help="对所有已配置的提供方各问一次")
    parser.add_argument("--ask", default="用一句话介绍你自己", help="要提问的内容")
    parser.add_argument("--no-thinking", action="store_true", help="不打印思考过程")
    args = parser.parse_args()

    from core.providers import configured_providers, get_provider, list_providers

    if args.all:
        targets = configured_providers()
        if not targets:
            print("没有已配置可用的提供方")
            sys.exit(1)
    else:
        try:
            targets = [get_provider(args.provider)]
        except KeyError as e:
            print(e.args[0] if e.args else e)
            print("可用：", ", ".join(p.name for p in list_providers()))
            sys.exit(1)

    failed = 0
    for prov in targets:
        print(f"\n================ {prov.name}（{prov.model}）================")
        if prov.needs_key and not prov.api_key_value:
            print(f"[跳过] 未配置 API Key（环境变量 {prov.api_key_env or 'DEEPSEEK_API_KEY'}）")
            failed += 1
            continue
        try:
            result = stream_chat(
                [{"role": "user", "content": args.ask}],
                show_thinking=not args.no_thinking, show_answer=True, provider=prov)
            print_stats(result)
            print(f"[OK] {prov.name} 调用成功")
        except ProviderError as e:
            print(f"[失败] {e}")
            failed += 1
        except Exception as e:
            print(f"[失败] {type(e).__name__}: {e}")
            failed += 1
    sys.exit(1 if failed else 0)
