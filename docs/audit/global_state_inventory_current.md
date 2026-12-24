# 全局状态清单（current，基线 `332dc89` + 执行规划 `97efc4d`）

> 专项目标：`MD/shchedule/global_state_isolation_fixplan.md`（Phase 0 只读审计刷新）。
> 审计基线：`332dc89`（业务代码与 FixPlan 基线 `a08df76` 无差异；执行规划文档提交 `97efc4d` 不改代码）。
> Python：固定 3.14.11。
> 本文只登记**全局状态在哪、归属哪类、生命周期与并发保护、建议**；隐式回退与调用链证据见 `session_fallback_inventory_current.md`。
> 本文不修改业务代码；每条发现均给出七要素：文件路径 / 符号 / 调用方 / 证据 / 影响范围 / 修改建议 / 兼容依赖。

## 1. 审计范围与命令原文

扫描范围：`core/`、`gui/`、`mcp_tools/`、`tools/`、`main.py`；`tests/` 仅用于核对调用契约，不计入业务全局状态。

实际执行命令（Git Bash / PowerShell 等价，基线 HEAD 实测）：

```text
rg -n "session_skills\.current|set_session\(|use_session\(|session or|current_session|load_snapshot\(|vision_context\(|load_flood\(|load_vision\(|SNAPSHOT_JSON|SNAPSHOT_MD|_CANCEL_EVENTS|RequestContext\.create|require_session" core gui mcp_tools tools main.py
rg -n "session_skills\.current|session_skills\.set_session|session_skills\.use_session|ss\.current\(|ss\.use_session\(|ss\.set_session\(" --glob "*.py" core gui mcp_tools tools main.py
rg -n "TopologyRepository\(|\.flood_path\(|\.vision_paths\(|\.load_flood\(|\.load_vision\(|\.flood_context\(|\.vision_context\(" --glob "*.py" .
rg -n "release\(|cancelled\(|cancel\(|cancel_request\(" core
rg -n "auto_inspect\(|context_for_model\(|snapshot_age_h\(|snapshot_fresh\(|load_snapshot\(" .
rg -n "call_tool\(" --glob "*.py" .
```

辅助核对：逐文件阅读 `core/request_context.py`、`core/session_skills.py`、`core/auto_topology.py`、`core/topology_flood.py`（L960–1149）、`core/topology_repository.py`、`core/agent.py`（L330–614）、`core/conversation_service.py`、`gui/worker.py`（L300–772）、`mcp_tools/client.py`（L240–317）、`mcp_tools/tools/capture_topology.py`、`get_topology_snapshot.py`、`_bootstrap.py`、`_manual_common.py`。

## 2. 分类总表

| 类别 | 位置 | 处置 |
|---|---|---|
| 只读常量 / 路径根 | `core/paths.py::BASE_DIR/TOPOLOGY_SNAPSHOT_PATH`、`auto_topology.SNAPSHOT_JSON/SNAPSHOT_MD`、`topology_flood.SNAPSHOT_PATH`、`validation` 常量族 | 保留；全局快照路径仅显式 CLI 入口消费 |
| 进程级基础设施 | `core/llm_client.py`、`core/ollama_interface.py`、Logger/HTTP 客户端缓存 | 保留；核对缓存不含会话专属结果 |
| 进程级配置缓存 | `core/user_config.py::_cache`、`core/providers.py::_providers/_active`、`core/llm_client.py::_resolved_url` 等 | 保留（本轮不改模型路由） |
| 进程级锁 | `request_context._REGISTRY_LOCK`、`session_skills._LOCK`、`device_registry._LOCK`、`device_manual._FILE_LOCK`、`user_config._LOCK`、`workspace_store._PROCESS_LOCK`、`workflow_approval._LOCK`、`config_snapshot._LOCK` | 保留；明确只保护进程内 |
| UI/CLI 展示指针 | `session_skills._pinned/_cache/.current` | 保留展示；业务路径禁止推导身份（Phase 2 注释 + 测试） |
| 请求级状态 | `request_context.RequestContext`（frozen）、`_CANCEL_EVENTS`（request_id→Event） | 保留机制；Phase 3 收敛生命周期：读取不创建、终态全释放 |
| 会话级数据 | `session/<sid>/` 下拓扑、手册、历史、日志、报告 | 按 `session_id` 隔离；Phase 1 封闭拓扑全局回退 |
| 工作区级数据 | `device_registry.INVENTORY_PATH/ACCESS_PATH`（key 含 workspace 前缀） | 保留 workspace 维度，不机械 session 化 |

