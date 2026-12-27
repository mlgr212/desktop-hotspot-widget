"""Apple 控制中心风格桌面面板（严格 296×296 px，无首页 TabBar / 框套框）。"""

from __future__ import annotations

import ctypes
import math
import sys
from typing import Callable, Literal

from PyQt5 import QtCore, QtGui, QtWidgets

from hotspot import HotspotClient

FONT_FAMILY = "Microsoft YaHei UI"
PANEL_CARD_WIDTH = 296
PANEL_CARD_HEIGHT = 296
PANEL_MARGIN = 12


def _make_font(px: int, bold: bool = False, weight: int | None = None) -> QtGui.QFont:
    f = QtGui.QFont(FONT_FAMILY)
    f.setPixelSize(px)
    if weight is not None:
        f.setWeight(weight)
    else:
        f.setBold(bold)
    return f


def _force_foreground(widget: QtWidgets.QWidget) -> None:
    """在 Windows 后台托盘进程中可靠地将弹窗切换为前台焦点。"""
    widget.activateWindow()
    if sys.platform == "win32":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user32.SetForegroundWindow.restype = ctypes.c_bool
            user32.SetForegroundWindow(int(widget.winId()))
        except Exception:
            pass


# === 简洁矢量图标绘制 ===


def _draw_gear(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.5, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
    p.setBrush(QtCore.Qt.NoBrush)
    p.drawEllipse(QtCore.QPointF(cx, cy), 3.0, 3.0)
    for i in range(8):
        ang = math.radians(i * 45)
        p.drawLine(
            QtCore.QPointF(cx + 5.2 * math.cos(ang), cy + 5.2 * math.sin(ang)),
            QtCore.QPointF(cx + 7.0 * math.cos(ang), cy + 7.0 * math.sin(ang)),
        )
    p.drawEllipse(QtCore.QPointF(cx, cy), 5.1, 5.1)
    p.restore()


def _draw_hotspot(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawEllipse(QtCore.QPointF(cx, cy + 1.0), 1.9, 1.9)
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
    p.setBrush(QtCore.Qt.NoBrush)
    for r in (5.0, 8.3):
        ar = QtCore.QRectF(cx - r, cy + 1.0 - r, r * 2, r * 2)
        p.drawArc(ar, -40 * 16, 80 * 16)
        p.drawArc(ar, 140 * 16, 80 * 16)
    p.restore()


def _draw_clock(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
    p.setBrush(QtCore.Qt.NoBrush)
    p.drawEllipse(QtCore.QPointF(cx, cy + 1.0), 6.7, 6.7)
    p.drawLine(QtCore.QPointF(cx, cy - 2.3), QtCore.QPointF(cx, cy + 1.2))
    p.drawLine(QtCore.QPointF(cx, cy + 1.2), QtCore.QPointF(cx + 2.8, cy + 2.4))
    p.drawLine(QtCore.QPointF(cx - 2.4, cy - 7.8), QtCore.QPointF(cx + 2.4, cy - 7.8))
    p.restore()


def _draw_power(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
    p.setBrush(QtCore.Qt.NoBrush)
    ar = QtCore.QRectF(cx - 6.4, cy - 5.6, 12.8, 12.8)
    p.drawArc(ar, 125 * 16, 290 * 16)
    p.drawLine(QtCore.QPointF(cx, cy - 7.2), QtCore.QPointF(cx, cy - 0.8))
    p.restore()


def _draw_play(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    path = QtGui.QPainterPath()
    path.moveTo(cx - 3.6, cy - 5.2)
    path.lineTo(cx + 5.2, cy)
    path.lineTo(cx - 3.6, cy + 5.2)
    path.closeSubpath()
    p.drawPath(path)
    p.restore()


def _draw_pause(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    p.drawRoundedRect(QtCore.QRectF(cx - 4.4, cy - 5.0, 3.0, 10.0), 1.2, 1.2)
    p.drawRoundedRect(QtCore.QRectF(cx + 1.4, cy - 5.0, 3.0, 10.0), 1.2, 1.2)
    p.restore()


def _draw_skip(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtCore.Qt.NoPen)
    p.setBrush(QtGui.QColor(color))
    path = QtGui.QPainterPath()
    path.moveTo(cx - 5.2, cy - 4.6)
    path.lineTo(cx + 1.6, cy)
    path.lineTo(cx - 5.2, cy + 4.6)
    path.closeSubpath()
    p.drawPath(path)
    p.drawRoundedRect(QtCore.QRectF(cx + 3.0, cy - 4.6, 2.2, 9.2), 1.0, 1.0)
    p.restore()


def _draw_reset(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.6, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
    p.setBrush(QtCore.Qt.NoBrush)
    ar = QtCore.QRectF(cx - 5.2, cy - 5.2, 10.4, 10.4)
    p.drawArc(ar, 50 * 16, 265 * 16)
    p.drawLine(QtCore.QPointF(cx + 1.8, cy - 4.8), QtCore.QPointF(cx + 5.0, cy - 3.6))
    p.drawLine(QtCore.QPointF(cx + 5.0, cy - 3.6), QtCore.QPointF(cx + 3.6, cy - 6.8))
    p.restore()


def _draw_check(p: QtGui.QPainter, cx: float, cy: float, color: str) -> None:
    p.save()
    p.setPen(QtGui.QPen(QtGui.QColor(color), 1.9, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap, QtCore.Qt.RoundJoin))
    p.setBrush(QtCore.Qt.NoBrush)
    path = QtGui.QPainterPath()
    path.moveTo(cx - 4.5, cy + 0.2)
    path.lineTo(cx - 1.2, cy + 3.6)
    path.lineTo(cx + 4.8, cy - 3.6)
    p.drawPath(path)
    p.restore()


# === 自定义轻量控件 ===


class AppleSwitch(QtWidgets.QAbstractButton):
    """柔和滑动开关，支持语义强调色与静默赋值（全区域可点击）。"""

    def __init__(
        self,
        checked: bool = False,
        active_color: str = "#2563EB",
        width: int = 40,
        height: int = 23,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._active_color = QtGui.QColor(active_color)
        self.setCheckable(True)
        self.setFixedSize(width, height)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setChecked(checked)
        self._pos = 1.0 if checked else 0.0

        self._anim = QtCore.QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QtCore.QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.toggled.connect(self._start_anim)

    def hitButton(self, pos: QtCore.QPoint) -> bool:
        return self.rect().contains(pos)

    def setActiveColor(self, color: str) -> None:
        self._active_color = QtGui.QColor(color)
        self.update()

    def _on_anim_value(self, value: float) -> None:
        self._pos = float(value)
        self.update()

    def _start_anim(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setCheckedSilent(self, checked: bool) -> None:
        self._anim.stop()
        self.blockSignals(True)
        self.setChecked(checked)
        self._pos = 1.0 if checked else 0.0
        self.blockSignals(False)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        w, h = float(self.width()), float(self.height())
        r = h / 2.0

        off = QtGui.QColor("#D1D5DB")
        on = self._active_color if self.isEnabled() else QtGui.QColor("#CBD5E1")
        bg = QtGui.QColor(
            int(off.red() + (on.red() - off.red()) * self._pos),
            int(off.green() + (on.green() - off.green()) * self._pos),
            int(off.blue() + (on.blue() - off.blue()) * self._pos),
        )
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(QtCore.QRectF(0, 0, w, h), r, r)

        knob_r = r - 2.5
        travel = w - 2 * knob_r - 5.0
        cx = knob_r + 2.5 + travel * self._pos
        p.setBrush(QtGui.QColor(15, 23, 42, 22))
        p.drawEllipse(QtCore.QPointF(cx, r + 0.8), knob_r, knob_r)
        p.setBrush(QtGui.QColor("#FFFFFF"))
        p.drawEllipse(QtCore.QPointF(cx, r), knob_r, knob_r)
        p.end()


class _IconCircleBtn(QtWidgets.QPushButton):
    """纯矢量图标圆形按钮（齿轮 / 播放 / 暂停 / 跳过 / 重置）。"""

    def __init__(
        self,
        size: int,
        draw_fn: Callable[[QtGui.QPainter, float, float, str], None],
        bg: str = "#F3F4F6",
        hover_bg: str = "#E5E7EB",
        fg: str = "#64748B",
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._draw_fn = draw_fn
        self._bg = QtGui.QColor(bg)
        self._hover_bg = QtGui.QColor(hover_bg)
        self._fg = fg
        self._hovered = False
        self._pressed = False
        self.setFixedSize(size, size)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def hitButton(self, pos: QtCore.QPoint) -> bool:
        return self.rect().contains(pos)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def set_visual(self, draw_fn=None, bg: str | None = None, hover_bg: str | None = None, fg: str | None = None) -> None:
        if draw_fn is not None:
            self._draw_fn = draw_fn
        if bg is not None:
            self._bg = QtGui.QColor(bg)
        if hover_bg is not None:
            self._hover_bg = QtGui.QColor(hover_bg)
        if fg is not None:
            self._fg = fg
        self.update()

    def enterEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        bg = self._hover_bg if (self._hovered and self.isEnabled()) else self._bg
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(bg.darker(108) if (self._pressed and self.isEnabled()) else bg)
        p.drawEllipse(QtCore.QRectF(0, 0, self.width(), self.height()))
        fg = self._fg if self.isEnabled() else "#CBD5E1"
        self._draw_fn(p, self.width() / 2.0, self.height() / 2.0, fg)
        p.end()


class ControlTile(QtWidgets.QFrame):
    """首页极简横条磁贴：左半区点击进子页，右侧放置开关或圆按钮。"""

    bodyClicked = QtCore.pyqtSignal()

    def __init__(
        self,
        title: str,
        icon_fn: Callable[[QtGui.QPainter, float, float, str], None],
        right_widget: QtWidgets.QWidget,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._sub = ""
        self._sub_color = "#94A3B8"
        self._sub_bold = False
        self._bg = "#F4F5F7"
        self._badge_bg = "#E5E7EB"
        self._icon_fn = icon_fn
        self._icon_color = "#64748B"
        self._progress = 0.0
        self._progress_bg = ""
        self._progress_edge = ""
        self._hovered = False
        self._press_on_body = False
        self._right_widget = right_widget

        self.setFixedHeight(70)
        self.setCursor(QtCore.Qt.PointingHandCursor)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 14, 0)
        lay.setSpacing(0)
        lay.addStretch(1)
        lay.addWidget(right_widget, 0, QtCore.Qt.AlignVCenter)

    def set_visual(
        self,
        bg: str,
        badge_bg: str,
        icon_color: str,
        sub_text: str,
        sub_color: str,
        sub_bold: bool = False,
        progress: float = 0.0,
        progress_bg: str = "",
        progress_edge: str = "",
    ) -> None:
        self._bg = bg
        self._badge_bg = badge_bg
        self._icon_color = icon_color
        self._sub = sub_text
        self._sub_color = sub_color
        self._sub_bold = sub_bold
        self._progress = max(0.0, min(1.0, progress))
        self._progress_bg = progress_bg
        self._progress_edge = progress_edge
        self.update()

    def enterEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton:
            self._press_on_body = not self._right_widget.geometry().adjusted(-3, -3, 3, 3).contains(e.pos())
            if self._press_on_body:
                self.update()
                e.accept()
                return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton and self._press_on_body:
            self._press_on_body = False
            self.update()
            if self.rect().contains(e.pos()) and not self._right_widget.geometry().adjusted(-3, -3, 3, 3).contains(e.pos()):
                self.bodyClicked.emit()
            e.accept()
            return
        self._press_on_body = False
        super().mouseReleaseEvent(e)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)

        rect = QtCore.QRectF(0, 0, self.width(), self.height())
        p.save()
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(rect, 18.0, 18.0)
        p.setClipPath(clip)

        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(self._bg))
        p.drawRect(rect)

        if self._progress > 0.0 and self._progress_bg:
            fw = rect.width() * self._progress
            p.setBrush(QtGui.QColor(self._progress_bg))
            p.drawRect(QtCore.QRectF(rect.left(), rect.top(), fw, rect.height()))
            if self._progress_edge:
                p.setBrush(QtGui.QColor(self._progress_edge))
                p.drawRect(QtCore.QRectF(rect.left(), rect.bottom() - 2.5, fw, 2.5))

        if self._hovered:
            p.setBrush(QtGui.QColor(15, 23, 42, 8))
            p.drawRect(rect)
        p.restore()

        # Left circular icon badge
        badge = QtCore.QRectF(14, (self.height() - 38) / 2.0, 38, 38)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(self._badge_bg))
        p.drawEllipse(badge)
        self._icon_fn(p, badge.center().x(), badge.center().y(), self._icon_color)

        # Title + subtitle
        text_x = badge.right() + 12
        max_tw = max(80.0, self._right_widget.x() - text_x - 8)
        p.setFont(_make_font(13, weight=QtGui.QFont.DemiBold))
        p.setPen(QtGui.QColor("#0F172A"))
        p.drawText(QtCore.QRectF(text_x, 15, max_tw, 20), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._title)

        p.setFont(_make_font(11, weight=QtGui.QFont.Medium if self._sub_bold else QtGui.QFont.Normal))
        p.setPen(QtGui.QColor(self._sub_color))
        elided = QtGui.QFontMetrics(p.font()).elidedText(self._sub, QtCore.Qt.ElideRight, int(max_tw))
        p.drawText(QtCore.QRectF(text_x, 36, max_tw, 18), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, elided)
        p.end()


class PomodoroRing(QtWidgets.QWidget):
    """番茄详情子页中央环形进度指示器（带光点与倒计时）。"""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(156, 156)
        self._progress = 0.0
        self._time_text = "25:00"
        self._sub_text = "未开始"
        self._accent = "#F97316"
        self._text_accent = "#EA580C"
        self._running = False

    def set_state(self, progress: float, time_text: str, sub_text: str, accent: str, text_accent: str, running: bool) -> None:
        self._progress = max(0.0, min(1.0, progress))
        self._time_text = time_text
        self._sub_text = sub_text
        self._accent = accent
        self._text_accent = text_accent
        self._running = running
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        rd = 132.0
        rr = QtCore.QRectF(cx - rd / 2.0, cy - rd / 2.0, rd, rd)

        p.setPen(QtGui.QPen(QtGui.QColor("#F3F4F6"), 7.0))
        p.setBrush(QtCore.Qt.NoBrush)
        p.drawEllipse(rr)

        accent_c = QtGui.QColor(self._accent)
        if self._progress > 0.002:
            arc_pen = QtGui.QPen(accent_c, 7.0, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
            p.setPen(arc_pen)
            p.drawArc(rr, 90 * 16, int(-360.0 * self._progress * 16))

            ang = math.radians(90.0 - 360.0 * self._progress)
            bx = cx + (rd / 2.0) * math.cos(ang)
            by = cy - (rd / 2.0) * math.sin(ang)
            if self._running:
                halo = QtGui.QColor(accent_c)
                halo.setAlpha(55)
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(halo)
                p.drawEllipse(QtCore.QPointF(bx, by), 9.0, 9.0)
            p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.8))
            p.setBrush(accent_c)
            p.drawEllipse(QtCore.QPointF(bx, by), 4.8, 4.8)

        p.setFont(_make_font(29, bold=True))
        p.setPen(QtGui.QColor("#0F172A"))
        p.drawText(QtCore.QRectF(cx - 56, cy - 22, 112, 34), QtCore.Qt.AlignCenter, self._time_text)
        p.setFont(_make_font(11, weight=QtGui.QFont.Medium))
        p.setPen(QtGui.QColor(self._text_accent))
        p.drawText(QtCore.QRectF(cx - 56, cy + 14, 112, 18), QtCore.Qt.AlignCenter, self._sub_text)
        p.end()


class DrumWheel(QtWidgets.QWidget):
    """极简 iOS 风格数字滚轮（支持滚轮、点击上下行与拖拽）。"""

    valueChanged = QtCore.pyqtSignal(int)

    def __init__(self, max_val: int, initial: int = 0, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._max = max_val
        self._val = initial % (max_val + 1)
        self._drag_y: float | None = None
        self.setFixedSize(76, 120)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def value(self) -> int:
        return self._val

    def setValue(self, val: int, emit: bool = False) -> None:
        nv = val % (self._max + 1)
        if nv != self._val:
            self._val = nv
            self.update()
            if emit:
                self.valueChanged.emit(self._val)

    def _step(self, delta: int) -> None:
        self.setValue(self._val + delta, emit=True)

    def wheelEvent(self, e: QtGui.QWheelEvent) -> None:
        dy = e.angleDelta().y()
        if dy != 0:
            self._step(-1 if dy > 0 else 1)
            e.accept()

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton:
            self._drag_y = float(e.y())
            e.accept()

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._drag_y is not None:
            diff = float(e.y()) - self._drag_y
            if abs(diff) >= 22.0:
                self._step(-1 if diff > 0 else 1)
                self._drag_y = float(e.y())
            e.accept()

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton and self._drag_y is not None:
            if abs(float(e.y()) - self._drag_y) < 6.0:
                if e.y() < self.height() * 0.34:
                    self._step(-1)
                elif e.y() > self.height() * 0.66:
                    self._step(1)
            self._drag_y = None
            e.accept()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)
        cx, cy = self.width() / 2.0, self.height() / 2.0
        for offset in (-1, 0, 1):
            v = (self._val + offset) % (self._max + 1)
            if offset == 0:
                p.setFont(_make_font(26, bold=True))
                p.setPen(QtGui.QColor("#0F172A"))
            else:
                p.setFont(_make_font(17))
                p.setPen(QtGui.QColor("#CBD5E1"))
            p.drawText(QtCore.QRectF(0, cy + offset * 38.0 - 20.0, self.width(), 40.0), QtCore.Qt.AlignCenter, f"{v:02d}")
        p.end()


class _RuleCheckRow(QtWidgets.QPushButton):
    """触发条件单选行（带副标题与绿色对勾）。"""

    def __init__(self, mode: str, title: str, subtitle: str, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.mode = mode
        self._title = title
        self._sub = subtitle
        self._selected = False
        self._hovered = False
        self.setFixedHeight(46)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def setSelected(self, selected: bool) -> None:
        self._selected = selected
        self.update()

    def enterEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)
        if self._hovered:
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(15, 23, 42, 8))
            p.drawRoundedRect(QtCore.QRectF(2, 2, self.width() - 4, self.height() - 4), 10.0, 10.0)
        p.setFont(_make_font(13, weight=QtGui.QFont.Normal))
        p.setPen(QtGui.QColor("#0F172A"))
        p.drawText(QtCore.QRectF(14, 0, self.width() - 52, self.height()), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._title)
        if self._selected:
            _draw_check(p, self.width() - 20.0, self.height() / 2.0, "#10B981")
        p.end()


class _SettingsNavRow(QtWidgets.QPushButton):
    """设置主菜单大圆角入口行（彩色图标 + 标题 + 摘要 + ›）。"""

    def __init__(
        self,
        title: str,
        icon_fn: Callable[[QtGui.QPainter, float, float, str], None],
        fg: str,
        bg: str,
        parent: QtWidgets.QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title = title
        self._summary = ""
        self._icon_fn = icon_fn
        self._fg = fg
        self._bg = bg
        self._hovered = False
        self._pressed = False
        self.setFixedHeight(46)
        self.setCursor(QtCore.Qt.PointingHandCursor)

    def setSummary(self, text: str) -> None:
        if self._summary != text:
            self._summary = text
            self.update()

    def hitButton(self, pos: QtCore.QPoint) -> bool:
        return self.rect().contains(pos)

    def enterEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.setRenderHint(QtGui.QPainter.TextAntialiasing)
        if self._hovered or self._pressed:
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(QtGui.QColor(15, 23, 42, 14 if self._pressed else 7))
            p.drawRoundedRect(QtCore.QRectF(2, 2, self.width() - 4, self.height() - 4), 11.0, 11.0)

        badge = QtCore.QRectF(12, (self.height() - 28) / 2.0, 28, 28)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(QtGui.QColor(self._bg))
        p.drawRoundedRect(badge, 8.0, 8.0)
        self._icon_fn(p, badge.center().x(), badge.center().y(), self._fg)

        p.setFont(_make_font(13, weight=QtGui.QFont.Medium))
        p.setPen(QtGui.QColor("#0F172A"))
        p.drawText(QtCore.QRectF(badge.right() + 10, 0, 80, self.height()), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, self._title)

        p.setFont(_make_font(11))
        p.setPen(QtGui.QColor("#64748B"))
        avail = max(40.0, self.width() - badge.right() - 96)
        right_txt = f"{self._summary}  ›" if self._summary else "›"
        elided = QtGui.QFontMetrics(p.font()).elidedText(right_txt, QtCore.Qt.ElideRight, int(avail))
        p.drawText(QtCore.QRectF(self.width() - 12 - avail, 0, avail, self.height()), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, elided)
        p.end()


# === 主控制中心面板 ===


class ControlCenterPanel(QtWidgets.QWidget):
    """严格 296×296 px Apple 控制中心风格面板（两级宽松设置菜单）。"""

    PAGE_HOME = 0
    PAGE_SETTINGS = 1
    PAGE_POMO_DETAIL = 2
    PAGE_SHUTDOWN_PICKER = 3
    PAGE_DEVICES = 4
    PAGE_RULE_PICKER = 5
    PAGE_WIFI_RULES = 6
    PAGE_SET_GENERAL = 7
    PAGE_SET_HOTSPOT = 8
    PAGE_SET_SHUTDOWN = 9
    PAGE_SET_POMO = 10

    closed = QtCore.pyqtSignal()
    wifiRuleSaved = QtCore.pyqtSignal()
    ruleModeSelected = QtCore.pyqtSignal(str)
    refreshDevicesRequested = QtCore.pyqtSignal()
    shutdownConfirmed = QtCore.pyqtSignal(int, int)

    _MODE_LABELS = {
        "all": "全部网络",
        "ethernet_only": "仅插网线",
        "ssid_list": "指定 Wi-Fi",
    }

    def __init__(self, show_orb_row: bool = True, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._was_active = False
        self._rule_mode = "all"
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setWindowFlags(
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
            | QtCore.Qt.NoDropShadowWindowHint
        )
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(PANEL_MARGIN, PANEL_MARGIN, PANEL_MARGIN, PANEL_MARGIN)

        self.card = QtWidgets.QFrame(self)
        self.card.setObjectName("Card")
        self.card.setFixedSize(PANEL_CARD_WIDTH, PANEL_CARD_HEIGHT)
        outer.addWidget(self.card)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QtGui.QColor(15, 23, 42, 34))
        self.card.setGraphicsEffect(shadow)

        root = QtWidgets.QVBoxLayout(self.card)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self._build_home_page())
        self.stack.addWidget(self._build_settings_menu_page())
        self.stack.addWidget(self._build_pomo_detail_page())
        self.stack.addWidget(self._build_shutdown_picker_page())
        self.stack.addWidget(self._build_devices_page())
        self.stack.addWidget(self._build_rule_picker_page())
        self.stack.addWidget(self._build_wifi_rules_page())
        self.stack.addWidget(self._build_set_general_page(show_orb_row))
        self.stack.addWidget(self._build_set_hotspot_page())
        self.stack.addWidget(self._build_set_shutdown_page())
        self.stack.addWidget(self._build_set_pomo_page())
        root.addWidget(self.stack)

        # 页面内部导航
        self.btn_gear.clicked.connect(lambda: self.set_page(self.PAGE_SETTINGS))
        self.tile_hotspot.bodyClicked.connect(lambda: self.set_page(self.PAGE_DEVICES))
        self.tile_pomo.bodyClicked.connect(lambda: self.set_page(self.PAGE_POMO_DETAIL))
        self.tile_shutdown.bodyClicked.connect(lambda: self.set_page(self.PAGE_SHUTDOWN_PICKER))

        self.btn_settings_back.clicked.connect(lambda: self.set_page(self.PAGE_HOME))
        self.nav_general.clicked.connect(lambda: self.set_page(self.PAGE_SET_GENERAL))
        self.nav_hotspot.clicked.connect(lambda: self.set_page(self.PAGE_SET_HOTSPOT))
        self.nav_shutdown.clicked.connect(lambda: self.set_page(self.PAGE_SET_SHUTDOWN))
        self.nav_pomo.clicked.connect(lambda: self.set_page(self.PAGE_SET_POMO))

        self.btn_set_gen_back.clicked.connect(lambda: self.set_page(self.PAGE_SETTINGS))
        self.btn_set_hs_back.clicked.connect(lambda: self.set_page(self.PAGE_SETTINGS))
        self.btn_set_sd_back.clicked.connect(lambda: self.set_page(self.PAGE_SETTINGS))
        self.btn_set_pomo_back.clicked.connect(lambda: self.set_page(self.PAGE_SETTINGS))

        self.btn_rule_row.clicked.connect(lambda: self.set_page(self.PAGE_RULE_PICKER))
        self.btn_pomo_back.clicked.connect(lambda: self.set_page(self.PAGE_HOME))
        self.btn_sd_back.clicked.connect(lambda: self.set_page(self.PAGE_HOME))
        self.btn_sd_confirm.clicked.connect(
            lambda: self.shutdownConfirmed.emit(self.wheel_hour.value(), self.wheel_min.value())
        )
        self.btn_devices_back.clicked.connect(lambda: self.set_page(self.PAGE_HOME))
        self.btn_devices_refresh.clicked.connect(self.refreshDevicesRequested.emit)

        self.btn_rule_back.clicked.connect(lambda: self.set_page(self.PAGE_SET_HOTSPOT))
        self.btn_edit_wifi.clicked.connect(lambda: self.set_page(self.PAGE_WIFI_RULES))
        self.btn_wifi_back.clicked.connect(lambda: self.set_page(self.PAGE_RULE_PICKER))
        self.btn_wifi_save.clicked.connect(self._on_wifi_save_clicked)

        self._apply_styles()
        self.setFixedSize(
            PANEL_CARD_WIDTH + PANEL_MARGIN * 2,
            PANEL_CARD_HEIGHT + PANEL_MARGIN * 2,
        )

    # --- 公共辅助 ---

    def _make_sub_header(
        self, title: str, right_widget: QtWidgets.QWidget | None = None
    ) -> tuple[QtWidgets.QHBoxLayout, QtWidgets.QPushButton]:
        hdr = QtWidgets.QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(0)
        btn_back = QtWidgets.QPushButton("‹ 返回")
        btn_back.setObjectName("BackBtn")
        btn_back.setFixedSize(56, 24)
        btn_back.setCursor(QtCore.Qt.PointingHandCursor)
        hdr.addWidget(btn_back)

        lbl_title = QtWidgets.QLabel(title)
        lbl_title.setObjectName("SubTitle")
        lbl_title.setAlignment(QtCore.Qt.AlignCenter)
        hdr.addWidget(lbl_title, 1)

        if right_widget is not None:
            right_widget.setFixedWidth(56)
            hdr.addWidget(right_widget, 0, QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        else:
            spacer = QtWidgets.QWidget()
            spacer.setFixedWidth(56)
            hdr.addWidget(spacer)
        return hdr, btn_back

    def _make_hairline(self) -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("Hairline")
        line.setFixedHeight(1)
        return line

    def _make_group_box(self) -> tuple[QtWidgets.QFrame, QtWidgets.QVBoxLayout]:
        box = QtWidgets.QFrame()
        box.setObjectName("GroupBox")
        lay = QtWidgets.QVBoxLayout(box)
        lay.setContentsMargins(12, 0, 12, 0)
        lay.setSpacing(0)
        return box, lay

    def _make_group_caption(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
        lbl.setObjectName("GroupCap")
        lbl.setContentsMargins(8, 0, 0, 0)
        return lbl

    def _make_setting_switch_row(
        self, title: str, switch: AppleSwitch, height: int = 34, tag: str = ""
    ) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        lbl = QtWidgets.QLabel(title)
        lbl.setObjectName("RowLabel")
        lbl.setFixedHeight(height)
        row.addWidget(lbl)
        row.addStretch(1)
        if tag:
            t = QtWidgets.QLabel(tag)
            t.setObjectName("RowTag")
            row.addWidget(t)
        row.addWidget(switch, 0, QtCore.Qt.AlignVCenter)
        return row

    # --- ① 首页 ---

    def _build_home_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(11)

        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(6)
        self.lbl_home_title = QtWidgets.QLabel("桌面组件")
        self.lbl_home_title.setObjectName("HomeTitle")
        hdr.addWidget(self.lbl_home_title)

        self.alert_pill = QtWidgets.QFrame()
        self.alert_pill.setObjectName("AlertPill")
        self.alert_pill.setFixedHeight(22)
        ap_lay = QtWidgets.QHBoxLayout(self.alert_pill)
        ap_lay.setContentsMargins(8, 0, 10, 0)
        ap_lay.setSpacing(5)
        self.alert_dot = QtWidgets.QLabel("●")
        self.alert_dot.setObjectName("AlertDot")
        ap_lay.addWidget(self.alert_dot)
        self.alert_text = QtWidgets.QLabel("")
        self.alert_text.setObjectName("AlertText")
        ap_lay.addWidget(self.alert_text)
        self.alert_pill.hide()
        hdr.addWidget(self.alert_pill)

        hdr.addStretch(1)
        self.btn_gear = _IconCircleBtn(28, _draw_gear, bg="#F3F4F6", hover_bg="#E5E7EB", fg="#64748B")
        self.btn_gear.setToolTip("设置")
        hdr.addWidget(self.btn_gear)
        lay.addLayout(hdr)

        # 三张等高横条
        self.switch_hotspot = AppleSwitch(False, active_color="#10B981", width=40, height=23)
        self.tile_hotspot = ControlTile("移动热点", _draw_hotspot, self.switch_hotspot)
        lay.addWidget(self.tile_hotspot)

        self.btn_pomo_quick = _IconCircleBtn(34, _draw_play, bg="#E5E7EB", hover_bg="#D1D5DB", fg="#475569")
        self.tile_pomo = ControlTile("番茄时钟", _draw_clock, self.btn_pomo_quick)
        lay.addWidget(self.tile_pomo)

        self.switch_shutdown = AppleSwitch(False, active_color="#3B82F6", width=40, height=23)
        self.tile_shutdown = ControlTile("定时关机", _draw_power, self.switch_shutdown)
        lay.addWidget(self.tile_shutdown)

        lay.addStretch(1)
        return page

    # --- ③⑦⑧ 设置页（单页 iOS 分组滚轮列表） ---

    def _make_double_switch_row(
        self, title: str, subtitle: str, switch: AppleSwitch, height: int = 52
    ) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        text_col = QtWidgets.QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        lbl_t = QtWidgets.QLabel(title)
        lbl_t.setObjectName("RowTitle")
        lbl_s = QtWidgets.QLabel(subtitle)
        lbl_s.setObjectName("RowSub")
        text_col.addStretch(1)
        text_col.addWidget(lbl_t)
        text_col.addWidget(lbl_s)
        text_col.addStretch(1)
        wrap = QtWidgets.QWidget()
        wrap.setFixedHeight(height)
        wrap.setLayout(text_col)
        row.addWidget(wrap, 1)
        row.addWidget(switch, 0, QtCore.Qt.AlignVCenter)
        return row

    def _build_settings_menu_page(self) -> QtWidgets.QWidget:
        """设置主菜单（方案 A：4 大分类入口 + 底部退出程序，零滚动条）。"""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        hdr, self.btn_settings_back = self._make_sub_header("设置")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        box.setObjectName("SetGroup")
        bl.setContentsMargins(0, 0, 0, 0)
        bl.setSpacing(0)

        self.nav_general = _SettingsNavRow("通用", _draw_gear, "#2563EB", "#EFF6FF")
        self.nav_hotspot = _SettingsNavRow("热点策略", _draw_hotspot, "#10B981", "#ECFDF5")
        self.nav_shutdown = _SettingsNavRow("关机策略", _draw_power, "#3B82F6", "#EFF6FF")
        self.nav_pomo = _SettingsNavRow("番茄时钟", _draw_clock, "#F97316", "#FFF7ED")

        nav_items = (self.nav_general, self.nav_hotspot, self.nav_shutdown, self.nav_pomo)
        for i, row in enumerate(nav_items):
            bl.addWidget(row)
            if i < len(nav_items) - 1:
                hl_wrap = QtWidgets.QWidget()
                hl_l = QtWidgets.QHBoxLayout(hl_wrap)
                hl_l.setContentsMargins(50, 0, 12, 0)
                hl_l.addWidget(self._make_hairline())
                bl.addWidget(hl_wrap)
        lay.addWidget(box)

        lay.addStretch(1)
        self.btn_exit = QtWidgets.QPushButton("退出程序")
        self.btn_exit.setObjectName("ExitBtn")
        self.btn_exit.setFixedHeight(36)
        self.btn_exit.setCursor(QtCore.Qt.PointingHandCursor)
        lay.addWidget(self.btn_exit)
        return page

    def _make_single_switch_row(
        self, title: str, switch: AppleSwitch, height: int = 48
    ) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        lbl = QtWidgets.QLabel(title)
        lbl.setObjectName("RowTitle")
        lbl.setFixedHeight(height)
        row.addWidget(lbl, 1)
        row.addWidget(switch, 0, QtCore.Qt.AlignVCenter)
        return row

    def _build_set_general_page(self, show_orb_row: bool) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(12)

        hdr, self.btn_set_gen_back = self._make_sub_header("通用")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        box.setObjectName("SetGroup")
        bl.setContentsMargins(14, 2, 14, 2)
        if show_orb_row:
            self.switch_show_orb = AppleSwitch(False, "#2563EB", 40, 23)
            bl.addLayout(self._make_single_switch_row("显示桌面悬浮球", self.switch_show_orb, 48))
            bl.addWidget(self._make_hairline())
        else:
            self.switch_show_orb = AppleSwitch(True, "#2563EB", 40, 23)
        self.switch_autostart = AppleSwitch(False, "#2563EB", 40, 23)
        bl.addLayout(self._make_single_switch_row("开机自启动", self.switch_autostart, 48))
        bl.addWidget(self._make_hairline())
        self.switch_sound = AppleSwitch(True, "#2563EB", 40, 23)
        bl.addLayout(self._make_single_switch_row("操作提示音", self.switch_sound, 48))
        lay.addWidget(box)
        lay.addStretch(1)
        return page

    def _build_set_hotspot_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(12)

        hdr, self.btn_set_hs_back = self._make_sub_header("热点策略")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        box.setObjectName("SetGroup")
        bl.setContentsMargins(14, 2, 14, 2)
        self.switch_auto = AppleSwitch(True, "#10B981", 40, 23)
        bl.addLayout(self._make_single_switch_row("联网自动开热点", self.switch_auto, 48))
        bl.addWidget(self._make_hairline())

        self.btn_rule_row = QtWidgets.QPushButton()
        self.btn_rule_row.setObjectName("LinkRowBtn")
        self.btn_rule_row.setFixedHeight(48)
        self.btn_rule_row.setCursor(QtCore.Qt.PointingHandCursor)
        rl = QtWidgets.QHBoxLayout(self.btn_rule_row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        self.lbl_rule_title = QtWidgets.QLabel("触发条件")
        self.lbl_rule_title.setObjectName("RowTitle")
        self.lbl_rule_title.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        rl.addWidget(self.lbl_rule_title, 1)
        self.lbl_rule_value = QtWidgets.QLabel("全部网络 ›")
        self.lbl_rule_value.setObjectName("RowValueGreen")
        self.lbl_rule_value.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        rl.addWidget(self.lbl_rule_value, 0, QtCore.Qt.AlignVCenter)
        bl.addWidget(self.btn_rule_row)
        bl.addWidget(self._make_hairline())

        self.switch_battery = AppleSwitch(True, "#10B981", 40, 23)
        bl.addLayout(self._make_double_switch_row("低电保护", "电量 ≤ 20% 自动关闭", self.switch_battery, 54))
        bl.addWidget(self._make_hairline())
        self.switch_idle = AppleSwitch(False, "#10B981", 40, 23)
        bl.addLayout(self._make_double_switch_row("无设备自动关", "闲置 15 分钟后关闭", self.switch_idle, 54))
        lay.addWidget(box)
        lay.addStretch(1)
        return page

    def _build_set_shutdown_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(12)

        hdr, self.btn_set_sd_back = self._make_sub_header("关机策略")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        box.setObjectName("SetGroup")
        bl.setContentsMargins(14, 2, 14, 2)
        self.switch_fullscreen = AppleSwitch(True, "#3B82F6", 40, 23)
        bl.addLayout(self._make_single_switch_row("全屏时暂缓", self.switch_fullscreen, 50))
        bl.addWidget(self._make_hairline())
        self.switch_meeting = AppleSwitch(False, "#3B82F6", 40, 23)
        bl.addLayout(self._make_single_switch_row("会议软件暂缓", self.switch_meeting, 50))
        lay.addWidget(box)
        lay.addStretch(1)
        return page

    def _build_set_pomo_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 16)
        lay.setSpacing(12)

        hdr, self.btn_set_pomo_back = self._make_sub_header("番茄时钟")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        box.setObjectName("SetGroup")
        bl.setContentsMargins(14, 2, 14, 2)

        def make_spin(lo: int, hi: int, val: int, suffix: str) -> QtWidgets.QSpinBox:
            sp = QtWidgets.QSpinBox()
            sp.setObjectName("PillSpin")
            sp.setRange(lo, hi)
            sp.setValue(val)
            sp.setSuffix(suffix)
            sp.setAlignment(QtCore.Qt.AlignCenter)
            sp.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
            sp.setFixedSize(62, 26)
            return sp

        def add_spin_row(label: str, sp: QtWidgets.QSpinBox) -> None:
            r = QtWidgets.QHBoxLayout()
            r.setContentsMargins(0, 0, 0, 0)
            lb = QtWidgets.QLabel(label)
            lb.setObjectName("RowTitle")
            lb.setFixedHeight(40)
            r.addWidget(lb)
            r.addStretch(1)
            r.addWidget(sp, 0, QtCore.Qt.AlignVCenter)
            bl.addLayout(r)

        self.spin_pomo_focus = make_spin(1, 180, 25, " 分")
        add_spin_row("专注时长", self.spin_pomo_focus)
        bl.addWidget(self._make_hairline())
        self.spin_pomo_short = make_spin(1, 60, 5, " 分")
        add_spin_row("短休时长", self.spin_pomo_short)
        bl.addWidget(self._make_hairline())
        self.spin_pomo_long = make_spin(1, 90, 15, " 分")
        add_spin_row("长休时长", self.spin_pomo_long)
        bl.addWidget(self._make_hairline())
        self.spin_pomo_rounds = make_spin(1, 12, 4, " 轮")
        add_spin_row("长休周期", self.spin_pomo_rounds)
        bl.addWidget(self._make_hairline())
        self.switch_pomo_auto = AppleSwitch(False, "#F97316", 40, 23)
        auto_row = QtWidgets.QHBoxLayout()
        auto_row.setContentsMargins(0, 0, 0, 0)
        auto_lbl = QtWidgets.QLabel("自动进入下一段")
        auto_lbl.setObjectName("RowTitle")
        auto_lbl.setFixedHeight(40)
        auto_row.addWidget(auto_lbl)
        auto_row.addStretch(1)
        auto_row.addWidget(self.switch_pomo_auto, 0, QtCore.Qt.AlignVCenter)
        bl.addLayout(auto_row)
        lay.addWidget(box)
        lay.addStretch(1)
        return page

    def refresh_settings_summaries(self) -> None:
        # 通用
        gen_parts = []
        if self.switch_show_orb.isChecked():
            gen_parts.append("悬浮球")
        if self.switch_autostart.isChecked():
            gen_parts.append("自启")
        if self.switch_sound.isChecked():
            gen_parts.append("提示音")
        self.nav_general.setSummary(" · ".join(gen_parts) if gen_parts else "均已关闭")

        # 热点策略
        if not self.switch_auto.isChecked():
            self.nav_hotspot.setSummary("手动模式")
        else:
            mode_short = self._MODE_LABELS.get(self._rule_mode, "全部网络")
            hs_parts = [mode_short]
            if self.switch_battery.isChecked():
                hs_parts.append("低电保护")
            elif self.switch_idle.isChecked():
                hs_parts.append("闲置关")
            self.nav_hotspot.setSummary(" · ".join(hs_parts))

        # 关机策略
        sd_parts = []
        if self.switch_fullscreen.isChecked():
            sd_parts.append("全屏")
        if self.switch_meeting.isChecked():
            sd_parts.append("会议")
        self.nav_shutdown.setSummary(" · ".join(sd_parts) + "暂缓" if sd_parts else "未开启")

        # 番茄时钟
        self.nav_pomo.setSummary(
            f"{self.spin_pomo_focus.value()} / {self.spin_pomo_short.value()} / {self.spin_pomo_long.value()} 分"
        )

    # --- ④⑫ 番茄详情子页 ---

    def _build_pomo_detail_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 18)
        lay.setSpacing(6)

        self.lbl_pomo_today = QtWidgets.QLabel("今日 0")
        self.lbl_pomo_today.setObjectName("PomoToday")
        self.lbl_pomo_today.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        hdr, self.btn_pomo_back = self._make_sub_header("番茄时钟", self.lbl_pomo_today)
        lay.addLayout(hdr)

        lay.addStretch(1)
        self.pomo_ring = PomodoroRing()
        lay.addWidget(self.pomo_ring, 0, QtCore.Qt.AlignCenter)
        lay.addStretch(1)

        ctrl = QtWidgets.QHBoxLayout()
        ctrl.setSpacing(20)
        ctrl.addStretch(1)
        self.btn_pomo_reset = _IconCircleBtn(38, _draw_reset, bg="#F4F5F7", hover_bg="#E5E7EB", fg="#64748B")
        self.btn_pomo_reset.setToolTip("重置")
        self.btn_pomo_main = _IconCircleBtn(48, _draw_play, bg="#F97316", hover_bg="#EA580C", fg="#FFFFFF")
        self.btn_pomo_main.setToolTip("开始 / 暂停")
        self.btn_pomo_skip = _IconCircleBtn(38, _draw_skip, bg="#F4F5F7", hover_bg="#E5E7EB", fg="#64748B")
        self.btn_pomo_skip.setToolTip("跳过当前阶段")
        ctrl.addWidget(self.btn_pomo_reset, 0, QtCore.Qt.AlignVCenter)
        ctrl.addWidget(self.btn_pomo_main, 0, QtCore.Qt.AlignVCenter)
        ctrl.addWidget(self.btn_pomo_skip, 0, QtCore.Qt.AlignVCenter)
        ctrl.addStretch(1)
        lay.addLayout(ctrl)
        return page

    # --- ⑤ 定时关机调时子页 ---

    def _build_shutdown_picker_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 18)
        lay.setSpacing(10)

        hdr, self.btn_sd_back = self._make_sub_header("定时关机")
        lay.addLayout(hdr)
        lay.addStretch(1)

        wheel_box = QtWidgets.QFrame()
        wheel_box.setObjectName("WheelBox")
        wheel_box.setFixedHeight(128)
        wb_lay = QtWidgets.QHBoxLayout(wheel_box)
        wb_lay.setContentsMargins(16, 4, 16, 4)
        wb_lay.setSpacing(8)

        # 中央高亮选框放在背景层
        self._wheel_sel = QtWidgets.QFrame(wheel_box)
        self._wheel_sel.setObjectName("WheelSel")
        self._wheel_sel.setGeometry(12, 43, 240, 42)
        self._wheel_sel.lower()

        wb_lay.addStretch(1)
        self.wheel_hour = DrumWheel(23, 23)
        wb_lay.addWidget(self.wheel_hour)
        colon = QtWidgets.QLabel(":")
        colon.setObjectName("WheelColon")
        colon.setAlignment(QtCore.Qt.AlignCenter)
        wb_lay.addWidget(colon)
        self.wheel_min = DrumWheel(59, 30)
        wb_lay.addWidget(self.wheel_min)
        wb_lay.addStretch(1)
        lay.addWidget(wheel_box)

        self.lbl_sd_preview = QtWidgets.QLabel("将在今日 23:30 关机")
        self.lbl_sd_preview.setObjectName("PickerHint")
        self.lbl_sd_preview.setAlignment(QtCore.Qt.AlignCenter)
        lay.addWidget(self.lbl_sd_preview)

        lay.addStretch(1)
        self.btn_sd_confirm = QtWidgets.QPushButton("确定")
        self.btn_sd_confirm.setObjectName("BluePrimaryBtn")
        self.btn_sd_confirm.setFixedHeight(38)
        self.btn_sd_confirm.setCursor(QtCore.Qt.PointingHandCursor)
        lay.addWidget(self.btn_sd_confirm)

        self.wheel_hour.valueChanged.connect(lambda _v: self._update_sd_preview())
        self.wheel_min.valueChanged.connect(lambda _v: self._update_sd_preview())
        return page

    def set_sd_preview_fn(self, fn: Callable[[int, int], str]) -> None:
        self._sd_preview_fn = fn
        self._update_sd_preview()

    def _update_sd_preview(self) -> None:
        fn = getattr(self, "_sd_preview_fn", None)
        if fn is not None:
            self.lbl_sd_preview.setText(fn(self.wheel_hour.value(), self.wheel_min.value()))

    # --- ⑥ 已连接设备子页 ---

    def _build_devices_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 12)
        lay.setSpacing(8)

        self.btn_devices_refresh = QtWidgets.QPushButton("刷新")
        self.btn_devices_refresh.setObjectName("GreenLinkBtn")
        self.btn_devices_refresh.setFixedHeight(24)
        self.btn_devices_refresh.setCursor(QtCore.Qt.PointingHandCursor)
        hdr, self.btn_devices_back = self._make_sub_header("已连接设备", self.btn_devices_refresh)
        lay.addLayout(hdr)

        self.devices_scroll = QtWidgets.QScrollArea()
        self.devices_scroll.setObjectName("PlainScroll")
        self.devices_scroll.setWidgetResizable(True)
        self.devices_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.devices_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)

        self._devices_container = QtWidgets.QWidget()
        self._devices_container.setObjectName("PlainHost")
        self._devices_list_lay = QtWidgets.QVBoxLayout(self._devices_container)
        self._devices_list_lay.setContentsMargins(0, 2, 4, 2)
        self._devices_list_lay.setSpacing(9)
        self.devices_scroll.setWidget(self._devices_container)
        lay.addWidget(self.devices_scroll, 1)

        self.lbl_devices_hint = QtWidgets.QLabel("点击设备卡片复制 IP · 支持滚轮查看更多")
        self.lbl_devices_hint.setObjectName("DevicesHint")
        self.lbl_devices_hint.setAlignment(QtCore.Qt.AlignCenter)
        lay.addWidget(self.lbl_devices_hint)

        self.set_devices([], False)
        return page

    def set_devices(self, devices: list[HotspotClient], hotspot_on: bool) -> None:
        signature = (hotspot_on, tuple((d.name, d.ip, d.mac) for d in devices))
        if getattr(self, "_devices_sig", None) == signature:
            return
        self._devices_sig = signature

        while self._devices_list_lay.count():
            item = self._devices_list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not hotspot_on:
            empty = QtWidgets.QLabel("热点未开启")
            empty.setObjectName("DevicesHint")
            empty.setAlignment(QtCore.Qt.AlignCenter)
            self._devices_list_lay.addStretch(1)
            self._devices_list_lay.addWidget(empty)
            self._devices_list_lay.addStretch(1)
            return

        if not devices:
            empty = QtWidgets.QLabel("暂无设备连接")
            empty.setObjectName("DevicesHint")
            empty.setAlignment(QtCore.Qt.AlignCenter)
            self._devices_list_lay.addStretch(1)
            self._devices_list_lay.addWidget(empty)
            self._devices_list_lay.addStretch(1)
            return

        for dev in devices:
            row = QtWidgets.QPushButton()
            row.setObjectName("DeviceCard")
            row.setFixedHeight(60)
            row.setCursor(QtCore.Qt.PointingHandCursor)
            display_name = dev.name or dev.ip or dev.mac or "未知设备"
            row.setToolTip(f"{display_name}\nIP: {dev.ip or '-'}\nMAC: {dev.mac or '-'}\n点击复制")

            rl = QtWidgets.QVBoxLayout(row)
            rl.setContentsMargins(14, 10, 14, 10)
            rl.setSpacing(2)

            top = QtWidgets.QHBoxLayout()
            top.setSpacing(6)
            dot = QtWidgets.QLabel("●")
            dot.setStyleSheet("color: #10B981; font-size: 9px;")
            dot.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
            top.addWidget(dot)
            name = QtWidgets.QLabel(display_name)
            name.setObjectName("DeviceName")
            name.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
            top.addWidget(name, 1)
            rl.addLayout(top)

            bot = QtWidgets.QHBoxLayout()
            bot.setSpacing(8)
            ip_lbl = QtWidgets.QLabel(dev.ip or "-")
            ip_lbl.setObjectName("DeviceIP")
            ip_lbl.setContentsMargins(13, 0, 0, 0)
            ip_lbl.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
            bot.addWidget(ip_lbl)
            bot.addStretch(1)
            mac_lbl = QtWidgets.QLabel(dev.mac or "-")
            mac_lbl.setObjectName("DeviceMac")
            mac_lbl.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
            bot.addWidget(mac_lbl)
            rl.addLayout(bot)

            copy_val = dev.ip or dev.mac
            row.clicked.connect(lambda _=False, v=copy_val, lbl=name, orig=display_name: self._copy_value(v, lbl, orig))
            self._devices_list_lay.addWidget(row)

        self._devices_list_lay.addStretch(1)

    def _copy_value(self, value: str, label: QtWidgets.QLabel, original: str) -> None:
        if not value:
            return
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(value)
        label.setText(f"已复制 {value}")
        QtCore.QTimer.singleShot(1100, lambda: label.setText(original) if label is not None else None)

    # --- ⑨ 触发条件选择子页 ---

    def _build_rule_picker_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 18)
        lay.setSpacing(12)

        hdr, self.btn_rule_back = self._make_sub_header("触发条件")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        bl.setContentsMargins(0, 0, 0, 0)
        self._rule_rows: dict[str, _RuleCheckRow] = {}
        specs = [
            ("all", "全部网络", "任何联网环境均自动开启"),
            ("ethernet_only", "仅插网线时", "连接有线以太网时自动开启"),
            ("ssid_list", "仅指定 Wi-Fi", "匹配白名单或排除前缀"),
        ]
        for i, (mode, title, sub) in enumerate(specs):
            rw = _RuleCheckRow(mode, title, sub)
            rw.clicked.connect(lambda _=False, m=mode: self._on_rule_picked(m))
            self._rule_rows[mode] = rw
            bl.addWidget(rw)
            if i < len(specs) - 1:
                hl = self._make_hairline()
                hl_wrap = QtWidgets.QWidget()
                hl_l = QtWidgets.QHBoxLayout(hl_wrap)
                hl_l.setContentsMargins(14, 0, 14, 0)
                hl_l.addWidget(hl)
                bl.addWidget(hl_wrap)
        lay.addWidget(box)

        self.btn_edit_wifi = QtWidgets.QPushButton("编辑 Wi-Fi 白名单 / 排除前缀 ›")
        self.btn_edit_wifi.setObjectName("GreenSoftBtn")
        self.btn_edit_wifi.setFixedHeight(38)
        self.btn_edit_wifi.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_edit_wifi.hide()
        lay.addWidget(self.btn_edit_wifi)
        lay.addStretch(1)
        return page

    def _on_rule_picked(self, mode: str) -> None:
        self.set_rule_mode(mode)
        self.ruleModeSelected.emit(mode)

    def set_rule_mode(self, mode: str) -> None:
        self._rule_mode = mode if mode in self._MODE_LABELS else "all"
        for m, rw in self._rule_rows.items():
            rw.setSelected(m == self._rule_mode)
        self.lbl_rule_value.setText(f"{self._MODE_LABELS[self._rule_mode]} ›")
        self.btn_edit_wifi.setVisible(self._rule_mode == "ssid_list")
        self.refresh_settings_summaries()

    def set_rule_enabled(self, enabled: bool) -> None:
        self.btn_rule_row.setEnabled(enabled)
        self.lbl_rule_title.setEnabled(enabled)
        self.lbl_rule_value.setEnabled(enabled)
        self.btn_edit_wifi.setEnabled(enabled)
        self.edit_ssids.setEnabled(enabled)
        self.edit_exclude.setEnabled(enabled)
        self.btn_wifi_save.setEnabled(enabled)
        self.refresh_settings_summaries()

    # --- ⑩ Wi-Fi 规则子页 ---

    def _build_wifi_rules_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 18)
        lay.setSpacing(12)

        hdr, self.btn_wifi_back = self._make_sub_header("Wi-Fi 规则")
        lay.addLayout(hdr)

        box, bl = self._make_group_box()
        bl.setContentsMargins(14, 14, 14, 14)
        bl.setSpacing(6)

        l1 = QtWidgets.QLabel("允许开启的 Wi-Fi（逗号分隔）")
        l1.setObjectName("FieldLabel")
        bl.addWidget(l1)
        self.edit_ssids = QtWidgets.QLineEdit()
        self.edit_ssids.setPlaceholderText("如 Office-5G, Home_WiFi")
        self.edit_ssids.setFixedHeight(32)
        bl.addWidget(self.edit_ssids)

        bl.addSpacing(10)
        l2 = QtWidgets.QLabel("排除 SSID 前缀")
        l2.setObjectName("FieldLabel")
        bl.addWidget(l2)
        self.edit_exclude = QtWidgets.QLineEdit()
        self.edit_exclude.setPlaceholderText("如 iPhone, AndroidAP")
        self.edit_exclude.setFixedHeight(32)
        bl.addWidget(self.edit_exclude)
        lay.addWidget(box)

        lay.addStretch(1)
        self.btn_wifi_save = QtWidgets.QPushButton("保存规则")
        self.btn_wifi_save.setObjectName("GreenPrimaryBtn")
        self.btn_wifi_save.setFixedHeight(38)
        self.btn_wifi_save.setCursor(QtCore.Qt.PointingHandCursor)
        lay.addWidget(self.btn_wifi_save)
        return page

    def _on_wifi_save_clicked(self) -> None:
        self.wifiRuleSaved.emit()
        self.set_page(self.PAGE_RULE_PICKER)

    # --- 页面与状态接口 ---

    def set_home_alert(self, text: str, tone: Literal["amber", "slate", "red", "teal"] = "amber") -> None:
        if not text:
            self.alert_pill.hide()
            self.lbl_home_title.show()
            return
        palette = {
            "amber": ("#FEF3C7", "#D97706", "#B45309"),
            "slate": ("#F1F5F9", "#64748B", "#475569"),
            "red": ("#FEE2E2", "#DC2626", "#B91C1C"),
            "teal": ("#CCFBF1", "#0D9488", "#0F766E"),
        }
        bg, dot, fg = palette.get(tone, palette["amber"])
        self.alert_pill.setStyleSheet(f"QFrame#AlertPill {{ background-color: {bg}; border-radius: 11px; }}")
        self.alert_dot.setStyleSheet(f"color: {dot}; font-size: 8px; background: transparent;")
        self.alert_text.setStyleSheet(f"color: {fg}; font-size: 11px; font-weight: 500; background: transparent;")
        self.alert_text.setText(text)
        self.lbl_home_title.hide()
        self.alert_pill.show()

    def current_page(self) -> int:
        return self.stack.currentIndex()

    def set_page(self, index: int) -> None:
        idx = max(0, min(self.PAGE_SET_POMO, index))
        self.stack.setCurrentIndex(idx)
        if idx == self.PAGE_SETTINGS:
            self.refresh_settings_summaries()
        elif idx == self.PAGE_SHUTDOWN_PICKER:
            self._update_sd_preview()

    def show_at(self, global_pos: QtCore.QPoint, page: int = PAGE_HOME) -> None:
        self._was_active = False
        self.set_page(page)
        pw, ph = self.width(), self.height()
        screen = QtWidgets.QApplication.desktop().availableGeometry(global_pos)
        px = global_pos.x() - pw // 2
        py = screen.bottom() - ph - 26 if global_pos.y() > screen.bottom() else global_pos.y() - ph - 20
        if py < screen.top() + 8:
            py = global_pos.y() + 10
        px = max(screen.left() + 8, min(px, screen.right() - pw - 8))
        py = max(screen.top() + 8, min(py, screen.bottom() - ph - 8))
        self.move(px, py)
        self.show()
        self.raise_()
        _force_foreground(self)
        self.setFocus()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._was_active = False
        super().hideEvent(event)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        if event.type() == QtCore.QEvent.ActivationChange:
            if self.isActiveWindow():
                self._was_active = True
            elif self._was_active:
                self._was_active = False
                self.closed.emit()
        super().changeEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            cur = self.stack.currentIndex()
            parent_map = {
                self.PAGE_WIFI_RULES: self.PAGE_RULE_PICKER,
                self.PAGE_RULE_PICKER: self.PAGE_SET_HOTSPOT,
                self.PAGE_SET_GENERAL: self.PAGE_SETTINGS,
                self.PAGE_SET_HOTSPOT: self.PAGE_SETTINGS,
                self.PAGE_SET_SHUTDOWN: self.PAGE_SETTINGS,
                self.PAGE_SET_POMO: self.PAGE_SETTINGS,
                self.PAGE_SETTINGS: self.PAGE_HOME,
                self.PAGE_POMO_DETAIL: self.PAGE_HOME,
                self.PAGE_SHUTDOWN_PICKER: self.PAGE_HOME,
                self.PAGE_DEVICES: self.PAGE_HOME,
            }
            if cur in parent_map:
                self.set_page(parent_map[cur])
            else:
                self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            * {{
                font-family: "{FONT_FAMILY}";
            }}
            QFrame#Card {{
                background-color: #FFFFFF;
                border: 1px solid #E5E7EB;
                border-radius: 22px;
            }}
            QLabel#HomeTitle {{
                font-size: 12px;
                font-weight: 600;
                color: #94A3B8;
                padding-left: 2px;
            }}
            QFrame#AlertPill {{
                background-color: #FEF3C7;
                border-radius: 11px;
            }}
            QLabel#SubTitle {{
                font-size: 13px;
                font-weight: 600;
                color: #0F172A;
            }}
            QPushButton#BackBtn {{
                background-color: transparent;
                color: #64748B;
                border: none;
                border-radius: 7px;
                font-size: 12px;
                font-weight: 600;
                text-align: left;
                padding-left: 2px;
                outline: none;
            }}
            QPushButton#BackBtn:hover {{
                color: #0F172A;
            }}
            QPushButton#GreenLinkBtn {{
                background-color: transparent;
                color: #10B981;
                border: none;
                font-size: 11px;
                font-weight: 600;
                text-align: right;
                padding-right: 2px;
                outline: none;
            }}
            QPushButton#GreenLinkBtn:hover {{
                color: #059669;
            }}
            QLabel#PomoToday {{
                font-size: 11px;
                font-weight: 500;
                color: #EA580C;
                padding-right: 2px;
            }}
            QFrame#GroupBox {{
                background-color: #F4F5F7;
                border: none;
                border-radius: 14px;
            }}
            QFrame#SetGroup {{
                background-color: #F4F5F7;
                border: none;
                border-radius: 16px;
            }}
            QLabel#RowTitle {{
                font-size: 13px;
                font-weight: 400;
                color: #0F172A;
            }}
            QLabel#RowTitle:disabled {{
                color: #94A3B8;
            }}
            QLabel#RowSub {{
                font-size: 11px;
                font-weight: 400;
                color: #64748B;
            }}
            QLabel#RowSub:disabled {{
                color: #CBD5E1;
            }}
            QLabel#RowValueGreen {{
                font-size: 11px;
                font-weight: 400;
                color: #059669;
            }}
            QLabel#RowValueGreen:disabled {{
                color: #CBD5E1;
            }}
            QFrame#Hairline {{
                background-color: #E5E7EB;
                border: none;
            }}
            QLabel#GroupCap {{
                font-size: 10px;
                font-weight: 600;
                color: #94A3B8;
                padding-bottom: 1px;
            }}
            QLabel#RowLabel {{
                font-size: 12px;
                color: #0F172A;
            }}
            QLabel#RowLabel:disabled {{
                color: #94A3B8;
            }}
            QLabel#RowTag {{
                font-size: 10px;
                color: #94A3B8;
            }}
            QLabel#RowValue {{
                font-size: 11px;
                color: #64748B;
            }}
            QLabel#RowValue:disabled {{
                color: #CBD5E1;
            }}
            QPushButton#LinkRowBtn {{
                background-color: transparent;
                border: none;
                text-align: left;
                outline: none;
            }}
            QScrollArea#PlainScroll, QWidget#PlainHost {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#PlainScroll QScrollBar:vertical {{
                background: transparent;
                width: 4px;
                margin: 4px 0;
            }}
            QScrollArea#PlainScroll QScrollBar::handle:vertical {{
                background: #CBD5E1;
                border-radius: 2px;
                min-height: 24px;
            }}
            QScrollArea#PlainScroll QScrollBar::add-line:vertical,
            QScrollArea#PlainScroll QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QSpinBox#PillSpin {{
                background-color: #FFFFFF;
                color: #0F172A;
                border: none;
                border-radius: 7px;
                font-size: 11px;
                font-weight: 400;
                padding: 0 4px;
            }}
            QSpinBox#PillSpin:focus {{
                border: 1px solid #F97316;
            }}
            QPushButton#ExitBtn {{
                background-color: #FEF2F2;
                color: #DC2626;
                border: none;
                border-radius: 12px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#ExitBtn:hover {{
                background-color: #FEE2E2;
            }}
            QFrame#WheelBox {{
                background-color: #F4F5F7;
                border-radius: 18px;
            }}
            QFrame#WheelSel {{
                background-color: #FFFFFF;
                border-radius: 12px;
            }}
            QLabel#WheelColon {{
                font-size: 24px;
                font-weight: 700;
                color: #94A3B8;
                padding-bottom: 3px;
            }}
            QLabel#PickerHint {{
                font-size: 11px;
                color: #64748B;
            }}
            QPushButton#BluePrimaryBtn {{
                background-color: #3B82F6;
                color: #FFFFFF;
                border: none;
                border-radius: 12px;
                font-size: 13px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#BluePrimaryBtn:hover {{
                background-color: #2563EB;
            }}
            QPushButton#GreenPrimaryBtn {{
                background-color: #10B981;
                color: #FFFFFF;
                border: none;
                border-radius: 12px;
                font-size: 13px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#GreenPrimaryBtn:hover {{
                background-color: #059669;
            }}
            QPushButton#GreenPrimaryBtn:disabled {{
                background-color: #CBD5E1;
                color: #F8FAFC;
            }}
            QPushButton#GreenSoftBtn {{
                background-color: #ECFDF5;
                color: #059669;
                border: none;
                border-radius: 12px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#GreenSoftBtn:hover {{
                background-color: #D1FAE5;
            }}
            QPushButton#GreenSoftBtn:disabled {{
                background-color: #F4F5F7;
                color: #94A3B8;
            }}
            QLabel#FieldLabel {{
                font-size: 11px;
                font-weight: 400;
                color: #475569;
            }}
            QLineEdit {{
                background-color: #FFFFFF;
                color: #0F172A;
                border: none;
                border-radius: 10px;
                padding: 0 10px;
                font-size: 12px;
            }}
            QLineEdit:focus {{
                border: 1px solid #10B981;
            }}
            QLineEdit:disabled {{
                background-color: #E5E7EB;
                color: #94A3B8;
            }}
            QPushButton#DeviceCard {{
                background-color: #F4F5F7;
                border: none;
                border-radius: 14px;
                text-align: left;
                outline: none;
            }}
            QPushButton#DeviceCard:hover {{
                background-color: #ECEEF2;
            }}
            QLabel#DeviceName {{
                font-size: 12px;
                font-weight: 600;
                color: #0F172A;
            }}
            QLabel#DeviceIP {{
                font-size: 11px;
                color: #64748B;
            }}
            QLabel#DeviceMac {{
                font-size: 10px;
                color: #64748B;
            }}
            QLabel#DevicesHint {{
                font-size: 10px;
                color: #64748B;
            }}
            """
        )
