"""Phase 8 GUI：配置页签的采集入口、版本渲染与脱敏（offscreen）。

只测「界面有没有按结果动」：采集逻辑本身在 ``tests/test_config_repository.py``
离线覆盖，这里验证下拉/列表/事件/脱敏展示的接线。
"""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("PyQt6.QtWidgets")
pytestmark = pytest.mark.integration

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.event_identity import EventScope, EventType, GuiEvent
from core.workspace_store import DEFAULT_ID

DEV = {"key": f"{DEFAULT_ID}::10.0.0.1:2001", "name": "SW1",
       "vendor": "huawei", "model": "S5700", "transport": "telnet",
       "host": "10.0.0.1", "port": 2001, "workspace_id": DEFAULT_ID}


@pytest.fixture()
def window(tmp_path, monkeypatch):
    import core.device_registry as dr
    import core.workspace_store as ws_mod
    import gui.main_window as mw
    import gui.store as gs
    import gui.worker as gw

    monkeypatch.setattr(gs, "STORE_FILE", tmp_path / "sessions.json")
    gs.STORE_FILE.write_text(json.dumps(
        {"version": 1, "sessions": [
            {"sid": "A", "title": "配置SW1",
             "records": [{"question": "q1", "answer": "a1"}]}]},
        ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(mw, "WorkspaceStore",
                        lambda: ws_mod.WorkspaceStore(tmp_path / "workspaces.json"))
    # 设备清单只给一台，避免读到开发机真机清单导致断言随环境漂移
    monkeypatch.setattr(dr, "list_devices", lambda ws=None: [dict(DEV)])
    monkeypatch.setattr(dr, "session_devices", lambda sid: [dict(DEV)])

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


def test_config_tab_exists_and_lists_devices(window):
    titles = [window.tabs.tabText(i) for i in range(window.tabs.count())]
    assert "配置" in titles
    window._refresh_config_devices()
    assert window.cfg_device.count() == 1
    assert window.cfg_device.currentData() == DEV["key"]


def test_collect_submits_worker_job_with_session(window):
    window._switch_session("A")
    window._refresh_config_devices()
    window.worker.jobs.clear()      # 忽略切会话产生的 reset_history 等初始化任务
    window._collect_config("running")
    assert window.worker.jobs, "应把采集任务交给后台线程"
    kind, payload = window.worker.jobs[-1]
    assert kind == "config_collect"
    assert payload["device"] == DEV["key"]
    assert payload["config_kind"] == "running"
    assert payload["session"] == "A"
    assert window._config_busy is True
    assert window.cfg_run_btn.isEnabled() is False


def test_collect_requires_selected_device(window):
    window.worker.jobs.clear()
    window.cfg_device.clear()
    window._collect_config("running")
    assert window.worker.jobs == []
    assert "先选择" in window.cfg_status.text()


def test_versions_render_diff_and_mask_secrets(window):
    from core import config_snapshot

    repo = config_snapshot.ConfigRepository()
    repo.save(DEV, "sysname SW1\npassword simple AAAA1111\n",
              workspace_id=DEFAULT_ID, session_id="A")
    repo.save(DEV, "sysname SW1\npassword simple BBBB2222\nvlan 20\n",
              workspace_id=DEFAULT_ID, session_id="A")
    window._refresh_config_devices()
    assert window.cfg_versions_list.count() == 2

    window.cfg_versions_list.setCurrentRow(0)
    text = window.cfg_view.toPlainText()
    assert "配置差异" in text
    assert "vlan 20" in text
    assert "风险与变更分类" in text
    # 口令值必须被脱敏，命令结构保留
    assert "BBBB2222" not in text and "AAAA1111" not in text
    assert "******" in text


def test_first_version_shows_no_baseline_hint(window):
    from core import config_snapshot

    config_snapshot.ConfigRepository().save(
        DEV, "sysname SW1\nvlan 10\n", workspace_id=DEFAULT_ID, session_id="A")
    window._refresh_config_devices()
    window.cfg_versions_list.setCurrentRow(0)
    text = window.cfg_view.toPlainText()
    assert "第一个版本" in text
    assert "配置规模" in text


def test_snapshot_event_error_is_visible_and_reenables(window):
    window._switch_session("A")
    window._refresh_config_devices()
    window._config_busy = True
    window._set_config_buttons(False)
    window._on_config_snapshot(GuiEvent.make(
        EventType.CONFIG_SNAPSHOT,
        {"ok": False, "error": "连接失败（10.0.0.1）", "device_key": DEV["key"],
         "kind": "running", "snapshot": None},
        EventScope.for_session("A")))
    assert "采集失败" in window.cfg_status.text()
    assert window._config_busy is False
    assert window.cfg_run_btn.isEnabled() is True


def test_snapshot_event_from_other_session_is_ignored(window):
    window._switch_session("A")
    window.cfg_status.setText("原状态")
    window._on_config_snapshot(GuiEvent.make(
        EventType.CONFIG_SNAPSHOT,
        {"ok": True, "device_key": DEV["key"], "kind": "running", "error": "",
         "snapshot": {"collected_at": "2026-12-11 01:00:00", "line_count": 3}},
        EventScope.for_session("B")))
    assert window.cfg_status.text() == "原状态"


def test_snapshot_event_success_refreshes_versions(window):
    from core import config_snapshot

    record = {"collected_at": "2026-12-11 01:00:00", "line_count": 2, "kind": "running",
              "snapshot_id": "a" * 16, "config_hash": "b" * 64,
              "device_id": DEV["key"], "device_name": "SW1",
              "workspace_id": DEFAULT_ID, "session_id": "A", "source": "telnet",
              "trigger": "gui", "operator": "", "raw_bytes": 20, "vendor": "huawei",
              "platform": "S5700", "metadata": {}, "schema": 1}
    repo = config_snapshot.ConfigRepository()
    repo.save(DEV, "sysname SW1\n", workspace_id=DEFAULT_ID, session_id="A")
    window._switch_session("A")
    window._refresh_config_devices()
    window._on_config_snapshot(GuiEvent.make(
        EventType.CONFIG_SNAPSHOT,
        {"ok": True, "device_key": DEV["key"], "kind": "running", "error": "",
         "snapshot": record},
        EventScope.for_session("A")))
    assert window.cfg_versions_list.count() == 1
    assert "已保存" in window.cfg_status.text()


def test_corrupt_snapshot_is_reported_not_swallowed(window):
    from core import config_snapshot

    repo = config_snapshot.ConfigRepository()
    repo.save(DEV, "sysname SW1\n", workspace_id=DEFAULT_ID, session_id="A")
    path = next(repo.device_dir(DEFAULT_ID, DEV["key"]).glob("*.json"))
    path.write_text("{broken", encoding="utf-8")

    window._refresh_config_devices()
    assert window.cfg_versions_list.count() == 0
    assert "损坏" in window.cfg_status.text()
