"""Phase 7 GUI 行为：工作区管理入口、切换隔离、删除迁移、失败可见。

需要 PyQt6 + offscreen，CI 不跑（integration 标记）。真正的顺序与回滚逻辑在
``tests/test_workspace_admin.py`` 里离线覆盖，这里只测「界面有没有按结果动」。
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("PyQt6.QtWidgets")
pytestmark = pytest.mark.integration

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import workspace_admin as wa
from core.workspace_store import DEFAULT_ID, WorkspaceStorageError


@pytest.fixture()
def window(tmp_path, monkeypatch):
    import core.workspace_store as ws_mod
    import gui.main_window as mw
    import gui.store as gs
    import gui.worker as gw

    monkeypatch.setattr(gs, "STORE_FILE", tmp_path / "sessions.json")
    monkeypatch.setattr(mw, "WorkspaceStore",
                        lambda: ws_mod.WorkspaceStore(tmp_path / "workspaces.json"))
    gs.STORE_FILE.write_text(json.dumps(
        {"version": 1, "sessions": [
            {"sid": "A", "title": "配置SW1",
             "records": [{"question": "q1", "answer": "a1"}]},
            {"sid": "B", "title": "排查VLAN",
             "records": [{"question": "q2", "answer": "a2"}]},
            {"sid": "C", "title": "家庭网络",
             "records": [{"question": "q3", "answer": "a3"}]}]},
        ensure_ascii=False), encoding="utf-8")

    class _FakeWorker(gw.AgentWorker):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.jobs = []

        def submit(self, kind, **p):
            self.jobs.append((kind, p))

        def start(self):
            pass

    monkeypatch.setattr(mw, "AgentWorker", _FakeWorker)
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    w = mw.MainWindow({})
    yield w
    w.close()


def _seed_views(window):
    """让设备表/拓扑画布看起来「还停在上一个环境」。"""
    window.device_table.setRowCount(2)
    window.topo_canvas.set_model({"nodes": [{"key": "k1", "name": "SW1"}],
                                  "edges": []})
    window._last_probe_devices = [{"key": "k1", "name": "SW1"}]
    window._topo_model = {"nodes": [{"key": "k1"}]}


# ---------------------------------------------------------------- P7-01 管理界面
def test_workspace_dialog_shows_counts_and_detail(window, monkeypatch):
    monkeypatch.setattr(wa, "_default_device_lister",
                        lambda ws: [{"key": "k1", "name": "SW1"}]
                        if ws == DEFAULT_ID else [])
    ws = window.workspaces.create("企业网", ["A"])
    window._switch_workspace(ws.id)

    dlg = window._build_workspace_dialog()
    try:
        assert dlg.table.rowCount() == 2
        names = [dlg.table.item(i, 0).text() for i in range(2)]
        assert "企业网" in names and "默认" in "".join(names)
        active_row = next(i for i in range(2)
                          if dlg.table.item(i, 1).text() == ws.id)
        assert dlg.table.item(active_row, 6).text() == "●"
        assert dlg.table.item(active_row, 2).text() == "1"      # 会话数

        dlg._select_workspace(ws.id)
        assert ws.id in dlg.detail_label.text()
        assert dlg.session_view.count() == 1
        assert dlg.btn_switch.isEnabled() is False              # 已经是当前工作区
        assert dlg.btn_delete.isEnabled() is True

        default_row = next(i for i in range(2)
                           if dlg.table.item(i, 1).text() == DEFAULT_ID)
        dlg._select_workspace(DEFAULT_ID)
        assert dlg.btn_delete.isEnabled() is False, "默认工作区不可删"
    finally:
        dlg.close()


def test_sidebar_marks_active_workspace(window):
    import gui.main_window as mw

    ws = window.workspaces.create("实验网")
    window._switch_workspace(ws.id)
    headers = []
    for i in range(window.session_list.count()):
        item = window.session_list.item(i)
        if item.data(mw.Qt.ItemDataRole.UserRole):     # 会话行有 sid
            continue
        if item.data(window.session_list.WORKSPACE_ROLE) is None:
            continue
        headers.append(item.text())
    marks = [h for h in headers if h.startswith("▶ ")]
    assert len(marks) == 1 and "实验网" in marks[0]


# ---------------------------------------------------------------- P7-02 切换
def test_switch_workspace_brings_its_session_and_clears_old_views(window):
    ws = window.workspaces.create("企业网", ["A"])
    window._switch_session("C")
    _seed_views(window)

    assert window._switch_workspace(ws.id) is True
    assert window.current_session is not None
    assert window.current_session.sid == "A"
    assert window._active_workspace == ws.id
    assert window.device_table.rowCount() == 0, "不能短暂显示旧工作区的设备"
    assert window.topo_canvas._nodes == [], "不能短暂显示旧工作区的拓扑"
    assert window._last_probe_devices == []


def test_switch_to_empty_workspace_goes_welcome(window):
    ws = window.workspaces.create("空环境")
    window._switch_session("A")
    _seed_views(window)

    assert window._switch_workspace(ws.id) is True
    assert window.current_session is None
    assert window.chat_stack.currentIndex() == 0
    assert window.device_table.rowCount() == 0
    assert window.topo_canvas._nodes == []


def test_switch_workspace_failure_keeps_old_view(window, monkeypatch):
    ws = window.workspaces.create("企业网", ["A"])
    window._switch_session("C")
    failures = []
    monkeypatch.setattr(window, "_report_ws_failure",
                        lambda exc, *a, **k: failures.append(str(exc)))

    def boom(_wid):
        raise WorkspaceStorageError("磁盘只读")

    monkeypatch.setattr(window.workspaces, "set_active", boom)
    assert window._switch_workspace(ws.id) is False
    assert window.current_session.sid == "C", "写入失败不能假装切换成功"
    assert window._active_workspace == DEFAULT_ID
    assert failures and "磁盘只读" in failures[0]


def test_switch_workspace_asks_when_request_running(window, monkeypatch):
    import gui.main_window as mw

    ws = window.workspaces.create("企业网", ["A"])
    window._busy = True
    window._busy_request_id = "rid-1"
    cancelled = []
    monkeypatch.setattr(window, "_cancel_current_request",
                        lambda: cancelled.append(True))

    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: mw.QMessageBox.StandardButton.No)
    assert window._switch_workspace(ws.id) is False
    assert cancelled == [] and window._active_workspace == DEFAULT_ID

    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: mw.QMessageBox.StandardButton.Yes)
    assert window._switch_workspace(ws.id) is True
    assert cancelled == [True], "用户选择继续时应先中止本轮请求"
    assert window._active_workspace == ws.id


# ---------------------------------------------------------------- P7-03 删除
def test_delete_workspace_migrates_devices_and_updates_views(window, monkeypatch):
    import gui.main_window as mw

    ws = window.workspaces.create("临时环境", ["A", "B"])
    window._switch_workspace(ws.id)
    window.workspaces.set_active(ws.id)

    calls = []
    monkeypatch.setattr(wa, "_default_device_lister",
                        lambda wid: [{"key": "k1", "name": "SW1", "source": "access"}]
                        if wid == ws.id else [])
    monkeypatch.setattr(wa, "_default_snapshot_counter", lambda sids: len(sids))
    monkeypatch.setattr(wa, "_default_device_mover",
                        lambda s, t, k: calls.append((s, t, k)) or True)
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: mw.QMessageBox.StandardButton.Yes)

    window._delete_workspace(ws.id)

    assert window.workspaces.get(ws.id) is None
    assert calls == [(ws.id, DEFAULT_ID, "k1")], "设备必须迁入默认工作区"
    assert window.workspaces.workspace_of("A") == DEFAULT_ID
    assert window._active_workspace == DEFAULT_ID


def test_delete_workspace_failure_is_reported_not_swallowed(window, monkeypatch):
    import gui.main_window as mw

    ws = window.workspaces.create("临时环境", ["A"])
    notes = []
    monkeypatch.setattr(window, "_ws_notify",
                        lambda title, text: notes.append((title, text)))
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: mw.QMessageBox.StandardButton.Yes)
    window.workspaces.delete = lambda wid: False        # 台账写入失败

    window._delete_workspace(ws.id)
    assert window.workspaces.get(ws.id) is not None, "删除失败时工作区必须还在"
    assert notes and "未删除" in notes[0][1]


# ---------------------------------------------------------------- P7-04 / P7-05 迁移
def test_move_session_with_devices(window, monkeypatch):
    ws = window.workspaces.create("企业网")
    moved = []
    monkeypatch.setattr(wa, "_default_session_device_lister",
                        lambda sid: [{"key": "k1", "name": "SW1"}])
    monkeypatch.setattr(wa, "_default_device_mover",
                        lambda s, t, k: moved.append((s, t, k)) or True)

    assert window._move_session_to_workspace("A", ws.id, True) is True
    assert window.workspaces.workspace_of("A") == ws.id
    assert moved == [(DEFAULT_ID, ws.id, "k1")]


def test_move_session_to_missing_workspace_is_reported(window, monkeypatch):
    notes = []
    monkeypatch.setattr(window, "_ws_notify",
                        lambda title, text: notes.append((title, text)))
    assert window._move_session_to_workspace("A", "ws_gone") is False
    assert window.workspaces.workspace_of("A") == DEFAULT_ID
    assert notes and "目标工作区不存在" in notes[0][1]


def test_move_device_uses_workspace_admin(window, monkeypatch):
    src = window.workspaces.create("源")
    dst = window.workspaces.create("目标")
    moved = []
    monkeypatch.setattr(wa, "_default_device_mover",
                        lambda s, t, k: moved.append((s, t, k)) or True)
    assert window._move_device_to_workspace("k1", src.id, dst.id) is True
    assert moved == [(src.id, dst.id, "k1")]

    notes = []
    monkeypatch.setattr(window, "_ws_notify",
                        lambda title, text: notes.append((title, text)))
    monkeypatch.setattr(wa, "_default_device_mover", lambda s, t, k: False)
    assert window._move_device_to_workspace("k1", src.id, dst.id) is False
    assert notes and "迁移被拒绝" in notes[0][1]


# ---------------------------------------------------------------- P7-06 失败体验
def test_ws_failure_dedupe_skips_dialog_for_same_error(window):
    import time as _time

    window._ws_failure = ("磁盘只读", _time.monotonic())
    before = len(window.log_view.toPlainText())
    # 同一条错误在窗口期内：只追加日志，不再弹窗（弹窗路径会阻塞测试）
    window._report_ws_failure(WorkspaceStorageError("磁盘只读"))
    assert window._ws_failure[0] == "磁盘只读"
    assert len(window.log_view.toPlainText()) > before
