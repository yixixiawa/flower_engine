# Flower Engine — Engineering Refactor FixPlan

**目标：** Session 隔离完整化、历史代码清理、架构职责收敛、代码膨胀控制。

**执行原则：**

- 本计划只处理技术债，不增加新业务功能。
- 分阶段实施，每阶段独立提交。
- 每阶段必须先审计，再修改，再测试。
- 不允许为了完成任务而盲目删除有效代码。
- 不允许通过新增 Wrapper、V2、Legacy 等方式绕过原有问题。
- 所有修改必须提供代码证据和测试证据。
- Python 环境统一使用 Python 3.14.11。
- Windows 只执行 gofmt/build/vet、Python 静态检查、测试编译或收集、前端构建及安全扫描等适用操作；不在 Windows 运行 Go 测试二进制。
- 不允许 Agent 擅自扩大修改范围。

---

# Phase 0：工程基线与全局状态审计

**优先级：P0**

## 目标

建立当前工程真实状态，避免 Agent 根据过时 FixPlan 修改代码。

## 审计范围

### Session / Global State

- core/session\_skills.py
- core/request\_context.py
- core/run\_log.py
- core/agent.py
- core/llm\_client.py
- core/rag.py
- core/device\_manual.py
- core/conversation\_service.py
- gui/worker.py
- 所有 MCP 工具入口

### 代码膨胀

- 重复函数
- Wrapper / Adapter / Legacy 实现
- 无效兼容接口
- 已废弃函数
- 重复业务逻辑
- 未使用变量和导入
- 过长函数和高圈复杂度函数
- 多处承担相同职责的模块

## 必须生成

1. global\_state\_inventory.md
2. session\_call\_chain.md
3. duplicate\_logic\_inventory.md
4. deprecated\_code\_inventory.md
5. refactor\_baseline.md

每个发现必须包含：

- 文件路径
- 函数或类名称
- 当前调用关系
- 问题证据
- 影响范围
- 修改建议
- 是否存在兼容性依赖

## 验收

未经审计确认，不得直接删除或重构代码。

---

# Phase 1：Session 身份传递完整化

**优先级：P0**

## 核心原则

RequestContext 是已冻结请求的身份来源。

请求执行过程中，禁止重新通过全局 current() 获取 Session。

## 1\. core/request\_context.py

- 保持 RequestContext 不可变。
- 统一 workspace\_id、session\_id、request\_id、context\_version。
- 确认所有 Agent 请求都能获得有效 RequestContext。
- 不允许业务模块自行重新推导请求身份。

## 2\. core/session\_skills.py

当前存在：

- \_pinned
- \_cache
- current()
- set\_session()

修改要求：

- `_pinned` 仅允许服务于 UI / CLI 当前选中会话。
- 已冻结请求必须显式使用 RequestContext.session\_id。
- 技能读取接口必须接受明确的 session\_id。
- 禁止业务执行路径隐式回退到全局 current()。
- 删除不再需要的全局状态，但必须先核对 UI / CLI 依赖。

## 3\. core/device\_manual.py

- 所有请求路径显式接收 session\_id。
- 不允许请求缺少 Session 时自动读取其他全局会话。
- CLI 兼容路径单独保留并明确标识。
- 验证手册读取、写入、历史记录和上下文注入的会话归属。

## 4\. core/rag.py

- `_run_log_digests()` 必须接收明确的 session\_id。
- 不允许直接使用 session\_skills.current()。
- 所有会话相关的知识检索必须明确身份。
- 检查 RAG 上下文是否存在跨会话污染。

## 验收

- 全部请求路径身份来源明确。
- 已冻结请求不再依赖全局 Session 指针。
- 兼容接口有明确边界和测试。

---

# Phase 2：运行日志 Session 隔离

**优先级：P0**

## 核心问题

core/run\_log.py 目前存在：

- `_session`
- `_dir`
- `_seq`

并通过全局状态决定日志归属。

这是必须解决的问题。

## 修改范围

### core/run\_log.py

重新设计日志接口：

- session\_id 必须显式传入。
- request\_id 必须显式传入。
- 日志目录由明确的 Session 决定。
- 序号不能通过进程级共享变量管理。
- 不同 Session 的日志必须独立。
- 同一 Session 的并发请求也必须避免序号竞争。
- 明确日志文件的并发写入策略。

推荐接口示意：

``` python
run_log.log_step(
    session_id=context.session_id,
    request_id=context.request_id,
    round_no=round_no,
    name=name,
    args=args,
    output=output,
)
```

不能仅修改 log\_step，必须同步检查：

- log\_call()
- event()
- 日志路径生成
- 序号分配
- 日志读取
- 日志摘要

### core/agent.py

- 所有日志操作传递 RequestContext。
- 不允许工具调用日志重新读取全局 Session。

### core/llm\_client.py

- LLM 请求日志继承当前 RequestContext。
- 确保并行请求的日志身份正确。

### core/conversation\_service.py

- 普通执行路径与 Parallel 执行路径统一身份传递。
- 检查并行分支是否丢失 RequestContext。

## 验收

必须完成以下测试：

1. A、B 两个请求交错写入日志。
2. A 请求运行期间切换 UI 到 B，A 日志仍属于 A。
3. A、B 的日志序号独立。
4. 同一 Session 两个请求同时写日志不会发生序号竞争。
5. LLM 调用日志与工具调用日志身份一致。
6. 不允许出现跨 Session 文件覆盖。
7. 日志摘要只能读取指定 Session。

