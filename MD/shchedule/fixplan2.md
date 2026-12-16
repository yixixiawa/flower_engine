# NetworkClaw 后续阶段实施规章与整改方案（Phase 5～10）

> 文档性质：后续阶段总执行规范
> 适用项目：NetworkClaw
> 前置阶段：Phase 1～4
> 计划范围：Phase 5～10
> 执行原则：单阶段实施、独立验收、逐阶段授权、禁止越界修改
> 核心目标：完成模型路由、请求事件隔离、工作区管理、配置审计、网络自动化和拓扑影响分析。

# 一、总体目标

Phase 1～4 已经建立了以下基础能力：

1. WorkspaceStore：工作区数据可靠性与持久化。
2. DeviceRegistry：设备身份与工作区隔离。
3. RequestContext：请求级身份冻结与取消机制。
4. TopologyRepository：拓扑快照的统一管理入口。

后续阶段不应重新设计上述模块，而应以它们作为基础，逐步完善 NetworkClaw 的整体架构。

最终目标：

```
NetworkClaw
│
├── Workspace Layer
│   ├── WorkspaceStore
│   ├── DeviceRegistry
│   └── Workspace Isolation
│
├── Request Layer
│   ├── RequestContext
│   ├── Request Lifecycle
│   ├── Request Cancellation
│   └── Event Correlation
│
├── Model Layer
│   ├── ModelRouter
│   ├── Local Provider
│   ├── API Provider
│   └── Auto Routing
│
├── Network Data Layer
│   ├── TopologyRepository
│   ├── ConfigRepository
│   ├── Device Inventory
│   └── Audit History
│
├── Agent Layer
│   ├── Network Skills
│   ├── MCP Tools
│   ├── Network Workflows
│   └── Validation Engine
│
└── GUI Layer
    ├── Workspace Management
    ├── Request Management
    ├── Model Selection
    ├── Configuration Diff
    └── Topology Visualization
```

# 二、全阶段执行规章

以下规章对 P5～P10 全部生效。

## 2.1 阶段授权

1. 每次只允许执行一个 Phase。
2. 未得到用户明确授权，不得开始下一个 Phase。
3. Agent 不得自行扩大当前 Phase 的修改范围。
4. 如果发现后续阶段的问题，只能登记问题，不得提前修改。
5. 如果发现当前阶段依赖缺失，必须暂停并报告，不得通过绕过依赖继续开发。
6. 每个阶段必须先阅读总体设计、对应 fixplan、前置阶段报告和相关源代码。

## 2.2 修改前审计

每个 Phase 开始前，Agent 必须：

- 检查当前 Git 分支和工作区状态。
- 确认前一阶段提交已经存在。
- 检查是否有未提交修改。
- 阅读当前模块实际实现，不得仅根据报告推断代码状态。
- 搜索所有相关函数的调用位置。
- 梳理公开接口、内部接口和兼容调用。
- 记录现有测试数量与执行结果。
- 输出当前阶段的修改范围和风险清单。

发现用户未提交的修改时，不得覆盖、重置或自动清理。

## 2.3 代码修改规章

- 优先小范围修改，不进行无关重构。
- 新增参数优先使用可选尾部参数，避免破坏旧接口。
- 作用域信息必须显式传递，禁止在业务逻辑中重新读取全局当前会话。
- 所有异步请求必须保留自己的 request_id。
- 不得使用静默异常处理掩盖业务失败。
- 持久化操作必须定义失败行为和恢复行为。
- 任何跨工作区操作都必须经过明确的权限与归属校验。
- 不允许将测试 Mock 当作真实业务实现。
- 不允许通过删除旧测试、降低断言或跳过失败用例实现测试通过。

## 2.4 测试规章

每个阶段必须执行：

1. Python 编译检查。
2. Git diff 空白检查。
3. 阶段专用测试。
4. 受影响模块定向回归。
5. 全量测试。
6. 敏感信息扫描。
7. Git diff 审查。

不得只报告新增测试通过而省略全量回归结果。

Windows 本机验证遵循现有开发约定：

