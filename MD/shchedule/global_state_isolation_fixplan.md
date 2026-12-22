# Flower Engine 全局状态与会话隔离专项整改方案

> 文档类型：专项 FixPlan（仅规划，不代表已授权实施）  
> 仓库：`yixixiawa/flower_engine`  
> 基线分支：`main`  
> 基线提交：`a08df76fde71d7bb4b2416f333521b4eed01b7df`  
> 计划文件：`MD/shchedule/global_state_isolation_fixplan.md`  
> Python 版本：**固定 Python 3.14.11，不升级、不切换**  
> 当前结论：请求身份传递与运行日志隔离已有改善，但拓扑快照和部分兼容入口仍存在空 session 回退全局状态的风险。本专项目标是封闭这些边界并用并发测试证明隔离，而不是删除所有模块级变量。

---

## 1. 背景与问题定义

Flower Engine 的 GUI 允许用户在多个聊天会话之间切换。每个会话可能拥有独立的拓扑快照、设备上下文、手册、运行日志和报告数据。

必须保证：

- A 会话开始的请求，即使执行期间 GUI 切换到 B，也始终属于 A；
- A 会话不能读取 B 的拓扑、设备上下文、手册、运行日志或报告；
- B 会话不能覆盖 A 会话正在写入的数据；
- MCP 工具和 GUI/Workflow 请求不能因为缺少 session 而静默读取全局文件；
- CLI 的历史兼容能力可以保留，但必须由显式 CLI 入口调用，不能成为业务请求的隐式兜底。

**本专项不把“模块级变量存在”直接判定为 Bug。** 进程级锁、只读常量、无会话数据的 HTTP/Embedding 客户端等可以合理共享。真正需要处理的是身份不明确、会话数据跨域、生命周期不清或业务请求依赖全局当前指针的状态。

## 2. 当前基线判断

以下是本专项启动前已确认的重点，实施前仍须以当前分支源码和调用方为准，不得仅凭本表直接修改。

### 2.1 已有改善，禁止回退

| 位置 | 当前改善 | 本专项要求 |
|---|---|---|
| `core/request_context.py` | 已有冻结的 `RequestContext`，承载 workspace、session、request ID、context version 等身份 | 继续作为请求身份的主要来源 |
| `core/agent.py::_session_drifted()` | 传入 context 时不再因 GUI 当前会话指针变化而改变请求归属 | 保留冻结身份语义 |
| Agent 设备手册上下文 | 已显式使用请求 session | 保持显式传递 |
| Agent 拓扑视觉上下文 | 已通过显式 session 读取 Repository 上下文 | 保持请求身份一致 |
| `core/rag.py` | 运行日志摘要已改为显式 session 参数 | 不得重新引入 current() 回退 |
| `core/run_log.py` | 已移除旧的全局 `_session/_dir/_seq` 指针，写入接口使用显式身份 | 不得恢复全局会话指针 |
| MCP 拓扑查询工具 | 部分入口已通过 `_bootstrap.require_session()` 校验 session | 对照所有拓扑 MCP 入口补齐一致性 |
| `core/device_registry.py` | 设备台账以 workspace 维度组织 | 不要机械改为每个 session 一份库存 |

### 2.2 当前已知残留风险

| 优先级 | 位置 | 已知问题 | 目标 |
|---|---|---|---|
| P1 | `mcp_tools/tools/capture_topology.py::capture_topology()` | session 默认值为空，入口缺少强制身份校验，可能进入全局视觉快照路径 | 在截图、模型调用和文件写入之前拒绝缺失 session |
| P1 | `core/auto_topology.py::_resolve_paths()` | 空 session 仍可能选择全局 `SNAPSHOT_JSON/SNAPSHOT_MD` | 将会话路径与 CLI 全局路径拆开，空 session 不再隐式代表全局模式 |
| P1 | `core/topology_repository.py` | `load_flood/load_vision/flood_path/vision_paths` 等接口的空 session 兼容路径可能回退全局快照 | 区分显式会话 API 与 CLI-only 全局 API |
| P2 | `core/session_skills.py::_pinned/_cache` | 进程级当前会话展示指针与缓存仍存在 | 可以保留 UI/CLI 展示用途，业务请求不得依赖 |
| P2 | `core/agent.py::_session_drifted()` 无 context 分支 | CLI/测试兼容分支仍可能读取当前会话指针 | 明确限定 CLI/测试边界，GUI/Workflow 必须携带 context |
| P2 | `core/request_context.py::_CANCEL_EVENTS` | 进程级 request_id → Event 注册表需要核对终态清理 | 保留取消机制，补全生命周期与清理测试 |
| P2 | `core/auto_topology.py` 全局快照路径常量 | 常量本身不是可变会话状态，但可能被非 CLI 业务路径使用 | 只允许显式 CLI/迁移入口使用 |
| P2 | `core/device_registry.py` | 台账与访问记录持久化位置是 workspace 级 | 验证 workspace 过滤、迁移和并发写边界，不做无依据的 session 化 |

