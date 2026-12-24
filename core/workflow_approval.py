"""工作流人工审批（fixplan2 Phase 9 / P9-05）。

要解决的问题
------------
「已确认」这种布尔标记没法证明用户到底确认了**什么**：Agent 先申请审批
「重启测试交换机」，再拿这个标记去重启核心交换机，标记本身没有绑定能力。
所以本模块的审批凭据必须同时绑定四件事，少一项就拒：

1. **动作**（action）；
2. **完整参数摘要**（sha256 规范化 JSON）——参数改一个字符，摘要就变；
3. **请求身份**（workflow_id / step_id / workspace_id / session_id / request_id）；
4. **审批人**（approver）与有效期。

为什么落盘而不是只放内存
------------------------
MCP 服务端是**独立子进程**（见 ``mcp_tools/client.py``）：GUI/主进程发放的审批，
执行侧在子进程里校验。只用进程内字典会出现「界面已确认，执行器查不到」的假拒绝，
反过来若为了跑通而放宽校验，审批就形同虚设。因此凭据写
``data/workflow_approvals/<token>.json``（原子写 + 文件锁），跨进程可读。

安全约束
--------
- **一次性**：``consume()`` 校验通过后立即写 ``used_at``，同一 token 不能用第二次；
- **不可猜**：token 是 32 字节随机 hex，文件名只接受 ``[0-9a-f]{32,64}``；
- **不放宽**：校验失败抛 :class:`ApprovalDenied`，调用方不得吞掉后继续执行；
- **Agent 不能自批**：``approver`` 属于 agent/model/llm 之类一律拒绝发放——
  否则「审批」只是模型自己点了个头；
- **过期即废**：默认 10 分钟，超时文件由 ``purge_expired()`` 清走。

无 Qt / 无网络依赖。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
import time
import datetime
from pathlib import Path

from core.file_lock import file_lock
from core.paths import BASE_DIR

ROOT = BASE_DIR / "data" / "workflow_approvals"
DEFAULT_TTL = 600.0          # 10 分钟
SCHEMA_VERSION = 1

_TOKEN_RE = re.compile(r"^[0-9a-f]{32,64}$")
#: 这些 approver 名称代表「机器自己」，不能作为审批人。
_MACHINE_APPROVERS = {"agent", "model", "llm", "assistant", "bot", "ai", "system",
                      "auto", "workflow"}

#: 进程级锁（全局状态分级：锁，仅保护进程内审批 token 内存态；跨进程由 file_lock 负责）。
#: 作用域=本进程；所有者=workflow_approval；生命周期=进程启动到退出；无需会话维度。
_LOCK = threading.RLock()


class ApprovalError(RuntimeError):
    """审批层基类异常。"""


class ApprovalDenied(ApprovalError):
    """审批不可用（不存在/过期/已用/参数不符/作用域不符）。``code`` 便于上层分类。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now_ts() -> float:
    return time.time()


