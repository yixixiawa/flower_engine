# Phase 5～10 整改汇总汇报

- 仓库：`git@github.com:yixixiawa/flower_engine.git`
- 分支：`main`
- 推送区间：`f105ba2..2a9cfe2`（6 个提交）
- 汇总规模：**79 个文件，+12912 / −283**（新增 57、修改 22）
- 验证：全量 `841 tests, failures=0, errors=0, skipped=1`，`compileall` 通过，`git diff --check` 无空白问题，密钥扫描无命中
- 测试基线演进：572 → 593 → 627 → 657 → 704 → 765 → **841**

---

## 一、提交清单

| # | 提交 | 主题 | 文件 | 增/删 | 关键内容 |
|---|---|---|---|---|---|
| 1 | `94b4983` | `feat(model)` | 20 | +1168 / −51 | 统一 ModelRouter：LOCAL / API / AUTO，冻结路由快照，失败分类 |
| 2 | `3613cf5` | `feat(gui)` | 11 | +1538 / −207 | 请求作用域事件身份，20 个裸信号收敛为单一事件信封 |
| 3 | `c931f46` | `feat(workspace)` | 7 | +1613 / −38 | 工作区管理：切换 / 删除 / 迁移，含完整回滚 |
| 4 | `3aa1c1a` | `feat(config)` | 14 | +2176 / −0 | 配置快照仓库 + 结构化 Diff + 8 条安全审计规则 |
| 5 | `d1b3f95` | `feat(workflow)` | 21 | +3371 / −2 | 只读巡检工作流引擎 + 风险分级 + 一次性审批 + 报告 |
| 6 | `2a9cfe2` | `feat(topology)` | 27 | +3064 / −3 | 拓扑影响分析、路径、冗余、快照变更对比 |

> 文件数为该提交涉及数（同一文件跨阶段重复修改，故合计 100 > 去重 79）。

---

## 二、Phase 5：模型路由（`94b4983`）

**问题**：模型选择散落在各处，LOCAL / 云端混用，失败后无限重试，用户看到的「已流出半句又换 Key 重来」。

**新增**

| 文件 | 职责 |
|---|---|
| `core/model_policy.py` | `ModelMode`（LOCAL/API/AUTO）、`RoutingPolicy`、`resolve_policy`、JSON 读写；单次覆盖不落盘 |
| `core/model_capability.py` | `ModelCapability.from_provider()` + `matches()`，**不按模型名猜能力** |
| `core/model_router.py` | `decide_route(provider, policy, task, mode_override, cloud_allowed) → RouteDecision` |

**要点**

- LOCAL 模式下云 Provider 不入选，且 `allow_fallback=False`；显式传入的 Provider 对象能力不足时**保留它**并降级为纯对话，不偷偷替换。
- `ProviderError` 增 `kind`：auth / timeout / rate_limit / context_overflow / unsupported_tool / user_denied / unavailable。上下文超限与非法请求**不重试**。
- `RequestContext` 增 frozen `route` 字段，路由决策随请求冻结，执行期间不再读全局配置。
- `user_config` schema v1 → v2，新增 `routing` 段，兼容读旧配置。

---

## 三、Phase 6：事件身份与生命周期隔离（`3613cf5`）

**问题**：GUI 侧 20 个裸 `pyqtSignal` 各行其是，切换会话后旧请求的回包会污染新会话视图；「停止」按钮实际只能停最后一个请求。

**新增 `core/event_identity.py`**

- `EventType`：`BUSY_CHANGED` / `ERROR` / `ANSWER_DONE` / `REQUEST_FINISHED` / `CANCELLED` / `CONFIG_SNAPSHOT` / `COMPLIANCE` 等。
- `EventScope`（request_id / session_id / workspace_id / kind）与 `GuiEvent` 信封，`EventScope.for_session()` 构造。
- `RequestState` 状态机 + `RequestRegistry` 台账：**终态不可逆**，取消按 `request_id` 精确命中。

**要点**

