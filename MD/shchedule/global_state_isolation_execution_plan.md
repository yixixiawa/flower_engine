# 全局状态与会话隔离专项 — 执行规划（逐步授权版）

> 规划对象：`MD/shchedule/global_state_isolation_fixplan.md`（369 行，commit `4f0a42e`）
> 本文件性质：**执行规划，非整改结果**。当前只完成「拉取 + 只读核对 + 规划」，**未修改业务代码、未跑测试**。
> 规划基线 SHA：`332dc89`（合并后 HEAD）；FixPlan 书写基线 `a08df76`。
> Python：固定 3.14.11，不升级不切换。

---

## 0. 本轮已完成动作

| 动作 | 结果 |
|---|---|
| 拉取远端 | `git fetch main` + `git merge --no-ff main/main`；远端 `4f0a42e` 只新增规划文档，本地 `3ee662f`（6b）只改 CI/文档/conftest，两边从 `a08df76` 分叉各 1 提交、无文件重叠，合并无冲突 |
| 合并提交 | `332dc89 merge: integrate upstream global state isolation fixplan (4f0a42e)` |
| 源码核对 | 对 FixPlan §2.2 的 8 项风险逐条核对当前源码，并抽查调用方与既有测试（证据见 §2） |
| 未做 | 不改业务代码、不跑测试、不推送；Phase 0～5 全部待授权 |

**基线一致性结论**：FixPlan 基线 `a08df76` 与本规划基线 `332dc89` 之间只有 6b（CI/审查文档/`tests/conftest.py` 收集钩子）与规划文档本身，**业务代码无差异**，FixPlan 的「已有改善禁止回退」清单 continue 成立。

---

## 1. 工作区状态提示（需留意，与本专项无关）

| 路径 | 状态 | 处置 |
|---|---|---|
| `output/` | 未跟踪 | 论文模板相关产物，不动、不入库 |
| `将flower_engine信息加入论文模板.miora` | 未跟踪 | 同上，不动、不入库 |

两者均为用户侧产物，本专项全程不触碰。本地当前领先远端 2 个提交（`3ee662f`、`332dc89`），未推送。

---

## 2. FixPlan 风险清单 vs 当前源码核对结果

证据均为本轮只读核对所得（`文件:行号` 为当前 HEAD 实测）。

| FixPlan 条目 | 文档描述 | 当前源码实测 | 结论 |
|---|---|---|---|
| P1 `capture_topology()` | session 默认空、缺强制校验 | `capture_topology.py:12-13` 默认 `session=""`；`:31-33` 直接进 `auto_inspect()`，**无** `require_session()` | ✅ 属实 |
| P1 `auto_topology._resolve_paths()` | 空 session 选全局快照 | `auto_topology.py:69-73`，空 session → `SNAPSHOT_JSON/SNAPSHOT_MD`（`:28-29` 常量） | ✅ 属实 |
| P1 `topology_repository` | 空 session 回退全局 | `flood_path:92-98`、`vision_paths:100-106`、`load_flood:109-119`、`load_vision:121-127`、`flood_context:152-172`、`vision_context:174-179` 均空 session 回落全局 | ✅ 属实，且面比文档更广（含两个 context 注入口） |
| P2 `_pinned/_cache` | 展示指针仍在 | `session_skills.py:53-57`，`current():159-178` 读 `_pinned` | ✅ 属实，定位展示层 |
| P2 `_session_drifted()` 无 context 分支 | 回落 `.current` | `agent.py:359-377`，无 context → `session_skills.current() != target` | ✅ 属实 |
| P2 `_CANCEL_EVENTS` | 需核对终态清理 | `request_context.py:42-43,46-52,117-127`；**发现新问题，见 §3.1** | ⚠️ 属实且比文档更严重 |
| P2 `auto_topology` 全局常量 | 只允许 CLI 用 | `SNAPSHOT_JSON/SNAPSHOT_MD` 被 `_resolve_paths` 默认路径消费 | ✅ 属实 |
| P2 `device_registry` | workspace 级，勿 session 化 | `INVENTORY_PATH/ACCESS_PATH` workspace 维度（见 `docs/audit/global_state_inventory.md:27`） | ✅ 保留，不机械拆 |

---

## 3. 本轮核对新增发现（FixPlan 未明确，需纳入规划）

### 3.1 取消注册表：`cancelled()` 读取也会重建条目（P2→按 P1 处理）

