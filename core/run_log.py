"""模型运行日志：把每一次 LLM 调用、每一次工具下发都落盘成 JSONL。

存在的意义：
    本地模型（Qwen3.5-9B）在真实设备上配置时，经常出现「想得很多、答得很短」
    「工具参数拼错」「命令顺序颠倒」等问题。要定位这些问题不能靠回忆，必须有
    可回溯的原始记录——每一轮的提示词、思考、回答、工具调用与设备回显都得留下。

    这些记录同时是**微调数据集的原料**：跑完一批实验后，用 tools/build_sft.py
    从里面筛出「模型做对了」的样本，导出成 SFT 的 instruction/output 对。

落盘位置：
    data/run_logs/<日期>/<会话标识>.jsonl         每次调用一行
    data/run_logs/<日期>/<会话标识>.events.jsonl  实验过程事件（设备探测、校验…）

开关：
    环境变量 NETWORKCLAW_RUNLOG = 0 时关闭（默认开启）。

会话隔离（fixplan6 Phase 2）
---------------------------
本模块**没有任何进程级会话指针**：``session_id`` / ``request_id`` 由调用方从冻结的
``RequestContext`` 取字段后显式传入。GUI 切会话不会让正在跑的请求把日志写串。

写入规范（口径 A：跨进程文件锁硬保证）
---------------------------------------
- 每条记录带 ``event_id = uuid4().hex``（跨进程唯一键）；``seq`` 不再写入时分配，
  读取时按文件内行序降级生成（展示字段，不保证跨进程严格单调）。
- 所有写入路径共用一把 OS 文件锁（Windows ``msvcrt.locking`` / Linux ``fcntl.flock``）
  串行化「写入 + flush」临界区，缺一即破坏保证——不要绕过 ``_append`` 直接写文件。
- 单条序列化后超过 ``MAX_LINE_BYTES`` 会截断长字段并标 ``truncated``；换行转义为
  ``\\n``，整条一次 write，禁止分多次写。
- ``read_session`` 逐行校验：解析失败或缺 ``event_id`` 的行判为损坏，跳过并通过
  ``LogLines.corrupt_lines`` 暴露诊断，不静默吞。
"""
from __future__ import annotations

import datetime
import json
import os
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from core.paths import BASE_DIR

LOG_ROOT = BASE_DIR / "data" / "run_logs"

#: 进程内串行锁（同一进程多线程）；跨进程由 _os_lock 的文件锁负责。两者叠加。
_LOCK = threading.Lock()

#: 单条 JSONL 记录上限（字节，含转义膨胀）。超限截断 payload 并标 truncated。
MAX_LINE_BYTES = 64 * 1024
#: 跨进程锁超时（秒）与重试间隔（秒）：超时降级告警，不静默吞。
LOCK_TIMEOUT_S = 5.0
LOCK_RETRY_S = 0.02
#: 损坏行保留的原始前缀长度（诊断用，限长避免日志爆炸）。
CORRUPT_PREFIX_LEN = 120

try:  # pragma: no cover - 平台相关导入
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
try:  # pragma: no cover - 平台相关导入
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - Linux
    _msvcrt = None


class LogLines(list):
    """日志行列表：迭代/索引行为与 ``list[dict]`` 一致，附带损坏行诊断。"""

    def __init__(self, rows: Any = (), corrupt_lines: Any = ()) -> None:
        super().__init__(rows)
        self.corrupt_lines: list[dict] = list(corrupt_lines)


def enabled() -> bool:
    return os.environ.get("NETWORKCLAW_RUNLOG", "1") not in ("0", "false", "False", "")


def _safe(name: str) -> str:
    """把会话名做成安全文件名（实验名里常有中文与顿号）"""
    s = re.sub(r"[\\/:*?\"<>|\r\n\t]", "_", (name or "default").strip())
    return s[:80] or "default"


