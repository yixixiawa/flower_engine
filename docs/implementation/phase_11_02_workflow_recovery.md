# P11-02 实施说明：Workflow 超时与异常恢复

## 状态模型

```text
waiting -> running -> finished
              |
              +-> termination_requested -> finished
```

- `termination_requested` 不等于线程已退出。
- `termination_confirmed` 只在观察到线程退出后为 true。
- 步骤终态 `timeout/cancelled` 与执行线程状态分开保存。

## 关键调用链

1. `WorkflowEngine.run()` 为每一步预置 `StepResult`，按拓扑顺序调度。
2. `_run_step()` 完成风险/审批检查后，为每次尝试创建 `ExecutionHandle` 与守护线程。
3. 编排线程轮询退出事件、请求取消事件与单调时钟截止时间。
4. 动作通过 `StepContext.ensure_active()` 协作退出；配置采集把该检查点传到 `ConfigRepository.save()`。
5. 超时返回后，观察线程在动作真正退出时补记执行状态。
6. 中止后只放行 report 收尾步骤；最终状态确定后再次生成报告覆盖草稿。

## 配置落盘门控

```text
collect_and_save(before_save=ctx.ensure_active)
  -> collect(check_cancelled=before_save)
  -> before_save()
  -> repo.save(before_write=before_save)
       -> before_write()              # 写前
       -> 获取 .config.lock
       -> before_write()              # 锁内，防止等待期间超时
       -> 写 tmp + os.replace
```

## 兼容性

- 原有 `collect()`、`collect_and_save()`、`ConfigRepository.save()` 调用不传新参数时行为不变。
- 工作流步骤/结果新增字段均有默认值，旧报告读取不报错。
- `run_patrol_workflow` 的 MCP 工具签名未变。
- 打包 hiddenimports 增加 `core.workflow_execution`。

## 后续若引入进程隔离

需要满足：

- 处理函数可序列化或在子进程重新注册；
- RequestContext、审批与取消信号可跨进程传递；
- 子进程使用有界队列，避免大配置正文堵住 IPC；
- 强杀前先关闭设备连接，强杀后确认退出码；
- 保持当前“未确认退出不得声称终止”的报告语义。
