import glob
import hashlib
import os
import re
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from modules.qt_compat import QApplication
from modules.updater import (
    DEFAULT_CHECK_INTERVAL_MIN,
    get_check_interval_ms,
    compute_file_sha256,
    parse_sha256sums,
    verify_downloaded_sha256,
    fetch_latest_release_conditional,
    apply_windows_self_update,
    cleanup_old_update_artifacts,
    UpdateAvailableDialog,
)
from modules.win_effects import (
    build_startup_command,
    make_monitor_key,
    clamp_rect_to_bounds,
    save_monitor_geometry,
    load_monitor_geometry,
)
from modules.bt_battery_monitor import BluetoothBatteryWorker
from modules.overlay_window import LyricOverlayWindow
from modules.settings_dialog import SettingsDialog
from modules.system_tray import SystemTrayManager
from modules.media_listener import MediaState
from modules.version import APP_VERSION
from modules.i18n import STRINGS, APP_LANGUAGES, tr


class _DummyProvider:
    cache = None

    def fetch_lyrics(self, title, artist="", duration=0.0, video_id="", ytdlp_meta=None):
        return None

    def clean_title(self, t):
        return t


class _DummyListener:
    def send_control(self, action, value=None):
        pass


class TestPhase4UpdaterETagAndSha256(unittest.TestCase):
    def test_check_interval_clamped_30_to_60_minutes(self):
        self.assertEqual(get_check_interval_ms(DEFAULT_CHECK_INTERVAL_MIN), 45 * 60 * 1000)
        self.assertEqual(get_check_interval_ms(1), 30 * 60 * 1000)
        self.assertEqual(get_check_interval_ms(120), 60 * 60 * 1000)
        self.assertEqual(get_check_interval_ms(35), 35 * 60 * 1000)

    def test_sha256_parse_and_verify(self):
        with tempfile.TemporaryDirectory() as td:
            fp = os.path.join(td, "LyricNow.exe")
            payload = b"MZ" + b"LyricNowTestBinaryPayload" * 100
            with open(fp, "wb") as f:
                f.write(payload)

            expected = hashlib.sha256(payload).hexdigest().lower()
            self.assertEqual(compute_file_sha256(fp), expected)

            sums_txt = f"# comment\n{expected.upper()}  dist/LyricNow.exe\n"
            self.assertEqual(parse_sha256sums(sums_txt, "LyricNow.exe"), expected)
            self.assertEqual(parse_sha256sums(f"{expected} *LyricNow.exe"), expected)

            ok, actual = verify_downloaded_sha256(fp, expected)
            self.assertTrue(ok)
            self.assertEqual(actual, expected)

            bad_ok, _ = verify_downloaded_sha256(fp, "0" * 64)
            self.assertFalse(bad_ok)

    def test_conditional_etag_304_and_200_and_rate_limit(self):
        cached = {"version": "v1.3.2", "download_url": "https://example/LyricNow.exe"}

        # 1. HTTP 304 Not Modified returns cached release & preserves ETag
        resp_304 = MagicMock(status_code=304, headers={})
        with patch("modules.updater.requests.get", return_value=resp_304) as mock_get:
            res = fetch_latest_release_conditional(etag='W/"abc123"', cached_release=cached)
            self.assertEqual(res["status"], "not_modified")
            self.assertEqual(res["etag"], 'W/"abc123"')
            self.assertEqual(res["release"]["version"], "v1.3.2")
            sent_headers = mock_get.call_args.kwargs.get("headers") or {}
            self.assertEqual(sent_headers.get("If-None-Match"), 'W/"abc123"')

        # 2. HTTP 200 OK extracts ETag, exe asset & SHA256SUMS.txt URL
        resp_200 = MagicMock(
            status_code=200,
            headers={"ETag": 'W/"new999"'},
            json=lambda: {
                "tag_name": "v1.4.0",
                "html_url": "https://github.com/quanganh296/MyLyricForMusic/releases/tag/v1.4.0",
                "body": "Changelog",
                "assets": [
                    {"name": "LyricNow.exe", "browser_download_url": "https://dl/LyricNow.exe", "size": 12345678},
                    {"name": "SHA256SUMS.txt", "browser_download_url": "https://dl/SHA256SUMS.txt", "size": 90},
                ],
            },
        )
        with patch("modules.updater.requests.get", return_value=resp_200):
            res2 = fetch_latest_release_conditional(etag='W/"abc123"', require_asset_ready=True)
            self.assertEqual(res2["status"], "ok")
            self.assertEqual(res2["etag"], 'W/"new999"')
            self.assertEqual(res2["release"]["version"], "v1.4.0")
            self.assertEqual(res2["release"]["sha256_url"], "https://dl/SHA256SUMS.txt")

        # 3. HTTP 403 rate limited degrades safely
        resp_403 = MagicMock(status_code=403, headers={})
        with patch("modules.updater.requests.get", return_value=resp_403):
            res3 = fetch_latest_release_conditional(etag='W/"abc123"', cached_release=cached)
            self.assertEqual(res3["status"], "rate_limited")
            self.assertEqual(res3["release"]["version"], "v1.3.2")

    def test_rename_swap_on_exit_and_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            cur_exe = os.path.join(td, "LyricNow.exe")
            new_exe = os.path.join(td, "LyricNow_update.exe")
            with open(cur_exe, "wb") as f:
                f.write(b"OLD_VERSION_BYTES")
            with open(new_exe, "wb") as f:
                f.write(b"NEW_VERSION_BYTES")

            ok = apply_windows_self_update(new_exe, cur_exe, relaunch=False)
            self.assertTrue(ok)
            self.assertFalse(os.path.exists(new_exe))
            self.assertTrue(os.path.exists(cur_exe + ".old"))
            with open(cur_exe, "rb") as f:
                self.assertEqual(f.read(), b"NEW_VERSION_BYTES")

            cleanup_old_update_artifacts(td)
            self.assertFalse(os.path.exists(cur_exe + ".old"))
            self.assertTrue(os.path.exists(cur_exe))


