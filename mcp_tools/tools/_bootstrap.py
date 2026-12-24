"""单工具模块的公共支撑：项目根路径引导 + 回显截断。

为什么不用装饰器而用普通函数：
    工具文件只写裸函数（不带 @mcp.tool），由服务端注册中心 `mcp.tool(fn)` 装配。
    好处是工具函数可以脱离 MCP 运行时被直接调用（测试、脚本、复用）。

导入约定：
    每个工具文件顶部先 `from mcp_tools.tools import _bootstrap`（为 sys.path 兜底），
    再导入 core。服务端被 MCP 客户端以「任意工作目录」拉起，没有这一步会
    `ModuleNotFoundError: core`。
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# 回显过长会挤爆模型上下文：统一在工具层截断（原始内容仍在运行日志里）
MAX_OUTPUT = 6000


def truncate(text: str, limit: int = MAX_OUTPUT,
             note: str = "可用 display ... | include 缩小范围") -> str:
    """截断过长回显，并在尾部说明共多少字、怎么缩小范围。"""
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n...（回显共 {len(text)} 字，已截断；{note}）"


def relpath(path: str) -> str:
    """把绝对路径转成项目内相对路径（给用户看更短）；失败时原样返回。"""
    if not path:
        return ""
    try:
        return Path(path).resolve().relative_to(PROJECT_ROOT).as_posix()
    except (ValueError, OSError):
        return path


def require_session(session: str, action: str) -> str:
    """MCP 会话类工具：会话必须显式给出，禁止无 session 静默回退。

    返回空串表示通过；非空为给模型/用户看的可读拒绝文案，工具据此直接 return。

    设计依据（fixplan6 Phase 3 + 全局状态隔离 FixPlan §8）：「留空＝当前对话 /
    default / 全局路径」只服务显式 CLI 兼容入口与 UI 展示层；MCP 作为独立请求入口
    一律绑定具体会话。若允许空身份，A 请求就会读到 `.current` 指向的 B 会话数据，
    或把巡检报告/命令历史/手册写进别人的会话目录，正是要消除的串味。
    正常路径由 client 从冻结 RequestContext 可信注入 session，必非空；本门禁拦的是
    空身份异常路径与绕过 client 的直接调用。
    """
    if str(session or "").strip():
        return ""
    return (f"缺少会话标识：{action} 必须绑定具体会话（session 由客户端可信注入），"
            "不能回退到当前对话、default 或全局路径；留空语义仅供显式 CLI 与展示层使用。")