## 3. 会话/身份类全局（重点）

| 文件:行 | 符号 | 类型 | 调用方 / 证据 | 影响范围 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `core/session_skills.py:56-57` | `_pinned`、`_cache` | 模块级 `str\|None`、`dict` | `current()` :159-177、`set_session()` :131-146、`use_session()` :149-156；`main.py:484`、`tools/lab_run_agent.py:522` 写；`agent.py:377` 无 context 分支读；`_manual_common.py:20` 仅文案读；`data_report.py:137-144` 报告空参读；`device_manual.py:85` 手册空参读 | 进程级单例；GUI/CLI 切会话改写它；业务路径若回落会身份漂移 | 保留展示用途；Phase 2 在边界加注释与测试，业务路径禁读 | `data_report.collect("",...)` 与 `device_manual._resolve_session("")` 的 CLI/旧测试兼容 |
| `core/request_context.py:43` | `_CANCEL_EVENTS` | 模块级 `dict[str, threading.Event]` | `_event_for()` :46-52；`cancel_request()` :55-61；`RequestContext.cancel()` :117-119、`cancelled()` :121-122、`release()` :124-127；`gui/worker.py:638` 终态 `release()`；`core/workflow_engine.py:290` 自有 context `release()`；`agent.py:371/543/605` 读 `cancelled()` | **当前缺陷**：`cancelled()` 走 `_event_for()` 会惰性创建；`release()` 后再读会重建条目，注册表无法回落；未知 `request_id` 取消也会创建 | Phase 3：拆分只读取已有 Event 与创建语义；读取不创建；终态（成功/失败/异常/取消/超时）均释放；迟到 cancel 不重建；未知 id 语义明确（无操作且不建条目） | 取消 A 不影响 B（现有 `test_request_context` 契约）；`cancel_request()` 先取消后开始需有明确语义 |
| `core/request_context.py:86-110` | `RequestContext.create()` | 类工厂（frozen dataclass） | `gui/worker.py:511` 提问入口；`core/workflow_engine.py:198`、`core/workflow_patrol.py:128` 工作流；测试直接调用；`request_context.py:94` `sid = str(session or "").strip() or "default"` | 空 session 由 `create()` 落 `default`（入口兼容）；若被业务入口滥用会掩盖缺身份 | Phase 2：保留 `create` 入口 default 兼容但写入边界注释；GUI/Workflow 入口保证非空 session 并校验 context/sid 一致 | 现有测试/CLI 不传 session 调用 `RequestContext.create()` |
| `core/auto_topology.py:28-29` | `SNAPSHOT_JSON`、`SNAPSHOT_MD` | 模块级 Path 常量 | 当前被 `_resolve_paths("")` :69-73 当全局回退；`topology_repository.py:106` `vision_paths` 空 session 回退；`tests/test_topology_entry_unify` 相关兼容 | 非 CLI 业务路径空 session 会读/写全局旧快照，A 会话可能读到 B/CLI 残留 | Phase 1：常量仅作显式 CLI 全局路径；拆 `session_snapshot_paths(sid)` 会话 API 与 `cli_snapshot_paths()` 全局 API；空 session 拒绝 | `python -m ...` CLI 启动巡检与 `/topology` 历史兼容，由显式 CLI 入口调用 |
| `core/topology_flood.py:59` / `core/auto_topology.py:28-29` | `SNAPSHOT_PATH`、`SNAPSHOT_JSON/MD` | 全局快照路径常量 | `topology_flood._resolve_load_path` :961-972 空 session 回退全局；`_resolve_save_path` :975-986 空 session 写全局；`topology_repository` 六个口 | 会话首次/缺失时读写全局，跨会话串味 | Phase 1：`load_snapshot`/`save_snapshot` 会话 API 不再回落全局；显式 CLI 全局 API 独立命名 | `core.topology_flood.main()` `--from-snapshot`、`--save` CLI 全局行为 |
| `core/topology_repository.py:92-127,152-179` | `flood_path/vision_paths/load_flood/load_vision/flood_context/vision_context` | 实例方法（无可变状态） | `agent.py:280,482`、`rag.py:532`、`workflow_actions.py:303-316`、`device_manual.py:295`、`topology_facts.py:480,505`、`workspace_admin.py:79`、`gui/main_window.py:2213`、MCP 拓扑工具 | 六个口空 session 回退全局；且 `load_flood(session=...)` 在会话无快照时底层回落全局 | Phase 1：会话 API 缺身份拒绝（稳定身份错误）；显式 `cli_*` 六口覆盖 CLI 全局；Agent A 无快照返回无数据 | 旧测试 `test_topology_repository.py` 期望 `load_snapshot(session="sess-without-snapshot")` 回落全局（行 87）、`test_topology_entry_unify.py:58,131` 期望 `flood_path()` 返回全局——按新契约迁移 |
| `core/agent.py:359-379` | `_session_drifted()` 无 context 分支 | 函数 | `run_agent()` :542/604 | 无 context 时回落 `session_skills.current() != target`；CLI/旧测试兼容，但若 GUI/Workflow 漏传 context 会受展示指针影响 | Phase 2：限定为 CLI/测试兼容路径并补注释/测试；GUI/Workflow 正常路径必须传 context；有 context 时只认 `context.cancelled()` | 现有无 context 的 CLI/测试调用 |
| `gui/worker.py:511` | `RequestContext.create(session=sid...)` | 入口本地变量 + event scope | `_ask()`；finally :638 `request_ctx.release()` | 请求身份冻结唯一来源；`ctx["sid"]` 当前 `str(p.get("sid") or "default")` 空值落 default | Phase 2：GUI ask 入口若缺 sid 应显式处理/校验（区分草稿态与业务请求），不静默落 default 到业务路径 | 现有测试 payload `{"sid": "s1"}`；草稿态/旧测试兼容 |
| `core/conversation_service.py:158-170` | `context` 与 `session` 同传 | 参数 | `gui/worker.py:666-670`、`main.py:421`（只传 session） | 两者同时传入时不校验一致；Agent 目前以 context 为准但可能掩盖调用方错误 | Phase 2：同时传 context 与显式 session 时校验一致，不一致抛身份错误 | 现有 `tests/test_session_identity_flow.py:255`、`:315` 故意传 `session="链路会话B"`/`"检索会话B"` 与 context A 不一致——按 FixPlan §4.1 更新为一致值并新增不一致拒绝测试 |
| `mcp_tools/client.py:284-293` | `McpHub.call_tool` session 注入 | 实例方法 | `agent.py:513`、`main.py:371`、`gui/command_dispatcher.py`、测试 | 仅当 `session` 非空才覆盖 `call_args["session"]`；空 session 时模型伪造的 session 原样保留；非空时覆盖正确但未处理 schema 无 session 的工具 | Phase 2：当工具 schema 带 `session` 时**无条件**覆盖为可信 session（值为空也覆盖，阻止透传）；缺 session 的会话型工具由 `require_session` 拒绝 | 非会话工具（如 `query_command_template`）schema 无 session 不受影响 |
| `core/session_skills.py:180-196` | `session_dir(sid=None)`/`skill_dir`/`manual_path`/`history_path` | 路径解析 | `device_manual` 等；`sid=None` 时读 `current()` | 历史 CLI/展示兼容；业务若传 None 会依赖全局指针 | 保留默认 `None` 行为供 CLI/展示；业务路径必须显式传 `sid`（Phase 2 审查） | 大量旧测试和 CLI 调用 `session_dir()`/`manual_path()` 无 sid |
| `core/data_report.py:128-144` | `collect(session="", current_session=None)` | 参数兼容 | `mcp_tools/tools/workflow_report_overview.py`、`export_workflow_report.py`、测试 | `session=""` 回退 `current()`；`current_session` 仅用于 `is_current` 判定 | 保留 CLI/展示兼容（FixPlan 允许）；MCP 工具已显式传 session；Phase 2 加测试固定边界 | 旧测试 `test_cli_compat_boundaries` 期望空参回退当前会话 |
| `core/device_manual.py:74-85` | `_resolve_session()` | 函数 | 手册路径/上下文注入全走它 | `session=""` 回退 `ss.current()`，展示/CLI 兼容边界 | 保留兼容但业务路径显式传 session；Phase 2 注释/测试 | `python -m core.device_manual`、MCP 手册工具空参兼容 |
| `mcp_tools/tools/_manual_common.py:14-20` | `where()` | 文案函数 | 6 个手册工具 | 空参读 `current()` 只用于「当前会话」措辞，不决定路径 | 保留展示用途；测试 `test_mcp_where_is_display_only` 已锁定 | UI/CLI `current()` |

