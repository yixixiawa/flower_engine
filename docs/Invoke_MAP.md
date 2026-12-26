# Invoke_MAP：flower_engine 调用映射表

> 用途：改代码前查「这个功能从哪进、经过谁、依赖谁」。
> 覆盖范围：对话主链路、模式切换、设备/拓扑/等保、设备手册（Wiki）、双轨知识库、
> 配置与密钥持久化、MCP 工具层。所有函数名与文件路径以当前仓库为准（2026-11-13）。

## 1. 入口清单

| # | 入口 | 位置 | 触发方式 | 去向 |
|---|---|---|---|---|
| E1 | 桌面端 | `gui/app.py:run()` → `MainWindow` | 双击 exe / `python -m gui.app` | `AgentWorker`（QThread + job 队列） |
| E2 | CLI 对话 | `main.py:main()` → `chat_loop()` | `python main.py` / `launcher.py --cli` | `ConversationService.run` |
| E3 | 批量实验 | `tools/lab_run_agent.py` → `run_agent` | `tools/lab_batch` 调度 | 直连 `core.agent`（自定义 system_prompt） |
| E4 | MCP 服务端 | `mcp_tools/*_server.py` → `FastMCP.run(stdio)` | 由 `McpHub` 以子进程拉起 | 各 `mcp_tools/tools/<工具>.py` |
| E5 | 模块 CLI | `python -m core.rag` / `-m core.device_manual` / `-m core.user_config` / `-m core.providers` | 手工执行 | 自检、迁移、配置查看 |

## 2. 模式切换（本次改动的起点）

### 2.1 GUI 侧调用链

```
MainWindow._build_top_bar()               gui/main_window.py
  └─ mode_box(QComboBox, itemData=agent|plan|parallel)
       ├─ currentIndexChanged → MainWindow._on_mode_changed()   ← 仅写 settings + 日志
       └─ _send() 读取 mode_box.currentData()
            └─ AgentWorker.submit("ask", mode=mode, parallel=(mode=="parallel"), …)
                 └─ AgentWorker._ask(job)                       gui/worker.py
                      ├─ parallel → AgentWorker._run_parallel → ConversationService.run(parallel=True)
                      └─ 其它     → AgentWorker._run_single   → ConversationService.run(mode=…)
                           └─ core/conversation_service.py:run()
                                ├─ plan     → run_agent(system_prompt=PLAN_SYSTEM_PROMPT)
                                ├─ agent    → run_agent()（默认入口，内置 search_knowledge）
                                └─ parallel → core.parallel.run_multimodal_parallel
```

旁路入口：`/agent`、`/plan`、`/对话` 斜杠命令（`MainWindow._handle_command`）只切换
`mode_box` 选中项，不直接提问；`rag` 作为旧名被归一到 `agent`。

### 2.2 CLI 侧调用链

```
main.py:chat_loop(mode=args.mode, parallel=…)
  ├─ 命令 /agent | /rag | /plan → 改局部变量 mode（/rag 归一为 agent）
  ├─ 命令 /parallel [on|off|a,b] → parallel 开关 + parallel_providers
  └─ 提问 → ConversationService.run(mode=…, parallel=…, on_confirmation=…)
```

### 2.3 模式语义（改动后）

| 模式 | 走哪条路 | 系统提示词 | 能力边界 |
|---|---|---|---|
| `agent`（对话，默认） | `run_agent` | `SYSTEM_PROMPT` | 自主调 MCP 工具；**内置 search_knowledge 恒挂载**；配置前必查 SKILL.md/知识库 |
| `plan` | `run_agent` | `PLAN_SYSTEM_PROMPT` | 只读探测（discover_topology / display current-configuration）+ 写入设备手册「拓扑关系」 |
| `parallel` | `run_multimodal_parallel` | 各提供方自带 | 多模型并发 + 融合，不挂 MCP |
| `rag`（已并入） | 同 `agent` | — | 不再是独立入口；检索由工具承接 |

