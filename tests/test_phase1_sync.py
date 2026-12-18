import os
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# Allow headless Qt widget tests without stealing desktop focus
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from modules.i18n import APP_LANGUAGES, STRINGS, tr
from modules.media_listener import MediaState, PlaybackClock, compute_gsmtc_position
from modules.overlay_window import (
    LyricOverlayWindow,
    _HK_OFFSET_MINUS,
    _HK_OFFSET_PLUS,
    _HK_OFFSET_RESET,
    compute_effective_lyric_time,
    find_active_line_index,
    resolve_device_offset_ms,
)
from modules.cache_manager import LyricsCache
from modules.lyrics_provider import LyricsProvider
from modules.settings_dialog import SettingsDialog
from modules.qt_compat import QApplication


class TestComputeGsmtcPosition(unittest.TestCase):
    def test_playing_compensates_last_updated_time_and_rate(self):
        now_utc = datetime(2026, 6, 1, 12, 0, 10, tzinfo=timezone.utc)
        upd_time = now_utc - timedelta(seconds=2.5)
        raw, upd, est, has_upd, cap_m, age = compute_gsmtc_position(
            raw_pos=10.0,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=100.0,
            is_playing=True,
            duration=200.0,
            playback_rate=1.0,
        )
        self.assertAlmostEqual(raw, 10.0)
        self.assertIs(upd, upd_time)
        self.assertAlmostEqual(est, 12.5, places=4)
        self.assertTrue(has_upd)
        self.assertAlmostEqual(cap_m, 100.0)
        self.assertAlmostEqual(age, 2.5, places=4)

        # Playback rate 1.5x
        _, _, est_fast, _, _, _ = compute_gsmtc_position(
            raw_pos=10.0,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=100.0,
            is_playing=True,
            duration=200.0,
            playback_rate=1.5,
        )
        self.assertAlmostEqual(est_fast, 13.75, places=4)

    def test_paused_does_not_advance(self):
        now_utc = datetime(2026, 6, 1, 12, 0, 20, tzinfo=timezone.utc)
        upd_time = now_utc - timedelta(seconds=8.0)
        _, _, est, _, _, _ = compute_gsmtc_position(
            raw_pos=42.0,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=50.0,
            is_playing=False,
            duration=180.0,
            playback_rate=1.0,
        )
        self.assertAlmostEqual(est, 42.0, places=4)

    def test_clamps_to_duration_and_handles_invalid_upd_time(self):
        now_utc = datetime(2026, 6, 1, 12, 0, 20, tzinfo=timezone.utc)
        upd_time = now_utc - timedelta(seconds=15.0)
        _, _, est, _, _, _ = compute_gsmtc_position(
            raw_pos=175.0,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=10.0,
            is_playing=True,
            duration=180.0,
            playback_rate=1.0,
        )
        self.assertAlmostEqual(est, 180.0, places=4)

        # Epoch / pre-2020 LastUpdatedTime (invalid WinRT sentinel)
        bad_upd = datetime(1601, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        _, _, est_bad, has_upd, _, _ = compute_gsmtc_position(
            raw_pos=25.0,
            upd_time=bad_upd,
            now_utc=now_utc,
            cap_mono=10.0,
            is_playing=True,
            duration=180.0,
            playback_rate=1.0,
        )
        self.assertAlmostEqual(est_bad, 25.0, places=4)
        self.assertFalse(has_upd)

    def test_negative_small_clock_skew_never_rewinds(self):
        now_utc = datetime(2026, 6, 1, 12, 0, 10, tzinfo=timezone.utc)
        upd_time = now_utc + timedelta(milliseconds=250)  # slight skew ahead
        _, _, est, has_upd, _, _ = compute_gsmtc_position(
            raw_pos=30.0,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=10.0,
            is_playing=True,
            duration=180.0,
        )
        self.assertTrue(has_upd)
        self.assertAlmostEqual(est, 30.0, places=4)


class TestPlaybackClock(unittest.TestCase):
    def test_small_drift_slews_smoothly_without_backward_jump(self):
        clk = PlaybackClock(slew_threshold_sec=0.20, slew_rate=0.35)
        clk.reset(position=10.0, is_playing=True, playback_rate=1.0, duration=200.0, captured_at=100.0)
        # Advance 1.0s -> local is 11.000s. GSMTC reports 10.880s (-120ms drift, < 200ms threshold)
        drift = clk.calibrate(gsmtc_pos=10.88, captured_at=101.0, is_playing=True, playback_rate=1.0, duration=200.0, now_mono=101.0)
        self.assertAlmostEqual(drift, -0.12, places=4)
        self.assertEqual(clk.last_mode, "slew")

        # Step forward at 60fps: position must NEVER go backwards, and converges to target!
        prev = clk.get_position(now_mono=101.0)
        for step in range(1, 45):  # ~0.72s
            t_m = 101.0 + step * 0.016
            pos = clk.get_position(now_mono=t_m)
            self.assertGreaterEqual(pos, prev - 1e-9, "Slew must stay monotonic and never jump backwards")
            prev = pos

        # After convergence (~0.72s > 0.12 / 0.35 = 0.34s), local clock matches GSMTC projection
        final_t = 101.0 + 44 * 0.016
        expected = 10.88 + (final_t - 101.0)
        self.assertAlmostEqual(prev, expected, places=3)
        self.assertAlmostEqual(clk.slew_remaining, 0.0, places=4)

    def test_large_drift_snaps_immediately(self):
        clk = PlaybackClock(slew_threshold_sec=0.20, slew_rate=0.35)
        clk.reset(position=10.0, is_playing=True, playback_rate=1.0, duration=200.0, captured_at=100.0)
        # User seeks +15s in YouTube
        clk.calibrate(gsmtc_pos=26.0, captured_at=101.0, is_playing=True, playback_rate=1.0, duration=200.0, now_mono=101.0)
        self.assertEqual(clk.last_mode, "snap")
        self.assertAlmostEqual(clk.get_position(now_mono=101.0), 26.0, places=4)

    def test_pause_resume_and_seek(self):
        clk = PlaybackClock()
        clk.reset(position=20.0, is_playing=True, playback_rate=1.0, duration=200.0, captured_at=10.0)
        self.assertAlmostEqual(clk.get_position(now_mono=12.0), 22.0, places=4)

        # Pause at 22.0
        clk.calibrate(gsmtc_pos=22.0, captured_at=12.0, is_playing=False, playback_rate=1.0, duration=200.0, now_mono=12.0)
        self.assertEqual(clk.last_mode, "snap")
        self.assertAlmostEqual(clk.get_position(now_mono=25.0), 22.0, places=4)

        # Resume at 22.0 after 13s pause -> no jump
        clk.calibrate(gsmtc_pos=22.0, captured_at=25.0, is_playing=True, playback_rate=1.0, duration=200.0, now_mono=25.0)
        self.assertAlmostEqual(clk.get_position(now_mono=25.5), 22.5, places=4)

        # Immediate seek
        clk.seek_immediate(55.0, now_mono=26.0)
        self.assertEqual(clk.last_mode, "seek")
        self.assertAlmostEqual(clk.get_position(now_mono=26.5), 55.5, places=4)


class TestBisectAndOffsets(unittest.TestCase):
    def test_find_active_line_index_with_lookahead(self):
        times = [10.0, 14.5, 19.0, 25.0]
        self.assertEqual(find_active_line_index([], 5.0, 0.12), -1)
        self.assertEqual(find_active_line_index(times, 9.80, 0.12), -1)
        # 9.89 + 0.12 = 10.01 >= 10.0 -> early line switch to 0!
        self.assertEqual(find_active_line_index(times, 9.89, 0.12), 0)
        self.assertEqual(find_active_line_index(times, 14.37, 0.12), 0)
        self.assertEqual(find_active_line_index(times, 14.39, 0.12), 1)
        self.assertEqual(find_active_line_index(times, 25.00, 0.0), 3)
        self.assertEqual(find_active_line_index(times, 99.00, 0.12), 3)

    def test_bisect_matches_linear_scan_exhaustively(self):
        times = [0.5, 3.2, 7.8, 12.0, 12.0, 18.4, 24.9]
        for look in (0.0, 0.12, 0.15):
            for step in range(-5, 300):
                t = step * 0.1
                probe = t + look
                linear = -1
                for i, lt in enumerate(times):
                    if probe >= lt:
                        linear = i
                    else:
                        break
                self.assertEqual(find_active_line_index(times, t, look), linear)

    def test_device_offset_lookup_and_effective_time(self):
        dev_map = {
            "dev_bt": {"name": "AirPods Pro", "offset_ms": -180},
            "dev_spk": 50,
            "dev_huge": {"name": "Broken", "offset_ms": 99999},
        }
        self.assertEqual(resolve_device_offset_ms(dev_map, "dev_bt"), -180)
        self.assertEqual(resolve_device_offset_ms(dev_map, "dev_spk"), 50)
        self.assertEqual(resolve_device_offset_ms(dev_map, "dev_huge"), 2000)
        self.assertEqual(resolve_device_offset_ms(dev_map, "unknown"), 0)
        self.assertEqual(resolve_device_offset_ms(None, "dev_bt"), 0)

        eff = compute_effective_lyric_time(local_pos=20.0, track_offset_sec=0.25, device_offset_ms=-150)
        self.assertAlmostEqual(eff, 20.10, places=4)


class TestOverlayPhase1Integration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        cache = LyricsCache(self._tmpdir.name)
        provider = LyricsProvider(cache)
        settings = {
            "font_family": "Segoe UI",
            "font_size": 22,
            "color_highlight": "#38bdf8",
            "color_sub": "#ffffff",
            "bg_opacity": 0.75,
            "display_mode": 2,
            "app_lang": "vi",
            "enable_translation": False,
            "enable_romanization": False,
            "sync_offset": 0.0,
            "lyric_lookahead_ms": 120,
            "device_offsets_ms": {"dev_bt": {"name": "BT Buds", "offset_ms": -150}},
            "track_offsets": {},
        }
        self.win = LyricOverlayWindow(settings, media_listener=None, lyrics_provider=provider)
        # Prevent network calls during unit tests
        self.win._trigger_track_media_load = lambda: None
        self.win._start_async_lyric_fetch = lambda *a, **kw: None
        self.win.show()
        self._app.processEvents()

    def tearDown(self):
        self.win.close()
        self._tmpdir.cleanup()

    def test_idle_timer_stops_when_paused_or_no_media(self):
        # Initially idle -> sync_timer must be stopped
        self.assertFalse(self.win.sync_timer.isActive())

        # Start playing -> 60fps (16ms) timer starts
        st_play = MediaState(title="Test Song", artist="Artist", is_playing=True, position=10.0, duration=180.0)
        self.win._handle_media_updated(st_play)
        self.assertTrue(self.win.sync_timer.isActive())
        self.assertEqual(self.win.sync_timer.interval(), 16)

        # Pause -> sync_timer stops to save CPU
        st_pause = MediaState(title="Test Song", artist="Artist", is_playing=False, position=12.0, duration=180.0)
        self.win._handle_media_updated(st_pause)
        self.assertFalse(self.win.sync_timer.isActive())

        # Session closed -> stays stopped
        self.win._handle_media_updated(None)
        self.assertFalse(self.win.sync_timer.isActive())

    def test_global_hotkeys_persist_offset_and_show_toast(self):
        st = MediaState(title="My Track", artist="Singer", is_playing=True, position=10.0, duration=180.0)
        self.win._handle_media_updated(st)
        self.win.current_video_id = "dQw4w9WgXcQ"
        self.win.current_lyrics = {
            "synced": True,
            "lines": [{"time": 5.0, "text": "Line 1"}, {"time": 10.0, "text": "Line 2"}],
        }
        self.win._rebuild_lyric_time_index()

        self.win._on_global_hotkey(_HK_OFFSET_PLUS)
        self.assertAlmostEqual(self.win.settings["sync_offset"], 0.05, places=3)
        self.assertAlmostEqual(self.win.settings["track_offsets"]["vid:dQw4w9WgXcQ"], 0.05, places=3)
        self.assertTrue(self.win.lbl_offset_toast.isVisible())
        self.assertIn("+50", self.win.lbl_offset_toast.text())
        self.assertNotIn("{ms", self.win.lbl_offset_toast.text())

        self.win._on_global_hotkey(_HK_OFFSET_MINUS)
        self.assertAlmostEqual(self.win.settings["sync_offset"], 0.0, places=3)

        self.win._on_global_hotkey(_HK_OFFSET_MINUS)
        self.assertAlmostEqual(self.win.settings["sync_offset"], -0.05, places=3)

        self.win._on_global_hotkey(_HK_OFFSET_RESET)
        self.assertAlmostEqual(self.win.settings["sync_offset"], 0.0, places=3)

    def test_debug_hud_toggle_and_telemetry_fields(self):
        self.assertFalse(self.win.lbl_debug_hud.isVisible())
        st = MediaState(
            title="Song A",
            artist="Singer A",
            is_playing=True,
            position=15.0,
            raw_position=14.5,
            duration=200.0,
            playback_rate=1.25,
            source_event="timeline_changed",
        )
        self.win._handle_media_updated(st)
        self.win._active_device_key = "dev_bt"
        self.win._active_device_name = "BT Buds"

        self.win.toggle_debug_overlay()
        self.assertTrue(self.win.lbl_debug_hud.isVisible())
        hud = self.win.lbl_debug_hud.text()
        self.assertIn("GSMTC", hud)
        self.assertIn("Clock", hud)
        self.assertIn("drift=", hud)
        self.assertIn("upd_age=", hud)
        self.assertIn("1.25x", hud)
        self.assertIn("dev=-150ms", hud)
        self.assertIn("look=+120ms", hud)

        self.win.toggle_debug_overlay()
        self.assertFalse(self.win.lbl_debug_hud.isVisible())

    def test_settings_dialog_saves_lookahead_and_device_offset(self):
        dlg = SettingsDialog(self.win.settings, self.win)
        dlg.spin_lookahead.setValue(140)
        dlg.spin_dev_offset.setValue(-125)
        captured = {}
        dlg.settings_changed.connect(lambda d: captured.update(d))
        dlg.save_and_close()
        self.assertEqual(captured.get("lyric_lookahead_ms"), 140)
        dev_key = dlg._active_dev_key
        self.assertIn(dev_key, captured.get("device_offsets_ms", {}))
        self.assertEqual(captured["device_offsets_ms"][dev_key]["offset_ms"], -125)
        dlg.close()

    def test_video_id_restores_saved_track_offset(self):
        self.win.settings["track_offsets"]["vid:abc123XYZ99"] = 0.25
        st = MediaState(title="Track With Saved Offset", artist="Artist", is_playing=True, position=5.0, duration=120.0)
        self.win._handle_media_updated(st)
        self.win._current_video_req_key = "req1"
        self.win._on_video_id_resolved("req1", "abc123XYZ99")
        self.assertAlmostEqual(self.win.settings["sync_offset"], 0.25, places=3)


class TestI18nAndCodeHygiene(unittest.TestCase):
    def test_all_8_languages_have_phase1_keys(self):
        required = ("ms_suffix", "lbl_lookahead", "lbl_dev_offset", "dev_default_name", "offset_toast", "sync_note")
        lang_codes = [code for _, code in APP_LANGUAGES]
        self.assertEqual(len(lang_codes), 8)
        for code in lang_codes:
            self.assertIn(code, STRINGS)
            for key in required:
                self.assertIn(key, STRINGS[code], f"Missing i18n key '{key}' for language '{code}'")
                self.assertTrue(str(STRINGS[code][key]).strip())
            formatted = tr(code, "offset_toast", ms=50)
            self.assertIn("+50", formatted)
            self.assertNotIn("{ms", formatted)

    def test_zero_emojis_in_python_sources(self):
        emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
        py_files = [os.path.join(ROOT_DIR, "app.py")]
        mod_dir = os.path.join(ROOT_DIR, "modules")
        for fn in os.listdir(mod_dir):
            if fn.endswith(".py"):
                py_files.append(os.path.join(mod_dir, fn))
        for path in py_files:
            with open(path, "r", encoding="utf-8") as f:
                txt = f.read()
            m = emoji_re.search(txt)
            self.assertIsNone(m, f"Unexpected emoji/dingbat found in {path}: {m.group(0) if m else ''}")


if __name__ == "__main__":
    unittest.main()
