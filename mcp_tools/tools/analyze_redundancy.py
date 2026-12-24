"""MCP 工具 analyze_redundancy：单点故障与链路冗余。

关键立场：两条边不等于有效冗余。工具会把「没有备份 / 有备份但走过单点 /
有备份但证据来自 MAC 推导」分开说，不给出一个笼统的「冗余正常」。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 5000


def analyze_redundancy(session: str = "", focus: str = "") -> str:
    """分析网络冗余：单点故障设备、链路备份情况、过度依赖与分区风险。

    只读，基于本会话最近一次拓扑发现的快照。
    不做 STP/路由层面判断（没有采集配置与流量），结论需人工核对。

    Args:
        session: 会话标识（由客户端可信注入）
        focus: 只看某台设备相关的单点与链路，留空表示全网
    """
    if err := _bootstrap.require_session(session, "分析拓扑冗余"):
        return err

    from core import topology_redundancy

    result = topology_redundancy.analyze(session=str(session or ""),
                                        focus=str(focus or ""))
    text = topology_redundancy.summarize(result)
    risky = [r for r in (result.get("redundant_links") or []) if r.get("risk")]
    if risky:
        text += "\n备份路径风险：" + "；".join(
            f"{r['a']}—{r['b']}：{r['risk']}" for r in risky[:4])
    no_backup = [r for r in (result.get("redundant_links") or [])
                 if not r.get("has_backup")]
    if no_backup:
        text += "\n单链路：" + "、".join(f"{r['a']}—{r['b']}" for r in no_backup[:6])
    return text[:MAX_TEXT]
