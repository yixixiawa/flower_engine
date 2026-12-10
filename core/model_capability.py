"""模型能力描述与任务需求匹配（fixplan2 Phase 5 / P5-03、P5-04）。

能力字段一律来自 Provider 的**实际配置**（core/providers.py 中的 supports_*
与新增的 max_context），不允许根据模型名字猜「这个模型大概能看图」。
拿不到字段时按“不具备该能力”处理，并在描述里标明来源，宁可少选也不能误选。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TaskRequirements:
    """一次请求对模型能力的最低要求（由调用方按本轮实际内容填写）。"""

    needs_tools: bool = False
    needs_vision: bool = False
    needs_thinking: bool = False
    min_context: int = 0

    def describe(self) -> str:
        parts = []
        if self.needs_tools:
            parts.append("工具调用")
        if self.needs_vision:
            parts.append("图片输入")
        if self.needs_thinking:
            parts.append("思考输出")
        if self.min_context > 0:
            parts.append(f"上下文≥{self.min_context}")
        return "、".join(parts) or "无特殊要求"


@dataclass(frozen=True)
class ModelCapability:
    """某个 Provider 的可验证能力画像。"""

    provider: str
    kind: str
    model: str
    chat: bool = True
    tool_calling: bool = False
    vision: bool = False
    thinking: bool = False
    json_mode: bool = False
    max_context: int = 0
    source: str = "provider.config"

    @classmethod
    def from_provider(cls, provider: Any) -> "ModelCapability":
        """从 Provider（或测试替身）读取字段；缺失字段一律视为不支持。"""
        needs_key = bool(getattr(provider, "needs_key", False))
        kind = str(getattr(provider, "kind", "cloud" if needs_key else "local") or "")
        try:
            max_context = int(getattr(provider, "max_context", 0) or 0)
        except (TypeError, ValueError):
            max_context = 0
        return cls(
            provider=str(getattr(provider, "name", "") or ""),
            kind=kind,
            model=str(getattr(provider, "model", "") or ""),
            chat=bool(getattr(provider, "chat", True)),
            tool_calling=bool(getattr(provider, "supports_tools", False)),
            vision=bool(getattr(provider, "supports_vision", False)),
            thinking=bool(getattr(provider, "supports_thinking", False)),
            json_mode=bool(getattr(provider, "supports_json_mode", False)),
            max_context=max_context,
        )

    def matches(self, task: TaskRequirements | None) -> tuple[bool, str]:
        """返回 (是否满足, 不满足原因)。原因用于 AUTO 的可解释日志。"""
        req = task or TaskRequirements()
        if not self.chat:
            return False, "不支持对话"
        if req.needs_tools and not self.tool_calling:
            return False, "不支持工具调用"
        if req.needs_vision and not self.vision:
            return False, "不支持图片输入"
        if req.needs_thinking and not self.thinking:
            return False, "不支持思考输出"
        if req.min_context > 0:
            # 0 = 未知，未知不能冒充“足够长”
            if self.max_context <= 0:
                return False, "上下文长度未知"
            if self.max_context < req.min_context:
                return False, f"上下文仅 {self.max_context}，需要 {req.min_context}"
        return True, ""

    def describe(self) -> str:
        caps = []
        if self.tool_calling:
            caps.append("工具")
        if self.vision:
            caps.append("视觉")
        if self.thinking:
            caps.append("思考")
        if self.json_mode:
            caps.append("JSON")
        ctx = f"{self.max_context}" if self.max_context > 0 else "未知"
        return (f"{self.provider}/{self.model}（{self.kind}｜"
                f"能力：{'/'.join(caps) or '纯对话'}｜上下文：{ctx}）")
