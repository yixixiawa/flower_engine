# MCP 工具清单（33 个）

由 `mcp_tools/` 各服务端经 `@mcp.tool` 暴露，客户端 `mcp_tools/client.py`（McpHub）
负责装配与按名路由（**两个服务端不得定义同名工具**）。工具签名从源码 AST 提取，
更新方式：改完工具后重跑本文件末尾的生成命令。

**工具名冲突怎么发现**：

- 运行期：装配时 `McpHub._load_tools()` 逐个服务端拉工具清单，一旦发现跨服务端同名，
  会打印 `[MCP] 警告：工具名冲突 <工具名>（<原属主> 与 <新属主>），调用将路由到 <后注册者>`
  —— 即**后注册者覆盖前者**，同名工具会被路由到错误的服务端。
- 静态防线：`tests/test_mcp_servers.py` 里
  `test_no_duplicate_tool_names_across_servers` 断言跨服务端无重名，
  `test_mcp_client_detects_duplicate_names` 断言 client 源码里确有重名检测逻辑。

## 目录结构：一个工具一个文件

| 层 | 位置 | 职责 |
|---|---|---|
| 服务端入口 | `mcp_tools/<名字>_server.py` | **只做注册中心**：`mcp = FastMCP(...)` + `mcp.tool(fn)` 装配。被 client 以 stdio 拉起。 |
| 工具实现 | `mcp_tools/tools/<工具名>.py` | 一个文件一个工具，文件名 = 函数名 = 工具名。带 docstring（就是给模型看的描述）。 |
| 公共支撑 | `mcp_tools/tools/_*.py` | 下划线开头，不是工具：`_bootstrap`（路径引导/截断）、`_archive`（命令历史归档）、`_manual_common`（会话位置/手册截断）。 |

**为什么工具文件不带 `@mcp.tool`**：装饰器绑定在 mcp 实例上，会让工具无法脱离
MCP 运行时被调用。现在由注册中心 `mcp.tool(fn)` 装配，工具函数就是普通函数，
单元测试可直接 `from mcp_tools.tools.exec_command import exec_command` 调用。

**新增一个工具的完整步骤**：
1. 新建 `mcp_tools/tools/<工具名>.py`，定义同名函数（首行 `from mcp_tools.tools import _bootstrap`）；
2. 在对应 `mcp_tools/<服务端>_server.py` 里 import 并 `mcp.tool(fn)`；
3. `NetworkClaw.spec` 的 hiddenimports 加 `mcp_tools.tools.<工具名>`（否则打包后该工具丢失）；
4. 更新本文档与本文件末尾的生成命令输出；跑 `pytest tests/test_mcp_servers.py`（会校验文件/函数名/装配一致性）。

## telnet_server（Telnet 通道）

| 工具 | 签名 | 用途 |
|---|---|---|
| `check_telnet` | `(host, port=23, session='')` | 探测设备 Telnet 端口可达性（只读）；探测成功按会话所属工作区登记设备 |
| `exec_telnet_command` | `(command, host, username=.., password=.., port=23, enable_password=.., confirm=False, timeout=20, disable_paging=True, session=.., confirmation_token=.., session_mode=..)` | Telnet 登录并执行一条命令 |

**复合命令逐条审计/归档**：`command` 里用 `;` 或换行串联多条时，工具**逐条下发**，
且每条各自写一条 `command_audit.log` 与一条 `history.jsonl`（不再只记整串）。
中途某条异常即停，失败那条与剩余未执行的条目都记 `executed=false`（回显标注「未执行」），
复盘时能看清「下发了哪几条、各自结果如何」。授权裁决仍按整串**最高风险一次判定**
（`confirmation_token` 一次性，不能逐条消费）。

**归档失败不伪装成功**：归档异常时命令结论不变，但返回里会明示「部分历史归档失败」，
告警写入 `logs/archive_errors.log`（含 transport/target/session/命令前缀/异常类型）。
串口设备的目录名会加 `-serial` 后缀（`COM3` → `COM3-serial`）——`COM1-COM9`
是 Windows 保留设备名，直接当目录名会被 `safe_name` 拒收（曾导致串口历史静默丢失）。

## device_server（串口通道）

| 工具 | 签名 | 用途 |
|---|---|---|
| `list_serial_ports` | `()` | 列出本机可用串口（执行前先确认端口号） |
| `classify_command` | `(command)` | 判断命令风险等级，**不执行** |
| `exec_command` | `(command, port, baudrate=9600, confirm=False, timeout=20, disable_paging=True, session=.., confirmation_token=.., session_mode=..)` | 串口（Console）执行一条命令（复合命令同样逐条审计/归档，目录名 `COM3-serial`） |

