"""配置安全审计（fixplan2 Phase 8 / P8-05）。

两条审计线
----------
1. **静态风险**：对目标版本的配置正文做规则匹配（弱口令、明文管理协议、
   管理面过度开放、public 团体名、STP 关闭等）。
2. **变更分类**：对 Diff 结果按 ACL / VLAN / 路由 / 管理访问 / 接口分类，
   回答「这次变更动了哪一类东西」——运维最关心的不是改了几行，而是改了哪块。

脱敏
----
所有输出（``evidence`` / ``samples``）都过 ``config_text.mask_line``。
磁盘上的快照保留真实值，风险项里只留 ``******``：
既能让审计人员看到「这里有一处明文口令」，又不会把口令复制进聊天记录/报告。
"""
from __future__ import annotations

import re

from core import config_text

#: 规则表：pattern 命中即报。severity 只分 high / medium / low 三级。
#: 每条都写清 advice——只报「有问题」不给修复方向，运维还得自己查手册。
_CHECKS: tuple[dict, ...] = (
    {
        "id": "CFG-WEAK-PASSWORD", "category": "凭据", "severity": "high",
        "title": "存在弱口令 / 明文口令配置",
        "pattern": r"(?im)^\s*(?:password\s+simple\b|"
                   r"local-user\s+\S+\s+password\s+simple\b|"
                   r"enable\s+password\s+\S+)",
        "advice": "改用 irreversible-cipher / enable secret，并定期轮换口令；"
                  "不要在配置里保留明文口令。",
    },
    {
        "id": "CFG-TELNET-ENABLED", "category": "管理协议", "severity": "high",
        "title": "启用了明文 Telnet 管理",
        "pattern": r"(?im)^\s*(?:telnet\s+server\s+enable|"
                   r"protocol\s+inbound\s+(?:all|telnet)\b)",
        "advice": "关闭 Telnet，改用 SSH（stelnet server enable / transport input ssh），"
                  "并在 VTY 上限制源地址。",
    },
    {
        "id": "CFG-PUBLIC-COMMUNITY", "category": "管理协议", "severity": "high",
        "title": "SNMP 团体名为 public/private",
        "pattern": r"(?im)^\s*(?:snmp-agent\s+community\s+(?:read|write)\s+"
                   r"(?:cipher\s+)?(?:public|private)\b|"
                   r"snmp-server\s+community\s+(?:public|private)\b)",
        "advice": "改用 SNMPv3（认证+加密），至少把团体名换成高强度随机串并绑定 ACL。",
    },
    {
        "id": "CFG-SNMP-V1V2", "category": "管理协议", "severity": "medium",
        "title": "SNMP 使用 v1/v2c（无认证加密）",
        "pattern": r"(?im)^\s*(?:snmp-agent\s+sys-info\s+version\s+(?:v1|v2c)\b|"
                   r"snmp-server\s+(?:host|community)\b)",
        "advice": "升级到 SNMPv3，配置认证与加密参数；旧版本仅保留只读并限制来源。",
    },
    {
        "id": "CFG-HTTP-PLAIN", "category": "管理协议", "severity": "medium",
        "title": "开启了明文 HTTP 管理",
        "pattern": r"(?im)^\s*(?:http\s+server\s+enable|ip\s+http\s+server)\s*$",
        "advice": "关闭 HTTP，仅保留 HTTPS（http secure-server enable / ip http secure-server）。",
    },
    {
        "id": "CFG-STP-DISABLED", "category": "二层", "severity": "medium",
        "title": "生成树被关闭",
        "pattern": r"(?im)^\s*(?:stp\s+disable|no\s+spanning-tree)\b",
        "advice": "开启 STP/RSTP/MSTP，避免环路导致广播风暴。",
    },
    {
        "id": "CFG-TRUNK-ALL-VLAN", "category": "二层", "severity": "low",
        "title": "Trunk 允许全部 VLAN 通过",
        "pattern": r"(?im)^\s*(?:port\s+trunk\s+allow-pass\s+vlan\s+(?:all|1\s+to\s+4094)|"
                   r"switchport\s+trunk\s+allowed\s+vlan\s+(?:all|1-4094))\b",
        "advice": "按业务最小化放行 VLAN，避免无关广播域扩散。",
    },
    {
        "id": "CFG-SECRET-IN-CONFIG", "category": "敏感信息", "severity": "medium",
        "title": "配置中保存了加密/明文凭据",
        "pattern": r"(?im)^\s*(?:snmp-agent\s+community\s+\S+\s+(?:cipher|simple)\b|"
                   r"radius-server\s+shared-key\b|"
                   r"local-user\s+\S+\s+password\s+(?:cipher|irreversible-cipher)\b|"
                   r"enable\s+secret\b)",
        "advice": "确认凭据采用不可逆加密；导出/分享配置前必须脱敏，"
                  "并定期轮换共享密钥。",
    },
)

