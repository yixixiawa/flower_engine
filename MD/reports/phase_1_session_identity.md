# FixPlan6 Phase 1 阶段报告：Session 身份传递完整化

- 基线 SHA：`efac36a5da67de53aa6e681038a90316386f246f`
- 分支：`main`
- 报告状态：定稿，随本阶段 commit 入库
- 执行依据：`MD/shchedule/fixplan6_execution_plan.md` Phase 1 + `MD/shchedule/fixplan6.md` Phase 1

---

## 1. 目标与验收口径

RequestContext 是冻结请求的唯一身份来源；请求执行过程中不得再用
`session_skills.current()` 重新推导身份。GUI 切会话只改展示层指针，正在跑的
请求保持原 session / request / workspace。

验收（执行方案 Phase 1）：
1. 7 类检查清单全部识别，Phase 1 责任项全部处理，业务执行路径零隐式全局回退；
2. 阶段边界（S5）：不改 `core/run_log.py`、不删 `set_session()`；
3. 每个兼容接口有边界注释 + 测试；
4. 全链路身份一致性测试通过（字段一致，不强制对象 `is`，S2）。

---

## 2. 七类会话归属调用清单（只读审计结论）

| # | 检查对象 | 已知位置 | 本阶段处理 | 责任阶段 |
|---|---|---|---|---|
| 1 | `session_skills.current()` | agent.py:372 / data_report.py:129,151 / device_manual.py:624,691 / rag.py:210 | 业务路径改显式身份；展示文案保留并标注 | Phase 1（本阶段）|
| 2 | `run_log.set_session()` | session_skills.py:156 / worker.py:526 | **只识别不改**，登记迁移方案 | Phase 2 |
| 3 | 运行日志摘要 | rag.py:184 `_run_log_digests()` | 改为必填 `session_id`，删除内部 current() | Phase 1（本阶段）|
| 4 | 手册目录路径 | device_manual.py:80,89,153,472,624,691 | 统一 `_resolve_session` 一次解析，CLI 兼容标注 | Phase 1（本阶段）|
| 5 | 报告归属 | data_report.py:129,151 | 增 `current_session` 显式来源，MCP 工具透传冻结身份 | Phase 1（本阶段）|
| 6 | MCP 建档/列举 | create_device_manual.py:77 / list_device_manuals.py:58 / _manual_common.py:15 | 路径从已解析 session 派生；where() 标注展示层 | Phase 1（本阶段）|
| 7 | 拓扑快照配置 | topology_flood.py / topology_model.py 的 SNAPSHOT_PATH | **只识别不改** | Phase 3 |

### 阶段边界核验（S5）
- `git diff --name-only | grep core/run_log.py` → 无输出，确认本阶段未触碰 run_log.py；
- `session_skills.use_session()` 内 `run_log.set_session(sid)` 同步逻辑原样保留；
- 上述 #2 / #7 的迁移方案写入本报告「遗留问题」，不在本阶段实施。

---

## 3. 改动清单与调用方证据（§0.6 硬约束）

| 文件 | 改动 | 旧实现调用方证据 | 新入口是否接管 |
|---|---|---|---|
| `core/rag.py` | `_run_log_digests(session_id)` 必填；`load_chunks/build_index` 透传；删内部 current() | 调用方：agent.py `_builtin_search_knowledge`、mcp search_knowledge.py、CLI `__main__`、tests/test_rag.py、tests/test_session_skills.py | 全部改为显式传 session_id，无残留无参业务调用 |
| `core/agent.py` | `_builtin_search_knowledge(query, top, session_id)`；`_call_tool` 内置检索传冻结 sid | 调用方：`_call_tool`、tests/test_agent_loop.py | 已透传 sid |
| `core/device_manual.py` | 新增 `_resolve_session()` 唯一解析点；manual_path/history_path/context_for_model/mentioned_devices/list_manuals 统一走它 | 调用方：agent.py、device_registry.py、topology_model.py、MCP 手册工具、CLI | 全量接管；空 session 仅 CLI/展示层回退 |
| `core/data_report.py` | `collect(..., current_session=None)`；is_current 基于显式来源 | 调用方：MCP workflow_report_overview/export、CLI、tests/test_data_report.py | MCP 工具显式透传 session；CLI 回退标注 |
| `core/session_skills.py` | `_pinned`/`current()` 标注展示层边界 | 调用方：全库（已审计，见上表） | 保留兼容，不改行为 |
| `mcp_tools/tools/_manual_common.py` | `where()` 标注展示层专用 | 4 个手册工具 | 文案用途，不影响身份 |
| `mcp_tools/tools/create_device_manual.py` | 建档路径从 `_resolve_session` 派生 | 测试 test_device_identity.py | 已接管 |
| `mcp_tools/tools/list_device_manuals.py` | 列举目录从 `_resolve_session` 派生 | 测试 test_device_identity.py / test_session_skills.py | 已接管 |
| `mcp_tools/tools/search_knowledge.py` | 增 `session` 参数透传 build_index | client.py 可信注入、tests/test_mcp_servers.py | 已接管 |
| `mcp_tools/tools/workflow_report_overview.py` | collect 传 current_session=session | 测试 test_data_report.py | 已接管 |

