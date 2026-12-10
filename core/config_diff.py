"""配置 Diff 引擎（fixplan2 Phase 8 / P8-04）。

要解决的问题
------------
设备配置里有一堆「每次采集都不一样、但业务上没变化」的行：时间戳注释、
提示符残留、banner 尾巴。直接拿原始文本做 diff，同一份配置采集两次也会出现
一屏差异，运维人员很快就不看了。所以：

1. 两边都先走 ``config_text.normalize``（P8-03 的标准化副本）；
2. 只有标准化后仍不同才算真实变化；
3. 脱敏在输出阶段做——差异要能被看到，密码值不能被看到。

差异分类
--------
``added`` / ``removed`` / ``changed`` 三类分开给：GUI 可以分别上色，
报告可以直接引用条数。``hunks`` 保留带行号的分组上下文，供人读。
"""
from __future__ import annotations

import difflib

from core import config_text


def _brief(meta: dict | None) -> dict:
    meta = meta or {}
    return {
        "snapshot_id": str(meta.get("snapshot_id") or ""),
        "collected_at": str(meta.get("collected_at") or ""),
        "kind": str(meta.get("kind") or ""),
        "config_hash": str(meta.get("config_hash") or ""),
        "source": str(meta.get("source") or ""),
        "trigger": str(meta.get("trigger") or ""),
        "session_id": str(meta.get("session_id") or ""),
        "workspace_id": str(meta.get("workspace_id") or ""),
        "device_id": str(meta.get("device_id") or ""),
        "operator": str(meta.get("operator") or ""),
    }


def _version_line(snapshot: dict) -> str:
    meta = snapshot.get("metadata") or {}
    text = str(meta.get("version") or "").strip()
    if not text:
        return ""
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    return first[:160]


def _mask(line: str, mask: bool) -> str:
    return config_text.mask_line(line) if mask else line


def diff_snapshots(old: dict, new: dict, *, context: int = 3,
                   mask: bool = True) -> dict:
    """比较两份快照，返回结构化差异。

    Args:
        old: 基线快照（含 ``content``）
        new: 目标快照（含 ``content``）
        context: 每个差异块上下保留的行数
        mask: 输出是否脱敏（磁盘数据不受影响）

    Returns:
        ``{ok, identical, from, to, counts, added, removed, changed,
        hunks, version, note}``
    """
    old_lines = config_text.normalized_lines(str(old.get("content") or ""))
    new_lines = config_text.normalized_lines(str(new.get("content") or ""))
    old_stats = config_text.normalize_stats(str(old.get("content") or ""))
    new_stats = config_text.normalize_stats(str(new.get("content") or ""))

    old_ver, new_ver = _version_line(old), _version_line(new)
    result = {
        "ok": True,
        "identical": old_lines == new_lines,
        "from": _brief(old),
        "to": _brief(new),
        "counts": {"added": 0, "removed": 0, "changed": 0,
                   "noise_ignored": old_stats["noise"] + new_stats["noise"]},
        "added": [],
        "removed": [],
        "changed": [],
        "hunks": [],
        "version": {"changed": old_ver != new_ver,
                    "before": old_ver, "after": new_ver},
        "note": "",
    }
    if result["identical"]:
        noise = result["counts"]["noise_ignored"]
        result["note"] = ("配置无实质变化"
                          + (f"（已忽略 {noise} 行动态字段/空行噪声）" if noise else ""))
        return result

    matcher = difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False)
    added: list[str] = []
    removed: list[str] = []
    changed: list[dict] = []

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "insert":
            added.extend(new_lines[j1:j2])
        elif tag == "delete":
            removed.extend(old_lines[i1:i2])
        elif tag == "replace":
            pairs = min(i2 - i1, j2 - j1)
            for k in range(pairs):
                changed.append({"before": old_lines[i1 + k],
                                "after": new_lines[j1 + k]})
            # 长度不等时，多出来的部分按新增/删除处理，不能丢
            if i2 - i1 > pairs:
                removed.extend(old_lines[i1 + pairs:i2])
            if j2 - j1 > pairs:
                added.extend(new_lines[j1 + pairs:j2])

    hunks: list[dict] = []
    for group in matcher.get_grouped_opcodes(max(0, int(context))):
        first, last = group[0], group[-1]
        lines: list[dict] = []
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for off, text in enumerate(old_lines[i1:i2]):
                    lines.append({"type": " ", "old": i1 + off + 1,
                                  "new": j1 + off + 1, "text": _mask(text, mask)})
                continue
            if tag in ("replace", "delete"):
                for off, text in enumerate(old_lines[i1:i2]):
                    lines.append({"type": "-", "old": i1 + off + 1, "new": "",
                                  "text": _mask(text, mask)})
            if tag in ("replace", "insert"):
                for off, text in enumerate(new_lines[j1:j2]):
                    lines.append({"type": "+", "old": "", "new": j1 + off + 1,
                                  "text": _mask(text, mask)})
        hunks.append({
            "old_start": first[1] + 1, "old_end": last[2],
            "new_start": first[3] + 1, "new_end": last[4],
            "lines": lines,
        })

    result["counts"].update(added=len(added), removed=len(removed),
                            changed=len(changed))
    result["added"] = [_mask(x, mask) for x in added]
    result["removed"] = [_mask(x, mask) for x in removed]
    result["changed"] = [{"before": _mask(c["before"], mask),
                          "after": _mask(c["after"], mask)} for c in changed]
    result["hunks"] = hunks
    parts = []
    if result["counts"]["changed"]:
        parts.append(f"修改 {result['counts']['changed']} 处")
    if result["counts"]["added"]:
        parts.append(f"新增 {result['counts']['added']} 行")
    if result["counts"]["removed"]:
        parts.append(f"删除 {result['counts']['removed']} 行")
    note = "；".join(parts) or "存在差异"
    if result["version"]["changed"]:
        note += "；设备版本/型号发生变化"
    result["note"] = note
    return result


