"""工作流数据模型（fixplan2 Phase 9 / P9-01、P9-03）。

为什么单独一层「类型」而不是塞进引擎
--------------------------------------
工作流要跨三处使用：执行引擎（跑）、报告系统（写）、Agent 工具（回）。
如果三者各自定义一套 dict 结构，报告里就会出现「引擎认为成功、报告写成失败」
这种自相矛盾。这里把状态、风险等级、步骤、结果统一成**唯一一份**定义，
引擎只负责推进状态，报告只负责读状态——谁都不能自己编一个状态字符串。

不可变与可变的边界
------------------
- ``WorkflowStep`` / ``WorkflowSpec``：定义，创建后不再修改（frozen）；
- ``StepResult`` / ``WorkflowResult``：执行记录，随执行推进而更新（可变）。

状态机（终态不可逆）
--------------------
    PENDING → RUNNING → OK | FAILED | SKIPPED | BLOCKED | CANCELLED | TIMEOUT

``OK/FAILED/SKIPPED/BLOCKED/CANCELLED/TIMEOUT`` 都是终态：一旦写入不再改。
特别是 **FAILED 不能被后来的成功覆盖**——「某个必要步骤失败时不能继续生成
声称完整的结果」（fixplan2 §7.4 P9-03）靠的就是这条硬规则。

无 Qt / 无网络依赖，纯标准库，便于单测与打包。
"""
from __future__ import annotations

import copy
import datetime
import uuid
from dataclasses import dataclass, field

# ---------------------------------------------------------------- 步骤状态
PENDING = "pending"
RUNNING = "running"
OK = "ok"
FAILED = "failed"
SKIPPED = "skipped"
BLOCKED = "blocked"
CANCELLED = "cancelled"
TIMEOUT = "timeout"

TERMINAL_STEP_STATES = frozenset({OK, FAILED, SKIPPED, BLOCKED, CANCELLED, TIMEOUT})
SUCCESS_STATES = frozenset({OK})
#: 「没做成」的步骤：报告里必须与成功分开统计，不能合并成「完成」。
UNSUCCESS_STATES = frozenset({FAILED, SKIPPED, BLOCKED, CANCELLED, TIMEOUT})

STEP_TEXT = {
    PENDING: "待执行", RUNNING: "执行中", OK: "成功", FAILED: "失败",
    SKIPPED: "未执行", BLOCKED: "已拦截", CANCELLED: "已取消", TIMEOUT: "超时",
}

# ---------------------------------------------------------------- 工作流状态
WF_PENDING = "pending"
WF_RUNNING = "running"
WF_OK = "ok"
WF_PARTIAL = "partial"
WF_FAILED = "failed"
WF_BLOCKED = "blocked"
WF_CANCELLED = "cancelled"

WORKFLOW_TEXT = {
    WF_PENDING: "待执行", WF_RUNNING: "执行中", WF_OK: "全部成功",
    WF_PARTIAL: "部分完成", WF_FAILED: "执行失败", WF_BLOCKED: "被安全策略拦截",
    WF_CANCELLED: "已取消",
}

# ---------------------------------------------------------------- 风险等级
#: 与 fixplan2 §7.4 P9-04 一一对应；UNKNOWN 排最后，表示「没查到 = 更危险」。
RISK_L0 = "L0"        # 只读
RISK_L1 = "L1"        # 仅隔离/测试环境可执行的低风险验证
RISK_L2 = "L2"        # 写操作，必须人工审批
RISK_L3 = "L3"        # 高风险，拒绝
RISK_UNKNOWN = "unknown"

RISK_ORDER = {RISK_L0: 0, RISK_L1: 1, RISK_L2: 2, RISK_L3: 3, RISK_UNKNOWN: 4}
RISK_TEXT = {
    RISK_L0: "L0-只读", RISK_L1: "L1-测试验证", RISK_L2: "L2-需审批",
    RISK_L3: "L3-高危", RISK_UNKNOWN: "UNKNOWN-未登记",
}


def rank(level: str) -> int:
    """风险等级比较用的序号（未知等级按最高处理）。"""
    return RISK_ORDER.get(str(level), RISK_ORDER[RISK_UNKNOWN])


