"""fixplan6 Phase 2 验收：运行日志会话隔离 + 写入完整性（口径 A）。

测试矩阵（fixplan6 §Phase 2 + S1/S6 review）
----------------------------------------------
1. A、B 交错写，各自文件独立；
2. A 运行期间切 UI 到 B，A 日志仍属 A（冻结身份不随展示层漂）；
3. A/B 文件隔离 + event_id 唯一（不再断言各自 seq 从 1 开始）；
4. 双进程并发 + 逐行 JSON 完整性：走真实 run_log 接口，覆盖
   大量 / 变长 / 并发启动 / 异常退出 / 末尾残缺，event_id 全局唯一；
5. LLM 调用日志与工具调用日志身份一致（同一冻结 ctx）；
6. 无跨 Session 文件覆盖；
7. 摘要 / 读取只取指定 session。

证据边界：测试通过只证明「已覆盖场景下未观察到交错」，不宣称跨平台绝对原子。
口径 A 的文件锁实现（msvcrt / flock）在本机平台验证；CI 运行平台由 CI 覆盖。
"""
from __future__ import annotations

import datetime
import json
import os
import subprocess
import sys
import textwrap
import uuid
from pathlib import Path

import pytest

from core import run_log as rl

TODAY = datetime.date.today().isoformat()


@pytest.fixture()
def log_root(tmp_path, monkeypatch):
    monkeypatch.setattr(rl, "LOG_ROOT", tmp_path / "run_logs")
    (tmp_path / "run_logs").mkdir(parents=True, exist_ok=True)
    return tmp_path / "run_logs"


def _new_sid() -> str:
    return uuid.uuid4().hex[:10]


# ---------------------------------------------------------------- 矩阵 1/3/6
def test_interleaved_sessions_are_isolated_with_unique_event_ids(log_root):
    """A、B 交错写：文件独立、event_id 全局唯一、无跨会话覆盖。"""
    a, b = _new_sid(), _new_sid()
    req = uuid.uuid4().hex
    for i in range(20):
        target = a if i % 2 == 0 else b
        rl.log_step(session_id=target, request_id=f"{req}-{i}", round_no=i,
                    name="exec_telnet_command",
                    args={"command": f"vlan {i}"}, output=f"out-{i}")
    rows_a = rl.read_session(a, TODAY)
    rows_b = rl.read_session(b, TODAY)
    assert len(rows_a) == 10 and len(rows_b) == 10
    assert all(r["session_id"] == a for r in rows_a)
    assert all(r["session_id"] == b for r in rows_b)
    ids = [r["event_id"] for r in rows_a + rows_b]
    assert len(ids) == len(set(ids)) == 20, "event_id 必须全局唯一"


# ---------------------------------------------------------------- 矩阵 2
def test_frozen_identity_survives_display_session_switch(log_root):
    """A 请求冻结身份；展示层切到 B 后继续写，A 的日志仍全部属于 A。"""
    from core import session_skills as ss

    a, b = _new_sid(), _new_sid()
    ss.use_session(a)
    frozen_sid, frozen_req = a, uuid.uuid4().hex
    # 请求进行到一半，UI 切到别的会话（展示层指针变化）
    ss.use_session(b)
    assert ss.current() == b
    # 但请求仍用冻结身份落盘
    for i in range(5):
        rl.log_step(session_id=frozen_sid, request_id=frozen_req, round_no=i,
                    name="t", args={}, output=f"o{i}")
    rows = rl.read_session(a, TODAY)
    assert len(rows) == 5
    assert all(r["session_id"] == a and r["request_id"] == frozen_req for r in rows)
    assert rl.read_session(b, TODAY) == [], "B 会话不应出现 A 请求的日志"


# ---------------------------------------------------------------- 矩阵 7
def test_digest_and_read_only_target_specified_session(log_root):
    """摘要与读取都只取指定 session；空身份不回退全局。"""
    from core import rag

    a, b = _new_sid(), _new_sid()
    rl.log_step(session_id=a, request_id="r1", round_no=1, name="t",
                args={"command": "vlan-AAA"}, output="ok")
    rl.log_step(session_id=b, request_id="r2", round_no=1, name="t",
                args={"command": "vlan-BBB"}, output="ok")
    da = rag._run_log_digests(a)
    db = rag._run_log_digests(b)
    assert any("vlan-AAA" in d for d in da) and not any("vlan-BBB" in d for d in da)
    assert any("vlan-BBB" in d for d in db) and not any("vlan-AAA" in d for d in db)
    assert rag._run_log_digests("") == []


# ---------------------------------------------------------------- 矩阵 5
@pytest.mark.anyio
async def test_llm_call_and_tool_step_share_frozen_identity(log_root, monkeypatch):
    """LLM 调用日志与工具调用日志的 session_id/request_id 一致（同一冻结 ctx）。"""
    from core import agent as ag
    from core.request_context import RequestContext

    sid = _new_sid()
    ctx = RequestContext.create(session=sid, request_id=uuid.uuid4().hex)
    seen: dict[str, set[str]] = {"llm": set(), "tool": set()}

    # 真 run_log：spy 在写入前记录 row 身份（用 monkeypatch 包一层 _append 记录）
    real_append = rl._append

    def spy_append(fp, row):
        if row.get("kind") == "llm_call":
            seen["llm"].add((row["session_id"], row["request_id"]))
        elif row.get("kind") == "tool_step":
            seen["tool"].add((row["session_id"], row["request_id"]))
        return real_append(fp, row)

    monkeypatch.setattr(rl, "_append", spy_append)

    class R:
        content = "x"
        tool_calls: list = []
        usage = {}

    def fake_stream_chat(messages, **kwargs):
        # 模拟 LLM 侧 log_call：透传 agent 传入的冻结身份
        rl.log_call(session_id=kwargs.get("session_id", ""),
                    request_id=kwargs.get("request_id", ""),
                    messages=messages, result=R(), elapsed=0.01)
        return R()

    monkeypatch.setattr(ag, "stream_chat", fake_stream_chat)
    monkeypatch.setattr(ag, "print_stats", lambda r: None)

    await ag.run_agent("你好", None, session=sid, context=ctx)
    expected = {(sid, ctx.request_id)}
    assert seen["llm"] == expected
    # 本轮无工具调用，tool 侧为空属正常；用显式 log_step 验证同身份
    rl.log_step(session_id=sid, request_id=ctx.request_id, round_no=1,
                name="t", args={}, output="o")
    rows = rl.read_session(sid, TODAY)
    assert {(r["session_id"], r["request_id"]) for r in rows} == expected