**注意：** 上表是已知问题清单，不是完整审计结果。若基线源码已经变化，必须先核对函数、调用方和测试，再调整本计划；不得为了匹配计划而改写正确代码。

## 3. 专项目标与非目标

### 3.1 必须达到的目标

1. **身份稳定：** 请求创建后，`workspace_id/session_id/request_id/context_version` 在整个调用链中保持一致。
2. **会话隔离：** A/B 并发、交错执行、GUI 中途切换时，读写始终归属请求冻结的 session。
3. **缺失即拒绝：** GUI、Workflow、MCP 等业务入口缺少 session 时返回明确身份错误或明确无数据，不允许静默猜测。
4. **兼容有边界：** CLI 可以显式选择历史全局快照，但 MCP/GUI/Agent 业务请求不能继承 CLI 的全局回退。
5. **状态有所有权：** 每个模块级可变对象必须登记作用域、所有者、生命周期、并发保护和共享理由。
6. **取消可回收：** 请求结束、异常、取消和超时后，取消注册表不会无限增长，也不会影响其他请求。
7. **测试可复现：** 使用真实入口和真实路径证明隔离，不能只测试 helper 函数或依赖测试名称表达正确性。

### 3.2 本专项不做的事情

- 不重写 Agent、RAG、MCP 或 GUI 架构；
- 不将所有函数统一改成接收整个 `RequestContext`；
- 不为了“消灭全局变量”而删除锁、只读常量、基础设施缓存；
- 不把所有状态机械改成 `ContextVar`；
- 不把 workspace 级设备库存错误地改成 session 级；
- 不进行模型更新、蒸馏、训练数据或模型路由改造；
- 不进行与会话隔离无关的代码清理、命名统一或大规模重构。

## 4. 状态归属设计原则

| 状态类别 | 典型内容 | 允许的共享范围 | 约束 |
|---|---|---|---|
| 只读常量 | 枚举、协议常量、固定路径根 | 进程级 | 不得把会话选择结果写入常量或模块变量 |
| 进程级基础设施 | Logger、HTTP Client、Embedding Client | 进程级 | 缓存值不得包含未隔离的用户/session 专属结果 |
| 进程级配置缓存 | 用户配置、能力探测结果 | 进程级 | 必须有明确刷新策略和同步策略 |
| 进程级锁 | 文件写锁、注册表锁 | 进程级 | 锁保护的资源范围必须清楚 |
| UI 展示状态 | `session_skills._pinned/_cache` | UI/CLI 展示层 | 业务请求禁止读取它来推导身份 |
| 请求级状态 | RequestContext、取消 Event | request_id | 请求终态必须清理；不同请求不能互相取消 |
| 会话级状态 | 拓扑快照、会话手册、运行日志、会话历史 | session_id | 所有读写必须显式指定 session |
| 工作区级状态 | 设备台账、工作区配置 | workspace_id | 通过 workspace key/路径隔离，不按聊天会话重复复制 |
| CLI 兼容状态 | 历史全局拓扑快照 | 显式 CLI 入口 | 不得被 MCP/GUI/Agent 请求隐式调用 |

### 4.1 RequestContext 使用约束

- 显式传递冻结的 `RequestContext` 是主路径。
- 深层函数可以接收必要的不可变字段（如 `session_id`、`workspace_id`），不要求无差别传递整个对象。
- 如果调用方同时传入 `context` 与单独的 `session_id`，必须验证二者一致；不能一部分路径使用 context，另一部分路径使用不一致的 sid。
- 不允许在请求执行中重新调用 `session_skills.current()` 推导 session。
- 不允许把 RequestContext 放入模块级可变变量作为“当前请求”。
- `ContextVar` 不是默认修复手段。只有在具体调用链确实需要隐式上下文传播、且线程池/Qt Worker/MCP 子进程边界已被论证后，才可单独提出设计；不能用它掩盖显式身份传递缺口。

## 5. 分阶段实施计划

