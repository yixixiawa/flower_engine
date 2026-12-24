# 隐式会话回退与全局文件访问清单（current，基线 `332dc89` + 执行规划 `97efc4d`）

> 对应当前全局状态清单：`docs/audit/global_state_inventory_current.md`。
> 本文聚焦：`session` 为空/缺失时，哪些路径会读取 `current()` / `.current` / 环境变量 / 全局快照，以及各类路径的归属分类。
> 基线 SHA：`332dc89`（业务代码；规划文档 `97efc4d` 不改代码），Python 3.14.11。
> 每项均记录：文件:行 / 函数 / 调用方 / 命中证据 / 影响 / 建议 / 兼容依赖。

## 1. 扫描范围与命令原文

范围：`core/`、`gui/`、`mcp_tools/`、`tools/`、`main.py`；测试用于核对契约。

```text
rg -n "session_skills\.current|set_session\(|use_session\(|session or|current_session|load_snapshot\(|vision_context\(|load_flood\(|load_vision\(|SNAPSHOT_JSON|SNAPSHOT_MD|_CANCEL_EVENTS|RequestContext\.create|require_session" core gui mcp_tools tools main.py
rg -n "session_skills\.current|session_skills\.set_session|session_skills\.use_session|ss\.current\(|ss\.use_session\(|ss\.set_session\(" --glob "*.py" core gui mcp_tools tools main.py
rg -n "TopologyRepository\(|\.flood_path\(|\.vision_paths\(|\.load_flood\(|\.load_vision\(|\.flood_context\(|\.vision_context\(" --glob "*.py" .
rg -n "auto_inspect\(|context_for_model\(|snapshot_age_h\(|snapshot_fresh\(|load_snapshot\(" .
rg -n "call_tool\(" --glob "*.py" .
```

## 2. 隐式回退路径清单

