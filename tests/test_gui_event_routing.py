"""GUI 事件身份与请求生命周期隔离（fixplan2 Phase 6，P6-02/P6-03/P6-04）。

覆盖 fixplan §4.5 的场景：
1. A 请求运行期间切换到 B        6. 旧请求事件不覆盖新请求界面
2. A 请求完成后写回 A            7. 已删除会话的迟到事件不建数据
3. A 取消时 B 正常运行           8. 重复取消不抛异常
4. A 异常不覆盖 B 的状态         9. 多请求统计不串线
5. A 结束不清 B 的 busy          10. 事件都带 request_id
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("PyQt6.QtWidgets")

pytestmark = pytest.mark.integration

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


@pytest.fixture()
def window(tmp_path, monkeypatch):
    import gui.store as gs
    import gui.main_window as mw
    import gui.worker as gw

    monkeypatch.setattr(gs, "STORE_FILE", tmp_path / "sessions.json")
    gs.STORE_FILE.write_text(json.dumps(
        {"version": 1, "sessions": [
            {"sid": "A", "title": "配置SW1",
             "records": [{"question": "q0", "answer": "a0"}]},
            {"sid": "B", "title": "排查VLAN",
             "records": [{"question": "q1", "answer": "a1"}]}]},
        ensure_ascii=False), encoding="utf-8")

    class _FakeWorker(gw.AgentWorker):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.jobs = []
            self.cancelled = []

        def submit(self, kind, **payload):
            self.jobs.append((kind, payload))

        def cancel_request(self, request_id):
            self.cancelled.append(request_id)

        def start(self):
            pass

    monkeypatch.setattr(mw, "AgentWorker", _FakeWorker)

    global _APP
    from PyQt6.QtWidgets import QApplication
    # QApplication 必须由 Python 侧持有引用，否则被 GC 后 C++ app 销毁
    _APP = QApplication.instance() or QApplication([])
    w = mw.MainWindow({})
    yield w
    w.close()


# ---------------------------------------------------------------- 事件构造

def _scope(rid: str, sid: str, ws: str = "ws"):
    from core.event_identity import EventScope

    return EventScope.for_request(rid, sid, ws)


def _event(kind: str, rid: str, sid: str, **payload):
    from core.event_identity import GuiEvent

    return GuiEvent.make(kind, payload, _scope(rid, sid))


def _start(window, rid: str, sid: str):
    from core.event_identity import EventType

    window._on_worker_event(_event(EventType.REQUEST_STARTED, rid, sid, mode="agent"))


def _token(window, rid: str, sid: str, text: str, channel: str = "answer"):
    from core.event_identity import EventType

    window._on_worker_event(_event(EventType.TOKEN_UPDATE, rid, sid,
                                   channel=channel, text=text))


def _done(window, rid: str, sid: str, answer: str = "答案"):
    from core.event_identity import EventType

    window._on_worker_event(_event(
        EventType.ANSWER_DONE, rid, sid, answer=answer,
        meta={"sid": sid, "question": "问", "mode": "agent",
              "provider": "fake", "elapsed": 0.2}))


def _finish(window, rid: str, sid: str, state: str = "completed"):
    from core.event_identity import EventType

    window._on_worker_event(_event(EventType.REQUEST_FINISHED, rid, sid,
                                   state=state, elapsed=0.2))


def _busy(window, rid: str, sid: str, busy: bool):
    from core.event_identity import EventType

    window._on_worker_event(_event(EventType.BUSY_CHANGED, rid, sid, busy=busy))


# ---------------------------------------------------------------- 场景 1/6

def test_running_request_does_not_paint_into_other_session(window):
    """A 运行中切到 B：A 的流式片段不得出现在 B 的对话区。"""
    window._switch_session("A")
    _start(window, "rA", "A")
    _busy(window, "rA", "A", True)
    _token(window, "rA", "A", "A 的输出")
    window._flush_stream()
    assert window.chat.bubble_count() >= 1

    window._switch_session("B")
    before = window.chat.bubble_count()
    _token(window, "rA", "A", "切走之后的片段")
    window._flush_stream()

    assert window.chat.bubble_count() == before, "B 的对话区被 A 的片段污染了"
    assert "切走之后的片段" not in "".join(
        b.text() for b in window.chat._bubbles)


def test_old_request_of_same_session_does_not_overwrite_new(window):
    """同一会话里旧请求的迟到片段/统计不得覆盖新请求（测试 6）。"""
    window._switch_session("A")
    _start(window, "r1", "A")
    _token(window, "r1", "A", "第一轮")
    window._flush_stream()

    _start(window, "r2", "A")          # 新一轮：_view_request 指向 r2
    _token(window, "r1", "A", "旧的迟到片段")
    _token(window, "r2", "A", "第二轮")
    window._flush_stream()

    text = window.chat._bubbles[-1].text()
    assert "第二轮" in text
    assert "旧的迟到片段" not in text


# ---------------------------------------------------------------- 场景 2

def test_answer_done_writes_back_to_original_session(window):
    """A 完成时界面在 B：结果写回 A，B 的对话区不动（测试 2）。"""
    window._switch_session("A")
    _start(window, "rA", "A")
    window._switch_session("B")
    before = window.chat.bubble_count()

    _done(window, "rA", "A", "A 的最终答案")

    session_a = window.store.get("A")
    assert session_a is not None
    assert session_a.records[-1]["answer"] == "A 的最终答案"
    assert len(window.store.get("B").records) == 1, "B 被写入了别人的记录"
    assert window.chat.bubble_count() == before


# ---------------------------------------------------------------- 场景 3/5

def test_finish_of_other_request_keeps_current_busy(window):
    """A 结束不得清掉 B 的 busy（测试 5）；B 仍能继续出片段。"""
    window._switch_session("B")
    _start(window, "rB", "B")
    _busy(window, "rB", "B", True)
    assert window._busy is True

    # A（界面上早已结束的请求）发来终态与 busy(False)
    _finish(window, "rA", "A", "completed")
    _busy(window, "rA", "A", False)

    assert window._busy is True, "A 的收口把 B 的 busy 清掉了"
    assert window.send_btn.text() == "停止"

    _token(window, "rB", "B", "B 仍在输出")
    window._flush_stream()
    assert "B 仍在输出" in window.chat._bubbles[-1].text()

    _finish(window, "rB", "B", "completed")
    assert window._busy is False
    assert window.send_btn.text() == "发送"


# ---------------------------------------------------------------- 场景 4

def test_error_of_other_request_is_not_shown(window):
    """A 异常时界面在 B：不往 B 贴错误气泡（测试 4）。"""
    from core.event_identity import EventType

    window._switch_session("B")
    window.chat.clear()
    before = window.chat.bubble_count()

    window._on_worker_event(_event(EventType.ERROR, "rA", "A",
                                   text="A 挂了", fatal=False))

    assert window.chat.bubble_count() == before
    assert "A 挂了" in window.log_view.toPlainText()


# ---------------------------------------------------------------- 场景 7

def test_late_answer_for_deleted_session_is_dropped(window):
    """会话已删除：迟到的 answer_done 不得新建会话或写记录（测试 7）。"""
    window._switch_session("A")
    _start(window, "rA", "A")
    window.store.delete("A")
    window._view_request.pop("A", None)

    _done(window, "rA", "A", "迟到答案")

    assert window.store.get("A") is None, "迟到的回答凭空造了一个会话"
    assert "丢弃" in window.log_view.toPlainText()


# ---------------------------------------------------------------- 场景 8

def test_repeated_cancel_is_idempotent(window):
    """重复取消同一 request_id：只发一次、不抛异常（测试 8）。"""
    window._switch_session("A")
    _start(window, "rA", "A")
    _busy(window, "rA", "A", True)

    window._cancel_current_request()
    window._cancel_current_request()

    assert window.worker.cancelled == ["rA"]
    assert window.send_btn.text() == "取消中…"

    _finish(window, "rA", "A", "cancelled")
    assert window.send_btn.text() == "发送"
    assert window._busy is False


def test_cancel_only_targets_busy_request(window):
    """取消只作用于持有 busy 的 request_id（P6-04）。"""
    window._switch_session("A")
    _start(window, "rOld", "A")
    _finish(window, "rOld", "A", "completed")
    _start(window, "rA", "A")
    _busy(window, "rA", "A", True)

    window._cancel_current_request()

    assert window.worker.cancelled == ["rA"]


# ---------------------------------------------------------------- 场景 9

def test_stats_are_kept_per_request(window):
    """两个请求的 token 统计互不覆盖（测试 9）。"""
    from core.event_identity import EventType

    window._switch_session("A")
    _start(window, "rA", "A")
    window._on_worker_event(_event(EventType.STATS, "rA", "A",
                                   output_tokens=10, think=1, answer=9,
                                   cumulative={"output_tokens": 10,
                                               "think": 1, "answer": 9}))

    _start(window, "rB", "A")
    window._on_worker_event(_event(EventType.STATS, "rB", "A",
                                   output_tokens=3, think=0, answer=3,
                                   cumulative={"output_tokens": 3,
                                               "think": 0, "answer": 3}))

    assert window._request_stats["rA"]["output_tokens"] == 10
    assert window._request_stats["rB"]["output_tokens"] == 3
    # 界面显示的是当前（最新）请求的数字
    assert "token：3" in window.status_right.text()


# ---------------------------------------------------------------- 场景 10

def test_events_without_identity_are_ignored(window):
    """非 GuiEvent（旧式裸值）不被当作事件处理，避免误判身份。"""
    before = window.chat.bubble_count()
    window._on_worker_event({"event_type": "answer_done"})

    assert window.chat.bubble_count() == before


def test_worker_events_all_carry_request_id(window, monkeypatch):
    """真实 Worker 的请求生命周期事件都带 request_id（测试 10）。"""
    import gui.worker as gw
    from core.event_identity import EventType

    monkeypatch.setattr(gw, "active_name", lambda: "fake")
    monkeypatch.setattr(gw, "get_provider", lambda _n: _Provider())
    monkeypatch.setattr("core.conversation_service.ConversationService.run",
                        lambda self, *a, **k: _fake_run())

    worker = gw.AgentWorker()
    events = []
    worker.sig_event.connect(events.append)
    import asyncio

    asyncio.run(worker._ask({"text": "你好", "sid": "A", "workspace_id": "ws"}))

    lifecycle = [e for e in events
                 if e.event_type in {EventType.REQUEST_STARTED,
                                     EventType.ANSWER_DONE,
                                     EventType.REQUEST_FINISHED,
                                     EventType.BUSY_CHANGED}]
    assert lifecycle
    assert all(e.scope.request_id for e in lifecycle)
    assert all(e.scope.session_id == "A" for e in lifecycle)
    assert all(e.scope.workspace_id == "ws" for e in lifecycle)


class _Provider:
    name = "fake"
    supports_vision = False
    supports_tools = False
    needs_key = False


async def _fake_run():
    class _R:
        answer = "你好"
        meta = {"kind": "agent", "provider": "fake", "elapsed": 0.1}
    return _R()