### Phase 0：全局状态与隐式回退只读审计

**优先级：P0（先审计，暂不修改业务代码）**

目标：刷新旧的全局状态清单，形成基于当前 HEAD 的完整证据。

审计范围：

- `core/`、`gui/`、`mcp_tools/`、`tools/`、`main.py`；
- 模块级赋值、可变容器、单例、缓存、当前指针、注册表、锁、全局路径常量；
- 所有 `session_skills.current()`、`set_session/use_session`、`session or current()`、无 session 的 `load_snapshot/context_for_model/session_dir()` 等调用；
- `RequestContext.create()`、context/session_id 传递、GUI Worker、ConversationService、Agent、MCP client/tool 入口；
- 全局拓扑快照读写与 CLI 兼容入口；
- 取消注册表的创建、取消、释放和异常路径。

建议检索关键词（以实际代码为准，不以命中数量作为验收）：

```text
session_skills.current
set_session(
use_session(
session or
current_session
load_snapshot(
vision_context(
load_flood(
load_vision(
SNAPSHOT_JSON
SNAPSHOT_MD
_CANCEL_EVENTS
RequestContext.create
require_session
```

输出：

- `docs/audit/global_state_inventory_current.md`：全局状态位置与分类；
- `docs/audit/session_fallback_inventory_current.md`：隐式身份回退与全局文件访问路径；
- 在报告中记录基线 SHA、扫描范围、命令原文、命中证据、文件/函数/调用方、影响范围、建议、兼容依赖。

Phase 0 验收：

- 全局可变对象和隐式回退有完整清单；
- 每项有文件路径、符号、调用方、作用域、生命周期、并发保护、修改建议；
- 区分真实请求路径、UI 展示路径、CLI 兼容路径、测试路径；
- 不修改业务代码，不因审计发现直接开始 Phase 1；
- 提交前由用户审阅审计结果并批准后续实施。

### Phase 1：封闭拓扑视觉快照全局回退

**优先级：P1**

主要文件（最终范围由 Phase 0 证据确认）：

- `mcp_tools/tools/capture_topology.py`
- `core/auto_topology.py`
- `core/topology_repository.py`
- `core/agent.py`
- `mcp_tools/tools/get_topology_snapshot.py`
- 对应拓扑 MCP bootstrap 与测试文件

实施要求：

1. `capture_topology()` 在任何截图、模型调用、路径创建和写入前调用 `_bootstrap.require_session()`。
2. 缺少 session 时返回稳定、可识别的身份错误；不能继续调用 `auto_inspect()`。
3. MCP 工具不能通过 `session_skills.current()`、环境变量或 `.current` 文件补齐 session。
4. `auto_topology` 区分会话路径 API 与 CLI 全局路径 API。空 session 不能同时代表“身份缺失”和“选择全局快照”。
5. Repository 区分显式 session 读取与 CLI 全局读取。会话 API 缺失身份时拒绝；CLI API 名称/调用点明确表达全局语义。
6. Agent 只能读取 RequestContext 对应 session 的视觉快照。A 会话没有快照时，即使全局目录存在旧快照，也必须返回 A 无数据，不能读取全局旧文件。
7. 保留必要的 CLI 历史兼容，但由显式 CLI 入口调用并有专项测试。
8. 不增加一层 Wrapper/Adapter 来包住旧的隐式回退逻辑；应由明确的新入口接管并删除不再需要的旧路径。

必须测试：

- MCP capture 缺 session：返回身份错误，且截图/模型/文件写入均未发生；
- A/B 分别捕获：只写入各自 session 路径；
- Agent A/B 读取：只读各自快照；
- A 无快照但全局旧快照存在：A 仍返回无快照；
- 查询拓扑快照的 MCP 入口缺 session：拒绝；
- GUI A 请求执行期间切换到 B：A 的读写路径仍为 A；
- CLI 显式全局读取仍按兼容约定工作。

### Phase 2：统一请求身份传递边界

**优先级：P1**

主要检查点：

- GUI Worker 创建 ask/job 的入口；
- ConversationService；
- Agent 初始化与执行入口；
- MCP client 身份注入；
- Workflow/报告/手册/RAG/拓扑等业务调用方；
- `core/agent.py::_session_drifted()` 的无 context 兼容分支。

实施要求：

