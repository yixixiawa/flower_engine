# Phase 7 设计说明：Workspace GUI 与生命周期管理

- 依据：`MD/shchedule/fixplan2.md` §5.3（P7-01 ～ P7-06）
- 前置：Phase 6 事件身份（`3613cf5`）

## 1. 分层

```
gui/workspace_dialog.py        展示 + 用户确认（唯一碰 QDialog 的地方）
        │ 信号（create/rename/delete/switch/move_*）
        ▼
gui/main_window.py             视图编排：切换后刷哪些控件、失败怎么提示
        │ 调用
        ▼
core/workspace_admin.py        校验顺序、跨模块迁移、回滚（无 Qt，可离线测）
        │ 调用
        ├─ core/workspace_store.py    工作区台账（Phase 1 已加固）
        ├─ core/device_registry.py    设备身份与工作区级迁移 API（Phase 2）
        └─ core/topology_repository.py 快照归属元数据（Phase 4）
```

把顺序与回滚放在 `workspace_admin`，而不是直接写在 GUI 里：删除工作区要动三份
数据（台账、设备、拓扑快照），Qt 事件循环里既不好测也容易漏回滚。

## 2. P7-01 管理入口

`WorkspaceManagerDialog` 左侧表格列出：名称、ID、会话数、设备数、快照数、
最近更新、是否激活（`●`）。右侧分为「会话 / 设备 / 目标工作区 + 移动按钮」，
重新选中即刷新。默认工作区的重命名与删除按钮置灰。

摘要由 `workspace_admin.summarize()` 生成：
- 会话数来自 `Workspace.sessions`；
- 设备数来自 `device_registry.list_devices(ws)`（种子清单 ∪ 运行期访问记录）；
- 快照数来自 `TopologyRepository.flood_path()/vision_paths()` 是否存在的计数；
- 单项读取失败只让该列退化为 0 并把原因写进 `device_error`，不拖垮整张表。

## 3. P7-02 切换工作区

顺序固定为「确认请求策略 → 台账落盘 → 视图换血」：

1. 有活动请求时弹确认，用户同意才 `_cancel_current_request()`（只取消持有
   busy 的那条 `request_id`）；
2. `workspace_admin.switch()` 只做存在性校验 + `set_active()`，失败直接返回
   `False`，**界面一步都没动**；
3. 成功后选中目标工作区最近使用的会话；没有会话则回欢迎页；
4. 视图先清空再重载：`_clear_session_views()` 会清设备表、清拓扑画布、
   `_device_gen += 1` 作废在途探测，避免旧工作区的数据在新工作区里「闪一下」。

侧边栏分组头用 `▶` 标出当前工作区，避免「屏幕上的会话」与「激活工作区」
分属两个环境。

## 4. P7-03 删除工作区

`workspace_admin.delete_workspace()` 的执行顺序：

```
读设备清单 → 设备迁入 default → 拓扑元数据改归属 → 删除台账
                                                   │
                                        失败 ──→ 设备回迁 + 拓扑回写
```

为什么台账删除放最后：它是唯一不可逆的一步。前面两步都可逆，失败时按相反
顺序回滚，`report.rollback=True`，界面提示「已回滚到删除前的状态」。

数据保留原则：
- 会话本体不删，`WorkspaceStore.delete()` 把它们并入 default；
- 拓扑快照不删，只改 `_meta.workspace_id`；
- 种子清单设备只读，不参与迁移（`source == "inventory"` 直接跳过）。

删除前的确认框列出三项影响范围（会话/设备/快照数量），全部来自摘要。

## 5. P7-04 / P7-05 迁移

**会话**：`move_session()` 先校验会话与目标工作区，再读该会话的设备清单
（必须在归属变更之前读，否则 `session_devices()` 会按新工作区反查而读空），
然后改归属、改拓扑元数据、按需迁移设备。设备迁移是尽力而为：失败只进报告，
不推翻已完成的会话移动（否则拓扑已改、会话被推回去，用户看到的是「失败」）。

**设备**：`move_device()` 校验两侧工作区后调用 `DeviceRegistry.move_device()`，
它内部完成「目标端登记 → 源端删除 → 源端失败则回滚目标端」，不允许靠改显示名
完成迁移。种子清单设备返回 False，界面提示「迁移被拒绝」。

## 6. P7-06 GUI 异常体验

- `_ws_io()` 捕获 `WorkspaceStorageError`，返回 `_WS_IO_FAILED` 哨兵，调用方
  据此不执行后续动作（不假装成功）；
- `workspace_admin.is_duplicate_failure()` 是纯函数：同一错误 5 秒内重复只记
  日志、不弹窗（连续失败不刷屏）；
- 失败对话框带「重试」按钮，重试只再试一次，仍失败则给出磁盘/权限提示；
- 所有失败都写进运行日志（`[工作区] 保存失败：…`），可追溯。

## 7. 测试映射

| fixplan §5.4 | 用例 |
|---|---|
| 1 创建 Workspace | `test_workspace_dialog_shows_counts_and_detail`、既有 `test_new_workspace_dialog_creates_group` |
| 2 修改名称 | `test_rename_workspace`（既有）、`_rename_workspace` 返回值校验 |
| 3 切换 Workspace | `test_switch_workspace_brings_its_session_and_clears_old_views`、`test_switch_to_empty_workspace_goes_welcome` |
| 4 删除当前 Workspace | `test_delete_workspace_migrates_devices_and_updates_views` |
| 5 删除非当前 Workspace | `test_delete_migrates_devices_and_topology`（core） |
| 6 移动 Session | `test_move_session_with_devices`、`test_move_session_reads_devices_before_ownership_change` |
| 7 移动 Device | `test_move_device_uses_workspace_admin`、`test_move_device_uses_registry_result` |
| 8 删除过程异常 | `test_delete_rollback_when_ledger_delete_fails`、`test_delete_workspace_failure_is_reported_not_swallowed` |
| 9 切换期间有活动请求 | `test_switch_workspace_asks_when_request_running` |
| 10 不显示其他工作区的设备与拓扑 | `test_switch_workspace_brings_its_session_and_clears_old_views` |
