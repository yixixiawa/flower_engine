# Phase 1 阶段报告 — Workspace 数据完整性升级

> 日期：2026-12-09  
> 依据：`MD/shchedule/fixplan1.md` §Phase 1  
> 优先级：P0  
> 状态：**已验收，等待 Phase 2 授权**

---

## 1. 本阶段目标

将 `core/workspace_store.py` 从「可用的会话分组」升级为可靠的工作区元数据管理模块，覆盖：ID 唯一性、SID 格式与重复检测、JSON 类型校验、异常数据抢救、原子写 + 并发保护、写失败显式报错、数据版本与旧版迁移、损坏恢复、删除语义。

## 2. 修改文件清单

| 文件 | 改动性质 |
|---|---|
| `core/workspace_store.py` | 主体重写（~508 行改写），全部 Phase 1 能力在此实现 |
| `gui/main_window.py` | GUI 写操作统一走 `_ws_io()` 错误边界；`_active_workspace` 改为 store 属性代理，落盘失败弹窗提示 |
| `tests/test_workspace_store.py` | 新增 12 个 Phase 1 测试（原 12 个保留） |

## 3. 修改内容

1. **数据格式升级到 v2**：payload 增加 `active_workspace_id`，Workspace 增加 `updated` / `updated_at`（同时保留 `created` / `created_at` 别名，兼容旧读法）。
2. **ID 校验**：Workspace ID 白名单 `^[A-Za-z0-9_-]{1,80}$`；id 缺失/非法/重复时重新生成，不丢其 sessions；`create()` 生成 id 时避让已用 id，uuid4 被固定钉死时回退 `secrets.token_hex`。
3. **SID 校验与去重**：与 `session_skills.safe_name()` 同款目录名白名单，拒绝路径分隔符、点开头、Windows 保留名；载入时跨工作区去重（首次归属优先），`create/adopt/prune` 全部过滤非法 sid。
4. **类型校验与异常抢救**：`sessions` 被写成字符串时按**单个 sid**抢救（不再逐字符拆分）；非数组/非对象/非字符串字段跳过并记录，不崩溃。
5. **可靠的原子写**：同目录唯一随机 tmp → `json.dump` → `flush` + `os.fsync` → `os.replace` → 目录 fsync（Windows 忽略目录句柄失败）；失败清理 tmp 并抛 `WorkspaceStorageError`。
6. **并发保护**：进程内 `RLock` + 跨进程文件锁（`msvcrt.locking` / `fcntl.flock`，5 秒超时）；读盘 → 改内存 → 写盘包在 `_transaction()` 内，冲突以磁盘最新数据为准；失败按 id 原地回滚对象字段，不留脏引用。
7. **写失败不再静默**：`save()` 与所有变更方法抛 `WorkspaceStorageError`；GUI 通过 `_ws_io()` 弹窗「工作区保存失败 / 本次修改未生效」。
8. **损坏恢复**：坏 JSON、根节点非对象、`workspaces` 字段类型错误、未知版本一律留档 `workspaces.bad-<时间戳>.json`；可抢救字段继续加载，明细写入 `last_repair`。
9. **删除语义保持**：删 Workspace 只把会话退回默认组（绝不删会话本体）；删 Session 只清所有工作区引用。

## 4. 新增接口

- `WorkspaceStorageError(OSError)`：持久化失败异常。
- `FORMAT_VERSION = 2`、`is_valid_sid(sid)`。
- `WorkspaceStore.version`、`WorkspaceStore.active_workspace_id`、`WorkspaceStore.last_repair`。
- `WorkspaceStore.set_active(ws_id) -> bool`：设置并持久化当前工作区。
- `Workspace.updated` / `updated_at` 字段。

原有公开类、方法签名与返回语义均保留。

## 5. 兼容性处理