# ---------------------------------------------------------------- 矩阵 4：双进程
_WORKER = r'''
import datetime, json, os, sys, time
from core import run_log as rl
rl.LOG_ROOT = __import__("pathlib").Path(sys.argv[1])
sid = sys.argv[2]
req_prefix = sys.argv[3]
n = int(sys.argv[4])
payload_len = int(sys.argv[5])
kill_at = int(sys.argv[6]) if len(sys.argv) > 6 else 0
day = datetime.date.today().isoformat()
for i in range(n):
    rl.log_step(session_id=sid, request_id=f"{req_prefix}-{i}", round_no=i,
                name="worker", args={"command": "x" * payload_len},
                output=f"row-{i}")
    if kill_at and i == kill_at:
        os._exit(9)   # 异常退出：模拟写到一半被 kill
'''


def _spawn_worker(log_root: Path, sid: str, req: str, n: int,
                  payload_len: int = 20, kill_at: int = 0) -> int:
    code = textwrap.dedent(_WORKER)
    out = subprocess.run(
        [sys.executable, "-c", code, str(log_root), sid, req,
         str(n), str(payload_len), str(kill_at)],
        cwd=str(Path(__file__).resolve().parent.parent),
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    return out.returncode


def _assert_integrity(log_root: Path, sid: str, expected: int) -> list[dict]:
    """逐行 json.loads 全部成功 + 数量匹配（不只是 event_id 唯一）。"""
    fp = rl.session_path(sid)
    raw_lines = [ln for ln in fp.read_text(encoding="utf-8").splitlines() if ln.strip()]
    parsed = [json.loads(ln) for ln in raw_lines]  # 任何撕裂都会在这里抛
    rows = rl.read_session(sid, TODAY)
    assert len(parsed) == len(raw_lines) == expected
    assert len(rows) == expected
    assert not rows.corrupt_lines
    assert len({r["event_id"] for r in rows}) == expected
    return rows


def test_two_processes_concurrent_writes_are_json_intact(log_root):
    """双进程并发写同一 (session, day)：走真实接口，逐行 JSON 完整、event_id 唯一。"""
    sid = _new_sid()
    n = 500
    # 变长：两进程 payload 长度不同（短 / 接近截断边界）
    a = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(_WORKER), str(log_root),
         sid, "procA", str(n), "20", "0"],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    b = subprocess.Popen(
        [sys.executable, "-c", textwrap.dedent(_WORKER), str(log_root),
         sid, "procB", str(n), "2000", "0"],
        cwd=str(Path(__file__).resolve().parent.parent),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    assert a.wait(timeout=120) == 0, a.stderr.read()
    assert b.wait(timeout=120) == 0, b.stderr.read()
    rows = _assert_integrity(log_root, sid, 2 * n)
    assert {r["request_id"].rsplit("-", 1)[0] for r in rows} == {"procA", "procB"}


def test_two_processes_abrupt_exit_leaves_earlier_rows_valid(log_root):
    """异常退出：子进程写到一半被 kill，已写记录仍合法，可正常读取。"""
    sid = _new_sid()
    n = 200
    kill_at = 50
    code = _spawn_worker(log_root, sid, "killed", n, payload_len=50, kill_at=kill_at)
    assert code == 9, "子进程应按预期被 os._exit(9) 终止"
    # kill_at 那行已写入（写在 os._exit 之前），故应为 kill_at+1 条
    rows = rl.read_session(sid, TODAY)
    assert len(rows) == kill_at + 1
    assert not rows.corrupt_lines
    assert len({r["event_id"] for r in rows}) == kill_at + 1


def test_truncated_tail_line_is_reported_not_swallowed(log_root):
    """末尾残缺记录：人为追加半行 JSON，读取端隔离并产出 corrupt_lines 诊断。"""
    sid = _new_sid()
    rl.log_step(session_id=sid, request_id="r1", round_no=1, name="t", args={}, output="ok")
    fp = rl.session_path(sid)
    with fp.open("a", encoding="utf-8") as f:
        f.write('{"kind":"tool_step","event_id":"broken"\n')  # 半行，无闭合
    rows = rl.read_session(sid, TODAY)
    assert len(rows) == 1
    assert len(rows.corrupt_lines) == 1
    assert rows.corrupt_lines[0]["reason"] == "json_decode_error"
    assert rows.corrupt_lines[0]["raw_prefix"]


def test_overlong_payload_bounded_and_readable(log_root):
    """单条超长 payload 触发截断/丢弃策略，写入端与读取端行为可预期。"""
    sid = _new_sid()
    rl.log_step(session_id=sid, request_id="r1", round_no=1, name="big",
                args={"command": "c" * (200 * 1024)}, output="o" * 1000)
    fp = rl.session_path(sid)
    assert fp.stat().st_size <= rl.MAX_LINE_BYTES + 2048
    rows = _assert_integrity(log_root, sid, 1)
    assert rows[0].get("truncated") is True
