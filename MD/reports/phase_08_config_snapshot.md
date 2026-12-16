# Phase 8 阶段报告：网络配置快照与 Diff 审计

- **Commit**：`3aa1c1a01ba0346085ead16f026607e168cb4c5b`（`feat(config): add snapshot repository with diff and security audit`）
- **分支**：`main`（本地 `ahead 4`，Phase 5/6/7/8 均未推送，等用户授权）
- **依据**：`MD/shchedule/fixplan2.md` §6（P8-01 ～ P8-06）

## 1. 阶段目标

建立配置快照与差异比较体系：采集 → 版本存储 → 差异分析 → 安全审计 → GUI 展示。
本阶段**不自动执行配置变更**，只做只读采集与比较。

## 2. 修改前审计

| 项 | 结果 |
|---|---|
| 分支 / 跟踪 | `main` / `main/main` |
| 工作区 | 干净，无未提交修改 |
| 前置提交 | `c931f46`（Phase 7）存在 |
| 基线测试 | **657 tests, failures=0, errors=0, skipped=1**（`--junitxml` 采集） |
| 现有配置拉取 | `core/compliance.py:109 collect_config()`（等保专用，直连 device_conn）、`core/device_manual.py:250 fetch_current_config()`（建档用） |
| 现有设备身份 | `core/device_registry._device_key()`：`<workspace>::host:port` / `<workspace>::serial:COMx` |
| 现有存储范式 | `core/topology_repository.py`（按会话路径 + `_meta` + 损坏容忍） |
| 现有 GUI 参照 | 「拓扑」页签：`_run_compliance()` → Worker 线程池 → 事件回包 |
| 结论 | **没有既有的配置快照/ Diff 实现**，P8 是新增能力；可复用设备身份、连接、事件、页签范式 |

风险清单：

1. 配置含口令密文，落盘/展示都可能泄露 → 必须分层（原样存、展示脱敏），并加 `.gitignore`。
2. 采集失败回显为空 → 若存成快照会造成「配置被清空」的假结论。
3. 同秒两次采集 → 文件名排序会把旧版当最新。
4. 损坏文件若自动改名/删除 → 审计证据被销毁。
5. 跨工作区同名设备 → 必须物理 + 记录级双层隔离。

## 3. 修改文件清单

**新增（5 个核心模块 + 3 个测试）**

| 文件 | 职责 |
|---|---|
| `core/config_text.py` | 标准化副本、`raw_hash`/`config_hash`、动态字段识别、敏感值脱敏 |
| `core/config_snapshot.py` | `ConfigRepository`：保存/读取/最新/历史/查询/删除过期/按设备清理；`ConfigStorageError` / `ConfigSnapshotCorrupt` / `ConfigAccessError` |
| `core/config_collect.py` | 复用 `device_conn` 采集运行/启动配置，记录来源/型号/版本；失败抛 `ConfigCollectError` |
| `core/config_diff.py` | 结构化 Diff（新增/删除/修改/hunk/版本差异）+ 配置摘要 |
| `core/config_audit.py` | 静态风险扫描（8 条规则）+ 变更分类（ACL/VLAN/路由/管理/接口） |
| `tests/test_config_diff.py` | 文本层 / Diff / 审计，18 例 |
| `tests/test_config_repository.py` | 仓库 + 采集（假会话），20 例 |
| `tests/test_gui_config_panel.py` | 配置页签（offscreen），9 例 |

**修改（6 个）**

| 文件 | 改动 |
|---|---|
| `core/event_identity.py` | 新增 `EventType.CONFIG_SNAPSHOT` |
| `gui/worker.py` | 新增 `config_collect` 任务：会话/工作区清单内解析设备 → 线程池采集 → 事件回包（只带元数据） |
| `gui/main_window.py` | 新增「配置」页签（设备下拉 / 采集 / 版本列表 / Diff+审计面板 / 清理旧版本）；事件注册；切工作区清空视图 |
| `tests/conftest.py` | 隔离 `config_snapshot.ROOT`，避免测试写入真实 `data/config_snapshots/` |
| `NetworkClaw.spec` | 5 个新模块进 `hiddenimports` |
| `.gitignore` | 忽略 `data/config_snapshots/`（含设备真实配置与口令密文） |

## 4. 设计决策

1. **四层分离**：采集（socket）→ 仓库（唯一写入口）→ 文本层（纯函数）→ Diff/审计。
   Diff 与审计共用同一套标准化/脱敏规则，避免两份规则漂移。
2. **原始配置永远保留**：仓库只存 raw；标准化在比较时现算。规则调整后可对历史快照重算。
3. **损坏安全失败**：坏文件抛 `ConfigSnapshotCorrupt`，不自动改名/删除；
   `list_versions()` 跳过并报告，`latest()/get()` 直接失败（否则会拿更旧版本当基线）。
4. **跨工作区双层隔离**：目录按 workspace 分层（返回「不存在」）+ 记录级 `workspace_id` 校验
   （文件被拷进别的组 → `ConfigAccessError`）。