- v1（无 `active_workspace_id`、无 `updated`）自动迁移到 v2；旧会话继续按 sid 自然落默认组，零物理迁移。
- 事务内重新读盘时按 id **就地合并**，保留外部持有的 `Workspace` 对象引用（原测试与 GUI 均依赖这一点）。
- GUI `_active_workspace` 由普通属性改为 `WorkspaceStore.active_workspace_id` 的读写代理，现有赋值点无需改写；`delete()` 删除当前工作区时自动回退到 `default`。
- 工作区 JSON 仍只做逻辑分组，不改 `session/<sid>/skill/` 物理布局。

## 6. 新增测试

`tests/test_workspace_store.py` 新增 12 例：

1. SID 白名单拒绝路径/保留名/点开头，创建与移动均过滤
2. 重复 Workspace ID 重生成且会话不丢
3. 重复 SID 跨工作区只保留首次归属
4. 字段类型错误抢救（字符串 sessions 不逐字符拆分、非对象跳过、非法 sid 丢弃）
5. `workspaces` 字段为字符串时留档且不逐字符拆分
6. 未知版本留档并尽力抢救
7. v1 → v2 迁移 + `active_workspace_id` 持久化 + 重启恢复
8. 写盘失败抛错、内存回滚、tmp 清理
9. 写盘失败回滚外部持有的 Workspace 对象字段
10. 并发创建两个工作区无丢失更新
11. create 避开碰撞的 uuid4 生成 id
12. 删除当前工作区后 active 回退默认组

原 12 例全部保留，工作区相关测试共 24 例（含 GUI 8 例共 32 例）。

## 7. 测试执行命令

```bash
.venv/Scripts/python.exe -m compileall -q core gui tests mcp_tools tools main.py
git diff --check
.venv/Scripts/python.exe -m pytest tests/test_workspace_store.py tests/test_gui_workspaces.py -q
.venv/Scripts/python.exe -m pytest --basetemp=".pytest_phase1_final_$(date +%s%N)" -q
# 密钥扫描：对 3 个改动文件检索 AKIA/sk-/api_key/secret/password 明文模式，无命中
```

## 8. 测试结果

- compileall：通过
- `git diff --check`：通过（仅 LF→CRLF 提示，无空白错误）
- 工作区定向测试：**32 passed**
- 全量回归：**531 passed, 1 skipped**（唯一 basetemp，避免 safe-delete 钩子误拦）
- 密钥扫描：无命中

## 9. 遗留问题

- 跨进程文件锁超时 5 秒；极长事务（超大工作区）理论上可能超时，当前量级不会触发。
- 大于 v2 的未知版本会尽力抢救数据并留档，但下一次保存会规范化为 v2（向前兼容有限）。
- `docs/` 被 `.gitignore` 忽略，本报告仅本地留存；若需入库须显式调整忽略规则。
- GUI 写失败弹窗未做去重，连续多次失败会连续弹窗（Phase 7 GUI 体验阶段可统一收敛）。

## 10. 是否满足验收条件

| 验收项 | 结论 |
|---|---|
| 所有 WorkspaceStore 测试通过 | ✅ 24 例全绿 |
| 原有会话数据不丢失 | ✅ v1 迁移/重复 ID/SID 去重均保留会话 |
| 重复 ID / SID 检测 | ✅ |
| 类型校验与字符串拆分修复 | ✅ |
| 原子写 + 并发保护 | ✅ |
| 写失败可见 | ✅ 抛错 + GUI 弹窗 |
| 版本字段与旧版迁移 | ✅ v1→v2 |
| 损坏数据恢复 | ✅ `.bad-*` 留档 + 字段抢救 |
| 删 Workspace 不删 Session；删 Session 清引用 | ✅ 原有语义保持且有测试 |

**Phase 1 验收通过。**

## 11. 下一阶段依赖

Phase 2（Workspace 与 Device Registry 隔离）可直接依赖本阶段提供的稳定 `workspace_id` / `active_workspace_id` 与校验后的 sid 列表；本阶段未触碰 `device_registry.py`，避免越界修改。

## 12. Git Commit Hash

`d222dd1eea50d7b575cf998f581d8701471727f1` — `feat(workspace): improve workspace data integrity`