def session_path(session_id: str, day: str | None = None) -> Path:
    """主日志文件路径：完全由显式 session_id + 日期决定，不读任何全局状态。"""
    d = LOG_ROOT / (day or datetime.date.today().isoformat())
    return d / f"{_safe(session_id)}.jsonl"


def events_path(session_id: str, day: str | None = None) -> Path:
    """过程事件日志文件路径：与主日志同目录、同会话。"""
    d = LOG_ROOT / (day or datetime.date.today().isoformat())
    return d / f"{_safe(session_id)}.events.jsonl"


@contextmanager
def _os_lock(lock_fp: Path) -> Iterator[bool]:
    """跨进程文件锁（口径 A）：
    - Linux: ``fcntl.flock`` 锁整个文件描述符（``O_CREAT`` 先建锁文件）；
    - Windows: ``msvcrt.locking`` 按字节区间，只能锁专用锁文件的固定 1 字节，
      不能锁数据文件本身，也不能越过文件尾——故先确保锁文件至少 1 字节。
    两平台统一「非阻塞 + 有限重试 + 统一超时」，超时降级为无锁写入并告警，
    但所有写入者始终走同一函数、同一锁文件绝对路径、同一取锁顺序 (S6)。
    """
    lock_fp.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_TIMEOUT_S

    def _wait_or_timeout() -> bool:
        return time.monotonic() >= deadline

    if _fcntl is not None:  # Linux / macOS：flock 锁整个 fd
        acquired = False
        # open 也可能偶发竞争，一并纳入重试
        lf = None
        while lf is None:
            try:
                lf = lock_fp.open("a+b")
            except OSError:
                if _wait_or_timeout():
                    break
                time.sleep(LOCK_RETRY_S)
        if lf is not None:
            with lf:
                while True:
                    try:
                        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)
                        acquired = True
                        break
                    except OSError:
                        if _wait_or_timeout():
                            break
                        time.sleep(LOCK_RETRY_S)
                try:
                    yield acquired
                finally:
                    if acquired:
                        _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)
        else:
            yield False
    elif _msvcrt is not None:  # Windows：msvcrt 锁专用锁文件的固定 1 字节
        acquired = False
        lf = None
        while lf is None:
            try:
                # 用 "a+b" 确保存在；open 阶段也会与另一进程的首次创建竞争，纳入重试
                lf = lock_fp.open("a+b")
                lf.seek(0, os.SEEK_END)
                if lf.tell() == 0:            # 锁字节不能越过文件尾 → 先写占位字节
                    lf.write(b"\0")
                    lf.flush()
                lf.seek(0)
            except OSError:
                if lf is not None:
                    lf.close()
                    lf = None
                if _wait_or_timeout():
                    break
                time.sleep(LOCK_RETRY_S)
        if lf is not None:
            with lf:
                fd = lf.fileno()
                while True:
                    try:
                        _msvcrt.locking(fd, _msvcrt.LK_NBLCK, 1)
                        acquired = True
                        break
                    except OSError:
                        if _wait_or_timeout():
                            break
                        time.sleep(LOCK_RETRY_S)
                try:
                    yield acquired
                finally:
                    if acquired:
                        lf.seek(0)
                        try:
                            _msvcrt.locking(fd, _msvcrt.LK_UNLCK, 1)
                        except OSError:
                            pass
        else:
            yield False
    else:  # 无锁平台：告警降级（不静默）
        yield False

    if not acquired:
        print(f"[run_log] 文件锁获取超时（{lock_fp.name}），本次写入未串行化",
              file=sys.stderr)


