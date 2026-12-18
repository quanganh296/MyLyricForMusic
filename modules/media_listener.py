import asyncio
import ctypes
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional, Tuple

from modules.qt_compat import QObject, Signal, QThread
from modules.theme_extractor import ThemeExtractor

try:
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as MediaManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
    )
    from winsdk.windows.storage.streams import DataReader
    WINSDK_AVAILABLE = True
except Exception as e:
    print(f"[MediaListener Warning] winsdk import failed: {e}")
    WINSDK_AVAILABLE = False


def compute_gsmtc_position(
    raw_pos: float,
    upd_time: Optional[datetime],
    now_utc: datetime,
    cap_mono: float,
    is_playing: bool,
    duration: float,
    playback_rate: float = 1.0,
) -> Tuple[float, Optional[datetime], float, bool, float, Optional[float]]:
    """
    Pure, unit-testable computation of current playback position from Windows GSMTC timeline.

    When playing with a valid LastUpdatedTime, compensates for the elapsed wall time since GSMTC
    last wrote timeline.Position:
        position = raw_pos + max(0.0, (now_utc - upd_time).total_seconds()) * playback_rate
    anchored at `cap_mono` (recorded at the exact instant `now_utc` is sampled).

    Returns: (raw_pos, upd_time, estimated_pos, has_valid_upd, cap_mono, upd_age_sec)
    """
    raw_val = max(0.0, float(raw_pos or 0.0))
    dur_val = max(0.0, float(duration or 0.0))
    rate = float(playback_rate) if (playback_rate and 0.2 <= float(playback_rate) <= 4.0) else 1.0
    has_valid_upd = bool(upd_time is not None and getattr(upd_time, "year", 0) >= 2020)
    upd_age: Optional[float] = None

    if has_valid_upd and upd_time is not None:
        try:
            upd_age = (now_utc - upd_time).total_seconds()
        except Exception:
            upd_age = None
            has_valid_upd = False

    if is_playing and has_valid_upd and upd_age is not None:
        max_age = (dur_val + 15.0) if dur_val > 0.0 else 7200.0
        if -2.0 <= upd_age <= max_age:
            est = max(0.0, raw_val + max(0.0, upd_age) * rate)
            if dur_val > 0.0:
                est = min(dur_val, est)
            return raw_val, upd_time, est, True, cap_mono, upd_age

    clamped_raw = min(dur_val, raw_val) if dur_val > 0.0 else raw_val
    return raw_val, upd_time, clamped_raw, (not is_playing and has_valid_upd), cap_mono, upd_age


