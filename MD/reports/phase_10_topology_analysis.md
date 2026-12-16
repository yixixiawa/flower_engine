# Phase 10 阶段报告：拓扑影响分析与网络变更评估

- **Commit**：`2a9cfe2`（`feat(topology): add impact analysis, path and redundancy analysis with change diff`）
- **规模**：27 files changed, +3064 / -3
- **分支**：`main`（本地 `ahead 6`，Phase 5～10 均未推送，等用户授权）
- **依据**：`MD/shchedule/fixplan2.md` §8（P10-01 ～ P10-06）、§8.4 测试要求、§8.5 验收条件

## 1. 阶段目标

在已有 `TopologyRepository` 之上建立**分析**能力（不是再画一张图），让 Agent 能回答四类问题：

1. 某台设备故障会影响哪些设备 / 网段 / VLAN？
2. 某条链路中断会切走哪些设备？是否还有替代路径？
3. 某个 VLAN 或网段变化会影响哪些端口？（变更前后比较）
4. 关键设备是否存在单点故障、链路是否有**有效**冗余？

硬约束与 Phase 9 一致：本阶段只做分析与评估，**不自动批准任何生产变更**，所有结论必须能追溯到快照与探测证据。

## 2. 修改前审计

| 项 | 结果 |
|---|---|
| 分支 / 跟踪 | `main` / `main/main`，工作区干净（Phase 9 后无未提交修改） |
| 前置提交 | `d1b3f95`（Phase 9）存在；`ahead 5` |
| 基线测试 | **765 tests, failures=0, errors=0, skipped=1**（`--junitxml` 采集） |
| 现有拓扑**读**能力 | `TopologyRepository.load_flood/flood_meta/check_consistency/purge_session` |
| 现有拓扑**模型** | `topology_model.load_topology_model` —— 面向 GUI 视图，按会话过滤，缺接口/VLAN/网段 |
| 现有解析能力 | `topology_flood.parse_interfaces/parse_arp/parse_mac_table/parse_lldp_*`（可直接复用） |
| 现有数据 | 快照含 `devices / links / parents / levels / roles / results[].raw`（`display version`、`ip interface brief`、`arp`、`mac-address`） |
| 关键缺口 | ① 无「事实层」，各分析各自解释字段；② 无 VLAN/网段模型（掩码从未采集）；③ 无快照历史，无法「变更前 vs 变更后」；④ 图算法（路径/分量/单点）零散或不存在 |
| 结论 | P10 是**纯新增分析层**：不改发现逻辑、不改 GUI、不动既有数据结构，只在快照之上加事实层与图算法 |

实施前识别的 5 个风险（全部已在实现中处置）：

1. **拿全局快照当会话结论**（Phase 9 实测踩过）→ `load_facts` 只读 `session/<sid>/` 下自己的文件，不存在即报「没有快照」。
2. **v1 裸快照无法验证归属**仍被分析 → 直接拒绝（`legacy_snapshot`），不做「按路径猜归属」。
3. **掩码未采集却按 /24 推断网段** → 事实层显式写「掩码未知，置信度 low」，宁可少说。
4. **把两条边当冗余** → 冗余判定要求替代路径存在，且路径上的中间设备若本身是单点要单独标 `risk`。
5. **「有变化」但说不清变在哪** → 变更比较按设备/链路/端口/VLAN/网段五个维度出结构化差异。

## 3. 修改文件清单

**新增（7 个核心模块 + 1 个 MCP 服务端 + 6 个工具 + 7 个测试文件）**

