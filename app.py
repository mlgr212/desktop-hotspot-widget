"""桌面常驻圆圈组件（PyQt5 极简白色版）：联网自动开移动热点 + 定时关机。"""

from __future__ import annotations

import ctypes
import io
import json
import math
import struct
import sys
import tempfile
import threading
import time
import wave
from datetime import datetime, timedelta
from pathlib import Path

from PyQt5 import QtCore, QtGui, QtNetwork, QtWidgets
from PyQt5.QtMultimedia import QSoundEffect

from autostart import is_autostart_enabled, set_autostart
from hotspot import (
    HotspotClient,
    HotspotState,
    NetworkChangeListener,
    get_hotspot_status,
    get_network_profile_info,
    get_power_status,
    is_auto_rule_satisfied,
    is_internet_connected,
    set_hotspot,
    should_defer_shutdown,
)
from pomodoro import PomodoroConfig, PomodoroPhase, PomodoroTimer
from shutdown_timer import (
    abort_system_shutdown,
    compute_target_datetime,
    execute_shutdown_now,
    format_remaining,
)

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
ICON_PATH = BASE_DIR / "icon.png"

SINGLE_INSTANCE_MUTEX = r"Local\DesktopHotspotShutdownWidget_SingleInstance"
SINGLE_INSTANCE_IPC = "DesktopHotspotShutdownWidget_IPC"
_ERROR_ALREADY_EXISTS = 183

FONT_FAMILY = "Microsoft YaHei UI"
ORB_DIAMETER = 54
ORB_MARGIN = 20
ORB_EXTRA_BOTTOM = 10
ORB_WIDGET_W = ORB_DIAMETER + ORB_MARGIN * 2
ORB_WIDGET_H = ORB_DIAMETER + ORB_MARGIN * 2 + ORB_EXTRA_BOTTOM
ORB_WIDGET_SIZE = ORB_WIDGET_W

_BRAND_PIXMAP_LOADED = False
_BRAND_PIXMAP: QtGui.QPixmap | None = None


def get_brand_pixmap() -> QtGui.QPixmap | None:
    """加载并缓存自定义图标（需在 QApplication 创建后调用）。"""
    global _BRAND_PIXMAP_LOADED, _BRAND_PIXMAP
    if not _BRAND_PIXMAP_LOADED:
        _BRAND_PIXMAP_LOADED = True
        if ICON_PATH.exists():
            pm = QtGui.QPixmap(str(ICON_PATH))
            if not pm.isNull():
                _BRAND_PIXMAP = pm
    return _BRAND_PIXMAP


def build_app_icon() -> QtGui.QIcon:
    """构建应用窗口图标（多尺寸）。"""
    pm = get_brand_pixmap()
    icon = QtGui.QIcon()
    if pm is not None:
        for size in (16, 24, 32, 48, 64, 128, 256):
            icon.addPixmap(
                pm.scaled(size, size, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
            )
    return icon


def acquire_single_instance_mutex() -> tuple[bool, int | None]:
    """尝试获取单实例命名互斥锁。返回 (是否为首个实例, 句柄)。"""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        err = ctypes.get_last_error()
        if not handle:
            return True, None
        if err == _ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False, None
        return True, handle
    except Exception:
        return True, None


def release_single_instance_mutex(handle: int | None) -> None:
    """释放单实例互斥锁句柄。"""
    if not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def notify_existing_instance(timeout_ms: int = 400) -> bool:
    """通知已在运行的实例展开控制面板。"""
    sock = QtNetwork.QLocalSocket()
    sock.connectToServer(SINGLE_INSTANCE_IPC)
    if not sock.waitForConnected(timeout_ms):
        return False
    sock.write(b"ACTIVATE")
    sock.flush()
    sock.waitForBytesWritten(timeout_ms)
    sock.disconnectFromServer()
    return True


class SoundPlayer:
    """使用 QSoundEffect 播放程序合成的短提示音，无需外部音频文件，异步播放不阻塞 UI。"""

    SAMPLE_RATE = 44100

    def __init__(self, enabled: bool = True, volume: float = 0.22) -> None:
        self.enabled = enabled
        self._effects: dict[str, QSoundEffect] = {}
        sound_dir = Path(tempfile.gettempdir()) / "desktop_widget_sounds"
        try:
            sound_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            self.enabled = False
            return
        for name, notes in {
            # (频率Hz, 时长ms, 振幅)；tap 清亮短促，confirm 上扬双音，cancel 下坠收尾
            "tap": [(1046, 48, 0.85)],
            "confirm": [(784, 55, 0.8), (1175, 85, 0.8)],
            "cancel": [(740, 55, 0.8), (523, 85, 0.75)],
            "startup": [(523, 60, 0.72), (659, 65, 0.76), (784, 110, 0.8)],
            "focus_done": [(659, 65, 0.8), (880, 65, 0.8), (1175, 110, 0.82)],
            "break_done": [(880, 65, 0.8), (1046, 95, 0.8)],
        }.items():
            try:
                wav_path = sound_dir / f"{name}.wav"
                if not wav_path.exists():
                    wav_path.write_bytes(self._build_wav(notes))
                effect = QSoundEffect()
                effect.setSource(QtCore.QUrl.fromLocalFile(str(wav_path)))
                effect.setVolume(volume)
                self._effects[name] = effect
            except Exception:
                pass

    @classmethod
    def _build_wav(cls, notes: list[tuple[int, int, float]]) -> bytes:
        samples = bytearray()
        for freq, duration_ms, amp in notes:
            count = int(cls.SAMPLE_RATE * duration_ms / 1000)
            attack = max(1, int(cls.SAMPLE_RATE * 0.004))
            for i in range(count):
                env = min(1.0, i / attack) * math.exp(-3.5 * i / max(1, count))
                value = int(32767 * amp * env * math.sin(2 * math.pi * freq * i / cls.SAMPLE_RATE))
                samples.extend(struct.pack("<h", value))
            # 段间 6ms 静音，让双音分隔更清晰
            samples.extend(b"\x00\x00" * int(cls.SAMPLE_RATE * 0.006))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(cls.SAMPLE_RATE)
            wf.writeframes(bytes(samples))
        return buf.getvalue()

    def play(self, name: str = "tap") -> None:
        if not self.enabled:
            return
        effect = self._effects.get(name)
        if effect is not None:
            try:
                effect.play()
            except Exception:
                pass


class ToggleSwitch(QtWidgets.QAbstractButton):
    """iOS 风格平滑切换开关。"""

    def __init__(self, checked: bool = False, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(QtCore.Qt.PointingHandCursor)
        self.setFixedSize(40, 22)

        self._knob_pos = 1.0 if checked else 0.0
        self._anim = QtCore.QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QtCore.QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_anim_value)
        self.toggled.connect(self._start_anim)

    def _on_anim_value(self, value: float) -> None:
        self._knob_pos = float(value)
        self.update()

    def _start_anim(self, checked: bool) -> None:
        self._anim.stop()
        self._anim.setStartValue(self._knob_pos)
        self._anim.setEndValue(1.0 if checked else 0.0)
        self._anim.start()

    def setCheckedSilent(self, checked: bool) -> None:
        self.blockSignals(True)
        self.setChecked(checked)
        self._knob_pos = 1.0 if checked else 0.0
        self.blockSignals(False)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)

        w, h = self.width(), self.height()
        track_color = QtGui.QColor("#2563EB" if self.isChecked() else "#CBD5E1")
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(track_color)
        p.drawRoundedRect(0, 0, w, h, h / 2, h / 2)

        margin = 2.5
        knob_d = h - margin * 2
        x = margin + self._knob_pos * (w - knob_d - margin * 2)
        p.setBrush(QtGui.QColor("#FFFFFF"))
        p.drawEllipse(QtCore.QRectF(x, margin, knob_d, knob_d))


class FloatingOrb(QtWidgets.QWidget):
    """桌面悬浮圆圈入口，支持拖拽、点击展开/收起与右键菜单。"""

    clicked = QtCore.pyqtSignal()
    moved = QtCore.pyqtSignal(int, int)
    dragFinished = QtCore.pyqtSignal()

    def __init__(self) -> None:
        super().__init__()
        self.setWindowFlags(
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
        )
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setFixedSize(ORB_WIDGET_W, ORB_WIDGET_H)
        self.setCursor(QtCore.Qt.PointingHandCursor)

        self._online = False
        self._auto_enabled = True
        self._hotspot_state: HotspotState = "Unknown"
        self._has_shutdown = False
        self._pomo_phase: PomodoroPhase = "idle"
        self._pomo_running = False
        self._pomo_progress = 0.0
        self._pomo_label = ""
        self._pulse_phase = 0.0
        self._hovered = False

        self._press_global: QtCore.QPoint | None = None
        self._win_start: QtCore.QPoint | None = None
        self._is_dragging = False

    def update_state(
        self,
        online: bool,
        auto_enabled: bool,
        hotspot_state: HotspotState,
        has_shutdown: bool,
        pomo_phase: PomodoroPhase = "idle",
        pomo_running: bool = False,
        pomo_progress: float = 0.0,
        pomo_label: str = "",
        pulse_phase: float = 0.0,
    ) -> None:
        self._online = online
        self._auto_enabled = auto_enabled
        self._hotspot_state = hotspot_state
        self._has_shutdown = has_shutdown
        self._pomo_phase = pomo_phase
        self._pomo_running = pomo_running
        self._pomo_progress = max(0.0, min(1.0, pomo_progress))
        self._pomo_label = pomo_label
        self._pulse_phase = pulse_phase
        self.update()

    def enterEvent(self, _event: QtCore.QEvent) -> None:
        self._hovered = True
        self.update()

    def leaveEvent(self, _event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            self._press_global = event.globalPos()
            self._win_start = self.pos()
            self._is_dragging = False
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.buttons() & QtCore.Qt.LeftButton and self._press_global and self._win_start:
            delta = event.globalPos() - self._press_global
            if not self._is_dragging and delta.manhattanLength() > 4:
                self._is_dragging = True
            if self._is_dragging:
                target = self._clamp_pos(self._win_start + delta)
                self.move(target)
                self.moved.emit(target.x(), target.y())
            event.accept()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.LeftButton:
            if self._is_dragging:
                self.dragFinished.emit()
            else:
                self.clicked.emit()
            self._press_global = None
            self._win_start = None
            self._is_dragging = False
            event.accept()

    def _clamp_pos(self, pos: QtCore.QPoint) -> QtCore.QPoint:
        screen = QtWidgets.QApplication.desktop().availableGeometry(self)
        min_x = screen.left() - ORB_MARGIN + 4
        max_x = screen.right() - ORB_WIDGET_W + ORB_MARGIN - 4
        min_y = screen.top() - ORB_MARGIN + 4
        max_y = screen.bottom() - ORB_WIDGET_H + ORB_MARGIN + ORB_EXTRA_BOTTOM - 4
        return QtCore.QPoint(
            max(min_x, min(pos.x(), max_x)),
            max(min_y, min(pos.y(), max_y)),
        )

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)

        rect = QtCore.QRectF(ORB_MARGIN, ORB_MARGIN, ORB_DIAMETER, ORB_DIAMETER)

        # 直接用径向渐变绘制柔和阴影，避免顶层窗口 GraphicsEffect 缓存导致颜色不刷新
        shadow_center = QtCore.QPointF(rect.center().x(), rect.center().y() + 2.5)
        shadow_r = ORB_DIAMETER / 2 + 9
        grad = QtGui.QRadialGradient(shadow_center, shadow_r)
        grad.setColorAt(0.62, QtGui.QColor(15, 23, 42, 42))
        grad.setColorAt(0.84, QtGui.QColor(15, 23, 42, 16))
        grad.setColorAt(1.0, QtGui.QColor(15, 23, 42, 0))
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(grad)
        p.drawEllipse(shadow_center, shadow_r, shadow_r)

        # 开启热点 vs 未开启热点的强对比配色，确保一眼分辨
        if self._hotspot_state == "On":
            bg = QtGui.QColor("#D1FAE5" if self._hovered else "#ECFDF5")
            ring_color = QtGui.QColor("#10B981")
            ring_w = 2.2
            wave_color = QtGui.QColor("#059669")
            wave_w = 2.6
            dot_color = QtGui.QColor("#059669")
        else:
            bg = QtGui.QColor("#F8FAFC" if self._hovered else "#FFFFFF")
            ring_color = QtGui.QColor("#94A3B8" if self._hovered else "#CBD5E1")
            ring_w = 1.4
            wave_color = QtGui.QColor("#CBD5E1")
            wave_w = 2.1
            dot_color = QtGui.QColor("#2563EB" if (self._online and self._auto_enabled) else "#94A3B8")

        p.setPen(QtGui.QPen(ring_color, ring_w))
        p.setBrush(bg)
        p.drawEllipse(rect)

        pomo_active = self._pomo_phase != "idle"
        cx = rect.center().x()
        cy = rect.center().y()

        brand_pm = get_brand_pixmap()
        if brand_pm is not None:
            icon_size = 34.0 if pomo_active else 38.0
            target = QtCore.QRectF(cx - icon_size / 2, cy - icon_size / 2, icon_size, icon_size)
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
            p.drawPixmap(target, brand_pm, QtCore.QRectF(brand_pm.rect()))
        else:
            base_y = cy + 8.5
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(dot_color)
            p.drawEllipse(QtCore.QPointF(cx, base_y), 2.8, 2.8)
            wave_pen = QtGui.QPen(wave_color, wave_w, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
            p.setPen(wave_pen)
            p.setBrush(QtCore.Qt.NoBrush)
            for r in (7.5, 12.5, 17.5):
                arc_rect = QtCore.QRectF(cx - r, base_y - r, r * 2, r * 2)
                p.drawArc(arc_rect, 45 * 16, 90 * 16)

        # 方案 A：外圈番茄时钟时间流动环 + 呼吸光点 + 环外底部小胶囊
        flow_r = ORB_DIAMETER / 2 + 6.0
        if pomo_active:
            flow_rect = QtCore.QRectF(cx - flow_r, cy - flow_r, flow_r * 2, flow_r * 2)
            if not self._pomo_running:
                track_pen = QtGui.QPen(QtGui.QColor("#CBD5E1"), 3.2, QtCore.Qt.DashLine, QtCore.Qt.RoundCap)
                c_main = QtGui.QColor("#64748B")
            elif self._pomo_phase == "focus":
                track_pen = QtGui.QPen(QtGui.QColor("#E2E8F0"), 3.2)
                c_main = QtGui.QColor("#F97316")
            else:
                track_pen = QtGui.QPen(QtGui.QColor("#E2E8F0"), 3.2)
                c_main = QtGui.QColor("#14B8A6")

            p.setPen(track_pen)
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawEllipse(flow_rect)

            span_deg = -360.0 * self._pomo_progress
            if abs(span_deg) > 0.5:
                p.setPen(QtGui.QPen(c_main, 3.2, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
                p.drawArc(flow_rect, int(90 * 16), int(span_deg * 16))

            end_deg = 90.0 - 360.0 * self._pomo_progress
            end_rad = math.radians(end_deg)
            bx = cx + flow_r * math.cos(end_rad)
            by = cy - flow_r * math.sin(end_rad)

            if self._pomo_running:
                tail_pen = QtGui.QPen(QtGui.QColor(255, 255, 255, 130), 1.9, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
                p.setPen(tail_pen)
                p.drawArc(flow_rect, int((end_deg + 4) * 16), int(18 * 16))

                pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
                halo = QtGui.QColor(c_main)
                halo.setAlpha(int(40 + 48 * pulse))
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(halo)
                halo_r = 5.4 + 2.2 * pulse
                p.drawEllipse(QtCore.QPointF(bx, by), halo_r, halo_r)

            p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.2))
            p.setBrush(c_main)
            p.drawEllipse(QtCore.QPointF(bx, by), 3.2, 3.2)

            if not self._pomo_running:
                pill = QtCore.QRectF(cx + 15, cy + 15, 16, 16)
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.4))
                p.setBrush(QtGui.QColor("#64748B"))
                p.drawEllipse(pill)
                p.setPen(QtCore.Qt.NoPen)
                p.setBrush(QtGui.QColor("#FFFFFF"))
                p.drawRect(QtCore.QRectF(pill.center().x() - 3, pill.center().y() - 3.5, 2, 7))
                p.drawRect(QtCore.QRectF(pill.center().x() + 1, pill.center().y() - 3.5, 2, 7))
            elif self._pomo_label:
                pw, ph = 38.0, 15.0
                pr = QtCore.QRectF(cx - pw / 2, cy + flow_r + 4.0, pw, ph)
                p.setPen(QtGui.QPen(QtGui.QColor("#E2E8F0"), 1.0))
                p.setBrush(QtGui.QColor("#FFFFFF"))
                p.drawRoundedRect(pr, 7.5, 7.5)
                font = QtGui.QFont(FONT_FAMILY)
                font.setPixelSize(9)
                font.setBold(True)
                p.setFont(font)
                p.setPen(QtGui.QColor("#EA580C" if self._pomo_phase == "focus" else "#0F766E"))
                p.drawText(pr, QtCore.Qt.AlignCenter, self._pomo_label)

        if self._has_shutdown:
            if pomo_active:
                ang = math.radians(42.0)
                sx = cx + (flow_r + 6.5) * math.cos(ang)
                sy = cy - (flow_r + 6.5) * math.sin(ang)
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.8))
                p.setBrush(QtGui.QColor("#FACC15"))
                p.drawEllipse(QtCore.QPointF(sx, sy), 4.8, 4.8)
                p.setPen(QtGui.QPen(QtGui.QColor("#B45309"), 1.1))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawEllipse(QtCore.QPointF(sx, sy), 4.8, 4.8)
            else:
                badge_x = rect.right() - 7
                badge_y = rect.top() + 7
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), 1.6))
                p.setBrush(QtGui.QColor("#F59E0B"))
                p.drawEllipse(QtCore.QPointF(badge_x, badge_y), 4.8, 4.8)


