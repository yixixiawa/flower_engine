# 启动与功能点实测问题清单

> 实测时间：2026-12-24 19:01–19:05（GMT+8）
> 基线：`41f3575` + Phase 5 测试补充
> 实测方式：真实启动桌面端 `launcher.py`、真实 `McpHub` 连接 9 个 MCP 服务端、CLI/命令网关/知识库自检、VM 端口连通性探测
> 处置原则：首轮实测只登记问题与证据，按 FixPlan §7.9 计划外 P0/P1 先报告等待扩展授权；
> 后续用户已授权将 P1-01/P1-02 纳入下一阶段，修复与复测结果见 §4；
> 用户再授权 P2-01～04、P3-01～02 按同样方式整改，修复与复测记录见 §5；
> FixPlan7 三项（P1-03/P2-05/P2-06）整改见 §7；P2-01/P2-02 环境处理与实测暴露的
> P1-04（真实 LLM 调用回归）见 §8；FixPlan8 设备库存/MCP 复审见 §9。

## 1. 总览

| 编号 | 等级 | 类别 | 问题 | 状态 |
|---|---|---|---|---|
| P1-01 | P1 | 身份隔离 | MCP 手册/报告/知识工具在可信 session 为空时静默回退 `.current`，`export_workflow_report` 还会真实写盘 | 已修复 |
| P1-02 | P1 | 身份隔离 | `run_patrol_workflow` 空身份落到 `default` 而非拒绝 | 已修复 |
| P2-01 | P2 | 环境阻塞 | VM 在线但仅开放 Windows 服务端口，无 eNSP Telnet 2000-2005；台账 host 为历史 IP | **仍阻塞**（见 §8：全 4 网段无 Telnet；当前 VM 移至 192.168.183.151，`.env` 来宾凭据被拒，无法由宿主拉起 eNSP，待用户启动或更新凭据） |
| P2-02 | P2 | 环境阻塞 | 本地模型 / Ollama Embedding / 图像识别均未启动，对话与知识检索无法端到端验证 | **已解除**（见 §8：llama-server 8080 + Ollama 11434 已启动并冒烟；顺带发现并修复 P1-04） |
| P2-03 | P2 | 启动体验 | 7 个 MCP 服务端启动各打印 FastMCP 横幅 + 更新提示，stderr 约 12KB 冗余输出 | 已修复 |
| P2-04 | P2 | 性能 | 9 个 MCP 服务端串行启动，GUI 从打开到「就绪」约 8 秒 | 已修复 |
| P3-01 | P3 | 错误文案 | 拓扑分析工具缺身份且缺业务必填参数时，pydantic 校验先于 `require_session` | 已修复 |
| P3-02 | P3 | 数据一致性 | `data/device_inventory.json` 的 `devices` 为空，GUI/手册工具显示的 25 台来自 `device_access.json` 访问历史 | 已修复（口径拆分 + 显式迁移/归档 CLI） |
| P1-03 | P1 | CI | `sudo unshare` 子 Shell 裸 `python` 落到系统解释器，pytest 未启动（隔离验证步骤同根因） | 已修复（`d9a16fb`；本地验证通过，远端 CI 待推送后核对） |
| P2-05 | P2 | 生命周期 | `RequestContext` 重复活跃 request_id 复用 Event，迟到 release 可能误删新注册 | 已修复（`37f979e`） |
| P2-06 | P2 | 测试覆盖 | 26 个会话型 MCP 工具仅 12 个有动态空身份零副作用测试 | 已修复（`c00f602`，26/26） |
| P1-04 | P1 | 真实调用回归 | `stream_chat` 调 `_stream_once` 参数错位，`timeout` 收到布尔值 → 任何真实 LLM 请求 `ValueError: Timeout cannot be a boolean value` | 已修复（本轮，见 §8.3） |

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

## 5. P2-01～04 / P3-01～02 整改与复测记录

> 授权：用户「P2-01～04、P3-01～02 也按同样方式改完推送」。

### 5.1 P2-03 启动横幅冗余（已修复）

- **改动**：`mcp_tools/client.py:_child_env()` 为 stdio 子进程统一设置
  `FASTMCP_SHOW_SERVER_BANNER=false`、`FASTMCP_CHECK_FOR_UPDATES=off`；仅关闭 FastMCP
  横幅与版本更新提示，服务端真实异常与工具错误日志照常透传（不吞 stderr）。
- **证据**：真实 `McpHub` 3 轮（27 次服务端启动）stderr 共 6561 字节（约 2.2KB/轮，
  仅 `Starting MCP server` INFO 行），`FastMCP`/`Update available` 命中 0 次；
  单服务端实测 stderr 243 字节（原每服务端约 1.5KB 横幅）。

### 5.2 P2-04 串行启动耗时（已修复）

