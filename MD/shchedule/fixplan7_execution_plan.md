# FixPlan 7 执行规划（逐 Phase 授权版）

> 依据：`MD/reports/functional_issues_checklist.md` §6（P1-03 / P2-05 / P2-06 + Node 说明）
> 与 `MD/shchedule/fixplan7_ci_request_identity.md`。
> 基线：`main` HEAD `3e3a3b6`（已从远端拉取 `cbb0d94..3e3a3b6`），工作区改动仅未跟踪的实测产物。
> 本文件是**执行规划**，不是修复结果；业务代码改动须在对应 Phase 单独授权后进行。

---

## 0. 执行协议

1. 每个 Phase 独立实施、独立验证、独立 commit；未经用户批准不进入下一 Phase。
2. 不改与本计划无关的 Agent 逻辑、拓扑算法、模型路由、GUI 视觉、知识库数据。
3. 不移除 `unshare -n`；不跳过/放宽 pytest；不用 `|| true` 掩盖测试退出码。
4. 不新增 Wrapper / Legacy 兼容层掩盖旧行为；直接修正入口与状态所有权。
5. Python 固定 **3.14.11**（`.venv/Scripts/python.exe`）；Windows 本地 pytest 必须带唯一 `--basetemp`。
6. 不 amend / rebase / reset / force-push。提交到 `main`；**推送需用户当次明确授权**。
7. Node.js 26.15.1：仓库无 `package.json` / 前端构建链，不实施任何 Node 升级或安装步骤。
8. 非代码项（P2-01/P2-02 环境阻塞）不在本计划修复范围内，只保留为复测门禁，不计为通过。

---

## 1. 基线核对（2026-12-24，HEAD `3e3a3b6`）

| 编号 | 核对结果 | 证据位置 |
|---|---|---|
| P1-03 | **仍存在**。离线测试步骤在 `sudo unshare` 内用裸 `python` 执行 pytest | `.github/workflows/ci.yml:89-92` |
| P1-03 补充发现 | 同一根因存在于**隔离验证步骤**：`sudo unshare -n -- python tools/verify_offline_env.py`。该脚本只 import `socket/sys`，若裸 `python` 解析到 `/usr/bin/python`，探测会「用错解释器跑出看似有效的结果」，清单 §6 未列此入口 | `.github/workflows/ci.yml:81`；`tools/verify_offline_env.py:15-18` |
| P2-05 | **仍存在**。`create()` 用 `_CANCEL_EVENTS.setdefault(rid, threading.Event())`；`release()` 按 `rid` 无条件 `pop`；`cancelled()` 按 `rid` 查表 | `core/request_context.py:46-47,110-112,131-139` |
| P2-06 | **仍存在**。AST 静态检查 26 个工具全部含 `require_session`；动态空身份用例仅 12 个，**缺 14 个** | `tests/test_mcp_session_gate.py:24-61` |

**调用方现状（Phase 2 影响面）**
- `RequestContext.create()` 生产调用方：`core/agent.py:550`（无显式 request_id）、`gui/worker.py:519`、`core/workflow_engine.py:201-203`（`spec.request_id` 可为空）、`core/workflow_patrol.py:129-131`（`build_spec` 未传 → 空 → UUID）。
- 显式固定 `request_id` 的既有测试：`tests/test_cancel_registry_lifecycle.py:59,64,167`（先 release 再复用、单次运行，均不与「重复活跃拒绝」冲突）。
- 基线全量测试（`cbb0d94` 实测）：1022 passed / 1 skipped；本轮仅新增两份文档提交，基线不变。

---

## 2. Phase 0：基线复核与只读审计（P0）

**目标**：把 §1 的证据固化为可追溯审计记录，确认无其他提交已修复，不修改任何代码。

**动作**
1. 复核 `ci.yml` 两处 `unshare` 入口（第 81、89-92 行）与 `setup-python@v6` 后的 `python` 解析路径。
2. 复核 `request_context.py` 注册表结构、锁粒度与全部 `RequestContext.create/release/cancel_request/cancelled` 调用点。
3. 生成会话型 MCP 工具**精确名单**（AST 发现），与 `SESSION_GATE_CASES` 做集合差，逐工具登记：模块/函数、session 参数、首个业务副作用、动态测试位置。
4. 输出：本文件 §1 更新 + `MD/reports/functional_issues_checklist.md` §6 逐项补「当前 HEAD 复核」行；Phase 0 不改代码。

**验收**：三项问题均有当前 HEAD 的代码位置与复现命令；动态覆盖矩阵可追溯（本文件 §3 初版即 Phase 0 产物）。

---

