use crate::cache::LyricsCache;
use once_cell::sync::Lazy;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use unicode_normalization::UnicodeNormalization;

pub const CONFIDENCE_THRESHOLD: f64 = 0.52;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WordTimestamp {
    pub time: f64,
    pub text: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LyricLine {
    pub time: f64,
    pub text: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub words: Option<Vec<WordTimestamp>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LyricCandidate {
    pub title: String,
    pub artist: String,
    pub source: String,
    pub source_duration: f64,
    pub dur_diff: Option<f64>,
    pub confidence: f64,
    pub synced: bool,
    pub has_real_timestamps: bool,
    pub preview: String,
    pub lines: Vec<LyricLine>,
    #[serde(default)]
    pub raw_lrc: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct LyricsResult {
    pub title: String,
    pub artist: String,
    pub source: String,
    pub synced: bool,
    pub has_real_timestamps: bool,
    #[serde(default)]
    pub uncertain: bool,
    #[serde(default)]
    pub pinned: bool,
    pub confidence: f64,
    #[serde(default)]
    pub source_duration: f64,
    #[serde(default)]
    pub track_duration: f64,
    #[serde(default)]
    pub sync_offset: f64,
    #[serde(default)]
    pub version_kind: String, // "original" | "remix" | "speed_up" | "slowed"
    #[serde(default)]
    pub explicit_tempo_scale: Option<f64>,
    #[serde(default)]
    pub remix_matched_original: bool,
    #[serde(default)]
    pub identified_by_opening_lyrics: bool,
    #[serde(default)]
    pub identified_by_fingerprint: bool,
    #[serde(default)]
    pub caption_anchors: Vec<(f64, f64)>,
    #[serde(default)]
    pub parsed_title: String,
    #[serde(default)]
    pub parsed_artists: Vec<String>,
    #[serde(default)]
    pub video_id: String,
    pub lines: Vec<LyricLine>,
    #[serde(default)]
    pub raw_lrc: String,
    #[serde(default)]
    pub candidates: Vec<LyricCandidate>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct YtDlpMeta {
    #[serde(default)]
    pub track: String,
    #[serde(default)]
    pub artist: String,
    #[serde(default)]
    pub album: String,
    #[serde(default)]
    pub description_track: String,
    #[serde(default)]
    pub description_artist: String,
    #[serde(default)]
    pub caption_url: String,
    #[serde(default)]
    pub caption_lang: String,
}

#[derive(Debug, Clone)]
#[allow(dead_code)]
pub struct ParsedTrack {
    pub title: String,
    pub artists: Vec<String>,
    pub album: String,
    pub label: String,
    pub is_mv: bool,
    pub from_structured_meta: bool,
    pub version_kind: String,
    pub explicit_tempo_scale: Option<f64>,
    pub remix_producer: String,
}

impl ParsedTrack {
    pub fn primary_artist(&self) -> &str {
        self.artists.first().map(|s| s.as_str()).unwrap_or("")
    }

    pub fn artist_display(&self) -> String {
        self.artists.join(", ")
    }

    pub fn is_tempo_variant(&self) -> bool {
        matches!(self.version_kind.as_str(), "remix" | "speed_up" | "slowed")
    }
}

static NON_ALNUM_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[^a-z0-9\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}\u{0400}-\u{04ff}]+").unwrap()
});
static WS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s+").unwrap());
static INTL_SCRIPT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}\u{0400}-\u{04ff}]").unwrap()
});
static VI_DIACRITIC_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]").unwrap()
});
static LABEL_CHANNEL_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:music|records|record|entertainment|ent\.?|media|channel|tv|studios?|productions?|network|labels?|publishing|distribution|sound|audio|vpop|kpop|jpop|cpop|vietsub|engsub|lyrics?|karaoke|playlist|radio|hub|vevo|1thek|lantis|smtown|pops|grammy|warner|universal|sony|monstercat|spinnin|ncs|nocopyrightsounds|hybe|mnet|kbs|sbs|mbc|colors)\b|nhạc|giải\s*trí|âm\s*nhạc|公式チャンネル|チャンネル)").unwrap()
});
static MV_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\bofficial\s*(?:music\s*)?video\b|\bofficial\s*mv\b|\bm/v\b|\bmv\b|\bpv\b|ミュージックビデオ|公式mv|뮤직비디오|官方mv)").unwrap()
});
static PURE_NOISE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\bofficial\s+music\s+video\b|\bofficial\s+lyrics?\s+video\b|\bofficial\s+video\b|\bofficial\s+mv\b|\bofficial\s+audio\b|\bofficial\s+visualizer\b|\bmusic\s+video\b|\blyrics?\s+video\b|\bvideo\s+lyrics?\b|\bperformance\s+video\b|\bvisualizer\b|\bfull\s+audio\b|\bfull\s+track\b|\bfull\s+ver\.?\b|\bshort\s+ver\.?\b|\btv\s+size\b|\bmv\s+official\b|\bmv\s+hd\b|\bmv\s+lyric\b|\bm/v\b|\bmv\b|\b4k\b|\b8k\b|\bhd\b|\bofficial\b|\baudio\b|\blyrics?\b|\bvietsub\b|\bengsub\b|\bkar(?:aoke)?\b|\bost\b|\bremastered\b|\bexplicit\b|\bclean\b|\bteaser\b|\bprod\.?\s*by\b.*$|ミュージックビデオ|公式mv|公式|歌詞付き|中日歌詞|中日字幕|中文字幕|動態歌詞|动态歌词|官方完整版|官方mv|官方版|完整版|高音質|高画質|纯享版|中字|歌詞|歌词|뮤직비디오|한글가사|뮤비|가사|자막)").unwrap()
});
static SPEED_UP_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:speed\s*up|sped\s*up|nightcore|fast\s*ver(?:sion)?)\b|tăng\s*tốc)").unwrap()
});
static SLOWED_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:slowed|daycore)\b|làm\s*chậm)").unwrap()
});
static REMIX_HINT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:remix|rmx|bootleg|cukak|orinn|vinahouse|edm|house|mashup|nonstop|bass\s*boost(?:ed)?|dj\b|club\s*mix|tiktok\s*remix|mew\s*amazing)\b|nhạc\s*remix|bản\s*remix|nhạc\s*sàn|bản\s*phối)").unwrap()
});
static EXPLICIT_SPEED_X_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)\b(0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b").unwrap()
});
static EXPLICIT_SPEED_PCT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:speed|tempo|nhanh|chậm|slow)\s*[:=]?\s*(\d{2,3})\s*%").unwrap()
});
static REMIX_STRIP_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:[a-z0-9\u{00c0}-\u{024f}\u{1e00}-\u{1eff}]{2,18}\s+)?(?:remix|rmx|bootleg|mashup)\b(?:\s+\d{4})?|\b(?:cukak|orinn|vinahouse|nonstop|nightcore|daycore|speed\s*up|sped\s*up|slowed(?:\s*(?:\+|&|and)\s*reverb)?|bass\s*boost(?:ed)?|tiktok\s*remix|fast\s*ver(?:sion)?|club\s*mix|deep\s*house|future\s*house|edm\s*mix)\b(?:\s+\d{4})?|\b(?:0\.[6-9]\d?|1\.[0-5]\d?)\s*x\b|\bdj\s+[a-z0-9\u{00c0}-\u{024f}\u{1e00}-\u{1eff}]{2,20}(?:\s+[a-z0-9\u{00c0}-\u{024f}\u{1e00}-\u{1eff}]{2,20})?\b|nhạc\s*remix|bản\s*remix|nhạc\s*sàn|tăng\s*tốc|làm\s*chậm)").unwrap()
});
static FEAT_SPLIT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)\s+(?:ft\.?|feat\.?|featuring|with)\s+|\s*[,;&、·・]\s*|\s+[xX×]\s+").unwrap()
});
static HAS_FEAT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:ft\.?|feat\.?|featuring)\b|,|\s+[xX×&]\s+|、)").unwrap()
});
static INLINE_FEAT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)\s*\b(?:ft\.?|feat\.?|featuring)\s+(.+)$").unwrap()
});
static INLINE_BY_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(.{2,80}?)\s+by\s+(.{2,60})$").unwrap()
});
static BY_PREFIX_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^by\s+(.+)$").unwrap()
});
static PAREN_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"[\(\[\{（［]([^)\]\}）］]*)[\)\]\}）］]").unwrap());
static LENT_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"【([^】]*)】").unwrap());
static CJK_QUOTE_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"[「『《〈]([^」』》〉]{1,60})[」』》〉]").unwrap());
static SEG_SPLIT_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s*[|｜]\s*|\s+[-–—]\s+").unwrap());
static TOPIC_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)\s*-\s*topic$").unwrap());
static LRC_TS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\[(\d+):(\d+)(?:[.:](\d+))?\]").unwrap());
static INLINE_TS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"<(\d+):(\d+)(?:[.:](\d+))?>").unwrap());
static LRC_OFFSET_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\[offset\s*:\s*([+-]?\d+)\s*\]$").unwrap());
static LRC_CREDIT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^\s*(?:(?:bài\s*hát|ca\s*sĩ|sáng\s*tác|thể\s*hiện|nhạc\s*sĩ|hòa\s*âm|phối\s*khí|lời\s*bài\s*hát|title|artist|album|composer|lyricist|arranger|producer|performed\s*by|written\s*by|produced\s*by|by|singer|vocal|lyrics\s*by|music\s*by)\s*[:：\-]|(?:作词|作詞|作曲|编曲|編曲|演唱|制作人|製作人|混音|监制|監製|词|詞|曲|歌|原唱|翻唱)\s*[:：]|[\u{266a}\u{266b}\*\-~=_•·\.]+$)").unwrap()
});
static AD_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:^advertisement$|\bquảng\s*cáo\b|\bsponsored\b|\bpodcast\b|\bhighlights?\b|\bgameplay\b|\bwalkthrough\b|\bstream\s*vod\b|\blivestream\b|\bnews\s*live\b|\btin\s*tức\b|\bthời\s*sự\b)").unwrap()
});
static DESC_SONG_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?im)^\s*(?:original\s*song|bài\s*hát\s*gốc|bài\s*hát|song\s*name|song|track|music|nhạc\s*gốc)\s*[:：\-]\s*(.{2,100})$").unwrap()
});
static DESC_ARTIST_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?im)^\s*(?:original\s*artist|ca\s*sĩ|artist|singer|vocal|thể\s*hiện)\s*[:：\-]\s*(.{2,80})$").unwrap()
});
static VTT_TS_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[.,](\d{1,3})").unwrap()
});
static CAPTION_NOISE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^[\[\(（【]?\s*(?:music|âm\s*nhạc|nhạc|applause|vỗ\s*tay|laughter|cười|\u{266a}+|\u{266b}+|\.\.\.)\s*[\]\)）】]?$").unwrap()
});