| 文件:行 | 函数/符号 | 当前回退行为 | 调用方（真实入口） | 影响 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `mcp_tools/tools/capture_topology.py:12-35` | `capture_topology(session="")` | 无 `require_session()`；空 session 直接调 `auto_topology.auto_inspect(..., session="")` → 全局快照路径 | MCP 客户端经 `McpHub.call_tool` 注入 session；直接调用/异常路径可空 | 缺 session 时仍会截图/识图/写全局 `data/topology_snapshot.*` | Phase 1：截图/模型/写盘前 `_bootstrap.require_session(session, "截取拓扑巡检")`，缺身份返回稳定错误，不进 `auto_inspect` | 与 `get_topology_snapshot.py:20-21` 同构；保持 `session=""` 签名让 client 可注入 |
| `core/auto_topology.py:69-73` | `_resolve_paths(session)` | `if session: session_snapshot_paths else: SNAPSHOT_JSON, SNAPSHOT_MD` | `load_snapshot()`/`_save_snapshot()`/`context_for_model()`/`auto_inspect()` | 空 session 同时表达「身份缺失」和「选择全局快照」 | Phase 1：拆会话路径 API（`session_snapshot_paths`，空 sid 报错）与显式 CLI 全局路径 API（`cli_snapshot_paths`）；业务空 session 拒绝 | CLI `python -m` 启动巡检 `/topology` 及迁移入口需显式 `cli_global`/CLI API |
| `core/auto_topology.py:76-85` | `load_snapshot(session="")` | 空 session 读全局 JSON；异常吞掉返回 None | `get_topology_snapshot`（已 require_session）、`topology_repository.load_vision`、`context_for_model`、`auto_inspect`、`snapshot_age_h` | 空 session 读全局旧快照；A 无快照可能读到全局 | Phase 1：会话读取要求非空 session；新增显式 `cli_load_snapshot()` 读全局；A 无快照返回 None（不回落全局） | CLI 测试 `test_cli_global_snapshot_path_still_readable` 需改走显式 CLI API 或确认只测 `topology_flood` |
| `core/auto_topology.py:88-114` | `_save_snapshot(result, session="")` | 空 session 写全局 JSON/MD | `auto_inspect`、`topology_repository.save_vision` | 空 session 写全局，跨会话污染 | Phase 1：会话 API 空 session 拒绝；CLI 显式全局写入口保留 | `test_vision_save_also_carries_metadata` 传 session；CLI 全局写入口 |
| `core/auto_topology.py:117-150` | `snapshot_age_h()` / `context_for_model(session="")` | `snapshot or load_snapshot()` 空参读全局；`context_for_model` 默认 session 空读全局 | `topology_repository.vision_context`（已传 session）、MCP `get_topology_snapshot`（已传 session）、测试 | 同上 | Phase 1：`context_for_model` 传 session 时只读会话；`snapshot_age_h` 不再隐式 `load_snapshot()` 全局（显式 snapshot 或 session） | `test_topology_repository.py` 调 `load_snapshot("sess-a")` 正常 |
| `core/auto_topology.py:155-232` | `auto_inspect(..., session="")` | 空 session 读/写全局 | `capture_topology`、`gui/worker.py:732`（传 session）、`main.py:356/551`（CLI 空 session） | 空 session 触发全局捕获 | Phase 1：会话入口要求 session；CLI 调用方传显式 CLI 兼容标志或以显式 CLI API 调用；GUI 传冻结/当前会话 | CLI 启动巡检/`/topology` 需保留；`main.py` 是显式 CLI 入口 |
| `core/topology_flood.py:961-972` | `_resolve_load_path(path, session)` | 给了 session 但会话文件不存在 → 回落 `SNAPSHOT_PATH`；空 session → `SNAPSHOT_PATH` | `load_snapshot`、`snapshot_age_min`、`topology_repository.load_flood/flood_context`、`workflow_actions` | 会话无快照时读全局旧快照（A 无快照 bug） | Phase 1：session 非空只读 `session_snapshot_path(session)`（不存在返回 None）；无 session 走显式 CLI 全局 API | `test_no_session_falls_back_to_global` 行 87 契约按新要求迁移；`tests/test_topology_entry_unify.py:123` CLI 无参读取保留（需映射到显式 CLI API） |
| `core/topology_flood.py:975-986` | `_resolve_save_path(path, session)` | 空 session 写全局 | `save_snapshot`、`discover(save=True)` | 空 session 写全局 | Phase 1：会话写 API 空 session 拒绝；显式 CLI 全局保存保留 | `core.topology_flood.main --save` CLI |
| `core/topology_flood.py:989-1043` | `save_snapshot/load_snapshot/snapshot_age_min` | 空 session/缺失文件回退全局 | `topology_repository`、`topology_flood.main`、`workflow_actions`、测试 | 同上 | Phase 1：会话语义与 CLI 全局语义拆开；`main()` 显式调用 CLI 全局版本 | 现有 `test_topology_flood.py` `load_snapshot(path=...)` 显式路径兼容 |
| `core/topology_repository.py:92-106` | `flood_path/vision_paths` | 空 session 返回全局路径常量 | `topology_facts.load_facts/raw_snapshot`（经 scope）、`workflow_actions`、`workspace_admin`、`topology_repository` 内部、测试 | 空 session 读全局路径 | Phase 1：会话 API 空 session 抛明确身份错误；新增 `cli_flood_path()/cli_vision_paths()` | `tests/test_topology_entry_unify.py:58,131`、`tests/test_workflow_*` monkeypatch 签名需同步迁移 |
| `core/topology_repository.py:109-127` | `load_flood/load_vision` | 无 session 不传 session 关键字（契约）；有 session 但底层可能回落全局 | `workflow_actions.action_topology_check`、`device_manual.topology_for_device`、`agent._flooded_topology_context`、测试 | 同拓扑快照回退 | Phase 1：会话 API 要求 session 且底层不再回落全局；新增 `cli_load_flood()/cli_load_vision()` | 单测 monkeypatch `load_snapshot(path=)` 契约见 `docs/implementation/phase_04_topology_repository.md` |
| `core/topology_repository.py:152-179` | `flood_context/vision_context` | 空 session 读全局并注入系统提示词 | `agent.py:280,482`、`rag.py:532` | A 与 B 系统提示词串味 | Phase 1：会话 API 要求 session；新增 `cli_flood_context()/cli_vision_context()`；Agent 只读 `context.session_id` | CLI 无 context 旧测试调用 `run_agent(..., session="")` 时不再注入全局拓扑（应返回空） |
| `core/agent.py:359-379` | `_session_drifted()` 无 context | `session_skills.current() != target` | `run_agent` 主循环 :542/604 | 无 context 路径受展示指针影响 | Phase 2：限定 CLI/测试兼容；GUI/Workflow 必带 context；有 context 时不读 current | CLI/旧测试不传 context |
| `gui/worker.py:491-499,511,638` | `_ask` | `sid = str(p.get("sid") or "default")`；创建 context、finally release | GUI 提问入口 | 空 sid 会落 default；业务入口应带真实 session | Phase 2：入口校验/区分草稿；Phase 3：终态释放与注册表回落 | 测试 payload 均带 sid |
| `core/conversation_service.py:64-77,158-170` | `run(..., session="", context=None)` | 同传 context 与 session 不校验 | GUI worker、main.py | 不一致时静默以 context 为准 | Phase 2：两者同时出现且不一致则抛身份错误；不重读 UI 指针 | 旧测试 `test_session_identity_flow.py:255,315` 需改为一致 |
| `mcp_tools/client.py:284-293` | `McpHub.call_tool` | `if session and "session" in schema: call_args["session"] = session` | Agent 工具路由、CLI/GUI dispatcher | 空 session 时模型伪造 session 透传；schema 有 session 但可信值为空未覆盖 | Phase 2：schema 带 session 时无条件覆盖（即使空值），并由工具 `require_session` 拒绝空身份 | 非会话工具不受影响 |
| `core/data_report.py:128-144` | `collect(session="", current_session=None)` | `session` 空回退 `current()`；`current_session` 缺省时按 `session`/`current()` | MCP `workflow_report_overview`（显式 session）、`export_workflow_report`（可空）、CLI | 空 session 报告可能读当前会话 | 保留 CLI/展示兼容；MCP 工具确保显式 session；Phase 2 测试固定 | 现有 `test_cli_compat_boundaries` |
| `core/device_manual.py:74-85` | `_resolve_session(session="")` | `session` 空回退 `ss.current()` | 手册路径/上下文/历史、MCP 手册工具、`agent._session_skill_context`（传冻结 sid） | 空参手册操作回落展示指针 | 保留 CLI/展示兼容；业务路径显式传 ctx.session_id；Phase 2 加边界测试 | CLI 手册工具/旧测试 |
| `mcp_tools/tools/_manual_common.py:14-20` | `where(session="")` | 空参读 `ss.current()` 仅文案 | 6 个手册工具 | 无路径影响（纯展示） | 保留并标注展示层 | `test_mcp_where_is_display_only` |

