"""全局隔离 Phase 2：GUI 提问入口必须冻结真实会话身份（integration / Qt）。"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

pytestmark = pytest.mark.integration

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


@pytest.fixture(autouse=True)
def _isolate_cancel_registry():
    """与其他用例隔离取消注册表，避免历史用例未 release 的条目污染断言。"""
    from core import request_context as rc

    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()
    yield
    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()


@pytest.fixture(scope="module")
def _qt_app():
    from PyQt6.QtWidgets import QApplication

    global _APP
    _APP = QApplication.instance() or QApplication([])
    yield _APP


@pytest.mark.anyio
async def test_gui_ask_rejects_missing_sid_without_default_fallback(_qt_app):
    """GUI 业务提问缺 sid 时明确拒绝，不静默回退 default、不创建请求上下文。"""
    from gui import worker as gw

    logs: list[str] = []
    states: list[str] = []

    class _Sig:
        def __init__(self, sink):
            self.sink = sink

        def emit(self, value):
            self.sink.append(value)

    fake = SimpleNamespace(
        sig_log=_Sig(logs), sig_state=_Sig(states),
        _emit=lambda *a, **k: pytest.fail("缺 sid 不应发出任何请求事件"),
    )
    await gw.AgentWorker._ask(fake, {"text": "你好"})
    assert any("缺少会话标识" in line for line in logs)
    assert states == ["就绪"]


@pytest.mark.anyio
async def test_gui_ask_early_terminal_releases_cancel_entry(_qt_app):
    """_ask 在 transition=False 早退时也必须释放取消条目（Phase 3）。"""
    from core import request_context as rc
    from gui import worker as gw

    logs: list[str] = []

    class _Sig:
        def emit(self, value):
            logs.append(value)

    class _Events:
        def register(self, scope):
            pass

        def transition(self, request_id, state):
            return False  # 台账已收口 → 触发早退分支

    fake = SimpleNamespace(
        sig_log=_Sig(), sig_state=_Sig(), _emit=lambda *a, **k: None,
        _events=_Events(),
    )
    await gw.AgentWorker._ask(fake, {"sid": "A", "text": "你好"})
    assert any("已收口" in line for line in logs)
    assert len(rc._CANCEL_EVENTS) == 0


@pytest.mark.anyio
async def test_gui_switch_during_running_request_keeps_frozen_identity(_qt_app, monkeypatch):
    """S2：GUI 提问运行期间切到 B，A 的请求身份与取消条目归属不变。"""
    from core import request_context as rc
    from core import session_skills as ss
    from core.conversation_service import ConversationResult
    from gui import worker as gw

    captured: dict = {}

    class FakeService:
        def __init__(self, hub):
            pass

        async def run(self, text, **kwargs):
            ss.use_session("B")   # 请求执行中，用户切到 B
            captured["session"] = kwargs.get("session")
            captured["context"] = kwargs.get("context")
            captured["current_during_run"] = ss.current()
            return ConversationResult("来自 A", {"kind": "agent"})

    monkeypatch.setattr(gw, "ConversationService", FakeService)
    monkeypatch.setattr(gw, "get_provider", lambda name: type(
        "P", (), {"name": name, "model": name})())
    monkeypatch.setattr(gw, "decide_route", lambda *a, **k: SimpleNamespace(
        snapshot=lambda: None))
    monkeypatch.setattr(gw, "load_policy", lambda: object())
    monkeypatch.setattr(gw, "find_mmproj", lambda *a, **k: None)

    ss.use_session("A")
    worker = gw.AgentWorker()
    await worker._ask({"text": "你好", "sid": "A"})

    assert captured["session"] == "A"
    assert captured["context"].session_id == "A"
    assert captured["current_during_run"] == "B"
    assert ss.current() == "B"
    assert len(rc._CANCEL_EVENTS) == 0
