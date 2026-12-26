"""工作流报告（fixplan2 Phase 9 / P9-06）。

硬规则：**失败步骤不能被写成成功**
----------------------------------
报告不「重新判断」步骤结局，只读 :class:`core.workflow_types.StepResult` 的
终态。三步分离统计：成功 / 失败（含超时）/ 未执行（含跳过、取消、拦截），
任何一项都不合并进「已完成」。这样「某步挂了但报告看着很漂亮」在结构上
不可能出现。

报告内容（对应 fixplan2 §7.6）
------------------------------
1. 执行范围（工作区 / 会话 / 请求 / 起止时间）
2. 设备列表（在线状态、是否采到配置）
3. 执行步骤（状态、风险等级、耗时、错误）
4. 成功步骤 5. 失败步骤 6. 未执行步骤
7. 配置变化 8. 拓扑变化 9. 风险提示 10. 建议处理措施

配置正文**不进报告**：只写哈希、行数、差异块与脱敏后的风险证据
（脱敏在 :mod:`core.config_audit` 完成），避免报告变成口令泄漏渠道。
"""
from __future__ import annotations

import datetime
import json
import os
from pathlib import Path

from core.paths import BASE_DIR
from core.workflow_types import (
    BLOCKED,
    CANCELLED,
    FAILED,
    OK,
    PENDING,
    RUNNING,
    SKIPPED,
    STEP_TEXT,
    TIMEOUT,
    WF_BLOCKED,
    WF_CANCELLED,
    WF_FAILED,
    WF_OK,
    WF_PARTIAL,
    WORKFLOW_TEXT,
    StepResult,
    WorkflowResult,
    WorkflowSpec,
)

ROOT = BASE_DIR / "data" / "workflow_reports"

#: 报告里单类差异块最多显示多少个（完整数据在快照文件里，报告只做摘要）
MAX_HUNKS = 40


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _stamp() -> str:
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _overall_status(steps: list[StepResult], pending: tuple[str, ...] = ()) -> str:
    """与引擎一致的推导规则（报告不能自成一套）。"""
    states = [s.status for s in steps if s.step_id not in pending]
    if BLOCKED in states:
        return WF_BLOCKED
    if CANCELLED in states:
        return WF_CANCELLED
    if FAILED in states or TIMEOUT in states:
        return WF_PARTIAL if OK in states else WF_FAILED
    if SKIPPED in states:
        return WF_PARTIAL
    if PENDING in states or RUNNING in states:
        return WF_PARTIAL
    return WF_OK if OK in states else WF_FAILED


def build(spec: WorkflowSpec, *, result: WorkflowResult | None = None,
          results: list[StepResult] | None = None,
          context=None, pending: tuple[str, ...] = ()) -> dict:
    """把执行记录整理成结构化报告（dict），不落盘。

    Args:
        result: 完整执行结果（优先）。
        results: 只有步骤记录时用（例如报告步骤在执行过程中生成草稿）。
        pending: 仍在执行的步骤 ID（草稿报告用，避免把「正在跑」写成成功）。
    """
    rows: list[StepResult] = list(results or (result.steps if result else []))
    by_id = {r.step_id: r for r in rows}
    ordered: list[StepResult] = []
    for step in spec.steps:
        row = by_id.get(step.step_id)
        if row is None:
            row = StepResult(step_id=step.step_id, action=step.action,
                             description=step.description)
        ordered.append(row)

    facts = dict(result.facts or {}) if result is not None else {
        r.step_id: dict(r.output or {}) for r in ordered if r.status == OK}

    scope = {
        "workflow_id": spec.workflow_id,
        "workflow_name": spec.name,
        "workspace_id": (result.workspace_id if result else spec.workspace_id),
        "session_id": (result.session_id if result else spec.session_id),
        "request_id": (result.request_id if result else spec.request_id),
        "started_at": (result.started_at if result else ""),
        "finished_at": (result.finished_at if result else ""),
        "elapsed": (round(float(result.elapsed), 3) if result else 0.0),
        "lab_mode": bool(spec.lab_mode),
        "generated_at": _now(),
        "status": (result.status if result else _overall_status(ordered, pending)),
    }

    devices = _devices(facts)
    steps = [r.as_dict() for r in ordered]
    if pending:
        for row in steps:
            if row["step_id"] in pending and row["status"] not in (OK, FAILED, SKIPPED):
                row["status_text"] = "执行中（报告由此步骤生成）"

    config_changes = _config_changes(facts)
    topology = _topology(facts)
    risks, recommendations = _risks_and_advice(facts, ordered, config_changes)

    return {
        "scope": scope,
        "status": scope["status"],
        "status_text": WORKFLOW_TEXT.get(scope["status"], scope["status"]),
        "devices": devices,
        "steps": steps,
        "ok_steps": [s for s in steps if s["status"] == OK],
        "failed_steps": [s for s in steps if s["status"] in (FAILED, TIMEOUT)],
        "skipped_steps": [s for s in steps
                          if s["status"] in (SKIPPED, CANCELLED)
                          or s["step_id"] in pending],
        "blocked_steps": [s for s in steps if s["status"] == BLOCKED],
        "counts": _counts(steps, pending),
        "config_changes": config_changes,
        "topology_changes": topology,
        "risks": risks,
        "recommendations": recommendations,
        "error": (result.error if result else ""),
        "report_path": (result.report_path if result else ""),
    }