## 3. MCP 工具 `require_session` 覆盖核对

| 工具 | 是否调用 `require_session` | 位置 / 结论 |
|---|---|---|
| `get_topology_snapshot` | 是 | `get_topology_snapshot.py:20-21` |
| `discover_topology` | 是 | `discover_topology.py:71-72` |
| `topology_summary` | 是 | `topology_summary.py:19-20` |
| `topology_mermaid` | 是 | `topology_mermaid.py:17-18` |
| `load_discovered_topology` | 是 | `load_discovered_topology.py:20-21` |
| `capture_topology` | **否** | `capture_topology.py:12-35` → Phase 1 补齐 |
| `validate_topology` / `analyze_device_impact` / `analyze_link_impact` / `analyze_redundancy` / `find_network_path` / `compare_topology_snapshots` | **否**（当前直接传空 session 到下游） | 文件均在 `mcp_tools/tools/`；Phase 1/2 按 FixPlan「MCP 缺 session 拒绝」补 `require_session` 或由下游显式抛身份错误，工具返回可读拒绝文案 |
| 手册类工具（`create_device_manual` 等） | 待 Phase 2 核对 | 文档显示显式 session 写入正确；空参为 CLI/展示兼容边界，需按 FixPlan 区分 |

## 4. 四类路径区分（Phase 0 验收）

| 路径类别 | 典型位置 | 当前状态 | 处理口径 |
|---|---|---|---|
| **真实请求路径** | `Agent.run_agent`（context）、`ConversationService.run`；`gui/worker._ask` → Service；`workflow_engine.run`/`workflow_patrol`；MCP 工具由 `McpHub.call_tool` 可信注入 session；RAG `load_chunks(session=...)` | 多数已显式传 session/context；但 `capture_topology`、拓扑 Repository/auto_topology 空 session 回退、`call_tool` 空 session 透传、Service 不同步校验仍是缺口 | Phase 1/2 修：缺身份拒绝或校验一致；业务只读冻结身份 |
| **UI 展示路径** | `session_skills.current()`、`_pinned/_cache/.current`；`_manual_common.where()`；`gui/main_window.current_session`；`_session_drifted` 无 context 兼容 | 保留用于界面展示/切换；`where()` 仅文案；`main_window` 自身是 GUI 状态不参与运行中请求身份 | 保留；加注释与测试确保业务路径不依赖 |
| **CLI 兼容路径** | `main.py`（`use_session`、启动 `auto_inspect`、`/topology`）；`tools/lab_run_agent.py`（`use_session`）；`core.topology_flood.main()` `--from-snapshot/--save`；`device_manual._resolve_session("")`；`data_report.collect("")`；`rag.load_chunks("")` 不回退 | 历史兼容必须保留，但不得被业务请求隐式触发 | Phase 1 显式 CLI 全局 API + 专项测试；CLI 调用点显式标注 |
| **测试路径** | `tests/test_topology_repository.py:87`（旧 fallback 断言）、`test_topology_entry_unify.py:58,123,131`、`test_session_identity_flow.py:255,315`（故意不匹配 session/context）、旧 monkeypatch 签名 | 编码了修复前契约 | 按 FixPlan 迁移旧断言（不掩盖失败），新增隔离/拒绝/并发测试 |

