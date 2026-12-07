"""AgentWorker._ask 异常路径：确保发送按钮在任何异常下都能复位。

这些路径以前在 try/finally 之外：
- get_provider 抛 KeyError（配置文件删了该模型）；
- 视觉桥接 describe_images 抛异常（视觉模型未就绪 / CancelledError）。

异常被 _pump 捕获后 sig_busy(False) 永不发出 → 发送按钮永久禁用、空气泡
永久停在「生成中…」。本测试用真实的 QThread 对象但不起线程，直接 await _ask，
用信号记录断言收口逻辑。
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


def _make_worker(monkeypatch, *, provider_error=False, vision_error=False):
    """构造一个不起线程的 AgentWorker，记录 busy/error/log 信号。"""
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
    busy: list[bool] = []
    errors: list[str] = []
    worker.sig_busy.connect(lambda v: busy.append(v))
    worker.sig_error.connect(lambda t: errors.append(t))
    if vision_error:
        async def _no_vision():
            return None
        worker._ensure_vision = _no_vision
    return worker, busy, errors


class _FakeProvider:
    name = "fake"
    supports_vision = False
    supports_tools = False
    needs_key = False


@pytest.mark.anyio
async def test_get_provider_error_releases_busy(monkeypatch, _qt_app):
    """提供方失效时：sig_busy 先 True 后必须 False（否则发送按钮永久禁用）。"""
    worker, busy, errors = _make_worker(monkeypatch, provider_error=True)
    await worker._ask({"text": "你好", "sid": "s1", "provider": "已删除的模型"})
    assert busy == [True, False], f"异常路径未收口：busy={busy}"
    assert errors and "提供方已被删除" in errors[0]


@pytest.mark.anyio
async def test_vision_bridge_error_releases_busy(monkeypatch, _qt_app):
    """视觉桥接抛异常时：finally 必须执行，sig_busy(False) 不可缺席。"""
    worker, busy, errors = _make_worker(monkeypatch, vision_error=True)
    await worker._ask({"text": "看图", "sid": "s1", "images": ["/tmp/x.png"]})
    assert busy == [True, False], f"视觉桥接异常未收口：busy={busy}"
    assert errors and "识图模型未就绪" in errors[0]


@pytest.mark.anyio
async def test_answer_done_still_emitted_on_success(monkeypatch, _qt_app):
    """正常路径不受影响：sig_busy 收口 + sig_answer_done 仍发出。"""
    worker, busy, errors = _make_worker(monkeypatch)
    monkeypatch.setattr("core.conversation_service.ConversationService.run",
                        lambda self, *a, **k: _fake_run())
    done: list[dict] = []
    worker.sig_answer_done.connect(lambda a, m: done.append(m))
    await worker._ask({"text": "你好", "sid": "s1"})

    assert busy == [True, False]
    assert done and done[0]["sid"] == "s1"


async def _fake_run():
    class _R:
        answer = "你好"
        meta = {"kind": "agent", "provider": "fake", "elapsed": 0.1}
    return _R()


@pytest.mark.anyio
async def test_session_drift_does_not_pollute_history(monkeypatch, _qt_app):
    """会话漂移中止：不写模型 history、不发 sig_answer_done（= 不存盘）。"""
    import gui.worker as wm
    from core import session_skills as ss

    monkeypatch.setattr(wm, "active_name", lambda: "fake")
    monkeypatch.setattr(wm, "get_provider", lambda _n: _FakeProvider())
    monkeypatch.setattr(ss, "current", lambda: "另一个会话", raising=False)

    async def _drift(self, *a, **k):
        raise wm.SessionDrifted("会话已被切走")

    monkeypatch.setattr("core.conversation_service.ConversationService.run", _drift)

    worker = wm.AgentWorker()
    busy: list[bool] = []
    done: list[dict] = []
    logs: list[str] = []
    worker.sig_busy.connect(lambda v: busy.append(v))
    worker.sig_answer_done.connect(lambda a, m: done.append(m))
    worker.sig_log.connect(lambda t: logs.append(t))

    await worker._ask({"text": "查版本", "sid": "旧会话", "provider": "fake"})

    assert done == [], "中止文本绝不能作为正常回答发出（会被存盘）"
    assert worker._history == [], "中止文本绝不能注入模型 history"
    assert busy == [True, False]
    assert any("会话" in t for t in logs)
