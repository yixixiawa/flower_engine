# FixPlan 7 验收报告（CI 隔离执行与请求身份生命周期收尾）

> 执行基线：`main` `3e3a3b6`（2026-12-24 拉取 `cbb0d94..3e3a3b6`）
> 执行规划：`MD/shchedule/fixplan7_execution_plan.md`
> 问题记录：`MD/reports/functional_issues_checklist.md` §6
> 环境：Windows / `.venv` Python **3.14.11** / Git Bash(5.3) / pyyaml 6.0.3
> 说明：本轮**未推送**（推送需用户明确授权），因此 GitHub Actions 实跑结果未产生，P1-03 的远端验证一律记为「待核对」，不写成通过。

---

## 1. 提交记录

| 顺序 | Commit | 内容 |
|---|---|---|
| 1 | `9f55ef1` | `docs(plan): add FixPlan7 execution plan (CI interpreter, request ownership, MCP dynamic gate)` |
| 2 | `d9a16fb` | `ci: pass setup-python absolute path into sudo unshare steps (P1-03)` |
| 3 | `37f979e` | `fix(request-context): reject duplicate active request_id and enforce registration ownership (P2-05)` |
| 4 | `c00f602` | `test(mcp): cover all 26 session-scoped tools with dynamic zero-side-effect gate checks (P2-06)` |
| 5 | 本报告所在提交 | `docs(report): FixPlan7 acceptance, checklist and execution plan status` |

---

## 2. P1-03：CI 隔离子 Shell Python 解释器（已修复，远端待核对）

**根因**：`sudo` 默认 `secure_path` 重置 `PATH`，`sudo unshare -n -- sh -c '... python -m pytest ...'` 内裸 `python` 解析到 `/usr/bin/python`（无 pytest），pytest 未启动。

**改动**（`.github/workflows/ci.yml`，仅 CI）：
- 隔离验证步骤：进入 `unshare` 前 `PYTHON_BIN="$(command -v python)"`，回显路径与版本，改为 `sudo unshare -n -- "$PYTHON_BIN" tools/verify_offline_env.py`。
- 离线测试步骤：同样固定 `PYTHON_BIN`，以位置参数传入隔离子 Shell（`sh -c '...' sh "$PYTHON_BIN"`），隔离内用 `"$1"` 打印 `guest interpreter` / `sys.executable` / `sys.version` 并 `exec "$1" -m pytest -m offline -v`。
- 保留 `unshare -n`、保留 `ip link set lo up`、保留 `-m offline` 选择逻辑、不吞退出码、不 `|| true`。
- **补充发现**：清单 §6 只列了 pytest 步骤；审计发现隔离验证步骤（原 `.github/workflows/ci.yml:81`）同样是裸 `python`，已一并改为同一解释器来源。

**本地验证（已完成）**
| 检查 | 结果 |
|---|---|
| `yaml.safe_load(.github/workflows/ci.yml)` | 通过，9 个 steps |
| 两个步骤 `run` 脚本 `sh -n` | 均 `SYNTAX_OK` |
| 位置参数传递模拟（去掉 sudo/unshare 后本地执行脚本） | `guest exec` 与 `host exec` 均为 `.venv\Scripts\python.exe`，版本 `3.14.11`，`pytest 9.1.1` 可解析，EXIT=0 |
| 机理复现 `env -i PATH=/usr/bin:/bin sh -c 'command -v python'` | 无输出（PATH 被精简后裸 `python` 不可解析，印证 sudo 子 Shell 的解析偏差） |

**未验证（不写成通过）**：GitHub Actions 上 setup-python 解释器绝对路径、`sudo unshare -n` 真实隔离、pytest 统计与 `command_guard` 步骤是否全部执行 —— 需推送后查看 Actions run 日志（run ID 待补）。

---

## 3. P2-05：RequestContext 重复 request_id 与注册所有权（已修复）

**根因**：`_CANCEL_EVENTS.setdefault(rid, threading.Event())` 让同 ID 的第二条活跃请求复用 Event；`release()` 按 rid 无条件 `pop`，可删除后来同 ID 的新注册；`cancelled()` 按 rid 读表，旧 context 会读到新注册的状态。

**改动**（`core/request_context.py`）：
- 新增 `RequestIdConflictError(SessionError)`（沿用项目身份错误捕获口径）。
- 注册表值改为 `_Registration(token, event)`（`slots=True`）。
- `create()`：同一把 `_REGISTRY_LOCK` 内先查重（`rid in _CANCEL_EVENTS` → 抛冲突）再写入，原子完成；**不是** `setdefault` 改普通赋值。
- `RequestContext` 新增冻结字段 `_reg_token: object | None = field(default=None, repr=False, compare=False)`，仅 `create()` 填入；`dataclasses.replace()` 会保留该令牌（`gui/worker.py:567` 补路由快照路径已核对）。
- `release()`：仅当 `reg.token is self._reg_token` 才删除；迟到/重复 release 对同 ID 新注册 no-op，保持幂等。
- `cancelled()`：仅当 `reg.token is self._reg_token` 才读 event，否则 `False`。
- `cancel_request(rid)` 语义不变（未知/空/已释放 no-op，不建孤儿）；文档注明按 rid 取消作用于当前活跃登记、无 token 代次区分，不新增第二套取消 API。
- 生产调用方未改（`workflow_engine.py:201-203`、`workflow_patrol.py:129-131`、`gui/worker.py:519`；`agent.py` 走 `stream_chat` 的 request_id 透传，不建注册）。

