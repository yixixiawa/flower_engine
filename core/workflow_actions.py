"""工作流动作实现（fixplan2 Phase 9 / P9-02）：只读巡检用到的那几个动作。

边界
----
- **只读**：本模块所有动作只执行 ``display/show`` 类命令，且**执行前**逐条过
  :func:`core.command_guard.classify`；只要不是 ``allow`` 级就抛
  :class:`core.workflow_types.StepBlocked`（兜住「参数被改坏」的情况）。
- **不猜身份**：设备一律来自 ``device_registry.list_devices(workspace_id)``，
  工作区由步骤上下文传入，不读全局当前会话。
- **单台失败不拖垮整步**：多设备动作逐台记录结果；**全部失败**才判该步骤失败，
  避免「21 台里 20 台成功」被当成整体失败，也避免「全挂」被当成成功。
- **无全量配置入上下文**：配置正文只写快照文件，返回里只有 id / 哈希 / 行数。

动作清单（必须与 :data:`core.workflow_risk.ACTION_EFFECTS` 登记一致）
--------------------------------------------------------------------
``inventory`` / ``connectivity`` / ``device_facts`` / ``config_collect`` /
``config_diff`` / ``topology_check`` / ``report``
"""
from __future__ import annotations

from core import command_guard, config_audit, config_diff, config_snapshot, config_collect
from core.workflow_types import StepBlocked, StepFailed, StepSkipped
from core.workflow_execution import WorkflowCancelled

#: 基础信息采集用命令（与配置采集同厂商分派，复用同一张表）。
VERSION_COMMANDS = config_collect.VERSION_COMMANDS

#: 单台设备的只读命令超时（秒）
READ_TIMEOUT = 20.0


# ---------------------------------------------------------------- 工具
def _label(dev: dict) -> str:
    return str(dev.get("name") or dev.get("key") or dev.get("host") or "未知设备")


def _online(ctx) -> list[dict]:
    """连通性检查里判为在线的设备（回到台账取完整字段，保持台账顺序）。"""
    results = (ctx.prior("connectivity") or {}).get("results") or []
    online = {str(r.get("key") or "") for r in results if r.get("online")}
    inventory = (ctx.prior("inventory") or {}).get("devices") or []
    return [d for d in inventory if str(d.get("key") or "") in online]


def _with_keys(ctx, keys: set[str]) -> list[dict]:
    """按 key 从台账取回完整设备条目（步骤之间只传 key，避免字段漂移）。"""
    inventory = (ctx.prior("inventory") or {}).get("devices") or []
    return [d for d in inventory if str(d.get("key") or "") in keys]


def _read_only(dev: dict, command: str, timeout: float = READ_TIMEOUT) -> str:
    """执行一条**只读**命令。非 allow 级命令直接拦截（不给绕过机会）。"""
    decision = command_guard.classify(command)
    if decision.get("level") != command_guard.ALLOW:
        raise StepBlocked(
            f"动作只允许只读命令，{command!r} 被判为 {decision.get('level')}"
            f"（{decision.get('reason', '')}）")
    from core import device_conn

    if str(dev.get("transport") or "") == "serial":
        sess = device_conn.open_serial(str(dev.get("serial_port") or ""),
                                       timeout=timeout, disable_paging=True)
    else:
        host = str(dev.get("host") or "")
        if not host:
            raise StepFailed(f"{_label(dev)} 缺少 host，无法建立会话")
        sess = device_conn.open_telnet(host, port=int(dev.get("port", 0) or 0),
                                       timeout=timeout, disable_paging=True)
    try:
        return sess.exec_command(command, timeout=timeout) or ""
    finally:
        try:
            sess.close()
        except Exception:  # noqa: BLE001  关闭失败不影响采集结果
            pass


def _version_summary(text: str) -> str:
    """从 ``display version`` 回显里抽 1~2 行关键信息（型号/版本/运行时长）。"""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    picked: list[str] = []
    for ln in lines:
        low = ln.lower()
        if ("uptime" in low or "version" in low or "vrp" in low
                or "software" in low or "copyright" in low):
            if ln not in picked:
                picked.append(ln[:120])
        if len(picked) >= 2:
            break
    return " / ".join(picked) if picked else (lines[0][:120] if lines else "")


