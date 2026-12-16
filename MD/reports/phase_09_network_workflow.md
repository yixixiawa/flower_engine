# Phase 9 阶段报告：网络自动化工作流

- **Commit**：`d1b3f957986aca89900d9ba9db6dc89d33cebfc2`（`feat(workflow): add read-only patrol workflow engine with risk gating and reports`）
- **分支**：`main`（本地 `ahead 5`，Phase 5～9 均未推送，等用户授权）
- **依据**：`MD/shchedule/fixplan2.md` §7（P9-01 ～ P9-06）

## 1. 阶段目标

把散落的 MCP 工具、设备连接、配置快照、拓扑仓库整合成**可执行、可追踪、可验证**的自动化流程；
第一版只开放**只读巡检**，不默认开放生产网络配置写入。

交付物：

1. 统一工作流引擎（创建 / 依赖 / 执行 / 取消 / 超时 / 重试 / 汇总）；
2. 只读巡检流程（台账 → 连通性 → 基础信息 → 配置采集 → 配置 Diff → 拓扑检查 → 报告）；
3. L0/L1/L2/L3/UNKNOWN 五级执行安全策略（等级由「动作效果 + 实际命令」共同决定）；
4. 绑定「动作 + 完整参数 + 请求身份」的一次性人工审批；
5. 报告系统（成功 / 失败 / 未执行三分，不美化失败）；
6. Agent 可调用入口 `run_patrol_workflow`（新 MCP 服务端 `workflow`）。

## 2. 修改前审计

| 项 | 结果 |
|---|---|
| 分支 / 跟踪 | `main` / `main/main`，工作区干净（无未提交修改） |
| 前置提交 | `3aa1c1a`（Phase 8）存在 |
| 基线测试 | **704 tests, failures=0, errors=0, skipped=1**（`--junitxml` 采集） |
| 现有设备台账 | `core/device_registry.list_devices(workspace_id)` / `probe_all()` / `get_device()` |
| 现有连接能力 | `core/device_conn.open_telnet/open_serial`；`core/config_collect` 已能只读拉配置并落快照 |
| 现有配置能力 | `ConfigRepository.save/get/previous`、`config_diff.diff_snapshots`、`config_audit.audit_diff` |
| 现有拓扑能力 | `TopologyRepository.load_flood/flood_meta/check_consistency`（**发现：无会话快照时回落全局快照**） |
| 现有安全闸门 | `core/command_guard`（allow/confirm/block）+ `core/confirmation`（一次性 token） |
| 现有事件体系 | `core/event_identity`（`GuiEvent` 信封）；本阶段引擎用轻量 `on_event` 回调，不引入 Qt |
| 现有 MCP 服务端 | 7 个（knowledge/device-serial/device-telnet/device-manual/data-report/topology/vision），工具 26 个 |
| 结论 | P9 是新增编排层；不重写任何既有模块，只在其上做「动作登记 + 依赖编排 + 安全裁决 + 报告」 |

风险清单（实施前识别 → 全部已在实现中处置）：

1. **按工具名判风险**会把 `read_*` 里藏 `reset saved-configuration` 的情况放过 → 改为「声明效果 + 命令实际分级取较高者」，未登记动作默认 UNKNOWN 拒绝。
2. **审批只记「已确认」布尔值**可被复用到别的目标 → 摘要绑定动作 + 完整参数 + 工作流/步骤/会话身份，一次性、10 分钟过期。
3. **报告美化成「全部完成」** → 报告只读步骤终态，成功/失败/未执行三段独立统计。
4. **全局拓扑快照被当成会话结论**（实测发现）→ 拓扑步骤按物理路径与 `_meta` 校验归属，不可归属即 `skipped`。
5. **超时/取消后线程仍阻塞** → 线程池 `shutdown(wait=False)`，超时立即返回结论，取消后不再启动新步骤。

## 3. 修改文件清单

