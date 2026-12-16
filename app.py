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

if BASE_DIR not in sys.path:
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

from modules.qt_compat import QApplication, QThread, QIcon, QTimer
from modules.cache_manager import LyricsCache
from modules.lyrics_provider import LyricsProvider
from modules.media_listener import MediaListenerWorker
from modules.bt_battery_monitor import BluetoothBatteryWorker
from modules.overlay_window import LyricOverlayWindow
from modules.settings_dialog import SettingsDialog
from modules.search_dialog import SearchDialog
from modules.playlist_manager import PlaylistStore
from modules.playlist_dialog import PlaylistDialog
from modules.version import APP_VERSION
from modules.updater import UpdateCheckWorker, MandatoryUpdateDialog, cleanup_old_update_artifacts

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
        self.cache_manager = LyricsCache(CACHE_DIR)
        self.lyrics_provider = LyricsProvider(self.cache_manager)
        self.playlist_store = PlaylistStore(PLAYLISTS_FILE)

        # 1. Initialize Media Listener Worker in QThread
        self.media_thread = QThread()
        self.media_worker = MediaListenerWorker(poll_interval=0.3)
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

        # Show Overlay
        saved_pls = self.playlist_store.get_all()
        if saved_pls:
            self.overlay.set_playlist_pill(saved_pls[0])
        self.overlay.show()
        self.media_thread.start()
        self.bt_thread.start()

        # 4. Mandatory Live Update Gate: check on startup + every 60 seconds while running!
        # Uses rate-limit-free GitHub redirect pre-check so even an already-running app shuts down
        # and pops up the mandatory update dialog within <=60s of a new release being published.
        self._update_enforced = False
        self._update_worker = None
        self._old_update_workers = []
        self._active_modal = None
        self._search_dialog = None
        self._playlist_dialog = None
        self._exiting = False
        self.update_timer = QTimer()
        self.update_timer.timeout.connect(self.check_for_updates)
        self.update_timer.start(60 * 1000)
        QTimer.singleShot(350, self.check_for_updates)

    def _cleanup_old_update_worker(self, w):
        if w in self._old_update_workers and not w.isRunning():
            self._old_update_workers.remove(w)

    def check_for_updates(self):
        if self._update_enforced or self._exiting:
            return
        if self._update_worker and self._update_worker.isRunning():
            return
        if self._update_worker is not None:
            old_u = self._update_worker
            self._update_worker = None
            self._old_update_workers.append(old_u)
            QTimer.singleShot(600, lambda w=old_u: self._cleanup_old_update_worker(w))
        self._update_worker = UpdateCheckWorker(APP_VERSION, timeout=5.0, require_asset_ready=True)
        self._update_worker.update_required.connect(self.on_mandatory_update_required)
        self._update_worker.start()

    def on_mandatory_update_required(self, release_info: dict):
        if self._update_enforced or self._exiting:
            return
        self._update_enforced = True
        if hasattr(self, "update_timer") and self.update_timer:
            self.update_timer.stop()

        # Immediately shut down running overlay, background media/BT workers & any open child popups/dialogs!
        try:
            if getattr(self, "media_worker", None):
                self.media_worker.stop()
            if getattr(self, "bt_worker", None):
                self.bt_worker.stop()
            if self._active_modal is not None:
                try:
                    self._active_modal.reject()
                except Exception:
                    pass
                self._active_modal = None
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
            if getattr(self.overlay, "_audio_popup", None):
                try:
                    self.overlay._audio_popup.close()
                except Exception:
                    pass
            if hasattr(self.overlay, "sync_timer") and self.overlay.sync_timer:
                self.overlay.sync_timer.stop()
            if hasattr(self.overlay, "vol_sync_timer") and self.overlay.vol_sync_timer:
                self.overlay.vol_sync_timer.stop()
            if hasattr(self.overlay, "video_display") and self.overlay.video_display:
                self.overlay.video_display.stop_video(clear_artwork=True)
            self.overlay.hide()
        except Exception:
            pass

        dlg = MandatoryUpdateDialog(APP_VERSION, release_info, app_lang=self.settings.get("app_lang", "vi"))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()
        dlg.exec()
        # Regardless of whether auto-update started or user closed dialog, terminate old version!
        self.exit_app()

    def open_settings(self):
        dlg = SettingsDialog(self.settings, self.overlay)
        dlg.settings_changed.connect(self.on_settings_updated)
        self._active_modal = dlg
        try:
            dlg.exec()
        finally:
            if self._active_modal is dlg:
                self._active_modal = None

    def on_settings_updated(self, new_settings: dict):
        self.settings = new_settings
        save_settings(self.settings)
        self.overlay.apply_settings(self.settings)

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

    def exit_app(self):
        if getattr(self, "_exiting", False):
            return
        self._exiting = True
        print("[App] Exiting LyricOverLay...")
        if hasattr(self, "update_timer") and self.update_timer:
            self.update_timer.stop()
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
        # Update settings with current window coordinates (ignore fullscreen geometry)
        if not self.overlay.is_fullscreen:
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

        self.app.quit()

    def run(self):
        return self.app.exec()

if __name__ == "__main__":
    app = LyricOverlayApp()
    sys.exit(app.run())

