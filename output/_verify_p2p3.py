"""P2-03 / P2-04 / P3-01 / P3-02 真实 MCP 复测（临时脚本，位于 output/ 不入库）。"""
import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp_tools.client import McpHub  # noqa: E402


async def one_cycle():
    t0 = time.time()
    hub = McpHub()
    await hub.__aenter__()
    connect = time.time() - t0
    out = {
        "connect_seconds": round(connect, 2),
        "servers": hub.connected_servers,
        "failed": hub.failed_servers,
        "tool_count": len(hub.tools),
    }
    t1 = time.time()
    await hub.refresh_tools()
    out["refresh_seconds"] = round(time.time() - t1, 2)

    p301 = {}
    for name in ("analyze_device_impact", "analyze_link_impact", "find_network_path"):
        p301[name] = await hub.call_tool(name, {}, session="")
    out["p3_01_empty_identity"] = p301

    p101 = {}
    for name in ("workflow_report_overview", "export_workflow_report", "list_device_manuals"):
        p101[name] = await hub.call_tool(name, {}, session="")
    out["p1_regression_empty_identity"] = p101

    out["list_device_manuals_with_session"] = (
        await hub.call_tool("list_device_manuals", {}, session="verify-realc-01")
    ).splitlines()[0]

    await hub.__aexit__(None, None, None)
    return out


async def main():
    cycles = [await one_cycle() for _ in range(3)]
    reports = json.loads(Path(ROOT / "output" / "p2p3_verify.json").read_text(encoding="utf-8"))
    reports["cycles"] = cycles
    reports["best_connect_seconds"] = min(c["connect_seconds"] for c in cycles)
    Path(ROOT / "output" / "p2p3_verify.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    reports = {}
    Path(ROOT / "output" / "p2p3_verify.json").write_text(
        json.dumps(reports, ensure_ascii=False, indent=2), encoding="utf-8")
    asyncio.run(main())
