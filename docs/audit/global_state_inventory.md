# 全局状态清单（Phase 0，基线 `a2c8708`）

> 只读审计产物，2026-12-16 重做（旧版基线 `d1907a3` 已过期）。
> **唯一职责：全局状态在哪里**——模块级可变变量、路径常量、进程级缓存、锁。
> 不写调用链（见 `session_call_chain.md`）、不写重复逻辑（见 `duplicate_logic_inventory.md`）、不写废弃判定（见 `deprecated_code_inventory.md`）、不写规模统计（见 `refactor_baseline.md`）。
> 取证方式：AST 扫描模块级赋值（core/gui/mcp_tools 全量 `.py`），基线提交 `a2c8708`，Python 3.14.11。

每条发现七要素：文件路径 / 符号 / 当前调用关系 / 问题证据 / 影响范围 / 修改建议 / 兼容性依赖。

## 1. 会话与身份类全局（高风险，进程级可变）

| 文件:行 | 符号 | 类型 | 当前调用关系 | 问题证据 | 影响范围 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|---|
| `core/session_skills.py:53` | `_pinned` | 模块级 str/None | `current()`/`use_session()` 读写；`agent.py` 漂移检查经 `current()` 消费 | 进程级单例；GUI 切换会话会改写它 | 运行中任务身份可被外部改写 | 收窄为 UI/CLI 展示层，业务路径禁读 | GUI `_pinned` 展示逻辑（Phase 1 确认） |
| `core/session_skills.py:54` | `_cache={'sid','stamp'}` | `.current` 指针 mtime 缓存 | `current()` 内读写 | 多进程写指针时可能读到旧值 | 会话归属判定短暂不一致 | 保留展示层；业务传显式 sid | `current()` 展示 API |
| `core/run_log.py:39` | `_session='default'` | 模块级 str | `set_session()` 改写；`_stamp()`/`path()` 读 | 全局单会话，无 request/session 参数 | 交错请求日志串到同一文件 | **删除**，日志接口显式传 identity | CLI 旧调用（Phase 2 迁移） |
| `core/run_log.py:40` | `_dir=None` | 模块级 path | `set_session()` 算目录 | 同上 | 同上 | 删除，目录由显式 session 推导 | 同上 |
| `core/run_log.py:41` | `_seq={'n':0}` | 模块级 dict | `_stamp()` 自增 | 跨进程不同步；无生产消费者（`data_report.py:264` 排除 seq） | 序号不可信 | 删除；UUID event_id 唯一键 | 仅 `test_run_log.py:41` 断言 |
| `core/request_context.py:39` | `_VERSION=itertools.count(1)` | 模块级计数器 | `RequestContext.create()` 消费 | 进程内单调，跨进程重启归零 | 仅用于 context_version 展示 | 保留（无跨进程需求） | 无 |
| `core/request_context.py:42` | `_REGISTRY_LOCK` | threading.Lock | 请求注册/取消表保护 | 正常 | — | 保留 | 无 |
| `core/request_context.py:43` | `_CANCEL_EVENTS={}` | 模块级 dict | 请求取消事件表 | 进程内，随请求生命周期清理需确认 | 单进程内请求取消 | 保留（核对清理路径） | 无 |

## 2. 设备/知识/配置缓存类全局