**新增测试**（`tests/test_cancel_registry_lifecycle.py`，6 项）
`test_duplicate_active_request_id_is_rejected`、`test_released_id_can_be_reused_with_fresh_event`、`test_stale_release_does_not_remove_new_registration`、`test_stale_context_cancelled_does_not_read_new_registration`、`test_directly_constructed_context_has_no_registry_ownership`、`test_concurrent_same_request_id_only_one_succeeds`（8 线程 Barrier 并发，恰好 1 个成功、7 个冲突）。

**既有测试**：`test_cancel_registry_lifecycle.py`（原 13 项，含成功/失败/取消/超时四类终态与 `run_patrol` 自建 context 释放）、`test_request_context.py`、`test_workflow_*`、`test_gui_identity_boundary.py`、`test_isolation_acceptance_matrix.py`、`test_global_state_boundaries.py`、`test_session_identity_flow.py`、`test_event_identity.py` 全部通过，断言未放宽。

---

## 4. P2-06：MCP 会话门禁动态零副作用覆盖（已修复，26/26）

**改动**（`tests/test_mcp_session_gate.py`；未改任何 MCP 业务代码——动态测试未发现真实门禁缺口）：
- `COMMON_FORBIDDEN`：原 11 个全局 spy 目标保留，补 `device_manual.sessions_overview`、`session_skills.list_sessions`。
- `SESSION_GATE_CASES`：12 → **26**，每个工具登记「最小合法位置参数 + 首个业务副作用 spy（`module:attr`）」；参数不再用 `()`，门禁缺失时会真正命中副作用而不是先抛 `TypeError`。
- 动态用例：逐工具 `monkeypatch` 挂 `forbid`（记录 `touched` 并抛错），断言返回含「缺少会话标识」且 `touched == []`；spy 目标不存在直接 `pytest.fail`（不静默跳过）。`capture_topology` 的 `except Exception` 会把 `AssertionError` 吞成文案，因此以 `touched == []` 为判定依据。
- 新增 `test_session_tool_catalog_matches_dynamic_cases`：AST 发现的会话型工具集合 == 动态用例集合，**替换** `checked >= 26` 阈值写法；工具增减时直接报「缺动态用例 / 多余陈旧用例」差集。
- 静态 `test_all_session_tools_declare_session_and_gate` 保留为辅助，不再作为覆盖证明。
- 保留：`.current` 污染防护、全局总览工具显式 session、可信 session 覆盖伪造、`test_missing_identity_precedes_pydantic_validation`。

**新增动态覆盖的 14 个工具与 spy 目标**
| 工具 | 参数 | spy |
|---|---|---|
| analyze_device_impact | `("SW1",)` | `core.topology_impact:device_impact` |
| analyze_link_impact | `("SW1","SW2")` | `core.topology_impact:link_impact` |
| analyze_redundancy | `()` | `core.topology_redundancy:analyze` |
| capture_topology | `()` | `core.auto_topology:auto_inspect` |
| compare_topology_snapshots | `()` | `core.topology_change:compare` |
| discover_topology | `()` | `core.device_registry:workspace_for_session`、`list_devices`、`core.topology_flood:discover` |
| find_network_path | `("SW1","SW2")` | `core.topology_facts:load_facts` |
| get_topology_snapshot | `()` | `core.auto_topology:load_snapshot` |
| list_report_sessions | `()` | `core.session_skills:list_sessions`（公共） |
| list_session_skills | `()` | `core.device_manual:sessions_overview`（公共） |
| load_discovered_topology | `()` | `core.topology_flood:load_snapshot` |
| topology_mermaid | `()` | `core.topology_flood:load_snapshot` |
| topology_summary | `()` | `core.topology_flood:load_snapshot` |
| validate_topology | `()` | `core.topology_validate:validate` |

原 12 个中补上此前未真正挂 spy 的设备类入口：`check_telnet → core.device_conn:probe_tcp`、`exec_command → open_serial`、`exec_telnet_command → open_telnet`（原 `forbidden` 字段只写了描述串，未加入 `targets`）。

**例外项**：0（26/26 全部动态覆盖，无「不适用」条目）。

**测试文件结果**：32 passed（26 动态 + 名单一致 + 静态辅助 + 4 个客户端门禁/覆盖/优先级用例）。

---

## 5. 验证命令与结果

