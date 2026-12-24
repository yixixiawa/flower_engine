"""P2-01 / P2-02 环境自检脚本回归：host 优先级、阻塞判定与只读性。"""
from __future__ import annotations

import json
import socket

from tools import check_lab_env as env


def test_probe_port_true_for_listening_socket():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    try:
        assert env.probe_port("127.0.0.1", port, timeout=0.5) is True
        assert env.probe_port("127.0.0.1", 1, timeout=0.2) is False
    finally:
        srv.close()


def test_collect_host_priority_and_blockers(monkeypatch):
    monkeypatch.setattr(env, "_inventory_context", lambda: {
        "inventory_host": "192.168.183.137",
        "access_hosts": ["192.168.183.137"],
    })
    monkeypatch.delenv("LAB_HOST", raising=False)
    monkeypatch.setattr(env, "probe_port", lambda host, port, timeout=0.4: False)

    r = env.collect()
    assert r["target_host"] == "192.168.183.137"
    assert r["host_source"] == "device_inventory.json"
    assert r["ready"] is False
    assert any("P2-01" in b for b in r["blockers"])
    assert sum("P2-02" in b for b in r["blockers"]) == 2

    monkeypatch.setenv("LAB_HOST", "192.168.183.151")
    r = env.collect()
    assert r["target_host"] == "192.168.183.151"
    assert r["host_source"] == "LAB_HOST"

    r = env.collect(host="10.0.0.8")
    assert r["target_host"] == "10.0.0.8"
    assert r["host_source"] == "--host"


def test_collect_ready_when_ports_open(monkeypatch):
    monkeypatch.setattr(env, "_inventory_context", lambda: {
        "inventory_host": "10.0.0.8", "access_hosts": ["10.0.0.8"]})
    monkeypatch.delenv("LAB_HOST", raising=False)
    monkeypatch.setattr(env, "probe_port", lambda host, port, timeout=0.4: True)

    r = env.collect()

    assert r["ready"] is True
    assert r["telnet_open"] == list(env.LAB_PORTS)
    assert r["model_ports"] == {"llama-server": True, "ollama": True}
    assert "均已就绪" in env.render(r)


def test_main_exit_code_and_json(monkeypatch, capsys):
    monkeypatch.setattr(env, "_inventory_context", lambda: {
        "inventory_host": "10.0.0.8", "access_hosts": []})
    monkeypatch.delenv("LAB_HOST", raising=False)
    monkeypatch.setattr(env, "probe_port", lambda host, port, timeout=0.4: False)

    rc = env.main(["--json"])

    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ready"] is False and payload["target_host"] == "10.0.0.8"
    assert "阻塞项" in env.render(payload)
