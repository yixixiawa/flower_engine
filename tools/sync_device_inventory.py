"""设备台账与访问历史同步 / 归档（显式运维 CLI，P3-02）。

两个数据源（见 core/device_registry.py）：
- `data/device_inventory.json` —— 人工维护的种子台账（`devices` 允许为空，
  当前策略是「sysname + 访问记录自动登记」）；
- `data/device_access.json`   —— 运行期每次成功连接自动登记的访问历史。

`list_devices()` 合并两者展示，所以只报「设备共 N 台」会看不出 N 来自哪里。
本工具用于：
1. 默认（无参数）：只读盘点，打印来源拆分与差异，不写任何文件；
2. `--migrate-access`：把访问历史里的 telnet 设备迁入种子台账（写前备份，
   只接受单一 host，多 host 需显式 `--host` 指定其一）；
3. `--prune-access`：把指定工作区的访问历史归档（备份后从当前文件移除，
   不硬删除备份）。

用法：
    python tools/sync_device_inventory.py
    python tools/sync_device_inventory.py --migrate-access --workspace default
    python tools/sync_device_inventory.py --prune-access --workspace default
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import device_registry as reg  # noqa: E402
from core.file_lock import file_lock  # noqa: E402


def _load(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return json.loads(json.dumps(default))
    if not isinstance(data, dict):
        raise ValueError(f"{path} 不是 JSON 对象")
    return data


def _atomic_write(path: Path, data: dict) -> None:
    """唯一临时文件 + 原子替换；失败清理临时文件，不留下半写 JSON。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _backup(path: Path, stamp: str) -> Path | None:
    """写前备份：同目录 `<原名>.bak.<时间戳>`，独占创建、不覆盖已有备份。

    目标已存在时顺延 `<原名>.bak.<stamp>.1`、`.2`…，返回实际路径；
    写入后才校验字节与写入前原文件一致，失败删除本次备份并抛错，
    由调用方中止后续原文件写入。
    """
    if not path.exists():
        return None
    src = path.read_bytes()
    base = path.with_name(f"{path.name}.bak.{stamp}")
    dst = base
    index = 1
    while True:
        try:
            with open(dst, "xb") as fh:
                fh.write(src)
                fh.flush()
                os.fsync(fh.fileno())
            break
        except FileExistsError:
            dst = path.with_name(f"{base.name}.{index}")
            index += 1
        except BaseException:
            try:
                dst.unlink()
            except OSError:
                pass
            raise
    try:
        if dst.read_bytes() != src:
            raise OSError(f"备份校验失败：{dst}")
    except BaseException:
        try:
            dst.unlink()
        except OSError:
            pass
        raise
    return dst


def _resolve_effective_host(inv_host: str, explicit_host: str) -> tuple[str, str]:
    """解析迁移/盘点使用的有效 host，返回 (有效 host, 冲突错误)。"""
    inv_host = str(inv_host or "").strip()
    explicit_host = str(explicit_host or "").strip()
    if explicit_host:
        if inv_host and explicit_host != inv_host:
            return "", f"台账顶层 host={inv_host} 与 --host={explicit_host} 不一致"
        return explicit_host, ""
    return inv_host, ""


