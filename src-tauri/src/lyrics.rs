use crate::cache::LyricsCache;
use base64::Engine;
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
    pub order_ambiguous: bool,
    pub artist_from_channel_only: bool,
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

    /// When a 2-segment title like `"A - B"` has no explicit order cue, returns the swapped
    /// hypothesis (`title = B_or_A`, `artists = A_or_B`) so real databases can disambiguate it.
    pub fn swapped_hypothesis(&self) -> Option<ParsedTrack> {
        if !self.order_ambiguous || self.title.trim().is_empty() || self.artists.is_empty() {
            return None;
        }
        let alt_title = self.artist_display();
        let mut alt_artists = split_artist_names(&self.title);
        if alt_artists.is_empty() && !is_record_label_or_channel(&self.title) {
            alt_artists.push(self.title.clone());
        }
        if alt_title.is_empty() || alt_artists.is_empty() {
            return None;
        }
        Some(ParsedTrack {
            title: alt_title,
            artists: alt_artists,
            album: self.album.clone(),
            label: self.label.clone(),
            is_mv: self.is_mv,
            from_structured_meta: false,
            order_ambiguous: false,
            artist_from_channel_only: false,
            version_kind: self.version_kind.clone(),
            explicit_tempo_scale: self.explicit_tempo_scale,
            remix_producer: self.remix_producer.clone(),
        })
    }
}

static NON_ALNUM_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[^a-z0-9\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}\u{0400}-\u{04ff}]+").unwrap()
});
static WS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s+").unwrap());
static HASHTAG_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?:^|\s)#[^\s#]+").unwrap());
static INTL_SCRIPT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}\u{0400}-\u{04ff}]").unwrap()
});
static VI_DIACRITIC_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[ăâđêôơưĂÂĐÊÔƠƯáàảãạắằẳẵặấầẩẫậéèẻẽẹếềểễệíìỉĩịóòỏõọốồổỗộớờởỡợúùủũụứừửữựýỳỷỹỵ]").unwrap()
});
static LABEL_CHANNEL_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\b(?:music|records|record|entertainment|ent\.?|media|channel|tv|studios?|productions?|network|labels?|publishing|distribution|sound|audio|vpop|kpop|jpop|cpop|vietsub|engsub|sub|lyrics?|karaoke|playlist|radio|hub|vevo|1thek|lantis|smtown|pops|grammy|warner|universal|sony|monstercat|spinnin|ncs|nocopyrightsounds|hybe|mnet|kbs|sbs|mbc|colors|7clouds|clouds|vibes?|lofi|chill|anime|ost|nightcore|beats?|fm|tribute|covers?|edits?)\b|nhạc|giải\s*trí|âm\s*nhạc|tuyển\s*tập|góc\s*nhỏ|phụ\s*đề|lời\s*dịch|公式チャンネル|チャンネル)").unwrap()
});
static MV_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\bofficial\s*(?:music\s*)?video\b|\bofficial\s*mv\b|\bm/v\b|\bmv\b|\bpv\b|ミュージックビデオ|公式mv|뮤직비디오|官方mv)").unwrap()
});
static PURE_NOISE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:\bofficial\s+music\s+video\b|\bofficial\s+lyrics?\s+video\b|\bofficial\s+video\b|\bofficial\s+mv\b|\bofficial\s+m/v\b|\bm/v\s+official\b|\bofficial\s+audio\b|\baudio\s+official\b|\bofficial\s+visualizer\b|\bmusic\s+video\b|\bcolor\s+coded(?:\s+lyrics?)?\b|\bhan\s*/\s*rom\s*/\s*eng\b|\bkan\s*/\s*rom\s*/\s*eng\b|\blyrics?\s+video\b|\bvideo\s+lyrics?\b|\bperformance\s+video\b|\bvisualizer\b|\bfull\s+audio\b|\bfull\s+track\b|\bfull\s+ver\.?\b|\bfull\s+hd\b|\bshort\s+ver\.?\b|\btv\s+size\b|\bmv\s+official\b|\bmv\s+hd\b|\bmv\s+4k\b|\bmv\s+lyric\b|\bm/v\b|\bmv\b|\b4k\b|\b8k\b|\b1080p\b|\b60fps\b|\bhd\b|\bhq\b|\bofficial\b|\baudio\b|\blyrics?\b|\bviet\s*sub\b|\beng\s*sub\b|\bsub\s*español\b|\bkar(?:aoke)?\b|\bost\b|\bopening\s*\d?\b|\bending\s*\d?\b|\bop\s*\d\b|\bed\s*\d\b|\btheme\s*song\b|\bpinyin\b|\bromaji\b|\bkanji\b|\bhangul\b|\bremastered\b|\bexplicit\b|\bclean\b|\bteaser\b|\btiktok\b|\btrending\b|\bprod\.?\s*by\b.*$|lời\s*bài\s*hát|lời\s*dịch|phụ\s*đề(?:\s*tiếng\s*việt)?|có\s*lời|bản\s*gốc|bản\s*chuẩn|nhạc\s*trẻ(?:\s*hay)?|nhạc\s*hot|nhạc\s*nhật|nhạc\s*hàn|nhạc\s*hoa|nhạc\s*âu\s*mỹ|ミュージックビデオ|公式mv|公式|歌詞付き|中日歌詞|中日字幕|中文字幕|動態歌詞|动态歌词|官方完整版|官方mv|官方版|完整版|高音質|高画質|纯享版|中字|歌詞|歌词|뮤직비디오|한글가사|뮤비|가사|자막)").unwrap()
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
    Regex::new(r"(?i)(?:^|[\s(\[\-–—])((?:[01]\.\d{1,3}|2\.0{1,2}|\.\d{1,3}))\s*x\b").unwrap()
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
static DECOR_SYMBOL_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[\u{2600}-\u{27BF}\u{1F300}-\u{1FAFF}\u{FE0E}\u{FE0F}]+").unwrap()
});
static LEADING_BRACKET_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"^\s*(?:\(([^()]{1,90})\)|\[([^\[\]]{1,90})\]|【([^】]{1,90})】|（([^（）]{1,90})）|［([^［］]{1,90})］)\s*(.+)$").unwrap()
});
static CONTEXT_BRACKET_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)(?:/|\b(?:ost|op\s*\d*|ed\s*\d*|opening|ending|anime|movie|theme|amv|mad|vietsub|engsub|lyrics?|sub|nightcore|daycore|tiktok|douyin|your\s+name|kimi\s+no\s+na\s+wa|shigatsu|kimetsu|demon\s+slayer|naruto|one\s+piece|attack\s+on\s+titan|jujutsu|chainsaw|oshi\s+no\s+ko|spy\s*x\s*family|frieren|bleach|genshin|honkai)\b|君の名は|鬼滅|進撃|呪術|推しの子|天気の子|すずめ)").unwrap()
});
static SEG_SPLIT_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s*[|｜│┃║•●]\s*|\s+//\s+|\s+/\s+|\s+[-–—－]\s+|\s+[–—－]|[–—－]\s+").unwrap());
static ASYM_DASH_SPLIT_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s+-\s*|\s*-\s+").unwrap());
static TOPIC_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)\s*-\s*topic$").unwrap());
static LRC_TS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\[(\d+):(\d+)(?:[.:](\d+))?\]").unwrap());
static INLINE_TS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"<(\d+):(\d+)(?:[.:](\d+))?>").unwrap());
static LRC_OFFSET_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\[offset\s*:\s*([+-]?\d+)\s*\]$").unwrap());
static LRC_CREDIT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^\s*(?:(?:bài\s*hát|ca\s*sĩ|sáng\s*tác|thể\s*hiện|nhạc\s*sĩ|hòa\s*âm|phối\s*khí|lời\s*bài\s*hát|title|artist|album|composer|lyricist|arranger|producer|performed\s*by|written\s*by|produced\s*by|by|singer|vocal|lyrics\s*by|music\s*by)\s*[:：\-]|(?:作词|作詞|作曲|编曲|編曲|演唱|制作人|製作人|混音|监制|監製|和声|和聲|录音|錄音|封面|推广|推廣|出品|发行|發行|出品/发行|母带|母帶|吉他|贝斯|貝斯|弦乐|弦樂|统筹|統籌|企划|企劃|宣传|宣傳|词|詞|曲|歌|原唱|翻唱)\s*[:：]|「?未经著作权人许可|「?未經著作權人許可|[\u{266a}\u{266b}\*\-~=_•·\.]+$)").unwrap()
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
static INTL_PHRASE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"[\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}](?:[\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}0-9·・,、'’]*[\u{3040}-\u{30ff}\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{ac00}-\u{d7af}\u{0e00}-\u{0e7f}0-9])?").unwrap()
});
static CJK_NOISE_PHRASE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?:官方|字幕|歌詞|歌词|純享|纯享|動態|动态|完整版|合唱版|原唱|翻唱|高音質|高画質|高畫質|無損|无损|現場|现场|音樂|音乐|頻道|频道|中國|中国|新歌聲|新歌声|抖音|熱歌|热歌|爆燃|版$)").unwrap()
});
static YT_TITLE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r#""title":\{"runs":\[\{"text":"([^"]+)"\}\]"#).unwrap()
});

