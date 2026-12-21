import bisect
import ctypes
from ctypes import wintypes
import os
import random
import sys
import time
from typing import Dict, List, Optional
import requests
from modules.qt_compat import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QFrame, QMenu, Qt, QPoint,
    QTimer, Signal, QThread, QPropertyAnimation, QEasingCurve,
    QColor, QFont, QFontMetrics, QCursor, QSizeGrip, QSlider, QIcon,
    QPainter, QPainterPath, QPen, QPixmap, QRectF, QRect, QSize, QSizePolicy,
    QUrl, QMediaPlayer, QAudioOutput, MULTIMEDIA_AVAILABLE, QKeySequence, QShortcut
)
from modules.icon_factory import IconFactory
try:
    from PyQt6.QtCore import QAbstractNativeEventFilter, QEvent
except ImportError:
    from PySide6.QtCore import QAbstractNativeEventFilter, QEvent


_WM_ENTERSIZEMOVE = 0x0231
_WM_EXITSIZEMOVE = 0x0232
_WM_HOTKEY = 0x0312
_MOD_ALT = 0x0001
_MOD_CONTROL = 0x0002
_MOD_SHIFT = 0x0004
_MOD_NOREPEAT = 0x4000
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_VK_DOWN = 0x28
_VK_G = 0x47
_HK_OFFSET_MINUS = 101   # Ctrl+Alt+Shift+Left  (-50ms, conflict-free with Intel GPU & AltGr)
_HK_OFFSET_PLUS = 102    # Ctrl+Alt+Shift+Right (+50ms, conflict-free with Intel GPU & AltGr)
_HK_OFFSET_RESET = 103   # Ctrl+Alt+Shift+Down  (reset 0ms, conflict-free with AltGr)
_HK_GHOST_TOGGLE = 104   # Ctrl+Alt+Shift+G     (toggle Ghost Mode click-through lock)


UI_PRESETS: Dict[str, Dict] = {
    "minimal": {
        "ui_preset": "minimal",
        "display_mode": 2,
        "line_mode": 0,
        "always_show_controls": False,
        "bg_opacity": 0.68,
        "acrylic_enabled": True,
        "acrylic_tint_alpha": 0.52,
        "dock_mode": "off",
        "enable_translation": False,
    },
    "standard": {
        "ui_preset": "standard",
        "display_mode": 2,
        "line_mode": 1,
        "always_show_controls": False,
        "bg_opacity": 0.78,
        "acrylic_enabled": True,
        "acrylic_tint_alpha": 0.58,
        "dock_mode": "off",
        "enable_translation": True,
    },
    "full": {
        "ui_preset": "full",
        "display_mode": 1,
        "line_mode": 2,
        "always_show_controls": True,
        "bg_opacity": 0.88,
        "acrylic_enabled": True,
        "acrylic_tint_alpha": 0.62,
        "dock_mode": "off",
        "enable_translation": True,
    },
}


def apply_ui_preset(settings: Dict, preset_name: str) -> Dict:
    """Pure, unit-testable helper applying Minimal / Standard / Full UI preset to a settings copy."""
    key = (preset_name or "standard").strip().lower()
    preset = UI_PRESETS.get(key, UI_PRESETS["standard"])
    merged = dict(settings or {})
    merged.update(preset)
    return merged


class TrackGenerationTracker:
    """
    Pure, unit-testable race-condition guard for rapid track changes.
    Assigns a monotonically increasing generation ID per track change, holds the debounced
    pending fetch payload until title+duration settle, and rejects any async result from
    older generations.
    """

    def __init__(self, debounce_ms: int = 400):
        self.debounce_ms: int = max(0, int(debounce_ms))
        self.generation: int = 0
        self.pending: Optional[Dict] = None

    def begin_track(
        self,
        title: str,
        artist: str = "",
        duration: float = 0.0,
        video_id: str = "",
    ) -> int:
        self.generation += 1
        self.pending = {
            "gen": self.generation,
            "title": (title or "").strip(),
            "artist": (artist or "").strip(),
            "duration": float(duration or 0.0),
            "video_id": (video_id or "").strip(),
        }
        return self.generation

    def update_pending_duration(self, title: str, duration: float) -> bool:
        if not self.pending or float(duration or 0.0) <= 20.0:
            return False
        if self.pending.get("title") != (title or "").strip():
            return False
        prev_dur = float(self.pending.get("duration") or 0.0)
        if abs(prev_dur - float(duration)) >= 2.0:
            self.pending["duration"] = float(duration)
            return True
        return False

    def consume_pending(self, expected_gen: Optional[int] = None) -> Optional[Dict]:
        if not self.pending:
            return None
        if expected_gen is not None and self.pending.get("gen") != expected_gen:
            return None
        if self.pending.get("gen") != self.generation:
            self.pending = None
            return None
        payload = self.pending
        self.pending = None
        return payload

    def accept_result(self, gen: int) -> bool:
        """Returns True ONLY if async result belongs to the currently active track generation."""
        return int(gen) == self.generation

    def cancel_all(self) -> int:
        self.generation += 1
        self.pending = None
        return self.generation


def find_active_line_index(line_times: List[float], current_time: float, lookahead_sec: float = 0.0) -> int:
    """
    O(log N) binary search (bisect) for the active lyric line index with configurable lookahead.
    Returns -1 before the first line timestamp (after accounting for lookahead).
    """
    if not line_times:
        return -1
    probe = float(current_time) + max(0.0, float(lookahead_sec))
    idx = bisect.bisect_right(line_times, probe) - 1
    return idx if idx >= 0 else -1


def resolve_device_offset_ms(device_offsets: Optional[Dict], device_key: str) -> int:
    """Safely extracts the per-audio-device sync offset (in ms) from settings['device_offsets_ms']."""
    if not isinstance(device_offsets, dict) or not device_key:
        return 0
    entry = device_offsets.get(device_key)
    if entry is None:
        return 0
    try:
        raw_ms = entry.get("offset_ms", 0) if isinstance(entry, dict) else entry
        val = int(round(float(raw_ms or 0)))
        return max(-2000, min(2000, val))
    except Exception:
        return 0


def compute_effective_lyric_time(
    local_pos: float,
    track_offset_sec: float = 0.0,
    device_offset_ms: int = 0,
) -> float:
    """Combines local playback position with per-track offset (s) and active audio-device offset (ms)."""
    return float(local_pos) + float(track_offset_sec) + (float(device_offset_ms) / 1000.0)


class _WinMoveResizeEventFilter(QAbstractNativeEventFilter):
    """Safely handles Win32 WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE & WM_HOTKEY without overriding QWidget.nativeEvent."""

    def __init__(self, window):
        super().__init__()
        self._window = window

    def nativeEventFilter(self, eventType, message):
        try:
            if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                win = self._window
                if win is not None:
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.hWnd == int(win.winId()):
                        if msg.message == _WM_HOTKEY:
                            win._on_global_hotkey(int(msg.wParam))
                            return True, 0
                        if win.isVisible():
                            if msg.message == _WM_ENTERSIZEMOVE:
                                win._begin_move_resize_lock()
                            elif msg.message == _WM_EXITSIZEMOVE:
                                win._end_move_resize_lock()
        except Exception:
            pass
        return False, 0
from modules.volume_manager import VolumeManager
from modules.theme_extractor import ThemeExtractor
from modules.video_player import RoundedVideoDisplay
from modules.lyrics_translator import TranslationWorker, has_non_latin_script
from modules.version import APP_VERSION
from modules.i18n import tr
from modules.karaoke_widgets import (
    ModeDropdownButton, SegmentedModeSwitch, OutlinedLyricLabel, LyricAnimatedViewport,
    ThinSeekBar, KaraokeLyricWidget, SplitTransitionStage, SongTitleOverlay
)
from modules.audio_output_popup import ClickableAudioPill, AudioOutputPopup
from modules.media_listener import MediaState, PlaybackClock, is_browser_junk_title, is_youtube_ad_or_non_music
from modules.lyrics_provider import (
    parse_track_metadata,
    format_clean_display_title,
    fetch_youtube_opening_lines,
)
from modules.audio_beat_listener import (
    AudioAnalysisSnapshot,
    RemixSyncEngine,
    WasapiLoopbackWorker,
    WASAPI_AVAILABLE,
)
from modules.playlist_manager import PlaylistStreamWorker
from modules.wrong_lyrics_dialog import WrongLyricsDialog
from modules.win_effects import (
    apply_acrylic_blur,
    set_click_through,
    is_other_app_fullscreen,
    make_monitor_key,
    save_monitor_geometry,
    load_monitor_geometry,
    clamp_rect_to_bounds,
)


