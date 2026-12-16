# 可清理代码清单（Phase 0，基线 `a2c8708`）

> 只读审计产物。唯一职责：**哪些代码可以清理，每条附调用方 grep 证据与移除条件**。
> 不重复 duplicate 文档内容（同名函数分析在那里）、不写规模统计、不写身份流转。
> 取证：AST 下划线函数 + 全库文本引用计数粗筛 + deprecated/legacy 关键字 grep。粗筛"refs<=defs"仅 2 处（`worker.py:908,911` 是内部槽函数，实为在用）——**本库没有明显的零调用方私有函数**，可清理项主要是"注释声明的兼容层 / 迁移入口 / 已废弃写入方"。

每条七要素：文件:行 / 符号 / 调用关系 / 证据 / 影响 / 建议 / 兼容依赖与移除条件。

## 1. 注释明确声明的兼容层（需查真实调用方后定）

| 文件:行 | 符号 | 证据 | 调用关系（待精查） | 建议 | 移除条件 |
|---|---|---|---|---|---|
| `core/agent.py:149` | `VISION_BRIDGE_PREFIX = VISION_BRIDGE_PREFIX` | 注释"兼容旧引用（实现在 `core/vision.py`）" | 同符号在 `vision.py:195` 有实现；agent 别名为自赋值 | grep `agent.VISION_BRIDGE_PREFIX` 无外部引用则删别名 | 无任何模块从 `agent` 导入该常量 |
| `core/rag.py:412` | `retrieve()` | docstring"本函数保留为兼容接口，需区分降级原因用 `retrieve_ex()`" | 需 grep 调用方 | 有调用方则迁移到 `retrieve_ex()` 后删；无则直接删 | `retrieve(` 全库零调用 |
| `core/ollama_interface.py:37-40` + `rag.py:25` | `TEMPLATE_COLLECTION` | 注释"已废弃写入方…集合名保留仅为兼容旧索引" | 双轨改造后不再写向量库 | 确认无读取方后删常量与集合 | 无代码读取该集合（仅历史 Chroma 数据） |
| `core/llama_start.py:81` | 模块级 `MODEL_PATH` | 注释"兼容旧引用：模块级常量仍保留" | 真实值来自 `model_path()` | grep 外部引用；无则删 | 无外部导入 |
| `core/topology_graph.py:395` | `roots()` 兼容实现 | docstring"保留本方法名与返回结构以兼容调用方；方向证据只取通过真实边校验的…" | 阶段 2 已重写，属**刻意保留的稳定 API**，非遗留 | 保留 | 不适用（活跃 API） |

## 2. 数据迁移入口（保留到迁移完成，非立即删）

| 文件:行 | 符号 | 证据 | 建议 | 移除条件 |
|---|---|---|---|---|
| `core/device_manual.py:760` | `migrate_legacy(session, force)` | 旧 `session/legacy-global/` 副本迁移；CLI 有 `--migrate-legacy` 入口（`:830-838`） | 保留；确认目标环境无 v1 副本后删 CLI 与函数 | legacy-global 目录在部署环境不再出现 |
| `core/device_registry.py:181` | `migrate_legacy_devices()` | 旧无 workspace 维度台账 key 迁移 | 保留 | 所有部署台账 key 已含 `::` 前缀 |
| `core/topology_repository.py:182` | `migrate_legacy()` | v1 裸快照迁移（有测试覆盖） | 保留 | 无 v1 快照 |
| `core/workspace_store.py:42` | `_LEGACY_VERSION=1` | 版本迁移读入分支（`:300-303`） | 保留 | 无 v1 workspaces.json |

## 3. 疑似分叉实验工具（需逐个确认调用方，不擅自删）

- `tools/ensp_lab_index.py` 与 `tools/topo_extract.py`：共享多个同义解析函数，可能是新旧两代实验脚本。判定步骤：`git log --oneline -- <file>` 看活跃度 + grep 是否被 `tools/lab_*.py` 或文档引用。
- `tools/vm_win.py` / `vm_win32.py` / `vm_uia.py` / `vm_img.py`：VM 自动化工具族，`find`/`click`/`run_as_system` 等同名，用途不同（窗口/系统/UIA/镜像），**不建议清理**。

## 4. 明确不可清理（避免误删）

- `run_log.set_session()` / `session_skills.current()`：本轮 Phase 2/1 的处理对象，**由迁移决议决定**，不进"废弃即删"清单。
- `probe_all(check_cancelled=...)`（`device_registry.py:778`）：阶段 1 新增的可选参数，活跃契约。
- `TopoFacts.verified_parents` / `relation_status()`：阶段 2 新增的关系真值来源，活跃 API。
- `FINAL_REPORT_TIMEOUT` / `final_report` 参数（`workflow_engine.py:76-77`）：阶段 1 新增的收尾报告预算，活跃契约。

## 5. 清理执行规则（每次都照此走）

1. Phase 5 逐项做精确 `grep -rn '<symbol>' --include='*.py' core gui mcp_tools tools tests main.py`；
2. 三种结果：① 零调用 → 可删；② 仅兼容调用 → 迁移调用方后删；③ 活跃调用 → 从清单移除，不删；
3. 每项删除随附调用方证据 + 回归测试；
4. 兼容层若暂时不能删，按 §0.6 记"依赖方 + 移除条件"；
5. `dist/` 等资源类清理归 Phase 5 单独授权，不在本清单内。
