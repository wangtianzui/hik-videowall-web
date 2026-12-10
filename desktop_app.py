#!/usr/bin/env python3
"""
Hikvision VideoWall Native Desktop Controller (PyQt6)

Features:
- Native Qt6 control-room layout (toolbar, signal source tree, QGraphicsView canvas,
  property inspector, scene preset manager, collapsible ISAPI log dock)
- Drag-and-drop HDMI / RTSP signals from source tree onto canvas (open window) or existing window (switch signal)
- Interactive canvas: rubberband draw-to-open, drag-move with edge snapping, 8-handle resize,
  double-click full-wall, right-click context menu, mouse-wheel zoom & pan
- Asynchronous ISAPI calls via QThreadPool so the UI never freezes
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from PyQt6.QtCore import (
    QMimeData,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QCursor,
    QDrag,
    QFont,
    QKeySequence,
    QPainter,
    QPen,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDockWidget,
    QFormLayout,
    QFrame,
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QStatusBar,
    QTabWidget,
    QToolBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from isapi_client import HikVideoWallClient

MIME_SIGNAL = "application/x-hik-signal"

DARK_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #12161f;
    color: #e2e8f0;
}
QWidget {
    color: #e2e8f0;
    font-family: -apple-system, "PingFang SC", "Microsoft YaHei", "Segoe UI", sans-serif;
    font-size: 12px;
}
QMenuBar {
    background-color: #161b26;
    border-bottom: 1px solid #263042;
}
QMenuBar::item:selected, QMenu::item:selected {
    background-color: #2563eb;
    color: #ffffff;
}
QMenu {
    background-color: #1a2130;
    border: 1px solid #334155;
    padding: 4px;
}
QToolBar {
    background-color: #161b26;
    border-bottom: 1px solid #263042;
    spacing: 6px;
    padding: 4px 8px;
}
QDockWidget {
    titlebar-close-icon: none;
    titlebar-normal-icon: none;
    font-weight: 600;
}
QDockWidget::title {
    background-color: #1a2130;
    border-bottom: 1px solid #263042;
    padding: 6px 10px;
    color: #93c5fd;
}
QGroupBox {
    background-color: #171d29;
    border: 1px solid #283347;
    border-radius: 6px;
    margin-top: 10px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
    color: #cbd5e1;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #93c5fd;
}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {
    background-color: #0e131b;
    border: 1px solid #2d3a50;
    border-radius: 4px;
    padding: 4px 6px;
    color: #f1f5f9;
    selection-background-color: #2563eb;
}
QLineEdit:focus, QSpinBox:focus, QComboBox:focus {
    border: 1px solid #3b82f6;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QPushButton {
    background-color: #243044;
    border: 1px solid #334155;
    border-radius: 4px;
    padding: 5px 10px;
    color: #e2e8f0;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #2f3e57;
    border-color: #475569;
}
QPushButton:pressed {
    background-color: #1e293b;
}
QPushButton:disabled {
    background-color: #181f2c;
    color: #64748b;
    border-color: #232d3f;
}
QPushButton[role="primary"] {
    background-color: #2563eb;
    border-color: #3b82f6;
    color: #ffffff;
}
QPushButton[role="primary"]:hover {
    background-color: #1d4ed8;
}
QPushButton[role="danger"] {
    background-color: #7f1d1d;
    border-color: #991b1b;
    color: #fecaca;
}
QPushButton[role="danger"]:hover {
    background-color: #991b1b;
}
QTreeWidget {
    background-color: #0f141d;
    border: 1px solid #253042;
    border-radius: 4px;
    outline: 0;
}
QTreeWidget::item {
    padding: 5px 4px;
    border-radius: 3px;
}
QTreeWidget::item:selected {
    background-color: #1e3a8a;
    color: #ffffff;
}
QTreeWidget::item:hover {
    background-color: #1b2538;
}
QTabWidget::pane {
    border: 1px solid #263042;
    background-color: #141923;
    border-radius: 4px;
}
QTabBar::tab {
    background-color: #1a2130;
    border: 1px solid #263042;
    padding: 6px 14px;
    margin-right: 2px;
    border-top-left-radius: 4px;
    border-top-right-radius: 4px;
    color: #94a3b8;
}
QTabBar::tab:selected {
    background-color: #243044;
    color: #ffffff;
    border-bottom-color: #243044;
}
QStatusBar {
    background-color: #161b26;
    border-top: 1px solid #263042;
    color: #94a3b8;
}
"""


# ---------------------------------------------------------------------------
# Async worker infrastructure
# ---------------------------------------------------------------------------


class WorkerSignals(QObject):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)


