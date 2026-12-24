# 全局状态与会话隔离专项 — Phase 5 验收报告

> 专项依据：`MD/shchedule/global_state_isolation_fixplan.md`（369 行，基线 `a08df76`）
> 执行规划：`MD/shchedule/global_state_isolation_execution_plan.md`
> 验收基线：`41f3575`（Phase 4 完成后）；本报告记录 Phase 5 补充测试与最终状态
> Python：`.venv/Scripts/python.exe` = 3.14.11
> 实测日期：2026-12-24

## 1. 阶段提交与改动范围

| 阶段 | Commit | 核心内容 |
|---|---|---|
| Phase 0 | `023f416` | 两份 current 版审计清单（不覆盖旧版 `a2c8708` 清单） |
| Phase 1 | `99a101a` | 拓扑快照按 session 隔离；7 个拓扑分析 MCP 工具前置 `require_session`；`cli_*` 显式全局 API |
| Phase 2 | `63dcde0` | `resolve_session()` 身份一致性校验；MCP client 无条件可信覆盖；GUI 缺 sid 拒绝 |
| Phase 3 | `a30c94b` | 取消注册表生命周期收敛（只读不创建、迟到取消 no-op、全终态释放） |
| Phase 4 | `41f3575` | 模块级状态五要素注释固化 + `tests/test_global_state_boundaries.py` |
| Phase 5 | 本报告提交 | 九场景矩阵补充测试、两份 current 清单回写、验收报告、功能点问题清单 |

## 2. 九场景隔离验收矩阵

| # | 场景 | 真实入口 / 对应测试 | 结果 |
|---|---|---|---|
| S1 | A/B 并发（拓扑/RAG/手册/报告/日志） | `tests/test_isolation_acceptance_matrix.py::test_s1_ab_concurrent_topology_rag_manual_report`；`tests/test_identity_boundary.py::test_ab_concurrent_requests_do_not_cross_talk` | ✅ |
| S2 | GUI 切换（A 请求运行中切 B） | `tests/test_gui_identity_boundary.py::test_gui_switch_during_running_request_keeps_frozen_identity`；`tests/test_gui_topology_isolation.py::test_worker_auto_vision_writes_frozen_session_even_after_pointer_switch` | ✅ |
| S3 | 展示指针污染（切 C / 环境变量 D） | `tests/test_global_state_boundaries.py::test_display_pointer_does_not_affect_frozen_request_identity`；`tests/test_identity_boundary.py::test_ab_interleaved_real_paths_with_polluted_display_pointer` | ✅ |
| S4 | MCP 缺身份（删除 session 调会话型工具） | `tests/test_topology_snapshot_isolation.py::test_capture_topology_missing_session_refuses_before_side_effects`、`::test_topology_analysis_mcp_tools_reject_missing_session`；`tests/test_mcp_session_gate.py`（26 个会话工具全覆盖）；真实服务端探测（见 §4.3） | ✅（P1-01/P1-02 修复后全类覆盖） |
| S5 | MCP 伪造身份（上下文 A、参数 B） | `tests/test_identity_boundary.py::test_mcp_client_overrides_forged_session_even_when_trusted_empty`；真实 MCP 伪造覆盖探测 | ✅ |
| S6 | A 无快照（全局有旧快照） | `tests/test_topology_snapshot_isolation.py::test_repository_cli_ports_and_session_no_fallback`、`::test_agent_without_session_snapshot_ignores_global` | ✅ |
| S7 | CLI 兼容（显式 CLI 全局入口） | `tests/test_topology_snapshot_isolation.py::test_auto_topology_session_paths_isolated_and_cli_global_explicit`、`::test_topology_flood_cli_from_snapshot_reads_global`；`tests/test_identity_boundary.py::test_cli_compat_paths_remain_explicit` | ✅ |
| S8 | 取消隔离（取消 A 不影响 B） | `tests/test_cancel_registry_lifecycle.py::test_cancel_one_does_not_affect_another`、`::test_late_cancel_does_not_revive_or_pollute_new_request`、`::test_concurrent_create_cancel_release_no_cross_delete` | ✅ |
| S9 | 异常回收（成功/异常/取消/超时） | `tests/test_cancel_registry_lifecycle.py::test_registry_drains_after_many_requests_complete`、`::test_workflow_success_terminal_releases`、`::test_workflow_failure_terminal_releases`、`::test_workflow_cancel_terminal_releases`、`::test_workflow_timeout_terminal_releases`、`::test_run_patrol_own_context_released` | ✅ |

> S5 的真实 MCP 探测：`topology_summary`、`analyze_device_impact`、`analyze_link_impact`、`find_network_path` 在可信 session 为空 + 参数伪造 `B` 时，均被覆盖为空并明确返回「缺少会话标识」；可信 session 为 `A` + 参数伪造 `B` 时，只读 A 的快照（A 无快照返回「本会话还没有拓扑快照」），不读 B。

## 3. Definition of Done 逐项核对

