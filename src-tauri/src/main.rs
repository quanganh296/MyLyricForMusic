#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod audio_dsp;
mod cache;
mod config;
mod lyrics;
mod media_gsmtc;
mod playlist;
mod translator;
mod updater;
mod win_native;

use audio_dsp::{
    lookup_acoustid, transcribe_opening_audio, AudioDspAnalyzer, AudioDspSnapshot, PcmRingBuffer,
    RemixSyncEngine,
};
use cache::{build_stable_cache_key, LyricsCache};
use config::{
    apply_ui_preset, load_config, resolve_base_dir, resolve_device_offset_ms, resolve_whisper_cli,
    resolve_whisper_model, resolve_ytdlp_bin, save_config, AppConfig, DeviceOffsetEntry, RectGeom,
    APP_NAME, APP_VERSION,
};
use lyrics::{
    build_preview, extract_caption_opening_lines, format_clean_display_title,
    is_browser_junk_title, is_youtube_ad_or_non_music, match_opening_lyrics_to_lrc, parse_lrc,
    parse_track_metadata, LyricCandidate, LyricLine, LyricsProvider, LyricsResult, YtDlpMeta,
};
use media_gsmtc::{MediaCommand, MediaSessionSnapshot, PlaybackClock, SyncDebugInfo};
use playlist::{
    import_youtube_playlist, load_playlists, quick_search_youtube_video_id, resolve_youtube_video,
    save_playlists, PlaylistEntry, PlaylistStore, ResolvedVideo,
};
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tauri::menu::{Menu, MenuItem, PredefinedMenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, State, WebviewWindow};
use tokio::sync::mpsc;
use translator::{translate_lyrics_contextual, TranslationBundle};
use updater::{check_for_updates, cleanup_old_binaries, download_and_stage_update, ReleaseInfo, UpdateCheckOutcome};
use win_native::{AudioStateSnapshot, BtBatteryInfo, HotkeyAction};