def _counts(steps: list[dict], pending: tuple[str, ...]) -> dict:
    out = {state: 0 for state in STEP_TEXT}
    for row in steps:
        out[row["status"]] = out.get(row["status"], 0) + 1
    out["total"] = len(steps)
    out["success"] = sum(1 for r in steps if r["status"] == OK)
    out["failed"] = sum(1 for r in steps if r["status"] in (FAILED, TIMEOUT))
    out["skipped"] = sum(1 for r in steps if r["status"] in (SKIPPED, CANCELLED))
    out["blocked"] = sum(1 for r in steps if r["status"] == BLOCKED)
    out["unsuccessful"] = out["failed"] + out["skipped"] + out["blocked"]
    return out


def _devices(facts: dict) -> list[dict]:
    """设备清单 + 在线状态 + 快照落盘情况（跨步骤汇总，缺失字段留空不猜）。"""
    inv = (facts.get("inventory") or {}).get("devices") or []
    online = {str(r.get("key") or ""): bool(r.get("online"))
              for r in (facts.get("connectivity") or {}).get("results") or []}
    facts_by = {str(r.get("key") or ""): r
                for r in (facts.get("facts") or {}).get("devices") or []}
    snaps = {str(r.get("device_id") or ""): r
             for r in (facts.get("configs") or {}).get("snapshots") or []}
    rows: list[dict] = []
    for dev in inv:
        key = str(dev.get("key") or "")
        status = "未知"
        if key in online:
            status = "在线" if online[key] else "离线"
        rows.append({
            "key": key,
            "name": dev.get("name") or key,
            "transport": dev.get("transport", ""),
            "address": dev.get("host") or dev.get("serial_port", ""),
            "vendor": dev.get("vendor", ""),
            "model": dev.get("model", ""),
            "online": status,
            "info": (facts_by.get(key) or {}).get("summary", ""),
            "snapshot": (snaps.get(key) or {}).get("snapshot_id", ""),
            "config_lines": (snaps.get(key) or {}).get("line_count", 0),
        })
    return rows


def _config_changes(facts: dict) -> list[dict]:
    rows = (facts.get("diff") or {}).get("changes") or []
    out: list[dict] = []
    for ch in rows:
        out.append({
            "device": ch.get("device") or ch.get("device_id", ""),
            "changed": bool(ch.get("changed")),
            "has_baseline": bool(ch.get("has_baseline")),
            "added": ch.get("added", 0),
            "removed": ch.get("removed", 0),
            "changed_lines": ch.get("changed_lines", 0),
            "hunks": [{"header": h.get("header", ""),
                       "lines": _hunk_lines(h)} for h in
                      (ch.get("hunks") or [])[:MAX_HUNKS]],
            "categories": ch.get("categories") or [],
            "note": ch.get("note", ""),
            "error": ch.get("error", ""),
        })
    return out


def _hunk_lines(hunk: dict) -> list[str]:
    """差异块行统一成 ``+行 / -行 / 空格行`` 文本（diff 代码块直接可用）。"""
    lines: list[str] = []
    for item in hunk.get("lines") or []:
        if isinstance(item, dict):
            mark = str(item.get("type") or " ")
            lines.append(f"{mark if mark in '+-' else ' '}{item.get('text', '')}")
        else:
            lines.append(str(item))
    return lines


def _topology(facts: dict) -> dict:
    data = facts.get("topology") or {}
    return {
        "available": bool(data.get("available")),
        "devices": data.get("devices", 0),
        "links": data.get("links", 0),
        "generated": data.get("generated", ""),
        "age_min": data.get("age_min"),
        "issues": data.get("issues") or [],
        "note": data.get("note", ""),
    }