**plan 模式只读硬闸**：`session_mode` 由 `run_agent`（客户端可信代码）按当前对话
模式强制注入并**覆盖模型传的任何值**。为 `"plan"` 时，任何被 `command_guard`
分级为 confirm/block 的命令在 `check()` 之前直接拒绝——不消费
`confirmation_token`、不连接设备，审计标注 `plan_mode_blocked`。这是
PLAN 模式「只读约束」的第二道闸（第一道是系统提示词），不依赖模型自觉。
| `recent_audit` | `(n=10)` | 查看最近命令审计记录 |

## template_server（知识 + 命令模板）

| 工具 | 签名 | 用途 |
|---|---|---|
| `query_command_template` | `(intent, vendor='', device_type='', top=5)` | 按厂商/设备类型/意图检索命令模板（数据源 `knowledge/command_templates.csv`） |
| `search_knowledge` | `(query, top=3)` | 通用知识库检索（向量库 `huawei_devices` 集合） |

## manual_server（设备手册，运行期自建）

**一个对话一套技能**：手册与命令历史按会话隔离存放，布局由用户指定——

```
session/<会话标识>/skill/<设备名>/SKILL.md          手册
session/<会话标识>/skill/<设备名>/history.jsonl     命令历史
session/.current                                   当前会话指针
```

「当前会话」由主程序开对话时写入 `session/.current`（GUI 切换会话也会更新）。
**MCP 会话身份硬约束（全局状态隔离 FixPlan §8，P1-01/P1-02 修复）**：
所有带 `session` 参数的 MCP 工具（含手册、命令、报告、巡检、知识、拓扑共 26 个）
统一由 `mcp_tools.tools._bootstrap.require_session` 强制非空；可信身份为空时直接
返回「缺少会话标识」，**绝不回退 `.current`、`default` 或全局路径，也不写盘**。
「留空＝当前对话」仅保留给显式 CLI 入口与 UI 展示层（`core.data_report`、
`core.device_manual._resolve_session`）。正常路径由 `McpHub.call_tool` 从冻结的
`RequestContext.session_id` 可信注入，并无条件覆盖模型伪造的 `session` 参数。
其他对话的设备记忆不会出现在这些工具里——这是刻意隔离。用户明确问「上次那个会话」时，
才用 `list_session_skills` 拿会话标识，再以 `session=` 参数显式跨会话只读。

| 工具 | 签名 | 用途 |
|---|---|---|
| `list_device_manuals` | `(session='')` | 列出**指定会话**的设备建档情况（手册/仅有历史/未建档，含地址与可查询写法）；首行带来源拆分「种子台账 X 台 / 访问登记 Y 台，去重后 Z 台」；session 必填 |
| `read_device_manual` | `(device, session='')` | 读某台设备的操作手册；`device` 可用名字或地址别名；`session` 由可信侧注入，可跨会话只读 |
| `create_device_manual` | `(device, vendor='', model='', address='', role='', login='', note='', transport='', host='', port=0, serial_port='', session='')` | 首次建档（先绑地址再建档；重名只在**同一工作区**判重，自动加端口后缀并告知实际名字）。**传了 transport=telnet + host 时会自动 Wiki 化**：抓 `display current-configuration` + 实测拓扑邻居 → 模型生成「拓扑关系 / 配置基线」写进手册；失败只降级不阻断 |
| `update_device_manual_section` | `(device, section, text, mode='append', title='', session='')` | 写入**指定会话**手册的指定小节；别名会规范化到设备名，未知设备拒绝新建；session 必填 |
| `recent_device_history` | `(device, n=10, session='')` | 某设备最近命令历史（自动记录）；接受名字/地址/端口，绑定前后的历史合并返回；session 必填 |
| `list_session_skills` | `(session='')` | 所有对话各自的设备技能分布（只读总览，回答「上次那个会话里」用）；session 必填，仅用于标注「当前对话」 |

**设备身份解析（区分设备的关键）**：手册与历史都按「设备名」落目录
（`session/<sid>/skill/<名>/`），而同一个设备有很多写法：用户口头名、登记名、
`host:port`、端口号、`COM3`、以及没绑名字时由地址生成的 `192.168.1.1_2001`。
`core/device_registry.resolve_device()` 是唯一解析入口：

