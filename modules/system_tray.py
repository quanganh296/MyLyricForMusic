from modules.qt_compat import (
    QSystemTrayIcon, QMenu, QIcon, QPixmap,
    Signal, QObject
)
from modules.icon_factory import IconFactory
from modules.i18n import tr


class SystemTrayManager(QObject):
    """
    Windows System Tray icon & menu supporting full 8-language i18n, Show/Hide,
    Ghost Mode unlock/toggle, Pill/Dock switching, Playlist, Search, Settings, and Exit.
    """
    toggle_overlay_signal = Signal()
    toggle_lock_signal = Signal()
    set_dock_mode_signal = Signal(str)
    open_playlist_signal = Signal()
    open_search_signal = Signal()
    open_settings_signal = Signal()
    open_update_signal = Signal()
    exit_app_signal = Signal()

    def __init__(self, parent_app, icon_path: str = None, app_lang: str = "vi"):
        super().__init__()
        self.app = parent_app
        self._app_lang = app_lang or "vi"
        self._available_update = None
        self.tray_icon = QSystemTrayIcon()

        if icon_path and not QPixmap(icon_path).isNull():
            icon = QIcon(icon_path)
        else:
            icon = IconFactory.create_icon("music", "#38bdf8", 32)

        self.tray_icon.setIcon(icon)
        self.tray_icon.setToolTip("LyricNow - Floating Lyrics Overlay")
        self._menu = None
        self.setup_menu()
        self.tray_icon.activated.connect(self.on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()

    def set_language(self, lang: str) -> None:
        lang = lang or "vi"
        if lang != self._app_lang:
            self._app_lang = lang
            self.setup_menu()

    def set_available_update(self, release_info: dict = None) -> None:
        self._available_update = dict(release_info) if isinstance(release_info, dict) else None
        self.setup_menu()

    def setup_menu(self) -> None:
        lang = self._app_lang
        menu = QMenu()
        menu.setStyleSheet("""
            QMenu {
                background-color: #111827;
                color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
                padding: 5px;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
                font-size: 12px;
            }
            QMenu::item {
                padding: 6px 18px;
                border-radius: 5px;
            }
            QMenu::item:selected {
                background-color: #38bdf8;
                color: #09090b;
                font-weight: bold;
            }
            QMenu::separator {
                height: 1px;
                background: rgba(255, 255, 255, 0.12);
                margin: 4px 8px;
            }
        """)

        if self._available_update and self._available_update.get("version"):
            ver = self._available_update["version"]
            act_upd = menu.addAction(
                IconFactory.create_icon("arrow_up", "#38bdf8", 14),
                tr(lang, "upd_tray_action", ver=ver),
            )
            act_upd.triggered.connect(self.open_update_signal.emit)
            menu.addSeparator()

        act_toggle = menu.addAction(IconFactory.create_icon("eye", "#e2e8f0", 14), tr(lang, "tray_show_hide"))
        act_toggle.triggered.connect(self.toggle_overlay_signal.emit)

        act_lock = menu.addAction(IconFactory.create_icon("lock", "#fbbf24", 14), tr(lang, "tray_ghost_toggle"))
        act_lock.triggered.connect(self.toggle_lock_signal.emit)

        menu.addSeparator()

        dock_menu = menu.addMenu(IconFactory.create_icon("dock", "#cbd5e1", 14), tr(lang, "menu_dock"))
        dock_menu.setStyleSheet(menu.styleSheet())
        act_d_top = dock_menu.addAction(tr(lang, "tray_dock_top"))
        act_d_top.triggered.connect(lambda: self.set_dock_mode_signal.emit("top"))
        act_d_bot = dock_menu.addAction(tr(lang, "tray_dock_bottom"))
        act_d_bot.triggered.connect(lambda: self.set_dock_mode_signal.emit("bottom"))
        act_d_off = dock_menu.addAction(tr(lang, "tray_dock_off"))
        act_d_off.triggered.connect(lambda: self.set_dock_mode_signal.emit("off"))

        menu.addSeparator()

        act_pl = menu.addAction(IconFactory.create_icon("playlist", "#e2e8f0", 14), tr(lang, "tray_playlist"))
        act_pl.triggered.connect(self.open_playlist_signal.emit)

        act_search = menu.addAction(IconFactory.create_icon("search", "#e2e8f0", 14), tr(lang, "tray_search"))
        act_search.triggered.connect(self.open_search_signal.emit)

        act_settings = menu.addAction(IconFactory.create_icon("settings", "#e2e8f0", 14), tr(lang, "tray_settings"))
        act_settings.triggered.connect(self.open_settings_signal.emit)

        menu.addSeparator()

        act_exit = menu.addAction(IconFactory.create_icon("close", "#f43f5e", 14), tr(lang, "tray_exit"))
        act_exit.triggered.connect(self.exit_app_signal.emit)

        self._menu = menu
        self.tray_icon.setContextMenu(menu)

    def on_tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.toggle_overlay_signal.emit()

    def hide(self) -> None:
        try:
            self.tray_icon.hide()
        except Exception:
            pass

    def show_message(self, title: str, message: str) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 3000)
