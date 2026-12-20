"""pytest 全局配置：把项目根加进 sys.path（tests 在子目录也能 import core/tools）。

另有一个 autouse 夹具：把「会话技能根目录」与「运行日志根目录」隔离到临时目录。
为什么必须隔离：`core/device_manual.py` 的所有路径都经 `core/session_skills`
解析，任何碰到手册/历史的测试如果不隔离，就会读写真实的 `session/` 目录、
甚至覆盖真实的 `session/.current` 指针——那会把开发者机器上「当前对话」
改成测试用的 sid。
"""
import sys
from pathlib import Path

import pytest

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from core import session_skills as ss  # noqa: E402


def pytest_collection_modifyitems(items):
    """为所有「非 integration」用例自动打 `offline` 标记（6b 口径配套）。

    背景：pytest.ini 注册了 `offline` 标记，但全库零用例显式打标；6b 要求
    CI 改用 `-m offline`，若直接切换会跑 0 个用例形成假绿。这里在收集阶段
    按「未打 integration 即离线」自动打标，使 `-m offline` 与原有的
    `-m "not integration"` 覆盖同一集合。

    边界（重要）：本钩子**只做标记**，不提供 6a 的 socket guard、外部 API
    禁用或环境变量隔离；真正的网络阻断由 6b 的 CI 层 network namespace
    完成。两者职责分离，勿把本钩子当成测试级防护。
    """
    for item in items:
        if item.get_closest_marker("integration") is None:
            item.add_marker(pytest.mark.offline)


@pytest.fixture(autouse=True)
def _isolate_session_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "session")
    monkeypatch.delenv("NETWORKCLAW_SESSION", raising=False)
    try:
        from core import run_log

        monkeypatch.setattr(run_log, "LOG_ROOT", tmp_path / "run_logs")
    except Exception:
        pass
    # 工作区归属也隔离：MainWindow 会在 __init__ 里读写 data/workspaces.json，
    # 不隔离就会把测试用 sid 写进开发者机器的真实工作区分组。
    try:
        from core import workspace_store as wss

        monkeypatch.setattr(wss, "STORE_FILE", tmp_path / "workspaces.json")
    except Exception:
        pass
    # 设备运行台账同理：工作区删除/设备迁移会写它，不隔离就会改动开发者机器上
    # 真实的 data/device_access.json。
    try:
        from core import device_registry as dr

        monkeypatch.setattr(dr, "ACCESS_PATH", tmp_path / "device_access.json")
    except Exception:
        pass
    # 配置快照同理：默认根目录是 data/config_snapshots，测试会保存/删除快照，
    # 不隔离就会往开发者机器的审计目录里写测试配置。
    try:
        from core import config_snapshot as cs

        monkeypatch.setattr(cs, "ROOT", tmp_path / "config_snapshots")
    except Exception:
        pass
    # 工作流报告与审批凭据同理（Phase 9）：巡检测试会生成报告、发放审批 token，
    # 不隔离就会往开发者机器的 data/ 下堆积测试产物。
    try:
        from core import workflow_approval as wa
        from core import workflow_report as wr

        monkeypatch.setattr(wa, "ROOT", tmp_path / "workflow_approvals")
        monkeypatch.setattr(wr, "ROOT", tmp_path / "workflow_reports")
    except Exception:
        pass
    yield
    # 收尾：清掉进程内钉住的会话与指针缓存，避免污染同进程内的后续测试
    ss._pinned = None
    ss._cache.update({"sid": ss.DEFAULT_SID, "stamp": None})


# ---------------------------------------------------------------- Phase 10 夹具

def _link(a: str, b: str, a_if: str, b_if: str, evidence: str = "lldp") -> dict:
    return {"a_device": a, "a_interface": a_if,
            "b_device": b, "b_interface": b_if,
            "evidence": evidence,
            "confidence": "high" if evidence in ("lldp", "cdp") else "medium"}


def _device(name: str, *, sysname: str | None = None, model: str = "S5700",
            interfaces: str = "", arp: str = "", mac: str = "",
            ok: bool = True, error: str = "") -> dict:
    raw: dict[str, str] = {}
    if interfaces:
        raw["interfaces"] = interfaces
    if arp:
        raw["arp"] = arp
    if mac:
        raw["mac"] = mac
    return {"name": name, "ok": ok, "error": error,
            "sysname": sysname if sysname is not None else name,
            "model": model, "version": "V200R005", "raw": raw}


