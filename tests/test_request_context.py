"""fixplan1 Phase 3 — SessionContext 请求级隔离测试。

重点验证：运行中 Agent 的身份（workspace/session）只认冻结的 RequestContext，
GUI 切会话不会改变它；两个交错请求各自读写自己的 Skill / 设备记忆 / 工具参数；
取消一个请求不影响另一个。

全部离线：假 hub + 假 LLM + 临时 session 目录，不碰真实设备/网络。
"""
import asyncio
import dataclasses
import json

import pytest

from core import agent as ag
from core.agent import RequestCancelled, run_agent
from core.request_context import RequestContext


class FakeHub:
    """记录每次工具调用的 session/workspace 注入值与参数。

    props 模拟工具 schema 声明的参数：可信身份只能注入声明过的键，
    否则 FastMCP/pydantic 会报 Unexpected keyword argument（真实回归）。
    """

    def __init__(self, name="exec_telnet_command", props=None):
        self.name = name
        self.props = (list(props) if props is not None
                      else ["command", "session", "workspace_id"])
        self.calls = []

    def openai_tools(self):
        return [{"type": "function",
                 "function": {"name": self.name,
                              "parameters": {
                                  "type": "object",
                                  "properties": {p: {"type": "string"}
                                                 for p in self.props}}}}]

    async def call_tool(self, name, args, session=None):
        self.calls.append({"name": name, "args": dict(args), "session": session})
        return "结果"


class FakeResult:
    def __init__(self, content="", tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []
        self.model = "fake"
        self.provider = "local"
        self.think_chunks = 0
        self.answer_chunks = 1
        self.usage = {}


def _tool_call(args, call_id="c1", name="exec_telnet_command"):
    return {"id": call_id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(args, ensure_ascii=False)}}


@pytest.fixture()
def patch_llm(monkeypatch):
    """把 stream_chat 换成脚本化假实现；返回 (calls, gate) —— gate 可阻塞指定轮。"""

    def make(script, gate=None):
        calls = []

        def fake_stream_chat(messages, tools=None, show_thinking=True, provider=None,
                             on_think=None, on_answer=None, **kwargs):
            idx = len(calls)
            system = messages[0]["content"] if messages else ""
            calls.append({"messages": [dict(m) for m in messages], "system": system})
            if gate is not None:
                gate(idx)
            return script[min(idx, len(script) - 1)]

        monkeypatch.setattr(ag, "stream_chat", fake_stream_chat)
        monkeypatch.setattr(ag, "print_stats", lambda r: None)
        return calls

    return make


@pytest.fixture(autouse=True)
def quiet_runlog(monkeypatch):
    monkeypatch.setenv("NETWORKCLAW_RUNLOG", "0")


# ---------------------------------------------------------------- RequestContext 本身

def test_context_is_frozen_and_has_unique_ids():
    a = RequestContext.create(session="s1", workspace_id="ws-a")
    b = RequestContext.create(session="s1", workspace_id="ws-a")
    assert a.request_id != b.request_id, "每个请求应有唯一 request_id"
    assert a.context_version != b.context_version, "上下文版本应递增"
    assert a.session_id == "s1" and a.workspace_id == "ws-a"
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.session_id = "s2"


def test_context_defaults_workspace_from_session(monkeypatch):
    """未显式给 workspace 时，由 session 反查；查不到落 default，不隐式访问全局。"""
    monkeypatch.setattr("core.device_registry.workspace_for_session",
                        lambda sid: "ws-from-session")
    ctx = RequestContext.create(session="s1")
    assert ctx.workspace_id == "ws-from-session"


def test_cancel_one_request_does_not_affect_another():
    a = RequestContext.create(session="A", workspace_id="ws-a")
    b = RequestContext.create(session="B", workspace_id="ws-b")
    assert not a.cancelled() and not b.cancelled()
    a.cancel()
    assert a.cancelled(), "取消 A 后 A 应标记为已取消"
    assert not b.cancelled(), "取消 A 绝不能影响 B"
    a.release()
    b.release()


# ---------------------------------------------------------------- 交错请求隔离

