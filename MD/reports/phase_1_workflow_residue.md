# 阶段 1 报告：Workflow 终态与取消恢复残留（W1～W5）

> 依据：`MD/shchedule/fixplan5_execution_plan.md` 阶段 1
> 基线：HEAD `4aa2b4b`（阶段 0 已提交），工作区干净，本地 ahead 2
> 日期：2026-12-14

## 一、五项修复

| 编号 | 问题 | 修复 | 证据位置 |
|---|---|---|---|
| W1 | `StepContext.results=list(result.steps)` 浅拷贝，迟到线程可改共享 `StepResult` | `StepResult.snapshot()` 深拷贝可变字段；引擎传快照列表；`prior()` 也返回深拷贝 | `core/workflow_types.py`、`core/workflow_engine.py` |
| W2 | `StepContext.params=dict(...)` 对嵌套参数仍共享 | `params` 改深拷贝；不可深拷贝对象退化为浅拷贝并记录 `param_copy_note`，note 落到 `row.note` | `core/workflow_engine.py` |
| W3 | 报告终态覆盖后 `row.output["status"]/["summary"]` 仍是草稿值 | `_finalize_report()` 同步 `status/status_text/summary/counts`，不动 report_path/report_json，不重跑 handler | `core/workflow_engine.py` |
| W4 | 连通性动作无取消检查，内部探测无回调 | `probe_all`/`_probe_one` 增加 `check_cancelled`，每台探测前检查；`action_connectivity` 入口检查并传回调 | `core/device_registry.py`、`core/workflow_actions.py` |
| W5 | 协作退出后 `termination_requested=False` 但 `confirmed=True` | 线程正常退出分支在 `cancel_requested` 时成对设置 requested 与 cancel_reason | `core/workflow_engine.py` |

### 关键设计决策

1. **快照而非冻结对象**：不把 `StepResult` 改成 frozen dataclass（会破坏执行期状态推进），
   改为提供 `snapshot()`，仅给后台线程读。每次尝试重新取快照，重试能看到最新状态。
2. **深拷贝失败不升级为步骤失败**：参数是动作自己要用的数据，一个不可拷贝的句柄不应
   让整个步骤失败；退化为浅拷贝 + note 审计，同时提示动作不要改嵌套参数。
3. **W3 只同步派生字段**：report_path/report_json 是 handler 的真实副作用产物，不被覆盖；
   只把随终态变化的 status/summary/counts 写回，避免「报告文件说失败、步骤输出说成功」。
4. **W4 取消的两层语义**：入口 `ensure_active()` 处理「取消后才启动该步骤」；
   每台回调处理「执行中取消」。已进入 socket 的探测无法精确中断，由工作流层按
   「已请求、未确认」如实记录，不谎称强杀。

## 二、测试

新增 8 项专项测试（在 `tests/test_workflow_recovery.py`）：

- W1：迟到 handler 改 ctx.results 不影响最终结果；snapshot 独立
- W2：嵌套参数深拷贝后原定义不变；不可深拷贝对象退化并记录 note
- W3：报告步骤 output 状态与最终报告一致，report_path 保留
- W4：取消回调后不再发起新探测并标 skipped；动作入口取消不进入探测
- W5：宽限期内协作退出同时记录 requested 与 confirmed

`tests/test_workflow_patrol.py` 的 `fake_probe` 签名增加 `check_cancelled` 兼容新接口。

## 三、验证结果（CPython 3.14.11）

| 检查项 | 结果 |
|---|---|
| 基线定向测试（改动前） | 45 passed，`EXIT=0` |
| 新增专项测试 | 8 passed，`EXIT=0` |
| 定向测试全集 | 53 passed，`EXIT=0` |
| 全量测试 | 893 passed / 1 skipped，`EXIT=0` |
| 离线测试 `-m "not integration"` | 全通过，`EXIT=0`，1 skipped |
| `compileall core gui mcp_tools tests` | `EXIT=0` |
| `git diff --check` | 通过 |
| 敏感信息扫描（变更文件） | 无命中 |

ChromeDB 的 `asyncio.iscoroutinefunction` 弃用警告不是失败项。

## 四、未解决项

CI 在 Linux + 3.14.11 下的实跑结果须在 push 后确认；本阶段未推送。
既有 CI 失败（run `49196384157`）日志仍受限，具体原因未知，本阶段不声称修复。