class PlaybackClock:
    """
    Smooth local playback clock anchored to monotonic time with gentle slew calibration.
    - Small GSMTC corrections (< slew_threshold_sec, default 200ms) during continuous playback are
      absorbed smoothly over ~0.35s instead of causing visible hard jumps.
    - Large deltas (>= 200ms), seeks, play/pause transitions, or track switches snap immediately.
    """

    def __init__(self, slew_threshold_sec: float = 0.20, slew_rate: float = 0.35):
        self.slew_threshold_sec: float = float(slew_threshold_sec)
        self.slew_rate: float = max(0.05, float(slew_rate))
        self.anchor_pos: float = 0.0
        self.anchor_mono: float = time.monotonic()
        self.is_playing: bool = False
        self.playback_rate: float = 1.0
        self.duration: float = 0.0
        self.slew_remaining: float = 0.0
        self.last_drift_ms: float = 0.0
        self.last_mode: str = "init"
        self._last_tick_mono: float = self.anchor_mono

    def reset(
        self,
        position: float = 0.0,
        is_playing: bool = False,
        playback_rate: float = 1.0,
        duration: float = 0.0,
        captured_at: Optional[float] = None,
    ) -> None:
        now_m = time.monotonic() if captured_at is None else float(captured_at)
        self.duration = max(0.0, float(duration or 0.0))
        self.playback_rate = float(playback_rate) if (playback_rate and 0.2 <= float(playback_rate) <= 4.0) else 1.0
        pos = max(0.0, float(position or 0.0))
        if self.duration > 0.0:
            pos = min(self.duration, pos)
        self.anchor_pos = pos
        self.anchor_mono = now_m
        self._last_tick_mono = now_m
        self.is_playing = bool(is_playing)
        self.slew_remaining = 0.0
        self.last_drift_ms = 0.0
        self.last_mode = "reset"

    def _raw_local_at(self, now_mono: float) -> float:
        if self.is_playing:
            elapsed = max(0.0, now_mono - self.anchor_mono)
            pos = self.anchor_pos + elapsed * self.playback_rate
        else:
            pos = self.anchor_pos
        if self.duration > 0.0:
            pos = min(self.duration, pos)
        return max(0.0, pos)

    def calibrate(
        self,
        gsmtc_pos: float,
        captured_at: float,
        is_playing: bool,
        playback_rate: float = 1.0,
        duration: float = 0.0,
        force_snap: bool = False,
        now_mono: Optional[float] = None,
    ) -> float:
        """
        Reconciles the local clock with a fresh GSMTC measurement.
        Returns the measured drift (gsmtc_now - local_now) in seconds.
        """
        now_m = time.monotonic() if now_mono is None else float(now_mono)
        rate = float(playback_rate) if (playback_rate and 0.2 <= float(playback_rate) <= 4.0) else 1.0
        dur = max(0.0, float(duration or 0.0))
        cap_m = float(captured_at)

        # Project incoming GSMTC sample forward from captured_at -> now_m
        gsmtc_now = max(0.0, float(gsmtc_pos or 0.0))
        if is_playing:
            gsmtc_now += max(0.0, now_m - cap_m) * rate
        if dur > 0.0:
            gsmtc_now = min(dur, gsmtc_now)

        local_now = self.get_position(now_mono=now_m)
        drift_sec = gsmtc_now - local_now
        self.last_drift_ms = round(drift_sec * 1000.0, 1)

        state_changed = (bool(is_playing) != self.is_playing) or (abs(rate - self.playback_rate) > 0.01)
        self.duration = dur
        self.playback_rate = rate

        if force_snap or state_changed or (not is_playing) or abs(drift_sec) >= self.slew_threshold_sec:
            self.anchor_pos = gsmtc_now
            self.anchor_mono = now_m
            self._last_tick_mono = now_m
            self.is_playing = bool(is_playing)
            self.slew_remaining = 0.0
            self.last_mode = "snap"
        else:
            # Smooth slew: keep current visual position continuous and absorb small drift gently
            self.anchor_pos = local_now
            self.anchor_mono = now_m
            self._last_tick_mono = now_m
            self.is_playing = True
            self.slew_remaining = drift_sec
            self.last_mode = "slew"

        return drift_sec

    def seek_immediate(self, target_sec: float, now_mono: Optional[float] = None) -> float:
        now_m = time.monotonic() if now_mono is None else float(now_mono)
        target = max(0.0, float(target_sec))
        if self.duration > 0.0:
            target = min(self.duration, target)
        self.anchor_pos = target
        self.anchor_mono = now_m
        self._last_tick_mono = now_m
        self.slew_remaining = 0.0
        self.last_drift_ms = 0.0
        self.last_mode = "seek"
        return target

    def get_position(self, now_mono: Optional[float] = None) -> float:
        now_m = time.monotonic() if now_mono is None else float(now_mono)
        dt = max(0.0, now_m - self._last_tick_mono)
        self._last_tick_mono = now_m

        if self.is_playing and abs(self.slew_remaining) > 1e-5 and dt > 0.0:
            # Consume slew smoothly at up to slew_rate * dt (gentle +/-35% tempo nudge, never goes backwards)
            max_step = dt * self.slew_rate
            if abs(self.slew_remaining) <= max_step:
                step = self.slew_remaining
            else:
                step = max_step if self.slew_remaining > 0.0 else -max_step
            self.anchor_pos = max(0.0, self.anchor_pos + step)
            self.slew_remaining -= step

        return self._raw_local_at(now_m)


class MediaState:
    def __init__(
        self,
        title: str = "",
        artist: str = "",
        album: str = "",
        is_playing: bool = False,
        position: float = 0.0,
        duration: float = 0.0,
        thumbnail_bytes: Optional[bytes] = None,
        playback_rate: float = 1.0,
        captured_at: Optional[float] = None,
        raw_position: Optional[float] = None,
        last_updated_time: Optional[datetime] = None,
        upd_age_at_capture: Optional[float] = None,
        has_valid_upd: bool = False,
        source_event: str = "poll",
        app_id: str = "",
    ):
        self.title = title
        self.artist = artist
        self.album = album
        self.is_playing = bool(is_playing)
        self.position = max(0.0, float(position or 0.0))
        self.duration = max(0.0, float(duration or 0.0))
        self.thumbnail_bytes = thumbnail_bytes
        self.playback_rate = float(playback_rate) if (playback_rate and 0.2 <= float(playback_rate) <= 4.0) else 1.0
        self.created_at = time.time()
        self.captured_at = float(captured_at) if captured_at is not None else time.monotonic()
        self.raw_position = float(raw_position) if raw_position is not None else self.position
        self.last_updated_time = last_updated_time
        self.upd_age_at_capture = upd_age_at_capture
        self.has_valid_upd = bool(has_valid_upd)
        self.source_event = source_event
        self.app_id = app_id

    def get_current_position(self, now_mono: Optional[float] = None) -> float:
        if self.is_playing:
            now_m = time.monotonic() if now_mono is None else float(now_mono)
            elapsed = max(0.0, now_m - self.captured_at)
            pos = self.position + elapsed * self.playback_rate
            if self.duration and self.duration > 0.0:
                pos = min(self.duration, pos)
            return pos
        return self.position

    def get_live_upd_age(self) -> Optional[float]:
        if self.last_updated_time is None or getattr(self.last_updated_time, "year", 0) < 2020:
            return None
        try:
            return (datetime.now(timezone.utc) - self.last_updated_time).total_seconds()
        except Exception:
            return self.upd_age_at_capture


