# FixPlan5 执行规划（单次查询版）

> 制定时间：2026-12-14  
> 依据：`MD/shchedule/fixplan5.md`  
> 当前本地 HEAD：`dda7505 fix(workflow): give final report an independent budget`  
> 远端 `main`：`f4195f3a325ae468dcf14e8cef754a426315b634`  
> 本文件只规划，不修改业务代码；每个阶段仍需用户单独授权。

---

## 0. 已一次性核对的基线

### 0.1 Git 状态

| 项目 | 当前事实 |
|---|---|
| 分支 | `main` |
| 本地 HEAD | `dda7505` |
| 远端 `main` | `f4195f3` |
| 关系 | 本地领先 1 个提交，尚未推送 |
| 工作区 | 干净（无已跟踪修改、无未跟踪业务文件） |
| 远端名称 | `main`，不是常见的 `origin`；tracking 显示为 `main/main` |
| `dda7505` 内容 | 仅 `core/workflow_engine.py`、`tests/test_workflow_recovery.py`，收尾报告独立预算 |

**执行约束：**

- 后续每阶段开始只核对一次 `git status`、`git rev-parse HEAD`、`git ls-remote main refs/heads/main`。
- 未经授权不自动 push；若 push，只推明确授权的提交。
- 不 amend、不 force push、不回滚 `dda7505`。

### 0.2 Python 环境状态

| 位置 | 当前值 | 目标值 | 结论 |
|---|---|---|---|
| 系统 `python` | 3.13.14 | 3.14.11 | 不作为测试解释器 |
| 项目 `.venv` | 3.14.11 | 3.14.11 | 可继续作为本机执行环境 |
| `.python-version` | `3.14` | `3.14.11` | 必须修改 |
| CI matrix | `3.12`、`3.13` | `3.14.11` | 必须修改 |
| README | 描述 CI 为 3.12/3.13、`.python-version` 为 3.14 | 3.14.11 | 必须修改 |
| CHANGELOG | 记录 3.12/3.13 矩阵 | 补记迁移结果 | 必须修改 |
| CONTRIBUTING | 未明确声明版本 | 增加 3.14.11 前置要求 | 必须修改 |
| `pyproject.toml` | 不存在 | 不新增 | 本计划不引入构建系统变更 |

本机已建立离线基线：

```bash
.venv/Scripts/python.exe -c "import sys;print(sys.version)"
.venv/Scripts/python.exe -m pytest -m "not integration" -q
```

结果：

- 解释器：`3.14.11`
- pytest：`9.1.1`
- 离线测试通过，0 failures / 0 errors，1 skipped。
- 有一个 chromadb/OpenTelemetry 的弃用警告，不是失败项。

### 0.3 CI 基线

GitHub Actions 最近 5 次 run 均为 `failure`。

最近一次：

| 字段 | 值 |
|---|---|
| run | `49196384157` |
| head SHA | `f4195f3` |
| job `test (3.13)` | failure，失败步骤为“运行离线单元测试” |
| job `test (3.12)` | failure，失败步骤为“运行离线单元测试” |
| 前置步骤 | checkout、安装 Python、安装依赖、语法检查、知识库一致性均成功 |
| 后续步骤 | “命令安全网关自检”因前序失败而 skipped |
| `dda7505` | 尚未推送，因此没有对应 CI run |

GitHub API 下载 job 日志返回 403（需要仓库 admin 权限），所以**目前不能确认 Linux 上具体失败用例**。阶段 0 必须补这一项；在拿到日志前，所有 CI 失败只能标记为“既有失败、原因待确认”，不能声称是某次改动引入或已经修复。

### 0.4 依赖基线

当前 CI 只安装一组未固定版本的顶层依赖，而 `requirements.txt` 是完整 freeze 且不包含 pytest，因此 CI 不可复现。

本机 `.venv` 中与 CI 测试依赖对应的实际版本：

