# FixPlan6.1 执行方案（逐 Phase 授权版）

> 基于 `MD/shchedule/fixplan6.md`（2026-12-16 版）与代码库只读审计生成。
> 6.1 为 6.0 的**修订版**：吸收 review 意见，修正 Phase 2 并发设计、Phase 1 身份边界、Phase 6 执行依赖，并调整执行顺序。
> 本文件是**执行规划**，不是整改结果。业务代码改动须在对应 Phase 单独授权后进行。

---

## 修订说明（6.0 → 6.1）

| # | 6.0 的问题 | 6.1 的修订 | 对应章节 |
|---|---|---|---|
| 1 | Phase 2 序号方案 `threading.Lock` + 序号文件 + 原子替换，只解决进程内，跨进程「读—增—写」仍竞争 | **改为消除持久序号**：UUID 事件键作唯一标识，`seq` 降级为读取时行号；仅当审计发现真实消费者才启用跨进程文件锁回退方案 | Phase 2 决策 3 |
| 2 | Phase 2 保留 `set_session()` / 无参 `log_step()` 全局兼容路径，与「不依赖全局状态」目标冲突 | **核心 `run_log` 删除全部全局状态**；兼容边界按调用场景重列；兼容旧接口 ≠ 保留旧全局状态实现 | Phase 2 决策 2 + 兼容边界表 |
| 3 | Phase 1 只查 `session_skills.current()`，可能删一处又在别处用全局推导身份 | 扩大到**全部 7 类会话归属调用**；新增全链路身份一致性测试（Worker → ConversationService → Agent → LLM/MCP） | Phase 1 检查清单 + 测试矩阵 |
| 4 | Phase 3 预定 `SNAPSHOT_PATH` 由 `topology_flood` 导出、`topology_model` 引用 | **改为先审计依赖方向再定归属**；不强行加 `mode` 参数；读写接口由调用关系决定，不新建抽象层 | Phase 3 决策 1/2 |
| 5 | Phase 6 用 Phase 5 改动试跑，被 `dist/` 授权卡住 | **解耦**：协议文档提前建，Phase 1 或 2 完成后即试跑；Phase 5 单独处理 | Phase 6 + 执行顺序 |
| 6 | `-m "not integration"` 被称为「离线测试」 | **重新定义三类测试**；指出 pytest.ini 有 `offline` 标记但 CI 未用、conftest 无网络屏蔽；未建隔离前改称「非集成回归」 | §0.4 |
| 7 | Phase 0 五份文档可能重复记录同一段代码 | **每份文档职责单一**，明确边界，禁止交叉复制 | Phase 0 职责表 |
| 8 | Phase 4 把报告收尾与 GUI 拆分放在一起 | **拆为 4A（报告收尾，先做）与 4B（GUI，独立授权）**；不以「文件大」为重构理由 | Phase 4A / 4B |
| 9 | 未约束 Agent 用「新旧两套实现」让测试通过 | 新增**给 Coding Agent 的硬约束**章节（5 条） | §0.6 |
| 10 | 本地领先远端 4 个提交未推送，缺保护 | 新增**未推送代码保护红线**：禁 reset / rebase / force push / 擅自 push | §0.5 + 红线 |

### 二次 review 补充（6.1 内补强，不推翻架构）

| # | review 意见 | 补充约束 | 对应章节 |
|---|---|---|---|
| S1 | UUID 唯一键 ≠ 写入完整性；两进程同时 append 仍可能交错/损坏 | 明确区分「事件唯一性」与「文件写入完整性」；补单条大小上限、打开模式/追加策略、双平台验证、读取端跳过损坏记录、损坏可诊断不静默吞；双进程测试增加 JSON 合法性校验 | Phase 2 决策 3 + 测试矩阵 |
| S2 | 全链路身份用 `is` 断言过强，等价不可变副本也应通过 | 改为断言 session_id / request_id / context_version / workspace_id 一致；仅当设计要求传原始对象时才追加 `is` 身份断言 | Phase 1 测试矩阵第 6 项 |
| S3 | 报告写入被忽略目录导致 commit 无报告、无法追溯 | **实测纠正**：`docs/`、`MD/` 整目录被忽略，入库数均为 0（含 `docs/audit/` 与 fixplan 本身）；新增 §0.7 明确分类与入库出口 | §0.3 第 5 步 + §0.7 + Phase 0 验收 |
| S4 | 离线隔离不能只靠 monkeypatch socket | 拆两层：测试级防护（socket guard / 禁外部 API / 隔离环境变量）与环境级防护（CI/独立环境真正限网）；后者才可称可靠离线验证 | §0.4 + Phase 6 |

### 三次 review 补充（6.1 内补强，不推翻架构）

| # | review 意见 | 补充约束 | 对应章节 |
|---|---|---|---|
| S5 | Phase 1 检查清单含 `set_session()`，Phase 2 才正式删它，阶段边界冲突 | Phase 1 **只识别调用链 + 记录迁移方案，不改日志接口/不删调用**；实际删除 move 全部留给 Phase 2。7 类清单仍全覆盖，但按「谁改」拆两栏 | Phase 1 检查清单 + 实施顺序 + 验收 |
| S6 | 一次 `write()+flush()` ≠ 跨平台原子；有限测试不能证明所有条件安全 | 不把一次 write 当原子性保证；双进程测试**必须走真实 `run_log` 写入接口**（不模拟 write）；覆盖大量/变长/并发启动/异常退出/末尾残缺；**若要求跨平台硬保证，则以所有写入者共同遵守的文件锁为默认方案**，锁不作为测试失败后的补丁；明确 Windows/Linux 锁 API 差异 | Phase 2 决策 3b + 测试矩阵 |
| S7 | `.gitignore` 未授权时不该让 Phase 0「报告未入库仍通过」 | 明确：不授权改 `.gitignore` → Phase 0 可完成只读审计并交付文档，但**「文档入库出口未完成」列为未通过项，不得按完整验收提交**，停等授权；并说明 Git 父目录忽略需先放行父目录的规则 | §0.7 + Phase 0 验收 + 红线 |
| S8 | 九项质量指标缺口径，报告看似完整却无法横向比较 | 指标分**客观指标（固定命令自动生成 + 固定比较基线）**与**审查指标（Agent 提供证据 + 人工结论）**；逐项定义 LOC/函数/圈复杂度/Wrapper/重复逻辑的统计口径与基线 | Phase 6 实施 + 验收 |