5. **采集失败零残留**：空回显 / 错误回显 / 连接异常都抛异常，`collect_and_save` 先采集后保存，
   结构上不可能写入空快照。
6. **排序按 mtime**：同秒连续采集时文件名时间戳相同，按名字排序会反转新旧。
7. **脱敏在输出层**：磁盘保留真实值，GUI/Diff/审计/报告统一 `mask_line()`，
   占位符固定长度 `******`。
8. **配置页签是工作区级**：设备来自工作区清单，快照记录 `session_id` 供追溯；切组清空、切会话不清空。
9. **采集必须命中清单**：后端只接受当前会话/工作区清单里的设备，防止「传任意地址即写任意设备」。
10. **保留策略**：默认 30 份（GUI 清理为 10 份），`keep=0` 也保留最新一份；损坏文件不参与裁剪。

## 5. 具体实现

### 5.1 ConfigRepository（P8-01）

```
data/config_snapshots/<workspace_id>/<device-slug>/<stamp>-<sid16>.json
```

- 写入：`tmp` + `os.replace`（原子），`threading.RLock` + `file_lock(.config.lock)`。
- 记录字段：`snapshot_id / schema / workspace_id / session_id / device_id / device_name /
  vendor / platform / kind / collected_at / config_hash / raw_hash / source / trigger /
  operator / raw_bytes / line_count / noise_lines / metadata / content`。
- 方法：`save / get / latest / previous / list_versions / query / delete_expired / purge_device`。
- `device_id` 复用 `device_registry._device_key()`，不新建身份体系。

### 5.2 配置采集（P8-02）

- 运行配置：`display current-configuration`（华为/H3C）、`show running-config`（Cisco/锐捷）。
- 启动配置：`display saved-configuration` / `show startup-config`。
- 版本：`display version` / `show version`（失败不阻塞，`metadata.version` 留空）。
- 记录 `source`（telnet/serial）、`collected_at`、`vendor`、`platform`（型号）。

### 5.3 标准化（P8-03）

- 统一 CRLF→LF、去行尾空白、连续空行压一行、去首尾空行。
- 剔除动态字段：`!Last configuration was updated/saved at …`、`nvram config last updated`、
  `! Time:`、`Building configuration…`、`Current configuration : N bytes`、残留提示符。
- 只匹配「整行形态」，不做模糊包含（含 `TIME` 的真实 ACL 名称不会被误删，有测试）。

### 5.4 Diff（P8-04）

- `SequenceMatcher(autojunk=False)`，`replace` 块按位置配对成 `changed`，多余部分归 `added/removed`。
- 输出：`counts{added,removed,changed,noise_ignored}`、`added/removed/changed`、`hunks`（带行号）、
  `version{changed,before,after}`、`note`（中文摘要）；`render_text()` 渲染为 unified-diff 风格。

### 5.5 安全审计（P8-05）

- 规则：弱口令/明文口令、Telnet 明文管理、public/private 团体名、SNMP v1/v2c、明文 HTTP、
  STP 关闭、Trunk 全 VLAN、配置内保存凭据（共 8 条，高危在前）。
- 变更分类：`acl / vlan / routing / management / interface / other`，每类给计数与最多 5 条样例。
- 所有证据与样例经 `mask_line()` 脱敏。

### 5.6 历史追溯（P8-06）

每条快照都带 `workspace_id / session_id / device_id / collected_at / source / trigger /
operator / snapshot_id`，GUI 版本列表与详情面板逐项展示。

## 6. 新增测试（47 例）

| 文件 | 数量 | 覆盖点 |
|---|---|---|
| `tests/test_config_diff.py` | 18 | 标准化、噪声剔除、哈希、脱敏（含 `set authentication password cipher`）、Diff 新增/删除/修改、版本差异、hunk 行号、审计规则与分类 |
| `tests/test_config_repository.py` | 20 | 采集落库全字段、启动配置命令、空回显/错误回显/连接失败不落库、失败不覆盖有效快照、多次采集不同快照、原文逐字保留、历史与上一版、kind 过滤、query、跨工作区不可读、篡改归属被拒、损坏安全失败、删设备不误删、保留策略、会话反查工作区 |
| `tests/test_gui_config_panel.py` | 9 | 页签存在与设备下拉、采集提交 `config_collect`（含 session）、无设备拦截、版本渲染 Diff+脱敏、首版无基线提示、失败事件可见并复位按钮、他会话事件被忽略、成功事件刷新列表、损坏文件被报告 |

对照 fixplan §6.4 十项：

