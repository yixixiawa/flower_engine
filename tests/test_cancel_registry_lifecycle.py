"""全局隔离 Phase 3：取消注册表生命周期收敛与终态回收。

对应 FixPlan §Phase 3 与执行规划 §3.1：
- create 注册活跃 Event、release 终态移除，读取与取消都不再惰性重建；
- 未知/已释放 request_id 的 cancel 为 no-op（不支持「先取消后开始」，无孤儿记录）；
- 成功 / 失败异常 / 取消 / 超时四类终态均释放；
- 迟到取消不污染新请求，A/B 取消隔离，并发 create/cancel/release 不误删。
"""
from __future__ import annotations

import threading
import time

import pytest

from core import request_context as rc
from core import workflow_risk
from core.request_context import RequestContext, cancel_request
from core.workflow_types import StepFailed, WorkflowSpec, WorkflowStep


@pytest.fixture(autouse=True)
def _clean_registry():
    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()
    yield
    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()


@pytest.fixture(autouse=True)
def _clean_effect_registry():
    snapshot = dict(workflow_risk.ACTION_EFFECTS)
    yield
    workflow_risk.ACTION_EFFECTS.clear()
    workflow_risk.ACTION_EFFECTS.update(snapshot)


# ---------------------------------------------------------------- 注册表语义
def test_registry_drains_after_many_requests_complete():
    ctxs = [RequestContext.create(session="A") for _ in range(100)]
    assert len(rc._CANCEL_EVENTS) == 100
    for ctx in ctxs:
        ctx.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_reading_cancelled_never_recreates_released_event():
    ctx = RequestContext.create(session="A")
    ctx.cancel()
    assert ctx.cancelled() is True
    ctx.release()
    for _ in range(10):
        assert ctx.cancelled() is False
    assert len(rc._CANCEL_EVENTS) == 0


def test_late_cancel_does_not_revive_or_pollute_new_request():
    old = RequestContext.create(session="A", request_id="reused-id")
    old.release()
    cancel_request("reused-id")
    assert len(rc._CANCEL_EVENTS) == 0

    new = RequestContext.create(session="B", request_id="reused-id")
    assert new.cancelled() is False
    new.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_unknown_cancel_is_noop():
    cancel_request("")
    cancel_request("unknown-id")
    assert len(rc._CANCEL_EVENTS) == 0
    ctx = RequestContext.create(session="A")
    assert ctx.cancelled() is False
    ctx.release()


def test_cancel_one_does_not_affect_another():
    a = RequestContext.create(session="A")
    b = RequestContext.create(session="B")
    a.cancel()
    assert a.cancelled() is True
    assert b.cancelled() is False
    a.release()
    assert b.cancelled() is False
    b.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_release_is_idempotent():
    ctx = RequestContext.create(session="A")
    ctx.release()
    ctx.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_concurrent_create_cancel_release_no_cross_delete():
    errors: list[BaseException] = []

    def work(i: int) -> None:
        try:
            ctx = RequestContext.create(session=f"S{i}")
            if i % 2 == 0:
                ctx.cancel()
                assert ctx.cancelled() is True
            else:
                assert ctx.cancelled() is False
            ctx.release()
            ctx.release()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(rc._CANCEL_EVENTS) == 0


# ---------------------------------------------------------------- 四类终态（真实入口）
def _engine(**handlers):
    from core.workflow_engine import WorkflowEngine

    eng = WorkflowEngine()
    for name, fn in handlers.items():
        eng.register(name, fn)
        if name not in workflow_risk.ACTION_EFFECTS:
            workflow_risk.register_effect(name, "read", "Phase 3 测试用只读动作")
    return eng


def _spec(**kwargs) -> WorkflowSpec:
    return WorkflowSpec(
        name="Phase3终态校验", session_id="A", workspace_id="default",
        steps=[WorkflowStep("a", "phase3_probe")], **kwargs)


def test_workflow_success_terminal_releases():
    eng = _engine(phase3_probe=lambda ctx: {"ok": True})
    res = eng.run(_spec())
    assert res.status == "ok"
    assert len(rc._CANCEL_EVENTS) == 0


def test_workflow_failure_terminal_releases():
    def boom(ctx):
        raise StepFailed("采集失败")

    eng = _engine(phase3_probe=boom)
    res = eng.run(_spec())
    assert res.status == "failed"
    assert len(rc._CANCEL_EVENTS) == 0


