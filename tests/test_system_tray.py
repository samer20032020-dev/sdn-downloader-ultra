"""Unit tests for Windows System Tray & close-to-tray background behavior."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import main


class _FakeWindow:
    def __init__(self, native=None):
        self.native = native
        self.hide_calls = 0
        self.show_calls = 0
        self.restore_calls = 0
        self.destroy_calls = 0

    def hide(self):
        self.hide_calls += 1

    def show(self):
        self.show_calls += 1

    def restore(self):
        self.restore_calls += 1

    def destroy(self):
        self.destroy_calls += 1


class _FakeForm:
    def __init__(self):
        self.Visible = True
        self.ShowInTaskbar = True
        self.WindowState = 0
        self.IsDisposed = False
        self.InvokeRequired = False
        self.hide_calls = 0
        self.show_calls = 0
        self.activate_calls = 0
        self.front_calls = 0
        self.close_calls = 0

    def Hide(self):
        self.Visible = False
        self.hide_calls += 1

    def Show(self):
        self.Visible = True
        self.show_calls += 1

    def Activate(self):
        self.activate_calls += 1

    def BringToFront(self):
        self.front_calls += 1

    def Close(self):
        self.close_calls += 1


class _FakeTrayIcon:
    def __init__(self):
        self.Visible = True
        self.disposed = False
        self.balloons = []

    def ShowBalloonTip(self, timeout, title, text, icon):
        self.balloons.append((timeout, title, text))

    def Dispose(self):
        self.disposed = True


def _make_stub_api(tmp_home):
    api = object.__new__(main.DownloaderBridgeAPI)
    api._config_lock = threading.RLock()
    api._tray_lock = threading.Lock()
    api._scheduler_stop = threading.Event()
    api._restore_event_stop = threading.Event()
    api._restore_event_handle = None
    api.save_dir = str(tmp_home)
    api._light_theme = False
    api._minimize_to_tray = True
    api._force_quit = False
    api._update_restart_started = False
    api._hidden_to_tray = False
    api._main_hidden_by_user = False
    api._tray_icon = None
    api._tray_menu = None
    api._tray_handlers = []
    api._tray_balloon_shown = False
    api._sniffer_win = None
    api._youtube_browser_win = None
    api._window = None
    api.stop_airbeam_share = mock.MagicMock()
    return api


class TestSystemTrayBehavior(unittest.TestCase):
    def test_minimize_to_tray_defaults_true_and_persists(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch("os.path.expanduser", return_value=td):
                api = _make_stub_api(td)
                self.assertTrue(api._load_minimize_to_tray_pref())

                res = api.set_minimize_to_tray(False)
                self.assertEqual(res, {"ok": True, "enabled": False})
                self.assertFalse(api.get_minimize_to_tray())

                cfg_path = Path(td) / ".sdn_config.json"
                data = json.loads(cfg_path.read_text(encoding="utf-8"))
                self.assertIs(data["minimize_to_tray"], False)
                self.assertFalse(api._load_minimize_to_tray_pref())

                api.set_minimize_to_tray(True)
                self.assertTrue(api._load_minimize_to_tray_pref())

    def test_handle_main_closing_hides_to_tray_when_enabled(self):
        with tempfile.TemporaryDirectory() as td:
            api = _make_stub_api(td)
            form = _FakeForm()
            win = _FakeWindow(native=form)
            tray = _FakeTrayIcon()
            api._window = win
            api._tray_icon = tray

            with mock.patch.object(api, "init_system_tray", return_value=True):
                should_close = api.handle_main_closing()

            self.assertFalse(should_close)
            self.assertTrue(api._hidden_to_tray)
            self.assertFalse(form.ShowInTaskbar)
            self.assertEqual(form.hide_calls, 1)
            self.assertFalse(api._scheduler_stop.is_set())

    def test_handle_main_closing_falls_back_if_tray_unavailable(self):
        with tempfile.TemporaryDirectory() as td:
            api = _make_stub_api(td)
            win = _FakeWindow()
            api._window = win

            with mock.patch.object(api, "init_system_tray", return_value=False):
                should_close = api.handle_main_closing()

            self.assertTrue(should_close)
            self.assertFalse(api._hidden_to_tray)
            self.assertTrue(api._scheduler_stop.is_set())

    def test_handle_main_closing_exits_when_disabled(self):
        with tempfile.TemporaryDirectory() as td:
            api = _make_stub_api(td)
            api._minimize_to_tray = False
            tray = _FakeTrayIcon()
            api._tray_icon = tray
            api._window = _FakeWindow()

            should_close = api.handle_main_closing()

            self.assertTrue(should_close)
            self.assertTrue(tray.disposed)
            self.assertFalse(tray.Visible)
            self.assertTrue(api._scheduler_stop.is_set())

    def test_quit_app_disposes_tray_and_allows_close(self):
        with tempfile.TemporaryDirectory() as td:
            api = _make_stub_api(td)
            form = _FakeForm()
            win = _FakeWindow(native=form)
            tray = _FakeTrayIcon()
            api._window = win
            api._tray_icon = tray

            res = api.quit_app()

            self.assertTrue(res["ok"])
            self.assertTrue(api._force_quit)
            self.assertTrue(tray.disposed)
            self.assertFalse(tray.Visible)
            self.assertIsNone(api._tray_icon)
            self.assertTrue(api.handle_main_closing())

    def test_restore_from_tray_restores_taskbar_and_window(self):
        with tempfile.TemporaryDirectory() as td:
            api = _make_stub_api(td)
            form = _FakeForm()
            form.ShowInTaskbar = False
            form.Visible = False
            win = _FakeWindow(native=form)
            api._window = win
            api._hidden_to_tray = True
            api._main_hidden_by_user = True

            res = api.restore_from_tray()

            self.assertTrue(res["ok"])
            self.assertFalse(api._hidden_to_tray)
            self.assertFalse(api._main_hidden_by_user)
            self.assertTrue(form.ShowInTaskbar)
            self.assertTrue(form.Visible)
            self.assertEqual(form.show_calls, 1)
            self.assertEqual(form.activate_calls, 1)
            self.assertEqual(win.show_calls, 1)

    def test_ui_exposes_minimize_to_tray_toggle(self):
        html = (Path(main.__file__).resolve().parent / "ui" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="minimizeToTrayToggle"', html)
        self.assertIn("set_minimize_to_tray", html)

    def test_hotpatch_min_core_version_requires_tray_core(self):
        import bundle_updater
        self.assertGreaterEqual(
            bundle_updater.version_key(bundle_updater.MIN_CORE_VERSION),
            (1, 0, 161, 0),
        )


if __name__ == "__main__":
    unittest.main()
