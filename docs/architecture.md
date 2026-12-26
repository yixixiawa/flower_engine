# flower_engine 架构

一句话：**本地大模型 + RAG + MCP 工具，面向网络设备（华为 eNSP 实验环境）的
配置代理与批量陪跑系统**。端到端链路：本地/云端 LLM 通过 MCP 工具 Telnet/串口
登录设备下发命令，命令过安全网关，全程留痕，实验结果导出为微调数据。

## 1. 总体结构

```mermaid
flowchart TB
    subgraph 入口
        MAIN[main.py 唯一入口/异步]
        GUI[gui/ PyQt6 桌面端]
        CLI[launcher.py --cli]
    end

    subgraph core 核心层
        LS[llama_start<br/>llama-server 生命周期]
        LC[llm_client<br/>唯一 LLM 调用出口]
        PR[providers<br/>模型提供方注册表]
        AG[agent<br/>工具调用循环]
        RAG[rag / template_search<br/>知识检索]
        OI[ollama_interface<br/>向量库唯一出口]
        VIS[vision / parallel / screen_capture<br/>识图与多模态编排]
        DG[command_guard<br/>命令安全网关]
        DC[device_conn<br/>串口/Telnet 唯一连接出口]
    end

    subgraph mcp_tools["mcp_tools/（MCP 服务端 + 客户端）"]
        HUB[client.py McpHub]
        TS[telnet_server]
        DS[device_server 串口]
        TPL[template_server 知识+模板]
        MAN[manual_server 设备手册]
        RPT[report_server 工作流报告]
        VS[vision_server]
    end

    subgraph 外部
        DEV[eNSP 设备<br/>AR2220 / S5700 ...]
        VM[VMware 实验机<br/>192.168.1.179]
        OLL[Ollama :11434<br/>nomic-embed-text]
        LLS[llama-server :8080<br/>Qwen3.5 GGUF + mmproj]
        DS2[DeepSeek API<br/>deepseek-flash / deepseek-pro]
    end

    MAIN --> LS & OI & HUB
    GUI & CLI --> MAIN
    PR --> LC
    LC --> LLS & DS2
    AG --> LC & HUB & RAG & VIS
    RAG --> OI --> OLL
    HUB --> TS & DS & TPL & MAN & RPT & VS
    TS & DS --> DG --> DC --> DEV
    VS --> VM
```

分层铁律（改动前先看 `docs/` 与 MEMORY 约定）：

- `llm_client` 是**唯一** LLM 调用出口，业务模块不得自行拼 HTTP；
- 端点/密钥/能力画像只在 `providers.py` 定义，`config/llm.json`、用户配置
  `%USERPROFILE%\.networkclaw\networkclaw.json` 与 `.env` 只做覆盖；
- 所有设备通道（Telnet/串口）必须过 `command_guard`，密码不落盘；
- 向量库集合只在 `ollama_interface.py` 注册，句柄现取现用。

详细调用关系（入口、模式切换链、模块依赖表）见 `docs/Invoke_MAP.md`。

## 1.1 对话模式与统一入口（2026-11 起）

| 模式 | 执行路径 | 说明 |
|---|---|---|
| 对话（`agent`，默认） | `agent.run_agent` | 统一入口：不再让用户手选 RAG/Agent。模型自主调 MCP 工具，**内置 `search_knowledge` 恒挂载**（MCP 不可用时用本地兜底实现），系统提示词固定写入「配置前必须先用 search_knowledge / read_device_manual 确认命令写法」 |
| `plan` | `agent.run_agent` + `PLAN_SYSTEM_PROMPT` | 拓扑规划：只读探测（`discover_topology`、`display current-configuration`）→ 把邻居/角色/基线写进各设备手册「拓扑关系」小节，为后续配置打底 |
| `parallel` | `parallel.run_multimodal_parallel` | 多模型并发 + 融合，不挂 MCP |
| `rag`（旧） | 归一为 `agent` | 独立 RAG 入口取消；检索能力由 agent 的工具承接 |