## 5. 结论

- Phase 1 的主要缺口：`capture_topology` 无身份校验；`auto_topology`/`topology_flood`/`topology_repository` 空 session 及「会话无快照」回落全局；Agent 在缺快照时可能借全局旧快照。
- Phase 2 的主要缺口：`ConversationService` context/session 一致性、`McpHub.call_tool` 空 session 伪造透传、GUI/Workflow 入口与 `_session_drifted` 兼容边界、MCP 分析类工具缺 `require_session` 统一核对。
- Phase 3 的主要缺口：`_CANCEL_EVENTS` 读取创建/释放后重建/未知 id 创建，无注册表回落定量测试。
- 以上均在后续 Phase 逐项修复并回写本清单（Phase 5 更新 current 版）。

---

## 6. Phase 5 回写：回退路径最终状态（HEAD `41f3575`）

| 原回退路径 | 最终状态 | 证据 / 兼容边界 |
|---|---|---|
| `capture_topology.py` 空 session 进 `auto_inspect` | **已封闭**：`require_session` 前置，截图/模型/写盘均不发生 | `mcp_tools/tools/capture_topology.py:28`；`tests/test_topology_snapshot_isolation.py:45` |
| `auto_topology._resolve_paths("")` / `load_snapshot("")` / `_save_snapshot` | **已拆分**：会话 API 空 session 抛 `SessionError`；`cli_snapshot_paths/cli_load_snapshot/cli_context_for_model` 显式 CLI-only | `core/auto_topology.py:58-179` |
| `topology_flood._resolve_load_path/_resolve_save_path` 回落 `SNAPSHOT_PATH` | **已封闭**：会话无快照返回 None；CLI 走 `cli_load_snapshot/cli_save_snapshot/cli_snapshot_age_min` | `core/topology_flood.py:951-1061` |
| `topology_repository` 六口空 session 回落全局 | **已封闭**：会话口抛 `SessionError`；`cli_*` 六口显式全局 | `core/topology_repository.py:93-224` |
| 7 个拓扑分析 MCP 工具缺 `require_session` | **已封闭**：全部前置身份校验 | `mcp_tools/tools/analyze_*.py`、`validate_topology.py`、`compare_topology_snapshots.py`、`find_network_path.py` |
| `ConversationService` / `run_agent` context/session 不一致 | **已封闭**：`resolve_session()` 冲突抛 `SessionError` | `core/request_context.py`、`core/conversation_service.py`、`core/agent.py` |
| `McpHub.call_tool` 空 session 伪造透传 | **已封闭**：schema 带 session 时无条件覆盖为可信值 | `mcp_tools/client.py:284-296` |
| `gui/worker._ask` 空 sid 落 `default` | **已封闭**：缺 sid 拒绝执行 | `gui/worker.py:485-493` |
| `_CANCEL_EVENTS` 读取/迟到取消重建 | **已封闭**：只读查询不创建，未知/已释放 id no-op，全终态释放 | `core/request_context.py:42-130` |
| `data_report.collect("")` / `device_manual._resolve_session("")` / `_manual_common.where("")` | **保留（UI/CLI 兼容边界）**：业务路径已显式传冻结 sid；`where()` 仅文案 | `core/data_report.py:128-144`、`core/device_manual.py:74-85`、`mcp_tools/tools/_manual_common.py:14-20`；`tests/test_cli_compat_boundaries` 与 `test_mcp_where_is_display_only` 锁定 |

**Phase 5 新发现的未封闭回退（计划外，列入问题清单待决策）**：
`mcp_tools/tools/{workflow_report_overview,export_workflow_report,run_patrol_workflow,read_device_manual,list_device_manuals,recent_device_history,search_knowledge}.py` 在可信 session 为空时沿 `data_report.collect("")` / `device_manual._resolve_session("")` / `RequestContext.create("")` 回退 `current()` 或 `default`；`export_workflow_report` 会落盘到当前会话目录。MCP 服务端路径属于独立请求入口，与「显式 CLI 兼容入口除外」的口径存在冲突。
