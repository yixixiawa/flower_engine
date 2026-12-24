# 启动与功能点实测问题清单

> 实测时间：2026-12-24 19:01–19:05（GMT+8）
> 基线：`41f3575` + Phase 5 测试补充
> 实测方式：真实启动桌面端 `launcher.py`、真实 `McpHub` 连接 9 个 MCP 服务端、CLI/命令网关/知识库自检、VM 端口连通性探测
> 处置原则：首轮实测只登记问题与证据，按 FixPlan §7.9 计划外 P0/P1 先报告等待扩展授权；
> 后续用户已授权将 P1-01/P1-02 纳入下一阶段，修复与复测结果见 §4。

## 1. 总览

| 编号 | 等级 | 类别 | 问题 | 状态 |
|---|---|---|---|---|
| P1-01 | P1 | 身份隔离 | MCP 手册/报告/知识工具在可信 session 为空时静默回退 `.current`，`export_workflow_report` 还会真实写盘 | 已修复 |
| P1-02 | P1 | 身份隔离 | `run_patrol_workflow` 空身份落到 `default` 而非拒绝 | 已修复 |
| P2-01 | P2 | 环境阻塞 | VM 在线但仅开放 Windows 服务端口，无 eNSP Telnet 2000-2005；台账 host 为历史 IP | 环境待配置 |
| P2-02 | P2 | 环境阻塞 | 本地模型 / Ollama Embedding / 图像识别均未启动，对话与知识检索无法端到端验证 | 环境待启动 |
| P2-03 | P2 | 启动体验 | 7 个 MCP 服务端启动各打印 FastMCP 横幅 + 更新提示，stderr 约 12KB 冗余输出 | 待授权 |
| P2-04 | P2 | 性能 | 9 个 MCP 服务端串行启动，GUI 从打开到「就绪」约 8 秒 | 待授权 |
| P3-01 | P3 | 错误文案 | 拓扑分析工具缺身份且缺业务必填参数时，pydantic 校验先于 `require_session` | 待授权 |
| P3-02 | P3 | 数据一致性 | `data/device_inventory.json` 的 `devices` 为空，GUI/手册工具显示的 25 台来自 `device_access.json` 访问历史 | 观察项 |

## 2. 逐项详情

### P1-01：MCP 手册/报告/知识工具空身份回退 `.current` 并写盘

- **证据**：真实 `McpHub.call_tool(..., session="")` 实测：
  - `workflow_report_overview` → `会话：d80f2ebbd4a6（当前对话）`
  - `export_workflow_report` → `已导出会话「d80f2ebbd4a6」的工作流报告`，真实生成 `data/data_reports/20261224_190421-d80f2ebbd4a6.md`
  - `list_device_manuals` → `设备共 25 台，本会话已建档 0 台（当前会话 d80f2ebbd4a6，目录 session/d80f2ebbd4a6/skill/）`
  - `read_device_manual` / `recent_device_history` → `当前会话里设备「SW1」…`
  - `search_knowledge` → `build_knowledge_index(session_id="")` 后检索（仅因 Ollama 未启动失败）
- **根因**：这些工具沿用「留空＝当前对话」的 CLI/展示兼容设计，`core/data_report.py:128-144` `collect()` 空 session 回退 `session_skills.current()`；`core/data_report.py:324` `export()` 同口径；`core/device_manual.py:74-85` `_resolve_session("")` 回退 `ss.current()`。MCP 服务端作为独立请求入口，在可信身份为空时未拒绝。
- **冲突**：`MD/shchedule/global_state_isolation_fixplan.md` §8「禁止空 session 静默回退到 default、`.current`、环境变量或全局快照（显式 CLI 兼容入口除外）」。
- **文件:行号**：`mcp_tools/tools/workflow_report_overview.py:13-29`、`mcp_tools/tools/export_workflow_report.py:11-32`、`mcp_tools/tools/list_device_manuals.py:24-58`、`mcp_tools/tools/read_device_manual.py:11-35`、`mcp_tools/tools/recent_device_history.py`、`mcp_tools/tools/search_knowledge.py:16-35`、`core/data_report.py:128-144,324`、`core/device_manual.py:74-85`。
- **建议**：对 MCP 服务端入口统一加 `_bootstrap.require_session(session, "<工具名>")`，把「留空＝当前对话」限制在显式 CLI 入口与 UI 展示层；或在可信注入层对本批带 session 的工具强制要求非空。需先确认用户是否接受「MCP 工具不再支持留空查当前会话」的契约变化。

