"""fixplan6 Phase 4A：终态报告唯一责任方 = WorkflowEngine。

改动前 ``run_patrol`` 在 engine.run() 返回后**再次** build/write/write_json，
与 ``_finalize_report`` 写同一批文件，重复收尾且把步骤 output 状态同步覆盖。
本组测试锁定：报告文件只由 engine 写一次、run_patrol 不二次写、
Markdown/JSON 内容一致、WorkflowResult/报告文件/步骤 output 三处状态一致、
异常退出仍有终态报告。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core import workflow_patrol, workflow_report
from core.workflow_types import FAILED, OK, WF_FAILED, WF_OK, WF_PARTIAL


@pytest.fixture
def fake_lab(monkeypatch, tmp_path):
    """把巡检动作替换成可控假实现（复用 test_workflow_patrol 的边界，不依赖网络）。"""
    from core import config_collect, device_registry, topology_flood, workflow_actions
    from core.topology_repository import TopologyRepository

    devices = [{
        "key": "ws-1::192.168.118.11:23", "workspace_id": "ws-1", "name": "SW1",
        "transport": "telnet", "host": "192.168.118.11", "port": 23,
        "serial_port": "", "vendor": "huawei", "model": "S5700", "type": "switch",
        "source": "inventory", "last_seen": "", "access_count": 0,
    }]
    config_text = "sysname SW1\nvlan batch 10 20\nreturn\n"
    state = {"online": True, "collect_error": ""}

    monkeypatch.setattr(device_registry, "list_devices",
                        lambda workspace_id=None: [dict(d) for d in devices])
    monkeypatch.setattr(
        device_registry, "probe_all",
        lambda devices=None, workspace_id=None, check_cancelled=None: [
            {**d, "online": state["online"], "detail": "TCP 可达" if state["online"]
             else "不可达", "elapsed": 0.01}
            for d in (devices or devices_default())
        ])

    def devices_default():
        return devices

    monkeypatch.setattr(workflow_actions, "_read_only",
                        lambda dev, command, timeout=20.0: "VRP (R) software")

    def fake_collect(repo, device, **kw):
        if state["collect_error"]:
            raise config_collect.ConfigCollectError(state["collect_error"])
        kw.pop("timeout", None)
        before_save = kw.pop("before_save", None)
        if before_save is not None:
            before_save()
        return repo.save(device, config_text, **kw)

    monkeypatch.setattr(config_collect, "collect_and_save", fake_collect)

    class _FakeTopo:
        devices = {"SW1": object()}
        links = [object()]
        generated = "2026-12-11 01:00:00"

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
    monkeypatch.setattr(topology_flood, "snapshot_age_min", lambda session="": 5.0)
    return state


def _count_writes(monkeypatch, tmp_path):
    """把报告根目录钉到 tmp_path，并统计 write/write_json 调用次数。"""
    from core import workflow_report as wr

    monkeypatch.setattr(wr, "ROOT", tmp_path)
    counts = {"md": 0, "json": 0}
    real_md, real_json = wr.write, wr.write_json

    def counted_md(report, path=None, **kw):
        counts["md"] += 1
        return real_md(report, path, **kw)

    def counted_json(report, path=None, **kw):
        counts["json"] += 1
        return real_json(report, path, **kw)

    monkeypatch.setattr(wr, "write", counted_md)
    monkeypatch.setattr(wr, "write_json", counted_json)
    return counts


def test_run_patrol_does_not_rewrite_report(fake_lab, monkeypatch, tmp_path):
    """run_patrol 全流程只有 engine 的一次终态重写（草稿 1 次 + 终态 1 次）。

    改动前 run_patrol 尾部会再写一次 → md/json 各 3 次；改动后应为各 2 次
    （action_report 草稿 + _finalize_report 终态）。
    """
    counts = _count_writes(monkeypatch, tmp_path)
    res = workflow_patrol.run_patrol(session="sid-1", workspace_id="ws-1")
    assert res.status == WF_OK
    assert res.report_path.endswith(".md")
    # 草稿 1 + 终态 1 = 2；若 run_patrol 仍二次重写则会是 3
    assert counts == {"md": 2, "json": 2}, counts


def test_report_markdown_and_json_are_consistent(fake_lab, monkeypatch, tmp_path):
    """终态 Markdown 与 JSON 同源同状态：status / counts / 步骤结论一致。"""
    _count_writes(monkeypatch, tmp_path)
    res = workflow_patrol.run_patrol(session="sid-1", workspace_id="ws-1")
    md_path = Path(res.report_path)
    js_path = md_path.with_suffix(".json")
    assert md_path.is_file() and js_path.is_file()
    md_text = md_path.read_text(encoding="utf-8")
    data = json.loads(js_path.read_text(encoding="utf-8"))

    # JSON 与 WorkflowResult 一致
    assert data["status"] == res.status
    assert data["scope"]["status"] == res.status
    assert data["counts"]["success"] == res.counts()["success"]
    # Markdown 与 JSON 同一终态：状态文案 + 步骤数都出现
    assert data["status_text"] in md_text
    assert f"{data['counts']['total']}" in md_text
    # 报告步骤自己也是终态 OK，不是「执行中」
    report_step = next(s for s in data["steps"] if s["step_id"] == "report")
    assert report_step["status"] == OK
    assert "执行中" not in str(report_step.get("status_text", ""))


def test_result_report_file_and_step_output_states_agree(fake_lab, monkeypatch, tmp_path):
    """WorkflowResult / 报告文件 / 报告步骤 output 三处状态一致。"""
    _count_writes(monkeypatch, tmp_path)
    res = workflow_patrol.run_patrol(session="sid-1", workspace_id="ws-1")
    data = json.loads(Path(res.report_path).with_suffix(".json").read_text(encoding="utf-8"))
    out = res.step("report").output or {}

    assert res.status == data["status"] == out["status"] == WF_OK
    assert out["summary"] == workflow_report.summary_line(data)
    assert out["counts"] == data["counts"]
    assert out["report_path"] == res.report_path


def test_abnormal_exit_still_has_terminal_report(fake_lab, monkeypatch, tmp_path):
    """inventory 失败（未知设备）时仍生成终态报告，状态三处一致为 WF_FAILED。"""
    counts = _count_writes(monkeypatch, tmp_path)
    res = workflow_patrol.run_patrol(session="sid-1", workspace_id="ws-1",
                                     devices=["NOT-EXIST"])
    assert res.status == WF_FAILED
    assert res.step("inventory").status == FAILED
    assert res.step("report").status == OK
    assert res.report_path.endswith(".md")
    # 异常退出同样不二次写
    assert counts == {"md": 2, "json": 2}, counts
    data = json.loads(Path(res.report_path).with_suffix(".json").read_text(encoding="utf-8"))
    assert data["status"] == WF_FAILED
    assert res.step("report").output["status"] == WF_FAILED
    assert "台账" in Path(res.report_path).read_text(encoding="utf-8")


def test_partial_exit_report_state_agrees(fake_lab, monkeypatch, tmp_path):
    """离线设备导致部分完成时，终态报告状态与三处结论一致。"""
    fake_lab["online"] = False
    _count_writes(monkeypatch, tmp_path)
    res = workflow_patrol.run_patrol(session="sid-1", workspace_id="ws-1")
    assert res.status == WF_PARTIAL
    data = json.loads(Path(res.report_path).with_suffix(".json").read_text(encoding="utf-8"))
    assert data["status"] == WF_PARTIAL
    assert res.step("report").output["status"] == WF_PARTIAL
    assert "未执行" in Path(res.report_path).read_text(encoding="utf-8")
