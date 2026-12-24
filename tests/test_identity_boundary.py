"""全局隔离 Phase 2：统一请求身份传递边界的回归测试。

对应 FixPlan §4.1 / §5 Phase 2 与执行规划 Phase 2：
- context 与 session 同传时必须一致，冲突直接抛身份错误（不静默以 context 覆盖）；
- MCP client 可信身份无条件覆盖模型伪造 session，含可信身份为空的场景；
- A/B 交错访问真实路径（手册、拓扑、运行日志、报告），展示指针与环境变量污染不影响归属；
- GUI/Workflow 正常入口必带冻结 context，CLI 兼容路径单独成立。
"""
from __future__ import annotations

import os

import pytest

from core.request_context import RequestContext, resolve_session
from core.session_skills import SessionError


# ---------------------------------------------------------------- 身份解析
def test_resolve_session_consistency():
    ctx = RequestContext.create(session="A", workspace_id="ws-A")
    assert resolve_session(ctx, "A") == "A"
    assert resolve_session(ctx, "") == "A"
    assert resolve_session(ctx, "  ") == "A"
    assert resolve_session(None, "B") == "B"
    assert resolve_session(None, "") == ""
    with pytest.raises(SessionError, match="身份冲突"):
        resolve_session(ctx, "B")


@pytest.mark.anyio
async def test_conversation_service_rejects_conflicting_session(monkeypatch):
    from core.conversation_service import ConversationService

    ctx = RequestContext.create(session="A")
    calls: list[str] = []

    async def boom(*args, **kwargs):
        calls.append("run_agent")
        return "不应到达"

    monkeypatch.setattr("core.conversation_service.run_agent", boom)
    svc = ConversationService(hub=None)
    with pytest.raises(SessionError, match="身份冲突"):
        await svc.run("你好", session="B", context=ctx)
    assert calls == []


@pytest.mark.anyio
async def test_conversation_service_accepts_consistent_session(monkeypatch):
    from core.conversation_service import ConversationService

    ctx = RequestContext.create(session="A")
    seen: dict[str, object] = {}

    async def fake_run_agent(query, hub, **kwargs):
        seen["session"] = kwargs.get("session")
        seen["context"] = kwargs.get("context")
        return "回答"

    monkeypatch.setattr("core.conversation_service.get_provider",
                        lambda name="": type("P", (), {"name": "fake",
                                                       "model": "fake"})())
    monkeypatch.setattr("core.conversation_service.run_agent", fake_run_agent)
    svc = ConversationService(hub=None)
    result = await svc.run("你好", session="A", context=ctx)
    assert result.answer == "回答"
    assert seen["session"] == "A"
    assert seen["context"] is ctx


@pytest.mark.anyio
async def test_run_agent_rejects_conflicting_session(monkeypatch):
    from core import agent as ag

    ctx = RequestContext.create(session="A")
    calls: list[str] = []

    def boom(*args, **kwargs):
        calls.append("stream_chat")
        raise AssertionError("身份冲突不应进入模型调用")

    monkeypatch.setattr(ag, "stream_chat", boom)
    with pytest.raises(SessionError, match="身份冲突"):
        await ag.run_agent("问题", None, session="B", context=ctx)
    assert calls == []


def test_workflow_engine_rejects_conflicting_context():
    from core.workflow_engine import WorkflowEngine
    from core.workflow_types import WorkflowSpec, WorkflowStep

    ctx = RequestContext.create(session="A", workspace_id="ws-A")
    spec = WorkflowSpec(workflow_id="wf-conflict", name="冲突校验",
                        session_id="B", workspace_id="ws-B",
                        steps=[WorkflowStep("a", "step_a")])
    with pytest.raises(SessionError, match="身份冲突"):
        WorkflowEngine().run(spec, context=ctx)


# ---------------------------------------------------------------- MCP 可信注入
@pytest.mark.anyio
async def test_mcp_client_overrides_forged_session_even_when_trusted_empty():
    from mcp_tools.client import McpHub

    hub = McpHub(servers={})
    hub._tool_server = {"capture_topology": "topology"}
    hub._tools = [{
        "name": "capture_topology",
        "input_schema": {"properties": {
            "session": {"type": "string"}, "keyword": {"type": "string"},
        }},
    }]
    seen: list[dict] = []

    class FakeClient:
        async def call_tool(self, name, args, *, raise_on_error=False):
            seen.append(dict(args))
            return "工具回显"

    hub._clients = {"topology": FakeClient()}

    assert await hub.call_tool("capture_topology", {"session": "B"}, session="A") == "工具回显"
    assert seen[-1]["session"] == "A"

    # P3-01：可信身份为空时在客户端入口直接拒绝，伪造值不下发到服务端。
    before = len(seen)
    out = await hub.call_tool("capture_topology", {"session": "B"}, session="")
    assert "缺少会话标识" in out
    assert len(seen) == before


