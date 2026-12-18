import json
import os
import re
import time
import urllib.parse
import requests
from modules.qt_compat import QThread, Signal


_PLAYLIST_ID_PARAM_RE = re.compile(r'(?:[?&]|^)list=([a-zA-Z0-9_-]{10,64})')
_BARE_PLAYLIST_ID_RE = re.compile(r'^(?:PL|OLAK5uy_|RD|UU|LL|FL|WL)[a-zA-Z0-9_-]{8,60}$')


def extract_youtube_playlist_id(url_or_text: str) -> str:
    """
    Extracts a YouTube playlist ID from any playlist URL:
    - https://www.youtube.com/playlist?list=PL...
    - https://music.youtube.com/playlist?list=OLAK5uy_...
    - https://www.youtube.com/watch?v=...&list=PL...
    - https://youtu.be/...?...&list=PL...
    - or a raw playlist ID starting with PL/OLAK5uy_/RD/UU/LL.
    """
    if not url_or_text:
        return ""
    text = str(url_or_text).strip()
    if not text:
        return ""
    m = _PLAYLIST_ID_PARAM_RE.search(text)
    if m:
        return m.group(1)
    if "://" in text:
        try:
            parsed = urllib.parse.urlparse(text)
            qs = urllib.parse.parse_qs(parsed.query)
            vals = qs.get("list")
            if vals and vals[0] and len(vals[0]) >= 10:
                return vals[0]
        except Exception:
            pass
    if _BARE_PLAYLIST_ID_RE.fullmatch(text):
        return text
    return ""


def _pick_thumbnail_url(entry: dict, vid: str) -> str:
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t in reversed(thumbs):
            u = t.get("url") if isinstance(t, dict) else None
            if u and str(u).startswith("http"):
                return str(u)
    if vid:
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return ""


def fetch_youtube_playlist(url_or_id: str, max_items: int = 200) -> dict:
    """
    Fetches playlist metadata & track list rapidly via yt-dlp extract_flat (~1-2s).
    Returns dict: {id, title, author, url, updated_at, tracks: [{video_id, title, artist, duration, thumbnail}]}
    Raises ValueError on invalid/empty/private playlists.
    """
    pl_id = extract_youtube_playlist_id(url_or_id)
    if not pl_id:
        raise ValueError("Link không chứa mã Playlist YouTube hợp lệ (tham số ?list=...).")

    pl_url = f"https://www.youtube.com/playlist?list={pl_id}"
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "ignoreerrors": True,
        "playlistend": max(1, int(max_items or 200)),
        "socket_timeout": 12,
        "http_headers": {"Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.5"},
        "extractor_args": {"youtube": {"lang": ["vi"]}},
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(pl_url, download=False)

    if not info or not isinstance(info, dict):
        raise ValueError("Không thể tải dữ liệu Playlist từ YouTube. Hãy kiểm tra link công khai / không đặt riêng tư.")

    entries = info.get("entries") or []
    tracks = []
    seen_vids = set()
    skip_titles = {"[deleted video]", "[private video]", "deleted video", "private video"}

    for e in entries:
        if not isinstance(e, dict):
            continue
        vid = str(e.get("id") or "").strip()
        if not vid or len(vid) != 11 or vid in seen_vids:
            continue
        t_title = str(e.get("title") or "").strip()
        if not t_title or t_title.lower() in skip_titles:
            continue
        t_artist = str(e.get("channel") or e.get("uploader") or e.get("artist") or "").strip()
        try:
            t_dur = float(e.get("duration") or 0.0)
        except Exception:
            t_dur = 0.0
        seen_vids.add(vid)
        tracks.append({
            "video_id": vid,
            "title": t_title,
            "artist": t_artist,
            "duration": round(t_dur, 1) if t_dur > 0 else 0.0,
            "thumbnail": _pick_thumbnail_url(e, vid),
        })

    if not tracks:
        raise ValueError("Playlist trống hoặc đang ở chế độ riêng tư (Private) nên không đọc được danh sách bài hát.")

    pl_title = str(info.get("title") or f"YouTube Playlist ({pl_id[:10]})").strip()
    pl_author = str(info.get("uploader") or info.get("channel") or "YouTube").strip()
    return {
        "id": pl_id,
        "title": pl_title,
        "author": pl_author,
        "url": pl_url,
        "updated_at": int(time.time()),
        "tracks": tracks,
    }


