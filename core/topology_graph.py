"""拓扑图模型（fixplan2 Phase 10 / P10-02）。

只做图运算，不做业务判断：**查询、路径、子图、连通分量、依赖、单点**。
影响分析、变更比较、冗余分析都建在这上面，避免各自写一份 BFS。

为什么不引入 networkx
--------------------
拓扑规模是实验/中小园区级（几十台），标准库 BFS 足够；多一个依赖就多一份
打包风险（PyInstaller hiddenimports、版本冲突），收益不成比例。

边与点的身份
------------
- 点 id = 快照的 device 键（sysname 或 host:port），与事实层一致；
- 边无向，但保留 ``a/b`` 方向用于报告（谁探测到谁）；
- 「两条边」不等于「两条独立路径」：``edge_disjoint_paths`` 除了不共用边，
  还会标出是否共用中转节点——共用节点的两条路在设备故障时一起断，不能算冗余。
"""
from __future__ import annotations

from collections import deque

from core.topology_facts import (
    REL_CYCLE, REL_OK, REL_STALE, TopoFacts, edge_key as _edge_key,
)


class TopologyGraph:
    """基于 ``TopoFacts`` 的无向图。构造后只读，所有查询都不改状态。"""

    def __init__(self, facts: TopoFacts):
        self.facts = facts
        self.nodes: dict[str, dict] = dict(facts.nodes)
        self.edges: list[dict] = list(facts.edges)
        self.adj: dict[str, list[dict]] = {nid: [] for nid in self.nodes}
        for edge in self.edges:
            a, b = edge["a"], edge["b"]
            if a in self.adj and b in self.adj:
                self.adj[a].append(edge)
                self.adj[b].append(edge)

    # ------------------------------------------------------------ 基础查询
    def ids(self) -> list[str]:
        return list(self.nodes)

    def node(self, node_id: str) -> dict | None:
        return self.nodes.get(node_id)

    def name_of(self, node_id: str) -> str:
        return (self.nodes.get(node_id) or {}).get("name") or node_id

    def resolve(self, term: str) -> list[str]:
        """把用户/模型给的设备标识解析成节点 id。

        支持：id 本身、sysname、host、host:port、串口号。**只做精确匹配**
        （忽略大小写与空白）——模糊匹配会把 SW1 解析成 SW10，影响分析就错了。
        """
        t = str(term or "").strip().lower()
        if not t:
            return []
        hits: list[str] = []
        for nid, node in self.nodes.items():
            hay = {str(nid).lower(), str(node.get("name") or "").lower()}
            if node.get("host"):
                hay.add(str(node["host"]).lower())
                if node.get("port"):
                    hay.add(f"{node['host']}:{node['port']}".lower())
            if t in hay:
                hits.append(nid)
        return sorted(set(hits))

    def neighbors(self, node_id: str, evidence: str | None = None) -> list[dict]:
        """邻接：``[{"id", "edge", "via_evidence"}]``，按邻居名排序稳定输出。"""
        out: list[dict] = []
        for edge in self.adj.get(node_id, []):
            other = edge["b"] if edge["a"] == node_id else edge["a"]
            if evidence and edge.get("evidence") != evidence:
                continue
            out.append({"id": other, "edge": edge,
                        "via_evidence": edge.get("evidence", "")})
        out.sort(key=lambda x: self.name_of(x["id"]))
        return out

    def degree(self, node_id: str) -> int:
        return len(self.adj.get(node_id, []))

    def edge_between(self, a: str, b: str) -> list[dict]:
        return [e for e in self.adj.get(a, [])
                if {e["a"], e["b"]} == {a, b}]

    def interfaces_of(self, node_id: str) -> dict[str, dict]:
        return dict((self.nodes.get(node_id) or {}).get("interfaces") or {})

    # ------------------------------------------------------------ 路径
    def path(self, src: str, dst: str, *, avoid_nodes=frozenset(),
             avoid_edges=frozenset()) -> dict | None:
        """最短路径（BFS，按跳数）。返回 ``{"nodes": [...], "edges": [...], "hops"}``。

        ``avoid_edges`` 的元素是 ``(id, id)`` 点对（由 ``edge_disjoint_paths``
        累积而来），比较时用 ``_edge_key`` 归一化，方向无关。
        """
        if src not in self.nodes or dst not in self.nodes:
            return None
        if src == dst:
            return {"nodes": [src], "edges": [], "hops": 0}
        blocked_edges = {_edge_key(*e) for e in avoid_edges}
        prev: dict[str, tuple[str, dict]] = {}
        seen = {src}
        queue = deque([src])
        while queue:
            cur = queue.popleft()
            for edge in self.adj.get(cur, []):
                other = edge["b"] if edge["a"] == cur else edge["a"]
                if other in seen or other in avoid_nodes:
                    continue
                if _edge_key(cur, other) in blocked_edges:
                    continue
                seen.add(other)
                prev[other] = (cur, edge)
                if other == dst:
                    return _walk(prev, src, dst)
                queue.append(other)
        return None

    def edge_disjoint_paths(self, src: str, dst: str, limit: int = 2,
                            *, avoid_nodes=frozenset(),
                            avoid_edges=frozenset()) -> dict:
        """最多 ``limit`` 条边不相交路径，并判断它们是否**节点也不相交**。

        返回值里 ``independent`` 才是「真正可用的冗余」：两条路共用中转设备时，
        那台设备一挂两条一起断，只是看起来有两条线。

        ``avoid_edges`` 用来先屏蔽已知链路（判「这条线断了还有没有别的路」）。
        """
        paths: list[dict] = []
        used: set[tuple[str, str]] = {_edge_key(*e) for e in avoid_edges}
        for _ in range(max(int(limit), 0)):
            p = self.path(src, dst, avoid_nodes=avoid_nodes, avoid_edges=used)
            if p is None:
                break
            paths.append(p)
            for i in range(len(p["nodes"]) - 1):
                used.add(_edge_key(p["nodes"][i], p["nodes"][i + 1]))
        shared: set[str] = set()
        if len(paths) >= 2:
            common = set(paths[0]["nodes"][1:-1])
            for p in paths[1:]:
                common &= set(p["nodes"][1:-1])
            shared = common
        return {
            "paths": paths,
            "count": len(paths),
            "independent": len(paths) >= 2 and not shared,
            "shared_nodes": sorted(self.name_of(n) for n in shared),
        }

    def subgraph(self, ids: list[str], hops: int = 1) -> dict:
        """以给定节点为中心、向外扩 ``hops`` 跳的子图（节点 + 两端都在集合内的边）。"""
        keep = {i for i in ids if i in self.nodes}
        frontier = set(keep)
        for _ in range(max(int(hops), 0)):
            nxt: set[str] = set()
            for nid in frontier:
                for item in self.neighbors(nid):
                    if item["id"] not in keep:
                        nxt.add(item["id"])
            if not nxt:
                break
            keep |= nxt
            frontier = nxt
        edges = [e for e in self.edges if e["a"] in keep and e["b"] in keep]
        return {"nodes": sorted(keep, key=self.name_of),
                "edges": edges,
                "names": {n: self.name_of(n) for n in keep}}

    # ------------------------------------------------------------ 连通性
    def components(self, avoid_nodes=frozenset(),
                   avoid_edges=frozenset()) -> list[list[str]]:
        """连通分量（按规模降序，规模相同按首个名字排）。

        ``avoid_edges`` 用于「假设这条链路断了」的推演（链路影响分析）。
        """
        blocked = {_edge_key(*e) for e in avoid_edges}
        remaining = [n for n in self.nodes if n not in avoid_nodes]
        seen: set[str] = set()
        out: list[list[str]] = []
        for start in remaining:
            if start in seen:
                continue
            comp: list[str] = []
            queue = deque([start])
            seen.add(start)
            while queue:
                cur = queue.popleft()
                comp.append(cur)
                for item in self.neighbors(cur):
                    nxt = item["id"]
                    if nxt in seen or nxt in avoid_nodes:
                        continue
                    if _edge_key(cur, nxt) in blocked:
                        continue
                    seen.add(nxt)
                    queue.append(nxt)
            out.append(sorted(comp, key=self.name_of))
        out.sort(key=lambda c: (-len(c), self.name_of(c[0]) if c else ""))
        return out

    def is_connected(self, a: str, b: str, *, avoid_nodes=frozenset()) -> bool:
        return self.path(a, b, avoid_nodes=avoid_nodes) is not None

    # ------------------------------------------------------------ 关系真值（阶段 2）
    def relation_status(self) -> dict:
        """方向关系的唯一真值来源。

        把「原始 parents 声明」「事实层校验结果」「真实边索引」「时效」合并成一套
        统一结论；direction()/roots()/children()/dependency_chain() 及下游模块一律
        消费本方法，不再各自解释原始 parents。

        返回字段：
        - status：known / partial / direction_unknown（与旧 direction() 兼容）；
        - reason：机器可读原因；
        - roots：按连通分量解释后的上行根（不再跨分量污染）；
        - components：每个分量独立的状态与根；
        - verified_parents：通过校验、可作为方向证据的父子关系；
        - codes：本次关系校验涉及的 code 集合（含各条 parent 声明的问题）；
        - warnings：可追踪的中文提示。
        """
        verified = dict(getattr(self.facts, "verified_parents", {}) or {})
        raw_checks = list(getattr(self.facts, "relation_checks", []) or [])
        # 手工构造的 TopoFacts（测试/工具直接 new）不会有预计算校验，这里兜底重算，
        # 保证「真值只算一次、口径全局一致」。
        if not raw_checks and getattr(self.facts, "parents", None):
            from core.topology_facts import _check_parent_relations

            verified, raw_checks = _check_parent_relations(self.facts)

        codes = {c.get("code", REL_OK) for c in raw_checks if not c.get("ok", True)}
        warnings = [
            f"父子声明 {c.get('entity', '?')} 无效（{c.get('code')}）：{c.get('reason')}"
            for c in raw_checks if not c.get("ok", True)
        ]

        stale = self.facts.freshness() != "fresh"
        if stale:
            codes.add(REL_STALE)
            warnings.append("快照时效不足或未知，方向结论已降级，不能作为确定上下游依据")

        details: list[dict] = []
        for comp in self.components():
            members = set(comp)
            if len(comp) == 1:
                details.append({"nodes": comp, "status": "isolated", "roots": [],
                                "reason": "isolated_node", "codes": []})
                continue
            parents = {c: p for c, p in verified.items()
                       if c in members and p in members and c != p}
            # 根 = 本分量内「从未被声明为 child」的节点。注意用原始声明集合：
            # 若某节点有父声明但该声明无效，它既不能被当根，也不能获得方向——
            # 否则「虚假父子声明」会把一个普通节点提升成上行根（阶段 2 修掉的漏洞）。
            declared_children = {
                str(c) for c, _p in (getattr(self.facts, "parents", {}) or {}).items()
                if str(c) in members
            }
            roots = sorted((n for n in comp
                            if n not in declared_children and n not in parents),
                           key=self.name_of) if parents else []
            if not parents:
                status, reason = "direction_unknown", "no_parent_evidence"
            elif not roots:
                status, reason = "direction_unknown", "parent_cycle_or_no_root"
                codes.add(REL_CYCLE)
            else:
                covered: set[str] = set()
                for node in comp:
                    cur, seen = node, set()
                    while cur in parents and cur not in seen:
                        seen.add(cur)
                        cur = parents[cur]
                    if cur in roots:
                        covered.add(node)
                if len(covered) == len(comp):
                    status, reason = "known", ""
                else:
                    status, reason = "partial", "incomplete_parent_coverage"
            # 未被校验通过的原始声明 → 该分量方向必须降级，不能停在 known。
            unverified_here = any(
                str(ck.get("child", "")) in members
                and str(ck.get("parent", "")) in members
                and not ck.get("ok", True)
                for ck in raw_checks)
            if unverified_here and status != "direction_unknown":
                status, reason = "partial", "unverified_parent_relation"
            if stale and status == "known":
                status, reason = "partial", "stale_direction"
            details.append({"nodes": comp, "status": status, "roots": roots,
                            "reason": reason,
                            "codes": sorted(c for c in codes if c != REL_OK)})

        active = [d for d in details if d["status"] != "isolated"]
        if not active:
            status, reason = "direction_unknown", "no_connected_components"
        elif any(d["status"] == "direction_unknown" for d in active):
            status = "direction_unknown"
            unknown_reasons = {d["reason"] for d in active
                               if d["status"] == "direction_unknown"}
            reason = unknown_reasons.pop() if len(unknown_reasons) == 1 \
                else "one_or_more_components_without_direction"
        elif any(d["status"] == "partial" for d in active):
            status, reason = "partial", "one_or_more_components_with_incomplete_direction"
        else:
            status, reason = "known", ""

        roots = sorted({r for d in details for r in d["roots"]}, key=self.name_of)
        return {
            "status": status, "reason": reason, "roots": roots,
            "components": details,
            "verified_parents": dict(verified),
            "codes": sorted(codes), "warnings": warnings,
        }

    def articulation_points(self) -> list[dict]:
        """单点故障设备：移除后连通分量增加，并区分「分裂」与「失去上行」。

        连通分量是图论事实，任何时候都可以给；「哪一侧被切走」是方向性结论，
        只有父子证据完整（``direction()['status'] == 'known'``）时才允许输出。
        无方向证据时保留 ``split_components``，但 ``cut_off`` 必须为空，避免把
        「断开后的另一侧」伪装成确定的下游受害者。
        """
        base = self.components()
        base_count = len(base)
        base_main = set(base[0]) if base else set()
        direction = self.direction()
        direction_known = direction["status"] == "known"
        all_roots = direction["roots"]
        out: list[dict] = []
        for nid in self.nodes:
            if self.degree(nid) == 0:
                continue
            after = self.components(avoid_nodes=frozenset({nid}))
            if len(after) <= base_count:
                continue
            roots = [r for r in all_roots if r != nid]
            main_idx = 0
            if direction_known and roots:
                for idx, comp in enumerate(after):
                    if set(comp) & set(roots):
                        main_idx = idx
                        break
            main = set(after[main_idx])
            cut = sorted({n for idx, comp in enumerate(after) if idx != main_idx
                          for n in comp}, key=self.name_of) if direction_known else []
            lost_from_main = sorted(base_main - main - {nid}, key=self.name_of) \
                if direction_known else []
            out.append({
                "id": nid,
                "name": self.name_of(nid),
                "parts": [len(c) for c in after],
                "split_components": [[self.name_of(n) for n in comp] for comp in after],
                "direction_status": direction["status"],
                "cut_off": cut,
                "cut_off_names": [self.name_of(n) for n in cut],
                "lost_from_main": lost_from_main,
                "severity": "high" if direction_known and len(cut) >= 2 else "medium",
            })
        out.sort(key=lambda x: (-len(x["cut_off"]), -max(x["parts"] or [0]), x["name"]))
        return out

    # ------------------------------------------------------------ 依赖
    def dependency_chain(self, node_id: str, max_depth: int = 20) -> list[str]:
        """向上追溯``校验通过的``父子关系（谁挂在谁下面），带环路保护。

        阶段 2：未通过关系校验的声明不能进入依赖链，否则会据虚假方向给出结论。
        """
        parents = self.relation_status()["verified_parents"]
        chain: list[str] = []
        cur = node_id
        seen = {cur}
        for _ in range(max_depth):
            parent = parents.get(cur)
            if not parent or parent in seen:
                break
            chain.append(parent)
            seen.add(parent)
            cur = parent
        return chain

    def children(self, node_id: str) -> list[str]:
        """直接下级（仅统计校验通过、且图中确有边的父子关系）。"""
        parents = self.relation_status()["verified_parents"]
        return sorted((c for c, p in parents.items() if p == node_id),
                      key=self.name_of)

    def direction(self) -> dict:
        """拓扑方向状态（阶段 2 起委托 relation_status 单一真值来源）。

        保留本方法名与返回结构以兼容调用方；方向证据现在只取通过真实边校验的
        ``verified_parents``，原始 parents 声明里的无效项不再能产生 known。
        """
        return self.relation_status()

    def roots(self) -> list[str]:
        """按连通分量解释后的上行根（阶段 2）。

        根只在「该分量内部没有校验通过的父节点」的设备中产生，且一个分量的根
        不会被推广到别的分量；完全没有可信父子证据时返回空。
        """
        return list(self.relation_status()["roots"])

    def subnets_of(self, node_id: str) -> list[dict]:
        return [s for s in self.facts.subnets if s.get("device") == node_id]


def _walk(prev: dict, src: str, dst: str) -> dict:
    nodes = [dst]
    edges: list[dict] = []
    cur = dst
    while cur != src:
        parent, edge = prev[cur]
        edges.append(edge)
        nodes.append(parent)
        cur = parent
    nodes.reverse()
    edges.reverse()
    return {"nodes": nodes, "edges": edges, "hops": len(edges)}
