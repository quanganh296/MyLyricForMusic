"""
Real-time Windows WASAPI Loopback audio analyzer, Remix/Original tempo tracker,
and Pre-Rap / Intro instrumental break-hold synchronization engine for LyricNow.

Zero heavy external dependencies (uses stdlib array/math + existing pycaw/comtypes).
"""

from array import array
from collections import deque
import ctypes
from ctypes import POINTER, c_ubyte, c_uint32, c_uint64
from dataclasses import dataclass
import math
import statistics
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from modules.qt_compat import QThread, Signal

try:
    import comtypes
    from comtypes import GUID, IUnknown, COMMETHOD, CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities
    from pycaw.api.audioclient import IAudioClient
    WASAPI_AVAILABLE = (sys.platform == "win32")
except Exception:
    WASAPI_AVAILABLE = False


if WASAPI_AVAILABLE:
    class _IAudioCaptureClient(IUnknown):
        _iid_ = GUID("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
        _methods_ = (
            COMMETHOD(
                [],
                ctypes.HRESULT,
                "GetBuffer",
                (["out"], POINTER(POINTER(c_ubyte)), "ppData"),
                (["out"], POINTER(c_uint32), "pNumFramesToRead"),
                (["out"], POINTER(c_uint32), "pdwFlags"),
                (["out"], POINTER(c_uint64), "pu64DevicePosition"),
                (["out"], POINTER(c_uint64), "pu64QPCPosition"),
            ),
            COMMETHOD([], ctypes.HRESULT, "ReleaseBuffer", (["in"], c_uint32, "NumFramesRead")),
            COMMETHOD([], ctypes.HRESULT, "GetNextPacketSize", (["out"], POINTER(c_uint32), "pNumFramesInNextPacket")),
        )


_AUDCLNT_SHAREMODE_SHARED = 0
_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x00000002
_WAVE_FORMAT_PCM = 1
_WAVE_FORMAT_IEEE_FLOAT = 3
_WAVE_FORMAT_EXTENSIBLE = 0xFFFE
# SubFormat GUID bytes for KSDATAFORMAT_SUBTYPE_IEEE_FLOAT (first 4 bytes little-endian = 3)
_SUBFORMAT_IEEE_FLOAT_HEAD = b"\x03\x00\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"


@dataclass
class AudioAnalysisSnapshot:
    """Real-time audio telemetry emitted by RealtimeAudioAnalyzer / WasapiLoopbackWorker."""
    timestamp: float = 0.0
    rms: float = 0.0
    bass_energy: float = 0.0
    vocal_energy: float = 0.0
    high_energy: float = 0.0
    vocal_prob: float = 0.0
    has_vocal: bool = False
    is_instrumental_active: bool = False
    audio_active: bool = False
    live_bpm: float = 0.0
    bpm_confidence: float = 0.0
    beat_pulse: float = 0.0
    audio_suggests_remix: bool = False
    status_label: str = "SILENT"  # "SILENT" | "VOCAL" | "BEAT-ONLY" | "MUSIC"


class _BiquadBandpass:
    """Lightweight 2nd-order constant-skirt-gain IIR bandpass filter (RBJ cookbook)."""

    def __init__(self, sample_rate: float, center_hz: float, q: float = 1.0):
        w0 = 2.0 * math.pi * max(10.0, min(sample_rate * 0.45, center_hz)) / max(1000.0, sample_rate)
        cos_w0 = math.cos(w0)
        sin_w0 = math.sin(w0)
        alpha = sin_w0 / (2.0 * max(0.15, q))
        a0 = 1.0 + alpha
        # Peak gain = 1.0 at center frequency
        self.b0 = alpha / a0
        self.b1 = 0.0
        self.b2 = -alpha / a0
        self.a1 = (-2.0 * cos_w0) / a0
        self.a2 = (1.0 - alpha) / a0
        self.x1 = 0.0
        self.x2 = 0.0
        self.y1 = 0.0
        self.y2 = 0.0

    def reset(self) -> None:
        self.x1 = self.x2 = self.y1 = self.y2 = 0.0

    def process_rms_and_zcr(self, samples: Sequence[float]) -> Tuple[float, float]:
        """Processes a mono block and returns (band_rms, band_zero_crossing_rate)."""
        n = len(samples)
        if n == 0:
            return 0.0, 0.0
        b0, b2, a1, a2 = self.b0, self.b2, self.a1, self.a2
        x1, x2, y1, y2 = self.x1, self.x2, self.y1, self.y2
        sq_sum = 0.0
        zc = 0
        prev_pos = (y1 >= 0.0)
        for x0 in samples:
            y0 = b0 * x0 + b2 * x2 - a1 * y1 - a2 * y2
            x2 = x1
            x1 = x0
            y2 = y1
            y1 = y0
            sq_sum += y0 * y0
            cur_pos = (y0 >= 0.0)
            if cur_pos != prev_pos:
                zc += 1
                prev_pos = cur_pos
        self.x1, self.x2, self.y1, self.y2 = x1, x2, y1, y2
        return math.sqrt(sq_sum / n), zc / float(n)


class RealtimeAudioAnalyzer:
    """
    Pure-Python real-time audio analyzer (~8 kHz internal rate, 25ms frames = 40 Hz):
    - Separates Bass/Kick (45-185 Hz), Vocal Formant (320-3100 Hz), and High/Sibilance (3100-3850 Hz)
    - Estimates human singing/rap vocal presence vs instrumental/beat-only breaks
    - Estimates live BPM (72-185 BPM) and EDM/Vinahouse 4-on-the-floor kick strength
    """

    INTERNAL_SR = 8000.0
    FRAME_SAMPLES = 200  # 25 ms at 8000 Hz -> 40 frames/sec
    FRAME_RATE = 40.0

    def __init__(self):
        self._bass_f = _BiquadBandpass(self.INTERNAL_SR, center_hz=100.0, q=0.85)
        self._vocal_low_f = _BiquadBandpass(self.INTERNAL_SR, center_hz=720.0, q=0.95)
        self._vocal_hi_f = _BiquadBandpass(self.INTERNAL_SR, center_hz=1950.0, q=1.05)
        self._high_f = _BiquadBandpass(self.INTERNAL_SR, center_hz=3450.0, q=1.6)
        self._pending: List[float] = []
        self._onset_ring: deque = deque(maxlen=320)      # 8.0s of onset flux at 40 Hz
        self._bass_ring: deque = deque(maxlen=320)       # 8.0s of bass envelope at 40 Hz
        self._rms_ring: deque = deque(maxlen=20)         # 0.5s recent RMS window (bridges inter-kick tails!)
        self._vocal_env_ring: deque = deque(maxlen=28)   # 0.7s vocal envelope for syllable modulation
        self._prev_bass = 0.0
        self._prev_total = 0.0
        self._smooth_vocal_prob = 0.0
        self._has_vocal = False
        self._vocal_on_streak = 0
        self._inst_only_streak = 0
        self._remix_beat_streak = 0
        self._frames_processed = 0
        self._live_bpm = 0.0
        self._bpm_conf = 0.0
        self._beat_pulse = 0.0
        self.last_snapshot = AudioAnalysisSnapshot()

    def reset(self) -> None:
        self._bass_f.reset()
        self._vocal_low_f.reset()
        self._vocal_hi_f.reset()
        self._high_f.reset()
        self._pending.clear()
        self._onset_ring.clear()
        self._bass_ring.clear()
        self._rms_ring.clear()
        self._vocal_env_ring.clear()
        self._prev_bass = 0.0
        self._prev_total = 0.0
        self._smooth_vocal_prob = 0.0
        self._has_vocal = False
        self._vocal_on_streak = 0
        self._inst_only_streak = 0
        self._remix_beat_streak = 0
        self._frames_processed = 0
        self._live_bpm = 0.0
        self._bpm_conf = 0.0
        self._beat_pulse = 0.0
        self.last_snapshot = AudioAnalysisSnapshot()

    def feed_mono_samples(
        self,
        samples: Sequence[float],
        sample_rate: float = 8000.0,
        now_mono: Optional[float] = None,
    ) -> AudioAnalysisSnapshot:
        """Feeds mono float samples (-1..+1) at any sample rate and updates live snapshot."""
        if not samples:
            return self.last_snapshot

        sr = max(4000.0, float(sample_rate or self.INTERNAL_SR))
        step = max(1, int(round(sr / self.INTERNAL_SR)))
        if step == 1:
            self._pending.extend(samples)
        else:
            # Simple boxcar-averaged decimation (low-cost anti-aliasing)
            n = len(samples)
            if step == 2:
                self._pending.extend(
                    0.5 * (samples[i] + samples[i + 1]) for i in range(0, n - 1, 2)
                )
            else:
                inv = 1.0 / step
                self._pending.extend(
                    sum(samples[i:i + step]) * inv for i in range(0, n - step + 1, step)
                )

        ts = time.monotonic() if now_mono is None else float(now_mono)
        while len(self._pending) >= self.FRAME_SAMPLES:
            frame = self._pending[:self.FRAME_SAMPLES]
            del self._pending[:self.FRAME_SAMPLES]
            self._process_frame(frame, ts)
        return self.last_snapshot

    def _estimate_bpm_from_ring(self) -> Tuple[float, float, float]:
        """Estimates tempo (72..185 BPM) & rhythmic pulse via normalized autocorrelation on bass+onset flux."""
        n = len(self._onset_ring)
        if n < 120:  # Need >= 3.0s of audio
            return self._live_bpm, self._bpm_conf, self._beat_pulse

        sig = list(self._onset_ring)
        mean_v = sum(sig) / n
        centered = [v - mean_v for v in sig]
        var = sum(v * v for v in centered)
        if var <= 1e-8:
            return 0.0, 0.0, 0.0

        # Lag bounds at 40 Hz:
        # 185 BPM -> 60*40/185 = 12.97 -> lag 13
        #  72 BPM -> 60*40/72  = 33.33 -> lag 33
        min_lag = 13
        max_lag = min(34, n // 2)
        best_lag = 0
        best_corr = -1.0
        corrs: Dict[int, float] = {}

        for lag in range(min_lag, max_lag + 1):
            acc = 0.0
            limit = n - lag
            for i in range(limit):
                acc += centered[i] * centered[i + lag]
            c = acc / (var * (limit / float(n)))
            corrs[lag] = c
            if c > best_corr:
                best_corr = c
                best_lag = lag

        if best_lag <= 0 or best_corr <= 0.16:
            return self._live_bpm * 0.98 if self._live_bpm > 0 else 0.0, max(0.0, best_corr), 0.0

        # Prefer double-time lag if strong harmonic exists in typical dance/pop range (105..160 BPM)
        if best_lag >= 26:
            half_lag = int(round(best_lag / 2.0))
            if half_lag in corrs and corrs[half_lag] >= best_corr * 0.80:
                best_lag = half_lag
                best_corr = corrs[half_lag]

        # Parabolic interpolation around peak lag for ~0.5 BPM accuracy
        lag_f = float(best_lag)
        c_prev = corrs.get(best_lag - 1, best_corr)
        c_next = corrs.get(best_lag + 1, best_corr)
        denom = c_prev - 2.0 * best_corr + c_next
        if abs(denom) > 1e-6:
            delta = 0.5 * (c_prev - c_next) / denom
            if -0.5 <= delta <= 0.5:
                lag_f += delta

        bpm = (60.0 * self.FRAME_RATE) / max(10.0, lag_f)
        # Normalize octave into musically natural 74..182 BPM band
        while bpm < 74.0:
            bpm *= 2.0
        while bpm > 182.0:
            bpm *= 0.5

        conf = max(0.0, min(1.0, (best_corr - 0.14) / 0.55))

        # Bass punch / kick pulse ratio (high on 4-on-the-floor EDM / Vinahouse remixes!)
        bass_vals = list(self._bass_ring)[-120:]
        b_mean = sum(bass_vals) / max(1, len(bass_vals))
        b_peak = max(bass_vals) if bass_vals else 0.0
        crest = (b_peak / max(1e-5, b_mean)) if b_mean > 0.004 else 0.0
        pulse = max(0.0, min(1.0, conf * min(1.0, max(0.0, (crest - 1.35) / 1.8))))
        return round(bpm, 1), round(conf, 3), round(pulse, 3)

    def _process_frame(self, frame: Sequence[float], ts: float) -> None:
        self._frames_processed += 1
        n = len(frame)
        total_rms = math.sqrt(sum(x * x for x in frame) / max(1, n))

        bass_rms, _ = self._bass_f.process_rms_and_zcr(frame)
        v_low_rms, v_low_zcr = self._vocal_low_f.process_rms_and_zcr(frame)
        v_hi_rms, v_hi_zcr = self._vocal_hi_f.process_rms_and_zcr(frame)
        high_rms, _ = self._high_f.process_rms_and_zcr(frame)

        vocal_rms = math.sqrt(0.55 * v_low_rms * v_low_rms + 0.45 * v_hi_rms * v_hi_rms)
        self._vocal_env_ring.append(vocal_rms)

        # Onset strength for BPM estimation
        bass_flux = max(0.0, bass_rms - self._prev_bass)
        tot_flux = max(0.0, total_rms - self._prev_total)
        onset = bass_flux * 1.4 + tot_flux * 0.5
        self._prev_bass = bass_rms
        self._prev_total = total_rms
        self._onset_ring.append(onset)
        self._bass_ring.append(bass_rms)
        self._rms_ring.append(total_rms)

        recent_rms_peak = max(self._rms_ring) if self._rms_ring else total_rms
        audio_active = (total_rms >= 0.0045) or (recent_rms_peak >= 0.012)
        if not audio_active:
            self._smooth_vocal_prob *= 0.80
            self._has_vocal = False
            self._vocal_on_streak = 0
            self._inst_only_streak = 0
            self.last_snapshot = AudioAnalysisSnapshot(
                timestamp=ts,
                rms=round(total_rms, 5),
                bass_energy=round(bass_rms, 5),
                vocal_energy=round(vocal_rms, 5),
                high_energy=round(high_rms, 5),
                vocal_prob=round(self._smooth_vocal_prob, 3),
                has_vocal=False,
                is_instrumental_active=False,
                audio_active=False,
                live_bpm=self._live_bpm,
                bpm_confidence=self._bpm_conf,
                beat_pulse=self._beat_pulse,
                audio_suggests_remix=False,
                status_label="SILENT",
            )
            return

        # 1. Spectral vocal-band share relative to total & bass energy
        band_sum = bass_rms + vocal_rms + high_rms + 1e-6
        vocal_share = vocal_rms / band_sum
        vocal_vs_bass = vocal_rms / (bass_rms + 0.004)
        # Dual formant balance: human singing/rap excites BOTH 500-1000 Hz AND 1400-2800 Hz
        formant_balance = min(v_low_rms, v_hi_rms) / max(1e-5, max(v_low_rms, v_hi_rms))

        # 2. Syllable-rate modulation index over ~0.7s window (vocals/rap modulate at 3-8 Hz; flat synth/bass don't)
        mod_score = 0.0
        if len(self._vocal_env_ring) >= 10:
            v_list = list(self._vocal_env_ring)
            v_mean = sum(v_list) / len(v_list)
            if v_mean > 0.0025:
                v_std = math.sqrt(sum((x - v_mean) ** 2 for x in v_list) / len(v_list))
                cv = v_std / v_mean
                # Sweet spot for human syllables/rap cadence: CV in 0.14..0.85
                mod_score = max(0.0, min(1.0, (cv - 0.08) / 0.35))

        # 3. Vocal-band ZCR sanity (human voice sits in 0.08..0.48 of 8 kHz Nyquist)
        zcr_ok = 1.0 if (0.06 <= v_low_zcr <= 0.45 and 0.18 <= v_hi_zcr <= 0.72) else 0.35

        # Combined calibrated frame vocal likelihood (0.0 .. 1.0)
        share_term = max(0.0, min(1.0, (vocal_share - 0.24) / 0.34))
        ratio_term = max(0.0, min(1.0, (vocal_vs_bass - 0.36) / 0.75))
        formant_term = max(0.0, min(1.0, (formant_balance - 0.12) / 0.48))
        raw_prob = (
            0.40 * share_term
            + 0.24 * ratio_term
            + 0.20 * mod_score
            + 0.16 * formant_term
        ) * zcr_ok

        # Fast attack when singing enters, moderate smoothing to avoid syllable dropouts
        alpha = 0.32 if raw_prob > self._smooth_vocal_prob else 0.18
        self._smooth_vocal_prob = (1.0 - alpha) * self._smooth_vocal_prob + alpha * raw_prob

        # Hysteresis state transition
        if not self._has_vocal:
            if self._smooth_vocal_prob >= 0.44:
                self._vocal_on_streak += 1
                if self._vocal_on_streak >= 4:  # >= 100ms sustained vocal
                    self._has_vocal = True
                    self._inst_only_streak = 0
            else:
                self._vocal_on_streak = 0
                if self._smooth_vocal_prob <= 0.32:
                    self._inst_only_streak += 1
        else:
            if self._smooth_vocal_prob <= 0.28:
                self._inst_only_streak += 1
                if self._inst_only_streak >= 10:  # >= 250ms clean drop to instrumental
                    self._has_vocal = False
                    self._vocal_on_streak = 0
            else:
                self._inst_only_streak = 0

        is_inst_active = (not self._has_vocal) and (self._inst_only_streak >= 5) and (recent_rms_peak >= 0.008)

        # Update BPM every 16 frames (~0.4s) to keep CPU negligible
        if self._frames_processed % 16 == 0:
            bpm, conf, pulse = self._estimate_bpm_from_ring()
            if bpm > 0.0 and conf >= 0.22:
                if self._live_bpm <= 0.0:
                    self._live_bpm = bpm
                else:
                    # Smooth BPM jitter unless clear octave/track shift
                    if abs(bpm - self._live_bpm) <= 12.0:
                        self._live_bpm = round(0.75 * self._live_bpm + 0.25 * bpm, 1)
                    else:
                        self._live_bpm = bpm
                self._bpm_conf = conf
                self._beat_pulse = pulse
            else:
                self._bpm_conf = round(self._bpm_conf * 0.92, 3)

            # High-energy periodic 4-on-the-floor beat >= 126 BPM strongly signals Vinahouse/EDM Remix
            if self._live_bpm >= 126.0 and self._bpm_conf >= 0.42 and self._beat_pulse >= 0.30:
                self._remix_beat_streak = min(20, self._remix_beat_streak + 1)
            else:
                self._remix_beat_streak = max(0, self._remix_beat_streak - 1)

        suggests_remix = self._remix_beat_streak >= 4
        status_lbl = "VOCAL" if self._has_vocal else ("BEAT-ONLY" if is_inst_active else "MUSIC")

        self.last_snapshot = AudioAnalysisSnapshot(
            timestamp=ts,
            rms=round(total_rms, 5),
            bass_energy=round(bass_rms, 5),
            vocal_energy=round(vocal_rms, 5),
            high_energy=round(high_rms, 5),
            vocal_prob=round(self._smooth_vocal_prob, 3),
            has_vocal=self._has_vocal,
            is_instrumental_active=is_inst_active,
            audio_active=True,
            live_bpm=self._live_bpm,
            bpm_confidence=self._bpm_conf,
            beat_pulse=self._beat_pulse,
            audio_suggests_remix=suggests_remix,
            status_label=status_lbl,
        )


def detect_instrumental_breaks(lines: Sequence[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    """
    Analyzes synced LRC lines to locate:
    - 'intro': instrumental intro before lines[0] (when t0 >= 3.0s)
    - 'pre_rap_break': instrumental beat-drop right before a dense/rapid rap verse (gap >= 5.0s)
    - 'interlude': general long instrumental break between verses/choruses (gap >= 6.8s)
    Returns {target_line_idx: {kind, break_start, expected_reentry, gap}}.
    """
    breaks: Dict[int, Dict[str, Any]] = {}
    if not lines:
        return breaks

    t0 = float(lines[0].get("time", 0.0) or 0.0)
    if t0 >= 3.0:
        breaks[0] = {
            "kind": "intro",
            "break_start": 0.0,
            "expected_reentry": t0,
            "gap": t0,
        }

    n = len(lines)
    for i in range(1, n):
        prev_t = float(lines[i - 1].get("time", 0.0) or 0.0)
        cur_t = float(lines[i].get("time", 0.0) or 0.0)
        gap = cur_t - prev_t
        if gap < 5.0:
            continue

        # Check if upcoming 3..4 lines look like a fast/dense rap verse
        upcoming_end = min(n, i + 4)
        upcoming_spans = [
            float(lines[k].get("time", 0.0) or 0.0) - float(lines[k - 1].get("time", 0.0) or 0.0)
            for k in range(i + 1, upcoming_end)
            if (float(lines[k].get("time", 0.0) or 0.0) - float(lines[k - 1].get("time", 0.0) or 0.0)) > 0.2
        ]
        upcoming_words = [
            len((lines[k].get("text") or "").split())
            for k in range(i, upcoming_end)
        ]
        upcoming_chars = [
            len((lines[k].get("text") or "").strip())
            for k in range(i, upcoming_end)
        ]
        avg_span = (sum(upcoming_spans) / len(upcoming_spans)) if upcoming_spans else 4.0
        avg_words = (sum(upcoming_words) / len(upcoming_words)) if upcoming_words else 0.0
        avg_chars = (sum(upcoming_chars) / len(upcoming_chars)) if upcoming_chars else 0.0
        is_rap_like = (avg_span <= 2.9 and (avg_words >= 6.0 or avg_chars >= 26.0))

        if is_rap_like or gap >= 6.8:
            prev_txt = str(lines[i - 1].get("text") or "").strip()
            # Estimate when the previous line finished being sung so interlude starts cleanly after it
            est_prev_sung_dur = max(2.6, min(5.4, len(prev_txt) * 0.11 + 1.2))
            break_start = min(cur_t - 1.8, prev_t + est_prev_sung_dur)
            if break_start < cur_t - 1.2:
                breaks[i] = {
                    "kind": "pre_rap_break" if is_rap_like else "interlude",
                    "break_start": round(break_start, 2),
                    "expected_reentry": round(cur_t, 2),
                    "gap": round(gap, 2),
                }

    return breaks


def fit_tempo_from_anchors(anchors: Sequence[Tuple[float, float]]) -> Optional[Tuple[float, float, float]]:
    """
    Fits linear mapping `lrc_t = anchor_lrc + (video_t - anchor_pos) * tempo_scale`
    from 2+ matched (video_t, lrc_t) pairs using robust pairwise median slope (Theil-Sen).
    Returns (tempo_scale, anchor_pos, anchor_lrc) or None if insufficient spread.
    """
    pts = [(float(v), float(l)) for v, l in (anchors or []) if v >= 0.0 and l >= 0.0]
    if len(pts) < 2:
        if len(pts) == 1:
            return 1.0, pts[0][0], pts[0][1]
        return None
    pts.sort(key=lambda x: x[0])

    slopes: List[float] = []
    for i in range(len(pts)):
        for j in range(i + 1, len(pts)):
            dv = pts[j][0] - pts[i][0]
            dl = pts[j][1] - pts[i][1]
            if dv >= 3.0 and dl > 0.0:
                s = dl / dv
                if 0.65 <= s <= 1.50:
                    slopes.append(s)

    if not slopes:
        return 1.0, pts[0][0], pts[0][1]

    tempo = round(max(0.65, min(1.50, float(statistics.median(slopes)))), 3)
    # Anchor at median residual so a single outlier caption never shifts the whole track
    offsets = [l - v * tempo for v, l in pts]
    med_off = float(statistics.median(offsets))
    # Represent as anchor_pos = 0, anchor_lrc = med_off (or anchored at pts[0][0])
    a_pos = pts[0][0]
    a_lrc = round(a_pos * tempo + med_off, 3)
    return tempo, round(a_pos, 3), a_lrc


def estimate_initial_remix_params(
    version_kind: str,
    track_duration: float = 0.0,
    orig_duration: float = 0.0,
    explicit_tempo_scale: Optional[float] = None,
    caption_anchors: Optional[Sequence[Tuple[float, float]]] = None,
    saved_tempo_scale: Optional[float] = None,
) -> Tuple[float, float, float]:
    """
    Computes initial (tempo_scale, anchor_pos, anchor_lrc) cleanly for Original vs Remix/Speed-Up/Slowed.
    - 'original' ALWAYS defaults to (1.0, 0.0, 0.0) unless user saved an explicit override.
    - 'speed_up' / 'slowed' compute exact uniform time-stretch from explicit tag or orig_dur / track_dur.
    - 'remix' uses matched caption anchors when available, otherwise safe remix tempo estimation
      (never slowing down a Vinahouse/EDM remix just because it has a longer DJ outro!).
    """
    vk = (version_kind or "original").strip().lower()
    if saved_tempo_scale is not None and 0.65 <= float(saved_tempo_scale) <= 1.50:
        if caption_anchors:
            fitted = fit_tempo_from_anchors(caption_anchors)
            if fitted:
                return round(float(saved_tempo_scale), 3), fitted[1], fitted[2]
        return round(float(saved_tempo_scale), 3), 0.0, 0.0

    if caption_anchors:
        fitted = fit_tempo_from_anchors(caption_anchors)
        if fitted:
            t_sc, a_pos, a_lrc = fitted
            if vk == "original" and abs(t_sc - 1.0) <= 0.03:
                t_sc = 1.0
            return t_sc, a_pos, a_lrc

    if vk == "original":
        return 1.0, 0.0, 0.0

    if explicit_tempo_scale is not None and 0.65 <= float(explicit_tempo_scale) <= 1.50:
        return round(float(explicit_tempo_scale), 3), 0.0, 0.0

    t_dur = float(track_duration or 0.0)
    o_dur = float(orig_duration or 0.0)
    ratio = (o_dur / t_dur) if (t_dur > 35.0 and o_dur > 35.0) else 0.0

    if vk == "speed_up":
        if 1.03 <= ratio <= 1.45:
            return round(ratio, 3), 0.0, 0.0
        return 1.15, 0.0, 0.0

    if vk == "slowed":
        if 0.65 <= ratio <= 0.97:
            return round(ratio, 3), 0.0, 0.0
        return 0.85, 0.0, 0.0

    # vk == "remix": Vinahouse/EDM/Cukak remixes are usually 1.05x..1.25x faster.
    # If the remix duration is shorter than original (uniform speedup), use ratio;
    # if longer (extra DJ intro/beat drops/outro), NEVER slow below 1.00x -> start at smart 1.08x!
    if 1.03 <= ratio <= 1.32:
        return round(ratio, 3), 0.0, 0.0
    if 0.96 <= ratio < 1.03:
        return 1.04, 0.0, 0.0
    return 1.08, 0.0, 0.0


class RemixSyncEngine:
    """
    Unified tempo-adaptive & vocal-break-aware synchronization engine.
    - Tracks Original (1.00x) vs Remix / Speed-Up / Slowed automatically per song,
      always resetting back to Original (1.00x) whenever an original song starts.
    - Holds lyrics on '... (Nhạc dạo đầu) ...' / '... (Nhạc đệm) ...' during extended intros
      and pre-rap instrumental beat drops until live vocals actually enter!
    - Learns exact remix tempo from two Prev/Next line taps when user manually nudges twice.
    """

    def __init__(self):
        self.user_mode_override: str = "auto"  # "auto" | "original" | "remix"
        self.detected_kind: str = "original"   # "original" | "remix" | "speed_up" | "slowed"
        self.tempo_scale: float = 1.0
        self.anchor_pos: float = 0.0
        self.anchor_lrc: float = 0.0
        self.dynamic_break_shift: float = 0.0
        self.orig_duration: float = 0.0
        self.track_duration: float = 0.0
        self.breaks: Dict[int, Dict[str, Any]] = {}
        self.audio_bpm_promoted_remix: bool = False

        # Live instrumental break-hold state
        self.hold_active: bool = False
        self.hold_kind: str = ""
        self.hold_target_idx: int = -1
        self.hold_trigger_pos: float = 0.0
        self.hold_base_lyric_time: float = 0.0
        self._hold_vocal_confirm_since: float = 0.0
        self._released_break_indices: set = set()
        self._intro_early_vocal_since: float = 0.0

        # Two-tap user tempo learning
        self._tap_history: List[Tuple[float, float]] = []

    def reset_for_new_track(self) -> None:
        """Resets completely back to Original 1.00x timing on every track switch."""
        self.user_mode_override = "auto"
        self.detected_kind = "original"
        self.tempo_scale = 1.0
        self.anchor_pos = 0.0
        self.anchor_lrc = 0.0
        self.dynamic_break_shift = 0.0
        self.orig_duration = 0.0
        self.track_duration = 0.0
        self.breaks = {}
        self.audio_bpm_promoted_remix = False
        self._clear_hold_state()
        self._released_break_indices.clear()
        self._intro_early_vocal_since = 0.0
        self._tap_history.clear()

    def _clear_hold_state(self) -> None:
        self.hold_active = False
        self.hold_kind = ""
        self.hold_target_idx = -1
        self.hold_trigger_pos = 0.0
        self.hold_base_lyric_time = 0.0
        self._hold_vocal_confirm_since = 0.0

    def on_seek(self) -> None:
        """Clears transient hold state on manual seeks so lyrics never stall after scrubbing."""
        self._clear_hold_state()
        self._released_break_indices.clear()
        self._intro_early_vocal_since = 0.0

    def configure_for_lyrics(
        self,
        lines: Sequence[Dict[str, Any]],
        version_kind: str = "original",
        track_duration: float = 0.0,
        orig_duration: float = 0.0,
        explicit_tempo_scale: Optional[float] = None,
        caption_anchors: Optional[Sequence[Tuple[float, float]]] = None,
        saved_tempo_scale: Optional[float] = None,
        auto_remix_enabled: bool = True,
    ) -> None:
        self.breaks = detect_instrumental_breaks(lines)
        self.orig_duration = float(orig_duration or 0.0)
        self.track_duration = float(track_duration or 0.0)
        self._clear_hold_state()
        self._released_break_indices.clear()
        self._intro_early_vocal_since = 0.0

        eff_kind = (version_kind or "original").strip().lower()
        if self.user_mode_override == "original":
            eff_kind = "original"
        elif self.user_mode_override == "remix" and eff_kind == "original":
            eff_kind = "remix"
        self.detected_kind = eff_kind

        if not auto_remix_enabled and self.user_mode_override != "remix" and saved_tempo_scale is None:
            self.tempo_scale = 1.0
            self.anchor_pos = 0.0
            self.anchor_lrc = 0.0
            return

        t_sc, a_pos, a_lrc = estimate_initial_remix_params(
            version_kind=eff_kind,
            track_duration=self.track_duration,
            orig_duration=self.orig_duration,
            explicit_tempo_scale=explicit_tempo_scale,
            caption_anchors=caption_anchors,
            saved_tempo_scale=saved_tempo_scale,
        )
        self.tempo_scale = t_sc
        self.anchor_pos = a_pos
        self.anchor_lrc = a_lrc
        self.dynamic_break_shift = 0.0

    def set_mode_override(self, mode: str, local_pos: float = 0.0) -> None:
        """Allows user to explicitly force 'auto' | 'original' (1.00x) | 'remix' while keeping smooth continuity."""
        norm = (mode or "auto").strip().lower()
        if norm not in ("auto", "original", "remix"):
            norm = "auto"
        cur_lrc = self.map_position_to_lyric_time(local_pos, 0.0, 0)
        self.user_mode_override = norm
        if norm == "original":
            self.detected_kind = "original"
            self.tempo_scale = 1.0
            self.anchor_pos = 0.0
            self.anchor_lrc = 0.0
            self.dynamic_break_shift = 0.0
            self._clear_hold_state()
        elif norm == "remix":
            if self.detected_kind == "original":
                self.detected_kind = "remix"
            t_sc, _, _ = estimate_initial_remix_params(
                version_kind="remix",
                track_duration=self.track_duration,
                orig_duration=self.orig_duration,
            )
            self.tempo_scale = t_sc
            self.anchor_pos = float(local_pos)
            self.anchor_lrc = float(cur_lrc)
            self.dynamic_break_shift = 0.0
        else:
            # Back to auto: re-evaluate cleanly from current detected_kind
            t_sc, a_pos, a_lrc = estimate_initial_remix_params(
                version_kind=self.detected_kind,
                track_duration=self.track_duration,
                orig_duration=self.orig_duration,
            )
            self.tempo_scale = t_sc
            self.anchor_pos = a_pos
            self.anchor_lrc = a_lrc
            self.dynamic_break_shift = 0.0

    def adjust_tempo_scale(self, delta: float, local_pos: float = 0.0) -> float:
        """Adjusts tempo_scale around current playback position without jumping the current line."""
        cur_lrc = self.map_position_to_lyric_time(local_pos, 0.0, 0)
        new_sc = round(max(0.65, min(1.50, self.tempo_scale + float(delta))), 3)
        self.anchor_pos = float(local_pos)
        self.anchor_lrc = float(cur_lrc)
        self.dynamic_break_shift = 0.0
        self.tempo_scale = new_sc
        return new_sc

    def record_manual_sync_tap(self, local_pos: float, target_lrc_time: float) -> Optional[float]:
        """
        Records a user Prev/Next lyric sync tap. During a Remix/Speed-Up/Slowed track,
        two taps separated by >= 12s automatically compute and lock the exact tempo_scale!
        """
        pos = float(local_pos)
        lrc = float(target_lrc_time)
        self._clear_hold_state()
        self._tap_history.append((pos, lrc))
        if len(self._tap_history) > 6:
            self._tap_history = self._tap_history[-6:]

        if self.detected_kind == "original" and self.user_mode_override != "remix":
            return None

        # Find earliest tap at least 12s before current tap
        for prev_pos, prev_lrc in self._tap_history[:-1]:
            dp = pos - prev_pos
            dl = lrc - prev_lrc
            if dp >= 12.0 and dl >= 8.0:
                est = dl / dp
                if 0.72 <= est <= 1.45:
                    self.tempo_scale = round(est, 3)
                    self.anchor_pos = pos
                    self.anchor_lrc = lrc
                    self.dynamic_break_shift = 0.0
                    return self.tempo_scale
        return None

    def maybe_adapt_from_audio_bpm(
        self,
        audio_snap: Optional[AudioAnalysisSnapshot],
        local_pos: float,
        auto_remix_enabled: bool = True,
    ) -> bool:
        """
        Detects an unlabeled Remix purely from live WASAPI audio when:
        - Auto remix sync is ON and user didn't force Original
        - Live audio shows a confident 4-on-the-floor fast remix beat (>= 126 BPM)
        - Playing track duration differs meaningfully (> 8s) from standard original LRC duration
        Returns True if track was promoted to Remix mode.
        """
        if (
            not auto_remix_enabled
            or self.user_mode_override == "original"
            or self.detected_kind != "original"
            or self.audio_bpm_promoted_remix
            or audio_snap is None
            or not audio_snap.audio_suggests_remix
        ):
            return False

        # Require duration divergence from original LRC so a fast original pop/EDM song (same duration!) is NEVER misclassified!
        if self.track_duration > 35.0 and self.orig_duration > 35.0:
            dur_diff = abs(self.track_duration - self.orig_duration)
            if dur_diff < 8.0:
                return False
        else:
            return False

        cur_lrc = self.map_position_to_lyric_time(local_pos, 0.0, 0)
        self.detected_kind = "remix"
        self.audio_bpm_promoted_remix = True
        t_sc, _, _ = estimate_initial_remix_params(
            version_kind="remix",
            track_duration=self.track_duration,
            orig_duration=self.orig_duration,
        )
        self.tempo_scale = t_sc
        self.anchor_pos = float(local_pos)
        self.anchor_lrc = float(cur_lrc)
        self.dynamic_break_shift = 0.0
        return True

    def map_position_to_lyric_time(
        self,
        local_pos: float,
        track_offset_sec: float = 0.0,
        device_offset_ms: int = 0,
    ) -> float:
        """Maps real playback seconds -> original LRC seconds using tempo_scale, anchor & break shift."""
        mapped = self.anchor_lrc + (float(local_pos) - self.anchor_pos) * self.tempo_scale
        return mapped + self.dynamic_break_shift + float(track_offset_sec) + (float(device_offset_ms) / 1000.0)

    def evaluate_break_hold(
        self,
        local_pos: float,
        lyric_time: float,
        line_times: Sequence[float],
        base_active_idx: int,
        lookahead_sec: float,
        audio_snap: Optional[AudioAnalysisSnapshot],
        enable_audio_hold: bool = True,
        now_mono: Optional[float] = None,
    ) -> Tuple[int, float, Optional[str]]:
        """
        Evaluates structural instrumental breaks and live WASAPI vocal-entry gating:
        - Holds at Intro ('... (Nhạc dạo đầu) ...') or Pre-Rap / Interlude Break ('... (Nhạc đệm) ...')
          when the LRC expects vocals to start but the live audio is STILL pure instrumental/beat-only!
        - Releases the instant vocals enter and shifts `dynamic_break_shift` so the rap/verse stays locked.
        - Also detects clean structural instrumental breaks (between finished line and upcoming rap/verse)
          so the UI shows '... (Nhạc đệm) ...' instead of freezing on the stale previous line.

        Returns: (effective_active_idx, effective_lyric_time, break_placeholder_kind_or_None)
          where break_placeholder_kind in (None, "intro", "interlude")
        """
        if not line_times:
            return base_active_idx, lyric_time, None

        now_m = time.monotonic() if now_mono is None else float(now_mono)
        is_remix = (self.detected_kind != "original")
        max_hold_sec = 22.0 if is_remix else 14.0

        # 1. If a live audio break-hold is currently engaged, check vocal re-entry or safety timeout
        if self.hold_active:
            elapsed_hold = max(0.0, float(local_pos) - self.hold_trigger_pos)
            # If user scrubbed backward before the break, abort hold cleanly
            if float(local_pos) < self.hold_trigger_pos - 1.5:
                self._clear_hold_state()
            else:
                vocal_entered = False
                if not enable_audio_hold or audio_snap is None or not audio_snap.audio_active:
                    # Audio unavailable/muted -> release immediately without adding fake shift
                    self._released_break_indices.add(self.hold_target_idx)
                    self._clear_hold_state()
                    return base_active_idx, lyric_time, None

                if audio_snap.has_vocal:
                    if self._hold_vocal_confirm_since <= 0.0:
                        self._hold_vocal_confirm_since = now_m
                    if (now_m - self._hold_vocal_confirm_since) >= 0.12:
                        vocal_entered = True
                else:
                    self._hold_vocal_confirm_since = 0.0

                if vocal_entered or elapsed_hold >= max_hold_sec:
                    if vocal_entered and elapsed_hold > 0.15:
                        # Lock the vocal entry right onto the target line timestamp!
                        self.dynamic_break_shift -= elapsed_hold * self.tempo_scale
                    target_idx = self.hold_target_idx
                    self._released_break_indices.add(target_idx)
                    self._clear_hold_state()
                    new_lrc_t = float(line_times[target_idx]) if 0 <= target_idx < len(line_times) else lyric_time
                    return target_idx, new_lrc_t, None

                # Still pure instrumental/beat-only -> KEEP HOLDING on Intro / Interlude!
                placeholder = "intro" if self.hold_target_idx == 0 else "interlude"
                held_idx = -1 if self.hold_target_idx == 0 else (self.hold_target_idx - 1)
                return held_idx, self.hold_base_lyric_time, placeholder

        # 2. Check if we are just crossing into a marked Intro / Pre-Rap Break / Interlude re-entry point
        if enable_audio_hold and audio_snap is not None and audio_snap.audio_active and self.breaks:
            for target_idx, binfo in self.breaks.items():
                if target_idx in self._released_break_indices:
                    continue
                if target_idx < 0 or target_idx >= len(line_times):
                    continue
                reentry_t = float(binfo["expected_reentry"])
                # Trigger hold right as playback reaches the expected vocal entry while ONLY instrumental plays!
                crossing_window = (reentry_t - lookahead_sec - 0.15) <= lyric_time <= (reentry_t + 1.8)
                if crossing_window and audio_snap.is_instrumental_active and not audio_snap.has_vocal:
                    self.hold_active = True
                    self.hold_kind = str(binfo.get("kind") or "interlude")
                    self.hold_target_idx = target_idx
                    self.hold_trigger_pos = float(local_pos)
                    self.hold_base_lyric_time = max(0.0, reentry_t - 0.15)
                    self._hold_vocal_confirm_since = 0.0
                    placeholder = "intro" if target_idx == 0 else "interlude"
                    held_idx = -1 if target_idx == 0 else (target_idx - 1)
                    return held_idx, self.hold_base_lyric_time, placeholder

        # 3. Structural instrumental break display (works even without audio loopback!):
        #    When inside a long pre-rap / interlude gap after previous line finished singing,
        #    show '... (Nhạc đệm) ...' while previewing the upcoming rap/verse line in Next!
        if base_active_idx >= 0 and (base_active_idx + 1) in self.breaks:
            binfo = self.breaks[base_active_idx + 1]
            b_start = float(binfo["break_start"])
            b_end = float(binfo["expected_reentry"]) - lookahead_sec
            if b_start <= lyric_time < b_end:
                return base_active_idx, lyric_time, "interlude"

        return base_active_idx, lyric_time, None

    def format_mode_badge(self) -> str:
        """Compact telemetry string for Debug HUD and menus."""
        if self.detected_kind == "original" and abs(self.tempo_scale - 1.0) < 0.005:
            return "Original (1.00x)"
        label_map = {
            "remix": "Remix",
            "speed_up": "SpeedUp",
            "slowed": "Slowed",
            "original": "Original",
        }
        lbl = label_map.get(self.detected_kind, self.detected_kind)
        return f"{lbl} ({self.tempo_scale:.2f}x)"


class WasapiLoopbackWorker(QThread):
    """
    Lightweight native Windows WASAPI loopback audio listener thread.
    Captures live system playback audio (no mic needed, zero external binaries),
    automatically rebinds on speaker <-> Bluetooth device switch, and sleeps at 0% CPU when paused/idle.
    """
    analysis_updated = Signal(object)  # AudioAnalysisSnapshot

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = True
        self._active = False
        self._reset_requested = False
        self.analyzer = RealtimeAudioAnalyzer()

    def set_active(self, active: bool) -> None:
        self._active = bool(active)

    def request_reset(self) -> None:
        self._reset_requested = True

    def stop(self) -> None:
        self._running = False
        self._active = False

    @staticmethod
    def _is_ieee_float_format(fmt_ptr) -> bool:
        fmt = fmt_ptr.contents
        tag = int(fmt.wFormatTag)
        if tag == _WAVE_FORMAT_IEEE_FLOAT:
            return True
        if tag == _WAVE_FORMAT_PCM:
            return False
        if tag == _WAVE_FORMAT_EXTENSIBLE:
            try:
                # SubFormat GUID starts at byte offset 24 inside WAVEFORMATEXTENSIBLE
                raw_sub = ctypes.string_at(ctypes.addressof(fmt) + 24, 16)
                return raw_sub == _SUBFORMAT_IEEE_FLOAT_HEAD
            except Exception:
                return int(fmt.wBitsPerSample) == 32
        return False

    @staticmethod
    def _decode_packet_mono(data_ptr, n_frames: int, channels: int, bits: int, is_float: bool) -> List[float]:
        if n_frames <= 0 or channels <= 0:
            return []
        bytes_per_sample = max(1, bits // 8)
        n_bytes = n_frames * channels * bytes_per_sample
        raw = ctypes.string_at(data_ptr, n_bytes)
        if is_float and bits == 32:
            arr = array("f")
            arr.frombytes(raw)
            if channels == 1:
                return list(arr)
            if channels == 2:
                return [0.5 * (arr[i] + arr[i + 1]) for i in range(0, len(arr) - 1, 2)]
            return [arr[i] for i in range(0, len(arr), channels)]
        if (not is_float) and bits == 16:
            arr = array("h")
            arr.frombytes(raw)
            inv = 1.0 / 32768.0
            if channels == 1:
                return [x * inv for x in arr]
            if channels == 2:
                return [0.5 * (arr[i] + arr[i + 1]) * inv for i in range(0, len(arr) - 1, 2)]
            return [arr[i] * inv for i in range(0, len(arr), channels)]
        return []

    def run(self) -> None:
        if not WASAPI_AVAILABLE:
            return
        try:
            comtypes.CoInitialize()
        except Exception:
            return

        client = None
        cap = None
        fmt_ptr = None
        cur_dev_id = None
        sr = 48000.0
        channels = 2
        bits = 32
        is_float = True
        last_dev_check = 0.0
        last_emit = 0.0

        def _teardown():
            nonlocal client, cap, fmt_ptr, cur_dev_id
            if client is not None:
                try:
                    client.Stop()
                except Exception:
                    pass
            cap = None
            client = None
            if fmt_ptr is not None:
                try:
                    ctypes.windll.ole32.CoTaskMemFree(fmt_ptr)
                except Exception:
                    pass
                fmt_ptr = None
            cur_dev_id = None

        try:
            enum = AudioUtilities.GetDeviceEnumerator()
        except Exception:
            enum = None

        try:
            while self._running:
                if self._reset_requested:
                    self._reset_requested = False
                    self.analyzer.reset()
                    self.analysis_updated.emit(self.analyzer.last_snapshot)

                if not self._active:
                    if client is not None:
                        _teardown()
                    self.msleep(120)
                    continue

                now_m = time.monotonic()
                # Check for default playback device switch every ~1.5s
                if client is None or (now_m - last_dev_check) >= 1.5:
                    last_dev_check = now_m
                    try:
                        if enum is None:
                            enum = AudioUtilities.GetDeviceEnumerator()
                        dev = enum.GetDefaultAudioEndpoint(0, 1)
                        dev_id = dev.GetId() if dev else None
                        if dev and dev_id != cur_dev_id:
                            _teardown()
                            iface = dev.Activate(IAudioClient._iid_, CLSCTX_ALL, None)
                            c = iface.QueryInterface(IAudioClient)
                            fp = c.GetMixFormat()
                            f_obj = fp.contents
                            c.Initialize(_AUDCLNT_SHAREMODE_SHARED, _AUDCLNT_STREAMFLAGS_LOOPBACK, 1000000, 0, fp, None)
                            cap_unk = c.GetService(_IAudioCaptureClient._iid_)
                            cc = cap_unk.QueryInterface(_IAudioCaptureClient)
                            c.Start()
                            client = c
                            cap = cc
                            fmt_ptr = fp
                            cur_dev_id = dev_id
                            sr = float(f_obj.nSamplesPerSec or 48000)
                            channels = int(f_obj.nChannels or 2)
                            bits = int(f_obj.wBitsPerSample or 32)
                            is_float = self._is_ieee_float_format(fp)
                    except Exception:
                        _teardown()
                        self.msleep(350)
                        continue

                if cap is None:
                    self.msleep(100)
                    continue

                try:
                    pkt = cap.GetNextPacketSize()
                    processed_any = False
                    while pkt > 0 and self._running and self._active:
                        data_ptr, n_frames, flags, _dev_pos, _qpc_pos = cap.GetBuffer()
                        try:
                            if flags & _AUDCLNT_BUFFERFLAGS_SILENT:
                                mono = [0.0] * max(1, int(n_frames * (self.analyzer.INTERNAL_SR / max(8000.0, sr))))
                                self.analyzer.feed_mono_samples(mono, sample_rate=self.analyzer.INTERNAL_SR, now_mono=now_m)
                            else:
                                mono = self._decode_packet_mono(data_ptr, int(n_frames), channels, bits, is_float)
                                if mono:
                                    self.analyzer.feed_mono_samples(mono, sample_rate=sr, now_mono=now_m)
                            processed_any = True
                        finally:
                            cap.ReleaseBuffer(n_frames)
                        pkt = cap.GetNextPacketSize()

                    if processed_any and (now_m - last_emit) >= 0.08:
                        last_emit = now_m
                        self.analysis_updated.emit(self.analyzer.last_snapshot)
                except Exception:
                    # Endpoint invalidated (e.g., headphone unplugged) -> cleanly rebind on next cycle
                    _teardown()
                    self.msleep(250)
                    continue

                self.msleep(20)
        finally:
            _teardown()
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
