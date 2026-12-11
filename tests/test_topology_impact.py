"""Phase 10 故障影响分析测试：三分结论、歧义处理、替代路径提示。"""
from core import topology_impact as ti


def _names(items):
    return [i.get("name") for i in items]


def test_device_impact_splits_confirmed_and_suspected(make_facts, lab_triangle):
    facts = make_facts("i-dev", lab_triangle)
    result = ti.device_impact("SW1", facts=facts)
    assert result["ok"] is True
    assert result["target"]["name"] == "SW1"
    assert _names(result["confirmed"]) == ["AR1", "SW2", "SW3"]
    assert all(c["confidence"] == "high" for c in result["confirmed"])
    # PC9 只能靠「移除后失去上行」推出来，属于推测
    assert "PC9" in _names(result["suspected"])
    # 快照含一条 MAC 推导链路：局部 LLDP 结论仍可高置信，但整体必须取最低证据。
    assert result["confidence"] == "medium"
    assert set(result["cut_off"]) == {"PC9", "SW2", "SW3"}


def test_device_impact_on_leaf_has_no_cut_off(make_facts, lab_triangle):
    facts = make_facts("i-leaf", lab_triangle)
    result = ti.device_impact("PC9", facts=facts)
    assert _names(result["confirmed"]) == ["SW2"]
    assert result["cut_off"] == []
    # PC9 没有接口回显 → 网段影响必须明确说「无法判断」
    assert any(u["what"] == "受影响网段/VLAN" for u in result["unknown"])


def test_mac_derived_neighbor_is_suspected(make_facts, lab_triangle):
    facts = make_facts("i-mac", lab_triangle)
    result = ti.device_impact("SW3", facts=facts)
    assert _names(result["confirmed"]) == ["SW1"]
    suspect = next(s for s in result["suspected"] if s["name"] == "SW2")
    assert "MAC" in suspect["reason"]


def test_ambiguous_device_name_is_refused(make_facts, lab_triangle):
    lab_triangle["devices"].append("10.0.0.7:2001")
    lab_triangle["results"].append({"name": "10.0.0.7:2001", "ok": True,
                                    "sysname": "SW1", "model": "S5700",
                                    "version": "", "raw": {}})
    facts = make_facts("i-dup", lab_triangle)
    result = ti.device_impact("SW1", facts=facts)
    assert result["ok"] is False
    assert len(result["candidates"]) == 2        # 不许猜，列出来让人指定


def test_unknown_device_lists_available(make_facts, lab_triangle):
    facts = make_facts("i-miss", lab_triangle)
    result = ti.device_impact("SW99", facts=facts)
    assert result["ok"] is False
    assert "AR1" in result["candidates"]
    assert "分析未完成" in ti.summarize(result)


def test_link_impact_reports_lost_uplink(make_facts, lab_triangle):
    facts = make_facts("i-link", lab_triangle)
    result = ti.link_impact("AR1", "SW1", facts=facts)
    assert result["ok"] is True
    assert result["links"][0]["a_if"] == "GE0/0/0"
    assert set(result["cut_off"]) == {"PC9", "SW2", "SW3"}
    assert any("失去上行" in n for n in result["notes"])
    # 端点自己不当「被切走」重复计数
    assert "SW1" not in result["cut_off"]


def test_link_impact_notes_alternative_path(make_facts, lab_triangle):
    facts = make_facts("i-alt", lab_triangle)
    result = ti.link_impact("SW1", "SW2", facts=facts)
    assert result["cut_off"] == []
    assert any("替代路径" in n for n in result["notes"])


def test_link_not_discovered_is_refused(make_facts, lab_triangle):
    facts = make_facts("i-nolink", lab_triangle)
    result = ti.link_impact("AR1", "SW2", facts=facts)
    assert result["ok"] is False
    assert "没有" in result["error"]
    assert "SW1" in result["candidates"]          # AR1 的邻居，方便改查


def test_stale_snapshot_downgrades_confidence(make_facts, lab_triangle):
    facts = make_facts("i-stale", lab_triangle, age_min=30 * 60)
    result = ti.device_impact("SW1", facts=facts)
    assert result["confidence"] == "low"
    assert any("低置信" in w for w in result["warnings"])


def test_impact_without_snapshot_returns_error():
    result = ti.device_impact("SW1", session="i-none")
    assert result["ok"] is False
    assert result["error_code"] == "unavailable_snapshot"


def test_summarize_keeps_three_buckets(make_facts, lab_triangle):
    facts = make_facts("i-text", lab_triangle)
    text = ti.summarize(ti.device_impact("SW1", facts=facts))
    assert "已确认" in text and "推测" in text
    assert "置信度" in text


def _no_direction_chain(make_facts):
    return make_facts("i-no-direction", {
        "devices": ["A", "B", "C"], "parents": {}, "levels": {}, "roles": {},
        "links": [
            {"a_device": "A", "a_interface": "GE1", "b_device": "B",
             "b_interface": "GE1", "evidence": "lldp", "confidence": "high"},
            {"a_device": "B", "a_interface": "GE2", "b_device": "C",
             "b_interface": "GE1", "evidence": "lldp", "confidence": "high"},
        ],
        "results": [{"name": n, "ok": True, "sysname": n, "model": "S5700",
                     "version": "", "raw": {}} for n in ("A", "B", "C")],
    })


def test_device_impact_without_direction_only_reports_components(make_facts):
    result = ti.device_impact("B", facts=_no_direction_chain(make_facts))
    assert result["direction_status"] == "direction_unknown"
    assert result["cut_off"] == []
    assert result["components_after"] == [["A"], ["C"]]
    assert any(u["what"] == "上下游方向" for u in result["unknown"])
    assert not any("失去上行" in s["reason"] for s in result["suspected"])
    assert "方向未知" in ti.summarize(result)


def test_link_impact_without_direction_only_reports_components(make_facts):
    result = ti.link_impact("A", "B", facts=_no_direction_chain(make_facts))
    assert result["direction_status"] == "direction_unknown"
    assert result["cut_off"] == []
    # 断开 A-B 后 A 孤立，B-C 仍相连；这是图论事实，与上下游方向无关。
    assert result["components_after"] == [["B", "C"], ["A"]]
    assert any(u["what"] == "上下游方向" for u in result["unknown"])


def test_unknown_evidence_link_is_not_confirmed_direct(make_facts, lab_triangle):
    lab_triangle["links"] = [{"a_device": "AR1", "a_interface": "GE0/0/0",
                              "b_device": "SW1", "b_interface": "GE0/0/24"}]
    facts = make_facts("i-unknown-evidence", lab_triangle)
    result = ti.link_impact("AR1", "SW1", facts=facts)
    assert result["confirmed"] == []
    assert result["suspected"]
    assert result["confidence"] == "low"
    assert any(u["what"] == "链路是否真实存在" for u in result["unknown"])
