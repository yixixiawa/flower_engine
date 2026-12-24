"""工作流执行引擎（fixplan2 Phase 9 / P9-01、P9-03、P9-04、P9-05）。

职责
----
把「一串有依赖的动作」按顺序跑完，并如实记录每一步的结局：

- **依赖**：Kahn 拓扑排序（:meth:`core.workflow_types.WorkflowSpec.order`），
  前置步骤没成功，后续步骤记 ``skipped`` 而不是「成功但没数据」；
- **失败终止 / 部分完成**：步骤 ``on_failure="abort"`` 时终止后续并把整体标
  ``failed``；``"continue"`` 时继续跑不依赖它的分支，整体标 ``partial``；
- **取消**：每一步、每次重试前都检查同一个
  :class:`core.request_context.RequestContext`，取消后不再启动新步骤；
- **超时**：单步超时与整体超时双重限制，超时记 ``timeout``（不是 failed，
  报告要能区分「跑错了」和「跑太久」）；
- **安全**：每个步骤先过 :mod:`core.workflow_risk`，L2 需要绑定参数的审批，
  L3/UNKNOWN 直接拦截（:mod:`core.workflow_approval`）；
- **作用域**：所有步骤共用**同一个** RequestContext 对象，引擎只读不改，
  处理函数拿到的 ``session_id`` 就是请求启动时冻结的那个。

为什么不用 asyncio
------------------
现有设备通道（Telnet/串口）是阻塞 IO，MCP 工具也是同步函数。为了不引入
第二套并发模型，这里用顺序编排 + 每次尝试独立守护线程实现超时；取消靠
``RequestContext`` 与 :class:`core.workflow_execution.ExecutionHandle` 的事件，
不靠强杀线程（Python 没有安全的强杀）。超时后未退出的线程会被明确标记，
其迟到结果不被采纳；配置落盘另有锁内取消检查。

无 Qt 依赖。
"""
from __future__ import annotations

import copy
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from core import workflow_approval, workflow_risk
from core.request_context import RequestContext, resolve_session
from core.workflow_execution import ExecutionHandle, WorkflowCancelled
from core.workflow_types import (
    BLOCKED,
    CANCELLED,
    FAILED,
    OK,
    PENDING,
    RISK_L0,
    RISK_UNKNOWN,
    RUNNING,
    SKIPPED,
    TERMINAL_STEP_STATES,
    TIMEOUT,
    WF_BLOCKED,
    WF_CANCELLED,
    WF_FAILED,
    WF_OK,
    WF_PARTIAL,
    WF_RUNNING,
    StepBlocked,
    StepFailed,
    StepResult,
    StepSkipped,
    WorkflowResult,
    WorkflowSpec,
    WorkflowSpecError,
    _now,
)

Handler = Callable[["StepContext"], dict]

#: 收尾报告不再使用工作流剩余时间：整体超时时它可能只剩 1ms。
#: 报告是本地渲染 + 两次原子写，10s 已足够排除慢盘抖动；步骤显式声明的
#: timeout 也限制在 1~10s，既不能无限等待，也不会因工作流超时被立即取消。
FINAL_REPORT_TIMEOUT = 10.0
FINAL_REPORT_TIMEOUT_MIN = 1.0


