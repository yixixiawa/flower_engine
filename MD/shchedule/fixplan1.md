# NetworkClaw V2 — 分阶段架构修复与功能升级实施计划

> 项目：NetworkClaw  
> 仓库：https://github.com/yixixiawa/networkclaw  
> 目标：将 Workspace 从简单的会话分组升级为真正的网络环境管理单元。  
> 执行方式：AI Agent 分阶段开发、测试、审查、验收。  
> 原则：小步修改、保持兼容、禁止未经验证的大规模重构。

---

# 1. 项目总体目标

本次升级主要解决 NetworkClaw 当前存在的架构问题：

1. Workspace 与 Device Registry 缺乏完整关联。
2. SessionContext 尚未完全取代全局会话指针。
3. 拓扑数据存在全局快照入口，可能造成会话间数据污染。
4. LOCAL / API / AUTO 模型运行模式尚未形成完整的路由机制。
5. GUI 异步事件缺少完整的请求身份绑定。
6. WorkspaceStore 的数据完整性和持久化可靠性仍需加强。

最终建立以下架构：

```text
NetworkClaw
│
├── WorkspaceManager
│   │
│   ├── Workspace A
│   │   ├── Session 1
│   │   │   ├── RequestContext
│   │   │   ├── Agent Runtime
│   │   │   ├── Device Skills
│   │   │   └── Topology
│   │   │
│   │   └── Session 2
│   │       ├── RequestContext
│   │       ├── Agent Runtime
│   │       ├── Device Skills
│   │       └── Topology
│   │
│   └── Workspace B
│       └── Session 3
│           ├── RequestContext
│           ├── Agent Runtime
│           ├── Device Skills
│           └── Topology
│
├── DeviceRegistry
│
├── TopologyRepository
│
├── ModelRouter
│   ├── LOCAL
│   ├── API
│   └── AUTO
│
└── GUI Event Dispatcher
```

# 2. Agent 执行规则

本项目必须按照阶段执行。

## 2.1 基础执行规则

- 每个阶段独立完成。
- 不允许跳过阶段验收。
- 不允许一次性重写整个项目。
- 修改前必须阅读相关源码和调用链。
- 尽量复用已有模块，不重复建设。
- 不得随意改变现有公开接口。
- 不得删除旧版数据结构，除非已经完成迁移和兼容测试。
- 不允许为了通过测试而删除原有测试。
- 不允许使用 Mock 替代所有真实业务测试。
- 所有修改必须有对应测试。
- 每个阶段完成后生成 Markdown 阶段报告。
- 发现与原始设计不符的代码时，先记录实际情况，不得擅自假设。

## 2.2 每个阶段的固定工作流程

```text
读取任务
   ↓
分析现有代码
   ↓
梳理依赖和调用链
   ↓
制定本阶段修改计划
   ↓
实施代码修改
   ↓
增加或修改测试
   ↓
执行测试
   ↓
代码审查
   ↓
生成阶段报告
   ↓
等待下一阶段授权
```

## 2.3 禁止事项

1. 禁止直接修改其他阶段尚未授权的模块。
2. 禁止在未完成备份或迁移验证的情况下修改持久化格式。
3. 禁止 LOCAL 模式通过隐式 fallback 调用云端 API。
4. 禁止跨 Workspace 读取设备配置、拓扑和设备记忆。
5. 禁止跨 Session 读取其他会话的私有 Skill 和聊天历史。
6. 禁止使用全局可变变量作为 Agent 请求的会话身份来源。
7. 禁止 GUI 切换会话时改变已经运行的请求上下文。
8. 禁止自动执行未授权的设备配置变更。

---

# 3. 分阶段实施任务表

## Phase 0：项目现状审计与基线建立

优先级：P0  
类型：只读审计  
允许修改：测试报告和审计文档，不修改业务代码。

### 目标

确认最新仓库实际结构，避免根据旧版源码实施错误修改。

### 任务