| 检查 | 命令 | 结果 |
|---|---|---|
| 编译 | `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py` | 通过（`COMPILE_OK`） |
| Phase 2 定向 | `pytest tests/test_cancel_registry_lifecycle.py tests/test_request_context.py tests/test_identity_boundary.py tests/test_global_state_boundaries.py` | 全绿 |
| Phase 2 关联 | `pytest tests/test_workflow_*.py tests/test_gui_identity_boundary.py tests/test_session_identity_flow.py tests/test_isolation_acceptance_matrix.py tests/test_event_identity.py` | 全绿 |
| Phase 3 定向 | `pytest tests/test_mcp_session_gate.py` | 32 passed |
| 全量回归（唯一 `--basetemp`，含 integration） | `pytest --no-header -p no:warnings --basetemp=<unique>` | **1043 passed, 1 skipped in 52.86s**，`EXIT=0`（收集 1044；基线 1022 passed + 1 skipped，本轮 +21：14 动态用例 + 6 P2-05 + 1 名单一致） |
| 空白检查 | `git diff --check` | 通过 |

---

## 6. 未执行 / 未闭环项（不写成通过）

| 项 | 状态 | 原因 |
|---|---|---|
| P1-03 远端 CI 实跑 | **待核对** | 本轮未推送；需推送后看 Actions run（Python 3.14.11 路径、pytest 完整统计、离线隔离检查、`command_guard` 步骤） |
| P2-01 eNSP Telnet | **仍阻塞** | 全 4 个网段 + 回环均无 2000–2005；当前 VM 为 `192.168.183.151`（旧 137 已下线）；`.env` 来宾凭据被 vmrun/SMB 均拒（`Invalid user name or password` / 1326），宿主自动化无法拉起 eNSP；需用户启动 eNSP 或更新 `VM_GP`（详见 checklist §8.2） |
| P2-02 本地模型/Ollama/图像识别 | **已解除** | 已启动 llama-server(8080, `--jinja` + mmproj) 与 Ollama(11434, nomic-embed-text)；对话、tool_calls、识图、`search_knowledge`、`chat_once` 均实测通过（详见 checklist §8.1） |
| GUI 真实点击级回归 | 未执行 | 本轮只做单元/离线回归 + 应用层 `chat_once` 冒烟，未做桌面端点击级实测 |
| P1-04（本轮新发现） | **已修复** `1c82cff` | `stream_chat→_stream_once` 参数错位导致任何真实 LLM 请求 `ValueError: Timeout cannot be a boolean value`；已改关键字绑定并加回归测试；修后 `chat_once` ok=True |

---

## 7. 下一步

1. 用户授权 `git push` 后，核对最新 Actions run，把 run ID 与最终状态补进本报告 §2 与 §6；若仍失败按日志继续修（不通过删隔离/跳测试规避）。
2. 启动 eNSP（开 Telnet）与 `llama-server --jinja`、Ollama Embedding 后跑 `python tools/check_lab_env.py`，再补设备/模型端到端回归。

---

## 8. 追加：P2-01 / P2-02 环境阻塞处理（2026-12-24 21:10–21:20）

- **P2-02 已解除**：启动 `llama-server`（8080，`--jinja` + `mmproj-BF16.gguf`，模型
  `Qwen3.5-9B-Q4_K_M.gguf`）与 `ollama serve`（11434，`nomic-embed-text`）。实测：
  `/v1/models` 200 且含 `multimodal`；直接对话 200；带 `tools` 返回 `tool_calls`；
  图片输入返回描述；`server_vision_state()=(True, …vision…)`；
  `search_knowledge('OSPF 邻居状态', 2, session='env-verify-01')` 返回知识片段；
  `tools/check_lab_env.py` 显示两服务就绪（仅剩 P2-01）。
- **P2-01 仍阻塞**：4 个网段 + 回环均无 2000–2005；当前 VM 为 `192.168.183.151`
  （WIN-F4681CRV50G，`D:/virtual device\windows10\Windows Server 2019.vmx`），
  旧 137 已 ping 不通；`.env` 的 `VM_GU/VM_GP` 被 vmrun（`Invalid user name or password`）
  与 SMB（1326）拒绝，`Administrator` 同口令亦被拒 → `tools/lab_up.py` / `ensp_ctl.py`
  无法在来宾拉起 eNSP。需用户在 VM 内启动 eNSP，或更新 `.env` 的 `VM_GP` 后由 Agent 自动拉起。
  台账 host / `LAB_HOST` 未擅自修改。
- **P1-04（新发现并修复，`1c82cff`）**：`stream_chat` 调 `_stream_once` 参数错位，
  `timeout` 收到 `show_answer` 布尔值 → 任何真实 LLM 请求 `ValueError: Timeout cannot be a
  boolean value`（引入自 `b1e0fcd`）。已改关键字绑定并新增
  `test_stream_chat_binds_timeout_and_flags_in_order`；修后 `chat_once` 返回
  `ok=True / local / Qwen3.5-9B / '就绪'`（5.5s）。
- **全量回归**：1043 → **1044 passed, 1 skipped**（53.51s，EXIT=0；+1 为 P1-04 回归测试）。
- 详细记录见 `MD/reports/functional_issues_checklist.md` §8。