- **改动**：`McpHub.__aenter__` 用 `asyncio.gather(..., return_exceptions=True)` 并发建连，
  每个服务端独立 `AsyncExitStack`（异常即回收子进程），结果按 `self.servers` 原序回填；
  `_load_tools()` 同样并发拉取工具清单，保留 `failed_servers` 与
  `SERVER_TIMEOUT` / `TOOL_LIST_TIMEOUT`。
- **测试**：`tests/test_mcp_client_lifecycle.py` 新增
  `test_aenter_connects_servers_concurrently`（并发峰值 ≥ 2、失败隔离、顺序稳定）与
  `test_list_tools_is_concurrent`。
- **证据**：真实 9 服务端 3 轮建连耗时 `2.27 / 2.79 / 2.78 s`（原约 8 s）、33 工具、
  `failed_servers=[]`；`refresh_tools` 约 0.01 s。

### 5.3 P3-01 缺身份优先于参数校验（已修复）

- **改动**：`McpHub.call_tool` 在可信覆盖 `session` 后先执行
  `require_session(session, f"调用工具 {name}")`；空身份直接返回可读拒绝，不再下发到
  FastMCP/pydantic（缺 `device` 等必填参数时不会先报 `validation error`）。
  `_bootstrap.require_session` 文案在 `{action}` 后补空格，适配中英工具名混排。
- **测试**：新增 `tests/test_mcp_session_gate.py::test_missing_identity_precedes_pydantic_validation`
  （覆盖 `analyze_device_impact` / `analyze_link_impact` / `find_network_path` 的 `{}` 空参调用）；
  `test_identity_boundary.py` 更新为空身份不下发服务端；可信身份注入测试拆为
  「空身份零触达」与「非空覆盖伪造」两段。
- **证据**：真实 `McpHub.call_tool(<三工具>, {}, session="")` 均直接返回
  「缺少会话标识：调用工具 … 必须绑定具体会话…」，无 `validation error`。

### 5.4 P2-01 / P2-02 环境阻塞（未闭环，已固化只读自检）

- **结论**：两项均属环境前置条件未满足，不是代码缺陷，**不计为通过**。
- **改动**：新增只读自检 `tools/check_lab_env.py`（不启动服务、不改台账、不写盘）：
  - host 优先级 `--host` > `LAB_HOST` > `data/device_inventory.json.host`，同时列出访问历史 hosts；
  - 探测设备 Telnet 2000-2005 与本地 8080（llama-server）/ 11434（Ollama）；
  - 输出阻塞项与复测步骤，全就绪退出码 0、否则 1；`--json` 供脚本消费。
- **2026-12-24 20:26:47 实测（EXIT=1）**：目标 host `192.168.183.137`（台账），
  Telnet 2000-2005 全不可达；`llama-server`(8080) / `ollama`(11434) 未监听；
  访问历史 hosts 含 `10.0.0.51/52/54` 与 `192.168.183.137`。
- **复测步骤**：VM 内启动 eNSP 设备并开 Telnet（如 IP 变更用 `--host` 或 `LAB_HOST` 指定）；
  启动 `llama-server --jinja` 与 Ollama Embedding 后重跑 `python tools/check_lab_env.py`，
  再补端到端功能回归。
- **文档**：`docs/startup_and_auto_topology.md` §6 常见问题排查表新增两行。

### 5.5 P3-02 设备台账与访问历史口径（已修复）

- **根因补正**：`data/device_inventory.json` 的 `_说明` 明确 `devices` 留空是 2026-10-23
  起的刻意策略（sysname + 访问记录自动登记），不是数据损坏；问题是展示层只报
  「设备共 25 台」未说明来源，且没有迁移/归档入口。
- **改动**：
  - `core/device_registry.py` 新增只读 `inventory_summary()`（`inventory / access / total /
    access_only / inventory_only / inventory_host / access_hosts`）；
  - `mcp_tools/tools/list_device_manuals.py` 首行改为「设备共 N 台（种子台账 X 台 /
    访问登记 Y 台，去重后 Z 台）」；
  - 新增显式运维 CLI `tools/sync_device_inventory.py`：默认只读盘点；`--migrate-access`
    把访问历史里的 telnet 设备迁入台账（写前备份、多 host 拒绝并提示先归档）；
    `--prune-access` 仅归档移除指定工作区的访问历史（先备份、不硬删除）；
  - 尊重 `_说明` 策略，未自动改写 `data/` 下任何现有数据。
- **测试**：`tests/test_device_inventory_sync.py` 7 项（口径拆分、手册首行、只读盘点、
  迁移幂等与备份、多 host 拒绝、按工作区归档、CLI dry-run 不写盘）；
  `tests/test_check_lab_env.py` 4 项（回环探测、host 优先级与阻塞项、就绪判定、退出码/JSON）。
- **证据**：真实 MCP `list_device_manuals(session="verify-realc-01")` 首行
  「设备共 25 台（种子台账 0 台 / 访问登记 25 台，去重后 25 台）…」；
  `tools/sync_device_inventory.py` 只读盘点显示访问登记 25 条、hosts=`10.0.0.51/52/54` +
  `192.168.183.137`，提示多 host 迁移前需先归档。