### P1-02：`run_patrol_workflow` 空身份落到 `default`

- **证据**：`run_patrol_workflow` 空 session 实测返回 `巡检结论：部分完成（工作区 default / 会话 default）`。
- **根因**：`mcp_tools/tools/run_patrol_workflow.py:38` 直接把 `str(session or "")` 传给 `workflow_patrol.run_patrol()`，后者 `build_spec()`（`:71`）与 `run_patrol()`（`:113`）未校验身份，`core/request_context.py:101` 的 `create()` 把空 session 落 `default`。
- **冲突**：同 P1-01，且巡检会写运行日志/报告到 `default` 会话目录。
- **建议**：在 `run_patrol_workflow` 前置 `require_session`；`RequestContext.create()` 的 `default` 兼容仅限显式 CLI/测试调用（见执行规划 §3.3）。

### P2-01：VM 在线但无 eNSP Telnet 端口，设备台账 IP 过期

- **证据**：
  - `arp -a`：VMnet8 活跃主机 `192.168.183.151`；`ping` 通（<1ms）。
  - 端口扫描（1–1024、2000–2020、常用服务端口）：仅开放 `25, 110, 135, 139, 143, 445`（Windows 服务），无 `2000-2005`。
  - `check_telnet(192.168.183.151, 2000)` → `[WinError 10061] 由于目标计算机积极拒绝`，带排查建议（降级正常，不崩溃）。
  - `data/device_inventory.json` 的 `host` 仍为 `192.168.183.137`，`devices: []`；`data/device_access.json` 有 25 条 `192.168.183.137:2000+` 历史访问记录。
- **影响**：无法做真实设备登录、命令下发、拓扑泛洪、GUI 自动巡检的端到端验证；这些功能点标记为**环境阻塞，未执行**，不计为通过。
- **建议**：确认 VM 内 eNSP 是否已启动设备并开启 Telnet，更新 `device_inventory.json` 的 `host` 与 `LAB_HOST`，再复测设备链路。

### P2-02：本地大模型 / Ollama Embedding / 图像识别未启动

- **证据**：
  - GUI 服务状态栏红项：`本地模型 未启动`、`Ollama 向量 Ollama Embedding`、`图像识别 不可用`。
  - `netstat -ano`：无 `8080`（llama-server）、`11434`（Ollama）监听。
  - `search_knowledge` → `RuntimeError: Ollama Embedding 服务不可用（http://127.0.0.1:11434）`，降级文案可读、未崩溃。
- **影响**：对话推理、向量知识检索、截图识图/视觉巡检无法端到端验证。
- **建议**：启动 llama-server（`--jinja`，项目硬约束）与 Ollama（`nomic-embed-text`），再执行端到端功能回归。

### P2-03：MCP 服务端启动横幅冗余

- **证据**：GUI 启动 stderr 约 12.5KB，7 个服务端各打印一次 FastMCP 4.0.5 ASCII 横幅与 `Update available: 4.2.11` / `Run: pip install --upgrade fastmcp` 提示。
- **根因**：FastMCP 启动默认 banner 与版本检查提示未关闭；服务端以 stdio 子进程方式由 GUI 拉起，stderr 直接透传到终端。
- **建议**：在服务端创建 `FastMCP(...)` 时关闭 banner/通知（若 FastMCP 提供开关），或在 `_transport_spec` 层收敛子进程 stderr（保留错误日志，不吞异常）。

### P2-04：MCP 服务端串行启动耗时约 8 秒

- **证据**：启动 stderr 时间戳从 `19:01:41` 到 `19:01:48`，9 个服务端逐个启动；GUI 第一张截图状态栏为「连接 MCP 服务… / 0 个工具」，第二张（约 8 秒后）才变为「33 个工具 / 就绪」。
- **根因**：`McpHub.__aenter__()` 对 `self.servers` 逐个 `await asyncio.wait_for(Client(...))`（`mcp_tools/client.py` 生命周期段）。
- **建议**：改为并发建连（`asyncio.gather`），保留逐服务端失败记录 `failed_servers` 与超时控制；不影响身份隔离语义。

### P3-01：缺身份且缺业务必填参数时参数校验先于身份拒绝

