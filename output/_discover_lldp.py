"""LLDP 邻接发现（只用 flower_engine 自己的 MCP 工具链 + 确认通道）。

对 2000-2020 每台设备：sysname 设为临时唯一名 DEV<port> → lldp enable → 读邻居表。
临时名只为让 LLDP 回显能区分邻居（VRP LLDP brief 只显示 sysname）。
"""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import os
os.environ["NETWORKCLAW_LAB_MODE"] = "1"

from core import confirmation, session_skills
from mcp_tools.client import DEFAULT_SERVERS, McpHub

HOST = "192.168.183.151"
PORTS = list(range(2000, 2021))
OUT = ROOT / "output" / "lldp_scan.json"


async def run_cmd(hub, sid, port: int, command: str) -> str:
    args = {"command": command, "host": HOST, "port": port,
            "username": "admin", "password": "admin", "timeout": 25}
    r = await hub.call_tool("exec_telnet_command", args, session=sid)
    text = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
    m = re.search(r"__NETWORKCLAW_CONFIRM__(\{.*?\})\s*$", text, re.S)
    if m:
        req = json.loads(m.group(1))
        token = confirmation.approve_request(str(req.get("request_id", "")))
        tok_args = dict(args, confirmation_token=token or "")
        r = await hub.call_tool("exec_telnet_command", tok_args, session=sid)
        text = r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)
    return text


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    result: dict = {}
    phase1 = {}
    async with McpHub(DEFAULT_SERVERS) as hub:
        for port in PORTS:
            setup = await run_cmd(
                hub, sid, port,
                f"system-view ; sysname DEV{port} ; lldp enable ; quit")
            ok = "Global LLDP is enabled" in setup or "LLDP is enabled" in setup
            phase1[port] = ok
            print(f"{port} enable={'OK' if ok else 'FAIL'} {setup[-200:].replace(chr(10),' ')[:160]}")
        print("waiting 25s for LLDP convergence...")
        await asyncio.sleep(25)
        for port in PORTS:
            t0 = time.time()
            nb = await run_cmd(hub, sid, port, "display lldp neighbor brief")
            result[port] = {"port": port, "enabled": phase1.get(port), "neighbor": nb,
                            "secs": round(time.time() - t0, 1)}
            print(f"--- {port} ---")
            for ln in nb.splitlines():
                s = ln.strip()
                if s and "Local Intf" not in s and ("DEV" in s or "GE" in s or "Eth" in s or ":" in s):
                    print("    " + s[:120])
    OUT.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved", OUT)


if __name__ == "__main__":
    asyncio.run(main())
