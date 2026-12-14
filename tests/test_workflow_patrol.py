"""Phase 9：只读巡检流程测试（fixplan2 §7.5 要求 1~3、10）。

网络与设备全部替换为假实现：本组测试只验证**编排与结论的正确性**，
不做真实 Telnet 连接（真连环境属于 integration 用例，见 tests/test_device_conn.py）。
"""
from __future__ import annotations

import pytest

from core import config_collect, device_registry, topology_flood, workflow_actions, workflow_patrol
from core.topology_repository import TopologyRepository
from core.workflow_types import FAILED, OK, SKIPPED, WF_FAILED, WF_OK, WF_PARTIAL

CONFIG_TEXT = """#
sysname SW1
#
vlan batch 10 20
#
interface GigabitEthernet0/0/1
 port link-type trunk
 port trunk allow-pass vlan 10 20
#
return
"""

DEVICES = [{
    "key": "ws-1::192.168.118.11:23", "workspace_id": "ws-1", "name": "SW1",
    "transport": "telnet", "host": "192.168.118.11", "port": 23,
    "serial_port": "", "vendor": "huawei", "model": "S5700", "type": "switch",
    "source": "inventory", "last_seen": "", "access_count": 0,
}]


class _FakeTopo:
    devices = {"SW1": object()}
    links = [object()]
    generated = "2026-12-11 01:00:00"


@pytest.fixture
def fake_lab(monkeypatch, tmp_path):
    """把台账、探测、只读命令、配置采集、拓扑快照全部换成可控假实现。"""
    state = {"online": True, "collect_error": ""}

    monkeypatch.setattr(device_registry, "list_devices",
                        lambda workspace_id=None: [dict(d) for d in DEVICES])

    def fake_probe(devices=None, workspace_id=None, check_cancelled=None):
        if check_cancelled is not None:
            check_cancelled()
        rows = list(devices or DEVICES)
        return [{**d, "online": state["online"],
                 "detail": "TCP 可达" if state["online"] else "不可达",
                 "elapsed": 0.01} for d in rows]

    monkeypatch.setattr(device_registry, "probe_all", fake_probe)

    monkeypatch.setattr(
        workflow_actions, "_read_only",
        lambda dev, command, timeout=20.0:
        "Huawei Versatile Routing Platform Software\n"
        "VRP (R) software, Version 5.170 (S5700 V200R005C00)\n"
        "uptime is 3 days, 4 hours")

    def fake_collect(repo, device, **kw):
        if state["collect_error"]:
            raise config_collect.ConfigCollectError(state["collect_error"])
        kw.pop("timeout", None)
        before_save = kw.pop("before_save", None)
        if before_save is not None:
            before_save()
        return repo.save(device, CONFIG_TEXT, **kw)

    monkeypatch.setattr(config_collect, "collect_and_save", fake_collect)

    snap = tmp_path / "flood.json"
    snap.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(TopologyRepository, "load_flood",
                        lambda self, session="", workspace_id=None: _FakeTopo())
    monkeypatch.setattr(TopologyRepository, "flood_path",
                        lambda self, session="", workspace_id=None: snap)
    monkeypatch.setattr(TopologyRepository, "flood_meta",
                        lambda self, session="", workspace_id=None:
                        {"session_id": session, "workspace_id": workspace_id or "ws-1",
                         "legacy": False})
    monkeypatch.setattr(TopologyRepository, "check_consistency",
                        lambda self, session="", workspace_id=None:
                        {"ok": True, "issues": []})
    monkeypatch.setattr(TopologyRepository, "vision_meta",
                        lambda self, session="", workspace_id=None:
                        {"updated_at": "", "legacy": False})
    monkeypatch.setattr(topology_flood, "snapshot_age_min",
                        lambda session="": 5.0)
    return state


def _run(**kw):
    kw.setdefault("session", "sid-1")
    kw.setdefault("workspace_id", "ws-1")
    return workflow_patrol.run_patrol(**kw)


