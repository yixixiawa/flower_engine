"""网络变更影响分析（fixplan2 Phase 10 / P10-04）。

把「变更前」与「变更后」两份快照翻译成事实，再按**结构化维度**比较：
设备、链路、端口、VLAN、网段。输出的是可核对的差异清单，不是一句「有变化」。

比较口径（重要，避免误报）：

- 设备身份用 ``id``（sysname 或 host:port）——只按名字比会把改名当成「删了一台又加了一台」；
- 链路身份用**设备对**（无向），端口变化单独记为 ``interface_changed``，
  否则换个口就变成「删一条加一条」，看不出是同一段链路；
- VLAN 来自 MAC 转发表、网段来自接口 IP，都只比较**实测到的**内容，
  快照没采到的部分不写「已删除」——那是「没看到」，不是「变了」。
"""
from __future__ import annotations

from core.topology_facts import (SnapshotUnavailable, SnapshotUntrusted, TopoFacts,
                                 facts_from_data, load_facts, raw_snapshot)
from core.topology_graph import TopologyGraph


def _pair(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))


def diff_facts(before: TopoFacts, after: TopoFacts) -> dict:
    """两份事实的结构化差异（纯函数）。"""
    b_ids, a_ids = set(before.nodes), set(after.nodes)

    devices = {
        "added": [{"id": i, "name": after.nodes[i].get("name", i)}
                  for i in sorted(a_ids - b_ids)],
        "removed": [{"id": i, "name": before.nodes[i].get("name", i)}
                    for i in sorted(b_ids - a_ids)],
        "renamed": [],
    }
    for i in sorted(a_ids & b_ids):
        old, new = before.nodes[i].get("name"), after.nodes[i].get("name")
        if old != new:
            devices["renamed"].append({"id": i, "before": old, "after": new})

    # ---- 链路 ----
    def link_map(facts: TopoFacts) -> dict[tuple[str, str], list[dict]]:
        out: dict[tuple[str, str], list[dict]] = {}
        for e in facts.edges:
            out.setdefault(_pair(e["a"], e["b"]), []).append(e)
        return out

    b_links, a_links = link_map(before), link_map(after)
    links = {
        "added": [{"pair": list(p), "ports": _ports(a_links[p])}
                  for p in sorted(set(a_links) - set(b_links))],
        "removed": [{"pair": list(p), "ports": _ports(b_links[p])}
                    for p in sorted(set(b_links) - set(a_links))],
        "interface_changed": [],
    }
    for pair in sorted(set(b_links) & set(a_links)):
        old_ports = _ports(b_links[pair])
        new_ports = _ports(a_links[pair])
        if old_ports != new_ports:
            links["interface_changed"].append({"pair": list(pair),
                                              "before": old_ports,
                                              "after": new_ports})

    # ---- 端口 / IP ----
    interfaces = {
        "added": [], "removed": [], "ip_changed": [],
    }
    for i in sorted(a_ids & b_ids):
        old_if = before.nodes[i].get("interfaces") or {}
        new_if = after.nodes[i].get("interfaces") or {}
        for iface in sorted(set(new_if) - set(old_if)):
            interfaces["added"].append({"device": after.nodes[i].get("name", i),
                                        "iface": iface,
                                        "ip": (new_if[iface] or {}).get("ip", "")})
        for iface in sorted(set(old_if) - set(new_if)):
            interfaces["removed"].append({"device": before.nodes[i].get("name", i),
                                          "iface": iface,
                                          "ip": (old_if[iface] or {}).get("ip", "")})
        for iface in sorted(set(old_if) & set(new_if)):
            old_ip = (old_if[iface] or {}).get("ip", "")
            new_ip = (new_if[iface] or {}).get("ip", "")
            if old_ip != new_ip:
                interfaces["ip_changed"].append({
                    "device": after.nodes[i].get("name", i), "iface": iface,
                    "before": old_ip, "after": new_ip})

    # ---- VLAN（MAC 转发表实测）----
    vlans = {"added": [], "removed": [], "ports_changed": []}
    for vlan in sorted(set(after.vlans) - set(before.vlans)):
        vlans["added"].append(vlan)
    for vlan in sorted(set(before.vlans) - set(after.vlans)):
        vlans["removed"].append(vlan)
    for vlan in sorted(set(before.vlans) & set(after.vlans)):
        old_ports = _vlan_ports(before, vlan)
        new_ports = _vlan_ports(after, vlan)
        if old_ports != new_ports:
            vlans["ports_changed"].append({
                "vlan": vlan,
                "added": sorted(set(new_ports) - set(old_ports)),
                "removed": sorted(set(old_ports) - set(new_ports)),
            })

    # ---- 网段（接口 IP）----
    def subnet_keys(facts: TopoFacts) -> set[tuple[str, str, str]]:
        return {(s.get("device", ""), s.get("iface", ""), s.get("ip", ""))
                for s in facts.subnets}

    b_net, a_net = subnet_keys(before), subnet_keys(after)
    subnets = {
        "added": [{"device": d, "iface": i, "ip": ip}
                  for d, i, ip in sorted(a_net - b_net)],
        "removed": [{"device": d, "iface": i, "ip": ip}
                    for d, i, ip in sorted(b_net - a_net)],
    }

    changed = any(devices[k] for k in devices) or any(links[k] for k in links) \
        or any(interfaces[k] for k in interfaces) or any(vlans[k] for k in vlans) \
        or any(subnets[k] for k in subnets)

    summary = {
        "devices_added": len(devices["added"]),
        "devices_removed": len(devices["removed"]),
        "devices_renamed": len(devices["renamed"]),
        "links_added": len(links["added"]),
        "links_removed": len(links["removed"]),
        "links_interface_changed": len(links["interface_changed"]),
        "interfaces_added": len(interfaces["added"]),
        "interfaces_removed": len(interfaces["removed"]),
        "ip_changed": len(interfaces["ip_changed"]),
        "vlans_added": len(vlans["added"]),
        "vlans_removed": len(vlans["removed"]),
        "vlans_ports_changed": len(vlans["ports_changed"]),
        "subnets_added": len(subnets["added"]),
        "subnets_removed": len(subnets["removed"]),
    }
    return {
        "ok": True,
        "changed": changed,
        "before": {"generated": before.generated, "age_min": before.age_min},
        "after": {"generated": after.generated, "age_min": after.age_min},
        "devices": devices,
        "links": links,
        "interfaces": interfaces,
        "vlans": vlans,
        "subnets": subnets,
        "summary": summary,
        "impact": _change_impact(before, after, devices, links),
    }


