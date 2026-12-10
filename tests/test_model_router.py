"""Phase 5 / P5-01、P5-03、P5-04、P5-05：统一模型路由与失败分类。"""
from __future__ import annotations

import pytest

from core import model_router as mr
from core import user_config
from core.llm_client import ProviderError
from core.model_capability import TaskRequirements
from core.model_policy import (ModelMode, RouteSnapshot, RoutingPolicy)
from core.model_router import (FailureKind, RouteError, classify_error,
                               classify_http, decide_route, restore_route)
from core.providers import Provider

KEY_ENVS = ("DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_BACKUP",
            "ZHIPU_API_KEY", "MOONSHOT_API_KEY")


@pytest.fixture()
def registry(monkeypatch):
    """密封的提供方表，不依赖真实 config/llm.json 或用户密钥。"""
    table = {
        "local": Provider(
            name="local", label="本地", kind="local", model="qwen",
            supports_tools=True, supports_vision=True,
            fallback=("deepseek-flash",),
        ),
        "deepseek-flash": Provider(
            name="deepseek-flash", label="云", kind="cloud", model="flash",
            api_key="sk-test-should-not-leak", supports_tools=True,
            supports_vision=True, max_context=1_000_000, fallback=(),
        ),
        "text-only": Provider(
            name="text-only", label="纯文本", kind="cloud", model="text",
            api_key="sk-text", supports_tools=False, supports_vision=False,
            fallback=(),
        ),
    }

    def get(name=None):
        if name in (None, "", "auto", "default"):
            return table["local"]
        return table[name]

    monkeypatch.setattr(mr._registry, "get_provider", get)
    monkeypatch.setattr(mr._registry, "list_providers", lambda: list(table.values()))
    monkeypatch.setattr(user_config, "load",
                        lambda refresh=False: {"routing": {"mode": "auto",
                                                           "cloud_allowed": True,
                                                           "default_provider": ""}})
    for env in KEY_ENVS:
        monkeypatch.delenv(env, raising=False)
    return table


def test_local_uses_only_local_and_strips_cloud_fallback(registry):
    decision = decide_route("local", policy=RoutingPolicy(mode=ModelMode.LOCAL))

    assert decision.provider.name == "local"
    assert decision.provider.fallback == ()
    assert decision.allow_fallback is False


def test_local_never_falls_back_to_api_when_local_unavailable(registry, monkeypatch):
    monkeypatch.setattr(mr._registry, "get_provider",
                        lambda name=None: (_ for _ in ()).throw(RouteError(
                            "本地模型不可用", kind=FailureKind.UNAVAILABLE)))
    with pytest.raises(RouteError) as ei:
        decide_route("local", policy=RoutingPolicy(mode=ModelMode.LOCAL))
    assert ei.value.kind is FailureKind.UNAVAILABLE


def test_local_rejects_explicit_cloud_provider(registry):
    with pytest.raises(RouteError) as ei:
        decide_route(registry["deepseek-flash"],
                     policy=RoutingPolicy(mode=ModelMode.LOCAL))
    assert ei.value.kind is FailureKind.USER_DENIED
    assert "LOCAL" in str(ei.value)


def test_api_uses_only_cloud_and_never_returns_to_local(registry):
    decision = decide_route("deepseek-flash", policy=RoutingPolicy(mode=ModelMode.API))
    assert decision.provider.name == "deepseek-flash"
    assert decision.allow_fallback is False

    with pytest.raises(RouteError):
        decide_route(registry["local"], policy=RoutingPolicy(mode=ModelMode.API))


def test_auto_prefers_local_and_reports_explainable_reason(registry):
    decision = decide_route(policy=RoutingPolicy(mode=ModelMode.AUTO))

    assert decision.provider.name == "local"
    assert "选中 local" in decision.reason
    assert "本地优先" in decision.reason
    assert "sk-test-should-not-leak" not in decision.describe()  # P5-06


def test_auto_matches_capabilities_instead_of_guessing_by_name(registry):
    task = TaskRequirements(needs_tools=True, needs_vision=True, min_context=1000)
    decision = decide_route(policy=RoutingPolicy(mode=ModelMode.AUTO), task=task)

    # 本地上下文未知、纯文本模型无工具/视觉：只能选已核实 1M 上下文的 flash
    assert decision.provider.name == "deepseek-flash"
    assert decision.capability.max_context == 1_000_000


def test_auto_respects_cloud_denial(registry):
    policy = RoutingPolicy(mode=ModelMode.AUTO, cloud_allowed=False)

    assert decide_route(policy=policy).provider.name == "local"
    with pytest.raises(RouteError) as ei:
        decide_route(registry["deepseek-flash"], policy=policy)
    assert ei.value.kind is FailureKind.USER_DENIED


def test_explicit_no_tools_provider_is_kept_but_marked_as_plain_chat(registry):
    decision = decide_route(
        registry["text-only"], policy=RoutingPolicy(mode=ModelMode.AUTO),
        task=TaskRequirements(needs_tools=True))

    assert decision.provider.name == "text-only"
    assert decision.capability.tool_calling is False
    assert "降级为纯对话" in decision.reason


def test_frozen_snapshot_restores_same_route_and_rejects_policy_drift(registry):
    decision = decide_route("local", policy=RoutingPolicy(mode=ModelMode.LOCAL))
    snap = decision.snapshot()

    restored = restore_route(snap)
    assert restored is not None
    assert restored.provider.name == "local"
    assert restored.allow_fallback is False

    with pytest.raises(RouteError) as ei:
        restore_route(RouteSnapshot(provider="deepseek-flash", mode="local",
                                    allow_fallback=False, reason="伪造",
                                    cloud_allowed=False))
    assert ei.value.kind is FailureKind.USER_DENIED


def test_failure_kinds_are_distinct():
    assert classify_http(401) is FailureKind.AUTH
    assert classify_http(429) is FailureKind.RATE_LIMIT
    assert classify_http(400, "maximum context length exceeded") is FailureKind.CONTEXT_OVERFLOW
    assert classify_http(400, "bad parameter") is FailureKind.INVALID_REQUEST
    assert classify_http(503) is FailureKind.UNAVAILABLE
    assert classify_error(RuntimeError("Read timed out")) is FailureKind.TIMEOUT
    assert classify_error(ProviderError("x", status=429)) is FailureKind.RATE_LIMIT


def test_context_overflow_is_not_retryable(registry):
    from core.llm_client import _friendly_http_error

    err = _friendly_http_error(registry["deepseek-flash"], 400,
                               "maximum context length exceeded")
    assert err.kind is FailureKind.CONTEXT_OVERFLOW
    assert err.retryable is False