**Wrapper/Adapter/V2/Legacy 新增数：0**。本次只新增一个内部解析函数
`_resolve_session`（不是包装旧实现的适配层，而是把原先分散的 4 处重复解析收敛为
一处），符合 §0.6 第 4 条。

---

## 4. 测试矩阵（全部通过）

新增 `tests/test_session_identity_flow.py`（8 项）：

| # | 测试 | 覆盖点 |
|---|---|---|
| 1 | `test_run_log_digests_isolated_by_explicit_session` | A/B 交错，摘要只取各自 session；空身份返回空不回退 |
| 2 | `test_frozen_request_paths_survive_pinned_switch` | 冻结请求的 skill/manual 路径不随 _pinned 切换改变 |
| 3 | `test_manual_read_write_history_and_context_share_one_session` | 手册读写/历史/上下文注入归属一致 |
| 4 | `test_mcp_manual_tools_write_to_frozen_session` | MCP 建档/列举写入正确会话，不串展示层 |
| 5 | `test_mcp_where_is_display_only` | where() current() 仅为文案 |
| 6 | `test_cli_compat_boundaries` | CLI 空身份不取摘要；报告留空回退展示层 |
| 7 | `test_full_chain_identity_consistent` | Worker→Service→Agent→MCP，身份字段逐跳一致（S2 不断言 is）|
| 8 | `test_builtin_search_knowledge_uses_frozen_session` | Agent 内置检索用冻结 sid，不读展示层 |

适配既有测试：`test_agent_loop.py`（fake_builtin 增 session_id 参数）、
`test_rag.py` / `test_session_skills.py`（`_run_log_digests` 改为显式 session 调用）。

### 测试结果
| 口径 | 命令 | 结果 |
|---|---|---|
| 定向测试 | `pytest tests/test_session_identity_flow.py ...` | 8 passed，EXIT=0 |
| 完整回归 | `pytest -q --no-header --basetemp=<unique>` | 918 passed / 1 skipped，EXIT=0 |
| 非集成回归（CI 口径，非「离线测试」）| `pytest -m "not integration" --junitxml ...` | tests=819 / failures=0 / errors=0 / skipped=1，EXIT=0 |
| 编译检查 | `python -m compileall -q core gui mcp_tools tests` | EXIT=0 |
| 差异检查 | `git diff --check` | EXIT=0 |
| 敏感扫描 | 本次改动文件 grep AKIA/LTAI/sk-/password/api_key | 0 命中 |

> 注：S4——上述「非集成回归」仅表示未打 integration 标记，**不保证无网络**，不称为
> 「离线测试」；真离线机制属 Phase 6 子项 6a/6b，本阶段未涉及。

---

## 5. 遗留问题与责任边界

1. **`run_log.set_session()`（清单 #2）**：`session_skills.use_session()` 与
   `gui/worker.py:526` 仍保留全局日志会话切换。按 S5 属 Phase 2 范围：
   Phase 2 将删除 run_log 的 `_session/_dir/_seq` 全局，改为
   `log_step/log_call` 必填 `session_id/request_id`，届时移除这两处调用。
   本阶段只标注、未删除，**迁移责任：Phase 2**。
2. **拓扑快照 SNAPSHOT_PATH（清单 #7）**：两处常量 + CLI 兜底仍存在，
   属 Phase 3「拓扑入口统一」，本阶段未触碰。**迁移责任：Phase 3**。
3. **MCP `search_knowledge` 新增 session 参数**：为可审计的 schema 变更，
   `docs/mcp_tools.md` 的参数表可能需要同步（属文档维护，不阻塞测试）。

---

## 6. 未推送提交保护（§0.5）

- 基线 HEAD `efac36a` 之前的历史提交均已保护，本阶段只新增提交，未使用
  reset / rebase / checkout -- / force push。
- 登记事实：基线 `efac36a`（commit message「1」）是一次把历史阶段报告
  （27 个 MD/reports 与 docs/implementation 文件）批量入库的提交。该提交在
  本阶段开始前已存在，本阶段未修改、未改写其历史。
- 本阶段 commit 后本地领先远端，默认**不推送**；推送需用户显式授权。

---

## 7. 入库核验（§0.7）

本报告写入 `MD/reports/phase_1_session_identity.md`。提交前核验：
`git diff --cached --name-only` 须能列出本报告路径；未列出则不得提交。