**新增（7 个核心模块 + 1 个 MCP 服务端 + 1 个工具 + 6 个测试文件）**

| 文件 | 职责 |
|---|---|
| `core/workflow_types.py` | 数据模型与状态机：`WorkflowSpec/WorkflowStep/StepResult/WorkflowResult`、风险常量、终态不可逆 |
| `core/workflow_risk.py` | 动作效果登记表 `ACTION_EFFECTS`、`assess()`（声明 + 命令取较高）、`authorize()`（L0/L1/L2/L3/UNKNOWN 出口） |
| `core/workflow_approval.py` | 审批凭据：sha256(动作+参数+身份)、一次性 consume、过期、跨进程文件存储、拒绝机器身份自批 |
| `core/workflow_engine.py` | 执行引擎：拓扑排序、依赖未满足即 skip、失败终止/部分完成、取消、单步与整体超时、重试、事实汇总 |
| `core/workflow_actions.py` | 7 个巡检动作（台账/连通性/基础信息/配置采集/差异/拓扑/报告），全部只读且命令二次过 `command_guard` |
| `core/workflow_patrol.py` | 只读巡检工作流定义 + `run_patrol()`（跑完用完整结果重写报告）+ `summarize()` |
| `core/workflow_report.py` | 报告构建/渲染/落盘（Markdown + JSON），失败与未执行分列，配置正文不入报告 |
| `mcp_tools/workflow_server.py` | 新 MCP 服务端（注册中心） |
| `mcp_tools/tools/run_patrol_workflow.py` | Agent 工具：`run_patrol_workflow(devices, session, timeout)` |
| `tests/test_workflow_engine.py` | 15 例：正常/失败终止/部分完成/取消/超时/重试/缺 handler/校验/并发隔离/审批接线/终态不可逆/共享上下文 |
| `tests/test_workflow_risk.py` | 11 例：L0/L1/L2/L3/UNKNOWN、声明不可洗白、命令分级、注册校验 |
| `tests/test_workflow_approval.py` | 13 例：绑定/一次性/参数不符/动作步骤不符/作用域/过期/自批拒绝/坏 token/清理/摘要稳定 |
| `tests/test_workflow_patrol.py` | 9 例：完整巡检/二次比对基线/全离线仍出报告/采集失败不终止/全局快照不冒用/设备过滤/依赖图 |
| `tests/test_workflow_report.py` | 8 例：失败不记成功/部分完成/十个章节/pending 处理/变更块/建议对应问题/落盘/摘要长度 |
| `tests/test_mcp_workflow_tool.py` | 4 例：session 参数存在（可信注入）/设备列表解析/异常不外抛/无报告提示 |

**修改**

| 文件 | 改动 |
|---|---|
| `mcp_tools/__init__.py` | `SERVERS` 增加 `workflow` |
| `mcp_tools/client.py` | `DEFAULT_SERVERS` 增加 `workflow` 服务端 |
| `NetworkClaw.spec` | hiddenimports 增加 7 个 `core.workflow_*` + `mcp_tools.workflow_server` + `tools.run_patrol_workflow` |
| `tests/conftest.py` | 隔离 `workflow_approval.ROOT` 与 `workflow_report.ROOT` |
| `tests/test_mcp_servers.py` | 注册 `workflow` 服务端清单；工具总数 26 → 27 |
| `.gitignore` | 忽略 `data/workflow_reports/`、`data/workflow_approvals/` |
| `docs/mcp_tools.md` | 新增 workflow_server 段（本地文档，`docs/` 未入库） |

## 4. 设计决策

1. **动作必须登记效果，否则 UNKNOWN 拒绝**
   `ACTION_EFFECTS` 是白名单：新增动作不登记就跑不起来。等级 = max(声明效果, 参数中命令的 `command_guard` 分级)，所以「声明只读但塞 `reboot`」得到 L3，声明无法洗白实际内容。