```text
pytest==9.1.1
pytest-timeout==2.4.0
pytest-asyncio==1.4.0
anyio==4.15.1
chromadb==1.5.9
fastmcp==4.0.5
langchain-text-splitters==1.1.2
python-dotenv==1.2.3
requests==2.34.2
PyYAML==6.0.3
```

`requirements.txt` 中已有后 7 项的 pin，但没有 pytest 系列。阶段 0 只处理 CI 必需依赖，不整体升级或替换依赖。

### 0.5 阶段状态摘要

| 阶段 | 现状 | 下一步动作 |
|---|---|---|
| 0 | 部分只读核验已完成；CI 失败原因尚未取得 | 首个实施阶段：修 CI 版本、锁定 CI 依赖、统一文档 |
| 1 | P11-02 与 fixplan4 已修复大部分；仍有 4 类残留 | 单独授权后处理残留问题 |
| 2 | P11-01 已修方向未知、证据降级、时效与归属；边关系一致性仍需复核 | 单独授权后检查 parent-child 与实际边 |
| 3 | 已有 RouteSnapshot/`decide_route()`；并行、fallback 和请求中改配置需验证 | 单独授权后做策略快照全链路审计 |
| 4 | 工作区与快照已有基础隔离；缺迁移事务、密钥方案评估、统一校验 | 单独授权后实施 |
| 5 | 审批仅拒绝机器名，身份未绑定认证主体；进程级全局状态仍存在 | 单独授权后实施 |
| 6 | 尚未开始 | 前置 P0/P1 完成后才允许 |

---

## 1. 全局执行协议

每个阶段严格按以下顺序，不再临时扩大查询范围：

1. **基线核对（一次）**  
   ```bash
   git status --short --branch
   git rev-parse HEAD
   git ls-remote main refs/heads/main
   ```
2. **读取本阶段“一次性文件清单”**  
   只读清单在本规划中已列明；授权后不再临时猜测文件。
3. **写阶段 FixPlan**  
   在本文件对应阶段下补充“实施结论、实际差异、风险”，等待用户授权实施。
4. **实施**  
   只改本阶段列出的文件；不合并其他阶段。
5. **验证（固定顺序）**
   ```bash
   .venv/Scripts/python.exe -m pytest <定向测试文件> -q
   .venv/Scripts/python.exe -m pytest -q
   .venv/Scripts/python.exe -m pytest -m "not integration" -q
   .venv/Scripts/python.exe -m compileall -q core gui mcp_tools tests
   git diff --check
   ```
   敏感信息检查使用针对变更文件的模式扫描，不把密钥值输出。
6. **差异审查**  
   按“状态一致性、安全边界、异常路径、日志泄漏、副作用、测试真实性”六项检查。
7. **独立提交**  
   一个阶段一个语义清晰 commit；不 amend、不 force push。
8. **CI 核验**  
   仅在明确授权 push 后，查看 GitHub Actions 的最终 conclusion；未完成前标记为进行中。
9. **阶段报告并停等**  
   报告 commit、测试命令、真实结果、CI 状态和未解决项，然后停止。

---

## 2. 阶段 0：更新基线与 Python 3.14.11 环境核验（P0，下一步）

### 2.1 目标

把代码、CI、依赖和文档统一到 CPython 3.14.11，并把已有 CI 失败与后续新增失败区分开。

### 2.2 一次性文件清单

| 文件 | 动作 |
|---|---|
| `.python-version` | `3.14` → `3.14.11` |
| `.github/workflows/ci.yml` | 删除 3.12/3.13 矩阵，固定 `3.14.11`；增加解释器版本断言 |
| `requirements-ci.txt` | 新建；只放 CI 离线测试必需依赖的精确版本 |
| `README.md` | 更新 `.python-version` 描述和 CI 版本说明 |
| `CONTRIBUTING.md` | 增加 Python 3.14.11 与 `.venv` 前置要求 |
| `CHANGELOG.md` | 追加本次版本基线迁移记录，不改写历史条目 |
| `build_exe.ps1` | 只在需要时增加 `.venv` 解释器版本前置断言；不调整打包逻辑 |
| `pytest.ini` | 预期不改；若 CI 失败与 marker 配置有关才列为单独变更并先请示 |