| 文件 | 职责 |
|---|---|
| `core/topology_facts.py` | 事实层：归属校验（`_trust`）、过期分级、node/edge/vlan/subnet + `Observation`（来源/时间/置信度/是否实测） |
| `core/topology_graph.py` | 图模型：`resolve/neighbors/path/edge_disjoint_paths/subgraph/components/articulation_points/dependency_chain` |
| `core/topology_validate.py` | P10-01 校验：阻断（归属/裸快照/空快照）与提示（重名/孤立/缺接口/重复链路/不可达/过期）两档 |
| `core/topology_impact.py` | P10-03 影响分析：设备失效 / 链路中断，结论强制分 `confirmed / suspected / unknown` |
| `core/topology_history.py` | P10-04 支撑：会话内快照归档（指纹去重、保留 12 份、随会话清理） |
| `core/topology_change.py` | P10-04 变更比较：设备/链路/端口/IP/VLAN/网段五维差异 + 连通性影响 |
| `core/topology_redundancy.py` | P10-05 冗余：单点故障（根侧判定）、链路备份、单点上的备份风险、过度依赖、分区风险 |
| `mcp_tools/topology_analysis_server.py` | 新 MCP 服务端（注册中心，只装配工具） |
| `mcp_tools/tools/validate_topology.py` 等 6 个 | P10-06 Agent 入口（一工具一文件） |
| `tests/test_topology_facts.py` … `test_mcp_topology_analysis.py` | 7 个测试文件，75 例 |

**修改（6 个）**

| 文件 | 改动 |
|---|---|
| `core/topology_repository.py` | `purge_session` 一并清理 `topology_history/`（归档含完整链路与地址） |
| `mcp_tools/__init__.py` / `client.py` | 注册 `topology-analysis` 服务端（工具 27 → 33） |
| `NetworkClaw.spec` | 补齐 7 个 core 模块、1 个服务端、6 个工具模块的 hiddenimports |
| `tests/conftest.py` | 新增 `LAB_TRIANGLE / LAB_CHAIN`、`write_topo / make_facts / make_graph` 夹具（过期用 utime 改 mtime，不骗内容时间戳） |
| `tests/test_mcp_servers.py` | 服务端清单 + 工具总数断言 27 → 33 |

## 4. 设计决策

**4.1 先事实、后分析（唯一口径）**
快照是原始探测结果，直接读 JSON 会让每个分析函数各有一套字段解释。`topology_facts` 把它翻译成带出处的 node/edge/vlan/subnet，上层只读事实——「同一条链路在 A 工具高置信、B 工具低置信」这种自相矛盾从结构上被消除。

**4.2 归属不可验证就不分析**
`_trust()` 检查 `_meta.session_id / workspace_id` 与请求一致；v1 裸快照、超过 7 天未更新一律拒绝（`SnapshotUntrusted` 带 `code`）。超过 24 小时只降置信 + 提醒，因为「刚改过网络」的场景仍需要分析，但结论必须写明时效。

**4.3 结论三分，不许合并**
`confirmed`（LLDP/CDP 实测邻居）/ `suspected`（MAC 推导、层级下级、移除后失联）/ `unknown`（缺接口回显、无链路、唯一根）。报告与工具输出都保留三档——把推测说成确定是本阶段最需要防的错误。

**4.4 单点判定按「根侧」而不是按分量大小**
移除核心 SW1 后，剩下的大分量是接入层、孤立的是出口 AR1。受害的是**失去出口的接入层**，不是 AR1。`articulation_points` 以「含上行根的那个分量」为主侧，其余为 `cut_off`。

**4.5 冗余必须解释「为什么不算」**
`edge_disjoint_paths` 除边不相交外还判节点是否共用；链路冗余先屏蔽直连边再找替代路径，替代路径经过单点设备时输出 `risk`；路径含 MAC 推导则标「待验证」。不做 STP/路由/带宽判断——没采集就写进 `limitations`。

**4.6 变更基线放在会话内**
归档目录 `session/<sid>/topology_history/`，内容指纹去重、保留 12 份、删会话随 `purge_session` 清理。首次比较建立基线（不是失败），之后每次有变化才追加归档——避免「改了三次只看到最后一次」。

## 5. 具体实现

### 5.1 P10-01 拓扑数据校验

- 阻断：`untrusted_snapshot / unavailable_snapshot / no_nodes`（`ok=False`，上层必须停）。
- 提示：`duplicate_name`（要用 id 指定）、`isolated_node`、`missing_interface`、`interface_not_observed`、`duplicate_edge`（可能是聚合链路）、`unreachable_device`、`stale_snapshot`、`self_loop / dangling_edge`（来自事实层的剔除记录）。
- 输出 `stats`：节点/链路/孤立数/分量数/证据分布/VLAN/网段，供模型判断数据成色。