- gofmt
- go build
- go vet
- go test -c（只编译，不执行）
- npm run build
- compileall
- secret scan

不得在 Windows 本机执行 Go 测试二进制。需要实际执行的 Go 测试转移到 Debian VM。

## 2.5 Git 规章

每个阶段完成后：

- 仅提交当前 Phase 的相关文件。
- Commit 信息明确标识阶段和修改目的。
- 不得混入下一阶段的未完成修改。
- 不得擅自 amend、force push 或重写历史。
- 阶段报告必须记录完整 Commit Hash。
- 用户未授权时，不得自动推送远程仓库。

## 2.6 阶段交付格式

每个 Phase 必须生成对应报告：

```
MD/
└── reports/
    ├── phase_05_model_router.md
    ├── phase_06_gui_event_identity.md
    ├── phase_07_workspace_gui.md
    ├── phase_08_config_snapshot.md
    ├── phase_09_network_workflow.md
    └── phase_10_topology_impact.md
```

报告至少包含：

1. 阶段目标。
2. 修改前审计。
3. 修改文件清单。
4. 设计决策。
5. 具体实现。
6. 新增测试。
7. 定向测试结果。
8. 全量测试结果。
9. 遗留问题。
10. 验收表。
11. Git Commit Hash。
12. 下一阶段依赖。

# 三、Phase 5：ModelRouter 模型路由体系

## 3.1 阶段目标

建立统一的模型路由管理模块，解决当前 Local Provider、API Provider 和 fallback 之间缺少明确策略的问题。

目标是让 NetworkClaw 能够根据用户指定模式、任务类型和模型可用状态选择模型，同时保证本地模式不会意外访问云端。

## 3.2 核心模式

### LOCAL

只允许使用本地模型。

规则：

- 只能选择本地 Provider。
- 本地模型不可用时返回明确错误。
- 不允许 fallback 到 API。
- 不允许在异常处理分支中自动调用云端模型。
- 不允许偷偷修改用户当前模型配置。

### API

只允许使用已配置的 API Provider。

规则：

- 不自动切换到 LOCAL。
- API 配置缺失时返回明确错误。
- API 请求失败时按当前 Provider 的重试策略处理。
- 不得把 API Key、Token 等敏感信息写入日志。

### AUTO

由 ModelRouter 决定使用本地模型还是 API 模型。

需要综合：

- 用户默认偏好。
- 模型是否可用。
- 任务复杂度。
- 上下文长度要求。
- 工具调用能力。
- 用户是否允许云端处理。

AUTO 不代表可以无条件使用云端。

如果用户设置了禁止云端处理，即使模式为 AUTO，也必须禁止 API 路由。

## 3.3 建议架构

```
Agent
  │
  ▼
ModelRouter
  │
  ├── LOCAL
  │    └── LocalProvider
  │
  ├── API
  │    └── APIProvider
  │
  └── AUTO
       ├── TaskClassifier
       ├── CapabilityResolver
       ├── AvailabilityChecker
       └── ProviderSelector
```

建议新增：

```
core/
├── model_router.py
├── model_policy.py
├── model_capability.py
└── model_selection.py

tests/
├── test_model_router.py
├── test_model_policy.py
└── test_model_fallback.py
```

具体文件应以现有项目目录为准，避免为了符合示例结构而制造重复模块。

## 3.4 具体整改任务

### P5-01：Provider 调用统一入口

- 检查现有 `providers.py`。
- 梳理所有直接调用 Provider 的位置。
- 建立统一 ModelRouter。
- Agent 不再自行决定 Provider fallback。
- 保留原有 Provider 实现，尽量通过适配层接入。

验收：所有 Agent 模型调用经过统一路由入口。

### P5-02：模型模式策略

- 增加 LOCAL、API、AUTO 三种运行模式。
- 模式必须能够持久化。
- 明确全局默认模式和单次请求覆盖规则。
- 请求启动时冻结模型路由配置，避免运行中切换影响正在执行的请求。

验收：请求运行期间，GUI 修改模型设置不改变当前请求的路由策略。