def render_text(diff: dict, *, title: str = "") -> str:
    """把结构化差异渲染成可读文本（GUI / 报告共用，已脱敏）。"""
    if not diff:
        return "（无差异数据）"
    head = [title or f"{diff['from'].get('collected_at', '')} → "
                      f"{diff['to'].get('collected_at', '')}"]
    head.append(f"摘要：{diff.get('note') or ''}")
    if diff.get("identical"):
        return "\n".join(head)
    for hunk in diff.get("hunks") or []:
        head.append("")
        head.append(f"@@ -{hunk['old_start']},{hunk['old_end']} "
                    f"+{hunk['new_start']},{hunk['new_end']} @@")
        for line in hunk["lines"]:
            mark = line["type"]
            head.append(f"{mark}{line['text']}")
    return "\n".join(head)


def summarize_config(snapshot: dict) -> dict:
    """配置摘要：行数与常见对象数量（用于列表页快速判断规模）。"""
    lines = config_text.normalized_lines(str(snapshot.get("content") or ""))
    counts = {"lines": len(lines), "interfaces": 0, "vlans": 0, "acls": 0,
              "routes": 0, "users": 0, "management": 0}
    for line in lines:
        low = line.strip().lower()
        if low.startswith("interface "):
            counts["interfaces"] += 1
        elif low.startswith("vlan ") or low.startswith("vlan batch"):
            counts["vlans"] += 1
        elif low.startswith("acl ") or low.startswith("acl name"):
            counts["acls"] += 1
        elif low.startswith(("ip route-static", "ip route ", "route-static",
                             "ipv6 route-static")):
            counts["routes"] += 1
        elif low.startswith(("local-user", "username ")):
            counts["users"] += 1
        elif low.startswith(("user-interface", "line vty", "snmp-agent",
                             "snmp-server", "ssh server", "stelnet server")):
            counts["management"] += 1
    return counts
