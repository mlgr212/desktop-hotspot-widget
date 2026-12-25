"""四个新方向的测试：网络规则、电池/空闲防忘关、设备数与时长显示、全屏/会议暂缓关机。"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import app  # noqa: E402
import hotspot  # noqa: E402
from PyQt5 import QtWidgets  # noqa: E402


class NetworkRuleTests(unittest.TestCase):
    def test_rule_matching_modes_and_blacklist(self) -> None:
        self.assertTrue(hasattr(hotspot, "is_auto_rule_satisfied"))
        f = hotspot.is_auto_rule_satisfied
        # all 模式：任何联网即可
        self.assertTrue(f("all", [], ["iPhone"], True, "HomeWiFi", False))
        # ethernet_only
        self.assertTrue(f("ethernet_only", [], [], True, "", True))
        self.assertFalse(f("ethernet_only", [], [], True, "CampusNet", False))
        # ssid_list 大小写不敏感
        self.assertTrue(f("ssid_list", ["campusnet", "Office_5G"], [], True, "CampusNet", False))
        self.assertFalse(f("ssid_list", ["CampusNet"], [], True, "HomeWiFi", False))
        self.assertFalse(f("ssid_list", ["CampusNet"], [], True, "", False))
        # 黑名单前缀优先
        self.assertFalse(f("all", [], ["iPhone"], True, "iPhone 15 Pro", False))
        self.assertFalse(f("ssid_list", ["Xiaomi"], ["Xiaomi"], True, "Xiaomi", False))


class HotspotStatusParsingTests(unittest.TestCase):
    def test_client_count_parsed_from_script_output(self) -> None:
        with mock.patch.object(
            hotspot, "_run_powershell", return_value=(0, "STATE:On\nCLIENTS:3\n", "")
        ):
            st = hotspot.get_hotspot_status()
        self.assertTrue(st.ok)
        self.assertEqual(st.state, "On")
        self.assertEqual(st.clients, 3)


class PowerAndShutdownCheckTests(unittest.TestCase):
    def test_power_status_struct_layout_and_parser(self) -> None:
        self.assertTrue(hasattr(hotspot, "parse_power_status"))
        # 电池供电 18%：(ac=0, percent=18)
        self.assertEqual(hotspot.parse_power_status(0, 18, 128), (False, 18))
        # 交流电 100%：(ac=1, percent=100)
        self.assertEqual(hotspot.parse_power_status(1, 100, 128), (True, 100))
        # 台式机无电池 (percent=255) -> 视为接通电源保护不误触发
        on_ac, pct = hotspot.parse_power_status(0, 255, 255)
        self.assertTrue(on_ac)
        self.assertIsNone(pct)


class SmartControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dw_test_smart_"))
        p1 = mock.patch.object(app, "CONFIG_PATH", self.tmp / "config.json")
        p2 = mock.patch.object(
            app, "SINGLE_INSTANCE_IPC", f"DW_Test_Smart_{os.getpid()}_{time.time_ns()}"
        )
        p3 = mock.patch.object(app.threading, "Thread", return_value=mock.MagicMock())
        p4 = mock.patch.object(app, "abort_system_shutdown")
        for p in (p1, p2, p3, p4):
            p.start()
            self.addCleanup(p.stop)
        self.ctl = app.DesktopWidgetApp()
        self.ctl.sound.enabled = False

    def tearDown(self) -> None:
        self.ctl.running = False
        if self.ctl.tray is not None:
            self.ctl.tray = None

    def test_low_battery_turns_off_hotspot_and_holds_until_hysteresis_recovery(self) -> None:
        ctl = self.ctl
        ctl.hotspot_state = "On"
        self.assertTrue(hasattr(ctl, "_apply_battery_and_idle_policy"))
        with (
            mock.patch.object(app, "get_power_status", return_value=(False, 18)),
            mock.patch.object(app, "set_hotspot", return_value=hotspot.HotspotStatus(True, "Off")) as app_sh,
        ):
            ctl._apply_battery_and_idle_policy(now_ts=1000.0)
            self.assertTrue(app_sh.called, "low battery should turn off hotspot")
            self.assertFalse(ctl._manual_suppressed, "auto battery-off must not set manual suppression")
            self.assertTrue(ctl._battery_low_active)
            self.assertIn("低电量", ctl._last_auto_off_reason)

        # 回升到 25%：仍在回差区间，不解除抑制
        ctl._update_battery_guard(False, 25)
        self.assertTrue(ctl._battery_low_active)
        # 回升到 32%：解除低电抑制
        ctl._update_battery_guard(False, 32)
        self.assertFalse(ctl._battery_low_active)
        # 再次掉到低电后，切换为交流供电立即解除低电抑制
        ctl._update_battery_guard(False, 15)
        self.assertTrue(ctl._battery_low_active)
        ctl._update_battery_guard(True, 15)
        self.assertFalse(ctl._battery_low_active)

    def test_idle_no_clients_timeout_closes_hotspot_and_resets_on_clients(self) -> None:
        ctl = self.ctl
        ctl.hotspot_state = "On"
        ctl._hotspot_idle_since = None
        now = time.monotonic()
        # 有设备连接：记录/保持无空闲计时
        ctl._update_idle_timer(clients=2, state="On", now_ts=now)
        self.assertIsNone(ctl._hotspot_idle_since)
        # 无设备连接：开始计时
        ctl._update_idle_timer(clients=0, state="On", now_ts=now)
        self.assertEqual(ctl._hotspot_idle_since, now)
        # 10 分钟：还没到 15 分钟
        should_close = ctl._update_idle_timer(clients=0, state="On", now_ts=now + 600)
        self.assertFalse(should_close)
        # 中间有设备连上再断开：重新计时
        ctl._update_idle_timer(clients=1, state="On", now_ts=now + 700)
        self.assertIsNone(ctl._hotspot_idle_since)
        ctl._update_idle_timer(clients=0, state="On", now_ts=now + 720)
        self.assertFalse(ctl._update_idle_timer(clients=0, state="On", now_ts=now + 1400))
        self.assertTrue(ctl._update_idle_timer(clients=0, state="On", now_ts=now + 720 + 901))

    def test_hotspot_on_duration_and_clients_displayed(self) -> None:
        ctl = self.ctl
        ctl.panel.show()
        ctl.hotspot_state = "On"
        ctl.hotspot_clients = 2
        ctl._last_auto_off_reason = ""
        ctl.hotspot_on_since = datetime.now() - timedelta(minutes=65)
        ctl._sync_ui()
        self.assertIn("2", ctl.panel.lbl_hs_info.text())
        self.assertIn("1h 05m", ctl.panel.lbl_hs_info.text())
        self.assertTrue(ctl.panel.lbl_hs_info.isVisible())

    def test_fullscreen_or_meeting_defers_shutdown_by_10_minutes(self) -> None:
        ctl = self.ctl
        now = datetime.now()
        old_target = now - timedelta(seconds=1)
        ctl.shutdown_target = old_target
        with (
            mock.patch.object(app, "should_defer_shutdown", return_value=(True, "检测到全屏应用")) as sd,
            mock.patch.object(app, "execute_shutdown_now") as ex,
        ):
            ctl._check_shutdown_trigger(now)
        self.assertFalse(ex.called, "must not shutdown when fullscreen/meeting active")
        self.assertIsNotNone(ctl.shutdown_target)
        self.assertGreater((ctl.shutdown_target - now).total_seconds(), 9 * 60)
        self.assertIn("顺延", ctl.panel.lbl_shutdown.text())

        # 非全屏/非会议时正常触发
        ctl.shutdown_target = datetime.now() - timedelta(seconds=1)
        with mock.patch.object(app, "execute_shutdown_now") as ex:
            ctl._check_shutdown_trigger(datetime.now())
        self.assertTrue(ex.called)
        self.assertIsNone(ctl.shutdown_target)

    def test_defer_limit_stops_infinite_extension(self) -> None:
        ctl = self.ctl
        ctl.shutdown_target = datetime.now() - timedelta(seconds=1)
        ctl._shutdown_defer_count = 6
        with mock.patch.object(app, "execute_shutdown_now") as ex:
            ctl._check_shutdown_trigger(datetime.now())
        self.assertTrue(ex.called, "after max defer count, shutdown must proceed")


if __name__ == "__main__":
    unittest.main()


class NavigationAndFooterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.qt_app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="dw_test_nav_"))
        for p in (
            mock.patch.object(app, "CONFIG_PATH", self.tmp / "config.json"),
            mock.patch.object(app, "SINGLE_INSTANCE_IPC", f"DW_Test_Nav_{os.getpid()}_{time.time_ns()}"),
            mock.patch.object(app.threading, "Thread", return_value=mock.MagicMock()),
            mock.patch.object(app, "abort_system_shutdown"),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.ctl = app.DesktopWidgetApp()
        self.ctl.sound.enabled = False

    def tearDown(self) -> None:
        self.ctl.running = False
        self.ctl.tray = None
        self.ctl.panel.hide()
        self.ctl.settings_popup.hide()

    def test_bottom_message_label_removed(self) -> None:
        self.assertFalse(hasattr(self.ctl.panel, "lbl_msg"), "bottom footer message label must be removed")
        # _set_message 仍可被后台逻辑安全调用且不报错
        self.ctl._set_message("已取消定时关机")

    def test_panel_has_settings_entry(self) -> None:
        panel = self.ctl.panel
        self.assertTrue(hasattr(panel, "btn_settings"))
        fired = []
        panel.settingsRequested.connect(lambda: fired.append(1))
        panel.btn_settings.click()
        self.assertEqual(fired, [1])

    def test_settings_has_panel_entry(self) -> None:
        sp = self.ctl.settings_popup
        self.assertTrue(hasattr(sp, "btn_back_panel"))
        fired = []
        sp.panelRequested.connect(lambda: fired.append(1))
        sp.btn_back_panel.click()
        self.assertEqual(fired, [1])

    def test_bidirectional_navigation_via_controller(self) -> None:
        ctl = self.ctl
        ctl.expand_panel(play_sound=False)
        ctl.panel.btn_settings.click()
        self.assertFalse(ctl.is_expanded)
        self.assertFalse(ctl.panel.isVisible())
        self.assertTrue(ctl.settings_popup.isVisible())

        ctl.settings_popup.btn_back_panel.click()
        self.assertFalse(ctl.settings_popup.isVisible())
        self.assertTrue(ctl.is_expanded)
        self.assertTrue(ctl.panel.isVisible())