class ApiWorker(QRunnable):
    def __init__(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
            try:
                self.signals.finished.emit(result)
            except RuntimeError:
                pass
        except Exception as exc:
            try:
                self.signals.error.emit(str(exc))
            except RuntimeError:
                pass


# ---------------------------------------------------------------------------
# Dialogs
# ---------------------------------------------------------------------------


class AddRtspDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("添加 RTSP 网络流通道")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：大厅全景摄像机")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("rtsp://user:pass@192.168.1.64:554/Streaming/Channels/101")
        form.addRow("通道名称：", self.name_edit)
        form.addRow("RTSP 地址：", self.url_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _validate_and_accept(self) -> None:
        url = self.url_edit.text().strip()
        if not url.startswith("rtsp://"):
            QMessageBox.warning(self, "格式错误", "请输入以 rtsp:// 开头的有效流地址。")
            return
        self.accept()

    def values(self) -> Tuple[str, str]:
        return self.name_edit.text().strip() or "RTSP流", self.url_edit.text().strip()


# ---------------------------------------------------------------------------
# Signal Source Tree (supports drag-and-drop to canvas)
# ---------------------------------------------------------------------------


class SignalTreeWidget(QTreeWidget):
    signal_double_clicked = pyqtSignal(dict)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setDragEnabled(True)
        self.setIndentation(16)
        self.setAnimated(True)
        self.itemDoubleClicked.connect(self._on_double_click)

    def _on_double_click(self, item: QTreeWidgetItem, _col: int) -> None:
        payload = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(payload, dict):
            self.signal_double_clicked.emit(payload)

    def selected_signal(self) -> Optional[Dict[str, Any]]:
        items = self.selectedItems()
        if not items:
            return None
        payload = items[0].data(0, Qt.ItemDataRole.UserRole)
        return payload if isinstance(payload, dict) else None

    def startDrag(self, supported_actions: Qt.DropAction) -> None:
        payload = self.selected_signal()
        if not payload:
            return
        mime = QMimeData()
        mime.setData(MIME_SIGNAL, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


# ---------------------------------------------------------------------------
# QGraphicsScene Items: Output Grid & Interactive Video Window
# ---------------------------------------------------------------------------


class OutputTileItem(QGraphicsRectItem):
    """Non-interactive physical output display tile on the VideoWall."""

    def __init__(self, index: int, out_data: Dict[str, Any]) -> None:
        super().__init__(0, 0, out_data["width"], out_data["height"])
        self.setPos(out_data["x"], out_data["y"])
        self.index = index
        self.out_data = out_data
        self.setZValue(-100)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        r = self.rect()
        # Subtle dark display background
        painter.fillRect(r, QColor("#151c28"))

        # Subtle 2x2 sub-grid dashed lines
        sub_pen = QPen(QColor("#222d40"), 0)
        sub_pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(sub_pen)
        painter.drawLine(QPointF(r.width() / 2, 0), QPointF(r.width() / 2, r.height()))
        painter.drawLine(QPointF(0, r.height() / 2), QPointF(r.width(), r.height() / 2))

        # Physical screen border
        border_pen = QPen(QColor("#334563"), 0)
        border_pen.setWidthF(2.0)
        border_pen.setCosmetic(True)
        painter.setPen(border_pen)
        painter.drawRect(r)

        # Watermark label
        painter.save()
        font = QFont()
        font.setPixelSize(max(36, int(min(r.width(), r.height()) * 0.065)))
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(148, 163, 184, 70))
        label = f"屏 {self.index + 1}"
        painter.drawText(r.adjusted(0, -40, 0, 0), Qt.AlignmentFlag.AlignCenter, label)

        sub_font = QFont()
        sub_font.setPixelSize(max(24, int(min(r.width(), r.height()) * 0.032)))
        painter.setFont(sub_font)
        painter.setPen(QColor(148, 163, 184, 55))
        info = f"OUT {self.out_data.get('outputID', '')} · {int(r.width())}×{int(r.height())}"
        painter.drawText(r.adjusted(0, 80, 0, 0), Qt.AlignmentFlag.AlignCenter, info)
        painter.restore()


class WallWindowItem(QGraphicsObject):
    """Interactive VideoWall window supporting drag-move, 8-handle resize, signal drop, context menu."""

    geometry_committed = pyqtSignal(str, int, int, int, int)  # win_id, x, y, w, h
    signal_dropped = pyqtSignal(str, dict)  # win_id, signal_payload
    double_clicked = pyqtSignal(str)  # win_id
    context_action = pyqtSignal(str, str)  # win_id, action

    HANDLE_NONE = ""
    HANDLES = ("tl", "t", "tr", "r", "br", "b", "bl", "l")

    def __init__(
        self,
        win_data: Dict[str, Any],
        signal_label: str,
        signal_kind: str,
        canvas_view: "VideoWallCanvasView",
    ) -> None:
        super().__init__()
        self.win_data = dict(win_data)
        self.win_id = str(win_data["id"])
        self.signal_label = signal_label
        self.signal_kind = signal_kind  # "hdmi" | "stream" | "none"
        self.canvas_view = canvas_view
        self._rect = QRectF(0, 0, max(64, win_data["width"]), max(64, win_data["height"]))
        self.setPos(win_data["x"], win_data["y"])
        self.setZValue(10 + int(win_data.get("layerIdx", 0)))

        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setAcceptDrops(True)

        self._drag_mode: str = ""  # "move" or handle name
        self._press_scene_pos = QPointF()
        self._orig_pos = QPointF()
        self._orig_rect = QRectF()
        self._drop_hover = False

    def boundingRect(self) -> QRectF:
        pad = self._handle_scene_size()
        return self._rect.adjusted(-pad, -pad, pad, pad)

    def _handle_scene_size(self) -> float:
        scale = max(0.02, self.canvas_view.transform().m11())
        return 10.0 / scale

    def _handle_rects(self) -> Dict[str, QRectF]:
        r = self._rect
        hs = self._handle_scene_size()
        half = hs / 2.0
        cx, cy = r.center().x(), r.center().y()
        return {
            "tl": QRectF(r.left() - half, r.top() - half, hs, hs),
            "t": QRectF(cx - half, r.top() - half, hs, hs),
            "tr": QRectF(r.right() - half, r.top() - half, hs, hs),
            "r": QRectF(r.right() - half, cy - half, hs, hs),
            "br": QRectF(r.right() - half, r.bottom() - half, hs, hs),
            "b": QRectF(cx - half, r.bottom() - half, hs, hs),
            "bl": QRectF(r.left() - half, r.bottom() - half, hs, hs),
            "l": QRectF(r.left() - half, cy - half, hs, hs),
        }

    def _hit_handle(self, pos: QPointF) -> str:
        if not self.isSelected():
            return self.HANDLE_NONE
        for name, hr in self._handle_rects().items():
            if hr.adjusted(-hr.width() * 0.4, -hr.height() * 0.4, hr.width() * 0.4, hr.height() * 0.4).contains(pos):
                return name
        return self.HANDLE_NONE

    def _cursor_for_handle(self, handle: str) -> Qt.CursorShape:
        if handle in ("tl", "br"):
            return Qt.CursorShape.SizeFDiagCursor
        if handle in ("tr", "bl"):
            return Qt.CursorShape.SizeBDiagCursor
        if handle in ("t", "b"):
            return Qt.CursorShape.SizeVerCursor
        if handle in ("l", "r"):
            return Qt.CursorShape.SizeHorCursor
        return Qt.CursorShape.OpenHandCursor

    def paint(self, painter: QPainter, option, widget=None) -> None:
        r = self._rect
        selected = self.isSelected()

        # Color palette by signal type
        if self.signal_kind == "stream":
            fill = QColor(15, 58, 72, 215)
            header_bg = QColor(14, 116, 144, 240)
            border_color = QColor("#22d3ee") if selected else QColor("#0891b2")
        elif self.signal_kind == "hdmi":
            fill = QColor(23, 45, 86, 215)
            header_bg = QColor(29, 78, 216, 240)
            border_color = QColor("#60a5fa") if selected else QColor("#2563eb")
        else:
            fill = QColor(36, 43, 58, 210)
            header_bg = QColor(51, 65, 85, 235)
            border_color = QColor("#94a3b8") if selected else QColor("#475569")

        if self._drop_hover:
            border_color = QColor("#f59e0b")
            fill = QColor(88, 60, 18, 220)

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(r, fill)

        # Header bar proportional to screen scale
        scale = max(0.02, self.canvas_view.transform().m11())
        header_h = min(r.height() * 0.35, 28.0 / scale)
        header_rect = QRectF(r.left(), r.top(), r.width(), header_h)
        painter.fillRect(header_rect, header_bg)

        # Border
        pen = QPen(border_color, 0)
        pen.setWidthF(2.6 if (selected or self._drop_hover) else 1.5)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(r)

        # Header text
        font_header = QFont()
        font_header.setPixelSize(max(12, int(12.0 / scale)))
        font_header.setBold(True)
        painter.setFont(font_header)
        painter.setPen(QColor("#ffffff"))
        mode = self.win_data.get("windowMode", 1)
        layer = self.win_data.get("layerIdx", 0)
        tag = "RTSP" if self.signal_kind == "stream" else ("HDMI" if self.signal_kind == "hdmi" else "空闲")
        title = f"W#{self.win_id}  L{layer} · {mode}分屏 · {tag}"
        pad_x = 8.0 / scale
        painter.drawText(
            header_rect.adjusted(pad_x, 0, -pad_x, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            title,
        )

        # Body signal name & geometry
        body_rect = QRectF(r.left(), r.top() + header_h, r.width(), max(1.0, r.height() - header_h))
        font_main = QFont()
        font_main.setPixelSize(max(16, int(16.0 / scale)))
        font_main.setBold(True)
        painter.setFont(font_main)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(
            body_rect.adjusted(pad_x, 0, -pad_x, -22.0 / scale),
            Qt.AlignmentFlag.AlignCenter,
            self.signal_label or "未绑定信号",
        )

        font_coord = QFont()
        font_coord.setPixelSize(max(11, int(11.0 / scale)))
        painter.setFont(font_coord)
        painter.setPen(QColor("#cbd5e1"))
        gx, gy = int(round(self.pos().x())), int(round(self.pos().y()))
        gw, gh = int(round(r.width())), int(round(r.height()))
        painter.drawText(
            body_rect.adjusted(pad_x, 0, -pad_x, -6.0 / scale),
            Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter,
            f"({gx}, {gy})  {gw} × {gh}",
        )

        # Resize handles when selected
        if selected:
            handle_pen = QPen(QColor("#0f172a"), 0)
            handle_pen.setWidthF(1.2)
            handle_pen.setCosmetic(True)
            painter.setPen(handle_pen)
            painter.setBrush(QBrush(QColor("#f8fafc")))
            for hr in self._handle_rects().values():
                painter.drawRect(hr)

    def hoverMoveEvent(self, event) -> None:
        handle = self._hit_handle(event.pos())
        self.setCursor(QCursor(self._cursor_for_handle(handle)))
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSelected(True)
            handle = self._hit_handle(event.pos())
            self._drag_mode = handle if handle else "move"
            self._press_scene_pos = event.scenePos()
            self._orig_pos = QPointF(self.pos())
            self._orig_rect = QRectF(self._rect)
            if self._drag_mode == "move":
                self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._drag_mode:
            return
        delta = event.scenePos() - self._press_scene_pos
        bounds = self.canvas_view.wall_bounds()

        if self._drag_mode == "move":
            nx = self._orig_pos.x() + delta.x()
            ny = self._orig_pos.y() + delta.y()
            w, h = self._rect.width(), self._rect.height()
            nx = max(0.0, min(bounds.width() - w, nx)) if bounds.width() > w else max(0.0, nx)
            ny = max(0.0, min(bounds.height() - h, ny)) if bounds.height() > h else max(0.0, ny)
            nx, ny = self.canvas_view.snap_position(nx, ny, w, h)
            self.setPos(nx, ny)
            self.update()
        else:
            left = self._orig_pos.x()
            top = self._orig_pos.y()
            right = left + self._orig_rect.width()
            bottom = top + self._orig_rect.height()
            min_size = 128.0

            if "l" in self._drag_mode:
                left = min(right - min_size, max(0.0, left + delta.x()))
                left = self.canvas_view.snap_edge_x(left)
            if "r" in self._drag_mode:
                right = max(left + min_size, min(bounds.width(), right + delta.x()))
                right = self.canvas_view.snap_edge_x(right)
            if "t" in self._drag_mode:
                top = min(bottom - min_size, max(0.0, top + delta.y()))
                top = self.canvas_view.snap_edge_y(top)
            if "b" in self._drag_mode:
                bottom = max(top + min_size, min(bounds.height(), bottom + delta.y()))
                bottom = self.canvas_view.snap_edge_y(bottom)

            self.prepareGeometryChange()
            self.setPos(left, top)
            self._rect = QRectF(0, 0, max(min_size, right - left), max(min_size, bottom - top))
            self.update()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag_mode:
            self._drag_mode = ""
            self.setCursor(QCursor(Qt.CursorShape.OpenHandCursor))
            nx = int(round(self.pos().x()))
            ny = int(round(self.pos().y()))
            nw = int(round(self._rect.width()))
            nh = int(round(self._rect.height()))
            orig_x = int(round(self._orig_pos.x()))
            orig_y = int(round(self._orig_pos.y()))
            orig_w = int(round(self._orig_rect.width()))
            orig_h = int(round(self._orig_rect.height()))
            if (nx, ny, nw, nh) != (orig_x, orig_y, orig_w, orig_h):
                self.geometry_committed.emit(self.win_id, nx, ny, nw, nh)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit(self.win_id)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        self.setSelected(True)
        menu = QMenu()
        act_tile = menu.addAction("铺满当前输出屏")
        act_full = menu.addAction("铺满整面电视墙")
        menu.addSeparator()
        act_top = menu.addAction("窗口置顶")
        act_bottom = menu.addAction("窗口置底")
        act_status = menu.addAction("查询解码状态")
        menu.addSeparator()
        act_close = menu.addAction("关闭窗口")

        chosen = menu.exec(event.screenPos())
        if chosen == act_tile:
            self.context_action.emit(self.win_id, "fit_tile")
        elif chosen == act_full:
            self.context_action.emit(self.win_id, "full_wall")
        elif chosen == act_top:
            self.context_action.emit(self.win_id, "top")
        elif chosen == act_bottom:
            self.context_action.emit(self.win_id, "bottom")
        elif chosen == act_status:
            self.context_action.emit(self.win_id, "status")
        elif chosen == act_close:
            self.context_action.emit(self.win_id, "close")

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME_SIGNAL):
            self._drop_hover = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        self._drop_hover = False
        self.update()

    def dropEvent(self, event) -> None:
        self._drop_hover = False
        self.update()
        if event.mimeData().hasFormat(MIME_SIGNAL):
            try:
                raw = bytes(event.mimeData().data(MIME_SIGNAL)).decode("utf-8")
                payload = json.loads(raw)
                self.signal_dropped.emit(self.win_id, payload)
                event.acceptProposedAction()
                return
            except Exception:
                pass
        event.ignore()


# ---------------------------------------------------------------------------
# Interactive QGraphicsView Canvas
# ---------------------------------------------------------------------------


class VideoWallCanvasView(QGraphicsView):
    window_selected = pyqtSignal(str)
    window_geometry_committed = pyqtSignal(str, int, int, int, int)
    window_signal_dropped = pyqtSignal(str, dict)
    window_double_clicked = pyqtSignal(str)
    window_context_action = pyqtSignal(str, str)
    rubberband_open_requested = pyqtSignal(int, int, int, int)
    canvas_signal_dropped = pyqtSignal(int, int, int, int, dict)
    zoom_changed = pyqtSignal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.FullViewportUpdate)
        self.setBackgroundBrush(QBrush(QColor("#0b0f17")))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setAcceptDrops(True)

        self.snap_enabled = True
        self._outputs: List[Dict[str, Any]] = []
        self._wall_rect = QRectF(0, 0, 7680, 1920)
        self._window_items: Dict[str, WallWindowItem] = {}

        # Rubberband open-window state
        self._drawing = False
        self._draw_start = QPointF()
        self._rubber_item: Optional[QGraphicsRectItem] = None

        # Middle-button pan state
        self._panning = False
        self._pan_start = QPointF()

        self._scene.selectionChanged.connect(self._on_selection_changed)

    def wall_bounds(self) -> QRectF:
        return self._wall_rect

    def outputs(self) -> List[Dict[str, Any]]:
        return self._outputs

    def _snap_threshold(self) -> float:
        scale = max(0.02, self.transform().m11())
        return 14.0 / scale

    def _snap_lines_x(self) -> List[float]:
        xs = {0.0, self._wall_rect.width()}
        for o in self._outputs:
            xs.add(float(o["x"]))
            xs.add(float(o["x"] + o["width"]))
            xs.add(float(o["x"] + o["width"] / 2.0))
        return sorted(xs)

    def _snap_lines_y(self) -> List[float]:
        ys = {0.0, self._wall_rect.height()}
        for o in self._outputs:
            ys.add(float(o["y"]))
            ys.add(float(o["y"] + o["height"]))
            ys.add(float(o["y"] + o["height"] / 2.0))
        return sorted(ys)

    def snap_edge_x(self, x: float) -> float:
        if not self.snap_enabled:
            return x
        th = self._snap_threshold()
        for line in self._snap_lines_x():
            if abs(x - line) <= th:
                return line
        return x

    def snap_edge_y(self, y: float) -> float:
        if not self.snap_enabled:
            return y
        th = self._snap_threshold()
        for line in self._snap_lines_y():
            if abs(y - line) <= th:
                return line
        return y

    def snap_position(self, x: float, y: float, w: float, h: float) -> Tuple[float, float]:
        if not self.snap_enabled:
            return x, y
        th = self._snap_threshold()
        xs = self._snap_lines_x()
        ys = self._snap_lines_y()
        for line in xs:
            if abs(x - line) <= th:
                x = line
                break
            if abs((x + w) - line) <= th:
                x = line - w
                break
        for line in ys:
            if abs(y - line) <= th:
                y = line
                break
            if abs((y + h) - line) <= th:
                y = line - h
                break
        return max(0.0, x), max(0.0, y)

    def output_at_point(self, pt: QPointF) -> Optional[Dict[str, Any]]:
        for o in self._outputs:
            if o["x"] <= pt.x() <= o["x"] + o["width"] and o["y"] <= pt.y() <= o["y"] + o["height"]:
                return o
        return self._outputs[0] if self._outputs else None

    def render_wall(
        self,
        outputs: List[Dict[str, Any]],
        windows: List[Dict[str, Any]],
        input_map: Dict[str, Dict[str, Any]],
        stream_map: Dict[str, Dict[str, Any]],
        keep_selected_id: str = "",
        fit_view: bool = False,
    ) -> None:
        self._scene.blockSignals(True)
        self._scene.clear()
        self._window_items.clear()
        self._rubber_item = None
        self._outputs = list(outputs)

        max_x = max((o["x"] + o["width"] for o in outputs), default=3840)
        max_y = max((o["y"] + o["height"] for o in outputs), default=1080)
        self._wall_rect = QRectF(0, 0, max_x, max_y)
        margin = max(max_x, max_y) * 0.05
        self._scene.setSceneRect(-margin, -margin, max_x + margin * 2, max_y + margin * 2)

        # Draw outer frame
        frame_pen = QPen(QColor("#475569"), 0)
        frame_pen.setWidthF(2.5)
        frame_pen.setCosmetic(True)
        outer = self._scene.addRect(self._wall_rect, frame_pen)
        outer.setZValue(-110)

        for idx, out in enumerate(outputs):
            self._scene.addItem(OutputTileItem(idx, out))

        for win in windows:
            label, kind = self._resolve_window_signal(win, input_map, stream_map)
            item = WallWindowItem(win, label, kind, self)
            item.geometry_committed.connect(self.window_geometry_committed.emit)
            item.signal_dropped.connect(self.window_signal_dropped.emit)
            item.double_clicked.connect(self.window_double_clicked.emit)
            item.context_action.connect(self.window_context_action.emit)
            self._scene.addItem(item)
            self._window_items[item.win_id] = item
            if keep_selected_id and item.win_id == keep_selected_id:
                item.setSelected(True)

        self._scene.blockSignals(False)
        if fit_view:
            self.fit_wall()

    @staticmethod
    def _resolve_window_signal(
        win: Dict[str, Any],
        input_map: Dict[str, Dict[str, Any]],
        stream_map: Dict[str, Dict[str, Any]],
    ) -> Tuple[str, str]:
        subs = win.get("subWindows") or []
        if not subs:
            return "未绑定信号", "none"
        sub = subs[0]
        mode = (sub.get("signalMode") or "").lower()
        if "stream" in mode and sub.get("streamingChannelID"):
            sid = sub["streamingChannelID"]
            st = stream_map.get(sid)
            return (st["name"] if st else f"RTSP #{sid}"), "stream"
        if sub.get("videoInputChannelID"):
            iid = sub["videoInputChannelID"]
            inp = input_map.get(iid)
            return (inp["name"] if inp else f"HDMI #{iid}"), "hdmi"
        return "未绑定信号", "none"

    def fit_wall(self) -> None:
        if self._wall_rect.width() <= 0 or self._wall_rect.height() <= 0:
            return
        pad = max(self._wall_rect.width(), self._wall_rect.height()) * 0.04
        self.fitInView(self._wall_rect.adjusted(-pad, -pad, pad, pad), Qt.AspectRatioMode.KeepAspectRatio)
        self._emit_zoom()

    def zoom_step(self, factor: float) -> None:
        cur = self.transform().m11()
        nxt = cur * factor
        if 0.03 <= nxt <= 3.0:
            self.scale(factor, factor)
            self._emit_zoom()

    def _emit_zoom(self) -> None:
        pct = int(round(self.transform().m11() * 100))
        self.zoom_changed.emit(max(1, pct))

    def _on_selection_changed(self) -> None:
        selected = [it for it in self._scene.selectedItems() if isinstance(it, WallWindowItem)]
        self.window_selected.emit(selected[0].win_id if selected else "")

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta != 0:
            self.zoom_step(1.15 if delta > 0 else 1 / 1.15)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton:
            self._panning = True
            self._pan_start = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            scene_pos = self.mapToScene(event.position().toPoint())
            hit_items = [it for it in self._scene.items(scene_pos) if isinstance(it, WallWindowItem)]
            if not hit_items and self._wall_rect.contains(scene_pos):
                # Start rubberband draw to open a new window
                self._scene.clearSelection()
                self._drawing = True
                sx = self.snap_edge_x(scene_pos.x())
                sy = self.snap_edge_y(scene_pos.y())
                self._draw_start = QPointF(sx, sy)
                pen = QPen(QColor("#38bdf8"), 0)
                pen.setWidthF(2.0)
                pen.setCosmetic(True)
                pen.setStyle(Qt.PenStyle.DashLine)
                self._rubber_item = self._scene.addRect(
                    QRectF(self._draw_start, self._draw_start),
                    pen,
                    QBrush(QColor(56, 189, 248, 45)),
                )
                self._rubber_item.setZValue(999)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._panning:
            delta = event.position() - self._pan_start
            self._pan_start = event.position()
            self.horizontalScrollBar().setValue(int(self.horizontalScrollBar().value() - delta.x()))
            self.verticalScrollBar().setValue(int(self.verticalScrollBar().value() - delta.y()))
            event.accept()
            return

        if self._drawing and self._rubber_item is not None:
            pt = self.mapToScene(event.position().toPoint())
            cx = max(0.0, min(self._wall_rect.width(), self.snap_edge_x(pt.x())))
            cy = max(0.0, min(self._wall_rect.height(), self.snap_edge_y(pt.y())))
            rect = QRectF(self._draw_start, QPointF(cx, cy)).normalized()
            self._rubber_item.setRect(rect)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._panning:
            self._panning = False
            self.setCursor(Qt.CursorShape.ArrowCursor)
            event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton and self._drawing:
            self._drawing = False
            rect = QRectF()
            if self._rubber_item is not None:
                rect = self._rubber_item.rect()
                self._scene.removeItem(self._rubber_item)
                self._rubber_item = None
            if rect.width() >= 120 and rect.height() >= 120:
                self.rubberband_open_requested.emit(
                    int(round(rect.x())),
                    int(round(rect.y())),
                    int(round(rect.width())),
                    int(round(rect.height())),
                )
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME_SIGNAL):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME_SIGNAL):
            event.acceptProposedAction()
            super().dragMoveEvent(event)
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:
        if event.mimeData().hasFormat(MIME_SIGNAL):
            scene_pos = self.mapToScene(event.position().toPoint())
            # Let WallWindowItem handle drop if dropped directly onto an existing window
            hit_wins = [it for it in self._scene.items(scene_pos) if isinstance(it, WallWindowItem)]
            if hit_wins:
                super().dropEvent(event)
                return
            try:
                raw = bytes(event.mimeData().data(MIME_SIGNAL)).decode("utf-8")
                payload = json.loads(raw)
                tile = self.output_at_point(scene_pos)
                if tile and self.snap_enabled:
                    x, y, w, h = tile["x"], tile["y"], tile["width"], tile["height"]
                else:
                    w = min(1920, int(self._wall_rect.width()))
                    h = min(1080, int(self._wall_rect.height()))
                    x = max(0, min(int(self._wall_rect.width() - w), int(scene_pos.x() - w / 2)))
                    y = max(0, min(int(self._wall_rect.height() - h), int(scene_pos.y() - h / 2)))
                self.canvas_signal_dropped.emit(x, y, w, h, payload)
                event.acceptProposedAction()
                return
            except Exception:
                pass
        super().dropEvent(event)


