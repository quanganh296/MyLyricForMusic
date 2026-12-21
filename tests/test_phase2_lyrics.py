import os
import re
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from modules.cache_manager import LyricsCache, build_stable_cache_key
from modules.i18n import APP_LANGUAGES, STRINGS
from modules.karaoke_widgets import (
    KaraokeLyricWidget,
    build_karaoke_word_schedule,
    has_explicit_word_timestamps,
)
from modules.lyrics_provider import (
    CONFIDENCE_THRESHOLD,
    LyricsProvider,
    compute_candidate_confidence,
    format_clean_display_title,
    fuzzy_text_similarity,
    is_record_label_or_channel,
    normalize_unicode_text,
    parse_track_metadata,
    score_candidate_duration,
    validate_lrc_last_timestamp,
)
from modules.media_listener import MediaState, is_youtube_ad_or_non_music
from modules.overlay_window import LyricOverlayWindow, TrackGenerationTracker
from modules.qt_compat import QApplication
from modules.wrong_lyrics_dialog import WrongLyricsDialog


class TestTitleParserAndUnicode(unittest.TestCase):
    def test_prompt_mandatory_title_example(self):
        raw = "gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music"
        parsed = parse_track_metadata(raw, raw_artist="Grammy Music")
        self.assertEqual(parsed.title, "gái tây gốc Việt")
        self.assertEqual(parsed.artists, ["Nicole Nguyễn", "Tommy Tèo", "Billy100"])
        self.assertEqual(parsed.label, "Grammy Music")
        self.assertTrue(parsed.is_mv)
        self.assertNotIn("Grammy Music", parsed.artists)

        disp = format_clean_display_title(raw, "Grammy Music")
        self.assertEqual(disp, "gái tây gốc Việt — Nicole Nguyễn, Tommy Tèo, Billy100")

    def test_various_youtube_and_spotify_titles(self):
        p1 = parse_track_metadata(
            "SƠN TÙNG M-TP | ĐỪNG LÀM TRÁI TIM ANH ĐAU | OFFICIAL MUSIC VIDEO",
            "Sơn Tùng M-TP Official",
        )
        self.assertEqual(p1.title, "ĐỪNG LÀM TRÁI TIM ANH ĐAU")
        self.assertEqual(p1.artists, ["SƠN TÙNG M-TP"])
        self.assertTrue(p1.is_mv)

        p2 = parse_track_metadata("小野大輔 - ドラマティック", "Lantis Channel")
        self.assertEqual(p2.title, "ドラマティック")
        self.assertEqual(p2.artists, ["小野大輔"])
        self.assertEqual(p2.label, "Lantis Channel")

        p3 = parse_track_metadata("Cry for me - Michita ft 愛海", "Chill Vibes Channel")
        self.assertEqual(p3.title, "Cry for me")
        self.assertEqual(p3.artists, ["Michita", "愛海"])

        p4 = parse_track_metadata("Forget Me Now (Solo Version) [4K] [Lyrics] - Fishy, Trí Dũng", "")
        self.assertEqual(p4.title, "Forget Me Now")
        self.assertEqual(p4.artists, ["Fishy", "Trí Dũng"])
        self.assertIn("solo", p4.version_tags)

        # YouTube auto-generated '- Topic' channel keeps real artist
        p5 = parse_track_metadata("Attention", "Charlie Puth - Topic")
        self.assertEqual(p5.title, "Attention")
        self.assertEqual(p5.artists, ["Charlie Puth"])
        self.assertFalse(is_record_label_or_channel("Charlie Puth - Topic"))
        self.assertTrue(is_record_label_or_channel("Grammy Music"))

    def test_ytdlp_structured_metadata_takes_priority(self):
        parsed = parse_track_metadata(
            "Random Noisy Reupload [4K Vietsub] - Some Channel",
            "Some Channel",
            ytdlp_meta={"track": "gái tây gốc Việt", "artist": "Nicole Nguyễn, Tommy Tèo, Billy100", "album": "Single"},
        )
        self.assertTrue(parsed.from_structured_meta)
        self.assertEqual(parsed.title, "gái tây gốc Việt")
        self.assertEqual(parsed.artists, ["Nicole Nguyễn", "Tommy Tèo", "Billy100"])
        self.assertEqual(parsed.album, "Single")

    def test_unicode_opencc_vietnamese_and_rapidfuzz(self):
        # Vietnamese diacritics stripped
        self.assertEqual(normalize_unicode_text("gái tây gốc Việt"), "gai tay goc viet")
        self.assertEqual(fuzzy_text_similarity("gái tây gốc Việt", "Gai Tay Goc Viet"), 100.0)
        self.assertEqual(normalize_unicode_text("Đừng Làm Trái Tim Anh Đau"), "dung lam trai tim anh dau")

        # OpenCC Traditional <-> Simplified Chinese
        self.assertEqual(normalize_unicode_text("晴天歌詞"), normalize_unicode_text("晴天歌词"))
        self.assertEqual(fuzzy_text_similarity("愛海", "爱海"), 100.0)

        # Japanese dakuten & Korean Hangul preserved cleanly
        self.assertEqual(normalize_unicode_text("ドラマティック"), "ドラマティック")
        self.assertNotEqual(normalize_unicode_text("ドラマティック"), normalize_unicode_text("トラマティック"))
        self.assertEqual(normalize_unicode_text("봄날"), "봄날")

        # 2-char artist check preserved (exact word boundary, no false match inside longer word)
        prov = LyricsProvider()
        matched_vu, _, _ = prov._check_artist_match("Lạ Lùng - Vũ.", "Vũ.", "Lạ Lùng", "Vũ.")
        self.assertTrue(matched_vu)
        matched_false, _, _ = prov._check_artist_match("Some Song - IU", "IU", "Some Song", "Genius Band")
        self.assertFalse(matched_false)

        # Pure-Python zero-dependency fallback never fails even if both rapidfuzz & difflib are missing
        import modules.lyrics_provider as lp_mod
        with patch.object(lp_mod, "_rf_fuzz", None), patch.object(lp_mod, "_SequenceMatcher", None):
            self.assertGreaterEqual(fuzzy_text_similarity("Nhẹ Buông", "Nhe Buong Official"), 65.0)
            self.assertLess(fuzzy_text_similarity("Nhẹ Buông", "Hollow Front"), 40.0)
            p_fb = parse_track_metadata("Hằng ssi - NHẸ BUÔNG | Official Music Video", "Hằng ssi")
            self.assertEqual(p_fb.title, "NHẸ BUÔNG")
            self.assertIn("Hằng ssi", p_fb.artists)


