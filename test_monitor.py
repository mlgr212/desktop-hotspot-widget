"""方案 B 测试：网络地址变更事件唤醒、前后台分层轮询间隔与轮询去重。"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import app  # noqa: E402
import hotspot  # noqa: E402
from PyQt5 import QtWidgets  # noqa: E402


class NetworkChangeListenerTests(unittest.TestCase):
    def test_listener_starts_and_stops_cleanly(self) -> None:
        self.assertTrue(hasattr(hotspot, "NetworkChangeListener"))
        listener = hotspot.NetworkChangeListener(lambda: None)
        listener.start()
        try:
            self.assertIsNotNone(listener._hev)
            self.assertTrue(listener._thread is not None and listener._thread.is_alive())
        finally:
            t0 = time.monotonic()
            listener.stop()
            elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 2.0, "listener.stop() should not hang")
        self.assertFalse(listener._thread.is_alive())


class MonitorSchedulingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def _make_controller(self) -> app.DesktopWidgetApp:
        tmp = Path(tempfile.mkdtemp(prefix="dw_test_mon_"))
        with (
            mock.patch.object(app, "CONFIG_PATH", tmp / "config.json"),
            mock.patch.object(app, "SINGLE_INSTANCE_IPC", f"DW_Test_Mon_{os.getpid()}_{time.time_ns()}"),
            mock.patch.object(app.threading, "Thread", return_value=mock.MagicMock()),
            mock.patch.object(app, "abort_system_shutdown"),
        ):
            ctl = app.DesktopWidgetApp()
        return ctl

    def test_hotspot_poll_interval_depends_on_panel_visibility(self) -> None:
        ctl = self._make_controller()
        try:
            ctl.is_expanded = False
            self.assertGreaterEqual(ctl._hotspot_poll_interval(), 30.0)
            ctl.is_expanded = True
            ctl.panel.show()
            self.assertLessEqual(ctl._hotspot_poll_interval(), 10.0)
            self.assertGreater(ctl._hotspot_poll_interval(), 0)
        finally:
            ctl.running = False

    def test_poll_hotspot_once_dedupes_concurrent_runs(self) -> None:
        ctl = self._make_controller()
        active = 0
        max_active = 0
        lock = threading.Lock()

        def slow_status():
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.1)
            with lock:
                active -= 1
            return hotspot.HotspotStatus(ok=True, state="On")

        try:
            with mock.patch.object(app, "get_hotspot_status", side_effect=slow_status):
                threads = [threading.Thread(target=ctl._poll_hotspot_once) for _ in range(5)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=2)
            self.assertEqual(max_active, 1, "concurrent polls must not overlap PowerShell calls")
        finally:
            ctl.running = False

    def test_network_change_event_wakes_monitor_immediately(self) -> None:
        ctl = self._make_controller()
        calls: list[float] = []

        def fake_online(timeout: float = 1.5) -> bool:
            calls.append(time.monotonic())
            return True

        orig_wait = ctl._wake_event.wait

        def controlled_wait(timeout=None):
            # Simulate a 45s background timeout, but wake early once after first check
            if len(calls) == 1 and timeout is not None and timeout > 5:
                ctl._wake_event.set()
            return orig_wait(0.05 if len(calls) >= 2 else 0.1)

        try:
            ctl.is_expanded = False
            with (
                mock.patch.object(app, "is_internet_connected", side_effect=fake_online),
                mock.patch.object(
                    app, "get_hotspot_status", return_value=hotspot.HotspotStatus(ok=True, state="On")
                ),
                mock.patch.object(hotspot, "NetworkChangeListener", create=True) as listener_cls,
            ):
                # Prevent real listener creation from interfering
                listener_cls.return_value.start.return_value = None
                listener_cls.return_value.stop.return_value = None
                ctl._wake_event.wait = controlled_wait  # type: ignore[method-assign]
                orig_run = ctl.running

                def stop_after_two(*_a, **_k):
                    if len(calls) >= 2:
                        ctl.running = False

                ctl.bridge.stateChangedSignal.connect(stop_after_two)
                t0 = time.monotonic()
                ctl._monitor_loop()
                elapsed = time.monotonic() - t0
                ctl._wake_event.wait = orig_wait  # type: ignore[method-assign]
            self.assertGreaterEqual(len(calls), 2)
            self.assertLess(elapsed, 2.0, "network wake event should cut sleep short")
        finally:
            ctl.running = False


if __name__ == "__main__":
    unittest.main()