@dataclass
class StepContext:
    """处理函数能看到的全部信息（不再自行读取任何全局会话）。"""

    context: RequestContext
    spec: WorkflowSpec
    step: "object"
    attempt: int = 1
    results: list[StepResult] = field(default_factory=list)
    _cancel: Callable[[], bool] | None = None
    _execution: ExecutionHandle | None = None
    _allow_cancel: bool = True
    _execution_deadline: float = float("inf")
    #: 参数深拷贝失败时的说明（退化浅拷贝，但不吞异常导致步骤失败）。
    param_copy_note: str = ""

    @property
    def workflow_id(self) -> str:
        return self.spec.workflow_id

    @property
    def session_id(self) -> str:
        return self.context.session_id

    @property
    def workspace_id(self) -> str:
        return self.context.workspace_id

    @property
    def request_id(self) -> str:
        return self.context.request_id

    @property
    def params(self) -> dict:
        """步骤参数的独立副本。

        嵌套 dict/list 必须深拷贝：动作内部改写参数不能回流到 ``step.params``，
        否则审批摘要绑定的参数与真正执行的参数会悄悄分家。不可深拷贝的对象
        （连接句柄等）退化为浅拷贝并记录 note，不因拷贝失败让整个步骤失败。
        """
        raw = getattr(self.step, "params", {}) or {}
        try:
            return copy.deepcopy(dict(raw))
        except Exception as e:  # noqa: BLE001  退化但不吞掉动作本身的执行
            self.param_copy_note = (
                f"参数深拷贝失败（{type(e).__name__}），已退化为浅拷贝："
                "动作内请勿改写嵌套参数")
            return dict(raw)

    def prior(self, step_id: str) -> dict:
        """前置步骤的输出快照（没跑或失败时返回空 dict，调用方自己判断）。

        返回深拷贝：后台迟到线程改写自己手里的快照不影响这里读到的值。
        """
        row = next((r for r in self.results if r.step_id == step_id), None)
        return copy.deepcopy(dict(row.output or {})) if row is not None else {}

    def cancelled(self) -> bool:
        if not self._allow_cancel:
            return False
        if self._execution is not None and self._execution.cancel_requested:
            return True
        if self._cancel is not None and self._cancel():
            return True
        return self.context.cancelled()

    def ensure_active(self) -> None:
        """动作内协作取消检查点；报告步骤可在取消后运行。"""
        if self.cancelled():
            raise WorkflowCancelled("请求已取消")

    def remaining_seconds(self) -> float:
        """本次尝试剩余预算；动作可据此收紧底层 IO 超时。"""
        if self._execution is None:
            return 60.0
        return max(0.01, self._execution_deadline - time.monotonic())

    def check_cancelled(self) -> None:
        self.ensure_active()


