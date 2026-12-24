"""拓扑数据仓库（TopologyRepository）：拓扑数据的统一入口与元数据契约。

fixplan1 Phase 4 收口目标：
- 所有拓扑读写统一走本模块，业务模块不得绕过入口直接读全局快照；
- 快照带 ``_meta``：version / workspace_id / session_id / updated_at；
- v1 裸快照（无 ``_meta``）自动识别，提供迁移；
- 一致性检查：session_id 与路径归属、workspace_id 与反查结果比对；
- 删会话清理快照；删工作区按「保留 + 更新归属」策略处理。

物理存储不迁移：沿用 ``session/<sid>/topology_discovered.json``（泛洪）与
``session/<sid>/topology_snapshot.{json,md}``（视觉巡检）。fixplan 明确允许
按现有项目设计调整存储结构；本项目的工作区只是逻辑分组，不改 session/ 物理布局，
因此 Repository 是「逻辑统一入口 + 数据契约」层，底层执行委托给现有模块。

循环依赖：本模块延迟 import topology_flood / auto_topology / device_registry；
底层写盘函数延迟 import 本模块拿元数据。两边都在函数内部 import，运行期无环。
"""
from __future__ import annotations

import datetime
from pathlib import Path

from core.paths import BASE_DIR
from core.session_skills import SessionError, safe_name

SNAPSHOT_VERSION = 2          # v1 = 无 _meta 的裸快照；v2 = 带作用域元数据
META_KEY = "_meta"
_LEGACY_VERSION = 1


def _require_session(session: str, action: str) -> str:
    """会话 API 的显式身份校验：缺 session 直接拒绝，绝不回落全局快照。"""
    sid = str(session or "").strip()
    if not sid:
        raise SessionError(
            f"缺少会话标识：{action}必须绑定具体会话；"
            "CLI 全局访问请使用显式 cli_* 接口")
    return safe_name(sid, "会话标识")


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def build_meta(session: str = "", workspace_id: str | None = None,
               kind: str = "flood") -> dict:
    """生成快照元数据。workspace 显式优先，否则由 session 反查（落 default）。"""
    from core.device_registry import workspace_for_session

    return {
        "version": SNAPSHOT_VERSION,
        "workspace_id": workspace_for_session(session, workspace_id),
        "session_id": str(session or ""),
        "updated_at": _now(),
        "kind": kind,
    }


def read_meta(data) -> dict:
    """读快照元数据；v1 裸快照返回带 ``legacy=True`` 的推断值，绝不抛异常。"""
    meta = data.get(META_KEY) if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        return {"version": _LEGACY_VERSION, "workspace_id": "",
                "session_id": "", "updated_at": "", "kind": "", "legacy": True}
    out = dict(meta)
    out["legacy"] = int(out.get("version", _LEGACY_VERSION)) < SNAPSHOT_VERSION
    return out


def _read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        import json

        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


