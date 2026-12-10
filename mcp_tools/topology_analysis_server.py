"""拓扑分析 MCP 服务端（fixplan2 Phase 10）：影响分析、路径、冗余、变更比较。

本文件只做**注册中心**（与其它服务端一致）：建 FastMCP 实例，装配
`mcp_tools/tools/` 下的单工具模块。工具实现不在这里，一个工具一个文件。

与 topology_server（泛洪发现）的分工：
    发现服务端负责「把拓扑探出来」（连接设备、下发 display 命令、落快照）；
    分析服务端负责「在已有快照上推理」（影响范围、路径、冗余、变更对比）。
    分析工具全部**只读离线**：不连设备、不下发任何命令。

工具列表（实现文件 → 工具名）：
    tools/validate_topology.py          validate_topology(session)
        分析前的数据校验（归属/重复/孤立/缺接口/过期）
    tools/analyze_device_impact.py      analyze_device_impact(device, session, max_hops)
        设备失效影响（已确认 / 推测 / 无法判断 三分）
    tools/analyze_link_impact.py        analyze_link_impact(a_device, b_device, session)
        链路中断影响
    tools/find_network_path.py          find_network_path(source, target, session, avoid)
        逐跳路径（可绕开指定设备）
    tools/analyze_redundancy.py         analyze_redundancy(session, focus)
        单点故障 / 链路备份 / 分区风险
    tools/compare_topology_snapshots.py compare_topology_snapshots(session)
        变更前后对比（基线由本会话归档快照提供）

数据来源一律是 `core.topology_facts.load_facts(session)`：
只读**本会话**的快照，没有就报没有，绝不回落全局快照。
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("Network-Topology-Analysis")

# ---------------------------------------------------------------- 工具装配
from mcp_tools.tools.analyze_device_impact import (  # noqa: E402
    analyze_device_impact,
)
from mcp_tools.tools.analyze_link_impact import analyze_link_impact  # noqa: E402
from mcp_tools.tools.analyze_redundancy import analyze_redundancy  # noqa: E402
from mcp_tools.tools.compare_topology_snapshots import (  # noqa: E402
    compare_topology_snapshots,
)
from mcp_tools.tools.find_network_path import find_network_path  # noqa: E402
from mcp_tools.tools.validate_topology import validate_topology  # noqa: E402

mcp.tool(validate_topology)
mcp.tool(analyze_device_impact)
mcp.tool(analyze_link_impact)
mcp.tool(find_network_path)
mcp.tool(analyze_redundancy)
mcp.tool(compare_topology_snapshots)


if __name__ == "__main__":
    mcp.run(transport="stdio")