def _risks_and_advice(facts: dict, steps: list[StepResult],
                      config_changes: list[dict]) -> tuple[list[dict], list[str]]:
    """风险汇总 + 建议。建议必须对得上「看到的问题」，不放通用套话。"""
    risks: list[dict] = []
    for item in (facts.get("diff") or {}).get("risks") or []:
        evidence = item.get("evidence") or ""
        if isinstance(evidence, (list, tuple)):
            evidence = "；".join(str(x) for x in evidence)
        risks.append({
            "device": item.get("device", ""),
            "rule": item.get("id", ""),
            "severity": item.get("severity", ""),
            "title": item.get("title", ""),
            "advice": item.get("advice", ""),
            "evidence": evidence,
        })

    advice: list[str] = []
    offline = [d["name"] for d in _devices(facts) if d["online"] == "离线"]
    if offline:
        advice.append(f"检查离线设备的链路/电源/管理地址：{'、'.join(offline[:8])}"
                      f"{' 等' if len(offline) > 8 else ''}")
    no_baseline = [c["device"] for c in config_changes if not c["has_baseline"]]
    if no_baseline:
        advice.append("以下设备只有一份配置快照、暂无比较基线，建议先建立基线："
                      + "、".join(no_baseline[:8]))
    changed = [c["device"] for c in config_changes if c.get("changed")]
    if changed:
        advice.append("以下设备配置相对上一版有变化，请确认变更为预期操作："
                      + "、".join(changed[:8]))
    high = [r for r in risks if r["severity"] == "high"]
    if high:
        advice.append(f"存在 {len(high)} 项高危配置（弱口令/明文管理协议等），"
                      f"按条目 advice 逐项整改，整改后再跑一次巡检确认")
    topo = _topology(facts)
    if not topo["available"]:
        advice.append("本工作区还没有拓扑快照，先执行 discover_topology 再巡检，"
                      "否则无法判断链路/分区影响")
    elif topo["issues"]:
        advice.append("拓扑快照存在一致性问题，建议重新采集拓扑：" +
                      "；".join(str(i.get("code", i)) for i in topo["issues"][:4]))
    failed = [s for s in steps if s.status in (FAILED, TIMEOUT)]
    if failed:
        advice.append("失败步骤必须先修通再复跑，不要在缺数据的基础上做变更决策："
                      + "、".join(f"{s.step_id}（{s.error or s.status}）"
                                 for s in failed[:5]))
    if not advice:
        advice.append("本次巡检未发现需要立即处理的问题；建议保持周期巡检并保留配置基线")
    return risks, advice


