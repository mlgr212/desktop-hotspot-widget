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
ORB_MARGIN = 12
ORB_WIDGET_SIZE = ORB_DIAMETER + ORB_MARGIN * 2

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
        self.setFixedSize(ORB_WIDGET_SIZE, ORB_WIDGET_SIZE)
        self.setCursor(QtCore.Qt.PointingHandCursor)

        self._online = False
        self._auto_enabled = True
        self._hotspot_state: HotspotState = "Unknown"
        self._has_shutdown = False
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
    ) -> None:
        self._online = online
        self._auto_enabled = auto_enabled
        self._hotspot_state = hotspot_state
        self._has_shutdown = has_shutdown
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
        max_x = screen.right() - ORB_WIDGET_SIZE + ORB_MARGIN - 4
        min_y = screen.top() - ORB_MARGIN + 4
        max_y = screen.bottom() - ORB_WIDGET_SIZE + ORB_MARGIN - 4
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

        brand_pm = get_brand_pixmap()
        if brand_pm is not None:
            icon_size = 38.0
            cx = rect.center().x()
            cy = rect.center().y()
            target = QtCore.QRectF(cx - icon_size / 2, cy - icon_size / 2, icon_size, icon_size)
            p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform, True)
            p.drawPixmap(target, brand_pm, QtCore.QRectF(brand_pm.rect()))
        else:
            # 居中的 3 层雷达波矢量图标（图标文件缺失时回退）
            cx = rect.center().x()
            base_y = rect.center().y() + 8.5

            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(dot_color)
            p.drawEllipse(QtCore.QPointF(cx, base_y), 2.8, 2.8)

            wave_pen = QtGui.QPen(wave_color, wave_w, QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
            p.setPen(wave_pen)
            p.setBrush(QtCore.Qt.NoBrush)

            for r in (7.5, 12.5, 17.5):
                arc_rect = QtCore.QRectF(cx - r, base_y - r, r * 2, r * 2)
                # 向上 90° 扇形雷达波（Qt 1/16 度单位：45° 到 135°）
                p.drawArc(arc_rect, 45 * 16, 90 * 16)

        # 定时关机激活时，在圆圈右上角显示琥珀色提醒小圆点
        if self._has_shutdown:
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


class ExpandedPanel(QtWidgets.QWidget):
    """极简白色圆角展开面板，随内容自动适应高度。"""

    closed = QtCore.pyqtSignal()
    settingsRequested = QtCore.pyqtSignal()

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._was_active = False
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self.setWindowFlags(
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
        )
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        self.card = QtWidgets.QFrame(self)
        self.card.setObjectName("Card")
        self.card.setFixedWidth(276)
        outer.addWidget(self.card)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QtGui.QColor(15, 23, 42, 38))
        self.card.setGraphicsEffect(shadow)

        self._build_content()
        self._apply_styles()

    def _build_content(self) -> None:
        root_lay = QtWidgets.QVBoxLayout(self.card)
        root_lay.setContentsMargins(14, 12, 14, 12)
        root_lay.setSpacing(10)

        # === 顶栏：状态指示 + 极简收起 ===
        top_row = QtWidgets.QHBoxLayout()
        top_row.setSpacing(6)

        self.dot_net = QtWidgets.QLabel("●")
        self.dot_net.setObjectName("StatusDot")
        top_row.addWidget(self.dot_net)

        self.lbl_status = QtWidgets.QLabel("检测中...")
        self.lbl_status.setObjectName("TopStatus")
        top_row.addWidget(self.lbl_status)
        top_row.addStretch(1)

        self.btn_settings = QtWidgets.QPushButton("设置 ›")
        self.btn_settings.setObjectName("TopLinkBtn")
        self.btn_settings.setFixedHeight(24)
        self.btn_settings.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_settings.setToolTip("打开设置页面")
        self.btn_settings.clicked.connect(self.settingsRequested.emit)
        top_row.addWidget(self.btn_settings)

        root_lay.addLayout(top_row)

        # === 区块 1：移动热点（快捷操作） ===
        sec_hs = QtWidgets.QFrame()
        sec_hs.setObjectName("Section")
        sec_hs_lay = QtWidgets.QVBoxLayout(sec_hs)
        sec_hs_lay.setContentsMargins(10, 10, 10, 10)
        sec_hs_lay.setSpacing(6)
        hs_lay = QtWidgets.QHBoxLayout()
        hs_lay.setSpacing(8)

        self.btn_open_hs = QtWidgets.QPushButton("开启热点")
        self.btn_open_hs.setObjectName("SoftBlueBtn")
        self.btn_open_hs.setFixedHeight(34)
        self.btn_open_hs.setCursor(QtCore.Qt.PointingHandCursor)
        hs_lay.addWidget(self.btn_open_hs, 1)

        self.btn_close_hs = QtWidgets.QPushButton("关闭热点")
        self.btn_close_hs.setObjectName("SoftRedBtn")
        self.btn_close_hs.setFixedHeight(34)
        self.btn_close_hs.setCursor(QtCore.Qt.PointingHandCursor)
        hs_lay.addWidget(self.btn_close_hs, 1)

        self.lbl_hs_info = QtWidgets.QLabel("")
        self.lbl_hs_info.setObjectName("SubHint")
        self.lbl_hs_info.setWordWrap(True)
        self.lbl_hs_info.hide()
        sec_hs_lay.addLayout(hs_lay)
        sec_hs_lay.addWidget(self.lbl_hs_info)

        root_lay.addWidget(sec_hs)

        # === 区块 2：定时关机 ===
        sec_sd = QtWidgets.QFrame()
        sec_sd.setObjectName("Section")
        sd_lay = QtWidgets.QVBoxLayout(sec_sd)
        sd_lay.setContentsMargins(12, 10, 12, 10)
        sd_lay.setSpacing(8)

        sd_row = QtWidgets.QHBoxLayout()
        sd_row.setSpacing(4)

        lbl_sd = QtWidgets.QLabel("关机")
        lbl_sd.setObjectName("ItemTitle")
        sd_row.addWidget(lbl_sd)
        sd_row.addSpacing(4)

        self.spin_hour = self._make_time_spin(23, 23)
        sd_row.addWidget(self.spin_hour)

        colon = QtWidgets.QLabel(":")
        colon.setObjectName("Colon")
        sd_row.addWidget(colon)

        self.spin_min = self._make_time_spin(59, 30)
        sd_row.addWidget(self.spin_min)

        sd_row.addStretch(1)

        self.btn_set_sd = QtWidgets.QPushButton("设定")
        self.btn_set_sd.setObjectName("PrimaryBtn")
        self.btn_set_sd.setFixedSize(48, 28)
        self.btn_set_sd.setCursor(QtCore.Qt.PointingHandCursor)
        sd_row.addWidget(self.btn_set_sd)

        self.btn_cancel_sd = QtWidgets.QPushButton("取消")
        self.btn_cancel_sd.setObjectName("MutedBtn")
        self.btn_cancel_sd.setFixedSize(44, 28)
        self.btn_cancel_sd.setCursor(QtCore.Qt.PointingHandCursor)
        sd_row.addWidget(self.btn_cancel_sd)

        sd_lay.addLayout(sd_row)

        self.lbl_shutdown = QtWidgets.QLabel("未设定定时关机")
        self.lbl_shutdown.setObjectName("SubHint")
        sd_lay.addWidget(self.lbl_shutdown)

        root_lay.addWidget(sec_sd)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        self._was_active = False
        super().showEvent(event)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._was_active = False
        self.closed.emit()
        super().hideEvent(event)

    def changeEvent(self, event: QtCore.QEvent) -> None:
        if event.type() == QtCore.QEvent.ActivationChange:
            if self.isActiveWindow():
                self._was_active = True
            elif self._was_active:
                self._was_active = False
                self.hide()
        super().changeEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def _make_time_spin(self, maximum: int, default: int) -> QtWidgets.QSpinBox:
        spin = QtWidgets.QSpinBox()
        spin.setObjectName("TimeSpin")
        spin.setRange(0, maximum)
        spin.setWrapping(True)
        spin.setValue(default)
        spin.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
        spin.setAlignment(QtCore.Qt.AlignCenter)
        spin.setFixedSize(36, 28)
        spin.lineEdit().setMaxLength(2)
        spin.textFromValue = lambda v: f"{v:02d}"  # type: ignore[method-assign]
        return spin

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
            QFrame#Divider {{
                background-color: #E2E8F0;
                border: none;
            }}
            QLabel#StatusDot {{
                font-size: 9px;
                color: #94A3B8;
            }}
            QLabel#TopStatus {{
                font-size: 12px;
                color: #64748B;
            }}
            QLabel#ItemTitle {{
                font-size: 13px;
                color: #0F172A;
            }}
            QLabel#Colon {{
                font-size: 13px;
                font-weight: bold;
                color: #64748B;
            }}
            QLabel#SubHint {{
                font-size: 11px;
                color: #94A3B8;
            }}
            QPushButton#TopLinkBtn {{
                background-color: transparent;
                color: #64748B;
                border: none;
                border-radius: 6px;
                font-size: 12px;
                padding: 0 4px;
            }}
            QPushButton#TopLinkBtn:hover {{
                color: #2563EB;
                background-color: #EFF6FF;
            }}
            QPushButton#IconBtn, QPushButton#IconBtnDanger {{
                background-color: transparent;
                border: none;
                border-radius: 12px;
                font-size: 13px;
                color: #64748B;
            }}
            QPushButton#IconBtn:hover {{
                background-color: #F1F5F9;
                color: #0F172A;
            }}
            QPushButton#IconBtnDanger:hover {{
                background-color: #FEF2F2;
                color: #DC2626;
            }}
            QPushButton#SoftBlueBtn {{
                background-color: #EFF6FF;
                color: #2563EB;
                border: none;
                border-radius: 8px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#SoftBlueBtn:hover {{
                background-color: #DBEAFE;
            }}
            QPushButton#SoftRedBtn {{
                background-color: #FEF2F2;
                color: #DC2626;
                border: none;
                border-radius: 8px;
                font-size: 12px;
                font-weight: 600;
            }}
            QPushButton#SoftRedBtn:hover {{
                background-color: #FEE2E2;
            }}
            QPushButton#PrimaryBtn {{
                background-color: #2563EB;
                color: #FFFFFF;
                border: none;
                border-radius: 8px;
                font-size: 12px;
            }}
            QPushButton#PrimaryBtn:hover {{
                background-color: #1D4ED8;
            }}
            QPushButton#MutedBtn {{
                background-color: #E2E8F0;
                color: #475569;
                border: none;
                border-radius: 8px;
                font-size: 12px;
            }}
            QPushButton#MutedBtn:hover {{
                background-color: #CBD5E1;
                color: #0F172A;
            }}
            QSpinBox#TimeSpin {{
                background-color: #FFFFFF;
                color: #0F172A;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                font-size: 13px;
                padding: 0px;
            }}
            QSpinBox#TimeSpin:focus {{
                border: 1px solid #2563EB;
            }}
            """
        )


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


class SettingsPopup(QtWidgets.QWidget):
    """右键自定义设置弹出卡片（圆角阴影 + ToggleSwitch，替代原生丑陋 QMenu）。"""

    panelRequested = QtCore.pyqtSignal()

    def __init__(self, show_orb_row: bool = True, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            QtCore.Qt.FramelessWindowHint
            | QtCore.Qt.WindowStaysOnTopHint
            | QtCore.Qt.Tool
            | QtCore.Qt.NoDropShadowWindowHint
        )
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(QtCore.Qt.StrongFocus)
        self._was_active = False

        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        self.card = QtWidgets.QFrame(self)
        self.card.setObjectName("SettingsCard")
        self.card.setFixedWidth(254)
        outer.addWidget(self.card)

        shadow = QtWidgets.QGraphicsDropShadowEffect(self.card)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 6)
        shadow.setColor(QtGui.QColor(15, 23, 42, 42))
        self.card.setGraphicsEffect(shadow)

        root = QtWidgets.QVBoxLayout(self.card)
        root.setContentsMargins(12, 11, 12, 11)
        root.setSpacing(8)

        title_row = QtWidgets.QHBoxLayout()
        title_row.setSpacing(6)
        lbl_title = QtWidgets.QLabel("设置")
        lbl_title.setObjectName("SettingsTitle")
        title_row.addWidget(lbl_title)
        title_row.addStretch(1)
        self.btn_back_panel = QtWidgets.QPushButton("快捷面板 ›")
        self.btn_back_panel.setObjectName("TopLinkBtn")
        self.btn_back_panel.setFixedHeight(24)
        self.btn_back_panel.setCursor(QtCore.Qt.PointingHandCursor)
        self.btn_back_panel.setToolTip("打开左键快捷面板")
        self.btn_back_panel.clicked.connect(self.panelRequested.emit)
        title_row.addWidget(self.btn_back_panel)
        root.addLayout(title_row)

        # 设置项卡片
        sec = QtWidgets.QFrame()
        sec.setObjectName("SettingsSection")
        sec_lay = QtWidgets.QVBoxLayout(sec)
        sec_lay.setContentsMargins(12, 9, 12, 9)
        sec_lay.setSpacing(9)

        self.switch_auto = ToggleSwitch(True)
        sec_lay.addLayout(self._make_switch_row("联网自动开热点", self.switch_auto))

        if show_orb_row:
            sec_lay.addWidget(self._make_divider())
            self.switch_show_orb = ToggleSwitch(False)
            sec_lay.addLayout(self._make_switch_row("显示桌面悬浮球", self.switch_show_orb))
        else:
            self.switch_show_orb = ToggleSwitch(True)

        sec_lay.addWidget(self._make_divider())
        self.switch_autostart = ToggleSwitch(False)
        sec_lay.addLayout(self._make_switch_row("开机自启动", self.switch_autostart))

        sec_lay.addWidget(self._make_divider())
        self.switch_sound = ToggleSwitch(True)
        sec_lay.addLayout(self._make_switch_row("操作提示音", self.switch_sound))
        root.addWidget(sec)

        # === 智能策略区块 ===
        lbl_smart = QtWidgets.QLabel("智能策略")
        lbl_smart.setObjectName("SettingsTitle")
        root.addWidget(lbl_smart)

        smart = QtWidgets.QFrame()
        smart.setObjectName("SettingsSection")
        smart_lay = QtWidgets.QVBoxLayout(smart)
        smart_lay.setContentsMargins(12, 9, 12, 9)
        smart_lay.setSpacing(8)

        rule_lbl = QtWidgets.QLabel("自动开热点网络条件")
        rule_lbl.setObjectName("SettingsItem")
        smart_lay.addWidget(rule_lbl)
        self.combo_rule = QtWidgets.QComboBox()
        self.combo_rule.addItem("全部网络", "all")
        self.combo_rule.addItem("仅插网线时", "ethernet_only")
        self.combo_rule.addItem("仅指定 Wi-Fi", "ssid_list")
        self.combo_rule.setFixedHeight(28)
        smart_lay.addWidget(self.combo_rule)

        self.ssid_row = QtWidgets.QWidget()
        ssid_lay = QtWidgets.QVBoxLayout(self.ssid_row)
        ssid_lay.setContentsMargins(0, 0, 0, 0)
        ssid_lay.setSpacing(4)
        self.edit_ssids = QtWidgets.QLineEdit()
        self.edit_ssids.setPlaceholderText("Wi-Fi 名称，逗号分隔")
        self.edit_ssids.setFixedHeight(26)
        ssid_lay.addWidget(self.edit_ssids)
        self.edit_exclude = QtWidgets.QLineEdit()
        self.edit_exclude.setPlaceholderText("排除前缀（如 手机型号）")
        self.edit_exclude.setFixedHeight(26)
        ssid_lay.addWidget(self.edit_exclude)
        self.ssid_row.hide()
        smart_lay.addWidget(self.ssid_row)

        smart_lay.addWidget(self._make_divider())
        self.switch_battery = ToggleSwitch(True)
        smart_lay.addLayout(self._make_switch_row("低电保护 (≤20%关)", self.switch_battery))

        smart_lay.addWidget(self._make_divider())
        self.switch_idle = ToggleSwitch(True)
        smart_lay.addLayout(self._make_switch_row("无设备15分钟关", self.switch_idle))

        smart_lay.addWidget(self._make_divider())
        self.switch_fullscreen = ToggleSwitch(True)
        smart_lay.addLayout(self._make_switch_row("全屏时暂缓关机", self.switch_fullscreen))

        smart_lay.addWidget(self._make_divider())
        self.switch_meeting = ToggleSwitch(False)
        smart_lay.addLayout(self._make_switch_row("会议软件暂缓关机", self.switch_meeting))

        root.addWidget(smart)

        # 操作提示（默认折叠）
        self.lbl_hint = QtWidgets.QLabel("")
        self.lbl_hint.setObjectName("SettingsHint")
        self.lbl_hint.setWordWrap(True)
        self.lbl_hint.hide()
        root.addWidget(self.lbl_hint)

        # 退出按钮
        self.btn_exit = QtWidgets.QPushButton("退出程序")
        self.btn_exit.setObjectName("DangerItemBtn")
        self.btn_exit.setFixedHeight(32)
        self.btn_exit.setCursor(QtCore.Qt.PointingHandCursor)
        root.addWidget(self.btn_exit)

        self._apply_styles()

    def _make_switch_row(self, text: str, switch: ToggleSwitch) -> QtWidgets.QHBoxLayout:
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        lbl = QtWidgets.QLabel(text)
        lbl.setObjectName("SettingsItem")
        row.addWidget(lbl)
        row.addStretch(1)
        row.addWidget(switch)
        return row

    def _make_divider(self) -> QtWidgets.QFrame:
        line = QtWidgets.QFrame()
        line.setObjectName("SettingsDivider")
        line.setFixedHeight(1)
        return line

    def set_hint(self, text: str) -> None:
        if text:
            self.lbl_hint.setText(text)
            self.lbl_hint.show()
        else:
            self.lbl_hint.hide()
        self.adjustSize()

    def show_at(self, global_pos: QtCore.QPoint) -> None:
        self._was_active = False
        self.lbl_hint.hide()
        self.adjustSize()
        pw, ph = self.width(), self.height()
        screen = QtWidgets.QApplication.desktop().availableGeometry(global_pos)
        px = global_pos.x() - pw // 2
        if global_pos.y() > screen.bottom():
            # 任务栏托盘图标：在任务栏上方留出更舒适的间距
            py = screen.bottom() - ph - 26
        else:
            # 桌面或折叠托盘弹层：整体再上移一点，避免遮挡图标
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
                self.hide()
        super().changeEvent(event)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key_Escape:
            self.hide()
            event.accept()
            return
        super().keyPressEvent(event)

    def _apply_styles(self) -> None:
        self.setStyleSheet(
            f"""
            * {{
                font-family: "{FONT_FAMILY}";
            }}
            QFrame#SettingsCard {{
                background-color: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 16px;
            }}
            QLabel#SettingsTitle {{
                font-size: 11px;
                font-weight: 600;
                color: #94A3B8;
                padding-left: 4px;
            }}
            QPushButton#TopLinkBtn {{
                background-color: transparent;
                color: #64748B;
                border: none;
                border-radius: 6px;
                font-size: 12px;
                padding: 0 4px;
            }}
            QPushButton#TopLinkBtn:hover {{
                color: #2563EB;
                background-color: #EFF6FF;
            }}
            QFrame#SettingsSection {{
                background-color: #F8FAFC;
                border: 1px solid #F1F5F9;
                border-radius: 12px;
            }}
            QFrame#SettingsDivider {{
                background-color: #E2E8F0;
                border: none;
            }}
            QLabel#SettingsItem {{
                font-size: 13px;
                color: #0F172A;
            }}
            QLabel#SettingsHint {{
                font-size: 11px;
                color: #64748B;
                padding-left: 4px;
            }}
            QComboBox {{
                background-color: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
                padding: 0 8px;
                font-size: 12px;
                color: #0F172A;
            }}
            QComboBox:focus {{
                border: 1px solid #2563EB;
            }}
            QComboBox::drop-down {{
                border: none;
                width: 24px;
            }}
            QComboBox QAbstractItemView {{
                background-color: #FFFFFF;
                border: 1px solid #E2E8F0;
                selection-background-color: #EFF6FF;
                selection-color: #2563EB;
            }}
            QLineEdit {{
                background-color: #FFFFFF;
                border: 1px solid #E2E8F0;
                border-radius: 8px;
                padding: 0 8px;
                font-size: 12px;
                color: #0F172A;
            }}
            QLineEdit:focus {{
                border: 1px solid #2563EB;
            }}
            QPushButton#DangerItemBtn {{
                background-color: #F8FAFC;
                color: #64748B;
                border: 1px solid #F1F5F9;
                border-radius: 10px;
                font-size: 12px;
                font-weight: 500;
            }}
            QPushButton#DangerItemBtn:hover {{
                background-color: #FEF2F2;
                border: 1px solid #FEE2E2;
                color: #DC2626;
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

        self.bridge = SignalBridge()
        self.bridge.messageSignal.connect(self._set_message)
        self.bridge.stateChangedSignal.connect(self._sync_ui)
        self.bridge.soundSignal.connect(self.sound.play)

        self.orb = FloatingOrb()
        self.panel = ExpandedPanel()
        self.settings_popup = SettingsPopup(show_orb_row=self.tray_available)
        self.tray: QtWidgets.QSystemTrayIcon | None = None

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
        self.config["battery_protect_enabled"] = self.settings_popup.switch_battery.isChecked()
        self.config["idle_off_enabled"] = self.settings_popup.switch_idle.isChecked()
        self.config["defer_fullscreen_enabled"] = self.settings_popup.switch_fullscreen.isChecked()
        self.config["defer_meeting_enabled"] = self.settings_popup.switch_meeting.isChecked()
        try:
            CONFIG_PATH.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _init_ui_state(self) -> None:
        self.settings_popup.switch_auto.setCheckedSilent(self.auto_enabled)
        self.settings_popup.switch_autostart.setCheckedSilent(is_autostart_enabled())
        self.settings_popup.switch_show_orb.setCheckedSilent(self.show_orb)
        self.settings_popup.switch_sound.setCheckedSilent(self.sound.enabled)
        try:
            h = int(self.config.get("shutdown_hour", 23))
            m = int(self.config.get("shutdown_minute", 30))
        except (TypeError, ValueError):
            h, m = 23, 30
        self.panel.spin_hour.setValue(max(0, min(23, h)))
        self.panel.spin_min.setValue(max(0, min(59, m)))
        self._load_smart_controls()

    def _load_smart_controls(self) -> None:
        c = self.config
        sp = self.settings_popup
        mode = c.get("auto_rule_mode", "all")
        idx = sp.combo_rule.findData(mode)
        sp.combo_rule.setCurrentIndex(max(0, idx))
        sp.edit_ssids.setText(", ".join(c.get("auto_ssids", [])))
        sp.edit_exclude.setText(", ".join(c.get("auto_ssid_exclude", [])))
        sp.ssid_row.setVisible(mode == "ssid_list")
        sp.switch_battery.setCheckedSilent(bool(c.get("battery_protect_enabled", True)))
        sp.switch_idle.setCheckedSilent(bool(c.get("idle_off_enabled", True)))
        sp.switch_fullscreen.setCheckedSilent(bool(c.get("defer_fullscreen_enabled", True)))
        sp.switch_meeting.setCheckedSilent(bool(c.get("defer_meeting_enabled", False)))

    @staticmethod
    def _split_csv(text: str) -> list[str]:
        return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]

    def _on_rule_mode_changed(self, index: int) -> None:
        mode = self.settings_popup.combo_rule.itemData(index) or "all"
        self.config["auto_rule_mode"] = mode
        self.settings_popup.ssid_row.setVisible(mode == "ssid_list")
        self._save_config()
        self.sound.play("tap")
        self._prev_auto_target_online = None  # 规则改变后允许立即重判
        self._wake_event.set()

    def _on_ssid_edit_finished(self) -> None:
        self.config["auto_ssids"] = self._split_csv(self.settings_popup.edit_ssids.text())
        self.config["auto_ssid_exclude"] = self._split_csv(self.settings_popup.edit_exclude.text())
        self._save_config()
        self.settings_popup.set_hint("自动网络条件已保存")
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

        self.panel.closed.connect(self.collapse_panel)
        self.panel.settingsRequested.connect(self._open_settings_from_panel)
        self.settings_popup.panelRequested.connect(self._open_panel_from_settings)
        self.panel.btn_open_hs.clicked.connect(lambda: self._trigger_hotspot(True))
        self.panel.btn_close_hs.clicked.connect(lambda: self._trigger_hotspot(False))
        self.panel.btn_set_sd.clicked.connect(self._on_schedule_shutdown)
        self.panel.btn_cancel_sd.clicked.connect(self._on_cancel_shutdown)

        self.settings_popup.switch_auto.toggled.connect(self._on_auto_toggle)
        self.settings_popup.switch_autostart.toggled.connect(self._on_autostart_toggle)
        self.settings_popup.switch_sound.toggled.connect(self._on_sound_toggle)
        self.settings_popup.switch_show_orb.toggled.connect(self._on_show_orb_toggle)
        self.settings_popup.btn_exit.clicked.connect(self._on_exit_clicked)

        sp = self.settings_popup
        sp.combo_rule.currentIndexChanged.connect(self._on_rule_mode_changed)
        sp.edit_ssids.editingFinished.connect(self._on_ssid_edit_finished)
        sp.edit_exclude.editingFinished.connect(self._on_ssid_edit_finished)
        for switch, key in (
            (sp.switch_battery, "battery_protect_enabled"),
            (sp.switch_idle, "idle_off_enabled"),
            (sp.switch_fullscreen, "defer_fullscreen_enabled"),
            (sp.switch_meeting, "defer_meeting_enabled"),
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

    def _open_settings_from_panel(self) -> None:
        # 用当前光标位置（设置按钮处）定位右键卡片，保持一致的空间连贯性
        pos = QtGui.QCursor.pos()
        self._show_settings_popup(pos)

    def _open_panel_from_settings(self) -> None:
        if self.settings_popup.isVisible():
            self.settings_popup.hide()
        self.expand_panel(play_sound=True)

    def _show_settings_popup(self, global_pos: QtCore.QPoint) -> None:
        already_visible = self.settings_popup.isVisible()
        if self.is_expanded:
            self.collapse_panel(play_sound=False)
        self.settings_popup.switch_auto.setCheckedSilent(self.auto_enabled)
        self.settings_popup.switch_show_orb.setCheckedSilent(self.show_orb)
        self.settings_popup.switch_autostart.setCheckedSilent(is_autostart_enabled())
        self.settings_popup.switch_sound.setCheckedSilent(self.sound.enabled)
        self._load_smart_controls()
        self.settings_popup.show_at(global_pos)
        if not already_visible:
            self.sound.play("tap")

    def _on_tray_activated(self, reason: QtWidgets.QSystemTrayIcon.ActivationReason) -> None:
        if reason == QtWidgets.QSystemTrayIcon.Trigger:
            QtCore.QTimer.singleShot(0, self._handle_tray_left_click)
        elif reason == QtWidgets.QSystemTrayIcon.Context:
            pos = QtGui.QCursor.pos()
            QtCore.QTimer.singleShot(0, lambda p=pos: self._show_settings_popup(p))

    def _handle_tray_left_click(self) -> None:
        if self.settings_popup.isVisible():
            self.settings_popup.hide()
        self.toggle_panel()

    def set_orb_visible(self, visible: bool, notify: bool = False) -> None:
        if not visible and not self.tray_available:
            self.settings_popup.switch_show_orb.setCheckedSilent(True)
            self._set_message("系统托盘不可用，无法隐藏桌面悬浮球")
            return

        self.show_orb = visible
        self.settings_popup.switch_show_orb.setCheckedSilent(visible)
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
            x = screen.right() - ORB_WIDGET_SIZE - 16
            y = screen.bottom() - ORB_WIDGET_SIZE - 36
        clamped = self.orb._clamp_pos(QtCore.QPoint(x, y))
        self.orb.move(clamped)

    def _position_panel(self) -> None:
        self.panel.adjustSize()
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
        if self.is_expanded:
            self.collapse_panel()
        else:
            self.expand_panel()

    def expand_panel(self, play_sound: bool = True) -> None:
        already_visible = self.is_expanded and self.panel.isVisible()
        if self.settings_popup.isVisible():
            self.settings_popup.hide()
        self.is_expanded = True
        self._sync_ui()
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
        self.settings_popup.switch_sound.setCheckedSilent(checked)
        self._save_config()

    def _on_exit_clicked(self) -> None:
        self.sound.play("cancel")
        QtCore.QTimer.singleShot(180, self.quit_app)

    def _on_auto_toggle(self, checked: bool) -> None:
        self.sound.play("tap")
        self.auto_enabled = checked
        self.settings_popup.switch_auto.setCheckedSilent(checked)
        self._manual_suppressed = False
        self._last_auto_attempt = 0.0
        self._save_config()
        msg = "已开启联网自动开热点" if checked else "已关闭联网自动开热点"
        if self.settings_popup.isVisible():
            self.settings_popup.set_hint(msg)
        self._set_message(msg)
        self._sync_ui()

    def _on_autostart_toggle(self, checked: bool) -> None:
        ok, msg = set_autostart(checked)
        self.sound.play("tap" if ok else "cancel")
        if not ok:
            self.settings_popup.switch_autostart.setCheckedSilent(is_autostart_enabled())
        else:
            self.settings_popup.switch_autostart.setCheckedSilent(checked)
        if self.settings_popup.isVisible():
            self.settings_popup.set_hint(msg)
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
                else:
                    self.hotspot_clients = 0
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
        check_fullscreen = self.settings_popup.switch_fullscreen.isChecked()
        check_meeting = self.settings_popup.switch_meeting.isChecked()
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
        if self.hotspot_state == "On":
            parts = [f"已连接 {self.hotspot_clients} 台设备" if self.hotspot_clients > 0 else "暂无设备连接"]
            if self.hotspot_on_since is not None:
                dur = self._format_duration((datetime.now() - self.hotspot_on_since).total_seconds())
                parts.append(f"本次已开 {dur}")
            if self.hotspot_clients == 0 and self.config.get("idle_off_enabled", True):
                idle_min = int(self.config.get("idle_off_minutes", 15))
                parts.append(f"{idle_min}m 无设备自动关")
            return " · ".join(parts)
        if self._last_auto_off_reason:
            return self._last_auto_off_reason
        if self._battery_low_active and self.auto_enabled and self.config.get("battery_protect_enabled", True):
            return "低电量保护中，暂不自动开热点"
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
                    return "仅插网线时自动开热点（当前未接网线）"
                return f"当前网络不在自动开启范围"
        if self._manual_suppressed and self.auto_enabled:
            return "已手动关闭，本次网络下不再自动开启"
        return ""

    def _sync_ui(self) -> None:
        now = datetime.now()
        self._check_shutdown_trigger(now)

        self.orb.update_state(
            online=self.internet_online,
            auto_enabled=self.auto_enabled,
            hotspot_state=self.hotspot_state,
            has_shutdown=self.shutdown_target is not None,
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

        # 更新热点设备数 / 开启时长 / 策略原因说明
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
            defer_note = f"（已顺延 {self._shutdown_defer_count} 次）" if self._shutdown_defer_count else ""
            self.panel.lbl_shutdown.setText(
                f"将在 {day_label} {self.shutdown_target.strftime('%H:%M')} 关机{defer_note} · 剩余 {rem}"
            )
            self.panel.lbl_shutdown.setStyleSheet("color: #D97706; font-size: 11px;")
            tooltip = f"{net_text} · {hs_text}\n将在 {day_label} {self.shutdown_target.strftime('%H:%M')} 关机（剩余 {rem}）"
        else:
            self.panel.lbl_shutdown.setText("未设定定时关机")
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
        self._save_config()
        if self._ipc_server is not None:
            self._ipc_server.close()
            QtNetwork.QLocalServer.removeServer(SINGLE_INSTANCE_IPC)
            self._ipc_server = None
        if self.tray is not None:
            self.tray.hide()
        self.settings_popup.close()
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