`request_context.py` 现状：

```python
def _event_for(request_id):            # :46-52  惰性创建
    with _REGISTRY_LOCK:
        ev = _CANCEL_EVENTS.get(request_id)
        if ev is None:
            ev = threading.Event()
            _CANCEL_EVENTS[request_id] = ev
        return ev

def cancel_request(request_id):        # :55-61
    if request_id: _event_for(str(request_id)).set()

def cancelled(self):                   # :121-122
    return _event_for(self.request_id).is_set()   # ← 读取也走惰性创建

def release(self):                     # :124-127
    _CANCEL_EVENTS.pop(self.request_id, None)
```

FixPlan §Phase 3 要求 #3 只写了「release 后迟到的 **cancel** 不重建」，但实测 `cancelled()` 本身就是一次 `_event_for()` 调用：请求 `release()` 后，只要还有任何一次 `cancelled()` 读取（agent 主循环 `:605`、迟到回调、测试后处理），就会**新建一个未 set 的 Event 并重新插入注册表**，注册表不会回落。

- `worker.py:638` 在请求结束时 `release()`，但 agent 执行路径 `agent.py:605` 在收口阶段仍会 `context.cancelled()`——存在释放后再读的时序。
- `cancel_request()` 对未知 `request_id` 同样会创建条目（对应 FixPlan 要求 #4「未知 id 语义明确」）。

**规划处置**：Phase 3 把「读取不创建」作为硬要求——拆分「取已存在 Event」与「确保 Event 存在」两个语义，`cancelled()`/查询走只读，`cancel()` 走创建；release 后任何读取都不得重建。补一条「大量请求完成后注册表回落」的定量测试（FixPlan 要求，当前无）。

### 3.2 `capture_topology` 与 `get_topology_snapshot` 校验不对称

同目录两个会话型工具：`get_topology_snapshot.py:20` 已有 `require_session()`，`capture_topology.py` 无。Phase 1 可直接以 `get_topology_snapshot` 为**同构参照**补校验，不需新设计。

### 3.3 `RequestContext.create()` 空 session 落 `default`

`request_context.py:94`：`sid = str(session or "").strip() or "default"`。FixPlan §8 禁止「空 session 静默回退 default」，但 create 入口本身即如此。需在 Phase 2 辨析：create 作为**入口**允许落 default（CLI 兼容），但 GUI/Workflow 业务请求必须在更早入口保证 session 非空并校验 context 与 sid 一致；两者不矛盾，边界要写进代码注释与测试。

### 3.4 审计文档并存，避免覆盖

`docs/audit/global_state_inventory.md` 基线 `a2c8708`（fixplan6 P0 产物）已存在。FixPlan 要求新建 `global_state_inventory_current.md` 与 `session_fallback_inventory_current.md`——**新建 current 版，不覆盖旧版**；current 版基于本规划基线 `332dc89`。

---

## 4. 状态归属设计原则（沿用 FixPlan §4，收敛为执行口径）

| 状态类别 | 处置 | 本专项动作 |
|---|---|---|
| 只读常量 / 进程级基础设施（Logger/HTTP/Embedding Client） | 保留 | 不碰 |
| 进程级锁 / 配置缓存 | 保留，核对缓存内容不含会话专属结果 | 审计登记即可 |
| UI 展示指针 `_pinned/_cache` | 保留展示用途 | 业务路径禁读，加注释 + 测试 |
| 请求级 `RequestContext` / `_CANCEL_EVENTS` | 保留机制 | Phase 3 收敛生命周期 |
| 会话级（拓扑快照、手册、日志、历史） | 按 session 隔离 | Phase 1 补拓扑缺口 |
| 工作区级（设备台账、工作区配置） | 按 workspace | 验证，不 session 化 |
| CLI 全局快照 | 显式 CLI-only | Phase 1 拆分 API |

**硬口径**：不以「消灭全局变量数量」为指标；不新增 Wrapper/Adapter/V2/Legacy 包住旧回退；ContextVar/`threading.local` 不作默认修复手段。

---

## 5. 分阶段执行规划

### Phase 0：只读审计（P0，第一步，单独授权）

