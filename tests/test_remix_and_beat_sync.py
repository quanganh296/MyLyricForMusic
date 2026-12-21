import json
import math
import os
import sys
import unittest
from unittest.mock import patch, MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from modules.qt_compat import QApplication
from modules.audio_beat_listener import (
    AudioAnalysisSnapshot,
    RealtimeAudioAnalyzer,
    RemixSyncEngine,
    detect_instrumental_breaks,
    estimate_initial_remix_params,
    fit_tempo_from_anchors,
)
from modules.lyrics_provider import (
    LyricsProvider,
    classify_track_version,
    parse_track_metadata,
    score_candidate_duration,
    validate_lrc_last_timestamp,
    extract_track_from_description,
    extract_caption_opening_lines,
    match_opening_lyrics_to_lrc,
)
from modules.media_listener import MediaState
from modules.overlay_window import LyricOverlayWindow
from modules.settings_dialog import SettingsDialog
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


class TestRemixClassificationAndOriginalFallback(unittest.TestCase):
    def test_classify_remix_speedup_slowed_and_original(self):
        vk1, sc1, prod1 = classify_track_version("Cắt Đôi Nỗi Sầu (Cukak Remix) - Tăng Duy Tân")
        self.assertEqual(vk1, "remix")
        self.assertIsNone(sc1)
        self.assertIn("cukak", prod1.lower())

        p1 = parse_track_metadata("Cắt Đôi Nỗi Sầu (Cukak Remix) - Tăng Duy Tân")
        self.assertEqual(p1.version_kind, "remix")
        self.assertTrue(p1.is_tempo_variant)
        self.assertIn("Cắt Đôi Nỗi Sầu", p1.title)
        self.assertNotIn("Remix", p1.title)
        self.assertIn("Tăng Duy Tân", p1.artists)

        p2 = parse_track_metadata("Em Của Ngày Hôm Qua - Sơn Tùng M-TP | Vinahouse Remix 2025 - Orinn Music")
        self.assertEqual(p2.version_kind, "remix")
        self.assertIn("Em Của Ngày Hôm Qua", p2.title)
        self.assertIn("Sơn Tùng M-TP", p2.artists)
        self.assertNotIn("Orinn Music", p2.artists)

        p3 = parse_track_metadata("Nơi Này Có Anh (Speed Up 1.2x) - Sơn Tùng M-TP")
        self.assertEqual(p3.version_kind, "speed_up")
        self.assertAlmostEqual(p3.explicit_tempo_scale, 1.2, places=2)
        self.assertIn("Nơi Này Có Anh", p3.title)

        p4 = parse_track_metadata("See Tình (Slowed + Reverb) - Hoàng Thùy Linh")
        self.assertEqual(p4.version_kind, "slowed")
        self.assertIn("See Tình", p4.title)

        # Standard original track MUST remain 'original'
        p_orig = parse_track_metadata(
            "gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music",
            "Grammy Music",
        )
        self.assertEqual(p_orig.version_kind, "original")
        self.assertFalse(p_orig.is_tempo_variant)
        self.assertEqual(p_orig.title, "gái tây gốc Việt")
        self.assertEqual(p_orig.artists, ["Nicole Nguyễn", "Tommy Tèo", "Billy100"])

    def test_duration_and_last_ts_allow_standard_original_for_remix_but_stay_strict_for_original(self):
        # Standard original song (240s) vs 1.2x Speed-Up (200s):
        # Strict mode rejects 40s mismatch; remix fallback accepts cleanly!
        ok_strict, sc_strict = score_candidate_duration(240.0, 200.0, is_mv=False, allow_remix_fallback=False)
        ok_rmx, sc_rmx = score_candidate_duration(240.0, 200.0, is_mv=False, allow_remix_fallback=True)
        self.assertTrue(ok_rmx)
        self.assertGreater(sc_rmx, 100.0)
        self.assertLess(sc_strict, 0.0)

        # Original LRC ending at 228s on a 195s Speed-Up video: rejected in strict mode, accepted in remix fallback!
        lines = [{"time": 12.0, "text": "Line 1"}, {"time": 228.0, "text": "Last line"}]
        ts_strict, _ = validate_lrc_last_timestamp(lines, 195.0, is_mv=False, allow_remix_fallback=False)
        ts_rmx, _ = validate_lrc_last_timestamp(lines, 195.0, is_mv=False, allow_remix_fallback=True)
        self.assertFalse(ts_strict)
        self.assertTrue(ts_rmx)

    def test_fetch_lyrics_remix_automatically_matches_standard_original(self):
        prov = LyricsProvider(cache_manager=None)
        std_lrc = "\n".join([
            "[00:14.00] Cắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu",
            "[00:18.50] Anh cắt đi cả bóng hình anh mang theo bên mình bấy lâu",
            "[00:23.00] Nỗi đau đã cạn cơn mưa trong tim cũng đã tan",
            "[00:28.00] Anh bán đi mọi nỗi buồn để chẳng còn gì ngoài thanh thản",
            "[03:40.00] Cắt đôi nỗi sầu kết thúc bài hát chuẩn",
        ])

        def _fake_get(url, headers=None, timeout=5):
            if "lrclib.net/api/get" in url:
                # Must NOT include strict duration param when playing a Remix/Speed-Up!
                self.assertNotIn("duration=", url)
                return MagicMock(
                    status_code=200,
                    json=lambda: {
                        "trackName": "Cắt Đôi Nỗi Sầu",
                        "artistName": "Tăng Duy Tân",
                        "duration": 236.0,
                        "syncedLyrics": std_lrc,
                        "plainLyrics": None,
                    },
                )
            if "ac.zingmp3.vn" in url:
                return MagicMock(status_code=200, json=lambda: {"data": {"items": []}})
            return MagicMock(status_code=404, json=lambda: {})

        with patch("modules.lyrics_provider.requests.get", side_effect=_fake_get):
            res = prov.fetch_lyrics(
                "Cắt Đôi Nỗi Sầu (Speed Up 1.2x) - Tăng Duy Tân",
                "Cukak Music",
                duration=196.0,
            )
        self.assertIsNotNone(res)
        self.assertFalse(res.get("uncertain", False))
        self.assertTrue(res.get("has_real_timestamps"))
        self.assertEqual(res.get("version_kind"), "speed_up")
        self.assertAlmostEqual(res.get("explicit_tempo_scale"), 1.2, places=2)
        self.assertTrue(res.get("remix_matched_original"))
        self.assertEqual(res.get("title"), "Cắt Đôi Nỗi Sầu")
        self.assertGreaterEqual(len(res.get("lines") or []), 5)


