# FixPlan6 Phase 3 — 拓扑架构入口统一（P1）阶段报告

- 基线：`40f3087`（Phase 2 提交）
- 范围：`core/{paths,topology_facts,topology_flood,topology_model,topology_impact,topology_redundancy}.py`、
  `mcp_tools/tools/{_bootstrap,discover_topology,get_topology_snapshot,load_discovered_topology,topology_mermaid,topology_summary}.py`、
  `tests/test_topology_entry_unify.py`
- 状态：完成，待独立提交（不推送）

## 一、依赖方向审计结论（决策 1 前置，写入报告）

fixplan6 6.0 预设「SNAPSHOT_PATH 从 flood 导出、model 引用」。审计后**不采用**该预设，理由：

| 审计项 | 结论 | 证据 |
|---|---|---|
| flood 是否 import model | 否 | `topology_flood.py` 仅第 954 行**注释**提及 model，无 import |
| model 是否 import flood | 否 | `topology_model.py` 无 flood 引用 |
| 两者共同上游 | `core.paths.BASE_DIR` | 两模块原本各自 `SNAPSHOT_PATH = BASE_DIR / "data" / "topology_discovered.json"` |
| 常量值 | 完全相同 | 两份字面量一致 |
| 依赖方向 | **平行、互不依赖** | 非单向、非互相依赖 |

**归属决策**：常量归到**已有的** `core/paths.py`（`TOPOLOGY_SNAPSHOT_PATH`），flood/model 从它导入。
- 不新建抽象层（符合 6.1 决策 1）；
- 不引入 model→flood 依赖，无环；
- 两模块保留 `SNAPSHOT_PATH` 模块级别名，CLI（`topology_flood.__main__` 的 help/print）与既有 monkeypatch 继续有效。

## 二、实施内容

### 1. 快照全局常量单一真值源
- `core/paths.py:67` 新增 `TOPOLOGY_SNAPSHOT_PATH`（唯一定义）。
- `topology_flood.py:42-43` / `topology_model.py:16`：改为 `from core.paths import TOPOLOGY_SNAPSHOT_PATH as SNAPSHOT_PATH`，删除两处重复字面量。
- 验证：`flood.SNAPSHOT_PATH is model.SNAPSHOT_PATH is paths.TOPOLOGY_SNAPSHOT_PATH`（测试断言值相等），全库 `^SNAPSHOT_PATH =` 零定义。
- 会话快照路径（`session_snapshot_path`）不受影响，仍按 `session_skills.session_dir(sid)` 隔离。

### 2. MCP 拓扑入口强制显式 session（决策 2：不用模糊 mode 参数）
- `mcp_tools/tools/_bootstrap.py` 新增 `require_session(session, action)`：空白 session 返回可读拒绝文案，正常路径由 client 从冻结 ctx 可信注入（必非空）。
- 5 个拓扑工具在入口调用它：`topology_summary` / `topology_mermaid` / `load_discovered_topology` / `get_topology_snapshot` / `discover_topology`。
- 语义区分保持现状，未强行合并成四个函数、未加 `mode`：
  - **MCP 会话读**：必须显式 session，无 session 明确拒绝，不回退全局；
  - **CLI 全局读**：`python -m core.topology_flood`（`--from-snapshot` 走无参 `load_snapshot()` / `snapshot_age_min()`），显式标注并留测试。
- `discover_topology` 删除无 session 的 `current()` 双写副本分支（审计：生产调用方仅 MCP server 注册，client 注入 session 后该分支无有效调用方）。落盘只写 `session_snapshot_path(session)`；`current()` 残留仅见一处说明注释。

### 3. `_worst()` 统一到信任真值源
- 审计：`topology_impact._worst()` 与 `topology_redundancy._worst()` 语义完全一致（取最低档、空集回落 medium、忽略空串），且各自维护一份 `{"high":3,"medium":2,"low":1}`；`topology_facts` 另有 `_CONFIDENCE_RANK`（low=1/medium=2/high=3），三处 rank 口径相同但分散。
- 统一：`topology_facts.py` 暴露 `worst_confidence(*levels)`，复用 `_CONFIDENCE_RANK`；impact/redundancy 删除本地 `_worst` 与 RANK，改为导入调用。
- 非新建工具层：复用既有信任模块，符合 fixplan6 第 252 行「不得为消除少量重复创建过度抽象」。
- 语义等价验证：单元素未知档返回自身、空集 medium、忽略空串——保留原行为。

## 三、测试矩阵（新增 `tests/test_topology_entry_unify.py`，19 项）

| 验收项 | 覆盖 |
|---|---|
| 常量单一源：flood/model/repository 引用 paths 同一值 | ✓ |
| MCP 无 session 明确拒绝（5 个工具） | ✓（含"不读全局哨兵数据"） |
| CLI 全局路径可读且与常量一致 | ✓ |
| A/B 会话快照读取互不影响 | ✓（flood + MCP 工具两层） |
| 有快照会话不串入全局/他会话数据 | ✓ |
| `_worst` 语义等价 + 单一实现（函数对象是同一个） | ✓ |

## 四、验证结果

- 基线定向（改动前）：74 passed / EXIT=0
- 改动后定向：146 passed / EXIT=0
- 新增专项：19 passed / EXIT=0
- 全量回归：**948 passed / 1 skipped**，EXIT=0
- 非集成回归（CI 口径）：849 tests / 0 failures / 0 errors / 1 skipped
- compileall / git diff --check / 敏感扫描：全 0
- 阶段边界：model 不依赖 flood（无环）；未新建 wrapper/adapter/v2

## 五、未处理 / 边界说明

- `auto_topology.SNAPSHOT_JSON/.MD`（视觉巡检快照）是**不同数据域**，仍从 BASE_DIR 自建路径，不在本阶段 flood 快照常量统一范围。
- `topology_model.load_topology_model` 的 `path = path or SNAPSHOT_PATH` 全局兜底：其调用方是 GUI（`gui/worker.py:779` 传入冻结 session），MCP 路径不经过它；本阶段保留该兜底供 CLI/GUI 无会话场景，未引入新接口。
- 已知既有偶发失败：`workspace_store` 的 2 个 SystemExit 测试（Phase 2 报告已记录，文件本次未改动）。

## 六、下一步

执行方案顺序：Phase 4A（工作流报告收尾，P2）→ 6 → 4B → 5。Phase 4A 需单独授权。
