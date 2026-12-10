"""Phase 8 配置快照仓库 + 采集的离线测试（不连真机）。

覆盖 fixplan2 §6.4 的第 1、4、5、7、8、9、10 项：
多次采集生成不同快照、跨工作区不可读、损坏安全失败、历史查询、
删设备不误删他人快照、采集失败不覆盖有效快照、原始配置保留。
"""
from __future__ import annotations

import json

import pytest

from core import config_collect, config_diff, config_snapshot
from core.config_snapshot import (ConfigAccessError, ConfigSnapshotCorrupt,
                                  ConfigRepository, ConfigStorageError)

DEV = {"key": "default::10.0.0.1:2001", "name": "SW1", "vendor": "huawei",
       "model": "S5700", "transport": "telnet", "host": "10.0.0.1", "port": 2001}
DEV2 = {"key": "default::10.0.0.2:2001", "name": "SW2", "vendor": "huawei",
        "model": "S5700", "transport": "telnet", "host": "10.0.0.2", "port": 2001}

RUNNING = "display current-configuration"
SAVED = "display saved-configuration"
VERSION = "display version"


@pytest.fixture()
def repo(tmp_path):
    return ConfigRepository(tmp_path / "config_snapshots")


class FakeSession:
    """按命令返回预设回显的假会话（记录下发过哪些命令）。"""

    def __init__(self, replies: dict):
        self.replies = replies
        self.sent: list[str] = []
        self.closed = False

    def exec_command(self, command: str, timeout=None):
        self.sent.append(command)
        value = self.replies[command]
        if isinstance(value, Exception):
            raise value
        return value

    def close(self):
        self.closed = True


def _patch_telnet(monkeypatch, replies: dict) -> FakeSession:
    from core import device_conn

    session = FakeSession(replies)

    def fake_open(*_a, **_k):
        return session

    monkeypatch.setattr(device_conn, "open_telnet", fake_open)
    return session


def _save(repo, content="sysname SW1\nvlan 10\n", **kw):
    params = {"workspace_id": "default", "session_id": "s1", "source": "telnet"}
    params.update(kw)
    return repo.save(DEV, content, **params)


# ---------------------------------------------------------------- 采集
def test_collect_and_save_records_full_attribution(repo, monkeypatch):
    _patch_telnet(monkeypatch, {RUNNING: "sysname SW1\nvlan 10\n",
                                VERSION: "VRP V200R019C10\nuptime 3 days\n"})
    record = config_collect.collect_and_save(
        repo, DEV, workspace_id="default", session_id="s1", trigger="gui")

    assert record["workspace_id"] == "default"
    assert record["session_id"] == "s1"
    assert record["device_id"] == DEV["key"]
    assert record["kind"] == "running"
    assert record["source"] == "telnet"
    assert record["trigger"] == "gui"
    assert record["collected_at"]
    assert record["config_hash"]
    assert record["metadata"]["command"] == RUNNING
    assert "V200R019C10" in record["metadata"]["version"]


def test_collect_startup_uses_saved_configuration(repo, monkeypatch):
    session = _patch_telnet(monkeypatch, {SAVED: "sysname SW1\n",
                                          VERSION: "VRP\n"})
    record = config_collect.collect_and_save(repo, DEV, workspace_id="default",
                                             kind="startup")
    assert record["kind"] == "startup"
    assert SAVED in session.sent
    assert RUNNING not in session.sent
    assert session.closed is True


def test_collect_empty_output_saves_nothing(repo, monkeypatch):
    _patch_telnet(monkeypatch, {RUNNING: "   \n\n", VERSION: "VRP\n"})
    with pytest.raises(config_collect.ConfigCollectError):
        config_collect.collect_and_save(repo, DEV, workspace_id="default")
    assert repo.list_versions(DEV["key"], workspace_id="default") == []


def test_collect_rejects_error_echo(repo, monkeypatch):
    _patch_telnet(monkeypatch, {RUNNING: "% Unrecognized command found\n",
                                VERSION: "VRP\n"})
    with pytest.raises(config_collect.ConfigCollectError):
        config_collect.collect_and_save(repo, DEV, workspace_id="default")
    assert repo.list_versions(DEV["key"], workspace_id="default") == []


