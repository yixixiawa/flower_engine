# 阶段 2 报告：拓扑关系真实性与证据可信度（P0）

- 日期：2026-12-14
- 基线提交：`35723a6`（阶段 1 之后）
- Python：3.14.11（`.venv`）
- 状态：已完成，待独立提交；未推送

## 一、要解决的问题（来自 fixplan5 阶段 2）

P11-01 已处理过证据缺失/时效/归属信任，但仍有 5 项残留：

1. `facts.parents` 与真实图边缺少强制一致性校验。
2. 有 parent-child 声明但图中无边时，仍可能被解释成方向已知（P0）。
3. 多连通分量中的根节点判断未统一按分量解释，存在跨分量污染。
4. 冲突/过期/边被过滤时缺少统一、可追踪的 warning code，方向结论未据此降级。
5. 下游（validate/impact/redundancy/MCP）没有消费同一套关系真值。

## 二、复现证据（修复前）

直接构造 `TopoFacts`：节点 A/B/C，边仅 A-B、B-C，`parents={"C":"A"}`（C-A 无边）：

```
direction = known | roots = ['A', 'B']   ← 虚假方向 + 虚假根
```

## 三、实施方案

### T2-1 事实层（`core/topology_facts.py`）
- 新增统一边键 `edge_key(a,b)`，全拓扑模块唯一实现。
- 新增关系校验 code 常量：`relation_ok` / `parent_edge_missing` / `parent_node_missing` /
  `parent_self_reference` / `parent_cycle` / `parent_evidence_weak` / `direction_stale`。
- `TopoFacts` 新增 `relation_checks`（逐条声明的结构化结果）和 `verified_parents`（通过校验的方向证据）。
- `facts_from_data()` 对每条 parent 声明校验：两端节点存在、非自指、**图中确有对应边**、
  边证据可信（lldp/cdp）、无冲突；失败项写入 warnings，且不进入 verified_parents。
- 保留原始 `parents` 声明以便审计与降级说明。

### T2-2 图层唯一真值来源（`core/topology_graph.py`）
- 新增 `relation_status()`：合并原始声明、事实层校验、时效，输出统一
  `status/reason/roots/components/codes/warnings/verified_parents`。
- `direction()` 委托 `relation_status()`，保持旧返回结构兼容。
- `roots()` 改为按连通分量解释：根 = 分量内**从未被声明为 child**的节点；
  无效父声明的节点既不能获得方向、也不能被提升为根（修掉 P0 衍生漏洞）。
- `children()` / `dependency_chain()` 只读 `verified_parents`。
- `articulation_points()` 已通过 `direction()` 间接消费新语义。
- 模块私有 `_edge_key` 复用事实层 `edge_key`，消除两套实现。

### T2-3 下游统一口径
- `core/topology_validate.py`：遍历 `relation_checks` 输出统一 code（提示级，不阻断）；
  过期时输出 `direction_stale`。
- `core/topology_impact.py` / `core/topology_redundancy.py`：返回新增 `relation_codes`，
  与 validate / 图 层共享同一套方向真值；`direction_unknown/partial` 时 `cut_off` 仍为空。

### T2-4 测试
- 新增 `tests/test_topology_relation_trust.py`（14 例），覆盖 fixplan5 阶段 2 全部必测场景：
  单链路/树、多隔离分量、环路、缺方向证据、未知证据、过期快照、
  声明存在但图中无边、图中有边无方向映射、边被过滤、多厂商混合，
  以及 validate/impact/redundancy 的一致性。
- 更新 `tests/test_topology_graph.py` 两处既有测试：其数据原本违反新契约
  （声明父子关系但图中无边），补齐真实边让"环保护"测试意图继续成立，
  另加一例断言虚假方向被剔除。

## 四、修复后验证

```
direction = direction_unknown | roots = [] | codes = [direction_stale, parent_edge_missing]
dependency_chain('C') = []   # 虚假方向不再进入依赖链
```

MCP 工具层实测：
- `validate_topology` 输出 `parent_edge_missing` 提示；
- `analyze_device_impact` 在虚假方向下只报连通分量变化，不输出确定上下游结论。

## 五、测试与检查结果

- 定向拓扑测试：101 passed（基线 87 + 新增/调整 14）
- 全量测试：全部通过，0 failures / 0 errors，1 skipped，`FULL_EXIT=0`
- 离线测试（`-m "not integration"`）：通过，`OFFLINE_EXIT=0`
- `compileall`：通过；`git diff --check`：通过（CRLF 提示为 Windows 常规告警）
- 修改文件敏感信息扫描：无命中

## 六、改动文件

- `core/topology_facts.py`
- `core/topology_graph.py`
- `core/topology_impact.py`
- `core/topology_redundancy.py`
- `core/topology_validate.py`
- `tests/test_topology_graph.py`
- `tests/test_topology_relation_trust.py`（新增）

## 七、契约变化与注意

- `direction()` 的返回新增 `relation_codes`/`verified_parents` 等字段，旧字段 `status/reason/roots/components` 保持兼容。
- `roots()` 语义收紧：从"全图无父节点"改为"按分量、从未被声明为 child 的节点"；依赖旧宽松语义的调用方需改用 `relation_status()` 判断。
- 手工构造的 `TopoFacts`（测试/工具）若无预计算校验，`relation_status()` 会按需重算，口径一致。
- CI 在 Linux + 3.14.11 下是否转绿，仍需推送后以新 run 为准。
