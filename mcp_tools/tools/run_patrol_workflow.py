"""MCP 工具 run_patrol_workflow：跑一次只读网络巡检并出报告。

为什么做成「一个工具」而不是让模型自己串工具
--------------------------------------------
巡检有固定依赖顺序（台账 → 连通性 → 基础信息 → 配置 → 差异 → 拓扑 → 报告），
让模型临场编排会出现「先比配置再采集」这种顺序错误，也会漏掉关键步骤。
这里把顺序固化在工作流定义里，模型只决定「跑哪些设备」。

安全性：本工作流**只读**（动作全部登记为 L0），不下发任何配置命令；
命令执行前还会逐条过 ``command_guard``。
"""
from __future__ import annotations

from mcp_tools.tools import _bootstrap  # noqa: F401  (sys.path 兜底)

MAX_TEXT = 4000


def run_patrol_workflow(devices: str = "", session: str = "",
                        timeout: float = 900.0) -> str:
    """执行只读巡检工作流（台账→连通性→基础信息→配置→差异→拓扑→报告）。

    只读，不会修改设备配置。适合「巡检一下实验拓扑」「看看配置有没有变」这类请求。

    Args:
        devices: 只巡检这些设备，逗号分隔的名称/IP；留空表示本工作区全部设备
        session: 会话标识（客户端可信注入，必填；留空直接拒绝，不落到 default 会话）
        timeout: 整体超时（秒），默认 900

    Returns:
        逐步结论摘要 + 报告文件路径。失败步骤会明确标出，不会算成成功。
    """
    from core import workflow_patrol
    from mcp_tools.tools import _bootstrap

    if err := _bootstrap.require_session(session, "执行只读巡检工作流"):
        return err
    wanted = [x.strip() for x in str(devices or "").replace("，", ",").split(",")
              if x.strip()]
    try:
        result = workflow_patrol.run_patrol(session=str(session or ""),
                                            devices=wanted,
                                            timeout=float(timeout or 900.0))
    except Exception as e:  # noqa: BLE001  工具层不抛异常，转成可读文本
        return f"巡检未能执行：{type(e).__name__}: {e}"

    text = workflow_patrol.summarize(result)
    if not result.report_path:
        text += "\n（本次没有生成报告文件；失败原因见上）"
    return text[:MAX_TEXT]
