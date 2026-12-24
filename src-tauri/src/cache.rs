use md5::{Digest, Md5};
use once_cell::sync::Lazy;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use unicode_normalization::UnicodeNormalization;

pub const CACHE_SCHEMA_VERSION: u32 = 2;

static VALID_YT_ID_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"^[a-zA-Z0-9_-]{11}$").unwrap());
static WS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\s+").unwrap());

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CachedTranslation {
    pub target_lang: String,
    pub engine: String,
    pub romanizations: Vec<String>,
    pub translations: Vec<String>,
    pub cached_at: i64,
}

fn norm_key_part(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let replaced = text.replace('đ', "d").replace('Đ', "D");
    let stripped: String = replaced
        .nfkd()
        .filter(|c| !unicode_normalization::char::is_combining_mark(*c))
        .collect();
    WS_RE.replace_all(&stripped.to_lowercase(), " ").trim().to_string()
}

pub fn md5_hex(s: &str) -> String {
    let mut hasher = Md5::new();
    hasher.update(s.as_bytes());
    hex::encode(hasher.finalize())
}

/// Stable deterministic cache key:
/// - YouTube video_id -> `vid_<11chars>`
/// - Otherwise -> `trk_<md5(norm_track|norm_artist|dur_bucket_5s)>`
pub fn build_stable_cache_key(video_id: &str, track: &str, artist: &str, duration: f64) -> String {
    let vid = video_id.trim();
    if VALID_YT_ID_RE.is_match(vid) {
        return format!("vid_{vid}");
    }
    let nt = norm_key_part(track);
    let na = norm_key_part(artist);
    let dur_bucket = if duration > 20.0 {
        ((duration / 5.0).round() as i64) * 5
    } else {
        0
    };
    format!("trk_{}", md5_hex(&format!("{nt}|{na}|{dur_bucket}")))
}

#[derive(Debug, Clone)]
pub struct LyricsCache {
    cache_dir: PathBuf,
}

impl LyricsCache {
    pub fn new(cache_dir: PathBuf) -> Self {
        let _ = fs::create_dir_all(&cache_dir);
        Self { cache_dir }
    }

    pub fn cache_dir(&self) -> &Path {
        &self.cache_dir
    }

    fn key_path(&self, key: &str) -> PathBuf {
        self.cache_dir.join(format!("{key}.json"))
    }

    fn read_json(&self, key: &str) -> Option<serde_json::Value> {
        if key.is_empty() {
            return None;
        }
        let raw = fs::read_to_string(self.key_path(key)).ok()?;
        serde_json::from_str::<serde_json::Value>(&raw).ok()
    }

    fn write_json(&self, key: &str, val: &serde_json::Value) {
        if key.is_empty() {
            return;
        }
        let _ = fs::create_dir_all(&self.cache_dir);
        if let Ok(s) = serde_json::to_string_pretty(val) {
            let _ = fs::write(self.key_path(key), s);
        }
    }

    pub fn get_stable(
        &self,
        video_id: &str,
        track: &str,
        artist: &str,
        duration: f64,
        legacy_title: &str,
        legacy_artist: &str,
    ) -> Option<serde_json::Value> {
        let vid = video_id.trim();
        if VALID_YT_ID_RE.is_match(vid) {
            if let Some(hit) = self.read_json(&format!("vid_{vid}")) {
                return Some(hit);
            }
        }
        if !track.is_empty() {
            if duration > 20.0 {
                let k = build_stable_cache_key("", track, artist, duration);
                if let Some(hit) = self.read_json(&k) {
                    return Some(hit);
                }
            }
            let k0 = build_stable_cache_key("", track, artist, 0.0);
            if let Some(hit) = self.read_json(&k0) {
                let pinned = hit.get("pinned").and_then(|v| v.as_bool()).unwrap_or(false);
                let hit_dur = hit
                    .get("track_duration")
                    .or_else(|| hit.get("source_duration"))
                    .and_then(|v| v.as_f64())
                    .unwrap_or(0.0);
                if pinned || duration <= 20.0 || hit_dur <= 20.0 || (hit_dur - duration).abs() <= 8.0 {
                    return Some(hit);
                }
            }
        }
        if !legacy_title.is_empty() {
            let legacy_k = md5_hex(&format!(
                "{} - {}",
                legacy_title.trim().to_lowercase(),
                legacy_artist.trim().to_lowercase()
            ));
            if let Some(hit) = self.read_json(&legacy_k) {
                return Some(hit);
            }
        }
        None
    }

    pub fn set_stable(
        &self,
        data: &serde_json::Value,
        video_id: &str,
        track: &str,
        artist: &str,
        duration: f64,
        pinned: bool,
    ) {
        let mut payload = data.clone();
        if let Some(obj) = payload.as_object_mut() {
            obj.insert("cache_version".to_string(), serde_json::json!(CACHE_SCHEMA_VERSION));
            obj.insert("cached_at".to_string(), serde_json::json!(chrono::Utc::now().timestamp()));
            if pinned {
                obj.insert("pinned".to_string(), serde_json::json!(true));
            }
        }

        let mut keys = Vec::new();
        let vid = if !video_id.trim().is_empty() {
            video_id.trim().to_string()
        } else {
            data.get("video_id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string()
        };
        if VALID_YT_ID_RE.is_match(&vid) {
            keys.push(format!("vid_{vid}"));
        }
        if !track.is_empty() {
            keys.push(build_stable_cache_key("", track, artist, duration));
            if pinned {
                keys.push(build_stable_cache_key("", track, artist, 0.0));
            }
        }

        for k in keys {
            if !pinned {
                if let Some(existing) = self.read_json(&k) {
                    if existing.get("pinned").and_then(|v| v.as_bool()).unwrap_or(false) {
                        continue;
                    }
                }
            }
            self.write_json(&k, &payload);
        }
    }

    pub fn delete_stable(
        &self,
        video_id: &str,
        track: &str,
        artist: &str,
        duration: f64,
        legacy_title: &str,
        legacy_artist: &str,
    ) {
        let mut keys = Vec::new();
        let vid = video_id.trim();
        if VALID_YT_ID_RE.is_match(vid) {
            keys.push(format!("vid_{vid}"));
        }
        if !track.is_empty() {
            if duration > 20.0 {
                keys.push(build_stable_cache_key("", track, artist, duration));
            }
            keys.push(build_stable_cache_key("", track, artist, 0.0));
        }
        if !legacy_title.is_empty() {
            keys.push(md5_hex(&format!(
                "{} - {}",
                legacy_title.trim().to_lowercase(),
                legacy_artist.trim().to_lowercase()
            )));
        }
        for k in keys {
            let p = self.key_path(&k);
            if p.exists() {
                let _ = fs::remove_file(p);
            }
        }
    }

    pub fn get_translation(&self, lrc_fingerprint: &str, target_lang: &str) -> Option<CachedTranslation> {
        let k = format!("trans_{}", md5_hex(&format!("{lrc_fingerprint}|{target_lang}")));
        let val = self.read_json(&k)?;
        serde_json::from_value(val).ok()
    }

    pub fn set_translation(&self, lrc_fingerprint: &str, item: &CachedTranslation) {
        let k = format!("trans_{}", md5_hex(&format!("{lrc_fingerprint}|{}", item.target_lang)));
        if let Ok(val) = serde_json::to_value(item) {
            self.write_json(&k, &val);
        }
    }
}

