from modules.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QComboBox,
    QSpinBox, QDoubleSpinBox, QSlider, QPushButton, QGroupBox, QFormLayout,
    Qt, Signal, QTabWidget, QWidget, QColorDialog, QColor,
    QPainter, QPixmap, QRectF, QCheckBox, QScrollArea
)
from modules.icon_factory import IconFactory
from modules.i18n import APP_LANGUAGES, TRANSLATE_TARGET_LANGUAGES, tr
from modules.version import APP_VERSION
from modules.overlay_window import apply_ui_preset


class SettingsDialog(QDialog):
    settings_changed = Signal(dict)
    check_updates_requested = Signal()

    THEMES = {
        "Cyan Blue (Mặc định)": {"highlight": "#38bdf8", "sub": "#ffffff"},
        "Rose Pink (Hồng neon)": {"highlight": "#f43f5e", "sub": "#ffffff"},
        "Emerald Green (Xanh lục)": {"highlight": "#10b981", "sub": "#ffffff"},
        "Neon Amber (Vàng kim)": {"highlight": "#f59e0b", "sub": "#ffffff"},
        "Purple Gold (Tím mộng mơ)": {"highlight": "#c084fc", "sub": "#ffffff"},
        "Crisp White (Trắng tinh)": {"highlight": "#ffffff", "sub": "#ffffff"}
    }

    TRANSLATE_LANGUAGES = TRANSLATE_TARGET_LANGUAGES

    def __init__(self, current_settings: dict, parent=None):
        super().__init__(parent)
        self.initial_settings = current_settings.copy()
        self.settings = current_settings.copy()
        self.app_lang = self.settings.get("app_lang", "vi")
        self.setWindowTitle(tr(self.app_lang, "settings_title"))
        self.setFixedSize(600, 650)

        # Match main app's live blurred video/album background & adaptive accent color!
        self._bg_pixmap = QPixmap()
        self._cached_bg = QPixmap()
        self._cached_bg_size = None
        self._accent_hex = "#38bdf8"
        self._backdrop_connected = False

        if parent is not None:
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

        # Synchronize Settings Dialog opacity with current background opacity
        curr_op = float(self.settings.get("bg_opacity", 0.75))
        self.setWindowOpacity(max(0.15, curr_op))

        self.setup_ui()
        self._apply_adaptive_stylesheet()
        self._apply_dialog_language(self.app_lang)

    def update_backdrop(self, pixmap, palette: dict = None):
        """Live-syncs Settings background & accent color whenever the main app switches song/artwork."""
        self._bg_pixmap = QPixmap(pixmap) if (pixmap is not None and not pixmap.isNull()) else QPixmap()
        self._cached_bg = QPixmap()
        self._cached_bg_size = None
        new_accent = (palette or {}).get("accent_hex") if isinstance(palette, dict) else None
        if new_accent and new_accent != self._accent_hex:
            self._accent_hex = new_accent
            self._apply_adaptive_stylesheet()
        self.update()

    def _disconnect_backdrop(self):
        if self._backdrop_connected and self.parent() is not None and hasattr(self.parent(), "backdrop_updated"):
            try:
                self.parent().backdrop_updated.disconnect(self.update_backdrop)
            except Exception:
                pass
        self._backdrop_connected = False

    def done(self, result: int):
        self._disconnect_backdrop()
        super().done(result)

    def closeEvent(self, event):
        self._disconnect_backdrop()
        super().closeEvent(event)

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
            Qt.TransformationMode.SmoothTransformation,
        )
        sx = (scaled.width() - w) // 2
        sy = (scaled.height() - h) // 2
        p.drawPixmap(0, 0, scaled, sx, sy, w, h)
        # Subtle dark glass veil so every control stays razor-sharp over bright album art
        p.fillRect(QRectF(0, 0, w, h), QColor(10, 15, 28, 72))
        p.end()
        self._cached_bg = out
        self._cached_bg_size = (w, h)

    def paintEvent(self, event):
        painter = QPainter(self)
        w, h = self.width(), self.height()
        if not self._bg_pixmap.isNull():
            self._ensure_cached_bg(w, h)
            if not self._cached_bg.isNull():
                painter.drawPixmap(0, 0, self._cached_bg)
                painter.end()
                return
        # Same deep slate glass base as main overlay when no track artwork is loaded
        painter.fillRect(0, 0, w, h, QColor(15, 23, 42))
        painter.end()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(16, 16, 16, 16)

        self.tabs = QTabWidget()

        # =========================================================
        # TAB 1: Giao diện & Độ trong suốt (Visual & Transparency)
        # =========================================================
        tab_visual_scroll = QScrollArea()
        tab_visual_scroll.setObjectName("TransparentTab")
        tab_visual_scroll.setWidgetResizable(True)
        tab_visual_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        tab_visual_scroll.viewport().setObjectName("TransparentTab")
        tab_visual = QWidget()
        tab_visual.setObjectName("TransparentTab")
        t1_layout = QVBoxLayout(tab_visual)
        t1_layout.setSpacing(10)
        t1_layout.setContentsMargins(12, 12, 12, 12)

        self.group_font = QGroupBox("Phông chữ & Màu sắc Lyric")
        form_font = QFormLayout(self.group_font)
        form_font.setSpacing(10)

        self.combo_font = QComboBox()
        self.combo_font.addItems([
            "Segoe UI", "Arial", "Roboto", "Tahoma", "Verdana",
            "Yu Gothic UI", "Malgun Gothic", "Microsoft YaHei UI", "Impact", "Consolas"
        ])
        self.combo_font.setCurrentText(self.settings.get("font_family", "Segoe UI"))
        self.lbl_font = QLabel("Phông chữ:")
        form_font.addRow(self.lbl_font, self.combo_font)

        size_layout = QHBoxLayout()
        self.spin_size = QSpinBox()
        self.spin_size.setRange(14, 54)
        self.spin_size.setSuffix(" px")
        self.spin_size.setValue(self.settings.get("font_size", 22))
        size_layout.addWidget(self.spin_size)

        for sz in [18, 22, 28, 36]:
            btn_sz = QPushButton(f"{sz}px")
            btn_sz.setObjectName("PresetBtn")
            btn_sz.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_sz.clicked.connect(lambda checked, s=sz: self.spin_size.setValue(s))
            size_layout.addWidget(btn_sz)

        self.lbl_font_size = QLabel("Kích thước chữ:")
        form_font.addRow(self.lbl_font_size, size_layout)

        color_layout = QHBoxLayout()
        self.curr_color_hex = self.settings.get("color_highlight", "#38bdf8")

        self.btn_color_preview = QPushButton()
        self.btn_color_preview.setFixedSize(28, 24)
        self.btn_color_preview.setToolTip("Màu chữ lyric đang chọn")
        self.btn_color_preview.setStyleSheet(f"background-color: {self.curr_color_hex}; border: 2px solid #ffffff; border-radius: 4px;")
        color_layout.addWidget(self.btn_color_preview)

        color_pills = [
            ("Cyan", "#38bdf8"),
            ("Rose", "#f43f5e"),
            ("Emerald", "#10b981"),
            ("Amber", "#f59e0b"),
            ("Yellow", "#fde047"),
            ("Purple", "#c084fc"),
            ("Orange", "#ff7849"),
            ("White", "#ffffff")
        ]

        for name, hex_code in color_pills:
            btn_c = QPushButton()
            btn_c.setFixedSize(22, 22)
            btn_c.setToolTip(name)
            btn_c.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_c.setStyleSheet(f"background-color: {hex_code}; border: 1px solid rgba(255,255,255,0.45); border-radius: 11px;")
            btn_c.clicked.connect(lambda checked, h=hex_code: self.set_lyric_color(h))
            color_layout.addWidget(btn_c)

        self.btn_custom_color = QPushButton(" Bảng màu...")
        self.btn_custom_color.setIcon(IconFactory.create_icon("palette", "#ffffff"))
        self.btn_custom_color.setObjectName("PresetBtn")
        self.btn_custom_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_custom_color.clicked.connect(self.choose_custom_color)
        color_layout.addWidget(self.btn_custom_color)

        self.lbl_main_color = QLabel("Màu chữ lyric chính:")
        form_font.addRow(self.lbl_main_color, color_layout)

        self.combo_theme = QComboBox()
        self.combo_theme.addItems(list(self.THEMES.keys()))
        current_theme = self.settings.get("theme_name", "Cyan Blue (Mặc định)")
        if current_theme in self.THEMES:
            self.combo_theme.setCurrentText(current_theme)
        self.combo_theme.currentTextChanged.connect(self.on_theme_combo_changed)
        self.lbl_theme = QLabel("Bộ chủ đề sẵn có:")
        form_font.addRow(self.lbl_theme, self.combo_theme)

        t1_layout.addWidget(self.group_font)

        self.group_opacity = QGroupBox("Độ trong suốt ứng dụng")
        op_v_layout = QVBoxLayout(self.group_opacity)
        op_v_layout.setSpacing(8)

        op_slider_layout = QHBoxLayout()
        self.slider_opacity = QSlider(Qt.Orientation.Horizontal)
        self.slider_opacity.setRange(15, 100)
        curr_op_pct = int(self.settings.get("bg_opacity", 0.75) * 100)
        self.slider_opacity.setValue(curr_op_pct)
        self.lbl_opacity_val = QLabel(f"{curr_op_pct}%")
        self.lbl_opacity_val.setObjectName("AccentValueLabel")

        op_slider_layout.addWidget(self.slider_opacity)
        op_slider_layout.addWidget(self.lbl_opacity_val)
        op_v_layout.addLayout(op_slider_layout)

        op_presets_layout = QHBoxLayout()
        self.op_preset_btns = []
        for key, val in [("op_25", 25), ("op_50", 50), ("op_75", 75), ("op_100", 100)]:
            btn_op = QPushButton(tr(self.app_lang, key))
            btn_op.setObjectName("PresetBtn")
            btn_op.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_op.clicked.connect(lambda checked, v=val: self.slider_opacity.setValue(v))
            op_presets_layout.addWidget(btn_op)
            self.op_preset_btns.append((key, btn_op))

        op_v_layout.addLayout(op_presets_layout)

        self.lbl_op_desc = QLabel("")
        self.lbl_op_desc.setStyleSheet("color: rgba(226, 232, 240, 0.82); font-size: 11px; font-style: italic; background: transparent;")
        op_v_layout.addWidget(self.lbl_op_desc)

        self.slider_opacity.valueChanged.connect(self.on_opacity_slider_changed)

        # Real Windows DWM Acrylic Blur & Adjustable Dark Scrim (50% - 65%)
        acrylic_form = QFormLayout()
        acrylic_form.setSpacing(8)
        self.chk_acrylic = QCheckBox(tr(self.app_lang, "chk_acrylic"))
        self.chk_acrylic.setChecked(bool(self.settings.get("acrylic_enabled", True)))
        self.chk_acrylic.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_acrylic.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.chk_acrylic.toggled.connect(self._on_acrylic_preview_changed)
        self.lbl_acrylic = QLabel(tr(self.app_lang, "lbl_acrylic"))
        acrylic_form.addRow(self.lbl_acrylic, self.chk_acrylic)

        scrim_row = QHBoxLayout()
        self.slider_scrim = QSlider(Qt.Orientation.Horizontal)
        self.slider_scrim.setRange(50, 65)
        init_scrim_pct = int(round(max(0.50, min(0.65, float(self.settings.get("acrylic_tint_alpha", 0.58) or 0.58))) * 100))
        self.slider_scrim.setValue(init_scrim_pct)
        self.lbl_scrim_val = QLabel(f"{init_scrim_pct}%")
        self.lbl_scrim_val.setObjectName("AccentValueLabel")
        self.slider_scrim.valueChanged.connect(self._on_scrim_slider_changed)
        scrim_row.addWidget(self.slider_scrim)
        scrim_row.addWidget(self.lbl_scrim_val)
        self.lbl_scrim = QLabel(tr(self.app_lang, "lbl_scrim"))
        acrylic_form.addRow(self.lbl_scrim, scrim_row)
        op_v_layout.addLayout(acrylic_form)

        t1_layout.addWidget(self.group_opacity)

        self.group_lines = QGroupBox("Chế độ hiển thị & Căn lề")
        form_lines = QFormLayout(self.group_lines)
        form_lines.setSpacing(9)

        # UI Presets (Minimal | Standard | Full)
        preset_row = QHBoxLayout()
        self._selected_preset = str(self.settings.get("ui_preset", "standard") or "standard").lower()
        self.preset_btns = []
        for p_key, i18n_k in (("minimal", "preset_minimal"), ("standard", "preset_standard"), ("full", "preset_full")):
            btn_p = QPushButton(tr(self.app_lang, i18n_k))
            btn_p.setObjectName("PresetBtn")
            btn_p.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_p.clicked.connect(lambda checked=False, pk=p_key: self._apply_preset_in_dialog(pk))
            preset_row.addWidget(btn_p)
            self.preset_btns.append((p_key, i18n_k, btn_p))
        self.lbl_preset = QLabel(tr(self.app_lang, "lbl_preset"))
        form_lines.addRow(self.lbl_preset, preset_row)

        self.combo_mode = QComboBox()
        self.combo_mode.addItems(["", "", ""])
        curr_mode = int(self.settings.get("display_mode", 1))
        self.combo_mode.setCurrentIndex(curr_mode - 1 if curr_mode in (1, 2, 3) else 0)
        self.lbl_display_mode = QLabel("Chế độ giao diện:")
        form_lines.addRow(self.lbl_display_mode, self.combo_mode)

        self.combo_lines = QComboBox()
        self.combo_lines.addItems(["", "", ""])
        self.combo_lines.setCurrentIndex(self.settings.get("line_mode", 1))
        self.lbl_line_mode = QLabel("Chế độ dòng (Mode 2):")
        form_lines.addRow(self.lbl_line_mode, self.combo_lines)

        self.combo_align = QComboBox()
        self.combo_align.addItems(["", "", ""])
        self.combo_align.setCurrentIndex(self.settings.get("align_mode", 0))
        self.lbl_align_mode = QLabel("Căn lề (Mode 2):")
        form_lines.addRow(self.lbl_align_mode, self.combo_align)

        # Pill / Dock mode selector (off | top | bottom)
        self.combo_dock = QComboBox()
        self.combo_dock.addItem("", "off")
        self.combo_dock.addItem("", "top")
        self.combo_dock.addItem("", "bottom")
        curr_dock = str(self.settings.get("dock_mode", "off") or "off").lower()
        dock_idx = {"off": 0, "top": 1, "bottom": 2}.get(curr_dock, 0)
        self.combo_dock.setCurrentIndex(dock_idx)
        self.lbl_dock_mode = QLabel(tr(self.app_lang, "lbl_dock_mode"))
        form_lines.addRow(self.lbl_dock_mode, self.combo_dock)

        # Hover-reveal Always Show Controls toggle
        self.chk_always_controls = QCheckBox(tr(self.app_lang, "chk_always_controls"))
        self.chk_always_controls.setChecked(bool(self.settings.get("always_show_controls", False)))
        self.chk_always_controls.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_always_controls.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.lbl_always_controls = QLabel(tr(self.app_lang, "lbl_always_controls"))
        form_lines.addRow(self.lbl_always_controls, self.chk_always_controls)

        # Ghost Mode (click-through when locked)
        self.chk_ghost_lock = QCheckBox(tr(self.app_lang, "chk_ghost_lock"))
        self.chk_ghost_lock.setChecked(bool(self.settings.get("ghost_mode_on_lock", True)))
        self.chk_ghost_lock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_ghost_lock.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.lbl_ghost_lock = QLabel(tr(self.app_lang, "lbl_ghost_lock"))
        form_lines.addRow(self.lbl_ghost_lock, self.chk_ghost_lock)

        # Auto-hide overlay when another app runs fullscreen
        self.chk_auto_hide_fs = QCheckBox(tr(self.app_lang, "chk_auto_hide_fs"))
        self.chk_auto_hide_fs.setChecked(bool(self.settings.get("auto_hide_fullscreen", True)))
        self.chk_auto_hide_fs.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_auto_hide_fs.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.lbl_auto_hide_fs = QLabel(tr(self.app_lang, "lbl_auto_hide_fs"))
        form_lines.addRow(self.lbl_auto_hide_fs, self.chk_auto_hide_fs)

        # Start with Windows toggle (HKCU\...\Run)
        self.chk_startup_win = QCheckBox(tr(self.app_lang, "chk_startup_win"))
        self.chk_startup_win.setChecked(bool(self.settings.get("start_with_windows", False)))
        self.chk_startup_win.setCursor(Qt.CursorShape.PointingHandCursor)
        self.chk_startup_win.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.lbl_startup_win = QLabel(tr(self.app_lang, "lbl_startup_win"))
        form_lines.addRow(self.lbl_startup_win, self.chk_startup_win)

        t1_layout.addWidget(self.group_lines)
        t1_layout.addStretch(1)
        tab_visual_scroll.setWidget(tab_visual)
        self.tabs.addTab(tab_visual_scroll, IconFactory.create_icon("palette", "#ffffff"), tr(self.app_lang, "tab_visual"))

        # =========================================================
        # TAB 2: Đồng bộ thời gian (Time Sync & Offset)
        # =========================================================
        tab_sync = QWidget()
        tab_sync.setObjectName("TransparentTab")
        t2_layout = QVBoxLayout(tab_sync)
        t2_layout.setSpacing(12)
        t2_layout.setContentsMargins(12, 14, 12, 14)

        self.group_sync = QGroupBox("Độ lệch thời gian")
        form_sync = QFormLayout(self.group_sync)
        form_sync.setSpacing(12)

        offset_layout = QHBoxLayout()
        self._offset_user_edited = False
        self.spin_offset = QDoubleSpinBox()
        self.spin_offset.setRange(-120.0, 120.0)
        self.spin_offset.setSingleStep(0.05)
        self.spin_offset.setSuffix(tr(self.app_lang, "sec_suffix"))
        self.spin_offset.setValue(float(self.settings.get("sync_offset") or 0.0))
        self.spin_offset.valueChanged.connect(lambda _v: setattr(self, "_offset_user_edited", True))
        offset_layout.addWidget(self.spin_offset)

        for off_val, off_lbl in [(-0.5, "-0.5s"), (-0.05, "-50ms"), (0.0, "0s"), (0.05, "+50ms"), (0.5, "+0.5s")]:
            btn_off = QPushButton(off_lbl)
            btn_off.setObjectName("PresetBtn")
            btn_off.setCursor(Qt.CursorShape.PointingHandCursor)
            if off_val == 0.0:
                btn_off.clicked.connect(lambda: self.spin_offset.setValue(0.0))
            else:
                btn_off.clicked.connect(lambda checked=False, v=off_val: self.spin_offset.setValue(round(self.spin_offset.value() + v, 2)))
            offset_layout.addWidget(btn_off)

        self.lbl_offset = QLabel("Độ lệch lời:")
        form_sync.addRow(self.lbl_offset, offset_layout)

        # Lookahead (early line transition in ms)
        look_layout = QHBoxLayout()
        self.spin_lookahead = QSpinBox()
        self.spin_lookahead.setRange(0, 300)
        self.spin_lookahead.setSingleStep(10)
        self.spin_lookahead.setSuffix(tr(self.app_lang, "ms_suffix"))
        self.spin_lookahead.setValue(int(self.settings.get("lyric_lookahead_ms", 120) or 0))
        look_layout.addWidget(self.spin_lookahead)
        for lk_val in (0, 100, 120, 150):
            btn_lk = QPushButton(f"{lk_val}ms")
            btn_lk.setObjectName("PresetBtn")
            btn_lk.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_lk.clicked.connect(lambda checked=False, v=lk_val: self.spin_lookahead.setValue(v))
            look_layout.addWidget(btn_lk)
        self.lbl_lookahead = QLabel(tr(self.app_lang, "lbl_lookahead"))
        form_sync.addRow(self.lbl_lookahead, look_layout)

        # Per-audio-device sync offset (ms) saved per speaker / Bluetooth headset
        self._active_dev_key = "default"
        self._active_dev_name = tr(self.app_lang, "dev_default_name")
        if self.parent() is not None and hasattr(self.parent(), "volume_manager") and self.parent().volume_manager:
            try:
                vm = self.parent().volume_manager
                self._active_dev_key = vm.get_device_key() or "default"
                dn = vm.get_device_name()
                if dn:
                    self._active_dev_name = dn
            except Exception:
                pass

        dev_offsets = self.settings.get("device_offsets_ms")
        init_dev_ms = 0
        if isinstance(dev_offsets, dict) and self._active_dev_key in dev_offsets:
            entry = dev_offsets[self._active_dev_key]
            init_dev_ms = int(entry.get("offset_ms", 0)) if isinstance(entry, dict) else int(entry or 0)

        dev_col = QVBoxLayout()
        dev_col.setSpacing(4)
        self.lbl_dev_active_name = QLabel(self._active_dev_name)
        self.lbl_dev_active_name.setStyleSheet("color: #38bdf8; font-size: 11px; font-weight: 600; background: transparent;")
        dev_col.addWidget(self.lbl_dev_active_name)

        dev_row = QHBoxLayout()
        self.spin_dev_offset = QSpinBox()
        self.spin_dev_offset.setRange(-1000, 1000)
        self.spin_dev_offset.setSingleStep(25)
        self.spin_dev_offset.setSuffix(tr(self.app_lang, "ms_suffix"))
        self.spin_dev_offset.setValue(init_dev_ms)
        dev_row.addWidget(self.spin_dev_offset)
        for dv_val, dv_lbl in [(-100, "-100"), (-50, "-50"), (0, "0"), (50, "+50"), (100, "+100")]:
            btn_dv = QPushButton(dv_lbl)
            btn_dv.setObjectName("PresetBtn")
            btn_dv.setCursor(Qt.CursorShape.PointingHandCursor)
            if dv_val == 0:
                btn_dv.clicked.connect(lambda: self.spin_dev_offset.setValue(0))
            else:
                btn_dv.clicked.connect(lambda checked=False, v=dv_val: self.spin_dev_offset.setValue(self.spin_dev_offset.value() + v))
            dev_row.addWidget(btn_dv)
        dev_col.addLayout(dev_row)

        self.lbl_dev_offset = QLabel(tr(self.app_lang, "lbl_dev_offset"))
        form_sync.addRow(self.lbl_dev_offset, dev_col)

        # Global hotkeys toggle (conflict-free Ctrl+Alt+Shift+Arrows, can be disabled for mouse-only use)
        self.chk_global_hotkeys = QCheckBox(tr(self.app_lang, "chk_global_hotkeys"))
        self.chk_global_hotkeys.setChecked(bool(self.settings.get("enable_global_hotkeys", True)))
        self.chk_global_hotkeys.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.chk_global_hotkeys.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_global_hotkeys = QLabel(tr(self.app_lang, "lbl_global_hotkeys"))
        form_sync.addRow(self.lbl_global_hotkeys, self.chk_global_hotkeys)

        # Remix / Original auto tempo sync toggle
        self.chk_auto_remix = QCheckBox(tr(self.app_lang, "chk_auto_remix"))
        self.chk_auto_remix.setChecked(bool(self.settings.get("auto_remix_sync", True)))
        self.chk_auto_remix.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.chk_auto_remix.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_auto_remix = QLabel(tr(self.app_lang, "lbl_auto_remix"))
        form_sync.addRow(self.lbl_auto_remix, self.chk_auto_remix)

        # Live WASAPI audio beat & pre-rap vocal break-hold listener toggle
        self.chk_audio_beat = QCheckBox(tr(self.app_lang, "chk_audio_beat"))
        self.chk_audio_beat.setChecked(bool(self.settings.get("enable_audio_beat_sync", True)))
        self.chk_audio_beat.setStyleSheet("color: #f8fafc; font-size: 12px; background: transparent;")
        self.chk_audio_beat.setCursor(Qt.CursorShape.PointingHandCursor)
        self.lbl_audio_beat = QLabel(tr(self.app_lang, "lbl_audio_beat"))
        form_sync.addRow(self.lbl_audio_beat, self.chk_audio_beat)
        t2_layout.addWidget(self.group_sync)

        self.lbl_sync_info = QLabel("")
        self.lbl_sync_info.setStyleSheet("color: rgba(226, 232, 240, 0.88); font-size: 12px; line-height: 1.4; background: transparent;")
        self.lbl_sync_info.setWordWrap(True)
        t2_layout.addWidget(self.lbl_sync_info)
        t2_layout.addStretch()

        self.tabs.addTab(tab_sync, IconFactory.create_icon("clock", "#ffffff"), tr(self.app_lang, "tab_sync"))

        # =========================================================
        # TAB 3: Ngôn ngữ ứng dụng & Dịch lời (App Language & Translation)
        # =========================================================
        tab_lang = QWidget()
        tab_lang.setObjectName("TransparentTab")
        t3_layout = QVBoxLayout(tab_lang)
        t3_layout.setSpacing(12)
        t3_layout.setContentsMargins(12, 14, 12, 14)

        self.group_app_lang = QGroupBox("Ngôn ngữ ứng dụng (App Language)")
        form_app_lang = QFormLayout(self.group_app_lang)
        form_app_lang.setSpacing(10)

        self.combo_app_lang = QComboBox()
        selected_app_idx = 0
        for idx_al, (al_label, al_code) in enumerate(APP_LANGUAGES):
            self.combo_app_lang.addItem(al_label, al_code)
            if al_code == self.app_lang:
                selected_app_idx = idx_al
        self.combo_app_lang.setCurrentIndex(selected_app_idx)
        self.combo_app_lang.currentIndexChanged.connect(self.on_app_lang_changed)
        self.lbl_app_lang = QLabel("Ngôn ngữ hiển thị:")
        form_app_lang.addRow(self.lbl_app_lang, self.combo_app_lang)
        t3_layout.addWidget(self.group_app_lang)

        self.group_trans = QGroupBox("Dịch lời bài hát tự động")
        form_trans = QFormLayout(self.group_trans)
        form_trans.setSpacing(12)

        self.combo_translate_enable = QComboBox()
        self.combo_translate_enable.addItems(["", ""])
        trans_enabled = bool(self.settings.get("enable_translation", True))
        self.combo_translate_enable.setCurrentIndex(0 if trans_enabled else 1)
        self.lbl_trans_mode = QLabel("Chế độ dịch lời:")
        form_trans.addRow(self.lbl_trans_mode, self.combo_translate_enable)

        self.combo_romaji_enable = QComboBox()
        self.combo_romaji_enable.addItems(["", ""])
        romaji_enabled = bool(self.settings.get("enable_romanization", True))
        self.combo_romaji_enable.setCurrentIndex(0 if romaji_enabled else 1)
        self.combo_romaji_enable.setEnabled(trans_enabled)
        self.lbl_romaji = QLabel("Hiển thị phiên âm:")
        form_trans.addRow(self.lbl_romaji, self.combo_romaji_enable)

        self.combo_translate_lang = QComboBox()
        curr_target = self.settings.get("translate_lang", "vi")
        selected_lang_idx = 0
        for idx_l, (lang_label, lang_code) in enumerate(self.TRANSLATE_LANGUAGES):
            self.combo_translate_lang.addItem(lang_label, lang_code)
            if lang_code == curr_target:
                selected_lang_idx = idx_l
        self.combo_translate_lang.setCurrentIndex(selected_lang_idx)
        self.combo_translate_lang.setEnabled(trans_enabled)
        self.combo_translate_enable.currentIndexChanged.connect(
            lambda idx: (
                self.combo_translate_lang.setEnabled(idx == 0),
                self.combo_romaji_enable.setEnabled(idx == 0),
            )
        )
        self.lbl_trans_lang = QLabel("Dịch sang ngôn ngữ:")
        form_trans.addRow(self.lbl_trans_lang, self.combo_translate_lang)

        t3_layout.addWidget(self.group_trans)

        self.lbl_lang_info = QLabel("")
        self.lbl_lang_info.setStyleSheet(
            "color: rgba(226, 232, 240, 0.88); font-size: 12px; line-height: 1.45; background: transparent; "
            "font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;"
        )
        self.lbl_lang_info.setWordWrap(True)
        t3_layout.addWidget(self.lbl_lang_info)
        t3_layout.addStretch()

        self.tabs.addTab(tab_lang, IconFactory.create_icon("language", "#ffffff"), tr(self.app_lang, "tab_lang"))

        # =========================================================
        # TAB 4: Giới thiệu (About & Version Info)
        # =========================================================
        tab_about = QWidget()
        tab_about.setObjectName("TransparentTab")
        t4_layout = QVBoxLayout(tab_about)
        t4_layout.setSpacing(12)
        t4_layout.setContentsMargins(18, 20, 18, 18)

        hdr_about = QHBoxLayout()
        hdr_about.setSpacing(12)
        self.lbl_about_icon = QLabel()
        self.lbl_about_icon.setPixmap(IconFactory.create_pixmap("music", self._accent_hex, 36))
        self.lbl_about_icon.setFixedSize(40, 40)
        hdr_about.addWidget(self.lbl_about_icon)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        lbl_brand = QLabel("LyricNow")
        lbl_brand.setStyleSheet("font-size: 20px; font-weight: bold; color: #f8fafc; background: transparent;")
        self.lbl_about_version = QLabel(tr(self.app_lang, "about_version", ver=APP_VERSION))
        self.lbl_about_version.setObjectName("AccentValueLabel")
        title_col.addWidget(lbl_brand)
        title_col.addWidget(self.lbl_about_version)
        hdr_about.addLayout(title_col, stretch=1)
        t4_layout.addLayout(hdr_about)

        self.lbl_about_desc = QLabel(tr(self.app_lang, "about_desc"))
        self.lbl_about_desc.setWordWrap(True)
        self.lbl_about_desc.setStyleSheet("color: #e2e8f0; font-size: 13px; background: transparent;")
        t4_layout.addWidget(self.lbl_about_desc)

        self.lbl_about_hotkeys = QLabel(tr(self.app_lang, "about_hotkeys"))
        self.lbl_about_hotkeys.setWordWrap(True)
        self.lbl_about_hotkeys.setStyleSheet(
            "color: rgba(226, 232, 240, 0.90); font-size: 12px; line-height: 1.5; "
            "background-color: rgba(10, 15, 28, 0.45); border: 1px solid rgba(255, 255, 255, 0.14); "
            "border-radius: 8px; padding: 12px;"
        )
        t4_layout.addWidget(self.lbl_about_hotkeys)

        upd_row = QHBoxLayout()
        upd_row.setSpacing(10)
        self.btn_check_update = QPushButton(tr(self.app_lang, "upd_btn_check"))
        self.btn_check_update.setObjectName("PresetBtn")
        self.btn_check_update.setIcon(IconFactory.create_icon("arrow_up", self._accent_hex, 12))
        self.btn_check_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_check_update.clicked.connect(self._on_check_update_clicked)
        self.lbl_update_status = QLabel("")
        self.lbl_update_status.setStyleSheet("color: #94a3b8; font-size: 11px; background: transparent;")
        self.lbl_update_status.setWordWrap(True)
        upd_row.addWidget(self.btn_check_update)
        upd_row.addWidget(self.lbl_update_status, stretch=1)
        t4_layout.addLayout(upd_row)

        t4_layout.addStretch(1)

        self.tabs.addTab(tab_about, IconFactory.create_icon("music", "#ffffff"), tr(self.app_lang, "tab_about"))

        layout.addWidget(self.tabs)

        # Bottom Action Buttons
        btn_box = QHBoxLayout()
        self.btn_save = QPushButton(" Lưu cài đặt")
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.setIcon(IconFactory.create_icon("save", "#09090b"))
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self.save_and_close)
        btn_box.addWidget(self.btn_save)

        self.btn_cancel = QPushButton(" Hủy")
        self.btn_cancel.setObjectName("SecondaryBtn")
        self.btn_cancel.setIcon(IconFactory.create_icon("close", "#f8fafc"))
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.reject)
        btn_box.addWidget(self.btn_cancel)

        layout.addLayout(btn_box)

    def _apply_adaptive_stylesheet(self):
        accent = self._accent_hex or "#38bdf8"
        ac = QColor(accent)
        if not ac.isValid():
            accent = "#38bdf8"
            ac = QColor(accent)
        accent_hover = ac.lighter(115).name()

        # Refresh tab icons with adaptive accent tint
        if hasattr(self, "tabs"):
            self.tabs.setTabIcon(0, IconFactory.create_icon("palette", accent))
            self.tabs.setTabIcon(1, IconFactory.create_icon("clock", accent))
            self.tabs.setTabIcon(2, IconFactory.create_icon("language", accent))
            if self.tabs.count() > 3:
                self.tabs.setTabIcon(3, IconFactory.create_icon("music", accent))
        if hasattr(self, "lbl_about_icon"):
            self.lbl_about_icon.setPixmap(IconFactory.create_pixmap("music", accent, 36))
        if hasattr(self, "btn_custom_color"):
            self.btn_custom_color.setIcon(IconFactory.create_icon("palette", accent))

        self.setStyleSheet(f"""
            QDialog {{
                background: transparent;
                color: #f1f5f9;
            }}
            #TransparentTab {{
                background: transparent;
            }}
            QTabWidget::pane {{
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 10px;
                background-color: rgba(12, 18, 32, 0.56);
            }}
            QTabBar::tab {{
                background-color: rgba(12, 18, 32, 0.48);
                color: rgba(226, 232, 240, 0.80);
                padding: 9px 18px;
                border-top-left-radius: 7px;
                border-top-right-radius: 7px;
                margin-right: 4px;
                font-weight: bold;
                font-size: 13px;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-bottom: none;
            }}
            QTabBar::tab:hover {{
                background-color: rgba(255, 255, 255, 0.18);
                color: #ffffff;
            }}
            QTabBar::tab:selected {{
                background-color: rgba(12, 18, 32, 0.72);
                color: {accent};
                border-top: 3px solid {accent};
                border-left: 1px solid rgba(255, 255, 255, 0.22);
                border-right: 1px solid rgba(255, 255, 255, 0.22);
            }}
            QGroupBox {{
                background-color: rgba(10, 15, 28, 0.42);
                color: {accent};
                font-weight: bold;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 9px;
                margin-top: 10px;
                padding-top: 14px;
            }}
            QGroupBox::title {{
                subcontrol-origin: margin;
                left: 12px;
                padding: 0 6px;
                background: transparent;
            }}
            QLabel {{
                color: #f1f5f9;
                font-size: 13px;
                background: transparent;
            }}
            #AccentValueLabel {{
                font-weight: bold;
                color: {accent};
                font-size: 14px;
                background: transparent;
            }}
            QComboBox, QSpinBox, QDoubleSpinBox {{
                background-color: rgba(10, 15, 28, 0.68);
                color: #f8fafc;
                border: 1px solid rgba(255, 255, 255, 0.22);
                border-radius: 6px;
                padding: 6px 10px;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }}
            QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
                border: 1px solid {accent};
            }}
            QComboBox QAbstractItemView {{
                background-color: rgba(15, 23, 42, 0.96);
                color: #f8fafc;
                selection-background-color: {accent};
                selection-color: #09090b;
                border: 1px solid rgba(255, 255, 255, 0.22);
            }}
            QSlider::groove:horizontal {{
                height: 6px;
                background: rgba(255, 255, 255, 0.22);
                border-radius: 3px;
            }}
            QSlider::sub-page:horizontal {{
                background: {accent};
                border-radius: 3px;
            }}
            QSlider::handle:horizontal {{
                background: #ffffff;
                width: 16px;
                height: 16px;
                margin: -5px 0;
                border-radius: 8px;
            }}
            QSlider::handle:horizontal:hover {{
                background: {accent};
            }}
            #PresetBtn {{
                background-color: rgba(10, 15, 28, 0.62);
                color: {accent};
                border: 1px solid rgba(255, 255, 255, 0.20);
                border-radius: 5px;
                padding: 4px 8px;
                font-size: 11px;
                font-weight: bold;
            }}
            #PresetBtn:hover {{
                background-color: rgba(255, 255, 255, 0.20);
                color: #ffffff;
                border: 1px solid {accent};
            }}
            #PrimaryBtn {{
                background-color: {accent};
                color: #09090b;
                font-weight: bold;
                border: none;
                border-radius: 7px;
                padding: 9px 16px;
                font-size: 13px;
            }}
            #PrimaryBtn:hover {{
                background-color: {accent_hover};
            }}
            #SecondaryBtn {{
                background-color: rgba(255, 255, 255, 0.14);
                color: #f8fafc;
                font-weight: bold;
                border: 1px solid rgba(255, 255, 255, 0.24);
                border-radius: 7px;
                padding: 9px 16px;
                font-size: 13px;
            }}
            #SecondaryBtn:hover {{
                background-color: rgba(255, 255, 255, 0.26);
                color: #ffffff;
            }}
        """)

    def set_lyric_color(self, hex_code: str):
        self.curr_color_hex = hex_code
        self.settings["color_highlight"] = hex_code
        self.btn_color_preview.setStyleSheet(f"background-color: {hex_code}; border: 2px solid #ffffff; border-radius: 4px;")
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def choose_custom_color(self):
        color = QColorDialog.getColor(QColor(self.curr_color_hex), self, "Chọn màu chữ lyric chính")
        if color.isValid():
            self.set_lyric_color(color.name())

    def on_theme_combo_changed(self, theme_name: str):
        if theme_name in self.THEMES:
            t = self.THEMES[theme_name]
            self.set_lyric_color(t["highlight"])

    def on_opacity_slider_changed(self, value: int):
        val_float = max(0.15, value / 100.0)
        self.lbl_opacity_val.setText(f"{value}%")
        self.settings["bg_opacity"] = val_float

        self.setWindowOpacity(val_float)
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def _on_acrylic_preview_changed(self, checked: bool):
        self.settings["acrylic_enabled"] = bool(checked)
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def _on_scrim_slider_changed(self, value: int):
        val = max(50, min(65, int(value)))
        self.lbl_scrim_val.setText(f"{val}%")
        self.settings["acrylic_tint_alpha"] = round(val / 100.0, 2)
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def _apply_preset_in_dialog(self, preset_key: str):
        updated = apply_ui_preset(self.settings, preset_key)
        self._selected_preset = updated.get("ui_preset", preset_key)
        self.settings.update(updated)
        mode_val = int(updated.get("display_mode", 2))
        self.combo_mode.setCurrentIndex(mode_val - 1 if mode_val in (1, 2, 3) else 1)
        self.combo_lines.setCurrentIndex(int(updated.get("line_mode", 1)))
        self.chk_always_controls.setChecked(bool(updated.get("always_show_controls", False)))
        self.slider_opacity.setValue(int(round(float(updated.get("bg_opacity", 0.78)) * 100)))
        self.chk_acrylic.setChecked(bool(updated.get("acrylic_enabled", True)))
        self.slider_scrim.setValue(int(round(float(updated.get("acrylic_tint_alpha", 0.58)) * 100)))
        self.combo_dock.setCurrentIndex({"off": 0, "top": 1, "bottom": 2}.get(updated.get("dock_mode", "off"), 0))
        self.combo_translate_enable.setCurrentIndex(0 if updated.get("enable_translation", True) else 1)
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def reject(self):
        init_op = float(self.initial_settings.get("bg_opacity", 0.75))
        self.setWindowOpacity(max(0.15, init_op))
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.initial_settings)
        super().reject()

    def _on_check_update_clicked(self):
        if hasattr(self, "lbl_update_status"):
            self.lbl_update_status.setText(tr(self.app_lang, "upd_checking"))
        self.check_updates_requested.emit()

    def set_update_check_status(self, message: str):
        if hasattr(self, "lbl_update_status"):
            self.lbl_update_status.setText(str(message or ""))

    def _apply_dialog_language(self, lang: str):
        self.app_lang = lang or "vi"
        self.setWindowTitle(tr(self.app_lang, "settings_title"))
        self.tabs.setTabText(0, tr(self.app_lang, "tab_visual"))
        self.tabs.setTabText(1, tr(self.app_lang, "tab_sync"))
        self.tabs.setTabText(2, tr(self.app_lang, "tab_lang"))
        if self.tabs.count() > 3:
            self.tabs.setTabText(3, tr(self.app_lang, "tab_about"))

        self.group_font.setTitle(tr(self.app_lang, "grp_font"))
        self.lbl_font.setText(tr(self.app_lang, "lbl_font"))
        self.lbl_font_size.setText(tr(self.app_lang, "lbl_font_size"))
        self.lbl_main_color.setText(tr(self.app_lang, "lbl_main_color"))
        self.btn_custom_color.setText(tr(self.app_lang, "btn_palette"))
        self.lbl_theme.setText(tr(self.app_lang, "lbl_theme"))

        self.group_opacity.setTitle(tr(self.app_lang, "grp_opacity"))
        for key, btn in self.op_preset_btns:
            btn.setText(tr(self.app_lang, key))
        self.lbl_op_desc.setText(tr(self.app_lang, "op_tip"))
        self.lbl_acrylic.setText(tr(self.app_lang, "lbl_acrylic"))
        self.chk_acrylic.setText(tr(self.app_lang, "chk_acrylic"))
        self.lbl_scrim.setText(tr(self.app_lang, "lbl_scrim"))

        self.group_lines.setTitle(tr(self.app_lang, "grp_mode"))
        self.lbl_preset.setText(tr(self.app_lang, "lbl_preset"))
        for _pk, i18n_k, btn_p in self.preset_btns:
            btn_p.setText(tr(self.app_lang, i18n_k))
        self.lbl_display_mode.setText(tr(self.app_lang, "lbl_display_mode"))
        for idx, k in enumerate(("mode_opt_1", "mode_opt_2", "mode_opt_3")):
            self.combo_mode.setItemText(idx, tr(self.app_lang, k))
        self.lbl_line_mode.setText(tr(self.app_lang, "lbl_line_mode"))
        for idx, k in enumerate(("line_opt_1", "line_opt_2", "line_opt_3")):
            self.combo_lines.setItemText(idx, tr(self.app_lang, k))
        self.lbl_align_mode.setText(tr(self.app_lang, "lbl_align_mode"))
        for idx, k in enumerate(("align_opt_0", "align_opt_1", "align_opt_2")):
            self.combo_align.setItemText(idx, tr(self.app_lang, k))
        self.lbl_dock_mode.setText(tr(self.app_lang, "lbl_dock_mode"))
        for idx, k in enumerate(("dock_off", "dock_top", "dock_bottom")):
            self.combo_dock.setItemText(idx, tr(self.app_lang, k))
        self.lbl_always_controls.setText(tr(self.app_lang, "lbl_always_controls"))
        self.chk_always_controls.setText(tr(self.app_lang, "chk_always_controls"))
        self.lbl_ghost_lock.setText(tr(self.app_lang, "lbl_ghost_lock"))
        self.chk_ghost_lock.setText(tr(self.app_lang, "chk_ghost_lock"))
        self.lbl_auto_hide_fs.setText(tr(self.app_lang, "lbl_auto_hide_fs"))
        self.chk_auto_hide_fs.setText(tr(self.app_lang, "chk_auto_hide_fs"))
        self.lbl_startup_win.setText(tr(self.app_lang, "lbl_startup_win"))
        self.chk_startup_win.setText(tr(self.app_lang, "chk_startup_win"))

        self.group_sync.setTitle(tr(self.app_lang, "grp_sync"))
        self.lbl_offset.setText(tr(self.app_lang, "lbl_offset"))
        self.spin_offset.setSuffix(tr(self.app_lang, "sec_suffix"))
        self.lbl_lookahead.setText(tr(self.app_lang, "lbl_lookahead"))
        self.spin_lookahead.setSuffix(tr(self.app_lang, "ms_suffix"))
        self.lbl_dev_offset.setText(tr(self.app_lang, "lbl_dev_offset"))
        self.spin_dev_offset.setSuffix(tr(self.app_lang, "ms_suffix"))
        self.lbl_global_hotkeys.setText(tr(self.app_lang, "lbl_global_hotkeys"))
        self.chk_global_hotkeys.setText(tr(self.app_lang, "chk_global_hotkeys"))
        self.lbl_auto_remix.setText(tr(self.app_lang, "lbl_auto_remix"))
        self.chk_auto_remix.setText(tr(self.app_lang, "chk_auto_remix"))
        self.lbl_audio_beat.setText(tr(self.app_lang, "lbl_audio_beat"))
        self.chk_audio_beat.setText(tr(self.app_lang, "chk_audio_beat"))
        self.lbl_sync_info.setText(tr(self.app_lang, "sync_note"))

        self.group_app_lang.setTitle(tr(self.app_lang, "grp_app_lang"))
        self.lbl_app_lang.setText(tr(self.app_lang, "lbl_app_lang"))
        self.group_trans.setTitle(tr(self.app_lang, "grp_trans"))
        self.lbl_trans_mode.setText(tr(self.app_lang, "lbl_trans_mode"))
        self.combo_translate_enable.setItemText(0, tr(self.app_lang, "trans_opt_on"))
        self.combo_translate_enable.setItemText(1, tr(self.app_lang, "trans_opt_off"))
        self.lbl_romaji.setText(tr(self.app_lang, "lbl_romaji"))
        self.combo_romaji_enable.setItemText(0, tr(self.app_lang, "romaji_opt_on"))
        self.combo_romaji_enable.setItemText(1, tr(self.app_lang, "romaji_opt_off"))
        self.lbl_trans_lang.setText(tr(self.app_lang, "lbl_trans_lang"))
        self.lbl_lang_info.setText(tr(self.app_lang, "lang_note"))

        self.lbl_about_version.setText(tr(self.app_lang, "about_version", ver=APP_VERSION))
        self.lbl_about_desc.setText(tr(self.app_lang, "about_desc"))
        self.lbl_about_hotkeys.setText(tr(self.app_lang, "about_hotkeys"))
        if hasattr(self, "btn_check_update"):
            self.btn_check_update.setText(tr(self.app_lang, "upd_btn_check"))

        self.btn_save.setText(tr(self.app_lang, "btn_save"))
        self.btn_cancel.setText(tr(self.app_lang, "btn_cancel"))

    def on_app_lang_changed(self, _index: int):
        new_lang = self.combo_app_lang.currentData() or "vi"
        self.settings["app_lang"] = new_lang
        self._apply_dialog_language(new_lang)
        if self.parent() and hasattr(self.parent(), "apply_settings"):
            self.parent().apply_settings(self.settings)

    def save_and_close(self):
        theme_name = self.combo_theme.currentText()
        self.settings["font_family"] = self.combo_font.currentText()
        self.settings["font_size"] = self.spin_size.value()
        self.settings["theme_name"] = theme_name
        self.settings["color_highlight"] = self.curr_color_hex
        self.settings["color_sub"] = "#ffffff"
        self.settings["bg_opacity"] = max(0.15, self.slider_opacity.value() / 100.0)
        self.settings["acrylic_enabled"] = bool(self.chk_acrylic.isChecked())
        self.settings["acrylic_tint_alpha"] = round(max(50, min(65, self.slider_scrim.value())) / 100.0, 2)
        self.settings["display_mode"] = self.combo_mode.currentIndex() + 1
        self.settings["line_mode"] = self.combo_lines.currentIndex()
        self.settings["align_mode"] = self.combo_align.currentIndex()
        self.settings["dock_mode"] = self.combo_dock.currentData() or "off"
        self.settings["always_show_controls"] = bool(self.chk_always_controls.isChecked())
        self.settings["ghost_mode_on_lock"] = bool(self.chk_ghost_lock.isChecked())
        self.settings["auto_hide_fullscreen"] = bool(self.chk_auto_hide_fs.isChecked())
        self.settings["start_with_windows"] = bool(self.chk_startup_win.isChecked())
        self.settings["ui_preset"] = getattr(self, "_selected_preset", self.settings.get("ui_preset", "standard"))
        if getattr(self, "_offset_user_edited", False):
            self.settings["sync_offset"] = self.spin_offset.value()
        self.settings["lyric_lookahead_ms"] = int(self.spin_lookahead.value())
        dev_map = dict(self.settings.get("device_offsets_ms") or {})
        dev_map[self._active_dev_key] = {
            "name": self._active_dev_name,
            "offset_ms": int(self.spin_dev_offset.value()),
        }
        self.settings["device_offsets_ms"] = dev_map
        self.settings["enable_global_hotkeys"] = bool(self.chk_global_hotkeys.isChecked())
        self.settings["auto_remix_sync"] = bool(self.chk_auto_remix.isChecked())
        self.settings["enable_audio_beat_sync"] = bool(self.chk_audio_beat.isChecked())
        self.settings["app_lang"] = self.combo_app_lang.currentData() or "vi"
        self.settings["enable_translation"] = (self.combo_translate_enable.currentIndex() == 0)
        self.settings["enable_romanization"] = (self.combo_romaji_enable.currentIndex() == 0)
        self.settings["translate_lang"] = self.combo_translate_lang.currentData() or "vi"

        self.settings_changed.emit(self.settings)
        self.accept()
