# FixPlan 8 Phase 0：当前代码基线复核（只读）

> 复核基线：`00bb2e8`（已合并远端 `a58d51f` / `ebe0cf8`，本地含 FixPlan 7 及后续修复）。
> 复核范围：`tools/sync_device_inventory.py`、`core/device_registry.py`、`core/file_lock.py`、`.github/workflows/ci.yml`、`tests/test_device_inventory_sync.py`、`tests/test_mcp_session_gate.py`、`mcp_tools/client.py`、`tools/check_lab_env.py`。
> 本阶段只读，不修改业务代码；发现问题已修复时引用既有 commit，不重复施工。

## 1. 逐项复核

| 条目 | 复核结果 | 证据（当前代码） | 现有测试 / 处理 |
|---|---|---|---|
| P1-04 归档跨进程锁 | **仍存在** | `tools/sync_device_inventory.py::prune_access()` 只调用 `_load()` → 过滤 → `_backup()` → `_atomic_write()`，没有使用 `core.file_lock.file_lock` 或 `reg._LOCK`。写入方 `core/device_registry.py::record_access()` 使用 `with file_lock(ACCESS_PATH), _LOCK:`（`bind_name`、`migrate_legacy_devices` 等同样遵守该锁）。`core/file_lock.py::file_lock` 每次打开新的 sidecar 文件句柄并 flock/locking，**不可重入**，持锁后不能再次调用会重新获取同一锁的辅助函数。 | `tests/test_device_inventory_sync.py` 仅覆盖单进程功能，无并发交错测试。→ Phase 1 修复。 |
| P1-05 备份覆盖 | **仍存在** | `tools/sync_device_inventory.py::_backup()` 直接把源文件字节写入 `<原名>.bak.<stamp>`，目标已存在时 `write_bytes()` 会覆盖；docstring 声称「不覆盖已有备份」与实际不符。`migrate_access()` / `prune_access()` 在 `_backup()` 后无条件继续 `_atomic_write()`，备份异常也没有统一返回错误。 | 现有测试只检查备份路径存在，无同 stamp 冲突/失败阻断测试。→ Phase 2 修复。 |
| P1-06 CI 解释器 | **已在本地修复，远端待验证** | `.github/workflows/ci.yml:85-102` 已在 `sudo unshare` 前取 `PYTHON_BIN="$(command -v python)"`，隔离验证使用 `sudo unshare -n -- "$PYTHON_BIN" tools/verify_offline_env.py`，离线测试通过位置参数 `sh "$PYTHON_BIN"` 并在子壳内 `exec "$1" -m pytest -m offline -v`；保留 `unshare -n`、回环启用与退出码传递。对应 commit `d9a16fb`（P1-03/FixPlan7）。 | Phase 0 复核时本地定向测试 `test_device_inventory_sync.py + test_device_identity.py + test_mcp_session_gate.py` 退出码 0；GitHub Actions 真实运行未执行（未 push，需后续核对）。→ Phase 3 无需重复施工，记录既有修复。 |
| P2-07 显式 `--host` | **仍存在** | `tools/sync_device_inventory.py::plan()` 只按 `entry.host == inv_host` 生成 `migrate_candidates`；`migrate_access()` 先在 `:117` 调用 `plan()`，之后 `:119-125` 才处理 `host`。台账顶层 `host` 为空且显式传 `--host` 时候选已被过滤为空；台账 `host=""` 时 `inv.setdefault("host", inv_host)` 也不会替换空串。 | 现有测试无「空台账 host + 显式 --host」「显式 host 冲突」「多 host + 显式 host」覆盖。→ Phase 4 修复。 |
| P2-08 MCP 动态门禁 | **已在本地补齐** | `tests/test_mcp_session_gate.py::SESSION_GATE_CASES` 已列 26 个会话型工具，`test_session_tool_catalog_matches_dynamic_cases` 用 AST 名单与动态矩阵做集合相等断言（不再用 `checked >= 26`）；逐工具参数化测试用 `COMMON_FORBIDDEN` + 每工具首个副作用 spy 断言空 session 触达为 0。对应 commit `c00f602`（P2-06/FixPlan7）。 | 复核本地 `test_mcp_session_gate.py` 通过。→ Phase 5 无需重复施工，验收报告记录当前覆盖证据。 |
| P2-09 MCP 并发上限 | **无真实需求，不启动** | `mcp_tools/client.py::__aenter__()` 使用 `asyncio.gather(..., return_exceptions=True)` 并发启动；`DEFAULT_SERVERS` 当前 9 个服务端，无服务端数量增长规划或资源峰值证据。 | 按 FixPlan 8 Phase 6「条件性优化」跳过，不引入无依据的 semaphore。 |
| P3-03 模型 API 就绪检查 | **能力边界，可选增强，不启动** | `tools/check_lab_env.py::collect()` 只做 TCP 端口可达性探测（`probe_port`），不调用 llama-server/Ollama HTTP API，也不修改/启动服务。 | 按 FixPlan 8 Phase 6「条件性优化」跳过；报告中明确当前只能证明端口可达，不声称 API/模型可用。 |

## 2. Phase 1 关键约束

1. `prune_access()` 需与 `record_access()` 使用同一跨进程互斥协议：`file_lock(access_path)` + `reg._LOCK`，保持相同获取顺序（先 `file_lock` 后 `_LOCK`），并避免在持锁后调用会再次获取同一锁的函数。
2. 归档读取、归一化、过滤、备份、写回均在锁内完成；无记录可移除时不写盘、不产生备份。
3. 备份/写入/锁失败返回明确 `ok=False` 错误；CLI `--prune-access` 必须传播失败退出码。
4. `_atomic_write()` 使用唯一临时文件名并保留原子替换，失败清理临时文件。
5. 测试覆盖：独立进程交错 record/prune、同进程多线程登记与归档、其他 workspace 保留、并发新增记录不丢失、异常路径原文件不变、释放锁后仍可登记。

## 3. 基线定向验证（实际执行）

- 命令：`.venv\Scripts\python.exe -m pytest tests/test_device_inventory_sync.py tests/test_device_identity.py tests/test_mcp_session_gate.py --no-header -p no:warnings -q --basetemp=<唯一目录>`
- 结果：退出码 `0`（全部通过，无跳过）。
