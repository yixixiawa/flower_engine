# Phase 6b 阶段报告：环境级离线测试（CI network namespace 隔离）

- **阶段**：fixplan6 Phase 6 子项 6b（环境级防护）
- **执行日期**：2026-12-20
- **比较基线 SHA**：`a08df76fde71d7bb4b2416f333521b4eed01b7df`（本次改动前的 HEAD）
- **授权依据**：用户明确指令「先把 6b 环境级离线做出来」；并对「6b 内加自动打标」方案作出选择
- **口径声明**：本报告遵循 `docs/review_protocol.md` §3（S8）与 fixplan6 §0.4（S4）

---

## ① 变更范围报告

| 文件 | 改动内容 | 为什么 |
|---|---|---|
| `tests/conftest.py` | 新增 `pytest_collection_modifyitems` 收集钩子，给所有未打 `integration` 的用例自动打 `offline` | 6b 要求 CI 切 `-m offline`，但全库零用例显式打标；不自动打标会让 CI 跑 0 用例形成假绿 |
| `tools/verify_offline_env.py` | **新增**：用真实 socket 探测外部 IP，验证隔离环境确实不可达 | 防止「隔离未生效却继续跑测试」形成假离线；用 IP 而非域名，避免 DNS 不可用被误判为隔离成功 |
| `.github/workflows/ci.yml` | 增加「校验环境级网络隔离生效」步骤；pytest 步骤改为 `sudo unshare -n`，口径切 `-m offline`；启用 loopback | 内核层切断外部网络，子进程/原生扩展/第三方工具联网同样失败；保留 lo 供 `test_telnet_session` 等本地假设备用例使用 |
| `pytest.ini` | 更新 `offline` 标记说明，写明自动打标来源 | 让标记口径可追溯到 conftest 钩子 |
| `docs/review_protocol.md` §4 | 从「6b 尚未建立」改为「6b 已落地、6a 未做」；统一四类测试命名 | S4 要求命名与防护层级一致 |
| `CONTRIBUTING.md` | 测试命令口径更新，补 6b/6a 边界说明 | 避免开发者把本地非集成回归误称离线测试 |
| `requirements-ci.txt` | 注释更新为「在 unshare -n 里跑 -m offline」 | 与 ci.yml 实际行为一致 |

**边界说明**：本阶段**未**提供 6a 的 socket guard、外部 API client 禁用、代理/Key/Host 环境变量隔离；conftest 钩子只做标记，不提供测试级防护。

---

## ② 增/删/改行数（客观）

**命令原文**：
```bash
git diff --numstat a08df76
wc -l tools/verify_offline_env.py
```

| 文件 | 增 | 删 |
|---|---:|---:|
| `.github/workflows/ci.yml` | 23 | 7 |
| `CONTRIBUTING.md` | 5 | 3 |
| `docs/review_protocol.md` | 12 | 5 |
| `pytest.ini` | 1 | 1 |
| `requirements-ci.txt` | 1 | 1 |
| `tests/conftest.py` | 17 | 0 |
| `tools/verify_offline_env.py`（新增） | 44 | 0 |
| **合计（不含本报告）** | **103** | **17** |

基准为改动前父提交 `a08df76`；未使用「修改后文件总行数」口径。

---

## ③ 增删函数数量（客观）

**命令原文**：
```bash
.venv/Scripts/python.exe -m tools.review_metrics functions --files tools/verify_offline_env.py tests/conftest.py
```

| 类型 | 数量 | 定义清单 |
|---|---:|---|
| 新增 | 3 | `tests/conftest.py:21 pytest_collection_modifyitems`；`tools/verify_offline_env.py:24 _reachable`；`tools/verify_offline_env.py:32 main` |
| 删除 | 0 | — |

口径：AST 统计，含顶层函数、类方法、异步函数、嵌套函数，按定义行去重（见 `tools/review_metrics.py`）。base 版本 `tests/conftest.py` 无 `pytest_collection_modifyitems`。

---

## ④ 新增 Wrapper/Adapter 数量及理由（审查）

**新增 0 个**。

- 收集钩子是 pytest 规定的扩展点，不是业务代码转发层；
- 自检脚本是独立可执行工具，未包装任何旧实现；
- 对照 fixplan6 §0.6 五条硬约束：无 V2/Legacy、无新抽象层、无绕过式转发。

---

## ⑤ 重复逻辑变化（审查）

**结论：持平。**

