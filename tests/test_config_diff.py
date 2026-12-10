"""Phase 8 文本层 / Diff / 审计的离线测试（不碰设备、不碰磁盘）。

覆盖 fixplan2 §6.4 的第 2、3、6 项：
相同配置不产生虚假变化、Diff 识别新增/删除/修改、敏感信息脱敏。
"""
from __future__ import annotations

from core import config_audit, config_diff, config_text

BASE = """#
sysname SW1
#
vlan batch 10 20
#
interface GigabitEthernet0/0/1
 port link-type trunk
 port trunk allow-pass vlan 10 20
#
user-interface vty 0 4
 authentication-mode aaa
#
return
"""


# ---------------------------------------------------------------- 标准化
def test_normalize_strips_whitespace_and_line_endings():
    raw = "sysname SW1   \r\nvlan 10\t\r\n"
    assert config_text.normalize(raw) == "sysname SW1\nvlan 10"


def test_normalize_drops_volatile_timestamp_lines():
    raw = ("!Last configuration was updated at 2026-12-11 01:00:00+08:00\n"
           "sysname SW1\n"
           "!Last configuration was saved at 2026-12-11 01:00:01+08:00\n")
    stats = config_text.normalize_stats(raw)
    assert stats["noise"] == 2
    assert config_text.normalize(raw) == "sysname SW1"


def test_normalize_keeps_real_config_that_mentions_time():
    """含 updated/time 字样的真实配置不能被当噪声删掉。"""
    raw = "acl name TIME_ACL 3999\n rule 5 permit\n"
    # normalize 只去掉末尾空行，不删这两行真实配置
    assert config_text.normalize(raw) == raw.rstrip("\n")
    assert "TIME_ACL" in config_text.normalize(raw)


def test_normalize_does_not_mutate_original_and_hash_ignores_noise():
    a = "!Last configuration was updated at 2026-12-11 01:00:00\nsysname SW1\n"
    b = "!Last configuration was updated at 2026-12-11 09:99:00\nsysname SW1\n"
    assert a.endswith("\n")
    assert config_text.config_hash(a) == config_text.config_hash(b)
    assert config_text.raw_hash(a) != config_text.raw_hash(b)


def test_normalized_lines_exposed_for_diff():
    assert config_text.normalized_lines("a  \nb\n\n\n") == ["a", "b"]


# ---------------------------------------------------------------- 脱敏
def test_mask_secrets_covers_common_secret_lines():
    cases = [
        "password simple Huawei@123",
        "local-user admin password cipher ABCDEF",
        "enable secret 5 $1$abcd",
        "snmp-agent community read cipher Public123",
        "snmp-server community private RO",
        "set authentication password cipher XYZ789",
        "radius-server shared-key cipher RadiusKey",
    ]
    for line in cases:
        masked = config_text.mask_line(line)
        assert config_text.MASK in masked, line
        for secret in ("Huawei@123", "ABCDEF", "$1$abcd", "Public123",
                       "private", "XYZ789", "RadiusKey"):
            assert secret not in masked, (line, masked)


def test_mask_secrets_keeps_structure_and_is_idempotent():
    text = "user-interface vty 0 4\n set authentication password cipher ABC123\n"
    once = config_text.mask_secrets(text)
    assert "user-interface vty 0 4" in once
    assert config_text.mask_secrets(once) == once


def test_has_secret_marks_only_secret_lines():
    assert config_text.has_secret("password simple 123")
    assert not config_text.has_secret("port link-type trunk")


# ---------------------------------------------------------------- Diff
def test_identical_config_with_new_timestamp_is_not_a_change():
    old = {"content": BASE.replace("sysname SW1", "sysname SW1"),
           "collected_at": "t1"}
    new = {"content": ("!Last configuration was updated at 2026-12-11 09:00:00\n"
                       + BASE), "collected_at": "t2"}
    diff = config_diff.diff_snapshots(old, new)
    assert diff["identical"] is True
    assert diff["counts"]["added"] == diff["counts"]["removed"] == 0
    assert diff["counts"]["changed"] == 0
    assert "无实质变化" in diff["note"]