def build_tray_icon(
    online: bool,
    auto_enabled: bool,
    hotspot_state: HotspotState,
    has_shutdown: bool,
) -> QtGui.QIcon:
    """绘制多尺寸清晰的系统托盘状态图标（优先使用自定义 icon.png）。"""
    brand_pm = get_brand_pixmap()
    icon = QtGui.QIcon()
    for size in (16, 20, 24, 32, 48, 64):
        pixmap = QtGui.QPixmap(size, size)
        pixmap.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(pixmap)
        p.setRenderHint(QtGui.QPainter.Antialiasing)

        if brand_pm is not None:
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
            scaled = brand_pm.scaled(
                size, size, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation
            )
            ox = (size - scaled.width()) // 2
            oy = (size - scaled.height()) // 2
            p.drawPixmap(ox, oy, scaled)

            if hotspot_state == "On":
                br = max(2.4, size * 0.16)
                bx = size - br - 0.6
                by = size - br - 0.6
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), max(0.9, size * 0.055)))
                p.setBrush(QtGui.QColor("#10B981"))
                p.drawEllipse(QtCore.QPointF(bx, by), br, br)

            if has_shutdown:
                br = max(2.2, size * 0.145)
                bx = size - br - 0.6
                by = br + 0.6
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), max(0.9, size * 0.055)))
                p.setBrush(QtGui.QColor("#F59E0B"))
                p.drawEllipse(QtCore.QPointF(bx, by), br, br)
        else:
            pad = max(1.0, size * 0.08)
            rect = QtCore.QRectF(pad, pad, size - pad * 2, size - pad * 2)

            if hotspot_state == "On":
                bg = QtGui.QColor("#ECFDF5")
                ring_color = QtGui.QColor("#10B981")
                wave_color = QtGui.QColor("#059669")
                dot_color = QtGui.QColor("#059669")
            else:
                bg = QtGui.QColor("#FFFFFF")
                ring_color = QtGui.QColor("#94A3B8")
                wave_color = QtGui.QColor("#94A3B8")
                dot_color = QtGui.QColor("#2563EB" if (online and auto_enabled) else "#64748B")

            ring_w = max(1.2, size * 0.08)
            p.setPen(QtGui.QPen(ring_color, ring_w))
            p.setBrush(bg)
            p.drawEllipse(rect)

            cx = rect.center().x()
            base_y = rect.center().y() + size * 0.16

            dot_r = max(1.3, size * 0.085)
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(dot_color)
            p.drawEllipse(QtCore.QPointF(cx, base_y), dot_r, dot_r)

            wave_w = max(1.2, size * 0.085)
            p.setPen(QtGui.QPen(wave_color, wave_w, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap))
            p.setBrush(QtCore.Qt.NoBrush)
            for ratio in (0.18, 0.30):
                r = size * ratio
                arc_rect = QtCore.QRectF(cx - r, base_y - r, r * 2, r * 2)
                p.drawArc(arc_rect, 45 * 16, 90 * 16)

            if has_shutdown:
                br = max(2.2, size * 0.15)
                bx = size - br - 0.8
                by = br + 0.8
                p.setPen(QtGui.QPen(QtGui.QColor("#FFFFFF"), max(0.8, size * 0.05)))
                p.setBrush(QtGui.QColor("#F59E0B"))
                p.drawEllipse(QtCore.QPointF(bx, by), br, br)

        p.end()
        icon.addPixmap(pixmap)
    return icon


PANEL_CARD_WIDTH = 296
PANEL_CARD_HEIGHT = 296
PANEL_MARGIN = 12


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