- [ ] 获取最新分支和提交记录。
- [ ] 检查项目目录结构。
- [ ] 检查 WorkspaceStore。
- [ ] 检查 SessionStore 和 SessionSkills。
- [ ] 检查 DeviceRegistry。
- [ ] 检查 TopologyModel。
- [ ] 检查 TopologyFlood。
- [ ] 检查 Agent Runtime。
- [ ] 检查 MCP 工具调用链。
- [ ] 检查 Providers 和 LLMClient。
- [ ] 检查 GUI Worker 和事件信号。
- [ ] 检查现有测试覆盖情况。
- [ ] 记录全局状态变量及其调用位置。
- [ ] 记录所有隐式文件读取入口。

### 交付物

```text
docs/audit/
├── architecture_audit.md
├── dependency_graph.md
├── global_state_inventory.md
└── test_baseline.md
```

### 验收条件

- 明确每个核心模块的实际职责。
- 明确会话和设备数据的现有存储位置。
- 明确所有全局拓扑快照入口。
- 明确模型 Provider 的实际调用链。
- 明确需要修改的文件和依赖关系。

Phase 0 未完成，不得开始后续架构修改。

---

## Phase 1：Workspace 数据完整性升级

优先级：P0  
核心模块：`core/workspace_store.py`

### 目标

将 WorkspaceStore 建设成可靠的工作区元数据管理模块。

### 任务

- [ ] 检查 Workspace 和 WorkspaceStore 的数据模型。
- [ ] 增加 Workspace ID 唯一性校验。
- [ ] 增加 Session ID 格式校验。
- [ ] 增加重复 SID 检测。
- [ ] 增加 JSON 数据类型校验。
- [ ] 修复异常数据导致字符串被拆分的问题。
- [ ] 实现可靠的原子写入。
- [ ] 增加文件锁或等效并发保护。
- [ ] 修复保存失败被静默忽略的问题。
- [ ] 增加数据版本字段。
- [ ] 增加旧版数据自动迁移。
- [ ] 增加损坏数据恢复机制。
- [ ] 保证删除 Workspace 不会删除其 Session。
- [ ] 保证删除 Session 能同步清理 Workspace 引用。

### 建议数据结构

```python
{
    "version": 2,
    "workspaces": [
        {
            "workspace_id": "ws_001",
            "name": "Enterprise Network",
            "created_at": "...",
            "updated_at": "...",
            "sessions": ["session_001"]
        }
    ],
    "active_workspace_id": "ws_001"
}
```

### 测试

- [ ] 正常创建和删除工作区。
- [ ] 重命名工作区。
- [ ] 移动会话。
- [ ] 重复 Workspace ID。
- [ ] 重复 Session ID。
- [ ] 非法 JSON。
- [ ] 字段类型错误。
- [ ] 磁盘写入失败。
- [ ] 并发写入。
- [ ] 旧版本数据迁移。
- [ ] 程序重启后数据恢复。

### 验收条件

所有 WorkspaceStore 测试通过，原有会话数据不丢失。

---

## Phase 2：Workspace 与 Device Registry 隔离

优先级：P0  
核心模块：

- `core/device_registry.py`
- `core/workspace_store.py`
- 设备连接相关模块

### 目标

让每个 Workspace 拥有独立的设备管理作用域。

### 任务

- [ ] 分析现有设备唯一性判断。
- [ ] 检查是否存在依赖 IP 或设备名称的全局查找。
- [ ] 增加 Workspace 设备归属字段。
- [ ] 增加 Workspace 级设备查询接口。
- [ ] 增加 Workspace 级设备注册接口。
- [ ] 增加 Workspace 级设备删除接口。
- [ ] 增加设备连接配置隔离。
- [ ] 增加设备访问权限隔离。
- [ ] 处理跨 Workspace 的同名设备。
- [ ] 处理不同 Workspace 中相同 IP 和端口的设备。
- [ ] 保证旧设备数据能够迁移。
- [ ] 保证未指定 Workspace 时不会隐式访问全局设备列表。

### 建议数据结构

```python
{
    "workspace_id": "ws_001",
    "device_id": "dev_001",
    "name": "SW1",
    "host": "192.168.1.1",
    "port": 23,
    "transport": "telnet",
    "vendor": "huawei",
    "model": "S5700"
}
```

### 接口建议

