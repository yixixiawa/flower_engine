"""工作区管理编排层（core/workspace_admin）单元测试。

覆盖 fixplan2 §5.4 的核心分支：创建/改名由 WorkspaceStore 负责，这里测
「摘要、切换、删除回滚、会话迁移、设备迁移」这些跨模块顺序问题。
全部离线：设备清单、拓扑仓库、设备迁移都用假实现注入。
"""
from __future__ import annotations

import pytest

from core import workspace_admin as wa
from core.workspace_store import DEFAULT_ID, WorkspaceStore


class FakeRepo:
    """记录 reassign_workspace 调用（含 sids 范围）。"""

    def __init__(self, updates: int = 1):
        self.calls: list[tuple[str, str, list[str] | None]] = []
        self.updates = updates
        self.fail = False

    def reassign_workspace(self, old_ws, new_ws="default", sids=None):
        self.calls.append((old_ws, new_ws, list(sids) if sids is not None else None))
        if self.fail:
            raise OSError("快照只读")
        return self.updates


@pytest.fixture()
def store(tmp_path) -> WorkspaceStore:
    return WorkspaceStore(tmp_path / "workspaces.json")


def _dev(key: str, name: str, source: str = "access") -> dict:
    return {"key": key, "name": name, "source": source,
            "transport": "telnet", "host": "10.0.0.1", "port": 2001}


# ---------------------------------------------------------------- 摘要
def test_summarize_counts_and_active_flag(store):
    store.create("企业网", ["s1", "s2"])
    store.set_active(DEFAULT_ID)
    summaries = wa.summarize(
        store,
        devices=lambda ws: [_dev("k1", "SW1"), _dev("k2", "SW2")] if ws == DEFAULT_ID else [],
        snapshots=lambda sids: len(sids),
    )
    default = next(s for s in summaries if s.id == DEFAULT_ID)
    other = next(s for s in summaries if s.id != DEFAULT_ID)
    assert default.session_count == 0 and default.active and default.is_default
    assert default.device_count == 2 and default.snapshot_count == 0
    assert other.session_count == 2 and other.device_count == 0
    assert other.snapshot_count == 2 and not other.active


def test_summarize_survives_broken_device_reader(store):
    def boom(_ws):
        raise OSError("台账损坏")

    summaries = wa.summarize(store, devices=boom, snapshots=lambda sids: 0)
    assert all(s.device_count == 0 for s in summaries)
    assert "台账损坏" in summaries[0].device_error
    assert "设备清单读取失败" in summaries[0].describe()


# ---------------------------------------------------------------- 切换
def test_switch_rejects_missing_workspace(store):
    assert wa.switch(store, "ws_not_exist") is False
    assert store.active_workspace_id == DEFAULT_ID


def test_switch_updates_active(store):
    ws = store.create("实验网")
    assert wa.switch(store, ws.id) is True
    assert store.active_workspace_id == ws.id


# ---------------------------------------------------------------- 会话迁移
def test_move_session_same_workspace_is_noop(store):
    ws = store.create("实验网", ["s1"])
    report = wa.move_session(store, "s1", ws.id, repo=FakeRepo())
    assert report.ok and "已在目标工作区" in report.reason


def test_move_session_rejects_missing_target(store):
    ws = store.create("实验网", ["s1"])
    report = wa.move_session(store, "s1", "ws_gone")
    assert not report.ok and "目标工作区不存在" in report.reason
    assert store.workspace_of("s1") == ws.id, "被拒绝的移动不能改动归属"


def test_move_session_reassigns_topology_for_that_session(store):
    ws = store.create("实验网")
    repo = FakeRepo(updates=2)
    report = wa.move_session(store, "s1", ws.id, repo=repo)
    assert report.ok
    assert store.workspace_of("s1") == ws.id
    assert repo.calls == [(DEFAULT_ID, ws.id, ["s1"])], "拓扑回写范围必须只有该会话"
    assert report.snapshots_updated == 2


def test_move_session_reads_devices_before_ownership_change(store):
    """设备清单必须在会话归属变更前读，否则按新工作区反查会读空。"""
    ws = store.create("实验网")
    seen: list[str] = []

    def lister(sid):
        seen.append(store.workspace_of(sid))
        return [_dev(f"{DEFAULT_ID}::telnet:10.0.0.1:2001", "SW1")]

    moved: list[tuple[str, str, str]] = []
    report = wa.move_session(store, "s1", ws.id, move_devices=True,
                             devices=lister, mover=lambda s, t, k: moved.append((s, t, k)) or True,
                             repo=FakeRepo())
    assert seen == [DEFAULT_ID]
    assert report.ok and report.devices_moved
    assert moved[0][0] == DEFAULT_ID and moved[0][1] == ws.id


