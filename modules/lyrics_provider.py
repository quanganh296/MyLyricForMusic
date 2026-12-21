from dataclasses import dataclass, field
import json
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import unicodedata
import urllib.parse
import requests

try:
    from rapidfuzz import fuzz as _rf_fuzz
except Exception:
    _rf_fuzz = None

try:
    from difflib import SequenceMatcher as _SequenceMatcher
except Exception:
    _SequenceMatcher = None


CONFIDENCE_THRESHOLD = 0.52

_CJK_SCRIPT_RE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]')
_CJK_RUN_RE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+')
_LRC_OFFSET_TAG_RE = re.compile(r'^\[offset\s*:\s*([+-]?\d+)\s*\]$', re.IGNORECASE)
_LRC_CREDIT_LINE_RE = re.compile(
    "(?i)^\\s*(?:"
    "(?:bài\\s*hát|ca\\s*sĩ|sáng\\s*tác|thể\\s*hiện|nhạc\\s*sĩ|hòa\\s*âm|phối\\s*khí|lời\\s*bài\\s*hát|"
    "title|artist|album|composer|lyricist|arranger|producer|performed\\s*by|written\\s*by|produced\\s*by|"
    "by|singer|vocal|lyrics\\s*by|music\\s*by)\\s*[:：\\-]|"
    "(?:作词|作詞|作曲|编曲|編曲|演唱|制作人|製作人|混音|监制|監製|词|詞|曲|歌|原唱|翻唱)\\s*[:：]|"
    "[\u266a\u266b\U0001f3b5\U0001f3b6\\*\\-~=_•·\\.]+$"
    ")"
)
_INTRO_OFFSET_CACHE: Dict[str, float] = {}

_OPENCC_T2S = None
_OPENCC_INIT_DONE = False


def _get_opencc_t2s():
    global _OPENCC_T2S, _OPENCC_INIT_DONE
    if not _OPENCC_INIT_DONE:
        _OPENCC_INIT_DONE = True
        try:
            from opencc import OpenCC
            _OPENCC_T2S = OpenCC("t2s")
        except Exception:
            _OPENCC_T2S = None
    return _OPENCC_T2S


def _convert_t2s(text: str) -> str:
    if not text or not _CJK_SCRIPT_RE.search(text):
        return text or ""
    cc = _get_opencc_t2s()
    if cc is None:
        return text
    try:
        return cc.convert(text)
    except Exception:
        return text


def _strip_latin_diacritics(text: str) -> str:
    """Strips Vietnamese/Latin diacritics (đ->d) while preserving Japanese Kana dakuten & Korean Hangul intact."""
    if not text:
        return ""
    out: List[str] = []
    for ch in text:
        if ch == "đ":
            out.append("d")
        elif ch == "Đ":
            out.append("D")
        elif ("\u00c0" <= ch <= "\u024f") or ("\u1e00" <= ch <= "\u1eff"):
            decomp = unicodedata.normalize("NFKD", ch)
            out.extend(c for c in decomp if not unicodedata.combining(c))
        else:
            out.append(ch)
    return "".join(out)


def normalize_unicode_text(text: str) -> str:
    """
    Normalizes multilingual text for fuzzy comparison:
    - OpenCC Traditional -> Simplified Chinese (t2s)
    - NFKC width normalization (preserving Kana/Hangul)
    - Latin/Vietnamese diacritic stripping (đ->d)
    - Lowercasing and punctuation collapsing
    """
    if not text:
        return ""
    s = _convert_t2s(str(text))
    s = unicodedata.normalize("NFKC", s)
    s = _strip_latin_diacritics(s).lower()
    s = re.sub(
        r"[^a-z0-9\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f\u0400-\u04ff]+",
        " ",
        s,
    )
    return re.sub(r"\s+", " ", s).strip()


def _pure_python_similarity(na: str, nb: str) -> float:
    """Zero-dependency fallback similarity (0..100) using character-bigram Dice + token overlap."""
    if not na or not nb:
        return 0.0
    if na == nb:
        return 100.0
    if len(na) == 1 or len(nb) == 1:
        return 100.0 if (na in nb or nb in na) else 0.0

    bg_a = [na[i:i + 2] for i in range(len(na) - 1)]
    bg_b = [nb[i:i + 2] for i in range(len(nb) - 1)]
    counts_b: Dict[str, int] = {}
    for g in bg_b:
        counts_b[g] = counts_b.get(g, 0) + 1
    inter = 0
    for g in bg_a:
        c = counts_b.get(g, 0)
        if c > 0:
            inter += 1
            counts_b[g] = c - 1
    dice = (2.0 * inter / max(1, len(bg_a) + len(bg_b))) * 100.0

    ta = set(na.split())
    tb = set(nb.split())
    if ta and tb:
        tok_sim = (len(ta & tb) / max(1, min(len(ta), len(tb)))) * 100.0
        return round(0.60 * dice + 0.40 * tok_sim, 2)
    return round(dice, 2)


def fuzzy_text_similarity(a: str, b: str) -> float:
    """Computes Unicode-normalized fuzzy similarity (0..100) using rapidfuzz with safe stdlib/pure fallbacks."""
    na = normalize_unicode_text(a)
    nb = normalize_unicode_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 100.0
    if _rf_fuzz is not None:
        r_full = float(_rf_fuzz.ratio(na, nb))
        r_tset = float(_rf_fuzz.token_set_ratio(na, nb))
        return round(0.55 * r_full + 0.45 * r_tset, 2)
    if _SequenceMatcher is not None:
        return round(_SequenceMatcher(None, na, nb).ratio() * 100.0, 2)
    return _pure_python_similarity(na, nb)


_LABEL_CHANNEL_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:music|records|record|entertainment|ent\.?|media|channel|tv|studios?|productions?|"
    r"network|labels?|publishing|distribution|sound|audio|vpop|kpop|jpop|cpop|vietsub|engsub|"
    r"lyrics?|karaoke|playlist|radio|hub|vevo|1thek|lantis|smtown|pops|grammy|warner|universal|"
    r"sony|monstercat|spinnin|ncs|nocopyrightsounds|hybe|mnet|kbs|sbs|mbc|colors)\b"
    r"|nhạc|giải\s*trí|âm\s*nhạc|公式チャンネル|チャンネル"
    r")"
)
_MV_INDICATOR_RE = re.compile(
    r"(?i)(?:\bofficial\s*(?:music\s*)?video\b|\bofficial\s*mv\b|\bm/v\b|\bmv\b|\bpv\b|"
    r"ミュージックビデオ|公式mv|뮤직비디오|官方mv)"
)
_PURE_NOISE_PHRASE_RE = re.compile(
    r"(?i)(?:\bofficial\s+music\s+video\b|\bofficial\s+lyrics?\s+video\b|\bofficial\s+video\b|"
    r"\bofficial\s+mv\b|\bofficial\s+audio\b|\bofficial\s+visualizer\b|\bmusic\s+video\b|"
    r"\blyrics?\s+video\b|\bvideo\s+lyrics?\b|\bperformance\s+video\b|\bvisualizer\b|"
    r"\bfull\s+audio\b|\bfull\s+track\b|\bfull\s+ver\.?\b|\bshort\s+ver\.?\b|\btv\s+size\b|"
    r"\bmv\s+official\b|\bmv\s+hd\b|\bmv\s+lyric\b|\bm/v\b|\bmv\b|\b4k\b|\b8k\b|\bhd\b|"
    r"\bofficial\b|\baudio\b|\blyrics?\b|\bvietsub\b|\bengsub\b|\bkar(?:aoke)?\b|\bost\b|"
    r"\bremastered\b|\bexplicit\b|\bclean\b|\bteaser\b|\bprod\.?\s*by\b.*$|"
    r"ミュージックビデオ|公式mv|公式|歌詞付き|中日歌詞|中日字幕|中文字幕|動態歌詞|动态歌词|"
    r"官方完整版|官方mv|官方版|完整版|高音質|高画質|纯享版|中字|歌詞|歌词|"
    r"뮤직비디오|한글가사|뮤비|가사|자막)"
)
_FEAT_SPLIT_RE = re.compile(
    r"(?i)\s+(?:ft\.?|feat\.?|featuring|with)\s+|\s*[,;&、·・]\s*|\s+[xX×]\s+"
)
_HAS_FEAT_MARKER_RE = re.compile(
    r"(?i)(?:\b(?:ft\.?|feat\.?|featuring)\b|,|\s+[xX×&]\s+|、)"
)
_INLINE_FEAT_EXTRACT_RE = re.compile(r"(?i)\s*\b(?:ft\.?|feat\.?|featuring)\s+(.+)$")
_VERSION_PATTERNS_TOP = (
    ("solo", re.compile(r"(?i)\bsolo(?:\s+ver(?:sion)?)?\b")),
    ("acoustic", re.compile(r"(?i)\bacoustic\b")),
    ("piano", re.compile(r"(?i)\bpiano(?:\s+ver(?:sion)?)?\b")),
    ("live", re.compile(r"(?i)\blive\b")),
    ("lofi", re.compile(r"(?i)\blo-?fi\b")),
    ("remix", re.compile(
        r"(?i)(?:\b(?:remix|rmx|bootleg|cukak|orinn|vinahouse|edm|house|mashup|drill|nonstop|"
        r"bass\s*boost(?:ed)?|dj\s+mix|club\s*mix|deep\s*house|future\s*house|trap\s*remix|"
        r"tiktok\s*remix|mew\s*amazing)\b|nhạc\s*remix|bản\s*remix|nhạc\s*sàn|bản\s*phối)"
    )),
    ("cover", re.compile(r"(?i)\bcover\b")),
    ("demo", re.compile(r"(?i)\bdemo\b")),
    ("speed", re.compile(
        r"(?i)(?:\b(?:speed\s*up|sped\s*up|nightcore|fast\s*ver(?:sion)?|slowed|daycore|reverb)\b|"
        r"tăng\s*tốc|làm\s*chậm|\b(?:0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b)"
    )),
    ("unplugged", re.compile(r"(?i)\bunplugged\b")),
)
_SPEED_UP_RE = re.compile(r"(?i)(?:\b(?:speed\s*up|sped\s*up|nightcore|fast\s*ver(?:sion)?)\b|tăng\s*tốc)")
_SLOWED_RE = re.compile(r"(?i)(?:\b(?:slowed|daycore)\b|làm\s*chậm)")
_REMIX_HINT_RE = re.compile(
    r"(?i)(?:\b(?:remix|rmx|bootleg|cukak|orinn|vinahouse|edm|house|mashup|nonstop|"
    r"bass\s*boost(?:ed)?|dj\b|club\s*mix|tiktok\s*remix|mew\s*amazing)\b|nhạc\s*remix|bản\s*remix|nhạc\s*sàn|bản\s*phối)"
)
_EXPLICIT_SPEED_X_RE = re.compile(r"(?i)\b(0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b")
_EXPLICIT_SPEED_PCT_RE = re.compile(r"(?i)(?:speed|tempo|nhanh|chậm|slow)\s*[:=]?\s*(\d{2,3})\s*%")
_REMIX_STRIP_PHRASE_RE = re.compile(
    r"(?i)(?:"
    r"\b(?:[a-z0-9\u00c0-\u024f\u1e00-\u1eff]{2,18}\s+)?(?:remix|rmx|bootleg|mashup)\b(?:\s+\d{4})?|"
    r"\b(?:cukak|orinn|vinahouse|nonstop|nightcore|daycore|speed\s*up|sped\s*up|"
    r"slowed(?:\s*(?:\+|&|and)\s*reverb)?|bass\s*boost(?:ed)?|tiktok\s*remix|fast\s*ver(?:sion)?|"
    r"club\s*mix|deep\s*house|future\s*house|edm\s*mix)\b(?:\s+\d{4})?|"
    r"\b(?:0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b|"
    r"\bdj\s+[a-z0-9\u00c0-\u024f\u1e00-\u1eff]{2,20}(?:\s+[a-z0-9\u00c0-\u024f\u1e00-\u1eff]{2,20})?\b|"
    r"nhạc\s*remix|bản\s*remix|nhạc\s*sàn|tăng\s*tốc|làm\s*chậm"
    r")"
)
_REMIX_PRODUCER_RE = re.compile(
    r"(?i)\b(?:([a-z0-9\u00c0-\u024f\u1e00-\u1eff]{2,18})\s+(?:remix|rmx|bootleg)|"
    r"(dj\s+[a-z0-9\u00c0-\u024f\u1e00-\u1eff]{2,18})|(cukak|orinn|vinahouse|mew\s*amazing))\b"
)


def classify_track_version(
    raw_title: str,
    raw_artist: str = "",
    ytdlp_meta: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Optional[float], str]:
    """
    Classifies a playing track as 'original', 'remix', 'speed_up', or 'slowed'
    from title, channel/artist, and optional yt-dlp metadata.
    Returns (version_kind, explicit_tempo_scale_or_None, remix_producer_name).
    """
    t = (raw_title or "").strip()
    a = (raw_artist or "").strip()
    combined = f"{t} {a}".strip()
    if isinstance(ytdlp_meta, dict):
        yt_t = str(ytdlp_meta.get("track") or "").strip()
        if yt_t and yt_t.lower() not in combined.lower():
            combined = f"{combined} {yt_t}"

    explicit_scale: Optional[float] = None
    m_x = _EXPLICIT_SPEED_X_RE.search(t)
    if m_x:
        try:
            val = float(m_x.group(1))
            if 0.65 <= val <= 1.50 and abs(val - 1.0) >= 0.03:
                explicit_scale = round(val, 3)
        except Exception:
            pass
    if explicit_scale is None:
        m_pct = _EXPLICIT_SPEED_PCT_RE.search(t)
        if m_pct:
            try:
                val = float(m_pct.group(1)) / 100.0
                if 0.65 <= val <= 1.50 and abs(val - 1.0) >= 0.03:
                    explicit_scale = round(val, 3)
            except Exception:
                pass

    producer = ""
    m_prod = _REMIX_PRODUCER_RE.search(t)
    if m_prod:
        producer = next((g.strip() for g in m_prod.groups() if g and g.strip()), "")

    # Order: explicit speed_up / slowed in title take priority over channel-only remix hints
    title_has_remix = bool(_REMIX_HINT_RE.search(t))
    channel_has_remix = (
        bool(re.search(r"(?i)\b(?:remix|vinahouse|cukak|orinn|nonstop)\b", a))
        and not bool(re.search(r"(?i)(?:bản\s*gốc|original\s*ver)", t))
    )
    has_speed_up = bool(_SPEED_UP_RE.search(t)) or (explicit_scale is not None and explicit_scale >= 1.03)
    has_slowed = bool(_SLOWED_RE.search(t)) or (explicit_scale is not None and explicit_scale <= 0.97)

    if has_speed_up and not title_has_remix:
        return "speed_up", explicit_scale, producer
    if has_slowed and not title_has_remix:
        return "slowed", explicit_scale, producer
    if title_has_remix or channel_has_remix:
        return "remix", explicit_scale, producer
    return "original", None, ""


@dataclass
class ParsedTrack:
    title: str
    artists: List[str] = field(default_factory=list)
    album: str = ""
    label: str = ""
    version_tags: Set[str] = field(default_factory=set)
    is_mv: bool = False
    from_structured_meta: bool = False
    version_kind: str = "original"  # "original" | "remix" | "speed_up" | "slowed"
    explicit_tempo_scale: Optional[float] = None
    remix_producer: str = ""

    @property
    def primary_artist(self) -> str:
        return self.artists[0] if self.artists else ""

    @property
    def artist_display(self) -> str:
        return ", ".join(self.artists)

    @property
    def is_tempo_variant(self) -> bool:
        return self.version_kind in ("remix", "speed_up", "slowed")


def is_record_label_or_channel(name: str) -> bool:
    """Returns True if a segment/channel name is a record label, publisher, or aggregator rather than a singer."""
    s = (name or "").strip()
    if not s:
        return True
    # 'Artist - Topic' is YouTube's auto-generated artist channel (NOT a record label)
    if re.search(r"(?i)\s*-\s*topic$", s):
        base = re.sub(r"(?i)\s*-\s*topic$", "", s).strip()
        return is_record_label_or_channel(base) if base else True
    return bool(_LABEL_CHANNEL_RE.search(s))


def split_artist_names(segment: str) -> List[str]:
    """Splits a credit segment like 'Nicole Nguyễn ft Tommy Tèo, Billy100' into clean individual artists."""
    if not segment:
        return []
    s = re.sub(r"(?i)\b(?:prod\.?\s*by|produced\s+by)\b.*$", "", segment).strip()
    parts = _FEAT_SPLIT_RE.split(s)
    out: List[str] = []
    seen: Set[str] = set()
    for p in parts:
        cleaned = re.sub(r"^[\-\|\:\(\[\s]+|[\-\|\:\)\]\s]+$", "", (p or "")).strip()
        cleaned = re.sub(r"(?i)\s*\bofficial\b\s*$", "", cleaned).strip()
        if not cleaned:
            continue
        if is_record_label_or_channel(cleaned):
            continue
        key = normalize_unicode_text(cleaned)
        if key and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out


def _clean_channel_artist(raw_artist: str) -> Tuple[str, str]:
    """
    Separates a real artist channel name from a record label/aggregator channel.
    Returns (artist_name, label_name).
    """
    raw = (raw_artist or "").strip()
    if not raw:
        return "", ""
    if re.search(r"(?i)\s*-\s*topic$", raw):
        base = re.sub(r"(?i)\s*-\s*topic$", "", raw).strip()
        return (base, "") if (base and not is_record_label_or_channel(base)) else ("", raw)
    if is_record_label_or_channel(raw):
        return "", raw
    stripped = re.sub(r"(?i)\s*\bofficial\b\s*$", "", raw).strip()
    return (stripped or raw), ""


def _is_pure_noise_segment(seg: str) -> bool:
    if not seg:
        return True
    rem = _PURE_NOISE_PHRASE_RE.sub(" ", seg)
    rem = _REMIX_STRIP_PHRASE_RE.sub(" ", rem)
    rem = re.sub(r"(?i)(?:[\|\-–—\(\[]\s*)?\b(?:ep|album|mixtape|mini\s*album|playlist|tracklist)\b.*$", "", rem)
    rem = re.sub(r"[\W_]+", "", rem)
    return len(rem) == 0