# ---------------------------------------------------------------- 动作
def action_inventory(ctx) -> dict:
    """读取设备台账（本工作区）。可选 ``devices`` 参数按名称/地址过滤。"""
    from core import device_registry

    rows = device_registry.list_devices(ctx.workspace_id)
    wanted = [str(x).strip().lower() for x in (ctx.params.get("devices") or [])
              if str(x or "").strip()]
    if wanted:
        def haystack(dev: dict) -> set[str]:
            return {str(dev.get(k) or "").lower()
                    for k in ("name", "key", "host", "serial_port")} - {""}

        matched = [d for d in rows if any(
            w in field or w == field
            for w in wanted for field in haystack(d))]
        missing = [w for w in wanted if not any(w in haystack(d) for d in rows)]
        rows = matched
        if missing and not rows:
            raise StepFailed("指定的设备不在本工作区台账中：" + "、".join(missing))

    devices = [{
        "key": str(d.get("key") or ""),
        "name": _label(d),
        "transport": str(d.get("transport") or "telnet"),
        "host": str(d.get("host") or ""),
        "port": int(d.get("port", 0) or 0),
        "serial_port": str(d.get("serial_port") or ""),
        "vendor": str(d.get("vendor") or ""),
        "model": str(d.get("model") or ""),
        "type": str(d.get("type") or ""),
        "source": str(d.get("source") or ""),
    } for d in rows]
    return {"devices": devices, "count": len(devices),
            "workspace_id": ctx.workspace_id,
            "filtered": bool(wanted)}


def action_connectivity(ctx) -> dict:
    """连通性检查（TCP/串口枚举，不下发任何命令）。"""
    from core import device_registry

    ctx.ensure_active()
    devices = (ctx.prior("inventory") or {}).get("devices") or []
    if not devices:
        return {"results": [], "online": 0, "offline": 0,
                "note": "台账没有设备，未做连通性检查"}
    # 每台探测前回查取消：取消后不再发起新的 socket/串口连接。已进入 IO 的
    # 探测无法精确中断，由工作流层如实记为「已请求、未确认」。
    results = device_registry.probe_all(devices=devices,
                                        check_cancelled=ctx.ensure_active)
    online = [r for r in results if r.get("online")]
    return {
        "results": [{"key": str(r.get("key") or ""),
                     "name": _label(r),
                     "online": bool(r.get("online")),
                     "detail": str(r.get("detail") or ""),
                     "elapsed": r.get("elapsed", 0.0)} for r in results],
        "online": len(online),
        "offline": len(results) - len(online),
        "summary": device_registry.summary(results),
    }