class TestDurationAndTimestampScoring(unittest.TestCase):
    def test_duration_scoring_non_mv_vs_mv(self):
        ok_exact, sc_exact = score_candidate_duration(210.0, 212.0, is_mv=False)
        ok_close, sc_close = score_candidate_duration(210.0, 214.5, is_mv=False)
        ok_penal, sc_penal = score_candidate_duration(210.0, 218.0, is_mv=False)
        ok_rej, _ = score_candidate_duration(210.0, 265.0, is_mv=False)
        self.assertTrue(ok_exact and ok_close and ok_penal)
        self.assertFalse(ok_rej)
        self.assertGreater(sc_exact, sc_close)
        self.assertGreater(sc_close, 0.0)
        self.assertLess(sc_penal, 0.0)

        # MV allows cinematic intro/outro tolerance (12s diff stays positive, 60s diff rejected)
        ok_mv, sc_mv = score_candidate_duration(210.0, 222.0, is_mv=True)
        ok_mv_rej, _ = score_candidate_duration(210.0, 275.0, is_mv=True)
        self.assertTrue(ok_mv)
        self.assertGreater(sc_mv, 0.0)
        self.assertFalse(ok_mv_rej)

    def test_last_lrc_timestamp_validation(self):
        good_lines = [{"time": 12.0, "text": "A"}, {"time": 184.0, "text": "Z"}]
        ok, delta = validate_lrc_last_timestamp(good_lines, target_dur=190.0)
        self.assertTrue(ok)
        self.assertGreater(delta, 0.0)

        # Last line well past song end (and not trimmed intro) -> invalid!
        bad_lines = [{"time": 8.0, "text": "A"}, {"time": 235.0, "text": "Z"}]
        ok_bad, delta_bad = validate_lrc_last_timestamp(bad_lines, target_dur=190.0)
        self.assertFalse(ok_bad)
        self.assertLess(delta_bad, 0.0)

        # Trimmed-intro video (t_first > 22s, vocal span < duration) -> allowed
        trim_lines = [{"time": 35.0, "text": "A"}, {"time": 205.0, "text": "Z"}]
        ok_trim, _ = validate_lrc_last_timestamp(trim_lines, target_dur=190.0)
        self.assertTrue(ok_trim)

    def test_lrclib_exact_sends_duration_param(self):
        prov = LyricsProvider()
        mock_resp = MagicMock()
        mock_resp.status_code = 404
        with patch("modules.lyrics_provider.requests.get", return_value=mock_resp) as mock_get:
            prov._fetch_lrclib_exact("gái tây gốc Việt", "Nicole Nguyễn", duration=204.6)
            self.assertTrue(mock_get.called)
            called_url = mock_get.call_args[0][0]
            self.assertIn("duration=205", called_url)
            self.assertIn("lrclib.net/api/get", called_url)

    def test_confidence_threshold_separates_good_vs_bad_match(self):
        parsed = parse_track_metadata("gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music")
        c_good = compute_candidate_confidence(
            parsed, "gái tây gốc Việt", "Nicole Nguyễn, Tommy Tèo, Billy100",
            cand_dur=205.0, target_dur=206.0, has_real_sync=True,
            artist_matched=True, has_explicit_artist=True, last_ts_ok=True,
        )
        c_bad = compute_candidate_confidence(
            parsed, "Completely Wrong Track", "Unknown Singer",
            cand_dur=140.0, target_dur=206.0, has_real_sync=False,
            artist_matched=False, has_explicit_artist=True, last_ts_ok=False,
        )
        self.assertGreaterEqual(c_good, 0.85)
        self.assertLess(c_bad, CONFIDENCE_THRESHOLD)


