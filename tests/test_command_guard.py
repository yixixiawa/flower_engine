"""命令安全网关 core/command_guard.py 的分级与裁决测试。

约定（三级策略，详见 core/command_guard.py 模块文档）：
    allow    只读：display / show / ping / tracert ...
    confirm  配置类 + **未匹配任何规则的命令**（保守兜底）
    block    破坏性：undo / no / shutdown / reset / save ...（confirmed=True 也硬拦）
"""
import pytest

from core import command_guard as cg
from core import confirmation


@pytest.fixture(autouse=True)
def _reset_experiment_mode():
    """实验模式是全局状态，测完必须还原，避免污染其他用例。"""
    cg.set_experiment_mode(False)
    yield
    cg.set_experiment_mode(False)


# ---------------------------------------------------------------- allow
@pytest.mark.parametrize("cmd", [
    "display current-configuration",
    "display version",
    "show version",
    "ping 127.0.0.1",
    "tracert 1.1.1.1",
    "screen-length 0 temporary",
])
def test_allow_readonly(cmd):
    assert cg.classify(cmd)["level"] == cg.ALLOW


# ---------------------------------------------------------------- confirm
@pytest.mark.parametrize("cmd", [
    "sysname SW1",
    "vlan batch 10 20",
    "interface GigabitEthernet0/0/1",
    "ospf 1 router-id 1.1.1.1",
    "完全没见过的命令",          # 未匹配任何规则 -> 保守归入 confirm
])
def test_confirm_by_default(cmd):
    assert cg.classify(cmd)["level"] == cg.CONFIRM


def test_confirm_requires_one_time_user_token(tmp_path, monkeypatch):
    monkeypatch.setattr(confirmation, "KEY_PATH", tmp_path / "confirmation.key")
    monkeypatch.setattr(confirmation, "STATE_PATH", tmp_path / "confirmation.json")
    context = {"transport": "telnet", "target": "10.0.0.1:23", "session": "s1"}
    ok, text, d = cg.check("sysname SW1", **context)
    assert not ok and d["level"] == cg.CONFIRM
    assert "__NETWORKCLAW_CONFIRM__" in text
    request = d["confirmation_request"]
    token = confirmation.approve_request(request["request_id"])
    ok, text, _ = cg.check("sysname SW1", confirmed=True,
                            confirmation_token=token, **context)
    assert ok and "已确认" in text
    ok, _, _ = cg.check("sysname SW1", confirmation_token=token, **context)
    assert not ok


def test_confirmation_token_is_bound_to_command(tmp_path, monkeypatch):
    monkeypatch.setattr(confirmation, "KEY_PATH", tmp_path / "confirmation.key")
    monkeypatch.setattr(confirmation, "STATE_PATH", tmp_path / "confirmation.json")
    context = {"transport": "serial", "target": "COM3", "session": "s1"}
    _, _, decision = cg.check("vlan 10", **context)
    token = confirmation.approve_request(
        decision["confirmation_request"]["request_id"])
    ok, _, _ = cg.check("vlan 20", confirmation_token=token, **context)
    assert not ok


def test_malformed_confirmation_token_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(confirmation, "KEY_PATH", tmp_path / "confirmation.key")
    monkeypatch.setattr(confirmation, "STATE_PATH", tmp_path / "confirmation.json")
    ok, _, decision = cg.check(
        "vlan 10", confirmation_token="not-a-token", transport="serial",
        target="COM3", session="s1")
    assert not ok and "confirmation_request" in decision


# ---------------------------------------------------------------- block
@pytest.mark.parametrize("cmd", [
    "undo vlan 2",
    "no shutdown",
    "negate 1",
    "shutdown",
    "delete flash:/vrpcfg.zip",
    "reset saved-configuration",
    "reboot",
    "save",
    "format flash:",
])
def test_block_hard_even_with_confirm(cmd):
    ok, _, d = cg.check(cmd, confirmed=True)
    assert not ok and d["level"] == cg.BLOCK


def test_undo_downgraded_to_confirm_in_experiment_mode():
    """实验模式：undo/no 降级为「需确认」——隔离拓扑里必须能清理旧配置。"""
    cg.set_experiment_mode(True)
    assert cg.classify("undo vlan 2")["level"] == cg.CONFIRM
    assert cg.classify("no shutdown")["level"] == cg.CONFIRM


# ---------------------------------------------------------------- 多命令
def test_multi_command_takes_highest_level():
    assert cg.classify("display version ; undo vlan 2")["level"] == cg.BLOCK
    assert cg.classify("display version ; sysname SW1")["level"] == cg.CONFIRM
    assert cg.classify("display version ; ping 1.1.1.1")["level"] == cg.ALLOW


def test_classify_parts_report_each_subcommand():
    d = cg.classify("display version ; sysname SW1")
    assert len(d["parts"]) == 2
    levels = {p["level"] for p in d["parts"]}
    assert levels == {cg.ALLOW, cg.CONFIRM}


def test_empty_command_is_allow():
    assert cg.classify("")["level"] == cg.ALLOW