## 1.2 用户级配置（模型与密钥）

`core/user_config.py` 负责 `%USERPROFILE%\.networkclaw\networkclaw.json`：

- 内容：`active_model`（激活提供方）+ `providers.<name>.{api_key, api_key_env,
  api_key_alt, api_key_alt_env, model}`；
- 目录不存在自动创建；标准 JSON（UTF-8、indent=2）；原子写（tmp + `os.replace`）；
- 文件缺失 / JSON 损坏 / 字段类型错 → 返回默认结构并继续运行（坏文件备份为 `.bad-<时间>`）；
- 加载时 `apply_to_environment()` 把密钥同步进进程环境变量，**已有环境变量不覆盖**
  （环境变量代表本次运行显式指定）；
- 优先级：内置默认 < `config/llm.json` < 用户配置 < 环境变量 / `.env`；
- 写入点：GUI 设置保存、`agent` 下拉框切换、CLI `/model` 与 `/key`；
  自检：`python -m core.user_config`（密钥只显示「已设置」，不回显）。

## 1.3 备用提供方与自动降级（2026-11 起）

主提供方（本地 Qwen / DeepSeek）之外，注册表内置两个**备用**云端提供方：

| 名称 | 端点 | 模型 | 密钥环境变量 | 备用密钥变量 | 能力 |
|---|---|---|---|---|---|
| `glm-4.6` | `https://open.bigmodel.cn/api/paas/v4` | `glm-4.6` | `ZHIPU_API_KEY` | `ZHIPU_API_KEY_BACKUP` | 工具✓ 思考✓（`thinking.type=enabled`），纯文本 |
| `kimi-k2.5` | `https://api.moonshot.cn/v1` | `kimi-k2.5` | `MOONSHOT_API_KEY` | `MOONSHOT_API_KEY_BACKUP` | 工具✓ 思考✓ 图片✓ |

两级降级（都发生在 `core/llm_client.stream_chat`，业务层无感）：

1. **备用 Key**：主 Key 被拒（401/402/403/429）或网络失败 → 同一模型换
   `api_key_alt_env` 再试一次；`ChatResult.key_slot` 标记用的是哪把。
2. **备用提供方**：该提供方所有 Key 都失败 → 按 `Provider.fallback` 链切下一个
   （默认 `local → deepseek-flash → glm-4.6 → kimi-k2.5`，`deepseek-*` 直连 GLM）；
   `ChatResult.fallback_from` 记录原提供方。

约束（踩过的坑）：

- **只有「一个字都还没吐给用户」才允许切换**——流到一半换模型会把两段回答拼在一起；
- 没配 Key 的提供方不进降级队列，避免把用户拖进一连串必然 401；
- 降级链去环（A→B→A 只走一遍），且自己不出现在自己的链里；
- `400` 参数不被接受时按 `stream_options → temperature → extra_body` 逐层剥离重试，
  厂商私有字段（`thinking` 等）不会导致整个提供方被判死；
- 排障要「只看主提供方原始报错」时设 `NETWORKCLAW_NO_FALLBACK=1` 关闭降级；
- 若要严格模式（指定谁就用谁），调用 `stream_chat(..., allow_fallback=False)`。

配置方式与主 Key 完全一致（三处任选）：

```bash
# 1) 环境变量 / 项目根 .env
ZHIPU_API_KEY=...        ZHIPU_API_KEY_BACKUP=...
MOONSHOT_API_KEY=...     MOONSHOT_API_KEY_BACKUP=...
# 2) 用户级配置（持久化，GUI 设置页写的就是这里）
python -m core.user_config --set-key glm-4.6 ...      --set-alt-key glm-4.6 ...
# 3) config/llm.json 的 providers.<name>.{api_key, api_key_alt, fallback}
```