1. GUI/Workflow 每个请求在入口冻结 `workspace_id/session_id/request_id/context_version`。
2. ConversationService 不得在请求执行中重新从 UI 当前会话指针推导身份。
3. Agent 有 context 时，全链路以 context 为准；如果另有 sid 参数，必须校验一致。
4. MCP client 对身份字段执行可信注入/覆盖，不能使用 `setdefault` 让模型或调用者提供的伪 session 保留下来。
5. MCP 工具缺少 session 时拒绝；不通过环境变量、`.current` 或 UI 当前指针猜测。
6. `session_skills.current()` 保留给 UI/CLI 展示用途；新增业务代码禁止直接调用。
7. `_session_drifted()` 无 context 分支只允许明确的 CLI/测试兼容路径。GUI/Workflow 正常请求缺 context 应在更早入口失败。
8. 不强制所有函数传递整个 RequestContext；可以传递经过验证的不可变身份字段。

必须测试：

- A/B 并发交错访问 RAG、设备手册、拓扑、日志和报告；
- GUI 在 A 请求执行中切换 B，A 请求身份仍保持 A；
- 将展示层 `.current` 改为 C、环境变量改为 D，A 请求仍只访问 A；
- MCP 缺 session 明确拒绝；
- MCP 调用方尝试伪造 session，可信身份注入覆盖伪造值；
- GUI/Workflow 正常路径必须携带 context；
- CLI 兼容路径单独测试，不污染 GUI 业务路径。

### Phase 3：取消注册表生命周期收敛

**优先级：P2**

主要文件：`core/request_context.py` 与创建/执行/取消 RequestContext 的调用方。

实施要求：

1. 梳理 RequestContext 创建后成功、失败、异常、取消、超时等所有终态路径。
2. 每个终态确保对应 request_id 的取消 Event 被释放。
3. release 后迟到的 cancel 请求不能无意重建已结束请求的 Event。
4. 未知 request_id 的 cancel 语义必须明确。
5. 如果系统支持“先取消、后开始”，必须设计 TTL/清理策略，不能无限保留孤儿记录。
6. 不删除取消注册表本身；它是请求级机制，不等同于 session 当前指针。

必须测试：

- 大量请求完成后注册表规模回落到合理范围；
- 成功、异常、取消、超时均释放；
- A 请求取消不影响 B 请求；
- 已完成请求的迟到取消不污染新请求；
- 并发 create/cancel/release 不产生跨请求误删。

### Phase 4：全局状态分级与兼容边界固化

**优先级：P2**

依据 Phase 0 的最终清单逐项处理：

- 只读常量：保留；
- 进程级基础设施缓存：保留，但验证缓存内容不包含会话专属结果；
- 配置缓存：保留并确认同步/刷新语义；
- 锁：保留，明确只保护进程内还是跨进程资源；
- UI 展示指针：保留展示功能，业务路径禁止读取；
- RequestContext/取消登记：按 request_id 生命周期管理；
- 拓扑、手册、运行日志等会话数据：按 session_id 管理；
- 设备库存、工作区配置：按 workspace_id 管理；
- CLI 全局快照：显式 CLI-only，不允许业务请求触发。

不得为追求“全局变量数量归零”而制造大量小型包装函数、重复缓存或额外状态层。

### Phase 5：隔离验收与审计闭环

**优先级：P0（最终门禁）**

验收场景：

| 场景 | 操作 | 预期 |
|---|---|---|
| A/B 并发 | 两个会话同时发起拓扑、RAG、手册和报告请求 | 数据读写不串会话 |
| GUI 切换 | A 请求运行中切换到 B | A 的请求身份和路径不变 |
| 展示指针污染 | 请求运行中将 UI 当前指针改成 C | A 请求仍属于 A |
| MCP 缺身份 | 删除 session 参数调用会话型工具 | 明确拒绝，不读全局 |
| MCP 伪造身份 | 请求上下文为 A，工具参数伪造为 B | 可信身份覆盖或拒绝冲突 |
| A 无快照 | A 无快照，全局目录有旧快照 | A 不读取全局旧快照 |
| CLI 兼容 | 显式调用 CLI 全局快照入口 | 旧能力按约定保留 |
| 取消隔离 | 取消 A，同时 B 正在执行 | 仅 A 被取消 |
| 异常回收 | 请求在异常/超时路径退出 | 注册表正确清理 |

最终输出：

- 更新 `docs/audit/global_state_inventory_current.md`；
- 更新 `docs/audit/session_fallback_inventory_current.md`；
- 新增 `MD/reports/global_state_isolation_acceptance.md`；
- 如架构文档中的会话隔离描述已过时，更新对应章节，不复制整份审计报告。

