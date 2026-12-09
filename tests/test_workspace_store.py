"""工作区存储层离线测试：只读写临时 JSON，不碰真实 data/。"""
import json

import pytest

from core.workspace_store import (
    DEFAULT_ID,
    DEFAULT_NAME,
    WorkspaceStore,
)


@pytest.fixture()
def store(tmp_path):
    return WorkspaceStore(tmp_path / "workspaces.json")


def test_fresh_store_has_default_workspace(store):
    assert [w.id for w in store.all()] == [DEFAULT_ID]
    assert store.all()[0].name == DEFAULT_NAME


def test_create_and_list(store):
    ws = store.create("企业网络 A", ["s1", "s2"])
    assert ws is not None and ws.name == "企业网络 A"
    assert [w.id for w in store.all()] == [DEFAULT_ID, ws.id]
    assert store.workspace_of("s1") == ws.id
    assert store.workspace_of("unknown") == DEFAULT_ID


def test_create_rejects_duplicate_and_blank_names(store):
    store.create("实验环境 B")
    assert store.create("实验环境 B") is None
    assert store.create("   ") is None
    assert store.create("实验环境  B") is None      # 空白折叠后同名
    assert len(store.all()) == 2


def test_move_session_detaches_from_previous(store):
    a = store.create("A", ["s1"])
    b = store.create("B")
    assert store.move_session("s1", b.id) is True
    assert store.workspace_of("s1") == b.id
    assert a.sessions == [] and b.sessions == ["s1"]
    # 重复移动不产生重复项
    store.move_session("s1", b.id)
    assert b.sessions == ["s1"]


def test_delete_workspace_returns_sessions_to_default(store):
    a = store.create("A", ["s1", "s2"])
    assert store.delete(a.id) is True
    assert store.workspace_of("s1") == DEFAULT_ID
    assert store.workspace_of("s2") == DEFAULT_ID
    assert store.get(a.id) is None
    # 会话本体仍在（工作区删除不删会话）
    assert store.sessions_of(DEFAULT_ID) == ["s1", "s2"]


def test_default_workspace_cannot_be_renamed_or_deleted(store):
    assert store.rename(DEFAULT_ID, "改名") is False
    assert store.delete(DEFAULT_ID) is False
    assert store.all()[0].name == DEFAULT_NAME


def test_remove_session_clears_all_references(store):
    a = store.create("A", ["s1"])
    b = store.create("B", ["s1", "s2"])      # create 会从 A 摘掉重复的 s1
    store.remove_session("s1")
    assert a.sessions == []
    assert b.sessions == ["s2"]


def test_prune_removes_dangling_sids(store):
    store.create("A", ["s1", "gone", "s2"])
    assert store.prune(["s1", "s2"]) == 1
    a = next(w for w in store.all() if w.name == "A")
    assert a.sessions == ["s1", "s2"]


def test_persists_across_instances(tmp_path):
    path = tmp_path / "workspaces.json"
    s1 = WorkspaceStore(path)
    a = s1.create("企业网络 A", ["s1"])
    s1.move_session("s1", a.id)
    s2 = WorkspaceStore(path)
    assert s2.workspace_of("s1") == a.id
    assert next(w for w in s2.all() if w.id == a.id).name == "企业网络 A"


def test_corrupted_file_is_backed_up_and_defaults(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text("{not json", encoding="utf-8")
    s = WorkspaceStore(path)
    assert [w.id for w in s.all()] == [DEFAULT_ID]
    assert list(tmp_path.glob("workspaces.bad-*.json")), "坏文件必须留档"


def test_adopt_legacy_sessions_into_default(store):
    """旧会话没有工作区归属时，自动落入默认组（零迁移）。"""
    assert store.adopt(["old1", "old2"]) == 2
    assert store.sessions_of(DEFAULT_ID) == ["old1", "old2"]
    assert store.adopt(["old1"]) == 0              # 不重复认领


def test_session_can_only_belong_to_one_workspace(store):
    a = store.create("A", ["s1", "s2"])
    b = store.create("B", ["s2"])
    assert store.workspace_of("s2") == b.id
    assert a.sessions == ["s1"]