// ============================================================================
// Shared Application State
// ============================================================================

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct InternalPlayerState {
    pub active: bool,
    pub playing: bool,
    pub position: f64,
    pub duration: f64,
    pub video_id: String,
    pub title: String,
    pub artist: String,
    pub thumbnail: String,
    pub playlist_id: Option<String>,
    pub playlist_index: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SyncTickPayload {
    pub position: f64,
    pub lrc_time: f64,
    pub duration: f64,
    pub is_playing: bool,
    pub playback_rate: f64,
    pub tempo_scale: f64,
    pub line_idx: i32,
    pub line_start_sec: f64,
    pub line_progress: f64,
    pub line_span_sec: f64,
    pub word_idx: i32,
    pub break_hold: bool,
    pub mode_badge: String,
    pub dsp_state: String,
    pub bpm: Option<f64>,
    pub debug: Option<SyncDebugInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MirrorVideoPayload {
    pub video_id: String,
    pub title: String,
    pub thumbnail: String,
    pub stream_url: String,
    pub is_hls: bool,
    pub embed_fallback: bool,
    pub duration: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TrackChangedPayload {
    pub display_title: String,
    pub raw_title: String,
    pub artist: String,
    pub video_id: String,
    pub duration: f64,
    pub thumbnail: Option<String>,
    pub is_internal: bool,
    pub track_key: String,
    pub track_offset_ms: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EngineCapabilities {
    pub app_version: String,
    pub whisper_model_ready: bool,
    pub whisper_cli_ready: bool,
    pub ytdlp_ready: bool,
    pub proxy_configured: bool,
    pub groq_configured: bool,
    pub acoustid_configured: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BootstrapState {
    pub config: AppConfig,
    pub playlists: PlaylistStore,
    pub capabilities: EngineCapabilities,
    pub audio: AudioStateSnapshot,
    pub batteries: Vec<BtBatteryInfo>,
    pub current_track: Option<TrackChangedPayload>,
    pub current_lyrics: Option<LyricsResult>,
    pub current_translation: Option<TranslationBundle>,
    pub mandatory_update: Option<ReleaseInfo>,
    pub ghost_mode: bool,
    pub debug_hud: bool,
    pub window_maximized: bool,
}

pub struct AppState {
    pub base_dir: PathBuf,
    pub http: reqwest::Client,
    pub cache: LyricsCache,
    pub provider: Arc<LyricsProvider>,
    pub config: Arc<Mutex<AppConfig>>,
    pub playlists: Arc<Mutex<PlaylistStore>>,
    pub media_snap: Arc<Mutex<MediaSessionSnapshot>>,
    pub internal_player: Arc<Mutex<InternalPlayerState>>,
    pub clock: Arc<Mutex<PlaybackClock>>,
    pub remix_engine: Arc<Mutex<RemixSyncEngine>>,
    pub dsp: Arc<Mutex<AudioDspAnalyzer>>,
    pub pcm_ring: Arc<Mutex<PcmRingBuffer>>,
    pub shared_media_pos: Arc<Mutex<f64>>,
    pub current_lyrics: Arc<Mutex<Option<LyricsResult>>>,
    pub current_translation: Arc<Mutex<Option<TranslationBundle>>>,
    pub current_track: Arc<Mutex<Option<TrackChangedPayload>>>,
    pub current_device_id: Arc<Mutex<String>>,
    pub last_music_app_id: Arc<Mutex<String>>,
    pub generation_id: Arc<AtomicU64>,
    pub wasapi_active: Arc<AtomicBool>,
    pub hotkeys_enabled: Arc<AtomicBool>,
    pub ghost_mode: Arc<AtomicBool>,
    pub debug_hud: Arc<AtomicBool>,
    pub window_visible: Arc<AtomicBool>,
    pub window_minimized: Arc<AtomicBool>,
    pub window_maximized: Arc<AtomicBool>,
    pub hidden_by_fullscreen: Arc<AtomicBool>,
    pub saved_normal_rect: Arc<Mutex<Option<RectGeom>>>,
    pub pending_update_path: Arc<Mutex<Option<PathBuf>>>,
    pub mandatory_update: Arc<Mutex<Option<ReleaseInfo>>>,
    pub update_required: Arc<AtomicBool>,
    pub sync_dirty: Arc<AtomicBool>,
    pub media_cmd_tx: mpsc::UnboundedSender<MediaCommand>,
}

/// Fast O(log N) binary search for the active lyric line index at `lrc_time`.
pub fn find_lyric_line_index(lines: &[LyricLine], lrc_time: f64) -> i32 {
    if lines.is_empty() {
        return -1;
    }
    let idx = lines.partition_point(|l| l.time <= lrc_time);
    if idx == 0 {
        -1
    } else {
        (idx - 1) as i32
    }
}

fn tray_strings(lang: &str) -> (&'static str, &'static str, &'static str, &'static str, &'static str, &'static str, &'static str, &'static str, &'static str, &'static str) {
    match lang {
        "en" => ("Show / Hide Overlay", "Ghost Mode (Click-Through)", "Dock: Off", "Dock: Top", "Dock: Bottom", "Search / Video", "YouTube Playlist", "Settings", "Check Updates", "Exit"),
        "ja" => ("表示 / 非表示", "ゴーストモード (透過クリック)", "ドック: オフ", "ドック: 上部", "ドック: 下部", "検索 / 動画", "YouTubeプレイリスト", "設定", "アップデート確認", "終了"),
        "zh" => ("显示 / 隐藏悬浮窗", "穿透模式 (锁定点击)", "停靠: 关闭", "停靠: 顶部", "停靠: 底部", "搜索 / 视频", "YouTube 播放列表", "设置", "检查更新", "退出"),
        "ko" => ("표시 / 숨기기", "고스트 모드 (클릭 통과)", "도킹: 끄기", "도킹: 상단", "도킹: 하단", "검색 / 동영상", "YouTube 재생목록", "설정", "업데이트 확인", "종료"),
        "th" => ("แสดง / ซ่อนหน้าต่าง", "โหมดทะลุคลิก", "ด็อก: ปิด", "ด็อก: ด้านบน", "ด็อก: ด้านล่าง", "ค้นหา / วิดีโอ", "เพลย์ลิสต์ YouTube", "ตั้งค่า", "ตรวจสอบอัปเดต", "ออก"),
        "es" => ("Mostrar / Ocultar", "Modo Fantasma (Sin clic)", "Acoplar: No", "Acoplar: Arriba", "Acoplar: Abajo", "Buscar / Video", "Lista YouTube", "Ajustes", "Buscar actualizaciones", "Salir"),
        "fr" => ("Afficher / Masquer", "Mode Fantôme (Clic traversant)", "Ancrage: Non", "Ancrage: Haut", "Ancrage: Bas", "Rechercher / Vidéo", "Playlist YouTube", "Paramètres", "Vérifier les mises à jour", "Quitter"),
        _ => ("Hiện / Ẩn LyricOverlay", "Chế độ xuyên chuột (Ghost)", "Thanh Dock: Tắt", "Dán mép trên (Pill)", "Dán mép dưới (Pill)", "Tìm kiếm / Video", "Danh sách YouTube", "Cài đặt", "Kiểm tra cập nhật", "Thoát"),
    }
}

fn build_tray_menu(app: &AppHandle, lang: &str) -> tauri::Result<Menu<tauri::Wry>> {
    let (s_show, s_ghost, s_doff, s_dtop, s_dbot, s_search, s_pl, s_set, s_upd, s_exit) =
        tray_strings(lang);
    let m_show = MenuItem::with_id(app, "tray_show", s_show, true, None::<&str>)?;
    let m_ghost = MenuItem::with_id(app, "tray_ghost", s_ghost, true, None::<&str>)?;
    let m_doff = MenuItem::with_id(app, "tray_dock_off", s_doff, true, None::<&str>)?;
    let m_dtop = MenuItem::with_id(app, "tray_dock_top", s_dtop, true, None::<&str>)?;
    let m_dbot = MenuItem::with_id(app, "tray_dock_bottom", s_dbot, true, None::<&str>)?;
    let m_search = MenuItem::with_id(app, "tray_search", s_search, true, None::<&str>)?;
    let m_pl = MenuItem::with_id(app, "tray_playlist", s_pl, true, None::<&str>)?;
    let m_set = MenuItem::with_id(app, "tray_settings", s_set, true, None::<&str>)?;
    let m_upd = MenuItem::with_id(app, "tray_update", s_upd, true, None::<&str>)?;
    let m_exit = MenuItem::with_id(app, "tray_exit", s_exit, true, None::<&str>)?;
    let sep1 = PredefinedMenuItem::separator(app)?;
    let sep2 = PredefinedMenuItem::separator(app)?;
    let sep3 = PredefinedMenuItem::separator(app)?;
    Menu::with_items(
        app,
        &[
            &m_show, &m_ghost, &sep1, &m_doff, &m_dtop, &m_dbot, &sep2, &m_search, &m_pl, &m_set,
            &m_upd, &sep3, &m_exit,
        ],
    )
}

fn apply_acrylic_to_window(win: &WebviewWindow, cfg: &AppConfig) {
    #[cfg(windows)]
    if let Ok(hwnd) = win.hwnd() {
        // Calm dark slate tint: rgb(16, 19, 24)
        win_native::apply_window_acrylic(
            hwnd.0 as isize,
            cfg.acrylic_enabled,
            cfg.acrylic_tint_alpha,
            (16, 19, 24),
        );
    }
}

fn is_window_effectively_maximized(win: &WebviewWindow) -> bool {
    if win.is_maximized().unwrap_or(false) {
        return true;
    }
    #[cfg(windows)]
    if let Ok(hwnd) = win.hwnd() {
        if win_native::is_window_zoomed(hwnd.0 as isize) {
            return true;
        }
        if let Ok(size) = win.outer_size() {
            let work = win_native::get_monitor_work_area(hwnd.0 as isize);
            if (size.width as i32) >= work.width - 24 && (size.height as i32) >= work.height - 24 {
                return true;
            }
        }
    }
    false
}

/// Synchronizes always-on-top Z-order and Win32 DWM attributes whenever the window enters or leaves
/// maximized / full-screen-cover state so `Alt+Tab` cleanly brings other windows on top while maximized,
/// and restores floating always-on-top behavior when unmaximized.
fn sync_maximized_window_state(
    win: &WebviewWindow,
    state: &AppState,
    target_override: Option<bool>,
) -> bool {
    let is_max = target_override.unwrap_or_else(|| is_window_effectively_maximized(win));
    let want_topmost = !is_max;
    let prev_max = state.window_maximized.swap(is_max, Ordering::AcqRel);

    #[cfg(windows)]
    let topmost_mismatch = win
        .hwnd()
        .map(|h| win_native::is_window_topmost(h.0 as isize) != want_topmost)
        .unwrap_or(false);
    #[cfg(not(windows))]
    let topmost_mismatch = false;

    if prev_max != is_max || topmost_mismatch || target_override.is_some() {
        let _ = win.set_always_on_top(want_topmost);
        #[cfg(windows)]
        if let Ok(hwnd) = win.hwnd() {
            win_native::apply_maximized_window_attrs(hwnd.0 as isize, is_max);
        }
        let _ = win.emit("maximized-changed", is_max);
    }
    is_max
}

fn apply_dock_geometry(win: &WebviewWindow, state: &AppState, mode: &str) {
    if (mode == "top" || mode == "bottom") && is_window_effectively_maximized(win) {
        let _ = win.unmaximize();
        sync_maximized_window_state(win, state, Some(false));
    }
    let mut cfg = state.config.lock().unwrap();
    let prev_mode = cfg.dock_mode.clone();
    cfg.dock_mode = mode.to_string();

    #[cfg(windows)]
    let work = win
        .hwnd()
        .map(|h| win_native::get_monitor_work_area(h.0 as isize))
        .unwrap_or(win_native::MonitorWorkArea {
            id: "mon_default".to_string(),
            x: 0,
            y: 0,
            width: 1920,
            height: 1040,
        });

    if mode == "top" || mode == "bottom" {
        if prev_mode == "off" {
            if let (Ok(pos), Ok(size)) = (win.outer_position(), win.outer_size()) {
                *state.saved_normal_rect.lock().unwrap() = Some(RectGeom {
                    x: pos.x,
                    y: pos.y,
                    w: size.width,
                    h: size.height,
                });
            }
        }
        let pill_w = (work.width as f64 * 0.44).clamp(480.0, 820.0) as u32;
        let pill_h = 50u32;
        let pill_x = work.x + (work.width - pill_w as i32) / 2;
        let pill_y = if mode == "top" {
            work.y + 8
        } else {
            work.y + work.height - pill_h as i32 - 8
        };
        let _ = win.set_size(PhysicalSize::new(pill_w, pill_h));
        let _ = win.set_position(PhysicalPosition::new(pill_x, pill_y));
    } else if let Some(saved) = state.saved_normal_rect.lock().unwrap().take() {
        let _ = win.set_size(PhysicalSize::new(saved.w.max(360), saved.h.max(150)));
        let _ = win.set_position(PhysicalPosition::new(saved.x, saved.y));
    } else {
        let _ = win.set_size(PhysicalSize::new(cfg.win_w.max(360), cfg.win_h.max(150)));
        let _ = win.set_position(PhysicalPosition::new(cfg.win_x, cfg.win_y));
    }
    let _ = save_config(&state.base_dir, &cfg);
}

/// Core async pipeline: fetches lyrics for a given `gen_id`, applies RemixSyncEngine,
/// triggers contextual Groq/Google translation, and runs non-blocking AcoustID + Whisper fallback!
async fn run_track_lyric_pipeline(
    app: AppHandle,
    state: Arc<AppState>,
    gen_id: u64,
    title: String,
    artist: String,
    duration: f64,
    video_id: String,
    ytdlp_meta: Option<YtDlpMeta>,
) {
    let parsed = parse_track_metadata(&title, &artist, ytdlp_meta.as_ref());
    let track_key = build_stable_cache_key(&video_id, &parsed.title, parsed.primary_artist(), duration);

    let mut result = state
        .provider
        .fetch_lyrics(&title, &artist, duration, &video_id, ytdlp_meta.as_ref())
        .await;

    // Stale generation guard: if track changed while fetching, drop silently!
    if state.generation_id.load(Ordering::SeqCst) != gen_id {
        return;
    }

    // Fast-path YouTube Caption opening-lyrics identification & Remix anchor calibration
    if let Some(cap_url) = ytdlp_meta
        .as_ref()
        .map(|m| m.caption_url.trim())
        .filter(|u| !u.is_empty())
    {
        let need_id_now = result.as_ref().map(|r| r.uncertain || r.lines.is_empty()).unwrap_or(true);
        let need_anchors_now = result
            .as_ref()
            .map(|r| r.version_kind != "original" && r.caption_anchors.is_empty())
            .unwrap_or(false);
        if need_id_now || need_anchors_now {
            if let Ok(resp) = state
                .http
                .get(cap_url)
                .timeout(std::time::Duration::from_secs(5))
                .send()
                .await
            {
                if let Ok(raw_cap) = resp.text().await {
                    if state.generation_id.load(Ordering::SeqCst) != gen_id {
                        return;
                    }
                    let opening = extract_caption_opening_lines(&raw_cap, 75.0, 14);
                    if !opening.is_empty() {
                        if need_id_now {
                            if let Some(id_res) = state
                                .provider
                                .identify_by_opening_lyrics(
                                    &opening,
                                    duration,
                                    parsed.is_tempo_variant(),
                                    &parsed.version_kind,
                                )
                                .await
                            {
                                if state.generation_id.load(Ordering::SeqCst) != gen_id {
                                    return;
                                }
                                result = Some(id_res);
                            }
                        } else if let Some(ref mut existing) = result {
                            let (score, anchors) = match_opening_lyrics_to_lrc(&opening, &existing.lines);
                            if score >= 0.48 && !anchors.is_empty() {
                                existing.caption_anchors = anchors;
                            }
                        }
                    }
                }
            }
        }
    }

    let (
        saved_tempo,
        auto_remix,
        enable_trans,
        enable_rom,
        use_llm,
        target_lang,
        proxy_url,
        groq_key,
        groq_model,
        want_video_mirror,
    ) = {
        let cfg = state.config.lock().unwrap();
        (
            cfg.track_tempos.get(&track_key).copied(),
            cfg.auto_remix_sync,
            cfg.enable_translation,
            cfg.enable_romanization,
            cfg.enable_llm_translation,
            cfg.translate_lang.clone(),
            cfg.proxy_url.clone(),
            cfg.groq_api_key.clone(),
            cfg.groq_model.clone(),
            cfg.display_mode == 1 || (cfg.display_mode == 3 && cfg.karaoke_show_video),
        )
    };

    // Auto-resolve the real YouTube MV stream (muted & synced!) whenever Video mode is active on an external track!
    let is_internal_now = state.internal_player.lock().unwrap().active;
    if want_video_mirror && !is_internal_now {
        spawn_mirror_video_resolver(
            app.clone(),
            Arc::clone(&state),
            gen_id,
            parsed.title.clone(),
            parsed.primary_artist().to_string(),
            video_id.clone(),
        );
    }

    if let Some(res) = result.clone() {
        {
            // If we found the exact Remix LRC itself (not original fallback), lock tempo to 1.00x!
            let eff_vkind = if res.version_kind == "remix" && !res.remix_matched_original {
                "original"
            } else {
                res.version_kind.as_str()
            };
            let mut eng = state.remix_engine.lock().unwrap();
            eng.set_enabled(auto_remix);
            eng.configure_track(
                eff_vkind,
                res.explicit_tempo_scale,
                saved_tempo,
                duration,
                res.source_duration,
                res.sync_offset,
                &res.lines,
            );
            if !res.caption_anchors.is_empty() {
                eng.apply_anchors(&res.caption_anchors);
            }
        }
        *state.current_lyrics.lock().unwrap() = Some(res.clone());
        *state.current_translation.lock().unwrap() = None;
        state.sync_dirty.store(true, Ordering::Release);
        let _ = app.emit("lyrics-updated", &res);

        // Kick off whole-song contextual LLM translation if needed
        if (enable_trans || enable_rom) && !res.lines.is_empty() && !res.uncertain {
            let app_t = app.clone();
            let state_t = Arc::clone(&state);
            let lines_clone = res.lines.clone();
            let t_title = res.title.clone();
            let t_artist = res.artist.clone();
            tokio::spawn(async move {
                if let Some(bundle) = translate_lyrics_contextual(
                    &state_t.http,
                    &state_t.cache,
                    &lines_clone,
                    &t_title,
                    &t_artist,
                    &target_lang,
                    &proxy_url,
                    &groq_key,
                    &groq_model,
                    use_llm,
                )
                .await
                {
                    if state_t.generation_id.load(Ordering::SeqCst) == gen_id {
                        *state_t.current_translation.lock().unwrap() = Some(bundle.clone());
                        let _ = app_t.emit("translation-updated", &bundle);
                    }
                }
            });
        }
    } else {
        {
            let mut eng = state.remix_engine.lock().unwrap();
            eng.configure_track(&parsed.version_kind, parsed.explicit_tempo_scale, None, duration, 0.0, 0.0, &[]);
        }
        *state.current_lyrics.lock().unwrap() = None;
        *state.current_translation.lock().unwrap() = None;
        let _ = app.emit("lyrics-updated", Option::<LyricsResult>::None);
    }

    // Background Smart Audio Intelligence:
    // Vocal-triggered 2-stage AcoustID + offline Whisper alignment so lyric speed & cut-intro offset auto-lock!
    let needs_id = result.as_ref().map(|r| r.uncertain || r.lines.is_empty()).unwrap_or(true);
    let has_anchors = result.as_ref().map(|r| r.caption_anchors.len() >= 2).unwrap_or(false);
    let is_remix_orig = result.as_ref().map(|r| r.remix_matched_original).unwrap_or(false);
    let needs_offset_align = result
        .as_ref()
        .map(|r| {
            r.sync_offset.abs() >= 1.5
                || !r.has_real_timestamps
                || r.remix_matched_original
                || (duration > 30.0 && r.source_duration > 30.0 && (r.source_duration - duration).abs() >= 6.0)
        })
        .unwrap_or(false);

    if needs_id || needs_offset_align || ((auto_remix || is_remix_orig) && !has_anchors) {
        let app_ai = app.clone();
        let state_ai = Arc::clone(&state);
        let vid_clone = video_id.clone();
        let vkind = parsed.version_kind.clone();
        tokio::spawn(async move {
            // Stage 1: wait until WASAPI hears >= 2.0s of actual singing vocals (or max 8s fallback)
            let mut vocal_ticks = 0u32;
            for tick in 0..16u32 {
                tokio::time::sleep(std::time::Duration::from_millis(500)).await;
                if state_ai.generation_id.load(Ordering::SeqCst) != gen_id {
                    return;
                }
                let dsp_s = state_ai.dsp.lock().unwrap().snapshot();
                if dsp_s.vocal_active {
                    vocal_ticks += 1;
                }
                if vocal_ticks >= 4 && tick >= 5 {
                    break;
                }
            }
            let anchors_1 = run_audio_intelligence_pass(
                app_ai.clone(),
                Arc::clone(&state_ai),
                gen_id,
                duration,
                vid_clone.clone(),
                vkind.clone(),
                needs_id,
                Vec::new(),
            )
            .await;

            // Stage 2: 8s later, run a second quick vocal probe to lock exact speed + offset across 2 points!
            if state_ai.generation_id.load(Ordering::SeqCst) != gen_id {
                return;
            }
            if anchors_1.len() < 3 {
                tokio::time::sleep(std::time::Duration::from_secs(8)).await;
                if state_ai.generation_id.load(Ordering::SeqCst) != gen_id {
                    return;
                }
                let _ = run_audio_intelligence_pass(
                    app_ai,
                    state_ai,
                    gen_id,
                    duration,
                    vid_clone,
                    vkind,
                    false,
                    anchors_1,
                )
                .await;
            }
        });
    }
}

fn spawn_mirror_video_resolver(
    app: AppHandle,
    state: Arc<AppState>,
    gen_id: u64,
    clean_title: String,
    primary_artist: String,
    video_id: String,
) {
    tokio::spawn(async move {
        let query = if !video_id.trim().is_empty() {
            video_id.clone()
        } else if !primary_artist.trim().is_empty() {
            format!("{} {} official mv", clean_title.trim(), primary_artist.trim())
        } else {
            format!("{} official mv", clean_title.trim())
        };
        if query.trim().len() < 3 {
            return;
        }

        // Fast-path: resolve video_id quickly (<0.8s) so we can also fetch SponsorBlock MV intro offset!
        let found_vid = if !video_id.trim().is_empty() {
            Some(video_id.clone())
        } else {
            quick_search_youtube_video_id(&state.http, &query).await
        };

        if state.generation_id.load(Ordering::SeqCst) != gen_id {
            return;
        }

        // Only apply SponsorBlock MV intro offset when the user's playing video ACTUALLY has
        // extra duration over the studio LRC (or exact video_id was known), so searching for an
        // Official MV in Video Mode never falsely shifts a studio/lyric track!
        let should_check_sb = !video_id.trim().is_empty() || {
            let lg = state.current_lyrics.lock().unwrap();
            lg.as_ref()
                .map(|l| l.track_duration > l.source_duration + 3.0 && l.source_duration > 30.0)
                .unwrap_or(false)
        };
        if should_check_sb {
            if let Some(ref vid) = found_vid {
                let sb_intro = state.provider.fetch_sponsorblock_intro(vid).await;
                if sb_intro >= 1.5 && state.generation_id.load(Ordering::SeqCst) == gen_id {
                    state.remix_engine.lock().unwrap().apply_sponsorblock_intro(sb_intro);
                }
            }
        }

        // Try direct HLS m3u8 stream via yt-dlp.exe (zero YouTube UI chrome, exact seek sync!)
        let lookup_target = found_vid.as_deref().unwrap_or(&query);
        if let Ok(resolved) = resolve_youtube_video(&state.base_dir, lookup_target, true).await {
            if state.generation_id.load(Ordering::SeqCst) != gen_id {
                return;
            }
            if !resolved.stream_url.is_empty() {
                let payload = MirrorVideoPayload {
                    video_id: resolved.video_id,
                    title: resolved.title,
                    thumbnail: resolved.thumbnail,
                    stream_url: resolved.stream_url,
                    is_hls: resolved.is_hls,
                    embed_fallback: false,
                    duration: resolved.duration,
                };
                let _ = app.emit("mirror-video-ready", &payload);
                return;
            }
        }

        // Zero-dependency fallback (works even on PCs without yt-dlp.exe or Node.js!):
        // Emit YouTube embed video_id + crisp YouTube MV thumbnail!
        if state.generation_id.load(Ordering::SeqCst) != gen_id {
            return;
        }
        if let Some(vid) = found_vid {
            let payload = MirrorVideoPayload {
                thumbnail: format!("https://i.ytimg.com/vi/{vid}/hqdefault.jpg"),
                video_id: vid,
                title: clean_title,
                stream_url: String::new(),
                is_hls: false,
                embed_fallback: true,
                duration: 0.0,
            };
            let _ = app.emit("mirror-video-ready", &payload);
        } else {
            let _ = app.emit("mirror-video-failed", ());
        }
    });
}

async fn run_audio_intelligence_pass(
    app: AppHandle,
    state: Arc<AppState>,
    gen_id: u64,
    duration: f64,
    video_id: String,
    version_kind: String,
    needs_song_id: bool,
    mut prev_anchors: Vec<(f64, f64)>,
) -> Vec<(f64, f64)> {
    let (pcm, start_pos) = {
        let ring = state.pcm_ring.lock().unwrap();
        ring.snapshot_last(14.0)
    };
    if pcm.len() < audio_dsp::SAMPLE_RATE * 5 {
        return prev_anchors;
    }

    let (
        en_fp,
        en_whisper,
        proxy_url,
        acoustid_key,
        whisper_model,
        groq_key,
        groq_model,
        en_trans,
        en_rom,
        use_llm,
        target_lang,
    ) = {
        let cfg = state.config.lock().unwrap();
        (
            cfg.enable_audio_fingerprint,
            cfg.enable_whisper_align,
            cfg.proxy_url.clone(),
            cfg.acoustid_api_key.clone(),
            cfg.whisper_model_path.clone(),
            cfg.groq_api_key.clone(),
            cfg.groq_model.clone(),
            cfg.enable_translation,
            cfg.enable_romanization,
            cfg.enable_llm_translation,
            cfg.translate_lang.clone(),
        )
    };

    // 1. Pure-Rust AcoustID Audio Fingerprint Identification (Cloudflare Proxy or personal key)
    if needs_song_id && en_fp && (!proxy_url.trim().is_empty() || !acoustid_key.trim().is_empty()) {
        if let Some(aid) = lookup_acoustid(&state.http, &proxy_url, &acoustid_key, &pcm, duration).await {
            if state.generation_id.load(Ordering::SeqCst) != gen_id {
                return prev_anchors;
            }
            if let Some(mut res) = state
                .provider
                .fetch_lyrics(&aid.title, &aid.artist, aid.duration.max(duration), &video_id, None)
                .await
            {
                if state.generation_id.load(Ordering::SeqCst) != gen_id {
                    return prev_anchors;
                }
                if !res.lines.is_empty() && !res.uncertain {
                    res.identified_by_fingerprint = true;
                    {
                        let mut eng = state.remix_engine.lock().unwrap();
                        eng.configure_track(
                            &version_kind,
                            res.explicit_tempo_scale,
                            None,
                            duration,
                            res.source_duration,
                            res.sync_offset,
                            &res.lines,
                        );
                    }
                    *state.current_lyrics.lock().unwrap() = Some(res.clone());
                    let _ = app.emit("lyrics-updated", &res);
                    if en_trans || en_rom {
                        if let Some(bundle) = translate_lyrics_contextual(
                            &state.http,
                            &state.cache,
                            &res.lines,
                            &res.title,
                            &res.artist,
                            &target_lang,
                            &proxy_url,
                            &groq_key,
                            &groq_model,
                            use_llm,
                        )
                        .await
                        {
                            if state.generation_id.load(Ordering::SeqCst) == gen_id {
                                *state.current_translation.lock().unwrap() = Some(bundle.clone());
                                let _ = app.emit("translation-updated", &bundle);
                            }
                        }
                    }
                    return prev_anchors;
                }
            }
        }
    }

    // 2. Offline whisper.cpp (ggml-base.bin) or Groq Whisper fallback ->
    //    identify song by sung vocals OR auto-calibrate exact lyric speed & offset!
    if en_whisper {
        let segs = transcribe_opening_audio(
            &state.http,
            &state.base_dir,
            &whisper_model,
            &groq_key,
            &pcm,
            start_pos,
        )
        .await;
        if state.generation_id.load(Ordering::SeqCst) != gen_id || segs.is_empty() {
            return prev_anchors;
        }

        let current_opt = state.current_lyrics.lock().unwrap().clone();
        if current_opt.as_ref().map(|r| r.uncertain || r.lines.is_empty()).unwrap_or(true) {
            let is_remix = version_kind != "original";
            if let Some(res) = state
                .provider
                .identify_by_opening_lyrics(&segs, duration, is_remix, &version_kind)
                .await
            {
                if state.generation_id.load(Ordering::SeqCst) != gen_id {
                    return prev_anchors;
                }
                {
                    let mut eng = state.remix_engine.lock().unwrap();
                    eng.configure_track(
                        &version_kind,
                        res.explicit_tempo_scale,
                        None,
                        duration,
                        res.source_duration,
                        res.sync_offset,
                        &res.lines,
                    );
                    if !res.caption_anchors.is_empty() {
                        eng.apply_anchors(&res.caption_anchors);
                    }
                }
                *state.current_lyrics.lock().unwrap() = Some(res.clone());
                let _ = app.emit("lyrics-updated", &res);
                if en_trans || en_rom {
                    if let Some(bundle) = translate_lyrics_contextual(
                        &state.http,
                        &state.cache,
                        &res.lines,
                        &res.title,
                        &res.artist,
                        &target_lang,
                        &proxy_url,
                        &groq_key,
                        &groq_model,
                        use_llm,
                    )
                    .await
                    {
                        if state.generation_id.load(Ordering::SeqCst) == gen_id {
                            *state.current_translation.lock().unwrap() = Some(bundle.clone());
                            let _ = app.emit("translation-updated", &bundle);
                        }
                    }
                }
            }
        } else if let Some(existing) = current_opt {
            let (score, new_anchors) = match_opening_lyrics_to_lrc(&segs, &existing.lines);
            if score >= 0.48 && !new_anchors.is_empty() {
                prev_anchors.extend(new_anchors);
                let mut eng = state.remix_engine.lock().unwrap();
                eng.apply_anchors(&prev_anchors);
            }
        }
    }
    prev_anchors
}

// ============================================================================
// Tauri v2 IPC Commands
// ============================================================================

#[tauri::command]
fn get_bootstrap_state(state: State<'_, Arc<AppState>>) -> BootstrapState {
    let mut cfg = state.config.lock().unwrap().clone();
    #[cfg(windows)]
    {
        cfg.start_with_windows = win_native::is_start_with_windows();
    }
    let playlists = state.playlists.lock().unwrap().clone();
    let app_id = state.last_music_app_id.lock().unwrap().clone();
    let audio = win_native::get_audio_state(&app_id);
    *state.current_device_id.lock().unwrap() = audio.default_device_id.clone();
    let batteries = win_native::query_bluetooth_batteries();
    let caps = EngineCapabilities {
        app_version: APP_VERSION.to_string(),
        whisper_model_ready: resolve_whisper_model(&state.base_dir, &cfg.whisper_model_path).is_some(),
        whisper_cli_ready: resolve_whisper_cli(&state.base_dir).is_some(),
        ytdlp_ready: resolve_ytdlp_bin(&state.base_dir).is_some(),
        proxy_configured: !cfg.proxy_url.trim().is_empty(),
        groq_configured: !cfg.groq_api_key.trim().is_empty(),
        acoustid_configured: !cfg.acoustid_api_key.trim().is_empty(),
    };
    BootstrapState {
        config: cfg,
        playlists,
        capabilities: caps,
        audio,
        batteries,
        current_track: state.current_track.lock().unwrap().clone(),
        current_lyrics: state.current_lyrics.lock().unwrap().clone(),
        current_translation: state.current_translation.lock().unwrap().clone(),
        mandatory_update: state.mandatory_update.lock().unwrap().clone(),
        ghost_mode: state.ghost_mode.load(Ordering::Relaxed),
        debug_hud: state.debug_hud.load(Ordering::Relaxed),
        window_maximized: state.window_maximized.load(Ordering::Relaxed),
    }
}

#[tauri::command]
async fn update_config(
    app: AppHandle,
    win: WebviewWindow,
    state: State<'_, Arc<AppState>>,
    new_config: AppConfig,
) -> Result<EngineCapabilities, String> {
    let (lang_changed, startup_changed, translate_changed) = {
        let mut guard = state.config.lock().unwrap();
        let lc = guard.app_lang != new_config.app_lang;
        let sc = guard.start_with_windows != new_config.start_with_windows;
        let tc = guard.translate_lang != new_config.translate_lang
            || guard.enable_translation != new_config.enable_translation
            || guard.enable_llm_translation != new_config.enable_llm_translation
            || guard.proxy_url != new_config.proxy_url
            || guard.groq_api_key != new_config.groq_api_key;
        *guard = new_config.clone();
        save_config(&state.base_dir, &guard)?;
        (lc, sc, tc)
    };

    apply_acrylic_to_window(&win, &new_config);
    state
        .hotkeys_enabled
        .store(new_config.enable_global_hotkeys, Ordering::Relaxed);
    state
        .remix_engine
        .lock()
        .unwrap()
        .set_enabled(new_config.auto_remix_sync);

    if startup_changed {
        let _ = win_native::set_start_with_windows(new_config.start_with_windows);
    }

    if lang_changed {
        if let Some(tray) = app.tray_by_id("main-tray") {
            if let Ok(menu) = build_tray_menu(&app, &new_config.app_lang) {
                let _ = tray.set_menu(Some(menu));
            }
        }
    }

    if translate_changed && (new_config.enable_translation || new_config.enable_romanization) {
        if let Some(lyr) = state.current_lyrics.lock().unwrap().clone() {
            if !lyr.lines.is_empty() && !lyr.uncertain {
                let gen_id = state.generation_id.load(Ordering::SeqCst);
                let app_t = app.clone();
                let st = Arc::clone(&state);
                let cfg_t = new_config.clone();
                tokio::spawn(async move {
                    if let Some(bundle) = translate_lyrics_contextual(
                        &st.http,
                        &st.cache,
                        &lyr.lines,
                        &lyr.title,
                        &lyr.artist,
                        &cfg_t.translate_lang,
                        &cfg_t.proxy_url,
                        &cfg_t.groq_api_key,
                        &cfg_t.groq_model,
                        cfg_t.enable_llm_translation,
                    )
                    .await
                    {
                        if st.generation_id.load(Ordering::SeqCst) == gen_id {
                            *st.current_translation.lock().unwrap() = Some(bundle.clone());
                            let _ = app_t.emit("translation-updated", &bundle);
                        }
                    }
                });
            }
        }
    }

    let _ = app.emit("config-updated", &new_config);
    Ok(EngineCapabilities {
        app_version: APP_VERSION.to_string(),
        whisper_model_ready: resolve_whisper_model(&state.base_dir, &new_config.whisper_model_path).is_some(),
        whisper_cli_ready: resolve_whisper_cli(&state.base_dir).is_some(),
        ytdlp_ready: resolve_ytdlp_bin(&state.base_dir).is_some(),
        proxy_configured: !new_config.proxy_url.trim().is_empty(),
        groq_configured: !new_config.groq_api_key.trim().is_empty(),
        acoustid_configured: !new_config.acoustid_api_key.trim().is_empty(),
    })
}

#[tauri::command]
fn apply_preset(
    app: AppHandle,
    win: WebviewWindow,
    state: State<'_, Arc<AppState>>,
    preset: String,
) -> Result<AppConfig, String> {
    let updated = {
        let mut cfg = state.config.lock().unwrap();
        apply_ui_preset(&mut cfg, &preset);
        save_config(&state.base_dir, &cfg)?;
        cfg.clone()
    };
    apply_acrylic_to_window(&win, &updated);
    apply_dock_geometry(&win, &state, &updated.dock_mode);
    let _ = app.emit("config-updated", &updated);
    Ok(updated)
}

#[tauri::command]
fn set_dock_mode(
    app: AppHandle,
    win: WebviewWindow,
    state: State<'_, Arc<AppState>>,
    mode: String,
) -> AppConfig {
    let m = match mode.as_str() {
        "top" => "top",
        "bottom" => "bottom",
        _ => "off",
    };
    apply_dock_geometry(&win, &state, m);
    let cfg = state.config.lock().unwrap().clone();
    let _ = app.emit("config-updated", &cfg);
    cfg
}

#[tauri::command]
fn set_ghost_mode(
    app: AppHandle,
    win: WebviewWindow,
    state: State<'_, Arc<AppState>>,
    enabled: bool,
) {
    state.ghost_mode.store(enabled, Ordering::Relaxed);
    #[cfg(windows)]
    if let Ok(hwnd) = win.hwnd() {
        win_native::set_click_through(hwnd.0 as isize, enabled);
    }
    let _ = app.emit("ghost-changed", enabled);
}

#[tauri::command]
fn window_minimize(win: WebviewWindow, state: State<'_, Arc<AppState>>) {
    state.window_minimized.store(true, Ordering::Relaxed);
    let _ = win.minimize();
}

#[tauri::command]
fn window_toggle_maximize(win: WebviewWindow, state: State<'_, Arc<AppState>>) -> bool {
    state.window_minimized.store(false, Ordering::Relaxed);
    state.window_visible.store(true, Ordering::Relaxed);
    state.hidden_by_fullscreen.store(false, Ordering::Relaxed);
    state.sync_dirty.store(true, Ordering::Release);

    #[cfg(windows)]
    let zoomed = win
        .hwnd()
        .map(|h| win_native::is_window_zoomed(h.0 as isize))
        .unwrap_or(false);
    #[cfg(not(windows))]
    let zoomed = false;

    if win.is_maximized().unwrap_or(false) || zoomed {
        let _ = win.unmaximize();
        sync_maximized_window_state(&win, &state, Some(false));
        false
    } else {
        // Drop always-on-top BEFORE maximizing so Windows never pins the full-screen window above Alt+Tab targets
        sync_maximized_window_state(&win, &state, Some(true));
        let _ = win.maximize();
        true
    }
}

#[tauri::command]
fn window_hide_to_tray(win: WebviewWindow, state: State<'_, Arc<AppState>>) {
    state.window_visible.store(false, Ordering::Relaxed);
    let _ = win.hide();
}

#[tauri::command]
fn window_close_app(app: AppHandle, state: State<'_, Arc<AppState>>) {
    if let Some(staged) = state.pending_update_path.lock().unwrap().take() {
        let _ = updater::apply_staged_update(&staged);
    }
    app.exit(0);
}

#[tauri::command]
fn window_save_geometry(win: WebviewWindow, state: State<'_, Arc<AppState>>) {
    let mut cfg = state.config.lock().unwrap();
    if cfg.dock_mode != "off"
        || win.is_minimized().unwrap_or(false)
        || is_window_effectively_maximized(&win)
    {
        return;
    }
    if let (Ok(pos), Ok(size)) = (win.outer_position(), win.outer_size()) {
        if size.width >= 300 && size.height >= 120 {
            cfg.win_x = pos.x;
            cfg.win_y = pos.y;
            cfg.win_w = size.width;
            cfg.win_h = size.height;
            #[cfg(windows)]
            if let Ok(hwnd) = win.hwnd() {
                let mon = win_native::get_monitor_work_area(hwnd.0 as isize);
                let mode_key = format!("mode_{}", cfg.display_mode);
                cfg.monitor_geometries
                    .entry(mon.id)
                    .or_default()
                    .insert(
                        mode_key,
                        RectGeom {
                            x: pos.x,
                            y: pos.y,
                            w: size.width,
                            h: size.height,
                        },
                    );
            }
            let _ = save_config(&state.base_dir, &cfg);
        }
    }
}

#[tauri::command]
fn media_control(state: State<'_, Arc<AppState>>, action: String, value: Option<f64>) {
    let cmd = match action.as_str() {
        "play_pause" => MediaCommand::PlayPause,
        "next" => MediaCommand::Next,
        "prev" => MediaCommand::Prev,
        "seek_abs" => MediaCommand::SeekAbsolute(value.unwrap_or(0.0)),
        "seek_rel" => MediaCommand::SeekRelative(value.unwrap_or(0.0)),
        _ => return,
    };
    let _ = state.media_cmd_tx.send(cmd);
}

#[tauri::command]
fn adjust_track_offset(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    delta_ms: i32,
    reset: bool,
) -> i32 {
    let track_key = state
        .current_track
        .lock()
        .unwrap()
        .as_ref()
        .map(|t| t.track_key.clone())
        .unwrap_or_default();

    let mut cfg = state.config.lock().unwrap();
    let new_sec = if !track_key.is_empty() {
        let cur = cfg.track_offsets.get(&track_key).copied().unwrap_or(0.0);
        let next = if reset {
            0.0
        } else {
            (cur + delta_ms as f64 / 1000.0).clamp(-15.0, 15.0)
        };
        if next.abs() < 0.001 {
            cfg.track_offsets.remove(&track_key);
        } else {
            cfg.track_offsets.insert(track_key, next);
        }
        next
    } else {
        let next = if reset {
            0.0
        } else {
            (cfg.sync_offset + delta_ms as f64 / 1000.0).clamp(-15.0, 15.0)
        };
        cfg.sync_offset = next;
        next
    };
    let _ = save_config(&state.base_dir, &cfg);
    let ms = (new_sec * 1000.0).round() as i32;
    let _ = app.emit("offset-toast", ms);
    ms
}

#[tauri::command]
fn set_device_offset(
    state: State<'_, Arc<AppState>>,
    device_id: String,
    device_name: String,
    offset_ms: i32,
) -> Result<(), String> {
    let mut cfg = state.config.lock().unwrap();
    cfg.device_offsets_ms.insert(
        device_id,
        DeviceOffsetEntry {
            name: device_name,
            offset_ms: offset_ms.clamp(-1000, 1000),
        },
    );
    save_config(&state.base_dir, &cfg)
}

#[tauri::command]
fn set_manual_tempo(state: State<'_, Arc<AppState>>, tempo: f64) -> f64 {
    let clamped = (tempo.clamp(0.50, 2.00) * 1000.0).round() / 1000.0;
    state.remix_engine.lock().unwrap().set_manual_tempo(clamped);
    state.sync_dirty.store(true, Ordering::Release);
    if let Some(tr) = state.current_track.lock().unwrap().as_ref() {
        let mut cfg = state.config.lock().unwrap();
        if (clamped - 1.0).abs() < 0.0005 {
            cfg.track_tempos.remove(&tr.track_key);
        } else {
            cfg.track_tempos.insert(tr.track_key.clone(), clamped);
        }
        let _ = save_config(&state.base_dir, &cfg);
    }
    clamped
}

#[tauri::command]
fn set_debug_hud(state: State<'_, Arc<AppState>>, enabled: bool) {
    state.debug_hud.store(enabled, Ordering::Relaxed);
}

#[tauri::command]
fn report_internal_player(
    state: State<'_, Arc<AppState>>,
    active: bool,
    playing: bool,
    position: f64,
    duration: f64,
) {
    let mut ip = state.internal_player.lock().unwrap();
    ip.active = active;
    ip.playing = playing;
    ip.position = position.max(0.0);
    if duration > 0.0 {
        ip.duration = duration;
    }
    if active {
        *state.shared_media_pos.lock().unwrap() = ip.position;
    }
}

#[tauri::command]
async fn select_lyric_candidate(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    candidate_index: usize,
) -> Result<LyricsResult, String> {
    let (mut chosen, tr_info) = {
        let cur = state
            .current_lyrics
            .lock()
            .unwrap()
            .clone()
            .ok_or_else(|| "No active lyrics state".to_string())?;
        let cand = cur
            .candidates
            .get(candidate_index)
            .cloned()
            .ok_or_else(|| "Invalid candidate index".to_string())?;
        let tr = state.current_track.lock().unwrap().clone();
        let eff_dur = tr
            .as_ref()
            .map(|t| t.duration)
            .filter(|d| *d > 1.0)
            .unwrap_or(cur.track_duration);
        let parsed_arts = if cand.artist.trim().is_empty() {
            cur.parsed_artists
        } else {
            vec![cand.artist.clone()]
        };
        let res = LyricsResult {
            title: cand.title.clone(),
            artist: cand.artist,
            source: cand.source,
            synced: cand.synced,
            has_real_timestamps: cand.has_real_timestamps,
            uncertain: false,
            pinned: true,
            confidence: cand.confidence.max(0.95),
            source_duration: cand.source_duration,
            track_duration: eff_dur,
            sync_offset: 0.0,
            version_kind: cur.version_kind,
            explicit_tempo_scale: cur.explicit_tempo_scale,
            remix_matched_original: cur.remix_matched_original,
            identified_by_opening_lyrics: false,
            identified_by_fingerprint: false,
            caption_anchors: Vec::new(),
            parsed_title: cand.title,
            parsed_artists: parsed_arts,
            video_id: cur.video_id,
            lines: cand.lines,
            raw_lrc: cand.raw_lrc,
            candidates: cur.candidates,
        };
        (res, tr)
    };

    chosen.pinned = true;
    if let Some(ref tr) = tr_info {
        let mut cache_copy = chosen.clone();
        cache_copy.candidates.clear();
        if let Ok(val) = serde_json::to_value(&cache_copy) {
            let p = parse_track_metadata(&tr.raw_title, &tr.artist, None);
            state.cache.set_stable(&val, &tr.video_id, &p.title, &p.artist_display(), tr.duration, true);
            if let Some(alt) = p.swapped_hypothesis() {
                state.cache.set_stable(&val, &tr.video_id, &alt.title, &alt.artist_display(), tr.duration, true);
            }
            if let Some(nat) = lyrics::extract_native_intl_hypothesis(&tr.raw_title, &p) {
                state.cache.set_stable(&val, &tr.video_id, &nat.title, &nat.artist_display(), tr.duration, true);
            }
            state.cache.set_stable(&val, &tr.video_id, &chosen.title, &chosen.artist, tr.duration, true);
        }
    }

    {
        let mut eng = state.remix_engine.lock().unwrap();
        eng.configure_track(
            &chosen.version_kind,
            chosen.explicit_tempo_scale,
            None,
            chosen.track_duration,
            chosen.source_duration,
            chosen.sync_offset,
            &chosen.lines,
        );
    }

    let gen_id = state.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
    *state.current_lyrics.lock().unwrap() = Some(chosen.clone());
    *state.current_translation.lock().unwrap() = None;
    state.sync_dirty.store(true, Ordering::Release);
    let _ = app.emit("lyrics-updated", &chosen);

    // Trigger fresh contextual translation for the newly pinned candidate
    let (en_trans, en_rom, use_llm, lang, proxy_url, groq_key, groq_model) = {
        let cfg = state.config.lock().unwrap();
        (
            cfg.enable_translation,
            cfg.enable_romanization,
            cfg.enable_llm_translation,
            cfg.translate_lang.clone(),
            cfg.proxy_url.clone(),
            cfg.groq_api_key.clone(),
            cfg.groq_model.clone(),
        )
    };
    if (en_trans || en_rom) && !chosen.lines.is_empty() {
        let st = Arc::clone(&state);
        let app_t = app.clone();
        let lyr_c = chosen.clone();
        tokio::spawn(async move {
            if let Some(bundle) = translate_lyrics_contextual(
                &st.http,
                &st.cache,
                &lyr_c.lines,
                &lyr_c.title,
                &lyr_c.artist,
                &lang,
                &proxy_url,
                &groq_key,
                &groq_model,
                use_llm,
            )
            .await
            {
                if st.generation_id.load(Ordering::SeqCst) == gen_id {
                    *st.current_translation.lock().unwrap() = Some(bundle.clone());
                    let _ = app_t.emit("translation-updated", &bundle);
                }
            }
        });
    }

    Ok(chosen)
}

#[tauri::command]
async fn refresh_lyric_candidates(
    state: State<'_, Arc<AppState>>,
) -> Result<Vec<LyricCandidate>, String> {
    let tr = state
        .current_track
        .lock()
        .unwrap()
        .clone()
        .ok_or_else(|| "No active track".to_string())?;
    let fresh = state
        .provider
        .fetch_lyrics_with_options(&tr.raw_title, &tr.artist, tr.duration, &tr.video_id, None, true)
        .await;
    let cands = fresh.map(|r| r.candidates).unwrap_or_default();
    if !cands.is_empty() {
        let mut lg = state.current_lyrics.lock().unwrap();
        if let Some(ref mut cur) = *lg {
            cur.candidates = cands.clone();
        } else {
            let p = parse_track_metadata(&tr.raw_title, &tr.artist, None);
            *lg = Some(LyricsResult {
                title: p.title.clone(),
                artist: p.artist_display(),
                source: "Uncertain".to_string(),
                synced: false,
                has_real_timestamps: false,
                uncertain: true,
                pinned: false,
                confidence: 0.0,
                source_duration: 0.0,
                track_duration: tr.duration,
                sync_offset: 0.0,
                version_kind: p.version_kind,
                explicit_tempo_scale: p.explicit_tempo_scale,
                remix_matched_original: false,
                identified_by_opening_lyrics: false,
                identified_by_fingerprint: false,
                caption_anchors: Vec::new(),
                parsed_title: p.title,
                parsed_artists: p.artists,
                video_id: tr.video_id,
                lines: Vec::new(),
                raw_lrc: String::new(),
                candidates: cands.clone(),
            });
        }
    }
    Ok(cands)
}

#[tauri::command]
async fn unpin_and_refetch_lyrics(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> Result<Option<LyricsResult>, String> {
    let tr = state
        .current_track
        .lock()
        .unwrap()
        .clone()
        .ok_or_else(|| "No active track".to_string())?;
    let p = parse_track_metadata(&tr.raw_title, &tr.artist, None);
    state.cache.delete_stable(&tr.video_id, &p.title, &p.artist_display(), tr.duration, &tr.raw_title, &tr.artist);
    if let Some(alt) = p.swapped_hypothesis() {
        state.cache.delete_stable(&tr.video_id, &alt.title, &alt.artist_display(), tr.duration, "", "");
    }
    if let Some(nat) = lyrics::extract_native_intl_hypothesis(&tr.raw_title, &p) {
        state.cache.delete_stable(&tr.video_id, &nat.title, &nat.artist_display(), tr.duration, "", "");
    }
    if let Some(cur) = state.current_lyrics.lock().unwrap().clone() {
        state.cache.delete_stable(&tr.video_id, &cur.title, &cur.artist, tr.duration, "", "");
        state.cache.delete_stable(&tr.video_id, &cur.parsed_title, &cur.parsed_artists.join(", "), tr.duration, "", "");
    }

    let gen_id = state.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
    let fresh = state
        .provider
        .fetch_lyrics_with_options(&tr.raw_title, &tr.artist, tr.duration, &tr.video_id, None, true)
        .await;
    if state.generation_id.load(Ordering::SeqCst) != gen_id {
        return Ok(None);
    }

    if let Some(ref res) = fresh {
        {
            let mut eng = state.remix_engine.lock().unwrap();
            eng.configure_track(
                &res.version_kind,
                res.explicit_tempo_scale,
                None,
                tr.duration,
                res.source_duration,
                res.sync_offset,
                &res.lines,
            );
        }
        *state.current_lyrics.lock().unwrap() = Some(res.clone());
        *state.current_translation.lock().unwrap() = None;
        state.sync_dirty.store(true, Ordering::Release);
        let _ = app.emit("lyrics-updated", res);

        let (en_t, en_r, use_llm, lang, proxy_url, groq_key, groq_model) = {
            let cfg = state.config.lock().unwrap();
            (
                cfg.enable_translation,
                cfg.enable_romanization,
                cfg.enable_llm_translation,
                cfg.translate_lang.clone(),
                cfg.proxy_url.clone(),
                cfg.groq_api_key.clone(),
                cfg.groq_model.clone(),
            )
        };
        if (en_t || en_r) && !res.lines.is_empty() && !res.uncertain {
            let app_t = app.clone();
            let st = Arc::clone(&state);
            let lyr_c = res.clone();
            tokio::spawn(async move {
                if let Some(bundle) = translate_lyrics_contextual(
                    &st.http,
                    &st.cache,
                    &lyr_c.lines,
                    &lyr_c.title,
                    &lyr_c.artist,
                    &lang,
                    &proxy_url,
                    &groq_key,
                    &groq_model,
                    use_llm,
                )
                .await
                {
                    if st.generation_id.load(Ordering::SeqCst) == gen_id {
                        *st.current_translation.lock().unwrap() = Some(bundle.clone());
                        let _ = app_t.emit("translation-updated", &bundle);
                    }
                }
            });
        }
    } else {
        *state.current_lyrics.lock().unwrap() = None;
        *state.current_translation.lock().unwrap() = None;
        state.sync_dirty.store(true, Ordering::Release);
        let _ = app.emit("lyrics-updated", Option::<LyricsResult>::None);
    }
    Ok(fresh)
}

#[tauri::command]
async fn search_lyrics_online(
    state: State<'_, Arc<AppState>>,
    query: String,
) -> Result<Vec<LyricCandidate>, String> {
    let dur = state
        .current_track
        .lock()
        .unwrap()
        .as_ref()
        .map(|t| t.duration)
        .unwrap_or(0.0);
    Ok(state.provider.search_custom(&query, dur).await)
}

#[tauri::command]
async fn apply_manual_lyrics(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    title: String,
    artist: String,
    raw_lrc: String,
) -> Result<LyricsResult, String> {
    let tr = state.current_track.lock().unwrap().clone();
    let dur = tr.as_ref().map(|t| t.duration).unwrap_or(210.0);
    let (lines, has_ts) = parse_lrc(&raw_lrc, dur);
    if lines.is_empty() {
        return Err("Lyrics text is empty".to_string());
    }
    let vid = tr.as_ref().map(|t| t.video_id.clone()).unwrap_or_default();
    let res = LyricsResult {
        title: if title.trim().is_empty() {
            tr.as_ref().map(|t| t.display_title.clone()).unwrap_or_else(|| "Manual".to_string())
        } else {
            title.trim().to_string()
        },
        artist: artist.trim().to_string(),
        source: "Manual / Pinned".to_string(),
        synced: has_ts,
        has_real_timestamps: has_ts,
        uncertain: false,
        pinned: true,
        confidence: 1.0,
        source_duration: dur,
        track_duration: dur,
        sync_offset: 0.0,
        version_kind: "original".to_string(),
        explicit_tempo_scale: None,
        remix_matched_original: false,
        identified_by_opening_lyrics: false,
        identified_by_fingerprint: false,
        caption_anchors: Vec::new(),
        parsed_title: title.trim().to_string(),
        parsed_artists: if artist.trim().is_empty() {
            Vec::new()
        } else {
            vec![artist.trim().to_string()]
        },
        video_id: vid.clone(),
        lines: lines.clone(),
        raw_lrc,
        candidates: vec![LyricCandidate {
            title: title.trim().to_string(),
            artist: artist.trim().to_string(),
            source: "Manual".to_string(),
            source_duration: dur,
            dur_diff: Some(0.0),
            confidence: 1.0,
            synced: has_ts,
            has_real_timestamps: has_ts,
            preview: build_preview(&lines, 3),
            lines,
            raw_lrc: String::new(),
        }],
    };

    if let Ok(val) = serde_json::to_value(&res) {
        state.cache.set_stable(&val, &vid, &res.title, &res.artist, dur, true);
        if let Some(ref cur) = tr {
            let p = parse_track_metadata(&cur.raw_title, &cur.artist, None);
            state.cache.set_stable(&val, &vid, &p.title, &p.artist_display(), dur, true);
        }
    }
    state.remix_engine.lock().unwrap().configure_track(
        "original",
        None,
        None,
        dur,
        dur,
        0.0,
        &res.lines,
    );
    let _ = state.generation_id.fetch_add(1, Ordering::SeqCst);
    *state.current_lyrics.lock().unwrap() = Some(res.clone());
    *state.current_translation.lock().unwrap() = None;
    state.sync_dirty.store(true, Ordering::Release);
    let _ = app.emit("lyrics-updated", &res);
    Ok(res)
}

#[tauri::command]
async fn apply_candidate_direct(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    candidate: LyricCandidate,
) -> Result<LyricsResult, String> {
    let tr = state.current_track.lock().unwrap().clone();
    let dur = tr
        .as_ref()
        .map(|t| t.duration)
        .filter(|d| *d > 1.0)
        .unwrap_or(candidate.source_duration);
    let vid = tr.as_ref().map(|t| t.video_id.clone()).unwrap_or_default();
    let mut kept_cands = state
        .current_lyrics
        .lock()
        .unwrap()
        .as_ref()
        .map(|l| l.candidates.clone())
        .unwrap_or_default();
    kept_cands.retain(|c| !(c.title == candidate.title && c.artist == candidate.artist && c.source == candidate.source));
    kept_cands.insert(0, candidate.clone());
    kept_cands.truncate(8);

    let res = LyricsResult {
        title: candidate.title.clone(),
        artist: candidate.artist.clone(),
        source: candidate.source.clone(),
        synced: candidate.synced,
        has_real_timestamps: candidate.has_real_timestamps,
        uncertain: false,
        pinned: true,
        confidence: 1.0,
        source_duration: candidate.source_duration,
        track_duration: dur,
        sync_offset: 0.0,
        version_kind: "original".to_string(),
        explicit_tempo_scale: None,
        remix_matched_original: false,
        identified_by_opening_lyrics: false,
        identified_by_fingerprint: false,
        caption_anchors: Vec::new(),
        parsed_title: candidate.title.clone(),
        parsed_artists: vec![candidate.artist.clone()],
        video_id: vid.clone(),
        lines: candidate.lines.clone(),
        raw_lrc: candidate.raw_lrc.clone(),
        candidates: kept_cands,
    };
    let mut cache_copy = res.clone();
    cache_copy.candidates.clear();
    if let Ok(val) = serde_json::to_value(&cache_copy) {
        state.cache.set_stable(&val, &vid, &res.title, &res.artist, dur, true);
        if let Some(ref cur) = tr {
            let p = parse_track_metadata(&cur.raw_title, &cur.artist, None);
            state.cache.set_stable(&val, &vid, &p.title, &p.artist_display(), dur, true);
        }
    }
    state.remix_engine.lock().unwrap().configure_track(
        "original",
        None,
        None,
        dur,
        res.source_duration,
        0.0,
        &res.lines,
    );
    let gen_id = state.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
    *state.current_lyrics.lock().unwrap() = Some(res.clone());
    *state.current_translation.lock().unwrap() = None;
    state.sync_dirty.store(true, Ordering::Release);
    let _ = app.emit("lyrics-updated", &res);

    let (en_t, en_r, use_llm, lang, proxy_url, groq_key, groq_model) = {
        let cfg = state.config.lock().unwrap();
        (
            cfg.enable_translation,
            cfg.enable_romanization,
            cfg.enable_llm_translation,
            cfg.translate_lang.clone(),
            cfg.proxy_url.clone(),
            cfg.groq_api_key.clone(),
            cfg.groq_model.clone(),
        )
    };
    if (en_t || en_r) && !res.lines.is_empty() {
        let app_t = app.clone();
        let st = Arc::clone(&state);
        let lyr_c = res.clone();
        tokio::spawn(async move {
            if let Some(bundle) = translate_lyrics_contextual(
                &st.http,
                &st.cache,
                &lyr_c.lines,
                &lyr_c.title,
                &lyr_c.artist,
                &lang,
                &proxy_url,
                &groq_key,
                &groq_model,
                use_llm,
            )
            .await
            {
                if st.generation_id.load(Ordering::SeqCst) == gen_id {
                    *st.current_translation.lock().unwrap() = Some(bundle.clone());
                    let _ = app_t.emit("translation-updated", &bundle);
                }
            }
        });
    }
    Ok(res)
}

#[tauri::command]
async fn reidentify_from_audio(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> Result<String, String> {
    let gen_id = state.generation_id.load(Ordering::SeqCst);
    let (dur, vid) = state
        .current_track
        .lock()
        .unwrap()
        .as_ref()
        .map(|t| (t.duration, t.video_id.clone()))
        .unwrap_or((0.0, String::new()));
    let vkind = state.remix_engine.lock().unwrap().version_kind().to_string();
    let _ = run_audio_intelligence_pass(app, Arc::clone(&state), gen_id, dur, vid, vkind, true, Vec::new()).await;
    Ok("ok".to_string())
}

#[tauri::command]
async fn ensure_mirror_video(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
) -> Result<(), String> {
    if state.internal_player.lock().unwrap().active {
        return Ok(());
    }
    let Some(tr) = state.current_track.lock().unwrap().clone() else {
        return Ok(());
    };
    let gen_id = state.generation_id.load(Ordering::SeqCst);
    let parsed = parse_track_metadata(&tr.raw_title, &tr.artist, None);
    spawn_mirror_video_resolver(
        app,
        Arc::clone(&state),
        gen_id,
        parsed.title.clone(),
        parsed.primary_artist().to_string(),
        tr.video_id,
    );
    Ok(())
}

#[tauri::command]
fn get_audio_and_battery(state: State<'_, Arc<AppState>>) -> (AudioStateSnapshot, Vec<BtBatteryInfo>) {
    let app_id = state.last_music_app_id.lock().unwrap().clone();
    let audio = win_native::get_audio_state(&app_id);
    *state.current_device_id.lock().unwrap() = audio.default_device_id.clone();
    let bat = win_native::query_bluetooth_batteries();
    (audio, bat)
}

#[tauri::command]
fn set_music_volume(state: State<'_, Arc<AppState>>, percent: u32) -> Result<String, String> {
    let app_id = state.last_music_app_id.lock().unwrap().clone();
    win_native::set_music_volume(&app_id, percent)
}

#[tauri::command]
fn set_music_mute(state: State<'_, Arc<AppState>>, muted: bool) -> Result<String, String> {
    let app_id = state.last_music_app_id.lock().unwrap().clone();
    win_native::set_music_mute(&app_id, muted)
}

#[tauri::command]
fn set_master_volume(percent: u32) -> Result<(), String> {
    win_native::set_master_volume(percent)
}

#[tauri::command]
fn set_master_mute(muted: bool) -> Result<(), String> {
    win_native::set_master_mute(muted)
}

#[tauri::command]
fn set_default_audio_device(state: State<'_, Arc<AppState>>, device_id: String) -> Result<(), String> {
    win_native::set_default_audio_device(&device_id)?;
    *state.current_device_id.lock().unwrap() = device_id;
    Ok(())
}

#[tauri::command]
async fn playlist_import(
    state: State<'_, Arc<AppState>>,
    url: String,
) -> Result<PlaylistStore, String> {
    let entry: PlaylistEntry = import_youtube_playlist(&state.base_dir, &url).await?;
    let mut store = state.playlists.lock().unwrap();
    if let Some(existing) = store.playlists.iter_mut().find(|p| p.id == entry.id) {
        *existing = entry.clone();
    } else {
        store.playlists.insert(0, entry.clone());
    }
    store.active_playlist_id = Some(entry.id);
    store.active_index = 0;
    save_playlists(&state.base_dir, &store)?;
    Ok(store.clone())
}

#[tauri::command]
fn playlist_delete(state: State<'_, Arc<AppState>>, playlist_id: String) -> Result<PlaylistStore, String> {
    let mut store = state.playlists.lock().unwrap();
    store.playlists.retain(|p| p.id != playlist_id);
    if store.active_playlist_id.as_deref() == Some(&playlist_id) {
        store.active_playlist_id = store.playlists.first().map(|p| p.id.clone());
        store.active_index = 0;
    }
    save_playlists(&state.base_dir, &store)?;
    Ok(store.clone())
}

#[tauri::command]
async fn playlist_select_track(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    playlist_id: String,
    track_index: usize,
) -> Result<ResolvedVideo, String> {
    let track = {
        let mut store = state.playlists.lock().unwrap();
        let pl = store
            .playlists
            .iter()
            .find(|p| p.id == playlist_id)
            .ok_or_else(|| "Playlist not found".to_string())?;
        let tr = pl
            .tracks
            .get(track_index)
            .cloned()
            .ok_or_else(|| "Track index out of range".to_string())?;
        store.active_playlist_id = Some(playlist_id.clone());
        store.active_index = track_index;
        let _ = save_playlists(&state.base_dir, &store);
        tr
    };

    let resolved = resolve_youtube_video(&state.base_dir, &track.video_id, false).await?;
    activate_internal_resolved_video(app, Arc::clone(&state), &resolved, Some(playlist_id), track_index).await;
    Ok(resolved)
}

#[tauri::command]
async fn resolve_video_query(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    query_or_url: String,
) -> Result<ResolvedVideo, String> {
    let resolved = resolve_youtube_video(&state.base_dir, &query_or_url, false).await?;
    activate_internal_resolved_video(app, Arc::clone(&state), &resolved, None, 0).await;
    Ok(resolved)
}

async fn activate_internal_resolved_video(
    app: AppHandle,
    state: Arc<AppState>,
    resolved: &ResolvedVideo,
    playlist_id: Option<String>,
    playlist_index: usize,
) {
    let gen_id = state.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
    {
        let mut ip = state.internal_player.lock().unwrap();
        ip.active = true;
        ip.playing = true;
        ip.position = 0.0;
        ip.duration = resolved.duration;
        ip.video_id = resolved.video_id.clone();
        ip.title = resolved.title.clone();
        ip.artist = resolved.artist.clone();
        ip.thumbnail = resolved.thumbnail.clone();
        ip.playlist_id = playlist_id;
        ip.playlist_index = playlist_index;
    }
    state.pcm_ring.lock().unwrap().clear();
    state.dsp.lock().unwrap().reset();

    let display = format_clean_display_title(&resolved.title, &resolved.artist, Some(&resolved.ytdlp_meta));
    let parsed = parse_track_metadata(&resolved.title, &resolved.artist, Some(&resolved.ytdlp_meta));
    let track_key = build_stable_cache_key(
        &resolved.video_id,
        &parsed.title,
        parsed.primary_artist(),
        resolved.duration,
    );
    let track_offset_ms = {
        let cfg = state.config.lock().unwrap();
        (cfg.track_offsets.get(&track_key).copied().unwrap_or(0.0) * 1000.0).round() as i32
    };
    let payload = TrackChangedPayload {
        display_title: display,
        raw_title: resolved.title.clone(),
        artist: resolved.artist.clone(),
        video_id: resolved.video_id.clone(),
        duration: resolved.duration,
        thumbnail: Some(resolved.thumbnail.clone()),
        is_internal: true,
        track_key,
        track_offset_ms,
    };
    *state.current_track.lock().unwrap() = Some(payload.clone());
    let _ = app.emit("track-changed", &payload);

    let title = resolved.title.clone();
    let artist = resolved.artist.clone();
    let duration = resolved.duration;
    let vid = resolved.video_id.clone();
    let meta = resolved.ytdlp_meta.clone();
    tokio::spawn(async move {
        run_track_lyric_pipeline(app, state, gen_id, title, artist, duration, vid, Some(meta)).await;
    });
}

#[tauri::command]
async fn check_update_now(state: State<'_, Arc<AppState>>) -> Result<UpdateCheckOutcome, String> {
    let mut cfg = state.config.lock().unwrap().clone();
    let outcome = check_for_updates(&state.http, &mut cfg).await;
    {
        let mut guard = state.config.lock().unwrap();
        guard.updater_etag = cfg.updater_etag;
        guard.updater_cached_release = cfg.updater_cached_release;
        let _ = save_config(&state.base_dir, &guard);
    }
    Ok(outcome)
}

#[tauri::command]
async fn install_update(
    app: AppHandle,
    state: State<'_, Arc<AppState>>,
    release: ReleaseInfo,
    restart_now: bool,
) -> Result<String, String> {
    let app_p = app.clone();
    let staged = download_and_stage_update(
        &state.http,
        &state.base_dir,
        &release,
        restart_now,
        move |prog| {
            let _ = app_p.emit("update-progress", &prog);
        },
    )
    .await?;
    if restart_now {
        // Let the UI briefly display 100% completion smoothly before swapping & restarting
        tokio::time::sleep(std::time::Duration::from_millis(280)).await;
        if let Ok(exe) = std::env::current_exe() {
            let _ = std::process::Command::new(exe).spawn();
        }
        app.exit(0);
        Ok("restarting".to_string())
    } else {
        *state.pending_update_path.lock().unwrap() = Some(staged);
        Ok("staged_for_exit".to_string())
    }
}

// ============================================================================
// Main Entrypoint & Background Orchestration
// ============================================================================

fn main() {
    let base_dir = resolve_base_dir();
    cleanup_old_binaries(&base_dir);

    // Log any unexpected panic cleanly to crash.log instead of silently terminating
    {
        let log_path = base_dir.join("crash.log");
        std::panic::set_hook(Box::new(move |info| {
            let ts = chrono::Local::now().format("%Y-%m-%d %H:%M:%S");
            let msg = format!("[{ts}] PANIC: {info}\n");
            let _ = std::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&log_path)
                .and_then(|mut f| std::io::Write::write_all(&mut f, msg.as_bytes()));
        }));
    }

    let cfg = load_config(&base_dir);
    let playlists = load_playlists(&base_dir);
    let cache = LyricsCache::new(base_dir.join("cache"));
    let provider = Arc::new(LyricsProvider::new(cache.clone()));
    let http = reqwest::Client::builder()
        .user_agent(format!("LyricOverlay/{APP_VERSION}"))
        .timeout(std::time::Duration::from_secs(12))
        .build()
        .unwrap_or_else(|_| reqwest::Client::new());

    let (media_snap_tx, mut media_snap_rx) = mpsc::unbounded_channel::<MediaSessionSnapshot>();
    let (media_cmd_tx, media_cmd_rx) = mpsc::unbounded_channel::<MediaCommand>();
    let (hotkey_tx, mut hotkey_rx) = mpsc::unbounded_channel::<HotkeyAction>();

    let state = Arc::new(AppState {
        base_dir: base_dir.clone(),
        http,
        cache,
        provider,
        config: Arc::new(Mutex::new(cfg.clone())),
        playlists: Arc::new(Mutex::new(playlists)),
        media_snap: Arc::new(Mutex::new(MediaSessionSnapshot::default())),
        internal_player: Arc::new(Mutex::new(InternalPlayerState::default())),
        clock: Arc::new(Mutex::new(PlaybackClock::new())),
        remix_engine: Arc::new(Mutex::new(RemixSyncEngine::new())),
        dsp: Arc::new(Mutex::new(AudioDspAnalyzer::new())),
        pcm_ring: Arc::new(Mutex::new(PcmRingBuffer::new())),
        shared_media_pos: Arc::new(Mutex::new(0.0)),
        current_lyrics: Arc::new(Mutex::new(None)),
        current_translation: Arc::new(Mutex::new(None)),
        current_track: Arc::new(Mutex::new(None)),
        current_device_id: Arc::new(Mutex::new("default".to_string())),
        last_music_app_id: Arc::new(Mutex::new(String::new())),
        generation_id: Arc::new(AtomicU64::new(0)),
        wasapi_active: Arc::new(AtomicBool::new(false)),
        hotkeys_enabled: Arc::new(AtomicBool::new(cfg.enable_global_hotkeys)),
        ghost_mode: Arc::new(AtomicBool::new(false)),
        debug_hud: Arc::new(AtomicBool::new(false)),
        window_visible: Arc::new(AtomicBool::new(true)),
        window_minimized: Arc::new(AtomicBool::new(false)),
        window_maximized: Arc::new(AtomicBool::new(false)),
        hidden_by_fullscreen: Arc::new(AtomicBool::new(false)),
        saved_normal_rect: Arc::new(Mutex::new(None)),
        pending_update_path: Arc::new(Mutex::new(None)),
        mandatory_update: Arc::new(Mutex::new(None)),
        update_required: Arc::new(AtomicBool::new(false)),
        sync_dirty: Arc::new(AtomicBool::new(false)),
        media_cmd_tx,
    });

    // Spawn native Windows background threads
    #[cfg(windows)]
    {
        media_gsmtc::spawn_gsmtc_listener(media_snap_tx, media_cmd_rx);
        audio_dsp::spawn_wasapi_loopback(
            Arc::clone(&state.wasapi_active),
            Arc::clone(&state.shared_media_pos),
            Arc::clone(&state.dsp),
            Arc::clone(&state.pcm_ring),
        );
        win_native::spawn_global_hotkeys(Arc::clone(&state.hotkeys_enabled), hotkey_tx);
    }

    let state_for_setup = Arc::clone(&state);

    tauri::Builder::default()
        .manage(state)
        .on_window_event(|window, event| {
            if window.label() != "main" {
                return;
            }
            match event {
                tauri::WindowEvent::Resized(size) => {
                    let st = window.state::<Arc<AppState>>();
                    if size.width == 0 || size.height == 0 {
                        st.window_minimized.store(true, Ordering::Relaxed);
                        return;
                    }
                    if let Some(win) = window.app_handle().get_webview_window("main") {
                        if win.is_minimized().unwrap_or(false) {
                            st.window_minimized.store(true, Ordering::Relaxed);
                            return;
                        }
                        // Immediately wake sync loop when unminimized, restored, or resized!
                        st.window_minimized.store(false, Ordering::Relaxed);
                        st.window_visible.store(true, Ordering::Relaxed);
                        st.hidden_by_fullscreen.store(false, Ordering::Relaxed);
                        st.sync_dirty.store(true, Ordering::Release);
                        sync_maximized_window_state(&win, &st, None);
                    }
                }
                tauri::WindowEvent::Focused(true) => {
                    let st = window.state::<Arc<AppState>>();
                    st.window_minimized.store(false, Ordering::Relaxed);
                    st.window_visible.store(true, Ordering::Relaxed);
                    st.hidden_by_fullscreen.store(false, Ordering::Relaxed);
                    st.sync_dirty.store(true, Ordering::Release);
                }
                _ => {}
            }
        })
        .invoke_handler(tauri::generate_handler![
            get_bootstrap_state,
            update_config,
            apply_preset,
            set_dock_mode,
            set_ghost_mode,
            window_minimize,
            window_toggle_maximize,
            window_hide_to_tray,
            window_close_app,
            window_save_geometry,
            media_control,
            adjust_track_offset,
            set_device_offset,
            set_manual_tempo,
            set_debug_hud,
            report_internal_player,
            select_lyric_candidate,
            refresh_lyric_candidates,
            unpin_and_refetch_lyrics,
            search_lyrics_online,
            apply_manual_lyrics,
            apply_candidate_direct,
            reidentify_from_audio,
            ensure_mirror_video,
            get_audio_and_battery,
            set_music_volume,
            set_music_mute,
            set_master_volume,
            set_master_mute,
            set_default_audio_device,
            playlist_import,
            playlist_delete,
            playlist_select_track,
            resolve_video_query,
            check_update_now,
            install_update,
        ])
        .setup(move |app| {
            let handle = app.handle().clone();
            let win = app.get_webview_window("main").expect("main window");

            // Restore saved window geometry & Acrylic frosted backdrop
            {
                let cfg_snap = state_for_setup.config.lock().unwrap().clone();
                if cfg_snap.dock_mode != "off" {
                    apply_dock_geometry(&win, &state_for_setup, &cfg_snap.dock_mode);
                } else {
                    let _ = win.set_size(PhysicalSize::new(
                        cfg_snap.win_w.max(380),
                        cfg_snap.win_h.max(160),
                    ));
                    let _ = win.set_position(PhysicalPosition::new(cfg_snap.win_x, cfg_snap.win_y));
                }
                apply_acrylic_to_window(&win, &cfg_snap);
            }

            // Build System Tray with 8-language menu
            let init_lang = state_for_setup.config.lock().unwrap().app_lang.clone();
            let menu = build_tray_menu(&handle, &init_lang)?;
            let tray_state = Arc::clone(&state_for_setup);
            let mut tray_builder = TrayIconBuilder::with_id("main-tray")
                .menu(&menu)
                .tooltip(format!("{APP_NAME} {APP_VERSION}"))
                .show_menu_on_left_click(false)
                .on_tray_icon_event(move |tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        if let Some(w) = tray.app_handle().get_webview_window("main") {
                            let vis = w.is_visible().unwrap_or(true);
                            if vis && !w.is_minimized().unwrap_or(false) {
                                tray_state.window_visible.store(false, Ordering::Relaxed);
                                let _ = w.hide();
                            } else {
                                tray_state.window_visible.store(true, Ordering::Relaxed);
                                tray_state.window_minimized.store(false, Ordering::Relaxed);
                                let _ = w.unminimize();
                                let _ = w.show();
                                let _ = w.set_focus();
                            }
                        }
                    }
                });
            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let tray_menu_state = Arc::clone(&state_for_setup);
            tray_builder
                .on_menu_event(move |app, event| {
                    let Some(w) = app.get_webview_window("main") else { return };
                    match event.id().as_ref() {
                        "tray_show" => {
                            let vis = w.is_visible().unwrap_or(true);
                            if vis && !w.is_minimized().unwrap_or(false) {
                                tray_menu_state.window_visible.store(false, Ordering::Relaxed);
                                let _ = w.hide();
                            } else {
                                tray_menu_state.window_visible.store(true, Ordering::Relaxed);
                                tray_menu_state.window_minimized.store(false, Ordering::Relaxed);
                                let _ = w.unminimize();
                                let _ = w.show();
                                let _ = w.set_focus();
                            }
                        }
                        "tray_ghost" => {
                            let next = !tray_menu_state.ghost_mode.load(Ordering::Relaxed);
                            tray_menu_state.ghost_mode.store(next, Ordering::Relaxed);
                            #[cfg(windows)]
                            if let Ok(hwnd) = w.hwnd() {
                                win_native::set_click_through(hwnd.0 as isize, next);
                            }
                            let _ = app.emit("ghost-changed", next);
                        }
                        "tray_dock_off" => {
                            apply_dock_geometry(&w, &tray_menu_state, "off");
                            let cfg = tray_menu_state.config.lock().unwrap().clone();
                            let _ = app.emit("config-updated", &cfg);
                        }
                        "tray_dock_top" => {
                            apply_dock_geometry(&w, &tray_menu_state, "top");
                            let cfg = tray_menu_state.config.lock().unwrap().clone();
                            let _ = app.emit("config-updated", &cfg);
                        }
                        "tray_dock_bottom" => {
                            apply_dock_geometry(&w, &tray_menu_state, "bottom");
                            let cfg = tray_menu_state.config.lock().unwrap().clone();
                            let _ = app.emit("config-updated", &cfg);
                        }
                        "tray_search" => {
                            let _ = w.show();
                            let _ = app.emit("open-modal", "search");
                        }
                        "tray_playlist" => {
                            let _ = w.show();
                            let _ = app.emit("open-modal", "playlist");
                        }
                        "tray_settings" => {
                            let _ = w.show();
                            let _ = app.emit("open-modal", "settings");
                        }
                        "tray_update" => {
                            let _ = w.show();
                            let _ = app.emit("trigger-update-check", ());
                        }
                        "tray_exit" => {
                            if let Some(staged) =
                                tray_menu_state.pending_update_path.lock().unwrap().take()
                            {
                                let _ = updater::apply_staged_update(&staged);
                            }
                            app.exit(0);
                        }
                        _ => {}
                    }
                })
                .build(app)?;

            // 1) GSMTC Snapshot Consumer + 380ms Track-Change Debouncer + Settled-Duration Retry + Generation ID
            {
                let st = Arc::clone(&state_for_setup);
                let app_h = handle.clone();
                tauri::async_runtime::spawn(async move {
                    let mut last_raw_key = String::new();
                    let last_fetched_dur: Arc<Mutex<(String, f64)>> =
                        Arc::new(Mutex::new((String::new(), 0.0)));
                    let mut retried_dur_for_key = false;
                    let mut debounce_task: Option<tauri::async_runtime::JoinHandle<()>> = None;

                    while let Some(snap) = media_snap_rx.recv().await {
                        *st.media_snap.lock().unwrap() = snap.clone();
                        if !snap.app_id.trim().is_empty() {
                            *st.last_music_app_id.lock().unwrap() = snap.app_id.clone();
                        }

                        // If internal video/playlist player is actively playing, ignore external GSMTC
                        if st.internal_player.lock().unwrap().active {
                            continue;
                        }

                        if !snap.active || snap.title.trim().is_empty() {
                            st.clock.lock().unwrap().reset(0.0, false, Instant::now());
                            continue;
                        }

                        if is_browser_junk_title(&snap.title, &snap.artist, &snap.app_id)
                            || is_youtube_ad_or_non_music(&snap.title, &snap.artist, snap.duration)
                        {
                            continue;
                        }

                        // Sync monotonic clock with exact LastUpdatedTime compensation
                        let now_utc_ms = chrono::Utc::now().timestamp_millis();
                        st.clock.lock().unwrap().sync_from_gsmtc(
                            snap.raw_position,
                            snap.last_updated_utc_ms,
                            now_utc_ms,
                            snap.playback_rate,
                            snap.is_playing,
                            snap.duration,
                            Instant::now(),
                        );

                        // Detect genuine track change (title + artist)
                        let raw_key = format!(
                            "{}|{}",
                            snap.title.trim().to_lowercase(),
                            snap.artist.trim().to_lowercase()
                        );
                        if raw_key != last_raw_key {
                            last_raw_key = raw_key.clone();
                            retried_dur_for_key = false;
                            if let Some(prev) = debounce_task.take() {
                                prev.abort();
                            }

                            // Immediately bump generation ID so stale async responses are discarded!
                            let gen_id = st.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
                            let st_d = Arc::clone(&st);
                            let app_d = app_h.clone();
                            let snap_d = snap.clone();
                            let dur_tracker = Arc::clone(&last_fetched_dur);
                            let rk_d = raw_key.clone();

                            debounce_task = Some(tauri::async_runtime::spawn(async move {
                                // 380ms debounce waiting for YouTube title + duration to settle
                                tokio::time::sleep(std::time::Duration::from_millis(380)).await;
                                if st_d.generation_id.load(Ordering::SeqCst) != gen_id {
                                    return;
                                }
                                // Chrome YouTube occasionally needs ~300-450ms more before EndTime populates (>1s)
                                for _ in 0..3 {
                                    let d_now = st_d.media_snap.lock().unwrap().duration;
                                    if d_now > 1.0 {
                                        break;
                                    }
                                    tokio::time::sleep(std::time::Duration::from_millis(150)).await;
                                    if st_d.generation_id.load(Ordering::SeqCst) != gen_id {
                                        return;
                                    }
                                }
                                let latest_snap = st_d.media_snap.lock().unwrap().clone();
                                let eff_dur = if latest_snap.duration > 1.0 {
                                    latest_snap.duration
                                } else {
                                    snap_d.duration
                                };
                                *dur_tracker.lock().unwrap() = (rk_d, eff_dur);

                                st_d.pcm_ring.lock().unwrap().clear();
                                st_d.dsp.lock().unwrap().reset();

                                let parsed = parse_track_metadata(&snap_d.title, &snap_d.artist, None);
                                let display = format_clean_display_title(&snap_d.title, &snap_d.artist, None);
                                let track_key = build_stable_cache_key(
                                    "",
                                    &parsed.title,
                                    parsed.primary_artist(),
                                    eff_dur,
                                );
                                let track_offset_ms = {
                                    let cfg = st_d.config.lock().unwrap();
                                    (cfg.track_offsets.get(&track_key).copied().unwrap_or(0.0) * 1000.0)
                                        .round() as i32
                                };

                                let payload = TrackChangedPayload {
                                    display_title: display,
                                    raw_title: snap_d.title.clone(),
                                    artist: parsed.artist_display(),
                                    video_id: String::new(),
                                    duration: eff_dur,
                                    thumbnail: latest_snap.thumbnail_data_url.or(snap_d.thumbnail_data_url),
                                    is_internal: false,
                                    track_key,
                                    track_offset_ms,
                                };
                                *st_d.current_track.lock().unwrap() = Some(payload.clone());
                                let _ = app_d.emit("track-changed", &payload);

                                // Immediately refresh per-app music volume chip for the newly detected media app
                                {
                                    let st_a = Arc::clone(&st_d);
                                    let app_a = app_d.clone();
                                    let aid = st_a.last_music_app_id.lock().unwrap().clone();
                                    tokio::spawn(async move {
                                        if let Ok((audio, batteries)) = tokio::task::spawn_blocking(move || {
                                            (win_native::get_audio_state(&aid), win_native::query_bluetooth_batteries())
                                        })
                                        .await
                                        {
                                            let _ = app_a.emit("audio-battery-updated", (&audio, &batteries));
                                        }
                                    });
                                }

                                run_track_lyric_pipeline(
                                    app_d,
                                    st_d,
                                    gen_id,
                                    snap_d.title,
                                    snap_d.artist,
                                    eff_dur,
                                    String::new(),
                                    None,
                                )
                                .await;
                            }));
                        } else if !retried_dur_for_key && snap.duration > 30.0 {
                            // If Chrome initially emitted 0.0s or stale previous-video duration and lyrics
                            // missed / were uncertain, automatically retry once the real duration settles!
                            let (tracked_k, fetched_d) = last_fetched_dur.lock().unwrap().clone();
                            if tracked_k == raw_key && (snap.duration - fetched_d).abs() >= 12.0 {
                                let needs_retry = {
                                    let lg = st.current_lyrics.lock().unwrap();
                                    lg.as_ref()
                                        .map(|l| l.uncertain || l.lines.is_empty() || !l.has_real_timestamps)
                                        .unwrap_or(true)
                                };
                                if needs_retry {
                                    retried_dur_for_key = true;
                                    *last_fetched_dur.lock().unwrap() = (raw_key.clone(), snap.duration);
                                    if let Some(ref mut cur) = *st.current_track.lock().unwrap() {
                                        cur.duration = snap.duration;
                                    }
                                    let gen_id = st.generation_id.fetch_add(1, Ordering::SeqCst) + 1;
                                    let st_r = Arc::clone(&st);
                                    let app_r = app_h.clone();
                                    let t_r = snap.title.clone();
                                    let a_r = snap.artist.clone();
                                    let d_r = snap.duration;
                                    tokio::spawn(async move {
                                        run_track_lyric_pipeline(
                                            app_r,
                                            st_r,
                                            gen_id,
                                            t_r,
                                            a_r,
                                            d_r,
                                            String::new(),
                                            None,
                                        )
                                        .await;
                                    });
                                }
                            }
                        }
                    }
                });
            }

            // 2) Global Hotkeys Consumer
            {
                let st = Arc::clone(&state_for_setup);
                let app_h = handle.clone();
                tauri::async_runtime::spawn(async move {
                    while let Some(action) = hotkey_rx.recv().await {
                        match action {
                            HotkeyAction::OffsetMinus50
                            | HotkeyAction::OffsetPlus50
                            | HotkeyAction::OffsetReset => {
                                let (delta, reset) = match action {
                                    HotkeyAction::OffsetMinus50 => (-50, false),
                                    HotkeyAction::OffsetPlus50 => (50, false),
                                    _ => (0, true),
                                };
                                let tk = st
                                    .current_track
                                    .lock()
                                    .unwrap()
                                    .as_ref()
                                    .map(|t| t.track_key.clone())
                                    .unwrap_or_default();
                                let mut cfg = st.config.lock().unwrap();
                                let next = if !tk.is_empty() {
                                    let cur = cfg.track_offsets.get(&tk).copied().unwrap_or(0.0);
                                    let n = if reset {
                                        0.0
                                    } else {
                                        (cur + delta as f64 / 1000.0).clamp(-15.0, 15.0)
                                    };
                                    if n.abs() < 0.001 {
                                        cfg.track_offsets.remove(&tk);
                                    } else {
                                        cfg.track_offsets.insert(tk, n);
                                    }
                                    n
                                } else {
                                    let n = if reset {
                                        0.0
                                    } else {
                                        (cfg.sync_offset + delta as f64 / 1000.0).clamp(-15.0, 15.0)
                                    };
                                    cfg.sync_offset = n;
                                    n
                                };
                                let _ = save_config(&st.base_dir, &cfg);
                                let _ = app_h.emit("offset-toast", (next * 1000.0).round() as i32);
                            }
                            HotkeyAction::ToggleGhostMode => {
                                let next = !st.ghost_mode.load(Ordering::Relaxed);
                                st.ghost_mode.store(next, Ordering::Relaxed);
                                if let Some(w) = app_h.get_webview_window("main") {
                                    #[cfg(windows)]
                                    if let Ok(hwnd) = w.hwnd() {
                                        win_native::set_click_through(hwnd.0 as isize, next);
                                    }
                                }
                                let _ = app_h.emit("ghost-changed", next);
                            }
                        }
                    }
                });
            }

            // 3) 60fps Sync & Lyric Engine Loop (Automatically throttles to 2Hz & pauses WASAPI when idle!)
            {
                let st = Arc::clone(&state_for_setup);
                let app_h = handle.clone();
                tauri::async_runtime::spawn(async move {
                    let mut last_emitted_paused = false;
                    loop {
                        // Halt playback/sync immediately when a mandatory update is enforced
                        if st.update_required.load(Ordering::Relaxed) {
                            st.wasapi_active.store(false, Ordering::Relaxed);
                            tokio::time::sleep(std::time::Duration::from_millis(500)).await;
                            continue;
                        }
                        // Self-heal minimized flag directly against live Win32 state so lyrics NEVER stay frozen after restore!
                        if st.window_minimized.load(Ordering::Relaxed) {
                            if let Some(w) = app_h.get_webview_window("main") {
                                if !w.is_minimized().unwrap_or(true) && w.is_visible().unwrap_or(false) {
                                    st.window_minimized.store(false, Ordering::Relaxed);
                                    st.sync_dirty.store(true, Ordering::Release);
                                }
                            }
                        }
                        let visible = st.window_visible.load(Ordering::Relaxed)
                            && !st.window_minimized.load(Ordering::Relaxed)
                            && !st.hidden_by_fullscreen.load(Ordering::Relaxed);

                        let (is_playing, raw_pos, duration, playback_rate) = {
                            let ip = st.internal_player.lock().unwrap();
                            if ip.active {
                                (ip.playing, ip.position, ip.duration, 1.0)
                            } else {
                                let snap = st.media_snap.lock().unwrap();
                                let pos = st.clock.lock().unwrap().current_position(Instant::now());
                                (snap.active && snap.is_playing, pos, snap.duration, snap.playback_rate)
                            }
                        };

                        *st.shared_media_pos.lock().unwrap() = raw_pos;

                        let (
                            lookahead_ms,
                            global_off_sec,
                            track_off_sec,
                            dev_off_ms,
                            want_wasapi,
                            enable_beat_hold,
                        ) = {
                            let cfg = st.config.lock().unwrap();
                            let dev_id = st.current_device_id.lock().unwrap().clone();
                            let tk = st
                                .current_track
                                .lock()
                                .unwrap()
                                .as_ref()
                                .map(|t| t.track_key.clone())
                                .unwrap_or_default();
                            let t_off = cfg.track_offsets.get(&tk).copied().unwrap_or(0.0);
                            let d_off = resolve_device_offset_ms(&cfg, &dev_id);
                            let need_audio = cfg.enable_audio_beat_sync
                                || cfg.enable_audio_fingerprint
                                || cfg.enable_whisper_align;
                            (
                                cfg.lyric_lookahead_ms,
                                cfg.sync_offset,
                                t_off,
                                d_off,
                                need_audio,
                                cfg.enable_audio_beat_sync,
                            )
                        };

                        // Drive WASAPI Loopback active flag (0% CPU when paused or minimized!)
                        st.wasapi_active
                            .store(is_playing && visible && want_wasapi, Ordering::Relaxed);

                        if !visible {
                            tokio::time::sleep(std::time::Duration::from_millis(120)).await;
                            continue;
                        }

                        let dirty = st.sync_dirty.swap(false, Ordering::AcqRel);
                        if !is_playing && last_emitted_paused && !dirty {
                            tokio::time::sleep(std::time::Duration::from_millis(350)).await;
                            continue;
                        }
                        last_emitted_paused = !is_playing;

                        let lookahead_sec = (lookahead_ms as f64) / 1000.0;
                        let total_offset_sec = global_off_sec
                            + track_off_sec
                            + lookahead_sec
                            + (dev_off_ms as f64) / 1000.0;
                        let adjusted_media_pos = (raw_pos + total_offset_sec).max(0.0);

                        let dsp_snap: AudioDspSnapshot = st.dsp.lock().unwrap().snapshot();
                        let mapped = st.remix_engine.lock().unwrap().map_position(
                            adjusted_media_pos,
                            &dsp_snap,
                            enable_beat_hold,
                        );
                        // Separate line-entry lookahead from exact vocal sweep time:
                        // Line glides into focus ~lookahead_ms early so your eyes catch it, while
                        // the Karaoke left-to-right sweep begins right on the exact sung beat!
                        let karaoke_lrc_time = (mapped.lrc_time - lookahead_sec * mapped.tempo_scale).max(0.0);

                        let (line_idx, line_start_sec, line_progress, line_span_sec, word_idx) = {
                            let lyr_guard = st.current_lyrics.lock().unwrap();
                            if let Some(lyr) = lyr_guard.as_ref() {
                                let idx = find_lyric_line_index(&lyr.lines, mapped.lrc_time);
                                if idx >= 0 {
                                    let ui = idx as usize;
                                    let start_t = lyr.lines[ui].time;
                                    let end_t = lyr
                                        .lines
                                        .get(ui + 1)
                                        .map(|n| n.time)
                                        .unwrap_or_else(|| (start_t + 4.5).max(duration));
                                    let span = (end_t - start_t).max(0.25);
                                    let prog = ((karaoke_lrc_time - start_t) / span).clamp(0.0, 1.0);
                                    let widx = lyr.lines[ui]
                                        .words
                                        .as_ref()
                                        .map(|ws| {
                                            let wi = ws.partition_point(|w| w.time <= karaoke_lrc_time);
                                            if wi == 0 { -1 } else { (wi - 1) as i32 }
                                        })
                                        .unwrap_or(-1);
                                    (idx, start_t, prog, span, widx)
                                } else {
                                    (-1, 0.0, 0.0, 3.0, -1)
                                }
                            } else {
                                (-1, 0.0, 0.0, 3.0, -1)
                            }
                        };

                        let debug = if st.debug_hud.load(Ordering::Relaxed) {
                            Some(st.clock.lock().unwrap().debug_info(
                                Instant::now(),
                                lookahead_ms,
                                dev_off_ms,
                                (track_off_sec * 1000.0).round() as i32,
                            ))
                        } else {
                            None
                        };

                        let tick = SyncTickPayload {
                            position: raw_pos,
                            lrc_time: karaoke_lrc_time,
                            duration,
                            is_playing,
                            playback_rate,
                            tempo_scale: mapped.tempo_scale,
                            line_idx,
                            line_start_sec,
                            line_progress,
                            line_span_sec,
                            word_idx,
                            break_hold: mapped.break_hold,
                            mode_badge: mapped.mode_badge,
                            dsp_state: dsp_snap.state_label,
                            bpm: dsp_snap.bpm,
                            debug,
                        };
                        let _ = app_h.emit("sync-tick", &tick);

                        tokio::time::sleep(std::time::Duration::from_millis(if is_playing {
                            16 // ~60fps smooth karaoke & lyric glide
                        } else {
                            250
                        }))
                        .await;
                    }
                });
            }

            // 4) Fullscreen Auto-Hide + Active Audio Device Monitor (gentle 2.2s tick)
            {
                let st = Arc::clone(&state_for_setup);
                let app_h = handle.clone();
                tauri::async_runtime::spawn(async move {
                    let mut ticks: u64 = 0;
                    let mut fs_streak: u8 = 0;
                    loop {
                        tokio::time::sleep(std::time::Duration::from_millis(2200)).await;
                        ticks += 1;

                        let auto_hide = st.config.lock().unwrap().auto_hide_fullscreen;
                        if let Some(w) = app_h.get_webview_window("main") {
                            let min_now = w.is_minimized().unwrap_or(false);
                            st.window_minimized.store(min_now, Ordering::Relaxed);

                            #[cfg(windows)]
                            if auto_hide
                                && !st.update_required.load(Ordering::Relaxed)
                                && !st.window_maximized.load(Ordering::Relaxed)
                            {
                                if let Ok(hwnd) = w.hwnd() {
                                    let other_fs = win_native::is_other_app_fullscreen(hwnd.0 as isize);
                                    let was_hidden = st.hidden_by_fullscreen.load(Ordering::Relaxed);
                                    if other_fs {
                                        fs_streak = fs_streak.saturating_add(1);
                                        // Require 2 consecutive detections so brief window/tab transitions NEVER flicker!
                                        if fs_streak >= 2 && !was_hidden && st.window_visible.load(Ordering::Relaxed) {
                                            st.hidden_by_fullscreen.store(true, Ordering::Relaxed);
                                            let _ = w.hide();
                                        }
                                    } else {
                                        fs_streak = 0;
                                        if was_hidden {
                                            st.hidden_by_fullscreen.store(false, Ordering::Relaxed);
                                            if st.window_visible.load(Ordering::Relaxed) {
                                                let _ = w.show();
                                            }
                                        }
                                    }
                                }
                            } else {
                                fs_streak = 0;
                            }
                        }

                        // Refresh active audio output device & Bluetooth battery every ~6.6s on a dedicated blocking thread
                        // (keeps Windows COM & SetupAPI completely isolated from Tokio async workers and Tauri STA!)
                        if ticks % 3 == 0 && st.window_visible.load(Ordering::Relaxed) {
                            let aid = st.last_music_app_id.lock().unwrap_or_else(|e| e.into_inner()).clone();
                            if let Ok((audio, batteries)) = tokio::task::spawn_blocking(move || {
                                (win_native::get_audio_state(&aid), win_native::query_bluetooth_batteries())
                            })
                            .await
                            {
                                *st.current_device_id.lock().unwrap_or_else(|e| e.into_inner()) =
                                    audio.default_device_id.clone();
                                let _ = app_h.emit("audio-battery-updated", (&audio, &batteries));
                            }
                        }
                    }
                });
            }

            // 5) Mandatory Auto-Update Checker (4s after launch, then every 3 minutes via ETag / HTTP 304 = 0 quota!)
            // Forces outdated running instances to stop normal mode and display the Mandatory Update screen!
            {
                let st = Arc::clone(&state_for_setup);
                let app_h = handle.clone();
                tauri::async_runtime::spawn(async move {
                    tokio::time::sleep(std::time::Duration::from_secs(4)).await;
                    loop {
                        let mut cfg_copy = st.config.lock().unwrap().clone();
                        let outcome = check_for_updates(&st.http, &mut cfg_copy).await;
                        {
                            let mut guard = st.config.lock().unwrap();
                            guard.updater_etag = cfg_copy.updater_etag;
                            guard.updater_cached_release = cfg_copy.updater_cached_release;
                            let _ = save_config(&st.base_dir, &guard);
                        }
                        if outcome.status == "available" {
                            if let Some(rel) = outcome.release {
                                st.update_required.store(true, Ordering::SeqCst);
                                st.wasapi_active.store(false, Ordering::SeqCst);
                                st.ghost_mode.store(false, Ordering::SeqCst);
                                *st.mandatory_update.lock().unwrap() = Some(rel.clone());

                                if let Some(w) = app_h.get_webview_window("main") {
                                    #[cfg(windows)]
                                    if let Ok(hwnd) = w.hwnd() {
                                        win_native::set_click_through(hwnd.0 as isize, false);
                                    }
                                    // Expand out of Pill mode so the mandatory update UI is clearly visible
                                    let is_pill = st.config.lock().unwrap().dock_mode != "off";
                                    if is_pill {
                                        apply_dock_geometry(&w, &st, "off");
                                    }
                                    let _ = w.unminimize();
                                    let _ = w.show();
                                    let _ = w.set_focus();
                                }
                                let _ = app_h.emit("ghost-changed", false);
                                let _ = app_h.emit("mandatory-update-required", &rel);
                                break;
                            }
                        }
                        tokio::time::sleep(std::time::Duration::from_secs(180)).await;
                    }
                });
            }

            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running LyricOverlay");
}

// ============================================================================
// Comprehensive Unit Tests
// ============================================================================

#[cfg(test)]
mod tests {
    use super::*;
    use crate::audio_dsp::{
        compute_chromaprint, detect_instrumental_breaks, AudioDspAnalyzer, RemixSyncEngine,
        SAMPLE_RATE,
    };
    use crate::lyrics::{
        parse_track_metadata, score_candidate_duration, validate_lrc_last_timestamp,
    };
    use crate::media_gsmtc::{compute_gsmtc_position, PlaybackClock};
    use crate::updater::{extract_expected_sha256, is_newer_version};
    use std::f64::consts::PI;

    #[test]
    fn test_gsmtc_position_and_playback_clock_slew_snap() {
        let (pos, age) = compute_gsmtc_position(45.0, 1_000_000, 1_000_600, 1.0, true, 220.0);
        assert!((age - 600.0).abs() < 1e-6);
        assert!((pos - 45.6).abs() < 1e-6);

        // Paused should NOT extrapolate LastUpdatedTime
        let (pos_p, _) = compute_gsmtc_position(45.0, 1_000_000, 1_005_000, 1.0, false, 220.0);
        assert!((pos_p - 45.0).abs() < 1e-6);

        // PlaybackClock smooth slew (<200ms) vs instant snap (>=200ms)
        let mut clock = PlaybackClock::new();
        let t0 = Instant::now();
        clock.sync_from_gsmtc(10.0, 10_000, 10_000, 1.0, true, 200.0, t0);
        assert!((clock.current_position(t0) - 10.0).abs() < 0.01);

        // Small drift (+80ms): should slew smoothly without snapping immediately,
        // and settle at exact target after 1.5s with ZERO overshoot!
        clock.sync_from_gsmtc(10.08, 10_000, 10_000, 1.0, true, 200.0, t0);
        assert!((clock.current_position(t0) - 10.0).abs() < 0.02);
        let t15 = t0 + std::time::Duration::from_millis(1500);
        assert!((clock.current_position(t15) - 11.58).abs() < 0.005, "bounded slew must have ZERO overshoot");

        // Large seek (+25s): should snap immediately
        clock.sync_from_gsmtc(35.0, 10_000, 10_000, 1.0, true, 200.0, t0);
        assert!((clock.current_position(t0) - 35.0).abs() < 0.05);
    }

    #[test]
    fn test_title_parser_grammy_music_and_remix_variants() {
        // Explicit prompt example
        let p = parse_track_metadata(
            "gái tây gốc Việt | Nicole Nguyễn ft Tommy Tèo, Billy100 | OFFICIAL MV - Grammy Music",
            "Grammy Music",
            None,
        );
        assert_eq!(p.title.to_lowercase(), "gái tây gốc việt");
        assert!(p.artists.iter().any(|a| a.to_lowercase().contains("nicole")));
        assert!(p.artists.iter().any(|a| a.to_lowercase().contains("tommy")));
        assert!(p.artists.iter().any(|a| a.to_lowercase().contains("billy100")));
        assert!(!p.artists.iter().any(|a| a.to_lowercase().contains("grammy")));
        assert_eq!(p.version_kind, "original");

        // Remix variant detection & clean original title extraction
        let r1 = parse_track_metadata("Cắt Đôi Nỗi Sầu (Cukak Remix) - Tăng Duy Tân", "", None);
        assert_eq!(r1.version_kind, "remix");
        assert_eq!(r1.title.to_lowercase(), "cắt đôi nỗi sầu");
        assert!(r1.primary_artist().to_lowercase().contains("tăng duy tân"));

        // Speed Up with explicit tempo scale
        let r2 = parse_track_metadata("Nơi Này Có Anh (Speed Up 1.25x) - Sơn Tùng M-TP", "", None);
        assert_eq!(r2.version_kind, "speed_up");
        assert!((r2.explicit_tempo_scale.unwrap_or(0.0) - 1.25).abs() < 0.01);
    }

    #[test]
    fn test_duration_scoring_and_last_timestamp() {
        let (good_ok, good_score) = score_candidate_duration(210.0, 211.5, false, false);
        assert!(good_ok);
        assert!(good_score > 200.0);

        let (bad_ok, bad_score) = score_candidate_duration(210.0, 165.0, false, false);
        assert!(!bad_ok);
        assert!(bad_score < -400.0);

        // Remix tolerates duration difference cleanly
        let (remix_ok, remix_score) = score_candidate_duration(185.0, 210.0, false, true);
        assert!(remix_ok);
        assert!(remix_score > 0.0);

        let lines = vec![
            LyricLine { time: 10.0, text: "Line 1".into(), words: None },
            LyricLine { time: 260.0, text: "Way past end".into(), words: None },
        ];
        assert!(!validate_lrc_last_timestamp(&lines, 210.0, false).0);
        assert!(validate_lrc_last_timestamp(&lines, 270.0, false).0);
    }

    #[test]
    fn test_remix_sync_engine_and_pre_rap_break_hold() {
        let lines = vec![
            LyricLine { time: 10.0, text: "Verse 1".into(), words: None },
            LyricLine { time: 28.0, text: "Rap starts here!".into(), words: None }, // 18s instrumental break
            LyricLine { time: 32.0, text: "Rap bar 2".into(), words: None },
        ];
        let breaks = detect_instrumental_breaks(&lines, 5.5);
        assert!(breaks.iter().any(|b| b.next_line_idx == 1));

        let mut eng = RemixSyncEngine::new();
        eng.configure_track("remix", Some(1.15), None, 180.0, 207.0, 0.0, &lines);
        assert!((eng.tempo_scale() - 1.15).abs() < 0.01);

        // Switching to original song MUST reset tempo_scale back to 1.00x (even when YouTube MV
        // has 25s extra outro vs studio LRC duration — never falsely slow down!)
        eng.configure_track("original", None, None, 235.0, 210.0, 0.0, &lines);
        assert!((eng.tempo_scale() - 1.0).abs() < 1e-6);

        // Simulate beat-only instrumental break right at t=28.1s (rap hasn't started yet)
        let beat_only = AudioDspSnapshot {
            audio_active: true,
            vocal_active: false,
            beat_only_break: true,
            loopback_running: true,
            ..Default::default()
        };
        let mapped_hold = eng.map_position(28.1, &beat_only, true);
        assert!(mapped_hold.break_hold);
        assert!(mapped_hold.lrc_time < 28.0);

        // Vocal enters at t=31.0s -> releases hold & aligns!
        let vocal_now = AudioDspSnapshot {
            audio_active: true,
            vocal_active: true,
            beat_only_break: false,
            loopback_running: true,
            ..Default::default()
        };
        let mapped_go = eng.map_position(31.0, &vocal_now, true);
        assert!(!mapped_go.break_hold);
        assert!(mapped_go.lrc_time >= 28.0);
    }

    #[test]
    fn test_dsp_135bpm_kick_vs_vocal_detection() {
        let mut dsp = AudioDspAnalyzer::new();
        let chunk_len = 400; // 25ms chunks at 16kHz
        let beat_period = 60.0 / 135.0;

        // 1. Feed 3 seconds of pure 135 BPM bass kicks (80Hz bursts, quiet tails) -> MUST be BEAT-ONLY, never SILENT!
        let mut snap = AudioDspSnapshot::default();
        for ci in 0..120 {
            let t0 = ci as f64 * (chunk_len as f64 / SAMPLE_RATE as f64);
            let mut buf = vec![0.0f32; chunk_len];
            for (i, sample) in buf.iter_mut().enumerate() {
                let t = t0 + i as f64 / SAMPLE_RATE as f64;
                let phase_in_beat = t % beat_period;
                if phase_in_beat < 0.07 {
                    let env = (-phase_in_beat * 30.0).exp();
                    *sample = (0.65 * env * (2.0 * PI * 75.0 * t).sin()) as f32;
                }
            }
            snap = dsp.analyze_chunk(&buf, t0 + 0.025, true);
        }
        assert!(snap.audio_active, "135 BPM kick must stay audio_active");
        assert!(snap.beat_only_break, "Pure kick drum must be BEAT-ONLY");
        assert_eq!(snap.state_label, "BEAT-ONLY");

        // 2. Now add soft acoustic ballad vocal (850Hz + 1650Hz at gentle volume, rms ~ 0.008) -> MUST flip to VOCAL!
        for ci in 120..145 {
            let t0 = ci as f64 * (chunk_len as f64 / SAMPLE_RATE as f64);
            let mut buf = vec![0.0f32; chunk_len];
            for (i, sample) in buf.iter_mut().enumerate() {
                let t = t0 + i as f64 / SAMPLE_RATE as f64;
                let v = 0.012 * (2.0 * PI * 850.0 * t).sin() + 0.009 * (2.0 * PI * 1650.0 * t).sin();
                *sample = v as f32;
            }
            snap = dsp.analyze_chunk(&buf, t0 + 0.025, true);
        }
        assert!(snap.vocal_active, "Soft acoustic ballad vocal must release Break Hold immediately");
        assert_eq!(snap.state_label, "VOCAL");
    }

    #[test]
    fn test_chromaprint_generation_and_semver_and_cache() {
        // Generate 8 seconds of rich multi-tone music PCM & verify pure-Rust Chromaprint succeeds
        let mut pcm = vec![0i16; SAMPLE_RATE * 8];
        for (i, s) in pcm.iter_mut().enumerate() {
            let t = i as f64 / SAMPLE_RATE as f64;
            let val = 0.3 * (2.0 * PI * 440.0 * t).sin()
                + 0.25 * (2.0 * PI * 659.25 * t).sin()
                + 0.2 * (2.0 * PI * 880.0 * (1.0 + 0.02 * (t * 2.0).sin()) * t).sin();
            *s = (val * 30000.0) as i16;
        }
        let fp = compute_chromaprint(&pcm);
        assert!(fp.is_some());
        assert!(fp.unwrap().len() > 20);

        // SemVer transition v1.0.0-Rust -> v1.0.1
        assert!(is_newer_version("v1.0.1", "v1.0.0-Rust"));
        assert!(!is_newer_version("v1.0.0-Rust", "v1.0.0-Rust"));
        assert!(is_newer_version("v1.0.0", "v1.0.0-Rust"));
        assert!(!is_newer_version("v0.9.9", "v1.0.0-Rust"));

        // SHA256SUMS.txt extraction
        let sums = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa  LyricOverlay.exe\n";
        assert_eq!(
            extract_expected_sha256(sums, "LyricOverlay.exe").as_deref(),
            Some("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        );

        // Bisect lyric line index
        let lines = vec![
            LyricLine { time: 5.0, text: "A".into(), words: None },
            LyricLine { time: 10.0, text: "B".into(), words: None },
            LyricLine { time: 15.0, text: "C".into(), words: None },
        ];
        assert_eq!(find_lyric_line_index(&lines, 3.0), -1);
        assert_eq!(find_lyric_line_index(&lines, 5.0), 0);
        assert_eq!(find_lyric_line_index(&lines, 12.4), 1);
        assert_eq!(find_lyric_line_index(&lines, 99.0), 2);
    }

    #[test]
    fn test_generation_guard_and_stable_cache_pinning_and_captions() {
        // 1. Atomic Generation ID rejects stale async results after 10 rapid track switches
        let gen = AtomicU64::new(0);
        let mut captured_gens = Vec::new();
        for _ in 0..10 {
            captured_gens.push(gen.fetch_add(1, Ordering::SeqCst) + 1);
        }
        let latest = gen.load(Ordering::SeqCst);
        assert_eq!(latest, 10);
        for old in &captured_gens[..9] {
            assert_ne!(*old, latest, "Stale generation must be ignored");
        }

        // 2. Stable cache pinning: pinned entry MUST NOT be overwritten by unpinned fetch
        let tmp_dir = std::env::temp_dir().join("lyric_overlay_unit_cache_test");
        let _ = std::fs::remove_dir_all(&tmp_dir);
        let cache = LyricsCache::new(tmp_dir.clone());
        let pinned_val = serde_json::json!({ "title": "Pinned Correct", "pinned": true });
        let auto_val = serde_json::json!({ "title": "Auto Wrong", "pinned": false });
        cache.set_stable(&pinned_val, "dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", 213.0, true);
        cache.set_stable(&auto_val, "dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", 213.0, false);
        let loaded = cache.get_stable("dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", 213.0, "", "").unwrap();
        assert_eq!(loaded.get("title").and_then(|v| v.as_str()), Some("Pinned Correct"));
        let _ = std::fs::remove_dir_all(&tmp_dir);

        // 3. YouTube Ad & Non-Music Filter
        assert!(is_youtube_ad_or_non_music("Advertisement - Shopee", "", 15.0));
        assert!(!is_youtube_ad_or_non_music("Hằng ssi - NHẸ BUÔNG | Official MV", "Hằng ssi", 229.0));

        // 4. Caption opening lines extraction (VTT)
        let vtt = "WEBVTT\n\n00:00:12.500 --> 00:00:16.000\nĐêm nay em đi rồi\n\n00:00:16.500 --> 00:00:20.000\nCòn lại mình anh thôi\n";
        let opened = extract_caption_opening_lines(vtt, 60.0, 10);
        assert_eq!(opened.len(), 2);
        assert!((opened[0].0 - 12.5).abs() < 0.01);
        assert!(opened[0].1.contains("Đêm nay"));

        // 5. Cut-intro album edit (e.g. Cry For Me 303s album LRC with t_first=43.28s vs 215.3s YouTube edit)
        //    MUST preserve 1.00x song speed + exact +28.8s offset instead of falsely speeding up to 1.4x!
        let cry_lines = vec![
            LyricLine { time: 43.28, text: "この橋の向こうに".into(), words: None },
            LyricLine { time: 48.62, text: "喜びが".into(), words: None },
            LyricLine { time: 74.83, text: "失った希望を".into(), words: None },
        ];
        let mut eng = RemixSyncEngine::new();
        eng.configure_track("original", None, None, 215.3, 303.0, 28.8, &cry_lines);
        assert!((eng.tempo_scale() - 1.0).abs() < 1e-6, "Cut-intro album edit must stay at 1.00x speed!");
        let silent_audio = AudioDspSnapshot::default();
        let mapped = eng.map_position(46.0, &silent_audio, false);
        assert!((mapped.lrc_time - 74.8).abs() < 0.15, "At 0:46 YT, LRC should align to 74.83s (失った希望を)");

        // 6. SponsorBlock MV intro MUST NOT shift a studio-length track (track_dur == lrc_dur)!
        let studio_lines = vec![
            LyricLine { time: 10.0, text: "Line 1".into(), words: None },
            LyricLine { time: 28.0, text: "Line 2".into(), words: None },
        ];
        let mut eng_studio = RemixSyncEngine::new();
        eng_studio.configure_track("original", None, None, 210.0, 210.0, 0.0, &studio_lines);
        eng_studio.apply_sponsorblock_intro(14.0);
        let beat_only = AudioDspSnapshot {
            audio_active: true,
            vocal_active: false,
            beat_only_break: true,
            loopback_running: true,
            ..Default::default()
        };
        let mapped_studio = eng_studio.map_position(28.1, &beat_only, true);
        assert!(!mapped_studio.break_hold, "Studio-matched original song must NOT freeze on mid-song Break Hold");
        assert!((mapped_studio.lrc_time - 28.1).abs() < 0.05, "SponsorBlock must not shift studio-length track");

        // 7. Remix without explicit speed tag must NOT wildly stretch to 1.25x from cut-verse duration ratio!
        let mut eng_rmx = RemixSyncEngine::new();
        eng_rmx.configure_track("remix", None, None, 215.6, 349.9, 0.0, &studio_lines);
        assert!((eng_rmx.tempo_scale() - 1.0).abs() < 0.01, "Cut-verse remix should start cleanly at 1.00x");

        // 8. Fine decimal manual tempo (e.g. 0.75x / 1.125x) must work immediately even on original tracks!
        let mut eng_manual = RemixSyncEngine::new();
        eng_manual.configure_track("original", None, None, 210.0, 210.0, 0.0, &studio_lines);
        eng_manual.set_manual_tempo(0.75);
        let mapped_75 = eng_manual.map_position(40.0, &silent_audio, false);
        assert!((mapped_75.lrc_time - 30.0).abs() < 0.01, "0.75x manual tempo on original track must scale LRC time");
        assert_eq!(mapped_75.mode_badge, "Tempo 0.75x");
        eng_manual.set_manual_tempo(1.125);
        let mapped_1125 = eng_manual.map_position(40.0, &silent_audio, false);
        assert!((mapped_1125.lrc_time - 45.0).abs() < 0.01);
        assert_eq!(mapped_1125.mode_badge, "Tempo 1.125x");
    }
}

