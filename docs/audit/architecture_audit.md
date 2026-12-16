# Phase 0 — 架构现状审计（只读，2026-12-09）

> 分支 `main`，基线提交 `d1907a3`（2026-12-09 会话修改）。审计方式：逐文件阅读源码 +
> `git status` + 全量测试基线。**本阶段未修改任何业务代码**。
> 依据：`MD/shchedule/fixplan1.md` Phase 0 任务清单。

## 1. 核心模块实际职责（经源码核对）

| 模块 | 实际职责 | 关键入口（文件:行） | 现状要点 |
|---|---|---|---|
| `core/workspace_store.py` | 工作区 → sid 列表的**逻辑分组**；不碰物理目录 | `STORE_FILE` :25；`WorkspaceStore.load` :70、`save` :103、`create` :134、`delete` :157、`move_session` :171、`adopt` :188、`prune` :204 | 版本固定 `"version": 1`（:113），无 `active_workspace_id`；无 ID/SID 格式校验、无重复检测；`save()` 的 `except OSError: pass` 静默吞失败（:113-115）；**无文件锁/并发保护**；坏文件 `.bad-*` 留档（:86） |
| `gui/store.py` | 会话本体（title/records/pinned）持久化到 `data/sessions.json` | `Session` :34、`SessionStore` :91、`create` :130、`delete` :140 | `Session` **没有 workspace 字段**；归属完全依赖 WorkspaceStore 的 sid 列表；`save()` 也静默吞 OSError |
| `core/session_skills.py` | 会话指针、技能/手册目录解析 | `SESSIONS_DIR` :41、`_pinned` :53、`_cache` :54、`current()` :162、`use_session()` :146、`safe_name()` :75 | 全局可变 `_pinned`/`_cache`；`current()` 按 `_pinned` > `.current` > env > default 解析；**运行中 Agent 用它做漂移检查**（`agent.py:351`） |
| `core/device_registry.py` | 设备身份解析、访问登记、清单 | `INVENTORY_PATH` :34、`ACCESS_PATH` :35、`_device_key` :100、`record_access` :107、`identities` :275、`session_devices` :331、`resolve_device` :367 | 唯一键是 `host:port` / `serial:<口>`（:100-105），**没有 workspace_id 维度**；`data/device_access.json` 是全局单份，跨工作区同名/IP 设备无法区分 |
| `core/topology_model.py` | 合成 GUI 拓扑视图，按会话过滤节点/边 | `SNAPSHOT_PATH` :18、`session_snapshot_path` :21、`load_topology_model` :141 | 会话副本优先（:162-166），回退全局快照（:166）；节点按本会话设备过滤（:33-66）——目前是**会话**隔离而非**工作区**隔离 |
| `core/topology_flood.py` | 只读泛洪发现 + 快照落盘 | `SNAPSHOT_PATH` :59、`flood_device` :481、`flood_all` :537、`save_snapshot` | 全局快照 `data/topology_discovered.json`；会话副本由工具层写入，Flood 本体不知 session |
| `core/auto_topology.py` | 截图识图的全局快照 + prompt 注入 | `SNAPSHOT_JSON` :28、`load_snapshot` :57、`context_for_model` :102 | **全局单份**，无 session/workspace 维度；`context_for_model()` 被 `agent.py` 无条件拼进系统提示词 → 跨会话拓扑结论可能串味 |
| `mcp_tools/tools/discover_topology.py` | 拓扑发现 MCP 工具 | `discover_topology` :39、会话副本 :95-104 | 签名**没有 session 参数**，设备来源是 `list_devices()` 全局清单（:20-23）；会话副本靠 `session_skills.current()` 取 sid（:99-103）——请求身份来自全局指针，违反 Phase 3 规则 |
| `mcp_tools/tools/get_topology_snapshot.py` | 读取识图快照 | `get_topology_snapshot` :10 | 直接读全局 `auto_topology.load_snapshot()`，无作用域参数 |
| `core/agent.py` | Agent 主循环、工具路由、提示词组装 | `run_agent` :371、`_session_drifted` :350、`_call_tool` :425、主循环 :462、收口检查 :512 | `session` 与 `mode` 是参数（好），但漂移检查仍读全局 `session_skills.current()`；系统提示词合并 `auto_topology.context_for_model()`（全局快照）；`session_mode` 客户端注入 :429-434 |
| `core/conversation_service.py` | 模式归一化、history 还原、调 run_agent | `run` :61、mode 归一 :82-85、`run_agent` 调用 :128-136 | 把 `session`、`mode` 传给 `run_agent`；parallel 分支不挂 MCP；无 request_id |
| `mcp_tools/client.py` | MCP 子进程池、工具清单、`call_tool` | `call_tool` :272、session 注入 :284-289 | 会话通过**工具参数**透传（可信），没有 workspace 维度；子进程各自读 `.current` |
| `core/providers.py` / `core/llm_client.py` | Provider 注册、主备 Key、fallback 链、HTTP | `Provider` :169、`fallback_chain` :469、`load_providers` :541；`stream_chat` :511、`_attempt_plan` :328 | **没有 LOCAL/API/AUTO 运行模式概念**；fallback 默认开启（`allow_fallback=True` :517），Provider 的 `fallback` 链可指向云端（如 `ollama` :327 → `deepseek-flash`）；不存在「LOCAL 禁止云端」的强制闸 |
| `gui/worker.py` | QThread 任务队列、Agent 调用、信号发射 | 信号定义 :98-115、`_ask` :154、`ctx` 快照 :166、`_emit_stream` :142 | `_ask` 已冻结 sid/mode/provider（:166-175）但**无 request_id/context_version**；`sig_error`(:106)、`sig_busy`(:108)、`sig_stats`(:105)、`sig_topology`(:112) 均不带 sid |
| `gui/main_window.py` | 会话/工作区 UI、信号槽 | `_refresh_session_list` :1394、`_on_answer` :1258、`_on_error` :1312、`_on_stats` :1304 | 流式片段按 sid 过滤（:1247-1263）；`_on_answer_done` 非当前会话仍写会话记录（:1280-1284，合理）；但错误/统计/设备/拓扑事件无请求归属，可能污染当前界面 |