### 5.6 验证命令与结果

| 检查 | 退出码 | 结果 |
|---|---|---|
| `.venv/Scripts/python.exe -m compileall -q core gui mcp_tools tools tests main.py` | 0 | 无编译错误 |
| 定向：`tests/test_mcp_session_gate.py tests/test_identity_boundary.py tests/test_mcp_client_lifecycle.py tests/test_device_inventory_sync.py tests/test_check_lab_env.py` | 0 | 44 passed |
| 全量：`.venv/Scripts/python.exe -m pytest`（唯一 `--basetemp`，含 integration） | 0 | 1022 passed, 1 skipped（52.30s） |
| 真实 MCP 复测 `output/_verify_p2p3.py`（未入库） | 0 | 9 服务端 / 33 工具 / 建连 2.27s / stderr 6561B（3 轮）/ P3-01 与 P1 空身份全部拒绝、零写盘 |

- **文档回写**：`docs/mcp_tools.md` 新增「客户端装配与身份门禁（P2-03/P2-04/P3-01）」与
  「设备清单来源口径（P3-02）」两节，并更新 `list_device_manuals` 行说明；
  `docs/startup_and_auto_topology.md` §6 / §8 同步自检脚本与台账口径。
- **证据留存（不入库）**：`output/p2p3_verify.json`、`output/p2p3_stderr.log`、
  `output/_verify_p2p3.py`。


---

## 6. CI 与请求取消注册表代码审查补充（2026-12-24）

> 审查基线：`main` HEAD `cee70abf77074ce691d8a4d020644de03a334e7c`。
> 审查方式：读取最新 workflow、`core/request_context.py`、MCP 门禁测试及对应 GitHub Actions 运行日志。
> 本节记录审查发现，不代表已实施修复。

### P1-03：CI 网络隔离子 Shell 使用了错误的 Python 解释器

- **状态**：已修复（`d9a16fb`）；本地 YAML/shell/参数传递验证通过，远端 Actions 待推送后核对（未授权推送前不写成 CI 已通过）；原 CI 运行失败。
- **证据**：GitHub Actions Run `51579666517` 的离线测试步骤执行：
  ```bash
  sudo unshare -n -- sh -c '
    ip link set lo up 2>/dev/null || true
    exec python -m pytest -m offline -v
  '
  ```
  日志实际报错：`/usr/bin/python: No module named pytest`。
- **根因**：依赖已通过 `actions/setup-python@v6` 对应解释器安装；进入 `sudo unshare` 后，sudo 的 PATH 环境重置使子 Shell 中的 `python` 解析为系统解释器，未找到测试依赖。
- **影响**：pytest 未真正启动，离线测试和后续命令安全网关步骤均未完成。不能将该次运行描述为测试用例失败，也不能判定业务回归通过。
- **建议**：在 sudo/unshare 之前通过 `command -v python` 固定解释器绝对路径，并将该路径作为参数传入隔离子 Shell；隔离内用该绝对路径执行 pytest。网络隔离探测步骤也应采用同一解释器来源。保留隔离生效检查，不得为了 CI 变绿而移除 `unshare -n`。
- **验收**：日志显示离线测试由 Python 3.14.11 对应解释器启动；pytest 实际执行并产生完整统计；后续命令安全网关步骤执行；完整 CI 运行成功。

### P2-05：RequestContext 未拒绝重复活跃 request_id

- **状态**：已修复（`37f979e`）。
- **位置**：`core/request_context.py::RequestContext.create()`、`release()`、`_CANCEL_EVENTS`。
- **证据**：当前注册使用 `_CANCEL_EVENTS.setdefault(rid, threading.Event())`。显式传入相同 request_id 的第二个活跃请求会复用同一个 Event；两个不同 session 的请求因此可能共享取消状态。任一请求释放时还可能移除另一个请求仍在使用的注册项。
- **影响**：取消 A 可能连带取消 B；A 的终态释放可能使 B 的取消查询失效。自动 UUID 路径不容易触发，但接口允许调用方传入 request_id，不能依赖调用者永远不重复。
- **建议**：在注册锁内原子检查并拒绝重复活跃 request_id；同时设计注册所有权校验，防止旧 context 的迟到/重复 release 删除后来复用同一 ID 的新注册。不要仅把 `setdefault` 改成普通赋值。
- **验收**：同 ID 第二次活跃创建明确失败；A/B 不共享 Event；旧 context 的迟到 release 不影响新注册；并发创建相同 ID 只有一个成功；不同 ID 的取消与释放互不影响。

### P2-06：MCP 会话门禁动态零副作用覆盖不完整

