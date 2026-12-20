# Phase 5 阶段报告（第 1 项：只读资源审计）

- 基线：`939d250`（Phase 4A）
- 授权状态：**仅执行第 1 项只读审计**；第 2/3/4/5 项均为待决策项，未执行任何删除或 `git rm`
- 日期：2026-12-20
- 执行顺序说明：方案定序为 `4A → 6 → 4B → 5（最后）`，本次按用户明确授权提前执行 Phase 5 的只读审计部分

## 1. 仓库资源明细（实测，非记忆）

| 类别 | tracked 文件数 | 工作区体积 | 性质判定 |
|---|---|---|---|
| `dist/`（打包产物） | **1236** | **270 MB** | 可重建（PyInstaller onedir 产物） |
| `data/Rag_data/`（Chroma 库） | 66（60 bin + 5 pickle + 1 sqlite3） | **50 MB** | 可重建（向量库 + 集合，`python -m core.rag --rebuild` 重建知识集合） |
| `knowledge/`（实验文档/规则） | 179 | 1.2 MB | **原始资料**（`ensp_lab_index.py` 生成但为 RAG 数据源，不可删） |
| 全库 tracked 合计 | 2091 | — | — |

按顶层目录 tracked 文件数：`dist` 1236、`data` 327、`knowledge` 179、`tests` 70、`tools` 69、`core` 62、`mcp_tools` 50、`docs` 35、`MD` 26、`gui` 12，其余为根目录散文件。

## 2. 三类标注

- **可重建**：`dist/`（270MB，重打包可得）、`data/Rag_data/`（50MB，向量库可重建，old 集合 `TEMPLATE_COLLECTION` 无读取方）。
- **原始资料**（不删）：`knowledge/`（179 文件，RAG 的 rule 级数据源，测试断言非空）、`tools/ensp_lab_index.py`（实验文档生成权威工具，README/docs/CHANGELOG 多处引用）。
- **运行数据**（已在 `.gitignore` 正确覆盖，未入库）：`logs/`、`data/sessions.json`、`data/workspaces.json`、`data/run_logs/`、`data/config_snapshots/`、`data/workflow_reports/`、`session/`、`data/pasted_images/` 等。

## 3. `.gitignore` 现状核对

- 运行期数据覆盖**正确**（见上）。
- `dist/` **未整体忽略**：注释写"打包产物入库"，仅忽略 `dist/NetworkClaw/logs` 与 `dist/NetworkClaw/data`。工作记忆记载"dist 已 gitignore"与实测冲突——**以实测为准**。
- 与 Phase 0 报告一致，需用户决策是否纠正。

## 4. 历史代码清理候选（精确 grep 核验，本轮不删）

复用 `docs/audit/deprecated_code_inventory.md`，逐条精确核验调用方：

| 候选 | 证据 | 判定 |
|---|---|---|
| `core/agent.py:149` `VISION_BRIDGE_PREFIX` 自赋值别名 | 仅 `agent.py:29` 导入 + `:149` 自赋值；无外部从 agent 导入该常量 | **可删**（零外部调用），但收益极小（1 行） |
| `core/rag.py:412` `retrieve()` | `tests/test_rag.py:198` 仍断言 `rag.retrieve("x") == []` | **不可删**（测试依赖的兼容契约） |
| `core/ollama_interface.py:40` `TEMPLATE_COLLECTION` | 仅常量声明 + 注释，无读取方 | **可删**（零读取），收益极小（1 行 + Chroma 残留集合） |
| `core/llama_start.py:82` `MODEL_PATH` | `llama_start.py:323` 内部打印仍用 | **不可删**（活跃） |
| `tools/ensp_lab_index.py` | README/docs/CHANGELOG/rag/kb_consistency 多处引用 | **不可删**（活跃权威工具） |

**结论**：满足"零调用方 + 有替代 + 有回归测试"三项齐备的仅 2 项，且都是删 1 行常量、收益极小；无成规模的历史代码可安全清理。Phase 0 审计也确认"本库无明显零调用方私有函数"。

## 5. 待用户逐项决策（本轮未执行）

| 项 | 决策内容 | 影响 | 建议 |
|---|---|---|---|
| **D1 `dist/` 移出 Git** | 是否 `git rm -r --cached dist` + 明确 `.gitignore` | 仓库减 1236 文件 / 270MB；**不删本地文件** | 建议移出（打包产物可由 CI Release/Artifacts 承载），但需你明确授权 |
| **D2 `data/Rag_data/` 移出 Git** | 是否 `git rm -r --cached data/Rag_data` + 忽略 | 仓库减 66 文件 / 50MB；重建依赖 Chroma 可用性 | 建议移出，但需确认重建链路（见 D3） |
| **D3 Rag_data 重建验证** | 是否实测 `python -m core.rag --rebuild` 能重建知识集合 | 决定 D2 安全性 | 删除前先实测重建，避免功能丢失 |
| **D4 历史代码清理** | 是否删候选1/候选3 两个常量 | 各删 1 行，收益极小 | 可一并删，也可保留（无规模收益） |
| **D5 打包产物替代** | 是否评估 GitHub Releases / CI Artifacts | 可选，不阻塞 | 暂不处理 |

## 6. 本轮交付与边界

- 仅产出本只读审计报告，**未执行任何 `git rm`、文件删除、`.gitignore` 修改**。
- 无业务代码改动，无测试改动。
- 报告随本阶段 commit 入库（§0.7）；独立 commit，不推送。
- 下一步：等用户逐项决策 D1~D5 后再执行对应清理；或按执行顺序转 Phase 6。