```python
list_devices(workspace_id)

get_device(workspace_id, device_id)

register_device(workspace_id, device)

remove_device(workspace_id, device_id)
```

以上是接口设计目标，Agent 必须先检查现有接口并保持兼容，不得直接照搬造成重复实现。

### 测试

- [ ] Workspace A 和 B 创建同名设备。
- [ ] Workspace A 和 B 创建相同 IP 设备。
- [ ] A 无法读取 B 的设备。
- [ ] A 无法修改 B 的设备。
- [ ] 删除 A 不影响 B。
- [ ] 设备迁移后归属正确。
- [ ] 旧设备数据迁移正确。

### 验收条件

设备身份必须在正确的 Workspace 作用域内解析，不允许仅凭 IP 或设备名称跨环境匹配。

---

## Phase 3：SessionContext 请求级隔离

优先级：P0  
核心模块：

- `core/session_skills.py`
- `core/agent.py`
- `core/conversation_service.py`
- MCP Hub
- Agent Runtime

### 目标

彻底消除运行中的 Agent 对全局当前会话指针的依赖。

### 任务

- [ ] 梳理 `.current` 的所有读写位置。
- [ ] 梳理 `_pinned` 的所有读写位置。
- [ ] 梳理 Agent 中 Session 参数传递。
- [ ] 检查 MCP Hub 是否正确传递 Session。
- [ ] 检查所有 Skill 读取入口。
- [ ] 检查设备记忆的读取和写入入口。
- [ ] 建立不可变 RequestContext。
- [ ] Agent 启动时创建 RequestContext。
- [ ] 所有工具调用继承原始 RequestContext。
- [ ] 所有 Skill 操作必须显式传递 Session。
- [ ] 所有设备记忆操作必须显式传递作用域。
- [ ] 增加请求 ID。
- [ ] 增加上下文版本。
- [ ] 增加请求取消机制。
- [ ] 保证会话切换不修改正在运行的请求身份。

### 建议数据结构

```python
@dataclass(frozen=True)
class RequestContext:
    workspace_id: str
    session_id: str
    request_id: str
    device_id: str | None
    context_version: int
```

### 强制规则

```text
GUI 当前会话
     │
     ├── 负责展示
     │
     └── 不负责改变运行中 Agent 的身份

Agent Request
     │
     └── 固定 RequestContext
             │
             ├── Skill
             ├── MCP
             ├── Device Registry
             ├── Topology
             └── Memory
```

### 测试

- [ ] A 会话启动请求。
- [ ] A 请求尚未完成时切换到 B。
- [ ] B 同时启动请求。
- [ ] A 读取 Skill。
- [ ] B 读取 Skill。
- [ ] A 读取设备记忆。
- [ ] B 读取设备记忆。
- [ ] A 执行 MCP 工具。
- [ ] B 执行 MCP 工具。
- [ ] 两个请求同时写入数据。
- [ ] 请求取消后不影响其他会话。

### 验收条件

任何请求在执行过程中都不能因为 GUI 切换会话而改变自身 Workspace 和 Session。

---

## Phase 4：TopologyRepository 统一

优先级：P0  
核心模块：

- `core/topology_model.py`
- `core/topology_flood.py`
- `core/auto_topology.py`
- `mcp_tools/tools/get_topology_snapshot.py`
- `mcp_tools/tools/discover_topology.py`

### 目标

将所有拓扑数据统一到 Workspace 和 Session 作用域。

### 任务

- [ ] 梳理全部拓扑快照读取入口。
- [ ] 梳理全部拓扑快照写入入口。
- [ ] 查找全局快照文件。
- [ ] 查找全局设备过滤逻辑。
- [ ] 建立 TopologyRepository。
- [ ] 统一拓扑读取接口。
- [ ] 统一拓扑保存接口。
- [ ] 统一拓扑发现接口。
- [ ] 统一 MCP 拓扑工具入口。
- [ ] 为拓扑快照添加 Workspace ID。
- [ ] 为拓扑快照添加 Session ID。
- [ ] 为拓扑快照添加版本和更新时间。
- [ ] 防止不同会话之间读取错误快照。
- [ ] 支持旧版拓扑快照迁移。
- [ ] 增加拓扑数据一致性检查。