## 3. Phase 1：修复 CI 隔离子 Shell 的 Python 解释器选择（P1-03）

**范围**：仅 `.github/workflows/ci.yml`（必要时仅 CI 验证脚本）。不动应用运行代码。

**根因**：`sudo` 默认 `secure_path` 重置 `PATH`，`sh -c` 内裸 `python` 解析到 `/usr/bin/python`（无 pytest），导致 `/usr/bin/python: No module named pytest`，pytest 根本没启动，后续步骤也未真正执行。`setup-python@v6` 安装的依赖在 `/opt/hostedtoolcache/Python/3.14.11/x64/bin/python`。

**实施要点**
1. 在进入 `sudo unshare` 前固定绝对路径并回显：
   ```bash
   PYTHON_BIN="$(command -v python)"
   echo "PYTHON_BIN=$PYTHON_BIN"
   "$PYTHON_BIN" --version
   ```
2. 隔离验证步骤（原第 81 行）改为传绝对路径：
   ```yaml
   - name: 校验环境级网络隔离生效
     run: |
       PYTHON_BIN="$(command -v python)"
       echo "PYTHON_BIN=$PYTHON_BIN"
       "$PYTHON_BIN" --version
       sudo unshare -n -- "$PYTHON_BIN" tools/verify_offline_env.py
   ```
3. 离线测试步骤（原第 89-92 行）把绝对路径作为位置参数传入隔离子 Shell，隔离内不再出现裸 `python`：
   ```yaml
   - name: 运行离线测试（环境级隔离）
     run: |
       PYTHON_BIN="$(command -v python)"
       "$PYTHON_BIN" -c "import sys; print('host', sys.executable, sys.version)"
       sudo unshare -n -- sh -c '
         ip link set lo up 2>/dev/null || true
         echo "guest $1 $("$1" --version 2>&1)"
         "$1" -c "import sys; print(\"guest exec\", sys.executable)"
         exec "$1" -m pytest -m offline -v
       ' sh "$PYTHON_BIN"
   ```
   （`sh -c '...' sh "$PYTHON_BIN"` → `$0=sh`、`$1=$PYTHON_BIN`；`exec` 保留 pytest 退出码。）
4. 保留 `unshare -n`、保留 `-m offline` 选择逻辑、保留 `ip link set lo up`；不吞 stderr、不 `|| true` 包 pytest。
5. 日志必须能同时看到：`host sys.executable`、`guest sys.executable`（一致）、版本 `3.14.11`、pytest 完整统计、后续 `python -m core.command_guard` 步骤实际执行。

**本地可验证 / 不可验证边界**
- 可本地做：YAML `yaml.safe_load` 解析、`bash -n`/`sh -n` 语法检查、在 Git Bash 里用 `sh -c '...' sh <abs python>` 验证位置参数与 `exec` 退出码传递、用 `env -i PATH=/usr/bin:/bin sh -c 'command -v python'` 复现「PATH 被重置后裸 python 落到系统解释器」的机理。
- **不可本地验证**：GitHub Actions runner 上 `setup-python` 的真实路径、`sudo unshare -n`、完整 CI 成功。此项是 Phase 1 的 Definition of Done，**必须推送后看远端 Actions run 日志**。

**Phase 1 门禁**：本地静态检查 + 全量离线测试通过后提交；是否推送以用户当次授权为准。若用户不授权推送，Phase 1 标记「代码就绪，远端 CI 待验证」，不得写成已通过。

---

## 4. Phase 2：RequestContext 重复 request_id 与注册所有权（P2-05）

**范围**：`core/request_context.py`、`tests/test_request_context.py`、`tests/test_cancel_registry_lifecycle.py`；只有审计证明必要才改直接调用方（当前审计：**无需改调用方**）。

**设计（最小改动）**
1. 注册表值由裸 `Event` 改为带所有权的登记项：
   ```python
   @dataclass(slots=True)
   class _Registration:
       token: object
       event: threading.Event
   _CANCEL_EVENTS: dict[str, _Registration] = {}
   ```
2. `create()` 在同一把 `_REGISTRY_LOCK` 内原子「查重 + 注册」：
   ```python
   token = object()
   with _REGISTRY_LOCK:
       if rid in _CANCEL_EVENTS:
           raise RequestIdConflictError(f"request_id 冲突：{rid!r} 已有活跃请求…")
       _CANCEL_EVENTS[rid] = _Registration(token=token, event=threading.Event())
   ```
   `RequestIdConflictError(SessionError)` 定义在 `core/request_context.py`（`SessionError` 继承 `ValueError`，`python -m core.command_guard` 等既有身份错误处理可自然接住）。
   **不是** `setdefault` 改普通赋值：必须先查后插且全程持锁。