def _strip_noise_from_segment(seg: str) -> str:
    s = (seg or "").strip()
    if not s:
        return ""
    s = re.sub(r"[\(\[\{（［]([^)\]\}）］]*)[\)\]\}）］]", lambda m: " " if _is_pure_noise_segment(m.group(1)) else m.group(0), s)
    s = re.sub(r"【([^】]*)】", lambda m: " " if _is_pure_noise_segment(m.group(1)) else f" {m.group(1).strip()} ", s)
    s = _PURE_NOISE_PHRASE_RE.sub(" ", s)
    s = _REMIX_STRIP_PHRASE_RE.sub(" ", s)
    s = re.sub(r"(?i)(?:[\|\-–—\(\[]\s*)?\b(?:ep|album|mixtape|mini\s*album|playlist|tracklist)\b.*$", "", s)
    s = re.sub(r"[\"'“”„‟‘’＂＇]", "", s)
    s = re.sub(r"^\s*(?:track\s*#?\s*)?\d{1,2}\s*[\.\)\-:]\s+", "", s, flags=re.IGNORECASE)
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^[\-\|\:\+&·•—–｜：／\/\s]+|[\-\|\:\+&·•—–｜：／\/\s]+$", "", s)
    return s.strip()


def parse_track_metadata(
    raw_title: str,
    raw_artist: str = "",
    ytdlp_meta: Optional[Dict[str, Any]] = None,
) -> ParsedTrack:
    """
    Robustly extracts clean song title, artist list, album, and label from YouTube/Spotify titles.
    Prioritizes structured yt-dlp metadata (track/artist/album) when available, strips noise tags,
    ignores record labels (e.g. 'Grammy Music'), and preserves featured artists.

    Example:
      'gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music'
      -> title='gái tây gốc Việt', artists=['Nicole Nguyễn', 'Tommy Tèo', 'Billy100'], label='Grammy Music'
    """
    raw_t = (raw_title or "").replace("\u3000", " ").strip()
    raw_a = (raw_artist or "").replace("\u3000", " ").strip()
    is_mv = bool(_MV_INDICATOR_RE.search(raw_t))
    version_kind, explicit_tempo_scale, remix_producer = classify_track_version(raw_t, raw_a, ytdlp_meta=ytdlp_meta)

    ver_tags: Set[str] = set()
    for v_name, v_pat in _VERSION_PATTERNS_TOP:
        if v_pat.search(raw_t):
            ver_tags.add(v_name)

    # 1. Prioritize structured yt-dlp / YouTube Music metadata (track / artist / album) when valid
    if isinstance(ytdlp_meta, dict):
        yt_track = str(ytdlp_meta.get("track") or ytdlp_meta.get("description_track") or "").strip()
        yt_artist = str(ytdlp_meta.get("artist") or ytdlp_meta.get("description_artist") or "").strip()
        yt_album = str(ytdlp_meta.get("album") or "").strip()
        if yt_track and not _is_pure_noise_segment(yt_track):
            parsed_artists = split_artist_names(yt_artist) if yt_artist else []
            if not parsed_artists:
                ch_a, ch_l = _clean_channel_artist(raw_a)
                if ch_a:
                    parsed_artists = split_artist_names(ch_a) or [ch_a]
            return ParsedTrack(
                title=yt_track,
                artists=parsed_artists,
                album=yt_album,
                label="",
                version_tags=ver_tags,
                is_mv=is_mv,
                from_structured_meta=True,
                version_kind=version_kind,
                explicit_tempo_scale=explicit_tempo_scale,
                remix_producer=remix_producer,
            )

    if not raw_t:
        ch_a, ch_l = _clean_channel_artist(raw_a)
        return ParsedTrack(
            title="",
            artists=split_artist_names(ch_a) if ch_a else [],
            label=ch_l,
            version_tags=ver_tags,
            is_mv=is_mv,
            version_kind=version_kind,
            explicit_tempo_scale=explicit_tempo_scale,
            remix_producer=remix_producer,
        )

    ch_artist, ch_label = _clean_channel_artist(raw_a)
    detected_label = ch_label

    # Detect explicit CJK title quote brackets 「...」『...』《...》 before stripping brackets
    cjk_quoted = [
        _strip_noise_from_segment(m)
        for m in re.findall(r"[「『《〈]([^」』》〉]{1,60})[」』》〉]", raw_t)
    ]
    cjk_quoted = [q for q in cjk_quoted if q]

    # Split BEFORE stripping version parens so we know which segment originally carried '(Cukak Remix)' / '(Speed Up)' -> that segment is the SONG TITLE!
    pre_segments = [p.strip() for p in re.split(r"\s*[|｜]\s*|\s+[-–—]\s+", raw_t) if p.strip()]
    ver_attached_norms: Set[str] = set()
    for ps in pre_segments:
        if any(v_pat.search(ps) for _, v_pat in _VERSION_PATTERNS_TOP):
            ps_clean = _strip_noise_from_segment(re.sub(r"[\(\[\{（［][^)\]\}）］]*[\)\]\}）］]", " ", ps))
            if ps_clean:
                ver_attached_norms.add(normalize_unicode_text(ps_clean))

    # Strip pure-noise parenthetical/bracketed tags BEFORE splitting so '(Official MV)' never pollutes segments,
    # while keeping non-noise parens like '(ft. Artist)' or '(Solo Version)'
    work = raw_t
    bracket_feat_artists: List[str] = []

    def _handle_paren(m):
        inner = m.group(1).strip()
        if not inner:
            return " "
        if re.match(r"(?i)^(?:ft\.?|feat\.?|featuring)\s+", inner):
            rest = re.sub(r"(?i)^(?:ft\.?|feat\.?|featuring)\s+", "", inner).strip()
            bracket_feat_artists.extend(split_artist_names(rest))
            return " "
        if _is_pure_noise_segment(inner):
            return " "
        if any(v_pat.search(inner) for _, v_pat in _VERSION_PATTERNS_TOP):
            return " "
        return m.group(0)

    work = re.sub(r"[\(\[\{（［]([^)\]\}）］]*)[\)\]\}）］]", _handle_paren, work)
    work = re.sub(r"【([^】]*)】", lambda m: " " if _is_pure_noise_segment(m.group(1)) else f" | {m.group(1).strip()} | ", work)
    work = re.sub(r"[「」『』《》〈〉]", " ", work)

    # Split on |, ｜, or spaced dashes (' - ', ' – ', ' — ') preserving hyphens inside names like 'Sơn Tùng M-TP'
    raw_segments = [p.strip() for p in re.split(r"\s*[|｜]\s*|\s+[-–—]\s+", work) if p.strip()]
    if len(raw_segments) == 1 and "-" in work and _CJK_SCRIPT_RE.search(work):
        cjk_parts = [
            p.strip()
            for p in re.split(
                r"(?<=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])-(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])",
                work,
            )
            if p.strip()
        ]
        if len(cjk_parts) > 1:
            raw_segments = cjk_parts

    content_segments: List[str] = []
    saw_noise_segment = False

    for seg in raw_segments:
        if _is_pure_noise_segment(seg):
            saw_noise_segment = True
            continue
        # Anything appearing AFTER a noise tag like '| OFFICIAL MV - Grammy Music' that looks like a label/publisher
        if is_record_label_or_channel(seg) and (saw_noise_segment or len(raw_segments) >= 2):
            if not detected_label:
                detected_label = seg.strip()
            continue
        if saw_noise_segment and len(content_segments) >= 2:
            # Trailing credit/channel after OFFICIAL MV when we already have title + artist
            if not detected_label:
                detected_label = seg.strip()
            continue

        cleaned_seg = _strip_noise_from_segment(seg)
        if not cleaned_seg or _is_pure_noise_segment(cleaned_seg):
            saw_noise_segment = True
            continue
        if is_record_label_or_channel(cleaned_seg) and (saw_noise_segment or len(raw_segments) >= 2):
            if not detected_label:
                detected_label = cleaned_seg
            continue
        content_segments.append(cleaned_seg)

    title_out = ""
    artists_out: List[str] = []

    if len(content_segments) == 0:
        title_out = _strip_noise_from_segment(raw_t) or raw_t
        if ch_artist:
            artists_out = split_artist_names(ch_artist) or [ch_artist]
    elif len(content_segments) == 1:
        seg0 = content_segments[0]
        m_ft = _INLINE_FEAT_EXTRACT_RE.search(seg0)
        if m_ft:
            title_out = seg0[:m_ft.start()].strip()
            artists_out.extend(split_artist_names(m_ft.group(1)))
        else:
            title_out = seg0
        if ch_artist:
            for a in (split_artist_names(ch_artist) or [ch_artist]):
                if normalize_unicode_text(a) not in {normalize_unicode_text(x) for x in artists_out}:
                    artists_out.insert(0, a)
    else:
        # 2+ content segments: identify which segment(s) are artist credits vs song title
        ch_norm = normalize_unicode_text(ch_artist)
        cjk_q_norms = {normalize_unicode_text(q) for q in cjk_quoted}

        feat_indices = [i for i, s in enumerate(content_segments) if _HAS_FEAT_MARKER_RE.search(s)]
        chan_indices = []
        if ch_norm:
            for i, s in enumerate(content_segments):
                sn = normalize_unicode_text(s)
                if sn and (sn == ch_norm or fuzzy_text_similarity(sn, ch_norm) >= 82.0 or (len(ch_norm) >= 3 and ch_norm in sn)):
                    chan_indices.append(i)

        artist_idx: Optional[int] = None
        title_idx: Optional[int] = None

        ver_matches = [i for i, s in enumerate(content_segments) if normalize_unicode_text(s) in ver_attached_norms] if ver_attached_norms else []

        if cjk_q_norms:
            for i, s in enumerate(content_segments):
                if normalize_unicode_text(s) in cjk_q_norms:
                    title_idx = i
                    break

        if feat_indices and title_idx is None:
            # Explicit 'A ft B, C' segment is the artists segment (e.g. 'gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100')
            artist_idx = feat_indices[0]
            for i in range(len(content_segments)):
                if i != artist_idx:
                    title_idx = i
                    break
        elif chan_indices and title_idx is None:
            artist_idx = chan_indices[0]
            for i in range(len(content_segments)):
                if i != artist_idx:
                    title_idx = i
                    break
        elif title_idx is not None:
            for i in range(len(content_segments)):
                if i != title_idx:
                    artist_idx = i
                    break
        elif ver_matches:
            # Segment that originally carried '(Cukak Remix)' / '(Speed Up)' / '(Slowed)' is the song title!
            title_idx = ver_matches[0]
            for i in range(len(content_segments)):
                if i != title_idx:
                    artist_idx = i
                    break
        elif (
            saw_noise_segment
            and len(content_segments) == 2
            and len(content_segments[0].split()) >= 4
            and len(content_segments[0].split()) >= len(content_segments[1].split()) + 2
        ):
            # Vietnamese YouTube MV/Remix convention: 'Long Song Title - Artist | Vinahouse Remix / OFFICIAL MV'
            title_idx = 0
            artist_idx = 1
        else:
            # Default standard convention: 'Artist - Song Title' (seg 0 = artist, seg 1 = title)
            artist_idx = 0
            title_idx = 1

        title_raw_seg = content_segments[title_idx] if title_idx is not None else content_segments[0]
        m_ft_t = _INLINE_FEAT_EXTRACT_RE.search(title_raw_seg)
        if m_ft_t:
            title_out = title_raw_seg[:m_ft_t.start()].strip()
            bracket_feat_artists.extend(split_artist_names(m_ft_t.group(1)))
        else:
            title_out = title_raw_seg

        if artist_idx is not None:
            artists_out = split_artist_names(content_segments[artist_idx])
            if not artists_out and not is_record_label_or_channel(content_segments[artist_idx]):
                artists_out = [content_segments[artist_idx]]

        # Merge any additional artist segments (e.g. 3rd segment containing feat)
        for i, seg in enumerate(content_segments):
            if i in (title_idx, artist_idx):
                continue
            if _HAS_FEAT_MARKER_RE.search(seg):
                artists_out.extend(split_artist_names(seg))

    # Append parenthetical featured artists & deduplicate preserving order
    for fa in bracket_feat_artists:
        artists_out.append(fa)
    dedup_artists: List[str] = []
    seen_a: Set[str] = set()
    for a in artists_out:
        na = normalize_unicode_text(a)
        if na and na not in seen_a:
            seen_a.add(na)
            dedup_artists.append(a)

    return ParsedTrack(
        title=title_out.strip(),
        artists=dedup_artists,
        album="",
        label=detected_label,
        version_tags=ver_tags,
        is_mv=is_mv,
        from_structured_meta=False,
        version_kind=version_kind,
        explicit_tempo_scale=explicit_tempo_scale,
        remix_producer=remix_producer,
    )


def format_clean_display_title(
    raw_title: str,
    raw_artist: str = "",
    ytdlp_meta: Optional[Dict[str, Any]] = None,
) -> str:
    """Formats a clean single-line display string 'Title — Artists' using the shared parser."""
    parsed = parse_track_metadata(raw_title, raw_artist, ytdlp_meta=ytdlp_meta)
    if parsed.title and parsed.artists:
        return f"{parsed.title} — {parsed.artist_display}"
    return parsed.title or (raw_title or "").strip()


def score_candidate_duration(
    cand_dur: float,
    target_dur: float,
    is_mv: bool = False,
    allow_remix_fallback: bool = False,
) -> Tuple[bool, float]:
    """
    Scores candidate duration alignment against GSMTC EndTime.
    Penalizes mismatches > 3-5s heavily (with wider tolerance for MVs with cinematic intro/outro).
    When `allow_remix_fallback=True` (playing a Remix/Speed-Up/Slowed and matching standard original lyrics),
    accepts realistic tempo/remix duration ratios (0.58x .. 1.72x) cleanly!
    Returns (is_acceptable: bool, score_delta: float).
    """
    t_dur = float(target_dur or 0.0)
    c_dur = float(cand_dur or 0.0)
    if t_dur <= 30.0 or c_dur <= 30.0:
        return True, 0.0

    diff = abs(c_dur - t_dur)
    if diff <= 3.0:
        return True, 320.0
    if diff <= 5.0:
        return True, 220.0

    if allow_remix_fallback:
        ratio = t_dur / max(1.0, c_dur)
        if 0.72 <= ratio <= 1.38:
            return True, 140.0
        if 0.58 <= ratio <= 1.72:
            return True, 30.0
        return False, -600.0

    if is_mv:
        if diff <= 15.0:
            return True, 70.0
        if diff <= 30.0:
            return True, -70.0
        if diff <= 55.0:
            return True, -260.0
        return False, -900.0

    # Non-MV: strict 3-5s preference, steep penalty beyond 5s, reject > 40s
    if diff <= 10.0:
        return True, -120.0
    if diff <= 20.0:
        return True, -280.0
    if diff <= 40.0:
        return True, -480.0
    return False, -900.0


def validate_lrc_last_timestamp(
    parsed_lines: List[Dict[str, Any]],
    target_dur: float,
    is_mv: bool = False,
    allow_remix_fallback: bool = False,
) -> Tuple[bool, float]:
    """
    Verifies that the final LRC timestamp does not exceed the playing track's duration.
    Allows small rounding tolerance (+3s), trimmed-intro videos (t_first > 22s),
    and tempo-stretched original LRCs when `allow_remix_fallback=True`.
    Returns (is_valid: bool, score_delta: float).
    """
    t_dur = float(target_dur or 0.0)
    if t_dur <= 30.0 or not parsed_lines:
        return True, 0.0

    t_first = float(parsed_lines[0].get("time", 0.0))
    t_last = float(parsed_lines[-1].get("time", 0.0))
    if t_last <= t_dur + 2.0:
        return True, 45.0
    if allow_remix_fallback and t_last <= (t_dur * 1.52 + 12.0):
        # Standard original LRC scaled for a faster Remix / Speed-Up fits cleanly once tempo_scale is applied
        return True, 20.0
    if t_last <= t_dur + 5.5:
        return True, -90.0
    # Trimmed-intro video where vocals start late in studio LRC and span fits within video duration
    if t_first > 22.0 and (t_last - t_first) < (t_dur - 4.0):
        return True, -45.0
    return False, -600.0


def compute_candidate_confidence(
    parsed_track: ParsedTrack,
    res_title: str,
    res_artist: str,
    cand_dur: float,
    target_dur: float,
    has_real_sync: bool,
    artist_matched: bool,
    has_explicit_artist: bool,
    last_ts_ok: bool,
    allow_remix_fallback: bool = False,
) -> float:
    """Computes a calibrated 0.0..1.0 confidence score for an automatic lyric match."""
    t_sim = fuzzy_text_similarity(parsed_track.title, res_title) / 100.0
    # Also test cleaned candidate title (without '(Official MV)' / '(feat. ...)')
    res_parsed = parse_track_metadata(res_title, res_artist)
    if res_parsed.title:
        t_sim = max(t_sim, fuzzy_text_similarity(parsed_track.title, res_parsed.title) / 100.0)

    a_sim = 0.0
    if parsed_track.artists and res_artist:
        a_sim = fuzzy_text_similarity(parsed_track.artist_display, res_artist) / 100.0
        for pa in parsed_track.artists:
            a_sim = max(a_sim, fuzzy_text_similarity(pa, res_artist) / 100.0)

    conf = 0.48 * t_sim
    if artist_matched:
        conf += 0.30 + 0.08 * a_sim
    elif has_explicit_artist:
        conf += 0.14 * a_sim - 0.18
    else:
        conf += 0.16

    remix_fb = bool(allow_remix_fallback or parsed_track.is_tempo_variant)
    if target_dur > 30.0 and cand_dur > 30.0:
        diff = abs(float(cand_dur) - float(target_dur))
        ratio = float(target_dur) / max(1.0, float(cand_dur))
        if diff <= 3.0:
            conf += 0.16
        elif diff <= 5.0:
            conf += 0.11
        elif remix_fb and (0.62 <= ratio <= 1.65):
            # Remix/Speed-Up/Slowed matched to clean standard original song: do not penalize tempo duration delta
            conf += 0.10
        elif diff <= 15.0 and parsed_track.is_mv:
            conf += 0.05
        elif diff > 20.0:
            conf -= 0.18 if parsed_track.is_mv else 0.30
        elif diff > 8.0:
            conf -= 0.10
    else:
        conf += 0.04

    if has_real_sync:
        conf += 0.04
    if not last_ts_ok:
        conf -= 0.35

    return round(max(0.0, min(1.0, conf)), 3)