def _ports(edges: list[dict]) -> list[str]:
    return sorted(f"{e.get('a_if', '')}|{e.get('b_if', '')}" for e in edges)


def _vlan_ports(facts: TopoFacts, vlan: str) -> list[str]:
    ports = facts.vlans.get(vlan) or {}
    return sorted(f"{dev}:{iface}" for dev, ifs in ports.items() for iface in ifs)


def _change_impact(before: TopoFacts, after: TopoFacts, devices: dict,
                   links: dict) -> dict:
    """变更影响：新增/删除设备或链路后，连通性是否变化。"""
    old_graph, new_graph = TopologyGraph(before), TopologyGraph(after)
    old_comps = [len(c) for c in old_graph.components()]
    new_comps = [len(c) for c in new_graph.components()]
    notes: list[str] = []
    if links["removed"]:
        notes.append(f"删除 {len(links['removed'])} 条链路："
                     "可能有设备因此失去上行，需核对连通性")
    if links["interface_changed"]:
        notes.append(f"{len(links['interface_changed'])} 条链路的端口变了："
                     "确认是否插错口或聚合成员变化")
    if devices["removed"]:
        notes.append(f"删除 {len(devices['removed'])} 台设备："
                     "其下级设备的可达性需重新确认")
    if len(new_comps) > len(old_comps):
        notes.append(f"连通分量从 {len(old_comps)} 个变成 {len(new_comps)} 个："
                     "网络出现分裂，需确认是否为预期隔离")
    return {
        "components_before": old_comps,
        "components_after": new_comps,
        "partition_risk": len(new_comps) > len(old_comps),
        "notes": notes,
    }


def compare(session: str = "", workspace_id: str | None = None,
            archive_current: bool = True) -> dict:
    """当前快照 vs 本会话上一份归档快照。

    没有归档时先建立基线（返回 ``baseline_created=True``），
    这不是失败——第一次分析本来就没有「变更前」。
    """
    from core import topology_history

    try:
        raw, path = raw_snapshot(session, workspace_id)
        after = load_facts(session, workspace_id)
    except SnapshotUnavailable as e:
        return {"ok": False, "error": str(e), "error_code": "unavailable_snapshot"}
    except SnapshotUntrusted as e:
        return {"ok": False, "error": str(e),
                "error_code": getattr(e, "code", "untrusted_snapshot")}

    prev_path, prev_data = topology_history.latest(after.session)
    if prev_data is None:
        created = topology_history.archive(raw, after.session) if archive_current else None
        return {
            "ok": True,
            "baseline_created": True,
            "changed": False,
            "note": ("这是本会话第一次做拓扑比较，已记录当前快照作为基线；"
                     "改完网络后再比较一次即可看到差异"),
            "baseline": {"path": str(created or path), "generated": after.generated},
            "summary": {}, "devices": {}, "links": {}, "interfaces": {},
            "vlans": {}, "subnets": {}, "impact": {},
        }

    try:
        before = facts_from_data(prev_data, session=after.session,
                                 workspace_id=after.workspace_id, age_min=None)
    except SnapshotUntrusted as e:
        return {"ok": False,
                "error": f"归档快照不可用：{e}",
                "error_code": "archive_untrusted"}

    diff = diff_facts(before, after)
    diff["baseline_created"] = False
    diff["baseline"] = {"path": str(prev_path), "generated": before.generated}
    if archive_current and diff["changed"]:
        topology_history.archive(raw, after.session)
    diff["archive_versions"] = len(topology_history.versions(after.session))
    return diff


def summarize(result: dict) -> str:
    """压成短文本（工具层直接回给模型）。"""
    if not result.get("ok"):
        return f"比较未完成：{result.get('error', '未知原因')}"
    if result.get("baseline_created"):
        return result.get("note", "已建立基线")
    if not result.get("changed"):
        return (f"拓扑无变化（基线：{result['baseline'].get('generated') or '未知时间'}；"
                "设备/链路/端口/VLAN/网段五个维度均一致）")
    s = result["summary"]
    lines = ["拓扑发生变化："]
    parts = []
    for key, label in (("devices_added", "新增设备"), ("devices_removed", "删除设备"),
                       ("devices_renamed", "设备改名"), ("links_added", "新增链路"),
                       ("links_removed", "删除链路"),
                       ("links_interface_changed", "链路端口变化"),
                       ("interfaces_added", "新增端口"), ("interfaces_removed", "删除端口"),
                       ("ip_changed", "IP 变化"), ("vlans_added", "新增 VLAN"),
                       ("vlans_removed", "VLAN 消失"),
                       ("vlans_ports_changed", "VLAN 端口变化"),
                       ("subnets_added", "新增网段"), ("subnets_removed", "网段消失")):
        if s.get(key):
            parts.append(f"{label} {s[key]}")
    lines.append("；".join(parts))
    for note in (result.get("impact") or {}).get("notes", []):
        lines.append("· " + note)
    return "\n".join(lines)