pub fn strip_latin_diacritics(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            'đ' => out.push('d'),
            'Đ' => out.push('D'),
            c if ('\u{00c0}'..='\u{024f}').contains(&c) || ('\u{1e00}'..='\u{1eff}').contains(&c) => {
                for dc in c.nfkd() {
                    if !unicode_normalization::char::is_combining_mark(dc) {
                        out.push(dc);
                    }
                }
            }
            c => out.push(c),
        }
    }
    out
}

pub fn normalize_unicode_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let nfkc: String = text.nfkc().collect();
    let folded = strip_latin_diacritics(&nfkc).to_lowercase();
    let cleaned = NON_ALNUM_RE.replace_all(&folded, " ");
    WS_RE.replace_all(&cleaned, " ").trim().to_string()
}

pub fn has_intl_script(text: &str) -> bool {
    INTL_SCRIPT_RE.is_match(text)
}

pub fn has_vietnamese_diacritics(text: &str) -> bool {
    VI_DIACRITIC_RE.is_match(text)
}

pub fn fuzzy_text_similarity(a: &str, b: &str) -> f64 {
    let na = normalize_unicode_text(a);
    let nb = normalize_unicode_text(b);
    if na.is_empty() || nb.is_empty() {
        return 0.0;
    }
    if na == nb {
        return 100.0;
    }
    let full = strsim::normalized_levenshtein(&na, &nb) * 100.0;
    let ta: HashSet<&str> = na.split_whitespace().collect();
    let tb: HashSet<&str> = nb.split_whitespace().collect();
    let tset = if !ta.is_empty() && !tb.is_empty() {
        let inter = ta.intersection(&tb).count() as f64;
        let denom = ta.len().min(tb.len()) as f64;
        (inter / denom) * 100.0
    } else {
        full
    };
    ((0.55 * full + 0.45 * tset) * 100.0).round() / 100.0
}

pub fn is_record_label_or_channel(name: &str) -> bool {
    let s = name.trim();
    if s.is_empty() {
        return true;
    }
    if TOPIC_RE.is_match(s) {
        let base = TOPIC_RE.replace(s, "").trim().to_string();
        return if base.is_empty() { true } else { is_record_label_or_channel(&base) };
    }
    LABEL_CHANNEL_RE.is_match(s)
}

pub fn split_artist_names(segment: &str) -> Vec<String> {
    if segment.trim().is_empty() {
        return Vec::new();
    }
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for p in FEAT_SPLIT_RE.split(segment) {
        let cleaned = p
            .trim_matches(|c: char| "-|:()[] \t".contains(c))
            .trim();
        let cleaned = Regex::new(r"(?i)\s*\bofficial\b\s*$")
            .unwrap()
            .replace(cleaned, "")
            .trim()
            .to_string();
        if cleaned.is_empty() || is_record_label_or_channel(&cleaned) {
            continue;
        }
        let key = normalize_unicode_text(&cleaned);
        if !key.is_empty() && seen.insert(key) {
            out.push(cleaned);
        }
    }
    out
}

fn clean_channel_artist(raw_artist: &str) -> (String, String) {
    let raw = raw_artist.trim();
    if raw.is_empty() {
        return (String::new(), String::new());
    }
    if TOPIC_RE.is_match(raw) {
        let base = TOPIC_RE.replace(raw, "").trim().to_string();
        return if !base.is_empty() && !is_record_label_or_channel(&base) {
            (base, String::new())
        } else {
            (String::new(), raw.to_string())
        };
    }
    if is_record_label_or_channel(raw) {
        return (String::new(), raw.to_string());
    }
    let stripped = Regex::new(r"(?i)\s*\bofficial\b\s*$")
        .unwrap()
        .replace(raw, "")
        .trim()
        .to_string();
    (if stripped.is_empty() { raw.to_string() } else { stripped }, String::new())
}

fn is_pure_noise_segment(seg: &str) -> bool {
    if seg.trim().is_empty() {
        return true;
    }
    let rem = PURE_NOISE_RE.replace_all(seg, " ");
    let rem = REMIX_STRIP_RE.replace_all(&rem, " ");
    let alnum: String = rem.chars().filter(|c| c.is_alphanumeric()).collect();
    alnum.is_empty()
}

fn strip_noise_from_segment(seg: &str) -> String {
    let s = seg.trim();
    if s.is_empty() {
        return String::new();
    }
    let s = PAREN_RE.replace_all(s, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) { " ".to_string() } else { caps[0].to_string() }
    });
    let s = LENT_RE.replace_all(&s, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) { " ".to_string() } else { format!(" {} ", caps[1].trim()) }
    });
    let s = PURE_NOISE_RE.replace_all(&s, " ");
    let s = REMIX_STRIP_RE.replace_all(&s, " ");
    let s = WS_RE.replace_all(&s, " ");
    s.trim_matches(|c: char| "-|:+&·•—–｜：／/\"'“”‘’ \t".contains(c))
        .to_string()
}

pub fn classify_track_version(
    raw_title: &str,
    raw_artist: &str,
) -> (String, Option<f64>, String) {
    let t = raw_title.trim();
    let a = raw_artist.trim();

    let mut explicit_scale: Option<f64> = None;
    if let Some(caps) = EXPLICIT_SPEED_X_RE.captures(t) {
        if let Ok(v) = caps[1].parse::<f64>() {
            if (0.65..=1.50).contains(&v) && (v - 1.0).abs() >= 0.03 {
                explicit_scale = Some((v * 1000.0).round() / 1000.0);
            }
        }
    }
    if explicit_scale.is_none() {
        if let Some(caps) = EXPLICIT_SPEED_PCT_RE.captures(t) {
            if let Ok(v) = caps[1].parse::<f64>() {
                let sc = v / 100.0;
                if (0.65..=1.50).contains(&sc) && (sc - 1.0).abs() >= 0.03 {
                    explicit_scale = Some((sc * 1000.0).round() / 1000.0);
                }
            }
        }
    }

    let title_has_remix = REMIX_HINT_RE.is_match(t);
    let orig_explicit = Regex::new(r"(?i)(?:bản\s*gốc|original\s*ver)").unwrap().is_match(t);
    let channel_has_remix = !orig_explicit
        && Regex::new(r"(?i)\b(?:remix|vinahouse|cukak|orinn|nonstop)\b").unwrap().is_match(a);
    let has_speed_up = SPEED_UP_RE.is_match(t) || explicit_scale.map(|v| v >= 1.03).unwrap_or(false);
    let has_slowed = SLOWED_RE.is_match(t) || explicit_scale.map(|v| v <= 0.97).unwrap_or(false);

    let producer = if let Some(m) = Regex::new(r"(?i)\b(cukak|orinn|vinahouse|mew\s*amazing)\b").unwrap().find(t) {
        m.as_str().to_string()
    } else {
        String::new()
    };

    if has_speed_up && !title_has_remix {
        ("speed_up".to_string(), explicit_scale, producer)
    } else if has_slowed && !title_has_remix {
        ("slowed".to_string(), explicit_scale, producer)
    } else if title_has_remix || channel_has_remix {
        ("remix".to_string(), explicit_scale, producer)
    } else {
        ("original".to_string(), None, String::new())
    }
}

