"""让 flower_engine 下发 Mytopo 接入层 L2 配置（第 2 批：2004/2005/2006/2007）。

上一批 2001/2002 已由 flower_engine 配置成功；本批把每台拆成短命令多次调用，
规避 9B 模型生成长 JSON 字符串被截断（llama-server 500）的稳定性问题。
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

TRACE = ROOT / "output" / "flower_engine_l2_trace2.jsonl"


def build(port: str, name: str, vlan: int, uplinks: list[str], hosts: list[str]):
    steps = [(port, f"return ; system-view ; sysname {name} ; vlan {vlan} ; quit ; return")]
    for p in uplinks:
        steps.append((port, f"return ; system-view ; interface {p} ; port link-type trunk ; "
                             f"port trunk allow-pass vlan {vlan} ; quit ; return"))
    for p in hosts:
        steps.append((port, f"return ; system-view ; interface {p} ; port link-type access ; "
                             f"port default vlan {vlan} ; quit ; return"))
    return steps


STEPS = (
    build("2004", "LSW4", 20, ["Ethernet0/0/1", "Ethernet0/0/2"], ["Ethernet0/0/3"])
    + build("2005", "LSW13", 30, ["Ethernet0/0/1", "Ethernet0/0/2"], ["Ethernet0/0/3"])
    + build("2006", "LSW16", 40, ["Ethernet0/0/1", "Ethernet0/0/2"], ["Ethernet0/0/3"])
    + build("2007", "LSW6", 100, ["Ethernet0/0/3", "Ethernet0/0/4"],
            ["Ethernet0/0/1", "Ethernet0/0/2"])
)

TASK = """任务：把下面 16 条配置命令按顺序逐条用 exec_telnet_command 执行，一条命令一次工具调用。
规则：
- 每条命令原样复制，不得改写、合并或跳过；严格按编号顺序执行。
- 工具参数固定：host=192.168.183.151，username=admin，password=admin，port 取该条前面的端口，command 取该条命令。
- 每一轮直接调用工具，不要输出解释、分析或寒暄文字；全部执行完后用一行汇报成功/失败条数，不要做额外探测。

命令清单：
""" + "\n".join(f"{i + 1}. port={p} command={c}" for i, (p, c) in enumerate(STEPS))


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    print(f"[会话] {sid}，共 {len(STEPS)} 条命令")
    TRACE.write_text("", encoding="utf-8")
    trace = TRACE.open("a", encoding="utf-8")

    def on_step(step: dict) -> None:
        rec = dict(step)
        rec["output"] = str(rec.get("output", ""))[:1500]
        trace.write(json.dumps(rec, ensure_ascii=False) + "\n")
        trace.flush()
        out = str(step.get("output", "")).replace("\n", " | ")
        print(f"  ✓ {step.get('tool')} :: {out[:150]}")

    approved: list[dict] = []

    async def on_confirm(pending: dict) -> str | None:
        token = confirmation.approve_request(str(pending.get("request_id", "")))
        approved.append(pending)
        return token

    prov = get_provider("local")
    prov = dataclasses.replace(
        prov, extra_body={**(prov.extra_body or {}), "max_tokens": 1024,
                          "chat_template_kwargs": {"enable_thinking": False}})

    t0 = time.time()
    err = None
    answer = ""
    async with McpHub({"device-telnet": DEFAULT_SERVERS["device-telnet"]}) as hub:
        try:
            answer = await run_agent(
                TASK, hub, max_rounds=30, show_thinking=False, provider=prov,
                on_confirmation=on_confirm, on_step=on_step, session=sid,
            )
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"
    print(f"[完成] 用时 {time.time() - t0:.1f}s，自动确认 {len(approved)} 条，错误：{err}")
    print("ANSWER:\n" + str(answer))
    trace.close()


if __name__ == "__main__":
    asyncio.run(main())