### P5-03：模型能力识别

建立模型能力描述：

```
{
    "provider": "local",
    "model": "example-model",
    "capabilities": {
        "chat": True,
        "tool_calling": True,
        "vision": False,
        "json_mode": True
    },
    "max_context": 32768
}
```

能力字段必须来自实际 Provider 配置或经过验证的模型信息，不允许只根据模型名称推断能力。

### P5-04：AUTO 路由

根据任务需求和能力匹配结果选择 Provider。

路由必须有明确的选择理由，便于调试。

不要求第一版实现复杂的模型评分系统。先保证策略可解释、可测试。

### P5-05：失败与 fallback

必须区分：

- Provider 不可用。
- 认证失败。
- 请求超时。
- 上下文超限。
- 模型不支持工具调用。
- API 限流。
- 用户禁止云端。

禁止将所有异常统一视为可以 fallback 的错误。

### P5-06：敏感数据保护

- API Key 不进入模型提示词。
- API Key 不写入日志。
- 请求路由日志记录 Provider 和 Model，不记录凭据。
- 如果请求包含用户明确禁止外传的数据，AUTO 也不得自动转发云端。

## 3.5 测试要求

必须覆盖：

1. LOCAL 正常选择本地模型。
2. LOCAL 模型不可用时失败，不调用 API。
3. API 正常选择 API Provider。
4. API 不可用时不自动回退 LOCAL。
5. AUTO 能根据能力选择 Provider。
6. 用户禁止云端时 AUTO 不访问 API。
7. 请求运行期间修改 GUI 模式不改变已冻结路由。
8. API Key 不出现在异常日志。
9. 不支持工具调用的模型不能被误选为工具执行模型。
10. 超时、限流和认证错误分别处理。

## 3.6 验收条件

- 所有 Agent 模型调用统一经过 ModelRouter。
- LOCAL 硬隔离云端。
- API 模式不自动使用本地模型。
- AUTO 选择过程可解释。
- 请求路由配置在请求启动时冻结。
- 失败类型有明确区分。
- 原有 Provider 功能不退化。
- 新增测试全部通过。
- 全量回归通过。

# 四、Phase 6：GUI 事件身份与请求生命周期隔离

## 4.1 阶段目标

彻底解决 GUI 异步事件可能跨 Session、跨 Workspace、跨 Request 更新界面的问题。

Phase 3 已经引入 RequestContext，但 GUI 的所有异步事件还需要完成统一身份绑定。

本阶段重点不是重新实现 RequestContext，而是让 GUI 正确使用它。

## 4.2 目标事件模型

每个事件必须携带：

```
{
    "request_id": "uuid",
    "workspace_id": "workspace-id",
    "session_id": "session-id",
    "event_type": "answer_done",
    "timestamp": "...",
    "payload": {}
}
```

实际项目可以使用 dataclass 或现有 Signal 类型，不强制使用上述字典结构。

## 4.3 事件范围

必须审计：

- answer_started
- answer_done
- error
- cancelled
- tool_started
- tool_finished
- progress
- stats
- token_update
- busy_changed
- request_finished

所有实际存在的事件都需要纳入清单，不得因为示例没有列出就忽略。

## 4.4 具体整改任务

### P6-01：事件身份统一

- 所有 Worker 事件携带 request_id。
- 所有事件保留 workspace_id 和 session_id。
- 事件发出时使用创建 Worker 时冻结的 RequestContext。
- 不允许事件处理阶段再读取全局当前 Session。

### P6-02：GUI 事件过滤

GUI 收到事件后必须判断：

- request_id 是否仍然有效。
- Session 是否仍存在。
- Workspace 是否仍存在。
- 事件是否属于当前展示界面。

不能简单地用当前 Session ID 过滤所有事件，因为用户切换 Session 后，旧请求仍可能合法完成并写回原会话。

需要区分：

1. 请求结果的持久化。
2. 当前界面的展示更新。
3. 全局统计更新。

三者的作用域不同。

### P6-03：请求状态机

建议定义：

```
CREATED
   │
   ▼
RUNNING
   ├── COMPLETED
   ├── FAILED
   └── CANCELLED
```

