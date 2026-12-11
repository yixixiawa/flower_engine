"""Phase 10 数据校验测试：阻断/提示两档，以及「不可信就不分析」。"""
from core import topology_validate as tv


def _codes(report):
    return {i["code"] for i in report["issues"]}


def test_clean_snapshot_passes(make_facts, lab_triangle):
    facts = make_facts("v-ok", lab_triangle)
    report = tv.validate(facts=facts)
    assert report["ok"] is True
    assert report["trusted"] is True
    assert report["stats"]["nodes"] == 5
    assert report["stats"]["edges"] == 5
    assert report["stats"]["components"] == 1
    assert report["stats"]["evidence"]["lldp"] == 4
    assert "通过" in tv.summarize(report)


def test_duplicate_name_is_reported(make_facts, lab_triangle):
    """同名不同 id：能分析，但必须用 id 指定，否则「影响 SW1」有歧义。"""
    lab_triangle["devices"].append("10.0.0.7:2001")
    lab_triangle["results"].append({"name": "10.0.0.7:2001", "ok": True,
                                    "sysname": "SW1", "model": "S5700",
                                    "version": "", "raw": {}})
    facts = make_facts("v-dup", lab_triangle)
    report = tv.validate(facts=facts)
    assert "duplicate_name" in _codes(report)
    assert report["ok"] is True                    # 提示级，不阻断
    dup = next(i for i in report["issues"] if i["code"] == "duplicate_name")
    assert dup["severity"] == "warning"


def test_isolated_node_is_reported(make_facts, lab_triangle):
    lab_triangle["devices"].append("LOOSE")
    lab_triangle["results"].append({"name": "LOOSE", "ok": True, "sysname": "LOOSE",
                                    "model": "S5700", "version": "", "raw": {}})
    facts = make_facts("v-iso", lab_triangle)
    report = tv.validate(facts=facts)
    assert "isolated_node" in _codes(report)
    assert report["stats"]["isolated"] == 1
    assert report["stats"]["components"] == 2


def test_missing_interface_is_reported(make_facts, lab_triangle):
    lab_triangle["links"][0]["b_interface"] = ""
    facts = make_facts("v-if", lab_triangle)
    report = tv.validate(facts=facts)
    assert "missing_interface" in _codes(report)


def test_duplicate_edge_is_reported_as_possible_aggregation(make_facts, lab_triangle):
    lab_triangle["links"].append({"a_device": "SW1", "a_interface": "GE0/0/3",
                                  "b_device": "SW2", "b_interface": "GE0/0/3",
                                  "evidence": "lldp", "confidence": "high"})
    facts = make_facts("v-agg", lab_triangle)
    report = tv.validate(facts=facts)
    assert "duplicate_edge" in _codes(report)
    detail = next(i for i in report["issues"] if i["code"] == "duplicate_edge")
    assert "聚合" in detail["detail"]


def test_stale_snapshot_is_warning_not_blocking(make_facts, lab_triangle):
    facts = make_facts("v-stale", lab_triangle, age_min=30 * 60)
    report = tv.validate(facts=facts)
    assert "stale_snapshot" in _codes(report)
    assert report["ok"] is True


def test_unreachable_device_is_reported(make_facts, lab_triangle):
    lab_triangle["results"][2]["ok"] = False
    lab_triangle["results"][2]["error"] = "登录超时"
    facts = make_facts("v-unreach", lab_triangle)
    report = tv.validate(facts=facts)
    issue = next(i for i in report["issues"] if i["code"] == "unreachable_device")
    assert "登录超时" in issue["detail"]


def test_untrusted_snapshot_blocks_analysis(write_topo, lab_triangle):
    write_topo("v-bad", lab_triangle, legacy=True)
    report = tv.validate(session="v-bad")
    assert report["ok"] is False
    assert report["trusted"] is False
    assert "legacy_snapshot" in _codes(report)
    assert "不可分析" in tv.summarize(report)


def test_missing_snapshot_blocks_analysis():
    report = tv.validate(session="v-none")
    assert report["ok"] is False
    assert "unavailable_snapshot" in _codes(report)


def test_empty_snapshot_is_blocking(make_facts):
    spec = {"devices": [], "links": [], "results": [], "parents": {},
            "levels": {}, "roles": {}}
    facts = make_facts("v-empty", spec)
    report = tv.validate(facts=facts)
    assert report["ok"] is False
    assert "no_nodes" in _codes(report)


def test_unknown_link_evidence_is_reported(make_facts, lab_triangle):
    lab_triangle["links"] = [{"a_device": "AR1", "a_interface": "GE0/0/0",
                              "b_device": "SW1", "b_interface": "GE0/0/24"}]
    report = tv.validate(facts=make_facts("v-unknown-evidence", lab_triangle))
    assert "unknown_link_evidence" in _codes(report)
    assert report["confidence"] == "low"


def test_unknown_age_is_reported_and_low_confidence(make_facts, lab_triangle):
    facts = make_facts("v-no-age", lab_triangle)
    facts.age_min = None
    report = tv.validate(facts=facts)
    assert "freshness_unknown" in _codes(report)
    assert report["freshness"] == "unknown"
    assert report["confidence"] == "low"


def test_missing_direction_is_reported_without_blocking(make_facts, lab_triangle):
    lab_triangle["parents"] = {}
    report = tv.validate(facts=make_facts("v-no-direction", lab_triangle))
    assert "direction_unknown" in _codes(report)
    assert report["direction_status"] == "direction_unknown"
    assert report["ok"] is True
