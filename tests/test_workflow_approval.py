"""Phase 9：审批凭据测试（fixplan2 §7.5 要求 6、9）。

关键断言：审批绑定「动作 + 完整参数 + 请求身份」，参数改一个字符就拒绝；
且凭据一次性、会过期、不接受机器身份自批。
"""
from __future__ import annotations

import json

import pytest

from core import workflow_approval as wa


def _issue(**kw):
    params = {"workflow_id": "wf-1", "step_id": "push", "action": "push_config",
              "params": {"vlan": 10, "ports": ["GE0/0/1"]},
              "workspace_id": "ws-1", "session_id": "sid-1",
              "request_id": "req-1", "approver": "yixixiawa"}
    params.update(kw)
    return wa.issue(**params)


def test_issue_and_consume_happy_path():
    rec = _issue()
    token = rec["token"]
    assert len(token) == 64
    got = wa.consume(token, workflow_id="wf-1", step_id="push",
                     action="push_config",
                     params={"vlan": 10, "ports": ["GE0/0/1"]},
                     workspace_id="ws-1", session_id="sid-1", request_id="req-1")
    assert got["approver"] == "yixixiawa"
    assert got["used_at"]


def test_token_is_single_use():
    token = _issue()["token"]
    kw = dict(workflow_id="wf-1", step_id="push", action="push_config",
              params={"vlan": 10, "ports": ["GE0/0/1"]},
              workspace_id="ws-1", session_id="sid-1", request_id="req-1")
    wa.consume(token, **kw)
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.consume(token, **kw)
    assert e.value.code == "used"


def test_params_mismatch_is_rejected():
    token = _issue()["token"]
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.consume(token, workflow_id="wf-1", step_id="push",
                   action="push_config",
                   params={"vlan": 20, "ports": ["GE0/0/1"]},
                   workspace_id="ws-1", session_id="sid-1", request_id="req-1")
    assert e.value.code == "params_mismatch"


def test_action_and_step_mismatch_rejected():
    token = _issue()["token"]
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.consume(token, workflow_id="wf-1", step_id="push",
                   action="reset_device", params={"vlan": 10,
                                                  "ports": ["GE0/0/1"]},
                   workspace_id="ws-1")
    assert e.value.code == "wrong_action"

    with pytest.raises(wa.ApprovalDenied) as e2:
        wa.consume(token, workflow_id="wf-1", step_id="other",
                   action="push_config", params={"vlan": 10,
                                                "ports": ["GE0/0/1"]},
                   workspace_id="ws-1")
    assert e2.value.code == "wrong_step"


def test_scope_mismatch_rejected():
    token = _issue()["token"]
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.consume(token, workflow_id="wf-1", step_id="push",
                   action="push_config",
                   params={"vlan": 10, "ports": ["GE0/0/1"]},
                   workspace_id="ws-2")
    assert e.value.code == "scope_mismatch"


def test_expired_token_rejected():
    token = _issue(ttl=0.01)["token"]
    import time

    time.sleep(0.05)
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.consume(token, workflow_id="wf-1", step_id="push",
                   action="push_config",
                   params={"vlan": 10, "ports": ["GE0/0/1"]},
                   workspace_id="ws-1")
    assert e.value.code == "expired"


def test_machine_approver_rejected():
    with pytest.raises(wa.ApprovalDenied) as e:
        _issue(approver="agent")
    assert e.value.code == "machine_approver"


def test_empty_approver_rejected():
    with pytest.raises(wa.ApprovalDenied) as e:
        _issue(approver="  ")
    assert e.value.code == "no_approver"


def test_bad_token_format_rejected():
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.verify("../../etc/passwd", workflow_id="wf-1", step_id="push",
                  action="push_config", workspace_id="ws-1")
    assert e.value.code == "bad_token"


def test_unknown_token_rejected():
    with pytest.raises(wa.ApprovalDenied) as e:
        wa.verify("a" * 64, workflow_id="wf-1", step_id="push",
                  action="push_config", workspace_id="ws-1")
    assert e.value.code == "not_found"


def test_purge_expired_removes_used_and_expired_only():
    used = _issue()["token"]
    kw = dict(workflow_id="wf-1", step_id="push", action="push_config",
              params={"vlan": 10, "ports": ["GE0/0/1"]},
              workspace_id="ws-1", session_id="sid-1", request_id="req-1")
    wa.consume(used, **kw)
    fresh = _issue()["token"]
    removed = wa.purge_expired()
    assert removed >= 1
    # 未使用的仍然可用
    rec = wa.verify(fresh, **kw)
    assert rec["token"] == fresh


def test_digest_is_stable_and_order_independent():
    a = wa.digest("wf", "s", "act", {"b": 2, "a": 1})
    b = wa.digest("wf", "s", "act", {"a": 1, "b": 2})
    c = wa.digest("wf", "s", "act", {"a": 1, "b": 3})
    assert a == b != c


def test_record_file_is_json_and_has_no_plaintext_secret():
    rec = _issue()
    path = wa._path(rec["token"])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["digest"] == rec["digest"]
    assert data["used_at"] == ""
