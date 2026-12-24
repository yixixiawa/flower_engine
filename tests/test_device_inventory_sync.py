"""P3-02 回归：设备台账与访问历史的来源口径 + 显式迁移/归档 CLI。

背景：`data/device_inventory.json` 的 `devices` 允许留空（当前策略是
「sysname + 访问记录自动登记」），展示层只说「设备共 N 台」会被误读为
台账条目。这里验证：
1. `inventory_summary()` 给出种子台账 / 访问登记 / 去重总数；
2. `list_device_manuals` 首行带来源拆分；
3. `tools/sync_device_inventory.py` 默认只读，迁移与归档都会先备份、可幂等。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import device_registry as reg
from tools import sync_device_inventory as sync


def _write(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _inventory(tmp_path: Path, *, host="192.168.1.10", devices=None) -> Path:
    return _write(tmp_path / "device_inventory.json", {
        "_说明": "test",
        "host": host,
        "updated": "2026-12-24",
        "devices": devices or [],
    })


def _access(tmp_path: Path, devices: dict) -> Path:
    return _write(tmp_path / "device_access.json", {"devices": devices})


def _telnet(host: str, port: int, *, ws: str = "default", name: str = "") -> dict:
    entry = {
        "transport": "telnet", "host": host, "port": port,
        "serial_port": "", "workspace_id": ws,
        "last_seen": "2026-12-24 10:00:00", "first_seen": "2026-12-24 10:00:00",
        "count": 1,
    }
    if name:
        entry["name"] = name
    return entry


def test_inventory_summary_splits_seed_and_access(tmp_path, monkeypatch):
    inv = _inventory(tmp_path, devices=[{"name": "SW1", "port": 2000}])
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "default::192.168.1.10:2001": _telnet("192.168.1.10", 2001, name="SW2"),
    })
    monkeypatch.setattr(reg, "INVENTORY_PATH", inv)
    monkeypatch.setattr(reg, "ACCESS_PATH", acc)

    s = reg.inventory_summary()

    assert s["workspace_id"] == "default"
    assert s["inventory"] == 1
    assert s["access"] == 2
    assert s["total"] == 2
    assert s["access_only"] == 1
    assert s["inventory_only"] == 0
    assert s["inventory_host"] == "192.168.1.10"


def test_list_device_manuals_shows_source_breakdown(tmp_path, monkeypatch):
    from core import device_manual
    from mcp_tools.tools.list_device_manuals import list_device_manuals

    monkeypatch.setattr(reg, "INVENTORY_PATH", tmp_path / "none.json")
    monkeypatch.setattr(reg, "ACCESS_PATH", _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000, name="SW1"),
    }))
    monkeypatch.setattr(device_manual, "list_manuals", lambda session: [])
    monkeypatch.setattr(device_manual, "history_only_devices", lambda session: [])
    monkeypatch.setattr(device_manual, "_resolve_session", lambda s: s)

    out = list_device_manuals(session="sid-test")

    assert "设备共 1 台" in out
    assert "种子台账 0 台 / 访问登记 1 台" in out


def test_plan_is_read_only_and_lists_candidates(tmp_path):
    inv = _inventory(tmp_path)
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "default::192.168.1.10:2001": _telnet("192.168.1.10", 2001),
    })
    before = inv.read_bytes(), acc.read_bytes()

    p = sync.plan(inv, acc, "default")

    assert p["inventory_devices"] == 0
    assert p["access_total"] == 2
    assert p["host_mismatch"] is False
    assert [c["port"] for c in p["migrate_candidates"]] == [2000, 2001]
    assert (inv.read_bytes(), acc.read_bytes()) == before


def test_migrate_access_backs_up_and_is_idempotent(tmp_path):
    inv = _inventory(tmp_path)
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000, name="SW1"),
        "default::192.168.1.10:2001": _telnet("192.168.1.10", 2001),
    })

    res = sync.migrate_access(inv, acc, "default", stamp="T1")

    assert res["ok"] is True and res["added"] == [2000, 2001]
    assert Path(res["backup"]).exists()
    saved = json.loads(inv.read_text(encoding="utf-8"))
    assert [d["port"] for d in saved["devices"]] == [2000, 2001]
    assert "host" not in saved["devices"][0]  # 台账顶层 host 统一表达

    again = sync.migrate_access(inv, acc, "default", stamp="T2")
    assert again == {"ok": True, "added": [], "backup": ""}


def test_migrate_access_rejects_multi_host_history(tmp_path):
    inv = _inventory(tmp_path, host="192.168.1.10")
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "default::192.168.1.99:2000": _telnet("192.168.1.99", 2000),
    })

    res = sync.migrate_access(inv, acc, "default", stamp="T1")

    assert res["ok"] is False and "多个 host" in res["error"]
    assert json.loads(inv.read_text(encoding="utf-8"))["devices"] == []


def test_prune_access_only_removes_target_workspace_with_backup(tmp_path):
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "wsA::192.168.1.20:2000": _telnet("192.168.1.20", 2000, ws="wsA"),
    })

    res = sync.prune_access(acc, "default", stamp="T1")

    assert res["ok"] is True and res["removed"] == 1 and res["kept"] == 1
    assert Path(res["backup"]).exists()
    left = json.loads(acc.read_text(encoding="utf-8"))["devices"]
    assert list(left) == ["wsA::192.168.1.20:2000"]

    again = sync.prune_access(acc, "default", stamp="T2")
    assert again == {"ok": True, "removed": 0, "backup": ""}


def test_cli_dry_run_does_not_touch_files(tmp_path, capsys):
    inv = _inventory(tmp_path)
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
    })
    before = inv.read_bytes(), acc.read_bytes()

    rc = sync.main(["--inventory", str(inv), "--access", str(acc)])

    assert rc == 0
    out = capsys.readouterr().out
    assert "种子台账：0 台" in out
    assert "访问登记：1 条" in out
    assert "可迁入台账候选 1 台" in out
    assert (inv.read_bytes(), acc.read_bytes()) == before