def risky(a: str, b: str) -> str:
    """取两个等级里更高的那个。"""
    return a if rank(a) >= rank(b) else b


# ---------------------------------------------------------------- 异常
class WorkflowError(RuntimeError):
    """工作流层异常基类。"""


class WorkflowSpecError(WorkflowError):
    """工作流定义非法（重复步骤 / 依赖缺失 / 依赖成环 / 空步骤）。"""


class StepFailed(WorkflowError):
    """步骤内部判定失败（区别于 Python 异常，用来给出干净的失败原因）。"""


class StepSkipped(Exception):  # noqa: N818  语义是「跳过」，不是错误
    """步骤主动跳过（例如没有在线设备、没有拓扑快照）。

    不是失败：报告里计入「未执行」而不是「失败」，但依赖它的后续步骤同样跳过，
    避免拿不到数据却继续生成「看起来完整」的结论。
    """


class StepBlocked(WorkflowError):
    """步骤被安全策略拦截（L3 / UNKNOWN / 未审批的 L2）。"""


# ---------------------------------------------------------------- 定义
@dataclass(frozen=True)
class WorkflowStep:
    """一个步骤的定义（执行前固定，执行中不改）。

    Attributes:
        step_id: 工作流内唯一 ID，依赖引用它的名字。
        action: 动作名，映射到注册的处理函数；**风险等级由动作的效果声明决定**，
            不允许直接写 ``risk="L0"`` 自证清白（见 :mod:`core.workflow_risk`）。
        params: 传给处理函数的参数（审批摘要会覆盖它）。
        depends_on: 前置步骤（必须全部成功才会执行）。
        on_failure: ``abort``（默认，终止后续）/ ``continue``（继续跑无依赖的步骤，
            整体结论记为「部分完成」）。
        max_attempts: 单个步骤最多尝试次数（含首次）；``0`` 表示沿用工作流策略。
        approval: ``inherit``（按风险等级决定）或 ``required``（强制审批）。
        run_on_skipped: 前置步骤「未执行」时是否仍要运行。默认 ``False``（缺数据就不产出）；
            只有**报告类**步骤该打开——它的职责恰恰是把「哪一步没跑」写清楚，
            否则一旦采集失败就连报告都没有，运维看不到任何结论。
    """

    step_id: str
    action: str
    params: dict = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    description: str = ""
    timeout: float = 60.0
    on_failure: str = "abort"
    max_attempts: int = 0
    approval: str = "inherit"
    run_on_skipped: bool = False

    def __post_init__(self) -> None:
        if self.on_failure not in ("abort", "continue"):
            raise WorkflowSpecError(
                f"步骤 {self.step_id} 的 on_failure 只能是 abort/continue，"
                f"收到 {self.on_failure!r}")
        if self.approval not in ("inherit", "required"):
            raise WorkflowSpecError(
                f"步骤 {self.step_id} 的 approval 只能是 inherit/required，"
                f"收到 {self.approval!r}（不允许声明「不需要审批」来降低等级）")


