"""统一模型路由（fixplan2 Phase 5 / P5-01、P5-04、P5-05）。

Agent 不再自己挑 Provider，也不再自己决定「失败了要不要换一家」：
    ModelRouter.decide(...) -> frozen RouteDecision
        · provider        本次实际使用的提供方（已按模式裁剪 fallback）
        · allow_fallback  仅 AUTO 为 True
        · reason          人可读的选择依据（日志/调试用）

三条硬约束：
    1. LOCAL 只认 local 提供方；没有就明确报错，绝不偷偷走云端；
    2. API 只认 cloud 提供方；失败不回退本地；
    3. AUTO 也必须尊重 cloud_allowed；用户禁云时按 LOCAL 的候选集处理。

失败分类（P5-05）集中在本模块：认证、限流、超时、上下文超限、工具能力
不足、用户禁云等各自有 FailureKind，禁止把所有异常都当成“换个模型再试”。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from core import providers as _registry
from core.model_capability import ModelCapability, TaskRequirements
from core.model_policy import (ModelMode, RouteSnapshot, RoutingPolicy,
                               load_policy)


class FailureKind(str, Enum):
    """可行动的失败分类（不是 HTTP 状态码的简单复刻）。"""

    AUTH = "auth"                          # 密钥/余额：换备用 Key 有意义
    TIMEOUT = "timeout"
    RATE_LIMIT = "rate_limit"
    CONTEXT_OVERFLOW = "context_overflow"
    UNSUPPORTED_TOOL = "unsupported_tool"
    USER_DENIED = "user_denied"            # 用户禁止云端，绝不能路由
    UNAVAILABLE = "unavailable"
    INVALID_REQUEST = "invalid_request"
    UNKNOWN = "unknown"


class RouteError(RuntimeError):
    """路由阶段就拒绝（还没发出任何模型请求）。"""

    def __init__(self, message: str, *, kind: FailureKind = FailureKind.UNAVAILABLE):
        super().__init__(message)
        self.kind = kind


def classify_http(status: int | None, body: str = "") -> FailureKind:
    """按 HTTP 状态 + 报文片段分类；不解析、也不记录密钥。"""
    if status in (401, 402, 403):
        return FailureKind.AUTH
    if status == 429:
        return FailureKind.RATE_LIMIT
    if status == 400:
        text = (body or "").lower()
        if any(word in text for word in ("context", "token", "length", "上下文", "超长")):
            return FailureKind.CONTEXT_OVERFLOW
        return FailureKind.INVALID_REQUEST
    if status is not None and status >= 500:
        return FailureKind.UNAVAILABLE
    return FailureKind.UNKNOWN


def classify_error(error: BaseException) -> FailureKind:
    """统一失败分类入口；兼容 ProviderError 与第三方 requests 异常。"""
    if isinstance(error, RouteError):
        return error.kind
    declared = getattr(error, "kind", None)
    if isinstance(declared, FailureKind) and declared is not FailureKind.UNKNOWN:
        return declared
    status = getattr(error, "status", None)
    if status is not None:
        try:
            kind = classify_http(int(status), str(error))
            if kind is not FailureKind.UNKNOWN:
                return kind
        except (TypeError, ValueError):
            pass
    text = str(error).lower()
    if any(word in text for word in ("timeout", "timed out", "超时")):
        return FailureKind.TIMEOUT
    if "工具" in text or "tool" in text:
        return FailureKind.UNSUPPORTED_TOOL
    if any(word in text for word in ("connect", "connection", "连接失败", "无法连接")):
        return FailureKind.UNAVAILABLE
    return FailureKind.UNKNOWN


def kind_of(provider: Any) -> str:
    """从 Provider（或测试替身）取来源类型；缺字段时按 needs_key 推断。"""
    kind = str(getattr(provider, "kind", "") or "").strip().lower()
    if kind:
        return kind
    return "cloud" if getattr(provider, "needs_key", False) else "local"


def _name_of(provider: Any) -> str:
    return str(getattr(provider, "name", "") or "")


def _is_configured(provider: Any) -> bool:
    flag = getattr(provider, "is_configured", None)
    return bool(flag) if flag is not None else True


def _resolve(provider: str) -> Any:
    try:
        return _registry.get_provider(provider)
    except KeyError as e:
        raise RouteError(str(e.args[0] if e.args else e),
                         kind=FailureKind.UNAVAILABLE) from e


def _allowed_kinds(mode: ModelMode, policy: RoutingPolicy) -> frozenset[str]:
    if mode is ModelMode.LOCAL:
        return frozenset({"local"})
    if mode is ModelMode.API:
        return frozenset({"cloud"})
    if policy.cloud_allowed:
        return frozenset({"local", "cloud"})
    return frozenset({"local"})


def _limit_fallback(provider: Any, allowed: frozenset[str]) -> Any:
    """按模式裁剪 fallback：LOCAL/API 不能借备用链跨到另一种来源。"""
    raw = tuple(getattr(provider, "fallback", ()) or ())
    kept: list[str] = []
    for name in raw:
        try:
            candidate = _resolve(str(name))
        except RouteError:
            continue
        if kind_of(candidate) in allowed:
            kept.append(str(name))
    if tuple(kept) == raw:
        return provider
    try:
        return replace(provider, fallback=tuple(kept))
    except TypeError:
        # 测试替身不是 dataclass：它通常也没有 fallback，保持原样即可
        return provider


@dataclass(frozen=True)
class RouteDecision:
    """一次路由决策；provider 已按模式裁剪过 fallback。"""

    provider: Any
    capability: ModelCapability
    mode: ModelMode
    policy: RoutingPolicy
    allow_fallback: bool
    reason: str

    def snapshot(self) -> RouteSnapshot:
        return RouteSnapshot(
            provider=_name_of(self.provider),
            mode=self.mode.value,
            allow_fallback=self.allow_fallback,
            reason=self.reason,
            cloud_allowed=self.policy.cloud_allowed,
        )

    def describe(self) -> str:
        flag = "可降级" if self.allow_fallback else "禁止降级"
        return f"[{self.mode.value}/{flag}] {self.capability.describe()}｜{self.reason}"


class ModelRouter:
    """策略 + 能力 + 可用性 -> 唯一 Provider。"""

    def __init__(self, policy: RoutingPolicy | None = None):
        # 默认在构造时读一次；请求方若要冻结，显式传入 policy 快照即可。
        self.policy = policy or load_policy()

    def decide(self, provider: str | Any | None = None, *,
               task: TaskRequirements | None = None,
               mode_override: Any = None,
               cloud_allowed: Any = None) -> RouteDecision:
        policy = self.policy.with_overrides(
            mode=mode_override, cloud_allowed=cloud_allowed)
        mode = policy.mode
        allowed = _allowed_kinds(mode, policy)
        req = task or TaskRequirements()

        explicit_object = provider is not None and not isinstance(provider, str)
        requested_name = provider if isinstance(provider, str) else _name_of(provider)
        requested_name = str(requested_name or "").strip()
        primary = None if isinstance(provider, str) and not requested_name else (
            None if isinstance(provider, str) else provider)

        if requested_name and primary is None:
            primary = _resolve(requested_name)

        # 用户显式指定了不允许的来源时必须报错，不能悄悄换一家
        if primary is not None and kind_of(primary) not in allowed:
            if mode is ModelMode.LOCAL:
                raise RouteError(
                    f"LOCAL 模式禁止使用云端提供方「{_name_of(primary)}」；"
                    "请改用本地模型或把路由模式切为 API/AUTO",
                    kind=FailureKind.USER_DENIED)
            if mode is ModelMode.API:
                raise RouteError(
                    f"API 模式不允许使用本地提供方「{_name_of(primary)}」，"
                    "也不会自动回退本地",
                    kind=FailureKind.UNAVAILABLE)
            raise RouteError(
                f"用户已禁止云端处理，不能路由到「{_name_of(primary)}」",
                kind=FailureKind.USER_DENIED)

        candidates: list[Any] = []
        if primary is not None:
            candidates.append(primary)

        if mode is ModelMode.AUTO or primary is None:
            ordered: list[str] = []
            for name in (policy.default_provider, "local"):
                if name:
                    ordered.append(name)
            ordered.extend(p.name for p in _registry.list_providers())
            seen_names = {_name_of(c) for c in candidates}
            for name in ordered:
                if not name or name in seen_names:
                    continue
                seen_names.add(name)
                try:
                    candidate = _resolve(name)
                except RouteError:
                    continue
                if kind_of(candidate) in allowed and _is_configured(candidate):
                    candidates.append(candidate)

        rejects: list[str] = []
        chosen: Any | None = None
        capability: ModelCapability | None = None
        sticky_note = ""

        # 显式传入的 Provider 对象是用户的确定选择：不能被 AUTO 悄悄换成另一家。
        # 能力不足时保留它，由 Agent 降级为纯对话（兼容旧行为），并在理由里写明。
        if explicit_object and primary is not None:
            cap = ModelCapability.from_provider(primary)
            ok, why = cap.matches(req)
            chosen, capability = primary, cap
            if not ok:
                sticky_note = f"；显式指定提供方能力不足（{why}），本轮降级为纯对话"
        else:
            for candidate in candidates:
                if kind_of(candidate) not in allowed or not _is_configured(candidate):
                    rejects.append(f"{_name_of(candidate)}(来源不符或未配置)")
                    continue
                cap = ModelCapability.from_provider(candidate)
                ok, why = cap.matches(req)
                if not ok:
                    rejects.append(f"{_name_of(candidate)}({why})")
                    continue
                chosen, capability = candidate, cap
                break

        reject_text = "；".join(rejects) or "无"
        if chosen is None or capability is None:
            raise RouteError(
                f"{policy.describe()} 下没有满足「{req.describe()}」的模型：{reject_text}",
                kind=(FailureKind.USER_DENIED if mode is ModelMode.LOCAL and not policy.cloud_allowed
                      else FailureKind.UNAVAILABLE))

        limited = _limit_fallback(chosen, allowed)
        allow_fallback = mode is ModelMode.AUTO
        reason = (
            f"{policy.describe()}；本轮要求「{req.describe()}」；"
            f"选中 {_name_of(limited)}（{capability.model}）；"
            f"候选拒绝：{reject_text}{sticky_note}；"
            f"fallback={'开启' if allow_fallback else '关闭'}"
        )
        return RouteDecision(
            provider=limited, capability=capability, mode=mode, policy=policy,
            allow_fallback=allow_fallback, reason=reason,
        )


def decide_route(provider: str | Any | None = None, *,
                 policy: RoutingPolicy | None = None,
                 task: TaskRequirements | None = None,
                 mode_override: Any = None,
                 cloud_allowed: Any = None) -> RouteDecision:
    """模块级便捷入口；policy 传快照时不会重新读盘。"""
    return ModelRouter(policy).decide(
        provider, task=task, mode_override=mode_override,
        cloud_allowed=cloud_allowed)


def restore_route(snapshot: RouteSnapshot | None) -> RouteDecision | None:
    """从冻结快照恢复决策；重新施加模式限制，防止运行期配置被改动。"""
    if snapshot is None:
        return None
    try:
        mode = ModelMode.parse(snapshot.mode, ModelMode.AUTO)
        policy = RoutingPolicy(mode=mode, cloud_allowed=snapshot.cloud_allowed)
        primary = _resolve(snapshot.provider)
        allowed = _allowed_kinds(mode, policy)
        if kind_of(primary) not in allowed:
            raise RouteError(
                f"冻结的路由「{snapshot.provider}」与当前模式「{mode.value}」冲突",
                kind=FailureKind.USER_DENIED)
        limited = _limit_fallback(primary, allowed)
        return RouteDecision(
            provider=limited,
            capability=ModelCapability.from_provider(limited),
            mode=mode, policy=policy,
            allow_fallback=bool(snapshot.allow_fallback) and mode is ModelMode.AUTO,
            reason=f"冻结路由恢复：{snapshot.reason}",
        )
    except RouteError as e:
        raise RouteError(f"无法恢复冻结路由：{e}", kind=e.kind) from e