def test_collect_connection_failure_saves_nothing(repo, monkeypatch):
    from core import device_conn

    def boom(*_a, **_k):
        raise OSError("connection refused")

    monkeypatch.setattr(device_conn, "open_telnet", boom)
    with pytest.raises(config_collect.ConfigCollectError):
        config_collect.collect_and_save(repo, DEV, workspace_id="default")


def test_collect_failure_does_not_overwrite_valid_snapshot(repo, monkeypatch):
    _patch_telnet(monkeypatch, {RUNNING: "sysname SW1\nvlan 10\n", VERSION: "VRP\n"})
    good = config_collect.collect_and_save(repo, DEV, workspace_id="default")

    _patch_telnet(monkeypatch, {RUNNING: "", VERSION: "VRP\n"})
    with pytest.raises(config_collect.ConfigCollectError):
        config_collect.collect_and_save(repo, DEV, workspace_id="default")

    versions = repo.list_versions(DEV["key"], workspace_id="default")
    assert len(versions) == 1
    latest = repo.latest(DEV["key"], workspace_id="default")
    assert latest["snapshot_id"] == good["snapshot_id"]
    assert "vlan 10" in latest["content"]


# ---------------------------------------------------------------- 保存 / 读取
def test_save_rejects_empty_content(repo):
    with pytest.raises(ConfigStorageError):
        repo.save(DEV, "  \n\t", workspace_id="default")


def test_multiple_collections_create_distinct_snapshots(repo):
    first = _save(repo, "sysname SW1\nvlan 10\n")
    second = _save(repo, "sysname SW1\nvlan 10 20\n")
    versions = repo.list_versions(DEV["key"], workspace_id="default")
    assert len(versions) == 2
    assert first["snapshot_id"] != second["snapshot_id"]
    assert versions[0]["snapshot_id"] == second["snapshot_id"]      # 新的在前
    assert repo.latest(DEV["key"], workspace_id="default")["content"] == second["content"]


def test_original_config_is_preserved_verbatim(repo):
    raw = "sysname SW1  \r\nvlan 10\t\r\n!Last configuration was updated at X\r\n"
    record = _save(repo, raw)
    stored = repo.get(record["snapshot_id"], workspace_id="default",
                      device_id=DEV["key"])
    assert stored["content"] == raw          # 行尾空白、CRLF、时间戳全部原样
    assert stored["raw_hash"] == record["raw_hash"]


def test_same_config_twice_has_no_false_change(repo):
    a = _save(repo, "sysname SW1\nvlan 10\n", collected_at="2026-12-11 01:00:00")
    b = _save(repo, "!Last configuration was updated at 2026-12-11 02:00:00\n"
                    "sysname SW1\nvlan 10\n", collected_at="2026-12-11 02:00:00")
    diff = config_diff.diff_snapshots(
        repo.get(a["snapshot_id"], workspace_id="default", device_id=DEV["key"]),
        repo.get(b["snapshot_id"], workspace_id="default", device_id=DEV["key"]))
    assert diff["identical"] is True


def test_history_versions_and_previous(repo):
    first = _save(repo, "sysname SW1\nvlan 10\n")
    second = _save(repo, "sysname SW1\nvlan 20\n")
    third = _save(repo, "sysname SW1\nvlan 30\n")
    versions = repo.list_versions(DEV["key"], workspace_id="default")
    assert [v["snapshot_id"] for v in versions] == [
        third["snapshot_id"], second["snapshot_id"], first["snapshot_id"]]
    prev = repo.previous(DEV["key"], workspace_id="default",
                         before=third["snapshot_id"])
    assert prev["snapshot_id"] == second["snapshot_id"]
    # 最早的一版没有更早的基线
    assert repo.previous(DEV["key"], workspace_id="default",
                         before=first["snapshot_id"]) is None


def test_kind_filter_keeps_running_and_startup_apart(repo):
    _save(repo, "sysname SW1\nvlan 10\n", kind="running")
    _save(repo, "sysname SW1\nvlan 99\n", kind="startup")
    running = repo.list_versions(DEV["key"], workspace_id="default", kind="running")
    startup = repo.list_versions(DEV["key"], workspace_id="default", kind="startup")
    assert len(running) == 1 and len(startup) == 1
    assert "vlan 99" in repo.latest(DEV["key"], workspace_id="default",
                                    kind="startup")["content"]