pub fn parse_track_metadata(
    raw_title: &str,
    raw_artist: &str,
    ytdlp_meta: Option<&YtDlpMeta>,
) -> ParsedTrack {
    let raw_t = raw_title.replace('\u{3000}', " ").trim().to_string();
    let raw_a = raw_artist.replace('\u{3000}', " ").trim().to_string();
    let is_mv = MV_RE.is_match(&raw_t);
    let (version_kind, explicit_tempo_scale, remix_producer) = classify_track_version(&raw_t, &raw_a);

    if let Some(meta) = ytdlp_meta {
        let yt_track = if !meta.track.trim().is_empty() {
            meta.track.trim()
        } else {
            meta.description_track.trim()
        };
        let yt_artist = if !meta.artist.trim().is_empty() {
            meta.artist.trim()
        } else {
            meta.description_artist.trim()
        };
        if !yt_track.is_empty() && !is_pure_noise_segment(yt_track) {
            let mut artists = split_artist_names(yt_artist);
            if artists.is_empty() {
                let (ca, _) = clean_channel_artist(&raw_a);
                if !ca.is_empty() {
                    artists = split_artist_names(&ca);
                    if artists.is_empty() {
                        artists.push(ca);
                    }
                }
            }
            return ParsedTrack {
                title: yt_track.to_string(),
                artists,
                album: meta.album.trim().to_string(),
                label: String::new(),
                is_mv,
                from_structured_meta: true,
                version_kind,
                explicit_tempo_scale,
                remix_producer,
            };
        }
    }

    let (ch_artist, mut detected_label) = clean_channel_artist(&raw_a);
    if raw_t.is_empty() {
        return ParsedTrack {
            title: String::new(),
            artists: split_artist_names(&ch_artist),
            album: String::new(),
            label: detected_label,
            is_mv,
            from_structured_meta: false,
            version_kind,
            explicit_tempo_scale,
            remix_producer,
        };
    }

    let cjk_quoted: HashSet<String> = CJK_QUOTE_RE
        .captures_iter(&raw_t)
        .map(|c| normalize_unicode_text(&strip_noise_from_segment(&c[1])))
        .filter(|s| !s.is_empty())
        .collect();

    // Track which segment originally carried (Remix)/(Speed Up)/(Slowed)/(Solo) -> that segment is the song title!
    let mut ver_attached_norms: HashSet<String> = HashSet::new();
    for ps in SEG_SPLIT_RE.split(&raw_t) {
        if REMIX_HINT_RE.is_match(ps) || SPEED_UP_RE.is_match(ps) || SLOWED_RE.is_match(ps) {
            let without_p = PAREN_RE.replace_all(ps, " ");
            let clean = strip_noise_from_segment(&without_p);
            if !clean.is_empty() {
                ver_attached_norms.insert(normalize_unicode_text(&clean));
            }
        }
    }

    let mut bracket_feat_artists: Vec<String> = Vec::new();
    let feat_prefix_re = Regex::new(r"(?i)^(?:ft\.?|feat\.?|featuring)\s+").unwrap();
    let work = PAREN_RE.replace_all(&raw_t, |caps: &regex::Captures| {
        let inner = caps[1].trim();
        if inner.is_empty() {
            return " ".to_string();
        }
        if feat_prefix_re.is_match(inner) {
            let rest = feat_prefix_re.replace(inner, "").trim().to_string();
            bracket_feat_artists.extend(split_artist_names(&rest));
            return " ".to_string();
        }
        if is_pure_noise_segment(inner)
            || REMIX_HINT_RE.is_match(inner)
            || SPEED_UP_RE.is_match(inner)
            || SLOWED_RE.is_match(inner)
        {
            return " ".to_string();
        }
        caps[0].to_string()
    });
    let work = LENT_RE.replace_all(&work, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) { " ".to_string() } else { format!(" | {} | ", caps[1].trim()) }
    });
    let work = Regex::new(r"[「」『』《》〈〉]").unwrap().replace_all(&work, " ");

    let raw_segments: Vec<String> = SEG_SPLIT_RE
        .split(&work)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();

    let mut content_segments: Vec<String> = Vec::new();
    let mut saw_noise = false;
    for seg in &raw_segments {
        if is_pure_noise_segment(seg) {
            saw_noise = true;
            continue;
        }
        if is_record_label_or_channel(seg) && (saw_noise || raw_segments.len() >= 2) {
            if detected_label.is_empty() {
                detected_label = seg.clone();
            }
            continue;
        }
        if saw_noise && content_segments.len() >= 2 {
            if detected_label.is_empty() {
                detected_label = seg.clone();
            }
            continue;
        }
        let cleaned = strip_noise_from_segment(seg);
        if cleaned.is_empty() || is_pure_noise_segment(&cleaned) {
            saw_noise = true;
            continue;
        }
        if is_record_label_or_channel(&cleaned) && (saw_noise || raw_segments.len() >= 2) {
            if detected_label.is_empty() {
                detected_label = cleaned;
            }
            continue;
        }
        content_segments.push(cleaned);
    }

    let mut title_out: String;
    let mut artists_out: Vec<String> = Vec::new();

    if content_segments.is_empty() {
        title_out = strip_noise_from_segment(&raw_t);
        if title_out.is_empty() {
            title_out = raw_t.clone();
        }
        if !ch_artist.is_empty() {
            artists_out = split_artist_names(&ch_artist);
            if artists_out.is_empty() {
                artists_out.push(ch_artist.clone());
            }
        }
    } else if content_segments.len() == 1 {
        let seg0 = &content_segments[0];
        if let Some(m) = INLINE_FEAT_RE.captures(seg0) {
            title_out = seg0[..m.get(0).unwrap().start()].trim().to_string();
            artists_out.extend(split_artist_names(&m[1]));
        } else if let Some(m) = INLINE_BY_RE.captures(seg0) {
            title_out = m[1].trim().to_string();
            artists_out.extend(split_artist_names(m[2].trim()));
        } else {
            title_out = seg0.clone();
        }
        if !ch_artist.is_empty() {
            let mut ch_list = split_artist_names(&ch_artist);
            if ch_list.is_empty() {
                ch_list.push(ch_artist.clone());
            }
            for a in ch_list.into_iter().rev() {
                let na = normalize_unicode_text(&a);
                if !artists_out.iter().any(|x| normalize_unicode_text(x) == na) {
                    artists_out.insert(0, a);
                }
            }
        }
    } else {
        let ch_norm = normalize_unicode_text(&ch_artist);
        let feat_indices: Vec<usize> = content_segments
            .iter()
            .enumerate()
            .filter(|(_, s)| HAS_FEAT_RE.is_match(s))
            .map(|(i, _)| i)
            .collect();
        let chan_indices: Vec<usize> = if !ch_norm.is_empty() {
            content_segments
                .iter()
                .enumerate()
                .filter(|(_, s)| {
                    let sn = normalize_unicode_text(s);
                    !sn.is_empty()
                        && (sn == ch_norm
                            || fuzzy_text_similarity(&sn, &ch_norm) >= 82.0
                            || (ch_norm.len() >= 3 && sn.contains(&ch_norm)))
                })
                .map(|(i, _)| i)
                .collect()
        } else {
            Vec::new()
        };
        let ver_matches: Vec<usize> = content_segments
            .iter()
            .enumerate()
            .filter(|(_, s)| ver_attached_norms.contains(&normalize_unicode_text(s)))
            .map(|(i, _)| i)
            .collect();

        let by_indices: Vec<usize> = content_segments
            .iter()
            .enumerate()
            .filter(|(_, s)| BY_PREFIX_RE.is_match(s.trim()))
            .map(|(i, _)| i)
            .collect();

        let mut title_idx: Option<usize> = content_segments
            .iter()
            .position(|s| cjk_quoted.contains(&normalize_unicode_text(s)));
        let artist_idx: Option<usize>;

        if !by_indices.is_empty() && title_idx.is_none() {
            artist_idx = Some(by_indices[0]);
            title_idx = (0..content_segments.len()).find(|&i| Some(i) != artist_idx);
        } else if !feat_indices.is_empty() && title_idx.is_none() {
            artist_idx = Some(feat_indices[0]);
            title_idx = (0..content_segments.len()).find(|&i| Some(i) != artist_idx);
        } else if !chan_indices.is_empty() && title_idx.is_none() {
            artist_idx = Some(chan_indices[0]);
            title_idx = (0..content_segments.len()).find(|&i| Some(i) != artist_idx);
        } else if let Some(ti) = title_idx {
            artist_idx = (0..content_segments.len()).find(|&i| i != ti);
        } else if !ver_matches.is_empty() {
            title_idx = Some(ver_matches[0]);
            artist_idx = (0..content_segments.len()).find(|&i| Some(i) != title_idx);
        } else if saw_noise
            && content_segments.len() == 2
            && content_segments[0].split_whitespace().count() >= 4
            && content_segments[0].split_whitespace().count() >= content_segments[1].split_whitespace().count() + 2
        {
            title_idx = Some(0);
            artist_idx = Some(1);
        } else {
            artist_idx = Some(0);
            title_idx = Some(1);
        }

        let t_seg = &content_segments[title_idx.unwrap_or(0)];
        if let Some(m) = INLINE_FEAT_RE.captures(t_seg) {
            title_out = t_seg[..m.get(0).unwrap().start()].trim().to_string();
            bracket_feat_artists.extend(split_artist_names(&m[1]));
        } else {
            title_out = t_seg.clone();
        }

        if let Some(ai) = artist_idx {
            let seg_a = BY_PREFIX_RE
                .replace(content_segments[ai].trim(), "$1")
                .trim()
                .to_string();
            artists_out = split_artist_names(&seg_a);
            if artists_out.is_empty() && !is_record_label_or_channel(&seg_a) {
                artists_out.push(seg_a);
            }
        }
    }

    artists_out.extend(bracket_feat_artists);
    let mut dedup = Vec::new();
    let mut seen = HashSet::new();
    for a in artists_out {
        let na = normalize_unicode_text(&a);
        if !na.is_empty() && seen.insert(na) {
            dedup.push(a);
        }
    }

    ParsedTrack {
        title: title_out.trim().to_string(),
        artists: dedup,
        album: String::new(),
        label: detected_label,
        is_mv,
        from_structured_meta: false,
        version_kind,
        explicit_tempo_scale,
        remix_producer,
    }
}

pub fn format_clean_display_title(raw_title: &str, raw_artist: &str, ytdlp_meta: Option<&YtDlpMeta>) -> String {
    let parsed = parse_track_metadata(raw_title, raw_artist, ytdlp_meta);
    if !parsed.title.is_empty() && !parsed.artists.is_empty() {
        format!("{} — {}", parsed.title, parsed.artist_display())
    } else if !parsed.title.is_empty() {
        parsed.title
    } else {
        raw_title.trim().to_string()
    }
}

pub fn is_browser_junk_title(title: &str, artist: &str, app_id: &str) -> bool {
    let t = title.trim().to_lowercase();
    if t.is_empty() {
        return true;
    }
    let junk = [
        "youtube", "new tab", "google chrome", "microsoft edge", "spotify",
        "home / x", "facebook", "messenger", "gmail", "tiktok", "shorts",
    ];
    if junk.contains(&t.as_str()) && artist.trim().is_empty() {
        return true;
    }
    let _ = app_id;
    false
}

pub fn is_youtube_ad_or_non_music(title: &str, artist: &str, duration: f64) -> bool {
    let combined = format!("{} {}", title.trim(), artist.trim());
    if AD_RE.is_match(&combined) {
        return true;
    }
    if duration > 0.5 && duration < 30.0 {
        return true;
    }
    if duration > 1500.0 && !REMIX_HINT_RE.is_match(&combined) {
        return true;
    }
    false
}

pub fn extract_track_from_description(description: &str) -> (String, String) {
    if description.is_empty() {
        return (String::new(), String::new());
    }
    let slice: String = description.chars().take(3500).collect();
    let mut track = String::new();
    let mut artist = String::new();
    if let Some(caps) = DESC_SONG_RE.captures(&slice) {
        let cand = strip_noise_from_segment(caps[1].trim());
        if cand.len() >= 2 && !cand.to_lowercase().starts_with("http") {
            let parts: Vec<&str> = SEG_SPLIT_RE.split(&cand).map(|s| s.trim()).filter(|s| !s.is_empty()).collect();
            if parts.len() >= 2 && !is_record_label_or_channel(parts[1]) {
                track = parts[0].to_string();
                artist = parts[1].to_string();
            } else {
                track = cand;
            }
        }
    }
    if artist.is_empty() {
        if let Some(caps) = DESC_ARTIST_RE.captures(&slice) {
            let ca = strip_noise_from_segment(caps[1].trim());
            if !ca.is_empty() && !is_record_label_or_channel(&ca) && !ca.to_lowercase().starts_with("http") {
                artist = ca;
            }
        }
    }
    (track, artist)
}

