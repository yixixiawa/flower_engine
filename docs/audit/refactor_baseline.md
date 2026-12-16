# 工程规模与质量基线（Phase 0，基线 `a2c8708`）

> 只读审计产物，2026-12-16。唯一职责：**规模与质量基线（行数 / 函数数 / 复杂度热点 / 资源清单 / 测试基线）**。
> 不写具体问题诊断（那是其他四份文档的事）。
> 基线：HEAD `a2c8708`，工作区干净，本地 ahead 4（远端 `f4195f3`），Python `.venv` 3.14.11。
> 口径（S8）：函数数 = AST `FunctionDef`+`AsyncFunctionDef`（含嵌套/方法）；行数 = 文件物理行；复杂度 = **AST 近似圈复杂度**（1 + if/for/while/except/with/assert/ifexp/boolop/comprehension），非 radon（本环境未安装 radon，口径固定为此 AST 近似，后续沿用）。

## 1. 源码规模

| 域 | 文件数 | 行数 | 函数定义 | 类定义 |
|---|---:|---:|---:|---:|
| `core/` | 62 | 19,804 | 813 | 79 |
| `gui/` | 12 | 6,736 | 292 | 25 |
| `mcp_tools/` | 50 | 2,781 | 59 | 1 |
| `tests/` | 66 | 12,840 | 1,055 | 41 |
| `tools/`（实验工具） | 71 | 10,864 | 312 | 6 |
| `main.py` / `launcher.py` | 2 | 837 | — | — |

生产代码（core+gui+mcp_tools）= 124 文件 / 29,321 行 / 1,164 函数定义；测试 66 文件 / 12,840 行 / 1,055 函数定义。

- 单文件最大：`gui/main_window.py` 2,793 行（Phase 4B 的观察信号，非拆分理由）；`core/workflow_engine.py` ~600 行；`core/topology_flood.py` ~1087 行。
- 测试/生产代码行数比 ≈ 0.44（12,840 / 29,321）。

## 2. 圈复杂度热点（AST 近似，≥20 共 47 个，列前 20）

| 近似 CC | 位置 | 函数 |
|---:|---|---|
| 64 | `core/workflow_engine.py:309` | `_run_step` |
| 61 | `core/topology_model.py:141` | `load_topology_model` |
| 55 | `core/topology_facts.py:340` | `facts_from_data` |
| 54 | `core/workflow_report.py:291` | `render_markdown` |
| 51 | `core/parallel.py:141` | `run_multimodal_parallel` |
| 50 | `core/agent.py:383` | `run_agent` |
| 43 | `core/topology_graph.py:211` | `relation_status` |
| 41 | `core/workflow_engine.py:183` | `run` |
| 41 | `core/topology_validate.py:28` | `validate` |
| 40 | `core/model_router.py:179` | `decide` |
| 39 | `core/llm_client.py:352` | `_stream_once` |
| 37 | `core/topology_flood.py:676` | `_assign_levels` |
| 37 | `core/topology_flood.py:578` | `build_topology` |
| 37 | `core/topology_change.py:25` | `diff_facts` |
| 36 | `core/topology_redundancy.py:89` | `analyze` |
| 35 | `gui/main_window.py:2523` | `_run_command` |
| 34 | `gui/worker.py:479` | `_ask` |
| 33 | `core/topology_impact.py:248` | `link_impact` |
| 32 | `core/topology_impact.py:109` | `device_impact` |
| 31 | `core/user_config.py:73` | `_normalize` |

说明：这是"复杂度基线快照"，不是重构清单。Phase 4B 选功能域时以此为参考，不为降 CC 而重构。

## 3. Git 资源清单（`git ls-files`）

| 目录 | tracked 文件数 | 磁盘体积 | 备注 |
|---|---:|---:|---|
| `dist/` | **1,236** | **270 MB** | 打包产物，仍入库（与工作记忆"已 gitignore"冲突，Phase 5 需用户决策） |
| `data/` | 327 | 68 MB | 含 `.cfg/.bin/.efz/.pickle` 等运行与示例数据；部分应可重建 |
| `knowledge/` | 179 | 1.2 MB | 原始知识库与规则，保留 |
| `docs/` | 0 | — | 整目录被 `.gitignore:83` 忽略（含 docs/audit/ 本报告） |
| `MD/` | 0 | — | 整目录被 `.gitignore:85` 忽略（含 fixplan 与执行方案） |

## 4. 测试基线（口径按执行方案 §0.4）

- 收集：`pytest --collect-only -q` 逐文件求和 = **898 用例 / 65 测试文件**。
- 完整回归：`.venv/Scripts/python.exe -m pytest -q --no-header --basetemp=.pytest_p0_baseline_20261216` → **897 passed / 1 skipped，EXIT=0**（CPython 3.14.11）。
- 非集成回归（CI 口径）：`-m "not integration"`，**本轮未重跑**（早前 129 passed / 1 skipped 是 fixplan6 规划期的定向集合，不等于非集成全量，不能作为该口径基线）——列为基线缺口，Phase 6 建立离线机制时补齐。
- 离线测试：**机制未建立**（`pytest.ini:8` 有 `offline` 标记但 CI 未用，`conftest.py:21` 无网络屏蔽）——Phase 6 子项 6a/6b 建立。
- 固定 basetemp 禁止复用；每次唯一路径。

## 5. 质量基线结论（供后续 Phase 对照）

| 指标 | 本次基线 | 统计命令/口径 |
|---|---|---|
| 生产代码行数 | 29,321（core+gui+mcp_tools） | AST/物理行脚本，见 §1 |
| 生产函数定义 | 1,164 | AST FunctionDef/Async |
| 复杂度热点（≥20） | 47 个 | AST 近似 CC（非 radon），见 §2 |
| 完整回归 | 897 passed / 1 skipped | 见 §4 命令 |
| tracked 打包产物 | 1,236 文件 / 270 MB | `git ls-files dist` + `du -sh dist` |
| 入库审计/规划文档 | 0 | `git ls-files docs MD` = 0（Phase 0 入库出口待授权） |

**比较基线声明**：所有后续质量报告须声明 base SHA `a2c8708` 或更新后的 SHA，并使用本节固定口径（S8）。