class ThemedGlassFrame(QFrame):
    """
    Main overlay container painting either a cached blurred video backdrop (blended with
    adjustable dark scrim) or translucent tinted glass designed to pair cleanly with real
    Windows DWM Acrylic blur behind the window.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.bg_pixmap = QPixmap()
        self._cached_bg = QPixmap()
        self._cached_size = None
        self.use_blurred_bg = False
        self.corner_radius = 14.0
        self.border_qcolor = QColor(255, 255, 255, 45)
        self.scrim_rgb = (15, 23, 42)
        self.scrim_alpha = 0.58
        self.acrylic_active = False

    def set_acrylic_style(self, scrim_rgb=None, scrim_alpha: float = 0.58, acrylic_active: bool = False):
        rgb = tuple(scrim_rgb) if (isinstance(scrim_rgb, (list, tuple)) and len(scrim_rgb) == 3) else (15, 23, 42)
        alpha = max(0.35, min(0.85, float(scrim_alpha or 0.58)))
        changed = (rgb != self.scrim_rgb) or (abs(alpha - self.scrim_alpha) > 0.005) or (bool(acrylic_active) != self.acrylic_active)
        self.scrim_rgb = rgb
        self.scrim_alpha = alpha
        self.acrylic_active = bool(acrylic_active)
        if changed:
            self._cached_bg = QPixmap()
            self._cached_size = None
            self.update()

    def set_blurred_background(self, pixmap: QPixmap, border_hex: str = None):
        self.bg_pixmap = pixmap if pixmap else QPixmap()
        self._cached_bg = QPixmap()
        self._cached_size = None
        if border_hex:
            c = QColor(border_hex)
            if c.isValid():
                c.setAlpha(95)
                self.border_qcolor = c
        self.update()

    def set_blurred_mode(self, enabled: bool):
        self.use_blurred_bg = enabled
        self.update()

    def set_corner_radius(self, radius: float):
        if self.corner_radius != radius:
            self.corner_radius = radius
            self._cached_bg = QPixmap()
            self._cached_size = None
            self.update()

    def _ensure_cached_bg(self, w: int, h: int):
        if self._cached_size == (w, h) and not self._cached_bg.isNull():
            return
        if self.bg_pixmap.isNull() or w <= 0 or h <= 0:
            self._cached_bg = QPixmap()
            return
        out = QPixmap(w, h)
        out.fill(Qt.GlobalColor.transparent)
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(0, 0, w, h)
        if self.corner_radius > 0:
            clip = QPainterPath()
            clip.addRoundedRect(rect, self.corner_radius, self.corner_radius)
            p.setClipPath(clip)

        # When DWM Acrylic is active behind the window, paint artwork slightly translucent so real blur shines through!
        if self.acrylic_active:
            p.setOpacity(0.76)

        scaled = self.bg_pixmap.scaled(
            w, h,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation
        )
        sx = (scaled.width() - w) // 2
        sy = (scaled.height() - h) // 2
        p.drawPixmap(0, 0, scaled, sx, sy, w, h)

        # Subtle dark contrast scrim so lyrics stay legible even over bright album art
        p.setOpacity(1.0)
        scrim_a = int(round(max(0.18, min(0.55, self.scrim_alpha * 0.45)) * 255))
        p.fillRect(rect, QColor(self.scrim_rgb[0], self.scrim_rgb[1], self.scrim_rgb[2], scrim_a))

        if self.corner_radius > 0:
            p.setClipping(False)
            p.setPen(self.border_qcolor)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), self.corner_radius, self.corner_radius)
        p.end()

        self._cached_bg = out
        self._cached_size = (w, h)

    def paintEvent(self, event):
        w, h = self.width(), self.height()
        if self.use_blurred_bg and not self.bg_pixmap.isNull():
            self._ensure_cached_bg(w, h)
            if not self._cached_bg.isNull():
                painter = QPainter(self)
                painter.drawPixmap(0, 0, self._cached_bg)
                painter.end()
                return

        if w > 0 and h > 0:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            # When DWM Acrylic is active, DWM already applies the dark tint; add a light tinted veil + crisp border
            fill_a = int(round((0.28 if self.acrylic_active else self.scrim_alpha) * 255))
            painter.setBrush(QColor(self.scrim_rgb[0], self.scrim_rgb[1], self.scrim_rgb[2], fill_a))
            painter.setPen(self.border_qcolor if self.corner_radius > 0 else Qt.PenStyle.NoPen)
            if self.corner_radius > 0:
                painter.drawRoundedRect(rect, self.corner_radius, self.corner_radius)
            else:
                painter.drawRect(rect)
            painter.end()
            return

        super().paintEvent(event)


class RoundVolumeSlider(QSlider):
    """Smooth custom-painted volume slider with a perfectly circular thumb and click-to-seek."""

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(0, 100)
        self.setFixedHeight(22)
        self.setMinimumWidth(68)
        self.setMaximumWidth(86)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._hovered = False
        self._muted_visual = False
        self._accent_color = QColor("#ffffff")

    def set_visual_state(self, muted: bool = False, accent_hex: str = None):
        changed = (self._muted_visual != bool(muted))
        self._muted_visual = bool(muted)
        if accent_hex:
            c = QColor(accent_hex)
            if c.isValid() and c != self._accent_color:
                self._accent_color = c
                changed = True
        if changed:
            self.update()

    def _pos_to_value(self, x: float) -> int:
        pad = 8.0
        span = max(1.0, self.width() - 2.0 * pad)
        ratio = max(0.0, min(1.0, (x - pad) / span))
        return int(round(self.minimum() + ratio * (self.maximum() - self.minimum())))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(True)
            self.setValue(self._pos_to_value(event.position().x()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.setValue(self._pos_to_value(event.position().x()))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.setSliderDown(False)
            self.update()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        cy = h / 2.0
        pad = 8.0
        track_h = 4.5
        track_w = max(1.0, w - 2.0 * pad)

        rng = max(1, self.maximum() - self.minimum())
        ratio = max(0.0, min(1.0, (self.value() - self.minimum()) / rng))
        knob_x = pad + ratio * track_w

        # Background groove capsule
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 65))
        painter.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, track_w, track_h), track_h / 2.0, track_h / 2.0)

        # Active filled track capsule
        fill_w = max(0.0, knob_x - pad)
        if fill_w > 0.5:
            fill_color = QColor(255, 255, 255, 115) if self._muted_visual else QColor(self._accent_color)
            painter.setBrush(fill_color)
            painter.drawRoundedRect(QRectF(pad, cy - track_h / 2.0, fill_w, track_h), track_h / 2.0, track_h / 2.0)

        # Circular thumb with subtle shadow & hover expansion
        r = 7.2 if (self._hovered or self.isSliderDown()) else 6.2
        painter.setBrush(QColor(0, 0, 0, 75))
        painter.drawEllipse(QRectF(knob_x - r - 1.0, cy - r - 0.5, (r + 1.0) * 2.0, (r + 1.0) * 2.0))

        thumb_color = QColor(226, 232, 240, 210) if self._muted_visual else QColor("#ffffff")
        painter.setBrush(thumb_color)
        painter.drawEllipse(QRectF(knob_x - r, cy - r, r * 2.0, r * 2.0))
        painter.end()


class WindowCaptionButton(QPushButton):
    """
    Minimal Windows 11 style window caption button ('minimize', 'maximize', 'restore', 'close').
    Transparent at rest with clean thin-stroke vector icon; highlights smoothly on hover
    (solid red #e81123 with pure white X for 'close').
    """

    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self._kind = kind
        self._hovered = False
        self._pressed = False
        self.setFixedSize(34, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setFlat(True)
        self.setStyleSheet("background: transparent; border: none;")

    def set_kind(self, kind: str):
        if self._kind != kind:
            self._kind = kind
            self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self.update()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        if self._kind == "close":
            if self._pressed:
                bg = QColor("#c50f1f")
            elif self._hovered:
                bg = QColor("#e81123")
            else:
                bg = None
        else:
            if self._pressed:
                bg = QColor(255, 255, 255, 58)
            elif self._hovered:
                bg = QColor(255, 255, 255, 36)
            else:
                bg = None

        if bg is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            painter.drawRoundedRect(rect, 5.0, 5.0)

        stroke_color = QColor("#ffffff") if (self._hovered or self._pressed) else QColor(228, 228, 231, 195)
        pen = QPen(stroke_color, 1.35 if (self._hovered or self._pressed) else 1.25)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        cx = self.width() / 2.0
        cy = self.height() / 2.0

        if self._kind == "minimize":
            painter.drawLine(int(cx - 5.0), int(cy), int(cx + 5.0), int(cy))
        elif self._kind == "maximize":
            painter.drawRoundedRect(QRectF(cx - 4.75, cy - 4.75, 9.5, 9.5), 1.2, 1.2)
        elif self._kind == "restore":
            # Front square + overlapping top-right back frame (exact Windows 11 restore icon)
            front = QRectF(cx - 5.2, cy - 3.2, 8.0, 8.0)
            painter.drawRoundedRect(front, 1.1, 1.1)
            back_path = QPainterPath()
            back_path.moveTo(cx - 3.0, cy - 3.2)
            back_path.lineTo(cx - 3.0, cy - 5.2)
            back_path.lineTo(cx + 4.8, cy - 5.2)
            back_path.lineTo(cx + 4.8, cy + 2.6)
            back_path.lineTo(cx + 2.8, cy + 2.6)
            painter.drawPath(back_path)
        elif self._kind == "close":
            d = 4.6
            painter.drawLine(QPoint(int(round(cx - d)), int(round(cy - d))), QPoint(int(round(cx + d)), int(round(cy + d))))
            painter.drawLine(QPoint(int(round(cx + d)), int(round(cy - d))), QPoint(int(round(cx - d)), int(round(cy + d))))

        painter.end()


class ToolbarIconButton(QPushButton):
    """
    Minimal borderless toolbar icon button: transparent at rest with subtle light-gray icon,
    highlights with a soft glass pill and crisp bright icon on hover.
    """

    def __init__(self, icon_name: str, normal_color: str = "#cbd5e1", hover_color: str = "#ffffff", icon_size: int = 13, parent=None):
        super().__init__(parent)
        self._icon_name = icon_name
        self._normal_color = normal_color
        self._hover_color = hover_color
        self._icon_size = icon_size
        self._hovered = False
        self._pressed = False
        self.setFixedSize(28, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setObjectName("ToolIconBtn")
        self.setIconSize(QSize(icon_size, icon_size))
        self._refresh_icon()

    def set_icon_state(self, icon_name: str = None, normal_color: str = None, hover_color: str = None):
        if icon_name is not None:
            self._icon_name = icon_name
        if normal_color is not None:
            self._normal_color = normal_color
        if hover_color is not None:
            self._hover_color = hover_color
        self._refresh_icon()

    def _refresh_icon(self):
        col = self._hover_color if (self._hovered or self._pressed) else self._normal_color
        self.setIcon(IconFactory.create_icon(self._icon_name, col, self._icon_size))

    def enterEvent(self, event):
        self._hovered = True
        self._refresh_icon()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self._refresh_icon()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = True
            self._refresh_icon()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._pressed = False
        self._refresh_icon()
        super().mouseReleaseEvent(event)


class LyricFetchWorker(QThread):
    """Non-blocking background worker for lyrics_provider.fetch_lyrics() so GUI NEVER freezes on track switches."""
    fetched = Signal(int, str, str, float, bool, object)  # track_gen, title, artist, duration, is_recheck, lyrics_data

    def __init__(
        self,
        provider,
        track_gen: int,
        title: str,
        artist: str,
        duration: float,
        is_recheck: bool = False,
        video_id: str = "",
        ytdlp_meta: Optional[Dict] = None,
    ):
        super().__init__()
        self.provider = provider
        self.track_gen = track_gen
        self.title = title
        self.artist = artist
        self.duration = float(duration or 0.0)
        self.is_recheck = is_recheck
        self.video_id = (video_id or "").strip()
        self.ytdlp_meta = dict(ytdlp_meta) if isinstance(ytdlp_meta, dict) else None
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled or not self.provider:
            return
        data = None
        try:
            data = self.provider.fetch_lyrics(
                self.title,
                self.artist,
                duration=self.duration,
                video_id=self.video_id,
                ytdlp_meta=self.ytdlp_meta,
            )
        except Exception as e:
            print(f"[LyricFetchWorker Error] {e}")
        if not self._cancelled:
            self.fetched.emit(self.track_gen, self.title, self.artist, self.duration, self.is_recheck, data)


class OpeningLyricIdentifyWorker(QThread):
    """
    Non-blocking background worker that fetches YouTube opening sung lyrics/captions
    and identifies the standard original song + synced LRC + exact tempo/intro anchor pairs!
    """
    identified = Signal(int, bool, object)  # track_gen, manual_request, lyrics_data_or_None

    def __init__(
        self,
        provider,
        track_gen: int,
        video_id: str = "",
        caption_url: str = "",
        duration: float = 0.0,
        is_remix: bool = False,
        version_kind: str = "original",
        manual_request: bool = False,
    ):
        super().__init__()
        self.provider = provider
        self.track_gen = int(track_gen)
        self.video_id = str(video_id or "")
        self.caption_url = str(caption_url or "")
        self.duration = float(duration or 0.0)
        self.is_remix = bool(is_remix)
        self.version_kind = str(version_kind or "original")
        self.manual_request = bool(manual_request)
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled:
            return
        try:
            opening_lines = fetch_youtube_opening_lines(
                video_id=self.video_id,
                caption_url=self.caption_url,
                timeout=4.5,
            )
            if self._cancelled or not opening_lines:
                if not self._cancelled:
                    self.identified.emit(self.track_gen, self.manual_request, None)
                return
            res = None
            if hasattr(self.provider, "identify_by_opening_lyrics"):
                res = self.provider.identify_by_opening_lyrics(
                    opening_lines,
                    duration=self.duration,
                    is_remix=self.is_remix,
                    version_kind=self.version_kind,
                )
            if not self._cancelled:
                self.identified.emit(self.track_gen, self.manual_request, res)
        except Exception as e:
            print(f"[OpeningLyricIdentifyWorker Error] {e}")
            if not self._cancelled:
                self.identified.emit(self.track_gen, self.manual_request, None)


class LyricOverlayWindow(QWidget):
    request_settings = Signal()
    request_search = Signal()
    request_playlist = Signal()
    request_exit = Signal()
    settings_autosave = Signal(dict)
    backdrop_updated = Signal(object, dict)
    playlist_state_changed = Signal(dict)
    visibility_changed = Signal(bool)

    BORDER_MARGIN = 8  # Pixel margin for edge resize cursor detection

    def __init__(self, settings: dict, media_listener, lyrics_provider):
        super().__init__()
        self.settings = settings
        self.media_listener = media_listener
        self.lyrics_provider = lyrics_provider
        self.volume_manager = VolumeManager()

        # Mode state: 1 = Video (Right) + Lyrics (Left) + Blurred BG + Adaptive Color
        #             2 = Lyric-Only Centered + Zoom In/Out & Resize
        #             3 = Karaoke (Word-by-Word highlight + toggleable Video with smooth slide transition)
        self.display_mode = int(self.settings.get("display_mode", 1))
        if self.display_mode not in (1, 2, 3):
            self.display_mode = 1
        self.karaoke_show_video = bool(self.settings.get("karaoke_show_video", True))
        self._karaoke_align_p = 1.0 if (self.display_mode == 3 and not self.karaoke_show_video) else 0.0

        # State variables
        self.is_locked = False
        self.is_compact = False
        self.is_fullscreen = False
        self._suppress_resize_save = False
        self.normal_mode1_geom = None
        self.drag_position = QPoint()
        self.active_edge = None
        self.press_geom = None
        self.press_global_pos = QPoint()
        self._in_size_move = False
        self._pending_settings_after_move = False
        self._native_move_filter = None
        self._pending_yt_intro_sec = 0.0
        self._is_bt_output_active = False
        self.playback_clock = PlaybackClock(slew_threshold_sec=0.20, slew_rate=0.35)
        self.remix_engine = RemixSyncEngine()
        self._last_audio_snap: Optional[AudioAnalysisSnapshot] = None
        self._last_break_placeholder: Optional[str] = None
        self._opening_id_worker = None
        self._old_opening_workers = []
        self._opening_id_tried_gen = -1
        self.audio_beat_worker: Optional[WasapiLoopbackWorker] = None
        app_inst_init = QApplication.instance()
        is_offscreen_init = (app_inst_init is not None and app_inst_init.platformName().lower() == "offscreen")
        if WASAPI_AVAILABLE and not is_offscreen_init:
            self.audio_beat_worker = WasapiLoopbackWorker(self)
            self.audio_beat_worker.analysis_updated.connect(self._on_audio_analysis_updated)
            self.audio_beat_worker.start()
        self._lyric_line_times: List[float] = []
        self._active_device_key: str = "default"
        self._active_device_name: str = ""
        self._debug_overlay_visible: bool = False
        self._hotkeys_registered = set()
        self._track_offset_user_set: bool = False
        self._last_applied_sync_offset: float = float(self.settings.get("sync_offset") or 0.0)

        # Phase 3 UX state: hover-reveal controls, Ghost mode, Pill/Dock mode, fullscreen auto-hide
        self._is_hovered: bool = False
        self._controls_visible: bool = bool(self.settings.get("always_show_controls", False))
        self._more_menu_open: bool = False
        self._dock_mode: str = str(self.settings.get("dock_mode", "off") or "off").lower()
        if self._dock_mode not in ("off", "top", "bottom"):
            self._dock_mode = "off"
        self._pre_dock_geom: Optional[QRect] = None
        self._hidden_by_fullscreen: bool = False
        self._acrylic_active: bool = False
        self._ghost_active: bool = False
        self._screen_signal_connected: bool = False
        self._cur_vol_pct: int = 50
        self._cur_vol_muted: bool = False
        self._hover_hide_timer = QTimer(self)
        self._hover_hide_timer.setSingleShot(True)
        self._hover_hide_timer.timeout.connect(self._on_hover_idle_timeout)
        self._fs_check_timer = QTimer(self)
        self._fs_check_timer.setInterval(1200)
        self._fs_check_timer.timeout.connect(self._check_other_app_fullscreen)

        self.current_media_state = None
        self.current_bt_state = None
        self.current_lyrics = None
        self.current_line_index = -1
        self.current_video_id = None
        self.current_thumb_bytes = None
        self._track_gen = 0
        self._gen_tracker = TrackGenerationTracker(debounce_ms=400)
        self._current_lyric_candidates: List[Dict] = []
        self._resolved_ytdlp_meta: Optional[Dict] = None
        self._ytdlp_meta_retried_gen = -1
        self._wrong_lyrics_dialog = None
        self._track_debounce_timer = QTimer(self)
        self._track_debounce_timer.setSingleShot(True)
        self._track_debounce_timer.timeout.connect(self._flush_debounced_lyric_fetch)
        self._current_video_req_key = None
        self._artwork_priority = 0  # 0=none, 1=valid GSMTC fallback, 2=YouTube HD artwork / video frame
        self._last_gsmtc_thumb_bytes = None
        self._prev_track_gsmtc_bytes = None
        self._dur_recheck_key = None
        self.adaptive_palette = ThemeExtractor.DEFAULT_PALETTE.copy()
        self.translation_worker = None
        self._old_trans_workers = []
        self.current_trans_req_key = None
        self.lyric_fetch_worker = None
        self._old_fetch_workers = []
        self._active_track_identity = None

        # Built-in YouTube Playlist player state (0ms synced master audio clock + video/lyrics!)
        self._last_gsmtc_state = None
        self._resolved_orig_title = ""
        self._resolved_orig_artist = ""
        self._orig_title_retried_gen = -1
        self._pill_playlist_title = ""
        self._pill_playlist_count = 0
        self._playlist_active = False
        self._active_playlist = None
        self._playlist_tracks = []
        self._playlist_index = -1
        self._playlist_shuffle = False
        self._playlist_repeat = "all"  # "all" | "one" | "off"
        self._pl_stream_req_id = 0
        self._pl_stream_worker = None
        self._old_pl_workers = []
        self._pl_cached_video_url = ""
        self._pl_cached_video_id = ""
        self._pl_audio_player = None
        self._pl_audio_output = None
        if MULTIMEDIA_AVAILABLE:
            self._pl_audio_player = QMediaPlayer(self)
            self._pl_audio_output = QAudioOutput(self)
            self._pl_audio_output.setVolume(1.0)
            self._pl_audio_output.setMuted(False)
            self._pl_audio_player.setAudioOutput(self._pl_audio_output)
            self._pl_audio_player.mediaStatusChanged.connect(self._on_pl_audio_status_changed)
            self._pl_audio_player.playbackStateChanged.connect(self._on_pl_playback_state_changed)
            self._pl_audio_player.errorOccurred.connect(self._on_pl_audio_error)

        self.setup_window_flags()
        self.setup_ui()
        self._refresh_active_audio_device()
        self.apply_settings(self.settings)
        self._apply_mode_layout(resize_window=False)

        # Ctrl+Shift+D toggles real-time sync telemetry Debug HUD
        self._shortcut_debug = QShortcut(QKeySequence("Ctrl+Shift+D"), self)
        self._shortcut_debug.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._shortcut_debug.activated.connect(self.toggle_debug_overlay)

        # Render timer (~60 FPS = 16ms) driven by anchored PlaybackClock; auto-stops when paused/idle to save CPU
        self.sync_timer = QTimer(self)
        self.sync_timer.setInterval(16)
        self.sync_timer.timeout.connect(self.update_lyric_display)

        # Live Windows active audio output device & volume sync timer (500ms active, 1500ms idle)
        self._last_vol_state = None
        self.vol_sync_timer = QTimer(self)
        self.vol_sync_timer.timeout.connect(self.sync_system_volume)
        self._update_render_timer_state()
        if self._dock_mode in ("top", "bottom"):
            self.set_dock_mode(self._dock_mode, save=False)
        self.set_controls_visible(bool(self.settings.get("always_show_controls", False)), animate=False)
        self._fs_check_timer.start()

    def setup_window_flags(self):
        self.setWindowFlags(
            Qt.WindowType.Window |
            Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setWindowTitle(f"LyricNow {APP_VERSION} - Lời Bài Hát Nổi")

        res_dir = getattr(sys, "_MEIPASS", os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        ico_path = os.path.join(res_dir, "assets", "app_icon.ico")
        if os.path.exists(ico_path):
            self.setWindowIcon(QIcon(ico_path))

    def closeEvent(self, event):
        self._unregister_global_hotkeys()
        if getattr(self, "_native_move_filter", None) is not None:
            app_inst = QApplication.instance()
            if app_inst is not None:
                try:
                    app_inst.removeNativeEventFilter(self._native_move_filter)
                except Exception:
                    pass
            self._native_move_filter = None
        if hasattr(self, "sync_timer") and self.sync_timer:
            self.sync_timer.stop()
        if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "stop_animation"):
            self.lyrics_widget.stop_animation(reset=True)
        if hasattr(self, "vol_sync_timer") and self.vol_sync_timer:
            self.vol_sync_timer.stop()
        if hasattr(self, "_track_debounce_timer") and self._track_debounce_timer:
            self._track_debounce_timer.stop()
        if hasattr(self, "_hover_hide_timer") and self._hover_hide_timer:
            self._hover_hide_timer.stop()
        if hasattr(self, "_fs_check_timer") and self._fs_check_timer:
            self._fs_check_timer.stop()
        if getattr(self, "_wrong_lyrics_dialog", None) is not None:
            try:
                self._wrong_lyrics_dialog.close()
            except Exception:
                pass
            self._wrong_lyrics_dialog = None
        if self.lyric_fetch_worker:
            self.lyric_fetch_worker.cancel()
            self.lyric_fetch_worker.wait(300)
            self.lyric_fetch_worker = None
        for fw in list(self._old_fetch_workers):
            fw.cancel()
            fw.wait(150)
        self._old_fetch_workers.clear()
        if getattr(self, "_opening_id_worker", None) is not None:
            self._opening_id_worker.cancel()
            self._opening_id_worker.wait(250)
            self._opening_id_worker = None
        for ow in list(getattr(self, "_old_opening_workers", [])):
            ow.cancel()
            ow.wait(120)
        if hasattr(self, "_old_opening_workers"):
            self._old_opening_workers.clear()
        if getattr(self, "audio_beat_worker", None) is not None:
            self.audio_beat_worker.stop()
            self.audio_beat_worker.wait(400)
            self.audio_beat_worker = None
        if self.translation_worker:
            self.translation_worker.cancel()
            self.translation_worker.wait(400)
            self.translation_worker = None
        for w in list(self._old_trans_workers):
            w.cancel()
            w.wait(200)
        self._old_trans_workers.clear()
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.stop_video(clear_artwork=True)
        if getattr(self, "_pl_audio_player", None) is not None:
            try:
                self._pl_audio_player.stop()
                self._pl_audio_player.setSource(QUrl())
            except Exception:
                pass
        if getattr(self, "_pl_stream_worker", None) is not None:
            self._pl_stream_worker.cancel()
            self._pl_stream_worker.wait(250)
            self._pl_stream_worker = None
        for pw in list(getattr(self, "_old_pl_workers", [])):
            pw.cancel()
            pw.wait(150)
        if hasattr(self, "_old_pl_workers"):
            self._old_pl_workers.clear()
            for r in list(getattr(self.video_display, "_old_resolvers", [])):
                r.cancel()
                r.wait(200)
        self.request_exit.emit()
        super().closeEvent(event)

    def setup_ui(self):
        if self.display_mode == 1:
            init_w = self.settings.get("mode1_w", 940)
            init_h = self.settings.get("mode1_h", 430)
        elif self.display_mode == 3:
            init_w = self.settings.get("mode3_w", self.settings.get("mode1_w", 940))
            init_h = self.settings.get("mode3_h", self.settings.get("mode1_h", 430))
        else:
            init_w = self.settings.get("win_w", 680)
            init_h = self.settings.get("win_h", 195)

        self.resize(init_w, init_h)
        self.move(self.settings.get("win_x", 350), self.settings.get("win_y", 120))
        self._restore_monitor_geometry(mode=self.display_mode)

        # Outer Layout
        self.outer_layout = QVBoxLayout(self)
        self.outer_layout.setContentsMargins(10, 10, 10, 10)

        # Main Glass / Blurred Container Frame (lightweight soft border painted in window paintEvent instead of CPU-heavy QGraphicsDropShadowEffect)
        self.container = ThemedGlassFrame(self)
        self.container.setObjectName("GlassContainer")
        self.container.setMouseTracking(True)
        self.shadow = None

        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(14, 8, 14, 4)
        layout.setSpacing(4)
        self._container_layout = layout

        # ---------------------------------------------------------
        # 1. Decluttered Top Bar (Hover-Reveal by Default!)
        #    Left: Segmented [Lyric | Karaoke | Video]
        #    Right: [Zoom -/+ in Mode 2], Settings, Pin/Lock, "...", | Min, Max/Restore, Close
        # ---------------------------------------------------------
        self.top_bar_widget = QWidget(self.container)
        self.top_bar_widget.setMouseTracking(True)
        self.top_bar_widget.setFixedHeight(28)
        tb_sp = self.top_bar_widget.sizePolicy()
        tb_sp.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
        tb_sp.setRetainSizeWhenHidden(True)
        self.top_bar_widget.setSizePolicy(tb_sp)
        self._top_opacity = QGraphicsOpacityEffect(self.top_bar_widget)
        self._top_opacity.setOpacity(1.0)
        self.top_bar_widget.setGraphicsEffect(self._top_opacity)
        self._top_fade_anim = QPropertyAnimation(self._top_opacity, b"opacity", self)
        self._top_fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.top_bar = QHBoxLayout(self.top_bar_widget)
        self.top_bar.setContentsMargins(0, 0, 0, 0)
        self.top_bar.setSpacing(3)

        # Left: Segmented Mode Switcher (Lyric | Karaoke | Video)
        self.seg_mode = SegmentedModeSwitch(self.top_bar_widget)
        self.seg_mode.mode_selected.connect(self.set_display_mode)
        self.btn_mode_dropdown = self.seg_mode  # Compatibility alias
        self.top_bar.addWidget(self.seg_mode)
        self.top_bar.addStretch(1)

        # Contextual 'Sai lời?' badge (highlighted when uncertain; also always in "..." menu)
        self.btn_wrong_lyrics = QPushButton(tr(self._lang(), "btn_wrong_lyrics"))
        self.btn_wrong_lyrics.setObjectName("WrongLyricsBtn")
        self.btn_wrong_lyrics.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wrong_lyrics.setFixedHeight(22)
        self.btn_wrong_lyrics.setToolTip(tr(self._lang(), "tip_wrong_lyrics"))
        self.btn_wrong_lyrics.clicked.connect(self.open_wrong_lyrics_picker)
        self.btn_wrong_lyrics.setVisible(False)

        # Compact-tab Zoom Out / Zoom In icons (shown in Mode 2 when width permits; also in "..." & Ctrl+Scroll)
        self.btn_zoom_out = ToolbarIconButton("zoom_out", "#cbd5e1", "#ffffff", parent=self.top_bar_widget)
        self.btn_zoom_out.setFixedSize(26, 26)
        self.btn_zoom_out.setToolTip(tr(self._lang(), "tip_zoom_out"))
        self.btn_zoom_out.clicked.connect(lambda _checked=False: self.zoom_lyrics(-2))

        self.btn_zoom_in = ToolbarIconButton("zoom_in", "#cbd5e1", "#ffffff", parent=self.top_bar_widget)
        self.btn_zoom_in.setFixedSize(26, 26)
        self.btn_zoom_in.setToolTip(tr(self._lang(), "tip_zoom_in"))
        self.btn_zoom_in.clicked.connect(lambda _checked=False: self.zoom_lyrics(2))

        self.btn_settings = ToolbarIconButton("settings", "#cbd5e1", "#ffffff", parent=self.top_bar_widget)
        self.btn_settings.setFixedSize(26, 26)
        self.btn_settings.setToolTip(tr(self._lang(), "tip_settings"))
        self.btn_settings.clicked.connect(self.request_settings.emit)

        self.btn_lock = ToolbarIconButton("unlock", "#cbd5e1", "#ffffff", parent=self.top_bar_widget)
        self.btn_lock.setFixedSize(26, 26)
        self.btn_lock.setToolTip(tr(self._lang(), "tip_lock"))
        self.btn_lock.clicked.connect(self.toggle_lock)

        self.btn_more = ToolbarIconButton("ellipsis", "#cbd5e1", "#ffffff", parent=self.top_bar_widget)
        self.btn_more.setFixedSize(26, 26)
        self.btn_more.setToolTip(tr(self._lang(), "menu_more_tip"))
        self.btn_more.clicked.connect(lambda _checked=False: self._open_more_menu())

        self.cap_sep = QFrame(self.top_bar_widget)
        self.cap_sep.setFixedSize(1, 14)
        self.cap_sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.20); border: none;")

        self.btn_minimize = WindowCaptionButton("minimize", self.top_bar_widget)
        self.btn_minimize.setFixedSize(30, 26)
        self.btn_minimize.setToolTip(tr(self._lang(), "tip_minimize"))
        self.btn_minimize.clicked.connect(lambda _checked=False: self.showMinimized())

        self.btn_fullscreen = WindowCaptionButton("maximize", self.top_bar_widget)
        self.btn_fullscreen.setFixedSize(30, 26)
        self.btn_fullscreen.setToolTip(tr(self._lang(), "tip_fullscreen"))
        self.btn_fullscreen.clicked.connect(lambda _checked=False: self.toggle_fullscreen())

        self.btn_close = WindowCaptionButton("close", self.top_bar_widget)
        self.btn_close.setFixedSize(30, 26)
        self.btn_close.setToolTip(tr(self._lang(), "tip_close"))
        self.btn_close.clicked.connect(lambda _checked=False: self.request_exit.emit())

        self.top_bar.addWidget(self.btn_wrong_lyrics)
        self.top_bar.addWidget(self.btn_zoom_out)
        self.top_bar.addWidget(self.btn_zoom_in)
        self.top_bar.addWidget(self.btn_settings)
        self.top_bar.addWidget(self.btn_lock)
        self.top_bar.addWidget(self.btn_more)
        self.top_bar.addWidget(self.cap_sep)
        self.top_bar.addWidget(self.btn_minimize)
        self.top_bar.addWidget(self.btn_fullscreen)
        self.top_bar.addWidget(self.btn_close)
        layout.addWidget(self.top_bar_widget)

        # ---------------------------------------------------------
        # 2. Main Animated Split Stage (Left/Center: Lyrics | Right: Video)
        # ---------------------------------------------------------
        self.lyrics_widget = LyricAnimatedViewport()
        self.lyrics_box = QVBoxLayout(self.lyrics_widget.content)
        self.lyrics_box.setSpacing(3)
        self.lyrics_box.setContentsMargins(4, 2, 4, 2)

        self.lyrics_box.addStretch(1)

        self.lbl_prev2 = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_prev2.setObjectName("FarLyric")
        self.lbl_prev2.setWordWrap(True)
        self.lbl_prev2.set_outline_alpha(120)

        self.lbl_prev = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_prev.setObjectName("PrevLyric")
        self.lbl_prev.setWordWrap(True)
        self.lbl_prev.set_outline_alpha(150)

        self.lbl_active = OutlinedLyricLabel("Chờ bài hát từ YouTube, Spotify, Chrome, Edge...", self.lyrics_widget.content)
        self.lbl_active.setObjectName("ActiveLyric")
        self.lbl_active.setWordWrap(True)
        self.lbl_active.set_outline_alpha(200)

        self.karaoke_widget = KaraokeLyricWidget(self.lyrics_widget.content)
        self.karaoke_widget.set_static_text("Chờ bài hát từ YouTube, Spotify, Chrome, Edge...")
        self.karaoke_widget.setVisible(False)

        self.lbl_active_romaji = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_active_romaji.setObjectName("ActiveRomaji")
        self.lbl_active_romaji.setWordWrap(True)
        self.lbl_active_romaji.set_outline_alpha(175)
        self.lbl_active_romaji.setVisible(False)

        self.lbl_active_trans = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_active_trans.setObjectName("ActiveTransLyric")
        self.lbl_active_trans.setWordWrap(True)
        self.lbl_active_trans.set_outline_alpha(190)
        self.lbl_active_trans.setVisible(False)

        self.lbl_next = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_next.setObjectName("NextLyric")
        self.lbl_next.setWordWrap(True)
        self.lbl_next.set_outline_alpha(150)

        self.lbl_next2 = OutlinedLyricLabel("", self.lyrics_widget.content)
        self.lbl_next2.setObjectName("FarLyric")
        self.lbl_next2.setWordWrap(True)
        self.lbl_next2.set_outline_alpha(120)

        for lbl in (
            self.lbl_prev2, self.lbl_prev, self.lbl_active,
            self.lbl_active_romaji, self.lbl_active_trans,
            self.lbl_next, self.lbl_next2
        ):
            lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            lbl.setMinimumHeight(0)

        self.lyrics_box.addWidget(self.lbl_prev2)
        self.lyrics_box.addWidget(self.lbl_prev)
        self.lyrics_box.addWidget(self.lbl_active)
        self.lyrics_box.addWidget(self.karaoke_widget)
        self.lyrics_box.addWidget(self.lbl_active_romaji)
        self.lyrics_box.addWidget(self.lbl_active_trans)
        self.lyrics_box.addWidget(self.lbl_next)
        self.lyrics_box.addWidget(self.lbl_next2)
        self.lyrics_box.addStretch(1)

        self.lyrics_widget.bind_lyric_widgets(
            lbl_prev2=self.lbl_prev2,
            lbl_prev=self.lbl_prev,
            lbl_active=self.lbl_active,
            karaoke_widget=self.karaoke_widget,
            lbl_romaji=self.lbl_active_romaji,
            lbl_trans=self.lbl_active_trans,
            lbl_next=self.lbl_next,
            lbl_next2=self.lbl_next2,
        )

        # Right Video Pane (Mode 1 & Mode 3 Karaoke when Video is ON)
        self.video_display = RoundedVideoDisplay(self.container)
        self.video_display.clicked.connect(self.toggle_play_pause)
        self.video_display.video_id_resolved.connect(self._on_video_id_resolved)
        self.video_display.original_title_resolved.connect(self._on_youtube_original_title_resolved)
        self.video_display.track_metadata_resolved.connect(self._on_ytdlp_track_metadata_resolved)
        self.video_display.intro_offset_resolved.connect(self._on_youtube_intro_offset_resolved)
        self.video_display.artwork_ready.connect(self._on_hd_artwork_ready)
        self.video_display.video_frame_artwork_ready.connect(self._on_video_frame_artwork_ready)

        self.split_stage = SplitTransitionStage(self.lyrics_widget, self.video_display, self.container)
        self.split_stage.set_callbacks(
            on_progress=self._on_split_anim_progress,
            on_finish=self._on_split_anim_finished,
        )
        layout.addWidget(self.split_stage, stretch=1)

        # Floating "Video" toggle pill directly below the Mode dropdown (visible only in Mode 3 Karaoke)
        self.btn_karaoke_video = QPushButton(" Video", self.container)
        self.btn_karaoke_video.setObjectName("KaraokeVideoBtnActive")
        self.btn_karaoke_video.setIcon(IconFactory.create_icon("film", "#09090b", 12))
        self.btn_karaoke_video.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_karaoke_video.setToolTip("Bật / Tắt khung Video trong chế độ Karaoke")
        self.btn_karaoke_video.clicked.connect(self.toggle_karaoke_video)
        self.btn_karaoke_video.setVisible(False)
        self.btn_karaoke_video.raise_()

        # Floating animated Song Title (underneath Video when Video is visible; Top-Center above lyrics otherwise)
        self.lbl_song_info = SongTitleOverlay(self.container)
        self.lbl_song_info.setText("Đang chờ phát nhạc...")
        self.lbl_song_info.raise_()

        # Clickable Playlist Name Pill directly below Song Title (appears after importing/updating a YouTube playlist!)
        self.btn_playlist_pill = QPushButton("", self.container)
        self.btn_playlist_pill.setObjectName("PlaylistNamePill")
        self.btn_playlist_pill.setIcon(IconFactory.create_icon("playlist", "#38bdf8", 11))
        self.btn_playlist_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_playlist_pill.clicked.connect(self.request_playlist.emit)
        self.btn_playlist_pill.setVisible(False)
        self.btn_playlist_pill.raise_()

        # Transient sync offset toast pill (shown briefly on global Ctrl+Alt+Left/Right/0 adjustment)
        self.lbl_offset_toast = QLabel("", self.container)
        self.lbl_offset_toast.setObjectName("OffsetToast")
        self.lbl_offset_toast.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.lbl_offset_toast.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_offset_toast.setStyleSheet(
            "background-color: rgba(15, 23, 42, 0.90); color: #38bdf8; "
            "border: 1px solid rgba(56, 189, 248, 0.55); border-radius: 11px; "
            "padding: 4px 14px; font-size: 12px; font-weight: bold; font-family: 'Segoe UI', sans-serif;"
        )
        self.lbl_offset_toast.setVisible(False)
        self._offset_toast_timer = QTimer(self)
        self._offset_toast_timer.setSingleShot(True)
        self._offset_toast_timer.timeout.connect(lambda: self.lbl_offset_toast.setVisible(False))

        # Debug Sync Telemetry HUD (toggled with Ctrl+Shift+D; click-through)
        self.lbl_debug_hud = QLabel("", self.container)
        self.lbl_debug_hud.setObjectName("DebugHud")
        self.lbl_debug_hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.lbl_debug_hud.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.lbl_debug_hud.setStyleSheet(
            "background-color: rgba(9, 13, 24, 0.88); color: #e2e8f0; "
            "border: 1px solid rgba(56, 189, 248, 0.45); border-radius: 8px; "
            "padding: 6px 9px; font-size: 10px; font-family: 'Consolas', 'Courier New', monospace;"
        )
        self.lbl_debug_hud.setVisible(False)

        # ---------------------------------------------------------
        # 3. Decluttered Bottom Bar (Hover-Reveal) + Merged Audio Chip + 2px Seek Bar
        # ---------------------------------------------------------
        self.bottom_bar_widget = QWidget(self.container)
        self.bottom_bar_widget.setMouseTracking(True)
        bb_sp = self.bottom_bar_widget.sizePolicy()
        bb_sp.setRetainSizeWhenHidden(True)
        self.bottom_bar_widget.setSizePolicy(bb_sp)
        self._bot_opacity = QGraphicsOpacityEffect(self.bottom_bar_widget)
        self._bot_opacity.setOpacity(1.0)
        self.bottom_bar_widget.setGraphicsEffect(self._bot_opacity)
        self._bot_fade_anim = QPropertyAnimation(self._bot_opacity, b"opacity", self)
        self._bot_fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.bottom_bar = QHBoxLayout(self.bottom_bar_widget)
        self.bottom_bar.setContentsMargins(0, 0, 0, 0)
        self.bottom_bar.setSpacing(6)

        self.btn_seek_back = QPushButton(" -10s")
        self.btn_seek_back.setIcon(IconFactory.create_icon("rewind_10", "#ffffff", 11))
        self.btn_seek_back.setToolTip(tr(self._lang(), "tip_seek_back_10"))
        self.btn_seek_back.clicked.connect(lambda: self.seek_media_relative(-10.0))

        self.btn_prev = QPushButton("")
        self.btn_prev.setIcon(IconFactory.create_icon("prev", "#ffffff", 12))
        self.btn_prev.setToolTip(tr(self._lang(), "tip_prev"))
        self.btn_prev.clicked.connect(self.jump_to_prev_line)

        self.btn_play = QPushButton("")
        self.btn_play.setIcon(IconFactory.create_icon("play_pause", "#ffffff", 12))
        self.btn_play.setToolTip(tr(self._lang(), "tip_play"))
        self.btn_play.clicked.connect(self.toggle_play_pause)

        self.btn_next = QPushButton("")
        self.btn_next.setIcon(IconFactory.create_icon("next", "#ffffff", 12))
        self.btn_next.setToolTip(tr(self._lang(), "tip_next"))
        self.btn_next.clicked.connect(self.jump_to_next_line)

        self.btn_seek_fwd = QPushButton(" +10s")
        self.btn_seek_fwd.setIcon(IconFactory.create_icon("forward_10", "#ffffff", 11))
        self.btn_seek_fwd.setToolTip(tr(self._lang(), "tip_seek_fwd_10"))
        self.btn_seek_fwd.clicked.connect(lambda: self.seek_media_relative(10.0))

        self.btn_next_track = QPushButton("")
        self.btn_next_track.setIcon(IconFactory.create_icon("next_track", "#ffffff", 11))
        self.btn_next_track.setToolTip(tr(self._lang(), "tip_next_track"))
        self.btn_next_track.clicked.connect(self.skip_next_track)

        for mbtn in [self.btn_prev, self.btn_play, self.btn_next, self.btn_next_track]:
            mbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            mbtn.setObjectName("MediaBtn")
        for sbtn in [self.btn_seek_back, self.btn_seek_fwd]:
            sbtn.setCursor(Qt.CursorShape.PointingHandCursor)
            sbtn.setObjectName("SeekBtn")

        # Single Merged Audio Chip: Volume % + Output Device Icon + Bluetooth Battery % -> opens unified popup!
        self._audio_popup = None
        self._audio_popup_closed_at = 0.0
        self.audio_chip = ClickableAudioPill(self.bottom_bar_widget)
        self.audio_chip.setObjectName("BtPill")
        self.audio_chip.setToolTip(tr(self._lang(), "chip_audio_tip"))
        self.audio_chip.clicked.connect(self.toggle_audio_output_popup)
        self.bt_pill = self.audio_chip  # Compatibility alias

        chip_lay = QHBoxLayout(self.audio_chip)
        chip_lay.setContentsMargins(8, 3, 7, 3)
        chip_lay.setSpacing(5)

        init_vol, init_muted, init_dev = self.volume_manager.get_state()
        self._cur_vol_pct = init_vol
        self._cur_vol_muted = init_muted

        self.lbl_bt_icon = QLabel()
        self.lbl_bt_icon.setPixmap(IconFactory.create_pixmap("mute" if (init_muted or init_vol == 0) else "volume", "#f43f5e" if (init_muted or init_vol == 0) else "#ffffff", 13))
        self.lbl_bt_icon.setFixedSize(14, 14)

        self.lbl_vol_val = QLabel(tr(self._lang(), "mute") if init_muted else f"{init_vol}%")
        self.lbl_vol_val.setStyleSheet("font-size: 11px; color: #ffffff; font-weight: bold; font-family: 'Segoe UI';")

        self.lbl_bt_batt_icon = QLabel()
        self.lbl_bt_batt_icon.setPixmap(IconFactory.create_pixmap("battery_full", "#4ade80", 13))
        self.lbl_bt_batt_icon.setFixedSize(15, 13)
        self.lbl_bt_batt_icon.setVisible(False)

        self.lbl_bt_text = QLabel("")
        self.lbl_bt_text.setObjectName("BtPillText")
        self.lbl_bt_text.setStyleSheet("font-size: 10px; color: #cbd5e1; font-weight: bold; font-family: 'Segoe UI';")
        self.lbl_bt_text.setVisible(False)

        self.lbl_bt_chevron = QLabel()
        self.lbl_bt_chevron.setPixmap(IconFactory.create_pixmap("chevron_up", "#cbd5e1", 9))
        self.lbl_bt_chevron.setFixedSize(10, 12)

        chip_lay.addWidget(self.lbl_bt_icon)
        chip_lay.addWidget(self.lbl_vol_val)
        chip_lay.addWidget(self.lbl_bt_batt_icon)
        chip_lay.addWidget(self.lbl_bt_text)
        chip_lay.addWidget(self.lbl_bt_chevron)

        self.bottom_bar.addStretch(1)
        self.bottom_bar.addWidget(self.btn_seek_back)
        self.bottom_bar.addWidget(self.btn_prev)
        self.bottom_bar.addWidget(self.btn_play)
        self.bottom_bar.addWidget(self.btn_next)
        self.bottom_bar.addWidget(self.btn_seek_fwd)
        self.bottom_bar.addWidget(self.btn_next_track)
        self.bottom_bar.addStretch(1)
        self.bottom_bar.addWidget(self.audio_chip)

        # Resizable handle (Bottom-Right Size Grip)
        self.size_grip = QSizeGrip(self.container)
        self.size_grip.setFixedSize(14, 14)
        self.bottom_bar.addWidget(self.size_grip, alignment=Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)

        layout.addWidget(self.bottom_bar_widget)

        # Thin ~2px Interactive Seek Progress Bar along the very bottom edge
        self.seek_bar = ThinSeekBar(self.container)
        self.seek_bar.seek_requested.connect(self.seek_media_absolute)
        layout.addWidget(self.seek_bar)

        # Floating Hover-Reveal Controls for Pill / Dock shrunk tab (~48px):
        # [Zoom -] [Zoom +] [...] | [Minimize] [Expand/Restore] [Close]
        self.dock_controls_widget = QWidget(self.container)
        self.dock_controls_widget.setObjectName("DockControlsStrip")
        self.dock_controls_widget.setMouseTracking(True)
        dock_ctrl_lay = QHBoxLayout(self.dock_controls_widget)
        dock_ctrl_lay.setContentsMargins(4, 2, 4, 2)
        dock_ctrl_lay.setSpacing(2)

        self.btn_dock_zoom_out = ToolbarIconButton("zoom_out", "#cbd5e1", "#ffffff", icon_size=12, parent=self.dock_controls_widget)
        self.btn_dock_zoom_out.setFixedSize(24, 24)
        self.btn_dock_zoom_out.setToolTip(tr(self._lang(), "tip_zoom_out"))
        self.btn_dock_zoom_out.clicked.connect(lambda _checked=False: self.zoom_lyrics(-2))

        self.btn_dock_zoom_in = ToolbarIconButton("zoom_in", "#cbd5e1", "#ffffff", icon_size=12, parent=self.dock_controls_widget)
        self.btn_dock_zoom_in.setFixedSize(24, 24)
        self.btn_dock_zoom_in.setToolTip(tr(self._lang(), "tip_zoom_in"))
        self.btn_dock_zoom_in.clicked.connect(lambda _checked=False: self.zoom_lyrics(2))

        self.btn_dock_more = ToolbarIconButton("ellipsis", "#cbd5e1", "#ffffff", icon_size=12, parent=self.dock_controls_widget)
        self.btn_dock_more.setFixedSize(24, 24)
        self.btn_dock_more.setToolTip(tr(self._lang(), "menu_more_tip"))
        self.btn_dock_more.clicked.connect(lambda _checked=False: self._open_more_menu(self._dock_more_menu_pos()))

        self.dock_cap_sep = QFrame(self.dock_controls_widget)
        self.dock_cap_sep.setFixedSize(1, 14)
        self.dock_cap_sep.setStyleSheet("background-color: rgba(255, 255, 255, 0.22); border: none;")

        self.btn_dock_minimize = WindowCaptionButton("minimize", self.dock_controls_widget)
        self.btn_dock_minimize.setFixedSize(26, 24)
        self.btn_dock_minimize.setToolTip(tr(self._lang(), "tip_minimize"))
        self.btn_dock_minimize.clicked.connect(lambda _checked=False: self.showMinimized())

        self.btn_dock_restore = WindowCaptionButton("maximize", self.dock_controls_widget)
        self.btn_dock_restore.setFixedSize(26, 24)
        self.btn_dock_restore.setToolTip(tr(self._lang(), "tip_compact"))
        self.btn_dock_restore.clicked.connect(lambda _checked=False: self.set_dock_mode("off", save=True))

        self.btn_dock_close = WindowCaptionButton("close", self.dock_controls_widget)
        self.btn_dock_close.setFixedSize(26, 24)
        self.btn_dock_close.setToolTip(tr(self._lang(), "tip_close"))
        self.btn_dock_close.clicked.connect(lambda _checked=False: self.request_exit.emit())

        dock_ctrl_lay.addWidget(self.btn_dock_zoom_out)
        dock_ctrl_lay.addWidget(self.btn_dock_zoom_in)
        dock_ctrl_lay.addWidget(self.btn_dock_more)
        dock_ctrl_lay.addWidget(self.dock_cap_sep)
        dock_ctrl_lay.addWidget(self.btn_dock_minimize)
        dock_ctrl_lay.addWidget(self.btn_dock_restore)
        dock_ctrl_lay.addWidget(self.btn_dock_close)
        self.dock_controls_widget.setVisible(False)
        self.dock_controls_widget.raise_()

        self.outer_layout.addWidget(self.container)

    # ---------------------------------------------------------
    # Mode 1, Mode 2 & Mode 3 (Karaoke) Switching + Animated Video Toggle
    # ---------------------------------------------------------
    def _position_karaoke_video_btn(self):
        if not hasattr(self, "btn_karaoke_video") or not hasattr(self, "seg_mode"):
            return
        if self.display_mode != 3 or self._dock_mode != "off" or not self._controls_visible:
            self.btn_karaoke_video.setVisible(False)
            return
        pos = self.seg_mode.mapTo(self.container, QPoint(0, 0))
        w = self.seg_mode.width()
        h = self.seg_mode.height()
        if w <= 10:
            return
        btn_w = max(84, min(110, w))
        self.btn_karaoke_video.setGeometry(pos.x(), pos.y() + h + 5, btn_w, 24)
        self.btn_karaoke_video.setVisible(True)
        self.btn_karaoke_video.raise_()

    def _apply_lyrics_top_margin(self):
        """Reserves exact vertical top margin for floating [Video] pill, song title & optional Playlist pill."""
        if not hasattr(self, "lyrics_box"):
            return
        if self._dock_mode != "off" or self.is_compact:
            self.lyrics_box.setContentsMargins(6, 0, 6, 0)
            return
        has_pl_pill = bool(getattr(self, "_pill_playlist_title", ""))
        extra_pl = 28 if has_pl_pill else 0
        if self.display_mode == 1:
            top_m = 2
        elif self.display_mode == 2:
            top_m = 28 + extra_pl
        else:
            # Mode 3: Video ON reserves room for [Video] pill; Video OFF reserves [Video] pill + centered title
            top_m = 26 if self.karaoke_show_video else (58 + extra_pl)
        self.lyrics_box.setContentsMargins(4, top_m, 4, 2)

    def _compute_song_title_rect(self) -> QRect:
        """
        Computes exact destination geometry of the song title in container coordinates:
        - Video visible (Mode 1 or Mode 3 Video ON): centered directly underneath the 16:9 Video box.
        - Video hidden (Mode 2 or Mode 3 Video OFF): centered at the top above the lyrics.
        """
        cw = self.container.width()
        ch = self.container.height()
        if cw <= 40 or ch <= 40:
            return QRect()

        stage_g = self.split_stage.geometry()
        if stage_g.width() <= 40 or stage_g.height() <= 30:
            stage_g = QRect(16, 44, max(120, cw - 32), max(60, ch - 92))

        has_pl_pill = bool(getattr(self, "_pill_playlist_title", "")) and not self.is_compact
        has_video = (self.display_mode == 1) or (self.display_mode == 3 and self.karaoke_show_video)
        if has_video:
            _, right_r, _ = self.split_stage._split_rects()
            vr = self.video_display.get_video_rect(right_r.width(), right_r.height())
            th = 28
            tx = stage_g.x() + right_r.x() + int(round(vr.x()))
            ty = stage_g.y() + right_r.y() + int(round(vr.y() + vr.height())) + 6
            tw = max(140, int(round(vr.width())))
            reserve_below = 28 if has_pl_pill else 0
            max_y = stage_g.y() + stage_g.height() - th - reserve_below
            if ty > max_y:
                ty = max(stage_g.y(), max_y)
            return QRect(tx, ty, tw, th)

        # No video -> Top-Center cleanly above the lyrics!
        th = 26
        tx = stage_g.x() + 12
        tw = max(160, stage_g.width() - 24)
        if self.display_mode == 3:
            kv_bottom = self.btn_karaoke_video.geometry().bottom() if self.btn_karaoke_video.isVisible() else (stage_g.y() + 21)
            ty = max(stage_g.y() + 25, kv_bottom + 6)
        else:
            ty = max(stage_g.y() - 2, 36)
        return QRect(tx, ty, tw, th)

    def set_playlist_pill(self, playlist_dict):
        """Shows or updates the clickable Playlist Name pill button directly beneath the song title."""
        if isinstance(playlist_dict, dict) and playlist_dict.get("title"):
            self._pill_playlist_title = str(playlist_dict.get("title") or "").strip()
            self._pill_playlist_count = len(playlist_dict.get("tracks") or [])
        else:
            self._pill_playlist_title = ""
            self._pill_playlist_count = 0
        self._apply_lyrics_top_margin()
        self._update_song_title_position(animate=False)

    def _position_playlist_pill(self, title_rect: QRect):
        if not hasattr(self, "btn_playlist_pill"):
            return
        pl_title = getattr(self, "_pill_playlist_title", "")
        if self._dock_mode != "off" or self.is_compact or not pl_title or not title_rect.isValid() or title_rect.width() <= 20:
            self.btn_playlist_pill.setVisible(False)
            return

        count = int(getattr(self, "_pill_playlist_count", 0) or 0)
        suffix = f" ({count})" if count > 0 else ""
        full_label = f"{pl_title}{suffix}"
        max_pill_w = max(110, title_rect.width() - 8)
        fm = QFontMetrics(self.btn_playlist_pill.font())
        elided = fm.elidedText(full_label, Qt.TextElideMode.ElideRight, max(60, max_pill_w - 36))
        pill_w = min(max_pill_w, max(96, fm.horizontalAdvance(elided) + 38))
        pill_h = 24
        pill_x = title_rect.x() + max(0, (title_rect.width() - pill_w) // 2)
        pill_y = title_rect.y() + title_rect.height() + 4

        stage_g = self.split_stage.geometry()
        if stage_g.height() > 40:
            max_pill_y = stage_g.y() + stage_g.height() - pill_h
            if pill_y > max_pill_y:
                pill_y = max(title_rect.y() + title_rect.height() + 1, max_pill_y)

        self.btn_playlist_pill.setText(f" {elided}")
        self.btn_playlist_pill.setToolTip(
            tr(self._lang(), "pl_pill_tip", title=pl_title, count=count)
        )
        accent = self.adaptive_palette.get("accent_hex", "#38bdf8") if isinstance(self.adaptive_palette, dict) else "#38bdf8"
        self.btn_playlist_pill.setIcon(IconFactory.create_icon("playlist", accent, 11))
        self.btn_playlist_pill.setGeometry(pill_x, pill_y, pill_w, pill_h)
        self.btn_playlist_pill.setVisible(True)
        self.btn_playlist_pill.raise_()

    def _update_song_title_position(self, animate: bool = False):
        if not hasattr(self, "lbl_song_info"):
            return
        if self._dock_mode != "off" or self.is_compact:
            self.lbl_song_info.setVisible(False)
            if hasattr(self, "btn_playlist_pill"):
                self.btn_playlist_pill.setVisible(False)
            return
        self.lbl_song_info.setVisible(True)
        target = self._compute_song_title_rect()
        if target.isValid() and target.width() > 4:
            self.lbl_song_info.move_to_rect(target, animate=animate)
            self.lbl_song_info.raise_()
            self._position_playlist_pill(target)
            if self.btn_karaoke_video.isVisible():
                self.btn_karaoke_video.raise_()

    def _update_karaoke_video_btn_style(self, accent_hex: str = None):
        if not hasattr(self, "btn_karaoke_video"):
            return
        on = bool(self.karaoke_show_video)
        lang = self._lang()
        self.btn_karaoke_video.setObjectName("KaraokeVideoBtnActive" if on else "KaraokeVideoBtn")
        self.btn_karaoke_video.setIcon(IconFactory.create_icon("film", "#09090b" if on else "#f1f5f9", 12))
        self.btn_karaoke_video.setText(tr(lang, "btn_video"))
        self.btn_karaoke_video.setToolTip(
            tr(lang, "tip_karaoke_video_on" if on else "tip_karaoke_video_off")
        )
        self.btn_karaoke_video.style().unpolish(self.btn_karaoke_video)
        self.btn_karaoke_video.style().polish(self.btn_karaoke_video)

    def toggle_karaoke_video(self):
        if self.display_mode != 3:
            return
        self.karaoke_show_video = not self.karaoke_show_video
        self.settings["karaoke_show_video"] = self.karaoke_show_video
        self._update_karaoke_video_btn_style(self.adaptive_palette.get("accent_hex", "#38bdf8"))
        self._apply_lyrics_top_margin()
        if self.karaoke_show_video:
            self._trigger_track_media_load()
        # Animate video/lyrics AND glide song title simultaneously (under video <-> top center)!
        self.split_stage.set_video_visible(self.karaoke_show_video, animate=True)
        self._update_song_title_position(animate=True)
        self.settings_autosave.emit(self.settings)

    def _on_split_anim_progress(self, progress: float):
        self._karaoke_align_p = float(progress)
        if hasattr(self, "karaoke_widget"):
            self.karaoke_widget.set_align_progress(progress)
        if self.display_mode == 3:
            align_flags = (
                Qt.AlignmentFlag.AlignCenter
                if progress >= 0.72
                else (Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            )
            for lbl in (
                self.lbl_prev2, self.lbl_prev, self.lbl_active,
                self.lbl_active_romaji, self.lbl_active_trans,
                self.lbl_next, self.lbl_next2,
            ):
                if lbl.alignment() != align_flags:
                    lbl.setAlignment(align_flags)

    def _on_split_anim_finished(self, video_shown: bool):
        if not video_shown and self.display_mode != 1:
            # Stop MP4 video decoding AFTER fade-out animation completes to free CPU while preserving blurred backdrop
            self.video_display.stop_video(clear_artwork=False)
        self._position_karaoke_video_btn()
        if not getattr(self.lbl_song_info, "_animating", False):
            self._update_song_title_position(animate=False)
        self._fit_active_lyric_fonts()

    def set_display_mode(self, mode: int):
        mode = mode if mode in (1, 2, 3) else 1
        if mode == self.display_mode:
            return

        # Remember previous song-title geometry so it visibly glides to its new home (under video <-> top center)!
        prev_title_rect = QRect(self.lbl_song_info.geometry()) if hasattr(self, "lbl_song_info") else QRect()
        prev_has_video = (self.display_mode == 1) or (self.display_mode == 3 and self.karaoke_show_video)

        # Persist outgoing mode dimensions (skip when fullscreen so windowed geometry stays intact)
        if self.display_mode == 1:
            if not self.is_fullscreen:
                self.settings["mode1_w"] = self.width()
                self.settings["mode1_h"] = self.height()
        elif self.display_mode == 3:
            if not self.is_fullscreen:
                self.settings["mode3_w"] = self.width()
                self.settings["mode3_h"] = self.height()
        else:
            if not self.is_compact and not self.is_fullscreen:
                self.settings["win_w"] = self.width()
                self.settings["win_h"] = self.height()

        self.display_mode = mode
        self.settings["display_mode"] = mode
        next_has_video = (mode == 1) or (mode == 3 and self.karaoke_show_video)

        if self.display_mode in (1, 3) and self.is_compact:
            self.toggle_compact()

        if hasattr(self, "sync_timer") and self.sync_timer:
            self._update_render_timer_state()

        self._apply_mode_layout(resize_window=True)
        self.apply_settings(self.settings)
        self.settings_autosave.emit(self.settings)

        # Smoothly glide song title between Under-Video and Top-Center when switching modes!
        if prev_has_video != next_has_video and prev_title_rect.width() > 20:
            def _kick_title_glide(old_r=prev_title_rect):
                self._position_karaoke_video_btn()
                cw = max(160, self.container.width())
                ch = max(100, self.container.height())
                start_w = min(old_r.width(), cw - 24)
                start_x = max(8, min(old_r.x(), cw - start_w - 8))
                start_y = max(36, min(old_r.y(), ch - 46))
                self.lbl_song_info.setGeometry(start_x, start_y, start_w, old_r.height())
                self._update_song_title_position(animate=True)
            QTimer.singleShot(0, _kick_title_glide)

    def paintEvent(self, event):
        # Clear transparent backing store cleanly and draw lightweight soft outer shadow when windowed
        painter = QPainter(self)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)

        if not self.is_fullscreen:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            # Lightweight 4-layer soft drop shadow (~0.1ms vs 35ms for QGraphicsDropShadowEffect!)
            base = QRectF(self.container.geometry())
            for i, alpha in enumerate((18, 28, 40, 52)):
                spread = (4 - i) * 2.2
                r = base.adjusted(-spread, -spread + 2.0, spread, spread + 2.5)
                painter.setBrush(QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(r, 14.0 + spread * 0.6, 14.0 + spread * 0.6)
        painter.end()

    def toggle_fullscreen(self, force_exit: bool = False):
        """Toggle fullscreen/maximize across all 3 modes (Video, Lyric compact tab, Karaoke) using exact screen geometry."""
        if self._dock_mode != "off" and not force_exit:
            self.set_dock_mode("off", save=False)

        target_fs = False if force_exit else (not self.is_fullscreen)
        if target_fs == self.is_fullscreen:
            return

        self.is_fullscreen = target_fs

        if self.is_fullscreen:
            self.normal_mode1_geom = self.geometry()
            self.outer_layout.setContentsMargins(0, 0, 0, 0)
            self.container.set_corner_radius(0.0)
            self.size_grip.setVisible(False)

            screen = self.screen() or QApplication.primaryScreen()
            if screen:
                self.setGeometry(screen.geometry())
        else:
            self.outer_layout.setContentsMargins(10, 10, 10, 10)
            self.container.set_corner_radius(14.0)
            self.size_grip.setVisible(not self.is_locked)

            if self.normal_mode1_geom:
                self.setGeometry(self.normal_mode1_geom)

        if hasattr(self, "btn_fullscreen"):
            self.btn_fullscreen.set_kind("restore" if self.is_fullscreen else "maximize")
            self.btn_fullscreen.setToolTip(
                tr(self._lang(), "tip_exit_fullscreen" if self.is_fullscreen else "tip_fullscreen")
            )

        # Re-apply settings to switch opacity (1.0 in fullscreen vs bg_opacity when restored), acrylic & font scale
        self.apply_settings(self.settings)

        # Force immediate clean layout & backing store flush
        self.outer_layout.activate()
        self.container.updateGeometry()
        self.container.update()
        self.update()
        QTimer.singleShot(0, self._position_karaoke_video_btn)
        QTimer.singleShot(0, lambda: self._update_song_title_position(animate=False))
        QTimer.singleShot(20, self.repaint)

    def keyPressEvent(self, event):
        if (
            event.key() == Qt.Key.Key_D
            and (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
            and (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ):
            self.toggle_debug_overlay()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape and self.is_fullscreen:
            self.toggle_fullscreen(force_exit=True)
            event.accept()
            return
        if event.key() == Qt.Key.Key_F11:
            self.toggle_fullscreen()
            event.accept()
            return
        super().keyPressEvent(event)

    def _apply_mode_layout(self, resize_window: bool = True):
        is_m1 = (self.display_mode == 1)
        is_m2 = (self.display_mode == 2)
        is_m3 = (self.display_mode == 3)
        is_dock = (self._dock_mode != "off")
        show_video_now = (not is_dock) and (is_m1 or (is_m3 and self.karaoke_show_video))

        accent_hex = self.adaptive_palette.get("accent_hex", "#38bdf8")
        self.seg_mode.set_mode_state(self.display_mode, accent_hex)
        self._update_karaoke_video_btn_style(accent_hex)

        # Active line renderer: OutlinedLyricLabel in Mode 1/2, KaraokeLyricWidget in Mode 3
        self.lbl_active.setVisible(not is_m3)
        self.karaoke_widget.setVisible(is_m3)

        # Show/hide mode-specific controls
        self.btn_karaoke_video.setVisible(is_m3 and (not is_dock) and self._controls_visible)
        self._update_seek_buttons_visibility()
        self.container.set_blurred_mode(True)

        if hasattr(self, "sync_timer") and self.sync_timer:
            self._update_render_timer_state()

        # Reserve top breathing room for floating [Video] pill & top-centered song title
        self._apply_lyrics_top_margin()

        # Apply instant stage layout on mode change (smooth animation is for Mode 3 Video toggle!)
        self.split_stage.set_video_visible(show_video_now, animate=False)

        if not is_dock:
            self._suppress_resize_save = True
            try:
                if is_m1:
                    target_w = max(720, int(self.settings.get("mode1_w", 940)))
                    target_h = max(340, int(self.settings.get("mode1_h", 430)))
                    self.setMinimumSize(620, 300)
                    if resize_window and not self.is_fullscreen:
                        self.resize(target_w, target_h)
                elif is_m3:
                    target_w = max(680, int(self.settings.get("mode3_w", self.settings.get("mode1_w", 940))))
                    target_h = max(320, int(self.settings.get("mode3_h", self.settings.get("mode1_h", 430))))
                    self.setMinimumSize(540, 280)
                    if not show_video_now:
                        self.video_display.stop_video(clear_artwork=False)
                    if resize_window and not self.is_fullscreen:
                        self.resize(target_w, target_h)
                else:
                    target_w = max(360, int(self.settings.get("win_w", 680)))
                    target_h = max(140, int(self.settings.get("win_h", 220)))
                    self.setMinimumSize(280, 68)
                    self.video_display.stop_video(clear_artwork=False)
                    if resize_window and not self.is_fullscreen:
                        self.resize(target_w, target_h)
            finally:
                self._suppress_resize_save = False
        else:
            self.video_display.stop_video(clear_artwork=False)

        self._update_top_bar_responsiveness()
        self._trigger_track_media_load()

        # Refresh lyric line visibility, text & floating overlay positions
        self._refresh_visible_lines()
        QTimer.singleShot(0, self._position_karaoke_video_btn)
        QTimer.singleShot(0, lambda: self._update_song_title_position(animate=False))

    def _reset_track_artwork(self, clear_display: bool = True):
        """Clears previous track's blurred background & adaptive palette cleanly on song change."""
        self._artwork_priority = 0
        self.current_thumb_bytes = None
        self._current_video_req_key = None
        self.adaptive_palette = ThemeExtractor.DEFAULT_PALETTE.copy()
        self.container.set_blurred_background(QPixmap())
        self.video_display.set_border_color(QColor(255, 255, 255, 65))
        if clear_display:
            self.video_display.stop_video(clear_artwork=True)
        self.backdrop_updated.emit(QPixmap(), self.adaptive_palette)
        self.apply_settings(self.settings)

    def _maybe_apply_gsmtc_thumbnail(self, thumb_bytes: bytes):
        """
        Uses GSMTC thumbnail ONLY as a low-priority temporary fallback when no YouTube video artwork
        is loaded yet, and NEVER allows Chrome/Google placeholder logos or stale previous-song artwork
        to overwrite the real video background.
        """
        if not thumb_bytes:
            return
        if thumb_bytes == self._last_gsmtc_thumb_bytes:
            return
        self._last_gsmtc_thumb_bytes = thumb_bytes

        # Never let GSMTC overwrite real YouTube HD artwork or decoded video frames
        if self._artwork_priority >= 2:
            return
        # Never re-apply stale thumbnail carried over from the previous track
        if self._prev_track_gsmtc_bytes and thumb_bytes == self._prev_track_gsmtc_bytes:
            return
        # Never apply Google Chrome logo / Google G / tiny browser favicon / blank frame
        if ThemeExtractor.is_browser_placeholder_icon(thumb_bytes):
            return

        self.current_thumb_bytes = thumb_bytes
        self._artwork_priority = 1
        self._update_adaptive_theme_from_source(thumb_bytes)
        if self.video_display.fallback_pixmap.isNull():
            self.video_display.set_fallback_artwork(thumb_bytes)

    def _trigger_track_media_load(self):
        """
        Loads real YouTube HD video artwork (artwork_only=True when video pane is hidden, zero decoding)
        or full synchronized video stream + HD artwork (Mode 1, and Mode 3 Karaoke when Video is ON).
        """
        wants_video = (self.display_mode == 1) or (self.display_mode == 3 and self.karaoke_show_video)
        artwork_only = not wants_video
        if self.current_thumb_bytes and self._artwork_priority >= 1 and self.container.bg_pixmap.isNull():
            self._update_adaptive_theme_from_source(self.current_thumb_bytes)

        # In Mode 2, if we already have high-priority HD artwork for this track, no need to re-fetch
        if artwork_only and self._artwork_priority >= 2:
            return

        # Built-in YouTube Playlist mode: reuse already-resolved HLS video stream directly (zero duplicate yt-dlp!)
        if self._playlist_active:
            if wants_video and self._pl_cached_video_url and self._pl_cached_video_id == self.current_video_id:
                live_pos = (
                    (self._pl_audio_player.position() / 1000.0)
                    if (self._pl_audio_player and self._pl_audio_player.position() > 0)
                    else 0.0
                )
                is_pl = bool(
                    self._pl_audio_player
                    and self._pl_audio_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
                )
                self._current_video_req_key = self.video_display.load_direct_stream(
                    req_token=str(self._track_gen),
                    video_id=self.current_video_id,
                    video_url=self._pl_cached_video_url,
                    thumb_bytes=self.current_thumb_bytes,
                    position_sec=live_pos,
                    is_playing=is_pl,
                    artwork_only=False,
                )
            return

        req_token = str(self._track_gen)
        if self.current_media_state and self.current_media_state.title:
            track_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
            self._current_video_req_key = self.video_display.load_track(
                title=self.current_media_state.title,
                artist=self.current_media_state.artist,
                thumb_bytes=self.current_thumb_bytes,
                video_id=self.current_video_id,
                position_sec=self.current_media_state.get_current_position(),
                is_playing=self.current_media_state.is_playing,
                req_token=req_token,
                artwork_only=artwork_only,
                duration=track_dur,
            )
        elif self.current_lyrics and self.current_lyrics.get("title"):
            self._current_video_req_key = self.video_display.load_track(
                title=self.current_lyrics.get("title", ""),
                artist=self.current_lyrics.get("artist", ""),
                thumb_bytes=self.current_thumb_bytes,
                video_id=self.current_video_id,
                position_sec=0.0,
                is_playing=False,
                req_token=req_token,
                artwork_only=artwork_only,
            )

    def _trigger_mode1_media_load(self):
        self._trigger_track_media_load()

    def _on_video_id_resolved(self, req_key: str, vid: str):
        """Locks the resolved YouTube video_id for the current song so Karaoke Video toggle NEVER switches videos."""
        if not vid:
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        if not self.current_video_id:
            self.current_video_id = vid
            if not getattr(self, "_track_offset_user_set", False):
                saved_off = self._lookup_saved_track_offset(video_id=vid)
                if saved_off is not None:
                    self.settings["sync_offset"] = saved_off
                    self._last_applied_sync_offset = saved_off
                    if self.current_lyrics:
                        self.current_lyrics["sync_offset"] = saved_off
                        self.current_lyrics["user_sync_offset"] = True
                    self.update_lyric_display()

    def _is_lyric_fetch_inflight(self) -> bool:
        return bool(
            (hasattr(self, "_track_debounce_timer") and self._track_debounce_timer.isActive())
            or (self.lyric_fetch_worker is not None and self.lyric_fetch_worker.isRunning())
        )

    def _on_youtube_original_title_resolved(self, req_key: str, vid: str, orig_title: str, orig_author: str):
        """
        Receives the true untranslated YouTube video title from oEmbed (defeating YouTube's English
        auto-translation like 'Hằng ssi - LETTING GO' -> 'Hằng ssi - NHẸ BUÔNG | Official Music Video').
        """
        if not orig_title:
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        self._resolved_orig_title = orig_title.strip()
        self._resolved_orig_artist = (orig_author or "").strip()
        # Never interrupt a running initial fetch; _on_lyrics_fetched will call this if initial fetch fails!
        if not (self._is_lyric_fetch_inflight() and self.current_lyrics is None):
            self._maybe_retry_lyrics_with_orig_title()

    def _on_ytdlp_track_metadata_resolved(self, req_key: str, vid: str, meta: dict):
        """Captures structured track/artist/album, description credits & caption URL from yt-dlp."""
        if not isinstance(meta, dict):
            return
        has_credit = bool(
            meta.get("track") or meta.get("artist") or meta.get("description_track") or meta.get("description_artist")
        )
        has_caption = bool(meta.get("caption_url"))
        if not has_credit and not has_caption:
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        self._resolved_ytdlp_meta = dict(meta)
        if has_credit and self.current_media_state and self.current_media_state.title:
            self.lbl_song_info.setText(
                format_clean_display_title(
                    self.current_media_state.title,
                    self.current_media_state.artist,
                    ytdlp_meta=self._resolved_ytdlp_meta,
                )
            )
        # Never cancel an in-flight initial lyric fetch; wait for _on_lyrics_fetched to retry if needed!
        if self._is_lyric_fetch_inflight() and self.current_lyrics is None:
            return
        retried = False
        if has_credit:
            retried = self._maybe_retry_lyrics_with_ytdlp_meta(video_id=vid or self.current_video_id or "")
        if not retried and has_caption:
            cur_uncertain = (
                self.current_lyrics is None
                or bool(self.current_lyrics.get("uncertain"))
                or not bool(self.current_lyrics.get("has_real_timestamps"))
            )
            if cur_uncertain:
                self._maybe_identify_by_opening_lyrics(manual=False)

    def _maybe_retry_lyrics_with_ytdlp_meta(self, video_id: str = "") -> bool:
        meta = getattr(self, "_resolved_ytdlp_meta", None)
        if not isinstance(meta, dict) or not (
            meta.get("track") or meta.get("artist") or meta.get("description_track") or meta.get("description_artist")
        ):
            return False
        if getattr(self, "_ytdlp_meta_retried_gen", -1) == self._track_gen:
            return False
        if self._is_lyric_fetch_inflight():
            return False
        if self.current_lyrics:
            src_str = str(self.current_lyrics.get("source") or "")
            if self.current_lyrics.get("pinned") or ("Manual" in src_str) or ("Custom" in src_str):
                return False
            if self.current_lyrics.get("has_real_timestamps") and float(self.current_lyrics.get("confidence", 0.0)) >= 0.72:
                return False
        if not self.current_media_state:
            return False
        self._ytdlp_meta_retried_gen = self._track_gen
        cur_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
        print(f"[Overlay] Retrying lyrics using yt-dlp structured metadata: {meta}")
        self._start_async_lyric_fetch(
            self._track_gen,
            self.current_media_state.title,
            self.current_media_state.artist,
            cur_dur,
            is_recheck=(self.current_lyrics is not None),
            video_id=video_id or self.current_video_id or "",
            ytdlp_meta=meta,
        )
        return True

    def _maybe_retry_lyrics_with_orig_title(self) -> bool:
        """Retries lyric search using YouTube's true untranslated title when auto-translated title yielded no lyrics."""
        orig_t = (getattr(self, "_resolved_orig_title", "") or "").strip()
        if not orig_t or not self.current_media_state:
            return False
        if getattr(self, "_orig_title_retried_gen", -1) == self._track_gen:
            return False
        if self._is_lyric_fetch_inflight():
            return False
        cur_t = (self.current_media_state.title or "").strip()
        orig_a = (getattr(self, "_resolved_orig_artist", "") or self.current_media_state.artist or "").strip()
        if orig_t.lower() == cur_t.lower():
            return False
        # Skip redundant retry if parsed core song title is already identical (e.g. only trailing '- Label' differed)
        p_orig = parse_track_metadata(orig_t, orig_a)
        p_cur = parse_track_metadata(cur_t, self.current_media_state.artist or "")
        if p_orig.title and p_cur.title and p_orig.title.strip().lower() == p_cur.title.strip().lower():
            return False
        # Skip if user manually applied custom lyrics or we already have synced lyrics!
        if self.current_lyrics:
            src_str = str(self.current_lyrics.get("source") or "")
            if ("Manual" in src_str) or ("Custom" in src_str) or self.current_lyrics.get("has_real_timestamps"):
                return False
        self._orig_title_retried_gen = self._track_gen
        cur_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
        print(f"[Overlay] Retrying lyrics with original untranslated YouTube title: '{orig_t}' (was '{cur_t}')")
        self._start_async_lyric_fetch(
            self._track_gen,
            orig_t,
            orig_a,
            cur_dur,
            is_recheck=(self.current_lyrics is not None),
        )
        return True

    def _on_youtube_intro_offset_resolved(self, req_key: str, vid: str, intro_sec: float):
        """Stores SponsorBlock non-music MV intro length and aligns studio-timed lyrics cleanly."""
        if intro_sec < 3.0:
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        self._pending_yt_intro_sec = float(intro_sec)
        self._maybe_apply_mv_intro_offset()

    def _maybe_apply_mv_intro_offset(self):
        """
        Automatically delays studio-timed lyrics on YouTube Official MVs that have a verified
        non-music cinematic intro (e.g. 12.15s intro before music starts) so lyrics wait at
        'Intro' until vocals actually begin — without ever shifting MV-timed or user-tuned songs!
        """
        intro_sec = float(getattr(self, "_pending_yt_intro_sec", 0.0) or 0.0)
        if intro_sec < 3.0 or not self.current_lyrics:
            return
        if not self.current_lyrics.get("has_real_timestamps"):
            return
        src_str = str(self.current_lyrics.get("source") or "")
        if ("Manual" in src_str) or ("Custom" in src_str):
            return
        # Never overwrite a user's manual sync offset or an already-applied auto intro offset
        if self.current_lyrics.get("user_sync_offset") or self.current_lyrics.get("_mv_intro_applied"):
            return
        if abs(float(self.current_lyrics.get("sync_offset") or 0.0)) >= 0.5:
            return

        vid_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0) if self.current_media_state else 0.0
        if vid_dur <= 30.0:
            return
        src_dur = float(self.current_lyrics.get("source_duration") or 0.0)
        lines = self.current_lyrics.get("lines") or []
        if len(lines) < 5:
            return
        t_last = float(lines[-1]["time"])

        # Only apply when video is genuinely longer than the studio LRC (proving LRC lacks the MV intro!)
        # Strictly cap applied delay by (vid_dur - src_dur) so we NEVER over-delay lyrics behind the singer!
        effective_intro = 0.0
        if src_dur > 30.0:
            extra_dur = max(0.0, vid_dur - src_dur)
            if extra_dur >= max(3.0, intro_sec * 0.45):
                effective_intro = min(intro_sec, extra_dur)
        else:
            if (vid_dur - t_last) >= (intro_sec + 4.0):
                effective_intro = intro_sec

        if effective_intro >= 3.0:
            auto_off = -round(min(effective_intro, 45.0), 2)
            self.current_lyrics["sync_offset"] = auto_off
            self.current_lyrics["_mv_intro_applied"] = True
            self.settings["sync_offset"] = auto_off
            self._last_applied_sync_offset = auto_off
            self.current_line_index = -99
            print(f"[Overlay] Applied MV cinematic intro sync offset {auto_off:+.2f}s (vid_dur={vid_dur:.1f}s, src_dur={src_dur:.1f}s)")
            self.update_lyric_display()

    def _on_hd_artwork_ready(self, req_key: str, img_bytes: bytes):
        if not img_bytes:
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        self.current_thumb_bytes = img_bytes
        self._artwork_priority = 2
        self._update_adaptive_theme_from_source(img_bytes)

    def _on_video_frame_artwork_ready(self, req_key: str, qimg):
        if qimg is None or qimg.isNull():
            return
        if req_key and self._current_video_req_key and req_key != self._current_video_req_key:
            return
        if self._artwork_priority >= 2:
            return
        self._artwork_priority = 2
        self._update_adaptive_theme_from_source(qimg)

    def _update_adaptive_theme_from_source(self, source):
        if source is None:
            return
        palette = ThemeExtractor.extract_adaptive_palette(source)
        self.adaptive_palette = palette
        scrim_alpha = max(0.50, min(0.65, float(self.settings.get("acrylic_tint_alpha", 0.58) or 0.58)))
        blurred = ThemeExtractor.create_blurred_background(
            source,
            target_w=max(480, self.width()),
            target_h=max(270, self.height()),
            blur_radius=28,
            scrim_rgb=palette.get("scrim_rgb"),
            scrim_alpha=scrim_alpha,
        )
        self.container.set_blurred_background(blurred, palette.get("accent_hex"))
        c = QColor(palette.get("accent_hex", "#ffffff"))
        c.setAlpha(110)
        self.video_display.set_border_color(c)
        self.backdrop_updated.emit(blurred, palette)
        self.apply_settings(self.settings)

    def _update_adaptive_theme_from_bytes(self, img_bytes: bytes):
        self._update_adaptive_theme_from_source(img_bytes)

    def zoom_lyrics(self, delta_px: int):
        """Zoom In / Zoom Out across Mode 1/2/3 AND Pill/Dock mode, scaling font & compact window dimensions."""
        curr_size = int(self.settings.get("font_size", 22))
        new_size = max(12, min(54, curr_size + delta_px))
        if new_size == curr_size:
            return

        self.settings["font_size"] = new_size

        if self._dock_mode != "off" and not self.is_locked:
            # In Pill/Dock mode, widen/narrow the pill symmetrically while keeping its compact ~48px height
            screen = self.screen() or QApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
            old_w = self.width()
            new_w = max(320, min(avail.width() - 16, old_w + (delta_px * 22)))
            new_x = max(avail.x(), min(avail.x() + avail.width() - new_w, self.x() - (new_w - old_w) // 2))
            self._suppress_resize_save = True
            try:
                self.setGeometry(new_x, self.y(), new_w, self.height())
            finally:
                self._suppress_resize_save = False
        elif self.display_mode == 2 and not self.is_locked and not self.is_compact and not self.is_fullscreen:
            # Proportionally scale window when in Mode 2 (and not locked/fullscreen)
            scale_w = self.width() + (delta_px * 18)
            scale_h = self.height() + (delta_px * 8)
            new_w = max(320, min(1400, scale_w))
            new_h = max(110, min(600, scale_h))
            self.resize(new_w, new_h)
            self.settings["win_w"] = new_w
            self.settings["win_h"] = new_h

        self.apply_settings(self.settings)
        self.settings_autosave.emit(self.settings)

    def wheelEvent(self, event):
        # Support Ctrl + Mouse Wheel to zoom in/out smoothly in Mode 2 (or anywhere)
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 2 if event.angleDelta().y() > 0 else -2
            self.zoom_lyrics(delta)
            event.accept()
            return
        super().wheelEvent(event)

    # ---------------------------------------------------------
    # Volume Controls (Live Sync with Active Windows Audio Device)
    # ---------------------------------------------------------
    def _refresh_active_audio_device(self) -> bool:
        """Refreshes cached active Windows output device key/name. Returns True if device key changed."""
        try:
            dev_key = self.volume_manager.get_device_key() or "default"
            dev_name = self.volume_manager.get_device_name() or ""
        except Exception:
            dev_key = "default"
            dev_name = ""
        changed = (dev_key != getattr(self, "_active_device_key", "default"))
        self._active_device_key = dev_key
        if dev_name:
            self._active_device_name = dev_name
        return changed

    def sync_system_volume(self):
        """Syncs merged audio chip (volume %, output icon, BT battery) in real time with Windows audio."""
        if not hasattr(self, "audio_chip"):
            return
        try:
            vol, muted, dev_name = self.volume_manager.get_state()
        except Exception:
            return

        dev_changed = self._refresh_active_audio_device()
        state = (vol, muted, dev_name, self._active_device_key)
        if state == getattr(self, "_last_vol_state", None):
            return
        self._last_vol_state = state
        self._cur_vol_pct = int(vol)
        self._cur_vol_muted = bool(muted)

        status_txt = tr(self._lang(), "mute") if muted else f"{vol}%"
        self.lbl_vol_val.setText(status_txt)
        self.update_volume_icon(vol, muted, dev_name)
        self._refresh_audio_chip_tooltip(dev_name)

        if dev_changed and self.current_media_state:
            self.update_lyric_display()

    def _refresh_audio_chip_tooltip(self, dev_name: str = ""):
        if not hasattr(self, "audio_chip"):
            return
        lang = self._lang()
        status_txt = tr(lang, "mute") if self._cur_vol_muted else f"{self._cur_vol_pct}%"
        parts = []
        if dev_name:
            parts.append(tr(lang, "tip_vol_dev", dev=dev_name, status=status_txt))
        bt_tip = getattr(self, "_bt_tooltip_summary", "")
        if bt_tip:
            parts.append(bt_tip)
        parts.append(tr(lang, "chip_audio_tip"))
        self.audio_chip.setToolTip("\n".join(parts))

    def _update_bt_pill_output_icon(self, active_dev_name: str = ""):
        """Reflects active output (mute / Bluetooth headphones / speakers) inside the merged audio chip."""
        self.update_volume_icon(self._cur_vol_pct, self._cur_vol_muted, active_dev_name)

    def toggle_audio_output_popup(self):
        """Slides up the unified Volume + Output Device + Bluetooth Battery popup above the audio chip."""
        if self._audio_popup is not None:
            try:
                was_vis = self._audio_popup.isVisible()
                self._audio_popup.dismiss()
            except Exception:
                was_vis = False
            self._audio_popup = None
            if was_vis:
                return

        if (time.monotonic() - getattr(self, "_audio_popup_closed_at", 0.0)) < 0.22:
            return

        bt_name = (self.current_bt_state.device_name or "") if (self.current_bt_state and self.current_bt_state.connected) else ""
        devices = self.volume_manager.list_output_devices(bt_device_name=bt_name)
        accent_hex = self.adaptive_palette.get("accent_hex", "#38bdf8")

        popup = AudioOutputPopup(
            devices,
            accent_hex=accent_hex,
            app_lang=self._lang(),
            volume=self._cur_vol_pct,
            muted=self._cur_vol_muted,
            bt_state=self.current_bt_state,
            parent=self,
        )
        popup.device_selected.connect(self._on_audio_device_selected)
        popup.volume_changed.connect(self.on_volume_slider_changed)
        popup.mute_toggled.connect(self.toggle_volume_mute)
        popup.closed.connect(self._on_audio_popup_closed)
        self._audio_popup = popup
        # Keep controls visible while popup is open
        self._hover_hide_timer.stop()
        # Anchor aligned right with audio_chip so popup opens cleanly above bottom-right chip
        chip_top_right = self.audio_chip.mapToGlobal(QPoint(self.audio_chip.width(), 0))
        anchor = QPoint(chip_top_right.x() - popup.width(), chip_top_right.y())
        popup.show_slide_up(anchor, animate=True)

    def _on_audio_popup_closed(self):
        self._audio_popup = None
        self._audio_popup_closed_at = time.monotonic()
        # Reset any stale edge/drag state so hover cursors & buttons remain 100% responsive immediately
        self.active_edge = None
        self.drag_position = QPoint()
        self.unsetCursor()
        self._bump_hover_timer()

    def _on_audio_device_selected(self, dev_id: str):
        """Switches active Windows playback output immediately without toggling Bluetooth."""
        if not dev_id:
            return
        ok = self.volume_manager.set_default_output_device(dev_id)
        if ok:
            self._last_vol_state = None
            self.sync_system_volume()
            QTimer.singleShot(120, self.sync_system_volume)

    def on_volume_slider_changed(self, value: int):
        val = max(0, min(100, int(value)))
        self.volume_manager.set_volume(val)
        is_mute = (val == 0) or self.volume_manager.is_muted()
        self._cur_vol_pct = val
        self._cur_vol_muted = bool(is_mute)
        self.lbl_vol_val.setText(tr(self._lang(), "mute") if (is_mute and val > 0) else f"{val}%")
        dev_name = self.volume_manager.get_device_name()
        self.update_volume_icon(val, is_mute, dev_name)
        self._last_vol_state = (val, is_mute, dev_name, self._active_device_key)

    def toggle_volume_mute(self):
        new_mute = self.volume_manager.toggle_mute()
        curr_vol, _, dev_name = self.volume_manager.get_state()
        self._cur_vol_pct = int(curr_vol)
        self._cur_vol_muted = bool(new_mute)
        self.update_volume_icon(curr_vol, new_mute, dev_name)
        self.lbl_vol_val.setText(tr(self._lang(), "mute") if new_mute else f"{curr_vol}%")
        self._last_vol_state = (curr_vol, new_mute, dev_name, self._active_device_key)

    def update_volume_icon(self, vol_percent: int, is_muted: bool, active_dev_name: str = ""):
        if not hasattr(self, "lbl_bt_icon"):
            return
        low = (active_dev_name or self._active_device_name or "").lower()
        bt_name = (self.current_bt_state.device_name or "").lower() if (self.current_bt_state and self.current_bt_state.connected) else ""
        is_hp = any(k in low for k in ("headphone", "headset", "earphone", "bluetooth", "airpods", "buds", "tws", "tai nghe"))
        if not is_hp and bt_name and len(bt_name) >= 3:
            is_hp = (bt_name in low) or any(w in low for w in bt_name.split() if len(w) >= 4)
        self._is_bt_output_active = bool(
            (is_hp and any(k in low for k in ("bluetooth", "airpods", "buds", "tws", "hands-free", "a2dp")))
            or (is_hp and bool(bt_name))
        )
        accent_hex = self.adaptive_palette.get("accent_hex", "#38bdf8")
        if is_muted or vol_percent == 0:
            self.lbl_bt_icon.setPixmap(IconFactory.create_pixmap("mute", "#f43f5e", 13))
        elif is_hp:
            self.lbl_bt_icon.setPixmap(IconFactory.create_pixmap("headphones", accent_hex, 13))
        else:
            self.lbl_bt_icon.setPixmap(IconFactory.create_pixmap("volume", "#ffffff", 13))

    def _lang(self) -> str:
        return (self.settings.get("app_lang") or "vi") if isinstance(self.settings, dict) else "vi"

    def _apply_ui_language(self, lang: str):
        """Applies the selected App UI Language live to all buttons, tooltips, segmented switcher & idle text."""
        lang = lang or "vi"
        self.setWindowTitle(tr(lang, "app_title", ver=APP_VERSION))
        if hasattr(self, "seg_mode"):
            self.seg_mode.set_language(lang)
        if hasattr(self, "video_display"):
            self.video_display.set_language(lang)
        if hasattr(self, "btn_karaoke_video"):
            self.btn_karaoke_video.setText(tr(lang, "btn_video"))
            self.btn_karaoke_video.setToolTip(
                tr(lang, "tip_karaoke_video_on" if self.karaoke_show_video else "tip_karaoke_video_off")
            )
        if hasattr(self, "btn_prev"):
            self._update_bottom_bar_labels()
            self.btn_seek_back.setToolTip(tr(lang, "tip_seek_back_10"))
            self.btn_prev.setToolTip(tr(lang, "tip_prev"))
            self.btn_play.setToolTip(tr(lang, "tip_play"))
            self.btn_next.setToolTip(tr(lang, "tip_next"))
            self.btn_seek_fwd.setToolTip(tr(lang, "tip_seek_fwd_10"))
            self.btn_next_track.setToolTip(tr(lang, "tip_next_track"))
        if hasattr(self, "btn_wrong_lyrics"):
            self.btn_wrong_lyrics.setText(tr(lang, "btn_wrong_lyrics"))
            self.btn_wrong_lyrics.setToolTip(tr(lang, "tip_wrong_lyrics"))
        if hasattr(self, "btn_zoom_out"):
            self.btn_zoom_out.setToolTip(tr(lang, "tip_zoom_out"))
            self.btn_zoom_in.setToolTip(tr(lang, "tip_zoom_in"))
        if hasattr(self, "btn_settings"):
            self.btn_settings.setToolTip(tr(lang, "tip_settings"))
            self.btn_lock.setToolTip(tr(lang, "tip_locked" if self.is_locked else "tip_lock"))
            self.btn_more.setToolTip(tr(lang, "menu_more_tip"))
        if hasattr(self, "btn_minimize"):
            self.btn_minimize.setToolTip(tr(lang, "tip_minimize"))
            self.btn_fullscreen.setToolTip(
                tr(lang, "tip_exit_fullscreen" if self.is_fullscreen else "tip_fullscreen")
            )
            self.btn_close.setToolTip(tr(lang, "tip_close"))
        if hasattr(self, "btn_dock_restore"):
            self.btn_dock_zoom_out.setToolTip(tr(lang, "tip_zoom_out"))
            self.btn_dock_zoom_in.setToolTip(tr(lang, "tip_zoom_in"))
            self.btn_dock_more.setToolTip(tr(lang, "menu_more_tip"))
            self.btn_dock_minimize.setToolTip(tr(lang, "tip_minimize"))
            self.btn_dock_restore.setToolTip(tr(lang, "tip_compact"))
            self.btn_dock_close.setToolTip(tr(lang, "tip_close"))
        if hasattr(self, "audio_chip"):
            self._refresh_audio_chip_tooltip(self._active_device_name)
        # Update idle placeholders if no track is playing yet
        if not self.current_media_state and not self.current_lyrics:
            if hasattr(self, "lbl_song_info"):
                self.lbl_song_info.setText(tr(lang, "waiting_music"))
            if hasattr(self, "lbl_active"):
                self.lbl_active.setText(tr(lang, "waiting_sources"))
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_static_text(tr(lang, "waiting_sources"))
        QTimer.singleShot(0, self._position_karaoke_video_btn)

    # ---------------------------------------------------------
    # Styling & Settings
    # ---------------------------------------------------------
    def apply_settings(self, settings: dict):
        self.settings = settings
        # Defer heavy QSS/opacity re-application while user is actively dragging/resizing window via DWM
        # so UpdateLayeredWindow never fires mid-drag and snaps the window backwards!
        if getattr(self, "_in_size_move", False):
            self._pending_settings_after_move = True
            return
        new_mode = int(settings.get("display_mode", self.display_mode))
        if new_mode in (1, 2, 3) and new_mode != self.display_mode:
            self.display_mode = new_mode
            self._apply_mode_layout(resize_window=True)

        self._apply_ui_language(self._lang())

        font_family = settings.get("font_family", "Segoe UI")
        font_size = int(settings.get("font_size", 22))
        bg_opacity = float(settings.get("bg_opacity", 0.75))
        align_mode = int(settings.get("align_mode", 0))
        line_mode = int(settings.get("line_mode", 1))

        # Set Window Opacity: 100% solid (1.0) in Fullscreen (all 3 modes), automatic bg_opacity when windowed!
        if self.is_fullscreen:
            self.setWindowOpacity(1.0)
        else:
            self.setWindowOpacity(max(0.15, bg_opacity))

        is_stage_mode = (self.display_mode in (1, 3))

        if is_stage_mode:
            # Mode 1 & Mode 3 (Karaoke): Left-aligned when Video is ON, Centered when Mode 3 Video is OFF
            if self.display_mode == 3 and not self.karaoke_show_video:
                align_flags = Qt.AlignmentFlag.AlignCenter
            else:
                align_flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            color_hi = self.adaptive_palette.get("active_color", "#7dd3fc")
            color_sub = self.adaptive_palette.get("sub_color", "rgba(255, 255, 255, 0.78)")
            color_far = self.adaptive_palette.get("far_color", "rgba(255, 255, 255, 0.42)")
            accent_hex = self.adaptive_palette.get("accent_hex", "#38bdf8")

            self.lbl_prev2.setVisible(True)
            self.lbl_prev.setVisible(True)
            self.lbl_next.setVisible(True)
            self.lbl_next2.setVisible(True)

            has_blur = not self.container.bg_pixmap.isNull()
            bg_alpha = 1.0 if self.is_fullscreen else bg_opacity
            container_bg = "transparent" if has_blur else f"rgba(15, 23, 42, {bg_alpha:.2f})"
            container_border = "none" if (has_blur or self.is_fullscreen) else "1px solid rgba(255, 255, 255, 0.15)"
            container_radius = "0px" if self.is_fullscreen else "14px"
            active_font_size = max(24, font_size + 10) if self.is_fullscreen else max(18, font_size + 2)
        else:
            # Mode 2: Centered lyric-only tab with the SAME blurred video backdrop & adaptive color as Mode 1!
            align_flags = Qt.AlignmentFlag.AlignCenter
            if align_mode == 1:
                align_flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            elif align_mode == 2:
                align_flags = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter

            has_blur = not self.container.bg_pixmap.isNull()
            if has_blur or self._artwork_priority >= 1:
                color_hi = self.adaptive_palette.get("active_color", "#7dd3fc")
                color_sub = self.adaptive_palette.get("sub_color", "rgba(255, 255, 255, 0.78)")
                color_far = self.adaptive_palette.get("far_color", "rgba(255, 255, 255, 0.42)")
                accent_hex = self.adaptive_palette.get("accent_hex", "#38bdf8")
            else:
                color_hi = settings.get("color_highlight", "#38bdf8")
                color_sub = "#ffffff"
                color_far = "rgba(255, 255, 255, 0.5)"
                accent_hex = "#38bdf8"

            self.lbl_prev2.setVisible(False)
            self.lbl_prev.setVisible(line_mode == 2)
            self.lbl_next.setVisible(line_mode >= 1)
            self.lbl_next2.setVisible(False)

            bg_alpha = 1.0 if self.is_fullscreen else bg_opacity
            container_bg = "transparent" if has_blur else f"rgba(15, 23, 42, {bg_alpha:.2f})"
            container_border = "none" if (has_blur or self.is_fullscreen) else "1px solid rgba(255, 255, 255, 0.15)"
            container_radius = "0px" if self.is_fullscreen else "14px"
            active_font_size = max(24, font_size + 10) if self.is_fullscreen else font_size

        if not getattr(self.split_stage, "_animating", False):
            for lbl in [
                self.lbl_prev2, self.lbl_prev, self.lbl_active,
                self.lbl_active_romaji, self.lbl_active_trans,
                self.lbl_next, self.lbl_next2
            ]:
                lbl.setAlignment(align_flags)

        # Multi-script font fallback stack for crisp Japanese, Korean, Chinese, Thai, Cyrillic & Vietnamese rendering
        font_stack = f"'{font_family}', 'Yu Gothic UI', 'Meiryo UI', 'Malgun Gothic', 'Microsoft YaHei UI', 'Leelawadee UI', 'Segoe UI', sans-serif"
        families = [font_family, "Yu Gothic UI", "Meiryo UI", "Malgun Gothic", "Microsoft YaHei UI", "Leelawadee UI", "Segoe UI"]
        romaji_font_size = max(12, active_font_size - 3)
        trans_font_size = max(14, active_font_size - 1)
        trans_gap_top = 16 if self.is_fullscreen else 10

        self._base_active_font_size = active_font_size
        self._active_color_hi = color_hi
        self._active_color_sub = color_sub
        self._active_color_far = color_far
        self._active_font_stack = font_stack
        self._active_font_family = font_family

        # Update Segmented Mode Switcher, Karaoke Video toggle pill, SeekBar & floating Song Title theme
        self.seg_mode.set_mode_state(self.display_mode, accent_hex)
        self._update_karaoke_video_btn_style(accent_hex)
        if hasattr(self, "seek_bar"):
            self.seek_bar.set_accent(accent_hex)
        if hasattr(self, "lbl_song_info") and hasattr(self.lbl_song_info, "set_theme"):
            self.lbl_song_info.set_theme(accent_hex, 15 if self.is_fullscreen else 13)
        if hasattr(self, "karaoke_widget"):
            self.karaoke_widget.set_style(families, active_font_size, color_hi)
            if not getattr(self.split_stage, "_animating", False):
                self.karaoke_widget.set_align_progress(
                    1.0 if (self._dock_mode != "off" or (self.display_mode == 3 and not self.karaoke_show_video)) else 0.0
                )

        trans_enabled = bool(self.settings.get("enable_translation", True))
        # In Pill/Dock mode, keep strictly single active lyric line visible
        if self._dock_mode != "off":
            self.lbl_prev2.setVisible(False)
            self.lbl_prev.setVisible(False)
            self.lbl_next.setVisible(False)
            self.lbl_next2.setVisible(False)
            self.lbl_active_romaji.setVisible(False)
            self.lbl_active_trans.setVisible(False)
            self.lbl_active.setAlignment(Qt.AlignmentFlag.AlignCenter)

        qss = f"""
            #GlassContainer {{
                background-color: {container_bg};
                border: {container_border};
                border-radius: {container_radius};
            }}
            #ActiveLyric {{
                font-family: {font_stack};
                font-size: {active_font_size}px;
                font-weight: bold;
                color: {color_hi};
                padding: 2px 0 1px 0;
            }}
            #ActiveRomaji {{
                font-family: {font_stack};
                font-size: {romaji_font_size}px;
                font-weight: 600;
                color: rgba(255, 255, 255, 0.92);
                letter-spacing: 0.3px;
                padding: 0 0 2px 0;
            }}
            #ActiveTransLyric {{
                font-family: {font_stack};
                font-size: {trans_font_size}px;
                font-weight: bold;
                color: #ffffff;
                padding: {trans_gap_top}px 0 4px 0;
            }}
            #PrevLyric, #NextLyric {{
                font-family: {font_stack};
                font-size: {max(12, active_font_size - 6)}px;
                color: {color_sub};
                padding: 3px 0;
            }}
            #FarLyric {{
                font-family: {font_stack};
                font-size: {max(11, active_font_size - 9)}px;
                color: {color_far};
                padding: 1px 0;
            }}
            #KaraokeVideoBtn {{
                background-color: rgba(15, 23, 42, 0.68);
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.24);
                border-radius: 6px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: bold;
            }}
            #KaraokeVideoBtn:hover {{
                background-color: rgba(255, 255, 255, 0.20);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.42);
            }}
            #KaraokeVideoBtnActive {{
                background-color: {accent_hex};
                color: #09090b;
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 6px;
                padding: 2px 8px;
                font-size: 11px;
                font-weight: bold;
            }}
            #KaraokeVideoBtnActive:hover {{
                background-color: {accent_hex};
                border: 1px solid rgba(255, 255, 255, 0.55);
            }}
            #ToolIconBtn {{
                background-color: transparent;
                color: #cbd5e1;
                border: none;
                border-radius: 5px;
            }}
            #ToolIconBtn:hover {{
                background-color: rgba(255, 255, 255, 0.14);
                color: #ffffff;
            }}
            #ToolIconBtn:pressed {{
                background-color: rgba(255, 255, 255, 0.22);
            }}
            #IconBtn {{
                background-color: transparent;
                color: #cbd5e1;
                border: none;
                border-radius: 5px;
                font-size: 11px;
            }}
            #IconBtn:hover {{
                background-color: rgba(255, 255, 255, 0.15);
                color: #ffffff;
            }}
            #IconBtn:pressed {{
                background-color: rgba(255, 255, 255, 0.24);
            }}
            #MediaBtn {{
                background-color: rgba(255, 255, 255, 0.12);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.25);
                border-radius: 6px;
                padding: 4px 9px;
                font-size: 11px;
                font-weight: bold;
            }}
            #MediaBtn:hover {{
                background-color: rgba(255, 255, 255, 0.28);
                color: #ffffff;
            }}
            #SeekBtn {{
                background-color: rgba(255, 255, 255, 0.10);
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 6px;
                padding: 4px 7px;
                font-size: 11px;
                font-weight: bold;
            }}
            #SeekBtn:hover {{
                background-color: rgba(255, 255, 255, 0.26);
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.45);
            }}
            #BtPill {{
                background-color: rgba(255, 255, 255, 0.11);
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 6px;
            }}
            #BtPill:hover {{
                background-color: rgba(255, 255, 255, 0.22);
                border: 1px solid rgba(255, 255, 255, 0.45);
            }}
            #PlaylistNamePill {{
                background-color: rgba(15, 23, 42, 0.56);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.28);
                border-radius: 12px;
                padding: 2px 10px;
                font-size: 11px;
                font-weight: 600;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            #PlaylistNamePill:hover {{
                background-color: rgba(255, 255, 255, 0.22);
                border: 1px solid {accent_hex};
                color: #ffffff;
            }}
            #WrongLyricsBtn {{
                background-color: rgba(255, 255, 255, 0.10);
                color: #cbd5e1;
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 6px;
                padding: 1px 7px;
                font-size: 10px;
                font-weight: 600;
            }}
            #WrongLyricsBtn:hover {{
                background-color: rgba(255, 255, 255, 0.22);
                border: 1px solid {accent_hex};
                color: #ffffff;
            }}
            #WrongLyricsBtnWarn {{
                background-color: rgba(245, 158, 11, 0.24);
                color: #fde68a;
                border: 1px solid rgba(251, 191, 36, 0.65);
                border-radius: 6px;
                padding: 1px 7px;
                font-size: 10px;
                font-weight: 700;
            }}
            #WrongLyricsBtnWarn:hover {{
                background-color: rgba(245, 158, 11, 0.38);
                color: #ffffff;
            }}
            #DockControlsStrip {{
                background-color: rgba(15, 23, 42, 0.88);
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 9px;
            }}
            QSizeGrip {{
                width: 14px;
                height: 14px;
                background-color: transparent;
            }}
        """
        self.container.setStyleSheet(qss)
        self._apply_win_acrylic()
        self._last_fit_style_key = None
        QTimer.singleShot(0, self._position_karaoke_video_btn)
        QTimer.singleShot(0, lambda: self._update_song_title_position(animate=False))

        # Apply hover-reveal & dock preferences cleanly when settings change
        desired_dock = str(settings.get("dock_mode", self._dock_mode) or "off").strip().lower()
        if desired_dock in ("off", "top", "bottom") and desired_dock != self._dock_mode:
            self.set_dock_mode(desired_dock, save=False)
        else:
            if bool(settings.get("always_show_controls", False)):
                self._hover_hide_timer.stop()
                self.set_controls_visible(True, animate=False)
            elif not self._is_hovered and not self._more_menu_open:
                self.set_controls_visible(False, animate=False)
            self._update_seek_buttons_visibility()

        # Live toggle Win32 global hotkeys & WASAPI beat listener based on updated settings
        if hasattr(self, "sync_timer") and self.sync_timer:
            self._update_render_timer_state()
        if bool(settings.get("enable_global_hotkeys", True)):
            if self.isVisible():
                self._register_global_hotkeys()
        else:
            self._unregister_global_hotkeys()

        # Refresh or start translation when settings change
        new_sync_off = self._sanitize_sync_offset(settings.get("sync_offset"))
        if abs(new_sync_off - getattr(self, "_last_applied_sync_offset", 0.0)) >= 0.005:
            self._last_applied_sync_offset = new_sync_off
            if self.current_media_state and self.current_lyrics:
                self._track_offset_user_set = True
                self._persist_track_offset(new_sync_off, emit_autosave=False)

        if self.current_lyrics:
            if trans_enabled:
                self._trigger_translation_if_needed()
            self._update_active_translation_label(self._effective_display_index())
            if self.current_media_state:
                self.update_lyric_display()
        else:
            self._fit_active_lyric_fonts()
            self._update_debug_hud()

    # ---------------------------------------------------------
    # Multilingual Translation (Async Background Worker)
    # ---------------------------------------------------------
    def toggle_translation(self):
        new_val = not bool(self.settings.get("enable_translation", True))
        self.settings["enable_translation"] = new_val
        self.apply_settings(self.settings)
        self.settings_autosave.emit(self.settings)

    def _effective_display_index(self) -> int:
        if self.current_line_index >= 0:
            return self.current_line_index
        if self.current_lyrics and self.current_lyrics.get("lines"):
            lines = self.current_lyrics["lines"]
            if not self.current_media_state or lines[0]["time"] <= 2.0:
                return 0
        return -1

    def _sync_surrounding_lines_visibility(self, has_foreign_sub: bool):
        """Keeps the 3-tier foreign subtitle layout uncluttered like an MV/Vietsub card."""
        if self._dock_mode != "off" or self.is_compact:
            self.lbl_prev2.setVisible(False)
            self.lbl_prev.setVisible(False)
            self.lbl_next.setVisible(False)
            self.lbl_next2.setVisible(False)
            return
        line_mode = int(self.settings.get("line_mode", 1))
        if self.display_mode in (1, 3):
            show_far = (not has_foreign_sub) or self.is_fullscreen
            self.lbl_prev2.setVisible(show_far)
            self.lbl_prev.setVisible(True)
            self.lbl_next.setVisible(True)
            self.lbl_next2.setVisible(show_far)
        else:
            # In Mode 2 (Lyric Only): focus cleanly on Original -> Romaji -> Translation when window is standard height
            if has_foreign_sub and self.height() < 310:
                self.lbl_prev2.setVisible(False)
                self.lbl_prev.setVisible(False)
                self.lbl_next.setVisible(False)
                self.lbl_next2.setVisible(False)
            else:
                self.lbl_prev2.setVisible(False)
                self.lbl_prev.setVisible(line_mode == 2)
                self.lbl_next.setVisible(line_mode >= 1)
                self.lbl_next2.setVisible(False)

    def _fit_active_lyric_fonts(self):
        """
        Dynamically fits active original, romanization, and translation font sizes to the
        available lyrics box so long lines stay clean and NEVER clip diacritics or bottom lines.
        """
        if not hasattr(self, "lbl_active") or not hasattr(self, "_base_active_font_size"):
            return

        base_sz = int(getattr(self, "_base_active_font_size", 22))
        color_hi = getattr(self, "_active_color_hi", "#38bdf8")
        font_stack = getattr(
            self, "_active_font_stack",
            "'Segoe UI', 'Yu Gothic UI', 'Meiryo UI', 'Malgun Gothic', 'Microsoft YaHei UI', 'Leelawadee UI', sans-serif"
        )
        font_family = getattr(self, "_active_font_family", "Segoe UI")
        families = [font_family, "Yu Gothic UI", "Meiryo UI", "Malgun Gothic", "Microsoft YaHei UI", "Leelawadee UI", "Segoe UI"]

        # Measure true available lyrics area (with safe fallback before first showEvent)
        lw = self.lyrics_widget.width()
        lh = self.lyrics_widget.height()
        if self._dock_mode != "off":
            avail_w = max(200, self.width() - 40)
            avail_h = max(32, self.height() - 10)
        else:
            if lw <= 120:
                is_full_w = (self.display_mode == 2) or (self.display_mode == 3 and not self.karaoke_show_video)
                lw = (self.width() - 56) if is_full_w else max(260, (self.width() - 72) * 12 // 21)
            if lh <= 60:
                lh = max(84, self.height() - 108)
            m = self.lyrics_box.contentsMargins()
            avail_w = max(200, lw - m.left() - m.right() - 10)
            avail_h = max(62, lh - m.top() - m.bottom() - 4)

        orig_text = self.lbl_active.text() or ""
        rm_vis = (not self.lbl_active_romaji.isHidden()) and bool(self.lbl_active_romaji.text())
        rm_text = self.lbl_active_romaji.text() if rm_vis else ""
        tr_vis = (not self.lbl_active_trans.isHidden()) and bool(self.lbl_active_trans.text())
        tr_text = self.lbl_active_trans.text() if tr_vis else ""

        # Reserve vertical space for visible surrounding lines (prev/next in Mode 1/3 or tall Mode 2)
        reserved_h = 0
        sub_sz = max(12, base_sz - 6)
        f_sub = QFont()
        f_sub.setFamilies(families)
        f_sub.setPixelSize(sub_sz)
        fm_sub = QFontMetrics(f_sub)
        for slbl in (self.lbl_prev2, self.lbl_prev, self.lbl_next, self.lbl_next2):
            if not slbl.isHidden() and slbl.text():
                sh = fm_sub.boundingRect(QRect(0, 0, avail_w, 2000), Qt.TextFlag.TextWordWrap, slbl.text()).height()
                reserved_h += sh + 6

        is_fs_m1 = self.is_fullscreen
        chosen = None

        for scale in (1.0, 0.92, 0.85, 0.78, 0.72, 0.66, 0.60, 0.54):
            sz_o = max(12, int(round(base_sz * scale)))
            sz_r = max(11, int(round(max(12, base_sz - 3) * scale)))
            sz_t = max(12, int(round(max(14, base_sz - 1) * scale)))
            if is_fs_m1:
                gap_top = 16 if scale >= 0.88 else (10 if scale >= 0.74 else 6)
            else:
                gap_top = 10 if scale >= 0.88 else (6 if scale >= 0.74 else 4)

            f_o = QFont()
            f_o.setFamilies(families)
            f_o.setPixelSize(sz_o)
            f_o.setBold(True)
            fm_o = QFontMetrics(f_o)

            # Avoid awkward 2-char orphan wrap on long original lines when a tiny shrink keeps it 1 clean line
            if scale == 1.0 and orig_text:
                single_w = fm_o.horizontalAdvance(orig_text)
                if avail_w < single_w <= avail_w * 1.24:
                    continue

            h_o = fm_o.boundingRect(QRect(0, 0, avail_w, 4000), Qt.TextFlag.TextWordWrap, orig_text).height() + 8 if orig_text else 0

            h_r = 0
            if rm_vis:
                f_r = QFont()
                f_r.setFamilies(families)
                f_r.setPixelSize(sz_r)
                f_r.setWeight(QFont.Weight.DemiBold)
                fm_r = QFontMetrics(f_r)
                h_r = fm_r.boundingRect(QRect(0, 0, avail_w, 4000), Qt.TextFlag.TextWordWrap, rm_text).height() + 6

            h_t = 0
            if tr_vis:
                f_t = QFont()
                f_t.setFamilies(families)
                f_t.setPixelSize(sz_t)
                f_t.setBold(True)
                fm_t = QFontMetrics(f_t)
                h_t = fm_t.boundingRect(QRect(0, 0, avail_w, 4000), Qt.TextFlag.TextWordWrap, tr_text).height() + gap_top + 10

            total_h = h_o + h_r + h_t + reserved_h + 6
            chosen = (sz_o, sz_r, sz_t, gap_top)
            if total_h <= avail_h:
                break

        if not chosen:
            return
        sz_o, sz_r, sz_t, gap_top = chosen
        style_key = (sz_o, sz_r, sz_t, gap_top, color_hi, font_stack)
        if getattr(self, "_last_fit_style_key", None) == style_key:
            return
        self._last_fit_style_key = style_key

        self.lbl_active.setStyleSheet(
            f"font-family: {font_stack}; font-size: {sz_o}px; font-weight: bold; color: {color_hi}; padding: 2px 0 1px 0;"
        )
        if hasattr(self, "karaoke_widget"):
            self.karaoke_widget.set_style(families, sz_o, color_hi)
        self.lbl_active_romaji.setStyleSheet(
            f"font-family: {font_stack}; font-size: {sz_r}px; font-weight: 600; color: rgba(255, 255, 255, 0.92); letter-spacing: 0.3px; padding: 0 0 2px 0;"
        )
        self.lbl_active_trans.setStyleSheet(
            f"font-family: {font_stack}; font-size: {sz_t}px; font-weight: bold; color: #ffffff; padding: {gap_top}px 0 4px 0;"
        )

    def _update_active_translation_label(self, idx: int):
        if (
            self._dock_mode != "off"
            or self.is_compact
            or not self.settings.get("enable_translation", True)
            or not self.current_lyrics
            or not self.current_lyrics.get("synced", False)
            or idx < 0
        ):
            self.lbl_active_romaji.setText("")
            self.lbl_active_romaji.setVisible(False)
            self.lbl_active_trans.setText("")
            self.lbl_active_trans.setVisible(False)
            self._sync_surrounding_lines_visibility(has_foreign_sub=False)
            self._fit_active_lyric_fonts()
            return

        target_lang = self.settings.get("translate_lang", "vi")
        trans_list = (self.current_lyrics.get("translations") or {}).get(target_lang)
        romaji_list = self.current_lyrics.get("romanizations")
        show_romaji_opt = bool(self.settings.get("enable_romanization", True))

        tr_text = ""
        if trans_list and idx < len(trans_list):
            tr_text = (trans_list[idx] or "").strip()

        rm_text = ""
        if show_romaji_opt and romaji_list and idx < len(romaji_list):
            rm_text = (romaji_list[idx] or "").strip()

        if rm_text:
            self.lbl_active_romaji.setText(rm_text)
            self.lbl_active_romaji.setVisible(True)
        else:
            self.lbl_active_romaji.setText("")
            self.lbl_active_romaji.setVisible(False)

        if tr_text:
            self.lbl_active_trans.setText(tr_text)
            self.lbl_active_trans.setVisible(True)
        else:
            self.lbl_active_trans.setText("")
            self.lbl_active_trans.setVisible(False)

        self._sync_surrounding_lines_visibility(has_foreign_sub=bool(rm_text or tr_text))
        self._fit_active_lyric_fonts()

    def _cleanup_old_trans_worker(self, worker):
        if worker in self._old_trans_workers:
            if worker.isRunning():
                QTimer.singleShot(600, lambda w=worker: self._cleanup_old_trans_worker(w))
                return
            self._old_trans_workers.remove(worker)

    def _cleanup_old_fetch_worker(self, worker):
        if worker in self._old_fetch_workers:
            if worker.isRunning():
                QTimer.singleShot(600, lambda w=worker: self._cleanup_old_fetch_worker(w))
                return
            self._old_fetch_workers.remove(worker)

    def _trigger_translation_if_needed(self):
        if not self.settings.get("enable_translation", True):
            return
        if not self.current_lyrics or not self.current_lyrics.get("synced", False):
            return
        lines = self.current_lyrics.get("lines") or []
        if not lines:
            return

        target_lang = self.settings.get("translate_lang", "vi")
        cached_trans = (self.current_lyrics.get("translations") or {}).get(target_lang)
        cached_rm = self.current_lyrics.get("romanizations")
        needs_rm = any(has_non_latin_script(l.get("text", "")) for l in lines[:20])
        rm_ready = (not needs_rm) or (isinstance(cached_rm, list) and len(cached_rm) == len(lines))

        if isinstance(cached_trans, list) and len(cached_trans) == len(lines) and rm_ready:
            self._update_active_translation_label(self._effective_display_index())
            return

        req_title = self.current_lyrics.get("req_title") or self.current_lyrics.get("title") or ""
        first_txt = (lines[0].get("text") or "")[:24]
        last_txt = (lines[-1].get("text") or "")[:24]
        req_key = f"{req_title}|{len(lines)}|{first_txt}|{last_txt}|{target_lang}|rm"
        if self.translation_worker and self.translation_worker.isRunning() and self.current_trans_req_key == req_key:
            return

        if self.translation_worker:
            old_w = self.translation_worker
            self.translation_worker = None
            old_w.cancel()
            try:
                old_w.partial_translated.disconnect(self._on_translation_partial)
            except Exception:
                pass
            try:
                old_w.translated.disconnect(self._on_translation_ready)
            except Exception:
                pass
            # Always keep reference safely until well after Qt C++ thread teardown!
            self._old_trans_workers.append(old_w)
            if old_w.isRunning():
                old_w.finished.connect(lambda w=old_w: QTimer.singleShot(600, lambda ww=w: self._cleanup_old_trans_worker(ww)))
            else:
                QTimer.singleShot(600, lambda w=old_w: self._cleanup_old_trans_worker(w))

        self.current_trans_req_key = req_key
        start_idx = max(0, self._effective_display_index())
        worker = TranslationWorker(req_key, lines, target_lang, start_idx=start_idx)
        worker.partial_translated.connect(self._on_translation_partial)
        worker.translated.connect(self._on_translation_ready)
        self.translation_worker = worker
        worker.start()

    def _on_translation_partial(
        self, req_key: str, target_lang: str, trans_list: list, romaji_list: list, detected_lang: str
    ):
        """Applies progressive translation batches immediately (<0.5s) as they stream in!"""
        if req_key != self.current_trans_req_key or not self.current_lyrics:
            return
        lines = self.current_lyrics.get("lines") or []
        if len(trans_list) != len(lines):
            return
        self.current_lyrics.setdefault("translations", {})[target_lang] = trans_list
        if isinstance(romaji_list, list) and len(romaji_list) == len(lines):
            self.current_lyrics["romanizations"] = romaji_list
        if detected_lang:
            self.current_lyrics["detected_lang"] = detected_lang
        self._update_active_translation_label(self._effective_display_index())

    def _on_translation_ready(
        self, req_key: str, target_lang: str, trans_list: list, romaji_list: list, detected_lang: str
    ):
        if req_key != self.current_trans_req_key or not self.current_lyrics:
            return
        lines = self.current_lyrics.get("lines") or []
        if len(trans_list) != len(lines):
            return

        self.current_lyrics.setdefault("translations", {})[target_lang] = trans_list
        if isinstance(romaji_list, list) and len(romaji_list) == len(lines):
            self.current_lyrics["romanizations"] = romaji_list
        if detected_lang:
            self.current_lyrics["detected_lang"] = detected_lang

        # Persist translation & romanization under BOTH raw title and clean title for instant cache hits
        try:
            if self.lyrics_provider and self.lyrics_provider.cache:
                title_for_cache = self.current_lyrics.get("req_title") or self.current_lyrics.get("title") or ""
                artist_for_cache = ""
                if self.current_media_state and self.current_media_state.artist:
                    artist_for_cache = self.current_media_state.artist.strip()
                elif self.current_lyrics.get("artist"):
                    artist_for_cache = self.current_lyrics.get("artist", "").strip()
                if title_for_cache:
                    self.lyrics_provider.cache.set(title_for_cache, artist_for_cache, self.current_lyrics)
                    clean_t = self.lyrics_provider.clean_title(title_for_cache)
                    has_ver = hasattr(self.lyrics_provider, "_extract_version_tags") and bool(self.lyrics_provider._extract_version_tags(title_for_cache))
                    if clean_t and clean_t != title_for_cache and not has_ver:
                        self.lyrics_provider.cache.set(clean_t, artist_for_cache, self.current_lyrics)
        except Exception:
            pass

        self._update_active_translation_label(self._effective_display_index())

    def _set_wrong_lyrics_alert(self, uncertain: bool) -> None:
        if not hasattr(self, "btn_wrong_lyrics"):
            return
        target_name = "WrongLyricsBtnWarn" if uncertain else "WrongLyricsBtn"
        if self.btn_wrong_lyrics.objectName() != target_name:
            self.btn_wrong_lyrics.setObjectName(target_name)
            self.btn_wrong_lyrics.style().unpolish(self.btn_wrong_lyrics)
            self.btn_wrong_lyrics.style().polish(self.btn_wrong_lyrics)
        self.btn_wrong_lyrics.setVisible(bool(uncertain))

    def open_wrong_lyrics_picker(self) -> None:
        """Opens the 'Wrong Lyrics?' candidate picker (up to 5 matches) to choose & pin the right lyrics."""
        if getattr(self, "_wrong_lyrics_dialog", None) is not None:
            try:
                if self._wrong_lyrics_dialog.isVisible():
                    self._wrong_lyrics_dialog.raise_()
                    self._wrong_lyrics_dialog.activateWindow()
                    return
                self._wrong_lyrics_dialog.close()
            except Exception:
                pass
            self._wrong_lyrics_dialog = None

        query = ""
        dur = 0.0
        if self.current_media_state and self.current_media_state.title:
            parsed = parse_track_metadata(
                self.current_media_state.title,
                self.current_media_state.artist,
                ytdlp_meta=self._resolved_ytdlp_meta,
            )
            query = f"{parsed.title} {parsed.primary_artist}".strip() if parsed.title else self.current_media_state.title
            dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)

        accent = self.adaptive_palette.get("accent_hex", "#38bdf8") if isinstance(self.adaptive_palette, dict) else "#38bdf8"
        dlg = WrongLyricsDialog(
            self.lyrics_provider,
            candidates=list(getattr(self, "_current_lyric_candidates", []) or []),
            track_query=query,
            target_duration=dur,
            app_lang=self._lang(),
            accent_hex=accent,
            parent=self,
        )
        dlg.setModal(False)
        dlg.candidate_pinned.connect(self.apply_pinned_candidate)
        dlg.finished.connect(lambda _r, d=dlg: setattr(self, "_wrong_lyrics_dialog", None) if self._wrong_lyrics_dialog is d else None)
        self._wrong_lyrics_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def apply_pinned_candidate(self, candidate: dict) -> None:
        """Applies a user-picked candidate from 'Wrong Lyrics?' and pins it into stable cache."""
        if not isinstance(candidate, dict) or not candidate.get("lines"):
            return
        payload = dict(candidate)
        payload["pinned"] = True
        payload["uncertain"] = False
        self._set_wrong_lyrics_alert(False)
        self.set_custom_lyrics(payload)

    def _cancel_inflight_lyric_fetch(self) -> None:
        if self.lyric_fetch_worker:
            old_fw = self.lyric_fetch_worker
            self.lyric_fetch_worker = None
            old_fw.cancel()
            try:
                old_fw.fetched.disconnect(self._on_lyrics_fetched)
            except Exception:
                pass
            self._old_fetch_workers.append(old_fw)
            if old_fw.isRunning():
                old_fw.finished.connect(lambda w=old_fw: QTimer.singleShot(600, lambda ww=w: self._cleanup_old_fetch_worker(ww)))
            else:
                QTimer.singleShot(600, lambda w=old_fw: self._cleanup_old_fetch_worker(w))

    def _flush_debounced_lyric_fetch(self) -> None:
        """Executes the debounced lyric lookup once title & duration stabilize (~400ms)."""
        payload = self._gen_tracker.consume_pending()
        if not payload:
            return
        gen = int(payload["gen"])
        title = payload["title"]
        artist = payload["artist"]
        dur = float(payload.get("duration") or 0.0)
        vid = payload.get("video_id") or self.current_video_id or ""
        self._dur_recheck_key = (title, int(round(dur / 5.0))) if dur > 30.0 else None
        self._start_async_lyric_fetch(
            gen,
            title,
            artist,
            dur,
            is_recheck=False,
            video_id=vid,
            ytdlp_meta=self._resolved_ytdlp_meta,
        )

    def _start_async_lyric_fetch(
        self,
        track_gen: int,
        title: str,
        artist: str,
        duration: float,
        is_recheck: bool = False,
        video_id: str = "",
        ytdlp_meta: Optional[Dict] = None,
    ):
        """Launches non-blocking background lyric lookup so UI & video stay 60 FPS with zero freeze."""
        self._cancel_inflight_lyric_fetch()
        fw = LyricFetchWorker(
            self.lyrics_provider,
            track_gen,
            title,
            artist,
            duration,
            is_recheck=is_recheck,
            video_id=video_id or self.current_video_id or "",
            ytdlp_meta=ytdlp_meta if ytdlp_meta is not None else self._resolved_ytdlp_meta,
        )
        fw.fetched.connect(self._on_lyrics_fetched)
        self.lyric_fetch_worker = fw
        fw.start()

    @staticmethod
    def _sanitize_sync_offset(val) -> float:
        try:
            off = float(val or 0.0)
        except Exception:
            return 0.0
        if off < -45.0 or off > 75.0:
            return 0.0
        return off

    def _on_lyrics_fetched(self, gen: int, req_title: str, req_artist: str, req_dur: float, is_recheck: bool, lyrics_data):
        if not self._gen_tracker.accept_result(gen) or gen != self._track_gen:
            return
        # Never swallow a result silently when no lyrics have been populated yet (prevents stuck 'Fetching...'!)
        effective_recheck = bool(is_recheck and self.current_lyrics is not None)
        if effective_recheck:
            if not lyrics_data or (not lyrics_data.get("lines") and not lyrics_data.get("candidates")):
                return
            if self.current_lyrics:
                cur_src = str(self.current_lyrics.get("source") or "")
                if self.current_lyrics.get("pinned") or ("Manual" in cur_src) or ("Custom" in cur_src):
                    return

        if isinstance(lyrics_data, dict) and isinstance(lyrics_data.get("candidates"), list):
            self._current_lyric_candidates = list(lyrics_data["candidates"][:5])

        is_uncertain = bool(isinstance(lyrics_data, dict) and lyrics_data.get("uncertain"))

        if lyrics_data and lyrics_data.get("lines") and not is_uncertain:
            lyrics_data["req_title"] = req_title
            lyrics_data["req_artist"] = req_artist
            self.current_lyrics = lyrics_data
            self._set_wrong_lyrics_alert(False)
            if lyrics_data.get("video_id"):
                self.current_video_id = lyrics_data.get("video_id")
                self._trigger_track_media_load()
            saved_off = self._lookup_saved_track_offset(
                video_id=self.current_video_id,
                title=req_title,
                artist=req_artist,
            )
            if saved_off is not None:
                eff_off = saved_off
                self.current_lyrics["sync_offset"] = eff_off
                self.current_lyrics["user_sync_offset"] = True
            else:
                eff_off = self._sanitize_sync_offset(lyrics_data.get("sync_offset"))
            self.settings["sync_offset"] = eff_off
            self._last_applied_sync_offset = eff_off
        elif not effective_recheck:
            self.settings["sync_offset"] = 0.0
            self._last_applied_sync_offset = 0.0
            self._set_wrong_lyrics_alert(True)
            status_key = "uncertain_lyrics" if is_uncertain else "no_lyrics_found"
            self.current_lyrics = {
                "req_title": req_title,
                "req_artist": req_artist,
                "synced": False,
                "uncertain": is_uncertain,
                "lines": [{"time": 0.0, "text": tr(self._lang(), status_key)}]
            }

        self._rebuild_lyric_time_index()
        self.current_line_index = -99
        self._last_break_placeholder = None
        self._configure_remix_engine_for_current_lyrics(
            req_title=req_title,
            req_artist=req_artist,
            req_dur=req_dur,
        )
        self.lbl_active_romaji.setText("")
        self.lbl_active_romaji.setVisible(False)
        self.lbl_active_trans.setText("")
        self.lbl_active_trans.setVisible(False)

        self._maybe_apply_mv_intro_offset()
        self.update_lyric_display()
        self._trigger_translation_if_needed()
        # If initial lookup failed, was uncertain, or had low confidence, try deferred oEmbed/yt-dlp metadata once
        low_conf = bool(lyrics_data and float(lyrics_data.get("confidence", 1.0)) < 0.72)
        if not effective_recheck and (not lyrics_data or is_uncertain or not lyrics_data.get("has_real_timestamps") or low_conf):
            retried = self._maybe_retry_lyrics_with_orig_title()
            if not retried:
                retried = self._maybe_retry_lyrics_with_ytdlp_meta(video_id=self.current_video_id or "")
            if not retried and (not lyrics_data or is_uncertain or not lyrics_data.get("has_real_timestamps")):
                self._maybe_identify_by_opening_lyrics(manual=False)

    # ---------------------------------------------------------
    # Media & Lyrics Sync
    # ---------------------------------------------------------
    def on_media_updated(self, media_state):
        try:
            self._last_gsmtc_state = media_state
            if getattr(self, "_playlist_active", False):
                return
            self._handle_media_updated(media_state)
        except Exception as e:
            print(f"[Overlay MediaUpdate Error] {e}")

    def _handle_media_updated(self, media_state):
        self.current_media_state = media_state
        if not media_state or not media_state.title:
            lang = self._lang()
            self.lbl_song_info.setText(tr(lang, "waiting_music"))
            self.lbl_active.setText(tr(lang, "no_track_playing"))
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_static_text(tr(lang, "no_track_playing"))
            self.lbl_active_romaji.setText("")
            self.lbl_active_romaji.setVisible(False)
            self.lbl_active_trans.setText("")
            self.lbl_active_trans.setVisible(False)
            self.lbl_prev2.setText("")
            self.lbl_prev.setText("")
            self.lbl_next.setText("")
            self.lbl_next2.setText("")
            self.current_lyrics = None
            self._lyric_line_times = []
            self._current_lyric_candidates = []
            self._resolved_ytdlp_meta = None
            self.current_video_id = None
            self._active_track_identity = None
            self._track_debounce_timer.stop()
            self._cancel_inflight_lyric_fetch()
            self._cancel_inflight_opening_id()
            self._track_gen = self._gen_tracker.cancel_all()
            self.remix_engine.reset_for_new_track()
            if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "stop_animation"):
                self.lyrics_widget.stop_animation(reset=True)
            self._last_break_placeholder = None
            self._last_audio_snap = None
            if self.audio_beat_worker is not None:
                self.audio_beat_worker.request_reset()
            self._set_wrong_lyrics_alert(False)
            self._prev_track_gsmtc_bytes = None
            self._last_gsmtc_thumb_bytes = None
            self.playback_clock.reset(0.0, is_playing=False, playback_rate=1.0, duration=0.0)
            if hasattr(self, "seek_bar"):
                self.seek_bar.set_progress(0.0, 0.0)
            self._reset_track_artwork(clear_display=True)
            self._sync_surrounding_lines_visibility(has_foreign_sub=False)
            self._update_render_timer_state()
            self._update_debug_hud()
            return

        new_title = (media_state.title or "").strip()
        new_artist = (media_state.artist or "").strip()
        new_dur = float(getattr(media_state, "duration", 0.0) or 0.0)
        new_app_id = str(getattr(media_state, "app_id", "") or "")

        if is_browser_junk_title(new_title, new_artist, new_app_id) and not media_state.is_playing:
            return
        skip_nm, _ = is_youtube_ad_or_non_music(new_title, new_artist, new_dur, new_app_id)
        if skip_nm:
            return

        info_text = format_clean_display_title(
            new_title,
            new_artist,
            ytdlp_meta=self._resolved_ytdlp_meta if self._active_track_identity == (new_title, new_artist) else None,
        )
        self.lbl_song_info.setText(info_text)

        prev_id = self._active_track_identity
        prev_req_title = prev_id[0] if prev_id else (self.current_lyrics.get("req_title") if self.current_lyrics else None)
        prev_req_artist = prev_id[1] if prev_id else (self.current_lyrics.get("req_artist", "") if self.current_lyrics else "")
        song_changed = (
            prev_req_title is None
            or prev_req_title != new_title
            or (bool(prev_req_artist) and bool(new_artist) and prev_req_artist != new_artist)
        )

        if song_changed:
            print(f"[Overlay] Track changed (debouncing 400ms): {new_title} - {new_artist}")

            # Immediately cancel in-flight fetch & clear stale lyrics so rapid track switches NEVER show old lyrics!
            self._track_debounce_timer.stop()
            self._cancel_inflight_lyric_fetch()
            self._cancel_inflight_opening_id()
            self.remix_engine.reset_for_new_track()
            if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "stop_animation"):
                self.lyrics_widget.stop_animation(reset=True)
            self._last_break_placeholder = None
            self._last_audio_snap = None
            self._opening_id_tried_gen = -1
            if self.audio_beat_worker is not None:
                self.audio_beat_worker.request_reset()
            track_dur = float(getattr(media_state, "duration", 0.0) or 0.0)
            self._track_gen = self._gen_tracker.begin_track(new_title, new_artist, duration=track_dur)
            self._active_track_identity = (new_title, new_artist)
            self._prev_track_gsmtc_bytes = self._last_gsmtc_thumb_bytes
            self._last_gsmtc_thumb_bytes = None
            self.current_video_id = None
            self._pending_yt_intro_sec = 0.0
            self._resolved_orig_title = ""
            self._resolved_orig_artist = ""
            self._orig_title_retried_gen = -1
            self._resolved_ytdlp_meta = None
            self._ytdlp_meta_retried_gen = -1
            self._current_lyric_candidates = []
            self._set_wrong_lyrics_alert(False)
            self.current_lyrics = None
            self._lyric_line_times = []
            self.current_line_index = -99
            self._track_offset_user_set = False
            self.settings["sync_offset"] = 0.0
            self._last_applied_sync_offset = 0.0
            self.playback_clock.reset(
                position=media_state.position,
                is_playing=media_state.is_playing,
                playback_rate=media_state.playback_rate,
                duration=media_state.duration,
                captured_at=media_state.captured_at,
            )
            self._reset_track_artwork(clear_display=True)

            # Clear old song lyrics cleanly while debounced fetch prepares
            loading_txt = tr(self._lang(), "fetching_lyrics")
            self.lbl_prev2.setText("")
            self.lbl_prev.setText("")
            self.lbl_active.setText(loading_txt)
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_static_text(loading_txt)
            self.lbl_active_romaji.setText("")
            self.lbl_active_romaji.setVisible(False)
            self.lbl_active_trans.setText("")
            self.lbl_active_trans.setVisible(False)
            self.lbl_next.setText("")
            self.lbl_next2.setText("")

            self._maybe_apply_gsmtc_thumbnail(media_state.thumbnail_bytes)
            self._trigger_track_media_load()

            # Debounce lyric fetch 400ms so rapid next/prev clicks only query the final settled track
            self._track_debounce_timer.start(self._gen_tracker.debounce_ms)
            self._update_render_timer_state()
            self._update_debug_hud()
        else:
            self.playback_clock.calibrate(
                gsmtc_pos=media_state.position,
                captured_at=media_state.captured_at,
                is_playing=media_state.is_playing,
                playback_rate=media_state.playback_rate,
                duration=media_state.duration,
            )
            if not prev_req_artist and new_artist:
                self._active_track_identity = (new_title, new_artist)
                if self.current_lyrics:
                    self.current_lyrics["req_artist"] = new_artist

            cur_dur = float(getattr(media_state, "duration", 0.0) or 0.0)
            # If debounce is still pending and Chrome just reported the real track duration, fold it in!
            if self._track_debounce_timer.isActive():
                if self._gen_tracker.update_pending_duration(new_title, cur_dur):
                    self._track_debounce_timer.start(160)
            elif self.current_lyrics and cur_dur > 30.0:
                src_str = str(self.current_lyrics.get("source") or "")
                is_manual = bool(self.current_lyrics.get("pinned")) or ("Manual" in src_str) or ("Custom" in src_str)
                recheck_key = (new_title, int(round(cur_dur / 5.0)))
                if not is_manual and recheck_key != self._dur_recheck_key:
                    fetched_dur = float(self.current_lyrics.get("track_duration") or 0.0)
                    if fetched_dur <= 30.0 or abs(fetched_dur - cur_dur) > 8.0:
                        self._dur_recheck_key = recheck_key
                        print(f"[Overlay] Re-aligning lyrics async to real video duration ({cur_dur:.1f}s) for: {new_title}")
                        self._start_async_lyric_fetch(self._track_gen, new_title, new_artist, cur_dur, is_recheck=True)

            self._maybe_apply_gsmtc_thumbnail(media_state.thumbnail_bytes)
            self._update_render_timer_state()
            self.update_lyric_display()

    def set_custom_lyrics(self, lyrics_data: dict):
        if not lyrics_data or not lyrics_data.get("lines"):
            return

        lyrics_data = dict(lyrics_data)
        if self.current_media_state and self.current_media_state.title:
            req_title = (self.current_media_state.title or "").strip()
            req_artist = (self.current_media_state.artist or "").strip()
            lyrics_data["req_title"] = req_title
            lyrics_data["req_artist"] = req_artist
        else:
            title = (lyrics_data.get("title") or "").strip()
            artist = (lyrics_data.get("artist") or "").strip()
            if title:
                self.lbl_song_info.setText(format_clean_display_title(title, artist))

        self.current_lyrics = lyrics_data
        self._rebuild_lyric_time_index()
        self.current_line_index = -99
        self.settings["sync_offset"] = self._sanitize_sync_offset(lyrics_data.get("sync_offset"))
        self._last_applied_sync_offset = float(self.settings["sync_offset"])

        # Persist manually chosen / pinned lyric under stable keys (video_id + parsed track+artist+duration)
        try:
            if self.current_media_state and self.current_media_state.title and self.lyrics_provider and self.lyrics_provider.cache:
                raw_t = self.current_media_state.title.strip()
                clean_a = (self.current_media_state.artist or "").strip()
                cur_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
                parsed_cur = parse_track_metadata(raw_t, clean_a, ytdlp_meta=self._resolved_ytdlp_meta)
                self.current_lyrics["pinned"] = True
                if hasattr(self.lyrics_provider.cache, "pin"):
                    self.lyrics_provider.cache.pin(
                        self.current_lyrics,
                        video_id=self.current_video_id or lyrics_data.get("video_id") or "",
                        track=parsed_cur.title or raw_t,
                        artist=parsed_cur.artist_display or clean_a,
                        duration=cur_dur,
                        legacy_title=raw_t,
                        legacy_artist=clean_a,
                    )
                else:
                    self.lyrics_provider.cache.set(raw_t, clean_a, self.current_lyrics)
        except Exception:
            pass
        self._set_wrong_lyrics_alert(False)

        # If search came from a YouTube URL, load that exact video & thumbnail asynchronously (zero GUI freeze!)
        custom_vid = lyrics_data.get("video_id")
        thumb_url = lyrics_data.get("thumbnail_url")
        if custom_vid or thumb_url:
            self._track_gen = self._gen_tracker.cancel_all()
            self._reset_track_artwork(clear_display=True)
        if custom_vid:
            self.current_video_id = custom_vid

        if custom_vid or thumb_url or not self.current_media_state:
            self._trigger_track_media_load()

        # Clear old translation/romaji first, snap visible lyrics immediately, then trigger fresh translation!
        self.lbl_active_romaji.setText("")
        self.lbl_active_romaji.setVisible(False)
        self.lbl_active_trans.setText("")
        self.lbl_active_trans.setVisible(False)

        lines = self.current_lyrics.get("lines", [])
        if self.current_media_state:
            self.update_lyric_display()
        elif lines:
            self.lbl_prev2.setText("")
            self.lbl_prev.setText("")
            self.lbl_active.setText(lines[0]["text"])
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_lyric_line(lines, 0)
            self._update_active_translation_label(0)
            self.lbl_next.setText(lines[1]["text"] if len(lines) > 1 else "")
            self.lbl_next2.setText(lines[2]["text"] if len(lines) > 2 else "")

        self._trigger_translation_if_needed()
        self.container.update()
        self.update()

    def _refresh_visible_lines(self):
        if not self.current_lyrics or not self.current_lyrics.get("lines"):
            self._update_active_translation_label(-1)
            return
        lines = self.current_lyrics["lines"]
        idx = self.current_line_index
        intro_txt = tr(self._lang(), "intro_music")
        if idx < 0:
            self.lbl_prev2.setText("")
            self.lbl_prev.setText("")
            is_intro = bool(lines and lines[0]["time"] > 0.35 and self.current_media_state)
            self.lbl_active.setText(intro_txt if is_intro else lines[0]["text"])
            if hasattr(self, "karaoke_widget"):
                if is_intro:
                    self.karaoke_widget.set_lyric_line([], -1, intro_txt)
                else:
                    self.karaoke_widget.set_lyric_line(lines, 0)
            self._update_active_translation_label(-1 if is_intro else 0)
            self.lbl_next.setText(lines[0]["text"] if is_intro else (lines[1]["text"] if len(lines) > 1 else ""))
            self.lbl_next2.setText(lines[1]["text"] if (is_intro and len(lines) > 1) else (lines[2]["text"] if len(lines) > 2 else ""))
        else:
            self.lbl_prev2.setText(lines[idx - 2]["text"] if idx >= 2 else "")
            self.lbl_prev.setText(lines[idx - 1]["text"] if idx > 0 else intro_txt)
            self.lbl_active.setText(lines[idx]["text"] if idx < len(lines) else "")
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_lyric_line(lines, idx)
            self._update_active_translation_label(idx)
            self.lbl_next.setText(lines[idx + 1]["text"] if idx + 1 < len(lines) else "")
            self.lbl_next2.setText(lines[idx + 2]["text"] if idx + 2 < len(lines) else "")

    # ---------------------------------------------------------
    # Phase 1: Anchored 60fps Clock, Lookahead, Per-Device Offset,
    # Global +/-50ms Hotkeys, Debug Telemetry HUD & Idle Power Save
    # ---------------------------------------------------------
    def _rebuild_lyric_time_index(self) -> None:
        lines = (self.current_lyrics or {}).get("lines") or []
        self._lyric_line_times = [float(ln.get("time", 0.0)) for ln in lines]

    def _on_audio_analysis_updated(self, snap: AudioAnalysisSnapshot) -> None:
        self._last_audio_snap = snap

    def _lookup_saved_track_tempo(
        self,
        video_id: Optional[str] = None,
        title: Optional[str] = None,
        artist: Optional[str] = None,
    ) -> Optional[float]:
        store = self.settings.get("track_tempos")
        if not isinstance(store, dict):
            return None
        for key in self._get_track_offset_keys(video_id=video_id, title=title, artist=artist):
            if key in store:
                try:
                    val = float(store[key])
                    if 0.65 <= val <= 1.50:
                        return round(val, 3)
                except Exception:
                    continue
        return None

    def _persist_track_tempo(self, tempo_scale: Optional[float], emit_autosave: bool = True) -> None:
        keys = self._get_track_offset_keys()
        if not keys:
            return
        store = self.settings.get("track_tempos")
        if not isinstance(store, dict):
            store = {}
        if tempo_scale is None or abs(float(tempo_scale) - 1.0) < 0.005:
            for k in keys:
                store.pop(k, None)
        else:
            val = round(max(0.65, min(1.50, float(tempo_scale))), 3)
            for k in keys:
                store[k] = val
            if len(store) > 300:
                for old_k in list(store.keys())[:len(store) - 300]:
                    store.pop(old_k, None)
        self.settings["track_tempos"] = store
        if emit_autosave:
            self.settings_autosave.emit(self.settings)

    def _configure_remix_engine_for_current_lyrics(
        self,
        req_title: str = "",
        req_artist: str = "",
        req_dur: float = 0.0,
    ) -> None:
        if not self.current_lyrics or not self.current_lyrics.get("lines"):
            self.remix_engine.reset_for_new_track()
            return
        lines = self.current_lyrics.get("lines") or []
        parsed = parse_track_metadata(req_title or self.current_lyrics.get("req_title", ""), req_artist, ytdlp_meta=self._resolved_ytdlp_meta)
        vk = str(self.current_lyrics.get("version_kind") or parsed.version_kind or "original")
        exp_scale = self.current_lyrics.get("explicit_tempo_scale")
        if exp_scale is None:
            exp_scale = parsed.explicit_tempo_scale
        orig_dur = float(self.current_lyrics.get("source_duration") or 0.0)
        trk_dur = float(req_dur or self.current_lyrics.get("track_duration") or (getattr(self.current_media_state, "duration", 0.0) if self.current_media_state else 0.0) or 0.0)
        saved_tempo = self._lookup_saved_track_tempo(
            video_id=self.current_video_id,
            title=req_title or self.current_lyrics.get("req_title", ""),
            artist=req_artist or self.current_lyrics.get("req_artist", ""),
        )
        caption_anchors = self.current_lyrics.get("caption_anchors")
        auto_remix_on = bool(self.settings.get("auto_remix_sync", True))
        self.remix_engine.configure_for_lyrics(
            lines=lines,
            version_kind=vk,
            track_duration=trk_dur,
            orig_duration=orig_dur,
            explicit_tempo_scale=exp_scale,
            caption_anchors=caption_anchors,
            saved_tempo_scale=saved_tempo,
            auto_remix_enabled=auto_remix_on,
        )
        if self.remix_engine.detected_kind != "original" and abs(self.remix_engine.tempo_scale - 1.0) >= 0.01:
            self._show_status_toast(
                tr(self._lang(), "remix_toast_mode", badge=self.remix_engine.format_mode_badge()),
                duration_ms=2200,
            )

    def _set_remix_mode_override(self, mode: str) -> None:
        loc_pos = self.playback_clock.get_position() if self.current_media_state else 0.0
        self.remix_engine.set_mode_override(mode, local_pos=loc_pos)
        if mode == "original":
            self._persist_track_tempo(None, emit_autosave=True)
        elif mode == "remix":
            self._persist_track_tempo(self.remix_engine.tempo_scale, emit_autosave=True)
        self._last_break_placeholder = None
        self.current_line_index = -99
        self._show_status_toast(
            tr(self._lang(), "remix_toast_mode", badge=self.remix_engine.format_mode_badge()),
            duration_ms=2000,
        )
        self.update_lyric_display()

    def _adjust_remix_tempo(self, delta: float) -> None:
        loc_pos = self.playback_clock.get_position() if self.current_media_state else 0.0
        new_sc = self.remix_engine.adjust_tempo_scale(delta, local_pos=loc_pos)
        self._persist_track_tempo(new_sc, emit_autosave=True)
        self._show_status_toast(
            tr(self._lang(), "remix_toast_mode", badge=self.remix_engine.format_mode_badge()),
            duration_ms=1800,
        )
        self.update_lyric_display()

    def _reset_remix_tempo(self) -> None:
        self._set_remix_mode_override("original")

    def _cancel_inflight_opening_id(self) -> None:
        if getattr(self, "_opening_id_worker", None) is not None:
            old_w = self._opening_id_worker
            self._opening_id_worker = None
            old_w.cancel()
            try:
                old_w.identified.disconnect()
            except Exception:
                pass
            if old_w.isRunning():
                self._old_opening_workers.append(old_w)
                old_w.finished.connect(
                    lambda w=old_w: self._old_opening_workers.remove(w) if w in self._old_opening_workers else None
                )

    def _maybe_identify_by_opening_lyrics(self, manual: bool = False) -> bool:
        """Attempts to identify the original song & synced LRC from opening sung captions/lyrics."""
        if not self.current_media_state or not self.lyrics_provider:
            return False
        if not manual and getattr(self, "_opening_id_tried_gen", -1) == self._track_gen:
            return False
        meta = self._resolved_ytdlp_meta if isinstance(self._resolved_ytdlp_meta, dict) else {}
        cap_url = str(meta.get("caption_url") or "").strip()
        vid = str(self.current_video_id or "").strip()
        if not cap_url and not vid:
            if manual:
                self._show_status_toast(tr(self._lang(), "remix_identify_none_toast"), duration_ms=2400)
            return False

        self._cancel_inflight_opening_id()
        self._opening_id_tried_gen = self._track_gen
        if manual:
            self._show_status_toast(tr(self._lang(), "remix_identifying_toast"), duration_ms=2600)

        parsed = parse_track_metadata(
            self.current_media_state.title,
            self.current_media_state.artist,
            ytdlp_meta=self._resolved_ytdlp_meta,
        )
        is_rmx = parsed.is_tempo_variant or bool(self._last_audio_snap and self._last_audio_snap.audio_suggests_remix)
        cur_dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
        worker = OpeningLyricIdentifyWorker(
            self.lyrics_provider,
            self._track_gen,
            video_id=vid,
            caption_url=cap_url,
            duration=cur_dur,
            is_remix=is_rmx,
            version_kind=parsed.version_kind,
            manual_request=manual,
        )
        worker.identified.connect(self._on_opening_lyrics_identified)
        self._opening_id_worker = worker
        worker.start()
        return True

    def _on_opening_lyrics_identified(self, gen: int, manual: bool, lyrics_data) -> None:
        if gen != self._track_gen or not self._gen_tracker.accept_result(gen):
            return
        if not isinstance(lyrics_data, dict) or not lyrics_data.get("lines"):
            if manual:
                self._show_status_toast(tr(self._lang(), "remix_identify_none_toast"), duration_ms=2400)
            return

        req_t = self.current_media_state.title if self.current_media_state else ""
        req_a = self.current_media_state.artist if self.current_media_state else ""
        req_d = float(getattr(self.current_media_state, "duration", 0.0) or 0.0) if self.current_media_state else 0.0
        lyrics_data["req_title"] = req_t
        lyrics_data["req_artist"] = req_a
        if self.current_video_id:
            lyrics_data["video_id"] = self.current_video_id

        self.current_lyrics = lyrics_data
        self._set_wrong_lyrics_alert(False)
        self.settings["sync_offset"] = 0.0
        self._last_applied_sync_offset = 0.0
        self._rebuild_lyric_time_index()
        self.current_line_index = -99
        self._last_break_placeholder = None
        self._configure_remix_engine_for_current_lyrics(req_title=req_t, req_artist=req_a, req_dur=req_d)
        self.update_lyric_display()
        self._trigger_translation_if_needed()
        self._show_status_toast(
            tr(self._lang(), "remix_identified_toast", title=str(lyrics_data.get("title") or "")),
            duration_ms=2600,
        )

    def get_active_device_offset_ms(self) -> int:
        return resolve_device_offset_ms(
            self.settings.get("device_offsets_ms"),
            getattr(self, "_active_device_key", "default"),
        )

    def _get_lookahead_sec(self) -> float:
        try:
            ms = int(self.settings.get("lyric_lookahead_ms", 120) or 0)
        except Exception:
            ms = 120
        return max(0.0, min(0.5, ms / 1000.0))

    def _is_actively_playing(self) -> bool:
        if getattr(self, "_playlist_active", False) and getattr(self, "_pl_audio_player", None) is not None:
            return self._pl_audio_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        return bool(self.current_media_state is not None and self.current_media_state.is_playing)

    def _update_render_timer_state(self) -> None:
        """
        Adaptive render/polling cadence:
        - Hidden / minimized / during DWM drag: 0fps (sync_timer & vol_sync_timer completely stopped).
        - Playing in Pill/Dock compact mode: lowered FPS (30fps Karaoke / 15fps Lyric) & slower volume poll.
        - Playing in normal overlay: silky ~60fps (16ms) anchored on local PlaybackClock.
        - Paused / idle: 0fps sync_timer, slow volume poll.
        """
        if not hasattr(self, "sync_timer") or self.sync_timer is None:
            return
        if getattr(self, "_in_size_move", False) or not self.isVisible() or self.isMinimized():
            self.sync_timer.stop()
            if hasattr(self, "vol_sync_timer") and self.vol_sync_timer:
                self.vol_sync_timer.stop()
            if getattr(self, "audio_beat_worker", None) is not None:
                self.audio_beat_worker.set_active(False)
            return

        playing = self._is_actively_playing()
        if getattr(self, "audio_beat_worker", None) is not None:
            want_audio = bool(playing and self.settings.get("enable_audio_beat_sync", True))
            self.audio_beat_worker.set_active(want_audio)
        is_compact_dock = (self._dock_mode != "off") or self.is_compact
        if playing:
            if is_compact_dock:
                target_ms = 33 if self.display_mode == 3 else 66
                vol_ms = 2000
            else:
                target_ms = 16
                vol_ms = 500
            if self.sync_timer.interval() != target_ms:
                self.sync_timer.setInterval(target_ms)
            if not self.sync_timer.isActive():
                self.sync_timer.start(target_ms)
            if hasattr(self, "vol_sync_timer") and self.vol_sync_timer:
                if self.vol_sync_timer.interval() != vol_ms or not self.vol_sync_timer.isActive():
                    self.vol_sync_timer.start(vol_ms)
        else:
            if self.sync_timer.isActive():
                self.sync_timer.stop()
            vol_ms = 3000 if is_compact_dock else 1500
            if hasattr(self, "vol_sync_timer") and self.vol_sync_timer:
                if self.vol_sync_timer.interval() != vol_ms or not self.vol_sync_timer.isActive():
                    self.vol_sync_timer.start(vol_ms)

    def _get_track_offset_keys(
        self,
        video_id: Optional[str] = None,
        title: Optional[str] = None,
        artist: Optional[str] = None,
    ) -> List[str]:
        keys: List[str] = []
        vid = (video_id or getattr(self, "current_video_id", None) or "").strip()
        if vid:
            keys.append(f"vid:{vid}")
        t = (title if title is not None else (self.current_media_state.title if self.current_media_state else "") or "").strip().lower()
        a = (artist if artist is not None else (self.current_media_state.artist if self.current_media_state else "") or "").strip().lower()
        if t:
            keys.append(f"trk:{t}|{a}")
        return keys

    def _lookup_saved_track_offset(
        self,
        video_id: Optional[str] = None,
        title: Optional[str] = None,
        artist: Optional[str] = None,
    ) -> Optional[float]:
        store = self.settings.get("track_offsets")
        if not isinstance(store, dict):
            return None
        for k in self._get_track_offset_keys(video_id=video_id, title=title, artist=artist):
            if k in store:
                return self._sanitize_sync_offset(store[k])
        return None

    def _persist_track_offset(self, offset_sec: float, emit_autosave: bool = True) -> None:
        offset_sec = round(self._sanitize_sync_offset(offset_sec), 3)
        self.settings["sync_offset"] = offset_sec
        self._last_applied_sync_offset = offset_sec

        # Save into settings["track_offsets"] keyed by video_id and track key (bounded to 500 entries)
        keys = self._get_track_offset_keys()
        if keys:
            store = dict(self.settings.get("track_offsets") or {})
            for k in keys:
                store[k] = offset_sec
            if len(store) > 500:
                excess = len(store) - 500
                for old_k in list(store.keys())[:excess]:
                    store.pop(old_k, None)
            self.settings["track_offsets"] = store

        # Continue persisting on current_lyrics & lyrics cache for full backward compatibility
        if self.current_lyrics:
            self.current_lyrics["sync_offset"] = offset_sec
            self.current_lyrics["user_sync_offset"] = True
            try:
                if self.current_media_state and self.current_media_state.title and self.lyrics_provider and self.lyrics_provider.cache:
                    raw_t = self.current_media_state.title.strip()
                    clean_a = (self.current_media_state.artist or "").strip()
                    self.lyrics_provider.cache.set(raw_t, clean_a, self.current_lyrics)
                    clean_t = self.lyrics_provider.clean_title(raw_t)
                    has_ver = hasattr(self.lyrics_provider, "_extract_version_tags") and bool(
                        self.lyrics_provider._extract_version_tags(raw_t)
                    )
                    if clean_t and clean_t != raw_t and not has_ver:
                        self.lyrics_provider.cache.set(clean_t, clean_a, self.current_lyrics)
            except Exception:
                pass

        if emit_autosave:
            self.settings_autosave.emit(self.settings)

    def adjust_track_offset_ms(self, delta_ms: int) -> float:
        """Adjusts current track sync_offset by delta_ms (e.g. +/-50ms), persists it, and flashes overlay toast."""
        cur_sec = self._sanitize_sync_offset(self.settings.get("sync_offset"))
        new_sec = round(max(-45.0, min(75.0, cur_sec + (float(delta_ms) / 1000.0))), 3)
        self._track_offset_user_set = True
        self._persist_track_offset(new_sec, emit_autosave=True)
        self._show_offset_toast(new_sec)
        self.update_lyric_display()
        print(f"[Sync Hotkey] Track offset adjusted by {delta_ms:+d}ms -> {new_sec:+.3f}s")
        return new_sec

    def reset_track_offset_ms(self) -> float:
        """Resets current track sync_offset to 0.0s, persists it, and flashes overlay toast."""
        self._track_offset_user_set = True
        self._persist_track_offset(0.0, emit_autosave=True)
        self._show_offset_toast(0.0)
        self.update_lyric_display()
        print("[Sync Hotkey] Track offset reset to 0ms")
        return 0.0

    def _position_offset_toast(self) -> None:
        if not hasattr(self, "lbl_offset_toast") or not hasattr(self, "container"):
            return
        self.lbl_offset_toast.adjustSize()
        cw = max(120, self.container.width())
        tw = min(cw - 24, max(130, self.lbl_offset_toast.sizeHint().width() + 14))
        th = max(26, self.lbl_offset_toast.sizeHint().height())
        tx = max(12, (cw - tw) // 2)
        ty = 40
        self.lbl_offset_toast.setGeometry(tx, ty, tw, th)

    def _show_offset_toast(self, offset_sec: float) -> None:
        ms_int = int(round(offset_sec * 1000.0))
        self._show_status_toast(tr(self._lang(), "offset_toast", ms=ms_int), duration_ms=1600)

    def _show_status_toast(self, text: str, duration_ms: int = 2000) -> None:
        if not hasattr(self, "lbl_offset_toast"):
            return
        self.lbl_offset_toast.setText(str(text or ""))
        self._position_offset_toast()
        self.lbl_offset_toast.setVisible(True)
        self.lbl_offset_toast.raise_()
        if hasattr(self, "_offset_toast_timer"):
            self._offset_toast_timer.start(max(600, int(duration_ms)))

    def toggle_debug_overlay(self) -> bool:
        """Toggles the Ctrl+Shift+D real-time sync telemetry overlay."""
        self._debug_overlay_visible = not getattr(self, "_debug_overlay_visible", False)
        if hasattr(self, "lbl_debug_hud"):
            self.lbl_debug_hud.setVisible(self._debug_overlay_visible)
            if self._debug_overlay_visible:
                self._update_debug_hud()
                self.lbl_debug_hud.raise_()
        print(f"[Debug HUD] {'ON' if self._debug_overlay_visible else 'OFF'}")
        return self._debug_overlay_visible

    def _position_debug_hud(self) -> None:
        if not hasattr(self, "lbl_debug_hud") or not hasattr(self, "container"):
            return
        self.lbl_debug_hud.adjustSize()
        sh = self.lbl_debug_hud.sizeHint()
        max_w = max(180, self.container.width() - 24)
        self.lbl_debug_hud.setGeometry(12, 40, min(max_w, sh.width() + 6), sh.height() + 4)

    def _update_debug_hud(self, local_pos: Optional[float] = None) -> None:
        if not getattr(self, "_debug_overlay_visible", False) or not hasattr(self, "lbl_debug_hud"):
            return
        ms = self.current_media_state
        clk = self.playback_clock
        dev_ms = self.get_active_device_offset_ms()
        trk_ms = int(round(self._sanitize_sync_offset(self.settings.get("sync_offset")) * 1000.0))
        look_ms = int(round(self._get_lookahead_sec() * 1000.0))
        timer_lbl = f"{int(round(1000.0 / max(1, self.sync_timer.interval())))}fps" if (hasattr(self, "sync_timer") and self.sync_timer.isActive()) else "IDLE"
        dev_short = (getattr(self, "_active_device_name", "") or "Default")[:22]

        if ms is None:
            txt = (
                f"[SYNC DEBUG | Ctrl+Shift+D]\n"
                f"State : NO MEDIA | Timer: {timer_lbl}\n"
                f"Offset: trk={trk_ms:+d}ms  dev={dev_ms:+d}ms ({dev_short})  look=+{look_ms}ms"
            )
        else:
            now_m = time.monotonic()
            loc = clk.get_position(now_mono=now_m) if local_pos is None else float(local_pos)
            gsmtc_comp = ms.get_current_position(now_mono=now_m)
            live_drift_ms = (gsmtc_comp - loc) * 1000.0
            upd_age = ms.get_live_upd_age()
            upd_str = f"{upd_age:.2f}s" if upd_age is not None else "n/a"
            play_str = "PLAY" if ms.is_playing else "PAUSE"
            src_str = "playlist" if self._playlist_active else str(getattr(ms, "source_event", "poll"))
            rmx_badge = self.remix_engine.format_mode_badge()
            asnap = self._last_audio_snap
            if asnap is not None and asnap.audio_active:
                bpm_s = f"{asnap.live_bpm:.0f}BPM" if asnap.live_bpm > 0 else "n/a"
                aud_s = f"{asnap.status_label} (v={asnap.vocal_prob:.2f}, {bpm_s})"
            else:
                aud_s = "SILENT/OFF"
            hold_s = f"HOLD({self.remix_engine.hold_kind})" if self.remix_engine.hold_active else f"shift={self.remix_engine.dynamic_break_shift:+.2f}s"
            txt = (
                f"[SYNC DEBUG | {play_str} | {src_str} | {timer_lbl}]\n"
                f"GSMTC : raw={ms.raw_position:7.3f}s  comp={gsmtc_comp:7.3f}s  upd_age={upd_str}\n"
                f"Clock : loc={loc:7.3f}s  drift={live_drift_ms:+6.1f}ms  mode={clk.last_mode} ({clk.slew_remaining * 1000.0:+.0f}ms)\n"
                f"Rate  : {clk.playback_rate:.2f}x | Remix: {rmx_badge} | Line #{self.current_line_index}\n"
                f"Audio : {aud_s} | {hold_s}\n"
                f"Offset: trk={trk_ms:+d}ms  dev={dev_ms:+d}ms ({dev_short})  look=+{look_ms}ms"
            )
        self.lbl_debug_hud.setText(txt)
        self._position_debug_hud()
        self.lbl_debug_hud.raise_()

    def _register_global_hotkeys(self) -> None:
        """
        Registers conflict-free Win32 global hotkeys:
        - Ctrl+Alt+Shift+Left  (-50ms)
        - Ctrl+Alt+Shift+Right (+50ms)
        - Ctrl+Alt+Shift+Down  (reset 0ms)
        Avoids Intel GPU screen rotation (Ctrl+Alt+Arrows), Chrome shortcuts, and European AltGr layouts.
        Can be disabled entirely in Settings (enable_global_hotkeys = False) for mouse-only operation.
        """
        if sys.platform != "win32":
            return
        if not bool(self.settings.get("enable_global_hotkeys", True)):
            self._unregister_global_hotkeys()
            return
        app_inst = QApplication.instance()
        if app_inst is not None and app_inst.platformName().lower() == "offscreen":
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            mods = _MOD_CONTROL | _MOD_ALT | _MOD_SHIFT | _MOD_NOREPEAT
            specs = (
                (_HK_OFFSET_MINUS, mods, _VK_LEFT, "Ctrl+Alt+Shift+Left"),
                (_HK_OFFSET_PLUS, mods, _VK_RIGHT, "Ctrl+Alt+Shift+Right"),
                (_HK_OFFSET_RESET, mods, _VK_DOWN, "Ctrl+Alt+Shift+Down"),
                (_HK_GHOST_TOGGLE, mods, _VK_G, "Ctrl+Alt+Shift+G"),
            )
            for hk_id, hk_mod, hk_vk, label in specs:
                if hk_id in self._hotkeys_registered:
                    continue
                ok = bool(ctypes.windll.user32.RegisterHotKey(hwnd, hk_id, hk_mod, hk_vk))
                if ok:
                    self._hotkeys_registered.add(hk_id)
                else:
                    print(f"[Sync Hotkey Warning] Could not register global hotkey {label} (may be in use)")
        except Exception as e:
            print(f"[Sync Hotkey Error] RegisterHotKey failed: {e}")

    def _unregister_global_hotkeys(self) -> None:
        if sys.platform != "win32" or not getattr(self, "_hotkeys_registered", None):
            return
        try:
            hwnd = int(self.winId())
            for hk_id in list(self._hotkeys_registered):
                try:
                    ctypes.windll.user32.UnregisterHotKey(hwnd, hk_id)
                except Exception:
                    pass
            self._hotkeys_registered.clear()
        except Exception:
            pass

    def _on_global_hotkey(self, hk_id: int) -> None:
        if hk_id == _HK_OFFSET_MINUS:
            self.adjust_track_offset_ms(-50)
        elif hk_id == _HK_OFFSET_PLUS:
            self.adjust_track_offset_ms(+50)
        elif hk_id == _HK_OFFSET_RESET:
            self.reset_track_offset_ms()
        elif hk_id == _HK_GHOST_TOGGLE:
            self.toggle_lock()

    def _get_audio_latency_comp(self) -> float:
        """Legacy compatibility shim; per-device offset is now applied explicitly via get_active_device_offset_ms()."""
        return 0.0

    def update_lyric_display(self):
        if getattr(self, "_in_size_move", False):
            return
        try:
            self._update_lyric_display_inner()
        except Exception as e:
            print(f"[Overlay Sync Error] {e}")

    def _update_lyric_display_inner(self):
        now_m = time.monotonic()
        # Built-in YouTube Playlist mode: lock PlaybackClock directly onto the master QMediaPlayer audio clock (0ms drift!)
        if self._playlist_active and self._pl_audio_player and self.current_media_state:
            p_state = self._pl_audio_player.playbackState()
            is_pl = (p_state == QMediaPlayer.PlaybackState.PlayingState)
            pos_ms = self._pl_audio_player.position()
            dur_ms = self._pl_audio_player.duration()
            pos_sec = max(0.0, pos_ms / 1000.0)
            dur_sec = (dur_ms / 1000.0) if dur_ms > 1000 else float(self.current_media_state.duration or 0.0)
            self.current_media_state.is_playing = is_pl
            self.current_media_state.position = pos_sec
            self.current_media_state.raw_position = pos_sec
            self.current_media_state.captured_at = now_m
            if dur_ms > 1000:
                self.current_media_state.duration = dur_sec
            self.playback_clock.calibrate(
                gsmtc_pos=pos_sec,
                captured_at=now_m,
                is_playing=is_pl,
                playback_rate=1.0,
                duration=dur_sec,
                force_snap=True,
                now_mono=now_m,
            )

        if not self.current_media_state:
            self._update_debug_hud()
            return

        local_pos = self.playback_clock.get_position(now_mono=now_m)

        # Update thin ~2px bottom progress seek bar & Play/Pause icon state
        if hasattr(self, "seek_bar"):
            dur_val = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
            self.seek_bar.set_progress(local_pos, dur_val)
        is_pl_now = bool(self.current_media_state.is_playing)
        if getattr(self, "_last_play_btn_state", None) != is_pl_now and hasattr(self, "btn_play"):
            self._last_play_btn_state = is_pl_now
            self.btn_play.setIcon(IconFactory.create_icon("pause" if is_pl_now else "play", "#ffffff", 12))

        # Keep video smoothly synced in Mode 1 and Mode 3 (Karaoke when Video is ON)
        if self._dock_mode == "off" and (self.display_mode == 1 or (self.display_mode == 3 and self.karaoke_show_video)):
            self.video_display.sync_to_media(local_pos, self.current_media_state.is_playing)

        if not self.current_lyrics:
            self._update_debug_hud(local_pos=local_pos)
            return

        lines = self.current_lyrics.get("lines", [])
        if not lines:
            self._update_debug_hud(local_pos=local_pos)
            return

        synced = self.current_lyrics.get("synced", False)
        if not synced:
            self.lbl_prev2.setText("")
            self.lbl_prev.setText("")
            first_txt = lines[0]["text"] if lines else ""
            self.lbl_active.setText(first_txt)
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_static_text(first_txt)
            self._update_active_translation_label(-1)
            self.lbl_next.setText("")
            self.lbl_next2.setText("")
            self._update_debug_hud(local_pos=local_pos)
            return

        if len(self._lyric_line_times) != len(lines):
            self._rebuild_lyric_time_index()

        auto_remix_on = bool(self.settings.get("auto_remix_sync", True))
        audio_beat_on = bool(self.settings.get("enable_audio_beat_sync", True))
        if auto_remix_on and audio_beat_on and self._last_audio_snap is not None:
            if self.remix_engine.maybe_adapt_from_audio_bpm(self._last_audio_snap, local_pos, auto_remix_enabled=True):
                self._show_status_toast(
                    tr(self._lang(), "remix_toast_mode", badge=self.remix_engine.format_mode_badge()),
                    duration_ms=2200,
                )

        track_offset = self._sanitize_sync_offset(self.settings.get("sync_offset"))
        dev_offset_ms = self.get_active_device_offset_ms()
        effective_time = self.remix_engine.map_position_to_lyric_time(local_pos, track_offset, dev_offset_ms)
        lookahead_sec = self._get_lookahead_sec()

        base_idx = find_active_line_index(self._lyric_line_times, effective_time, lookahead_sec=lookahead_sec)
        active_idx, effective_time, break_placeholder = self.remix_engine.evaluate_break_hold(
            local_pos=local_pos,
            lyric_time=effective_time,
            line_times=self._lyric_line_times,
            base_active_idx=base_idx,
            lookahead_sec=lookahead_sec,
            audio_snap=self._last_audio_snap if audio_beat_on else None,
            enable_audio_hold=audio_beat_on,
            now_mono=now_m,
        )

        if active_idx != self.current_line_index or break_placeholder != self._last_break_placeholder:
            prev_idx = self.current_line_index
            self.current_line_index = active_idx
            self._last_break_placeholder = break_placeholder
            intro_txt = tr(self._lang(), "intro_music")
            interlude_txt = tr(self._lang(), "interlude_music")

            if break_placeholder == "interlude":
                prev2_text = lines[active_idx - 1]["text"] if active_idx >= 1 else ""
                prev_text = lines[active_idx]["text"] if 0 <= active_idx < len(lines) else ""
                active_text = interlude_txt
                next_text = lines[active_idx + 1]["text"] if (active_idx + 1) < len(lines) else ""
                next2_text = lines[active_idx + 2]["text"] if (active_idx + 2) < len(lines) else ""
            elif active_idx == -1 or break_placeholder == "intro":
                prev2_text = ""
                prev_text = ""
                active_text = intro_txt
                next_text = lines[0]["text"] if lines else ""
                next2_text = lines[1]["text"] if len(lines) > 1 else ""
            else:
                prev2_text = lines[active_idx - 2]["text"] if active_idx >= 2 else ""
                prev_text = lines[active_idx - 1]["text"] if active_idx > 0 else intro_txt
                active_text = lines[active_idx]["text"]
                next_text = lines[active_idx + 1]["text"] if active_idx + 1 < len(lines) else ""
                next2_text = lines[active_idx + 2]["text"] if active_idx + 2 < len(lines) else ""

            self.lbl_prev2.setText(prev2_text)
            self.lbl_prev.setText(prev_text)
            self.lbl_active.setText(active_text)
            if hasattr(self, "karaoke_widget"):
                if break_placeholder == "interlude":
                    self.karaoke_widget.set_lyric_line([], -1, interlude_txt)
                elif active_idx == -1 or break_placeholder == "intro":
                    self.karaoke_widget.set_lyric_line([], -1, intro_txt)
                else:
                    self.karaoke_widget.set_lyric_line(lines, active_idx)
            self._update_active_translation_label(-1 if break_placeholder else active_idx)
            self.lbl_next.setText(next_text)
            self.lbl_next2.setText(next2_text)

            if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "trigger_transition"):
                should_anim = (prev_idx != -99) and self.isVisible() and (not getattr(self, "_in_size_move", False))
                if should_anim:
                    direction = -1 if (prev_idx >= 0 and active_idx < prev_idx and not break_placeholder) else 1
                    self.lyrics_widget.trigger_transition(
                        direction=direction,
                        color_hi=getattr(self, "_active_color_hi", "#7dd3fc"),
                        color_sub=getattr(self, "_active_color_sub", "rgba(255, 255, 255, 0.78)"),
                        color_far=getattr(self, "_active_color_far", "rgba(255, 255, 255, 0.42)"),
                        dock_mode=(self._dock_mode != "off"),
                        animate=True,
                    )
                else:
                    self.lyrics_widget.stop_animation(reset=True)

        # Feed real-time song position (without lookahead so word sweep begins on exact beat) to Karaoke widget
        if self.display_mode == 3 and hasattr(self, "karaoke_widget") and not break_placeholder:
            self.karaoke_widget.set_playback_time(effective_time)

        self._update_debug_hud(local_pos=local_pos)

    def _update_bottom_bar_labels(self):
        """Adapts bottom control button labels cleanly across wide Mode 1/3 and narrow Mode 2."""
        if not hasattr(self, "btn_prev"):
            return
        lang = self._lang()
        narrow = self.width() < 780
        self.btn_seek_back.setText("-10s" if narrow else tr(lang, "seek_back_10"))
        self.btn_seek_fwd.setText("+10s" if narrow else tr(lang, "seek_fwd_10"))
        if narrow:
            self.btn_prev.setText("")
            self.btn_play.setText("")
            self.btn_next.setText("")
            self.btn_next_track.setText("")
        else:
            self.btn_prev.setText(tr(lang, "prev_line"))
            self.btn_play.setText(tr(lang, "play_pause"))
            self.btn_next.setText(tr(lang, "next_line"))
            self.btn_next_track.setText(tr(lang, "next_track"))

    def toggle_play_pause(self):
        """Toggles Play/Pause for the built-in YouTube Playlist player when active, or Windows GSMTC otherwise."""
        if self._playlist_active and self._pl_audio_player:
            if self._pl_audio_player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                self._pl_audio_player.pause()
                if self.current_media_state:
                    self.current_media_state.is_playing = False
            else:
                self._pl_audio_player.play()
                if self.current_media_state:
                    self.current_media_state.is_playing = True
            self._update_render_timer_state()
            self.update_lyric_display()
            return
        if self.media_listener:
            self.media_listener.send_control("play_pause")

    def seek_media_relative(self, delta_sec: float):
        """Seeks the active video / song backward or forward by delta_sec (e.g. -10s / +10s) instantaneously."""
        self.remix_engine.on_seek()
        delta_sec = float(delta_sec)
        if self._playlist_active and self._pl_audio_player:
            curr_ms = self._pl_audio_player.position()
            dur_ms = self._pl_audio_player.duration()
            target_ms = max(0, int(round(curr_ms + delta_sec * 1000.0)))
            if dur_ms > 1000:
                target_ms = min(dur_ms - 500, target_ms)
            self._pl_audio_player.setPosition(target_ms)
            target_sec = target_ms / 1000.0
            if self.current_media_state:
                self.current_media_state.position = target_sec
                self.current_media_state.raw_position = target_sec
                self.current_media_state.created_at = time.time()
                self.current_media_state.captured_at = time.monotonic()
            self.playback_clock.seek_immediate(target_sec)
            if hasattr(self, "video_display") and self.video_display:
                self.video_display.seek_immediate(target_sec)
            self.update_lyric_display()
            return

        if self.media_listener:
            self.media_listener.send_control("seek_relative", delta_sec)

        # Optimistic instant UI & embedded video snap (<16ms) before GSMTC next event confirms!
        if self.current_media_state:
            curr = self.playback_clock.get_position()
            target = max(0.0, curr + delta_sec)
            dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
            if dur > 1.0:
                target = min(dur - 0.5, target)
            self.current_media_state.position = target
            self.current_media_state.raw_position = target
            self.current_media_state.created_at = time.time()
            self.current_media_state.captured_at = time.monotonic()
            self.playback_clock.seek_immediate(target)
            if hasattr(self, "video_display") and self.video_display:
                self.video_display.seek_immediate(target)
            self.update_lyric_display()

    def seek_media_absolute(self, target_sec: float):
        """Seeks the active track directly to target_sec (called by the ~2px bottom ThinSeekBar)."""
        self.remix_engine.on_seek()
        target = max(0.0, float(target_sec or 0.0))
        if self._playlist_active and self._pl_audio_player:
            dur_ms = self._pl_audio_player.duration()
            target_ms = int(round(target * 1000.0))
            if dur_ms > 1000:
                target_ms = max(0, min(dur_ms - 400, target_ms))
            self._pl_audio_player.setPosition(target_ms)
            sec = target_ms / 1000.0
            if self.current_media_state:
                self.current_media_state.position = sec
                self.current_media_state.raw_position = sec
                self.current_media_state.created_at = time.time()
                self.current_media_state.captured_at = time.monotonic()
            self.playback_clock.seek_immediate(sec)
            if hasattr(self, "video_display") and self.video_display:
                self.video_display.seek_immediate(sec)
            self.update_lyric_display()
            return

        if self.current_media_state:
            dur = float(getattr(self.current_media_state, "duration", 0.0) or 0.0)
            if dur > 1.0:
                target = min(dur - 0.4, target)
            if self.media_listener:
                self.media_listener.send_control("seek_absolute", target)
            self.current_media_state.position = target
            self.current_media_state.raw_position = target
            self.current_media_state.created_at = time.time()
            self.current_media_state.captured_at = time.monotonic()
            self.playback_clock.seek_immediate(target)
            if hasattr(self, "video_display") and self.video_display:
                self.video_display.seek_immediate(target)
            self.update_lyric_display()

    def skip_next_track(self):
        """Skips immediately to the next track in the active YouTube Playlist, or in YouTube/Spotify/Chrome/Edge."""
        if self._playlist_active and self._playlist_tracks:
            self.play_next_playlist_track(manual=True)
            return
        if self.media_listener:
            self.media_listener.send_control("next")

    # ---------------------------------------------------------
    # Built-in YouTube Playlist Playback Engine
    # ---------------------------------------------------------
    def _cleanup_old_pl_worker(self, w):
        if w in self._old_pl_workers:
            if w.isRunning():
                QTimer.singleShot(600, lambda ww=w: self._cleanup_old_pl_worker(ww))
                return
            self._old_pl_workers.remove(w)

    def _retire_pl_worker(self, w):
        if w is None:
            return
        w.cancel()
        self._old_pl_workers.append(w)
        if w.isRunning():
            w.finished.connect(lambda ww=w: QTimer.singleShot(600, lambda www=ww: self._cleanup_old_pl_worker(www)))
        else:
            QTimer.singleShot(600, lambda ww=w: self._cleanup_old_pl_worker(ww))

    def get_playlist_state(self) -> dict:
        track_title = ""
        if 0 <= self._playlist_index < len(self._playlist_tracks):
            track_title = self._playlist_tracks[self._playlist_index].get("title") or ""
        return {
            "active": self._playlist_active,
            "playlist_id": self._active_playlist.get("id") if isinstance(self._active_playlist, dict) else None,
            "index": self._playlist_index,
            "total": len(self._playlist_tracks),
            "track_title": track_title,
            "shuffle": self._playlist_shuffle,
            "repeat": self._playlist_repeat,
        }

    def _emit_playlist_state(self):
        self.playlist_state_changed.emit(self.get_playlist_state())

    def set_playlist_shuffle(self, enabled: bool):
        self._playlist_shuffle = bool(enabled)
        self._emit_playlist_state()

    def set_playlist_repeat(self, mode: str):
        if mode in ("all", "one", "off"):
            self._playlist_repeat = mode
        self._emit_playlist_state()

    def play_playlist_track(self, playlist_dict: dict, track_index: int = 0):
        """Starts playing the chosen track from a saved YouTube playlist directly inside LyricNow."""
        if not isinstance(playlist_dict, dict):
            return
        tracks = playlist_dict.get("tracks") or []
        if not tracks:
            return
        idx = max(0, min(int(track_index), len(tracks) - 1))
        track = tracks[idx]
        vid = str(track.get("video_id") or "").strip()
        if not vid:
            return

        self._playlist_active = True
        self._active_playlist = playlist_dict
        self._playlist_tracks = list(tracks)
        self._playlist_index = idx
        self._pl_cached_video_url = ""
        self._pl_cached_video_id = vid

        title = str(track.get("title") or "YouTube Track").strip()
        artist = str(track.get("artist") or playlist_dict.get("author") or "YouTube").strip()
        dur = float(track.get("duration") or 0.0)

        # Reset active track visuals, lyrics & audio player cleanly
        self._track_debounce_timer.stop()
        self._cancel_inflight_lyric_fetch()
        self._track_gen = self._gen_tracker.cancel_all()
        self._active_track_identity = (title, artist)
        self.current_video_id = vid
        self._pending_yt_intro_sec = 0.0
        self._resolved_orig_title = ""
        self._resolved_orig_artist = ""
        self._orig_title_retried_gen = -1
        self._resolved_ytdlp_meta = None
        self._ytdlp_meta_retried_gen = -1
        self._current_lyric_candidates = []
        self._set_wrong_lyrics_alert(False)
        self.current_lyrics = None
        self._lyric_line_times = []
        self.current_line_index = -99
        self._track_offset_user_set = False
        self.settings["sync_offset"] = 0.0
        self._last_applied_sync_offset = 0.0
        self.playback_clock.reset(0.0, is_playing=False, playback_rate=1.0, duration=dur)
        self._reset_track_artwork(clear_display=True)
        self.set_playlist_pill(playlist_dict)
        self._update_render_timer_state()

        if self._pl_audio_player:
            self._pl_audio_player.stop()
            self._pl_audio_player.setSource(QUrl())

        self.current_media_state = MediaState(
            title=title,
            artist=artist,
            album=playlist_dict.get("title") or "YouTube Playlist",
            is_playing=False,
            position=0.0,
            duration=dur,
        )

        pl_tag = f"[{idx + 1}/{len(tracks)}] "
        clean_disp = format_clean_display_title(title, artist)
        self.lbl_song_info.setText(f"{pl_tag}{clean_disp}")

        loading_txt = tr(self._lang(), "fetching_lyrics")
        self.lbl_prev2.setText("")
        self.lbl_prev.setText("")
        self.lbl_active.setText(loading_txt)
        if hasattr(self, "karaoke_widget"):
            self.karaoke_widget.set_static_text(loading_txt)
        self.lbl_active_romaji.setText("")
        self.lbl_active_romaji.setVisible(False)
        self.lbl_active_trans.setText("")
        self.lbl_active_trans.setVisible(False)
        self.lbl_next.setText("")
        self.lbl_next2.setText("")

        # Start async lyrics fetch immediately in parallel with YouTube stream resolution!
        self._dur_recheck_key = (title, int(round(dur / 5.0))) if dur > 30.0 else None
        self._start_async_lyric_fetch(self._track_gen, title, artist, dur, is_recheck=False, video_id=vid)

        # Resolve audio + video HLS streams & HD artwork in ONE background yt-dlp worker
        self._pl_stream_req_id += 1
        req_id = self._pl_stream_req_id
        if self._pl_stream_worker is not None:
            old_w = self._pl_stream_worker
            self._pl_stream_worker = None
            try:
                old_w.artwork_ready.disconnect()
                old_w.intro_offset_ready.disconnect()
                old_w.streams_ready.disconnect()
                old_w.failed.disconnect()
            except Exception:
                pass
            self._retire_pl_worker(old_w)

        w = PlaylistStreamWorker(req_id, vid, want_video=True)
        w.artwork_ready.connect(self._on_pl_artwork_ready)
        w.intro_offset_ready.connect(self._on_pl_intro_ready)
        w.streams_ready.connect(self._on_pl_streams_ready)
        w.failed.connect(self._on_pl_stream_failed)
        self._pl_stream_worker = w
        w.start()
        self._emit_playlist_state()

    def _on_pl_artwork_ready(self, req_id: int, vid: str, img_bytes: bytes):
        if req_id != self._pl_stream_req_id or not self._playlist_active or not img_bytes:
            return
        self.current_thumb_bytes = img_bytes
        self._artwork_priority = 2
        self._update_adaptive_theme_from_source(img_bytes)
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.set_fallback_artwork(img_bytes)

    def _on_pl_intro_ready(self, req_id: int, vid: str, intro_sec: float):
        if req_id != self._pl_stream_req_id or not self._playlist_active or intro_sec < 3.0:
            return
        self._pending_yt_intro_sec = float(intro_sec)
        self._maybe_apply_mv_intro_offset()

    def _on_pl_streams_ready(self, req_id: int, info: dict):
        if req_id != self._pl_stream_req_id or not self._playlist_active or not isinstance(info, dict):
            return
        vid = info.get("video_id") or self.current_video_id
        audio_url = info.get("audio_url") or ""
        video_url = info.get("video_url") or ""
        thumb = info.get("thumb_bytes") or self.current_thumb_bytes
        dur = float(info.get("duration") or 0.0)

        self._pl_cached_video_id = vid
        self._pl_cached_video_url = video_url

        # Capture structured yt-dlp track/artist/album metadata when available
        yt_track = str(info.get("track") or "").strip()
        yt_t_art = str(info.get("track_artist") or "").strip()
        yt_album = str(info.get("album") or "").strip()
        if yt_track or yt_t_art or yt_album:
            self._resolved_ytdlp_meta = {"track": yt_track, "artist": yt_t_art, "album": yt_album}

        # Recover true untranslated YouTube title (e.g. 'Hằng ssi - NHẸ BUÔNG' when playlist flat title was auto-translated!)
        orig_t = str(info.get("title") or "").strip()
        orig_a = str(info.get("artist") or "").strip()
        if orig_t and self.current_media_state:
            self._resolved_orig_title = orig_t
            self._resolved_orig_artist = orig_a
            if orig_t.lower() != (self.current_media_state.title or "").strip().lower():
                self.current_media_state.title = orig_t
                if orig_a:
                    self.current_media_state.artist = orig_a
                if 0 <= self._playlist_index < len(self._playlist_tracks):
                    self._playlist_tracks[self._playlist_index]["title"] = orig_t
                    if orig_a:
                        self._playlist_tracks[self._playlist_index]["artist"] = orig_a
                pl_tag = f"[{self._playlist_index + 1}/{len(self._playlist_tracks)}] "
                disp_a = orig_a or self.current_media_state.artist
                clean_disp = format_clean_display_title(orig_t, disp_a, ytdlp_meta=self._resolved_ytdlp_meta)
                self.lbl_song_info.setText(f"{pl_tag}{clean_disp}")
                # Retry lyric fetch with untranslated title ONLY if not already running an initial lookup
                if not (self.current_lyrics and self.current_lyrics.get("has_real_timestamps")) and not self._is_lyric_fetch_inflight():
                    self._orig_title_retried_gen = self._track_gen
                    eff_dur = dur if dur > 10.0 else float(self.current_media_state.duration or 0.0)
                    self._start_async_lyric_fetch(
                        self._track_gen, orig_t, disp_a, eff_dur,
                        is_recheck=(self.current_lyrics is not None), video_id=vid or "", ytdlp_meta=self._resolved_ytdlp_meta
                    )

        if self.current_media_state and dur > 10.0:
            self.current_media_state.duration = dur

        if self._pl_audio_player and audio_url:
            self._pl_audio_player.setSource(QUrl(audio_url))
            self._pl_audio_player.play()
            now_m = time.monotonic()
            if self.current_media_state:
                self.current_media_state.is_playing = True
                self.current_media_state.position = 0.0
                self.current_media_state.raw_position = 0.0
                self.current_media_state.captured_at = now_m
            self.playback_clock.reset(0.0, is_playing=True, playback_rate=1.0, duration=dur, captured_at=now_m)
            self._update_render_timer_state()

        wants_video = (self.display_mode == 1) or (self.display_mode == 3 and self.karaoke_show_video)
        if hasattr(self, "video_display") and self.video_display:
            self._current_video_req_key = self.video_display.load_direct_stream(
                req_token=str(self._track_gen),
                video_id=vid,
                video_url=video_url,
                thumb_bytes=thumb,
                position_sec=0.0,
                is_playing=True,
                artwork_only=(not wants_video),
            )
        self._maybe_apply_mv_intro_offset()

    def _on_pl_stream_failed(self, req_id: int, err_msg: str):
        if req_id != self._pl_stream_req_id or not self._playlist_active:
            return
        print(f"[PlaylistStream Error] {err_msg}")
        if self.current_media_state:
            self.lbl_song_info.setText(f"{self.current_media_state.title} ({tr(self._lang(), 'pl_stream_err')})")

    def _on_pl_audio_status_changed(self, status):
        if not self._playlist_active or not self._pl_audio_player:
            return
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            if self._playlist_repeat == "one":
                self._pl_audio_player.setPosition(0)
                self._pl_audio_player.play()
                if hasattr(self, "video_display") and self.video_display:
                    self.video_display.seek_immediate(0.0)
            else:
                QTimer.singleShot(250, lambda: self.play_next_playlist_track(manual=False))

    def _on_pl_playback_state_changed(self, _state):
        if not self._playlist_active:
            return
        self._update_render_timer_state()
        self.update_lyric_display()

    def _on_pl_audio_error(self, err, err_str):
        print(f"[PlaylistAudio Error] {err}: {err_str}")

    def play_prev_playlist_track(self):
        if not self._playlist_active or not self._playlist_tracks:
            return
        # If more than 4s into track, restart current track first; otherwise go previous
        if self._pl_audio_player and self._pl_audio_player.position() > 4000:
            self._pl_audio_player.setPosition(0)
            if hasattr(self, "video_display") and self.video_display:
                self.video_display.seek_immediate(0.0)
            return
        n = len(self._playlist_tracks)
        prev_idx = (self._playlist_index - 1) % n
        self.play_playlist_track(self._active_playlist, prev_idx)

    def play_next_playlist_track(self, manual: bool = True):
        if not self._playlist_active or not self._playlist_tracks:
            return
        n = len(self._playlist_tracks)
        if n <= 1:
            if manual or self._playlist_repeat in ("all", "one"):
                self.play_playlist_track(self._active_playlist, 0)
            return
        if self._playlist_shuffle:
            choices = [i for i in range(n) if i != self._playlist_index]
            nxt = random.choice(choices) if choices else 0
            self.play_playlist_track(self._active_playlist, nxt)
            return
        nxt = self._playlist_index + 1
        if nxt >= n:
            if manual or self._playlist_repeat == "all":
                nxt = 0
            else:
                return
        self.play_playlist_track(self._active_playlist, nxt)

    def stop_playlist_mode(self):
        """Stops internal YouTube Playlist playback and immediately resumes Windows GSMTC media detection."""
        if not self._playlist_active:
            return
        self._playlist_active = False
        self._pl_stream_req_id += 1
        self._pl_cached_video_url = ""
        self._pl_cached_video_id = ""
        if self._pl_stream_worker is not None:
            old_w = self._pl_stream_worker
            self._pl_stream_worker = None
            try:
                old_w.artwork_ready.disconnect()
                old_w.intro_offset_ready.disconnect()
                old_w.streams_ready.disconnect()
                old_w.failed.disconnect()
            except Exception:
                pass
            self._retire_pl_worker(old_w)
        if self._pl_audio_player:
            self._pl_audio_player.stop()
            self._pl_audio_player.setSource(QUrl())
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.stop_video(clear_artwork=True)
        self._active_track_identity = None
        self._emit_playlist_state()
        self._handle_media_updated(self._last_gsmtc_state)

    def jump_to_prev_line(self):
        if not self.current_lyrics or not self.current_lyrics.get("lines"):
            return
        target_idx = 0 if self.current_line_index <= 0 else self.current_line_index - 1
        self._sync_to_line_index(target_idx)

    def jump_to_next_line(self):
        if not self.current_lyrics or not self.current_lyrics.get("lines"):
            return
        lines = self.current_lyrics["lines"]
        if self.current_line_index < 0:
            target_idx = 0
        elif self.current_line_index >= len(lines) - 1:
            target_idx = len(lines) - 1
        else:
            target_idx = self.current_line_index + 1
        self._sync_to_line_index(target_idx)

    def _sync_to_line_index(self, target_idx: int):
        if not self.current_lyrics or not self.current_lyrics.get("lines"):
            return
        lines = self.current_lyrics["lines"]
        if target_idx < 0 or target_idx >= len(lines):
            return

        target_time = lines[target_idx]["time"]
        if self.current_media_state:
            loc_pos = self.playback_clock.get_position()
            learned_tempo = self.remix_engine.record_manual_sync_tap(loc_pos, target_time)
            if learned_tempo is not None:
                self._persist_track_tempo(learned_tempo)
                self._show_status_toast(
                    tr(self._lang(), "remix_toast_mode", badge=self.remix_engine.format_mode_badge()),
                    duration_ms=2000,
                )
            base_lrc_pos = self.remix_engine.map_position_to_lyric_time(
                loc_pos, 0.0, self.get_active_device_offset_ms()
            )
            needed_offset = max(-45.0, min(75.0, round(target_time - base_lrc_pos, 2)))
            self._track_offset_user_set = True
            self._persist_track_offset(needed_offset, emit_autosave=True)

            info_prefix = format_clean_display_title(
                self.current_media_state.title,
                self.current_media_state.artist,
                ytdlp_meta=self._resolved_ytdlp_meta,
            )
            self.lbl_song_info.setText(
                f"{info_prefix}  ({tr(self._lang(), 'sync_saved', idx=target_idx + 1, off=needed_offset)})"
            )

        prev_idx = self.current_line_index
        self.current_line_index = target_idx
        self._last_break_placeholder = None
        self.lbl_prev2.setText(lines[target_idx - 2]["text"] if target_idx >= 2 else "")
        self.lbl_prev.setText(lines[target_idx - 1]["text"] if target_idx > 0 else "")
        self.lbl_active.setText(lines[target_idx]["text"])
        if hasattr(self, "karaoke_widget"):
            self.karaoke_widget.set_lyric_line(lines, target_idx)
            self.karaoke_widget.set_playback_time(target_time)
        self._update_active_translation_label(target_idx)
        self.lbl_next.setText(lines[target_idx + 1]["text"] if target_idx + 1 < len(lines) else "")
        self.lbl_next2.setText(lines[target_idx + 2]["text"] if target_idx + 2 < len(lines) else "")
        if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "trigger_transition") and self.isVisible():
            direction = -1 if (prev_idx >= 0 and target_idx < prev_idx) else 1
            self.lyrics_widget.trigger_transition(
                direction=direction,
                color_hi=getattr(self, "_active_color_hi", "#7dd3fc"),
                color_sub=getattr(self, "_active_color_sub", "rgba(255, 255, 255, 0.78)"),
                color_far=getattr(self, "_active_color_far", "rgba(255, 255, 255, 0.42)"),
                dock_mode=(self._dock_mode != "off"),
                animate=True,
            )

    def toggle_lock(self):
        self.is_locked = not self.is_locked
        lang = self._lang()
        want_ghost = bool(self.is_locked and self.settings.get("ghost_mode_on_lock", True))
        app_inst = QApplication.instance()
        is_offscreen = (app_inst is not None and app_inst.platformName().lower() == "offscreen")
        if not is_offscreen:
            try:
                set_click_through(int(self.winId()), want_ghost)
            except Exception:
                pass
        self._ghost_active = want_ghost

        if self.is_locked:
            self.btn_lock.set_icon_state("lock", normal_color="#f59e0b", hover_color="#fbbf24")
            self.btn_lock.setToolTip(tr(lang, "tip_locked"))
            self.size_grip.setVisible(False)
            self.setCursor(Qt.CursorShape.ArrowCursor)
            if want_ghost:
                self._show_status_toast(tr(lang, "ghost_on_toast"), duration_ms=2600)
                if not bool(self.settings.get("always_show_controls", False)):
                    self.set_controls_visible(False, animate=True)
        else:
            self.btn_lock.set_icon_state("unlock", normal_color="#cbd5e1", hover_color="#ffffff")
            self.btn_lock.setToolTip(tr(lang, "tip_lock"))
            self.size_grip.setVisible(not self.is_fullscreen)
            self._show_status_toast(tr(lang, "ghost_off_toast"), duration_ms=1800)

    def on_bt_battery_updated(self, state):
        """Updates inline Bluetooth headphone battery inside the merged audio chip."""
        self.current_bt_state = state
        if not state or not state.connected:
            self._bt_tooltip_summary = ""
            if hasattr(self, "lbl_bt_batt_icon"):
                self.lbl_bt_batt_icon.setVisible(False)
            if hasattr(self, "lbl_bt_text"):
                self.lbl_bt_text.setText("")
                self.lbl_bt_text.setVisible(False)
            self._refresh_audio_chip_tooltip(self._active_device_name)
            self.update_volume_icon(self._cur_vol_pct, self._cur_vol_muted, self._active_device_name)
            return

        # Choose battery icon & color based on minimum active battery %
        min_pct = state.effective_min_battery()
        if min_pct is not None:
            if min_pct >= 85:
                batt_key = "battery_full"
            elif min_pct >= 60:
                batt_key = "battery_3"
            elif min_pct >= 35:
                batt_key = "battery_2"
            elif min_pct >= 15:
                batt_key = "battery_1"
            else:
                batt_key = "battery_0"

            if min_pct >= 50:
                batt_color = "#4ade80"
            elif min_pct >= 20:
                batt_color = "#fbbf24"
            else:
                batt_color = "#f43f5e"

            self.lbl_bt_batt_icon.setPixmap(IconFactory.create_pixmap(batt_key, batt_color, 13))
            self.lbl_bt_batt_icon.setVisible(True)
        else:
            self.lbl_bt_batt_icon.setVisible(False)

        dev_name = state.device_name or "Bluetooth"
        if state.has_lr_split:
            l_on = state.left_connected and state.left_battery is not None
            r_on = state.right_connected and state.right_battery is not None
            if l_on and r_on:
                l_chg = "+" if state.left_charging else ""
                r_chg = "+" if state.right_charging else ""
                self.lbl_bt_text.setText(f"L {state.left_battery}%{l_chg} | R {state.right_battery}%{r_chg}")
                tip = f"{dev_name}: L {state.left_battery}% | R {state.right_battery}%"
            elif l_on:
                l_chg = "+" if state.left_charging else ""
                self.lbl_bt_text.setText(f"L {state.left_battery}%{l_chg}")
                tip = f"{dev_name}: L {state.left_battery}%"
            elif r_on:
                r_chg = "+" if state.right_charging else ""
                self.lbl_bt_text.setText(f"R {state.right_battery}%{r_chg}")
                tip = f"{dev_name}: R {state.right_battery}%"
            elif state.overall_battery is not None:
                self.lbl_bt_text.setText(f"{state.overall_battery}%")
                tip = f"{dev_name}: {state.overall_battery}%"
            else:
                self.lbl_bt_text.setText(dev_name[:10])
                tip = dev_name
            if state.case_battery is not None:
                tip += f" | Case {state.case_battery}%"
        else:
            if state.overall_battery is not None:
                self.lbl_bt_text.setText(f"{state.overall_battery}%")
                tip = f"{dev_name}: {state.overall_battery}%"
            else:
                self.lbl_bt_text.setText(dev_name[:10])
                tip = dev_name

        self._bt_tooltip_summary = tip
        self.lbl_bt_text.setVisible(True)
        self._refresh_audio_chip_tooltip(self.volume_manager.get_device_name())
        self.update_volume_icon(self._cur_vol_pct, self._cur_vol_muted, self.volume_manager.get_device_name())

    def toggle_compact(self):
        """Legacy helper mapped cleanly to Pill/Dock mode."""
        self.set_dock_mode("top" if self._dock_mode == "off" else "off", save=True)

    # ---------------------------------------------------------
    # Phase 3 UX: Hover-Reveal, Overflow Menu, Pill/Dock, Presets,
    # Real DWM Acrylic Blur & Auto-Hide on Other Fullscreen Apps
    # ---------------------------------------------------------
    def _update_top_bar_responsiveness(self):
        """Shows Zoom -/+ in Mode 2 and gracefully folds secondary icons when window is very narrow."""
        if not hasattr(self, "btn_zoom_out") or self._dock_mode != "off":
            return
        w = self.width()
        is_m2 = (self.display_mode == 2)
        show_zoom = is_m2 and (w >= 430)
        self.btn_zoom_out.setVisible(show_zoom)
        self.btn_zoom_in.setVisible(show_zoom)
        show_aux = (w >= (485 if is_m2 else 390))
        self.btn_settings.setVisible(show_aux)
        self.btn_lock.setVisible(show_aux)

    def _dock_more_menu_pos(self) -> QPoint:
        if hasattr(self, "btn_dock_more"):
            return self.btn_dock_more.mapToGlobal(QPoint(0, self.btn_dock_more.height() + 4))
        return self.mapToGlobal(QPoint(self.width() - 120, self.height()))

    def _position_dock_controls(self):
        """Positions floating mini caption & zoom strip at the right edge of the ~48px Pill/Dock bar."""
        if not hasattr(self, "dock_controls_widget"):
            return
        if self._dock_mode == "off":
            self.dock_controls_widget.setVisible(False)
            return
        show_zoom = self.width() >= 380
        self.btn_dock_zoom_out.setVisible(show_zoom)
        self.btn_dock_zoom_in.setVisible(show_zoom)
        self.dock_controls_widget.adjustSize()
        cw = self.container.width()
        ch = self.container.height()
        dw = self.dock_controls_widget.width()
        dh = self.dock_controls_widget.height()
        if cw > 20 and ch > 20:
            x = max(6, cw - dw - 8)
            y = max(2, (ch - dh) // 2)
            self.dock_controls_widget.move(x, y)
            self.dock_controls_widget.raise_()

    def _set_dock_controls_visible(self, visible: bool):
        if not hasattr(self, "dock_controls_widget"):
            return
        if self._dock_mode == "off":
            self.dock_controls_widget.setVisible(False)
            return
        want = bool(visible) or bool(self.settings.get("always_show_controls", False)) or self._more_menu_open
        if want:
            self._position_dock_controls()
            self.dock_controls_widget.setVisible(True)
            self.dock_controls_widget.raise_()
        else:
            self.dock_controls_widget.setVisible(False)

    def _update_seek_buttons_visibility(self):
        if not hasattr(self, "btn_seek_back") or not hasattr(self, "btn_seek_fwd"):
            return
        # Always show -10s / +10s playback controls unless Pill/Dock mode is active
        show_seek = (self._dock_mode == "off") and (not self.is_compact)
        self.btn_seek_back.setVisible(show_seek)
        self.btn_seek_fwd.setVisible(show_seek)

    def _on_controls_fade_finished(self):
        if not self._controls_visible and self._dock_mode == "off":
            if hasattr(self, "top_bar_widget"):
                self.top_bar_widget.setVisible(False)

    def set_controls_visible(self, visible: bool, animate: bool = True):
        """Fades top toolbar on hover while keeping bottom playback & audio controls always visible (hidden only in Pill/Dock mode)."""
        if not hasattr(self, "top_bar_widget") or not hasattr(self, "bottom_bar_widget"):
            return

        if self._dock_mode != "off":
            self._controls_visible = False
            self._top_fade_anim.stop()
            self._bot_fade_anim.stop()
            self.top_bar_widget.setVisible(False)
            self.bottom_bar_widget.setVisible(False)
            self._set_dock_controls_visible(visible)
            self._position_karaoke_video_btn()
            return

        # Bottom media/audio controls stay always visible whenever Pill/Dock mode is OFF
        self._bot_fade_anim.stop()
        self._bot_opacity.setOpacity(1.0)
        self.bottom_bar_widget.setVisible(True)

        if bool(self.settings.get("always_show_controls", False)):
            visible = True

        self._controls_visible = bool(visible)
        self._top_fade_anim.stop()
        try:
            self._top_fade_anim.finished.disconnect(self._on_controls_fade_finished)
        except Exception:
            pass

        if self._controls_visible:
            self.top_bar_widget.setVisible(True)
            if animate:
                self._top_fade_anim.setDuration(160)
                self._top_fade_anim.setStartValue(self._top_opacity.opacity())
                self._top_fade_anim.setEndValue(1.0)
                self._top_fade_anim.start()
            else:
                self._top_opacity.setOpacity(1.0)
        else:
            if animate and self.isVisible():
                self._top_fade_anim.setDuration(220)
                self._top_fade_anim.setStartValue(self._top_opacity.opacity())
                self._top_fade_anim.setEndValue(0.0)
                self._top_fade_anim.finished.connect(self._on_controls_fade_finished)
                self._top_fade_anim.start()
            else:
                self._top_opacity.setOpacity(0.0)
                self.top_bar_widget.setVisible(False)

        self._update_seek_buttons_visibility()
        self._position_karaoke_video_btn()

    def _bump_hover_timer(self, delay_ms: int = 2000):
        if bool(self.settings.get("always_show_controls", False)):
            self._hover_hide_timer.stop()
            return
        if self._more_menu_open or (self._audio_popup is not None and self._audio_popup.isVisible()):
            self._hover_hide_timer.stop()
            return
        self._hover_hide_timer.start(max(400, int(delay_ms)))

    def _on_hover_idle_timeout(self):
        if bool(self.settings.get("always_show_controls", False)):
            return
        if self._more_menu_open or (self._audio_popup is not None and self._audio_popup.isVisible()):
            return
        self._is_hovered = False
        if self._dock_mode != "off":
            self._set_dock_controls_visible(False)
            return
        self.set_controls_visible(False, animate=True)

    def _open_more_menu(self, global_pos: Optional[QPoint] = None):
        """Opens the overflow '...' menu hosting Translate, Zoom, Search, Wrong Lyrics, Playlist, Dock, Presets, Fullscreen, Tray & Exit."""
        lang = self._lang()
        accent = self.adaptive_palette.get("accent_hex", "#38bdf8") if isinstance(self.adaptive_palette, dict) else "#38bdf8"
        menu = QMenu(self)
        menu_qss = f"""
            QMenu {{
                background-color: #111827;
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 8px;
                padding: 5px;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
                font-size: 12px;
            }}
            QMenu::item {{
                padding: 6px 20px 6px 12px;
                border-radius: 5px;
            }}
            QMenu::item:selected {{
                background-color: {accent};
                color: #09090b;
                font-weight: bold;
            }}
            QMenu::separator {{
                height: 1px;
                background: rgba(255, 255, 255, 0.12);
                margin: 4px 8px;
            }}
        """
        menu.setStyleSheet(menu_qss)

        act_trans = menu.addAction(IconFactory.create_icon("language", accent, 14), tr(lang, "menu_translate"))
        act_trans.setCheckable(True)
        act_trans.setChecked(bool(self.settings.get("enable_translation", True)))
        act_trans.triggered.connect(self.toggle_translation)

        act_zin = menu.addAction(IconFactory.create_icon("zoom_in", "#e2e8f0", 14), tr(lang, "menu_zoom_in"))
        act_zin.triggered.connect(lambda _c=False: self.zoom_lyrics(2))

        act_zout = menu.addAction(IconFactory.create_icon("zoom_out", "#e2e8f0", 14), tr(lang, "menu_zoom_out"))
        act_zout.triggered.connect(lambda _c=False: self.zoom_lyrics(-2))

        menu.addSeparator()

        act_search = menu.addAction(IconFactory.create_icon("search", "#e2e8f0", 14), tr(lang, "menu_search"))
        act_search.triggered.connect(self.request_search.emit)

        act_wrong = menu.addAction(IconFactory.create_icon("sliders", "#fbbf24", 14), tr(lang, "menu_wrong_lyrics"))
        act_wrong.triggered.connect(self.open_wrong_lyrics_picker)

        # Remix / Tempo & Opening-Lyric Identification Submenu
        rmx_badge = self.remix_engine.format_mode_badge()
        if self._last_audio_snap and self._last_audio_snap.live_bpm > 0:
            rmx_badge = f"{rmx_badge} | {self._last_audio_snap.live_bpm:.0f} BPM"
        remix_sub = menu.addMenu(IconFactory.create_icon("clock", accent, 14), tr(lang, "menu_remix_sync", badge=rmx_badge))
        remix_sub.setStyleSheet(menu_qss)
        for m_key, m_i18n in (("auto", "remix_mode_auto"), ("original", "remix_mode_orig"), ("remix", "remix_mode_remix")):
            act_rm = remix_sub.addAction(tr(lang, m_i18n))
            act_rm.setCheckable(True)
            act_rm.setChecked(self.remix_engine.user_mode_override == m_key)
            act_rm.triggered.connect(lambda _c=False, mk=m_key: self._set_remix_mode_override(mk))
        remix_sub.addSeparator()
        act_t_up = remix_sub.addAction(tr(lang, "remix_tempo_up"))
        act_t_up.triggered.connect(lambda _c=False: self._adjust_remix_tempo(0.02))
        act_t_dn = remix_sub.addAction(tr(lang, "remix_tempo_down"))
        act_t_dn.triggered.connect(lambda _c=False: self._adjust_remix_tempo(-0.02))
        act_t_rst = remix_sub.addAction(tr(lang, "remix_tempo_reset"))
        act_t_rst.triggered.connect(lambda _c=False: self._reset_remix_tempo())
        remix_sub.addSeparator()
        act_id_open = remix_sub.addAction(tr(lang, "remix_identify_opening"))
        act_id_open.triggered.connect(lambda _c=False: self._maybe_identify_by_opening_lyrics(manual=True))

        act_pl = menu.addAction(IconFactory.create_icon("playlist", "#e2e8f0", 14), tr(lang, "menu_playlist"))
        act_pl.triggered.connect(self.request_playlist.emit)

        menu.addSeparator()

        # Pill / Dock Submenu
        dock_sub = menu.addMenu(IconFactory.create_icon("dock", "#cbd5e1", 14), tr(lang, "menu_dock"))
        dock_sub.setStyleSheet(menu_qss)
        for d_key, i18n_k in (("off", "dock_off"), ("top", "dock_top"), ("bottom", "dock_bottom")):
            act_d = dock_sub.addAction(tr(lang, i18n_k))
            act_d.setCheckable(True)
            act_d.setChecked(self._dock_mode == d_key)
            act_d.triggered.connect(lambda checked=False, dm=d_key: self.set_dock_mode(dm, save=True))

        # UI Presets Submenu
        preset_sub = menu.addMenu(IconFactory.create_icon("palette", "#cbd5e1", 14), tr(lang, "menu_presets"))
        preset_sub.setStyleSheet(menu_qss)
        cur_preset = str(self.settings.get("ui_preset", "standard") or "standard").lower()
        for p_key, i18n_k in (("minimal", "preset_minimal"), ("standard", "preset_standard"), ("full", "preset_full")):
            act_p = preset_sub.addAction(tr(lang, i18n_k))
            act_p.setCheckable(True)
            act_p.setChecked(cur_preset == p_key)
            act_p.triggered.connect(lambda checked=False, pn=p_key: self.apply_preset(pn))

        if self._dock_mode == "off":
            act_fs = menu.addAction(IconFactory.create_icon("eye", "#e2e8f0", 14), tr(lang, "menu_fullscreen"))
            act_fs.setCheckable(True)
            act_fs.setChecked(self.is_fullscreen)
            act_fs.triggered.connect(lambda _c=False: self.toggle_fullscreen())

        menu.addSeparator()

        act_tray = menu.addAction(IconFactory.create_icon("tray", "#cbd5e1", 14), tr(lang, "menu_to_tray"))
        act_tray.triggered.connect(lambda _c=False: self.hide())

        act_exit = menu.addAction(IconFactory.create_icon("close", "#f43f5e", 14), tr(lang, "menu_exit"))
        act_exit.triggered.connect(lambda _c=False: self.request_exit.emit())

        if not isinstance(global_pos, QPoint):
            global_pos = self.btn_more.mapToGlobal(QPoint(0, self.btn_more.height() + 4))

        # Keep overflow menu cleanly inside monitor bounds (especially when opened from bottom Pill/Dock!)
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            mh = menu.sizeHint().height()
            mw = menu.sizeHint().width()
            gx = max(avail.left() + 4, min(global_pos.x(), avail.right() - mw - 4))
            gy = global_pos.y()
            if gy + mh > avail.bottom() - 4:
                gy = max(avail.top() + 4, global_pos.y() - mh - 32)
            global_pos = QPoint(gx, gy)

        self._more_menu_open = True
        self._hover_hide_timer.stop()
        try:
            menu.exec(global_pos)
        finally:
            self._more_menu_open = False
            self._bump_hover_timer()

    def set_dock_mode(self, mode: str, save: bool = True):
        """Switches between normal overlay ('off') and single-line ~48px Pill/Dock ('top' | 'bottom')."""
        norm = str(mode or "off").strip().lower()
        if norm not in ("off", "top", "bottom"):
            norm = "off"

        if norm != "off":
            if self.is_fullscreen:
                self.toggle_fullscreen(force_exit=True)
            if self._dock_mode == "off" and self._pre_dock_geom is None:
                self._pre_dock_geom = QRect(self.geometry())
            self._dock_mode = norm
            self.settings["dock_mode"] = norm

            self.outer_layout.setContentsMargins(4, 2, 4, 2)
            self._container_layout.setContentsMargins(16, 2, 16, 2)
            self._container_layout.setSpacing(1)
            self.container.set_corner_radius(20.0)

            self.top_bar_widget.setVisible(False)
            self.bottom_bar_widget.setVisible(False)
            self.btn_karaoke_video.setVisible(False)
            self.lbl_song_info.setVisible(False)
            self.btn_playlist_pill.setVisible(False)
            self.lbl_prev2.setVisible(False)
            self.lbl_prev.setVisible(False)
            self.lbl_active_romaji.setVisible(False)
            self.lbl_active_trans.setVisible(False)
            self.lbl_next.setVisible(False)
            self.lbl_next2.setVisible(False)
            self.split_stage.set_video_visible(False, animate=False)
            self.video_display.stop_video(clear_artwork=False)
            self._apply_lyrics_top_margin()

            self.lbl_active.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if hasattr(self, "karaoke_widget"):
                self.karaoke_widget.set_align_progress(1.0)

            screen = self.screen() or QApplication.primaryScreen()
            avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
            pill_h = 48
            pill_w = min(860, max(460, int(avail.width() * 0.56)))
            px = avail.x() + (avail.width() - pill_w) // 2
            py = (avail.top() + 6) if norm == "top" else (avail.bottom() - pill_h - 6)

            self._suppress_resize_save = True
            try:
                self.setMinimumSize(320, 44)
                self.setGeometry(px, py, pill_w, pill_h)
            finally:
                self._suppress_resize_save = False

            self._apply_win_acrylic()
            self._update_render_timer_state()
            self._fit_active_lyric_fonts()
            self._set_dock_controls_visible(bool(self.settings.get("always_show_controls", False)) or self._is_hovered)
            QTimer.singleShot(0, self._position_dock_controls)
            self.update()
        else:
            was_docked = (self._dock_mode != "off")
            self._dock_mode = "off"
            self.settings["dock_mode"] = "off"
            self._set_dock_controls_visible(False)

            self.outer_layout.setContentsMargins(10, 10, 10, 10)
            self._container_layout.setContentsMargins(14, 8, 14, 4)
            self._container_layout.setSpacing(4)
            self.container.set_corner_radius(14.0)

            restore_geom = self._pre_dock_geom
            self._pre_dock_geom = None

            self._apply_mode_layout(resize_window=(was_docked and restore_geom is None))
            if restore_geom is not None and restore_geom.isValid() and restore_geom.height() >= 80:
                self._suppress_resize_save = True
                try:
                    self.setGeometry(restore_geom)
                finally:
                    self._suppress_resize_save = False

            self.apply_settings(self.settings)
            self._update_render_timer_state()
            self.set_controls_visible(
                bool(self.settings.get("always_show_controls", False)) or self._is_hovered,
                animate=False,
            )

        if save:
            self.settings_autosave.emit(self.settings)

    def apply_preset(self, preset_name: str):
        """Applies Minimal / Standard / Full UI preset cleanly and persists settings."""
        updated = apply_ui_preset(self.settings, preset_name)
        self.settings.update(updated)
        if self._dock_mode != "off" and updated.get("dock_mode", "off") == "off":
            self.set_dock_mode("off", save=False)
        self.apply_settings(self.settings)
        self.set_controls_visible(
            bool(self.settings.get("always_show_controls", False)) or self._is_hovered,
            animate=False,
        )
        self.settings_autosave.emit(self.settings)

    def _apply_win_acrylic(self) -> bool:
        """Applies real Windows DWM Acrylic blur + configurable dark scrim (50-65%)."""
        scrim_alpha = max(0.50, min(0.65, float(self.settings.get("acrylic_tint_alpha", 0.58) or 0.58)))
        scrim_rgb = (
            tuple(self.adaptive_palette.get("scrim_rgb", (15, 23, 42)))
            if isinstance(self.adaptive_palette, dict)
            else (15, 23, 42)
        )
        acrylic_wanted = bool(self.settings.get("acrylic_enabled", True)) and not self.is_fullscreen
        app_inst = QApplication.instance()
        if sys.platform != "win32" or (app_inst is not None and app_inst.platformName().lower() == "offscreen"):
            self._acrylic_active = False
            self.container.set_acrylic_style(scrim_rgb=scrim_rgb, scrim_alpha=scrim_alpha, acrylic_active=False)
            return False
        ok = False
        try:
            hwnd = int(self.winId())
            if hwnd:
                ok = apply_acrylic_blur(
                    hwnd,
                    enabled=acrylic_wanted,
                    tint_rgb=scrim_rgb,
                    tint_alpha=scrim_alpha,
                    rounded=not self.is_fullscreen,
                )
        except Exception:
            ok = False
        self._acrylic_active = bool(ok and acrylic_wanted)
        self.container.set_acrylic_style(
            scrim_rgb=scrim_rgb,
            scrim_alpha=scrim_alpha,
            acrylic_active=self._acrylic_active,
        )
        return self._acrylic_active

    def _check_other_app_fullscreen(self):
        """Auto-hides overlay whenever another application runs fullscreen, and restores when it exits."""
        if not bool(self.settings.get("auto_hide_fullscreen", True)):
            if self._hidden_by_fullscreen:
                self._hidden_by_fullscreen = False
                self.show()
            return
        app_inst = QApplication.instance()
        if app_inst is not None and app_inst.platformName().lower() == "offscreen":
            return
        if self.is_fullscreen:
            return
        try:
            other_fs = is_other_app_fullscreen(int(self.winId()))
        except Exception:
            other_fs = False
        if other_fs and self.isVisible() and not self._hidden_by_fullscreen:
            self._hidden_by_fullscreen = True
            self.hide()
        elif (not other_fs) and self._hidden_by_fullscreen:
            self._hidden_by_fullscreen = False
            self.show()

    def enterEvent(self, event):
        self._is_hovered = True
        if self._dock_mode == "off":
            self.set_controls_visible(True, animate=True)
            self._bump_hover_timer(2000)
        else:
            self._set_dock_controls_visible(True)
            self._bump_hover_timer(2200)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._is_hovered = False
        self._update_seek_buttons_visibility()
        if not bool(self.settings.get("always_show_controls", False)):
            self._bump_hover_timer(1500 if self._dock_mode == "off" else 1200)
        super().leaveEvent(event)

    def contextMenuEvent(self, event):
        self._open_more_menu(event.globalPos())
        event.accept()

    # ---------------------------------------------------------
    # Smooth Zero-Snap-Back Windows DWM Drag & Resize System
    # ---------------------------------------------------------
    def _begin_move_resize_lock(self):
        """
        Suspends layered-window repaints (UpdateLayeredWindow) while Windows DWM slides or resizes
        the frameless translucent overlay so Qt's backingstore NEVER fights DWM and snaps the
        window backwards mid-drag!
        """
        if self._in_size_move:
            return
        self._in_size_move = True
        if hasattr(self, "sync_timer") and self.sync_timer:
            self.sync_timer.stop()
        if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "stop_animation"):
            self.lyrics_widget.stop_animation(reset=True)
        if hasattr(self, "vol_sync_timer") and self.vol_sync_timer:
            self.vol_sync_timer.stop()
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.set_repaint_suspended(True)

    def _end_move_resize_lock(self):
        """Resumes 60 FPS video/lyric updates cleanly the instant Windows DWM finishes move/resize."""
        if not self._in_size_move:
            return
        self._in_size_move = False
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.set_repaint_suspended(False)
        self._update_render_timer_state()
        if not self.is_fullscreen and self._dock_mode == "off":
            self.settings["win_x"] = self.x()
            self.settings["win_y"] = self.y()
            if self.display_mode == 1:
                self.settings["mode1_w"] = self.width()
                self.settings["mode1_h"] = self.height()
            elif self.display_mode == 3:
                self.settings["mode3_w"] = self.width()
                self.settings["mode3_h"] = self.height()
            elif not self.is_compact:
                self.settings["win_w"] = self.width()
                self.settings["win_h"] = self.height()
        if getattr(self, "_pending_settings_after_move", False):
            self._pending_settings_after_move = False
            self.apply_settings(self.settings)
        self.update_lyric_display()

    def _verify_move_resize_still_active(self):
        """Safety unlock loop so _in_size_move / sync_timer can NEVER stay stuck after any click or drag."""
        if not self._in_size_move:
            return
        try:
            lbtn_down = bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
            if not lbtn_down:
                self._end_move_resize_lock()
            else:
                QTimer.singleShot(150, self._verify_move_resize_still_active)
        except Exception:
            self._end_move_resize_lock()

    def _get_edge_at(self, pos: QPoint):
        w, h = self.width(), self.height()
        m = self.BORDER_MARGIN
        x, y = pos.x(), pos.y()

        left = x <= m
        right = x >= w - m
        top = y <= m
        bottom = y >= h - m

        if top and left: return "top_left"
        if top and right: return "top_right"
        if bottom and left: return "bottom_left"
        if bottom and right: return "bottom_right"
        if left: return "left"
        if right: return "right"
        if top: return "top"
        if bottom: return "bottom"
        return None

    def mouseMoveEvent(self, event):
        if not self.is_locked:
            self._is_hovered = True
            if self._dock_mode == "off":
                if not self._controls_visible:
                    self.set_controls_visible(True, animate=True)
                self._bump_hover_timer(2000)
            else:
                self._set_dock_controls_visible(True)
                self._bump_hover_timer(2200)

        if self.is_locked or self.is_fullscreen:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return

        pos = event.position().toPoint()

        # Pill/Dock mode supports horizontal left/right edge resizing while keeping ~48px pill height!
        if self._dock_mode != "off":
            if event.buttons() == Qt.MouseButton.LeftButton and self.active_edge in ("left", "right"):
                global_pos = event.globalPosition().toPoint()
                delta = global_pos - self.press_global_pos
                geom = self.press_geom
                screen = self.screen() or QApplication.primaryScreen()
                avail = screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)
                min_w = 320
                max_w = max(460, avail.width() - 16)
                new_x, new_w = geom.x(), geom.width()
                if self.active_edge == "right":
                    new_w = max(min_w, min(max_w, geom.width() + delta.x()))
                elif self.active_edge == "left":
                    w_cand = max(min_w, min(max_w, geom.width() - delta.x()))
                    new_x = geom.x() + (geom.width() - w_cand)
                    new_w = w_cand
                self._suppress_resize_save = True
                try:
                    self.setGeometry(new_x, geom.y(), new_w, geom.height())
                finally:
                    self._suppress_resize_save = False
                event.accept()
                return

            dock_edge = "left" if pos.x() <= self.BORDER_MARGIN else ("right" if pos.x() >= self.width() - self.BORDER_MARGIN else None)
            self.setCursor(Qt.CursorShape.SizeHorCursor if dock_edge else Qt.CursorShape.ArrowCursor)
            return

        edge = self._get_edge_at(pos)

        if event.buttons() == Qt.MouseButton.LeftButton and self.active_edge:
            global_pos = event.globalPosition().toPoint()
            delta = global_pos - self.press_global_pos
            geom = self.press_geom

            if self.display_mode == 1:
                min_w, min_h = 620, 300
            elif self.display_mode == 3:
                min_w, min_h = 540, 280
            else:
                min_w, min_h = 280, 68
            new_x, new_y, new_w, new_h = geom.x(), geom.y(), geom.width(), geom.height()

            if "right" in self.active_edge:
                new_w = max(min_w, geom.width() + delta.x())
            if "bottom" in self.active_edge:
                new_h = max(min_h, geom.height() + delta.y())
            if "left" in self.active_edge:
                w_candidate = geom.width() - delta.x()
                if w_candidate >= min_w:
                    new_w = w_candidate
                    new_x = geom.x() + delta.x()
            if "top" in self.active_edge:
                h_candidate = geom.height() - delta.y()
                if h_candidate >= min_h:
                    new_h = h_candidate
                    new_y = geom.y() + delta.y()

            self.setGeometry(new_x, new_y, new_w, new_h)
            event.accept()
            return

        if event.buttons() == Qt.MouseButton.LeftButton and not self.drag_position.isNull():
            self.move(event.globalPosition().toPoint() - self.drag_position)
            event.accept()
            return

        if edge in ["top_left", "bottom_right"]:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edge in ["top_right", "bottom_left"]:
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edge in ["left", "right"]:
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edge in ["top", "bottom"]:
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)

    def _edge_to_qt_edges(self, edge: str):
        mapping = {
            "left": Qt.Edge.LeftEdge,
            "right": Qt.Edge.RightEdge,
            "top": Qt.Edge.TopEdge,
            "bottom": Qt.Edge.BottomEdge,
            "top_left": Qt.Edge.TopEdge | Qt.Edge.LeftEdge,
            "top_right": Qt.Edge.TopEdge | Qt.Edge.RightEdge,
            "bottom_left": Qt.Edge.BottomEdge | Qt.Edge.LeftEdge,
            "bottom_right": Qt.Edge.BottomEdge | Qt.Edge.RightEdge,
        }
        return mapping.get(edge)

    def mousePressEvent(self, event):
        if not self.is_locked:
            self._is_hovered = True
            if self._dock_mode == "off":
                if not self._controls_visible:
                    self.set_controls_visible(True, animate=True)
                self._bump_hover_timer(2000)
            else:
                self._set_dock_controls_visible(True)
                self._bump_hover_timer(2200)

        if self.is_locked or self.is_fullscreen:
            return

        if self._dock_mode != "off":
            if event.button() == Qt.MouseButton.LeftButton:
                pos = event.position().toPoint()
                dock_edge = "left" if pos.x() <= self.BORDER_MARGIN else ("right" if pos.x() >= self.width() - self.BORDER_MARGIN else None)
                if dock_edge:
                    self._begin_move_resize_lock()
                    self.active_edge = dock_edge
                    self.press_geom = self.geometry()
                    self.press_global_pos = event.globalPosition().toPoint()
                    event.accept()
            return

        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            edge = self._get_edge_at(pos)
            win_handle = self.windowHandle()

            if edge:
                qt_edges = self._edge_to_qt_edges(edge)
                if win_handle and qt_edges is not None:
                    self._begin_move_resize_lock()
                    if win_handle.startSystemResize(qt_edges):
                        QTimer.singleShot(220, self._verify_move_resize_still_active)
                        event.accept()
                        return
                    self._end_move_resize_lock()
                self._begin_move_resize_lock()
                self.active_edge = edge
                self.press_geom = self.geometry()
                self.press_global_pos = event.globalPosition().toPoint()
            else:
                # Hand drag directly to Windows DWM with layered repaints paused (zero stutter, zero snap-back!)
                if win_handle:
                    self._begin_move_resize_lock()
                    if win_handle.startSystemMove():
                        QTimer.singleShot(220, self._verify_move_resize_still_active)
                        event.accept()
                        return
                    self._end_move_resize_lock()
                self._begin_move_resize_lock()
                self.drag_position = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def _get_current_monitor_info(self):
        screen = self.screen() or QApplication.primaryScreen()
        if not screen:
            return "PRIMARY|0,0|1920x1080", (0, 0, 1920, 1080)
        sg = screen.geometry()
        ag = screen.availableGeometry()
        mon_key = make_monitor_key(screen.name(), (sg.x(), sg.y(), sg.width(), sg.height()))
        bounds = (ag.x(), ag.y(), ag.width(), ag.height())
        return mon_key, bounds

    def _save_current_monitor_geometry(self):
        if self.is_fullscreen or self._dock_mode != "off" or self.is_compact or getattr(self, "_suppress_resize_save", False):
            return
        mon_key, _ = self._get_current_monitor_info()
        self.settings["monitor_geometries"] = save_monitor_geometry(
            self.settings.get("monitor_geometries"),
            mon_key,
            self.display_mode,
            (self.x(), self.y(), self.width(), self.height()),
        )

    def _restore_monitor_geometry(self, mode: Optional[int] = None) -> bool:
        target_mode = int(mode if mode is not None else self.display_mode)
        mon_key, bounds = self._get_current_monitor_info()
        min_w, min_h = (620, 300) if target_mode == 1 else ((540, 280) if target_mode == 3 else (280, 68))
        saved_rect = load_monitor_geometry(
            self.settings.get("monitor_geometries"),
            mon_key,
            target_mode,
            bounds,
            min_w=min_w,
            min_h=min_h,
        )
        if saved_rect is not None:
            rx, ry, rw, rh = saved_rect
        else:
            rx, ry, rw, rh = clamp_rect_to_bounds(
                (self.x(), self.y(), self.width(), self.height()),
                bounds,
                min_w=min_w,
                min_h=min_h,
            )
        self._suppress_resize_save = True
        try:
            self.setGeometry(rx, ry, rw, rh)
        finally:
            self._suppress_resize_save = False
        return saved_rect is not None

    def _on_screen_changed(self, _screen):
        """Re-applies per-monitor DPI layout, Acrylic blur & dock edge when dragged onto another monitor."""
        if self._dock_mode in ("top", "bottom"):
            self.set_dock_mode(self._dock_mode, save=False)
        else:
            self._apply_win_acrylic()
            self._fit_active_lyric_fonts()
            QTimer.singleShot(0, lambda: self._update_song_title_position(animate=False))

    def moveEvent(self, event):
        super().moveEvent(event)
        if not self.is_fullscreen and self._dock_mode == "off" and not getattr(self, "_in_size_move", False):
            self.settings["win_x"] = self.x()
            self.settings["win_y"] = self.y()
            self._save_current_monitor_geometry()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            minimized = self.isMinimized()
            self._update_render_timer_state()
            if minimized:
                if hasattr(self, "video_display") and self.video_display:
                    self.video_display.stop_video(clear_artwork=False)
                self.visibility_changed.emit(False)
            elif self.isVisible():
                self._apply_win_acrylic()
                self.visibility_changed.emit(True)
                if self._dock_mode == "off" and (self.display_mode == 1 or (self.display_mode == 3 and self.karaoke_show_video)):
                    QTimer.singleShot(50, self._trigger_track_media_load)
                QTimer.singleShot(0, self._update_top_bar_responsiveness)
                QTimer.singleShot(0, self._position_dock_controls)

    def hideEvent(self, event):
        super().hideEvent(event)
        # Drop timers & video decoding to zero while hidden/minimized to tray or hidden behind fullscreen app
        if hasattr(self, "lyrics_widget") and hasattr(self.lyrics_widget, "stop_animation"):
            self.lyrics_widget.stop_animation(reset=True)
        self._update_render_timer_state()
        if hasattr(self, "video_display") and self.video_display:
            self.video_display.stop_video(clear_artwork=False)
        self.visibility_changed.emit(False)

    def showEvent(self, event):
        super().showEvent(event)
        if self._native_move_filter is None:
            app_inst = QApplication.instance()
            if app_inst is not None:
                self._native_move_filter = _WinMoveResizeEventFilter(self)
                app_inst.installNativeEventFilter(self._native_move_filter)
        if not self._screen_signal_connected:
            wh = self.windowHandle()
            if wh is not None:
                try:
                    wh.screenChanged.connect(self._on_screen_changed)
                    self._screen_signal_connected = True
                except Exception:
                    pass
        self._register_global_hotkeys()
        self._apply_win_acrylic()
        self._update_render_timer_state()
        self.visibility_changed.emit(True)
        if self._dock_mode == "off" and (self.display_mode == 1 or (self.display_mode == 3 and self.karaoke_show_video)):
            QTimer.singleShot(50, self._trigger_track_media_load)
        QTimer.singleShot(0, self.sync_system_volume)
        QTimer.singleShot(0, self._fit_active_lyric_fonts)
        QTimer.singleShot(0, self._position_karaoke_video_btn)
        QTimer.singleShot(0, self._update_top_bar_responsiveness)
        QTimer.singleShot(0, self._position_dock_controls)
        QTimer.singleShot(0, lambda: self._update_song_title_position(animate=False))
        QTimer.singleShot(0, self._position_offset_toast)
        QTimer.singleShot(0, self._position_debug_hud)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.is_fullscreen and self._dock_mode == "off" and not getattr(self, "_suppress_resize_save", False):
            if self.display_mode == 1:
                self.settings["mode1_w"] = self.width()
                self.settings["mode1_h"] = self.height()
            elif self.display_mode == 3:
                self.settings["mode3_w"] = self.width()
                self.settings["mode3_h"] = self.height()
            elif not self.is_compact:
                self.settings["win_w"] = self.width()
                self.settings["win_h"] = self.height()
            self._save_current_monitor_geometry()
        self._position_karaoke_video_btn()
        self._update_top_bar_responsiveness()
        self._position_dock_controls()
        self._update_bottom_bar_labels()
        self._position_offset_toast()
        self._position_debug_hud()
        if hasattr(self, "lbl_song_info") and not getattr(self.lbl_song_info, "_animating", False):
            self._update_song_title_position(animate=False)
        if hasattr(self, "lbl_active_trans") and hasattr(self, "lbl_active_romaji"):
            has_sub = bool(self.lbl_active_trans.text() or self.lbl_active_romaji.text()) and not self.is_compact and bool(self.settings.get("enable_translation", True))
            self._sync_surrounding_lines_visibility(has_foreign_sub=has_sub)
            self._fit_active_lyric_fonts()

    def mouseDoubleClickEvent(self, event):
        """Double-click on Pill/Dock expands back to normal window; double-click top header toggles maximize."""
        if self.is_locked or event.button() != Qt.MouseButton.LeftButton:
            super().mouseDoubleClickEvent(event)
            return
        if self._dock_mode != "off":
            self.set_dock_mode("off", save=True)
            event.accept()
            return
        if event.position().toPoint().y() <= 44:
            self.toggle_fullscreen()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        self.active_edge = None
        self.drag_position = QPoint()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        if getattr(self, "_in_size_move", False):
            self._end_move_resize_lock()

        if self.is_fullscreen or self._dock_mode != "off":
            return

        self.settings["win_x"] = self.x()
        self.settings["win_y"] = self.y()
        if self.display_mode == 1:
            self.settings["mode1_w"] = self.width()
            self.settings["mode1_h"] = self.height()
        elif self.display_mode == 3:
            self.settings["mode3_w"] = self.width()
            self.settings["mode3_h"] = self.height()
        elif not self.is_compact:
            self.settings["win_w"] = self.width()
            self.settings["win_h"] = self.height()