pub fn parse_lrc(lrc_text: &str, duration: f64) -> (Vec<LyricLine>, bool) {
    if lrc_text.trim().is_empty() {
        return (Vec::new(), false);
    }
    let mut lines: Vec<LyricLine> = Vec::new();
    let mut has_ts = false;
    let mut header_offset_sec = 0.0_f64;

    let parse_ts = |m1: &str, m2: &str, m3: Option<&str>| -> f64 {
        let mins = m1.parse::<f64>().unwrap_or(0.0);
        let secs = m2.parse::<f64>().unwrap_or(0.0);
        let frac = match m3 {
            Some(s) if !s.is_empty() => {
                let v = s.parse::<f64>().unwrap_or(0.0);
                if s.len() == 3 { v / 1000.0 } else { v / 10_f64.powi(s.len() as i32) }
            }
            _ => 0.0,
        };
        mins * 60.0 + secs + frac
    };

    for raw in lrc_text.lines() {
        let s = raw.trim();
        if s.is_empty() {
            continue;
        }
        if let Some(caps) = LRC_OFFSET_RE.captures(s) {
            if let Ok(ms) = caps[1].parse::<i64>() {
                if (-30000..=30000).contains(&ms) {
                    header_offset_sec = (ms as f64) / 1000.0;
                }
            }
            continue;
        }
        let matches: Vec<regex::Captures> = LRC_TS_RE.captures_iter(s).collect();
        if !matches.is_empty() {
            has_ts = true;
            let raw_after = LRC_TS_RE.replace_all(s, "").to_string();
            let inline_caps: Vec<regex::Captures> = INLINE_TS_RE.captures_iter(&raw_after).collect();
            let parsed_words = if !inline_caps.is_empty() {
                let mut wvec = Vec::new();
                let first_start = inline_caps[0].get(0).unwrap().start();
                let prefix = &raw_after[..first_start];
                if !prefix.is_empty() {
                    let t0 = (parse_ts(&matches[0][1], &matches[0][2], matches[0].get(3).map(|m| m.as_str())) - header_offset_sec).max(0.0);
                    wvec.push(WordTimestamp { time: t0, text: prefix.to_string() });
                }
                for (i, ic) in inline_caps.iter().enumerate() {
                    let wt = (parse_ts(&ic[1], &ic[2], ic.get(3).map(|m| m.as_str())) - header_offset_sec).max(0.0);
                    let seg_start = ic.get(0).unwrap().end();
                    let seg_end = if i + 1 < inline_caps.len() {
                        inline_caps[i + 1].get(0).unwrap().start()
                    } else {
                        raw_after.len()
                    };
                    let wtxt = &raw_after[seg_start..seg_end];
                    if !wtxt.is_empty() {
                        wvec.push(WordTimestamp { time: wt, text: wtxt.to_string() });
                    }
                }
                if wvec.len() >= 2 { Some(wvec) } else { None }
            } else {
                None
            };

            let clean_text = INLINE_TS_RE.replace_all(&raw_after, "").trim().to_string();
            if clean_text.is_empty() || LRC_CREDIT_RE.is_match(&clean_text) {
                continue;
            }
            for m in matches {
                let t = (parse_ts(&m[1], &m[2], m.get(3).map(|x| x.as_str())) - header_offset_sec).max(0.0);
                lines.push(LyricLine {
                    time: (t * 1000.0).round() / 1000.0,
                    text: clean_text.clone(),
                    words: parsed_words.clone(),
                });
            }
        }
    }

    if has_ts {
        lines.sort_by(|a, b| a.time.partial_cmp(&b.time).unwrap_or(std::cmp::Ordering::Equal));
        return (lines, true);
    }

    // Plain lyrics fallback
    let plain_rows: Vec<String> = lrc_text
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty() && !l.starts_with('[') && !LRC_CREDIT_RE.is_match(l))
        .collect();
    if plain_rows.is_empty() {
        return (Vec::new(), false);
    }
    let dur = if duration > 30.0 { duration } else { 210.0 };
    let span = (dur - 18.0).max(20.0);
    let step = span / (plain_rows.len().max(1) as f64);
    let out = plain_rows
        .into_iter()
        .enumerate()
        .map(|(i, text)| LyricLine {
            time: ((10.0 + (i as f64) * step) * 100.0).round() / 100.0,
            text,
            words: None,
        })
        .collect();
    (out, false)
}

pub fn score_candidate_duration(
    cand_dur: f64,
    target_dur: f64,
    is_mv: bool,
    allow_remix_fallback: bool,
) -> (bool, f64) {
    if target_dur <= 30.0 || cand_dur <= 30.0 {
        return (true, 0.0);
    }
    let diff = (cand_dur - target_dur).abs();
    if diff <= 3.0 {
        return (true, 320.0);
    }
    if diff <= 5.0 {
        return (true, 220.0);
    }
    if allow_remix_fallback {
        let ratio = target_dur / cand_dur.max(1.0);
        if (0.72..=1.38).contains(&ratio) {
            return (true, 140.0);
        }
        if (0.58..=1.72).contains(&ratio) {
            return (true, 30.0);
        }
        return (false, -600.0);
    }
    if is_mv {
        if diff <= 15.0 { return (true, 70.0); }
        if diff <= 30.0 { return (true, -70.0); }
        if diff <= 55.0 { return (true, -260.0); }
        return (false, -900.0);
    }
    if diff <= 10.0 { return (true, -120.0); }
    if diff <= 20.0 { return (true, -280.0); }
    if diff <= 40.0 { return (true, -480.0); }
    (false, -900.0)
}

pub fn validate_lrc_last_timestamp(
    lines: &[LyricLine],
    target_dur: f64,
    allow_remix_fallback: bool,
) -> (bool, f64) {
    if target_dur <= 30.0 || lines.is_empty() {
        return (true, 0.0);
    }
    let t_first = lines.first().map(|l| l.time).unwrap_or(0.0);
    let t_last = lines.last().map(|l| l.time).unwrap_or(0.0);
    if t_last <= target_dur + 2.0 {
        return (true, 45.0);
    }
    if allow_remix_fallback && t_last <= (target_dur * 1.52 + 12.0) {
        return (true, 20.0);
    }
    if t_last <= target_dur + 5.5 {
        return (true, -90.0);
    }
    if t_first > 22.0 && (t_last - t_first) < (target_dur - 4.0) {
        return (true, -45.0);
    }
    (false, -600.0)
}

pub fn artist_matches(parsed: &ParsedTrack, res_artist: &str) -> (bool, bool, usize) {
    let has_exp = !parsed.artists.is_empty();
    if !has_exp || res_artist.trim().is_empty() {
        return (false, has_exp, 0);
    }
    let res_norm = normalize_unicode_text(res_artist);
    let res_tokens: HashSet<&str> = res_norm.split_whitespace().collect();
    let mut hits = 0usize;
    for pa in &parsed.artists {
        let pnorm = normalize_unicode_text(pa);
        if pnorm.is_empty() {
            continue;
        }
        if pnorm.chars().count() <= 2 {
            // Exact word-boundary match for 2-char artists like 'Vũ.', 'IU', 'CL'
            if res_tokens.contains(pnorm.as_str()) || res_norm == pnorm {
                hits += 1;
            }
        } else if res_norm.contains(&pnorm) || pnorm.contains(&res_norm) || fuzzy_text_similarity(&pnorm, &res_norm) >= 78.0 {
            hits += 1;
        }
    }
    (hits > 0, has_exp, hits)
}

pub fn compute_candidate_confidence(
    parsed: &ParsedTrack,
    res_title: &str,
    res_artist: &str,
    cand_dur: f64,
    target_dur: f64,
    has_real_sync: bool,
    artist_matched: bool,
    has_explicit_artist: bool,
    last_ts_ok: bool,
) -> f64 {
    let mut t_sim = fuzzy_text_similarity(&parsed.title, res_title) / 100.0;
    let res_p = parse_track_metadata(res_title, res_artist, None);
    if !res_p.title.is_empty() {
        t_sim = t_sim.max(fuzzy_text_similarity(&parsed.title, &res_p.title) / 100.0);
    }
    let mut a_sim = 0.0_f64;
    if !parsed.artists.is_empty() && !res_artist.is_empty() {
        a_sim = fuzzy_text_similarity(&parsed.artist_display(), res_artist) / 100.0;
        for pa in &parsed.artists {
            a_sim = a_sim.max(fuzzy_text_similarity(pa, res_artist) / 100.0);
        }
    }

    let mut conf = 0.48 * t_sim;
    if artist_matched {
        conf += 0.30 + 0.08 * a_sim;
    } else if has_explicit_artist {
        conf += 0.14 * a_sim - 0.18;
    } else {
        conf += 0.16;
    }

    if target_dur > 30.0 && cand_dur > 30.0 {
        let diff = (cand_dur - target_dur).abs();
        let ratio = target_dur / cand_dur.max(1.0);
        if diff <= 3.0 {
            conf += 0.16;
        } else if diff <= 5.0 {
            conf += 0.11;
        } else if parsed.is_tempo_variant() && (0.62..=1.65).contains(&ratio) {
            conf += 0.10;
        } else if diff <= 15.0 && parsed.is_mv {
            conf += 0.05;
        } else if diff > 20.0 {
            conf -= if parsed.is_mv { 0.18 } else { 0.30 };
        } else if diff > 8.0 {
            conf -= 0.10;
        }
    } else {
        conf += 0.04;
    }

    if has_real_sync {
        conf += 0.04;
    }
    if !last_ts_ok {
        conf -= 0.35;
    }
    (conf.clamp(0.0, 1.0) * 1000.0).round() / 1000.0
}

pub fn build_preview(lines: &[LyricLine], max_lines: usize) -> String {
    lines
        .iter()
        .filter(|l| !l.text.trim().is_empty())
        .take(max_lines)
        .map(|l| l.text.trim())
        .collect::<Vec<_>>()
        .join("\n")
}

