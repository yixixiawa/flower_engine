"""只读巡检工作流（fixplan2 Phase 9 / P9-02、P9-03）。

流程（依赖关系与 fixplan2 §7.3 一致）
-------------------------------------
    设备清单
       │
       ▼
    连通性检查
       │
       ▼
    基础信息采集
       ├── 配置采集 ──→ 配置 Diff
       ▼
    拓扑检查
       │
       ▼
    报告生成

设计取舍
--------
- **只读**：全流程不下发任何配置命令；命令执行前逐条过 ``command_guard``。
- **缺数据就说缺**：没有在线设备 → 基础信息采集 ``skipped``，配置采集与 Diff
  跟着 ``skipped``，报告把它们列入「未执行」，整体结论是「部分完成」，
  不会出现「巡检成功但什么也没查」。
- **配置采集失败不终止整条流程**（``on_failure="continue"``）：运维最需要看到的
  恰恰是「哪台设备没采到」，报告要能落盘；拓扑检查与报告照常执行。
- **报告步骤排在最后**，其终态收尾由 :class:`~core.workflow_engine.WorkflowEngine`
  的 ``_finalize_report`` 统一负责：engine.run() 返回前用完整结果重写报告草稿，
  确保报告里连「报告步骤」自己的状态也是准的。:func:`run_patrol` 只负责组装 spec、
  调用 engine 并返回结果/摘要，不重复写报告文件（fixplan6 Phase 4A）。

无 Qt / 无网络依赖（网络只发生在动作内部，测试可替换动作）。
"""
from __future__ import annotations

from core.request_context import RequestContext
from core.workflow_engine import WorkflowEngine
from core.workflow_types import (
    WF_PARTIAL,
    WORKFLOW_TEXT,
    WorkflowResult,
    WorkflowSpec,
    WorkflowStep,
)

#: 巡检步骤定义（ID / 动作 / 依赖 / 是否致命）。
STEPS: tuple[dict, ...] = (
    {"step_id": "inventory", "action": "inventory",
     "description": "读取本工作区设备台账", "depends_on": ()},
    {"step_id": "connectivity", "action": "connectivity",
     "description": "检查设备连通性（TCP/串口）", "depends_on": ("inventory",)},
    {"step_id": "facts", "action": "device_facts",
     "description": "采集设备基础信息（display version）", "depends_on": ("connectivity",)},
    {"step_id": "configs", "action": "config_collect",
     "description": "采集运行配置并落快照", "depends_on": ("facts",),
     "on_failure": "continue", "timeout": 180.0},
    {"step_id": "diff", "action": "config_diff",
     "description": "比较配置变化与风险项", "depends_on": ("configs",),
     "on_failure": "continue"},
    {"step_id": "topology", "action": "topology_check",
     "description": "检查拓扑快照与一致性", "depends_on": ("connectivity",),
     "on_failure": "continue"},
    {"step_id": "report", "action": "report",
     "description": "生成巡检报告", "depends_on": ("diff", "topology"),
     "timeout": 60.0, "run_on_skipped": True},
)

DEFAULT_TIMEOUT = 900.0


def build_spec(session: str = "", workspace_id: str | None = None,
               devices: list[str] | None = None, *, request_id: str = "",
               lab_mode: bool = False, timeout: float = DEFAULT_TIMEOUT,
               workflow_id: str = "") -> WorkflowSpec:
    """构造只读巡检工作流定义（不执行任何动作）。"""
    ws = str(workspace_id or "").strip()
    if not ws:
        try:
            from core.device_registry import workspace_for_session

            ws = workspace_for_session(str(session or ""))
        except Exception:  # noqa: BLE001  台账不可读时落 default，与其它模块一致
            ws = "default"
    steps = [
        WorkflowStep(
            step_id=s["step_id"], action=s["action"],
            description=s["description"],
            depends_on=tuple(s.get("depends_on") or ()),
            on_failure=str(s.get("on_failure") or "abort"),
            timeout=float(s.get("timeout") or 120.0),
            run_on_skipped=bool(s.get("run_on_skipped")),
            params={"devices": list(devices or [])} if s["step_id"] == "inventory"
            else {},
        )
        for s in STEPS
    ]
    return WorkflowSpec(name="只读巡检", steps=steps, workspace_id=ws,
                        session_id=str(session or ""), request_id=request_id,
                        timeout=timeout, workflow_id=workflow_id,
                        lab_mode=bool(lab_mode),
                        metadata={"kind": "patrol", "devices": list(devices or [])})


def default_engine() -> WorkflowEngine:
    """带全部巡检动作的引擎。"""
    from core import workflow_actions

    engine = WorkflowEngine()
    workflow_actions.register_handlers(engine)
    return engine


def run_patrol(session: str = "", workspace_id: str | None = None,
               devices: list[str] | None = None, *,
               context: RequestContext | None = None,
               approvals: dict[str, str] | None = None,
               engine: WorkflowEngine | None = None,
               on_event=None, lab_mode: bool = False,
               timeout: float = DEFAULT_TIMEOUT) -> WorkflowResult:
    """执行一次只读巡检，返回执行结果（报告已落盘，路径在 ``result.report_path``）。

    报告的终态收尾由 :meth:`core.workflow_engine.WorkflowEngine._finalize_report`
    在 engine.run() 内部统一完成；本函数不再二次重写报告文件（fixplan6 Phase 4A）。
    """
    spec = build_spec(session=session, workspace_id=workspace_id,
                      devices=devices, lab_mode=lab_mode, timeout=timeout)
    own_context = context is None
    if own_context:
        context = RequestContext.create(session=spec.session_id,
                                        workspace_id=spec.workspace_id,
                                        request_id=spec.request_id)
    engine = engine or default_engine()
    try:
        return engine.run(spec, context=context, approvals=approvals,
                          on_event=on_event)
    finally:
        # 全局隔离 Phase 3：引擎对外部传入的 context 不负责释放；本函数自建的
        # 身份必须由自己在终态（成功/异常/取消/超时）释放，避免注册表泄漏。
        if own_context:
            context.release()


def summarize(result: WorkflowResult) -> str:
    """给模型/用户看的短摘要（不含配置正文，避免撑爆上下文）。"""
    c = result.counts()
    lines = [f"巡检结论：{WORKFLOW_TEXT.get(result.status, result.status)}"
             f"（工作区 {result.workspace_id} / 会话 {result.session_id or '未指定'}）",
             f"步骤：成功 {c['success']}、失败 {c['failed']}、"
             f"未执行 {c['skipped']}、拦截 {c['blocked']}（共 {c['total']}）"]
    for row in result.steps:
        mark = {"ok": "✓", "failed": "✗", "timeout": "⏱", "skipped": "·",
                "blocked": "⛔", "cancelled": "×"}.get(row.status, "?")
        detail = row.error or row.note or ""
        lines.append(f"{mark} {row.step_id}（{row.description or row.action}）"
                     f"{('：' + detail[:120]) if detail else ''}")
    if result.report_path:
        lines.append(f"报告：{result.report_path}")
    return "\n".join(lines)


__all__ = ["STEPS", "build_spec", "default_engine", "run_patrol", "summarize",
           "WF_PARTIAL"]
