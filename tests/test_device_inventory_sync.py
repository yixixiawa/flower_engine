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
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from core import device_registry as reg
from tools import sync_device_inventory as sync

PROJECT_ROOT = Path(__file__).resolve().parent.parent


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


_CHILD_PRUNE_SCRIPT = r"""
import sys
import time
from pathlib import Path

root, acc, marker = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, root)
from tools import sync_device_inventory as sync

original_backup = sync._backup


def slow_backup(path, stamp):
    marker.write_text("entered", encoding="utf-8")
    time.sleep(1.5)
    return original_backup(path, stamp)


sync._backup = slow_backup
res = sync.prune_access(acc, "default", stamp="P1")
if not res.get("ok"):
    print(res, file=sys.stderr)
    raise SystemExit(2)
print("prune-ok")
"""


def test_prune_access_serializes_with_concurrent_record_across_processes(tmp_path, monkeypatch):
    """独立进程归档持锁期间，新登记必须等待并最终保留（P1-04）。"""
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "wsA::192.168.1.20:2000": _telnet("192.168.1.20", 2000, ws="wsA"),
    })
    monkeypatch.setattr(reg, "ACCESS_PATH", acc)
    marker = tmp_path / "backup_entered.txt"
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD_PRUNE_SCRIPT,
         str(PROJECT_ROOT), str(acc), str(marker)],
        cwd=str(PROJECT_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True)
    try:
        deadline = time.time() + 15
        while not marker.exists() and time.time() < deadline:
            if proc.poll() is not None:
                break
            time.sleep(0.02)
        assert marker.exists(), "子进程未进入归档备份阶段"
        assert proc.poll() is None, "归档应在备份阶段持有锁并等待"

        # 归档进程已读取旧快照、正持锁备份；此时新登记非目标 workspace。
        reg.record_access("telnet", host="192.168.1.30", port=2099,
                          workspace_id="wsA")
        out, err = proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0, (out, err)
    assert "prune-ok" in out

    devices = json.loads(acc.read_text(encoding="utf-8"))["devices"]
    assert "default::192.168.1.10:2000" not in devices
    assert "wsA::192.168.1.20:2000" in devices
    assert "wsA::192.168.1.30:2099" in devices


def test_prune_access_and_record_access_are_thread_safe(tmp_path, monkeypatch):
    """同进程多线程登记与归档交错：目标移除、其他保留、新登记不丢失。"""
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "wsA::192.168.1.20:2000": _telnet("192.168.1.20", 2000, ws="wsA"),
    })
    monkeypatch.setattr(reg, "ACCESS_PATH", acc)
    prune_results: list[dict] = []
    barrier = threading.Barrier(4)

    def writer(i: int) -> None:
        barrier.wait(timeout=10)
        reg.record_access("telnet", host=f"10.20.0.{i}", port=2000,
                          workspace_id="wsA")

    def pruner() -> None:
        barrier.wait(timeout=10)
        prune_results.append(sync.prune_access(acc, "default", stamp="TH"))

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(writer, i) for i in range(3)]
        futures.append(pool.submit(pruner))
        for fut in futures:
            fut.result()

    assert prune_results and all(r.get("ok") for r in prune_results)
    devices = json.loads(acc.read_text(encoding="utf-8"))["devices"]
    assert "default::192.168.1.10:2000" not in devices
    assert "wsA::192.168.1.20:2000" in devices
    for i in range(3):
        assert f"wsA::10.20.0.{i}:2000" in devices


def test_prune_access_returns_error_and_releases_lock_on_invalid_json(tmp_path, monkeypatch):
    acc = tmp_path / "device_access.json"
    acc.write_text("{broken", encoding="utf-8")
    before = acc.read_bytes()
    monkeypatch.setattr(reg, "ACCESS_PATH", acc)

    res = sync.prune_access(acc, "default", stamp="BAD")

    assert res["ok"] is False
    assert "归档访问历史失败" in res["error"]
    assert acc.read_bytes() == before

    # 失败路径已释放锁：恢复正常 JSON 后登记仍可执行。
    acc.write_text(json.dumps({"devices": {}}), encoding="utf-8")
    reg.record_access("telnet", host="10.0.0.1", port=2000, workspace_id="wsA")
    assert "wsA::10.0.0.1:2000" in json.loads(acc.read_text(encoding="utf-8"))["devices"]