class TestOpeningLyricsIdentificationAndDescription(unittest.TestCase):
    def test_extract_track_from_remix_description(self):
        desc = (
            "Nhạc Remix TikTok 2025 Cực Căng\n"
            "Bài hát gốc: Cắt Đôi Nỗi Sầu - Tăng Duy Tân\n"
            "Mix & Master: DJ Producer\n"
        )
        t, a = extract_track_from_description(desc)
        self.assertEqual(t, "Cắt Đôi Nỗi Sầu")
        self.assertEqual(a, "Tăng Duy Tân")

    def test_extract_captions_json3_and_vtt_and_fit_exact_tempo(self):
        # Simulate a 1.20x remix with +10s longer DJ intro:
        # Original LRC lines at 12.0s, 18.0s, 24.0s, 30.0s
        # In Remix (1.20x faster + 10s extra intro):
        # video_t = 22.0s -> lrc 12.0s, video_t = 27.0s -> lrc 18.0s, video_t = 32.0s -> lrc 24.0s, video_t = 37.0s -> lrc 30.0s
        json3_payload = json.dumps({
            "events": [
                {"tStartMs": 1000, "segs": [{"utf8": "[Âm nhạc]"}]},
                {"tStartMs": 22000, "segs": [{"utf8": "Cắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu"}]},
                {"tStartMs": 27000, "segs": [{"utf8": "Anh cắt đi cả bóng hình anh mang theo bên mình"}]},
                {"tStartMs": 32000, "segs": [{"utf8": "Nỗi đau đã cạn cơn mưa trong tim cũng đã tan"}]},
                {"tStartMs": 37000, "segs": [{"utf8": "Anh bán đi mọi nỗi buồn để chẳng còn gì"}]},
            ]
        })
        opening = extract_caption_opening_lines(json3_payload, max_sec=50.0)
        self.assertEqual(len(opening), 4)
        self.assertAlmostEqual(opening[0][0], 22.0, places=1)

        vtt_payload = (
            "WEBVTT\n\n"
            "00:00:02.000 --> 00:00:05.000\n[Music]\n\n"
            "00:00:22.000 --> 00:00:26.000\nCắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu\n\n"
            "00:00:27.000 --> 00:00:31.000\nAnh cắt đi cả bóng hình anh mang theo bên mình\n"
        )
        vtt_open = extract_caption_opening_lines(vtt_payload, max_sec=50.0)
        self.assertEqual(len(vtt_open), 2)
        self.assertAlmostEqual(vtt_open[0][0], 22.0, places=1)

        lrc_lines = [
            {"time": 12.0, "text": "Cắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu"},
            {"time": 18.0, "text": "Anh cắt đi cả bóng hình anh mang theo bên mình"},
            {"time": 24.0, "text": "Nỗi đau đã cạn cơn mưa trong tim cũng đã tan"},
            {"time": 30.0, "text": "Anh bán đi mọi nỗi buồn để chẳng còn gì"},
            {"time": 36.0, "text": "Ngoài những giây phút bình yên"},
        ]
        score, anchors = match_opening_lyrics_to_lrc(opening, lrc_lines)
        self.assertGreaterEqual(score, 0.85)
        self.assertEqual(len(anchors), 4)

        fitted = fit_tempo_from_anchors(anchors)
        self.assertIsNotNone(fitted)
        tempo_sc, a_pos, a_lrc = fitted
        self.assertAlmostEqual(tempo_sc, 1.20, places=2)
        # Verify mapped timestamp at video_t=32s lands right on lrc=24.0s
        mapped_32 = a_lrc + (32.0 - a_pos) * tempo_sc
        self.assertAlmostEqual(mapped_32, 24.0, delta=0.2)

    def test_provider_identify_by_opening_lyrics(self):
        prov = LyricsProvider(cache_manager=None)
        std_lrc = (
            "[00:12.00] Cắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu\n"
            "[00:18.00] Anh cắt đi cả bóng hình anh mang theo bên mình\n"
            "[00:24.00] Nỗi đau đã cạn cơn mưa trong tim cũng đã tan\n"
            "[00:30.00] Anh bán đi mọi nỗi buồn để chẳng còn gì\n"
            "[00:36.00] Ngoài những giây phút bình yên\n"
        )
        opening = [
            (22.0, "Cắt đôi nỗi sầu anh buông tay cắt đôi nỗi sầu"),
            (27.0, "Anh cắt đi cả bóng hình anh mang theo bên mình"),
            (32.0, "Nỗi đau đã cạn cơn mưa trong tim cũng đã tan"),
        ]

        def _fake_get(url, headers=None, timeout=5):
            if "lrclib.net/api/search" in url:
                return MagicMock(
                    status_code=200,
                    json=lambda: [{
                        "id": 9991,
                        "trackName": "Cắt Đôi Nỗi Sầu",
                        "artistName": "Tăng Duy Tân",
                        "duration": 236.0,
                        "syncedLyrics": std_lrc,
                    }],
                )
            return MagicMock(status_code=200, json=lambda: {"data": {"items": []}})

        with patch("modules.lyrics_provider.requests.get", side_effect=_fake_get):
            identified = prov.identify_by_opening_lyrics(opening, duration=215.0, is_remix=True, version_kind="remix")

        self.assertIsNotNone(identified)
        self.assertTrue(identified.get("identified_by_opening_lyrics"))
        self.assertEqual(identified.get("title"), "Cắt Đôi Nỗi Sầu")
        self.assertGreaterEqual(len(identified.get("caption_anchors") or []), 3)


