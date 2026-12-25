# FixPlan 8 验收报告：设备库存归档并发安全、备份保护、CI 解释器与 MCP 动态门禁

> 执行日期：2026-12-26
> 计划：`MD/shchedule/fixplan8_inventory_ci_safety.md`
> 基线：已合并远端 `a58d51f` / `ebe0cf8` 的 `00bb2e8`；Phase 0 审计见 `MD/reports/fixplan8_phase0_audit.md`。
> 纪律：每阶段独立实施、独立测试、独立提交；未 amend/rebase/reset/force-push，未 push。
> 范围说明：工作区中与 FixPlan 8 无关的既有改动（产品更名、工具 schema、视觉路径、未跟踪 `output/` 与 `.miora`、`data/confirmation.key` 等）均未纳入本次阶段提交，也未改动设备库存业务数据。

## 1. 阶段与提交

| 阶段 | 结果 | 提交 |
|---|---|---|
| Phase 0 基线复核（只读） | 完成审计记录；确认 P1-06、P2-08 已有本地修复，P1-04/P1-05/P2-07 仍存在，P2-09/P3-03 无强制施工依据 | `1218559` |
| Phase 1 归档跨进程竞态 P1-04 | 完成：`prune_access()` 使用 `file_lock(access_path)` + `reg._LOCK`，唯一临时文件原子写入，失败返回明确错误；最终复跑发现并修复 Windows 冷启动锁文件初始化写入竞态 | `bec1e7f`；锁辅助修复 `07239e6` |
| Phase 2 备份不可覆盖 P1-05 | 完成：`_backup()` 独占创建 + 冲突顺延 + fsync/回读校验，失败阻断 migrate/prune 写入 | `1851b3e` |
| Phase 3 CI 解释器 P1-06 | Phase 0/3 复核确认 `d9a16fb` 已修复，无重复施工；本地静态验证通过 | 既有 `d9a16fb` |
| Phase 4 显式 `--host` P2-07 | 完成：`plan(..., host=)` 候选生成前解析有效 host，冲突/多 host 拒绝，plan 保持只读 | `60a6b66` |
| Phase 5 MCP 动态门禁 P2-08 | 完成：26/26 `SessionGateCase` 矩阵显式记录参数/门禁/首项副作用/动态测试位置，覆盖空串、纯空白与省略参数；无 MCP 工具业务代码缺口 | `b0d8742`（承接 `c00f602` 的 26/26 覆盖） |
| Phase 6 条件性优化 P2-09/P3-03 | 未启动：9 个服务端无资源瓶颈证据；环境自检保持 TCP 能力边界，不声称模型 API 就绪 | 无 |

### Phase 1 复跑中发现的问题（未掩盖）

最终定向复跑时，`test_prune_access_and_record_access_are_thread_safe` 出现 1 次失败，暴露 `core/file_lock.py` 旧实现会在加锁前向新建的空锁文件写入 `0`：Windows 字节锁会拒绝同进程其他句柄对该字节的写入，冷启动并发线程因此收到 `PermissionError`，`record_access()` 按既有契约静默吞掉后丢失登记。

- 修复（`07239e6`）：移除加锁前的锁文件写入初始化（空锁文件可直接被 `msvcrt.locking`/`flock` 锁定）；仅在确实持锁时执行解锁，句柄始终关闭。
- 测试强化：线程安全用例加入 `threading.Barrier(4)` 冷启动并发，另补锁获取失败返回 `ok=False` 的用例；修复后该用例连续重复 **5/5** 通过（每次约 3.08–3.10s）。
- 复核结论：这是真实并发稳定性缺陷，不属于测试偶发问题，未删除断言、未跳过测试。

## 2. 最终验证结果（实际执行）

| 检查 | 命令摘要 | 退出码 | 实际结果 |
|---|---|---|---|
| Python 版本 | `.venv/Scripts/python.exe --version`；`D:\python\python.exe --version` | 0 | 均为 `Python 3.14.11` |
| 编译检查 | `D:\python\python.exe -m compileall -q core gui mcp_tools tools tests main.py` | 0 | 无编译错误 |
| 设备库存/身份定向 | `.venv/Scripts/python.exe -m pytest ... tests/test_device_inventory_sync.py tests/test_device_identity.py` | 0 | **45 passed**（13.62s） |
| 多线程竞态重复 | 单独运行 `test_prune_access_and_record_access_are_thread_safe` 5 次（唯一 `--basetemp`） | 0 | **5/5 passed** |
| Request/MCP 回归 | `tests/test_request_context.py tests/test_mcp_session_gate.py tests/test_mcp_client_lifecycle.py tests/test_mcp_servers.py tests/test_mcp_topology_analysis.py tests/test_mcp_workflow_tool.py tests/test_identity_boundary.py tests/test_session_identity_flow.py tests/test_isolation_acceptance_matrix.py tests/test_vision_paths.py` | 0 | **104 passed**（2.60s） |
| 全量 pytest | `.venv/Scripts/python.exe -m pytest -o addopts="--strict-markers" --no-header -p no:warnings -q -rs --basetemp=<唯一目录>` | 0 | **1062 passed, 1 skipped**（36.44s）；跳过项为 `tests/test_rag.py:53`「本地没有 data/run_logs 数据」 |
| 命令安全网关 | `.venv/Scripts/python.exe -m core.command_guard` | 0 | 允许/需确认/拦截分级自检输出正常 |
| 知识库一致性 | `.venv/Scripts/python.exe tools/kb_consistency.py --json` | 0 | JSON 输出完成，无非零退出 |
| CI workflow 静态检查 | Python + PyYAML 解析 `.github/workflows/ci.yml` | 0 | 9 steps；两步 `sudo unshare -n` 均含 `PYTHON_BIN`，离线步骤含 `-m offline` |
| 报告 diff 检查 | `git diff --check -- MD/reports/functional_issues_checklist.md MD/reports/fixplan8_acceptance.md` | 0 | 无空白错误 |

全量 pytest 中 1 个 skip 为既有数据条件跳过，不是本次修复跳过的测试；其余全部执行通过。

## 3. 未执行项与边界

以下项目**未执行**，不计为通过：

- **真实 GitHub Actions 运行**：本轮未 push，无法核对最终 push 对应的远端 CI 日志（Python 3.14.11、隔离内 `sys.executable`、离线测试完整统计及后续步骤）。
- **Linux `unshare -n` 环境级隔离实跑**：本地为 Windows，无法执行 `sudo unshare -n` 与 `tools/verify_offline_env.py` 的隔离验证；已核对 workflow 保留隔离与解释器传递逻辑。
- **真实 eNSP 设备端到端验证**：未进行真实设备登录/命令下发/拓扑泛洪。
- **真实模型 API / Embedding / 视觉端到端验证**：未执行；`tools/check_lab_env.py` 仍只证明 TCP 端口可达性。
- **真实 GUI 端到端验证**：本次未做桌面端点击级验证。

## 4. 结论

FixPlan 8 的强制阶段（Phase 0–5）已完成并有独立提交与测试证据；Phase 6 按条件性优化规则未启动。P1-04/P1-05/P2-07/P2-08 本地修复与回归通过；P1-06 源码修复已复核但远端 Actions 待推送后核对。原始问题清单状态同步见 `MD/reports/functional_issues_checklist.md` §9。