### 2.3 实施顺序

**A. 先补 CI 失败证据**

1. 通过已认证 GitHub CLI/API 或网页取得 run `49196384157` 的失败日志。
2. 记录失败测试名、错误类型、平台相关原因。
3. 若仍无权限，在阶段报告中明确写“既有失败原因未知”，不得跳过该事项。

**B. 再固定解释器**

1. CI 删除 `strategy.matrix`，改成单 job；`python-version: "3.14.11"`。
2. 增加版本断言，不能只信任 `setup-python`：
   ```bash
   python --version
   python -c "import sys; assert sys.version_info[:3] == (3,14,11)"
   ```
3. `.python-version` 必须写完整补丁版本。

**C. 再固定依赖**

1. 新建 `requirements-ci.txt`，使用 0.4 节列出的精确版本。
2. CI 改为 `python -m pip install -r requirements-ci.txt`。
3. 不安装 `pywin32`、PyQt6 等仅 Windows/重环境依赖。
4. 由于 Linux 与 Windows wheel 不同，必须实际让 CI 跑一次才能确认依赖可安装；本地通过不能替代 CI 结论。

**D. 最后统一文档**

1. README、CONTRIBUTING、CHANGELOG 中凡涉及环境版本的表述统一为 3.14.11。
2. 历史 CHANGELOG 条目只追加新记录，不篡改旧事实。
3. 检查文档时一次搜索 `3.12|3.13|3\.14(?!\.)`，避免遗漏。

### 2.4 验收命令

```bash
.venv/Scripts/python.exe --version
.venv/Scripts/python.exe -m pytest -m "not integration" -q
.venv/Scripts/python.exe -m pytest -q
.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tests
git diff --check
```

CI 验收必须以新 run 的最终 conclusion 为准；若未 push，则报告“CI 未运行”，不得写“已通过”。

### 2.5 明确不改

- 不升级/降级业务依赖。
- 不引入 `pyproject.toml`。
- 不改模型、权重、量化或推理引擎。
- 不把 skip 的 knowledge-base 检查描述为通过。

---

## 3. 阶段 1：Workflow 终态与取消恢复残留问题（P0）

### 3.1 已完成部分，不重复修

以下已在 `28703d5`、`f4195f3`、`dda7505` 实现：

- 迟到成功结果不写入 `row.output`；
- `CANCELLED`/`TIMEOUT` 不被重试或异常收尾覆盖；
- 不谎称线程已被强杀；
- report handler 不在 `_finalize_report()` 中重复执行；
- 收尾报告有独立 1～10 秒预算。

### 3.2 本阶段真正待修问题

| 编号 | 问题 | 证据位置 |
|---|---|---|
| W1 | `StepContext.results=list(result.steps)` 是浅拷贝，迟到线程可改共享 `StepResult` | `core/workflow_engine.py` `_run_step()` |
| W2 | `StepContext.params=dict(...)` 对嵌套参数仍共享 | `core/workflow_engine.py` `StepContext.params` |
| W3 | 报告终态覆盖后，`row.output["status"]/["summary"]` 仍是草稿值 | `_finalize_report()` + `core/workflow_actions.py::action_report` |
| W4 | 连通性动作无协作取消检查，内部探测无取消回调 | `core/workflow_actions.py::action_connectivity`、`core/device_registry.py::probe_all` |
| W5 | 协作退出后可能出现 `termination_requested=False` 但 `termination_confirmed=True` | 引擎取消/超时分支 |

### 3.3 一次性文件清单

