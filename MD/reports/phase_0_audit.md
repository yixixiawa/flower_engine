# Phase 0 阶段报告：工程基线与全局状态审计

- 基线：HEAD `a2c8708`，工作区干净，本地 ahead 4（远端 `f4195f3`）
- Python：`.venv` 3.14.11
- 日期：2026-12-16
- 性质：只读审计 + 文档入库出口，不改业务代码

## 一、完成内容

### 1. 五份审计文档（重做/新建，职责单一）

| 文档 | 改动 | 唯一职责 |
|---|---|---|
| `docs/audit/global_state_inventory.md` | 覆盖更新（旧基线 `d1907a3` → `a2c8708`） | 全局状态在哪里 |
| `docs/audit/session_call_chain.md` | 新建 | 请求身份如何流转 |
| `docs/audit/duplicate_logic_inventory.md` | 新建 | 哪些逻辑重复 |
| `docs/audit/deprecated_code_inventory.md` | 新建 | 哪些代码可清理（附调用方证据） |
| `docs/audit/refactor_baseline.md` | 新建 | 工程规模与质量基线 |

每条发现含七要素（文件:行 / 函数 / 调用关系 / 证据 / 影响 / 建议 / 兼容依赖），五份文档无交叉复制。

### 2. 关键审计发现（供后续 Phase 使用）

- **身份载体已齐备**：`RequestContext` frozen 字段全、`EventScope`/`GuiEvent` 已带 request_id/session_id/workspace_id。
- **GUI 信号旧结论作废**：旧审计"18 裸信号缺 sid"已重构为 `sig_log/sig_state/sig_event` 三信号 + GuiEvent 信封。
- **workspace_store 旧结论作废**：已修为 `_PROCESS_LOCK` + 原子写 + `WorkspaceStorageError`。
- **Phase 1 残留 8 处隐式 current() 回退**（rag/data_report/device_manual/agent + 4 MCP 展示层）。
- **Phase 2 核心**：`run_log.py:39-41` `_session/_dir/_seq` 全局，无 request/session 参数；`seq` 无生产消费者。
- **重复逻辑**：`_worst`×2、`_norm`×2、`_read_json`×3 等同义重复已登记。
- **规模基线**：生产代码 124 文件/29,321 行/1,164 函数；复杂度热点（AST 近似）47 个 ≥20。
- **资源**：`dist/` tracked 1236 文件/270MB（Phase 5 单独授权）。

### 3. 文档入库出口（S3/S7）

- `.gitignore` 收敛：`docs`、`MD` 整目录忽略 → `docs/*` + `!docs/*.md` + `!docs/audit/` + `!docs/implementation/` + `MD/*` + `!MD/shchedule/` + `!MD/reports/`（逐级放行父目录，**未用 `git add -f`**）。
- 经两次用户授权确认：本次入库范围 = 5 审计文档（+ 4 旧审计）+ 9 fixplan/执行方案 + 13 docs 正式文档；历史阶段报告（MD/reports、docs/implementation）保持未跟踪。
- S7 门槛满足：审计文档与方案已入库，非"报告生成但 commit 缺失"。

## 二、验证

- 全量回归：`pytest -q --no-header --basetemp=.pytest_p0_baseline_20261216` → **897 passed / 1 skipped，EXIT=0**（收集 898 用例 / 65 文件）
- 新写文档无 trailing whitespace；敏感信息扫描无命中
- 历史 fixplan 的 trailing whitespace 为其原有 Markdown 双空格换行格式，未改动

## 三、提交

- 提交内容：`.gitignore` + 5 审计文档 + 4 旧审计 + 9 fixplan/方案 + 13 正式文档 = 32 文件（含 .gitignore）
- 不推送

## 四、遗留（供后续 Phase）

- `MD/reports/`、`docs/implementation/` 下 40+ 历史阶段报告仍未跟踪（本次授权范围外）；若需追溯，后续单独授权入库。
- Phase 6 建立离线测试机制时补齐"非集成回归"基线（本轮未重跑，不能沿用规划期 129 项）。
- radon 未安装，复杂度口径固定为 AST 近似，已写入 refactor_baseline.md 供 S8 对照。

## 五、下一阶段

Phase 1（Session 身份传递完整化）：按 S5 阶段边界，7 类清单只改 Phase 1 责任项，`set_session()` 与快照配置只识别登记、留 Phase 2/3。需单独授权。
