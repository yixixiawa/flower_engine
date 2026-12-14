"""故障影响分析（fixplan2 Phase 10 / P10-03）。

回答三个问题，并且**必须分成三档**回答，不许揉成一句「可能影响」：

- ``confirmed``：设备自报的邻居（LLDP/CDP），带端口对与出处——现有证据能直接证明。
- ``suspected``：拓扑推理得到（MAC 表推导的邻居、移除后与上行根断开的节点、
  ``parents`` 层级上的下级）——推理成立的前提写在 ``basis`` 里。
- ``unknown``：数据不足以下判断（没有接口回显、没有链路、快照过期）。
  **宁可说不知道，也不给出看起来确定的结论。**

置信度是「整体」的：快照过期时，即使某条边是 LLDP，整体也降为 low——
因为邻居关系可能已经变了，而我们没有重新探测。
"""
from __future__ import annotations

from core.topology_facts import (HIGH_CONFIDENCE_EVIDENCE, SnapshotUnavailable,
                                 SnapshotUntrusted, TopoFacts, load_facts)
from core.topology_graph import TopologyGraph

#: 整体置信度排序（报告里取最低的那个）
_RANK = {"high": 3, "medium": 2, "low": 1}


def _worst(*levels: str) -> str:
    valid = [lv for lv in levels if lv]
    if not valid:
        return "medium"
    return min(valid, key=lambda lv: _RANK.get(lv, 0))


def _reach_to_roots(graph: TopologyGraph, roots: list[str], *,
                    avoid_nodes=frozenset(), avoid_edges=frozenset()) -> set[str]:
    """与「上行根」连通的节点集合；没有可用根时返回空，不拿最大分量冒充上行侧。"""
    comps = graph.components(avoid_nodes=avoid_nodes, avoid_edges=avoid_edges)
    live_roots = [r for r in roots if r not in avoid_nodes]
    if not comps or not live_roots:
        return set()
    keep: set[str] = set()
    for comp in comps:
        if set(comp) & set(live_roots):
            keep |= set(comp)
    return keep


def _component_view(graph: TopologyGraph, *, avoid_nodes=frozenset(),
                    avoid_edges=frozenset()) -> list[list[str]]:
    """连通分量的可读视图；它是图论事实，不携带上下游含义。"""
    return [[graph.name_of(n) for n in comp]
            for comp in graph.components(avoid_nodes=avoid_nodes,
                                         avoid_edges=avoid_edges)]


def _open_graph(facts: TopoFacts | None, session: str,
                workspace_id: str | None):
    """统一取图：调用方给了 facts 就用，否则读本会话快照。"""
    if facts is not None:
        return TopologyGraph(facts)
    return TopologyGraph(load_facts(session, workspace_id))


def _resolve_one(graph: TopologyGraph, term: str) -> tuple[str | None, dict | None]:
    hits = graph.resolve(term)
    if not hits:
        return None, {"ok": False,
                      "error": f"快照里找不到设备 {term!r}",
                      "candidates": sorted(graph.name_of(n) for n in graph.nodes)[:20]}
    if len(hits) > 1:
        return None, {"ok": False,
                      "error": f"设备 {term!r} 不唯一，请用节点 id 指定",
                      "candidates": [{"id": h, "name": graph.name_of(h)} for h in hits]}
    return hits[0], None


def _subnet_facts(graph: TopologyGraph, ids: list[str]) -> list[dict]:
    out: list[dict] = []
    for nid in ids:
        for row in graph.subnets_of(nid):
            out.append({
                "device": graph.name_of(nid),
                "iface": row.get("iface", ""),
                "label": row.get("label", ""),
                "peers": row.get("peers", []),
                "confidence": (row.get("observation") or {}).get("confidence", "low"),
                "basis": "接口 IP 实测；掩码未采集，只能确认该地址存在",
            })
    return out


def _vlan_facts(graph: TopologyGraph, ids: list[str]) -> list[dict]:
    out: list[dict] = []
    for vlan, ports in sorted(graph.facts.vlans.items()):
        hit = {dev: ifs for dev, ifs in ports.items() if dev in ids}
        if hit:
            out.append({
                "vlan": vlan,
                "ports": [f"{graph.name_of(d)}:{i}" for d, ifs in hit.items() for i in ifs],
                "basis": "来自 display mac-address 的 VLAN 列（实测转发表，不是配置）",
            })
    return out


