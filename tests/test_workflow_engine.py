"""Phase 9：工作流执行引擎测试（依赖 / 失败终止 / 取消 / 超时 / 重试 / 上下文隔离）。

对应 fixplan2 §7.5 测试要求 1~4 与 6（审批在引擎层的接线）。
"""
from __future__ import annotations

import threading
import time

import pytest

from core import workflow_risk
from core.request_context import RequestContext
from core.workflow_approval import issue
from core.workflow_engine import WorkflowEngine
from core.workflow_types import (
    BLOCKED,
    CANCELLED,
    FAILED,
    OK,
    PENDING,
    SKIPPED,
    TIMEOUT,
    WF_CANCELLED,
    WF_FAILED,
    WF_OK,
    WF_PARTIAL,
    StepFailed,
    StepResult,
    WorkflowSpec,
    WorkflowSpecError,
    WorkflowStep,
)


def _ctx(session: str = "s1", workspace: str = "default") -> RequestContext:
    return RequestContext.create(session=session, workspace_id=workspace)


@pytest.fixture(autouse=True)
def _clean_effect_registry():
    """测试里临时登记的动作效果用完还原，避免污染其它用例的「UNKNOWN 默认拒绝」。"""
    snapshot = dict(workflow_risk.ACTION_EFFECTS)
    yield
    workflow_risk.ACTION_EFFECTS.clear()
    workflow_risk.ACTION_EFFECTS.update(snapshot)


def _engine(**handlers) -> WorkflowEngine:
    """建引擎并给自定义动作登记「只读」效果（否则 UNKNOWN 会被安全策略拒绝）。"""
    eng = WorkflowEngine()
    for name, fn in handlers.items():
        eng.register(name, fn)
        if name not in workflow_risk.ACTION_EFFECTS:
            workflow_risk.register_effect(name, "read", "测试用只读动作")
    return eng


def test_normal_workflow_runs_in_dependency_order():
    seen: list[str] = []

    def a(ctx):
        seen.append("a")
        return {"value": 1}

    def b(ctx):
        seen.append("b")
        assert ctx.prior("a")["value"] == 1
        return {"value": 2}

    def c(ctx):
        seen.append("c")
        return {}

    eng = _engine(step_a=a, step_b=b, step_c=c)
    spec = WorkflowSpec(name="正常流程", workspace_id="default", steps=[
        WorkflowStep("a", "step_a"),
        WorkflowStep("b", "step_b", depends_on=("a",)),
        WorkflowStep("c", "step_c", depends_on=("b",)),
    ])
    res = eng.run(spec, context=_ctx())

    assert res.status == WF_OK
    assert seen == ["a", "b", "c"]
    assert [s.status for s in res.steps] == [OK, OK, OK]
    assert res.facts["b"] == {"value": 2}
    assert res.counts()["success"] == 3


def test_failed_step_aborts_and_dependents_are_skipped():
    def boom(ctx):
        raise StepFailed("采集失败")

    eng = _engine(a=lambda c: {}, boom=boom, tail=lambda c: {})
    spec = WorkflowSpec(name="失败流程", steps=[
        WorkflowStep("a", "a"),
        WorkflowStep("b", "boom", depends_on=("a",)),
        WorkflowStep("c", "tail", depends_on=("b",)),
        WorkflowStep("d", "tail"),
    ])
    res = eng.run(spec, context=_ctx())

    assert res.status == WF_FAILED
    assert res.step("b").status == FAILED
    assert "采集失败" in res.step("b").error
    assert res.step("c").status == SKIPPED
    assert "b" in res.step("c").note
    # 无依赖的步骤在 abort 语义下同样不执行：失败后不再产生任何新结论
    assert res.step("d").status == SKIPPED
    assert res.counts()["unsuccessful"] == 3


