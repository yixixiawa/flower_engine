"""让 flower_engine 依据 LLDP 实测映射 + 拓扑图，下发 Mytopo 核心/接入层 L2 配置。

范围：只挂 device-telnet 一个 MCP 服务端（压上下文），只动 7 台已能证实的设备：
  LSW1=2001、LSW2=2002（S5700 核心，双上联）
  LSW3=2003(vlan10)、LSW4=2004(vlan20)、LSW13=2005(vlan30)、LSW16=2006(vlan40)
  LSW6=2007(vlan100，两台服务器接入)
命令逐条写死在提示里，模型只负责原样调用工具并汇报；执行结果由 trace 落盘核对。
"""
from __future__ import annotations

import asyncio
import builtins
import dataclasses
import functools
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
print = functools.partial(builtins.print, flush=True)  # noqa: A001

os.environ["NETWORKCLAW_LAB_MODE"] = "1"

from core import confirmation, session_skills  # noqa: E402
from core.agent import run_agent  # noqa: E402
from core.providers import get_provider  # noqa: E402
from mcp_tools.client import DEFAULT_SERVERS, McpHub  # noqa: E402

TRACE = ROOT / "output" / "flower_engine_l2_trace.jsonl"

CORE_CMDS = (
    "system-view ; sysname {name} ; vlan batch 10 20 30 40 100 ; "
    "interface GigabitEthernet0/0/1 ; port link-type trunk ; port trunk allow-pass vlan 10 20 30 40 100 ; "
    "interface GigabitEthernet0/0/3 ; port link-type trunk ; port trunk allow-pass vlan 10 20 30 40 100 ; "
    "interface GigabitEthernet0/0/4 ; port link-type trunk ; port trunk allow-pass vlan 10 20 30 40 100 ; "
    "interface GigabitEthernet0/0/5 ; port link-type trunk ; port trunk allow-pass vlan 10 20 30 40 100 ; "
    "interface GigabitEthernet0/0/7 ; port link-type trunk ; port trunk allow-pass vlan 10 20 30 40 100 ; quit"
)


def acc(name: str, vlan: int, uplinks: str, hosts: str) -> str:
    return (f"system-view ; sysname {name} ; vlan {vlan} ; quit ; "
            + "".join(f"interface {p} ; port link-type trunk ; port trunk allow-pass vlan {vlan} ; "
                      for p in uplinks.split(","))
            + "".join(f"interface {p} ; port link-type access ; port default vlan {vlan} ; "
                      for p in hosts.split(","))
            + "quit")


JOBS = [  # 2003/2007 已先做过单机验证，模型只负责余下 6 台
    ("2001", CORE_CMDS.format(name="LSW1")),
    ("2002", CORE_CMDS.format(name="LSW2")),
    ("2004", acc("LSW4", 20, "Ethernet0/0/1,Ethernet0/0/2", "Ethernet0/0/3")),
    ("2005", acc("LSW13", 30, "Ethernet0/0/1,Ethernet0/0/2", "Ethernet0/0/3")),
    ("2006", acc("LSW16", 40, "Ethernet0/0/1,Ethernet0/0/2", "Ethernet0/0/3")),
    ("2007", acc("LSW6", 100, "Ethernet0/0/3,Ethernet0/0/4", "Ethernet0/0/1,Ethernet0/0/2")),
]

TASK = """任务：给正在运行的 eNSP 设备下发一份已经核对好的二层 VLAN 配置清单，共 7 台设备。
要求：严格逐条执行，命令文本不得改写、拆分、增删；不要操作清单以外的任何端口/设备；每台设备只需一次 exec_telnet_command 调用（命令里用分号串联）；执行完全部 7 台后停止，不要做额外探测。

工具参数固定为：host=192.168.183.151，username=admin，password=admin，command=下面给出的命令，port=对应端口。

清单（端口 → 命令）：
""" + "\n".join(f"- 端口 {p}：\n  {c}" for p, c in JOBS) + """

全部执行完成后，用 4 行以内汇报：哪些端口成功、哪些失败（若有失败，仅列出端口与设备回显里的错误关键字，不要重试）。"""


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    print(f"[会话] {sid}")
    TRACE.write_text("", encoding="utf-8")
    trace = TRACE.open("a", encoding="utf-8")

    def on_step(step: dict) -> None:
        rec = dict(step)
        rec["output"] = str(rec.get("output", ""))[:3000]
        trace.write(json.dumps(rec, ensure_ascii=False) + "\n")
        trace.flush()
        out = str(step.get("output", "")).replace("\n", " | ")
        print(f"  ✓ {step.get('tool')} :: {out[:260]}")

    approved: list[dict] = []

    async def on_confirm(pending: dict) -> str | None:
        token = confirmation.approve_request(str(pending.get("request_id", "")))
        approved.append(pending)
        print(f"  [自动确认] {str(pending.get('command', ''))[:80]} -> {'OK' if token else 'FAIL'}")
        return token

    prov = get_provider("local")
    prov = dataclasses.replace(
        prov, extra_body={**(prov.extra_body or {}), "max_tokens": 1024})

    t0 = time.time()
    async with McpHub({"device-telnet": DEFAULT_SERVERS["device-telnet"]}) as hub:
        print(f"[MCP] {len(hub._tools)} 工具，服务端失败：{hub.failed_servers}")
        answer = await run_agent(
            TASK, hub, max_rounds=25, show_thinking=False, provider=prov,
            on_confirmation=on_confirm, on_step=on_step, session=sid,
        )
    print(f"[完成] 用时 {time.time() - t0:.1f}s，自动确认 {len(approved)} 条")
    print("ANSWER:\n" + str(answer))
    trace.close()


if __name__ == "__main__":
    asyncio.run(main())