pub fn extract_caption_opening_lines(raw_caption: &str, max_sec: f64, max_lines: usize) -> Vec<(f64, String)> {
    let raw = raw_caption.trim();
    if raw.is_empty() {
        return Vec::new();
    }
    let mut out: Vec<(f64, String)> = Vec::new();
    let tag_re = Regex::new(r"<[^>]+>").unwrap();
    let note_re = Regex::new(r"[\u{266a}\u{266b}]+").unwrap();

    let push_line = |out: &mut Vec<(f64, String)>, ts: f64, txt: &str| {
        if ts < 0.0 || ts > max_sec {
            return;
        }
        let s = tag_re.replace_all(txt, " ");
        let s = note_re.replace_all(&s, " ");
        let s = WS_RE.replace_all(&s, " ").trim().to_string();
        if s.len() < 4 || CAPTION_NOISE_RE.is_match(&s) {
            return;
        }
        if let Some((_, prev)) = out.last() {
            if normalize_unicode_text(prev) == normalize_unicode_text(&s) {
                return;
            }
        }
        out.push((((ts * 100.0).round() / 100.0), s));
    };

    if raw.starts_with('{') {
        if let Ok(val) = serde_json::from_str::<serde_json::Value>(raw) {
            if let Some(events) = val.get("events").and_then(|v| v.as_array()) {
                for ev in events {
                    if let (Some(t_ms), Some(segs)) = (
                        ev.get("tStartMs").and_then(|v| v.as_f64()),
                        ev.get("segs").and_then(|v| v.as_array()),
                    ) {
                        let ts = t_ms / 1000.0;
                        if ts > max_sec {
                            break;
                        }
                        let txt: String = segs
                            .iter()
                            .filter_map(|s| s.get("utf8").and_then(|u| u.as_str()))
                            .collect();
                        push_line(&mut out, ts, &txt);
                        if out.len() >= max_lines {
                            break;
                        }
                    }
                }
                return out;
            }
        }
    }

    let mut cur_ts: Option<f64> = None;
    let mut cur_buf: Vec<String> = Vec::new();
    let mut found_vtt = false;
    for ln in raw.lines() {
        if let Some(caps) = VTT_TS_RE.captures(ln) {
            found_vtt = true;
            if let Some(ts) = cur_ts {
                if !cur_buf.is_empty() {
                    push_line(&mut out, ts, &cur_buf.join(" "));
                    if out.len() >= max_lines {
                        return out;
                    }
                }
            }
            let h = caps.get(1).and_then(|m| m.as_str().parse::<f64>().ok()).unwrap_or(0.0);
            let m = caps[2].parse::<f64>().unwrap_or(0.0);
            let s = caps[3].parse::<f64>().unwrap_or(0.0);
            let ms_str = &caps[4];
            let frac = ms_str.parse::<f64>().unwrap_or(0.0) / 10_f64.powi(ms_str.len() as i32);
            cur_ts = Some(h * 3600.0 + m * 60.0 + s + frac);
            cur_buf.clear();
        } else if found_vtt {
            let trimmed = ln.trim();
            if trimmed.is_empty() {
                if let Some(ts) = cur_ts {
                    if !cur_buf.is_empty() {
                        push_line(&mut out, ts, &cur_buf.join(" "));
                        if out.len() >= max_lines {
                            return out;
                        }
                    }
                }
                cur_ts = None;
                cur_buf.clear();
            } else if !trimmed.chars().all(|c| c.is_ascii_digit())
                && !trimmed.starts_with("WEBVTT")
                && !trimmed.starts_with("Kind:")
                && !trimmed.starts_with("Language:")
            {
                cur_buf.push(trimmed.to_string());
            }
        }
    }
    if found_vtt {
        if let Some(ts) = cur_ts {
            if !cur_buf.is_empty() && out.len() < max_lines {
                push_line(&mut out, ts, &cur_buf.join(" "));
            }
        }
    }
    out
}

pub fn match_opening_lyrics_to_lrc(
    opening_lines: &[(f64, String)],
    lrc_lines: &[LyricLine],
) -> (f64, Vec<(f64, f64)>) {
    if opening_lines.is_empty() || lrc_lines.is_empty() {
        return (0.0, Vec::new());
    }
    let slice = &lrc_lines[..lrc_lines.len().min(28)];
    let mut anchors = Vec::new();
    let mut scores = Vec::new();
    let mut min_idx = 0usize;

    for (vid_t, phrase) in opening_lines {
        if normalize_unicode_text(phrase).len() < 6 {
            continue;
        }
        let mut best_sim = 0.0_f64;
        let mut best_i: Option<usize> = None;
        for (idx, ln) in slice.iter().enumerate().skip(min_idx) {
            if ln.text.trim().is_empty() {
                continue;
            }
            let mut sim = fuzzy_text_similarity(phrase, &ln.text) / 100.0;
            if idx + 1 < slice.len() {
                let merged = format!("{} {}", ln.text.trim(), slice[idx + 1].text.trim());
                sim = sim.max(fuzzy_text_similarity(phrase, &merged) / 100.0);
            }
            if sim > best_sim {
                best_sim = sim;
                best_i = Some(idx);
            }
        }
        if let Some(bi) = best_i {
            if best_sim >= 0.56 {
                anchors.push((*vid_t, slice[bi].time));
                scores.push(best_sim);
                min_idx = bi;
            }
        }
    }
    if scores.is_empty() {
        return (0.0, Vec::new());
    }
    let avg = scores.iter().sum::<f64>() / (scores.len() as f64);
    let cov = (scores.len() as f64) / (opening_lines.len().min(5).max(1) as f64);
    if scores.len() == 1 && avg < 0.78 {
        return (((avg * 0.45) * 1000.0).round() / 1000.0, anchors);
    }
    let combined = (0.62 * avg + 0.38 * cov.min(1.0)).min(1.0);
    ((combined * 1000.0).round() / 1000.0, anchors)
}

#[derive(Clone)]
pub struct LyricsProvider {
    pub client: reqwest::Client,
    pub cache: LyricsCache,
}

impl LyricsProvider {
    pub fn new(cache: LyricsCache) -> Self {
        let client = reqwest::Client::builder()
            .user_agent("LyricOverlay/1.0-Rust (Windows Desktop Lyrics)")
            .timeout(std::time::Duration::from_secs(6))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self { client, cache }
    }

    pub async fn fetch_youtube_oembed(&self, video_id: &str) -> Option<(String, String)> {
        if video_id.len() != 11 {
            return None;
        }
        let url = format!(
            "https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json"
        );
        let resp = self.client.get(&url).send().await.ok()?;
        if !resp.status().is_success() {
            return None;
        }
        let val: serde_json::Value = resp.json().await.ok()?;
        let t = val.get("title")?.as_str()?.trim().to_string();
        let a = val.get("author_name").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
        if t.is_empty() { None } else { Some((t, a)) }
    }

    pub async fn fetch_sponsorblock_intro(&self, video_id: &str) -> f64 {
        if video_id.len() != 11 {
            return 0.0;
        }
        let url = format!(
            "https://sponsor.ajay.app/api/skipSegments?videoID={video_id}&category=music_offtopic"
        );
        let Ok(resp) = self.client.get(&url).send().await else { return 0.0; };
        if !resp.status().is_success() {
            return 0.0;
        }
        let Ok(segs) = resp.json::<Vec<serde_json::Value>>().await else { return 0.0; };
        let mut intro = 0.0_f64;
        for seg in segs {
            if let Some(pair) = seg.get("segment").and_then(|v| v.as_array()) {
                if pair.len() == 2 {
                    let s = pair[0].as_f64().unwrap_or(99.0);
                    let e = pair[1].as_f64().unwrap_or(0.0);
                    if s <= 3.0 && (3.0..=90.0).contains(&e) {
                        intro = intro.max((e * 100.0).round() / 100.0);
                    }
                }
            }
        }
        intro
    }

    fn build_queries(parsed: &ParsedTrack, raw_title: &str) -> Vec<String> {
        let mut out = Vec::new();
        let mut seen = HashSet::new();
        let mut add = |s: String| {
            let clean = WS_RE.replace_all(s.trim(), " ").to_string();
            let key = normalize_unicode_text(&clean);
            if !clean.is_empty() && !key.is_empty() && seen.insert(key) {
                out.push(clean);
            }
        };
        if !parsed.title.is_empty() {
            if !parsed.primary_artist().is_empty() {
                add(format!("{} {}", parsed.title, parsed.primary_artist()));
            }
            if parsed.artists.len() >= 2 {
                add(format!("{} {} {}", parsed.title, parsed.artists[0], parsed.artists[1]));
            }
            add(parsed.title.clone());
        }
        let stripped = strip_noise_from_segment(raw_title);
        if !stripped.is_empty() {
            add(stripped);
        }
        out
    }

    fn is_unwanted_variant(req_title: &str, cand_title: &str) -> bool {
        let req_low = req_title.to_lowercase();
        let cand_low = cand_title.to_lowercase();
        for bad in ["instrumental", "off vocal", "karaoke", "beat", "backing track"] {
            if cand_low.contains(bad) && !req_low.contains(bad) {
                return true;
            }
        }
        false
    }

    fn is_script_compatible(req_title: &str, lines: &[LyricLine], artist_matched: bool) -> bool {
        if req_title.is_empty() || lines.is_empty() {
            return true;
        }
        let sample: String = lines.iter().take(18).map(|l| l.text.as_str()).collect();
        let non_ws: String = sample.chars().filter(|c| !c.is_whitespace()).collect();
        if non_ws.chars().count() < 10 {
            return true;
        }
        let intl_hits = INTL_SCRIPT_RE.find_iter(&non_ws).count();
        if has_vietnamese_diacritics(req_title) && !has_intl_script(req_title) {
            if intl_hits >= 12 && (intl_hits as f64 / non_ws.chars().count().max(1) as f64) >= 0.25 {
                return false;
            }
            if !artist_matched && VI_DIACRITIC_RE.find_iter(&sample).count() < 2 {
                return false;
            }
        }
        if !artist_matched && has_intl_script(req_title) && intl_hits < 3 {
            return false;
        }
        true
    }