| 文件 | 动作 |
|---|---|
| `core/workflow_engine.py` | 结果快照、参数深拷贝、报告输出同步、执行标记 |
| `core/workflow_types.py` | 若需要，增加 `StepResult.snapshot()`；不改状态常量语义 |
| `core/workflow_execution.py` | 若需要，增加取消请求状态访问；不改线程强杀语义 |
| `core/workflow_actions.py` | 连通性动作传入取消检查 |
| `core/device_registry.py` | `probe_all()` / `_probe_one()` 增加可选 `check_cancelled` 回调 |
| `tests/test_workflow_recovery.py` | 新增 W1/W3/W4/W5 回归 |
| `tests/test_workflow_engine.py` | 补充终态不可逆和组合场景 |
| `tests/test_workflow_report.py` | 补充报告文件、步骤输出、工作流状态一致性 |
| `tests/test_workflow_patrol.py` | 保持现有行为回归 |

### 3.4 实施设计

1. **W1：结果隔离**
   - `StepResult` 增加 `snapshot()`，返回带独立 `output` 字典的副本。
   - `_run_step()` 构造 `StepContext` 时传 `tuple(r.snapshot() for r in result.steps)`。
   - `prior()` 只读快照；后台线程再修改不会影响最终 `WorkflowResult`。
   - 不把 `StepResult` 改成 frozen dataclass，避免破坏现有执行更新逻辑。

2. **W2：参数隔离**
   - `StepContext.params` 对嵌套 dict/list 做深拷贝；不可深拷贝对象退化为浅拷贝并记录 note，不吞异常导致步骤失败。
   - 审批摘要使用的仍是原始 `step.params`，防止动作内改参数绕过审批绑定。

3. **W3：报告状态一致**
   - `_finalize_report()` 用最终 `WorkflowResult` 构建一次最终报告。
   - 覆盖同一报告路径的 Markdown/JSON，并同步 `row.output` 中的：
     - `status`
     - `status_text`
     - `summary`
     - `counts`
   - 不覆盖 `report_path`、`report_json`，不再次执行业务 handler。
   - 覆盖失败时保留草稿并写 `report_finalization_error`。

4. **W4：连通性取消**
   - `probe_all()` 增加可选 `check_cancelled`，每个设备探测前调用。
   - `action_connectivity()` 在入口和每次循环边界传 `ctx.ensure_active()`。
   - 已启动的 socket 探测无法精确中断时，按“已请求、未确认”记录，不谎称退出。

5. **W5：执行标记**
   - 凡调用 `execution.request_cancel()`，最终 `StepResult.termination_requested=True`。
   - 线程确认退出后 `termination_confirmed=True`；否则为 `False`。
   - 两类状态必须成对可解释。

### 3.5 测试矩阵（一次补齐）

在 `tests/test_workflow_recovery.py` 中覆盖：

- handler 正常成功；
- 普通异常；
- `StepSkipped`；
- `StepBlocked`；
- 取消后抛 `WorkflowCancelled`；
- 取消后宽限期内正常返回；
- 超时后宽限期内正常返回；
- 超时后仍阻塞；
- 工作流整体超时；
- 可重试异常仍重试；
- 取消/超时终态不被重试覆盖；
- 迟到输出不污染后续步骤、快照和报告；
- 后台线程修改 `ctx.results` 不影响最终结果；
- 最终报告与步骤输出状态一致；
- 报告 handler 只执行一次；
- 中止后只有 report 类 `run_on_skipped` 放行；
- 连通性取消后不再启动新探测。

### 3.6 验收标准

- `CANCELLED`、`TIMEOUT` 不被覆盖。
- 已返回结果对象不会被后台线程改写。
- 报告文件、报告步骤输出、工作流结果三处状态一致。
- 所有动作都有明确取消边界；无法中断的线程如实标记。
- 定向测试、全量测试、离线测试、compileall、diff check 通过。
- CI 在 3.14.11 下通过后才能标记阶段完成。