---

## 0. 基线与执行协议

### 0.1 基线事实（2026-12-16 审计，HEAD `a2c8708`）

| 项目 | 实测值 | 说明 |
|---|---|---|
| 工作区 | 干净，`main` 分支 | 无未提交改动 |
| 本地 HEAD | `a2c8708` | `fix(topology): validate parent relations against real graph edges` |
| 远端 `main` | `f4195f3` | **本地领先 4 个提交**：`dda7505`、`4aa2b4b`、`35723a6`、`a2c8708`，全部未推送 |
| Python | `.venv` = **3.14.11** | 符合 fixplan6 第 13 行要求 |
| 基线定向测试 | 129 passed / 1 skipped | `test_run_log` + `test_session_skills` + `test_data_report` + `test_rag` + `test_workflow_patrol` + `test_workflow_report`，EXIT=0 |
| Go 代码 | **不存在** | fixplan6 第 14 行 gofmt/build/vet 条款不适用，本项目为纯 Python |

### 0.2 与历史计划的关系（避免重复施工）

| Phase | 历史处置 | 本轮定位 |
|---|---|---|
| P0 审计 | `docs/audit/` 已有 4 个文档，但 `global_state_inventory.md` 基线是 `d1907a3`（过期） | **重做并补齐**，不是从零 |
| P1 Session 身份 | fixplan1 P3 已建 `RequestContext`（frozen），但仍有隐式 `current()` 回退 | **收尾残留**，不是重建 |
| P2 日志隔离 | 未处理；`run_log.py` 仍是全局 `_session/_dir/_seq` | **真实缺口**，核心工程 |
| P3 拓扑入口 | fixplan5 阶段 2 已统一方向真值；快照读取仍双路径、`_worst()` 双实现 | **残留清理** |
| P4A 报告收尾 | fixplan4 第 1 条 + fixplan5 阶段 1 W3 已改 `_finalize_report`；`run_patrol` 仍重复重写 | **重复责任方收敛** |
| P4B GUI | 已有 `service_coordinator.py` / `command_dispatcher.py` / `store.py` | **独立授权**，不因文件大就重构 |
| P5 资源清理 | `.gitignore` 已覆盖大部分运行期数据；`dist/` 仍 tracked 1236 文件 | **需用户决策**，不擅自删 |
| P6 质量协议 | 不存在 | **新建并提前试跑** |

### 0.3 每个 Phase 固定流程（不得跳过）

1. 只读审计 → 更新本文件对应 Phase 的「现状证据」（含文件:行号）；
2. 输出本 Phase 实施清单，**等待用户授权**；
3. 实施（严格限定在清单文件内）；
4. 按 §0.4 三类测试验证；
5. 生成阶段报告并按 §0.7 分类处理：审计文档与**阶段最终报告**入库，临时运行报告可忽略；
6. 独立 commit（**报告中确认最终报告已入库**，按 §0.7 核验），**默认不推送**；推送需用户显式授权。

### 0.4 测试分类与命令（重新定义）

`-m "not integration"` **不等于离线测试**：它只是按标记排除，`pytest.ini:8` 另定义了 `offline` 标记但 CI 未使用；`tests/conftest.py:21` 的 autouse 夹具只隔离「技能根目录 / 日志根目录」到临时目录，**没有任何 socket / 网络屏蔽机制**。未标记 `integration` 的测试仍可能发起网络请求。

| 类型 | 目的 | 判定标准 | 命令 |
|---|---|---|---|
| **定向测试** | 验证本阶段修改 | 只跑本阶段涉及文件 | `pytest <files> -q --no-header --basetemp=<unique>` |
| **完整回归** | 验证整个工程 | 全量收集，含 integration | `pytest -q --no-header --basetemp=<unique>` |
| **非集成回归**（当前 CI 口径） | CI 快速门禁 | `-m "not integration"`，**仅表示未打集成标记，不保证无网络** | `pytest -m "not integration" -q --no-header --basetemp=<unique>` |
| **离线测试**（目标态，尚未建立） | 明确禁止外部网络依赖 | 须同时满足两层防护（见下）+ 打 `offline` 标记 + 不依赖 integration 资源；**仅 socket monkeypatch 不够** | 待 Phase 6 建立后使用 |

**离线测试分两层（S4，缺一不可称「可靠离线验证」）**：

1. **测试级防护**（开发阶段可用）：Python 层 socket guard + 禁用外部 API client + 隔离环境变量（代理 / key / host）。局限：拦不住子进程、原生扩展、第三方工具发起的网络访问。
2. **环境级防护**（才配称可靠）：在 CI job 或独立容器中真正限制外部网络访问（如容器 `--network=none`、CI 网络策略 / 防火墙白名单），使任何绕过 Python 层的访问也失败。

**约束**：在网络隔离夹具落地前，**不得**把「非集成回归」称为「离线测试」；报告中统一写「非集成回归（CI 口径）」。只做了测试级防护时写「测试级离线（不含环境级隔离）」，不得简称「离线测试」。Phase 6 的质量协议须把这两层作为独立可授权任务。

补充命令：

```bash
.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tests
git diff --check
# 敏感信息扫描：仅对本次修改文件
```

强制项：`--basetemp` 每次唯一路径（固定目录会触发批量删除保护，导致退出码假失败）。

### 0.5 未推送代码保护红线

本地 ahead 4（`dda7505` / `4aa2b4b` / `35723a6` / `a2c8708`），**这批提交是待保护的成果**：

- 禁止 `git reset`（任何形式）、`git rebase`、`git checkout --` 覆盖未提交改动；
- 禁止 `git push` / `git push --force`，除非用户当次明确授权；
- 禁止修改、合并、篡改上述 4 个提交；
- 每 Phase 只做**新增提交**，不改写历史；
- 任何需要"清理历史"的操作一律停等用户确认。

### 0.6 给 Coding Agent 的硬约束（防止新旧两套实现）

这是本轮最强调的规则，直接对应历史上「不断在旧代码上加新函数/新包装层，但没真正解决架构问题」的坑：