- 命中顺序：设备名（大小写不敏感）→ `host:port` → 别名 → host → 模糊包含；
- **歧义不猜**：同一个 host 下多台设备时返回候选并拒绝执行，绝不把别人的历史当这台的经验；
- 解析成功后，`recent_device_history` 会把该设备**全部别名目录**的历史按时间合并——
  绑定名字之前那段记录（常常正是「第一次是怎么配的」）不会丢；
- `bind_name()` 遇到同名（另一个地址已占用）会自动加 `-<端口>` 后缀并返回实际名字，
  调用方必须用返回值建档，否则手册与历史会分裂成两个目录；
- 只有历史没有手册的设备也会出现在 `list_device_manuals` 里（否则模型会以为没接触过）。

**手册为什么不进向量库**：按会话隔离后，塞进全局索引会出现两个问题——切换会话后
旧会话的手册仍会被检索出来（正好破坏隔离）；每次切换都重建索引又是「先删后建」，
期间检索会拿到空库。因此手册改为「当前会话摘要直注系统提示词 + 按需读全文」，
运行日志摘要同样只取当前会话。详见 `docs/knowledge_base.md`。

## report_server（工作流数据报告，跑完就导出）

把**一轮工作流**（会话 → 设备 → 逐轮调用 → 命令 → 验收）汇总成一份自包含报告。
数据来自三处只读源：会话技能目录（手册 + 命令历史）、运行日志（LLM/工具调用 + 事件）、
实验报告（`data/lab_reports/`）。MCP 入口 `session` 必填（客户端可信注入，空身份直接拒绝，
不会误把别的会话写盘）；只导出/统计 `session` 对应的会话，其他对话只报数量、不搬内容。
CLI 可直接运行 `python -m core.data_report`，留空才回退当前指针。

| 工具 | 签名 | 用途 |
|---|---|---|
| `export_workflow_report` | `(session='', format='md', days=3)` | 导出**指定会话**的完整报告：总览 + 每台设备手册与命令序列 + 逐步工具调用（含回显，超长裁剪）+ 过程事件 + 实验报告全文；`format` = md/json/both；session 必填 |
| `workflow_report_overview` | `(session='')` | 只出统计摘要（不落盘）：设备/手册/命令/模型调用/工具调用次数；session 必填 |
| `list_report_sessions` | `(session='')` | 列出可导出报告的会话（本会话 + 其他对话）；session 必填，仅用于标注「当前对话」 |

落盘：`data/data_reports/<时间戳>-<会话>.md` 与 `.json`（JSON 只存结构化数据 + 实验报告路径）。
CLI：`python -m core.data_report [--session ... --format ... --days ... --list]`。
批量实验（`tools/lab_run_agent.py`）每实验收尾**确定性自动导出**一次，失败不影响实验。

## workflow_server（网络自动化巡检，Phase 9）

执行**只读巡检工作流**：台账 → 连通性 → 基础信息 → 配置采集 → 配置 Diff → 拓扑检查 →
报告。步骤依赖固定在 `core/workflow_patrol.py`，模型只决定跑哪些设备，不临场编排顺序。

安全边界：工作流每个动作都要过 `core.workflow_risk`（L0 只读直接执行、L2 需绑定参数的
一次性审批、L3/UNKNOWN 直接拒绝）；命令执行前再逐条过 `core/command_guard`（非 `allow` 级即拦截）。
执行记录落 `core.workflow_types` 的状态机，报告只读终态——**失败/未执行不会被写成成功**。

| 工具 | 签名 | 用途 |
|---|---|---|
| `run_patrol_workflow` | `(devices='', session='', timeout=900)` | 跑一次只读巡检，返回逐步结论与报告路径；`devices` 逗号分隔（留空=本工作区全部）；`session` 必填，空身份拒绝执行、不落到 `default` |

落盘：`data/workflow_reports/<workflow_id前12位>-<时间戳>.md` 与 `.json`（不入库）。
审批凭据：`data/workflow_approvals/<token>.json`（一次性、绑定动作+参数摘要+作用域，10 分钟过期）。

P11-02 执行语义：超时/取消会请求协作退出并立即停止等待；线程仍未退出时，
步骤记录为 `execution_state=termination_requested`、`termination_confirmed=false`，
不会声称已彻底终止。迟到结果一律丢弃，配置快照落盘前在锁内再次检查取消。
工作流失败、取消或整体超时后，只有 `action=report` 且 `run_on_skipped=true` 的
收尾步骤可以执行；报告随后用最终状态覆盖草稿。非 report 动作不能借此标志在中止后执行。