def _error_payload(exc: Exception, **extra) -> dict:
    payload = {"ok": False, "error": str(exc),
               "error_code": getattr(exc, "code", "unavailable_snapshot")}
    payload.update(extra)
    return payload


def device_impact(device: str, session: str = "",
                  workspace_id: str | None = None, max_hops: int = 3,
                  facts: TopoFacts | None = None) -> dict:
    """单台设备失效的影响面。"""
    try:
        graph = _open_graph(facts, session, workspace_id)
    except (SnapshotUnavailable, SnapshotUntrusted) as e:
        return _error_payload(e, target=device)

    target, err = _resolve_one(graph, device)
    if err:
        return err

    node = graph.node(target) or {}
    direction = graph.direction()
    direction_known = direction["status"] == "known"
    roots = direction["roots"]
    before = _reach_to_roots(graph, roots) if direction_known else set()
    after = _reach_to_roots(graph, roots, avoid_nodes=frozenset({target})) \
        if direction_known else set()
    cut = sorted(before - after - {target}, key=graph.name_of) if direction_known else []
    components_before = _component_view(graph)
    components_after = _component_view(graph, avoid_nodes=frozenset({target}))

    confirmed: list[dict] = []
    suspected: list[dict] = []
    for item in graph.neighbors(target):
        edge = item["edge"]
        name = graph.name_of(item["id"])
        if edge.get("evidence") in HIGH_CONFIDENCE_EVIDENCE and edge.get("a_if") \
                and edge.get("b_if"):
            confirmed.append({
                "id": item["id"], "name": name,
                "link": (f"{graph.name_of(edge['a'])}:{edge['a_if']} ↔ "
                         f"{graph.name_of(edge['b'])}:{edge['b_if']}"),
                "evidence": edge.get("evidence"),
                "confidence": edge.get("confidence", "high"),
                "basis": f"{edge.get('evidence')} 邻居表实测：对端自报与本设备直连",
            })
        else:
            suspected.append({
                "id": item["id"], "name": name,
                "reason": "邻居由 MAC 地址表推导（非设备自报）" if edge.get("evidence") == "mac"
                          else "链路证据未知，不能确认为设备自报的直连邻居"
                          if edge.get("evidence") == "unknown"
                          else "人工录入或链路缺端口信息，无法确认为直连",
                "evidence": edge.get("evidence"),
                "basis": "推导得到的邻居关系，需人工或重新探测确认",
            })

    already = {c["id"] for c in confirmed} | {s["id"] for s in suspected}
    for nid in cut:
        if nid in already:
            continue
        suspected.append({
            "id": nid, "name": graph.name_of(nid),
            "reason": "移除该设备后与上行根不再连通",
            "evidence": "topology",
            "basis": "基于当前快照连通性的推理；未考虑 STP/路由等转发面收敛",
        })
    for child in graph.children(target):
        if child in already or child == target:
            continue
        suspected.append({
            "id": child, "name": graph.name_of(child),
            "reason": "拓扑层级上的直接下级",
            "evidence": "parents",
            "basis": "由 LLDP 方向推导的上下级关系，非故障传播的直接证据",
        })

    unknown: list[dict] = []
    if not graph.interfaces_of(target):
        unknown.append({"what": "受影响网段/VLAN",
                        "reason": "该设备未采集到接口信息（快照缺 display ip interface brief 回显）"})
    if not graph.facts.edges:
        unknown.append({"what": "受影响设备",
                        "reason": "快照里没有任何链路，无法判断传播范围"})
    if not direction_known:
        unknown.append({"what": "上下游方向",
                        "reason": "快照缺少完整父子方向证据（direction_unknown/partial），"
                                  "只能确认连通分量变化，不能判断谁失去上行"})
    elif not roots or roots == [target]:
        unknown.append({"what": "上行参照点",
                        "reason": "目标本身是唯一上行根，移除后没有参照点，"
                                  "「受影响」只能说明它与最大分量的关系"})

    confidence = _worst(
        graph.facts.confidence_floor(),
        "high" if confirmed else "medium",
    )
    return {
        "ok": True,
        "target": {"id": target, "name": graph.name_of(target),
                   "model": node.get("model", ""), "role": node.get("role", "")},
        "confirmed": confirmed,
        "suspected": suspected,
        "unknown": unknown,
        "subnets": _subnet_facts(graph, [target] + [c["id"] for c in confirmed]),
        "vlans": _vlan_facts(graph, [target] + [c["id"] for c in confirmed]),
        "paths": _impact_paths(graph, target, roots, confirmed, cut, max_hops)
        if direction_known else [],
        "cut_off": [graph.name_of(n) for n in cut],
        "direction_status": direction["status"],
        "relation_codes": list(direction.get("codes", [])),
        "components_before": components_before,
        "components_after": components_after,
        "confidence": confidence,
        "warnings": list(graph.facts.warnings),
        "basis": [f"节点 {len(graph.nodes)} 台、链路 {len(graph.edges)} 条",
                  (f"上行根：{', '.join(graph.name_of(r) for r in roots)}"
                   if direction_known else "方向未知：不输出确定性上下游结论"),
                  "结论基于快照的连通性推理，不代表业务流量实际受损范围"],
    }


