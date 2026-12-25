# Flower Engine FixPlan 8：设备库存归档并发安全与 CI 解释器修复

> 类型：分阶段整改执行计划  
> 审查基线：main / cbb0d94583580261c31bae5155f3f651f76d7914  
> 问题记录：MD/reports/functional_issues_checklist.md §9  
> 目标：修复设备访问历史归档的数据竞争、备份覆盖风险、CI Python 解释器选择问题，并纠正显式 host 迁移候选生成；补齐 MCP 动态门禁覆盖。  
> 范围：仅处理本轮审查确认的问题，不扩大为设备台账或 MCP 架构重构。

---

## 0. 执行纪律

1. 本计划只定义任务，不代表代码已修改。
2. 每个 Phase 独立实施、独立测试、独立 commit；完成后停止等待用户审阅。
3. 开始每个 Phase 前核对当前 HEAD、目标文件和真实调用方，不能依赖本计划旧行号。
4. Python 固定 3.14.11，不得升级或切换。
5. 不得移除 CI 的 unshare -n 网络隔离，不得跳过测试或吞掉失败。
6. 不得将 workspace 级设备台账机械拆成 session 级数据。
7. 不得为覆盖测试增加无必要的 Wrapper/V2/Legacy 层。
8. 不得擅自修改设备库存 JSON 现有业务数据；迁移与归档必须是显式操作。
9. 不 amend、不 rebase、不 reset、不 force-push。
10. 未经用户逐阶段确认，不得自动进入下一 Phase。

## 1. 问题与优先级

| 编号 | 优先级 | 问题 | 范围 |
|---|---|---|---|
| P1-04 | P1 | prune_access 与 record_access 未使用统一跨进程锁，可能丢失并发登记 | tools/sync_device_inventory.py、core/device_registry.py |
| P1-05 | P1 | _backup 使用 write_bytes 覆盖同名备份 | tools/sync_device_inventory.py |
| P1-06 | P1 | sudo unshare 子 Shell 仍使用裸 python | .github/workflows/ci.yml |
| P2-07 | P2 | --host 在候选生成之后才处理，台账 host 为空时候选为空 | tools/sync_device_inventory.py |
| P2-08 | P2 | MCP 会话型工具动态零副作用测试只覆盖 12 个 | tests/test_mcp_session_gate.py |
| P2-09 | P2 | MCP 并发启动无可配置上限 | mcp_tools/client.py（条件性优化） |
| P3-03 | P3 | 环境自检只探测模型服务 TCP 端口 | tools/check_lab_env.py（可选增强） |

## Phase 0：基线复核（只读）

**优先级：P0 门禁**

### 核查内容

- 当前 HEAD 是否仍包含本计划基线之后的其他修复。
- prune_access 与 record_access、migrate_legacy_devices 的文件锁实现及锁重入语义。
- core.file_lock.file_lock 的跨进程实现、锁文件路径与异常行为。
- _backup 调用点、stamp 来源、备份失败时调用方是否继续写入。
- CI 中 setup-python、sudo、unshare 的实际命令及 PATH 传递方式。
- plan/migrate_access 对 inventory host、显式 host、access 多 host 的真实行为。
- MCP 会话型工具总数、12 个动态测试名单及每个工具的第一项副作用。
- 当前 MCP 服务端数量和启动资源占用；判断是否有真实并发上限需求。

### 输出

形成阶段审计记录，逐项列出文件/函数、复现步骤、当前测试和是否已被新提交修复。

Phase 0 不修改代码。发现问题已修复时，引用对应 commit 与测试，不重复施工。完成后停止等待用户批准 Phase 1。

## Phase 1：修复访问历史归档跨进程竞态

**优先级：P1-04**

### 修改范围

- tools/sync_device_inventory.py
- 必要时 core/file_lock.py 或 core/device_registry.py 的最小共享锁辅助逻辑
- tests/test_device_inventory_sync.py

### 要求

1. prune_access 的读取、归一化、过滤、备份、写回必须处于与 record_access 相同的跨进程互斥协议内。
2. 同时考虑进程内线程并发；不能只加进程锁却遗漏同进程线程。
3. 先检查 file_lock 是否可重入。若不可重入，不得在持锁后调用会再次获取相同锁的函数。
4. 不得把整个归档过程改为无锁读改写，也不得用“最后写入者覆盖”作为可接受策略。
5. 原子替换仍需保留；临时文件命名应避免多个操作互相覆盖。
6. 锁获取失败、读取失败或写入失败时，必须返回明确错误，不能假报归档成功。

### 必须测试

- 独立进程同时 record_access 与 prune_access；
- 多线程同时登记与归档；
- 归档目标 workspace 记录被移除；
- 其他 workspace 原记录保留；
- 归档期间新增的非目标记录不丢失；
- 异常/中断不会产生半写 JSON；
- 锁释放后后续登记仍能正常执行。

### Definition of Done

并发登记与归档遵守同一跨进程锁协议；测试证明不会丢失并发新记录；失败路径不破坏原文件。

完成后停止，等待用户审阅。

## Phase 2：备份不可覆盖保护

**优先级：P1-05**

### 修改范围

- tools/sync_device_inventory.py
- tests/test_device_inventory_sync.py

### 要求

1. _backup 创建备份时必须采用独占创建语义；目标已存在时不得覆盖。
2. 相同 stamp 冲突时生成新的唯一文件名，返回最终实际路径。
3. 备份创建或校验失败时，调用方必须停止后续原文件写入。
4. 备份完成后可核对备份字节与写入前原文件一致。
5. migrate_access 与 prune_access 都必须遵守同一规则。

### 必须测试