- **目标**：刷新全局状态与隐式回退证据，产出 current 版清单。
- **目标文件（只读）**：`core/`、`gui/`、`mcp_tools/`、`tools/`、`main.py`；既有 `docs/audit/*.md` 作参照。
- **检索关键词**（FixPlan §5 原文）：`session_skills.current`、`set_session(`、`use_session(`、`session or`、`current_session`、`load_snapshot(`、`vision_context(`、`load_flood(`、`load_vision(`、`SNAPSHOT_JSON`、`SNAPSHOT_MD`、`_CANCEL_EVENTS`、`RequestContext.create`、`require_session`。
- **输出**：`docs/audit/global_state_inventory_current.md`、`docs/audit/session_fallback_inventory_current.md`；记录基线 SHA、扫描范围、命令原文、命中证据、文件/函数/调用方、影响范围、建议、兼容依赖；区分真实请求 / UI 展示 / CLI 兼容 / 测试四类路径。
- **边界**：不改业务代码；不因审计发现直接开 Phase 1；本轮执行规划文档随 Phase 0 一并提交。
- **验收**：清单完整、七要素齐全、四类路径分清；提交后**停等用户审阅批准**。

### Phase 1：封闭拓扑视觉快照全局回退（P1）

- **目标文件**：`mcp_tools/tools/capture_topology.py`、`core/auto_topology.py`、`core/topology_repository.py`、`core/agent.py`；参照 `get_topology_snapshot.py`、`_bootstrap.py`。
- **真实调用方**：MCP `capture_topology`（`capture_topology.py:31`）；Agent 注入 `vision_context`/`flood_context`（`agent.py:482,486`）；Repository 读写门面（全库）。
- **实施要点**：
  1. `capture_topology()` 在截图/模型/写盘前 `require_session()`，缺 session 返回稳定身份错误，不进 `auto_inspect()`（以 `get_topology_snapshot.py:20` 为参照）。
  2. `auto_topology` 拆分「会话路径 API」与「CLI 全局路径 API」；空 session 不再同时表达「身份缺失」与「选全局快照」。
  3. Repository 区分显式 session 读取与 CLI 全局读取；会话 API 缺身份拒绝，CLI API 名称体现全局语义（覆盖 `flood_path/vision_paths/load_flood/load_vision/flood_context/vision_context` 六个口）。
  4. Agent 只读 RequestContext 对应 session；A 无快照时即使全局有旧文件也返回无数据。
  5. 保留 CLI 兼容，由显式 CLI 入口调用 + 专项测试；不新增 Wrapper 包住旧回退。
- **测试**：MCP 缺 session 拒绝且截图/模型/写盘均未发生；A/B 捕获各写各路径；Agent A/B 只读各自快照；A 无快照不读全局旧文件；快照查询工具缺 session 拒绝；GUI A 请求中切 B 仍写 A；CLI 显式全局读取仍工作。
- **风险**：改 Repository 六口可能波及 `tests/test_topology_repository.py`、`test_topology_entry_unify.py` 的 monkeypatch 契约（`load_flood` 无 session 时故意不传 `session=` 关键字，见 `topology_repository.py:112-119`）——拆分 API 时需保留该单测契约或同步迁移。

### Phase 2：统一请求身份传递边界（P1）

- **检查点**：GUI Worker ask/job 入口、`ConversationService`、Agent 初始化/执行入口、MCP client 身份注入、Workflow/报告/手册/RAG/拓扑调用方、`_session_drifted()` 无 context 分支。
- **实施要点**：入口冻结四身份字段；ConversationService 不在执行中重读 UI 指针；有 context 时全链路以 context 为准、另有 sid 则校验一致（FixPlan §4.1）；MCP client 可信注入覆盖模型伪造 session（禁 `setdefault`）；缺 session 拒绝不猜；`current()` 仅展示；无 context 分支限定 CLI/测试；传不可变字段即可，不强制全传整个 context。
- **测试**：A/B 交错访问 RAG/手册/拓扑/日志/报告；GUI 切 B 不改 A；展示指针改 C、环境变量改 D 后 A 仍只访问 A；MCP 缺 session 拒绝；伪造 session 被可信注入覆盖；GUI/Workflow 正常路径必带 context；CLI 兼容独立测试。
- **风险**：`RequestContext.create()` 空 session 落 default（§3.3）的边界要写清，避免"允许 CLI default"被误读为"业务可空"。

### Phase 3：取消注册表生命周期收敛（P2，按 P1 优先级执行）

