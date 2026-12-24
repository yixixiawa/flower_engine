"""MCP 工具 validate_topology：分析前先确认这份拓扑能不能用。

为什么单独一个工具：影响分析/冗余分析的结论都建立在快照上，
如果快照归属不对或结构有问题，后面的结论全部作废。先校验再分析，
比让模型自己「看着办」可靠。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 4000


def validate_topology(session: str = "") -> str:
    """校验本会话的拓扑快照（归属、重复节点、孤立节点、缺失接口、过期）。

    只读，不连接设备。返回「通过/存在阻断问题」+ 具体问题清单。
    阻断问题（归属不符、重复地址、v1 裸快照）必须先修复，否则影响分析不可信。

    Args:
        session: 会话标识（由客户端可信注入），只校验本会话的快照
    """
    if err := _bootstrap.require_session(session, "校验拓扑快照"):
        return err

    from core import topology_validate

    report = topology_validate.validate(session=str(session or ""))
    text = topology_validate.summarize(report)
    stats = report.get("stats") or {}
    if report.get("trusted") and stats:
        text += (f"\n证据分布：{stats.get('evidence') or '无链路'}；"
                 f"VLAN {stats.get('vlans', 0)} 个、网段 {stats.get('subnets', 0)} 个")
    return text[:MAX_TEXT]