## 4. 其它全局状态（保留/核对）

| 文件:行 | 符号 | 归属 | 并发保护 | 证据/建议 | 兼容依赖 |
|---|---|---|---|---|---|
| `core/request_context.py:39` | `_VERSION = itertools.count(1)` | 进程级计数器 | CPython GIL / next 原子 | 仅用于 context_version 单调递增，非会话数据；保留 | 测试断言版本递增 |
| `core/device_registry.py:40-46` | `INVENTORY_PATH`/`ACCESS_PATH`/`_LOCK`/`WORKSPACE_SEP` | 工作区级台账路径 + 进程锁 | `_LOCK` | key 前缀含 workspace_id（`::`）；按 workspace 隔离，不 session 化；`load_facts`/`discover` 已按 session→workspace 反查 | CLI/测试直接调用 `list_devices()` 无 workspace |
| `core/device_manual.py:49` | `_FILE_LOCK` | 进程锁 | threading.Lock | 手册写锁，进程内；保留 | — |
| `core/user_config.py:34-35` | `_LOCK`/`_cache` | 配置缓存 + 锁 | `_LOCK` | 配置内容非会话专属；保留 | 配置测试 |
| `core/providers.py:417-418` | `_providers`/`_active` | 配置缓存 + 当前模型 | 模块加载 | 本轮不改模型路由；保留 | CLI/GUI 模型选择 |
| `core/ollama_interface.py:66,89` | `_embedding_fn`/`_client` | 基础设施单例 | 惰性初始化 | 向量库单例，不存会话结果；保留 | RAG 检索 |
| `core/llm_client.py:29-32,56` | `_resolved_url`/`_no_stream_options`/`_no_sampling`/`_stats_hook` | 能力探测缓存 + 统计钩子 | 进程级 | 缓存/统计非身份来源；保留；`_stats_hook` 事件已带 request scope（见 `event_identity.py`） | GUI 统计 |
| `core/workspace_store.py:52` | `_PROCESS_LOCK` | 进程锁 | RLock | 工作区写锁，保留 | 工作区测试 |
| `core/command_guard.py:154` | `_EXPERIMENT_MODE` | 启动期只读开关 | 进程级只读 | 全局只读开关；保留 | 实验模式 |
| `core/auto_topology.py:31-32` | `SNAPSHOT_MAX_AGE_H`/`CONTEXT_MAX_CHARS` | 只读常量 | — | 保留 | — |
| `core/workflow_report.py:50`、`core/config_snapshot.py:35`、`core/confirmation.py:17-18`、`core/paste_store.py:27` | 路径常量 `ROOT`/`LOCK`/`KEY_PATH`/`STATE_PATH`/`PASTE_DIR` | 路径根/文件锁 | 文件锁 | 只读常量与文件锁；保留 | 报告/确认/粘贴 |

