# P11-01 实施说明：拓扑正确性与可信度

## 1. 方向模型

```text
facts.parents（唯一方向证据）
        │
        ▼
TopologyGraph.direction()
        ├── known              → 可计算 roots / cut_off
        ├── partial            → 不输出确定性上下游结论
        └── direction_unknown  → 只输出 components / split_components
```

连通分量分析始终独立可用：无方向证据时，`components()`、`path()`、
`articulation_points().split_components` 仍然给出图论事实。

## 2. 证据模型

```text
evidence ──► maximum confidence ──► declared confidence 取较低者
unknown ───► low
mac/manual ► medium
lldp/cdp  ─► high
```

`verified` 只表示设备自报邻居（LLDP/CDP），不与 confidence 混用。

## 3. 时效模型

```text
age_min is None      → freshness=unknown  → confidence <= low
age_min > 24h        → freshness=stale    → confidence <= low
age_min <= 24h       → freshness=fresh    → 再按链路证据/完整性聚合
```

## 4. 归属契约

正常运行模式加载拓扑快照必须同时满足：

```text
meta.session_id != ""
meta.workspace_id != ""
meta.session_id == request.session_id
meta.workspace_id == request.workspace_id
```

v1 快照不进入分析路径；需要兼容时先显式执行 `TopologyRepository.migrate_legacy`。

## 5. 输出字段

影响分析新增：

- `direction_status`
- `components_before`
- `components_after`

单点分析新增：

- `split_components`
- `direction_status`

约束：`direction_status != known` 时，`cut_off` 必须为空。

## 6. 回归重点

- 无父链：删除中间节点后得到两个分量，但不判定上下游。
- 无父环：`roots=[]`、`direction_unknown`、无单点。
- 缺 evidence：`unknown/low/verified=False`。
- 缺时间：`freshness=unknown/confidence=low`。
- 缺 workspace/session：失败关闭，不回落 default。
- 随机图：删点后的分量无重复、无遗漏，同分量节点存在避点路径。
