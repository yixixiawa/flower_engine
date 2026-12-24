"""MCP 工具 analyze_link_impact：一条链路断了会切走哪些设备。

与设备影响分析同源（同一份事实+图），但推演方式不同：
这里问的是「移除这条边后，谁与上行根不再连通」，而不是「谁挨着它」。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 4000


def analyze_link_impact(a_device: str, b_device: str,
                        session: str = "") -> str:
    """分析一条链路中断的影响（两端直连中断 + 被切走的设备）。

    只读，基于本会话最近一次拓扑发现的快照。链路必须已在该快照里被发现，
    否则返回「没有这条链路」而不是凭空推演。

    Args:
        a_device: 链路一端（设备名 / 节点 id / host:port）
        b_device: 链路另一端
        session: 会话标识（由客户端可信注入）
    """
    if err := _bootstrap.require_session(session, "分析链路影响"):
        return err

    from core import topology_impact

    result = topology_impact.link_impact(
        a_device, b_device, session=str(session or ""))
    text = topology_impact.summarize(result)
    links = result.get("links") or []
    if links:
        text += "\n链路明细：" + "；".join(
            f"{l['a_if'] or '?'} ↔ {l['b_if'] or '?'}（证据 {l['evidence'] or '未知'}，"
            f"置信度 {l['confidence'] or '未知'}）" for l in links[:3])
    return text[:MAX_TEXT]
