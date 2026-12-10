"""模型路由策略（fixplan2 Phase 5 / P5-02）。

把「用本地、用云端、还是自动判断」从「当前激活的提供方」里拆出来：
    · LOCAL：只走本地 Provider，云端一律拒绝（包括 fallback 分支）；
    · API：只走已配置的云端 Provider，不自动回退本地；
    · AUTO：由 ModelRouter 按任务需求、能力、可用性与云端许可决定。

策略持久化在 `%USERPROFILE%\\.networkclaw\\networkclaw.json` 的 `routing` 段，
由 core.user_config 负责落盘；本模块只负责归一化、冻结与覆盖规则。

为什么要单独一层
----------------
GUI 已有 `mode`（agent / plan / parallel，表示**对话方式**），与这里的
`routing.mode`（local / api / auto，表示**模型来源**）语义完全不同。
两者不能共用一个字段，否则用户切到 plan 模式就会被误当成 LOCAL 路由。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from core import user_config


class ModelMode(str, Enum):
    """模型来源模式；继承 str 方便直接写进 JSON。"""

    LOCAL = "local"
    API = "api"
    AUTO = "auto"

    @classmethod
    def parse(cls, value: Any, default: "ModelMode | None" = None) -> "ModelMode":
        text = str(value or "").strip().lower()
        for item in cls:
            if item.value == text:
                return item
        # 常见别名：离线/在线/智能
        if text in ("offline", "off", "本地"):
            return cls.LOCAL
        if text in ("cloud", "online", "api", "云端"):
            return cls.API
        if text in ("auto", "智能", "自动"):
            return cls.AUTO
        return default or cls.AUTO


_TRUE_VALUES = frozenset({True, 1, "1", "true", "yes", "on", "是", "开"})


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in _TRUE_VALUES


@dataclass(frozen=True)
class RoutingPolicy:
    """一次请求可见的、不可变的路由策略快照。"""

    mode: ModelMode = ModelMode.AUTO
    cloud_allowed: bool = True       # 用户是否允许把内容送到云端
    default_provider: str = ""       # 空串表示按注册顺序偏好 local

    def as_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "cloud_allowed": bool(self.cloud_allowed),
            "default_provider": str(self.default_provider or ""),
        }

    def describe(self) -> str:
        cloud = "允许" if self.cloud_allowed else "禁止"
        pref = self.default_provider or "本地优先"
        return f"路由={self.mode.value}｜云端={cloud}｜偏好={pref}"

    def with_overrides(self, *, mode: Any = None, cloud_allowed: Any = None,
                       default_provider: Any = None) -> "RoutingPolicy":
        """生成覆盖后的新策略（不修改自身）。None 表示不覆盖。"""
        patch = {}
        if mode is not None:
            patch["mode"] = ModelMode.parse(mode, self.mode)
        if cloud_allowed is not None:
            patch["cloud_allowed"] = _as_bool(cloud_allowed, self.cloud_allowed)
        if default_provider is not None:
            patch["default_provider"] = str(default_provider).strip()
        return replace(self, **patch) if patch else self


def policy_from_dict(data: dict | None) -> RoutingPolicy:
    """把用户配置里的 `routing` 段归一化；字段缺失/类型不对一律回落默认值。"""
    raw = data if isinstance(data, dict) else {}
    preferred = raw.get("default_provider")
    return RoutingPolicy(
        mode=ModelMode.parse(raw.get("mode"), ModelMode.AUTO),
        cloud_allowed=_as_bool(raw.get("cloud_allowed"), True),
        default_provider=(str(preferred).strip()
                          if isinstance(preferred, str) else ""),
    )


def load_policy(refresh: bool = False) -> RoutingPolicy:
    """从用户配置读取全局策略（调用方应在请求启动时读一次并冻结）。"""
    data = user_config.load(refresh=refresh)
    return policy_from_dict(data.get("routing") if isinstance(data, dict) else None)


def save_policy(policy: RoutingPolicy) -> Any:
    """持久化全局策略；返回 user_config 保存的文件路径。"""
    return user_config.set_routing(
        mode=policy.mode.value,
        cloud_allowed=policy.cloud_allowed,
        default_provider=policy.default_provider,
    )


def resolve_policy(base: RoutingPolicy, *, mode: Any = None,
                   cloud_allowed: Any = None,
                   default_provider: Any = None) -> RoutingPolicy:
    """全局默认 + 单次请求覆盖的收敛点；覆盖项不写回磁盘。"""
    return base.with_overrides(mode=mode, cloud_allowed=cloud_allowed,
                               default_provider=default_provider)


@dataclass(frozen=True)
class RouteSnapshot:
    """请求启动时冻结的路由结论（挂进 RequestContext）。

    只存可序列化的标识，不存 Provider 对象本身：请求跨线程时对象可能已被
    refresh 换掉，按名字重新解析并重新施加模式限制才是稳定的冻结语义。
    """

    provider: str
    mode: str
    allow_fallback: bool
    reason: str
    cloud_allowed: bool
    context_version: int = 0

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "mode": self.mode,
            "allow_fallback": bool(self.allow_fallback),
            "reason": self.reason,
            "cloud_allowed": bool(self.cloud_allowed),
            "context_version": self.context_version,
        }
