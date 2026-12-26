"""fixplan6 Phase 1：会话身份传递完整化的回归测试。

核心目标（fixplan6.md Phase 1）：
    RequestContext 是已冻结请求的唯一身份来源。请求执行过程中不得再用
    session_skills.current() 重新推导身份——GUI 切会话只改展示层指针，
    正在跑的请求必须保持原来的 session / request / workspace。

测试矩阵（执行方案 Phase 1）：
  1. A/B 两个 RequestContext 交错，rag._run_log_digests(session_id=...) 只取各自会话；
  2. UI 切换 _pinned 后，已冻结请求的 skill/manual 路径不变；
  3. 手册读写/历史/上下文注入归属一致；
  4. MCP 建档/列举在冻结身份下写到正确会话，无 session 的兼容路径有明确边界；
  5. CLI 兼容路径专项测试（空 session 不回退 RAG 摘要、报告留空回退展示层）；
  6. 全链路身份一致性：ConversationService → Agent → LLM/MCP 每一跳字段一致。

断言口径（S2）：只断言身份**字段**一致（session_id / request_id /
context_version / workspace_id），不强制对象 `is`——模块合法构造的等价不可变
副本也应通过；要防的是身份漂移，不是限制内部实现。
"""
from __future__ import annotations

import pytest

from core import device_manual as dm
from core import rag, run_log, session_skills as ss
from core.request_context import RequestContext


IDENTITY_FIELDS = ("session_id", "request_id", "context_version", "workspace_id")


def _assert_same_identity(left, right, hop: str) -> None:
    """两跳之间的身份字段必须逐个相同（S2：不断言对象 is）。"""
    a = left.as_dict() if hasattr(left, "as_dict") else left
    b = right.as_dict() if hasattr(right, "as_dict") else right
    for field in IDENTITY_FIELDS:
        assert a.get(field) == b.get(field), (
            f"{hop} 身份漂移：{field} {a.get(field)!r} != {b.get(field)!r}")


def use(sid: str) -> str:
    ss.use_session(sid)
    return sid


# ---------------------------------------------------------------- 矩阵 1

def test_run_log_digests_isolated_by_explicit_session():
    """A/B 交错：摘要只认显式 session_id，空身份不回退全局。"""
    use("会话A")
    run_log.log_step(session_id="会话A", request_id="r1", round_no=1,
                     name="exec_telnet_command",
                     args={"command": "vlan 10"}, output="ok")
    use("会话B")
    run_log.log_step(session_id="会话B", request_id="r2", round_no=1,
                     name="exec_telnet_command",
                     args={"command": "vlan 20"}, output="ok")

    a = rag._run_log_digests("会话A")
    b = rag._run_log_digests("会话B")
    assert any("vlan 10" in d for d in a) and not any("vlan 20" in d for d in a)
    assert any("vlan 20" in d for d in b) and not any("vlan 10" in d for d in b)
    # 空串既不回退当前会话，也不报错——CLI 兼容边界
    assert rag._run_log_digests("") == []


# ---------------------------------------------------------------- 矩阵 2

def test_frozen_request_paths_survive_pinned_switch():
    """冻结请求的路径只由显式 session_id 决定，_pinned 切换不影响它。"""
    ctx = RequestContext.create(session="会话A")
    use("会话A")
    dm.ensure_manual("SW1", model="S5700", session=ctx.session_id)

    frozen_manual = dm.manual_path("SW1", ctx.session_id)
    frozen_history = dm.history_path("SW1", ctx.session_id)
    frozen_ctx_text = dm.context_for_model(session=ctx.session_id)
    assert "SW1" in frozen_ctx_text

    # UI 切到 B（改展示层 _pinned / 指针），冻结请求仍指向 A
    use("会话B")
    assert dm.manual_path("SW1", ctx.session_id) == frozen_manual
    assert dm.history_path("SW1", ctx.session_id) == frozen_history
    assert dm.context_for_model(session=ctx.session_id) == frozen_ctx_text
    assert "会话A" in str(frozen_manual)
    assert "会话B" not in str(frozen_manual)


# ---------------------------------------------------------------- 矩阵 3