@pytest.mark.anyio
async def test_interleaved_requests_keep_own_session_on_tools(patch_llm):
    """A、B 两个请求交错执行：各自的工具调用都带自己的 session，互不串线。"""
    # 两段脚本按调用次序拼接：A 用前两条（tool_call → 收口），B 用后两条
    patch_llm([
        FakeResult(content="", tool_calls=[_tool_call({"command": "display A"})]),
        FakeResult(content="A 完成"),
        FakeResult(content="", tool_calls=[_tool_call({"command": "display B"})]),
        FakeResult(content="B 完成"),
    ])

    hub_a = FakeHub()
    ctx_a = RequestContext.create(session="A", workspace_id="ws-a")
    assert await run_agent("A", hub_a, context=ctx_a) == "A 完成"
    assert hub_a.calls[0]["session"] == "A"
    assert hub_a.calls[0]["args"]["session"] == "A"
    assert hub_a.calls[0]["args"]["workspace_id"] == "ws-a"

    # 第二轮请求来自 B，即便 A 的 hub 还在，B 的调用也不带 A 的影子
    hub_b = FakeHub()
    ctx_b = RequestContext.create(session="B", workspace_id="ws-b")
    assert await run_agent("B", hub_b, context=ctx_b) == "B 完成"
    assert hub_b.calls[0]["session"] == "B"
    assert hub_b.calls[0]["args"]["workspace_id"] == "ws-b"
    ctx_a.release()
    ctx_b.release()


@pytest.mark.anyio
async def test_gui_switch_session_does_not_change_running_request(patch_llm, monkeypatch):
    """运行中 GUI 切会话（改 ss.current）不再改变冻结请求的身份。"""
    from core import session_skills as ss

    monkeypatch.setattr(ss, "current", lambda: "B")
    ctx = RequestContext.create(session="A", workspace_id="ws-a")
    patch_llm([
        FakeResult(content="", tool_calls=[_tool_call({"command": "display version"})]),
        FakeResult(content="A 完成"),
    ])
    hub = FakeHub()
    out = await run_agent("查版本", hub, context=ctx)
    assert out == "A 完成", "切到 B 不应中止 A（A 有冻结 context）"
    assert hub.calls[0]["session"] == "A", "A 的工具 session 仍是 A"
    ctx.release()


@pytest.mark.anyio
async def test_skill_injection_uses_frozen_session_not_global(patch_llm, monkeypatch):
    """系统提示词里的设备技能摘要必须来自冻结 session，而非全局 current()。"""
    from core import device_manual as dm

    seen = {}

    def fake_context(max_devices=8, max_chars=4000, session=""):
        seen["session"] = session
        return f"【技能摘要 · {session}】"

    monkeypatch.setattr(dm, "context_for_model", fake_context)
    ctx = RequestContext.create(session="A", workspace_id="ws-a")
    calls = patch_llm([FakeResult(content="好")])
    await run_agent("你好", FakeHub(), context=ctx)
    assert seen["session"] == "A"
    assert "【技能摘要 · A】" in calls[0]["system"]
    ctx.release()


@pytest.mark.anyio
async def test_manual_fulltext_uses_frozen_session(patch_llm, monkeypatch):
    """SKILL.md 全文直注也绑定冻结 session（双轨知识库 Wiki 轨）。"""
    from core import device_manual as dm

    seen = {}

    def fake_full(query, max_chars=12000, session=""):
        seen["session"] = session
        return f"【全文 · {session}】" if "SW1" in query else ""

    monkeypatch.setattr(dm, "full_manual_context", fake_full)
    ctx = RequestContext.create(session="A", workspace_id="ws-a")
    calls = patch_llm([FakeResult(content="好")])
    await run_agent("看 SW1", FakeHub(), context=ctx)
    assert seen["session"] == "A"
    assert "【全文 · A】" in calls[0]["system"]
    ctx.release()


# ---------------------------------------------------------------- 取消机制

@pytest.mark.anyio
async def test_cancel_request_aborts_only_that_request(patch_llm):
    """请求取消后抛 RequestCancelled，模型不再被调用；其它请求不受影响。"""
    ctx_a = RequestContext.create(session="A", workspace_id="ws-a")
    ctx_a.cancel()
    calls = patch_llm([FakeResult(content="不该生成")])
    with pytest.raises(RequestCancelled):
        await run_agent("A", FakeHub(), context=ctx_a)
    assert calls == [], "已取消的请求不应调用模型"
    ctx_a.release()

    ctx_b = RequestContext.create(session="B", workspace_id="ws-b")
    calls2 = patch_llm([FakeResult(content="B 正常")])
    out = await run_agent("B", FakeHub(), context=ctx_b)
    assert out == "B 正常", "取消 A 不影响 B"
    ctx_b.release()