def _bounded_dumps(row: dict) -> str:
    """序列化为单行（换行转义）；超限截断长 payload 并标 truncated。"""
    line = json.dumps(row, ensure_ascii=False)
    if len(line.encode("utf-8")) <= MAX_LINE_BYTES:
        return line
    trimmed = dict(row)
    for key, value in list(trimmed.items()):
        if isinstance(value, str) and len(value) > 2000:
            trimmed[key] = value[:2000] + "…(truncated)"
    trimmed["truncated"] = True
    line = json.dumps(trimmed, ensure_ascii=False)
    if len(line.encode("utf-8")) <= MAX_LINE_BYTES:
        return line
    # 仍超限（极端大 args）：只保留元数据，丢弃 payload，明确标注拒写原因
    core = {k: trimmed.get(k) for k in
            ("kind", "ts", "event_id", "session", "session_id", "request_id")}
    core["truncated"] = True
    core["payload_dropped"] = "over_64KiB"
    line = json.dumps(core, ensure_ascii=False)
    print(f"[run_log] 单条记录超限，已丢弃 payload：kind={row.get('kind')}",
          file=sys.stderr)
    return line


def _append(fp: Path, row: dict) -> None:
    """唯一的落盘出口：序列化整条 → 校验无裸换行 → 加锁追加整行 + flush。"""
    line = _bounded_dumps(row)
    if "\n" in line or "\r" in line:
        print("[run_log] 拒绝含裸换行的记录，避免撕裂 JSONL", file=sys.stderr)
        return
    fp.parent.mkdir(parents=True, exist_ok=True)
    lock_fp = fp.with_name(fp.name + ".lock")
    with _LOCK:  # 进程内线程串行，避免同进程内 msvcrt 字节锁互相干扰
        with _os_lock(lock_fp):
            with fp.open("a", encoding="utf-8") as f:  # 只追加，禁止 "w"
                f.write(line + "\n")
                f.flush()


def _stamp(row: dict, *, session_id: str, request_id: str) -> dict:
    """打上身份与时间戳：event_id 唯一键，seq 不写入（读取时降级生成）。"""
    sid = _safe(session_id)
    row.setdefault("ts", datetime.datetime.now().isoformat(timespec="seconds"))
    row["event_id"] = uuid.uuid4().hex
    row["session"] = sid            # 兼容导出排除项 ("kind","ts","seq","session")
    row["session_id"] = sid
    row["request_id"] = str(request_id or "")
    return row


def event(kind: str, *, session_id: str, request_id: str, **data: Any) -> dict:
    """记录一个过程事件（设备探测、配置下发、校验结果、人工批注…）。

    ``session_id`` / ``request_id`` 必填：由调用方从冻结 RequestContext 取字段传入。
    """
    row = _stamp({"kind": kind, **data}, session_id=session_id, request_id=request_id)
    if enabled():
        try:
            _append(events_path(session_id), row)
        except Exception as e:  # 日志绝不能影响主流程（S7：可诊断不静默）
            print(f"[run_log] event 写入失败：{type(e).__name__}: {e}", file=sys.stderr)
    return row


def log_call(*, session_id: str, request_id: str, messages: list[dict] | None,
             result: Any, elapsed: float, tag: str = "", note: str = "") -> dict:
    """记录一次 LLM 调用（由 core.llm_client.stream_chat 自动调用）。

    提示词只存摘要：系统提示词记长度，用户/工具消息记角色与前若干字符，
    避免日志文件被 4K token 的系统提示词撑爆。
    """
    msgs: list[dict] = []
    for m in messages or []:
        c = m.get("content")
        text = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
        msgs.append({
            "role": m.get("role", "?"),
            "len": len(text),
            "head": text[:400],
        })
    usage = getattr(result, "usage", None) or {}
    row = _stamp({
        "kind": "llm_call",
        "tag": tag,
        "provider": getattr(result, "provider", ""),
        "model": getattr(result, "model", ""),
        "elapsed_s": round(elapsed, 2),
        "messages": msgs,
        "answer": (getattr(result, "content", "") or ""),
        "answer_len": len(getattr(result, "content", "") or ""),
        "tool_calls": getattr(result, "tool_calls", []) or [],
        "think_chunks": getattr(result, "think_chunks", 0),
        "answer_chunks": getattr(result, "answer_chunks", 0),
        "usage": usage,
        "note": note,
    }, session_id=session_id, request_id=request_id)
    if enabled():
        try:
            _append(session_path(session_id), row)
        except Exception as e:
            print(f"[run_log] log_call 写入失败：{type(e).__name__}: {e}", file=sys.stderr)
    return row