def plan(inventory_path: Path, access_path: Path, workspace: str = "default",
         *, host: str = "") -> dict:
    """只读盘点：差异与迁移候选（不写盘）。

    候选生成前先解析有效 host：显式 `--host` 优先并校验与台账 host 一致，
    否则采用台账顶层 host；候选按该有效 host 过滤。
    """
    inv = _load(inventory_path, {"devices": []})
    access = reg._normalize_access(_load(access_path, {"devices": {}}))
    inv_devices = inv.get("devices") if isinstance(inv.get("devices"), list) else []
    inv_host = str(inv.get("host") or "").strip()
    effective_host, host_error = _resolve_effective_host(inv_host, host)
    inv_ports = {int(d.get("port", 0) or 0) for d in inv_devices
                 if isinstance(d, dict)}
    ws_access = reg._devices_in(access, workspace)

    hosts = sorted({str(a.get("host") or "") for a in ws_access.values()} - {""})
    candidates = []
    skipped_serial = 0
    for key, entry in sorted(ws_access.items()):
        if (entry.get("transport") or "telnet") != "telnet":
            skipped_serial += 1
            continue
        port = int(entry.get("port", 0) or 0)
        host_value = str(entry.get("host") or "")
        if (not effective_host or host_error
                or host_value != effective_host or port in inv_ports):
            continue
        candidates.append({
            "name": str(entry.get("name") or f"{host_value}-{port}"),
            "port": port,
            "host": host_value,
            "vendor": str(entry.get("vendor") or ""),
            "model": str(entry.get("model") or ""),
            "type": str(entry.get("type") or ""),
            "manual": str(entry.get("manual") or ""),
        })
    return {
        "inventory_path": str(inventory_path),
        "access_path": str(access_path),
        "workspace": workspace,
        "inventory_host": inv_host,
        "effective_host": effective_host,
        "host_error": host_error,
        "inventory_devices": len(inv_devices),
        "access_total": len(ws_access),
        "access_hosts": hosts,
        "host_mismatch": bool(hosts) and (
            not effective_host or any(h != effective_host for h in hosts)),
        "access_only_ports": sorted(
            int(a.get("port", 0) or 0) for a in ws_access.values()
            if (a.get("transport") or "telnet") == "telnet"
            and int(a.get("port", 0) or 0) not in inv_ports),
        "migrate_candidates": candidates,
        "skipped_serial": skipped_serial,
    }


def migrate_access(inventory_path: Path, access_path: Path,
                   workspace: str = "default", *, host: str = "",
                   stamp: str | None = None) -> dict:
    """把访问历史中不在种子台账的 telnet 设备迁入台账（写前备份）。"""
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    p = plan(inventory_path, access_path, workspace, host=host)
    if p.get("host_error"):
        return {"ok": False, "error": p["host_error"]}
    effective_host = p["effective_host"]
    if not effective_host:
        return {"ok": False, "error": "台账缺少顶层 host，无法确定设备地址"}
    others = [h for h in p["access_hosts"] if h != effective_host]
    if others:
        return {"ok": False,
                "error": f"访问历史包含多个 host（{p['access_hosts']}），"
                         f"台账只支持单一 host={effective_host}；请先归档其他 host 的访问记录"}

    inv = _load(inventory_path, {"devices": [], "host": effective_host})
    inv_host_now = str(inv.get("host") or "").strip()
    if inv_host_now and inv_host_now != effective_host:
        return {"ok": False,
                "error": f"台账顶层 host={inv_host_now} 与 --host={effective_host} 不一致"}
    inv["host"] = effective_host
    devices = inv.setdefault("devices", [])
    if not isinstance(devices, list):
        return {"ok": False, "error": "台账 devices 不是列表"}
    known_ports = {int(d.get("port", 0) or 0) for d in devices
                   if isinstance(d, dict)}
    added = []
    for c in p["migrate_candidates"]:
        if c["port"] in known_ports:
            continue
        devices.append({k: v for k, v in c.items() if k != "host"})
        known_ports.add(c["port"])
        added.append(c["port"])
    if not added:
        return {"ok": True, "added": [], "backup": ""}
    try:
        backup = _backup(inventory_path, stamp)
    except Exception as e:  # noqa: BLE001  备份失败必须中止写入
        return {"ok": False,
                "error": f"备份台账失败：{type(e).__name__}: {e}"}
    inv["updated"] = datetime.now().strftime("%Y-%m-%d")
    try:
        _atomic_write(inventory_path, inv)
    except Exception as e:  # noqa: BLE001  写入失败明确报错
        return {"ok": False,
                "error": f"写入台账失败：{type(e).__name__}: {e}"}
    return {"ok": True, "added": sorted(added),
            "backup": str(backup) if backup else ""}