- **证据**：`McpHub.call_tool("analyze_device_impact", {}, session="")` 返回 `[工具返回错误] 1 validation error for call[analyze_device_impact]`；补齐 `device="SW1"` 后正确返回「缺少会话标识：分析设备影响必须绑定具体会话…」。另两个工具 `analyze_link_impact`、`find_network_path` 同理。
- **根因**：`session` 带默认值 `""`，而 `device` / `a_device,b_device` / `source,target` 为必填；FastMCP/pydantic 在函数体 `require_session` 之前完成参数校验。
- **建议**：若要求「缺身份优先于一切参数错误」，可将 `session` 设为必填（由可信注入层恒提供）；否则当前行为可接受（身份拒绝仍会在补齐参数后触发，且不会读全局）。

### P3-02：设备台账与访问历史不同步（观察项）

- **证据**：`data/device_inventory.json` 中 `devices: []`；`data/device_access.json` 有 25 条访问记录；`list_device_manuals` 显示「设备共 25 台」。
- **根因**：设备身份列表由 `device_registry.identities()` 合并台账与访问历史推导，历史访问记录仍在。
- **建议**：如期望台账为唯一设备真值源，需提供清理/迁移访问历史的工具；当前行为不导致会话串味，暂列观察项。

## 3. 已验证通过的功能点（对照）

| 功能点 | 实测结果 |
|---|---|
| 桌面端启动与欢迎页 | ✅ 窗口标题正确、欢迎页/历史/侧边栏/状态栏正常渲染 |
| 7 个 MCP 服务端注册 | ✅ 33 个工具全部就绪，`failed_servers=[]` |
| 命令模板规则检索 | ✅ `query_command_template` 命中 5 条 OSPF 相关命令 |
| 命令安全分级 | ✅ `display version` 允许；`undo vlan 10` / `reboot` / `reset saved-configuration` 拦截 |
| 拓扑类 MCP 缺身份拒绝 | ✅ 9 个工具全部返回可读身份拒绝，截图/模型/写盘均未发生 |
| MCP 可信身份覆盖伪造 | ✅ 可信 A 覆盖伪造 B；可信空覆盖伪造 B 并拒绝 |
| 串口枚举 | ✅ 发现 COM1（本机虚拟串口） |
| CLI 与知识库一致性 | ✅ `--help` 正常；57 个实验 `mismatched=0` |
| 失败降级 | ✅ Ollama 不可用、Telnet 拒绝均返回可读建议，未崩溃 |

## 4. P1-01 / P1-02 修复与复测记录

> 授权：用户「P1-01/P1-02 纳入下一阶段，先改再推送」。

- **统一门禁**：`mcp_tools/tools/_bootstrap.py:require_session()` 文案扩展为禁止回退
  「当前对话 / default / 全局路径」；全部 26 个带 `session` 参数的 MCP 工具入口前置
  `require_session`，覆盖手册、命令执行、报告、巡检、知识、拓扑六大类。
- **P1-01 消除 `.current` 读与写盘**：
  - `workflow_report_overview`、`export_workflow_report`、`list_device_manuals`、
    `read_device_manual`、`recent_device_history`、`search_knowledge`、
    `create_device_manual`、`update_device_manual_section`、`check_telnet`、
    `exec_command`、`exec_telnet_command` 空身份直接拒绝；
  - `create_device_manual` / `update_device_manual_section` 的文案 `where()` 改为
    `where(session)`，工具执行路径不再读 `session_skills.current()`；
  - `list_report_sessions` / `list_session_skills` 补 `session` 参数与门禁，
    「← 当前对话」标记改为 `s["sid"] == session`，不再调用 `.current()`。
  - `core/data_report.collect/export` 与 `core/device_manual._resolve_session` 的空身份
    回退仅保留给显式 CLI 与展示层，注释同步澄清。
- **P1-02 消除 `default` 巡检落盘**：`run_patrol_workflow` 前置 `require_session`，
  空身份不再调用 `workflow_patrol.run_patrol()`，不会生成 `default` 会话巡检报告。
- **测试**：新增 `tests/test_mcp_session_gate.py`（静态门禁覆盖 + 12 个工具空身份零副作用
  + `.current` 污染防护 + 总览工具 + 可信覆盖伪造）；迁移 3 个存量测试文件的 26 处旧契约
  （显式传 `session`）；定向 84 项全绿、全量回归通过。
- **文档**：`docs/mcp_tools.md` 同步 MCP 会话身份硬约束与各工具签名；
  首轮实测误写的 `data/data_reports/20261224_190421-d80f2ebbd4a6.md` 已从工作区移出至
  `output/p1_01_repro_export_d80f2ebbd4a6.md` 作为证据留存，不入库。