- 相同 stamp 连续备份两次，第一份内容不变且第二份使用不同名称；
- 已存在备份不会被覆盖；
- 备份写入失败时原数据文件保持不变；
- migrate 与 prune 均返回正确备份路径；
- 无需写入时不产生多余备份。

### Definition of Done

任何破坏性写入之前都存在可验证且不覆盖旧文件的备份；备份失败会阻断写入。

完成后停止，等待用户审阅。

## Phase 3：修复 CI Python 解释器选择

**优先级：P1-06**

### 修改范围

- .github/workflows/ci.yml

### 要求

1. 在进入 sudo/unshare 前获取 setup-python 提供的 Python 绝对路径。
2. 将该路径显式传给隔离子 Shell；隔离内用绝对路径执行 pytest。
3. 网络隔离检查和 pytest 使用同一个 Python 解释器来源。
4. 保留 sudo unshare -n 与原有 offline 测试选择逻辑。
5. 日志打印 Python 版本与 sys.executable，便于确认解释器。
6. 不得使用 || true、跳过 pytest、删除网络隔离或把失败降级为 warning。

### 验收

- Python 版本为 3.14.11；
- 隔离内 sys.executable 与预期绝对路径一致；
- 隔离内 python -m pytest --version 成功；
- offline 测试真实执行并产生完整统计；
- 命令安全网关步骤执行；
- 最终 push 对应的完整 GitHub Actions 运行成功。

完成后停止，等待用户审阅。

## Phase 4：修复显式 --host 迁移候选生成

**优先级：P2-07**

### 修改范围

- tools/sync_device_inventory.py
- tests/test_device_inventory_sync.py

### 要求

1. 在生成候选前解析有效 host：优先采用经过验证的显式 host；否则采用台账 host。
2. 显式 host 与非空台账 host 不一致时明确拒绝，不得静默覆盖。
3. 候选筛选必须使用最终有效 host。
4. 多 host 历史仍必须明确拒绝或要求用户先归档其他 host，不得混合迁移。
5. 保留只读 plan 行为，不得让普通盘点写入数据。

### 必须测试

- 台账 host 为空、显式 --host；
- 台账 host 与显式 host 一致；
- 台账 host 与显式 host 冲突；
- access 中包含多个 host；
- 目标 host 之外的记录不会迁移；
- 幂等与备份行为不回退。

完成后停止，等待用户审阅。

## Phase 5：补齐 MCP 会话门禁动态覆盖

**优先级：P2-08**

### 修改范围

- tests/test_mcp_session_gate.py
- 仅在测试揭示真实缺陷时，才允许修改对应 MCP 工具入口

### 要求

1. 建立完整会话型工具清单，不得仅以 checked >= 26 作为覆盖证明。
2. 每个工具记录 session 参数、门禁位置、第一项业务副作用和动态测试位置。
3. 空 session 时必须在文件写入、模型调用、设备连接、截图、RAG/索引等业务副作用之前拒绝。
4. 每个工具用 spy/mock 断言其副作用调用次数为 0。
5. 不适合统一动态测试的工具必须写明原因并提供等价验证。
6. AST 检查只作为辅助，不得替代动态测试。
7. 保留可信 session 覆盖伪造 session、缺身份优先于参数校验等现有测试。

### Definition of Done

工具清单与动态测试矩阵一一对应；未覆盖项为 0，或有明确不适用理由及等价测试；空身份不会触发业务副作用。

完成后停止，等待用户审阅。

## Phase 6：条件性优化与环境检查能力边界

**P2-09 / P3-03，非本轮强制施工**

### P2-09 并发上限

只有 Phase 0 证明服务端数量增长或资源峰值存在真实需求时，才引入可配置并发上限。保留失败隔离、超时、顺序稳定和 AsyncExitStack 资源释放。不得为了“看起来更安全”无依据地降低当前 9 个服务端的并发性能。

### P3-03 模型 API 就绪检查

如确有端到端诊断需求，可增加只读 HTTP/API 检查，将结果区分为：
- TCP 端口可达；
- HTTP API 可用；
- 指定模型存在/已加载；
- Embedding 请求可成功。

不得在自检过程中启动模型服务、拉取模型或修改用户配置。该项可以独立立项，不阻塞 P1/P2 修复。

## 最终验收与报告

所有获批阶段完成后：

1. Python 3.14.11 compileall；
2. 设备库存同步定向测试；
3. 多进程归档竞态测试；
4. Request/MCP 相关回归；
5. 全量 pytest 与 CI 网络隔离检查；
6. 命令安全网关；
7. 核对最终 commit SHA 和 GitHub Actions run。

更新：
- MD/reports/functional_issues_checklist.md：标记各问题状态并附修复 commit 与测试证据；
- 新增 MD/reports/fixplan8_acceptance.md：记录获批阶段实际结果。

不得把未执行的真实设备、模型或 GUI 端到端测试标记为通过。

## 当前授权状态

- [x] 已授权追加问题记录并生成本 FixPlan。
- [ ] Phase 0 基线复核：待用户确认。
- [ ] Phase 1 归档并发安全：待用户逐阶段批准。
- [ ] Phase 2 备份不可覆盖：待用户逐阶段批准。
- [ ] Phase 3 CI 解释器修复：待用户逐阶段批准。
- [ ] Phase 4 --host 迁移候选修复：待用户逐阶段批准。
- [ ] Phase 5 MCP 动态门禁补齐：待用户逐阶段批准。
- [ ] Phase 6 条件性优化：不自动启动。

**提交本文件不构成业务代码修改授权。执行 Agent 当前只能阅读本计划；未经用户逐阶段确认，不得修改代码或推送修复。**
