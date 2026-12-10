"""fixplan1 Phase 4 — 拓扑数据会话作用域测试。

验证 agent 注入走冻结 session 对应的会话快照；A/B 两份快照互不串味；
无 session 时回落全局快照（CLI / 旧调用兼容）；保存与读取同路径；
6 个拓扑 MCP 工具都带 session 参数并把读写入口绑定到会话快照。

全部离线：临时 session 目录（conftest autouse 夹具已隔离 SESSIONS_DIR），
不连设备、不发网络请求。
"""
import inspect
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


# ---------------------------------------------------------------- 6 个 MCP 工具入口
TOPO_TOOLS = [
    ("mcp_tools.tools.discover_topology", "discover_topology"),
    ("mcp_tools.tools.load_discovered_topology", "load_discovered_topology"),
    ("mcp_tools.tools.topology_summary", "topology_summary"),
    ("mcp_tools.tools.topology_mermaid", "topology_mermaid"),
    ("mcp_tools.tools.capture_topology", "capture_topology"),
    ("mcp_tools.tools.get_topology_snapshot", "get_topology_snapshot"),
]


@pytest.mark.parametrize("module_name,fn_name", TOPO_TOOLS)
def test_topo_tools_accept_session(module_name, fn_name):
    """6 个拓扑工具签名都必须带可选 session（client 据此可信注入）。"""
    mod = __import__(module_name, fromlist=[fn_name])
    fn = getattr(mod, fn_name)
    sig = inspect.signature(fn)
    assert "session" in sig.parameters, f"{fn_name} 缺 session 参数"
    assert sig.parameters["session"].default == "", f"{fn_name} 的 session 应有空默认值"


def test_read_tools_use_session_snapshot(monkeypatch):
    """读工具（泛洪 3 个 + 视觉 1 个）读的是本会话快照，不读全局。"""
    from mcp_tools.tools import (get_topology_snapshot as gts,
                                 load_discovered_topology as ldt,
                                 topology_mermaid as tm,
                                 topology_summary as ts)

    seen = []
    # 拦截下游读取，记录调用方传的 session；构造最小假快照让工具走完整路径
    def fake_flood_load(*args, **kwargs):
        seen.append(("flood", kwargs.get("session", "")))
        return tf.Topology(devices=["10.0.0.1:2001"], generated="2026-12-10 10:00:00")

    def fake_vision_load(*args, **kwargs):
        seen.append(("vision", kwargs.get("session", "")))
        return {"description": "拓扑描述", "time": "2026-12-10 10:00:00"}

    monkeypatch.setattr(tf, "load_snapshot", fake_flood_load)
    monkeypatch.setattr(tf, "snapshot_age_min", lambda *a, **k: 1.0)
    monkeypatch.setattr(auto_topology, "load_snapshot", fake_vision_load)
    monkeypatch.setattr(auto_topology, "snapshot_age_h", lambda *a, **k: 1.0)

    ldt.load_discovered_topology(session="sess-a")
    ts.topology_summary(session="sess-a")
    tm.topology_mermaid(session="sess-a")
    gts.get_topology_snapshot(session="sess-a")

    assert seen == [("flood", "sess-a")] * 3 + [("vision", "sess-a")]


def test_capture_topology_passes_session(monkeypatch):
    """capture_topology 把 session 透传给 auto_inspect（快照写会话目录）。"""
    from mcp_tools.tools import capture_topology as ct

    seen = {}

    def fake_inspect(*args, **kwargs):
        seen["session"] = kwargs.get("session", "")
        return {"ok": True, "action": "captured", "description": "拓扑",
                "message": "", "image": ""}

    monkeypatch.setattr(auto_topology, "auto_inspect", fake_inspect)
    ct.capture_topology(session="sess-cap")
    assert seen["session"] == "sess-cap"


def test_discover_topology_scopes_devices_and_snapshot(monkeypatch):
    """discover_topology 按 session 反查工作区取设备，快照写会话目录。"""
    from mcp_tools.tools import discover_topology as dt
    from core import device_registry as dr

    fake_devices = [{"name": "SW1", "transport": "telnet", "host": "10.0.0.1", "port": 2001}]
    seen = {}
    monkeypatch.setattr(dr, "workspace_for_session", lambda s: f"ws-of-{s}")
    monkeypatch.setattr(dr, "list_devices",
                        lambda ws: seen.setdefault("ws", ws) and fake_devices)

    def fake_discover(devs, **kwargs):
        seen["devs"] = devs
        seen["session"] = kwargs.get("session", "")
        seen["save"] = kwargs.get("save")
        return tf.Topology(devices=["10.0.0.1:2001"], generated="2026-12-10 10:00:00")

    monkeypatch.setattr(tf, "discover", fake_discover)
    out = dt.discover_topology(session="sess-disc")
    assert seen["ws"] == "ws-of-sess-disc"
    assert seen["devs"] == fake_devices
    assert seen["session"] == "sess-disc"
    assert "sess-disc" in out  # 落盘提示带会话标识