### 5.2 P10-02 拓扑图模型

无第三方依赖（不引 networkx）。`TopologyGraph` 提供 id 解析（精确匹配，禁止模糊——否则 SW1 会被解析成 SW10）、邻接、BFS 最短路径（支持避开节点/边）、边不相交路径、子图扩展、连通分量、单点、`parents` 依赖链（带环路保护）。

### 5.3 P10-03 影响分析

- 设备：确认邻居 = 有端口信息的 LLDP/CDP 邻居；推测 = MAC 邻居 + 「移除后与上行根断开」 + 直接下级；无法判断 = 无接口回显 / 无链路 / 目标是唯一根。
- 链路：确认「两端直连中断」；推测「被切走的下游」；端点自己不计入 `cut_off`（它已写在 confirmed 里），改为 `notes` 里的「失去上行」；存在替代路径时明确写出路径，避免夸大影响。
- 置信度取最低：快照过期 → 整体 `low`，即使某条边是 LLDP。

### 5.4 P10-04 变更比较

链路身份用**设备对**，端口变化单列 `interface_changed`（否则换口会被算成删一条加一条）；设备改名单列 `renamed`；VLAN 比的是 MAC 转发表实测端口，网段比的是接口 IP；差异附 `impact`（连通分量是否增加、删除链路/设备的提醒）。

### 5.5 P10-05 冗余分析

单点列表按被切走规模排序并给 severity；`partition_risk` 判定「移除即分裂一半以上」；`over_dependency` 取度数最高的前三个枢纽；`via_nodes` 与 `risk` 说明「备份路径本身经过单点」。

### 5.6 P10-06 Agent 入口

新服务端 `topology-analysis`（工具总数 33）。6 个工具全部只读离线，全部带 `session` 参数（客户端可信覆盖），失败返回可读文本而非异常；查询类工具在找不到设备时列出候选，方便模型改查而不是瞎猜。

## 6. 新增测试

75 例（定向 182 例含既有拓扑/ MCP 回归）：

| 文件 | 例数 | 覆盖 |
|---|---|---|
| `test_topology_facts.py` | 11 | 归属/裸快照/会话与工作区不符/过期两档/**不回退全局快照**/掩码未知/VLAN/剔除链路 |
| `test_topology_graph.py` | 12 | 解析/邻接/路径/避开节点/边不相交/共用节点不算独立/分量/单点根侧/子图/依赖链环路 |
| `test_topology_validate.py` | 10 | 通过/重名/孤立/缺接口/重复链路/过期/不可达/不可信/无快照/空快照 |
| `test_topology_impact.py` | 11 | 三分结论/MAC 推测/歧义拒绝/叶子无切走/失去上行/替代路径/链路不存在/过期降级/无快照 |
| `test_topology_change.py` | 11 | 基线/无变化/删链路/端口变化不算增删/IP 变化/VLAN 变化/新增设备/会话隔离/无快照/删会话清理 |
| `test_topology_redundancy.py` | 11 | 链式单点/环网无单点/无备份/三角有备份/仅 MAC 待验证/备份经过单点/聚焦/过度依赖/局限说明 |
| `test_mcp_topology_analysis.py` | 9 | 6 个工具的文本输出、avoid 生效、缺失快照不抛异常 |

## 7. 定向测试结果

```
182 tests, failures=0, errors=0, skipped=0
（test_topology_* 6 个新文件 66 例 + test_mcp_topology_analysis 9 例
  + 既有 topology_repository/flood/model 87 例 + test_mcp_servers 20 例）
```

## 8. 全量测试结果

```
841 tests, failures=0, errors=0, skipped=1, exit=0
基线 765 → +76（新用例 75 + 服务端参数化多 1 例）
```

`compileall` 通过、`git diff --check` 无空白问题、密钥扫描无命中。

