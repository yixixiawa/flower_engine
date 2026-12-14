"""Phase 10 图模型测试：解析、邻接、路径、连通分量、单点、子图、依赖。"""
from core.topology_graph import TopologyGraph


def _spec(devices, links, parents=None, levels=None, roles=None):
    return {"devices": list(devices),
            "links": [{"a_device": a, "a_interface": ai, "b_device": b,
                       "b_interface": bi, "evidence": ev, "confidence": "high"}
                      for a, b, ai, bi, ev in links],
            "parents": parents or {}, "levels": levels or {}, "roles": roles or {},
            "results": [{"name": d, "ok": True, "sysname": d, "model": "S5700",
                         "version": "", "raw": {}} for d in devices]}


def test_resolve_by_name_id_and_address(make_graph):
    spec = _spec(["10.0.0.1:2001", "SW2"],
                 [("10.0.0.1:2001", "SW2", "GE0/0/1", "GE0/0/2", "lldp")])
    spec["results"][0]["sysname"] = "SW1"
    graph = make_graph("g-resolve", spec)
    assert graph.resolve("sw1") == ["10.0.0.1:2001"]       # 按 sysname，忽略大小写
    assert graph.resolve("10.0.0.1") == ["10.0.0.1:2001"]  # 按 host
    assert graph.resolve("10.0.0.1:2001") == ["10.0.0.1:2001"]
    assert graph.resolve("SW") == []                       # 只做精确匹配，不做模糊
    assert graph.name_of("10.0.0.1:2001") == "SW1"


def test_neighbors_and_degree(make_graph, lab_triangle):
    graph = make_graph("g-adj", lab_triangle)
    names = [graph.name_of(n["id"]) for n in graph.neighbors("SW1")]
    assert names == ["AR1", "SW2", "SW3"]                  # 稳定排序
    assert graph.degree("SW1") == 3
    assert graph.degree("PC9") == 1
    assert [graph.name_of(n["id"]) for n in graph.neighbors("SW1", evidence="lldp")] \
        == ["AR1", "SW2", "SW3"]


def test_path_returns_hops_and_edges(make_graph, lab_triangle):
    graph = make_graph("g-path", lab_triangle)
    path = graph.path("SW2", "AR1")
    assert path["nodes"] == ["SW2", "SW1", "AR1"]
    assert path["hops"] == 2
    assert [e["evidence"] for e in path["edges"]] == ["lldp", "lldp"]
    assert graph.path("SW1", "SW1") == {"nodes": ["SW1"], "edges": [], "hops": 0}
    assert graph.path("SW1", "nope") is None


def test_path_can_avoid_nodes(make_graph, lab_triangle):
    graph = make_graph("g-avoid", lab_triangle)
    assert graph.path("SW2", "AR1", avoid_nodes=frozenset({"SW1"})) is None
    # 绕开 PC9 不影响主干路径
    assert graph.path("SW2", "AR1", avoid_nodes=frozenset({"PC9"}))["hops"] == 2