### 建议结构

```text
data/
└── workspaces/
    ├── ws_001/
    │   ├── topology/
    │   │   ├── session_001.json
    │   │   └── session_002.json
    │   └── devices/
    │
    └── ws_002/
        ├── topology/
        │   └── session_003.json
        └── devices/
```

实际存储结构可以根据现有项目设计调整，不强制迁移所有物理文件。

### 接口建议

```python
load_topology(workspace_id, session_id)

save_topology(workspace_id, session_id, topology)

discover_topology(context)

get_topology_snapshot(context)
```

### 测试

- [ ] 两个 Workspace 创建相同设备名称。
- [ ] 两个 Session 创建不同拓扑。
- [ ] 分别读取对应拓扑。
- [ ] 拓扑更新不会污染其他 Session。
- [ ] 自动识图结果归属正确。
- [ ] MCP 工具读取正确。
- [ ] 删除 Session 后清理对应快照。
- [ ] 删除 Workspace 后按数据保留策略处理拓扑。

### 验收条件

所有拓扑数据入口统一经过 TopologyRepository，不允许核心业务模块绕过 Repository 直接读取全局快照。

---

## Phase 5：ModelRouter 模型运行模式升级

优先级：P1  
核心模块：

- `core/providers.py`
- `core/llm_client.py`
- `core/agent.py`
- GUI 模型设置

### 目标

实现真正的 LOCAL、API、AUTO 三种运行模式。

### 任务

- [ ] 梳理当前 Provider 注册机制。
- [ ] 梳理 Fallback 调用链。
- [ ] 区分运行模式和任务模式。
- [ ] 建立 ModelRouter。
- [ ] 增加 LOCAL 模式。
- [ ] 增加 API 模式。
- [ ] 增加 AUTO 模式。
- [ ] 增加任务能力判断。
- [ ] 增加 Provider 能力声明。
- [ ] 增加模型上下文长度判断。
- [ ] 增加视觉能力判断。
- [ ] 增加工具调用能力判断。
- [ ] 增加路由决策日志。
- [ ] 增加失败降级策略。
- [ ] 增加用户手动覆盖路由的能力。
- [ ] 保证运行模式可以按会话独立保存。

### 模式定义

LOCAL：

- 只允许本地 Provider。
- 禁止隐式调用云端 API。
- 本地模型不可用时明确报错。
- 不得偷偷降级到 API。

API：

- 使用用户配置的云端 Provider。
- 本地模型不作为隐式备用。
- 支持 API Key 主备切换。

AUTO：

- 根据任务复杂度、模型能力、上下文长度和可用性决定路由。
- 路由决策必须可追踪。
- 路由失败后按照明确的策略处理。

### 建议路由结果

```python
{
    "mode": "AUTO",
    "selected_provider": "ollama",
    "selected_model": "qwen",
    "reason": "local_model_supports_required_capabilities",
    "fallback_used": False
}
```

### 测试

- [ ] LOCAL 正常调用。
- [ ] LOCAL 禁止云端网络请求。
- [ ] LOCAL 模型不可用时报错。
- [ ] API 正常调用。
- [ ] API 主备 Key 切换。
- [ ] AUTO 选择本地模型。
- [ ] AUTO 选择云端模型。
- [ ] AUTO 能力不满足时正确降级。
- [ ] 模式切换不污染其他 Session。
- [ ] 路由日志完整。

### 验收条件

模型运行模式和任务模式彻底分离，所有模型调用必须经过统一路由入口。

---

## Phase 6：GUI 异步事件身份绑定

优先级：P1  
核心模块：

- `gui/worker.py`
- `gui/main_window.py`
- GUI 信号和槽

### 目标

解决不同会话之间的异步响应、错误信息和状态显示污染。

### 任务

