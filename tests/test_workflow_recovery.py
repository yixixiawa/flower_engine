"""P11-02：工作流超时、协作取消、异常恢复与迟到写入保护。"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from core import config_collect, config_snapshot, workflow_risk
from core.request_context import RequestContext
from core.workflow_engine import WorkflowEngine
from core.workflow_types import (
    CANCELLED, FAILED, OK, SKIPPED, TIMEOUT, WF_CANCELLED, WF_FAILED, WF_PARTIAL,
    WorkflowSpec, WorkflowStep,
)


@pytest.fixture(autouse=True)
def _restore_effects():
    old = dict(workflow_risk.ACTION_EFFECTS)
    yield
    workflow_risk.ACTION_EFFECTS.clear()
    workflow_risk.ACTION_EFFECTS.update(old)


def _engine(**handlers):
    eng = WorkflowEngine()
    for name, fn in handlers.items():
        eng.register(name, fn)
        if name not in workflow_risk.ACTION_EFFECTS:
            workflow_risk.register_effect(name, "read", "P11-02 测试只读动作")
    return eng


def _ctx():
    return RequestContext.create(session="p11-sid", workspace_id="p11-ws")


def _spec(*steps, timeout=5.0):
    return WorkflowSpec(name="恢复测试", workspace_id="p11-ws", session_id="p11-sid",
                        timeout=timeout, steps=list(steps))


def test_timeout_still_runs_report_and_records_uncooperative_task():
    release = threading.Event()
    entered = threading.Event()
    exited = threading.Event()

    def hang(ctx):
        entered.set()
        release.wait(2)
        exited.set()
        return {"late": True}

    def report(ctx):
        return {"report_path": "draft.md"}

    eng = _engine(hang=hang, report=report)
    spec = _spec(WorkflowStep("slow", "hang", timeout=0.03),
                 WorkflowStep("report", "report", depends_on=("slow",),
                              run_on_skipped=True))
    t0 = time.monotonic()
    res = eng.run(spec, context=_ctx())
    assert time.monotonic() - t0 < 0.5
    assert entered.is_set()
    row = res.step("slow")
    assert row.status == TIMEOUT
    assert row.execution_state == "termination_requested"
    assert row.termination_requested is True
    assert row.termination_confirmed is False
    assert row.output == {}
    assert res.step("report").status == OK
    assert res.report_path == "draft.md"
    release.set()
    assert exited.wait(1.0)
    assert row.execution_state == "termination_requested"
    assert row.termination_confirmed is False
    assert row.late_result_discarded is False
    assert row.output == {}


def test_cooperative_timeout_confirms_termination_and_discards_late_success():
    def slow(ctx):
        while not ctx.cancelled():
            time.sleep(0.005)
        # 即使动作忽略取消并返回成功，引擎也不能把它当成功。
        return {"late": True}

    res = _engine(slow=slow).run(
        _spec(WorkflowStep("s", "slow", timeout=0.04)), context=_ctx())
    row = res.step("s")
    assert row.status == TIMEOUT
    assert row.execution_state == "finished"
    assert row.termination_confirmed is True
    assert row.late_result_discarded is True
    assert row.output == {}


def test_cancel_is_distinct_from_timeout_and_report_still_runs():
    ctx = _ctx()
    started = threading.Event()

    def slow(step_ctx):
        started.set()
        while not step_ctx.cancelled():
            time.sleep(0.005)
        from core.workflow_execution import WorkflowCancelled
        raise WorkflowCancelled("协作退出")

    spec = _spec(WorkflowStep("s", "slow", timeout=2),
                 WorkflowStep("r", "report", depends_on=("s",), run_on_skipped=True))
    timer = threading.Timer(0.08, ctx.cancel)
    timer.start()
    res = _engine(slow=slow).run(spec, context=ctx)
    timer.join()
    assert started.is_set()
    assert res.status == WF_CANCELLED
    assert res.cancelled is True
    assert res.step("s").status == CANCELLED
    assert res.step("s").timeout_scope == ""
    assert res.step("s").execution_state == "finished"
    assert res.step("r").status == FAILED  # 中止后仍尝试报告，但缺处理函数必须如实失败


def test_workflow_deadline_does_not_skip_final_report():
    def slow(ctx):
        time.sleep(0.2)
        return {}

    def report(ctx):
        return {"report_path": "deadline.md"}

    res = _engine(slow=slow, report=report).run(
        _spec(WorkflowStep("s", "slow", timeout=1),
              WorkflowStep("r", "report", depends_on=("s",), run_on_skipped=True),
              WorkflowStep("tail", "slow"), timeout=0.04), context=_ctx())
    assert res.step("s").status == TIMEOUT
    assert res.step("s").timeout_scope == "workflow"
    assert res.step("tail").status == SKIPPED
    assert res.step("r").status == OK


def test_final_report_gets_independent_budget_after_workflow_deadline():
    def slow(ctx):
        time.sleep(0.2)
        return {}

    def report(ctx):
        # 明显长于全局剩余时间（约 1ms），但远小于收尾报告的独立预算。
        time.sleep(0.12)
        return {"report_path": "budget.md"}

    res = _engine(slow=slow, report=report).run(
        _spec(WorkflowStep("s", "slow", timeout=1),
              WorkflowStep("r", "report", depends_on=("s",),
                           run_on_skipped=True), timeout=0.04),
        context=_ctx())

    assert res.step("s").status == TIMEOUT
    assert res.step("s").timeout_scope == "workflow"
    assert res.step("r").status == OK
    assert res.step("r").timeout_scope == ""
    assert res.step("r").error == ""
    assert res.report_path == "budget.md"


def test_final_report_timeout_scope_is_explicit(monkeypatch):
    from core import workflow_engine

    # 缩短测试下限，避免为了验证计时分支真的等待 1 秒。
    monkeypatch.setattr(workflow_engine, "FINAL_REPORT_TIMEOUT_MIN", 0.001)

    def slow(ctx):
        time.sleep(0.2)
        return {}

    def report(ctx):
        time.sleep(0.2)
        return {"report_path": "never.md"}

    res = _engine(slow=slow, report=report).run(
        _spec(WorkflowStep("s", "slow", timeout=1),
              WorkflowStep("r", "report", depends_on=("s",), timeout=0.01,
                           run_on_skipped=True), timeout=0.04),
        context=_ctx())

    assert res.step("r").status == TIMEOUT
    assert res.step("r").timeout_scope == "final_report"
    assert res.step("r").error == "收尾报告超时"


def test_non_report_run_on_skipped_cannot_execute_after_abort():
    called = []

    def fail(ctx):
        raise RuntimeError("失败")

    def write_like(ctx):
        called.append(True)
        return {}

    res = _engine(fail=fail, write_like=write_like).run(
        _spec(WorkflowStep("f", "fail"),
              WorkflowStep("w", "write_like", depends_on=("f",),
                           run_on_skipped=True)), context=_ctx())
    assert res.step("w").status == SKIPPED
    assert called == []


def test_timeout_does_not_block_unrelated_workflow():
    release = threading.Event()

    def hang(ctx):
        release.wait(2)
        return {}

    eng = _engine(hang=hang, quick=lambda ctx: {"ok": True})
    eng.run(_spec(WorkflowStep("s", "hang", timeout=0.03)), context=_ctx())
    t0 = time.monotonic()
    other = eng.run(_spec(WorkflowStep("q", "quick")), context=_ctx())
    assert time.monotonic() - t0 < 0.3
    assert other.status == "ok"
    release.set()


def test_orchestration_exception_is_recorded_and_report_runs(monkeypatch):
    original = workflow_risk.assess

    def broken(action, params):
        if action == "boom":
            raise RuntimeError("风险表损坏")
        return original(action, params)

    monkeypatch.setattr(workflow_risk, "assess", broken)
    res = _engine(boom=lambda c: {}, report=lambda c: {}).run(
        _spec(WorkflowStep("b", "boom"),
              WorkflowStep("r", "report", depends_on=("b",), run_on_skipped=True)),
        context=_ctx())
    assert res.step("b").status == FAILED
    assert "风险表损坏" in res.step("b").error
    assert res.step("r").status == OK
    assert res.status == WF_FAILED


def test_snapshot_save_guard_blocks_late_write(tmp_path, monkeypatch):
    monkeypatch.setattr(config_snapshot, "ROOT", tmp_path)
    repo = config_snapshot.ConfigRepository()
    device = {"key": "ws::dev", "name": "SW1", "vendor": "huawei"}
    cancelled = threading.Event()

    def guard():
        if cancelled.is_set():
            raise RuntimeError("已取消")

    record = repo.save(device, "sysname SW1", workspace_id="ws", session_id="sid",
                       before_write=guard)
    assert record["snapshot_id"]
    cancelled.set()
    with pytest.raises(RuntimeError, match="已取消"):
        repo.save(device, "sysname SW2", workspace_id="ws", session_id="sid",
                  before_write=guard)
    assert len(repo.list_versions(device["key"], workspace_id="ws")) == 1


def test_collect_and_save_checks_cancellation_before_open(monkeypatch, tmp_path):
    from core.workflow_execution import WorkflowCancelled

    opened = []

    def forbidden(*args, **kwargs):
        opened.append(True)
        raise AssertionError("取消后不应连接设备")

    monkeypatch.setattr(config_collect, "_open", forbidden)
    with pytest.raises(WorkflowCancelled):
        config_collect.collect_and_save(
            object(), {"key": "k", "host": "h"}, workspace_id="ws",
            before_save=lambda: (_ for _ in ()).throw(WorkflowCancelled("停")))
    assert opened == []


def test_final_report_json_has_terminal_status_and_execution_state(tmp_path, monkeypatch):
    from core import workflow_report

    monkeypatch.setattr(workflow_report, "ROOT", tmp_path)

    def hang(ctx):
        threading.Event().wait(1)
        return {}

    from core import workflow_report

    def report(ctx):
        draft = workflow_report.build(ctx.spec, results=ctx.results, context=ctx.context,
                                      pending=(ctx.step.step_id,))
        md = workflow_report.write(draft)
        workflow_report.write_json(draft, path=md.with_suffix(".json"))
        return {"report_path": str(md)}

    res = _engine(hang=hang, report=report).run(
        _spec(WorkflowStep("s", "hang", timeout=0.03),
              WorkflowStep("r", "report", depends_on=("s",), run_on_skipped=True)),
        context=_ctx())
    data = json.loads(Path(res.report_path).with_suffix(".json").read_text(encoding="utf-8"))
    assert data["status"] == res.status
    assert data["steps"][0]["status"] == TIMEOUT
    assert data["steps"][0]["termination_confirmed"] is False
    assert data["steps"][1]["status"] == OK


def test_report_handler_side_effect_runs_once_and_final_report_overwrites_draft(tmp_path,
                                                                                monkeypatch):
    from core import workflow_report

    monkeypatch.setattr(workflow_report, "ROOT", tmp_path)
    calls = []

    def report(ctx):
        calls.append(ctx.step.step_id)
        draft = workflow_report.build(ctx.spec, results=ctx.results,
                                      context=ctx.context, pending=(ctx.step.step_id,))
        markdown = workflow_report.write(draft, path=tmp_path / "draft.md")
        json_path = workflow_report.write_json(
            draft, path=tmp_path / "draft.json")
        return {"report_path": str(markdown), "report_json": str(json_path)}

    result = _engine(report=report).run(
        _spec(WorkflowStep("report", "report", run_on_skipped=True)),
        context=_ctx())

    assert result.step("report").status == OK
    assert calls == ["report"]
    assert len(list(tmp_path.glob("*.md"))) == 1
    assert len(list(tmp_path.glob("*.json"))) == 1
    report_json = json.loads((tmp_path / "draft.json").read_text(encoding="utf-8"))
    assert report_json["status"] == result.status
    assert report_json["counts"]["success"] == 1


# ---------------------------------------------------------------- W1：结果快照隔离
def test_late_handler_cannot_mutate_final_step_results():
    """后台线程改写自己手里的 ctx.results，不能污染已返回的执行记录。"""
    def first(ctx):
        return {"value": 1, "nested": {"k": "orig"}}

    def polluter(ctx):
        for row in ctx.results:
            row.note = "被污染"
            row.output["injected"] = True
            nested = row.output.get("nested")
            if isinstance(nested, dict):
                nested["k"] = "污染"
        return {}

    res = _engine(first=first, polluter=polluter).run(
        _spec(WorkflowStep("a", "first"),
              WorkflowStep("b", "polluter", depends_on=("a",))),
        context=_ctx())
    assert res.step("a").status == OK
    assert res.step("a").note == ""
    assert res.step("a").output == {"value": 1, "nested": {"k": "orig"}}
    assert "injected" not in res.step("a").output
    # Snapshot 自身必须是独立对象
    row = res.step("a")
    snap = row.snapshot()
    snap.output["nested"]["k"] = "changed"
    snap.note = "changed"
    assert row.output["nested"]["k"] == "orig"
    assert row.note == ""


# ---------------------------------------------------------------- W2：参数深拷贝
def test_params_are_deep_copied_and_original_stays_bound():
    """动作内改写嵌套参数不能回流到步骤定义（审批绑定的是定义里的原值）。"""
    original = {"opts": {"n": 1}, "lst": [1, 2]}

    def mutate(ctx):
        p = ctx.params
        p["opts"]["n"] = 99
        p["lst"].append(3)
        return {}

    res = _engine(mutate=mutate).run(
        _spec(WorkflowStep("m", "mutate", params=original)), context=_ctx())
    assert res.step("m").status == OK
    assert original["opts"]["n"] == 1
    assert original["lst"] == [1, 2]


def test_params_fallback_records_note_for_non_deepcopyable():
    """不可深拷贝的对象退化为浅拷贝并记录 note，不吞异常让步骤失败。"""
    from core.workflow_engine import StepContext

    class NoCopy:
        def __deepcopy__(self, memo):
            raise TypeError("不可拷贝")

    obj = NoCopy()
    step = WorkflowStep("s", "x", params={"obj": obj})
    ctx = StepContext(context=_ctx(), spec=_spec(step), step=step)
    params = ctx.params
    assert params["obj"] is obj
    assert "深拷贝失败" in ctx.param_copy_note


# ---------------------------------------------------------------- W3：报告终态一致
def test_report_step_output_matches_final_status_and_keeps_paths(tmp_path, monkeypatch):
    """报告文件的终态必须同步回报告步骤 output，且 report_path 不被覆盖。"""
    from core import workflow_report

    monkeypatch.setattr(workflow_report, "ROOT", tmp_path)
    md = tmp_path / "r.md"
    js = tmp_path / "r.json"

    def fail(ctx):
        raise RuntimeError("前置失败")

    def report(ctx):
        draft = workflow_report.build(ctx.spec, results=ctx.results,
                                      context=ctx.context,
                                      pending=(ctx.step.step_id,))
        workflow_report.write(draft, path=md)
        workflow_report.write_json(draft, path=js)
        return {"report_path": str(md), "report_json": str(js),
                "status": "ok", "summary": "草稿摘要"}

    res = _engine(fail=fail, report=report).run(
        _spec(WorkflowStep("f", "fail"),
              WorkflowStep("r", "report", depends_on=("f",), run_on_skipped=True)),
        context=_ctx())
    row = res.step("r")
    assert row.status == OK
    assert row.output["status"] == res.status
    assert row.output["status_text"]
    assert "草稿" not in row.output["summary"]
    assert row.output["counts"]["failed"] == 1
    assert row.output["report_path"] == str(md)
    assert row.output["report_json"] == str(js)
    data = json.loads(js.read_text(encoding="utf-8"))
    assert data["status"] == row.output["status"]


# ---------------------------------------------------------------- W4：连通性取消
def test_probe_all_skips_new_probes_after_cancel(monkeypatch):
    """取消回调抛出后，后续设备不再建立连接，并标记 skipped。"""
    from core import device_conn, device_registry
    from core.workflow_execution import WorkflowCancelled

    called = []

    def fake_tcp(host, port, timeout):
        called.append(host)
        return {"ok": True, "elapsed": 0.01}

    monkeypatch.setattr(device_conn, "probe_tcp", fake_tcp)

    devices = [{"key": f"k{i}", "transport": "telnet",
                "host": f"h{i}", "port": 23} for i in range(3)]

    def cancel():
        raise WorkflowCancelled("停")

    results = device_registry.probe_all(devices=devices, check_cancelled=cancel)
    assert len(results) == 3
    assert all(r.get("skipped") for r in results)
    assert called == []


def test_connectivity_action_checks_cancel_before_probe(monkeypatch):
    """连通性动作入口已取消时直接抛 WorkflowCancelled，不进入探测。"""
    from core import device_registry, workflow_actions
    from core.workflow_execution import WorkflowCancelled

    probe_calls = []

    def fake_probe(devices=None, workspace_id=None, check_cancelled=None):
        probe_calls.append(1)
        return []

    monkeypatch.setattr(device_registry, "probe_all", fake_probe)

    class FakeCtx:
        workspace_id = "ws"

        def __init__(self, cancelled):
            self._cancelled = cancelled

        def prior(self, step_id):
            return {"devices": [{"key": "k", "transport": "telnet",
                                 "host": "h", "port": 23}]}

        def ensure_active(self):
            if self._cancelled:
                raise WorkflowCancelled("停")

    workflow_actions.action_connectivity(FakeCtx(False))
    assert len(probe_calls) == 1
    with pytest.raises(WorkflowCancelled):
        workflow_actions.action_connectivity(FakeCtx(True))
    assert len(probe_calls) == 1


# ---------------------------------------------------------------- W5：执行标记成对
def test_timeout_cooperative_exit_records_both_termination_flags():
    """宽限期内协作退出：requested 与 confirmed 必须同时为 True。"""
    def slow(ctx):
        while not ctx.cancelled():
            time.sleep(0.005)
        return {}

    res = _engine(slow=slow).run(
        _spec(WorkflowStep("s", "slow", timeout=0.04)), context=_ctx())
    row = res.step("s")
    assert row.status == TIMEOUT
    assert row.termination_requested is True
    assert row.termination_confirmed is True
    assert row.late_result_discarded is True