class _ChevronComboBox(QtWidgets.QComboBox):
    """带矢量下拉箭头的圆角下拉框，避免 QSS 覆盖掉系统箭头。"""

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        super().paintEvent(event)
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        color = QtGui.QColor("#64748B" if self.isEnabled() else "#CBD5E1")
        pen = QtGui.QPen(color, 1.5)
        pen.setCapStyle(QtCore.Qt.RoundCap)
        pen.setJoinStyle(QtCore.Qt.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 12
        cy = self.height() / 2.0
        path = QtGui.QPainterPath()
        path.moveTo(cx - 3.5, cy - 1.5)
        path.lineTo(cx, cy + 2.0)
        path.lineTo(cx + 3.5, cy - 1.5)
        p.drawPath(path)
        p.end()


class UnifiedPanel(QtWidgets.QWidget):
    """统一固定尺寸（卡片 296×296）三页控制中心：快捷（滚轮） | 通用 | 策略。"""

    PAGE_QUICK = 0
    PAGE_GENERAL = 1
    PAGE_POLICY = 2
    PAGE_WIFI = 3
    PAGE_DEVICES = 4
    PAGE_POMO_CFG = 5

    closed = QtCore.pyqtSignal()
    wifiRuleSaved = QtCore.pyqtSignal()
    refreshDevicesRequested = QtCore.pyqtSignal()

    def __init__(self, show_orb_row: bool = True, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._was_active = False
        self._devices_return_tab = 0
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
        shadow.setBlurRadius(22)
        shadow.setOffset(0, 5)
        shadow.setColor(QtGui.QColor(15, 23, 42, 36))
        self.card.setGraphicsEffect(shadow)

        root = QtWidgets.QVBoxLayout(self.card)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(9)

        # === 统一顶栏：状态指示 + 连接设备胶囊 ===
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(6)
        self.dot_net = QtWidgets.QLabel("●")
        self.dot_net.setObjectName("StatusDot")
        hdr.addWidget(self.dot_net)
        self.lbl_status = QtWidgets.QLabel("检测中...")
        self.lbl_status.setObjectName("HeaderStatus")
        hdr.addWidget(self.lbl_status)
        hdr.addStretch(1)
        self.lbl_badge = QtWidgets.QPushButton("")
        self.lbl_badge.setObjectName("HeaderBadge")
        self.lbl_badge.setCursor(QtCore.Qt.PointingHandCursor)
        self.lbl_badge.setToolTip("点击查看已连接设备详情")
        self.lbl_badge.setFixedHeight(22)
        self.lbl_badge.hide()
        hdr.addWidget(self.lbl_badge)
        root.addLayout(hdr)

        # === 统一三段 TabBar：快捷 | 通用 | 策略 ===
        tab_bar = QtWidgets.QFrame()
        tab_bar.setObjectName("TabBar")
        tab_bar.setFixedHeight(32)
        tab_lay = QtWidgets.QHBoxLayout(tab_bar)
        tab_lay.setContentsMargins(3, 3, 3, 3)
        tab_lay.setSpacing(3)

        self._tab_group = QtWidgets.QButtonGroup(self)
        self._tab_group.setExclusive(True)

        self.btn_tab_quick = self._make_tab_btn("快捷", True)
        self.btn_tab_general = self._make_tab_btn("通用", False)
        self.btn_tab_policy = self._make_tab_btn("策略", False)
        for idx, btn in enumerate((self.btn_tab_quick, self.btn_tab_general, self.btn_tab_policy)):
            self._tab_group.addButton(btn, idx)
            tab_lay.addWidget(btn, 1)
        root.addWidget(tab_bar)

        # === 固定内容槽（6 页：快捷 / 通用 / 策略 / Wi-Fi 子页 / 设备详情子页 / 番茄设置子页） ===
        self.stack = QtWidgets.QStackedWidget()
        self.stack.addWidget(self._build_quick_page())
        self.stack.addWidget(self._build_general_page(show_orb_row))
        self.stack.addWidget(self._build_policy_page())
        self.stack.addWidget(self._build_wifi_subpage())
        self.stack.addWidget(self._build_devices_subpage())
        self.stack.addWidget(self._build_pomo_cfg_page())
        root.addWidget(self.stack, 1)

        self._tab_group.buttonClicked[int].connect(self.set_tab)
        self.lbl_badge.clicked.connect(self._open_devices_subpage)
        self.btn_cfg_wifi.clicked.connect(lambda: self.set_tab(self.PAGE_WIFI))
        self.btn_wifi_back.clicked.connect(lambda: self.set_tab(self.PAGE_POLICY))
        self.btn_wifi_save.clicked.connect(self._on_wifi_save_clicked)
        self.btn_devices_back.clicked.connect(lambda: self.set_tab(self._devices_return_tab))
        self.btn_devices_refresh.clicked.connect(self.refreshDevicesRequested.emit)
        self.btn_cfg_pomo.clicked.connect(lambda: self.set_tab(self.PAGE_POMO_CFG))
        self.btn_pomo_back.clicked.connect(lambda: self.set_tab(self.PAGE_QUICK))

        self._apply_styles()
        self.setFixedSize(
            PANEL_CARD_WIDTH + PANEL_MARGIN * 2,
            PANEL_CARD_HEIGHT + PANEL_MARGIN * 2,
        )

    def _make_tab_btn(self, text: str, checked: bool) -> QtWidgets.QPushButton:
        btn = QtWidgets.QPushButton(text)
        btn.setObjectName("TabBtn")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setFixedHeight(26)
        btn.setCursor(QtCore.Qt.PointingHandCursor)
        return btn

    def _make_time_spin(self, max_val: int, default_val: int) -> QtWidgets.QSpinBox:
        spin = QtWidgets.QSpinBox()
        spin.setObjectName("TimeSpin")
        spin.setRange(0, max_val)
        spin.setValue(default_val)
        spin.setWrapping(True)
        spin.setAlignment(QtCore.Qt.AlignCenter)
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setFixedSize(38, 28)
        return spin

    def _make_switch_row(
        self,
        text: str,
        switch: ToggleSwitch,
        tag: str = "",
        tooltip: str = "",
    ) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        lbl = QtWidgets.QLabel(text)
        lbl.setObjectName("SettingsItem")
        if tooltip:
            lbl.setToolTip(tooltip)
        row.addWidget(lbl)
        if tag:
            lbl_tag = QtWidgets.QLabel(tag)
            lbl_tag.setObjectName("SettingsTag")
            if tooltip:
                lbl_tag.setToolTip(tooltip)
            row.addWidget(lbl_tag)
        row.addStretch(1)
        row.addWidget(switch)
        return row

    def _make_divider(self, vertical: bool = False) -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("SettingsDivider")
        if vertical:
            line.setFixedWidth(1)
        else:
            line.setFixedHeight(1)
        return line

    def _build_quick_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        outer_lay = QtWidgets.QVBoxLayout(page)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)

        self.quick_scroll = QtWidgets.QScrollArea()
        self.quick_scroll.setObjectName("QuickScroll")
        self.quick_scroll.setWidgetResizable(True)
        self.quick_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.quick_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)

        host = QtWidgets.QWidget()
        host.setObjectName("QuickScrollHost")
        lay = QtWidgets.QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 6, 2)
        lay.setSpacing(9)

        # 热点卡片（极简：标题 + 可选策略说明 + 开启/关闭按钮）
        sec_hs = QtWidgets.QFrame()
        sec_hs.setObjectName("Section")
        hs_lay = QtWidgets.QVBoxLayout(sec_hs)
        hs_lay.setContentsMargins(12, 12, 12, 12)
        hs_lay.setSpacing(9)

        hs_top = QtWidgets.QHBoxLayout()
        hs_top.setSpacing(6)
        lbl_hs = QtWidgets.QLabel("移动热点")
        lbl_hs.setObjectName("SectionTitle")
        hs_top.addWidget(lbl_hs)
        hs_top.addStretch(1)
        self.lbl_hs_info = QtWidgets.QLabel("")
        self.lbl_hs_info.setObjectName("SubHint")
        self.lbl_hs_info.hide()
        hs_top.addWidget(self.lbl_hs_info)
        hs_lay.addLayout(hs_top)

        btn_row = QtWidgets.QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_open_hs = QtWidgets.QPushButton("开启")
        self.btn_open_hs.setObjectName("SoftBlueBtn")
        self.btn_open_hs.setFixedHeight(36)
        self.btn_open_hs.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_close_hs = QtWidgets.QPushButton("关闭")
        self.btn_close_hs.setObjectName("SoftRedBtn")
        self.btn_close_hs.setFixedHeight(36)
        self.btn_close_hs.setCursor(QtCore.Qt.PointingHandCursor)
        btn_row.addWidget(self.btn_open_hs, 1)
        btn_row.addWidget(self.btn_close_hs, 1)
        hs_lay.addLayout(btn_row)
        lay.addWidget(sec_hs)

        # 定时关机卡片（极简：标题 + 状态 + 时间输入与操作按钮）
        sec_sd = QtWidgets.QFrame()
        sec_sd.setObjectName("Section")
        sd_lay = QtWidgets.QVBoxLayout(sec_sd)
        sd_lay.setContentsMargins(12, 12, 12, 12)
        sd_lay.setSpacing(9)

        sd_top = QtWidgets.QHBoxLayout()
        lbl_sd = QtWidgets.QLabel("定时关机")
        lbl_sd.setObjectName("SectionTitle")
        sd_top.addWidget(lbl_sd)
        sd_top.addStretch(1)
        self.lbl_shutdown = QtWidgets.QLabel("未设定")
        self.lbl_shutdown.setObjectName("SubHint")
        sd_top.addWidget(self.lbl_shutdown)
        sd_lay.addLayout(sd_top)

        sd_row = QtWidgets.QHBoxLayout()
        sd_row.setSpacing(4)
        self.spin_hour = self._make_time_spin(23, 23)
        self.spin_hour.setFixedSize(40, 32)
        sd_row.addWidget(self.spin_hour)
        colon = QtWidgets.QLabel(":")
        colon.setObjectName("Colon")
        sd_row.addWidget(colon)
        self.spin_min = self._make_time_spin(59, 30)
        self.spin_min.setFixedSize(40, 32)
        sd_row.addWidget(self.spin_min)
        sd_row.addStretch(1)

        self.btn_set_sd = QtWidgets.QPushButton("设定")
        self.btn_set_sd.setObjectName("PrimaryBtn")
        self.btn_set_sd.setFixedSize(54, 32)
        self.btn_set_sd.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_cancel_sd = QtWidgets.QPushButton("取消")
        self.btn_cancel_sd.setObjectName("MutedBtn")
        self.btn_cancel_sd.setFixedSize(50, 32)
        self.btn_cancel_sd.setCursor(QtCore.Qt.PointingHandCursor)
        sd_row.addWidget(self.btn_set_sd)
        sd_row.addWidget(self.btn_cancel_sd)
        sd_lay.addLayout(sd_row)
        lay.addWidget(sec_sd)

        # 番茄时钟小卡片（滚轮下拉可见，与热点 / 关机样式统一）
        sec_pomo = QtWidgets.QFrame()
        sec_pomo.setObjectName("Section")
        pomo_lay = QtWidgets.QVBoxLayout(sec_pomo)
        pomo_lay.setContentsMargins(12, 12, 12, 15)
        pomo_lay.setSpacing(8)

        pomo_top = QtWidgets.QHBoxLayout()
        pomo_top.setSpacing(6)
        lbl_pomo = QtWidgets.QLabel("番茄时钟")
        lbl_pomo.setObjectName("SectionTitle")
        pomo_top.addWidget(lbl_pomo)
        self.btn_cfg_pomo = QtWidgets.QPushButton("设置 ›")
        self.btn_cfg_pomo.setObjectName("MiniLinkBtn")
        self.btn_cfg_pomo.setFixedHeight(18)
        self.btn_cfg_pomo.setCursor(QtCore.Qt.PointingHandCursor)
        pomo_top.addWidget(self.btn_cfg_pomo)
        pomo_top.addStretch(1)
        self.lbl_pomo_state = QtWidgets.QLabel("未开始")
        self.lbl_pomo_state.setObjectName("SubHint")
        pomo_top.addWidget(self.lbl_pomo_state)
        pomo_lay.addLayout(pomo_top)

        pomo_row = QtWidgets.QHBoxLayout()
        pomo_row.setSpacing(5)
        self.lbl_pomo_time = QtWidgets.QLabel("25:00")
        self.lbl_pomo_time.setObjectName("PomoTime")
        pomo_row.addWidget(self.lbl_pomo_time)
        pomo_row.addStretch(1)

        self.btn_pomo_toggle = QtWidgets.QPushButton("开始")
        self.btn_pomo_toggle.setObjectName("SoftOrangeBtn")
        self.btn_pomo_toggle.setFixedSize(54, 32)
        self.btn_pomo_toggle.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_pomo_skip = QtWidgets.QPushButton("跳过")
        self.btn_pomo_skip.setObjectName("MutedBtn")
        self.btn_pomo_skip.setFixedSize(46, 32)
        self.btn_pomo_skip.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_pomo_reset = QtWidgets.QPushButton("重置")
        self.btn_pomo_reset.setObjectName("MutedBtn")
        self.btn_pomo_reset.setFixedSize(46, 32)
        self.btn_pomo_reset.setCursor(QtCore.Qt.PointingHandCursor)
        pomo_row.addWidget(self.btn_pomo_toggle)
        pomo_row.addWidget(self.btn_pomo_skip)
        pomo_row.addWidget(self.btn_pomo_reset)
        pomo_lay.addLayout(pomo_row)

        self.pomo_bar = QtWidgets.QProgressBar()
        self.pomo_bar.setObjectName("PomoBar")
        self.pomo_bar.setRange(0, 1000)
        self.pomo_bar.setValue(0)
        self.pomo_bar.setTextVisible(False)
        self.pomo_bar.setFixedHeight(4)
        pomo_lay.addWidget(self.pomo_bar)

        lay.addWidget(sec_pomo)
        lay.addStretch(1)

        self.quick_scroll.setWidget(host)
        outer_lay.addWidget(self.quick_scroll, 1)
        return page

    def _build_general_page(self, show_orb_row: bool) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        sec = QtWidgets.QFrame()
        sec.setObjectName("Section")
        sec_lay = QtWidgets.QVBoxLayout(sec)
        sec_lay.setContentsMargins(14, 14, 14, 14)
        sec_lay.setSpacing(12)

        if show_orb_row:
            self.switch_show_orb = ToggleSwitch(False)
            sec_lay.addLayout(self._make_switch_row("显示桌面悬浮球", self.switch_show_orb))
            sec_lay.addWidget(self._make_divider())
        else:
            self.switch_show_orb = ToggleSwitch(True)

        self.switch_autostart = ToggleSwitch(False)
        sec_lay.addLayout(self._make_switch_row("开机自启动", self.switch_autostart))
        sec_lay.addWidget(self._make_divider())
        self.switch_sound = ToggleSwitch(True)
        sec_lay.addLayout(self._make_switch_row("操作提示音", self.switch_sound))
        lay.addWidget(sec)

        lay.addStretch(1)
        self.lbl_general_note = QtWidgets.QLabel("")
        self.lbl_general_note.setObjectName("FootHint")
        self.lbl_general_note.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_general_note.hide()
        lay.addWidget(self.lbl_general_note)

        self.btn_exit = QtWidgets.QPushButton("退出程序")
        self.btn_exit.setObjectName("DangerItemBtn")
        self.btn_exit.setFixedHeight(38)
        self.btn_exit.setCursor(QtCore.Qt.PointingHandCursor)
        lay.addWidget(self.btn_exit)
        return page

    def _build_policy_page(self) -> QtWidgets.QWidget:
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)

        # 热点策略卡片
        sec_hs = QtWidgets.QFrame()
        sec_hs.setObjectName("Section")
        hs_lay = QtWidgets.QVBoxLayout(sec_hs)
        hs_lay.setContentsMargins(12, 8, 12, 8)
        hs_lay.setSpacing(6)

        self.switch_auto = ToggleSwitch(True)
        hs_lay.addLayout(self._make_switch_row("联网自动开热点", self.switch_auto))

        rule_row = QtWidgets.QHBoxLayout()
        rule_row.setSpacing(6)
        self.rule_lbl = QtWidgets.QLabel("触发条件")
        self.rule_lbl.setObjectName("SettingsItem")
        rule_row.addWidget(self.rule_lbl)
        self.btn_cfg_wifi = QtWidgets.QPushButton("配置 ›")
        self.btn_cfg_wifi.setObjectName("MiniLinkBtn")
        self.btn_cfg_wifi.setFixedHeight(20)
        self.btn_cfg_wifi.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_cfg_wifi.setToolTip("配置允许自动开热点的 Wi-Fi 列表")
        self.btn_cfg_wifi.hide()
        rule_row.addWidget(self.btn_cfg_wifi)
        rule_row.addStretch(1)
        self.combo_rule = _ChevronComboBox()
        self.combo_rule.addItem("全部网络", "all")
        self.combo_rule.addItem("仅插网线时", "ethernet_only")
        self.combo_rule.addItem("仅指定 Wi-Fi", "ssid_list")
        self.combo_rule.setFixedSize(124, 24)
        rule_row.addWidget(self.combo_rule)
        hs_lay.addLayout(rule_row)

        hs_lay.addWidget(self._make_divider())
        self.switch_battery = ToggleSwitch(True)
        hs_lay.addLayout(
            self._make_switch_row(
                "低电自动关",
                self.switch_battery,
                tag="≤20%",
                tooltip="电量低于或等于 20% 时自动关闭热点",
            )
        )
        self.switch_idle = ToggleSwitch(True)
        hs_lay.addLayout(
            self._make_switch_row(
                "无设备自动关",
                self.switch_idle,
                tag="15分钟",
                tooltip="连续 15 分钟无设备连接时自动关闭热点",
            )
        )
        lay.addWidget(sec_hs)

        # 关机顺延卡片（左右双列，保持三页同高）
        sec_sd = QtWidgets.QFrame()
        sec_sd.setObjectName("Section")
        sd_outer = QtWidgets.QVBoxLayout(sec_sd)
        sd_outer.setContentsMargins(12, 7, 12, 8)
        sd_outer.setSpacing(5)

        lbl_sd = QtWidgets.QLabel("关机顺延")
        lbl_sd.setObjectName("SectionTitle")
        sd_outer.addWidget(lbl_sd)

        col_row = QtWidgets.QHBoxLayout()
        col_row.setSpacing(10)

        left_box = QtWidgets.QHBoxLayout()
        left_box.setSpacing(6)
        lbl_fs = QtWidgets.QLabel("全屏")
        lbl_fs.setObjectName("ItemCompact")
        lbl_fs.setToolTip("前台有全屏应用时自动顺延定时关机")
        self.switch_fullscreen = ToggleSwitch(True)
        left_box.addWidget(lbl_fs)
        left_box.addStretch(1)
        left_box.addWidget(self.switch_fullscreen)
        col_row.addLayout(left_box, 1)

        vline = self._make_divider(vertical=True)
        vline.setFixedHeight(18)
        col_row.addWidget(vline)

        right_box = QtWidgets.QHBoxLayout()
        right_box.setSpacing(6)
        lbl_mt = QtWidgets.QLabel("会议")
        lbl_mt.setObjectName("ItemCompact")
        lbl_mt.setToolTip("检测到会议软件运行时自动顺延定时关机")
        self.switch_meeting = ToggleSwitch(False)
        right_box.addWidget(lbl_mt)
        right_box.addStretch(1)
        right_box.addWidget(self.switch_meeting)
        col_row.addLayout(right_box, 1)

        sd_outer.addLayout(col_row)
        lay.addWidget(sec_sd)
        return page

    def _build_wifi_subpage(self) -> QtWidgets.QWidget:
        """选「仅指定 Wi-Fi」时在固定尺寸内切换子视图，不改变窗口大小。"""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(5)

        sec = QtWidgets.QFrame()
        sec.setObjectName("Section")
        sec_lay = QtWidgets.QVBoxLayout(sec)
        sec_lay.setContentsMargins(12, 7, 12, 8)
        sec_lay.setSpacing(3)

        sub_hdr = QtWidgets.QHBoxLayout()
        self.btn_wifi_back = QtWidgets.QPushButton("‹ 返回策略")
        self.btn_wifi_back.setObjectName("BackBtn")
        self.btn_wifi_back.setFixedHeight(20)
        self.btn_wifi_back.setCursor(QtCore.Qt.PointingHandCursor)
        sub_hdr.addWidget(self.btn_wifi_back)
        sub_hdr.addStretch(1)
        lbl_mode = QtWidgets.QLabel("仅指定 Wi-Fi")
        lbl_mode.setObjectName("AccentHint")
        sub_hdr.addWidget(lbl_mode)
        sec_lay.addLayout(sub_hdr)

        sec_lay.addWidget(self._make_divider())

        lbl_allow = QtWidgets.QLabel("允许自动开热点的 Wi-Fi")
        lbl_allow.setObjectName("ItemCompact")
        sec_lay.addWidget(lbl_allow)
        self.edit_ssids = QtWidgets.QLineEdit()
        self.edit_ssids.setPlaceholderText("多个用逗号分隔，如 Office, Lab")
        self.edit_ssids.setFixedHeight(25)
        sec_lay.addWidget(self.edit_ssids)

        sec_lay.addSpacing(2)
        lbl_ex = QtWidgets.QLabel("排除前缀")
        lbl_ex.setObjectName("ItemCompact")
        sec_lay.addWidget(lbl_ex)
        self.edit_exclude = QtWidgets.QLineEdit()
        self.edit_exclude.setPlaceholderText("如 iPhone, HUAWEI")
        self.edit_exclude.setFixedHeight(25)
        sec_lay.addWidget(self.edit_exclude)

        lay.addWidget(sec)
        lay.addStretch(1)
        self.lbl_wifi_note = QtWidgets.QLabel("保存后立即按新规则重新判断")
        self.lbl_wifi_note.setObjectName("FootHint")
        self.lbl_wifi_note.setAlignment(QtCore.Qt.AlignCenter)
        lay.addWidget(self.lbl_wifi_note)
        lay.addStretch(1)

        self.btn_wifi_save = QtWidgets.QPushButton("保存规则")
        self.btn_wifi_save.setObjectName("PrimaryBtn")
        self.btn_wifi_save.setFixedHeight(34)
        self.btn_wifi_save.setCursor(QtCore.Qt.PointingHandCursor)
        lay.addWidget(self.btn_wifi_save)
        return page

    def _build_devices_subpage(self) -> QtWidgets.QWidget:
        """已连接设备详情子页（固定尺寸内滚动显示设备名 / IP / MAC）。"""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        sec = QtWidgets.QFrame()
        sec.setObjectName("Section")
        sec_lay = QtWidgets.QVBoxLayout(sec)
        sec_lay.setContentsMargins(10, 8, 10, 8)
        sec_lay.setSpacing(6)

        sub_hdr = QtWidgets.QHBoxLayout()
        sub_hdr.setSpacing(6)
        self.btn_devices_back = QtWidgets.QPushButton("‹ 返回")
        self.btn_devices_back.setObjectName("BackBtn")
        self.btn_devices_back.setFixedHeight(20)
        self.btn_devices_back.setCursor(QtCore.Qt.PointingHandCursor)
        sub_hdr.addWidget(self.btn_devices_back)
        sub_hdr.addStretch(1)
        self.lbl_devices_count = QtWidgets.QLabel("0 台已连接")
        self.lbl_devices_count.setObjectName("SubHint")
        sub_hdr.addWidget(self.lbl_devices_count)
        self.btn_devices_refresh = QtWidgets.QPushButton("刷新")
        self.btn_devices_refresh.setObjectName("MiniLinkBtn")
        self.btn_devices_refresh.setFixedHeight(20)
        self.btn_devices_refresh.setCursor(QtCore.Qt.PointingHandCursor)
        sub_hdr.addWidget(self.btn_devices_refresh)
        sec_lay.addLayout(sub_hdr)

        sec_lay.addWidget(self._make_divider())

        self.devices_scroll = QtWidgets.QScrollArea()
        self.devices_scroll.setObjectName("DeviceScroll")
        self.devices_scroll.setWidgetResizable(True)
        self.devices_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.devices_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)

        self._devices_container = QtWidgets.QWidget()
        self._devices_container.setObjectName("DeviceListHost")
        self._devices_list_lay = QtWidgets.QVBoxLayout(self._devices_container)
        self._devices_list_lay.setContentsMargins(0, 2, 2, 2)
        self._devices_list_lay.setSpacing(6)
        self.devices_scroll.setWidget(self._devices_container)
        sec_lay.addWidget(self.devices_scroll, 1)

        lay.addWidget(sec, 1)
        self.set_devices([], False)
        return page

    def _open_devices_subpage(self) -> None:
        cur = self.stack.currentIndex()
        if cur in (0, 1, 2):
            self._devices_return_tab = cur
        self.set_tab(self.PAGE_DEVICES)

    def _make_pomo_spin(self, min_val: int, max_val: int, val: int) -> QtWidgets.QSpinBox:
        spin = QtWidgets.QSpinBox()
        spin.setObjectName("PomoSpin")
        spin.setRange(min_val, max_val)
        spin.setValue(val)
        spin.setAlignment(QtCore.Qt.AlignCenter)
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setFixedSize(44, 24)
        return spin

    def _build_pomo_cfg_page(self) -> QtWidgets.QWidget:
        """番茄时钟参数设置子页（同尺寸卡片内切换）。"""
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        sec = QtWidgets.QFrame()
        sec.setObjectName("Section")
        sec_lay = QtWidgets.QVBoxLayout(sec)
        sec_lay.setContentsMargins(14, 10, 14, 10)
        sec_lay.setSpacing(6)

        sub_hdr = QtWidgets.QHBoxLayout()
        self.btn_pomo_back = QtWidgets.QPushButton("‹ 返回")
        self.btn_pomo_back.setObjectName("BackBtn")
        self.btn_pomo_back.setFixedHeight(20)
        self.btn_pomo_back.setCursor(QtCore.Qt.PointingHandCursor)
        sub_hdr.addWidget(self.btn_pomo_back)
        sub_hdr.addStretch(1)
        lbl_title = QtWidgets.QLabel("番茄设置")
        lbl_title.setObjectName("SectionTitle")
        sub_hdr.addWidget(lbl_title)
        sub_hdr.addStretch(1)
        self.lbl_pomo_today = QtWidgets.QLabel("今日 0")
        self.lbl_pomo_today.setObjectName("SubHint")
        sub_hdr.addWidget(self.lbl_pomo_today)
        sec_lay.addLayout(sub_hdr)

        sec_lay.addWidget(self._make_divider())

        def add_spin_row(label: str, spin: QtWidgets.QSpinBox, unit: str) -> None:
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(6)
            lbl = QtWidgets.QLabel(label)
            lbl.setObjectName("ItemCompact")
            row.addWidget(lbl)
            row.addStretch(1)
            row.addWidget(spin)
            u = QtWidgets.QLabel(unit)
            u.setObjectName("SettingsTag")
            u.setFixedWidth(26)
            row.addWidget(u)
            sec_lay.addLayout(row)

        self.spin_pomo_focus = self._make_pomo_spin(1, 180, 25)
        add_spin_row("专注时长", self.spin_pomo_focus, "分钟")
        sec_lay.addWidget(self._make_divider())
        self.spin_pomo_short = self._make_pomo_spin(1, 60, 5)
        add_spin_row("短休时长", self.spin_pomo_short, "分钟")
        sec_lay.addWidget(self._make_divider())
        self.spin_pomo_long = self._make_pomo_spin(1, 90, 15)
        add_spin_row("长休时长", self.spin_pomo_long, "分钟")
        sec_lay.addWidget(self._make_divider())
        self.spin_pomo_rounds = self._make_pomo_spin(1, 12, 4)
        add_spin_row("长休周期", self.spin_pomo_rounds, "轮")
        sec_lay.addWidget(self._make_divider())
        auto_row = QtWidgets.QHBoxLayout()
        auto_lbl = QtWidgets.QLabel("自动进入下一段")
        auto_lbl.setObjectName("ItemCompact")
        auto_row.addWidget(auto_lbl)
        auto_row.addStretch(1)
        self.switch_pomo_auto = ToggleSwitch(False)
        auto_row.addWidget(self.switch_pomo_auto)
        sec_lay.addLayout(auto_row)

        lay.addWidget(sec, 1)
        return page
        self.refreshDevicesRequested.emit()

    def set_devices(self, devices: list[HotspotClient], hotspot_on: bool) -> None:
        while self._devices_list_lay.count():
            item = self._devices_list_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not hotspot_on:
            self.lbl_devices_count.setText("热点未开启")
            empty = QtWidgets.QLabel("热点未开启")
            empty.setObjectName("FootHint")
            empty.setAlignment(QtCore.Qt.AlignCenter)
            self._devices_list_lay.addStretch(1)
            self._devices_list_lay.addWidget(empty)
            self._devices_list_lay.addStretch(1)
            return

        self.lbl_devices_count.setText(f"{len(devices)} 台已连接")
        if not devices:
            empty = QtWidgets.QLabel("当前没有设备连接")
            empty.setObjectName("FootHint")
            empty.setAlignment(QtCore.Qt.AlignCenter)
            self._devices_list_lay.addStretch(1)
            self._devices_list_lay.addWidget(empty)
            self._devices_list_lay.addStretch(1)
            return

        for dev in devices:
            row = QtWidgets.QPushButton()
            row.setObjectName("DeviceRow")
            row.setCursor(QtCore.Qt.PointingHandCursor)
            row.setFixedHeight(42)
            copy_val = dev.ip or dev.mac
            row.setToolTip(f"名称：{dev.name}\nIP：{dev.ip or '-'}\nMAC：{dev.mac or '-'}\n点击复制 {copy_val}")
            row_lay = QtWidgets.QVBoxLayout(row)
            row_lay.setContentsMargins(9, 5, 9, 5)
            row_lay.setSpacing(1)

            top = QtWidgets.QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(6)
            lbl_name = QtWidgets.QLabel(dev.name)
            lbl_name.setObjectName("DeviceName")
            lbl_name.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Preferred)
            top.addWidget(lbl_name, 1)
            if dev.ip:
                lbl_ip = QtWidgets.QLabel(dev.ip)
                lbl_ip.setObjectName("DeviceIP")
                top.addWidget(lbl_ip)
            row_lay.addLayout(top)

            if dev.mac:
                lbl_mac = QtWidgets.QLabel(dev.mac)
                lbl_mac.setObjectName("DeviceMac")
                row_lay.addWidget(lbl_mac)

            if copy_val:
                row.clicked.connect(lambda _checked=False, val=copy_val: self._copy_device_value(val))
            self._devices_list_lay.addWidget(row)
        self._devices_list_lay.addStretch(1)

    def _copy_device_value(self, value: str) -> None:
        cb = QtWidgets.QApplication.clipboard()
        if cb is not None:
            cb.setText(value)
        self.lbl_devices_count.setText("已复制")
        QtCore.QTimer.singleShot(
            1200,
            lambda: self.lbl_devices_count.setText(
                f"{self._device_card_count()} 台已连接"
            ),
        )

    def _device_card_count(self) -> int:
        count = 0
        for i in range(self._devices_list_lay.count()):
            w = self._devices_list_lay.itemAt(i).widget()
            if isinstance(w, QtWidgets.QPushButton) and w.objectName() == "DeviceRow":
                count += 1
        return count

    def _on_wifi_save_clicked(self) -> None:
        self.wifiRuleSaved.emit()
        self.set_tab(2)

    def current_tab(self) -> int:
        return self.stack.currentIndex()

    def set_tab(self, index: int) -> None:
        idx = max(0, min(self.PAGE_POMO_CFG, index))
        self.stack.setCurrentIndex(idx)
        if idx == self.PAGE_WIFI:
            tab_active = self.PAGE_POLICY
        elif idx == self.PAGE_DEVICES:
            tab_active = self._devices_return_tab
        elif idx == self.PAGE_POMO_CFG:
            tab_active = self.PAGE_QUICK
        else:
            tab_active = idx
        self.btn_tab_quick.setChecked(tab_active == self.PAGE_QUICK)
        self.btn_tab_general.setChecked(tab_active == self.PAGE_GENERAL)
        self.btn_tab_policy.setChecked(tab_active == self.PAGE_POLICY)
        if idx == self.PAGE_GENERAL:
            self.lbl_general_note.setText("")
            self.lbl_general_note.hide()
        elif idx == self.PAGE_WIFI:
            self.lbl_wifi_note.setText("保存后立即按新规则重新判断")

    def set_rule_enabled(self, enabled: bool) -> None:
        self.rule_lbl.setEnabled(enabled)
        self.btn_cfg_wifi.setEnabled(enabled)
        self.combo_rule.setEnabled(enabled)
        self.edit_ssids.setEnabled(enabled)
        self.edit_exclude.setEnabled(enabled)
        self.btn_wifi_save.setEnabled(enabled)

    def set_wifi_config_visible(self, visible: bool) -> None:
        self.btn_cfg_wifi.setVisible(visible)

    def set_hint(self, text: str) -> None:
        idx = self.stack.currentIndex()
        if idx == 1:
            if text:
                self.lbl_general_note.setText(text)
                self.lbl_general_note.show()
            else:
                self.lbl_general_note.hide()
        elif idx == 3 and text:
            self.lbl_wifi_note.setText(text)

    def show_at(self, global_pos: QtCore.QPoint, tab: int = 1) -> None:
        self._was_active = False
        self.set_tab(tab)
        pw, ph = self.width(), self.height()
        screen = QtWidgets.QApplication.desktop().availableGeometry(global_pos)
        px = global_pos.x() - pw // 2
        if global_pos.y() > screen.bottom():
            py = screen.bottom() - ph - 26
        else:
            py = global_pos.y() - ph - 20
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
            if cur == self.PAGE_WIFI:
                self.set_tab(self.PAGE_POLICY)
            elif cur == self.PAGE_DEVICES:
                self.set_tab(self._devices_return_tab)
            elif cur == self.PAGE_POMO_CFG:
                self.set_tab(self.PAGE_QUICK)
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
                border: 1px solid #E2E8F0;
                border-radius: 16px;
            }}
            QFrame#Section {{
                background-color: #F8FAFC;
                border: 1px solid #F1F5F9;
                border-radius: 12px;
            }}
            QFrame#SettingsDivider {{
                background-color: #EAEEF4;
                border: none;
            }}
            QLabel#StatusDot {{
                font-size: 9px;
                color: #94A3B8;
            }}
            QLabel#HeaderStatus {{
                font-size: 12px;
                font-weight: 600;
                color: #0F172A;
            }}
            QPushButton#HeaderBadge {{
                font-size: 11px;
                color: #2563EB;
                background-color: #EFF6FF;
                border: none;
                border-radius: 11px;
                padding: 0 9px;
                outline: none;
            }}
            QPushButton#HeaderBadge:hover {{
                background-color: #DBEAFE;
            }}
            QScrollArea#DeviceScroll, QWidget#DeviceListHost,
            QScrollArea#QuickScroll, QWidget#QuickScrollHost {{
                background-color: transparent;
                border: none;
            }}
            QScrollArea#DeviceScroll QScrollBar:vertical,
            QScrollArea#QuickScroll QScrollBar:vertical {{
                background: transparent;
                width: 4px;
                margin: 2px 0;
            }}
            QScrollArea#DeviceScroll QScrollBar::handle:vertical,
            QScrollArea#QuickScroll QScrollBar::handle:vertical {{
                background: #CBD5E1;
                border-radius: 2px;
                min-height: 20px;
            }}
            QScrollArea#DeviceScroll QScrollBar::add-line:vertical,
            QScrollArea#DeviceScroll QScrollBar::sub-line:vertical,
            QScrollArea#QuickScroll QScrollBar::add-line:vertical,
            QScrollArea#QuickScroll QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QPushButton#DeviceRow {{
                background-color: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 9px;
                text-align: left;
                outline: none;
            }}
            QPushButton#DeviceRow:hover {{
                border: 1px solid #BFDBFE;
                background-color: #F8FBFF;
            }}
            QLabel#DeviceName {{
                font-size: 12px;
                font-weight: 600;
                color: #0F172A;
            }}
            QLabel#DeviceIP {{
                font-size: 11px;
                color: #475569;
            }}
            QLabel#DeviceMac {{
                font-size: 10px;
                color: #94A3B8;
            }}
            QFrame#TabBar {{
                background-color: #F1F5F9;
                border-radius: 10px;
            }}
            QPushButton#TabBtn {{
                background-color: transparent;
                color: #64748B;
                border: 1px solid transparent;
                border-radius: 7px;
                font-size: 12px;
                font-weight: 500;
                outline: none;
            }}
            QPushButton#TabBtn:hover {{
                color: #0F172A;
            }}
            QPushButton#TabBtn:checked {{
                background-color: #FFFFFF;
                color: #0F172A;
                font-weight: 600;
                border: 1px solid #E2E8F0;
            }}
            QLabel#SectionTitle {{
                font-size: 12px;
                font-weight: 600;
                color: #334155;
            }}
            QLabel#SettingsItem {{
                font-size: 13px;
                color: #0F172A;
            }}
            QLabel#SettingsItem:disabled {{
                color: #94A3B8;
            }}
            QLabel#ItemCompact {{
                font-size: 12px;
                color: #0F172A;
            }}
            QLabel#SettingsTag {{
                font-size: 11px;
                color: #94A3B8;
                padding-top: 1px;
            }}
            QLabel#SubHint {{
                font-size: 11px;
                color: #94A3B8;
            }}
            QLabel#AccentHint {{
                font-size: 11px;
                font-weight: 600;
                color: #2563EB;
            }}
            QLabel#FootHint {{
                font-size: 11px;
                color: #94A3B8;
            }}
            QLabel#Colon {{
                font-size: 13px;
                font-weight: bold;
                color: #64748B;
            }}
            QPushButton#SoftBlueBtn {{
                background-color: #EFF6FF;
                color: #2563EB;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#SoftBlueBtn:hover {{
                background-color: #DBEAFE;
            }}
            QLabel#PomoTime {{
                font-size: 16px;
                font-weight: 700;
                color: #0F172A;
            }}
            QProgressBar#PomoBar {{
                background-color: #E2E8F0;
                border: none;
                border-radius: 2px;
            }}
            QProgressBar#PomoBar::chunk {{
                background-color: #F97316;
                border-radius: 2px;
            }}
            QPushButton#SoftOrangeBtn {{
                background-color: #FFF7ED;
                color: #EA580C;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#SoftOrangeBtn:hover {{
                background-color: #FFEDD5;
            }}
            QPushButton#SoftTealBtn {{
                background-color: #F0FDFA;
                color: #0F766E;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#SoftTealBtn:hover {{
                background-color: #CCFBF1;
            }}
            QSpinBox#PomoSpin {{
                background-color: #FFFFFF;
                color: #0F172A;
                border: 1px solid #CBD5E1;
                border-radius: 7px;
                font-size: 12px;
                padding: 0px;
            }}
            QSpinBox#PomoSpin:hover {{
                border: 1px solid #94A3B8;
            }}
            QSpinBox#PomoSpin:focus {{
                border: 1px solid #2563EB;
            }}
            QPushButton#SoftRedBtn {{
                background-color: #FEF2F2;
                color: #DC2626;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                font-weight: 600;
                outline: none;
            }}
            QPushButton#SoftRedBtn:hover {{
                background-color: #FEE2E2;
            }}
            QPushButton#PrimaryBtn {{
                background-color: #2563EB;
                color: #FFFFFF;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                font-weight: 500;
                outline: none;
            }}
            QPushButton#PrimaryBtn:hover {{
                background-color: #1D4ED8;
            }}
            QPushButton#PrimaryBtn:disabled {{
                background-color: #CBD5E1;
                color: #F8FAFC;
            }}
            QPushButton#MutedBtn {{
                background-color: #E2E8F0;
                color: #475569;
                border: none;
                border-radius: 9px;
                font-size: 12px;
                outline: none;
            }}
            QPushButton#MutedBtn:hover {{
                background-color: #CBD5E1;
                color: #0F172A;
            }}
            QPushButton#ChipBtn {{
                background-color: #FFFFFF;
                color: #475569;
                border: 1px solid #E2E8F0;
                border-radius: 7px;
                font-size: 11px;
                outline: none;
            }}
            QPushButton#ChipBtn:hover {{
                background-color: #EFF6FF;
                border: 1px solid #BFDBFE;
                color: #2563EB;
            }}
            QPushButton#BackBtn {{
                background-color: transparent;
                color: #475569;
                border: none;
                border-radius: 6px;
                font-size: 12px;
                font-weight: 600;
                padding: 0 3px;
                outline: none;
            }}
            QPushButton#BackBtn:hover {{
                color: #2563EB;
                background-color: #EFF6FF;
            }}
            QPushButton#MiniLinkBtn {{
                background-color: transparent;
                color: #2563EB;
                border: none;
                border-radius: 4px;
                font-size: 11px;
                font-weight: 500;
                padding: 0 3px;
                outline: none;
            }}
            QPushButton#MiniLinkBtn:hover {{
                background-color: #EFF6FF;
            }}
            QPushButton#MiniLinkBtn:disabled {{
                color: #94A3B8;
            }}
            QPushButton#DangerItemBtn {{
                background-color: #F8FAFC;
                color: #DC2626;
                border: 1px solid #FEE2E2;
                border-radius: 10px;
                font-size: 12px;
                font-weight: 500;
                outline: none;
            }}
            QPushButton#DangerItemBtn:hover {{
                background-color: #FEF2F2;
                border: 1px solid #FECACA;
            }}
            QSpinBox#TimeSpin {{
                background-color: #FFFFFF;
                color: #0F172A;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                font-size: 13px;
                padding: 0px;
            }}
            QSpinBox#TimeSpin:hover {{
                border: 1px solid #94A3B8;
            }}
            QSpinBox#TimeSpin:focus {{
                border: 1px solid #2563EB;
            }}
            QComboBox {{
                background-color: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                padding: 0 22px 0 8px;
                font-size: 12px;
                color: #0F172A;
            }}
            QComboBox:focus {{
                border: 1px solid #2563EB;
            }}
            QComboBox:disabled {{
                background-color: #F1F5F9;
                border: 1px solid #E2E8F0;
                color: #94A3B8;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 22px;
                background: transparent;
            }}
            QComboBox::down-arrow {{
                image: none;
                border: none;
                width: 0px;
                height: 0px;
            }}
            QComboBox QAbstractItemView {{
                background-color: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 3px;
                outline: none;
                selection-background-color: #EFF6FF;
                selection-color: #2563EB;
            }}
            QLineEdit {{
                background-color: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                padding: 0 8px;
                font-size: 12px;
                color: #0F172A;
            }}
            QLineEdit:focus {{
                border: 1px solid #2563EB;
            }}
            QLineEdit:disabled {{
                background-color: #F1F5F9;
                border: 1px solid #E2E8F0;
                color: #94A3B8;
            }}
            """
        )

class SignalBridge(QtCore.QObject):
    """线程安全信号桥，将后台结果传回主线程刷新 UI。"""

    messageSignal = QtCore.pyqtSignal(str)
    stateChangedSignal = QtCore.pyqtSignal()
    soundSignal = QtCore.pyqtSignal(str)


class DesktopWidgetApp:
    """应用控制器：串联悬浮圆圈、展开面板与后台监测任务。"""

    def __init__(self, mutex_handle: int | None = None) -> None:
        QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_EnableHighDpiScaling, True)
        QtWidgets.QApplication.setAttribute(QtCore.Qt.AA_UseHighDpiPixmaps, True)
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        self.app.setQuitOnLastWindowClosed(False)
        app_icon = build_app_icon()
        if not app_icon.isNull():
            self.app.setWindowIcon(app_icon)

        self._mutex_handle = mutex_handle
        self._ipc_server: QtNetwork.QLocalServer | None = None
        self._setup_ipc_server()

        self.config = self._load_config()
        self.running = True
        self.is_expanded = False
        self.tray_available = QtWidgets.QSystemTrayIcon.isSystemTrayAvailable()
        self.show_orb = bool(self.config.get("show_orb", False)) if self.tray_available else True

        self.internet_online = False
        self.hotspot_state: HotspotState = "Unknown"
        self.auto_enabled = bool(self.config.get("auto_hotspot", True))
        self.shutdown_target: datetime | None = None
        # 清理旧版本遗留的系统级关机计划（避免 Windows 弹提醒或意外关机）
        abort_system_shutdown()

        self._hotspot_busy = False
        self._poll_busy = False
        self._manual_suppressed = False
        self._last_auto_attempt = 0.0
        self._last_hotspot_poll = 0.0
        self._wake_event = threading.Event()
        self._tray_icon_key: tuple[bool, bool, HotspotState, bool] | None = None
        self._lock = threading.Lock()

        # 智能策略运行状态
        self.hotspot_clients = 0
        self.hotspot_clients_detail: list[HotspotClient] = []
        self.hotspot_on_since: datetime | None = None
        self._hotspot_idle_since: float | None = None
        self._battery_low_active = False
        self._last_auto_off_reason = ""
        self._current_ssid = ""
        self._is_ethernet = False
        self._prev_auto_target_online: bool | None = None
        self._shutdown_defer_count = 0
        self._shutdown_defer_reason = ""

        self.sound = SoundPlayer(enabled=bool(self.config.get("sound_enabled", True)))
        self.pomodoro = PomodoroTimer(
            config=PomodoroConfig(
                focus_min=int(self.config.get("pomodoro_focus_min", 25)),
                short_break_min=int(self.config.get("pomodoro_short_break_min", 5)),
                long_break_min=int(self.config.get("pomodoro_long_break_min", 15)),
                rounds_before_long=int(self.config.get("pomodoro_rounds_before_long", 4)),
                auto_next=bool(self.config.get("pomodoro_auto_next", False)),
            ),
            completed_today=int(self.config.get("pomodoro_completed_today", 0)),
            completed_date=str(self.config.get("pomodoro_completed_date", "")),
        )
        self._pomo_style_key: tuple[PomodoroPhase, bool] | None = None
        self._pulse_phase = 0.0

        self.bridge = SignalBridge()
        self.bridge.messageSignal.connect(self._set_message)
        self.bridge.stateChangedSignal.connect(self._sync_ui)
        self.bridge.soundSignal.connect(self.sound.play)

        self.orb = FloatingOrb()
        self.panel = UnifiedPanel(show_orb_row=self.tray_available)
        self.tray: QtWidgets.QSystemTrayIcon | None = None

        # 仅在番茄运行且悬浮球可见时启用轻量光点呼吸动画（空闲零开销）
        self._orb_anim_timer = QtCore.QTimer()
        self._orb_anim_timer.setInterval(90)
        self._orb_anim_timer.timeout.connect(self._on_orb_anim_tick)

        self._init_ui_state()
        self._bind_events()
        self._place_initial_orb()
        if self.tray_available:
            self._setup_tray()
        self._sync_ui()
        if self.show_orb:
            self.orb.show()

        self._net_listener = NetworkChangeListener(self._wake_event.set)
        self._net_listener.start()

        self._monitor_thread = threading.Thread(target=self._monitor_loop, daemon=True)
        self._monitor_thread.start()

        self._ui_timer = QtCore.QTimer()
        self._ui_timer.timeout.connect(self._sync_ui)
        self._ui_timer.start(1000)

        self._startup_sound_retries = 0
        QtCore.QTimer.singleShot(250, self._play_startup_sound)

    def _play_startup_sound(self) -> None:
        if not self.running or not self.sound.enabled:
            return
        effect = self.sound._effects.get("startup")
        if effect is None:
            return
        if effect.status() == QSoundEffect.Loading and self._startup_sound_retries < 5:
            self._startup_sound_retries += 1
            QtCore.QTimer.singleShot(200, self._play_startup_sound)
            return
        self.sound.play("startup")

    def _load_config(self) -> dict:
        if CONFIG_PATH.exists():
            try:
                return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {
            "auto_hotspot": True,
            "shutdown_hour": 23,
            "shutdown_minute": 30,
            "show_orb": False,
            "sound_enabled": True,
        }

    def _save_config(self) -> None:
        self.config["auto_hotspot"] = self.auto_enabled
        self.config["show_orb"] = self.show_orb
        self.config["sound_enabled"] = self.sound.enabled
        self.config["circle_x"] = self.orb.x()
        self.config["circle_y"] = self.orb.y()
        self.config["shutdown_hour"] = self.panel.spin_hour.value()
        self.config["shutdown_minute"] = self.panel.spin_min.value()
        self.config["battery_protect_enabled"] = self.panel.switch_battery.isChecked()
        self.config["idle_off_enabled"] = self.panel.switch_idle.isChecked()
        self.config["defer_fullscreen_enabled"] = self.panel.switch_fullscreen.isChecked()
        self.config["defer_meeting_enabled"] = self.panel.switch_meeting.isChecked()
        pc = self.pomodoro.config
        self.config["pomodoro_focus_min"] = pc.focus_min
        self.config["pomodoro_short_break_min"] = pc.short_break_min
        self.config["pomodoro_long_break_min"] = pc.long_break_min
        self.config["pomodoro_rounds_before_long"] = pc.rounds_before_long
        self.config["pomodoro_auto_next"] = pc.auto_next
        self.config["pomodoro_completed_today"] = self.pomodoro.completed_today
        self.config["pomodoro_completed_date"] = self.pomodoro.completed_date
        try:
            CONFIG_PATH.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _init_ui_state(self) -> None:
        self.panel.switch_auto.setCheckedSilent(self.auto_enabled)
        self.panel.switch_autostart.setCheckedSilent(is_autostart_enabled())
        self.panel.switch_show_orb.setCheckedSilent(self.show_orb)
        self.panel.switch_sound.setCheckedSilent(self.sound.enabled)
        try:
            h = int(self.config.get("shutdown_hour", 23))
            m = int(self.config.get("shutdown_minute", 30))
        except (TypeError, ValueError):
            h, m = 23, 30
        self.panel.spin_hour.setValue(max(0, min(23, h)))
        self.panel.spin_min.setValue(max(0, min(59, m)))
        pc = self.pomodoro.config
        for spin, val in (
            (self.panel.spin_pomo_focus, pc.focus_min),
            (self.panel.spin_pomo_short, pc.short_break_min),
            (self.panel.spin_pomo_long, pc.long_break_min),
            (self.panel.spin_pomo_rounds, pc.rounds_before_long),
        ):
            spin.blockSignals(True)
            spin.setValue(val)
            spin.blockSignals(False)
        self.panel.switch_pomo_auto.setCheckedSilent(pc.auto_next)
        self._load_smart_controls()

    def _load_smart_controls(self) -> None:
        c = self.config
        sp = self.panel
        mode = c.get("auto_rule_mode", "all")
        idx = sp.combo_rule.findData(mode)
        sp.combo_rule.setCurrentIndex(max(0, idx))
        sp.edit_ssids.setText(", ".join(c.get("auto_ssids", [])))
        sp.edit_exclude.setText(", ".join(c.get("auto_ssid_exclude", [])))
        sp.set_wifi_config_visible(mode == "ssid_list")
        sp.set_rule_enabled(self.auto_enabled)
        sp.switch_battery.setCheckedSilent(bool(c.get("battery_protect_enabled", True)))
        sp.switch_idle.setCheckedSilent(bool(c.get("idle_off_enabled", True)))
        sp.switch_fullscreen.setCheckedSilent(bool(c.get("defer_fullscreen_enabled", True)))
        sp.switch_meeting.setCheckedSilent(bool(c.get("defer_meeting_enabled", False)))

    @staticmethod
    def _split_csv(text: str) -> list[str]:
        return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]

    def _on_rule_mode_changed(self, index: int) -> None:
        mode = self.panel.combo_rule.itemData(index) or "all"
        self.config["auto_rule_mode"] = mode
        self.panel.set_wifi_config_visible(mode == "ssid_list")
        self._save_config()
        self.sound.play("tap")
        self._prev_auto_target_online = None  # 规则改变后允许立即重判
        self._wake_event.set()
        self._sync_ui()

    def _on_ssid_edit_finished(self) -> None:
        self.config["auto_ssids"] = self._split_csv(self.panel.edit_ssids.text())
        self.config["auto_ssid_exclude"] = self._split_csv(self.panel.edit_exclude.text())
        self._save_config()
        self.panel.set_hint("自动网络条件已保存")
        self.sound.play("tap")
        self._prev_auto_target_online = None
        self._wake_event.set()

    def _on_smart_switch_toggled(self, key: str) -> None:
        self.sound.play("tap")
        self._save_config()
        if key in ("battery_protect_enabled", "idle_off_enabled"):
            self._wake_event.set()

    def _bind_events(self) -> None:
        self.orb.clicked.connect(self.toggle_panel)
        self.orb.moved.connect(lambda _x, _y: self._position_panel() if self.is_expanded else None)
        self.orb.dragFinished.connect(self._save_config)
        self.orb.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.orb.customContextMenuRequested.connect(self._show_context_menu)

        p = self.panel
        p.closed.connect(self.collapse_panel)
        p.wifiRuleSaved.connect(self._on_ssid_edit_finished)
        p.refreshDevicesRequested.connect(self._refresh_devices_async)
        p.btn_open_hs.clicked.connect(lambda: self._trigger_hotspot(True))
        p.btn_close_hs.clicked.connect(lambda: self._trigger_hotspot(False))
        p.btn_set_sd.clicked.connect(self._on_schedule_shutdown)
        p.btn_cancel_sd.clicked.connect(self._on_cancel_shutdown)
        p.btn_pomo_toggle.clicked.connect(self._on_pomo_toggle)
        p.btn_pomo_skip.clicked.connect(self._on_pomo_skip)
        p.btn_pomo_reset.clicked.connect(self._on_pomo_reset)
        for spin in (p.spin_pomo_focus, p.spin_pomo_short, p.spin_pomo_long, p.spin_pomo_rounds):
            spin.valueChanged.connect(self._on_pomo_cfg_changed)
        p.switch_pomo_auto.toggled.connect(self._on_pomo_cfg_changed)

        p.switch_auto.toggled.connect(self._on_auto_toggle)
        p.switch_autostart.toggled.connect(self._on_autostart_toggle)
        p.switch_sound.toggled.connect(self._on_sound_toggle)
        p.switch_show_orb.toggled.connect(self._on_show_orb_toggle)
        p.btn_exit.clicked.connect(self._on_exit_clicked)

        p.combo_rule.currentIndexChanged.connect(self._on_rule_mode_changed)
        p.edit_ssids.editingFinished.connect(self._on_ssid_edit_finished)
        p.edit_exclude.editingFinished.connect(self._on_ssid_edit_finished)
        for switch, key in (
            (p.switch_battery, "battery_protect_enabled"),
            (p.switch_idle, "idle_off_enabled"),
            (p.switch_fullscreen, "defer_fullscreen_enabled"),
            (p.switch_meeting, "defer_meeting_enabled"),
        ):
            switch.toggled.connect(lambda _checked, k=key: self._on_smart_switch_toggled(k))

    def _setup_tray(self) -> None:
        self.tray = QtWidgets.QSystemTrayIcon(self.app)
        self.tray.activated.connect(self._on_tray_activated)
        init_key = (
            self.internet_online,
            self.auto_enabled,
            self.hotspot_state,
            self.shutdown_target is not None,
        )
        self._tray_icon_key = init_key
        self.tray.setIcon(build_tray_icon(*init_key))
        self.tray.show()

    def _sync_settings_switches(self) -> None:
        self.panel.switch_auto.setCheckedSilent(self.auto_enabled)
        self.panel.switch_show_orb.setCheckedSilent(self.show_orb)
        self.panel.switch_autostart.setCheckedSilent(is_autostart_enabled())
        self.panel.switch_sound.setCheckedSilent(self.sound.enabled)
        self._load_smart_controls()

    def _show_settings_popup(self, global_pos: QtCore.QPoint) -> None:
        already_visible = self.is_expanded and self.panel.isVisible()
        self.is_expanded = True
        self._sync_settings_switches()
        self._sync_ui()
        self.panel.show_at(global_pos, tab=1)
        if not already_visible:
            self.sound.play("tap")
        self._wake_event.set()

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason == QtWidgets.QSystemTrayIcon.Trigger:
            QtCore.QTimer.singleShot(0, self._handle_tray_left_click)
        elif reason == QtWidgets.QSystemTrayIcon.Context:
            pos = QtGui.QCursor.pos()
            QtCore.QTimer.singleShot(0, lambda p=pos: self._show_settings_popup(p))

    def _handle_tray_left_click(self) -> None:
        self.toggle_panel()

    def set_orb_visible(self, visible: bool, notify: bool = False) -> None:
        if not visible and not self.tray_available:
            self.panel.switch_show_orb.setCheckedSilent(True)
            self._set_message("系统托盘不可用，无法隐藏桌面悬浮球")
            return

        self.show_orb = visible
        self.panel.switch_show_orb.setCheckedSilent(visible)
        if visible:
            self.orb.show()
            self.orb.raise_()
        else:
            self.orb.hide()

        if self.is_expanded:
            self._position_panel()
        self._save_config()

    def _place_initial_orb(self) -> None:
        screen = QtWidgets.QApplication.desktop().availableGeometry(self.orb)
        x = self.config.get("circle_x")
        y = self.config.get("circle_y")
        if not isinstance(x, int) or not isinstance(y, int):
            x = screen.right() - ORB_WIDGET_W - 16
            y = screen.bottom() - ORB_WIDGET_H - 36
        clamped = self.orb._clamp_pos(QtCore.QPoint(x, y))
        self.orb.move(clamped)

    def _position_panel(self) -> None:
        pw = self.panel.width()
        ph = self.panel.height()

        if self.show_orb and self.orb.isVisible():
            screen = QtWidgets.QApplication.desktop().availableGeometry(self.orb)
            orb_left = self.orb.x() + ORB_MARGIN
            orb_right = orb_left + ORB_DIAMETER
            orb_bottom = self.orb.y() + ORB_MARGIN + ORB_DIAMETER

            # 优先显示在圆圈左侧；左侧空间不足时放到右侧
            if orb_left - pw + 4 >= screen.left():
                px = orb_left - pw + 4
            else:
                px = min(orb_right - 4, screen.right() - pw)

            py = orb_bottom - ph + 12
            py = max(screen.top(), min(py, screen.bottom() - ph))
            self.panel.move(px, py)
            return

        # 悬浮球隐藏时，优先贴合托盘图标位置，否则停靠当前屏幕右下角
        tray_rect = self.tray.geometry() if self.tray is not None else QtCore.QRect()
        if tray_rect.isValid() and not tray_rect.isEmpty():
            screen = QtWidgets.QApplication.desktop().availableGeometry(tray_rect.center())
            px = tray_rect.center().x() - pw // 2
            py = tray_rect.top() - ph - 4
            if py < screen.top():
                py = tray_rect.bottom() + 4
        else:
            screen = QtWidgets.QApplication.desktop().availableGeometry(QtGui.QCursor.pos())
            px = screen.right() - pw - 12
            py = screen.bottom() - ph - 12

        px = max(screen.left() + 8, min(px, screen.right() - pw - 8))
        py = max(screen.top() + 8, min(py, screen.bottom() - ph - 8))
        self.panel.move(px, py)

    def _show_context_menu(self, pos: QtCore.QPoint) -> None:
        self._show_settings_popup(self.orb.mapToGlobal(pos))

    def toggle_panel(self) -> None:
        if self.is_expanded and self.panel.isVisible():
            if self.panel.current_tab() == 0:
                self.collapse_panel()
            else:
                self.panel.set_tab(0)
                self.sound.play("tap")
        else:
            self.expand_panel()

    def expand_panel(self, play_sound: bool = True, tab: int = 0) -> None:
        already_visible = self.is_expanded and self.panel.isVisible()
        self.is_expanded = True
        self._sync_settings_switches()
        self._sync_ui()
        self.panel.set_tab(tab)
        self._position_panel()
        self.panel.show()
        self.panel.raise_()
        _force_foreground(self.panel)
        self.panel.setFocus()
        if play_sound and not already_visible:
            self.sound.play("tap")
        self._wake_event.set()  # 立即唤醒监测循环，让面板展开后尽快拿到最新状态

    def collapse_panel(self, play_sound: bool = True) -> None:
        was_visible = self.panel.isVisible()
        self.is_expanded = False
        self.panel.hide()
        if play_sound and was_visible:
            self.sound.play("tap")

    def _on_show_orb_toggle(self, checked: bool) -> None:
        self.sound.play("tap")
        self.set_orb_visible(checked, notify=not checked)

    def _on_sound_toggle(self, checked: bool) -> None:
        self.sound.enabled = checked
        self.sound.play("tap")
        self.panel.switch_sound.setCheckedSilent(checked)
        self._save_config()

    def _on_exit_clicked(self) -> None:
        self.sound.play("cancel")
        QtCore.QTimer.singleShot(180, self.quit_app)

    def _on_auto_toggle(self, checked: bool) -> None:
        self.sound.play("tap")
        self.auto_enabled = checked
        self.panel.switch_auto.setCheckedSilent(checked)
        self.panel.set_rule_enabled(checked)
        self._manual_suppressed = False
        self._last_auto_attempt = 0.0
        self._save_config()
        msg = "已开启联网自动开热点" if checked else "已关闭联网自动开热点"
        if self.panel.isVisible():
            self.panel.set_hint(msg)
        self._set_message(msg)
        self._sync_ui()

    def _on_autostart_toggle(self, checked: bool) -> None:
        ok, msg = set_autostart(checked)
        self.sound.play("tap" if ok else "cancel")
        if not ok:
            self.panel.switch_autostart.setCheckedSilent(is_autostart_enabled())
        else:
            self.panel.switch_autostart.setCheckedSilent(checked)
        if self.panel.isVisible():
            self.panel.set_hint(msg)
        self._set_message(msg)

    def _trigger_hotspot(self, enable: bool) -> None:
        if self._hotspot_busy:
            self.sound.play("cancel")
            self._set_message("热点操作进行中，请稍候...")
            return

        self.sound.play("tap")
        self._manual_suppressed = not enable
        if enable:
            self._last_auto_off_reason = ""
            self._hotspot_idle_since = time.monotonic()
            if self._battery_low_active:
                self._battery_low_active = False  # 手动开启豁免本次低电抑制

        def worker() -> None:
            with self._lock:
                self._hotspot_busy = True
            self.bridge.messageSignal.emit("正在开启热点..." if enable else "正在关闭热点...")
            res = set_hotspot(enable)
            with self._lock:
                self._hotspot_busy = False
                prev_state = self.hotspot_state
                if res.state != "Unknown":
                    self.hotspot_state = res.state
                elif res.ok:
                    self.hotspot_state = "On" if enable else "Off"
                self._note_hotspot_state_locked(self.hotspot_state, prev_state)
            if not enable and res.ok and self.auto_enabled and self.internet_online:
                self.bridge.messageSignal.emit("热点已关闭（本次联网不再自动开启）")
            else:
                self.bridge.messageSignal.emit(res.message or ("操作成功" if res.ok else "操作失败"))
            self.bridge.soundSignal.emit("confirm" if res.ok else "cancel")
            self.bridge.stateChangedSignal.emit()

        threading.Thread(target=worker, daemon=True).start()

    def _on_schedule_shutdown(self) -> None:
        hour = self.panel.spin_hour.value()
        minute = self.panel.spin_min.value()
        try:
            target = compute_target_datetime(hour, minute)
        except ValueError as exc:
            self.sound.play("cancel")
            self._set_message(str(exc))
            return
        self._shutdown_defer_count = 0
        self._shutdown_defer_reason = ""
        self._save_config()

        # 仅记录应用内目标时间，不调用 shutdown /t 以免触发 Windows 系统弹窗
        abort_system_shutdown()
        self.shutdown_target = target
        day_label = "今日" if target.date() == datetime.now().date() else "明日"
        self.sound.play("confirm")
        self._set_message(f"已设定 {day_label} {target.strftime('%H:%M')} 自动关机（本组件内计时）")
        self._sync_ui()

    def _on_cancel_shutdown(self) -> None:
        had_target = self.shutdown_target is not None
        self.shutdown_target = None
        self._shutdown_defer_count = 0
        self._shutdown_defer_reason = ""
        abort_system_shutdown()
        self.sound.play("cancel" if had_target else "tap")
        self._set_message("已取消定时关机" if had_target else "当前没有待执行的定时关机")
        self._sync_ui()

    def _hotspot_poll_interval(self) -> float:
        """面板展开可见时高频刷新（8s），后台待命时低频兜底（45s）。"""
        if self.is_expanded and self.panel.isVisible():
            return 8.0
        return 45.0

    def _note_hotspot_state_locked(self, state: HotspotState, prev_state: HotspotState) -> None:
        now_dt = datetime.now()
        if state == "On" and prev_state != "On":
            self.hotspot_on_since = now_dt
        elif state != "On":
            self.hotspot_on_since = None

    def _update_idle_timer(self, clients: int, state: HotspotState, now_ts: float) -> bool:
        """更新无设备空闲计时，返回是否已达到超时阈值需要自动关闭。超时分钟数取配置 idle_off_minutes（默认15）。"""
        if state != "On":
            self._hotspot_idle_since = None
            return False
        if clients > 0:
            self._hotspot_idle_since = None
            return False
        if self._hotspot_idle_since is None:
            self._hotspot_idle_since = now_ts
            return False
        limit_s = float(self.config.get("idle_off_minutes", 15)) * 60.0
        return (now_ts - self._hotspot_idle_since) >= limit_s

    def _update_battery_guard(self, on_ac: bool, percent: int | None) -> None:
        """低电保护回差状态更新：≤20% 触发保护，≥30% 或接交流电解除。"""
        if not self.config.get("battery_protect_enabled", True) or percent is None:
            self._battery_low_active = False
            return
        min_pct = int(self.config.get("battery_min_percent", 20))
        rec_pct = int(self.config.get("battery_recover_percent", 30))
        if on_ac or percent >= rec_pct:
            self._battery_low_active = False
        elif percent <= min_pct:
            self._battery_low_active = True

    def _apply_battery_and_idle_policy(self, now_ts: float) -> None:
        """在轮询后检查低电保护/无设备超时并自动关闭热点（不置手动抑制标志）。"""
        on_ac, percent = get_power_status()
        self._update_battery_guard(on_ac, percent)

        with self._lock:
            state = self.hotspot_state
            clients = self.hotspot_clients
            busy = self._hotspot_busy

        idle_timeout = False
        if self.config.get("idle_off_enabled", True) and not busy:
            idle_timeout = self._update_idle_timer(clients, state, now_ts)
        else:
            self._hotspot_idle_since = None

        reason = ""
        if state == "On" and not busy:
            if self.config.get("battery_protect_enabled", True) and not on_ac and percent is not None and percent <= int(self.config.get("battery_min_percent", 20)):
                reason = f"低电量 {percent}% 已自动关闭热点"
            elif idle_timeout:
                mins = int(self.config.get("idle_off_minutes", 15))
                reason = f"无设备连接超过 {mins} 分钟，已自动关闭热点"

        if not reason:
            return

        res = set_hotspot(False)
        with self._lock:
            prev = self.hotspot_state
            if res.state != "Unknown":
                self.hotspot_state = res.state
            elif res.ok:
                self.hotspot_state = "Off"
            self._note_hotspot_state_locked(self.hotspot_state, prev)
            self._hotspot_idle_since = None
            self._last_auto_off_reason = reason
            self._last_hotspot_poll = time.monotonic()
        self.bridge.messageSignal.emit(reason)
        self.bridge.soundSignal.emit("tap")
        self.bridge.stateChangedSignal.emit()

    def _refresh_devices_async(self) -> None:
        threading.Thread(target=self._poll_hotspot_once, daemon=True).start()

    def _poll_hotspot_once(self) -> None:
        with self._lock:
            if self._hotspot_busy or self._poll_busy:
                return
            self._poll_busy = True
        try:
            res = get_hotspot_status()
            now_ts = time.monotonic()
            with self._lock:
                prev = self.hotspot_state
                if res.state != "Unknown":
                    self.hotspot_state = res.state
                if self.hotspot_state == "On":
                    self.hotspot_clients = max(0, res.clients)
                    self.hotspot_clients_detail = list(res.clients_detail)
                else:
                    self.hotspot_clients = 0
                    self.hotspot_clients_detail = []
                self._note_hotspot_state_locked(self.hotspot_state, prev)
                self._last_hotspot_poll = now_ts
        finally:
            with self._lock:
                self._poll_busy = False
        self._apply_battery_and_idle_policy(now_ts)
        self.bridge.stateChangedSignal.emit()

    def _monitor_loop(self) -> None:
        prev_online: bool | None = None
        last_net_info_ts = 0.0

        while self.running:
            online = is_internet_connected(timeout=1.0)
            now_ts = time.monotonic()

            # 网络配置（SSID/网线）最多每 5 秒查一次 ctypes 本地信息，网络变化时被 _wake_event 唤醒也会立即查
            if now_ts - last_net_info_ts >= 5.0 or prev_online is None or online != prev_online:
                try:
                    self._current_ssid, self._is_ethernet = get_network_profile_info()
                except Exception:
                    pass
                last_net_info_ts = now_ts

            auto_target_online = is_auto_rule_satisfied(
                str(self.config.get("auto_rule_mode", "all")),
                self.config.get("auto_ssids", []),
                self.config.get("auto_ssid_exclude", []),
                online,
                self._current_ssid,
                self._is_ethernet,
            )

            with self._lock:
                self.internet_online = online
                auto_enabled = self.auto_enabled
                busy = self._hotspot_busy

            if not online:
                self._manual_suppressed = False
            # 进入新的“满足自动开启条件的网络”（如从非目标 Wi-Fi 切到白名单 Wi-Fi、或插入网线）时解除手动抑制
            if auto_target_online and not self._prev_auto_target_online:
                self._manual_suppressed = False
                self._last_auto_off_reason = ""
            self._prev_auto_target_online = auto_target_online

            poll_interval = self._hotspot_poll_interval()
            # 热点开着时最多 15s 刷一次 ClientCount（仅面板展开时），后台保持 45s；电池保护到点独立检查
            need_poll = (
                prev_online is None
                or (online != prev_online)
                or (now_ts - self._last_hotspot_poll >= poll_interval)
            )
            if need_poll and not busy:
                self._poll_hotspot_once()
                now_ts = time.monotonic()
            else:
                # 即便跳过 PowerShell 热点查询，也定期跑本地电池回差检查
                if now_ts - getattr(self, "_last_batt_check", 0.0) >= 10.0:
                    on_ac, percent = get_power_status()
                    self._update_battery_guard(on_ac, percent)
                    self._last_batt_check = now_ts

            if (
                auto_target_online
                and auto_enabled
                and not self._manual_suppressed
                and not self._battery_low_active
                and not busy
                and self.hotspot_state != "On"
                and (now_ts - self._last_auto_attempt >= 30.0)
            ):
                self._last_auto_attempt = now_ts
                with self._lock:
                    self._hotspot_busy = True
                self.bridge.messageSignal.emit("满足自动条件，正在开启热点...")
                res = set_hotspot(True)
                with self._lock:
                    prev = self.hotspot_state
                    self._hotspot_busy = False
                    if res.state != "Unknown":
                        self.hotspot_state = res.state
                    elif res.ok:
                        self.hotspot_state = "On"
                    self._note_hotspot_state_locked(self.hotspot_state, prev)
                    self._last_hotspot_poll = time.monotonic()
                    if self.hotspot_state == "On":
                        self._last_auto_off_reason = ""
                self.bridge.messageSignal.emit(res.message)
                self.bridge.stateChangedSignal.emit()

            self.bridge.stateChangedSignal.emit()
            prev_online = online

            # 计算下次唤醒时间：取热点轮询到期与（如需自动开启时的）重试到期之间的较小值
            wait_s = max(0.5, poll_interval - (time.monotonic() - self._last_hotspot_poll))
            if auto_target_online and auto_enabled and not self._manual_suppressed and self.hotspot_state != "On":
                retry_wait = max(0.5, 30.0 - (time.monotonic() - self._last_auto_attempt))
                wait_s = min(wait_s, retry_wait)

            self._wake_event.wait(timeout=wait_s)
            self._wake_event.clear()

    def _set_message(self, msg: str) -> None:
        # 底部消息条已移除：状态直接反映在面板状态行、倒计时会自动更新或由音效提示
        return

    def _check_shutdown_trigger(self, now: datetime) -> None:
        if self.shutdown_target is None or self.shutdown_target > now:
            return
        check_fullscreen = self.panel.switch_fullscreen.isChecked()
        check_meeting = self.panel.switch_meeting.isChecked()
        defer, reason = False, ""
        if check_fullscreen or check_meeting:
            defer, reason = should_defer_shutdown(
                check_fullscreen=check_fullscreen,
                check_meeting=check_meeting,
                max_defer_count=6,
                current_count=self._shutdown_defer_count,
            )
        if defer:
            self._shutdown_defer_count += 1
            self._shutdown_defer_reason = reason
            self.shutdown_target = now + timedelta(minutes=10)
            self.sound.play("confirm")
            msg = f"{reason}，关机已顺延 10 分钟（{self.shutdown_target.strftime('%H:%M')}）"
            self._set_message(msg)
            self._save_config()
            self.bridge.stateChangedSignal.emit()
            return
        self.shutdown_target = None
        self._shutdown_defer_reason = ""
        self._save_config()
        execute_shutdown_now()

    @staticmethod
    def _format_duration(delta_seconds: float) -> str:
        total_min = max(0, int(delta_seconds // 60))
        hours, mins = divmod(total_min, 60)
        if hours > 0:
            return f"{hours}h {mins:02d}m"
        return f"{mins}m"

    def _build_hs_info_text(self) -> str:
        """返回不与顶栏胶囊重复的简洁状态/策略说明。"""
        if self.hotspot_state == "On":
            if self.hotspot_clients == 0:
                if self.config.get("idle_off_enabled", True):
                    idle_min = int(self.config.get("idle_off_minutes", 15))
                    return f"暂无设备 · {idle_min}m 后自动关"
                return "暂无设备"
            return ""
        if self._last_auto_off_reason:
            return self._last_auto_off_reason
        if self._battery_low_active and self.auto_enabled and self.config.get("battery_protect_enabled", True):
            return "低电保护中，暂不自动开"
        if self.internet_online and self.auto_enabled:
            mode = self.config.get("auto_rule_mode", "all")
            if not is_auto_rule_satisfied(
                str(mode),
                self.config.get("auto_ssids", []),
                self.config.get("auto_ssid_exclude", []),
                self.internet_online,
                self._current_ssid,
                self._is_ethernet,
            ):
                if mode == "ethernet_only":
                    return "未接网线，暂不自动开"
                return "当前网络不触发自动开"
        if self._manual_suppressed and self.auto_enabled:
            return "已手动关闭，本次不自动开"
        return ""

    def _on_orb_anim_tick(self) -> None:
        if not (self.pomodoro.running and self.show_orb and self.orb.isVisible()):
            self._orb_anim_timer.stop()
            return
        self._pulse_phase += 0.28
        self.orb.update_state(
            online=self.internet_online,
            auto_enabled=self.auto_enabled,
            hotspot_state=self.hotspot_state,
            has_shutdown=self.shutdown_target is not None,
            pomo_phase=self.pomodoro.phase,
            pomo_running=self.pomodoro.running,
            pomo_progress=self.pomodoro.progress(),
            pomo_label=self.pomodoro.format_orb_label(),
            pulse_phase=self._pulse_phase,
        )

    def _on_pomo_toggle(self) -> None:
        self.pomodoro.start_or_toggle()
        self.sound.play("confirm" if self.pomodoro.running else "tap")
        self._sync_ui()

    def _on_pomo_skip(self) -> None:
        if not self.pomodoro.is_active():
            return
        self.pomodoro.skip()
        self.sound.play("tap")
        self._sync_ui()

    def _on_pomo_reset(self) -> None:
        self.pomodoro.reset()
        self.sound.play("cancel")
        self._sync_ui()

    def _on_pomo_cfg_changed(self, _val: object = None) -> None:
        p = self.panel
        self.pomodoro.update_config(
            PomodoroConfig(
                focus_min=p.spin_pomo_focus.value(),
                short_break_min=p.spin_pomo_short.value(),
                long_break_min=p.spin_pomo_long.value(),
                rounds_before_long=p.spin_pomo_rounds.value(),
                auto_next=p.switch_pomo_auto.isChecked(),
            )
        )
        self._save_config()
        self._sync_ui()

    def _sync_pomodoro_ui(self) -> None:
        ev = self.pomodoro.tick()
        if ev is not None:
            self.sound.play("focus_done" if ev.completed_phase == "focus" else "break_done")
            self._save_config()

        pm = self.pomodoro
        p = self.panel
        p.lbl_pomo_time.setText(pm.format_mmss())
        p.lbl_pomo_state.setText(pm.phase_label())
        p.lbl_pomo_today.setText(f"今日 {pm.completed_today}")
        p.pomo_bar.setValue(int(round(pm.progress() * 1000)) if pm.is_active() else 0)
        p.btn_pomo_toggle.setText("暂停" if pm.running else ("继续" if pm.is_active() else "开始"))
        p.btn_pomo_skip.setEnabled(pm.is_active())
        p.btn_pomo_reset.setEnabled(pm.is_active())

        style_key = (pm.phase, pm.running)
        if style_key != self._pomo_style_key:
            self._pomo_style_key = style_key
            if pm.phase in ("short_break", "long_break"):
                btn_obj, bar_hex, state_hex = "SoftTealBtn", "#14B8A6", "#0F766E"
            elif pm.phase == "focus" and pm.running:
                btn_obj, bar_hex, state_hex = "SoftOrangeBtn", "#F97316", "#EA580C"
            else:
                btn_obj, bar_hex, state_hex = "SoftOrangeBtn", "#94A3B8", "#64748B"
            p.btn_pomo_toggle.setObjectName(btn_obj)
            p.btn_pomo_toggle.style().unpolish(p.btn_pomo_toggle)
            p.btn_pomo_toggle.style().polish(p.btn_pomo_toggle)
            p.pomo_bar.setStyleSheet(
                f"QProgressBar#PomoBar {{ background-color: #E2E8F0; border: none; border-radius: 2px; }}"
                f"QProgressBar#PomoBar::chunk {{ background-color: {bar_hex}; border-radius: 2px; }}"
            )
            p.lbl_pomo_state.setStyleSheet(f"color: {state_hex}; font-size: 11px;")

        need_anim = pm.running and self.show_orb and self.orb.isVisible()
        if need_anim and not self._orb_anim_timer.isActive():
            self._orb_anim_timer.start()
        elif not need_anim and self._orb_anim_timer.isActive():
            self._orb_anim_timer.stop()

    def _sync_ui(self) -> None:
        now = datetime.now()
        self._check_shutdown_trigger(now)
        self._sync_pomodoro_ui()

        self.orb.update_state(
            online=self.internet_online,
            auto_enabled=self.auto_enabled,
            hotspot_state=self.hotspot_state,
            has_shutdown=self.shutdown_target is not None,
            pomo_phase=self.pomodoro.phase,
            pomo_running=self.pomodoro.running,
            pomo_progress=self.pomodoro.progress(),
            pomo_label=self.pomodoro.format_orb_label(),
            pulse_phase=self._pulse_phase,
        )

        # 更新顶栏简洁状态
        net_text = "已联网" if self.internet_online else "未联网"
        hs_map = {
            "On": "热点已开启",
            "Off": "热点已关闭",
            "InTransition": "热点切换中",
            "Unknown": "热点未知",
        }
        hs_text = hs_map.get(self.hotspot_state, "热点未知")
        self.panel.lbl_status.setText(f"{net_text} · {hs_text}")

        if self.hotspot_state == "On":
            dot_color = "#10B981"
        elif self.internet_online:
            dot_color = "#3B82F6"
        else:
            dot_color = "#94A3B8"
        self.panel.dot_net.setStyleSheet(f"color: {dot_color}; font-size: 9px;")

        # 顶栏设备数胶囊（唯一显示位置，点击查看连接设备详情）
        if self.hotspot_state == "On" and self.hotspot_clients > 0:
            self.panel.lbl_badge.setText(f"{self.hotspot_clients} 台设备")
            self.panel.lbl_badge.show()
        else:
            self.panel.lbl_badge.hide()

        self.panel.set_devices(
            list(self.hotspot_clients_detail) if self.hotspot_state == "On" else [],
            self.hotspot_state == "On",
        )

        # 仅在有非重复策略提示时显示在“移动热点”右侧
        hs_info = self._build_hs_info_text()
        if hs_info:
            self.panel.lbl_hs_info.setText(hs_info)
            self.panel.lbl_hs_info.show()
        else:
            self.panel.lbl_hs_info.hide()

        # 更新关机倒计时
        if self.shutdown_target is not None:
            day_label = "今日" if self.shutdown_target.date() == now.date() else "明日"
            rem = format_remaining(self.shutdown_target, now)
            if self._shutdown_defer_count:
                self.panel.lbl_shutdown.setText(f"已顺延 {self._shutdown_defer_count} 次 · 剩余 {rem}")
            else:
                self.panel.lbl_shutdown.setText(
                    f"{day_label} {self.shutdown_target.strftime('%H:%M')} · 剩余 {rem}"
                )
            self.panel.lbl_shutdown.setStyleSheet("color: #D97706; font-size: 11px;")
            tooltip = f"{net_text} · {hs_text}\n将在 {day_label} {self.shutdown_target.strftime('%H:%M')} 关机（剩余 {rem}）"
        else:
            self.panel.lbl_shutdown.setText("未设定")
            self.panel.lbl_shutdown.setStyleSheet("color: #94A3B8; font-size: 11px;")
            tooltip = f"{net_text} · {hs_text}"

        # 更新系统托盘图标与悬停提示
        if self.tray is not None:
            icon_key = (
                self.internet_online,
                self.auto_enabled,
                self.hotspot_state,
                self.shutdown_target is not None,
            )
            if icon_key != self._tray_icon_key:
                self._tray_icon_key = icon_key
                self.tray.setIcon(build_tray_icon(*icon_key))
            if self.hotspot_state == "On" and self.hotspot_clients > 0:
                tooltip += f"\n热点已连接 {self.hotspot_clients} 台设备"
            if self.pomodoro.is_active():
                tooltip += f"\n番茄 {self.pomodoro.phase_label()} · 剩余 {self.pomodoro.format_mmss()}"
            self.tray.setToolTip(tooltip)

    def _setup_ipc_server(self) -> None:
        server = QtNetwork.QLocalServer(self.app)
        server.removeServer(SINGLE_INSTANCE_IPC)
        if server.listen(SINGLE_INSTANCE_IPC):
            server.newConnection.connect(self._on_ipc_connection)
            self._ipc_server = server

    def _on_ipc_connection(self) -> None:
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            conn = self._ipc_server.nextPendingConnection()
            if conn is None:
                continue
            conn.readyRead.connect(lambda c=conn: self._handle_ipc_message(c))
            conn.disconnected.connect(conn.deleteLater)
            if conn.bytesAvailable() > 0:
                self._handle_ipc_message(conn)

    def _handle_ipc_message(self, conn: QtNetwork.QLocalSocket) -> None:
        data = bytes(conn.readAll())
        if b"ACTIVATE" in data:
            self.expand_panel(play_sound=False)
        conn.disconnectFromServer()

    def quit_app(self) -> None:
        self.running = False
        self._wake_event.set()
        if getattr(self, "_net_listener", None) is not None:
            self._net_listener.stop()
        self._ui_timer.stop()
        self._orb_anim_timer.stop()
        self._save_config()
        if self._ipc_server is not None:
            self._ipc_server.close()
            QtNetwork.QLocalServer.removeServer(SINGLE_INSTANCE_IPC)
            self._ipc_server = None
        if self.tray is not None:
            self.tray.hide()
        self.panel.close()
        self.orb.close()
        release_single_instance_mutex(self._mutex_handle)
        self._mutex_handle = None
        self.app.quit()

    def run(self) -> int:
        return self.app.exec_()


def main() -> int:
    is_first, mutex_handle = acquire_single_instance_mutex()
    if not is_first:
        _ = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
        notify_existing_instance()
        return 0
    return DesktopWidgetApp(mutex_handle=mutex_handle).run()


if __name__ == "__main__":
    sys.exit(main())