- **状态**：已修复（`c00f602`）；测试覆盖缺口，不是已确认的线上绕过漏洞；动态覆盖 26/26。
- **位置**：`tests/test_mcp_session_gate.py`。
- **证据**：
  - `test_all_session_tools_declare_session_and_gate` 对至少 26 个工具执行 AST 静态检查；
  - `SESSION_GATE_CASES` 当前只有 12 个工具进行参数化的空 session 零副作用动态测试。
- **影响**：静态检查只能证明函数源码包含 `require_session` 字样，不能严格证明它在截图、模型调用、文件写入、设备连接等副作用之前执行。
- **建议**：优先为全部 26 个会话型 MCP 工具建立统一动态门禁用例，逐工具 mock/spy 其第一项业务副作用；如部分工具不适合统一参数化，必须在清单中说明理由并提供等价测试。AST 检查可以保留作为辅助，不得替代动态行为测试。
- **验收**：每个会话型工具都有明确的动态覆盖记录；空 session 时返回稳定身份错误；业务副作用调用计数为 0；可信 session 覆盖伪造 session 的测试继续通过。

### Node.js 版本与框架适配说明

- 当前仓库为 Python 项目；审查到的仓库文件树未发现根目录 `package.json`、npm/pnpm/yarn lockfile、Vite/Webpack/TypeScript 项目配置。
- `actions/checkout@v6` 与 `actions/setup-python@v6` 是 GitHub Actions 自身的 JavaScript Action 版本，不等于项目已安装或使用 Node.js 26.15.1。
- 因此当前没有可供升级到 Node.js 26.15.1 的项目框架，也没有依据新增 Node 安装步骤。若未来引入 Node 项目，应再按其框架、依赖引擎范围和构建工具版本单独评估。
- 本次不把 Node 20 弃用警告误记为上述 CI 失败的根因。

---

## 7. FixPlan 7 整改与复测记录（§6 三项）

> 授权：用户「开始执行吧」（执行规划 `MD/shchedule/fixplan7_execution_plan.md`；推送需另行授权）。
> 完整验收见 `MD/reports/fixplan7_acceptance.md`。

### 7.1 P1-03 CI 隔离子 Shell 解释器（已修复，远端待核对）

- **改动（`d9a16fb`，仅 `.github/workflows/ci.yml`）**：进入 `sudo unshare` 前
  `PYTHON_BIN="$(command -v python)"`；隔离验证步骤改为
  `sudo unshare -n -- "$PYTHON_BIN" tools/verify_offline_env.py`（清单原只列 pytest 步骤，
  审计发现此步骤同样裸 `python`，一并修复）；离线测试步骤改为
  `sudo unshare -n -- sh -c '... exec "$1" -m pytest -m offline -v' sh "$PYTHON_BIN"`，
  并打印 host/guest 的 `sys.executable` 与 `--version`。保留 `unshare -n`、回环启用、
  `-m offline` 与退出码传递，不吞异常。
- **本地验证**：`yaml.safe_load` 通过（9 steps）；两步 `run` 脚本 `sh -n` 均通过；
  去掉 sudo/unshare 后本地执行脚本得到 `host exec` = `guest exec` = `.venv` Python
  3.14.11、`pytest 9.1.1`、EXIT=0；`env -i PATH=/usr/bin:/bin sh -c 'command -v python'`
  无输出，复现 sudo 精简 PATH 后裸 `python` 解析不到 pytest 的机理。
- **未闭环**：GitHub Actions 实跑（run ID 待推送后补）；不将本地静态验证写成 CI 通过。

### 7.2 P2-05 RequestContext 重复 ID 与注册所有权（已修复，`37f979e`）

- `_CANCEL_EVENTS` 值改为 `_Registration(token, event)`；`create()` 在 `_REGISTRY_LOCK`
  内原子查重 + 注册，重复活跃 ID 抛 `RequestIdConflictError(SessionError)`；
  `RequestContext` 增冻结字段 `_reg_token`（`repr=False, compare=False`，`replace()` 保留）；
  `release()`/`cancelled()` 用 token 身份校验，旧 context 迟到/重复 release 不影响同 ID
  新注册，旧 context `cancelled()` 不读新注册状态；`cancel_request(rid)` 语义不变
  （未知/已释放 no-op，不建孤儿；按 rid 作用于当前活跃登记，无代次 token，已写注释）。
- **新增测试 6 项**：活跃重复拒绝（含 `SessionError` 继承断言）、释放后复用拿到新 Event、
  迟到 release 不删新注册、旧 context cancelled 不串新注册、直接构造的 context 无所有权、
  8 线程并发同 ID 仅 1 个成功。
- 生产调用方未改；`test_workflow_*` / `test_cancel_registry_lifecycle` / `test_request_context`
  / `test_gui_identity_boundary` / `test_isolation_acceptance_matrix` 等全部通过。

### 7.3 P2-06 MCP 动态零副作用覆盖（已修复，`c00f602`，26/26）

