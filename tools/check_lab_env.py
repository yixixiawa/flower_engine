"""P2-01 / P2-02 只读环境自检：eNSP Telnet 与本地模型服务是否就绪。

背景（启动与功能点实测问题清单）：
- P2-01：VM 在线但没有 eNSP 的 Telnet 2000-2005 端口，且台账 host 可能是历史 IP；
- P2-02：llama-server(8080) / Ollama(11434) 未启动，对话与向量检索无法端到端验证。

本脚本只做 TCP 探测与口径输出，**不启动任何服务、不改写台账**，用于把「环境阻塞」
从口头说明固化为可重复执行的检查：

    .venv/Scripts/python.exe tools/check_lab_env.py
    .venv/Scripts/python.exe tools/check_lab_env.py --host 192.168.183.151
    .venv/Scripts/python.exe tools/check_lab_env.py --json

退出码：0 = 设备链路与本地模型均已就绪；1 = 至少一项阻塞（详情见输出）。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

#: eNSP 设备 console/ Telnet 端口约定（R1-3 / SW1-3 共 6 台）
LAB_PORTS: tuple[int, ...] = (2000, 2001, 2002, 2003, 2004, 2005)
#: 本地模型服务端口
LLAMA_PORT = 8080
OLLAMA_PORT = 11434
DEFAULT_TIMEOUT = 0.4


def probe_port(host: str, port: int, timeout: float = DEFAULT_TIMEOUT) -> bool:
    """TCP 连通性探测；任何异常都按不可达处理。"""
    if not host:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def probe_ports(host: str, ports, timeout: float = DEFAULT_TIMEOUT) -> list[int]:
    return [int(p) for p in ports if probe_port(host, p, timeout)]


def _inventory_context() -> dict:
    from core import device_registry as reg

    data = reg._read_json(reg.INVENTORY_PATH, {})
    access = reg._normalize_access(reg._read_json(reg.ACCESS_PATH, {"devices": {}}))
    hosts = sorted({
        str(a.get("host") or "")
        for a in (access.get("devices") or {}).values()
        if isinstance(a, dict) and a.get("host")
    })
    return {
        "inventory_host": str(data.get("host") or "") if isinstance(data, dict) else "",
        "access_hosts": hosts,
    }


def collect(host: str | None = None, *, timeout: float = DEFAULT_TIMEOUT,
            check_models: bool = True) -> dict:
    """汇总环境就绪状态（纯只读探测）。"""
    ctx = _inventory_context()
    env_host = os.environ.get("LAB_HOST", "").strip()
    if host:
        target, source = host.strip(), "--host"
    elif env_host:
        target, source = env_host, "LAB_HOST"
    elif ctx["inventory_host"]:
        target, source = ctx["inventory_host"], "device_inventory.json"
    else:
        target, source = "", "未配置"

    telnet_open = probe_ports(target, LAB_PORTS, timeout) if target else []
    model_ports = {}
    if check_models:
        model_ports = {
            "llama-server": probe_port("127.0.0.1", LLAMA_PORT, timeout),
            "ollama": probe_port("127.0.0.1", OLLAMA_PORT, timeout),
        }
    blockers: list[str] = []
    if not telnet_open:
        blockers.append(
            f"P2-01：{target or '（未配置 host）'} 的 Telnet 端口 {list(LAB_PORTS)} 均不可达"
            "（需确认 eNSP 设备已启动并开启 Telnet；台账 host 可在核对后更新或设置 LAB_HOST）")
    if check_models:
        if not model_ports.get("llama-server"):
            blockers.append(
                f"P2-02：llama-server 端口 {LLAMA_PORT} 未监听（启动时必须带 --jinja）")
        if not model_ports.get("ollama"):
            blockers.append(
                f"P2-02：Ollama 端口 {OLLAMA_PORT} 未监听（向量检索需要 Embedding 模型）")

    return {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "target_host": target,
        "host_source": source,
        "inventory_host": ctx["inventory_host"],
        "lab_host_env": env_host,
        "access_hosts": ctx["access_hosts"],
        "telnet_expected": list(LAB_PORTS),
        "telnet_open": telnet_open,
        "model_ports": model_ports,
        "blockers": blockers,
        "ready": not blockers,
    }


def render(report: dict) -> str:
    lines = [
        f"环境自检 {report['time']}",
        f"目标设备 host：{report['target_host'] or '未配置'}（来源：{report['host_source']}）",
        f"台账 host：{report['inventory_host'] or '未设置'}；LAB_HOST："
        f"{report['lab_host_env'] or '未设置'}；访问历史 hosts：{report['access_hosts'] or '无'}",
    ]
    if report["target_host"] and report["inventory_host"] and \
            report["target_host"] != report["inventory_host"]:
        lines.append("提示：当前目标 host 与台账 host 不一致，复测通过后再同步台账。")
    lines.append(f"设备 Telnet 开放端口：{report['telnet_open'] or '无'}")
    mp = report.get("model_ports") or {}
    if mp:
        lines.append("本地模型服务：" + "；".join(
            f"{name} {'就绪' if ok else '未启动'}" for name, ok in mp.items()))
    if report["blockers"]:
        lines.append("阻塞项：")
        lines.extend(f"  - {b}" for b in report["blockers"])
        lines.append("复测步骤：启动 eNSP 设备与 llama-server(--jinja)/Ollama 后重新执行本脚本。")
    else:
        lines.append("结论：设备链路与本地模型均已就绪，可进行端到端复测。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="eNSP Telnet 与本地模型服务只读自检")
    ap.add_argument("--host", default="", help="覆盖目标 host（默认 LAB_HOST > 台账 host）")
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="单端口探测超时秒数")
    ap.add_argument("--skip-models", action="store_true", help="只探测设备端口")
    ap.add_argument("--json", action="store_true", help="输出机读 JSON")
    args = ap.parse_args(argv)

    report = collect(args.host or None, timeout=args.timeout,
                     check_models=not args.skip_models)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render(report))
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
