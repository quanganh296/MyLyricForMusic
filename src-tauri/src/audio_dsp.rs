use crate::config::{resolve_whisper_cli, resolve_whisper_model};
use crate::lyrics::LyricLine;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::f64::consts::PI;
use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tokio::process::Command;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

pub const SAMPLE_RATE: usize = 16_000;
const RING_CAPACITY_SAMPLES: usize = SAMPLE_RATE * 22; // 22 seconds rolling 16kHz mono PCM

// ============================================================================
// 1. 3-Band Biquad DSP Filter + Live BPM + Vocal Activity Detection (VAD)
// ============================================================================

#[derive(Debug, Clone)]
struct Biquad {
    b0: f64,
    b1: f64,
    b2: f64,
    a1: f64,
    a2: f64,
    z1: f64,
    z2: f64,
}

impl Biquad {
    fn lowpass(fs: f64, fc: f64, q: f64) -> Self {
        let w0 = 2.0 * PI * fc / fs;
        let alpha = w0.sin() / (2.0 * q);
        let cosw = w0.cos();
        let a0 = 1.0 + alpha;
        Self {
            b0: ((1.0 - cosw) * 0.5) / a0,
            b1: (1.0 - cosw) / a0,
            b2: ((1.0 - cosw) * 0.5) / a0,
            a1: (-2.0 * cosw) / a0,
            a2: (1.0 - alpha) / a0,
            z1: 0.0,
            z2: 0.0,
        }
    }

    fn bandpass(fs: f64, fc: f64, q: f64) -> Self {
        let w0 = 2.0 * PI * fc / fs;
        let alpha = w0.sin() / (2.0 * q);
        let cosw = w0.cos();
        let a0 = 1.0 + alpha;
        Self {
            b0: alpha / a0,
            b1: 0.0,
            b2: -alpha / a0,
            a1: (-2.0 * cosw) / a0,
            a2: (1.0 - alpha) / a0,
            z1: 0.0,
            z2: 0.0,
        }
    }

    fn highpass(fs: f64, fc: f64, q: f64) -> Self {
        let w0 = 2.0 * PI * fc / fs;
        let alpha = w0.sin() / (2.0 * q);
        let cosw = w0.cos();
        let a0 = 1.0 + alpha;
        Self {
            b0: ((1.0 + cosw) * 0.5) / a0,
            b1: -(1.0 + cosw) / a0,
            b2: ((1.0 + cosw) * 0.5) / a0,
            a1: (-2.0 * cosw) / a0,
            a2: (1.0 - alpha) / a0,
            z1: 0.0,
            z2: 0.0,
        }
    }

    #[inline]
    fn process(&mut self, x: f64) -> f64 {
        let y = self.b0 * x + self.z1;
        self.z1 = self.b1 * x - self.a1 * y + self.z2;
        self.z2 = self.b2 * x - self.a2 * y;
        y
    }
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct AudioDspSnapshot {
    pub rms: f64,
    pub bass_rms: f64,
    pub vocal_rms: f64,
    pub high_rms: f64,
    pub vocal_ratio: f64,
    pub audio_active: bool,
    pub vocal_active: bool,
    pub beat_only_break: bool,
    pub bpm: Option<f64>,
    pub state_label: String, // "VOCAL" | "BEAT-ONLY" | "SILENT"
    pub loopback_running: bool,
}

pub struct AudioDspAnalyzer {
    bass_lp: Biquad,
    vocal_bp1: Biquad,
    vocal_bp2: Biquad,
    high_hp: Biquad,
    recent_rms_window: VecDeque<(f64, f64)>, // (time_sec, rms)
    recent_bass_env: VecDeque<f64>,
    onset_times: VecDeque<f64>,
    last_onset_sec: f64,
    vocal_hangover_until: f64,
    bpm_estimate: Option<f64>,
    last_snapshot: AudioDspSnapshot,
}

impl AudioDspAnalyzer {
    pub fn new() -> Self {
        let fs = SAMPLE_RATE as f64;
        Self {
            bass_lp: Biquad::lowpass(fs, 150.0, 0.707),
            vocal_bp1: Biquad::bandpass(fs, 850.0, 1.0),
            vocal_bp2: Biquad::bandpass(fs, 1900.0, 1.1),
            high_hp: Biquad::highpass(fs, 3600.0, 0.707),
            recent_rms_window: VecDeque::with_capacity(64),
            recent_bass_env: VecDeque::with_capacity(64),
            onset_times: VecDeque::with_capacity(48),
            last_onset_sec: -10.0,
            vocal_hangover_until: -10.0,
            bpm_estimate: None,
            last_snapshot: AudioDspSnapshot {
                state_label: "SILENT".to_string(),
                ..Default::default()
            },
        }
    }

    pub fn snapshot(&self) -> AudioDspSnapshot {
        self.last_snapshot.clone()
    }

    pub fn reset(&mut self) {
        self.recent_rms_window.clear();
        self.recent_bass_env.clear();
        self.onset_times.clear();
        self.last_onset_sec = -10.0;
        self.vocal_hangover_until = -10.0;
        self.bpm_estimate = None;
        self.last_snapshot = AudioDspSnapshot {
            state_label: "SILENT".to_string(),
            ..Default::default()
        };
    }

