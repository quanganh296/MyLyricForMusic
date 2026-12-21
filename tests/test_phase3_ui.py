import glob
import os
import re
import sys
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from modules.qt_compat import QApplication, QPixmap, Qt
try:
    from PyQt6.QtCore import QPointF, QEvent
    from PyQt6.QtGui import QMouseEvent
except ImportError:
    from PySide6.QtCore import QPointF, QEvent
    from PySide6.QtGui import QMouseEvent
from modules.win_effects import pack_abgr_color, rect_covers_monitor
from modules.overlay_window import (
    LyricOverlayWindow,
    UI_PRESETS,
    apply_ui_preset,
    _HK_GHOST_TOGGLE,
)
from modules.karaoke_widgets import (
    SegmentedModeSwitch,
    OutlinedLyricLabel,
    ThinSeekBar,
    SongTitleOverlay,
    KaraokeLyricWidget,
)
from modules.audio_output_popup import AudioOutputPopup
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
    def __init__(self):
        self.controls = []

    def send_control(self, action, value=None):
        self.controls.append((action, value))


class TestWinEffectsPure(unittest.TestCase):
    def test_pack_abgr_color_layout_and_clamping(self):
        # R=15 (0x0F), G=23 (0x17), B=42 (0x2A), alpha=0.58 -> round(147.9)=148 (0x94)
        packed = pack_abgr_color((15, 23, 42), 0.58)
        self.assertEqual(packed & 0xFF, 15)
        self.assertEqual((packed >> 8) & 0xFF, 23)
        self.assertEqual((packed >> 16) & 0xFF, 42)
        self.assertEqual((packed >> 24) & 0xFF, 148)

        # Zero alpha clamps to 1 to avoid Windows DWM Acrylic black-frame bug
        packed_min = pack_abgr_color((0, 0, 0), 0.0)
        self.assertEqual((packed_min >> 24) & 0xFF, 1)

        packed_max = pack_abgr_color((300, -5, 128), 1.5)
        self.assertEqual(packed_max & 0xFF, 255)
        self.assertEqual((packed_max >> 8) & 0xFF, 0)
        self.assertEqual((packed_max >> 16) & 0xFF, 128)
        self.assertEqual((packed_max >> 24) & 0xFF, 255)

    def test_rect_covers_monitor(self):
        mon = (0, 0, 1920, 1080)
        self.assertTrue(rect_covers_monitor((0, 0, 1920, 1080), mon))
        self.assertTrue(rect_covers_monitor((1, 1, 1919, 1079), mon, tolerance_px=2))
        self.assertFalse(rect_covers_monitor((100, 100, 1280, 720), mon))
        self.assertFalse(rect_covers_monitor((0, 0, 0, 0), mon))


class TestUIPresetsPure(unittest.TestCase):
    def test_minimal_standard_full_presets(self):
        base = {"font_size": 24, "app_lang": "vi"}
        p_min = apply_ui_preset(base, "minimal")
        p_std = apply_ui_preset(base, "standard")
        p_full = apply_ui_preset(base, "full")

        # Original dict untouched
        self.assertNotIn("ui_preset", base)

        self.assertEqual(p_min["ui_preset"], "minimal")
        self.assertEqual(p_min["display_mode"], 2)
        self.assertFalse(p_min["always_show_controls"])
        self.assertFalse(p_min["enable_translation"])

        self.assertEqual(p_std["ui_preset"], "standard")
        self.assertEqual(p_std["display_mode"], 2)
        self.assertFalse(p_std["always_show_controls"])
        self.assertTrue(p_std["enable_translation"])

        self.assertEqual(p_full["ui_preset"], "full")
        self.assertEqual(p_full["display_mode"], 1)
        self.assertTrue(p_full["always_show_controls"])
        self.assertTrue(p_full["enable_translation"])

        # Unknown preset falls back cleanly to standard
        p_unk = apply_ui_preset(base, "nonexistent")
        self.assertEqual(p_unk["ui_preset"], "standard")
        self.assertEqual(set(UI_PRESETS.keys()), {"minimal", "standard", "full"})


