"""Phase 5 / P5-02：模型路由模式的持久化、覆盖与冻结语义。"""
from __future__ import annotations

import json

import pytest

from core import user_config
from core.model_policy import (ModelMode, RouteSnapshot, RoutingPolicy,
                               load_policy, policy_from_dict, resolve_policy,
                               save_policy)


@pytest.fixture()
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    user_config.load(refresh=True)
    yield tmp_path
    user_config.load(refresh=True)


def test_default_policy_is_auto_with_cloud_allowed(home):
    policy = load_policy(refresh=True)
    assert policy.mode is ModelMode.AUTO
    assert policy.cloud_allowed is True
    assert policy.default_provider == ""


def test_legacy_v1_config_without_routing_still_loads(home):
    config = home / ".networkclaw" / "networkclaw.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({
        "version": 1, "active_model": "local", "providers": {}, "updated": "",
    }), encoding="utf-8")

    policy = load_policy(refresh=True)

    assert policy.mode is ModelMode.AUTO
    assert policy.cloud_allowed is True


def test_save_policy_upgrades_schema_and_round_trips(home):
    save_policy(RoutingPolicy(mode=ModelMode.LOCAL, cloud_allowed=False,
                              default_provider="my-local"))

    raw = json.loads((home / ".networkclaw" / "networkclaw.json").read_text(encoding="utf-8"))
    assert raw["version"] == 2
    assert raw["routing"] == {"mode": "local", "cloud_allowed": False,
                              "default_provider": "my-local"}
    loaded = load_policy(refresh=True)
    assert loaded.mode is ModelMode.LOCAL
    assert loaded.cloud_allowed is False


def test_policy_from_dict_rejects_invalid_values():
    policy = policy_from_dict({"mode": "乱写", "cloud_allowed": "false",
                               "default_provider": 123})
    assert policy.mode is ModelMode.AUTO
    assert policy.cloud_allowed is False
    assert policy.default_provider == ""


def test_request_override_does_not_mutate_or_persist(home):
    base = load_policy(refresh=True)
    overridden = resolve_policy(base, mode="local", cloud_allowed=False)

    assert overridden.mode is ModelMode.LOCAL
    assert overridden.cloud_allowed is False
    assert base.mode is ModelMode.AUTO                    # 原对象不变
    assert load_policy(refresh=True).mode is ModelMode.AUTO  # 没写盘


def test_route_snapshot_is_immutable_and_serializable():
    snap = RouteSnapshot(provider="local", mode="local", allow_fallback=False,
                         reason="测试冻结", cloud_allowed=False)
    data = snap.as_dict()

    assert data["provider"] == "local" and data["allow_fallback"] is False
    assert data["cloud_allowed"] is False and data["reason"] == "测试冻结"
    with pytest.raises(Exception):
        snap.provider = "deepseek-flash"  # type: ignore[misc]