#: Diff 行分类：顺序有意义（先判更具体的类别）
_CATEGORY_RULES: tuple[tuple[str, re.Pattern], ...] = (
    ("acl", re.compile(r"(?i)^\s*(?:acl\s|acl\s+name|rule\s+\d+|access-list\s|"
                       r"traffic-filter\b|packet-filter\b|traffic-policy\b)")),
    ("vlan", re.compile(r"(?i)^\s*(?:vlan\s+\d+|vlan\s+batch\b|"
                        r"port\s+(?:default|trunk|hybrid|access)\s+vlan\b|"
                        r"port\s+(?:trunk|hybrid)\s+allow-pass\s+vlan\b|"
                        r"switchport\s+(?:access|trunk|voice)\s+vlan\b|"
                        r"switchport\s+trunk\s+allowed\s+vlan\b|"
                        r"port\s+link-type\b|port\s+hybrid\s+vlan\b)")),
    ("routing", re.compile(r"(?i)^\s*(?:ip\s+route-static\b|ipv6\s+route-static\b|"
                           r"ip\s+route\b|route-static\b|ospf\b|isis\b|bgp\b|rip\b|"
                           r"router\s+\w+|import-route\b|network\s+\d)")),
    ("management", re.compile(r"(?i)^\s*(?:user-interface\b|line\s+vty\b|aaa\b|"
                              r"local-user\b|snmp\w*\b|stelnet\b|ssh\b|telnet\b|"
                              r"radius-server\b|hwtacacs\b|ntp-service\b|"
                              r"set\s+authentication\b|password\b|enable\s+secret\b)")),
    ("interface", re.compile(r"(?i)^\s*interface\s+\S+")),
)

_SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2}

CATEGORY_LABELS = {
    "acl": "ACL / 流量策略",
    "vlan": "VLAN / 二层端口",
    "routing": "路由协议 / 静态路由",
    "management": "管理访问 / AAA / SNMP",
    "interface": "接口基础配置",
    "other": "其他配置",
}


def classify_line(line: str) -> str:
    """把一行配置归到 ACL / VLAN / 路由 / 管理 / 接口 / 其他。"""
    text = str(line or "")
    if not text.strip():
        return "other"
    for name, pattern in _CATEGORY_RULES:
        if pattern.search(text):
            return name
    return "other"


def scan_text(text: str, *, vendor: str = "", limit: int = 50) -> list[dict]:
    """对配置正文做静态风险扫描，返回脱敏后的发现列表（高危在前）。"""
    raw = str(text or "")
    findings: list[dict] = []
    if not raw.strip():
        return findings
    lines = raw.replace("\r\n", "\n").split("\n")
    for rule in _CHECKS:
        pattern = re.compile(rule["pattern"])
        hits = [ln for ln in lines if pattern.search(ln)]
        if not hits:
            continue
        findings.append({
            "id": rule["id"],
            "category": rule["category"],
            "severity": rule["severity"],
            "title": rule["title"],
            "advice": rule["advice"],
            "vendor": str(vendor or ""),
            "evidence": [config_text.mask_line(ln.strip()) for ln in hits[:2]],
            "hit_count": len(hits),
        })
    findings.sort(key=lambda f: (_SEVERITY_RANK.get(f["severity"], 3), f["id"]))
    return findings[:max(1, int(limit))]


def audit_diff(diff: dict, *, new_content: str = "", vendor: str = "") -> dict:
    """审计一次变更：变更分类 + 目标版本静态风险。

    Args:
        diff: :func:`core.config_diff.diff_snapshots` 的返回值（已脱敏）
        new_content: 目标版本原始配置（用于静态扫描；脱敏在输出阶段做）
        vendor: 厂商（只作记录，规则本身跨厂商）
    """
    changes: dict[str, dict] = {}
    for kind in ("changed", "added", "removed"):
        for item in diff.get(kind) or []:
            line = item if isinstance(item, str) else item.get("after", "")
            category = classify_line(line)
            bucket = changes.setdefault(category, {"changed": 0, "added": 0,
                                                   "removed": 0, "samples": []})
            bucket[kind] += 1
            if len(bucket["samples"]) < 5 and str(line).strip():
                bucket["samples"].append(config_text.mask_line(str(line).strip()))

    findings = scan_text(new_content, vendor=vendor)
    total = sum(b["changed"] + b["added"] + b["removed"] for b in changes.values())
    labels = [f"{CATEGORY_LABELS.get(k, k)} {v['changed'] + v['added'] + v['removed']} 行"
              for k, v in sorted(changes.items(),
                                 key=lambda kv: -(kv[1]["changed"] + kv[1]["added"]
                                                  + kv[1]["removed"])) if
              v["changed"] + v["added"] + v["removed"]]
    summary = (f"本次变更涉及 {total} 行：" + "、".join(labels)) if total else "本次变更无配置行差异"
    if findings:
        high = sum(1 for f in findings if f["severity"] == "high")
        summary += f"；目标版本存在 {len(findings)} 项风险（高危 {high}）"
    return {"changes": changes, "findings": findings, "summary": summary,
            "version": diff.get("version") or {}}


def render_text(result: dict) -> str:
    """审计结果 → 可读文本（GUI / 报告共用）。"""
    if not result:
        return "（无审计数据）"
    lines = [f"变更概况：{result.get('summary') or ''}"]
    version = result.get("version") or {}
    if version.get("changed"):
        lines.append(f"设备版本：{version.get('before') or '未知'} → "
                     f"{version.get('after') or '未知'}")
    for category, bucket in (result.get("changes") or {}).items():
        total = bucket["changed"] + bucket["added"] + bucket["removed"]
        if not total:
            continue
        lines.append("")
        lines.append(f"［{CATEGORY_LABELS.get(category, category)}］"
                     f"修改 {bucket['changed']} · 新增 {bucket['added']} · "
                     f"删除 {bucket['removed']}")
        for sample in bucket.get("samples") or []:
            lines.append(f"  {sample}")
    findings = result.get("findings") or []
    if findings:
        lines.append("")
        lines.append("风险项：")
        for f in findings:
            lines.append(f"［{f['severity']}］{f['id']}｜{f['title']}")
            for ev in f.get("evidence") or []:
                lines.append(f"  证据：{ev}")
            lines.append(f"  建议：{f['advice']}")
    return "\n".join(lines)