class TestCacheStableKeysAndPinning(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory()
        self.cache = LyricsCache(self._tmpdir.name)

    def tearDown(self):
        self._tmpdir.cleanup()

    def test_stable_key_prefers_video_id_and_buckets_duration(self):
        self.assertEqual(build_stable_cache_key(video_id="dQw4w9WgXcQ", track="A", artist="B"), "vid_dQw4w9WgXcQ")
        k1 = build_stable_cache_key(track="Gái Tây Gốc Việt", artist="Nicole Nguyễn", duration=204.2)
        k2 = build_stable_cache_key(track="gai tay goc viet", artist="nicole nguyen", duration=205.8)
        k_diff_dur = build_stable_cache_key(track="gai tay goc viet", artist="nicole nguyen", duration=250.0)
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k_diff_dur)

    def test_pin_cannot_be_overwritten_by_auto_cache(self):
        pinned_data = {"title": "Right Song", "artist": "Right Artist", "lines": [{"time": 1.0, "text": "Correct"}]}
        self.cache.pin(pinned_data, video_id="abc123XYZ99", track="Right Song", artist="Right Artist", duration=200.0)

        # Unpinned auto save must NOT overwrite pinned entry!
        wrong_auto = {"title": "Wrong Song", "artist": "Wrong", "lines": [{"time": 1.0, "text": "Bad"}]}
        self.cache.set_stable(wrong_auto, video_id="abc123XYZ99", track="Right Song", artist="Right Artist", duration=200.0, pinned=False)

        loaded = self.cache.get_stable(video_id="abc123XYZ99", track="Right Song", artist="Right Artist", duration=200.0)
        self.assertIsNotNone(loaded)
        self.assertTrue(loaded.get("pinned"))
        self.assertEqual(loaded["title"], "Right Song")

    def test_legacy_cache_read_backward_compatible(self):
        legacy = {"title": "Old Cached", "artist": "Old Artist", "lines": [{"time": 2.0, "text": "Hello"}]}
        self.cache.set("Old Cached [MV]", "Old Artist", legacy)
        hit = self.cache.get_stable(track="Old Cached", artist="Old Artist", legacy_title="Old Cached [MV]", legacy_artist="Old Artist")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["title"], "Old Cached")


