"""拓扑事实层（fixplan2 Phase 10 / P10-01、P10-02）。

为什么先有「事实」再有「图」
----------------------------
拓扑快照（``session/<sid>/topology_discovered.json``）是**原始探测结果**：
设备列表、链路、层级、每台设备的命令回显。分析层如果直接读这份 JSON，
每个分析函数都会自己解释「哪个字段算什么」，很快就会各自一套口径——
同一条链路在一个工具里是高置信、在另一个工具里是推测。

本模块把快照翻译成**唯一一份带出处的事实**（node / edge / interface / vlan / subnet），
每条事实都带 ``Observation``：来源、快照生成时间、置信度、是否已验证。
上层（图模型、影响分析、变更比较、冗余分析）只读事实，不再碰原始 JSON。

三条硬规则
----------
1. **归属可验证才可信**：读到的快照 ``_meta`` 必须与请求的 session / workspace 一致；
   v1 裸快照（无 ``_meta``）无法验证归属，直接拒绝分析，不「按路径猜」。
2. **不回落全局快照**：会话没有快照就是没有——Phase 9 踩过的坑（全局快照被当成
   会话结论）在这里从入口处堵死。
3. **不猜**：掩码没采集到就写「掩码未知」，只看到 registry 的节点标 ``unverified``；
   宁可少说，也不把推断当事实。

无 Qt / 无网络依赖，纯标准库。
"""
from __future__ import annotations

import ipaddress
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

#: 超过 24 小时：结论降级为「低置信」并给出提醒（拓扑变化快，隔夜就可能不准）
STALE_WARN_MIN = 24 * 60
#: 超过 7 天：拒绝给出确定结论（快照太旧，分析等于猜）
STALE_REFUSE_MIN = 7 * 24 * 60

#: 端点直连证据 → 该证据允许的最高置信度。LLDP/CDP 是设备自己报的邻居，
#: MAC 表是推导，人工录入是外部声明；**缺失证据就是 unknown，不能借 LLDP 的名**。
EVIDENCE_CONFIDENCE = {
    "lldp": "high",
    "cdp": "high",
    "mac": "medium",
    "manual": "medium",
    "unknown": "low",
}
HIGH_CONFIDENCE_EVIDENCE = frozenset({"lldp", "cdp"})
_CONFIDENCE_RANK = {"low": 1, "medium": 2, "high": 3}

#: 关系校验 code（阶段 2）：统一给 graph/validate/impact/redundancy 消费，避免各模块自造口径。
REL_OK = "relation_ok"
REL_EDGE_MISSING = "parent_edge_missing"        # parents 声明了两台设备，但图中没有这条边
REL_NODE_MISSING = "parent_node_missing"        # parents 引用的端点不在节点集合
REL_SELF_PARENT = "parent_self_reference"       # 自己指向自己
REL_CYCLE = "parent_cycle"                      # 父子声明成环，无根
REL_UNTRUSTED_EVIDENCE = "parent_evidence_weak" # 支撑方向的那条边证据不足（unknown/mac）
REL_STALE = "direction_stale"                   # 快照过期，方向结论降级
RELATION_WARNING_CODES = frozenset({
    REL_EDGE_MISSING, REL_NODE_MISSING, REL_SELF_PARENT, REL_CYCLE,
    REL_UNTRUSTED_EVIDENCE, REL_STALE,
})


def worst_confidence(*levels: str) -> str:
    """取一组置信度里的最低档；空集回落 medium。

    fixplan6 Phase 3：impact / redundancy 曾各有一个语义完全相同的 ``_worst()``
    与 RANK 常量（取 min、空集回落 medium）。统一到信任模块这一个实现，
    与 ``_CONFIDENCE_RANK``（low=1/medium=2/high=3）共用同一档位口径，
    避免三处 rank 各改各的导致报告置信度漂移。
    """
    valid = [lv for lv in levels if lv]
    return (min(valid, key=lambda lv: _CONFIDENCE_RANK.get(lv, 0))
            if valid else "medium")


def edge_key(a: str, b: str) -> tuple[str, str]:
    """无向边唯一键：全拓扑模块共用一个实现，方向判断必须查它。"""
    return tuple(sorted((str(a), str(b))))


class SnapshotUnavailable(Exception):
    """没有可分析的快照（会话从未做拓扑发现，或快照文件已丢）。"""


