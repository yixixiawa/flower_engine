# Phase 2 阶段报告：运行日志 Session 隔离（P0）

- 基线 SHA：`b8995f5`（Phase 1 完成点）
- 执行方案：`MD/shchedule/fixplan6_execution_plan.md` §Phase 2
- 阶段边界：Phase 1 只识别 `set_session()` 调用链，本阶段正式删除；不触碰拓扑/日志以外的职责。

## 1. 只读审计结论（先定后做）

| 审计项 | 证据 | 结论 |
|---|---|---|
| `seq` 是否有生产消费者 | 全库仅 `data_report.py:276` 把它列入**排除项**；唯一断言在 `test_run_log.py`。无生产代码读它做主键/单调判断 | **无真实消费者**，不启用持久序号文件锁回退方案 |
| `set_session()` 生产调用 | `session_skills.py:159`、`worker.py:526` 两处；其余为 CLI/测试 | 全部迁移，核心 `run_log` 不再有该接口 |
| `log_call` 身份来源 | 位于 `_stream_once` 内，需经 `stream_chat` 从 Agent 透传 | 给 `stream_chat` / `_stream_once` 增加 `session_id`/`request_id` 可选参数 |
| 历史实验工具 event 调用 | `tools/lab_run_agent.py` 7 处 | 显式传参迁移，不留双轨 |

## 2. 关键设计决策

### 决策 1 — 接口：显式身份入参
`log_step` / `log_call` / `event` 增加必填关键字 `session_id`、`request_id`，由调用方从冻结的 `RequestContext` 取字段传入；`run_log` 不接收 ctx 对象，保持低耦合。

### 决策 2 — 兼容边界（兼容旧接口 ≠ 保留旧全局状态）
- **核心 `run_log.py` 删除全部三个全局**：`_session` / `_dir` / `_seq`。
- 删除 `set_session()` / `session()` / 无参 `path()` / 无参 `events_path()`，改为 `session_path(session_id, day)` / `events_path(session_id, day)`。
- GUI Worker：移除 `run_log.set_session(sid)`，身份随冻结 ctx 传递。
- CLI：`main.py` 新增显式 session 参数并透传 `chat_sid`；`lab_run_agent` 用实验级 `uuid` 作 request_id 逐次传入。
- 辅助调用（device_manual 生成 wiki、rag.ask、vision）：`stream_chat` 缺省空身份，日志安全落到 `default`，核心模块零全局读取。

### 决策 3 — 序号：消除持久序号（UUID 唯一键）
- 每行写入时生成 `event_id = uuid4().hex` 作跨进程唯一键。
- `seq` 不在写入时分配，读取时按 JSONL 行序降级生成展示字段（不保证跨进程严格单调）。
- 不引入序号文件、不启用回退（无消费者）。

### 决策 3b — 写入完整性：选定口径 A（OS 文件锁硬保证）
按 fixplan6 §决策 3b「实施前必须二选一」，选定 **口径 A**，理由：项目把运行日志当作微调数据集原料与复盘证据，写入完整性是硬要求；fixplan6 S1/S6 明确「若要求硬保证，默认用所有写入者共同遵守的文件锁」。

落地规范：
1. **事件唯一性 vs 写入完整性分离测试**：`event_id` 唯一性与逐行 `json.loads` 完整性分别断言，不用前者冒充后者。
2. **单条 64 KiB 上限**：`MAX_LINE_BYTES = 64 * 1024`；超限截断长字段并标 `truncated=true`，极端情况只保留元数据并标 `payload_dropped`，`stderr` 告警。
3. **追加策略**：`open(path, "a", encoding="utf-8")`，整条 `json.dumps(ensure_ascii=False)` 成内存字符串、确认无裸换行后一次 `write()` + `flush()`；禁止 `"w"`、禁止分多次写。一次 write 只降低撕裂概率，不作跨平台原子性保证。
4. **所有写入者走同一把锁**：唯一落盘出口 `_append()` → `_os_lock()`。跨进程：
   - Linux：`fcntl.flock(fd, LOCK_EX|LOCK_NB)` 锁整个 fd；
   - Windows：`msvcrt.locking(fd, LK_NBLCK, 1)` 锁专用 `.lock` 文件固定 1 字节（不能越过文件尾，故先写占位字节；`a+b` 确保存在）。
   - 两平台统一「非阻塞 + 5s 超时 + 20ms 重试 + 超时降级告警」，统一锁文件绝对路径与取锁顺序；`try/finally` 保证解锁；进程内再叠加 `threading.Lock` 避免同进程 msvcrt 字节锁互扰。
   - **实测发现并修复**：Windows 并发首次创建 `.lock` 文件时 `open("a+b")` 抛 `PermissionError`（20 次压力测试 12 次丢 1 行）。修复为把 open 阶段也纳入重试循环；修复后 20/20 全量完整、零告警。