## topology_server（拓扑泛洪发现）

| 工具 | 签名 | 用途 |
|---|---|---|
| `discover_topology` | `(workers=4, timeout=25.0, roots='', save=True, devices='', session='')` | 泛洪探测各设备（LLDP/CDP/MAC/ARP），推导连线与上下级并出 Mermaid 图 |
| `load_discovered_topology` | `(session='')` | 读取上次发现结果（不重新探测） |
| `topology_summary` | `(session='')` | 紧凑摘要（层级 + 链路 + 上下级），适合直接进上下文 |
| `topology_mermaid` | `(direction='TD', session='')` | 只返回 Mermaid 图源码 |

**会话隔离（Phase 4）**：以上工具均带 `session` 参数（客户端可信注入、模型伪造值被强制覆盖）。
快照读写按 `session/<sid>/topology_discovered.json` 隔离；无 session（CLI/旧调用）回落全局
`data/topology_discovered.json`。`discover_topology` 的设备池按 session 反查工作区取，不读全局清单。

**为什么是「泛洪」**：维护手写的 `topology_notes` 会过期，而设备自己知道邻居是谁。
逐台把 LLDP 邻居表 / MAC 地址表 / ARP 表读出来，就能把「谁连着谁、谁是上级」
从人工记录变成实测事实。

**只读保证**：这些工具只下发 `display` / `show` 开头的命令，全部命中
`command_guard` 的 `allow` 级，**不修改任何配置**，因此模型可自行调用无需用户确认
（回归测试 `tests/test_topology_flood.py::test_all_flood_commands_are_readonly` 守住）。

**与视觉识读的区别**：`vision_server` 的 `capture_topology` / `get_topology_snapshot`
是"看图猜的"；本服务端是"设备自己报的"。两者都会注入 prompt，
`core/agent.py` 明确要求**冲突时以实测为准**。

## topology_analysis_server（拓扑分析，Phase 10）

在**已有快照**上做推理：影响范围、路径、冗余、变更对比。
全部只读离线——不连设备、不下发命令；数据只来自 `core.topology_facts.load_facts(session)`，
即本会话自己的快照，没有就报没有（不回落全局快照）。

分析前的数据校验走 `core.topology_validate`：session/workspace 缺失或不匹配、
v1 裸快照、过期 >7 天属于**阻断**（拒绝给结论）；重复节点、孤立节点、缺接口、
未知链路证据、方向证据不足、时间未知、超过 24 小时属于**提示**（结论降级并注明）。
正常运行模式要求 session 与 workspace 精确匹配；旧数据先走 `TopologyRepository.migrate_legacy`，
不能绕过归属校验直接分析。

| 工具 | 签名 | 用途 |
|---|---|---|
| `validate_topology` | `(session='')` | 校验快照可用性（阻断/提示两档） |
| `analyze_device_impact` | `(device, session='', max_hops=3)` | 设备失效影响：已确认 / 推测 / 无法判断 |
| `analyze_link_impact` | `(a_device, b_device, session='')` | 链路中断影响：两端断连 + 被切走设备 |
| `find_network_path` | `(source, target, session='', avoid='')` | 逐跳路径（可绕开指定设备） |
| `analyze_redundancy` | `(session='', focus='')` | 单点故障 / 链路备份 / 过度依赖 / 分区风险 |
| `compare_topology_snapshots` | `(session='')` | 当前快照 vs 上一份归档（设备/链路/端口/VLAN/网段） |

结论纪律：

- **不把推测说成确定**：LLDP/CDP 邻居 = 已确认；MAC 推导、层级下级、移除后失联 = 推测；
  缺接口回显、无链路、唯一根 = 无法判断。链路缺 `evidence` 时按 `unknown/low` 处理，
  即使原记录写了 `confidence=high` 也会被证据类型压回低置信。
- **方向未知不猜上下游**：`roots()` 只返回有父子证据支持的根；无父节点链/环返回空。
  影响分析仍给出 `components_before/components_after`，但 `direction_unknown` 时
  `cut_off` 必须为空，不能把连通分量另一侧称为“下游”。
- **两条边 ≠ 有效冗余**：替代路径若经过单点设备会标 `risk`；
  含 MAC 推导或未知证据路径标「待验证」；不做 STP/路由判断（未采集配置与流量）。
