"""MCP 工具 analyze_device_impact：某台设备挂了会影响谁。

输出强制三分：已确认（设备自报邻居）/ 推测（拓扑推理）/ 无法判断（数据不足）。
模型据此后必须保留这三档，不能把「推测」说成「确定」。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 5000


def analyze_device_impact(device: str, session: str = "",
                          max_hops: int = 3) -> str:
    """分析单台设备失效的影响范围（已确认 / 推测 / 无法判断）。

    只读，基于本会话最近一次拓扑发现的快照；不会连接设备。

    Args:
        device: 设备名、节点 id 或 host:port（重名时必须用 id）
        session: 会话标识（由客户端可信注入）
        max_hops: 给出推理路径时的最大跳数，默认 3
    """
    if err := _bootstrap.require_session(session, "分析设备影响"):
        return err

    from core import topology_impact

    result = topology_impact.device_impact(
        device, session=str(session or ""), max_hops=int(max_hops or 3))
    text = topology_impact.summarize(result)
    paths = result.get("paths") or []
    if paths:
        text += "\n路径依据：" + "；".join(
            f"{p['from']} → " + " → ".join(p["path"]) for p in paths[:4])
    subnets = result.get("subnets") or []
    if subnets:
        text += "\n关联网段：" + "；".join(
            f"{s['device']}:{s['iface']} {s['label']}" for s in subnets[:6])
    return text[:MAX_TEXT]
