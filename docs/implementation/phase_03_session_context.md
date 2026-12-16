# Phase 3 阶段报告 — SessionContext 请求级隔离

> 提交：`7876eab6260e3202700cb643b9a59e390f5e1d26`（`refactor(session): introduce immutable request context`）
> 日期：2026-12-09
> 计划来源：`MD/shchedule/fixplan1.md` §Phase 3

## 1. 本阶段目标

彻底消除运行中 Agent 对「全局当前会话指针」（`session_skills._pinned` / `session/.current`）的依赖：
GUI 当前会话只负责展示，不再决定/改变运行中请求的身份。每个请求在启动时创建一份
**不可变 RequestContext**，后续 Skill、MCP 工具、设备记忆、取消检查全部继承它。

## 2. 修改文件清单

| 文件 | 变更 |
|---|---|
| `core/request_context.py`（新增） | 不可变 `RequestContext` + 请求取消 registry |
| `core/agent.py` | 接收 context、冻结身份、注入/工具/取消检查全部走冻结值；新增 `RequestCancelled` |
| `core/conversation_service.py` | `run()` 增加 `context` 参数并透传；meta 回填 request_id/context_version/workspace_id |
| `core/device_manual.py` | `context_for_model()` 增加 `session` 参数并贯穿 list/read；消除全局指针串味 |
| `gui/worker.py` | 每次提问创建 RequestContext；`cancel_request()` 入口；finally 释放；meta 合并 |
| `gui/main_window.py` | 提交 ask 任务时带 `workspace_id`，让请求冻结正确工作区 |
| `NetworkClaw.spec` | hiddenimports 加入 `core.request_context` |
| `tests/test_request_context.py`（新增） | 9 个 Phase 3 隔离测试 |
| `docs/Invoke_MAP.md` | 调用链补充 request_context 及 context 参数说明（docs 仅本地） |

## 3. 修改内容（根因导向）

### 3.1 审计定位的真实串味点
Phase 0 审计 `global_state_inventory.md` §2 已记录：
- `agent._session_skill_context()` 调用 `device_manual.context_for_model()` **未传 session**；
- `_mentioned_manual_context()` 调用 `full_manual_context()` **未传 session**。

两者内部都回落 `session_skills.current()`。后果：A 会话的请求正在跑，用户切到 B，
下一轮系统提示词会把 **B 会话**的设备技能摘要 / SKILL.md 全文注入 **A 的请求**，
模型据此得出错误结论；命令历史也可能写到错误会话。这是真实可复现的跨会话污染，
不是理论风险。

### 3.2 RequestContext（不可变身份）
```python
@dataclass(frozen=True)
class RequestContext:
    workspace_id: str
    session_id: str
    request_id: str          # uuid4，唯一
    context_version: int     # 进程内单调递增
    device_id: str = ""
```
- `create()` 为唯一入口：workspace_id 缺省时由 `device_registry.workspace_for_session(session)`
  反查，查不到落 `default`（沿用 Phase 2 规则，绝不隐式访问「全局设备」）。
- 取消状态按 `request_id` 存模块级 registry（`threading.Event`，惰性创建），
  `cancel()` / `cancel_request()` 不改 frozen 对象本身。

### 3.3 全链路冻结
- `run_agent()` 新增 `context`：有 context 时，局部变量 `sid` / `ws_id` 从它取值，
  其后所有会话相关读写只引用这两个局部变量，不再回头读全局指针。
- 系统提示词：`_session_skill_context(session=sid)`、`_mentioned_manual_context(query, session=sid)`。
- 工具调用：`_call_tool` 把 `session=sid`、`workspace_id=ws_id` 作为可信参数注入，
  覆盖模型伪造值；`hub.call_tool(..., session=sid)`。
- `ConversationService.run()` 透传 context；`worker._ask()` 每次提问创建一份，
  GUI 侧工作区归属随任务提交一并冻结。
- **旧路径兼容**：未传 context 的 CLI / 批量实验 / 老测试，`_session_drifted()` 仍回落
  `.current` 指针比对，行为与 Phase 2 完全一致（`test_session_drift_aborts_before_any_round`
  等原测试全部保留并通过）。

### 3.4 会话切换语义变更（符合 fixplan 验收）
- 旧：GUI 切会话 → 全局指针变 → 运行中请求被 `SessionDrifted` 中止。
- 新（携带 context 时）：GUI 切会话只改展示层，**不影响运行中请求身份**；
  请求继续用冻结的 sid 完成、写回原会话。仅显式 `cancel_request()` 才会中止，
  且抛 `RequestCancelled`（区别于会话切换），不写 history、不发 answer_done，
  不污染模型上下文。

## 4. 新增接口