终态不可逆。

不允许：

- COMPLETED 后又收到 RUNNING。
- CANCELLED 后又覆盖为 COMPLETED。
- A 请求结束时清除 B 请求的 busy 状态。
- 旧请求错误事件覆盖新请求的错误状态。

### P6-04：取消行为

- Stop 按钮只能取消指定 request_id。
- 取消 A 不影响 B。
- 取消后清理对应请求资源。
- finally 必须释放请求注册信息。
- GUI 必须恢复正确状态。
- 重复取消必须幂等。

### P6-05：并发统计

检查以下状态是否仍然存在全局变量串线：

- 当前 Token 数量。
- 当前请求耗时。
- 当前工具调用状态。
- 当前错误状态。
- 当前 busy 状态。

需要明确哪些统计属于单请求，哪些属于整个 Workspace，哪些属于应用级。

### P6-06：兼容调用收敛

结合 Phase 3 遗留问题：

- 检查 `session_skills.current()`。
- 检查 `session/.current`。
- 检查 CLI 和 MCP 工具的无 Session 回落。
- 检查 `run_log` 的全局 `_session`。
- 检查设备手册的默认 Session 读取路径。

对于兼容入口：

- 保留必要的 CLI 兼容能力。
- Agent 请求路径必须显式传递作用域。
- 无法确认作用域的写操作应拒绝或要求显式指定。
- 不允许为了兼容旧接口而恢复跨 Session 读取。

`run_log` 如果需要进行独立存储架构重构，应先登记影响范围，不得借本阶段无边界改写日志系统。

## 4.5 测试要求

1. A 请求运行期间切换到 B。
2. A 请求完成后写回 A。
3. A 请求取消时 B 正常运行。
4. A 请求异常不覆盖 B 的状态。
5. A 请求结束不清除 B 的 busy 状态。
6. 旧请求事件不覆盖新请求界面。
7. 已删除 Session 的迟到事件不会创建错误数据。
8. 重复取消不会导致异常。
9. 多请求同时更新 Token 统计时数据不串线。
10. 所有事件都能追溯到 request_id。

## 4.6 验收条件

- 所有异步事件身份完整。
- GUI 不依赖全局 Session 指针判断请求身份。
- 请求状态机终态不可逆。
- 取消机制按 request_id 工作。
- 旧事件不会污染新请求。
- 并发请求状态相互独立。
- 原有 GUI 行为保持兼容。
- 全量回归通过。

# 五、Phase 7：Workspace GUI 与生命周期管理

## 5.1 阶段目标

完善 Workspace 的 GUI 管理能力，使 Workspace 不再只是简单的会话分组，而成为真正可管理的网络环境边界。

本阶段不重新设计 WorkspaceStore 的底层存储结构。

## 5.2 功能范围

Workspace GUI 至少支持：

- 创建工作区。
- 修改工作区名称。
- 切换工作区。
- 查看工作区会话。
- 查看工作区设备。
- 查看工作区拓扑。
- 移动 Session。
- 移动 Device。
- 删除 Workspace。
- 查看 Workspace 数据摘要。

## 5.3 具体整改任务

### P7-01：工作区管理界面

建立独立的 Workspace 管理入口。

展示：

- Workspace 名称。
- Workspace ID。
- Session 数量。
- Device 数量。
- 最近更新时间。
- 当前是否激活。

### P7-02：切换 Workspace

切换时必须：

1. 确认当前活动请求的处理策略。
2. 切换 WorkspaceStore.active_workspace_id。
3. 更新 Session 列表。
4. 更新 Device 列表。
5. 更新拓扑视图。
6. 更新工作区相关状态。

不得将旧 Workspace 的设备和拓扑短暂显示在新 Workspace 中。

### P7-03：删除 Workspace

沿用现有数据保留原则：

- 不删除 Session 本体。
- Session 按既定策略归属 default。
- 设备数据必须有明确的迁移或保留策略。
- 拓扑快照必须更新归属元数据。
- 删除失败时不能造成一半数据迁移、一半数据丢失。

