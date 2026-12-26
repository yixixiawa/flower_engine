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
        for port in [2000, 2010, 2012, 2020, 2011]:
            rec = {}
            v = await run_cmd(hub, sid, port, "display version")
            rec["version"] = v
            s = await run_cmd(hub, sid, port, "system-view ; lldp enable ; quit")
            rec["lldp"] = s
            n = await run_cmd(hub, sid, port, "display lldp neighbor")
            rec["neighbor"] = n
            out[port] = rec
            print("=====", port)
            for ln in v.splitlines():
                if any(k in ln for k in ("VRP", "Huawei", "uptime", "patch", "Model", "S5700", "S3700", "AR", "SRG", "MPU")):
                    print("  V:", ln.strip()[:120])
            print("  L:", " | ".join(x.strip() for x in s.splitlines() if "Error" in x or "Info" in x or "Unrecognized" in x)[:300])
            print("  N:", " | ".join(x.strip() for x in n.splitlines() if x.strip())[:400])
    Path(ROOT / "output" / "model_probe.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")

asyncio.run(main())
