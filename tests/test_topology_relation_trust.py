"""阶段 2：拓扑关系真实性与证据可信度专项测试。

核心契约（fixplan5 阶段 2）：
- 每条 parent-child 声明必须对应图中真实边，否则不能作为方向证据；
- 根节点按连通分量解释，各分量互不污染；
- 冲突/过期/边被过滤时产生统一 code 并降低方向结论；
- impact / redundancy / validate / MCP 消费同一套关系真值。
"""
from core.topology_facts import (
    REL_EDGE_MISSING, REL_OK, REL_STALE, REL_UNTRUSTED_EVIDENCE,
    TopoFacts,
)
from core.topology_graph import TopologyGraph


def _spec(devices, links, parents=None, *, models=None):
    """构造快照 spec。links 元素：(a, b, evidence)。"""
    return {
        "devices": list(devices),
        "links": [{"a_device": a, "a_interface": "GE1", "b_device": b,
                   "b_interface": "GE1", "evidence": ev, "confidence": "high"}
                  for a, b, ev in links],
        "parents": parents or {},
        "levels": {}, "roles": {},
        "results": [{"name": d,
                     "ok": True, "sysname": d,
                     "model": (models or {}).get(d, "S5700"),
                     "version": "", "raw": {}} for d in devices],
    }


# ---------------------------------------------------------------- 场景 1/8：树与「有边无映射」

def test_tree_with_verified_edges_is_known(make_graph):
    """单链路/树：每条 parents 都有真实边时方向 known、根唯一。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "B"})
    graph = make_graph("g2-tree", spec)
    assert graph.direction()["status"] == "known"
    assert graph.roots() == ["A"]
    assert graph.dependency_chain("C") == ["B", "A"]


def test_edges_without_parent_mapping_has_no_direction(make_graph):
    """图中有边但无方向映射：不得生成虚假根或方向。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")])
    graph = make_graph("g2-no-map", spec)
    assert graph.direction()["status"] == "direction_unknown"
    assert graph.roots() == []
    assert graph.children("B") == []


# ---------------------------------------------------------------- 场景 7：声明存在但图中无边（P0）

def test_parent_declaration_without_real_edge_is_rejected(make_graph):
    """P0：声明 C 的父是 A，但 C-A 之间没有图边 → 不能判为 known。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "A"})   # C-A 无边
    graph = make_graph("g2-no-edge", spec)
    direction = graph.direction()
    assert direction["status"] != "known"
    assert REL_EDGE_MISSING in direction["codes"]
    assert "C" not in graph.roots() or direction["status"] == "direction_unknown"
    assert graph.dependency_chain("C") == []
    assert "C" not in graph.children("A")


def test_facts_relation_checks_mark_missing_edge(make_facts):
    """事实层逐条记录校验结果，code 可供 validate 输出。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "A"})
    facts = make_facts("g2-facts-no-edge", spec)
    by_entity = {c["entity"]: c for c in facts.relation_checks}
    assert by_entity["B->A"]["code"] == REL_OK
    assert by_entity["C->A"]["code"] == REL_EDGE_MISSING
    assert facts.verified_parents == {"B": "A"}
    assert any("parent_edge_missing" in w for w in facts.warnings)


# ---------------------------------------------------------------- 场景 2：多隔离分量根互不污染

def test_multi_component_roots_are_explained_per_component(make_graph):
    """多个隔离分量：每个分量按自己的父子关系解释根，互不污染。"""
    spec = _spec(["A", "B", "X", "Y"],
                 [("A", "B", "lldp"), ("X", "Y", "lldp")],
                 parents={"B": "A", "Y": "X"})
    graph = make_graph("g2-multi-comp", spec)
    direction = graph.direction()
    assert direction["status"] == "known"
    assert set(direction["roots"]) == {"A", "X"}
    comp_roots = {frozenset(d["nodes"]): set(d["roots"])
                  for d in direction["components"] if d["status"] != "isolated"}
    assert comp_roots[frozenset({"A", "B"})] == {"A"}
    assert comp_roots[frozenset({"X", "Y"})] == {"X"}


