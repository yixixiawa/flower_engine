# Phase 4 阶段报告：TopologyRepository 统一

- 日期：2026-12-11
- 依据：`MD/shchedule/fixplan1.md` §Phase 4
- 提交：`f105ba2 refactor(topology): add TopologyRepository as unified snapshot entry`
- 前置提交：`a56cbcb`（拓扑注入 session 化）、`a35b451`（6 个拓扑 MCP 工具 session 化）

## 1. 目标与验收条件

将所有拓扑数据统一到 Workspace / Session 作用域。验收条件：**所有拓扑数据入口统一经过
TopologyRepository，核心业务模块不得绕过 Repository 直接读取全局快照**。

## 2. 改动清单

| 文件 | 改动 |
|---|---|
| `core/topology_repository.py`（新增，+340 行） | 统一门面：作用域解析、load/save（泛洪+视觉）、注入上下文、一致性检查、v1 迁移、删会话清理、删工作区归属更新；定义 v2 元数据契约 |
| `core/agent.py` | 两处拓扑注入（视觉巡检 + 实测泛洪）改为走 `TopologyRepository.flood_context/vision_context` |
| `core/rag.py` | `ask()` 加 `session` 参数；视觉拓扑注入走 Repository |
| `core/device_manual.py` | `topology_for_device(name, session)` 走 Repository 按会话读快照 |
| `core/topology_flood.py` | `save_snapshot` 写盘注入 `_meta`（延迟 import 避免环） |
| `core/auto_topology.py` | `_save_snapshot` 写盘注入 `_meta` |
| `gui/worker.py` | `_auto_vision` 接收 session 并透传 `auto_inspect` |
| `gui/main_window.py` | 手动 `/topology` 带当前 sid；删会话清理快照；删工作区前捕获 sids 并做归属更新 |
| `mcp_tools/tools/create_device_manual.py` | Wiki 化时 `topology_for_device` 透传 session |
| `NetworkClaw.spec` | 新增 `core.topology_repository` hiddenimports |
| `tests/test_topology_repository.py` | 新增 11 个收口测试（元数据/迁移/一致性/清理/归属/收口点） |

## 3. 核心设计

### 3.1 元数据契约（v2）

每份快照（泛洪 `topology_discovered.json`、视觉 `topology_snapshot.json`）写入 `_meta`：

```json
{
  "version": 2,
  "workspace_id": "default",
  "session_id": "sess-xxx",
  "updated_at": "2026-12-11 00:00:00",
  "kind": "flood"
}
```

- v1 裸快照（无 `_meta`）由 `read_meta()` 识别为 `legacy=True`，`migrate_legacy()` 原地补全元数据且不丢数据，幂等。
- 元数据注入放在**底层写盘函数**（`topology_flood.save_snapshot` / `auto_topology._save_snapshot`），保证任何写路径（Repository / MCP 工具 / CLI 直接调用）都带 `_meta`，不依赖调用方记得传参。

### 3.2 统一入口

`TopologyRepository` 提供：

- `load_flood / save_flood / load_vision / save_vision`：读写委托现有模块，保持物理路径 `session/<sid>/` 不变（fixplan 明示可按现有设计调整存储结构）。
- `flood_context / vision_context`：agent / rag 的提示词注入统一入口。
- `check_consistency(session, workspace_id)`：比对 `_meta.session_id` 与路径 sid、`_meta.workspace_id` 与反查结果、版本是否 v1，返回 `{ok, issues, checked}`。
- `migrate_legacy`：v1 → v2。
- `purge_session(sid)`：删会话时删除其泛洪 + 视觉两份快照。
- `reassign_workspace(old, new, sids)`：删工作区后的归属更新。

### 3.3 关键取舍

- **物理存储不迁移**：项目既有约定「工作区只是逻辑分组，不改 `session/<sid>/` 物理布局」。Repository 是逻辑统一入口 + 数据契约层，底层执行委托给现有模块，避免大规模文件搬迁破坏现有路径契约与测试。
- **workspace 作用域**：`workspace_id` 由 `device_registry.workspace_for_session()` 反查（显式 workspace 优先），不改物理路径；仅用于元数据与一致性校验。
- **删工作区数据保留策略**：会话退回默认组、快照物理路径不变、内容不删，只更新 `_meta.workspace_id`（`reassign_workspace`）。sid 由调用方在 `delete()` **之前**从 Workspace 对象捕获——删除后台账查不到旧工作区，`sids` 显式传入是关键。
- **删会话**：`_purge_topology` 清理两份快照；清理失败只记录不阻断删除。`prune_empty`（退出清空会话）沿用「不删运行期产物」既有约定，不动快照。

## 4. 审查中发现并修掉的实际 bug

1. **monkeypatch 契约破坏**：`topology_for_device` 改走 Repository 后，Repository 无条件传 `session=` 关键字，而单测 monkeypatch 的是 `load_snapshot(path=)`，TypeError 被 `except` 吞掉导致注入静默消失。修复：`load_flood/load_vision` 在无 session 时不传该关键字，保持旧契约。
2. **删工作区时序错误**：最初 `reassign_workspace` 从台账反查 sid，但 GUI 在 `delete()` 后旧工作区已移除，会查不到归属。修复：`reassign_workspace` 支持显式 `sids` 参数，GUI 在删除前捕获 `ws.sessions` 传入。
3. **flood_context 的 age 路径错配**：原实现无条件传 `session=`；改为有 sid 才传、无 sid 走旧签名，与 load 路径一致。

## 5. 验证结果

- Phase 4 收口测试：**25 passed**（test_topology_repository.py 累计）
- 定向回归（agent / RAG / 设备手册 / MCP）：**107 passed, 1 skipped**
- 全量回归：**572 passed, 1 skipped**（唯一 `--basetemp`，EXIT=0）
- `compileall`、`git diff --check`、密钥明文扫描：均通过
- 文档同步：`docs/Invoke_MAP.md`（gitignored，本地留存）

## 6. 遗留 / 边界

- 全局快照文件 `data/topology_discovered.json`（无 session 的 CLI 路径）仍保留，作为「无 session 回落」兼容；这是有意设计，不是绕过 Repository——已有 session 的入口全部走 Repository。
- `check_consistency` 目前是显式 API，尚未接入定时任务/启动自检；如需自动巡检孤儿快照可后续接入。
- `reassign_workspace` 只更新已有快照的元数据，不删除任何文件；孤儿快照（sid 已不存在）的清理未做自动回收。

## 7. Phase 4 验收结论

| fixplan 任务 | 状态 |
|---|---|
| 梳理全部拓扑读/写入口、全局快照文件、全局设备过滤 | 完成（前序步骤） |
| 建立 TopologyRepository / 统一读写/发现/MCP 入口 | 完成 |
| 快照加 Workspace ID / Session ID / 版本 / 更新时间 | 完成（v2 `_meta`） |
| 防止跨会话读错快照 | 完成（session 作用域 + 可信注入） |
| 旧版快照迁移 | 完成（`migrate_legacy`） |
| 拓扑一致性检查 | 完成（`check_consistency`） |
| 两 Workspace 同名设备 / 两 Session 不同拓扑 / 更新不污染 / 识图归属 / MCP 读取 | 完成（测试覆盖） |
| 删除 Session 清理快照 / 删除 Workspace 保留策略 | 完成 |

**Phase 4 验收通过**。fixplan1 的 Phase 1–4 已全部完成，按规则在此停下等待下一阶段授权。