## 5. 结论与待 Phase 处理项

1. **Phase 1（P1）**：`capture_topology` 缺 `require_session`；`auto_topology` 与 `topology_flood`/`topology_repository` 的空 session 全局回退（覆盖 `load_snapshot`/`save_snapshot`/六口与 `vision_context`/`flood_context`）。
2. **Phase 2（P1）**：`ConversationService` 同传 `context` 与 `session` 一致性校验；`McpHub.call_tool` 空 session 时仍可能透传伪造 session；GUI/Workflow 入口与 `_session_drifted` 无 context 分支边界固化。
3. **Phase 3（P2→按 P1）**：`_CANCEL_EVENTS` 读取创建、release 后重建、未知 id 创建；需全终态释放 + 注册表回落定量测试。
4. **Phase 4（P2）**：按上表逐项固化分级（展示指针/会话数据/工作区台账/CLI 全局入口），不机械消灭全局变量。

---

## 6. Phase 5 回写：与最终代码状态对齐（HEAD `41f3575`）

> 本小节为 Phase 5 验收回写，保留 §1–§5 的 Phase 0 原始证据不改，便于对照整改前后。
> 对应提交：`99a101a`（Phase 1）、`63dcde0`（Phase 2）、`a30c94b`（Phase 3）、`41f3575`（Phase 4）。

