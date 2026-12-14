"""拓扑数据校验（fixplan2 Phase 10 / P10-01）。

分析之前先回答一个问题：**这份快照能不能用来下结论？**

校验分两档，语义固定，不能混用：

- ``blocking``：继续分析会得出错误结论（归属不符、v1 裸快照、重复节点、自环被剔除后
  关键链路缺失）。调用方必须停止，并告诉用户「先修数据」。
- ``warning``：能分析，但结论要带前提（孤立节点、缺接口、MAC 推导、数据过期）。

两者都**不抛异常**：校验本身是给模型/用户看的报告，不是异常通道。
真正的「不可信」在 ``topology_facts`` 里就已经拦掉了，这里只补结构性检查。
"""
from __future__ import annotations

from core.topology_facts import (REL_STALE, SnapshotUnavailable,
                                 SnapshotUntrusted, TopoFacts, load_facts)
from core.topology_graph import TopologyGraph

BLOCKING_CODES = frozenset({"untrusted_snapshot", "unavailable_snapshot",
                            "no_nodes"})


def _issue(code: str, detail: str, entity: str = "", severity: str = "warning") -> dict:
    return {"code": code, "severity": severity, "detail": detail, "entity": entity}


def validate(session: str = "", workspace_id: str | None = None,
             facts: TopoFacts | None = None,
             graph: TopologyGraph | None = None) -> dict:
    """校验快照的结构完整性与可分析性，返回 ``ok/trusted/issues/stats``。"""
    report: dict = {"ok": False, "trusted": False, "session": session,
                    "issues": [], "stats": {}, "warnings": []}
    if facts is None:
        try:
            facts = load_facts(session, workspace_id)
        except SnapshotUnavailable as e:
            report["issues"].append(_issue("unavailable_snapshot", str(e),
                                           severity="blocking"))
            return report
        except SnapshotUntrusted as e:
            report["issues"].append(_issue(e.code, str(e), severity="blocking"))
            return report
    report["trusted"] = True
    report["session"] = facts.session or session
    report["workspace_id"] = facts.workspace_id
    report["generated"] = facts.generated
    report["age_min"] = facts.age_min
    report["warnings"].extend(facts.warnings)

    graph = graph or TopologyGraph(facts)
    issues = report["issues"]

    if not facts.nodes:
        issues.append(_issue("no_nodes", "快照里没有任何设备节点，无法分析",
                             severity="blocking"))

    # ---- 重复节点：同名的不同节点（节点 id 本身唯一，不会重复） ----
    by_name: dict[str, list[str]] = {}
    for nid, node in facts.nodes.items():
        by_name.setdefault(str(node.get("name") or nid).strip().lower(), []).append(nid)
    for name, ids in by_name.items():
        if len(ids) > 1:
            issues.append(_issue(
                "duplicate_name",
                f"名称 {name!r} 对应 {len(ids)} 个节点：{', '.join(ids)}；"
                "影响分析必须用节点 id 指定，不能只给名字", entity=name))

    # ---- 被剔除的链路（自环 / 端点缺失）：不是「没发现」，是「发现了但不能用」----
    for item in facts.dropped_edges:
        code = "self_loop" if item.get("a") == item.get("b") else "dangling_edge"
        issues.append(_issue(code, f"{item.get('a')} → {item.get('b')}："
                                   f"{item.get('reason')}",
                             entity=f"{item.get('a')}--{item.get('b')}"))

    # ---- 孤立节点 / 可达性 ----
    isolated = [nid for nid in facts.nodes if graph.degree(nid) == 0]
    for nid in isolated:
        node = facts.nodes[nid]
        issues.append(_issue(
            "isolated_node",
            f"{node.get('name')} 没有任何已发现链路（可能未开 LLDP、串口接入，"
            "或该设备确实孤立）", entity=nid))
    for nid, node in facts.nodes.items():
        if not node.get("reachable", True):
            issues.append(_issue(
                "unreachable_device",
                f"{node.get('name')} 本次探测未连通：{node.get('error') or '无错误信息'}",
                entity=nid))

    # ---- 链路质量：缺接口 / 同对设备多条边 / 接口与实测接口表不符 ----
    pair_count: dict[tuple[str, str], int] = {}
    for edge in facts.edges:
        pair = tuple(sorted((edge["a"], edge["b"])))
        pair_count[pair] = pair_count.get(pair, 0) + 1
        if not edge.get("a_if") or not edge.get("b_if"):
            issues.append(_issue(
                "missing_interface",
                f"{graph.name_of(edge['a'])} ↔ {graph.name_of(edge['b'])} 缺端口信息"
                f"（{edge.get('a_if') or '?'} / {edge.get('b_if') or '?'}），"
                "链路无法定位到具体端口", entity=f"{edge['a']}--{edge['b']}"))
        for side, iface in ((edge["a"], edge.get("a_if")),
                            (edge["b"], edge.get("b_if"))):
            if not iface:
                continue
            observed = graph.interfaces_of(side)
            if observed and iface not in observed:
                issues.append(_issue(
                    "interface_not_observed",
                    f"{graph.name_of(side)} 的端口 {iface} 出现在链路里，"
                    "但该设备的接口表（display ip interface brief）没有它",
                    entity=f"{side}:{iface}"))
    for pair, count in pair_count.items():
        if count > 1:
            issues.append(_issue(
                "duplicate_edge",
                f"{graph.name_of(pair[0])} ↔ {graph.name_of(pair[1])} 有 {count} 条链路"
                "（可能是链路聚合/多条物理链路；冗余分析会按独立路径处理）",
                entity="--".join(pair)))

    # ---- 时效 / 方向 / 证据质量 ----
    if facts.age_min is None:
        issues.append(_issue(
            "freshness_unknown",
            "快照时间未知，结论降为低置信；变更前应重新执行拓扑发现"))
    elif facts.age_min > 24 * 60:
        issues.append(_issue(
            "stale_snapshot",
            f"快照约 {facts.age_min / 60:.1f} 小时前生成，结论降为低置信"))

    direction = graph.direction()
    if direction["status"] in {"direction_unknown", "partial"}:
        issues.append(_issue(
            "direction_unknown",
            "快照缺少完整父子方向证据；可分析连通分量，但不能给出确定性的上下游结论"))

    # ---- 关系校验（阶段 2）：逐条 parents 声明的结构化结果，输出统一 code ----
    # 走图的 relation_status()（单一真值来源），它对预计算与手工构造的 facts 都一致。
    relation = graph.relation_status()
    for check in getattr(facts, "relation_checks", []) or []:
        if check.get("ok", True):
            continue
        issues.append(_issue(
            check.get("code", "parent_edge_missing"),
            check.get("reason", "父子关系校验未通过") + f"（{check.get('entity', '?')}）",
            entity=str(check.get("entity", ""))))
    if REL_STALE in relation.get("codes", []):
        issues.append(_issue(
            REL_STALE, "快照时效不足或未知，方向结论已降级，不能作为确定上下游依据"))

    for edge in facts.edges:
        if edge.get("evidence") == "unknown":
            issues.append(_issue(
                "unknown_link_evidence",
                f"{graph.name_of(edge['a'])} ↔ {graph.name_of(edge['b'])} 缺少链路证据，"
                "按未知来源/低置信处理，不能视为 LLDP 直连",
                entity=f"{edge['a']}--{edge['b']}"))

    blocking = [i for i in issues if i["severity"] == "blocking"]
    report["ok"] = not blocking
    report["confidence"] = facts.confidence_floor()
    report["freshness"] = facts.freshness()
    report["direction_status"] = direction["status"]
    evidence: dict[str, int] = {}
    for edge in facts.edges:
        evidence[edge.get("evidence", "?")] = evidence.get(edge.get("evidence", "?"), 0) + 1
    comps = graph.components()
    report["stats"] = {
        "nodes": len(facts.nodes),
        "edges": len(facts.edges),
        "isolated": len(isolated),
        "components": len(comps),
        "largest_component": len(comps[0]) if comps else 0,
        "evidence": evidence,
        "vlans": len(facts.vlans),
        "subnets": len(facts.subnets),
    }
    return report


def summarize(report: dict) -> str:
    """把校验结果压成几行文本（工具层直接回给模型）。"""
    if not report.get("trusted"):
        detail = "；".join(i["detail"] for i in report.get("issues", []))
        return f"拓扑不可分析：{detail or '快照不可用'}"
    stats = report.get("stats") or {}
    head = (f"拓扑校验：{'通过' if report['ok'] else '存在阻断问题'}"
            f"（设备 {stats.get('nodes', 0)} 台、链路 {stats.get('edges', 0)} 条、"
            f"连通分量 {stats.get('components', 0)} 个）")
    lines = [head]
    blocking = [i for i in report["issues"] if i["severity"] == "blocking"]
    warn = [i for i in report["issues"] if i["severity"] != "blocking"]
    if blocking:
        lines.append("阻断：" + "；".join(i["detail"] for i in blocking))
    if warn:
        lines.append("提示：" + "；".join(i["detail"] for i in warn[:6]))
        if len(warn) > 6:
            lines.append(f"……另有 {len(warn) - 6} 条提示未展示")
    return "\n".join(lines)