def test_step_failure_with_continue_keeps_other_branches():
    def boom(ctx):
        raise StepFailed("配置采集失败")

    eng = _engine(a=lambda c: {}, boom=boom, other=lambda c: {"x": 1})
    spec = WorkflowSpec(name="部分完成", steps=[
        WorkflowStep("a", "a"),
        WorkflowStep("b", "boom", depends_on=("a",), on_failure="continue"),
        WorkflowStep("c", "other", depends_on=("a",)),
        WorkflowStep("d", "other", depends_on=("b",)),
    ])
    res = eng.run(spec, context=_ctx())

    assert res.status == WF_PARTIAL
    assert res.step("b").status == FAILED
    assert res.step("c").status == OK        # 与失败步骤无依赖，继续跑
    assert res.step("d").status == SKIPPED   # 依赖失败步骤 → 未执行


def test_cancel_stops_remaining_steps():
    started = threading.Event()

    def slow(ctx):
        started.set()
        time.sleep(0.2)
        return {}

    def never(ctx):
        raise AssertionError("取消后不应再执行任何步骤")

    ctx = _ctx()
    eng = _engine(slow=slow, never=never)
    spec = WorkflowSpec(name="取消", steps=[
        WorkflowStep("s1", "slow"),
        WorkflowStep("s2", "never", depends_on=("s1",)),
    ])

    threading.Timer(0.05, ctx.cancel).start()
    res = eng.run(spec, context=ctx)

    assert res.cancelled is True
    assert res.status == WF_CANCELLED
    assert res.step("s3") is None
    assert res.step("s2").status == CANCELLED


def test_cancel_before_start_marks_everything_cancelled():
    ctx = _ctx()
    ctx.cancel()
    eng = _engine(a=lambda c: {})
    res = eng.run(WorkflowSpec(name="提前取消",
                               steps=[WorkflowStep("a", "a")]), context=ctx)
    assert res.status == WF_CANCELLED
    assert res.step("a").status == CANCELLED


def test_timeout_marks_step_timeout_and_does_not_hang():
    def hang(ctx):
        time.sleep(0.4)
        return {}

    eng = _engine(hang=hang)
    spec = WorkflowSpec(name="超时", steps=[
        WorkflowStep("slow", "hang", timeout=0.05)])
    t0 = time.time()
    res = eng.run(spec, context=_ctx())
    assert time.time() - t0 < 0.35, "超时后应立即返回，不能等处理函数睡完"
    assert res.step("slow").status == TIMEOUT
    assert res.status == WF_FAILED


def test_retry_until_success():
    calls = {"n": 0}

    def flaky(ctx):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("暂时不可达")
        return {"ok": True}

    eng = _engine(flaky=flaky)
    spec = WorkflowSpec(name="重试",
                        steps=[WorkflowStep("s", "flaky", max_attempts=3)])
    res = eng.run(spec, context=_ctx())
    assert res.step("s").status == OK
    assert res.step("s").attempts == 3
    assert calls["n"] == 3


def test_retry_stops_when_no_more_attempts():
    calls = {"n": 0}

    def always_fail(ctx):
        calls["n"] += 1
        raise RuntimeError("一直失败")

    eng = _engine(f=always_fail, other=lambda c: {})
    spec = WorkflowSpec(name="重试失败", steps=[
        WorkflowStep("s", "f", max_attempts=2, on_failure="continue"),
        WorkflowStep("t", "other")])
    res = eng.run(spec, context=_ctx())
    assert res.step("s").status == FAILED
    assert res.step("s").attempts == 2
    assert calls["n"] == 2
    assert res.status == WF_PARTIAL


def test_missing_handler_fails_step_without_crashing():
    workflow_risk.register_effect("no_handler_action", "read", "故意不注册处理函数")
    eng = WorkflowEngine()
    res = eng.run(WorkflowSpec(name="缺动作", steps=[
        WorkflowStep("s", "no_handler_action")]), context=_ctx())
    assert res.step("s").status == FAILED
    assert "未注册" in res.step("s").error