## 2.4 工作区分组（会话的组织层，不改物理目录）

```
侧边栏「＋新建工作区」→ MainWindow._new_workspace → WorkspaceStore.create
                                                      │
会话右键「移动到工作区」→ _move_session_to_workspace ──┤→ data/workspaces.json（sid 列表）
                                                      │
工作区右键「删除/重命名」→ _delete_workspace/_rename_workspace
                                                      ↓
                        _refresh_session_list → 分组头 + 该组会话项（UserRole 区分）
```

- **纯逻辑分组**：只存 `工作区 id → [sid]`，`session/<sid>/skill/` 与设备手册/历史
  完全不感知工作区；切换工作区无需重连 MCP，也不迁移任何文件。
- 旧数据零迁移：`WorkspaceStore.adopt()` 把未归属 sid 自动认领进 `default`；
  `prune()` 清理会话删除后的悬空引用。
- 新会话归入当前查看的工作区（`_active_workspace`）；删除工作区时会话回到默认组，
  **不连带删除会话本体**。
- 隔离：`data/workspaces.json` 已 gitignore；测试 conftest 把 STORE_FILE 指向临时目录。

## 3. 一次「提问」的完整时序（agent 模式）

1. `InputEdit.submitted` → `MainWindow._send()`
   - 草稿态：`_ensure_session()` 建会话（失败回滚输入），并归入 `_active_workspace`
   - 组装 `images`（粘贴/拖入/按钮）、`mode`、`provider`
2. `AgentWorker.submit("ask", …)` → `_ask()`
   - `providers.get_provider(name)` 取模型能力画像
   - 不看图且有图 → `_ensure_vision()` + `vision.describe_images()` 桥接成文字
   - `ConversationService.run()` → `agent.run_agent()`
3. `run_agent` 内部
   - 工具集 = `hub.openai_tools()` + （缺则补）`BUILTIN_SEARCH_KNOWLEDGE`
   - 系统提示词 = `SYSTEM_PROMPT` + `auto_topology.context_for_model()`
     + `_flooded_topology_context()` + `device_manual.context_for_model()`
     + `device_manual.full_manual_context(query)`（双轨知识库 · Wiki 轨：
       用户本轮提到的设备的 SKILL.md **全文直注**，不经向量检索；
       名字识别走 `device_manual.mentioned_devices`，整词命中防 SW1/SW10 误配）
   - 循环：`llm_client.stream_chat` → `tool_calls` → `_call_tool()`
     （hub 有则 `McpHub.call_tool`，否则内置 `_builtin_search_knowledge`）
     → `command_guard` 裁决（在 MCP 工具内）→ `run_log.log_step` → 回填 `role=tool`
   - 每轮最多 `max_rounds`，用尽后去掉工具强制收口
4. 流式回调：`on_think/on_answer` → `AgentWorker._on_answer` → `sig_answer_chunk` → `MessageBubble`
5. 落库：`gui/store.Session.append` + `SessionStore.save()`；模型历史窗口 8 条

### 3.1 双轨知识库（2026-11-13 起）

知识按性质分两轨，**都不再依赖向量库做语义猜测**（概念性知识检索仍保留向量库）：

```
用户输入
  ├─【结构化轨】命令语法 ──► core/template_search.search()  纯规则匹配（CSV + re，零模型依赖）
  │     ① RULES 口语→分类（"改接口"→{VLAN,接口IP}、"划vlan"→VLAN）
  │     ② 意图词面命中（CJK n-gram + 精确子串）
  │     ③ 英文词元命中 command
  │     ──► query_command_template 工具直接返回权威命令（score/matched 可解释）
  │
  ├─【Wiki 轨】设备/拓扑/手册 ──► core/device_manual.full_manual_context(query)
  │     mentioned_devices(query) 整词识别设备名（SW1≠SW10）
  │     ──► 命中设备的 SKILL.md 全文直注系统提示词（不经检索；
  │           手册短，全量注入比检索更准）
  │     ──► 未命中时仅靠 context_for_model() 的全会话摘要兜底
  │
  └─【概念轨】设备介绍/功能原理/实验规则 ──► core/rag.retrieve_ex（向量检索，保留）
        ──► search_knowledge 工具（MCP 或内置兜底）
```

