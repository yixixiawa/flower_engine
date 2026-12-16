# Phase 10 实施说明：拓扑影响分析与网络变更评估

> 面向维护者：本阶段新增「分析层」，不改变发现逻辑（`topology_flood`）、
> 不影响 GUI 拓扑页签、不动快照存储结构。所有新模块纯标准库、无 Qt、无网络依赖。

## 1. 分层

```
快照 JSON（session/<sid>/topology_discovered.json）
        │  facts_from_data()：解释字段 + 归属校验 + 过期分级
        ▼
core.topology_facts  ── node / edge / vlan / subnet + Observation
        │  TopologyGraph(facts)
        ▼
core.topology_graph  ── 路径 / 分量 / 子图 / 单点 / 依赖
        │
        ├── topology_impact     （设备 / 链路影响，三分结论）
        ├── topology_redundancy （单点 / 备份 / 风险 / 分区）
        ├── topology_change     （五维差异，基线来自 topology_history）
        └── topology_validate   （分析前的可用性校验）
        │
        ▼
mcp_tools/topology_analysis_server + 6 个 tools/<name>.py
```

依赖方向单向向下：图只依赖事实，分析只依赖图与事实，工具只依赖分析。
没有任何模块回头读原始快照（`topology_change.compare` 读原文只为了归档当前版本）。

## 2. 数据模型

| 结构 | 关键字段 | 说明 |
|---|---|---|
| `Observation` | `source / at / confidence / verified` | 每条事实的出处；`verified=True` 表示设备自报（LLDP/CDP），不是推导 |
| node | `id / name / model / role / level / host / port / interfaces / vlans / reachable` | `interfaces` = `{接口: {ip, prefix, state}}`，`prefix` 恒为 `None`（未采集掩码） |
| edge | `a / b / a_if / b_if / evidence / confidence / observation` | 无向；`evidence=lldp/cdp` 为实测，`mac` 为推导 |
| vlan | `{vlan: {device: [接口]}}` | 来自 `display mac-address` 的 VLAN 列（转发面实测） |
| subnet | `{device, iface, ip, prefix=None, label, peers, observation}` | `peers` 来自 `display arp`；`label` 明确写「掩码未知」 |

`TopoFacts.confidence_floor()`：快照 > 24h 返回 `low`，上层整体降级用它。

## 3. 归属校验（`_trust`）

```
read_meta(data)
  ├─ legacy          → SnapshotUntrusted(code=legacy_snapshot)
  ├─ session 不符     → SnapshotUntrusted(code=session_mismatch)
  ├─ workspace 不符   → SnapshotUntrusted(code=workspace_mismatch)
  └─ age > 7 天      → SnapshotUntrusted(code=stale_snapshot)
```

- `load_facts(session)` 只读 `TopologyRepository.flood_path(session)`；
  **文件不存在直接抛 `SnapshotUnavailable`，不回落全局快照**。
- `facts_from_data()` 是纯函数，归档快照（`topology_history`）与在跑快照共用同一条校验路径。

## 4. 校验规则（P10-01）

| 问题码 | 级别 | 触发条件 |
|---|---|---|
| `untrusted_snapshot` / `unavailable_snapshot` | 阻断 | 归属不可验证 / 无快照 / 读不出 |
| `no_nodes` | 阻断 | 快照里没有设备 |
| `duplicate_name` | 提示 | 两个节点同名（影响分析要求用 id） |
| `isolated_node` | 提示 | 度数为 0 |
| `missing_interface` | 提示 | 链路缺端口，无法定位物理接口 |
| `interface_not_observed` | 提示 | 链路端口不在该设备的接口表里 |
| `duplicate_edge` | 提示 | 同一设备对多条链路（可能是聚合） |
| `unreachable_device` | 提示 | 本次探测未连通 |
| `self_loop` / `dangling_edge` | 提示 | 来自事实层剔除记录 |
| `stale_snapshot` | 提示 | > 24 小时 |

## 5. 图算法要点

