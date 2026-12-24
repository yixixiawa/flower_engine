"""全局隔离 Phase 1：拓扑视觉/泛洪快照会话隔离与 CLI 显式全局边界。

覆盖执行规划 Phase 1 测试矩阵：
- MCP capture_topology 缺 session 在截图/模型/写盘前拒绝；
- auto_topology / topology_flood / Repository 六个会话端口空身份拒绝、A 无快照不回落全局；
- A/B 捕获各写各路径；Agent A 无快照时不读全局旧文件；
- CLI 显式全局读取（cli_* API 与 topology_flood --from-snapshot）仍工作。
"""
from __future__ import annotations

import datetime
import json

import pytest

from core import agent as ag
from core import auto_topology, topology_flood as tf
from core import topology_repository as repo
from core.request_context import RequestContext
from core.session_skills import SessionError


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _write_flood_file(path, device: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "devices": [device], "levels": {device: 1}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "links": [],
        "generated": "2026-12-10 10:00:00",
    }, ensure_ascii=False), encoding="utf-8")


def _write_vision_file(path, desc: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "description": desc, "time": _now(), "window": "eNSP",
        "model": "fake", "image": "",
    }, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- MCP 缺身份
def test_capture_topology_missing_session_refuses_before_side_effects(
        tmp_path, monkeypatch):
    from mcp_tools.tools import capture_topology as ct

    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", tmp_path / "g.json")
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", tmp_path / "g.md")
    calls: list[str] = []

    def boom(*args, **kwargs):
        calls.append("side-effect")
        raise AssertionError("缺 session 不应进入截图/模型/写盘")

    monkeypatch.setattr(auto_topology, "auto_inspect", boom)
    monkeypatch.setattr(auto_topology.screen_capture, "capture", boom)

    out = ct.capture_topology(session="")

    assert "缺少会话标识" in out and "全局" in out
    assert calls == []
    assert not (tmp_path / "g.json").exists()
    assert not (tmp_path / "g.md").exists()


@pytest.mark.parametrize("tool,args", [
    ("validate_topology", ()),
    ("analyze_device_impact", ("SW1",)),
    ("analyze_link_impact", ("SW1", "AR1")),
    ("analyze_redundancy", ()),
    ("find_network_path", ("A", "B")),
    ("compare_topology_snapshots", ()),
])
def test_topology_analysis_mcp_tools_reject_missing_session(tool, args):
    import importlib

    mod = importlib.import_module(f"mcp_tools.tools.{tool}")
    out = getattr(mod, tool)(*args, session="")
    assert "缺少会话标识" in out
    assert "全局" in out


# ---------------------------------------------------------------- auto_topology
def test_auto_topology_session_paths_isolated_and_cli_global_explicit(
        tmp_path, monkeypatch):
    gjson = tmp_path / "global.json"
    gmd = tmp_path / "global.md"
    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", gjson)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", gmd)
    _write_vision_file(gjson, "GLOBAL-VISION")

    for call in (
        lambda: auto_topology.load_snapshot(),
        lambda: auto_topology.context_for_model(),
        lambda: auto_topology.session_snapshot_paths(""),
    ):
        with pytest.raises(SessionError):
            call()

    # A 没有自己的快照：即使全局有旧文件也返回无数据
    assert auto_topology.load_snapshot(session="cap-A") is None
    assert auto_topology.context_for_model(session="cap-A") == ""
    # 显式 CLI 全局读取仍工作
    assert "GLOBAL-VISION" in auto_topology.cli_load_snapshot()["description"]
    assert "GLOBAL-VISION" in auto_topology.cli_context_for_model()

    auto_topology._save_snapshot(
        {"description": "A 视觉结论", "time": _now(), "window": "eNSP"},
        session="cap-A")
    auto_topology._save_snapshot(
        {"description": "B 视觉结论", "time": _now(), "window": "eNSP"},
        session="cap-B")
    a_json, a_md = auto_topology.session_snapshot_paths("cap-A")
    b_json, _ = auto_topology.session_snapshot_paths("cap-B")
    assert a_json != b_json and a_md.exists()
    assert "A 视觉结论" in auto_topology.load_snapshot(session="cap-A")["description"]
    assert "B 视觉结论" in auto_topology.load_snapshot(session="cap-B")["description"]
    assert "A 视觉结论" not in auto_topology.load_snapshot(session="cap-B")["description"]
    # 全局旧文件未被会话写入覆盖
    assert "GLOBAL-VISION" in auto_topology.cli_load_snapshot()["description"]


