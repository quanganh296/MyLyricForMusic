import math
import re
import time
from typing import Any, Dict, List, Optional, Tuple
from modules.qt_compat import (
    QWidget, QLabel, QPushButton, QMenu, Qt, Signal, QTimer,
    QPainter, QPainterPath, QColor, QFont, QFontMetrics,
    QPen, QBrush, QLinearGradient, QRect, QRectF, QSize, QSizePolicy
)
from modules.icon_factory import IconFactory
from modules.i18n import tr


_CJK_CHAR_RE = re.compile(r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\u0e00-\u0e7f]')
_TOKEN_SPLIT_RE = re.compile(
    r'[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]'
    r'|\s+'
    r'|[^\s\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+'
)
_VOWEL_GROUP_RE = re.compile(
    r'[aeiouyàáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ]+',
    re.IGNORECASE
)


def _count_line_syllables(text: str) -> float:
    """Estimates vocal syllable count for Vietnamese, English, and CJK lines."""
    if not text:
        return 1.0
    cjk_count = len(_CJK_CHAR_RE.findall(text))
    non_cjk = _CJK_CHAR_RE.sub(" ", text)
    words = [w for w in re.split(r'\s+', non_cjk.strip()) if re.search(r'[a-zA-Z0-9\u00c0-\u024f\u1e00-\u1eff]', w)]
    lat_syl = 0.0
    for w in words:
        v_groups = len(_VOWEL_GROUP_RE.findall(w))
        # Vietnamese words are typically 1 syllable; longer English words scale with vowel groups
        lat_syl += max(1.0, min(4.0, float(v_groups)))
    return max(1.0, float(cjk_count) + lat_syl)


def has_explicit_word_timestamps(line: Dict[str, Any]) -> bool:
    """Returns True ONLY when the lyric line carries real word-level timestamps (e.g. Enhanced LRC)."""
    if not isinstance(line, dict):
        return False
    words = line.get("words")
    return isinstance(words, list) and len(words) >= 2


def compute_line_time_span(lines: List[Dict[str, Any]], idx: int) -> Tuple[float, float]:
    """Computes clean (line_start, line_end) timestamps for line-level smooth gradient sweep."""
    if not lines or idx < 0 or idx >= len(lines):
        return 0.0, 0.0
    t_start = float(lines[idx].get("time", 0.0))
    if idx + 1 < len(lines):
        raw_gap = max(0.35, float(lines[idx + 1].get("time", t_start + 3.5)) - t_start)
        active_dur = min(raw_gap * 0.94, 7.5)
    else:
        active_dur = 4.0
    return t_start, t_start + max(0.35, active_dur)


def build_karaoke_word_schedule(lines: list, idx: int) -> list:
    """
    Builds exact word-level highlight intervals ONLY when lines[idx] contains real Enhanced LRC
    or word-level timestamps. For line-only LRC, returns tokenized words sharing the uniform line
    span so KaraokeLyricWidget renders a smooth line-level gradient instead of guessing word weights.
    """
    if not lines or idx < 0 or idx >= len(lines):
        return []

    line = lines[idx]
    text = (line.get("text") or "").strip()
    if not text:
        return []

    t_start, t_end = compute_line_time_span(lines, idx)

    # 1. Exact enhanced word-level LRC timestamps (<mm:ss.xx>) when present
    if has_explicit_word_timestamps(line):
        explicit_words = line["words"]
        next_line_t = float(lines[idx + 1]["time"]) if idx + 1 < len(lines) else (t_start + 3.5)
        out = []
        for wi, w in enumerate(explicit_words):
            ws = float(w.get("time", t_start))
            if wi + 1 < len(explicit_words):
                we = max(ws + 0.05, float(explicit_words[wi + 1].get("time", ws + 0.25)))
            else:
                we = max(ws + 0.12, min(next_line_t, ws + 0.85))
            wt = w.get("text") or ""
            if not out:
                wt = wt.lstrip()
            if not wt:
                continue
            out.append({"text": wt, "start": ws, "end": we, "is_space": wt.isspace()})
        if out:
            return out

    # 2. Line-only LRC: tokenize for clean word-wrapping only (no fake word-weight timing!)
    raw_tokens = _TOKEN_SPLIT_RE.findall(text)
    if not raw_tokens:
        return [{"text": text, "start": t_start, "end": t_end, "is_space": False}]
    return [
        {"text": tok, "start": t_start, "end": t_end, "is_space": tok.isspace()}
        for tok in raw_tokens
    ]


_RGBA_CSS_RE = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9]*\.?[0-9]+))?\s*\)",
    re.IGNORECASE,
)


def parse_css_color(spec: str, fallback: str = "#ffffff") -> QColor:
    """Parses hex ('#7dd3fc') or CSS 'rgba(255, 255, 255, 0.78)' into a valid QColor."""
    s = (spec or "").strip()
    if s:
        m = _RGBA_CSS_RE.fullmatch(s)
        if m:
            r = max(0, min(255, int(m.group(1))))
            g = max(0, min(255, int(m.group(2))))
            b = max(0, min(255, int(m.group(3))))
            a_raw = m.group(4)
            if a_raw is not None:
                a_f = float(a_raw)
                a = int(round(a_f * 255.0)) if a_f <= 1.0 else int(round(a_f))
                a = max(0, min(255, a))
            else:
                a = 255
            return QColor(r, g, b, a)
        c = QColor(s)
        if c.isValid():
            return c
    fb = QColor(fallback)
    return fb if fb.isValid() else QColor("#ffffff")


def lerp_color(c1: QColor, c2: QColor, t: float) -> QColor:
    """Linearly interpolates two QColors (RGBA) with clamping."""
    p = max(0.0, min(1.0, float(t)))
    return QColor(
        int(round(c1.red() + (c2.red() - c1.red()) * p)),
        int(round(c1.green() + (c2.green() - c1.green()) * p)),
        int(round(c1.blue() + (c2.blue() - c1.blue()) * p)),
        int(round(c1.alpha() + (c2.alpha() - c1.alpha()) * p)),
    )


