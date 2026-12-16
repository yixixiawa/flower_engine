# Phase 7 阶段报告：Workspace GUI 与生命周期管理

- 日期：2026-12-11
- 依据：`MD/shchedule/fixplan2.md` §五（P7-01 ～ P7-06）
- 前置提交：`3613cf5`（Phase 6 事件身份与请求生命周期隔离）
- 分支：`main`（跟踪 `main/main`）

## 1. 修改前审计

| 项 | 结论 |
|---|---|
| Git 工作区 | 干净；HEAD = `3613cf5`，本地 `ahead 2`（Phase 5 / 6 未推送） |
| 测试基线 | 627 passed, 1 skipped（Phase 6 结束时） |
| 工作区入口 | 只有侧边栏「＋ 新建工作区」与右键菜单；无统一管理界面（P7-01 缺口） |
| 切换语义 | 没有「切换工作区」动作；`_active_workspace` 只是跟随会话变化（P7-02 缺口） |
| 删除 | 只删台账 + 改拓扑元数据；设备不迁移，会留在已删除的工作区键下（P7-03 缺口） |
| 迁移 | 会话只能移动归属，不看拓扑/设备；设备没有 GUI 迁移入口（P7-04/05 缺口） |
| 失败提示 | 每次 `WorkspaceStorageError` 都弹一个模态框，连续失败会刷屏，且没有重试入口（P7-06 缺口） |
| 视图残留 | `_invalidate_session_views` 只作废缓存标记，异步探测回包前表格里仍是旧会话/旧工作区数据 |

## 2. 改动清单

| 文件 | 改动 |
|---|---|
| `core/workspace_admin.py`（新增，约 390 行） | 摘要、切换、删除（含回滚）、会话迁移、设备迁移、失败去重纯函数；无 Qt |
| `gui/workspace_dialog.py`（新增，约 340 行） | 工作区管理对话框：清单表格 + 会话/设备明细 + 目标选择 + 动作按钮 |
| `gui/main_window.py` | 侧边栏「🗂 工作区管理」入口；`_build_workspace_dialog` / `_open_workspace_manager`；`_switch_workspace`；`_clear_session_views`；`_ws_io` 去重 + 重试；删除/迁移改走 `workspace_admin`；分组头 `▶` 标记当前工作区 |
| `tests/conftest.py` | 隔离 `device_registry.ACCESS_PATH`（工作区删除/设备迁移会写台账，不能碰真实数据） |
| `NetworkClaw.spec` | hiddenimports 补 `core.workspace_admin`、`gui.workspace_dialog` |
| `tests/test_workspace_admin.py`（新增，18 例） | 摘要、切换校验、迁移顺序、删除回滚、去重窗口 |
| `tests/test_gui_workspace_manager.py`（新增，12 例） | 对应 fixplan §5.4 的 10 个场景 + 侧边栏激活标记 + 失败去重 |
| `docs/implementation/phase_07_workspace_gui.md`（新增） | 分层、顺序、回滚与测试映射 |

## 3. 关键设计决策

### 3.1 顺序与回滚放在 core，不放在 GUI

删除工作区要动三份数据：台账、设备台账、拓扑快照元数据。写进 Qt 事件循环
既难测也容易漏回滚，因此抽成 `workspace_admin.delete_workspace()`，GUI 只负责
确认与刷新。

执行顺序：**设备迁移 → 拓扑归属 → 删台账**。台账删除是唯一不可逆步骤，
放最后；它失败时按相反顺序回滚（设备回迁、拓扑回写本次会话）。

### 3.2 切换工作区：先落盘再动界面

`_switch_workspace()` 的顺序是「确认请求策略 → `set_active()` → 视图换血」。
台账写入失败时界面一步都没动，返回 `False`，从根上消除「界面切了、台账没切」。

有活动请求时先问用户；同意后调用 `_cancel_current_request()`（只取消持有
busy 的那条 `request_id`，不影响其它会话）。

### 3.3 视图先清空再重载

`_clear_session_views()` 会清设备表、清拓扑画布、`_device_gen += 1` 作废在途
探测。P7-02 的「不得短暂显示旧工作区的设备与拓扑」针对的正是异步窗口期：
只作废缓存标记的话，回包到达前表格里仍是旧环境的数据。

### 3.4 设备清单必须在会话归属变更前读

`session_devices(sid)` 内部按 `workspace_for_session(sid)` 反查工作区。
如果先移动会话再读设备，读到的是新工作区的空清单——所以 `move_session()`
在读设备清单之后才改归属。

### 3.5 设备迁移是「尽力而为」，拓扑失败不推翻会话移动

会话归属已经改了、拓扑元数据也改了，此时把设备迁不动当成整体失败并回滚，
用户看到「失败」但数据其实已经在新工作区，反而更危险。因此设备失败只进报告
（`devices_failed`），不阻断。

## 4. 验证结果

```text
compileall core gui mcp_tools tests main.py launcher.py NetworkClaw.spec   OK
git diff --check                                                          OK
密钥扫描（sk-* / api_key=）                                                无命中
定向回归（Phase 7 + 既有工作区/GUI/事件路由）                              69 passed
全量回归                                                                  657 tests
                                                                          failures=0 errors=0 skipped=1
```

对比基线 627 passed → 新增 30 例（18 核心 + 12 GUI）。

## 5. 遗留与边界

1. **设备迁移的归属冲突**：同一台设备若同时被旧工作区的其它会话使用，迁移后
   那些会话的设备视图会变空（这是工作区隔离的预期结果，不是 bug）。GUI 目前
   默认不迁移设备，由用户在对话框里显式选择。
2. **摘要的设备数**包含种子清单（只读），删除时这些设备不会被迁移，确认框里
   的数量与「实际可迁移数量」可能不同，报告里已如实标注「种子清单只读」。
3. `check_consistency` 仍未接入启动自检（Phase 4 遗留，未在本阶段扩大范围）。
4. 删除工作区的回滚只在「台账删除失败」时触发；若设备回迁本身也失败，会写进
   `warnings` 提示人工处理，不做二次重试。
