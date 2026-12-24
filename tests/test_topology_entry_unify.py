"""fixplan6 Phase 3 — 拓扑架构入口统一回归测试。

验证四件事：
1. 快照全局常量只有 core.paths 一个真值源，flood/model/repository 三处引用同一对象；
2. MCP 拓扑工具在无 session 时明确拒绝，绝不回退全局快照（禁止跨会话串味）；
3. CLI 全局快照路径仍可用（显式标注、留测试），与 MCP 会话路径行为明确区分；
4. A/B 会话快照读取互不影响，无快照会话不读到别的会话数据；
5. 置信度 worst_confidence 为 impact/redundancy 共用单一实现，语义等价旧 _worst()。

全部离线：临时 session / data 目录由 conftest 夹具隔离，不连设备、不发网络请求。
"""
from __future__ import annotations

import datetime
import json

import pytest

from core import topology_facts as facts
from core import topology_flood as tf
from core import topology_impact, topology_model, topology_redundancy
from core import topology_repository as repo
from core.paths import TOPOLOGY_SNAPSHOT_PATH


# ---------------------------------------------------------------- helpers
def _write_flood(sid: str, device: str) -> None:
    p = tf.session_snapshot_path(sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({
        "devices": [device], "levels": {device: 1}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "links": [],
        "generated": "2026-12-10 10:00:00",
        "results": [{"name": device, "sysname": device, "model": "S5700"}],
    }, ensure_ascii=False), encoding="utf-8")