3. `RequestContext` 增加冻结字段 `_reg_token: object | None = field(default=None, repr=False, compare=False)`；`create()` 构造时传入 `token`。`compare=False` 保证 dataclass 相等语义不被令牌污染。
4. `release()`：只在登记项存在且 `reg.token is self._reg_token` 时 `pop`；迟到/重复 release 对后来复用同 ID 的新注册 no-op，保持幂等。
5. `cancelled()`：仅当 `reg` 存在且 `reg.token is self._reg_token` 时读 `reg.event.is_set()`；否则返回 `False`（已释放/属于新注册都不算自己的取消状态）。
6. `cancel_request(rid)`：仍按当前活跃登记项 `event.set()`；未知/空/已释放仍 no-op、不建孤儿。语义说明：按 rid 取消天然作用于「当前活跃登记」，旧 rid 的迟到 cancel 无法区分代次（API 无 token），此点写入文档注释，不新增第二套取消 API。
7. 不引入模块级「当前请求」指针，不用 ContextVar 替代注册所有权。

**测试矩阵（新增）**
| 用例 | 断言 |
|---|---|
| 同 ID 活跃重复 create | 抛 `RequestIdConflictError`，且 `_CANCEL_EVENTS` 仍为原登记、原 Event 未被替换 |
| A/B 不同 ID 取消隔离 | A.cancel() 后 B.cancelled() False；A.release() 后 B 仍在表且可取消 |
| 并发同 ID create | N 线程同时创建同一 ID，恰好 1 个成功，其余 `RequestIdConflictError` |
| 迟到 release | old release → 同 ID 新 create → old.release() 后新登记仍在、新 `cancelled()` 正常 |
| 迟到 cancel | 已 release 的 rid `cancel_request` 不创建条目；新注册的 `cancelled()` 为 False |
| 四类终态释放 | 现有 workflow success/failure/cancel/timeout + `run_patrol` 测试保持全绿 |
| 泄漏回落 | 100 个请求完成 + release 后注册表为 0；并发 create/cancel/release 无跨删 |

**既有测试预期改动**：`test_cancel_registry_lifecycle.py` 中直接读 `_CANCEL_EVENTS` 的断言（长度、clear）保持有效；`test_late_cancel_does_not_revive_or_pollute_new_request` 的「release 后复用同 ID」继续合法（不在活跃期冲突）。无需改断言。

---

## 5. Phase 3：补齐 MCP 会话门禁动态零副作用覆盖（P2-06）

**范围**：`tests/test_mcp_session_gate.py`（可拆辅助文件）；仅当动态测试暴露真实缺口才改对应 MCP 工具。

**当前缺口（14/26）**——Phase 0 生成精确名单，初版如下：

| 工具 | 最小合法参数 | 首个业务副作用（spy/forbid 目标） |
|---|---|---|
| analyze_device_impact | `("SW1",)` | `core.topology_impact.device_impact` |
| analyze_link_impact | `("SW1", "SW2")` | `core.topology_impact.link_impact` |
| analyze_redundancy | `()` | `core.topology_redundancy.analyze` |
| capture_topology | `()` | `core.auto_topology.auto_inspect` |
| compare_topology_snapshots | `()` | `core.topology_change.compare` |
| discover_topology | `()` | `core.device_registry.workspace_for_session`、`core.topology_flood.discover`（+ `list_devices`） |
| find_network_path | `("SW1", "SW2")` | `core.topology_facts.load_facts` |
| get_topology_snapshot | `()` | `core.auto_topology.load_snapshot` |
| list_report_sessions | `()` | `core.session_skills.list_sessions` |
| list_session_skills | `()` | `core.device_manual.sessions_overview` |
| load_discovered_topology | `()` | `core.topology_flood.load_snapshot` |
| topology_mermaid | `()` | `core.topology_flood.load_snapshot` |
| topology_summary | `()` | `core.topology_flood.load_snapshot` |
| validate_topology | `()` | `core.topology_validate.validate` |

（已动态覆盖 12 个保持不动：`workflow_report_overview`、`export_workflow_report`、`list_device_manuals`、`read_device_manual`、`recent_device_history`、`search_knowledge`、`create_device_manual`、`update_device_manual_section`、`run_patrol_workflow`、`check_telnet`、`exec_command`、`exec_telnet_command`。）

**实施要点**
1. 把 `SESSION_GATE_CASES` 的「禁止副作用」从固定 11 个全局目标，改为**逐工具声明 spy 目标列表**（保留现有全局目标兜底：`.current`、data_report、device_manual、rag、workflow_patrol）。
   理由：拓扑类工具的副作用不是 `data_report`，统一 forbid 列表会漏测；逐工具声明才能证明「第一项副作用计数为 0」。