# ---------------------------------------------------------------- 渲染 / 落盘
def render_markdown(report: dict) -> str:
    """渲染 Markdown 报告（结构固定，便于人工审阅与归档）。"""
    scope = report["scope"]
    counts = report["counts"]
    lines: list[str] = [
        f"# 巡检报告：{scope['workflow_name']}",
        "",
        f"- 结论：**{report['status_text']}**",
        f"- 工作区：`{scope['workspace_id']}`｜会话：`{scope['session_id'] or '（未指定）'}`",
        f"- 请求 ID：`{scope['request_id'] or '（未指定）'}`",
        f"- 工作流 ID：`{scope['workflow_id']}`",
        f"- 执行时间：{scope['started_at'] or '—'} → {scope['finished_at'] or '—'}"
        f"（{scope['elapsed']}s）",
        f"- 运行模式：{'隔离实验模式' if scope['lab_mode'] else '普通模式'}",
        f"- 报告生成：{scope['generated_at']}",
        "",
        "## 1. 执行范围",
        "",
        f"- 设备 {len(report['devices'])} 台；"
        f"步骤 {counts['total']} 个：成功 {counts['success']}、失败 {counts['failed']}、"
        f"未执行 {counts['skipped']}、拦截 {counts['blocked']}",
    ]
    if report.get("error"):
        lines.append(f"- 终止原因：{report['error']}")
    lingering = [s for s in report["steps"] if s.get("termination_requested")
                 and not s.get("termination_confirmed")]
    if lingering:
        lines.append("- 执行状态：以下任务已请求终止，但线程仍在运行；"
                     "其迟到结果不会采纳，协作取消生效前不得视为已彻底终止："
                     + "、".join(f"{s['step_id']}（{s.get('cancel_reason') or '已请求终止'}）"
                                for s in lingering))
    lines += ["", "## 2. 设备列表", ""]
    if report["devices"]:
        lines += ["| 设备 | 地址 | 厂商/型号 | 在线 | 配置快照 | 配置行数 |",
                  "|---|---|---|---|---|---|"]
        for d in report["devices"]:
            lines.append(
                f"| {d['name']} | {d['address'] or '—'} | "
                f"{d['vendor'] or '—'}/{d['model'] or '—'} | {d['online']} | "
                f"{'有' if d['snapshot'] else '无'} | {d['config_lines']} |")
    else:
        lines.append("（本次未读取到设备台账，或台账为空）")

    lines += ["", "## 3. 执行步骤", "",
              "| 步骤 | 动作 | 状态 | 风险 | 耗时(s) | 说明 |",
              "|---|---|---|---|---|---|"]
    for s in report["steps"]:
        note = s["error"] or s["note"] or ""
        lines.append(f"| {s['step_id']} | {s['action']} | {s['status_text']} | "
                     f"{s['risk_text']} | {s['elapsed']} | {_cell(note)} |")

    lines += ["", "## 4. 成功步骤", ""]
    lines += [f"- {s['step_id']}（{s['description'] or s['action']}）"
              for s in report["ok_steps"]] or ["（无）"]
    lines += ["", "## 5. 失败步骤", ""]
    lines += [f"- {s['step_id']}（{s['description'] or s['action']}）："
              f"{s['error'] or '未给出原因'}" for s in report["failed_steps"]] or ["（无）"]
    lines += ["", "## 6. 未执行步骤", ""]
    for s in report["skipped_steps"]:
        lines.append(f"- {s['step_id']}：{s['note'] or s['status_text']}")
    for s in report["blocked_steps"]:
        lines.append(f"- {s['step_id']}：被拦截 — {s['error'] or s['note']}")
    if not report["skipped_steps"] and not report["blocked_steps"]:
        lines.append("（无）")

    lines += ["", "## 7. 配置变化", ""]
    if report["config_changes"]:
        for c in report["config_changes"]:
            if c["error"]:
                lines.append(f"- {c['device']}：比较失败 — {c['error']}")
            elif not c["has_baseline"]:
                lines.append(f"- {c['device']}：只有一份快照，暂无基线可比较")
            elif not c["changed"]:
                lines.append(f"- {c['device']}：与上一版一致（未变化）")
            else:
                cats = "、".join(c["categories"]) if c["categories"] else "未分类"
                lines.append(f"- {c['device']}：+{c['added']} / -{c['removed']} 行，"
                             f"涉及 {cats}")
                for hunk in c["hunks"]:
                    lines.append("")
                    lines.append("```diff")
                    lines += [str(x) for x in hunk.get("lines") or []]
                    lines.append("```")
    else:
        lines.append("（本次未产生可比较的配置快照）")

    lines += ["", "## 8. 拓扑变化", ""]
    topo = report["topology_changes"]
    if topo["available"]:
        lines.append(f"- 快照：设备 {topo['devices']} 台、链路 {topo['links']} 条，"
                     f"生成于 {topo['generated'] or '未知时间'}")
        if topo["age_min"] is not None:
            lines.append(f"- 快照年龄：约 {topo['age_min']} 分钟")
        if topo["issues"]:
            lines.append("- 一致性问题：" + "；".join(
                str(i.get("detail", i)) for i in topo["issues"][:6]))
    else:
        lines.append(f"- 无可用拓扑快照{('：' + topo['note']) if topo['note'] else ''}")

    lines += ["", "## 9. 风险提示", ""]
    if report["risks"]:
        for r in report["risks"]:
            lines.append(f"- [{r['severity'] or '?'}] {r['device']} · {r['title']}"
                         f"（{r['rule']}）")
            if r["evidence"]:
                lines.append(f"  证据：{_cell(r['evidence'])}")
    else:
        lines.append("（未命中已知风险规则）")

    lines += ["", "## 10. 建议处理措施", ""]
    lines += [f"- {a}" for a in report["recommendations"]]

    lines += ["", "---", "",
              "本报告由 flower_engine 工作流引擎自动生成：失败与未执行步骤不会计入成功；"
              "配置正文不入报告，敏感值已脱敏。"]
    return "\n".join(lines)


def _cell(text: str) -> str:
    return str(text or "").replace("|", "\\|").replace("\n", " ")[:160]


def write(report: dict, path: Path | str | None = None,
          *, root: Path | None = None) -> Path:
    """把报告写成 Markdown（原子写）。返回文件路径。"""
    target = Path(path) if path else (
        Path(root or ROOT) /
        f"{report['scope']['workflow_id'][:12]}-{_stamp()}.md")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(render_markdown(report), encoding="utf-8")
    os.replace(tmp, target)
    return target


def write_json(report: dict, path: Path | str | None = None,
               *, root: Path | None = None) -> Path:
    """同时留一份 JSON（便于脚本/后续阶段读取，不用解析 Markdown）。"""
    target = Path(path) if path else (
        Path(root or ROOT) /
        f"{report['scope']['workflow_id'][:12]}-{_stamp()}.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target


def summary_line(report: dict) -> str:
    """一行摘要（工具回给模型的短文本，避免把整篇报告塞进上下文）。"""
    c = report["counts"]
    blocked = f"/拦截 {c['blocked']}" if c["blocked"] else ""
    return (f"{report['status_text']}：设备 {len(report['devices'])} 台，"
            f"步骤 成功 {c['success']}/失败 {c['failed']}/未执行 {c['skipped']}"
            f"{blocked}，风险 {len(report['risks'])} 项")


__all__ = ["ROOT", "build", "render_markdown", "write", "write_json",
           "summary_line", "MAX_HUNKS"]