def _impact_paths(graph: TopologyGraph, target: str, roots: list[str],
                  confirmed: list[dict], cut: list[str],
                  max_hops: int) -> list[dict]:
    """给出「受影响最深的那几台」到上行根的路径，便于人工核对推理链。"""
    out: list[dict] = []
    endpoints = [c["id"] for c in confirmed] + list(cut)
    for nid in endpoints[:8]:
        root_path = None
        for root in roots:
            if root == target:
                continue
            root_path = graph.path(nid, root, avoid_nodes=frozenset({target}))
            if root_path:
                break
        if not root_path or root_path["hops"] > max_hops:
            continue
        out.append({
            "from": graph.name_of(nid),
            "path": [graph.name_of(n) for n in root_path["nodes"]],
            "hops": root_path["hops"],
        })
    return out


def link_impact(a_device: str, b_device: str, session: str = "",
                workspace_id: str | None = None,
                facts: TopoFacts | None = None) -> dict:
    """一条链路中断的影响面（两端 + 被切走的节点）。"""
    try:
        graph = _open_graph(facts, session, workspace_id)
    except (SnapshotUnavailable, SnapshotUntrusted) as e:
        return _error_payload(e, target=f"{a_device}--{b_device}")

    a, err = _resolve_one(graph, a_device)
    if err:
        return err
    b, err = _resolve_one(graph, b_device)
    if err:
        return err
    if a == b:
        return {"ok": False, "error": "两端是同一台设备"}

    links = graph.edge_between(a, b)
    if not links:
        return {"ok": False,
                "error": f"快照里没有 {graph.name_of(a)} ↔ {graph.name_of(b)} 的链路",
                "candidates": [graph.name_of(i["id"]) for i in graph.neighbors(a)]}

    direction = graph.direction()
    direction_known = direction["status"] == "known"
    roots = direction["roots"]
    before = _reach_to_roots(graph, roots) if direction_known else set()
    after = _reach_to_roots(graph, roots, avoid_edges=frozenset({(a, b)})) \
        if direction_known else set()
    # 端点自己「失去上行」不算被切走：它已经写在断链结论里，
    # 再列一遍会让人以为多了一台受害者。方向未知时不做这类判断。
    cut_raw = set(before - after) if direction_known else set()
    cut = sorted(cut_raw - {a, b}, key=graph.name_of)
    lost_uplink = [graph.name_of(n) for n in (a, b) if n in cut_raw]
    components_before = _component_view(graph)
    components_after = _component_view(graph, avoid_edges=frozenset({(a, b)}))

    confirmed = []
    suspected = []
    for link in links:
        evidence = link.get("evidence", "unknown")
        item = {
            "what": "两端直连中断",
            "detail": f"{graph.name_of(a)}:{link.get('a_if', '?')} ↔ "
                      f"{graph.name_of(b)}:{link.get('b_if', '?')}",
            "evidence": evidence,
            "confidence": link.get("confidence", "low"),
        }
        if evidence in HIGH_CONFIDENCE_EVIDENCE and link.get("a_if") and link.get("b_if"):
            item["basis"] = "LLDP/CDP 实测链路，断链后两端不再直连是确定结论"
            confirmed.append(item)
        else:
            item["what"] = "链路记录对应的连接可能中断"
            item["basis"] = "证据不是完整的 LLDP/CDP 端口对，只能作为待验证结论"
            suspected.append(item)

    suspected.extend({
        "id": nid, "name": graph.name_of(nid),
        "reason": "断开该链路后与上行根不再连通",
        "basis": "连通性推理；未考虑 STP 收敛、路由重选等替代路径",
    } for nid in cut)

    unknown: list[dict] = []
    if not any(l.get("a_if") and l.get("b_if") for l in links):
        unknown.append({"what": "具体端口",
                        "reason": "链路记录缺端口信息，无法定位到物理接口"})
    if all(l.get("evidence") == "mac" for l in links):
        unknown.append({"what": "是否真的直连",
                        "reason": "该链路来自 MAC 推导，可能是共享网段而非点对点"})
    if any(l.get("evidence") == "unknown" for l in links):
        unknown.append({"what": "链路是否真实存在",
                        "reason": "链路证据未知，不能按 LLDP 直连处理"})
    if not direction_known:
        unknown.append({"what": "上下游方向",
                        "reason": "快照缺少完整父子方向证据，只能确认连通分量变化，"
                                  "不能判断哪侧失去上行"})

    notes: list[str] = []
    if lost_uplink:
        notes.append("失去上行：" + "、".join(lost_uplink) +
                     "（含该侧全部下级设备）")
    alt = graph.edge_disjoint_paths(a, b, limit=1,
                                    avoid_edges=frozenset({(a, b)}))
    if alt["count"]:
        for p in alt["paths"][:1]:
            notes.append("两端仍有替代路径："
                         + " → ".join(graph.name_of(n) for n in p["nodes"])
                         + "（因此影响范围可能小于被切走的节点）")
    else:
        notes.append("两端之间没有替代路径：断链即互相隔离")

    return {
        "ok": True,
        "target": {"a": {"id": a, "name": graph.name_of(a)},
                   "b": {"id": b, "name": graph.name_of(b)}},
        "links": [{"a_if": l.get("a_if", ""), "b_if": l.get("b_if", ""),
                   "evidence": l.get("evidence", ""),
                   "confidence": l.get("confidence", "")} for l in links],
        "confirmed": confirmed,
        "suspected": suspected,
        "unknown": unknown,
        "notes": notes,
        "subnets": _subnet_facts(graph, [a, b] + cut),
        "vlans": _vlan_facts(graph, [a, b] + cut),
        "cut_off": [graph.name_of(n) for n in cut],
        "direction_status": direction["status"],
        "relation_codes": list(direction.get("codes", [])),
        "components_before": components_before,
        "components_after": components_after,
        "confidence": _worst(graph.facts.confidence_floor(),
                             "high" if links and links[0].get("a_if")
                             and links[0].get("evidence") in HIGH_CONFIDENCE_EVIDENCE
                             else "medium"),
        "warnings": list(graph.facts.warnings),
        "basis": ["结论基于快照链路与连通性推理；"
                  "真实网络若存在冗余链路，影响可能更小"],
    }


