from __future__ import annotations
import asyncio, json, os, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "output"))
os.environ["NETWORKCLAW_LAB_MODE"] = "1"
from _discover_lldp import run_cmd
from core import session_skills
from mcp_tools.client import DEFAULT_SERVERS, McpHub


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    out = {}
    async with McpHub(DEFAULT_SERVERS) as hub:
        for port in [2001, 2002, 2003, 2004, 2005, 2006, 2007, 2008, 2011]:
            r = await run_cmd(hub, sid, port, "display mac-address")
            out[str(port)] = r
            print("=====", port)
            for ln in r.splitlines():
                s = ln.strip()
                if ("-" in s and ":" in s) or "/" in s and s[:1].isdigit():
                    print("  ", s[:100])
    Path(ROOT / "output" / "mac_probe.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

asyncio.run(main())
