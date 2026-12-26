"""临时调用 flower_engine 核心完成拓扑自动配置（不改业务代码）。

复用 main.py 的同一套栈：会话隔离 + McpHub(DEFAULT_SERVERS) + run_agent。
确认级命令经 confirmation.approve_request 自动放行（用户已明确要求自动配置），
block 级命令仍由 command_guard 硬拦；实验模式仅把 undo/no 降级为需确认。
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

IMAGE = str(ROOT / "data" / "pasted_images" / "paste-20261224-221915-e4121178.png")
TRACE = ROOT / "output" / "flower_engine_config_trace.jsonl"

TASK = """用户任务：把附带的 eNSP 拓扑图（Mytopo）中的网络配置实际下发到正在运行的 eNSP 设备，直接执行配置，不要向用户提问或只给方案。

已知环境：
- eNSP 运行在虚拟机 192.168.183.151
- 设备 Telnet 端口：2000-2005，每端口一台，共 6 台
- 登录用户名 admin，密码 admin
- 当前基本为空配置：端口 2000 是 SRG（路由器），2001/2002 是 S5700，2003/2004/2005 是 S3700

执行顺序：
1. 先看拓扑图，整理各区域设备、链路、接口、IP 网段、VLAN、路由协议（OSPF/静态/VRRP/STP 等）要求。
2. 用 check_telnet 探测 192.168.183.151 的 2000-2005，再用 exec_telnet_command 执行 display version / display current-configuration / display ip interface brief 识别实际型号、接口和现状。
3. 将拓扑图中能与这些实际设备对应的配置（接口 IP、VLAN、Access/Trunk/Hybrid、路由/OSPF 等）直接下发并 display 验证。system-view 后的多条命令用分号放在同一次 exec_telnet_command 里；需要清理默认配置时可用 undo（实验模式已允许确认后执行）。
4. 若拓扑图中的设备数量/名称与实际 6 台设备不能一一对应，只配置实际存在且能确认对应的设备，并在最后列出无法配置的部分及原因；严禁编造不存在的设备或执行结果。
5. 最后总结：每台设备（端口/型号/sysname）配置了什么、验证结果、未完成项。"""


async def main() -> None:
    sid = session_skills.new_sid("cli")
    session_skills.use_session(sid)
    print(f"[会话] {sid}")
    TRACE.write_text("", encoding="utf-8")
    trace = TRACE.open("a", encoding="utf-8")

    def on_step(step: dict) -> None:
        rec = dict(step)
        rec["output"] = str(rec.get("output", ""))[:4000]
        trace.write(json.dumps(rec, ensure_ascii=False) + "\n")
        trace.flush()
        out = str(step.get("output", "")).replace("\n", " | ")
        print(f"  ✓ {step.get('tool')} 完成（输出 {len(str(step.get('output','')))} 字）{out[:180]}")

    approved: list[dict] = []

    async def on_confirm(pending: dict) -> str | None:
        token = confirmation.approve_request(str(pending.get("request_id", "")))
        approved.append(pending)
        print(f"  [自动确认] {str(pending.get('command', ''))[:120]} -> {'OK' if token else 'FAIL'}")
        return token

    prov = get_provider("local")
    prov = dataclasses.replace(
        prov, extra_body={**(prov.extra_body or {}), "max_tokens": 1536})

    t0 = time.time()
    async with McpHub(DEFAULT_SERVERS) as hub:
        print(f"[MCP] {len(hub._tools)} 工具 / {len(hub._clients)} 服务端，失败：{hub.failed_servers}")
        answer = await run_agent(
            TASK, hub, max_rounds=40, show_thinking=False, provider=prov,
            images=[IMAGE], on_confirmation=on_confirm, on_step=on_step,
            session=sid,
        )
    print(f"[完成] 用时 {time.time() - t0:.1f}s，自动确认 {len(approved)} 条")
    print("ANSWER:\n" + str(answer))
    trace.close()


if __name__ == "__main__":
    asyncio.run(main())