## 9. 遗留问题

1. **GUI 无分析入口**：影响分析 / 冗余 / 变更比较目前只能由 Agent 调用，拓扑页签没有按钮。
2. **掩码未采集**：`display ip interface brief` 不带掩码，网段只能显示「IP（掩码未知）」；要给出真实网段需补 `display ip interface` 或 `display current-configuration interface`（P10 未扩大探测命令集）。
3. **VLAN 仅来自 MAC 转发表**：只能反映「学到过 MAC 的端口」，配置里存在但无流量的 VLAN 看不到；需补 `display vlan`。
4. **没有路由模型**：`Route` 只在数据模型里预留概念，未采集路由表，因此「路由变化」不在比较维度内。
5. **影响分析不计转发面**：STP 阻塞、路由重选、链路聚合成员都未建模，结论标注为「连通性推理」。
6. **归档保留 12 份且无 GUI 查看**：变更历史只能通过工具返回条数，不能浏览/导出。
7. **跨工作区拓扑迁移未处理**（承 Phase 8/9）：删工作区后配置快照与拓扑归档的归属迁移仍未做。
8. **`check_consistency` 未接入启动自检**（承 Phase 4 遗留）。

## 10. 验收表（对照 §8.5）

| 验收条件 | 结果 | 证据 |
|---|---|---|
| 拓扑数据校验完整 | 通过 | `topology_validate`，阻断/提示两档 + 8 类问题码 |
| 图模型可供统一分析 | 通过 | `TopologyGraph` 9 个查询接口，影响/冗余/变更全部复用它 |
| 支持设备和链路影响分析 | 通过 | `analyze_device_impact` / `analyze_link_impact` |
| 支持网络变更比较 | 通过 | `compare_topology_snapshots`，五维差异 + 连通性影响 |
| 支持冗余和单点故障分析 | 通过 | `analyze_redundancy`，单点/备份/风险/分区 |
| 分析结论带有依据与置信度 | 通过 | 每条结论带 `basis`/`evidence`/`confidence`；整体置信度取最低 |
| 过期或错误归属数据不会被当作可信结果 | 通过 | 归属不符 / v1 / >7 天 → 拒绝；>24h → 降级 + 警告 |
| Agent 可以调用分析工具 | 通过 | 新服务端 `topology-analysis`，工具 27 → 33 |
| 全量回归通过 | 通过 | 841 tests, 0 failures, 0 errors, 1 skipped |

## 11. Git Commit

```
2a9cfe2  feat(topology): add impact analysis, path and redundancy analysis with change diff
         27 files changed, 3064 insertions(+), 3 deletions(-)
```

未推送：按 §2.5，本地 `ahead 6`（Phase 5～10），等用户授权后统一推送。

## 12. 阶段收尾：Phase 5～10 完成情况

| 阶段 | 核心交付 | 提交 |
|---|---|---|
| P5 | ModelRouter（LOCAL/API/AUTO + 能力匹配 + 失败分类） | `94b4983` |
| P6 | GUI 事件身份（事件信封 + 请求状态机 + 作用域隔离） | `3613cf5` |
| P7 | 工作区管理（切换/删除/迁移含回滚 + 管理对话框） | `c931f46` |
| P8 | 配置快照（版本/Diff/脱敏/8 条审计规则） | `3aa1c1a` |
| P9 | 工作流引擎（依赖编排 + 五级风险 + 一次性审批 + 报告） | `d1b3f95` |
| P10 | 拓扑影响分析（事实层 + 图模型 + 影响/冗余/变更 + 6 个工具） | `2a9cfe2` |

对照 §11 最终验收目标：Workspace 隔离、DeviceRegistry、RequestContext、ModelRouter、GUI 并发事件、TopologyRepository、ConfigRepository、Workflow Engine、Risk Policy、Impact Analysis 十项能力均已落地并各有独立提交与测试报告。剩余差距集中在「GUI 入口」与「采集面扩展」（掩码/VLAN/路由），属产品完善项，不阻塞本方案验收。
