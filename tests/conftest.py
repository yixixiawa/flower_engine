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