class OutlinedLyricLabel(QLabel):
    """
    Lightweight custom-painted QLabel adding a crisp dark outline + subtle shadow around lyric text
    plus zero-layout-thrash GPU-friendly scale, opacity & color-crossfade animation transforms.
    """

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self._outline_alpha = 185
        self._anim_scale: float = 1.0
        self._anim_alpha: float = 1.0
        self._anim_color: Optional[QColor] = None

    def set_outline_alpha(self, alpha: int) -> None:
        a = max(0, min(255, int(alpha)))
        if a != self._outline_alpha:
            self._outline_alpha = a
            self.update()

    def set_anim_state(
        self,
        scale: float = 1.0,
        alpha: float = 1.0,
        color_override: Optional[QColor] = None,
    ) -> None:
        sc = max(0.5, min(1.5, float(scale)))
        al = max(0.0, min(1.0, float(alpha)))
        col_changed = (
            (color_override is None) != (self._anim_color is None)
            or (color_override is not None and self._anim_color is not None and color_override != self._anim_color)
        )
        if abs(sc - self._anim_scale) > 0.001 or abs(al - self._anim_alpha) > 0.002 or col_changed:
            self._anim_scale = sc
            self._anim_alpha = al
            self._anim_color = QColor(color_override) if color_override is not None else None
            self.update()

    def reset_anim_state(self) -> None:
        self.set_anim_state(scale=1.0, alpha=1.0, color_override=None)

    def paintEvent(self, event):
        txt = self.text()
        if not txt or self._anim_alpha <= 0.005:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.setFont(self.font())

        if self._anim_alpha < 0.998:
            painter.setOpacity(self._anim_alpha)

        al = self.alignment()
        if abs(self._anim_scale - 1.0) > 0.001:
            if al & Qt.AlignmentFlag.AlignHCenter:
                px = self.width() * 0.5
            elif al & Qt.AlignmentFlag.AlignRight:
                px = float(self.width())
            else:
                px = 0.0
            py = self.height() * 0.5
            painter.translate(px, py)
            painter.scale(self._anim_scale, self._anim_scale)
            painter.translate(-px, -py)

        flags = int(al.value) if hasattr(al, "value") else int(al)
        if self.wordWrap():
            ww = Qt.TextFlag.TextWordWrap
            flags |= int(ww.value) if hasattr(ww, "value") else int(ww)

        rect = self.contentsRect()
        if self._outline_alpha > 0:
            outline_col = QColor(0, 0, 0, self._outline_alpha)
            painter.setPen(outline_col)
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 2)):
                painter.drawText(rect.translated(dx, dy), flags, txt)

        if self._anim_color is not None and self._anim_color.isValid():
            fg = self._anim_color
        else:
            fg = self.palette().color(self.foregroundRole())
            if not fg.isValid() or fg.alpha() == 0:
                fg = QColor("#ffffff")
        painter.setPen(fg)
        painter.drawText(rect, flags, txt)
        painter.end()