`python -m core.providers` 会打印每个提供方的 `密钥/备用/降级链`，
`python -m core.providers --check` 逐个探测连通性（不消耗生成额度的是 `/models`）。

## 2. 批量实验数据流（毕设主线的"跑实验→产数据"闭环）

```mermaid
flowchart LR
    subgraph 起实验
        A[lab_batch 调度] --> B[lab_up<br/>打开 topo + 开启设备]
        B --> C[lab_probe_devices<br/>等 console 就绪]
    end
    subgraph 模型配置
        C --> D[lab_run_agent<br/>任务书 -> 模型]
        D --> E[MCP 工具循环<br/>telnet/知识检索/识图]
        E --> F[command_guard 裁决<br/>allow/confirm/block]
        F --> G[设备执行 + 回显]
    end
    subgraph 留痕与导出
        G --> H[run_log<br/>calls + events 两份日志]
        H --> I[lab_verify 验收<br/>与 lab_answers 比对]
        I --> J[lab_reports + issues]
        H --> K[build_sft 导出<br/>min-pct/min-net 过滤]
        K --> L[(data/finetune)]
        L --> M[train_sft.py QLoRA]
        M --> N[(models/ 新 GGUF)]
        N --> D
    end
```

要点：

- **验收基准**来自实验包自带参考答案（`data/lab_answers/`），
  「设备开机自带答案」的假阳性用 `net`（净提升）指标剔除；
- 调度器只给后台任务 2 分钟超时，长任务必须经 `tools/spawn.py` 脱离进程启动；
- 实验中每条命令的裁决与执行都写 `logs/command_audit.log`（密码不落盘）。

## 3. GUI 会话生命周期（2026-10-30 起）

数据在 `data/sessions.json`（GUI 侧记录）+ `session/<sid>/skill/`（MCP 侧技能产物）两处，
sid 是同一个。

| 场景 | 行为 |
|---|---|
| 启动 | **不打开任何会话**：主区落在欢迎页（`WelcomePage`），列最近 ≤6 条历史；后台技能作用域仍指向最近会话的 sid（MCP 子进程一启动要读 `session/.current`，指向 default 会另起空目录） |
| 点击侧边栏历史 | `_switch_session`：重绘全部气泡、回灌模型上下文（`worker.submit("restore_history")`），切到对话页 |
| 新建（+） | **草稿态**：只展示空白窗口不落 store；发出第一段对话时 `_ensure_session` 才真正创建（以首句命名）。切走时输入内容暂存 `_draft_cache`（纯内存），回草稿时还原；创建失败保持草稿态、报错气泡、输入还原 |
| 欢迎页直接提问 | `_send` 先自动建一个会话再发（输入区在欢迎页常驻可用） |
| 欢迎页「最近会话」 | 与侧边栏同一份清单（`_refresh_session_list` 统一同步），点击即打开 |
| 切换到旧会话 | 气泡 + 模型历史一起恢复（否则模型「失忆」，追问接不上） |
| 切走/退出 | 留下的空会话（无 record）一律删除；只把有对话历史的落盘 |
| 点击不存在的 sid | 不新建、不切换，仅刷新列表清掉幽灵条目 |
| 删光全部会话 | 回欢迎页（不凭空造空会话）；空态显示引导文案 |

注意：清理只针对 GUI 清单。`session/<sid>/skill/` 可能含 MCP 写入的设备手册与命令历史，
不随空会话一起删（避免误伤运行期产物）。

## 3.1 输入框图片粘贴（2026-11 起）

剪贴板有图时在输入框 Ctrl+V / 拖入：**不内联图像**，光标处插入一行「文件名」标记
（`🖼 paste-<时间戳>-<摘要8位>.png`，主色底纹样式），路径同时进附件栏。

