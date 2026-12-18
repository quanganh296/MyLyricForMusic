import hashlib
import os
import re
import sys
import subprocess
import webbrowser
from typing import Dict, Optional, Tuple
import requests

from modules.qt_compat import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTextEdit,
    QProgressBar, QFrame, Qt, QThread, Signal
)
from modules.icon_factory import IconFactory
from modules.i18n import tr

GITHUB_REPO = "quanganh296/MyLyricForMusic"
GITHUB_API_LATEST = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
GITHUB_WEB_LATEST = f"https://github.com/{GITHUB_REPO}/releases/latest"

DEFAULT_CHECK_INTERVAL_MIN = 45
MIN_CHECK_INTERVAL_MIN = 30
MAX_CHECK_INTERVAL_MIN = 60

_VER_NUM_RE = re.compile(r"\d+")
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def get_check_interval_ms(minutes: int = DEFAULT_CHECK_INTERVAL_MIN) -> int:
    """Clamps update check cadence safely to 30..60 minutes and returns milliseconds."""
    try:
        m = int(minutes)
    except Exception:
        m = DEFAULT_CHECK_INTERVAL_MIN
    m = max(MIN_CHECK_INTERVAL_MIN, min(MAX_CHECK_INTERVAL_MIN, m))
    return m * 60 * 1000


def parse_version(ver_str: str) -> tuple:
    """Parses version strings like 'v1.3.2' or '1.0.10' into integer tuples for exact comparison."""
    nums = [int(x) for x in _VER_NUM_RE.findall(str(ver_str or ""))]
    return tuple(nums) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    """Returns True strictly when latest > current semantically."""
    a = list(parse_version(latest))
    b = list(parse_version(current))
    n = max(len(a), len(b))
    a.extend([0] * (n - len(a)))
    b.extend([0] * (n - len(b)))
    return tuple(a) > tuple(b)