def test_diff_detects_added_removed_and_changed():
    old = {"content": "vlan 10\nvlan 20\nsysname OLD\n"}
    new = {"content": "vlan 10\nvlan 30\nsysname NEW\nstp mode rstp\n"}
    diff = config_diff.diff_snapshots(old, new)
    assert diff["identical"] is False
    assert diff["counts"]["added"] == 1          # stp mode rstp
    assert diff["counts"]["removed"] == 0
    assert diff["counts"]["changed"] == 2        # sysname + vlan 20→30
    assert "stp mode rstp" in diff["added"]
    assert {"before": "sysname OLD", "after": "sysname NEW"} in diff["changed"]


def test_diff_masks_secret_values_in_output():
    old = {"content": "password simple AAAA1111\n"}
    new = {"content": "password simple BBBB2222\n"}
    diff = config_diff.diff_snapshots(old, new)
    text = config_diff.render_text(diff)
    assert "AAAA1111" not in text and "BBBB2222" not in text
    assert config_text.MASK in text


def test_diff_reports_version_change():
    old = {"content": "sysname SW1\n", "platform": "S5700",
           "metadata": {"version": "VRP V200R019C10"}}
    new = {"content": "sysname SW1\n", "platform": "S5735",
           "metadata": {"version": "VRP V200R021C00"}}
    diff = config_diff.diff_snapshots(old, new)
    assert diff["version"]["changed"] is True
    assert "V200R021C00" in diff["version"]["after"]


def test_diff_hunks_carry_line_numbers():
    old = {"content": "a\nb\nc\n"}
    new = {"content": "a\nB\nc\n"}
    diff = config_diff.diff_snapshots(old, new)
    assert diff["hunks"], "应至少产生一个 hunk"
    hunk = diff["hunks"][0]
    marks = [ln["type"] for ln in hunk["lines"]]
    assert "-" in marks and "+" in marks
    assert hunk["old_start"] >= 1 and hunk["new_start"] >= 1


def test_summarize_config_counts_objects():
    summary = config_diff.summarize_config({"content": BASE})
    assert summary["lines"] > 0
    assert summary["interfaces"] == 1
    assert summary["vlans"] == 1


# ---------------------------------------------------------------- 审计
def test_scan_text_flags_risky_config_and_masks_evidence():
    text = ("telnet server enable\n"
            "password simple Huawei@123\n"
            "snmp-agent sys-info version v2c\n"
            "stp disable\n")
    findings = config_audit.scan_text(text, vendor="huawei")
    ids = {f["id"] for f in findings}
    assert {"CFG-TELNET-ENABLED", "CFG-WEAK-PASSWORD",
            "CFG-SNMP-V1V2", "CFG-STP-DISABLED"} <= ids
    assert findings[0]["severity"] == "high"          # 高危排在最前
    joined = "\n".join("\n".join(f["evidence"]) for f in findings)
    assert "Huawei@123" not in joined
    assert config_text.MASK in joined


def test_scan_text_clean_config_has_no_findings():
    text = ("stelnet server enable\n"
            "aaa\n"
            " local-user admin password irreversible-cipher SECRET\n"
            "user-interface vty 0 4\n"
            " protocol inbound ssh\n")
    findings = config_audit.scan_text(text)
    assert [f for f in findings if f["severity"] == "high"] == []


def test_audit_diff_classifies_changes_by_category():
    old = {"content": "vlan 10\nacl 3000\n rule 5 permit\n"}
    new = {"content": "vlan 10 20\nacl 3000\n rule 5 deny\n"
                       "ip route-static 0.0.0.0 0 192.168.1.1\n"}
    diff = config_diff.diff_snapshots(old, new)
    result = config_audit.audit_diff(diff, new_content=new["content"])
    assert result["changes"]["vlan"]["changed"] >= 1
    assert result["changes"]["acl"]["changed"] >= 1
    assert result["changes"]["routing"]["added"] >= 1
    assert "本次变更涉及" in result["summary"]


def test_audit_diff_summary_reports_findings():
    new = {"content": "telnet server enable\n"}
    diff = config_diff.diff_snapshots({"content": ""}, new)
    result = config_audit.audit_diff(diff, new_content=new["content"])
    assert result["findings"]
    assert "风险" in result["summary"]
    assert "telnet server enable" in config_audit.render_text(result)