class TestAdAndNonMusicFilter(unittest.TestCase):
    def test_filters_youtube_ads_and_non_music(self):
        self.assertTrue(is_youtube_ad_or_non_music("Advertisement", "", 15.0, "chrome.exe")[0])
        self.assertTrue(is_youtube_ad_or_non_music("Quảng cáo", "YouTube", 12.0, "msedge.exe")[0])
        self.assertTrue(is_youtube_ad_or_non_music("Video will play after ad", "", 20.0, "chrome.exe")[0])
        self.assertTrue(is_youtube_ad_or_non_music("Short Bumper", "", 14.0, "chrome.exe")[0])
        self.assertTrue(is_youtube_ad_or_non_music("2 Hour Coding Livestream", "Dev Channel", 7200.0, "chrome.exe")[0])
        self.assertTrue(is_youtube_ad_or_non_music("Python Tutorial Episode 12", "Code Academy", 600.0, "chrome.exe")[0])

    def test_allows_real_music(self):
        self.assertFalse(is_youtube_ad_or_non_music(
            "gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music",
            "Grammy Music", 215.0, "chrome.exe"
        )[0])
        self.assertFalse(is_youtube_ad_or_non_music("Interlude", "Artist", 18.0, "spotify.exe")[0])
        self.assertFalse(is_youtube_ad_or_non_music("Review Cuộc Đời (Official MV)", "Singer", 230.0, "chrome.exe")[0])


class TestGenerationIdDebounceAndUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._app = QApplication.instance() or QApplication([])

    def test_10_rapid_track_switches_never_accept_stale_generation(self):
        tracker = TrackGenerationTracker(debounce_ms=400)
        gens = []
        for i in range(1, 11):
            g = tracker.begin_track(f"Track {i}", f"Artist {i}", duration=180.0 + i)
            gens.append(g)

        self.assertEqual(tracker.generation, 10)
        # All earlier generations 1..9 must be rejected!
        for stale_g in gens[:-1]:
            self.assertFalse(tracker.accept_result(stale_g))
            self.assertIsNone(tracker.consume_pending(expected_gen=stale_g))

        # Only the final generation 10 is accepted & consumed
        self.assertTrue(tracker.accept_result(10))
        payload = tracker.consume_pending(expected_gen=10)
        self.assertIsNotNone(payload)
        self.assertEqual(payload["title"], "Track 10")

    def test_overlay_10_rapid_switches_and_uncertain_wrong_lyrics_pin(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cache = LyricsCache(tmpdir)
            provider = LyricsProvider(cache)
            settings = {
                "font_family": "Segoe UI",
                "font_size": 22,
                "bg_opacity": 0.75,
                "display_mode": 2,
                "app_lang": "vi",
                "enable_translation": False,
                "enable_romanization": False,
                "enable_global_hotkeys": False,
                "sync_offset": 0.0,
                "lyric_lookahead_ms": 120,
                "device_offsets_ms": {},
                "track_offsets": {},
            }
            win = LyricOverlayWindow(settings, media_listener=None, lyrics_provider=provider)
            win._trigger_track_media_load = lambda: None
            win._start_async_lyric_fetch = lambda *a, **kw: None
            win.show()
            self._app.processEvents()

            try:
                gens = []
                for i in range(1, 11):
                    st = MediaState(title=f"Rapid Song {i}", artist=f"Singer {i}", is_playing=True, position=1.0, duration=200.0)
                    win._handle_media_updated(st)
                    gens.append(win._track_gen)

                # Stale async responses from tracks 1..9 arrive out of order -> MUST be ignored!
                for stale_i in (3, 7, 1, 9):
                    win._on_lyrics_fetched(
                        gens[stale_i - 1], f"Rapid Song {stale_i}", f"Singer {stale_i}", 200.0, False,
                        {"title": f"Stale {stale_i}", "synced": True, "has_real_timestamps": True, "lines": [{"time": 0.0, "text": f"WRONG STALE {stale_i}"}]}
                    )
                self.assertIsNone(win.current_lyrics)

                # Uncertain result for final track 10 -> displays uncertain status & exposes top candidates
                cands = [
                    {
                        "title": "Rapid Song 10", "artist": "Singer 10", "source": "LRCLIB Search",
                        "source_duration": 200.0, "dur_diff": 0.0, "confidence": 0.45,
                        "synced": True, "has_real_timestamps": True,
                        "preview": "Line A\nLine B",
                        "lines": [{"time": 1.0, "text": "Line A"}, {"time": 5.0, "text": "Line B"}],
                    }
                ]
                win._on_lyrics_fetched(
                    gens[-1], "Rapid Song 10", "Singer 10", 200.0, False,
                    {"uncertain": True, "synced": False, "candidates": cands, "lines": []},
                )
                self.assertTrue(win.current_lyrics.get("uncertain"))
                self.assertEqual(len(win._current_lyric_candidates), 1)
                self.assertEqual(win.btn_wrong_lyrics.objectName(), "WrongLyricsBtnWarn")

                # Open WrongLyricsDialog & pin candidate (stub search_custom so unit test never opens live sockets)
                provider.search_custom = lambda _q: []
                dlg = WrongLyricsDialog(provider, win._current_lyric_candidates, "Rapid Song 10", 200.0, app_lang="vi")
                pinned_out = {}
                dlg.candidate_pinned.connect(lambda d: pinned_out.update(d))
                dlg._apply_selected()
                self.assertTrue(pinned_out.get("pinned"))

                win.apply_pinned_candidate(pinned_out)
                self.assertTrue(win.current_lyrics.get("pinned"))
                self.assertEqual(win.btn_wrong_lyrics.objectName(), "WrongLyricsBtn")
                cached_hit = cache.get_stable(track="Rapid Song 10", artist="Singer 10", duration=200.0)
                self.assertIsNotNone(cached_hit)
                self.assertTrue(cached_hit.get("pinned"))
                dlg.close()
            finally:
                win.close()

    def test_karaoke_word_mode_vs_line_gradient_mode(self):
        kw = KaraokeLyricWidget()
        kw.resize(500, 80)

        # 1. Line-only LRC -> MUST use smooth line_gradient mode (no guessed word weights)
        line_only = [
            {"time": 10.0, "text": "Hello world this is a line"},
            {"time": 14.0, "text": "Next line"},
        ]
        self.assertFalse(has_explicit_word_timestamps(line_only[0]))
        sched_line = build_karaoke_word_schedule(line_only, 0)
        self.assertTrue(all(it["start"] == 10.0 for it in sched_line))
        kw.set_lyric_line(line_only, 0)
        self.assertEqual(kw.render_mode, "line_gradient")
        kw.set_playback_time(12.0)
        kw.grab()  # Exercises QLinearGradient paintEvent without crash

        # 2. Enhanced LRC with real word timestamps -> MUST use word-by-word mode
        prov = LyricsProvider()
        elrc = "[00:10.00]<00:10.00>Hello <00:10.80>world <00:11.60>karaoke\n[00:14.00]Next"
        parsed_elrc = prov.parse_lrc(elrc)
        self.assertTrue(has_explicit_word_timestamps(parsed_elrc[0]))
        kw.set_lyric_line(parsed_elrc, 0)
        self.assertEqual(kw.render_mode, "word")
        kw.set_playback_time(11.0)
        kw.grab()  # Exercises word-level paintEvent without crash

    def test_inflight_fetch_not_cancelled_by_oembed_or_ytdlp(self):
        tmpdir = tempfile.TemporaryDirectory()
        try:
            cache = LyricsCache(tmpdir.name)
            provider = LyricsProvider(cache)
            settings = {
                "font_family": "Segoe UI",
                "font_size": 22,
                "bg_opacity": 0.75,
                "display_mode": 1,
                "app_lang": "vi",
                "enable_translation": False,
                "enable_romanization": False,
                "sync_offset": 0.0,
                "lyric_lookahead_ms": 120,
                "device_offsets_ms": {},
                "track_offsets": {},
            }
            win = LyricOverlayWindow(settings, media_listener=None, lyrics_provider=provider)
            win._trigger_track_media_load = lambda: None
            started_fetches = []
            win._start_async_lyric_fetch = lambda *a, **kw: started_fetches.append((a, kw))
            try:
                ms_live = MediaState(
                    title="gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music",
                    artist="Grammy Music",
                    is_playing=True,
                    position=25.0,
                    duration=250.0,
                )
                win._handle_media_updated(ms_live)
                self.assertTrue(win._is_lyric_fetch_inflight())

                # oEmbed & yt-dlp metadata arriving while initial fetch/debounce is active must NOT spawn competing fetch
                win._on_youtube_original_title_resolved(
                    win._current_video_req_key or "",
                    "dTZGuJACBWg",
                    "gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV",
                    "Grammy Music Vietnam",
                )
                win._on_ytdlp_track_metadata_resolved(
                    win._current_video_req_key or "",
                    "dTZGuJACBWg",
                    {"track": "gái tây gốc Việt", "artist": "Nicole Nguyễn", "album": ""},
                )
                self.assertEqual(len(started_fetches), 0)

                # Even if a recheck callback arrives while current_lyrics is None, it must populate state cleanly
                win._track_debounce_timer.stop()
                win._on_lyrics_fetched(win._track_gen, ms_live.title, ms_live.artist, 250.0, True, None)
                self.assertIsNotNone(win.current_lyrics)
            finally:
                win.close()
        finally:
            tmpdir.cleanup()

    def test_all_8_languages_have_phase2_keys_and_zero_emojis(self):
        required = (
            "lbl_global_hotkeys", "chk_global_hotkeys", "btn_wrong_lyrics", "tip_wrong_lyrics",
            "wrong_lyrics_title", "wrong_lyrics_sub", "wrong_lyrics_empty", "wrong_lyrics_loading",
            "wrong_lyrics_apply", "wrong_lyrics_more", "wrong_lyrics_pinned_tag",
            "uncertain_lyrics", "non_music_skipped",
        )
        for _, code in APP_LANGUAGES:
            for k in required:
                self.assertIn(k, STRINGS[code], f"Missing Phase 2 i18n key '{k}' in '{code}'")
                self.assertTrue(str(STRINGS[code][k]).strip())

        emoji_re = re.compile(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]")
        py_files = [os.path.join(ROOT_DIR, "app.py")]
        for fn in os.listdir(os.path.join(ROOT_DIR, "modules")):
            if fn.endswith(".py"):
                py_files.append(os.path.join(ROOT_DIR, "modules", fn))
        for path in py_files:
            with open(path, "r", encoding="utf-8") as f:
                m = emoji_re.search(f.read())
            self.assertIsNone(m, f"Unexpected emoji in {path}")


if __name__ == "__main__":
    unittest.main()