删除前必须展示影响范围。

### P7-04：移动 Session

移动 Session 时必须：

- 校验源 Workspace。
- 校验目标 Workspace。
- 更新 Session 归属。
- 更新关联拓扑元数据。
- 确保设备身份归属正确。
- 不允许跨 Workspace 误读历史数据。

### P7-05：移动 Device

- 使用 DeviceRegistry 的工作区级 API。
- 不能通过修改显示名称完成迁移。
- 必须保留设备身份和历史关联。
- 迁移失败必须回滚或给出明确恢复方案。

### P7-06：GUI 异常体验

处理 Phase 1 遗留问题：

- 工作区保存失败提示去重。
- 连续失败时不重复弹出大量对话框。
- 展示失败原因。
- 提供重试入口。
- 不得在写入失败后假装切换成功。

## 5.4 测试要求

1. 创建 Workspace。
2. 修改名称。
3. 切换 Workspace。
4. 删除当前 Workspace。
5. 删除非当前 Workspace。
6. 移动 Session。
7. 移动 Device。
8. 删除过程中发生异常。
9. 工作区切换期间存在活动请求。
10. GUI 不显示其他 Workspace 的设备与拓扑。

## 5.5 验收条件

- Workspace 管理功能完整。
- 切换后数据展示正确。
- 删除行为符合数据保留策略。
- Session 与 Device 迁移正确。
- 拓扑归属保持一致。
- 写入失败可见且可恢复。
- 不存在跨 Workspace 界面残留。
- 全量回归通过。

# 六、Phase 8：网络配置快照与 Diff 审计

## 6.1 阶段目标

建立网络设备配置快照与差异比较体系。

这是 NetworkClaw 从设备查看工具向网络运维管理工具发展的重要基础。

本阶段只负责配置采集、版本存储、差异分析和审计展示，不自动执行配置变更。

## 6.2 核心数据结构

建议配置快照至少包含：

```
{
    "snapshot_id": "uuid",
    "workspace_id": "workspace-id",
    "session_id": "session-id",
    "device_id": "device-id",
    "vendor": "vendor-name",
    "platform": "platform-name",
    "collected_at": "...",
    "config_hash": "sha256",
    "source": "ssh",
    "content": "...",
    "metadata": {}
}
```

字段应根据现有设备模型调整，不得重复建立另一套设备身份系统。

## 6.3 具体整改任务

### P8-01：ConfigRepository

建立配置快照统一入口：

- 保存配置快照。
- 读取指定版本。
- 获取最新版本。
- 列出历史版本。
- 删除过期快照。
- 按 Workspace / Session / Device 查询。

所有配置快照必须带有归属信息。

### P8-02：配置采集

- 复用已有设备连接能力。
- 区分运行配置和启动配置。
- 记录采集来源。
- 记录采集时间。
- 记录设备型号和系统版本。
- 采集失败时不得保存伪造的空配置。

### P8-03：配置标准化

在不改变原始配置的情况下，提供标准化副本用于比较。

例如：

- 去除无意义的行尾空格。
- 统一换行符。
- 识别时间戳等动态字段。
- 保留原始配置用于审计。

不得直接修改原始配置内容。

### P8-04：Diff 引擎

支持：

- 两个快照之间的文本 Diff。
- 新增配置。
- 删除配置。
- 修改配置。
- 设备版本差异。
- 配置摘要。

必须区分真实配置变化与采集噪声。

### P8-05：安全审计

检测可能存在的配置风险：

- 弱口令相关配置。
- 不安全的管理协议。
- 不必要的管理面开放。
- ACL 配置变化。
- VLAN 变化。
- 路由配置变化。
- 管理访问策略变化。
- 配置中出现的敏感信息。

敏感配置在 GUI 和报告中必须脱敏。

### P8-06：历史记录

每个快照都必须能追溯：

- 操作来源。
- 采集时间。
- 设备身份。
- Workspace。
- Session。
- 操作者或触发任务。
- 快照版本。

## 6.4 测试要求

