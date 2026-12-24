"""全局隔离 Phase 2：GUI 提问入口必须冻结真实会话身份（integration / Qt）。"""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

pytest.importorskip("PyQt6.QtWidgets")

pytestmark = pytest.mark.integration

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_APP = None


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
