"""工作区存储层离线测试：只读写临时 JSON，不碰真实 data/。"""
import json
import threading

import pytest

import core.workspace_store as ws_mod
from core.workspace_store import (
    DEFAULT_ID,
    DEFAULT_NAME,
    FORMAT_VERSION,
    WorkspaceStorageError,
    WorkspaceStore,
    is_valid_sid,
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


# ---------------------------------------------------------------- Phase 1

def test_sid_whitelist_rejects_paths_and_reserved_names(tmp_path):
    assert is_valid_sid("s1") and is_valid_sid("会话-1")
    assert not is_valid_sid("../etc") and not is_valid_sid(".hidden")
    assert not is_valid_sid("CON") and not is_valid_sid(123)

    store = WorkspaceStore(tmp_path / "workspaces.json")
    ws = store.create("A", ["ok", "../bad", "CON", "  spaced  "])
    assert ws is not None and ws.sessions == ["ok", "spaced"]
    assert store.move_session("../bad", DEFAULT_ID) is False
    assert store.workspace_of("../bad") == DEFAULT_ID


def test_load_rejects_duplicate_workspace_ids_without_losing_sessions(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": FORMAT_VERSION,
        "workspaces": [
            {"id": "dup", "name": "A", "sessions": ["s1"]},
            {"id": "dup", "name": "B", "sessions": ["s2"]},
        ],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    ids = [w.id for w in store.all()]
    assert len(ids) == len(set(ids)), "重复 ID 必须重生成，不能覆盖数据"
    assert store.workspace_of("s1") == ids[1]
    assert store.workspace_of("s2") == ids[2]
    assert any("重复工作区 id" in msg for msg in store.last_repair)


def test_load_dedupes_sessions_across_workspaces(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": FORMAT_VERSION,
        "workspaces": [
            {"id": "a", "name": "A", "sessions": ["s1"]},
            {"id": "b", "name": "B", "sessions": ["s1", "s2"]},
        ],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    assert store.workspace_of("s1") == "a"
    assert next(w for w in store.all() if w.id == "b").sessions == ["s2"]
    assert any("重复归属" in msg for msg in store.last_repair)


def test_field_type_errors_are_repaired_not_split_into_characters(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": FORMAT_VERSION,
        "workspaces": [
            {"id": 7, "name": 5, "sessions": "s1"},
            "junk",
            {"id": "ok", "name": "B", "sessions": ["a", "a", 3, ".bad", "b"]},
        ],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    assert len(store.all()) == 3          # default + 两条可抢救记录，junk 跳过
    broken = next(w for w in store.all() if w.sessions == ["s1"])
    assert is_valid_sid(broken.id) and broken.id != "7"
    assert broken.name == "未命名工作区"
    assert next(w for w in store.all() if w.id == "ok").sessions == ["a", "b"]
    assert any("逐字符拆分" not in msg and "按单个 sid" in msg
               for msg in store.last_repair)
    assert any("不是对象" in msg for msg in store.last_repair)


def test_workspaces_field_as_string_is_backed_up_not_iterated(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text('{"version": 2, "workspaces": "s1"}', encoding="utf-8")
    store = WorkspaceStore(path)
    assert [w.id for w in store.all()] == [DEFAULT_ID]
    assert list(tmp_path.glob("workspaces.bad-*.json"))
    assert any("逐字符拆分" in msg for msg in store.last_repair)


def test_unknown_version_is_backed_up_and_salvaged(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": 99,
        "workspaces": [{"id": "future", "name": "未来", "sessions": ["s1"]}],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    assert any(w.id == "future" for w in store.all())
    assert list(tmp_path.glob("workspaces.bad-*.json"))
    assert store.version == FORMAT_VERSION


def test_legacy_v1_migrates_and_persists_active_workspace(tmp_path):
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": 1,
        "workspaces": [{"id": "w1", "name": "旧工作区", "sessions": ["s1"],
                        "created": "2026-01-01 00:00:00"}],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    assert store.version == FORMAT_VERSION
    assert any("自动迁移" in msg for msg in store.last_repair)
    assert next(w for w in store.all() if w.id == "w1").name == "旧工作区"
    assert store.active_workspace_id == DEFAULT_ID

    assert store.set_active("w1") is True
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == FORMAT_VERSION
    assert saved["active_workspace_id"] == "w1"

    reopened = WorkspaceStore(path)
    assert reopened.active_workspace_id == "w1"
    assert reopened.workspace_of("s1") == "w1"


def test_save_failure_raises_and_rolls_back(tmp_path, monkeypatch):
    path = tmp_path / "workspaces.json"
    store = WorkspaceStore(path)

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ws_mod.os, "replace", boom)
    with pytest.raises(WorkspaceStorageError):
        store.create("A")
    assert [w.id for w in store.all()] == [DEFAULT_ID]
    assert not path.exists()
    with pytest.raises(WorkspaceStorageError):
        store.save()
    assert not list(tmp_path.glob(".workspaces.json.*.tmp"))


def test_save_failure_restores_held_workspace_object(tmp_path, monkeypatch):
    path = tmp_path / "workspaces.json"
    store = WorkspaceStore(path)
    ws = store.create("A")

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(ws_mod.os, "replace", boom)
    with pytest.raises(WorkspaceStorageError):
        store.rename(ws.id, "改名")
    assert ws.name == "A"                      # 外部持有的引用也不能留下脏数据
    assert store.get(ws.id).name == "A"


def test_concurrent_creates_have_no_lost_update(tmp_path):
    path = tmp_path / "workspaces.json"
    stores = [WorkspaceStore(path), WorkspaceStore(path)]
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def create(store, name):
        try:
            barrier.wait()
            store.create(name)
        except BaseException as exc:      # 线程里不能直接 pytest.raises
            errors.append(exc)

    threads = [threading.Thread(target=create, args=(s, n))
               for s, n in zip(stores, ("A", "B"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert not errors
    names = {w.name for w in WorkspaceStore(path).all()}
    assert {"A", "B"} <= names, "并发写不能丢工作区"
    assert not list(tmp_path.glob(".workspaces.json.*.tmp"))


def test_create_skips_colliding_generated_id(tmp_path, monkeypatch):
    class FakeUUID:
        def __init__(self, hex_value):
            self.hex = hex_value

    seq = iter([FakeUUID("deadbeef" * 4), FakeUUID("abcd1234" * 4),
                FakeUUID("ffffffff" * 4)])
    monkeypatch.setattr(ws_mod.uuid, "uuid4", lambda: next(seq))
    path = tmp_path / "workspaces.json"
    path.write_text(json.dumps({
        "version": FORMAT_VERSION,
        "workspaces": [{"id": "deadbeef", "name": "旧", "sessions": []}],
    }), encoding="utf-8")
    store = WorkspaceStore(path)
    ws = store.create("新")
    assert ws is not None and ws.id == "abcd1234"


def test_deleting_active_workspace_falls_back_to_default(store):
    ws = store.create("A")
    assert store.set_active(ws.id) is True
    assert store.active_workspace_id == ws.id
    assert store.delete(ws.id) is True
    assert store.active_workspace_id == DEFAULT_ID