1. 同一设备多次采集生成不同快照。
2. 相同配置不产生虚假的配置变化。
3. 配置 Diff 正确识别新增、删除和修改。
4. 不同 Workspace 同名设备互不读取。
5. 配置快照损坏时安全失败。
6. 敏感信息脱敏。
7. 历史版本查询正确。
8. 删除设备不意外删除其他设备快照。
9. 采集失败不覆盖有效快照。
10. 原始配置始终保留。

## 6.5 验收条件

- 配置快照具有统一 Repository。
- 所有快照具备完整归属信息。
- 原始配置不可被标准化过程破坏。
- Diff 能识别配置变化。
- 敏感配置正确脱敏。
- 历史版本可追溯。
- 无跨 Workspace 数据访问。
- 全量回归通过。

# 七、Phase 9：网络自动化工作流

## 7.1 阶段目标

建立 Agent 可调用、可追踪、可验证的网络自动化工作流。

本阶段重点是将现有 MCP Tools、Skills、设备连接能力和配置审计能力整合成可执行流程。

第一版以只读巡检和受控验证为主，不默认开放生产网络配置写入。

## 7.2 工作流架构

```
User Request
     │
     ▼
Workflow Planner
     │
     ▼
Workflow Executor
     │
     ├── Device Discovery
     ├── Device Inventory
     ├── Health Check
     ├── Config Collection
     ├── Config Diff
     ├── Topology Discovery
     └── Compliance Check
     │
     ▼
Validation Engine
     │
     ▼
Workflow Report
```

## 7.3 工作流定义

每个 Workflow 必须定义：

- workflow_id。
- workspace_id。
- session_id。
- request_id。
- workflow_name。
- steps。
- timeout。
- retry_policy。
- approval_policy。
- execution_status。
- result。

所有步骤继承同一个 RequestContext，不允许在执行中途重新读取全局 Session。

## 7.4 具体整改任务

### P9-01：Workflow Engine

建立统一执行引擎：

- 创建任务。
- 执行步骤。
- 记录状态。
- 管理依赖。
- 支持失败终止。
- 支持取消。
- 支持结果汇总。

### P9-02：只读巡检流程

实现：

1. 读取设备台账。
2. 检查设备连通性。
3. 采集设备基础信息。
4. 采集配置。
5. 检查配置变化。
6. 检查拓扑状态。
7. 生成巡检报告。

### P9-03：任务依赖

支持任务步骤依赖：

```
设备清单
   │
   ▼
连通性检查
   │
   ▼
基础信息采集
   │
   ├── 配置采集
   │      │
   │      ▼
   │   配置 Diff
   │
   ▼
拓扑检查
   │
   ▼
报告生成
```

某个必要步骤失败时，不能继续生成声称完整的结果。

### P9-04：执行安全策略

建议沿用项目已有的分级操作思路：

- L0：只读操作。
- L1：仅允许测试数据或隔离环境中的低风险验证。
- L2：上传、删除、修改等操作必须经过审批。
- L3：高风险操作拒绝执行。
- UNKNOWN：默认拒绝。

具体等级必须以实际工具风险分类为准，不能只根据工具名称判断。

### P9-05：人工审批

对于需要审批的步骤：

1. Agent 生成操作计划。
2. 展示目标设备和操作内容。
3. 展示潜在影响。
4. 用户确认。
5. 执行器重新验证审批上下文。
6. 执行操作。
7. 保存审计记录。

审批必须绑定操作摘要、目标设备和请求身份，不能只依赖一个通用的“已确认”标记。

### P9-06：报告系统

报告至少包含：

- 执行范围。
- 设备列表。
- 执行步骤。
- 成功步骤。
- 失败步骤。
- 未执行步骤。
- 配置变化。
- 拓扑变化。
- 风险提示。
- 建议处理措施。

不得把失败步骤标记为成功。

## 7.5 测试要求

