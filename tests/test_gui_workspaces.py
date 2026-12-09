"""工作区分组 GUI 行为：侧边栏渲染、工作区增删改、会话移动。

需要 PyQt6 + offscreen，CI 不跑（integration 标记）。
"""
from __future__ import annotations

import json

import pytest

pytest.importorskip("PyQt6.QtWidgets")
pytestmark = pytest.mark.integration

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt

from core.workspace_store import DEFAULT_ID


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


def _rows(w):
    """(sid, 工作区 id)；分组头的 sid 为空字符串。"""
    return [(w.session_list.item(i).data(Qt.ItemDataRole.UserRole),
             w.session_list.item(i).data(w.session_list.WORKSPACE_ROLE))
            for i in range(w.session_list.count())]


def test_all_sessions_start_in_default_workspace(window):
    rows = _rows(window)
    assert rows[0] == ("", DEFAULT_ID)                     # 分组头在最前
    assert [sid for sid, _ in rows[1:]] == ["A", "B", "C"]


def test_grouping_after_creating_workspace(window):
    ws = window.workspaces.create("企业网络 A", ["A", "B"])
    window._refresh_session_list()
    rows = _rows(window)
    assert rows[0] == ("", DEFAULT_ID)
    assert ("C", DEFAULT_ID) in rows
    assert rows.count(("", ws.id)) == 1                    # 一个分组头
    assert [sid for sid, wid in rows if wid == ws.id and sid] == ["A", "B"]


def test_clicking_group_header_does_not_switch_session(window):
    header = window.session_list.item(0)
    window._on_session_clicked(header)
    assert window.current_session is None                  # 仍停留欢迎页


def test_new_workspace_dialog_creates_group(window, monkeypatch):
    import gui.main_window as mw

    monkeypatch.setattr(mw.QInputDialog, "getText",
                        lambda *a, **k: ("实验环境 B", True))
    window._new_workspace()
    assert any(w.name == "实验环境 B" for w in window.workspaces.all())
    assert ("", window._active_workspace) in _rows(window)   # 新分组头已出现在侧边栏


def test_delete_workspace_keeps_sessions(window, monkeypatch):
    import gui.main_window as mw

    ws = window.workspaces.create("企业网络 A", ["A", "B"])
    monkeypatch.setattr(mw.QMessageBox, "question",
                        lambda *a, **k: mw.QMessageBox.StandardButton.Yes)
    window._delete_workspace(ws.id)
    assert window.workspaces.get(ws.id) is None
    assert [s.sid for s in window.store.sessions] == ["A", "B", "C"]
    assert window.workspaces.workspace_of("A") == DEFAULT_ID


def test_move_session_updates_sidebar(window):
    ws = window.workspaces.create("实验环境 B")
    window._move_session_to_workspace("C", ws.id)
    assert window.workspaces.workspace_of("C") == ws.id
    assert ("C", ws.id) in _rows(window)


def test_new_session_joins_active_workspace(window):
    ws = window.workspaces.create("家庭网络 C")
    window._active_workspace = ws.id
    window.input.setPlainText("新会话首句")
    window._send()
    assert window.current_session is not None
    assert window.workspaces.workspace_of(window.current_session.sid) == ws.id


def test_delete_session_removes_workspace_reference(window):
    ws = window.workspaces.create("企业网络 A", ["A"])
    window.store.delete("A")
    window.workspaces.remove_session("A")
    window._refresh_session_list()
    assert ("A", ws.id) not in _rows(window)
