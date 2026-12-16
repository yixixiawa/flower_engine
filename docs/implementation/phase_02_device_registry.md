# Phase 2 阶段报告 — Workspace 与 Device Registry 隔离

> 日期：2026-12-09  
> 依据：`MD/shchedule/fixplan1.md` §Phase 2  
> 优先级：P0  
> 状态：**已验收，等待 Phase 3 授权**

---

## 1. 本阶段目标

让每个 Workspace 拥有独立的设备管理作用域：设备身份不再只按 `host:port` / `serial:<COM>` 全局匹配，同名、同 IP 端口的设备在不同工作区互不覆盖、互不读取；旧数据可迁移；未指定工作区时不隐式访问全局设备列表。

## 2. 修改文件清单

| 文件 | 改动性质 |
|---|---|
| `core/device_registry.py` | 主体升级：工作区键、作用域解析、迁移、工作区级 CRUD API |
| `mcp_tools/tools/_archive.py` | 命令归档登记透传 session |
| `mcp_tools/tools/check_telnet.py` | 新增 `session` 参数并透传到登记 |
| `mcp_tools/tools/create_device_manual.py` | 建档绑名透传 session |
| `gui/worker.py` | 合规扫描无会话分支改为按工作区取设备 |
| `tests/test_device_identity.py` | 新增 7 个 Phase 2 测试 |
| `docs/mcp_tools.md`、`docs/Invoke_MAP.md` | 工具签名与调用链文档同步（docs 被 gitignore，仅本地） |

## 3. 修改内容

1. **设备身份键升级**：`<workspace_id>::host:port` / `<workspace_id>::serial:COMx`；串口号统一大写，避免 `com3`/`COM3` 分裂。
2. **工作区解析**：`workspace_for_session(session, workspace_id)` —— 显式 workspace 优先，其次由 session 经 `WorkspaceStore.workspace_of()` 反查；两者都没有时落到 **default 工作区**，不再返回兼容所有环境的全局表。
3. **作用域隔离**：`record_access` / `bind_name` / `resolve_name` / `list_devices` / `identities` / `session_devices` / `resolve_device` / `probe_all` 全部接受工作区；同名判重只在同工作区内进行；地址写法不做模糊匹配，防止用 B 的 IP 命中 A 的设备。
4. **旧数据迁移**：旧全局键读入时自动归一化成 `default::` 前缀并补 `workspace_id`；`migrate_legacy_devices()` 可显式一次性落盘迁移（幂等）；下一次写操作也会持久化迁移结果。种子清单支持根级/设备级 `workspace_id`，旧清单整表落 default。
5. **工作区级 API**：`get_device` / `register_device` / `remove_device` / `move_device`；种子清单条目只读，不能删/迁。
6. **调用链透传**：MCP 归档、Telnet 探测、建档绑名都把 session 传到登记层，设备落在会话所属工作区；`check_telnet` 新增 `session` 参数后由客户端可信注入 schema。
7. **GUI 兜底**：`gui/worker._compliance_scan()` 无会话时按 default 工作区取设备，不再拿全局清单。

## 4. 新增接口

- `workspace_for_session(session="", workspace_id=None) -> str`
- `get_device(workspace_id, device_id) -> dict | None`
- `register_device(workspace_id, device) -> dict | None`
- `remove_device(workspace_id, device_id) -> bool`
- `move_device(source_ws, target_ws, device_id) -> bool`
- `migrate_legacy_devices() -> bool`
- 既有函数新增可选尾部参数 `workspace_id` / `session`，旧调用签名继续可用。
- 设备行新增 `workspace_id` 字段；解析成功结果也带回 `workspace_id`。

## 5. 兼容性处理

- 所有旧位置参数调用保持不变（新参数追加在尾部且有默认值）。
- 无 session / 无 workspace 的旧 CLI、实验脚本继续访问 default 工作区，行为与升级前一致。
- `data/device_access.json` 旧键不删数据：读入时归一化，写时落盘；`migrate_legacy_devices()` 可显式触发。
- 会话技能目录仍按 sid 物理隔离；Phase 2 不动 `session/<sid>/skill/` 布局。

## 6. 新增测试

`tests/test_device_identity.py` 新增 7 例：

1. 两个工作区创建同名 + 同 IP 端口设备，各自解析到各自工作区
2. A 读不到/改不到 B；删除 A 不影响 B
3. 同 IP 端口分别在 A/B 注册，互不覆盖元数据
4. 设备跨工作区迁移后归属正确
5. 工作区由 session 反查；未指定 session 只看 default
6. 旧版全局设备键迁移到 default 且幂等
7. MCP 归档链路把 session 透传到登记（设备不落进 default）

## 7. 测试执行命令

```bash
.venv/Scripts/python.exe -m compileall -q core mcp_tools gui tests tools main.py
git diff --check
.venv/Scripts/python.exe -m pytest tests/test_device_identity.py -q
.venv/Scripts/python.exe -m pytest --basetemp=".pytest_phase2_final_$(date +%s%N)" -q
# 密钥扫描：6 个改动文件检索 AKIA/sk-/api_key/secret/password 明文，无命中
```

## 8. 测试结果

- compileall：通过
- `git diff --check`：通过（仅 LF→CRLF 提示）
- 设备身份定向测试：**28 passed**
- 全量回归：**538 passed, 1 skipped**（唯一 basetemp）
- 密钥扫描：无命中

## 9. 遗留问题

- `identities()` 里来自 skill 目录的「仅手册」条目仍以 `device_manual.list_manuals("")` 的全局当前会话为来源；请求级隔离要到 Phase 3（RequestContext）才彻底解决。
- `topology_flood` / `discover_topology` 仍调用无参数的 `list_devices()`（即 default 工作区），拓扑维度的隔离属于 Phase 4，本阶段未越界修改。
- `data/device_access.json` 的旧键在**首次写操作或显式迁移**时才落盘改造；只读浏览阶段文件仍是旧格式，但内存视图已正确按 default 工作区解释。
- `check_telnet` 新增 `session` 参数依赖客户端 schema 注入；直接裸调工具时 session 为空，设备落 default。

## 10. 是否满足验收条件

| fixplan1 要求 | 结论 |
|---|---|
| Workspace A/B 创建同名设备 | ✅ |
| Workspace A/B 创建相同 IP 设备 | ✅ |
| A 无法读取 B 的设备 | ✅ |
| A 无法修改 B 的设备 | ✅ |
| 删除 A 不影响 B | ✅ |
| 设备迁移后归属正确 | ✅ |
| 旧设备数据迁移正确 | ✅ |
| 未指定 Workspace 不隐式访问全局列表 | ✅ 落 default 工作区 |
| 设备身份在正确作用域内解析，不靠 IP/名字跨环境匹配 | ✅ |

**Phase 2 验收通过。**

## 11. 下一阶段依赖

Phase 3（SessionContext 请求级隔离）可直接依赖本阶段的 `workspace_for_session()` 和设备行 `workspace_id`；本阶段未修改 `core/agent.py`、`core/session_skills.py`、MCP Hub，避免越界。

## 12. Git Commit Hash

`cf7400660a2f4b363a81135b9050066f0914f8ee` — `feat(device): add workspace-scoped device registry`