| 环节 | 实现 |
|---|---|
| 落盘 | `core/paste_store.save_bytes()`：写 `data/pasted_images/`（已 .gitignore）；内容摘要去重——同一张图重复粘贴复用同一文件；原子写（先 .tmp 再 replace）；空数据 ValueError |
| 标记 | `InputEdit.insert_image_marker()`：插入文件名文本后立刻把光标格式还原成默认（否则后续输入会继承底纹）；尾随空格用空格式插入 |
| 悬停预览 | `marker_path_at()` 用 `documentLayout().hitTest(ExactHit)` 拿鼠标正下方的字符下标（空白处返回 -1；不能用 `cursorForPosition`，它总贴到最近字符边界导致行尾空白也算命中），再与 `document().find(文件名)` 的区间比对；命中则 `ImagePreviewPopup`（`Qt.ToolTip` + `WA_TransparentForMouseEvents`，不抢焦点）在鼠标旁显示缩略图 |
| 删除同步 | 删掉正文里的文件名 ⇒ 发 `image_removed` 取消该附件；附件栏点 ✕ ⇒ `remove_marker()` 连文本带尾随空格一起删；`clear()/setPlainText()` 是静默的（不回发 removal） |
| 草稿还原 | `setPlainText` 只还原纯文本，回草稿后 `decorate_images()` 按已知路径把标记样式补回来 |
| 发送 | `_send` 先快照 `images` 再 `clear()`（否则清空触发的 removal 会把本轮附件清成空）；气泡里不再重复罗列已在正文出现过的文件名 |

## 3.2 设备 / 拓扑页签的会话隔离（2026-11 起）

「设备」与「拓扑」页签是**会话视图**：一个会话只显示自己碰过的设备与本会话的拓扑，
别的会话（以及历史残留的全局台账）不再混进来。

| 环节 | 实现 |
|---|---|
| 会话设备清单 | `device_registry.session_devices(sid)`：扫描 `session/<sid>/skill/`（有手册或有 history.jsonl 的目录名），到注册表里对回地址元数据（host:port / 串口号）供在线探测；未打开会话返回空 |
| 设备探测 | `worker.submit("device_probe", session=sid)` → `ServiceCoordinator.device_probe(session)` → 只探测本会话设备；未打开会话 GUI 直接显示空态（自动刷新定时器廉价返回，不空转） |
| 拓扑快照 | `discover_topology` 在会话内落**会话副本** `session/<sid>/topology_discovered.json`（全局快照保留，auto_topology / 其它 MCP 工具不受影响）；`load_topology_model(session=sid)` 优先读会话副本 |
| 拓扑过滤 | 回退到全局快照时按本会话设备过滤节点（名字/注册表别名/host:port 任一命中），边只留两端都留下的；payload 带 `filtered` 数，GUI 状态栏显示「已按会话过滤掉 N 台」 |
| 切换失效 | `_switch_session` / `_ensure_session` / 删除当前会话 → `_invalidate_session_views()`：作废页签缓存标记，正停在页签上就立即按新会话重载 |
| 等保扫描 | `compliance_scan` 同样带 session，设备池限定为本会话的 Telnet 设备（不再回退到全局清单） |

## 3.3 设备手册 Wiki 化（2026-11 起）

新设备首次建档不再只有空骨架：

| 步骤 | 实现 |
|---|---|
| 建档 | `create_device_manual` → `device_manual.ensure_manual()`（骨架含「拓扑关系」小节 + 型号基线要点） |
| 抓当前配置 | `device_manual.fetch_current_config(host, port)`：只读 `display current-configuration`（allow 级，不走确认流） |
| 取拓扑上下文 | `device_manual.topology_for_device(name)`：从实测快照抽「接口 ↔ 邻居」与上级设备 |
| 生成说明书 | `device_manual.wiki_enrich()` → `generate_wiki_markdown()`：交给模型输出 `# 拓扑关系` / `# 配置基线` 两节，逐节 `update_section(mode=replace)` 写回 |
| 失败降级 | 设备不可达 / 超时 / 模型空输出 → 保留骨架并如实标注「Wiki 未完成」（绝不覆盖已有内容） |
| 后续对话 | `context_for_model()` 摘要里带「拓扑：…」一行；全文按需 `read_device_manual` 读取 |