def test_workflow_cancel_terminal_releases():
    def slow(ctx):
        time.sleep(0.2)
        return {"ok": True}

    eng = _engine(phase3_probe=slow)
    timer = threading.Timer(0.02, cancel_request, args=("wf-cancel-id",))
    timer.start()
    try:
        res = eng.run(_spec(request_id="wf-cancel-id"))
    finally:
        timer.join()
    assert res.cancelled is True
    assert len(rc._CANCEL_EVENTS) == 0


def test_workflow_timeout_terminal_releases():
    def slow(ctx):
        time.sleep(0.05)
        return {"ok": True}

    eng = _engine(phase3_probe=slow)
    res = eng.run(_spec(timeout=0.001))
    assert res.status in ("timeout", "partial", "failed")
    assert len(rc._CANCEL_EVENTS) == 0


def test_run_patrol_own_context_released(monkeypatch):
    from core import workflow_patrol

    observed: list[dict] = []

    class FakeEngine:
        def run(self, spec, *, context=None, approvals=None, on_event=None):
            observed.append({
                "active": context.request_id in rc._CANCEL_EVENTS,
                "request_id": context.request_id,
            })
            return type("R", (), {"status": "ok", "counts": lambda self: {}})()

    monkeypatch.setattr(workflow_patrol, "default_engine", FakeEngine)
    workflow_patrol.run_patrol(session="patrol-sid", workspace_id="default")
    assert observed and observed[0]["active"] is True
    assert len(rc._CANCEL_EVENTS) == 0


# ---------------------------------------------------------------- P2-05 重复 ID 与所有权
def test_duplicate_active_request_id_is_rejected():
    first = RequestContext.create(session="A", request_id="dup-id")
    with pytest.raises(rc.RequestIdConflictError) as ei:
        RequestContext.create(session="B", request_id="dup-id")
    assert isinstance(ei.value, rc.SessionError), "冲突应沿用项目身份异常口径"
    assert len(rc._CANCEL_EVENTS) == 1, "拒绝重复创建不得改动原登记"
    # 原请求仍可正常取消、不与他人共享 Event
    first.cancel()
    assert first.cancelled() is True
    first.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_released_id_can_be_reused_with_fresh_event():
    old = RequestContext.create(session="A", request_id="reuse-id")
    old.cancel()
    old.release()
    new = RequestContext.create(session="B", request_id="reuse-id")
    assert new.request_id == "reuse-id"
    assert new.cancelled() is False, "新请求必须拿到全新的未取消 Event"
    new.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_stale_release_does_not_remove_new_registration():
    old = RequestContext.create(session="A", request_id="reuse-release")
    old.release()
    new = RequestContext.create(session="B", request_id="reuse-release")
    old.release()  # 迟到/重复释放
    assert "reuse-release" in rc._CANCEL_EVENTS, "迟到 release 不得删除新注册"
    new.cancel()
    assert new.cancelled() is True
    old.release()
    assert "reuse-release" in rc._CANCEL_EVENTS
    new.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_stale_context_cancelled_does_not_read_new_registration():
    old = RequestContext.create(session="A", request_id="reuse-read")
    old.cancel()
    old.release()
    new = RequestContext.create(session="B", request_id="reuse-read")
    assert old.cancelled() is False, "旧 context 不得读新注册的取消状态"
    assert new.cancelled() is False
    new.cancel()
    assert new.cancelled() is True
    assert old.cancelled() is False
    new.release()
    assert len(rc._CANCEL_EVENTS) == 0


def test_directly_constructed_context_has_no_registry_ownership():
    plain = RequestContext(workspace_id="default", session_id="A",
                           request_id="unregistered", context_version=1)
    assert plain.cancelled() is False
    plain.release()
    assert "unregistered" not in rc._CANCEL_EVENTS


def test_concurrent_same_request_id_only_one_succeeds():
    n = 8
    barrier = threading.Barrier(n)
    results: list[str] = []
    owners: list[RequestContext] = []
    lock = threading.Lock()

    def work(i: int) -> None:
        barrier.wait()
        try:
            ctx = RequestContext.create(session=f"S{i}", request_id="race-id")
        except rc.RequestIdConflictError:
            with lock:
                results.append("conflict")
            return
        with lock:
            results.append("ok")
            owners.append(ctx)

    threads = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 1, f"并发同 ID 只允许一个成功：{results}"
    assert results.count("conflict") == n - 1
    assert len(rc._CANCEL_EVENTS) == 1
    owners[0].release()
    assert len(rc._CANCEL_EVENTS) == 0