1. **修改前**必须识别旧实现的真实调用方（`grep` 结果写进阶段报告），没有调用方证据不许动；
2. **修改后**必须确认新入口已接管旧入口的全部职责，用测试证明；
3. 旧入口不再使用时**必须评估删除**，不能"先留着再说"；
4. **禁止**新增 Wrapper / Adapter / V2 / Legacy 去调用旧实现，然后宣称重构完成；
5. 因兼容性**暂时不能删除**的，必须记录「具体依赖方 + 移除条件 + 责任人/时间点」，写进阶段报告的「遗留问题」。

验收时逐条对照，任一条不满足则该 Phase 不得提交。

### 0.7 文档入库出口（S3：避免「报告存在但 commit 里没有」）

**实测纠正（2026-12-16）**：`docs/`、`MD/` 两个目录被 `.gitignore:83,85` 整目录忽略，`git ls-files docs/` 与 `git ls-files MD/` 均返回 **0 文件**。因此不只是阶段报告，**Phase 0 的 `docs/audit/` 审计文档、以及 fixplan / 执行方案本身，当前也全部未入库**。原以为「`docs/audit/` 没问题」不成立。

**分类出口**（不强求所有日志/临时文件入库，只保证需长期追溯者有仓库记录）：

| 文档类别 | 例子 | 是否入库 | 出口方式 |
|---|---|---|---|
| 审计产物 | `docs/audit/*_inventory.md`、`*_baseline.md` | **必须入库** | 调整 `.gitignore`：从整目录 `docs` 改为忽略具体运行期子目录，为 `docs/audit/` 开白名单 |
| 阶段最终报告 | `MD/reports/phase_*`、`docs/implementation/phase_*` 的**定稿** | **必须入库** | 同上，为选定目录开白名单；或在提交时对该定稿文件单独处理并写入阶段报告 |
| 临时运行报告 / 过程日志 | 中间草稿、`logs/`、`.pytest_*`、临时评测 | 可忽略 | 保持被忽略，不入库 |
| 规划文档 | `MD/shchedule/fixplan*.md` | 建议入库 | 作为执行依据应可追溯，与审计文档同策略 |

**出口规则**：
- 工程上优先**收敛 `.gitignore`**（把 `docs` / `MD` 的整目录忽略改为「忽略运行期内容 + 白名单放行上述文档」），使 `git add` 无需 `-f`；
- 严格遵守项目约定：**`git add` 不加 `-f`**（工作记忆硬约束）。因此不走 `git add -f`，而是调整忽略规则让目标文件可被普通 `git add` 纳入；
- 调整 `.gitignore` 本身是**独立可授权动作**，放在 Phase 0 处理，不夹带在业务 Phase 里；
- **Git 忽略规则要点（S7）**：Git 对忽略父目录下的子项默认不再追踪——只写 `!docs/audit/` 不够，必须先放行父目录（`!docs/`），再逐级放行目标目录与文件。示例（原型，实施时按实际目录调整）：
  ```gitignore
  docs/*
  !docs/audit/
  !docs/audit/*.md
  !docs/implementation/
  MD/*
  !MD/shchedule/
  !MD/shchedule/*.md
  !MD/reports/
  ```
  （原 `docs`、`MD` 整目录规则须先移除或改为 `docs/*` / `MD/*`，否则 `!` 子规则不生效。）
- 每 Phase 提交前用 `git diff --cached --name-only | grep <报告路径>` 确认最终报告进了暂存区；没进就不得提交。

**授权边界与验收（S7，硬约束）**：
- **若用户未授权修改 `.gitignore`**：Phase 0 仍可完成只读审计、交付 5 份审计文档（本地存在），但「文档入库出口」必须列为**未通过项**，**不得按完整验收标准提交**——停等用户授权后再完成提交。绝不允许出现「报告没入库但 Phase 0 通过」。
- 授权后验收：`git ls-files docs/audit/ MD/shchedule/` 能列出对应审计/规划文档；每阶段最终报告 `git ls-files` 可见。临时报告不强制入库。

---

## Phase 0：工程基线与全局状态审计（P0）

### 现状证据
- `docs/audit/` 已有：`global_state_inventory.md`（基线 `d1907a3`，过期）、`architecture_audit.md`、`dependency_graph.md`、`test_baseline.md`。
- fixplan6 要求的 5 个产物中，只有 `global_state_inventory.md` 存在；其余 4 个缺失。
- 现有清单已记录关键全局态：`session_skills._pinned/_cache`、`run_log._session/_dir/_seq`、`topology_flood.SNAPSHOT_PATH` 等，但行号与调用关系已过时。

### 五份文档的职责边界（每份只负责一个问题，禁止交叉复制）

| 文档 | 唯一职责 | 明确不写什么 |
|---|---|---|
| `global_state_inventory.md` | **全局状态在哪里**：模块级可变变量、路径常量、缓存、锁 | 不写调用链、不写重复逻辑 |
| `session_call_chain.md` | **请求身份如何流转**：GUI `_send` / CLI `main.py` / 每个 MCP 工具入口 → `RequestContext.create`，以及哪里仍在全局推导 | 不列全局状态清单、不列体积统计 |
| `duplicate_logic_inventory.md` | **哪些逻辑重复**：重复函数、Wrapper/Adapter/Legacy、同职责模块。锚点：`topology_impact._worst():24` 与 `topology_redundancy._worst():28` | 不写废弃判定、不写规模基线 |
| `deprecated_code_inventory.md` | **哪些代码可以清理**：无调用方函数/旧接口/失效兼容路径，每条附 grep 证据 | 不重复 duplicate 文档内容 |
| `refactor_baseline.md` | **工程规模与质量基线**：文件行数、函数数、圈复杂度热点、`git ls-files` 资源清单、各类测试耗时 | 不写具体问题诊断 |

每份文档内部每条发现仍须含：文件路径 / 函数或类名 / 当前调用关系 / 问题证据 / 影响范围 / 修改建议 / 是否存在兼容性依赖（七要素）。

### 一次性文件清单（只读，勿零散搜索）
- 源码：`core/session_skills.py`、`core/request_context.py`、`core/run_log.py`、`core/agent.py`、`core/llm_client.py`、`core/rag.py`、`core/device_manual.py`、`core/conversation_service.py`、`core/data_report.py`、`gui/worker.py`、`gui/main_window.py`、`mcp_tools/tools/*.py`
- 工具：`tools/` 全部 `*.py`、`main.py`
- 统计：`git ls-files dist data knowledge` + `wc -l`