class TestPhase3WidgetsAndOverlay(unittest.TestCase):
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
            "enable_translation": True,
            "enable_romanization": True,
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
            "device_offsets_ms": {},
            "track_offsets": {},
            "win_x": 100,
            "win_y": 100,
            "win_w": 680,
            "win_h": 220,
            "mode1_w": 940,
            "mode1_h": 430,
            "mode3_w": 940,
            "mode3_h": 430,
        }
        cfg.update(overrides)
        return cfg

    def test_hover_reveal_defaults_and_always_show(self):
        win = LyricOverlayWindow(self._make_settings(always_show_controls=False), _DummyListener(), _DummyProvider())
        win.show()
        self.app.processEvents()
        try:
            # Default: top bar hover-reveal (hidden initially), while bottom playback & audio controls ALWAYS stay visible unless Pill mode is on
            self.assertFalse(win._controls_visible)
            self.assertFalse(win.top_bar_widget.isVisible())
            self.assertTrue(win.bottom_bar_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())
            self.assertTrue(win.audio_chip.isVisible())
            self.assertTrue(win.top_bar_widget.sizePolicy().retainSizeWhenHidden())
            self.assertTrue(win.bottom_bar_widget.sizePolicy().retainSizeWhenHidden())
            self.assertFalse(win.btn_wrong_lyrics.isVisible())

            # Hover reveals top bar too
            win._is_hovered = True
            win.set_controls_visible(True, animate=False)
            self.app.processEvents()
            self.assertTrue(win._controls_visible)
            self.assertTrue(win.top_bar_widget.isVisible())
            self.assertTrue(win.bottom_bar_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())

            # Clicking '...' button passes a real QPoint (never Qt's clicked bool!) into QMenu.exec
            from unittest.mock import patch
            from modules.qt_compat import QMenu, QPoint
            exec_args = []
            with patch.object(QMenu, "exec", lambda _m, pos=None: exec_args.append(pos)):
                win.btn_more.click()
            self.assertEqual(len(exec_args), 1)
            self.assertIsInstance(exec_args[0], QPoint)

            # Idle timeout hides top bar ONLY; bottom playback/audio buttons remain visible
            win._on_hover_idle_timeout()
            win.set_controls_visible(False, animate=False)
            self.app.processEvents()
            self.assertFalse(win._controls_visible)
            self.assertFalse(win.top_bar_widget.isVisible())
            self.assertTrue(win.bottom_bar_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())

            # Enabling Pill/Dock mode hides bottom bar; disabling Pill restores it immediately
            win.set_dock_mode("top", save=False)
            self.app.processEvents()
            self.assertFalse(win.bottom_bar_widget.isVisible())
            win.set_dock_mode("off", save=False)
            self.app.processEvents()
            self.assertTrue(win.bottom_bar_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())

            # Always show controls option keeps top bar visible too
            win.settings["always_show_controls"] = True
            win.apply_settings(win.settings)
            self.app.processEvents()
            win._on_hover_idle_timeout()
            self.assertTrue(win._controls_visible)
            self.assertTrue(win.top_bar_widget.isVisible())
            self.assertTrue(win.bottom_bar_widget.isVisible())
        finally:
            win.close()

    def test_segmented_mode_switcher_and_video_seek_buttons(self):
        win = LyricOverlayWindow(self._make_settings(display_mode=2, always_show_controls=False), _DummyListener(), _DummyProvider())
        win.show()
        self.app.processEvents()
        try:
            # Mode 2 even when not hovered -> -10s/+10s and bottom controls stay visible (hidden only in Pill mode)
            win._is_hovered = False
            win._update_seek_buttons_visibility()
            self.assertTrue(win.bottom_bar_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())

            # Switch via SegmentedModeSwitch to Video (mode 1) -> -10s/+10s visible
            win.seg_mode.mode_selected.emit(1)
            self.app.processEvents()
            self.assertEqual(win.display_mode, 1)
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())

            # Switch to Karaoke (mode 3) -> -10s/+10s still visible
            win.seg_mode.mode_selected.emit(3)
            self.app.processEvents()
            self.assertEqual(win.display_mode, 3)
            self.assertTrue(win.karaoke_widget.isVisible())
            self.assertTrue(win.btn_seek_back.isVisible())
            self.assertTrue(win.btn_seek_fwd.isVisible())
        finally:
            win.close()

    def test_thin_seek_bar_progress_and_seek_signal(self):
        bar = ThinSeekBar()
        bar.resize(200, 8)
        bar.set_progress(60.0, 240.0)
        self.assertAlmostEqual(bar._position / bar._duration, 0.25, places=3)

        emitted = []
        bar.seek_requested.connect(emitted.append)
        press_ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(100.0, 4.0),
            QPointF(100.0, 4.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rel_ev = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(100.0, 4.0),
            QPointF(100.0, 4.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        bar.mousePressEvent(press_ev)
        bar.mouseReleaseEvent(rel_ev)
        self.assertEqual(len(emitted), 1)
        self.assertAlmostEqual(emitted[0], 120.0, delta=2.0)

    def test_clean_title_and_marquee_scroll(self):
        win = LyricOverlayWindow(self._make_settings(), _DummyListener(), _DummyProvider())
        try:
            ms = MediaState(
                title="gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music",
                artist="Grammy Music",
                is_playing=True,
                position=10.0,
                duration=210.0,
            )
            win._handle_media_updated(ms)
            shown = win.lbl_song_info.text()
            self.assertIn("gái tây gốc Việt", shown)
            self.assertIn("Nicole Nguyễn", shown)
            self.assertNotIn("OFFICIAL MV", shown)
            self.assertNotIn("Grammy Music", shown)

            # Long text on narrow visible SongTitleOverlay enables marquee timer; short text & hide stop it
            overlay_lbl = SongTitleOverlay()
            overlay_lbl.resize(140, 26)
            overlay_lbl.show()
            self.app.processEvents()
            try:
                overlay_lbl.setText("A very very long song title that definitely overflows 140 pixels — Some Artist Name")
                self.assertTrue(overlay_lbl._marquee_timer.isActive())
                overlay_lbl.setText("Hi")
                self.assertFalse(overlay_lbl._marquee_timer.isActive())
            finally:
                overlay_lbl.close()
        finally:
            win.close()

    def test_outlined_lyric_and_karaoke_paint_cleanly(self):
        lbl = OutlinedLyricLabel("Lời bài hát rõ nét trên nền sáng")
        lbl.resize(320, 48)
        pm = QPixmap(320, 48)
        lbl.render(pm)
        self.assertFalse(pm.isNull())

        kw = KaraokeLyricWidget()
        kw.resize(320, 48)
        kw.set_lyric_line([{"time": 1.0, "text": "Line gradient karaoke"}], 0)
        kw.set_playback_time(2.0)
        pm2 = QPixmap(320, 48)
        kw.render(pm2)
        self.assertFalse(pm2.isNull())

    def test_lyric_line_transition_animation_slide_zoom_and_upcoming_stability(self):
        from modules.karaoke_widgets import LyricAnimatedViewport, parse_css_color

        win = LyricOverlayWindow(
            self._make_settings(display_mode=1, always_show_controls=True),
            _DummyListener(),
            _DummyProvider(),
        )
        win._trigger_track_media_load = lambda: None
        win._start_async_lyric_fetch = lambda *a, **kw: None
        win.show()
        self.app.processEvents()
        try:
            self.assertIsInstance(win.lyrics_widget, LyricAnimatedViewport)
            ms = MediaState(title="Anim Song", artist="Singer", is_playing=True, position=5.0, duration=180.0)
            win._handle_media_updated(ms)
            gen = win._track_gen
            win._on_lyrics_fetched(gen, ms.title, ms.artist, 180.0, False, {
                "title": "Anim Song",
                "artist": "Singer",
                "synced": True,
                "has_real_timestamps": True,
                "lines": [
                    {"time": 5.0, "text": "First lyric line"},
                    {"time": 10.0, "text": "Second lyric line"},
                    {"time": 15.0, "text": "Third upcoming line"},
                    {"time": 20.0, "text": "Fourth far line"},
                ],
            })
            # Initial load stops animation cleanly at rest
            self.assertFalse(win.lyrics_widget.is_animating())

            # Advance from Line 0 -> Line 1: triggers smooth upward glide + shrink old + grow new + steady upcoming!
            win.playback_clock.seek_immediate(10.2)
            win.update_lyric_display()
            self.assertTrue(win.lyrics_widget.is_animating())
            self.assertEqual(win.lbl_prev.text(), "First lyric line")
            self.assertEqual(win.lbl_active.text(), "Second lyric line")
            self.assertEqual(win.lbl_next.text(), "Third upcoming line")

            # At start (t=0.0): old line starts enlarged (shrinking back to normal), new line starts smaller (growing),
            # upcoming lines keep normal 1.0x size & soft muted color while gliding up!
            win.lyrics_widget._apply_progress(0.0)
            slide_0 = win.lyrics_widget._slide_y
            self.assertGreater(slide_0, 0.0)
            self.assertGreater(win.lbl_prev._anim_scale, 1.12)
            self.assertLess(win.lbl_active._anim_scale, 0.85)
            self.assertLess(win.karaoke_widget._anim_scale, 0.85)
            self.assertAlmostEqual(win.lbl_next._anim_scale, 1.0, places=3)
            self.assertIsNone(win.lbl_next._anim_color)
            self.assertAlmostEqual(win.lbl_next2._anim_scale, 1.0, places=3)
            self.assertIsNone(win.lbl_next2._anim_color)

            # Mid-transition (t=0.5): smooth monotonic progress & paints cleanly without crash
            win.lyrics_widget._apply_progress(0.5)
            self.assertGreater(win.lyrics_widget._slide_y, 0.0)
            self.assertLess(win.lyrics_widget._slide_y, slide_0)
            self.assertGreater(win.lbl_prev._anim_scale, 1.0)
            self.assertLess(win.lbl_prev._anim_scale, 1.18)
            self.assertGreater(win.lbl_active._anim_scale, 0.80)
            self.assertLess(win.lbl_active._anim_scale, 1.0)
            self.assertAlmostEqual(win.lbl_next._anim_scale, 1.0, places=3)

            pm_mid = QPixmap(420, 220)
            win.lyrics_widget.render(pm_mid)
            self.assertFalse(pm_mid.isNull())

            # Finish transition -> returns cleanly to rest (0px offset, 1.0x scale, timer stopped)
            win.lyrics_widget.stop_animation(reset=True)
            self.assertFalse(win.lyrics_widget.is_animating())
            self.assertAlmostEqual(win.lyrics_widget._slide_y, 0.0, places=3)
            self.assertAlmostEqual(win.lbl_prev._anim_scale, 1.0, places=3)
            self.assertAlmostEqual(win.lbl_active._anim_scale, 1.0, places=3)
            self.assertAlmostEqual(win.karaoke_widget._anim_scale, 1.0, places=3)
            self.assertIsNone(win.lbl_prev._anim_color)
            self.assertIsNone(win.lbl_active._anim_color)

            # Backward jump reverses slide direction cleanly (< 0)
            win.lyrics_widget.trigger_transition(direction=-1, animate=True)
            self.assertLess(win.lyrics_widget._slide_y, 0.0)
            win.lyrics_widget.stop_animation(reset=True)

            # CSS rgba color helper parses both hex & rgba()
            c_rgba = parse_css_color("rgba(255, 255, 255, 0.78)")
            self.assertEqual(c_rgba.red(), 255)
            self.assertAlmostEqual(c_rgba.alpha(), 199, delta=2)
        finally:
            win.close()

    def test_pill_dock_mode_and_restore(self):
        win = LyricOverlayWindow(self._make_settings(display_mode=2, win_w=680, win_h=220), _DummyListener(), _DummyProvider())
        win.show()
        self.app.processEvents()
        try:
            orig_h = win.height()
            self.assertGreaterEqual(orig_h, 140)

            win.set_dock_mode("top", save=False)
            self.app.processEvents()
            self.assertEqual(win._dock_mode, "top")
            self.assertLessEqual(win.height(), 52)
            self.assertGreaterEqual(win.height(), 44)
            self.assertFalse(win.top_bar_widget.isVisible())
            self.assertFalse(win.bottom_bar_widget.isVisible())
            self.assertFalse(win.lbl_song_info.isVisible())

            win.set_dock_mode("bottom", save=False)
            self.app.processEvents()
            self.assertEqual(win._dock_mode, "bottom")
            self.assertLessEqual(win.height(), 52)

            win.set_dock_mode("off", save=False)
            self.app.processEvents()
            self.assertEqual(win._dock_mode, "off")
            self.assertGreaterEqual(win.height(), 140)
            self.assertFalse(win.dock_controls_widget.isVisible())
        finally:
            win.close()

    def test_caption_buttons_beside_more_and_compact_zoom_maximize(self):
        from unittest.mock import patch
        from modules.qt_compat import QMenu, QPoint

        win = LyricOverlayWindow(
            self._make_settings(display_mode=2, win_w=680, win_h=220, always_show_controls=True),
            _DummyListener(),
            _DummyProvider(),
        )
        win.show()
        self.app.processEvents()
        try:
            # Verify Minimize, Maximize/Restore, Close sit right beside '...' inside top_bar_widget
            ordered_widgets = [win.top_bar.itemAt(i).widget() for i in range(win.top_bar.count()) if win.top_bar.itemAt(i).widget() is not None]
            idx_more = ordered_widgets.index(win.btn_more)
            idx_min = ordered_widgets.index(win.btn_minimize)
            idx_fs = ordered_widgets.index(win.btn_fullscreen)
            idx_close = ordered_widgets.index(win.btn_close)
            self.assertLess(idx_more, idx_min)
            self.assertEqual(idx_fs, idx_min + 1)
            self.assertEqual(idx_close, idx_fs + 1)

            self.assertTrue(win.btn_minimize.isVisible())
            self.assertTrue(win.btn_fullscreen.isVisible())
            self.assertTrue(win.btn_close.isVisible())
            self.assertTrue(win.btn_zoom_out.isVisible())
            self.assertTrue(win.btn_zoom_in.isVisible())

            # Close button emits request_exit
            exits = []
            win.request_exit.connect(lambda: exits.append(True))
            win.btn_close.click()
            self.assertEqual(len(exits), 1)

            # Mode 2 Zoom In / Zoom Out buttons adjust font_size & window dimensions
            orig_font = int(win.settings["font_size"])
            orig_w = win.width()
            win.btn_zoom_in.click()
            self.app.processEvents()
            self.assertEqual(win.settings["font_size"], orig_font + 2)
            self.assertGreater(win.width(), orig_w)

            win.btn_zoom_out.click()
            self.app.processEvents()
            self.assertEqual(win.settings["font_size"], orig_font)

            # Maximize / Restore works directly in Mode 2 (Lyric compact tab)
            pre_fs_w, pre_fs_h = win.width(), win.height()
            win.btn_fullscreen.click()
            self.app.processEvents()
            self.assertTrue(win.is_fullscreen)
            self.assertEqual(win.btn_fullscreen._kind, "restore")
            self.assertAlmostEqual(win.windowOpacity(), 1.0, places=2)

            win.btn_fullscreen.click()
            self.app.processEvents()
            self.assertFalse(win.is_fullscreen)
            self.assertEqual(win.btn_fullscreen._kind, "maximize")
            self.assertEqual(win.width(), pre_fs_w)
            self.assertEqual(win.height(), pre_fs_h)

            # Pill/Dock mode: hover reveals mini caption+zoom strip, zoom works, restore returns to normal
            win.set_dock_mode("top", save=False)
            self.app.processEvents()
            self.assertTrue(win.dock_controls_widget.isVisible())
            self.assertTrue(win.btn_dock_minimize.isVisible())
            self.assertTrue(win.btn_dock_restore.isVisible())
            self.assertTrue(win.btn_dock_close.isVisible())
            self.assertTrue(win.btn_dock_zoom_in.isVisible())
            self.assertTrue(win.btn_dock_zoom_out.isVisible())

            dock_w_before = win.width()
            dock_font_before = int(win.settings["font_size"])
            win.btn_dock_zoom_in.click()
            self.app.processEvents()
            self.assertEqual(win.settings["font_size"], dock_font_before + 2)
            self.assertGreaterEqual(win.width(), dock_w_before)
            self.assertLessEqual(win.height(), 52)

            win.btn_dock_zoom_out.click()
            self.app.processEvents()
            self.assertEqual(win.settings["font_size"], dock_font_before)
            self.assertLessEqual(win.height(), 52)

            # Clicking '...' inside Pill/Dock opens QMenu with a valid QPoint
            dock_exec_args = []
            with patch.object(QMenu, "exec", lambda _m, pos=None: dock_exec_args.append(pos)):
                win.btn_dock_more.click()
            self.assertEqual(len(dock_exec_args), 1)
            self.assertIsInstance(dock_exec_args[0], QPoint)

            # Clicking Expand/Restore on Pill/Dock returns to full/normal window
            win.btn_dock_restore.click()
            self.app.processEvents()
            self.assertEqual(win._dock_mode, "off")
            self.assertFalse(win.dock_controls_widget.isVisible())
            self.assertGreaterEqual(win.height(), 140)
        finally:
            win.close()

    def test_ghost_mode_toggle_and_hotkey(self):
        win = LyricOverlayWindow(self._make_settings(ghost_mode_on_lock=True), _DummyListener(), _DummyProvider())
        win.show()
        self.app.processEvents()
        try:
            self.assertFalse(win.is_locked)
            self.assertFalse(win._ghost_active)

            win.toggle_lock()
            self.assertTrue(win.is_locked)
            self.assertTrue(win._ghost_active)
            self.assertFalse(win.size_grip.isVisible())

            # Global hotkey Ctrl+Alt+Shift+G toggles Ghost Mode off
            win._on_global_hotkey(_HK_GHOST_TOGGLE)
            self.assertFalse(win.is_locked)
            self.assertFalse(win._ghost_active)
        finally:
            win.close()

    def test_merged_audio_chip_and_unified_popup(self):
        win = LyricOverlayWindow(self._make_settings(always_show_controls=True), _DummyListener(), _DummyProvider())
        win.show()
        self.app.processEvents()
        try:
            # Disconnecting BT hides battery sub-labels ONLY, keeping audio_chip visible
            win.on_bt_battery_updated(None)
            self.assertTrue(win.audio_chip.isVisible())
            self.assertFalse(win.lbl_bt_text.isVisible())

            fake_bt = SimpleNamespace(
                connected=True,
                device_name="AirPods Pro",
                has_lr_split=True,
                left_connected=True,
                left_battery=85,
                left_charging=False,
                right_connected=True,
                right_battery=90,
                right_charging=False,
                overall_battery=85,
                case_battery=70,
                effective_min_battery=lambda: 85,
            )
            win.on_bt_battery_updated(fake_bt)
            self.assertTrue(win.lbl_bt_text.isVisible())
            self.assertIn("85%", win.lbl_bt_text.text())

            popup = AudioOutputPopup(
                [{"id": "dev1", "name": "Speakers (Realtek)", "is_default": True, "kind": "speaker"}],
                accent_hex="#38bdf8",
                app_lang="vi",
                volume=64,
                muted=False,
                bt_state=fake_bt,
            )
            vols = []
            mutes = []
            popup.volume_changed.connect(vols.append)
            popup.mute_toggled.connect(lambda: mutes.append(True))
            popup.slider_vol_pop.setValue(42)
            popup.btn_mute_pop.click()
            self.assertIn(42, vols)
            self.assertEqual(len(mutes), 1)
            popup.dismiss()
        finally:
            win.close()

    def test_settings_dialog_phase3_options_and_about_tab(self):
        cfg = self._make_settings()
        dlg = SettingsDialog(cfg)
        try:
            self.assertEqual(dlg.tabs.count(), 4)
            self.assertIn(APP_VERSION, dlg.lbl_about_version.text())

            saved = []
            dlg.settings_changed.connect(saved.append)

            dlg._apply_preset_in_dialog("full")
            dlg.slider_scrim.setValue(64)
            dlg.chk_acrylic.setChecked(True)
            dlg.chk_ghost_lock.setChecked(False)
            dlg.chk_auto_hide_fs.setChecked(False)
            dlg.combo_dock.setCurrentIndex(2)  # bottom
            dlg.save_and_close()

            self.assertEqual(len(saved), 1)
            out = saved[0]
            self.assertEqual(out["ui_preset"], "full")
            self.assertTrue(out["always_show_controls"])
            self.assertTrue(out["acrylic_enabled"])
            self.assertAlmostEqual(out["acrylic_tint_alpha"], 0.64, places=2)
            self.assertFalse(out["ghost_mode_on_lock"])
            self.assertFalse(out["auto_hide_fullscreen"])
            self.assertEqual(out["dock_mode"], "bottom")
        finally:
            dlg.close()

    def test_system_tray_8_languages(self):
        tray = SystemTrayManager(self.app, icon_path=None, app_lang="vi")
        try:
            for _label, code in APP_LANGUAGES:
                tray.set_language(code)
                self.assertIsNotNone(tray._menu)
                self.assertGreaterEqual(len(tray._menu.actions()), 6)
        finally:
            tray.hide()

    def test_phase3_i18n_complete_and_zero_emojis_in_codebase(self):
        required_keys = [
            "menu_more_tip", "menu_translate", "menu_zoom_in", "menu_zoom_out",
            "menu_search", "menu_wrong_lyrics", "menu_playlist", "menu_dock",
            "dock_off", "dock_top", "dock_bottom", "menu_presets",
            "preset_minimal", "preset_standard", "preset_full", "menu_fullscreen",
            "menu_to_tray", "menu_exit", "ghost_on_toast", "ghost_off_toast",
            "chip_audio_tip", "lbl_preset", "lbl_always_controls", "chk_always_controls",
            "lbl_acrylic", "chk_acrylic", "lbl_scrim", "lbl_ghost_lock",
            "chk_ghost_lock", "lbl_auto_hide_fs", "chk_auto_hide_fs", "lbl_dock_mode",
            "tab_about", "about_version", "about_desc", "about_hotkeys",
            "tray_show_hide", "tray_ghost_toggle", "tray_dock_top", "tray_dock_bottom",
            "tray_dock_off", "tray_playlist", "tray_search", "tray_settings", "tray_exit",
        ]
        self.assertEqual(len(APP_LANGUAGES), 8)
        for _lbl, code in APP_LANGUAGES:
            self.assertIn(code, STRINGS)
            for k in required_keys:
                self.assertIn(k, STRINGS[code], f"Missing i18n key '{k}' in lang '{code}'")
                self.assertTrue(bool(tr(code, k, ver=APP_VERSION)), f"Empty i18n value '{k}' in '{code}'")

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