最终 Definition of Done：

- [ ] 所有模块级可变对象均有作用域、所有者、生命周期、并发保护和共享理由；
- [ ] GUI/Workflow 请求均从入口获得冻结身份；
- [ ] 业务请求路径不再通过 current() 推导 session；
- [ ] MCP 缺失身份时拒绝，不静默回退；
- [ ] A/B 并发与 GUI 切换测试通过；
- [ ] A 无快照时不会读取全局旧快照；
- [ ] 会话级文件读写按 session 隔离；
- [ ] workspace 级设备台账仍按 workspace 隔离；
- [ ] 取消注册表所有终态均能回收；
- [ ] CLI 全局兼容路径显式、可测试；
- [ ] Python 3.14.11 下相关测试、compileall、diff 检查通过；
- [ ] 审计清单与最终代码状态一致。

## 6. 测试与验证规范

每个 Phase 必须使用与修改范围对应的定向测试，不得仅以全量测试通过代替关键隔离场景。

建议验证命令（根据仓库实际测试布局调整，不得虚构执行结果）：

```powershell
# 固定使用项目 Python 3.14.11 环境
python --version

# Python 编译检查
python -m compileall -q core gui mcp_tools tests

# 定向测试示例
python -m pytest tests/test_request_context.py tests/test_session_identity_flow.py -q --no-header --basetemp=<unique-temp-dir>

# 完整回归（是否执行由阶段授权与环境条件决定）
python -m pytest -q --no-header --basetemp=<unique-temp-dir>

# 差异格式检查
git diff --check
```

注意：

- `-m "not integration"` 只表示排除带 integration 标记的测试，不等于离线测试。
- 测试必须覆盖真实入口、真实路径和并发交错；不能只 mock 掉路径选择后断言 helper 返回值。
- 测试失败不得通过放宽断言、删除测试或改测试名称掩盖。
- 报告必须记录实际命令、退出码、通过/失败/跳过数量；未执行项写“未执行”，不能写“通过”。

## 7. Agent 执行纪律与提交规则

1. **先执行 Phase 0。** Phase 0 只读审计，不修改业务代码。
2. Phase 0 产物提交/交付后停止，等待用户审阅和明确批准。
3. 用户批准后，每次只执行一个 Phase；不得自行连续推进下一阶段。
4. 每个 Phase 开始前列明：基线 SHA、目标文件、真实调用方、阶段边界、测试计划和风险。
5. 每个 Phase 结束后列明：修改文件、删除的旧入口、保留的兼容入口、测试原始结果、未解决问题。
6. 每个 Phase 独立新增 commit；不 amend、不 rebase、不 reset、不 force-push。
7. 默认不推送远端；只有用户在当次明确授权时才推送。
8. 不得修改与本专项无关的模型、数据集、UI 视觉、网络规划算法或其他模块。
9. 若发现计划外 P0/P1 问题，先停止并报告，等待用户决定是否扩展范围。
10. 不得把“删除全局变量数量”作为质量指标；以身份隔离和可验证行为作为验收标准。

## 8. 禁止事项

- 禁止用新的全局 `current_session` 替代旧的 `_session`；
- 禁止把 RequestContext 放入模块级可变变量充当当前请求；
- 禁止把 `threading.local` 当作 asyncio/跨线程请求隔离的默认方案；
- 禁止把 ContextVar 当成自动修复；
- 禁止空 session 静默回退到 default、`.current`、环境变量或全局快照（显式 CLI 兼容入口除外）；
- 禁止 MCP 工具通过 UI 当前会话指针猜测身份；
- 禁止机械地把 workspace 级状态拆成 session 级状态；
- 禁止为了兼容而长期保留两套行为相同的旧/新实现；
- 禁止新增无必要 Wrapper、Adapter、V2、Legacy 层；
- 禁止吞掉身份错误或文件访问异常；
- 禁止把未执行的测试写成通过；
- 禁止未经用户批准推进下一 Phase。

---

## 9. 当前授权状态

- [x] 已允许生成并提交本专项 FixPlan 文档。
- [ ] Phase 0 只读审计实施授权：**待用户确认**。
- [ ] Phase 1 及后续业务代码修改授权：**待 Phase 0 审阅后逐阶段确认**。

**本文件入库不等于业务代码整改授权。** Agent 只能按第 7 节流程执行；当前唯一可启动的后续工作是等待用户批准后开展 Phase 0 只读审计。