/// Lightweight Traditional -> Simplified CJK character folding for accurate cross-variant matching
/// (e.g. `芒種 / 音闕詩聽` == `芒种 / 音阙诗听`, `燕無歇 / 蔣雪兒` == `燕无歇 / 蒋雪儿`, `大魚` == `大鱼`).
fn fold_trad_to_simp_cjk(c: char) -> char {
    match c {
        '種' => '种', '無' => '无', '蔣' => '蒋', '兒' => '儿', '闕' => '阙', '詩' => '诗',
        '聽' => '听', '魚' => '鱼', '飛' => '飞', '鳥' => '鸟', '蟬' => '蝉', '齊' => '齐',
        '與' => '与', '錯' => '错', '時' => '时', '間' => '间', '夢' => '梦', '愛' => '爱',
        '淚' => '泪', '風' => '风', '雲' => '云', '聲' => '声', '說' => '说', '為' => '为',
        '這' => '这', '個' => '个', '來' => '来', '後' => '后', '裡' => '里', '發' => '发',
        '開' => '开', '關' => '关', '見' => '见', '經' => '经', '過' => '过', '還' => '还',
        '進' => '进', '對' => '对', '會' => '会', '動' => '动', '國' => '国', '學' => '学',
        '實' => '实', '書' => '书', '樂' => '乐', '長' => '长', '門' => '门', '問' => '问',
        '紅' => '红', '藍' => '蓝', '綠' => '绿', '華' => '华', '葉' => '叶', '萬' => '万',
        '歲' => '岁', '難' => '难', '離' => '离', '別' => '别', '願' => '愿', '獨' => '独',
        '傷' => '伤', '戀' => '恋', '溫' => '温', '畫' => '画', '煙' => '烟', '燈' => '灯',
        '塵' => '尘', '劍' => '剑', '俠' => '侠', '龍' => '龙', '鳳' => '凤', '絕' => '绝',
        '緣' => '缘', '邊' => '边', '遠' => '远', '歸' => '归', '點' => '点', '舊' => '旧',
        '雙' => '双', '盡' => '尽', '殘' => '残', '陽' => '阳', '陰' => '阴', '誰' => '谁',
        '該' => '该', '讓' => '让', '請' => '请', '詞' => '词', '語' => '语', '記' => '记',
        '許' => '许', '試' => '试', '話' => '话', '認' => '认', '論' => '论', '謝' => '谢',
        '變' => '变', '頭' => '头', '顏' => '颜', '題' => '题', '馬' => '马', '驚' => '惊',
        '鳴' => '鸣', '黃' => '黄', '趙' => '赵', '陳' => '陈', '張' => '张', '劉' => '刘',
        '楊' => '杨', '鄧' => '邓', '韓' => '韩', '馮' => '冯', '蕭' => '萧', '蘇' => '苏',
        '盧' => '卢', '鍾' => '钟', '譚' => '谭', '陸' => '陆', '韋' => '韦', '賴' => '赖',
        '龔' => '龚', '龐' => '庞', '嚴' => '严', '蘭' => '兰', '蓮' => '莲', '櫻' => '樱',
        '銀' => '银', '鐵' => '铁', '鏡' => '镜', '錦' => '锦', '鎖' => '锁', '銷' => '销',
        '鋒' => '锋', '鎮' => '镇', '靜' => '静', '響' => '响', '頁' => '页', '頂' => '顶',
        '項' => '项', '順' => '顺', '須' => '须', '頌' => '颂', '預' => '预', '領' => '领',
        '頻' => '频', '顆' => '颗', '額' => '额', '顛' => '颠', '顧' => '顾', '顫' => '颤',
        '顯' => '显', '飄' => '飘', '養' => '养', '餘' => '余', '館' => '馆', '驕' => '骄',
        '驗' => '验', '體' => '体', '髮' => '发', '鬆' => '松', '鬧' => '闹', '鬱' => '郁',
        '鮮' => '鲜', '鯨' => '鲸', '鴻' => '鸿', '鵑' => '鹃', '鵝' => '鹅', '鶴' => '鹤',
        '鷹' => '鹰', '麥' => '麦', '麵' => '面', '黨' => '党', '齋' => '斋', '齒' => '齿',
        '齡' => '龄', '龜' => '龟', '淺' => '浅', '滿' => '满', '滅' => '灭', '滄' => '沧',
        '瀟' => '潇', '淵' => '渊', '漁' => '渔', '滾' => '滚', '漢' => '汉', '漲' => '涨',
        '漸' => '渐', '潔' => '洁', '潛' => '潜', '潤' => '润', '濃' => '浓', '濁' => '浊',
        '濕' => '湿', '濟' => '济', '濤' => '涛', '濫' => '滥', '濱' => '滨', '灘' => '滩',
        '灣' => '湾', '靈' => '灵', '燭' => '烛', '爛' => '烂', '燦' => '灿', '爭' => '争',
        '爾' => '尔', '牆' => '墙', '獻' => '献', '瑪' => '玛', '現' => '现', '環' => '环',
        '璽' => '玺', '瓊' => '琼', '產' => '产', '異' => '异', '當' => '当', '疊' => '叠',
        '癡' => '痴', '盤' => '盘', '睜' => '睁', '硃' => '朱', '確' => '确', '碼' => '码',
        '禮' => '礼', '禱' => '祷', '禪' => '禅', '稱' => '称', '穩' => '稳', '窮' => '穷',
        '筆' => '笔', '箏' => '筝', '箋' => '笺', '節' => '节', '範' => '范', '簡' => '简',
        '簫' => '箫', '簾' => '帘', '籃' => '篮', '籟' => '籁', '籠' => '笼', '約' => '约',
        '級' => '级', '紀' => '纪', '純' => '纯', '紙' => '纸', '紛' => '纷', '紋' => '纹',
        '線' => '线', '練' => '练', '組' => '组', '細' => '细', '織' => '织', '終' => '终',
        '絆' => '绊', '結' => '结', '繞' => '绕', '繪' => '绘', '給' => '给', '絡' => '络',
        '統' => '统', '絲' => '丝', '絳' => '绛', '絹' => '绢', '繼' => '继', '續' => '续',
        '維' => '维', '綿' => '绵', '緊' => '紧', '緋' => '绯', '緒' => '绪', '編' => '编',
        '緩' => '缓', '緬' => '缅', '縮' => '缩', '縱' => '纵', '總' => '总', '縷' => '缕',
        '纖' => '纤', '纏' => '缠', '纓' => '缨', '聖' => '圣', '聞' => '闻', '聯' => '联',
        '聰' => '聪', '勝' => '胜', '臨' => '临', '舉' => '举', '豔' => '艳', '藝' => '艺',
        '蒼' => '苍', '蘋' => '苹', '莊' => '庄', '藥' => '药', '處' => '处', '虛' => '虚',
        '號' => '号', '螢' => '萤', '蠟' => '蜡', '衛' => '卫', '衝' => '冲', '補' => '补',
        '裝' => '装', '裏' => '里', '製' => '制', '複' => '复', '襲' => '袭', '覺' => '觉',
        '覽' => '览', '觀' => '观', '觸' => '触', '計' => '计', '訊' => '讯', '訪' => '访',
        '設' => '设', '訴' => '诉', '評' => '评', '詠' => '咏', '誤' => '误', '調' => '调',
        '談' => '谈', '謎' => '谜', '謠' => '谣', '謙' => '谦', '講' => '讲', '證' => '证',
        '識' => '识', '譜' => '谱', '譯' => '译', '議' => '议', '護' => '护', '譽' => '誉',
        '讀' => '读', '讚' => '赞', '負' => '负', '財' => '财', '貧' => '贫', '貴' => '贵',
        '買' => '买', '費' => '费', '賀' => '贺', '資' => '资', '賞' => '赏', '賣' => '卖',
        '賦' => '赋', '質' => '质', '贈' => '赠', '贏' => '赢', '趕' => '赶', '跡' => '迹',
        '躍' => '跃', '車' => '车', '軌' => '轨', '軒' => '轩', '轉' => '转', '輪' => '轮',
        '輕' => '轻', '載' => '载', '輩' => '辈', '輝' => '辉', '辭' => '辞', '達' => '达',
        '違' => '违', '遙' => '遥', '遲' => '迟', '遷' => '迁', '選' => '选', '遺' => '遗',
        '鄉' => '乡', '鄭' => '郑', '鄰' => '邻', '釀' => '酿', '釋' => '释', '鐘' => '钟',
        '鋼' => '钢', '錄' => '录', '錢' => '钱', '錫' => '锡', '閃' => '闪', '閉' => '闭',
        '閒' => '闲', '悶' => '闷', '閣' => '阁', '閱' => '阅', '陣' => '阵', '階' => '阶',
        '際' => '际', '隨' => '随', '險' => '险', '隱' => '隐', '隻' => '只', '雜' => '杂',
        '雞' => '鸡', '電' => '电', '霧' => '雾', '靂' => '雳', '飯' => '饭', '飲' => '饮',
        '飾' => '饰', '馳' => '驰', '驅' => '驱', '駿' => '骏', '騎' => '骑', '騰' => '腾',
        '鯉' => '鲤', '鴉' => '鸦', '鴨' => '鸭', '鴿' => '鸽', '鵲' => '鹊', '鵬' => '鹏',
        '鹽' => '盐', '麗' => '丽',
        _ => c,
    }
}

/// Extracts the native CJK/Hangul/Kana song title + artist from bilingual YouTube titles like:
/// - `[Vietsub] Dữ Thiên Tề (Sánh Ngang Trời) - Chỉ Tiêm Tiếu || 新·与天齐 - 指尖笑`
/// - `[Vietsub+Pinyin] Phi điểu và ve sầu 飞鸟和蝉 - Nhậm Nhiên 任然`
/// - `Dữ Thiên Tề (Sánh Ngang Trời) - Chỉ Tiêm Tiếu (指尖笑) | 新·与天齐`
/// - `[Vietsub] Đại ngư - Châu Thâm | 周深 - 大鱼`
/// - `[Vietsub] Mang Chủng || 芒種 - 音闕詩聽 (feat.趙方婧)`
/// Strips leading context/series/anime brackets (e.g. `(君の名は / Kimi no Na wa)`, `[Your Name OST]`,
/// `[Vietsub + Lyrics]`) when followed by the actual song title + artist, while PRESERVING Japanese
/// `【Artist】SongTitle` patterns where only a single song title segment follows the bracket!
pub fn strip_leading_context_brackets(raw: &str) -> String {
    let mut cur = raw.trim().to_string();
    for _ in 0..4 {
        let Some(caps) = LEADING_BRACKET_RE.captures(&cur) else {
            break;
        };
        let inner = caps
            .get(1)
            .or_else(|| caps.get(2))
            .or_else(|| caps.get(3))
            .or_else(|| caps.get(4))
            .or_else(|| caps.get(5))
            .map(|m| m.as_str().trim())
            .unwrap_or("");
        let rest = caps.get(6).map(|m| m.as_str().trim()).unwrap_or("");
        if rest.chars().count() < 3 {
            break;
        }
        let rest_content_segs = SEG_SPLIT_RE
            .split(rest)
            .map(|s| s.trim())
            .filter(|s| !s.is_empty() && !is_pure_noise_segment(s))
            .count();
        let should_strip = is_pure_noise_segment(inner)
            || is_record_label_or_channel(inner)
            || CONTEXT_BRACKET_RE.is_match(inner)
            || rest_content_segs >= 2;
        if should_strip {
            cur = rest.to_string();
        } else {
            break;
        }
    }
    cur
}

pub fn extract_native_intl_hypothesis(raw_title: &str, base_parsed: &ParsedTrack) -> Option<ParsedTrack> {
    let cleaned_lead = strip_leading_context_brackets(&DECOR_SYMBOL_RE.replace_all(raw_title, " "));
    if !has_intl_script(&cleaned_lead) {
        return None;
    }
    let norm_raw = cleaned_lead.replace('\u{3000}', " ");
    let no_hash = HASHTAG_RE.replace_all(&norm_raw, " ");
    let no_noise = PURE_NOISE_RE.replace_all(&no_hash, " ");

    // Track CJK phrases wrapped in book/quote marks `《新·与天齐》`, `「...」`, `『...』`
    let quoted_norms: HashSet<String> = CJK_QUOTE_RE
        .captures_iter(&no_noise)
        .map(|c| normalize_unicode_text(&c[1]))
        .filter(|s| !s.is_empty())
        .collect();

    let mut phrases: Vec<String> = Vec::new();
    let mut seen: HashSet<String> = HashSet::new();

    for m in INTL_PHRASE_RE.find_iter(&no_noise) {
        let p = m
            .as_str()
            .trim_matches(|c: char| "·・,、'’ ".contains(c))
            .trim()
            .to_string();
        let char_len = p.chars().count();
        if char_len == 0 || char_len > 18 {
            continue;
        }
        if is_pure_noise_segment(&p)
            || is_record_label_or_channel(&p)
            || CJK_NOISE_PHRASE_RE.is_match(&p)
        {
            continue;
        }
        let norm = normalize_unicode_text(&p);
        if norm.is_empty() || !seen.insert(norm) {
            continue;
        }
        phrases.push(p);
    }

    if phrases.is_empty() {
        return None;
    }

    let (title, artists, order_ambiguous) = if phrases.len() >= 2 {
        if let Some(qi) = phrases
            .iter()
            .position(|p| quoted_norms.contains(&normalize_unicode_text(p)))
        {
            let t = phrases[qi].clone();
            let arts: Vec<String> = phrases
                .iter()
                .enumerate()
                .filter(|(i, _)| *i != qi)
                .take(2)
                .map(|(_, s)| s.clone())
                .collect();
            (t, arts, false)
        } else {
            let t = phrases[0].clone();
            let arts: Vec<String> = phrases[1..phrases.len().min(3)].to_vec();
            (t, arts, true)
        }
    } else {
        // Single CJK phrase (e.g. "[Vietsub] Mắt Mũi Môi - TAEYANG | 눈,코,입"):
        // Skip if it's already just a featured artist in base_parsed (e.g. "Cry for me - Michita ft 愛海")!
        let p0_norm = normalize_unicode_text(&phrases[0]);
        if base_parsed
            .artists
            .iter()
            .any(|a| normalize_unicode_text(a) == p0_norm)
        {
            return None;
        }
        // Keep non-Vietnamese Latin artist if present (e.g. "TAEYANG", "YOASOBI")
        let latin_arts: Vec<String> = base_parsed
            .artists
            .iter()
            .filter(|a| !has_vietnamese_diacritics(a) && !has_intl_script(a))
            .cloned()
            .collect();
        (phrases[0].clone(), latin_arts, false)
    };

    // If base_parsed already IS this exact native CJK hypothesis, no duplicate needed
    if normalize_unicode_text(&base_parsed.title) == normalize_unicode_text(&title)
        && !artists.is_empty()
        && normalize_unicode_text(base_parsed.primary_artist()) == normalize_unicode_text(&artists[0])
    {
        return None;
    }

    Some(ParsedTrack {
        title,
        artists,
        album: base_parsed.album.clone(),
        label: String::new(),
        is_mv: base_parsed.is_mv,
        from_structured_meta: false,
        order_ambiguous,
        artist_from_channel_only: false,
        version_kind: base_parsed.version_kind.clone(),
        explicit_tempo_scale: base_parsed.explicit_tempo_scale,
        remix_producer: base_parsed.remix_producer.clone(),
    })
}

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
    let nfkc: String = text.nfkc().map(fold_trad_to_simp_cjk).collect();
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
        // Dice coefficient prevents short unrelated titles ("Get Away With Anything") from getting
        // a bogus 100% overlap score against longer unrelated sentences ("She can get away with anything").
        ((2.0 * inter) / (ta.len() + tb.len()) as f64) * 100.0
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
    let s = DECOR_SYMBOL_RE.replace_all(s, " ");
    let s = PAREN_RE.replace_all(&s, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) || CONTEXT_BRACKET_RE.is_match(&caps[1]) {
            " ".to_string()
        } else {
            caps[0].to_string()
        }
    });
    let s = LENT_RE.replace_all(&s, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) || CONTEXT_BRACKET_RE.is_match(&caps[1]) {
            " ".to_string()
        } else {
            format!(" {} ", caps[1].trim())
        }
    });
    let s = PURE_NOISE_RE.replace_all(&s, " ");
    let s = REMIX_STRIP_RE.replace_all(&s, " ");
    let s = WS_RE.replace_all(&s, " ");
    let mut trimmed = s
        .trim_matches(|c: char| "-|:+&·•●—–｜：／/\"'“”‘’ \t".contains(c))
        .to_string();
    // Clean stray unmatched closing or opening parentheses left from broken bracket pairs
    if trimmed.contains(')') && !trimmed.contains('(') {
        trimmed = trimmed.replace(')', " ");
    }
    if trimmed.contains('(') && !trimmed.contains(')') {
        trimmed = trimmed.replace('(', " ");
    }
    WS_RE.replace_all(&trimmed, " ").trim().to_string()
}