- [ ] 检查 Worker 的所有信号定义。
- [ ] 检查所有异步回调。
- [ ] 检查回答完成事件。
- [ ] 检查错误事件。
- [ ] 检查 Busy 状态。
- [ ] 检查 Token 统计。
- [ ] 检查工具调用状态。
- [ ] 检查拓扑更新事件。
- [ ] 为所有请求事件添加 request_id。
- [ ] 为所有请求事件添加 session_id。
- [ ] 为所有请求事件添加 context_version。
- [ ] 建立统一事件分发机制。
- [ ] 增加过期事件识别。
- [ ] 增加会话切换后的显示隔离。
- [ ] 保证后台请求完成后仍能写入原会话记录。
- [ ] 保证当前会话界面只接收匹配的请求事件。

### 事件结构建议

```python
@dataclass(frozen=True)
class AgentEvent:
    request_id: str
    session_id: str
    workspace_id: str
    context_version: int
    event_type: str
    payload: dict
```

### 测试

- [ ] A 请求运行期间切换 B。
- [ ] A 请求正常完成。
- [ ] A 请求产生错误。
- [ ] B 请求正常完成。
- [ ] A 的 Token 统计不会显示在 B。
- [ ] A 的 Busy 状态不会改变 B。
- [ ] A 的工具状态不会显示在 B。
- [ ] A 的拓扑更新不会刷新 B 的拓扑。
- [ ] GUI 关闭时后台任务正确清理。

### 验收条件

所有异步事件都具有明确的请求归属，过期或不匹配的事件不能污染当前界面。

---

## Phase 7：Workspace GUI 体验升级

优先级：P2  
核心模块：

- `gui/main_window.py`
- `gui/widgets.py`

### 目标

将 Workspace 从会话列表分组升级成网络环境管理入口。

### 任务

- [ ] 实现工作区展开和折叠。
- [ ] 增加当前工作区高亮。
- [ ] 显示工作区会话数量。
- [ ] 显示工作区设备数量。
- [ ] 显示设备在线状态。
- [ ] 增加工作区环境概览。
- [ ] 增加会话拖拽移动。
- [ ] 增加工作区内搜索。
- [ ] 增加设备快速访问。
- [ ] 增加拓扑快速入口。
- [ ] 增加工作区最近活动时间。
- [ ] 增加工作区删除确认。
- [ ] 增加当前工作区状态恢复。

### 验收条件

切换 Workspace 后，设备列表、拓扑、会话列表和环境信息必须同步更新。

---

## Phase 8：设备配置快照与 Diff

优先级：P2  
核心模块：

- 设备配置采集模块
- Device Skills
- 数据存储模块
- Agent 工具系统

### 目标

建立设备配置历史和变更审计能力。

### 任务

- [ ] 设计设备配置快照结构。
- [ ] 保存初始配置。
- [ ] 保存配置采集时间。
- [ ] 保存配置版本。
- [ ] 保存配置来源。
- [ ] 实现配置 Diff。
- [ ] 支持按设备查看历史。
- [ ] 支持按 Session 查看变更。
- [ ] 支持按 Workspace 查看变更。
- [ ] 支持 Agent 自动分析变更。
- [ ] 增加配置敏感信息脱敏。
- [ ] 增加配置备份恢复。
- [ ] 增加变更操作审计。

### 建议流程

```text
设备连接
   ↓
获取当前配置
   ↓
保存快照
   ↓
Agent 执行操作
   ↓
重新采集配置
   ↓
生成 Diff
   ↓
分析变更
   ↓
验证执行结果
   ↓
保存审计记录
```

### 安全要求

- 默认只读采集。
- 配置修改必须经过授权。
- 高风险命令必须明确审批。
- 不得在日志中保存明文密码。
- 回滚必须先验证目标配置和设备身份。

### 验收条件

能够准确识别设备配置变更，并能追溯变更来源。

---

## Phase 9：网络自动化工作流

优先级：P2  
核心模块：

- Agent Runtime
- MCP Tools
- Device Skills
- TopologyRepository
- 配置审计模块

### 目标

让 Agent 从单设备命令执行升级为多设备协同网络自动化。

### 任务

