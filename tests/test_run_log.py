"""core/run_log.py 单元测试：显式身份写入 / 会话隔离 / 开关 / 完整性诊断。

fixplan6 Phase 2：run_log 已无进程级会话状态，所有写入必须显式传 session_id /
request_id。测试里把 LOG_ROOT 指向 tmp_path，避免污染真实运行日志。
"""
import datetime
import json
import uuid

import pytest

from core import run_log as rl

TODAY = datetime.date.today().isoformat()


@pytest.fixture()
def isolated_log(tmp_path, monkeypatch):
    """把日志根指向临时目录。Phase 2 后模块无会话状态，无需复位全局。"""
    monkeypatch.setattr(rl, "LOG_ROOT", tmp_path / "run_logs")
    return tmp_path / "run_logs"


def _sid() -> str:
    return uuid.uuid4().hex[:8]


def test_safe_name_strips_path_chars():
    """实验名常带中文与顿号，还可能有斜杠——必须转成安全文件名。"""
    assert "/" not in rl._safe("01-ACL/IP-PREFIX")
    assert rl._safe("") == "default"
    assert len(rl._safe("x" * 200)) <= 80


def test_event_written_and_read_back(isolated_log):
    sid = _sid()
    rid = uuid.uuid4().hex
    rl.event("device_probe", session_id=sid, request_id=rid,
             name="LSW1", port=2000, ok=True)
    rl.event("verify", session_id=sid, request_id=rid, name="LSW1", pct=100.0)
    rows = rl.read_events(sid)
    assert [r["kind"] for r in rows] == ["device_probe", "verify"]
    # 每条都自动盖了时间戳、event_id、会话/请求身份；seq 读取时按行序降级生成
    assert rows[0]["name"] == "LSW1"
    assert "ts" in rows[0]
    assert rows[0]["seq"] == 1 and rows[1]["seq"] == 2
    assert rows[0]["session_id"] == sid and rows[0]["request_id"] == rid
    assert re_is_hex(rows[0]["event_id"])
    assert rows[0]["event_id"] != rows[1]["event_id"]


def re_is_hex(value: str, length: int = 32) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    return all(c in "0123456789abcdef" for c in value)


def test_log_step_truncates_long_output(isolated_log):
    """设备回显可能上千行，落盘要截断，避免日志文件失控。"""
    sid, rid = _sid(), uuid.uuid4().hex
    row = rl.log_step(session_id=sid, request_id=rid, round_no=1,
                      name="exec_telnet_command",
                      args={"command": "display current-configuration"},
                      output="x" * 9000)
    assert len(row["output"]) == 4000
    assert row["output_len"] == 9000          # 原始长度仍保留，便于判断是否被截断


def test_read_session_roundtrip(isolated_log):
    sid, rid = _sid(), uuid.uuid4().hex
    rl.log_step(session_id=sid, request_id=rid, round_no=1, name="toolA", args={}, output="o1")
    rl.log_step(session_id=sid, request_id=rid, round_no=2, name="toolB", args={}, output="o2")
    rows = rl.read_session(sid, TODAY)
    assert [r["tool"] for r in rows] == ["toolA", "toolB"]
    assert [r["seq"] for r in rows] == [1, 2]


def test_read_session_missing_returns_empty(isolated_log):
    assert rl.read_session("不存在的会话", TODAY) == []


def test_read_session_isolated_by_session(isolated_log):
    """A、B 两个会话显式身份写入，文件独立、互不串味。"""
    a, b = _sid(), _sid()
    rl.log_step(session_id=a, request_id="r1", round_no=1, name="toolA", args={}, output="A")
    rl.log_step(session_id=b, request_id="r2", round_no=1, name="toolB", args={}, output="B")
    assert [r["tool"] for r in rl.read_session(a, TODAY)] == ["toolA"]
    assert [r["tool"] for r in rl.read_session(b, TODAY)] == ["toolB"]


