"""Phase 10 变更比较测试：基线、去重、结构化差异、会话隔离。"""
from core import topology_change as tc
from core import topology_history


def test_first_compare_creates_baseline(write_topo, lab_chain):
    write_topo("c-base", lab_chain)
    result = tc.compare("c-base")
    assert result["ok"] is True
    assert result["baseline_created"] is True
    assert result["changed"] is False
    assert "基线" in result["note"]
    assert len(topology_history.versions("c-base")) == 1


def test_same_snapshot_twice_is_unchanged(write_topo, lab_chain):
    write_topo("c-same", lab_chain)
    tc.compare("c-same")
    result = tc.compare("c-same")
    assert result["baseline_created"] is False
    assert result["changed"] is False
    assert "无变化" in tc.summarize(result)
    assert len(topology_history.versions("c-same")) == 1      # 内容相同不重复归档


def test_removed_link_is_detected(write_topo, lab_chain):
    write_topo("c-link", lab_chain)
    tc.compare("c-link")
    lab_chain["links"] = [l for l in lab_chain["links"]
                          if {l["a_device"], l["b_device"]} != {"SW1", "SW2"}]
    write_topo("c-link", lab_chain)
    result = tc.compare("c-link")
    assert result["changed"] is True
    assert result["summary"]["links_removed"] == 1
    assert result["devices"]["removed"] == []
    assert any("删除 1 条链路" in n for n in result["impact"]["notes"])


def test_interface_change_is_not_add_remove(write_topo, lab_chain):
    """换端口是「链路端口变化」，不该被算成删一条加一条。"""
    write_topo("c-if", lab_chain)
    tc.compare("c-if")
    lab_chain["links"][1]["a_interface"] = "GE0/0/9"
    write_topo("c-if", lab_chain)
    result = tc.compare("c-if")
    assert result["summary"]["links_interface_changed"] == 1
    assert result["summary"]["links_added"] == 0
    assert result["summary"]["links_removed"] == 0
    detail = result["links"]["interface_changed"][0]
    assert detail["before"] != detail["after"]


def test_ip_change_is_detected(write_topo, lab_triangle):
    write_topo("c-ip", lab_triangle)
    tc.compare("c-ip")
    lab_triangle["results"][0]["raw"]["interfaces"] = "GE0/0/0   10.0.0.250   up   up"
    write_topo("c-ip", lab_triangle)
    result = tc.compare("c-ip")
    changed = result["interfaces"]["ip_changed"]
    assert changed and changed[0]["before"] == "10.0.0.254"
    assert changed[0]["after"] == "10.0.0.250"
    assert result["summary"]["subnets_removed"] == 1
    assert result["summary"]["subnets_added"] == 1


def test_vlan_change_is_detected(write_topo, lab_triangle):
    write_topo("c-vlan", lab_triangle)
    tc.compare("c-vlan")
    lab_triangle["results"][1]["raw"]["mac"] = (
        "00e0-fc12-3456   10/-/-   GE0/0/1   dynamic\n"
        "00e0-fc12-9999   20/-/-   GE0/0/2   dynamic\n"
        "00e0-fc12-7777   10/-/-   GE0/0/3   dynamic")
    write_topo("c-vlan", lab_triangle)
    result = tc.compare("c-vlan")
    assert result["vlans"]["added"] == ["20"]
    changed = result["vlans"]["ports_changed"][0]
    assert changed["vlan"] == "10"
    assert changed["added"] == ["SW1:GE0/0/3"]


def test_added_device_is_detected(write_topo, lab_chain):
    write_topo("c-dev", lab_chain)
    tc.compare("c-dev")
    lab_chain["devices"].append("SW3")
    lab_chain["results"].append({"name": "SW3", "ok": True, "sysname": "SW3",
                                 "model": "S3700", "version": "", "raw": {}})
    lab_chain["links"].append({"a_device": "SW1", "a_interface": "GE0/0/2",
                               "b_device": "SW3", "b_interface": "GE0/0/24",
                               "evidence": "lldp", "confidence": "high"})
    write_topo("c-dev", lab_chain)
    result = tc.compare("c-dev")
    assert [d["name"] for d in result["devices"]["added"]] == ["SW3"]
    assert result["summary"]["links_added"] == 1


def test_baseline_is_per_session(write_topo, lab_chain, lab_triangle):
    write_topo("c-a", lab_chain)
    tc.compare("c-a")
    write_topo("c-b", lab_triangle)
    result = tc.compare("c-b")
    assert result["baseline_created"] is True       # 不拿 A 会话的基线比较
    assert topology_history.versions("c-a") and topology_history.versions("c-b")


def test_compare_without_snapshot_returns_error():
    result = tc.compare("c-none")
    assert result["ok"] is False
    assert result["error_code"] == "unavailable_snapshot"


def test_purge_session_removes_archives(write_topo, lab_chain):
    from core.topology_repository import TopologyRepository

    write_topo("c-purge", lab_chain)
    tc.compare("c-purge")
    assert topology_history.versions("c-purge")
    TopologyRepository().purge_session("c-purge")
    assert topology_history.versions("c-purge") == []


def test_summarize_lists_changed_dimensions(write_topo, lab_chain):
    write_topo("c-text", lab_chain)
    tc.compare("c-text")
    lab_chain["links"] = lab_chain["links"][:2]
    write_topo("c-text", lab_chain)
    text = tc.summarize(tc.compare("c-text"))
    assert "拓扑发生变化" in text
    assert "删除链路 1" in text