def summarize(result: dict) -> str:
    """压成短文本（工具层直接回给模型）。"""
    if not result.get("ok"):
        text = f"分析未完成：{result.get('error', '未知原因')}"
        if result.get("candidates"):
            text += f"\n可选：{result['candidates']}"
        return text
    target = result.get("target") or {}
    if isinstance(target, dict) and "a" in target:
        head = f"{target['a']['name']} ↔ {target['b']['name']} 断链影响"
    else:
        head = f"{target.get('name', '')} 失效影响"
    lines = [f"{head}（置信度 {result.get('confidence')}）"]
    confirmed = result.get("confirmed") or []
    suspected = result.get("suspected") or []
    if confirmed:
        lines.append("已确认：" + "；".join(
            c.get("name") or c.get("detail", "") for c in confirmed[:8]))
    if suspected:
        lines.append("推测：" + "；".join(
            f"{s['name']}（{s['reason']}）" for s in suspected[:8]))
        if len(suspected) > 8:
            lines.append(f"……另有 {len(suspected) - 8} 台推测受影响")
    if result.get("cut_off"):
        lines.append("被切走：" + "、".join(result["cut_off"][:8]))
    if result.get("direction_status") in {"direction_unknown", "partial"}:
        after = result.get("components_after") or []
        lines.append("方向未知；移除后连通分量：" +
                     "；".join(" / ".join(c) for c in after))
    unknown = result.get("unknown") or []
    if unknown:
        lines.append("无法判断：" + "；".join(
            f"{u['what']}（{u['reason']}）" for u in unknown))
    if result.get("notes"):
        lines.append("说明：" + "；".join(result["notes"]))
    if result.get("warnings"):
        lines.append("提示：" + "；".join(result["warnings"]))
    return "\n".join(lines)
