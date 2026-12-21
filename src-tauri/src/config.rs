use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};

pub const APP_NAME: &str = "LyricOverlay";
pub const APP_VERSION: &str = "v1.0.2";
pub const GITHUB_REPO: &str = "quanganh296/MyLyricForMusic";
/// Default Cloudflare Worker shared proxy URL baked in for all public users (no personal API key required).
pub const DEFAULT_PROXY_URL: &str = "https://lyricoverlay-proxy.lyricoverlay-qn.workers.dev";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeviceOffsetEntry {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub offset_ms: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RectGeom {
    pub x: i32,
    pub y: i32,
    pub w: u32,
    pub h: u32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppConfig {
    pub font_family: String,
    pub font_size: u32,
    pub color_highlight: String,
    pub color_accent: String,
    pub color_sub: String,
    pub color_far: String,
    pub bg_opacity: f64,
    pub acrylic_enabled: bool,
    pub acrylic_tint_alpha: f64,
    pub display_mode: u8, // 1: Video+Lyric, 2: Lyric-only, 3: Karaoke
    pub karaoke_show_video: bool,
    pub app_lang: String,
    pub enable_translation: bool,
    pub enable_romanization: bool,
    pub enable_llm_translation: bool,
    pub translate_lang: String,
    pub line_mode: u8,  // 0: 1 line, 1: 2 lines, 2: 3+ lines
    pub align_mode: u8, // 0: center, 1: left, 2: right
    pub sync_offset: f64,
    pub lyric_lookahead_ms: i32,
    pub auto_remix_sync: bool,
    pub enable_audio_beat_sync: bool,
    pub enable_audio_fingerprint: bool,
    pub enable_whisper_align: bool,
    pub enable_global_hotkeys: bool,
    pub always_show_controls: bool,
    pub ghost_mode_on_lock: bool,
    pub auto_hide_fullscreen: bool,
    pub start_with_windows: bool,
    pub dock_mode: String, // "off" | "top" | "bottom"
    pub ui_preset: String, // "minimal" | "standard" | "full"
    pub update_check_interval_min: u32,
    pub updater_etag: String,
    pub updater_cached_release: Option<serde_json::Value>,

    // Shared Cloudflare Worker Proxy URL (lets public users translate/identify without personal API keys)
    pub proxy_url: String,

    // Personal local API keys & offline Whisper model path (saved ONLY in git-ignored config.json)
    pub groq_api_key: String,
    pub groq_model: String,
    pub acoustid_api_key: String,
    pub whisper_model_path: String,

    pub monitor_geometries: HashMap<String, HashMap<String, RectGeom>>,
    pub device_offsets_ms: HashMap<String, DeviceOffsetEntry>,
    pub track_offsets: HashMap<String, f64>,
    pub track_tempos: HashMap<String, f64>,

    pub win_x: i32,
    pub win_y: i32,
    pub win_w: u32,
    pub win_h: u32,
    pub mode1_w: u32,
    pub mode1_h: u32,
    pub mode3_w: u32,
    pub mode3_h: u32,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            font_family: "Segoe UI".to_string(),
            font_size: 21,
            color_highlight: "#e2e8f0".to_string(),
            color_accent: "#7dd3fc".to_string(),
            color_sub: "rgba(226, 232, 240, 0.62)".to_string(),
            color_far: "rgba(226, 232, 240, 0.32)".to_string(),
            bg_opacity: 0.88,
            acrylic_enabled: true,
            acrylic_tint_alpha: 0.56,
            display_mode: 2,
            karaoke_show_video: false,
            app_lang: "vi".to_string(),
            enable_translation: true,
            enable_romanization: true,
            enable_llm_translation: true,
            translate_lang: "vi".to_string(),
            line_mode: 2,
            align_mode: 0,
            sync_offset: 0.0,
            lyric_lookahead_ms: 120,
            auto_remix_sync: true,
            enable_audio_beat_sync: true,
            enable_audio_fingerprint: true,
            enable_whisper_align: true,
            enable_global_hotkeys: true,
            always_show_controls: false,
            ghost_mode_on_lock: true,
            auto_hide_fullscreen: true,
            start_with_windows: false,
            dock_mode: "off".to_string(),
            ui_preset: "minimal".to_string(),
            update_check_interval_min: 45,
            updater_etag: String::new(),
            updater_cached_release: None,
            proxy_url: DEFAULT_PROXY_URL.to_string(),
            groq_api_key: String::new(),
            groq_model: "qwen/qwen3.8-27b".to_string(),
            acoustid_api_key: String::new(),
            whisper_model_path: "ggml-base.bin".to_string(),
            monitor_geometries: HashMap::new(),
            device_offsets_ms: HashMap::new(),
            track_offsets: HashMap::new(),
            track_tempos: HashMap::new(),
            win_x: 420,
            win_y: 160,
            win_w: 640,
            win_h: 240,
            mode1_w: 880,
            mode1_h: 420,
            mode3_w: 840,
            mode3_h: 380,
        }
    }
}

