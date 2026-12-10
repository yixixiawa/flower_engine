"""Phase 9：MCP 工具 run_patrol_workflow 的契约测试。

只验证「工具层不抛异常、参数解析正确、摘要可读」；真正执行链路由
tests/test_workflow_patrol.py 覆盖。
"""
from __future__ import annotations

import inspect

from core.workflow_types import OK, WF_OK, StepResult, WorkflowResult
from mcp_tools.tools.run_patrol_workflow import run_patrol_workflow


def _result() -> WorkflowResult:
    res = WorkflowResult(workflow_id="wf1", name="只读巡检", workspace_id="default",
                         session_id="sid-1", status=WF_OK)
    res.steps = [StepResult("inventory", "inventory", "设备台账", status=OK),
                 StepResult("report", "report", "生成报告", status=OK)]
    res.report_path = "data/workflow_reports/wf1-1.md"
    return res


def test_tool_signature_has_session_for_trusted_injection():
    params = inspect.signature(run_patrol_workflow).parameters
    assert "session" in params, "缺少 session 参数，客户端无法注入可信会话"
    assert "devices" in params


def test_tool_parses_device_list_and_returns_summary(monkeypatch):
    from core import workflow_patrol

    captured: dict = {}

    def fake_run(**kw):
        captured.update(kw)
        return _result()

    monkeypatch.setattr(workflow_patrol, "run_patrol", fake_run)
    text = run_patrol_workflow(devices="SW1，SW2, 192.168.1.1", session="sid-1")

    assert captured["devices"] == ["SW1", "SW2", "192.168.1.1"]
    assert captured["session"] == "sid-1"
    assert "巡检结论" in text
    assert "wf1-1.md" in text


def test_tool_swallows_exceptions(monkeypatch):
    from core import workflow_patrol

    def boom(**kw):
        raise RuntimeError("设备层爆炸")

    monkeypatch.setattr(workflow_patrol, "run_patrol", boom)
    text = run_patrol_workflow(session="sid-1")
    assert "巡检未能执行" in text
    assert "设备层爆炸" in text


def test_tool_mentions_missing_report(monkeypatch):
    from core import workflow_patrol

    res = _result()
    res.report_path = ""
    monkeypatch.setattr(workflow_patrol, "run_patrol", lambda **kw: res)
    text = run_patrol_workflow(session="sid-1")
    assert "没有生成报告文件" in text