class TestRealtimeAudioDSPAndRemixSyncEngine(unittest.TestCase):
    def test_dsp_detects_135bpm_beat_only_vs_vocal_entry(self):
        sr = 8000
        az = RealtimeAudioAnalyzer()
        beat_period = 60.0 / 135.0

        # 7 seconds of pure 135 BPM Vinahouse bass kick + soft offbeat hi-hat (NO vocals)
        kick_samples = []
        for i in range(sr * 7):
            t = i / sr
            bt = t % beat_period
            env = math.exp(-bt * 18.0)
            s = 0.65 * env * math.sin(2.0 * math.pi * (95.0 - 45.0 * min(1.0, bt * 8.0)) * bt)
            if abs(bt - beat_period * 0.5) < 0.025:
                s += 0.04 * math.sin(2.0 * math.pi * 3500.0 * t)
            kick_samples.append(s)

        snap_beat = az.feed_mono_samples(kick_samples, sample_rate=sr, now_mono=10.0)
        self.assertTrue(snap_beat.audio_active)
        self.assertFalse(snap_beat.has_vocal)
        self.assertTrue(snap_beat.is_instrumental_active)
        self.assertEqual(snap_beat.status_label, "BEAT-ONLY")
        self.assertAlmostEqual(snap_beat.live_bpm, 135.0, delta=4.0)
        self.assertTrue(snap_beat.audio_suggests_remix)

        # Now vocals / rap enter (syllable-modulated vocal formants at 680 Hz & 1900 Hz)
        voc_samples = []
        for i in range(sr * 2):
            t = i / sr
            bt = t % beat_period
            kick = 0.25 * math.exp(-bt * 18.0) * math.sin(2.0 * math.pi * 90.0 * bt)
            syl = 0.5 + 0.5 * math.sin(2.0 * math.pi * 5.0 * t)
            voc = 0.40 * (syl ** 1.5) * (
                0.65 * math.sin(2.0 * math.pi * 680.0 * t) + 0.50 * math.sin(2.0 * math.pi * 1900.0 * t)
            )
            voc_samples.append(kick + voc)

        snap_voc = az.feed_mono_samples(voc_samples, sample_rate=sr, now_mono=12.0)
        self.assertTrue(snap_voc.has_vocal)
        self.assertFalse(snap_voc.is_instrumental_active)
        self.assertEqual(snap_voc.status_label, "VOCAL")

    def test_pre_rap_instrumental_break_hold_and_release_on_vocal_entry(self):
        # Song has chorus ending at t=60s, then a 10s instrumental break before a rapid rap verse at t=70s!
        lines = [
            {"time": 12.0, "text": "Chorus line one"},
            {"time": 56.0, "text": "Chorus line two"},
            {"time": 60.0, "text": "Last chorus line before rap"},
            # 10s beat-drop gap -> rapid rap verse starts at 70.0s!
            {"time": 70.0, "text": "Rap bar one fast flow entering right on beat drop"},
            {"time": 72.2, "text": "Rap bar two rapid syllables flowing nonstop here"},
            {"time": 74.4, "text": "Rap bar three keeping the rhythm tight and locked"},
            {"time": 76.6, "text": "Rap bar four finishing the verse cleanly now"},
        ]
        line_times = [ln["time"] for ln in lines]
        breaks = detect_instrumental_breaks(lines)
        self.assertIn(0, breaks)
        self.assertEqual(breaks[0]["kind"], "intro")
        self.assertIn(3, breaks)
        self.assertEqual(breaks[3]["kind"], "pre_rap_break")

        engine = RemixSyncEngine()
        engine.configure_for_lyrics(lines, version_kind="original", track_duration=210.0, orig_duration=210.0)
        self.assertAlmostEqual(engine.tempo_scale, 1.0, places=3)

        beat_only = AudioAnalysisSnapshot(
            audio_active=True, has_vocal=False, is_instrumental_active=True, vocal_prob=0.12, status_label="BEAT-ONLY"
        )
        vocal_on = AudioAnalysisSnapshot(
            audio_active=True, has_vocal=True, is_instrumental_active=False, vocal_prob=0.88, status_label="VOCAL"
        )

        # At t=66.5s (middle of beat-drop before rap): structural interlude shows '... (Nhạc đệm) ...'
        idx_mid, _, ph_mid = engine.evaluate_break_hold(
            local_pos=66.5, lyric_time=66.5, line_times=line_times,
            base_active_idx=2, lookahead_sec=0.12, audio_snap=beat_only, enable_audio_hold=True, now_mono=100.0
        )
        self.assertEqual(ph_mid, "interlude")

        # At t=70.0s, LRC expects Rap Bar 1, BUT instrumental beat-drop is STILL playing for 4.5 extra seconds!
        idx_h1, _, ph_h1 = engine.evaluate_break_hold(
            local_pos=70.0, lyric_time=70.0, line_times=line_times,
            base_active_idx=3, lookahead_sec=0.12, audio_snap=beat_only, enable_audio_hold=True, now_mono=103.5
        )
        self.assertTrue(engine.hold_active)
        self.assertEqual(ph_h1, "interlude")
        self.assertEqual(idx_h1, 2)  # Did NOT jump ahead into rap line 3!

        # Still instrumental at t=74.0s -> STILL holds on interlude!
        idx_h2, _, ph_h2 = engine.evaluate_break_hold(
            local_pos=74.0, lyric_time=74.0, line_times=line_times,
            base_active_idx=4, lookahead_sec=0.12, audio_snap=beat_only, enable_audio_hold=True, now_mono=107.5
        )
        self.assertTrue(engine.hold_active)
        self.assertEqual(ph_h2, "interlude")

        # At t=74.5s, rapper's voice enters! (first frame starts confirm, +0.15s releases cleanly!)
        engine.evaluate_break_hold(
            local_pos=74.5, lyric_time=74.5, line_times=line_times,
            base_active_idx=5, lookahead_sec=0.12, audio_snap=vocal_on, enable_audio_hold=True, now_mono=108.0
        )
        idx_rel, lrc_rel, ph_rel = engine.evaluate_break_hold(
            local_pos=74.65, lyric_time=74.65, line_times=line_times,
            base_active_idx=5, lookahead_sec=0.12, audio_snap=vocal_on, enable_audio_hold=True, now_mono=108.15
        )
        self.assertFalse(engine.hold_active)
        self.assertIsNone(ph_rel)
        self.assertEqual(idx_rel, 3)  # Releases RIGHT onto Rap Bar 1!
        self.assertAlmostEqual(lrc_rel, 70.0, places=2)
        # Dynamic shift locked at -4.65s so Rap Bar 2 (72.2s in LRC) will trigger at local_pos=76.85s!
        mapped_next = engine.map_position_to_lyric_time(76.85)
        self.assertAlmostEqual(mapped_next, 72.2, delta=0.15)

    def test_remix_tempo_auto_and_two_tap_learning_and_reset_on_original(self):
        # 1. Speed-up 1.20x auto scales time accurately
        t_sc, _, _ = estimate_initial_remix_params("speed_up", track_duration=200.0, orig_duration=240.0)
        self.assertAlmostEqual(t_sc, 1.20, places=2)

        # 2. Vinahouse Remix longer than original (extra DJ intro/outro) NEVER slows below 1.0x!
        t_rmx, _, _ = estimate_initial_remix_params("remix", track_duration=275.0, orig_duration=220.0)
        self.assertGreaterEqual(t_rmx, 1.04)

        # 3. Two manual sync taps during Remix learn exact 1.15x tempo
        eng = RemixSyncEngine()
        eng.configure_for_lyrics([{"time": 10.0, "text": "A"}], version_kind="remix")
        self.assertIsNone(eng.record_manual_sync_tap(20.0, 15.0))
        learned = eng.record_manual_sync_tap(40.0, 38.0)  # dl=23, dp=20 -> 1.15x!
        self.assertIsNotNone(learned)
        self.assertAlmostEqual(learned, 1.15, places=2)
        self.assertAlmostEqual(eng.tempo_scale, 1.15, places=2)

        # 4. Switching to Original song resets cleanly back to 1.00x!
        eng.reset_for_new_track()
        eng.configure_for_lyrics([{"time": 10.0, "text": "Orig"}], version_kind="original", track_duration=210.0, orig_duration=210.0)
        self.assertAlmostEqual(eng.tempo_scale, 1.0, places=3)
        self.assertEqual(eng.detected_kind, "original")