def test_query_by_session_and_device(repo):
    _save(repo, "sysname SW1\n", session_id="s1")
    _save(repo, "sysname SW1\nvlan 2\n", session_id="s2")
    repo.save(DEV2, "sysname SW2\n", workspace_id="default", session_id="s1")

    only_s1 = repo.query(workspace_id="default", session_id="s1")
    assert {r["device_id"] for r in only_s1} == {DEV["key"], DEV2["key"]}
    only_sw1 = repo.query(workspace_id="default", device_id=DEV["key"])
    assert all(r["device_id"] == DEV["key"] for r in only_sw1)
    assert len(only_sw1) == 2


# ---------------------------------------------------------------- 隔离 / 失败
def test_cross_workspace_is_not_readable(repo):
    record = repo.save(DEV, "sysname SW1\n", workspace_id="ws-a", session_id="s1")
    assert repo.list_versions(DEV["key"], workspace_id="ws-b") == []
    assert repo.latest(DEV["key"], workspace_id="ws-b") is None
    with pytest.raises(ConfigStorageError):
        repo.get(record["snapshot_id"], workspace_id="ws-b")


def test_tampered_workspace_field_is_rejected(repo, tmp_path):
    record = repo.save(DEV, "sysname SW1\n", workspace_id="ws-a")
    src = next(repo.device_dir("ws-a", DEV["key"]).glob("*.json"))
    dst_dir = repo.device_dir("ws-b", DEV["key"])
    dst_dir.mkdir(parents=True)
    data = json.loads(src.read_text(encoding="utf-8"))
    (dst_dir / src.name).write_text(json.dumps(data, ensure_ascii=False),
                                    encoding="utf-8")
    with pytest.raises(ConfigAccessError):
        repo.get(record["snapshot_id"], workspace_id="ws-b")


def test_corrupt_snapshot_fails_safely(repo):
    record = _save(repo, "sysname SW1\n")
    path = next(repo.device_dir("default", DEV["key"]).glob("*.json"))
    path.write_text("{not json", encoding="utf-8")

    with pytest.raises(ConfigSnapshotCorrupt):
        repo.latest(DEV["key"], workspace_id="default")
    with pytest.raises(ConfigSnapshotCorrupt):
        repo.get(record["snapshot_id"], workspace_id="default", device_id=DEV["key"])
    issues: list[str] = []
    assert repo.list_versions(DEV["key"], workspace_id="default",
                              issues=issues) == []
    assert issues and "损坏" in issues[0]
    assert path.exists(), "损坏文件不能被自动删除（审计证据）"


def test_purge_device_keeps_other_devices(repo):
    _save(repo, "sysname SW1\n")
    repo.save(DEV2, "sysname SW2\n", workspace_id="default")
    removed = repo.purge_device(DEV["key"], workspace_id="default")
    assert removed == 1
    assert repo.list_versions(DEV["key"], workspace_id="default") == []
    left = repo.list_versions(DEV2["key"], workspace_id="default")
    assert len(left) == 1 and left[0]["device_name"] == "SW2"


def test_retention_keeps_newest_and_respects_keep(repo):
    latest = None
    for i in range(5):
        latest = _save(repo, f"sysname SW1\nvlan {i}\n", retention=2)
    versions = repo.list_versions(DEV["key"], workspace_id="default")
    assert len(versions) == 2
    assert versions[0]["snapshot_id"] == latest["snapshot_id"]
    assert "vlan 4" in repo.latest(DEV["key"], workspace_id="default")["content"]


def test_delete_expired_never_removes_only_snapshot(repo):
    _save(repo, "sysname SW1\n")
    removed = repo.delete_expired(workspace_id="default",
                                  device_id=DEV["key"], keep=0)
    assert removed == 0
    assert len(repo.list_versions(DEV["key"], workspace_id="default")) == 1


def test_workspace_inferred_from_session(repo):
    from core.workspace_store import WorkspaceStore

    ws = WorkspaceStore().create("实验网", ["s9"])
    saved = repo.save(DEV, "sysname SW1\n", session_id="s9")
    assert saved["workspace_id"] == ws.id
    assert repo.list_versions(DEV["key"], workspace_id=ws.id)