- `SESSION_GATE_CASES` 12 → 26；新增 `COMMON_FORBIDDEN`（原 11 个目标 + `sessions_overview`
  + `list_sessions`）；每个工具声明最小合法参数与首个副作用 spy（`module:attr`），
  spy 目标不存在直接 fail；断言「缺少会话标识」+ `touched == []` 双证据
  （`capture_topology` 吞异常，故以 `touched` 为准）。
- 顺带补上原 12 个里**未真正挂 spy** 的三个设备入口：`check_telnet→device_conn.probe_tcp`、
  `exec_command→device_conn.open_serial`、`exec_telnet_command→device_conn.open_telnet`。
- 新增 `test_session_tool_catalog_matches_dynamic_cases`：AST 工具集合 == 动态用例集合，
  替换 `checked >= 26` 阈值；静态 `require_session` 检查保留为辅助。
- 动态测试未发现真实门禁缺口，未改任何 MCP 工具业务代码；例外项 0。
- **结果**：`tests/test_mcp_session_gate.py` 32 passed；全量 **1043 passed, 1 skipped**
  （52.86s，EXIT=0；基线 1022 passed + 1 skipped，本轮 +21）。

---

## 8. P2-01 / P2-02 环境处理与 P1-04 真实调用回归（2026-12-24 21:10–21:20）

> 授权：用户「P2-01/P2-02 的阻塞项也一起修了」。本节为真实施测，未执行项不计通过。

### 8.1 P2-02 已解除（llama-server + Ollama 启动并端到端验证）

- **启动动作**
  - llama-server：`core.llama_start.start_llama_server(require_vision=True)` 拉起
    `bin/llama-server.exe`，模型 `models/Qwen3.5-9B-Q4_K_M.gguf`，视觉投影
    `models/mmproj-BF16.gguf`，参数含 `--jinja`（项目硬约束）；日志 `logs/llama_server.log`。
  - Ollama：`D:/Ollama/ollama.exe serve`（11434），模型库已有 `nomic-embed-text:latest`。
- **实测证据**
  | 检查 | 结果 |
  |---|---|
  | `GET 127.0.0.1:8080/v1/models` | 200，capabilities 含 `multimodal` |
  | 直接对话 `/v1/chat/completions` | 200 |
  | 带 `tools` 请求（`--jinja`） | 200，返回 `tool_calls=[get_weather(city=广州)]` |
  | 图片输入（`assets/networkclaw.png`） | 200，返回图片描述（mmproj 生效） |
  | `llama_start.server_vision_state()` | `(True, '/props 中存在视觉相关字段（vision）')` |
  | `GET 127.0.0.1:11434/api/tags` | 200，含 `nomic-embed-text:latest` |
  | `search_knowledge(query='OSPF 邻居状态', top=2, session='env-verify-01')` | 返回实验 24「OSPF基本配置」知识片段（Ollama Embedding 链路可用） |
  | `tools/check_lab_env.py` | `llama-server 就绪；ollama 就绪`；仅剩 P2-01 阻塞项（EXIT=1） |
  | 应用层 `core.llm_client.chat_once('只回复两个字：就绪', timeout=120)`（修 P1-04 后） | `ok=True, provider=local, model=Qwen3.5-9B, content='就绪'`（5.5s） |
- **备注**：两个服务是本轮手动/后台启动，重启机器后需重新拉起：
  `python -m core.llama_start`（或桌面端自动拉起）与 `ollama serve`（或 Ollama 托盘程序）。

### 8.2 P2-01 仍阻塞（根因已定位，需用户环境动作）

- **Telnet 探测**：`192.168.183.0/24`、`10.0.0.0/24`、`192.168.234.0/24`、`192.168.118.0/24`
  与 `127.0.0.1` 的 `2000–2005` 全部无开放端口 → eNSP 设备未运行（或未开 Telnet）。
- **VM 位置变化**：`vmrun list` → `D:/virtual device\windows10\Windows Server 2019.vmx`；
  DHCP 租约 `192.168.183.151`（`WIN-F4681CRV50G`）；旧台账 host `192.168.183.137`
  ping 100% 丢失（已下线）。`192.168.183.151` 仅开 `135/139/445/5985`。
- **宿主机自动化入口失效**：`.env` 的 `VM_GU/VM_GP` 经 `vmrun listProcessesInGuest`
  返回 `Invalid user name or password for the guest OS`；SMB `\\192.168.183.151\IPC$`
  同凭据报系统错误 1326；同口令试 `Administrator` 亦被拒。因此 `tools/lab_up.py` /
  `tools/ensp_ctl.py` / `vm_*` 无法在来宾内拉起 eNSP，**本轮无法由宿主修复**。
- **待用户动作（任一）**
  1. 在 VM 内手动启动 eNSP、打开拓扑并开启设备（确认防火墙允许 2000–2005 入站），
     再跑 `python tools/check_lab_env.py` 复测；
  2. 或把当前 VM 来宾口令更新到 `.env` 的 `VM_GP`（账号改名同步 `VM_GU`），
     之后由 Agent 执行 `python tools/lab_up.py <实验号>` 全自动拉起；
  3. 确认后更新 `data/device_inventory.json.host` 与 `.env LAB_HOST` 到当前 VM IP
     （本轮未擅自改：137 已下线，151 为 DHCP 地址）。