调用方接线：`agent.run_agent` 在组装系统提示词时追加上述两轨产物
（`_mentioned_manual_context(query)`）；`SYSTEM_PROMPT` 规则 1/4 写明
「配置前先 query_command_template」「手册全文已直注、勿重复 read_device_manual」。

## 4. 模块调用关系表

| 模块 | 对外入口函数 | 依赖（下游） | 被谁调用 |
|---|---|---|---|
| `core/agent.py` | `run_agent`（`context` 冻结身份）、`SessionDrifted`/`RequestCancelled` | `llm_client.stream_chat`、`providers`、`vision`、`rag`（内置检索）、`topology_repository`（拓扑注入统一入口）、`device_manual`（显式 session）、`run_log`、`request_context`、`McpHub` | `conversation_service`、`tools/lab_run_agent` |
| `core/request_context.py` | `RequestContext.create/cancel/cancelled/release`、`cancel_request`（Phase 3 不可变请求身份） | `device_registry.workspace_for_session`（作用域推导）、`uuid`/`itertools`（请求 ID/版本） | `agent`、`conversation_service`、`gui/worker` |
| `core/conversation_service.py` | `ConversationService.run`、`history_from_records` | `agent.run_agent`、`parallel.run_multimodal_parallel`、`providers`、`request_context` | `gui/worker`、`main.py`、`tests` |
| `core/providers.py` | `load_providers`、`get_provider`、`set_active`、`active_name`、`fallback_chain`、`key_candidates` | `llama_start`、`user_config`（用户级覆盖）、`.env`/`config/llm.json` | `agent`、`llm_client`、GUI、CLI |
| `core/user_config.py` | `load/save`、`set_active_model`、`set_api_key`、`apply_to_environment` | `%USERPROFILE%\.networkclaw\networkclaw.json` | `providers`、`gui/worker._set_provider/_set_key`、`gui/main_window._show_settings`、`main.py /model /key` |
| `core/llm_client.py` | `stream_chat`（含备用 Key / 提供方降级）、`chat_once`、`print_stats` | `providers`（`fallback_chain`）、HTTP（唯一出口） | `agent`、`rag.ask`、`parallel`、`device_manual._default_chat` |
| `core/rag.py` | `load_chunks`、`build_index`、`retrieve_ex`、`ask` | `ollama_interface`、`langchain_text_splitters`、`llm_client` | `agent._builtin_search_knowledge`、`search_knowledge` 工具、`core.rag` CLI |
| `core/template_search.py` | `search`（规则化意图解析：RULES 口语→分类、CJK n-gram 词面命中、精确子串；**不进向量库**） | `knowledge/command_templates.csv`、`core.paths`（零模型依赖） | `query_command_template` 工具、CLI |
| `core/device_manual.py` | `ensure_manual`、`read/save/update_section`、`append_history`、`context_for_model`、`mentioned_devices`、`full_manual_context`（SKILL.md 全文直注）、`fetch_current_config`、`topology_for_device`、`wiki_enrich` | `session_skills`、`file_lock`、`topology_repository`（拓扑邻居走统一入口）、`device_conn`、`device_registry`、`llm_client` | `manual_server` 工具、`agent`（提示词注入）、`create_device_manual` |
| `core/device_registry.py` | `resolve_device`、`bind_name`、`session_devices`、`probe_all`、`list_devices`、`get_device`/`register_device`/`remove_device`/`move_device`、`migrate_legacy_devices` | `session_skills`、`device_manual`、`device_conn`、`workspace_store`（会话→工作区） | `gui/service_coordinator`、`gui/worker`、`create_device_manual`、`_archive`、`check_telnet` |
| `core/device_conn.py` | `open_telnet`、`open_serial`、`probe_tcp`、`list_serial_ports` | socket / pyserial | 各设备类 MCP 工具、`device_manual.fetch_current_config` |
| `core/command_guard.py` | `check`、`audit`、`split_commands`、`approve_request` | `confirmation`、审计日志 | `exec_telnet_command`、`exec_command` |
| `core/topology_repository.py` | `TopologyRepository.load/save_flood`、`load/save_vision`、`flood/vision_context`、`check_consistency`、`migrate_legacy`、`purge_session`、`reassign_workspace`（Phase 4 拓扑统一入口 + 元数据契约） | `topology_flood`、`auto_topology`（委托执行）、`device_registry.workspace_for_session`（作用域）、`workspace_store` | `agent`、`rag`、`device_manual`、`gui/main_window`（删会话/工作区） |
| `core/topology_flood.py` | `flood_all`、`flood_device`、`render_text`、`load_snapshot`、`context_for_model`、`save_snapshot`（写盘注入 `_meta`） | `device_conn`、`device_registry`、`topology_repository`（元数据） | `discover_topology` 工具、`topology_repository`（委托） |
| `core/auto_topology.py` | `auto_inspect`、`load_snapshot`、`_save_snapshot`（写盘注入 `_meta`）、`context_for_model` | `screen_capture`、`topology_repository`（元数据） | `capture_topology` 工具、`topology_repository`（委托）、`gui/worker._auto_vision` |
| `core/topology_model.py` | `load_topology_model` | `topology_flood` 快照、`session_skills`、`device_registry` | `gui/worker._topology_build`、`gui/topology_view` |
| `core/compliance.py` | `load_rules`、`evaluate`、`scan_devices` | `knowledge/compliance/dengbao_rules`、`device_conn` | `gui/worker._compliance_scan` |
| `core/session_skills.py` | `use_session`、`current`、`manual_path`、`history_path`、`safe_name` | 文件系统（`session/<sid>/`） | `device_manual`、`device_registry`、GUI 切换 |
| `core/workspace_store.py` | `create/rename/delete/move_session/adopt/prune`、`workspace_of` | `data/workspaces.json`（原子写、坏文件备份） | `gui/main_window`（初始化/刷新/增删改）、`tests/test_workspace_store.py` |
| `gui/main_window.py` | `MainWindow`（构建/发送/会话/页签/设置/工作区） | `gui.store`、`gui.workspace_store`、`gui.worker`、`gui.widgets`、`gui.theme`、`gui.dialogs` | `gui/app.py` |
| `gui/worker.py` | `AgentWorker.submit` + 13 种 job（`ask` / `command` / `set_provider` / `set_key` / `device_probe` / `topology_build` / `compliance_scan` …）、`cancel_request`（请求取消） | `conversation_service`、`service_coordinator`、`providers`、`user_config`、`topology_model`、`compliance`、`request_context` | `MainWindow` |
| `gui/service_coordinator.py` | `services_snapshot`、`device_probe`、`start_local`、`stop_local` | `device_registry`、`llama_start`、`providers` | `AgentWorker` |
| `mcp_tools/client.py` | `McpHub.start/openai_tools/call_tool` | 子进程 + stdio 协议 | `agent`、`main.py`、GUI |
| `mcp_tools/tools/*.py` | 一个工具一个文件（文件名=函数名） | core 各模块 | 对应 `*_server.py` 注册中心 |