def _iso(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def _canonical(params) -> str:
    """规范化参数：键排序、无多余空白。摘要必须可复现。"""
    try:
        return json.dumps(params or {}, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=str)
    except (TypeError, ValueError):  # 极端情况：不可序列化对象用 repr 兜底
        return repr(params)


def digest(workflow_id: str, step_id: str, action: str, params) -> str:
    """操作摘要：动作 + 参数 + 步骤身份。审批与执行必须算出同一个值。"""
    body = "|".join([str(workflow_id or ""), str(step_id or ""),
                     str(action or ""), _canonical(params)])
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _path(token: str) -> Path:
    tok = str(token or "").strip().lower()
    if not _TOKEN_RE.match(tok):
        raise ApprovalDenied("bad_token", "审批凭据格式非法")
    return Path(ROOT) / f"{tok}.json"


def _write(path: Path, data: dict, *, locked: bool = False) -> None:
    """原子写凭据文件。

    ``locked=True`` 表示调用方已经持有 ``.approvals.lock``（``consume`` 的路径）：
    Windows 的 msvcrt 文件锁不可重入，同一进程二次加锁会直接 PermissionError。
    """
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if locked:
            _write_file(path, data)          # 调用方已持锁，不能再抢一次
        else:
            with _LOCK, file_lock(path.parent / ".approvals.lock"):
                _write_file(path, data)
    except OSError as e:
        raise ApprovalError(f"审批凭据写入失败：{type(e).__name__}: {e}") from e


def _write_file(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise ApprovalDenied("not_found", "审批凭据不存在（或已被清理）") from e
    except (OSError, ValueError) as e:
        raise ApprovalDenied("corrupt", f"审批凭据损坏：{type(e).__name__}: {e}") from e
    if not isinstance(data, dict) or not data.get("token"):
        raise ApprovalDenied("corrupt", "审批凭据字段不完整")
    return data


def issue(*, workflow_id: str, step_id: str, action: str, params: dict | None = None,
          workspace_id: str, session_id: str = "", request_id: str = "",
          approver: str, ttl: float = DEFAULT_TTL, note: str = "") -> dict:
    """发放一次性审批凭据。

    Args:
        approver: 审批人标识（**必须由人类侧提供**）。agent/model/llm 等机器标识
            会被拒绝——否则模型可以自己批准自己。
        ttl: 有效期（秒），<=0 时用默认值。

    Returns:
        凭据记录（含 ``token`` / ``digest`` / ``expires_at``）。
    """
    who = str(approver or "").strip()
    if not who:
        raise ApprovalDenied("no_approver", "缺少审批人，不能发放凭据")
    if who.lower() in _MACHINE_APPROVERS:
        raise ApprovalDenied(
            "machine_approver",
            f"审批人 {who!r} 属于机器身份，工作流不接受自动审批")

    token = secrets.token_hex(32)
    created = _now_ts()
    ttl = float(ttl or DEFAULT_TTL)
    record = {
        "token": token,
        "schema": SCHEMA_VERSION,
        "workflow_id": str(workflow_id or ""),
        "step_id": str(step_id or ""),
        "action": str(action or ""),
        "workspace_id": str(workspace_id or "default"),
        "session_id": str(session_id or ""),
        "request_id": str(request_id or ""),
        "digest": digest(workflow_id, step_id, action, params),
        "params_preview": _canonical(params)[:800],
        "approver": who,
        "note": str(note or ""),
        "created_at": _iso(created),
        "expires_at_ts": created + ttl,
        "expires_at": _iso(created + ttl),
        "used_at": "",
    }
    _write(_path(token), record)
    return record


def verify(token: str, *, workflow_id: str, step_id: str, action: str,
           params: dict | None = None, workspace_id: str,
           session_id: str = "", request_id: str = "") -> dict:
    """只校验不消耗（用于预检）。失败抛 :class:`ApprovalDenied`。"""
    path = _path(token)
    record = _read(path)
    if record.get("used_at"):
        raise ApprovalDenied("used", "该审批凭据已使用过，不能重复使用")
    if float(record.get("expires_at_ts") or 0) < _now_ts():
        raise ApprovalDenied("expired",
                             f"审批凭据已过期（{record.get('expires_at')}）")
    if str(record.get("workflow_id") or "") != str(workflow_id or ""):
        raise ApprovalDenied("wrong_workflow", "审批凭据不属于当前工作流")
    if str(record.get("step_id") or "") != str(step_id or ""):
        raise ApprovalDenied("wrong_step", "审批凭据不属于当前步骤")
    if str(record.get("action") or "") != str(action or ""):
        raise ApprovalDenied("wrong_action",
                             f"审批凭据绑定动作 {record.get('action')!r}，"
                             f"与本次 {action!r} 不符")
    actual = digest(workflow_id, step_id, action, params)
    if actual != str(record.get("digest") or ""):
        raise ApprovalDenied("params_mismatch",
                             "审批绑定的操作内容与本次实际参数不一致，拒绝执行")
    for key, value in (("workspace_id", workspace_id),
                       ("session_id", session_id),
                       ("request_id", request_id)):
        if not value:
            continue        # 调用方没给就不比对；给了就必须相符
        if str(record.get(key) or "") != str(value):
            raise ApprovalDenied(f"scope_mismatch",
                                 f"审批凭据的 {key} 与当前请求不符")
    return record


def consume(token: str, *, workflow_id: str, step_id: str, action: str,
            params: dict | None = None, workspace_id: str,
            session_id: str = "", request_id: str = "") -> dict:
    """校验并消耗凭据（一次性）。校验与写入 used_at 在同一把文件锁内完成。"""
    path = _path(token)
    with _LOCK, file_lock(Path(ROOT) / ".approvals.lock"):
        record = verify(token, workflow_id=workflow_id, step_id=step_id,
                        action=action, params=params, workspace_id=workspace_id,
                        session_id=session_id, request_id=request_id)
        record["used_at"] = _iso(_now_ts())
        _write(path, record, locked=True)
    return record


def purge_expired(now: float | None = None) -> int:
    """清理过期或已使用的凭据文件。返回删除数量（损坏文件不动，留证据）。"""
    folder = Path(ROOT)
    if not folder.exists():
        return 0
    now = _now_ts() if now is None else float(now)
    removed = 0
    for path in folder.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        expired = float(data.get("expires_at_ts") or 0) < now
        used = bool(data.get("used_at"))
        if expired or used:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def list_recent(limit: int = 20) -> list[dict]:
    """最近发放的凭据（不含 token 明文，只给摘要与审批人，供审计展示）。"""
    folder = Path(ROOT)
    if not folder.exists():
        return []
    rows: list[dict] = []
    for path in folder.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            rows.append({k: data.get(k) for k in
                         ("action", "step_id", "workspace_id", "approver",
                          "created_at", "expires_at", "used_at", "digest")})
    rows.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return rows[:max(1, int(limit))]