### 入库出口（§0.7 落地）
- 收敛 `.gitignore`：将 `docs` / `MD` 整目录忽略改为「忽略运行期内容 + 逐级放行父目录与白名单子目录（`!docs/` → `!docs/audit/` → 文件；`MD/` 同理）」，使定稿文档可被普通 `git add` 纳入，**不用 `-f`**；
- 该 `.gitignore` 改动是 Phase 0 内的**独立授权动作**。

### 验收（S7：入库出口为硬门槛）
- 5 份文档齐全、职责单一、无交叉复制；
- **不改业务代码**，独立 commit（仅文档 + 必要的 `.gitignore`）；
- `git add` 全程不用 `-f`；
- **授权了 `.gitignore`**：验收要求 `git ls-files docs/audit/ MD/shchedule/` 能列出审计/规划文档，最终报告已入库，方可提交；
- **未授权 `.gitignore`**（S7）：可交付 5 份文档供审阅，但「文档入库出口」记为**未通过项**，**本 Phase 不提交**，停等授权后补做入库再提交；禁止「报告未入库却判定 Phase 0 通过/已提交」。

---

## Phase 1：Session 身份传递完整化（P0）

### 现状证据
`RequestContext` 已冻结且字段齐全（`core/request_context.py:64-110`：workspace_id / session_id / request_id / context_version / device_id / route）。残留的隐式全局回退见下方检查清单。

### 会话归属调用检查清单（不止 `current()`，7 类全覆盖）

**阶段边界（S5，先读这条）**：7 类全部要**识别**，但按「谁负责改」拆分——

- **Phase 1 负责改**：#1（除日志相关调用）、#3、#4、#5、#6 的业务路径，以及 #7 中身份传递部分；
- **Phase 1 只识别 + 记录迁移方案，不改**：#2 `run_log.set_session()` 与 `session_skills.py:156` 的同步逻辑——**实际删除调用、改 `run_log` 接口全部留给 Phase 2**（避免 Phase 1 提前改掉 Phase 2 的职责，造成阶段边界冲突）；
- **Phase 1 只识别 + 记录，留给 Phase 3**：#7 中快照常量/路径配置部分。

即：清单是**审计清单**（7 类全覆盖、不遗漏），不是「Phase 1 全改」清单。跨阶段的项在阶段报告写明「已识别、迁移方案、责任阶段」。

| # | 检查对象 | 已知位置 | Phase 1 的处理 | 责任阶段 |
|---|---|---|---|---|
| 1 | `session_skills.current()` | `rag.py:210`、`data_report.py:129,151`、`device_manual.py:624,691`、`_manual_common.py:15`、`create_device_manual.py:76`、`list_device_manuals.py:58` | 业务路径改显式 session；展示层白名单需注释+测试 | Phase 1 |
| 2 | `run_log.set_session()` | `worker.py:526`、`session_skills.py:156` | **仅识别调用链 + 记录迁移方案，不删不改** | **Phase 2** |
| 3 | 全局 Session 缓存读取 | `session_skills._cache` / `_pinned`（:53-54、:110-124、:164-165） | `_pinned` 限定为 UI/CLI 展示层 | Phase 1 |
| 4 | 手册目录路径推导 | `device_manual.py:80,89,153,472` | 显式 session，CLI 兼容入口单独标识 | Phase 1 |
| 5 | RAG 历史摘要读取 | `rag.py:184,210,296` | `_run_log_digests()` 必填 session_id | Phase 1 |
| 6 | 报告归属判断 | `data_report.py:129,151` | 显式传入，`is_current` 由 GUI 传 | Phase 1 |
| 7 | 拓扑快照默认路径 | `topology_model.py:166`、`topology_flood.py:990-1014`、`discover_topology.py:108-118` | 仅识别身份传递；快照常量/路径配置留 Phase 3 | Phase 1 识别 / Phase 3 改 |

### 实施顺序
1. `rag.py`：`_run_log_digests()` 增加必填 `session_id`；`rebuild()` 从 RequestContext 或显式 session 传入；删 `current()`。
2. `device_manual.py`：路径函数（:80/:89/:153/:472/:624/:691）统一显式 session；`session=""` 仅作 **CLI 兼容入口**并标注边界，内部一次解析、不重复推导。
3. `data_report.py`：归属判定显式传入；UI 的 `is_current` 由 GUI 传入，不读全局。
4. MCP 三处：展示文案的 `current()` 保留但标注「展示层」；建档/列举路径必须显式 session，无 session 返回明确错误，不静默回落。
5. `session_skills.py`：`_pinned` 定位为 UI/CLI 展示层；`current()` 保留为展示层 API，业务执行路径禁用。**注意（S5）**：`session_skills.py:156` 与 `worker.py:526` 的 `run_log.set_session()` 同步逻辑本阶段**只记录不改**，删除与接口迁移归 Phase 2；本阶段不得提前移除这些调用。

### 测试矩阵
新增 `tests/test_session_identity_flow.py`：
1. A/B 两个 RequestContext 交错，`rag._run_log_digests(session_id=...)` 只返回各自会话；
2. UI 切换 `_pinned` 后，已冻结请求的 skill/manual 路径不变；
3. 手册读写/历史/上下文注入归属一致；
4. MCP 工具无 session 返回明确错误而非全局回落；
5. CLI 兼容路径有专项测试并标注边界；
6. **全链路身份一致性**：GUI Worker → `ConversationService` → `Agent` → LLM / MCP 每一跳，用可注入 spy 记录各层收到的 ctx，断言身份**字段一致**：`session_id`、`request_id`、`context_version`、`workspace_id` 四个字段逐跳相同。
   - **不强制** `is` 对象身份断言：模块合法构造等价的不可变 `RequestContext` 副本也应通过；要防的是**身份漂移**，不是限制内部实现。
   - 仅当某处设计明确要求「传原始冻结对象」（如审批签名绑定 ctx 引用）时，才在该跳追加 `is` 断言，并在测试注释写明理由。