def test_edge_disjoint_paths_are_independent_in_triangle(make_graph):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("A", "C", "GE2", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE2", "lldp")])
    graph = make_graph("g-tri", spec)
    result = graph.edge_disjoint_paths("A", "B")
    assert result["count"] == 2
    assert result["independent"] is True
    assert result["shared_nodes"] == []


def test_edge_disjoint_paths_share_intermediate_node(make_graph):
    """两条边不相交、但共用 X：设备 X 一挂两条一起断，不能算独立冗余。"""
    spec = _spec(["A", "B", "X", "Y", "Z"],
                 [("A", "X", "GE1", "GE1", "lldp"),
                  ("X", "B", "GE2", "GE1", "lldp"),
                  ("A", "Y", "GE2", "GE1", "lldp"),
                  ("Y", "X", "GE2", "GE2", "lldp"),
                  ("X", "Z", "GE3", "GE1", "lldp"),
                  ("Z", "B", "GE2", "GE2", "lldp")])
    graph = make_graph("g-share", spec)
    result = graph.edge_disjoint_paths("A", "B")
    assert result["count"] == 2
    assert result["independent"] is False
    assert result["shared_nodes"] == ["X"]


def test_components_report_isolated_nodes(make_graph, lab_triangle):
    lab_triangle["devices"].append("LOOSE")
    lab_triangle["results"].append({"name": "LOOSE", "ok": True, "sysname": "LOOSE",
                                    "model": "S5700", "version": "", "raw": {}})
    graph = make_graph("g-comp", lab_triangle)
    comps = graph.components()
    assert len(comps) == 2
    assert comps[0][0] != "LOOSE"
    assert ["LOOSE"] in comps


def test_articulation_points_pick_the_root_side(make_graph, lab_triangle):
    """移除核心 SW1 时，受害的是失去出口的接入层，而不是被孤立的出口 AR1。"""
    graph = make_graph("g-art", lab_triangle)
    points = {p["name"]: p for p in graph.articulation_points()}
    assert set(points) == {"SW1", "SW2"}
    assert points["SW1"]["cut_off_names"] == ["PC9", "SW2", "SW3"]
    assert "AR1" not in points["SW1"]["cut_off_names"]
    assert points["SW1"]["severity"] == "high"
    assert points["SW2"]["cut_off_names"] == ["PC9"]


def test_no_articulation_in_full_mesh(make_graph):
    spec = _spec(["A", "B", "C", "D"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp"),
                  ("C", "D", "GE2", "GE1", "lldp"),
                  ("D", "A", "GE2", "GE2", "lldp")])
    graph = make_graph("g-ring", spec)
    assert graph.articulation_points() == []
    assert len(graph.components()) == 1


def test_subgraph_expands_by_hops(make_graph, lab_triangle):
    graph = make_graph("g-sub", lab_triangle)
    one_hop = graph.subgraph(["SW1"], hops=1)
    assert set(one_hop["names"].values()) == {"AR1", "SW1", "SW2", "SW3"}
    two_hop = graph.subgraph(["SW1"], hops=2)
    assert "PC9" in two_hop["names"].values()
    only_kept_edges = all(e["a"] in two_hop["nodes"] and e["b"] in two_hop["nodes"]
                          for e in two_hop["edges"])
    assert only_kept_edges


def test_dependency_chain_children_and_roots(make_graph, lab_triangle):
    graph = make_graph("g-dep", lab_triangle)
    assert graph.roots() == ["AR1"]
    assert graph.dependency_chain("PC9") == ["SW2", "SW1", "AR1"]
    assert graph.children("SW1") == ["SW2", "SW3"]
    assert graph.children("PC9") == []


def test_dependency_chain_is_cycle_safe():
    """parents 成环时不能死循环（坏数据也要能返回）。

    阶段 2：父子声明必须有真实图边才算证据。这里补齐 A-B 边让环成立，
    从而既验证环路保护，又符合「关系必须有边」的新契约。
    """
    from core.topology_facts import TopoFacts

    facts = TopoFacts()
    facts.nodes = {"A": {"id": "A", "name": "A"}, "B": {"id": "B", "name": "B"}}
    facts.edges = [{"a": "A", "b": "B", "a_if": "GE1", "b_if": "GE1",
                    "evidence": "lldp", "confidence": "high"}]
    facts.parents = {"A": "B", "B": "A"}
    graph = TopologyGraph(facts)
    assert graph.dependency_chain("A") == ["B"]
    assert graph.direction()["status"] == "direction_unknown"  # 环无根


def test_dependency_chain_drops_parent_without_real_edge():
    """阶段 2：只有声明、没有真实边的父子关系不得进入依赖链。"""
    from core.topology_facts import TopoFacts

    facts = TopoFacts()
    facts.nodes = {"A": {"id": "A", "name": "A"}, "B": {"id": "B", "name": "B"},
                   "C": {"id": "C", "name": "C"}}
    facts.edges = [{"a": "A", "b": "B", "a_if": "GE1", "b_if": "GE1",
                    "evidence": "lldp", "confidence": "high"}]
    facts.parents = {"B": "A", "C": "A"}   # C-A 没有图边
    graph = TopologyGraph(facts)
    assert graph.dependency_chain("B") == ["A"]
    assert graph.dependency_chain("C") == []       # 虚假方向被剔除
    assert graph.children("A") == ["B"]            # children 同样只认真实边


def test_chain_without_parents_has_no_fabricated_roots(make_graph):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp")])
    graph = make_graph("g-no-direction-chain", spec)
    assert graph.roots() == []
    assert graph.direction()["status"] == "direction_unknown"
    assert graph.direction()["reason"] == "no_parent_evidence"
    assert graph.components(avoid_nodes=frozenset({"B"})) == [["A"], ["C"]]


def test_ring_without_parents_has_no_fabricated_roots(make_graph):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp"),
                  ("C", "A", "GE3", "GE2", "lldp")])
    graph = make_graph("g-no-direction-ring", spec)
    assert graph.roots() == []
    assert graph.direction()["status"] == "direction_unknown"
    assert graph.articulation_points() == []


def test_articulation_without_direction_reports_components_not_cut_off(make_graph):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp")])
    graph = make_graph("g-no-direction-art", spec)
    point = graph.articulation_points()[0]
    assert point["name"] == "B"
    assert point["direction_status"] == "direction_unknown"
    assert point["split_components"] == [["A"], ["C"]]
    assert point["cut_off"] == []
    assert point["cut_off_names"] == []


def test_parent_cycle_is_direction_unknown(make_graph):
    # 阶段 2：C→A 必须配一条真实 C-A 边，环才成立（否则该声明会被当虚假方向剔除）。
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp"),
                  ("C", "A", "GE3", "GE2", "lldp")],
                 parents={"A": "B", "B": "C", "C": "A"})
    graph = make_graph("g-parent-cycle", spec)
    assert graph.roots() == []
    assert graph.direction()["status"] == "direction_unknown"
    assert graph.direction()["reason"] == "parent_cycle_or_no_root"


def test_random_graph_component_partition_properties():
    """固定种子随机图：删点后的分量必须是无重复、无交叉的完整划分。"""
    import random

    from core.topology_facts import TopoFacts

    for seed in range(40):
        rng = random.Random(seed)
        count = rng.randint(1, 12)
        ids = [f"N{i}" for i in range(count)]
        facts = TopoFacts()
        facts.nodes = {n: {"id": n, "name": n} for n in ids}
        facts.edges = []
        for i in range(count):
            for j in range(i + 1, count):
                if rng.random() < 0.22:
                    facts.edges.append({"a": ids[i], "b": ids[j],
                                        "a_if": "p", "b_if": "p",
                                        "evidence": "lldp", "confidence": "high"})
        graph = TopologyGraph(facts)
        removed = rng.choice(ids)
        comps = graph.components(avoid_nodes=frozenset({removed}))
        flat = [n for comp in comps for n in comp]
        assert len(flat) == len(set(flat)) == count - 1
        assert set(flat) == set(ids) - {removed}
        for comp in comps:
            for node in comp[1:]:
                assert graph.path(comp[0], node,
                                  avoid_nodes=frozenset({removed})) is not None
