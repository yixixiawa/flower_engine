# Phase 5 阶段报告（第 2 项：资源移出 Git 执行）

- 基线：`30a3e95`（Phase 5 只读审计）
- 授权：用户逐项决策 D1=移出、D2=直接移出（不先验重建）、D3=转 Phase 6
- 日期：2026-12-20

## 1. 执行内容

| 项 | 决策 | 执行 |
|---|---|---|
| D1 `dist/` 移出 Git | 移出 | `git rm -r --cached -q dist` + `.gitignore` 加 `/dist/` |
| D2 `data/Rag_data/` 移出 Git | 直接移出（不验重建） | `git rm -r --cached -q data/Rag_data` + `.gitignore` 加 `data/Rag_data/` |
| D3 下一步 | 转 Phase 6 | 本阶段提交后转入 |

## 2. 安全性核对（本地文件零删除）

| 检查项 | 移出前 | 移出后 | 结论 |
|---|---|---|---|
| `dist/` 本地文件数 | 1241 | 1241 | 不变 |
| `data/Rag_data/` 本地文件数 | 66 | 66 | 不变 |
| 索引中 `dist/` 文件数 | 1236 | 0 | 已移出 |
| 索引中 `data/Rag_data/` 文件数 | 66 | 0 | 已移出 |
| `dist/NetworkClaw/NetworkClaw.exe` | 存在 | 存在 | 打包产物完好 |

`git rm --cached` 只改 Git 索引、不碰工作区文件；`.gitignore` 先加忽略规则，避免移出后文件变成 untracked 噪音。1302 个文件从索引移除（1236 + 66），与审计数据一致。

## 3. `.gitignore` 改动

- 原注释"打包产物入库，但产物运行时会生成日志与数据，这部分不入库" + `/dist/NetworkClaw/logs` + `/dist/NetworkClaw/data` → 改为整体 `/dist/`（含注释说明本地保留、按需重打包）。
- 新增 `data/Rag_data/` 忽略（含注释：由 `python -m core.rag --rebuild` 重建，Phase 5 决策移出）。

## 4. 证据边界（如实标注）

- **未实测重建**：用户选择"直接移出、不先验重建"。本地 Chroma 库文件保留，当前功能不受影响；但"干净 clone 后 `python -m core.rag --rebuild` 能否完整重建知识集合"**未经实测验证**，本报告不宣称已验证。建议后续在干净环境补一次重建校验。
- 未执行 D4（两个零调用常量删除，收益极小）、D5（CI Artifacts 评估，可选不阻塞）——按方案逐项授权原则，未授权不擅动。
- 未推送任何提交。

## 5. 交付

- 独立 commit，不推送（本地领先远端 6：Phase 1/2/3/4A/5审计/5清理）。
- 无业务代码改动、无测试改动；仅 `.gitignore` + 索引移除 + 本报告。
- 下一步：Phase 6（长期代码质量控制），需单独授权。
