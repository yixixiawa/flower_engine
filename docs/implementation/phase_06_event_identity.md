# Phase 6 阶段报告：GUI 事件身份与请求生命周期隔离

- 日期：2026-12-11
- 依据：`MD/shchedule/fixplan2.md` §Phase 6（P6-01 ～ P6-06）
- 前置提交：`94b4983`（Phase 5 ModelRouter）

## 1. 目标与验收条件

让 GUI 的每一个异步事件都携带 `request_id / session_id / workspace_id`，并让界面
**不依赖全局当前会话指针**判断请求身份。验收条件：

- 所有异步事件身份完整；
- 请求状态机终态不可逆；
- 取消按 `request_id` 工作；
- 旧事件不污染新请求；并发请求状态相互独立；
- 原有 GUI 行为保持兼容；全量回归通过。

## 2. 改动清单

| 文件 | 改动 |
|---|---|
| `core/event_identity.py`（新增，约 400 行） | `EventScope`（事件身份）、`GuiEvent`（事件信封）、`RequestState`（状态机）、`RequestRegistry`（请求台账）；纯标准库，无 Qt 依赖 |
| `gui/worker.py` | 20 个裸信号 → 单一 `sig_event(GuiEvent)`；请求台账登记/收口；busy 归属；token 统计按 request 归档；tool_started/finished 事件；`services` 轮询分支补齐 |
| `gui/main_window.py` | `_on_worker_event` 统一分发；`_display_allowed` 展示过滤；`_on_answer_done` 持久化/展示分离；错误与巡检按作用域过滤；发送按钮「发送/停止」双语义；删除会话时收缩台账 |
| `core/agent.py` | 新增 `on_tool_start` 回调（工具开始前触发），供 GUI 发 `tool_started` |
| `core/conversation_service.py` | 透传 `on_tool_start` / `on_step` |
| `mcp_tools/client.py` | 带 `session` 参数的工具一律**强制覆盖**（原 `setdefault` 允许模型自选作用域） |
| `NetworkClaw.spec` | 新增 `core.event_identity` hiddenimports |
| `tests/test_event_identity.py`（新增，21 例） | 作用域/状态机/台账/purge 单元测试 |
| `tests/test_gui_event_routing.py`（新增，11 例） | 覆盖 fixplan §4.5 的 10 个场景 |
| `tests/test_worker_error_paths.py` | 改从事件流断言（busy 收口 + 终态 + 身份） |
| `tests/test_gui_session_views.py` | 两处处理器调用改为事件信封 |

## 3. 核心设计

### 3.1 事件信封

```python
@dataclass(frozen=True)
class GuiEvent:
    scope: EventScope        # request_id / session_id / workspace_id / kind
    event_type: str          # request_started / token_update / answer_done / ...
    payload: Mapping[str, Any]
    timestamp: float
```

`EventScope` 有三种 `kind`，直接对应 P6-02 要求的三个作用域：

| kind | 谁产生 | GUI 处理方式 |
|---|---|---|
| `request` | 一次提问的全生命周期 | 按 `request_id` + 当前会话过滤；`answer_done` 仍持久化 |
| `session` | 设备探测、拓扑、自动巡检 | 只作用于对应会话；切走后丢弃展示 |
| `app` | 启动就绪、服务状态、提供方、命令结果 | 直接处理 |

`GuiEvent.make()` 会复制 payload，入队后调用方再改自己的 dict 不会影响已发事件。

### 3.2 状态机（终态不可逆）

```
CREATED ──► RUNNING ──┬──► COMPLETED
                      ├──► FAILED
                      └──► CANCELLED
```

`RequestState.can_transition_to()` 对终态一律返回 `False`；`RequestRegistry.finish()`
重复收口不会改写已有终态——「取消后又完成」在数据层就不可能发生。

### 3.3 三个作用域分离（P6-02）

- **持久化**：`answer_done` 只要求会话仍存在，与当前界面无关 → A 在后台跑完照样写回 A。
- **展示**：必须 `当前会话 == scope.session_id` 且 `_view_request[sid] == request_id`，
  旧请求的迟到片段/错误无法覆盖新请求已画出的内容。
- **统计**：`_request_stats[request_id]` 独立记账，界面只显示当前请求的数字。

### 3.4 取消（P6-04）

发送按钮在忙时变「停止」并保持可点：

```python
def _on_send_clicked(self):
    if self._busy:
        self._cancel_current_request()
    else:
        self._send()
```

`_cancel_current_request()` 只对 `_busy_request_id` 生效，重复点击由
`_cancelled_requests` 集合去重（幂等）；真正的 UI 复位由 `request_finished` 事件完成，
即使 `busy_changed(False)` 丢失也不会卡住按钮。

### 3.5 busy 归属（P6-03）

`busy_changed` 的 payload 带 `request_id`：

- `busy=True` → 记录 `_busy_request_id`；
- `busy=False` → 只有 `request_id == _busy_request_id` 才复位。

因此 A 的收口不会清掉 B 的 busy。

### 3.6 兼容入口收敛（P6-06）

| 入口 | 处理 |
|---|---|
| `run_log._session`（进程级指针） | 每次请求开始时 `run_log.set_session(sid)` 钉住（Worker 串行，不互踩）；日志系统架构重构**不在本阶段**，已登记 |
| `llm_client._stats_hook`（进程级） | 一个进程只有一个 Worker，视为应用级钩子；回调内按当前请求 `scope` 归档，不再写单一全局累计 |
| `session_skills.current()` / `session/.current` | 保留给 CLI 与 MCP 子进程；Agent 请求路径已显式传 `RequestContext`，不读该指针 |
| MCP 工具 `session` 参数 | 由 `setdefault` 改为强制覆盖：作用域只能由可信方指定，模型伪造无效 |
| 设备手册默认会话 | 仍走 `session_skills` 解析，但 Agent/工具链路都显式传 session |

## 4. 测试结果

```
tests/test_event_identity.py          21 passed
tests/test_gui_event_routing.py       11 passed
tests/test_worker_error_paths.py       5 passed
全量：627 passed, 1 skipped（退出码 0）
```

`compileall`、`git diff --check`、密钥扫描均通过。

## 5. 遗留与边界

- `llm_client._stats_hook`、`run_log` 仍是进程级单例：单 Worker 桌面应用下安全，
  多 Worker / 多窗口需要改为实例注入（已登记，不在 Phase 6 展开）。
- `gui/store.py` 的 `sessions.json` 仍是单文件落盘：并发写由 Worker 串行保证，
  Phase 7 引入工作区 GUI 时再评估。
- 并行模式（parallel）只发 `request_started/answer_done` 级别事件，内部多模型
  进度未细分（其执行在 `core/parallel.py` 线程池内，无 per-model 回调）。