- 变更比较的基线来自 `session/<sid>/topology_history/`（每会话归档、同样快照去重、
  保留 12 份），首次调用建立基线，删会话时随会话清理。

## vision_server（视觉）

| 工具 | 签名 | 用途 |
|---|---|---|
| `vision_ready` | `()` | 检查 llama-server 是否已加载 mmproj |
| `list_local_images` | `(directory='', limit=20)` | 列出可用图片 |
| `analyze_topology_image` | `(image_path, question='')` | 识读拓扑图：设备/连接/IP/风险点 |
| `capture_topology` | `(keyword='', force=False, session='')` | 自动截取 eNSP/VMware 窗口并识读 |
| `get_topology_snapshot` | `(session='')` | 读取最近一次巡检快照（瞬时返回） |

**会话隔离（Phase 4）**：巡检快照按 `session/<sid>/topology_snapshot.{json,md}` 隔离，
无 session 回落全局 `data/topology_snapshot.*`。`session` 由客户端可信注入。

## internet（联网搜索）

| 工具 | 签名 | 用途 |
|---|---|---|
| `search` | `(query, limit=5)` | open-websearch 网络搜索 |

## 客户端装配与身份门禁（P2-03 / P2-04 / P3-01）

- **P2-03 横幅/更新提示关闭**：`McpHub` 拉起 stdio 子进程时在 `_child_env()` 统一设置
  `FASTMCP_SHOW_SERVER_BANNER=false` 与 `FASTMCP_CHECK_FOR_UPDATES=off`，去掉 9 个服务端
  各自的 FastMCP ASCII 横幅与版本更新提示（原 stderr 约 12KB）；服务端真实异常与工具错误
  日志照常透传，不吞 stderr。
- **P2-04 并发启动**：`McpHub.__aenter__` 用 `asyncio.gather` 并发建连各服务端，
  `_load_tools()` 并发拉取工具清单，总耗时从串行累加降为最慢一个；仍按 `servers` 原始
  顺序回填客户端与工具，单个服务端失败只记入 `failed_servers`，不影响其他服务端。
- **P3-01 身份门禁先于参数校验**：`McpHub.call_tool` 对带 `session` 参数的工具先执行
  `require_session(session, "调用工具 <名>")`；可信 session 为空时直接返回可读拒绝文案，
  不再下发到 FastMCP/pydantic 做参数校验（缺 `device` 等业务必填参数时不会先报
  `validation error`）。模型伪造的 `session` 仍被可信值无条件覆盖。

## 设备清单来源口径（P3-02）

`data/device_inventory.json` 的 `devices` 允许为空（当前策略：sysname + 访问记录自动登记）。
`list_device_manuals` 首行按 `device_registry.inventory_summary()` 展示「种子台账 X 台 /
访问登记 Y 台，去重后 Z 台」，不再只报总数。需要把访问历史迁入台账或归档时使用显式 CLI
（默认只读、写前备份、不硬删除）：

```bash
python tools/sync_device_inventory.py                      # 只读盘点（默认）
python tools/sync_device_inventory.py --migrate-access     # 迁入台账（备份 device_inventory.json）
python tools/sync_device_inventory.py --prune-access       # 归档并移除该工作区访问历史
```

## 安全约定（与工具强相关，必读）

- 所有执行类工具走 `core/command_guard` 三级裁决：
  `allow`（display/show/ping 等只读）/ `confirm`（配置类，**未匹配即归此类**；
  须用户同意后带 `confirm=true` 重调）/ `block`（undo/no/shutdown/reset/save 等，硬拦）；
- 多命令（`;`/换行）按最高风险等级统一裁决；每次裁决写 `logs/command_audit.log`；
- 连接参数（IP/端口/账号密码）必须由用户提供，提示词禁止模型臆造；密码不落盘。

## 重新生成

工具实现在 `mcp_tools/tools/*.py`（不是服务端文件），所以从 tools/ 目录扫：

```bash
python - <<'PY'
import ast, pathlib
for f in sorted(pathlib.Path('mcp_tools/tools').glob('*.py')):
    if f.name.startswith('_'): continue          # 公共支撑，不是工具
    for n in ast.walk(ast.parse(f.read_text(encoding='utf-8'))):
        if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name == f.stem:
            print(f"{f.stem}|({ast.unparse(n.args)})|{(ast.get_docstring(n) or '').strip().splitlines()[0]}")
PY
```
