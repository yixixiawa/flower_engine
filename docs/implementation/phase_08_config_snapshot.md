# Phase 8 设计说明：网络配置快照与 Diff 审计

> 对应 fixplan2 §6（P8-01 ～ P8-06）。本阶段只做「采集 / 存储 / 比较 / 审计 / 展示」，
> **不自动执行任何配置变更**。

## 1. 分层

```
core/config_collect.py    登录设备 → 只读命令 → 原始文本 + 来源/型号/版本
        │
        ▼
core/config_snapshot.py   ConfigRepository：按 workspace/device 分目录落盘（原始文本）
        │
        ├──► core/config_text.py     标准化副本 / 哈希 / 脱敏（纯函数，不写盘）
        ├──► core/config_diff.py     Diff：新增 / 删除 / 修改 / 版本差异 / 配置摘要
        └──► core/config_audit.py    风险扫描 + 变更分类（ACL/VLAN/路由/管理访问）
        │
        ▼
gui/worker.py (config_collect)  →  EventType.CONFIG_SNAPSHOT  →  gui/main_window.py「配置」页签
```

分层理由：**采集、存储、比较、审计彼此不可替代**。

- 采集要碰 socket，必须可被 mock；存进仓库的只能是「采集成功的原文」。
- 存储是唯一写入口，负责归属校验、原子写、保留策略。
- 文本层是纯函数：Diff 与审计共用同一套标准化/脱敏规则，避免两份规则漂移。

## 2. 数据模型

每条快照一个 JSON 文件：`data/config_snapshots/<workspace_id>/<device-slug>/<stamp>-<sid16>.json`

```json
{
  "snapshot_id": "32hex",
  "schema": 1,
  "workspace_id": "default",
  "session_id": "20261211-...",
  "device_id": "default::192.168.1.1:2001",
  "device_name": "SW1",
  "vendor": "huawei",
  "platform": "S5700",
  "kind": "running",
  "collected_at": "2026-12-11 01:55:00",
  "config_hash": "sha256(标准化文本)",
  "raw_hash": "sha256(原始文本)",
  "source": "telnet",
  "trigger": "gui",
  "operator": "",
  "raw_bytes": 18342,
  "line_count": 621,
  "noise_lines": 3,
  "metadata": {"version": "VRP V200R019C10...", "command": "display current-configuration"},
  "content": "原始配置全文"
}
```

- `device_id` 直接复用 `device_registry._device_key()`（`<workspace>::host:port` /
  `<workspace>::serial:COMx`），**不新建第二套设备身份**。
- 目录名是 `_slug(device_id)`（可读前缀 + sha1 前 8 位），避免 `a:b` 与 `a_b` 撞目录。
- 两个哈希：`config_hash` 用于判断「是否真的变了」，`raw_hash` 用于证明存的就是拿到的。

## 3. 关键设计决策

### 3.1 损坏安全失败，不自动修复

`device_registry._read_json()` 遇到坏 JSON 会改名成 `.corrupt.bak` 当不存在处理。
配置快照**不沿用**这个策略：坏文件抛 `ConfigSnapshotCorrupt`，`latest()/get()` 直接失败，
`list_versions()` 跳过并在 `issues` 里报告。原因：快照是审计证据，静默改名或删除
等于销毁证据；而且「最新版坏了就当没有」会让下一次 Diff 拿更旧的版本当基线，
得出完全错误的结论。

### 3.2 跨工作区 = 不可见，而不是报「权限不足」

物理目录按 workspace 分层，别的组的设备目录根本不在搜索路径里，返回「不存在」。
另外还做一次**记录级校验**：如果某个文件被手工拷进了别的工作区目录，
它 `workspace_id` 字段与请求不符 → 抛 `ConfigAccessError`。
两层校验分别防「查错目录」与「数据被搬运」。

### 3.3 标准化只产出副本

`config_text.normalize()` 不落盘、不改入参；仓库里永远是原始文本（含行尾空格、CRLF、
时间戳）。Diff/审计在读取时现算标准化结果。这样：
- 审计需要原始证据时不需要另存一份；
- 标准化规则将来调整，历史快照可以直接用新规则重算（不需要迁移数据）。

### 3.4 采集失败绝不留文件

`config_collect.collect()` 在三种情况抛 `ConfigCollectError`：连接/登录异常、
回显为空、回显含 `% Unrecognized command` 等错误提示。
`collect_and_save()` 先采集再保存，异常直接上抛 —— 因此「采集失败覆盖有效快照」
在结构上不可能发生（没有空内容可以写）。

### 3.5 排序按 mtime，不按文件名

同一秒内连续采集两次时，文件名里的时间戳相同，只剩随机 `snapshot_id` 可比较。
按名字排序会把旧版当最新，Diff 直接反过来。所以 `_newest_first()` 以 `st_mtime` 为主键。

### 3.6 脱敏在输出阶段，不在存储阶段

磁盘保留真实值（审计/取证需要），GUI、Diff 文本、审计证据、报告一律经过
`config_text.mask_line()`：保留命令与算法关键字（`password simple`、`snmp-agent community read cipher`），
只把值替换成固定长度 `******`（固定长度避免「值多长」本身成为信息）。

### 3.7 配置页签是工作区级，不是会话级

设备清单来自工作区（`list_devices(workspace)`），采集时把 `session_id` 记录下来用于追溯。
切换工作区会清空下拉与列表（避免拿着上一组的设备 key 去采集）；
切换会话不清空（配置历史属于设备，不属于某次对话）。

## 4. GUI 交互

「配置」页签：设备下拉 → 采集运行/启动配置 → 版本列表 → 右侧 Diff + 风险分类。

- 选中某个版本：与该设备的**上一版**比较（`repository.previous()`），
  第一次采集时显示「没有基线」+ 配置规模摘要。
- 状态行最后写「已保存：…」——`_refresh_config_versions()` 会把状态改成「共 N 个版本」，
  先写会被覆盖，用户看不到保存成功。
- 采集失败只写状态行 + 运行日志，不弹模态框：采集是只读操作，弹框会打断连续操作。
- 清理旧版本有二次确认（会删文件），最新一份永不删除。

## 5. 事件与线程

`config_collect` 在 Worker 线程池执行（`asyncio.to_thread`），完成后发
`EventType.CONFIG_SNAPSHOT`（会话级作用域），载荷只带元数据（`meta_of()` 去掉 content），
避免几千行配置文本穿过跨线程信号队列。

设备必须在当前会话/工作区清单里才允许采集：界面传什么地址就采什么地址，
等于给配置页签开了一个「写任意设备」的后门。

## 6. 保留策略

同设备同类型默认保留最近 30 份（写入后自动裁剪），GUI「清理旧版本」用 10 份。
`delete_expired(keep=0)` 也会保留最新一份：审计至少要有一个基线。
损坏文件不参与裁剪（不会被顺手删掉）。
