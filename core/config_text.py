"""配置文本层：标准化副本、内容哈希、敏感信息脱敏（fixplan2 Phase 8 / P8-03、P8-05）。

三条硬约束
----------
1. **只产出副本**：本模块所有函数都不写盘，也不修改入参（字符串不可变）；
   原始配置由 ``config_snapshot.ConfigRepository`` 原样保存，标准化结果只用于
   比较与展示。任何「想省空间只存标准化后的文本」的做法都会破坏审计追溯。
2. **动态字段不算变化**：设备每次 ``display current-configuration`` 都会回显
   ``!Last configuration was updated at ...`` 一类时间戳。不剔除它们，
   同一份配置采集两次就会「有差异」，Diff 直接失去意义。
3. **脱敏只发生在展示层**：磁盘上的快照保留真实值（审计需要），
   GUI / 报告 / Diff 输出一律走 :func:`mask_secrets`。

为什么标准化不放在 Diff 里
--------------------------
P8-03 要求「提供标准化副本用于比较」，说明标准化是文本层的公共能力：
Diff 要比、审计要看、导出报告要脱敏。放进 Diff 会导致审计模块自己再实现一遍，
两份规则迟早漂移，出现「Diff 说没变、审计说变了」的自相矛盾。
"""
from __future__ import annotations

import hashlib
import re

# ---------------------------------------------------------------- 动态字段

#: 采集噪声：每次登录都会变化、与配置语义无关的行。
#: 只匹配「整行是注释/时间戳/提示符」的形态，不做模糊包含判断——宁可漏剔一行，
#: 也不能把真实配置（例如含 updated 字样的 ACL 描述）当成噪声删掉。
_VOLATILE_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"(?i)^\s*!?\s*last configuration (?:was )?(?:updated|saved|changed)"),
    re.compile(r"(?i)^\s*!\s*last configuration change"),
    re.compile(r"(?i)^\s*!?\s*nvram config last updated"),
    re.compile(r"(?i)^\s*!?\s*configuration last modified"),
    re.compile(r"(?i)^\s*!?\s*no configuration change since last restart"),
    re.compile(r"(?i)^\s*!?\s*sysname modified at"),
    re.compile(r"(?i)^\s*!?\s*time:\s*\d"),
    re.compile(r"(?i)^\s*building configuration\.*$"),
    re.compile(r"(?i)^\s*current configuration\s*:\s*\d+\s*bytes\s*$"),
    re.compile(r"(?i)^\s*!?\s*(?:system )?uptime is\b"),
    re.compile(r"^\s*<[\w\-.]+>\s*$"),          # 残留设备提示符
    re.compile(r"^\s*\[[\w\-.~]+\]\s*$"),       # 残留设备提示符（华为 [] 形态）
)

#: 敏感字段：分组 1 是保留的前缀（命令与算法关键字），分组 2 是要抹掉的值。
_SECRET_PATTERNS: tuple[re.Pattern, ...] = (
    re.compile(r"(?i)^(\s*(?:password|passwd)\s+(?:simple|cipher|irreversible-cipher)\s+)(\S+)"),
    re.compile(r"(?i)^(\s*local-user\s+\S+\s+password\s+"
               r"(?:simple|cipher|irreversible-cipher)\s+)(\S+)"),
    re.compile(r"(?i)^(\s*enable\s+(?:password|secret)\s+(?:\d+\s+)?)(\S+)"),
    re.compile(r"(?i)^(\s*username\s+\S+\s+(?:password|secret)\s+(?:\d+\s+)?)(\S+)"),
    re.compile(r"(?i)^(\s*snmp-agent\s+community\s+(?:read|write)\s+"
               r"(?:cipher\s+|simple\s+)?)(\S+)"),
    re.compile(r"(?i)^(\s*snmp-server\s+community\s+)(\S+)"),
    re.compile(r"(?i)^(\s*(?:radius-server|hwtacacs-server)\s+shared-key\s+"
               r"(?:cipher|simple)?\s*)(\S+)"),
    re.compile(r"(?i)^(\s*(?:key-string|pre-shared-key|pass-phrase)\s+)(\S+)"),
    re.compile(r"(?i)^(\s*set\s+authentication\s+\S+\s+key\s+)(\S+)"),
    re.compile(r"(?i)^(\s*set\s+authentication\s+password\s+(?:simple|cipher)\s+)(\S+)"),
)

#: 抹掉后留下的占位符长度固定，避免「值长度」本身成为侧信道
MASK = "******"


def is_volatile(line: str) -> bool:
    """这一行是否属于采集噪声（时间戳 / 提示符 / banner 尾巴）。"""
    text = str(line or "")
    if not text.strip():
        return False
    return any(p.search(text) for p in _VOLATILE_PATTERNS)


def _normalize_lines(text: str) -> tuple[list[str], int]:
    """返回 ``(标准化行列表, 被剔除的噪声行数)``。"""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    noise = 0
    for line in raw.split("\n"):
        # 行尾空格/制表符没有任何语义，先去掉再判断
        stripped = line.rstrip(" \t\f\v")
        if not stripped.strip():
            if out and out[-1] == "":
                continue          # 连续空行压成一行
            out.append("")
            continue
        if is_volatile(stripped):
            noise += 1
            continue
        out.append(stripped)
    # 去掉首尾空行（设备回显常在末尾多留一行）
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return out, noise


def normalize(text: str) -> str:
    """返回标准化副本（统一换行 / 去行尾空白 / 剔除动态字段）。

    原始文本不受影响——调用方要审计时必须继续持有 raw。
    """
    lines, _ = _normalize_lines(text)
    return "\n".join(lines)


def normalized_lines(text: str) -> list[str]:
    """标准化后的行列表（Diff 引擎按行比较，避免反复 split）。"""
    lines, _ = _normalize_lines(text)
    return lines


def normalize_stats(text: str) -> dict:
    """标准化统计：``{"lines": 有效行数, "noise": 剔除行数, "chars": 字符数}``。"""
    lines, noise = _normalize_lines(text)
    return {"lines": len(lines), "noise": noise, "chars": len("\n".join(lines))}


def raw_hash(text: str) -> str:
    """原始内容哈希：字节级一致才算相同（用于证明「存的就是拿到的」）。"""
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def config_hash(text: str) -> str:
    """标准化内容哈希：等价配置得到同一哈希（用于「是否真的变了」的判断）。"""
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 脱敏

def mask_line(line: str) -> str:
    """抹掉一行里的敏感值，保留命令与算法关键字。"""
    text = str(line or "")
    if not text:
        return text
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda m: m.group(1) + MASK, text)
    return text


def mask_secrets(text: str) -> str:
    """对整个配置/报告脱敏（逐行处理，保留缩进与层级关系）。"""
    raw = str(text or "")
    if not raw:
        return raw
    return "\n".join(mask_line(line) for line in raw.replace("\r\n", "\n").split("\n"))


def has_secret(line: str) -> bool:
    """这一行是否含敏感值（脱敏前判断，供审计模块标注证据）。"""
    text = str(line or "")
    return any(p.search(text) for p in _SECRET_PATTERNS)