pub fn classify_track_version(
    raw_title: &str,
    raw_artist: &str,
) -> (String, Option<f64>, String) {
    let t = raw_title.trim();
    let a = raw_artist.trim();

    let mut explicit_scale: Option<f64> = None;
    if let Some(caps) = EXPLICIT_SPEED_X_RE.captures(t) {
        let raw_num = caps[1].trim();
        let normalized_num = if raw_num.starts_with('.') {
            format!("0{raw_num}")
        } else {
            raw_num.to_string()
        };
        if let Ok(v) = normalized_num.parse::<f64>() {
            if (0.50..=2.00).contains(&v) && (v - 1.0).abs() >= 0.01 {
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
    let raw_t_full = DECOR_SYMBOL_RE
        .replace_all(&HASHTAG_RE.replace_all(&raw_title.replace('\u{3000}', " "), " "), " ")
        .trim()
        .to_string();
    let raw_a = DECOR_SYMBOL_RE
        .replace_all(&raw_artist.replace('\u{3000}', " "), " ")
        .trim()
        .to_string();
    let is_mv = MV_RE.is_match(&raw_t_full);
    let (version_kind, explicit_tempo_scale, remix_producer) = classify_track_version(&raw_t_full, &raw_a);
    let raw_t = strip_leading_context_brackets(&raw_t_full);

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
            let mut from_ch_only = false;
            let mut artists = split_artist_names(yt_artist);
            if artists.is_empty() {
                let (ca, _) = clean_channel_artist(&raw_a);
                if !ca.is_empty() {
                    artists = split_artist_names(&ca);
                    if artists.is_empty() {
                        artists.push(ca);
                    }
                    from_ch_only = true;
                }
            }
            return ParsedTrack {
                title: yt_track.to_string(),
                artists,
                album: meta.album.trim().to_string(),
                label: String::new(),
                is_mv,
                from_structured_meta: true,
                order_ambiguous: false,
                artist_from_channel_only: from_ch_only,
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
            order_ambiguous: false,
            artist_from_channel_only: !ch_artist.is_empty(),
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
            || CONTEXT_BRACKET_RE.is_match(inner)
            || REMIX_HINT_RE.is_match(inner)
            || SPEED_UP_RE.is_match(inner)
            || SLOWED_RE.is_match(inner)
        {
            return " ".to_string();
        }
        caps[0].to_string()
    });
    let work = LENT_RE.replace_all(&work, |caps: &regex::Captures| {
        if is_pure_noise_segment(&caps[1]) || CONTEXT_BRACKET_RE.is_match(&caps[1]) {
            " ".to_string()
        } else {
            format!(" | {} | ", caps[1].trim())
        }
    });
    let work = Regex::new(r"[「」『』《》〈〉]").unwrap().replace_all(&work, " ");

    let mut raw_segments: Vec<String> = SEG_SPLIT_RE
        .split(&work)
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    // Handle asymmetric dash like "Nàng Thơ- Hoàng Dũng" / "Nàng Thơ -Hoàng Dũng" without breaking "M-TP"
    if raw_segments.len() == 1 {
        let alt_segs: Vec<String> = ASYM_DASH_SPLIT_RE
            .split(&raw_segments[0])
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect();
        if alt_segs.len() >= 2 && alt_segs.iter().all(|s| s.chars().count() >= 2) {
            raw_segments = alt_segs;
        }
    }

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
    let mut order_ambiguous = false;
    let mut artist_from_channel_only = false;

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
            artist_from_channel_only = true;
        }
    } else if content_segments.len() == 1 {
        let seg0 = &content_segments[0];
        let mut got_title_artist = false;
        if let Some(m) = INLINE_FEAT_RE.captures(seg0) {
            title_out = seg0[..m.get(0).unwrap().start()].trim().to_string();
            artists_out.extend(split_artist_names(&m[1]));
            got_title_artist = !artists_out.is_empty();
        } else if let Some(m) = INLINE_BY_RE.captures(seg0) {
            title_out = m[1].trim().to_string();
            artists_out.extend(split_artist_names(m[2].trim()));
            got_title_artist = !artists_out.is_empty();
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
            if !got_title_artist && bracket_feat_artists.is_empty() {
                artist_from_channel_only = true;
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
        } else if !chan_indices.is_empty() && title_idx.is_none() {
            // Channel match is stronger than `ft.` so "Powfu - death bed ft. beabadoobee" keeps Powfu as artist!
            artist_idx = Some(chan_indices[0]);
            title_idx = (0..content_segments.len()).find(|&i| Some(i) != artist_idx);
        } else if !feat_indices.is_empty() && title_idx.is_none() {
            let fi = feat_indices[0];
            // If 2 segments and seg[1] is "Song Title ft. Guest" (without comma-separated artist list),
            // treat as Artist - Title ft. Guest while keeping order_ambiguous=true for dual-hypothesis check!
            let seg_fi = &content_segments[fi];
            if content_segments.len() == 2
                && fi == 1
                && INLINE_FEAT_RE.is_match(seg_fi)
                && !seg_fi.contains(',')
                && !seg_fi.contains('&')
                && !seg_fi.contains('、')
            {
                artist_idx = Some(0);
                title_idx = Some(1);
                order_ambiguous = true;
            } else {
                artist_idx = Some(fi);
                title_idx = (0..content_segments.len()).find(|&i| Some(i) != artist_idx);
            }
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
            order_ambiguous = true;
        } else {
            artist_idx = Some(0);
            title_idx = Some(1);
            order_ambiguous = true;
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
        order_ambiguous,
        artist_from_channel_only,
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
    if diff <= 3.5 {
        return (true, 320.0);
    }
    if diff <= 6.0 {
        return (true, 230.0);
    }
    if allow_remix_fallback {
        let ratio = target_dur / cand_dur.max(1.0);
        if (0.72..=1.38).contains(&ratio) {
            return (true, 140.0);
        }
        // Remixes of long movie/ballad songs (e.g. 3:35 Maxone Remix vs 5:50 Nandemonaiya movie ver.)
        if (0.50..=1.80).contains(&ratio) {
            return (true, 35.0);
        }
        return (false, -600.0);
    }
    if is_mv {
        if diff <= 18.0 { return (true, 90.0); }
        if diff <= 35.0 { return (true, -40.0); }
        if diff <= 65.0 { return (true, -190.0); }
        return (false, -900.0);
    }
    if diff <= 12.0 { return (true, 40.0); }
    if diff <= 22.0 { return (true, -120.0); }
    if diff <= 40.0 { return (true, -320.0); }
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
    if t_last <= target_dur + 3.5 {
        return (true, 45.0);
    }
    if allow_remix_fallback && t_last <= (target_dur * 1.90 + 15.0) {
        return (true, 20.0);
    }
    // Many YouTube uploads fade out or cut 4-18s of instrumental outro earlier than studio audio
    if t_last <= target_dur + 18.0 {
        return (true, -35.0);
    }
    if t_first > 22.0 && (t_last - t_first) < (target_dur - 4.0) {
        return (true, -45.0);
    }
    (false, -600.0)
}

/// Computes the highest title similarity between a query title and a database candidate title,
/// stripping candidate wrapper noise (`Ed Sheeran - Shape of You`, `Title (Artist)`,
/// `Ed_Sheeran_-_Shape_of_You_[Official_Video]`, `アイドル - Idol`, `Love Options(연애의 조건)`).
pub fn best_title_similarity(query_title: &str, cand_title: &str, cand_artist: &str) -> f64 {
    let q = query_title.trim();
    let c = cand_title.trim();
    if q.is_empty() || c.is_empty() {
        return 0.0;
    }
    let mut best = fuzzy_text_similarity(q, c);
    let spaced = WS_RE.replace_all(&c.replace('_', " "), " ").trim().to_string();
    if spaced != c {
        best = best.max(fuzzy_text_similarity(q, &spaced));
    }

    let stripped = strip_noise_from_segment(&spaced);
    if !stripped.is_empty() {
        best = best.max(fuzzy_text_similarity(q, &stripped));
    }

    // Strip parenthesized suffixes like "(Sơn Tùng M-TP)", "(feat. ...)", "(연애의 조건)"
    let no_paren = WS_RE
        .replace_all(&PAREN_RE.replace_all(&spaced, " "), " ")
        .trim()
        .to_string();
    if !no_paren.is_empty() {
        let np_clean = strip_noise_from_segment(&no_paren);
        if !np_clean.is_empty() {
            best = best.max(fuzzy_text_similarity(q, &np_clean));
        }
    }
    // Check inside parentheses too for bilingual aliases like "オレンジ (Orange)" or "Love Options(연애의 조건)"
    for caps in PAREN_RE.captures_iter(&spaced) {
        let inner = strip_noise_from_segment(&caps[1]);
        if inner.chars().count() >= 2 && !is_record_label_or_channel(&inner) {
            best = best.max(fuzzy_text_similarity(q, &inner));
        }
    }

    // Strip candidate artist prefix/suffix from candidate title (common on LRCLIB: "Ed Sheeran - Shape Of You")
    let ca_norm = normalize_unicode_text(cand_artist);
    for seg in SEG_SPLIT_RE.split(&spaced) {
        let sc = strip_noise_from_segment(seg);
        if sc.chars().count() < 2 {
            continue;
        }
        let sc_norm = normalize_unicode_text(&sc);
        if !ca_norm.is_empty() && (sc_norm == ca_norm || fuzzy_text_similarity(&sc_norm, &ca_norm) >= 85.0) {
            continue;
        }
        best = best.max(fuzzy_text_similarity(q, &sc));
        let sc_np = strip_noise_from_segment(&PAREN_RE.replace_all(&sc, " "));
        if !sc_np.is_empty() {
            best = best.max(fuzzy_text_similarity(q, &sc_np));
        }
    }

    let res_p = parse_track_metadata(&spaced, cand_artist, None);
    if !res_p.title.is_empty() {
        best = best.max(fuzzy_text_similarity(q, &res_p.title));
    }
    best
}

pub fn is_cross_script_artist_pair(parsed_artists: &[String], res_artist: &str) -> bool {
    if parsed_artists.is_empty() || res_artist.trim().is_empty() {
        return false;
    }
    let res_intl = has_intl_script(res_artist);
    let non_empty: Vec<&str> = parsed_artists
        .iter()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty())
        .collect();
    if non_empty.is_empty() {
        return false;
    }
    // Only treat as a cross-script spelling difference (e.g. "Kenshi Yonezu" vs "米津玄師")
    // when ALL parsed artists use a different script than `res_artist`. If a Latin artist like
    // "Michita" is present alongside "愛海", another Latin artist like "Violet Skies" is NOT a
    // cross-script spelling of "Michita"!
    non_empty.iter().all(|pa| has_intl_script(pa) != res_intl)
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
        if (pnorm == "7" && res_norm.contains("seven oops"))
            || (res_norm == "7" && pnorm.contains("seven oops"))
        {
            hits += 1;
            continue;
        }
        if pnorm.chars().count() <= 2 {
            // Exact word-boundary match for 2-char artists like 'Vũ.', 'IU', 'CL', '7!!'
            if res_tokens.contains(pnorm.as_str()) || res_norm == pnorm {
                hits += 1;
            }
        } else {
            let p_tokens: Vec<&str> = pnorm.split_whitespace().collect();
            let all_tokens_match = p_tokens.len() >= 2
                && p_tokens.iter().all(|t| res_tokens.contains(*t));
            if all_tokens_match
                || res_norm.contains(&pnorm)
                || pnorm.contains(&res_norm)
                || fuzzy_text_similarity(&pnorm, &res_norm) >= 75.0
            {
                hits += 1;
            } else if has_intl_script(&pnorm) && has_intl_script(&res_norm) {
                // For CJK artist stage names (e.g. "是七叔呢" vs "七叔（叶泽浩）"), a 2-char contiguous
                // CJK overlap is a strong match!
                let p_chars: Vec<char> = pnorm.chars().filter(|c| !c.is_whitespace()).collect();
                let mut matched_cjk = false;
                for w in p_chars.windows(2) {
                    let sub: String = w.iter().collect();
                    if has_intl_script(&sub) && res_norm.contains(&sub) {
                        matched_cjk = true;
                        break;
                    }
                }
                if matched_cjk {
                    hits += 1;
                }
            }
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
    let t_sim = best_title_similarity(&parsed.title, res_title, res_artist) / 100.0;
    let mut a_sim = 0.0_f64;
    if !parsed.artists.is_empty() && !res_artist.is_empty() {
        a_sim = fuzzy_text_similarity(&parsed.artist_display(), res_artist) / 100.0;
        for pa in &parsed.artists {
            a_sim = a_sim.max(fuzzy_text_similarity(pa, res_artist) / 100.0);
        }
    }

    let cross_script = is_cross_script_artist_pair(&parsed.artists, res_artist);

    let mut conf = 0.48 * t_sim;
    if artist_matched {
        conf += 0.30 + 0.08 * a_sim;
    } else if parsed.artist_from_channel_only {
        // Uploader YouTube channel name != singer (e.g. 7clouds, fan lyrics channel): stay neutral!
        conf += 0.14;
    } else if has_explicit_artist && cross_script && t_sim >= 0.80 {
        // Romaji/English artist vs Kanji/Hangul/Hanzi artist (e.g. Kenshi Yonezu vs 米津玄師)
        conf += 0.12;
    } else if has_explicit_artist {
        conf += 0.14 * a_sim - 0.16;
    } else {
        conf += 0.16;
    }

    if target_dur > 30.0 && cand_dur > 30.0 {
        let diff = (cand_dur - target_dur).abs();
        let ratio = target_dur / cand_dur.max(1.0);
        if diff <= 3.5 {
            conf += 0.16;
        } else if diff <= 6.5 {
            conf += 0.12;
        } else if diff <= 15.0 {
            conf += if parsed.is_mv { 0.08 } else { 0.05 };
        } else if parsed.is_tempo_variant() && (0.62..=1.65).contains(&ratio) {
            conf += 0.10;
        } else if diff <= 30.0 {
            conf -= if parsed.is_mv { 0.03 } else { 0.08 };
        } else {
            conf -= if parsed.is_mv { 0.14 } else { 0.22 };
        }
    } else {
        conf += 0.05;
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
                if parsed.artist_from_channel_only {
                    // For unknown YouTube channel names, query the clean title FIRST so "Title 7clouds" never blocks hits!
                    add(parsed.title.clone());
                    add(format!("{} {}", parsed.title, parsed.primary_artist()));
                } else {
                    add(format!("{} {}", parsed.title, parsed.primary_artist()));
                }
            }
            if parsed.artists.len() >= 2 {
                add(format!("{} {} {}", parsed.title, parsed.artists[0], parsed.artists[1]));
            }
            add(parsed.title.clone());
        }
        // If 2-segment title order is ambiguous (e.g. "Nàng Thơ - Hoàng Dũng" vs "Hoàng Dũng - Nàng Thơ"),
        // also include the alternate segment as a standalone title query in case the artist has CJK/alias spelling!
        if let Some(alt) = parsed.swapped_hypothesis() {
            if !alt.title.is_empty() {
                if !alt.primary_artist().is_empty() {
                    add(format!("{} {}", alt.title, alt.primary_artist()));
                }
                add(alt.title);
            }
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
        for bad in [
            "instrumental",
            "off vocal",
            "karaoke",
            "backing track",
            "type beat",
            "piano version",
            "music box",
            "violin instrumental",
            "cello version",
            "tribute to",
            "8-bit",
        ] {
            if cand_low.contains(bad) && !req_low.contains(bad) {
                return true;
            }
        }
        false
    }

    /// Detects unrequested cover / acoustic / live / lofi / remix variants so studio originals
    /// always outrank covers (e.g. Ed Sheeran's "Shape of You" beats "Shape Of You (Cover)").
    fn unrequested_variant_penalty(req_title: &str, cand_title: &str) -> (f64, f64) {
        let req_low = req_title.to_lowercase();
        let cand_low = cand_title.to_lowercase();
        for tag in ["cover", "acoustic", "lofi", "lo-fi", "live at", "live ver", "(live)", "nightcore", "remix"] {
            if cand_low.contains(tag) && !req_low.contains(tag) {
                return (-320.0, -0.22);
            }
        }
        (0.0, 0.0)
    }

    fn is_script_compatible(clean_title: &str, lines: &[LyricLine], artist_matched: bool) -> bool {
        if clean_title.is_empty() || lines.is_empty() {
            return true;
        }
        let sample: String = lines.iter().take(18).map(|l| l.text.as_str()).collect();
        let non_ws: String = sample.chars().filter(|c| !c.is_whitespace()).collect();
        if non_ws.chars().count() < 10 {
            return true;
        }
        let intl_hits = INTL_SCRIPT_RE.find_iter(&non_ws).count();
        // ONLY enforce Vietnamese script match when the CLEAN song title itself has Vietnamese diacritics
        // (never trigger from YouTube wrapper tags like "[Vietsub + Lời dịch] Orange - 7!!").
        if has_vietnamese_diacritics(clean_title) && !has_intl_script(clean_title) {
            if intl_hits >= 12 && (intl_hits as f64 / non_ws.chars().count().max(1) as f64) >= 0.25 {
                return false;
            }
            if !artist_matched && VI_DIACRITIC_RE.find_iter(&sample).count() < 2 {
                return false;
            }
        }
        if !artist_matched && has_intl_script(clean_title) && intl_hits < 3 {
            return false;
        }
        true
    }

    /// Quick pre-filter on `(res_title, res_artist, cand_dur)` BEFORE downloading lyric bodies.
    /// Checks BOTH `parsed` AND `parsed.swapped_hypothesis()` so `Title - Artist` YouTube videos
    /// are NEVER discarded during candidate pre-filtering!
    fn precheck_candidate_dual(
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        res_title: &str,
        res_artist: &str,
        cand_dur: f64,
        target_dur: f64,
    ) -> Option<(f64, bool, bool)> {
        let eval_one = |hyp: &ParsedTrack, swapped: bool| -> Option<(f64, bool, bool)> {
            let t_sim = best_title_similarity(&hyp.title, res_title, res_artist);
            if t_sim < 45.0 {
                return None;
            }
            let (art_ok, has_exp, art_hits) = artist_matches(hyp, res_artist);
            let strict_artist = has_exp
                && !hyp.artist_from_channel_only
                && !is_cross_script_artist_pair(&hyp.artists, res_artist);
            if strict_artist && !art_ok && t_sim < 78.0 {
                return None;
            }
            let (mut dur_ok, mut dur_delta) =
                score_candidate_duration(cand_dur, target_dur, hyp.is_mv, hyp.is_tempo_variant());
            // Allow MV / cut-intro / shortened YouTube edits when title & artist are a strong match
            if !dur_ok && t_sim >= 76.0 && (art_ok || !strict_artist) && target_dur > 30.0 && cand_dur > 30.0 {
                let diff = (cand_dur - target_dur).abs();
                if diff <= 65.0 || (cand_dur > target_dur && cand_dur <= target_dur * 1.90) {
                    dur_ok = true;
                    dur_delta = -60.0;
                }
            }
            if !dur_ok {
                return None;
            }
            let sc = dur_delta
                + (t_sim - 50.0) * 4.5
                + if art_ok {
                    460.0 + (art_hits as f64) * 60.0
                } else if strict_artist {
                    -140.0
                } else {
                    40.0
                };
            Some((sc, art_ok, swapped))
        };

        let a = eval_one(parsed, false);
        let b = alt_parsed.and_then(|h| eval_one(h, true));
        match (a, b) {
            (Some(va), Some(vb)) => Some(if vb.0 > va.0 { vb } else { va }),
            (Some(va), None) => Some(va),
            (None, Some(vb)) => Some(vb),
            (None, None) => None,
        }
    }

    /// Full scoring of a fetched lyric candidate against BOTH `parsed` and `alt_parsed`.
    /// Returns `(score, art_ok, matched_swapped, confidence, t_sim)`.
    fn evaluate_candidate_dual(
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        req_title: &str,
        res_title: &str,
        res_artist: &str,
        cand_dur: f64,
        target_dur: f64,
        lines: &[LyricLine],
        has_real: bool,
    ) -> Option<(f64, bool, bool, f64, f64)> {
        let (var_sc_pen, var_conf_pen) = Self::unrequested_variant_penalty(req_title, res_title);
        let eval_one = |hyp: &ParsedTrack, swapped: bool| -> Option<(f64, bool, bool, f64, f64)> {
            let t_sim = best_title_similarity(&hyp.title, res_title, res_artist);
            if t_sim < 45.0 {
                return None;
            }
            let (art_ok, has_exp, art_hits) = artist_matches(hyp, res_artist);
            let strict_artist = has_exp
                && !hyp.artist_from_channel_only
                && !is_cross_script_artist_pair(&hyp.artists, res_artist);
            if strict_artist && !art_ok && t_sim < 78.0 {
                return None;
            }
            if !Self::is_script_compatible(&hyp.title, lines, art_ok) {
                return None;
            }

            let (mut dur_ok, mut dur_delta) =
                score_candidate_duration(cand_dur, target_dur, hyp.is_mv, hyp.is_tempo_variant());
            let (mut ts_ok, mut ts_delta) = if has_real {
                validate_lrc_last_timestamp(lines, target_dur, hyp.is_tempo_variant())
            } else {
                (true, 0.0)
            };

            // Cut-intro / YouTube MV intro-outro / shortened edit rescue across ALL 4 sources:
            // Require confirmed artist match (or near-exact title + moderate diff) so random meme/speech
            // videos with a 50s duration mismatch NEVER falsely rescue an unrelated song!
            let mut cut_or_mv_rescued = false;
            if has_real && t_sim >= 78.0 && target_dur > 30.0 && (art_ok || (!strict_artist && t_sim >= 94.0)) {
                let diff = (cand_dur - target_dur).abs();
                let allow_big_cut = art_ok || diff <= 30.0;
                if allow_big_cut && cand_dur > target_dur + 12.0 && cand_dur <= target_dur * 1.90 {
                    let t_first = lines.first().map(|l| l.time).unwrap_or(0.0);
                    let t_last = lines.last().map(|l| l.time).unwrap_or(0.0);
                    let sung_span = (t_last - t_first).max(0.0);
                    if t_first >= 18.0 || sung_span <= target_dur + 45.0 {
                        dur_ok = true;
                        dur_delta = 60.0;
                        ts_ok = true;
                        ts_delta = 30.0;
                        cut_or_mv_rescued = true;
                    }
                } else if !dur_ok && allow_big_cut && diff <= 65.0 && ts_ok {
                    // Official MV with long intro/outro where title didn't literally include "MV"
                    dur_ok = true;
                    dur_delta = -40.0;
                    cut_or_mv_rescued = true;
                }
            }
            if !dur_ok || !ts_ok {
                return None;
            }

            let mut conf = compute_candidate_confidence(
                hyp, res_title, res_artist, cand_dur, target_dur, has_real, art_ok, has_exp, ts_ok,
            );
            if cut_or_mv_rescued && art_ok {
                conf = conf.max(0.76);
            }
            conf = (conf + var_conf_pen).clamp(0.0, 1.0);
            let rt_norm = normalize_unicode_text(res_title);
            let ra_norm = normalize_unicode_text(res_artist);
            let same_title_art_pen = if !ra_norm.is_empty()
                && (rt_norm == ra_norm
                    || (rt_norm.len() >= 6 && ra_norm.contains(&rt_norm) && res_artist.contains(" - ")))
            {
                -110.0
            } else {
                0.0
            };
            let sc = dur_delta
                + ts_delta
                + var_sc_pen
                + same_title_art_pen
                + (t_sim - 50.0) * 4.5
                + if art_ok {
                    500.0 + (art_hits as f64) * 65.0
                } else if strict_artist {
                    -200.0
                } else {
                    40.0
                }
                + if has_real { 1000.0 } else { 0.0 };
            Some((sc, art_ok, swapped, conf, t_sim))
        };

        let a = eval_one(parsed, false);
        let b = alt_parsed.and_then(|h| eval_one(h, true));
        match (a, b) {
            (Some(va), Some(vb)) => {
                if (vb.3 - va.3).abs() > 0.03 {
                    Some(if vb.3 > va.3 { vb } else { va })
                } else {
                    Some(if vb.0 > va.0 { vb } else { va })
                }
            }
            (Some(va), None) => Some(va),
            (None, Some(vb)) => Some(vb),
            (None, None) => None,
        }
    }

    /// Stage-2 canonical metadata lookup via Apple iTunes Search API (US + Japan in parallel, free, no API key).
    /// Bridges messy YouTube / Anime / Romaji / alias titles (e.g. `Orange 7!!` -> `Orange` / `seven oops`,
    /// `Nandemonaiya Kamishiraishi Mone` -> `なんでもないや` / `上白石萌音` AND `Nandemo Naiya` / `Mone Kamishiraishi`)
    /// into canonical studio metadata in both Latin and native Japanese scripts!
    async fn fetch_itunes_canonical(&self, parsed: &ParsedTrack, raw_title: &str) -> Vec<ParsedTrack> {
        let mut terms = Vec::new();
        if !parsed.title.is_empty() && !parsed.primary_artist().is_empty() && !parsed.artist_from_channel_only {
            terms.push(format!("{} {}", parsed.title, parsed.primary_artist()));
        }
        if !parsed.title.is_empty() {
            terms.push(parsed.title.clone());
        }
        if terms.is_empty() {
            let s = strip_noise_from_segment(raw_title);
            if !s.is_empty() {
                terms.push(s);
            }
        }
        let Some(term) = terms.first() else {
            return Vec::new();
        };
        let enc = urlencoding::encode(term);
        let url_us = format!("https://itunes.apple.com/search?entity=song&limit=4&term={enc}");
        let url_jp = format!("https://itunes.apple.com/search?entity=song&country=JP&limit=4&term={enc}");

        let fetch_json = |u: String| {
            let cli = self.client.clone();
            async move {
                let resp = cli.get(&u).timeout(std::time::Duration::from_secs(4)).send().await.ok()?;
                if !resp.status().is_success() {
                    return None;
                }
                resp.json::<serde_json::Value>().await.ok()
            }
        };

        let (us_val, jp_val) = tokio::join!(fetch_json(url_us), fetch_json(url_jp));
        let alt = parsed.swapped_hypothesis();
        let req_low = raw_title.to_lowercase();

        let is_bad_variant = |t: &str| {
            if Self::is_unwanted_variant(raw_title, t) {
                return true;
            }
            let t_low = t.to_lowercase();
            (t_low.contains("cover") || t_low.contains("acoustic") || t_low.contains("remix"))
                && !req_low.contains("cover")
                && !req_low.contains("acoustic")
        };

        let mut us_match: Option<(ParsedTrack, i64)> = None;
        if let Some(results) = us_val.as_ref().and_then(|v| v.get("results")).and_then(|v| v.as_array()) {
            for item in results {
                let t = item.get("trackName").and_then(|v| v.as_str()).unwrap_or("").trim();
                let a = item.get("artistName").and_then(|v| v.as_str()).unwrap_or("").trim();
                if t.is_empty() || a.is_empty() || is_bad_variant(t) {
                    continue;
                }
                let sim_a = best_title_similarity(&parsed.title, t, a);
                let sim_b = alt.as_ref().map(|h| best_title_similarity(&h.title, t, a)).unwrap_or(0.0);
                let (art_ok_a, _, _) = artist_matches(parsed, a);
                let art_ok_b = alt.as_ref().map(|h| artist_matches(h, a).0).unwrap_or(false);
                if sim_a.max(sim_b) >= 58.0 || art_ok_a || art_ok_b {
                    let mut artists = split_artist_names(a);
                    if artists.is_empty() {
                        artists.push(a.to_string());
                    }
                    let ms = item.get("trackTimeMillis").and_then(|v| v.as_i64()).unwrap_or(0);
                    us_match = Some((
                        ParsedTrack {
                            title: strip_noise_from_segment(t),
                            artists,
                            album: item.get("collectionName").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                            label: String::new(),
                            is_mv: parsed.is_mv,
                            from_structured_meta: true,
                            order_ambiguous: false,
                            artist_from_channel_only: false,
                            version_kind: parsed.version_kind.clone(),
                            explicit_tempo_scale: parsed.explicit_tempo_scale,
                            remix_producer: parsed.remix_producer.clone(),
                        },
                        ms,
                    ));
                    break;
                }
            }
        }

        let mut out: Vec<ParsedTrack> = Vec::new();
        // Check JP iTunes for native Kana/Kanji canonical title + artist (e.g. "なんでもないや" / "上白石萌音")!
        if let Some(results) = jp_val.as_ref().and_then(|v| v.get("results")).and_then(|v| v.as_array()) {
            let us_ms = us_match.as_ref().map(|(_, ms)| *ms).unwrap_or(0);
            let has_explicit_artist_q = !parsed.primary_artist().is_empty() && !parsed.artist_from_channel_only;
            for (idx, item) in results.iter().enumerate() {
                let t = item.get("trackName").and_then(|v| v.as_str()).unwrap_or("").trim();
                let a = item.get("artistName").and_then(|v| v.as_str()).unwrap_or("").trim();
                if t.is_empty() || a.is_empty() || is_bad_variant(t) {
                    continue;
                }
                if !has_intl_script(t) && !has_intl_script(a) {
                    continue;
                }
                let ms = item.get("trackTimeMillis").and_then(|v| v.as_i64()).unwrap_or(0);
                let dur_correlates = us_ms > 30_000 && ms > 30_000 && (ms - us_ms).abs() <= 3500;
                let sim_a = best_title_similarity(&parsed.title, t, a);
                let (art_ok_a, _, _) = artist_matches(parsed, a);
                // Accept JP native hit if its track duration matches the validated US iTunes hit (±3.5s),
                // OR title/artist matches directly, OR it's the #1 JP result for an explicit Title+Artist query!
                if dur_correlates || sim_a >= 62.0 || art_ok_a || (idx == 0 && has_explicit_artist_q && us_match.is_some()) {
                    let mut artists = split_artist_names(a);
                    if artists.is_empty() {
                        artists.push(a.to_string());
                    }
                    // Strip trailing "(movie ver.)" / "(TV Size)" suffix cleanly so NetEase & LRCLIB match all versions!
                    let clean_t = WS_RE
                        .replace_all(&PAREN_RE.replace_all(t, " "), " ")
                        .trim()
                        .to_string();
                    let final_t = if clean_t.chars().count() >= 2 {
                        clean_t
                    } else {
                        strip_noise_from_segment(t)
                    };
                    out.push(ParsedTrack {
                        title: final_t,
                        artists,
                        album: item.get("collectionName").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                        label: String::new(),
                        is_mv: parsed.is_mv,
                        from_structured_meta: true,
                        order_ambiguous: false,
                        artist_from_channel_only: false,
                        version_kind: parsed.version_kind.clone(),
                        explicit_tempo_scale: parsed.explicit_tempo_scale,
                        remix_producer: parsed.remix_producer.clone(),
                    });
                    break;
                }
            }
        }

        if let Some((us_p, _)) = us_match {
            out.push(us_p);
        }
        out
    }

    /// Discovers the original native CJK / Japanese / Korean `(title, artist)` for a Vietnamese or
    /// Latin song query (e.g. `"Dữ Thiên Tề Chỉ Tiêm Tiếu"` -> `("新·与天齐", "指尖笑")`,
    /// `"Thời Không Sai Lệch Ngải Thần"` -> `("错位时空", "艾辰")`) by mining bilingual Vietsub
    /// video titles from YouTube search (fast ~350ms, zero API key, works for brand-new Douyin/Asian tracks!).
    async fn resolve_bilingual_native_via_youtube(
        &self,
        parsed: &ParsedTrack,
        raw_query: &str,
    ) -> Vec<ParsedTrack> {
        let clean_q = WS_RE
            .replace_all(
                &strip_noise_from_segment(raw_query),
                " ",
            )
            .trim()
            .to_string();
        let search_base = if !clean_q.is_empty() {
            clean_q
        } else if !parsed.title.is_empty() {
            format!("{} {}", parsed.title, parsed.primary_artist()).trim().to_string()
        } else {
            return Vec::new();
        };
        if search_base.chars().count() < 3 {
            return Vec::new();
        }

        let url = format!(
            "https://www.youtube.com/results?search_query={}",
            urlencoding::encode(&format!("{search_base} vietsub"))
        );
        let Ok(resp) = self
            .client
            .get(&url)
            .header(
                "User-Agent",
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            )
            .header("Accept-Language", "vi-VN,vi;q=0.9,en;q=0.8")
            .timeout(std::time::Duration::from_secs(5))
            .send()
            .await
        else {
            return Vec::new();
        };
        if !resp.status().is_success() {
            return Vec::new();
        }
        let Ok(html) = resp.text().await else {
            return Vec::new();
        };

        let stop_words: HashSet<&str> = [
            "vietsub", "lyrics", "lyric", "pinyin", "karaoke", "official", "mv", "full",
            "tiktok", "douyin", "nhac", "hoa", "trung", "nhat", "han", "audio", "ver", "version",
            "by", "ft", "feat", "and", "va",
        ]
        .into_iter()
        .collect();

        // Primary title tokens we MUST see overlap with so unrelated songs by the same singer are filtered out!
        let title_norm = normalize_unicode_text(&parsed.title);
        let title_tokens: Vec<String> = title_norm
            .split_whitespace()
            .filter(|w| w.len() >= 2 && !stop_words.contains(*w))
            .map(|w| w.to_string())
            .collect();
        let all_q_tokens: Vec<String> = normalize_unicode_text(&search_base)
            .split_whitespace()
            .filter(|w| w.len() >= 2 && !stop_words.contains(*w))
            .map(|w| w.to_string())
            .collect();

        let mut votes: HashMap<String, (f64, ParsedTrack)> = HashMap::new();
        let mut seen_titles = HashSet::new();

        for cap in YT_TITLE_RE.captures_iter(&html).take(24) {
            let raw_t = cap[1]
                .replace("\\u0026", "&")
                .replace("\\\"", "\"")
                .replace("\\\\", "\\");
            if !has_intl_script(&raw_t) || !seen_titles.insert(raw_t.clone()) {
                continue;
            }
            let yt_norm = normalize_unicode_text(&raw_t);

            // Relevance check: Latin/Vietnamese part of the YouTube video title must actually match our query!
            let title_cov = if !title_tokens.is_empty() {
                let hits = title_tokens.iter().filter(|t| yt_norm.contains(t.as_str())).count();
                hits as f64 / title_tokens.len() as f64
            } else {
                0.0
            };
            let all_cov = if !all_q_tokens.is_empty() {
                let hits = all_q_tokens.iter().filter(|t| yt_norm.contains(t.as_str())).count();
                hits as f64 / all_q_tokens.len() as f64
            } else {
                0.0
            };

            // Also check swapped title if parsed.order_ambiguous (e.g. user searched "Dữ Thiên Tề - Chỉ Tiêm Tiếu")
            let swapped_cov = parsed
                .swapped_hypothesis()
                .map(|alt| {
                    let alt_toks: Vec<String> = normalize_unicode_text(&alt.title)
                        .split_whitespace()
                        .filter(|w| w.len() >= 2 && !stop_words.contains(*w))
                        .map(|w| w.to_string())
                        .collect();
                    if alt_toks.is_empty() {
                        0.0
                    } else {
                        alt_toks.iter().filter(|t| yt_norm.contains(t.as_str())).count() as f64
                            / alt_toks.len() as f64
                    }
                })
                .unwrap_or(0.0);

            let best_title_cov = title_cov.max(swapped_cov);
            if best_title_cov < 0.55 && all_cov < 0.60 {
                continue;
            }

            let Some(mut nat) = extract_native_intl_hypothesis(&raw_t, parsed) else {
                continue;
            };
            // Always allow dual-hypothesis on extracted bilingual pairs since YouTube titles vary between
            // "Title - Artist" and "Artist - Title"
            if !nat.artists.is_empty() {
                nat.order_ambiguous = true;
            }
            let key = format!(
                "{}|{}",
                normalize_unicode_text(&nat.title),
                normalize_unicode_text(nat.primary_artist())
            );
            let weight = best_title_cov * 2.0
                + all_cov
                + if !nat.artists.is_empty() { 0.8 } else { 0.0 };
            votes
                .entry(key)
                .and_modify(|(sc, existing)| {
                    *sc += weight;
                    if existing.artists.is_empty() && !nat.artists.is_empty() {
                        *existing = nat.clone();
                    }
                })
                .or_insert((weight, nat));
        }

        let mut ranked: Vec<(f64, ParsedTrack)> = votes.into_values().collect();
        ranked.sort_by(|a, b| b.0.total_cmp(&a.0));
        ranked.into_iter().take(2).map(|(_, p)| p).collect()
    }

    /// Queries KuGou Music's open lyrics database (the #1 source for Chinese/Douyin/C-Pop songs
    /// like `指尖笑 - 新·与天齐`, `艾辰`, `周深`, `任然`, `音阙诗听`, `是七叔呢`, plus K-Pop/J-Pop).
    async fn query_kugou(
        &self,
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        queries: &[String],
        req_title: &str,
        duration: f64,
    ) -> Vec<(f64, bool, bool, LyricCandidate)> {
        let mut pool = Vec::new();
        let mut checked_hashes = HashSet::new();
        for q in queries.iter().take(2) {
            let search_url = format!(
                "http://mobilecdn.kugou.com/api/v3/search/song?format=json&keyword={}&page=1&pagesize=5",
                urlencoding::encode(q)
            );
            let Ok(resp) = self
                .client
                .get(&search_url)
                .timeout(std::time::Duration::from_secs(4))
                .send()
                .await
            else {
                continue;
            };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(val) = resp.json::<serde_json::Value>().await else {
                continue;
            };
            let Some(info) = val.pointer("/data/info").and_then(|v| v.as_array()) else {
                continue;
            };

            let mut matched_songs: Vec<(f64, String, String, String, f64)> = Vec::new();
            for s in info.iter().take(5) {
                let hash = s.get("hash").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                if hash.is_empty() || checked_hashes.contains(&hash) {
                    continue;
                }
                let sname = s.get("songname").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                let singer = s.get("singername").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                if sname.is_empty() || Self::is_unwanted_variant(req_title, &sname) {
                    continue;
                }
                let dur = s.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
                let Some((pre_sc, _, _)) =
                    Self::precheck_candidate_dual(parsed, alt_parsed, &sname, &singer, dur, duration)
                else {
                    continue;
                };
                matched_songs.push((pre_sc, hash, sname, singer, dur));
            }
            matched_songs.sort_by(|a, b| b.0.total_cmp(&a.0));

            for (_, hash, sname, singer, dur) in matched_songs.into_iter().take(3) {
                if !checked_hashes.insert(hash.clone()) {
                    continue;
                }
                let dur_ms = (dur * 1000.0).round() as i64;
                let l_search_url = format!(
                    "http://lyrics.kugou.com/search?ver=1&man=yes&client=pc&keyword={}&duration={}&hash={}",
                    urlencoding::encode(&sname),
                    dur_ms,
                    urlencoding::encode(&hash)
                );
                let Ok(ls_resp) = self
                    .client
                    .get(&l_search_url)
                    .timeout(std::time::Duration::from_secs(4))
                    .send()
                    .await
                else {
                    continue;
                };
                if !ls_resp.status().is_success() {
                    continue;
                }
                let Ok(ls_val) = ls_resp.json::<serde_json::Value>().await else {
                    continue;
                };
                let Some(cands) = ls_val.get("candidates").and_then(|v| v.as_array()) else {
                    continue;
                };
                let Some(c0) = cands.first() else {
                    continue;
                };
                let cid = c0.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let akey = c0.get("accesskey").and_then(|v| v.as_str()).unwrap_or("");
                if cid.is_empty() || akey.is_empty() {
                    continue;
                }
                let dl_url = format!(
                    "http://lyrics.kugou.com/download?ver=1&client=pc&id={}&accesskey={}&fmt=lrc&charset=utf8",
                    urlencoding::encode(cid),
                    urlencoding::encode(akey)
                );
                let Ok(dl_resp) = self
                    .client
                    .get(&dl_url)
                    .timeout(std::time::Duration::from_secs(4))
                    .send()
                    .await
                else {
                    continue;
                };
                if !dl_resp.status().is_success() {
                    continue;
                }
                let Ok(dl_val) = dl_resp.json::<serde_json::Value>().await else {
                    continue;
                };
                let b64 = dl_val.get("content").and_then(|v| v.as_str()).unwrap_or("");
                let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(b64.trim()) else {
                    continue;
                };
                let lrc_txt = String::from_utf8_lossy(&bytes)
                    .trim_start_matches('\u{feff}')
                    .to_string();
                let (lines, has_real) = parse_lrc(&lrc_txt, if duration > 30.0 { duration } else { dur });
                if lines.len() < 4 {
                    continue;
                }
                let Some((sc, art_ok, swapped, conf, _)) = Self::evaluate_candidate_dual(
                    parsed, alt_parsed, req_title, &sname, &singer, dur, duration, &lines, has_real,
                ) else {
                    continue;
                };
                let dur_diff = if duration > 30.0 && dur > 30.0 {
                    Some(((dur - duration) * 10.0).round() / 10.0)
                } else {
                    None
                };
                let preview = build_preview(&lines, 4);
                pool.push((
                    sc,
                    art_ok,
                    swapped,
                    LyricCandidate {
                        title: sname,
                        artist: singer,
                        source: "KuGou".to_string(),
                        source_duration: dur,
                        dur_diff,
                        confidence: conf,
                        synced: true,
                        has_real_timestamps: has_real,
                        preview,
                        lines,
                        raw_lrc: lrc_txt,
                    },
                ));
                if art_ok && has_real && conf >= 0.85 {
                    return pool;
                }
            }
        }
        pool
    }

    /// Runs ZingMP3 + LRCLIB + NetEase (+ KuGou whenever CJK/Asian script is present) in parallel!
    async fn query_all_sources(
        &self,
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        req_title: &str,
        duration: f64,
        include_kugou: bool,
    ) -> Vec<(f64, bool, bool, LyricCandidate)> {
        let queries = Self::build_queries(parsed, req_title);
        let mut pool = Vec::new();
        if include_kugou {
            let (p_z, p_l, p_n, p_k) = tokio::join!(
                self.query_zingmp3(parsed, alt_parsed, &queries, req_title, duration),
                self.query_lrclib(parsed, alt_parsed, &queries, req_title, duration),
                self.query_netease(parsed, alt_parsed, &queries, req_title, duration),
                self.query_kugou(parsed, alt_parsed, &queries, req_title, duration),
            );
            pool.extend(p_z);
            pool.extend(p_l);
            pool.extend(p_n);
            pool.extend(p_k);
        } else {
            let (p_z, p_l, p_n) = tokio::join!(
                self.query_zingmp3(parsed, alt_parsed, &queries, req_title, duration),
                self.query_lrclib(parsed, alt_parsed, &queries, req_title, duration),
                self.query_netease(parsed, alt_parsed, &queries, req_title, duration),
            );
            pool.extend(p_z);
            pool.extend(p_l);
            pool.extend(p_n);
        }
        pool
    }

    pub async fn fetch_lyrics(
        &self,
        title: &str,
        artist: &str,
        duration: f64,
        video_id: &str,
        ytdlp_meta: Option<&YtDlpMeta>,
    ) -> Option<LyricsResult> {
        self.fetch_lyrics_with_options(title, artist, duration, video_id, ytdlp_meta, false)
            .await
    }

    pub async fn fetch_lyrics_with_options(
        &self,
        title: &str,
        artist: &str,
        duration: f64,
        video_id: &str,
        ytdlp_meta: Option<&YtDlpMeta>,
        bypass_cache: bool,
    ) -> Option<LyricsResult> {
        if title.trim().is_empty() {
            return None;
        }
        let parsed = parse_track_metadata(title, artist, ytdlp_meta);
        let alt_parsed = parsed.swapped_hypothesis();
        let native_hyp = extract_native_intl_hypothesis(title, &parsed);
        let eff_artist = if !parsed.artists.is_empty() {
            parsed.artist_display()
        } else {
            artist.trim().to_string()
        };

        // 1. Check stable cache first (unless bypassing cache to refresh candidates / unpin)
        let cache_hit = if bypass_cache {
            None
        } else {
            self.cache
                .get_stable(video_id, &parsed.title, &eff_artist, duration, title, artist)
                .or_else(|| {
                    alt_parsed.as_ref().and_then(|alt| {
                        self.cache
                            .get_stable(video_id, &alt.title, &alt.artist_display(), duration, "", "")
                    })
                })
                .or_else(|| {
                    native_hyp.as_ref().and_then(|nat| {
                        self.cache
                            .get_stable(video_id, &nat.title, &nat.artist_display(), duration, "", "")
                    })
                })
        };
        if let Some(cached_val) = cache_hit {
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

        // 2. Stage 1: Parallel multi-source search across ZingMP3 + LRCLIB + NetEase (+ KuGou for CJK).
        //    For bilingual titles like "[Vietsub] Dữ Thiên Tề - Chỉ Tiêm Tiếu || 新·与天齐 - 指尖笑",
        //    search BOTH the native CJK pair AND the Latin/Vietnamese pair in parallel!
        let has_cjk_in_title = has_intl_script(title) || has_intl_script(artist);
        let mut pool: Vec<(f64, bool, bool, LyricCandidate)> = Vec::new();
        if let Some(ref nat) = native_hyp {
            let nat_alt = nat.swapped_hypothesis();
            let (p_nat, p_base) = tokio::join!(
                self.query_all_sources(nat, nat_alt.as_ref(), title, duration, true),
                self.query_all_sources(&parsed, alt_parsed.as_ref(), title, duration, has_cjk_in_title),
            );
            pool.extend(p_nat);
            pool.extend(p_base);
        } else {
            pool.extend(
                self.query_all_sources(&parsed, alt_parsed.as_ref(), title, duration, has_cjk_in_title)
                    .await,
            );
        }

        // Check if Stage 1 already found a truly confident synced match (not just a wrong-artist
        // Vietnamese "Lời Việt" cover like "Mang Chủng — Thái Quỳnh" at conf=0.54 when the user
        // is actually playing "[Vietsub] Mang Chủng - Âm Khuyết Thi Thính"!).
        let has_strong_synced = pool.iter().any(|(_, art_ok, _, c)| {
            c.has_real_timestamps && (c.confidence >= 0.76 || (*art_ok && c.confidence >= 0.64))
        });

        // 3. Stage 2 Automatic Rescue: if Stage 1 missed or only found a low-confidence / wrong-artist match,
        //    run iTunes Canonicalization (US + JP native script bridge!) AND YouTube Bilingual Bridge in parallel!
        if !has_strong_synced {
            let parsed_title_is_latin = !has_intl_script(&parsed.title);
            let yt_q = if !parsed.primary_artist().is_empty() && !parsed.artist_from_channel_only {
                format!("{} {}", parsed.title, parsed.primary_artist())
            } else {
                parsed.title.clone()
            };
            let (itunes_list, yt_natives) = tokio::join!(
                self.fetch_itunes_canonical(&parsed, title),
                async {
                    if parsed_title_is_latin {
                        self.resolve_bilingual_native_via_youtube(&parsed, &yt_q).await
                    } else {
                        Vec::new()
                    }
                }
            );

            let mut rescue_hyps: Vec<(ParsedTrack, bool)> = Vec::new();
            // Put iTunes JP/US canonical studio metadata FIRST (highest accuracy for Japanese/Korean/English songs!)
            for canon in itunes_list {
                let want_kg = has_intl_script(&canon.title) || has_intl_script(canon.primary_artist());
                rescue_hyps.push((canon, want_kg));
            }
            for nat in yt_natives {
                rescue_hyps.push((nat, true));
            }

            for (rhyp, use_kugou) in rescue_hyps {
                let ralt = rhyp.swapped_hypothesis();
                let r_pool = self
                    .query_all_sources(&rhyp, ralt.as_ref(), &rhyp.title, duration, use_kugou)
                    .await;
                let got_strong = r_pool
                    .iter()
                    .any(|(_, art_ok, _, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.78);
                pool.extend(r_pool);
                if got_strong {
                    break;
                }
            }
        }

        // Sort pool best-first: real synced LRC > higher confidence > higher composite score
        pool.sort_by(|a, b| {
            let sync_cmp = b.3.has_real_timestamps.cmp(&a.3.has_real_timestamps);
            if sync_cmp != std::cmp::Ordering::Equal {
                return sync_cmp;
            }
            let conf_cmp = b.3.confidence.total_cmp(&a.3.confidence);
            if (b.3.confidence - a.3.confidence).abs() > 0.03 {
                return conf_cmp;
            }
            b.0.total_cmp(&a.0)
        });

        // Deduplicate top-8 candidates for 'Wrong Lyrics?' picker
        let mut top5: Vec<LyricCandidate> = Vec::new();
        let mut seen = HashSet::new();
        for (_, _, _, c) in &pool {
            let sig = format!(
                "{}|{}|{}|{}",
                c.source,
                normalize_unicode_text(&c.title),
                normalize_unicode_text(&c.artist),
                (c.source_duration / 3.0).round() as i64
            );
            if seen.insert(sig) {
                top5.push(c.clone());
                if top5.len() >= 8 {
                    break;
                }
            }
        }

        if let Some((_, _, matched_swapped, best)) = pool.first() {
            let winner_parsed = if *matched_swapped {
                alt_parsed.as_ref().unwrap_or(&parsed)
            } else {
                &parsed
            };
            let best_t_sim = best_title_similarity(&winner_parsed.title, &best.title, &best.artist);
            let dur_close = duration <= 30.0
                || best.source_duration <= 30.0
                || (best.source_duration - duration).abs() <= 15.0;
            let eff_threshold = if best.has_real_timestamps && best_t_sim >= 82.0 && dur_close {
                0.47
            } else {
                CONFIDENCE_THRESHOLD
            };

            if best.confidence < eff_threshold {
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
                parsed_title: winner_parsed.title.clone(),
                parsed_artists: winner_parsed.artists.clone(),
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
                if *matched_swapped {
                    self.cache.set_stable(
                        &val,
                        video_id,
                        &winner_parsed.title,
                        &winner_parsed.artist_display(),
                        duration,
                        false,
                    );
                }
            }
            return Some(res);
        }
        None
    }

    async fn query_zingmp3(
        &self,
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        queries: &[String],
        req_title: &str,
        duration: f64,
    ) -> Vec<(f64, bool, bool, LyricCandidate)> {
        let mut pool = Vec::new();
        let mut checked_urls = HashSet::new();
        for q in queries.iter().take(4) {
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

            let mut sugs: Vec<(f64, f64, String, String, String)> = Vec::new();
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
                    if res_t.is_empty() || Self::is_unwanted_variant(req_title, &res_t) {
                        continue;
                    }
                    let artists: String = sug
                        .get("artists")
                        .and_then(|v| v.as_array())
                        .map(|a| a.iter().filter_map(|x| x.get("name").and_then(|n| n.as_str())).collect::<Vec<_>>().join(", "))
                        .unwrap_or_default();
                    let sug_dur = sug.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
                    let Some((pre_sc, _, _)) =
                        Self::precheck_candidate_dual(parsed, alt_parsed, &res_t, &artists, sug_dur, duration)
                    else {
                        continue;
                    };
                    sugs.push((pre_sc, sug_dur, res_t, artists, lyric_url));
                }
            }
            sugs.sort_by(|a, b| b.0.total_cmp(&a.0));

            for (_, sug_dur, res_t, artists, lyric_url) in sugs.into_iter().take(4) {
                if !checked_urls.insert(lyric_url.clone()) {
                    continue;
                }
                let Ok(lr) = self.client.get(&lyric_url).send().await else { continue; };
                if !lr.status().is_success() {
                    continue;
                }
                let Ok(lrc_txt) = lr.text().await else { continue; };
                let lrc_txt = lrc_txt.trim_start_matches('\u{feff}').to_string();
                let (lines, has_real) = parse_lrc(&lrc_txt, if duration > 30.0 { duration } else { sug_dur });
                if lines.len() < 4 {
                    continue;
                }
                let Some((sc, art_ok, swapped, conf, _)) = Self::evaluate_candidate_dual(
                    parsed, alt_parsed, req_title, &res_t, &artists, sug_dur, duration, &lines, has_real,
                ) else {
                    continue;
                };
                let dur_diff = if duration > 30.0 && sug_dur > 30.0 {
                    Some(((sug_dur - duration) * 10.0).round() / 10.0)
                } else {
                    None
                };
                let preview = build_preview(&lines, 4);
                pool.push((
                    sc,
                    art_ok,
                    swapped,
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
                if art_ok && has_real && conf >= 0.82 {
                    return pool;
                }
            }
        }
        pool
    }

    async fn query_lrclib(
        &self,
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        queries: &[String],
        req_title: &str,
        duration: f64,
    ) -> Vec<(f64, bool, bool, LyricCandidate)> {
        let mut pool = Vec::new();
        let mut seen_ids = HashSet::new();

        // 1. Exact /api/get for primary hypothesis (and swapped hypothesis if ambiguous!)
        let mut exact_hyps: Vec<&ParsedTrack> = vec![parsed];
        if let Some(alt) = alt_parsed {
            exact_hyps.push(alt);
        }
        for hyp in exact_hyps {
            if hyp.title.is_empty() || hyp.primary_artist().is_empty() || hyp.artist_from_channel_only {
                continue;
            }
            let mut url = format!(
                "https://lrclib.net/api/get?track_name={}&artist_name={}",
                urlencoding::encode(&hyp.title),
                urlencoding::encode(hyp.primary_artist())
            );
            if duration > 30.0 && !hyp.is_tempo_variant() {
                url.push_str(&format!("&duration={}", duration.round() as i64));
            }
            let mut resp_opt = self.client.get(&url).send().await.ok();
            if resp_opt.as_ref().map(|r| r.status().as_u16() == 404).unwrap_or(false) {
                // Retry without duration constraint (YouTube MV / intro-outro / cut edit!)
                let url_nodur = format!(
                    "https://lrclib.net/api/get?track_name={}&artist_name={}",
                    urlencoding::encode(&hyp.title),
                    urlencoding::encode(hyp.primary_artist())
                );
                resp_opt = self.client.get(&url_nodur).send().await.ok();
            }
            if let Some(resp) = resp_opt {
                if resp.status().is_success() {
                    if let Ok(item) = resp.json::<serde_json::Value>().await {
                        self.ingest_lrclib_item(
                            parsed,
                            alt_parsed,
                            req_title,
                            duration,
                            &item,
                            "LRCLIB Exact",
                            &mut seen_ids,
                            &mut pool,
                        );
                        if pool.iter().any(|(_, art_ok, _, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.84) {
                            return pool;
                        }
                    }
                }
            }
        }

        // 2. Search /api/search across up to 4 deduplicated queries
        for q in queries.iter().take(4) {
            let url = format!("https://lrclib.net/api/search?q={}", urlencoding::encode(q));
            let Ok(resp) = self.client.get(&url).send().await else { continue; };
            if !resp.status().is_success() {
                continue;
            }
            let Ok(arr) = resp.json::<Vec<serde_json::Value>>().await else { continue; };
            for item in arr.iter().take(18) {
                self.ingest_lrclib_item(
                    parsed,
                    alt_parsed,
                    req_title,
                    duration,
                    item,
                    "LRCLIB Search",
                    &mut seen_ids,
                    &mut pool,
                );
            }
            if pool.iter().any(|(_, art_ok, _, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.82) {
                break;
            }
        }
        pool
    }

    #[allow(clippy::too_many_arguments)]
    fn ingest_lrclib_item(
        &self,
        parsed: &ParsedTrack,
        alt_parsed: Option<&ParsedTrack>,
        req_title: &str,
        duration: f64,
        item: &serde_json::Value,
        source_name: &str,
        seen_ids: &mut HashSet<i64>,
        pool: &mut Vec<(f64, bool, bool, LyricCandidate)>,
    ) {
        if let Some(id) = item.get("id").and_then(|v| v.as_i64()) {
            if !seen_ids.insert(id) {
                return;
            }
        }
        let res_t = item.get("trackName").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let res_a = item.get("artistName").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if res_t.is_empty() || Self::is_unwanted_variant(req_title, &res_t) {
            return;
        }
        let item_dur = item.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);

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
        if lines.len() < 4 {
            return;
        }
        let Some((sc, art_ok, swapped, conf, _)) = Self::evaluate_candidate_dual(
            parsed, alt_parsed, req_title, &res_t, &res_a, item_dur, duration, &lines, has_real,
        ) else {
            return;
        };
        let dur_diff = if duration > 30.0 && item_dur > 30.0 {
            Some(((item_dur - duration) * 10.0).round() / 10.0)
        } else {
            None
        };
        let preview = build_preview(&lines, 4);
        pool.push((
            sc,
            art_ok,
            swapped,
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
        alt_parsed: Option<&ParsedTrack>,
        queries: &[String],
        req_title: &str,
        duration: f64,
    ) -> Vec<(f64, bool, bool, LyricCandidate)> {
        let mut pool = Vec::new();
        let mut checked_sids = HashSet::new();
        for q in queries.iter().take(3) {
            let mut form = HashMap::new();
            form.insert("s", q.as_str());
            form.insert("type", "1");
            form.insert("limit", "8");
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

            let mut matched_songs: Vec<(f64, i64, String, String, f64)> = Vec::new();
            for song in songs.iter().take(8) {
                let Some(sid) = song.get("id").and_then(|v| v.as_i64()) else { continue; };
                if checked_sids.contains(&sid) {
                    continue;
                }
                let sname = song.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
                if sname.is_empty() || Self::is_unwanted_variant(req_title, &sname) {
                    continue;
                }
                let artists: String = song
                    .get("ar")
                    .or_else(|| song.get("artists"))
                    .and_then(|v| v.as_array())
                    .map(|a| a.iter().filter_map(|x| x.get("name").and_then(|n| n.as_str())).collect::<Vec<_>>().join(", "))
                    .unwrap_or_default();
                let item_dur = song.get("dt").or_else(|| song.get("duration")).and_then(|v| v.as_f64()).unwrap_or(0.0) / 1000.0;
                // NetEase stores Japanese/Korean/Chinese titles in native script (e.g. "オレンジ" for "Orange" by "seven oops"):
                // accept either precheck_candidate_dual OR strong artist match + close duration for cross-script CJK titles!
                let pre_sc = if let Some((sc, _, _)) =
                    Self::precheck_candidate_dual(parsed, alt_parsed, &sname, &artists, item_dur, duration)
                {
                    sc
                } else {
                    let art_a = artist_matches(parsed, &artists).0;
                    let art_b = alt_parsed.map(|h| artist_matches(h, &artists).0).unwrap_or(false);
                    let cross_title = has_intl_script(&sname) != has_intl_script(&parsed.title);
                    let dur_close = duration <= 30.0 || item_dur <= 30.0 || (item_dur - duration).abs() <= 12.0;
                    if (art_a || art_b) && cross_title && dur_close {
                        300.0
                    } else {
                        continue;
                    }
                };
                matched_songs.push((pre_sc, sid, sname, artists, item_dur));
            }
            matched_songs.sort_by(|a, b| b.0.total_cmp(&a.0));

            for (_, sid, sname, artists, item_dur) in matched_songs.into_iter().take(4) {
                if !checked_sids.insert(sid) {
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
                if lines.len() < 5 {
                    continue;
                }
                let eval = Self::evaluate_candidate_dual(
                    parsed, alt_parsed, req_title, &sname, &artists, item_dur, duration, &lines, has_real,
                )
                .or_else(|| {
                    // Cross-script native CJK NetEase rescue (e.g. "Orange - 7!!" -> "オレンジ" / "seven oops" at exact 351s!)
                    let art_a = artist_matches(parsed, &artists).0;
                    let art_b = alt_parsed.map(|h| artist_matches(h, &artists).0).unwrap_or(false);
                    let cross_title = has_intl_script(&sname) != has_intl_script(&parsed.title);
                    let dur_close = duration <= 30.0 || item_dur <= 30.0 || (item_dur - duration).abs() <= 10.0;
                    let (ts_ok, _) = validate_lrc_last_timestamp(&lines, duration, parsed.is_tempo_variant());
                    if has_real && (art_a || art_b) && cross_title && dur_close && ts_ok {
                        Some((1320.0, true, art_b && !art_a, 0.78, 70.0))
                    } else {
                        None
                    }
                });
                let Some((sc, art_ok, swapped, conf, _)) = eval else {
                    continue;
                };
                let dur_diff = if duration > 30.0 && item_dur > 30.0 {
                    Some(((item_dur - duration) * 10.0).round() / 10.0)
                } else {
                    None
                };
                let preview = build_preview(&lines, 4);
                pool.push((
                    sc,
                    art_ok,
                    swapped,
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
                if art_ok && has_real && conf >= 0.82 {
                    return pool;
                }
            }
        }
        pool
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
        let alt_parsed = parsed.swapped_hypothesis();
        let native_hyp = extract_native_intl_hypothesis(q, &parsed);
        let has_cjk = has_intl_script(q);

        let mut pool = Vec::new();
        if let Some(ref nat) = native_hyp {
            let nat_alt = nat.swapped_hypothesis();
            let (p_nat, p_base) = tokio::join!(
                self.query_all_sources(nat, nat_alt.as_ref(), q, target_dur, true),
                self.query_all_sources(&parsed, alt_parsed.as_ref(), q, target_dur, has_cjk),
            );
            pool.extend(p_nat);
            pool.extend(p_base);
        } else {
            pool.extend(
                self.query_all_sources(&parsed, alt_parsed.as_ref(), q, target_dur, has_cjk)
                    .await,
            );
        }

        // Bilingual Vietnamese -> Chinese/Japanese/Korean Search Bridge:
        // If user typed a Vietnamese name for an Asian song (e.g. "Dữ Thiên Tề Chỉ Tiêm Tiếu",
        // "Thời Không Sai Lệch", "Phi Điểu Và Ve Sầu", "Đại Ngư Châu Thâm", "Bạch Nguyệt Quang Và Nốt Chu Sa")
        // and Stage 1 had no exact artist+title synced match, mine the native CJK/Hangul title via
        // YouTube Vietsub & fetch KuGou+NetEase+LRCLIB so BOTH original CJK & Vietnamese versions appear!
        let has_strong_direct = pool
            .iter()
            .any(|(_, art_ok, _, c)| *art_ok && c.has_real_timestamps && c.confidence >= 0.80);
        if !has_cjk && !has_strong_direct {
            let yt_natives = self.resolve_bilingual_native_via_youtube(&parsed, q).await;
            for nat in yt_natives {
                let nat_alt = nat.swapped_hypothesis();
                let r_pool = self
                    .query_all_sources(&nat, nat_alt.as_ref(), &nat.title, target_dur, true)
                    .await;
                pool.extend(r_pool);
            }
        }

        pool.sort_by(|a, b| {
            b.3.has_real_timestamps
                .cmp(&a.3.has_real_timestamps)
                .then_with(|| b.3.confidence.total_cmp(&a.3.confidence))
                .then_with(|| b.0.total_cmp(&a.0))
        });

        let mut out = Vec::new();
        let mut seen = HashSet::new();
        for (_, _, _, c) in pool {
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

    #[test]
    fn dual_hypothesis_and_channel_and_wrapper_scoring() {
        // 1. Ambiguous "Title - Artist" (common on YouTube Vietnam & Global) disambiguates cleanly!
        let p_vn = parse_track_metadata("Nàng Thơ - Hoàng Dũng | Official MV", "Nhạc Trẻ Hay", None);
        assert!(p_vn.order_ambiguous);
        let alt_vn = p_vn.swapped_hypothesis().expect("swapped hypothesis");
        let lines_vn = vec![
            LyricLine { time: 15.0, text: "Em ngày em đánh rơi nụ cười vào anh".into(), words: None },
            LyricLine { time: 20.0, text: "Có nghĩ sau này em sẽ chờ".into(), words: None },
            LyricLine { time: 25.0, text: "Và vô tư cho đi hết những ngây thơ".into(), words: None },
            LyricLine { time: 30.0, text: "Anh một người hát mãi những điều vu vơ".into(), words: None },
        ];
        let eval_vn = LyricsProvider::evaluate_candidate_dual(
            &p_vn, Some(&alt_vn), "Nàng Thơ - Hoàng Dũng | Official MV", "Nàng Thơ", "Hoàng Dũng", 254.0, 254.0, &lines_vn, true,
        )
        .expect("should match Nàng Thơ");
        assert!(eval_vn.1, "artist must match");
        assert!(eval_vn.3 >= 0.90, "confidence must be >= 0.90, got {}", eval_vn.3);

        // 2. Unknown YouTube lyrics uploader channel ("Mây Lang Thang") must NOT penalize exact song!
        let p_ch = parse_track_metadata("Shape of You (Lyrics)", "Mây Lang Thang", None);
        assert!(p_ch.artist_from_channel_only);
        let lines_en = vec![
            LyricLine { time: 10.0, text: "The club isn't the best place to find a lover".into(), words: None },
            LyricLine { time: 15.0, text: "So the bar is where I go".into(), words: None },
            LyricLine { time: 20.0, text: "Me and my friends at the table doing shots".into(), words: None },
            LyricLine { time: 25.0, text: "Drinking fast and then we talk slow".into(), words: None },
        ];
        let eval_en = LyricsProvider::evaluate_candidate_dual(
            &p_ch, None, "Shape of You (Lyrics)", "Ed Sheeran - Shape Of You", "Ed Sheeran", 235.0, 234.0, &lines_en, true,
        )
        .expect("channel name must not reject Shape of You");
        let eval_cover = LyricsProvider::evaluate_candidate_dual(
            &p_ch, None, "Shape of You (Lyrics)", "Shape Of You (Cover)", "Niki Nhi Ha", 234.0, 234.0, &lines_en, true,
        )
        .expect("cover scored lower");
        assert!(eval_en.3 > eval_cover.3 + 0.15, "original must beat cover ({} vs {})", eval_en.3, eval_cover.3);
        assert!(eval_en.3 >= 0.75, "confidence must be >= 0.75, got {}", eval_en.3);

        // 3. Vietnamese wrapper tags ("[Vietsub + Lời dịch] Lemon - Kenshi Yonezu") must NOT reject Japanese lyrics!
        let p_jp = parse_track_metadata("[Vietsub + Lời dịch] Lemon - Kenshi Yonezu", "Meow Sub", None);
        let alt_jp = p_jp.swapped_hypothesis();
        let lines_jp = vec![
            LyricLine { time: 12.0, text: "夢ならばどれほどよかったでしょう".into(), words: None },
            LyricLine { time: 18.0, text: "未だにあなたのことを夢にみる".into(), words: None },
            LyricLine { time: 24.0, text: "忘れた物を取りに帰るように".into(), words: None },
            LyricLine { time: 30.0, text: "古びた思い出の埃を払う".into(), words: None },
        ];
        let eval_jp = LyricsProvider::evaluate_candidate_dual(
            &p_jp, alt_jp.as_ref(), "[Vietsub + Lời dịch] Lemon - Kenshi Yonezu", "Lemon", "米津玄師", 255.0, 255.0, &lines_jp, true,
        )
        .expect("cross-script artist + Vietnamese wrapper tag must match Lemon");
        assert!(eval_jp.3 >= 0.70, "confidence must be >= 0.70, got {}", eval_jp.3);

        // 4. Bilingual C-Pop YouTube title extraction + Traditional->Simplified CJK normalization
        let raw_bi = "[Vietsub] Dữ Thiên Tề (Sánh Ngang Trời) - Chỉ Tiêm Tiếu || 新·与天齐 - 指尖笑";
        let p_bi = parse_track_metadata(raw_bi, "Nhạc Hoa Vietsub", None);
        let nat_bi = extract_native_intl_hypothesis(raw_bi, &p_bi).expect("must extract native CJK pair");
        assert_eq!(nat_bi.title, "新·与天齐");
        assert_eq!(nat_bi.artists, vec!["指尖笑"]);
        assert_eq!(normalize_unicode_text("芒種 音闕詩聽"), normalize_unicode_text("芒种 音阙诗听"));
        assert_eq!(normalize_unicode_text("燕無歇 蔣雪兒"), normalize_unicode_text("燕无歇 蒋雪儿"));

        // 5. Leading anime/movie context bracket + music symbols + reversed Japanese artist order!
        let raw_anime = "(君の名は / Kimi no Na wa) Nandemonaiya (Maxone Remix) - Kamishiraishi Mone ♪";
        let p_anime = parse_track_metadata(raw_anime, "Anime Vibes", None);
        assert_eq!(p_anime.title, "Nandemonaiya");
        assert_eq!(p_anime.artists, vec!["Kamishiraishi Mone"]);
        assert_eq!(p_anime.version_kind, "remix");
        // Must NOT extract the anime movie title "君の名は" as the song title!
        assert!(extract_native_intl_hypothesis(raw_anime, &p_anime).is_none());
        // Reversed Japanese name order ("Kamishiraishi Mone" <-> "Mone Kamishiraishi") MUST match!
        assert!(artist_matches(&p_anime, "Mone Kamishiraishi").0);

        // Preserve Japanese 【Artist】SongTitle when only 1 segment follows the bracket!
        let p_ado = parse_track_metadata("【Ado】うっせぇわ", "Ado", None);
        assert_eq!(p_ado.title, "うっせぇわ");
        assert!(p_ado.artists.iter().any(|a| a == "Ado"));

        // "Artist - Song Title (subtitle) ft. Guest" must NOT swap artist & title!
        let p_powfu = parse_track_metadata("Powfu - death bed (coffee for your head) (Official Video) ft. beabadoobee", "Powfu", None);
        assert!(p_powfu.title.to_lowercase().contains("death bed"), "got title={}", p_powfu.title);
        assert!(p_powfu.artists.iter().any(|a| a.eq_ignore_ascii_case("Powfu")));
        assert!(p_powfu.artists.iter().any(|a| a.eq_ignore_ascii_case("beabadoobee")));

        // Meme video with 50s duration mismatch and NO artist match must NOT falsely match country song!
        let p_meme = parse_track_metadata("She can get away with anything 😏", "Guitar Score Memes", None);
        let meme_lines = vec![
            LyricLine { time: 7.5, text: "You could steal the keys to a Fastback Ford".into(), words: None },
            LyricLine { time: 11.0, text: "Ain't no one gonna stop you".into(), words: None },
            LyricLine { time: 14.0, text: "And let you have it".into(), words: None },
            LyricLine { time: 17.0, text: "Yeah, it's like you're magic".into(), words: None },
        ];
        assert!(
            LyricsProvider::evaluate_candidate_dual(
                &p_meme, None, "She can get away with anything 😏", "Get Away With Anything", "Kree Harrison", 177.0, 127.6, &meme_lines, true
            ).is_none(),
            "Unrelated 50s-longer country song must be rejected for meme video"
        );
    }

    #[test]
    #[ignore]
    fn live_bilingual_vietnamese_cpop_benchmark() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let tmp_dir = std::env::temp_dir().join("lyric_overlay_bilingual_bench_cache");
        let _ = std::fs::remove_dir_all(&tmp_dir);
        let provider = LyricsProvider::new(LyricsCache::new(tmp_dir.clone()));

        let auto_cases: &[(&str, &str, f64)] = &[
            // Exact user-reported bilingual title!
            ("[Vietsub] Dữ Thiên Tề (Sánh Ngang Trời) - Chỉ Tiêm Tiếu || 新·与天齐 - 指尖笑", "Vietsub Channel", 139.0),
            // Vietnamese-ONLY YouTube titles (ZERO Chinese chars in title!)
            ("[Vietsub] Dữ Thiên Tề - Chỉ Tiêm Tiếu", "Nhạc Hoa Hay", 139.0),
            ("[Vietsub] Thời Không Sai Lệch - Ngải Thần", "Nhạc Hoa Chill", 214.0),
            ("[Vietsub] Phi Điểu Và Ve Sầu - Nhậm Nhiên", "Mây Lang Thang", 296.0),
            ("[Vietsub] Đại Ngư - Châu Thâm", "Nhạc Trung", 313.0),
            ("[Vietsub] Đạp Sơn Hà - Thị Thất Thúc Ni", "Nhạc Hoa", 168.0),
            ("[Vietsub] Mang Chủng - Âm Khuyết Thi Thính", "Vietsub", 216.0),
            ("[Vietsub] Yến Vô Hiết - Tưởng Tuyết Nhi", "Vietsub", 201.0),
        ];

        let manual_vn_queries: &[&str] = &[
            "Dữ Thiên Tề Chỉ Tiêm Tiếu",
            "Dữ Thiên Tề",
            "Thời Không Sai Lệch Ngải Thần",
            "Phi Điểu Và Ve Sầu Nhậm Nhiên",
            "Đại Ngư Châu Thâm",
            "Đạp Sơn Hà Thị Thất Thúc Ni",
            "Mang Chủng Âm Khuyết Thi Thính",
            "Bạch Nguyệt Quang Và Nốt Chu Sa",
        ];

        let mut auto_ok = 0usize;
        let mut manual_ok = 0usize;
        rt.block_on(async {
            println!("=== AUTO-SEARCH BILINGUAL & VIETNAMESE-ONLY C-POP ===");
            for (t, a, d) in auto_cases {
                match provider.fetch_lyrics(t, a, *d, "", None).await {
                    Some(r) if !r.uncertain && !r.lines.is_empty() => {
                        auto_ok += 1;
                        println!("[AUTO PASS] {:?} => {} — {} | src={} | conf={:.2} | real_ts={} | lines={}",
                            t, r.title, r.artist, r.source, r.confidence, r.has_real_timestamps, r.lines.len());
                    }
                    other => {
                        println!("[AUTO FAIL] {:?} => {:?}", t, other.map(|r| (r.source, r.confidence)));
                    }
                }
            }
            println!("\n=== MANUAL SEARCH (VIETNAMESE TYPED BY USER) ===");
            for q in manual_vn_queries {
                let cands = provider.search_custom(q, 0.0).await;
                if let Some(top) = cands.first() {
                    if top.has_real_timestamps && !top.lines.is_empty() {
                        manual_ok += 1;
                    }
                    println!("[MANUAL {}] {:?} => {} — {} | src={} | conf={:.2} | real_ts={} | total_cands={}",
                        if top.has_real_timestamps { "PASS" } else { "PLAIN" },
                        q, top.title, top.artist, top.source, top.confidence, top.has_real_timestamps, cands.len());
                } else {
                    println!("[MANUAL MISS] {:?}", q);
                }
            }
        });
        let _ = std::fs::remove_dir_all(&tmp_dir);
        println!("BILINGUAL BENCHMARK: auto={auto_ok}/{}, manual={manual_ok}/{}", auto_cases.len(), manual_vn_queries.len());
        assert!(auto_ok >= 7, "Expected >= 7/8 bilingual/VN auto hits, got {auto_ok}");
        assert!(manual_ok >= 7, "Expected >= 7/8 VN manual search hits, got {manual_ok}");
    }

    #[test]
    #[ignore]
    fn live_auto_lyrics_benchmark() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let tmp_dir = std::env::temp_dir().join("lyric_overlay_live_bench_cache");
        let _ = std::fs::remove_dir_all(&tmp_dir);
        let provider = LyricsProvider::new(LyricsCache::new(tmp_dir.clone()));

        let cases: &[(&str, &str, f64, &str)] = &[
            ("Nàng Thơ - Hoàng Dũng | Official MV", "Nhạc Trẻ Hay", 254.0, "hoàng dũng"),
            ("Chúng Ta Của Hiện Tại - Sơn Tùng M-TP", "Gió", 302.0, "sơn tùng"),
            ("Đừng Làm Trái Tim Anh Đau - Sơn Tùng M-TP | Official MV", "Sơn Tùng M-TP Official", 325.0, "sơn tùng"),
            ("Orange - by 7!!", "AnimeVibes", 351.0, "7!!"),
            ("Orange - 7!!", "Neko", 0.0, "7!!"),
            ("Shape of You (Lyrics)", "Mây Lang Thang", 234.0, "ed sheeran"),
            ("See You Again - Wiz Khalifa", "7clouds", 237.0, "wiz khalifa"),
            ("[Vietsub + Lời dịch] Lemon - Kenshi Yonezu", "Meow Sub", 255.0, ""),
            ("Idol - YOASOBI | Oshi no Ko OP", "AniSong", 213.0, ""),
            ("vietsub + lyrics | Cry for me - Michita ft 愛海", "Lofi Girl", 215.3, "michita"),
            ("Waiting For You - MONO", "V-Pop", 266.0, "mono"),
            ("Cắt Đôi Nỗi Sầu - Tăng Duy Tân", "Nhạc Hot", 182.0, "tăng duy tân"),
            ("Hồng Nhan - Jack", "Nhạc Trẻ", 229.0, "jack"),
            ("Sóng Gió - K-ICM x Jack", "ICM Entertainment", 253.0, ""),
            ("APT. - ROSÉ & Bruno Mars", "ROSÉ", 170.0, ""),
            ("Kill This Love - BLACKPINK", "BLACKPINK", 193.0, "blackpink"),
            ("See Tình - Hoàng Thùy Linh", "Hoàng Thùy Linh", 185.0, "hoàng thùy linh"),
            ("Mất Kết Nối - Dương Domic", "Dương Domic", 207.0, "dương domic"),
            ("Gurenge - LiSA (Demon Slayer OP)", "Anime Music", 237.0, "lisa"),
            ("(君の名は / Kimi no Na wa) Nandemonaiya (Maxone Remix) - Kamishiraishi Mone ♪", "Anime Vibes", 215.6, ""),
        ];

        let mut passed = 0usize;
        let mut exact_artist_ok = 0usize;
        rt.block_on(async {
            for (t, a, d, expect_art) in cases {
                let res = provider.fetch_lyrics(t, a, *d, "", None).await;
                match res {
                    Some(r) if !r.uncertain && !r.lines.is_empty() => {
                        passed += 1;
                        let art_hit = expect_art.is_empty()
                            || r.artist.to_lowercase().contains(expect_art)
                            || r.title.to_lowercase().contains(expect_art);
                        if art_hit {
                            exact_artist_ok += 1;
                        }
                        println!(
                            "[{}] {:?} ({:.0}s) => {} — {} | src={} | conf={:.2} | real_ts={} | lines={}",
                            if art_hit { "PASS" } else { "WRONG-ART" },
                            t, d, r.title, r.artist, r.source, r.confidence, r.has_real_timestamps, r.lines.len()
                        );
                    }
                    Some(r) => {
                        println!(
                            "[UNCERTAIN] {:?} ({:.0}s) => best_conf={:.2}, cands={}",
                            t, d, r.confidence, r.candidates.len()
                        );
                    }
                    None => {
                        println!("[MISS] {:?} ({:.0}s)", t, d);
                    }
                }
            }
        });
        let _ = std::fs::remove_dir_all(&tmp_dir);
        println!("LIVE BENCHMARK: {passed}/{} found, {exact_artist_ok}/{} exact artist", cases.len(), cases.len());
        assert!(passed >= 18, "Expected >= 18/19 matched, got {passed}/{}", cases.len());
        assert!(exact_artist_ok >= 18, "Expected >= 18/19 exact artist, got {exact_artist_ok}/{}", cases.len());
    }
}