def test_spec_validation_rejects_cycle_and_duplicate():
    spec = WorkflowSpec(name="环", steps=[
        WorkflowStep("a", "x", depends_on=("b",)),
        WorkflowStep("b", "x", depends_on=("a",)),
    ])
    problems = spec.validate()
    assert any("成环" in p for p in problems)

    dup = WorkflowSpec(name="重复", steps=[WorkflowStep("a", "x"),
                                           WorkflowStep("a", "x")])
    assert any("重复" in p for p in dup.validate())

    with pytest.raises(WorkflowSpecError):
        WorkflowEngine().run(spec, context=_ctx())


def test_invalid_on_failure_rejected_at_definition():
    with pytest.raises(WorkflowSpecError):
        WorkflowStep("a", "x", on_failure="ignore")


def test_two_workflows_do_not_mix_context():
    """两个工作流并发跑：各自步骤只看到自己的 session/workspace。"""
    seen: dict[str, list[str]] = {"A": [], "B": []}

    def make(tag: str):
        def handler(ctx):
            time.sleep(0.02)
            seen[tag].append(f"{ctx.workspace_id}/{ctx.session_id}")
            return {"tag": tag}
        return handler

    def worker(tag: str, session: str, workspace: str):
        ctx = _ctx(session=session, workspace=workspace)
        spec = WorkflowSpec(name=tag, workspace_id=workspace, session_id=session,
                            steps=[WorkflowStep("s1", "handler"),
                                   WorkflowStep("s2", "handler", depends_on=("s1",))])
        engine = _engine(handler=make(tag))
        return engine.run(spec, context=ctx)

    results: dict[str, object] = {}

    def run(tag, session, workspace):
        results[tag] = worker(tag, session, workspace)

    t1 = threading.Thread(target=run, args=("A", "sid-A", "ws-A"))
    t2 = threading.Thread(target=run, args=("B", "sid-B", "ws-B"))
    t1.start(); t2.start(); t1.join(); t2.join()

    assert seen["A"] == ["ws-A/sid-A"] * 2
    assert seen["B"] == ["ws-B/sid-B"] * 2
    assert results["A"].facts["s2"]["tag"] == "A"
    assert results["B"].facts["s2"]["tag"] == "B"


def test_l2_step_blocked_without_approval_then_allowed_with_token():
    ran: list[int] = []

    def write(ctx):
        ran.append(1)
        return {"done": True}

    workflow_risk.register_effect("write", "write", "测试用写操作")
    eng = _engine(write=write)
    spec = WorkflowSpec(name="写操作", workspace_id="default", session_id="s1",
                        steps=[WorkflowStep("w", "write", params={"vlan": 10})])

    blocked = eng.run(spec, context=_ctx())
    assert blocked.step("w").status == BLOCKED
    assert blocked.status == "blocked"
    assert ran == []

    ctx = _ctx()
    token = issue(workflow_id=spec.workflow_id, step_id="w", action="write",
                  params={"vlan": 10}, workspace_id="default", session_id="s1",
                  request_id=ctx.request_id, approver="yixixiawa")["token"]
    ok = eng.run(spec, context=ctx, approvals={"w": token})
    assert ok.step("w").status == OK
    assert ok.step("w").approval_id
    assert ran == [1]


def test_all_steps_share_the_same_request_context():
    """作用域冻结：步骤拿到的是同一个 RequestContext 对象，不是重新查全局会话。"""
    seen = []

    def h(ctx):
        seen.append((ctx.context, ctx.session_id, ctx.workspace_id))
        return {}

    ctx = _ctx(session="sid-frozen", workspace="ws-frozen")
    eng = _engine(h=h)
    eng.run(WorkflowSpec(name="共享上下文", workspace_id="ws-frozen",
                         session_id="sid-frozen",
                         steps=[WorkflowStep("s1", "h"),
                                WorkflowStep("s2", "h", depends_on=("s1",))]),
            context=ctx)
    assert [id(x[0]) for x in seen] == [id(ctx), id(ctx)]
    assert {x[1] for x in seen} == {"sid-frozen"}
    assert {x[2] for x in seen} == {"ws-frozen"}


def test_step_result_terminal_state_is_immutable():
    row = StepResult("s", "a")
    row.finish(FAILED, error="挂了")
    row.finish(OK)
    assert row.status == FAILED
    assert row.error == "挂了"
