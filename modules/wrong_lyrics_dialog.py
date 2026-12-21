from typing import Any, Dict, List, Optional
import requests

from modules.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QPushButton, QTextEdit, Qt, Signal, QThread
)
from modules.icon_factory import IconFactory
from modules.i18n import tr
from modules.lyrics_provider import build_candidate_preview

_RETIRED_EXTRA_WORKERS: List[QThread] = []


def _fmt_dur(sec: float) -> str:
    s = int(round(float(sec or 0.0)))
    if s <= 0:
        return "--:--"
    return f"{s // 60}:{s % 60:02d}"


class _ExtraCandidatesWorker(QThread):
    """Fetches up to 5 extra ranked candidates asynchronously so playback never freezes."""
    ready = Signal(list)

    def __init__(self, provider, query: str, target_dur: float = 0.0, existing_sigs=None):
        super().__init__()
        self._provider = provider
        self._query = (query or "").strip()
        self._target_dur = float(target_dur or 0.0)
        self._existing_sigs = set(existing_sigs or ())
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        if self._cancelled or not self._provider or not self._query:
            self.ready.emit([])
            return
        out: List[Dict[str, Any]] = []
        try:
            raw_list = self._provider.search_custom(self._query) or []
            for item in raw_list:
                if self._cancelled or len(out) >= 5:
                    break
                title = str(item.get("trackName") or "").strip()
                artist = str(item.get("artistName") or "").strip()
                src = str(item.get("source") or "Online")
                sd = float(item.get("duration") or 0.0)
                sig = f"{src}|{title.lower()}|{artist.lower()}|{int(round(sd / 3.0))}"
                if sig in self._existing_sigs:
                    continue

                lines = []
                raw_lrc = ""
                has_real = False
                synced_val = item.get("syncedLyrics")
                plain_val = item.get("plainLyrics")

                if isinstance(synced_val, str) and synced_val.startswith("http"):
                    try:
                        r = requests.get(synced_val, headers=self._provider.headers, timeout=4)
                        if r.status_code == 200 and r.content:
                            raw_lrc = r.content.decode("utf-8", errors="replace").lstrip("\ufeff")
                            lines = self._provider.parse_lrc(raw_lrc, duration=self._target_dur or sd or 210.0)
                            has_real = bool(lines)
                    except Exception:
                        continue
                elif isinstance(synced_val, str) and synced_val.strip():
                    raw_lrc = synced_val
                    lines = self._provider.parse_lrc(synced_val, duration=self._target_dur or sd or 210.0)
                    has_real = bool(lines)
                elif isinstance(plain_val, str) and plain_val.strip():
                    raw_lrc = plain_val
                    lines = self._provider.parse_lrc(plain_val, duration=self._target_dur or sd or 210.0)
                    has_real = False

                if not lines:
                    continue
                self._existing_sigs.add(sig)
                dur_diff = round(sd - self._target_dur, 1) if (self._target_dur > 30.0 and sd > 30.0) else None
                out.append({
                    "title": title,
                    "artist": artist,
                    "source": src,
                    "source_duration": round(sd, 1) if sd > 0 else 0.0,
                    "dur_diff": dur_diff,
                    "confidence": 0.0,
                    "synced": True,
                    "has_real_timestamps": has_real,
                    "preview": build_candidate_preview(lines, max_lines=4),
                    "lines": lines,
                    "raw_lrc": raw_lrc,
                })
        except Exception as e:
            print(f"[WrongLyricsWorker Error] {e}")
        if not self._cancelled:
            self.ready.emit(out)