def is_browser_junk_title(title: str, artist: str = "", app_id: str = "") -> bool:
    """Detect whether a title is a browser tab / page name rather than actual music playback."""
    if not title:
        return True
    t_lower = title.strip().lower()
    a_lower = (artist or "").strip().lower()

    junk_exact = {
        "new tab", "tab mới", "about:blank", "google", "chrome",
        "google chrome", "microsoft edge", "edge", "home", "trang chủ",
        "cài đặt", "settings", "history", "downloads", "extensions",
        "tiện ích mở rộng", "bookmarks", "dấu trang", "untitled", "untitled - google chrome"
    }
    if t_lower in junk_exact:
        return True

    if not a_lower:
        for suffix in [" - google chrome", " - microsoft edge", " - brave", " - opera", " - firefox"]:
            if t_lower.endswith(suffix):
                return True
        known_sites = [
            "facebook", "shopee", "lazada", "tiki", "github", "vnexpress",
            "dantri", "tuoitre", "reddit", "twitter", "instagram", "tiktok"
        ]
        for site in known_sites:
            if site in t_lower and not ("ft." in t_lower or "feat" in t_lower or "-" in t_lower or "|" in t_lower):
                return True

    return False


_AD_TITLE_EXACT = {
    "advertisement", "ad", "ads", "quảng cáo", "quang cao", "sponsored",
    "được tài trợ", "duoc tai tro", "skip ad", "bỏ qua quảng cáo",
    "video will play after ad", "youtube ads", "spotify advertisement",
    "audio advertisement", "commercial break", "広告", "广告", "광고", "โฆษณา",
}
_AD_TITLE_RE = re.compile(
    r"(?i)(?:^\s*(?:ad\s*[·:\-]|advertisement\b|sponsored\b|quảng\s*cáo\b|được\s*tài\s*trợ\b|"
    r"video\s+will\s+play\s+after\s+ad\b|skip\s+ad\b|bỏ\s*qua\s*quảng\s*cáo\b|広告|广告|광고))"
)
_MUSIC_HINT_RE = re.compile(
    r"(?i)(?:\bofficial\s*(?:music\s*)?video\b|\bofficial\s*mv\b|\bofficial\s*audio\b|"
    r"\bm/v\b|\blyrics?\b|\bkaraoke\b|\bacoustic\b|\bcover\b|\bremix\b|\bost\b|"
    r"\bft\.?\b|\bfeat\.?\b|\bfeaturing\b|\bsoundtrack\b|\bmusic\s*video\b|"
    r"vietsub|nhạc|ca\s*khúc|歌詞|가사|歌词)"
)
_NON_MUSIC_TITLE_RE = re.compile(
    r"(?i)(?:\bpodcast\b|\blivestream\b|\bgameplay\b|\bwalkthrough\b|\bplaythrough\b|"
    r"\btutorial\b|\bunboxing\b|\breview\b|\bvlog\b|\breaction\b|\bfull\s*movie\b|"
    r"\btrailer\b|\bhighlights?\b|\bstream\s*highlights?\b|\bspeedrun\b|\bdevlog\b|"
    r"\blecture\b|\bwebinar\b|\bkeynote\b|\binterview\b|\bnews\b|\bbreaking\s*news\b|"
    r"\bshorts\b|#shorts|\bepisode\s*\d+\b|\bep\.?\s*\d{2,}\b|"
    r"tập\s*\d+|phim\s*bộ|phim\s*hay|bản\s*tin|thời\s*sự|tin\s*tức|hướng\s*dẫn|"
    r"trực\s*tiếp\s*bóng\s*đá|bình\s*luận\s*bóng\s*đá|giải\s*đấu|đập\s*hộp)"
)
_DEDICATED_MUSIC_APPS = ("spotify", "applemusic", "tidal", "deezer", "foobar", "musicbee", "aimp", "vlc", "zune")