---

## 4. 阶段 2：拓扑关系真实性与证据可信度（P0）

### 4.1 已完成部分，不重复修

P11-01 已处理：

- 缺证据默认 `unknown/low`，不补成 LLDP；
- `freshness()` 与时间未知时置信封顶；
- `direction()` 的 `known/partial/direction_unknown`；
- session/workspace 强归属校验；
- 影响/冗余/校验模块采用降级语义。

### 4.2 本阶段真正待修问题

1. `facts.parents` 与真实图边之间缺少强制一致性校验。
2. 有 parent-child 声明但图中无边时，仍可能被解释成方向已知。
3. 多连通分量中的根节点判断需要统一按分量解释。
4. 冲突、过期、边被过滤时应产生可追踪 warning 并降低方向结论。
5. 下游模块需消费同一套关系校验结果。

### 4.3 一次性文件清单

| 文件 | 动作 |
|---|---|
| `core/topology_facts.py` | 增加边关系校验结果、冲突/过期/丢失证据标记 |
| `core/topology_graph.py` | `direction()`/`roots()`/`components()`/`articulation_points()` 使用真实边索引 |
| `core/topology_impact.py` | 方向未知时继续禁止确定失去上行结论 |
| `core/topology_redundancy.py` | 冗余判定依赖真实边与已验证方向 |
| `core/topology_validate.py` | 输出统一 warning code |
| `core/topology_repository.py` | 仅当归属校验需要改动时纳入 |
| `tests/test_topology_facts.py` | 证据与置信测试 |
| `tests/test_topology_graph.py` | 分量、根、方向、图边一致性 |
| `tests/test_topology_impact.py` | 影响分析降级 |
| `tests/test_topology_redundancy.py` | 冗余分析降级 |
| `tests/test_topology_validate.py` | warning 契约 |
| `tests/test_mcp_topology_analysis.py` | 工具层返回语义 |

### 4.4 实施顺序

1. 在图层建立唯一 `_edge_key(a,b)` 边索引，所有方向判断必须查该索引。
2. 对每条 `parents` 声明执行：
   - 两边节点存在；
   - 图边存在；
   - 证据来源有效；
   - 快照未过期；
   - 无冲突声明。
3. 输出统一关系状态：
   - `known`：边存在、证据有效、无冲突；
   - `partial`：部分边/部分证据有效；
   - `direction_unknown`：无有效方向证据或关系无效。
4. `roots()` 按连通分量计算，不能把某分量的父子关系推广到全图。
5. 下游只消费上述状态，不再自行解释 `parents`。
6. 不新增“默认根”、不把未知证据提升为 LLDP/CDP。

### 4.5 必测场景

- 单链路、树形；
- 多个隔离分量；
- 环路；
- 缺方向证据；
- 未知证据来源；
- 过期快照；
- parent-child 声明存在但图中无边；
- 图中有边但无方向映射；
- 边被过滤/丢弃；
- 多厂商混合拓扑。

### 4.6 验收标准

- 不存在从无效 parent-child 映射产生的确定方向。
- 未知证据不会提升为高可信证据。
- 各连通分量根节点互不污染。
- 影响分析、冗余分析、校验和 MCP 工具返回一致语义。
- 定向/全量/离线测试与 3.14.11 CI 通过。

---

## 5. 阶段 3：ModelRouter 请求策略一致性（P1）

### 5.1 范围边界

只检查策略执行，不改模型文件、权重、量化、推理引擎、加载生命周期或资源调度。

### 5.2 一次性文件清单