### 验收
- 检查清单 7 类**全部识别**（审计覆盖），Phase 1 责任项全部处理，业务执行路径的身份推导入口零隐式全局回退；
- **阶段边界（S5）**：#2（`run_log.set_session()` / `session_skills.py:156` 同步逻辑）与 #7 快照配置未被 Phase 1 修改，仅在阶段报告登记「已识别 + 迁移方案 + 责任阶段」；`git diff` 中不出现对 `core/run_log.py` 的改动；
- 每个兼容接口有边界注释 + 测试；
- 全链路测试通过。

---

## Phase 2：运行日志 Session 隔离（P0）

### 现状证据
`core/run_log.py` 完全依赖全局状态：
- `:39-41` `_session` / `_dir` / `_seq`；`:54-61` `set_session()` 重置全局 seq、算目录；
- `:90-95` `_stamp()` 从全局取 session 和自增 seq；
- `:149-164` `log_step()` **无 session_id / request_id**；`:109-146` `log_call()` 同；
- `:167-190` `read_session()` / `list_sessions()` 只按 tag 读，无 session 校验。

调用方：`agent.py:581-583` `log_step()` 未传身份；`llm_client.py` 的 `log_call()` 未传身份；`worker.py:524-526` `set_session()` 全局切换。

**支撑决策的新证据**：`data_report.py:264` 导出时明确排除 `("kind","ts","seq","session")`，即 `seq` **没有生产消费者**；全库唯一断言是 `test_run_log.py:41`（`seq == 1` / `== 2`）。因此序号是展示字段，不是业务主键。

### 设计决策（先定后做，避免反复）

**决策 1 — 接口**：`log_step()` / `log_call()` / `event()` 增加必填关键字 `session_id`、`request_id`（`run_log` 不接收 `RequestContext` 对象，保持低耦合；由调用方从冻结 ctx 取字段传入）。

**决策 2 — 兼容边界（兼容旧接口 ≠ 保留旧全局状态实现）**：

| 调用场景 | 目标行为 | 全局状态 |
|---|---|---|
| Agent 请求 | **必须**传 `session_id`、`request_id` | 禁止读取 |
| LLM 请求 | 继承当前 RequestContext 身份 | 禁止读取 |
| GUI Worker | **不再**通过 `set_session` 切换日志归属；从 ctx 显式传 | 移除该调用 |
| CLI | 入口（`main.py`）显式提供 session，逐次调用传入 | 核心模块无全局 |
| 历史实验代码 | 先审计调用方：无调用方直接删；有则迁移到显式传参 | 不留双轨 |

- **核心 `run_log.py` 删除 `_session` / `_dir` / `_seq` 三个全局**，不保留任何进程级会话指针。
- `set_session()` 不作为核心日志接口保留。CLI 若需便利，在 `main.py` 侧持有局部 session 变量并显式传参；不在 core 里复活全局。
- 无参 `log_step()` 同理：不保留。历史调用方按上表迁移或删除。

**决策 3 — 序号：消除持久序号，而非保护它（唯一键用 UUID）**：

- 每行日志写入时生成真正唯一键 `event_id = uuid4().hex`（或 `f"{request_id}:{ts_ns}"`），作为跨进程唯一标识；
- `seq` **不再在写入时分配/持久化**，降级为**展示字段**：读取时按文件内行序生成（JSONL append-only，文件行序即写入顺序），保证「查看第几条」的语义，不保证跨进程严格单调；
- 删除 `_seq` 进程级状态与任何序号文件；**不引入跨进程序号文件锁**——避免为生成一个展示数字引入比日志本身更复杂的状态管理。

**决策 3b — 写入完整性（S1，独立于事件唯一性）**：UUID 只解决「ID 不撞」，**不保证**两进程同时写时 JSONL 记录不交错/不损坏。写入规范必须逐条明确：

1. **事件唯一性 vs 写入完整性是两件事**：`event_id` 唯一 ≠ 文件记录完整。两者分别验证，不可用前者测试冒充后者。
2. **单条记录大小上限**：写入前对序列化后的单行做长度检查，超过上限（建议 64 KiB，含转义膨胀）截断 `payload` 并加 `truncated=true` 标记，或在超限时拒写并 `stderr` 告警；不让超长记录放大撕裂风险。
3. **打开模式与追加策略**：以 `open(path, "a", encoding="utf-8")` 追加模式（**禁止 `"w"` 覆盖**），单行先 `json.dumps(..., ensure_ascii=False)` 完整序列化成内存中的一个字符串，确认不含裸 `\n`（换行转义为 `\\n`）后写入整行 + `\n` 并 `flush()`；禁止对同一条记录分多次 `write()`。
   - **一次 `write()` 不等于跨平台原子性（S6）**：`TextIOWrapper`、编码转换、用户态缓冲、底层 `write` 与 OS append 语义叠加，Python 层的一次调用无法证明单条记录在所有条件下原子。因此**不得把「一次 write+flush」当作原子性保证**，它只是减少撕裂概率的必要条件，不是充分条件。

4. **写入串行化 = 默认硬保证，不是事后补丁（S6）**：若把「跨进程写入完整性」作为**工程硬保证**，默认采用**所有写入者共同遵守的 OS 文件锁**串行化「写入 + flush」临界区，**而非等某个平台测试失败再补锁**。两种可选口径，实施前必须二选一并写进决策记录：
   - **口径 A（推荐，硬保证）**：用 OS 文件锁；所有写入路径（Agent / LLM / CLI / 任何工具）都必须走同一把锁，缺一即破坏保证；
   - **口径 B（尽力而为）**：无锁 append-only，接受极端交错可能，报告明确标注「非硬保证」，仅用于确实无需强一致的场景。
   - **锁的 Windows / Linux 差异必须明确**（`msvcrt.locking` 与 `fcntl.flock` 用法不同）：① 锁定区域——`msvcrt.locking(fd, LK_LOCK, n)` 按字节区间且不能越过文件尾，通常锁一个专用 `.lock` 文件的固定字节，不锁日志数据文件本身；`fcntl.flock(fd, LOCK_EX)` 锁整个文件描述符。② 锁文件初始化——先用 `O_CREAT` 确保 `.lock` 文件存在再取 fd。③ 异常释放——用 `try/finally` 保证解锁；`msvcrt` 解锁用 `LK_UNLCK` 且需回到相同文件位置，`flock` 用 `LOCK_UN`。④ 多进程协作规则——所有进程用同一锁文件绝对路径 + 同一取锁顺序，超时/阻塞策略统一（如统一超时时长后降级告警），禁止有的路径加锁有的不加。