def test_prune_access_reports_lock_acquisition_failure(tmp_path, monkeypatch):
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
    })
    before = acc.read_bytes()

    def deny_lock(path):
        raise OSError("lock denied")

    monkeypatch.setattr(sync, "file_lock", deny_lock)

    res = sync.prune_access(acc, "default", stamp="LOCKFAIL")

    assert res["ok"] is False
    assert "归档访问历史失败" in res["error"]
    assert "lock denied" in res["error"]
    assert acc.read_bytes() == before
    assert not list(tmp_path.glob("*.bak.*"))


def test_atomic_write_failure_preserves_original_and_cleans_temp(tmp_path, monkeypatch):
    path = _write(tmp_path / "data.json", {"ok": 1})
    before = path.read_bytes()

    def fail_replace(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(sync.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        sync._atomic_write(path, {"ok": 2})

    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data.json"]


def test_cli_prune_returns_nonzero_on_error(tmp_path, capsys):
    acc = tmp_path / "bad_access.json"
    acc.write_text("{broken", encoding="utf-8")

    rc = sync.main(["--access", str(acc), "--prune-access", "--workspace", "default"])

    assert rc == 1
    assert "FAIL:" in capsys.readouterr().out
    assert acc.read_text(encoding="utf-8") == "{broken"


def test_backup_never_overwrites_and_returns_actual_path(tmp_path):
    src = _write(tmp_path / "data.json", {"v": 1})
    original = src.read_bytes()

    first = sync._backup(src, "T1")
    assert first == tmp_path / "data.json.bak.T1"
    assert first.read_bytes() == original

    # 相同 stamp 再次备份：不得覆盖第一份，使用新唯一名称并保存当前内容。
    updated = json.dumps({"v": 2}).encode("utf-8")
    src.write_bytes(updated)
    second = sync._backup(src, "T1")

    assert second is not None and second != first
    assert first.read_bytes() == original
    assert second.read_bytes() == updated

    # 已存在的目标文件内容必须保持原样。
    existing = tmp_path / "data.json.bak.T2"
    existing.write_bytes(b"pre-existing")
    third = sync._backup(src, "T2")

    assert existing.read_bytes() == b"pre-existing"
    assert third is not None and third != existing
    assert third.read_bytes() == updated


def test_migrate_and_prune_backup_paths_do_not_collide_on_same_stamp(tmp_path):
    inv = _inventory(tmp_path)
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "wsA::192.168.1.20:2000": _telnet("192.168.1.20", 2000, ws="wsA"),
        "wsB::192.168.1.21:2000": _telnet("192.168.1.21", 2000, ws="wsB"),
    })
    inv_before = inv.read_bytes()
    # 预置同名迁移备份，验证迁移也不覆盖。
    occupied = tmp_path / "device_inventory.json.bak.T1"
    occupied.write_bytes(b"old-migrate-backup")

    migrated = sync.migrate_access(inv, acc, "default", stamp="T1")

    assert migrated["ok"] is True
    assert migrated["backup"] != str(occupied)
    assert occupied.read_bytes() == b"old-migrate-backup"
    assert Path(migrated["backup"]).read_bytes() == inv_before

    acc_before_prune = acc.read_bytes()
    pruned1 = sync.prune_access(acc, "default", stamp="T1")
    assert pruned1["ok"] is True and pruned1["removed"] == 1
    assert Path(pruned1["backup"]).read_bytes() == acc_before_prune

    acc_before_prune2 = acc.read_bytes()
    pruned2 = sync.prune_access(acc, "wsA", stamp="T1")
    assert pruned2["ok"] is True and pruned2["removed"] == 1
    assert pruned2["backup"] != pruned1["backup"]
    assert Path(pruned1["backup"]).read_bytes() == acc_before_prune
    assert Path(pruned2["backup"]).read_bytes() == acc_before_prune2
    left = json.loads(acc.read_text(encoding="utf-8"))["devices"]
    assert list(left) == ["wsB::192.168.1.21:2000"]


def test_backup_failure_aborts_migrate_and_prune_without_touching_files(tmp_path, monkeypatch):
    inv = _inventory(tmp_path)
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "wsA::192.168.1.20:2000": _telnet("192.168.1.20", 2000, ws="wsA"),
    })
    inv_before = inv.read_bytes()
    acc_before = acc.read_bytes()

    def boom(path, stamp):
        raise OSError("disk full")

    monkeypatch.setattr(sync, "_backup", boom)

    migrated = sync.migrate_access(inv, acc, "default", stamp="T1")
    assert migrated["ok"] is False
    assert "disk full" in migrated["error"]
    assert inv.read_bytes() == inv_before
    assert acc.read_bytes() == acc_before

    pruned = sync.prune_access(acc, "default", stamp="T1")
    assert pruned["ok"] is False
    assert "disk full" in pruned["error"]
    assert acc.read_bytes() == acc_before