def prune_access(access_path: Path, workspace: str = "default", *,
                 stamp: str | None = None) -> dict:
    """归档并移除指定工作区的访问历史（保留其他工作区与备份文件）。

    读取、过滤、备份、写回必须与 record_access() 遵守同一跨进程锁协议
    （core.file_lock.file_lock）和同一进程内锁（device_registry._LOCK），
    否则归档读到旧快照后会覆盖并发新登记。file_lock 不可重入，锁内只调用
    不再次加锁的辅助函数。
    """
    stamp = stamp or datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        with file_lock(access_path), reg._LOCK:
            raw = _load(access_path, {"devices": {}})
            normalized = reg._normalize_access(raw)
            prefix = f"{reg._norm_ws(workspace)}{reg.WORKSPACE_SEP}"
            kept = {k: v for k, v in (normalized.get("devices") or {}).items()
                    if not str(k).startswith(prefix)}
            removed = len(normalized.get("devices") or {}) - len(kept)
            if not removed:
                return {"ok": True, "removed": 0, "backup": ""}
            backup = _backup(access_path, stamp)
            normalized["devices"] = kept
            _atomic_write(access_path, normalized)
            return {"ok": True, "removed": removed,
                    "backup": str(backup) if backup else "", "kept": len(kept)}
    except Exception as e:  # noqa: BLE001  锁/读取/备份/写入失败必须返回明确错误
        return {"ok": False,
                "error": f"归档访问历史失败：{type(e).__name__}: {e}"}


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="设备台账与访问历史同步 / 归档（默认只读）")
    ap.add_argument("--inventory", default=str(reg.INVENTORY_PATH),
                    help="种子台账路径（默认 data/device_inventory.json）")
    ap.add_argument("--access", default=str(reg.ACCESS_PATH),
                    help="访问历史路径（默认 data/device_access.json）")
    ap.add_argument("--workspace", default=reg.DEFAULT_ID,
                    help="工作区 id（默认 default）")
    ap.add_argument("--host", default="",
                    help="显式指定台账 host（迁移候选与盘点按它解析；与台账冲突则拒绝）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--migrate-access", action="store_true",
                      help="把访问历史中的 telnet 设备迁入种子台账（写前备份）")
    mode.add_argument("--prune-access", action="store_true",
                      help="归档并移除该工作区的访问历史（备份后移除）")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    inv_path = Path(args.inventory)
    acc_path = Path(args.access)

    if args.migrate_access:
        res = migrate_access(inv_path, acc_path, args.workspace, host=args.host)
        if not res.get("ok"):
            print(f"FAIL: {res.get('error')}")
            return 1
        print(f"OK: 迁入台账 {len(res['added'])} 台（端口 {res['added']}）；"
              f"备份：{res['backup'] or '无（无需写入）'}")
        return 0

    if args.prune_access:
        res = prune_access(acc_path, args.workspace)
        if not res.get("ok"):
            print(f"FAIL: {res.get('error')}")
            return 1
        print(f"OK: 归档移除访问记录 {res['removed']} 条，剩余 {res.get('kept', 0)} 条；"
              f"备份：{res['backup'] or '无（无需写入）'}")
        return 0

    p = plan(inv_path, acc_path, args.workspace, host=args.host)
    if p.get("host_error"):
        print(f"FAIL: {p['host_error']}")
        return 1
    print(f"工作区：{p['workspace']}")
    print(f"种子台账：{p['inventory_devices']} 台"
          f"（host={p['inventory_host'] or '未设置'}）")
    if args.host and p["effective_host"]:
        print(f"本次盘点有效 host：{p['effective_host']}（来自 --host）")
    print(f"访问登记：{p['access_total']} 条（hosts={p['access_hosts'] or '无'}）")
    print(f"仅访问登记（未入台账）端口：{p['access_only_ports'] or '无'}")
    if p["host_mismatch"]:
        print("提示：访问历史存在与台账顶层 host 不同的地址，migrate 前需先归档。")
    if p["migrate_candidates"]:
        print(f"可迁入台账候选 {len(p['migrate_candidates'])} 台；"
              "如需写入请显式执行 --migrate-access（默认不修改任何文件）。")
    if p["skipped_serial"]:
        print(f"串口记录 {p['skipped_serial']} 条不参与台账迁移。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
