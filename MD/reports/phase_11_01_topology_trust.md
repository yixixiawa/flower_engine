# P11-01 拓扑正确性与可信度整改报告

- 整改依据：`MD/shchedule/fixplan3.md`
- 对应条目：P0-01、P0-02、P1-01、P1-02
- 审查基准：`2a9cfe2`
- 整改范围：拓扑事实层、图模型、影响分析、冗余分析、数据校验及对应测试
- 基线：841 tests / 0 failures / 0 errors / 1 skipped
- 整改后：**864 tests / 0 failures / 0 errors / 1 skipped**

---

## 一、问题与根因

### P0-01 根节点判断逻辑缺陷

原 `TopologyGraph.roots()` 在找不到「有邻居且无 parent」的节点时，会把所有连通节点
都当作根。无方向证据的链 `/` 环因此被伪装成多根拓扑，后续影响分析再拿这些“根”判断
`cut_off`，得出确定性的上下游结论。

根因：**把“没有 parent 字段”误当成“位于上游”**。连通关系只能证明节点相连，不能证明
方向；父子关系缺失时必须返回方向未知。

### P0-02 缺失链路证据默认 LLDP

原事实层使用 `link.get("evidence") or "lldp"`。只要记录漏了 `evidence`，未知链路就会被
提升为 LLDP 高置信事实，甚至 `verified=True`。

根因：**默认值选择了最高信任等级**，且置信度只读记录声明值，没有证据类型上限。

### P1-01 时间未知仍可能高置信

原 `confidence_floor()` 只在 `age_min` 已知且超过 24 小时时降级；`age_min=None` 反而
返回 `high`，与“未取得快照时间”的警告自相矛盾。

根因：时效判断只处理 stale，没有 unknown 状态；置信度也没有聚合链路证据和结构完整性。

### P1-02 工作区归属校验不严格

原 `_trust()` 只在快照与请求都提供 workspace 且不一致时拒绝。快照缺 workspace、请求缺
workspace、快照缺 session 都可能绕过检查。

根因：把“精确匹配”写成了“非空时才比较”，缺少失败关闭语义。

---

## 二、整改内容

### 1. 方向与连通分量分离

`core/topology_graph.py` 新增 `direction()`：

- 返回 `known / partial / direction_unknown`。
- `parents` 是唯一方向证据；完全没有父子关系时返回 `direction_unknown`。
- 父子成环、无法回溯到根、部分分量缺方向证据时同样不输出确定性方向。
- `roots()` 删除全量回退；无父子证据时返回空。

`articulation_points()` 拆成两类结论：

- `split_components`：任何时候都可给出的图论事实。
- `cut_off / cut_off_names`：只有 `direction_status == known` 时才允许给出。
- 方向未知时 `cut_off=[]`，并保留 `direction_status` 与分裂分量。

### 2. 影响分析不再伪造上下游

`core/topology_impact.py`：

- 设备失效、链路中断均新增 `direction_status`、`components_before`、`components_after`。
- 方向未知时不做 `_reach_to_roots()` 推演，`cut_off` 为空。
- `unknown` 明确增加“上下游方向”原因。
- 摘要文本输出“方向未知”和移除后的连通分量。
- `_reach_to_roots()` 删除“无根时退回最大分量”的兜底。

### 3. 链路证据与置信度独立判定

`core/topology_facts.py`：

| 证据 | 最高置信度 | verified |
|---|---|---|
| lldp / cdp | high | true |
| mac / manual | medium | false |
| unknown / 其它未知值 | low | false |

- 缺 `evidence` 默认 `unknown`，不再默认 LLDP。
- 记录声明 `confidence=high` 但证据为 unknown/mac 时，按证据上限降级并加警告。
- 非法置信度按 low 处理并加警告。
- 未知证据链路增加明确 warning。

### 4. 置信度综合时效、证据与完整性

`TopoFacts` 新增 `freshness()`：

- `fresh`：≤24 小时。
- `stale`：>24 小时。
- `unknown`：时间未知。

`confidence_floor()` 现在：

