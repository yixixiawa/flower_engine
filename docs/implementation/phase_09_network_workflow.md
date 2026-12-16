# Phase 9 设计说明：网络自动化工作流

> 对应 fixplan2 §7（P9-01 ～ P9-06）。本阶段只开放**只读巡检**，不自动执行任何
> 生产网络配置变更；写操作只保留「审批 → 执行」的通道设计，未开放调度入口。

## 1. 分层

```
core/workflow_types.py     数据模型 + 状态机（步骤/结果/风险常量，终态不可逆）
        │
core/workflow_risk.py      动作效果登记表 → 风险等级（声明 + 命令取较高）→ 放行裁决
core/workflow_approval.py  一次性审批凭据（绑定动作+参数摘要+作用域，落盘跨进程）
        │
core/workflow_engine.py    执行引擎：拓扑排序 / 依赖 / 取消 / 超时 / 重试 / 汇总
        │
core/workflow_actions.py   7 个只读动作（台账/连通/信息/配置/差异/拓扑/报告）
core/workflow_patrol.py    巡检工作流定义 + run_patrol()（跑完用完整结果重写报告）
core/workflow_report.py    Markdown + JSON 报告（成功/失败/未执行三分）
        │
mcp_tools/workflow_server.py → tools/run_patrol_workflow.py → Agent
```

**为什么分三层**：类型层保证「引擎、报告、Agent 看同一个状态词」；风险层保证
「任何动作在执行前都先被判级」；引擎层不关心具体业务，只关心依赖与结局。

## 2. 数据模型

```python
WorkflowSpec(name, steps, workspace_id, session_id, request_id,
             workflow_id, timeout, retry_policy, approval_policy, lab_mode, metadata)
WorkflowStep(step_id, action, params, depends_on, description,
             timeout, on_failure, max_attempts, approval, run_on_skipped)
StepResult(step_id, action, status, risk, attempts, elapsed, output, error, ...)
WorkflowResult(workflow_id, status, steps, facts, report_path, cancelled, ...)
```

步骤状态：`pending → running → ok | failed | skipped | blocked | cancelled | timeout`。
**终态不可逆**：`StepResult.finish()` 对已处于终态的记录直接返回，后来的成功不能覆盖失败。

工作流状态：`blocked > cancelled > failed > partial > ok`；`partial` 表示「有成功也有
失败/未执行」——报告必须能区分，而不是笼统「完成」。

## 3. 风险矩阵（P9-04）

| 效果声明 | 基础等级 | 出口 |
|---|---|---|
| `read` / `report` | L0 | 直接执行 |
| `test` | L1 | 仅 `lab_mode=True`（隔离实验环境）放行 |
| `write` | L2 | 需要绑定参数的审批凭据 |
| `destructive` | L3 | 拒绝（审批/实验模式都不放行） |
| `unknown` / 未登记 | UNKNOWN | 拒绝 |

- `by_command=True` 的动作（`exec_command` / `exec_telnet_command`）等级**完全由命令内容**
  决定：逐条 `command_guard.classify()` → allow=L0 / confirm=L2 / block=L3；没给命令 = UNKNOWN。
- 其它动作取 `max(声明等级, 命令等级)`：声明只读但参数里塞 `reboot` 会得到 L3。

## 4. 审批（P9-05）

```
digest = sha256("workflow_id|step_id|action|" + canonical_json(params))
```

- `issue()` 必须给 `approver`，且不能是 agent/model/llm 等机器标识（否则等于自批）；
- `consume()` 在同一把文件锁内完成「校验 + 写 used_at」，保证一次性；
- 校验项：存在 / 未用 / 未过期 / workflow / step / action / 摘要 / workspace / session / request；
- 存储：`data/workflow_approvals/<64hex>.json`（原子写；`purge_expired()` 清理）；
- 为什么落盘：MCP 服务端是独立子进程，内存字典在子进程里查不到主进程发的凭据。

## 5. 巡检流程（P9-02、P9-03）

```
inventory（台账）
   └─ connectivity（TCP/串口探测，不下命令）
        ├─ facts（display version，逐条过 command_guard）
        │    └─ configs（采集 + 落快照，trigger=workflow）
        │         └─ diff（最新 vs 上一版 + 安全审计）
        └─ topology（本地快照 + 一致性，不重新泛洪）
             └─ report（run_on_skipped=True：前置没跑成也要出报告）
```

- `configs` / `diff` / `topology` 都是 `on_failure="continue"`：单点失败不影响其它分支，
  整体结论为 `partial`；
- `facts` 无在线设备时 `StepSkipped`，`configs`/`diff` 随之 `skipped`，报告列在「未执行」；
- 拓扑步骤校验归属：会话快照路径不存在时 `topology_flood.load_snapshot()` 会回落全局快照，
  这种情况下**不采用**（避免把全局/别的会话拓扑写成本会话结论）。

## 6. 报告（P9-06）

固定 10 节：执行范围 / 设备列表 / 执行步骤 / 成功 / 失败 / 未执行 / 配置变化 /
拓扑变化 / 风险提示 / 建议处理措施。

- 配置正文不入报告，只写哈希、行数、差异块（脱敏）与风险证据；
- 建议由「观察到的问题」生成（离线设备、无基线、配置变化、高危项、拓扑缺失、失败步骤）；
- 落盘：`data/workflow_reports/<workflow_id前12位>-<时间戳>.{md,json}`（`.gitignore`）。

## 7. 扩展点

| 需求 | 做法 |
|---|---|
| 新增只读分析动作 | `workflow_risk.register_effect(name, "read")` + `engine.register(name, fn)` |
| 新增写操作流程 | 动作声明 `write`；执行侧传入 `approvals={step_id: token}`，token 由人工侧 `issue()` |
| 接入 GUI | 复用 `run_patrol(on_event=...)`，事件转 `GuiEvent` 投递到主线程 |
| 变更后校验（P10） | 拓扑影响分析作为 `read` 动作加入工作流，报告复用现有结构 |

## 8. 已知限制

1. 取消不能中断已进入阻塞 IO 的处理函数（Python 无安全强杀），只能保证不再启动新步骤。
2. 报告目录无保留策略，长期会累积。
3. 审批发放侧尚无 GUI 对话框。
4. 巡检不触发拓扑泛洪；快照过期只提示不自动重采。
