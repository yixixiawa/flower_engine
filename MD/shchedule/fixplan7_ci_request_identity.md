# Flower Engine FixPlan 7：CI 隔离执行与请求身份生命周期收尾

> 类型：分阶段整改执行计划  
> 审查基线：`main` / `cee70abf77074ce691d8a4d020644de03a334e7c`  
> 问题记录：`MD/reports/functional_issues_checklist.md` §6  
> 目标：修复 CI 的解释器选择问题，补强 RequestContext 的 request_id 注册所有权，并补齐 MCP 会话门禁的动态测试覆盖。  
> 本计划只处理已记录问题，不扩大为全局架构重构。

---

## 0. 执行纪律与边界

1. 本计划是整改任务定义，不代表代码已修复。
2. 每个 Phase 独立实施、独立验证、独立 commit；不得一次性跨阶段修改。
3. 每个 Phase 开始前先核对当前 HEAD 与目标文件，报告实际调用方和测试现状。
4. 不得修改与本计划无关的 Agent、拓扑算法、模型路由、GUI 视觉或知识库数据。
5. 不得删除 `unshare -n` 网络隔离，不得通过跳过离线测试、放宽标记或吞掉错误使 CI 变绿。
6. 不得通过新增 Wrapper/V2/Legacy 层掩盖旧问题；优先修正实际入口和状态所有权。
7. Python 固定为 **3.14.11**，不得升级或切换。
8. 本项目当前没有 Node.js 应用构建链。本计划不新增 Node.js 安装步骤，不把 GitHub Actions 内部 JavaScript 运行时等同于项目 Node 版本。
9. 每个 Phase 完成后停止，等待用户审阅；不得自行推进下一 Phase。
10. 不 amend、不 rebase、不 reset、不 force-push。默认提交到当前工作分支；是否推送以用户当次授权为准。

## 1. 问题总览与优先级

| 编号 | 优先级 | 问题 | 涉及范围 | 状态 |
|---|---|---|---|---|
| P1-03 | P1 | `sudo unshare` 子 Shell 解析到系统 Python，导致 pytest 找不到 | `.github/workflows/ci.yml` | 待修复 |
| P2-05 | P2 | 重复活跃 request_id 复用取消 Event，release 可能误删注册 | `core/request_context.py` | 待修复 |
| P2-06 | P2 | 26 个 MCP 会话工具仅 12 个有动态零副作用测试 | `tests/test_mcp_session_gate.py` 及工具测试 | 待补覆盖 |
| INFO | — | Node.js 26.15.1 当前无项目框架可适配 | 仓库依赖与 CI | 不实施升级 |

---

## Phase 0：基线复核与测试现状确认

**优先级：P0（只读门禁）**

### 目标

避免 Agent 根据本计划中的旧行号或旧实现直接修改；确认本计划所记录的问题在当前 HEAD 仍然存在。

### 审计范围

- `.github/workflows/ci.yml`
- `core/request_context.py`
- `tests/test_request_context.py`
- `tests/test_cancel_registry_lifecycle.py`
- `tests/test_mcp_session_gate.py`
- `mcp_tools/tools/*.py`

### 必须确认

1. CI 离线测试是否仍通过 `sudo unshare -n -- sh -c '... python -m pytest ...'` 启动。
2. `setup-python` 安装的 Python 绝对路径如何获得；sudo/unshare 后 PATH 是否变化。
3. `RequestContext.create()` 是否仍用 `setdefault(rid, Event())` 接受重复活跃 ID。
4. `release()` 是否只按 request_id 删除注册，是否存在迟到 release 误删新注册的可能。
5. 会话型 MCP 工具的实际数量；逐个列出动态门禁覆盖、仅静态覆盖和未覆盖名单。
6. 每个工具的第一项业务副作用是什么（文件、模型、设备连接、拓扑截图、RAG/索引等）。

### 输出

- 在阶段报告中记录当前 HEAD、文件/函数、真实调用方、复现测试和命令；
- 若某项问题已被其他提交修复，列出对应 commit 与测试证据，不重复施工；
- Phase 0 不修改业务代码。

### 验收

审计清单覆盖全部三项问题，且动态测试覆盖矩阵可追溯。完成后停止等待用户批准 Phase 1。

---

## Phase 1：修复 CI 网络隔离环境中的 Python 解释器选择

**优先级：P1**

### 问题证据

GitHub Actions Run `51579666517` 的 pytest 步骤日志为：

```text
/usr/bin/python: No module named pytest
```

当前依赖通过 `actions/setup-python@v6` 对应的解释器安装，但进入 sudo 子 Shell 后，`python` 被解析为系统解释器，导致 pytest 根本没有启动。

### 修改范围

- `.github/workflows/ci.yml`
- 如有必要，仅调整 CI 验证脚本；不得借机改动应用运行代码。

### 修改要求