class LyricAnimatedViewport(QWidget):
    """
    Smooth 60-FPS Apple-Music-style lyric transition viewport:
    - Glides the entire lyric stack smoothly upward on line change via inner content container
      (zero clipping of individual lines and zero layout thrashing).
    - Old active line (lbl_prev) smoothly shrinks back to normal size (1.18x -> 1.00x) and dims
      from highlight color to soft muted color while gliding up.
    - New active line (lbl_active / karaoke_widget) smoothly glides up and zooms in (0.80x -> 1.00x)
      while brightening into the active highlight color.
    - Upcoming lines (lbl_next / lbl_next2) glide smoothly upward while keeping normal size (1.00x)
      and soft muted color waiting for their turn.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.content = QWidget(self)
        self.content.setMouseTracking(True)
        self.content.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.content.setStyleSheet("background: transparent;")

        self._widgets: Dict[str, Any] = {}
        self._animating: bool = False
        self._direction: int = 1
        self._start_mono: float = 0.0
        self._duration_sec: float = 0.36
        self._start_slide_y: float = 0.0
        self._slide_y: float = 0.0
        self._col_hi = QColor("#7dd3fc")
        self._col_sub = QColor(255, 255, 255, 198)
        self._col_far = QColor(255, 255, 255, 108)

        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    def bind_lyric_widgets(
        self,
        lbl_prev2=None,
        lbl_prev=None,
        lbl_active=None,
        karaoke_widget=None,
        lbl_romaji=None,
        lbl_trans=None,
        lbl_next=None,
        lbl_next2=None,
    ) -> None:
        self._widgets = {
            "prev2": lbl_prev2,
            "prev": lbl_prev,
            "active": lbl_active,
            "karaoke": karaoke_widget,
            "romaji": lbl_romaji,
            "trans": lbl_trans,
            "next": lbl_next,
            "next2": lbl_next2,
        }

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.content.setGeometry(0, int(round(self._slide_y)), self.width(), self.height())

    def is_animating(self) -> bool:
        return self._animating

    def stop_animation(self, reset: bool = True) -> None:
        self._timer.stop()
        self._animating = False
        if reset:
            self._slide_y = 0.0
            self.content.move(0, 0)
            for key, w in self._widgets.items():
                if w is not None and hasattr(w, "reset_anim_state"):
                    w.reset_anim_state()

    def trigger_transition(
        self,
        direction: int = 1,
        color_hi: str = "#7dd3fc",
        color_sub: str = "rgba(255, 255, 255, 0.78)",
        color_far: str = "rgba(255, 255, 255, 0.42)",
        dock_mode: bool = False,
        animate: bool = True,
    ) -> None:
        """Starts a silky ~360ms transition animation on lyric line switch."""
        if not animate:
            self.stop_animation(reset=True)
            return

        self._direction = -1 if direction < 0 else 1
        self._col_hi = parse_css_color(color_hi, "#7dd3fc")
        self._col_sub = parse_css_color(color_sub, "rgba(255, 255, 255, 0.78)")
        self._col_far = parse_css_color(color_far, "rgba(255, 255, 255, 0.42)")
        self._duration_sec = 0.26 if dock_mode else 0.36
        travel = 14.0 if dock_mode else min(30.0, max(18.0, self.height() * 0.11))
        self._start_slide_y = travel if self._direction > 0 else -travel
        self._start_mono = time.monotonic()
        self._animating = True
        self._apply_progress(0.0)
        if not self._timer.isActive():
            self._timer.start()

    def _apply_progress(self, raw_t: float) -> None:
        t = max(0.0, min(1.0, float(raw_t)))
        # OutCubic deceleration: crisp takeoff, velvety smooth landing
        ease = 1.0 - (1.0 - t) ** 3

        self._slide_y = self._start_slide_y * (1.0 - ease)
        self.content.move(0, int(round(self._slide_y)))

        lbl_prev2 = self._widgets.get("prev2")
        lbl_prev = self._widgets.get("prev")
        lbl_active = self._widgets.get("active")
        karaoke = self._widgets.get("karaoke")
        lbl_romaji = self._widgets.get("romaji")
        lbl_trans = self._widgets.get("trans")
        lbl_next = self._widgets.get("next")
        lbl_next2 = self._widgets.get("next2")

        if self._direction > 0:
            # Forward:
            # - Old active line (now in lbl_prev) shrinks back to normal size (1.18 -> 1.0) & dims highlight -> muted
            if lbl_prev is not None:
                prev_scale = 1.18 - 0.18 * ease
                prev_col = lerp_color(self._col_hi, self._col_sub, ease)
                lbl_prev.set_anim_state(scale=prev_scale, alpha=1.0, color_override=prev_col)
            if lbl_prev2 is not None:
                p2_col = lerp_color(self._col_sub, self._col_far, ease)
                lbl_prev2.set_anim_state(scale=1.0, alpha=1.0, color_override=p2_col)
            # - New active line glides up and zooms in (0.80 -> 1.0) while brightening muted -> highlight
            act_scale = 0.80 + 0.20 * ease
            act_alpha = 0.72 + 0.28 * ease
            act_col = lerp_color(self._col_sub, self._col_hi, ease)
            if lbl_active is not None:
                lbl_active.set_anim_state(scale=act_scale, alpha=act_alpha, color_override=act_col)
            if karaoke is not None:
                karaoke.set_anim_state(scale=act_scale, alpha=act_alpha)
            # - Romaji & translation glide smoothly with soft fade-in
            sub_alpha = 0.28 + 0.72 * ease
            if lbl_romaji is not None:
                lbl_romaji.set_anim_state(scale=1.0, alpha=sub_alpha, color_override=None)
            if lbl_trans is not None:
                lbl_trans.set_anim_state(scale=1.0, alpha=sub_alpha, color_override=None)
            # - Upcoming lines glide up keeping NORMAL size (1.0) and SOFT muted color waiting their turn
            if lbl_next is not None:
                next_alpha = 0.55 + 0.45 * ease
                lbl_next.set_anim_state(scale=1.0, alpha=next_alpha, color_override=None)
            if lbl_next2 is not None:
                lbl_next2.set_anim_state(scale=1.0, alpha=ease, color_override=None)
        else:
            # Backward jump / seek: reverse vertical slide, gently scale new active in
            if lbl_prev is not None:
                lbl_prev.set_anim_state(scale=1.0, alpha=0.55 + 0.45 * ease, color_override=None)
            if lbl_prev2 is not None:
                lbl_prev2.set_anim_state(scale=1.0, alpha=ease, color_override=None)
            act_scale = 0.84 + 0.16 * ease
            act_alpha = 0.75 + 0.25 * ease
            if lbl_active is not None:
                lbl_active.set_anim_state(scale=act_scale, alpha=act_alpha, color_override=None)
            if karaoke is not None:
                karaoke.set_anim_state(scale=act_scale, alpha=act_alpha)
            if lbl_romaji is not None:
                lbl_romaji.set_anim_state(scale=1.0, alpha=0.35 + 0.65 * ease, color_override=None)
            if lbl_trans is not None:
                lbl_trans.set_anim_state(scale=1.0, alpha=0.35 + 0.65 * ease, color_override=None)
            if lbl_next is not None:
                next_scale = 1.14 - 0.14 * ease
                next_col = lerp_color(self._col_hi, self._col_sub, ease)
                lbl_next.set_anim_state(scale=next_scale, alpha=1.0, color_override=next_col)
            if lbl_next2 is not None:
                lbl_next2.set_anim_state(scale=1.0, alpha=1.0, color_override=None)

    def _tick(self) -> None:
        if not self._animating:
            self._timer.stop()
            return
        elapsed = max(0.0, time.monotonic() - self._start_mono)
        raw_t = elapsed / max(0.05, self._duration_sec)
        if raw_t >= 1.0:
            self.stop_animation(reset=True)
        else:
            self._apply_progress(raw_t)


class SegmentedModeSwitch(QWidget):
    """
    Sleek 3-segment mode switcher: [ Lyric | Karaoke | Video ]
    Placed on the left side of the simplified top bar; 1-click switch with adaptive accent highlight.
    """
    mode_selected = Signal(int)

    SEGMENTS = (
        (2, "mode_2_name", "align_center"),
        (3, "mode_3_name", "microphone"),
        (1, "mode_1_name", "film"),
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = 2
        self._accent_hex = "#38bdf8"
        self._app_lang = "vi"
        self._hover_idx = -1
        self._seg_rects: List[QRectF] = []
        self.setFixedHeight(26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self._recompute_width()

    def set_language(self, lang: str) -> None:
        lang = lang or "vi"
        if lang != self._app_lang:
            self._app_lang = lang
            self._recompute_width()
            self.update()

    def set_mode_state(self, mode: int, accent_hex: str = None) -> None:
        m = mode if mode in (1, 2, 3) else 2
        changed = (m != self._mode)
        self._mode = m
        if accent_hex and accent_hex != self._accent_hex:
            self._accent_hex = accent_hex
            changed = True
        if changed:
            self.update()

    def _recompute_width(self) -> None:
        font = QFont("Segoe UI", 9)
        font.setPixelSize(11)
        font.setBold(True)
        fm = QFontMetrics(font)
        total_w = 6
        for _, key, _ in self.SEGMENTS:
            lbl = tr(self._app_lang, key)
            total_w += max(56, fm.horizontalAdvance(lbl) + 28)
        self.setFixedWidth(min(276, total_w))

    def _compute_seg_rects(self) -> List[QRectF]:
        w = float(self.width())
        h = float(self.height())
        pad = 2.0
        inner_w = max(30.0, w - 2.0 * pad)
        n = len(self.SEGMENTS)
        seg_w = inner_w / n
        return [QRectF(pad + i * seg_w, pad, seg_w, h - 2.0 * pad) for i in range(n)]

    def mouseMoveEvent(self, event):
        pos = event.position()
        rects = self._compute_seg_rects()
        hit = -1
        for i, r in enumerate(rects):
            if r.contains(pos):
                hit = i
                break
        if hit != self._hover_idx:
            self._hover_idx = hit
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hover_idx != -1:
            self._hover_idx = -1
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            for i, r in enumerate(self._compute_seg_rects()):
                if r.contains(pos):
                    target_mode = self.SEGMENTS[i][0]
                    self.mode_selected.emit(target_mode)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        outer = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        painter.setPen(QColor(255, 255, 255, 36))
        painter.setBrush(QColor(15, 23, 42, 165))
        painter.drawRoundedRect(outer, 7.0, 7.0)

        accent = QColor(self._accent_hex)
        if not accent.isValid():
            accent = QColor("#38bdf8")

        font = QFont("Segoe UI", 9)
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        fm = QFontMetrics(font)

        rects = self._compute_seg_rects()
        for i, ((m_id, key, ic_key), r) in enumerate(zip(self.SEGMENTS, rects)):
            active = (m_id == self._mode)
            hovered = (i == self._hover_idx) and not active
            if active:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(accent)
                painter.drawRoundedRect(r, 5.5, 5.5)
                fg_hex = "#09090b"
            elif hovered:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(255, 255, 255, 28))
                painter.drawRoundedRect(r, 5.5, 5.5)
                fg_hex = "#ffffff"
            else:
                fg_hex = "#cbd5e1"

            lbl = tr(self._app_lang, key)
            pix = IconFactory.create_pixmap(ic_key, fg_hex, 11)
            tw = fm.horizontalAdvance(lbl)
            iw = pix.width() if not pix.isNull() else 0
            gap = 4 if iw > 0 else 0
            cx = r.x() + max(4.0, (r.width() - (iw + gap + tw)) / 2.0)
            if iw > 0:
                painter.drawPixmap(int(round(cx)), int(round(r.y() + (r.height() - pix.height()) / 2.0)), pix)
            painter.setPen(QColor(fg_hex))
            painter.drawText(
                QRectF(cx + iw + gap, r.y(), max(10.0, r.width() - (cx - r.x()) - iw - gap), r.height()),
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                lbl,
            )

        painter.end()


class ThinSeekBar(QWidget):
    """
    Ultra-thin ~2px interactive progress bar placed along the bottom edge of the overlay.
    Expands smoothly to 4px on hover and supports click & drag seeking.
    """
    seek_requested = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._accent_hex = "#38bdf8"
        self._hovered = False
        self._dragging = False
        self._drag_ratio = 0.0
        self.setFixedHeight(8)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)

    def set_accent(self, accent_hex: str) -> None:
        if accent_hex and accent_hex != self._accent_hex:
            self._accent_hex = accent_hex
            self.update()

    def set_progress(self, position_sec: float, duration_sec: float) -> None:
        if self._dragging:
            return
        pos = max(0.0, float(position_sec or 0.0))
        dur = max(0.0, float(duration_sec or 0.0))
        if abs(pos - self._position) >= 0.08 or abs(dur - self._duration) >= 0.5:
            self._position = pos
            self._duration = dur
            self.update()

    def _x_to_ratio(self, x: float) -> float:
        w = max(1.0, float(self.width()))
        return max(0.0, min(1.0, x / w))

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._duration > 1.0:
            self._dragging = True
            self._drag_ratio = self._x_to_ratio(event.position().x())
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._dragging and (event.buttons() & Qt.MouseButton.LeftButton):
            self._drag_ratio = self._x_to_ratio(event.position().x())
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            ratio = self._x_to_ratio(event.position().x())
            target = ratio * self._duration
            self._position = target
            self.update()
            self.seek_requested.emit(target)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        w = float(self.width())
        h = float(self.height())
        bar_h = 4.0 if (self._hovered or self._dragging) else 2.2
        y = h - bar_h - 1.0

        # Subtle background track
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 42 if not self._hovered else 72))
        painter.drawRoundedRect(QRectF(0.0, y, w, bar_h), bar_h / 2.0, bar_h / 2.0)

        ratio = self._drag_ratio if self._dragging else (
            max(0.0, min(1.0, self._position / self._duration)) if self._duration > 0.5 else 0.0
        )
        fill_w = w * ratio
        if fill_w > 0.5:
            acc = QColor(self._accent_hex)
            if not acc.isValid():
                acc = QColor("#38bdf8")
            painter.setBrush(acc)
            painter.drawRoundedRect(QRectF(0.0, y, fill_w, bar_h), bar_h / 2.0, bar_h / 2.0)

            if self._hovered or self._dragging:
                r = 3.8
                kx = max(r, min(w - r, fill_w))
                painter.setBrush(QColor("#ffffff"))
                painter.drawEllipse(QRectF(kx - r, y + bar_h / 2.0 - r, r * 2.0, r * 2.0))

        painter.end()


class ModeDropdownButton(QPushButton):
    """
    Sleek single-pill mode selector button with active mode icon, name, and right-aligned
    down-chevron arrow. Clicking opens a dark-glass dropdown menu listing all 3 modes.
    """
    mode_selected = Signal(int)

    MODE_META = {
        1: ("Video", "film", "Mode 1: Video bên phải + Lyric bên trái"),
        2: ("Lyric", "align_center", "Mode 2: Chỉ hiện Lyric căn giữa"),
        3: ("Karaoke", "microphone", "Mode 3: Hát Karaoke chữ sáng từng từ"),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._mode = 1
        self._accent_hex = "#38bdf8"
        self._app_lang = "vi"
        self._hovered = False
        self.setFixedHeight(26)
        self.setMinimumWidth(94)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setFlat(True)
        self.setStyleSheet("background: transparent; border: none;")
        self.clicked.connect(self._open_menu)

    def _mode_label(self, mode_id: int) -> str:
        return tr(self._app_lang, f"mode_{mode_id}_name")

    def _mode_desc(self, mode_id: int) -> str:
        return tr(self._app_lang, f"mode_{mode_id}_desc")

    def set_language(self, lang: str):
        self._app_lang = lang or "vi"
        self.set_mode_state(self._mode, self._accent_hex)

    def set_mode_state(self, mode: int, accent_hex: str = None):
        self._mode = mode if mode in (1, 2, 3) else 1
        if accent_hex:
            self._accent_hex = accent_hex
        label = self._mode_label(self._mode)
        self.setToolTip(tr(self._app_lang, "mode_dropdown_tip", label=label))
        # Size neatly to fit label + icon + chevron across Latin & CJK languages
        fm = QFontMetrics(QFont("Segoe UI", 9, QFont.Weight.Bold))
        needed = fm.horizontalAdvance(label) + 48
        self.setFixedWidth(max(92, needed))
        self.update()

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _open_menu(self):
        menu = QMenu(self)
        menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        accent = self._accent_hex or "#38bdf8"
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: rgba(18, 22, 34, 242);
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
                padding: 5px;
                font-family: 'Segoe UI', sans-serif;
                font-size: 12px;
                font-weight: 600;
            }}
            QMenu::item {{
                padding: 7px 14px 7px 10px;
                border-radius: 5px;
                margin: 1px 0;
            }}
            QMenu::item:selected {{
                background-color: {accent};
                color: #09090b;
            }}
        """)

        sel_tag = tr(self._app_lang, "mode_selected_tag")
        for m_id in (1, 2, 3):
            _, icon_key, _ = self.MODE_META[m_id]
            name = self._mode_label(m_id)
            desc = self._mode_desc(m_id)
            label_txt = f" {name}  {sel_tag}" if m_id == self._mode else f" {name}"
            act = menu.addAction(
                IconFactory.create_icon(icon_key, accent if m_id == self._mode else "#cbd5e1", 14),
                label_txt
            )
            act.setToolTip(desc)
            act.triggered.connect(lambda checked=False, mid=m_id: self.mode_selected.emit(mid))

        pos = self.mapToGlobal(self.rect().bottomLeft())
        pos.setY(pos.y() + 4)
        menu.exec(pos)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        bg = QColor(self._accent_hex)
        if not bg.isValid():
            bg = QColor("#38bdf8")
        if self._hovered:
            bg = bg.lighter(110)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, 6.0, 6.0)

        _, icon_key, _ = self.MODE_META[self._mode]
        label = self._mode_label(self._mode)
        fg = QColor("#09090b")

        # Left icon
        pix = IconFactory.create_pixmap(icon_key, "#09090b", 13)
        iy = int((self.height() - pix.height()) / 2)
        painter.drawPixmap(9, iy, pix)

        # Mode label text
        font = QFont("Segoe UI", 9)
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(fg)
        text_rect = QRectF(26, 0, self.width() - 46, self.height())
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, label)

        # Crisp vector down-chevron on right side
        cx = self.width() - 13.0
        cy = self.height() / 2.0 + 0.5
        pen = QPen(fg, 1.5)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        path = QPainterPath()
        path.moveTo(cx - 3.5, cy - 1.8)
        path.lineTo(cx, cy + 1.8)
        path.lineTo(cx + 3.5, cy - 1.8)
        painter.drawPath(path)
        painter.end()