@pytest.mark.anyio
async def test_mcp_client_does_not_inject_non_session_tools():
    from mcp_tools.client import McpHub

    hub = McpHub(servers={})
    hub._tool_server = {"query_command_template": "knowledge"}
    hub._tools = [{
        "name": "query_command_template",
        "input_schema": {"properties": {"intent": {"type": "string"}}},
    }]
    seen: list[dict] = []

    class FakeClient:
        async def call_tool(self, name, args, *, raise_on_error=False):
            seen.append(dict(args))
            return "模板"

    hub._clients = {"knowledge": FakeClient()}
    await hub.call_tool("query_command_template", {"intent": "OSPF"}, session="A")
    assert seen[-1] == {"intent": "OSPF"}


# ---------------------------------------------------------------- A/B 交错真实路径
def test_ab_interleaved_real_paths_with_polluted_display_pointer(
        tmp_path, monkeypatch):
    from core import data_report, device_manual, rag, run_log
    from core import session_skills as ss
    from core.topology_repository import TopologyRepository

    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(run_log, "LOG_ROOT", tmp_path / "run_logs")
    monkeypatch.delenv(ss.ENV_VAR, raising=False)

    ctx_a = RequestContext.create(session="会话A", workspace_id="ws-A")
    ctx_b = RequestContext.create(session="会话B", workspace_id="ws-B")

    # 展示指针与环境变量都被污染，A/B 冻结身份仍只访问各自目录。
    ss.use_session("展示C")
    monkeypatch.setenv(ss.ENV_VAR, "环境D")

    repo = TopologyRepository()
    paths: dict[str, object] = {}
    for ctx in (ctx_a, ctx_b, ctx_a):
        sid = ctx.session_id
        paths[sid] = {
            "skill": ss.session_dir(sid),
            "manual": device_manual._resolve_session(sid),
            "flood": repo.flood_path(sid),
            "vision": repo.vision_paths(sid),
            "report": data_report.collect(session=sid, current_session=sid),
            "rag": rag._run_log_digests(sid),
        }
        run_log.log_step(session_id=sid, request_id=ctx.request_id, round_no=1,
                         name="display version", args={}, output=f"来自 {sid}")

    assert paths["会话A"]["skill"] == tmp_path / "sessions" / "会话A"
    assert paths["会话B"]["skill"] == tmp_path / "sessions" / "会话B"
    assert paths["会话A"]["manual"] == "会话A"
    assert paths["会话B"]["manual"] == "会话B"
    assert "会话A" in str(paths["会话A"]["flood"])
    assert "会话B" in str(paths["会话B"]["flood"])
    assert paths["会话A"]["vision"] != paths["会话B"]["vision"]
    assert paths["会话A"]["report"]["session"] == "会话A"
    assert paths["会话B"]["report"]["session"] == "会话B"
    assert paths["会话A"]["report"]["is_current"] is True
    assert paths["会话B"]["report"]["is_current"] is True

    lines_a = run_log.read_session("会话A")
    lines_b = run_log.read_session("会话B")
    assert any("来自 会话A" in str(r.get("output", "")) for r in lines_a)
    assert any("来自 会话B" in str(r.get("output", "")) for r in lines_b)
    assert not any("来自 会话B" in str(r.get("output", "")) for r in lines_a)
    assert not any("来自 会话A" in str(r.get("output", "")) for r in lines_b)
    assert ss.current() == "展示C"
    assert os.environ[ss.ENV_VAR] == "环境D"


def test_ab_concurrent_requests_do_not_cross_talk(tmp_path, monkeypatch):
    """A/B 真并发交错写运行日志与会话路径，验证零串会话（FixPlan §5 场景 1）。"""
    from concurrent.futures import ThreadPoolExecutor

    from core import run_log
    from core import session_skills as ss

    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(run_log, "LOG_ROOT", tmp_path / "run_logs")

    def work(sid: str, tag: str) -> str:
        ctx = RequestContext.create(session=sid)
        for i in range(20):
            assert ss.session_dir(ctx.session_id) == tmp_path / "sessions" / sid
            run_log.log_step(session_id=ctx.session_id, request_id=ctx.request_id,
                             round_no=i, name="probe", args={},
                             output=f"{tag}-{i}")
        return ctx.session_id

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(work, "并发A", "TAG_A"),
                   pool.submit(work, "并发B", "TAG_B")]
        assert [f.result() for f in futures] == ["并发A", "并发B"]

    lines_a = [str(r.get("output", "")) for r in run_log.read_session("并发A")]
    lines_b = [str(r.get("output", "")) for r in run_log.read_session("并发B")]
    assert len(lines_a) == 20 and len(lines_b) == 20
    assert all(s.startswith("TAG_A-") for s in lines_a)
    assert all(s.startswith("TAG_B-") for s in lines_b)


def test_cli_compat_paths_remain_explicit(tmp_path, monkeypatch):
    from core import data_report
    from core import session_skills as ss

    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "sessions")
    ss.use_session("CLI会话")
    monkeypatch.delenv(ss.ENV_VAR, raising=False)

    # CLI 展示/兼容入口仍可解析当前会话，但业务入口已禁止空身份。
    assert resolve_session(None, "") == ""
    assert data_report.collect()["session"] == "CLI会话"