def log_step(*, session_id: str, request_id: str, round_no: int, name: str,
             args: dict, output: str) -> dict:
    """记录 Agent 循环里的一次工具调用（命令下发 + 设备回显）。"""
    row = _stamp({
        "kind": "tool_step",
        "round": round_no,
        "tool": name,
        "args": args,
        "output": (output or "")[:4000],
        "output_len": len(output or ""),
    }, session_id=session_id, request_id=request_id)
    if enabled():
        try:
            _append(session_path(session_id), row)
        except Exception as e:
            print(f"[run_log] log_step 写入失败：{type(e).__name__}: {e}", file=sys.stderr)
    return row


def read_session(session_id: str, day: str | None = None) -> LogLines:
    """读取指定会话的日志行（供复盘/导出微调数据用）。

    逐行 ``json.loads``：解析失败或缺 ``event_id`` 的行判为损坏，跳过并通过
    ``LogLines.corrupt_lines`` 暴露 ``{lineno, raw_prefix, reason}`` 诊断，不静默吞。
    ``seq`` 在这里按有效行序降级生成（展示字段）。
    """
    fp = session_path(session_id, day)
    if not fp.exists():
        return LogLines()
    rows: list[dict] = []
    corrupt: list[dict] = []
    # errors="replace"：写入被 kill 时的半个多字节字符不应让整次读取崩溃
    with fp.open("r", encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                corrupt.append({"lineno": lineno,
                                "raw_prefix": line[:CORRUPT_PREFIX_LEN],
                                "reason": "json_decode_error"})
                continue
            if not isinstance(row, dict) or not row.get("event_id"):
                corrupt.append({"lineno": lineno,
                                "raw_prefix": line[:CORRUPT_PREFIX_LEN],
                                "reason": "missing_event_id"})
                continue
            row["seq"] = len(rows) + 1
            rows.append(row)
    if corrupt:
        print(f"[run_log] {fp.name}：{len(corrupt)} 行损坏已隔离（corrupt_lines 可诊断）",
              file=sys.stderr)
    return LogLines(rows, corrupt)


def read_events(session_id: str, day: str | None = None) -> LogLines:
    """读取过程事件（与 read_session 同一套完整性校验口径）。"""
    fp = events_path(session_id, day)
    if not fp.exists():
        return LogLines()
    rows: list[dict] = []
    corrupt: list[dict] = []
    with fp.open("r", encoding="utf-8", errors="replace") as f:
        for lineno, raw in enumerate(f, 1):
            line = raw.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except (json.JSONDecodeError, ValueError):
                corrupt.append({"lineno": lineno,
                                "raw_prefix": line[:CORRUPT_PREFIX_LEN],
                                "reason": "json_decode_error"})
                continue
            if not isinstance(row, dict) or not row.get("event_id"):
                corrupt.append({"lineno": lineno,
                                "raw_prefix": line[:CORRUPT_PREFIX_LEN],
                                "reason": "missing_event_id"})
                continue
            row["seq"] = len(rows) + 1
            rows.append(row)
    return LogLines(rows, corrupt)


def list_sessions(day: str | None = None) -> list[str]:
    d = LOG_ROOT / (day or datetime.date.today().isoformat())
    if not d.exists():
        return []
    return sorted(p.name[: -len(".jsonl")] for p in d.glob("*.jsonl")
                  if not p.name.endswith(".events.jsonl"))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        day = sys.argv[2] if len(sys.argv) > 2 else None
        for s in list_sessions(day):
            print(s)
    else:
        print(f"日志根目录：{LOG_ROOT}")
        for d in sorted(LOG_ROOT.glob("*")):
            if d.is_dir():
                print(f"  {d.name}: {len(list(d.glob('*.jsonl')))} 个会话")