- 三个作用域分离：请求级事件不跨会话、会话级不跨工作区、工作区级不跨进程。
- `worker` 信号收敛为单一 `sig_event`（`sig_log`/`sig_state` 保留兼容）；`_ask()` 一进入即建 `RequestContext`。
- `mcp_tools/client.py` 原来用 `setdefault` 注入 session，模型可伪造 —— 改为**强制覆盖**。
- 修掉一处死分支：`service` 定时任务在 `_handle` 无对应分支，侧边栏长期不刷新。

---

## 四、Phase 7：工作区管理（`c931f46`）

**问题**：工作区只能建不能管；切换工作区时视图与物理目录不同步，切完了仍看到上一个工作区的设备。

**新增**

| 文件 | 职责 |
|---|---|
| `core/workspace_admin.py` | `summary()` / `switch()` / `delete()` / `move_session()` / `move_devices()`，**纯逻辑无 Qt** |
| `gui/workspace_dialog.py` | 工作区管理对话框，`▶` 标记当前组，删除前展示影响面 |

**要点**

- 删除带 `_rollback_delete`：物理目录、`workspaces.json`、会话归属任一环失败即整体回滚。
- 切换顺序固定为「确认请求策略 → 落盘 → 视图换血」，杜绝「盘已切、界面没切」。
- 视图刷新改为**先清空再重载**，并用 `_device_gen` 自增作废在途设备探测回包。
- 失败提示 5 秒去重（`is_duplicate_failure`），避免弹窗风暴。

---

## 五、Phase 8：配置快照与审计（`3aa1c1a`）

**问题**：配置采集只在对话里流一遍，没有留存、无法比较、无法追溯「谁在什么时候把什么改了」。

**新增 5 个模块**

| 文件 | 职责 |
|---|---|
| `core/config_text.py` | 标准化（去时间戳/序号噪声）、`raw_hash` + `config_hash` 双哈希、`mask_line()` 脱敏 |
| `core/config_snapshot.py` | `ConfigRepository`：save / get / latest / previous / list_versions / purge_* / reassign_workspace |
| `core/config_collect.py` | 复用 `device_conn` 只读采集 running / startup |
| `core/config_diff.py` | `diff_snapshots()` + `render_text()`，含计数、hunk、配置摘要 |
| `core/config_audit.py` | 8 条安全规则 + 变更分类（vlan / management / acl 等） |

**要点**

- 落盘路径 `data/config_snapshots/<workspace>/<device-slug>/<stamp>-<sid16>.json`，原子写 + 保留策略。
- 损坏快照**不静默改名**，抛 `ConfigSnapshotCorrupt` 保留审计证据。
- 脱敏覆盖 `password simple|cipher`、`local-user`、`enable secret`、`snmp-agent community`（含 `cipher` 变体）、`radius shared-key`、`set authentication password cipher`。
- 同秒两次采集时间戳相同 → 新旧反转，改以 mtime 为主键排序。
- GUI 新增「配置」页签：设备下拉 → 采集 → 版本列表 → Diff + 风险 → 清理。

---

## 六、Phase 9：巡检工作流（`d1b3f95`）

**问题**：巡检靠模型临场编命令顺序，同一次巡检两次跑出不同结论；写操作与只读操作没有统一闸门。

**新增 7 个模块 + 1 个 MCP 服务端**

| 文件 | 职责 |
|---|---|
| `core/workflow_types.py` | 状态机 `ok/failed/skipped/blocked/cancelled/timeout`，**终态不可逆** |
| `core/workflow_risk.py` | 动作效果登记表 → L0/L1/L2/L3/UNKNOWN |
| `core/workflow_approval.py` | sha256 绑定「动作 + 完整参数 + 身份」的一次性凭据（跨进程） |
| `core/workflow_engine.py` | 拓扑排序、依赖、失败终止、取消、单步/整体超时、重试 |
| `core/workflow_actions.py` | 7 个只读动作，命令二次过 `command_guard` |
| `core/workflow_patrol.py` | 台账 → 连通 → 信息 → 配置 → Diff → 拓扑 → 报告 |
| `core/workflow_report.py` | 成功/失败/未执行三分，配置正文不入报告 |

