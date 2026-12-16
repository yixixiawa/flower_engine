# Phase 0 — 依赖与调用图（2026-12-09）

> 只读审计产物。图中节点为真实模块/文件，边为实际调用方向（非目标架构）。

## 1. 主链路：一次提问

```mermaid
flowchart TD
    UI[InputEdit.submitted] --> MW[MainWindow._send\n gui/main_window.py]
    MW --> ENS[MainWindow._ensure_session\n 懒建会话 + 工作区归属]
    MW --> WQ[AgentWorker.submit\n job=ask]
    WQ --> WK[AgentWorker._ask\n ctx 冻结 sid/mode/provider]
    WK --> CS[ConversationService.run\n mode 归一/history 还原]
    CS --> AG[core.agent.run_agent\n session/mode 参数]
    AG --> LC[llm_client.stream_chat\n provider + fallback]
    AG --> HUB[McpHub.call_tool\n session 注入工具参数]
    HUB --> SRV[MCP 子进程 7 服务端]
    SRV --> GUARD[command_guard.check]
    GUARD --> DEV[device_conn → eNSP/真实设备]
    AG --> SKILL[device_manual\n 全文直注 + 工具读]
    AG --> TOPO[auto_topology.context_for_model\n 全局快照]
    WK --> SIG[18 个 pyqtSignal]
    SIG --> SLOT[MainWindow 槽函数\n 部分按 sid 过滤]
```

关键调用点：

- `gui/main_window.py` `_send` → `_ensure_session` → `worker.submit("ask", …)`
- `gui/worker.py:154` `_ask` → `ctx` 冻结（:166）→ `_run_single`（:479）
- `core/conversation_service.py:61` `run` → `agent.run_agent`（:128）
- `core/agent.py:371` `run_agent` → `stream_chat` / `_call_tool`（:425）
- `mcp_tools/client.py:272` `call_tool` → `session` 注入 args（:284-289）

## 2. 工作区 / 会话 / 设备 / 拓扑的数据流

```mermaid
flowchart LR
    WS[core/workspace_store.py\ndata/workspaces.json] -->|sid 列表| MW[MainWindow._refresh_session_list]
    SS[gui/store.py\ndata/sessions.json] -->|Session records| MW
    SK[core/session_skills.py\nsession/&lt;sid&gt;/skill] -->|manual/history| DM[device_manual]
    DR[core/device_registry.py\ndevice_access.json 全局] -->|identities| DM
    DR -->|list_devices| FLOOD[mcp_tools/tools/discover_topology.py]
    FLOOD -->|全局快照| TF[data/topology_discovered.json]
    FLOOD -->|会话副本| SSNAP[session/&lt;sid&gt;/topology_discovered.json]
    AT[core/auto_topology\n全局快照] -->|prompt 注入| AG[agent]
    SSNAP --> TM[core/topology_model.load_topology_model]
    TF --> TM
    TM --> GUI[gui/topology_view]
```

**注意**：`WS → MW` 只决定侧边栏分组；设备、拓扑、技能三条链路都没有 workspace 维度。
`discover_topology` 的会话副本通过 `session_skills.current()`（:99-103）取 sid，
即请求身份来自全局指针，而非调用方显式参数。

## 3. 模块依赖矩阵（谁依赖谁）

| 调用方 | 直接下游 | 耦合性质 |
|---|---|---|
| `gui/main_window.py` | `gui/store`、`core/workspace_store`、`gui/worker`、`gui/widgets`、`gui/dialogs` | 工作区与会话两条持久化并行，无统一服务层 |
| `gui/worker.py` | `conversation_service`、`providers`、`user_config`、`session_skills`、`auto_topology`、`topology_model`、`compliance` | 一个 Worker 承担全部 job 类型（13 种） |
| `core/conversation_service.py` | `agent`、`parallel`、`providers` | 模式归一在此 |
| `core/agent.py` | `llm_client`、`providers`、`rag`、`device_manual`、`auto_topology`、`topology_flood`、`run_log`、`McpHub` | 系统提示词合并多处上下文，其中拓扑是全局的 |
| `mcp_tools/client.py` | MCP 子进程（7 服务端） | stdio；session 通过工具参数透传 |
| `mcp_tools/tools/*.py` | `core/*`（`_bootstrap` 修 sys.path） | 工具函数可直接测试，不依赖 FastMCP 运行时 |
| `core/device_manual.py` | `session_skills`、`device_conn`、`device_registry`、`llm_client` | 手册路径全局由 `current()` 解析 |
| `core/topology_model.py` | `topology_flood` 快照、`session_skills`、`device_registry` | 会话过滤是 GUI 侧补救，仓库层仍全局 |
| `core/providers.py` | `llm_start`、`user_config`、`.env`/`config/llm.json` | 全局 `_providers`/`_active` 缓存 |
| `core/llm_client.py` | `providers`，唯一 HTTP 出口 | fallback 链由 Provider 声明驱动 |

## 4. 隐式调用与共享状态（Phase 3/4 重点）

1. `core/agent.py:351` `_session_drifted()` 调 `session_skills.current()`：
   运行中 Agent 的身份**会被 GUI 切会话改变** → 触发中止。设计上应改成不可变 RequestContext。
2. `mcp_tools/tools/discover_topology.py:99` 调 `current()` 写会话副本：
   工具执行时若会话已切换，拓扑会落到**新会话**目录。
3. `core/rag.py:210`、`core/data_report.py:129,151` 直接读 `current()`：
   日志入库与报告归属依赖全局指针。
4. `mcp_tools/tools/_manual_common.py:15` `where()` 只生成说明文字，但默认参数空串会走 `current()`。
5. `core/auto_topology.py:28` 快照全局单份，`core/agent.py` 无条件注入提示词：
   A 会话触发识图后，B 会话也会看到该拓扑描述。
6. `core/device_registry.py:34-35` 两个全局 JSON，键为 `host:port`：
   两个工作区配置同地址设备会互相覆盖/误解析。

## 5. 请求身份传递链（现状 vs 目标）

```text
现状：
  GUI current_session（可变）
      → worker ctx（冻结 sid，但无 request_id）
      → agent session 参数
      → mcp_tool session 参数（缺省时回落 session_skills.current() 全局）
      → 手册/历史路径（current()）

目标（fixplan1 Phase 3）：
  RequestContext（不可变：workspace/session/request_id/version）
      → 所有工具显式携带
      → 所有 Skill / Memory 操作显式传作用域
      → GUI 只展示，不改变运行中请求身份
```

两者差异即 Phase 3/6 的具体工作量。
