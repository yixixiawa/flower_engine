"""AgentWorker._ask 异常路径：确保请求在任何异常下都能收口。

这些路径以前在 try/finally 之外：
- get_provider 抛 KeyError（配置文件删了该模型）；
- 视觉桥接 describe_images 抛异常（视觉模型未就绪 / CancelledError）。

Phase 6 起「收口」的含义更严格：不只 busy 要复位，请求台账必须落到终态
（completed / failed / cancelled），且每个事件都带 request_id。本测试用真实的
QThread 对象但不起线程，直接 await _ask，从 sig_event 的事件流断言收口逻辑。
"""
from __future__ import annotations

import pytest

pytest.importorskip("PyQt6.QtCore")
pytest.importorskip("PyQt6.QtWidgets")

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def _qt_app():
    """必须持有 QApplication 引用：被 GC 后任何 QWidget 都会 qFatal 静默退出。"""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app   # 保活，不 close


def _collect(worker):
    """收集事件流；返回 (events, summarize)——summarize 必须在 await 之后再调用。"""
    from core.event_identity import EventType

    events = []
    worker.sig_event.connect(events.append)

    def summarize():
        def of(kind):
            return [e for e in events if e.event_type == kind]

        return {
            "busy": [bool(e.payload.get("busy")) for e in of(EventType.BUSY_CHANGED)],
            "errors": [str(e.payload.get("text", "")) for e in of(EventType.ERROR)],
            "done": [e.payload.get("meta") or {} for e in of(EventType.ANSWER_DONE)],
            "finished": [e.payload.get("state") for e in of(EventType.REQUEST_FINISHED)],
            "cancelled": of(EventType.CANCELLED),
            "request_ids": {e.scope.request_id
                            for e in of(EventType.REQUEST_FINISHED)},
        }

    return events, summarize


def _make_worker(monkeypatch, *, provider_error=False, vision_error=False):
    """构造一个不起线程的 AgentWorker。"""
    import gui.worker as wm

    monkeypatch.setattr(wm, "active_name", lambda: "fake-provider")
    if provider_error:
        def _bad_provider(_name):
            raise KeyError("提供方已被删除")
        monkeypatch.setattr(wm, "get_provider", _bad_provider)
    else:
        monkeypatch.setattr(wm, "get_provider", lambda _n: _FakeProvider())

    monkeypatch.setattr(wm, "describe_images",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("识图模型未就绪"))
                        if vision_error else "桥接结论")

    worker = wm.AgentWorker()
    if vision_error:
        async def _no_vision():
            return None
        worker._ensure_vision = _no_vision
    return worker


class _FakeProvider:
    name = "fake"
    supports_vision = False
    supports_tools = False
    needs_key = False


@pytest.mark.anyio
async def test_get_provider_error_releases_busy(monkeypatch, _qt_app):
    """提供方失效：busy 先 True 后 False，请求落到 failed 终态，错误带身份。"""
    worker = _make_worker(monkeypatch, provider_error=True)
    events, summarize = _collect(worker)
    await worker._ask({"text": "你好", "sid": "s1", "provider": "已删除的模型"})
    seen = summarize()

    assert seen["busy"] == [True, False], f"异常路径未收口：busy={seen['busy']}"
    assert seen["errors"] and "提供方已被删除" in seen["errors"][0]
    assert seen["finished"] == ["failed"]
    assert seen["request_ids"], "request_finished 必须带 request_id"
    assert all(e.scope.session_id == "s1" for e in events if e.scope.is_request)


@pytest.mark.anyio
async def test_vision_bridge_error_releases_busy(monkeypatch, _qt_app):
    """视觉桥接抛异常：finally 必须执行，busy(False) 不可缺席。"""
    worker = _make_worker(monkeypatch, vision_error=True)
    _events, summarize = _collect(worker)
    await worker._ask({"text": "看图", "sid": "s1", "images": ["/tmp/x.png"]})
    seen = summarize()

    assert seen["busy"] == [True, False], f"视觉桥接异常未收口：busy={seen['busy']}"
    assert seen["errors"] and "识图模型未就绪" in seen["errors"][0]
    assert seen["finished"] == ["failed"]


@pytest.mark.anyio
async def test_answer_done_still_emitted_on_success(monkeypatch, _qt_app):
    """正常路径：answer_done 带 meta，请求落到 completed。"""
    worker = _make_worker(monkeypatch)
    monkeypatch.setattr("core.conversation_service.ConversationService.run",
                        lambda self, *a, **k: _fake_run())
    _events, summarize = _collect(worker)
    await worker._ask({"text": "你好", "sid": "s1"})
    seen = summarize()

    assert seen["busy"] == [True, False]
    assert seen["done"] and seen["done"][0]["sid"] == "s1"
    assert seen["finished"] == ["completed"]


async def _fake_run():
    class _R:
        answer = "你好"
        meta = {"kind": "agent", "provider": "fake", "elapsed": 0.1}
    return _R()


@pytest.mark.anyio
async def test_session_drift_does_not_pollute_history(monkeypatch, _qt_app):
    """会话漂移中止：不写 history、不发 answer_done，状态记 cancelled。"""
    import gui.worker as wm
    from core import session_skills as ss

    monkeypatch.setattr(wm, "active_name", lambda: "fake")
    monkeypatch.setattr(wm, "get_provider", lambda _n: _FakeProvider())
    monkeypatch.setattr(ss, "current", lambda: "另一个会话", raising=False)

    async def _drift(self, *a, **k):
        raise wm.SessionDrifted("会话已被切走")

    monkeypatch.setattr("core.conversation_service.ConversationService.run", _drift)

    worker = wm.AgentWorker()
    _events, summarize = _collect(worker)

    await worker._ask({"text": "查版本", "sid": "旧会话", "provider": "fake"})
    seen = summarize()

    assert seen["done"] == [], "中止文本绝不能作为正常回答发出（会被存盘）"
    assert worker._history == [], "中止文本绝不能注入模型 history"
    assert seen["busy"] == [True, False]
    assert seen["finished"] == ["cancelled"]
    assert seen["cancelled"], "漂移中止也要发 cancelled 事件（GUI 用它收尾气泡）"


@pytest.mark.anyio
async def test_cancel_request_is_idempotent(monkeypatch, _qt_app):
    """重复取消同一 request_id 不抛异常，且请求落到 cancelled（P6 测试 8）。"""
    worker = _make_worker(monkeypatch)
    _events, summarize = _collect(worker)

    async def _blocked(self, *a, **k):
        # 模拟「取消发生在模型调用之前」：_ask 进入时取消标志已置位。
        from core.agent import RequestCancelled

        raise RequestCancelled("用户取消")

    monkeypatch.setattr("core.conversation_service.ConversationService.run", _blocked)
    await worker._ask({"text": "你好", "sid": "s1"})
    seen = summarize()
    rid = next(iter(seen["request_ids"]), "")

    worker.cancel_request(rid)
    worker.cancel_request(rid)     # 幂等：第二次不应抛
    worker.cancel_request("")      # 空 id 也不应抛
    assert seen["finished"] == ["cancelled"]