- **状态**：环境阻塞，**未计为通过**。

### 8.3 P1-04 真实 LLM 调用参数错位回归（本轮发现并修复，`1c82cff`）

- **发现路径**：P2-02 服务启动后做应用层冒烟，`chat_once(...)` 报
  `ValueError: Timeout cannot be a boolean value`；堆栈
  `core/llm_client.py:561 → :417 _post_stream → requests.post(timeout=<bool>)`。
- **根因**：`stream_chat` 调 `_stream_once` 按 `(timeout, show_thinking, show_answer)`
  传位置参数，而 `_stream_once` 定义顺序是 `(show_thinking, show_answer, timeout)`；
  `timeout` 实际收到 `show_answer` 布尔值。引入自远端提交 `b1e0fcd`
  「对APIkey和页面样式进行优化」。既有测试都 monkeypatch `_post_stream`，未断言绑定关系。
- **影响**：**任何真实模型请求**（本地 / 云端）在发请求阶段即失败，GUI/CLI 对话全部不可用；
  此前因本地模型未启动、无真实调用测试，被环境问题掩盖。
- **修复**：`stream_chat` 改为关键字绑定 `show_thinking/show_answer/timeout/on_think/on_answer/state`；
  新增 `tests/test_model_fallback.py::test_stream_chat_binds_timeout_and_flags_in_order`。
- **复测**：`test_model_fallback.py + test_provider_fallback.py` 22 passed；
  `chat_once(...)` 返回 `ok=True / local / Qwen3.5-9B / '就绪'`；全量
  **1044 passed, 1 skipped**（53.51s，EXIT=0）。

---

## 9. 设备库存运维工具与 MCP 并发启动复审（2026-12-26）
> 注：远端原新增为 §7，合并时本地已有 FixPlan 7 的 §7/§8，故顺延为 §9；FixPlan 8 对应引用已同步。

> 审查基线：main 当前包含提交 cbb0d94583580261c31bae5155f3f651f76d7914。
> 审查范围：tools/sync_device_inventory.py、core/device_registry.py、mcp_tools/client.py、相关测试与 .github/workflows/ci.yml。
> 本节最初为代码审查登记；以下状态已按 FixPlan 8 实施结果回写（2026-12-26）。
> 下列「本轮结论」保留审查基线记录，不代表修复后的最终状态；真实 eNSP 设备、模型 API、
> GUI 端到端与远端 GitHub Actions 未在本次执行，不标记为通过；完整验收见
> `MD/reports/fixplan8_acceptance.md`。

### 本轮结论

- MCP 并发启动、失败隔离与服务端资源回收方向正确，保留现有实现。
- 设备库存归档 CLI 存在跨进程并发写丢失风险，备份覆盖保护与代码注释不符。
- 指定 --host 的迁移参数未参与候选生成，台账 host 为空时会得到空候选。
- CI 的 sudo unshare 仍使用裸 python，此前解释器路径问题仍未闭环。
- MCP 动态门禁覆盖、并发上限与模型 API 就绪检查列为后续完善项，不应与已确认的数据安全问题混为一谈。

### P1-04：设备访问历史归档未使用统一跨进程文件锁

- **状态**：已修复（`bec1e7f`、`07239e6`；本地定向测试与全量回归通过）。
- **位置**：tools/sync_device_inventory.py::prune_access()；写入方 core/device_registry.py::record_access()。
- **证据**：record_access() 在 file_lock(ACCESS_PATH), _LOCK 内执行读取、合并和写入；prune_access() 则独立读取 device_access.json、过滤后直接 _atomic_write()，没有使用同一跨进程文件锁。
- **风险场景**：归档进程读取旧数据后，另一个 MCP 子进程登记新设备并成功写入；归档进程再用旧快照覆盖文件，新登记记录会丢失。
- **修改要求**：归档读取、过滤、备份和替换必须在与 record_access() 相同的跨进程锁协议内完成；同时确认锁的重入语义，避免持锁后调用再次获取同一把锁的辅助函数。
- **验收**：使用多进程/独立进程模拟 record_access 与 prune_access 交错；归档目标工作区记录被移除，其他工作区记录保留，并发期间新登记记录不会丢失；异常退出不会留下半写文件。
- **修复记录**：`prune_access()` 读取、归一化、过滤、备份和写回全部置于 `file_lock(access_path)` + `reg._LOCK` 内（与 `record_access()` 保持同序）；`_atomic_write()` 使用唯一临时文件 + `os.replace`，失败清理临时文件；锁获取/读/备份/写失败均返回 `ok=False`，CLI 返回退出码 1。最终复跑暴露 Windows 冷启动锁文件初始化写入竞态：`core/file_lock.py` 在加锁前写 `0` 会被其他句柄的字节锁拒绝，导致线程掉锁；已由 `07239e6` 去除该初始化写入并仅在确实持锁时解锁。测试覆盖独立进程交错、多线程 `Barrier` 并发、其他工作区保留、并发新增不丢失、无效 JSON/锁获取失败/原子写失败及释放锁后恢复登记。

