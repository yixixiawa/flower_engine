# 阶段 0 报告：Python 版本基线统一到 3.14.11

> 依据：`MD/shchedule/fixplan5_execution_plan.md` 阶段 0
> 基线：本地 HEAD `dda7505`，远端 `main` `f4195f3`（本地领先 1，未推送）
> 日期：2026-12-14

## 一、残留排查结果

系统 `python` 命令仍指向 WorkBuddy 自带的 3.13.14，但本机 `D:\python\python.exe` 与项目 `.venv`
均为 3.14.11。所有测试与打包均走 `.venv/Scripts/python.exe`，不受系统命令影响。

确认需要修改的残留共 7 处配置/文档，另新建 1 个依赖锁定文件：

| 位置 | 修改前 | 修改后 |
|---|---|---|
| `.python-version` | `3.14` | `3.14.11` |
| `.github/workflows/ci.yml` | matrix 3.12 / 3.13 | 单版本 3.14.11 + 版本断言 |
| `.github/workflows/ci.yml` | 散装依赖安装命令 | `pip install -r requirements-ci.txt` |
| `.github/workflows/ci.yml` | `cache: pip` | 增加 `cache-dependency-path: requirements-ci.txt` |
| `README.md:180` | 运行时版本（3.14） | 3.14.11 |
| `README.md:764` | CI 3.12/3.13 矩阵 | 3.14.11 单版本 |
| `README.md:183` | 不存在的 requirements-dev.txt | requirements-ci.txt（版本锁定） |
| `CHANGELOG.md` | 无迁移记录 | Unreleased/Changed 追加迁移说明 |
| `CONTRIBUTING.md` | 未声明版本 | 增加 3.14.11 与 .venv 前置要求 |
| `build_exe.ps1` | 无版本断言 | 增加 .venv 解释器版本前置断言 |

明确不修改（非版本声明）：`core/device_conn.py` 与 `core/stream_proxy.py` 的 3.13+ 技术注释；
`requirements.txt` 中的包版本（3.12.3/3.14.3 等）；`dist/` 打包产物；`tools/lab_*.py` 的 IP 地址。

## 二、CI 既有失败证据

GitHub Actions run `49196384157`（head `f4195f3`，最近一次）两个 job 均失败：

- `test (3.13)`：失败步骤“运行离线单元测试”，耗时约 20 秒；前置步骤全绿。
- `test (3.12)`：失败步骤“运行离线单元测试”，耗时约 18 秒；前置步骤全绿。
- job 页面仅显示 “1 error and 1 warning”，API 下载日志返回 403（无 admin 权限）。

结论：既有失败的具体用例**原因未知**。本阶段不声称已修复该失败，只完成版本与依赖基线的固化；
CI 是否转绿须在推送后以新 run 的最终 conclusion 为准。

## 三、验证结果

在 3.14.11 虚拟环境下：

| 检查项 | 结果 |
|---|---|
| `.venv/Scripts/python.exe --version` | 3.14.11 |
| CI YAML 解析、单版本与缓存键断言 | 通过 |
| requirements-ci.txt 10 个依赖均为精确版本 | 通过 |
| `pytest -m "not integration"` | 通过，`EXIT=0`，1 skipped |
| `pytest`（全量） | 通过，`EXIT=0`，1 skipped |
| `compileall core gui mcp_tools tests` | 通过，`EXIT=0` |
| `git diff --check` | 通过 |
| build_exe.ps1 UTF-8 BOM | 保留 |

ChromeDB/OpenTelemetry 的 `asyncio.iscoroutinefunction` 弃用警告不是失败项。

说明：pytest 默认临时目录累计 1154 个文件，清理时触发批量删除保护导致退出码 1；
改用全新 `--basetemp` 目录后取得干净的 `EXIT=0`，测试结论不变。

## 四、限制与未解决项

1. `setup-python@v5` 能否安装 3.14.11、以及 chromadb 1.5.9 等依赖在 Linux 上能否解析，
   必须在 CI 实跑一次才能确认，本地 Windows 验证不能替代。
2. CI 既有失败原因未提供日志，无法判断是否与 Python 版本相关；若推送后 CI 仍失败，
   需取得日志再定位，不得为了变绿而删改测试。

## 五、提交

一个独立 commit，仅包含本阶段 7 个修改文件 + 1 个新文件，不推送。