**安全边界**

- 等级 = max(声明效果, 参数中命令的 `command_guard` 分级)，**声明不可洗白**；`inventory` 塞 `reboot` 得 L3。
- 未登记动作 = UNKNOWN，直接拒绝。
- L1 仅 `lab_mode` 放行；L2 无凭据即 `blocked`；L3 即便带审批也拒绝；`approver=agent/model` 直接拒。
- 凭据落 `data/workflow_approvals/`，MCP 子进程可读；参数改一字符即 `params_mismatch`，10 分钟过期。

**依赖图**：`inventory → connectivity → {facts → configs → diff, topology} → report`；`report` 步骤 `run_on_skipped=True` —— 采集全挂了也必须出报告，把「哪一步没跑」写清楚。

---

## 七、Phase 10：拓扑影响分析（`2a9cfe2`）

**问题**：只有拓扑图，没有推理。无法回答「SW1 挂了谁断」「这条链路断了有没有备份」「和上次比改了什么」。

**新增 7 个模块 + 6 个 MCP 工具（工具总数 27 → 33，服务端 7 → 9）**

| 文件 | 职责 |
|---|---|
| `core/topology_facts.py` | 快照 → node/edge/VLAN/网段 + 出处（来源/时间/置信度/是否实测），归属与过期校验 |
| `core/topology_graph.py` | 精确解析、邻接、BFS 路径、边不相交路径、连通分量、单点、子图、依赖链 |
| `core/topology_validate.py` | 阻断 / 提示两档校验（P10-01） |
| `core/topology_impact.py` | 设备失效 / 链路中断，结论强制三分 |
| `core/topology_history.py` | 会话内基线归档（指纹去重，保留 12 份） |
| `core/topology_change.py` | 五维差异：设备 / 链路 / 端口 / VLAN / 网段 |
| `core/topology_redundancy.py` | 单点故障 / 链路备份 / 备份上的单点 / 分区风险 |

**口径纪律**

- `load_facts` **只读本会话快照，不回落全局**；v1 裸快照、归属不符、>7 天 → `SnapshotUntrusted` 拒绝；>24h → 置信降 low。
- 结论三分：confirmed（LLDP/CDP 实测）/ suspected（MAC 推导、移除后失联、层级下级）/ unknown（缺接口、无链路、唯一根），整体 confidence 取最低。
- 掩码从未采集 → 显式写「IP（掩码未知）」+ `prefix=None` + low 置信，**不按 /24 编一个网段**。
- 两条边 ≠ 有效冗余：屏蔽直连边后找替代路径，含 MAC 推导标「待验证」，经过单点设备额外标 `risk`。
- 链路身份用设备对：换口记为 `interface_changed`，不写成「删一条 + 加一条」。

---

## 八、跨阶段共性改动

| 文件 | 改动 |
|---|---|
| `NetworkClaw.spec` | 6 个阶段新增的 25 个模块/服务端/工具全部进 `hiddenimports`，onedir 打包不缺模块 |
| `.gitignore` | 新增 `data/config_snapshots/`、`data/workflow_reports/`、`data/workflow_approvals/`（含真实口令密文与设备配置） |
| `tests/conftest.py` | 隔离 `workspace_store.STORE_FILE`、`device_registry.ACCESS_PATH`、`config_snapshot.ROOT`、拓扑/归档目录；新增 `write_topo` / `lab_*` 夹具 |
| `mcp_tools/client.py` | 注册 `workflow`、`topology-analysis` 两个服务端；session 强制覆盖 |
| `docs/mcp_tools.md` | 工具清单 26 → 33，补两节说明 |
| `tests/test_mcp_servers.py` | 服务端-工具映射与总数断言同步（27 → 33） |

---

## 九、实测踩坑记录（均为根因修复）