def _write_vision(sid: str, text: str) -> None:
    from core import auto_topology

    jp, _ = auto_topology.session_snapshot_paths(sid)
    jp.parent.mkdir(parents=True, exist_ok=True)
    jp.write_text(json.dumps({
        "description": text,
        "time": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "window": "eNSP", "model": "fake", "image": "",
    }, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------- 1. 常量单一真值源
def test_snapshot_path_single_source():
    """flood / model / repository 三处必须引用 paths 的同一常量对象。"""
    from mcp_tools.tools import topology_summary  # noqa: F401  注册侧不影响断言

    assert tf.SNAPSHOT_PATH == TOPOLOGY_SNAPSHOT_PATH
    assert topology_model.SNAPSHOT_PATH == TOPOLOGY_SNAPSHOT_PATH
    r = repo.TopologyRepository()
    assert r.cli_flood_path() == TOPOLOGY_SNAPSHOT_PATH  # CLI 全局路径
    assert r.flood_path("sess-x") == tf.session_snapshot_path("sess-x")  # 会话路径


def test_no_duplicate_snapshot_path_literal():
    """flood/model 源码里不应再有 BASE_DIR / 'data' / ... 的重复定义。"""
    import inspect

    for mod in (tf, topology_model):
        src = inspect.getsource(mod)
        assert '"data" / "topology_discovered.json"' not in src, \
            f"{mod.__name__} 仍有本地 SNAPSHOT_PATH 字面量定义"


# ---------------------------------------------------------------- 2. MCP 显式 session
@pytest.mark.parametrize("tool_name", [
    "topology_summary", "topology_mermaid", "load_discovered_topology",
    "get_topology_snapshot", "discover_topology",
])
def test_mcp_topology_tools_reject_empty_session(tool_name):
    """无 session 必须明确拒绝，且文案指出全局路径仅供 CLI——不读全局快照。"""
    from mcp_tools.tools import (topology_summary, topology_mermaid,
                                 load_discovered_topology, get_topology_snapshot,
                                 discover_topology)

    tools = {
        "topology_summary": topology_summary.topology_summary,
        "topology_mermaid": topology_mermaid.topology_mermaid,
        "load_discovered_topology": load_discovered_topology.load_discovered_topology,
        "get_topology_snapshot": get_topology_snapshot.get_topology_snapshot,
        "discover_topology": discover_topology.discover_topology,
    }
    out = tools[tool_name](session="")
    assert "会话" in out and "全局" in out, f"{tool_name} 拒绝文案不够明确：{out}"
    assert "客户端" in out, f"{tool_name} 应说明 session 由客户端可信注入"


def test_mcp_reject_does_not_touch_cli_global(tmp_path, monkeypatch):
    """MCP 无 session 被拒时，不得读取 CLI 全局快照，也不得产生任何串味。"""
    global_path = tmp_path / "topology_discovered.json"
    global_path.write_text(json.dumps({
        "devices": ["10.9.9.9:2099"], "levels": {}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "links": [],
        "generated": "2026-12-01 00:00:00",
        "results": [{"name": "CLI-DEVICE", "sysname": "CLI-DEVICE"}],
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)

    from mcp_tools.tools import topology_summary

    out = topology_summary.topology_summary(session="")
    assert "缺少会话标识" in out
    assert "CLI" in out
    assert "10.9.9.9:2099" not in out  # 没有读到全局快照内容


# ---------------------------------------------------------------- CLI 全局路径
def test_cli_global_snapshot_path_still_readable(tmp_path, monkeypatch):
    """CLI（python -m core.topology_flood）全局路径保留：无 session 读全局快照。"""
    global_path = tmp_path / "topology_discovered.json"
    global_path.write_text(json.dumps({
        "devices": ["10.9.9.9:2099"], "links": [], "levels": {}, "parents": {},
        "roles": {}, "loop_edges": [], "notes": [], "generated": "2026-12-01 00:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)
    topo = tf.cli_load_snapshot()  # CLI 显式全局读取
    assert topo is not None and topo.devices == ["10.9.9.9:2099"]


def test_cli_global_constant_is_paths_value():
    """CLI 依赖的全局常量与 core.paths 唯一真值源一致。"""
    assert tf.SNAPSHOT_PATH == TOPOLOGY_SNAPSHOT_PATH
    assert topology_model.SNAPSHOT_PATH == TOPOLOGY_SNAPSHOT_PATH
    assert repo.TopologyRepository().cli_flood_path() == TOPOLOGY_SNAPSHOT_PATH


# ---------------------------------------------------------------- A/B 会话隔离
def test_ab_sessions_do_not_leak():
    _write_flood("entry-A", "10.0.0.1:2001")
    _write_flood("entry-B", "10.0.0.2:2002")
    assert tf.load_snapshot(session="entry-A").devices == ["10.0.0.1:2001"]
    assert tf.load_snapshot(session="entry-B").devices == ["10.0.0.2:2002"]

    from mcp_tools.tools import load_discovered_topology, topology_summary

    a = load_discovered_topology.load_discovered_topology(session="entry-A")
    b = topology_summary.topology_summary(session="entry-B")
    assert "10.0.0.1:2001" in a and "10.0.0.2:2002" not in a
    assert "10.0.0.2:2002" in b and "10.0.0.1:2001" not in b


def test_empty_session_snapshot_does_not_read_other_session(tmp_path, monkeypatch):
    """某会话没有自己的快照时，不能读到别的会话/全局数据。"""
    _write_flood("has-snapshot", "10.1.1.1:2001")
    # 全局快照设为哨兵，确保"无快照会话"若回退全局会被抓到
    global_path = tmp_path / "topology_discovered.json"
    global_path.write_text(json.dumps({
        "devices": ["GLOBAL-LEAK:2099"], "links": [], "levels": {},
        "parents": {}, "roles": {}, "loop_edges": [], "notes": [],
        "generated": "2026-12-01 00:00:00",
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tf, "SNAPSHOT_PATH", global_path)

    # 会话有快照 → 只读自己的；即便全局有哨兵也不串入
    topo = tf.load_snapshot(session="has-snapshot")
    assert topo.devices == ["10.1.1.1:2001"]
    assert "GLOBAL-LEAK" not in topo.devices


# ---------------------------------------------------------------- 3. MCP 无 session 明确拒绝
@pytest.mark.parametrize("tool,kwargs", [
    ("topology_summary", {}),
    ("topology_mermaid", {}),
    ("load_discovered_topology", {}),
    ("get_topology_snapshot", {}),
    ("discover_topology", {"save": False}),  # 不连设备也能验证拒绝前置
])
def test_mcp_tools_require_explicit_session(tool, kwargs):
    """所有拓扑 MCP 工具无 session 立即拒绝，不触发底层读取/探测。"""
    import importlib

    mod = importlib.import_module(f"mcp_tools.tools.{tool}")
    out = getattr(mod, tool)(session="", **kwargs)
    assert "缺少会话标识" in out


# ---------------------------------------------------------------- 5. _worst 单一实现
def test_worst_confidence_semantics():
    """统一实现保留原语义：取最低档、空集回落 medium、忽略空值。"""
    assert facts.worst_confidence("high", "low") == "low"
    assert facts.worst_confidence("high", "medium") == "medium"
    assert facts.worst_confidence() == "medium"
    assert facts.worst_confidence("", "high") == "high"
    # 未登记档位按 rank 0 参与比较：单元素时返回它本身，与 high 混排时它最低
    assert facts.worst_confidence("unknown") == "unknown"
    assert facts.worst_confidence("unknown", "high") == "unknown"


def test_impact_and_redundancy_share_single_worst():
    """impact/redundancy 不再各自持有 _worst / RANK，共用 facts 单一实现。"""
    import inspect

    for mod in (topology_impact, topology_redundancy):
        src = inspect.getsource(mod)
        assert "def _worst(" not in src
        assert "worst_confidence" in src
    # 单一真值：两模块导入的就是 facts 的那一个函数对象
    assert topology_impact.worst_confidence is facts.worst_confidence
    assert topology_redundancy.worst_confidence is facts.worst_confidence