---

# Phase 3：拓扑架构入口统一

**优先级：P1**

## 核心问题

新旧拓扑数据入口并存。

### 涉及文件

- core/topology\_flood.py
- core/topology\_repository.py
- core/topology\_facts.py
- core/topology\_impact.py
- core/topology\_redundancy.py
- mcp\_tools/tools/topology\_summary.py
- mcp\_tools/tools/topology\_mermaid.py
- mcp\_tools/tools/load\_discovered\_topology.py

## 修改要求

1. 统一拓扑数据读取入口。
2. MCP 请求必须显式携带 Session。
3. 禁止 MCP 会话读取自动回退到全局快照。
4. CLI 全局读取与 MCP 会话读取必须明确区分。
5. 统一可信度与归属校验。
6. 检查旧接口是否仍然存在有效调用方。
7. 清理已经失去用途的兼容读取路径。

## 其他重复逻辑

检查：

- topology\_impact.py 的 `_worst()`
- topology\_redundancy.py 的 `_worst()`

如果职责和语义一致，统一公共实现。

不得为了消除少量重复而创建过度抽象的工具层。

## 验收

- A、B Session 拓扑读取互不影响。
- 无快照时不会读取其他 Session 的全局数据。
- MCP 与 CLI 路径行为明确。
- 既有拓扑分析功能回归测试通过。

---

# Phase 4：工作流和 GUI 职责收敛

**优先级：P2**

## 1\. 工作流报告重复收尾

涉及：

- core/workflow\_engine.py
- core/workflow\_patrol.py
- core/workflow\_actions.py
- core/workflow\_report.py

已发现的问题：

WorkflowEngine 的 `_finalize_report()` 与 `run_patrol()` 存在重复报告收尾行为。

修改要求：

- 明确唯一的最终报告责任方。
- 检查 Markdown 和 JSON 报告生成流程。
- 删除重复重写逻辑。
- 保留必要的中间报告生成。
- 确保异常退出也能正确处理报告。

## 2\. GUI 主窗口职责拆分

涉及：

- gui/main\_window.py
- gui/service\_coordinator.py
- gui/command\_dispatcher.py
- gui/store.py

当前 main\_window.py 约 2794 行。

需要分析：

- 会话管理
- 工作区管理
- 设备管理
- 拓扑展示
- 配置审计
- Agent 事件处理
- 模型切换
- 设置与主题管理

修改要求：

- 优先复用现有协调模块。
- 避免重新创建重复 Controller。
- 主窗口保留界面组装和必要协调。
- 渐进迁移职责。
- 每次只迁移一个明确的功能域。

不得一次性重写整个 GUI。

## 验收

- 原有 GUI 操作正常。
- 信号与槽连接完整。
- Worker 生命周期不受影响。
- 无新增重复协调层。

---

# Phase 5：仓库资源和历史代码清理

**优先级：P2-P3**

## 1\. Git 资源管理

检查：

- dist/
- data/Rag\_data/
- knowledge/
- 测试数据
- 缓存
- 运行日志
- 构建产物

要求：

- 可重建的构建产物原则上不应进入 Git。
- 可重新生成的向量索引原则上不应作为业务源文件维护。
- 保留原始知识库和必要测试样本。
- 检查 .gitignore。
- 评估 GitHub Releases / CI Artifacts。

## 2\. 历史代码清理

检查：

- 未使用函数
- 废弃接口
- 无调用方的包装层
- 重复实现
- 失效配置
- 不再需要的兼容逻辑

删除前必须证明：

- 没有有效调用方。
- 没有外部兼容依赖。
- 有替代实现或明确的删除理由。
- 有对应回归测试。

## 验收

- 仓库只保留必要的源文件和资源。
- 运行期数据与源代码分离。
- 无因清理而丢失有效功能。

---

# Phase 6：长期代码质量控制

**优先级：P2**

建立固定的 Code Review Protocol。

每次 Agent 修改后，自动生成：

1. 变更范围报告。
2. 新增 / 删除 / 修改代码行数。
3. 新增和删除函数数量。
4. 新增 Wrapper / Adapter 数量及理由。
5. 重复逻辑变化情况。
6. 圈复杂度变化。
7. 静态检查结果。
8. 测试与回归结果。
9. 未解决风险。

## 代码质量原则

### Refactor Before Extend

扩展前先检查是否存在可以复用或需要重构的旧实现。

### No Unnecessary Wrapper

禁止仅为绕过旧逻辑而增加包装函数。

### No Dead Code Retention

确认废弃的代码应当清理，而不是长期保留。

### No Blind LOC Reduction

不能为了减少代码量删除有效业务功能。

### Evidence-Based Refactoring

每项删除、合并和迁移都必须有调用关系及测试证据。

---

# 全局验收标准

1. 所有阶段必须有独立 Git Commit。
2. 不允许跳过测试直接进入下一阶段。
3. 不允许把测试失败伪装成已完成。
4. 不允许修改无关功能。
5. 不允许擅自引入新的架构层。
6. 所有技术债必须记录处理结果。
7. 每阶段输出修改文件清单、测试结果和遗留问题。

**最终目标：降低工程复杂度，而不是单纯减少代码行数。**