def test_move_session_records_device_failures_without_rolling_back(store):
    ws = store.create("实验网")
    report = wa.move_session(
        store, "s1", ws.id, move_devices=True,
        devices=lambda sid: [_dev("inventory:1", "R1", source="inventory"),
                             _dev("k2", "SW2")],
        mover=lambda s, t, k: False, repo=FakeRepo())
    assert report.ok, "设备迁不动不能推翻已经完成的会话移动"
    assert report.devices_failed == ["k2"], "种子清单设备不应进入待迁移清单"
    assert store.workspace_of("s1") == ws.id


def test_move_session_tolerates_topology_failure(store):
    ws = store.create("实验网")
    repo = FakeRepo()
    repo.fail = True
    report = wa.move_session(store, "s1", ws.id, repo=repo)
    assert report.ok
    assert any("拓扑元数据更新失败" in w for w in report.warnings)


# ---------------------------------------------------------------- 设备迁移
def test_move_device_validates_both_workspaces(store):
    src = store.create("源")
    assert not wa.move_device(store, "ws_missing", src.id, "k1").ok
    assert not wa.move_device(store, src.id, "ws_missing", "k1").ok
    assert not wa.move_device(store, src.id, src.id, "").ok


def test_move_device_uses_registry_result(store):
    src = store.create("源")
    dst = store.create("目标")
    ok = wa.move_device(store, src.id, dst.id, "k1",
                        mover=lambda s, t, k: s == src.id and t == dst.id)
    assert ok.ok
    bad = wa.move_device(store, src.id, dst.id, "inventory:1", mover=lambda s, t, k: False)
    assert not bad.ok and "迁移被拒绝" in bad.describe()


# ---------------------------------------------------------------- 删除
def test_delete_default_workspace_refused(store):
    report = wa.delete_workspace(store, DEFAULT_ID)
    assert not report.ok and "默认工作区不可删除" in report.reason
    assert store.get(DEFAULT_ID) is not None


def test_delete_migrates_devices_and_topology(store):
    ws = store.create("临时环境", ["s1", "s2"])
    moved: list[str] = []
    repo = FakeRepo(updates=2)
    report = wa.delete_workspace(
        store, ws.id,
        devices=lambda wid: [_dev("k1", "SW1"), _dev("inv", "R1", "inventory")],
        mover=lambda s, t, k: moved.append(k) or True,
        repo=repo)

    assert report.ok and store.get(ws.id) is None
    assert report.sessions_moved == 2 and report.devices_moved == ["k1"]
    assert moved == ["k1"], "种子清单设备不该被迁移"
    assert store.workspace_of("s1") == DEFAULT_ID
    assert repo.calls == [(ws.id, DEFAULT_ID, ["s1", "s2"])]


def test_delete_rollback_when_ledger_delete_fails(store):
    ws = store.create("临时环境", ["s1"])
    moved: list[tuple[str, str, str]] = []
    repo = FakeRepo(updates=1)
    store.delete = lambda wid: False        # 模拟台账写入失败

    report = wa.delete_workspace(
        store, ws.id,
        devices=lambda wid: [_dev("k1", "SW1")],
        mover=lambda s, t, k: moved.append((s, t, k)) or True,
        repo=repo)

    assert not report.ok and report.rollback
    assert report.devices_moved == [], "设备必须被回迁"
    assert moved == [(ws.id, DEFAULT_ID, "k1"), (DEFAULT_ID, ws.id, "k1")]
    assert repo.calls[-1] == (DEFAULT_ID, ws.id, ["s1"]), "拓扑只回滚本次会话"


def test_delete_rollback_when_ledger_raises(store):
    ws = store.create("临时环境", ["s1"])

    def boom(wid):
        raise OSError("磁盘满")

    store.delete = boom
    report = wa.delete_workspace(store, ws.id, devices=lambda wid: [],
                                 mover=lambda s, t, k: True, repo=FakeRepo())
    assert not report.ok and report.rollback
    assert any("磁盘满" in w for w in report.warnings)


def test_delete_reports_device_migration_failure(store):
    ws = store.create("临时环境", ["s1"])
    report = wa.delete_workspace(
        store, ws.id,
        devices=lambda wid: [_dev("k1", "SW1")],
        mover=lambda s, t, k: False, repo=FakeRepo())
    assert report.ok, "设备迁不动不影响工作区删除"
    assert report.devices_failed == ["k1"]


# ---------------------------------------------------------------- 去重规则
def test_duplicate_failure_window():
    assert wa.is_duplicate_failure("磁盘满", 100.0, "磁盘满", 103.0) is True
    assert wa.is_duplicate_failure("磁盘满", 100.0, "磁盘满", 106.0) is False
    assert wa.is_duplicate_failure("磁盘满", 100.0, "权限拒绝", 101.0) is False
    assert wa.is_duplicate_failure("", 0.0, "磁盘满", 1.0) is False