def action_device_facts(ctx) -> dict:
    """基础信息采集（只读版本命令）。离线设备跳过，不算失败。"""
    online = _online(ctx)
    if not online:
        raise StepSkipped("没有在线设备，跳过基础信息采集")

    rows: list[dict] = []
    failures: list[dict] = []
    for dev in online:
        ctx.ensure_active()
        vendor = config_collect.vendor_of(dev)
        command = VERSION_COMMANDS.get(vendor, VERSION_COMMANDS["huawei"])
        try:
            text = _read_only(dev, command,
                              timeout=min(READ_TIMEOUT, ctx.remaining_seconds()))
        except (StepBlocked, WorkflowCancelled):
            raise
        except Exception as e:  # noqa: BLE001  单台失败只记录
            failures.append({"key": dev.get("key", ""), "device": _label(dev),
                             "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        if not text.strip():
            failures.append({"key": dev.get("key", ""), "device": _label(dev),
                             "error": f"{command} 回显为空"})
            continue
        rows.append({"key": dev.get("key", ""), "device": _label(dev),
                     "command": command, "summary": _version_summary(text)})

    if not rows:
        raise StepFailed("所有在线设备的基础信息采集都失败了："
                         + "；".join(f["device"] + "：" + f["error"]
                                    for f in failures[:5]))
    return {"devices": rows, "ok": len(rows), "failed": failures}


def action_config_collect(ctx) -> dict:
    """配置采集并落快照（trigger=workflow，供审计追溯）。"""
    facts = (ctx.prior("facts") or {}).get("devices") or []
    devices = _with_keys(ctx, {str(r.get("key") or "") for r in facts})
    if not devices:
        raise StepSkipped("没有采到基础信息的设备，跳过配置采集")

    repo = config_snapshot.ConfigRepository()
    operator = str(ctx.params.get("operator") or "workflow")
    snapshots: list[dict] = []
    failures: list[dict] = []
    for dev in devices:
        ctx.ensure_active()
        try:
            record = config_collect.collect_and_save(
                repo, dev, workspace_id=ctx.workspace_id,
                session_id=ctx.session_id, kind=str(ctx.params.get("kind") or "running"),
                timeout=min(float(ctx.params.get("timeout") or 30.0),
                            ctx.remaining_seconds()),
                trigger="workflow", operator=operator,
                before_save=ctx.ensure_active)
        except WorkflowCancelled:
            raise
        except Exception as e:  # noqa: BLE001  单台失败只记录
            failures.append({"key": dev.get("key", ""), "device": _label(dev),
                             "error": f"{type(e).__name__}: {e}"[:200]})
            continue
        snapshots.append({
            "device_id": record.get("device_id", ""),
            "name": record.get("device_name", ""),
            "snapshot_id": record.get("snapshot_id", ""),
            "collected_at": record.get("collected_at", ""),
            "config_hash": record.get("config_hash", ""),
            "line_count": record.get("line_count", 0),
            "kind": record.get("kind", ""),
        })

    if not snapshots:
        raise StepFailed("所有设备配置采集都失败了："
                         + "；".join(f["device"] + "：" + f["error"]
                                    for f in failures[:5]))
    return {"snapshots": snapshots, "ok": len(snapshots), "failed": failures}


def action_config_diff(ctx) -> dict:
    """配置变化检查：本次快照 vs 同设备上一版（没有基线就明说没有）。"""
    snapshots = (ctx.prior("configs") or {}).get("snapshots") or []
    if not snapshots:
        raise StepSkipped("没有配置快照，跳过配置比较")

    repo = config_snapshot.ConfigRepository()
    changes: list[dict] = []
    risks: list[dict] = []
    for snap in snapshots:
        device_id = str(snap.get("device_id") or "")
        base = {"device_id": device_id,
                "device": snap.get("name") or device_id,
                "changed": False, "has_baseline": False,
                "added": 0, "removed": 0, "changed_lines": 0,
                "hunks": [], "categories": [], "note": "", "error": ""}
        try:
            new = repo.get(str(snap.get("snapshot_id") or ""),
                           workspace_id=ctx.workspace_id, device_id=device_id)
            old = repo.previous(device_id, workspace_id=ctx.workspace_id,
                                kind=new.get("kind") or "running",
                                before=new.get("snapshot_id"))
        except config_snapshot.ConfigStorageError as e:
            base["error"] = f"{type(e).__name__}: {e}"[:200]
            changes.append(base)
            continue
        if old is None:
            base["note"] = "只有一份快照，暂无比较基线"
            changes.append(base)
            continue
        base["has_baseline"] = True
        diff = config_diff.diff_snapshots(old, new, context=3, mask=True)
        audit = config_audit.audit_diff(diff, new_content=str(new.get("content") or ""),
                                       vendor=str(new.get("vendor") or ""))
        counts = diff.get("counts") or {}
        base.update({
            "changed": not diff.get("identical", True),
            "added": counts.get("added", 0),
            "removed": counts.get("removed", 0),
            "changed_lines": counts.get("changed", 0),
            "hunks": diff.get("hunks") or [],
            "categories": sorted(audit.get("changes") or {}),
            "note": diff.get("note", ""),
            "audit_summary": audit.get("summary", ""),
        })
        for f in audit.get("findings") or []:
            risks.append({**f, "device_id": device_id,
                          "device": _readable(device_id, snap)})
        changes.append(base)

    return {"changes": changes, "risks": risks,
            "changed_count": sum(1 for c in changes if c.get("changed")),
            "no_baseline": sum(1 for c in changes if not c.get("has_baseline"))}


def _readable(device_id: str, snap: dict | None = None) -> str:
    """设备可读名（优先快照里记录的名字，避免报告里出现长 key）。"""
    name = str((snap or {}).get("name") or "").strip()
    return name or str(device_id or "")


def action_topology_check(ctx) -> dict:
    """拓扑状态检查：读本地快照 + 一致性校验（不重新泛洪，避免巡检副作用）。"""
    from core.topology_repository import TopologyRepository

    repo = TopologyRepository()
    try:
        consistency = repo.check_consistency(ctx.session_id, ctx.workspace_id)
        topo = repo.load_flood(ctx.session_id, ctx.workspace_id)
        vision_meta = repo.vision_meta(ctx.session_id, ctx.workspace_id)
    except Exception as e:  # noqa: BLE001  快照损坏要如实报，不吞
        raise StepFailed(f"读取拓扑快照失败：{type(e).__name__}: {e}") from e

    # topology_flood.load_snapshot 在「会话快照不存在」时会回落到全局快照。
    # 巡检报告不能把全局（甚至别的会话）的拓扑写成本会话的结论，因此这里按
    # 物理路径是否存在来判定归属：会话路径不存在 → 视为没有可用快照。
    note = ""
    if topo is not None and ctx.session_id:
        try:
            path = repo.flood_path(ctx.session_id, ctx.workspace_id)
            meta = repo.flood_meta(ctx.session_id, ctx.workspace_id)
        except Exception:  # noqa: BLE001  归属无法确认时按不可用处理
            path, meta = None, {}
        meta_sid = str(meta.get("session_id") or "")
        meta_ws = str(meta.get("workspace_id") or "")
        unowned = (path is None or not path.exists()
                   or (meta_sid and meta_sid != ctx.session_id)
                   or (meta_ws and meta_ws != ctx.workspace_id))
        if unowned:
            note = "读到的拓扑快照属于全局或其它会话，本会话没有可用快照"
            topo = None
    devices = len(getattr(topo, "devices", {}) or {}) if topo is not None else 0
    links = len(getattr(topo, "links", []) or []) if topo is not None else 0
    generated = str(getattr(topo, "generated", "") or "") if topo is not None else ""
    age = None
    if topo is not None:
        try:
            from core import topology_flood

            age = topology_flood.snapshot_age_min(session=ctx.session_id) \
                if ctx.session_id else topology_flood.snapshot_age_min()
        except Exception:  # noqa: BLE001  年龄只是参考信息
            age = None

    has_vision = bool(vision_meta.get("updated_at")) and not vision_meta.get("legacy")
    if devices == 0 and not has_vision:
        raise StepSkipped(
            note or "当前会话没有拓扑快照（先执行 discover_topology 或拓扑图识读再巡检）")

    issues = list(consistency.get("issues") or [])
    if age is not None and age > 24 * 60:
        issues.append({"kind": "flood", "code": "stale_snapshot",
                       "detail": f"拓扑快照已 {age} 分钟未更新，结论仅供参考"})
    return {"available": True, "devices": devices, "links": links,
            "generated": generated, "age_min": age, "issues": issues,
            "vision_snapshot": has_vision, "note": note}


def action_report(ctx) -> dict:
    """生成巡检报告（Markdown + JSON），返回路径。"""
    from core import workflow_report

    report = workflow_report.build(ctx.spec, results=ctx.results,
                                   context=ctx.context,
                                   pending=(ctx.step.step_id,))
    ctx.ensure_active()
    md = workflow_report.write(report)
    js = workflow_report.write_json(report, path=md.with_suffix(".json"))
    return {"report_path": str(md), "report_json": str(js),
            "status": report["status"], "summary": workflow_report.summary_line(report)}


#: 动作名 → 处理函数（注册表；顺序与 fixplan2 §7.3 的依赖图一致）。
ACTIONS = {
    "inventory": action_inventory,
    "connectivity": action_connectivity,
    "device_facts": action_device_facts,
    "config_collect": action_config_collect,
    "config_diff": action_config_diff,
    "topology_check": action_topology_check,
    "report": action_report,
}


def register_handlers(engine) -> None:
    """把全部动作注册进执行引擎（幂等，可重复调用）。"""
    for name, handler in ACTIONS.items():
        engine.register(name, handler)


__all__ = ["ACTIONS", "VERSION_COMMANDS", "register_handlers",
           "action_inventory", "action_connectivity", "action_device_facts",
           "action_config_collect", "action_config_diff", "action_topology_check",
           "action_report"]