1. 正常工作流完整执行。
2. 某一步骤失败时正确终止。
3. 用户取消时正确停止。
4. 同时执行两个 Workflow 时上下文不串线。
5. L0 操作不允许产生写入。
6. L2 操作未经审批不能执行。
7. L3 操作必须拒绝。
8. UNKNOWN 操作默认拒绝。
9. 审批与实际操作参数不一致时拒绝。
10. 报告正确区分成功、失败和跳过。

## 7.6 验收条件

- Workflow Engine 可执行完整流程。
- 所有步骤继承 RequestContext。
- 工作流可取消。
- 工作流失败状态准确。
- 风险等级正确执行。
- 审批绑定实际操作内容。
- 只读巡检流程完整。
- 报告可以追溯。
- 全量回归通过。

# 八、Phase 10：拓扑影响分析与网络变更评估

## 8.1 阶段目标

在已有 TopologyRepository 基础上，建立网络拓扑分析和影响评估能力。

目标不是单纯显示拓扑，而是让 Agent 能够回答：

- 某台设备发生故障会影响哪些设备？
- 某条链路中断可能影响哪些业务区域？
- 某个 VLAN 或网段变化可能影响哪些连接？
- 某台核心设备变更前需要检查哪些依赖？
- 网络变更后拓扑是否与预期一致？

本阶段先实现分析与评估，不自动批准生产网络变更。

## 8.2 核心数据模型

拓扑分析必须明确：

- Node：设备节点。
- Edge：链路关系。
- Interface：设备接口。
- VLAN：二层网络。
- Subnet：三层网络。
- Route：路由关系。
- Dependency：设备或链路依赖。
- Observation：发现依据与时间。

不能只依靠设备名称推断拓扑关系。

每条边应尽量记录来源、发现时间、置信度和验证状态。

## 8.3 具体整改任务

### P10-01：拓扑数据校验

在拓扑分析之前：

- 校验快照归属。
- 校验设备身份。
- 检查孤立节点。
- 检查重复节点。
- 检查非法边。
- 检查缺失接口。
- 检查过期数据。

### P10-02：拓扑图模型

建立统一图模型，优先复用现有拓扑结构。

需要支持：

- 节点查询。
- 邻接查询。
- 路径查询。
- 子图提取。
- 连通分量分析。
- 设备依赖查询。

### P10-03：故障影响分析

输入：

- 设备 ID。
- 接口 ID。
- 链路 ID。

输出：

- 直接邻接设备。
- 可能受影响设备。
- 关联网段或 VLAN。
- 依赖路径。
- 分析依据。
- 数据置信度。

必须区分：

- 已确认影响。
- 推测影响。
- 数据不足，无法判断。

### P10-04：网络变更影响分析

对变更前后的拓扑进行比较：

- 新增设备。
- 删除设备。
- 新增链路。
- 删除链路。
- 接口关系变化。
- VLAN 变化。
- 路由变化。

生成变更影响报告。

### P10-05：路径与冗余分析

分析：

- 关键设备是否存在单点故障。
- 核心链路是否存在冗余路径。
- 关键节点失效后网络是否仍然连通。
- 网络分区是否可能形成。
- 关键设备是否存在过度依赖。

不能仅凭拓扑图中存在两条边就认定存在有效冗余，还需要考虑链路独立性、设备独立性和实际转发条件。

### P10-06：Agent 分析接口

向 Agent 提供结构化工具：

- `analyze_device_impact`
- `analyze_link_impact`
- `compare_topology_snapshots`
- `find_network_path`
- `analyze_redundancy`
- `validate_topology`

工具名称可以根据现有 MCP 规范调整。

所有工具必须继承 RequestContext，并从 TopologyRepository 获取数据。

## 8.4 测试要求

1. 正常拓扑连通性分析。
2. 节点故障影响范围分析。
3. 链路故障影响范围分析。
4. 孤立节点识别。
5. 重复节点识别。
6. 不同 Workspace 拓扑互不访问。
7. 不同 Session 拓扑互不污染。
8. 快照元数据不一致时拒绝分析。
9. 数据过期时降低置信度或拒绝给出确定结论。
10. 冗余路径分析能识别单点故障。
11. 拓扑变化前后 Diff 正确。
12. 分析结果能够追溯到实际数据来源。