    pub async fn fetch_lyrics(
        &self,
        title: &str,
        artist: &str,
        duration: f64,
        video_id: &str,
        ytdlp_meta: Option<&YtDlpMeta>,
    ) -> Option<LyricsResult> {
        if title.trim().is_empty() {
            return None;
        }
        let parsed = parse_track_metadata(title, artist, ytdlp_meta);
        let eff_artist = if !parsed.artists.is_empty() {
            parsed.artist_display()
        } else {
            artist.trim().to_string()
        };

        // 1. Check stable cache first (pinned ALWAYS wins!)
        if let Some(cached_val) = self.cache.get_stable(
            video_id,
            &parsed.title,
            &eff_artist,
            duration,
            title,
            artist,
        ) {
            if let Ok(mut cached_res) = serde_json::from_value::<LyricsResult>(cached_val) {
                if !cached_res.lines.is_empty() && !cached_res.uncertain {
                    if cached_res.pinned {
                        return Some(cached_res);
                    }
                    let dur_ok = duration <= 30.0
                        || cached_res.track_duration <= 30.0
                        || (duration - cached_res.track_duration).abs() <= 10.0
                        || parsed.is_tempo_variant();
                    if cached_res.has_real_timestamps && dur_ok {
                        if cached_res.version_kind.is_empty() {
                            cached_res.version_kind = parsed.version_kind.clone();
                        }
                        return Some(cached_res);
                    }
                }
            }
        }

        let queries = Self::build_queries(&parsed, title);
        let is_intl = has_intl_script(title) || has_intl_script(artist);
        let mut pool: Vec<(f64, bool, LyricCandidate)> = Vec::new();

        if is_intl {
            self.query_lrclib(&parsed, &queries, title, duration, &mut pool).await;
            let strong = pool.iter().any(|(_, art_ok, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.72);
            if !strong {
                self.query_netease(&parsed, &queries, title, duration, &mut pool).await;
            }
            if pool.is_empty() {
                self.query_zingmp3(&parsed, &queries, title, duration, &mut pool).await;
            }
        } else {
            self.query_zingmp3(&parsed, &queries, title, duration, &mut pool).await;
            let strong_z = pool.iter().any(|(_, art_ok, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.72);
            if !strong_z {
                self.query_lrclib(&parsed, &queries, title, duration, &mut pool).await;
            }
            if pool.is_empty() {
                self.query_netease(&parsed, &queries, title, duration, &mut pool).await;
            }
        }

        // Sort pool best-first
        pool.sort_by(|a, b| {
            let sync_cmp = b.2.has_real_timestamps.cmp(&a.2.has_real_timestamps);
            if sync_cmp != std::cmp::Ordering::Equal {
                return sync_cmp;
            }
            let conf_cmp = b.2.confidence.partial_cmp(&a.2.confidence).unwrap_or(std::cmp::Ordering::Equal);
            if (b.2.confidence - a.2.confidence).abs() > 0.03 {
                return conf_cmp;
            }
            b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal)
        });

        // Deduplicate top-5 candidates for 'Wrong Lyrics?' picker
        let mut top5: Vec<LyricCandidate> = Vec::new();
        let mut seen = HashSet::new();
        for (_, _, c) in &pool {
            let sig = format!(
                "{}|{}|{}|{}",
                c.source,
                normalize_unicode_text(&c.title),
                normalize_unicode_text(&c.artist),
                (c.source_duration / 3.0).round() as i64
            );
            if seen.insert(sig) {
                top5.push(c.clone());
                if top5.len() >= 5 {
                    break;
                }
            }
        }

        if let Some((_, _, best)) = pool.first() {
            if best.confidence < CONFIDENCE_THRESHOLD {
                return Some(LyricsResult {
                    title: parsed.title.clone(),
                    artist: eff_artist,
                    source: "Uncertain".to_string(),
                    synced: false,
                    has_real_timestamps: false,
                    uncertain: true,
                    pinned: false,
                    confidence: best.confidence,
                    source_duration: 0.0,
                    track_duration: duration,
                    sync_offset: 0.0,
                    version_kind: parsed.version_kind.clone(),
                    explicit_tempo_scale: parsed.explicit_tempo_scale,
                    remix_matched_original: false,
                    identified_by_opening_lyrics: false,
                    identified_by_fingerprint: false,
                    caption_anchors: Vec::new(),
                    parsed_title: parsed.title,
                    parsed_artists: parsed.artists,
                    video_id: video_id.to_string(),
                    lines: Vec::new(),
                    raw_lrc: String::new(),
                    candidates: top5,
                });
            }

            let cand_is_rmx = REMIX_HINT_RE.is_match(&best.title) || SPEED_UP_RE.is_match(&best.title);
            // If a full album synced LRC (with a long intro >= 24s) matched a shortened YouTube edit
            // (e.g. Cry For Me 303s album vs 215s YouTube edit where intro was cut), estimate initial positive
            // cut-intro shift so lyrics start right near the singer's entrance while Whisper fine-tunes to ±0.1s!
            let mut auto_intro_shift = 0.0;
            if best.has_real_timestamps
                && duration > 30.0
                && best.source_duration > duration + 18.0
                && !parsed.is_tempo_variant()
            {
                let t_first = best.lines.first().map(|l| l.time).unwrap_or(0.0);
                if t_first >= 24.0 {
                    let dur_excess = (best.source_duration - duration).max(0.0);
                    auto_intro_shift = (t_first - 14.5).clamp(0.0, dur_excess.min(t_first - 6.0));
                }
            }
            let res = LyricsResult {
                title: best.title.clone(),
                artist: best.artist.clone(),
                source: best.source.clone(),
                synced: best.synced,
                has_real_timestamps: best.has_real_timestamps,
                uncertain: false,
                pinned: false,
                confidence: best.confidence,
                source_duration: best.source_duration,
                track_duration: duration,
                sync_offset: auto_intro_shift,
                version_kind: parsed.version_kind.clone(),
                explicit_tempo_scale: parsed.explicit_tempo_scale,
                remix_matched_original: parsed.is_tempo_variant() && !cand_is_rmx,
                identified_by_opening_lyrics: false,
                identified_by_fingerprint: false,
                caption_anchors: Vec::new(),
                parsed_title: parsed.title.clone(),
                parsed_artists: parsed.artists.clone(),
                video_id: video_id.to_string(),
                lines: best.lines.clone(),
                raw_lrc: best.raw_lrc.clone(),
                candidates: top5,
            };

            // Save clean copy to disk cache (omit duplicate candidate lines on disk)
            let mut cache_copy = res.clone();
            cache_copy.candidates.clear();
            if let Ok(val) = serde_json::to_value(&cache_copy) {
                self.cache.set_stable(&val, video_id, &parsed.title, &eff_artist, duration, false);
            }
            return Some(res);
        }
        None
    }

    async fn query_zingmp3(
        &self,
        parsed: &ParsedTrack,
        queries: &[String],
        req_title: &str,
        duration: f64,
        pool: &mut Vec<(f64, bool, LyricCandidate)>,
    ) {
        let mut checked_urls = HashSet::new();
        for q in queries.iter().take(3) {
            let url = format!(
                "https://ac.zingmp3.vn/v1/web/ac-suggestions?query={}",
                urlencoding::encode(q)
            );
            let Ok(resp) = self.client.get(&url).send().await else { continue; };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(val) = resp.json::<serde_json::Value>().await else { continue; };
            let Some(items) = val.pointer("/data/items").and_then(|v| v.as_array()) else { continue; };

            let mut sugs: Vec<(f64, bool, bool, f64, String, String, String)> = Vec::new();
            for item in items {
                let Some(arr) = item.get("suggestions").and_then(|v| v.as_array()) else { continue; };
                for sug in arr {
                    if sug.get("type").and_then(|v| v.as_i64()) != Some(1) {
                        continue;
                    }
                    let lyric_url = sug.get("lyricLink").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                    if !lyric_url.starts_with("http") || checked_urls.contains(&lyric_url) {
                        continue;
                    }
                    let res_t = sug.get("title").and_then(|v| v.as_str()).unwrap_or("").to_string();
                    if Self::is_unwanted_variant(req_title, &res_t) {
                        continue;
                    }
                    let t_sim = fuzzy_text_similarity(&parsed.title, &res_t);
                    if t_sim < 45.0 {
                        continue;
                    }
                    let artists: String = sug
                        .get("artists")
                        .and_then(|v| v.as_array())
                        .map(|a| a.iter().filter_map(|x| x.get("name").and_then(|n| n.as_str())).collect::<Vec<_>>().join(", "))
                        .unwrap_or_default();
                    let sug_dur = sug.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
                    let (dur_ok, dur_delta) = score_candidate_duration(sug_dur, duration, parsed.is_mv, parsed.is_tempo_variant());
                    if !dur_ok {
                        continue;
                    }
                    let (art_ok, has_exp, art_hits) = artist_matches(parsed, &artists);
                    if has_exp && !art_ok && t_sim < 82.0 {
                        continue;
                    }
                    let sc = dur_delta + (t_sim - 50.0) * 4.0 + if art_ok { 400.0 + (art_hits as f64) * 60.0 } else { -120.0 };
                    sugs.push((sc, art_ok, has_exp, sug_dur, res_t, artists, lyric_url));
                }
            }
            sugs.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));

            for (sc, art_ok, has_exp, sug_dur, res_t, artists, lyric_url) in sugs.into_iter().take(3) {
                checked_urls.insert(lyric_url.clone());
                let Ok(lr) = self.client.get(&lyric_url).send().await else { continue; };
                if !lr.status().is_success() {
                    continue;
                }
                let Ok(lrc_txt) = lr.text().await else { continue; };
                let lrc_txt = lrc_txt.trim_start_matches('\u{feff}').to_string();
                let (lines, has_real) = parse_lrc(&lrc_txt, if duration > 30.0 { duration } else { sug_dur });
                if lines.len() < 4 || !Self::is_script_compatible(req_title, &lines, art_ok) {
                    continue;
                }
                let (ts_ok, ts_delta) = validate_lrc_last_timestamp(&lines, duration, parsed.is_tempo_variant());
                if !ts_ok {
                    continue;
                }
                let conf = compute_candidate_confidence(parsed, &res_t, &artists, sug_dur, duration, has_real, art_ok, has_exp, ts_ok);
                let dur_diff = if duration > 30.0 && sug_dur > 30.0 {
                    Some(((sug_dur - duration) * 10.0).round() / 10.0)
                } else {
                    None
                };
                let preview = build_preview(&lines, 4);
                pool.push((
                    sc + ts_delta + if has_real { 1000.0 } else { 0.0 },
                    art_ok,
                    LyricCandidate {
                        title: res_t,
                        artist: artists,
                        source: "ZingMP3".to_string(),
                        source_duration: sug_dur,
                        dur_diff,
                        confidence: conf,
                        synced: true,
                        has_real_timestamps: has_real,
                        preview,
                        lines,
                        raw_lrc: lrc_txt,
                    },
                ));
                if art_ok && conf >= 0.78 {
                    return;
                }
            }
        }
    }

    async fn query_lrclib(
        &self,
        parsed: &ParsedTrack,
        queries: &[String],
        req_title: &str,
        duration: f64,
        pool: &mut Vec<(f64, bool, LyricCandidate)>,
    ) {
        // 1. Exact /api/get first
        if !parsed.title.is_empty() && !parsed.primary_artist().is_empty() {
            let mut url = format!(
                "https://lrclib.net/api/get?track_name={}&artist_name={}",
                urlencoding::encode(&parsed.title),
                urlencoding::encode(parsed.primary_artist())
            );
            if duration > 30.0 && !parsed.is_tempo_variant() {
                url.push_str(&format!("&duration={}", duration.round() as i64));
            }
            let mut resp_opt = self.client.get(&url).send().await.ok();
            if resp_opt.as_ref().map(|r| r.status().as_u16() == 404).unwrap_or(false)
                && (parsed.is_mv || parsed.is_tempo_variant())
            {
                let url_nodur = format!(
                    "https://lrclib.net/api/get?track_name={}&artist_name={}",
                    urlencoding::encode(&parsed.title),
                    urlencoding::encode(parsed.primary_artist())
                );
                resp_opt = self.client.get(&url_nodur).send().await.ok();
            }
            if let Some(resp) = resp_opt {
                if resp.status().is_success() {
                    if let Ok(item) = resp.json::<serde_json::Value>().await {
                        self.ingest_lrclib_item(parsed, req_title, duration, &item, "LRCLIB Exact", pool);
                        if pool.iter().any(|(_, art_ok, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.80) {
                            return;
                        }
                    }
                }
            }
        }

        // 2. Search /api/search
        for q in queries.iter().take(3) {
            let url = format!("https://lrclib.net/api/search?q={}", urlencoding::encode(q));
            let Ok(resp) = self.client.get(&url).send().await else { continue; };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(arr) = resp.json::<Vec<serde_json::Value>>().await else { continue; };
            for item in arr.iter().take(12) {
                self.ingest_lrclib_item(parsed, req_title, duration, item, "LRCLIB Search", pool);
            }
            if pool.iter().any(|(_, art_ok, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.78) {
                break;
            }
        }
    }

    fn ingest_lrclib_item(
        &self,
        parsed: &ParsedTrack,
        req_title: &str,
        duration: f64,
        item: &serde_json::Value,
        source_name: &str,
        pool: &mut Vec<(f64, bool, LyricCandidate)>,
    ) {
        let res_t = item.get("trackName").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let res_a = item.get("artistName").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if res_t.is_empty() || Self::is_unwanted_variant(req_title, &res_t) {
            return;
        }
        let t_sim = fuzzy_text_similarity(&parsed.title, &res_t);
        if t_sim < 45.0 {
            return;
        }
        let item_dur = item.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
        let (art_ok, has_exp, art_hits) = artist_matches(parsed, &res_a);
        if has_exp && !art_ok && t_sim < 84.0 {
            return;
        }

        let synced_str = item.get("syncedLyrics").and_then(|v| v.as_str()).unwrap_or("").trim();
        let plain_str = item.get("plainLyrics").and_then(|v| v.as_str()).unwrap_or("").trim();
        let (raw_txt, is_synced_src) = if !synced_str.is_empty() {
            (synced_str, true)
        } else if !plain_str.is_empty() {
            (plain_str, false)
        } else {
            return;
        };

        let (lines, has_real) = parse_lrc(raw_txt, if duration > 30.0 { duration } else { item_dur });
        if lines.len() < 4 || !Self::is_script_compatible(req_title, &lines, art_ok) {
            return;
        }

        let (mut dur_ok, mut dur_delta) =
            score_candidate_duration(item_dur, duration, parsed.is_mv, parsed.is_tempo_variant());
        let (mut ts_ok, mut ts_delta) = if has_real {
            validate_lrc_last_timestamp(&lines, duration, parsed.is_tempo_variant())
        } else {
            (true, 0.0)
        };

        // Cut-intro / shortened YouTube edit rescue:
        // Never discard a REAL synced LRC of the EXACT song & artist (e.g. 5:03 album version vs 3:35 YT edit)
        // in favor of fake evenly-spaced Plain lyrics!
        let mut cut_intro_rescued = false;
        if has_real && art_ok && t_sim >= 80.0 && duration > 30.0 && item_dur > duration + 12.0 && item_dur <= duration * 1.85 {
            let t_first = lines.first().map(|l| l.time).unwrap_or(0.0);
            let t_last = lines.last().map(|l| l.time).unwrap_or(0.0);
            let sung_span = (t_last - t_first).max(0.0);
            if t_first >= 18.0 || sung_span <= duration + 45.0 {
                dur_ok = true;
                dur_delta = 60.0;
                ts_ok = true;
                ts_delta = 30.0;
                cut_intro_rescued = true;
            }
        }
        if !dur_ok || !ts_ok {
            return;
        }

        let mut conf = compute_candidate_confidence(
            parsed, &res_t, &res_a, item_dur, duration, has_real, art_ok, has_exp, ts_ok,
        );
        if cut_intro_rescued {
            conf = conf.max(0.76);
        }
        let dur_diff = if duration > 30.0 && item_dur > 30.0 {
            Some(((item_dur - duration) * 10.0).round() / 10.0)
        } else {
            None
        };
        let sc = dur_delta
            + ts_delta
            + (t_sim - 50.0) * 4.5
            + if art_ok { 500.0 + (art_hits as f64) * 65.0 } else { -200.0 }
            + if has_real { 1000.0 } else { 0.0 };
        let preview = build_preview(&lines, 4);
        pool.push((
            sc,
            art_ok,
            LyricCandidate {
                title: res_t,
                artist: res_a,
                source: if is_synced_src { source_name.to_string() } else { format!("{source_name} (Plain)") },
                source_duration: item_dur,
                dur_diff,
                confidence: conf,
                synced: true,
                has_real_timestamps: has_real,
                preview,
                lines,
                raw_lrc: raw_txt.to_string(),
            },
        ));
    }

    async fn query_netease(
        &self,
        parsed: &ParsedTrack,
        queries: &[String],
        req_title: &str,
        duration: f64,
        pool: &mut Vec<(f64, bool, LyricCandidate)>,
    ) {
        for q in queries.iter().take(2) {
            let mut form = HashMap::new();
            form.insert("s", q.as_str());
            form.insert("type", "1");
            form.insert("limit", "6");
            form.insert("offset", "0");
            let Ok(resp) = self
                .client
                .post("https://music.163.com/api/cloudsearch/pc")
                .header("Referer", "https://music.163.com/")
                .form(&form)
                .send()
                .await
            else { continue; };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(val) = resp.json::<serde_json::Value>().await else { continue; };
            let Some(songs) = val.pointer("/result/songs").and_then(|v| v.as_array()) else { continue; };

            for song in songs.iter().take(4) {
                let Some(sid) = song.get("id").and_then(|v| v.as_i64()) else { continue; };
                let sname = song.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                if sname.is_empty() || Self::is_unwanted_variant(req_title, &sname) {
                    continue;
                }
                let t_sim = fuzzy_text_similarity(&parsed.title, &sname);
                if t_sim < 45.0 {
                    continue;
                }
                let artists: String = song
                    .get("ar")
                    .or_else(|| song.get("artists"))
                    .and_then(|v| v.as_array())
                    .map(|a| a.iter().filter_map(|x| x.get("name").and_then(|n| n.as_str())).collect::<Vec<_>>().join(", "))
                    .unwrap_or_default();
                let item_dur = song.get("dt").or_else(|| song.get("duration")).and_then(|v| v.as_f64()).unwrap_or(0.0) / 1000.0;
                let (art_ok, has_exp, art_hits) = artist_matches(parsed, &artists);
                if has_exp && !art_ok && t_sim < 84.0 {
                    continue;
                }
                let (mut dur_ok, mut dur_delta) = score_candidate_duration(item_dur, duration, parsed.is_mv, parsed.is_tempo_variant());
                let allow_cut_edit = art_ok && t_sim >= 80.0 && duration > 30.0 && item_dur > duration + 12.0 && item_dur <= duration * 1.85;
                if !dur_ok && !allow_cut_edit {
                    continue;
                }
                let l_url = format!("https://music.163.com/api/song/lyric?os=pc&id={sid}&lv=-1&kv=-1&tv=-1");
                let Ok(lr) = self.client.get(&l_url).header("Referer", "https://music.163.com/").send().await else { continue; };
                if !lr.status().is_success() {
                    continue;
                }
                let Ok(lv) = lr.json::<serde_json::Value>().await else { continue; };
                let lrc_txt = lv.pointer("/lrc/lyric").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                if !lrc_txt.contains('[') {
                    continue;
                }
                let (lines, has_real) = parse_lrc(&lrc_txt, if duration > 30.0 { duration } else { item_dur });
                if lines.len() < 5 || !Self::is_script_compatible(req_title, &lines, art_ok) {
                    continue;
                }
                let (mut ts_ok, mut ts_delta) = validate_lrc_last_timestamp(&lines, duration, parsed.is_tempo_variant());
                let mut cut_rescued = false;
                if has_real && allow_cut_edit && (!dur_ok || !ts_ok) {
                    let t_first = lines.first().map(|l| l.time).unwrap_or(0.0);
                    let t_last = lines.last().map(|l| l.time).unwrap_or(0.0);
                    if t_first >= 18.0 || (t_last - t_first) <= duration + 45.0 {
                        dur_ok = true;
                        dur_delta = 60.0;
                        ts_ok = true;
                        ts_delta = 30.0;
                        cut_rescued = true;
                    }
                }
                if !dur_ok || !ts_ok {
                    continue;
                }
                let mut conf = compute_candidate_confidence(parsed, &sname, &artists, item_dur, duration, has_real, art_ok, has_exp, ts_ok);
                if cut_rescued {
                    conf = conf.max(0.76);
                }
                let dur_diff = if duration > 30.0 && item_dur > 30.0 {
                    Some(((item_dur - duration) * 10.0).round() / 10.0)
                } else {
                    None
                };
                let sc = dur_delta + ts_delta + (t_sim - 50.0) * 4.5 + if art_ok { 500.0 + (art_hits as f64) * 60.0 } else { -200.0 } + 1000.0;
                let preview = build_preview(&lines, 4);
                pool.push((
                    sc,
                    art_ok,
                    LyricCandidate {
                        title: sname,
                        artist: artists,
                        source: "NetEase".to_string(),
                        source_duration: item_dur,
                        dur_diff,
                        confidence: conf,
                        synced: true,
                        has_real_timestamps: has_real,
                        preview,
                        lines,
                        raw_lrc: lrc_txt,
                    },
                ));
                if art_ok && conf >= 0.78 {
                    return;
                }
            }
        }
    }

    /// Identifies the standard original song + synced LRC directly from heard/caption opening lines
    /// (works with BOTH YouTube captions and offline whisper.cpp transcription!).
    pub async fn identify_by_opening_lyrics(
        &self,
        opening_lines: &[(f64, String)],
        duration: f64,
        is_remix: bool,
        version_kind: &str,
    ) -> Option<LyricsResult> {
        if opening_lines.is_empty() {
            return None;
        }
        let mut phrases = Vec::new();
        let mut seen = HashSet::new();
        for (_, txt) in opening_lines {
            let clean = WS_RE.replace_all(txt.trim(), " ").to_string();
            let norm = normalize_unicode_text(&clean);
            if norm.len() >= 10 && (norm.split_whitespace().count() >= 3 || has_intl_script(&clean)) && seen.insert(norm) {
                let clipped: String = clean.chars().take(80).collect();
                phrases.push(clipped);
                if phrases.len() >= 3 {
                    break;
                }
            }
        }
        if phrases.is_empty() {
            return None;
        }

        let mut best: Option<(f64, LyricsResult)> = None;
        let mut seen_ids = HashSet::new();
        let vk = if version_kind != "original" {
            version_kind.to_string()
        } else if is_remix {
            "remix".to_string()
        } else {
            "original".to_string()
        };

        for phrase in &phrases {
            let url = format!("https://lrclib.net/api/search?q={}", urlencoding::encode(phrase));
            let Ok(resp) = self.client.get(&url).send().await else { continue; };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(arr) = resp.json::<Vec<serde_json::Value>>().await else { continue; };
            for item in arr.iter().take(8) {
                let cid = format!("lrc_{}", item.get("id").and_then(|v| v.as_i64()).unwrap_or(0));
                if !seen_ids.insert(cid) {
                    continue;
                }
                let synced = item.get("syncedLyrics").and_then(|v| v.as_str()).unwrap_or("").trim();
                if synced.is_empty() {
                    continue;
                }
                let t = item.get("trackName").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let a = item.get("artistName").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let sd = item.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
                let (lines, has_real) = parse_lrc(synced, if sd > 30.0 { sd } else { duration });
                if !has_real || lines.len() < 5 {
                    continue;
                }
                let (match_sc, anchors) = match_opening_lyrics_to_lrc(opening_lines, &lines);
                if match_sc < 0.56 || anchors.is_empty() {
                    continue;
                }
                let bonus = if !REMIX_HINT_RE.is_match(&t) { 0.05 } else { 0.0 };
                let total = match_sc + bonus;
                if best.as_ref().map(|(s, _)| total > *s).unwrap_or(true) {
                    best = Some((
                        total,
                        LyricsResult {
                            title: t.clone(),
                            artist: a.clone(),
                            source: "LRCLIB (Audio/Opening Lyrics)".to_string(),
                            synced: true,
                            has_real_timestamps: true,
                            uncertain: false,
                            pinned: false,
                            confidence: match_sc.min(0.98),
                            source_duration: sd,
                            track_duration: duration,
                            sync_offset: 0.0,
                            version_kind: vk.clone(),
                            explicit_tempo_scale: None,
                            remix_matched_original: vk != "original",
                            identified_by_opening_lyrics: true,
                            identified_by_fingerprint: false,
                            caption_anchors: anchors,
                            parsed_title: t,
                            parsed_artists: split_artist_names(&a),
                            video_id: String::new(),
                            lines,
                            raw_lrc: synced.to_string(),
                            candidates: Vec::new(),
                        },
                    ));
                }
            }
            if best.as_ref().map(|(s, _)| *s >= 0.85).unwrap_or(false) {
                break;
            }
        }

        // ZingMP3 opening lyric fallback for Vietnamese songs
        if best.as_ref().map(|(s, _)| *s < 0.78).unwrap_or(true) {
            for phrase in phrases.iter().take(2) {
                let url = format!("https://ac.zingmp3.vn/v1/web/ac-suggestions?query={}", urlencoding::encode(phrase));
                let Ok(resp) = self.client.get(&url).send().await else { continue; };
                if !resp.status().is_success() {
                    continue;
                }
                let Ok(val) = resp.json::<serde_json::Value>().await else { continue; };
                let Some(items) = val.pointer("/data/items").and_then(|v| v.as_array()) else { continue; };
                let mut checked = 0usize;
                for item in items {
                    let Some(arr) = item.get("suggestions").and_then(|v| v.as_array()) else { continue; };
                    for sug in arr {
                        if sug.get("type").and_then(|v| v.as_i64()) != Some(1) {
                            continue;
                        }
                        let lurl = sug.get("lyricLink").and_then(|v| v.as_str()).unwrap_or("").trim();
                        if !lurl.starts_with("http") || !seen_ids.insert(lurl.to_string()) {
                            continue;
                        }
                        checked += 1;
                        let Ok(lr) = self.client.get(lurl).send().await else { continue; };
                        let Ok(lrc_txt) = lr.text().await else { continue; };
                        let lrc_txt = lrc_txt.trim_start_matches('\u{feff}').to_string();
                        let t = sug.get("title").and_then(|v| v.as_str()).unwrap_or("").to_string();
                        let a: String = sug
                            .get("artists")
                            .and_then(|v| v.as_array())
                            .map(|x| x.iter().filter_map(|n| n.get("name").and_then(|s| s.as_str())).collect::<Vec<_>>().join(", "))
                            .unwrap_or_default();
                        let sd = sug.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
                        let (lines, has_real) = parse_lrc(&lrc_txt, if sd > 30.0 { sd } else { duration });
                        if !has_real || lines.len() < 5 {
                            continue;
                        }
                        let (match_sc, anchors) = match_opening_lyrics_to_lrc(opening_lines, &lines);
                        if match_sc >= 0.56 && !anchors.is_empty() {
                            let total = match_sc + 0.05;
                            if best.as_ref().map(|(s, _)| total > *s).unwrap_or(true) {
                                best = Some((
                                    total,
                                    LyricsResult {
                                        title: t.clone(),
                                        artist: a.clone(),
                                        source: "ZingMP3 (Audio/Opening Lyrics)".to_string(),
                                        synced: true,
                                        has_real_timestamps: true,
                                        uncertain: false,
                                        pinned: false,
                                        confidence: match_sc.min(0.98),
                                        source_duration: sd,
                                        track_duration: duration,
                                        sync_offset: 0.0,
                                        version_kind: vk.clone(),
                                        explicit_tempo_scale: None,
                                        remix_matched_original: vk != "original",
                                        identified_by_opening_lyrics: true,
                                        identified_by_fingerprint: false,
                                        caption_anchors: anchors,
                                        parsed_title: t,
                                        parsed_artists: split_artist_names(&a),
                                        video_id: String::new(),
                                        lines,
                                        raw_lrc: lrc_txt,
                                        candidates: Vec::new(),
                                    },
                                ));
                            }
                        }
                        if checked >= 3 {
                            break;
                        }
                    }
                    if checked >= 3 {
                        break;
                    }
                }
            }
        }

        best.map(|(_, r)| r)
    }

    pub async fn search_custom(&self, query: &str, target_dur: f64) -> Vec<LyricCandidate> {
        let q = query.trim();
        if q.is_empty() {
            return Vec::new();
        }
        let parsed = parse_track_metadata(q, "", None);
        let queries = Self::build_queries(&parsed, q);
        let mut pool: Vec<(f64, bool, LyricCandidate)> = Vec::new();

        if has_intl_script(q) {
            self.query_lrclib(&parsed, &queries, q, target_dur, &mut pool).await;
            self.query_zingmp3(&parsed, &queries, q, target_dur, &mut pool).await;
            if pool.len() < 3 {
                self.query_netease(&parsed, &queries, q, target_dur, &mut pool).await;
            }
        } else {
            self.query_zingmp3(&parsed, &queries, q, target_dur, &mut pool).await;
            self.query_lrclib(&parsed, &queries, q, target_dur, &mut pool).await;
            if pool.len() < 3 {
                self.query_netease(&parsed, &queries, q, target_dur, &mut pool).await;
            }
        }

        pool.sort_by(|a, b| {
            b.2.has_real_timestamps
                .cmp(&a.2.has_real_timestamps)
                .then_with(|| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal))
        });

        let mut out = Vec::new();
        let mut seen = HashSet::new();
        for (_, _, c) in pool {
            let sig = format!(
                "{}|{}|{}|{}",
                c.source,
                normalize_unicode_text(&c.title),
                normalize_unicode_text(&c.artist),
                (c.source_duration / 3.0).round() as i64
            );
            if seen.insert(sig) {
                out.push(c);
                if out.len() >= 15 {
                    break;
                }
            }
        }
        out
    }
}

#[cfg(test)]
mod by_artist_tests {
    use super::*;

    #[test]
    fn parses_title_by_artist_patterns() {
        let p1 = parse_track_metadata("Orange - by 7!! (Lyrics)", "", None);
        assert_eq!(p1.title, "Orange");
        assert_eq!(p1.artists, vec!["7!!"]);

        let p2 = parse_track_metadata("Orange by 7!!", "", None);
        assert_eq!(p2.title, "Orange");
        assert_eq!(p2.artists, vec!["7!!"]);
    }
}