def is_youtube_ad_or_non_music(
    title: str,
    artist: str = "",
    duration: float = 0.0,
    app_id: str = "",
) -> Tuple[bool, str]:
    """
    Filters out YouTube / Spotify ads and clearly non-music browser videos (podcasts,
    livestreams, gameplay, tutorials, Shorts/bumpers, >30min VODs).
    Returns (should_skip: bool, reason: str).
    """
    t = (title or "").strip()
    a = (artist or "").strip()
    t_low = t.lower()
    a_low = a.lower()
    app_low = (app_id or "").lower()
    dur = float(duration or 0.0)

    if not t:
        return True, "empty_title"

    # 1. Explicit ad titles (applies to both YouTube and Spotify free ads)
    if t_low in _AD_TITLE_EXACT or _AD_TITLE_RE.search(t):
        return True, "ad_title"
    if a_low in ("advertisement", "sponsored", "youtube ads", "quảng cáo"):
        return True, "ad_artist"

    is_music_app = any(k in app_low for k in _DEDICATED_MUSIC_APPS)
    has_music_hint = bool(_MUSIC_HINT_RE.search(t))

    # 2. Abnormally short browser clip (< 20s) -> ad bumper / preview / Shorts
    if (not is_music_app) and 0.0 < dur < 20.0:
        return True, f"too_short({dur:.1f}s)"

    # 3. Very short (20..35s) browser clip with no music cue and no/generic artist -> likely unskippable ad
    if (not is_music_app) and 20.0 <= dur <= 35.0 and (not has_music_hint) and (not a_low or a_low == "youtube"):
        return True, f"likely_ad_short({dur:.1f}s)"

    # 4. Abnormally long video (> 30 min) on browser -> podcast / stream / movie / compilation
    if (not is_music_app) and dur > 1800.0:
        return True, f"too_long({dur:.0f}s)"

    # 5. Clear non-music video title keywords on browser (unless explicitly tagged as music/MV/OST)
    if (not is_music_app) and (not has_music_hint) and _NON_MUSIC_TITLE_RE.search(t):
        return True, "non_music_keyword"

    return False, ""