class SnapshotUntrusted(Exception):
    """快照存在但不可信：归属不符、v1 裸快照、或过期到无法给结论。"""

    def __init__(self, message: str, code: str = "untrusted_snapshot"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- 事实结构

@dataclass(frozen=True)
class Observation:
    """一条事实的出处。``verified`` 表示「设备自己报的」而不是推导出来的。"""

    source: str
    at: str = ""
    confidence: str = "medium"
    verified: bool = False

    def as_dict(self) -> dict:
        return {"source": self.source, "at": self.at,
                "confidence": self.confidence, "verified": bool(self.verified)}


@dataclass
class TopoFacts:
    """一次快照的全部可用事实。字段全部是「已经解释好的」结构，不再含原始回显。"""

    session: str = ""
    workspace_id: str = ""
    generated: str = ""
    age_min: float | None = None
    nodes: dict[str, dict] = field(default_factory=dict)
    edges: list[dict] = field(default_factory=list)
    parents: dict[str, str] = field(default_factory=dict)
    vlans: dict[str, dict[str, list[str]]] = field(default_factory=dict)
    subnets: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    dropped_edges: list[dict] = field(default_factory=list)
    #: 每条 parents 声明的关系校验结果（阶段 2），元素见 _check_parent_relations。
    relation_checks: list[dict] = field(default_factory=list)
    #: 通过校验、可作为方向证据的父子关系（child -> parent）。
    verified_parents: dict[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------ 便捷查询
    def node(self, node_id: str) -> dict | None:
        return self.nodes.get(node_id)

    def freshness(self) -> str:
        """数据时效状态：``fresh`` / ``stale`` / ``unknown``。"""
        if self.age_min is None:
            return "unknown"
        return "stale" if self.age_min > STALE_WARN_MIN else "fresh"

    def confidence_floor(self) -> str:
        """整份快照的置信下限，综合时效、链路证据与结构完整性。

        时间未知不能伪装成新鲜数据；未知来源链路也不能靠其它 LLDP 链路把整体
        置信度抬上去。这里返回的是**所有分析结论都不得高于**的下限。
        """
        floor = "high" if self.freshness() == "fresh" else "low"
        for edge in self.edges:
            level = str(edge.get("confidence") or "low").lower()
            if level not in _CONFIDENCE_RANK:
                level = "low"
            if _CONFIDENCE_RANK[level] < _CONFIDENCE_RANK[floor]:
                floor = level
        # 一条链路都没有、或关键链路被剔除，说明结构不完整；不能给高置信。
        if not self.edges or self.dropped_edges:
            floor = "medium" if _CONFIDENCE_RANK[floor] > _CONFIDENCE_RANK["medium"] \
                else floor
        return floor

    def as_dict(self) -> dict:
        return {
            "session": self.session,
            "workspace_id": self.workspace_id,
            "generated": self.generated,
            "age_min": self.age_min,
            "freshness": self.freshness(),
            "confidence": self.confidence_floor(),
            "nodes": list(self.nodes.values()),
            "edges": list(self.edges),
            "parents": dict(self.parents),
            "verified_parents": dict(self.verified_parents),
            "relation_checks": [dict(c) for c in self.relation_checks],
            "vlans": {v: dict(ports) for v, ports in self.vlans.items()},
            "subnets": list(self.subnets),
            "warnings": list(self.warnings),
            "dropped_edges": list(self.dropped_edges),
        }


# ---------------------------------------------------------------- 回显解析

def _parse_interfaces(raw: dict) -> dict[str, dict]:
    """``display ip interface brief`` → {接口: {ip, prefix, state}}。"""
    from core.topology_flood import parse_interfaces

    out: dict[str, dict] = {}
    for row in parse_interfaces(raw.get("interfaces", "")):
        iface = row.get("interface") or ""
        if not iface:
            continue
        ip = "" if row.get("ip") in ("unassigned", "") else row.get("ip", "")
        out[iface] = {"ip": ip, "prefix": None,
                      "state": row.get("physical") or row.get("protocol") or ""}
    return out


def _parse_vlans(raw: dict) -> dict[str, list[str]]:
    """``display mac-address`` 的 VLAN 列 → {vlan: [接口]}（实测到的，不是配置）。"""
    from core.topology_flood import parse_mac_table

    out: dict[str, set[str]] = {}
    for row in parse_mac_table(raw.get("mac", "")):
        vlan = str(row.get("vlan") or "").strip()
        iface = str(row.get("interface") or "").strip()
        if not vlan or not vlan.isdigit() or not iface:
            continue
        out.setdefault(vlan, set()).add(iface)
    return {v: sorted(ifs) for v, ifs in out.items()}


def _parse_arp(raw: dict) -> list[dict]:
    from core.topology_flood import parse_arp

    return parse_arp(raw.get("arp", ""))


def _subnet_entries(device: str, interfaces: dict[str, dict],
                    arp: list[dict], at: str) -> list[dict]:
    """接口 IP + ARP 邻居 → 网段事实。

    ``display ip interface brief`` 不带掩码，``display arp`` 也不带——
    所以这里**不推断** /24 或 /16，只如实写「掩码未知」，置信度 low。
    代价是分析层拿不到「同网段」的确定结论，好处是不会编出一个网段。
    """
    peers: dict[str, list[str]] = {}
    for row in arp:
        iface = str(row.get("interface") or "")
        ip = str(row.get("ip") or "")
        if iface and ip:
            peers.setdefault(iface, []).append(ip)

    out: list[dict] = []
    for iface, info in interfaces.items():
        ip = info.get("ip") or ""
        if not ip:
            continue
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            continue
        out.append({
            "device": device,
            "iface": iface,
            "ip": ip,
            "prefix": None,
            "label": f"{ip}（掩码未知）",
            "peers": sorted(set(peers.get(iface, []))),
            "observation": Observation("ip_interface", at, "low", True).as_dict(),
        })
    return out


# ---------------------------------------------------------------- 归属校验

def _trust(data: dict, session: str, workspace_id: str, age_min: float | None) -> dict:
    """校验快照归属与新鲜度，返回 ``_meta``。不可信一律抛 ``SnapshotUntrusted``。"""
    from core.topology_repository import read_meta

    meta = read_meta(data)
    if meta.get("legacy"):
        raise SnapshotUntrusted(
            "快照是 v1 裸快照（无作用域元数据），无法验证归属；"
            "请重新执行拓扑发现后再分析", code="legacy_snapshot")
    actual_sid = str(meta.get("session_id", "") or "").strip()
    requested_sid = str(session or "").strip()
    if not actual_sid or not requested_sid:
        raise SnapshotUntrusted(
            f"快照或请求缺少 session_id（快照={actual_sid!r}，请求={requested_sid!r}）；"
            "正常运行模式拒绝加载归属不完整的快照",
            code="session_missing")
    if actual_sid != requested_sid:
        raise SnapshotUntrusted(
            f"快照标记 session={actual_sid!r}，与请求的 {requested_sid!r} 不符",
            code="session_mismatch")
    actual_ws = str(meta.get("workspace_id", "") or "").strip()
    requested_ws = str(workspace_id or "").strip()
    if not actual_ws or not requested_ws:
        raise SnapshotUntrusted(
            f"快照或请求缺少 workspace_id（快照={actual_ws!r}，请求={requested_ws!r}）；"
            "正常运行模式拒绝加载归属不完整的快照",
            code="workspace_missing")
    if actual_ws != requested_ws:
        raise SnapshotUntrusted(
            f"快照标记 workspace={actual_ws!r}，与请求的 {requested_ws!r} 不符",
            code="workspace_mismatch")
    if age_min is not None and age_min > STALE_REFUSE_MIN:
        raise SnapshotUntrusted(
            f"快照已 {age_min / 60:.1f} 小时未更新，超过 {STALE_REFUSE_MIN // 60} 小时，"
            "拒绝基于过期数据给出结论；请重新执行拓扑发现", code="stale_snapshot")
    return meta


# ---------------------------------------------------------------- 关系校验（阶段 2）

def _check_parent_relations(facts: TopoFacts) -> tuple[dict[str, str], list[dict]]:
    """校验每条 ``parents`` 声明是否对应真实图边与可信证据。

    这是阶段 2 的核心：direction()/roots()/children()/dependency_chain() 今后只读
    ``verified_parents``，不再直接消费原始 ``parents``，从而杜绝「声明了父子关系但
    图中无边」被解释成已知方向。

    返回 ``(verified_parents, checks)``：
    - verified_parents：通过全部校验、可作为方向证据的 {child: parent}；
    - checks：每条声明的逐项结果，含 code / reason / entity，供 validate 输出统一 code。

    注意：校验是**逐条**的。一个连通分量里部分声明失效时，保留有效的那些，让
    direction() 自然地降到 partial，而不是把整份快照判为不可用。
    """
    nodes = facts.nodes
    edge_keys = {edge_key(e.get("a", ""), e.get("b", "")) for e in facts.edges}
    edge_conf: dict[tuple[str, str], dict] = {}
    for e in facts.edges:
        edge_conf.setdefault(edge_key(e.get("a", ""), e.get("b", "")), e)

    verified: dict[str, str] = {}
    checks: list[dict] = []
    raw_parents = facts.parents or {}
    for child, parent in raw_parents.items():
        child, parent = str(child), str(parent)
        entity = f"{child}->{parent}"
        if child not in nodes or parent not in nodes:
            checks.append({"child": child, "parent": parent, "entity": entity,
                           "code": REL_NODE_MISSING, "ok": False,
                           "reason": "父子声明引用了不在设备列表里的节点"})
            continue
        if child == parent:
            checks.append({"child": child, "parent": parent, "entity": entity,
                           "code": REL_SELF_PARENT, "ok": False,
                           "reason": "设备被声明为自己的父节点"})
            continue
        key = edge_key(child, parent)
        if key not in edge_keys:
            checks.append({"child": child, "parent": parent, "entity": entity,
                           "code": REL_EDGE_MISSING, "ok": False,
                           "reason": "父子声明没有对应的图中真实边（仅凭层级字段不能获得方向）"})
            continue
        edge = edge_conf[key]
        evidence = str(edge.get("evidence", "") or "unknown").lower()
        if evidence in {"unknown", "mac"}:
            checks.append({"child": child, "parent": parent, "entity": entity,
                           "code": REL_UNTRUSTED_EVIDENCE, "ok": False,
                           "reason": f"支撑方向的边证据为 {evidence}，不足以确认上下游"})
            continue
        checks.append({"child": child, "parent": parent, "entity": entity,
                       "code": REL_OK, "ok": True, "evidence": evidence,
                       "reason": ""})
        verified[child] = parent
    return verified, checks


# ---------------------------------------------------------------- 构建

def facts_from_data(data: dict, *, session: str = "", workspace_id: str = "",
                    age_min: float | None = None) -> TopoFacts:
    """把快照 dict 翻译成事实（纯函数；归档快照与在跑快照共用同一条路径）。"""
    meta = _trust(data, session, workspace_id, age_min)
    generated = str(data.get("generated", "") or meta.get("updated_at", ""))

    results = {r.get("name"): r for r in (data.get("results") or [])
               if isinstance(r, dict) and r.get("name")}
    roles = data.get("roles") or {}
    levels = data.get("levels") or {}

    facts = TopoFacts(session=str(session or ""), workspace_id=workspace_id,
                      generated=generated, age_min=age_min)

    for key in dict.fromkeys(data.get("devices") or []):
        key = str(key or "")
        if not key:
            continue
        r = results.get(key) or {}
        raw = r.get("raw") or {}
        interfaces = _parse_interfaces(raw)
        sysname = str(r.get("sysname") or "").strip()
        model = str(r.get("model") or "").strip()
        verified = bool(sysname) or bool(model) or bool(r.get("ok"))
        # host:port 形式的键拆开，供「按地址查设备」用；串口键保持原样
        host, port = key, 0
        if key.count(":") == 1:
            h, _, p = key.partition(":")
            if p.isdigit():
                host, port = h, int(p)
        facts.nodes[key] = {
            "id": key,
            "name": sysname or key,
            "model": model or "未知型号",
            "role": str(roles.get(key, "") or "未分类"),
            "level": int(levels.get(key, 99) or 99),
            "host": host if key.count(":") == 1 else "",
            "port": port,
            "interfaces": interfaces,
            "vlans": _parse_vlans(raw),
            "reachable": bool(r.get("ok", True)),
            "error": str(r.get("error", "") or ""),
            "observation": Observation(
                "lldp/display" if verified else "registry",
                generated,
                "high" if verified else "low",
                verified).as_dict(),
        }
        facts.subnets.extend(_subnet_entries(key, interfaces, _parse_arp(raw), generated))
        for vlan, ifs in facts.nodes[key]["vlans"].items():
            facts.vlans.setdefault(vlan, {})[key] = list(ifs)

    for link in data.get("links") or []:
        if not isinstance(link, dict):
            continue
        a = str(link.get("a_device") or "")
        b = str(link.get("b_device") or "")
        if a not in facts.nodes or b not in facts.nodes:
            facts.dropped_edges.append({
                "a": a, "b": b,
                "reason": "端点不在本快照的设备列表里（旧快照残留或会话过滤）",
            })
            continue
        if a == b:
            facts.dropped_edges.append({"a": a, "b": b, "reason": "自环链路"})
            continue
        evidence = str(link.get("evidence") or "unknown").strip().lower() or "unknown"
        max_confidence = EVIDENCE_CONFIDENCE.get(evidence, "low")
        confidence = str(link.get("confidence") or max_confidence).strip().lower()
        if confidence not in _CONFIDENCE_RANK:
            facts.warnings.append(
                f"{a} ↔ {b} 的 confidence={confidence!r} 非法，已降为低置信")
            confidence = "low"
        elif _CONFIDENCE_RANK[confidence] > _CONFIDENCE_RANK[max_confidence]:
            facts.warnings.append(
                f"{a} ↔ {b} 声明 confidence={confidence}，但证据 {evidence} "
                f"最高只支持 {max_confidence}，已降级")
            confidence = max_confidence
        if evidence == "unknown":
            facts.warnings.append(
                f"{a} ↔ {b} 缺少链路证据，按 unknown/低置信处理，不能视为 LLDP 直连")
        facts.edges.append({
            "a": a, "b": b,
            "a_if": str(link.get("a_interface") or ""),
            "b_if": str(link.get("b_interface") or ""),
            "evidence": evidence,
            "confidence": confidence,
            "observation": Observation(
                evidence, generated, confidence,
                evidence in HIGH_CONFIDENCE_EVIDENCE).as_dict(),
        })

    # 保留原始声明（含非法引用），由关系校验逐条判定；方向结论只读 verified_parents。
    facts.parents = {str(k): str(v) for k, v in (data.get("parents") or {}).items()}
    facts.verified_parents, facts.relation_checks = _check_parent_relations(facts)
    for check in facts.relation_checks:
        if not check["ok"] and check["code"] in RELATION_WARNING_CODES:
            facts.warnings.append(
                f"父子声明 {check['entity']} 无效（{check['code']}）：{check['reason']}；"
                "该关系不能作为方向证据")

    meta_ws = str(meta.get("workspace_id", "") or "")
    if not facts.workspace_id:
        facts.workspace_id = meta_ws
    if age_min is None:
        facts.warnings.append("未取得快照时间，结论按「时效未知」处理")
    elif age_min > STALE_WARN_MIN:
        facts.warnings.append(
            f"快照约 {age_min / 60:.1f} 小时前生成，结论已降为低置信；"
            "变更前请重新执行拓扑发现")
    if facts.dropped_edges:
        facts.warnings.append(
            f"{len(facts.dropped_edges)} 条链路因端点缺失/自环被剔除，未参与分析")
    return facts


def load_facts(session: str = "", workspace_id: str | None = None,
               repo=None) -> TopoFacts:
    """读**本会话**的拓扑快照并翻译成事实。

    会话路径没有快照就是没有——绝不回落全局快照（全局是 CLI/历史数据，
    拿它当会话结论正是 Phase 9 修掉的 bug）。
    """
    from core.topology_repository import TopologyRepository

    repo = repo or TopologyRepository()
    ws, sid = repo.scope(session, workspace_id)
    path = repo.flood_path(sid, ws)
    if not path.exists():
        raise SnapshotUnavailable(
            "本会话还没有拓扑快照（先运行 discover_topology 做一次拓扑发现）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SnapshotUnavailable(
            f"拓扑快照不可读：{type(e).__name__}: {e}") from e
    if not isinstance(data, dict):
        raise SnapshotUnavailable("拓扑快照格式非法（顶层不是对象）")
    try:
        age = round((time.time() - os.path.getmtime(path)) / 60.0, 1)
    except OSError:
        age = None
    return facts_from_data(data, session=sid, workspace_id=ws, age_min=age)


def raw_snapshot(session: str = "", workspace_id: str | None = None,
                 repo=None) -> tuple[dict, Path]:
    """读原始快照 dict + 路径（变更比较要把「当前」归档，需要原文）。"""
    from core.topology_repository import TopologyRepository

    repo = repo or TopologyRepository()
    ws, sid = repo.scope(session, workspace_id)
    path = repo.flood_path(sid, ws)
    if not path.exists():
        raise SnapshotUnavailable(
            "本会话还没有拓扑快照（先运行 discover_topology 做一次拓扑发现）")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SnapshotUnavailable(
            f"拓扑快照不可读：{type(e).__name__}: {e}") from e
    if not isinstance(data, dict):
        raise SnapshotUnavailable("拓扑快照格式非法（顶层不是对象）")
    return data, path
