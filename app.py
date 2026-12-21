import sys
import os
import json
import ctypes
import threading
import traceback
from datetime import datetime

# Add project root directory to path
# When packaged via PyInstaller (--onefile), persist config.json & cache/ next to LyricNow.exe (not %TEMP%!)
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(sys.executable)
    RESOURCE_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_DIR = BASE_DIR

if not getattr(sys, "frozen", False) and BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

ERROR_LOG_FILE = os.path.join(BASE_DIR, "lyricnow_error.log")


def _log_unhandled_exception(exc_type, exc_value, exc_tb):
    """Logs unhandled exceptions safely instead of letting PyQt6 silently abort the process."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        msg = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        with open(ERROR_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"\n[{ts}] Unhandled Exception:\n{msg}\n")
        print(f"[LyricNow Error] {msg}")
    except Exception:
        pass


sys.excepthook = _log_unhandled_exception
if hasattr(threading, "excepthook"):
    threading.excepthook = lambda args: _log_unhandled_exception(args.exc_type, args.exc_value, args.exc_traceback)

# Set AppUserModelID on Windows so taskbar displays explicit icon and window identity
try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LyricNow.OverlayApp.1")
except Exception as e:
    print(f"[WinAPI Warning] Could not set AppUserModelID: {e}")

from modules.qt_compat import QApplication, QThread, QIcon, QTimer, Qt
from modules.cache_manager import LyricsCache
from modules.lyrics_provider import LyricsProvider
from modules.media_listener import MediaListenerWorker
from modules.bt_battery_monitor import BluetoothBatteryWorker
from modules.overlay_window import LyricOverlayWindow
from modules.settings_dialog import SettingsDialog
from modules.search_dialog import SearchDialog
from modules.playlist_manager import PlaylistStore
from modules.playlist_dialog import PlaylistDialog
from modules.system_tray import SystemTrayManager
from modules.version import APP_VERSION
from modules.i18n import tr
from modules.win_effects import (
    enable_per_monitor_dpi_awareness,
    set_windows_startup,
    is_windows_startup_enabled,
)
from modules.updater import (
    UpdateCheckWorker,
    UpdateAvailableDialog,
    apply_windows_self_update,
    cleanup_old_update_artifacts,
    get_check_interval_ms,
    DEFAULT_CHECK_INTERVAL_MIN,
)

CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
PLAYLISTS_FILE = os.path.join(BASE_DIR, "playlists.json")
CACHE_DIR = os.path.join(BASE_DIR, "cache")
ICO_FILE = os.path.join(RESOURCE_DIR, "assets", "app_icon.ico")
ICON_FILE = os.path.join(RESOURCE_DIR, "assets", "app_icon.png")

DEFAULT_SETTINGS = {
    "font_family": "Segoe UI",
    "font_size": 22,
    "theme_name": "Cyan Blue (Mặc định)",
    "color_highlight": "#38bdf8",
    "color_sub": "#94a3b8",
    "bg_opacity": 0.75,
    "display_mode": 1,   # 1: Video + Lyrics, 2: Lyric-Only Centered, 3: Karaoke (word-by-word + video toggle)
    "karaoke_show_video": True,
    "app_lang": "vi",
    "enable_translation": True,
    "enable_romanization": True,
    "translate_lang": "vi",
    "line_mode": 1,      # 0: 1 line, 1: 2 lines, 2: 3 lines (Mode 2)
    "align_mode": 0,     # 0: Center, 1: Left, 2: Right (Mode 2)
    "sync_offset": 0.0,
    "lyric_lookahead_ms": 120,
    "auto_remix_sync": True,
    "enable_audio_beat_sync": True,
    "enable_global_hotkeys": True,
    "always_show_controls": False,
    "acrylic_enabled": True,
    "acrylic_tint_alpha": 0.58,
    "ghost_mode_on_lock": True,
    "auto_hide_fullscreen": True,
    "dock_mode": "off",
    "ui_preset": "standard",
    "start_with_windows": False,
    "update_check_interval_min": DEFAULT_CHECK_INTERVAL_MIN,
    "updater_etag": "",
    "updater_cached_release": None,
    "monitor_geometries": {},
    "device_offsets_ms": {},
    "track_offsets": {},
    "track_tempos": {},
    "win_x": 350,
    "win_y": 120,
    "win_w": 680,
    "win_h": 220,
    "mode1_w": 940,
    "mode1_h": 430,
    "mode3_w": 940,
    "mode3_h": 430
}

def load_settings() -> dict:
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                merged = DEFAULT_SETTINGS.copy()
                merged.update(saved)
                return merged
        except Exception as e:
            print(f"[Config Error] Failed to load config.json: {e}")
    return DEFAULT_SETTINGS.copy()

def save_settings(settings: dict):
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, ensure_ascii=False, indent=2)
        print("[Config] Settings saved to config.json")
    except Exception as e:
        print(f"[Config Error] Failed to save config.json: {e}")

class LyricOverlayApp:
    def __init__(self):
        # Enable Per-Monitor DPI Awareness v2 BEFORE QApplication initializes
        enable_per_monitor_dpi_awareness()
        try:
            QApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
            )
        except Exception:
            pass

        self.app = QApplication(sys.argv)

        # Explicit lifecycle control: NEVER auto-quit when popups/dialogs close or overlay hides briefly
        self.app.setQuitOnLastWindowClosed(False)

        if os.path.exists(ICO_FILE):
            self.app.setWindowIcon(QIcon(ICO_FILE))
        elif os.path.exists(ICON_FILE):
            self.app.setWindowIcon(QIcon(ICON_FILE))

        # Clean up any leftover .old executable from a completed native self-update (now + after 3.5s)
        cleanup_old_update_artifacts(BASE_DIR)
        QTimer.singleShot(3500, lambda: cleanup_old_update_artifacts(BASE_DIR))

        self.settings = load_settings()
        # Sync startup checkbox state with actual Windows HKCU Run registry when running natively
        try:
            if sys.platform == "win32" and QApplication.instance().platformName().lower() != "offscreen":
                self.settings["start_with_windows"] = is_windows_startup_enabled("LyricNow")
        except Exception:
            pass
        self.cache_manager = LyricsCache(CACHE_DIR)
        self.lyrics_provider = LyricsProvider(self.cache_manager)
        self.playlist_store = PlaylistStore(PLAYLISTS_FILE)

        # 1. Initialize Event-Driven Media Listener Worker in QThread (1.5s slow calibration poll)
        self.media_thread = QThread()
        self.media_worker = MediaListenerWorker(poll_interval=1.5)
        self.media_worker.moveToThread(self.media_thread)

        self.media_thread.started.connect(self.media_worker.run)
        self.media_worker.session_closed.connect(lambda: self.overlay.on_media_updated(None))

        # 2. Create Overlay Window
        self.overlay = LyricOverlayWindow(self.settings, self.media_worker, self.lyrics_provider)
        self.media_worker.media_updated.connect(self.overlay.on_media_updated)

        # 2b. Initialize Bluetooth Headphone Battery Monitor in QThread
        self.bt_thread = QThread()
        self.bt_worker = BluetoothBatteryWorker(poll_interval=4.0)
        self.bt_worker.moveToThread(self.bt_thread)
        self.bt_thread.started.connect(self.bt_worker.run)
        self.bt_worker.battery_updated.connect(self.overlay.on_bt_battery_updated)

        # 3. Connect Overlay signals
        self.overlay.request_settings.connect(self.open_settings)
        self.overlay.request_search.connect(self.open_search)
        self.overlay.request_playlist.connect(self.open_playlist)
        self.overlay.request_exit.connect(self.exit_app)
        self.overlay.settings_autosave.connect(save_settings)
        self.overlay.visibility_changed.connect(lambda vis: self.bt_worker.set_paused(not vis))

        # 3b. Windows System Tray Icon (Show/Hide, Ghost Mode unlock, Pill/Dock, Playlist, Search, Settings, Updates, Exit)
        tray_icon_path = ICO_FILE if os.path.exists(ICO_FILE) else ICON_FILE
        self.tray = SystemTrayManager(
            self.app,
            icon_path=tray_icon_path,
            app_lang=self.settings.get("app_lang", "vi"),
        )
        self.tray.toggle_overlay_signal.connect(self.toggle_overlay_visibility)
        self.tray.toggle_lock_signal.connect(self.overlay.toggle_lock)
        self.tray.set_dock_mode_signal.connect(lambda m: self.overlay.set_dock_mode(m, save=True))
        self.tray.open_playlist_signal.connect(self.open_playlist)
        self.tray.open_search_signal.connect(self.open_search)
        self.tray.open_settings_signal.connect(self.open_settings)
        self.tray.open_update_signal.connect(self.show_available_update_dialog)
        self.tray.exit_app_signal.connect(self.exit_app)

        # Show Overlay
        saved_pls = self.playlist_store.get_all()
        if saved_pls:
            self.overlay.set_playlist_pill(saved_pls[0])
        self.overlay.show()
        self.media_thread.start()
        self.bt_thread.start()

        # 4. Graceful ETag-Conditional Update Checker (every 30-60 minutes; never force-closes running app!)
        self._available_release = None
        self._notified_release_ver = ""
        self._pending_exit_update_path = ""
        self._update_dialog = None
        self._update_worker = None
        self._old_update_workers = []
        self._active_modal = None
        self._search_dialog = None
        self._playlist_dialog = None
        self._exiting = False
        self.update_timer = QTimer()
        self.update_timer.timeout.connect(lambda: self.check_for_updates(manual=False))
        interval_ms = get_check_interval_ms(self.settings.get("update_check_interval_min", DEFAULT_CHECK_INTERVAL_MIN))
        self.update_timer.start(interval_ms)
        QTimer.singleShot(3000, lambda: self.check_for_updates(manual=False))

    def _cleanup_old_update_worker(self, w):
        if w in self._old_update_workers and not w.isRunning():
            self._old_update_workers.remove(w)

    def check_for_updates(self, manual: bool = False):
        if self._exiting:
            return
        if self._update_worker and self._update_worker.isRunning():
            return
        if self._update_worker is not None:
            old_u = self._update_worker
            self._update_worker = None
            self._old_update_workers.append(old_u)
            QTimer.singleShot(600, lambda w=old_u: self._cleanup_old_update_worker(w))
        self._update_worker = UpdateCheckWorker(
            APP_VERSION,
            timeout=6.0,
            require_asset_ready=True,
            etag="" if manual else str(self.settings.get("updater_etag") or ""),
            cached_release=self.settings.get("updater_cached_release"),
            manual=manual,
        )
        self._update_worker.etag_updated.connect(self._on_updater_etag_updated)
        self._update_worker.update_available.connect(self.on_update_available)
        self._update_worker.check_completed.connect(self._on_update_check_completed)
        self._update_worker.start()

    def _on_updater_etag_updated(self, new_etag: str, release_dict):
        changed = False
        if new_etag and new_etag != self.settings.get("updater_etag"):
            self.settings["updater_etag"] = new_etag
            changed = True
        if isinstance(release_dict, dict):
            self.settings["updater_cached_release"] = release_dict
            changed = True
        if changed:
            save_settings(self.settings)

    def _on_update_check_completed(self, has_update: bool, is_manual: bool):
        if is_manual and not has_update and isinstance(self._active_modal, SettingsDialog):
            lang = self.settings.get("app_lang", "vi")
            self._active_modal.set_update_check_status(tr(lang, "upd_up_to_date", ver=APP_VERSION))

    def on_update_available(self, release_info: dict, is_manual: bool = False):
        if self._exiting or not isinstance(release_info, dict):
            return
        self._available_release = dict(release_info)
        ver = str(release_info.get("version") or "")
        lang = self.settings.get("app_lang", "vi")

        if hasattr(self, "tray") and self.tray:
            self.tray.set_available_update(self._available_release)

        if is_manual:
            if isinstance(self._active_modal, SettingsDialog):
                self._active_modal.set_update_check_status(tr(lang, "upd_tray_title", ver=ver))
            self.show_available_update_dialog()
            return

        # Non-blocking notification once per release version (never interrupts running lyrics/music!)
        if ver and ver != self._notified_release_ver:
            self._notified_release_ver = ver
            if hasattr(self, "tray") and self.tray:
                self.tray.show_message(
                    tr(lang, "upd_tray_title", ver=ver),
                    tr(lang, "upd_tray_msg"),
                )
            if hasattr(self.overlay, "_show_status_toast") and self.overlay.isVisible():
                self.overlay._show_status_toast(tr(lang, "upd_tray_title", ver=ver), duration_ms=3200)

    def show_available_update_dialog(self):
        if not self._available_release or self._exiting:
            return
        if getattr(self, "_update_dialog", None) is not None:
            try:
                if self._update_dialog.isVisible():
                    self._update_dialog.raise_()
                    self._update_dialog.activateWindow()
                    return
                self._update_dialog.close()
            except Exception:
                pass
            self._update_dialog = None

        dlg = UpdateAvailableDialog(
            APP_VERSION,
            self._available_release,
            app_lang=self.settings.get("app_lang", "vi"),
            parent=self.overlay,
        )
        dlg.applied_now.connect(lambda: self.exit_app(skip_exit_update=True))
        dlg.staged_for_exit.connect(self._on_update_staged_for_exit)
        dlg.finished.connect(lambda _r, d=dlg: setattr(self, "_update_dialog", None) if self._update_dialog is d else None)
        self._update_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_update_staged_for_exit(self, staged_path: str):
        self._pending_exit_update_path = str(staged_path or "")
        lang = self.settings.get("app_lang", "vi")
        if hasattr(self.overlay, "_show_status_toast") and self.overlay.isVisible():
            self.overlay._show_status_toast(tr(lang, "upd_staged_ok"), duration_ms=3200)

    def open_settings(self):
        dlg = SettingsDialog(self.settings, self.overlay)
        dlg.settings_changed.connect(self.on_settings_updated)
        dlg.check_updates_requested.connect(lambda: self.check_for_updates(manual=True))
        self._active_modal = dlg
        try:
            dlg.exec()
        finally:
            if self._active_modal is dlg:
                self._active_modal = None

    def toggle_overlay_visibility(self):
        if self.overlay.isVisible() and not self.overlay.isMinimized():
            self.overlay.hide()
        else:
            self.overlay._hidden_by_fullscreen = False
            if self.overlay.isMinimized():
                self.overlay.showNormal()
            else:
                self.overlay.show()
            self.overlay.raise_()
            self.overlay.activateWindow()

    def on_settings_updated(self, new_settings: dict):
        prev_startup = bool(self.settings.get("start_with_windows", False))
        self.settings = new_settings
        new_startup = bool(self.settings.get("start_with_windows", False))
        if new_startup != prev_startup and QApplication.instance().platformName().lower() != "offscreen":
            set_windows_startup(new_startup, app_name="LyricNow")
        save_settings(self.settings)
        self.overlay.apply_settings(self.settings)
        if hasattr(self, "tray") and self.tray:
            self.tray.set_language(self.settings.get("app_lang", "vi"))

    def open_search(self):
        # Reuse existing non-modal SearchDialog if already open; opening non-modally + async search
        # guarantees ZERO delay to running lyrics, Karaoke highlight & live video playback!
        if getattr(self, "_search_dialog", None) is not None:
            try:
                if self._search_dialog.isVisible():
                    self._search_dialog.raise_()
                    self._search_dialog.activateWindow()
                    return
                self._search_dialog.close()
            except Exception:
                pass
            self._search_dialog = None

        current_query = ""
        if self.overlay.current_media_state and self.overlay.current_media_state.title:
            title = (self.overlay.current_media_state.title or "").strip()
            artist = (self.overlay.current_media_state.artist or "").strip()
            if "-" in title or "|" in title:
                current_query = title
            else:
                clean_a = self.lyrics_provider._normalize_artist(artist)
                current_query = f"{title} {clean_a}".strip() if clean_a else title

        dlg = SearchDialog(self.lyrics_provider, initial_query=current_query, parent=self.overlay)
        dlg.setModal(False)
        dlg.lyric_selected.connect(self.overlay.set_custom_lyrics)
        dlg.playlist_link_requested.connect(self.open_playlist)
        dlg.finished.connect(lambda _r, d=dlg: self._on_search_dialog_finished(d))
        self._search_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _on_search_dialog_finished(self, dlg):
        if getattr(self, "_search_dialog", None) is dlg:
            self._search_dialog = None
        try:
            dlg.deleteLater()
        except Exception:
            pass

    def open_playlist(self, import_url: str = ""):
        if isinstance(import_url, bool):
            import_url = ""
        if getattr(self, "_playlist_dialog", None) is not None:
            try:
                if self._playlist_dialog.isVisible():
                    self._playlist_dialog.raise_()
                    self._playlist_dialog.activateWindow()
                    if import_url:
                        self._playlist_dialog.import_url_directly(import_url)
                    return
                self._playlist_dialog.close()
            except Exception:
                pass
            self._playlist_dialog = None

        dlg = PlaylistDialog(self.playlist_store, parent=self.overlay)
        dlg.setModal(False)
        dlg.play_requested.connect(self.overlay.play_playlist_track)
        dlg.playlist_updated.connect(self.overlay.set_playlist_pill)
        dlg.prev_track_requested.connect(self.overlay.play_prev_playlist_track)
        dlg.next_track_requested.connect(lambda: self.overlay.play_next_playlist_track(manual=True))
        dlg.stop_playlist_requested.connect(self.overlay.stop_playlist_mode)
        dlg.shuffle_toggled.connect(self.overlay.set_playlist_shuffle)
        dlg.repeat_changed.connect(self.overlay.set_playlist_repeat)
        self.overlay.playlist_state_changed.connect(dlg.sync_playback_state)
        dlg.sync_playback_state(self.overlay.get_playlist_state())
        dlg.finished.connect(lambda _r, d=dlg: self._on_playlist_dialog_finished(d))
        self._playlist_dialog = dlg
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        if import_url:
            QTimer.singleShot(40, lambda u=import_url: dlg.import_url_directly(u) if getattr(self, "_playlist_dialog", None) is dlg else None)

    def _on_playlist_dialog_finished(self, dlg):
        try:
            self.overlay.playlist_state_changed.disconnect(dlg.sync_playback_state)
        except Exception:
            pass
        if getattr(self, "_playlist_dialog", None) is dlg:
            self._playlist_dialog = None
        try:
            dlg.deleteLater()
        except Exception:
            pass

    def exit_app(self, skip_exit_update: bool = False):
        if getattr(self, "_exiting", False):
            return
        self._exiting = True
        print("[App] Exiting LyricOverLay...")
        if hasattr(self, "update_timer") and self.update_timer:
            self.update_timer.stop()
        if getattr(self, "_update_dialog", None) is not None:
            try:
                self._update_dialog.close()
            except Exception:
                pass
            self._update_dialog = None
        if getattr(self, "_search_dialog", None) is not None:
            try:
                self._search_dialog.close()
            except Exception:
                pass
            self._search_dialog = None
        if getattr(self, "_playlist_dialog", None) is not None:
            try:
                self._playlist_dialog.close()
            except Exception:
                pass
            self._playlist_dialog = None
        if hasattr(self.overlay, "stop_playlist_mode"):
            try:
                self.overlay.stop_playlist_mode()
            except Exception:
                pass
        if getattr(self, "_update_worker", None) and self._update_worker.isRunning():
            self._update_worker.wait(500)
        if hasattr(self, "tray") and self.tray:
            self.tray.hide()
        # Update settings with current window coordinates (ignore fullscreen & dock pill geometry)
        if not self.overlay.is_fullscreen and getattr(self.overlay, "_dock_mode", "off") == "off":
            self.settings["win_x"] = self.overlay.x()
            self.settings["win_y"] = self.overlay.y()
            if self.overlay.display_mode == 1:
                self.settings["mode1_w"] = self.overlay.width()
                self.settings["mode1_h"] = self.overlay.height()
            elif self.overlay.display_mode == 3:
                self.settings["mode3_w"] = self.overlay.width()
                self.settings["mode3_h"] = self.overlay.height()
            elif not self.overlay.is_compact:
                self.settings["win_w"] = self.overlay.width()
                self.settings["win_h"] = self.overlay.height()
        save_settings(self.settings)

        self.media_worker.stop()
        self.media_thread.quit()
        self.media_thread.wait(2000)

        self.bt_worker.stop()
        self.bt_thread.quit()
        self.bt_thread.wait(2000)

        # Apply any SHA-256 verified update staged via "Apply on Exit" cleanly without relaunching
        staged_upd = getattr(self, "_pending_exit_update_path", "")
        if (not skip_exit_update) and staged_upd and os.path.isfile(staged_upd) and getattr(sys, "frozen", False):
            apply_windows_self_update(staged_upd, sys.executable, relaunch=False)

        self.app.quit()

    def run(self):
        return self.app.exec()

if __name__ == "__main__":
    app = LyricOverlayApp()
    sys.exit(app.run())