5. **双平台验证**：Windows 与 Linux 分别跑同一套双进程并发写测试，覆盖口径 A 或 B 的选定实现。两平台 append / 锁语义不同，只测一个不得宣称跨平台成立。
6. **读取端完整性校验**：`read_session()` 逐行 `json.loads`，解析失败或缺少 `event_id` 的行判为**不完整/损坏行**——默认跳过并在返回值附 `corrupt_lines: [{lineno, raw_prefix, reason}]`，**不得静默吞掉**；同时保留该行原始前缀（限长）供诊断，不让损坏证据消失。
7. **可诊断、不静默**：任何截断、损坏行、写入异常都要有可观测出口（`stderr` 告警 + 返回结构中的诊断字段 + 计数），阶段性报告汇总。

**回退条件（仅当审计发现真实消费者时启用）**：若 Phase 2 只读阶段发现生产代码依赖 `seq` 的跨进程严格单调唯一（目前证据显示没有），才启用持久序号文件锁方案：`fcntl.flock`（Linux）/ `msvcrt.locking`（Windows）把「读取—递增—持久化」放在同一临界区。启用须在阶段报告写明理由，且仍受 §0.6 约束。**注意：此回退仅针对序号单调性，不替代决策 3b 的写入完整性要求。**

**决策 4 — 目录/读取**：文件路径由显式 `session_id` 决定，不依赖 `_dir`；`read_session(session_id, day)` 显式参数，摘要只能读指定 session；读取须执行决策 3b 第 6 条的完整性校验。

### 实施文件清单
`core/run_log.py`、`core/agent.py`、`core/llm_client.py`、`core/conversation_service.py`、`gui/worker.py`、`core/session_skills.py`（`use_session` 同步逻辑）、`main.py`（CLI 显式 session）、`core/data_report.py`（导出排除项不变，补 event_id 说明）、`tests/test_run_log.py`、`tests/test_data_report.py`、`tests/conftest.py`；新增 `tests/test_run_log_isolation.py`。

### 测试矩阵
fixplan6 强制 7 项：
1. A、B 请求交错写日志，各自文件独立；
2. A 运行期间切 UI 到 B，A 日志仍属 A；
3. A、B 日志文件互相独立（序号降级后不再断言「各自从 1 开始」，改为断言文件隔离 + event_id 唯一）；
4. **双进程并发 + JSON 完整性**（S1 + S6：两个独立 Python 进程 `subprocess` 各写 N 行到同一 (session, day)，分别断言两类性质）：
   - **走真实接口（S6 硬性）**：子进程必须调用真实的 `run_log` 写入接口（`log_step` / `log_call`），**禁止在测试里单独模拟一次 `write()`** 代替——否则测的不是生产路径。选定口径 A/B 后，测试覆盖的是含锁（或明确无锁）的真实实现；
   - **唯一性**：所有 `event_id` 全局唯一、两进程身份（session_id/request_id）正确；
   - **写入完整性**：`read_session()` 后**逐行 `json.loads` 全部成功**，记录数 == 2N（异常退出用例按其实际成功数断言），无撕裂/无丢失；
   - **场景矩阵（S6，不止一次有限测试）**：大量记录（如 N≥500）、**不同长度**（短 payload 与 64KiB 边界附近混合）、**并发启动**（两进程同时起、重复多轮）、**异常退出**（子进程写到一半被 kill，验证已写记录仍合法、末尾残缺被隔离）、**末尾残缺记录**（人为追加半行 JSON，读取端识别为损坏行、隔离跳过并产出 `corrupt_lines` 诊断，不静默吞）；
   - **双平台**：该测试在 Windows 与 Linux 各跑一次（CI 至少覆盖其运行平台；另一平台可单独授权 job 或本地验证并记录），覆盖所选口径的锁实现；
   - 单条超长 `payload` 触发截断/拒写策略，写入端与读取端行为可预期；
   - **证据边界**：测试通过只证明「已覆盖场景下未观察到交错」，不得在报告中表述为「已证明跨平台绝对原子」；若选口径 B（无锁硬保证缺失），报告须显式标注。
5. LLM 调用日志与工具调用日志的 session_id/request_id 一致；
6. 无跨 Session 文件覆盖；
7. 摘要/读取只能取指定 session。

补充：同一进程内两线程并发写，验证行不丢失（保留原线程级断言）。

### 验收
- 上述 7 项 + 线程级补充全部自动化；
- `grep -rn "set_session" core/ gui/` 业务路径零命中；核心 `run_log` 无 `_session/_dir/_seq`；
- **写入完整性（S1 + S6）**：双进程测试走真实 `run_log` 接口（非模拟 write）、含逐行 JSON 合法性断言（不只是 event_id 唯一）；覆盖大量/变长/并发启动/异常退出/末尾残缺场景；Windows / Linux 双平台有验证记录；口径 A（文件锁）或 B（尽力而为）已明确选定并记录，锁的跨 API 差异（区域/初始化/异常释放/协作）已落实；报告不宣称「证明绝对原子」；
- 全量回归无回归。

---

## Phase 3：拓扑架构入口统一（P1）

### 现状证据
- MCP 工具已接受显式 session：`topology_summary.py:11`、`topology_mermaid.py:10`、`load_discovered_topology.py:12`、`get_topology_snapshot.py:11`、`discover_topology.py:47-118` — 比 fixplan6 假设先进，无需新增 session 参数。
- 残留双路径：`topology_flood.py:59` 与 `topology_model.py:18` **两处 `SNAPSHOT_PATH` 常量**；`topology_model.py:166` `path = path or SNAPSHOT_PATH` 全局兜底；`topology_flood.py:990-1014` save/load 双路径；`discover_topology.py:108-118` 无 session 仍用 `current()` 双写副本。
- 重复逻辑：`topology_impact.py:24` 与 `topology_redundancy.py:28` 各一个 `_worst()`。

### 决策（先审计，不预定设计）