def resolve_youtube_media_streams(video_id: str, want_video: bool = True) -> dict:
    """
    Resolves playable Qt6 QMediaPlayer HLS/direct stream URLs in ONE yt-dlp call.
    Prefers YouTube HLS m3u8 streams (audio itag 234/233 AAC, video itag 231/230/229 H.264)
    which play directly in Qt6 FFmpeg QMediaPlayer with zero 403 Forbidden and zero JS runtime!
    """
    if not video_id or len(video_id) != 11:
        return {}
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 10,
        "http_headers": {"Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.5"},
        "extractor_args": {"youtube": {"lang": ["vi"]}},
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
    if not info or not isinstance(info, dict):
        return {}

    # Always prefer YouTube oEmbed's untranslated original title when available
    orig_title = str(info.get("title") or "").strip()
    orig_artist = str(info.get("channel") or info.get("uploader") or "").strip()
    try:
        oe = requests.get(
            f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=2.5,
        )
        if oe.status_code == 200:
            od = oe.json()
            if od.get("title"):
                orig_title = str(od["title"]).strip()
            if od.get("author_name") and not orig_artist:
                orig_artist = str(od["author_name"]).strip()
    except Exception:
        pass

    fmts = [f for f in (info.get("formats") or []) if isinstance(f, dict) and f.get("url")]

    def _by_id(fid: str):
        for f in fmts:
            if str(f.get("format_id") or "") == fid:
                return f.get("url")
        return None

    # 1. Pick audio stream: HLS m3u8 AAC (234 high / 233 low) -> any m3u8 audio -> muxed -> direct m4a/bestaudio
    audio_url = _by_id("234") or _by_id("233")
    if not audio_url:
        m3u8_audio = [
            f for f in fmts
            if "m3u8" in str(f.get("protocol") or "")
            and str(f.get("vcodec") or "none") == "none"
        ]
        if m3u8_audio:
            m3u8_audio.sort(key=lambda x: float(x.get("abr") or x.get("tbr") or 0), reverse=True)
            audio_url = m3u8_audio[0].get("url")
    if not audio_url:
        # Fallback: muxed m3u8 or mp4 (e.g. 94, 93, 18) or direct 140
        for fid in ("94", "93", "92", "18", "140", "139", "251"):
            audio_url = _by_id(fid)
            if audio_url:
                break
    if not audio_url:
        any_aud = [f for f in fmts if str(f.get("acodec") or "none") != "none"]
        if any_aud:
            audio_url = any_aud[-1].get("url")

    # 2. Pick video stream (if needed): HLS H.264 (231 480p -> 230 360p -> 232 720p -> 229 240p) -> any m3u8 avc1 -> mp4
    video_url = None
    if want_video:
        for fid in ("231", "230", "232", "229", "269"):
            video_url = _by_id(fid)
            if video_url:
                break
        if not video_url:
            m3u8_vids = [
                f for f in fmts
                if "m3u8" in str(f.get("protocol") or "")
                and str(f.get("vcodec") or "").startswith("avc1")
                and int(f.get("height") or 0) <= 720
            ]
            if m3u8_vids:
                m3u8_vids.sort(key=lambda x: int(x.get("height") or 0), reverse=True)
                video_url = m3u8_vids[0].get("url")
        if not video_url:
            for fid in ("135", "134", "18", "133"):
                video_url = _by_id(fid)
                if video_url:
                    break

    try:
        dur = float(info.get("duration") or 0.0)
    except Exception:
        dur = 0.0

    return {
        "video_id": video_id,
        "title": orig_title,
        "artist": orig_artist,
        "track": str(info.get("track") or "").strip(),
        "track_artist": str(info.get("artist") or info.get("creator") or "").strip(),
        "album": str(info.get("album") or "").strip(),
        "duration": round(dur, 1) if dur > 0 else 0.0,
        "audio_url": audio_url or "",
        "video_url": video_url or "",
    }


def fetch_youtube_thumbnail_bytes(video_id: str) -> bytes:
    if not video_id:
        return b""
    for quality in ("maxresdefault.jpg", "hqdefault.jpg", "mqdefault.jpg"):
        try:
            r = requests.get(f"https://i.ytimg.com/vi/{video_id}/{quality}", timeout=5)
            if r.status_code == 200 and len(r.content) > 2000:
                return r.content
        except Exception:
            continue
    return b""


