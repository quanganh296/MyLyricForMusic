import webbrowser
from modules.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLineEdit, QPushButton,
    QListWidget, QListWidgetItem, QMessageBox, Qt, Signal, QTimer,
    QWidget, QLabel, QFrame, QApplication, QPainter, QPixmap, QColor
)
from modules.icon_factory import IconFactory
from modules.i18n import tr
from modules.playlist_manager import (
    PlaylistImportWorker,
    extract_youtube_playlist_id,
)


class PlaylistDialog(QDialog):
    """
    Non-modal YouTube Playlist Manager & Built-in Player Dialog.
    Matches the overlay's live blurred video/album backdrop and allows importing
    multiple YouTube playlists by URL, managing tracks, and playing directly inside LyricNow!
    """
    play_requested = Signal(dict, int)       # playlist_dict, track_index
    playlist_updated = Signal(object)        # playlist_dict_or_none (updates playlist name pill on overlay)
    prev_track_requested = Signal()
    next_track_requested = Signal()
    stop_playlist_requested = Signal()
    shuffle_toggled = Signal(bool)
    repeat_changed = Signal(str)             # "all" | "one" | "off"

    def __init__(self, playlist_store, parent=None):
        super().__init__(parent)
        self.store = playlist_store
        self.app_lang = parent.settings.get("app_lang", "vi") if (parent and hasattr(parent, "settings")) else "vi"
        self.setWindowTitle(tr(self.app_lang, "pl_win_title"))
        self.resize(800, 560)
        self.setMinimumSize(640, 460)

        # Live blurred video/album backdrop synced with LyricOverlayWindow
        self._bg_pixmap = QPixmap()
        self._cached_bg = QPixmap()
        self._cached_bg_size = None
        self._accent_hex = "#38bdf8"
        self._backdrop_connected = False

        if parent is not None:
            op = float(parent.settings.get("bg_opacity", 0.75)) if hasattr(parent, "settings") else 0.75
            self.setWindowOpacity(max(0.15, op))
            container = getattr(parent, "container", None)
            if container is not None and hasattr(container, "bg_pixmap") and not container.bg_pixmap.isNull():
                self._bg_pixmap = QPixmap(container.bg_pixmap)
            pal = getattr(parent, "adaptive_palette", None)
            if isinstance(pal, dict) and pal.get("accent_hex"):
                self._accent_hex = pal["accent_hex"]
            if hasattr(parent, "backdrop_updated"):
                try:
                    parent.backdrop_updated.connect(self.update_backdrop)
                    self._backdrop_connected = True
                except Exception:
                    pass

        self._import_req_id = 0
        self._import_worker = None
        self._old_workers = []

        self._selected_pl_id = None
        self._active_pl_id = None
        self._active_track_idx = -1
        self._is_playlist_active = False
        self._shuffle_on = False
        self._repeat_mode = "all"

        self.setup_ui()
        self._apply_adaptive_stylesheet()
        self._reload_playlist_list()

    def _retire_worker(self, w):
        if w is None:
            return
        w.cancel()
        self._old_workers.append(w)
        if w.isRunning():
            w.finished.connect(lambda ww=w: QTimer.singleShot(600, lambda www=ww: self._cleanup_old_worker(www)))
        else:
            QTimer.singleShot(600, lambda ww=w: self._cleanup_old_worker(ww))

    def _cleanup_old_worker(self, w):
        if w in self._old_workers:
            if w.isRunning():
                QTimer.singleShot(600, lambda ww=w: self._cleanup_old_worker(ww))
                return
            self._old_workers.remove(w)

    def _disconnect_backdrop(self):
        if self._backdrop_connected and self.parent() is not None and hasattr(self.parent(), "backdrop_updated"):
            try:
                self.parent().backdrop_updated.disconnect(self.update_backdrop)
            except Exception:
                pass
        self._backdrop_connected = False

    def closeEvent(self, event):
        self._disconnect_backdrop()
        if self._import_worker is not None:
            w = self._import_worker
            self._import_worker = None
            w.cancel()
            if w.isRunning():
                w.wait(250)
            self._retire_worker(w)
        super().closeEvent(event)

    def update_backdrop(self, pixmap, palette: dict = None):
        self._bg_pixmap = QPixmap(pixmap) if (pixmap is not None and not pixmap.isNull()) else QPixmap()
        self._cached_bg = QPixmap()
        self._cached_bg_size = None
        new_accent = (palette or {}).get("accent_hex") if isinstance(palette, dict) else None
        if new_accent and new_accent != self._accent_hex:
            self._accent_hex = new_accent
            self._apply_adaptive_stylesheet()
        self.update()

    def _ensure_cached_bg(self, w: int, h: int):
        if self._cached_bg_size == (w, h) and not self._cached_bg.isNull():
            return
        if self._bg_pixmap.isNull() or w <= 0 or h <= 0:
            self._cached_bg = QPixmap()
            return
        out = QPixmap(w, h)
        out.fill(QColor(15, 23, 42))
        p = QPainter(out)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        scaled = self._bg_pixmap.scaled(
            w, h,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation
        )
        sx = (scaled.width() - w) // 2
        sy = (scaled.height() - h) // 2
        p.drawPixmap(0, 0, scaled, sx, sy, w, h)
        p.fillRect(0, 0, w, h, QColor(9, 12, 20, 148))
        p.end()
        self._cached_bg = out
        self._cached_bg_size = (w, h)

    def paintEvent(self, event):
        p = QPainter(self)
        w, h = self.width(), self.height()
        if not self._bg_pixmap.isNull():
            self._ensure_cached_bg(w, h)
            if not self._cached_bg.isNull():
                p.drawPixmap(0, 0, self._cached_bg)
                p.end()
                return
        p.fillRect(0, 0, w, h, QColor(18, 22, 32))
        p.end()

    def setup_ui(self):
        lang = self.app_lang
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # 1. Import bar
        lbl_hdr = QLabel(tr(lang, "pl_import_lbl"))
        lbl_hdr.setStyleSheet("font-weight: 600; color: #f8fafc; font-size: 13px;")
        lbl_hdr.setWordWrap(True)
        root.addWidget(lbl_hdr)

        import_row = QHBoxLayout()
        import_row.setSpacing(6)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText("https://www.youtube.com/playlist?list=PL...  /  music.youtube.com/playlist?list=...")
        self.url_input.returnPressed.connect(self.import_playlist_from_input)
        import_row.addWidget(self.url_input, stretch=1)

        self.btn_paste = QPushButton(tr(lang, "search_paste_link"))
        self.btn_paste.setIcon(IconFactory.create_icon("paste", "#09090b", 13))
        self.btn_paste.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_paste.clicked.connect(self.paste_and_import)
        import_row.addWidget(self.btn_paste)

        self.btn_import = QPushButton(tr(lang, "pl_add_btn"))
        self.btn_import.setObjectName("PrimaryBtn")
        self.btn_import.setIcon(IconFactory.create_icon("plus", "#09090b", 13))
        self.btn_import.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_import.clicked.connect(self.import_playlist_from_input)
        import_row.addWidget(self.btn_import)
        root.addLayout(import_row)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px; font-style: italic;")
        self.lbl_status.setVisible(False)
        root.addWidget(self.lbl_status)

        # 2. Split body: Left (Saved Playlists) | Right (Tracks in Selected Playlist)
        body = QHBoxLayout()
        body.setSpacing(12)

        # --- Left panel ---
        left_panel = QFrame()
        left_panel.setObjectName("GlassCard")
        left_panel.setFixedWidth(250)
        left_lay = QVBoxLayout(left_panel)
        left_lay.setContentsMargins(10, 10, 10, 10)
        left_lay.setSpacing(8)

        lbl_saved = QLabel(tr(lang, "pl_saved_hdr"))
        lbl_saved.setStyleSheet("font-weight: bold; color: #f8fafc; font-size: 13px;")
        left_lay.addWidget(lbl_saved)

        self.pl_list = QListWidget()
        self.pl_list.currentItemChanged.connect(self._on_playlist_selected)
        self.pl_list.itemDoubleClicked.connect(lambda _it: self._play_selected_or_first())
        left_lay.addWidget(self.pl_list, stretch=1)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(6)
        self.btn_refresh = QPushButton(tr(lang, "pl_refresh_btn"))
        self.btn_refresh.setObjectName("SubBtn")
        self.btn_refresh.setIcon(IconFactory.create_icon("refresh", "#e2e8f0", 12))
        self.btn_refresh.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.refresh_selected_playlist)
        left_btns.addWidget(self.btn_refresh, stretch=1)

        self.btn_delete = QPushButton(tr(lang, "pl_delete_btn"))
        self.btn_delete.setObjectName("DangerBtn")
        self.btn_delete.setIcon(IconFactory.create_icon("trash", "#fecaca", 12))
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete.clicked.connect(self.delete_selected_playlist)
        left_btns.addWidget(self.btn_delete, stretch=1)
        left_lay.addLayout(left_btns)

        body.addWidget(left_panel)

        # --- Right panel ---
        right_panel = QFrame()
        right_panel.setObjectName("GlassCard")
        right_lay = QVBoxLayout(right_panel)
        right_lay.setContentsMargins(12, 10, 12, 10)
        right_lay.setSpacing(8)

        right_hdr = QHBoxLayout()
        self.lbl_pl_title = QLabel(tr(lang, "pl_empty_hint"))
        self.lbl_pl_title.setStyleSheet("font-weight: bold; color: #ffffff; font-size: 14px;")
        self.lbl_pl_title.setWordWrap(True)
        right_hdr.addWidget(self.lbl_pl_title, stretch=1)

        self.btn_open_yt = QPushButton(tr(lang, "pl_open_yt"))
        self.btn_open_yt.setObjectName("SubBtn")
        self.btn_open_yt.setIcon(IconFactory.create_icon("external_link", "#e2e8f0", 12))
        self.btn_open_yt.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_yt.clicked.connect(self.open_current_in_browser)
        right_hdr.addWidget(self.btn_open_yt)
        right_lay.addLayout(right_hdr)

        self.lbl_pl_meta = QLabel("")
        self.lbl_pl_meta.setStyleSheet("color: #cbd5e1; font-size: 11px;")
        right_lay.addWidget(self.lbl_pl_meta)

        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText(tr(lang, "pl_filter_ph"))
        self.filter_input.textChanged.connect(self._render_tracks)
        right_lay.addWidget(self.filter_input)

        self.track_list = QListWidget()
        self.track_list.itemDoubleClicked.connect(self._on_track_double_clicked)
        right_lay.addWidget(self.track_list, stretch=1)

        # Playback bar for active playlist
        ctrl_row = QHBoxLayout()
        ctrl_row.setSpacing(6)

        self.btn_play_track = QPushButton(tr(lang, "pl_play_btn"))
        self.btn_play_track.setObjectName("PrimaryBtn")
        self.btn_play_track.setIcon(IconFactory.create_icon("play", "#09090b", 12))
        self.btn_play_track.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_play_track.clicked.connect(self._play_selected_or_first)
        ctrl_row.addWidget(self.btn_play_track)

        self.btn_prev_pl = QPushButton()
        self.btn_prev_pl.setObjectName("SubBtn")
        self.btn_prev_pl.setFixedWidth(36)
        self.btn_prev_pl.setToolTip(tr(lang, "pl_prev_tip"))
        self.btn_prev_pl.setIcon(IconFactory.create_icon("prev", "#ffffff", 12))
        self.btn_prev_pl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_prev_pl.clicked.connect(self.prev_track_requested.emit)
        ctrl_row.addWidget(self.btn_prev_pl)

        self.btn_next_pl = QPushButton()
        self.btn_next_pl.setObjectName("SubBtn")
        self.btn_next_pl.setFixedWidth(36)
        self.btn_next_pl.setToolTip(tr(lang, "pl_next_tip"))
        self.btn_next_pl.setIcon(IconFactory.create_icon("next", "#ffffff", 12))
        self.btn_next_pl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_next_pl.clicked.connect(self.next_track_requested.emit)
        ctrl_row.addWidget(self.btn_next_pl)

        self.btn_shuffle = QPushButton(tr(lang, "pl_shuffle"))
        self.btn_shuffle.setObjectName("SubBtn")
        self.btn_shuffle.setCheckable(True)
        self.btn_shuffle.setIcon(IconFactory.create_icon("shuffle", "#e2e8f0", 12))
        self.btn_shuffle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_shuffle.clicked.connect(self._on_shuffle_clicked)
        ctrl_row.addWidget(self.btn_shuffle)

        self.btn_repeat = QPushButton(tr(lang, "pl_repeat_all"))
        self.btn_repeat.setObjectName("SubBtn")
        self.btn_repeat.setIcon(IconFactory.create_icon("repeat", "#38bdf8", 12))
        self.btn_repeat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_repeat.clicked.connect(self._on_repeat_clicked)
        ctrl_row.addWidget(self.btn_repeat)

        ctrl_row.addStretch(1)

        self.btn_stop_pl = QPushButton(tr(lang, "pl_stop_btn"))
        self.btn_stop_pl.setObjectName("DangerBtn")
        self.btn_stop_pl.setIcon(IconFactory.create_icon("stop", "#fecaca", 12))
        self.btn_stop_pl.setToolTip(tr(lang, "pl_stop_tip"))
        self.btn_stop_pl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_stop_pl.setVisible(False)
        self.btn_stop_pl.clicked.connect(self.stop_playlist_requested.emit)
        ctrl_row.addWidget(self.btn_stop_pl)

        right_lay.addLayout(ctrl_row)
        body.addWidget(right_panel, stretch=1)
        root.addLayout(body, stretch=1)

        # Bottom Close button
        bottom_row = QHBoxLayout()
        self.lbl_mode_badge = QLabel(tr(lang, "pl_mode_idle"))
        self.lbl_mode_badge.setStyleSheet("color: #94a3b8; font-size: 11px;")
        bottom_row.addWidget(self.lbl_mode_badge, stretch=1)

        btn_close = QPushButton(tr(lang, "btn_close"))
        btn_close.setObjectName("SubBtn")
        btn_close.setIcon(IconFactory.create_icon("close", "#ffffff", 12))
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.close)
        bottom_row.addWidget(btn_close)
        root.addLayout(bottom_row)

        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)
            btn.setDefault(False)

    def _apply_adaptive_stylesheet(self):
        acc = self._accent_hex or "#38bdf8"
        self.setStyleSheet(f"""
            QDialog {{
                background-color: transparent;
                color: #f8fafc;
            }}
            #GlassCard {{
                background-color: rgba(15, 23, 42, 0.56);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 10px;
            }}
            QLabel {{
                color: #e2e8f0;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            QLineEdit {{
                background-color: rgba(10, 14, 24, 0.72);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 6px;
                padding: 7px 11px;
                font-size: 13px;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            QLineEdit:focus {{
                border: 1px solid {acc};
            }}
            QPushButton {{
                background-color: {acc};
                color: #09090b;
                font-weight: bold;
                border: none;
                border-radius: 6px;
                padding: 7px 13px;
                font-size: 12px;
            }}
            QPushButton:hover {{
                background-color: #7dd3fc;
            }}
            QPushButton:disabled {{
                background-color: rgba(148, 163, 184, 0.35);
                color: rgba(248, 250, 252, 0.55);
            }}
            QPushButton#SubBtn {{
                background-color: rgba(255, 255, 255, 0.11);
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.14);
                font-weight: 600;
            }}
            QPushButton#SubBtn:hover {{
                background-color: rgba(255, 255, 255, 0.20);
            }}
            QPushButton#SubBtn:checked {{
                background-color: rgba(56, 189, 248, 0.28);
                border: 1px solid {acc};
                color: #ffffff;
            }}
            QPushButton#DangerBtn {{
                background-color: rgba(239, 68, 68, 0.24);
                color: #fecaca;
                border: 1px solid rgba(248, 113, 113, 0.40);
                font-weight: 600;
            }}
            QPushButton#DangerBtn:hover {{
                background-color: rgba(239, 68, 68, 0.42);
                color: #ffffff;
            }}
            QListWidget {{
                background-color: rgba(9, 13, 22, 0.62);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 7px;
                padding: 4px;
                font-size: 12px;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            QListWidget::item {{
                padding: 8px 9px;
                border-bottom: 1px solid rgba(255, 255, 255, 0.06);
                border-radius: 5px;
            }}
            QListWidget::item:hover {{
                background-color: rgba(255, 255, 255, 0.10);
            }}
            QListWidget::item:selected {{
                background-color: rgba(56, 189, 248, 0.26);
                color: #ffffff;
                border: 1px solid rgba(56, 189, 248, 0.55);
            }}
        """)

    @staticmethod
    def _fmt_dur(sec) -> str:
        try:
            s = int(round(float(sec or 0)))
            if s > 0:
                if s >= 3600:
                    return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"
                return f"{s // 60:02d}:{s % 60:02d}"
        except Exception:
            pass
        return "--:--"

    def import_url_directly(self, url: str):
        """Public helper allowing SearchDialog or external triggers to import a playlist URL immediately."""
        if url:
            self.url_input.setText(url.strip())
            self.import_playlist_from_input()

    def paste_and_import(self):
        clip = QApplication.clipboard()
        txt = clip.text().strip() if clip else ""
        if txt:
            self.url_input.setText(txt)
            self.import_playlist_from_input()
        else:
            QMessageBox.information(self, tr(self.app_lang, "pl_win_title"), tr(self.app_lang, "pl_clip_empty"))

    def import_playlist_from_input(self):
        raw_url = self.url_input.text().strip()
        if not raw_url:
            return
        pl_id = extract_youtube_playlist_id(raw_url)
        if not pl_id:
            self.lbl_status.setStyleSheet("color: #f87171; font-size: 12px;")
            self.lbl_status.setText(tr(self.app_lang, "pl_invalid_url"))
            self.lbl_status.setVisible(True)
            return
        self._start_import(raw_url)

    def refresh_selected_playlist(self):
        pl = self.store.get_by_id(self._selected_pl_id) if self._selected_pl_id else None
        if not pl:
            return
        self._start_import(pl.get("url") or pl.get("id"))

    def _start_import(self, url_or_id: str):
        self._import_req_id += 1
        req_id = self._import_req_id
        if self._import_worker is not None:
            old_w = self._import_worker
            self._import_worker = None
            try:
                old_w.imported.disconnect()
            except Exception:
                pass
            self._retire_worker(old_w)

        self.btn_import.setEnabled(False)
        self.btn_refresh.setEnabled(False)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px; font-style: italic;")
        self.lbl_status.setText(tr(self.app_lang, "pl_importing"))
        self.lbl_status.setVisible(True)

        w = PlaylistImportWorker(req_id, url_or_id, max_items=200)
        w.imported.connect(self._on_import_finished)
        self._import_worker = w
        w.start()

    def _on_import_finished(self, req_id: int, playlist_dict, err_msg: str):
        if req_id != self._import_req_id:
            return
        self.btn_import.setEnabled(True)
        self.btn_refresh.setEnabled(True)

        if playlist_dict and playlist_dict.get("tracks"):
            self.store.upsert(playlist_dict)
            self._selected_pl_id = playlist_dict["id"]
            self.url_input.clear()
            n_tracks = len(playlist_dict["tracks"])
            self.lbl_status.setStyleSheet("color: #4ade80; font-size: 12px;")
            self.lbl_status.setText(tr(self.app_lang, "pl_import_ok", title=playlist_dict["title"], count=n_tracks))
            self.lbl_status.setVisible(True)
            self._reload_playlist_list(select_id=playlist_dict["id"])
            # Update the named Playlist pill button below song title on the overlay & auto-hide this dialog!
            self.playlist_updated.emit(playlist_dict)
            QTimer.singleShot(80, self.close)
        else:
            self.lbl_status.setStyleSheet("color: #f87171; font-size: 12px;")
            self.lbl_status.setText(err_msg or tr(self.app_lang, "pl_import_err"))
            self.lbl_status.setVisible(True)

    def delete_selected_playlist(self):
        if not self._selected_pl_id:
            return
        pl = self.store.get_by_id(self._selected_pl_id)
        if not pl:
            return
        was_active = (self._is_playlist_active and self._active_pl_id == self._selected_pl_id)
        self.store.delete(self._selected_pl_id)
        if was_active:
            self.stop_playlist_requested.emit()
        self._selected_pl_id = None
        self._reload_playlist_list()
        remaining = self.store.get_all()
        self.playlist_updated.emit(remaining[0] if remaining else None)

    def _reload_playlist_list(self, select_id: str = None):
        self.pl_list.blockSignals(True)
        self.pl_list.clear()
        playlists = self.store.get_all()
        target_row = -1
        wanted = select_id or self._selected_pl_id or self._active_pl_id

        for idx, pl in enumerate(playlists):
            pid = pl.get("id")
            title = pl.get("title") or "Playlist"
            n = len(pl.get("tracks") or [])
            prefix = "[Playing] " if (self._is_playlist_active and pid == self._active_pl_id) else ""
            item = QListWidgetItem(f"{prefix}{title}\n{n} {tr(self.app_lang, 'pl_tracks_unit')}")
            item.setData(Qt.ItemDataRole.UserRole, pid)
            self.pl_list.addItem(item)
            if wanted and pid == wanted:
                target_row = idx

        self.pl_list.blockSignals(False)
        if playlists:
            if target_row < 0:
                target_row = 0
            self.pl_list.setCurrentRow(target_row)
            self._selected_pl_id = playlists[target_row].get("id")
            self._render_tracks()
        else:
            self._selected_pl_id = None
            self.track_list.clear()
            self.lbl_pl_title.setText(tr(self.app_lang, "pl_empty_hint"))
            self.lbl_pl_meta.setText("")

    def _on_playlist_selected(self, current, _previous):
        if current is None:
            return
        pid = current.data(Qt.ItemDataRole.UserRole)
        if pid:
            self._selected_pl_id = pid
            self._render_tracks()

    def _render_tracks(self):
        self.track_list.clear()
        pl = self.store.get_by_id(self._selected_pl_id) if self._selected_pl_id else None
        if not pl:
            self.lbl_pl_title.setText(tr(self.app_lang, "pl_empty_hint"))
            self.lbl_pl_meta.setText("")
            return

        tracks = pl.get("tracks") or []
        self.lbl_pl_title.setText(pl.get("title") or "Playlist")
        author = pl.get("author") or "YouTube"
        self.lbl_pl_meta.setText(f"{author}  |  {len(tracks)} {tr(self.app_lang, 'pl_tracks_unit')}")

        flt = self.filter_input.text().strip().lower()
        active_row = -1
        for orig_idx, t in enumerate(tracks):
            t_title = t.get("title") or "Unknown"
            t_artist = t.get("artist") or ""
            if flt and (flt not in t_title.lower() and flt not in t_artist.lower()):
                continue
            dur = self._fmt_dur(t.get("duration"))
            is_cur = (
                self._is_playlist_active
                and self._active_pl_id == pl.get("id")
                and orig_idx == self._active_track_idx
            )
            tag = f"  [{tr(self.app_lang, 'pl_now_playing')}]" if is_cur else ""
            sub = f" - {t_artist}" if t_artist else ""
            label = f"{orig_idx + 1:02d}. {t_title}{sub}  [{dur}]{tag}"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, orig_idx)
            if is_cur:
                item.setForeground(QColor("#38bdf8"))
                active_row = self.track_list.count()
            self.track_list.addItem(item)

        if active_row >= 0:
            self.track_list.setCurrentRow(active_row)

    def _on_track_double_clicked(self, item):
        if not item or not self._selected_pl_id:
            return
        pl = self.store.get_by_id(self._selected_pl_id)
        if not pl:
            return
        orig_idx = item.data(Qt.ItemDataRole.UserRole)
        if orig_idx is None:
            orig_idx = 0
        self.play_requested.emit(pl, int(orig_idx))

    def _play_selected_or_first(self):
        if not self._selected_pl_id:
            return
        pl = self.store.get_by_id(self._selected_pl_id)
        if not pl or not pl.get("tracks"):
            return
        cur = self.track_list.currentItem()
        orig_idx = int(cur.data(Qt.ItemDataRole.UserRole)) if (cur is not None and cur.data(Qt.ItemDataRole.UserRole) is not None) else 0
        self.play_requested.emit(pl, orig_idx)

    def _on_shuffle_clicked(self):
        self._shuffle_on = bool(self.btn_shuffle.isChecked())
        self.shuffle_toggled.emit(self._shuffle_on)

    def _on_repeat_clicked(self):
        order = ("all", "one", "off")
        nxt = order[(order.index(self._repeat_mode) + 1) % len(order)] if self._repeat_mode in order else "all"
        self._repeat_mode = nxt
        self._sync_repeat_button()
        self.repeat_changed.emit(self._repeat_mode)

    def _sync_repeat_button(self):
        lang = self.app_lang
        if self._repeat_mode == "one":
            self.btn_repeat.setText(tr(lang, "pl_repeat_one"))
            self.btn_repeat.setIcon(IconFactory.create_icon("repeat", "#4ade80", 12))
        elif self._repeat_mode == "all":
            self.btn_repeat.setText(tr(lang, "pl_repeat_all"))
            self.btn_repeat.setIcon(IconFactory.create_icon("repeat", "#38bdf8", 12))
        else:
            self.btn_repeat.setText(tr(lang, "pl_repeat_off"))
            self.btn_repeat.setIcon(IconFactory.create_icon("repeat", "#94a3b8", 12))

    def open_current_in_browser(self):
        pl = self.store.get_by_id(self._selected_pl_id) if self._selected_pl_id else None
        if not pl:
            return
        url = pl.get("url") or f"https://www.youtube.com/playlist?list={pl.get('id')}"
        cur = self.track_list.currentItem()
        if cur is not None:
            orig_idx = cur.data(Qt.ItemDataRole.UserRole)
            tracks = pl.get("tracks") or []
            if orig_idx is not None and 0 <= int(orig_idx) < len(tracks):
                vid = tracks[int(orig_idx)].get("video_id")
                if vid:
                    url = f"https://www.youtube.com/watch?v={vid}&list={pl.get('id')}"
        try:
            webbrowser.open(url)
        except Exception:
            pass

    def sync_playback_state(self, state: dict):
        """Called live by LyricOverlayWindow whenever active playlist track/shuffle/repeat changes."""
        if not isinstance(state, dict):
            return
        self._is_playlist_active = bool(state.get("active", False))
        self._active_pl_id = state.get("playlist_id")
        self._active_track_idx = int(state.get("index", -1))
        self._shuffle_on = bool(state.get("shuffle", self._shuffle_on))
        self._repeat_mode = str(state.get("repeat", self._repeat_mode) or "all")

        self.btn_shuffle.setChecked(self._shuffle_on)
        self._sync_repeat_button()
        self.btn_stop_pl.setVisible(self._is_playlist_active)

        lang = self.app_lang
        if self._is_playlist_active:
            title = state.get("track_title") or ""
            idx_display = self._active_track_idx + 1
            total = int(state.get("total", 0))
            self.lbl_mode_badge.setStyleSheet("color: #4ade80; font-size: 11px; font-weight: 600;")
            self.lbl_mode_badge.setText(tr(lang, "pl_mode_active", idx=idx_display, total=total, title=title))
        else:
            self.lbl_mode_badge.setStyleSheet("color: #94a3b8; font-size: 11px;")
            self.lbl_mode_badge.setText(tr(lang, "pl_mode_idle"))

        self._reload_playlist_list(select_id=self._selected_pl_id)
