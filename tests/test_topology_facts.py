"""Phase 10 事实层测试：归属校验、过期处理、出处标注、不回退全局快照。"""
import json

import pytest

from core import topology_facts as tf
from core.topology_facts import (SnapshotUnavailable, SnapshotUntrusted,
                                 facts_from_data, load_facts)


def _write_global(tmp_path, monkeypatch, spec):
    """把快照写到「全局」路径，验证会话没快照时**不会**读它。"""
    from core import topology_flood

    path = tmp_path / "global_topology.json"
    path.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(topology_flood, "SNAPSHOT_PATH", path)
    return path


def test_load_facts_reads_session_snapshot(write_topo, lab_triangle):
    write_topo("f-s1", lab_triangle)
    facts = load_facts("f-s1")
    assert set(facts.nodes) == {"AR1", "SW1", "SW2", "SW3", "PC9"}
    assert len(facts.edges) == 5
    node = facts.nodes["SW1"]
    assert node["name"] == "SW1"
    assert node["observation"]["verified"] is True
    assert node["observation"]["confidence"] == "high"
    edge = next(e for e in facts.edges if e["evidence"] == "mac")
    assert edge["observation"]["verified"] is False


def test_missing_session_snapshot_does_not_fall_back_to_global(
        tmp_path, monkeypatch, lab_triangle):
    """会话没快照就是没有：全局快照是 CLI/历史数据，不能当会话结论。"""
    _write_global(tmp_path, monkeypatch, lab_triangle)
    with pytest.raises(SnapshotUnavailable) as exc:
        load_facts("no-such-session")
    assert "拓扑发现" in str(exc.value)


def test_legacy_snapshot_is_refused(write_topo, lab_triangle):
    write_topo("f-legacy", lab_triangle, legacy=True)
    with pytest.raises(SnapshotUntrusted) as exc:
        load_facts("f-legacy")
    assert exc.value.code == "legacy_snapshot"


def test_session_mismatch_is_refused(write_topo, lab_triangle):
    write_topo("f-s2", lab_triangle, session_id="someone-else")
    with pytest.raises(SnapshotUntrusted) as exc:
        load_facts("f-s2")
    assert exc.value.code == "session_mismatch"


def test_workspace_mismatch_is_refused(write_topo, lab_triangle):
    write_topo("f-s3", lab_triangle, workspace="ws-other")
    with pytest.raises(SnapshotUntrusted) as exc:
        load_facts("f-s3", workspace_id="default")
    assert exc.value.code == "workspace_mismatch"


def test_snapshot_older_than_a_week_is_refused(write_topo, lab_triangle):
    write_topo("f-old", lab_triangle, age_min=8 * 24 * 60)
    with pytest.raises(SnapshotUntrusted) as exc:
        load_facts("f-old")
    assert exc.value.code == "stale_snapshot"


def test_snapshot_older_than_a_day_is_low_confidence(write_topo, lab_triangle):
    write_topo("f-stale", lab_triangle, age_min=26 * 60)
    facts = load_facts("f-stale")
    assert facts.confidence_floor() == "low"
    assert any("低置信" in w for w in facts.warnings)


def test_interfaces_and_subnets_are_explicitly_unknown_mask(write_topo, lab_triangle):
    """掩码没采集到就写「掩码未知」，不能按 /24 猜一个网段出来。"""
    # ARP 落在有三层地址的口上，才能把邻居挂到对应网段
    lab_triangle["results"][1]["raw"]["arp"] = \
        "10.0.0.9   00e0-fc12-3456   I -S   GE0/0/24"
    write_topo("f-net", lab_triangle)
    facts = load_facts("f-net")
    sw1 = facts.nodes["SW1"]
    assert sw1["interfaces"]["GE0/0/24"]["ip"] == "10.0.0.1"
    assert sw1["interfaces"]["GE0/0/1"]["ip"] == ""      # unassigned
    subnet = next(s for s in facts.subnets if s["device"] == "SW1")
    assert subnet["prefix"] is None
    assert "掩码未知" in subnet["label"]
    assert subnet["peers"] == ["10.0.0.9"]               # ARP 邻居
    assert subnet["observation"]["confidence"] == "low"


def test_vlans_come_from_mac_table(write_topo, lab_triangle):
    write_topo("f-vlan", lab_triangle)
    facts = load_facts("f-vlan")
    assert facts.vlans == {"10": {"SW1": ["GE0/0/1"]}}


def test_dangling_edge_is_dropped_and_reported(write_topo, lab_triangle):
    lab_triangle["links"].append(
        {"a_device": "SW1", "a_interface": "GE0/0/9",
         "b_device": "ghost", "b_interface": "GE0/0/1", "evidence": "lldp"})
    lab_triangle["links"].append(
        {"a_device": "SW1", "a_interface": "GE0/0/9",
         "b_device": "SW1", "b_interface": "GE0/0/9", "evidence": "lldp"})
    write_topo("f-drop", lab_triangle)
    facts = load_facts("f-drop")
    assert len(facts.edges) == 5
    reasons = " ".join(x["reason"] for x in facts.dropped_edges)
    assert "自环" in reasons
    assert "端点不在" in reasons
    assert any("剔除" in w for w in facts.warnings)


def test_facts_from_data_requires_meta_when_not_legacy():
    with pytest.raises(SnapshotUntrusted):
        facts_from_data({"devices": []}, session="s", workspace_id="default")
