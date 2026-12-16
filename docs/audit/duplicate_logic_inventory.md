# 重复逻辑清单（Phase 0，基线 `a2c8708`）

> 只读审计产物。唯一职责：**哪些逻辑重复（重复函数 / Wrapper / Adapter / 同职责模块），附调用关系与是否真该合并的判断**。
> 不写废弃判定（见 `deprecated_code_inventory.md`）、不写规模基线、不写全局状态清单。
> 取证：AST 跨文件同名函数扫描（core/gui/mcp_tools/tools，排除 `__xxx__` 与测试入口 `main`）。

每条七要素：文件:行 / 函数 / 调用关系 / 重复证据 / 影响 / 建议 / 兼容依赖。

## 1. 已确认的同义重复（可直接合并，优先级从高到低）

| 函数 | 位置 | 调用关系 | 重复证据 | 影响 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|---|
| `_worst` | `core/topology_impact.py:24`、`core/topology_redundancy.py:28` | 各模块内部置信度取最低 | 实现几乎逐字相同，仅 rank 常量名 `_RANK`/`RANK` 不同 | 两处口径可能漂移 | 统一到 `topology_facts.confidence_floor()` 或公共 helper（fixplan6 第 252 行示例） | 两模块测试；无外部调用方 |
| `_norm` | `core/device_registry.py:51`、`core/topology_model.py:28` | 各自做设备名归一化 | 实现完全相同（`strip().lower()`），后者注释已写"与 device_registry._norm 同义" | 归一化口径漂移 | 合并到公共 util 或 `device_registry._norm`，保留别名 | 两模块内部调用 |
| `_read_json` | `core/confirmation.py:32`、`core/device_registry.py:84`、`core/topology_repository.py:59` | 各自读 JSON（含异常处理） | 三处同职责 | 错误口径可能不同 | 评估差异后抽公共 `safe_read_json`；若语义有别保留并注释 | 各模块 |
| `_write_json` | `core/confirmation.py:39`、`core/device_registry.py:98` | 各自写 JSON | 两处同职责 | 同上 | 同上 | 同上 |
| `safe_name` | `core/device_manual.py:72`、`core/session_skills.py:75` | 各自设备/会话名清洗 | 正则同构（同字符集） | 清洗口径漂移 | 合并到公共 util | 两模块 |
| `manual_path` / `history_path` | `core/device_manual.py:80,89`、`core/session_skills.py:189,193` | 设备手册/历史路径构造 | 两处同职责 | 路径漂移 | Phase 1 后评估（两者正被显式 session 改造） | 待 Phase 1 定 |

## 2. 同形但语义有别（不建议强行合并）

| 函数族 | 位置（部分） | 为何不合并 |
|---|---|---|
| `_now` ×7 | `config_snapshot:75`、`session_export:29`、`topology_repository:30`、`workflow_report:60`、`workflow_types:277`、`workspace_store:59`、`gui/store:26` | 各模块时间戳格式/时区口径不同，合并收益低、风险高 |
| `_stamp` ×5 | `config_snapshot:67`、`run_log:90`、`screen_capture:424`、`workflow_report:60`、`workspace_store:63` | 各为不同产物生成文件名/序号，语义不同 |
| `as_dict` ×12 | `event_identity`、`model_policy`、`request_context`、`topology_facts` 等 | 各类型序列化契约不同，属正常 OO 模式 |
| `_main` ×6 / `main` ×61 | 各模块 CLI 入口 | 独立可执行入口，非重复 |
| `render_markdown` ×3 | `data_report:181`、`session_export:63`、`workflow_report:291` | 三份报告模板不同，内容结构不同 |
| `render_text` ×3 | `config_audit:191`、`config_diff:163`、`topology_flood:837` | 不同对象渲染 |
| `_run_parts` ×2 | `exec_command:28`、`exec_telnet_command:29` | 串口/Telnet 分路，语义独立 |
| `_ifaces`/`_prefix`/`parse_topo`/`_is_router` | `tools/ensp_lab_index.py` 与 `tools/topo_extract.py` | 两个实验拓扑解析工具的历史分叉，见 §4 |

## 3. Wrapper / 别名 / 兼容层（需 §0.6 对照，不能为测试保留）

| 符号 | 位置 | 调用关系 | 证据 | 建议 | 兼容依赖 |
|---|---|---|---|---|---|
| `VISION_BRIDGE_PREFIX = VISION_BRIDGE_PREFIX` | `core/agent.py:149` | 模块级自赋值别名 | 注释"兼容旧引用（实现在 vision.py）" | 改前查真实调用方；无则删 | 待 grep |
| `retrieve()` (兼容接口) | `core/rag.py:412` | 包 `retrieve_ex()` | 注释"保留为兼容接口" | 确认调用方后删或标注移除条件 | 待 grep |
| `TEMPLATE_COLLECTION` 常量 | `core/ollama_interface.py:37-40`、`rag.py:25` | 已废弃写入方，仅为兼容旧索引 | 双轨知识库改造后不再用 | 确认无读取方后删 | 旧索引数据 |
| `migrate_legacy` ×2 | `core/device_manual.py:760`、`topology_repository.py:182` | 旧 v1 数据迁移 | 数据迁移入口，非纯 Wrapper | 保留至迁移完成，记录移除条件 | 旧快照数据 |
| `path()` | `core/run_log.py:68` | 内部日志路径 | 与决策 4 显式路径重复 | Phase 2 重构时消除 | 无 |

## 4. 历史分叉模块（不立即动，登记）

- `tools/ensp_lab_index.py` 与 `tools/topo_extract.py`：共享 `_iface_sequence`/`_is_router`/`_prefix`/`parse_topo` 等多函数（§2），属实验工具的历史双实现。两者是否都有活跃调用方需在 deprecated 清单确认；**不因"像重复"就合并**。
- `tools/ensp_ctl.py` / `ensp_cmd.py` / `ensp_start_devices.py` / `ensp_idscan.py`：eNSP 实验工具族，函数命名相近但职责不同。

## 5. 判定原则（写入后续 Phase 的口径）

1. 同名 ≠ 同义：先比对实现与调用方，再决定是否合并（§2 列了 8 类不合并理由）；
2. 合并目标必须是**删掉一处**，不是新增第三处公共函数后两处都留 Wrapper（§0.6 硬约束）；
3. 优先合并**已确认同义 + 有测试保护**的（§1），实验工具分叉（§4）单独授权；
4. 每条合并须补"合并前/后行为一致"测试。