class PlaylistStore:
    """Persists saved YouTube playlists in playlists.json alongside LyricNow.exe."""

    def __init__(self, file_path: str):
        self.file_path = file_path
        self._playlists = []
        self.load()

    def load(self):
        self._playlists = []
        if not self.file_path or not os.path.exists(self.file_path):
            return
        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict) and isinstance(raw.get("playlists"), list):
                self._playlists = [p for p in raw["playlists"] if isinstance(p, dict) and p.get("id")]
            elif isinstance(raw, list):
                self._playlists = [p for p in raw if isinstance(p, dict) and p.get("id")]
        except Exception as e:
            print(f"[PlaylistStore Load Error] {e}")
            self._playlists = []

    def save(self):
        if not self.file_path:
            return
        try:
            parent = os.path.dirname(self.file_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp_path = self.file_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump({"playlists": self._playlists}, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.file_path)
        except Exception as e:
            print(f"[PlaylistStore Save Error] {e}")

    def get_all(self) -> list:
        return list(self._playlists)

    def get_by_id(self, playlist_id: str):
        for p in self._playlists:
            if p.get("id") == playlist_id:
                return p
        return None

    def upsert(self, playlist: dict):
        if not playlist or not playlist.get("id"):
            return
        pid = playlist["id"]
        for i, p in enumerate(self._playlists):
            if p.get("id") == pid:
                self._playlists[i] = playlist
                self.save()
                return
        self._playlists.insert(0, playlist)
        self.save()

    def delete(self, playlist_id: str) -> bool:
        before = len(self._playlists)
        self._playlists = [p for p in self._playlists if p.get("id") != playlist_id]
        if len(self._playlists) != before:
            self.save()
            return True
        return False


class PlaylistImportWorker(QThread):
    """Non-blocking background worker to fetch/refresh a YouTube playlist from its URL."""
    imported = Signal(int, object, str)  # req_id, playlist_dict_or_none, error_message

    def __init__(self, req_id: int, url_or_id: str, max_items: int = 200):
        super().__init__()
        self.req_id = req_id
        self.url_or_id = url_or_id
        self.max_items = max_items
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        try:
            pl = fetch_youtube_playlist(self.url_or_id, max_items=self.max_items)
            if not self._cancelled:
                self.imported.emit(self.req_id, pl, "")
        except Exception as e:
            if not self._cancelled:
                self.imported.emit(self.req_id, None, str(e))


class PlaylistStreamWorker(QThread):
    """Non-blocking worker resolving audio+video HLS streams, HD artwork & MV intro offset for a playlist track."""
    artwork_ready = Signal(int, str, bytes)       # req_id, video_id, thumb_bytes
    intro_offset_ready = Signal(int, str, float)  # req_id, video_id, intro_sec
    streams_ready = Signal(int, dict)             # req_id, stream_info
    failed = Signal(int, str)                     # req_id, error_msg

    def __init__(self, req_id: int, video_id: str, want_video: bool = True):
        super().__init__()
        self.req_id = req_id
        self.video_id = video_id
        self.want_video = want_video
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        try:
            thumb = fetch_youtube_thumbnail_bytes(self.video_id)
            if self._cancelled:
                return
            if thumb:
                self.artwork_ready.emit(self.req_id, self.video_id, thumb)

            try:
                from modules.lyrics_provider import fetch_youtube_intro_offset
                intro_sec = fetch_youtube_intro_offset(self.video_id, timeout=2.5)
                if intro_sec >= 3.0 and not self._cancelled:
                    self.intro_offset_ready.emit(self.req_id, self.video_id, float(intro_sec))
            except Exception:
                pass
            if self._cancelled:
                return

            info = resolve_youtube_media_streams(self.video_id, want_video=self.want_video)
            if self._cancelled:
                return
            if info and info.get("audio_url"):
                info["thumb_bytes"] = thumb
                self.streams_ready.emit(self.req_id, info)
            else:
                self.failed.emit(self.req_id, "Không lấy được luồng phát âm thanh cho video này.")
        except Exception as e:
            if not self._cancelled:
                self.failed.emit(self.req_id, str(e))