class TopologyRepository:
    """拓扑快照的统一门面：作用域解析 + 读写 + 迁移 + 一致性 + 清理。

    所有方法都是实例方法但无可变状态；``workspace_store`` 仅用于测试注入，
    正常路径走 ``device_registry.workspace_for_session``（它内部读工作区台账）。
    """

    def __init__(self, workspace_store=None):
        self._workspace_store = workspace_store

    # ------------------------------------------------------------ 作用域 / 路径
    def scope(self, session: str = "", workspace_id: str | None = None) -> tuple[str, str]:
        """返回 ``(workspace_id, session_id)``。显式 workspace 优先，否则由 session 反查。"""
        if workspace_id:
            from core.device_registry import _norm_ws

            return _norm_ws(workspace_id), str(session or "")
        from core.device_registry import workspace_for_session

        return workspace_for_session(session), str(session or "")

    def flood_path(self, session: str = "", workspace_id: str | None = None) -> Path:
        """会话泛洪快照路径。缺 session 直接拒绝；workspace 不改变物理路径。"""
        from core import topology_flood

        sid = _require_session(session, "读取泛洪拓扑路径")
        return topology_flood.session_snapshot_path(sid)

    def cli_flood_path(self) -> Path:
        """CLI 显式全局泛洪快照路径（仅 CLI / 迁移入口使用）。"""
        from core import topology_flood

        return topology_flood.SNAPSHOT_PATH

    def vision_paths(self, session: str = "", workspace_id: str | None = None) -> tuple[Path, Path]:
        """会话视觉巡检快照路径（JSON + Markdown）。缺 session 直接拒绝。"""
        from core import auto_topology

        sid = _require_session(session, "读取视觉巡检快照路径")
        return auto_topology.session_snapshot_paths(sid)

    def cli_vision_paths(self) -> tuple[Path, Path]:
        """CLI 显式全局视觉巡检快照路径（仅 CLI / 迁移入口使用）。"""
        from core import auto_topology

        return auto_topology.cli_snapshot_paths()

    # ------------------------------------------------------------ 读
    def load_flood(self, session: str = "", workspace_id: str | None = None):
        """读指定会话的泛洪拓扑；会话无快照返回 None，绝不回落全局。"""
        from core import topology_flood

        sid = _require_session(session, "读取泛洪拓扑")
        return topology_flood.load_snapshot(session=sid)

    def cli_load_flood(self):
        """CLI 显式全局泛洪快照读取（仅 CLI 兼容入口使用）。"""
        from core import topology_flood

        return topology_flood.cli_load_snapshot()

    def load_vision(self, session: str = "", workspace_id: str | None = None) -> dict | None:
        """读指定会话的视觉巡检快照；会话无快照返回 None，绝不回落全局。"""
        from core import auto_topology

        sid = _require_session(session, "读取视觉巡检快照")
        return auto_topology.load_snapshot(session=sid)

    def cli_load_vision(self) -> dict | None:
        """CLI 显式全局视觉巡检快照读取（仅 CLI 兼容入口使用）。"""
        from core import auto_topology

        return auto_topology.cli_load_snapshot()

    def flood_meta(self, session: str = "", workspace_id: str | None = None) -> dict:
        """只读泛洪快照的元数据（不构造 Topology）。"""
        return read_meta(_read_json(self.flood_path(session, workspace_id)))

    def vision_meta(self, session: str = "", workspace_id: str | None = None) -> dict:
        """只读视觉快照的元数据。"""
        jp, _ = self.vision_paths(session, workspace_id)
        return read_meta(_read_json(jp))

    # ------------------------------------------------------------ 写
    def save_flood(self, topo, session: str = "", workspace_id: str | None = None) -> Path:
        """保存泛洪拓扑到指定会话（元数据由底层写盘函数注入）。"""
        from core import topology_flood

        sid = _require_session(session, "保存泛洪拓扑")
        return topology_flood.save_snapshot(topo, session=sid)

    def save_vision(self, result: dict, session: str = "", workspace_id: str | None = None) -> None:
        """保存视觉巡检结论到指定会话（元数据由底层写盘函数注入）。"""
        from core import auto_topology

        sid = _require_session(session, "保存视觉巡检结论")
        auto_topology._save_snapshot(result, session=sid)

    # ------------------------------------------------------------ 注入上下文
    @staticmethod
    def _flood_context_text(topo, age: float | None, max_chars: int) -> str:
        from core import topology_flood

        if topo is None or not topo.devices:
            return ""
        body = topology_flood.context_for_model(topo, max_chars=max_chars)
        head = ("\n\n【实测拓扑（LLDP/MAC 泛洪发现，可信度高于图片识读；"
                "与图片结论冲突时以本段为准）】\n")
        if age is not None:
            body += (f"\n（快照约 {age} 分钟前生成；需要最新状态时"
                     f"调用 discover_topology 重新探测）")
        return head + body

    def flood_context(self, session: str = "", max_chars: int = 1200) -> str:
        """指定会话实测拓扑的提示词段落（缺 session 拒绝，不回落全局）。"""
        from core import topology_flood

        sid = _require_session(session, "读取泛洪拓扑上下文")
        topo = self.load_flood(sid)
        age = topology_flood.snapshot_age_min(session=sid) if topo is not None else None
        return self._flood_context_text(topo, age, max_chars)

    def cli_flood_context(self, max_chars: int = 1200) -> str:
        """CLI 显式全局实测拓扑上下文（仅 CLI 兼容入口使用）。"""
        from core import topology_flood

        topo = topology_flood.cli_load_snapshot()
        age = topology_flood.cli_snapshot_age_min() if topo is not None else None
        return self._flood_context_text(topo, age, max_chars)

    def vision_context(self, session: str = "", max_chars: int = 1500) -> str:
        """指定会话视觉巡检拓扑的提示词段落（缺 session 拒绝，不回落全局）。"""
        from core import auto_topology

        sid = _require_session(session, "读取视觉巡检拓扑上下文")
        return auto_topology.context_for_model(max_chars=max_chars, session=sid)

    def cli_vision_context(self, max_chars: int = 1500) -> str:
        """CLI 显式全局视觉巡检上下文（仅 CLI 兼容入口使用）。"""
        from core import auto_topology

        return auto_topology.cli_context_for_model(max_chars=max_chars)

    # ------------------------------------------------------------ 迁移 / 一致性
    def migrate_legacy(self, session: str = "", workspace_id: str | None = None) -> bool:
        """把 v1 裸快照补上 _meta 后重写。返回是否发生迁移。

        只给已有快照补元数据，不造快照；新写的快照自带 _meta，无需迁移。
        """
        migrated = False
        sid = _require_session(session, "迁移拓扑快照")
        ws, sid = self.scope(sid, workspace_id)
        p = self.flood_path(sid, ws)
        data = _read_json(p)
        if data is not None and read_meta(data).get("legacy"):
            data[META_KEY] = build_meta(sid, ws, "flood")
            p.write_text(_dumps(data), encoding="utf-8")
            migrated = True
        jp, _ = self.vision_paths(sid, ws)
        vdata = _read_json(jp)
        if vdata is not None and read_meta(vdata).get("legacy"):
            vdata[META_KEY] = build_meta(sid, ws, "vision")
            jp.write_text(_dumps(vdata), encoding="utf-8")
            migrated = True
        return migrated

    def check_consistency(self, session: str = "", workspace_id: str | None = None) -> dict:
        """检查快照元数据与路径作用域是否一致。返回结构化报告，不抛异常。

        检查项：session_id 与请求 sid 是否相符；workspace_id 与反查结果是否相符；
        是否 v1 裸快照（需迁移）。问题记入 ``issues``，``ok`` 为总体结论。
        """
        sid = _require_session(session, "检查拓扑快照一致性")
        ws, sid = self.scope(sid, workspace_id)
        report: dict = {"ok": True, "workspace_id": ws, "session_id": sid,
                        "issues": [], "checked": []}

        for kind, path in (("flood", self.flood_path(sid, ws)),
                           ("vision", self.vision_paths(sid, ws)[0])):
            data = _read_json(path)
            if data is None:
                continue
            meta = read_meta(data)
            report["checked"].append(kind)
            if meta.get("legacy"):
                report["issues"].append({"kind": kind, "code": "legacy_snapshot",
                                         "detail": "v1 裸快照，缺少作用域元数据，建议迁移"})
                continue
            actual_sid = str(meta.get("session_id", ""))
            if actual_sid != sid:
                report["issues"].append({
                    "kind": kind, "code": "session_mismatch",
                    "detail": f"快照标记 session={actual_sid!r}，但读取路径属于 {sid!r}",
                })
            actual_ws = str(meta.get("workspace_id", ""))
            if actual_ws and actual_ws != ws:
                report["issues"].append({
                    "kind": kind, "code": "workspace_mismatch",
                    "detail": f"快照标记 workspace={actual_ws!r}，但反查为 {ws!r}",
                })
        report["ok"] = not report["issues"]
        return report

    # ------------------------------------------------------------ 清理
    def purge_session(self, sid: str) -> list[Path]:
        """删除会话的拓扑快照（删会话时调用）。返回被删文件列表。

        Phase 10：连同 ``session/<sid>/topology_history/`` 的归档快照一起清掉——
        归档里有完整的链路与地址信息，留一个「已删会话」的拓扑档案没有意义。
        """
        from core import auto_topology, topology_flood

        sid = _require_session(sid, "清理会话拓扑快照")
        candidates = [topology_flood.session_snapshot_path(sid)]
        candidates.extend(auto_topology.session_snapshot_paths(sid))
        removed: list[Path] = []
        for p in candidates:
            try:
                if p.exists():
                    p.unlink()
                    removed.append(p)
            except OSError:
                pass
        try:
            from core import topology_history

            topology_history.purge(sid)
        except Exception:  # noqa: BLE001  归档清理失败不能拖垮删会话
            pass
        return removed

    def reassign_workspace(self, old_ws: str, new_ws: str = "default",
                           sids: list[str] | None = None) -> int:
        """删工作区后的归属更新：快照的 workspace_id 从 old_ws 改为 new_ws。

        数据保留策略：会话退回默认组后仍在，快照物理路径不变、内容不删，
        只更新元数据里的 workspace_id，保证一致性检查通过。返回更新文件数。

        ``sids`` 由调用方在删除工作区**之前**从 Workspace 对象捕获后传入
        （删除后台账里已查不到旧工作区）；未传时尝试从当前台账反查作兜底。
        """
        from core.device_registry import _norm_ws

        old_ws, new_ws = _norm_ws(old_ws), _norm_ws(new_ws)
        changed = 0
        if sids is None:
            try:
                from core.workspace_store import WorkspaceStore

                found = WorkspaceStore().get(old_ws)
                sids = list(found.sessions) if found else []
            except Exception:  # noqa: BLE001  台账不可读则跳过，不拖垮删除流程
                sids = []
        for sid in sids:
            for path in (self.flood_path(sid), self.vision_paths(sid)[0]):
                data = _read_json(path)
                if data is None or META_KEY not in data:
                    continue
                if str(data[META_KEY].get("workspace_id", "")) != old_ws:
                    continue
                data[META_KEY]["workspace_id"] = new_ws
                data[META_KEY]["updated_at"] = _now()
                try:
                    path.write_text(_dumps(data), encoding="utf-8")
                    changed += 1
                except OSError:
                    pass
        return changed


def _dumps(data: dict) -> str:
    import json

    return json.dumps(data, ensure_ascii=False, indent=2)