def test_patrol_happy_path_produces_full_report(fake_lab, tmp_path):
    res = _run()
    assert res.status == WF_OK, [(s.step_id, s.status, s.error) for s in res.steps]
    assert [s.status for s in res.steps] == [OK] * 7
    assert res.report_path.endswith(".md")
    from pathlib import Path

    text = Path(res.report_path).read_text(encoding="utf-8")
    assert "巡检报告" in text
    assert "SW1" in text
    # 配置正文不入报告（只有变更块/摘要）
    assert "sysname SW1" in text or "配置变化" in text
    assert "port trunk allow-pass vlan" not in text.split("## 7. 配置变化")[0]
    assert res.facts["diff"]["no_baseline"] == 1     # 首跑：只有一份快照


def test_second_patrol_compares_against_baseline(fake_lab):
    _run()
    res = _run()
    assert res.status == WF_OK
    change = res.facts["diff"]["changes"][0]
    assert change["has_baseline"] is True
    assert change["changed"] is False             # 同一份配置，未变化


def test_offline_devices_skip_steps_but_report_still_generated(fake_lab):
    fake_lab["online"] = False
    res = _run()

    assert res.step("facts").status == SKIPPED
    assert res.step("configs").status == SKIPPED
    assert res.step("diff").status == SKIPPED
    assert res.step("report").status == OK        # 报告类步骤照常执行
    assert res.status == WF_PARTIAL
    from pathlib import Path

    text = Path(res.report_path).read_text(encoding="utf-8")
    assert "未执行" in text
    assert "在线" in text


def test_config_failure_does_not_abort_report(fake_lab):
    fake_lab["collect_error"] = "登录失败"
    res = _run()

    assert res.step("configs").status == FAILED
    assert "登录失败" in res.step("configs").error
    assert res.step("diff").status == SKIPPED
    assert res.step("report").status == OK
    assert res.status == WF_PARTIAL
    from pathlib import Path

    text = Path(res.report_path).read_text(encoding="utf-8")
    assert "失败步骤" in text
    assert "登录失败" in text


def test_global_snapshot_fallback_is_not_used(fake_lab, monkeypatch, tmp_path):
    """会话路径没有快照时不能把全局快照当成本会话结论。"""
    monkeypatch.setattr(TopologyRepository, "flood_path",
                        lambda self, session="", workspace_id=None:
                        tmp_path / "missing.json")
    res = _run()
    assert res.step("topology").status == SKIPPED
    assert "全局或其它会话" in res.step("topology").note
    assert res.status == WF_PARTIAL


def test_no_snapshot_skips_topology_with_reason(fake_lab, monkeypatch):
    monkeypatch.setattr(TopologyRepository, "load_flood",
                        lambda self, session="", workspace_id=None: None)
    res = _run()
    assert res.step("topology").status == SKIPPED
    assert "拓扑快照" in res.step("topology").note
    assert res.status == WF_PARTIAL


def test_device_filter_rejects_unknown_device(fake_lab):
    res = _run(devices=["NOT-EXIST"])
    assert res.step("inventory").status == FAILED
    assert "台账" in res.step("inventory").error
    assert res.status == WF_FAILED
    # P11-02：即使 inventory 失败，最终报告步骤也必须执行并记录失败原因。
    assert res.step("report").status == OK
    assert res.report_path.endswith(".md")


def test_device_filter_keeps_matching_device(fake_lab):
    res = _run(devices=["SW1"])
    assert res.step("inventory").status == OK
    assert res.facts["inventory"]["count"] == 1
    assert res.status == WF_OK


def test_spec_matches_plan_dependency_graph():
    spec = workflow_patrol.build_spec(session="sid", workspace_id="ws")
    ids = [s.step_id for s in spec.steps]
    assert ids == ["inventory", "connectivity", "facts", "configs", "diff",
                   "topology", "report"]
    assert spec.step("diff").depends_on == ("configs",)
    assert spec.step("topology").depends_on == ("connectivity",)
    assert spec.step("report").depends_on == ("diff", "topology")
    assert spec.step("report").run_on_skipped is True
    assert spec.validate() == []
    assert spec.order()[-1] == "report"