def test_manual_read_write_history_and_context_share_one_session():
    """手册写入 / 历史追加 / 上下文注入必须同一归属，切会话不串行。"""
    ctx_a = RequestContext.create(session="对话A")
    ctx_b = RequestContext.create(session="对话B")
    use("对话A")
    dm.ensure_manual("SW1", model="S5700-A", session=ctx_a.session_id)
    dm.update_section("SW1", "常用配置", "vlan 10", session=ctx_a.session_id)
    dm.append_history("SW1", "vlan 10", "ok", executed=True,
                      session=ctx_a.session_id)

    use("对话B")
    dm.ensure_manual("SW1", model="S5700-B", session=ctx_b.session_id)
    dm.update_section("SW1", "常用配置", "vlan 20", session=ctx_b.session_id)
    dm.append_history("SW1", "vlan 20", "ok", executed=True,
                      session=ctx_b.session_id)

    assert "vlan 10" in dm.read_manual("SW1", ctx_a.session_id)
    assert "vlan 20" in dm.read_manual("SW1", ctx_b.session_id)
    assert [h.get("command") for h in
            dm.tail_history("SW1", 10, ctx_a.session_id)] == ["vlan 10"]
    assert [h.get("command") for h in
            dm.tail_history("SW1", 10, ctx_b.session_id)] == ["vlan 20"]
    ctx_a_text = dm.context_for_model(session=ctx_a.session_id)
    ctx_b_text = dm.context_for_model(session=ctx_b.session_id)
    assert "S5700-A" in ctx_a_text and "S5700-B" not in ctx_a_text
    assert "S5700-B" in ctx_b_text and "S5700-A" not in ctx_b_text


# ---------------------------------------------------------------- 矩阵 4

def test_mcp_manual_tools_write_to_frozen_session(monkeypatch):
    """MCP 建档/列举在显式 session 下落库到正确会话；不串到展示层当前会话。"""
    from mcp_tools.tools.create_device_manual import create_device_manual
    from mcp_tools.tools.list_device_manuals import list_device_manuals

    use("展示会话")
    target = "冻结会话"
    out = create_device_manual("SW9", model="S5700", session=target)
    assert "会话" in out

    # 显式 session 的手册落在目标会话，不落在展示层当前会话
    assert dm.manual_path("SW9", target).is_file()
    assert not dm.manual_path("SW9", "展示会话").is_file()
    listed = list_device_manuals(target)
    assert "SW9" in listed and target in listed


def test_mcp_where_is_display_only():
    """where() 的 current() 只用于文案；显式 session 标注为非当前会话。"""
    from mcp_tools.tools._manual_common import where

    use("会话A")
    assert "当前会话" in where()
    assert "非当前会话" in where("会话B")
    assert "会话B" in where("会话B")


# ---------------------------------------------------------------- 矩阵 5

def test_cli_compat_boundaries():
    """CLI 兼容路径：RAG 留空不取摘要；报告留空回退展示层当前会话。"""
    from core import data_report

    use("会话A")
    run_log.log_step(session_id="会话A", request_id="r1", round_no=1,
                     name="exec_telnet_command",
                     args={"command": "vlan 10"}, output="ok")
    assert rag.load_chunks("") is not None   # 不抛异常，且不注入日志摘要
    assert rag._run_log_digests("") == []

    # 报告留空 current_session → 回退展示层当前会话，is_current 为 True
    data = data_report.collect("", days=1)
    assert data["session"] == "会话A" and data["is_current"] is True


# ---------------------------------------------------------------- 矩阵 6

