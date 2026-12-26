from __future__ import annotations
import asyncio, json, os, re, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "output"))
os.environ["NETWORKCLAW_LAB_MODE"] = "1"
from _discover_lldp import run_cmd
from core import session_skills
from mcp_tools.client import DEFAULT_SERVERS, McpHub

PORTS = [2001, 2002, 2003, 2004, 2005, 2006, 2007]


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    buf, summary = [], {}
    async with McpHub({"device-telnet": DEFAULT_SERVERS["device-telnet"]}) as hub:
        for p in PORTS:
            r = await run_cmd(hub, sid, p, "display port vlan")
            buf.append(f"===== {p} =====\n{r}")
            rows = []
            for ln in r.splitlines():
                m = re.match(r"\s*((?:Ethernet|GigabitEthernet)\S+)\s+(access|trunk|hybrid)\s+(\d+)\s*(.*)$", ln)
                if m and (m.group(1), m.group(2)) != ("", ""):
                    name, ltype, pvid, extra = m.groups()
                    if ltype == "hybrid" and pvid == "1" and not extra.strip():
                        continue  # 未改动的默认口
                    rows.append(f"{name} {ltype} pvid={pvid} {extra.strip()}")
            s = await run_cmd(hub, sid, p, "display current-configuration | include sysname")
            nm = next((x.strip() for x in s.splitlines() if x.strip().startswith("sysname")), "sysname=?")
            summary[p] = {"sysname": nm, "ports": rows}
            print(f"--- {p} {nm}")
            for x in rows:
                print("   ", x)
    (ROOT / "output" / "flower_engine_l2_verify.txt").write_text(
        "\n".join(buf) + "\n\n" + json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("saved output/flower_engine_l2_verify.txt")

asyncio.run(main())