def test_list_sessions_excludes_events(isolated_log):
    """会话列表来自 <会话>.jsonl，`.events.jsonl` 是附属文件不算独立会话。"""
    lab_a, lab_b = _sid(), _sid()
    rl.event("x", session_id=lab_a, request_id="r", a=1)
    rl.log_step(session_id=lab_b, request_id="r", round_no=1, name="t", args={}, output="o")
    names = rl.list_sessions(TODAY)
    assert lab_b in names
    assert not any(n.endswith(".events") for n in names)
    assert lab_a not in names, "只有 events 的会话不进列表"


def test_disabled_switch_writes_nothing(isolated_log, monkeypatch):
    """NETWORKCLAW_RUNLOG=0 时不再落盘（但函数仍返回记录，便于调用方复用）。"""
    monkeypatch.setenv("NETWORKCLAW_RUNLOG", "0")
    sid = _sid()
    row = rl.event("device_probe", session_id=sid, request_id="r", name="LSW1")
    assert row["kind"] == "device_probe"          # 返回值照给
    assert not rl.events_path(sid).exists(), "关闭后不应创建文件"


def test_enabled_default_true(isolated_log, monkeypatch):
    monkeypatch.delenv("NETWORKCLAW_RUNLOG", raising=False)
    assert rl.enabled() is True
    monkeypatch.setenv("NETWORKCLAW_RUNLOG", "false")
    assert rl.enabled() is False


def test_log_call_captures_summary_not_full_prompt(isolated_log):
    """提示词只存摘要（角色 + 长度 + 头部），否则 4K token 的系统提示会撑爆日志。"""

    class R:
        provider, model = "local", "Qwen3.5-9B"
        content = "答案"
        tool_calls: list = []
        think_chunks = answer_chunks = 0
        usage = {"total_tokens": 10}

    sid, rid = _sid(), uuid.uuid4().hex
    row = rl.log_call(session_id=sid, request_id=rid,
                      messages=[{"role": "system", "content": "S" * 5000}],
                      result=R(), elapsed=1.234)
    assert row["kind"] == "llm_call"
    assert row["messages"][0]["len"] == 5000
    assert len(row["messages"][0]["head"]) == 400    # 只留头部
    assert row["elapsed_s"] == 1.23


def test_missing_event_id_line_is_reported_not_swallowed(isolated_log):
    """旧格式（缺 event_id）或损坏行：跳过 + corrupt_lines 诊断，不静默吞。"""
    sid = _sid()
    fp = rl.session_path(sid)
    fp.parent.mkdir(parents=True, exist_ok=True)
    fp.write_text(
        json.dumps({"kind": "tool_step", "tool": "legacy", "session": sid}) + "\n"
        + '{"kind": "tool_step", "tool": "half"\n' + "\n",  # 半行损坏
        encoding="utf-8",
    )
    rows = rl.read_session(sid, TODAY)
    assert rows == [], "缺 event_id / 解析失败的行都应被隔离"
    assert len(rows.corrupt_lines) == 2
    reasons = [c["reason"] for c in rows.corrupt_lines]
    assert "missing_event_id" in reasons
    assert "json_decode_error" in reasons
    assert all(c["lineno"] >= 1 and c["raw_prefix"] for c in rows.corrupt_lines)


def test_overlong_payload_is_bounded(isolated_log):
    """超长 payload 触发截断（64KiB 上限），event_id 仍在，读取端能正常解析。"""
    sid = _sid()
    rl.log_step(session_id=sid, request_id="r", round_no=1, name="big",
                args={"command": "x" * (100 * 1024)}, output="y" * (100 * 1024))
    rows = rl.read_session(sid, TODAY)
    assert len(rows) == 1
    assert rows[0]["event_id"]
    assert rows[0].get("truncated") is True
    fp = rl.session_path(sid)
    assert fp.stat().st_size <= rl.MAX_LINE_BYTES + 1024