**决策 1 — 常量归属由依赖审计决定**：先查 `topology_flood` 与 `topology_model` 的互相依赖关系，再决定哪个模块拥有快照路径配置；若发现互相依赖，放到**已有的公共配置模块**（如 `core/paths.py`），**不新建抽象层**。6.0 预设的「从 flood 导出、model 引用」只在审计确认单向依赖时采用。

**决策 2 — 读写接口由调用关系决定，不用模糊 `mode` 参数**：明确区分四种语义，但**是否落成四个函数由现有调用关系决定**，不为形式统一强行加接口：
- Session 快照读取 / Session 快照写入；
- CLI 全局快照读取 / CLI 全局快照写入。
- 6.0 的「传 `mode` 统一处理」方案作废（语义混淆、易误用）。

### 实施顺序
1. 完成依赖方向审计，把结论写进阶段报告，再定常量归属；
2. MCP 路径强制显式 session，禁止回落全局；CLI 全局路径显式标注并留测试；
3. `discover_topology.py` 无 session 的 `current()` 双写：确认有效调用方后迁移或删除；
4. `_worst()`：若两处职责与语义完全一致，统一到一个公共实现；若仅数行且语义有别，保留两处并加注释，**不为消除少量重复创建过度抽象**（fixplan6 第 252 行）；
5. 待清理函数先 `git grep` 确认零调用方才删。

### 测试矩阵
- A/B session 快照读取互不影响；无快照时不读其他 session 全局数据；
- MCP 无 session 明确拒绝；CLI 全局路径有测试；
- 已有拓扑测试（含 `test_topology_relation_trust.py`）全绿。

---

## Phase 4A：工作流报告收尾（P2，先做）

### 现状证据
- `core/workflow_engine.py:504-540` `_finalize_report()`：run 结束后按最终结果重写 Markdown + JSON，并同步步骤 output；
- `core/workflow_patrol.py:133-140` `run_patrol()`：engine.run() 返回后**再次** `workflow_report.build/write/write_json`；
- 两者写同一批文件，`run_patrol` 的重写会把 `_finalize_report` 的状态同步覆盖。

### 实施
1. 定唯一报告责任方：推荐 **WorkflowEngine**（持有最终结果和步骤状态）；`run_patrol` 删除重写块，只保留 `result` 返回与摘要；异常退出由 engine `_finalize_report` 覆盖。
2. 补测试：engine 单独跑报告只写一次；`run_patrol` 不二次写；异常退出仍有终态报告；Markdown/JSON 内容一致。

### 验收
报告文件只被写一次（monkeypatch 计数）； WorkflowResult / 报告文件 / 步骤 output 三处状态一致。

---

## Phase 4B：GUI 渐进拆分（P2，独立授权，不与 4A 混提）

### 原则：不把「文件大」直接当成重构任务
`gui/main_window.py` 2793 行只是观察信号，不是拆分理由。拆分前必须先证明存在真实耦合问题。

### 前置条件（全部满足才启动）
1. 4A 已完成、报告收尾稳定；
2. 观察 Session / Worker / 事件处理的**真实耦合**，记录具体痛点（不是行数）；
3. 选一个**有明确输入输出边界**的功能域（如会话管理或工作区管理，`store.py` 已有支撑）；
4. 画出该域的信号/槽与生命周期清单，作为迁移对照。

### 实施
复用 `service_coordinator.py` / `command_dispatcher.py` / `store.py`，**每次只迁一个功能域**，禁止一次性重写 2793 行文件，禁止新建重复 Controller。

### 验收
原有 GUI 操作正常；信号槽完整；Worker 生命周期不受影响；commit diff 中 Controller 类数量不增加。

---

## Phase 5：仓库资源和历史代码清理（P2-P3，最后做）

### 现状证据
- `dist/`：**tracked 1236 文件，270MB**；`.gitignore` 注释写「打包产物入库」，但只忽略 `dist/NetworkClaw/logs` 与 `dist/NetworkClaw/data`；
- `data/Rag_data/` tracked 66 文件；`knowledge/` tracked 179 文件（1.2MB）；
- 工作记忆记载的「dist 已 gitignore」与实测冲突 — **以实测为准，先问用户**，不擅自 `git rm -r --cached`；
- 运行期数据（logs / session / config_snapshots / workflow_reports / pasted_images 等）已在 `.gitignore` 正确覆盖。

### 实施（每项单独授权）
1. 出 `git ls-files` 明细与体积报告，标注「可重建 / 原始资料 / 运行数据」三类；
2. `dist/` 是否移出 Git：**需用户决策**（270MB、1236 文件）；若同意，`git rm -r --cached dist` + 明确 `.gitignore`，**不删本地文件**；
3. `data/Rag_data/` 是否可由 `python -m core.rag --rebuild` 重建，确认后再决定；
4. 历史代码清理：只删「零调用方 + 有替代 + 有回归测试」三项齐备的项，逐条列证据；
5. 评估 GitHub Releases / CI Artifacts 作为打包产物替代（可选，不阻塞）。

### 验收
仓库只留必要源文件与原始知识库；无因清理丢失功能；每项删除有调用方证据 + 测试。

---

## Phase 6：长期代码质量控制（P2，提前建、解耦 Phase 5）

### 现状证据
- 无任何 review/quality 协议文档（`docs/audit/` 只有 4 个审计文档）；
- `pytest.ini:8` 定义了 `offline` 标记但 CI 未用；`conftest.py:21` 无网络屏蔽 — **真正离线测试机制尚未建立**。

### 实施（新建，不改业务逻辑）
1. 建立 `docs/review_protocol.md` + 在 `CONTRIBUTING.md` 增加引用，规定每次 Agent 修改后自动产出 9 项：
   ① 变更范围报告；② 增/删/改行数；③ 增删函数数量；④ 新增 Wrapper/Adapter 数量及理由；⑤ 重复逻辑变化；⑥ 圈复杂度变化；⑦ 静态检查结果；⑧ 测试与回归结果；⑨ 未解决风险。