5. **双平台验证**：本机 Windows 实跑（含锁实现）；Linux 由 CI 运行平台覆盖同一套测试（测试代码平台无关，按 `fcntl`/`msvcrt` 分支自动选锁）。报告不宣称「已证明跨平台绝对原子」，只声明「已覆盖场景未观察到交错」。
6. **读取端完整性校验**：`read_session()` / `read_events()` 逐行 `json.loads`，解析失败或缺 `event_id` 判为损坏行，跳过并通过 `LogLines.corrupt_lines = [{lineno, raw_prefix, reason}]` 暴露诊断，不静默吞。
7. **可诊断不静默**：截断/损坏/写入异常均有 `stderr` 告警或返回结构诊断字段。

## 3. 改动文件

| 文件 | 变更 |
|---|---|
| `core/run_log.py` | 重写：删除全局状态；显式身份入参；UUID event_id；seq 读取降级；口径 A 文件锁；64KiB 上限；corrupt_lines 诊断；新增 `read_events` |
| `core/agent.py` | `req_id` 从冻结 ctx 取；`log_step` 与两处 `stream_chat` 透传身份 |
| `core/llm_client.py` | `stream_chat` / `_stream_once` 增加身份参数；`log_call` 显式传身份 |
| `core/session_skills.py` | `use_session` 删除 `run_log.set_session` 同步 |
| `gui/worker.py` | 删除 `run_log.set_session` 调用 |
| `core/data_report.py` | `read_session(session_id, day)` / `read_events` 新签名；导出排除项补 `event_id`/`request_id`/`session_id`/`truncated` |
| `core/rag.py` | `read_session` 调用顺序适配 |
| `main.py` / `tools/lab_run_agent.py` | CLI / 实验工具显式身份透传 |
| `tests/test_run_log.py` | 按新接口重写；覆盖 event_id 唯一、隔离、损坏行诊断、超长截断 |
| **`tests/test_run_log_isolation.py`（新增）** | 7 项强制矩阵 + 双进程真实接口 + 逐行 JSON 完整性 + 变长/并发启动/异常退出/末尾残缺/超长截断 |
| 其余 6 个测试文件 | fake 签名 `**kwargs` 适配、显式身份参数 |

## 4. 验证结果

| 项 | 结果 |
|---|---|
| 定向测试（Phase 2 相关 7 文件） | 137 passed |
| 全量回归 | 929 passed / 1 skipped，EXIT=0 |
| 非集成回归（CI 口径） | 830 tests / 0 failures / 0 errors / 1 skipped（修复双进程偶发丢行后两次运行之一；另一次出现的 2 个 `workspace_store` SystemExit 为既有偶发失败，单独跑全过，本次未碰该文件） |
| 双进程压力测试（20 次，各 500+500 行） | 修复前 12/20 丢 1 行 → 修复后 20/20 完整、零告警 |
| `grep -rn "run_log.set_session" core/ gui/` | 零命中（仅 docstring 历史说明） |
| 核心 run_log 全局 `_session/_dir/_seq` | 零命中 |
| compileall / diff --check / 敏感扫描 | 全部 0 问题 |

### 证据边界
双进程测试通过只证明「已覆盖场景下未观察到交错/撕裂」，不表述为「跨平台绝对原子」。口径 A 的文件锁在 Windows 本机实测；Linux 由 CI 运行平台覆盖同一套平台无关测试代码。

## 5. 遗留 / 备注

- `workspace_store` 的 2 个偶发 `SystemExit` 失败属既有问题，与 Phase 2 无关（文件未改动、单独跑通过），按红线不在本阶段处理。
- 基线 `b8995f5` 之前有一次 message 为「1」的历史报告入库提交（`efac36a`），Phase 1 报告已如实登记；本阶段同样只登记、不改写历史。
- 下一阶段按执行方案为 **Phase 3（拓扑架构入口统一）**，需单独授权。