2. **L1 只在 `lab_mode` 下放行**
   L1 表示「隔离环境里的低风险验证」。工作流不显式声明 `lab_mode=True` 时一律 `lab_required` 拒绝——比「有审批就放行」更保守。
3. **审批落盘而非进程内字典**
   MCP 服务端是独立子进程，GUI/主进程发的审批在子进程里必须查得到。凭据文件含 `digest`、作用域、`used_at`，`consume()` 在同一把文件锁内完成「校验 + 标记已用」。`approver` 为 agent/model/llm 等机器标识时直接拒绝。
4. **报告步骤允许「前置未执行」**
   新增 `WorkflowStep.run_on_skipped`。只有报告步骤打开：采集全挂了也必须出报告，把「哪一步没跑、为什么」写清楚；否则运维拿不到任何结论。
5. **配置采集 `on_failure="continue"`**
   巡检的价值在于「哪台设备没采到」。采集失败不终止流程，配置 Diff 记 `skipped`，拓扑与报告继续，整体结论 `partial`。
6. **不重复泛洪拓扑**
   巡检只读本地快照，不触发 `discover_topology`（泛洪会改设备 MAC 表/耗时）。快照年龄 > 24h 记 `stale_snapshot` 风险提示。
7. **引擎不引 asyncio**
   设备通道是阻塞 IO，引入第二套并发模型得不偿失。顺序执行 + 线程池等待超时 + `RequestContext` 取消事件即可满足 P9 要求。
8. **报告不嵌配置正文**
   只写哈希、行数、差异块与脱敏证据，避免报告成为口令泄漏渠道（脱敏复用 Phase 8 `config_text.mask_line`）。

## 5. 具体实现

### 5.1 引擎执行流（P9-01、P9-03）

```
validate() → order()（Kahn，成环即拒绝）
for step in order:
    abort_reason?          → skipped（"已因步骤 X 失败终止"）
    ctx.cancelled()?       → cancelled
    整体超时?              → skipped + failed
    依赖非 OK?             → skipped（run_on_skipped 的报告步骤例外）
    risk.assess → 需要审批则 consume(token) → authorize
    L2 无 token / L3 / UNKNOWN → blocked（终止，整体 blocked）
    执行（重试 + 单步超时）
    FAILED 且 on_failure=abort → 后续全部 skipped，整体 failed
工作流状态：blocked > cancelled > failed/partial > ok
```

`facts` 只汇总 `OK` 步骤的输出；`report_path` 从任一步骤输出里提取。

### 5.2 巡检动作（P9-02）

| 步骤 | 动作 | 做什么 | 失败语义 |
|---|---|---|---|
| inventory | `inventory` | `list_devices(workspace_id)`，可按名称/IP 过滤 | 指定设备都不存在 → 失败终止 |
| connectivity | `connectivity` | `probe_all()`（TCP/串口枚举，不下发命令） | 全离线不算失败 |
| facts | `device_facts` | `display/show version`（逐条过 command_guard，非 allow 即拦截） | 无在线设备 → `skipped`；全失败 → 失败 |
| configs | `config_collect` | `collect_and_save(trigger="workflow")`，失败不落库 | 单台失败记录，全失败 → 失败（continue） |
| diff | `config_diff` | 最新快照 vs `previous()`，`diff_snapshots` + `audit_diff` | 无基线 → 明确写「无比较基线」 |
| topology | `topology_check` | 读本地泛洪/视觉快照 + `check_consistency` | 无快照/归属不符 → `skipped` |
| report | `report` | 构建并落盘 Markdown + JSON | 写盘失败 → 步骤失败 |

### 5.3 安全出口（P9-04、P9-05）

| 等级 | 含义 | 出口 |
|---|---|---|
| L0 | 只读 | 直接执行 |
| L1 | 测试/隔离环境低风险验证 | 仅 `lab_mode=True` 放行，否则 `lab_required` |
| L2 | 写操作 | 需要 `issue()` 发放的一次性凭据，参数改一个字符即 `params_mismatch` |
| L3 | 高危 | 拒绝（即使带审批、即使实验模式） |
| UNKNOWN | 未登记 / 命令缺失 | 拒绝（`unknown_denied`） |

