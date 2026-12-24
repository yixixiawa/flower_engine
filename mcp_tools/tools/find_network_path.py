"""MCP 工具 find_network_path：两台设备之间怎么走、走哪几个口。

用途：变更前确认「改了这段会不会断掉某条唯一路径」，以及故障排查时核对实际路径。
返回逐跳设备+端口，而不是只给「连通」两个字。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 3000


def find_network_path(source: str, target: str, session: str = "",
                      avoid: str = "") -> str:
    """查两台设备之间的最短路径（逐跳列出设备与端口）。

    只读，基于本会话最近一次拓扑发现的快照。
    如果给了 avoid，会把这些设备排除后再找路——用来判断「某台设备挂了还有没有别的路」。

    Args:
        source: 起点设备（设备名 / 节点 id / host:port）
        target: 终点设备
        session: 会话标识（由客户端可信注入）
        avoid: 需要绕开的设备，逗号分隔；留空表示不绕开
    """
    if err := _bootstrap.require_session(session, "查询网络路径"):
        return err

    from core.topology_facts import SnapshotUnavailable, SnapshotUntrusted, load_facts
    from core.topology_graph import TopologyGraph

    try:
        graph = TopologyGraph(load_facts(str(session or "")))
    except SnapshotUnavailable as e:
        return f"无法查询路径：{e}"
    except SnapshotUntrusted as e:
        return f"无法查询路径：{e}"

    def _one(term: str) -> tuple[str | None, str]:
        hits = graph.resolve(term)
        if not hits:
            return None, f"快照里找不到设备 {term!r}"
        if len(hits) > 1:
            return None, (f"设备 {term!r} 不唯一：" +
                          "、".join(f"{h}({graph.name_of(h)})" for h in hits))
        return hits[0], ""

    src, err = _one(source)
    if err:
        return err
    dst, err = _one(target)
    if err:
        return err

    avoid_ids: set[str] = set()
    for term in [x.strip() for x in str(avoid or "").replace("，", ",").split(",")
                 if x.strip()]:
        hits = graph.resolve(term)
        if not hits:
            return f"avoid 里的 {term!r} 不在快照中"
        avoid_ids |= set(hits)
    if src in avoid_ids or dst in avoid_ids:
        return "起点/终点不能同时出现在 avoid 里"

    path = graph.path(src, dst, avoid_nodes=frozenset(avoid_ids))
    if path is None:
        note = "（已绕开 " + "、".join(graph.name_of(i) for i in avoid_ids) + "）" \
            if avoid_ids else ""
        return f"{graph.name_of(src)} 到 {graph.name_of(dst)} 之间没有路径{note}"

    hops: list[str] = []
    for idx in range(path["hops"]):
        edge = path["edges"][idx]
        cur, nxt = path["nodes"][idx], path["nodes"][idx + 1]
        out_if = edge.get("a_if") if edge["a"] == cur else edge.get("b_if")
        in_if = edge.get("b_if") if edge["a"] == cur else edge.get("a_if")
        hops.append(f"{graph.name_of(cur)}[{out_if or '?'}] → "
                    f"{graph.name_of(nxt)}[{in_if or '?'}]"
                    f"（{edge.get('evidence', '?')}）")
    text = (f"{graph.name_of(src)} → {graph.name_of(dst)}：{path['hops']} 跳\n"
            + "\n".join(hops))
    if any(e.get("evidence") == "mac" for e in path["edges"]):
        text += "\n注意：路径含 MAC 推导链路，实际转发路径可能不同"
    return text[:MAX_TEXT]