## 5. 调用关系图（主链路）

```mermaid
flowchart LR
    subgraph 入口
        GUI[gui/app.py → MainWindow]
        CLI[main.py chat_loop]
        LAB[tools/lab_run_agent]
    end
    W[gui/worker.AgentWorker<br/>job 队列]
    CS[conversation_service.run]
    AG[agent.run_agent]
    PR[providers]
    UC[(user_config<br/>~/.networkclaw/networkclaw.json)]
    LC[llm_client.stream_chat]
    HUB[mcp_tools.client.McpHub]
    RAG[rag / builtin search_knowledge<br/>概念知识（向量检索）]
    TM[template_search 规则匹配<br/>命令模板（零模型依赖）]
    DM[device_manual<br/>SKILL.md 摘要+全文直注]
    TF[topology_flood]
    CG[command_guard]
    DC[device_conn]
    DEV[(eNSP 设备)]

    GUI --> W --> CS --> AG
    CLI --> CS
    LAB --> AG
    PR --> UC
    AG --> PR --> LC
    AG --> HUB
    AG --> RAG
    AG --> TM
    AG --> DM
    AG --> TF
    HUB --> CG --> DC --> DEV
    DM --> DC
```

## 6. MCP 服务端 ↔ 主要工具

| 服务端（`mcp_tools/*_server.py`） | 主要工具 |
|---|---|
| `Network-Knowledge`（`template_server`） | `search_knowledge`（向量检索概念知识）、`query_command_template`（规则化命令模板匹配，见 §3.1） |
| `Network-Device-Telnet` | `exec_telnet_command`、`check_telnet`、`recent_audit` |
| `Network-Device-Serial` | `exec_command`、`list_serial_ports` |
| `Network-Device-Manual` | `create_device_manual`、`read_device_manual`、`update_device_manual_section`、`list_device_manuals`、`recent_device_history`、`list_session_skills` |
| `Network-Topology-Flood` | `discover_topology`、`load_discovered_topology`、`topology_summary`、`topology_mermaid` |
| `Network-Data-Report` | `export_workflow_report`、`workflow_report_overview`、`list_report_sessions` |
| `Network-Vision` | `vision_ready`、`analyze_topology_image`、`capture_topology`、`get_topology_snapshot` |