#: 三角拓扑：AR1（出口）— SW1（核心）— SW2/SW3（接入，两者之间还有一条 MAC 推导链路）
LAB_TRIANGLE = {
    "devices": ["AR1", "SW1", "SW2", "SW3", "PC9"],
    "roles": {"AR1": "出口", "SW1": "核心", "SW2": "接入", "SW3": "接入", "PC9": "终端"},
    "levels": {"AR1": 0, "SW1": 1, "SW2": 2, "SW3": 2, "PC9": 3},
    "parents": {"SW1": "AR1", "SW2": "SW1", "SW3": "SW1", "PC9": "SW2"},
    "links": [_link("AR1", "SW1", "GE0/0/0", "GE0/0/24"),
              _link("SW1", "SW2", "GE0/0/1", "GE0/0/24"),
              _link("SW1", "SW3", "GE0/0/2", "GE0/0/24"),
              _link("SW2", "SW3", "GE0/0/23", "GE0/0/23", "mac"),
              _link("SW2", "PC9", "GE0/0/10", "ETH0")],
    "results": [
        _device("AR1", model="AR2220",
                interfaces="GE0/0/0   10.0.0.254   up   up"),
        _device("SW1", interfaces=("GE0/0/24  10.0.0.1   up   up\n"
                                   "GE0/0/1   unassigned  up  up\n"
                                   "GE0/0/2   unassigned  up  up"),
                arp="10.0.0.9   00e0-fc12-3456   I -S   GE0/0/1",
                mac="00e0-fc12-3456   10/-/-   GE0/0/1   dynamic"),
        _device("SW2", model="S3700"),
        _device("SW3", model="S3700"),
        _device("PC9", sysname="PC9", model=""),
    ],
}

#: 单链拓扑：AR1—SW1—SW2—PC1，没有任何备份路径
LAB_CHAIN = {
    "devices": ["AR1", "SW1", "SW2", "PC1"],
    "roles": {"AR1": "出口", "SW1": "核心", "SW2": "接入", "PC1": "终端"},
    "levels": {"AR1": 0, "SW1": 1, "SW2": 2, "PC1": 3},
    "parents": {"SW1": "AR1", "SW2": "SW1", "PC1": "SW2"},
    "links": [_link("AR1", "SW1", "GE0/0/0", "GE0/0/24"),
              _link("SW1", "SW2", "GE0/0/1", "GE0/0/24"),
              _link("SW2", "PC1", "GE0/0/10", "ETH0")],
    "results": [_device("AR1", model="AR2220"),
                _device("SW1"), _device("SW2"), _device("PC1", model="")],
}


@pytest.fixture
def lab_triangle():
    """三角拓扑（含一条 MAC 推导链路）的深拷贝，测试可随意修改。"""
    import copy

    return copy.deepcopy(LAB_TRIANGLE)


@pytest.fixture
def lab_chain():
    """单链拓扑（无备份路径）的深拷贝。"""
    import copy

    return copy.deepcopy(LAB_CHAIN)


@pytest.fixture
def write_topo():
    """把一份拓扑快照写进（已隔离的）会话目录，供 Phase 10 分析测试使用。

    参数 ``age_min`` 通过 utime 改 mtime——过期判断读的就是文件时间，
    直接改内容里的时间戳是骗不过 ``load_facts`` 的。
    """
    import copy
    import json
    import os
    import time

    from core import topology_flood

    def write(sid: str, spec: dict, *, workspace: str = "default",
              age_min: float = 0.0, legacy: bool = False,
              session_id: str | None = None) -> Path:
        data = copy.deepcopy(spec)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        data["generated"] = data.get("generated") or stamp
        if not legacy:
            data["_meta"] = {"version": 2,
                             "workspace_id": workspace,
                             "session_id": sid if session_id is None else session_id,
                             "updated_at": stamp, "kind": "flood"}
        path = topology_flood.session_snapshot_path(sid)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        if age_min:
            when = time.time() - float(age_min) * 60
            os.utime(path, (when, when))
        return path

    return write


@pytest.fixture
def make_facts(write_topo):
    """写快照并直接返回事实对象（图/影响/冗余/校验测试共用）。"""
    from core.topology_facts import load_facts

    def build(sid: str, spec: dict, **kw):
        write_topo(sid, spec, **kw)
        return load_facts(sid)

    return build


@pytest.fixture
def make_graph(make_facts):
    """写快照并返回图模型。"""
    from core.topology_graph import TopologyGraph

    def build(sid: str, spec: dict, **kw):
        return TopologyGraph(make_facts(sid, spec, **kw))

    return build
