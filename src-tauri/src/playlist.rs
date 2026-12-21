use crate::config::resolve_ytdlp_bin;
use crate::lyrics::{extract_track_from_description, YtDlpMeta};
use once_cell::sync::Lazy;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::Path;
use tokio::process::Command;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

static YT_PLAYLIST_ID_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"[?&]list=([a-zA-Z0-9_-]{10,})").unwrap());
static YT_VIDEO_ID_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?:v=|youtu\.be/|youtube\.com/(?:shorts|embed|live)/)([a-zA-Z0-9_-]{11})").unwrap()
});

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlaylistTrack {
    pub video_id: String,
    pub title: String,
    #[serde(default)]
    pub artist: String,
    #[serde(default)]
    pub duration: f64,
    #[serde(default)]
    pub thumbnail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PlaylistEntry {
    pub id: String,
    #[serde(alias = "name")]
    pub title: String,
    #[serde(default)]
    pub author: String,
    #[serde(default, alias = "source_url")]
    pub url: String,
    #[serde(default)]
    pub updated_at: i64,
    #[serde(default, alias = "items")]
    pub tracks: Vec<PlaylistTrack>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct PlaylistStore {
    #[serde(default)]
    pub playlists: Vec<PlaylistEntry>,
    #[serde(default)]
    pub active_playlist_id: Option<String>,
    #[serde(default)]
    pub active_index: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolvedVideo {
    pub video_id: String,
    pub title: String,
    pub artist: String,
    pub duration: f64,
    pub thumbnail: String,
    pub stream_url: String,
    pub is_hls: bool,
    pub audio_url: String,
    pub ytdlp_meta: YtDlpMeta,
}

pub fn extract_video_id(input: &str) -> Option<String> {
    let trimmed = input.trim();
    if trimmed.len() == 11
        && trimmed
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        return Some(trimmed.to_string());
    }
    YT_VIDEO_ID_RE
        .captures(trimmed)
        .and_then(|c| c.get(1))
        .map(|m| m.as_str().to_string())
}

pub fn extract_playlist_id(input: &str) -> Option<String> {
    YT_PLAYLIST_ID_RE
        .captures(input.trim())
        .and_then(|c| c.get(1))
        .map(|m| m.as_str().to_string())
}

pub fn load_playlists(base_dir: &Path) -> PlaylistStore {
    let p = base_dir.join("playlists.json");
    if let Ok(raw) = fs::read_to_string(&p) {
        if let Ok(store) = serde_json::from_str::<PlaylistStore>(&raw) {
            return store;
        }
    }
    PlaylistStore::default()
}

pub fn save_playlists(base_dir: &Path, store: &PlaylistStore) -> Result<(), String> {
    let p = base_dir.join("playlists.json");
    let json = serde_json::to_string_pretty(store).map_err(|e| e.to_string())?;
    fs::write(&p, json).map_err(|e| e.to_string())
}

async fn run_ytdlp_json(base_dir: &Path, args: &[&str]) -> Result<serde_json::Value, String> {
    let Some(ytdlp) = resolve_ytdlp_bin(base_dir) else {
        return Err("yt-dlp.exe not found in bin/ folder".to_string());
    };
    let mut cmd = Command::new(&ytdlp);
    cmd.args(args)
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped());
    #[cfg(windows)]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let output = tokio::time::timeout(std::time::Duration::from_secs(35), cmd.output())
        .await
        .map_err(|_| "yt-dlp timed out".to_string())?
        .map_err(|e| format!("Failed to launch yt-dlp: {e}"))?;

    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        return Err(format!(
            "yt-dlp error: {}",
            err.lines().last().unwrap_or("unknown")
        ));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    serde_json::from_str::<serde_json::Value>(&stdout)
        .map_err(|e| format!("Invalid yt-dlp JSON: {e}"))
}

pub async fn import_youtube_playlist(
    base_dir: &Path,
    url: &str,
) -> Result<PlaylistEntry, String> {
    let clean_url = url.trim();
    if clean_url.is_empty() {
        return Err("Playlist URL is empty".to_string());
    }
    let json = run_ytdlp_json(
        base_dir,
        &[
            "--flat-playlist",
            "--dump-single-json",
            "--no-warnings",
            "--quiet",
            clean_url,
        ],
    )
    .await?;

    let id = json
        .get("id")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .or_else(|| extract_playlist_id(clean_url))
        .unwrap_or_else(|| format!("pl_{}", chrono::Utc::now().timestamp()));

    let title = json
        .get("title")
        .and_then(|v| v.as_str())
        .unwrap_or("YouTube Playlist")
        .trim()
        .to_string();

    let author = json
        .get("uploader")
        .or_else(|| json.get("channel"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .trim()
        .to_string();

    let mut tracks = Vec::new();
    if let Some(entries) = json.get("entries").and_then(|v| v.as_array()) {
        for entry in entries {
            let vid = entry
                .get("id")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let t_title = entry
                .get("title")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            if vid.is_empty()
                || t_title.is_empty()
                || t_title == "[Private video]"
                || t_title == "[Deleted video]"
            {
                continue;
            }
            let artist = entry
                .get("uploader")
                .or_else(|| entry.get("channel"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            let duration = entry
                .get("duration")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            let thumb = entry
                .get("thumbnails")
                .and_then(|v| v.as_array())
                .and_then(|arr| arr.last())
                .and_then(|t| t.get("url"))
                .and_then(|u| u.as_str())
                .map(|s| s.to_string())
                .unwrap_or_else(|| format!("https://i.ytimg.com/vi/{vid}/hqdefault.jpg"));

            tracks.push(PlaylistTrack {
                video_id: vid,
                title: t_title,
                artist,
                duration,
                thumbnail: thumb,
            });
        }
    }

    if tracks.is_empty() {
        return Err("No playable tracks found in playlist".to_string());
    }

    Ok(PlaylistEntry {
        id,
        title,
        author,
        url: clean_url.to_string(),
        updated_at: chrono::Utc::now().timestamp(),
        tracks,
    })
}

fn pick_best_caption(json: &serde_json::Value) -> (String, String) {
    let preferred_langs = ["vi", "en", "ja", "ko", "zh-Hans", "zh", "th", "es", "fr"];
    for field in ["subtitles", "automatic_captions"] {
        if let Some(map) = json.get(field).and_then(|v| v.as_object()) {
            for lang in preferred_langs {
                if let Some(arr) = map.get(lang).and_then(|v| v.as_array()) {
                    for fmt in arr {
                        let ext = fmt.get("ext").and_then(|v| v.as_str()).unwrap_or("");
                        if matches!(ext, "json3" | "vtt" | "srv1" | "ttml") {
                            if let Some(u) = fmt.get("url").and_then(|v| v.as_str()) {
                                return (u.to_string(), lang.to_string());
                            }
                        }
                    }
                }
            }
            // Fallback to any available language
            for (lang, val) in map {
                if let Some(arr) = val.as_array() {
                    for fmt in arr {
                        let ext = fmt.get("ext").and_then(|v| v.as_str()).unwrap_or("");
                        if matches!(ext, "json3" | "vtt") {
                            if let Some(u) = fmt.get("url").and_then(|v| v.as_str()) {
                                return (u.to_string(), lang.clone());
                            }
                        }
                    }
                }
            }
        }
    }
    (String::new(), String::new())
}

/// Resolves a YouTube URL, 11-char video_id, or search query into playable stream URL + rich metadata.
pub async fn resolve_youtube_video(
    base_dir: &Path,
    query_or_id: &str,
) -> Result<ResolvedVideo, String> {
    let trimmed = query_or_id.trim();
    if trimmed.is_empty() {
        return Err("Empty video query".to_string());
    }
    let target = if let Some(vid) = extract_video_id(trimmed) {
        format!("https://www.youtube.com/watch?v={vid}")
    } else if trimmed.starts_with("http://") || trimmed.starts_with("https://") {
        trimmed.to_string()
    } else {
        format!("ytsearch1:{trimmed}")
    };

    let json = run_ytdlp_json(
        base_dir,
        &[
            "--dump-single-json",
            "--no-playlist",
            "--no-warnings",
            "--quiet",
            "-f",
            "best[ext=mp4][height<=720]/best[protocol=m3u8_native][height<=720]/best[height<=720]/best",
            &target,
        ],
    )
    .await?;

    // Handle ytsearch1 wrapper
    let info = if let Some(first) = json
        .get("entries")
        .and_then(|v| v.as_array())
        .and_then(|a| a.first())
    {
        first
    } else {
        &json
    };

    let video_id = info
        .get("id")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let title = info
        .get("title")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let uploader = info
        .get("uploader")
        .or_else(|| info.get("channel"))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let duration = info
        .get("duration")
        .and_then(|v| v.as_f64())
        .unwrap_or(0.0);
    let thumbnail = info
        .get("thumbnail")
        .and_then(|v| v.as_str())
        .map(|s| s.to_string())
        .unwrap_or_else(|| format!("https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"));

    let mut stream_url = info
        .get("url")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let mut is_hls = stream_url.contains(".m3u8")
        || info
            .get("protocol")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .contains("m3u8");
    let mut audio_url = String::new();

    if stream_url.is_empty() {
        if let Some(fmts) = info.get("formats").and_then(|v| v.as_array()) {
            // Prefer progressive mp4 <= 720p with both audio & video
            let mut best_prog: Option<(i64, String)> = None;
            let mut best_hls: Option<(i64, String)> = None;
            let mut best_audio: Option<(i64, String)> = None;

            for f in fmts {
                let u = f.get("url").and_then(|v| v.as_str()).unwrap_or("");
                if u.is_empty() {
                    continue;
                }
                let vcodec = f.get("vcodec").and_then(|v| v.as_str()).unwrap_or("none");
                let acodec = f.get("acodec").and_then(|v| v.as_str()).unwrap_or("none");
                let height = f.get("height").and_then(|v| v.as_i64()).unwrap_or(0);
                let proto = f.get("protocol").and_then(|v| v.as_str()).unwrap_or("");

                if vcodec != "none" && acodec != "none" && height <= 720 {
                    if proto.contains("m3u8") || u.contains(".m3u8") {
                        if best_hls.as_ref().map(|(h, _)| height > *h).unwrap_or(true) {
                            best_hls = Some((height, u.to_string()));
                        }
                    } else if best_prog.as_ref().map(|(h, _)| height > *h).unwrap_or(true) {
                        best_prog = Some((height, u.to_string()));
                    }
                } else if vcodec == "none" && acodec != "none" {
                    let abr = f.get("abr").and_then(|v| v.as_f64()).unwrap_or(0.0) as i64;
                    if best_audio.as_ref().map(|(b, _)| abr > *b).unwrap_or(true) {
                        best_audio = Some((abr, u.to_string()));
                    }
                }
            }
            if let Some((_, u)) = best_prog {
                stream_url = u;
                is_hls = false;
            } else if let Some((_, u)) = best_hls {
                stream_url = u;
                is_hls = true;
            }
            if let Some((_, u)) = best_audio {
                audio_url = u;
            }
        }
    }

    let desc = info
        .get("description")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let (desc_track, desc_artist) = extract_track_from_description(desc);
    let (caption_url, caption_lang) = pick_best_caption(info);

    let meta_track = info
        .get("track")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let meta_artist = info
        .get("artist")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();
    let meta_album = info
        .get("album")
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_string();

    Ok(ResolvedVideo {
        video_id,
        title,
        artist: if !meta_artist.is_empty() {
            meta_artist.clone()
        } else {
            uploader
        },
        duration,
        thumbnail,
        stream_url,
        is_hls,
        audio_url,
        ytdlp_meta: YtDlpMeta {
            track: meta_track,
            artist: meta_artist,
            album: meta_album,
            description_track: desc_track,
            description_artist: desc_artist,
            caption_url,
            caption_lang,
        },
    })
}