| 接口 | 说明 |
|---|---|
| `RequestContext.create(session, workspace_id=None, device_id="", request_id="")` | 创建不可变请求身份 |
| `RequestContext.cancel() / cancelled() / release() / as_dict() / scope` | 取消、查询、释放、序列化、作用域标签 |
| `cancel_request(request_id)` | 按 ID 取消（模块级，GUI 线程安全） |
| `AgentWorker.cancel_request(request_id)` | GUI 侧取消入口 |
| `run_agent(..., context=)` / `ConversationService.run(..., context=)` | context 透传 |
| `device_manual.context_for_model(..., session="")` | 显式会话作用域（兼容缺省） |

## 5. 兼容性处理

- **公开接口**：run_agent / ConversationService.run 均为**新增可选参数**，旧调用签名不变。
- **旧数据/旧调用**：无持久化格式变更；无 context 的调用全部走旧路径。
- **异常层级**：`RequestCancelled(SessionDrifted)`，worker 原有 `except SessionDrifted`
  仍能兜住；Phase 3 在前面加专门分支做区分日志。
- **拓扑**：自动识图 / 泛洪快照仍读全局文件——按 fixplan 属 **Phase 4** 范围，
  本阶段不越界修改（见 §9）。

## 6. 新增测试

`tests/test_request_context.py`（9 个）：
1. `test_context_is_frozen_and_has_unique_ids` — frozen 不可改、request_id/version 唯一
2. `test_context_defaults_workspace_from_session` — workspace 由 session 反查
3. `test_cancel_one_request_does_not_affect_another` — 取消 A 不影响 B
4. `test_interleaved_requests_keep_own_session_on_tools` — 交错请求工具参数不串线
5. `test_gui_switch_session_does_not_change_running_request` — 切会话不改运行中身份
6. `test_skill_injection_uses_frozen_session_not_global` — 技能摘要来自冻结 session
7. `test_manual_fulltext_uses_frozen_session` — SKILL.md 全文来自冻结 session
8. `test_cancel_request_aborts_only_that_request` — 取消后不调模型、不影响其它请求
9. `test_concurrent_requests_one_cancelled_other_completes` — 并发下 A 取消、B 完成

## 7. 测试执行命令

```bash
.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tests tools main.py
git diff --check
.venv/Scripts/python.exe -m pytest tests/test_request_context.py -q
.venv/Scripts/python.exe -m pytest tests/test_gui_workspaces.py tests/test_request_context.py tests/test_agent_loop.py tests/test_conversation_service.py -q
.venv/Scripts/python.exe -m pytest --basetemp=<唯一路径> -q
```

## 8. 测试结果

| 项目 | 结果 |
|---|---|
| 编译（core/gui/mcp_tools/tests/tools/main） | 通过 |
| `git diff --check` | 通过 |
| 密钥明文扫描 | 无命中 |
| Phase 3 专用测试 | 9 passed |
| 定向测试（GUI/Agent/Conversation/Context） | 43 passed |
| **全量回归** | **548 passed, 1 skipped（EXIT=0）** |

> 说明：全量测试每次使用唯一 `--basetemp`，规避 safe-delete 钩子对固定目录的拦截。

## 9. 遗留问题

1. **拓扑全局快照**（Phase 4）：`auto_topology.context_for_model()`、`topology_flood.load_snapshot()`
   仍无 session/workspace 参数；A 识图结论可能进入 B 的系统提示词。fixplan 明确由 Phase 4
   的 TopologyRepository 统一处理，本阶段未越界。
2. **工具层缺省回落**：`create_device_manual` / `list_device_manuals` 等在直接 CLI 调用、
   未传 session 时仍回落 `current()`。Agent 路径已通过可信注入覆盖，不构成运行期串味；
   若需彻底移除回落，应在 Phase 6 GUI 事件绑定阶段连同工具签名一起收敛。
3. **run_log 全局会话**：日志按全局 `_session` 归档，多请求并发时序号可能串行化；
   不影响业务数据隔离（Skill/历史已按 sid 冻结），属日志模块独立议题。

## 10. 是否满足验收条件

| 验收项 | 结论 |
|---|---|
| 梳理 .current / _pinned 所有读写 | 已完成（见 Phase 0 审计 + 本阶段代码） |
| 建立不可变 RequestContext | 已完成（frozen dataclass + 唯一工厂） |
| Agent 启动时创建、工具继承 | 已完成（run_agent / _call_tool / hub 可信注入） |
| Skill / 设备记忆显式传 session | 已完成（context_for_model / full_manual_context 显式 session） |
| 请求 ID / 上下文版本 | 已完成（uuid4 + 单调递增） |
| 请求取消机制 | 已完成（按 request_id 的 Event registry，互不影响） |
| 会话切换不改变运行中身份 | 已完成（测试 5 覆盖） |
| 不删除原有测试 | 全部保留，含漂移中止旧测试 |

**结论：Phase 3 验收条件满足。**

## 11. 下一阶段依赖

Phase 4（TopologyRepository 统一）需以本阶段的 `RequestContext` 作为 `load_topology /
save_topology / discover_topology / get_topology_snapshot` 的作用域参数来源，
把全局拓扑快照迁移到 workspace/session 维度。

## 12. Git Commit Hash

`7876eab6260e3202700cb643b9a59e390f5e1d26`
