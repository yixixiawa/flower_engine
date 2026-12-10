"""工作流安全策略（fixplan2 Phase 9 / P9-04）：动作 → 风险等级 → 是否放行。

为什么要单独一层，而不是在工具里写 `if action == "delete": deny`
-----------------------------------------------------------------
按工具名判断风险是最常见的翻车方式：名字叫 ``update_*`` 不代表只写测试数据，
叫 ``read_*`` 也可能内部执行 ``reset saved-configuration``。本模块的规则是：

1. **先看动作声明**（``ACTION_EFFECTS``）：动作必须由开发者显式登记效果
   （read / test / write / destructive / report）；**没登记的动作一律 UNKNOWN**，
   默认拒绝——新增动作必须主动声明，不能靠名字混过去。
2. **再看实际参数**：参数里带命令（``command``/``commands``）时，逐条过
   :mod:`core.command_guard` 分级。声明为 read 但参数里放了 ``reboot``，
   取两者**较高**等级——声明不能用来洗白实际内容。
3. **等级决定出口**：
   - L0 只读 → 直接执行；
   - L1 低风险验证 → 仅当工作流显式声明 ``lab_mode``（隔离实验环境）才执行；
   - L2 写操作 → 必须携带与「动作 + 完整参数」绑定的一次性审批token；
   - L3 高危 → 拒绝，不提供任何放行入口；
   - UNKNOWN → 拒绝。

无 Qt / 无网络依赖。
"""
from __future__ import annotations

from dataclasses import dataclass

from core import command_guard
from core.workflow_types import (
    RISK_L0,
    RISK_L1,
    RISK_L2,
    RISK_L3,
    RISK_UNKNOWN,
    RISK_TEXT,
    rank,
    risky,
)

#: 效果 → 基础等级。``test`` 指「只在测试数据/隔离环境里有意义的低风险验证」。
EFFECT_RISK = {
    "read": RISK_L0,
    "report": RISK_L0,
    "test": RISK_L1,
    "write": RISK_L2,
    "destructive": RISK_L3,
    "unknown": RISK_UNKNOWN,
}

#: 动作效果登记表。**新增动作必须在这里登记**，否则 assess() 返回 UNKNOWN 被拒。
#: 登记的是「这个动作会做什么」，不是「它的名字听起来像什么」。
ACTION_EFFECTS: dict[str, dict] = {
    # —— 只读巡检（Phase 9 只开放这一类）
    "inventory": {"effect": "read", "note": "读取设备台账（本地文件）"},
    "connectivity": {"effect": "read", "note": "TCP/串口连通性探测，不下发命令"},
    "device_facts": {"effect": "read", "note": "执行 display/show 版本命令"},
    "config_collect": {"effect": "read", "note": "只读拉取 running-config 并落快照"},
    "config_diff": {"effect": "read", "note": "比较本地历史快照"},
    "topology_check": {"effect": "read", "note": "读取本地拓扑快照"},
    "report": {"effect": "report", "note": "生成本地报告文件"},
    # —— 命令执行：等级完全由命令内容决定（声明只是占位）
    "exec_command": {"effect": "unknown", "note": "串口命令，按命令内容分级",
                     "by_command": True},
    "exec_telnet_command": {"effect": "unknown", "note": "Telnet 命令，按命令内容分级",
                            "by_command": True},
    # —— 写操作（Phase 9 不调度，但登记后策略可正确拒绝/要求审批）
    "push_config": {"effect": "write", "note": "下发配置命令"},
    "save_config": {"effect": "destructive", "note": "写启动配置，影响重启后状态"},
    "reset_device": {"effect": "destructive", "note": "重启/清空配置"},
}

#: 参数里可能承载命令的键名。
COMMAND_KEYS = ("command", "commands", "cmd", "cli")

#: command_guard 等级 → 工作流风险等级。
_GUARD_RISK = {
    command_guard.ALLOW: RISK_L0,
    command_guard.CONFIRM: RISK_L2,
    command_guard.BLOCK: RISK_L3,
}


@dataclass(frozen=True)
class RiskAssessment:
    """一次动作的风险裁决依据（报告要能说清「为什么是 L2」）。"""

    action: str
    level: str
    effect: str
    declared: str
    command_level: str = ""
    reason: str = ""

    @property
    def text(self) -> str:
        return RISK_TEXT.get(self.level, self.level)

    def as_dict(self) -> dict:
        return {"action": self.action, "level": self.level, "level_text": self.text,
                "effect": self.effect, "declared": self.declared,
                "command_level": self.command_level, "reason": self.reason}