### P1-05：设备台账备份名称冲突时会覆盖旧备份

- **状态**：已修复（`1851b3e`；本地定向测试与全量回归通过）。
- **位置**：tools/sync_device_inventory.py::_backup()；调用方 migrate_access()、prune_access()。
- **证据**：当前目标名为 <原文件名>.bak.<stamp>，随后直接 dst.write_bytes(...)。同一 stamp 重复使用或时间戳粒度内重复执行时，会覆盖已存在的备份，与函数 docstring「不覆盖已有备份」不符。
- **修改要求**：备份必须使用不会覆盖已有文件的创建方式（例如独占创建），冲突时生成新唯一名称；备份创建失败必须中止后续破坏性写入；返回实际备份路径。
- **验收**：相同 stamp 连续执行两次不会覆盖第一份备份；原文件内容与每份备份内容可核对；模拟备份失败时原始数据文件保持不变。
- **修复记录**：`_backup()` 使用 `open(..., "xb")` 独占创建，冲突时顺延 `.1`/`.2` 并返回实际路径；写入后 `flush` + `fsync` 并回读核对字节，失败删除本次备份并抛错；`migrate_access()` 与 `prune_access()` 在备份失败时中止后续写入并返回明确错误。测试覆盖同 stamp 连续备份、已有备份不被覆盖、同 stamp 连续 migrate/prune、备份失败阻断、无操作不产生备份及正确备份路径。

### P1-06：CI 网络隔离步骤仍使用裸 Python 解释器

- **状态**：源码已修复（`d9a16fb`；本地静态与参数传递验证通过，远端 GitHub Actions 待推送后核对，不计为已通过）。
- **位置**：.github/workflows/ci.yml 中 sudo unshare -n -- sh -c 的离线测试步骤。
- **证据**：隔离子 Shell 仍通过 exec python -m pytest -m offline -v 调用解释器，没有将 actions/setup-python 安装的解释器绝对路径传入。此前 Run 51585803985 日志曾出现 /usr/bin/python: No module named pytest。
- **影响**：GitHub Actions 可能再次调用系统 Python，导致 pytest 未启动；这种失败不能计为测试用例失败或通过。
- **修改要求**：在 sudo/unshare 前固定 command -v python 的绝对路径，传入隔离子 Shell 并使用该路径执行 pytest；保留 unshare -n 网络隔离，不得用关闭隔离、跳过测试或 || true 绕过。
- **验收**：最新 push 对应的完整 CI 日志确认 Python 3.14.11 与预期 sys.executable 一致；pytest 实际启动并给出统计；后续命令安全网关步骤执行完成。
- **修复/复核记录**：FixPlan 8 Phase 0/3 复核确认当前 `.github/workflows/ci.yml` 已由 `d9a16fb` 修复，无需重复施工：进入 `sudo unshare -n` 前固定 `PYTHON_BIN="$(command -v python)"`，隔离验证与离线 pytest 均显式传入该绝对路径，打印 host/guest 解释器信息，保留 `unshare -n`、回环启用与 `-m offline -v`；本地 YAML 解析通过（9 steps，两步均含 `unshare -n` 与 `PYTHON_BIN`），`core.command_guard` 自检退出码 0。未 push，GitHub Actions 真实运行未执行；Linux network namespace 隔离检查无法在 Windows 本地替代执行。

### P2-07：--host 未参与设备迁移候选生成

- **状态**：已修复（`60a6b66`；本地定向测试与全量回归通过）。
- **位置**：tools/sync_device_inventory.py::plan()、migrate_access()。
- **证据**：migrate_access() 先调用 plan(inventory_path, access_path, workspace)，plan() 只按 entry.host == inventory.host 生成候选；之后才处理用户传入的 host。当 inventory 顶层 host 为空但用户明确传入 --host 时，候选在参数生效前已被过滤为空。
- **修改要求**：先解析并验证有效 host，再将其传入候选规划；不要在候选生成后简单补写顶层 host。明确处理访问历史多 host、显式 host 与台账 host 不一致的情况。
- **验收**：覆盖台账 host 为空且显式 --host、host 一致、host 冲突、多 host 访问历史、迁移幂等与迁移前后数据完整性。
- **修复记录**：新增 `_resolve_effective_host()`，`plan(..., host=)` 在生成候选前解析有效 host（显式 host 与台账 host 冲突时返回 `host_error` 并拒绝，不静默覆盖），`migrate_access()` 复用该结果并校验多 host 历史；候选按最终有效 host 过滤，普通 CLI 盘点只读且冲突返回退出码 1。测试覆盖空台账 host + 显式 host、一致、冲突、多 host 拒绝、非目标 host 不迁移、只读 plan 不写盘、迁移幂等与备份行为。