2. 参数用**最小合法值**而非 `()`：确保门禁缺失时调用会真正命中副作用（而不是先 TypeError），测试才有判别力。
3. 同时断言两层：`touched == []`（spy 未被调用）+ 返回文本含「缺少会话标识」；注意 `capture_topology` 用 `except Exception` 包住 `auto_inspect`，`forbid` 抛出的 `AssertionError` 会被吞成「拓扑巡检异常」，所以**必须以 `touched` 为空为准**，不能只看文案。
4. 静态检查升级为**集合一致**：AST 发现的会话型工具集合 == `SESSION_GATE_CASES` 的 tool 集合；新增/移除工具时直接报差集，删除 `checked >= 26` 的最低阈值写法。
5. 保留并继续通过：可信 session 覆盖伪造 session、`test_missing_identity_precedes_pydantic_validation`、`.current` 污染防护、全局总览工具显式 session。
6. 如个别工具确认不适合动态测试，须在测试文件内以「不适用理由 + 等价验证」登记并让集合一致性检查显式允许，不允许静默漏项。

**验收**：26/26 会话型工具均有动态空身份零副作用用例（或带理由的等价验证，目标为 0 例外）；无例外时 `SESSION_GATE_CASES` 与 AST 名单完全相等；全量测试通过。

---

## 6. Phase 4：整体验收与报告回写（P0 门禁）

**验收顺序**
1. CI YAML 解析 + shell 语法检查（`yaml.safe_load`、`bash -n`）。
2. RequestContext 定向：`tests/test_request_context.py tests/test_cancel_registry_lifecycle.py`。
3. MCP 门禁定向：`tests/test_mcp_session_gate.py tests/test_identity_boundary.py`。
4. `compileall`（core gui mcp_tools tools tests main.py）。
5. 全量 `pytest`（唯一 `--basetemp`，含 integration）。
6. （需推送授权）远端 GitHub Actions run 结果核对：Python 3.14.11、pytest 实际执行统计、离线隔离检查、命令安全网关步骤。

**必须记录**：commit SHA、Actions run ID/状态、`sys.executable`（host/guest）、pytest 通过/失败/跳过、MCP 工具总数与动态覆盖数/例外数、RequestContext 各竞态用例结果、未执行的端到端设备/模型测试与原因（P2-01/P2-02 仍阻塞）。

**报告输出**：更新 `MD/reports/functional_issues_checklist.md` §1 状态列与 §6；新增 `MD/reports/fixplan7_acceptance.md`。

**Phase 4 收尾必须保留未闭环项**：P2-01（eNSP Telnet 环境）、P2-02（llama-server/Ollama 未启动）仍需 `tools/check_lab_env.py` 复测，不得写成通过。

---

## 7. 风险与待确认决策

1. **`RequestIdConflictError` 类型**：建议定义在 `core/request_context.py` 并继承 `SessionError`（兼容现有身份错误捕获）。若希望用纯 `ValueError`，需确认无调用方依赖 `except SessionError`。
2. **Phase 1 的 DoD 依赖推送**：本地无法运行 Actions。默认先本地验证提交；远端 CI 成功需用户授权 `git push` 后确认。不授权时该项标「待远端验证」。
3. **`cancel_request(rid)` 无 token**：按 rid 取消会作用于当前活跃登记，旧代次迟到 cancel 无法区分。本计划不新增第二套取消 API，仅文档写明；如需按代次取消，属后续独立变更。
4. **P2-06 是否有真实门禁缺口**：若 14 个工具的动态测试发现某个工具门禁不在副作用之前，按「只改有缺口工具」原则在 Phase 3 内修复并单独在报告标注，不批量重写 26 个工具。

---

## 8. 授权状态

- [x] 已生成执行规划文档（本文件），未改任何业务代码。
- [x] Phase 0 基线复核：2026-12-24 完成（证据见 §1）。
- [x] Phase 1 CI 解释器修复：`d9a16fb`（本地验证通过；**推送待授权**，远端 Actions run 待核对）。
- [x] Phase 2 RequestContext 注册所有权：`37f979e`（全量回归通过）。
- [x] Phase 3 MCP 动态门禁覆盖：`c00f602`（26/26，全量 1043 passed / 1 skipped）。
- [x] Phase 4 最终验收与报告：`MD/reports/fixplan7_acceptance.md`（远端 CI 项标「待核对」，未写成通过）。
- [ ] 发布（`git push`）：待用户明确授权后执行，并在 acceptance 报告补 Actions run ID/状态。
