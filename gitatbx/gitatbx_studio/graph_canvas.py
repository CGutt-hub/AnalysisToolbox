from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional

from PyQt5.QtCore import QPoint, QPointF, QRectF, Qt
from PyQt5.QtGui import (
    QBrush,
    QColor,
    QFont,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
    QWheelEvent,
)
from PyQt5.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsSceneHoverEvent,
    QGraphicsTextItem,
    QGraphicsView,
    QLabel,
    QStyleOptionGraphicsItem,
    QVBoxLayout,
    QWidget,
)

from studio_models import PipelineNodeData


def _format_node_accessible_summary(node: PipelineNodeData) -> str:
    params_text = (
        ", ".join(f"params.{k}" for k in node.bound_params)
        if node.bound_params
        else "none"
    )
    issue_text = f" {len(node.issues)} consistency issue(s)." if node.issues else ""
    return (
        f"{node.alias}, {node.node_kind} ({node.level}), process {node.process}, "
        f"{len(node.bound_params)} parameters ({params_text}), "
        f"{len(node.input_files)} input files, {len(node.matched_files)} output files.{issue_text}"
    )


class NodeHoverCard(QFrame):
    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("NodeHoverCard")
        self.setAccessibleName("Node Details Card")
        self.setAccessibleDescription(
            "Displays summary details for the hovered or focused pipeline node."
        )
        self.setWindowFlags(
            Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint  # type: ignore[arg-type]
        )
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setStyleSheet(
            """
            QFrame#NodeHoverCard {
                background-color: #161616;
                border: 2px solid #ddb52f;
                border-radius: 6px;
                padding: 8px;
            }
            QLabel {
                background: transparent;
                border: none;
                padding: 0px;
            }
            """
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(4)

        self.title_lbl = QLabel("")
        self.title_lbl.setStyleSheet(
            "color: #ffdf6b; font-weight: 700; font-size: 12px;"
        )
        layout.addWidget(self.title_lbl)

        self.detail_lbl = QLabel("")
        self.detail_lbl.setStyleSheet("color: #f0f0f0; font-size: 11px;")
        layout.addWidget(self.detail_lbl)

        self.call_lbl = QLabel("")
        self.call_lbl.setStyleSheet("color: #cfcfcf; font-size: 10px;")
        self.call_lbl.setWordWrap(True)
        self.call_lbl.setMaximumWidth(380)
        layout.addWidget(self.call_lbl)

        self.issue_lbl = QLabel("")
        self.issue_lbl.setStyleSheet("color: #ff6b6b; font-size: 10px; font-weight: 600;")
        self.issue_lbl.setWordWrap(True)
        self.issue_lbl.setMaximumWidth(380)
        layout.addWidget(self.issue_lbl)

    def show_for_node(self, node: PipelineNodeData, global_pos: QPointF) -> None:
        has_err = any(i.severity == "error" for i in node.issues)
        border_col = "#ff4d4d" if has_err else "#ddb52f"
        self.setStyleSheet(
            f"""
            QFrame#NodeHoverCard {{
                background-color: #161616;
                border: 2px solid {border_col};
                border-radius: 6px;
                padding: 8px;
            }}
            QLabel {{
                background: transparent;
                border: none;
                padding: 0px;
            }}
            """
        )
        self.title_lbl.setText(f"{node.alias}  [{node.node_kind} / {node.level}]")
        self.detail_lbl.setText(
            f"process : {node.process}\n"
            f"params  : {len(node.bound_params)}   |   "
            f"in: {len(node.input_files)}   |   "
            f"out: {len(node.matched_files)}"
        )
        params_summary = ", ".join(f"params.{k}" for k in node.bound_params)
        if not params_summary:
            params_summary = "(none)"
        elif len(params_summary) > 140:
            params_summary = f"{params_summary[:137]}..."
        self.call_lbl.setText(f"params: {params_summary}")

        if node.issues:
            bullets = "\n".join(f"• {i.message}" for i in node.issues[:3])
            self.issue_lbl.setText(bullets)
            self.issue_lbl.setVisible(True)
        else:
            self.issue_lbl.setText("")
            self.issue_lbl.setVisible(False)

        self.setAccessibleDescription(_format_node_accessible_summary(node))
        self.adjustSize()

        target_x = int(global_pos.x()) + 16
        target_y = int(global_pos.y()) + 14

        screen = QApplication.screenAt(QPoint(int(global_pos.x()), int(global_pos.y())))
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            w = max(1, self.width())
            h = max(1, self.height())
            if target_x + w > avail.right():
                target_x = max(avail.left() + 4, int(global_pos.x()) - w - 12)
            if target_y + h > avail.bottom():
                target_y = max(avail.top() + 4, int(global_pos.y()) - h - 12)
            target_x = max(avail.left() + 4, min(target_x, avail.right() - w))
            target_y = max(avail.top() + 4, min(target_y, avail.bottom() - h))

        self.move(target_x, target_y)
        self.show()


class LightPulseItem(QGraphicsEllipseItem):
    RADIUS: float = 4.0

    def __init__(
        self,
        trace_path: QPainterPath,
        phase_offset: float,
        parent: Optional[QGraphicsItem] = None,
    ) -> None:
        halo_r = self.RADIUS * 2.8
        super().__init__(-halo_r, -halo_r, halo_r * 2.0, halo_r * 2.0, parent)
        self.trace_path = trace_path
        self.progress = phase_offset % 1.0
        self.setZValue(0.5)
        self.setPen(QPen(Qt.PenStyle.NoPen))
        self.setBrush(QBrush(Qt.GlobalColor.transparent))
        self.advance_pulse(0.0)

    def set_trace_path(self, trace_path: QPainterPath) -> None:
        self.trace_path = trace_path
        has_length = trace_path.length() > 1.0
        self.setVisible(has_length)
        if has_length:
            self.advance_pulse(0.0)

    def advance_pulse(self, delta: float) -> None:
        if self.trace_path.length() <= 1.0:
            return
        self.progress = (self.progress + delta) % 1.0
        self.setPos(self.trace_path.pointAtPercent(self.progress))

    def paint(
        self,
        painter: Optional[QPainter],
        option: Optional[QStyleOptionGraphicsItem],
        widget: Optional[QWidget] = None,
    ) -> None:
        del option, widget
        if painter is None or self.trace_path.length() <= 1.0:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        halo_r = self.RADIUS * 2.6
        grad = QRadialGradient(0.0, 0.0, halo_r)
        grad.setColorAt(0.0, QColor(221, 181, 47, 220))
        grad.setColorAt(0.45, QColor(201, 162, 39, 95))
        grad.setColorAt(1.0, QColor(201, 162, 39, 0))
        painter.setBrush(QBrush(grad))
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.drawEllipse(QPointF(0.0, 0.0), halo_r, halo_r)

        painter.setBrush(QBrush(QColor("#fff3bf")))
        painter.drawEllipse(QPointF(0.0, 0.0), self.RADIUS * 0.65, self.RADIUS * 0.65)


class TraceEdgeItem(QGraphicsPathItem):
    def __init__(
        self,
        src: "GlowingNodePoint",
        dst: "GlowingNodePoint",
        phase_base: float = 0.0,
    ) -> None:
        super().__init__()
        self.src = src
        self.dst = dst
        self.setZValue(-1)
        pen = QPen(QColor(221, 181, 47, 155), 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        self.setPen(pen)
        self.pulses: List[LightPulseItem] = [
            LightPulseItem(QPainterPath(), phase_base, parent=self),
            LightPulseItem(QPainterPath(), phase_base + 0.5, parent=self),
        ]
        self.refresh_geometry()

    def refresh_geometry(self) -> None:
        p1 = self.src.scenePos()
        p2 = self.dst.scenePos()
        path = QPainterPath(p1)
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        ctrl_dx = max(55.0, abs(dx) * 0.45)
        path.cubicTo(
            QPointF(p1.x() + ctrl_dx, p1.y() + dy * 0.12),
            QPointF(p2.x() - ctrl_dx, p2.y() - dy * 0.12),
            p2,
        )
        self.setPath(path)
        for pulse in self.pulses:
            pulse.set_trace_path(path)

    def step_pulses(self, delta: float) -> None:
        for pulse in self.pulses:
            pulse.advance_pulse(delta)


class GlowingNodePoint(QGraphicsEllipseItem):
    BASE_RADIUS: float = 11.0
    GLOW_RADIUS: float = 26.0
    LEVEL_GLOW: Dict[str, QColor] = {
        "DISCOVERY": QColor("#ddb52f"),
        "MODULE": QColor("#e5be38"),
        "CHANNEL_L1": QColor("#ddb52f"),
        "CHANNEL_L2": QColor("#f0be59"),
        "CONCAT": QColor("#f7d154"),
        "JOIN": QColor("#eab23e"),
        "SPLIT": QColor("#dfa532"),
        "FINALIZE": QColor("#fae07d"),
    }

    def __init__(
        self,
        node_data: PipelineNodeData,
        on_click: Callable[[str], None],
        on_hover_enter: Callable[[PipelineNodeData, QPointF], None],
        on_hover_leave: Callable[[], None],
        on_context_menu: Callable[[str, QPointF], None],
    ) -> None:
        r = self.GLOW_RADIUS
        super().__init__(-r, -r, r * 2.0, r * 2.0)
        self.node_data = node_data
        self.on_click = on_click
        self.on_hover_enter = on_hover_enter
        self.on_hover_leave = on_hover_leave
        self.on_context_menu = on_context_menu
        self.edges: List[TraceEdgeItem] = []
        self.hovered = False
        self.focused = False
        self.pulse_phase = 0.0

        self.setZValue(2)
        self.setAcceptHoverEvents(True)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsFocusable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges  # type: ignore[arg-type]
        )
        self.setPen(QPen(Qt.PenStyle.NoPen))
        self.setBrush(QBrush(Qt.GlobalColor.transparent))

        self.label_item = QGraphicsTextItem(node_data.alias, self)
        self.label_item.setDefaultTextColor(self._default_label_color())
        label_font = QFont("JetBrains Mono", 9, QFont.Weight.Bold)
        self.label_item.setFont(label_font)
        label_w = self.label_item.boundingRect().width()
        self.label_item.setPos(-label_w / 2.0, self.BASE_RADIUS + 5.0)
        self.setPos(node_data.pos[0], node_data.pos[1])
        self.refresh_accessibility_metadata()

    def _has_error(self) -> bool:
        return any(i.severity == "error" for i in self.node_data.issues)

    def _has_issue(self) -> bool:
        return bool(self.node_data.issues)

    def _default_label_color(self) -> QColor:
        if self._has_error():
            return QColor("#ff6b6b")
        if self._has_issue():
            return QColor("#ff9f68")
        return QColor("#f2f2f2")

    def refresh_accessibility_metadata(self) -> None:
        self.label_item.setDefaultTextColor(
            QColor("#ffdf6b")
            if (self.isSelected() or self.focused or self.hovered)
            else self._default_label_color()
        )
        issue_note = ""
        if self.node_data.issues:
            issue_note = "\nIssues:\n" + "\n".join(f"• {i.message}" for i in self.node_data.issues[:5])
        summary = _format_node_accessible_summary(self.node_data)
        self.setToolTip(
            f"{self.node_data.alias} [{self.node_data.node_kind} / {self.node_data.level}]\n"
            f"Process: {self.node_data.process}\n"
            f"Params: {len(self.node_data.bound_params)} | "
            f"In: {len(self.node_data.input_files)} | "
            f"Out: {len(self.node_data.matched_files)}{issue_note}"
        )
        self.label_item.setToolTip(summary)

    def _current_screen_anchor(self) -> QPointF:
        sc = self.scene()
        if sc is not None and sc.views():
            vp = sc.views()[0].viewport()
            if vp is not None:
                mapped = sc.views()[0].mapFromScene(self.scenePos())
                return QPointF(vp.mapToGlobal(mapped))
        return QPointF(0.0, 0.0)

    def contextMenuEvent(self, event: object) -> None:
        screen_pos = getattr(event, "screenPos", lambda: None)()
        pos_pt = (
            QPointF(screen_pos)
            if screen_pos is not None
            else self._current_screen_anchor()
        )
        self.on_context_menu(self.node_data.node_id, pos_pt)

    def keyPressEvent(self, event: Optional[QKeyEvent]) -> None:
        if event is None:
            return
        key = event.key()
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.setSelected(True)
            self.on_click(self.node_data.node_id)
            event.accept()
            return
        if key == Qt.Key.Key_Menu:
            self.on_context_menu(self.node_data.node_id, self._current_screen_anchor())
            event.accept()
            return
        super().keyPressEvent(event)

    def boundingRect(self) -> QRectF:
        pad = self.GLOW_RADIUS * 1.45
        label_rect = self.label_item.boundingRect().translated(self.label_item.pos())
        return QRectF(-pad, -pad, pad * 2.0, pad * 2.0).united(
            label_rect.adjusted(-6.0, -4.0, 6.0, 6.0)
        )

    def tick_glow(self, dt_seconds: float) -> None:
        self.pulse_phase = (self.pulse_phase + dt_seconds * 2.4) % (2.0 * math.pi)
        self.update(self.boundingRect())

    def paint(
        self,
        painter: Optional[QPainter],
        option: Optional[QStyleOptionGraphicsItem],
        widget: Optional[QWidget] = None,
    ) -> None:
        del option, widget
        if painter is None:
            return
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        has_err = self._has_error()
        glow_color = (
            QColor("#ff4444")
            if has_err
            else self.LEVEL_GLOW.get(self.node_data.node_kind, QColor("#ddb52f"))
        )
        highlighted = self.hovered or self.isSelected() or self.focused
        scale = (
            (0.88 + 0.12 * math.sin(self.pulse_phase))
            * (1.2 if self.hovered else 1.0)
            * (1.18 if (self.isSelected() or self.focused) else 1.0)
        )
        outer_r = min(self.GLOW_RADIUS * 1.3, self.GLOW_RADIUS * scale)
        grad = QRadialGradient(0.0, 0.0, outer_r)
        r_c, g_c, b_c = glow_color.red(), glow_color.green(), glow_color.blue()
        grad.setColorAt(0.0, QColor(r_c, g_c, b_c, 220))
        grad.setColorAt(0.45, QColor(r_c, g_c, b_c, 95))
        grad.setColorAt(1.0, QColor(r_c, g_c, b_c, 0))

        painter.setBrush(QBrush(grad))
        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.drawEllipse(QPointF(0.0, 0.0), outer_r, outer_r)

        if self._has_issue():
            alert_r = self.BASE_RADIUS + 4.5
            alert_pen = QPen(
                QColor("#ff4444") if has_err else QColor("#ff9f43"),
                2.0,
                Qt.PenStyle.SolidLine if has_err else Qt.PenStyle.DashLine,
            )
            painter.setPen(alert_pen)
            painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))
            painter.drawEllipse(QPointF(0.0, 0.0), alert_r, alert_r)

        if self.focused:
            focus_r = self.BASE_RADIUS + 7.5
            focus_pen = QPen(QColor("#ffffff"), 2.0, Qt.PenStyle.DashLine)
            painter.setPen(focus_pen)
            painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))
            painter.drawEllipse(QPointF(0.0, 0.0), focus_r, focus_r)

        core_r = self.BASE_RADIUS * (1.15 if highlighted else 1.0)
        painter.setPen(
            QPen(
                QColor("#fff3bf") if highlighted else glow_color,
                2.2 if (self.isSelected() or self.focused) else 1.4,
            )
        )
        painter.setBrush(QBrush(QColor("#161616")))
        painter.drawEllipse(QPointF(0.0, 0.0), core_r, core_r)

        painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.setBrush(QBrush(glow_color))
        painter.drawEllipse(QPointF(0.0, 0.0), core_r * 0.45, core_r * 0.45)

    def hoverEnterEvent(self, event: Optional[QGraphicsSceneHoverEvent]) -> None:
        self.hovered = True
        self.label_item.setDefaultTextColor(QColor("#ffdf6b"))
        self.update(self.boundingRect())
        if event is not None:
            self.on_hover_enter(self.node_data, QPointF(event.screenPos()))
        super().hoverEnterEvent(event)

    def hoverMoveEvent(self, event: Optional[QGraphicsSceneHoverEvent]) -> None:
        if event is not None:
            self.on_hover_enter(self.node_data, QPointF(event.screenPos()))
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event: Optional[QGraphicsSceneHoverEvent]) -> None:
        self.hovered = False
        self.label_item.setDefaultTextColor(
            QColor("#ffdf6b") if (self.isSelected() or self.focused) else self._default_label_color()
        )
        self.update(self.boundingRect())
        self.on_hover_leave()
        super().hoverLeaveEvent(event)

    def focusInEvent(self, event: object) -> None:
        self.focused = True
        self.label_item.setDefaultTextColor(QColor("#ffdf6b"))
        self.update(self.boundingRect())
        self.on_hover_enter(self.node_data, self._current_screen_anchor())
        super().focusInEvent(event)  # type: ignore[arg-type]

    def focusOutEvent(self, event: object) -> None:
        self.focused = False
        self.label_item.setDefaultTextColor(
            QColor("#ffdf6b") if self.isSelected() else self._default_label_color()
        )
        self.update(self.boundingRect())
        self.on_hover_leave()
        super().focusOutEvent(event)  # type: ignore[arg-type]

    def itemChange(
        self, change: QGraphicsItem.GraphicsItemChange, value: object
    ) -> object:
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged and isinstance(
            value, QPointF
        ):
            self.node_data.pos = (float(value.x()), float(value.y()))
            self.refresh_accessibility_metadata()
            for edge in self.edges:
                edge.refresh_geometry()
        elif change == QGraphicsItem.GraphicsItemChange.ItemSelectedHasChanged:
            is_sel = bool(value)
            self.label_item.setDefaultTextColor(
                QColor("#ffdf6b")
                if (is_sel or self.focused or self.hovered)
                else self._default_label_color()
            )
            if is_sel:
                self.on_click(self.node_data.node_id)
        return super().itemChange(change, value)