## 7. 改动影响面速查（本次）

| 改动 | 直接调用方 | 需要同步的位置 |
|---|---|---|
| 双轨知识库：命令模板规则化（`template_search` 重写，去 Chroma/Ollama） | `query_command_template` 工具、`gui/command_dispatcher`（rebuild 不再重建模板索引）、CLI | `ollama_interface.TEMPLATE_COLLECTION`（保留常量、停写）、`core/rag.py` 注释、`tests/test_template_search.py` |
| 双轨知识库：SKILL.md 全文直注（`mentioned_devices` / `full_manual_context`） | `agent.run_agent`（`_mentioned_manual_context`） | `SYSTEM_PROMPT` 规则 1/4、`skeleton()` 新增「使用端口」字段、`tests/test_agent_loop.py` |
| 新增 `plan` 模式 | `gui/main_window.mode_box`、`main.py` | `conversation_service.run`、`gui/dialogs` 设置项、`gui/app.py --mode` |
| 取消 `rag` 入口 | 旧 settings（`mode="rag"`） | `conversation_service` 归一化、`main.py /rag` 别名、`gui/worker` kind 判断 |
| 内置 `search_knowledge` | `agent.run_agent` | `_call_tool` 路由、tool 定义去重、测试 `test_agent_loop.py` |
| 设备手册 Wiki 化 | `create_device_manual` 工具 | `device_manual.wiki_enrich` / `fetch_current_config` / `topology_for_device`、`context_for_model` |
| 知识库清洗 | `rag.load_chunks` | `build_index` 指纹变化自动重建、`tools/kb_consistency.py` |
| 用户级配置 | `providers.load_providers` | `user_config`、`gui/worker._set_provider/_set_key`、`gui/main_window._show_settings`、`main.py /model /key` |
| 工作区分组（2026-12） | `MainWindow.__init__/_refresh_session_list` | `core/workspace_store`（新）、`SessionList` 分组头与右键菜单、删除会话同步 `remove_session`、`NetworkClaw.spec` hiddenimports、conftest 隔离 |
