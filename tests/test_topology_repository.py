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


def test_session_without_snapshot_does_not_fall_back_to_global(tmp_path, monkeypatch):
    """会话 API 无快照返回 None，空身份拒绝；全局只能经显式 CLI API 读取。"""
    from core.session_skills import SessionError

    global_path = tmp_path / "topology_discovered.json"
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)
    global_path.write_text(json.dumps({
        "devices": ["10.9.9.9:2099"], "links": [], "levels": {}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "generated": "2026-12-01 00:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    # 显式 CLI 全局读取仍工作
    cli_topo = tf.cli_load_snapshot()
    assert cli_topo is not None and cli_topo.devices == ["10.9.9.9:2099"]
    # 会话 API：无快照返回 None，绝不回落全局
    assert tf.load_snapshot(session="sess-without-snapshot") is None
    # 会话 API：空身份直接拒绝
    with pytest.raises(SessionError):
        tf.load_snapshot()


# ---------------------------------------------------------------- agent 注入
@pytest.mark.anyio
async def test_agent_injects_session_own_topology(monkeypatch):
    """冻结 context 的 sid 决定注入哪份拓扑快照；A/B 请求互不串味。"""
    _write_flood("sess-a", "10.0.0.1:2001", "SW-A")
    _write_flood("sess-b", "10.0.0.2:2002", "SW-B")

    captured = []

    def fake_stream(messages, tools=None, show_thinking=True, provider=None,
                    on_think=None, on_answer=None, **kwargs):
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


# ---------------------------------------------------------------- Phase 4 收口：Repository
def test_repo_load_save_roundtrip_with_metadata():
    """Repository 保存的快照带 v2 元数据（workspace/session/version/updated_at）。"""
    from core.topology_repository import META_KEY, SNAPSHOT_VERSION, TopologyRepository

    sid = "repo-sess-1"
    topo = tf.Topology(devices=["10.2.0.1:2001"], generated="2026-12-11 00:00:00")
    repo = TopologyRepository()
    path = repo.save_flood(topo, session=sid)
    data = json.loads(path.read_text(encoding="utf-8"))
    meta = data[META_KEY]
    assert meta["version"] == SNAPSHOT_VERSION
    assert meta["session_id"] == sid
    assert meta["workspace_id"]  # 反查落到 default 或指定工作区
    assert meta["updated_at"]
    assert repo.load_flood(session=sid).devices == ["10.2.0.1:2001"]


def test_repo_migrates_legacy_v1_snapshot():
    """v1 裸快照（无 _meta）被识别并迁移为 v2，不丢拓扑数据。"""
    from core.topology_repository import META_KEY, SNAPSHOT_VERSION, TopologyRepository

    sid = "legacy-sess"
    _write_flood(sid, "10.3.0.1:2001", "SW-LEGACY")  # 裸快照，无 _meta
    repo = TopologyRepository()
    assert repo.flood_meta(sid)["legacy"] is True
    assert repo.migrate_legacy(session=sid) is True
    data = json.loads(repo.flood_path(sid).read_text(encoding="utf-8"))
    assert data[META_KEY]["version"] == SNAPSHOT_VERSION
    assert data["devices"] == ["10.3.0.1:2001"]  # 数据未丢
    assert repo.flood_meta(sid)["legacy"] is False
    assert repo.migrate_legacy(session=sid) is False  # 幂等


def test_repo_consistency_detects_session_mismatch():
    """快照标记的 session 与路径 sid 不符时，一致性检查报 session_mismatch。"""
    from core.topology_repository import META_KEY, TopologyRepository

    sid = "sess-owner"
    topo = tf.Topology(devices=["10.4.0.1:2001"], generated="2026-12-11 00:00:00")
    TopologyRepository().save_flood(topo, session=sid)
    # 篡改 _meta.session_id 模拟串味
    path = tf.session_snapshot_path(sid)
    data = json.loads(path.read_text(encoding="utf-8"))
    data[META_KEY]["session_id"] = "sess-other"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    report = TopologyRepository().check_consistency(session=sid)
    assert report["ok"] is False
    codes = {i["code"] for i in report["issues"]}
    assert "session_mismatch" in codes


def test_repo_consistency_detects_workspace_mismatch():
    """快照 workspace 与反查结果不符时报 workspace_mismatch。"""
    from core.topology_repository import META_KEY, TopologyRepository

    sid = "sess-ws"
    topo = tf.Topology(devices=["10.5.0.1:2001"], generated="2026-12-11 00:00:00")
    repo = TopologyRepository()
    ws_expected, _ = repo.scope(sid)
    repo.save_flood(topo, session=sid)
    path = repo.flood_path(sid)
    data = json.loads(path.read_text(encoding="utf-8"))
    data[META_KEY]["workspace_id"] = "ws-wrong" if ws_expected != "ws-wrong" else "ws-other"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    report = repo.check_consistency(session=sid)
    assert any(i["code"] == "workspace_mismatch" for i in report["issues"])


def test_repo_consistency_ok_for_fresh_v2():
    """刚保存的 v2 快照一致性检查应为 ok。"""
    from core.topology_repository import TopologyRepository

    sid = "sess-fresh"
    topo = tf.Topology(devices=["10.6.0.1:2001"], generated="2026-12-11 00:00:00")
    TopologyRepository().save_flood(topo, session=sid)
    report = TopologyRepository().check_consistency(session=sid)
    assert report["ok"] is True and report["issues"] == []


def test_repo_purge_session_removes_both_snapshots():
    """删会话清理泛洪 + 视觉两份快照。"""
    from core.topology_repository import TopologyRepository

    sid = "sess-purge"
    _write_flood(sid, "10.7.0.1:2001", "SW-P")
    _write_vision(sid, "待删拓扑")
    fpath = tf.session_snapshot_path(sid)
    vpath, _ = auto_topology.session_snapshot_paths(sid)
    assert fpath.exists() and vpath.exists()
    removed = TopologyRepository().purge_session(sid)
    assert len(removed) == 2
    assert not fpath.exists() and not vpath.exists()


def test_vision_save_also_carries_metadata():
    """视觉巡检落盘也带 v2 元数据。"""
    from core.topology_repository import META_KEY, SNAPSHOT_VERSION, TopologyRepository

    sid = "vision-meta"
    auto_topology._save_snapshot({"description": "拓扑 A", "time": "2026-12-11 00:00:00"},
                                 session=sid)
    jp, _ = auto_topology.session_snapshot_paths(sid)
    data = json.loads(jp.read_text(encoding="utf-8"))
    assert data[META_KEY]["version"] == SNAPSHOT_VERSION
    assert data[META_KEY]["kind"] == "vision"
    assert TopologyRepository().vision_meta(sid)["session_id"] == sid


def test_repo_reassign_workspace_updates_metadata(monkeypatch):
    """删工作区后归属更新：快照 workspace_id 从旧值改到新值，数据保留。"""
    from core import workspace_store as wss
    from core.topology_repository import META_KEY, TopologyRepository

    sid = "sess-move"
    ws = wss.WorkspaceStore()
    old = ws.create("待删工作区", sessions=[sid])
    assert old is not None
    topo = tf.Topology(devices=["10.8.0.1:2001"], generated="2026-12-11 00:00:00")
    # 显式写旧工作区归属
    from core.topology_repository import build_meta

    path = tf.session_snapshot_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = topo.to_dict()
    data[META_KEY] = build_meta(sid, old.id, "flood")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    changed = TopologyRepository().reassign_workspace(old.id, "default")
    assert changed >= 1
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after[META_KEY]["workspace_id"] == "default"
    assert after["devices"] == ["10.8.0.1:2001"]


def test_device_manual_topology_uses_repository(monkeypatch):
    """topology_for_device 走 Repository，按会话读自己的快照。"""
    from core import device_manual as dm

    _write_flood("dm-sess", "10.10.0.1:2001", "SW-DM")
    # 给这份快照补一条链路，验证邻居抽取
    path = tf.session_snapshot_path("dm-sess")
    data = json.loads(path.read_text(encoding="utf-8"))
    data["links"] = [{"a_device": "10.10.0.1:2001", "a_interface": "GE0/0/1",
                      "b_device": "AR1", "b_interface": "GE0/0/0",
                      "evidence": "lldp", "confidence": "high"}]
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    text = dm.topology_for_device("10.10.0.1:2001", session="dm-sess")
    assert "AR1" in text and "GE0/0/1" in text


def test_repo_reassign_uses_explicit_sids_after_delete():
    """删工作区后台账查不到旧工作区——显式传 sids 仍能完成归属更新。"""
    from core.topology_repository import META_KEY, TopologyRepository

    sid = "sess-after-delete"
    topo = tf.Topology(devices=["10.11.0.1:2001"], generated="2026-12-11 00:00:00")
    repo = TopologyRepository()
    path = tf.session_snapshot_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    from core.topology_repository import build_meta

    data = topo.to_dict()
    data[META_KEY] = build_meta(sid, "ws-gone", "flood")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # 旧工作区已不在台账，传空 sids=None 会查不到；显式传 sid 才有效
    assert repo.reassign_workspace("ws-gone", "default", [sid]) == 1
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after[META_KEY]["workspace_id"] == "default"


def test_repo_reassign_uses_explicit_sids_after_delete():
    """删工作区后台账查不到旧工作区——显式传 sids 仍能完成归属更新。"""
    from core.topology_repository import META_KEY, TopologyRepository

    sid = "sess-after-delete"
    topo = tf.Topology(devices=["10.11.0.1:2001"], generated="2026-12-11 00:00:00")
    repo = TopologyRepository()
    path = tf.session_snapshot_path(sid)
    path.parent.mkdir(parents=True, exist_ok=True)
    from core.topology_repository import build_meta

    data = topo.to_dict()
    data[META_KEY] = build_meta(sid, "ws-gone", "flood")
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # 旧工作区已不在台账，传空 sids=None 会查不到；显式传 sid 才有效
    assert repo.reassign_workspace("ws-gone", "default", [sid]) == 1
    after = json.loads(path.read_text(encoding="utf-8"))
    assert after[META_KEY]["workspace_id"] == "default"
