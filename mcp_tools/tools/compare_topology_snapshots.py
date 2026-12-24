"""MCP 工具 compare_topology_snapshots：变更前后拓扑对比。

第一次调用会建立基线（没有「变更前」可比），之后每次比较当前快照与上一份归档，
并从设备/链路/端口/VLAN/网段五个维度给差异——不是一句「有变化」。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 5000


def compare_topology_snapshots(session: str = "") -> str:
    """比较当前拓扑快照与本会话上一份归档快照的差异。

    只读。首次调用会记录基线；之后每次有变化都会归档当前快照，
    避免「改了两次只看到最后一次」。
    归档在会话目录内，删除会话即清理，不影响其它会话。

    Args:
        session: 会话标识（由客户端可信注入）
    """
    if err := _bootstrap.require_session(session, "比较拓扑快照"):
        return err

    from core import topology_change

    result = topology_change.compare(session=str(session or ""))
    text = topology_change.summarize(result)
    if result.get("ok") and result.get("changed"):
        details: list[str] = []
        for item in (result.get("devices") or {}).get("removed", [])[:5]:
            details.append(f"删除设备 {item['name']}（{item['id']}）")
        for item in (result.get("links") or {}).get("removed", [])[:5]:
            details.append("删除链路 " + "—".join(item["pair"]))
        for item in (result.get("links") or {}).get("interface_changed", [])[:5]:
            details.append(f"链路端口变化 {'—'.join(item['pair'])}："
                           f"{item['before']} → {item['after']}")
        for item in (result.get("interfaces") or {}).get("ip_changed", [])[:5]:
            details.append(f"{item['device']}:{item['iface']} "
                           f"{item['before']} → {item['after']}")
        if details:
            text += "\n明细：\n- " + "\n- ".join(details)
    return text[:MAX_TEXT]