@dataclass
class WorkflowSpec:
    """一次工作流执行的定义。

    作用域字段（workspace/session/request）必须显式带：所有步骤继承同一份
    :class:`core.request_context.RequestContext`，不允许执行中途重新读取全局会话。
    """

    name: str
    steps: list[WorkflowStep]
    workspace_id: str = "default"
    session_id: str = ""
    request_id: str = ""
    workflow_id: str = ""
    timeout: float = 300.0
    retry_policy: dict = field(default_factory=lambda: {"max_attempts": 1,
                                                        "retry_on": []})
    approval_policy: dict = field(default_factory=lambda: {"L2": "require",
                                                           "L1": "lab_only",
                                                           "L3": "deny",
                                                           "unknown": "deny"})
    lab_mode: bool = False
    metadata: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.workflow_id = str(self.workflow_id or "").strip() or uuid.uuid4().hex
        self.workspace_id = str(self.workspace_id or "default").strip() or "default"
        self.session_id = str(self.session_id or "").strip()
        self.request_id = str(self.request_id or "").strip()

    # ------------------------------------------------------------ 校验
    def validate(self) -> list[str]:
        """返回问题清单（空表示合法）。不抛异常，便于一次性把所有问题报出来。"""
        problems: list[str] = []
        if not str(self.name or "").strip():
            problems.append("工作流缺少名称")
        if not self.steps:
            problems.append("工作流没有任何步骤")
            return problems
        seen: set[str] = set()
        for step in self.steps:
            sid = str(step.step_id or "").strip()
            if not sid:
                problems.append("存在缺少 step_id 的步骤")
                continue
            if sid in seen:
                problems.append(f"步骤 ID 重复：{sid}")
            seen.add(sid)
            if not str(step.action or "").strip():
                problems.append(f"步骤 {sid} 缺少 action")
        for step in self.steps:
            for dep in step.depends_on:
                if dep not in seen:
                    problems.append(f"步骤 {step.step_id} 依赖不存在的步骤 {dep}")
                if dep == step.step_id:
                    problems.append(f"步骤 {step.step_id} 依赖自身")
        if not problems:
            try:
                self.order()
            except WorkflowSpecError as e:
                problems.append(str(e))
        return problems

    def order(self) -> list[str]:
        """拓扑排序（Kahn）。返回步骤 ID 执行顺序；成环抛 :class:`WorkflowSpecError`。

        顺序在同一份定义下稳定（同层按声明顺序），便于报告与测试复现。
        """
        ids = [s.step_id for s in self.steps]
        index = {sid: i for i, sid in enumerate(ids)}
        indeg = {sid: 0 for sid in ids}
        edges: dict[str, list[str]] = {sid: [] for sid in ids}
        for step in self.steps:
            for dep in step.depends_on:
                if dep not in indeg:
                    raise WorkflowSpecError(
                        f"步骤 {step.step_id} 依赖不存在的步骤 {dep}")
                indeg[step.step_id] += 1
                edges[dep].append(step.step_id)
        ready = sorted([sid for sid, n in indeg.items() if n == 0],
                       key=lambda s: index[s])
        order: list[str] = []
        while ready:
            sid = ready.pop(0)
            order.append(sid)
            for nxt in edges[sid]:
                indeg[nxt] -= 1
                if indeg[nxt] == 0:
                    ready.append(nxt)
            ready.sort(key=lambda s: index[s])
        if len(order) != len(ids):
            remaining = [sid for sid in ids if sid not in order]
            raise WorkflowSpecError(f"步骤依赖成环，无法排序：{remaining}")
        return order

    def step(self, step_id: str) -> WorkflowStep | None:
        return next((s for s in self.steps if s.step_id == step_id), None)

    def as_dict(self) -> dict:
        return {
            "workflow_id": self.workflow_id,
            "name": self.name,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "timeout": self.timeout,
            "lab_mode": bool(self.lab_mode),
            "retry_policy": dict(self.retry_policy or {}),
            "approval_policy": dict(self.approval_policy or {}),
            "steps": [{"step_id": s.step_id, "action": s.action,
                       "description": s.description, "depends_on": list(s.depends_on),
                       "on_failure": s.on_failure, "timeout": s.timeout,
                       "run_on_skipped": bool(s.run_on_skipped)}
                      for s in self.steps],
        }