    /// Analyzes a chunk of 16kHz mono float samples (`[-1.0, 1.0]`).
    pub fn analyze_chunk(&mut self, samples: &[f32], now_sec: f64, loopback_running: bool) -> AudioDspSnapshot {
        if samples.is_empty() {
            return self.last_snapshot.clone();
        }
        let n = samples.len() as f64;
        let mut sum_sq = 0.0;
        let mut bass_sq = 0.0;
        let mut vocal_sq = 0.0;
        let mut high_sq = 0.0;

        for &s in samples {
            let x = s as f64;
            sum_sq += x * x;
            let b = self.bass_lp.process(x);
            let v1 = self.vocal_bp1.process(x);
            let v2 = self.vocal_bp2.process(x);
            let v = (v1 + v2) * 0.707;
            let h = self.high_hp.process(x);
            bass_sq += b * b;
            vocal_sq += v * v;
            high_sq += h * h;
        }

        let rms = (sum_sq / n).sqrt();
        let bass_rms = (bass_sq / n).sqrt();
        let vocal_rms = (vocal_sq / n).sqrt();
        let high_rms = (high_sq / n).sqrt();

        // Maintain rolling 0.55s RMS peak so quiet gaps between 135 BPM kicks NEVER flicker to SILENT!
        self.recent_rms_window.push_back((now_sec, rms));
        while let Some(&(t, _)) = self.recent_rms_window.front() {
            if now_sec - t > 0.55 {
                self.recent_rms_window.pop_front();
            } else {
                break;
            }
        }
        let recent_rms_peak = self
            .recent_rms_window
            .iter()
            .map(|&(_, r)| r)
            .fold(0.0_f64, f64::max);

        let audio_active = recent_rms_peak > 0.004;

        // Kick/bass onset detection for live BPM estimation (72..185 BPM)
        let bass_avg = if self.recent_bass_env.is_empty() {
            bass_rms
        } else {
            self.recent_bass_env.iter().sum::<f64>() / self.recent_bass_env.len() as f64
        };
        self.recent_bass_env.push_back(bass_rms);
        if self.recent_bass_env.len() > 24 {
            self.recent_bass_env.pop_front();
        }
        if bass_rms > 0.025 && bass_rms > bass_avg * 1.42 && (now_sec - self.last_onset_sec) >= 0.28
        {
            self.last_onset_sec = now_sec;
            self.onset_times.push_back(now_sec);
            while let Some(&t) = self.onset_times.front() {
                if now_sec - t > 10.0 {
                    self.onset_times.pop_front();
                } else {
                    break;
                }
            }
            if self.onset_times.len() >= 5 {
                let mut bpms = Vec::new();
                for w in self.onset_times.iter().zip(self.onset_times.iter().skip(1)) {
                    let ioi = *w.1 - *w.0;
                    if ioi > 0.28 && ioi < 0.90 {
                        let mut b = 60.0 / ioi;
                        while b < 72.0 {
                            b *= 2.0;
                        }
                        while b > 185.0 {
                            b *= 0.5;
                        }
                        if (72.0..=185.0).contains(&b) {
                            bpms.push(b);
                        }
                    }
                }
                if bpms.len() >= 3 {
                    bpms.sort_by(f64::total_cmp);
                    let med = bpms[bpms.len() / 2];
                    self.bpm_estimate = Some(match self.bpm_estimate {
                        Some(prev) => prev * 0.72 + med * 0.28,
                        None => med,
                    });
                }
            }
        }

        // Level-adaptive Vocal Activity Detection:
        // Detects both energetic pop/rap vocals AND soft acoustic/ballad voices (even at moderate volume),
        // while keeping pure kick/bass EDM/Vinahouse drops strictly classified as BEAT-ONLY.
        let denom = bass_rms + vocal_rms + high_rms + 1e-9;
        let vocal_ratio = vocal_rms / denom;
        let instant_vocal = audio_active
            && ((vocal_rms > 0.0042 && vocal_ratio > 0.36 && vocal_rms > bass_rms * 0.85)
                || (vocal_rms > 0.012 && (vocal_ratio > 0.30 || vocal_rms > bass_rms * 0.72)));

        if instant_vocal {
            self.vocal_hangover_until = now_sec + 0.38;
        }
        let vocal_active = audio_active && (instant_vocal || now_sec <= self.vocal_hangover_until);
        let beat_only_break = audio_active && !vocal_active;
        let state_label = if !audio_active {
            "SILENT"
        } else if vocal_active {
            "VOCAL"
        } else {
            "BEAT-ONLY"
        }
        .to_string();

        let snap = AudioDspSnapshot {
            rms,
            bass_rms,
            vocal_rms,
            high_rms,
            vocal_ratio,
            audio_active,
            vocal_active,
            beat_only_break,
            bpm: self.bpm_estimate.map(|b| (b * 10.0).round() / 10.0),
            state_label,
            loopback_running,
        };
        self.last_snapshot = snap.clone();
        snap
    }
}

// ============================================================================
// 2. Instrumental Break Detector & Remix/Original Tempo Sync Engine
// ============================================================================

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InstrumentalBreak {
    pub after_line_idx: Option<usize>,
    pub next_line_idx: usize,
    pub start_time: f64,
    pub end_time: f64,
}

pub fn detect_instrumental_breaks(lines: &[LyricLine], min_gap_sec: f64) -> Vec<InstrumentalBreak> {
    let mut breaks = Vec::new();
    if lines.is_empty() {
        return breaks;
    }
    if lines[0].time >= 4.0 {
        breaks.push(InstrumentalBreak {
            after_line_idx: None,
            next_line_idx: 0,
            start_time: 0.0,
            end_time: lines[0].time,
        });
    }
    for i in 0..lines.len().saturating_sub(1) {
        let gap = lines[i + 1].time - lines[i].time;
        if gap >= min_gap_sec {
            breaks.push(InstrumentalBreak {
                after_line_idx: Some(i),
                next_line_idx: i + 1,
                start_time: lines[i].time + 2.5,
                end_time: lines[i + 1].time,
            });
        }
    }
    breaks
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RemixMappedTime {
    pub lrc_time: f64,
    pub tempo_scale: f64,
    pub dynamic_offset: f64,
    pub break_hold: bool,
    pub version_kind: String,
    pub mode_badge: String,
}

pub struct RemixSyncEngine {
    version_kind: String, // "original" | "remix" | "speed_up" | "slowed"
    tempo_scale: f64,
    manual_tempo_active: bool,
    intro_offset: f64,
    dynamic_break_offset: f64,
    track_duration: f64,
    lrc_duration: f64,
    breaks: Vec<InstrumentalBreak>,
    active_hold_idx: Option<usize>,
    hold_started_media_pos: f64,
    last_media_pos: Option<f64>,
    released_breaks: std::collections::HashSet<usize>,
    enabled: bool,
}

impl Default for RemixSyncEngine {
    fn default() -> Self {
        Self::new()
    }
}

impl RemixSyncEngine {
    pub fn new() -> Self {
        Self {
            version_kind: "original".to_string(),
            tempo_scale: 1.0,
            manual_tempo_active: false,
            intro_offset: 0.0,
            dynamic_break_offset: 0.0,
            track_duration: 0.0,
            lrc_duration: 0.0,
            breaks: Vec::new(),
            active_hold_idx: None,
            hold_started_media_pos: 0.0,
            last_media_pos: None,
            released_breaks: std::collections::HashSet::new(),
            enabled: true,
        }
    }

    pub fn set_enabled(&mut self, enabled: bool) {
        self.enabled = enabled;
        if !enabled && !self.manual_tempo_active {
            self.tempo_scale = 1.0;
            self.dynamic_break_offset = 0.0;
            self.active_hold_idx = None;
        }
    }

    pub fn apply_sponsorblock_intro(&mut self, sb_intro_sec: f64) {
        if sb_intro_sec < 1.5 || self.intro_offset.abs() >= 1.5 || self.dynamic_break_offset.abs() >= 1.5 {
            return;
        }
        // CRITICAL: Only apply SponsorBlock MV intro shift when the playing track ACTUALLY has
        // extra duration over the studio LRC (> 3.0s). Never apply an MV's cinematic intro shift
        // onto a studio/lyric video whose duration already matches the LRC!
        if !(self.track_duration > self.lrc_duration + 3.0 && self.lrc_duration > 30.0) {
            return;
        }
        let max_shift = (self.track_duration - self.lrc_duration + 1.5).min(45.0);
        let shift = sb_intro_sec.min(max_shift);
        self.intro_offset = -shift;
        self.released_breaks.insert(0);
        if self.active_hold_idx == Some(0) {
            self.active_hold_idx = None;
        }
    }

    /// Configures engine for a new song. ALWAYS resets back to 1.00x on original tracks!
    pub fn configure_track(
        &mut self,
        version_kind: &str,
        explicit_tempo: Option<f64>,
        saved_tempo: Option<f64>,
        track_duration: f64,
        lrc_duration: f64,
        intro_offset: f64,
        lines: &[LyricLine],
    ) {
        self.version_kind = if version_kind.is_empty() {
            "original".to_string()
        } else {
            version_kind.to_string()
        };
        self.intro_offset = intro_offset;
        self.dynamic_break_offset = 0.0;
        self.manual_tempo_active = false;
        self.track_duration = track_duration;
        self.lrc_duration = lrc_duration;
        self.active_hold_idx = None;
        self.hold_started_media_pos = 0.0;
        self.last_media_pos = None;
        self.released_breaks.clear();
        self.breaks = detect_instrumental_breaks(lines, 7.5);

        if let Some(st) = saved_tempo {
            let clamped = (st.clamp(0.50, 2.00) * 1000.0).round() / 1000.0;
            self.tempo_scale = clamped;
            self.manual_tempo_active = (clamped - 1.0).abs() >= 0.0005;
            return;
        }

        if !self.enabled {
            self.tempo_scale = 1.0;
            return;
        }

        if self.version_kind == "original" {
            // ALWAYS lock true 1.00x song speed on original tracks!
            // Never guess speed_up/slowed from raw YouTube MV duration ratios (e.g. 235s MV with
            // intro/outro vs 210s studio LRC is still 1.00x singing speed!).
            self.tempo_scale = 1.0;
            return;
        }

        if let Some(et) = explicit_tempo {
            self.tempo_scale = (et.clamp(0.50, 2.00) * 1000.0).round() / 1000.0;
            return;
        }

        // Only speed_up / slowed versions uniformly pitch-stretch the whole song;
        // EDM/House/Future-Bass remixes typically cut/add instrumental drops while keeping vocal
        // singing speed close to 1.00x — never wildly distort remix tempo to 1.25x from raw duration!
        match self.version_kind.as_str() {
            "speed_up" => {
                if track_duration > 40.0 && lrc_duration > 40.0 {
                    let ratio = lrc_duration / track_duration;
                    if (1.04..=1.35).contains(&ratio) {
                        self.tempo_scale = ratio;
                        return;
                    }
                }
                self.tempo_scale = 1.15;
            }
            "slowed" => {
                if track_duration > 40.0 && lrc_duration > 40.0 {
                    let ratio = lrc_duration / track_duration;
                    if (0.74..=0.96).contains(&ratio) {
                        self.tempo_scale = ratio;
                        return;
                    }
                }
                self.tempo_scale = 0.86;
            }
            "remix" => {
                // Start cleanly at 1.00x (or gentle ratio within ±8%) until Whisper/caption vocal anchors confirm exact tempo
                if track_duration > 40.0 && lrc_duration > 40.0 {
                    let ratio = lrc_duration / track_duration;
                    if (0.95..=1.08).contains(&ratio) {
                        self.tempo_scale = ratio;
                        return;
                    }
                }
                self.tempo_scale = 1.0;
            }
            _ => {
                self.tempo_scale = 1.0;
            }
        }
    }

    pub fn set_manual_tempo(&mut self, tempo: f64) {
        let clamped = (tempo.clamp(0.50, 2.00) * 1000.0).round() / 1000.0;
        self.tempo_scale = clamped;
        self.manual_tempo_active = (clamped - 1.0).abs() >= 0.0005;
    }

    pub fn tempo_scale(&self) -> f64 {
        self.tempo_scale
    }

    pub fn version_kind(&self) -> &str {
        &self.version_kind
    }

    /// Calibrates tempo_scale and intro_offset automatically from `(media_sec, lrc_sec)` anchors
    /// obtained from YouTube captions or live vocal-triggered offline `whisper.cpp` transcription!
    pub fn apply_anchors(&mut self, anchors: &[(f64, f64)]) {
        if anchors.is_empty() {
            return;
        }
        if anchors.len() == 1 || !self.enabled {
            let mut offsets: Vec<f64> = anchors
                .iter()
                .map(|&(m, l)| l - m)
                .filter(|v| v.is_finite())
                .collect();
            if offsets.is_empty() {
                return;
            }
            offsets.sort_by(f64::total_cmp);
            let med = offsets[offsets.len() / 2];
            if med.abs() <= 75.0 {
                self.intro_offset = med;
                self.dynamic_break_offset = 0.0;
            }
            return;
        }

        // Pairwise slope estimation across vocal anchors: automatically locks exact song speed!
        let mut slopes = Vec::new();
        for i in 0..anchors.len() {
            for j in (i + 1)..anchors.len() {
                let dm = anchors[j].0 - anchors[i].0;
                let dl = anchors[j].1 - anchors[i].1;
                if dm.abs() >= 3.5 && dl.abs() >= 2.5 {
                    let s = dl / dm;
                    if s.is_finite() && (0.74..=1.38).contains(&s) {
                        slopes.push(s);
                    }
                }
            }
        }
        if !slopes.is_empty() && !self.manual_tempo_active {
            slopes.sort_by(f64::total_cmp);
            let med_slope = slopes[slopes.len() / 2].clamp(0.75, 1.38);
            let span_sec = anchors
                .iter()
                .map(|a| a.0)
                .fold(f64::NEG_INFINITY, f64::max)
                - anchors.iter().map(|a| a.0).fold(f64::INFINITY, f64::min);
            let spread = slopes.last().unwrap_or(&med_slope) - slopes.first().unwrap_or(&med_slope);
            if self.version_kind == "original" {
                // Only auto-adjust tempo on an "original" track when >= 3 consistent vocal anchors
                // spanning >= 12s clearly prove a real sped-up/slowed upload (prevents noisy 2-point drift!).
                if anchors.len() >= 3 && span_sec >= 12.0 && spread <= 0.08 && (med_slope - 1.0).abs() > 0.055 {
                    self.tempo_scale = med_slope;
                    self.version_kind = if med_slope > 1.0 {
                        "speed_up".to_string()
                    } else {
                        "slowed".to_string()
                    };
                } else {
                    self.tempo_scale = 1.0;
                }
            } else {
                self.tempo_scale = med_slope;
            }
        }

        let mut offsets: Vec<f64> = anchors
            .iter()
            .map(|&(m, l)| (l / self.tempo_scale) - m)
            .filter(|v| v.is_finite())
            .collect();
        if offsets.is_empty() {
            return;
        }
        offsets.sort_by(f64::total_cmp);
        let med_off = offsets[offsets.len() / 2];
        if med_off.abs() <= 75.0 {
            self.intro_offset = med_off;
            self.dynamic_break_offset = 0.0;
        }
    }

    /// Maps current media position + live audio DSP state to synchronized LRC time.
    /// Includes **Pre-Rap / Inter-Verse Instrumental Break Hold**: if beat-only music is still playing
    /// during a long instrumental gap before a verse/rap, holds lyrics cleanly at `... (Nhạc đệm) ...`
    /// until vocals actually enter!
    pub fn map_position(
        &mut self,
        media_pos: f64,
        audio: &AudioDspSnapshot,
        enable_beat_hold: bool,
    ) -> RemixMappedTime {
        // Detect user seeks (forward or backward > 3.5s) and release any stuck Break Hold immediately!
        if let Some(prev_pos) = self.last_media_pos {
            let jump = media_pos - prev_pos;
            if jump.abs() > 3.5 {
                self.active_hold_idx = None;
                if jump < -3.5 {
                    self.released_breaks.clear();
                    self.dynamic_break_offset = 0.0;
                }
            }
        }
        self.last_media_pos = Some(media_pos);

        let base_lrc = if self.manual_tempo_active || (self.enabled && self.version_kind != "original") {
            ((media_pos + self.intro_offset + self.dynamic_break_offset) * self.tempo_scale).max(0.0)
        } else {
            (media_pos + self.intro_offset + self.dynamic_break_offset).max(0.0)
        };

        let mut final_lrc = base_lrc;
        let mut break_hold = false;

        if enable_beat_hold && audio.loopback_running && audio.audio_active {
            // Check if currently holding a pre-rap / instrumental break
            if let Some(hold_next_idx) = self.active_hold_idx {
                let held_dur = (media_pos - self.hold_started_media_pos).max(0.0);
                if let Some(brk) = self.breaks.iter().find(|b| b.next_line_idx == hold_next_idx) {
                    let max_hold = if brk.after_line_idx.is_none() {
                        if self.track_duration > self.lrc_duration + 3.0 && self.lrc_duration > 30.0 {
                            (self.track_duration - self.lrc_duration).clamp(2.5, 11.0) + 1.0
                        } else {
                            5.0
                        }
                    } else {
                        6.5
                    };
                    if audio.vocal_active
                        || audio.vocal_ratio > 0.32
                        || held_dur >= max_hold
                        || media_pos < self.hold_started_media_pos - 1.5
                    {
                        // Vocals entered (or max safety hold reached): release & align smoothly!
                        let allow_shift = self.version_kind != "original"
                            || (brk.after_line_idx.is_none()
                                && self.track_duration > self.lrc_duration + 3.5
                                && self.lrc_duration > 30.0);
                        if allow_shift && audio.vocal_active && held_dur > 0.15 && held_dur < max_hold - 0.3 {
                            self.dynamic_break_offset -= held_dur;
                        }
                        self.released_breaks.insert(hold_next_idx);
                        self.active_hold_idx = None;
                        final_lrc = if allow_shift { brk.end_time + 0.05 } else { base_lrc.max(brk.end_time) };
                    } else {
                        break_hold = true;
                        final_lrc = (brk.end_time - 0.15).max(0.0);
                    }
                } else {
                    self.active_hold_idx = None;
                }
            } else if audio.beat_only_break {
                // Studio-matched original tracks (|track_duration - lrc_duration| <= 4.5s) ALREADY have
                // millisecond-accurate LRC timestamps — never freeze them mid-song on bass-heavy drops!
                let is_studio_matched_original = self.version_kind == "original"
                    && self.track_duration > 30.0
                    && self.lrc_duration > 30.0
                    && (self.track_duration - self.lrc_duration).abs() <= 4.5;
                let is_mv_extra_intro = self.track_duration > self.lrc_duration + 3.5
                    && self.lrc_duration > 30.0
                    && self.intro_offset.abs() < 1.5;
                if !is_studio_matched_original {
                    for brk in &self.breaks {
                        if self.released_breaks.contains(&brk.next_line_idx) {
                            continue;
                        }
                        let allow_this_break = if brk.after_line_idx.is_none() {
                            is_mv_extra_intro || self.version_kind != "original"
                        } else {
                            audio.vocal_ratio < 0.30
                        };
                        if !allow_this_break {
                            continue;
                        }
                        if base_lrc >= brk.end_time - 0.25 && base_lrc <= brk.end_time + 1.5 {
                            self.active_hold_idx = Some(brk.next_line_idx);
                            self.hold_started_media_pos = media_pos;
                            break_hold = true;
                            final_lrc = (brk.end_time - 0.15).max(0.0);
                            break;
                        }
                    }
                }
            }
        }

        let fmt_tempo = |t: f64| -> String {
            let r3 = (t * 1000.0).round() / 1000.0;
            let s = format!("{r3:.3}");
            let trimmed = s.trim_end_matches('0');
            let frac_len = trimmed.split('.').nth(1).map(|d| d.len()).unwrap_or(0);
            if frac_len <= 2 {
                format!("{r3:.2}x")
            } else {
                format!("{trimmed}x")
            }
        };

        let mode_badge = if self.manual_tempo_active && self.version_kind == "original" {
            format!("Tempo {}", fmt_tempo(self.tempo_scale))
        } else if self.version_kind == "original" {
            if break_hold {
                "Break Hold".to_string()
            } else {
                String::new()
            }
        } else {
            let tag = match self.version_kind.as_str() {
                "speed_up" => "Speed Up",
                "slowed" => "Slowed",
                _ => "Remix",
            };
            format!("{tag} {}", fmt_tempo(self.tempo_scale))
        };

        RemixMappedTime {
            lrc_time: final_lrc,
            tempo_scale: self.tempo_scale,
            dynamic_offset: self.intro_offset + self.dynamic_break_offset,
            break_hold,
            version_kind: self.version_kind.clone(),
            mode_badge,
        }
    }
}

// ============================================================================
// 3. Rolling 16kHz PCM Ring Buffer + Pure-Rust AcoustID Fingerprinting
// ============================================================================

pub struct PcmRingBuffer {
    samples: VecDeque<i16>,
    latest_media_pos: f64,
}

impl PcmRingBuffer {
    pub fn new() -> Self {
        Self {
            samples: VecDeque::with_capacity(RING_CAPACITY_SAMPLES),
            latest_media_pos: 0.0,
        }
    }

    pub fn push_f32(&mut self, chunk: &[f32], media_pos_sec: f64) {
        self.latest_media_pos = media_pos_sec;
        for &s in chunk {
            let v = (s.clamp(-1.0, 1.0) * 32767.0).round() as i16;
            if self.samples.len() >= RING_CAPACITY_SAMPLES {
                self.samples.pop_front();
            }
            self.samples.push_back(v);
        }
    }

    pub fn clear(&mut self) {
        self.samples.clear();
    }

    /// Returns `(pcm_i16, start_media_pos_sec)` for up to the last `max_sec` seconds.
    pub fn snapshot_last(&self, max_sec: f64) -> (Vec<i16>, f64) {
        let want = ((max_sec * SAMPLE_RATE as f64) as usize).min(self.samples.len());
        if want == 0 {
            return (Vec::new(), self.latest_media_pos);
        }
        let skip = self.samples.len() - want;
        let pcm: Vec<i16> = self.samples.iter().skip(skip).copied().collect();
        let dur = pcm.len() as f64 / SAMPLE_RATE as f64;
        let start_pos = (self.latest_media_pos - dur).max(0.0);
        (pcm, start_pos)
    }

    pub fn duration_sec(&self) -> f64 {
        self.samples.len() as f64 / SAMPLE_RATE as f64
    }
}

/// Encodes raw 32-bit Chromaprint subfingerprints into the official AcoustID URL-safe Base64 format.
pub fn encode_chromaprint_base64(raw: &[u32], algorithm: u8) -> String {
    use base64::Engine;
    if raw.is_empty() {
        return String::new();
    }
    let len = raw.len();
    let mut normal_bits: Vec<u8> = Vec::with_capacity(len * 6);
    let mut exception_bits: Vec<u8> = Vec::new();

    let mut prev: u32 = 0;
    for &fp in raw {
        let mut x = fp ^ prev;
        prev = fp;
        let mut last_bit: u32 = 0;
        let mut bit: u32 = 1;
        while x != 0 {
            if (x & 1) != 0 {
                let diff = bit - last_bit;
                if diff >= 7 {
                    normal_bits.push(7);
                    exception_bits.push((diff - 7) as u8);
                } else {
                    normal_bits.push(diff as u8);
                }
                last_bit = bit;
            }
            x >>= 1;
            bit += 1;
        }
        normal_bits.push(0); // end of frame
    }

    let mut out = Vec::with_capacity(4 + (normal_bits.len() * 3) / 8 + (exception_bits.len() * 5) / 8 + 8);
    out.push(algorithm);
    out.push(((len >> 16) & 0xFF) as u8);
    out.push(((len >> 8) & 0xFF) as u8);
    out.push((len & 0xFF) as u8);

    // Pack 3-bit normal values (LSB first)
    let mut acc: u32 = 0;
    let mut bits: u32 = 0;
    for b in normal_bits {
        acc |= ((b & 0x07) as u32) << bits;
        bits += 3;
        while bits >= 8 {
            out.push((acc & 0xFF) as u8);
            acc >>= 8;
            bits -= 8;
        }
    }
    if bits > 0 {
        out.push((acc & 0xFF) as u8);
    }

    // Pack 5-bit exception values (LSB first)
    acc = 0;
    bits = 0;
    for b in exception_bits {
        acc |= ((b & 0x1F) as u32) << bits;
        bits += 5;
        while bits >= 8 {
            out.push((acc & 0xFF) as u8);
            acc >>= 8;
            bits -= 8;
        }
    }
    if bits > 0 {
        out.push((acc & 0xFF) as u8);
    }

    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(&out)
}

/// Computes an AcoustID Chromaprint fingerprint directly in pure Rust from 16kHz mono PCM!
pub fn compute_chromaprint(pcm_16k: &[i16]) -> Option<String> {
    if pcm_16k.len() < SAMPLE_RATE * 6 {
        return None;
    }
    let cfg = rusty_chromaprint::Configuration::preset_test2();
    let mut fp = rusty_chromaprint::Fingerprinter::new(&cfg);
    if fp.start(SAMPLE_RATE as u32, 1).is_err() {
        return None;
    }
    fp.consume(pcm_16k);
    fp.finish();
    let raw = fp.fingerprint();
    if raw.len() < 12 {
        return None;
    }
    // Algorithm 2 = preset_test2 (Chromaprint default)
    Some(encode_chromaprint_base64(raw, 1))
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AcoustIdMatch {
    pub title: String,
    pub artist: String,
    pub duration: f64,
    pub score: f64,
}

/// Queries AcoustID API (via Cloudflare Shared Proxy first if configured, else personal API key)
/// with pure-Rust Chromaprint fingerprint to identify the true original song!
pub async fn lookup_acoustid(
    client: &reqwest::Client,
    proxy_url: &str,
    api_key: &str,
    pcm_16k: &[i16],
    duration_hint: f64,
) -> Option<AcoustIdMatch> {
    let proxy = proxy_url.trim();
    let key = api_key.trim();
    if proxy.is_empty() && key.is_empty() {
        return None;
    }
    let fingerprint = compute_chromaprint(pcm_16k)?;
    let dur_int = if duration_hint > 30.0 {
        duration_hint.round() as u32
    } else {
        (pcm_16k.len() / SAMPLE_RATE).max(15) as u32
    };

    let json: serde_json::Value = if !proxy.is_empty() {
        let endpoint = format!("{}/v1/acoustid", proxy.trim_end_matches('/'));
        let resp = client
            .post(&endpoint)
            .json(&serde_json::json!({
                "fingerprint": fingerprint,
                "duration": dur_int,
            }))
            .timeout(std::time::Duration::from_secs(8))
            .send()
            .await
            .ok()?;
        if !resp.status().is_success() {
            return None;
        }
        resp.json().await.ok()?
    } else {
        let form = [
            ("client", key),
            ("duration", &dur_int.to_string()),
            ("fingerprint", &fingerprint),
            ("meta", "recordings+releasegroups"),
        ];
        let resp = client
            .post("https://api.acoustid.org/v2/lookup")
            .form(&form)
            .timeout(std::time::Duration::from_secs(7))
            .send()
            .await
            .ok()?;
        if !resp.status().is_success() {
            return None;
        }
        resp.json().await.ok()?
    };
    if json.get("status").and_then(|v| v.as_str()) != Some("ok") {
        return None;
    }
    let results = json.get("results")?.as_array()?;
    let mut best: Option<AcoustIdMatch> = None;

    for r in results {
        let score = r.get("score").and_then(|v| v.as_f64()).unwrap_or(0.0);
        if score < 0.50 {
            continue;
        }
        let Some(recs) = r.get("recordings").and_then(|v| v.as_array()) else {
            continue;
        };
        for rec in recs {
            let title = rec
                .get("title")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim()
                .to_string();
            if title.is_empty() {
                continue;
            }
            let artist = rec
                .get("artists")
                .and_then(|v| v.as_array())
                .and_then(|arr| {
                    let names: Vec<&str> = arr
                        .iter()
                        .filter_map(|a| a.get("name").and_then(|n| n.as_str()))
                        .collect();
                    if names.is_empty() {
                        None
                    } else {
                        Some(names.join(", "))
                    }
                })
                .unwrap_or_default();
            let rec_dur = rec.get("duration").and_then(|v| v.as_f64()).unwrap_or(0.0);
            let cand = AcoustIdMatch {
                title,
                artist,
                duration: rec_dur,
                score,
            };
            if best.as_ref().map(|b| cand.score > b.score).unwrap_or(true) {
                best = Some(cand);
            }
        }
    }
    best
}

// ============================================================================
// 4. Offline whisper.cpp (ggml-base.bin) + Groq Whisper Transcription Fallback
// ============================================================================

fn write_wav_16k_mono(path: &Path, pcm: &[i16]) -> Result<(), String> {
    let data_bytes = (pcm.len() * 2) as u32;
    let mut buf = Vec::with_capacity(44 + data_bytes as usize);
    buf.extend_from_slice(b"RIFF");
    buf.extend_from_slice(&(36 + data_bytes).to_le_bytes());
    buf.extend_from_slice(b"WAVE");
    buf.extend_from_slice(b"fmt ");
    buf.extend_from_slice(&16u32.to_le_bytes()); // PCM chunk size
    buf.extend_from_slice(&1u16.to_le_bytes()); // PCM format
    buf.extend_from_slice(&1u16.to_le_bytes()); // mono
    buf.extend_from_slice(&(SAMPLE_RATE as u32).to_le_bytes());
    buf.extend_from_slice(&((SAMPLE_RATE * 2) as u32).to_le_bytes()); // byte rate
    buf.extend_from_slice(&2u16.to_le_bytes()); // block align
    buf.extend_from_slice(&16u16.to_le_bytes()); // bits per sample
    buf.extend_from_slice(b"data");
    buf.extend_from_slice(&data_bytes.to_le_bytes());
    for &s in pcm {
        buf.extend_from_slice(&s.to_le_bytes());
    }
    fs::write(path, buf).map_err(|e| e.to_string())
}

fn parse_whisper_timestamp(ts: &str) -> f64 {
    // "00:00:04,200" or "00:00:04.200"
    let clean = ts.trim().replace(',', ".");
    let parts: Vec<&str> = clean.split(':').collect();
    if parts.len() == 3 {
        let h = parts[0].parse::<f64>().unwrap_or(0.0);
        let m = parts[1].parse::<f64>().unwrap_or(0.0);
        let s = parts[2].parse::<f64>().unwrap_or(0.0);
        return h * 3600.0 + m * 60.0 + s;
    }
    0.0
}

/// Transcribes captured 16kHz PCM audio to `(media_pos_sec, text)` segments using:
/// 1) Local offline `whisper-cli.exe` + `ggml-base.bin` (zero network latency / private),
/// 2) Fallback to Groq `whisper-large-v3-turbo` if CLI binary or model is unavailable.
pub async fn transcribe_opening_audio(
    client: &reqwest::Client,
    base_dir: &Path,
    whisper_model_cfg: &str,
    groq_api_key: &str,
    pcm_16k: &[i16],
    start_media_pos: f64,
) -> Vec<(f64, String)> {
    if pcm_16k.len() < SAMPLE_RATE * 4 {
        return Vec::new();
    }
    static PROBE_SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let seq = PROBE_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp_dir = base_dir.join("cache");
    let _ = fs::create_dir_all(&tmp_dir);
    let wav_path = tmp_dir.join(format!("tmp_whisper_probe_{seq}.wav"));
    if write_wav_16k_mono(&wav_path, pcm_16k).is_err() {
        return Vec::new();
    }

    // 1. Offline whisper-cli.exe + ggml-base.bin
    if let (Some(cli), Some(model)) = (
        resolve_whisper_cli(base_dir),
        resolve_whisper_model(base_dir, whisper_model_cfg),
    ) {
        let out_prefix = tmp_dir.join(format!("tmp_whisper_out_{seq}"));
        let json_path = tmp_dir.join(format!("tmp_whisper_out_{seq}.json"));
        let _ = fs::remove_file(&json_path);

        let mut cmd = Command::new(&cli);
        cmd.args([
            "-m",
            &model.to_string_lossy(),
            "-f",
            &wav_path.to_string_lossy(),
            "-of",
            &out_prefix.to_string_lossy(),
            "-oj",
            "-l",
            "auto",
            "-t",
            "4",
            "--no-prints",
        ])
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null());
        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        if let Ok(Ok(status)) =
            tokio::time::timeout(std::time::Duration::from_secs(18), cmd.status()).await
        {
            if status.success() {
                if let Ok(raw) = fs::read_to_string(&json_path) {
                    if let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) {
                        let mut segs = Vec::new();
                        if let Some(arr) = val.get("transcription").and_then(|v| v.as_array()) {
                            for item in arr {
                                let text = item
                                    .get("text")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .trim()
                                    .to_string();
                                if text.len() < 4
                                    || text.starts_with('[')
                                    || text.starts_with('(')
                                    || text.contains('\u{266A}')
                                {
                                    continue;
                                }
                                let t_rel = item
                                    .get("offsets")
                                    .and_then(|o| o.get("from"))
                                    .and_then(|v| v.as_f64())
                                    .map(|ms| ms / 1000.0)
                                    .or_else(|| {
                                        item.get("timestamps")
                                            .and_then(|ts| ts.get("from"))
                                            .and_then(|v| v.as_str())
                                            .map(parse_whisper_timestamp)
                                    })
                                    .unwrap_or(0.0);
                                segs.push((start_media_pos + t_rel, text));
                            }
                        }
                        let _ = fs::remove_file(&json_path);
                        let _ = fs::remove_file(&wav_path);
                        if !segs.is_empty() {
                            return segs;
                        }
                    }
                }
            }
        }
        let _ = fs::remove_file(&json_path);
    }

    // 2. Fallback: Groq Whisper (`whisper-large-v3-turbo`)
    let key = groq_api_key.trim();
    if !key.is_empty() {
        if let Ok(wav_bytes) = fs::read(&wav_path) {
            let part = reqwest::multipart::Part::bytes(wav_bytes)
                .file_name("probe.wav")
                .mime_str("audio/wav")
                .ok();
            if let Some(file_part) = part {
                let form = reqwest::multipart::Form::new()
                    .part("file", file_part)
                    .text("model", "whisper-large-v3-turbo")
                    .text("response_format", "verbose_json");

                if let Ok(resp) = client
                    .post("https://api.groq.com/openai/v1/audio/transcriptions")
                    .bearer_auth(key)
                    .multipart(form)
                    .timeout(std::time::Duration::from_secs(12))
                    .send()
                    .await
                {
                    if resp.status().is_success() {
                        if let Ok(val) = resp.json::<serde_json::Value>().await {
                            let mut segs = Vec::new();
                            if let Some(arr) = val.get("segments").and_then(|v| v.as_array()) {
                                for s in arr {
                                    let text = s
                                        .get("text")
                                        .and_then(|v| v.as_str())
                                        .unwrap_or("")
                                        .trim()
                                        .to_string();
                                    let start =
                                        s.get("start").and_then(|v| v.as_f64()).unwrap_or(0.0);
                                    if text.len() >= 4 {
                                        segs.push((start_media_pos + start, text));
                                    }
                                }
                            }
                            let _ = fs::remove_file(&wav_path);
                            return segs;
                        }
                    }
                }
            }
        }
    }

    let _ = fs::remove_file(&wav_path);
    Vec::new()
}

// ============================================================================
// 5. Native Windows WASAPI Loopback Capture (0% CPU when paused/minimized)
// ============================================================================

#[cfg(windows)]
pub fn spawn_wasapi_loopback(
    active_flag: Arc<AtomicBool>,
    media_pos_shared: Arc<Mutex<f64>>,
    dsp_shared: Arc<Mutex<AudioDspAnalyzer>>,
    pcm_ring: Arc<Mutex<PcmRingBuffer>>,
) {
    use windows::Win32::Media::Audio::{
        eConsole, eRender, IAudioCaptureClient, IAudioClient, IMMDeviceEnumerator,
        MMDeviceEnumerator, AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_LOOPBACK,
        WAVEFORMATEX, WAVEFORMATEXTENSIBLE,
    };
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CLSCTX_ALL, COINIT_MULTITHREADED,
    };

