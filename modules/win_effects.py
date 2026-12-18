import ctypes
from ctypes import wintypes
import os
import sys
from typing import Dict, Optional, Tuple


# Win32 constants for DWM Acrylic, Click-Through (Ghost mode), and Fullscreen detection
_WCA_ACCENT_POLICY = 19
_ACCENT_DISABLED = 0
_ACCENT_ENABLE_BLURBEHIND = 3
_ACCENT_ENABLE_ACRYLICBLURBEHIND = 4

_DWMWA_WINDOW_CORNER_PREFERENCE = 33
_DWMWCP_DONOTROUND = 1
_DWMWCP_ROUND = 2

_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_LAYERED = 0x00080000
_MONITOR_DEFAULTTONEAREST = 2

_IGNORED_FULLSCREEN_CLASSES = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "applicationframewindow",
    "multitaskingviewframe",
}


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def pack_abgr_color(rgb: Tuple[int, int, int], alpha: float) -> int:
    """
    Packs an (R, G, B) tuple (0..255) and alpha (0.0..1.0) into Windows DWM's 32-bit
    0xAABBGGRR unsigned integer format used by ACCENT_POLICY.GradientColor.
    """
    r = max(0, min(255, int(rgb[0])))
    g = max(0, min(255, int(rgb[1])))
    b = max(0, min(255, int(rgb[2])))
    # Acrylic requires non-zero alpha (minimum 1) on Windows 10/11 to stay active without black artifacts
    a = max(1, min(255, int(round(max(0.0, min(1.0, float(alpha))) * 255.0))))
    return ((a & 0xFF) << 24) | ((b & 0xFF) << 16) | ((g & 0xFF) << 8) | (r & 0xFF)


