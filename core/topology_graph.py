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

from core.topology_facts import TopoFacts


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

    def articulation_points(self) -> list[dict]:
        """单点故障设备：移除后连通分量变多（或把某部分从上行侧切走）。

        逐个移除节点重算分量（节点数是几十级，够用且比 Tarjan 好读）。

        「被切走的是哪一侧」按**上行根**判定，不按分量大小：移除核心 SW1 后，
        剩下的大分量是接入层、孤立的那个是出口 AR1——受害的显然是失去出口的
        接入层，而不是 AR1。没有根可用时才退回「最大分量为主侧」。
        """
        base = self.components()
        base_count = len(base)
        base_main = set(base[0]) if base else set()
        all_roots = self.roots()
        out: list[dict] = []
        for nid in self.nodes:
            if self.degree(nid) == 0:
                continue
            after = self.components(avoid_nodes=frozenset({nid}))
            if len(after) <= base_count:
                continue
            roots = [r for r in all_roots if r != nid]
            main_idx = 0
            if roots:
                for idx, comp in enumerate(after):
                    if set(comp) & set(roots):
                        main_idx = idx
                        break
            main = set(after[main_idx])
            cut = sorted({n for idx, comp in enumerate(after) if idx != main_idx
                          for n in comp}, key=self.name_of)
            lost_from_main = sorted(base_main - main - {nid}, key=self.name_of)
            out.append({
                "id": nid,
                "name": self.name_of(nid),
                "parts": [len(c) for c in after],
                "cut_off": cut,
                "cut_off_names": [self.name_of(n) for n in cut],
                "lost_from_main": lost_from_main,
                "severity": "high" if len(cut) >= 2 else "medium",
            })
        out.sort(key=lambda x: (-len(x["cut_off"]), x["name"]))
        return out

    # ------------------------------------------------------------ 依赖
    def dependency_chain(self, node_id: str, max_depth: int = 20) -> list[str]:
        """向上追溯 ``parents``（谁挂在谁下面），带环路保护。"""
        chain: list[str] = []
        cur = node_id
        seen = {cur}
        for _ in range(max_depth):
            parent = self.facts.parents.get(cur)
            if not parent or parent in seen:
                break
            chain.append(parent)
            seen.add(parent)
            cur = parent
        return chain

    def children(self, node_id: str) -> list[str]:
        """直接下级（``parents`` 里挂在它下面的设备）。"""
        return sorted((c for c, p in self.facts.parents.items() if p == node_id),
                      key=self.name_of)

    def roots(self) -> list[str]:
        """上行根集合：有邻居但没有 ``parent`` 的节点（通常是核心/出口）。"""
        out = [n for n in self.nodes if self.degree(n) > 0
               and n not in self.facts.parents]
        if not out:
            out = [n for n in self.nodes if self.degree(n) > 0]
        return sorted(out, key=self.name_of)

    def subnets_of(self, node_id: str) -> list[dict]:
        return [s for s in self.facts.subnets if s.get("device") == node_id]


def _edge_key(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((str(a), str(b))))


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
