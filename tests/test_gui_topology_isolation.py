"""全局隔离 Phase 1：GUI / worker 手动巡检冻结会话，切会话仍写原会话。

- MainWindow `/topology` 无当前会话时不投递任务（不截图/不写全局）；
- 有会话 A 时投递的 sid 在 submit 时冻结，随后切到 B 不改载荷；
- Worker `_auto_vision` 使用载荷里的冻结 sid 写 A，即使展示指针已切 B；
- Worker 空 session 直接跳过，不截图/模型/写盘。
"""
from __future__ import annotations

import json
import os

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


@pytest.fixture()
def window(_qt_app, tmp_path, monkeypatch):
    import gui.main_window as mw
    import gui.store as gs
    import gui.worker as gw
    from core import workspace_store as ws_mod

    monkeypatch.setattr(gs, "STORE_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(mw, "WorkspaceStore",
                        lambda: ws_mod.WorkspaceStore(tmp_path / "workspaces.json"))
    gs.STORE_FILE.write_text(json.dumps({
        "version": 1,
        "sessions": [
            {"sid": "A", "title": "会话A",
             "records": [{"question": "q0", "answer": "a0"}]},
            {"sid": "B", "title": "会话B",
             "records": [{"question": "q1", "answer": "a1"}]},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    class _FakeWorker(gw.AgentWorker):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.jobs = []

        def submit(self, kind, **payload):
            self.jobs.append((kind, payload))

        def start(self):
            pass

    monkeypatch.setattr(mw, "AgentWorker", _FakeWorker)
    w = mw.MainWindow({})
    yield w
    w.close()


def _auto_vision_jobs(window):
    return [(kind, payload) for kind, payload in window.worker.jobs
            if kind == "auto_vision"]


def test_topology_command_without_session_does_not_submit(window):
    assert window.current_session is None
    window._run_command("/topology")
    assert _auto_vision_jobs(window) == []
    assert "未执行" in window.cmd_out.toPlainText()


def test_topology_command_freezes_session_at_submit(window):
    window._switch_session("A")
    window._run_command("/topology vmware")
    jobs = _auto_vision_jobs(window)
    assert len(jobs) == 1
    assert jobs[0][1] == {"force": True, "keyword": "vmware", "sid": "A"}

    # 提交后立即切到 B：已投递的 payload 仍是 A
    window._switch_session("B")
    window._run_command("/topology")
    jobs = _auto_vision_jobs(window)
    assert jobs[0][1]["sid"] == "A"
    assert jobs[1][1]["sid"] == "B"


@pytest.mark.anyio
async def test_worker_auto_vision_writes_frozen_session_even_after_pointer_switch(
        _qt_app, tmp_path, monkeypatch):
    import gui.worker as wm
    from core import auto_topology, providers, session_skills as ss, vision

    gjson = tmp_path / "global.json"
    gmd = tmp_path / "global.md"
    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", gjson)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", gmd)
    monkeypatch.setattr(wm, "find_mmproj", lambda *a, **k: "fake-mmproj")
    monkeypatch.setattr(auto_topology.screen_capture, "capture", lambda keyword: {
        "ok": True, "image": tmp_path / "shot.png",
        "window": {"title": "eNSP"}, "changed": 1.0,
    })

    class _FakeProvider:
        name = "fake-vision"

    monkeypatch.setattr(providers, "vision_capable", lambda: _FakeProvider())
    monkeypatch.setattr(vision, "describe_image", lambda image, **kw: "A 会话结论")

    worker = wm.AgentWorker()
    async def _no_vision():
        return None
    worker._ensure_vision = _no_vision

    # 展示层指针已经切到 B，但本任务冻结的 session 是 A
    ss.use_session("B")
    await worker._auto_vision(force=True, keyword=None, session="A")

    a_json, _ = auto_topology.session_snapshot_paths("A")
    b_json, _ = auto_topology.session_snapshot_paths("B")
    assert a_json.exists()
    assert "A 会话结论" in auto_topology.load_snapshot(session="A")["description"]
    assert not b_json.exists()
    assert not gjson.exists() and not gmd.exists()


@pytest.mark.anyio
async def test_worker_auto_vision_empty_session_skips_before_capture(
        _qt_app, tmp_path, monkeypatch):
    import gui.worker as wm
    from core import auto_topology

    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", tmp_path / "global.json")
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", tmp_path / "global.md")
    monkeypatch.setattr(wm, "find_mmproj", lambda *a, **k: "fake-mmproj")
    calls: list[str] = []

    def boom(*args, **kwargs):
        calls.append("side-effect")
        raise AssertionError("空 session 不应截图/模型/写盘")

    monkeypatch.setattr(auto_topology.screen_capture, "capture", boom)

    worker = wm.AgentWorker()
    logs: list[str] = []
    worker.sig_log.connect(logs.append)
    await worker._auto_vision(force=True, keyword=None, session="")

    assert calls == []
    assert not (tmp_path / "global.json").exists()
    assert not (tmp_path / "global.md").exists()
    assert any("当前没有打开的会话" in line for line in logs)
