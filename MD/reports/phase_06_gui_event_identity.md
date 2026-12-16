# Phase 6 交付报告：GUI 事件身份与请求生命周期隔离

- 日期：2026-12-11
- 依据：`MD/shchedule/fixplan2.md` §Phase 6（P6-01 ～ P6-06）
- Commit：`3613cf5084647f7218b7af96a82667ec376d8532`
- 前置提交：`94b4983`（Phase 5 ModelRouter）
- 详细设计：`docs/implementation/phase_06_event_identity.md`（`docs/` 被 gitignore，仅本地）

## 1. 阶段目标

让 GUI 的每一个异步事件都携带 `request_id / session_id / workspace_id`，并让界面
**不再依赖全局当前会话指针**判断请求身份：A 请求运行中切到 B，A 的片段/错误/收口
都不得改写 B 的界面状态；A 完成后仍能正确写回 A。

## 2. 修改前审计

| 项 | 审计结果 | 影响 |
|---|---|---|
| 分支/HEAD | `main` 跟踪 `main/main`，工作区干净；HEAD=`94b4983`（Phase 5） | 前置提交存在，可开工 |
| 全量基线 | 593 passed, 1 skipped | 阶段末对比基准 |
| Worker 信号 | 20 个裸值信号（`sig_busy(bool)`、`sig_error(str)`、`sig_answer_done(answer, meta)`…） | 事件无身份，无法按请求过滤 |
| GUI 过滤 | `_on_think/_on_answer` 只比 `sid == current_session.sid` | 同一会话的两轮请求会互相覆盖；错误气泡不看会话 |
| busy | 单一全局 bool，任何 `busy(False)` 都复位 | A 收口清掉 B 的 busy |
| token 统计 | `worker._stats_total` 单一累计 + `stats_hook` 进程级 | 多请求数字串线 |
| 取消 | 仅 `worker.cancel_request(rid)` 存在，**GUI 无任何入口调用** | 用户无法停止生成 |
| 工具事件 | `on_step` 存在但 Worker 未用；无 `tool_started` | 界面看不到工具调用 |
| `services` 轮询 | `_service_timer` 每 10s submit `services`，`_handle` 无该分支 | 侧边栏服务状态长期不刷新（真实缺陷） |
| MCP 作用域 | `call_args.setdefault("session", session)` | 模型可自选 session（越权读取） |
| 命名混淆 | GUI `mode` 是会话模式（agent/plan/parallel） | 事件字段不得复用该名，本阶段用 `event_type` |

## 3. 修改文件清单

| 文件 | 改动 |
|---|---|
| `core/event_identity.py`（新增，约 400 行） | `EventScope` / `GuiEvent` / `RequestState` / `RequestRegistry`；纯标准库 |
| `gui/worker.py` | 20 信号 → `sig_event(GuiEvent)`；请求台账；busy 归属；per-request 统计；tool 事件；`services` 分支 |
| `gui/main_window.py` | `_on_worker_event` 统一分发；`_display_allowed`；持久化/展示分离；错误与巡检按作用域过滤；发送/停止双语义；删会话收缩台账 |
| `core/agent.py` | 新增 `on_tool_start` 回调 |
| `core/conversation_service.py` | 透传 `on_tool_start` / `on_step` |
| `mcp_tools/client.py` | 工具 `session` 强制覆盖（原 `setdefault`） |
| `NetworkClaw.spec` | `core.event_identity` hiddenimports |
| `tests/test_event_identity.py`（新增） | 21 例 |
| `tests/test_gui_event_routing.py`（新增） | 11 例 |
| `tests/test_worker_error_paths.py` | 改用事件流断言（3 → 5 例） |
| `tests/test_gui_session_views.py` | 2 处处理器调用改为事件信封 |

规模：11 个文件，+1538 / −207。

## 4. 设计决策

### 4.1 单一事件信封，不做「多信号 + 补字段」

若保留 20 个信号再各加一个 `request_id` 参数，会同时出现三种签名风格，且旧式调用点
（测试替身、第三方连接）无法静态发现遗漏。改为**一个 `sig_event(object)`**：
类型在 `EventType` 常量里，身份在 `GuiEvent.scope` 里，分发集中在 GUI 一处。
`sig_log` / `sig_state` 保留为纯文本通道（运行日志、状态栏，不承载请求身份）。

### 4.2 三种作用域，而非一个「当前会话」判断

| kind | 产生者 | GUI 规则 |
|---|---|---|
| `request` | 一次提问全生命周期 | 按 `request_id` + 当前会话过滤；`answer_done` 仍持久化 |
| `session` | 设备探测、拓扑、自动巡检 | 只作用于对应会话，切走后丢弃展示 |
| `app` | 就绪、服务、提供方、命令结果 | 直接处理 |

对应 P6-02 的三件事：**持久化**只要求会话存在；**展示**要求会话 + 最新一轮请求；
**统计**按 request 独立记账。

### 4.3 状态机放在数据层，不放在界面层

`RequestState.can_transition_to()` 对终态一律返回 `False`，`RequestRegistry.finish()`
重复收口不改写既有终态。界面层只读台账，不自己推断状态——「取消后又完成」在数据层
就无法表达。

### 4.4 身份在请求最早期创建

