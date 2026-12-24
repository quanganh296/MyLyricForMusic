use serde::{Deserialize, Serialize};
use std::time::Instant;
use tokio::sync::mpsc;

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct MediaSessionSnapshot {
    pub active: bool,
    pub title: String,
    pub artist: String,
    pub album: String,
    pub app_id: String,
    pub is_playing: bool,
    pub duration: f64,
    pub raw_position: f64,
    pub last_updated_utc_ms: i64,
    pub playback_rate: f64,
    pub thumbnail_data_url: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub enum MediaCommand {
    PlayPause,
    Next,
    Prev,
    SeekAbsolute(f64),
    SeekRelative(f64),
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct SyncDebugInfo {
    pub raw_gsmtc_pos: f64,
    pub compensated_pos: f64,
    pub local_clock_pos: f64,
    pub drift_ms: f64,
    pub last_updated_age_ms: f64,
    pub playback_rate: f64,
    pub lookahead_ms: i32,
    pub device_offset_ms: i32,
    pub track_offset_ms: i32,
    pub total_offset_ms: i32,
    pub is_playing: bool,
    pub slew_rate: f64,
}

/// Pure function: computes exact GSMTC playback position compensating `LastUpdatedTime`.
/// `position = timeline.Position + (now_utc - timeline.LastUpdatedTime) * playback_rate` (when playing).
pub fn compute_gsmtc_position(
    raw_position: f64,
    last_updated_utc_ms: i64,
    now_utc_ms: i64,
    playback_rate: f64,
    is_playing: bool,
    duration: f64,
) -> (f64, f64) {
    let rate = if playback_rate.is_finite() && playback_rate >= 0.25 && playback_rate <= 4.0 {
        playback_rate
    } else {
        1.0
    };
    let age_ms = if last_updated_utc_ms > 0 {
        (now_utc_ms - last_updated_utc_ms).clamp(0, 600_000) as f64
    } else {
        0.0
    };
    let mut pos = raw_position.max(0.0);
    if is_playing && age_ms > 0.0 {
        pos += (age_ms / 1000.0) * rate;
    }
    if duration > 1.0 {
        pos = pos.min(duration + 1.0);
    }
    (pos, age_ms)
}

/// Anchored monotonic playback clock with smooth slew (< 200ms) and instant snap (>= 200ms).
#[derive(Debug, Clone)]
pub struct PlaybackClock {
    anchor_pos: f64,
    anchor_instant: Instant,
    is_playing: bool,
    base_rate: f64,
    slew_rate_adjust: f64,
    slew_duration_sec: f64,
    last_raw_pos: f64,
    last_compensated_pos: f64,
    last_age_ms: f64,
    last_drift_ms: f64,
    initialized: bool,
}

impl Default for PlaybackClock {
    fn default() -> Self {
        Self::new()
    }
}

impl PlaybackClock {
    pub fn new() -> Self {
        Self {
            anchor_pos: 0.0,
            anchor_instant: Instant::now(),
            is_playing: false,
            base_rate: 1.0,
            slew_rate_adjust: 0.0,
            slew_duration_sec: 0.0,
            last_raw_pos: 0.0,
            last_compensated_pos: 0.0,
            last_age_ms: 0.0,
            last_drift_ms: 0.0,
            initialized: false,
        }
    }

    pub fn reset(&mut self, initial_pos: f64, is_playing: bool, now: Instant) {
        self.anchor_pos = initial_pos.max(0.0);
        self.anchor_instant = now;
        self.is_playing = is_playing;
        self.base_rate = 1.0;
        self.slew_rate_adjust = 0.0;
        self.slew_duration_sec = 0.0;
        self.last_raw_pos = initial_pos.max(0.0);
        self.last_compensated_pos = initial_pos.max(0.0);
        self.last_age_ms = 0.0;
        self.last_drift_ms = 0.0;
        self.initialized = true;
    }

    pub fn current_position(&self, now: Instant) -> f64 {
        if !self.initialized {
            return 0.0;
        }
        if !self.is_playing {
            return self.anchor_pos.max(0.0);
        }
        let dt = now.saturating_duration_since(self.anchor_instant).as_secs_f64();
        // Bounded slew: absorbs drift smoothly over `slew_duration_sec`, then coasts at EXACT
        // `base_rate` with ZERO overshoot or sawtooth oscillation between 1.5s GSMTC polls!
        let slew_dt = dt.min(self.slew_duration_sec);
        let slew_offset = slew_dt * self.slew_rate_adjust;
        (self.anchor_pos + dt * self.base_rate + slew_offset).max(0.0)
    }

    /// Synchronizes local clock from a GSMTC snapshot with anti-jump resume guard & <200ms slew.
    pub fn sync_from_gsmtc(
        &mut self,
        raw_pos: f64,
        last_updated_utc_ms: i64,
        now_utc_ms: i64,
        playback_rate: f64,
        is_playing: bool,
        duration: f64,
        now_mono: Instant,
    ) {
        let rate = if playback_rate.is_finite() && playback_rate >= 0.25 && playback_rate <= 4.0 {
            playback_rate
        } else {
            1.0
        };
        let (target_pos, age_ms) = compute_gsmtc_position(
            raw_pos,
            last_updated_utc_ms,
            now_utc_ms,
            rate,
            is_playing,
            duration,
        );

        let prev_raw_pos = self.last_raw_pos;
        self.last_raw_pos = raw_pos;
        self.last_compensated_pos = target_pos;
        self.last_age_ms = age_ms;

        if !self.initialized {
            self.anchor_pos = target_pos;
            self.anchor_instant = now_mono;
            self.is_playing = is_playing;
            self.base_rate = rate;
            self.slew_rate_adjust = 0.0;
            self.slew_duration_sec = 0.0;
            self.last_drift_ms = 0.0;
            self.initialized = true;
            return;
        }

        let local_now = self.current_position(now_mono);
        let err = target_pos - local_now;
        self.last_drift_ms = err * 1000.0;

        let was_playing = self.is_playing;
        self.is_playing = is_playing;
        self.base_rate = rate;

        if !is_playing {
            // Freeze cleanly at target position when paused
            self.anchor_pos = target_pos;
            self.anchor_instant = now_mono;
            self.slew_rate_adjust = 0.0;
            self.slew_duration_sec = 0.0;
            return;
        }

        // Guard stale zero-LastUpdatedTime polls: some browser builds occasionally report
        // LastUpdatedTime == 0 with an unchanged raw_position between timeline heartbeats.
        // Never snap the local monotonic clock backward on an identical stale raw_position!
        if was_playing
            && last_updated_utc_ms <= 0
            && (raw_pos - prev_raw_pos).abs() < 0.02
            && err < 0.0
            && err > -4.0
        {
            return;
        }

        // Guard resume jitter: when transitioning paused -> playing, if GSMTC briefly reports
        // a stale timestamp slightly behind our paused position (within 1.5s), stay anchored gently.
        if !was_playing && err < 0.0 && err > -1.5 && age_ms > 500.0 {
            self.anchor_pos = local_now;
            self.anchor_instant = now_mono;
            self.slew_rate_adjust = 0.0;
            self.slew_duration_sec = 0.0;
            return;
        }

        if err.abs() >= 0.15 {
            // Seek / track switch / noticeable drift: snap immediately so lyrics lock onto the beat!
            self.anchor_pos = target_pos;
            self.anchor_instant = now_mono;
            self.slew_rate_adjust = 0.0;
            self.slew_duration_sec = 0.0;
        } else if err.abs() >= 0.012 {
            // Tight bounded slew over 0.35s: absorbs micro-jitter quickly with ZERO overshoot afterward!
            let dur = 0.35;
            let adj = (err / dur).clamp(-0.42, 0.42);
            self.anchor_pos = local_now;
            self.anchor_instant = now_mono;
            self.slew_rate_adjust = adj;
            self.slew_duration_sec = if adj.abs() > 1e-6 { (err / adj).clamp(0.0, 0.60) } else { 0.0 };
        } else {
            self.anchor_pos = local_now;
            self.anchor_instant = now_mono;
            self.slew_rate_adjust = 0.0;
            self.slew_duration_sec = 0.0;
        }
    }

    pub fn debug_info(
        &self,
        now_mono: Instant,
        lookahead_ms: i32,
        device_offset_ms: i32,
        track_offset_ms: i32,
    ) -> SyncDebugInfo {
        let local_pos = self.current_position(now_mono);
        let dt = now_mono.saturating_duration_since(self.anchor_instant).as_secs_f64();
        let active_slew = if dt < self.slew_duration_sec { self.slew_rate_adjust } else { 0.0 };
        SyncDebugInfo {
            raw_gsmtc_pos: self.last_raw_pos,
            compensated_pos: self.last_compensated_pos,
            local_clock_pos: local_pos,
            drift_ms: self.last_drift_ms,
            last_updated_age_ms: self.last_age_ms,
            playback_rate: self.base_rate,
            lookahead_ms,
            device_offset_ms,
            track_offset_ms,
            total_offset_ms: lookahead_ms + device_offset_ms + track_offset_ms,
            is_playing: self.is_playing,
            slew_rate: self.base_rate + active_slew,
        }
    }
}

#[cfg(windows)]
mod win_gsmtc {
    use super::*;
    use base64::Engine;
    use std::sync::{Arc, Mutex};
    use tokio::sync::Notify;
    use windows::Foundation::{EventRegistrationToken, TypedEventHandler};
    use windows::Win32::System::Com::{CoInitializeEx, CoUninitialize, COINIT_MULTITHREADED};
    use windows::Media::Control::{
        GlobalSystemMediaTransportControlsSession,
        GlobalSystemMediaTransportControlsSessionManager,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus,
    };
    use windows::Storage::Streams::DataReader;

    /// Converts WinRT `DateTime.UniversalTime` (100ns ticks since 1601-01-01) to Unix epoch ms.
    fn winrt_datetime_to_unix_ms(universal_time_100ns: i64) -> i64 {
        const EPOCH_DIFF_100NS: i64 = 116_444_736_000_000_000;
        if universal_time_100ns <= EPOCH_DIFF_100NS {
            return 0;
        }
        (universal_time_100ns - EPOCH_DIFF_100NS) / 10_000
    }

    /// Returns true if a GSMTC session belongs to LyricOverlay's own embedded WebView2 video mirror.
    /// Ignoring self sessions prevents Video Mode's muted MV iframe/player from hijacking Chrome/Spotify
    /// or causing playback freezes when shrinking/focusing the overlay!
    fn is_self_session(session: &GlobalSystemMediaTransportControlsSession) -> bool {
        let app_id = session
            .SourceAppUserModelId()
            .map(|s| s.to_string().to_lowercase())
            .unwrap_or_default();
        app_id.contains("lyricoverlay")
            || app_id.contains("webview2")
            || app_id.contains("msedgewebview")
    }

    fn pick_best_session(
        mgr: &GlobalSystemMediaTransportControlsSessionManager,
    ) -> Option<GlobalSystemMediaTransportControlsSession> {
        let mut fallback_paused: Option<GlobalSystemMediaTransportControlsSession> = None;

        if let Ok(cur) = mgr.GetCurrentSession() {
            if !is_self_session(&cur) {
                if let Ok(info) = cur.GetPlaybackInfo() {
                    if info.PlaybackStatus().ok()
                        == Some(GlobalSystemMediaTransportControlsSessionPlaybackStatus::Playing)
                    {
                        return Some(cur);
                    }
                }
                fallback_paused = Some(cur);
            }
        }

        // Check all active external sessions (preferring any actively Playing external session!)
        if let Ok(sessions) = mgr.GetSessions() {
            let count = sessions.Size().unwrap_or(0);
            for i in 0..count {
                if let Ok(s) = sessions.GetAt(i) {
                    if is_self_session(&s) {
                        continue;
                    }
                    if let Ok(info) = s.GetPlaybackInfo() {
                        if info.PlaybackStatus().ok()
                            == Some(GlobalSystemMediaTransportControlsSessionPlaybackStatus::Playing)
                        {
                            return Some(s);
                        }
                    }
                    if fallback_paused.is_none() {
                        fallback_paused = Some(s);
                    }
                }
            }
        }
        fallback_paused
    }

    fn read_thumbnail_data_url(
        session: &GlobalSystemMediaTransportControlsSession,
    ) -> Option<String> {
        let props = session.TryGetMediaPropertiesAsync().ok()?.get().ok()?;
        let thumb_ref = props.Thumbnail().ok()?;
        let stream = thumb_ref.OpenReadAsync().ok()?.get().ok()?;
        let size = stream.Size().ok()? as u32;
        if size == 0 || size > 1_500_000 {
            return None;
        }
        let reader = DataReader::CreateDataReader(&stream).ok()?;
        let loaded = reader.LoadAsync(size).ok()?.get().ok()?;
        let mut buf = vec![0u8; loaded as usize];
        reader.ReadBytes(&mut buf).ok()?;
        let mime = stream
            .ContentType()
            .ok()
            .map(|s| s.to_string())
            .filter(|s| s.starts_with("image/"))
            .unwrap_or_else(|| "image/jpeg".to_string());
        let b64 = base64::engine::general_purpose::STANDARD.encode(&buf);
        Some(format!("data:{mime};base64,{b64}"))
    }

    fn read_session_snapshot(
        session: &GlobalSystemMediaTransportControlsSession,
        last_thumb_key: &mut String,
        cached_thumb: &mut Option<String>,
    ) -> MediaSessionSnapshot {
        let mut snap = MediaSessionSnapshot {
            active: true,
            playback_rate: 1.0,
            ..Default::default()
        };

        if let Ok(app) = session.SourceAppUserModelId() {
            snap.app_id = app.to_string();
        }

        if let Ok(pb) = session.GetPlaybackInfo() {
            if let Ok(st) = pb.PlaybackStatus() {
                snap.is_playing =
                    st == GlobalSystemMediaTransportControlsSessionPlaybackStatus::Playing;
            }
            if let Ok(rate_ref) = pb.PlaybackRate() {
                if let Ok(r) = rate_ref.Value() {
                    if r.is_finite() && r >= 0.25 && r <= 4.0 {
                        snap.playback_rate = r;
                    }
                }
            }
        }

        if let Ok(tl) = session.GetTimelineProperties() {
            let start = tl
                .StartTime()
                .map(|t| t.Duration as f64 / 10_000_000.0)
                .unwrap_or(0.0);
            let end = tl
                .EndTime()
                .map(|t| t.Duration as f64 / 10_000_000.0)
                .unwrap_or(0.0);
            let pos = tl
                .Position()
                .map(|t| t.Duration as f64 / 10_000_000.0)
                .unwrap_or(0.0);
            let upd = tl
                .LastUpdatedTime()
                .map(|dt| winrt_datetime_to_unix_ms(dt.UniversalTime))
                .unwrap_or(0);
            snap.duration = (end - start).max(0.0);
            snap.raw_position = (pos - start).max(0.0);
            snap.last_updated_utc_ms = upd;
        }

        if let Ok(op) = session.TryGetMediaPropertiesAsync() {
            if let Ok(props) = op.get() {
                if let Ok(t) = props.Title() {
                    snap.title = t.to_string();
                }
                if let Ok(a) = props.Artist() {
                    snap.artist = a.to_string();
                }
                if let Ok(al) = props.AlbumTitle() {
                    snap.album = al.to_string();
                }
            }
        }

        // Browser GSMTC thumbnails on Windows often capture unrelated browser/editor tabs instead of
        // the YouTube MV itself. Only use GSMTC thumbnail for dedicated native music apps (Spotify, etc.).
        let app_low = snap.app_id.to_lowercase();
        let is_browser = app_low.contains("chrome")
            || app_low.contains("edge")
            || app_low.contains("brave")
            || app_low.contains("firefox")
            || app_low.contains("opera")
            || app_low.contains("vivaldi");
        let thumb_key = format!("{}|{}", snap.title, snap.artist);
        if !snap.title.is_empty() && thumb_key != *last_thumb_key {
            *last_thumb_key = thumb_key;
            *cached_thumb = if is_browser {
                None
            } else {
                read_thumbnail_data_url(session)
            };
        }
        snap.thumbnail_data_url = cached_thumb.clone();
        snap
    }

    /// Spawns the event-driven Windows GSMTC worker on a dedicated OS thread (never blocks UI!).
    /// Listens to CurrentSessionChanged + TimelinePropertiesChanged + PlaybackInfoChanged + MediaPropertiesChanged,
    /// with a gentle 1.5s fallback poll solely for drift calibration.
    pub fn spawn_gsmtc_listener(
        snap_tx: mpsc::UnboundedSender<MediaSessionSnapshot>,
        mut cmd_rx: mpsc::UnboundedReceiver<MediaCommand>,
    ) {
        std::thread::Builder::new()
            .name("lyric-gsmtc".to_string())
            .spawn(move || {
                let com_ok = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).is_ok() };
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
                    let Ok(rt) = tokio::runtime::Builder::new_current_thread()
                        .enable_all()
                        .build()
                    else {
                        return;
                    };

                    rt.block_on(async move {
                        let wake = Arc::new(Notify::new());
                        let mgr = loop {
                            match GlobalSystemMediaTransportControlsSessionManager::RequestAsync()
                                .and_then(|op| op.get())
                            {
                                Ok(m) => break m,
                                Err(_) => {
                                    tokio::time::sleep(std::time::Duration::from_secs(2)).await;
                                }
                            }
                        };

                        // Subscribe to CurrentSessionChanged & SessionsChanged
                        {
                            let w1 = Arc::clone(&wake);
                            let _ = mgr.CurrentSessionChanged(&TypedEventHandler::new(move |_, _| {
                                w1.notify_one();
                                Ok(())
                            }));
                            let w2 = Arc::clone(&wake);
                            let _ = mgr.SessionsChanged(&TypedEventHandler::new(move |_, _| {
                                w2.notify_one();
                                Ok(())
                            }));
                        }

                        let bound_app_id = Arc::new(Mutex::new(String::new()));
                        let mut active_session: Option<GlobalSystemMediaTransportControlsSession> = None;
                        let mut active_tokens: Option<(
                            Option<EventRegistrationToken>,
                            Option<EventRegistrationToken>,
                            Option<EventRegistrationToken>,
                        )> = None;
                        let mut last_thumb_key = String::new();
                        let mut cached_thumb: Option<String> = None;

                        let unbind_events = |sess: &GlobalSystemMediaTransportControlsSession,
                                             tokens: Option<(
                                                 Option<EventRegistrationToken>,
                                                 Option<EventRegistrationToken>,
                                                 Option<EventRegistrationToken>,
                                             )>| {
                            if let Some((t1, t2, t3)) = tokens {
                                if let Some(tok) = t1 {
                                    let _ = sess.RemoveTimelinePropertiesChanged(tok);
                                }
                                if let Some(tok) = t2 {
                                    let _ = sess.RemovePlaybackInfoChanged(tok);
                                }
                                if let Some(tok) = t3 {
                                    let _ = sess.RemoveMediaPropertiesChanged(tok);
                                }
                            }
                        };

                        let bind_events = |sess: &GlobalSystemMediaTransportControlsSession,
                                           wake_ref: &Arc<Notify>| {
                            let w_tl = Arc::clone(wake_ref);
                            let t1 = sess
                                .TimelinePropertiesChanged(&TypedEventHandler::new(move |_, _| {
                                    w_tl.notify_one();
                                    Ok(())
                                }))
                                .ok();
                            let w_pb = Arc::clone(wake_ref);
                            let t2 = sess
                                .PlaybackInfoChanged(&TypedEventHandler::new(move |_, _| {
                                    w_pb.notify_one();
                                    Ok(())
                                }))
                                .ok();
                            let w_md = Arc::clone(wake_ref);
                            let t3 = sess
                                .MediaPropertiesChanged(&TypedEventHandler::new(move |_, _| {
                                    w_md.notify_one();
                                    Ok(())
                                }))
                                .ok();
                            (t1, t2, t3)
                        };

                        loop {
                            while let Ok(cmd) = cmd_rx.try_recv() {
                                if active_session.is_none() {
                                    active_session = pick_best_session(&mgr);
                                }
                                if let Some(sess) = active_session.as_ref() {
                                    match cmd {
                                        MediaCommand::PlayPause => {
                                            let _ = sess.TryTogglePlayPauseAsync();
                                        }
                                        MediaCommand::Next => {
                                            let _ = sess.TrySkipNextAsync();
                                        }
                                        MediaCommand::Prev => {
                                            let _ = sess.TrySkipPreviousAsync();
                                        }
                                        MediaCommand::SeekAbsolute(sec) => {
                                            let ticks = (sec.max(0.0) * 10_000_000.0) as i64;
                                            let _ = sess.TryChangePlaybackPositionAsync(ticks);
                                        }
                                        MediaCommand::SeekRelative(delta) => {
                                            if let Ok(tl) = sess.GetTimelineProperties() {
                                                let cur = tl
                                                    .Position()
                                                    .map(|t| t.Duration as f64 / 10_000_000.0)
                                                    .unwrap_or(0.0);
                                                let target = (cur + delta).max(0.0);
                                                let ticks = (target * 10_000_000.0) as i64;
                                                let _ = sess.TryChangePlaybackPositionAsync(ticks);
                                            }
                                        }
                                    }
                                }
                            }

                            let picked = pick_best_session(&mgr);
                            if let Some(sess) = picked {
                                let new_id = sess
                                    .SourceAppUserModelId()
                                    .map(|s| s.to_string())
                                    .unwrap_or_default();
                                let need_bind = {
                                    let mut guard = bound_app_id
                                        .lock()
                                        .unwrap_or_else(|e| e.into_inner());
                                    if *guard != new_id || active_session.is_none() {
                                        *guard = new_id;
                                        true
                                    } else {
                                        false
                                    }
                                };
                                if need_bind {
                                    if let Some(old_sess) = active_session.as_ref() {
                                        unbind_events(old_sess, active_tokens.take());
                                    }
                                    active_tokens = Some(bind_events(&sess, &wake));
                                }
                                let snap = read_session_snapshot(
                                    &sess,
                                    &mut last_thumb_key,
                                    &mut cached_thumb,
                                );
                                let _ = snap_tx.send(snap);
                                active_session = Some(sess);
                            } else {
                                if let Some(old_sess) = active_session.take() {
                                    unbind_events(&old_sess, active_tokens.take());
                                }
                                let _ = snap_tx.send(MediaSessionSnapshot::default());
                            }

                            tokio::select! {
                                _ = wake.notified() => {}
                                Some(cmd) = cmd_rx.recv() => {
                                    if let Some(sess) = &active_session {
                                        match cmd {
                                            MediaCommand::PlayPause => { let _ = sess.TryTogglePlayPauseAsync(); }
                                            MediaCommand::Next => { let _ = sess.TrySkipNextAsync(); }
                                            MediaCommand::Prev => { let _ = sess.TrySkipPreviousAsync(); }
                                            MediaCommand::SeekAbsolute(sec) => {
                                                let ticks = (sec.max(0.0) * 10_000_000.0) as i64;
                                                let _ = sess.TryChangePlaybackPositionAsync(ticks);
                                            }
                                            MediaCommand::SeekRelative(delta) => {
                                                if let Ok(tl) = sess.GetTimelineProperties() {
                                                    let cur = tl.Position().map(|t| t.Duration as f64 / 10_000_000.0).unwrap_or(0.0);
                                                    let ticks = ((cur + delta).max(0.0) * 10_000_000.0) as i64;
                                                    let _ = sess.TryChangePlaybackPositionAsync(ticks);
                                                }
                                            }
                                        }
                                    }
                                }
                                _ = tokio::time::sleep(std::time::Duration::from_millis(800)) => {}
                            }
                        }
                    });
                }));
                if com_ok {
                    unsafe {
                        CoUninitialize();
                    }
                }
            })
            .ok();
    }
}

#[cfg(windows)]
pub use win_gsmtc::spawn_gsmtc_listener;

