"""P1-01 / P1-02 回归：MCP 会话类工具空身份一律拒绝，禁止回退当前对话/default/写盘。

背景（启动与功能点实测问题清单）：
    P1-01：手册/报告/知识类工具在可信 session 为空时静默回退 `.current`，
           `export_workflow_report` 甚至真实写盘到别人的会话目录；
    P1-02：`run_patrol_workflow` 空身份落到 `default` 会话并生成巡检报告。

修复口径（全局状态隔离 FixPlan §8）：
    「留空＝当前对话 / default / 全局路径」仅限显式 CLI 兼容入口与 UI 展示层；
    MCP 作为独立请求入口，凡带 session 的工具必须由可信侧注入非空身份。
    本文件用「只读/写盘调用计数 + `.current` 污染」双重断言防回归。
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "mcp_tools" / "tools"

#: 每个用例 = (工具模块名, 调用参数, 禁止被触达的副作用描述)
SESSION_GATE_CASES = [
    ("workflow_report_overview", (), "data_report.collect"),
    ("export_workflow_report", (), "data_report.export"),
    ("list_device_manuals", (), "device_manual.list_manuals"),
    ("read_device_manual", ("SW1",), "device_manual.read_manual"),
    ("recent_device_history", ("SW1",), "device_manual.tail_history_merged"),
    ("search_knowledge", ("S5700",), "rag.build_index"),
    ("create_device_manual", ("SW1",), "device_manual.ensure_manual"),
    ("update_device_manual_section", ("SW1", "常用配置", "sysname X"),
     "device_manual.update_section"),
    ("run_patrol_workflow", (), "workflow_patrol.run_patrol"),
    ("check_telnet", ("127.0.0.1", 1), "device_conn.probe_tcp"),
    ("exec_command", ("display version", "COM3"), "device_conn.open_serial"),
    ("exec_telnet_command", ("display version", "127.0.0.1"),
     "device_conn.open_telnet"),
]


def test_all_session_tools_declare_session_and_gate():
    """静态回归：所有会话类 MCP 工具必须声明 session 且前置 require_session。"""
    bad = []
    checked = 0
    for fp in sorted(TOOLS_DIR.glob("*.py")):
        if fp.name.startswith("_"):
            continue
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        fn = next((n for n in tree.body
                   if isinstance(n, ast.FunctionDef) and n.name == fp.stem), None)
        if fn is None:
            continue
        args = [a.arg for a in fn.args.args]
        if "session" not in args:
            continue
        checked += 1
        if "require_session" not in ast.unparse(fn):
            bad.append(fp.name)
    assert checked >= 26, f"会话类工具数量异常（{checked}），请核对清单"
    assert not bad, f"以下工具缺少 require_session 门禁：{bad}"


@pytest.mark.parametrize("tool_name,args,forbidden", SESSION_GATE_CASES,
                         ids=[c[0] for c in SESSION_GATE_CASES])
def test_empty_session_rejects_without_side_effects(tool_name, args, forbidden,
                                                    monkeypatch):
    """空身份直接拒绝，且不触达任何业务/写盘模块。"""
    from core import data_report, device_manual, device_registry, rag, session_skills
    from core import workflow_patrol
    from mcp_tools.tools import _bootstrap

    mod = importlib.import_module(f"mcp_tools.tools.{tool_name}")
    fn = getattr(mod, tool_name)

    touched: list[str] = []

    def forbid(label):
        def _boom(*a, **k):
            touched.append(label)
            raise AssertionError(f"空 session 不应触达 {label}")
        return _boom

    targets = [
        (data_report, "collect"), (data_report, "export"),
        (device_manual, "list_manuals"), (device_manual, "read_manual"),
        (device_manual, "tail_history_merged"), (device_manual, "ensure_manual"),
        (device_manual, "update_section"), (device_registry, "identities"),
        (rag, "build_index"), (workflow_patrol, "run_patrol"),
        (session_skills, "current"),
    ]
    for obj, attr in targets:
        monkeypatch.setattr(obj, attr, forbid(f"{obj.__name__}.{attr}"))

    out = fn(*args, session="")
    assert "缺少会话标识" in out, f"{tool_name} 未拒绝空身份：{out}"
    assert not touched, f"{tool_name} 空身份触达了副作用：{touched}"
    assert _bootstrap.require_session("", tool_name)


def test_empty_session_cannot_read_or_write_current_pointer(tmp_path, monkeypatch):
    """`.current` 指向会话 B 时，空身份 MCP 调用既不读 B 也不写 B。"""
    from core import data_report, session_skills as ss

    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "session")
    monkeypatch.setattr(data_report, "REPORT_DIR", tmp_path / "reports")
    ss.set_session("会话B")
    try:
        b_dir = ss.session_dir("会话B")
        b_dir.mkdir(parents=True, exist_ok=True)
        (b_dir / "SKILL_MARKER").write_text("B-only", encoding="utf-8")

        from mcp_tools.tools.export_workflow_report import export_workflow_report
        from mcp_tools.tools.list_device_manuals import list_device_manuals
        from mcp_tools.tools.workflow_report_overview import workflow_report_overview

        assert "缺少会话标识" in workflow_report_overview(session="")
        assert "缺少会话标识" in export_workflow_report(session="")
        assert "缺少会话标识" in list_device_manuals(session="")
        assert not data_report.REPORT_DIR.exists(), "空身份不得写盘导出报告"
        assert (b_dir / "SKILL_MARKER").read_text(encoding="utf-8") == "B-only"
    finally:
        ss._pinned = None
        ss._cache.update({"sid": ss.DEFAULT_SID, "stamp": None})


def test_global_overview_tools_require_explicit_session():
    """跨会话总览工具也不得读 .current 标记当前对话。"""
    from mcp_tools.tools.list_report_sessions import list_report_sessions
    from mcp_tools.tools.list_session_skills import list_session_skills

    assert "缺少会话标识" in list_report_sessions()
    assert "缺少会话标识" in list_session_skills()
    assert "缺少会话标识" in list_report_sessions(session="")
    assert "缺少会话标识" in list_session_skills(session="")


def _fake_hub_with_tool(tool_name: str, server: str, fn):
    """构造单工具 McpHub，用于验证可信身份注入与客户端前置门禁。"""
    import asyncio

    from mcp_tools.client import McpHub

    hub = McpHub()
    hub._tool_server = {tool_name: server}
    hub._tools = [{"name": tool_name,
                   "input_schema": {"properties": {"session": {"type": "string"}}}}]

    class _FakeClient:
        def __init__(self):
            self.args = None

        async def call_tool(self, name, args, raise_on_error=False):
            self.args = args

            class _Result:
                isError = False
                content = [type("C", (), {"text": fn(**args)})()]

            return _Result()

    fake = _FakeClient()
    hub._clients = {server: fake}
    return hub, fake, asyncio.run


def test_client_trusted_injection_overrides_forged_session():
    """McpHub 可信身份非空时覆盖模型伪造值；空身份时不把伪造值下发服务端。"""
    hub, fake, run = _fake_hub_with_tool(
        "export_workflow_report", "data-report", lambda **kwargs: "ok")

    out = run(hub.call_tool("export_workflow_report",
                            {"session": "伪造会话B"}, session=""))
    assert fake.args is None, "空身份调用不得触达服务端"
    assert "缺少会话标识" in out

    out = run(hub.call_tool("export_workflow_report",
                            {"session": "伪造会话B"}, session="可信会话A"))
    assert fake.args["session"] == "可信会话A"
    assert out == "ok"


def test_missing_identity_precedes_pydantic_validation():
    """P3-01：缺身份且缺业务必填参数时，先返回身份拒绝而非 validation error。"""
    from mcp_tools.tools.analyze_device_impact import analyze_device_impact

    hub, fake, run = _fake_hub_with_tool(
        "analyze_device_impact", "topology-analysis", analyze_device_impact)

    # 复现路径：{} 缺 device 与 session，pydantic 校验不得抢先
    out = run(hub.call_tool("analyze_device_impact", {}, session=""))
    assert "缺少会话标识" in out
    assert "validation error" not in out
    assert fake.args is None

    for name, server in [
        ("analyze_link_impact", "topology-analysis"),
        ("find_network_path", "topology-analysis"),
    ]:
        mod = importlib.import_module(f"mcp_tools.tools.{name}")
        sub_hub, sub_fake, sub_run = _fake_hub_with_tool(
            name, server, getattr(mod, name))
        out = sub_run(sub_hub.call_tool(name, {}, session=""))
        assert "缺少会话标识" in out, f"{name} 未优先拒绝空身份：{out}"
        assert "validation error" not in out
        assert sub_fake.args is None