def test_auto_inspect_requires_scope_before_capture(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(auto_topology.screen_capture, "capture",
                        lambda *a, **k: calls.append("capture") or {"ok": False})
    with pytest.raises(SessionError):
        auto_topology.auto_inspect(session="")
    with pytest.raises(SessionError):
        auto_topology.auto_inspect(session="cap-A", cli_global=True)
    assert calls == []


def test_auto_inspect_writes_each_session_own_snapshot(tmp_path, monkeypatch):
    from core import providers, vision

    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", tmp_path / "g.json")
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", tmp_path / "g.md")

    class _FakeProvider:
        name = "fake-vision"

    descriptions = iter(["A 视觉结论", "B 视觉结论"])
    monkeypatch.setattr(providers, "vision_capable", lambda: _FakeProvider())
    monkeypatch.setattr(vision, "describe_image", lambda image, **kw: next(descriptions))
    monkeypatch.setattr(auto_topology.screen_capture, "capture", lambda keyword: {
        "ok": True, "image": tmp_path / "shot.png",
        "window": {"title": "eNSP"}, "changed": 1.0,
    })

    r_a = auto_topology.auto_inspect(session="cap-A")
    r_b = auto_topology.auto_inspect(session="cap-B")
    assert r_a["ok"] and r_b["ok"]
    assert "A 视觉结论" in auto_topology.load_snapshot(session="cap-A")["description"]
    assert "B 视觉结论" in auto_topology.load_snapshot(session="cap-B")["description"]
    assert "B 视觉结论" not in auto_topology.load_snapshot(session="cap-A")["description"]
    assert not (tmp_path / "g.json").exists()
    assert not (tmp_path / "g.md").exists()


# ---------------------------------------------------------------- topology_flood
def test_topology_flood_session_api_and_cli_global(tmp_path, monkeypatch):
    global_path = tmp_path / "topology_discovered.json"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)
    _write_flood_file(global_path, "GLOBAL-DEV:2099")

    with pytest.raises(SessionError):
        tf.load_snapshot()
    with pytest.raises(SessionError):
        tf.save_snapshot(tf.Topology(devices=["X:1"]))
    # A 无快照不回落全局
    assert tf.load_snapshot(session="fl-empty") is None
    # 显式 CLI 全局读取
    assert tf.cli_load_snapshot().devices == ["GLOBAL-DEV:2099"]

    topo_a = tf.Topology(devices=["A-DEV:2001"], generated="2026-12-10 10:00:00")
    topo_b = tf.Topology(devices=["B-DEV:2002"], generated="2026-12-10 10:00:00")
    topo_cli = tf.Topology(devices=["CLI-DEV:2003"], generated="2026-12-10 10:00:00")
    tf.save_snapshot(topo_a, session="fl-A")
    tf.save_snapshot(topo_b, session="fl-B")
    assert tf.load_snapshot(session="fl-A").devices == ["A-DEV:2001"]
    assert tf.load_snapshot(session="fl-B").devices == ["B-DEV:2002"]
    tf.cli_save_snapshot(topo_cli)
    assert tf.cli_load_snapshot().devices == ["CLI-DEV:2003"]
    assert tf.load_snapshot(session="fl-A").devices == ["A-DEV:2001"]


def test_topology_flood_cli_from_snapshot_reads_global(tmp_path, monkeypatch, capsys):
    global_path = tmp_path / "topology_discovered.json"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)
    monkeypatch.setattr(tf, "BASE_DIR", tmp_path)
    topo = tf.Topology(devices=["CLI-GLOBAL:2099"], generated="2026-12-10 10:00:00")
    tf.cli_save_snapshot(topo)

    rc = tf.main(["--from-snapshot", "--format", "json"])

    assert rc == 0
    out = capsys.readouterr().out
    assert "CLI-GLOBAL:2099" in out


# ---------------------------------------------------------------- Repository 六口
def test_repository_session_ports_reject_empty_session():
    r = repo.TopologyRepository()
    topo = tf.Topology(devices=["X:1"], generated="2026-12-10 10:00:00")
    calls = [
        lambda: r.flood_path(),
        lambda: r.vision_paths(),
        lambda: r.load_flood(),
        lambda: r.load_vision(),
        lambda: r.flood_context(),
        lambda: r.vision_context(),
        lambda: r.flood_meta(),
        lambda: r.vision_meta(),
        lambda: r.save_flood(topo),
        lambda: r.save_vision({"description": "x", "time": _now()}),
        lambda: r.migrate_legacy(),
        lambda: r.check_consistency(),
    ]
    for call in calls:
        with pytest.raises(SessionError):
            call()


def test_repository_cli_ports_and_session_no_fallback(tmp_path, monkeypatch):
    gflood = tmp_path / "global_flood.json"
    gvjson = tmp_path / "global_vision.json"
    gvmd = tmp_path / "global_vision.md"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", gflood)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", gvjson)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", gvmd)
    _write_flood_file(gflood, "GLOBAL-FLOOD:2099")
    _write_vision_file(gvjson, "GLOBAL-VISION:2099")

    r = repo.TopologyRepository()
    assert r.cli_flood_path() == gflood
    assert r.cli_vision_paths() == (gvjson, gvmd)
    assert r.cli_load_flood().devices == ["GLOBAL-FLOOD:2099"]
    assert "GLOBAL-VISION:2099" in r.cli_load_vision()["description"]
    assert "GLOBAL-FLOOD:2099" in r.cli_flood_context()
    assert "GLOBAL-VISION:2099" in r.cli_vision_context()

    # 会话 A 没有自己的快照：六个会话端口都不得借全局旧文件
    assert r.load_flood(session="repo-empty") is None
    assert r.load_vision(session="repo-empty") is None
    assert r.flood_context(session="repo-empty") == ""
    assert r.vision_context(session="repo-empty") == ""


# ---------------------------------------------------------------- Agent
@pytest.mark.anyio
async def test_agent_without_session_snapshot_ignores_global(
        tmp_path, monkeypatch):
    gflood = tmp_path / "global_flood.json"
    gvjson = tmp_path / "global_vision.json"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", gflood)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_JSON", gvjson)
    monkeypatch.setattr(auto_topology, "SNAPSHOT_MD", tmp_path / "global_vision.md")
    _write_flood_file(gflood, "GLOBAL-LEAK:2099")
    _write_vision_file(gvjson, "GLOBAL-LEAK-VISION")

    captured: list[str] = []

    def fake_stream(messages, **kwargs):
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
    monkeypatch.setattr(ag, "_session_skill_context", lambda *a, **k: "")
    monkeypatch.setattr(ag, "_mentioned_manual_context", lambda *a, **k: "")

    ctx = RequestContext.create(session="agent-empty", workspace_id="ws-empty")
    try:
        await ag.run_agent("看看拓扑", None, context=ctx)
    finally:
        ctx.release()

    assert len(captured) == 1
    assert "GLOBAL-LEAK" not in captured[0]
