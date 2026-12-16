# 请求身份流转链路（Phase 0，基线 `a2c8708`）

> 只读审计产物。唯一职责：**身份（session_id / request_id / context_version / workspace_id）从入口到各个执行点如何流转，哪里还在全局推导**。
> 不列全局状态清单（见 `global_state_inventory.md`）、不列重复逻辑、不列规模统计。
> 取证：grep `current()` / `set_session(` / `RequestContext.create` / `request_id=` / `session_id=`，基线 `a2c8708`。

每条发现七要素：文件路径 / 符号 / 当前调用关系 / 问题证据 / 影响范围 / 修改建议 / 兼容性依赖。

## 1. 身份载体现状（已具备）

- `core/request_context.py:64-110`：`RequestContext` frozen dataclass，字段 workspace_id / session_id / request_id / context_version / device_id / route；`:86 create()` 生成，`context_version` 由 `_VERSION` 计数器给。
- `core/event_identity.py:84-183`：`EventScope`（frozen）携带 request_id / session_id / workspace_id，`GuiEvent` 以 scope 为身份载体；`:250-290 RequestRegistry` 按 request_id 登记/转移终态。
- 结论：身份的**数据结构已经齐备**，问题在传递完整性，不在缺字段。

## 2. 入口 → 执行链路（逐跳）

| 入口 | 身份创建 | 传给 Agent | 传给 LLM | 传给 MCP | 全局回退点 | 阶段 |
|---|---|---|---|---|---|---|
| GUI Worker | `gui/worker.py:511 RequestContext.create(...)` | ctx 传入 `ConversationService` / `Agent` | 由 ctx 派生 provider/route | 工具参数注入 session | `worker.py:526 run_log.set_session(sid)` | Phase 1 识别 / Phase 2 删 |
| CLI `main.py` | 无 RequestContext（旧 CLI 路径） | 函数参数 | 全局 provider 配置 | 工具缺省 session | `agent.py` 无 context 分支回落 `.current` | Phase 1 |
| Workflow | `workflow_engine.py:198` / `workflow_patrol.py:124 RequestContext.create(session,workspace,request_id)` | StepContext 带 ctx | 步骤内动作 | 动作内工具 | 无 | 已合规 |
| MCP 工具 | 工具签名接受 `session=`（多数） | 不经 Agent | 不直接调 LLM | — | 展示文案 `_manual_common.py:15 current()`；建档/列举 `session or current()` | Phase 1 |

## 3. 仍在全局推导身份的点（Phase 1 处理清单）

| 文件:行 | 调用 | 当前调用关系 | 问题证据 | 影响范围 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `core/rag.py:210` | `session_skills.current()` | `_run_log_digests()` 取当前 session 读历史日志 | 函数无 session 参数，A 请求可能读到 B 的历史摘要 | RAG 上下文串会话 | `_run_log_digests(session_id=...)` 必填；`:296` 调用点传入 | 无生产调用方受限 |
| `core/data_report.py:129,151` | `session_skills.current()` | 报告归属判定 + `is_current` 标记 | A/B 会话报告归属取全局指针 | 报告归属错标 | 显式传 sid；`is_current` 由 GUI 传 | UI 展示 |
| `core/device_manual.py:624,691` | `session or ss.current()` | 手册读写/历史路径缺省作用域 | 缺省回落全局；历史上切会话写错目录 | 手册串会话 | 显式 sid；`session=""` 仅 CLI 兼容入口 | CLI 兼容 |
| `core/agent.py:372` | `session_skills.current() != target` | `_session_drifted()` 无 context 分支 | 有 ctx 时不读全局（已修）；仅旧 CLI/测试回落 | 旧调用方身份漂移 | Phase 1 识别，保留兼容分支并标注 | 旧 CLI/测试 |
| `mcp_tools/tools/create_device_manual.py:77` | `session or session_skills.current()` | 建档路径 | 无 session 时回落全局 | 建档目录错 | 无 session 返回明确错误 | 展示层 |
| `mcp_tools/tools/list_device_manuals.py:58` | `session or current()` | 列举文案 | 同上（文案层） | 低 | 标注展示层 | 展示层 |
| `mcp_tools/tools/_manual_common.py:15` | `current()` | `where()` 空 session 文案 | 仅展示文案 | 低 | 标注展示层 | 展示层 |
| `mcp_tools/tools/discover_topology.py:108-118` | `current()` + `session_dir()` | 拓扑发现会话副本写入 | 无 session 时副本写到切换后的 sid | 高：切会话写错副本 | 显式 session（Phase 3 联动） | CLI 兼容 |

## 4. set_session() 调用链（Phase 1 只识别，Phase 2 才删）

| 调用点 | 作用 | 责任阶段 |
|---|---|---|
| `gui/worker.py:526` | Worker 每轮请求用 sid 切全局日志会话 | **Phase 2** 删除调用，改由 ctx 显式传 identity |
| `core/session_skills.py:156` | `session_skills.set_session()` 内同步调用 `run_log.set_session(sid)` | **Phase 2** 删除同步逻辑 |

Phase 1 对这两处**只登记调用链与迁移方案，不修改**（见执行方案 S5 阶段边界）。

## 5. 全链路身份一致性待测点（Phase 1 测试矩阵）

GUI Worker → `ConversationService` → `Agent` → LLM / MCP 每一跳，用 spy 断言四字段一致：
`session_id`、`request_id`、`context_version`、`workspace_id`。不强制 `is` 对象身份（S2）；仅审批签名等明确绑定引用的跳追加 `is` 断言。

当前缺口：`lane "GUI Worker → Agent"` 中 `agent.py` 的 `_session_drifted` 有 ctx 分支与无 ctx 分支两条路径，测试需覆盖"有 ctx 时不读全局"。
