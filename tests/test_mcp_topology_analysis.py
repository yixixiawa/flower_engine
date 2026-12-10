"""Phase 10 MCP 工具行为测试：返回可读文本、不抛异常、失败要说明原因。"""
from mcp_tools.tools.analyze_device_impact import analyze_device_impact
from mcp_tools.tools.analyze_link_impact import analyze_link_impact
from mcp_tools.tools.analyze_redundancy import analyze_redundancy
from mcp_tools.tools.compare_topology_snapshots import compare_topology_snapshots
from mcp_tools.tools.find_network_path import find_network_path
from mcp_tools.tools.validate_topology import validate_topology


def test_validate_tool_reports_stats(write_topo, lab_triangle):
    write_topo("t-val", lab_triangle)
    text = validate_topology(session="t-val")
    assert "拓扑校验" in text
    assert "设备 5 台" in text
    assert "VLAN 1 个" in text


def test_device_impact_tool_keeps_three_buckets(write_topo, lab_triangle):
    write_topo("t-dev", lab_triangle)
    text = analyze_device_impact("SW1", session="t-dev")
    assert "SW1 失效影响" in text
    assert "已确认" in text and "推测" in text
    assert "关联网段" in text or "路径依据" in text


def test_link_impact_tool_explains_missing_link(write_topo, lab_triangle):
    write_topo("t-link", lab_triangle)
    text = analyze_link_impact("AR1", "SW2", session="t-link")
    assert "没有" in text
    assert "SW1" in text            # 给出可选的邻居，方便改查


def test_find_path_tool_lists_hops(write_topo, lab_triangle):
    write_topo("t-path", lab_triangle)
    text = find_network_path("PC9", "AR1", session="t-path")
    assert "3 跳" in text
    assert "PC9[" in text and "AR1[" in text


def test_find_path_tool_supports_avoid(write_topo, lab_triangle):
    write_topo("t-avoid", lab_triangle)
    text = find_network_path("SW2", "AR1", session="t-avoid", avoid="SW1")
    assert "没有路径" in text
    assert "绕开 SW1" in text


def test_find_path_tool_rejects_unknown_avoid(write_topo, lab_triangle):
    write_topo("t-avoid2", lab_triangle)
    text = find_network_path("SW2", "AR1", session="t-avoid2", avoid="NOPE")
    assert "不在快照中" in text


def test_redundancy_tool_reports_single_points(write_topo, lab_triangle):
    write_topo("t-red", lab_triangle)
    text = analyze_redundancy(session="t-red")
    assert "单点故障" in text
    assert "链路冗余" in text
    assert "局限" in text


def test_compare_tool_creates_baseline_then_detects_change(write_topo, lab_chain):
    write_topo("t-cmp", lab_chain)
    first = compare_topology_snapshots(session="t-cmp")
    assert "基线" in first
    lab_chain["links"] = lab_chain["links"][:2]
    write_topo("t-cmp", lab_chain)
    second = compare_topology_snapshots(session="t-cmp")
    assert "拓扑发生变化" in second
    assert "删除链路 1" in second


def test_tools_without_snapshot_return_text_not_exception():
    assert "不可分析" in validate_topology(session="t-none")
    assert "分析未完成" in analyze_device_impact("SW1", session="t-none")
    assert "无法查询路径" in find_network_path("A", "B", session="t-none")
    assert "冗余分析未完成" in analyze_redundancy(session="t-none")
    assert "比较未完成" in compare_topology_snapshots(session="t-none")