| # | DoD | 状态 | 证据 |
|---|---|---|---|
| 1 | 所有模块级可变对象有作用域/所有者/生命周期/并发保护/共享理由 | ✅ | `docs/audit/global_state_inventory_current.md` §4/§6；Phase 4 注释 |
| 2 | GUI/Workflow 请求均从入口获得冻结身份 | ✅ | `gui/worker.py:485-521`、`core/workflow_engine.py`、`tests/test_gui_identity_boundary.py` |
| 3 | 业务请求路径不再通过 `current()` 推导 session | ✅ | `core/agent.py`、`core/conversation_service.py`、`core/rag.py`；MCP 工具执行路径已由 `require_session` 封闭（P1-01 修复） |
| 4 | MCP 缺失身份时拒绝，不静默回退 | ✅ | 26 个会话类 MCP 工具前置 `require_session`；`tests/test_mcp_session_gate.py` |
| 5 | A/B 并发与 GUI 切换测试通过 | ✅ | 定向 70 项全绿 |
| 6 | A 无快照时不会读取全局旧快照 | ✅ | `tests/test_topology_snapshot_isolation.py` |
| 7 | 会话级文件读写按 session 隔离 | ✅ | `core/auto_topology.py`、`core/topology_flood.py`、`core/topology_repository.py` |
| 8 | workspace 级设备台账仍按 workspace 隔离 | ✅ | `tests/test_global_state_boundaries.py::test_workspace_inventory_key_is_workspace_scoped` |
| 9 | 取消注册表所有终态均能回收 | ✅ | `tests/test_cancel_registry_lifecycle.py` |
| 10 | CLI 全局兼容路径显式、可测试 | ✅ | `cli_*` API 与专项 CLI 测试 |
| 11 | Python 3.14.11 下相关测试、compileall、diff 检查通过 | ✅ | §4.1 |
| 12 | 审计清单与最终代码状态一致 | ✅ | 两份 current 清单 §6 回写，并明确标注计划外新发现 |

## 4. 实际执行命令与原始结果

### 4.1 测试与静态检查

| 命令 | 退出码 | 结果 |
|---|---|---|
| `.venv/Scripts/python.exe -m pytest -q --no-header -p no:warnings --basetemp=<unique> tests/test_isolation_acceptance_matrix.py tests/test_global_state_boundaries.py tests/test_identity_boundary.py tests/test_gui_identity_boundary.py tests/test_gui_topology_isolation.py tests/test_topology_snapshot_isolation.py tests/test_cancel_registry_lifecycle.py tests/test_session_identity_flow.py tests/test_request_context.py` | 0 | 70 passed |
| `.venv/Scripts/python.exe -m pytest -q --no-header -p no:warnings --basetemp=<unique>`（全量，含 integration） | 0 | 992 passed, 1 skipped, 0 failed |
| `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py` | 0 | 无编译错误 |
| `git diff --check` | 0 | 无空白错误（仅 CRLF 提示） |

> 全量回归一度因历史用例遗留未释放的 `RequestContext` 条目污染 S1 绝对数量断言而失败；已为 `tests/test_isolation_acceptance_matrix.py` 补注册表隔离夹具（与 `test_gui_identity_boundary.py` 同口径），**未放宽任何断言**。

### 4.2 启动与桌面端实测

- 命令：`.venv/Scripts/python.exe launcher.py`
- 窗口标题：`NetworkClaw · 网络运维智能助手 - NetworkClaw`；欢迎页正常渲染（侧边栏历史、模型/模式选择、对话区、服务状态栏）。
- MCP 服务端：7 个标识 / 9 个 service 名全部拉起，工具数 `0 → 33`，状态栏「就绪」。
- 服务状态栏红项：本地模型未启动、Ollama 向量不可用、图像识别不可用（环境依赖未就绪，非代码崩溃）。
- 截图留存：`output/gui_startup_check.png`、`output/gui_startup_check2.png`（未跟踪，不入库）。

### 4.3 真实 MCP 与功能点探测

| 命令 | 退出码 | 结果摘要 |
|---|---|---|
| `.venv/Scripts/python.exe -m mcp_tools.client` | 0 | 33 个工具；`query_command_template` 命中 5 条；`search_knowledge` 因 Ollama 未启动返回可读降级文案 |
| 真实 `McpHub` 身份探测（9 个拓扑工具） | 0 | `capture_topology` / `get_topology_snapshot` / `topology_summary` / `validate_topology` / `analyze_redundancy` / `compare_topology_snapshots` / 3 个带必填参数的分析工具，空 session 均返回「缺少会话标识」；伪造身份被可信覆盖 |
| `.venv/Scripts/python.exe -m core.command_guard` | 0 | allow/block 分级正常，`undo`/`reboot`/`reset saved-configuration` 拦截 |
| `.venv/Scripts/python.exe launcher.py --cli --help` | 0 | CLI 参数解析正常 |
| `.venv/Scripts/python.exe tools/kb_consistency.py --json` | 0 | 57 个实验，`mismatched=0` |

## 5. 实测问题与后续处置

Phase 5 实测发现的问题已独立列项至 `MD/reports/functional_issues_checklist.md`。其中 P1-01（MCP 手册/报告工具空身份回退 `.current` 并写盘）与 P1-02（`run_patrol_workflow` 空身份落 `default`）按 FixPlan §7.9 首轮先停等报告；用户已授权纳入下一阶段并**完成修复与复测**，详见 `MD/reports/functional_issues_checklist.md` §4。用户随后授权 P2-01～04、P3-01～02 按同样方式整改：P2-03（横幅冗余）、P2-04（并发启动）、P3-01（身份门禁先于参数校验）、P3-02（台账来源口径 + 迁移/归档 CLI）已修复并回归；P2-01/P2-02 仍属环境阻塞（eNSP Telnet 与本地模型未启动），已固化只读自检 `tools/check_lab_env.py`，未计为通过。详见清单 §5。

## 6. 结论

Phase 4、Phase 5 已完成，FixPlan §5 九场景矩阵在专项覆盖范围内全部通过，两份 current 审计清单已与最终代码对齐。桌面端与真实 9 个 MCP 服务端启动正常、身份隔离在拓扑类工具上已端到端验证。完整设备链路（Telnet 登录 / 命令下发 / 拓扑泛洪）受当前 VM 未开放 eNSP Telnet 端口、本地模型与 Ollama 未启动限制，无法端到端验证，已在问题清单中如实标注为「环境阻塞，未执行」，未写为通过。