class WrongLyricsDialog(QDialog):
    """
    Compact 'Wrong Lyrics?' candidate picker displaying up to 5 ranked matches
    (source, title, artist, duration delta, and multi-line lyric preview).
    Selecting a candidate applies it immediately and pins it in cache.
    """
    candidate_pinned = Signal(dict)

    def __init__(
        self,
        lyrics_provider,
        candidates: List[Dict[str, Any]],
        track_query: str = "",
        target_duration: float = 0.0,
        app_lang: str = "vi",
        accent_hex: str = "#38bdf8",
        parent=None,
    ):
        super().__init__(parent)
        self._provider = lyrics_provider
        self._app_lang = app_lang or "vi"
        self._accent_hex = accent_hex or "#38bdf8"
        self._track_query = (track_query or "").strip()
        self._target_duration = float(target_duration or 0.0)
        self._candidates: List[Dict[str, Any]] = list((candidates or [])[:5])
        self._worker: Optional[_ExtraCandidatesWorker] = None

        self.setWindowTitle(tr(self._app_lang, "wrong_lyrics_title"))
        self.resize(560, 460)
        self._setup_ui()
        self._populate_list()

        # If fewer than 2 candidates were pre-populated, fetch top candidates in background automatically
        if len(self._candidates) < 2 and self._track_query and self._provider is not None:
            self._fetch_more_candidates()

    def _setup_ui(self):
        accent = self._accent_hex
        self.setStyleSheet(f"""
            QDialog {{
                background-color: #0f172a;
                color: #f8fafc;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            QLabel {{ color: #e2e8f0; background: transparent; }}
            QListWidget {{
                background-color: rgba(15, 23, 42, 0.90);
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
                padding: 4px;
                color: #f8fafc;
                font-size: 12px;
            }}
            QListWidget::item {{
                padding: 8px 10px;
                border-radius: 6px;
                margin: 2px 0;
            }}
            QListWidget::item:selected {{
                background-color: rgba(56, 189, 248, 0.25);
                border: 1px solid {accent};
                color: #ffffff;
            }}
            QTextEdit {{
                background-color: rgba(2, 6, 23, 0.85);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px;
                color: #cbd5e1;
                padding: 8px;
                font-size: 12px;
            }}
            QPushButton#PrimaryBtn {{
                background-color: {accent};
                color: #09090b;
                border: none;
                border-radius: 6px;
                padding: 7px 14px;
                font-weight: bold;
                font-size: 12px;
            }}
            QPushButton#PrimaryBtn:disabled {{
                background-color: rgba(148, 163, 184, 0.3);
                color: rgba(255, 255, 255, 0.45);
            }}
            QPushButton#SecondaryBtn {{
                background-color: rgba(255, 255, 255, 0.10);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 6px;
                padding: 7px 12px;
                font-size: 12px;
            }}
            QPushButton#SecondaryBtn:hover {{
                background-color: rgba(255, 255, 255, 0.20);
            }}
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self.lbl_sub = QLabel(tr(self._app_lang, "wrong_lyrics_sub"))
        self.lbl_sub.setWordWrap(True)
        layout.addWidget(self.lbl_sub)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self._on_row_changed)
        self.list_widget.itemDoubleClicked.connect(lambda _it: self._apply_selected())
        layout.addWidget(self.list_widget, stretch=3)

        self.preview_box = QTextEdit()
        self.preview_box.setReadOnly(True)
        self.preview_box.setMaximumHeight(115)
        self.preview_box.setPlaceholderText(tr(self._app_lang, "search_preview_ph"))
        layout.addWidget(self.preview_box, stretch=1)

        btn_row = QHBoxLayout()
        self.btn_more = QPushButton(tr(self._app_lang, "wrong_lyrics_more"))
        self.btn_more.setObjectName("SecondaryBtn")
        self.btn_more.setIcon(IconFactory.create_icon("search", "#f8fafc", 13))
        self.btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_more.clicked.connect(self._fetch_more_candidates)
        btn_row.addWidget(self.btn_more)

        btn_row.addStretch()

        self.btn_apply = QPushButton(tr(self._app_lang, "wrong_lyrics_apply"))
        self.btn_apply.setObjectName("PrimaryBtn")
        self.btn_apply.setIcon(IconFactory.create_icon("save", "#09090b", 13))
        self.btn_apply.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_apply.setEnabled(False)
        self.btn_apply.clicked.connect(self._apply_selected)
        btn_row.addWidget(self.btn_apply)

        self.btn_close = QPushButton(tr(self._app_lang, "btn_close"))
        self.btn_close.setObjectName("SecondaryBtn")
        self.btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_close.clicked.connect(self.close)
        btn_row.addWidget(self.btn_close)

        layout.addLayout(btn_row)

    def _populate_list(self):
        self.list_widget.clear()
        if not self._candidates:
            self.preview_box.setPlainText(tr(self._app_lang, "wrong_lyrics_empty"))
            self.btn_apply.setEnabled(False)
            return

        for idx, cand in enumerate(self._candidates[:5]):
            src = str(cand.get("source") or "Online")
            sync_tag = "LRC" if cand.get("has_real_timestamps") else "Plain"
            title = str(cand.get("title") or "Unknown")
            artist = str(cand.get("artist") or "-")
            dur_str = _fmt_dur(cand.get("source_duration") or 0.0)
            dd = cand.get("dur_diff")
            diff_str = f" ({dd:+.1f}s)" if dd is not None else ""
            conf = float(cand.get("confidence") or 0.0)
            conf_str = f" | {int(round(conf * 100))}%" if conf > 0 else ""
            first_line = (cand.get("preview") or "").splitlines()[0] if cand.get("preview") else ""
            row_txt = f"[{src} · {sync_tag}] {title} — {artist}  [{dur_str}{diff_str}{conf_str}]"
            if first_line:
                row_txt += f"\n   \"{first_line[:68]}\""
            item = QListWidgetItem(row_txt)
            item.setData(Qt.ItemDataRole.UserRole, idx)
            self.list_widget.addItem(item)

        self.list_widget.setCurrentRow(0)
        self.btn_apply.setEnabled(True)

    def _on_row_changed(self, row: int):
        if 0 <= row < len(self._candidates):
            cand = self._candidates[row]
            prev = cand.get("preview") or build_candidate_preview(cand.get("lines") or [], max_lines=5)
            self.preview_box.setPlainText(prev)
            self.btn_apply.setEnabled(True)
        else:
            self.btn_apply.setEnabled(False)

    def _fetch_more_candidates(self):
        if not self._provider or not self._track_query:
            return
        if self._worker and self._worker.isRunning():
            return
        self.btn_more.setEnabled(False)
        self.preview_box.setPlainText(tr(self._app_lang, "wrong_lyrics_loading"))
        sigs = {
            f"{c.get('source')}|{str(c.get('title') or '').lower()}|{str(c.get('artist') or '').lower()}|{int(round(float(c.get('source_duration') or 0) / 3.0))}"
            for c in self._candidates
        }
        w = _ExtraCandidatesWorker(self._provider, self._track_query, self._target_duration, existing_sigs=sigs)
        w.ready.connect(self._on_extra_ready)
        self._worker = w
        w.start()

    def _on_extra_ready(self, extra: list):
        self.btn_more.setEnabled(True)
        if extra:
            for c in extra:
                if len(self._candidates) >= 5:
                    break
                self._candidates.append(c)
            self._populate_list()
        elif not self._candidates:
            self.preview_box.setPlainText(tr(self._app_lang, "wrong_lyrics_empty"))

    def _apply_selected(self):
        row = self.list_widget.currentRow()
        if not (0 <= row < len(self._candidates)):
            return
        chosen = dict(self._candidates[row])
        chosen["pinned"] = True
        src = str(chosen.get("source") or "Online")
        if "Manual" not in src and "Pinned" not in src:
            chosen["source"] = f"{src} (Pinned)"
        self.candidate_pinned.emit(chosen)
        self.accept()

    def _retire_worker(self):
        if self._worker is not None:
            w = self._worker
            self._worker = None
            w.cancel()
            try:
                w.ready.disconnect()
            except Exception:
                pass
            if w.isRunning():
                _RETIRED_EXTRA_WORKERS.append(w)
                w.finished.connect(lambda wk=w: _RETIRED_EXTRA_WORKERS.remove(wk) if wk in _RETIRED_EXTRA_WORKERS else None)

    def accept(self):
        self._retire_worker()
        super().accept()

    def reject(self):
        self._retire_worker()
        super().reject()

    def closeEvent(self, event):
        self._retire_worker()
        super().closeEvent(event)