- 时间未知或过期 → 最低 low。
- 任一链路低置信 → 整体低置信。
- 无链路或存在被剔除链路 → 整体最高 medium。
- `as_dict()` 输出 `freshness`。

### 5. 归属校验失败关闭

`_trust()` 现在要求：

- 快照 session 非空、请求 session 非空、两者精确相等。
- 快照 workspace 非空、请求 workspace 非空、两者精确相等。
- 缺失分别抛 `session_missing` / `workspace_missing`。
- v1 裸快照仍由 `legacy_snapshot` 拒绝；旧数据迁移走 `TopologyRepository.migrate_legacy`，
  正常运行模式不提供绕过校验的隐式兼容。

### 6. 校验与冗余分析联动

`core/topology_validate.py` 新增提示：

- `freshness_unknown`
- `direction_unknown`
- `unknown_link_evidence`

并输出 `confidence / freshness / direction_status`。

`core/topology_redundancy.py`：

- 单点结果新增 `split_components / direction_status`。
- 方向未知时按分裂分量评估严重度，但不再称为下游受害侧。
- 替代路径含未知证据时统一标“待验证”。

---

## 三、改动文件

| 文件 | 改动 |
|---|---|
| `core/topology_facts.py` | 证据默认值、置信度上限、freshness、严格归属校验 |
| `core/topology_graph.py` | direction 状态、roots 失败关闭、单点结论拆分 |
| `core/topology_impact.py` | 方向未知处理、连通分量输出、未知证据降级 |
| `core/topology_redundancy.py` | 分裂分量与上下游结论分离、未知证据提示 |
| `core/topology_validate.py` | 时效/方向/证据提示与置信度输出 |
| `tests/test_topology_facts.py` | 归属缺失、证据矩阵、时间未知 |
| `tests/test_topology_graph.py` | 无父链/环、父环、单点方向未知、随机图属性 |
| `tests/test_topology_impact.py` | 无方向设备/链路影响、未知证据链路 |
| `tests/test_topology_redundancy.py` | 无方向单点结论 |
| `tests/test_topology_validate.py` | 未知时效/方向/证据校验 |
| `docs/mcp_tools.md` | 更新分析前置条件与结论纪律（docs 目录 gitignore） |

---

## 四、测试证据

### 定向回归

`205 tests / 0 failures / 0 errors / 0 skipped`

覆盖：拓扑事实、图模型、校验、影响、冗余、变更、仓库、泛洪、模型、MCP 工具与服务端装配。

### 新增回归

本轮新增 **23 个用例**：

- 无父节点链式拓扑、无父节点环形拓扑。
- 父节点成环、方向未知单点分裂。
- 固定种子随机图（40 组）删点后的分量划分与路径一致性。
- 缺失 evidence、unknown 高置信声明压回 low。
- LLDP/CDP/manual/mac/unknown 证据矩阵。
- 快照时间未知降级。
- 缺失 session、缺失 workspace、请求上下文缺失 workspace。
- 方向未知设备/链路影响、未知证据断链结论。
- 校验层 unknown freshness / direction / evidence。

### 全量回归

`864 tests / 0 failures / 0 errors / 1 skipped`，EXIT=0。

静态检查：

- `compileall core mcp_tools gui tests`：通过。
- `git diff --check`：通过。
- Secret 扫描：无命中。

---

## 五、语义修正说明

既有测试 `test_device_impact_splits_confirmed_and_suspected` 的整体置信度期望由 `high`
改为 `medium`。这不是降低断言要求，而是修复原断言与事实层口径不一致：该快照含一条
MAC 推导链路，按 P1-01 的“综合证据来源”要求，整体置信度必须取最低证据；局部 LLDP
邻居的 `confirmed` 仍保持 high 断言。

---

## 六、遗留

- 本阶段只处理拓扑正确性与可信度，未进入 P11-02 Workflow 超时整改。
- 拓扑采集仍未包含掩码、VLAN 配置、路由表、STP/带宽数据；相关 unknown 会继续保留。
- `direction()` 当前以整个快照为范围；多工作区并发隔离属于后续 P11-04/05 范畴。
