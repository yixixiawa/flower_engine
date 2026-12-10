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
第二套并发模型，这里用单线程顺序执行 + 线程池等待实现超时；取消靠
``RequestContext`` 的事件，不靠强杀线程（Python 没有安全的强杀）。

无 Qt 依赖。
"""
from __future__ import annotations

import time
import traceback
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Callable

from core import workflow_approval, workflow_risk
from core.request_context import RequestContext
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


class WorkflowCancelled(RuntimeError):
    """执行过程中被取消（内部使用）。"""


@dataclass
class StepContext:
    """处理函数能看到的全部信息（不再自行读取任何全局会话）。"""

    context: RequestContext
    spec: WorkflowSpec
    step: "object"
    attempt: int = 1
    results: list[StepResult] = field(default_factory=list)
    _cancel: Callable[[], bool] | None = None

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
        return dict(getattr(self.step, "params", {}) or {})

    def prior(self, step_id: str) -> dict:
        """前置步骤的输出（没跑或失败时返回空 dict，调用方自己判断）。"""
        row = next((r for r in self.results if r.step_id == step_id), None)
        return dict(row.output or {}) if row is not None else {}

    def cancelled(self) -> bool:
        if self._cancel is not None and self._cancel():
            return True
        return self.context.cancelled()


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
        t0 = time.time()
        deadline = t0 + float(spec.timeout or 0 or 1e9)

        # 结果按定义顺序预置，保证报告里步骤顺序稳定（哪怕没执行也要出现）
        result.steps = [StepResult(step_id=s.step_id, action=s.action,
                                   description=s.description)
                        for s in spec.steps]
        abort_reason = ""
        order = spec.order()

        # 不用 with：超时的处理函数可能卡在阻塞 IO 上，shutdown(wait=True) 会把
        # 取消/超时一起拖住。这里显式 shutdown(wait=False)，让调用方先拿到结论。
        pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="workflow")
        try:
            for step_id in order:
                step = spec.step(step_id)
                row = result.step(step_id)
                assert step is not None and row is not None

                if abort_reason:
                    row.note = abort_reason
                    row.finish(SKIPPED)
                    continue
                if context.cancelled():
                    result.cancelled = True
                    row.note = "请求已取消"
                    row.finish(CANCELLED)
                    continue
                if time.time() >= deadline:
                    abort_reason = f"工作流整体超时（{spec.timeout}s）"
                    row.note = abort_reason
                    row.finish(SKIPPED)
                    continue

                # 依赖：只有全部前置「成功」才执行；否则明确记为未执行
                unmet = [d for d in step.depends_on
                         if (result.step(d) or StepResult(d)).status != OK]
                # 报告类步骤例外：前置没跑成也要出报告，把缺哪一步写清楚
                if unmet and step.run_on_skipped:
                    row.note = "前置步骤未成功，仍按要求生成报告：" + "、".join(unmet)
                    unmet = []
                if unmet:
                    row.note = "前置步骤未成功：" + "、".join(unmet)
                    row.finish(SKIPPED)
                    continue

                outcome, reason = self._run_step(
                    spec, step, row, result, pool, context,
                    approvals.get(step_id, ""), deadline, on_event)
                if outcome == "blocked":
                    abort_reason = reason
                    result.status = WF_BLOCKED
                elif outcome == "failed" and step.on_failure == "abort":
                    abort_reason = reason
                    result.status = WF_FAILED
                elif outcome == "cancelled":
                    result.cancelled = True
                    abort_reason = "请求已取消"
                    result.status = WF_CANCELLED

        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        # ---------------------------------------------------------- 收尾
        result.elapsed = round(time.time() - t0, 3)
        result.finished_at = _now()
        if result.status not in (WF_BLOCKED, WF_FAILED, WF_CANCELLED):
            result.status = self._final_status(result)
        result.facts = {r.step_id: dict(r.output or {}) for r in result.steps
                        if r.status == OK}
        result.report_path = next(
            (str(r.output.get("report_path")) for r in result.steps
             if r.status == OK and (r.output or {}).get("report_path")), "")
        if abort_reason and not result.error:
            result.error = abort_reason
        if own_context:
            context.release()
        return result

    # ------------------------------------------------------------ 单步
    def _run_step(self, spec: WorkflowSpec, step, row: StepResult,
                  result: WorkflowResult, pool: ThreadPoolExecutor,
                  context: RequestContext, token: str, deadline: float,
                  on_event) -> tuple[str, str]:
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
        row.started_at = _now()
        started = time.time()
        handler = self._handlers.get(step.action)

        if handler is None:
            row.finish(FAILED, error=f"未注册动作 {step.action!r} 的处理函数")
            row.error_kind = "NoHandler"
            self._emit(on_event, result, row, "failed")
            return "failed", row.error

        last_kind = ""
        for attempt in range(1, attempts + 1):
            if context.cancelled():
                row.finish(CANCELLED, error="请求已取消")
                self._emit(on_event, result, row, "cancelled")
                return "cancelled", row.error
            remaining = max(0.1, deadline - time.time())
            budget = min(float(step.timeout or 60.0), remaining)
            row.attempts = attempt
            ctx = StepContext(context=context, spec=spec, step=step,
                              attempt=attempt, results=list(result.steps))
            future = pool.submit(self._invoke, handler, ctx)
            try:
                output = future.result(timeout=budget)
            except FutureTimeout:
                future.cancel()
                row.elapsed = round(time.time() - started, 3)
                row.finish(
                    TIMEOUT,
                    error=f"步骤超时（{budget:.1f}s）：{step.action}")
                row.error_kind = "Timeout"
                self._emit(on_event, result, row, "timeout")
                return "failed", row.error
            except StepSkipped as e:
                row.note = str(e) or "步骤主动跳过"
                row.elapsed = round(time.time() - started, 3)
                row.finish(SKIPPED)
                self._emit(on_event, result, row, "skipped")
                return "ok", row.note
            except StepBlocked as e:
                row.elapsed = round(time.time() - started, 3)
                row.finish(BLOCKED, error=str(e))
                row.error_kind = "Blocked"
                self._emit(on_event, result, row, "blocked")
                return "blocked", f"步骤 {step.step_id} 被拦截：{e}"
            except StepFailed as e:
                last_kind = "StepFailed"
                row.error = str(e)
                row.error_kind = last_kind
            except Exception as e:  # noqa: BLE001  任何异常都要落到步骤记录里
                last_kind = type(e).__name__
                row.error = f"{type(e).__name__}: {e}"
                row.error_kind = last_kind
                row.output = {"traceback": traceback.format_exc(limit=3)}
            else:
                row.output = output if isinstance(output, dict) else {"value": output}
                row.elapsed = round(time.time() - started, 3)
                row.finish(OK)
                self._emit(on_event, result, row, "ok")
                return "ok", ""

            if attempt >= attempts or not _retry_allowed(last_kind, retry_on):
                break
            if time.time() >= deadline:
                break

        row.elapsed = round(time.time() - started, 3)
        row.finish(FAILED)
        self._emit(on_event, result, row, "failed")
        return "failed", f"步骤 {step.step_id} 失败：{row.error}"

    @staticmethod
    def _invoke(handler: Handler, ctx: StepContext) -> dict:
        return handler(ctx)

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
           "RISK_L0", "RISK_UNKNOWN", "TERMINAL_STEP_STATES"]