def compute_file_sha256(file_path: str) -> str:
    """Computes lowercase hex SHA-256 digest of a file using streaming 128 KB reads."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(131072)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def parse_sha256sums(text: str, target_filename: str = "LyricNow.exe") -> Optional[str]:
    """
    Parses standard SHA256SUMS.txt content ('<64-hex>  LyricNow.exe') and extracts the
    expected lowercase SHA-256 digest for target_filename.
    """
    if not text:
        return None
    want = os.path.basename(target_filename or "LyricNow.exe").strip().lower()
    fallback_single: Optional[str] = None
    valid_hashes = []
    for raw_line in str(text).splitlines():
        m = _SHA256_LINE_RE.match(raw_line)
        if not m:
            continue
        digest = m.group(1).lower()
        fname = os.path.basename(m.group(2).replace("\\", "/").strip()).lower()
        valid_hashes.append((digest, fname))
        if fname == want:
            return digest
    if len(valid_hashes) == 1:
        fallback_single = valid_hashes[0][0]
    return fallback_single


def verify_downloaded_sha256(file_path: str, expected_sha256: str) -> Tuple[bool, str]:
    """Verifies file_path against expected_sha256. Returns (matched, actual_sha256)."""
    exp = (expected_sha256 or "").strip().lower()
    if len(exp) != 64 or not os.path.isfile(file_path):
        return False, ""
    actual = compute_file_sha256(file_path)
    return (actual == exp), actual


def fetch_expected_sha256(
    sha256_url: str,
    target_filename: str = "LyricNow.exe",
    timeout: float = 6.0,
) -> Optional[str]:
    """Downloads SHA256SUMS.txt from GitHub Releases and parses the expected exe digest."""
    if not sha256_url:
        return None
    try:
        resp = requests.get(
            sha256_url,
            headers={"User-Agent": "LyricNow-Updater/1.3"},
            timeout=timeout,
            allow_redirects=True,
        )
        if resp.status_code == 200:
            return parse_sha256sums(resp.text, target_filename=target_filename)
    except Exception as e:
        print(f"[Updater Warning] Could not fetch SHA256SUMS.txt: {e}")
    return None


def cleanup_old_update_artifacts(base_dir: str = None):
    """Silently deletes leftover .old executable or temporary staged files from a previous update."""
    try:
        folder = base_dir or (os.path.dirname(os.path.abspath(sys.executable)) if getattr(sys, "frozen", False) else "")
        if not folder or not os.path.isdir(folder):
            return
        targets = {"lyricnow.exe.old", "lyricnow_update.exe", "_lyricnow_updater.bat"}
        for fname in os.listdir(folder):
            low = fname.lower()
            if low in targets or low.startswith("lyricnow.exe.old"):
                fp = os.path.join(folder, fname)
                if os.path.isfile(fp):
                    try:
                        os.remove(fp)
                    except Exception:
                        pass
    except Exception:
        pass


def fetch_latest_release_conditional(
    timeout: float = 6.0,
    etag: str = "",
    cached_release: Optional[Dict] = None,
    require_asset_ready: bool = False,
) -> Dict:
    """
    Queries GitHub Releases REST API using conditional ETag / If-None-Match so unchanged checks
    return HTTP 304 Not Modified without consuming unauthenticated GitHub rate-limit quota.

    Returns dict:
        {"status": "ok" | "not_modified" | "pending" | "rate_limited" | "error",
         "etag": str,
         "release": Optional[Dict]}
    """
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "LyricNow-Updater/1.3",
    }
    clean_etag = (etag or "").strip()
    if clean_etag:
        headers["If-None-Match"] = clean_etag

    try:
        resp = requests.get(GITHUB_API_LATEST, headers=headers, timeout=timeout)
        if resp.status_code == 304:
            return {
                "status": "not_modified",
                "etag": clean_etag,
                "release": dict(cached_release) if isinstance(cached_release, dict) else None,
            }
        if resp.status_code in (403, 429):
            print(f"[Updater] GitHub API rate-limited (HTTP {resp.status_code}); keeping cached state.")
            return {
                "status": "rate_limited",
                "etag": clean_etag,
                "release": dict(cached_release) if isinstance(cached_release, dict) else None,
            }
        if resp.status_code == 200:
            new_etag = (resp.headers.get("ETag") or clean_etag).strip()
            data = resp.json() or {}
            tag = (data.get("tag_name") or "").strip()
            if not tag:
                return {"status": "error", "etag": new_etag, "release": None}

            html_url = (data.get("html_url") or GITHUB_WEB_LATEST).strip()
            notes = (data.get("body") or "").strip()
            dl_url = ""
            dl_size = 0
            sha256_url = ""
            for asset in (data.get("assets") or []):
                name = (asset.get("name") or "").lower()
                url = (asset.get("browser_download_url") or "").strip()
                if name.endswith(".exe") and not dl_url:
                    dl_url = url
                    dl_size = int(asset.get("size") or 0)
                elif "sha256" in name and name.endswith(".txt") and not sha256_url:
                    sha256_url = url

            if require_asset_ready and not dl_url:
                return {"status": "pending", "etag": "", "release": None}

            rel = {
                "version": tag,
                "release_url": html_url,
                "download_url": dl_url,
                "download_size": dl_size,
                "sha256_url": sha256_url,
                "notes": notes,
            }
            return {"status": "ok", "etag": new_etag, "release": rel}
    except Exception as e:
        print(f"[Updater Warning] Check failed: {e}")

    return {
        "status": "error",
        "etag": clean_etag,
        "release": dict(cached_release) if isinstance(cached_release, dict) else None,
    }


def fetch_latest_release(
    timeout: float = 6.0,
    current_version: str = None,
    require_asset_ready: bool = False,
    etag: str = "",
    cached_release: Optional[Dict] = None,
) -> Optional[Dict]:
    """Compatibility wrapper returning the release dict (or None) via ETag-conditional API check."""
    res = fetch_latest_release_conditional(
        timeout=timeout,
        etag=etag,
        cached_release=cached_release,
        require_asset_ready=require_asset_ready,
    )
    return res.get("release")


class UpdateCheckWorker(QThread):
    """
    Background worker checking GitHub Releases every 30-60 minutes using ETag / If-None-Match.
    Never blocks UI or forcefully terminates the running application.
    """
    update_available = Signal(dict, bool)  # release_info, is_manual
    update_required = Signal(dict)         # Legacy signal alias
    etag_updated = Signal(str, object)     # new_etag, cached_release_dict_or_none
    check_completed = Signal(bool, bool)   # has_update, is_manual

    def __init__(
        self,
        current_version: str,
        timeout: float = 6.0,
        require_asset_ready: bool = True,
        etag: str = "",
        cached_release: Optional[Dict] = None,
        manual: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self.current_version = current_version
        self.timeout = timeout
        self.require_asset_ready = require_asset_ready
        self.etag = (etag or "").strip()
        self.cached_release = dict(cached_release) if isinstance(cached_release, dict) else None
        self.manual = bool(manual)

    def run(self):
        res = fetch_latest_release_conditional(
            timeout=self.timeout,
            etag=self.etag,
            cached_release=self.cached_release,
            require_asset_ready=self.require_asset_ready,
        )
        new_etag = res.get("etag") or ""
        info = res.get("release")
        if res.get("status") == "ok":
            self.etag_updated.emit(new_etag, info)

        if info and is_newer_version(info.get("version", ""), self.current_version):
            self.update_available.emit(info, self.manual)
            self.update_required.emit(info)
            self.check_completed.emit(True, self.manual)
        else:
            self.check_completed.emit(False, self.manual)


class UpdateDownloadWorker(QThread):
    """
    Streams the new LyricNow.exe into a staged file and verifies both Windows PE header
    and SHA-256 integrity checksum against SHA256SUMS.txt before emitting finished_ok.
    """
    progress = Signal(int, int)
    verifying = Signal()
    finished_ok = Signal(str, str)  # dest_path, verified_sha256
    failed = Signal(str)

    def __init__(
        self,
        download_url: str,
        dest_path: str,
        sha256_url: str = "",
        expected_sha256: str = "",
        app_lang: str = "vi",
        parent=None,
    ):
        super().__init__(parent)
        self.download_url = download_url
        self.dest_path = dest_path
        self.sha256_url = (sha256_url or "").strip()
        self.expected_sha256 = (expected_sha256 or "").strip().lower()
        self.app_lang = app_lang or "vi"
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _safe_remove_staged(self):
        try:
            if self.dest_path and os.path.exists(self.dest_path):
                os.remove(self.dest_path)
        except Exception:
            pass

    def run(self):
        try:
            with requests.get(
                self.download_url,
                headers={"User-Agent": "LyricNow-Updater/1.3"},
                stream=True,
                timeout=20,
                allow_redirects=True,
            ) as resp:
                if resp.status_code != 200:
                    self.failed.emit(f"HTTP {resp.status_code}")
                    return
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                with open(self.dest_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=65536):
                        if self._cancelled:
                            self._safe_remove_staged()
                            return
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            self.progress.emit(downloaded, total)

            # Verify valid Windows PE executable (> 5 MB and starts with MZ)
            if not os.path.exists(self.dest_path) or os.path.getsize(self.dest_path) < 5 * 1024 * 1024:
                self._safe_remove_staged()
                self.failed.emit("Downloaded file is incomplete or too small.")
                return
            with open(self.dest_path, "rb") as vf:
                if vf.read(2) != b"MZ":
                    self._safe_remove_staged()
                    self.failed.emit("Downloaded file is not a valid Windows executable.")
                    return

            # Mandatory SHA-256 verification whenever expected_sha256 or SHA256SUMS.txt URL is provided
            self.verifying.emit()
            expected = self.expected_sha256
            if not expected and self.sha256_url:
                expected = fetch_expected_sha256(self.sha256_url, target_filename="LyricNow.exe") or ""

            actual_sha = compute_file_sha256(self.dest_path)
            if expected:
                if actual_sha != expected:
                    self._safe_remove_staged()
                    self.failed.emit(tr(self.app_lang, "upd_sha_failed"))
                    return
            elif self.sha256_url:
                # Release published a checksum file URL but it could not be fetched/parsed -> fail closed
                self._safe_remove_staged()
                self.failed.emit(tr(self.app_lang, "upd_sha_failed"))
                return

            self.finished_ok.emit(self.dest_path, actual_sha)
        except Exception as e:
            self._safe_remove_staged()
            self.failed.emit(str(e))


def apply_windows_self_update(
    new_exe_path: str,
    current_exe_path: str,
    relaunch: bool = True,
) -> bool:
    """
    Clean native Windows NTFS in-place executable rename-swap WITHOUT cmd.exe or .bat files
    (avoids Windows Defender batch-dropper false positives).
    Atomically renames running .exe -> .old, moves verified new .exe into place with rollback
    safety, and optionally relaunches the updated executable with scrubbed PyInstaller env.
    When relaunch=False ('Apply on Exit'), swaps silently so the next launch runs the new build.
    """
    try:
        cur_p = os.path.abspath(current_exe_path)
        new_p = os.path.abspath(new_exe_path)
        if not os.path.isfile(new_p) or not os.path.isfile(cur_p):
            return False
        old_p = cur_p + ".old"
        exe_dir = os.path.dirname(cur_p)

        if os.path.exists(old_p):
            try:
                os.remove(old_p)
            except Exception:
                old_p = cur_p + f".old.{os.getpid()}"

        os.rename(cur_p, old_p)
        try:
            os.replace(new_p, cur_p)
        except Exception:
            if not os.path.exists(cur_p) and os.path.exists(old_p):
                os.rename(old_p, cur_p)
            raise

        if not relaunch:
            return True

        # Launch freshly swapped LyricNow.exe directly with completely scrubbed PyInstaller/Qt env!
        clean_env = os.environ.copy()
        drop_exact = {
            "_MEIPASS", "_MEIPASS2", "PYTHONHOME", "PYTHONPATH",
            "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "TCL_LIBRARY", "TK_LIBRARY",
        }
        for k in list(clean_env.keys()):
            ku = k.upper()
            if ku.startswith("_PYI_") or ku.startswith("_MEIPASS") or ku in drop_exact:
                clean_env.pop(k, None)

        meipass_dir = os.path.normcase(os.path.abspath(getattr(sys, "_MEIPASS", "") or ""))
        for path_key in list(clean_env.keys()):
            if path_key.upper() == "PATH":
                parts = clean_env[path_key].split(os.pathsep)
                filtered = []
                for p in parts:
                    np = os.path.normcase(os.path.abspath(p)) if p.strip() else ""
                    if not p.strip():
                        continue
                    if meipass_dir and np.startswith(meipass_dir):
                        continue
                    if "\\_mei" in np or "/_mei" in np:
                        continue
                    filtered.append(p)
                clean_env[path_key] = os.pathsep.join(filtered)

        clean_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        new_grp = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
        launched = False
        for flags in (new_grp | breakaway, new_grp):
            try:
                subprocess.Popen(
                    [cur_p],
                    cwd=exe_dir,
                    env=clean_env,
                    close_fds=True,
                    creationflags=flags,
                )
                launched = True
                break
            except Exception:
                continue
        if not launched:
            if hasattr(os, "startfile"):
                os.startfile(cur_p)
            else:
                subprocess.Popen([cur_p], cwd=exe_dir, env=clean_env, close_fds=True)
        return True
    except Exception as e:
        print(f"[Updater Error] Clean self-update swap failed: {e}")
        return False


class UpdateAvailableDialog(QDialog):
    """
    Graceful, non-destructive update notification dialog supporting:
    - Update Now (SHA-256 verified download + NTFS rename-swap + relaunch)
    - Apply on Exit (SHA-256 verified background staging, swapped cleanly on exit)
    - Later (keeps running uninterrupted without shutting down the current session)
    """
    applied_now = Signal()
    staged_for_exit = Signal(str)

    def __init__(self, current_version: str, release_info: dict, app_lang: str = "vi", parent=None):
        super().__init__(parent)
        self.current_version = current_version
        self.app_lang = app_lang or "vi"
        self.release_info = release_info or {}
        self.latest_version = self.release_info.get("version", "")
        self.release_url = self.release_info.get("release_url") or GITHUB_WEB_LATEST
        self.download_url = self.release_info.get("download_url") or ""
        self.sha256_url = self.release_info.get("sha256_url") or ""
        self.notes = (self.release_info.get("notes") or "").strip()
        self.download_worker = None
        self.update_applied = False
        self.staged_exit_path = ""
        self.action_taken = "later"  # "applied_now" | "apply_on_exit" | "later"
        self._download_mode = "now"  # "now" | "on_exit"

        self.setWindowTitle(tr(self.app_lang, "upd_avail_title", ver=self.latest_version))
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setModal(False)
        self.setFixedSize(520, 425)
        self._build_ui()

    def _build_ui(self):
        self.setStyleSheet("""
            QDialog {
                background-color: #0f172a;
                color: #f1f5f9;
                font-family: 'Segoe UI', 'Yu Gothic UI', 'Malgun Gothic', 'Microsoft YaHei UI', sans-serif;
            }
            #HeaderCard {
                background-color: rgba(56, 189, 248, 0.12);
                border: 1px solid rgba(56, 189, 248, 0.35);
                border-radius: 10px;
            }
            #TitleLabel { font-size: 16px; font-weight: bold; color: #ffffff; }
            #SubLabel { font-size: 12px; color: #cbd5e1; }
            #VerBadgeOld {
                background-color: rgba(148, 163, 184, 0.18);
                border: 1px solid rgba(148, 163, 184, 0.40);
                color: #e2e8f0;
                border-radius: 6px; padding: 4px 10px; font-size: 12px; font-weight: bold;
            }
            #VerBadgeNew {
                background-color: rgba(56, 189, 248, 0.22);
                border: 1px solid rgba(56, 189, 248, 0.55);
                color: #7dd3fc;
                border-radius: 6px; padding: 4px 10px; font-size: 12px; font-weight: bold;
            }
            QTextEdit {
                background-color: rgba(15, 23, 42, 0.85);
                border: 1px solid rgba(255, 255, 255, 0.14);
                border-radius: 8px; color: #e2e8f0; padding: 8px; font-size: 12px;
            }
            QProgressBar {
                background-color: rgba(255, 255, 255, 0.10);
                border: none; border-radius: 5px; height: 10px;
                text-align: center; color: #ffffff; font-size: 10px;
            }
            QProgressBar::chunk { background-color: #38bdf8; border-radius: 5px; }
            #PrimaryUpdateBtn {
                background-color: #38bdf8; color: #09090b; border: none;
                border-radius: 8px; padding: 9px 14px; font-size: 12px; font-weight: bold;
            }
            #PrimaryUpdateBtn:hover { background-color: #7dd3fc; }
            #PrimaryUpdateBtn:disabled { background-color: rgba(56, 189, 248, 0.40); color: rgba(9, 9, 11, 0.65); }
            #SecondaryBtn {
                background-color: rgba(255, 255, 255, 0.10); color: #f1f5f9;
                border: 1px solid rgba(255, 255, 255, 0.18);
                border-radius: 8px; padding: 8px 12px; font-size: 12px; font-weight: 600;
            }
            #SecondaryBtn:hover { background-color: rgba(255, 255, 255, 0.18); }
            #SecondaryBtn:disabled { color: #64748b; }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(11)

        header = QFrame()
        header.setObjectName("HeaderCard")
        h_lay = QHBoxLayout(header)
        h_lay.setContentsMargins(14, 12, 14, 12)
        h_lay.setSpacing(12)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(IconFactory.create_pixmap("arrow_up", "#38bdf8", 32))
        icon_lbl.setFixedSize(34, 34)
        h_lay.addWidget(icon_lbl)

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        lbl_title = QLabel(tr(self.app_lang, "upd_avail_heading"))
        lbl_title.setObjectName("TitleLabel")
        lbl_sub = QLabel(tr(self.app_lang, "upd_avail_sub"))
        lbl_sub.setObjectName("SubLabel")
        lbl_sub.setWordWrap(True)
        text_col.addWidget(lbl_title)
        text_col.addWidget(lbl_sub)
        h_lay.addLayout(text_col, stretch=1)
        layout.addWidget(header)

        ver_row = QHBoxLayout()
        ver_row.setSpacing(10)
        lbl_old = QLabel(tr(self.app_lang, "upd_cur_ver", ver=self.current_version))
        lbl_old.setObjectName("VerBadgeOld")
        lbl_arrow = QLabel("->")
        lbl_arrow.setStyleSheet("color: #94a3b8; font-weight: bold; font-size: 13px;")
        lbl_new = QLabel(tr(self.app_lang, "upd_new_ver", ver=self.latest_version))
        lbl_new.setObjectName("VerBadgeNew")
        ver_row.addWidget(lbl_old)
        ver_row.addWidget(lbl_arrow)
        ver_row.addWidget(lbl_new)
        ver_row.addStretch(1)

        self.btn_open_web = QPushButton(tr(self.app_lang, "upd_btn_github"))
        self.btn_open_web.setObjectName("SecondaryBtn")
        self.btn_open_web.setIcon(IconFactory.create_icon("external_link", "#f1f5f9", 11))
        self.btn_open_web.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_open_web.clicked.connect(self._open_release_page)
        ver_row.addWidget(self.btn_open_web)
        layout.addLayout(ver_row)

        lbl_notes_hdr = QLabel(tr(self.app_lang, "upd_notes_hdr"))
        lbl_notes_hdr.setStyleSheet("font-size: 12px; font-weight: bold; color: #cbd5e1;")
        layout.addWidget(lbl_notes_hdr)

        self.txt_notes = QTextEdit()
        self.txt_notes.setReadOnly(True)
        default_notes = f"LyricNow {self.latest_version} — GitHub Releases."
        self.txt_notes.setPlainText(self.notes if self.notes else default_notes)
        layout.addWidget(self.txt_notes, stretch=1)

        self.lbl_status = QLabel("")
        self.lbl_status.setStyleSheet("font-size: 11px; color: #94a3b8;")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setVisible(False)
        layout.addWidget(self.lbl_status)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        layout.addWidget(self.progress_bar)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        can_auto = bool(getattr(sys, "frozen", False) and self.download_url)
        self.btn_update = QPushButton(tr(self.app_lang, "upd_btn_now" if can_auto else "upd_btn_web"))
        self.btn_update.setObjectName("PrimaryUpdateBtn")
        self.btn_update.setIcon(IconFactory.create_icon("download", "#09090b", 13))
        self.btn_update.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_update.clicked.connect(lambda: self._on_update_clicked(mode="now"))

        self.btn_on_exit = QPushButton(tr(self.app_lang, "upd_btn_on_exit"))
        self.btn_on_exit.setObjectName("SecondaryBtn")
        self.btn_on_exit.setIcon(IconFactory.create_icon("clock", "#7dd3fc", 12))
        self.btn_on_exit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_on_exit.setVisible(can_auto)
        self.btn_on_exit.clicked.connect(lambda: self._on_update_clicked(mode="on_exit"))

        self.btn_later = QPushButton(tr(self.app_lang, "upd_btn_later"))
        self.btn_later.setObjectName("SecondaryBtn")
        self.btn_later.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_later.clicked.connect(self._on_later_clicked)
        self.btn_exit = self.btn_later  # Compatibility alias

        btn_row.addWidget(self.btn_update, stretch=1)
        if can_auto:
            btn_row.addWidget(self.btn_on_exit)
        btn_row.addWidget(self.btn_later)
        layout.addLayout(btn_row)

    def _open_release_page(self):
        webbrowser.open(self.release_url)

    def _on_later_clicked(self):
        self.action_taken = "later"
        self.reject()

    def _on_update_clicked(self, mode: str = "now"):
        if getattr(sys, "frozen", False) and self.download_url:
            self._download_mode = mode
            self._start_auto_download()
        else:
            self._open_release_page()
            self.lbl_status.setText(self.release_url)
            self.lbl_status.setVisible(True)

    def _start_auto_download(self):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        staged_path = os.path.join(exe_dir, "LyricNow_update.exe")
        self.btn_update.setEnabled(False)
        self.btn_on_exit.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setText(f"LyricNow {self.latest_version}...")
        self.lbl_status.setVisible(True)

        self.download_worker = UpdateDownloadWorker(
            self.download_url,
            staged_path,
            sha256_url=self.sha256_url,
            app_lang=self.app_lang,
            parent=self,
        )
        self.download_worker.progress.connect(self._on_dl_progress)
        self.download_worker.verifying.connect(self._on_dl_verifying)
        self.download_worker.finished_ok.connect(self._on_dl_finished)
        self.download_worker.failed.connect(self._on_dl_failed)
        self.download_worker.start()

    def _on_dl_progress(self, done: int, total: int):
        if total > 0:
            pct = int(min(100, round((done / total) * 100)))
            self.progress_bar.setValue(pct)
            self.lbl_status.setText(
                f"LyricNow {self.latest_version}: {done / (1024*1024):.1f} / {total / (1024*1024):.1f} MB ({pct}%)"
            )
        else:
            self.lbl_status.setText(f"LyricNow {self.latest_version}: {done / (1024*1024):.1f} MB...")

    def _on_dl_verifying(self):
        self.progress_bar.setValue(100)
        self.lbl_status.setText(tr(self.app_lang, "upd_sha_verifying"))

    def _on_dl_finished(self, staged_path: str, _sha256: str):
        self.progress_bar.setValue(100)
        if self._download_mode == "on_exit":
            self.staged_exit_path = staged_path
            self.action_taken = "apply_on_exit"
            self.lbl_status.setText(tr(self.app_lang, "upd_staged_ok"))
            self.staged_for_exit.emit(staged_path)
            self.accept()
            return

        ok = apply_windows_self_update(staged_path, sys.executable, relaunch=True)
        if ok:
            self.update_applied = True
            self.action_taken = "applied_now"
            self.applied_now.emit()
            self.accept()
        else:
            self.btn_update.setEnabled(True)
            self.btn_on_exit.setEnabled(True)
            self.lbl_status.setText("Self-update swap failed. Please open GitHub to download manually.")

    def _on_dl_failed(self, err_msg: str):
        self.btn_update.setEnabled(True)
        self.btn_on_exit.setEnabled(True)
        self.lbl_status.setText(str(err_msg))

    def closeEvent(self, event):
        if self.download_worker and self.download_worker.isRunning():
            self.download_worker.cancel()
            self.download_worker.wait(400)
        super().closeEvent(event)


# Backward-compatible class alias
MandatoryUpdateDialog = UpdateAvailableDialog