class TestOverlayRemixIntegrationAndI18n(unittest.TestCase):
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
            "auto_remix_sync": True,
            "enable_audio_beat_sync": True,
            "enable_global_hotkeys": False,
            "always_show_controls": True,
            "acrylic_enabled": True,
            "acrylic_tint_alpha": 0.58,
            "ghost_mode_on_lock": True,
            "auto_hide_fullscreen": False,
            "dock_mode": "off",
            "ui_preset": "standard",
            "device_offsets_ms": {},
            "track_offsets": {},
            "track_tempos": {},
            "win_x": 100,
            "win_y": 100,
            "win_w": 680,
            "win_h": 220,
        }
        cfg.update(overrides)
        return cfg

    def test_overlay_switches_between_remix_and_original_and_holds_pre_rap_break(self):
        win = LyricOverlayWindow(self._make_settings(), _DummyListener(), _DummyProvider())
        win._trigger_track_media_load = lambda: None
        win._start_async_lyric_fetch = lambda *a, **kw: None
        win.show()
        self.app.processEvents()
        try:
            # 1. Start a 1.20x Speed-Up Remix
            ms_rmx = MediaState(
                title="Cắt Đôi Nỗi Sầu (Speed Up 1.2x) - Tăng Duy Tân",
                artist="Cukak Music",
                is_playing=True,
                position=10.0,
                duration=196.0,
            )
            win._handle_media_updated(ms_rmx)
            gen1 = win._track_gen
            win._on_lyrics_fetched(gen1, ms_rmx.title, ms_rmx.artist, 196.0, False, {
                "title": "Cắt Đôi Nỗi Sầu",
                "artist": "Tăng Duy Tân",
                "synced": True,
                "has_real_timestamps": True,
                "source_duration": 236.0,
                "version_kind": "speed_up",
                "explicit_tempo_scale": 1.2,
                "lines": [
                    {"time": 12.0, "text": "Line 1"},
                    {"time": 60.0, "text": "Before rap break"},
                    {"time": 70.0, "text": "Rap bar one fast flow right here now"},
                    {"time": 72.0, "text": "Rap bar two fast flow right here now"},
                    {"time": 74.0, "text": "Rap bar three fast flow right here now"},
                ],
            })
            self.assertEqual(win.remix_engine.detected_kind, "speed_up")
            self.assertAlmostEqual(win.remix_engine.tempo_scale, 1.2, places=2)

            # 2. Switch to an Original track -> automatically resets back to 1.00x!
            ms_orig = MediaState(
                title="Cắt Đôi Nỗi Sầu - Tăng Duy Tân",
                artist="Tăng Duy Tân",
                is_playing=True,
                position=70.0,
                duration=236.0,
            )
            win._handle_media_updated(ms_orig)
            gen2 = win._track_gen
            win._on_lyrics_fetched(gen2, ms_orig.title, ms_orig.artist, 236.0, False, {
                "title": "Cắt Đôi Nỗi Sầu",
                "artist": "Tăng Duy Tân",
                "synced": True,
                "has_real_timestamps": True,
                "source_duration": 236.0,
                "version_kind": "original",
                "lines": [
                    {"time": 12.0, "text": "Line 1"},
                    {"time": 60.0, "text": "Before rap break"},
                    {"time": 70.0, "text": "Rap bar one fast flow right here now"},
                    {"time": 72.0, "text": "Rap bar two fast flow right here now"},
                    {"time": 74.0, "text": "Rap bar three fast flow right here now"},
                ],
            })
            self.assertEqual(win.remix_engine.detected_kind, "original")
            self.assertAlmostEqual(win.remix_engine.tempo_scale, 1.0, places=3)

            # 3. Simulate beat-only audio right at t=70.0s -> UI holds on '... (Nhạc đệm) ...'
            win._on_audio_analysis_updated(AudioAnalysisSnapshot(
                audio_active=True, has_vocal=False, is_instrumental_active=True, vocal_prob=0.10, status_label="BEAT-ONLY"
            ))
            win.playback_clock.seek_immediate(70.0)
            win.update_lyric_display()
            self.assertEqual(win.lbl_active.text(), tr("vi", "interlude_music"))
            self.assertEqual(win.lbl_next.text(), "Rap bar one fast flow right here now")
        finally:
            win.close()

    def test_settings_dialog_and_all_8_languages_remix_i18n(self):
        cfg = self._make_settings()
        dlg = SettingsDialog(cfg)
        try:
            saved = []
            dlg.settings_changed.connect(saved.append)
            dlg.chk_auto_remix.setChecked(False)
            dlg.chk_audio_beat.setChecked(False)
            dlg.save_and_close()
            self.assertEqual(len(saved), 1)
            self.assertFalse(saved[0]["auto_remix_sync"])
            self.assertFalse(saved[0]["enable_audio_beat_sync"])
        finally:
            dlg.close()

        required_keys = [
            "interlude_music", "lbl_auto_remix", "chk_auto_remix",
            "lbl_audio_beat", "chk_audio_beat", "menu_remix_sync",
            "remix_mode_auto", "remix_mode_orig", "remix_mode_remix",
            "remix_tempo_up", "remix_tempo_down", "remix_tempo_reset",
            "remix_identify_opening", "remix_toast_mode",
            "remix_identifying_toast", "remix_identified_toast", "remix_identify_none_toast",
        ]
        for _lbl, code in APP_LANGUAGES:
            self.assertIn(code, STRINGS)
            for k in required_keys:
                self.assertIn(k, STRINGS[code], f"Missing i18n key '{k}' in lang '{code}'")
                self.assertTrue(bool(tr(code, k, badge="Remix 1.15x", title="Test")))


if __name__ == "__main__":
    unittest.main()