@pytest.mark.anyio
async def test_full_chain_identity_consistent(monkeypatch):
    """
    ConversationService → Agent → LLM / MCP 每一跳，身份字段逐跳相同。

    GUI Worker 创建 ctx 的方式（RequestContext.create）在测试里等价复现——
    不依赖 Qt，保持离线可跑。展示层故意切到另一个会话，验证冻结 ctx 不漂。

    三跳证据：
      · Worker→Service→Agent：spy ConversationService 传给 run_agent 的 context；
      · Agent→LLM：spy _builtin_search_knowledge，记录它拿到的 session_id；
      · Agent→MCP：spy hub.call_tool，记录可信注入的 session（=冻结 sid）。
    """
    import json

    from core import agent as ag
    from core.conversation_service import ConversationService

    ctx = RequestContext.create(session="链路会话A", workspace_id="ws-A",
                                device_id="SW1")
    use("链路会话B")  # 展示层故意切到 B：冻结请求不能跟着漂

    seen: dict[str, object] = {}
    tool_call = {
        "id": "c1", "type": "function",
        "function": {"name": "exec_telnet_command",
                     "arguments": json.dumps({"command": "display version"})},
    }

    class FakeResult:
        def __init__(self, content="", tool_calls=None):
            self.content = content
            self.tool_calls = tool_calls or []
            self.model = "Qwen3.5-9B"
            self.provider = "local"
            self.think_chunks = 0
            self.answer_chunks = 1
            self.usage = {}

    # ---- LLM 跳：流式脚本首轮回工具、次轮收口；记录每轮 messages ----
    llm_calls: list[dict] = []

    def fake_stream_chat(messages, **kwargs):
        llm_calls.append({"messages": [dict(m) for m in messages]})
        if len(llm_calls) == 1:
            return FakeResult(tool_calls=[tool_call])
        return FakeResult(content="最终回答")

    monkeypatch.setattr(ag, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(ag, "print_stats", lambda r: None)

    # ---- 内置检索跳：记录传给 RAG 的 session_id ----
    def fake_builtin(query, top=3, session_id=""):
        seen["llm->rag_session_id"] = session_id
        return "检索结果"

    monkeypatch.setattr(ag, "_builtin_search_knowledge", fake_builtin)

    # ---- MCP 跳：假 hub 记录 call_tool 收到的 session 与参数 ----
    class SpyHub:
        def openai_tools(self):
            return [{"type": "function",
                     "function": {"name": "exec_telnet_command",
                                  "parameters": {
                                      "type": "object",
                                      "properties": {
                                          "command": {"type": "string"},
                                          "session": {"type": "string"},
                                          "workspace_id": {"type": "string"},
                                      }}}}]

        async def call_tool(self, name, args, *, session=""):
            seen["agent->mcp_session"] = session
            seen["agent->mcp_args"] = dict(args)
            return "工具结果"

    spy_hub = SpyHub()

    # ---- Service 跳：spy run_agent，记录收到的冻结 ctx 身份 ----
    real_run_agent = ag.run_agent

    async def spy_run_agent(query, hub, **kwargs):
        seen["service->agent_ctx"] = kwargs.get("context")
        # 用假 hub 替换，保证工具调用被记录；context 原样透传给真实 run_agent
        return await real_run_agent(query, spy_hub, **kwargs)

    monkeypatch.setattr(ConversationService, "run", ConversationService.run)
    monkeypatch.setattr(__import__("core.conversation_service", fromlist=["run_agent"]),
                        "run_agent", spy_run_agent)

    service = ConversationService(hub=spy_hub)
    # 全局隔离 Phase 2：传入与冻结 ctx 一致的 session；展示层指针仍是 B，
    # 身份一致性校验与「业务不读展示指针」两条约束同时验证。
    result = await service.run(
        "你好", session=ctx.session_id, context=ctx,
        on_think=lambda _: None, on_answer=lambda _: None)

    assert result.answer == "最终回答"
    # Worker→Service→Agent：身份字段逐跳一致（S2：不断言 is）
    _assert_same_identity(ctx, seen["service->agent_ctx"],
                          "Worker→ConversationService→Agent")
    # Agent→MCP：可信注入的 session 必须来自冻结 ctx，而非展示层的「链路会话B」
    assert seen["agent->mcp_session"] == ctx.session_id == "链路会话A"
    assert seen["agent->mcp_args"].get("session") == ctx.session_id

    # 展示层指针独立变化，不影响冻结 ctx 的身份字段
    assert ss.current() == "链路会话B"
    assert ctx.session_id == "链路会话A"


@pytest.mark.anyio
async def test_builtin_search_knowledge_uses_frozen_session(monkeypatch):
    """Agent 内置检索走冻结 ctx 的 session_id，不读展示层 current()。"""
    import json

    from core import agent as ag

    ctx = RequestContext.create(session="检索会话A")
    use("检索会话B")  # 展示层切到 B

    seen: dict[str, str] = {}

    def fake_builtin(query, top=3, session_id=""):
        seen["session_id"] = session_id
        return "检索结果"

    monkeypatch.setattr(ag, "_builtin_search_knowledge", fake_builtin)

    class FakeResult:
        def __init__(self, content="", tool_calls=None):
            self.content = content
            self.tool_calls = tool_calls or []
            self.model = "Qwen3.5-9B"
            self.provider = "local"
            self.think_chunks = 0
            self.answer_chunks = 1
            self.usage = {}

    search_call = {
        "id": "c1", "type": "function",
        "function": {"name": "search_knowledge",
                     "arguments": json.dumps({"query": "S5700"})},
    }
    calls = []

    def fake_stream_chat(messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return FakeResult(tool_calls=[search_call])
        return FakeResult(content="答")

    monkeypatch.setattr(ag, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(ag, "print_stats", lambda r: None)

    await ag.run_agent("问题", None, context=ctx, session=ctx.session_id)
    assert seen["session_id"] == ctx.session_id == "检索会话A"