### P2-08：MCP 会话工具动态零副作用测试覆盖不足

- **状态**：已修复（`c00f602`、`b0d8742`；本地定向测试与全量回归通过）。
- **位置**：tests/test_mcp_session_gate.py。
- **证据**：当前 SESSION_GATE_CASES 仅列出 12 个工具进行动态空身份副作用断言；AST 静态检查扫描声明 session 的工具并检查 require_session 字符串，无法证明门禁实际先于副作用执行。
- **修改要求**：生成完整工具清单及副作用映射；为每个会话型工具增加动态空身份拒绝与副作用 spy/mock，无法统一测试的工具须记录不适用理由和等价验证。静态 AST 检查仅作为辅助。
- **验收**：工具清单与动态测试矩阵一一对应；空身份时业务副作用计数为 0；可信 session 覆盖伪造 session 的既有测试继续通过。
- **修复记录**：`tests/test_mcp_session_gate.py` 的 `SESSION_GATE_CASES` 已覆盖全部 26 个会话型工具，并以 `SessionGateCase` 显式记录 `session_param`、门禁位置、`first_side_effect`、动态测试位置、最小合法参数与补充 spy；`test_session_tool_catalog_matches_dynamic_cases` 将 AST 名单、签名与动态矩阵做集合/字段一致性断言。动态测试对空串、纯空白和省略参数三种空身份逐工具验证「缺少会话标识」且所有公共/首项副作用 spy 触达为 0；补充 `resolve_device` 等前置全局读取 spy，避免依赖真实数据命中后续函数。26/26 无例外项，未发现生产工具门禁缺口，未改 MCP 工具业务代码；可信 session 覆盖伪造 session 与缺身份优先于 pydantic 校验的既有测试保留。

### P2-09：MCP 服务端并发启动没有可配置的并发上限

- **状态**：未启动（FixPlan 8 Phase 6 条件性优化；Phase 0 复核无真实需求证据，不引入无依据上限）。
- **位置**：mcp_tools/client.py::McpHub.__aenter__()、_load_tools()。
- **证据**：当前通过 asyncio.gather(..., return_exceptions=True) 并发启动所有服务端。现有配置服务端数量为 9，尚无证据表明当前数量已造成资源问题。
- **修改要求**：先确认服务端数量增长规划与实际资源瓶颈；只有存在明确需求时才引入可配置 semaphore/并发上限。保留失败隔离、超时、原始顺序和 AsyncExitStack 资源回收语义。
- **验收**：并发峰值不超过配置值；失败服务端不阻断其他服务端；所有成功建立的资源在退出时释放；启动耗时有基准对比。
- **Phase 0 复核**：`mcp_tools/client.py` 当前通过 `asyncio.gather(..., return_exceptions=True)` 并发启动 9 个服务端，保留失败隔离、超时与 `AsyncExitStack` 资源释放；无服务端数量增长规划或资源峰值证据，按 FixPlan 8 要求不降低现有并发性能，不新增 semaphore。

### P3-03：实验环境检查仅探测模型服务 TCP 端口

- **状态**：未启动（FixPlan 8 Phase 6 可选增强；保留能力边界说明，当前不声称 API/模型已就绪）。
- **位置**：tools/check_lab_env.py。
- **证据**：当前对 llama-server 8080 与 Ollama 11434 进行端口可达性探测。TCP 端口开放只说明有服务监听，不能证明模型 API、模型加载或 Embedding 请求可用。
- **修改要求**：如用户需要端到端就绪状态，再增加可配置 HTTP 健康检查、Ollama 模型列表/Embedding 能力检查；区分「端口可达」「API 可用」「指定模型可用」。不得在只读自检中擅自启动或修改服务。
- **验收**：分别模拟端口关闭、端口开放但 HTTP 错误、API 正常但模型缺失、模型可用；输出状态清晰且退出码符合文档约定。
- **Phase 0 复核**：`tools/check_lab_env.py` 仍只做只读 TCP 探测，不启动服务、不修改台账；未立项增加 HTTP/API/模型就绪检查，报告与结论只说明端口可达性，不将 TCP 探测写成模型 API 可用。

### 审查边界与保留意见

- MCP 并发启动本轮代码未发现需要立即回退的缺陷；不建议因缺少并发上限而否定当前实现。
- device_registry.py 的访问登记与库存数据属于 workspace 级共享状态，不应机械拆成 session 级文件；本轮风险集中在归档工具与写入方未遵守同一跨进程锁协议。
- 审查阶段只检查代码与测试；FixPlan 8 已补多进程/多线程竞态测试、定向回归与全量 pytest，但仍未执行真实 eNSP 设备、模型 API 或 GUI 端到端验证，均不计为通过。
