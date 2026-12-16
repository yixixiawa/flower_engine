# P11-02：Workflow 超时与异常恢复整改报告

## 1. 范围

对应 `fixplan3.md` 的 P0-03、P0-04，以及工作流测试条目中的超时、持续运行、延迟写入、中途异常、主动取消、并发工作流、报告步骤异常后执行。

本阶段只整改工作流执行与配置采集的取消/落盘边界，不扩展到 ModelRouter、工作区迁移或审批身份。

## 2. 基线

- 整改前全量：864 tests，0 failures，0 errors，1 skipped。
- 复现：单步 timeout=0.03s 后，`run_on_skipped=True` 的报告步骤仍为 skipped。
- 根因：`abort_reason` 分支先于报告特判，直接把所有剩余步骤置为 skipped。
- 根因：超时仅调用 `Future.cancel()`；运行中的线程无法被取消，且没有执行状态、协作检查点或迟到结果隔离。

## 3. 实施内容

### 3.1 执行状态跟踪

新增 `core/workflow_execution.py`：

- `ExecutionHandle` 跟踪 waiting / running / termination_requested / finished。
- 请求取消与线程退出分离，提供 `ensure_active()` 协作检查点。
- 迟到结果只进入句柄，不自动进入工作流 facts。

`StepResult` 与 `as_dict()` 新增：

- `execution_state`
- `termination_requested`
- `termination_confirmed`
- `cancel_reason`
- `late_result_discarded`
- `timeout_scope`（step / workflow）

编排返回后仍未退出的尝试由守护观察线程继续跟踪；线程真正退出后补记 `finished / termination_confirmed=true`，但不改写步骤终态。

### 3.2 超时与取消

- 每次尝试使用独立守护线程，不再让超时任务占用同一执行器的后续队列。
- 单步与整体截止时间统一使用 `time.monotonic()`，避免混用 wall clock 与 monotonic。
- 超时/取消后立即请求协作退出，给予短退出窗口；仍不退出就返回，不等待阻塞 IO。
- 协作退出成功与未退出分别记录；未退出时绝不声称“已彻底终止”。
- 取消后的成功返回值标记为迟到结果并丢弃。
- 无关工作流可立即继续执行。

### 3.3 延迟写入保护

- `config_collect.collect/collect_and_save` 支持 `check_cancelled/before_save`。
- `ConfigRepository.save` 支持 `before_write`，在写入前以及取得文件锁后各检查一次。
- 工作流配置采集将 `StepContext.ensure_active` 接入连接前、命令前后和落盘前。
- 超时任务即使在等待锁之后拿到锁，也会被阻止写入快照。

### 3.4 中止后的报告恢复

- 失败、取消、整体超时后，只有 `action=report` 且 `run_on_skipped=true` 的步骤可以收尾。
- 非 report 动作不能借 `run_on_skipped` 在中止后执行。
- 报告生成后，引擎用最终状态再覆盖一次草稿；收尾失败时保留草稿路径并写 `metadata.report_finalization_error`。
- 报告 Markdown 明确列出“已请求终止但线程仍在运行”的步骤。

### 3.5 异常恢复

- 风险裁决、审批校验或编排异常会落入当前步骤记录，不再让整个工作流无结果抛出。
- 报告步骤失败不会把已取消工作流改写成 failed；取消与报告失败分别保留。

## 4. 验证

- 新增 10 个回归用例，覆盖：超时后报告、协作/非协作超时、主动取消、整体截止时间、无关工作流、编排异常、非报告禁入、快照写入保护、采集前取消、最终 JSON 状态。
- 定向：90 tests，0 failures，0 errors，0 skipped。
- 全量：874 tests，0 failures，0 errors，1 skipped（基线 864，新增 10）。
- compileall：通过。
- git diff --check：通过。
- Secret 扫描：无命中。

## 5. 边界与遗留

1. Python 线程不能被安全强杀。本阶段实现的是协作取消、迟到结果丢弃和写入保护；不响应取消的第三方阻塞调用仍可能继续运行，报告会如实标记。
2. 未引入任意处理函数的独立进程隔离。后续若要承诺“真正终止”，需把不协作动作迁移到可序列化的独立进程执行器。
3. 配置采集的底层 socket/serial 已有超时；引擎截止时间更短时，协作检查点与写入门控保证状态一致，但不能即时打断尚未返回的系统调用。
4. 报告草稿与最终报告在跨秒时可能形成两份文件；报告保留策略仍留给后续阶段。
5. GUI 尚无工作流执行详情/取消入口，本阶段未越界修改。