| 文件 | 关注点 |
|---|---|
| `core/model_policy.py` | `RoutingPolicy`、`RouteSnapshot`、fail-closed 解析 |
| `core/model_router.py` | `decide_route()`、`restore_route()`、`_allowed_kinds()`、`_limit_fallback()` |
| `core/request_context.py` | `route` 快照是否随请求冻结 |
| `core/conversation_service.py` | 普通请求入口创建快照的位置 |
| `core/agent.py` | `route_snapshot`/`context.route` 的使用与 fallback |
| `core/llm_client.py` | `_attempt_plan()`、`stream_chat()`、`run_parallel()` 是否重新读全局策略 |
| `core/user_config.py` | 策略读取与用户设置入口 |
| `tests/test_model_policy.py` | 策略解析 |
| `tests/test_model_router.py` | 路由决策 |
| `tests/test_model_fallback.py` | fallback 链 |
| 新增 `tests/test_model_route_consistency.py` | 请求级策略一致性 |

### 5.3 一次性调用链查询

授权后只做一次全量搜索：

```text
decide_route
restore_route
RouteSnapshot
cloud_allowed
route_snapshot
_attempt_plan
run_parallel
```

目标是形成一张“入口 → 快照 → 执行 → fallback → 日志”的表，不在实施中零散补查。

### 5.4 实施设计

1. 请求入口创建一次 `RouteDecision.snapshot()`，写入 `RequestContext.route`。
2. 普通、并行、重试、fallback 分支只能使用这份快照。
3. 禁止云端时：
   - `decide_route()` 不选择 cloud；
   - `_limit_fallback()` 过滤 cloud；
   - `_attempt_plan()` 不再从全局配置补齐 cloud；
   - 并行任务不得绕过。
4. 策略缺失或解析失败时 fail-closed，按本地/拒绝处理，不默认放行。
5. 执行中用户修改配置不得影响当前请求；新请求才读取新策略。
6. 日志只记录 request_id、model、route type、decision、fallback reason，不记录 key 或 prompt 正文。

### 5.5 必测场景

- 仅本地；
- 明确允许云端；
- 本地不可用且禁云；
- 本地超时；
- 并行请求策略一致；
- 重试策略不漂移；
- 执行期间修改全局设置；
- 云端异常时不越权 fallback；
- 策略配置缺失/非法 fail-closed；
- 日志无密钥和敏感提示词。

### 5.6 验收标准

同一请求只使用一份策略快照；所有路径遵守禁云；并行/重试/fallback 语义一致；日志不泄漏；测试与 CI 通过。

---

## 6. 阶段 4：Workspace、配置快照与迁移安全（P1）

### 6.1 一次性文件清单

| 文件 | 关注点 |
|---|---|
| `core/workspace_store.py` | workspace CRUD、事务、active 指针、sid 归属 |
| `core/config_snapshot.py` | workspace 路径隔离、schema、哈希、版本、原子写 |
| `core/config_diff.py` | 快照内容与脱敏比较 |
| `core/topology_repository.py` | 拓扑历史归属 |
| `core/workflow_report.py` | 报告归属与路径 |
| `core/session_service.py` / 会话入口 | 切换工作区时的调用方 |
| `gui/workspace_dialog.py` | 用户授权、影响范围展示 |
| `gui/main_window.py` | workspace 切换后状态刷新 |
| `tests/test_workspace_store.py` | 基础 CRUD |
| `tests/test_workspace_admin.py` | 管理操作 |
| `tests/test_config_repository.py` | 快照完整性 |
| `tests/test_gui_workspaces.py`、`tests/test_gui_workspace_manager.py` | GUI 隔离 |
| 新增 `tests/test_workspace_migration.py` | 迁移/回滚 |
| 新增 `tests/test_snapshot_security.py` | schema、哈希、路径、密钥失败 |

### 6.2 实施顺序