class KaraokeLyricWidget(QWidget):
    """
    High-FPS word-by-word Karaoke active lyric renderer:
    - Unsung text stays soft/dimmed; each word/character smoothly lights up left-to-right
      in exact sync with song tempo (both slow ballads and fast rap!).
    - Supports continuous horizontal alignment interpolation (0.0 Left -> 1.0 Center)
      for silky-smooth slide-to-center transitions when toggling Video OFF/ON.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(34)

        self._text = ""
        self._schedule = []
        self._has_word_timestamps = False
        self._line_start = 0.0
        self._line_end = 0.0
        self._playback_time = 0.0
        self._align_progress = 0.0  # 0.0 = Left, 1.0 = Center
        self._is_intro = False
        self._anim_scale: float = 1.0
        self._anim_alpha: float = 1.0

        self._font_families = ["Segoe UI", "Yu Gothic UI", "Meiryo UI", "Malgun Gothic", "Microsoft YaHei UI", "Leelawadee UI"]
        self._font_px = 24
        self._lit_color = QColor("#7dd3fc")
        self._dim_color = QColor(255, 255, 255, 102)
        self._intro_color = QColor(255, 255, 255, 170)
        self._rows_cache = None
        self._cache_width = -1

    def set_style(self, families: list, font_px: int, lit_hex: str):
        changed = (
            self._font_families != families
            or self._font_px != font_px
            or self._lit_color.name().lower() != (lit_hex or "").lower()
        )
        self._font_families = list(families)
        self._font_px = max(14, int(font_px))
        c = QColor(lit_hex)
        if c.isValid():
            self._lit_color = c
        if changed:
            self._rows_cache = None
            self._recompute_min_height()
            self.update()

    def set_align_progress(self, p: float):
        p = max(0.0, min(1.0, float(p)))
        if abs(p - self._align_progress) > 0.001:
            self._align_progress = p
            self.update()

    @property
    def render_mode(self) -> str:
        """Returns 'intro', 'word' (true Enhanced LRC word timestamps), or 'line_gradient' (line-only LRC)."""
        if self._is_intro:
            return "intro"
        return "word" if self._has_word_timestamps else "line_gradient"

    def set_static_text(self, text: str):
        self._text = (text or "").strip()
        self._schedule = []
        self._has_word_timestamps = False
        self._line_start = 0.0
        self._line_end = 0.0
        self._is_intro = True
        self._rows_cache = None
        self._recompute_min_height()
        self.update()

    def set_lyric_line(self, lines: list, idx: int, placeholder_text: str = ""):
        if not lines or idx < 0 or idx >= len(lines):
            self._text = placeholder_text or "... (Nhạc dạo đầu) ..."
            self._schedule = []
            self._has_word_timestamps = False
            self._line_start = 0.0
            self._line_end = 0.0
            self._is_intro = True
        else:
            line = lines[idx]
            self._text = (line.get("text") or "").strip()
            self._has_word_timestamps = has_explicit_word_timestamps(line)
            self._line_start, self._line_end = compute_line_time_span(lines, idx)
            self._schedule = build_karaoke_word_schedule(lines, idx)
            self._is_intro = False
        self._rows_cache = None
        self._recompute_min_height()
        self.update()

    def set_playback_time(self, t_sec: float) -> None:
        if self._is_intro or not self._schedule:
            self._playback_time = t_sec
            return
        if abs(t_sec - self._playback_time) < 0.008:
            return
        first_start = self._schedule[0]["start"] if self._has_word_timestamps else self._line_start
        last_end = self._schedule[-1]["end"] if self._has_word_timestamps else self._line_end
        prev_t = self._playback_time
        self._playback_time = t_sec
        if (prev_t <= first_start and t_sec <= first_start) or (prev_t >= last_end and t_sec >= last_end):
            return
        self.update()

    def _make_font(self, px: int = None) -> QFont:
        f = QFont()
        f.setFamilies(self._font_families)
        f.setPixelSize(px or self._font_px)
        f.setBold(True)
        return f

    def _layout_rows(self, avail_w: int):
        """Wraps scheduled tokens into crisp visual rows with exact x/width geometry."""
        avail_w = max(160, avail_w)
        if self._rows_cache is not None and self._cache_width == avail_w:
            return self._rows_cache

        font = self._make_font(self._font_px)
        fm = QFontMetrics(font)

        # Auto-shrink slightly if a single line is super long and would wrap past 3 rows
        chosen_px = self._font_px
        for scale in (1.0, 0.90, 0.80, 0.72, 0.64):
            test_px = max(13, int(round(self._font_px * scale)))
            f_test = self._make_font(test_px)
            fm_test = QFontMetrics(f_test)
            br = fm_test.boundingRect(QRect(0, 0, avail_w, 2000), Qt.TextFlag.TextWordWrap, self._text or "A")
            if br.height() <= fm_test.lineSpacing() * 2.6 or scale == 0.64:
                chosen_px = test_px
                font = f_test
                fm = fm_test
                break

        tokens = self._schedule if self._schedule else [
            {"text": self._text, "start": 0.0, "end": 0.0, "is_space": False}
        ]

        rows = []
        curr_row = []
        curr_x = 0.0
        for tok in tokens:
            t_str = tok["text"]
            tw = float(fm.horizontalAdvance(t_str))
            if curr_row and (curr_x + tw > avail_w) and not tok["is_space"]:
                # Trim trailing space on wrapped row
                while curr_row and curr_row[-1]["is_space"]:
                    curr_row.pop()
                row_w = (curr_row[-1]["x"] + curr_row[-1]["w"]) if curr_row else 0.0
                rows.append({"items": curr_row, "width": row_w})
                curr_row = []
                curr_x = 0.0
                if tok["is_space"]:
                    continue
            if not curr_row and tok["is_space"]:
                continue
            curr_row.append({
                "text": t_str,
                "start": tok["start"],
                "end": tok["end"],
                "is_space": tok["is_space"],
                "x": curr_x,
                "w": tw,
            })
            curr_x += tw

        if curr_row:
            while curr_row and curr_row[-1]["is_space"]:
                curr_row.pop()
            if curr_row:
                row_w = curr_row[-1]["x"] + curr_row[-1]["w"]
                rows.append({"items": curr_row, "width": row_w})

        line_h = fm.lineSpacing() + 4
        self._rows_cache = (font, fm, rows, line_h, chosen_px)
        self._cache_width = avail_w
        return self._rows_cache

    def _recompute_min_height(self):
        avail_w = max(240, self.width() - 8)
        _, _, rows, line_h, _ = self._layout_rows(avail_w)
        h = max(36, len(rows) * line_h + 10)
        if self.minimumHeight() != h:
            self.setMinimumHeight(h)
            self.updateGeometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rows_cache = None
        self._recompute_min_height()

    def set_anim_state(self, scale: float = 1.0, alpha: float = 1.0) -> None:
        sc = max(0.5, min(1.5, float(scale)))
        al = max(0.0, min(1.0, float(alpha)))
        if abs(sc - self._anim_scale) > 0.001 or abs(al - self._anim_alpha) > 0.002:
            self._anim_scale = sc
            self._anim_alpha = al
            self.update()

    def reset_anim_state(self) -> None:
        self.set_anim_state(scale=1.0, alpha=1.0)

    def paintEvent(self, event):
        if self._anim_alpha <= 0.005:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        w = self.width()
        h = self.height()
        if self._anim_alpha < 0.998:
            painter.setOpacity(self._anim_alpha)
        if abs(self._anim_scale - 1.0) > 0.001:
            px = 4.0 + (w * 0.5 - 4.0) * self._align_progress
            py = h * 0.5
            painter.translate(px, py)
            painter.scale(self._anim_scale, self._anim_scale)
            painter.translate(-px, -py)

        avail_w = max(160, w - 8)
        font, fm, rows, line_h, _ = self._layout_rows(avail_w)
        painter.setFont(font)

        if not rows:
            painter.end()
            return

        total_h = len(rows) * line_h
        y0 = max(2.0, (h - total_h) / 2.0)
        ascent = fm.ascent()
        t_now = self._playback_time

        # Smooth line-level gradient progress across all wrapped rows when source lacks word-level timestamps
        total_line_w = max(1.0, sum(r["width"] for r in rows))
        line_span = max(0.05, self._line_end - self._line_start)
        line_prog = max(0.0, min(1.0, (t_now - self._line_start) / line_span))
        cum_w = 0.0

        for r_idx, row in enumerate(rows):
            row_w = row["width"]
            # Continuous horizontal alignment: 0.0 = Left (x=4), 1.0 = Exact Center ((w - row_w) / 2)
            left_x = 4.0
            center_x = max(4.0, (w - row_w) / 2.0)
            offset_x = left_x + (center_x - left_x) * self._align_progress
            row_top = y0 + r_idx * line_h
            baseline = row_top + ascent + 2.0

            if self._is_intro:
                painter.setPen(self._intro_color)
                for it in row["items"]:
                    painter.drawText(int(round(offset_x + it["x"])), int(round(baseline)), it["text"])
                continue

            if not self._has_word_timestamps:
                # Line-only LRC: silky horizontal QLinearGradient sweep across the entire line
                row_text = "".join(it["text"] for it in row["items"])
                row_start_p = cum_w / total_line_w
                row_end_p = (cum_w + row_w) / total_line_w
                cum_w += row_w

                if not row_text:
                    continue

                if line_prog >= row_end_p:
                    painter.setPen(QColor(0, 0, 0, 175))
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 2)):
                        painter.drawText(int(round(offset_x)) + dx, int(round(baseline)) + dy, row_text)
                    painter.setPen(self._lit_color)
                    painter.drawText(int(round(offset_x)), int(round(baseline)), row_text)
                elif line_prog <= row_start_p:
                    painter.setPen(QColor(0, 0, 0, 145))
                    painter.drawText(int(round(offset_x)) + 1, int(round(baseline)) + 1, row_text)
                    painter.setPen(self._dim_color)
                    painter.drawText(int(round(offset_x)), int(round(baseline)), row_text)
                else:
                    local_frac = max(0.0, min(1.0, (line_prog - row_start_p) / max(1e-5, row_end_p - row_start_p)))
                    feather = min(28.0, max(12.0, row_w * 0.09))
                    grad_x0 = offset_x
                    grad_x1 = offset_x + max(1.0, row_w)
                    edge_x = grad_x0 + row_w * local_frac

                    # Crisp subtle outline across entire row for guaranteed contrast over bright backgrounds
                    painter.setPen(QColor(0, 0, 0, 165))
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        painter.drawText(int(round(offset_x)) + dx, int(round(baseline)) + dy, row_text)

                    grad = QLinearGradient(grad_x0, 0.0, grad_x1, 0.0)
                    stop_lit = max(0.0, min(1.0, (edge_x - feather - grad_x0) / max(1.0, row_w)))
                    stop_dim = max(stop_lit + 0.001, min(1.0, (edge_x + feather - grad_x0) / max(1.0, row_w)))
                    grad.setColorAt(0.0, self._lit_color)
                    grad.setColorAt(stop_lit, self._lit_color)
                    grad.setColorAt(min(1.0, stop_dim), self._dim_color)
                    grad.setColorAt(1.0, self._dim_color)
                    painter.setPen(QPen(QBrush(grad), 0))
                    painter.drawText(int(round(offset_x)), int(round(baseline)), row_text)
                continue

            # True word-level Enhanced LRC timestamps -> exact word-by-word highlight!
            for it in row["items"]:
                tx = offset_x + it["x"]
                tw = it["w"]
                txt = it["text"]
                if not txt:
                    continue

                if t_now >= it["end"]:
                    painter.setPen(QColor(0, 0, 0, 175))
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        painter.drawText(int(round(tx)) + dx, int(round(baseline)) + dy, txt)
                    painter.setPen(self._lit_color)
                    painter.drawText(int(round(tx)), int(round(baseline)), txt)
                elif t_now <= it["start"]:
                    painter.setPen(QColor(0, 0, 0, 140))
                    painter.drawText(int(round(tx)) + 1, int(round(baseline)) + 1, txt)
                    painter.setPen(self._dim_color)
                    painter.drawText(int(round(tx)), int(round(baseline)), txt)
                else:
                    span = max(0.015, it["end"] - it["start"])
                    frac = max(0.0, min(1.0, (t_now - it["start"]) / span))
                    split_x = tx + tw * frac

                    painter.setPen(QColor(0, 0, 0, 155))
                    for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        painter.drawText(int(round(tx)) + dx, int(round(baseline)) + dy, txt)
                    painter.setPen(self._dim_color)
                    painter.drawText(int(round(tx)), int(round(baseline)), txt)

                    painter.save()
                    painter.setClipRect(QRectF(tx - 1.0, row_top - 4.0, max(0.0, split_x - tx + 1.0), line_h + 8.0))
                    painter.setPen(self._lit_color)
                    painter.drawText(int(round(tx)), int(round(baseline)), txt)
                    painter.restore()

        painter.end()


class SplitTransitionStage(QWidget):
    """
    Smooth 60-FPS animated stage holding lyrics_widget (left/center) and video_display (right).
    When toggling Video OFF in Karaoke Mode:
      - Video rapidly glides LEFT while fading smoothly to 0% opacity and disappearing.
      - Lyrics smoothly glide RIGHT and continuously align to stop cleanly at exact CENTER!
    When toggling Video ON:
      - Smooth reverse transition back to Split (Lyrics Left | Video Right).
    """

    def __init__(self, lyrics_widget: QWidget, video_display: QWidget, parent=None):
        super().__init__(parent)
        self.lyrics_widget = lyrics_widget
        self.video_display = video_display
        self.lyrics_widget.setParent(self)
        self.video_display.setParent(self)
        self.setMouseTracking(True)

        self._video_shown = True
        self._animating = False
        self._anim_target_show = True
        self._anim_step = 0
        self._anim_total_steps = 22  # ~352ms at 16ms/frame (~60 FPS)
        self._on_progress_cb = None
        self._on_finish_cb = None

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick_animation)

    def set_callbacks(self, on_progress=None, on_finish=None):
        self._on_progress_cb = on_progress
        self._on_finish_cb = on_finish

    def _split_rects(self):
        w = max(1, self.width())
        h = max(1, self.height())
        gap = 16
        left_w = max(180, int((w - gap) * 12 / 21))
        right_x = left_w + gap
        right_w = max(140, w - right_x)
        return QRect(0, 0, left_w, h), QRect(right_x, 0, right_w, h), QRect(0, 0, w, h)

    def set_video_visible(self, show: bool, animate: bool = False):
        self._anim_timer.stop()
        self._animating = False
        show = bool(show)

        if not animate or self.width() < 80:
            self._video_shown = show
            left_r, right_r, full_r = self._split_rects()
            if show:
                self.lyrics_widget.setGeometry(left_r)
                self.video_display.setGeometry(right_r)
                self.video_display.set_render_opacity(1.0)
                self.video_display.setVisible(True)
                if self._on_progress_cb:
                    self._on_progress_cb(0.0)  # 0.0 = left aligned
            else:
                self.video_display.setVisible(False)
                self.video_display.set_render_opacity(1.0)
                self.lyrics_widget.setGeometry(full_r)
                if self._on_progress_cb:
                    self._on_progress_cb(1.0)  # 1.0 = centered
            if self._on_finish_cb:
                self._on_finish_cb(show)
            return

        # Start smooth 60 FPS directional animation!
        self._anim_target_show = show
        self._anim_step = 0
        self._animating = True
        self.video_display.setVisible(True)
        # Keep lyrics on top so fading video glides cleanly behind without covering lyrics
        self.lyrics_widget.raise_()
        self._tick_animation()
        self._anim_timer.start()

    def _tick_animation(self):
        self._anim_step += 1
        raw_t = min(1.0, self._anim_step / float(self._anim_total_steps))
        # Smooth OutCubic deceleration curve
        ease = 1.0 - (1.0 - raw_t) ** 3

        left_r, right_r, full_r = self._split_rects()
        w = max(1, self.width())
        h = max(1, self.height())

        if not self._anim_target_show:
            # --- TURNING VIDEO OFF ---
            # 1. Video glides RAPIDLY LEFT and fades smoothly to 0
            fast_t = min(1.0, raw_t * 1.45)
            fast_ease = 1.0 - (1.0 - fast_t) ** 3
            vx = int(round(right_r.x() - fast_ease * (w * 0.34)))
            v_alpha = max(0.0, 1.0 - raw_t * 1.50)
            self.video_display.setGeometry(vx, 0, right_r.width(), h)
            self.video_display.set_render_opacity(v_alpha)

            # 2. Lyrics glide RIGHT and settle smoothly at exact CENTER!
            # Phase A (0..0.72): slide lyrics block rightward while aligning Left -> Center
            # Phase B (0.72..1.0): expand width symmetrically around exact w/2 (zero text jump!)
            center_start_x = (w - left_r.width()) / 2.0
            if raw_t < 0.72:
                slide_p = 1.0 - (1.0 - (raw_t / 0.72)) ** 3
                lx = int(round(slide_p * center_start_x))
                lw = left_r.width()
                self.lyrics_widget.setGeometry(lx, 0, lw, h)
                if self._on_progress_cb:
                    self._on_progress_cb(slide_p)
            else:
                settle_p = (raw_t - 0.72) / 0.28
                settle_ease = 1.0 - (1.0 - settle_p) ** 3
                lx = int(round(center_start_x * (1.0 - settle_ease)))
                lw = int(round(left_r.width() + (w - left_r.width()) * settle_ease))
                self.lyrics_widget.setGeometry(lx, 0, lw, h)
                if self._on_progress_cb:
                    self._on_progress_cb(1.0)
        else:
            # --- TURNING VIDEO ON ---
            # 1. Lyrics glide smoothly LEFT from center to left split
            lw = int(round(w + (left_r.width() - w) * ease))
            lx = int(round(((w - lw) / 2.0) * (1.0 - ease)))
            self.lyrics_widget.setGeometry(lx, 0, lw, h)
            if self._on_progress_cb:
                self._on_progress_cb(1.0 - ease)

            # 2. Video glides in smoothly from left-inward and fades in (0 -> 1)
            vx = int(round(right_r.x() - (1.0 - ease) * (w * 0.16)))
            self.video_display.setGeometry(vx, 0, right_r.width(), h)
            self.video_display.set_render_opacity(min(1.0, ease * 1.15))

        if raw_t >= 1.0:
            self._anim_timer.stop()
            self._animating = False
            self._video_shown = self._anim_target_show
            if self._video_shown:
                self.lyrics_widget.setGeometry(left_r)
                self.video_display.setGeometry(right_r)
                self.video_display.set_render_opacity(1.0)
                self.video_display.setVisible(True)
                if self._on_progress_cb:
                    self._on_progress_cb(0.0)
            else:
                self.video_display.setVisible(False)
                self.video_display.set_render_opacity(1.0)
                self.lyrics_widget.setGeometry(full_r)
                if self._on_progress_cb:
                    self._on_progress_cb(1.0)
            if self._on_finish_cb:
                self._on_finish_cb(self._video_shown)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._animating:
            left_r, right_r, full_r = self._split_rects()
            if self._video_shown:
                self.lyrics_widget.setGeometry(left_r)
                self.video_display.setGeometry(right_r)
            else:
                self.lyrics_widget.setGeometry(full_r)


class SongTitleOverlay(QWidget):
    """
    Floating animated song title label ('Tên bài — Ca sĩ'):
    - Smoothly glides between Under-Video and Top-Center.
    - Auto-scrolls horizontally (marquee) whenever cleaned title exceeds available width,
      and pauses marquee timer cleanly when text fits to save CPU.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._text = "Đang chờ phát nhạc..."
        self._accent_hex = "#38bdf8"
        self._font_px = 12
        self._icon_pix = IconFactory.create_pixmap("music", "#ffffff", 12)
        self._animating = False
        self._start_rect = QRect()
        self._target_rect = QRect()
        self._anim_step = 0
        self._anim_total_steps = 20

        # Marquee auto-scroll state (runs at ~30fps ONLY when title overflows!)
        self._marquee_offset = 0.0
        self._marquee_pause_ticks = 45  # ~1.5s initial pause before scrolling
        self._marquee_gap = 46.0
        self._marquee_timer = QTimer(self)
        self._marquee_timer.setInterval(33)
        self._marquee_timer.timeout.connect(self._tick_marquee)

        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick_anim)

    def _make_title_font(self) -> QFont:
        font = QFont()
        font.setFamilies([
            "Segoe UI", "Yu Gothic UI", "Meiryo UI",
            "Malgun Gothic", "Microsoft YaHei UI", "Leelawadee UI"
        ])
        font.setPixelSize(self._font_px)
        font.setBold(True)
        return font

    def _update_marquee_state(self) -> None:
        if not self._text or self.width() <= 24 or not self.isVisible():
            self._marquee_timer.stop()
            self._marquee_offset = 0.0
            return
        fm = QFontMetrics(self._make_title_font())
        icon_w = self._icon_pix.width() if not self._icon_pix.isNull() else 0
        avail_w = max(20, self.width() - icon_w - 16)
        text_w = fm.horizontalAdvance(self._text)
        if text_w > avail_w + 4:
            if not self._marquee_timer.isActive():
                self._marquee_timer.start()
        else:
            self._marquee_timer.stop()
            self._marquee_offset = 0.0

    def _tick_marquee(self) -> None:
        if not self.isVisible() or not self._text:
            self._marquee_timer.stop()
            return
        if self._marquee_pause_ticks > 0:
            self._marquee_pause_ticks -= 1
            return
        fm = QFontMetrics(self._make_title_font())
        icon_w = self._icon_pix.width() if not self._icon_pix.isNull() else 0
        avail_w = max(20, self.width() - icon_w - 16)
        text_w = float(fm.horizontalAdvance(self._text))
        if text_w <= avail_w + 4:
            self._marquee_offset = 0.0
            self._marquee_timer.stop()
            self.update()
            return
        loop_w = text_w + self._marquee_gap
        self._marquee_offset += 1.25  # ~38 px/sec smooth scroll
        if self._marquee_offset >= loop_w:
            self._marquee_offset = 0.0
            self._marquee_pause_ticks = 45
        self.update()

    def text(self) -> str:
        return self._text

    def setText(self, text: str):
        text = text or ""
        if text != self._text:
            self._text = text
            self._marquee_offset = 0.0
            self._marquee_pause_ticks = 45
            self._update_marquee_state()
            self.update()

    def set_theme(self, accent_hex: str = "#38bdf8", font_px: int = 12):
        changed = (accent_hex != self._accent_hex) or (font_px != self._font_px)
        self._accent_hex = accent_hex or "#38bdf8"
        self._font_px = max(10, int(font_px))
        if changed:
            self._icon_pix = IconFactory.create_pixmap("music", self._accent_hex, max(11, self._font_px))
            self._update_marquee_state()
            self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_marquee_state()

    def showEvent(self, event):
        super().showEvent(event)
        self._update_marquee_state()

    def hideEvent(self, event):
        self._marquee_timer.stop()
        super().hideEvent(event)

    def move_to_rect(self, target: QRect, animate: bool = False):
        if target.width() <= 4 or target.height() <= 4:
            return
        self._target_rect = QRect(target)
        if not animate or self.geometry().width() <= 4 or self.geometry() == target:
            self._anim_timer.stop()
            self._animating = False
            self.setGeometry(target)
            self._update_marquee_state()
            self.update()
            return

        self._start_rect = QRect(self.geometry())
        self._anim_step = 0
        self._animating = True
        self._tick_anim()
        self._anim_timer.start()

    def _tick_anim(self):
        self._anim_step += 1
        raw_t = min(1.0, self._anim_step / float(self._anim_total_steps))
        ease = 1.0 - (1.0 - raw_t) ** 3

        s = self._start_rect
        t = self._target_rect
        nx = int(round(s.x() + (t.x() - s.x()) * ease))
        ny = int(round(s.y() + (t.y() - s.y()) * ease))
        nw = int(round(s.width() + (t.width() - s.width()) * ease))
        nh = int(round(s.height() + (t.height() - s.height()) * ease))
        self.setGeometry(nx, ny, nw, nh)
        self.update()

        if raw_t >= 1.0:
            self._anim_timer.stop()
            self._animating = False
            self.setGeometry(self._target_rect)
            self._update_marquee_state()
            self.update()

    def paintEvent(self, event):
        if not self._text:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        font = self._make_title_font()
        painter.setFont(font)
        fm = QFontMetrics(font)

        w = self.width()
        h = self.height()
        icon_w = self._icon_pix.width() if not self._icon_pix.isNull() else 0
        icon_h = self._icon_pix.height() if not self._icon_pix.isNull() else 0
        gap = 6 if icon_w > 0 else 0

        avail_w = max(24, w - icon_w - gap - 10)
        text_w = fm.horizontalAdvance(self._text)
        baseline = (h + fm.ascent() - fm.descent()) / 2.0
        by = int(round(baseline))

        if text_w <= avail_w + 4:
            total_w = icon_w + gap + text_w
            start_x = max(4.0, (w - total_w) / 2.0)
            if icon_w > 0:
                painter.drawPixmap(int(round(start_x)), int(round((h - icon_h) / 2.0)), self._icon_pix)
            tx = int(round(start_x + icon_w + gap))
            painter.setPen(QColor(0, 0, 0, 165))
            painter.drawText(tx + 1, by + 1, self._text)
            painter.setPen(QColor(255, 255, 255, 238))
            painter.drawText(tx, by, self._text)
        else:
            # Smooth scrolling marquee inside clipped viewport beside music icon
            start_x = 5.0
            if icon_w > 0:
                painter.drawPixmap(int(round(start_x)), int(round((h - icon_h) / 2.0)), self._icon_pix)
            clip_x = int(round(start_x + icon_w + gap))
            clip_w = max(20, w - clip_x - 5)
            painter.save()
            painter.setClipRect(QRect(clip_x, 0, clip_w, h))
            loop_w = text_w + self._marquee_gap
            x1 = int(round(clip_x - self._marquee_offset))
            x2 = int(round(x1 + loop_w))
            painter.setPen(QColor(0, 0, 0, 165))
            painter.drawText(x1 + 1, by + 1, self._text)
            painter.drawText(x2 + 1, by + 1, self._text)
            painter.setPen(QColor(255, 255, 255, 238))
            painter.drawText(x1, by, self._text)
            painter.drawText(x2, by, self._text)
            painter.restore()

        painter.end()