def test_noop_migrate_and_prune_do_not_create_backups(tmp_path):
    inv = _inventory(tmp_path, devices=[{"name": "SW1", "port": 2000}])
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
    })
    before_backups = [p for p in tmp_path.iterdir() if ".bak." in p.name]

    migrated = sync.migrate_access(inv, acc, "default", stamp="NOOP")
    assert migrated == {"ok": True, "added": [], "backup": ""}

    pruned = sync.prune_access(acc, "ws-other", stamp="NOOP")
    assert pruned == {"ok": True, "removed": 0, "backup": ""}
    assert [p for p in tmp_path.iterdir() if ".bak." in p.name] == before_backups


def test_plan_and_migrate_use_explicit_host_when_inventory_host_empty(tmp_path):
    inv = _inventory(tmp_path, host="",
                     devices=[{"name": "OLD", "port": 1999}])
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000, name="SW1"),
        "default::192.168.1.10:2001": _telnet("192.168.1.10", 2001, name="SW2"),
    })
    inv_before = inv.read_bytes()
    acc_before = acc.read_bytes()

    assert sync.plan(inv, acc, "default")["migrate_candidates"] == []
    p = sync.plan(inv, acc, "default", host="192.168.1.10")
    assert p["inventory_host"] == ""
    assert p["effective_host"] == "192.168.1.10"
    assert p["host_error"] == ""
    assert [c["port"] for c in p["migrate_candidates"]] == [2000, 2001]
    # 只读 plan 不写盘。
    assert inv.read_bytes() == inv_before
    assert acc.read_bytes() == acc_before

    res = sync.migrate_access(inv, acc, "default", host="192.168.1.10",
                              stamp="H1")
    assert res["ok"] is True and res["added"] == [2000, 2001]
    assert Path(res["backup"]).read_bytes() == inv_before
    saved = json.loads(inv.read_text(encoding="utf-8"))
    assert saved["host"] == "192.168.1.10"
    assert [d["port"] for d in saved["devices"]] == [1999, 2000, 2001]
    assert saved["devices"][0]["name"] == "OLD"
    assert acc.read_bytes() == acc_before

    again = sync.migrate_access(inv, acc, "default", host="192.168.1.10",
                                stamp="H2")
    assert again == {"ok": True, "added": [], "backup": ""}


def test_migrate_access_accepts_matching_explicit_host(tmp_path):
    inv = _inventory(tmp_path, host="192.168.1.10")
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
    })

    res = sync.migrate_access(inv, acc, "default", host="192.168.1.10",
                              stamp="H1")

    assert res["ok"] is True and res["added"] == [2000]
    saved = json.loads(inv.read_text(encoding="utf-8"))
    assert saved["host"] == "192.168.1.10"


def test_migrate_access_rejects_explicit_host_conflict(tmp_path, capsys):
    inv = _inventory(tmp_path, host="192.168.1.10")
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
    })
    before = inv.read_bytes(), acc.read_bytes()

    p = sync.plan(inv, acc, "default", host="192.168.1.99")
    assert "不一致" in p["host_error"]
    assert p["migrate_candidates"] == []

    res = sync.migrate_access(inv, acc, "default", host="192.168.1.99",
                              stamp="H1")
    assert res["ok"] is False and "不一致" in res["error"]
    assert (inv.read_bytes(), acc.read_bytes()) == before

    rc = sync.main(["--inventory", str(inv), "--access", str(acc),
                    "--host", "192.168.1.99"])
    assert rc == 1
    assert "FAIL:" in capsys.readouterr().out
    assert (inv.read_bytes(), acc.read_bytes()) == before


def test_explicit_host_filters_candidates_and_rejects_multi_host_history(tmp_path):
    inv = _inventory(tmp_path, host="")
    acc = _access(tmp_path, {
        "default::192.168.1.10:2000": _telnet("192.168.1.10", 2000),
        "default::192.168.1.10:2001": _telnet("192.168.1.10", 2001),
        "default::192.168.1.99:2000": _telnet("192.168.1.99", 2000),
    })

    p = sync.plan(inv, acc, "default", host="192.168.1.10")
    assert [c["port"] for c in p["migrate_candidates"]] == [2000, 2001]
    assert all(c["host"] == "192.168.1.10"
               for c in p["migrate_candidates"])
    assert set(p["access_hosts"]) == {"192.168.1.10", "192.168.1.99"}

    before = inv.read_bytes()
    res = sync.migrate_access(inv, acc, "default", host="192.168.1.10",
                              stamp="M1")
    assert res["ok"] is False and "多个 host" in res["error"]
    assert inv.read_bytes() == before