1. **先画归属表**：workspace → sessions → 配置快照 → 拓扑历史 → 工作流报告 → 缓存。
2. **路径边界**：所有路径由 workspace_id + 明确实体 ID 构造；规范化后必须位于对应根目录内；拒绝符号链接逃逸。
3. **快照校验**：schema、version、hash、workspace_id、session_id、device_id 全部通过才信任。
4. **迁移事务**：预检查 → 排他锁定 → 复制到临时目标 → 校验 → 原子切换 → 清理源；任一步失败回滚到源，不允许先删源。
5. **删除门控**：展示影响范围、要求显式授权、保留可恢复归档；不静默删物理会话目录。
6. **敏感配置评估**：单独列出 Windows DPAPI/跨平台密钥方案、兼容性与风险；未经用户确认不改变现有存储格式。
7. **日志/GUI**：只显示脱敏摘要，异常不回显配置正文或密钥。

### 6.3 必测场景

- 正常创建/切换/读取；
- 迁移成功；
- 迁移中途失败并回滚；
- 删除授权与影响范围；
- 路径穿越、非法路径、符号链接逃逸；
- 快照哈希不匹配；
- schema 不兼容；
- 密钥缺失/解密失败；
- 跨 workspace 读取被拒绝；
- GUI 与日志不显示敏感正文。

### 6.4 验收标准

- 迁移失败不提前删除源数据。
- 恢复不写错 workspace。
- 不可信/无法解析快照不会被应用。
- 未授权迁移/删除/写入被拒绝。
- 敏感信息不通过日志、报告或 GUI 泄露。
- 加密格式未在本阶段擅自改变。

---

## 7. 阶段 5：审批身份绑定与会话隔离（P1）

### 7.1 一次性文件清单

| 文件 | 关注点 |
|---|---|
| `core/workflow_approval.py` | approver、绑定字段、一次性、TTL |
| `core/workflow_engine.py` | 审批 consume 与 L2 执行前复核 |
| `core/workflow_risk.py` | L0/L1/L2/L3/UNKNOWN 策略 |
| `core/run_log.py` | 全局 `_session`、`_dir` |
| `core/llm_client.py` | 全局 `_stats_hook` |
| `core/request_context.py` | session/workflow/request 身份载体 |
| `core/event_identity.py` | `GuiEvent` 作用域与 payload |
| `gui/worker.py` | `set_stats_hook()`、`run_log.set_session()` |
| `gui/main_window.py` | 审批确认 UI、事件消费 |
| `gui/dialogs.py` | 人工审批入口 |
| `tests/test_workflow_approval.py` | 审批契约 |
| `tests/test_run_log.py` | 日志隔离 |
| `tests/test_gui_event_routing.py` | 多任务事件隔离 |
| 新增 `tests/test_concurrency_isolation.py` | 多窗口/并发上下文 |

### 7.2 关键决策门

当前仓库没有现成的“已认证用户主体”体系。`approver` 不能继续只是调用方字符串。

实施前必须明确：

- 桌面端采用“交互式人工确认 + 服务端一次性 nonce”作为可信主体来源；
- 审批记录绑定 workspace/session/workflow/step/action/params digest/风险等级/TTL；
- 模型、Agent、工具调用方不能自批；
- 如果无法提供可验证的人工确认通道，所有 L2 审批保持拒绝，不得用 OS 用户名字符串冒充认证。

该决策需要用户确认后才能在阶段 5 实施。

### 7.3 实施顺序

1. 定义不可伪造的 `ApprovalPrincipal`（来源、会话、确认事件 ID、有效期）。
2. `issue()` 只接受可信 principal，不再信任任意 approver 字符串。
3. 审批记录绑定具体操作摘要、对象、风险等级和上下文 IDs。
4. `consume()` 校验目标一致性、TTL、一次性，并在 L2 执行前再次复核。
5. `run_log` 改为显式 session/logger context，保留旧 API 兼容包装但不许跨会话覆盖。
6. `llm_client._stats_hook` 改为请求级 hook 参数；GUI worker 显式传入。
7. `GuiEvent.payload` 深拷贝嵌套可变对象，事件携带稳定 IDs。
8. 增加并发隔离测试。

### 7.4 验收标准

