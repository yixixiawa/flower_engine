"""工作区管理对话框（Phase 7 / P7-01）。

界面只做三件事：列清单、展示选中工作区的明细、把用户动作以信号抛给主窗口。
真正的校验与迁移在 ``core.workspace_admin``，这里不碰磁盘。

为什么明细要分「会话 / 设备」两栏：
- 会话是工作区的组织单位，用户移动的是它；
- 设备是工作区的隔离边界，用户迁移的是它；
两者都必须在切换/迁移前看得见，否则「删除工作区」这类不可逆操作全靠猜。
"""
from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.workspace_admin import WorkspaceSummary
from gui.theme import Palette

COLUMNS = ("工作区", "ID", "会话", "设备", "快照", "最近更新", "当前")


class WorkspaceManagerDialog(QDialog):
    """工作区管理中心：清单 + 明细 + 动作按钮。"""

    create_requested = pyqtSignal(str)                 # 名称
    rename_requested = pyqtSignal(str, str)            # (工作区 id, 新名称)
    delete_requested = pyqtSignal(str)                 # 工作区 id
    switch_requested = pyqtSignal(str)                 # 工作区 id
    move_session_requested = pyqtSignal(str, str)      # (sid, 目标工作区 id)
    move_device_requested = pyqtSignal(str, str, str)  # (设备 key, 源, 目标)

    def __init__(self,
                 summaries_provider: Callable[[], list[WorkspaceSummary]],
                 sessions_provider: Callable[[str], list[tuple[str, str]]],
                 devices_provider: Callable[[str], list[dict]],
                 palette: Palette,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._summaries = summaries_provider
        self._sessions = sessions_provider
        self._devices = devices_provider
        self.palette_ref = palette
        self._rows: list[WorkspaceSummary] = []
        self._selected_id = ""

        self.setWindowTitle("工作区管理")
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.WindowCloseButtonHint)
        self.setMinimumSize(900, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        tip = QLabel("工作区是设备与拓扑的隔离边界：切换工作区只改变当前视图，"
                     "不会删除任何会话或快照。删除工作区时会话回到默认工作区，"
                     "设备与拓扑只改归属。")
        tip.setObjectName("Hint")
        tip.setWordWrap(True)
        root.addWidget(tip)

        split = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        head = self.table.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, len(COLUMNS)):
            head.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self._on_selection)
        left_layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.setSpacing(6)
        self.btn_create = QPushButton("新建")
        self.btn_rename = QPushButton("重命名")
        self.btn_delete = QPushButton("删除")
        for btn in (self.btn_create, self.btn_rename, self.btn_delete):
            row.addWidget(btn)
        row.addStretch(1)
        left_layout.addLayout(row)
        split.addWidget(left)

        split.addWidget(self._build_detail())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 4)
        root.addWidget(split, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("关闭")
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

        self.btn_create.clicked.connect(self._create)
        self.btn_rename.clicked.connect(self._rename)
        self.btn_delete.clicked.connect(self._delete)

        self.reload()

    # -------------------------------------------------- 布局
    def _build_detail(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 0, 0, 0)
        layout.setSpacing(8)

        self.detail_label = QLabel("选择左侧工作区查看明细")
        self.detail_label.setObjectName("Hint")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)

        bold = QFont()
        bold.setBold(True)
        label = QLabel("会话")
        label.setFont(bold)
        layout.addWidget(label)
        self.session_view = QListWidget()
        self.session_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.session_view.itemSelectionChanged.connect(self._sync_move_buttons)
        layout.addWidget(self.session_view, 1)

        label2 = QLabel("设备")
        label2.setFont(bold)
        layout.addWidget(label2)
        self.device_view = QTableWidget(0, 3)
        self.device_view.setHorizontalHeaderLabels(("名称", "地址", "来源"))
        self.device_view.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.device_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.device_view.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.device_view.verticalHeader().setVisible(False)
        self.device_view.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        self.device_view.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.ResizeToContents)
        self.device_view.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.ResizeToContents)
        self.device_view.itemSelectionChanged.connect(self._sync_move_buttons)
        layout.addWidget(self.device_view, 1)

        move_row = QHBoxLayout()
        move_row.setSpacing(6)
        move_row.addWidget(QLabel("目标："))
        self.target_box = QComboBox()
        self.target_box.setMinimumWidth(150)
        move_row.addWidget(self.target_box, 1)
        self.btn_move_session = QPushButton("移动所选会话")
        self.btn_move_device = QPushButton("移动所选设备")
        move_row.addWidget(self.btn_move_session)
        move_row.addWidget(self.btn_move_device)
        layout.addLayout(move_row)

        self.btn_switch = QPushButton("切换到该工作区")
        self.btn_switch.setObjectName("Primary")
        layout.addWidget(self.btn_switch)

        self.btn_move_session.clicked.connect(self._move_session)
        self.btn_move_device.clicked.connect(self._move_device)
        self.btn_switch.clicked.connect(self._switch)
        return panel

    # -------------------------------------------------- 数据
    def reload(self) -> None:
        """重读摘要并保持当前选中项（动作完成后由主窗口调用）。"""
        keep = self.selected_workspace()
        try:
            self._rows = list(self._summaries() or [])
        except Exception as e:  # noqa: BLE001  页面不能因为读不到摘要就崩
            self._rows = []
            self.detail_label.setText(f"工作区摘要读取失败：{type(e).__name__}: {e}")

        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for i, s in enumerate(self._rows):
            cells = (s.name, s.id, str(s.session_count), str(s.device_count),
                     str(s.snapshot_count), s.updated or "—",
                     "●" if s.active else "")
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if col in (2, 3, 4, 6):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 1:
                    item.setToolTip(s.id)
                self.table.setItem(i, col, item)
            if s.active:
                for col in range(len(COLUMNS)):
                    it = self.table.item(i, col)
                    if it is not None:
                        f = it.font()
                        f.setBold(True)
                        it.setFont(f)
        self.table.blockSignals(False)

        self._fill_target_box()
        target = keep if self._find_row(keep) is not None else (
            self._rows[0].id if self._rows else "")
        if target:
            self._select_workspace(target)
        else:
            self._selected_id = ""
            self._fill_detail()

    def selected_workspace(self) -> str:
        return self._selected_id or self._current_row_id()

    def _current_row_id(self) -> str:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return self._rows[row].id
        return ""

    def _find_row(self, ws_id: str) -> int | None:
        for i, s in enumerate(self._rows):
            if s.id == ws_id:
                return i
        return None

    def _select_workspace(self, ws_id: str) -> None:
        row = self._find_row(ws_id)
        if row is None:
            return
        self.table.selectRow(row)
        self._on_selection()

    def _summary(self) -> WorkspaceSummary | None:
        ws_id = self.selected_workspace()
        row = self._find_row(ws_id) if ws_id else None
        return self._rows[row] if row is not None else None

    def _fill_target_box(self) -> None:
        current_ws = self.selected_workspace()
        self.target_box.blockSignals(True)
        self.target_box.clear()
        for s in self._rows:
            if s.id == current_ws:
                continue
            self.target_box.addItem(("# " if s.is_default else "") + s.name, s.id)
        self.target_box.blockSignals(False)

    # -------------------------------------------------- 明细刷新
    def _on_selection(self) -> None:
        ws_id = self._current_row_id()
        if ws_id:
            self._selected_id = ws_id
        self._fill_detail()

    def _fill_detail(self) -> None:
        summary = self._summary()
        if summary is None:
            self.detail_label.setText("选择左侧工作区查看明细")
            self.session_view.clear()
            self.device_view.setRowCount(0)
            for btn in (self.btn_rename, self.btn_delete, self.btn_move_session,
                        self.btn_move_device, self.btn_switch):
                btn.setEnabled(False)
            return

        self.detail_label.setText(summary.describe())
        self.btn_rename.setEnabled(not summary.is_default)
        self.btn_delete.setEnabled(not summary.is_default)
        self.btn_switch.setEnabled(not summary.active)

        self.session_view.blockSignals(True)
        self.session_view.clear()
        try:
            sessions = list(self._sessions(summary.id) or [])
        except Exception:  # noqa: BLE001
            sessions = []
        for sid, title in sessions:
            item = QListWidgetItem(title or sid)
            item.setData(Qt.ItemDataRole.UserRole, sid)
            item.setToolTip(f"{title}\n{sid}")
            self.session_view.addItem(item)
        self.session_view.blockSignals(False)

        self.device_view.blockSignals(True)
        self.device_view.setRowCount(0)
        try:
            devices = list(self._devices(summary.id) or [])
        except Exception:  # noqa: BLE001
            devices = []
        self.device_view.setRowCount(len(devices))
        for i, d in enumerate(devices):
            addr = (f"{d.get('host')}:{d.get('port')}" if d.get("host") and d.get("port")
                    else d.get("serial_port") or "地址未知")
            cells = (d.get("name") or d.get("key") or "—", addr,
                     "清单" if d.get("source") == "inventory" else "运行记录")
            for col, text in enumerate(cells):
                item = QTableWidgetItem(str(text))
                if col == 0:
                    item.setData(Qt.ItemDataRole.UserRole, d.get("key") or "")
                self.device_view.setItem(i, col, item)
        self.device_view.blockSignals(False)

        self._fill_target_box()
        self._sync_move_buttons()

    def _sync_move_buttons(self) -> None:
        has_session = self.session_view.currentItem() is not None
        has_device = self.device_view.currentRow() >= 0
        has_target = self.target_box.count() > 0
        self.btn_move_session.setEnabled(has_session and has_target)
        self.btn_move_device.setEnabled(has_device and has_target)

    # -------------------------------------------------- 动作
    def _create(self) -> None:
        name, ok = QInputDialog.getText(self, "新建工作区", "工作区名称：")
        if ok and str(name).strip():
            self.create_requested.emit(str(name).strip())

    def _rename(self) -> None:
        summary = self._summary()
        if summary is None or summary.is_default:
            return
        name, ok = QInputDialog.getText(self, "重命名工作区", "新名称：",
                                        text=summary.name)
        if ok and str(name).strip() and str(name).strip() != summary.name:
            self.rename_requested.emit(summary.id, str(name).strip())

    def _delete(self) -> None:
        summary = self._summary()
        if summary is None or summary.is_default:
            return
        detail = (
            f"确定删除工作区「{summary.name}」？\n\n"
            f"• 会话 {summary.session_count} 个：保留，回到默认工作区\n"
            f"• 设备 {summary.device_count} 台：迁入默认工作区（种子清单只读）\n"
            f"• 拓扑快照 {summary.snapshot_count} 个：不删除，只更新归属\n\n"
            "任何一步失败都会回滚，不会留在半迁移状态。")
        if QMessageBox.question(self, "删除工作区", detail,
                                QMessageBox.StandardButton.Yes
                                | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) \
                == QMessageBox.StandardButton.Yes:
            self.delete_requested.emit(summary.id)

    def _switch(self) -> None:
        summary = self._summary()
        if summary is not None:
            self.switch_requested.emit(summary.id)

    def _move_session(self) -> None:
        item = self.session_view.currentItem()
        target = self.target_box.currentData()
        if item is None or not target:
            return
        sid = str(item.data(Qt.ItemDataRole.UserRole) or "")
        if sid:
            self.move_session_requested.emit(sid, str(target))

    def _move_device(self) -> None:
        row = self.device_view.currentRow()
        target = self.target_box.currentData()
        if row < 0 or not target:
            return
        cell = self.device_view.item(row, 0)
        key = str(cell.data(Qt.ItemDataRole.UserRole) or "") if cell else ""
        if key:
            self.move_device_requested.emit(key, self.selected_workspace(), str(target))
