"""路径与冗余分析（fixplan2 Phase 10 / P10-05）。

红线：**「图上存在两条边」不等于「有有效冗余」**。
真正的冗余要求两条路径在设备层与链路层都不相交，且路径上的证据可信。
本模块只做图论层面的判定，并把「为什么不算冗余」写清楚：

- 两条路共用中转设备 → ``伪冗余``（那台设备是新的单点）；
- 路径含 MAC 推导链路 → ``待验证``（可能是同一共享网段，不是两条独立链路）；
- 快照过期 → 整体置信度降级，结论标注「需重新探测确认」。

不判断 STP 阻塞、路由开销、带宽——这些需要配置与流量数据，
本阶段没有采集，写进 ``limitations`` 而不是假装算过。
"""
from __future__ import annotations

from core.topology_facts import (HIGH_CONFIDENCE_EVIDENCE, SnapshotUnavailable,
                                 SnapshotUntrusted, TopoFacts, load_facts)
from core.topology_graph import TopologyGraph

RANK = {"high": 3, "medium": 2, "low": 1}

LIMITATIONS = (
    "仅基于拓扑连通性推理：未计算 STP 阻塞状态、路由开销/策略、链路带宽与负载，"
    "结论需要人工核对配置后使用",
)


def _worst(*levels: str) -> str:
    valid = [lv for lv in levels if lv]
    return min(valid, key=lambda lv: RANK.get(lv, 0)) if valid else "medium"


def _path_evidence(graph: TopologyGraph, path: dict) -> dict:
    edges = path.get("edges") or []
    evidences = {e.get("evidence", "") for e in edges}
    strong = evidences and evidences <= set(HIGH_CONFIDENCE_EVIDENCE)
    return {
        "evidence": sorted(evidences),
        "verified": bool(strong),
        "confidence": "high" if strong else "medium" if edges else "low",
    }


def _link_redundancy(graph: TopologyGraph, edge: dict) -> dict:
    """这条链路断了还有没有别的路。

    ``graph.edge_disjoint_paths`` 这里**先屏蔽直连链路**，所以返回的 ``count``
    是「替代路径条数」：0 = 单链路，≥1 = 有备份。直连链路本身没有中间节点，
    因此任何替代路径都与它在设备层不相交；真正的风险转移到**替代路径经过的
    中间设备**上——那台设备若是单点，冗余照样失效，所以单独列 ``via_nodes``。
    """
    a, b = edge["a"], edge["b"]
    result = graph.edge_disjoint_paths(a, b, limit=2,
                                       avoid_edges=frozenset({(a, b)}))
    paths = []
    via: set[str] = set()
    for p in result["paths"]:
        info = _path_evidence(graph, p)
        middle = p["nodes"][1:-1]
        via |= set(middle)
        paths.append({
            "nodes": [graph.name_of(n) for n in p["nodes"]],
            "hops": p["hops"],
            "via": [graph.name_of(n) for n in middle],
            "evidence": info["evidence"],
            "verified": info["verified"],
        })
    count = result["count"]
    verified = bool(paths) and all(p["verified"] for p in paths)
    if count == 0:
        verdict = "无备份路径（单链路）"
    elif not verified:
        verdict = "存在替代路径，但含 MAC 推导或未知证据链路，待验证"
    else:
        verdict = "存在替代路径（链路级冗余）"
    return {
        "a": graph.name_of(a), "b": graph.name_of(b),
        "a_if": edge.get("a_if", ""), "b_if": edge.get("b_if", ""),
        "evidence": edge.get("evidence", ""),
        "alternatives": count,
        "has_backup": count > 0,
        "verified": verified,
        "via_nodes": sorted(graph.name_of(n) for n in via),
        "paths": paths,
        "verdict": verdict,
    }


