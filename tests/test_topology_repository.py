"""fixplan1 Phase 4（第一步）— 拓扑注入的会话作用域测试。

验证 agent 注入走冻结 session 对应的会话快照；A/B 两份快照互不串味；
无 session 时回落全局快照（CLI / 旧调用兼容）；保存与读取同路径。

全部离线：临时 session 目录（conftest autouse 夹具已隔离 SESSIONS_DIR），
不连设备、不发网络请求。
"""
import json

import pytest

from core import agent as ag
from core import auto_topology, session_skills as ss, topology_flood as tf
from core.agent import run_agent
from core.request_context import RequestContext


# ---------------------------------------------------------------- helpers
def _write_flood(sid: str, device: str, sysname: str) -> None:
    """给会话写一份最小泛洪快照。"""
    p = tf.session_snapshot_path(sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "devices": [device], "levels": {device: 1}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [],
        "links": [], "generated": "2026-12-10 10:00:00",
        "results": [{"name": device, "sysname": sysname, "model": "S5700"}],
    }, ensure_ascii=False), encoding="utf-8")


def _write_vision(sid: str, text: str) -> None:
    """给会话写一份最小视觉巡检快照（需新鲜）。"""
    import datetime

    jp, _ = auto_topology.session_snapshot_paths(sid)
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps({
        "description": text, "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": "eNSP", "model": "fake", "image": "",
    }, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 路径隔离
def test_session_snapshot_paths_are_distinct():
    a = tf.session_snapshot_path("sess-a")
    b = tf.session_snapshot_path("sess-b")
    assert a != b
    assert a.name == b.name == "topology_discovered.json"


def test_flood_load_isolated_between_sessions():
    _write_flood("sess-a", "10.0.0.1:2001", "SW-A")
    _write_flood("sess-b", "10.0.0.2:2002", "SW-B")
    assert tf.load_snapshot(session="sess-a").devices == ["10.0.0.1:2001"]
    assert tf.load_snapshot(session="sess-b").devices == ["10.0.0.2:2002"]


def test_vision_load_isolated_between_sessions():
    _write_vision("sess-a", "A 会话拓扑描述")
    _write_vision("sess-b", "B 会话拓扑描述")
    assert "A 会话" in auto_topology.load_snapshot("sess-a")["description"]
    assert "B 会话" in auto_topology.load_snapshot("sess-b")["description"]


def test_save_then_load_same_session(tmp_path, monkeypatch):
    """save_snapshot(session=) 写会话路径，load_snapshot(session=) 能读回。"""
    sid = "sess-write"
    topo = tf.Topology(devices=["10.1.1.1:2001"], generated="2026-12-10 10:05:00")
    path = tf.save_snapshot(topo, session=sid)
    assert path == tf.session_snapshot_path(sid)
    back = tf.load_snapshot(session=sid)
    assert back is not None and back.devices == ["10.1.1.1:2001"]


def test_no_session_falls_back_to_global(tmp_path, monkeypatch):
    """无 session 时仍读全局 SNAPSHOT_PATH（CLI / 老测试兼容）。"""
    global_path = tmp_path / "topology_discovered.json"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)
    global_path.write_text(json.dumps({
        "devices": ["10.9.9.9:2099"], "links": [], "levels": {}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "generated": "2026-12-01 00:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    assert tf.load_snapshot().devices == ["10.9.9.9:2099"]
    assert tf.load_snapshot(session="sess-without-snapshot").devices == ["10.9.9.9:2099"]


# ---------------------------------------------------------------- agent 注入
@pytest.mark.anyio
async def test_agent_injects_session_own_topology(monkeypatch):
    """冻结 context 的 sid 决定注入哪份拓扑快照；A/B 请求互不串味。"""
    _write_flood("sess-a", "10.0.0.1:2001", "SW-A")
    _write_flood("sess-b", "10.0.0.2:2002", "SW-B")

    captured = []

    def fake_stream(messages, tools=None, show_thinking=True, provider=None,
                    on_think=None, on_answer=None):
        captured.append(messages[0]["content"])

        class R:
            content = "ok"
            tool_calls = []
            model = "fake"
            provider = "local"
            think_chunks = 0
            answer_chunks = 1
            usage = {}
        return R()

    monkeypatch.setattr(ag, "stream_chat", fake_stream)
    monkeypatch.setattr(ag, "print_stats", lambda r: None)
    # 禁掉其它注入噪声，只测拓扑段
    monkeypatch.setattr(ag, "_session_skill_context", lambda *a, **k: "")
    monkeypatch.setattr(ag, "_mentioned_manual_context", lambda *a, **k: "")

    ctx_a = RequestContext.create(session="sess-a", workspace_id="ws-a")
    ctx_b = RequestContext.create(session="sess-b", workspace_id="ws-b")
    try:
        await run_agent("看拓扑", None, context=ctx_a)
        await run_agent("看拓扑", None, context=ctx_b)
    finally:
        ctx_a.release()
        ctx_b.release()

    assert len(captured) == 2
    # context_for_model 注入的是设备 key（地址），不是 sysname
    assert "10.0.0.1:2001" in captured[0] and "10.0.0.2:2002" not in captured[0]
    assert "10.0.0.2:2002" in captured[1] and "10.0.0.1:2001" not in captured[1]
