"""全局状态隔离专项 — Phase 5 九场景最终门禁补充测试。

FixPlan §5 的九场景中，S2～S9 由既有专项测试逐项覆盖（见
`MD/reports/global_state_isolation_acceptance.md` 的矩阵映射）；
本文件补齐 S1 组合场景，确保验收矩阵全部落在真实入口上：

- S1：A/B 真并发同时发起拓扑、RAG、手册、报告、运行日志请求，零串会话。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from core import request_context as rc


@pytest.fixture(autouse=True)
def _isolate_cancel_registry():
    """与其他用例隔离取消注册表，避免历史用例未 release 的条目污染绝对断言。"""
    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()
    yield
    with rc._REGISTRY_LOCK:
        rc._CANCEL_EVENTS.clear()


def test_s1_ab_concurrent_topology_rag_manual_report(tmp_path, monkeypatch):
    """S1：两个会话真并发访问拓扑 / RAG / 手册 / 报告 / 日志，零串会话。"""
    from core import data_report, device_manual, rag, run_log
    from core import session_skills as ss
    from core.topology_repository import TopologyRepository

    monkeypatch.setattr(ss, "SESSIONS_DIR", tmp_path / "sessions")
    monkeypatch.setattr(run_log, "LOG_ROOT", tmp_path / "run_logs")
    monkeypatch.delenv(ss.ENV_VAR, raising=False)

    repo = TopologyRepository()

    def work(sid: str, tag: str) -> dict:
        ctx = rc.RequestContext.create(session=sid)
        try:
            seen = {
                "flood": repo.flood_path(ctx.session_id),
                "vision": repo.vision_paths(ctx.session_id),
                "manual": device_manual._resolve_session(ctx.session_id),
                "rag": rag._run_log_digests(ctx.session_id),
                "report": data_report.collect(session=ctx.session_id,
                                              current_session=ctx.session_id),
            }
            for i in range(10):
                run_log.log_step(session_id=ctx.session_id, request_id=ctx.request_id,
                                 round_no=i, name="probe", args={},
                                 output=f"{tag}-{i}")
            return seen
        finally:
            ctx.release()

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(work, "A", "TA")
        fb = pool.submit(work, "B", "TB")
        out_a, out_b = fa.result(), fb.result()

    assert "A" in out_a["flood"].parts and "A" in str(out_a["vision"])
    assert "B" in out_b["flood"].parts and "B" in str(out_b["vision"])
    assert out_a["flood"] != out_b["flood"]
    assert out_a["manual"] == "A" and out_b["manual"] == "B"
    assert out_a["report"]["session"] == "A"
    assert out_b["report"]["session"] == "B"
    assert isinstance(out_a["rag"], list) and isinstance(out_b["rag"], list)

    lines_a = [str(r.get("output", "")) for r in run_log.read_session("A")]
    lines_b = [str(r.get("output", "")) for r in run_log.read_session("B")]
    assert len(lines_a) == 10 and len(lines_b) == 10
    assert all(s.startswith("TA-") for s in lines_a)
    assert all(s.startswith("TB-") for s in lines_b)
    assert len(rc._CANCEL_EVENTS) == 0