    const WAVE_FORMAT_PCM: u16 = 1;
    const WAVE_FORMAT_IEEE_FLOAT: u16 = 3;
    const WAVE_FORMAT_EXTENSIBLE: u16 = 0xFFFE;
    const KSDATAFORMAT_SUBTYPE_IEEE_FLOAT_D1: u32 = 0x00000003;

    std::thread::Builder::new()
        .name("lyric-wasapi-loopback".to_string())
        .spawn(move || {
            let _com_ok = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED).is_ok() };
            let start_instant = std::time::Instant::now();

            loop {
                let iter_res = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                    // Sleep completely with 0% CPU whenever paused, hidden, or disabled!
                    if !active_flag.load(Ordering::Relaxed) {
                        if let Ok(mut dsp) = dsp_shared.lock() {
                            dsp.last_snapshot.loopback_running = false;
                        }
                        std::thread::sleep(std::time::Duration::from_millis(160));
                        return;
                    }

                    unsafe {
                        let Ok(enumerator): Result<IMMDeviceEnumerator, _> =
                            CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
                        else {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        };
                        let Ok(device) = enumerator.GetDefaultAudioEndpoint(eRender, eConsole) else {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        };
                        let Ok(audio_client) = device.Activate::<IAudioClient>(CLSCTX_ALL, None) else {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        };
                        let Ok(mix_ptr) = audio_client.GetMixFormat() else {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        };

                        let wfx: WAVEFORMATEX = *mix_ptr;
                        let src_rate = wfx.nSamplesPerSec.clamp(8000, 384_000) as usize;
                        let channels = (wfx.nChannels as usize).clamp(1, 16);
                        let bits = wfx.wBitsPerSample;
                        let is_float = if wfx.wFormatTag == WAVE_FORMAT_IEEE_FLOAT {
                            true
                        } else if wfx.wFormatTag == WAVE_FORMAT_EXTENSIBLE {
                            let ext = &*(mix_ptr as *const WAVEFORMATEXTENSIBLE);
                            ext.SubFormat.data1 == KSDATAFORMAT_SUBTYPE_IEEE_FLOAT_D1
                        } else {
                            false
                        };
                        let is_pcm16 = !is_float && (wfx.wFormatTag == WAVE_FORMAT_PCM || bits == 16);

                        let init_res = audio_client.Initialize(
                            AUDCLNT_SHAREMODE_SHARED,
                            AUDCLNT_STREAMFLAGS_LOOPBACK,
                            10_000_000,
                            0,
                            mix_ptr,
                            None,
                        );
                        CoTaskMemFree(Some(mix_ptr as *const _));

                        if init_res.is_err() {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        }
                        let Ok(cap_client) = audio_client.GetService::<IAudioCaptureClient>() else {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        };
                        if audio_client.Start().is_err() {
                            std::thread::sleep(std::time::Duration::from_secs(2));
                            return;
                        }

                        let mut mono_16k: Vec<f32> = Vec::with_capacity(2048);
                        let mut resample_phase: f64 = 0.0;
                        let step = (src_rate as f64 / SAMPLE_RATE as f64).clamp(0.5, 24.0);

                        while active_flag.load(Ordering::Relaxed) {
                            std::thread::sleep(std::time::Duration::from_millis(24));

                            let Ok(mut packet_len) = cap_client.GetNextPacketSize() else {
                                // Device invalidated (BT headphones switched/disconnected): break & rebind cleanly!
                                break;
                            };
                            mono_16k.clear();

                            let mut guard_loops = 0u32;
                            while packet_len > 0 && guard_loops < 32 {
                                guard_loops += 1;
                                let mut data_ptr: *mut u8 = std::ptr::null_mut();
                                let mut num_frames: u32 = 0;
                                let mut flags: u32 = 0;
                                if cap_client
                                    .GetBuffer(
                                        &mut data_ptr,
                                        &mut num_frames,
                                        &mut flags,
                                        None,
                                        None,
                                    )
                                    .is_err()
                                {
                                    break;
                                }

                                let frames = num_frames as usize;
                                let silent = (flags & 0x2) != 0
                                    || data_ptr.is_null()
                                    || frames == 0
                                    || frames > 65_536;

                                if !resample_phase.is_finite() || resample_phase < 0.0 {
                                    resample_phase = 0.0;
                                }

                                if silent && frames > 0 && frames <= 65_536 {
                                    let out_count = ((frames as f64) / step).floor().min(8192.0) as usize;
                                    mono_16k.resize(mono_16k.len() + out_count, 0.0);
                                } else if !silent && is_float && bits == 32 {
                                    let base = data_ptr as *const f32;
                                    while (resample_phase as usize) < frames {
                                        let fi = resample_phase as usize;
                                        let mut acc = 0.0f32;
                                        for ch in 0..channels {
                                            let v = std::ptr::read_unaligned(base.add(fi * channels + ch));
                                            if v.is_finite() {
                                                acc += v.clamp(-1.0, 1.0);
                                            }
                                        }
                                        mono_16k.push(acc / channels as f32);
                                        resample_phase += step;
                                    }
                                    resample_phase -= frames as f64;
                                    if !resample_phase.is_finite() || resample_phase < 0.0 {
                                        resample_phase = 0.0;
                                    }
                                } else if !silent && is_pcm16 && bits == 16 {
                                    let base = data_ptr as *const i16;
                                    while (resample_phase as usize) < frames {
                                        let fi = resample_phase as usize;
                                        let mut acc = 0.0f32;
                                        for ch in 0..channels {
                                            let v = std::ptr::read_unaligned(base.add(fi * channels + ch));
                                            acc += v as f32 / 32768.0;
                                        }
                                        mono_16k.push(acc / channels as f32);
                                        resample_phase += step;
                                    }
                                    resample_phase -= frames as f64;
                                    if !resample_phase.is_finite() || resample_phase < 0.0 {
                                        resample_phase = 0.0;
                                    }
                                }

                                let _ = cap_client.ReleaseBuffer(num_frames);
                                packet_len = cap_client.GetNextPacketSize().unwrap_or(0);
                            }

                            if !mono_16k.is_empty() {
                                let now_sec = start_instant.elapsed().as_secs_f64();
                                if let Ok(mut dsp) = dsp_shared.lock() {
                                    dsp.analyze_chunk(&mono_16k, now_sec, true);
                                }
                                let cur_media_pos =
                                    media_pos_shared.lock().map(|g| *g).unwrap_or(0.0);
                                if let Ok(mut ring) = pcm_ring.lock() {
                                    ring.push_f32(&mono_16k, cur_media_pos);
                                }
                            }
                        }

                        let _ = audio_client.Stop();
                    }
                }));

                if iter_res.is_err() {
                    std::thread::sleep(std::time::Duration::from_secs(2));
                }
            }
            #[allow(unreachable_code)]
            if _com_ok {
                unsafe {
                    windows::Win32::System::Com::CoUninitialize();
                }
            }
        })
        .ok();
}