### 5.4 报告（P9-06）

固定 10 节：执行范围、设备列表、执行步骤、成功步骤、失败步骤、未执行步骤、配置变化、
拓扑变化、风险提示、建议处理措施。`counts` 同时给出 `success / failed / skipped / blocked /
unsuccessful`，任何「失败」都不会进入 `success`。

### 5.5 Agent 入口

`run_patrol_workflow(devices="", session="", timeout=900)`：
`session` 由客户端可信注入（模型伪造无效）；工具层吞掉所有异常转成文本，不打断 Agent 循环。

## 6. 新增测试

**60 个新测试函数**（6 个文件），覆盖 fixplan2 §7.5 的 10 条要求：

| 要求 | 用例 |
|---|---|
| 1 正常工作流完整执行 | `test_normal_workflow_runs_in_dependency_order`、`test_patrol_happy_path_produces_full_report` |
| 2 某步失败正确终止 | `test_failed_step_aborts_and_dependents_are_skipped`、`test_step_failure_with_continue_keeps_other_branches` |
| 3 取消正确停止 | `test_cancel_stops_remaining_steps`、`test_cancel_before_start_marks_everything_cancelled` |
| 4 两个工作流不串线 | `test_two_workflows_do_not_mix_context`、`test_all_steps_share_the_same_request_context` |
| 5 L0 不产生写入 | `test_l0_read_action_is_allowed`、`test_l0_stays_l0_with_readonly_command_parameter` |
| 6 L2 未审批不能执行 | `test_l2_requires_approval_even_if_approver_missing`、`test_l2_step_blocked_without_approval_then_allowed_with_token` |
| 7 L3 必须拒绝 | `test_l3_denied_even_with_approval` |
| 8 UNKNOWN 默认拒绝 | `test_unknown_action_denied_by_default`、`test_command_action_without_command_is_unknown` |
| 9 审批与参数不一致拒绝 | `test_params_mismatch_is_rejected`、`test_action_and_step_mismatch_rejected`、`test_scope_mismatch_rejected` |
| 10 报告区分成功/失败/跳过 | `test_report_never_counts_failed_or_skipped_as_success`、`test_markdown_contains_all_required_sections` |

额外覆盖（超出 §7.5 但属于 §7.6 验收口径）：单步超时 / 重试上限 / 缺 handler 不崩 /
定义成环拒绝 / 终态不可逆 / 全局拓扑快照不冒用 / 采集失败仍出报告 / 机器身份不能自批 / 凭据一次性与过期。

## 7. 定向测试结果

```
pytest tests/test_workflow_*.py tests/test_mcp_workflow_tool.py tests/test_mcp_servers.py
79 tests, failures=0, errors=0, skipped=0, 3.44s
```

其中 6 个新文件 60 例全绿；`test_mcp_servers` 校验了新服务端装配与 27 个工具总数、
跨服务端无重名。

## 8. 全量测试结果

```
pytest（全量，--junitxml 采集）
765 tests, failures=0, errors=0, skipped=1, 32.39s
```

基线 704 → 765（+61 = 60 个新用例 + workflow 服务端的参数化装配用例）。

其它门禁：

- `python -m compileall core mcp_tools gui tests` → OK
- `git diff --check` → 无空白问题
- 敏感信息扫描（`sk-*` / `AKIA*` / `password = "..."`）→ 无命中
- 运行期产物已清理（`data/workflow_reports/`、`data/workflow_approvals/`），并加入 `.gitignore`

## 9. 遗留问题