## 3.4 知识库「精」而非「多」（2026-11 起）

- 职责分离：**命令语法**以 `command_templates.csv`（`TEMPLATE_COLLECTION`）为唯一来源；
  **设备上下文**以会话内 `SKILL.md` 为准（直注提示词，不进索引）；知识库只留
  概念性/事实性知识与实验规则。
- `rag.load_chunks()` 切分后统一过 `_clean_chunks()`：
  - 碎片（< 40 字）、重复块（空白归一后比对）剔除；
  - 纯命令语法块剔除（整块 ≥85% 行是命令**且开头就是命令**；开头是解释句的混排块保留）；
  - 切分粒度从 300/50 调到 600/80，减少「一两句话成块」的碎片检索结果。
- 清洗后指纹变化会触发自动重建（先 `check_embedder` 再删建），无需手工清库。

## 3.5 工作区：会话的组织层（2026-12 起）

侧边栏按「工作区 → 会话」两级展示（`MD/shchedule/refixplan.md` 的方案落地）：

```
NetworkClaw
├── 默认工作区        ← 旧会话自动 adopt 到这里，零迁移
│   └── Session …
├── 企业网络 A
│   └── Session …
└── 实验环境 B
    └── Session …
```

- `core/workspace_store.py` 只存 `id/name/[sid]` 到 `data/workspaces.json`（原子写 +
  坏文件 `.bad-*` 留档），**不改 `session/<sid>/skill/` 的物理布局**，因此设备手册、
  历史归档、MCP 子进程完全不受影响。
- 默认工作区不可改名/删除；删除其它工作区时其会话回默认组，绝不删会话本体。
- `SessionList` 用 `UserRole` 区分分组头（空 sid）与会话项；`WORKSPACE_ROLE` 存
  归属 id 供右键「移动到工作区」子菜单使用。
- 会话删除时 `remove_session()` 清悬空引用；启动时 `prune()` + `adopt()` 兜底。
- 新会话自动归入当前查看的工作区（`_active_workspace`）。
- 测试 conftest 把 `STORE_FILE` 隔离到临时目录，防止污染真实分组配置。

## 4. 关键外部依赖

| 依赖 | 版本/端口 | 说明 |
|---|---|---|
| llama-server | :8080 | 必须 `--jinja` 才返回 tool_calls；视觉要加载 mmproj |
| Ollama | :11434 | Embedding 用 `nomic-embed-text`；挂了不许清索引（先 `check_embedder`） |
| VirtualBox | 5.1.24 | eNSP 路由器 = VBox VM 克隆；路径写死在 eNSP `cfg/config_sys.ini` |
| eNSP | 1.2.00.510 | 58 个实验包，`.topo` 为 GBK 双 XML 拼接（解析见 `tools/topo_extract.py`） |
| DeepSeek | api.deepseek.com | `deepseek-flash`(多模态) / `deepseek-pro`(深度推理)；旧名走 ALIASES |

## 5. 目录速览

```
main.py           唯一入口
core/             23 个核心模块（见第 1 节）
mcp_tools/        7 个 MCP 服务端 + McpHub 客户端（26 个工具，清单见 docs/mcp_tools.md）
tools/            62 个运维/实验脚本（vm_*、lab_*、build_sft、topo_extract…）
training/         LoRA/QLoRA 微调（train_sft.py，见 training/README.md）
gui/              PyQt6 桌面端
knowledge/        命令模板 CSV、实验文档、拓扑数据集 topology/
data/             运行数据（finetune/、lab_answers/、topology_images/…）
session/          会话级设备技能：session/<会话>/skill/<设备名>/SKILL.md + history.jsonl
docs/             本文档 + packaging + sft_dataset + troubleshooting
tests/            pytest（离线可跑）
```