| 阶段 | 现象 | 根因 | 处置 |
|---|---|---|---|
| 5 | 显式 Provider 被 Router 悄悄换掉 | 未区分「显式对象」与「按策略挑选」 | 加 `explicit_object` 粘性，能力不足则降级纯对话而非替换 |
| 6 | 切会话后旧请求回包污染新视图 | 信号无作用域，`_pending_*` 跨会话残留 | 事件信封 + 切会话清空待处理缓冲 |
| 6 | 模型可伪造 MCP session | `client.py` 用 `setdefault` | 改强制覆盖 |
| 7 | 迁移后设备列表读空 | 按新归属反查，实际归属尚未落盘 | 归属变更**前**先读快照 |
| 7 | 视图刷新时旧数据闪现 | 只作废标记未清空 | 先清空 + `_device_gen` 自增 |
| 8 | 同秒采集新旧版本反转 | 时间戳同秒，排序不稳 | 改以 mtime 为主键 |
| 8 | 损坏快照被改名（等于销毁证据） | 读失败即重命名 | 抛 `ConfigSnapshotCorrupt` |
| 8 | `snmp-agent community read cipher` 未脱敏 | 正则漏 `cipher` 变体 | 补正则 |
| 8 | `acl name TIME_ACL` 被当噪声删掉 | 动态字段正则过宽 | 收紧正则 |
| 9 | 审批 `consume()` 抛 `PermissionError` | 持锁后 `_write()` 二次抢同一把 msvcrt 锁（不可重入） | 走 `locked=True` 无锁分支 |
| 9 | 巡检把全局拓扑当本会话结论 | `load_snapshot` 会话缺失时回落全局 | 按 `flood_path().exists()` + `_meta` 判归属，不可归属即 `skipped` |
| 9 | 超时/取消被阻塞 IO 拖住 | `with ThreadPoolExecutor` 的 `shutdown(wait=True)` | 显式 `shutdown(wait=False, cancel_futures=True)` |
| 10 | 移除核心设备时把出口当受害者 | 单点判定取「最大分量」为主侧 | 改取「含上行根的分量」为主侧 |
| 10 | 「有替代路径」被误判成伪冗余 | `independent` 口径错 | 屏蔽直连边后计数，新增 `verified`/`via_nodes`/`risk` |
| 10 | `link_impact` 候选列表 `KeyError` | `neighbors()` 返回项无 `name` | 改用 `name_of()` |

---

## 十、验证与产物

- 全量回归：**841 tests / 0 failures / 0 errors / 1 skipped**（推送前复核，EXIT=0）
- 静态检查：`compileall`（core / mcp_tools / gui / tests）通过；`git diff --check` 无空白问题
- 密钥扫描：`sk-*` / `AKIA*` / 明文 `password=` 均无命中
- 运行期产物：`data/config_snapshots/`、`data/workflow_reports/`、`data/workflow_approvals/` 已清并入 `.gitignore`
- 阶段报告（本地，`MD` 与 `docs` 整目录被 gitignore，不入仓库）：
  `phase_05_model_router.md`、`phase_06_event_identity.md`、`phase_07_workspace_manager.md`、
  `phase_08_config_snapshot.md`、`phase_09_network_workflow.md`、`phase_10_topology_analysis.md`

---

## 十一、遗留与后续（未越界修改）

| 项 | 状态 |
|---|---|
| GUI 无巡检入口、无审批对话框 | 待做，Phase 9 只落了 MCP 入口 |
| GUI 无拓扑分析入口 | 待做，Phase 10 只落了 MCP 入口 |
| `data/workflow_reports/` 无保留策略 | 会持续增长 |
| 取消无法中断已阻塞的 IO | 只保证不再启动新步骤 |
| `check_consistency` 未接入启动自检 | 承 Phase 4 |
| 孤儿拓扑快照未自动回收 | 承 Phase 4 |
| `llm_client._stats_hook` / `run_log._session` 仍是进程级 | 多工作区并发统计会串 |
| 工作区删除后配置快照 / 拓扑归档归属未迁移 | 承 Phase 8/10 |
| Agent 系统提示未注入上次巡检结论 | 模型不知道上次巡检结果 |
| 探测量未含掩码 / `display vlan` / 路由表 | 网段与 VLAN 只是「已观测子集」 |
| 影响分析不含 STP / 路由 / 带宽 | 需先补采集能力 |
