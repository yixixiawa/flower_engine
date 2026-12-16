# 阶段 1 实施说明：Workflow 终态与取消恢复残留

## 变更文件

- `core/workflow_types.py`：`StepResult.snapshot()`（深拷贝可变字段）
- `core/workflow_engine.py`：结果快照隔离、参数深拷贝 + note、报告 output 状态同步、
  终止标记成对记录
- `core/device_registry.py`：`probe_all`/`_probe_one` 的 `check_cancelled` 回调
- `core/workflow_actions.py`：`action_connectivity` 取消检查与回调传递
- `tests/test_workflow_recovery.py`：8 项 W1～W5 专项测试
- `tests/test_workflow_patrol.py`：`fake_probe` 兼容新签名

## 契约变化

- `StepResult` 新增公开方法 `snapshot()`；不改变现有状态机与 `finish()` 语义。
- `StepContext` 新增 `param_copy_note` 字段；`params`/`prior()` 现在返回深拷贝
  （此前是浅拷贝）。依赖「改 ctx.params 会影响 step.params」的隐式行为将不再成立，
  这是本阶段刻意收紧的安全边界（审批绑定参数必须与执行参数一致）。
- `probe_all()` 新增可选参数 `check_cancelled`，旧调用（GUI、工具）签名不变，行为不变。

## 验证

详见 `MD/reports/phase_1_workflow_residue.md`。定向 53、全量 893（1 skipped）、
离线三组测试与编译、格式检查均通过。

## 未覆盖

CI Linux 实跑、既有 CI 失败根因（日志 403 受限）。