## 2. 与 fixplan1 目标的差距（逐阶段）

| 阶段 | 目标 | 现状差距 | 受影响文件 |
|---|---|---|---|
| Phase 1 | Workspace 元数据可靠性 | 无版本迁移、无 ID/SID 校验、无重复检测、无并发保护、保存失败静默；`version` 固定 1 | `core/workspace_store.py` |
| Phase 2 | Workspace 设备隔离 | 设备身份键无 workspace；`identities()` 从全局清单 + 会话技能目录合成；跨工作区同名/IP 不可区分 | `core/device_registry.py`、`core/workspace_store.py` |
| Phase 3 | RequestContext 请求级隔离 | Agent 有 `session` 参数但漂移检查读 `_pinned`；MCP 工具 `session=""` 时回落 `current()`；无 request_id / 取消机制 | `core/agent.py`、`core/session_skills.py`、`mcp_tools/*` |
| Phase 4 | TopologyRepository 统一 | 三个入口（flood 全局快照、auto 识图快照、GUI 会话副本）互不统一；`discover_topology` 无 session 参数；`get_topology_snapshot` 读全局 | `core/topology_*.py`、`core/auto_topology.py`、`mcp_tools/tools/*topology*` |
| Phase 5 | LOCAL/API/AUTO 路由 | 运行模式不存在；fallback 默认开且可隐式跨本地/云端 | `core/providers.py`、`core/llm_client.py`、`gui/main_window.py` |
| Phase 6 | GUI 事件身份绑定 | 18 个信号中仅 4 个带 sid；无 request_id/context_version；错误、busy、stats、拓扑事件无归属 | `gui/worker.py`、`gui/main_window.py` |
| Phase 7 | Workspace GUI 体验 | 已有分组头/数量/右键增删改，但无折叠、设备数量、在线状态、拖拽、搜索、环境概览 | `gui/widgets.py`、`gui/main_window.py` |

## 3. 数据存储位置（实际）

| 数据 | 路径 | 作用域 | 备注 |
|---|---|---|---|
| 会话本体 | `data/sessions.json` | 全局文件，按 sid 区分 | 无 workspace 字段 |
| 工作区分组 | `data/workspaces.json` | 全局文件，sid 列表 | 原子写 + 坏文件留档，无锁 |
| 设备技能 | `session/<sid>/skill/<设备>/{SKILL.md,history.jsonl}` | **会话** | 物理隔离已实现 |
| 会话拓扑副本 | `session/<sid>/topology_discovered.json` | **会话** | GUI 优先读 |
| 泛洪拓扑快照 | `data/topology_discovered.json` | **全局** | 跨会话共享 |
| 识图拓扑快照 | `data/topology_snapshot.json(.md)` | **全局** | 注入系统提示词，跨会话共享 |
| 设备访问登记 | `data/device_access.json` | **全局** | 键 `host:port`，无 workspace |
| 设备种子清单 | `data/device_inventory.json` | **全局** | 无 workspace |

## 4. 审计结论

- Phase 0 六项验收条件均已核实：核心模块职责、会话/设备数据位置、全局拓扑入口、Provider 调用链、待改文件与依赖关系都已明确（详见另外三份文档）。
- 当前最大风险不是「缺功能」，而是**运行中的请求身份依赖全局会话指针**（`agent.py:351`、`mcp_tools/tools/discover_topology.py:99`），以及**拓扑/设备数据存在全局入口**（`auto_topology.py:28`、`device_registry.py:34-35`）。
- 按 fixplan1 规则，Phase 0 完成后**不得直接进入 Phase 1**，须等待授权。