1. 在进入 sudo/unshare 前获取并固定解释器绝对路径，例如 `PYTHON_BIN="$(command -v python)"`。
2. 将该路径作为位置参数传给隔离子 Shell，或以其他不依赖 sudo PATH 继承的方式传递。
3. 隔离子 Shell 中必须使用该绝对路径执行 pytest，不得再次使用裸 `python`。
4. 网络隔离验证步骤也应使用同一个 setup-python 解释器，避免检查与测试使用不同解释器。
5. 保留 `sudo unshare -n` 和回环接口启用逻辑；不得为了通过测试而取消网络隔离。
6. 在日志中打印解释器路径和版本，便于确认隔离前后使用的是同一 Python 3.14.11。
7. 保留原有 `-m offline` 测试选择逻辑，不得改成跳过测试或放宽标记。

### 参考实现方向

以下仅为实现思路，Agent 应按 workflow YAML 结构验证语法后再采用：

```bash
PYTHON_BIN="$(command -v python)"
"$PYTHON_BIN" --version

sudo unshare -n -- sh -c '
  ip link set lo up 2>/dev/null || true
  exec "$1" -m pytest -m offline -v
' sh "$PYTHON_BIN"
```

网络隔离探测可以采用：

```bash
PYTHON_BIN="$(command -v python)"
sudo unshare -n -- "$PYTHON_BIN" tools/verify_offline_env.py
```

### 必须验证

- setup-python 后 `python --version` 为 3.14.11；
- 传入隔离子 Shell 的绝对路径真实存在；
- 隔离内 `sys.executable` 与预期解释器一致；
- 隔离内 `python -m pytest --version` 可成功执行；
- 网络隔离验证仍然有效；
- `pytest -m offline` 实际运行并输出完整统计；
- 命令安全网关步骤没有因前序错误被跳过。

### 禁止事项

- 禁止删除 `unshare -n`；
- 禁止改用未安装依赖的 `/usr/bin/python`；
- 禁止将 pytest 缺失转换为 warning 后继续；
- 禁止用 `|| true` 掩盖 pytest 退出码；
- 禁止将“pytest 未启动”报告为“测试通过”。

### Definition of Done

最终 push 对应的 GitHub Actions 运行完整成功；日志可确认 Python 3.14.11、pytest 实际执行、离线隔离检查通过、命令安全网关执行完成。

---

## Phase 2：RequestContext 重复 request_id 与注册所有权保护

**优先级：P2**

### 问题证据

当前 `core/request_context.py::RequestContext.create()` 使用：

```python
with _REGISTRY_LOCK:
    _CANCEL_EVENTS.setdefault(rid, threading.Event())
```

显式重复 request_id 时，第二个请求可能复用第一个请求的 Event。取消与释放均按 request_id 操作，存在跨请求影响。

### 修改范围

- `core/request_context.py`
- `tests/test_request_context.py`
- `tests/test_cancel_registry_lifecycle.py`
- 直接创建、释放 RequestContext 的必要调用方（只有审计证明必须修改时才纳入）。

### 修改要求

1. 在同一把注册表锁内完成“检查 ID 是否已被活跃请求占用”和“注册新 Event”，保证并发下只有一个创建成功。
2. 重复活跃 request_id 必须明确拒绝，使用项目现有身份异常类型或定义清晰的请求 ID 冲突异常；不得静默复用 Event。
3. 注册表必须能识别注册所有者。旧 context 的迟到/重复 `release()` 不得删除后来使用同一 request_id 建立的新注册。
4. 可以采用注册 token、Event 对象身份或等价所有权机制；具体设计应保持改动最小，并写明生命周期语义。
5. `cancel_request()` 对未知 ID 仍保持 no-op，不允许重新创建孤儿 Event。
6. 不改变正常自动 UUID 请求的行为，不改变 A/B 独立取消语义。
7. 不引入模块级“当前请求”指针，不用 ContextVar 替代注册所有权。

### 必须测试

- 同一 request_id 的第二个活跃请求创建被拒绝；
- 两个不同 session 使用不同 request_id，取消 A 不影响 B；
- 并发线程同时创建同一个 request_id，最多一个成功；
- 旧 context 已 release 后，若同一 ID 被合法重新注册，旧 context 再次 release 不得删除新注册；
- 已完成请求的迟到 cancel 不创建新条目；
- 成功、异常、取消、超时路径都释放自身注册；
- 大量请求完成后注册表回落到合理大小；
- 现有取消注册表生命周期测试全部通过。

### Definition of Done

每个活跃 request_id 只有一个明确所有者；重复活跃 ID 被拒绝；取消和 release 均不能跨请求操作；生命周期测试覆盖创建、取消、释放、迟到调用和并发竞态。

---

## Phase 3：补齐 MCP 会话门禁动态零副作用测试

**优先级：P2**

### 问题证据

当前 `tests/test_mcp_session_gate.py`：

- 静态 AST 检查覆盖至少 26 个声明 session 的工具；
- 动态空身份零副作用参数化案例目前为 12 个工具。

AST 中出现 `require_session` 并不严格证明该校验在所有副作用之前执行。

### 修改范围

