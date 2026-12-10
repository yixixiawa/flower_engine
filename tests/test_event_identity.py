"""事件身份与请求状态机（fixplan2 Phase 6，P6-01/P6-03/P6-05）。

这里只测纯逻辑模块：不依赖 Qt、不碰磁盘。
"""
from __future__ import annotations

import pytest

from core.event_identity import (
    EventScope,
    EventType,
    GuiEvent,
    RequestRegistry,
    RequestState,
)
from core.request_context import RequestContext


# ---------------------------------------------------------------- EventScope

def test_scope_from_context_carries_all_identity_fields():
    ctx = RequestContext.create(session="s1", workspace_id="ws1")
    scope = EventScope.from_context(ctx)

    assert scope.request_id == ctx.request_id
    assert scope.session_id == "s1"
    assert scope.workspace_id == "ws1"
    assert scope.kind == "request"
    assert scope.is_request and not scope.is_session


def test_app_and_session_scopes_are_distinct():
    app = EventScope.app()
    sess = EventScope.for_session("s1", "ws1")

    assert not app.is_request and not app.is_session
    assert app.request_id == ""
    assert sess.is_session and sess.request_id == ""
    assert sess.session_id == "s1"
    # 会话级作用域不能冒充请求：GUI 的 _display_allowed 依赖这个区别
    assert not sess.is_request


def test_gui_event_copies_payload():
    payload = {"a": 1}
    ev = GuiEvent.make(EventType.STATS, payload, EventScope.app())
    payload["a"] = 2

    assert ev.payload["a"] == 1, "事件必须持有 payload 的快照"
    assert ev.as_dict()["event_type"] == "stats"


# ---------------------------------------------------------------- 状态机

@pytest.mark.parametrize("start,target,allowed", [
    (RequestState.CREATED, RequestState.RUNNING, True),
    (RequestState.RUNNING, RequestState.COMPLETED, True),
    (RequestState.RUNNING, RequestState.FAILED, True),
    (RequestState.RUNNING, RequestState.CANCELLED, True),
    (RequestState.COMPLETED, RequestState.RUNNING, False),
    (RequestState.COMPLETED, RequestState.FAILED, False),
    (RequestState.CANCELLED, RequestState.COMPLETED, False),
    (RequestState.FAILED, RequestState.COMPLETED, False),
    (RequestState.CREATED, RequestState.CREATED, False),
])
def test_transition_rules(start, target, allowed):
    assert start.can_transition_to(target) is allowed


def test_terminal_state_is_irreversible():
    reg = RequestRegistry()
    scope = EventScope.for_request("r1", "s1", "ws1")
    reg.register(scope)
    assert reg.transition("r1", RequestState.RUNNING) is True
    assert reg.finish("r1", RequestState.CANCELLED) is True
    assert reg.state_of("r1") is RequestState.CANCELLED

    # 取消之后又「完成」：必须拒绝，否则界面上会出现「取消了却又有答案」
    assert reg.finish("r1", RequestState.COMPLETED) is False
    assert reg.transition("r1", RequestState.RUNNING) is False
    assert reg.state_of("r1") is RequestState.CANCELLED


def test_finish_rejects_non_terminal_state():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("r1", "s1"))
    with pytest.raises(ValueError):
        reg.finish("r1", RequestState.RUNNING)


def test_register_is_idempotent():
    reg = RequestRegistry()
    scope = EventScope.for_request("r1", "s1")
    first = reg.register(scope)
    second = reg.register(scope)

    assert first is second
    assert len(reg.snapshot()) == 1


def test_latest_for_session_tracks_newest_not_last_finished():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("a", "s1"))
    reg.register(EventScope.for_request("b", "s1"))

    assert reg.latest_for_session("s1") == "b"
    # a 迟到收口不改变「最新一轮」的判定
    reg.finish("a", RequestState.COMPLETED)
    assert reg.latest_for_session("s1") == "b"


def test_active_and_terminal_queries():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("a", "s1"))
    reg.register(EventScope.for_request("b", "s2"))
    reg.finish("a", RequestState.FAILED)

    assert reg.is_terminal("a") and not reg.is_active("a")
    assert reg.is_active("b") and not reg.is_terminal("b")
    assert reg.state_of("unknown") is None
    assert reg.is_active("unknown") is False


def test_note_event_only_counts_known_requests():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("a", "s1"))
    reg.note_event("a")
    reg.note_event("a")
    reg.note_event("ghost")

    assert reg.get("a").events == 2
    assert reg.get("ghost") is None


def test_purge_sessions_drops_deleted_scope():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("a", "s1"))
    reg.register(EventScope.for_request("b", "s2"))

    removed = reg.purge_sessions(["s1"])

    assert removed == 1
    assert reg.get("b") is None
    assert reg.get("a") is not None
    assert reg.latest_for_session("s2") == ""


def test_purge_finished_keeps_recent():
    reg = RequestRegistry()
    for i in range(5):
        rid = f"r{i}"
        reg.register(EventScope.for_request(rid, "s1"))
        reg.finish(rid, RequestState.COMPLETED)

    reg.purge_finished(keep=2)

    assert reg.get("r0") is None
    assert reg.get("r3") is not None and reg.get("r4") is not None


def test_requests_for_session_filters():
    reg = RequestRegistry()
    reg.register(EventScope.for_request("a", "s1"))
    reg.register(EventScope.for_request("b", "s2"))

    ids = {r.request_id for r in reg.requests_for_session("s1")}
    assert ids == {"a"}
