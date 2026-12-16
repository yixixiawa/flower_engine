# Phase 0 — 测试基线与覆盖缺口（2026-12-09）

## 1. 基线执行命令与结果

环境：Windows，项目自带 `.venv`（Python 3.14），基线提交 `d1907a3`。

```bash
# 全量（含 integration）
.venv/Scripts/python.exe -m pytest -q --timeout=120 -p no:warnings \
  --basetemp=".pytest_audit_$(date +%s%N)"
# 结果：520 tests collected，PYTEST_EXIT=0（无失败）

# CI 等价（pytest.ini 标记分层）
.venv/Scripts/python.exe -m pytest --collect-only -m "not integration" -p no:warnings
# 结果：466 tests collected（integration 54 个）

.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py launcher.py
# 结果：COMPILE_OK
```

标记注册见 `pytest.ini`：`integration` / `offline`，`--strict-markers` 已开。
CI（`.github/workflows/ci.yml`）用 `-m "not integration"`。

> 环境坑（非代码问题）：pytest 清理固定 `--basetemp` 目录会触发 safe-delete 钩子
> （>50 文件）导致级联 ERROR。基线必须使用**每次唯一路径**的时间戳目录。

## 2. 测试文件清单（39 个）

| 类别 | 文件 | 数量 |
|---|---|---|
| 工作区 / 会话 | `test_workspace_store.py`(12)、`test_session_skills.py`、`test_gui_session_store.py`、`test_gui_welcome.py`、`test_gui_session_views.py`、`test_gui_workspaces.py`(8)、`test_history_restore.py` | 7 个文件 |
| Agent / 模型 | `test_agent_loop.py`、`test_conversation_service.py`、`test_provider_fallback.py`、`test_providers_and_net.py`、`test_stream_throttle.py`、`test_gui_stream_proxy.py`、`test_worker_error_paths.py`(4) | 7 个文件 |
| 设备 / 命令安全 | `test_device_identity.py`、`test_device_manual.py`、`test_exec_tools.py`、`test_command_guard.py`、`test_command_dispatcher.py`、`test_telnet_session.py` | 6 个文件 |
| 拓扑 | `test_topology_model.py`(12)、`test_topology_flood.py`(50)、`test_topo_extract.py`(integration)、`test_kb_consistency.py`(integration) | 4 个文件 |
| 知识库 / 报告 | `test_rag.py`、`test_template_search.py`、`test_data_report.py`、`test_run_log.py`、`test_session_export.py`、`test_dengbao_rules.py`、`test_compliance_engine.py` | 7 个文件 |
| 基础设施 / GUI 杂项 | `test_mcp_servers.py`、`test_mcp_client_lifecycle.py`、`test_service_coordinator.py`、`test_audit_rotation.py`、`test_paste_store.py`、`test_input_paste.py`、`test_user_config.py`(12) | 7 个文件 |

## 3. 按 fixplan 阶段的覆盖缺口

| 阶段 | 现有覆盖 | 缺口（需在对应阶段补） |
|---|---|---|
| P1 WorkspaceStore | `test_workspace_store.py` 12 例：CRUD、移动、删除回默认、adopt/prune、持久化、坏文件备份、单归属 | 无版本迁移、重复 ID/SID、类型错误、磁盘写失败、并发写测试 |
| P2 设备隔离 | `test_device_identity.py`、`test_telnet_session.py` | 无「两个工作区同名/IP 设备」「A 读不到 B」「迁移后归属」测试 |
| P3 RequestContext | `test_agent_loop.py` 的漂移中止/plan 注入、`test_worker_error_paths.py` 的漂移不污染历史 | 无「A/B 并发请求同时读 Skill/记忆/MCP」「请求取消」测试 |
| P4 TopologyRepository | `test_topology_model.py` 会话过滤、`test_topology_flood.py` 解析与 clamp | 无「两会话不同拓扑互不污染」「工作区维度」「删除会话清快照」测试；识图快照全局注入无测试 |
| P5 ModelRouter | `test_provider_fallback.py`、`test_providers_and_net.py` | 无 LOCAL/API/AUTO 模式测试；无「LOCAL 不发起云端请求」断言 |
| P6 GUI 事件 | `test_gui_stream_proxy.py`、`test_worker_error_paths.py` | 无「A 请求错误/统计/busy/拓扑不显示在 B」测试 |
| P7 Workspace GUI | `test_gui_workspaces.py` 8 例：分组渲染、点头不切会话、新建/删除工作区、移动、删除同步 | 无折叠、拖拽、在线状态、搜索测试 |
| P8-P10 | `test_compliance_engine.py`、`test_data_report.py` | 配置快照/Diff、工作流、影响分析均无测试（对应功能尚未实现） |

## 4. 测试策略约束（fixplan1 §2.1）

- 不允许为通过测试删除原有测试：全部 520 个用例保留。
- 不允许用 Mock 替代全部真实业务测试：现有测试以真实文件 + 临时目录为主，
  Mock 仅用于 LLM/设备连接（离线必需）。
- 每个阶段修改必须有对应测试；P1-P6 的缺口见上表，实施时逐阶段补齐。

## 5. Phase 0 验收判定

| 验收项 | 结果 | 证据 |
|---|---|---|
| 明确每个核心模块职责 | ✅ | `architecture_audit.md` §1 |
| 明确会话/设备数据存储位置 | ✅ | `architecture_audit.md` §3 |
| 明确所有全局拓扑快照入口 | ✅ | `global_state_inventory.md` §2（`topology_discovered.json`、`topology_snapshot.json`、会话副本） |
| 明确 Provider 调用链 | ✅ | `dependency_graph.md` §1/§3；无 LOCAL/API/AUTO 模式 |
| 明确待改文件与依赖 | ✅ | `architecture_audit.md` §2、`dependency_graph.md` §3 |
| 测试基线可复现 | ✅ | 520 collected / exit 0；CI 466 collected |

**Phase 0 通过。按 fixplan1 §2.2 规定，等待用户授权后方可进入 Phase 1。**
