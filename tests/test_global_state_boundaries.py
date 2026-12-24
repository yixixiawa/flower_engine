"""全局状态分级与兼容边界固化测试（全局状态隔离 Phase 4）。

不追求「模块级变量数量归零」，只验证每类状态的归属边界：
- 进程级配置/能力缓存不含会话专属字段；
- workspace 级设备台账按 workspace 前缀隔离，不按 session 拆分；
- CLI 全局快照路径仅由显式 cli_* API 消费，业务会话 API 空身份拒绝；
- UI 展示指针 current() 只影响展示文案，不参与请求身份判定。
"""
from __future__ import annotations

import pytest

from core import auto_topology, device_registry, llm_client, providers, session_skills, user_config
from core.paths import BASE_DIR
from core.request_context import RequestContext, resolve_session


@pytest.fixture
def isolated_user_config(tmp_path, monkeypatch):
    """把用户配置缓存限制在临时目录，避免污染真实 ~/.networkclaw。"""
    monkeypatch.setattr(user_config, "_cache", None)
    monkeypatch.setattr(user_config, "user_home", lambda: tmp_path)
    yield tmp_path
    monkeypatch.setattr(user_config, "_cache", None)


def test_user_config_cache_has_no_session_fields(isolated_user_config):
    cfg = user_config.load()
    assert isinstance(cfg, dict)
    assert user_config._cache is cfg
    forbidden = ("session", "session_id", "current_session", "request_id", "sid")
    assert not any(k in cfg for k in forbidden)
    # 刷新语义：refresh=True 重建缓存，内容仍不含会话字段
    user_config._cache["session_id"] = "leak-A"
    refreshed = user_config.load(refresh=True)
    assert "session_id" not in refreshed


def test_provider_registry_has_no_session_state(monkeypatch):
    monkeypatch.setattr(providers, "_providers", None)
    table = providers.load_providers()
    assert table
    for name, p in table.items():
        assert isinstance(name, str)
        for field in ("session", "session_id", "current_session", "request_id"):
            assert not hasattr(p, field), f"Provider {name} 不应携带会话字段 {field}"
        assert hasattr(p, "name")


def test_llm_capability_caches_are_provider_keyed():
    """能力探测缓存只按提供方键控，绝不按会话键控。"""
    table = providers.load_providers()
    for key in llm_client._resolved_url:
        assert key in table
    for key in llm_client._no_stream_options | llm_client._no_sampling:
        assert key in table
    # 缓存值必须是能力标识（URL 字符串），不含 session 字段
    assert all(isinstance(v, str) and "session_id" not in v
               for v in llm_client._resolved_url.values())


def test_workspace_inventory_key_is_workspace_scoped():
    key_a = device_registry._device_key("telnet", "192.168.1.10", 2000, "SW1",
                                        workspace_id="ws-A")
    key_b = device_registry._device_key("telnet", "192.168.1.10", 2000, "SW1",
                                        workspace_id="ws-B")
    assert key_a != key_b
    assert key_a.startswith("ws-A" + device_registry.WORKSPACE_SEP)
    assert key_b.startswith("ws-B" + device_registry.WORKSPACE_SEP)
    assert device_registry._split_key(key_a) == ("ws-A", key_a.split("::", 1)[1])
    # 工作区映射按 session 反查 workspace，但台账 key 本身不携带 session
    assert device_registry.workspace_for_session("sess-A", workspace_id="ws-A") == "ws-A"


def test_cli_global_snapshot_paths_are_explicit_only():
    j, m = auto_topology.cli_snapshot_paths()
    assert j == auto_topology.SNAPSHOT_JSON == BASE_DIR / "data" / "topology_snapshot.json"
    assert m == auto_topology.SNAPSHOT_MD == BASE_DIR / "data" / "topology_snapshot.md"
    with pytest.raises(session_skills.SessionError):
        auto_topology.session_snapshot_paths("")
    with pytest.raises(session_skills.SessionError):
        auto_topology.load_snapshot("")
    # 会话路径与 CLI 全局路径互不重叠
    sj, sm = auto_topology.session_snapshot_paths("sess-A")
    assert sj != j and sm != m
    assert "sess-A" in sj.parts


def test_repository_session_api_rejects_empty_and_cli_api_is_explicit():
    from core.topology_repository import TopologyRepository

    repo = TopologyRepository()
    with pytest.raises(session_skills.SessionError):
        repo.flood_path("")
    with pytest.raises(session_skills.SessionError):
        repo.vision_context("")
    assert repo.cli_flood_path() == device_registry.BASE_DIR / "data" / "topology_discovered.json"


def test_display_pointer_does_not_affect_frozen_request_identity(monkeypatch):
    from core.request_context import SessionError

    ctx = RequestContext.create(session="A", workspace_id="ws-A")
    try:
        monkeypatch.setattr(session_skills, "_pinned", "C")
        assert session_skills.current() == "C"
        assert resolve_session(ctx, "A") == "A"
        with pytest.raises(SessionError):
            resolve_session(ctx, "B")
        assert ctx.session_id == "A"
    finally:
        ctx.release()
