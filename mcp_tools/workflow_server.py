"""网络自动化工作流 MCP 服务端（fixplan2 Phase 9）：给 Agent 一个「跑流程」的出口。

与 data-report 的区别
--------------------
- ``data-report`` 导出的是**已经发生**的会话数据（日志/历史/实验报告）；
- 本服务端执行的是**现在要做**的只读巡检流程（台账→连通→信息→配置→差异→拓扑→报告），
  产出可追溯的巡检报告。

本文件只是注册中心：建 FastMCP 实例 + 装配 mcp_tools/tools/ 下的单工具模块。
工具实现不在这里（一个工具一个文件）。

工具列表：
    tools/run_patrol_workflow.py  run_patrol_workflow([devices, session, timeout])
        执行只读巡检工作流，返回逐步结论与报告路径

运行方式（stdio，由 MCP 客户端拉起）：
    python mcp_tools/workflow_server.py
"""
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("Network-Workflow")

# ---------------------------------------------------------------- 工具装配
from mcp_tools.tools.run_patrol_workflow import run_patrol_workflow  # noqa: E402

mcp.tool(run_patrol_workflow)


if __name__ == "__main__":
    mcp.run(transport="stdio")