- `path()`：BFS 最短跳数，`avoid_nodes` / `avoid_edges` 两个约束；
- `edge_disjoint_paths()`：逐条找路并把已用边加入屏蔽集；`independent` 要求两条路不共用中间节点；
- `components(avoid_nodes, avoid_edges)`：链路影响分析用它做「假设这条线断了」的推演；
- `articulation_points()`：逐个移除节点重算分量；**主侧按「含上行根的分量」判定**，
  避免把「被孤立的出口」当成受害者；
- `dependency_chain()`：沿 `parents` 上溯，带 `max_depth` 与 `seen` 环保护。

## 6. 影响分析口径（P10-03）

| 档位 | 来源 | 判据 |
|---|---|---|
| `confirmed` | 设备自报邻居 | `evidence ∈ {lldp, cdp}` 且两端端口非空 |
| `suspected` | 推理 | MAC 推导邻居；移除后与上行根断开；`parents` 直接下级 |
| `unknown` | 数据不足 | 无接口回显（网段/VLAN 不可判断）、无任何链路、目标是唯一上行根 |

- 链路影响先屏蔽该边再算「与上行根连通集合」，差集即被切走；
- 端点自己不计入 `cut_off`，改为 `notes` 的「失去上行」；
- 存在替代路径时把路径写进 `notes`，防止把「有备份的断链」说成全网瘫痪；
- `confidence` 取最低：`min(快照置信, 依据置信)`。

## 7. 变更比较与归档（P10-04）

归档：`session/<sid>/topology_history/<YYYYmmdd-HHMMSS-ffffff>-<指纹前8位>.json`

- 指纹只看 `devices / links / parents / roles`（排序后 sha256），忽略时间戳与说明；
- 与最新归档指纹相同 → 跳过写入（跑十次巡检不留十份）；
- 超过 12 份删最旧；`TopologyRepository.purge_session()` 一并清理整个目录。

比较维度：设备（新增/删除/改名）、链路（新增/删除/端口变化）、端口（新增/删除/IP 变化）、
VLAN（新增/消失/端口变化）、网段（新增/消失）。链路身份 = 设备对（无向），
端口变化单列，避免「换口 = 删一条 + 加一条」。

首次比较只建立基线（`baseline_created=true`，`changed=false`），不是错误。

## 8. Agent 工具

| 工具 | 参数 | 失败行为 |
|---|---|---|
| `validate_topology` | `session` | 返回「拓扑不可分析：…」 |
| `analyze_device_impact` | `device, session, max_hops` | 列出可选设备 / 候选 id |
| `analyze_link_impact` | `a_device, b_device, session` | 列出该端点的邻居 |
| `find_network_path` | `source, target, session, avoid` | 说明无路径/未知设备/未知 avoid |
| `analyze_redundancy` | `session, focus` | 列出候选设备 |
| `compare_topology_snapshots` | `session` | 说明不可用的原因 |

全部只读离线；`session` 由客户端可信覆盖（`McpHub.call_tool` 的强制注入规则）。

## 9. 扩展点

1. **补掩码**：在 `FLOOD_COMMANDS` 增加 `display ip interface <if>` 或 `display current-configuration interface`，
   在 `_parse_interfaces` 里填 `prefix`，`_subnet_entries` 即可输出真实 `cidr`，影响分析随之能给出「同网段」确定结论。
2. **补 VLAN 配置**：`display vlan` 与 MAC 表合并，可区分「配置存在」与「有流量」。
3. **补路由**：新增 `routes` 事实与比较维度，支撑「路由变化」影响。
4. **GUI 入口**：拓扑页签加「影响分析 / 冗余 / 变更」三个按钮，直接调对应 core 函数（无需过 MCP）。
5. **历史浏览**：`topology_history.versions()` 已有列表接口，可做时间线对比（选两份归档 diff，`diff_facts` 已支持任意两份事实）。

## 10. 已知限制

- 只有连通性推理，不含 STP/路由/带宽；结论必须标注为推理结果。
- 掩码与 VLAN 配置未采集，网段与 VLAN 视图是「已观测」的子集。
- 影响分析的「推测」可能包含实际不受影响的设备（有备份路径时），已在 `notes` 中说明。
- 归档保留 12 份、无导出；跨工作区迁移未实现（与配置快照同一遗留项）。
