# Phase 5 阶段报告：ModelRouter 模型路由体系

> 依据：`MD/shchedule/fixplan2.md` §三 / §3.6
> 提交：`94b49832fb554aec051727de15615d8e7adc5dff`
> 状态：已完成，未推送远程（等待用户授权）

## 1. 阶段目标
建立统一模型路由入口，解决 Local Provider、API Provider 与 fallback 之间缺少明确策略的问题；保证 LOCAL 硬隔离云端、API 不回退本地、AUTO 可解释且尊重用户云端许可。

## 2. 修改前审计
- Git：`main` 跟踪 `main/main`，工作区干净，HEAD `f105ba2`（Phase 4 收口）。
- 基线全量测试：572 passed, 1 skipped（退出码 0）。
- 关键发现：Provider 解析散落在 worker/conversation_service/agent/vision/rag/device_manual 等处；fallback 全在 `llm_client`；`user_config` schema v1 只有 `active_model`；GUI 的 `mode` 是会话模式（agent/plan/parallel）与路由模式语义冲突；`llm_client.py:290` 有被覆盖的死 `stream_chat`；`RequestContext` 无路由快照。

## 3. 修改文件清单
新增：`core/model_policy.py`、`core/model_capability.py`、`core/model_router.py`、`tests/test_model_policy.py`、`tests/test_model_router.py`、`tests/test_model_fallback.py`。
修改：`core/agent.py`、`core/conversation_service.py`、`core/llm_client.py`、`core/providers.py`、`core/request_context.py`、`core/user_config.py`、`gui/app.py`、`gui/dialogs.py`、`gui/main_window.py`、`gui/worker.py`、`main.py`、`NetworkClaw.spec`、`config/llm.example.json`、`tests/test_request_context.py`。

## 4. 设计决策
1. 只新增 3 个核心模块：`model_policy`（模式/策略/快照）、`model_capability`（能力画像与任务匹配）、`model_router`（决策与失败分类），不制造重复的 `model_selection.py`。
2. 路由模式字段命名为 `routing_mode`，与 GUI 已有 `mode`（对话方式）彻底分开。
3. 默认策略 `AUTO + cloud_allowed=True`，保持“本地优先、必要时降级”的既有行为；LOCAL 必须由用户显式选择。
4. `RouteDecision` / `RouteSnapshot` 均为 frozen dataclass；快照只存 provider 名与模式，恢复时重新施加模式限制，防止运行期配置漂移。
5. 不给 `stream_chat` 增加新关键字参数，而是把“禁止降级”实现为裁剪 Provider 的 `fallback=()`，兼容既有测试替身。
6. 显式传入的 Provider 对象视为用户确定选择：能力不足时保留并降级为纯对话，不被 AUTO 偷偷换家（保持旧行为）。
7. 鉴权失败仍允许换备用 Key / 备用提供方（与既有测试一致），但失败类型通过 `FailureKind` 明确区分；上下文超限与非法请求标记为不可重试。

## 5. 具体实现
- `ModelRouter.decide()`：LOCAL 只认 local；API 只认 cloud；AUTO 按 task/capability/availability/cloud_allowed 选择，并记录 `reason`。`_limit_fallback()` 按模式裁剪备用链。
- `restore_route()`：从冻结快照恢复，若快照来源与当前模式冲突则抛 `RouteError(USER_DENIED)`。
- `FailureKind` + `classify_http()` / `classify_error()`：`auth / timeout / rate_limit / context_overflow / unsupported_tool / user_denied / unavailable / invalid_request / unknown`；`ProviderError.kind` 向后兼容默认 UNKNOWN。
- `user_config` 升 schema v2：新增 `routing.{mode,cloud_allowed,default_provider}`；v1 文件无该段时回落默认并平滑升级。
- `RequestContext` 新增尾部可选 `route` 字段，进入 `as_dict()`；GUI 在 `_ask` 启动时读一次策略快照并冻结进 context。
- GUI 设置页新增“模型路由模式”与“允许云端”开关；CLI/GUI 新增 `--route-mode` / `--no-cloud` 单次覆盖。
- 清理 `llm_client.py` 中被覆盖的旧 `stream_chat` 定义。

## 6. 新增测试
`test_model_policy.py`（6）、`test_model_router.py`（11）、`test_model_fallback.py`（3）、`test_request_context.py` 追加冻结快照测试（1）。合计 21 个新用例。

## 7. 定向测试结果
`test_provider_fallback / test_agent_loop / test_conversation_service / test_worker_error_paths / test_user_config / test_request_context` + 3 个新测试模块：全部通过（退出码 0）。

## 8. 全量测试结果
593 passed, 1 skipped（退出码 0）；唯一告警为 chromadb 的 `asyncio.iscoroutinefunction` DeprecationWarning，与本次改动无关。
`compileall` 通过；`git diff --check` 通过；密钥扫描未发现真实凭据（仅测试占位符）。

## 9. 遗留问题
1. `core/run_log.py` 的全局 `_session`、`llm_client._stats_hook` 为进程级状态，按计划留待 Phase 6 处理。
2. `core/rag.py`、`core/vision.py`、`core/device_manual.py`、`core/parallel.py` 仍显式指定 Provider 调用 `stream_chat`；它们不是 Agent 对话入口，本阶段未强制改道，登记为 P6/P9 的边界。
3. 并行模式只做 LOCAL/禁云过滤，未接入完整 AUTO 能力评分（计划允许第一版只做可解释策略）。

## 10. 验收表
| 验收项 | 结果 |
|---|---|
| 所有 Agent 模型调用经过统一路由入口 | ✅ agent / conversation_service / GUI / CLI |
| LOCAL 硬隔离云端（含 fallback） | ✅ 单测 + 集成测试 |
| API 模式不自动使用本地模型 | ✅ 单测 |
| AUTO 选择过程可解释 | ✅ `RouteDecision.reason` |
| 请求路由配置启动时冻结 | ✅ `RouteSnapshot` 进 `RequestContext` |
| 失败类型明确区分 | ✅ `FailureKind` 9 类 |
| 原有 Provider 功能不退化 | ✅ 全量回归 |
| 敏感信息不进日志/提示词 | ✅ `describe()` 不含 Key，密钥扫描通过 |
| 新增测试全部通过 | ✅ 21/21 |
| 全量回归通过 | ✅ 593 passed, 1 skipped |

## 11. Git Commit Hash
`94b49832fb554aec051727de15615d8e7adc5dff`

## 12. 下一阶段依赖
Phase 6（GUI 事件身份与请求生命周期隔离）可基于本阶段的 frozen `RequestContext.route` 与 `meta.route` 继续完成事件绑定；本阶段未在 Phase 5 之外修改核心模块。