- `tests/test_mcp_session_gate.py`
- 必要时拆分出的测试辅助文件；
- 只有测试发现真实缺口时，才允许将对应 MCP 工具业务代码纳入修改范围。不得预先批量改写 26 个工具。

### 修改要求

1. Phase 0 先生成完整会话型 MCP 工具名单，不能以 `checked >= 26` 作为唯一覆盖证明。
2. 为每个会话型工具登记：
   - 工具模块/函数；
   - 是否声明 session；
   - 身份门禁调用；
   - 第一项业务副作用；
   - 动态测试位置；
   - 不适用理由（如确实不适合动态测试）。
3. 空 session 调用必须在业务副作用发生前拒绝。
4. 对文件写入、模型调用、截图、设备连接、RAG/索引等副作用分别使用 spy/mock 计数；断言调用次数为 0。
5. 对可信 session 覆盖伪造 session 的测试继续保留。
6. 对缺身份且缺业务必填参数的工具，继续验证客户端前置门禁优先于 Pydantic 参数校验。
7. 静态 AST 检查可作为辅助，但不得替代动态测试。
8. 不允许仅通过在源码中添加 `require_session` 字符串满足测试。

### 必须测试

- 所有纳入范围的会话型工具都有动态空身份测试或有证据的等价测试；
- 空身份时返回稳定、可识别的身份错误；
- 每个工具对应的副作用 spy 均为 0；
- 当前 12 个动态用例继续通过；
- 可信身份覆盖伪造身份、MCP 缺身份拒绝、参数校验优先级测试继续通过；
- 工具清单数量变化时测试能明确报告新增/移除工具，不以最低数量阈值掩盖遗漏。

### Definition of Done

会话型 MCP 工具清单与动态测试矩阵一一对应；未覆盖项为 0，或有明确不适用说明和等价验证；空身份调用不会触发任何业务副作用。

---

## Phase 4：整体验收与报告回写

**优先级：P0（最终门禁）**

### 验收顺序

1. Phase 1 的 CI workflow YAML 语法和解释器路径检查；
2. Phase 2 RequestContext 定向测试；
3. Phase 3 MCP 门禁定向测试；
4. Python 3.14.11 下 compileall；
5. 全量 CI 离线测试；
6. 命令安全网关；
7. 最终 GitHub Actions 运行状态核对。

### 必须记录

- 实际 commit SHA；
- GitHub Actions run ID 和最终状态；
- Python 版本与 `sys.executable`；
- pytest 通过/失败/跳过数量；
- MCP 工具总数、动态覆盖数、例外数；
- RequestContext 重复 ID、迟到 release、并发取消测试结果；
- 未执行的端到端设备/模型环境测试及阻塞原因。

### 报告输出

更新：

- `MD/reports/functional_issues_checklist.md`：记录问题状态、修复 commit 和复测证据；
- 新增 `MD/reports/fixplan7_acceptance.md`：记录本计划各 Phase 的实际结果。

不得将未执行的真实设备、模型、GUI 端到端测试写成通过。

---

## 5. Node.js 26.15.1 与框架适配结论

当前仓库审查未发现根目录 `package.json`、npm/pnpm/yarn lockfile、Vite、Webpack 或 TypeScript 项目配置。当前 CI 主体为 Python 3.14.11。

因此：

- `actions/checkout@v6`、`actions/setup-python@v6` 是 GitHub Actions 的 Action 版本；
- Action 自身的 Node 运行时不等于项目 Node 运行时；
- 当前不应为了“升级 Node 26.15.1”而给 Python 仓库增加无用途的 Node 构建步骤；
- 若后续引入前端或 Node 工具链，再按框架支持范围、`engines`、锁文件、构建插件和 CI runner 逐项评估 Node 26.15.1。

本节是范围说明，不是 Node.js 升级任务。

---

## 6. 全局禁止事项

- 不允许为了 CI 变绿而移除网络隔离；
- 不允许跳过 pytest、删除失败测试或放宽断言；
- 不允许通过裸 `python` 依赖 sudo PATH 继承；
- 不允许重复 request_id 静默复用 Event；
- 不允许旧 context 的 release 影响新请求；
- 不允许把 request_id 冲突当成普通取消处理；
- 不允许仅用 AST 字符串命中代替副作用测试；
- 不允许为测试覆盖创建无必要的业务 Wrapper；
- 不允许将未执行测试标记为通过；
- 不允许擅自扩大到无关模块；
- 不允许 Agent 未经用户确认自动进入下一 Phase。

## 7. 当前授权状态

- [x] 已授权生成并提交本 FixPlan 文档。
- [ ] Phase 0 基线复核：待用户确认。
- [ ] Phase 1 CI 修改：待用户按阶段批准。
- [ ] Phase 2 RequestContext 修改：待用户按阶段批准。
- [ ] Phase 3 MCP 动态覆盖补齐：待用户按阶段批准。
- [ ] Phase 4 最终验收：待前序阶段完成后批准。

**本文件提交不等于业务代码修改授权。执行 Agent 当前只能阅读本计划；未经用户逐阶段确认，不得修改代码或推送修复。**