- 新增的 `PROBES` 外部地址探测只在 `tools/verify_offline_env.py` 出现一次，无既有等价实现；
- 未发现与 6b 之前重复的网络探测逻辑；
- 已有 `tests/test_telnet_session.py` 的 loopback socket 用途不同（本地假设备），非重复。

---

## ⑥ 圈复杂度变化（审查）

**未测。`radon` 未安装**（`.venv/Scripts/python.exe -c "import importlib.util; print(importlib.util.find_spec('radon') is not None)"` → `False`）。

按协议 §3.2，工具不可用时如实标注「未测」，不写 0。新增函数（`pytest_collection_modifyitems`、`_reachable`、`main`）均为单职责短函数，人工判断复杂度风险低，但**无工具数据支撑**。

---

## ⑦ 静态检查结果（客观）

| 命令原文 | 退出码 |
|---|---:|
| `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py` | 0 |
| `git diff --check` | 0 |
| `.venv/Scripts/python.exe -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml',encoding='utf-8'))"` | 0 |

`git diff --check` 有 LF→CRLF 的提示（warning，非错误），退出码 0。

---

## ⑧ 测试与回归结果（客观）

| 类别 | 命令原文 | 结果 |
|---|---|---|
| 定向：集合等价性 | `pytest --collect-only -m offline -q --no-header -p no:warnings` 与同参数 `-m "not integration"` 做 `Compare-Object` | **完全一致**（无差异行） |
| 定向：隔离自检脚本 | `.venv/Scripts/python.exe tools/verify_offline_env.py`（未隔离的本地环境） | EXIT=1，输出 `FAIL: 外部网络可达…1.1.1.1:443, 8.8.8.8:53` — 证明脚本能正确识别「隔离未生效」 |
| 非集成回归 | `pytest -m "not integration" -q --no-header --basetemp=<unique>` | EXIT=0（1 skipped） |
| 完整回归（含 integration） | `pytest -q --no-header -p no:warnings` | EXIT=0（1 skipped） |
| CI YAML 语法 | 见 §⑦ | OK |

**未覆盖**：本地 Windows 无 `unshare -n`，无法在本机复现 CI 的内核层隔离；CI 上的实际隔离生效与 pytest 运行需由 GitHub Actions 首次运行验证。自检脚本已保证「隔离未生效即 CI 红」，不会出现静默假离线。

---

## ⑨ 未解决风险（审查）

| # | 风险 | 等级 | 处置 |
|---|---|---|---|
| 1 | 6a 测试级防护（socket guard / 禁外部 API / 隔离代理与 Key 环境变量）未做；当前靠内核层隔离兜底 | 中 | 单独授权后实施；届时报告须写「两层齐备」 |
| 2 | GitHub Actions `ubuntu-latest` 上 `sudo unshare -n` 尚未实跑；若 runner 限制 namespace，CI 会红 | 中 | 自检步骤会明确报错，不会静默通过；首次 CI 运行后确认 |
| 3 | CI 命令依赖 `iproute2` 的 `ip link set lo up`；ubuntu-latest 默认具备 | 低 | 若缺失，loopback 相关用例会失败并暴露 |
| 4 | pytest 清理临时目录触发本地 safe-delete 批量确认拦截（测试本身 EXIT=0） | 低 | 属本地环境策略，不影响 CI；后续用默认临时目录规避 |

---

## 验收对照（fixplan6 §6 子项 6b）

| 要求 | 状态 | 证据 |
|---|---|---|
| CI job 或独立容器真正限制外部网络 | ✅ | `unshare -n` 独立 network namespace |
| 绕过 Python 层的访问也失败 | ✅ | 内核层隔离；`tools/verify_offline_env.py` 用真实 socket 探测且失败即 CI 红 |
| CI 改用 `-m offline` | ✅ | ci.yml 已切换；自动打标保证集合非空且与 `-m "not integration"` 一致 |
| 只有 6b 落地后才允许称「离线测试」 | ✅ | 6b 已落地；`docs/review_protocol.md` §4 与 `CONTRIBUTING.md` 口径已同步 |
| 6a、6b 分别授权、分别验收 | ✅ | 本次仅 6b；6a 明确列为未做 |

---

## 提交与遗留

- 本阶段仅新增提交，未改写历史；按约定独立 commit，默认不推送。
- 审计文档与阶段最终报告均按 `.gitignore` 白名单入库，`git add` 未使用 `-f`。
- 遗留：6a 测试级防护待授权；CI 首次真实运行待确认。
