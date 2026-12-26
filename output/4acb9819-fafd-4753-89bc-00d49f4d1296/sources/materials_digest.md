# 素材摘要：flower_engine（NetworkClaw）项目

来源文件（均只读）：
- `README.md`（项目总览、目录结构、模块调用关系、运行方式）
- `docs/architecture.md`（总体结构、对话模式、GUI 生命周期、外部依赖）
- `training/README.md`（LoRA/QLoRA 微调流程）

## 项目定位
NetworkClaw = 本地大模型 + RAG + MCP 工具，面向华为网络设备（eNSP 实验环境）的配置代理与批量陪跑系统。端到端链路：本地/云端 LLM 通过 MCP 工具经 Telnet/串口登录设备下发命令，命令过安全网关，全程留痕，实验结果导出为微调数据。

## 关键事实与数据（可引用，带出处）
- 7 个 MCP 服务端、26 个工具（README.md「MCP 工具」表；docs/architecture.md §5）
- 命令模板 174 条（华为/H3C/Cisco），device_type 取 switch/router/both（README.md「命令模板库」）
- 等保 2.0 配置检查规则 56 条，一条一个 YAML，severity 由权重推导（README.md「等保2.0合规规则集」）
- 58 个 eNSP 实验文档；拓扑数据集 57 实验 / 261 设备 / 426 链路（README.md 目录结构）
- 主模型 Qwen3.5-9B-Q4_K_M.gguf，视觉投影 mmproj-BF16.gguf；llama-server 必须 `--jinja` 才有 tool_calls（README.md 运行前提 / docs/architecture.md §4）
- 对话模式：agent（默认，内置 search_knowledge 恒挂载）/ plan（只读拓扑规划）/ parallel（多模型并行融合）；rag 归一为 agent（docs/architecture.md §1.1）
- 模型提供方：local / deepseek-flash / deepseek-pro / glm-4.6 / kimi-k2.5；两级降级（备用 Key + 备用提供方），仅在未吐出任何字时切换（README.md「模型提供方」/ docs/architecture.md §1.3）
- 命令安全三级网关：allow（display/show/ping/tracert）、confirm（配置类，需一次性 token）、block（undo/no/shutdown/delete/reset/reboot/save）；审计写 logs/command_audit.log，密码不落盘（README.md「设备操作与命令安全」）
- 拓扑泛洪发现：LLDP 邻居表 > CDP > MAC 地址表，ARP 只标三层；无向图 BFS 生成树定层级，生成树外为冗余链路；只下发 display/show 只读命令（README.md「拓扑泛洪发现」）
- 会话级设备技能：session/<sid>/skill/<设备>/SKILL.md + history.jsonl；指针 session/.current；解析优先级 本进程钉过 > .current > env > default；手册不进向量库，直注提示词（README.md「一个对话一套技能」）
- 知识库三轨：命令语法=command_templates.csv 规则解析；设备上下文=SKILL.md 直注；向量库只放概念/事实/实验规则；切分 600/80 + _clean_chunks 去碎片（docs/architecture.md §3.4）
- 检索状态机：ok / empty / no_match / unavailable / embed_failed；降级时把告警写进 prompt 而非只打终端日志（README.md「知识库的可信度与可用性」）
- GUI：PyQt6，QThread + 信号流式上屏，SessionList 草稿态，主题深/浅色；PyInstaller onedir 打包（README.md「桌面应用」「打包为 exe」）
- 微调：train_sft.py（unsloth + trl），三步流程 build_sft → prepare_data → train_sft，产出 adapter / 合并模型 / GGUF；当前正样本 3 条 / 待改进 15 条，仅打通流程验证（training/README.md）
- 外部依赖：llama-server :8080、Ollama :11434（nomic-embed-text）、VirtualBox 5.1.24、eNSP 1.2.00.510、DeepSeek API

## 封面信息（模板 + 用户画像）
题目：基于本地大模型与MCP的华为网络设备智能配置系统设计与实现
学校：广东科技学院；层次：本科；二级学院：计算机与人工智能学院
学号：2024303020143；班级：24网络升本1班；指导教师：耿馨雨
姓名、专业：画像未明确，留占位待填
日期：2027年5月（沿用 2027 届模板）

## 参考文献（已联网核实，仅 1 轮检索）
- RAG：Lewis P, Perez E, Piktus A, et al. Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks[C]//NeurIPS. 2020. arXiv:2005.11401.
- LoRA：Hu E J, Shen Y, Wallis P, et al. LoRA: Low-Rank Adaptation of Large Language Models[C]//ICLR. 2022. arXiv:2106.09685.
- QLoRA：Dettmers T, Pagnoni A, Holtzman A, et al. QLoRA: Efficient Finetuning of Quantized LLMs[C]//NeurIPS. 2023.
- Qwen：Qwen Team. Qwen2.5 Technical Report[J/OL]. arXiv:2412.15115, 2024.
- 等保：全国网络安全标准化技术委员会. GB/T 22239-2019 信息安全技术 网络安全等级保护基本要求[S]. 北京: 中国标准出版社, 2019.
- 其余为确定性存在的经典/官方资源：Attention Is All You Need（NeurIPS 2017）、InstructGPT（NeurIPS 2022）、LLaMA（arXiv:2302.13971）、MCP 官网、llama.cpp、华为 eNSP 官方支持页。