class TestPhase4StartupMonitorGeometryAndManifest(unittest.TestCase):
    def test_build_startup_command_frozen_and_source(self):
        cmd_frozen = build_startup_command(executable=r"D:\Apps\LyricNow.exe", frozen=True)
        self.assertEqual(cmd_frozen, f'"{os.path.abspath(r"D:/Apps/LyricNow.exe")}"')

        cmd_src = build_startup_command(
            executable=sys.executable,
            script_path=os.path.join(ROOT_DIR, "app.py"),
            frozen=False,
        )
        self.assertIn("app.py", cmd_src)
        self.assertTrue(cmd_src.startswith('"'))

    def test_per_monitor_geometry_save_load_and_clamp(self):
        k1 = make_monitor_key(r"\\.\DISPLAY1", (0, 0, 1920, 1080))
        k2 = make_monitor_key(r"\\.\DISPLAY2", (1920, 0, 2560, 1440))
        self.assertNotEqual(k1, k2)

        store = save_monitor_geometry({}, k1, mode=2, rect=(120, 80, 680, 220))
        store = save_monitor_geometry(store, k2, mode=1, rect=(2100, 140, 960, 440))

        loaded_1 = load_monitor_geometry(store, k1, mode=2, bounds=(0, 0, 1920, 1040))
        self.assertEqual(loaded_1, (120, 80, 680, 220))

        loaded_2 = load_monitor_geometry(store, k2, mode=1, bounds=(1920, 0, 2560, 1400))
        self.assertEqual(loaded_2, (2100, 140, 960, 440))

        # Off-screen / oversized rect gets clamped safely inside available monitor bounds
        clamped = clamp_rect_to_bounds((3000, 2000, 2200, 1500), (0, 0, 1366, 728), min_w=280, min_h=68)
        self.assertEqual(clamped, (0, 0, 1366, 728))

        # DPI scaling shift on same monitor falls back cleanly by monitor name prefix
        k1_scaled = make_monitor_key(r"\\.\DISPLAY1", (0, 0, 1280, 720))
        loaded_scaled = load_monitor_geometry(store, k1_scaled, mode=2, bounds=(0, 0, 1280, 680))
        self.assertIsNotNone(loaded_scaled)
        self.assertEqual(loaded_scaled, (120, 80, 680, 220))

    def test_manifest_has_per_monitor_dpi_v2_and_valid_xml(self):
        mf_path = os.path.join(ROOT_DIR, "LyricNow.manifest")
        tree = ET.parse(mf_path)
        root = tree.getroot()
        self.assertEqual(root.attrib.get("manifestVersion"), "1.0")
        with open(mf_path, "r", encoding="utf-8") as f:
            raw = f.read()
        self.assertIn("PerMonitorV2", raw)
        self.assertIn("true/pm", raw)
        ver_dot = APP_VERSION.lstrip("v") + ".0"
        self.assertIn(f'version="{ver_dot}"', raw)