# ---------------------------------------------------------------------------
# Main Application Window
# ---------------------------------------------------------------------------


class HikVideoWallDesktopApp(QMainWindow):
    trace_received = pyqtSignal(dict)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("海康威视拼控桌面中控台 (PyQt6 · ISAPI)")
        self.resize(1460, 880)

        self.thread_pool = QThreadPool.globalInstance()
        self.client = HikVideoWallClient(
            host=os.environ.get("HIK_HOST", "192.0.0.64"),
            port=int(os.environ.get("HIK_PORT", "80")),
            username=os.environ.get("HIK_USER", "admin"),
            password=os.environ.get("HIK_PASS", ""),
            on_trace=self._emit_trace,
        )
        self.trace_received.connect(self._append_trace_log)

        self.current_wall_id: str = os.environ.get("HIK_WALL_ID", "1")
        self.state: Dict[str, Any] = {}
        self.selected_win_id: str = ""
        self._first_fit_done = False
        self._busy = False

        self._build_ui()
        self._build_menus()

        self.auto_sync_timer = QTimer(self)
        self.auto_sync_timer.setInterval(3000)
        self.auto_sync_timer.timeout.connect(self._auto_sync_tick)

        # Auto-connect on launch if password is provided via env
        if self.client.password:
            QTimer.singleShot(200, self.refresh_state)

    def _emit_trace(self, trace: Dict[str, Any]) -> None:
        self.trace_received.emit(trace)

    # --- UI Construction ---

    def _build_ui(self) -> None:
        # Central canvas (must exist before toolbar connects to it)
        self.canvas = VideoWallCanvasView(self)
        self.canvas.window_selected.connect(self._on_window_selected)
        self.canvas.window_geometry_committed.connect(self._on_window_geometry_committed)
        self.canvas.window_signal_dropped.connect(self._on_window_signal_dropped)
        self.canvas.window_double_clicked.connect(self._on_window_double_clicked)
        self.canvas.window_context_action.connect(self._on_window_context_action)
        self.canvas.rubberband_open_requested.connect(self._on_rubberband_open)
        self.canvas.canvas_signal_dropped.connect(self._on_canvas_signal_dropped)
        self.canvas.zoom_changed.connect(lambda pct: self.zoom_label.setText(f"缩放: {pct}%"))
        self.setCentralWidget(self.canvas)

        self._build_toolbar()

        # Left dock: Signal sources
        self._build_signal_dock()
        # Right dock: Inspector & Scenes
        self._build_right_dock()
        # Bottom dock: ISAPI log
        self._build_log_dock()
        # Status bar
        self._build_status_bar()

    def _build_toolbar(self) -> None:
        tb = QToolBar("主工具栏", self)
        tb.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)

        tb.addWidget(QLabel(" 设备 IP: "))
        self.host_edit = QLineEdit(self.client.host)
        self.host_edit.setFixedWidth(120)
        tb.addWidget(self.host_edit)

        tb.addWidget(QLabel(" 端口: "))
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(self.client.port)
        self.port_spin.setFixedWidth(68)
        tb.addWidget(self.port_spin)

        tb.addWidget(QLabel(" 用户: "))
        self.user_edit = QLineEdit(self.client.username)
        self.user_edit.setFixedWidth(72)
        tb.addWidget(self.user_edit)

        tb.addWidget(QLabel(" 密码: "))
        self.pass_edit = QLineEdit(self.client.password)
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("输入设备密码")
        self.pass_edit.setFixedWidth(115)
        self.pass_edit.returnPressed.connect(self.refresh_state)
        tb.addWidget(self.pass_edit)

        self.btn_connect = QPushButton("连接 / 刷新")
        self.btn_connect.setProperty("role", "primary")
        self.btn_connect.clicked.connect(self.refresh_state)
        tb.addWidget(self.btn_connect)

        tb.addSeparator()
        tb.addWidget(QLabel(" 电视墙: "))
        self.wall_combo = QComboBox()
        self.wall_combo.setMinimumWidth(110)
        self.wall_combo.currentIndexChanged.connect(self._on_wall_changed)
        tb.addWidget(self.wall_combo)

        tb.addSeparator()
        self.btn_snap = QPushButton("网格吸附: 开")
        self.btn_snap.setCheckable(True)
        self.btn_snap.setChecked(True)
        self.btn_snap.toggled.connect(self._on_toggle_snap)
        tb.addWidget(self.btn_snap)

        self.btn_autosync = QPushButton("自动同步: 关")
        self.btn_autosync.setCheckable(True)
        self.btn_autosync.setChecked(False)
        self.btn_autosync.toggled.connect(self._on_toggle_autosync)
        tb.addWidget(self.btn_autosync)

        self.btn_fit = QPushButton("自适应视图")
        self.btn_fit.clicked.connect(self.canvas.fit_wall)
        tb.addWidget(self.btn_fit)

        self.btn_clear = QPushButton("一键清屏")
        self.btn_clear.setProperty("role", "danger")
        self.btn_clear.clicked.connect(self._confirm_clear_wall)
        tb.addWidget(self.btn_clear)

    def _build_signal_dock(self) -> None:
        dock = QDockWidget("信号源列表（拖拽上墙 / 双击开窗）", self)
        dock.setAllowedAreas(Qt.DockWidgetArea.LeftDockWidgetArea | Qt.DockWidgetArea.RightDockWidgetArea)
        dock.setMinimumWidth(260)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        hint = QLabel("提示：拖到空白处开窗，拖到已有窗口上切换信号；也可在画布空白处直接拉框开窗。")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        layout.addWidget(hint)

        self.signal_tree = SignalTreeWidget()
        self.signal_tree.signal_double_clicked.connect(self._quick_open_signal)
        layout.addWidget(self.signal_tree, 1)

        btn_row = QHBoxLayout()
        self.btn_add_rtsp = QPushButton("+ 添加 RTSP")
        self.btn_add_rtsp.clicked.connect(self._add_rtsp_dialog)
        self.btn_del_rtsp = QPushButton("删除 RTSP")
        self.btn_del_rtsp.clicked.connect(self._delete_selected_rtsp)
        btn_row.addWidget(self.btn_add_rtsp)
        btn_row.addWidget(self.btn_del_rtsp)
        layout.addLayout(btn_row)

        dock.setWidget(container)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)
        self.signal_dock = dock

    def _build_right_dock(self) -> None:
        dock = QDockWidget("属性检查器与场景预案", self)
        dock.setAllowedAreas(Qt.DockWidgetArea.RightDockWidgetArea | Qt.DockWidgetArea.LeftDockWidgetArea)
        dock.setMinimumWidth(295)

        tabs = QTabWidget()

        # --- Tab 1: Window Inspector ---
        insp_widget = QWidget()
        insp_layout = QVBoxLayout(insp_widget)
        insp_layout.setContentsMargins(8, 8, 8, 8)
        insp_layout.setSpacing(8)

        self.lbl_win_header = QLabel("未选中窗口（点击画布窗口进行编辑）")
        self.lbl_win_header.setStyleSheet("font-weight: 600; color: #93c5fd; padding: 4px 0;")
        insp_layout.addWidget(self.lbl_win_header)

        # Geometry group
        geo_group = QGroupBox("位置与尺寸 (像素坐标)")
        geo_grid = QGridLayout(geo_group)
        self.spin_x = QSpinBox()
        self.spin_y = QSpinBox()
        self.spin_w = QSpinBox()
        self.spin_h = QSpinBox()
        for sp in (self.spin_x, self.spin_y, self.spin_w, self.spin_h):
            sp.setRange(0, 32768)
            sp.setSingleStep(32)
        self.spin_w.setMinimum(64)
        self.spin_h.setMinimum(64)

        geo_grid.addWidget(QLabel("X:"), 0, 0)
        geo_grid.addWidget(self.spin_x, 0, 1)
        geo_grid.addWidget(QLabel("Y:"), 0, 2)
        geo_grid.addWidget(self.spin_y, 0, 3)
        geo_grid.addWidget(QLabel("宽:"), 1, 0)
        geo_grid.addWidget(self.spin_w, 1, 1)
        geo_grid.addWidget(QLabel("高:"), 1, 2)
        geo_grid.addWidget(self.spin_h, 1, 3)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("1 画面", 1)
        self.mode_combo.addItem("4 画面", 4)
        self.mode_combo.addItem("9 画面", 9)
        self.mode_combo.addItem("16 画面", 16)
        geo_grid.addWidget(QLabel("分屏:"), 2, 0)
        geo_grid.addWidget(self.mode_combo, 2, 1, 1, 3)

        geo_btns = QHBoxLayout()
        self.btn_apply_geo = QPushButton("应用坐标与分屏")
        self.btn_apply_geo.setProperty("role", "primary")
        self.btn_apply_geo.clicked.connect(self._apply_inspector_geometry)
        geo_btns.addWidget(self.btn_apply_geo)
        geo_grid.addLayout(geo_btns, 3, 0, 1, 4)

        quick_geo = QHBoxLayout()
        self.btn_fit_tile = QPushButton("铺满单屏")
        self.btn_fit_tile.clicked.connect(lambda: self._on_window_context_action(self.selected_win_id, "fit_tile"))
        self.btn_full_wall = QPushButton("铺满全墙")
        self.btn_full_wall.clicked.connect(lambda: self._on_window_context_action(self.selected_win_id, "full_wall"))
        quick_geo.addWidget(self.btn_fit_tile)
        quick_geo.addWidget(self.btn_full_wall)
        geo_grid.addLayout(quick_geo, 4, 0, 1, 4)

        insp_layout.addWidget(geo_group)

        # Signal binding group
        sig_group = QGroupBox("绑定信号源")
        sig_layout = QVBoxLayout(sig_group)
        self.sig_combo = QComboBox()
        sig_layout.addWidget(self.sig_combo)

        sig_btns = QHBoxLayout()
        self.btn_bind_sig = QPushButton("切换信号")
        self.btn_bind_sig.setProperty("role", "primary")
        self.btn_bind_sig.clicked.connect(self._bind_inspector_signal)
        self.btn_check_status = QPushButton("检测解码状态")
        self.btn_check_status.clicked.connect(
            lambda: self._on_window_context_action(self.selected_win_id, "status")
        )
        sig_btns.addWidget(self.btn_bind_sig)
        sig_btns.addWidget(self.btn_check_status)
        sig_layout.addLayout(sig_btns)

        self.lbl_decode_status = QLabel("解码状态：—")
        self.lbl_decode_status.setWordWrap(True)
        self.lbl_decode_status.setStyleSheet("color: #94a3b8; font-size: 11px;")
        sig_layout.addWidget(self.lbl_decode_status)
        insp_layout.addWidget(sig_group)

        # Layer & close group
        act_group = QGroupBox("图层与窗口操作")
        act_layout = QHBoxLayout(act_group)
        self.btn_top = QPushButton("置顶")
        self.btn_top.clicked.connect(lambda: self._on_window_context_action(self.selected_win_id, "top"))
        self.btn_bottom = QPushButton("置底")
        self.btn_bottom.clicked.connect(lambda: self._on_window_context_action(self.selected_win_id, "bottom"))
        self.btn_close_win = QPushButton("关闭窗口")
        self.btn_close_win.setProperty("role", "danger")
        self.btn_close_win.clicked.connect(lambda: self._on_window_context_action(self.selected_win_id, "close"))
        act_layout.addWidget(self.btn_top)
        act_layout.addWidget(self.btn_bottom)
        act_layout.addWidget(self.btn_close_win)
        insp_layout.addWidget(act_group)

        insp_layout.addStretch(1)
        self._inspector_controls = [
            self.spin_x,
            self.spin_y,
            self.spin_w,
            self.spin_h,
            self.mode_combo,
            self.btn_apply_geo,
            self.btn_fit_tile,
            self.btn_full_wall,
            self.sig_combo,
            self.btn_bind_sig,
            self.btn_check_status,
            self.btn_top,
            self.btn_bottom,
            self.btn_close_win,
        ]
        self._set_inspector_enabled(False)

        # --- Tab 2: Scene Presets ---
        scene_widget = QWidget()
        scene_layout = QVBoxLayout(scene_widget)
        scene_layout.setContentsMargins(8, 8, 8, 8)
        scene_layout.setSpacing(6)

        scene_hint = QLabel("将当前大屏窗口布局保存为设备端场景预案，或一键调用已存预案。")
        scene_hint.setWordWrap(True)
        scene_hint.setStyleSheet("color: #94a3b8; font-size: 11px;")
        scene_layout.addWidget(scene_hint)

        self.scene_rows: Dict[str, QLabel] = {}
        for idx in range(1, 7):
            sid = str(idx)
            card = QFrame()
            card.setStyleSheet("QFrame { background-color: #171d29; border: 1px solid #283347; border-radius: 5px; }")
            row = QHBoxLayout(card)
            row.setContentsMargins(8, 6, 8, 6)
            lbl = QLabel(f"场景 {sid}")
            lbl.setStyleSheet("border: none; font-weight: 600;")
            self.scene_rows[sid] = lbl
            btn_call = QPushButton("调用")
            btn_call.setProperty("role", "primary")
            btn_call.setFixedWidth(54)
            btn_call.clicked.connect(lambda _=False, s=sid: self._activate_scene(s))
            btn_save = QPushButton("保存")
            btn_save.setFixedWidth(54)
            btn_save.clicked.connect(lambda _=False, s=sid: self._save_scene(s))
            row.addWidget(lbl, 1)
            row.addWidget(btn_call)
            row.addWidget(btn_save)
            scene_layout.addWidget(card)

        scene_layout.addStretch(1)

        tabs.addTab(insp_widget, "窗口属性")
        tabs.addTab(scene_widget, "场景预案 (1-6)")
        dock.setWidget(tabs)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        self.right_dock = dock

    def _build_log_dock(self) -> None:
        dock = QDockWidget("ISAPI 通信日志", self)
        dock.setAllowedAreas(Qt.DockWidgetArea.BottomDockWidgetArea)
        dock.setMaximumHeight(220)

        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(6, 4, 6, 6)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.addWidget(QLabel("实时记录所有发往拼控的 HTTP Digest ISAPI 请求"))
        top.addStretch(1)
        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.setFixedHeight(24)
        btn_clear_log.clicked.connect(lambda: self.log_view.clear())
        top.addWidget(btn_clear_log)
        layout.addLayout(top)

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(400)
        font = QFont("Menlo, Consolas, Monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(11)
        self.log_view.setFont(font)
        layout.addWidget(self.log_view)

        dock.setWidget(wrapper)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, dock)
        self.log_dock = dock

    def _build_status_bar(self) -> None:
        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self.status_conn_label = QLabel("● 未连接")
        self.status_conn_label.setStyleSheet("color: #f59e0b; font-weight: 600;")
        self.status_dev_label = QLabel("设备：—")
        self.status_win_label = QLabel("窗口数: 0")
        self.zoom_label = QLabel("缩放: 100%")

        sb.addWidget(self.status_conn_label)
        sb.addWidget(QLabel(" | "))
        sb.addWidget(self.status_dev_label, 1)
        sb.addPermanentWidget(self.status_win_label)
        sb.addPermanentWidget(QLabel("  "))
        sb.addPermanentWidget(self.zoom_label)

    def _build_menus(self) -> None:
        mb = self.menuBar()

        m_file = mb.addMenu("文件")
        act_refresh = QAction("连接 / 刷新状态", self)
        act_refresh.setShortcut(QKeySequence("F5"))
        act_refresh.triggered.connect(self.refresh_state)
        m_file.addAction(act_refresh)

        m_file.addSeparator()
        act_quit = QAction("退出", self)
        act_quit.setShortcut(QKeySequence.StandardKey.Quit)
        act_quit.triggered.connect(self.close)
        m_file.addAction(act_quit)

        m_view = mb.addMenu("视图")
        act_fit = QAction("自适应大屏", self)
        act_fit.setShortcut(QKeySequence("Ctrl+0"))
        act_fit.triggered.connect(self.canvas.fit_wall)
        m_view.addAction(act_fit)

        act_zin = QAction("放大画布", self)
        act_zin.setShortcut(QKeySequence("Ctrl+="))
        act_zin.triggered.connect(lambda: self.canvas.zoom_step(1.2))
        m_view.addAction(act_zin)

        act_zout = QAction("缩小画布", self)
        act_zout.setShortcut(QKeySequence("Ctrl+-"))
        act_zout.triggered.connect(lambda: self.canvas.zoom_step(1 / 1.2))
        m_view.addAction(act_zout)

        m_view.addSeparator()
        m_view.addAction(self.signal_dock.toggleViewAction())
        m_view.addAction(self.right_dock.toggleViewAction())
        m_view.addAction(self.log_dock.toggleViewAction())

    # --- Helpers ---

    def _sync_client_config(self) -> None:
        self.client.update_config(
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            username=self.user_edit.text().strip(),
            password=self.pass_edit.text(),
        )

    def _run_async(
        self,
        fn: Callable[..., Any],
        on_ok: Callable[[Any], None],
        on_err: Optional[Callable[[str], None]] = None,
    ) -> None:
        worker = ApiWorker(fn)
        worker.signals.finished.connect(on_ok)
        worker.signals.error.connect(on_err or self._show_error)
        self.thread_pool.start(worker)

    def _show_error(self, msg: str) -> None:
        self.status_conn_label.setText("● 通信异常")
        self.status_conn_label.setStyleSheet("color: #ef4444; font-weight: 600;")
        self._append_text_log(f"[ERROR] {msg}")
        QMessageBox.warning(self, "操作失败", msg)

    def _append_trace_log(self, trace: Dict[str, Any]) -> None:
        ts = time.strftime("%H:%M:%S")
        mark = "OK" if trace.get("ok") else "ERR"
        line = f"[{ts}] [{mark}] {trace.get('method', '')} {trace.get('path', '')} -> HTTP {trace.get('status', 0)} ({trace.get('ms', 0)}ms)"
        if trace.get("error"):
            line += f" | {trace['error']}"
        self.log_view.appendPlainText(line)

    def _append_text_log(self, text: str) -> None:
        ts = time.strftime("%H:%M:%S")
        self.log_view.appendPlainText(f"[{ts}] {text}")

    def _set_inspector_enabled(self, enabled: bool) -> None:
        for w in self._inspector_controls:
            w.setEnabled(enabled)

    # --- State Refresh ---

    def _auto_sync_tick(self) -> None:
        if not self._busy and self.state:
            self.refresh_state(silent=True)

    def refresh_state(self, silent: bool = False) -> None:
        self._sync_client_config()
        if not self.client.host:
            if not silent:
                QMessageBox.warning(self, "提示", "请先填写设备 IP 地址。")
            return
        self._busy = True
        if not silent:
            self.btn_connect.setEnabled(False)
            self.status_conn_label.setText("● 正在同步...")
            self.status_conn_label.setStyleSheet("color: #38bdf8; font-weight: 600;")

        wall_id = self.current_wall_id

        def _fetch():
            return self.client.fetch_full_state(wall_id)

        def _done(data: Dict[str, Any]) -> None:
            self._busy = False
            self.btn_connect.setEnabled(True)
            self.state = data
            self.current_wall_id = data["wall"]["id"]
            self._apply_state_to_ui()

        def _err(msg: str) -> None:
            self._busy = False
            self.btn_connect.setEnabled(True)
            if silent:
                self.status_conn_label.setText("● 同步中断")
                self.status_conn_label.setStyleSheet("color: #ef4444; font-weight: 600;")
            else:
                self._show_error(msg)

        self._run_async(_fetch, _done, _err)

    def _apply_state_to_ui(self) -> None:
        dev = self.state.get("device", {})
        wall = self.state.get("wall", {})
        walls = self.state.get("walls", [])
        windows = self.state.get("windows", [])
        inputs = self.state.get("inputs", [])
        streams = self.state.get("streams", [])
        scenes = self.state.get("scenes", [])

        # Status bar
        self.status_conn_label.setText(f"● 已连接 ({self.client.host})")
        self.status_conn_label.setStyleSheet("color: #22c55e; font-weight: 600;")
        model = dev.get("model") or "未知型号"
        sn = dev.get("serialNumber") or "—"
        fw = dev.get("firmwareVersion") or ""
        self.status_dev_label.setText(f"型号: {model}  |  序列号: {sn}  |  固件: {fw}")
        self.status_win_label.setText(f"窗口数: {len(windows)}")

        # Wall selector
        self.wall_combo.blockSignals(True)
        self.wall_combo.clear()
        for w in walls:
            self.wall_combo.addItem(f"{w['name']} (ID:{w['id']})", w["id"])
        idx = self.wall_combo.findData(self.current_wall_id)
        if idx >= 0:
            self.wall_combo.setCurrentIndex(idx)
        self.wall_combo.blockSignals(False)

        # Signal tree
        self.signal_tree.clear()
        hdmi_root = QTreeWidgetItem([f"本地 HDMI 输入 ({len(inputs)})"])
        hdmi_root.setFlags(hdmi_root.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        for inp in inputs:
            online = (inp.get("signalStatus") or "").lower() in ("normal", "online", "true") or inp.get("imageWidth", 0) > 0
            dot = "🟢" if online else "⚪"
            res = f" {inp['imageWidth']}×{inp['imageHeight']}@{inp['fps']}Hz" if inp.get("imageWidth") else ""
            item = QTreeWidgetItem([f"{dot} {inp['name']}{res}"])
            item.setToolTip(0, f"ID: {inp['id']}\n类型: {inp.get('portType')}\n板卡: {inp.get('boardID')}-{inp.get('portID')}")
            item.setData(0, Qt.ItemDataRole.UserRole, {"type": "hdmi", "id": inp["id"], "name": inp["name"]})
            hdmi_root.addChild(item)
        self.signal_tree.addTopLevelItem(hdmi_root)
        hdmi_root.setExpanded(True)

        rtsp_root = QTreeWidgetItem([f"RTSP 网络流 ({len(streams)})"])
        rtsp_root.setFlags(rtsp_root.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
        for st in streams:
            item = QTreeWidgetItem([f"📡 {st['name']} (#{st['id']})"])
            item.setToolTip(0, f"通道 ID: {st['id']}\nURL: {st.get('url', '')}")
            item.setData(0, Qt.ItemDataRole.UserRole, {"type": "stream", "id": st["id"], "name": st["name"], "url": st.get("url", "")})
            rtsp_root.addChild(item)
        self.signal_tree.addTopLevelItem(rtsp_root)
        rtsp_root.setExpanded(True)

        # Inspector signal combo
        self.sig_combo.blockSignals(True)
        self.sig_combo.clear()
        for inp in inputs:
            self.sig_combo.addItem(f"[HDMI] {inp['name']} ({inp['id']})", ("hdmi", inp["id"]))
        for st in streams:
            self.sig_combo.addItem(f"[RTSP] {st['name']} ({st['id']})", ("stream", st["id"]))
        self.sig_combo.blockSignals(False)

        # Scene labels
        scene_map = {str(s["id"]): s["name"] for s in scenes}
        for sid, lbl in self.scene_rows.items():
            lbl.setText(f"{sid}. {scene_map.get(sid, f'场景 {sid}')}")

        # Canvas render
        input_map = {inp["id"]: inp for inp in inputs}
        stream_map = {st["id"]: st for st in streams}
        if not any(w["id"] == self.selected_win_id for w in windows):
            self.selected_win_id = ""
        fit_now = not self._first_fit_done and bool(wall.get("outputs"))
        self.canvas.render_wall(
            outputs=wall.get("outputs", []),
            windows=windows,
            input_map=input_map,
            stream_map=stream_map,
            keep_selected_id=self.selected_win_id,
            fit_view=fit_now,
        )
        if fit_now:
            self._first_fit_done = True

        self._refresh_inspector_for_selection()

    # --- Toolbar & Tree Actions ---

    def _on_wall_changed(self, _index: int) -> None:
        wid = self.wall_combo.currentData()
        if wid and str(wid) != self.current_wall_id:
            self.current_wall_id = str(wid)
            self._first_fit_done = False
            self.refresh_state()

    def _on_toggle_snap(self, checked: bool) -> None:
        self.canvas.snap_enabled = checked
        self.btn_snap.setText(f"网格吸附: {'开' if checked else '关'}")

    def _on_toggle_autosync(self, checked: bool) -> None:
        self.btn_autosync.setText(f"自动同步: {'开' if checked else '关'}")
        if checked:
            self.auto_sync_timer.start()
        else:
            self.auto_sync_timer.stop()

    def _confirm_clear_wall(self) -> None:
        if not self.state:
            return
        reply = QMessageBox.question(
            self,
            "确认清屏",
            "确定要关闭当前电视墙上的所有窗口吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._sync_client_config()
        self._run_async(
            lambda: self.client.clear_windows(self.current_wall_id),
            lambda _n: self.refresh_state(),
        )

    def _add_rtsp_dialog(self) -> None:
        dlg = AddRtspDialog(self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        name, url = dlg.values()
        self._sync_client_config()
        self._run_async(
            lambda: self.client.register_rtsp_channel(name, url),
            lambda _cid: self.refresh_state(),
        )

    def _delete_selected_rtsp(self) -> None:
        sig = self.signal_tree.selected_signal()
        if not sig or sig.get("type") != "stream":
            QMessageBox.information(self, "提示", "请先在左侧列表中选中一条 RTSP 网络流。")
            return
        reply = QMessageBox.question(
            self,
            "删除 RTSP 通道",
            f"确定删除 RTSP 通道「{sig['name']}」(ID: {sig['id']}) 吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._sync_client_config()
        self._run_async(
            lambda: self.client.delete_rtsp_channel(sig["id"]),
            lambda _: self.refresh_state(),
        )

    def _quick_open_signal(self, payload: Dict[str, Any]) -> None:
        """Double-click a signal source to open a window on the first available output tile."""
        outputs = self.canvas.outputs()
        if outputs:
            existing_pos = {(w["x"], w["y"]) for w in self.state.get("windows", [])}
            target = next((o for o in outputs if (o["x"], o["y"]) not in existing_pos), outputs[0])
            x, y, w, h = target["x"], target["y"], target["width"], target["height"]
        else:
            x, y, w, h = 0, 0, 1920, 1080
        self._open_window(x, y, w, h, payload.get("type", "hdmi"), payload.get("id", ""))

    # --- Canvas Callbacks ---

    def _on_window_selected(self, win_id: str) -> None:
        self.selected_win_id = win_id
        self.lbl_decode_status.setText("解码状态：—")
        self._refresh_inspector_for_selection()

    def _find_window(self, win_id: str) -> Optional[Dict[str, Any]]:
        for w in self.state.get("windows", []):
            if str(w["id"]) == str(win_id):
                return w
        return None

    def _refresh_inspector_for_selection(self) -> None:
        win = self._find_window(self.selected_win_id) if self.selected_win_id else None
        if not win:
            self.lbl_win_header.setText("未选中窗口（点击画布窗口进行编辑）")
            self._set_inspector_enabled(False)
            return

        self._set_inspector_enabled(True)
        self.lbl_win_header.setText(f"当前窗口：W#{win['id']}（图层 L{win.get('layerIdx', 0)}）")
        self.spin_x.setValue(int(win["x"]))
        self.spin_y.setValue(int(win["y"]))
        self.spin_w.setValue(int(win["width"]))
        self.spin_h.setValue(int(win["height"]))

        mode_idx = self.mode_combo.findData(int(win.get("windowMode", 1)))
        if mode_idx >= 0:
            self.mode_combo.setCurrentIndex(mode_idx)

        subs = win.get("subWindows") or []
        if subs:
            sub = subs[0]
            mode = (sub.get("signalMode") or "").lower()
            target_key = (
                ("stream", sub.get("streamingChannelID"))
                if "stream" in mode
                else ("hdmi", sub.get("videoInputChannelID"))
            )
            sig_idx = self.sig_combo.findData(target_key)
            if sig_idx >= 0:
                self.sig_combo.setCurrentIndex(sig_idx)

    def _open_window(self, x: int, y: int, w: int, h: int, sig_type: str = "hdmi", sig_id: str = "") -> None:
        self._sync_client_config()

        def _do():
            return self.client.open_window(
                self.current_wall_id, x, y, w, h, window_mode=1, signal_type=sig_type, signal_id=sig_id
            )

        def _done(win_id: str) -> None:
            if win_id:
                self.selected_win_id = win_id
            self.refresh_state()

        self._run_async(_do, _done)

    def _on_rubberband_open(self, x: int, y: int, w: int, h: int) -> None:
        sel = self.signal_tree.selected_signal()
        sig_type = sel["type"] if sel else "hdmi"
        sig_id = sel["id"] if sel else ""
        self._open_window(x, y, w, h, sig_type, sig_id)

    def _on_canvas_signal_dropped(self, x: int, y: int, w: int, h: int, payload: Dict[str, Any]) -> None:
        self._open_window(x, y, w, h, payload.get("type", "hdmi"), payload.get("id", ""))

    def _on_window_geometry_committed(self, win_id: str, x: int, y: int, w: int, h: int) -> None:
        win = self._find_window(win_id)
        mode = int(win.get("windowMode", 1)) if win else 1
        self._sync_client_config()
        self._run_async(
            lambda: self.client.update_window(self.current_wall_id, win_id, x, y, w, h, mode),
            lambda _: self.refresh_state(),
        )

    def _on_window_signal_dropped(self, win_id: str, payload: Dict[str, Any]) -> None:
        self._sync_client_config()
        self._run_async(
            lambda: self.client.bind_signal(
                self.current_wall_id, win_id, payload.get("type", "hdmi"), payload.get("id", "")
            ),
            lambda _: self.refresh_state(),
        )

    def _on_window_double_clicked(self, win_id: str) -> None:
        self._on_window_context_action(win_id, "full_wall")

    def _on_window_context_action(self, win_id: str, action: str) -> None:
        if not win_id:
            return
        win = self._find_window(win_id)
        if not win:
            return
        self._sync_client_config()

        if action == "full_wall":
            b = self.canvas.wall_bounds()
            self._on_window_geometry_committed(win_id, 0, 0, int(b.width()), int(b.height()))
        elif action == "fit_tile":
            center = QPointF(win["x"] + win["width"] / 2, win["y"] + win["height"] / 2)
            tile = self.canvas.output_at_point(center)
            if tile:
                self._on_window_geometry_committed(win_id, tile["x"], tile["y"], tile["width"], tile["height"])
        elif action in ("top", "bottom"):
            self._run_async(
                lambda: self.client.set_window_zorder(self.current_wall_id, win_id, action),
                lambda _: self.refresh_state(),
            )
        elif action == "close":
            self._run_async(
                lambda: self.client.delete_window(self.current_wall_id, win_id),
                lambda _: self.refresh_state(),
            )
        elif action == "status":
            def _done_status(st: Dict[str, Any]) -> None:
                if not st:
                    self.lbl_decode_status.setText("解码状态：未返回状态信息")
                    return
                txt = (
                    f"链接:{'是' if st.get('isLinked') else '否'} | "
                    f"解码启用:{'是' if st.get('isDecodingEnabled') else '否'} | "
                    f"解码中:{'是' if st.get('isDecoding') else '否'} | "
                    f"{st.get('imageWidth', 0)}×{st.get('imageHeight', 0)}@{st.get('videoFPS', 0)}fps"
                )
                self.lbl_decode_status.setText(f"解码状态：{txt}")

            self._run_async(
                lambda: self.client.get_window_status(self.current_wall_id, win_id),
                _done_status,
            )

    # --- Inspector Actions ---

    def _apply_inspector_geometry(self) -> None:
        if not self.selected_win_id:
            return
        x, y = self.spin_x.value(), self.spin_y.value()
        w, h = self.spin_w.value(), self.spin_h.value()
        mode = int(self.mode_combo.currentData() or 1)
        self._sync_client_config()
        self._run_async(
            lambda: self.client.update_window(self.current_wall_id, self.selected_win_id, x, y, w, h, mode),
            lambda _: self.refresh_state(),
        )

    def _bind_inspector_signal(self) -> None:
        if not self.selected_win_id:
            return
        data = self.sig_combo.currentData()
        if not data:
            return
        sig_type, sig_id = data
        self._sync_client_config()
        self._run_async(
            lambda: self.client.bind_signal(self.current_wall_id, self.selected_win_id, sig_type, sig_id),
            lambda _: self.refresh_state(),
        )

    # --- Scene Actions ---

    def _save_scene(self, scene_id: str) -> None:
        default_name = self.scene_rows[scene_id].text().split(". ", 1)[-1]
        name, ok = QInputDialog.getText(self, f"保存场景 {scene_id}", "请输入场景名称：", text=default_name)
        if not ok:
            return
        self._sync_client_config()
        self._run_async(
            lambda: self.client.save_scene(self.current_wall_id, scene_id, name.strip() or f"场景{scene_id}"),
            lambda _: self.refresh_state(),
        )

    def _activate_scene(self, scene_id: str) -> None:
        self._sync_client_config()
        self._run_async(
            lambda: self.client.activate_scene(self.current_wall_id, scene_id),
            lambda _: self.refresh_state(),
        )


    def closeEvent(self, event) -> None:
        self.auto_sync_timer.stop()
        self.client.on_trace = None
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("HikVideoWallDesktop")
    app.setStyleSheet(DARK_STYLESHEET)

    window = HikVideoWallDesktopApp()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