`RequestContext` 在 `_ask` 一进来就创建（`route=None`），路由决策完成后用
`dataclasses.replace(ctx, route=snapshot)` 补进去。这样 `get_provider` / 路由失败
产生的错误事件也带完整身份，而 `request_id` / `context_version` 全程不变。

### 4.5 取消：按钮双语义 + 幂等

忙时发送按钮变「停止」并保持可点；`_cancel_current_request()` 只对
`_busy_request_id` 生效，`_cancelled_requests` 去重。真正的 UI 复位由
`request_finished` 负责——即使 `busy_changed(False)` 丢失也不会卡死按钮。

## 5. 具体实现要点

- Worker `_emit()` 统一出口：请求已到终态时丢弃非终态事件（`allow_terminal` 例外），
  迟到的 token/stats 无法覆盖新请求。
- `_emit_stream()` 在作用域不匹配时改用**会话作用域**发出，绝不借用「当前请求」身份。
- `_on_stats` 读 `self._scope` 归档到 `self._stats_by_request[rid]`，删除 `_stats_total`。
- `_ask` 的 `finally`：先 `_stream.flush(sid)`（请求仍 RUNNING，片段不会被丢），
  再 `finish()` → 发 `error/cancelled` → `request_finished` → `busy_changed(False)` →
  `request_ctx.release()` → `purge_finished(keep=64)`。
- GUI `_on_answer_done`：会话不存在则丢弃并记日志（不新建会话）；非当前界面只落盘。
- `_on_devices/_on_topology_model/_on_compliance/_on_topology` 全部按 `session` 过滤。
- `_switch_session` / `_new_session` / `_show_welcome` 清空流式片段缓冲，避免旧文本
  被画进新会话的首个 token。

## 6. 新增测试

- `tests/test_event_identity.py`（21）：作用域映射、终态不可逆、幂等登记、
  `latest_for_session` 不受迟到收口影响、`purge_sessions/purge_finished`、payload 快照。
- `tests/test_gui_event_routing.py`（11）：fixplan §4.5 的 10 个场景 + 非信封事件忽略。
- `tests/test_worker_error_paths.py`（改 5）：busy 收口、终态、错误事件带身份、
  漂移记 `cancelled`、重复取消幂等。

## 7. 定向测试结果

```
tests/test_event_identity.py          21 passed
tests/test_gui_event_routing.py       11 passed
tests/test_worker_error_paths.py       5 passed
tests/test_gui_session_views.py       16 passed
```

## 8. 全量测试结果

```
pytest -q --junitxml=... --basetemp=<唯一路径>
627 passed, 1 skipped   (failures=0, errors=0)   EXIT=0
```

`compileall`（core/gui/mcp_tools/tests/main/launcher/spec）、`git diff --check`、
密钥扫描均通过。

## 9. 遗留问题

1. `llm_client._stats_hook`、`run_log._session` 仍是进程级单例：单 Worker 桌面应用下
   安全（统计已按请求归档、日志已按请求钉住 sid），多 Worker/多窗口需改实例注入。
2. 并行模式（parallel）只有请求级事件，内部多模型进度在 `core/parallel.py` 线程池内，
   无 per-model 回调。
3. `gui/store.py` 仍单文件 `sessions.json` 落盘，Phase 7 做工作区 GUI 时再评估并发写。
4. `session_skills.current()` / `session/.current` 保留（CLI 与 MCP 子进程依赖），
   Agent 路径已不读它。

## 10. 验收表

| 验收条件 | 结果 | 证据 |
|---|---|---|
| 所有异步事件身份完整 | 通过 | Worker 事件 100% 经 `GuiEvent`；`test_worker_events_all_carry_request_id` |
| GUI 不依赖全局 Session 判断身份 | 通过 | `_display_allowed` 用 `request_id` + 会话双校验 |
| 请求状态机终态不可逆 | 通过 | `test_terminal_state_is_irreversible` |
| 取消按 request_id 工作 | 通过 | `test_cancel_only_targets_busy_request`、`test_repeated_cancel_is_idempotent` |
| 旧事件不污染新请求 | 通过 | `test_old_request_of_same_session_does_not_overwrite_new` |
| 并发请求状态独立 | 通过 | busy 归属 + `test_finish_of_other_request_keeps_current_busy` |
| 原有 GUI 行为兼容 | 通过 | 全量 627 passed（含全部 GUI 用例） |
| 全量回归通过 | 通过 | EXIT=0 |

## 11. Git Commit Hash

```
3613cf5084647f7218b7af96a82667ec376d8532
feat(gui): add request-scoped event identity and lifecycle isolation
```

本地 `main` 领先远端 2 个提交（Phase 5 `94b4983` + Phase 6 `3613cf5`），
按规章 §2.5「用户未授权时不得自动推送」，**未推送**。

## 12. 下一阶段依赖

Phase 7（Workspace GUI 与生命周期管理）可直接基于：
- `RequestRegistry`（工作区切换时清理归属、`purge_sessions` 已就绪）；
- 事件作用域（工作区级事件可新增 `kind="workspace"`）；
- 现有 `WorkspaceStore`（Phase 1 的原子写 + 事务回滚）与 `_ws_io` 错误边界。
