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
    """MCP 会话类工具：会话必须显式给出，禁止无 session 回退全局快照。

    返回空串表示通过；非空为给模型/用户看的可读拒绝文案，工具据此直接 return。

    设计依据（fixplan6 Phase 3）：拓扑快照的「全局路径」只服务 CLI（无会话上下文），
    MCP 请求一律绑定具体会话。若允许 MCP 在 session 为空时读全局，A 会话就能读到
    别的会话/CLI 残留的拓扑，正是要消除的串味。正常路径由 client 从冻结 ctx 可信
    注入 session，必非空；这里拦的是绕过 client 的直接调用与异常路径。
    """
    if str(session or "").strip():
        return ""
    return (f"缺少会话标识：{action}必须绑定具体会话（session 由客户端可信注入），"
            "不能读取全局快照；全局路径仅供 CLI 使用。")