| 文件:行 | 符号 | 当前调用关系 | 问题证据 | 影响范围 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `core/device_registry.py:40-41` | `INVENTORY_PATH` / `ACCESS_PATH` | 台账读写 | 路径常量，非进程可变；含 workspace 维度（key 前缀 `::`） | 路径解析 | 保留 | 无 |
| `core/device_registry.py:43` | `_LOCK` | 台账写锁 | 只保护进程内写 | 跨进程无锁 | 同进程写安全 | 保留，跨进程需求另议 | 无 |
| `core/device_manual.py:49` | `_FILE_LOCK` | 手册写锁 | 只保护进程内写 | 同上 | 同上 | 保留 | 无 |
| `core/ollama_interface.py:66,89` | `_embedding_fn` / `_client` | 向量库单例 | 模块级惰性初始化 | 全局单例，通常无害 | RAG 检索 | 保留 | 无 |
| `core/providers.py:417-418` | `_providers` / `_active` | Provider 表缓存 + 当前模型 | 全局单例，懒加载 | 按会话保存运行模式目前不存在 | 模型路由 | 保留（本轮不涉及路由） | 无 |
| `core/llm_client.py:29,31,32` | `_resolved_url` / `_no_stream_options` / `_no_sampling` | HTTP 能力探测缓存 | 进程级跨会话共享 | 通常无害 | 降级链 | 保留 | 无 |
| `core/llm_client.py:56` | `_stats_hook=None` | Worker 设置的统计回调 | 全局回调，事件无 request_id（旧问题；现 `GuiEvent.scope` 已带 identity） | 统计归属 | 核对是否仍被用 | Phase 1/6 核对 | 需 grep 使用点 |
| `core/user_config.py:34-35` | `_LOCK` / `_cache=None` | 用户配置缓存 | 有锁 | 正常 | — | 保留 | 无 |
| `core/workspace_store.py:52` | `_PROCESS_LOCK` | 工作区写锁 | RLock，`save/load` 都持锁 | 正常（旧版"无锁"问题已修） | 同进程写安全 | 保留 | 无 |
| `core/command_guard.py:154` | `_EXPERIMENT_MODE` | 实验模式开关 | 启动时 env 读一次；白名单 fail-safe 已修 | 全局只读开关 | 命令分级 | 保留 | 无 |

## 3. 路径常量类全局（非可变，但跨会话共享）

| 文件:行 | 符号 | 当前调用关系 | 问题证据 | 影响范围 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `core/topology_flood.py:59` | `SNAPSHOT_PATH` | 发现拓扑快照全局路径 | 与 `topology_model.py:18` **同名同值两处常量**，易漂移 | 拓扑快照读写入口 | 单一真值来源（Phase 3 定归属） | MCP 工具 |
| `core/topology_model.py:18` | `SNAPSHOT_PATH` | 快照读取兜底 | 同上；`:166` `path or SNAPSHOT_PATH` 无 session 回落全局 | 同上 | 同上 | 同上 |
| `core/auto_topology.py:28-29` | `SNAPSHOT_JSON` / `SNAPSHOT_MD` | 识图快照 | 全局单份，注入系统提示词 | A 会话识图结果可进入 B 上下文 | Phase 1/3 显式 session | 识图工具 |
| `core/config_snapshot.py:35` | `ROOT` | 配置快照根 | 常量 | — | 保留 | 无 |
| `core/workflow_report.py:50` | `ROOT` | 巡检报告根 | 常量 | — | 保留 | 无 |
| `core/confirmation.py:17-18` | `KEY_PATH` / `STATE_PATH` | 一次性审批 token | 常量 + 文件锁（见 workflow_approval） | — | 保留 | 无 |
| `core/paste_store.py:27` | `PASTE_DIR` | 粘贴图片目录 | 常量 | — | 保留 | 无 |

## 4. 锁对象汇总（本轮只登记，不判定问题）

`config_snapshot.py:38 _LOCK`、`device_manual.py:49 _FILE_LOCK`、`device_registry.py:43 _LOCK`、`request_context.py:42 _REGISTRY_LOCK`、`run_log.py:37 _LOCK`、`session_skills.py:52 _LOCK`、`user_config.py:34 _LOCK`、`workspace_store.py:52 _PROCESS_LOCK`、`workflow_approval.py:56 _LOCK`（RLock）。均为 `threading.Lock/RLock`，只保护进程内；跨进程一致性不在这些锁的范围内——是否构成问题取决于对应 Phase 的并发要求，见各 Phase 决策。

## 5. 相对旧版（`d1907a3`）的变化

- GUI 事件身份：`worker.py` 已从 18 个裸信号重构为 **`sig_log/sig_state/sig_event` 三信号 + `GuiEvent(scope=EventScope)`**（`event_identity.py:84-183`），旧版"18 信号无 sid"结论**作废**；`EventScope` 携带 request_id/session_id/workspace_id。
- `workspace_store`：旧版"无锁 + 静默吞 OSError"已修——现有 `_PROCESS_LOCK` + 原子写 + `WorkspaceStorageError`（`:240-281`）。
- `device_registry`：台账 key 已含 workspace 维度（`WORKSPACE_SEP='::'`，`:46`），旧版"无 workspace 维度"结论部分过时（路径常量仍全局，但数据 key 已隔离）。
- 新增拓扑关系全局常量族：`topology_facts.py:52-59 REL_*` code、`workflow_types.py:33-76` 状态/风险常量族——均为只读常量，非可变状态。
