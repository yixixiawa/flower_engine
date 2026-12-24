"""Phase 5 / P5-05：路由决策之后，失败不再无差别降级。"""
from __future__ import annotations

import pytest

from core import llm_client as llm
from core import model_router as mr
from core import providers
from core import user_config
from core.model_policy import ModelMode, RoutingPolicy
from core.model_router import FailureKind, decide_route
from core.providers import Provider

KEY_ENVS = ("DEEPSEEK_API_KEY", "DEEPSEEK_API_KEY_BACKUP",
            "ZHIPU_API_KEY", "MOONSHOT_API_KEY", "NETWORKCLAW_NO_FALLBACK")


@pytest.fixture()
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(providers, "CONFIG_FILE", tmp_path / "no-llm.json")
    monkeypatch.setattr(providers, "ENV_FILE", tmp_path / "no.env")
    monkeypatch.setattr(user_config, "load", lambda refresh=False: {
        "routing": {"mode": "auto", "cloud_allowed": True, "default_provider": ""}})
    monkeypatch.setattr(user_config, "apply_to_environment", lambda: {})
    for env in KEY_ENVS:
        monkeypatch.delenv(env, raising=False)
    providers._providers = None
    providers._active = None
    yield providers
    providers._providers = None
    providers._active = None


def _record_failure(monkeypatch):
    seen: list[str] = []

    def fake(provider, payload, timeout):
        seen.append(provider.name)
        raise llm.ProviderError(f"{provider.name} 不可用",
                                kind=FailureKind.UNAVAILABLE)

    monkeypatch.setattr(llm, "_post_stream", fake)
    return seen


def test_local_route_does_not_touch_configured_cloud(clean, monkeypatch):
    monkeypatch.setenv("MOONSHOT_API_KEY", "sk-kimi")
    clean.load_providers(refresh=True)
    decision = decide_route("local", policy=RoutingPolicy(mode=ModelMode.LOCAL))
    seen = _record_failure(monkeypatch)

    with pytest.raises(llm.ProviderError):
        llm.stream_chat([{"role": "user", "content": "hi"}],
                        provider=decision.provider, show_thinking=False,
                        show_answer=False)

    assert seen == ["local"]          # 没有偷偷换到已配 Key 的 Kimi


def test_auto_with_cloud_denied_also_stays_local(clean, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deep")
    clean.load_providers(refresh=True)
    decision = decide_route("local", policy=RoutingPolicy(
        mode=ModelMode.AUTO, cloud_allowed=False))
    seen = _record_failure(monkeypatch)

    with pytest.raises(llm.ProviderError):
        llm.stream_chat([{"role": "user", "content": "hi"}],
                        provider=decision.provider, show_thinking=False,
                        show_answer=False)

    assert seen == ["local"]


def test_api_route_strips_local_from_declared_fallback(clean, monkeypatch):
    cloud = Provider(name="cloud-custom", label="云", kind="cloud", model="m",
                     api_key="sk-x", fallback=("local", "deepseek-flash"))
    local = Provider(name="local", label="本地", kind="local", model="q")
    table = {"cloud-custom": cloud, "local": local}
    monkeypatch.setattr(mr._registry, "get_provider",
                        lambda name=None: table.get(name or "local"))
    monkeypatch.setattr(mr._registry, "list_providers", lambda: list(table.values()))

    decision = decide_route("cloud-custom", policy=RoutingPolicy(mode=ModelMode.API))

    assert decision.provider.name == "cloud-custom"
    assert "local" not in decision.provider.fallback
    assert decision.allow_fallback is False


def test_stream_chat_binds_timeout_and_flags_in_order(clean, monkeypatch):
    """回归：_stream_once 的 timeout / show_thinking / show_answer 不得错位。

    历史缺陷：调用方按 (timeout, show_thinking, show_answer) 顺序传位置参数，
    而定义是 (show_thinking, show_answer, timeout)，导致 timeout 收到布尔值，
    requests 抛 ValueError: Timeout cannot be a boolean value，真实对话必挂。
    """
    seen: dict = {}

    def fake_stream_once(messages, prov, tools, temperature, show_thinking,
                         show_answer, timeout, on_think, on_answer, state,
                         **kwargs):
        seen.update(show_thinking=show_thinking, show_answer=show_answer,
                    timeout=timeout)
        raise llm.ProviderError("stub stop", kind=FailureKind.UNAVAILABLE)

    monkeypatch.setattr(llm, "_stream_once", fake_stream_once)
    with pytest.raises(llm.ProviderError):
        llm.stream_chat([{"role": "user", "content": "hi"}], provider="local",
                        timeout=42, show_thinking=False, show_answer=False)

    assert seen == {"show_thinking": False, "show_answer": False, "timeout": 42}
