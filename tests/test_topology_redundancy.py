"""Phase 10 冗余分析测试：单点、备份路径、伪冗余风险、聚焦范围。"""
from core import topology_redundancy as tr


def _spec(devices, links, parents=None):
    return {"devices": list(devices),
            "links": [{"a_device": a, "a_interface": ai, "b_device": b,
                       "b_interface": bi, "evidence": ev, "confidence": "high"}
                      for a, b, ai, bi, ev in links],
            "parents": parents or {},
            "levels": {d: i for i, d in enumerate(devices)},
            "roles": {}, "results": [{"name": d, "ok": True, "sysname": d,
                                      "model": "S5700", "version": "", "raw": {}}
                                     for d in devices]}


def test_chain_has_single_points(make_facts, lab_chain):
    facts = make_facts("r-chain", lab_chain)
    result = tr.analyze(facts=facts)
    points = {p["name"]: p for p in result["single_points"]}
    assert set(points) == {"SW1", "SW2"}
    assert points["SW1"]["cut_off"] == ["PC1", "SW2"]
    assert result["partition_risk"] is True


def test_ring_has_no_single_point(make_facts):
    spec = _spec(["A", "B", "C", "D"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp"),
                  ("C", "D", "GE2", "GE1", "lldp"),
                  ("D", "A", "GE2", "GE2", "lldp")])
    facts = make_facts("r-ring", spec)
    result = tr.analyze(facts=facts)
    assert result["single_points"] == []
    assert result["partition_risk"] is False


def test_link_without_backup(make_facts, lab_chain):
    facts = make_facts("r-nobak", lab_chain)
    result = tr.analyze(facts=facts)
    link = next(l for l in result["redundant_links"]
                if {l["a"], l["b"]} == {"AR1", "SW1"})
    assert link["has_backup"] is False
    assert link["alternatives"] == 0
    assert "无备份" in link["verdict"]


def test_triangle_link_has_verified_backup(make_facts, lab_triangle):
    facts = make_facts("r-bak", lab_triangle)
    result = tr.analyze(facts=facts)
    link = next(l for l in result["redundant_links"]
                if {l["a"], l["b"]} == {"SW1", "SW2"})
    assert link["has_backup"] is True
    assert link["verified"] is False            # 替代路径经过 MAC 推导链路
    assert "待验证" in link["verdict"]


def test_mac_only_backup_is_marked_unverified(make_facts):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("A", "C", "GE2", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE2", "mac")])
    facts = make_facts("r-mac", spec)
    result = tr.analyze(facts=facts)
    link = next(l for l in result["redundant_links"]
                if {l["a"], l["b"]} == {"A", "B"})
    assert link["has_backup"] is True
    assert link["verified"] is False
    assert "待验证" in link["verdict"]


def test_backup_through_single_point_is_flagged(make_facts):
    """替代路径经过单点设备时，要明确说「该设备挂了备份同时失效」。"""
    spec = _spec(["A", "B", "C", "PC"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("A", "C", "GE2", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE2", "lldp"),
                  ("C", "PC", "GE3", "ETH0", "lldp")],
                 parents={"B": "A", "C": "A", "PC": "C"})
    facts = make_facts("r-risk", spec)
    result = tr.analyze(facts=facts)
    link = next(l for l in result["redundant_links"]
                if {l["a"], l["b"]} == {"A", "B"})
    assert link["has_backup"] is True
    assert "risk" in link
    assert "C" in link["risk"]


def test_focus_limits_scope(make_facts, lab_chain):
    facts = make_facts("r-focus", lab_chain)
    result = tr.analyze(focus="SW1", facts=facts)
    assert result["scope"]["focus"] == "SW1"
    assert [p["name"] for p in result["single_points"]] == ["SW1"]
    for link in result["redundant_links"]:
        assert "SW1" in {link["a"], link["b"]}


def test_unknown_focus_is_refused(make_facts, lab_chain):
    facts = make_facts("r-badfocus", lab_chain)
    result = tr.analyze(focus="NOPE", facts=facts)
    assert result["ok"] is False
    assert "SW1" in result["candidates"]


def test_over_dependency_lists_hubs(make_facts, lab_triangle):
    facts = make_facts("r-hub", lab_triangle)
    result = tr.analyze(facts=facts)
    assert result["over_dependency"][0]["name"] == "SW1"
    assert result["over_dependency"][0]["degree"] == 3


def test_limitations_are_explicit(make_facts, lab_chain):
    facts = make_facts("r-limit", lab_chain)
    result = tr.analyze(facts=facts)
    assert any("STP" in x for x in result["limitations"])
    assert "局限" in tr.summarize(result)


def test_without_snapshot_returns_error():
    result = tr.analyze(session="r-none")
    assert result["ok"] is False
    assert result["error_code"] == "unavailable_snapshot"


def test_no_direction_chain_reports_split_not_downstream(make_facts):
    spec = _spec(["A", "B", "C"],
                 [("A", "B", "GE1", "GE1", "lldp"),
                  ("B", "C", "GE2", "GE1", "lldp")])
    result = tr.analyze(facts=make_facts("r-no-direction", spec))
    point = result["single_points"][0]
    assert result["direction_status"] == "direction_unknown"
    assert point["name"] == "B"
    assert point["cut_off"] == []
    assert point["split_components"] == [["A"], ["C"]]
    assert "方向证据不足" in point["basis"]
    assert "方向未知" in tr.summarize(result)
