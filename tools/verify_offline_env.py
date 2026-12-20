"""6b 环境级离线自检：确认外部网络在隔离环境内确实不可达。

用法（CI，Linux network namespace）：
    sudo unshare -n -- python tools/verify_offline_env.py

判定：所有外部地址探测必须失败；任一成功则以退出码 1 报错，
防止「隔离未生效却继续跑测试」形成假离线。

边界说明：
- 本脚本验证的是**环境级**隔离（内核 network namespace），不是 Python 层
  socket guard（6a）。它用真实 socket 连接外部地址，绕过任何 monkeypatch。
- 不检查 loopback：本地假设备测试（如 test_telnet_session）需要 127.0.0.1，
  CI 命令单独执行 `ip link set lo up` 启用回环。
"""
from __future__ import annotations

import socket
import sys

#: 探测目标用 IP 而非域名，避免把 DNS 不可用误判为网络隔离生效。
PROBES = (("1.1.1.1", 443), ("8.8.8.8", 53))


def _reachable(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def main() -> int:
    leaked = [f"{host}:{port}" for host, port in PROBES
              if _reachable(host, port)]
    if leaked:
        print("FAIL: 外部网络可达，环境级隔离未生效：" + ", ".join(leaked),
              file=sys.stderr)
        return 1
    print("OK: 外部网络不可达（network namespace 隔离生效）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