def test_one_component_without_direction_degrades_whole(make_graph):
    """一个分量有方向、另一个无映射：整体不能宣称 known。"""
    spec = _spec(["A", "B", "X", "Y"],
                 [("A", "B", "lldp"), ("X", "Y", "lldp")],
                 parents={"B": "A"})   # X-Y 分量无方向证据
    graph = make_graph("g2-partial-comp", spec)
    assert graph.direction()["status"] == "direction_unknown"


# ---------------------------------------------------------------- 场景 3：环路

def test_cycle_without_root_is_direction_unknown(make_graph):
    """父子成环且无根：direction_unknown。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp"), ("C", "A", "lldp")],
                 parents={"A": "B", "B": "C", "C": "A"})
    graph = make_graph("g2-cycle", spec)
    assert graph.direction()["status"] == "direction_unknown"
    assert graph.roots() == []


# ---------------------------------------------------------------- 场景 4/5：缺证据 / 未知证据

def test_unknown_evidence_edge_cannot_carry_direction(make_graph):
    """支撑方向的边证据为 unknown：该关系无效，方向降级。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "unknown"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "B"})
    graph = make_graph("g2-unknown-ev", spec)
    direction = graph.direction()
    assert direction["status"] != "known"
    assert REL_UNTRUSTED_EVIDENCE in direction["codes"]
    assert "B" not in graph.children("A")


# ---------------------------------------------------------------- 场景 6：过期快照

def test_stale_snapshot_degrades_direction(make_graph):
    """过期快照：即使父子关系完整，也不能给确定方向。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "B"})
    graph = make_graph("g2-stale", spec, age_min=30 * 60)
    direction = graph.direction()
    assert direction["status"] != "known"
    assert REL_STALE in direction["codes"]
    assert any("时效" in w for w in direction["warnings"])


# ---------------------------------------------------------------- 场景 9：边被过滤/丢弃

def test_dropped_edge_invalidates_parent_declaration(make_facts):
    """边因端点缺失被剔除后，引用它的父子声明不能作为方向证据。"""
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "B"})
    spec["links"].append({"a_device": "B", "a_interface": "GE9",
                          "b_device": "ghost", "b_interface": "GE1",
                          "evidence": "lldp"})
    facts = make_facts("g2-dropped", spec)
    assert facts.dropped_edges
    graph = TopologyGraph(facts)
    # 真实 A-B、B-C 边仍在，方向仍可 known；被丢弃的是悬空边，不应误伤有效关系
    assert graph.direction()["status"] == "known"
    assert any("剔除" in w for w in facts.warnings)


# ---------------------------------------------------------------- 场景 10：多厂商混合

def test_multi_vendor_topology_relation_is_vendor_neutral(make_graph):
    """多厂商设备混合：关系真实性只由图边决定，与厂商型号无关。"""
    spec = _spec(["R1", "SW1", "SW2"],
                 [("R1", "SW1", "lldp"), ("SW1", "SW2", "lldp")],
                 parents={"SW1": "R1", "SW2": "SW1"},
                 models={"R1": "AR2220", "SW1": "S5700", "SW2": "S3700"})
    graph = make_graph("g2-vendor", spec)
    assert graph.direction()["status"] == "known"
    assert graph.roots() == ["R1"]
    assert graph.children("SW1") == ["SW2"]


# ---------------------------------------------------------------- 下游一致性

def test_validate_outputs_relation_warning_code(make_facts):
    """validate 输出与图一致的统一 relation code。"""
    from core import topology_validate as tv

    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "A"})
    report = tv.validate(facts=make_facts("g2-validate", spec))
    codes = {i["code"] for i in report["issues"]}
    assert REL_EDGE_MISSING in codes
    assert report["ok"] is True   # 提示级，不阻断


def test_impact_and_redundancy_share_direction_code(make_facts):
    """impact / redundancy 消费同一套 direction code。"""
    from core import topology_impact as ti
    from core import topology_redundancy as tr

    spec = _spec(["A", "B", "C"],
                 [("A", "B", "lldp"), ("B", "C", "lldp")],
                 parents={"B": "A", "C": "A"})
    facts = make_facts("g2-downstream", spec)
    impact = ti.device_impact("B", facts=facts)
    redundancy = tr.analyze(facts=facts)
    assert impact["direction_status"] == redundancy["direction_status"]
    assert impact["relation_codes"] == redundancy["relation_codes"]
    assert REL_EDGE_MISSING in impact["relation_codes"]