| 要求 | 覆盖用例 |
|---|---|
| 1 多次采集生成不同快照 | `test_multiple_collections_create_distinct_snapshots` |
| 2 相同配置不产生虚假变化 | `test_identical_config_with_new_timestamp_is_not_a_change`、`test_same_config_twice_has_no_false_change` |
| 3 Diff 识别新增/删除/修改 | `test_diff_detects_added_removed_and_changed`、`test_diff_hunks_carry_line_numbers` |
| 4 不同 Workspace 同名设备互不读取 | `test_cross_workspace_is_not_readable`、`test_tampered_workspace_field_is_rejected` |
| 5 快照损坏安全失败 | `test_corrupt_snapshot_fails_safely`、`test_corrupt_snapshot_is_reported_not_swallowed` |
| 6 敏感信息脱敏 | `test_mask_secrets_covers_common_secret_lines`、`test_diff_masks_secret_values_in_output`、`test_scan_text_flags_risky_config_and_masks_evidence` |
| 7 历史版本查询正确 | `test_history_versions_and_previous`、`test_kind_filter_keeps_running_and_startup_apart`、`test_query_by_session_and_device` |
| 8 删除设备不误删其他设备快照 | `test_purge_device_keeps_other_devices` |
| 9 采集失败不覆盖有效快照 | `test_collect_failure_does_not_overwrite_valid_snapshot`、`test_collect_empty_output_saves_nothing`、`test_collect_rejects_error_echo` |
| 10 原始配置始终保留 | `test_original_config_is_preserved_verbatim`、`test_normalize_does_not_mutate_original_and_hash_ignores_noise` |

## 7. 定向测试

```
tests/test_config_diff.py tests/test_config_repository.py tests/test_gui_config_panel.py
+ test_event_identity / test_gui_event_routing / test_worker_error_paths / test_gui_session_views
→ 95 passed
```

## 8. 全量测试

```
.venv/Scripts/python.exe -m pytest -q --junitxml=... --basetemp=<唯一路径>
→ EXIT=0，tests=704，failures=0，errors=0，skipped=1
```

基线 657 → 704（+47）。唯一 warning 是 chromadb 的 `asyncio.iscoroutinefunction`
DeprecationWarning（与本阶段无关）。

检查项：`compileall`（core/gui/mcp_tools/tests/main.py/launcher.py/spec）、`git diff --check`、
密钥扫描（diff 与新文件）、`git diff` 审查 —— 全部通过。

## 9. 遗留问题

1. **工作区删除后的配置快照归属**：Phase 7 删除工作区时只迁移了设备与拓扑元数据；
   配置快照仍留在原 workspace 目录（不可达但未迁移）。仓库已具备 `query/purge_device`，
   缺少 `reassign_workspace` 与 GUI 接线 —— 属于 Phase 7 的删除流程，按规章不在本阶段改。
2. **Agent / MCP 工具未接入**：目前只有 GUI 入口。P9 的工作流会把 `collect + diff + audit`
   组合成可调用流程，届时再补工具层（本阶段不提前实现）。
3. **Diff 性能未做超大规模优化**：5000 行级配置实测毫秒级；上万行时 `SequenceMatcher`
   可能变慢，未做分段/限流。
4. **版本比较只对「上一版」**：`previous()` 支持指定 `before`，但 GUI 未提供任选两个版本比较。
5. **规则库仍是内置 8 条**：未与 `knowledge/compliance/dengbao_rules` 打通（等保规则面向合规评分，
   配置审计面向变更风险，语义不同，暂不合并）。

## 10. 验收表（fixplan §6.5）

| 验收条件 | 结果 | 证据 |
|---|---|---|
| 配置快照具有统一 Repository | 通过 | `core/config_snapshot.ConfigRepository` 是唯一写入口 |
| 所有快照具备完整归属信息 | 通过 | `save()` 强制 workspace/device/collected_at/source/trigger；缺 device 直接拒绝 |
| 原始配置不可被标准化过程破坏 | 通过 | 仓库只存 raw；`test_original_config_is_preserved_verbatim` |
| Diff 能识别配置变化 | 通过 | `test_diff_detects_added_removed_and_changed`（新增/删除/修改各 1+） |
| 敏感配置正确脱敏 | 通过 | 3 组脱敏用例 + GUI 渲染断言 |
| 历史版本可追溯 | 通过 | 版本列表/详情面板展示 8 项归属；`test_history_versions_and_previous` |
| 无跨 Workspace 数据访问 | 通过 | 目录分层 + 记录级校验；2 个隔离用例 |
| 全量回归通过 | 通过 | 704 tests，failures=0，errors=0 |

## 11. Git

```
3aa1c1a  feat(config): add snapshot repository with diff and security audit
14 files changed, 2176 insertions(+)
```

只提交本阶段文件；`docs/`、`MD/` 被 `.gitignore` 忽略，仅本地留存。
未推送（`ahead 4`），等用户授权。

## 12. 下一阶段依赖

Phase 9（网络自动化工作流）会直接消费本阶段能力：

- `ConfigRepository.latest()/previous()` 作为「变更前/后」基线；
- `config_diff.diff_snapshots()` + `config_audit.audit_diff()` 生成变更报告；
- `config_collect.collect_and_save()` 作为工作流的采集步骤（`trigger="workflow"`）。

因此 Phase 9 开工前需确认：工作流引擎调用采集时能拿到可信的 `workspace_id/session_id`，
且不会绕过 Repository 直接写快照目录。