/// Resolves the portable data directory (next to LyricOverlay.exe in release, or project root in cargo dev).
pub fn resolve_base_dir() -> PathBuf {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            // During `cargo run` / `cargo test`, exe lives under .../src-tauri/target/{debug,release}
            let norm = exe_dir.to_string_lossy().to_lowercase();
            if norm.contains("target\\debug")
                || norm.contains("target\\release")
                || norm.contains("target/debug")
                || norm.contains("target/release")
            {
                let mut cur = exe_dir.to_path_buf();
                for _ in 0..4 {
                    if cur.join("config.json").exists() || cur.join("ggml-base.bin").exists() || cur.join("ui").exists() {
                        return cur;
                    }
                    if let Some(p) = cur.parent() {
                        cur = p.to_path_buf();
                    } else {
                        break;
                    }
                }
            }
            return exe_dir.to_path_buf();
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn load_config(base_dir: &Path) -> AppConfig {
    let path = base_dir.join("config.json");
    if let Ok(raw) = fs::read_to_string(&path) {
        if let Ok(mut cfg) = serde_json::from_str::<AppConfig>(&raw) {
            // Auto-migrate retired Groq model names to active live fast model
            if matches!(
                cfg.groq_model.trim(),
                "" | "llama-3.3-70b-versatile" | "llama-3.1-8b-instant" | "llama3-70b-8192"
            ) {
                cfg.groq_model = "qwen/qwen3.8-27b".to_string();
            }
            if cfg.proxy_url.trim().is_empty() && !DEFAULT_PROXY_URL.is_empty() {
                cfg.proxy_url = DEFAULT_PROXY_URL.to_string();
            }
            return cfg;
        }
    }
    AppConfig::default()
}

pub fn save_config(base_dir: &Path, cfg: &AppConfig) -> Result<(), String> {
    let path = base_dir.join("config.json");
    let json = serde_json::to_string_pretty(cfg).map_err(|e| e.to_string())?;
    fs::write(&path, json).map_err(|e| e.to_string())
}

pub fn resolve_whisper_model(base_dir: &Path, configured: &str) -> Option<PathBuf> {
    let cfg = configured.trim();
    if !cfg.is_empty() {
        let p = PathBuf::from(cfg);
        if p.is_absolute() && p.exists() {
            return Some(p);
        }
        let rel = base_dir.join(cfg);
        if rel.exists() {
            return Some(rel);
        }
    }
    for cand in ["ggml-base.bin", "ggml-tiny.bin", "models/ggml-base.bin"] {
        let p = base_dir.join(cand);
        if p.exists() {
            return Some(p);
        }
    }
    None
}

pub fn resolve_whisper_cli(base_dir: &Path) -> Option<PathBuf> {
    let candidates = [
        base_dir.join("bin").join("whisper").join("whisper-cli.exe"),
        base_dir.join("bin").join("whisper").join("Release").join("whisper-cli.exe"),
        base_dir.join("bin").join("whisper-cli.exe"),
        base_dir.join("whisper-cli.exe"),
    ];
    for c in candidates {
        if c.exists() {
            return Some(c);
        }
    }
    None
}

pub fn resolve_ytdlp_bin(base_dir: &Path) -> Option<PathBuf> {
    let candidates = [
        base_dir.join("bin").join("yt-dlp.exe"),
        base_dir.join("yt-dlp.exe"),
    ];
    for c in candidates {
        if c.exists() {
            return Some(c);
        }
    }
    // Fallback to PATH
    if let Ok(path_var) = std::env::var("PATH") {
        for dir in std::env::split_paths(&path_var) {
            let p = dir.join("yt-dlp.exe");
            if p.exists() {
                return Some(p);
            }
        }
    }
    None
}

pub fn resolve_device_offset_ms(cfg: &AppConfig, dev_key: &str) -> i32 {
    if let Some(e) = cfg.device_offsets_ms.get(dev_key) {
        return e.offset_ms.clamp(-1000, 1000);
    }
    if let Some(e) = cfg.device_offsets_ms.get("default") {
        return e.offset_ms.clamp(-1000, 1000);
    }
    0
}

pub fn apply_ui_preset(cfg: &mut AppConfig, preset: &str) {
    match preset.trim().to_lowercase().as_str() {
        "minimal" => {
            cfg.ui_preset = "minimal".to_string();
            cfg.display_mode = 2;
            cfg.line_mode = 1;
            cfg.always_show_controls = false;
            cfg.bg_opacity = 0.84;
            cfg.acrylic_enabled = true;
            cfg.acrylic_tint_alpha = 0.54;
            cfg.dock_mode = "off".to_string();
        }
        "full" => {
            cfg.ui_preset = "full".to_string();
            cfg.display_mode = 1;
            cfg.line_mode = 2;
            cfg.always_show_controls = true;
            cfg.bg_opacity = 0.90;
            cfg.acrylic_enabled = true;
            cfg.acrylic_tint_alpha = 0.60;
            cfg.dock_mode = "off".to_string();
        }
        _ => {
            cfg.ui_preset = "standard".to_string();
            cfg.display_mode = 2;
            cfg.line_mode = 2;
            cfg.always_show_controls = false;
            cfg.bg_opacity = 0.88;
            cfg.acrylic_enabled = true;
            cfg.acrylic_tint_alpha = 0.56;
            cfg.dock_mode = "off".to_string();
        }
    }
}