@pytest.mark.anyio
async def test_concurrent_requests_one_cancelled_other_completes(monkeypatch):
    """并发请求：A 在工具轮被取消而中止，B 同时启动且不受影响正常完成。

    取消点在 FakeHub.call_tool 内（真实 await 点），保证 A 恰在工具执行后、
    下一轮身份检查前被取消， Sequdeterministic。
    """
    state = {"calls": 0}

    def fake_stream(messages, tools=None, show_thinking=True, provider=None,
                    on_think=None, on_answer=None, **kwargs):
        state["calls"] += 1
        if state["calls"] == 1:
            return FakeResult(content="", tool_calls=[_tool_call({"command": "display"})])
        return FakeResult(content="完成")

    monkeypatch.setattr(ag, "stream_chat", fake_stream)
    monkeypatch.setattr(ag, "print_stats", lambda r: None)

    ctx_a = RequestContext.create(session="A", workspace_id="ws-a")
    ctx_b = RequestContext.create(session="B", workspace_id="ws-b")

    class CancelOnCallHub(FakeHub):
        async def call_tool(self, name, args, session=None):
            await super().call_tool(name, args, session)
            if session == "A":
                ctx_a.cancel()          # A 在自己工具执行后取消自己
            return "结果"

    async def run_a():
        return await run_agent("A", CancelOnCallHub(), context=ctx_a)

    async def run_b():
        return await run_agent("B", FakeHub(), context=ctx_b)

    result_a, result_b = await asyncio.gather(
        run_a(), run_b(), return_exceptions=True)
    assert isinstance(result_a, RequestCancelled), \
        f"A 应在第二轮开始前因取消中止，实际 {result_a!r}"
    assert result_b == "完成", f"B 不应受 A 取消影响，实际 {result_b!r}"
    ctx_a.release()
    ctx_b.release()


def test_route_snapshot_is_frozen_inside_request_context():
    """Phase 5：路由快照与 sid/ws 一样，创建后不可改，并可序列化进 meta。"""
    from core.model_policy import RouteSnapshot

    snap = RouteSnapshot(provider="local", mode="local", allow_fallback=False,
                         reason="测试冻结", cloud_allowed=False)
    ctx = RequestContext.create(session="s1", route=snap)

    assert ctx.route is snap
    assert ctx.as_dict()["route"]["provider"] == "local"
    assert ctx.as_dict()["route"]["cloud_allowed"] is False
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.route = None  # type: ignore[misc]


@pytest.mark.anyio
async def test_identity_not_injected_into_tools_without_declared_params(patch_llm):
    """回归：工具 schema 未声明 session/workspace_id 时不得注入。

    真实故障：analyze_topology_image(image_path, question)、list_serial_ports()
    不接收身份参数，但 agent 曾无条件叠加 session/workspace_id，FastMCP/pydantic
    对每次调用报 "Unexpected keyword argument"，导致识图/串口/拓扑快照类工具
    全部不可用。可信身份仍通过 call_tool(session=...) 传递，但参数体只保留
    模型给的工具自身参数。
    """
    patch_llm([
        FakeResult(content="", tool_calls=[
            _tool_call({"image_path": "data/pasted_images/topo.png", "question": "识别拓扑",
                        "session": "模型伪造", "workspace_id": "伪造ws"},
                       name="analyze_topology_image")]),
        FakeResult(content="识图完成"),
    ])
    hub = FakeHub(name="analyze_topology_image", props=["image_path", "question"])
    ctx = RequestContext.create(session="A", workspace_id="ws-a")
    try:
        assert await run_agent("识别拓扑图", hub, context=ctx) == "识图完成"
        assert hub.calls[0]["args"] == {"image_path": "data/pasted_images/topo.png",
                                        "question": "识别拓扑"}
        assert hub.calls[0]["session"] == "A", "冻结身份仍通过 call_tool 的 session 传递"
    finally:
        ctx.release()


@pytest.mark.anyio
async def test_identity_overrides_forged_values_only_in_declared_args(patch_llm):
    """工具声明了 session 时覆盖模型伪造值；未声明 workspace_id 时不擅自添加。"""
    patch_llm([
        FakeResult(content="", tool_calls=[
            _tool_call({"command": "display version", "session": "伪造"},
                       name="exec_telnet_command")]),
        FakeResult(content="完成"),
    ])
    hub = FakeHub(props=["command", "session"])
    ctx = RequestContext.create(session="A", workspace_id="ws-a")
    try:
        assert await run_agent("查版本", hub, context=ctx) == "完成"
        assert hub.calls[0]["args"] == {"command": "display version", "session": "A",
                                        "session_mode": "agent"}
        assert hub.calls[0]["session"] == "A"
    finally:
        ctx.release()
