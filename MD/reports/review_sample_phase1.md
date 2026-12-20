# 审查指标试跑报告样例（Phase 1 变更）

> 本协议试跑样例，用已完成的真实变更 Phase 1 验证 `docs/review_protocol.md` 的 9 项口径可执行。
> 协议版本：fixplan6 Phase 6。试跑日期：2026-12-20。

## 报告头（S8 强制声明）

- **比较基线（base SHA）**：`efac36a5da67de53aa6e681038a90316386f246f`（Phase 1 父提交）
- **变更端点（head SHA）**：`b8995f522f04216c6f4981e5a41d75923909230b`（Phase 1 提交）
- **比较范围**：`efac36a..b8995f5`
- **客观指标命令原文**（均可重复执行）：
  - ② `git diff --numstat efac36a..b8995f5`
  - ③ `.venv/Scripts/python.exe -m tools.review_metrics functions efac36a..b8995f5` + AST 双版对比脚本（见下方 ③ 说明）
  - ⑦ `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py`；`git diff --check`
  - ⑧ 测试命令取自 `MD/reports/phase_1_session_identity.md` 的历史实测记录（见 ⑧ 说明）
- **审查指标**：④/⑤/⑥/⑨ 为证据 + 人工结论，非工具自动判定。

---

## ① 变更范围报告（审查）

15 个文件：`A` 新增 2（阶段报告 + 全链路身份测试），`M` 修改 13。
- **生产代码 6**：`core/agent.py`（内置检索透传冻结 sid）、`core/data_report.py`（collect 显式 current_session）、`core/device_manual.py`（唯一 `_resolve_session` 入口）、`core/rag.py`（`_run_log_digests` 必填 session_id）、`core/session_skills.py`（展示层注释）、`mcp_tools/tools/*`（5 个工具接冻结 session）。
- **测试 5**：新增 `test_session_identity_flow.py`，适配 `test_agent_loop.py`/`test_rag.py`/`test_session_skills.py`。
- **文档 1**：`MD/reports/phase_1_session_identity.md`。

## ② 增/删/改行数（客观）

命令：`git diff --numstat efac36a..b8995f5`
结果：**15 文件，+563 / -45**。
逐文件明细见 Phase 1 阶段报告。注意口径为 `--numstat` 的增/删行数，**非**修改后文件总行数。

## ③ 增删函数数量（客观）

命令：AST 双版对比（base `git show efac36a:<file>` vs head 工作区文件），口径含嵌套/异步/类方法、按定义行去重、按限定名比对。固定工具 `tools.review_metrics.functions` 提供单版统计，双版对比脚本为本次试跑所写（口径与工具一致）。

结果：**净新增 25 个函数定义**
- 生产代码 +1：`core/device_manual.py:74 _resolve_session`
- 测试 +23：`tests/test_session_identity_flow.py` 的 8 个测试函数 + 14 个内部 helper/嵌套 fake + 1 个 lambda；`tests/test_session_skills.py` 重命名 1（`test_use_session_syncs_run_log` → `test_use_session_no_longer_touches_run_log`，计 +1/-1）
- 删除函数：1（上述重命名旧名）

## ④ 新增 Wrapper/Adapter 数量及理由（审查）

**新增 0 个**。
- 证据：`_resolve_session` 是 `device_manual.py` 内部对既有 `session_skills` 解析的**收敛入口**（把原 4 处分散的 `session or current()` 合并为 1 处），不是转发层/Wrapper；无 `Adapter`/`V2`/`Legacy` 命名新增。
- 人工结论：符合 §0.6「不为兼容新增转发层」，无理由需辩护的 Wrapper。

## ⑤ 重复逻辑变化（审查）

**消除 1 处、新增 0 处**。
- 证据：`core/device_manual.py` 原先 4 处分散的 `session or ss.current()` 解析 → 收敛到 `_resolve_session` 单一入口（grep 改动前后对比，见 Phase 1 报告第 47 行）。
- 人工结论：重复逻辑减少；未引入新的同义实现。

## ⑥ 圈复杂度变化（审查）

**未测（如实标注，不写 0）**。
- 原因：固定工具 `radon cc` 在 `.venv` 中未安装（`python -m radon` 不可用）。
- 证据：命令 `.venv/Scripts/python.exe -m radon --version` 退出非 0，报告"radon NOT installed"。
- 人工结论：按协议 §3.2，工具不可用时如实标注"未测"，**不得**写"复杂度 0 变化"冒充客观结论。待安装 radon 后可补测新增函数 `_resolve_session` 的 cc 值。

## ⑦ 静态检查结果（客观）

命令与退出码：
- `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py` → exit 0
- `git diff --check` → exit 0

（试跑日在当前工作区执行，口径与协议固定命令一致；Phase 1 提交当时亦记录 compileall exit 0。）

## ⑧ 测试与回归结果（客观）

数据源：`MD/reports/phase_1_session_identity.md` 第 85-88 行历史实测（Phase 1 提交当时记录，非本次重跑；重跑需检出 base 版本，会动工作区，故引用历史记录并注明）：

| 口径 | 命令 | 结果 |
|---|---|---|
| 定向 | `pytest tests/test_session_identity_flow.py ...` | 8 passed，EXIT=0 |
| 完整回归 | `pytest -q --no-header --basetemp=<unique>` | 918 passed / 1 skipped，EXIT=0 |
| 非集成回归（**非**"离线测试"） | `pytest -m "not integration" --junitxml ...` | tests=819 / failures=0 / errors=0 / skipped=1，EXIT=0 |
| 基线（改动前定向） | 5 个相关测试文件 | 137 passed / 1 skipped |

命名说明：按 S4，上表"非集成回归"**不得**简称"离线测试"（6b 环境级隔离未建）。

## ⑨ 未解决风险（审查）

| 风险 | 等级 | 说明 |
|---|---|---|
| 圈复杂度未测 | 低 | radon 未安装，⑥ 无法出数；新增函数仅 1 个且逻辑简单，人工判断风险低，但按协议如实登记 |
| 测试结果为历史记录 | 低 | ⑧ 引用 Phase 1 提交当时的实测，未重跑 base（避免动工作区）；口径与命令原文完整保留，可复核 |
| 既有偶发失败 | 中 | `workspace_store` 2 个 SystemExit 测试在 CI 全跑偶发失败（Phase 2 已记录，与 Phase 1 无关），本样例不掩盖 |

---

**结论**：本试跑样例符合 S8 强制要求（声明 base SHA + 客观指标命令原文 + 审查指标证据）；⑥ 因工具缺失如实标注"未测"，未伪装成工具判定。
