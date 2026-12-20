# 贡献指南

个人毕设项目，但仍按规范协作（也供答辩时展示工程化程度）。

## 环境前置

- **Python 3.14.11**：项目 `.python-version` 固定为 `3.14.11`，CI 也只跑这一个版本。
  用 `pyenv` / `uv` 等版本管理器时会自动识别；本地执行一律走项目内 `.venv`。
- **虚拟环境**：先创建并激活 `.venv`，再安装 `requirements.txt`（运行依赖）。
  测试与打包均使用 `.venv/Scripts/python.exe`，不要用系统 Python，避免版本漂移。

## 分层铁律（改代码前必读）

1. `core/llm_client.py` 是**唯一** LLM 调用出口；端点/密钥/模型名只在
   `core/providers.py`（或 `config/llm.json`）定义，业务模块不得自行拼 HTTP。
2. 所有设备通道（Telnet/串口）必须过 `core/command_guard.py`，不得绕行。
3. 向量库集合名只在 `core/ollama_interface.py` 注册，句柄现取现用。
4. 两个 MCP 服务端**不得定义同名工具**（McpHub 按名路由会串）。
   冲突在装配期就会暴露：`mcp_tools/client.py` 的 `McpHub._load_tools()` 检测到重名
   会打印 `[MCP] 警告：工具名冲突 <工具名>（<原属主> 与 <新属主>），调用将路由到 <后注册者>`。
   静态防线：`tests/test_mcp_servers.py::test_no_duplicate_tool_names_across_servers`
   断言跨服务端无重名，`test_mcp_client_detects_duplicate_names` 断言 client 里确有重名检测逻辑。

## 提交约定

- 提交用显式路径白名单，`git add` 不加 `-f`；
- 含中文的 `.ps1` 必须带 UTF-8 BOM；
- 模型/密钥/设备历史/技能手册不入库（见 `.gitignore` 注释）。

## 测试与验证

```bash
.venv/Scripts/python.exe -m pytest                  # 全量测试（含 integration；用例数会变，别写死）
.venv/Scripts/python.exe -m pytest -m "not integration"   # 非集成回归（本地口径；无环境隔离，不称"离线测试"）
python -m core.command_guard                      # 命令分级自检
python -m mcp_tools.client                        # MCP 自检
.venv/Scripts/python.exe -m py_compile main.py core/*.py mcp_tools/*.py tools/*.py
```

> 命名口径（6b 已落地，见 `docs/review_protocol.md` §4）：CI 在 `unshare -n` 的独立
> network namespace 中跑 `-m offline`，**环境级隔离已生效**，可称"离线测试"；
> 本地 `-m "not integration"` 无环境隔离，只能称"非集成回归"。
> 6a 的 socket guard / 外部 API 禁用 / 环境变量隔离**尚未建立**，勿宣称两层防护齐备。

## 变更审查协议

每次改动后按 `docs/review_protocol.md` 产出 9 项审查指标报告（写入 `MD/reports/`）。
报告须声明比较基线 SHA、附客观指标命令原文；审查指标（Wrapper/重复逻辑/复杂度/风险）
须给证据 + 人工结论，不得伪装成工具自动判定。
函数增删统计用固定工具：

```bash
.venv/Scripts/python.exe -m tools.review_metrics functions <base>..HEAD
```

测试数据读 **JSON 而非 xlsx**：等保规则原文存
`knowledge/compliance/dengbao_source_lines.json`（项目 venv 无 openpyxl，
直接读 xlsx 会让最关键的「命令出处」断言在 CI 里被 skip）。

## 改了 MCP 工具后

更新 `docs/mcp_tools.md`（文件末尾附生成脚本）。

## 发布

```powershell
.\tools\git_release.ps1 -Tag v1.x          # 清理→构建→提交→打标签（-Push 推送）
python tools\exe_verify.py                 # 出包自检
```
