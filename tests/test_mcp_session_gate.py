"""P1-01 / P1-02 回归：MCP 会话类工具空身份一律拒绝，禁止回退当前对话/default/写盘。

背景（启动与功能点实测问题清单）：
    P1-01：手册/报告/知识类工具在可信 session 为空时静默回退 `.current`，
           `export_workflow_report` 甚至真实写盘到别人的会话目录；
    P1-02：`run_patrol_workflow` 空身份落到 `default` 会话并生成巡检报告。

修复口径（全局状态隔离 FixPlan §8）：
    「留空＝当前对话 / default / 全局路径」仅限显式 CLI 兼容入口与 UI 展示层；
    MCP 作为独立请求入口，凡带 session 的工具必须由可信侧注入非空身份。
    本文件用「只读/写盘调用计数 + `.current` 污染」双重断言防回归。
    P2-06：26 个会话型工具全部登记动态空身份用例，并按工具声明首个业务副作用的
    spy 目标；静态 AST 检查仅作辅助，名单不一致直接报差集（见
    `test_session_tool_catalog_matches_dynamic_cases`）。
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parent.parent / "mcp_tools" / "tools"

#: 公共副作用 spy：空身份时任何会话工具都不得触达这些全局读写入口。
COMMON_FORBIDDEN = [
    ("core.data_report", "collect"),
    ("core.data_report", "export"),
    ("core.device_manual", "list_manuals"),
    ("core.device_manual", "read_manual"),
    ("core.device_manual", "tail_history_merged"),
    ("core.device_manual", "ensure_manual"),
    ("core.device_manual", "update_section"),
    ("core.device_manual", "sessions_overview"),
    ("core.device_registry", "identities"),
    ("core.rag", "build_index"),
    ("core.workflow_patrol", "run_patrol"),
    ("core.session_skills", "current"),
    ("core.session_skills", "list_sessions"),
]

#: 每个用例 = (工具模块名, 最小合法位置参数, 该工具首个业务副作用 spy "module:attr")
#: P2-06：26 个会话型工具全部登记动态空身份用例。参数用「最小合法值」而非 ()，
#: 门禁若缺失，调用会真正命中副作用而不是先抛 TypeError；forbid 记录触达列表，
#: 即便工具用 `except Exception` 把异常吞成文案（如 capture_topology），
#: `touched == []` 仍能判定漏门禁。
SESSION_GATE_CASES = [
    ("workflow_report_overview", (), []),
    ("export_workflow_report", (), []),
    ("list_device_manuals", (), []),
    ("read_device_manual", ("SW1",), []),
    ("recent_device_history", ("SW1",), []),
    ("search_knowledge", ("S5700",), []),
    ("create_device_manual", ("SW1",), []),
    ("update_device_manual_section", ("SW1", "常用配置", "sysname X"), []),
    ("run_patrol_workflow", (), []),
    ("check_telnet", ("127.0.0.1", 1), ["core.device_conn:probe_tcp"]),
    ("exec_command", ("display version", "COM3"),
     ["core.device_conn:open_serial"]),
    ("exec_telnet_command", ("display version", "127.0.0.1"),
     ["core.device_conn:open_telnet"]),
    ("analyze_device_impact", ("SW1",), ["core.topology_impact:device_impact"]),
    ("analyze_link_impact", ("SW1", "SW2"), ["core.topology_impact:link_impact"]),
    ("analyze_redundancy", (), ["core.topology_redundancy:analyze"]),
    ("capture_topology", (), ["core.auto_topology:auto_inspect"]),
    ("compare_topology_snapshots", (), ["core.topology_change:compare"]),
    ("discover_topology", (), ["core.device_registry:workspace_for_session",
                              "core.device_registry:list_devices",
                              "core.topology_flood:discover"]),
    ("find_network_path", ("SW1", "SW2"), ["core.topology_facts:load_facts"]),
    ("get_topology_snapshot", (), ["core.auto_topology:load_snapshot"]),
    ("list_report_sessions", (), []),
    ("list_session_skills", (), []),
    ("load_discovered_topology", (), ["core.topology_flood:load_snapshot"]),
    ("topology_mermaid", (), ["core.topology_flood:load_snapshot"]),
    ("topology_summary", (), ["core.topology_flood:load_snapshot"]),
    ("validate_topology", (), ["core.topology_validate:validate"]),
]


def _ast_session_tools() -> list[str]:
    """AST 列出所有声明 session 参数的会话型 MCP 工具（模块名 = 函数名）。"""
    names: list[str] = []
    for fp in sorted(TOOLS_DIR.glob("*.py")):
        if fp.name.startswith("_"):
            continue
        tree = ast.parse(fp.read_text(encoding="utf-8"))
        fn = next((n for n in tree.body
                   if isinstance(n, ast.FunctionDef) and n.name == fp.stem), None)
        if fn is None:
            continue
        if "session" in [a.arg for a in fn.args.args]:
            names.append(fp.stem)
    return names


def test_session_tool_catalog_matches_dynamic_cases():
    """静态名单与动态用例必须一一对应；工具增减时直接报差集（P2-06）。"""
    ast_tools = set(_ast_session_tools())
    dynamic_tools = {c[0] for c in SESSION_GATE_CASES}
    assert len(SESSION_GATE_CASES) == len(dynamic_tools), \
        "SESSION_GATE_CASES 存在重复工具"
    assert ast_tools == dynamic_tools, (
        "会话型工具名单与动态空身份用例不一致："
        f"缺动态用例={sorted(ast_tools - dynamic_tools)}；"
        f"多余/陈旧用例={sorted(dynamic_tools - ast_tools)}"
    )


def test_all_session_tools_declare_session_and_gate():
    """静态辅助回归：所有会话类 MCP 工具必须声明 session 且含 require_session。

    仅作辅助（AST 字符串命中不能证明门禁在副作用之前），行为证明见上面的
    逐工具动态零副作用用例与名单一致性测试。
    """
    bad = []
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
        if "require_session" not in ast.unparse(fn):
            bad.append(fp.name)
    assert not bad, f"以下工具缺少 require_session 门禁：{bad}"


@pytest.mark.parametrize("tool_name,args,extra_forbidden", SESSION_GATE_CASES,
                         ids=[c[0] for c in SESSION_GATE_CASES])
def test_empty_session_rejects_without_side_effects(tool_name, args,
                                                    extra_forbidden,
                                                    monkeypatch):
    """空身份直接拒绝，且不触达任何业务/写盘模块（逐工具 spy）。"""
    from mcp_tools.tools import _bootstrap

    mod = importlib.import_module(f"mcp_tools.tools.{tool_name}")
    fn = getattr(mod, tool_name)

    touched: list[str] = []

    def forbid(label):
        def _boom(*a, **k):
            touched.append(label)
            raise AssertionError(f"空 session 不应触达 {label}")
        return _boom

    targets = list(COMMON_FORBIDDEN) + [
        tuple(t.split(":", 1)) for t in extra_forbidden
    ]
    for mod_name, attr in targets:
        obj = importlib.import_module(mod_name)
        if not hasattr(obj, attr):
            pytest.fail(f"spy 目标不存在：{mod_name}.{attr}")
        monkeypatch.setattr(obj, attr, forbid(f"{mod_name}.{attr}"))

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