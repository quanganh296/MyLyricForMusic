import hashlib
import json
import os
import re
import time
import unicodedata
from typing import Any, Dict, Optional


CACHE_SCHEMA_VERSION = 2
_VALID_YT_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{11}$")


def _norm_key_part(text: str) -> str:
    if not text:
        return ""
    s = str(text).replace("đ", "d").replace("Đ", "D")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"\s+", " ", s.lower()).strip()
    return s


def build_stable_cache_key(
    video_id: str = "",
    track: str = "",
    artist: str = "",
    duration: float = 0.0,
) -> str:
    """
    Builds a stable, deterministic cache key:
    - For YouTube videos with a known 11-char video_id: 'vid_<video_id>' (immune to title edits/translations).
    - Otherwise: 'trk_<md5(norm_track|norm_artist|dur_bucket_5s)>' instead of raw YouTube title.
    """
    vid = (video_id or "").strip()
    if vid and _VALID_YT_ID_RE.fullmatch(vid):
        return f"vid_{vid}"

    nt = _norm_key_part(track)
    na = _norm_key_part(artist)
    dur_val = float(duration or 0.0)
    # 5-second duration bucket keeps minor GSMTC rounding stable while separating Studio vs MV/Remix
    dur_bucket = int(round(dur_val / 5.0)) * 5 if dur_val > 20.0 else 0
    raw = f"{nt}|{na}|{dur_bucket}"
    return "trk_" + hashlib.md5(raw.encode("utf-8")).hexdigest()


class LyricsCache:
    """
    Backward-compatible lyrics cache supporting:
    - v2 stable keys: YouTube video_id ('vid_<id>') or normalized track + artist + duration bucket ('trk_<md5>')
    - Pinned user-selected entries ('pinned': True) that are never overwritten by automatic lookups
    - Seamless read fallback for legacy v1 MD5(raw_title - artist) cache files
    """

    def __init__(self, cache_dir: str):
        self.cache_dir = cache_dir
        if not os.path.exists(self.cache_dir):
            os.makedirs(self.cache_dir, exist_ok=True)

    def _get_legacy_key(self, title: str, artist: str) -> str:
        raw = f"{(title or '').strip().lower()} - {(artist or '').strip().lower()}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    # Keep _get_key alias for backward compatibility with any external caller
    _get_key = _get_legacy_key

    def _read_key(self, key: str) -> Optional[Dict[str, Any]]:
        if not key:
            return None
        file_path = os.path.join(self.cache_dir, f"{key}.json")
        if os.path.exists(file_path):
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except Exception as e:
                print(f"[Cache Error] Failed to read cache key {key}: {e}")
        return None

    def _write_key(self, key: str, data: Dict[str, Any]) -> bool:
        if not key or not isinstance(data, dict):
            return False
        file_path = os.path.join(self.cache_dir, f"{key}.json")
        try:
            payload = dict(data)
            payload.setdefault("cache_version", CACHE_SCHEMA_VERSION)
            payload["cached_at"] = int(time.time())
            with open(file_path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            print(f"[Cache Error] Failed to write cache key {key}: {e}")
            return False

    def get_stable(
        self,
        video_id: str = "",
        track: str = "",
        artist: str = "",
        duration: float = 0.0,
        legacy_title: str = "",
        legacy_artist: str = "",
    ) -> Optional[Dict[str, Any]]:
        """
        Looks up cache in strict priority order:
        1. YouTube video_id stable key ('vid_<id>')
        2. Normalized track + artist + duration bucket key ('trk_<hash>')
        3. Normalized track + artist without duration (if duration wasn't known at save time)
        4. Legacy v1 raw title+artist key (backward compatibility with existing cache/ directory)
        """
        vid = (video_id or "").strip()
        if vid and _VALID_YT_ID_RE.fullmatch(vid):
            hit = self._read_key(f"vid_{vid}")
            if hit:
                return hit

        if track:
            if duration and duration > 20.0:
                hit = self._read_key(build_stable_cache_key(track=track, artist=artist, duration=duration))
                if hit:
                    return hit
            hit_nodur = self._read_key(build_stable_cache_key(track=track, artist=artist, duration=0.0))
            if hit_nodur:
                # Only use duration-agnostic hit if pinned or duration matches closely
                hit_dur = float(hit_nodur.get("track_duration") or hit_nodur.get("source_duration") or 0.0)
                if hit_nodur.get("pinned") or duration <= 20.0 or hit_dur <= 20.0 or abs(hit_dur - duration) <= 8.0:
                    return hit_nodur

        if legacy_title:
            hit_legacy = self._read_key(self._get_legacy_key(legacy_title, legacy_artist))
            if hit_legacy:
                return hit_legacy

        return None

    def set_stable(
        self,
        data: Dict[str, Any],
        video_id: str = "",
        track: str = "",
        artist: str = "",
        duration: float = 0.0,
        pinned: bool = False,
    ) -> None:
        """
        Writes lyric data under stable keys (video_id AND track+artist+duration).
        Never overwrites an existing pinned entry with an unpinned automatic lookup!
        """
        if not isinstance(data, dict):
            return
        payload = dict(data)
        payload["cache_version"] = CACHE_SCHEMA_VERSION
        if pinned:
            payload["pinned"] = True

        keys = []
        vid = (video_id or payload.get("video_id") or "").strip()
        if vid and _VALID_YT_ID_RE.fullmatch(vid):
            keys.append(f"vid_{vid}")
        if track:
            keys.append(build_stable_cache_key(track=track, artist=artist, duration=duration))

        for k in keys:
            if not pinned:
                existing = self._read_key(k)
                if existing and existing.get("pinned"):
                    continue
            self._write_key(k, payload)

    def pin(
        self,
        data: Dict[str, Any],
        video_id: str = "",
        track: str = "",
        artist: str = "",
        duration: float = 0.0,
        legacy_title: str = "",
        legacy_artist: str = "",
    ) -> Dict[str, Any]:
        """Pins a user-selected lyric result permanently under all relevant stable keys."""
        payload = dict(data)
        payload["pinned"] = True
        payload["cache_version"] = CACHE_SCHEMA_VERSION
        self.set_stable(payload, video_id=video_id, track=track, artist=artist, duration=duration, pinned=True)
        if legacy_title:
            self._write_key(self._get_legacy_key(legacy_title, legacy_artist), payload)
        return payload

    # Legacy methods preserved for full backward compatibility
    def get(self, title: str, artist: str) -> Optional[Dict[str, Any]]:
        return self._read_key(self._get_legacy_key(title, artist))

    def set(self, title: str, artist: str, data: Dict[str, Any]) -> None:
        key = self._get_legacy_key(title, artist)
        if not data.get("pinned"):
            existing = self._read_key(key)
            if existing and existing.get("pinned"):
                return
        self._write_key(key, data)