| 条目 | Phase 0 状态 | Phase 5 最终状态 | 证据 |
|---|---|---|---|
| `capture_topology` 等 7 个拓扑分析工具 | 缺 `require_session` | **已封闭**：全部在截图/模型/写盘前调用 `_bootstrap.require_session` | `mcp_tools/tools/{capture_topology,validate_topology,analyze_device_impact,analyze_link_impact,analyze_redundancy,find_network_path,compare_topology_snapshots}.py` |
| `auto_topology` / `topology_flood` / `topology_repository` 空 session 全局回退 | 空 session 读写全局 | **已拆分**：会话 API 空身份抛 `SessionError`；`cli_*` 显式承担全局路径；无快照不回落全局 | `core/auto_topology.py:58-179`、`core/topology_flood.py:951-1061`、`core/topology_repository.py:31-226` |
| `session_skills._pinned/_cache/.current` | 展示指针，业务可能回落 | **保留展示，业务禁读**：GUI/Workflow/Service/Agent 全链路用冻结 `RequestContext`；测试锁定指针污染 | `core/session_skills.py:52-57`、`tests/test_global_state_boundaries.py` |
| `ConversationService` / `run_agent` / `WorkflowEngine` context 与 session 同传 | 不校验一致 | **一致性校验**：冲突抛 `SessionError`；无 context 分支限定 CLI/测试 | `core/request_context.py::resolve_session`、`core/conversation_service.py`、`core/agent.py`、`core/workflow_engine.py` |
| `McpHub.call_tool` session 注入 | 仅非空可信 session 覆盖 | **无条件覆盖**：schema 带 `session` 即覆盖（含空可信值），杜绝伪造透传 | `mcp_tools/client.py:284-296` |
| `gui/worker._ask` 缺 sid | 静默落 `default` | **显式拒绝**：缺 sid 不创建 RequestContext、不发请求事件；终态与早退均 `release()` | `gui/worker.py:485-543,638` |
| `_CANCEL_EVENTS` | 读取/迟到取消惰性重建 | **生命周期收敛**：`create()` 注册、只读查询不创建、迟到大取消 no-op、全终态 `release()` | `core/request_context.py:42-130`、`core/workflow_patrol.py`、`tests/test_cancel_registry_lifecycle.py` |
| 进程级配置/能力缓存、锁、workspace 台账 | 作用域未标注 | **五要素注释固化**：作用域/所有者/生命周期/并发保护/共享理由；测试验证缓存键不含会话字段、台账按 workspace 前缀隔离 | `core/{user_config,providers,llm_client,ollama_interface,device_registry,config_snapshot,workflow_approval,device_manual}.py`、`tests/test_global_state_boundaries.py` |

**Phase 5 新发现（未在本专项修改，见 `MD/reports/functional_issues_checklist.md`）**：`workflow_report_overview` / `export_workflow_report` / `run_patrol_workflow` / `read_device_manual` / `list_device_manuals` / `recent_device_history` / `search_knowledge` 等 MCP 工具在可信 session 为空时仍回退 `session_skills.current()` 或落 `default`；其中 `export_workflow_report` 会真实写盘。属历史「留空＝当前对话」设计，与 FixPlan §8 严格口径存在冲突，需用户决定是否扩展整改范围。