class GraphCanvasView(QGraphicsView):
    def __init__(
        self,
        scene: QGraphicsScene,
        on_canvas_context_menu: Callable[[QPointF], None],
    ) -> None:
        super().__init__(scene)
        self.on_canvas_context_menu = on_canvas_context_menu
        self.setAccessibleName("Pipeline Graph Canvas")
        self.setAccessibleDescription(
            "Interactive Nextflow pipeline graph. Drag to pan, scroll or use +/-/0 to zoom, "
            "click or use Enter/Space on a node to inspect it, or use the context menu / Menu key to add nodes."
        )
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setBackgroundBrush(QBrush(QColor("#0f0f0f")))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)

    def wheelEvent(self, event: Optional[QWheelEvent]) -> None:
        if event is None:
            return
        factor = 1.15 if event.angleDelta().y() > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def keyPressEvent(self, event: Optional[QKeyEvent]) -> None:
        if event is None:
            return
        key = event.key()
        pan_step = 40
        sb_h = self.horizontalScrollBar()
        sb_v = self.verticalScrollBar()

        if key == Qt.Key.Key_Left and sb_h is not None:
            sb_h.setValue(sb_h.value() - pan_step)
            event.accept()
            return
        if key == Qt.Key.Key_Right and sb_h is not None:
            sb_h.setValue(sb_h.value() + pan_step)
            event.accept()
            return
        if key == Qt.Key.Key_Up and sb_v is not None:
            sb_v.setValue(sb_v.value() - pan_step)
            event.accept()
            return
        if key == Qt.Key.Key_Down and sb_v is not None:
            sb_v.setValue(sb_v.value() + pan_step)
            event.accept()
            return
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.scale(1.15, 1.15)
            event.accept()
            return
        if key == Qt.Key.Key_Minus:
            self.scale(1.0 / 1.15, 1.0 / 1.15)
            event.accept()
            return
        if key == Qt.Key.Key_0:
            self.resetTransform()
            event.accept()
            return
        if key == Qt.Key.Key_Menu:
            vp = self.viewport()
            anchor = QPointF(vp.mapToGlobal(vp.rect().center())) if vp is not None else QPointF(0.0, 0.0)
            self.on_canvas_context_menu(anchor)
            event.accept()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event: object) -> None:
        pos = getattr(event, "pos", lambda: None)()
        global_pos = getattr(event, "globalPos", lambda: QPointF())()
        if pos is not None and self.itemAt(pos) is None:
            self.on_canvas_context_menu(QPointF(global_pos))