2. **指标口径统一（S8：同一工具 + 同一口径 + 明确基线，否则报告无法横向比较）**。9 项分两类：

   **客观指标（固定命令自动生成，可重复验证）**：

   | 指标 | 固定口径（写进协议，不得每次现定） | 比较基线 |
   |---|---|---|
   | LOC（② 增删行数） | `git diff --numstat <base>..HEAD` 的增/删行数；**不用**「修改后文件总行数」 | 本次变更的父提交（或指定 base），报告写明 base SHA |
   | 函数增删（③） | AST 统计：统计顶层函数 + 类方法 + 异步函数 + 嵌套函数，按「定义行」去重；明确是否含嵌套（协议定为**含**） | 同 base SHA，报告新增/删除定义清单 |
   | 静态检查（⑦） | `compileall` + 约定的 linter 固定命令；报告命令原文与退出码 | 同 base |
   | 测试结果（⑧） | 定向 / 完整回归 / 非集成回归各自的用例数与退出码（按 §0.4 分类命名） | 同 base 的基线结果 |

   **审查指标（Agent 提供证据 + 人工审查结论，不假装客观）**：

   | 指标 | 统计口径 | 证据要求 |
   |---|---|---|
   | Wrapper/Adapter 数量（④） | **本次新增**数量（非项目存量）；附为何不能用直接改名/删除替代的理由 | 列出新增符号 + 调用方 + §0.6 对照 |
   | 重复逻辑变化（⑤） | 工具扫描候选 + 人工确认；报告「新增/消除/持平」及具体位置 | 扫描命令输出 + 人工判定说明 |
   | 圈复杂度变化（⑥） | 固定工具（协议指定，如 `radon cc`），统计**新增与删除函数的差值**，非全项目存量 | 工具原文输出 + base 对照 |
   | 未解决风险（⑨） | Agent 列出 + 人工确认等级 | 逐条可追溯 |

   - **强制**：报告头部声明比较基线 SHA、各客观指标的命令原文；缺任一项则该次报告不算合格试跑。
   - **禁止**：把审查指标（Wrapper 合理性、重复逻辑、复杂度风险）写成「工具自动判定 0 问题」——它们是证据 + 人工结论，不是客观计数。

3. 原则条款：Refactor Before Extend / No Unnecessary Wrapper / No Dead Code Retention / No Blind LOC Reduction / Evidence-Based Refactoring。
4. **解耦试跑**：文档完成后，用 **Phase 1 或 Phase 2 的真实代码变更**试跑一次，产出 9 项报告样例（写入 `MD/reports/`），**样例须符合 S8 口径**（声明 base SHA、附客观指标命令原文）。**不等待 Phase 5**；Phase 5 因资源决策暂停不影响 Phase 6。
5. **真离线测试机制**作为 Phase 6 内的独立可授权子项，分两层落地（S4）：
   - **子项 6a（测试级防护）**：socket guard 夹具 + 禁用外部 API client + 隔离环境变量（代理 / key / host），给纯离线用例打 `offline` 标记。产出物只可称「测试级离线」——因为拦不住子进程 / 原生扩展 / 第三方工具的联网；
   - **子项 6b（环境级防护）**：在 CI job 或独立容器真正限制外部网络（如容器 `--network=none` / CI 网络策略），使任何绕过 Python 层的访问也失败；CI 改用 `-m offline`。**只有 6b 落地后**，该口径才允许称为「离线测试」并写进报告；
   - 6a、6b 分别授权、分别验收；只做 6a 就停时，报告如实写「测试级离线，未含环境级隔离」。

### 验收
协议文档入库；至少一次真实试跑报告，且报告符合 **S8 口径**（声明 base SHA + 客观指标命令原文 + 审查指标证据）；**6a（测试级）与 6b（环境级）分层验收**——仅 6a 时报告不得简称「离线测试」，6b 落地后 CI 口径与命名才一致。

---

## 最终执行顺序（停等点）

| 顺序 | 阶段 | 优先级 | 授权方式 |
|---|---|---|---|
| 1 | **Phase 0** 只读审计 | P0 | **优先授权**：产出 5 份审计文档，不改业务代码 |
| 2 | **Phase 1** Session 身份 | P0 | 逐项确认 7 类检查清单后授权 |
| 3 | **Phase 2** 日志隔离 | P0 | **先定并发方案**（§决策 3 + 3b 写入完整性）再授权实施；双进程 + 逐行 JSON 完整性 + 双平台验证必做 |
| 4 | **Phase 3** 拓扑入口 | P1 | 依赖方向审计结论先出，再授权实施 |
| 5 | **Phase 4A** 报告收尾 | P2 | 单独授权，与 4B 分开提交 |
| 6 | **Phase 6** 质量协议 | P2 | 文档提前建，用 Phase 1/2 改动试跑；真离线机制单独授权 |
| 7 | **Phase 4B** GUI 渐进拆分 | P2 | **独立授权**，满足前置条件才启动 |
| 8 | **Phase 5** 资源与历史清理 | P2-P3 | 最后；`dist/` 等 Git 资源移除单独授权 |

**不一次性授权全部 8 项。** 先授权 Phase 0，拿到真实审计结果后逐阶段批准。

---

## 红线（全局）

- 不改业务功能、不新增 Wrapper/V2/Legacy 绕过问题（详见 §0.6 硬约束）；
- 不擅自扩大修改范围到清单外文件；
- 不盲目删代码：每个删除须有调用方证据 + 测试证据；
- 不用固定 `--basetemp`；不把「非集成回归」称为「离线测试」；只做测试级防护时不得简称「离线测试」（S4）；不把测试失败伪装成完成；
- 不用 `git add -f`；阶段最终报告必须按 §0.7 入库（`git diff --cached` 可核验），不因目录被忽略就让 commit 缺报告；未授权改 `.gitignore` 时 Phase 0 不得按完整验收提交（S7）；
- 日志双进程测试必须走真实 `run_log` 接口、含逐行 JSON 完整性断言与多场景覆盖，不只用 `event_id` 唯一性冒充写入完整性，不把一次 write 当原子性保证（S1+S6）；
- 质量报告必须声明比较基线 SHA 与客观指标命令原文，审查指标不得伪装成工具自动判定（S8）；
- **阶段边界**：Phase 1 不改 `core/run_log.py`、不删 `set_session()` 调用，仅识别登记（S5）。
- 每阶段独立 commit，**默认不推送**；推送需用户当次明确授权；
- **保护未推送的 4 个提交**：禁 reset / rebase / force push / 篡改历史（详见 §0.5）；
- 不执行任何 Go 相关命令（本项目无 Go 代码，该条款不适用）。
