"""Phase 9：风险分级与放行裁决测试（fixplan2 §7.5 要求 5~8）。

核心断言：等级不能靠工具/动作名「自证」，必须由声明效果 + 实际参数共同决定。
"""
from __future__ import annotations

import pytest

from core import workflow_risk as wr
from core.workflow_types import RISK_L0, RISK_L1, RISK_L2, RISK_L3, RISK_UNKNOWN


@pytest.fixture(autouse=True)
def _force_normal_mode(monkeypatch):
    """实验模式会把 undo 从 L3 降级为 L2；风险评估测试必须跑在正常模式。"""
    from core import command_guard

    monkeypatch.setattr(command_guard, "_EXPERIMENT_MODE", False)


def test_l0_read_action_is_allowed():
    a = wr.assess("inventory")
    ok, code, _ = wr.authorize(a)
    assert a.level == RISK_L0
    assert ok and code == "allowed"


def test_l0_stays_l0_with_readonly_command_parameter():
    a = wr.assess("config_collect", {"command": "display current-configuration"})
    assert a.level == RISK_L0


def test_l1_requires_lab_mode():
    wr.register_effect("probe_port", "test", "隔离环境端口探测")
    try:
        a = wr.assess("probe_port")
        assert a.level == RISK_L1
        ok, code, _ = wr.authorize(a)
        assert not ok and code == "lab_required"
        ok, code, _ = wr.authorize(a, lab_mode=True)
        assert ok and code == "allowed"
    finally:
        wr.ACTION_EFFECTS.pop("probe_port", None)


def test_l2_requires_approval_even_if_approver_missing():
    a = wr.assess("push_config")
    ok, code, _ = wr.authorize(a)
    assert a.level == RISK_L2
    assert not ok and code == "approval_required"
    ok, code, _ = wr.authorize(a, approval_ok=True)
    assert ok and code == "allowed"


def test_l3_denied_even_with_approval():
    a = wr.assess("save_config")
    assert a.level == RISK_L3
    ok, code, _ = wr.authorize(a, approval_ok=True, lab_mode=True)
    assert not ok and code == "blocked"


def test_unknown_action_denied_by_default():
    a = wr.assess("delete_everything")
    assert a.level == RISK_UNKNOWN
    ok, code, _ = wr.authorize(a, approval_ok=True, lab_mode=True)
    assert not ok and code == "unknown_denied"


def test_declared_read_cannot_whitewash_destructive_command():
    """声明只读但参数里带 reboot：取较高等级，不能被声明洗白。"""
    a = wr.assess("inventory", {"command": "reboot"})
    assert a.level == RISK_L3
    assert "command_guard" in a.reason


def test_command_actions_grade_by_content():
    assert wr.assess("exec_command", {"command": "display version"}).level == RISK_L0
    assert wr.assess("exec_command", {"command": "sysname SW1"}).level == RISK_L2
    assert wr.assess("exec_command", {"command": "undo vlan 10"}).level == RISK_L3
    assert wr.assess("exec_command", {"commands": ["display cpu-usage"]}).level == RISK_L0


def test_command_action_without_command_is_unknown():
    a = wr.assess("exec_telnet_command", {})
    assert a.level == RISK_UNKNOWN


def test_register_effect_rejects_unknown_effect():
    with pytest.raises(ValueError):
        wr.register_effect("x", "root")


def test_risky_ordering_puts_unknown_last():
    assert wr.rank(RISK_UNKNOWN) > wr.rank(RISK_L3)
    assert wr.risky(RISK_L0, RISK_L2) == RISK_L2