_DESC_SONG_RE = re.compile(
    r"(?im)^\s*(?:original\s*song|bài\s*hát\s*gốc|bài\s*hát|song\s*name|song|track|music|nhạc\s*gốc)\s*[:：\-]\s*(.{2,100})$"
)
_DESC_ARTIST_RE = re.compile(
    r"(?im)^\s*(?:original\s*artist|ca\s*sĩ|artist|singer|vocal|thể\s*hiện)\s*[:：\-]\s*(.{2,80})$"
)
_CAPTION_NOISE_RE = re.compile(
    r"(?i)^[\[\(（【]?\s*(?:music|âm\s*nhạc|nhạc|applause|vỗ\s*tay|laughter|cười|\u266a+|\u266b+|\.\.\.)\s*[\]\)）】]?$"
)
_VTT_TS_RE = re.compile(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[\.,](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[\.,](\d{1,3})")


def extract_track_from_description(description: str) -> Tuple[str, str]:
    """Extracts original (track, artist) credits from YouTube remix descriptions when present."""
    if not description:
        return "", ""
    desc = str(description)[:3500]
    track = ""
    artist = ""
    m_s = _DESC_SONG_RE.search(desc)
    if m_s:
        cand = _strip_noise_from_segment(m_s.group(1).strip())
        if cand and len(cand) >= 2 and not re.match(r"(?i)^https?://", cand):
            # Support 'Song - Artist' on the Song line itself
            parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", cand) if p.strip()]
            if len(parts) >= 2 and not is_record_label_or_channel(parts[1]):
                track = parts[0]
                artist = parts[1]
            else:
                track = cand
    m_a = _DESC_ARTIST_RE.search(desc)
    if m_a and not artist:
        cand_a = _strip_noise_from_segment(m_a.group(1).strip())
        if cand_a and not is_record_label_or_channel(cand_a) and not re.match(r"(?i)^https?://", cand_a):
            artist = cand_a
    return track, artist


def extract_caption_opening_lines(raw_caption: str, max_sec: float = 55.0, max_lines: int = 10) -> List[Tuple[float, str]]:
    """
    Parses YouTube json3, WebVTT (.vtt), or plain opening subtitle text into [(start_sec, text), ...]
    within the first `max_sec` seconds, removing [Music] / [Âm nhạc] noise and consecutive duplicates.
    """
    if not raw_caption or not str(raw_caption).strip():
        return []
    raw = str(raw_caption).strip()
    out: List[Tuple[float, str]] = []

    def _push(ts: float, txt: str):
        if ts < 0.0 or ts > max_sec:
            return
        cleaned = re.sub(r"<[^>]+>", " ", txt or "")
        cleaned = re.sub(r"\[(?:music|âm\s*nhạc|applause|laughter|\u266a+)\]", " ", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"[\u266a\u266b]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if not cleaned or len(cleaned) < 4 or _CAPTION_NOISE_RE.match(cleaned):
            return
        if out and normalize_unicode_text(out[-1][1]) == normalize_unicode_text(cleaned):
            return
        out.append((round(float(ts), 2), cleaned))

    # 1. Try YouTube JSON3 format
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            events = obj.get("events") if isinstance(obj, dict) else None
            if isinstance(events, list):
                for ev in events:
                    if not isinstance(ev, dict):
                        continue
                    t_ms = ev.get("tStartMs")
                    segs = ev.get("segs")
                    if t_ms is None or not isinstance(segs, list):
                        continue
                    ts = float(t_ms) / 1000.0
                    if ts > max_sec:
                        break
                    txt = "".join(str(s.get("utf8") or "") for s in segs if isinstance(s, dict))
                    _push(ts, txt)
                    if len(out) >= max_lines:
                        break
                return out
        except Exception:
            pass

    # 2. Try WebVTT / SRT format
    lines = raw.splitlines()
    cur_ts: Optional[float] = None
    cur_buf: List[str] = []
    found_vtt = False
    for ln in lines:
        m = _VTT_TS_RE.search(ln)
        if m:
            found_vtt = True
            if cur_ts is not None and cur_buf:
                _push(cur_ts, " ".join(cur_buf))
                if len(out) >= max_lines:
                    return out
            h = int(m.group(1) or 0)
            mi = int(m.group(2))
            se = int(m.group(3))
            ms_s = m.group(4)
            frac = int(ms_s) / (1000.0 if len(ms_s) == 3 else (10 ** len(ms_s)))
            cur_ts = h * 3600.0 + mi * 60.0 + se + frac
            cur_buf = []
        elif found_vtt:
            s = ln.strip()
            if not s:
                if cur_ts is not None and cur_buf:
                    _push(cur_ts, " ".join(cur_buf))
                    if len(out) >= max_lines:
                        return out
                cur_ts = None
                cur_buf = []
            elif not s.isdigit() and not s.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
                cur_buf.append(s)
    if found_vtt and cur_ts is not None and cur_buf and len(out) < max_lines:
        _push(cur_ts, " ".join(cur_buf))
        return out

    # 3. Plain lines fallback (no timestamps -> synthetic indices)
    if not found_vtt:
        for i, ln in enumerate(lines[:max_lines]):
            _push(float(i * 3.0), ln)
    return out


def match_opening_lyrics_to_lrc(
    opening_lines: Sequence[Tuple[float, str]],
    lrc_lines: Sequence[Dict[str, Any]],
    search_window_lines: int = 28,
) -> Tuple[float, List[Tuple[float, float]]]:
    """
    Matches opening heard/caption lyric phrases [(video_t, text), ...] against the opening lines
    of a candidate synced LRC monotonically.
    Returns (confidence_0_to_1, matched_anchor_pairs[(video_t, lrc_t), ...]).
    """
    if not opening_lines or not lrc_lines:
        return 0.0, []

    cand_slice = list(lrc_lines[:max(8, int(search_window_lines))])
    anchors: List[Tuple[float, float]] = []
    scores: List[float] = []
    min_lrc_idx = 0

    for vid_t, phrase in opening_lines:
        norm_p = normalize_unicode_text(phrase)
        if len(norm_p) < 6:
            continue
        best_sim = 0.0
        best_idx = -1
        for idx in range(min_lrc_idx, len(cand_slice)):
            lrc_txt = str(cand_slice[idx].get("text") or "").strip()
            if not lrc_txt:
                continue
            sim = fuzzy_text_similarity(phrase, lrc_txt) / 100.0
            # Also check adjacent pair concatenation (captions often merge 2 short LRC lines)
            if idx + 1 < len(cand_slice):
                merged = f"{lrc_txt} {cand_slice[idx + 1].get('text') or ''}".strip()
                sim = max(sim, fuzzy_text_similarity(phrase, merged) / 100.0)
            if sim > best_sim:
                best_sim = sim
                best_idx = idx
        if best_idx >= 0 and best_sim >= 0.56:
            lrc_t = float(cand_slice[best_idx].get("time", 0.0) or 0.0)
            anchors.append((round(float(vid_t), 2), round(lrc_t, 2)))
            scores.append(best_sim)
            min_lrc_idx = best_idx

    if not scores:
        return 0.0, []

    avg_sim = sum(scores) / len(scores)
    coverage = len(scores) / max(1.0, min(5.0, float(len(opening_lines))))
    # Require either >= 2 matched lines OR 1 very long high-similarity line
    if len(scores) == 1 and avg_sim < 0.78:
        return round(avg_sim * 0.45, 3), anchors
    combined = min(1.0, 0.62 * avg_sim + 0.38 * min(1.0, coverage))
    return round(combined, 3), anchors


def fetch_youtube_opening_lines(
    video_id: str = "",
    caption_url: str = "",
    timeout: float = 4.0,
) -> List[Tuple[float, str]]:
    """
    Fetches opening sung caption lines [(start_sec, text), ...] for a YouTube video.
    Uses a pre-resolved `caption_url` if available; otherwise resolves caption tracks lightly via yt-dlp.
    """
    url = (caption_url or "").strip()
    if not url and video_id and len(video_id) == 11:
        try:
            import yt_dlp
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "socket_timeout": min(6, int(max(3, timeout))),
                "extract_flat": False,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=False)
            if isinstance(info, dict):
                for bucket in (info.get("subtitles"), info.get("automatic_captions")):
                    if url or not isinstance(bucket, dict):
                        break
                    pref = ("vi", "vi-orig", "en", "en-orig", "ja", "ko", "zh-Hans", "zh-Hant")
                    order = [k for k in pref if k in bucket] + [k for k in bucket.keys() if k not in pref]
                    for lg in order:
                        entries = bucket.get(lg)
                        if not isinstance(entries, list):
                            continue
                        for fmt_p in ("json3", "vtt", "srv3"):
                            for ent in entries:
                                if isinstance(ent, dict) and ent.get("ext") == fmt_p and ent.get("url"):
                                    url = str(ent["url"])
                                    break
                            if url:
                                break
                        if url:
                            break
        except Exception:
            url = ""
    if not url:
        return []
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
            timeout=timeout,
        )
        if resp.status_code == 200 and resp.text:
            return extract_caption_opening_lines(resp.text, max_sec=55.0, max_lines=10)
    except Exception:
        pass
    return []


def build_candidate_preview(parsed_lines: List[Dict[str, Any]], max_lines: int = 4) -> str:
    """Formats a compact multi-line lyric preview string for the 'Wrong Lyrics?' picker."""
    if not parsed_lines:
        return ""
    out: List[str] = []
    for ln in parsed_lines:
        txt = (ln.get("text") or "").strip()
        if txt:
            out.append(txt)
            if len(out) >= max_lines:
                break
    return "\n".join(out)


def fetch_youtube_intro_offset(video_id: str, timeout: float = 2.5) -> float:
    """
    Queries SponsorBlock's public music_offtopic API for non-music cinematic intro duration on
    YouTube Official MVs (e.g. [0.0, 12.145] -> returns 12.15s). Only counts segments starting
    near 0:00 (start <= 3.0s) so outro/credits segments NEVER falsely shift lyrics!
    """
    if not video_id or len(video_id) != 11:
        return 0.0
    if video_id in _INTRO_OFFSET_CACHE:
        return _INTRO_OFFSET_CACHE[video_id]
    intro_end = 0.0
    try:
        url = f"https://sponsor.ajay.app/api/skipSegments?videoID={video_id}&category=music_offtopic"
        resp = requests.get(
            url,
            headers={"User-Agent": "LyricNow/1.2 (Windows Desktop Lyrics App)"},
            timeout=timeout,
        )
        if resp.status_code == 200:
            segs = resp.json()
            if isinstance(segs, list):
                for seg in segs:
                    pair = seg.get("segment")
                    if isinstance(pair, list) and len(pair) == 2:
                        s_t = float(pair[0] or 0.0)
                        e_t = float(pair[1] or 0.0)
                        if s_t <= 3.0 and 3.0 <= e_t <= 90.0:
                            intro_end = max(intro_end, round(e_t, 2))
    except Exception:
        pass
    _INTRO_OFFSET_CACHE[video_id] = intro_end
    if len(_INTRO_OFFSET_CACHE) > 128:
        _INTRO_OFFSET_CACHE.pop(next(iter(_INTRO_OFFSET_CACHE)))
    return intro_end


class LyricsProvider:
    def __init__(self, cache_manager=None):
        self.cache = cache_manager
        self.headers = {
            "User-Agent": "LyricOverLayPrivate/1.0 (Windows Desktop Lyrics App)"
        }

    def _has_cjk(self, text: str) -> bool:
        return bool(_CJK_SCRIPT_RE.search(text or ""))

    def parse_lrc(self, lrc_text: str, duration: float = 210.0):
        """
        Parses LRC formatted or plain text lyrics.
        If plain text without timestamps, auto-distributes timestamps across song duration.
        """
        if not lrc_text:
            return []

        lines = []
        pattern = re.compile(r'\[(\d+):(\d+)(?:[\.\:](\d+))?\]')
        inline_ts_pattern = re.compile(r'<(\d+):(\d+)(?:[\.\:](\d+))?>')
        
        has_timestamps = False
        lrc_header_offset_sec = 0.0
        raw_lines = lrc_text.splitlines()

        def _parse_ts(m_grp1, m_grp2, m_grp3) -> float:
            minutes = int(m_grp1)
            seconds = int(m_grp2)
            if m_grp3:
                fraction = int(m_grp3) / 1000.0 if len(m_grp3) == 3 else int(m_grp3) / (10 ** len(m_grp3))
            else:
                fraction = 0.0
            return minutes * 60 + seconds + fraction

        for raw_line in raw_lines:
            raw_line = raw_line.strip()
            if not raw_line:
                continue

            m_off = _LRC_OFFSET_TAG_RE.match(raw_line)
            if m_off:
                try:
                    # Standard LRC [offset:+ms]: positive moves lyrics earlier, negative moves lyrics later
                    off_ms = int(m_off.group(1))
                    if -30000 <= off_ms <= 30000:
                        lrc_header_offset_sec = off_ms / 1000.0
                except Exception:
                    pass
                continue

            matches = list(pattern.finditer(raw_line))
            if matches:
                has_timestamps = True
                raw_after_line_ts = pattern.sub('', raw_line)

                # Extract Enhanced LRC word-level timestamps (<mm:ss.xx>word) if present!
                inline_matches = list(inline_ts_pattern.finditer(raw_after_line_ts))
                parsed_words = None
                if inline_matches:
                    parsed_words = []
                    # Any prefix before first inline tag uses line start timestamp
                    prefix_txt = raw_after_line_ts[:inline_matches[0].start()]
                    if prefix_txt:
                        w_t0 = max(0.0, _parse_ts(matches[0].group(1), matches[0].group(2), matches[0].group(3)) - lrc_header_offset_sec)
                        parsed_words.append({"time": w_t0, "text": prefix_txt})
                    for idx_im, im in enumerate(inline_matches):
                        w_time = max(0.0, _parse_ts(im.group(1), im.group(2), im.group(3)) - lrc_header_offset_sec)
                        seg_end = inline_matches[idx_im + 1].start() if idx_im + 1 < len(inline_matches) else len(raw_after_line_ts)
                        w_txt = raw_after_line_ts[im.end():seg_end]
                        if w_txt:
                            parsed_words.append({"time": w_time, "text": w_txt})

                text = inline_ts_pattern.sub('', raw_after_line_ts)
                text = re.sub(r'\s+', ' ', text).strip()
                if not text:
                    continue
                for m in matches:
                    time_in_sec = max(0.0, _parse_ts(m.group(1), m.group(2), m.group(3)) - lrc_header_offset_sec)
                    entry = {"time": time_in_sec, "text": text}
                    if parsed_words and len(matches) == 1:
                        entry["words"] = parsed_words
                    lines.append(entry)

        if has_timestamps and lines:
            lines.sort(key=lambda x: x["time"])
            # Strip leading non-vocal credit/metadata lines (e.g. 'Bài hát:', 'Ca sĩ:', '作词:', music-note symbols)
            # during the first 15s so the app waits cleanly on Intro until real singing begins!
            while len(lines) > 4 and lines[0]["time"] <= 15.0 and _LRC_CREDIT_LINE_RE.search(lines[0]["text"]):
                lines.pop(0)
            # Deduplicate identical-timestamp bilingual LRC pairs (keep original primary line)
            deduped = []
            for item in lines:
                if deduped and abs(item["time"] - deduped[-1]["time"]) < 0.02:
                    continue
                deduped.append(item)
            return deduped

        # --- PLAIN TEXT LYRICS (Pasted from Genius / Google without [mm:ss] timestamps) ---
        filtered_plain = []
        skip_noise_block = False

        for r in raw_lines:
            line_str = r.strip()
            if not line_str:
                continue

            line_lower = line_str.lower()
            
            # 1. Skip Genius / Web Scraper Noise Blocks
            if any(noise in line_lower for noise in [
                "you might also like", "contributors", "embed", "see live tracklist",
                "lyricsovh", "genius.com", "hover over lyrics"
            ]):
                skip_noise_block = True
                continue

            if skip_noise_block:
                if line_str.startswith("[") or any(kw in line_lower for kw in ["verse", "chorus", "outro", "bridge"]):
                    skip_noise_block = False
                elif len(line_str.split()) >= 3:
                    skip_noise_block = False
                else:
                    continue

            filtered_plain.append(line_str)

        if not filtered_plain:
            return []

        # 2. Section Header Detector e.g. [Verse 1: Hngle], [Chorus], [Intro], [Pre-Chorus]
        def is_section_header(s: str) -> bool:
            sc = s.strip().lower()
            if sc.startswith("[") and (sc.endswith("]") or ":" in sc):
                return True
            if any(sc.startswith(kw) for kw in ["verse", "chorus", "pre-chorus", "intro", "outro", "bridge", "lời bài hát"]):
                return True
            return False

        dur = duration if (duration and duration > 30.0) else 210.0
        
        # YouTube intro music usually lasts ~16s to 24s before vocals start
        vocal_start_delay = max(16.0, min(24.0, dur * 0.08))
        
        # 3. Separate singing lines vs section headers & calculate word weights for natural cadence
        singing_items = []
        for idx, text in enumerate(filtered_plain):
            if not is_section_header(text):
                if self._has_intl_script(text):
                    # CJK/non-space scripts: weight by visible character count
                    char_count = len(re.sub(r'\s+', '', text))
                    weight = max(3, char_count // 2)
                else:
                    words = len(text.split())
                    weight = max(3, words)
                singing_items.append((idx, text, weight))

        total_weight = sum(w for _, _, w in singing_items)
        usable_dur = max(20.0, dur - vocal_start_delay - 10.0)

        singing_time_map = {}
        curr_time = vocal_start_delay
        for idx, text, w in singing_items:
            singing_time_map[idx] = round(curr_time, 2)
            line_duration = usable_dur * (w / max(1, total_weight))
            curr_time += line_duration

        result_lines = []
        for i, text in enumerate(filtered_plain):
            if is_section_header(text):
                if i == 0:
                    # First section title displayed during intro music (t = 1.0s)
                    result_lines.append({"time": 1.0, "text": text})
                else:
                    # Find next singing line's timestamp and place header slightly before it
                    next_t = None
                    for j in range(i + 1, len(filtered_plain)):
                        if j in singing_time_map:
                            next_t = singing_time_map[j]
                            break
                    if next_t is not None:
                        result_lines.append({"time": max(0.0, round(next_t - 1.2, 2)), "text": text})
                    else:
                        result_lines.append({"time": round(curr_time, 2), "text": text})
            else:
                t = singing_time_map.get(i, vocal_start_delay)
                result_lines.append({"time": t, "text": text})

        return result_lines

    def extract_youtube_id(self, url_or_text: str) -> str:
        """Extracts 11-character YouTube video ID from various YouTube URL formats."""
        if not url_or_text:
            return None
        text_clean = url_or_text.strip()
        pattern = r'(?:https?:\/\/)?(?:www\.|m\.|music\.)?(?:youtube\.com\/(?:watch\?.*?v=|shorts\/|embed\/|v\/)|youtu\.be\/)([a-zA-Z0-9_-]{11})'
        m = re.search(pattern, text_clean)
        if m:
            return m.group(1)
        if re.fullmatch(r'[a-zA-Z0-9_-]{11}', text_clean) and not re.search(r'\s', text_clean):
            return text_clean
        return None

    def fetch_youtube_info(self, url_or_id: str) -> dict:
        """Fetches video title, author, and thumbnail from YouTube oEmbed or page metadata."""
        vid = self.extract_youtube_id(url_or_id) if url_or_id else None
        if not vid:
            return None

        # 1. Primary: YouTube Official oEmbed API (Fast & free of authentication)
        try:
            oembed_url = f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={vid}&format=json"
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            }
            resp = requests.get(oembed_url, headers=headers, timeout=6)
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "video_id": vid,
                    "title": data.get("title", ""),
                    "author": data.get("author_name", ""),
                    "thumbnail": data.get("thumbnail_url", f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"),
                    "url": f"https://www.youtube.com/watch?v={vid}"
                }
        except Exception as e:
            print(f"[YouTube oEmbed Error] {e}")

        # 2. Fallback: Direct page meta scrape
        try:
            page_url = f"https://www.youtube.com/watch?v={vid}"
            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Accept-Language": "vi,en;q=0.9"
            }
            resp = requests.get(page_url, headers=headers, timeout=6)
            if resp.status_code == 200:
                m_title = re.search(r'<title>(.*?) - YouTube<\/title>', resp.text)
                title = m_title.group(1) if m_title else ""
                m_author = re.search(r'"ownerChannelName":"(.*?)"', resp.text)
                if not m_author:
                    m_author = re.search(r'"author":"(.*?)"', resp.text)
                author = m_author.group(1) if m_author else ""
                if title:
                    return {
                        "video_id": vid,
                        "title": title,
                        "author": author,
                        "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                        "url": page_url
                    }
        except Exception as e:
            print(f"[YouTube Scrape Error] {e}")

        return None

    def search_by_youtube_url(self, url_or_id: str) -> dict:
        """
        Takes a YouTube URL, resolves exact video title & author, and searches for synced/plain lyrics.
        Returns a dict containing video info, direct lyrics match (if any), and full candidate list.
        """
        info = self.fetch_youtube_info(url_or_id)
        if not info:
            return None

        title = info.get("title", "")
        author = info.get("author", "")

        # Try direct fetch first
        direct_match = self.fetch_lyrics(title, author)

        # Get list of search candidates
        candidates = self.search_custom(title)

        return {
            "video_info": info,
            "direct_match": direct_match,
            "candidates": candidates
        }

    _INTL_SCRIPT_RE = re.compile(
        r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f\u0400-\u04ff]'
    )
    # Exclude Japanese word-separator punctuation U+30A0 (゠) and U+30FB (・) so 'ラブ・ドラマティック' splits into ['ラブ', 'ドラマティック']!
    _CJK_IDEO_KANA_RE = re.compile(r'[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+')
    _PURE_KANA_RE = re.compile(r'^[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff]+$')
    _OTHER_NON_LATIN_RE = re.compile(r'[\uac00-\ud7af\u0e00-\u0e7f\u0400-\u04ff]+')
    _LENT_BRACKET_NOISE_RE = re.compile(
        r'(?i)(official|mv|m/v|pv|video|audio|lyric|lyrics|hd|4k|ver|cover|live|ost|full|short|'
        r'sub|vietsub|engsub|karaoke|music|teaser|公式|歌詞|中字|中日|字幕|官方|完整|高音質|高画質|'
        r'動態|动态|纯享|가사|뮤비|뮤직|자막|nhạc|chính thức)'
    )

    def _has_intl_script(self, text: str) -> bool:
        """Returns True if text contains Japanese, Korean, Chinese, Thai, or Cyrillic characters."""
        return bool(self._INTL_SCRIPT_RE.search(text or ""))

    _VERSION_TAG_DEFS = (
        ("solo", re.compile(r'(?i)\bsolo(?:\s+ver(?:sion)?)?\b')),
        ("acoustic", re.compile(r'(?i)\bacoustic\b')),
        ("piano", re.compile(r'(?i)\bpiano(?:\s+ver(?:sion)?)?\b')),
        ("live", re.compile(r'(?i)\blive\b')),
        ("lofi", re.compile(r'(?i)\blo-?fi\b')),
        ("remix", re.compile(r'(?i)(?:\b(?:remix|rmx|bootleg|cukak|orinn|vinahouse|edm|house|mashup|drill|nonstop|bass\s*boost(?:ed)?)\b|nhạc\s*remix|bản\s*remix|nhạc\s*sàn)')),
        ("cover", re.compile(r'(?i)\bcover\b')),
        ("demo", re.compile(r'(?i)\bdemo\b')),
        ("speed", re.compile(r'(?i)(?:\b(?:speed\s*up|sped\s*up|nightcore|slowed|daycore|reverb)\b|tăng\s*tốc|làm\s*chậm|\b(?:0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b)')),
        ("unplugged", re.compile(r'(?i)\bunplugged\b')),
    )

    def _extract_version_tags(self, text: str) -> set:
        if not text:
            return set()
        tags = set()
        for name, pat in self._VERSION_TAG_DEFS:
            if pat.search(text):
                tags.add(name)
        return tags

    def _version_match_score(self, req_title: str, cand_title: str) -> float:
        """
        Scores alignment of version tags (Solo Version, Acoustic, Remix, Lofi, Live, Demo, etc.).
        For Remix / Speed-Up / Slowed requests, standard clean original lyrics are welcomed
        (not penalized!) because remixes rarely have their own synced LRC on ZingMP3/LRCLIB.
        """
        req_tags = self._extract_version_tags(req_title)
        cand_tags = self._extract_version_tags(cand_title)
        score = 0.0
        req_is_tempo_var = bool(req_tags & {"remix", "speed"})

        for t in req_tags:
            if t in cand_tags:
                score += 220.0
            elif t in ("remix", "speed") and not cand_tags:
                # Standard original track matched for a Remix / Speed-Up / Slowed -> encourage cleanly!
                score += 60.0
            else:
                score -= 80.0

        for t in cand_tags:
            if t not in req_tags:
                score -= 140.0 if (req_is_tempo_var and t in ("acoustic", "piano", "live", "cover", "lofi")) else 120.0

        # Fine-grained Demo 1 vs Demo 2 alignment
        if "demo" in req_tags:
            req_d2 = bool(re.search(r'(?i)\bdemo\s*2\b', req_title or ""))
            cand_d1 = bool(re.search(r'(?i)\bdemo\s*1\b', cand_title or ""))
            cand_d2 = bool(re.search(r'(?i)\bdemo\s*2\b', cand_title or ""))
            if req_d2:
                score += 80.0 if cand_d2 else (-40.0 if cand_d1 else 0.0)
            else:
                if cand_d1 or ("demo" in cand_tags and not cand_d2):
                    score += 60.0
                elif cand_d2:
                    score -= 60.0

        return score

    def clean_search_query(self, title: str) -> str:
        """
        Cleans YouTube noise (Official MV, Lyrics Video, HD, 4K...) for manual search display
        while PRESERVING meaningful version tags like (Solo Version), (Acoustic), (Remix), (Demo).
        """
        if not title:
            return ""
        cleaned = title.replace('\u3000', ' ')

        def _keep_version_paren(m):
            full = m.group(0)
            inner = m.group(1).strip()
            if inner and self._extract_version_tags(inner):
                return f" ({inner}) "
            return " "

        cleaned = re.sub(r'[\(\[\{（［](.*?)[\)\]\}）］]', _keep_version_paren, cleaned)
        cleaned = re.sub(r'【(.*?)】', lambda m: f" {m.group(1).strip()} " if (m.group(1).strip() and not self._LENT_BRACKET_NOISE_RE.search(m.group(1))) else " ", cleaned)
        cleaned = re.sub(r'[「」『』《》〈〉]', ' ', cleaned)

        noise_phrases = [
            "official music video", "official video", "official mv", "official lyrics video",
            "official lyric video", "lyric video", "lyrics video", "official audio",
            "full audio", "m/v", "mv", "hd", "4k", "visualizer", "performance video",
            "music video", "full track", "video lyric", "mv lyric", "mv official",
            "mv hd", "vietsub", "engsub", "lyrics", "lyric", "karaoke"
        ]
        for phrase in noise_phrases:
            cleaned = re.sub(r'(?i)\b' + re.escape(phrase) + r'\b', ' ', cleaned)
            cleaned = re.sub(r'(?i)\b' + re.escape(phrase.replace('/', r'\/')) + r'\b', ' ', cleaned)

        cleaned = re.sub(r'(?i)(?:[\|\-–—\(\[]\s*)?\b(?:ep|album|mixtape|mini\s*album|playlist|tracklist)\b.*$', '', cleaned)
        cleaned = re.sub(r'[\"\'“”„‟‘’＂＇]', '', cleaned)
        cleaned = re.sub(r'\s+', ' ', cleaned)
        cleaned = re.sub(r'^[-\|\:\+&·•—–｜：／\/\s]+|[-\|\:\+&·•—–｜：／\/\s]+$', '', cleaned)
        cleaned = re.sub(r'^\s*(?:track\s*#?\s*)?\d{1,2}\s*[\.\)\-:]\s+', '', cleaned, flags=re.IGNORECASE)
        return cleaned.strip()

    def clean_title(self, title: str) -> str:
        """Removes common noise from YouTube song titles across Vietnamese, English, Japanese, Korean, Chinese, etc."""
        if not title:
            return ""
        cleaned = title.replace('\u3000', ' ')

        # 1. Handle CJK lenticular brackets 【...】: strip if metadata tag, unwrap if artist/title
        def _replace_lenticular(m):
            inner = m.group(1).strip()
            if not inner or self._LENT_BRACKET_NOISE_RE.search(inner):
                return ' '
            return f' {inner} '

        cleaned = re.sub(r'【(.*?)】', _replace_lenticular, cleaned)

        # 2. Unwrap CJK title quotation brackets 「...」, 『...』, 《...》, 〈...〉 (keep the song title inside!)
        cleaned = re.sub(r'[「」『』《》〈〉]', ' ', cleaned)

        # 3. Remove text in ASCII/full-width parentheses/brackets e.g. (Official Music Video), [MV], （公式）
        cleaned = re.sub(r'[\(\[\{（［].*?[\)\]\}）］]', ' ', cleaned)

        # 4. Remove CJK & multilingual YouTube noise phrases (no \b needed for CJK)
        cjk_noise = [
            "ミュージックビデオ", "公式mv", "公式", "歌詞付き", "中日歌詞", "中日字幕",
            "中文字幕", "動態歌詞", "动态歌词", "官方完整版", "官方mv", "官方版", "完整版",
            "高音質", "高画質", "纯享版", "中字", "歌詞", "歌词",
            "뮤직비디오", "한글가사", "뮤비", "가사", "자막",
            "full ver.", "full ver", "short ver.", "short ver", "tv size",
            "vietsub", "engsub", "romaji", "pinyin", "nhạc phim"
        ]
        for phrase in cjk_noise:
            cleaned = re.sub(re.escape(phrase), ' ', cleaned, flags=re.IGNORECASE)

        # 5. Remove common ASCII YouTube noise phrases
        noise_phrases = [
            "official music video", "official video", "official mv", "official lyrics video",
            "official lyric video", "lyric video", "lyrics video", "official audio",
            "full audio", "m/v", "mv", "hd", "4k", "visualizer", "performance video",
            "music video", "cover", "remix", "full track", "audio", "video lyric",
            "mv lyric", "mv official", "mv hd", "official", "ost", "lyrics", "lyric", "karaoke"
        ]
        for phrase in noise_phrases:
            cleaned = re.sub(r'(?i)\b' + re.escape(phrase) + r'\b', ' ', cleaned)
            cleaned = re.sub(r'(?i)\b' + re.escape(phrase.replace('/', r'\/')) + r'\b', ' ', cleaned)

        # 6. Strip trailing Album / EP / Mixtape / Playlist tags (e.g. '| EP "Luv"', '- Album "..."')
        cleaned = re.sub(r'(?i)(?:[\|\-–—\(\[]\s*)?\b(?:ep|album|mixtape|mini\s*album|playlist|tracklist)\b.*$', '', cleaned)

        # 7. Remove quotes, feat. suffix, and leading track numbers (e.g. '3. ', '01 - ', 'Track 2:')
        cleaned = re.sub(r'[\"\'“”„‟‘’＂＇]', '', cleaned)
        cleaned = re.sub(r'\b(ft|feat|featuring)\.?\b.*$', '', cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r'\s+', ' ', cleaned)
        cleaned = re.sub(r'^[-\|\:\+&·•—–｜：／\/\s]+|[-\|\:\+&·•—–｜：／\/\s]+$', '', cleaned)
        cleaned = re.sub(r'^\s*(?:track\s*#?\s*)?\d{1,2}\s*[\.\)\-:]\s+', '', cleaned, flags=re.IGNORECASE)
        return cleaned.strip()

    _VI_DIACRITIC_RE = re.compile(
        r'[ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]'
    )
    _FOREIGN_HINT_RE = re.compile(
        r'(?i)(vietsub|nhạc\s*(?:hoa|trung|hàn|nhật|thái|nga)|tiếng\s*(?:hàn|nhật|trung|thái|nga)|'
        r'korean|japanese|chinese|k-?pop|j-?pop|c-?pop|anime|ost)'
    )
    _EP_ALBUM_TAIL_RE = re.compile(
        r'(?i)(?:[\|\-–—\(\[]\s*)?\b(?:ep|album|mixtape|mini\s*album|playlist|tracklist)\b.*$'
    )

    def _is_lyric_script_compatible(self, req_title: str, parsed_lines: list, artist_matched: bool = True) -> bool:
        """
        Guards against cross-language wrong-song matches:
        1) A clearly Vietnamese song title must never accept CJK lyrics (e.g. EP 'Luv' -> Korean Apink).
        2) A title containing CJK/Japanese/Korean characters (e.g. 'Cry for me - Michita ft 愛海')
           must never accept pure-Latin lyrics from an UNRELATED artist (e.g. 'Violet Skies').
        """
        if not req_title or not parsed_lines:
            return True

        sample = "".join((l.get("text") or "") for l in parsed_lines[:18])
        non_ws = re.sub(r'\s+', '', sample)
        if len(non_ws) < 10:
            return True
        cjk_hits = len(self._INTL_SCRIPT_RE.findall(non_ws))

        # Guard 1: Vietnamese title (no CJK, no foreign hint) must not accept CJK lyrics
        if self._VI_DIACRITIC_RE.search(req_title) and not self._has_intl_script(req_title) and not self._FOREIGN_HINT_RE.search(req_title):
            if cjk_hits >= 12 and (cjk_hits / len(non_ws)) >= 0.25:
                return False

        # Guard 2: CJK/international-script title with NO artist match must not accept pure-Latin wrong-artist lyrics
        if (not artist_matched) and self._has_intl_script(req_title):
            if cjk_hits < 3:
                return False

        # Guard 3: Vietnamese title/artist (with Vietnamese diacritics, no foreign-music hint) with NO artist match
        # must never accept pure-English/foreign lyrics (e.g. 'Hằng ssi - LETTING GO' -> 'Hollow Front')
        if (not artist_matched) and self._VI_DIACRITIC_RE.search(req_title) and not self._has_intl_script(req_title) and not self._FOREIGN_HINT_RE.search(req_title):
            vi_hits = len(self._VI_DIACRITIC_RE.findall(sample))
            if vi_hits < 2:
                return False

        return True

    _GENERIC_CHANNEL_WORDS = {
        'official', 'music', 'video', 'lyric', 'lyrics', 'vietsub', 'engsub', 'feat',
        'featuring', 'topic', 'audio', 'full', 'track', 'version', 'ver', 'remix',
        'cover', 'live', 'acoustic', 'solo', 'demo', 'piano', 'lofi', 'slowed', 'speed',
        'sped', 'reverb', 'karaoke', 'ost', 'hd', '4k', 'mv', 'pv', 'amv', 'romaji',
        'pinyin', 'sub', 'channel', 'entertainment', 'records', 'studio', 'studios',
        'production', 'productions', 'media', 'nhac', 'phim', 'the', 'and', 'for', 'you',
        'with', 'from', 'this', 'that', 'youtube', 'vevo', 'lantis', '1thek', 'vpop',
        'kpop', 'jpop', 'cpop', 'anime', 'tiktok', 'trend', 'trending', 'hot', 'chill',
        'hay', 'nhat', 'tuyen', 'tap', 'tre', 'buon', 'viet', 'ballad', 'playlist',
        'album', 'mixtape', 'mix', 'mashup', 'nonstop', 'radio', 'daily', 'hub', 'best',
        'top', 'new', 'song', 'songs', 'hits', 'hit', 'short', 'shorts', 'performance',
        'visualizer', 'teaser', 'prod', 'present', 'presents', 'label', 'tv', 'fan'
    }
    _STOP_2CHAR = {
        'ft', 'mv', 'hd', '4k', 'ep', 'op', 'ed', 'by', 'to', 'in', 'on', 'of', 'at',
        'is', 'it', 'my', 'me', 'we', 'us', 'no', 'so', 'do', 'go', 'up', 'be', 'am',
        'la', 'va', 'co', 'em', 'ta', 'da', 'de', 've', 'tu', 'di', 'ra', 'vo', 'ma',
        'oi', 'ko', 'tv', 'vn', 'jp', 'kr', 'cn', 'uk', 'us', 'pv', 'cd'
    }

    def _extract_expected_artist_tokens(self, req_title: str, req_artist: str = "", res_title: str = "") -> tuple:
        """
        Extracts meaningful artist tokens from parsed artist credits (ignoring record labels like
        'Grammy Music' / 'Lantis Channel') while preserving 2-character artists ('Vũ', 'IU', 'GD')
        and OpenCC Traditional/Simplified Han equivalence.
        Returns (title_artist_tokens, channel_artist_tokens).
        """
        stop_meta = self._GENERIC_CHANNEL_WORDS
        tok_pat = re.compile(r'[a-z0-9]{2,}|[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}')

        def _filter_lat(toks: set) -> set:
            out = set()
            for t in toks:
                if t in stop_meta:
                    continue
                if t.isdigit() and (len(t) <= 2 or (1990 <= int(t) <= 2039)):
                    continue
                if len(t) == 2 and t in self._STOP_2CHAR:
                    continue
                out.add(t)
            return out

        parsed = parse_track_metadata(req_title, req_artist)
        res_title_f = self._fold_latin(res_title or "")
        res_title_toks = set(tok_pat.findall(res_title_f))
        res_title_cjk = set(re.findall(r'[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}', _convert_t2s(res_title or "")))

        # Prefer structured parsed artists when parser found explicit artists inside the title
        parsed_a_str = parsed.artist_display
        if parsed_a_str:
            p_lat = _filter_lat(set(tok_pat.findall(self._fold_latin(parsed_a_str))))
            p_cjk = set(re.findall(r'[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}', _convert_t2s(parsed_a_str)))
            title_artist_toks = (p_lat - res_title_toks) | (p_cjk - res_title_cjk)
        else:
            raw_title_toks = _filter_lat(set(tok_pat.findall(self._fold_latin(req_title or ""))))
            raw_title_cjk = set(re.findall(r'[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}', _convert_t2s(req_title or "")))
            title_artist_toks = (raw_title_toks - res_title_toks) | (raw_title_cjk - res_title_cjk)

        # Exclude record label channels (e.g. 'Grammy Music', 'Lantis Channel') from channel artist tokens
        chan_clean, _ = _clean_channel_artist(req_artist or "")
        norm_a = self._normalize_artist(chan_clean) if chan_clean else ""
        chan_lat = _filter_lat(set(tok_pat.findall(self._fold_latin(norm_a))))
        chan_cjk = set(re.findall(r'[\u3040-\u309f\u30a1-\u30fa\u30fc-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}', _convert_t2s(norm_a)))
        chan_toks = chan_lat | chan_cjk
        return title_artist_toks, chan_toks

    def _check_artist_match(self, req_title: str, req_artist: str, res_title: str, res_artist: str) -> tuple:
        """
        Checks whether res_artist/res_title matches the requested artist using Unicode/OpenCC
        normalization, 2-character exact-word matching, and rapidfuzz fuzzy matching.
        Returns (matched: bool, has_explicit_title_artist: bool, hit_count: int).
        """
        title_art_toks, chan_toks = self._extract_expected_artist_tokens(req_title, req_artist, res_title)
        res_meta_f = self._fold_latin(f"{res_title or ''} {res_artist or ''}")
        res_meta_raw = _convert_t2s(f"{res_title or ''} {res_artist or ''}").lower()
        res_meta_compact = re.sub(r'[^a-z0-9]+', '', res_meta_f)
        res_word_set = set(re.findall(r'[a-z0-9]+', res_meta_f))

        def _tok_in_res(tok: str) -> bool:
            if len(tok) == 2 and tok.isascii():
                return tok in res_word_set
            return (tok in res_meta_f) or (tok in res_meta_raw) or (len(tok) >= 4 and tok in res_meta_compact)

        title_hits = sum(1 for tok in title_art_toks if _tok_in_res(tok))
        chan_hits = sum(1 for tok in chan_toks if _tok_in_res(tok))
        has_title_artist = bool(title_art_toks)
        matched = (title_hits > 0) or (chan_hits > 0)

        # Fuzzy fallback via rapidfuzz for slight spelling/transliteration variations (never on 2-char tokens)
        if not matched and res_artist:
            parsed = parse_track_metadata(req_title, req_artist)
            for pa in parsed.artists:
                if len(normalize_unicode_text(pa)) >= 4 and fuzzy_text_similarity(pa, res_artist) >= 82.0:
                    matched = True
                    title_hits += 1
                    break

        return matched, has_title_artist, title_hits + chan_hits

    _UNWANTED_INST_COVER_RE = re.compile(
        r'(?i)(?:\boff[\s\-]?vocal\b|\binstrumental\b|\binst\.?\b|\bkaraoke\b|\bcover\b|'
        r'カラオケ|オフボーカル|伴奏|純音樂|纯音乐|翻自|翻唱)'
    )

    def _is_unwanted_instrumental_or_cover(self, req_title: str, res_title: str) -> bool:
        """Skips Off Vocal / Instrumental / fan-cover uploads unless explicitly requested."""
        if not res_title:
            return False
        if self._UNWANTED_INST_COVER_RE.search(res_title) and not self._UNWANTED_INST_COVER_RE.search(req_title or ""):
            return True
        return False

    def _is_wrong_artist_mismatch(self, req_title: str, req_artist: str, res_title: str, res_artist: str,
                                  target_dur: float = 0.0, source_dur: float = 0.0) -> bool:
        """
        Strictly rejects auto-matched tracks from a clearly different artist across ALL scripts
        when the title explicitly names an artist (e.g. 'Hằng ssi - LETTING GO' vs 'Hollow Front',
        '小野大輔 - ドラマティック' vs 'Masayuki Suzuki/伊原六花'), while still allowing:
        1) Fan reupload channels whose video title only contains the song title (e.g. 'Trạm Cảm Xúc' -> 'Sơn Tùng M-TP'),
        2) Cross-script Romanization (e.g. '米津玄師 - Lemon' vs 'Kenshi Yonezu') when duration aligns.
        """
        art_ok, has_title_art, _ = self._check_artist_match(req_title, req_artist, res_title, res_artist)
        if art_ok or not has_title_art:
            return False

        if target_dur > 30.0 and source_dur > 30.0 and abs(float(source_dur) - float(target_dur)) > 25.0:
            return True

        res_artist_str = (res_artist or "").strip()
        if not res_artist_str:
            return False

        title_art_toks, _ = self._extract_expected_artist_tokens(req_title, req_artist, res_title)
        req_has_cjk = any(self._has_intl_script(tok) for tok in title_art_toks)
        req_has_lat = any(not self._has_intl_script(tok) for tok in title_art_toks)
        res_has_cjk = self._has_intl_script(res_artist_str)
        res_has_lat = bool(re.search(r'[a-z]{2,}', self._fold_latin(res_artist_str)))

        # Same-script explicit title-artist mismatch with zero overlap -> definitively different artist!
        if req_has_cjk and res_has_cjk:
            return True
        if req_has_lat and res_has_lat:
            return True

        # Cross-script only (e.g. Kanji title artist vs Romanized LRCLIB artist): require close duration if known
        if target_dur > 30.0 and source_dur > 30.0 and abs(float(source_dur) - float(target_dur)) > 20.0:
            return True
        return False

    _CHANNEL_NOISE_RE = re.compile(
        r'(?i)\b(official|vevo|topic|music|channel|entertainment|records|tv|media|'
        r'production|productions|studio|studios|audio|lyrics|lyric|vietsub|engsub)\b'
    )
    _GENERIC_SINGLE_WORDS = {
        'anh', 'em', 'toi', 'ban', 'minh', 'ta', 'nguoi', 'cua', 'co', 'khong',
        'la', 'va', 'mot', 'hai', 'yeu', 'thuong', 'nho', 'dau', 'tim', 'nay', 'noi',
        'the', 'you', 'me', 'my', 'your', 'for', 'and', 'with', 'this', 'that', 'love', 'time', 'one'
    }

    def _fold_latin(self, text: str) -> str:
        """Normalizes OpenCC Traditional->Simplified Chinese and strips Vietnamese/Latin diacritics (đ->d)."""
        if not text:
            return ""
        s = _convert_t2s(str(text))
        s = unicodedata.normalize("NFKC", s)
        return _strip_latin_diacritics(s).lower()

    def _normalize_artist(self, artist: str) -> str:
        if not artist:
            return ""
        s = self._CHANNEL_NOISE_RE.sub(" ", artist)
        s = re.sub(r'^[-\|\:\+&·•—–｜：／\/\s]+|[-\|\:\+&·•—–｜：／\/\s]+$', '', s)
        return re.sub(r'\s+', ' ', s).strip()

    def _is_artist_part(self, part: str, norm_artist: str) -> bool:
        """Returns True ONLY if 'part' itself is just the artist name (never when 'part' is 'Song + Artist')."""
        if not part or not norm_artist:
            return False
        p_f = re.sub(r'[^a-z0-9\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+', ' ', self._fold_latin(part)).strip()
        a_f = re.sub(r'[^a-z0-9\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+', ' ', self._fold_latin(norm_artist)).strip()
        if not p_f or not a_f:
            return False
        if p_f == a_f:
            return True
        # part is a shorter alias/subset of the artist name (e.g. 'Soobin' vs 'Soobin Hoang Son')
        if len(p_f) >= 4 and p_f in a_f:
            return True
        p_toks = set(w for w in p_f.split() if len(w) >= 2)
        a_toks = set(w for w in a_f.split() if len(w) >= 2)
        if p_toks and a_toks and p_toks.issubset(a_toks):
            return True
        # Or artist name matches almost the entire part (e.g. 'Son Tung M-TP Official' vs 'Son Tung M-TP')
        if a_f in p_f and len(p_f) <= len(a_f) + 6:
            return True
        return False

    def _split_title_segments(self, clean_t: str) -> list:
        """
        Splits a cleaned YouTube title into segments on |, ｜, ：, ／, or SPACED hyphens (' - '),
        preserving internal hyphens inside names like 'Sơn Tùng M-TP', 'K-ICM', 'G-Dragon', 'Jay-Z'.
        """
        if not clean_t:
            return []
        parts = [p.strip() for p in re.split(r'\s+[-–—:]\s+|[|｜：／]', clean_t) if p.strip()]
        # If no split occurred and CJK text has tight hyphen like '周杰伦-晴天', split between CJK chars
        if len(parts) == 1 and "-" in clean_t:
            cjk_split = [
                p.strip() for p in re.split(
                    r'(?<=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])-(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af])',
                    clean_t
                ) if p.strip()
            ]
            if len(cjk_split) > 1:
                parts = cjk_split
        return parts

    def _extract_song_segments(self, title: str, artist: str = "") -> list:
        """Extracts likely song-title-only segments (excluding artist name, EP/Album tags, and noise)."""
        clean_t = self.clean_title(title)
        title_no_meta = self._EP_ALBUM_TAIL_RE.sub("", title or "")
        norm_a = self._normalize_artist(artist)
        noise_upper = {"OFFICIAL", "MV", "AUDIO", "LYRIC", "LYRICS", "VIDEO", "M/V", "HD", "4K", "VIETSUB", "ENGSUB"}

        segs = []
        # 1. CJK title quotation brackets 「...」『...』《...》 (highest priority for JP/CN YouTube titles)
        for m in re.findall(r'[「『《〈]([^」』》〉]{1,60})[」』》〉]', title_no_meta):
            qc = self.clean_title(m)
            if qc and not self._is_artist_part(qc, norm_a) and qc not in segs:
                segs.append(qc)

        # 2. Non-artist main segments from spaced-separator split (e.g. 'Nắng có mang em về', 'Đừng Làm Trái Tim Anh Đau')
        parts = self._split_title_segments(clean_t)
        non_artist = [
            p for p in parts
            if p.upper() not in noise_upper and not self._is_artist_part(p, norm_a)
        ]
        for p in non_artist:
            if p not in segs:
                segs.append(p)

        # 3. ASCII/curly quoted titles ONLY after stripping EP/Album suffixes (e.g. TWICE "FANCY", BTS '봄날')
        for m in re.findall(r"['\"“]([^'\"”]{2,60})['\"”]", title_no_meta):
            qc = self.clean_title(m)
            if not qc or self._is_artist_part(qc, norm_a) or qc in segs:
                continue
            # Avoid letting a stray 1-word ASCII quote override an existing multi-word Vietnamese main title
            if segs and len(qc.split()) == 1 and not self._has_intl_script(qc) and self._VI_DIACRITIC_RE.search(segs[0]):
                continue
            segs.append(qc)

        return segs

    def is_valid_match(self, req_title: str, res_title: str, req_artist: str = "") -> bool:
        """
        Strict multilingual title validator. Prevents false-positive wrong-song matches on a single
        common word (e.g. 'Đừng Làm Trái Tim Anh Đau' vs 'Nơi Này Có Anh' sharing only 'anh').
        """
        if not req_title or not res_title:
            return True

        stop_words = {
            'official', 'mv', 'audio', 'lyric', 'lyrics', 'video', 'hd', '4k',
            'ft', 'feat', 'full', 'track', 'ver', 'version', 'music', 'vietsub', 'engsub',
            'remix', 'bootleg', 'cover', 'live', 'acoustic', 'ost', 'karaoke',
            '公式', '歌詞', '中字', '가사', '뮤비', '자막'
        }

        def get_latin_tokens(s: str) -> set:
            folded = self._fold_latin(s)
            return {w for w in re.findall(r'[a-z0-9]+', folded) if len(w) >= 2 and w not in stop_words}

        def get_non_latin_tokens(s: str) -> set:
            s_low = s.lower()
            toks = set()
            for run in self._OTHER_NON_LATIN_RE.findall(s_low):
                if run not in stop_words:
                    toks.add(run)
            for run in self._CJK_IDEO_KANA_RE.findall(s_low):
                if run in stop_words:
                    continue
                toks.add(run)
                if len(run) >= 2:
                    for i in range(len(run) - 1):
                        bg = run[i:i + 2]
                        if bg not in stop_words:
                            toks.add(bg)
            return toks

        # Build candidate variants of res_title (core without parenthetical tags + non-noise parenthetical subtitles like '(봄날)')
        res_variants = []
        res_core = self.clean_title(res_title)
        if res_core:
            res_variants.append(res_core)
        for paren in re.findall(r'[\(\[（]([^)\]）]{1,50})[\)\]）]', res_title):
            p_low = paren.strip().lower()
            if p_low and not self._LENT_BRACKET_NOISE_RE.search(p_low) and not re.search(r'\b(feat|ft|remix|bootleg|paused|合作)\b', p_low):
                pc = self.clean_title(paren)
                if pc and pc not in res_variants:
                    res_variants.append(pc)
        if res_title.strip() and res_title.strip() not in res_variants:
            res_variants.append(res_title.strip())

        # Build requested song candidates (extracted song-title segments first, then full title)
        req_segs = self._extract_song_segments(req_title, req_artist)
        req_cands = list(req_segs)
        # Also include any non-noise parenthetical subtitle from req_title (e.g. 'Spring Day' in '봄날 (Spring Day)')
        for paren in re.findall(r'[\(\[（]([^)\]）]{2,50})[\)\]）]', req_title):
            p_low = paren.strip().lower()
            if p_low and not self._LENT_BRACKET_NOISE_RE.search(p_low) and not self._is_artist_part(paren, self._normalize_artist(req_artist)):
                pc = self.clean_title(paren)
                if pc and pc not in req_cands:
                    req_cands.append(pc)
        req_full_clean = self.clean_title(req_title)
        if req_full_clean and req_full_clean not in req_cands:
            req_cands.append(req_full_clean)

        # Check each (res_variant, req_candidate) pair (OpenCC normalized for Traditional/Simplified Chinese)
        req_title_t2s = _convert_t2s(req_title)
        req_all_nl = get_non_latin_tokens(req_title_t2s)
        req_title_low = req_title_t2s.lower()
        parsed_req = parse_track_metadata(req_title, req_artist)
        if parsed_req.title and parsed_req.title not in req_cands:
            req_cands.insert(0, parsed_req.title)
        for rv in res_variants:
            rv_t2s = _convert_t2s(rv)
            rv_nl = get_non_latin_tokens(rv_t2s)
            if rv_nl:
                # CJK / Korean / Thai / Cyrillic matching
                if req_all_nl:
                    cjk_runs = [r for r in self._CJK_IDEO_KANA_RE.findall(rv_t2s) if r.lower() not in stop_words]
                    other_runs = [r for r in self._OTHER_NON_LATIN_RE.findall(rv_t2s.lower()) if r not in stop_words]

                    # Prevent partial CJK title collisions (e.g. 'ラブ・ドラマティック' matching '小野大輔 - ドラマティック'):
                    # every meaningful multi-char CJK/Kana/Hangul run in the returned title must match req_title!
                    runs_ok = True
                    for r in cjk_runs:
                        if len(r) < 2:
                            continue
                        if r in req_title_t2s:
                            continue
                        if len(r) == 2:
                            runs_ok = False
                            break
                        r_bgs = {r[i:i + 2] for i in range(len(r) - 1)}
                        min_bg = 0.85 if self._PURE_KANA_RE.match(r) else 0.60
                        if not r_bgs or (len(r_bgs & req_all_nl) / len(r_bgs)) < min_bg:
                            runs_ok = False
                            break

                    if runs_ok and other_runs:
                        for r in other_runs:
                            if len(r) >= 2 and r not in req_title_low:
                                runs_ok = False
                                break

                    if runs_ok:
                        nl_overlap = rv_nl & req_all_nl
                        if nl_overlap and (len(nl_overlap) / len(rv_nl)) >= 0.50:
                            return True
                        if len(cjk_runs) == 1 and len(cjk_runs[0]) >= 2 and cjk_runs[0] in req_title_t2s:
                            return True
                        if len(other_runs) == 1 and len(other_runs[0]) >= 2 and other_runs[0] in req_title_low:
                            return True

            rv_lat = get_latin_tokens(rv)
            if not rv_lat:
                continue

            for rc in req_cands:
                rc_lat = get_latin_tokens(rc)
                if not rc_lat:
                    continue
                overlap = rv_lat & rc_lat
                if overlap:
                    if len(rv_lat) == 1:
                        only_w = next(iter(rv_lat))
                        if rv_lat == rc_lat:
                            return True
                        if only_w not in self._GENERIC_SINGLE_WORDS and len(rc_lat) <= 2:
                            return True
                    else:
                        # Multi-word Latin/Vietnamese song title: MUST match >= 2 words AND >= 65% of returned title!
                        res_cov = len(overlap) / len(rv_lat)
                        req_cov = len(overlap) / len(rc_lat)
                        if len(overlap) >= 2 and res_cov >= 0.65 and (req_cov >= 0.45 or res_cov >= 0.85):
                            return True
                # Fuzzy Unicode fallback via rapidfuzz for slight typos / spacing differences (e.g. 'Billy 100' vs 'Billy100')
                if len(rv_lat) >= 2 and len(rc_lat) >= 2 and fuzzy_text_similarity(rv, rc) >= 84.0:
                    return True

        return False

    def get_search_candidates(self, title: str, artist: str = "", ytdlp_meta: Optional[Dict[str, Any]] = None) -> list:
        candidates = []
        parsed = parse_track_metadata(title, artist, ytdlp_meta=ytdlp_meta)
        clean_t = self.clean_title(title)
        chan_clean, _ = _clean_channel_artist(artist)
        norm_a = self._normalize_artist(chan_clean) if chan_clean else ""

        def _add(c: str):
            c = re.sub(r'^[-\|\:\+&·•—–｜：／\/\s]+|[-\|\:\+&·•—–｜：／\/\s]+$', '', (c or ""))
            c = re.sub(r'\s+', ' ', c).strip()
            if c and len(c) >= 1 and not self._is_artist_part(c, norm_a) and c not in candidates:
                candidates.append(c)

        # 0. Structured parsed 'Title PrimaryArtist' first (handles 'gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music'!)
        if parsed.title:
            if parsed.primary_artist:
                _add(f"{parsed.title} {parsed.primary_artist}")
            if len(parsed.artists) >= 2:
                _add(f"{parsed.title} {' '.join(parsed.artists[:2])}")
            _add(parsed.title)

        parts = self._split_title_segments(clean_t)
        song_segs = self._extract_song_segments(title, chan_clean)
        full_norm = re.sub(r'\s*[|｜：]\s*', ' ', clean_t)
        full_norm = re.sub(r'\s+[-–—]\s+', ' ', full_norm).strip()

        artist_in_title = any(self._is_artist_part(p, norm_a) for p in parts)

        if len(parts) >= 2 and not artist_in_title:
            _add(full_norm)

        if norm_a:
            for seg in song_segs:
                _add(f"{seg} {norm_a}")

        _add(full_norm)
        for seg in song_segs:
            _add(seg)

        return candidates

    def _score_lyric_lines(self, parsed_lines: list, has_real_sync: bool, item_dur: float, target_dur: float,
                           req_title: str, req_artist: str, res_title: str, res_artist: str,
                           parsed_track: Optional[ParsedTrack] = None) -> float:
        """Scores a candidate lyric entry by sync quality, Unicode/rapidfuzz title+artist similarity, duration & last-timestamp check."""
        pt = parsed_track or parse_track_metadata(req_title, req_artist)
        score = 0.0
        if has_real_sync and len(parsed_lines) >= 5:
            score += 1000.0
        elif has_real_sync:
            score += 300.0

        # Fuzzy Unicode title similarity bonus (rapidfuzz + OpenCC + diacritic folding)
        t_sim = fuzzy_text_similarity(pt.title or req_title, res_title)
        score += (t_sim - 50.0) * 4.5

        # Strong artist / featured artist verification against parsed artists (excluding record labels)
        artist_matched, has_title_artist, art_hits = self._check_artist_match(req_title, req_artist, res_title, res_artist)
        if artist_matched:
            score += 550.0 + min(220.0, art_hits * 70.0)
        elif has_title_artist:
            score -= 480.0

        # Version tag alignment (Solo Version, Acoustic, Live, Lofi, Remix, Demo...)
        score += self._version_match_score(req_title, res_title)

        # Strict duration alignment (wider grace for MVs and tempo-adapted Remix -> Original matches)
        _, dur_delta = score_candidate_duration(
            item_dur, target_dur, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
        )
        score += dur_delta

        # Last LRC timestamp validation against track duration
        if has_real_sync and parsed_lines:
            _, ts_delta = validate_lrc_last_timestamp(
                parsed_lines, target_dur, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
            )
            score += ts_delta

        # Anti-fragmentation & line completeness score
        if parsed_lines:
            n = len(parsed_lines)
            frag_count = 0
            dangling_comma_count = 0
            for ln in parsed_lines:
                t = (ln.get("text") or "").strip()
                non_ws = re.sub(r'\s+', '', t)
                if len(non_ws) <= 5:
                    frag_count += 1
                if t.endswith(("、", ",", "，")):
                    dangling_comma_count += 1
            frag_ratio = frag_count / max(1, n)
            comma_ratio = dangling_comma_count / max(1, n)
            score -= frag_ratio * 130.0
            score -= comma_ratio * 160.0
            if 12 <= n <= 100 and frag_ratio < 0.25:
                score += 65.0

        return score

    def _apply_auto_intro_offset(self, data: dict, video_duration: float) -> dict:
        """
        Detects trimmed-intro YouTube videos (e.g. 3:35 Vietsub vs 5:03 official album LRC)
        where the synced LRC's final vocal line extends past the video's total duration,
        and computes an automatic sync_offset so lyrics start right on cue.
        """
        if not data or not data.get("has_real_timestamps") or not video_duration or video_duration <= 30.0:
            return data
        lines = data.get("lines") or []
        if len(lines) < 5:
            return data

        t_first = float(lines[0]["time"])
        t_last = float(lines[-1]["time"])
        data["track_duration"] = round(float(video_duration), 1)

        # Only trigger when mathematically proven intro was trimmed:
        # LRC vocals run past the end of the video AND LRC has a long instrumental intro (> 22s).
        if t_last > (video_duration - 2.0) and t_first > 22.0:
            overflow = t_last - (video_duration - 12.0)
            est_offset = min(t_first - 10.0, max(overflow, t_first - 14.0))
            if est_offset >= 5.0:
                data["sync_offset"] = round(est_offset, 2)
                data["auto_sync_offset"] = True
                print(
                    f"[LyricsProvider] Auto intro-trim offset +{est_offset:.2f}s "
                    f"(video={video_duration:.1f}s, LRC t0={t_first:.1f}s..t_last={t_last:.1f}s)"
                )
        return data

    @staticmethod
    def _build_top_candidates(pool: List[Dict[str, Any]], target_dur: float, limit: int = 5) -> List[Dict[str, Any]]:
        """Deduplicates and sorts collected candidates by quality score, returning up to `limit` clean entries."""
        if not pool:
            return []
        ranked = sorted(
            pool,
            key=lambda x: (
                1 if x.get("has_real_timestamps") else 0,
                float(x.get("confidence", 0.0)),
                float(x.get("_score", 0.0)),
            ),
            reverse=True,
        )
        out: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for item in ranked:
            lines = item.get("lines") or []
            if not lines:
                continue
            src = str(item.get("source") or "Unknown")
            t = str(item.get("title") or "")
            a = str(item.get("artist") or "")
            sd = float(item.get("source_duration") or 0.0)
            sig = f"{src}|{normalize_unicode_text(t)}|{normalize_unicode_text(a)}|{int(round(sd / 3.0))}|{bool(item.get('has_real_timestamps'))}"
            if sig in seen:
                continue
            seen.add(sig)
            dur_diff = round(sd - float(target_dur), 1) if (target_dur > 30.0 and sd > 30.0) else None
            out.append({
                "title": t,
                "artist": a,
                "source": src,
                "source_duration": round(sd, 1) if sd > 0 else 0.0,
                "dur_diff": dur_diff,
                "confidence": round(float(item.get("confidence", 0.0)), 3),
                "synced": bool(item.get("synced", True)),
                "has_real_timestamps": bool(item.get("has_real_timestamps", False)),
                "preview": build_candidate_preview(lines, max_lines=4),
                "lines": lines,
                "raw_lrc": item.get("raw_lrc") or "",
            })
            if len(out) >= limit:
                break
        return out

    def fetch_lyrics(
        self,
        title: str,
        artist: str = "",
        duration: float = 0.0,
        video_id: str = "",
        ytdlp_meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        if not title:
            return None

        parsed = parse_track_metadata(title, artist, ytdlp_meta=ytdlp_meta)
        clean_t = self.clean_title(title)
        clean_a = (artist or "").strip()
        eff_artist = parsed.artist_display or clean_a
        exact_title_query = parsed.title or clean_t
        exact_artist_query = parsed.primary_artist or _clean_channel_artist(clean_a)[0]

        # 1. Stable cache lookup: video_id -> track+artist+duration -> legacy fallback
        if self.cache:
            cached_data = None
            if hasattr(self.cache, "get_stable"):
                cached_data = self.cache.get_stable(
                    video_id=video_id,
                    track=parsed.title or clean_t,
                    artist=eff_artist,
                    duration=duration,
                    legacy_title=title,
                    legacy_artist=clean_a,
                )
            else:
                cached_data = self.cache.get(title, clean_a)

            if cached_data and cached_data.get("lines"):
                # Pinned user choices ALWAYS win without auto-revalidation overrides!
                if cached_data.get("pinned"):
                    print(f"[LyricsProvider] Loaded PINNED lyrics from cache: {parsed.title or clean_t}")
                    return cached_data

                src = str(cached_data.get("source") or "")
                is_manual = ("Manual" in src) or ("Custom" in src)
                cached_dur = float(cached_data.get("track_duration") or 0.0)
                cached_src_dur = float(cached_data.get("source_duration") or 0.0)
                cached_lines = cached_data.get("lines") or []
                dur_changed = (duration > 30.0 and cached_dur > 30.0 and abs(duration - cached_dur) > 10.0)
                legacy_mv_mismatch = (
                    (not is_manual)
                    and (not cached_data.get("_best_dur_checked", False))
                    and duration > 30.0
                    and (
                        (cached_src_dur > 30.0 and abs(cached_src_dur - duration) > 10.0)
                        or (cached_src_dur <= 0.0 and cached_lines and (duration - float(cached_lines[-1]["time"])) > 28.0)
                    )
                )
                cached_art_ok = True
                if not is_manual:
                    c_res_t = cached_data.get("title", "")
                    c_res_a = cached_data.get("artist", "")
                    if self._is_wrong_artist_mismatch(title, clean_a, c_res_t, c_res_a, duration, cached_src_dur):
                        cached_art_ok = False
                    else:
                        c_matched, c_has_title_art, _ = self._check_artist_match(title, clean_a, c_res_t, c_res_a)
                        if c_has_title_art and not c_matched:
                            cached_art_ok = False
                cached_title_ok = is_manual or self.is_valid_match(title, cached_data.get("title", ""), req_artist=clean_a)
                cached_script_ok = is_manual or self._is_lyric_script_compatible(title, cached_lines, artist_matched=cached_art_ok)
                req_is_remix = bool(re.search(r'(?i)\b(remix|bootleg|cover|live|lofi|slowed)\b', title or ""))
                cached_unwanted_remix = (not is_manual) and (
                    self._is_unwanted_instrumental_or_cover(title, str(cached_data.get("title") or ""))
                    or (
                        (not req_is_remix)
                        and bool(re.search(r'(?i)\b(remix|bootleg|cover|live|lofi|slowed)\b', str(cached_data.get("title") or "")))
                    )
                )
                if (
                    cached_title_ok
                    and cached_art_ok
                    and cached_script_ok
                    and (not cached_unwanted_remix)
                    and (not legacy_mv_mismatch)
                    and (is_manual or (cached_data.get("has_real_timestamps", False) and not dur_changed))
                ):
                    if "sync_offset" not in cached_data and duration > 30.0:
                        self._apply_auto_intro_offset(cached_data, duration)
                    # Migrate legacy cache entry into stable key automatically
                    if cached_data.get("cache_version", 1) < 2 and hasattr(self.cache, "set_stable"):
                        self.cache.set_stable(
                            cached_data,
                            video_id=video_id,
                            track=parsed.title or clean_t,
                            artist=eff_artist,
                            duration=duration,
                            pinned=is_manual,
                        )
                    print(f"[LyricsProvider] Loaded from cache: {parsed.title or clean_t}")
                    return cached_data

        candidates = self.get_search_candidates(title, artist, ytdlp_meta=ytdlp_meta)
        print(
            f"[LyricsProvider] Parsed title='{parsed.title}' artists={parsed.artists} "
            f"label='{parsed.label}' mv={parsed.is_mv} -> queries={candidates[:4]}"
        )

        is_intl = self._has_intl_script(title) or self._has_intl_script(artist)
        data = None
        plain_fallback = None
        cand_pool: List[Dict[str, Any]] = []

        def _dur_diff(d_item):
            if not d_item or duration <= 30.0:
                return 9999.0
            sd = float(d_item.get("source_duration") or 0.0)
            return abs(sd - duration) if sd > 30.0 else 9999.0

        def _search_best_lrclib(max_queries: int = 4):
            nonlocal plain_fallback
            best_lrc = None
            best_lrc_art = False
            best_lrc_diff = 9999.0
            best_lrc_score = -1e9

            def _consider(res_item):
                nonlocal best_lrc, best_lrc_art, best_lrc_diff, best_lrc_score
                if not res_item:
                    return
                r_art = bool(res_item.get("_artist_matched", False))
                r_diff = _dur_diff(res_item)
                r_sc = float(res_item.get("_score", 0.0))
                if best_lrc is None:
                    best_lrc, best_lrc_art, best_lrc_diff, best_lrc_score = res_item, r_art, r_diff, r_sc
                    return
                if best_lrc_art and not r_art:
                    return
                if r_art and not best_lrc_art:
                    best_lrc, best_lrc_art, best_lrc_diff, best_lrc_score = res_item, r_art, r_diff, r_sc
                    return
                if r_diff + 2.0 < best_lrc_diff or (abs(r_diff - best_lrc_diff) <= 2.0 and r_sc > best_lrc_score):
                    best_lrc, best_lrc_art, best_lrc_diff, best_lrc_score = res_item, r_art, r_diff, r_sc

            ex, pf = self._fetch_lrclib_exact(
                exact_title_query,
                exact_artist_query,
                duration=duration,
                require_synced=True,
                req_title=title,
                parsed_track=parsed,
                collector=cand_pool,
            )
            if pf and not plain_fallback:
                plain_fallback = pf
            _consider(ex)
            if best_lrc and best_lrc_art and (duration <= 30.0 or best_lrc_diff <= 5.0):
                return best_lrc

            for cand in candidates[:max(1, int(max_queries))]:
                res, pf = self._fetch_lrclib_search(
                    cand,
                    req_title=title,
                    req_artist=clean_a,
                    duration=duration,
                    require_synced=True,
                    parsed_track=parsed,
                    collector=cand_pool,
                )
                if pf and not plain_fallback:
                    plain_fallback = pf
                _consider(res)
                if best_lrc and best_lrc_art and (duration <= 30.0 or best_lrc_diff <= 5.0):
                    break
            return best_lrc

        def _pick_better_synced(cand_a, cand_b):
            if not cand_a:
                return cand_b
            if not cand_b:
                return cand_a
            a_art = bool(cand_a.get("_artist_matched", False))
            b_art = bool(cand_b.get("_artist_matched", False))
            if a_art and not b_art:
                return cand_a
            if b_art and not a_art:
                return cand_b
            a_diff = _dur_diff(cand_a)
            b_diff = _dur_diff(cand_b)
            if b_diff + 4.0 < a_diff:
                return cand_b
            if a_diff + 4.0 < b_diff:
                return cand_a
            return cand_b if float(cand_b.get("_score", 0.0)) > float(cand_a.get("_score", 0.0)) else cand_a

        if is_intl:
            lrc_data = _search_best_lrclib()
            lrc_strong = bool(
                lrc_data
                and lrc_data.get("_artist_matched", False)
                and (duration <= 30.0 or _dur_diff(lrc_data) <= 8.0)
            )
            ne_data = None
            if not lrc_strong:
                for cand in candidates[:3]:
                    ne_cand = self._fetch_netease_search(
                        cand,
                        req_title=title,
                        req_artist=clean_a,
                        duration=duration,
                        parsed_track=parsed,
                        collector=cand_pool,
                    )
                    ne_data = _pick_better_synced(ne_data, ne_cand)
                    if ne_data and ne_data.get("_artist_matched", False) and (duration <= 30.0 or _dur_diff(ne_data) <= 8.0):
                        break
            data = _pick_better_synced(lrc_data, ne_data)
            if not data:
                for cand in candidates[:3]:
                    z_res = self._fetch_zingmp3_search(
                        cand,
                        req_title=title,
                        req_artist=clean_a,
                        duration=duration,
                        parsed_track=parsed,
                        collector=cand_pool,
                    )
                    if z_res:
                        data = z_res
                        break
        else:
            zing_weak_fallback = None
            zing_dur_mismatch_fallback = None
            zing_max_fast_diff = 90.0 if parsed.is_tempo_variant else (15.0 if parsed.is_mv else 6.0)
            for cand in candidates[:3]:
                z_res = self._fetch_zingmp3_search(
                    cand,
                    req_title=title,
                    req_artist=clean_a,
                    duration=duration,
                    parsed_track=parsed,
                    collector=cand_pool,
                )
                if z_res:
                    is_art = bool(z_res.get("_artist_matched", False))
                    z_diff = _dur_diff(z_res)
                    if is_art:
                        if duration > 30.0 and z_diff > zing_max_fast_diff and z_diff < 9000.0:
                            if zing_dur_mismatch_fallback is None or z_diff < _dur_diff(zing_dur_mismatch_fallback):
                                zing_dur_mismatch_fallback = z_res
                            # Already found a strong artist-matched ZingMP3 hit; no need to re-query identical song 3 more times!
                            if float(z_res.get("confidence", 0.0)) >= 0.65:
                                break
                        else:
                            data = z_res
                            break
                    elif not zing_weak_fallback:
                        zing_weak_fallback = z_res

            if not data:
                lrc_res = _search_best_lrclib(max_queries=1 if zing_dur_mismatch_fallback else 3)
                if lrc_res:
                    if zing_dur_mismatch_fallback:
                        if _dur_diff(lrc_res) + 3.0 < _dur_diff(zing_dur_mismatch_fallback):
                            data = lrc_res
                        else:
                            data = zing_dur_mismatch_fallback
                    else:
                        data = lrc_res

            if not data and zing_dur_mismatch_fallback:
                data = zing_dur_mismatch_fallback

            if not data:
                for cand in candidates[:2]:
                    ne_cand = self._fetch_netease_search(
                        cand,
                        req_title=title,
                        req_artist=clean_a,
                        duration=duration,
                        parsed_track=parsed,
                        collector=cand_pool,
                    )
                    data = _pick_better_synced(data, ne_cand)
                    if data and data.get("_artist_matched", False):
                        break
            if not data and zing_weak_fallback:
                data = zing_weak_fallback

        if not data and plain_fallback:
            data = plain_fallback

        top_5 = self._build_top_candidates(cand_pool, duration, limit=5)

        if data:
            conf = float(data.get("confidence", 0.0))
            if conf <= 0.0:
                art_ok = bool(data.get("_artist_matched", False))
                _, has_exp_art, _ = self._check_artist_match(title, clean_a, data.get("title", ""), data.get("artist", ""))
                ts_ok, _ = validate_lrc_last_timestamp(
                    data.get("lines") or [], duration, is_mv=parsed.is_mv, allow_remix_fallback=parsed.is_tempo_variant
                )
                conf = compute_candidate_confidence(
                    parsed,
                    data.get("title", ""),
                    data.get("artist", ""),
                    float(data.get("source_duration") or 0.0),
                    duration,
                    bool(data.get("has_real_timestamps", False)),
                    art_ok,
                    has_exp_art,
                    ts_ok,
                    allow_remix_fallback=parsed.is_tempo_variant,
                )

            if conf < CONFIDENCE_THRESHOLD:
                print(
                    f"[LyricsProvider] Low confidence ({conf:.2f} < {CONFIDENCE_THRESHOLD}) for "
                    f"'{parsed.title}' -> '{data.get('title')}' ({data.get('artist')}); marking uncertain."
                )
                return {
                    "uncertain": True,
                    "synced": False,
                    "has_real_timestamps": False,
                    "confidence": conf,
                    "parsed_title": parsed.title,
                    "parsed_artists": list(parsed.artists),
                    "version_kind": parsed.version_kind,
                    "explicit_tempo_scale": parsed.explicit_tempo_scale,
                    "candidates": top_5,
                    "lines": [],
                }

            data.pop("_artist_matched", None)
            data.pop("_score", None)
            data["confidence"] = conf
            data["parsed_title"] = parsed.title
            data["parsed_artists"] = list(parsed.artists)
            data["version_kind"] = parsed.version_kind
            data["explicit_tempo_scale"] = parsed.explicit_tempo_scale
            cand_tags = self._extract_version_tags(str(data.get("title") or ""))
            data["remix_matched_original"] = bool(parsed.is_tempo_variant and not (cand_tags & {"remix", "speed"}))
            data["candidates"] = top_5
            if video_id:
                data["video_id"] = video_id
            if duration > 30.0:
                data["track_duration"] = round(float(duration), 1)
                data["_best_dur_checked"] = True
            if not parsed.is_tempo_variant:
                self._apply_auto_intro_offset(data, duration)
            if self.cache:
                # Save clean copy (omit heavy duplicate candidate lines from disk JSON)
                cache_copy = dict(data)
                cache_copy.pop("candidates", None)
                if hasattr(self.cache, "set_stable"):
                    self.cache.set_stable(
                        cache_copy,
                        video_id=video_id,
                        track=parsed.title or clean_t,
                        artist=eff_artist,
                        duration=duration,
                        pinned=False,
                    )
                else:
                    self.cache.set(title, clean_a, cache_copy)
            return data

        if top_5:
            return {
                "uncertain": True,
                "synced": False,
                "has_real_timestamps": False,
                "confidence": 0.0,
                "parsed_title": parsed.title,
                "parsed_artists": list(parsed.artists),
                "candidates": top_5,
                "lines": [],
            }
        return None

    def _fetch_zingmp3_search(
        self,
        query: str,
        req_title: str = "",
        req_artist: str = "",
        duration: float = 0.0,
        parsed_track: Optional[ParsedTrack] = None,
        collector: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        pt = parsed_track or parse_track_metadata(req_title, req_artist)
        try:
            url = f"https://ac.zingmp3.vn/v1/web/ac-suggestions?query={urllib.parse.quote(query)}"
            resp = requests.get(url, headers=self.headers, timeout=5)
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("data", {}).get("items", [])
                valid_sugs = []
                req_title_low = (req_title or "").lower()
                req_is_remix = bool(re.search(r'(?i)\b(remix|bootleg|cover|live|lofi|slowed)\b', req_title_low))

                for item in items:
                    for sug in item.get("suggestions", []):
                        if sug.get("type") != 1:
                            continue
                        lyric_url = sug.get("lyricLink")
                        if not lyric_url:
                            continue
                        res_title = sug.get("title", "")
                        if req_title and not self.is_valid_match(req_title, res_title, req_artist=req_artist):
                            continue

                        artists = ", ".join([a.get("name", "") for a in sug.get("artists", []) if a.get("name")])
                        sug_dur = float(sug.get("duration") or 0.0)
                        if self._is_unwanted_instrumental_or_cover(req_title, res_title):
                            continue
                        if self._is_wrong_artist_mismatch(req_title, req_artist, res_title, artists, duration, sug_dur):
                            continue

                        dur_ok, dur_delta = score_candidate_duration(
                            sug_dur, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                        )
                        if not dur_ok:
                            continue

                        score = dur_delta + (fuzzy_text_similarity(pt.title or req_title, res_title) - 50.0) * 3.0
                        artist_matched, has_exp_art, art_hits = self._check_artist_match(req_title, req_artist, res_title, artists)
                        req_title_f = self._fold_latin(req_title)
                        if artist_matched:
                            score += 220.0 + min(80.0, art_hits * 25.0)

                        if not artist_matched and req_title:
                            res_words = set(re.findall(r'[a-z0-9]{2,}', self._fold_latin(self.clean_title(res_title))))
                            req_words = set(re.findall(r'[a-z0-9]{2,}', req_title_f))
                            if res_words and (res_words - req_words):
                                continue

                        sug_is_remix = bool(re.search(r'(?i)\b(remix|bootleg|cover|live|lofi|slowed)\b', res_title))
                        if sug_is_remix and not req_is_remix:
                            continue

                        score += self._version_match_score(req_title, res_title)
                        if "solo" in self._extract_version_tags(req_title):
                            if len(sug.get("artists", [])) == 1:
                                score += 60.0
                            elif len(sug.get("artists", [])) > 1:
                                score -= 40.0

                        valid_sugs.append((score, artist_matched, has_exp_art, sug_dur, res_title, artists, lyric_url))

                valid_sugs.sort(key=lambda x: x[0], reverse=True)
                best_z = None
                for _, is_art_match, has_exp_art, sug_dur, res_title, artists, lyric_url in valid_sugs[:3]:
                    l_resp = requests.get(lyric_url, headers=self.headers, timeout=5)
                    if l_resp.status_code == 200 and l_resp.content:
                        lrc_text = l_resp.content.decode("utf-8", errors="replace").lstrip("\ufeff")
                        parsed_lines = self.parse_lrc(lrc_text)
                        if parsed_lines and self._is_lyric_script_compatible(req_title, parsed_lines, artist_matched=is_art_match):
                            ts_ok, _ = validate_lrc_last_timestamp(
                                parsed_lines, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                            )
                            if not ts_ok:
                                continue
                            sc = self._score_lyric_lines(
                                parsed_lines, True, sug_dur, duration,
                                req_title, req_artist, res_title, artists, parsed_track=pt
                            )
                            conf = compute_candidate_confidence(
                                pt, res_title, artists, sug_dur, duration, True, is_art_match, has_exp_art, ts_ok,
                                allow_remix_fallback=pt.is_tempo_variant,
                            )
                            entry = {
                                "title": res_title,
                                "artist": artists,
                                "synced": True,
                                "has_real_timestamps": True,
                                "source_duration": round(float(sug_dur), 1) if sug_dur > 0 else 0.0,
                                "lines": parsed_lines,
                                "raw_lrc": lrc_text,
                                "source": "ZingMP3",
                                "_artist_matched": is_art_match,
                                "_score": sc,
                                "confidence": conf,
                            }
                            if collector is not None:
                                collector.append(entry)
                            if best_z is None or sc > float(best_z.get("_score", -1e9)):
                                best_z = entry
                            if is_art_match and (duration <= 30.0 or (sug_dur > 30.0 and abs(sug_dur - duration) <= 5.0)):
                                break
                return best_z
        except Exception as e:
            print(f"[ZingMP3 Error] {e}")
        return None

    def _fetch_lrclib_exact(
        self,
        title: str,
        artist: str,
        duration: float = 0.0,
        require_synced: bool = False,
        req_title: str = "",
        parsed_track: Optional[ParsedTrack] = None,
        collector: Optional[List[Dict[str, Any]]] = None,
    ):
        """Queries LRCLIB /api/get passing duration when known. Returns (synced_result_or_none, plain_fallback_or_none)."""
        pt = parsed_track or parse_track_metadata(req_title or title, artist)
        try:
            params: Dict[str, Any] = {"track_name": title}
            if artist:
                params["artist_name"] = artist
            # Skip strict duration param on Remix / Speed-Up / Slowed so LRCLIB returns the clean standard original!
            if duration and duration > 30.0 and not pt.is_tempo_variant:
                params["duration"] = int(round(float(duration)))

            url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
            resp = requests.get(url, headers=self.headers, timeout=5)
            # For Official MVs (where intro/outro makes duration differ from studio), retry once without duration on 404
            if resp.status_code == 404 and "duration" in params and (pt.is_mv or pt.is_tempo_variant):
                params.pop("duration", None)
                url = f"https://lrclib.net/api/get?{urllib.parse.urlencode(params)}"
                resp = requests.get(url, headers=self.headers, timeout=5)

            if resp.status_code == 200:
                res = resp.json()
                synced = res.get("syncedLyrics")
                plain = res.get("plainLyrics")
                res_dur = float(res.get("duration") or 0.0)
                dur_val = duration if (duration and duration > 30.0) else (res_dur or 210.0)
                check_t = req_title or title
                res_t = res.get("trackName", title)
                res_a = res.get("artistName", artist)
                if self._is_unwanted_instrumental_or_cover(check_t, res_t):
                    return None, None
                if self._is_wrong_artist_mismatch(check_t, artist, res_t, res_a, duration, res_dur):
                    return None, None
                dur_ok, _ = score_candidate_duration(
                    res_dur, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                )
                if not dur_ok:
                    return None, None
                ex_art_ok, has_exp_art, _ = self._check_artist_match(check_t, artist, res_t, res_a)
                if synced:
                    parsed_lines = self.parse_lrc(synced, duration=dur_val)
                    if parsed_lines and self._is_lyric_script_compatible(check_t, parsed_lines, artist_matched=ex_art_ok):
                        ts_ok, _ = validate_lrc_last_timestamp(
                            parsed_lines, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                        )
                        if ts_ok:
                            sc = self._score_lyric_lines(
                                parsed_lines, True, res_dur, duration,
                                check_t, artist, res_t, res_a, parsed_track=pt
                            )
                            conf = compute_candidate_confidence(
                                pt, res_t, res_a, res_dur, duration, True, ex_art_ok, has_exp_art, ts_ok,
                                allow_remix_fallback=pt.is_tempo_variant,
                            )
                            synced_dict = {
                                "title": res_t,
                                "artist": res_a,
                                "synced": True,
                                "has_real_timestamps": True,
                                "source_duration": round(float(res_dur), 1) if res_dur > 0 else 0.0,
                                "lines": parsed_lines,
                                "raw_lrc": synced,
                                "source": "LRCLIB Exact",
                                "_artist_matched": ex_art_ok,
                                "_score": sc,
                                "confidence": conf,
                            }
                            if collector is not None:
                                collector.append(synced_dict)
                            if (not pt.is_tempo_variant) and duration > 30.0 and res_dur > 30.0 and abs(res_dur - duration) > 6.0:
                                return None, synced_dict
                            return synced_dict, None
                if plain:
                    parsed_lines = self.parse_lrc(plain, duration=dur_val)
                    if parsed_lines and self._is_lyric_script_compatible(check_t, parsed_lines, artist_matched=ex_art_ok):
                        conf = compute_candidate_confidence(
                            pt, res_t, res_a, res_dur, duration, False, ex_art_ok, has_exp_art, True
                        )
                        plain_dict = {
                            "title": res_t,
                            "artist": res_a,
                            "synced": True,
                            "has_real_timestamps": False,
                            "source_duration": round(float(res_dur), 1) if res_dur > 0 else 0.0,
                            "plain": plain,
                            "lines": parsed_lines,
                            "source": "LRCLIB Exact (Plain)",
                            "_artist_matched": ex_art_ok,
                            "_score": self._score_lyric_lines(
                                parsed_lines, False, res_dur, duration, check_t, artist, res_t, res_a, parsed_track=pt
                            ),
                            "confidence": conf,
                        }
                        if collector is not None:
                            collector.append(plain_dict)
                        return (None if require_synced else plain_dict), plain_dict
        except Exception as e:
            print(f"[LRCLIB Exact Error] {e}")
        return None, None

    def _fetch_lrclib_search(
        self,
        query: str,
        req_title: str = "",
        req_artist: str = "",
        duration: float = 0.0,
        require_synced: bool = False,
        parsed_track: Optional[ParsedTrack] = None,
        collector: Optional[List[Dict[str, Any]]] = None,
    ):
        """Evaluates ALL valid LRCLIB matches, filtering invalid durations/timestamps and populating collector."""
        pt = parsed_track or parse_track_metadata(req_title, req_artist)
        best_synced = None
        best_synced_score = -1e9
        best_plain = None
        best_plain_score = -1e9

        try:
            url = f"https://lrclib.net/api/search?q={urllib.parse.quote(query)}"
            resp = requests.get(url, headers=self.headers, timeout=5)
            if resp.status_code == 200:
                results = resp.json()
                if isinstance(results, list) and len(results) > 0:
                    for item in results:
                        res_t = item.get("trackName", "")
                        res_a = item.get("artistName", "")
                        item_dur = float(item.get("duration") or 0.0)
                        if req_title and not self.is_valid_match(req_title, res_t, req_artist=req_artist):
                            continue
                        if self._is_unwanted_instrumental_or_cover(req_title, res_t):
                            continue
                        if self._is_wrong_artist_mismatch(req_title, req_artist, res_t, res_a, duration, item_dur):
                            continue
                        dur_ok, _ = score_candidate_duration(
                            item_dur, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                        )
                        if not dur_ok:
                            continue

                        dur_for_parse = duration if (duration and duration > 30.0) else (item_dur or 210.0)
                        art_ok, has_exp_art, _ = self._check_artist_match(req_title, req_artist, res_t, res_a)

                        synced = item.get("syncedLyrics")
                        if synced:
                            parsed_lines = self.parse_lrc(synced, duration=dur_for_parse)
                            if parsed_lines and self._is_lyric_script_compatible(req_title, parsed_lines, artist_matched=art_ok):
                                ts_ok, _ = validate_lrc_last_timestamp(
                                    parsed_lines, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                                )
                                if not ts_ok:
                                    continue
                                sc = self._score_lyric_lines(
                                    parsed_lines, True, item_dur, duration,
                                    req_title, req_artist, res_t, res_a, parsed_track=pt
                                )
                                conf = compute_candidate_confidence(
                                    pt, res_t, res_a, item_dur, duration, True, art_ok, has_exp_art, ts_ok,
                                    allow_remix_fallback=pt.is_tempo_variant,
                                )
                                cand_entry = {
                                    "title": res_t,
                                    "artist": res_a,
                                    "synced": True,
                                    "has_real_timestamps": True,
                                    "source_duration": round(float(item_dur), 1) if item_dur > 0 else 0.0,
                                    "lines": parsed_lines,
                                    "raw_lrc": synced,
                                    "source": "LRCLIB Search",
                                    "_artist_matched": art_ok,
                                    "_score": sc,
                                    "confidence": conf,
                                }
                                if collector is not None:
                                    collector.append(cand_entry)
                                if sc > best_synced_score:
                                    best_synced_score = sc
                                    best_synced = cand_entry
                                continue

                        plain = item.get("plainLyrics")
                        if plain:
                            parsed_lines = self.parse_lrc(plain, duration=dur_for_parse)
                            if parsed_lines and self._is_lyric_script_compatible(req_title, parsed_lines, artist_matched=art_ok):
                                sc = self._score_lyric_lines(
                                    parsed_lines, False, item_dur, duration,
                                    req_title, req_artist, res_t, res_a, parsed_track=pt
                                )
                                conf = compute_candidate_confidence(
                                    pt, res_t, res_a, item_dur, duration, False, art_ok, has_exp_art, True
                                )
                                plain_entry = {
                                    "title": res_t,
                                    "artist": res_a,
                                    "synced": True,
                                    "has_real_timestamps": False,
                                    "source_duration": round(float(item_dur), 1) if item_dur > 0 else 0.0,
                                    "plain": plain,
                                    "lines": parsed_lines,
                                    "source": "LRCLIB Search (Plain)",
                                    "_artist_matched": art_ok,
                                    "_score": sc,
                                    "confidence": conf,
                                }
                                if collector is not None:
                                    collector.append(plain_entry)
                                if sc > best_plain_score:
                                    best_plain_score = sc
                                    best_plain = plain_entry
        except Exception as e:
            print(f"[LRCLIB Search Error] {e}")

        if best_synced:
            return best_synced, best_plain
        return (None if require_synced else best_plain), best_plain

    def _fetch_netease_search(
        self,
        query: str,
        req_title: str = "",
        req_artist: str = "",
        duration: float = 0.0,
        parsed_track: Optional[ParsedTrack] = None,
        collector: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Evaluates valid NetEase matches ranked by artist, duration, last-timestamp & fuzzy quality."""
        pt = parsed_track or parse_track_metadata(req_title, req_artist)
        try:
            netease_headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
                "Referer": "https://music.163.com/"
            }
            resp = requests.post(
                "https://music.163.com/api/cloudsearch/pc",
                data={"s": query, "type": 1, "limit": 8, "offset": 0},
                headers=netease_headers,
                timeout=5
            )
            if resp.status_code == 200:
                res = resp.json()
                if not isinstance(res, dict) or not isinstance(res.get("result"), dict):
                    return None
                songs = res["result"].get("songs") or []
                ranked_songs = []
                for song in songs:
                    if not isinstance(song, dict):
                        continue
                    song_id = song.get("id")
                    song_name = song.get("name", "")
                    if not song_id or (req_title and not self.is_valid_match(req_title, song_name, req_artist=req_artist)):
                        continue
                    if self._is_unwanted_instrumental_or_cover(req_title, song_name):
                        continue

                    ar_list = song.get("ar") or song.get("artists") or []
                    artists = ", ".join([a.get("name", "") for a in ar_list if isinstance(a, dict) and a.get("name")])
                    item_dur = float((song.get("dt") or song.get("duration") or 0) / 1000.0)
                    if self._is_wrong_artist_mismatch(req_title, req_artist, song_name, artists, duration, item_dur):
                        continue
                    dur_ok, dur_delta = score_candidate_duration(
                        item_dur, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                    )
                    if not dur_ok:
                        continue

                    art_ok, has_exp_art, art_hits = self._check_artist_match(req_title, req_artist, song_name, artists)
                    pre_score = (500.0 + art_hits * 50.0) if art_ok else 0.0
                    pre_score += self._version_match_score(req_title, song_name) + dur_delta
                    ranked_songs.append((pre_score, art_ok, has_exp_art, item_dur, song_id, song_name, artists))

                ranked_songs.sort(key=lambda x: x[0], reverse=True)
                best_ne = None
                best_ne_score = -1e9
                for _, art_ok, has_exp_art, item_dur, song_id, song_name, artists in ranked_songs[:4]:
                    lyric_url = f"https://music.163.com/api/song/lyric?os=pc&id={song_id}&lv=-1&kv=-1&tv=-1"
                    l_resp = requests.get(lyric_url, headers=netease_headers, timeout=5)
                    if l_resp.status_code == 200:
                        l_data = l_resp.json()
                        if not isinstance(l_data, dict) or not isinstance(l_data.get("lrc"), dict):
                            continue
                        lrc_text = l_data["lrc"].get("lyric", "")
                        if lrc_text and "[" in lrc_text:
                            dur_for_parse = duration if (duration and duration > 30.0) else (item_dur or 210.0)
                            parsed_lines = self.parse_lrc(lrc_text, duration=dur_for_parse)
                            if parsed_lines and len(parsed_lines) >= 5 and self._is_lyric_script_compatible(req_title, parsed_lines, artist_matched=art_ok):
                                ts_ok, _ = validate_lrc_last_timestamp(
                                    parsed_lines, duration, is_mv=pt.is_mv, allow_remix_fallback=pt.is_tempo_variant
                                )
                                if not ts_ok:
                                    continue
                                sc = self._score_lyric_lines(
                                    parsed_lines, True, item_dur, duration,
                                    req_title, req_artist, song_name, artists, parsed_track=pt
                                )
                                conf = compute_candidate_confidence(
                                    pt, song_name, artists, item_dur, duration, True, art_ok, has_exp_art, ts_ok,
                                    allow_remix_fallback=pt.is_tempo_variant,
                                )
                                ne_entry = {
                                    "title": song_name,
                                    "artist": artists,
                                    "synced": True,
                                    "has_real_timestamps": True,
                                    "source_duration": round(float(item_dur), 1) if item_dur > 0 else 0.0,
                                    "lines": parsed_lines,
                                    "raw_lrc": lrc_text,
                                    "source": "NetEase",
                                    "_artist_matched": art_ok,
                                    "_score": sc,
                                    "confidence": conf,
                                }
                                if collector is not None:
                                    collector.append(ne_entry)
                                if sc > best_ne_score:
                                    best_ne_score = sc
                                    best_ne = ne_entry
                                    if art_ok and (duration <= 30.0 or (item_dur > 30.0 and abs(item_dur - duration) <= 5.0)):
                                        break
                return best_ne
        except Exception as e:
            print(f"[NetEase Error] {e}")
        return None

    def identify_by_opening_lyrics(
        self,
        opening_lines: Sequence[Tuple[float, str]],
        duration: float = 0.0,
        is_remix: bool = False,
        version_kind: str = "original",
    ) -> Optional[Dict[str, Any]]:
        """
        Identifies the standard original song & synced LRC directly from heard/extracted opening lyric lines
        [(video_t, text), ...]. Also returns exact matched `caption_anchors` [(video_t, lrc_t), ...]
        so RemixSyncEngine can immediately fit tempo_scale and intro offset!
        """
        if not opening_lines:
            return None

        # Pick up to 3 informative opening lyric phrases (>= 10 chars, >= 3 words)
        phrases = []
        seen_p = set()
        for _t, txt in opening_lines:
            clean_p = re.sub(r"\s+", " ", (txt or "")).strip()
            norm_p = normalize_unicode_text(clean_p)
            if len(norm_p) >= 10 and (len(norm_p.split()) >= 3 or self._has_intl_script(clean_p)):
                if norm_p not in seen_p:
                    seen_p.add(norm_p)
                    phrases.append(clean_p[:80])
            if len(phrases) >= 3:
                break
        if not phrases:
            return None

        best_entry: Optional[Dict[str, Any]] = None
        best_score = 0.0
        seen_ids: Set[str] = set()

        def _evaluate_candidate(title_c: str, artist_c: str, src_dur: float, lrc_text: str, source_name: str):
            nonlocal best_entry, best_score
            if not lrc_text or "[" not in lrc_text:
                return
            parsed_lines = self.parse_lrc(lrc_text, duration=src_dur or duration or 210.0)
            if not parsed_lines or len(parsed_lines) < 5:
                return
            match_sc, anchors = match_opening_lyrics_to_lrc(opening_lines, parsed_lines)
            if match_sc < 0.56 or not anchors:
                return
            # Slight bonus for clean standard originals (non-remix LRC) and realistic duration ratio
            bonus = 0.0
            if not (self._extract_version_tags(title_c) & {"remix", "speed", "cover", "live"}):
                bonus += 0.05
            if duration > 30.0 and src_dur > 30.0:
                ratio = duration / src_dur
                if 0.62 <= ratio <= 1.65:
                    bonus += 0.05
            total_sc = match_sc + bonus
            if total_sc > best_score:
                best_score = total_sc
                vk = version_kind if version_kind != "original" else ("remix" if is_remix else "original")
                best_entry = {
                    "title": title_c,
                    "artist": artist_c,
                    "synced": True,
                    "has_real_timestamps": True,
                    "source_duration": round(float(src_dur), 1) if src_dur > 0 else 0.0,
                    "track_duration": round(float(duration), 1) if duration > 0 else 0.0,
                    "lines": parsed_lines,
                    "raw_lrc": lrc_text,
                    "source": f"{source_name} (Opening Lyrics)",
                    "confidence": round(min(0.98, match_sc), 3),
                    "identified_by_opening_lyrics": True,
                    "caption_anchors": anchors,
                    "version_kind": vk,
                    "remix_matched_original": bool(vk != "original"),
                }

        # 1. Search LRCLIB with opening lyric phrases
        for phrase in phrases[:3]:
            try:
                url = f"https://lrclib.net/api/search?q={urllib.parse.quote(phrase)}"
                resp = requests.get(url, headers=self.headers, timeout=5)
                if resp.status_code != 200:
                    continue
                items = resp.json()
                if not isinstance(items, list):
                    continue
                for item in items[:8]:
                    if not isinstance(item, dict):
                        continue
                    cid = f"lrc_{item.get('id')}"
                    if cid in seen_ids:
                        continue
                    seen_ids.add(cid)
                    synced = (item.get("syncedLyrics") or "").strip()
                    if synced:
                        _evaluate_candidate(
                            str(item.get("trackName") or ""),
                            str(item.get("artistName") or ""),
                            float(item.get("duration") or 0.0),
                            synced,
                            "LRCLIB",
                        )
            except Exception:
                continue
            if best_score >= 0.85:
                break

        # 2. Search ZingMP3 if still not strongly matched (great for Vietnamese opening lyrics!)
        if best_score < 0.78:
            for phrase in phrases[:2]:
                try:
                    url = f"https://ac.zingmp3.vn/v1/web/ac-suggestions?query={urllib.parse.quote(phrase)}"
                    resp = requests.get(url, headers=self.headers, timeout=5)
                    if resp.status_code != 200:
                        continue
                    items = resp.json().get("data", {}).get("items", [])
                    checked = 0
                    for item in items:
                        for sug in item.get("suggestions", []):
                            if sug.get("type") != 1:
                                continue
                            lyric_url = (sug.get("lyricLink") or "").strip()
                            sid = f"zmp3_{sug.get('id')}"
                            if not lyric_url or sid in seen_ids:
                                continue
                            seen_ids.add(sid)
                            checked += 1
                            l_resp = requests.get(lyric_url, headers=self.headers, timeout=4)
                            if l_resp.status_code == 200 and l_resp.content:
                                lrc_txt = l_resp.content.decode("utf-8", errors="replace").lstrip("\ufeff")
                                artists = ", ".join(a.get("name", "") for a in (sug.get("artists") or []) if a.get("name"))
                                _evaluate_candidate(
                                    str(sug.get("title") or ""),
                                    artists,
                                    float(sug.get("duration") or 0.0),
                                    lrc_txt,
                                    "ZingMP3",
                                )
                            if checked >= 3 or best_score >= 0.85:
                                break
                        if checked >= 3 or best_score >= 0.85:
                            break
                except Exception:
                    continue

        return best_entry

    def search_custom(self, query: str):
        """Returns verified, well-ranked lyric candidates (with non-empty lyrics) from ZingMP3, LRCLIB, and NetEase."""
        results = []
        if not query:
            return results

        # Automatically resolve YouTube URL if passed as query
        yt_id = self.extract_youtube_id(query)
        if yt_id:
            yt_info = self.fetch_youtube_info(yt_id)
            if yt_info and yt_info.get("title"):
                query = yt_info["title"]

        # Build up to 4 DISTINCT high-signal queries (version-specific first, then broad title fallback; NEVER bare artist!)
        queries = []
        seen_q_norm = set()

        def _add_q(q_str: str):
            q_str = re.sub(r'\s+', ' ', (q_str or "")).strip()
            q_str = re.sub(r'^[-\|\:\s]+|[-\|\:\s]+$', '', q_str).strip()
            q_norm = re.sub(r'[^a-z0-9\u00c0-\u024f\u1e00-\u1eff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]+', ' ', q_str.lower()).strip()
            if q_str and q_norm and q_norm not in seen_q_norm:
                seen_q_norm.add(q_norm)
                queries.append(q_str)

        search_clean = self.clean_search_query(query)
        unwrapped = re.sub(r'[\(\[\{（［](.*?)[\)\]\}）］]', r' \1 ', search_clean)
        unwrapped = re.sub(r'\s*[|｜]\s*|\s+[-–—]\s+', ' ', unwrapped)

        # 1. Exact song segment + version tag (e.g. 'Forget Me Now Solo Version')
        ver_parts = re.split(r'\s+[-–—]\s+|\s*[|｜]\s*', search_clean)
        if len(ver_parts) >= 2:
            ver_parts_sorted = sorted(
                [p.strip() for p in ver_parts if p.strip()],
                key=lambda p: (1 if self._extract_version_tags(p) else 0, len(p.split()), len(p)),
                reverse=True
            )
            top_seg = re.sub(r'[\(\[\{（［](.*?)[\)\]\}）］]', r' \1 ', ver_parts_sorted[0])
            _add_q(top_seg)

        # 2. Full unwrapped query (artist + song + version)
        _add_q(unwrapped)

        # 3. Clean title without version tag (so other versions & tracks with unusual tags are STILL found!)
        cleaned_no_ver = re.sub(r'\s*[|｜]\s*|\s+[-–—]\s+', ' ', self.clean_title(query))
        _add_q(cleaned_no_ver)

        # 4. Primary song title segment alone (broadest fallback, never bare artist!)
        song_segs = self._extract_song_segments(query)
        if song_segs:
            best_seg = max(song_segs, key=lambda s: (len(s.split()), len(s)))
            _add_q(best_seg)
        _add_q(query.strip())

        seen_keys = set()
        seen_content = set()

        def _search_zing():
            for q in queries[:4]:
                try:
                    url = f"https://ac.zingmp3.vn/v1/web/ac-suggestions?query={urllib.parse.quote(q)}"
                    resp = requests.get(url, headers=self.headers, timeout=5)
                    if resp.status_code == 200:
                        data = resp.json()
                        items = data.get("data", {}).get("items", [])
                        for item in items:
                            for sug in item.get("suggestions", []):
                                if sug.get("type") != 1:
                                    continue
                                lyric_url = (sug.get("lyricLink") or "").strip()
                                # Skip songs that have NO lyric link on ZingMP3 (otherwise selecting them yields 0 lines!)
                                if not lyric_url or not lyric_url.startswith("http"):
                                    continue
                                title = sug.get("title", "")
                                artists = ", ".join([a.get("name", "") for a in sug.get("artists", []) if a.get("name")])
                                key = f"zmp3_{sug.get('id') or title}_{artists}"
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    results.append({
                                        "id": key,
                                        "trackName": title,
                                        "artistName": artists,
                                        "albumName": "ZingMP3",
                                        "duration": sug.get("duration", 210),
                                        "synced": True,
                                        "syncedLyrics": lyric_url,
                                        "plainLyrics": None,
                                        "source": "ZingMP3"
                                    })
                except Exception as e:
                    print(f"[ZingMP3 Custom Search Error] {e}")

        def _search_lrclib():
            for q in queries[:4]:
                try:
                    url = f"https://lrclib.net/api/search?q={urllib.parse.quote(q)}"
                    resp = requests.get(url, headers=self.headers, timeout=5)
                    if resp.status_code == 200:
                        raw_list = resp.json()
                        if not isinstance(raw_list, list):
                            continue
                        for item in raw_list:
                            synced_str = (item.get("syncedLyrics") or "").strip()
                            plain_str = (item.get("plainLyrics") or "").strip()
                            # Skip instrumental / empty LRCLIB rows with zero lyrics
                            if not synced_str and not plain_str:
                                continue
                            item_id = item.get("id")
                            key = f"lrclib_{item_id}"
                            # Deduplicate identical LRCLIB uploads (same title + duration + text fingerprint)
                            t_norm = (item.get("trackName") or "").strip().lower()
                            a_norm = (item.get("artistName") or "").strip().lower()
                            dur_bin = int(round(float(item.get("duration") or 0) / 3.0))
                            lrc_fp = re.sub(r'\s+', '', (synced_str or plain_str)[:90])
                            content_sig = f"lrc|{t_norm}|{a_norm}|{dur_bin}|{bool(synced_str)}|{lrc_fp}"
                            if key not in seen_keys and content_sig not in seen_content:
                                seen_keys.add(key)
                                seen_content.add(content_sig)
                                results.append({
                                    "id": key,
                                    "trackName": item.get("trackName"),
                                    "artistName": item.get("artistName"),
                                    "albumName": item.get("albumName"),
                                    "duration": item.get("duration"),
                                    "synced": bool(synced_str),
                                    "syncedLyrics": synced_str or None,
                                    "plainLyrics": plain_str or None,
                                    "source": "LRCLIB"
                                })
                except Exception as e:
                    print(f"[LRCLIB Custom Search Error] {e}")

        def _search_netease():
            for q in queries[:2]:
                try:
                    ne_headers = {
                        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                        "Referer": "https://music.163.com/"
                    }
                    resp = requests.post(
                        "https://music.163.com/api/cloudsearch/pc",
                        data={"s": q, "type": 1, "limit": 6, "offset": 0},
                        headers=ne_headers,
                        timeout=5
                    )
                    if resp.status_code != 200:
                        continue
                    songs = resp.json().get("result", {}).get("songs", [])
                    for song in songs[:5]:
                        sid = song.get("id")
                        key = f"netease_{sid}"
                        if not sid or key in seen_keys:
                            continue
                        l_resp = requests.get(
                            f"https://music.163.com/api/song/lyric?id={sid}&lv=1",
                            headers=ne_headers,
                            timeout=4
                        )
                        if l_resp.status_code != 200:
                            continue
                        lrc_str = (l_resp.json().get("lrc", {}).get("lyric") or "").strip()
                        if not lrc_str:
                            continue
                        parsed_check = self.parse_lrc(lrc_str)
                        if not parsed_check:
                            continue
                        seen_keys.add(key)
                        title = song.get("name", "")
                        artists = ", ".join([a.get("name", "") for a in (song.get("ar") or song.get("artists") or []) if a.get("name")])
                        dur_sec = (song.get("dt") or song.get("duration") or 0) / 1000.0
                        has_ts = bool(re.search(r'\[\d+:\d+', lrc_str))
                        results.append({
                            "id": key,
                            "trackName": title,
                            "artistName": artists,
                            "albumName": (song.get("al") or {}).get("name", "NetEase"),
                            "duration": dur_sec if dur_sec > 0 else 210,
                            "synced": has_ts,
                            "syncedLyrics": lrc_str if has_ts else None,
                            "plainLyrics": lrc_str if not has_ts else None,
                            "source": "NetEase"
                        })
                except Exception as e:
                    print(f"[NetEase Custom Search Error] {e}")

        if self._has_intl_script(query):
            _search_lrclib()
            _search_zing()
        else:
            _search_zing()
            _search_lrclib()

        # Fallback to NetEase if fewer than 3 TITLE-MATCHING synced results were found
        relevant_synced = sum(
            1 for r in results
            if r.get("synced") and self.is_valid_match(query, r.get("trackName") or "")
        )
        if relevant_synced < 3:
            _search_netease()

        # Rank by: (1) matches queried title, (2) version tag match (Solo/Remix/Acoustic/Demo), (3) synced first, (4) original order
        req_ver_tags = self._extract_version_tags(query)
        def _custom_rank(pair):
            idx, r = pair
            cand_title = r.get("trackName") or ""
            cand_artist = r.get("artistName") or ""
            title_ok = self.is_valid_match(query, cand_title)
            ver_score = self._version_match_score(query, cand_title)
            # Solo version prefers single-artist credit over multi-artist duet
            if "solo" in req_ver_tags:
                is_multi = any(sep in cand_artist for sep in (",", "&", "•", "ft.", "feat"))
                ver_score += (-40.0 if is_multi else 40.0)
            return (0 if title_ok else 1, -ver_score, 0 if r.get("synced") else 1, idx)

        results = [r for _, r in sorted(enumerate(results), key=_custom_rank)]
        return results