1. **GUI 尚无巡检入口**：本阶段只做 Agent 工具；GUI 侧建议后续在「配置」页签旁加「一键巡检」按钮（复用 `workflow_patrol.run_patrol` + `EventType` 事件回包）。
2. **GUI 只能与上一版比较配置**（Phase 8 遗留）：引擎已支持任意两版 `previous(before=...)`，GUI 未开放选择。
3. **工作流删除后配置快照归属未迁移**（Phase 8 遗留）：`config_snapshot` 无 `reassign_workspace`，删工作区后旧快照留在原目录（物理隔离仍在，只是归属标签过期）。
4. **审批发放侧未接 GUI**：`workflow_approval.issue()` 已可用，但还没有「审批对话框」；当前 L2 步骤只能由脚本/测试发放凭据后执行。
5. **取消无法中断已进入阻塞 IO 的处理函数**：Python 无安全强杀，引擎只能保证「取消后不再启动新步骤、尽快返回」。真实设备读超时由 `device_conn` 的 timeout 兜底。
6. **`workflow_reports` 无保留策略**：每次巡检生成一份 md+json，长期会累积；建议后续按工作区保留最近 N 份（参照 `ConfigRepository.delete_expired`）。
7. **Agent 尚未接入配置快照/工作流系统提示词**：模型目前只能通过工具调用触发巡检，不会在系统提示里看到「上次巡检结论」。

## 10. 验收表

| 验收条件（§7.6） | 结论 | 证据 |
|---|---|---|
| Workflow Engine 可执行完整流程 | ✅ | `test_patrol_happy_path_produces_full_report`（7 步全 OK） |
| 所有步骤继承 RequestContext | ✅ | 引擎只传同一对象；`test_all_steps_share_the_same_request_context` |
| 工作流可取消 | ✅ | `test_cancel_stops_remaining_steps` / 整体状态 `cancelled` |
| 工作流失败状态准确 | ✅ | `test_failed_step_aborts_*`、`test_report_never_counts_failed_or_skipped_as_success` |
| 风险等级正确执行 | ✅ | `tests/test_workflow_risk.py` 11 例（含声明不可洗白） |
| 审批绑定实际操作内容 | ✅ | `test_params_mismatch_is_rejected` 等 5 例 |
| 只读巡检流程完整 | ✅ | 7 步依赖图 + `test_spec_matches_plan_dependency_graph` |
| 报告可以追溯 | ✅ | 报告含 workflow_id / request_id / 步骤状态 / 时间 / 报告路径 |
| 全量回归通过 | ✅ | 765 passed, 0 failed, 0 error |

## 11. Git Commit

```
d1b3f957986aca89900d9ba9db6dc89d33cebfc2
feat(workflow): add read-only patrol workflow engine with risk gating and reports
21 files changed（9 新增模块/工具 + 6 新增测试 + 6 修改）
```

未推送：本地 `main...main/main [ahead 5]`（Phase 5/6/7/8/9），按 fixplan2 §2.5 等用户授权后统一 push。

## 12. 下一阶段依赖（Phase 10：拓扑影响分析）

Phase 10 可直接复用的本阶段产出：

- `WorkflowEngine` + `StepContext`：拓扑分析工具可作为 `analyze_*` 动作登记（效果 `read`）后进入工作流；
- `workflow_risk.ACTION_EFFECTS`：新增分析类动作只需 `register_effect(..., "read")`；
- `workflow_approval`：若后续要开放「变更后校验」，审批凭据机制已就绪；
- `workflow_report`：拓扑影响报告可复用「成功/失败/未执行三分 + 风险 + 建议」结构；
- `action_topology_check` 的归属校验逻辑：`TopologyRepository.flood_path/meta` 判归属，
  正是 P10-01「校验快照归属 / 拒绝元数据不一致」的现成实现路径；
- 已知缺口：`core/topology_model.py` 只有节点层级与链路，没有接口/VLAN/子网/路由模型，
  P10-02 需要在 `TopologyRepository` 之上补图模型（不要另起一套存储）。