class TestPhase4ResourceOptimizationAndUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _make_settings(self, **overrides):
        cfg = {
            "font_family": "Segoe UI",
            "font_size": 22,
            "color_highlight": "#38bdf8",
            "bg_opacity": 0.78,
            "display_mode": 2,
            "karaoke_show_video": False,
            "app_lang": "vi",
            "enable_translation": False,
            "enable_romanization": False,
            "translate_lang": "vi",
            "line_mode": 1,
            "align_mode": 0,
            "sync_offset": 0.0,
            "lyric_lookahead_ms": 120,
            "enable_global_hotkeys": True,
            "always_show_controls": False,
            "acrylic_enabled": True,
            "acrylic_tint_alpha": 0.58,
            "ghost_mode_on_lock": True,
            "auto_hide_fullscreen": True,
            "dock_mode": "off",
            "ui_preset": "standard",
            "start_with_windows": False,
            "monitor_geometries": {},
            "device_offsets_ms": {},
            "track_offsets": {},
            "win_x": 100,
            "win_y": 100,
            "win_w": 680,
            "win_h": 220,
        }
        cfg.update(overrides)
        return cfg

    def test_hidden_and_dock_reduce_timer_cadence_and_pause_bt(self):
        win = LyricOverlayWindow(self._make_settings(), _DummyListener(), _DummyProvider())
        win._trigger_track_media_load = lambda: None
        win._start_async_lyric_fetch = lambda *a, **kw: None
        vis_events = []
        win.visibility_changed.connect(vis_events.append)
        win.show()
        self.app.processEvents()
        try:
            ms = MediaState(title="Track Power", artist="Artist", is_playing=True, position=5.0, duration=180.0)
            win._handle_media_updated(ms)
            self.app.processEvents()
            # Normal visible playing: 16ms (~60fps)
            self.assertTrue(win.sync_timer.isActive())
            self.assertEqual(win.sync_timer.interval(), 16)

            # Pill/Dock compact mode lowers FPS automatically (66ms ~15fps for Lyric mode)
            win.set_dock_mode("top", save=False)
            self.app.processEvents()
            self.assertTrue(win.sync_timer.isActive())
            self.assertEqual(win.sync_timer.interval(), 66)
            self.assertEqual(win.vol_sync_timer.interval(), 2000)

            # Hidden (minimized to tray or fullscreen auto-hide): timers STOP completely (0fps)
            win.hide()
            self.app.processEvents()
            self.assertFalse(win.sync_timer.isActive())
            self.assertFalse(win.vol_sync_timer.isActive())
            self.assertIn(False, vis_events)

            # Re-showing restores timers & emits visibility_changed(True)
            win.show()
            self.app.processEvents()
            self.assertTrue(win.sync_timer.isActive())
            self.assertEqual(vis_events[-1], True)

            # Bluetooth worker pause helper works cleanly
            bt = BluetoothBatteryWorker(poll_interval=4.0)
            self.assertFalse(bt._paused)
            bt.set_paused(True)
            self.assertTrue(bt._paused)
            bt.set_paused(False)
            self.assertFalse(bt._paused)
        finally:
            win.close()

    def test_graceful_update_dialog_tray_and_settings_startup(self):
        rel = {
            "version": "v1.4.0",
            "release_url": "https://github.com/quanganh296/MyLyricForMusic/releases/tag/v1.4.0",
            "download_url": "https://dl/LyricNow.exe",
            "sha256_url": "https://dl/SHA256SUMS.txt",
            "notes": "- Feature A",
        }
        dlg = UpdateAvailableDialog("v1.3.2", rel, app_lang="vi")
        try:
            self.assertFalse(dlg.isModal())
            dlg._on_later_clicked()
            self.assertEqual(dlg.action_taken, "later")
        finally:
            dlg.close()

        tray = SystemTrayManager(self.app, icon_path=None, app_lang="vi")
        try:
            base_count = len(tray._menu.actions())
            tray.set_available_update(rel)
            self.assertGreater(len(tray._menu.actions()), base_count)
        finally:
            tray.hide()

        sdlg = SettingsDialog(self._make_settings(start_with_windows=False))
        try:
            saved = []
            chk_emitted = []
            sdlg.settings_changed.connect(saved.append)
            sdlg.check_updates_requested.connect(lambda: chk_emitted.append(True))
            sdlg.chk_startup_win.setChecked(True)
            sdlg.btn_check_update.click()
            sdlg.save_and_close()
            self.assertEqual(len(chk_emitted), 1)
            self.assertTrue(saved[0]["start_with_windows"])
        finally:
            sdlg.close()

    def test_phase4_i18n_complete_and_zero_emojis(self):
        keys = [
            "upd_avail_title", "upd_avail_heading", "upd_avail_sub",
            "upd_btn_now", "upd_btn_on_exit", "upd_btn_later",
            "upd_tray_title", "upd_tray_msg", "upd_tray_action",
            "upd_btn_check", "upd_checking", "upd_up_to_date",
            "upd_staged_ok", "upd_sha_verifying", "upd_sha_failed",
            "lbl_startup_win", "chk_startup_win",
        ]
        self.assertEqual(len(APP_LANGUAGES), 8)
        for _lbl, code in APP_LANGUAGES:
            for k in keys:
                self.assertIn(k, STRINGS[code], f"Missing Phase 4 i18n key '{k}' in '{code}'")
                self.assertTrue(bool(tr(code, k, ver=APP_VERSION)))

        emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
        py_files = [os.path.join(ROOT_DIR, "app.py")]
        py_files += glob.glob(os.path.join(ROOT_DIR, "modules", "*.py"))
        py_files += glob.glob(os.path.join(ROOT_DIR, "tests", "*.py"))
        for fp in py_files:
            with open(fp, "r", encoding="utf-8") as f:
                content = f.read()
            m = emoji_re.search(content)
            if m is not None:
                self.fail(f"Found forbidden emoji/dingbat {m.group(0)!r} in {fp}")


if __name__ == "__main__":
    unittest.main()