- **目标文件**：`core/request_context.py` 及 create/cancel/release 调用方（`gui/worker.py:638`、`core/workflow_engine.py:290`）。
- **实施要点**：终态（成功/失败/异常/取消/超时）均释放；**读取不创建**（§3.1）；迟到 cancel 不重建已结束请求 Event；未知 request_id 语义明确；「先取消后开始」若支持需 TTL，否则拒绝并文档化；不删注册表本身。
- **测试**：大量请求完成后注册表回落；四类终态均释放；A 取消不影响 B；迟到取消不污染新请求；并发 create/cancel/release 不误删；新增「注册表规模回落」定量断言。
- **风险**：改 `cancelled()` 语义会影响所有 `context.cancelled()` 调用点（`agent.py:371,543,605`、`workflow_engine.py` 多处），需保证「已取消仍返回 True」不回归。

### Phase 4：全局状态分级与兼容边界固化（P2）

- **目标**：按 Phase 0 清单逐项落实分级（保留常量/基础设施/锁/缓存，会话数据按 session，台账按 workspace，CLI 全局显式化）。
- **边界**：不为「全局变量归零」制造小包装/重复缓存/额外状态层；仅固化边界，不做无关重构。
- **验收**：与 Phase 0 current 清单逐项对齐，审计清单与最终代码一致。

### Phase 5：隔离验收与审计闭环（P0 最终门禁）

- **场景矩阵**：FixPlan §5 九场景（A/B 并发、GUI 切换、展示指针污染、MCP 缺身份、MCP 伪造身份、A 无快照、CLI 兼容、取消隔离、异常回收）。
- **输出**：更新两份 current 审计文档；新增 `MD/reports/global_state_isolation_acceptance.md`；过时架构章节按小节更新（不复制整份审计）。
- **DoD**：FixPlan §5 的 12 项勾选项全部满足；Python 3.14.11 下定向测试、compileall、`git diff --check` 通过；报告记录真实命令与退出码，未执行项写「未执行」。

---

## 6. 执行顺序与停等点

| 顺序 | 阶段 | 优先级 | 授权方式 |
|---|---|---|---|
| 1 | Phase 0 只读审计 | P0 | **先授权**：产出 current 版清单，不改业务代码，提交后停等 |
| 2 | Phase 1 拓扑快照回退 | P1 | Phase 0 审阅后单独授权 |
| 3 | Phase 2 身份边界 | P1 | 单独授权 |
| 4 | Phase 3 取消注册表 | P2（按 P1 执行） | 单独授权，可与 Phase 2 顺序互换但需分别 commit |
| 5 | Phase 4 状态分级 | P2 | 依赖 Phase 0 清单，单独授权 |
| 6 | Phase 5 验收闭环 | P0 | 依赖 1～4 全部完成，单独授权 |

**不一次性授权全部阶段。每阶段独立 commit，默认不推送；推送需当次明确授权。**

---

## 7. 全局红线（继承 FixPlan §7/§8 + 项目硬约束）

1. 先 Phase 0，审计产物提交后停等，不擅自进 Phase 1；
2. 每次只做一个 Phase，逐阶段授权；
3. 每阶段独立新增 commit，不 amend / rebase / reset / force-push；
4. `git add` 不加 `-f`；阶段报告按 `.gitignore` 白名单入库；
5. 不把「非集成回归」称离线测试（6b 口径见 `docs/review_protocol.md` §4）；
6. 测试用唯一 `--basetemp`，不固定目录；
7. 不使用 `ContextVar`/`threading.local` 作默认修复；不新增 Wrapper/Adapter/V2/Legacy；
8. 不机械 session 化 workspace 级台账；不吞身份错误或文件异常；
9. 不把未执行测试写成通过；不改无关的模型/数据/UI/算法模块；
10. 发现计划外 P0/P1 问题先停等报告（本轮 §3.1 已在规划阶段暴露，供授权时一并决策）。

---

## 8. 当前授权状态

- [x] 拉取最新代码
- [x] 只读核对 + 执行规划
- [ ] Phase 0 只读审计实施授权：**待用户确认**
- [ ] Phase 1～5 业务代码修改授权：**待 Phase 0 审阅后逐阶段确认**
- [ ] 推送远端：**待用户当次明确授权**

> 本文件入库不等于业务代码整改授权。下一步仅在用户明确授权 Phase 0 后启动只读审计。