# ---------------------------------------------------------------- 实验模式开关 fail-safe
@pytest.mark.parametrize("value,expected", [
    ("", False), ("0", False), ("false", False),
    ("False", False), ("FALSE", False), ("off", False), ("no", False),
    ("ture", False),                    # 拼写错误也必须关闭（fail-safe）
    ("  ", False),
    ("1", True), ("true", True), ("True", True), ("TRUE", True),
    ("yes", True), ("on", True), (" 1 ", True),
])
def test_env_flag_is_failsafe(monkeypatch, value, expected):
    """安全开关必须显式开启：大小写错误 / 拼错 / off/no 都不能降级 undo 硬闸。"""
    monkeypatch.setenv("NETWORKCLAW_LAB_MODE", value)
    assert cg._env_flag("NETWORKCLAW_LAB_MODE") is expected


def test_experiment_mode_false_string_keeps_undo_blocked(monkeypatch):
    """回归：`NETWORKCLAW_LAB_MODE=False` 曾经把 undo 从 block 静默降级为 confirm。"""
    monkeypatch.setenv("NETWORKCLAW_LAB_MODE", "False")
    # 用真实解析函数重设（模拟子进程启动时读环境变量）
    cg.set_experiment_mode(cg._env_flag("NETWORKCLAW_LAB_MODE"))
    assert cg.classify("undo vlan 2")["level"] == cg.BLOCK
    assert cg.classify("no shutdown")["level"] == cg.BLOCK


# ---------------------------------------------------------------- 实验模式开关 fail-safe
@pytest.mark.parametrize("value,expected", [
    ("", False), ("0", False), ("false", False),
    ("False", False), ("FALSE", False), ("off", False), ("no", False),
    ("ture", False),                    # 拼写错误也必须关闭（fail-safe）
    ("  ", False),
    ("1", True), ("true", True), ("True", True), ("TRUE", True),
    ("yes", True), ("on", True), (" 1 ", True),
])
def test_env_flag_is_failsafe(monkeypatch, value, expected):
    """安全开关必须显式开启：大小写错误 / 拼错 / off/no 都不能降级 undo 硬闸。"""
    monkeypatch.setenv("NETWORKCLAW_LAB_MODE", value)
    assert cg._env_flag("NETWORKCLAW_LAB_MODE") is expected


def test_experiment_mode_false_string_keeps_undo_blocked(monkeypatch):
    """回归：`NETWORKCLAW_LAB_MODE=False` 曾经把 undo 从 block 静默降级为 confirm。"""
    monkeypatch.setenv("NETWORKCLAW_LAB_MODE", "False")
    # 用真实解析函数重设（模拟子进程启动时读环境变量）
    cg.set_experiment_mode(cg._env_flag("NETWORKCLAW_LAB_MODE"))
    assert cg.classify("undo vlan 2")["level"] == cg.BLOCK
    assert cg.classify("no shutdown")["level"] == cg.BLOCK


# ---------------------------------------------------------------- 管道过滤必须随命令下发
def test_split_commands_keeps_output_filter():
    """`| include/exclude/begin` 是回显过滤，必须随命令下发（删掉会回显暴涨被截断）。"""
    assert cg.split_commands("display current-configuration | include ssh") == [
        "display current-configuration | include ssh"]
    assert cg.split_commands("display ip interface brief | exclude down") == [
        "display ip interface brief | exclude down"]


def test_split_commands_pipe_not_treated_as_separator():
    """管道不是命令分隔符：`display a | include x ; display b` 拆成两条，第一条带过滤。"""
    assert cg.split_commands("display a | include x ; display b") == [
        "display a | include x", "display b"]


def test_pipe_does_not_change_risk_level():
    """管道后是过滤参数，不参与风险裁决（display 仍 allow、undo 仍 block）。"""
    assert cg.classify("display current-configuration | include ssh")["level"] == cg.ALLOW
    assert cg.classify("undo vlan 2 | include x")["level"] == cg.BLOCK


# ---------------------------------------------------------------- 管道过滤必须随命令下发
def test_split_commands_keeps_output_filter():
    """`| include/exclude/begin` 是回显过滤，必须随命令下发（删掉会回显暴涨被截断）。"""
    assert cg.split_commands("display current-configuration | include ssh") == [
        "display current-configuration | include ssh"]
    assert cg.split_commands("display ip interface brief | exclude down") == [
        "display ip interface brief | exclude down"]


def test_split_commands_pipe_not_treated_as_separator():
    """管道不是命令分隔符：`display a | include x ; display b` 拆成两条，第一条带过滤。"""
    assert cg.split_commands("display a | include x ; display b") == [
        "display a | include x", "display b"]


def test_pipe_does_not_change_risk_level():
    """管道后是过滤参数，不参与风险裁决（display 仍 allow、undo 仍 block）。"""
    assert cg.classify("display current-configuration | include ssh")["level"] == cg.ALLOW
    assert cg.classify("undo vlan 2 | include x")["level"] == cg.BLOCK