def analyze(session: str = "", focus: str = "",
            workspace_id: str | None = None,
            facts: TopoFacts | None = None) -> dict:
    """单点故障、链路冗余、过度依赖与分区风险评估。"""
    try:
        graph = TopologyGraph(facts) if facts is not None \
            else TopologyGraph(load_facts(session, workspace_id))
    except SnapshotUnavailable as e:
        return {"ok": False, "error": str(e), "error_code": "unavailable_snapshot"}
    except SnapshotUntrusted as e:
        return {"ok": False, "error": str(e),
                "error_code": getattr(e, "code", "untrusted_snapshot")}

    focus_id = ""
    if str(focus or "").strip():
        hits = graph.resolve(focus)
        if not hits:
            return {"ok": False, "error": f"快照里找不到设备 {focus!r}",
                    "candidates": sorted(graph.name_of(n) for n in graph.nodes)[:20]}
        if len(hits) > 1:
            return {"ok": False, "error": f"设备 {focus!r} 不唯一，请用节点 id 指定",
                    "candidates": [{"id": h, "name": graph.name_of(h)} for h in hits]}
        focus_id = hits[0]

    total = len(graph.nodes)
    direction = graph.direction()
    all_points = graph.articulation_points()
    single_names = {p["name"] for p in all_points}
    single_points = []
    affected_counts: list[int] = []
    for item in all_points:
        affected = item["cut_off"] or [n for comp in item["split_components"] for n in comp]
        affected_counts.append(len(affected))
        entry = {
            "id": item["id"], "name": item["name"],
            "cut_off": item["cut_off_names"],
            "split_components": item["split_components"],
            "direction_status": item["direction_status"],
            "severity": "high" if total and len(affected) >= max(2, total // 3)
            else item["severity"],
            "basis": ("移除该设备后连通分量增加，说明它在当前拓扑里不可替代"
                      if item["direction_status"] == "known"
                      else "移除该设备后连通分量增加；方向证据不足，不能判定上下游受害侧"),
        }
        if focus_id and focus_id not in {item["id"], *affected}:
            continue
        single_points.append(entry)

    redundant = []
    for edge in graph.edges:
        info = _link_redundancy(graph, edge)
        if focus_id and focus_id not in {edge["a"], edge["b"]}:
            continue
        risky = [n for n in info["via_nodes"] if n in single_names]
        if risky:
            info["risk"] = ("替代路径经过单点设备 " + "、".join(risky) +
                            "：该设备故障时备份路径同时失效")
        redundant.append(info)
    # 最危险的排前面：没有备份 > 有备份但未验证 > 已验证冗余
    redundant.sort(key=lambda x: (x["has_backup"], x["verified"],
                                 -x["alternatives"]))

    degree_rank = sorted(graph.nodes,
                         key=lambda n: (-graph.degree(n), graph.name_of(n)))
    over_dependency = [{
        "id": nid, "name": graph.name_of(nid), "degree": graph.degree(nid),
        "note": "该设备是当前快照中度最高的节点；"
                "若同时出现在单点列表里，说明汇聚/核心作用没有备份",
    } for nid in degree_rank if graph.degree(nid) >= 2][:3]
    if focus_id:
        over_dependency = [x for x in over_dependency if x["id"] == focus_id]

    partition_risk = any(
        total and count >= max(2, total // 2) for count in affected_counts)

    return {
        "ok": True,
        "scope": {"focus": graph.name_of(focus_id) if focus_id else "全网",
                  "nodes": total, "edges": len(graph.edges)},
        "single_points": single_points,
        "redundant_links": redundant,
        "over_dependency": over_dependency,
        "partition_risk": partition_risk,
        "direction_status": direction["status"],
        "relation_codes": list(direction.get("codes", [])),
        "confidence": _worst(graph.facts.confidence_floor(),
                             "high" if redundant and all(r["verified"] for r in redundant)
                             else "medium"),
        "warnings": list(graph.facts.warnings),
        "limitations": list(LIMITATIONS),
        "basis": [
            (f"上行根：{', '.join(graph.name_of(r) for r in direction['roots'])}"
             if direction["status"] == "known" else "方向未知：不输出确定性上下游结论"),
            "单点判定＝移除节点后连通分量增加；冗余判定＝替代路径及路径证据",
        ],
    }


def summarize(result: dict) -> str:
    """压成短文本（工具层直接回给模型）。"""
    if not result.get("ok"):
        return f"冗余分析未完成：{result.get('error', '未知原因')}"
    scope = result.get("scope") or {}
    lines = [f"冗余分析（{scope.get('focus')}；设备 {scope.get('nodes')} 台、"
             f"链路 {scope.get('edges')} 条；置信度 {result.get('confidence')}）"]
    if result.get("direction_status") in {"direction_unknown", "partial"}:
        lines.append("方向未知：单点结论只报告连通分量分裂，不判定上下游受害侧")
    sps = result.get("single_points") or []
    if sps:
        lines.append("单点故障：" + "；".join(
            f"{s['name']}（切走 {len(s['cut_off'])} 台："
            f"{'、'.join(s['cut_off'][:4])}{'…' if len(s['cut_off']) > 4 else ''}）"
            for s in sps[:5]))
    else:
        lines.append("单点故障：未发现（当前拓扑没有移除后会造成分裂的节点）")
    verdicts: dict[str, int] = {}
    for item in result.get("redundant_links") or []:
        verdicts[item["verdict"]] = verdicts.get(item["verdict"], 0) + 1
    if verdicts:
        lines.append("链路冗余：" + "；".join(f"{k} {v} 条" for k, v in verdicts.items()))
    if result.get("partition_risk"):
        lines.append("分区风险：存在移除后即可造成网络分裂的关键设备")
    lines.append("局限：" + result["limitations"][0])
    return "\n".join(lines)