# ---------------------------------------------------------------- 结果
def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@dataclass
class StepResult:
    """一个步骤的执行记录（成功/失败/跳过都要有记录，报告据此区分）。"""

    step_id: str
    action: str = ""
    description: str = ""
    status: str = PENDING
    risk: str = RISK_UNKNOWN
    risk_detail: str = ""
    attempts: int = 0
    started_at: str = ""
    finished_at: str = ""
    elapsed: float = 0.0
    output: dict = field(default_factory=dict)
    error: str = ""
    error_kind: str = ""
    note: str = ""
    approval_id: str = ""
    # P11-02：超时/取消后线程可能仍在运行，不能只写一个 timeout 终态就假装结束。
    execution_state: str = "waiting"
    termination_requested: bool = False
    termination_confirmed: bool = False
    cancel_reason: str = ""
    late_result_discarded: bool = False
    timeout_scope: str = ""

    @property
    def ok(self) -> bool:
        return self.status == OK

    def snapshot(self) -> "StepResult":
        """返回可变字段全部独立的副本，供后台线程只读使用。

        引擎把快照放进 ``StepContext.results``：超时后仍在运行的迟到线程即便改写
        自己手里的 ``StepResult``（含嵌套 output），也不会污染已经返回给调用方的
        ``WorkflowResult.steps``。不返回 frozen 对象是为了不破坏执行期的状态推进。
        """
        dup = copy.copy(self)
        dup.output = copy.deepcopy(self.output) if self.output else {}
        return dup

    def finish(self, status: str, *, error: str = "") -> None:
        """写入终态。已处于终态时不再覆盖（终态不可逆）。"""
        if self.status in TERMINAL_STEP_STATES:
            return
        self.status = status
        self.finished_at = _now()
        if error:
            self.error = error

    def as_dict(self) -> dict:
        return {
            "step_id": self.step_id,
            "action": self.action,
            "description": self.description,
            "status": self.status,
            "status_text": STEP_TEXT.get(self.status, self.status),
            "risk": self.risk,
            "risk_text": RISK_TEXT.get(self.risk, self.risk),
            "risk_detail": self.risk_detail,
            "attempts": self.attempts,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": round(float(self.elapsed), 3),
            "error": self.error,
            "error_kind": self.error_kind,
            "note": self.note,
            "approval_id": self.approval_id,
            "execution_state": self.execution_state,
            "termination_requested": self.termination_requested,
            "termination_confirmed": self.termination_confirmed,
            "cancel_reason": self.cancel_reason,
            "late_result_discarded": self.late_result_discarded,
            "timeout_scope": self.timeout_scope,
            "output": dict(self.output or {}),
        }


@dataclass
class WorkflowResult:
    """一次工作流执行的汇总结果。"""

    workflow_id: str
    name: str = ""
    workspace_id: str = "default"
    session_id: str = ""
    request_id: str = ""
    status: str = WF_PENDING
    steps: list[StepResult] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""
    elapsed: float = 0.0
    cancelled: bool = False
    error: str = ""
    facts: dict = field(default_factory=dict)
    report_path: str = ""
    metadata: dict = field(default_factory=dict)

    # ------------------------------------------------------------ 查询
    def step(self, step_id: str) -> StepResult | None:
        return next((s for s in self.steps if s.step_id == step_id), None)

    def by_status(self, *states: str) -> list[StepResult]:
        wanted = set(states)
        return [s for s in self.steps if s.status in wanted]

    @property
    def ok_steps(self) -> list[StepResult]:
        return self.by_status(OK)

    @property
    def failed_steps(self) -> list[StepResult]:
        return self.by_status(FAILED, TIMEOUT)

    @property
    def skipped_steps(self) -> list[StepResult]:
        return self.by_status(SKIPPED, CANCELLED)

    @property
    def blocked_steps(self) -> list[StepResult]:
        return self.by_status(BLOCKED)

    def counts(self) -> dict:
        """按状态计数；``ok`` 与 ``unsuccessful`` 分开算，报告不能混。"""
        out = {state: 0 for state in STEP_TEXT}
        for s in self.steps:
            out[s.status] = out.get(s.status, 0) + 1
        out["total"] = len(self.steps)
        out["success"] = sum(1 for s in self.steps if s.status in SUCCESS_STATES)
        out["unsuccessful"] = sum(1 for s in self.steps
                                  if s.status in UNSUCCESS_STATES)
        return out

    def as_dict(self) -> dict:
        return {
            "workflow_id": self.workflow_id,
            "name": self.name,
            "workspace_id": self.workspace_id,
            "session_id": self.session_id,
            "request_id": self.request_id,
            "status": self.status,
            "status_text": WORKFLOW_TEXT.get(self.status, self.status),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed": round(float(self.elapsed), 3),
            "cancelled": bool(self.cancelled),
            "error": self.error,
            "report_path": self.report_path,
            "counts": self.counts(),
            "steps": [s.as_dict() for s in self.steps],
            "facts": dict(self.facts or {}),
            "metadata": dict(self.metadata or {}),
        }
