"""Phase 9：报告测试（fixplan2 §7.5 要求 10、§7.6 报告要素）。

核心断言：**失败不会被写成成功**；未执行单独统计；配置正文不进报告。
"""
from __future__ import annotations

import json

from core.workflow_report import build, render_markdown, summary_line, write, write_json
from core.workflow_types import (
    FAILED,
    OK,
    SKIPPED,
    WF_PARTIAL,
    StepResult,
    WorkflowResult,
    WorkflowSpec,
    WorkflowStep,
)


def _spec() -> WorkflowSpec:
    return WorkflowSpec(name="只读巡检", workspace_id="ws-1", session_id="sid-1",
                        request_id="req-1", steps=[
                            WorkflowStep("inventory", "inventory", description="设备台账"),
                            WorkflowStep("configs", "config_collect",
                                         description="配置采集", on_failure="continue"),
                            WorkflowStep("diff", "config_diff", depends_on=("configs",)),
                            WorkflowStep("report", "report"),
                        ])


def _result() -> WorkflowResult:
    spec = _spec()
    rows = [
        StepResult("inventory", "inventory", "设备台账", status=OK,
                   risk="L0", output={"devices": [
                       {"key": "k1", "name": "SW1", "transport": "telnet",
                        "host": "192.168.1.1", "vendor": "huawei",
                        "model": "S5700"}]}),
        StepResult("configs", "config_collect", "配置采集", status=FAILED,
                   risk="L0", error="连接失败", error_kind="ConfigCollectError"),
        StepResult("diff", "config_diff", "配置比较", status=SKIPPED,
                   note="前置步骤未成功：configs"),
        StepResult("report", "report", "生成报告", status=OK, risk="L0"),
    ]
    res = WorkflowResult(workflow_id=spec.workflow_id, name=spec.name,
                         workspace_id="ws-1", session_id="sid-1",
                         request_id="req-1", status=WF_PARTIAL, steps=rows,
                         started_at="2026-12-11 01:00:00",
                         finished_at="2026-12-11 01:02:00", elapsed=120.0)
    res.facts = {"inventory": rows[0].output,
                 "connectivity": {"results": [{"key": "k1", "online": True}]}}
    return res


def test_report_never_counts_failed_or_skipped_as_success():
    report = build(_spec(), result=_result())
    c = report["counts"]
    assert c["total"] == 4
    assert c["success"] == 2
    assert c["failed"] == 1
    assert c["skipped"] == 1
    assert c["unsuccessful"] == 2
    assert [s["step_id"] for s in report["ok_steps"]] == ["inventory", "report"]
    assert [s["step_id"] for s in report["failed_steps"]] == ["configs"]
    assert [s["step_id"] for s in report["skipped_steps"]] == ["diff"]


def test_report_status_is_partial_not_ok():
    report = build(_spec(), result=_result())
    assert report["status"] == WF_PARTIAL
    assert "部分" in report["status_text"]


def test_markdown_contains_all_required_sections():
    text = render_markdown(build(_spec(), result=_result()))
    for title in ("执行范围", "设备列表", "执行步骤", "成功步骤", "失败步骤",
                  "未执行步骤", "配置变化", "拓扑变化", "风险提示", "建议处理措施"):
        assert title in text
    assert "SW1" in text
    assert "连接失败" in text
    assert "未执行" in text


def test_report_marks_pending_step_as_in_progress():
    import copy

    spec = _spec()
    res = _result()
    rows = copy.deepcopy(res.steps)
    # 报告步骤此刻还在执行：不能把 report 当成功
    pending = [r for r in rows if r.step_id == "report"]
    pending[0].status = "pending"
    res.steps = rows
    report = build(spec, result=res, pending=("report",))
    assert any(s["step_id"] == "report" for s in report["skipped_steps"])
    assert all(s["step_id"] != "report" for s in report["ok_steps"])


def test_config_change_section_lists_counts_and_hunks():
    spec = _spec()
    res = _result()
    res.facts["diff"] = {"changes": [{
        "device_id": "k1", "device": "SW1", "changed": True, "has_baseline": True,
        "added": 1, "removed": 0, "changed_lines": 2,
        "hunks": [{"lines": [{"type": "+", "text": "vlan 20"},
                             {"type": " ", "text": " sysname SW1"}]}],
        "categories": ["vlan"], "note": "新增 1 行"}],
        "risks": [{"id": "CFG-TELNET-ENABLED", "severity": "high",
                   "title": "启用了明文 Telnet 管理",
                   "advice": "改用 SSH",
                   "evidence": ["telnet server enable"], "device": "SW1"}]}
    report = build(spec, result=res)
    text = render_markdown(report)
    assert "vlan 20" in text
    assert "CFG-TELNET-ENABLED" in text
    assert report["config_changes"][0]["added"] == 1


def test_recommendations_are_tied_to_observed_problems():
    report = build(_spec(), result=_result())
    text = " ".join(report["recommendations"])
    assert "失败步骤" in text or "修通" in text


def test_write_and_write_json(tmp_path):
    report = build(_spec(), result=_result())
    md = write(report, path=tmp_path / "r.md")
    js = write_json(report, path=tmp_path / "r.json")
    assert md.exists() and js.exists()
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["status"] == WF_PARTIAL
    assert "巡检报告" in md.read_text(encoding="utf-8")


def test_summary_line_is_short_and_explicit():
    line = summary_line(build(_spec(), result=_result()))
    assert "成功 2" in line and "失败 1" in line and "未执行 1" in line
    assert len(line) < 200
