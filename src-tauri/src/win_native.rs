use serde::{Deserialize, Serialize};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tokio::sync::mpsc;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioDeviceInfo {
    pub id: String,
    pub name: String,
    pub is_default: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AudioStateSnapshot {
    pub volume_percent: u32,
    pub muted: bool,
    pub default_device_id: String,
    pub default_device_name: String,
    pub devices: Vec<AudioDeviceInfo>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BtBatteryInfo {
    pub name: String,
    pub percent: u32,
    pub connected: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonitorWorkArea {
    pub id: String,
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HotkeyAction {
    OffsetMinus50,
    OffsetPlus50,
    OffsetReset,
    ToggleGhostMode,
}

#[cfg(windows)]
mod imp {
    use super::*;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use windows::core::{GUID, HRESULT, HSTRING, Interface, PCWSTR};
    use windows::Win32::Devices::DeviceAndDriverInstallation::{
        SetupDiDestroyDeviceInfoList, SetupDiEnumDeviceInfo, SetupDiGetClassDevsW,
        SetupDiGetDevicePropertyW, DIGCF_ALLCLASSES, DIGCF_PRESENT, SP_DEVINFO_DATA,
    };
    use windows::Win32::Devices::FunctionDiscovery::PKEY_Device_FriendlyName;
    use windows::Win32::Devices::Properties::{
        DEVPROPTYPE, DEVPROP_TYPE_BYTE, DEVPROP_TYPE_STRING, DEVPROP_TYPE_UINT32, DEVPROPKEY,
    };
    use windows::Win32::Foundation::{BOOL, HWND, RECT};
    use windows::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMWA_EXCLUDED_FROM_PEEK, DWMWA_WINDOW_CORNER_PREFERENCE,
        DWM_WINDOW_CORNER_PREFERENCE,
    };
    use windows::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTONEAREST,
    };
    use windows::Win32::Media::Audio::Endpoints::IAudioEndpointVolume;
    use windows::Win32::Media::Audio::{
        eCommunications, eConsole, eMultimedia, eRender, IMMDeviceEnumerator, MMDeviceEnumerator,
        DEVICE_STATE_ACTIVE,
    };
    use windows::Win32::System::Com::StructuredStorage::PropVariantToStringAlloc;
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoTaskMemFree, CoUninitialize, CLSCTX_ALL,
        COINIT_MULTITHREADED, STGM_READ,
    };
    use windows::Win32::System::Registry::{
        RegCloseKey, RegDeleteValueW, RegOpenKeyExW, RegQueryValueExW, RegSetValueExW, HKEY,
        HKEY_CURRENT_USER, KEY_READ, KEY_WRITE, REG_SZ,
    };
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        GetAsyncKeyState, RegisterHotKey, UnregisterHotKey, HOT_KEY_MODIFIERS, MOD_ALT,
        MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, VK_DOWN, VK_G, VK_LEFT, VK_LWIN, VK_MENU, VK_RIGHT,
        VK_RWIN,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        GetClassNameW, GetForegroundWindow, GetWindowLongPtrW, GetWindowRect, IsIconic,
        IsWindowVisible, PeekMessageW, SetWindowLongPtrW, SetWindowPos, GWL_EXSTYLE, GWL_STYLE,
        MSG, PM_REMOVE, SWP_FRAMECHANGED, SWP_NOACTIVATE, SWP_NOMOVE, SWP_NOSIZE, SWP_NOZORDER,
        WM_HOTKEY, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_THICKFRAME,
    };

    #[repr(C)]
    struct AccentPolicy {
        accent_state: u32,
        accent_flags: u32,
        gradient_color: u32,
        animation_id: u32,
    }

    #[repr(C)]
    struct WindowCompositionAttribData {
        attrib: u32,
        pv_data: *mut std::ffi::c_void,
        cb_data: usize,
    }

    type SetWindowCompositionAttributeFn =
        unsafe extern "system" fn(HWND, *mut WindowCompositionAttribData) -> BOOL;

    #[link(name = "kernel32")]
    extern "system" {
        fn GetModuleHandleA(lpModuleName: *const u8) -> *mut std::ffi::c_void;
        fn GetProcAddress(
            hModule: *mut std::ffi::c_void,
            lpProcName: *const u8,
        ) -> *mut std::ffi::c_void;
    }

    pub fn apply_window_acrylic(hwnd_raw: isize, enabled: bool, tint_alpha: f64, rgb: (u8, u8, u8)) {
        let hwnd = HWND(hwnd_raw as *mut _);
        unsafe {
            // Win11 rounded corners (DWMWCP_ROUND = 2)
            let pref = DWM_WINDOW_CORNER_PREFERENCE(2);
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_WINDOW_CORNER_PREFERENCE,
                &pref as *const _ as *const _,
                std::mem::size_of::<DWM_WINDOW_CORNER_PREFERENCE>() as u32,
            );

            // Prevent Windows Alt+Tab Aero Peek from turning the floating overlay invisible while switching apps!
            let exclude_peek = BOOL(1);
            let _ = DwmSetWindowAttribute(
                hwnd,
                DWMWA_EXCLUDED_FROM_PEEK,
                &exclude_peek as *const _ as *const _,
                std::mem::size_of::<BOOL>() as u32,
            );

            let user32 = GetModuleHandleA(b"user32.dll\0".as_ptr());
            if user32.is_null() {
                return;
            }
            let proc_ptr = GetProcAddress(user32, b"SetWindowCompositionAttribute\0".as_ptr());
            if proc_ptr.is_null() {
                return;
            }
            let set_wca: SetWindowCompositionAttributeFn = std::mem::transmute(proc_ptr);

            // ACCENT_ENABLE_ACRYLICBLURBEHIND = 4, ACCENT_DISABLED = 0
            let alpha = ((tint_alpha.clamp(0.15, 0.92) * 255.0).round() as u32) & 0xFF;
            let (r, g, b) = (rgb.0 as u32, rgb.1 as u32, rgb.2 as u32);
            // ABGR byte order
            let abgr = (alpha << 24) | (b << 16) | (g << 8) | r;

            let mut policy = AccentPolicy {
                accent_state: if enabled { 4 } else { 0 },
                accent_flags: if enabled { 2 } else { 0 },
                gradient_color: if enabled { abgr } else { 0 },
                animation_id: 0,
            };
            let mut data = WindowCompositionAttribData {
                attrib: 19, // WCA_ACCENT_POLICY
                pv_data: &mut policy as *mut _ as *mut std::ffi::c_void,
                cb_data: std::mem::size_of::<AccentPolicy>(),
            };
            let _ = set_wca(hwnd, &mut data);
        }
    }

    pub fn set_click_through(hwnd_raw: isize, enabled: bool) {
        let hwnd = HWND(hwnd_raw as *mut _);
        unsafe {
            let ex = GetWindowLongPtrW(hwnd, GWL_EXSTYLE);
            let new_ex = if enabled {
                ex | (WS_EX_TRANSPARENT.0 as isize) | (WS_EX_LAYERED.0 as isize)
            } else {
                ex & !(WS_EX_TRANSPARENT.0 as isize)
            };
            if new_ex != ex {
                let _ = SetWindowLongPtrW(hwnd, GWL_EXSTYLE, new_ex);
                let _ = SetWindowPos(
                    hwnd,
                    HWND(std::ptr::null_mut()),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                );
            }
        }
    }

    /// Returns true ONLY when a genuine fullscreen app (game, YouTube F11/fullscreen, video player)
    /// occupies the SAME monitor as LyricOverlay. Strictly ignores Windows Alt+Tab / Win+Tab switchers,
    /// Start/Shell overlays, and normal maximized windows!
    pub fn is_other_app_fullscreen(self_hwnd_raw: isize) -> bool {
        let self_hwnd = HWND(self_hwnd_raw as *mut _);
        unsafe {
            // Never trigger fullscreen hide while user is holding Alt (Alt+Tab) or Win (Win+Tab)!
            if GetAsyncKeyState(VK_MENU.0 as i32) < 0
                || GetAsyncKeyState(VK_LWIN.0 as i32) < 0
                || GetAsyncKeyState(VK_RWIN.0 as i32) < 0
            {
                return false;
            }

            let fg = GetForegroundWindow();
            if fg.0.is_null() || fg == self_hwnd {
                return false;
            }
            if !IsWindowVisible(fg).as_bool() || IsIconic(fg).as_bool() {
                return false;
            }

            let mut cls_buf = [0u16; 128];
            let len = GetClassNameW(fg, &mut cls_buf);
            if len > 0 {
                let cls = OsString::from_wide(&cls_buf[..len as usize])
                    .to_string_lossy()
                    .to_string();
                if matches!(
                    cls.as_str(),
                    "Progman"
                        | "WorkerW"
                        | "Shell_TrayWnd"
                        | "Shell_SecondaryTrayWnd"
                        | "XamlExplorerHostIslandWindow"
                        | "MultitaskingViewFrame"
                        | "TaskSwitcherWnd"
                        | "TaskSwitcherOverlayWnd"
                        | "ForegroundStaging"
                        | "Windows.UI.Core.CoreWindow"
                        | "Shell_Dim"
                        | "Shell_LightDismissOverlay"
                        | "SysShadow"
                        | "ControlCenterWindow"
                        | "NotifyIconOverflowWindow"
                        | "TopLevelWindowForOverflowXamlIsland"
                ) {
                    return false;
                }
            }

            // Normal maximized apps keep WS_THICKFRAME (resize border); genuine fullscreen removes it.
            let style = GetWindowLongPtrW(fg, GWL_STYLE) as u32;
            if (style & WS_THICKFRAME.0) != 0 {
                return false;
            }

            // Only hide if the fullscreen app is on the SAME monitor as LyricOverlay!
            let fg_mon = MonitorFromWindow(fg, MONITOR_DEFAULTTONEAREST);
            let self_mon = MonitorFromWindow(self_hwnd, MONITOR_DEFAULTTONEAREST);
            if fg_mon != self_mon {
                return false;
            }

            let mut win_rect = RECT::default();
            if GetWindowRect(fg, &mut win_rect).is_err() {
                return false;
            }
            let mut mi = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if !GetMonitorInfoW(fg_mon, &mut mi).as_bool() {
                return false;
            }
            let m = mi.rcMonitor;
            win_rect.left <= m.left + 1
                && win_rect.top <= m.top + 1
                && win_rect.right >= m.right - 1
                && win_rect.bottom >= m.bottom - 1
        }
    }

    pub fn get_monitor_work_area(hwnd_raw: isize) -> MonitorWorkArea {
        let hwnd = HWND(hwnd_raw as *mut _);
        unsafe {
            let hmon = MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST);
            let mut mi = MONITORINFO {
                cbSize: std::mem::size_of::<MONITORINFO>() as u32,
                ..Default::default()
            };
            if GetMonitorInfoW(hmon, &mut mi).as_bool() {
                let w = mi.rcWork.right - mi.rcWork.left;
                let h = mi.rcWork.bottom - mi.rcWork.top;
                let mw = mi.rcMonitor.right - mi.rcMonitor.left;
                let mh = mi.rcMonitor.bottom - mi.rcMonitor.top;
                return MonitorWorkArea {
                    id: format!("mon_{mw}x{mh}_{}_{}", mi.rcMonitor.left, mi.rcMonitor.top),
                    x: mi.rcWork.left,
                    y: mi.rcWork.top,
                    width: w.max(640),
                    height: h.max(360),
                };
            }
        }
        MonitorWorkArea {
            id: "mon_default".to_string(),
            x: 0,
            y: 0,
            width: 1920,
            height: 1040,
        }
    }

    pub fn set_start_with_windows(enabled: bool) -> Result<(), String> {
        let subkey = HSTRING::from("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
        let val_name = HSTRING::from("LyricOverlay");
        unsafe {
            let mut hkey = HKEY::default();
            RegOpenKeyExW(
                HKEY_CURRENT_USER,
                PCWSTR(subkey.as_ptr()),
                0,
                KEY_WRITE,
                &mut hkey,
            )
            .ok()
            .map_err(|e| format!("RegOpenKeyExW failed: {e}"))?;

            let res = if enabled {
                let exe = std::env::current_exe().map_err(|e| e.to_string())?;
                let cmd = format!("\"{}\"", exe.to_string_lossy());
                let wide: Vec<u16> = cmd.encode_utf16().chain(std::iter::once(0)).collect();
                let bytes = std::slice::from_raw_parts(wide.as_ptr() as *const u8, wide.len() * 2);
                RegSetValueExW(hkey, PCWSTR(val_name.as_ptr()), 0, REG_SZ, Some(bytes))
                    .ok()
                    .map_err(|e| format!("RegSetValueExW failed: {e}"))
            } else {
                let _ = RegDeleteValueW(hkey, PCWSTR(val_name.as_ptr()));
                Ok(())
            };
            let _ = RegCloseKey(hkey);
            res
        }
    }

    pub fn is_start_with_windows() -> bool {
        let subkey = HSTRING::from("Software\\Microsoft\\Windows\\CurrentVersion\\Run");
        let val_name = HSTRING::from("LyricOverlay");
        unsafe {
            let mut hkey = HKEY::default();
            if RegOpenKeyExW(
                HKEY_CURRENT_USER,
                PCWSTR(subkey.as_ptr()),
                0,
                KEY_READ,
                &mut hkey,
            )
            .is_err()
            {
                return false;
            }
            let exists = RegQueryValueExW(
                hkey,
                PCWSTR(val_name.as_ptr()),
                None,
                None,
                None,
                None,
            )
            .is_ok();
            let _ = RegCloseKey(hkey);
            exists
        }
    }

    // Undocumented COM interface IPolicyConfig for switching default Windows audio output
    const CLSID_POLICY_CONFIG: GUID = GUID::from_u128(0x870af99c_171d_4f9e_af0d_e63df40c2bc9);
    const IID_POLICY_CONFIG: GUID = GUID::from_u128(0xf8679f50_850a_41cf_9c72_430f290290c8);

    #[repr(C)]
    struct IPolicyConfigVtbl {
        // IUnknown (0..2)
        query_interface: *const std::ffi::c_void,
        add_ref: *const std::ffi::c_void,
        release: unsafe extern "system" fn(*mut std::ffi::c_void) -> u32,
        // IPolicyConfig methods 3..12 (placeholders)
        _m3: *const std::ffi::c_void,
        _m4: *const std::ffi::c_void,
        _m5: *const std::ffi::c_void,
        _m6: *const std::ffi::c_void,
        _m7: *const std::ffi::c_void,
        _m8: *const std::ffi::c_void,
        _m9: *const std::ffi::c_void,
        _m10: *const std::ffi::c_void,
        _m11: *const std::ffi::c_void,
        _m12: *const std::ffi::c_void,
        // Method 13: SetDefaultEndpoint(PCWSTR wszDeviceId, ERole eRole)
        set_default_endpoint:
            unsafe extern "system" fn(*mut std::ffi::c_void, PCWSTR, u32) -> HRESULT,
    }

    /// Safely initializes COM MTA on the calling thread and ONLY calls `CoUninitialize()`
    /// if THIS guard actually succeeded (`S_OK` or `S_FALSE`).
    /// Never calls `CoUninitialize()` on `RPC_E_CHANGED_MODE` (prevents tearing down Tauri/WebView2 STA!).
    struct ComGuard {
        should_uninit: bool,
    }
    impl ComGuard {
        fn new() -> Self {
            let hr = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
            Self {
                should_uninit: hr.is_ok(),
            }
        }
    }
    impl Drop for ComGuard {
        fn drop(&mut self) {
            if self.should_uninit {
                unsafe {
                    CoUninitialize();
                }
            }
        }
    }

    fn read_pwstr_and_free(ptr: windows::core::PWSTR) -> String {
        if ptr.is_null() {
            return String::new();
        }
        unsafe {
            let s = ptr.to_string().unwrap_or_default();
            CoTaskMemFree(Some(ptr.0 as *const std::ffi::c_void));
            s
        }
    }

    pub fn get_audio_state() -> AudioStateSnapshot {
        let _com = ComGuard::new();
        let mut snap = AudioStateSnapshot {
            volume_percent: 100,
            muted: false,
            default_device_id: "default".to_string(),
            default_device_name: "Default Audio".to_string(),
            devices: Vec::new(),
        };

        unsafe {
            let Ok(enumerator): Result<IMMDeviceEnumerator, _> =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
            else {
                return snap;
            };

            if let Ok(def_dev) = enumerator.GetDefaultAudioEndpoint(eRender, eConsole) {
                if let Ok(id_pwstr) = def_dev.GetId() {
                    snap.default_device_id = read_pwstr_and_free(id_pwstr);
                }
                if let Ok(store) = def_dev.OpenPropertyStore(STGM_READ) {
                    if let Ok(pv) = store.GetValue(&PKEY_Device_FriendlyName) {
                        if let Ok(pw) = PropVariantToStringAlloc(&pv) {
                            let name = read_pwstr_and_free(pw);
                            if !name.is_empty() {
                                snap.default_device_name = name;
                            }
                        }
                    }
                }
                if let Ok(vol) = def_dev.Activate::<IAudioEndpointVolume>(CLSCTX_ALL, None) {
                    if let Ok(scalar) = vol.GetMasterVolumeLevelScalar() {
                        snap.volume_percent = ((scalar.clamp(0.0, 1.0) * 100.0).round()) as u32;
                    }
                    if let Ok(m) = vol.GetMute() {
                        snap.muted = m.as_bool();
                    }
                }
            }

            if let Ok(coll) = enumerator.EnumAudioEndpoints(eRender, DEVICE_STATE_ACTIVE) {
                if let Ok(count) = coll.GetCount() {
                    for idx in 0..count {
                        let Ok(dev) = coll.Item(idx) else { continue };
                        let id = dev
                            .GetId()
                            .map(read_pwstr_and_free)
                            .unwrap_or_default();
                        if id.is_empty() {
                            continue;
                        }
                        let mut name = String::new();
                        if let Ok(store) = dev.OpenPropertyStore(STGM_READ) {
                            if let Ok(pv) = store.GetValue(&PKEY_Device_FriendlyName) {
                                if let Ok(pw) = PropVariantToStringAlloc(&pv) {
                                    name = read_pwstr_and_free(pw);
                                }
                            }
                        }
                        if name.is_empty() {
                            name = format!("Audio Device {}", idx + 1);
                        }
                        let is_default = id == snap.default_device_id;
                        snap.devices.push(AudioDeviceInfo {
                            id,
                            name,
                            is_default,
                        });
                    }
                }
            }
        }
        snap
    }

    pub fn set_master_volume(percent: u32) -> Result<(), String> {
        let _com = ComGuard::new();
        let scalar = (percent.min(100) as f32) / 100.0;
        unsafe {
            let enumerator: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
                    .map_err(|e| e.to_string())?;
            let dev = enumerator
                .GetDefaultAudioEndpoint(eRender, eConsole)
                .map_err(|e| e.to_string())?;
            let vol = dev
                .Activate::<IAudioEndpointVolume>(CLSCTX_ALL, None)
                .map_err(|e| e.to_string())?;
            vol.SetMasterVolumeLevelScalar(scalar, std::ptr::null())
                .map_err(|e| e.to_string())?;
            if percent > 0 {
                let _ = vol.SetMute(false, std::ptr::null());
            }
        }
        Ok(())
    }

    pub fn set_master_mute(muted: bool) -> Result<(), String> {
        let _com = ComGuard::new();
        unsafe {
            let enumerator: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)
                    .map_err(|e| e.to_string())?;
            let dev = enumerator
                .GetDefaultAudioEndpoint(eRender, eConsole)
                .map_err(|e| e.to_string())?;
            let vol = dev
                .Activate::<IAudioEndpointVolume>(CLSCTX_ALL, None)
                .map_err(|e| e.to_string())?;
            vol.SetMute(muted, std::ptr::null())
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    pub fn set_default_audio_device(device_id: &str) -> Result<(), String> {
        let _com = ComGuard::new();
        let wide_id = HSTRING::from(device_id);
        unsafe {
            let mut raw_ptr: *mut std::ffi::c_void = std::ptr::null_mut();
            let hr = windows::Win32::System::Com::CoCreateInstance(
                &CLSID_POLICY_CONFIG,
                None,
                CLSCTX_ALL,
            );
            // Fallback raw query via IUnknown because IPolicyConfig is undocumented
            let unk: windows::core::IUnknown = match hr {
                Ok(u) => u,
                Err(e) => return Err(format!("PolicyConfig create failed: {e}")),
            };
            let qhr = unk.query(&IID_POLICY_CONFIG, &mut raw_ptr);
            if qhr.is_err() || raw_ptr.is_null() {
                return Err(format!("PolicyConfig QI failed: {qhr:?}"));
            }
            let vtbl = *(raw_ptr as *const *const IPolicyConfigVtbl);
            for role in [eConsole.0 as u32, eMultimedia.0 as u32, eCommunications.0 as u32] {
                let _ = ((*vtbl).set_default_endpoint)(raw_ptr, PCWSTR(wide_id.as_ptr()), role);
            }
            ((*vtbl).release)(raw_ptr);
        }
        Ok(())
    }

    /// Queries connected Bluetooth audio devices & battery % natively via Win32 SetupAPI
    /// (`DEVPKEY_Bluetooth_Battery` `{104EA319-6EE2-4701-BD47-8DDBF425BBE5}, 2`).
    /// Zero subprocesses, zero console flashes, and <2ms latency.
    pub fn query_bluetooth_batteries() -> Vec<BtBatteryInfo> {
        const DEVPKEY_BT_BATTERY: DEVPROPKEY = DEVPROPKEY {
            fmtid: GUID::from_u128(0x104EA319_6EE2_4701_BD47_8DDBF425BBE5),
            pid: 2,
        };
        const DEVPKEY_DEV_FRIENDLY_NAME: DEVPROPKEY = DEVPROPKEY {
            fmtid: GUID::from_u128(0xA45C254E_DF1C_4EFD_8020_67D146A850E0),
            pid: 14,
        };
        const DEVPKEY_DEV_DESC: DEVPROPKEY = DEVPROPKEY {
            fmtid: GUID::from_u128(0xA45C254E_DF1C_4EFD_8020_67D146A850E0),
            pid: 2,
        };

        let mut results = Vec::new();
        let mut seen_names = std::collections::HashSet::new();

        unsafe {
            let Ok(hdev) = SetupDiGetClassDevsW(
                None,
                PCWSTR::null(),
                HWND(std::ptr::null_mut()),
                DIGCF_ALLCLASSES | DIGCF_PRESENT,
            ) else {
                return results;
            };

            let mut idx = 0u32;
            loop {
                let mut dev_data = SP_DEVINFO_DATA {
                    cbSize: std::mem::size_of::<SP_DEVINFO_DATA>() as u32,
                    ..Default::default()
                };
                if SetupDiEnumDeviceInfo(hdev, idx, &mut dev_data).is_err() {
                    break;
                }
                idx += 1;

                let mut prop_type = DEVPROPTYPE(0);
                let mut bat_buf = [0u8; 8];
                let mut req_size = 0u32;
                if SetupDiGetDevicePropertyW(
                    hdev,
                    &dev_data,
                    &DEVPKEY_BT_BATTERY,
                    &mut prop_type,
                    Some(&mut bat_buf),
                    Some(&mut req_size),
                    0,
                )
                .is_err()
                {
                    continue;
                }

                let pct_opt = if prop_type == DEVPROP_TYPE_BYTE && req_size >= 1 {
                    Some(bat_buf[0] as u32)
                } else if prop_type == DEVPROP_TYPE_UINT32 && req_size >= 4 {
                    Some(u32::from_le_bytes([bat_buf[0], bat_buf[1], bat_buf[2], bat_buf[3]]))
                } else {
                    None
                };
                let Some(pct) = pct_opt.filter(|&p| p <= 100) else {
                    continue;
                };

                // Read device friendly name (fallback to description)
                let mut name = String::new();
                for key in [&DEVPKEY_DEV_FRIENDLY_NAME, &DEVPKEY_DEV_DESC] {
                    let mut n_type = DEVPROPTYPE(0);
                    let mut str_buf = [0u8; 512];
                    let mut n_req = 0u32;
                    if SetupDiGetDevicePropertyW(
                        hdev,
                        &dev_data,
                        key,
                        &mut n_type,
                        Some(&mut str_buf),
                        Some(&mut n_req),
                        0,
                    )
                    .is_ok()
                        && n_type == DEVPROP_TYPE_STRING
                        && n_req >= 2
                    {
                        let wide_len = (n_req as usize / 2).min(256);
                        let wide: Vec<u16> = (0..wide_len)
                            .map(|i| u16::from_le_bytes([str_buf[i * 2], str_buf[i * 2 + 1]]))
                            .take_while(|&c| c != 0)
                            .collect();
                        let s = OsString::from_wide(&wide).to_string_lossy().trim().to_string();
                        if !s.is_empty() {
                            name = s;
                            break;
                        }
                    }
                }
                if name.is_empty() {
                    name = "Bluetooth Audio".to_string();
                }
                // Strip generic Windows Hands-Free suffix for clean display
                let clean_name = name
                    .replace(" Hands-Free AG", "")
                    .replace(" Hands-Free", "")
                    .trim()
                    .to_string();
                let key_norm = clean_name.to_lowercase();
                if seen_names.insert(key_norm) {
                    results.push(BtBatteryInfo {
                        name: clean_name,
                        percent: pct,
                        connected: true,
                    });
                }
            }
            let _ = SetupDiDestroyDeviceInfoList(hdev);
        }
        results
    }

    pub fn spawn_global_hotkeys(
        enabled_flag: Arc<AtomicBool>,
        tx: mpsc::UnboundedSender<HotkeyAction>,
    ) {
        std::thread::Builder::new()
            .name("lyric-hotkeys".to_string())
            .spawn(move || {
                let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(move || {
                    let mods = HOT_KEY_MODIFIERS(
                        MOD_CONTROL.0 | MOD_ALT.0 | MOD_SHIFT.0 | MOD_NOREPEAT.0,
                    );
                    let mut registered = false;
                    loop {
                        let want = enabled_flag.load(Ordering::Relaxed);
                        if want && !registered {
                            unsafe {
                                let _ = RegisterHotKey(HWND(std::ptr::null_mut()), 1, mods, VK_LEFT.0 as u32);
                                let _ = RegisterHotKey(HWND(std::ptr::null_mut()), 2, mods, VK_RIGHT.0 as u32);
                                let _ = RegisterHotKey(HWND(std::ptr::null_mut()), 3, mods, VK_DOWN.0 as u32);
                                let _ = RegisterHotKey(HWND(std::ptr::null_mut()), 4, mods, VK_G.0 as u32);
                            }
                            registered = true;
                        } else if !want && registered {
                            unsafe {
                                for id in 1..=4 {
                                    let _ = UnregisterHotKey(HWND(std::ptr::null_mut()), id);
                                }
                            }
                            registered = false;
                        }

                        if registered {
                            unsafe {
                                let mut msg = MSG::default();
                                while PeekMessageW(&mut msg, HWND(std::ptr::null_mut()), 0, 0, PM_REMOVE).as_bool() {
                                    if msg.message == WM_HOTKEY {
                                        let action = match msg.wParam.0 {
                                            1 => Some(HotkeyAction::OffsetMinus50),
                                            2 => Some(HotkeyAction::OffsetPlus50),
                                            3 => Some(HotkeyAction::OffsetReset),
                                            4 => Some(HotkeyAction::ToggleGhostMode),
                                            _ => None,
                                        };
                                        if let Some(a) = action {
                                            let _ = tx.send(a);
                                        }
                                    }
                                }
                            }
                            std::thread::sleep(std::time::Duration::from_millis(35));
                        } else {
                            std::thread::sleep(std::time::Duration::from_millis(250));
                        }
                    }
                }));
            })
            .ok();
    }
}

#[cfg(windows)]
pub use imp::*;

