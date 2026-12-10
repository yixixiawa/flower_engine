"""工作区管理编排层（无 Qt 依赖）。

Phase 7 的 GUI 只负责「展示 + 用户确认」，真正的校验顺序、跨模块迁移与回滚都在
这里，这样删除/迁移的边界行为不用启动 QApplication 也能测到。

设计约束（fixplan2 §5.3）：
- 不重写 ``WorkspaceStore`` 的存储结构，只调用它的公开 API；
- 删除工作区不删会话、不删拓扑快照，只改归属；
- 设备迁移走 ``DeviceRegistry`` 的工作区级 API（``move_device``），
  不允许靠改显示名「假装」迁过去；
- 删除过程中任何一步失败，都要回到「删除前」的状态（设备回迁 + 拓扑回写）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from core.workspace_store import DEFAULT_ID, WorkspaceStore

#: 设备清单读取器：workspace_id -> [{key, name, transport, host, port, source, ...}]
DeviceLister = Callable[[str], list[dict]]
#: 设备迁移器：(source_ws, target_ws, device_key) -> 是否成功
DeviceMover = Callable[[str, str, str], bool]
#: 会话内设备读取器：sid -> [{key, name, ...}]
SessionDeviceLister = Callable[[str], list[dict]]
#: 拓扑快照计数器：sids -> 快照文件数
SnapshotCounter = Callable[[list[str]], int]

#: 同一条写入错误在这个时间窗内重复出现时，只记日志不再弹窗（P7-06）
DEFAULT_FAILURE_DEDUPE_SECONDS = 5.0


def is_duplicate_failure(last_message: str, last_at: float, message: str,
                         now: float,
                         window: float = DEFAULT_FAILURE_DEDUPE_SECONDS) -> bool:
    """同一错误是否在去重窗口内重复发生。

    抽成纯函数是为了能单测「连续失败不刷屏」这条规则，不必去驱动 Qt 对话框。
    """
    if not last_message or not message or message != last_message:
        return False
    return (now - last_at) < window


# ---------------------------------------------------------------- 默认实现
def _default_device_lister(workspace_id: str) -> list[dict]:
    from core import device_registry

    return device_registry.list_devices(workspace_id)


def _default_device_mover(source: str, target: str, key: str) -> bool:
    from core import device_registry

    return bool(device_registry.move_device(source, target, key))


def _default_session_device_lister(sid: str) -> list[dict]:
    from core import device_registry

    try:
        return device_registry.session_devices(sid)
    except Exception:  # noqa: BLE001  会话目录不可读 = 该会话没有设备
        return []


def _default_snapshot_counter(sids: list[str]) -> int:
    """统计这些会话的拓扑快照文件数（flood + vision 各算一个）。"""
    if not sids:
        return 0
    try:
        from core.topology_repository import TopologyRepository

        repo = TopologyRepository()
    except Exception:  # noqa: BLE001  拓扑模块不可用不影响工作区管理
        return 0
    total = 0
    for sid in sids:
        for path in (repo.flood_path(sid), repo.vision_paths(sid)[0]):
            try:
                total += 1 if path.exists() else 0
            except OSError:
                pass
    return total


def _repo():
    """取 TopologyRepository；不可用时返回 None（调用方降级为「不改元数据」）。"""
    try:
        from core.topology_repository import TopologyRepository

        return TopologyRepository()
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------- 摘要
@dataclass(frozen=True)
class WorkspaceSummary:
    """工作区在管理界面里的一行摘要。"""

    id: str
    name: str
    session_count: int
    device_count: int
    snapshot_count: int
    updated: str
    active: bool
    is_default: bool
    device_error: str = ""

    def describe(self) -> str:
        """详情面板用的多行文本。"""
        lines = [
            f"名称：{self.name}",
            f"ID：{self.id}",
            f"会话：{self.session_count} 个",
            f"设备：{self.device_count} 台",
            f"拓扑快照：{self.snapshot_count} 个",
            f"最近更新：{self.updated or '—'}",
            f"状态：{'当前工作区' if self.active else '未激活'}"
            + ("（默认工作区，不可删除）" if self.is_default else ""),
        ]
        if self.device_error:
            lines.append(f"设备清单读取失败：{self.device_error}")
        return "\n".join(lines)


def summarize(store: WorkspaceStore, *,
              devices: DeviceLister | None = None,
              snapshots: SnapshotCounter | None = None) -> list[WorkspaceSummary]:
    """给每个工作区算一份摘要；单个工作区出错不影响其它工作区。"""
    device_lister = devices or _default_device_lister
    snapshot_counter = snapshots or _default_snapshot_counter
    active = store.active_workspace_id
    out: list[WorkspaceSummary] = []
    for ws in store.all():
        device_error = ""
        try:
            device_count = len(device_lister(ws.id))
        except Exception as e:  # noqa: BLE001  台账坏了也要能看见工作区本身
            device_count, device_error = 0, f"{type(e).__name__}: {e}"
        try:
            snapshot_count = int(snapshot_counter(list(ws.sessions)))
        except Exception:  # noqa: BLE001
            snapshot_count = 0
        out.append(WorkspaceSummary(
            id=ws.id, name=ws.name, session_count=len(ws.sessions),
            device_count=device_count, snapshot_count=snapshot_count,
            updated=ws.updated, active=(ws.id == active),
            is_default=(ws.id == DEFAULT_ID), device_error=device_error,
        ))
    return out


# ---------------------------------------------------------------- 切换
def switch(store: WorkspaceStore, ws_id: str) -> bool:
    """切换活动工作区。

    只做「存在性校验 + 落盘」，视图刷新由 GUI 负责——这样切换失败时界面
    还没动过，不会出现「界面切了、台账没切」的假成功。
    """
    if store.get(ws_id) is None:
        return False
    return bool(store.set_active(ws_id))


# ---------------------------------------------------------------- 迁移
@dataclass
class MoveSessionReport:
    ok: bool = False
    reason: str = ""
    source_ws: str = ""
    target_ws: str = ""
    devices_moved: list[str] = field(default_factory=list)
    devices_failed: list[str] = field(default_factory=list)
    snapshots_updated: int = 0
    warnings: list[str] = field(default_factory=list)

    def describe(self) -> str:
        if not self.ok:
            return f"会话未移动：{self.reason or '未知原因'}"
        lines = [f"会话已移动到「{self.target_ws}」"]
        if self.snapshots_updated:
            lines.append(f"拓扑元数据已更新：{self.snapshots_updated} 个快照")
        if self.devices_moved:
            lines.append(f"随会话迁移设备：{len(self.devices_moved)} 台")
        if self.devices_failed:
            lines.append(f"设备未能迁移（仍留在原工作区）：{len(self.devices_failed)} 台")
        lines.extend(self.warnings)
        return "\n".join(lines)


def move_session(store: WorkspaceStore, sid: str, target_ws: str, *,
                 move_devices: bool = False,
                 devices: SessionDeviceLister | None = None,
                 mover: DeviceMover | None = None,
                 repo=None) -> MoveSessionReport:
    """把会话移到目标工作区，并同步拓扑元数据。

    ``move_devices`` 打开时，把该会话里出现过的运行期设备一并迁到目标工作区。
    设备迁移是**尽力而为**：会话归属已经改了，设备迁不动只能记进报告，
    不能因此把会话推回原工作区（那会让用户以为移动失败，实际拓扑已改）。
    """
    sid = str(sid or "").strip()
    target_ws = str(target_ws or "").strip()
    report = MoveSessionReport(target_ws=target_ws)
    if not sid:
        report.reason = "会话 ID 为空"
        return report
    if store.get(target_ws) is None:
        report.reason = "目标工作区不存在（可能已被删除）"
        return report

    source_ws = store.workspace_of(sid)
    report.source_ws = source_ws
    if source_ws == target_ws:
        report.ok = True
        report.reason = "该会话已在目标工作区"
        return report

    # 设备清单必须在会话归属变更**之前**读：变更后 session_devices 会按新工作区
    # 反查，读到的就是空的（甚至读到别的同名设备）。
    device_rows: list[dict] = []
    if move_devices:
        lister = devices or _default_session_device_lister
        try:
            device_rows = [d for d in lister(sid)
                           if d.get("source") != "inventory" and d.get("key")]
        except Exception as e:  # noqa: BLE001
            report.warnings.append(f"设备清单读取失败：{type(e).__name__}: {e}")

    try:
        moved = store.move_session(sid, target_ws)
    except Exception as e:  # noqa: BLE001  存储层异常向上暴露为失败
        report.reason = f"工作区台账写入失败：{type(e).__name__}: {e}"
        return report
    if not moved:
        report.reason = "工作区台账拒绝了本次移动（会话或目标工作区不存在）"
        return report

    # 拓扑归属：快照物理位置不变，只改 _meta.workspace_id
    repository = repo if repo is not None else _repo()
    if repository is not None and hasattr(repository, "reassign_workspace"):
        try:
            report.snapshots_updated = int(
                repository.reassign_workspace(source_ws, target_ws, [sid]))
        except Exception as e:  # noqa: BLE001  元数据更新失败不推翻会话移动
            report.warnings.append(f"拓扑元数据更新失败：{type(e).__name__}: {e}")

    device_mover = mover or _default_device_mover
    for row in device_rows:
        key = str(row.get("key") or "")
        try:
            if device_mover(source_ws, target_ws, key):
                report.devices_moved.append(key)
            else:
                report.devices_failed.append(key)
        except Exception:  # noqa: BLE001
            report.devices_failed.append(key)

    report.ok = True
    return report


@dataclass
class MoveDeviceReport:
    ok: bool = False
    reason: str = ""
    device_key: str = ""
    source_ws: str = ""
    target_ws: str = ""

    def describe(self) -> str:
        if not self.ok:
            return f"设备未移动：{self.reason or '未知原因'}"
        return f"设备 {self.device_key} 已移动到「{self.target_ws}」"


def move_device(store: WorkspaceStore, source_ws: str, target_ws: str,
                device_key: str, *, mover: DeviceMover | None = None) -> MoveDeviceReport:
    """工作区之间的设备迁移（校验两侧工作区，调用 DeviceRegistry）。"""
    device_key = str(device_key or "").strip()
    report = MoveDeviceReport(device_key=device_key, source_ws=source_ws,
                              target_ws=target_ws)
    if not device_key:
        report.reason = "设备标识为空"
        return report
    if store.get(source_ws) is None:
        report.reason = "源工作区不存在"
        return report
    if store.get(target_ws) is None:
        report.reason = "目标工作区不存在"
        return report
    if source_ws == target_ws:
        report.ok = True
        report.reason = "设备已在目标工作区"
        return report
    moved = (mover or _default_device_mover)(source_ws, target_ws, device_key)
    if not moved:
        report.reason = "迁移被拒绝（种子清单设备只读，或源端/目标端写入失败）"
        return report
    report.ok = True
    return report


# ---------------------------------------------------------------- 删除
@dataclass
class DeleteReport:
    ok: bool = False
    deleted_id: str = ""
    name: str = ""
    sessions_moved: int = 0
    devices_moved: list[str] = field(default_factory=list)
    devices_failed: list[str] = field(default_factory=list)
    snapshots_updated: int = 0
    rollback: bool = False
    reason: str = ""
    warnings: list[str] = field(default_factory=list)

    def describe(self) -> str:
        if not self.ok:
            head = f"工作区未删除：{self.reason or '未知原因'}"
            return head + ("\n已回滚到删除前的状态" if self.rollback else "")
        lines = [f"工作区「{self.name}」已删除",
                 f"会话保留并回到默认工作区：{self.sessions_moved} 个"]
        if self.devices_moved:
            lines.append(f"设备迁入默认工作区：{len(self.devices_moved)} 台")
        if self.devices_failed:
            lines.append(f"设备未能迁移（原记录保留）：{len(self.devices_failed)} 台")
        if self.snapshots_updated:
            lines.append(f"拓扑快照归属已更新：{self.snapshots_updated} 个")
        lines.extend(self.warnings)
        return "\n".join(lines)


def delete_workspace(store: WorkspaceStore, ws_id: str, *,
                     devices: DeviceLister | None = None,
                     mover: DeviceMover | None = None,
                     repo=None) -> DeleteReport:
    """删除工作区：会话回默认组、设备迁默认组、拓扑只改归属。

    执行顺序刻意是「先迁设备 → 再改拓扑 → 最后删台账」：
    台账删除是唯一会真正丢连接的步骤，放最后；它失败时前面两步都能回滚，
    不会出现「工作区没了、设备还挂在旧 id 下」的半成品状态。
    """
    report = DeleteReport(deleted_id=str(ws_id or ""))
    ws = store.get(ws_id) if ws_id else None
    if ws is None:
        report.reason = "工作区不存在（可能已被删除）"
        return report
    report.name = ws.name
    if ws.id == DEFAULT_ID:
        report.reason = "默认工作区不可删除"
        return report

    sids = list(ws.sessions)
    report.sessions_moved = len(sids)

    device_lister = devices or _default_device_lister
    try:
        rows = [d for d in device_lister(ws.id)
                if d.get("source") != "inventory" and d.get("key")]
    except Exception as e:  # noqa: BLE001  读不到设备就当作没有可迁设备
        rows = []
        report.warnings.append(f"设备清单读取失败：{type(e).__name__}: {e}")

    mover_fn = mover or _default_device_mover
    for row in rows:
        key = str(row.get("key") or "")
        try:
            if mover_fn(ws.id, DEFAULT_ID, key):
                report.devices_moved.append(key)
            else:
                report.devices_failed.append(key)
        except Exception:  # noqa: BLE001
            report.devices_failed.append(key)

    repository = repo if repo is not None else _repo()
    if repository is not None and hasattr(repository, "reassign_workspace"):
        try:
            report.snapshots_updated = int(
                repository.reassign_workspace(ws.id, DEFAULT_ID, sids))
        except Exception as e:  # noqa: BLE001
            report.warnings.append(f"拓扑元数据更新失败：{type(e).__name__}: {e}")

    try:
        deleted = store.delete(ws.id)
    except Exception as e:  # noqa: BLE001  存储异常按「删除失败」处理，走回滚
        deleted = False
        report.warnings.append(f"台账写入异常：{type(e).__name__}: {e}")

    if not deleted:
        report.reason = "工作区台账删除失败"
        _rollback_delete(mover_fn, repository, ws.id, sids, report)
        return report

    report.ok = True
    return report


def _rollback_delete(mover: DeviceMover, repo, old_ws: str, sids: list[str],
                     report: DeleteReport) -> None:
    """把已经迁走的设备和改过的拓扑元数据挪回去。"""
    report.rollback = True
    report.sessions_moved = 0
    for key in list(report.devices_moved):
        try:
            if mover(DEFAULT_ID, old_ws, key):
                report.devices_moved.remove(key)
            else:
                report.warnings.append(f"设备 {key} 回滚失败，需人工迁回「{old_ws}」")
        except Exception:  # noqa: BLE001
            report.warnings.append(f"设备 {key} 回滚异常，需人工迁回「{old_ws}」")
    if repo is not None and report.snapshots_updated:
        try:
            # 只回写本次动过的会话：删除失败后台账仍在，范围必须与去程一致，
            # 否则会把默认工作区里别的会话快照一起改到旧工作区名下。
            repo.reassign_workspace(DEFAULT_ID, old_ws, sids)
        except Exception:  # noqa: BLE001
            report.warnings.append("拓扑元数据回滚失败，一致性检查会报告归属不一致")