def apply_acrylic_blur(
    hwnd: int,
    enabled: bool = True,
    tint_rgb: Tuple[int, int, int] = (15, 23, 42),
    tint_alpha: float = 0.58,
    rounded: bool = True,
) -> bool:
    """
    Applies real Windows 10/11 DWM Acrylic blur (SetWindowCompositionAttribute /
    ACCENT_ENABLE_ACRYLICBLURBEHIND) with configurable dark tint opacity (typically 0.50..0.65)
    and Windows 11 native rounded corners. Falls back safely to False on non-Windows/offscreen.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        set_wca = getattr(user32, "SetWindowCompositionAttribute", None)
        if set_wca is None:
            return False

        # Request Windows 11 native rounded corners on the DWM composition backdrop
        try:
            dwmapi = ctypes.windll.dwmapi
            pref = ctypes.c_int(_DWMWCP_ROUND if rounded else _DWMWCP_DONOTROUND)
            dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd),
                ctypes.c_uint(_DWMWA_WINDOW_CORNER_PREFERENCE),
                ctypes.byref(pref),
                ctypes.sizeof(pref),
            )
        except Exception:
            pass

        policy = _ACCENT_POLICY()
        if enabled:
            policy.AccentState = _ACCENT_ENABLE_ACRYLICBLURBEHIND
            policy.AccentFlags = 2  # Draw background tint cleanly across window rect
            policy.GradientColor = pack_abgr_color(tint_rgb, tint_alpha)
        else:
            policy.AccentState = _ACCENT_DISABLED
            policy.AccentFlags = 0
            policy.GradientColor = 0
        policy.AnimationId = 0

        data = _WINDOWCOMPOSITIONATTRIBDATA()
        data.Attribute = _WCA_ACCENT_POLICY
        data.Data = ctypes.addressof(policy)
        data.SizeOfData = ctypes.sizeof(policy)

        ok = bool(set_wca(wintypes.HWND(hwnd), ctypes.byref(data)))
        if (not ok) and enabled:
            # Graceful fallback to standard BlurBehind on older Windows 10 releases
            policy.AccentState = _ACCENT_ENABLE_BLURBEHIND
            ok = bool(set_wca(wintypes.HWND(hwnd), ctypes.byref(data)))
        return ok
    except Exception:
        return False


def set_click_through(hwnd: int, enabled: bool) -> bool:
    """
    Toggles Ghost Mode click-through on a top-level Win32 window via WS_EX_TRANSPARENT
    while preserving WS_EX_LAYERED so translucent rendering stays intact.
    """
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32
        ex_style = int(user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        if enabled:
            new_style = ex_style | _WS_EX_LAYERED | _WS_EX_TRANSPARENT
        else:
            new_style = ex_style & (~_WS_EX_TRANSPARENT)
        if new_style != ex_style:
            user32.SetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE, new_style)
        return True
    except Exception:
        return False


def is_click_through_enabled(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        ex_style = int(ctypes.windll.user32.GetWindowLongW(wintypes.HWND(hwnd), _GWL_EXSTYLE))
        return bool(ex_style & _WS_EX_TRANSPARENT)
    except Exception:
        return False


def rect_covers_monitor(
    win_rect: Tuple[int, int, int, int],
    mon_rect: Tuple[int, int, int, int],
    tolerance_px: int = 2,
) -> bool:
    """Pure, unit-testable geometric check: True if win_rect covers the full monitor rect."""
    wl, wt, wr, wb = win_rect
    ml, mt, mr, mb = mon_rect
    if (wr - wl) <= 0 or (wb - wt) <= 0 or (mr - ml) <= 0 or (mb - mt) <= 0:
        return False
    return (
        wl <= ml + tolerance_px
        and wt <= mt + tolerance_px
        and wr >= mr - tolerance_px
        and wb >= mb - tolerance_px
    )


def is_other_app_fullscreen(own_hwnd: int = 0) -> bool:
    """
    Returns True if a foreground window belonging to ANOTHER process (game, video player,
    fullscreen browser video, presentation) currently covers the entire monitor.
    Ignores Windows desktop shell windows (Progman/WorkerW/Shell_TrayWnd) and LyricNow itself.
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        fg = user32.GetForegroundWindow()
        if not fg:
            return False
        fg_int = int(fg)
        if own_hwnd and fg_int == int(own_hwnd):
            return False
        if not user32.IsWindowVisible(fg):
            return False

        # Ignore any window owned by LyricNow's own process (Settings, Search, Playlist, WrongLyrics...)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if pid.value == os.getpid():
            return False

        # Ignore Windows desktop & taskbar shell classes
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(fg, cls_buf, 128)
        if cls_buf.value.strip().lower() in _IGNORED_FULLSCREEN_CLASSES:
            return False

        win_rc = wintypes.RECT()
        if not user32.GetWindowRect(fg, ctypes.byref(win_rc)):
            return False

        mon = user32.MonitorFromWindow(fg, _MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False

        return rect_covers_monitor(
            (win_rc.left, win_rc.top, win_rc.right, win_rc.bottom),
            (mi.rcMonitor.left, mi.rcMonitor.top, mi.rcMonitor.right, mi.rcMonitor.bottom),
        )
    except Exception:
        return False


# ---------------------------------------------------------
# Phase 4: Per-Monitor DPI v2, Start with Windows & Per-Monitor Geometry
# ---------------------------------------------------------
_RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def enable_per_monitor_dpi_awareness() -> bool:
    """
    Enables Windows 10/11 Per-Monitor DPI Awareness v2 BEFORE QApplication initializes so
    moving the overlay across displays with different scaling (e.g. 100% <-> 150%/200%)
    stays crisp without blurry bitmap scaling.
    """
    if sys.platform != "win32":
        return False
    try:
        user32 = ctypes.windll.user32
        set_ctx = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if set_ctx is not None:
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = (DPI_AWARENESS_CONTEXT)-4
            set_ctx.argtypes = [ctypes.c_void_p]
            set_ctx.restype = wintypes.BOOL
            if set_ctx(ctypes.c_void_p(-4)):
                return True
    except Exception:
        pass
    try:
        # Fallback for older Windows 8.1/10 builds: PROCESS_PER_MONITOR_DPI_AWARE = 2
        shcore = ctypes.windll.shcore
        hr = int(shcore.SetProcessDpiAwareness(2))
        return hr in (0, -2147024891)  # S_OK or E_ACCESSDENIED (already set via manifest)
    except Exception:
        return False


def build_startup_command(
    executable: Optional[str] = None,
    script_path: Optional[str] = None,
    frozen: Optional[bool] = None,
) -> str:
    """Pure, unit-testable builder for the HKCU Run startup command line."""
    is_frozen = getattr(sys, "frozen", False) if frozen is None else bool(frozen)
    exe = os.path.abspath(executable or sys.executable)
    if is_frozen:
        return f'"{exe}"'
    # Prefer pythonw.exe next to python.exe when running from source to avoid a console window
    if exe.lower().endswith("python.exe"):
        candidate_w = exe[:-10] + "pythonw.exe"
        if os.path.isfile(candidate_w):
            exe = candidate_w
    scr = os.path.abspath(script_path or os.path.join(os.path.dirname(os.path.dirname(__file__)), "app.py"))
    return f'"{exe}" "{scr}"'


def set_windows_startup(
    enabled: bool,
    app_name: str = "LyricNow",
    command: Optional[str] = None,
) -> bool:
    """Enables or disables launching LyricNow on Windows sign-in via HKCU\\...\\Run (no admin needed)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = command or build_startup_command()
                winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, app_name)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        print(f"[WinStartup Error] Could not update startup registry: {e}")
        return False


def is_windows_startup_enabled(app_name: str = "LyricNow") -> bool:
    """Returns True if LyricNow is currently registered under HKCU\\...\\Run."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_REG_PATH, 0, winreg.KEY_QUERY_VALUE) as key:
            val, _ = winreg.QueryValueEx(key, app_name)
            return bool(str(val or "").strip())
    except FileNotFoundError:
        return False
    except Exception:
        return False


def make_monitor_key(name: str, geom: Tuple[int, int, int, int]) -> str:
    """Creates a stable, human-readable monitor key from screen name and geometry (x, y, w, h)."""
    clean_name = "".join(ch for ch in (name or "PRIMARY").strip() if ch.isalnum() or ch in ("_", "-")) or "PRIMARY"
    x, y, w, h = (int(geom[0]), int(geom[1]), int(geom[2]), int(geom[3]))
    return f"{clean_name}|{x},{y}|{w}x{h}"


def clamp_rect_to_bounds(
    rect: Tuple[int, int, int, int],
    bounds: Tuple[int, int, int, int],
    min_w: int = 280,
    min_h: int = 68,
) -> Tuple[int, int, int, int]:
    """
    Clamps (x, y, w, h) safely inside monitor available bounds (bx, by, bw, bh) so
    the overlay never ends up off-screen after monitor disconnect or DPI changes.
    """
    x, y, w, h = (int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3]))
    bx, by, bw, bh = (int(bounds[0]), int(bounds[1]), max(min_w, int(bounds[2])), max(min_h, int(bounds[3])))
    cw = max(min_w, min(bw, w))
    ch = max(min_h, min(bh, h))
    cx = max(bx, min(bx + bw - cw, x))
    cy = max(by, min(by + bh - ch, y))
    return (cx, cy, cw, ch)