class WorkflowEngine:
    """动作 → 处理函数的注册表 + 执行器。实例无全局状态（可并发跑多个工作流）。"""

    def __init__(self, handlers: dict[str, Handler] | None = None):
        self._handlers: dict[str, Handler] = dict(handlers or {})

    # ------------------------------------------------------------ 注册
    def register(self, action: str, handler: Handler) -> None:
        name = str(action or "").strip()
        if not name:
            raise ValueError("action 不能为空")
        if not callable(handler):
            raise TypeError(f"动作 {name} 的处理函数不可调用")
        self._handlers[name] = handler

    def actions(self) -> list[str]:
        return sorted(self._handlers)

    def has(self, action: str) -> bool:
        return str(action or "").strip() in self._handlers

    # ------------------------------------------------------------ 执行
    def run(self, spec: WorkflowSpec, *, context: RequestContext | None = None,
            approvals: dict[str, str] | None = None,
            on_event: Callable[[dict], None] | None = None) -> WorkflowResult:
        """执行工作流。定义非法直接抛 :class:`WorkflowSpecError`（不跑半套）。

        Args:
            approvals: ``{step_id: approval_token}``；只对 L2/强制审批的步骤有用，
                token 由人类侧通过 :func:`core.workflow_approval.issue` 发放。
        """
        problems = spec.validate()
        if problems:
            raise WorkflowSpecError("工作流定义非法：" + "；".join(problems))

        # 全局隔离 Phase 2：Workflow 请求身份必须一致；有 context 时与 spec 冲突
        # 直接拒绝，不静默以 context 覆盖 spec 的会话归属。
        resolve_session(context, spec.session_id)
        own_context = context is None
        if context is None:
            context = RequestContext.create(
                session=spec.session_id, workspace_id=spec.workspace_id,
                request_id=spec.request_id)
        spec.request_id = spec.request_id or context.request_id
        approvals = dict(approvals or {})

        result = WorkflowResult(
            workflow_id=spec.workflow_id, name=spec.name,
            workspace_id=context.workspace_id, session_id=context.session_id,
            request_id=context.request_id, status=WF_RUNNING,
            metadata={"lab_mode": bool(spec.lab_mode), "steps": len(spec.steps)},
        )
        result.started_at = _now()
        t0 = time.monotonic()
        deadline = t0 + float(spec.timeout or 0 or 1e9)

        # 结果按定义顺序预置，保证报告里步骤顺序稳定（哪怕没执行也要出现）
        result.steps = [StepResult(step_id=s.step_id, action=s.action,
                                   description=s.description)
                        for s in spec.steps]
        abort_reason = ""
        order = spec.order()
        report_rows: list[StepResult] = []
        try:
            for step_id in order:
                step = spec.step(step_id)
                row = result.step(step_id)
                assert step is not None and row is not None
                # 只有显式的 report 动作可在中止后收尾；不能借 run_on_skipped
                # 把配置写入类动作塞进失败/取消后的执行窗口。
                final_report = bool(step.run_on_skipped and step.action == "report")

                # P0-04：中止后只放行明确声明 run_on_skipped 的最终报告步骤。
                if abort_reason:
                    if not final_report:
                        row.note = abort_reason
                        if context.cancelled():
                            result.cancelled = True
                            row.finish(CANCELLED)
                        else:
                            row.finish(SKIPPED)
                        continue
                    row.note = "工作流已中止，仍生成收尾报告：" + abort_reason
                if context.cancelled() and not final_report:
                    result.cancelled = True
                    row.note = "请求已取消"
                    row.finish(CANCELLED)
                    continue
                if time.monotonic() >= deadline and not final_report:
                    abort_reason = f"工作流整体超时（{spec.timeout}s）"
                    row.note = abort_reason
                    row.timeout_scope = "workflow"
                    row.finish(SKIPPED)
                    continue

                unmet = [d for d in step.depends_on
                         if (result.step(d) or StepResult(d)).status != OK]
                if unmet and final_report:
                    row.note = "前置步骤未成功，仍按要求生成报告：" + "、".join(unmet)
                    unmet = []
                if unmet:
                    row.note = "前置步骤未成功：" + "、".join(unmet)
                    row.finish(SKIPPED)
                    continue

                try:
                    outcome, reason = self._run_step(
                        spec, step, row, result, context,
                        approvals.get(step_id, ""), deadline, on_event,
                        allow_cancel=not final_report,
                        final_report=final_report)
                except Exception as e:  # noqa: BLE001  安全/编排异常也必须落步骤记录
                    row.finish(FAILED, error=f"工作流编排异常：{type(e).__name__}: {e}")
                    row.error_kind = type(e).__name__
                    outcome, reason = "failed", row.error
                if final_report:
                    report_rows.append(row)
                if outcome == "blocked":
                    abort_reason = reason
                    if not result.cancelled:
                        result.status = WF_BLOCKED
                elif outcome == "failed" and step.on_failure == "abort":
                    abort_reason = reason
                    if not result.cancelled:
                        result.status = WF_FAILED
                elif outcome == "cancelled":
                    result.cancelled = True
                    abort_reason = "请求已取消"
                    result.status = WF_CANCELLED

        finally:
            if own_context:
                context.release()

        # ---------------------------------------------------------- 收尾
        result.elapsed = round(time.monotonic() - t0, 3)
        result.finished_at = _now()
        if result.status not in (WF_BLOCKED, WF_FAILED, WF_CANCELLED):
            result.status = self._final_status(result)
        result.facts = {r.step_id: dict(r.output or {}) for r in result.steps
                        if r.status == OK}
        result.report_path = next(
            (str(r.output.get("report_path")) for r in report_rows
             if r.status == OK and (r.output or {}).get("report_path")), "")
        if abort_reason and not result.error:
            result.error = abort_reason
        # 报告步骤此前看到的是 running 草稿；终态确定后用完整结果覆盖一次。
        self._finalize_report(result, report_rows, context, spec)
        return result

    # ------------------------------------------------------------ 单步
    def _run_step(self, spec: WorkflowSpec, step, row: StepResult,
                  result: WorkflowResult, context: RequestContext, token: str,
                  deadline: float, on_event, *, allow_cancel: bool = True,
                  final_report: bool = False) -> tuple[str, str]:
        """执行一个步骤。返回 ``(outcome, reason)``，outcome ∈ ok/failed/blocked/cancelled。"""
        assessment = workflow_risk.assess(step.action, step.params)
        row.risk = assessment.level
        row.risk_detail = assessment.reason

        # 1) 风险裁决（先判后跑：不给「跑起来再说」的机会）
        approval_ok = False
        if token:
            try:
                record = workflow_approval.consume(
                    token, workflow_id=spec.workflow_id, step_id=step.step_id,
                    action=step.action, params=step.params,
                    workspace_id=context.workspace_id,
                    session_id=context.session_id,
                    request_id=context.request_id)
                approval_ok = True
                row.approval_id = str(record.get("digest") or "")[:12]
            except workflow_approval.ApprovalDenied as e:
                row.finish(BLOCKED, error=f"审批校验失败（{e.code}）：{e}")
                self._emit(on_event, result, row, "blocked")
                return "blocked", f"步骤 {step.step_id} 审批校验失败：{e}"

        allowed, code, why = workflow_risk.authorize(
            assessment, lab_mode=bool(spec.lab_mode), approval_ok=approval_ok)
        if step.approval == "required" and not approval_ok:
            allowed, code, why = False, "approval_required", "该步骤声明为强制审批"
        if not allowed:
            row.note = why
            row.finish(BLOCKED, error=f"{code}: {why}")
            self._emit(on_event, result, row, "blocked")
            return "blocked", f"步骤 {step.step_id} 被拦截（{code}）：{why}"

        # 2) 尝试执行（含重试 / 超时）
        attempts = int(step.max_attempts or 0) or int(
            (spec.retry_policy or {}).get("max_attempts") or 1)
        attempts = max(1, attempts)
        retry_on = [str(x) for x in (spec.retry_policy or {}).get("retry_on") or []]
        row.status = RUNNING
        row.execution_state = "waiting"
        row.started_at = _now()
        started = time.monotonic()
        handler = self._handlers.get(step.action)

        if handler is None:
            row.finish(FAILED, error=f"未注册动作 {step.action!r} 的处理函数")
            row.error_kind = "NoHandler"
            row.execution_state = "finished"
            row.termination_confirmed = True
            self._emit(on_event, result, row, "failed")
            return "failed", row.error

        last_kind = ""
        for attempt in range(1, attempts + 1):
            if context.cancelled() and not allow_cancel:
                row.finish(CANCELLED, error="请求已取消")
                self._emit(on_event, result, row, "cancelled")
                return "cancelled", row.error
            if final_report:
                # 收尾报告拥有独立预算，不能继承已经耗尽的全局截止时间。
                remaining = _final_report_budget(step.timeout)
                budget = remaining
                timeout_scope = "final_report"
            else:
                remaining = max(0.001, deadline - time.monotonic())
                budget = min(float(step.timeout or 60.0), remaining)
                timeout_scope = ("workflow" if budget >= remaining else "step")
            row.attempts = attempt
            execution = ExecutionHandle()
            attempt_deadline = time.monotonic() + budget
            # 传快照而非真实 StepResult：迟到线程改写自己的 results 不会污染
            # 最终 WorkflowResult（W1）。每次尝试都重新取快照，重试能看到最新状态。
            ctx = StepContext(
                context=context, spec=spec, step=step, attempt=attempt,
                results=[r.snapshot() for r in result.steps],
                _execution=execution, _allow_cancel=allow_cancel,
                _execution_deadline=attempt_deadline)
            # 每次尝试独立守护线程；超时的旧尝试不会占住后续步骤的队列。
            worker = threading.Thread(target=self._execute_attempt,
                                      args=(handler, ctx, execution),
                                      name=f"workflow-{spec.workflow_id[:8]}-{step.step_id}",
                                      daemon=True)
            execution.start()
            worker.start()
            while not execution.done_event.wait(0.02):
                if context.cancelled() and allow_cancel:
                    execution.request_cancel("请求已取消")
                if time.monotonic() >= attempt_deadline and not execution.cancel_requested:
                    reason = ("收尾报告超时" if final_report else
                              "工作流整体超时" if budget >= remaining else
                              "步骤执行超时")
                    execution.request_cancel(reason)
                if execution.cancel_requested:
                    # 给协作取消一个很短的退出窗口；仍不退出就立即返回，不等待 IO。
                    grace_end = time.monotonic() + 0.05
                    while not execution.done_event.is_set() and time.monotonic() < grace_end:
                        execution.done_event.wait(0.005)
                    break
            if execution.cancel_requested and not execution.done_event.is_set():
                # 已请求退出但仍在阻塞：如实记录，不声称「真正终止」。
                row.elapsed = round(time.monotonic() - started, 3)
                row.termination_requested = True
                row.termination_confirmed = False
                row.execution_state = execution.state
                row.cancel_reason = execution.cancel_reason
                cancelled = context.cancelled() and allow_cancel
                row.timeout_scope = "" if cancelled else timeout_scope
                row.finish(CANCELLED if cancelled else TIMEOUT,
                           error=execution.cancel_reason)
                row.error_kind = "Cancelled" if cancelled else "Timeout"
                self._emit(on_event, result, row, row.status)
                return ("cancelled" if cancelled else "failed"), row.error

            # 到这里线程已退出；取消/超时后迟到的成功输出一律丢弃。
            row.execution_state = "finished"
            # W5：只要请求过终止就必须成对记录 requested；线程在宽限期内退出时
            # 走这个分支（不是上面的「未退出」分支），此前只写了 confirmed，会留下
            # requested=False 却 confirmed=True 的矛盾结论。
            if execution.cancel_requested:
                row.termination_requested = True
                row.cancel_reason = row.cancel_reason or execution.cancel_reason
            row.termination_confirmed = True
            if ctx.param_copy_note:
                row.note = (row.note + "；" if row.note else "") + ctx.param_copy_note
            error = execution.error
            if error is not None:
                if isinstance(error, WorkflowCancelled):
                    row.cancel_reason = str(error)
                    cancelled = context.cancelled() and allow_cancel
                    row.finish(CANCELLED if cancelled else TIMEOUT,
                               error=str(error) or "执行已取消")
                    row.error_kind = "Cancelled" if cancelled else "Timeout"
                    row.timeout_scope = "" if cancelled else (
                        "workflow" if budget >= remaining else "step")
                    row.elapsed = round(time.monotonic() - started, 3)
                    self._emit(on_event, result, row, row.status)
                    return ("cancelled" if cancelled else "failed"), row.error
                if isinstance(error, StepSkipped):
                    row.note = str(error) or "步骤主动跳过"
                    row.elapsed = round(time.monotonic() - started, 3)
                    row.finish(SKIPPED)
                    self._emit(on_event, result, row, "skipped")
                    return "ok", row.note
                if isinstance(error, StepBlocked):
                    row.elapsed = round(time.monotonic() - started, 3)
                    row.finish(BLOCKED, error=str(error))
                    row.error_kind = "Blocked"
                    self._emit(on_event, result, row, "blocked")
                    return "blocked", f"步骤 {step.step_id} 被拦截：{error}"
                if isinstance(error, StepFailed):
                    last_kind = "StepFailed"
                    row.error = str(error)
                else:
                    last_kind = type(error).__name__
                    row.error = f"{type(error).__name__}: {error}"
                    row.output = {"traceback": "".join(traceback.format_exception(
                        type(error), error, error.__traceback__, limit=3))}
                row.error_kind = last_kind
            else:
                if execution.cancel_requested:
                    row.late_result_discarded = True
                    row.cancel_reason = execution.cancel_reason
                    cancelled = context.cancelled() and allow_cancel
                    row.timeout_scope = "" if cancelled else (
                        "workflow" if budget >= remaining else "step")
                    row.finish(CANCELLED if cancelled else TIMEOUT,
                               error="取消/超时后的迟到结果已丢弃")
                else:
                    row.output = execution.output
                    row.elapsed = round(time.monotonic() - started, 3)
                    row.finish(OK)
                    self._emit(on_event, result, row, "ok")
                    return "ok", ""

            if attempt >= attempts or not _retry_allowed(last_kind, retry_on):
                break
            if time.monotonic() >= deadline:
                break

        row.elapsed = round(time.monotonic() - started, 3)
        row.finish(FAILED)
        self._emit(on_event, result, row, "failed")
        return "failed", f"步骤 {step.step_id} 失败：{row.error}"

    @staticmethod
    def _execute_attempt(handler: Handler, ctx: StepContext,
                         execution: ExecutionHandle) -> None:
        try:
            execution.finish(handler(ctx))
        except BaseException as e:  # noqa: BLE001  线程异常必须回传给编排线程
            execution.finish(error=e)

    def _finalize_report(self, result: WorkflowResult, rows: list[StepResult],
                         context: RequestContext, spec: WorkflowSpec) -> None:
        """用最终状态重渲染报告草稿，不重复执行 report handler 的副作用。"""
        for row in rows:
            if row.status != OK:
                continue
            step = spec.step(row.step_id)
            if step is None or step.action != "report":
                continue
            report_path = str((row.output or {}).get("report_path") or "").strip()
            if not report_path:
                result.metadata["report_finalization_error"] = (
                    "报告步骤未返回 report_path，保留其原始输出")
                continue
            try:
                from core import workflow_report

                markdown_path = Path(report_path)
                if not markdown_path.is_file():
                    result.metadata["report_finalization_error"] = (
                        f"报告草稿不存在，保留其原始输出：{markdown_path}")
                    continue
                # 与草稿生成（action_report）用同一组 build 参数：context 透传，
                # 保证终态报告与草稿报告走完全相同的构建契约（fixplan6 Phase 4A）。
                report = workflow_report.build(spec, result=result, context=context)
                json_path = Path(str((row.output or {}).get("report_json") or
                                     markdown_path.with_suffix(".json")))
                workflow_report.write(report, path=markdown_path)
                workflow_report.write_json(report, path=json_path)
                result.report_path = str(markdown_path)
                # W3：报告文件已是终态，但报告步骤的 output 仍是 handler 执行时的
                # 草稿值（status/summary/counts）。同步这些派生字段，避免步骤输出、
                # 报告文件、工作流结果三处结论矛盾。report_path/report_json 不动，
                # 也不重新执行 handler 的副作用。
                out = dict(row.output or {})
                out["status"] = report.get("status", result.status)
                out["status_text"] = report.get("status_text", "")
                out["summary"] = workflow_report.summary_line(report)
                out["counts"] = dict(report.get("counts") or {})
                row.output = out
            except Exception as e:  # noqa: BLE001  草稿保留，终态仍如实返回
                result.metadata["report_finalization_error"] = (
                    f"报告收尾失败，保留草稿：{type(e).__name__}: {e}")

    @staticmethod
    def _emit(on_event, result: WorkflowResult, row: StepResult, kind: str) -> None:
        if on_event is None:
            return
        try:
            on_event({"kind": kind, "workflow_id": result.workflow_id,
                      "step": row.as_dict(),
                      "counts": result.counts()})
        except Exception:  # noqa: BLE001  事件订阅者出错不能影响编排
            pass

    @staticmethod
    def _final_status(result: WorkflowResult) -> str:
        """按步骤结局推导整体状态（成功/失败/未执行分开计，绝不美化）。"""
        counts = result.counts()
        if counts.get(BLOCKED):
            return WF_BLOCKED
        if counts.get(CANCELLED):
            return WF_CANCELLED
        if counts.get(FAILED) or counts.get(TIMEOUT):
            return WF_PARTIAL if counts.get(OK) else WF_FAILED
        if counts.get(SKIPPED):
            return WF_PARTIAL
        if counts.get(PENDING) or counts.get(RUNNING):
            return WF_FAILED            # 没跑完又没被取消：属于异常收尾
        return WF_OK if counts.get(OK) else WF_FAILED


def _final_report_budget(step_timeout: float) -> float:
    """收尾报告的独立预算：显式值限制在 1~10 秒，未声明时用 10 秒。"""
    try:
        declared = float(step_timeout or 0)
    except (TypeError, ValueError):
        declared = 0.0
    return min(max(declared or FINAL_REPORT_TIMEOUT,
                   FINAL_REPORT_TIMEOUT_MIN), FINAL_REPORT_TIMEOUT)


def _retry_allowed(kind: str, retry_on: list[str]) -> bool:
    """是否重试：``retry_on`` 为空表示「任何异常都重试一次」，否则按名字白名单。"""
    if not kind:
        return False
    if kind in ("Blocked", "NoHandler"):
        return False
    if not retry_on:
        return True
    return kind in retry_on


__all__ = ["StepContext", "WorkflowEngine", "WorkflowCancelled", "Handler",
           "FINAL_REPORT_TIMEOUT", "RISK_L0", "RISK_UNKNOWN",
           "TERMINAL_STEP_STATES"]