## 8.5 验收条件

- 拓扑数据校验完整。
- 图模型可供统一分析。
- 支持设备和链路影响分析。
- 支持网络变更比较。
- 支持冗余和单点故障分析。
- 分析结论带有依据与置信度。
- 过期或错误归属数据不会被当作可信结果。
- Agent 可以调用分析工具。
- 全量回归通过。

# 九、跨阶段依赖关系

```
flowchart TD
    P5["P5 ModelRouter"]
    P6["P6 GUI Event Identity"]
    P7["P7 Workspace GUI"]
    P8["P8 Config Snapshot"]
    P9["P9 Network Workflow"]
    P10["P10 Topology Impact"]

    P5 --> P6
    P6 --> P7
    P6 --> P9
    P7 --> P8
    P8 --> P9
    P7 --> P10
    P8 --> P10
    P9 --> P10
```

说明：

- P5 先建立模型路由规则。
- P6 收敛请求和 GUI 生命周期。
- P7 建立完整工作区管理体验。
- P8 建立网络配置审计数据。
- P9 整合已有工具形成自动化工作流。
- P10 建立基于真实网络数据的影响分析。

依赖图表示推荐顺序。实际执行时，如果发现某个阶段存在未满足的硬依赖，必须暂停并说明。

# 十、阶段授权与停机规则

每个阶段必须使用以下流程：

```
用户授权当前 Phase
       │
       ▼
读取计划和代码审计
       │
       ▼
输出实施范围与风险
       │
       ▼
用户确认实施
       │
       ▼
执行代码修改
       │
       ▼
阶段测试与全量回归
       │
       ▼
Git Diff 审查
       │
       ▼
生成阶段报告
       │
       ▼
提交 Git
       │
       ▼
输出验收结果
       │
       ▼
停止等待下一阶段授权
```

以下情况必须停止：

1. 发现前置阶段的核心接口与计划不一致。
2. 发现跨 Workspace 数据访问问题。
3. 发现 RequestContext 在执行链中丢失。
4. 发现 LOCAL 模式存在云端访问路径。
5. 发现测试失败且无法确定原因。
6. 需要修改当前 Phase 之外的核心模块。
7. 需要删除或迁移用户现有数据。
8. Git 工作区存在无法确认归属的修改。

Agent 不得为了让计划继续执行而绕过上述限制。

# 十一、最终验收目标

Phase 10 完成后，NetworkClaw 应具备：

| 能力               | 目标                   |
| ------------------ | ---------------------- |
| Workspace          | 多工作区数据隔离       |
| DeviceRegistry     | 设备身份独立管理       |
| RequestContext     | 请求身份冻结           |
| ModelRouter        | 本地、API、自动路由    |
| GUI                | 并发事件正确隔离       |
| TopologyRepository | 拓扑统一管理           |
| ConfigRepository   | 配置版本与差异审计     |
| Workflow Engine    | 可追踪网络自动化       |
| Risk Policy        | 操作风险控制           |
| Impact Analysis    | 网络故障与变更影响分析 |

最终架构目标：

```
用户
 │
 ▼
Workspace
 │
 ▼
RequestContext
 │
 ▼
ModelRouter
 │
 ▼
Agent
 │
 ├── Skills
 ├── MCP Tools
 ├── Workflow Engine
 │
 ├── DeviceRegistry
 ├── TopologyRepository
 └── ConfigRepository
 │
 ▼
Validation / Risk Policy
 │
 ▼
结果、报告与审计历史
```

最终要求：

- 所有数据具有明确归属。
- 所有请求具有独立身份。
- 所有模型调用具有明确路由策略。
- 所有工具调用具有明确作用域。
- 所有自动化任务具有可追溯执行记录。
- 所有高风险操作具有审批或拒绝机制。
- 所有拓扑分析能够追溯数据依据。
- 所有阶段均保留独立 Git 提交和测试报告。

**本文件只定义 Phase 5～10 的总执行规范。每个 Phase 的具体实施必须先进行代码审计，再形成该阶段的详细任务清单。未经授权不得执行。**