class MediaListenerWorker(QObject):
    """
    Event-driven Windows GSMTC listener running on a dedicated QThread asyncio loop.
    Subscribes to SessionsChanged, CurrentSessionChanged, TimelinePropertiesChanged,
    PlaybackInfoChanged, and MediaPropertiesChanged for instant (<25ms) updates, backed
    by a slow 1.5s calibration poll so WinRT never blocks the GUI thread.
    """
    media_updated = Signal(object)  # Emits MediaState
    session_closed = Signal()

    def __init__(self, poll_interval: float = 1.5):
        super().__init__()
        self.poll_interval = max(0.5, float(poll_interval))
        self._running = True

        # Asyncio event-driven synchronization
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wake_event: Optional[asyncio.Event] = None
        self._pending_trigger_source: str = "poll"
        self._manager: Any = None
        self._mgr_tokens: list = []
        self._session_subs: Dict[int, Tuple[Any, list]] = {}

        # State tracking across updates
        self.current_title: Optional[str] = None
        self.current_artist: Optional[str] = None
        self.current_thumb_bytes: Optional[bytes] = None
        self.prev_track_thumb_bytes: Optional[bytes] = None
        self._thumb_track_time: float = 0.0
        self._last_thumb_poll_time: float = 0.0
        self._thumb_refresh_count: int = 0
        self.is_playing: bool = False
        self.last_raw_pos: Optional[float] = None
        self.last_upd_time: Optional[datetime] = None
        self.stale_upd_time: Optional[datetime] = None
        self.last_win_pos: float = 0.0
        self.last_win_time: float = time.time()
        self.last_active_media_state: Optional[MediaState] = None
        self.no_media_since: Optional[float] = None

    @staticmethod
    def _compute_gsmtc_position(timeline, is_playing: bool, duration: float, playback_rate: float = 1.0):
        """
        Extracts timeline.position & timeline.last_updated_time and computes the exact
        LastUpdatedTime-compensated playback position anchored at cap_mono.
        """
        raw_pos = timeline.position.total_seconds() if (timeline and timeline.position) else 0.0
        upd_time = getattr(timeline, "last_updated_time", None) if timeline else None
        now_utc = datetime.now(timezone.utc)
        cap_mono = time.monotonic()
        return compute_gsmtc_position(
            raw_pos=raw_pos,
            upd_time=upd_time,
            now_utc=now_utc,
            cap_mono=cap_mono,
            is_playing=is_playing,
            duration=duration,
            playback_rate=playback_rate,
        )

    def _signal_wakeup(self, reason: str = "event") -> None:
        """Thread-safe wakeup called from WinRT callback threads."""
        loop = self._loop
        ev = self._wake_event
        if loop is None or ev is None or not self._running:
            return

        def _set() -> None:
            self._pending_trigger_source = reason
            if not ev.is_set():
                ev.set()

        try:
            loop.call_soon_threadsafe(_set)
        except Exception:
            pass

    def stop(self) -> None:
        self._running = False
        self._signal_wakeup("stop")

    def run(self) -> None:
        if not WINSDK_AVAILABLE:
            print("[MediaListenerWorker] winsdk not available, running dummy loop.")
            while self._running:
                QThread.msleep(1000)
            return

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._event_loop())
        finally:
            self._loop = None
            loop.close()

    def _attach_session_handlers(self, manager) -> None:
        """Subscribes WinRT change events to all currently active GSMTC sessions."""
        if manager is None:
            return
        try:
            sessions = list(manager.get_sessions() or [])
        except Exception:
            return

        live_ids = set()
        for s in sessions:
            sid = id(s)
            live_ids.add(sid)
            if sid in self._session_subs:
                continue
            tokens = []
            for add_name, rem_name, tag in (
                ("add_timeline_properties_changed", "remove_timeline_properties_changed", "event:timeline"),
                ("add_playback_info_changed", "remove_playback_info_changed", "event:playback"),
                ("add_media_properties_changed", "remove_media_properties_changed", "event:media"),
            ):
                add_fn = getattr(s, add_name, None)
                if callable(add_fn):
                    try:
                        tok = add_fn(lambda _sender, _args, r=tag: self._signal_wakeup(r))
                        tokens.append((rem_name, tok))
                    except Exception:
                        pass
            self._session_subs[sid] = (s, tokens)

        # Unsubscribe any vanished sessions cleanly
        for stale_sid in list(self._session_subs.keys()):
            if stale_sid not in live_ids:
                s_obj, toks = self._session_subs.pop(stale_sid)
                for rem_name, tok in toks:
                    rem_fn = getattr(s_obj, rem_name, None)
                    if callable(rem_fn):
                        try:
                            rem_fn(tok)
                        except Exception:
                            pass

    def _detach_all_handlers(self) -> None:
        for sid in list(self._session_subs.keys()):
            s_obj, toks = self._session_subs.pop(sid)
            for rem_name, tok in toks:
                rem_fn = getattr(s_obj, rem_name, None)
                if callable(rem_fn):
                    try:
                        rem_fn(tok)
                    except Exception:
                        pass
        mgr = self._manager
        self._manager = None
        if mgr is not None:
            for rem_name, tok in self._mgr_tokens:
                rem_fn = getattr(mgr, rem_name, None)
                if callable(rem_fn):
                    try:
                        rem_fn(tok)
                    except Exception:
                        pass
        self._mgr_tokens.clear()

    async def _ensure_manager(self):
        if self._manager is not None:
            return self._manager
        try:
            mgr = await MediaManager.request_async()
            if mgr is None:
                return None
            self._manager = mgr
            self._mgr_tokens = []
            for add_name, rem_name, tag in (
                ("add_sessions_changed", "remove_sessions_changed", "event:sessions"),
                ("add_current_session_changed", "remove_current_session_changed", "event:current_session"),
            ):
                add_fn = getattr(mgr, add_name, None)
                if callable(add_fn):
                    try:
                        tok = add_fn(lambda _sender, _args, r=tag: self._signal_wakeup(r))
                        self._mgr_tokens.append((rem_name, tok))
                    except Exception:
                        pass
            self._attach_session_handlers(mgr)
            return mgr
        except Exception as e:
            print(f"[MediaListener] MediaManager init warning: {e}")
            return None

    async def _event_loop(self) -> None:
        self._wake_event = asyncio.Event()
        source_reason = "init"
        try:
            while self._running:
                try:
                    mgr = await self._ensure_manager()
                    if mgr is not None:
                        self._attach_session_handlers(mgr)
                    state = await self._get_current_media_state(manager=mgr, source_event=source_reason)
                    if state:
                        self.no_media_since = None
                        self.media_updated.emit(state)
                    else:
                        if self.current_title is not None:
                            now = time.time()
                            if self.no_media_since is None:
                                self.no_media_since = now
                            elif now - self.no_media_since > 5.0:
                                self.current_title = None
                                self.current_artist = None
                                self.current_thumb_bytes = None
                                self.prev_track_thumb_bytes = None
                                self.last_active_media_state = None
                                self.session_closed.emit()
                except Exception as e:
                    print(f"[MediaListener Loop Warning] {e}")

                if not self._running:
                    break

                # Wait for instant WinRT event OR slow 1.5s calibration timeout
                self._wake_event.clear()
                try:
                    await asyncio.wait_for(self._wake_event.wait(), timeout=self.poll_interval)
                    source_reason = self._pending_trigger_source or "event"
                    if not self._running:
                        break
                    # Coalesce rapid WinRT burst events (e.g. Media + Playback + Timeline within 25ms)
                    await asyncio.sleep(0.025)
                    self._wake_event.clear()
                except asyncio.TimeoutError:
                    source_reason = "poll"
        finally:
            self._detach_all_handlers()
            self._wake_event = None

    async def _get_best_session_data(self, manager) -> Optional[Dict[str, Any]]:
        sessions = manager.get_sessions()
        curr_session = manager.get_current_session()

        candidates = []
        for s in sessions:
            try:
                props = await s.try_get_media_properties_async()
                if not props or not props.title:
                    continue
                title = props.title.strip()
                artist = (props.artist or "").strip()
                album = (props.album_title or "").strip()
                app_id = (s.source_app_user_model_id or "").lower()

                playback = s.get_playback_info()
                status = playback.playback_status if playback else PlaybackStatus.CLOSED
                is_playing = (status == PlaybackStatus.PLAYING)
                pb_rate = getattr(playback, "playback_rate", None) if playback else None
                rate = float(pb_rate) if (pb_rate is not None and 0.2 <= float(pb_rate) <= 4.0) else 1.0

                timeline = s.get_timeline_properties()
                duration = timeline.end_time.total_seconds() if (timeline and timeline.end_time) else 0.0
                raw_pos, upd_time, true_pos, has_valid_upd, cap_mono, upd_age = self._compute_gsmtc_position(
                    timeline, is_playing, duration, playback_rate=rate
                )

                if is_browser_junk_title(title, artist, app_id) and not is_playing:
                    continue

                skip_nm, skip_reason = is_youtube_ad_or_non_music(title, artist, duration, app_id)
                if skip_nm:
                    sig = f"{title}|{skip_reason}"
                    if sig != getattr(self, "_last_skipped_sig", ""):
                        self._last_skipped_sig = sig
                        print(f"[MediaListener] Ignored non-music/ad session ({skip_reason}): {title}")
                    continue

                score = 0
                if is_playing:
                    score += 1000
                if artist:
                    score += 300
                if duration > 15.0:
                    score += 200
                if "spotify" in app_id:
                    score += 100
                if s == curr_session:
                    score += 50
                if self.current_title and title == self.current_title:
                    score += 600 if is_playing else 250

                candidates.append({
                    "score": score,
                    "session": s,
                    "title": title,
                    "artist": artist,
                    "album": album,
                    "is_playing": is_playing,
                    "duration": duration,
                    "raw_position": raw_pos,
                    "upd_time": upd_time,
                    "upd_age": upd_age,
                    "position": true_pos,
                    "captured_at": cap_mono,
                    "has_valid_upd": has_valid_upd,
                    "playback_rate": rate,
                    "app_id": app_id,
                    "thumbnail_ref": props.thumbnail,
                })
            except Exception:
                continue

        if not candidates:
            if curr_session:
                try:
                    props = await curr_session.try_get_media_properties_async()
                    if props and props.title:
                        title = props.title.strip()
                        artist = (props.artist or "").strip()
                        app_id = (curr_session.source_app_user_model_id or "").lower()
                        if not is_browser_junk_title(title, artist, app_id):
                            playback = curr_session.get_playback_info()
                            is_playing = (playback.playback_status == PlaybackStatus.PLAYING) if playback else False
                            pb_rate = getattr(playback, "playback_rate", None) if playback else None
                            rate = float(pb_rate) if (pb_rate is not None and 0.2 <= float(pb_rate) <= 4.0) else 1.0
                            timeline = curr_session.get_timeline_properties()
                            dur = timeline.end_time.total_seconds() if (timeline and timeline.end_time) else 0.0
                            skip_nm, _ = is_youtube_ad_or_non_music(title, artist, dur, app_id)
                            if skip_nm:
                                return None
                            raw_pos, upd_time, true_pos, has_valid_upd, cap_mono, upd_age = self._compute_gsmtc_position(
                                timeline, is_playing, dur, playback_rate=rate
                            )
                            return {
                                "session": curr_session,
                                "title": title,
                                "artist": artist,
                                "album": (props.album_title or "").strip(),
                                "is_playing": is_playing,
                                "duration": dur,
                                "raw_position": raw_pos,
                                "upd_time": upd_time,
                                "upd_age": upd_age,
                                "position": true_pos,
                                "captured_at": cap_mono,
                                "has_valid_upd": has_valid_upd,
                                "playback_rate": rate,
                                "app_id": app_id,
                                "thumbnail_ref": props.thumbnail,
                            }
                except Exception:
                    pass
            return None

        candidates.sort(key=lambda x: x["score"], reverse=True)
        return candidates[0]

    async def _get_current_media_state(self, manager=None, source_event: str = "poll") -> Optional[MediaState]:
        try:
            mgr = manager if manager is not None else await MediaManager.request_async()
            if not mgr:
                return None

            best = await self._get_best_session_data(mgr)
            if not best:
                return None

            title = best["title"]
            artist = best["artist"]
            album = best["album"]
            win_is_playing = best["is_playing"]
            raw_pos = best.get("raw_position", best["position"])
            upd_time = best.get("upd_time")
            upd_age = best.get("upd_age")
            true_pos = best["position"]
            cap_mono = float(best.get("captured_at") or time.monotonic())
            has_valid_upd = bool(best.get("has_valid_upd", False))
            duration = best["duration"]
            app_id = best.get("app_id", "")

            if self.current_title and (title != self.current_title):
                if not win_is_playing and (not artist or is_browser_junk_title(title, artist, app_id)):
                    if self.last_active_media_state:
                        return self.last_active_media_state

            now = time.time()
            now_mono = time.monotonic()
            calc_captured_at = cap_mono

            # 1. Song changed (or first startup)
            if title != self.current_title or artist != self.current_artist:
                was_tracking_prev = (self.current_title is not None)
                title_changed = (title != self.current_title)
                prev_raw_pos = self.last_raw_pos
                prev_upd_time = self.last_upd_time

                if title_changed:
                    self.prev_track_thumb_bytes = self.current_thumb_bytes
                    self.current_thumb_bytes = None
                    self._thumb_track_time = now
                    self._last_thumb_poll_time = now
                    self._thumb_refresh_count = 0

                self.current_title = title
                self.current_artist = artist
                self.is_playing = win_is_playing
                raw_thumb = await self._read_thumbnail_bytes(best.get("thumbnail_ref"))
                valid_thumb = self._accept_gsmtc_thumbnail(raw_thumb)
                if valid_thumb:
                    self.current_thumb_bytes = valid_thumb
                self.stale_upd_time = None

                # Guard ONLY against Chrome carrying over the PREVIOUS track's timeline onto a brand-new track.
                if was_tracking_prev and true_pos > 2.0:
                    stale_upd = (upd_time is not None and prev_upd_time is not None and upd_time == prev_upd_time)
                    near_prev_upd = (
                        upd_time is None
                        or prev_upd_time is None
                        or abs((upd_time - prev_upd_time).total_seconds()) < 3.0
                    )
                    stale_pos = (
                        near_prev_upd
                        and prev_raw_pos is not None
                        and abs(raw_pos - prev_raw_pos) < 1.5
                        and raw_pos > 2.5
                    )
                    if stale_upd or stale_pos:
                        true_pos = 0.0
                        calc_captured_at = time.monotonic()
                        self.stale_upd_time = upd_time

                self.last_raw_pos = raw_pos
                self.last_upd_time = upd_time
                self.last_win_pos = true_pos
                self.last_win_time = now
                calc_position = true_pos
            else:
                # 2. Same song: refresh thumbnail briefly after switch in case Chrome sent logo first
                thumb_ref = best.get("thumbnail_ref")
                if thumb_ref is not None:
                    track_age = now - self._thumb_track_time
                    if self.current_thumb_bytes is None:
                        if (now - self._last_thumb_poll_time) >= 0.6 and track_age <= 8.0:
                            self._last_thumb_poll_time = now
                            raw_thumb = await self._read_thumbnail_bytes(thumb_ref)
                            valid_thumb = self._accept_gsmtc_thumbnail(raw_thumb)
                            if valid_thumb:
                                self.current_thumb_bytes = valid_thumb
                    elif self._thumb_refresh_count == 0 and 1.5 <= track_age <= 6.0:
                        self._thumb_refresh_count = 1
                        self._last_thumb_poll_time = now
                        raw_thumb = await self._read_thumbnail_bytes(thumb_ref)
                        valid_thumb = self._accept_gsmtc_thumbnail(raw_thumb)
                        if valid_thumb and valid_thumb != self.current_thumb_bytes:
                            self.current_thumb_bytes = valid_thumb

                timeline_is_stale = (
                    self.stale_upd_time is not None
                    and upd_time == self.stale_upd_time
                    and raw_pos == self.last_raw_pos
                )
                if self.stale_upd_time is not None and not timeline_is_stale:
                    self.stale_upd_time = None

                if has_valid_upd and not timeline_is_stale:
                    self.last_raw_pos = raw_pos
                    self.last_upd_time = upd_time
                    self.last_win_pos = true_pos
                    self.last_win_time = now
                    calc_position = true_pos
                    calc_captured_at = cap_mono
                else:
                    if not timeline_is_stale and raw_pos != self.last_raw_pos:
                        self.last_raw_pos = raw_pos
                        self.last_win_pos = raw_pos
                        self.last_win_time = now
                        calc_position = raw_pos
                        calc_captured_at = cap_mono
                    elif win_is_playing and self.is_playing:
                        calc_position = self.last_win_pos + (now - self.last_win_time)
                        if duration and duration > 0:
                            calc_position = min(duration, calc_position)
                        calc_captured_at = now_mono
                    else:
                        calc_position = self.last_win_pos
                        calc_captured_at = now_mono

                # 3. Handle Play / Pause state change
                if win_is_playing != self.is_playing:
                    self.is_playing = win_is_playing
                    self.last_win_pos = calc_position
                    self.last_win_time = now

            state = MediaState(
                title=title,
                artist=artist,
                album=album,
                is_playing=win_is_playing,
                position=calc_position,
                duration=duration,
                thumbnail_bytes=self.current_thumb_bytes,
                playback_rate=best.get("playback_rate", 1.0),
                captured_at=calc_captured_at,
                raw_position=raw_pos,
                last_updated_time=upd_time,
                upd_age_at_capture=upd_age,
                has_valid_upd=has_valid_upd,
                source_event=source_event,
                app_id=app_id,
            )
            self.last_active_media_state = state
            return state
        except Exception:
            return None

    def _accept_gsmtc_thumbnail(self, raw_bytes: Optional[bytes]) -> Optional[bytes]:
        if not raw_bytes:
            return None
        if self.prev_track_thumb_bytes and raw_bytes == self.prev_track_thumb_bytes:
            return None
        if ThemeExtractor.is_browser_placeholder_icon(raw_bytes):
            return None
        return raw_bytes

    async def _read_thumbnail_bytes(self, thumb_ref) -> Optional[bytes]:
        if not thumb_ref:
            return None
        try:
            stream = await asyncio.wait_for(thumb_ref.open_read_async(), timeout=1.5)
            size = stream.size
            if size <= 0 or size > 10 * 1024 * 1024:
                return None
            reader = DataReader(stream)
            await asyncio.wait_for(reader.load_async(size), timeout=1.5)
            buf = bytearray(size)
            reader.read_bytes(buf)
            return bytes(buf)
        except Exception:
            return None

    def send_control(self, action: str, value=None) -> None:
        """Dispatches Windows GSMTC media control asynchronously off the GUI thread."""
        if not WINSDK_AVAILABLE:
            return
        t = threading.Thread(target=self._run_control_sync, args=(action, value), daemon=True)
        t.start()

    def _run_control_sync(self, action: str, value=None) -> None:
        try:
            asyncio.run(self._async_send_control(action, value))
        except Exception as e:
            print(f"[MediaControl Thread Error] {e}")

    async def _async_send_control(self, action: str, value=None) -> None:
        try:
            manager = await MediaManager.request_async()
            if not manager:
                return
            best = await self._get_best_session_data(manager)
            session = best["session"] if best else manager.get_current_session()
            if session:
                if action == "play_pause":
                    playback = session.get_playback_info()
                    if playback and playback.playback_status == PlaybackStatus.PLAYING:
                        await session.try_pause_async()
                    else:
                        await session.try_play_async()
                elif action == "seek_relative":
                    delta_sec = float(value or 0.0)
                    playback = session.get_playback_info()
                    is_playing = bool(playback and playback.playback_status == PlaybackStatus.PLAYING)
                    pb_rate = getattr(playback, "playback_rate", None) if playback else None
                    rate = float(pb_rate) if (pb_rate is not None and 0.2 <= float(pb_rate) <= 4.0) else 1.0
                    timeline = session.get_timeline_properties()
                    dur = timeline.end_time.total_seconds() if (timeline and timeline.end_time) else 0.0
                    _, _, curr_pos, _, _, _ = self._compute_gsmtc_position(timeline, is_playing, dur, playback_rate=rate)
                    target_sec = max(0.0, curr_pos + delta_sec)
                    if dur > 1.0:
                        target_sec = min(dur - 0.5, target_sec)
                    ticks = int(round(target_sec * 10_000_000))
                    ok = await session.try_change_playback_position_async(ticks)
                    if ok:
                        self.last_win_pos = target_sec
                        self.last_win_time = time.time()
                elif action == "seek_absolute":
                    target_sec = max(0.0, float(value or 0.0))
                    timeline = session.get_timeline_properties()
                    dur = timeline.end_time.total_seconds() if (timeline and timeline.end_time) else 0.0
                    if dur > 1.0:
                        target_sec = min(dur - 0.5, target_sec)
                    ticks = int(round(target_sec * 10_000_000))
                    ok = await session.try_change_playback_position_async(ticks)
                    if ok:
                        self.last_win_pos = target_sec
                        self.last_win_time = time.time()
                elif action == "next":
                    ok = await session.try_skip_next_async()
                    if not ok:
                        try:
                            ctypes.windll.user32.keybd_event(0xB0, 0, 0, 0)
                            ctypes.windll.user32.keybd_event(0xB0, 0, 2, 0)
                        except Exception:
                            pass
                elif action == "prev":
                    await session.try_skip_previous_async()
            self._signal_wakeup(f"control:{action}")
        except Exception as e:
            print(f"[MediaControl Error] {e}")