- [ ] 建立任务规划结构。
- [ ] 建立任务执行状态机。
- [ ] 支持多设备任务分解。
- [ ] 支持执行前检查。
- [ ] 支持设备依赖排序。
- [ ] 支持分批执行。
- [ ] 支持失败中止。
- [ ] 支持执行后验证。
- [ ] 支持任务日志。
- [ ] 支持审批机制。
- [ ] 支持部分失败恢复。
- [ ] 支持可审计的回滚流程。

### 建议执行流程

```text
用户任务
   ↓
Agent 规划
   ↓
生成执行计划
   ↓
拓扑依赖分析
   ↓
设备状态检查
   ↓
风险评估
   ↓
用户审批
   ↓
逐台执行
   ↓
采集执行结果
   ↓
验证配置
   ↓
生成报告
```

### 验收条件

能够在授权实验环境中完成多设备任务规划、执行、验证和报告生成。

---

## Phase 10：拓扑影响分析

优先级：P2  
核心模块：

- TopologyRepository
- DeviceRegistry
- Agent Runtime
- 设备状态采集

### 目标

实现网络故障影响范围分析。

### 任务

- [ ] 建立设备依赖关系。
- [ ] 建立链路依赖关系。
- [ ] 识别核心设备。
- [ ] 识别上下游设备。
- [ ] 分析链路故障影响。
- [ ] 分析设备离线影响。
- [ ] 分析路由变化影响。
- [ ] 分析 VLAN 变更影响。
- [ ] 生成影响范围报告。
- [ ] 为分析结果提供数据依据。

### 验收条件

能够基于实际拓扑和设备状态给出可追溯的影响分析，而不是依赖模型猜测网络关系。

---

# 4. 全局验收标准

所有阶段完成后，执行完整集成测试。

| 编号 | 验收项目 | 通过标准 |
|---|---|---|
| G01 | Workspace 隔离 | 不同工作区数据独立 |
| G02 | Session 隔离 | 不同会话不能访问对方私有记忆 |
| G03 | Device 隔离 | 不同工作区设备身份独立 |
| G04 | Topology 隔离 | 不同会话读取各自拓扑 |
| G05 | 并发安全 | 并发请求不发生上下文串线 |
| G06 | LOCAL 模式 | 不允许云端调用 |
| G07 | API 模式 | 正确使用云端 Provider |
| G08 | AUTO 模式 | 能力路由和降级可追踪 |
| G09 | GUI 隔离 | 异步事件不能污染其他会话 |
| G10 | 数据迁移 | 旧数据完整保留 |
| G11 | 配置审计 | 可以追踪配置变更 |
| G12 | 工作流 | 执行过程可审计和验证 |

---

# 5. 每个阶段的交付报告模板

每完成一个 Phase，必须生成对应报告。

文件位置：

```text
docs/implementation/
├── phase_00_audit.md
├── phase_01_workspace_store.md
├── phase_02_device_registry.md
├── phase_03_session_context.md
├── phase_04_topology_repository.md
├── phase_05_model_router.md
├── phase_06_gui_events.md
├── phase_07_workspace_gui.md
├── phase_08_config_diff.md
├── phase_09_network_workflow.md
└── phase_10_topology_impact.md
```

报告必须包含：

1. 本阶段目标。
2. 修改文件清单。
3. 修改内容。
4. 新增接口。
5. 兼容性处理。
6. 新增测试。
7. 测试执行命令。
8. 测试结果。
9. 遗留问题。
10. 是否满足验收条件。
11. 下一阶段依赖。
12. Git Commit Hash。

不得将未执行的测试标记为通过。

---

# 6. Git 管理策略

每个阶段单独提交。

建议提交格式：

```text
feat(workspace): improve workspace data integrity

feat(device): add workspace-scoped device registry

refactor(session): introduce immutable request context

refactor(topology): centralize topology repository

feat(model): add local api auto model router

fix(gui): isolate asynchronous session events

feat(gui): improve workspace navigation

feat(audit): add device configuration snapshots

feat(agent): add network automation workflow

feat(topology): add network impact analysis
```

要求：

- 每个阶段提交前运行相关测试。
- 不允许把多个阶段的修改混在一个提交中。
- 不允许提交密钥、真实设备凭据和实验环境敏感信息。
- 不允许在没有验收的情况下合并到稳定分支。

---