def register_effect(action: str, effect: str, note: str = "",
                    by_command: bool = False) -> None:
    """登记（或覆盖）一个动作的效果。effect 非法时抛 ValueError。

    ``by_command=True`` 表示等级不在登记表里定，而由参数中的命令决定。
    """
    name = str(action or "").strip()
    if not name:
        raise ValueError("action 不能为空")
    eff = str(effect or "").strip().lower()
    if eff not in EFFECT_RISK:
        raise ValueError(f"未知效果 {effect!r}，可选：{sorted(EFFECT_RISK)}")
    ACTION_EFFECTS[name] = {"effect": eff, "note": str(note or ""),
                             "by_command": bool(by_command)}


def _commands_in(params: dict) -> list[str]:
    out: list[str] = []
    for key in COMMAND_KEYS:
        raw = (params or {}).get(key)
        if isinstance(raw, str) and raw.strip():
            out.append(raw)
        elif isinstance(raw, (list, tuple)):
            out.extend(str(x) for x in raw if str(x or "").strip())
    return out


def _guard_level(commands: list[str]) -> tuple[str, list[dict]]:
    """逐条命令过 command_guard，返回（最高风险, 明细）。空命令返回 L0。"""
    if not commands:
        return RISK_L0, []
    level = RISK_L0
    details: list[dict] = []
    for cmd in commands:
        decision = command_guard.classify(cmd)
        part = _GUARD_RISK.get(decision["level"], RISK_UNKNOWN)
        level = risky(level, part)
        details.append({"command": cmd, "guard": decision["level"],
                        "level": part, "reason": decision.get("reason", "")})
    return level, details


def assess(action: str, params: dict | None = None) -> RiskAssessment:
    """评估一个动作的风险等级（声明 + 实际命令，取较高者）。"""
    name = str(action or "").strip()
    params = params or {}
    entry = ACTION_EFFECTS.get(name)
    if entry is None:
        return RiskAssessment(
            action=name, level=RISK_UNKNOWN, effect="unknown", declared=RISK_UNKNOWN,
            reason=f"动作 {name!r} 未登记风险效果，按未知处理并拒绝执行")

    effect = str(entry.get("effect") or "unknown")
    declared = EFFECT_RISK.get(effect, RISK_UNKNOWN)
    commands = _commands_in(params)
    cmd_level, details = _guard_level(commands)

    level = declared
    reasons = [f"动作 {name} 声明为 {effect}（{entry.get('note') or '无说明'}）"
               f"→ {RISK_TEXT.get(declared, declared)}"]
    if commands:
        reasons.append(f"参数含 {len(commands)} 条命令，按 command_guard 分级 → "
                       f"{RISK_TEXT.get(cmd_level, cmd_level)}")
        # 命令类动作（by_command）等级完全由命令决定；其它动作取「声明 vs 实际」较高者，
        # 防止「声明只读、实际带 reboot」被声明洗白。
        level = cmd_level if entry.get("by_command") else risky(level, cmd_level)
    if entry.get("by_command") and not commands:
        # 命令执行类动作但没给命令：既不能当只读放行，也不能当合法调用
        return RiskAssessment(
            action=name, level=RISK_UNKNOWN, effect=effect, declared=declared,
            command_level="", reason="命令执行类动作缺少命令参数，无法判定风险")
    return RiskAssessment(
        action=name, level=level, effect=effect, declared=declared,
        command_level=cmd_level if commands else "",
        reason="；".join(reasons) + (f"（{details[0]['reason']}）" if details else ""))


def authorize(assessment: RiskAssessment, *, lab_mode: bool = False,
              approval_ok: bool = False) -> tuple[bool, str, str]:
    """按风险等级裁决。返回 ``(是否放行, 拒绝代码, 说明)``。

    代码取值：``allowed`` / ``lab_required`` / ``approval_required`` /
    ``blocked`` / ``unknown_denied``。上层据此区分「缺审批」和「硬拒绝」。
    """
    level = assessment.level
    if level == RISK_L0:
        return True, "allowed", "L0 只读操作，直接执行"
    if level == RISK_L1:
        if lab_mode:
            return True, "allowed", "L1 低风险验证，已在隔离实验模式下运行"
        return (False, "lab_required",
                "L1 验证操作只允许在隔离实验环境执行（需 lab_mode）")
    if level == RISK_L2:
        if approval_ok:
            return True, "allowed", "L2 写操作，审批已校验通过"
        return (False, "approval_required",
                "L2 写操作必须经人工审批（审批需绑定动作与完整参数）")
    if level == RISK_L3:
        return False, "blocked", "L3 高危操作，工作流层拒绝执行"
    return False, "unknown_denied", "风险等级未知的操作默认拒绝"


__all__ = [
    "ACTION_EFFECTS", "EFFECT_RISK", "RiskAssessment", "assess", "authorize",
    "register_effect", "rank",
]