- 伪造 approver 不能审批；
- 审批不能跨 workspace/session/workflow/step/action/params 复用；
- 过期审批失效；
- L2 未审批拒绝，L3/UNKNOWN 始终拒绝；
- 多窗口日志、统计、事件不串线；
- 安全策略未放宽。

---

## 8. 阶段 6：重复逻辑、模块边界与维护性治理（P2）

### 8.1 前置条件

阶段 0～5 全部完成并验收；用户也可明确决定暂缓整个阶段 6。

### 8.2 一次性文件清单

| 主题 | 文件 |
|---|---|
| 设备连接生命周期 | `core/device_conn.py`、`core/config_collect.py`、`core/workflow_actions.py`、`mcp_tools/*device*.py` |
| 置信度聚合 | `core/topology_facts.py`、`core/topology_graph.py`、`core/topology_impact.py`、`core/topology_redundancy.py` |
| 风险/状态转换 | `core/workflow_risk.py`、`core/workflow_types.py`、`core/workflow_engine.py` |
| GUI 职责 | `gui/main_window.py`、`gui/worker.py`、`gui/widgets.py` |
| 默认厂商识别 | `core/config_collect.py::vendor_of`、`core/device_registry.py`、`core/topology_facts.py` |
| 事件复制 | `core/event_identity.py`、`core/request_context.py` |
| 测试生命周期 | `tests/conftest.py`、临时目录 fixtures |

### 8.3 实施原则

1. 先补行为测试，再抽公共逻辑。
2. 每次只整理一个模块或一组紧密相关逻辑。
3. 公开接口和既有行为保持不变，除非 FixPlan 明确批准。
4. 未知厂商改为 `unknown/unsupported` 时，必须评估现有实验环境的兼容性，不能在本阶段之前提前改。
5. 删除代码前必须做引用检查和无调用证明。
6. 不引入新全局可变状态，不为减少行数做过度抽象。

### 8.4 验收标准

- 每个重构有测试保护；
- 重构前后关键行为一致；
- 重复实现统一且有测试；
- 不降低覆盖率或安全约束；
- 全量 CI 通过。

---

## 9. 固定执行顺序

```text
阶段 0（下一个应授权阶段）
  ↓
阶段 1（Workflow 残留）
  ↓
阶段 2（拓扑真实性）
  ↓
阶段 3（ModelRouter 策略） ┐
                            ├─ 两者都完成后才进入阶段 5
阶段 4（Workspace/快照）   ┘
  ↓
阶段 5（审批身份/会话隔离）
  ↓
阶段 6（维护性治理，P2）
```

阶段 1、2 技术上彼此独立，但按本计划要求一次只做一个阶段，且分别授权、分别提交。

---

## 10. 明确不修改内容

以下事项在本轮所有阶段中禁止擅自纳入：

- 模型下载、替换、升级、训练、微调、蒸馏；
- GGUF、量化等级、模型权重、tokenizer；
- Ollama、llama.cpp、Unsloth 等推理引擎更新；
- 模型加载/卸载生命周期、VRAM/RAM 调度、动态上下文预算；
- 推理性能优化；
- 为了 CI 变绿而删除、跳过、xfile 化失败测试；
- 放宽风险等级或审批策略；
- 未经确认改变配置快照加密/存储格式；
- 在没有认证主体来源时伪造 approver 身份。

---

## 11. 当前对用户的授权请求

**建议下一步只授权阶段 0。**

阶段 0 授权后，实施范围仅包括：

1. 补齐 CI 既有失败日志证据；
2. `.python-version` 固定为 `3.14.11`；
3. CI 固定为单版本 `3.14.11` 并安装锁定测试依赖；
4. README / CONTRIBUTING / CHANGELOG 统一版本说明；
5. 必要时给打包脚本增加解释器版本前置断言；
6. 完成基线报告并独立提交，等待下一阶段授权。