def save_monitor_geometry(
    store: Optional[Dict],
    monitor_key: str,
    mode: int,
    rect: Tuple[int, int, int, int],
    max_monitors: int = 12,
) -> Dict:
    """Returns a new per-monitor geometry store recording (x, y, w, h) for (monitor_key, mode)."""
    out = dict(store) if isinstance(store, dict) else {}
    if not monitor_key:
        return out
    entry = dict(out.get(monitor_key) or {}) if isinstance(out.get(monitor_key), dict) else {}
    entry[f"mode_{int(mode)}"] = {
        "x": int(rect[0]),
        "y": int(rect[1]),
        "w": int(rect[2]),
        "h": int(rect[3]),
    }
    out[monitor_key] = entry
    if len(out) > max_monitors:
        for old_k in list(out.keys())[:-max_monitors]:
            out.pop(old_k, None)
    return out


def load_monitor_geometry(
    store: Optional[Dict],
    monitor_key: str,
    mode: int,
    bounds: Tuple[int, int, int, int],
    min_w: int = 280,
    min_h: int = 68,
) -> Optional[Tuple[int, int, int, int]]:
    """
    Loads saved (x, y, w, h) for (monitor_key, mode) and clamps it safely inside bounds.
    Falls back to matching monitor name prefix if screen resolution/scaling shifted slightly.
    """
    if not isinstance(store, dict) or not monitor_key:
        return None
    mode_key = f"mode_{int(mode)}"
    mon_entry = store.get(monitor_key)
    if not isinstance(mon_entry, dict) or mode_key not in mon_entry:
        # Fallback: same monitor name prefix (e.g. DPI scale changed from 125% to 150%)
        prefix = monitor_key.split("|", 1)[0] + "|"
        for k, v in store.items():
            if isinstance(k, str) and k.startswith(prefix) and isinstance(v, dict) and mode_key in v:
                mon_entry = v
                break
    if not isinstance(mon_entry, dict) or mode_key not in mon_entry:
        return None
    raw = mon_entry.get(mode_key)
    if not isinstance(raw, dict):
        return None
    try:
        rx = int(raw["x"])
        ry = int(raw["y"])
        rw = int(raw["w"])
        rh = int(raw["h"])
    except Exception:
        return None
    return clamp_rect_to_bounds((rx, ry, rw, rh), bounds, min_w=min_w, min_h=min_h)

