# Phase 4A 阶段报告：工作流报告终态收尾唯一责任方

- 基线：`7c6aedc`（Phase 3 拓扑入口统一）
- 授权范围：fixplan6 Phase 4A（报告收尾），**不含** 4B（GUI 拆分，需独立授权）
- 日期：2026-12-20

## 1. 目标与问题

fixplan6 Phase 4 第 1 条指出报告收尾存在**重复责任方**：`WorkflowEngine._finalize_report()` 在 run 结束后用最终状态重写 Markdown + JSON；`run_patrol()` 在 `engine.run()` 返回后又 `build/write/write_json` 一次，两者写同一批文件，`run_patrol` 的重写会把 `_finalize_report` 的步骤 output 状态同步覆盖。

## 2. 审计结论（先审计后动手）

| 审计项 | 结论 |
|---|---|
| `workflow_report.build()` 的 `context` 参数 | 函数体内**零引用**（80-147 行），run_patrol 传 context 与不传内容一致 → 删除重写块不改变报告内容 |
| 报告写入点（全库） | 共 3 处：`action_report` 草稿、`_finalize_report` 终态、`run_patrol` 二次重写 |
| `run_patrol` 生产调用方 | 仅 MCP `run_patrol_workflow` 一处，删除尾部重写块不影响外部接口 |
| 异常退出覆盖 | `_finalize_report` 在 `try/finally` 之后无条件执行（engine.py:305），report 步骤 `run_on_skipped=True` 保证失败/取消时仍生成报告 |

**决策**：定 `WorkflowEngine._finalize_report` 为唯一终态报告责任方；`run_patrol` 只组装 spec、调用 engine、返回结果与摘要。

## 3. 改动明细（2 个文件 + 1 个新测试）

| 文件 | 改动 |
|---|---|
| `core/workflow_patrol.py` | 删除 `run_patrol()` 尾部 `workflow_report.build/write/write_json` 重写块与 `result.error` 污染逻辑；移除函数内 `from core import workflow_report`；更新模块 docstring 与函数 docstring 中"由 run_patrol 重写"的过时说明 |
| `core/workflow_engine.py` | `_finalize_report()` 调用 `workflow_report.build(spec, result=result, context=context)` 补透传 `context`，与草稿生成（`action_report`）走完全相同的 build 契约 |
| `tests/test_workflow_report_owner.py`（新增 184 行） | 5 项测试：write 计数证明 run_patrol 不二次写、Markdown/JSON 内容一致、三处状态一致、异常退出（WF_FAILED）仍有终态报告、部分完成（WF_PARTIAL）状态一致 |

**写入次数契约**：全流程 md/json 各写 **2 次**（`action_report` 草稿 1 + `_finalize_report` 终态 1）。改动前为 3 次（多一次 run_patrol 重写）。

## 4. 边界与未处理项

- **4B（GUI 拆分）未触碰**：`git diff --name-only` 确认零 GUI 改动，符合 4A/4B 分离提交要求。4B 的前置条件（真实耦合观察、单功能域边界、信号/槽清单）尚未满足，需单独授权。
- 保留 `action_report` 的中间草稿写入——fixplan6 第 4 条"保留必要的中间报告生成"明确要求。
- `context` 当前在 `build()` 中未使用，透传只为契约一致、防未来漂移，不改变现有行为。

## 5. 验证结果

| 项目 | 结果 |
|---|---|
| 基线定向（4 个 workflow 测试文件） | 56 passed |
| 改动后定向 | 56 passed |
| 新增专项 `test_workflow_report_owner.py` | 5 passed |
| 定向回归（含 MCP server 静态断言） | 77 passed |
| 全量回归 | EXIT=0（进度 100%，1 skipped） |
| CI 口径 `-m "not integration"` | 854 tests / 0 failures / 0 errors / 1 skipped |
| compileall / git diff --check / 敏感扫描 | 全 0 |
| 阶段边界 | 4B GUI 零改动；run_patrol 零报告写入（静态证据） |

> 说明：全量/CI 回归退出码 0，末尾出现的"命令被安全策略拦截"是 pytest 临时目录清理触发的环境保护提示，发生在测试结果输出之后，不影响已通过的结论，未重试同一命令。

## 6. 交付

- 报告随本阶段 commit 入库（§0.7）。
- 独立 commit，**不推送**（本地领先远端 4：Phase 1/2/3/4A）。
- 下一步：fixplan6 执行顺序 `4A → 6 → 4B → 5`，Phase 6（离线网络隔离质量协议）先行，4B 需满足前置条件并单独授权。
