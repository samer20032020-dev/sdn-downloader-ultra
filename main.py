import sys
import os
import multiprocessing

# Allow .NET Framework (pythonnet / pywebview) to load Python.Runtime.dll even on
# systems where Internet Settings ZoneMap marks file:// as Zone 3 or from remote/OneDrive paths.
os.environ.setdefault("COMPLUS_LoadFromRemoteSources", "1")

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')
import threading
import webview
import webview.util
import json
import subprocess
import urllib.parse
import ctypes
import time
import logging
import base64
import hashlib
import mimetypes
import re
import secrets
import shutil
import socket
import tempfile
import itertools
import importlib
from pathlib import Path
from http.server import HTTPServer, ThreadingHTTPServer, BaseHTTPRequestHandler

import version as _version_module
from version import APP_VERSION as BUNDLED_APP_VERSION, GITHUB_REPO

try:
    import bundle_updater
except Exception:
    bundle_updater = None

CURRENT_APP_VERSION = BUNDLED_APP_VERSION
ACTIVE_LIVE_UPDATE_DIR = None
if bundle_updater is not None and (
    getattr(sys, 'frozen', False) or os.environ.get('SDN_ENABLE_LIVE_UPDATE') == '1'
):
    try:
        _live_info = bundle_updater.activate_live_update(BUNDLED_APP_VERSION)
        if _live_info:
            ACTIVE_LIVE_UPDATE_DIR = Path(_live_info['dir'])
            CURRENT_APP_VERSION = _live_info['version']
            if (ACTIVE_LIVE_UPDATE_DIR / 'version.py').is_file():
                try:
                    importlib.reload(_version_module)
                except Exception:
                    pass
    except Exception:
        ACTIVE_LIVE_UPDATE_DIR = None
        CURRENT_APP_VERSION = BUNDLED_APP_VERSION

# Import studio_features AFTER live-update sys.path activation so SPKG1 hot-patches take effect immediately
try:
    import studio_features
    if ACTIVE_LIVE_UPDATE_DIR is not None and (ACTIVE_LIVE_UPDATE_DIR / 'studio_features.py').is_file():
        importlib.reload(studio_features)
except Exception:
    studio_features = None

WINDOWS_HOTPATCH_ASSET = "auramedia-update.spkg"
WINDOWS_PORTABLE_ASSET = "AuraMedia_Standalone.exe"
WINDOWS_INSTALLER_ASSET = "AuraMedia_Setup.exe"
TRUSTED_UPDATE_HOSTS = {
    "github.com",
    "www.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "github-releases.githubusercontent.com",
}

# رمز مصادقة سري لنقطة IPC الداخلية (يمنع الاستدعاء عن بعد غير المصرح به)
_NATIVE_IPC_SECRET = secrets.token_urlsafe(32)

# Windows DWM Frame Theme Palettes (synced 1:1 with ui/index.html Smoked Obsidian / Porcelain Light)
WINDOW_FRAME_THEMES = {
    "dark": {
        "caption": "#0B0E14",
        "bg": "#080A0F",
        "text": "#F8FAFC",
        "border": "#191E2A",
        "dark_mode": 1,
    },
    "light": {
        "caption": "#FFFFFF",
        "bg": "#F5F6F8",
        "text": "#0F172A",
        "border": "#DCE3EE",
        "dark_mode": 0,
    },
}


def _hex_to_colorref(hex_color):
    """Convert '#RRGGBB' hex string to Win32 COLORREF (0x00BBGGRR)."""
    clean = str(hex_color or "").strip().lstrip("#")
    if len(clean) != 6:
        return 0x00211611
    try:
        r = int(clean[0:2], 16)
        g = int(clean[2:4], 16)
        b = int(clean[4:6], 16)
        return (b << 16) | (g << 8) | r
    except ValueError:
        return 0x00211611


def _set_preferred_app_mode_win32(is_light=False):
    """Hint Windows uxtheme to render dark/light system chrome & titlebar menus."""
    if sys.platform != "win32":
        return False
    try:
        uxtheme = ctypes.WinDLL("uxtheme", use_last_error=False)
        # Ordinal 135: SetPreferredAppMode (2 = ForceDark, 3 = ForceLight)
        set_mode = uxtheme[135]
        set_mode.argtypes = [ctypes.c_int]
        set_mode.restype = ctypes.c_int
        set_mode(3 if is_light else 2)
        try:
            refresh = uxtheme[104]
            refresh.argtypes = []
            refresh.restype = None
            refresh()
        except Exception:
            pass
        return True
    except Exception:
        return False


def _get_window_hwnd(window):
    """Safely extract native Win32 HWND integer from a pywebview window."""
    if window is None:
        return 0
    try:
        native = getattr(window, "native", None)
        if native is None:
            return 0
        if isinstance(native, int):
            return native
        handle = getattr(native, "Handle", None)
        if handle is None:
            return 0
        if hasattr(handle, "ToInt64"):
            return int(handle.ToInt64())
        if hasattr(handle, "ToInt32"):
            return int(handle.ToInt32())
        return int(handle)
    except Exception:
        return 0


def apply_windows_frame_theme(window, is_light=False):
    """Sync the Windows title bar, border, and frame backdrop with SDN's active theme.

    - Windows 11 (build >= 22000): exact RGB caption (#111621 / #FFFFFF), text, and border colors.
    - Windows 10 (build 19041+): immersive dark/light title bar + frame chrome (replaces white bar).
    - Prevents pywebview's SystemEvents.UserPreferenceChanged from reverting to Windows light mode.
    """
    if sys.platform != "win32" or window is None:
        return False

    theme_key = "light" if is_light else "dark"
    palette = WINDOW_FRAME_THEMES[theme_key]
    try:
        window._sdn_light_theme = bool(is_light)
    except Exception:
        pass

    _set_preferred_app_mode_win32(bool(is_light))
    hwnd = _get_window_hwnd(window)
    if not hwnd:
        return False

    applied = False
    try:
        from ctypes import wintypes

        native = getattr(window, "native", None)

        def _apply_native_frame_on_sta():
            nonlocal applied
            try:
                # AllowDarkModeForWindow (uxtheme ordinal 133)
                try:
                    uxtheme = ctypes.WinDLL("uxtheme", use_last_error=False)
                    allow_dark = uxtheme[133]
                    allow_dark.argtypes = [wintypes.HWND, wintypes.BOOL]
                    allow_dark.restype = wintypes.BOOL
                    allow_dark(hwnd, 0 if is_light else 1)
                except Exception:
                    pass

                dwmapi = ctypes.windll.dwmapi
                dwm_set = dwmapi.DwmSetWindowAttribute
                dwm_set.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
                dwm_set.restype = ctypes.c_long

                def _set_dwm_int(attr, value):
                    cval = ctypes.c_int(int(value))
                    return int(dwm_set(hwnd, attr, ctypes.byref(cval), ctypes.sizeof(cval)))

                # 1) Immersive dark mode (Windows 10 2004+ attr 20, fallback attr 19 for 1903/1909)
                dark_val = palette["dark_mode"]
                hr = _set_dwm_int(20, dark_val)
                if hr != 0:
                    hr = _set_dwm_int(19, dark_val)
                if hr == 0:
                    applied = True

                # 2) Windows 11 exact caption, text, and outer border colors (silently ignored on Win10)
                for attr, color_key in ((35, "caption"), (36, "text"), (34, "border")):
                    if _set_dwm_int(attr, _hex_to_colorref(palette[color_key])) == 0:
                        applied = True

                # 3) Keep pywebview's own native theme hook synced to SDN instead of OS AppsUseLightTheme
                if native is not None:
                    if (
                        hasattr(native, "update_title_bar_theme")
                        and not getattr(native, "_sdn_theme_hooked", False)
                        and not getattr(type(native), "_sdn_class_theme_hooked", False)
                    ):
                        try:
                            native._sdn_theme_hooked = True
                            native.update_title_bar_theme = lambda _w=window: apply_windows_frame_theme(
                                _w, is_light=bool(getattr(_w, "_sdn_light_theme", False))
                            )
                        except Exception:
                            pass
                    try:
                        from System.Drawing import ColorTranslator
                        native.BackColor = ColorTranslator.FromHtml(palette["bg"])
                    except Exception:
                        pass

                # 4) Non-blocking non-client frame repaint (ALWAYS runs on STA thread, never cross-thread SendMessage!)
                try:
                    user32 = ctypes.windll.user32
                    user32.SetWindowPos.argtypes = [
                        wintypes.HWND, wintypes.HWND,
                        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                        wintypes.UINT,
                    ]
                    user32.RedrawWindow.argtypes = [
                        wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, wintypes.UINT,
                    ]
                    user32.GetForegroundWindow.restype = wintypes.HWND
                    user32.PostMessageW.argtypes = [
                        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                    ]
                    SWP_NOSIZE = 0x0001
                    SWP_NOMOVE = 0x0002
                    SWP_NOZORDER = 0x0004
                    SWP_NOACTIVATE = 0x0010
                    SWP_FRAMECHANGED = 0x0020
                    user32.SetWindowPos(
                        hwnd, 0, 0, 0, 0, 0,
                        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                    )
                    RDW_INVALIDATE = 0x0001
                    RDW_FRAME = 0x0400
                    user32.RedrawWindow(hwnd, None, None, RDW_FRAME | RDW_INVALIDATE)

                    win_build = getattr(sys.getwindowsversion(), "build", 0) if hasattr(sys, "getwindowsversion") else 0
                    if 0 < win_build < 22000 and int(user32.GetForegroundWindow() or 0) == hwnd:
                        WM_NCACTIVATE = 0x0086
                        user32.PostMessageW(hwnd, WM_NCACTIVATE, 0, 0)
                        user32.PostMessageW(hwnd, WM_NCACTIVATE, 1, 0)
                except Exception:
                    pass
            except Exception as inner_exc:
                _log.debug(f"apply_windows_frame_theme STA apply skipped: {inner_exc}")

        # CRITICAL DEADLOCK GUARD: Never call Win32 SetWindowPos / RedrawWindow synchronously
        # from a worker thread against a WinForms STA HWND (causes ABBA GIL/SendMessage freeze!).
        if native is not None and getattr(native, "InvokeRequired", False):
            try:
                from System import Action
                native.BeginInvoke(Action(_apply_native_frame_on_sta))
                return True
            except Exception:
                return False

        _apply_native_frame_on_sta()
    except Exception as exc:
        _log.debug(f"apply_windows_frame_theme skipped: {exc}")

    return applied


def _install_pywebview_frame_theme_hook(get_is_light_fn):
    """Hook pywebview WinForms BrowserForm.update_title_bar_theme BEFORE any window is shown.

    On Windows 10 (builds 19041-19045), DWMWA_USE_IMMERSIVE_DARK_MODE must be applied
    inside BrowserForm.__init__ BEFORE Form.Show() so Windows 10 draws the dark title bar
    immediately on frame 0 even when OS AppsUseLightTheme=1.
    """
    if sys.platform != "win32":
        return False
    try:
        guilib_mod = sys.modules.get("webview.guilib")
        orig_init = getattr(webview, "initialize", None)
        if orig_init is None and guilib_mod is not None:
            orig_init = getattr(guilib_mod, "initialize", None)
        if not callable(orig_init):
            return False

        if getattr(orig_init, "_sdn_theme_wrapped", False):
            orig_init._sdn_get_is_light = get_is_light_fn
            return True

        def _wrapped_initialize(*args, **kwargs):
            gui = orig_init(*args, **kwargs)
            try:
                browser_view = getattr(gui, "BrowserView", None)
                browser_form = getattr(browser_view, "BrowserForm", None) if browser_view else None
                if browser_form is not None and not getattr(browser_form, "_sdn_class_theme_hooked", False):
                    browser_form._sdn_class_theme_hooked = True

                    def _sdn_update_title_bar_theme(form_self):
                        try:
                            win_obj = getattr(form_self, "pywebview_window", None)
                            fn = getattr(_wrapped_initialize, "_sdn_get_is_light", get_is_light_fn)
                            apply_windows_frame_theme(win_obj, is_light=bool(fn()))
                        except Exception:
                            pass

                    browser_form.update_title_bar_theme = _sdn_update_title_bar_theme
            except Exception as hook_exc:
                _log.debug(f"Could not hook BrowserForm.update_title_bar_theme: {hook_exc}")
            return gui

        _wrapped_initialize._sdn_theme_wrapped = True
        _wrapped_initialize._sdn_get_is_light = get_is_light_fn
        webview.initialize = _wrapped_initialize
        if guilib_mod is not None and hasattr(guilib_mod, "initialize"):
            guilib_mod.initialize = _wrapped_initialize
        return True
    except Exception as exc:
        _log.debug(f"_install_pywebview_frame_theme_hook skipped: {exc}")
        return False


def _configure_frameless_window_win32(window, is_maximized=False):
    """Enable taskbar click-to-minimize, native DWM shadow, and Win11 rounded corners on frameless window."""
    if sys.platform != "win32" or window is None:
        return False
    hwnd = _get_window_hwnd(window)
    if not hwnd:
        return False
    try:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi

        # Keep WS_MINIMIZEBOX | WS_SYSMENU (without WS_CAPTION / WS_THICKFRAME) so clicking
        # the taskbar icon minimizes/restores smoothly with native Windows animations.
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_SYSMENU = 0x00080000
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        new_style = style | WS_MINIMIZEBOX | WS_SYSMENU
        if new_style != style:
            user32.SetWindowLongW(hwnd, GWL_STYLE, new_style)

        # Native DWM drop shadow (1px frame margin) + Windows 11 rounded corners
        class _MARGINS(ctypes.Structure):
            _fields_ = [
                ("cxLeftWidth", ctypes.c_int),
                ("cxRightWidth", ctypes.c_int),
                ("cyTopHeight", ctypes.c_int),
                ("cyBottomHeight", ctypes.c_int),
            ]

        try:
            margins = _MARGINS(0, 0, 0, 0) if is_maximized else _MARGINS(1, 1, 1, 1)
            dwmapi.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(_MARGINS)]
            dwmapi.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
        except Exception:
            pass

        try:
            dwmapi.DwmSetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            # DWMWA_WINDOW_CORNER_PREFERENCE (33): 2 = DWMWCP_ROUND, 1 = DWMWCP_DONOTROUND
            corner_pref = ctypes.c_int(1 if is_maximized else 2)
            dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))
        except Exception:
            pass

        return True
    except Exception as exc:
        _log.debug(f"_configure_frameless_window_win32 skipped: {exc}")
        return False


def _get_monitor_work_area_win32(hwnd):
    """Return (left, top, width, height) of the monitor work area excluding the Windows Taskbar."""
    from ctypes import wintypes

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    user32 = ctypes.windll.user32
    MONITOR_DEFAULTTONEAREST = 2
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL

    hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    mi = _MONITORINFO()
    mi.cbSize = ctypes.sizeof(_MONITORINFO)
    if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        rc = mi.rcWork
        return (int(rc.left), int(rc.top), int(rc.right - rc.left), int(rc.bottom - rc.top))
    return None


def _clean_playlist_title(raw_title, max_len=48, for_folder=False):
    """Strip YouTube Mix/Playlist DOM boilerplate and shorten cleanly."""
    s = re.sub(r'[\r\n\t]+', ' ', str(raw_title or ''))
    s = re.sub(r'\s+', ' ', s).strip()
    if not s:
        return 'قائمة تشغيل'
    # Cut everything from YouTube Mix header junk onward
    s = re.split(
        r'(?:التالي\s*:|Next\s*:|Up\s+next\s*:|الميكسات\s+عبارة\s+عن|Mixes\s+are\s+playlists)',
        s,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0].strip()
    s = re.sub(r'\b\d+\s*/\s*(?:NaN|\d+)\b', '', s, flags=re.IGNORECASE)
    s = re.sub(r'\s*[-•|]\s*YouTube\.?\s*$', '', s, flags=re.IGNORECASE).strip()
    # Cut duplicate repeated "ميكس ..." or "Mix ..." segment
    dup_m = re.match(r'^((?:ميكس|Mix)\s+.+?)\s*(?:ميكس|Mix)\s+', s, flags=re.IGNORECASE)
    if dup_m and dup_m.group(1):
        s = dup_m.group(1).strip()
    if for_folder:
        s = re.sub(r'[<>:"/\\|?*\n\r\t]', '', s).strip().strip('.')
    s = re.sub(r'\s+', ' ', s).strip()
    if not s or s.lower() in ('none', 'playlist', 'قائمة تشغيل', 'فيديو', 'صوت'):
        return 'قائمة تشغيل'
    if len(s) > max_len:
        cut = s[:max_len].strip()
        last_sp = cut.rfind(' ')
        if last_sp > int(max_len * 0.55):
            cut = cut[:last_sp].strip()
        cut = cut.rstrip('-|–—•:،,([. ').strip()
        s = cut if for_folder else (cut + '…')
    if for_folder:
        s = s.strip().strip('.')
    return s or 'قائمة تشغيل'


_QUEUE_SEQ = itertools.count(1)


def _release_asset_details(assets, asset_name):
    """Return normalized metadata for one exact GitHub release asset."""
    for asset in assets or []:
        if asset.get("name") != asset_name:
            continue
        digest = asset.get("digest")
        return {
            "name": asset_name,
            "url": asset.get("browser_download_url"),
            "sha256": (
                digest.split(":", 1)[1]
                if isinstance(digest, str) and digest.startswith("sha256:")
                else None
            ),
            "size": asset.get("size"),
        }
    return None


SILENT_PORTABLE_UPDATER_SCRIPT = r"""
param(
    [int]$ParentPid,
    [string]$UpdatePath,
    [string]$TargetPath,
    [string]$BackupPath,
    [string]$LogPath,
    [string]$ScriptPath
)

$ErrorActionPreference = 'Stop'

function Write-UpdateLog([string]$Message) {
    try {
        $stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
        Add-Content -LiteralPath $LogPath -Value "$stamp | $Message" -Encoding UTF8
    } catch {}
}

try {
    Write-UpdateLog "Waiting for SDN process $ParentPid to exit"
    Wait-Process -Id $ParentPid -ErrorAction SilentlyContinue

    $installed = $false
    $deadline = (Get-Date).AddMinutes(2)
    while ((Get-Date) -lt $deadline -and -not $installed) {
        try {
            if (Test-Path -LiteralPath $BackupPath) {
                Remove-Item -LiteralPath $BackupPath -Force
            }
            Move-Item -LiteralPath $TargetPath -Destination $BackupPath -Force
            try {
                Move-Item -LiteralPath $UpdatePath -Destination $TargetPath -Force
                $installed = $true
            } catch {
                if ((Test-Path -LiteralPath $BackupPath) -and -not (Test-Path -LiteralPath $TargetPath)) {
                    Move-Item -LiteralPath $BackupPath -Destination $TargetPath -Force
                }
                throw
            }
        } catch {
            Start-Sleep -Milliseconds 500
        }
    }

    if (-not $installed) {
        throw 'Timed out while replacing the running application'
    }

    $parentDir = Split-Path -Parent $TargetPath
    $parentLeaf = (Split-Path -Leaf $parentDir).ToLowerInvariant()
    $isDedicatedSdnDir = (
        $parentLeaf -eq 'auramedia' -or
        $parentLeaf -eq 'sdn downloader ultra' -or
        $parentLeaf -eq 'sdn downloader' -or
        (Test-Path -LiteralPath (Join-Path $parentDir 'AuraMedia.exe')) -or
        (Test-Path -LiteralPath (Join-Path $parentDir 'SDN_Downloader.exe'))
    )
    if ($isDedicatedSdnDir) {
        try {
            Get-ChildItem -LiteralPath $parentDir -File -Filter "python3*.dll" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
            Get-ChildItem -LiteralPath $parentDir -File -Filter "vcruntime140*.dll" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
            Get-ChildItem -LiteralPath $parentDir -File -Filter "msvcp140*.dll" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
            Get-ChildItem -LiteralPath $parentDir -File -Filter "WebView2Loader*.dll" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
        } catch {}
    }

    # Migrate legacy desktop shortcuts to AuraMedia.lnk with fresh icon and remove duplicates
    try {
        $desktopLocations = @(
            [System.IO.Path]::Combine($env:USERPROFILE, 'Desktop'),
            [System.IO.Path]::Combine($env:USERPROFILE, 'OneDrive', 'Desktop'),
            'C:\Users\Public\Desktop'
        )
        $wsh = New-Object -ComObject WScript.Shell
        $icoPath = Join-Path $parentDir 'app_icon.ico'
        $iconLoc = if (Test-Path -LiteralPath $icoPath) { "$icoPath,0" } else { "$TargetPath,0" }
        foreach ($loc in $desktopLocations) {
            $auraLnk = Join-Path $loc 'AuraMedia.lnk'
            $hadLegacy = $false
            foreach ($oldName in @('SDN.lnk', 'SDN Downloader.lnk', 'SDN Downloader Ultra.lnk')) {
                $oldPath = Join-Path $loc $oldName
                if (Test-Path -LiteralPath $oldPath) {
                    $hadLegacy = $true
                    Remove-Item -LiteralPath $oldPath -Force -ErrorAction SilentlyContinue
                }
            }
            if ($hadLegacy -or (Test-Path -LiteralPath $auraLnk)) {
                $sc = $wsh.CreateShortcut($auraLnk)
                $sc.TargetPath = $TargetPath
                $sc.WorkingDirectory = $parentDir
                $sc.IconLocation = $iconLoc
                $sc.Save()
            }
        }
    } catch {}

    Start-Sleep -Milliseconds 600
    Write-UpdateLog "Update installed at $TargetPath"
    Start-Process -FilePath $TargetPath -WorkingDirectory $parentDir
    Start-Sleep -Seconds 2
    if (Test-Path -LiteralPath $BackupPath) {
        Remove-Item -LiteralPath $BackupPath -Force
    }
    Write-UpdateLog 'Updated SDN restarted successfully'
} catch {
    Write-UpdateLog "Update failed: $($_.Exception.Message)"
    try {
        if ((Test-Path -LiteralPath $BackupPath) -and -not (Test-Path -LiteralPath $TargetPath)) {
            Move-Item -LiteralPath $BackupPath -Destination $TargetPath -Force
        }
        if (Test-Path -LiteralPath $TargetPath) {
            Start-Process -FilePath $TargetPath -WorkingDirectory (Split-Path -Parent $TargetPath)
        }
    } catch {
        Write-UpdateLog "Rollback failed: $($_.Exception.Message)"
    }
} finally {
    try { Remove-Item -LiteralPath $ScriptPath -Force } catch {}
}
""".strip()


def _version_key(value):
    """Return a comparable semantic-version tuple and ignore a leading v."""
    numbers = [int(part) for part in re.findall(r'\d+', str(value or '').lstrip('vV'))[:4]]
    return tuple((numbers + [0, 0, 0, 0])[:4])


_global_downloader_api = None


class YouTubeBrowserBridge:
    def __init__(self, main_api):
        global _global_downloader_api
        self.main_api = main_api
        _global_downloader_api = main_api

    def download_url(self, url, quality="best", mode="single", force=False, title=None, playlist_items=None):
        return self.main_api.quick_download_from_browser(url, quality, mode, force, title, playlist_items_data=playlist_items)

    def send_to_main(self, url, auto_playlist_select=False, playlist_items=None, playlist_title=None):
        return self.main_api.load_url_in_main(
            url,
            auto_playlist_select,
            playlist_items_data=playlist_items,
            playlist_title=playlist_title,
        )

    def check_duplicate(self, url, title=None, target_type=None, is_playlist=False, total_count=None):
        return self.main_api.check_duplicate(url, title, target_type=target_type, is_playlist=is_playlist, total_count=total_count)

    def cancel_download(self):
        return self.main_api.cancel_download()

    def delete_history_item(self, filepath_or_url):
        return self.main_api.delete_history_item(filepath_or_url)

    def get_history_file_states(self):
        return self.main_api.get_history_file_states()

    def open_folder(self, path=None):
        return self.main_api.open_folder(path)

    def locate_file(self, filepath=None):
        return self.main_api.locate_file(filepath)


YOUTUBE_IDM_ADBLOCK_SCRIPT = r"""
(function() {
    if (window.__sdn_ublock_installed) return 'ALREADY_INSTALLED';
    window.__sdn_ublock_installed = true;

    // ================================================================
    // 0. Ultra-Reliable Native IPC Bridge (CSP & eval Safe)
    // Directly connects to WebView2 native message host without new Function / eval
    // ================================================================
    function sdnCall(funcName, args) {
        args = args || [];
        var params = { cmd: funcName };
        if (funcName === 'download_url') {
            params.url = args[0] || '';
            params.quality = args[1] || 'best';
            params.mode = args[2] || 'single';
            params.force = args[3] ? '1' : '0';
            params.title = args[4] || '';
            if (Array.isArray(args[5]) && args[5].length) params.items = args[5];
            params.cmd = 'download';
        } else if (funcName === 'cancel_download') {
            params.cmd = 'cancel';
        } else if (funcName === 'send_to_main') {
            params.url = args[0] || '';
            params.auto = args[1] ? '1' : '0';
            if (Array.isArray(args[2]) && args[2].length) params.items = args[2];
            if (args[3]) params.title = args[3];
            params.cmd = 'send_to_main';
        } else if (funcName === 'open_folder') {
            params.path = args[0] || '';
            params.cmd = 'open_folder';
        } else if (funcName === 'locate_file') {
            params.path = args[0] || '';
            params.cmd = 'locate_file';
        }

        // 1. Primary guaranteed CSP-proof channel: WebView2 native WebMessageReceived!
        //    Completely bypasses YouTube CSP, CORS, and pywebview.api race conditions.
        try {
            if (window.chrome && window.chrome.webview && typeof window.chrome.webview.postMessage === 'function') {
                var msgPayload = Object.assign({ __sdn_ipc: true, token: '__SDN_IPC_TOKEN__' }, params);
                window.chrome.webview.postMessage(JSON.stringify(msgPayload));
                return Promise.resolve({ success: true, via: 'webview2_postMessage' });
            }
        } catch (e) {
            console.warn('WebView2 postMessage dispatch note:', e);
        }

        // 2. Prefer pywebview API if available and not a stub (single direct call)
        if (window.pywebview && window.pywebview.api && typeof window.pywebview.api[funcName] === 'function' && !window.pywebview.api[funcName].__is_sdn_stub) {
            try {
                var p = window.pywebview.api[funcName].apply(window.pywebview.api, args);
                return Promise.resolve(p);
            } catch (e) {
                console.warn('pywebview.api dispatch failed, falling back:', e);
            }
        }

        // 3. Fallback virtual-URL IPC. The host WebResourceRequested handler
        //    only accepts requests that carry the per-process auth token, so the
        //    placeholder below is replaced with _NATIVE_IPC_SECRET before injection.
        try {
            params.token = '__SDN_IPC_TOKEN__';
            var qStr = Object.keys(params).filter(function(k) {
                return typeof params[k] !== 'object';
            }).map(function(k) {
                return encodeURIComponent(k) + '=' + encodeURIComponent(params[k]);
            }).join('&');
            var ipcUrl = 'https://sdn.internal/action?' + qStr + '&_t=' + Date.now();
            if (typeof fetch === 'function') {
                fetch(ipcUrl, { method: 'GET', mode: 'no-cors', cache: 'no-store' }).catch(function(){});
            } else {
                var img = new Image();
                img.src = ipcUrl;
            }
            return Promise.resolve({ success: true, via: 'native_sdn_ipc' });
        } catch (e) {
            console.warn('Native sdn.internal IPC dispatch notice:', e);
            return Promise.resolve({ success: false, error: String(e) });
        }
    }

    if (!window.pywebview) window.pywebview = {};
    if (!window.pywebview.api) window.pywebview.api = {};
    if (!window.pywebview._returnValuesCallbacks) {
        try {
            window.pywebview._returnValuesCallbacks = new Proxy({}, {
                get: function(target, prop) {
                    if (!(prop in target)) {
                        target[prop] = new Proxy({}, {
                            get: function(t2, p2) {
                                return function(val) {};
                            }
                        });
                    }
                    return target[prop];
                }
            });
        } catch (e) {
            window.pywebview._returnValuesCallbacks = {};
        }
    }

    var _sdnBridgeFuncs = ['download_url', 'send_to_main', 'check_duplicate', 'cancel_download', 'delete_history_item', 'get_history_file_states', 'open_folder', 'locate_file'];
    _sdnBridgeFuncs.forEach(function(fn) {
        if (typeof window.pywebview.api[fn] !== 'function') {
            var stub = function() {
                var args = Array.prototype.slice.call(arguments);
                return sdnCall(fn, args);
            };
            stub.__is_sdn_stub = true;
            window.pywebview.api[fn] = stub;
        }
    });

    // ================================================================
    // 1. uBlock Origin Engine: JSON Player Response Pruning / Defusing
    // Strips adPlacements, playerAds, and adSlots directly at the API level
    // This stops YouTube from ever queueing or attempting to play ads!
    // ================================================================
    function pruneAdData(data) {
        if (!data || typeof data !== 'object') return data;
        try {
            delete data.adPlacements;
            delete data.adSlots;
            delete data.playerAds;
            delete data.adBreakHeartbeatParams;
            delete data.adPlacementRenderer;

            if (data.playerResponse && typeof data.playerResponse === 'object') {
                delete data.playerResponse.adPlacements;
                delete data.playerResponse.adSlots;
                delete data.playerResponse.playerAds;
                delete data.playerResponse.adBreakHeartbeatParams;
            }

            if (data.streamingData && data.streamingData.adFormat) {
                delete data.streamingData.adFormat;
            }

            if (Array.isArray(data.items)) {
                data.items = data.items.filter(function(item) {
                    return !item.adSlotRenderer && !item.adLayoutRenderer;
                });
            }
        } catch (e) {}
        return data;
    }

    // ================================================================
    // uBlock Origin Core: Hook JSON.parse globally
    // ================================================================
    var origJSONParse = JSON.parse;
    JSON.parse = function(text, reviver) {
        var data = origJSONParse.apply(this, arguments);
        if (data && typeof data === 'object') {
            pruneAdData(data);
        }
        return data;
    };

    // ================================================================
    // uBlock Origin Core: Hook Response.prototype.json
    // ================================================================
    if (typeof Response !== 'undefined' && Response.prototype && Response.prototype.json) {
        var origResponseJson = Response.prototype.json;
        Response.prototype.json = async function() {
            var data = await origResponseJson.apply(this, arguments);
            if (data && typeof data === 'object') {
                pruneAdData(data);
            }
            return data;
        };
    }

    // Intercept window.fetch (uBlock json-prune-fetch-response)
    if (typeof window.fetch === 'function') {
        var origFetch = window.fetch;
        window.fetch = async function(...args) {
            var url = '';
            try {
                url = typeof args[0] === 'string' ? args[0] : (args[0] && args[0].url ? args[0].url : '');
            } catch (e) {}

            // Instantly block ad beacons, trackers & doubleclick requests with zero delay (204 No Content)
            if (url && (
                url.indexOf('/api/stats/ads') !== -1 ||
                url.indexOf('/pagead/') !== -1 ||
                url.indexOf('doubleclick.net') !== -1 ||
                url.indexOf('/youtubei/v1/player/ad_break') !== -1 ||
                url.indexOf('/pcs/view') !== -1 ||
                url.indexOf('/ptracking') !== -1
            )) {
                return new Response(null, { status: 204, statusText: 'No Content' });
            }

            var response = await origFetch.apply(this, args);

            // Prune ads from player API responses seamlessly
            if (url && (
                url.indexOf('/youtubei/v1/player') !== -1 ||
                url.indexOf('/reel/reel_item_watch') !== -1 ||
                url.indexOf('/youtubei/v1/next') !== -1
            )) {
                try {
                    var clone = response.clone();
                    var json = await clone.json();
                    pruneAdData(json);
                    return new Response(JSON.stringify(json), {
                        status: response.status,
                        statusText: response.statusText,
                        headers: response.headers
                    });
                } catch (e) {
                    return response;
                }
            }

            return response;
        };
    }

    // Intercept XMLHttpRequest
    if (window.XMLHttpRequest) {
        var origOpen = XMLHttpRequest.prototype.open;
        var origSend = XMLHttpRequest.prototype.send;

        XMLHttpRequest.prototype.open = function(method, url) {
            this._sdn_url = url || '';
            return origOpen.apply(this, arguments);
        };

        XMLHttpRequest.prototype.send = function(body) {
            var xhr = this;
            var url = xhr._sdn_url || '';

            if (url && (
                url.indexOf('/api/stats/ads') !== -1 ||
                url.indexOf('/pagead/') !== -1 ||
                url.indexOf('doubleclick.net') !== -1 ||
                url.indexOf('/youtubei/v1/player/ad_break') !== -1
            )) {
                Object.defineProperty(xhr, 'status', { value: 204 });
                Object.defineProperty(xhr, 'responseText', { value: '' });
                return;
            }

            if (url && url.indexOf('/youtubei/v1/player') !== -1) {
                var origOnReady = xhr.onreadystatechange;
                xhr.onreadystatechange = function() {
                    if (xhr.readyState === 4) {
                        try {
                            var data = JSON.parse(xhr.responseText);
                            pruneAdData(data);
                            var cleaned = JSON.stringify(data);
                            Object.defineProperty(xhr, 'responseText', { value: cleaned });
                            Object.defineProperty(xhr, 'response', { value: data });
                        } catch (e) {}
                    }
                    if (origOnReady) origOnReady.apply(xhr, arguments);
                };
            }

            return origSend.apply(this, arguments);
        };
    }

    // Intercept ytInitialPlayerResponse
    try {
        var _initialResp = window.ytInitialPlayerResponse;
        Object.defineProperty(window, 'ytInitialPlayerResponse', {
            get: function() { return _initialResp; },
            set: function(val) { _initialResp = pruneAdData(val); },
            configurable: true
        });
        if (window.ytInitialPlayerResponse) {
            window.ytInitialPlayerResponse = pruneAdData(window.ytInitialPlayerResponse);
        }
    } catch (e) {}

    // ================================================================
    // 2. Cosmetic CSS & In-Page Buttons Styling
    // ================================================================
    function ensureStyles() {
        if (document.getElementById('sdn-styles')) return;
        var parent = document.head || document.documentElement || document.body;
        if (!parent) return;
        var style = document.createElement('style');
        style.id = 'sdn-styles';
        style.textContent = [
            '.video-ads, .ytp-ad-module, .ytp-ad-overlay-container, .ytp-ad-overlay-slot,',
            '.ytp-ad-player-overlay, .ytp-ad-player-overlay-layout, .ytp-ad-progress-list,',
            '.ytp-ad-message-container, .ytp-ad-text, .ytp-paid-content-overlay,',
            'ytd-ad-slot-renderer, ytd-in-feed-ad-layout-renderer, #masthead-ad,',
            'ytd-banner-promo-renderer, ytd-promoted-sparkles-web-renderer,',
            'ytd-promoted-sparkles-text-search-renderer, .ytd-display-ad-renderer,',
            'ytd-statement-banner-renderer, #player-ads, ytd-merch-shelf-renderer,',
            'ytd-action-companion-ad-renderer, #premium-ytd-banner, ytd-mealbar-promo-renderer,',
            'ytd-engagement-panel-section-list-renderer[target-id="engagement-panel-ads"],',
            'tp-yt-paper-dialog:has(ytd-enforcement-message-view-model),',
            'ytd-enforcement-message-view-model {',
            '   display: none !important; visibility: hidden !important; height: 0 !important;',
            '   max-height: 0 !important; opacity: 0 !important; pointer-events: none !important;',
            '}',
            '#sdn-idm-panel {',
            '   position: fixed; z-index: 2147483647;',
            '   display: none; align-items: center; gap: 7px;',
            '   background: rgba(12, 18, 30, 0.48);',
            '   backdrop-filter: blur(16px) saturate(160%); -webkit-backdrop-filter: blur(16px) saturate(160%);',
            '   color: #ffffff; padding: 4px 11px; border-radius: 20px;',
            '   border: 1px solid rgba(255, 255, 255, 0.18);',
            '   box-shadow: 0 6px 22px rgba(0, 0, 0, 0.28);',
            '   text-shadow: 0 1px 2px rgba(0, 0, 0, 0.55);',
            '   font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;',
            '   font-size: 12px; font-weight: 600; direction: rtl; user-select: none;',
            '   cursor: grab; transition: background 0.2s, border-color 0.2s, box-shadow 0.2s;',
            '}',
            '#sdn-idm-panel:hover {',
            '   background: rgba(16, 24, 40, 0.74);',
            '   border-color: rgba(255, 255, 255, 0.32);',
            '   box-shadow: 0 8px 26px rgba(0, 0, 0, 0.42);',
            '}',
            '#sdn-idm-panel.sdn-dragging {',
            '   cursor: grabbing !important;',
            '   opacity: 0.95;',
            '   transform: scale(1.02);',
            '   box-shadow: 0 12px 30px rgba(0, 0, 0, 0.8) !important;',
            '}',
            '.sdn-drag-handle {',
            '   cursor: grab; color: rgba(255, 255, 255, 0.4); font-size: 13px; padding: 0 2px;',
            '   user-select: none; display: inline-flex; align-items: center; transition: color 0.15s;',
            '}',
            '#sdn-idm-panel:hover .sdn-drag-handle { color: rgba(255, 255, 255, 0.75); }',
            '.sdn-panel-btn {',
            '   display: inline-flex; align-items: center; gap: 5px; cursor: pointer;',
            '   padding: 2px 4px; border-radius: 8px; transition: opacity 0.15s;',
            '}',
            '.sdn-panel-btn:hover { opacity: 0.85; }',
            '.sdn-panel-close {',
            '   cursor: pointer; color: rgba(255, 255, 255, 0.35); font-size: 11px; padding: 2px 4px;',
            '   border-radius: 50%; transition: all 0.15s; line-height: 1;',
            '}',
            '.sdn-panel-close:hover {',
            '   color: #ffffff; background: rgba(255, 255, 255, 0.12);',
            '}',
            '.sdn-idm-menu-item {',
            '   padding: 8px 12px; border-radius: 8px; font-size: 12.5px; font-weight: 500;',
            '   cursor: pointer; display: flex; align-items: center; justify-content: space-between;',
            '   gap: 8px; color: #f4f4f5 !important; transition: background 0.15s ease, color 0.15s ease;',
            '}',
            '.sdn-idm-menu-item:hover {',
            '   background: rgba(255, 255, 255, 0.08) !important; color: #ffffff !important;',
            '}',
            '.sdn-menu-badge {',
            '   font-size: 10.5px; font-weight: 600; padding: 2px 7px; border-radius: 6px;',
            '   background: rgba(255, 255, 255, 0.08); color: rgba(255, 255, 255, 0.7);',
            '   letter-spacing: 0.3px; direction: ltr;',
            '}',
            '.sdn-idm-menu-item:hover .sdn-menu-badge {',
            '   background: rgba(255, 255, 255, 0.15); color: #ffffff;',
            '}',
            '#sdn-bottom-dl-bar {',
            '   position: fixed; bottom: 16px; left: 50%; transform: translateX(-50%);',
            '   z-index: 2147483647; min-width: 380px; max-width: 610px; width: calc(100vw - 40px);',
            '   background: rgba(10, 16, 28, 0.38);',
            '   backdrop-filter: blur(18px) saturate(165%); -webkit-backdrop-filter: blur(18px) saturate(165%);',
            '   border: 1px solid rgba(255, 255, 255, 0.18); border-radius: 15px;',
            '   padding: 10px 15px; box-shadow: 0 8px 28px rgba(0, 0, 0, 0.26);',
            '   font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif;',
            '   direction: rtl; color: #ffffff; display: none; flex-direction: column; gap: 7px;',
            '   box-sizing: border-box; transition: background 0.22s ease, border-color 0.22s ease, box-shadow 0.22s ease;',
            '}',
            '#sdn-bottom-dl-bar:hover {',
            '   background: rgba(10, 16, 28, 0.64);',
            '   border-color: rgba(96, 165, 250, 0.42);',
            '   box-shadow: 0 12px 32px rgba(0, 0, 0, 0.42);',
            '}',
            '.sdn-dl-bar-top {',
            '   display: flex; align-items: center; justify-content: space-between; gap: 10px;',
            '}',
            '.sdn-dl-bar-title {',
            '   font-size: 13px; font-weight: 700; color: #f8fafc;',
            '   text-shadow: 0 1px 3px rgba(0, 0, 0, 0.72);',
            '   white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 64%;',
            '}',
            '.sdn-dl-bar-stats {',
            '   font-size: 12px; font-weight: 700; color: #7dd3fc;',
            '   text-shadow: 0 1px 3px rgba(0, 0, 0, 0.72);',
            '   display: flex; align-items: center; gap: 6px; white-space: nowrap;',
            '}',
            '.sdn-dl-bar-progress-container {',
            '   width: 100%; height: 5px; background: rgba(255, 255, 255, 0.18);',
            '   border-radius: 999px; overflow: hidden; position: relative;',
            '}',
            '.sdn-dl-bar-progress-fill {',
            '   height: 100%; width: 0%;',
            '   background: linear-gradient(90deg, #3b82f6, #38bdf8, #34d399);',
            '   border-radius: 999px; transition: width 0.2s ease;',
            '}',
            '.sdn-dl-bar-bottom {',
            '   display: flex; align-items: center; justify-content: space-between; gap: 10px;',
            '   font-size: 11.5px; color: rgba(241, 245, 249, 0.92);',
            '}',
            '.sdn-dl-bar-counter {',
            '   font-weight: 600; color: #f8fafc; text-shadow: 0 1px 3px rgba(0, 0, 0, 0.72);',
            '   display: flex; align-items: center; gap: 6px;',
            '}',
            '.sdn-dl-bar-actions {',
            '   display: flex; align-items: center; gap: 6px;',
            '}',
            '.sdn-dl-btn-cancel {',
            '   background: rgba(239, 68, 68, 0.74); color: #ffffff; border: 1px solid rgba(254, 202, 202, 0.28);',
            '   border-radius: 8px; padding: 4px 10px; font-size: 11.5px; font-weight: 700; cursor: pointer;',
            '   backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px);',
            '   transition: background 0.16s ease, transform 0.12s ease;',
            '}',
            '.sdn-dl-btn-cancel:hover { background: rgba(220, 38, 38, 0.92); }'
        ].join(' ');
        parent.appendChild(style);
    }

    function createEl(tag, id, css, text) {
        var el = document.createElement(tag);
        if (id) el.id = id;
        if (css) el.style.cssText = css;
        if (text) el.textContent = text;
        return el;
    }

    function getMediaContext() {
        var href = window.location.href || '';
        var path = window.location.pathname || '';
        var search = window.location.search || '';

        var isWatch = path.indexOf('/watch') !== -1 || search.indexOf('v=') !== -1;
        var isShorts = path.indexOf('/shorts/') !== -1;
        var isPlaylistPage = path.indexOf('/playlist') !== -1;
        var hasListParam = search.indexOf('list=') !== -1;
        var isPlaylist = isPlaylistPage || (isWatch && hasListParam);

        var video = document.querySelector('video');
        var hasActiveVideo = Boolean(video && (video.src || video.currentSrc || video.readyState > 0));

        var isMediaActive = isWatch || isShorts || isPlaylistPage || hasActiveVideo;

        var singleUrl = href;
        if (isWatch && hasListParam) {
            try {
                var u = new URL(href);
                var vId = u.searchParams.get('v');
                if (vId) singleUrl = 'https://www.youtube.com/watch?v=' + vId;
            } catch (e) {}
        }

        return {
            active: isMediaActive,
            isWatch: isWatch,
            isShorts: isShorts,
            isPlaylist: isPlaylist,
            isPlaylistPage: isPlaylistPage,
            singleUrl: singleUrl,
            fullUrl: href
        };
    }

    function getMenu() {
        var m = document.getElementById('sdn-idm-menu');
        if (!m) {
            var parent = document.body || document.documentElement;
            if (!parent) return null;
            m = createEl(
                'div',
                'sdn-idm-menu',
                'display:none; position:fixed; z-index:2147483647; width:295px; background:rgba(22, 22, 26, 0.95); backdrop-filter:blur(24px) saturate(180%); -webkit-backdrop-filter:blur(24px) saturate(180%); border:1px solid rgba(255, 255, 255, 0.13); border-radius:14px; padding:8px; box-shadow:0 18px 45px rgba(0,0,0,0.7), 0 0 0 1px rgba(255,255,255,0.04); direction:rtl; font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; flex-direction:column; gap:2px;'
            );
            parent.appendChild(m);

            document.addEventListener('click', function(e) {
                var p = document.getElementById('sdn-idm-panel');
                if (m && !m.contains(e.target) && (!p || !p.contains(e.target))) {
                    m.style.display = 'none';
                }
            });
        }
        return m;
    }

    // Modern Toast Notification with action support
    window.showSdnToast = function(msg, type, actionData) {
        var t = document.getElementById('sdn-toast');
        if (!t) {
            t = createEl('div', 'sdn-toast', 'position:fixed; bottom:26px; left:50%; transform:translateX(-50%); z-index:2147483647; background:rgba(15, 23, 42, 0.96); backdrop-filter:blur(12px); color:#ffffff; border-radius:30px; padding:11px 22px; font-weight:bold; font-size:13px; box-shadow:0 12px 35px rgba(0,0,0,0.85); transition:all 0.3s cubic-bezier(0.4, 0, 0.2, 1); opacity:0; pointer-events:auto; font-family:-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Arial, sans-serif; direction:rtl; display:flex; align-items:center; gap:12px; max-width:92vw;');
            (document.body || document.documentElement).appendChild(t);
        }
        while (t.firstChild) t.removeChild(t.firstChild);

        var borderColor = 'rgba(255, 255, 255, 0.2)';
        if (type === 'success') borderColor = 'rgba(52, 211, 153, 0.6)';
        else if (type === 'warning') borderColor = 'rgba(245, 158, 11, 0.6)';
        else if (type === 'error') borderColor = 'rgba(239, 68, 68, 0.6)';

        t.style.border = '1px solid ' + borderColor;
        t.style.boxShadow = '0 12px 35px rgba(0,0,0,0.85)';

        var textSpan = createEl('span', '', 'line-height:1.4;', msg);
        t.appendChild(textSpan);

        if (actionData && actionData.is_downloading) {
            var cancelDlBtn = createEl('button', '', 'background:#ef4444; color:#ffffff; border:none; border-radius:14px; padding:4px 12px; font-size:12px; font-weight:700; cursor:pointer; margin-right:6px; white-space:nowrap; display:inline-flex; align-items:center; gap:4px; box-shadow:0 2px 8px rgba(239,68,68,0.4);', '🛑 إيقاف التنزيل');
            cancelDlBtn.onclick = function(e) {
                e.stopPropagation();
                sdnCall('cancel_download', []);
                window.showSdnToast('🛑 جاري إيقاف وإلغاء التنزيل...', 'info');
            };
            t.appendChild(cancelDlBtn);
        }

        if (actionData && (actionData.url || actionData.filepath)) {
            if (actionData.url) {
                var actionBtn = createEl('button', '', 'background:#ffffff; color:#0f172a; border:none; border-radius:14px; padding:4px 12px; font-size:12px; font-weight:700; cursor:pointer; margin-right:6px; white-space:nowrap;', 'تنزيل على أي حال ↻');
                actionBtn.onclick = function(e) {
                    e.stopPropagation();
                    t.style.opacity = '0';
                    sdnCall('download_url', [actionData.url, actionData.quality || 'best', actionData.mode || 'single', true, actionData.title || '']);
                };
                t.appendChild(actionBtn);
            }

            var openFolderBtn = createEl('button', '', 'background:rgba(255,255,255,0.18); color:#ffffff; border:1px solid rgba(255,255,255,0.35); border-radius:14px; padding:4px 12px; font-size:12px; font-weight:700; cursor:pointer; margin-right:6px; white-space:nowrap; display:inline-flex; align-items:center; gap:4px;', '📁 فتح مجلد');
            openFolderBtn.onclick = function(e) {
                e.stopPropagation();
                var now = Date.now();
                if (window.__lastSdnOpenFolder && (now - window.__lastSdnOpenFolder < 1500)) return;
                window.__lastSdnOpenFolder = now;
                sdnCall(actionData.filepath ? 'locate_file' : 'open_folder', [actionData.filepath || null]);
            };
            t.appendChild(openFolderBtn);
        }

        t.style.opacity = '1';
        t.style.transform = 'translateX(-50%) translateY(0)';

        clearTimeout(window.__sdn_toast_timer);
        window.__sdn_toast_timer = setTimeout(function() {
            if (t) {
                t.style.opacity = '0';
                t.style.transform = 'translateX(-50%) translateY(10px)';
            }
        }, actionData ? 8000 : 4500);
    };

    function showToast(msg, type) {
        window.showSdnToast(msg, type || 'info');
    }

    function getVideoTitle() {
        var titleEl = document.querySelector('ytd-watch-metadata #title h1, h1.style-scope.ytd-watch-metadata, #title.ytd-watch-metadata, h1.title');
        return titleEl ? titleEl.textContent.trim() : (document.title ? document.title.replace(/ - YouTube$/, '').trim() : '');
    }

    function getPlaylistTitle() {
        var el = document.querySelector('ytd-playlist-panel-renderer:not([hidden]) h3.title a, ytd-playlist-panel-renderer:not([hidden]) h3.title yt-formatted-string, ytd-playlist-panel-renderer:not([hidden]) h3.title, ytd-playlist-panel-renderer h3.title a, ytd-playlist-panel-renderer #header-description h3 a, ytd-playlist-panel-renderer #header-description h3, ytd-playlist-panel-renderer h3.title yt-formatted-string, ytd-playlist-header-renderer h1 yt-formatted-string, ytd-playlist-header-renderer h1');
        if (el && el.textContent) {
            var t = el.textContent.replace(/[\r\n\t]+/g, ' ').replace(/\s+/g, ' ').trim();
            t = t.split(/(?:التالي\s*:|Next\s*:|Up\s+next\s*:|الميكسات\s+عبارة\s+عن|Mixes\s+are\s+playlists)/i)[0].trim();
            t = t.replace(/\b\d+\s*\/\s*(?:NaN|\d+)\b/gi, '').replace(/\s*[-•|]\s*YouTube\.?\s*$/i, '').trim();
            if (t.length > 48) {
                var cut = t.slice(0, 48).trim();
                var sp = cut.lastIndexOf(' ');
                if (sp > 26) cut = cut.slice(0, sp).trim();
                t = cut.replace(/[\-|–—•:،,(\[]+$/, '').trim() + '…';
            }
            if (t && t.length > 1) return t;
        }
        return '';
    }

    function getPlaylistDomItems() {
        var items = [];
        var seen = {};
        try {
            var nodes = document.querySelectorAll('ytd-playlist-panel-renderer:not([hidden]) ytd-playlist-panel-video-renderer');
            if (!nodes || !nodes.length) {
                nodes = document.querySelectorAll('ytd-playlist-panel-video-renderer, ytd-playlist-video-renderer');
            }
            for (var i = 0; i < nodes.length && items.length < 120; i++) {
                var row = nodes[i];
                var link = row.querySelector('a#wc-endpoint, a#video-title, a[href*="watch?v="]');
                var href = link ? (link.getAttribute('href') || '') : '';
                var m = href.match(/[?&]v=([a-zA-Z0-9_-]{11})/);
                if (!m) continue;
                var vid = m[1];
                if (seen[vid]) continue;
                seen[vid] = true;
                var tEl = row.querySelector('#video-title, span#video-title, a#video-title');
                var rawTitle = tEl ? ((tEl.getAttribute('title') || tEl.textContent || '').replace(/\s+/g, ' ').trim()) : '';
                var dEl = row.querySelector('ytd-thumbnail-overlay-time-status-renderer #text, badge-shape .badge-shape-wiz__text, span.ytd-thumbnail-overlay-time-status-renderer');
                var dur = dEl ? (dEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
                items.push({
                    index: items.length + 1,
                    id: vid,
                    title: rawTitle || ('مقطع ' + (items.length + 1)),
                    url: 'https://www.youtube.com/watch?v=' + vid,
                    duration: dur,
                    thumbnail: 'https://i.ytimg.com/vi/' + vid + '/hqdefault.jpg',
                    selected: true
                });
            }
        } catch (e) {}
        return items;
    }

    function triggerDirectDownload(url, quality, mode, label, title, domItems) {
        var effectiveTitle = title || (mode === 'playlist_all' ? getPlaylistTitle() : '') || getVideoTitle();
        var ctx = getMediaContext();
        var targetUrl = (mode === 'single' && ctx && ctx.singleUrl) ? ctx.singleUrl : url;
        var itemsPayload = (mode === 'playlist_all') ? (Array.isArray(domItems) && domItems.length ? domItems : getPlaylistDomItems()) : null;

        // ALWAYS dispatch IPC FIRST so no DOM/CSP quirk can ever block a real download!
        sdnCall('download_url', [targetUrl, quality, mode, false, effectiveTitle, itemsPayload])
            .catch(function(err) {
                console.error('Download bridge error:', err);
            });

        try {
            showToast('جاري بدء تنزيل: ' + (effectiveTitle ? (effectiveTitle.length > 34 ? effectiveTitle.slice(0, 34) + '...' : effectiveTitle) : label), 'info');
            var txt = document.getElementById('sdnPanelText');
            var panel = document.getElementById('sdn-idm-panel');
            if (txt) txt.textContent = effectiveTitle ? ('🎵 ' + (effectiveTitle.length > 20 ? effectiveTitle.slice(0, 20) + '...' : effectiveTitle)) : 'جاري البدء...';
            if (panel) {
                panel.style.background = 'rgba(37, 99, 235, 0.96)';
                panel.style.borderColor = '#60a5fa';
            }
            if (window.updateSdnBrowserProgress) {
                var initialCount = (mode === 'playlist_all') ? 0 : 1;
                window.updateSdnBrowserProgress(0, 1, initialCount, 'جاري الاتصال بالمحرك...', effectiveTitle, null, mode === 'playlist_all');
            }
        } catch (uiErr) {
            console.warn('HUD update notice:', uiErr);
        }
    }

    function populateMenu(ctx) {
        var menu = getMenu();
        if (!menu) return;
        while (menu.firstChild) menu.removeChild(menu.firstChild);

        var curTitle = getVideoTitle();
        var header = createEl('div', '', 'display:flex; align-items:center; justify-content:space-between; padding:4px 8px 8px 8px; border-bottom:1px solid rgba(255,255,255,0.08); margin-bottom:4px;');
        var hTitle = createEl('span', '', 'font-size:12.5px; font-weight:600; color:#ffffff;', ctx.isPlaylist ? 'خيارات تحميل القائمة (AuraMedia)' : 'خيارات تنزيل الفيديو (AuraMedia)');
        var hClose = createEl('span', '', 'cursor:pointer; color:rgba(255,255,255,0.45); font-size:13px; padding:2px 6px; border-radius:6px; transition:all 0.15s;', '✕');
        hClose.onmouseenter = function() { hClose.style.color = '#ffffff'; hClose.style.background = 'rgba(255,255,255,0.1)'; };
        hClose.onmouseleave = function() { hClose.style.color = 'rgba(255,255,255,0.45)'; hClose.style.background = 'transparent'; };
        hClose.onclick = function(e) {
            e.stopPropagation();
            menu.style.display = 'none';
        };
        header.appendChild(hTitle);
        header.appendChild(hClose);
        menu.appendChild(header);

        function addSectionHeader(title) {
            var s = createEl('div', '', 'font-size:11px; font-weight:500; color:rgba(255,255,255,0.42); padding:6px 10px 2px 10px;');
            s.textContent = title;
            menu.appendChild(s);
        }

        function addItem(text, badgeText, callback) {
            var row = createEl('div', '', '');
            row.className = 'sdn-idm-menu-item';
            var label = createEl('span', '', 'color:#f4f4f5;', text);
            row.appendChild(label);
            if (badgeText) {
                var badge = createEl('span', '', '', badgeText);
                badge.className = 'sdn-menu-badge';
                row.appendChild(badge);
            }
            row.onclick = function(e) {
                e.stopPropagation();
                menu.style.display = 'none';
                callback();
            };
            menu.appendChild(row);
        }

        if (ctx.isPlaylist) {
            if (ctx.isWatch) {
                addSectionHeader('تحميل هذا الفيديو فقط:');
                addItem('فيديو بأعلى جودة متوفرة', 'Best', function() {
                    triggerDirectDownload(ctx.singleUrl, 'best', 'single', 'هذا الفيديو (أفضل جودة)', curTitle);
                });
                addItem('فيديو 1080p FHD لهذا المقطع', '1080p', function() {
                    triggerDirectDownload(ctx.singleUrl, '1080p', 'single', 'فيديو 1080p', curTitle);
                });
                addItem('فيديو 720p HD لهذا المقطع', '720p', function() {
                    triggerDirectDownload(ctx.singleUrl, '720p', 'single', 'فيديو 720p', curTitle);
                });
                addItem('استخراج صوت المقطع MP3', 'MP3', function() {
                    triggerDirectDownload(ctx.singleUrl, 'mp3', 'single', 'صوت MP3', curTitle);
                });
            }

            var plTitle = getPlaylistTitle() || curTitle || 'قائمة تشغيل';
            addSectionHeader('قائمة التشغيل كاملة:');
            addItem('تحميل كامل القائمة فيديو', 'All Video', function() {
                triggerDirectDownload(ctx.fullUrl, 'best', 'playlist_all', 'كامل قائمة التشغيل', plTitle, getPlaylistDomItems());
            });
            addItem('تحميل كامل القائمة MP3', 'All MP3', function() {
                triggerDirectDownload(ctx.fullUrl, 'mp3', 'playlist_all', 'كامل القائمة MP3', plTitle, getPlaylistDomItems());
            });
            addItem('تحديد عناصر معينة مخصصة...', 'مخصص', function() {
                showToast('📋 جاري فتح نافذة تحديد عناصر القائمة في AuraMedia...', 'info');
                sdnCall('send_to_main', [ctx.fullUrl, true, getPlaylistDomItems(), plTitle]);
            });
        } else {
            addSectionHeader('اختر الجودة للتنزيل المباشر:');
            addItem('فيديو 1080p Full HD (MP4)', '1080p', function() {
                triggerDirectDownload(ctx.singleUrl || ctx.fullUrl, '1080p', 'single', '1080p Full HD', curTitle);
            });
            addItem('فيديو 720p HD (MP4)', '720p', function() {
                triggerDirectDownload(ctx.singleUrl || ctx.fullUrl, '720p', 'single', '720p HD', curTitle);
            });
            addItem('أفضل جودة تلقائياً (Best)', 'Best', function() {
                triggerDirectDownload(ctx.singleUrl || ctx.fullUrl, 'best', 'single', 'أفضل جودة', curTitle);
            });
            addItem('فيديو 480p SD (حجم خفيف)', '480p', function() {
                triggerDirectDownload(ctx.singleUrl || ctx.fullUrl, '480p', 'single', '480p SD', curTitle);
            });
            addItem('استخراج الصوت MP3 (عالي النقاء)', 'MP3', function() {
                triggerDirectDownload(ctx.singleUrl || ctx.fullUrl, 'mp3', 'single', 'صوت MP3', curTitle);
            });
        }

        var div = createEl('div', '', 'border-top:1px solid rgba(255,255,255,0.08); margin:4px 2px;');
        menu.appendChild(div);

        addItem('🛑 إيقاف التنزيل الحالي', 'إيقاف', function() {
            if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress('🛑 تم إيقاف التنزيل فورياً');
            sdnCall('cancel_download', []);
            showToast('🛑 تم إيقاف التنزيل فورياً', 'info');
        });

        addItem('📁 فتح مجلد التنزيلات', 'مجلد', function() {
            var now = Date.now();
            if (window.__lastSdnOpenFolder && (now - window.__lastSdnOpenFolder < 1500)) return;
            window.__lastSdnOpenFolder = now;
            sdnCall('open_folder', []);
        });

        addItem('فتح وتعديل الرابط في محرك AuraMedia', '↗', function() {
            var targetUrl = (ctx.isWatch && !ctx.isPlaylistPage) ? (ctx.singleUrl || ctx.fullUrl) : ctx.fullUrl;
            sdnCall('send_to_main', [targetUrl, false]);
            showToast('✅ تم فتح الرابط في شاشة AuraMedia الرئيسية', 'success');
        });
    }

    function openMenuAt(rect, ctx) {
        var menu = getMenu();
        if (!menu) return;
        if (menu.style.display === 'flex') {
            menu.style.display = 'none';
            return;
        }
        populateMenu(ctx);
        menu.style.display = 'flex';

        var menuW = 295;
        var menuH = menu.offsetHeight || 280;

        var top = 70;
        var left = window.innerWidth - 315;

        if (rect) {
            if (rect.bottom + menuH + 10 <= window.innerHeight) {
                top = rect.bottom + 6;
            } else if (rect.top - menuH - 6 >= 10) {
                top = rect.top - menuH - 6;
            } else {
                top = Math.max(10, window.innerHeight - menuH - 10);
            }

            left = rect.right - menuW;
            if (left < 10) left = 10;
            if (left + menuW > window.innerWidth - 10) left = window.innerWidth - menuW - 10;
        }

        menu.style.top = top + 'px';
        menu.style.left = left + 'px';
    }

    // Draggable Floating IDM Widget Controller
    function makeDraggable(el) {
        if (el.__sdn_drag_attached) return;
        el.__sdn_drag_attached = true;

        var isDragging = false;
        var startX = 0, startY = 0;
        var initialLeft = 0, initialTop = 0;
        var hasMoved = false;

        // Apply saved position or default to top-right
        try {
            var saved = localStorage.getItem('sdn_idm_pos');
            if (saved) {
                var p = JSON.parse(saved);
                var maxL = Math.max(10, window.innerWidth - 180);
                var maxT = Math.max(10, window.innerHeight - 50);
                var l = Math.min(Math.max(10, p.left), maxL);
                var t = Math.min(Math.max(10, p.top), maxT);
                el.style.left = l + 'px';
                el.style.top = t + 'px';
                el.style.right = 'auto';
            } else {
                el.style.top = '66px';
                el.style.left = Math.max(10, window.innerWidth - 180) + 'px';
                el.style.right = 'auto';
            }
        } catch (e) {
            el.style.top = '66px';
            el.style.right = '24px';
        }

        function onPointerDown(e) {
            if (e.target && e.target.classList && e.target.classList.contains('sdn-panel-close')) {
                return;
            }
            isDragging = true;
            hasMoved = false;
            startX = (e.touches && e.touches[0] ? e.touches[0].clientX : e.clientX) || 0;
            startY = (e.touches && e.touches[0] ? e.touches[0].clientY : e.clientY) || 0;

            var r = el.getBoundingClientRect();
            initialLeft = r.left;
            initialTop = r.top;

            el.style.left = initialLeft + 'px';
            el.style.top = initialTop + 'px';
            el.style.right = 'auto';

            document.addEventListener('mousemove', onPointerMove, { passive: false });
            document.addEventListener('mouseup', onPointerUp, { passive: false });
            document.addEventListener('touchmove', onPointerMove, { passive: false });
            document.addEventListener('touchend', onPointerUp, { passive: false });
        }

        function onPointerMove(e) {
            if (!isDragging) return;
            var cx = (e.touches && e.touches[0] ? e.touches[0].clientX : e.clientX) || 0;
            var cy = (e.touches && e.touches[0] ? e.touches[0].clientY : e.clientY) || 0;
            var dx = cx - startX;
            var dy = cy - startY;

            if (Math.abs(dx) > 4 || Math.abs(dy) > 4) {
                hasMoved = true;
                el.classList.add('sdn-dragging');
            }

            if (hasMoved) {
                if (e.cancelable) e.preventDefault();
                var newL = initialLeft + dx;
                var newT = initialTop + dy;

                var maxL = Math.max(10, window.innerWidth - el.offsetWidth - 10);
                var maxT = Math.max(10, window.innerHeight - el.offsetHeight - 10);

                newL = Math.max(10, Math.min(newL, maxL));
                newT = Math.max(10, Math.min(newT, maxT));

                el.style.left = newL + 'px';
                el.style.top = newT + 'px';
            }
        }

        function onPointerUp(e) {
            if (!isDragging) return;
            isDragging = false;
            el.classList.remove('sdn-dragging');

            document.removeEventListener('mousemove', onPointerMove);
            document.removeEventListener('mouseup', onPointerUp);
            document.removeEventListener('touchmove', onPointerMove);
            document.removeEventListener('touchend', onPointerUp);

            if (hasMoved) {
                try {
                    var r = el.getBoundingClientRect();
                    localStorage.setItem('sdn_idm_pos', JSON.stringify({
                        left: Math.round(r.left),
                        top: Math.round(r.top)
                    }));
                } catch (err) {}
            }
        }

        el.addEventListener('mousedown', onPointerDown);
        el.addEventListener('touchstart', onPointerDown, { passive: true });

        el.addEventListener('click', function(e) {
            if (hasMoved) {
                e.stopPropagation();
                e.preventDefault();
                hasMoved = false;
                return;
            }
            if (e.target && e.target.classList && e.target.classList.contains('sdn-panel-close')) {
                return;
            }
            e.stopPropagation();
            openMenuAt(el.getBoundingClientRect(), getMediaContext());
        });
    }

    // Single Compact Draggable Floating IDM Widget
    function ensureIdmPanel(ctx) {
        var panel = document.getElementById('sdn-idm-panel');

        if (!ctx.active) {
            if (panel) panel.style.display = 'none';
            var m = document.getElementById('sdn-idm-menu');
            if (m) m.style.display = 'none';
            return;
        }

        var parent = document.body || document.documentElement;
        if (!parent) return;

        if (!panel) {
            panel = createEl('div', 'sdn-idm-panel');
            panel.title = 'اسحب لتغيير المكان، أو انقر لاختيار الجودة والتنزيل';
            parent.appendChild(panel);
            makeDraggable(panel);
        }

        var curUrl = ctx.singleUrl || ctx.fullUrl;
        var modeKey = (ctx.isPlaylist ? 'playlist' : 'single') + '_' + curUrl;

        if (panel.dataset.modeKey !== modeKey) {
            panel.dataset.modeKey = modeKey;
            while (panel.firstChild) panel.removeChild(panel.firstChild);

            var handle = createEl('span', '', '', '⠿');
            handle.className = 'sdn-drag-handle';
            handle.title = 'اسحب لتغيير مكان الزر في أي زاوية تفضلها';
            panel.appendChild(handle);

            var mainBtn = createEl('span', '', '');
            mainBtn.className = 'sdn-panel-btn';
            mainBtn.title = 'انقر لاختيار صيغة وجودة التنزيل';

            var icon = createEl('span', '', 'color:rgba(255,255,255,0.85); font-size:12px; margin-left:2px;', '↓');
            var txt = createEl('span', 'sdnPanelText', 'color:#ffffff; font-weight:600; font-size:12px; letter-spacing:0.2px;', ctx.isPlaylist ? 'تنزيل SDN (قائمة) ▾' : 'تنزيل SDN ▾');

            mainBtn.appendChild(icon);
            mainBtn.appendChild(txt);
            panel.appendChild(mainBtn);

            var dismiss = createEl('span', '', '', '✕');
            dismiss.className = 'sdn-panel-close';
            dismiss.title = 'إخفاء مؤقت لهذا الفيديو';
            dismiss.onclick = function(e) {
                e.stopPropagation();
                panel.style.display = 'none';
                var m = document.getElementById('sdn-idm-menu');
                if (m) m.style.display = 'none';
                window.__sdn_dismissed_url = window.location.href;
            };
            panel.appendChild(dismiss);
        }

        if (window.__sdn_dismissed_url && window.__sdn_dismissed_url === window.location.href) {
            panel.style.display = 'none';
            return;
        }

        panel.style.display = 'inline-flex';
    }

    function ensureBottomBar() {
        var bar = document.getElementById('sdn-bottom-dl-bar');
        if (!bar) {
            var parent = document.body || document.documentElement;
            if (!parent) return null;
            // 100% TrustedHTML-safe DOM construction (ZERO innerHTML — works under YouTube strict CSP!)
            bar = createEl('div', 'sdn-bottom-dl-bar');

            var topRow = createEl('div', '', '');
            topRow.className = 'sdn-dl-bar-top';

            var titleEl = createEl('div', 'sdnBarTitle', '', 'جاري التحضير...');
            titleEl.className = 'sdn-dl-bar-title';

            var statsEl = createEl('div', '', '');
            statsEl.className = 'sdn-dl-bar-stats';
            var speedEl = createEl('span', 'sdnBarSpeed', '', '');
            var pctEl = createEl('span', 'sdnBarPct', '', '0%');
            statsEl.appendChild(speedEl);
            statsEl.appendChild(pctEl);

            topRow.appendChild(titleEl);
            topRow.appendChild(statsEl);

            var progWrap = createEl('div', '', '');
            progWrap.className = 'sdn-dl-bar-progress-container';
            var progFill = createEl('div', 'sdnBarFill', '');
            progFill.className = 'sdn-dl-bar-progress-fill';
            progWrap.appendChild(progFill);

            var bottomRow = createEl('div', '', '');
            bottomRow.className = 'sdn-dl-bar-bottom';
            var counterEl = createEl('div', 'sdnBarCounter', '', 'جاري الاتصال بالمحرك...');
            counterEl.className = 'sdn-dl-bar-counter';

            var actionsEl = createEl('div', 'sdnBarActions', '');
            actionsEl.className = 'sdn-dl-bar-actions';

            var openBtn = createEl('button', 'sdnBarOpenBtn', 'background:rgba(59,130,246,0.22); color:#dbeafe; border:1px solid rgba(147,197,253,0.32); backdrop-filter:blur(8px); -webkit-backdrop-filter:blur(8px); border-radius:8px; padding:4px 10px; font-size:11.5px; font-weight:700; cursor:pointer; display:inline-flex; align-items:center; gap:4px;', '📂 فتح المجلد');
            openBtn.onclick = function(e) {
                e.stopPropagation();
                sdnCall('open_folder', [window.__sdn_active_folder || null]);
            };

            var cancelBtn = createEl('button', 'sdnBarCancelBtn', '', '🛑 إيقاف');
            cancelBtn.className = 'sdn-dl-btn-cancel';
            cancelBtn.onclick = function(e) {
                e.stopPropagation();
                sdnCall('cancel_download', []);
                cancelBtn.disabled = true;
                cancelBtn.style.opacity = '0.5';
                if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress('🛑 تم إيقاف التنزيل فورياً');
            };

            var closeBtn = createEl('button', 'sdnBarCloseBtn', 'background:rgba(255,255,255,0.12); color:#e2e8f0; border:none; border-radius:8px; padding:4px 9px; font-size:11.5px; font-weight:700; cursor:pointer; display:none;', '✕');
            closeBtn.onclick = function(e) {
                e.stopPropagation();
                bar.style.display = 'none';
                var t = document.getElementById('sdn-toast');
                if (t) t.style.bottom = '26px';
            };

            actionsEl.appendChild(openBtn);
            actionsEl.appendChild(cancelBtn);
            actionsEl.appendChild(closeBtn);

            bottomRow.appendChild(counterEl);
            bottomRow.appendChild(actionsEl);

            bar.appendChild(topRow);
            bar.appendChild(progWrap);
            bar.appendChild(bottomRow);
            parent.appendChild(bar);
        }
        return bar;
    }

    window.updateSdnBrowserProgress = function(percent, pIndex, pCount, speedStr, itemTitle, folderPath, forcePlaylist) {
        clearTimeout(window.__sdn_bar_timer);
        clearTimeout(window.__sdn_panel_timer);
        if (folderPath) window.__sdn_active_folder = folderPath;

        var bar = ensureBottomBar();
        if (bar) {
            bar.style.display = 'flex';
            bar.style.borderColor = 'rgba(255, 255, 255, 0.22)';
            bar.style.boxShadow = '';

            var t = document.getElementById('sdn-toast');
            if (t) t.style.bottom = '118px';

            var titleEl = document.getElementById('sdnBarTitle');
            var speedEl = document.getElementById('sdnBarSpeed');
            var pctEl = document.getElementById('sdnBarPct');
            var fillEl = document.getElementById('sdnBarFill');
            var counterEl = document.getElementById('sdnBarCounter');
            var cancelBtn = document.getElementById('sdnBarCancelBtn');
            var openBtn = document.getElementById('sdnBarOpenBtn');
            var closeBtn = document.getElementById('sdnBarCloseBtn');

            if (cancelBtn) {
                cancelBtn.disabled = false;
                cancelBtn.style.opacity = '1';
                cancelBtn.style.display = 'inline-flex';
            }
            if (openBtn) {
                openBtn.style.display = 'inline-flex';
                openBtn.style.background = 'rgba(59,130,246,0.18)';
                openBtn.style.color = '#93c5fd';
            }
            if (closeBtn) closeBtn.style.display = 'none';

            var numPct = Math.max(0, Math.min(100, parseFloat(percent) || 0));
            var curIdx = parseInt(pIndex, 10) || 1;
            var total = parseInt(pCount, 10) || 0;
            var isPl = Boolean(forcePlaylist || total > 1 || curIdx > 1);

            if (isPl) {
                var overallPct = Math.max(0, Math.min(100, Math.round(numPct)));
                var cleanTrack = itemTitle ? ('🎵 الآن: ' + itemTitle) : ('قائمة التشغيل (' + curIdx + (total > 1 ? '/' + total : '') + ')');
                if (titleEl) titleEl.textContent = cleanTrack;
                if (speedEl) speedEl.textContent = speedStr ? speedStr + ' • ' : '';
                if (pctEl) pctEl.textContent = overallPct + '%';
                if (fillEl) {
                    fillEl.style.width = Math.max(2, overallPct) + '%';
                    fillEl.style.background = 'linear-gradient(90deg, #2563eb, #38bdf8)';
                }
                if (counterEl) {
                    if (total > 1) {
                        var doneCnt = Math.max(0, curIdx - 1);
                        var remCnt = Math.max(0, total - doneCnt);
                        counterEl.textContent = 'المقطع ' + curIdx + ' من ' + total + '  •  اكتمل ' + doneCnt + '  •  متبقي ' + remCnt;
                    } else {
                        counterEl.textContent = 'جاري تجهيز قائمة التشغيل وتنزيل المقطع رقم ' + curIdx + '...';
                    }
                }
            } else {
                if (titleEl) titleEl.textContent = itemTitle ? ('🎵 ' + itemTitle) : 'جاري التنزيل المباشر...';
                if (speedEl) speedEl.textContent = speedStr ? speedStr + ' • ' : '';
                if (pctEl) pctEl.textContent = Math.round(numPct) + '%';
                if (fillEl) {
                    fillEl.style.width = Math.max(2, numPct) + '%';
                    fillEl.style.background = 'linear-gradient(90deg, #2563eb, #38bdf8)';
                }
                if (counterEl) counterEl.textContent = 'جاري التنزيل والمعالجة الفورية...';
            }
        }

        var panel = document.getElementById('sdn-idm-panel');
        var txt = document.getElementById('sdnPanelText');
        if (txt) {
            var roundPct = Math.round(percent || 0);
            var hasMulti = (parseInt(pCount, 10) || 0) > 1;
            if (hasMulti) {
                var shortT = itemTitle ? ((itemTitle.length > 16 ? itemTitle.slice(0, 16) + '..' : itemTitle) + ' ') : '';
                txt.textContent = shortT + '(' + (pIndex || 1) + '/' + pCount + ') ' + roundPct + '%';
            } else {
                var shortS = itemTitle ? ((itemTitle.length > 20 ? itemTitle.slice(0, 20) + '..' : itemTitle) + ' ') : '';
                txt.textContent = shortS + roundPct + '%';
            }
        }
        if (panel) {
            panel.style.background = 'rgba(37, 99, 235, 0.56)';
            panel.style.borderColor = 'rgba(147, 197, 253, 0.55)';
            panel.style.boxShadow = '0 6px 20px rgba(37, 99, 235, 0.28)';
        }
    };

    window.resetSdnBrowserProgress = function(doneMsg, folderPath) {
        if (folderPath) window.__sdn_active_folder = folderPath;
        clearTimeout(window.__sdn_bar_timer);
        clearTimeout(window.__sdn_panel_timer);

        var bar = document.getElementById('sdn-bottom-dl-bar');
        var isWarn = Boolean(doneMsg && doneMsg.indexOf('⚠️') !== -1);
        var isErrOrStop = Boolean(doneMsg && (doneMsg.indexOf('🛑') !== -1 || doneMsg.indexOf('❌') !== -1));

        if (bar) {
            var titleEl = document.getElementById('sdnBarTitle');
            var speedEl = document.getElementById('sdnBarSpeed');
            var pctEl = document.getElementById('sdnBarPct');
            var fillEl = document.getElementById('sdnBarFill');
            var counterEl = document.getElementById('sdnBarCounter');
            var cancelBtn = document.getElementById('sdnBarCancelBtn');
            var openBtn = document.getElementById('sdnBarOpenBtn');
            var closeBtn = document.getElementById('sdnBarCloseBtn');

            if (cancelBtn) cancelBtn.style.display = 'none';
            if (closeBtn) closeBtn.style.display = 'inline-flex';
            if (speedEl) speedEl.textContent = '';

            if (doneMsg && !isErrOrStop && !isWarn) {
                bar.style.display = 'flex';
                bar.style.borderColor = 'rgba(16, 185, 129, 0.65)';
                if (titleEl) titleEl.textContent = doneMsg;
                if (pctEl) pctEl.textContent = '100%';
                if (fillEl) {
                    fillEl.style.width = '100%';
                    fillEl.style.background = '#10b981';
                }
                if (counterEl) counterEl.textContent = 'اكتمل التنزيل بنجاح وتم حفظ الملفات في المجلد.';
                if (openBtn) {
                    openBtn.style.display = 'inline-flex';
                    openBtn.style.background = '#10b981';
                    openBtn.style.color = '#ffffff';
                }
                window.__sdn_bar_timer = setTimeout(function() {
                    if (bar) bar.style.display = 'none';
                    var t = document.getElementById('sdn-toast');
                    if (t) t.style.bottom = '26px';
                }, 9000);
            } else if (doneMsg && isWarn) {
                bar.style.display = 'flex';
                bar.style.borderColor = 'rgba(245, 158, 11, 0.65)';
                if (titleEl) titleEl.textContent = doneMsg;
                if (pctEl) pctEl.textContent = '';
                if (fillEl) {
                    fillEl.style.width = '100%';
                    fillEl.style.background = '#f59e0b';
                }
                if (counterEl) counterEl.textContent = 'تنبيه من محرك AuraMedia.';
                window.__sdn_bar_timer = setTimeout(function() {
                    if (bar) bar.style.display = 'none';
                    var t = document.getElementById('sdn-toast');
                    if (t) t.style.bottom = '26px';
                }, 5000);
            } else if (doneMsg) {
                bar.style.display = 'flex';
                bar.style.borderColor = 'rgba(239, 68, 68, 0.65)';
                if (titleEl) titleEl.textContent = doneMsg;
                if (pctEl) pctEl.textContent = '';
                if (fillEl) {
                    fillEl.style.width = '0%';
                    fillEl.style.background = '#ef4444';
                }
                if (counterEl) counterEl.textContent = 'تم إيقاف أو إلغاء التنزيل.';
                window.__sdn_bar_timer = setTimeout(function() {
                    if (bar) bar.style.display = 'none';
                    var t = document.getElementById('sdn-toast');
                    if (t) t.style.bottom = '26px';
                }, 4000);
            } else {
                bar.style.display = 'none';
                var t = document.getElementById('sdn-toast');
                if (t) t.style.bottom = '26px';
            }
        }

        var panel = document.getElementById('sdn-idm-panel');
        var txt = document.getElementById('sdnPanelText');
        if (txt) {
            if (doneMsg) {
                txt.textContent = doneMsg.length > 26 ? doneMsg.slice(0, 26) + '...' : doneMsg;
            } else {
                var ctxEarly = getMediaContext();
                txt.textContent = ctxEarly.isPlaylist ? 'تنزيل AuraMedia (قائمة) ▾' : 'تنزيل AuraMedia ▾';
            }
        }
        if (panel) {
            if (isErrOrStop) {
                panel.style.background = 'rgba(220, 38, 38, 0.95)';
                panel.style.borderColor = '#ef4444';
            } else if (isWarn) {
                panel.style.background = 'rgba(217, 119, 6, 0.95)';
                panel.style.borderColor = '#f59e0b';
            } else if (doneMsg) {
                panel.style.background = 'rgba(16, 185, 129, 0.95)';
                panel.style.borderColor = '#10b981';
            }
        }
        window.__sdn_panel_timer = setTimeout(function() {
            if (panel) {
                panel.style.background = 'rgba(20, 20, 24, 0.92)';
                panel.style.borderColor = 'rgba(255, 255, 255, 0.18)';
                panel.style.boxShadow = '0 4px 18px rgba(0, 0, 0, 0.55)';
            }
            if (txt) {
                var ctx = getMediaContext();
                txt.textContent = ctx.isPlaylist ? 'تنزيل AuraMedia (قائمة) ▾' : 'تنزيل AuraMedia ▾';
            }
        }, doneMsg ? 3500 : 200);
    };

    // ================================================================
    // Ultra-Fast Zero-Delay Ad Defuser & Skipper
    // ================================================================
    function dismissAdsAndDialogs() {
        try {
            var player = document.getElementById('movie_player') || document.querySelector('.html5-video-player');
            var isAdActive = false;

            if (player) {
                if (typeof player.getAdState === 'function') {
                    isAdActive = player.getAdState() > 0;
                }
                if (!isAdActive && player.classList && (player.classList.contains('ad-showing') || player.classList.contains('ad-interrupting'))) {
                    isAdActive = true;
                }
            }

            if (!isAdActive && document.querySelector('.video-ads.ytp-ad-module:not(:empty), .ytp-ad-player-overlay, .ytp-ad-text, .ytp-ad-preview-text')) {
                isAdActive = true;
            }

            var video = (player && player.querySelector('video')) || document.querySelector('video.html5-main-video') || document.querySelector('video');

            if (isAdActive && video) {
                if (!video.muted) {
                    video.muted = true;
                    video.__sdn_ad_muted = true;
                }

                var skipSelectors = [
                    '.ytp-ad-skip-button',
                    '.ytp-ad-skip-button-modern',
                    '.ytp-skip-ad-button',
                    '.ytp-ad-skip-button-slot',
                    'button.ytp-ad-skip-button-modern',
                    '.ytp-ad-overlay-close-button',
                    '#dismiss-button'
                ];
                for (var s = 0; s < skipSelectors.length; s++) {
                    var btn = document.querySelector(skipSelectors[s]);
                    if (btn) {
                        try { btn.click(); } catch (e) {}
                    }
                }

                if (player && typeof player.skipAd === 'function') {
                    try { player.skipAd(); } catch (e) {}
                }

                video.playbackRate = 16.0;

                if (video.duration && !isNaN(video.duration) && isFinite(video.duration) && video.duration < 180) {
                    var adKey = (video.currentSrc || '') + '_' + Math.floor(video.duration);
                    if (video.__sdn_last_skipped_ad !== adKey) {
                        video.__sdn_last_skipped_ad = adKey;
                        try {
                            video.currentTime = video.duration;
                        } catch (e) {}
                    }
                }

                if (video.paused) {
                    try { video.play(); } catch (e) {}
                }
            } else if (!isAdActive && video) {
                if (video.playbackRate > 2.0) {
                    video.playbackRate = 1.0;
                }
                if (video.__sdn_ad_muted) {
                    video.muted = false;
                    video.__sdn_ad_muted = false;
                }
            }

            var enforcement = document.querySelector('ytd-enforcement-message-view-model, tp-yt-paper-dialog:has(ytd-enforcement-message-view-model), tp-yt-iron-overlay-backdrop');
            if (enforcement) {
                try { enforcement.remove(); } catch (e) {}
                var playBtn = document.querySelector('.ytp-play-button');
                if (playBtn && playBtn.getAttribute('data-title-no-tooltip') === 'Play') {
                    try { playBtn.click(); } catch (e) {}
                }
                if (video && video.paused) {
                    try { video.play(); } catch (e) {}
                }
            }

            var overlayClose = document.querySelector('.ytp-ad-overlay-close-button');
            if (overlayClose) {
                try { overlayClose.click(); } catch (e) {}
            }
        } catch (e) {}
    }

    window.dismissAdsAndDialogs = dismissAdsAndDialogs;

    function loopTick() {
        try {
            ensureStyles();
            var ctx = getMediaContext();
            ensureIdmPanel(ctx);

            if (!window.pywebview) window.pywebview = {};
            if (!window.pywebview.api) window.pywebview.api = {};
            for (var _bi = 0; _bi < _sdnBridgeFuncs.length; _bi++) {
                var _bfn = _sdnBridgeFuncs[_bi];
                if (typeof window.pywebview.api[_bfn] !== 'function') {
                    (function(fn) {
                        var stub = function() {
                            var args = Array.prototype.slice.call(arguments);
                            return sdnCall(fn, args);
                        };
                        stub.__is_sdn_stub = true;
                        window.pywebview.api[fn] = stub;
                    })(_bfn);
                }
            }

            var old1 = document.getElementById('sdn-title-dl-bar');
            if (old1) old1.remove();
            var old2 = document.getElementById('sdn-player-badge');
            if (old2) old2.remove();
            var old3 = document.getElementById('sdn-action-pill-btn');
            if (old3) old3.remove();

            dismissAdsAndDialogs();
        } catch (e) {}
    }

    window.sdnLoopTick = loopTick;
    loopTick();

    if (!window.__sdn_events_hooked) {
        window.__sdn_events_hooked = true;
        setInterval(loopTick, 200);

        try {
            var observer = new MutationObserver(function() {
                loopTick();
            });
            observer.observe(document.documentElement || document.body, {
                childList: true,
                subtree: true,
                attributes: true,
                attributeFilter: ['class', 'src']
            });
        } catch (e) {}

        ['yt-navigate-start', 'yt-navigate-finish', 'yt-page-data-updated', 'spfdone', 'popstate'].forEach(function(ev) {
            window.addEventListener(ev, function() {
                if (window.__sdn_dismissed_url && window.__sdn_dismissed_url !== window.location.href) {
                    window.__sdn_dismissed_url = null;
                }
                loopTick();
            });
        });

        window.addEventListener('resize', function() {
            var p = document.getElementById('sdn-idm-panel');
            if (p && p.style.left && p.style.left !== 'auto') {
                var curL = parseInt(p.style.left, 10);
                var curT = parseInt(p.style.top, 10);
                var maxL = Math.max(10, window.innerWidth - (p.offsetWidth || 150) - 10);
                var maxT = Math.max(10, window.innerHeight - (p.offsetHeight || 36) - 10);
                if (curL > maxL) p.style.left = maxL + 'px';
                if (curT > maxT) p.style.top = maxT + 'px';
            }
        });

        window.addEventListener('keydown', function(e) {
            if ((e.ctrlKey || e.altKey) && (e.key === 'd' || e.key === 'D' || e.key === 'ي')) {
                e.preventDefault();
                var ctx = getMediaContext();
                if (ctx.active) {
                    var p = document.getElementById('sdn-idm-panel');
                    openMenuAt(p ? p.getBoundingClientRect() : null, ctx);
                }
            }
        });
    }

    return 'FULL_RUN_OK';
})();
"""


def _adblock_script() -> str:
    """Return the injected browser script with the native IPC auth token filled in.

    The ``sdn.internal`` virtual-URL handler rejects any request that does not
    carry ``_NATIVE_IPC_SECRET``, so the ``__SDN_IPC_TOKEN__`` placeholder has to
    be replaced before every injection point.
    """
    return YOUTUBE_IDM_ADBLOCK_SCRIPT.replace('__SDN_IPC_TOKEN__', _NATIVE_IPC_SECRET)


# ============================================================
# ULTRA LOGGING & DIAGNOSTICS
# ============================================================
try:
    from app_logger import setup_logger, log_exception, get_diagnostic_info, cleanup_old_logs
except ImportError:
    # Fallback: simple logger if module not found (bare setup)
    import logging as _logging
    def setup_logger(name="SDN"): 
        _logging.basicConfig(level=_logging.DEBUG)
        return _logging.getLogger(name)
    def log_exception(logger, msg="Error"): logger.exception(msg)
    def get_diagnostic_info(): return {}
    def cleanup_old_logs(): pass

_log = setup_logger("SDN.Main")
_log.info("═" * 60)
_log.info(f"SDN v{CURRENT_APP_VERSION} - STARTING")
_log.info("═" * 60)

# ============================================================
# ULTRA PERFORMANCE: Windows API optimizations
# ============================================================
# Keep normal OS scheduling priority so Python worker threads (yt-dlp/FFmpeg)
# never starve Windows DWM or WebView2 GPU/Renderer child processes.

try:
    # Set AppUserModelID for Windows taskbar grouping
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"SDN.App.{CURRENT_APP_VERSION}")
except Exception as e:
    _log.debug(f"AppUserModelID not set: {e}")

# ============================================================
# إصلاح مشكلة البحث عن ملفات win-arm64 / WebView2
# ============================================================
try:
    _orig_interop_dll_path = webview.util.interop_dll_path
    def _safe_interop_dll_path(dll_name: str) -> str:
        try:
            return _orig_interop_dll_path(dll_name)
        except Exception:
            if hasattr(sys, '_MEIPASS'):
                base = sys._MEIPASS
                candidate = os.path.join(base, dll_name)
                if os.path.exists(candidate):
                    return candidate
                candidate_runtime = os.path.join(base, 'webview', 'lib', 'runtimes', dll_name, 'native')
                if os.path.exists(candidate_runtime):
                    return candidate_runtime
            if dll_name in ('win-arm64', 'win-x64', 'win-x86'):
                return sys._MEIPASS if hasattr(sys, '_MEIPASS') else '.'
            raise
    webview.util.interop_dll_path = _safe_interop_dll_path
    _log.debug("WebView2 DLL path hook installed")
except Exception as e:
    _log.warning(f"WebView2 DLL hook not installed: {e}")

# Fix pywebview BottleServer caching bug: bottle.static_file() returns a fresh HTTPResponse
# that drops Cache-Control headers set on bottle.response, causing WebView2 to serve stale
# cached index.html after hot-patch updates on DEFAULT_HTTP_PORT.
try:
    import bottle as _bottle
    if not getattr(_bottle.static_file, '_sdn_nocache_wrapped', False):
        _orig_bottle_static_file = _bottle.static_file
        def _sdn_nocache_static_file(*args, **kwargs):
            resp = _orig_bottle_static_file(*args, **kwargs)
            try:
                resp.set_header('Cache-Control', 'no-cache, no-store, must-revalidate')
                resp.set_header('Pragma', 'no-cache')
                resp.set_header('Expires', '0')
            except Exception:
                pass
            return resp
        _sdn_nocache_static_file._sdn_nocache_wrapped = True
        _bottle.static_file = _sdn_nocache_static_file
except Exception:
    pass

# ============================================================
# ULTRA ADBLOCK: Native WebView2 request interception
# Blocks doubleclick, tracking, and ad beacons before any byte leaves the machine
# ============================================================
try:
    import webview.platforms.edgechromium as _ec
    _orig_web_resource_req = _ec.EdgeChrome.on_web_resource_request
    _orig_web_resource_resp = _ec.EdgeChrome.on_web_resource_response
    _orig_on_webview_ready = _ec.EdgeChrome.on_webview_ready
    _orig_on_script_notify = _ec.EdgeChrome.on_script_notify

    _NATIVE_AD_DOMAINS = (
        'doubleclick.net',
        'googleads.g.doubleclick.net',
        '/api/stats/ads',
        '/pagead/',
        '/youtubei/v1/player/ad_break',
        '/pcs/view',
        '/ptracking',
    )

    def _dispatch_native_ipc_params(cmd, params):
        api = _global_downloader_api
        if not api:
            return
        if cmd == 'download':
            dl_url = str(params.get('url') or '').strip()
            dl_quality = str(params.get('quality') or 'best').strip()
            dl_mode = str(params.get('mode') or 'single').strip()
            dl_force = str(params.get('force') or '0') in ('1', 'true', 'True')
            dl_title = str(params.get('title') or '').strip()
            dl_items = params.get('items') if isinstance(params.get('items'), list) else None
            _log.info(
                f"Native IPC dispatching quick_download: url={dl_url}, quality={dl_quality}, "
                f"mode={dl_mode}, title={dl_title}, dom_items={len(dl_items) if dl_items else 0}"
            )
            threading.Thread(
                target=api.quick_download_from_browser,
                args=(dl_url, dl_quality, dl_mode, dl_force, dl_title),
                kwargs={'playlist_items_data': dl_items},
                daemon=True,
                name="SDN-IPC-Download"
            ).start()
        elif cmd == 'cancel':
            _log.info("Native IPC dispatching cancel_download")
            threading.Thread(target=api.cancel_download, daemon=True, name="SDN-IPC-Cancel").start()
        elif cmd == 'send_to_main':
            dl_url = str(params.get('url') or '').strip()
            auto_pl = str(params.get('auto') or '0') in ('1', 'true', 'True')
            dl_items = params.get('items') if isinstance(params.get('items'), list) else None
            dl_title = str(params.get('title') or '').strip() or None
            _log.info(
                f"Native IPC dispatching send_to_main: url={dl_url}, auto={auto_pl}, "
                f"dom_items={len(dl_items) if dl_items else 0}"
            )
            threading.Thread(
                target=api.load_url_in_main,
                args=(dl_url, auto_pl),
                kwargs={'playlist_items_data': dl_items, 'playlist_title': dl_title},
                daemon=True,
                name="SDN-IPC-SendMain"
            ).start()
        elif cmd == 'open_folder':
            folder_p = params.get('path') or None
            threading.Thread(target=api.open_folder, args=(folder_p,), daemon=True, name="SDN-IPC-OpenFolder").start()
        elif cmd == 'locate_file':
            file_p = params.get('path') or None
            threading.Thread(target=api.locate_file, args=(file_p,), daemon=True, name="SDN-IPC-Locate").start()

    def _sdn_on_script_notify(self, sender, args):
        """Intercept WebView2 postMessage calls from SDN YouTube browser before pywebview unpacks them."""
        try:
            raw = None
            try:
                raw = args.get_WebMessageAsJson()
            except Exception:
                try:
                    raw = args.TryGetWebMessageAsString()
                except Exception:
                    raw = getattr(args, 'WebMessageAsJson', None)
            if raw:
                payload = json.loads(str(raw))
                if isinstance(payload, str):
                    try:
                        payload = json.loads(payload)
                    except Exception:
                        payload = None
                if isinstance(payload, dict) and payload.get('__sdn_ipc'):
                    token = str(payload.get('token') or '')
                    if not secrets.compare_digest(token, _NATIVE_IPC_SECRET):
                        _log.warning("WebView2 native IPC rejected: invalid token")
                        return
                    cmd = str(payload.get('cmd') or '').strip()
                    _log.info(f"WebView2 native IPC received: cmd={cmd}")
                    _dispatch_native_ipc_params(cmd, payload)
                    return
        except Exception as _e_wm:
            _log.debug(f"WebView2 native IPC parse note: {_e_wm}")
        return _orig_on_script_notify(self, sender, args)

    def _native_adblock_on_web_resource_request(self, sender, args):
        try:
            win_obj = getattr(self, 'pywebview_window', None)
            # Fast-path bypass on the main local UI window: avoids expensive .NET header
            # enumeration & Python GIL contention on the WinForms UI thread for local assets/MP3 chunks.
            if win_obj is not None and not getattr(win_obj, '_is_sdn_youtube_browser', False):
                win_title = str(getattr(win_obj, 'title', '') or '')
                if 'متصفح YouTube' not in win_title:
                    return

            raw_uri = str(args.Request.Uri)
            uri_lower = raw_uri.lower()

            if 'sdn.internal' in uri_lower:
                _parsed_req = urllib.parse.urlsplit(raw_uri)
                if _parsed_req.scheme.lower() == "https" and (_parsed_req.hostname or "").lower() == "sdn.internal":
                    try:
                        q = urllib.parse.parse_qs(_parsed_req.query)
                        cmd = q.get('cmd', [''])[0]
                        _log.info(f"Native sdn.internal IPC intercepted: cmd={cmd}")

                        headers = (
                            "Content-Type: application/json\r\n"
                            "Access-Control-Allow-Origin: *\r\n"
                            "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
                            "Access-Control-Allow-Headers: *\r\n"
                        )

                        token = q.get('token', [''])[0]
                        if not secrets.compare_digest(token, _NATIVE_IPC_SECRET):
                            _log.warning("Native sdn.internal IPC rejected: invalid or missing auth token")
                            args.Response = sender.Environment.CreateWebResourceResponse(None, 403, "Forbidden", "Invalid IPC token")
                            return

                        args.Response = sender.Environment.CreateWebResourceResponse(None, 200, "OK", headers)
                        flat_params = {k: (v[0] if v else '') for k, v in q.items()}
                        _dispatch_native_ipc_params(cmd, flat_params)
                    except Exception as _e_ipc:
                        _log.error(f"Error handling sdn.internal IPC: {_e_ipc}")
                    return

            for pattern in _NATIVE_AD_DOMAINS:
                if pattern in uri_lower:
                    args.Response = sender.Environment.CreateWebResourceResponse(None, 204, 'No Content', '')
                    return
        except Exception:
            pass
        # Only forward to pywebview's slow header-enumerating handler when listeners exist
        try:
            evt = getattr(getattr(self, 'pywebview_window', None), 'events', None)
            req_evt = getattr(evt, 'request_sent', None)
            if req_evt is not None and len(getattr(req_evt, '_items', ()) or ()):
                _orig_web_resource_req(self, sender, args)
        except Exception:
            pass

    def _fast_on_web_resource_response(self, sender, args):
        # Skip enumerating every HTTP response header on the WinForms STA thread unless a listener is attached
        try:
            evt = getattr(getattr(self, 'pywebview_window', None), 'events', None)
            resp_evt = getattr(evt, 'response_received', None)
            if resp_evt is not None and len(getattr(resp_evt, '_items', ()) or ()):
                _orig_web_resource_resp(self, sender, args)
        except Exception:
            pass

    def _custom_on_webview_ready(self, sender, args):
        if args.IsSuccess and sender.CoreWebView2:
            win_obj = getattr(self, 'pywebview_window', None)
            win_title = str(getattr(win_obj, 'title', '') or '')
            is_yt_win = bool(
                getattr(win_obj, '_is_sdn_youtube_browser', False)
                or 'متصفح YouTube' in win_title
            )
            if is_yt_win:
                try:
                    sender.CoreWebView2.AddScriptToExecuteOnDocumentCreatedAsync(_adblock_script())
                except Exception as _ex:
                    _log.debug(f"DocumentCreatedAsync injection note: {_ex}")
        _orig_on_webview_ready(self, sender, args)

    _ec.EdgeChrome.on_web_resource_request = _native_adblock_on_web_resource_request
    _ec.EdgeChrome.on_web_resource_response = _fast_on_web_resource_response
    _ec.EdgeChrome.on_webview_ready = _custom_on_webview_ready
    _ec.EdgeChrome.on_script_notify = _sdn_on_script_notify
    _log.debug("WebView2 native adblock filter, on_script_notify IPC and early script injection installed successfully")
except Exception as _e_native_ad:
    _log.debug(f"WebView2 native adblock hook skipped: {_e_native_ad}")

# ============================================================
# ULTRA PERFORMANCE: Pre-cache heavy imports in background
# ============================================================
_preload_done = threading.Event()

def _preload_heavy_modules():
    """Pre-load yt-dlp and other heavy modules in background thread for instant first-use"""
    modules_to_preload = [
        ('downloader', ['MediaDownloader', 'validate_link', 'clean_error_message', 'auto_update_ytdlp']),
        ('yt_dlp', []),
        ('urllib.request', []),
        ('json', []),
    ]
    for mod_name, _ in modules_to_preload:
        try:
            __import__(mod_name)
            _log.debug(f"Pre-loaded: {mod_name}")
        except Exception as e:
            _log.debug(f"Pre-load skipped {mod_name}: {e}")
    _preload_done.set()
    _log.info("Module pre-loading complete")
    try:
        import downloader as _dl_boot
        _dl_boot.ensure_fast_js_runtime_async()
    except Exception:
        pass

threading.Thread(target=_preload_heavy_modules, daemon=True, name="Preloader").start()


def get_clipboard_text():
    """
    تسترجع النص المخزن في الحافظة بشكل آمن 100% وبدون أي انهيار للنظام
    Ultra: faster direct Win32 API call with single-try optimization
    """
    try:
        user32 = ctypes.windll.user32
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.CloseClipboard.argtypes = []

        for _ in range(3):
            if user32.OpenClipboard(None):
                try:
                    handle = user32.GetClipboardData(13) # CF_UNICODETEXT
                    if handle:
                        val = ctypes.c_wchar_p(handle).value
                        if val and isinstance(val, str):
                            return val.strip()
                finally:
                    user32.CloseClipboard()
                break
            time.sleep(0.02)
    except Exception as e:
        _log.debug(f"Clipboard read failed: {e}")
    return ""


# Only real browser extensions may talk to the loopback bridge. Regular web
# pages (and scripts embedded in them) must never be able to inject URLs.
EXTENSION_ORIGIN_PREFIXES = (
    "chrome-extension://",
    "moz-extension://",
    "safari-web-extension://",
    "ms-browser-extension://",
    "edge-extension://",
)

_SETUP_PAGE_NONCE = secrets.token_urlsafe(24)


def _is_allowed_extension_origin(origin: str) -> bool:
    origin = (origin or "").strip().lower()
    return any(origin.startswith(prefix) for prefix in EXTENSION_ORIGIN_PREFIXES)


def _is_local_setup_origin(origin: str) -> bool:
    origin = (origin or "").strip().lower().rstrip("/")
    return origin in ("http://127.0.0.1:4567", "http://localhost:4567")


def _find_installed_chromium_browser():
    """Locate Google Chrome, Microsoft Edge, Brave, or Opera executable on Windows."""
    import winreg
    browsers = [
        ("Google Chrome", "chrome://extensions", "chrome.exe", [
            os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
        ]),
        ("Microsoft Edge", "edge://extensions", "msedge.exe", [
            os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Microsoft", "Edge", "Application", "msedge.exe"),
            os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Microsoft", "Edge", "Application", "msedge.exe"),
        ]),
        ("Brave", "brave://extensions", "brave.exe", [
            os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "BraveSoftware", "Brave-Browser", "Application", "brave.exe"),
        ]),
        ("Opera", "opera://extensions", "opera.exe", [
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Opera", "opera.exe"),
        ]),
    ]
    for name, ext_url, reg_exe, paths in browsers:
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{reg_exe}") as k:
                    val, _ = winreg.QueryValueEx(k, None)
                    clean_val = os.path.expandvars(str(val or "")).strip().strip('"')
                    if clean_val and os.path.isfile(clean_val):
                        return name, clean_val, ext_url
            except OSError:
                pass
        for p in paths:
            clean_p = os.path.expandvars(str(p or "")).strip().strip('"')
            if clean_p and os.path.isfile(clean_p):
                return name, clean_p, ext_url
        found_on_path = shutil.which(reg_exe)
        if found_on_path and os.path.isfile(found_on_path):
            return name, found_on_path, ext_url
    return None, None, None


def _bring_browser_window_to_front(browser_name: str) -> None:
    """Best-effort Win32 nudge so an already-running browser surfaces when new setup tabs open."""
    if os.name != "nt" or not browser_name:
        return
    try:
        user32 = ctypes.windll.user32
        target_hint = browser_name.lower().replace("google ", "").replace("microsoft ", "")
        matched_hwnds = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                length = user32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                title = (buf.value or "").lower()
                if target_hint in title or "sdn" in title and "إضافة" in title:
                    matched_hwnds.append(hwnd)
                    return False
            except Exception:
                pass
            return True

        user32.EnumWindows(_enum_cb, 0)
        if matched_hwnds:
            hwnd = matched_hwnds[0]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def _render_extension_setup_html(ext_dir: str, browser_name: str, ext_page_url: str, nonce: str) -> str:
    import html as _html
    safe_dir = _html.escape(ext_dir or "")
    safe_dir_js = json.dumps(ext_dir or "")
    safe_browser = _html.escape(browser_name or "Google Chrome")
    safe_ext_url = _html.escape(ext_page_url or "chrome://extensions")
    safe_ext_url_js = json.dumps(ext_page_url or "chrome://extensions")
    safe_nonce_js = json.dumps(nonce)
    safe_ver = _html.escape(str(CURRENT_APP_VERSION))
    return f"""<!DOCTYPE html>
<html lang="ar" dir="rtl">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>تثبيت إضافة AuraMedia للمتصفح</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; font-family: 'Segoe UI', Tahoma, sans-serif; }}
  body {{
    min-height: 100vh; background: radial-gradient(circle at top right, #172a4a 0%, #0b1322 55%, #070d18 100%);
    color: #eff6ff; display: flex; align-items: center; justify-content: center; padding: 24px;
  }}
  .card {{
    width: 100%; max-width: 580px; background: rgba(19, 30, 50, 0.92);
    border: 1px solid rgba(96, 165, 250, 0.25); border-radius: 26px; padding: 30px 28px;
    box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55); backdrop-filter: blur(20px);
  }}
  .head {{ display: flex; align-items: center; gap: 14px; margin-bottom: 18px; }}
  .logo {{
    width: 52px; height: 52px; border-radius: 16px; flex-shrink: 0;
    background: linear-gradient(135deg, #3b82f6, #60a5fa); color: #fff;
    display: flex; align-items: center; justify-content: center; font-size: 26px;
    box-shadow: 0 10px 26px rgba(59, 130, 246, 0.42);
  }}
  h1 {{ font-size: 20px; font-weight: 800; line-height: 1.3; }}
  .sub {{ font-size: 13px; color: #9bb3d4; margin-top: 4px; }}
  .status-pill {{
    display: inline-flex; align-items: center; gap: 8px; padding: 8px 14px; border-radius: 999px;
    font-size: 12.5px; font-weight: 700; margin-bottom: 18px;
    background: rgba(59, 130, 246, 0.14); border: 1px solid rgba(96, 165, 250, 0.35); color: #93c5fd;
    transition: all 0.25s ease;
  }}
  .status-pill.ok {{
    background: rgba(16, 185, 129, 0.16); border-color: rgba(52, 211, 153, 0.45); color: #6ee7b7;
  }}
  .dot {{ width: 8px; height: 8px; border-radius: 50%; background: currentColor; box-shadow: 0 0 8px currentColor; }}
  .steps {{ display: flex; flex-direction: column; gap: 11px; margin-bottom: 18px; }}
  .step {{
    display: flex; gap: 12px; align-items: flex-start; padding: 13px 15px; border-radius: 16px;
    background: rgba(12, 20, 36, 0.72); border: 1px solid rgba(148, 179, 219, 0.14);
    font-size: 13.5px; line-height: 1.6; color: #dbeafe;
  }}
  .num {{
    width: 26px; height: 26px; border-radius: 50%; flex-shrink: 0;
    background: linear-gradient(135deg, #2563eb, #60a5fa); color: #fff;
    display: flex; align-items: center; justify-content: center; font-weight: 800; font-size: 13px;
  }}
  code {{
    background: rgba(59, 130, 246, 0.18); color: #93c5fd; padding: 2px 7px; border-radius: 7px;
    font-family: Consolas, monospace; font-size: 12px; direction: ltr; display: inline-block;
  }}
  .path-box {{
    background: #0a111f; border: 1px solid rgba(96, 165, 250, 0.25); border-radius: 14px;
    padding: 11px 14px; font-family: Consolas, monospace; font-size: 12px; color: #7dd3fc;
    direction: ltr; text-align: left; word-break: break-all; margin-bottom: 16px;
  }}
  .actions {{ display: flex; gap: 10px; flex-wrap: wrap; }}
  button, a.btn {{
    flex: 1; min-width: 190px; height: 46px; border-radius: 14px; border: none; cursor: pointer;
    font-size: 13.5px; font-weight: 800; display: inline-flex; align-items: center; justify-content: center;
    gap: 8px; text-decoration: none; transition: transform 0.14s ease, filter 0.14s ease;
  }}
  button:hover, a.btn:hover {{ transform: translateY(-1px); filter: brightness(1.07); }}
  .btn-primary {{ background: linear-gradient(135deg, #2563eb, #3b82f6); color: #fff; box-shadow: 0 10px 24px rgba(37, 99, 235, 0.36); }}
  .btn-soft {{ background: rgba(148, 179, 219, 0.12); color: #dbeafe; border: 1px solid rgba(148, 179, 219, 0.24); }}
  .btn-success {{ background: linear-gradient(135deg, #059669, #10b981); color: #fff; display: none; }}
  .toast {{
    margin-top: 12px; font-size: 12.5px; color: #6ee7b7; min-height: 18px; text-align: center; font-weight: 700;
  }}
</style>
</head>
<body>
  <div class="card">
    <div class="head">
      <div class="logo">⚡</div>
      <div>
        <h1>إضافة AuraMedia لمتصفح {safe_browser}</h1>
        <div class="sub">الإصدار v{safe_ver} • زر تنزيل ذكي عائم على YouTube وكل مواقع الفيديو</div>
      </div>
    </div>

    <div class="status-pill" id="statusPill">
      <span class="dot"></span>
      <span id="statusTxt">بانتظار إضافة الامتداد في التبويب المجاور...</span>
    </div>

    <div class="steps" id="stepsBox">
      <div class="step">
        <div class="num">1</div>
        <div>انتقل للتبويب المجاور <code>{safe_ext_url}</code> (فتحناه لك تلقائياً) وفعّل خيار <strong>وضع مطوّر البرامج (Developer mode)</strong> أعلى اليمين.</div>
      </div>
      <div class="step">
        <div class="num">2</div>
        <div>اضغط الزر الأزرق بالأسفل لفتح مجلد الإضافة، ثم اضغط <strong>تحميل إضافة غير مضغوطة (Load unpacked)</strong> واختر مجلد <code>extension</code> (أو اسحبه مباشرة داخل صفحة الإضافات).</div>
      </div>
    </div>

    <div class="path-box" id="pathBox">{safe_dir}</div>

    <div class="actions">
      <button class="btn-primary" id="openFolderBtn" type="button">📂 فتح مجلد الإضافة + نسخ المسار</button>
      <button class="btn-soft" id="copyUrlBtn" type="button">📋 نسخ {safe_ext_url}</button>
      <a class="btn btn-success" id="tryYtBtn" href="https://www.youtube.com" target="_blank">▶ افتح YouTube وجرّب زر SDN الآن</a>
    </div>
    <div class="toast" id="toastMsg"></div>
  </div>

<script>
(function() {{
  var extDir = {safe_dir_js};
  var extUrl = {safe_ext_url_js};
  var nonce = {safe_nonce_js};
  var toast = document.getElementById('toastMsg');

  function showMsg(txt) {{ toast.textContent = txt; }}

  function markInstalled() {{
    var pill = document.getElementById('statusPill');
    pill.classList.add('ok');
    document.getElementById('statusTxt').textContent = 'تم تفعيل إضافة AuraMedia بنجاح! زر التحميل الذكي جاهز الآن على YouTube وكل المواقع';
    document.getElementById('stepsBox').style.display = 'none';
    document.getElementById('openFolderBtn').style.display = 'none';
    document.getElementById('copyUrlBtn').style.display = 'none';
    document.getElementById('tryYtBtn').style.display = 'inline-flex';
  }}

  window.addEventListener('message', function(ev) {{
    if (ev && ev.data && ev.data.type === 'SDN_EXT_INSTALLED') markInstalled();
  }});

  setInterval(function() {{
    if (document.documentElement.dataset.sdnExtActive === '1') markInstalled();
  }}, 600);

  document.getElementById('openFolderBtn').addEventListener('click', function() {{
    if (navigator.clipboard && extDir) {{
      navigator.clipboard.writeText(extDir).catch(function(){{}});
    }}
    fetch('/open-ext-folder', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ nonce: nonce }})
    }}).then(function(r) {{ return r.json(); }}).then(function(d) {{
      if (d && d.status === 'ok') {{
        showMsg('✅ تم فتح مجلد الإضافة ونسخ المسار — اختره داخل Load unpacked أو اسحبه!');
      }} else {{
        showMsg('📋 تم نسخ المسار — الصقه داخل نافذة اختيار المجلد في Chrome');
      }}
    }}).catch(function() {{
      showMsg('📋 تم نسخ المسار — الصقه داخل نافذة اختيار المجلد في Chrome');
    }});
  }});

  document.getElementById('copyUrlBtn').addEventListener('click', function() {{
    if (navigator.clipboard) navigator.clipboard.writeText(extUrl).catch(function(){{}});
    showMsg('📋 تم نسخ ' + extUrl + ' — الصقه في شريط العنوان');
  }});
}})();
</script>
</body>
</html>"""


class ExtensionHTTPHandler(BaseHTTPRequestHandler):
    """Lightweight, origin-restricted HTTP handler for browser extensions."""

    bridge_api = None
    # Optional shared secret. When set, every POST must present it via the
    # X-SDN-Token header (the packaged extension injects it automatically).
    auth_token = None

    def log_message(self, format, *args):
        pass  # Suppress HTTP access log noise

    def _cors_headers(self):
        origin = self.headers.get("Origin", "")
        if _is_allowed_extension_origin(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-SDN-Token")

    def do_GET(self):
        req_path = urllib.parse.urlsplit(self.path or "/").path.rstrip("/") or "/"
        if req_path == "/install-extension":
            api = ExtensionHTTPHandler.bridge_api
            ext_dir = api.get_extension_folder() if api else ""
            b_name, _, b_ext_url = _find_installed_chromium_browser()
            html_bytes = _render_extension_setup_html(
                ext_dir=ext_dir,
                browser_name=b_name or "Google Chrome",
                ext_page_url=b_ext_url or "chrome://extensions",
                nonce=_SETUP_PAGE_NONCE,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(html_bytes)
            return

        origin = self.headers.get("Origin", "")
        if not _is_allowed_extension_origin(origin):
            return self._reject(403, "Origin not allowed")
        if not self._authorized():
            return self._reject(401, "Unauthorized")
        api = ExtensionHTTPHandler.bridge_api
        busy = False
        if api:
            try:
                with api._dl_state_lock:
                    busy = bool(api._download_thread and api._download_thread.is_alive())
            except Exception:
                busy = False
        self.send_response(200)
        self._cors_headers()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({
            "status": "ok",
            "version": CURRENT_APP_VERSION,
            "busy": busy,
        }).encode("utf-8"))

    def do_OPTIONS(self):
        origin = self.headers.get("Origin", "")
        if not _is_allowed_extension_origin(origin):
            self.send_response(403)
            self.end_headers()
            return
        self.send_response(204)
        self._cors_headers()
        self.end_headers()

    def _authorized(self) -> bool:
        expected = ExtensionHTTPHandler.auth_token
        if not expected:
            return True
        provided = self.headers.get("X-SDN-Token", "")
        return secrets.compare_digest(provided, expected)

    def _reject(self, code, message):
        self.send_response(code)
        self._cors_headers()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        try:
            self.wfile.write(json.dumps({"status": "error", "msg": message}).encode("utf-8"))
        except Exception:
            pass

    def do_POST(self):
        req_path = urllib.parse.urlsplit(self.path or "/").path.rstrip("/") or "/"
        origin = self.headers.get("Origin", "")

        # Local setup wizard endpoint (/open-ext-folder) — strictly limited to 127.0.0.1:4567 + per-process CSRF nonce
        if req_path == "/open-ext-folder":
            if not _is_local_setup_origin(origin):
                return self._reject(403, "Origin not allowed")
            try:
                cl = int(self.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                cl = 0
            if cl <= 0 or cl > 4096:
                return self._reject(400, "Invalid payload")
            try:
                body = json.loads(self.rfile.read(cl).decode("utf-8"))
            except Exception:
                return self._reject(400, "Bad request")
            nonce = str(body.get("nonce") or "")
            if not secrets.compare_digest(nonce, _SETUP_PAGE_NONCE):
                return self._reject(401, "Unauthorized")
            api = ExtensionHTTPHandler.bridge_api
            res = api.open_extension_folder() if api else {"ok": False}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok" if res.get("ok") else "error", **res}, ensure_ascii=False).encode("utf-8"))
            return

        if not _is_allowed_extension_origin(origin):
            _log.debug("Rejected extension request from origin: %s", origin[:80])
            return self._reject(403, "Origin not allowed")
        if not self._authorized():
            return self._reject(401, "Unauthorized")

        try:
            content_length = int(self.headers.get('Content-Length', 0))
        except (TypeError, ValueError):
            content_length = 0
        if content_length <= 0 or content_length > 131072:
            return self._reject(413, "Invalid payload size")

        post_data = self.rfile.read(content_length)
        try:
            payload = json.loads(post_data.decode('utf-8'))
            api = ExtensionHTTPHandler.bridge_api
            if not api:
                return self._reject(503, "SDN app not ready")

            action = str(payload.get('action') or 'fetch').strip().lower()
            if action == 'cancel':
                api.cancel_download()
                self.send_response(200)
                self._cors_headers()
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'ok', 'action': 'cancel'}).encode('utf-8'))
                return
            if action == 'open_folder':
                api.open_folder()
                self.send_response(200)
                self._cors_headers()
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'status': 'ok', 'action': 'open_folder'}).encode('utf-8'))
                return

            url = str(payload.get('url') or '').strip()
            parsed = urllib.parse.urlsplit(url)
            if parsed.scheme in ('http', 'https') and parsed.netloc:
                raw_items = payload.get('items') if isinstance(payload.get('items'), list) and payload.get('items') else None
                if action == 'download':
                    quality = str(payload.get('quality') or 'best').strip()
                    mode = str(payload.get('mode') or 'single').strip()
                    force = bool(payload.get('force', False))
                    title = str(payload.get('title') or '').strip() or None
                    if raw_items:
                        res = api.quick_download_from_browser(
                            url,
                            quality=quality,
                            mode=mode,
                            force=force,
                            title=title,
                            playlist_items_data=raw_items,
                        )
                    else:
                        res = api.quick_download_from_browser(url, quality=quality, mode=mode, force=force, title=title)
                    resp_body = {'status': 'ok', **(res if isinstance(res, dict) else {})}
                elif action == 'playlist_select':
                    title = str(payload.get('title') or '').strip() or None
                    if raw_items:
                        api.load_url_in_main(
                            url,
                            auto_playlist_select=True,
                            playlist_items_data=raw_items,
                            playlist_title=title,
                        )
                    else:
                        api.load_url_in_main(url, auto_playlist_select=True)
                    resp_body = {'status': 'ok', 'mode': 'playlist_select'}
                else:
                    api.handle_extension_url(url)
                    resp_body = {'status': 'ok'}

                self.send_response(200)
                self._cors_headers()
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps(resp_body, ensure_ascii=False).encode('utf-8'))
            else:
                self._reject(400, "No URL provided")
        except Exception as e:
            _log.debug(f"Extension handler error: {e}")
            self._reject(400, "Bad request")


class MediaHTTPHandler(BaseHTTPRequestHandler):
    """Loopback-only, tokenized media server with HTTP range support."""

    bridge_api = None

    def log_message(self, format, *args):
        pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range")
        self.end_headers()

    def do_HEAD(self):
        self._serve_media(send_body=False)

    def do_GET(self):
        self._serve_media(send_body=True)

    def _serve_media(self, send_body):
        bridge = MediaHTTPHandler.bridge_api
        path = urllib.parse.urlsplit(self.path).path
        if not bridge or not path.startswith("/media/"):
            self.send_error(404)
            return

        token = urllib.parse.unquote(path[len("/media/"):])
        if not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", token):
            self.send_error(404)
            return

        filepath = bridge.resolve_media_token(token)
        if not filepath:
            self.send_error(404)
            return

        try:
            file_size = os.path.getsize(filepath)
            start = 0
            end = max(0, file_size - 1)
            status = 200
            range_header = self.headers.get("Range", "").strip()
            if range_header:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
                if not match or not any(match.groups()):
                    self._send_range_error(file_size)
                    return
                start_text, end_text = match.groups()
                if start_text:
                    start = int(start_text)
                    end = int(end_text) if end_text else file_size - 1
                else:
                    suffix_length = int(end_text)
                    if suffix_length <= 0:
                        self._send_range_error(file_size)
                        return
                    start = max(0, file_size - suffix_length)
                    end = file_size - 1
                if start >= file_size or end < start:
                    self._send_range_error(file_size)
                    return
                end = min(end, file_size - 1)
                status = 206

            content_length = max(0, end - start + 1)
            content_type = mimetypes.guess_type(filepath)[0] or "application/octet-stream"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(content_length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

            if not send_body:
                return
            with open(filepath, "rb") as media_file:
                media_file.seek(start)
                remaining = content_length
                while remaining > 0:
                    chunk = media_file.read(min(128 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except OSError as exc:
            _log.debug(f"Media streaming error: {exc}")
            try:
                self.send_error(404)
            except Exception:
                pass

    def _send_range_error(self, file_size):
        self.send_response(416)
        self.send_header("Content-Range", f"bytes */{file_size}")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()


class DownloaderBridgeAPI:
    """ULTRA Bridge API - Interface between Python backend and WebView frontend"""

    # Upper bound for cached media tokens to keep long sessions bounded.
    _MEDIA_TOKEN_LIMIT = 4096
    _config_lock = threading.RLock()
    _history_lock = threading.RLock()
    _dl_state_lock = threading.RLock()
    _playlist_session_lock = threading.RLock()
    _tray_lock = threading.Lock()
    
    def __init__(self):
        self._config_lock = threading.RLock()
        self._history_lock = threading.RLock()
        self._dl_state_lock = threading.RLock()
        self._playlist_session_lock = threading.RLock()
        self._window = None
        self._is_maximized = False
        self._restore_rect = None
        self._resize_active = False
        self.save_dir = self._load_save_dir()
        self._light_theme = self._load_theme_pref()
        self._minimize_to_tray = self._load_minimize_to_tray_pref()
        self._clipboard_watcher = self._load_clipboard_watcher_pref()
        self._clipboard_stop = threading.Event()
        self._clipboard_thread = None
        self._last_clipboard_seen = ""
        self._clipboard_popup_form = None
        self._force_quit = False
        self._hidden_to_tray = False
        self._tray_icon = None
        self._tray_menu = None
        self._tray_handlers = []
        self._tray_balloon_shown = False
        self._tray_lock = threading.Lock()
        self._restore_event_handle = None
        self._restore_event_stop = threading.Event()
        self._browser_playlist_cache = {}
        self.downloader = None
        self.latest_update_info = None
        self._startup_time = time.time()
        self._update_restart_started = False
        self._update_download_active = False
        self.pending_update_path = None
        self.pending_update_kind = None
        self.pending_update_sha256 = None
        self.pending_update_size = None
        self._download_thread = None
        self._media_server = None
        self._media_port = None
        self._media_lock = threading.Lock()
        self._media_tokens = {}
        self._media_path_tokens = {}
        self._media_prepare_lock = threading.Lock()
        self._audio_lib_lock = threading.RLock()
        self._lyrics_lock = threading.RLock()
        self._media_cache_dir = None
        self._auto_update_enabled = True
        self._sniffer_lock = threading.Lock()
        self._sniffer_win = None
        self._sniffer_active = False
        self._sniffer_events = []
        self._queue_lock = threading.Lock()
        self._queue_items = self._load_queue_items()
        self._active_queue_id = None
        self._batch_workers = {}
        self._batch_progress = {}
        self._scheduler_stop = threading.Event()
        self._scheduler_thread = threading.Thread(
            target=self._queue_scheduler_loop,
            daemon=True,
            name="SDN-QueueScheduler",
        )
        self._scheduler_thread.start()
        
        ExtensionHTTPHandler.bridge_api = self
        MediaHTTPHandler.bridge_api = self
        global _global_downloader_api
        _global_downloader_api = self
        
        _log.info(f"Bridge API initialized. Save dir: {self.save_dir}")
        
        # Start all background services
        self._start_local_media_server()
        self._start_local_extension_server()
        self._trigger_bg_auto_updates()
        self._start_auto_cache_cleaner()
        self._start_history_file_watcher()
        
        # Diagnostic dump on first run
        try:
            diag = get_diagnostic_info()
            _log.info(f"System diagnostic: {json.dumps(diag, ensure_ascii=False)}")
        except Exception:
            pass

    # ================================================================
    # ULTRA: Auto Cache Cleaner with smart scheduling
    # ================================================================
    def _start_auto_cache_cleaner(self):
        def _clean_job():
            import glob
            import shutil
            import tempfile

            # First clean after 60s, then every 12h
            time.sleep(60)
            
            while True:
                try:
                    cleaned_count = 0
                    temp_dir = tempfile.gettempdir()
                    now = time.time()
                    
                    # Clean temp files older than 4 hours (protect pending update file)
                    pending_norm = (
                        os.path.normcase(os.path.normpath(self.pending_update_path))
                        if getattr(self, 'pending_update_path', None)
                        else ''
                    )
                    update_busy = bool(getattr(self, '_update_download_active', False))
                    for pattern in ('SDN_Update_*.exe', 'SDN_*.ytdl', 'SDN_*.part', 'SDN_*.tmp'):
                        for f_path in glob.glob(os.path.join(temp_dir, pattern)):
                            try:
                                norm_f = os.path.normcase(os.path.normpath(f_path))
                                if pattern == 'SDN_Update_*.exe' and (update_busy or (pending_norm and norm_f == pending_norm)):
                                    continue
                                if os.path.exists(f_path) and (now - os.path.getmtime(f_path)) > 14400:
                                    os.remove(f_path)
                                    cleaned_count += 1
                            except Exception:
                                pass

                    # Compatibility copies are disposable and recreated on demand.
                    media_cache = self._get_media_cache_dir()
                    for cache_file in media_cache.glob("*.mp3"):
                        try:
                            if (now - cache_file.stat().st_atime) > 30 * 86400:
                                cache_file.unlink()
                                cleaned_count += 1
                        except OSError:
                            pass

                    # Clean old logs
                    cleanup_old_logs()
                    
                    if cleaned_count > 0:
                        _log.info(f"Cache cleaner: removed {cleaned_count} items")

                except Exception as e:
                    _log.debug(f"Cache cleaner minor issue: {e}")

                time.sleep(43200)  # 12 hours

        threading.Thread(target=_clean_job, daemon=True, name="CacheCleaner").start()

    # ================================================================
    # ULTRA: Background auto-update checker with smart dedup
    # ================================================================
    def _trigger_bg_auto_updates(self):
        def _update_job():
            time.sleep(3)  # Let UI settle
            if not self._auto_update_enabled:
                _log.info("Automatic update checks are disabled by the user")
                return
            try:
                from downloader import auto_update_ytdlp
                update_result = auto_update_ytdlp()
                _log.info(f"yt-dlp update check: {update_result}")
            except Exception as e:
                _log.warning(f"yt-dlp auto-update failed: {e}")

            try:
                up_info = self.check_app_update()
                if up_info and up_info.get('has_update'):
                    self.latest_update_info = up_info
                    if self._window:
                        self._window.evaluate_js(
                            f"if (typeof showUpdateBadge === 'function') showUpdateBadge({json.dumps(up_info)});"
                        )
                    _log.info(f"Update available: v{up_info.get('latest_version')} (current: v{CURRENT_APP_VERSION})")
                else:
                    _log.debug("App is up to date")
                    if self._window:
                        self._window.evaluate_js(
                            "if (typeof showUpdateBadge === 'function') showUpdateBadge({has_update: false});"
                        )
            except Exception as e:
                _log.warning(f"App update check failed: {e}")

        threading.Thread(target=_update_job, daemon=True, name="UpdateChecker").start()

    # ================================================================
    # Local extension bridge server
    # ================================================================
    def _start_local_extension_server(self):
        def _run_server():
            try:
                HTTPServer.allow_reuse_address = True
                server = HTTPServer(('127.0.0.1', 4567), ExtensionHTTPHandler)
                _log.info("Extension bridge server started on port 4567")
                server.serve_forever()
            except OSError as e:
                _log.warning(f"Extension server port 4567 in use: {e}")
            except Exception as e:
                _log.error(f"Extension server failed: {e}")

        threading.Thread(target=_run_server, daemon=True, name="ExtServer").start()

    def handle_extension_url(self, url):
        if self._window:
            js_code = f"if (typeof handleExtensionInput === 'function') handleExtensionInput({json.dumps(url)});"
            self._window.evaluate_js(js_code)
            _log.debug(f"Extension URL forwarded to UI: {url[:80]}...")

    def _start_local_media_server(self):
        """Start a private random-port server used only for local media playback."""
        try:
            self._media_server = ThreadingHTTPServer(("127.0.0.1", 0), MediaHTTPHandler)
            self._media_server.daemon_threads = True
            self._media_port = int(self._media_server.server_port)
            threading.Thread(
                target=self._media_server.serve_forever,
                daemon=True,
                name="MediaServer",
            ).start()
            _log.info(f"Local media server started on port {self._media_port}")
        except Exception as exc:
            self._media_server = None
            self._media_port = None
            _log.warning(f"Local media server failed: {exc}")

    def _register_media_file(self, filepath, verified_abs=False):
        """Return a tokenized HTTP URL for a real local audio file."""
        try:
            abs_path = str(filepath) if verified_abs else os.path.abspath(str(filepath))
            if not verified_abs and not os.path.isfile(abs_path):
                return Path(abs_path).as_uri()
            if not self._media_port:
                return Path(abs_path).as_uri()
            normalized = os.path.normcase(abs_path)
            with self._media_lock:
                token = self._media_path_tokens.get(normalized)
                if not token:
                    token = secrets.token_urlsafe(32)
                    self._media_path_tokens[normalized] = token
                    self._media_tokens[token] = abs_path
                    self._prune_media_tokens_locked()
            return f"http://127.0.0.1:{self._media_port}/media/{token}"
        except Exception as exc:
            _log.debug(f"Could not register media file {filepath}: {exc}")
            try:
                return Path(filepath).as_uri()
            except Exception:
                return str(filepath).replace("\\", "/")

    def _prune_media_tokens_locked(self):
        """Drop the oldest media tokens once the cache exceeds its limit.

        The caller must hold ``self._media_lock``. Insertion order is preserved
        by Python dicts, so the first keys are the oldest entries.
        """
        overflow = len(self._media_tokens) - self._MEDIA_TOKEN_LIMIT
        if overflow <= 0:
            return
        for token in list(self._media_tokens.keys())[:overflow]:
            stored_path = self._media_tokens.pop(token, None)
            if stored_path is not None:
                self._media_path_tokens.pop(os.path.normcase(stored_path), None)

    def resolve_media_token(self, token):
        with self._media_lock:
            filepath = self._media_tokens.get(token)
        if filepath and os.path.isfile(filepath):
            return filepath
        return None

    def get_media_url(self, filepath):
        """Bridge method for resolving a local file to a WebView-playable URL."""
        return self._register_media_file(filepath)

    def _get_media_cache_dir(self):
        """Return the private cache used for WebView-compatible audio copies."""
        if self._media_cache_dir:
            cache_dir = Path(self._media_cache_dir)
        else:
            local_app_data = os.environ.get("LOCALAPPDATA")
            cache_root = Path(local_app_data) if local_app_data else Path.home() / ".cache"
            cache_dir = cache_root / "SDN" / "media_cache"
            self._media_cache_dir = str(cache_dir)
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir

    def prepare_media_playback(self, filepath):
        """
        Return a WebView-safe playback URL without modifying the source file.

        WebView2 codec availability differs between Windows editions. MP3 and
        WAV can be served directly; other supported formats are converted once
        to an MP3 cache and reused while the source file is unchanged.
        """
        audio_exts = {'.mp3', '.m4a', '.aac', '.flac', '.ogg', '.wav', '.opus', '.wma'}
        try:
            source = Path(filepath).resolve(strict=True)
            if not source.is_file() or source.suffix.lower() not in audio_exts:
                return {'ok': False, 'error': 'الملف الصوتي غير موجود أو غير مدعوم'}

            source_ext = source.suffix.lower()
            if source_ext in {'.mp3', '.wav'}:
                return {
                    'ok': True,
                    'url': self._register_media_file(str(source)),
                    'filepath': str(source),
                    'transcoded': False,
                }

            stat = source.stat()
            cache_key = hashlib.sha256(
                f"{os.path.normcase(str(source))}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")
            ).hexdigest()
            cache_file = self._get_media_cache_dir() / f"{cache_key}.mp3"

            with self._media_prepare_lock:
                if not cache_file.is_file() or cache_file.stat().st_size == 0:
                    from downloader import get_ffmpeg_path

                    ffmpeg_path = get_ffmpeg_path()
                    partial_file = cache_file.with_suffix(".partial.mp3")
                    try:
                        partial_file.unlink(missing_ok=True)
                    except OSError:
                        pass

                    _log.info(f"Preparing WebView-compatible audio: {source.name}")
                    process = subprocess.run(
                        [
                            ffmpeg_path,
                            "-nostdin",
                            "-hide_banner",
                            "-loglevel", "error",
                            "-y",
                            "-i", str(source),
                            "-map", "0:a:0",
                            "-vn",
                            "-c:a", "libmp3lame",
                            "-b:a", "192k",
                            "-id3v2_version", "3",
                            str(partial_file),
                        ],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=900,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    )
                    if process.returncode != 0 or not partial_file.is_file() or partial_file.stat().st_size == 0:
                        try:
                            partial_file.unlink(missing_ok=True)
                        except OSError:
                            pass
                        detail = (process.stderr or process.stdout or "FFmpeg failed").strip()
                        _log.warning(f"Audio compatibility conversion failed for {source}: {detail[:500]}")
                        return {'ok': False, 'error': 'تعذر تجهيز الملف الصوتي للتشغيل'}

                    os.replace(partial_file, cache_file)
                    _log.info(f"Audio compatibility copy ready: {cache_file.name}")

            return {
                'ok': True,
                'url': self._register_media_file(str(cache_file)),
                'filepath': str(source),
                'transcoded': True,
                'cached_filepath': str(cache_file),
            }
        except subprocess.TimeoutExpired:
            _log.warning(f"Audio compatibility conversion timed out: {filepath}")
            return {'ok': False, 'error': 'استغرق تجهيز الملف الصوتي وقتاً طويلاً'}
        except Exception as exc:
            _log.warning(f"Could not prepare audio playback for {filepath}: {exc}")
            return {'ok': False, 'error': 'تعذر تجهيز الملف الصوتي للتشغيل'}

    def _build_audio_track(self, filepath, uploader, eager_prepare=False, pre_stat=None):
        """Build one player record without spawning blocking FFmpeg transcodes during library scans."""
        abs_path = os.path.abspath(str(filepath))
        stat = pre_stat if pre_stat is not None else os.stat(abs_path)
        base_name = os.path.basename(abs_path)
        stem, raw_ext = os.path.splitext(base_name)
        ext_low = raw_ext.lower()
        playable_url = ''
        transcoded = False
        playback_ready = True
        playback_error = ''

        if eager_prepare and ext_low not in {'.mp3', '.wav'}:
            prepared = self.prepare_media_playback(abs_path)
            playable_url = (
                prepared.get('url')
                if prepared.get('ok')
                else self._register_media_file(abs_path, verified_abs=True)
            )
            playback_ready = bool(prepared.get('ok'))
            transcoded = bool(prepared.get('transcoded'))
            playback_error = prepared.get('error', '')
        else:
            if ext_low not in {'.mp3', '.wav'}:
                try:
                    cache_key = hashlib.sha256(
                        f"{os.path.normcase(abs_path)}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8")
                    ).hexdigest()
                    cache_file = self._get_media_cache_dir() / f"{cache_key}.mp3"
                    if cache_file.is_file() and cache_file.stat().st_size > 0:
                        playable_url = self._register_media_file(str(cache_file), verified_abs=True)
                        transcoded = True
                except Exception:
                    pass
            if not playable_url:
                playable_url = self._register_media_file(abs_path, verified_abs=True)

        return {
            'title': stem,
            'uploader': uploader,
            'url': playable_url,
            'playable_url': playable_url,
            'filepath': abs_path,
            'format': raw_ext.lstrip('.').upper(),
            'size': stat.st_size,
            'thumbnail': '',
            'playback_ready': playback_ready,
            'playback_transcoded': transcoded,
            'playback_error': playback_error,
        }

    def report_audio_error(self, filepath='', error=''):
        """Receive compact player diagnostics from the WebView."""
        _log.warning(f"Audio player error | file={filepath!r} | detail={str(error)[:500]}")
        return True

    # ================================================================
    # Config & History management with corruption recovery
    # ================================================================
    @staticmethod
    def _atomic_write_json(path, payload):
        parent = os.path.dirname(os.path.abspath(path)) or '.'
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix='.sdn_tmp_', suffix='.json', dir=parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
            os.replace(tmp_path, path)
        except Exception:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise

    def _load_save_dir(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_config.json")
        try:
            with self._config_lock:
                if os.path.exists(config_path):
                    with open(config_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    dir_path = data.get("save_dir") if isinstance(data, dict) else None
                    if dir_path and os.path.isdir(dir_path):
                        _log.debug(f"Loaded save dir from config: {dir_path}")
                        return dir_path
        except (json.JSONDecodeError, IOError) as e:
            _log.warning(f"Config file unreadable, using default without deleting: {e}")
        except Exception as e:
            _log.debug(f"Config load skipped: {e}")
        
        default = os.path.join(os.path.expanduser("~"), "Downloads")
        _log.info(f"Using default save dir: {default}")
        return default

    def _load_theme_pref(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_config.json")
        try:
            with self._config_lock:
                if os.path.exists(config_path):
                    with open(config_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict) and "light_theme" in data:
                        return bool(data.get("light_theme"))
        except Exception:
            pass
        return False

    def _load_minimize_to_tray_pref(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_config.json")
        try:
            with self._config_lock:
                if os.path.exists(config_path):
                    with open(config_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict) and "minimize_to_tray" in data:
                        return bool(data.get("minimize_to_tray"))
        except Exception:
            pass
        return True

    def _load_clipboard_watcher_pref(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_config.json")
        try:
            with self._config_lock:
                if os.path.exists(config_path):
                    with open(config_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict) and "clipboard_watcher" in data:
                        return bool(data.get("clipboard_watcher"))
        except Exception:
            pass
        return True

    def _save_config(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_config.json")
        try:
            with self._config_lock:
                self._atomic_write_json(
                    config_path,
                    {
                        "save_dir": self.save_dir,
                        "light_theme": bool(getattr(self, "_light_theme", False)),
                        "minimize_to_tray": bool(getattr(self, "_minimize_to_tray", True)),
                        "clipboard_watcher": bool(getattr(self, "_clipboard_watcher", True)),
                    },
                )
        except Exception as e:
            _log.warning(f"Failed to save config: {e}")

    def get_minimize_to_tray(self):
        """Return whether clicking X hides SDN to the Windows system tray."""
        return bool(getattr(self, "_minimize_to_tray", True))

    def set_minimize_to_tray(self, enabled=True):
        """Persist whether clicking X keeps SDN running in the Windows system tray."""
        flag = bool(enabled)
        changed = bool(getattr(self, "_minimize_to_tray", True)) != flag
        self._minimize_to_tray = flag
        if changed:
            self._save_config()
        _log.info(f"Minimize to system tray on close {'enabled' if flag else 'disabled'}")
        return {"ok": True, "enabled": flag}

    def get_clipboard_watcher(self):
        """Return whether background Smart Clipboard Popup is enabled."""
        return bool(getattr(self, "_clipboard_watcher", True))

    def set_clipboard_watcher(self, enabled=True):
        """Enable or disable background Smart Clipboard Popup monitoring."""
        flag = bool(enabled)
        changed = bool(getattr(self, "_clipboard_watcher", True)) != flag
        self._clipboard_watcher = flag
        if changed:
            self._save_config()
        if flag:
            self._start_clipboard_watcher()
        _log.info(f"Smart Clipboard Watcher {'enabled' if flag else 'disabled'}")
        return {"ok": True, "enabled": flag}

    def set_window_theme(self, is_light=False):
        """Sync native Windows title bar & border theme with the app UI."""
        light_flag = bool(is_light)
        changed = bool(getattr(self, "_light_theme", False)) != light_flag
        self._light_theme = light_flag
        if changed:
            self._save_config()
        applied = False
        for win_attr in ("_window", "_youtube_browser_win", "_youtube_login_win"):
            win_obj = getattr(self, win_attr, None)
            if win_obj is not None:
                if apply_windows_frame_theme(win_obj, is_light=light_flag):
                    applied = True
        palette = WINDOW_FRAME_THEMES["light" if light_flag else "dark"]
        return {"ok": True, "light": light_flag, "applied": applied, "caption": palette["caption"]}

    def get_window_state(self):
        """Return current desktop window frame & maximize state."""
        return {
            "frameless": False,
            "maximized": bool(getattr(self, "_is_maximized", False)),
        }

    def minimize_window(self):
        """Minimize the main desktop window cleanly."""
        if not self._window:
            return {"ok": False}
        try:
            hwnd = _get_window_hwnd(self._window)
            if sys.platform == "win32" and hwnd:
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
                SW_MINIMIZE = 6
                user32.ShowWindow(hwnd, SW_MINIMIZE)
                return {"ok": True}
            self._window.minimize()
            return {"ok": True}
        except Exception as exc:
            _log.debug(f"minimize_window failed: {exc}")
            return {"ok": False}

    def toggle_maximize_window(self):
        """Maximize to monitor WorkArea (never covering the Windows Taskbar) or restore."""
        if not self._window:
            return {"ok": False, "maximized": False}
        try:
            hwnd = _get_window_hwnd(self._window)
            if sys.platform == "win32" and hwnd:
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    wintypes.UINT,
                ]
                SWP_NOZORDER = 0x0004
                SWP_FRAMECHANGED = 0x0020

                if not getattr(self, "_is_maximized", False):
                    rect = wintypes.RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        rw = int(rect.right - rect.left)
                        rh = int(rect.bottom - rect.top)
                        if rw >= 400 and rh >= 300:
                            self._restore_rect = (int(rect.left), int(rect.top), rw, rh)
                    work = _get_monitor_work_area_win32(hwnd)
                    if work:
                        wx, wy, ww, wh = work
                        user32.SetWindowPos(hwnd, 0, wx, wy, ww, wh, SWP_NOZORDER | SWP_FRAMECHANGED)
                        self._is_maximized = True
                        _configure_frameless_window_win32(self._window, is_maximized=True)
                        return {"ok": True, "maximized": True}
                else:
                    saved = getattr(self, "_restore_rect", None)
                    if saved and len(saved) == 4:
                        rx, ry, rw, rh = saved
                    else:
                        work = _get_monitor_work_area_win32(hwnd) or (120, 80, 1280, 800)
                        rw, rh = min(1080, work[2] - 80), min(740, work[3] - 80)
                        rx = work[0] + max(0, (work[2] - rw) // 2)
                        ry = work[1] + max(0, (work[3] - rh) // 2)
                    user32.SetWindowPos(hwnd, 0, rx, ry, rw, rh, SWP_NOZORDER | SWP_FRAMECHANGED)
                    self._is_maximized = False
                    _configure_frameless_window_win32(self._window, is_maximized=False)
                    return {"ok": True, "maximized": False}

            if not getattr(self, "_is_maximized", False):
                self._window.maximize()
                self._is_maximized = True
            else:
                self._window.restore()
                self._is_maximized = False
            return {"ok": True, "maximized": bool(self._is_maximized)}
        except Exception as exc:
            _log.debug(f"toggle_maximize_window failed: {exc}")
            return {"ok": False, "maximized": bool(getattr(self, "_is_maximized", False))}

    def start_window_drag(self):
        """Start native Win32 caption dragging; un-maximizes smoothly under the cursor if maximized."""
        if sys.platform != "win32" or not self._window:
            return {"ok": False}
        hwnd = _get_window_hwnd(self._window)
        if not hwnd:
            return {"ok": False}
        try:
            from ctypes import wintypes
            user32 = ctypes.windll.user32

            if getattr(self, "_is_maximized", False):
                pt = wintypes.POINT()
                user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
                user32.GetCursorPos(ctypes.byref(pt))
                work = _get_monitor_work_area_win32(hwnd) or (0, 0, 1280, 800)
                saved = getattr(self, "_restore_rect", None)
                rw = saved[2] if saved else min(1080, work[2] - 80)
                rh = saved[3] if saved else min(740, work[3] - 80)
                ratio = max(0.15, min(0.85, (pt.x - work[0]) / max(1, work[2])))
                nx = int(pt.x - rw * ratio)
                ny = max(work[1], int(pt.y - 22))
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    wintypes.UINT,
                ]
                user32.SetWindowPos(hwnd, 0, nx, ny, rw, rh, 0x0004 | 0x0020)
                self._is_maximized = False
                _configure_frameless_window_win32(self._window, is_maximized=False)
                try:
                    self._window.evaluate_js("if (typeof setWindowMaximizedState === 'function') setWindowMaximizedState(false);")
                except Exception:
                    pass

            user32.ReleaseCapture.argtypes = []
            user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            WM_NCLBUTTONDOWN = 0x00A1
            HTCAPTION = 2
            user32.ReleaseCapture()
            user32.PostMessageW(hwnd, WM_NCLBUTTONDOWN, HTCAPTION, 0)
            return {"ok": True}
        except Exception as exc:
            _log.debug(f"start_window_drag failed: {exc}")
            return {"ok": False}

    def start_window_resize(self, edge="bottom-right"):
        """Smooth 120Hz Win32 cursor-tracking edge/corner resize for frameless desktop window."""
        valid_edges = {"left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right"}
        edge_name = str(edge or "").strip().lower()
        if edge_name not in valid_edges or sys.platform != "win32" or not self._window:
            return {"ok": False}
        if getattr(self, "_is_maximized", False) or getattr(self, "_resize_active", False):
            return {"ok": False}
        hwnd = _get_window_hwnd(self._window)
        if not hwnd:
            return {"ok": False}

        self._resize_active = True

        def _resize_loop():
            try:
                from ctypes import wintypes
                user32 = ctypes.windll.user32
                user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
                user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
                user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
                user32.GetAsyncKeyState.restype = ctypes.c_short
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND,
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    wintypes.UINT,
                ]
                try:
                    user32.GetDpiForWindow.argtypes = [wintypes.HWND]
                    user32.GetDpiForWindow.restype = wintypes.UINT
                    dpi_scale = max(1.0, float(user32.GetDpiForWindow(hwnd) or 96) / 96.0)
                except Exception:
                    dpi_scale = 1.0

                min_w = int(680 * dpi_scale)
                min_h = int(560 * dpi_scale)
                start_pt = wintypes.POINT()
                start_rc = wintypes.RECT()
                if not user32.GetCursorPos(ctypes.byref(start_pt)) or not user32.GetWindowRect(hwnd, ctypes.byref(start_rc)):
                    return

                s_left, s_top, s_right, s_bottom = int(start_rc.left), int(start_rc.top), int(start_rc.right), int(start_rc.bottom)
                last_geom = (s_left, s_top, s_right - s_left, s_bottom - s_top)
                VK_LBUTTON = 0x01
                SWP_NOZORDER = 0x0004
                SWP_NOACTIVATE = 0x0010

                while (user32.GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0:
                    cur_pt = wintypes.POINT()
                    if not user32.GetCursorPos(ctypes.byref(cur_pt)):
                        break
                    dx = int(cur_pt.x) - int(start_pt.x)
                    dy = int(cur_pt.y) - int(start_pt.y)

                    nl, nt, nr, nb = s_left, s_top, s_right, s_bottom
                    if "left" in edge_name:
                        nl = min(s_right - min_w, s_left + dx)
                    if "right" in edge_name:
                        nr = max(s_left + min_w, s_right + dx)
                    if "top" in edge_name:
                        nt = min(s_bottom - min_h, s_top + dy)
                    if "bottom" in edge_name:
                        nb = max(s_top + min_h, s_bottom + dy)

                    geom = (nl, nt, nr - nl, nb - nt)
                    if geom != last_geom:
                        user32.SetWindowPos(hwnd, 0, geom[0], geom[1], geom[2], geom[3], SWP_NOZORDER | SWP_NOACTIVATE)
                        last_geom = geom
                    time.sleep(0.008)

                self._restore_rect = last_geom
            except Exception as exc:
                _log.debug(f"start_window_resize loop stopped: {exc}")
            finally:
                self._resize_active = False

        threading.Thread(target=_resize_loop, daemon=True, name="WinResize").start()
        return {"ok": True}

    def _resolve_app_icon_path(self):
        """Locate app_icon.ico across PyInstaller, live-update, and dev layouts."""
        candidates = []
        if ACTIVE_LIVE_UPDATE_DIR is not None:
            candidates.append(str(ACTIVE_LIVE_UPDATE_DIR / 'app_icon.ico'))
        meipass = getattr(sys, '_MEIPASS', None)
        if meipass:
            candidates.append(os.path.join(meipass, 'app_icon.ico'))
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'app_icon.ico'))
        if getattr(sys, 'frozen', False):
            candidates.append(os.path.join(os.path.dirname(os.path.abspath(sys.executable)), 'app_icon.ico'))
        for path in candidates:
            if path and os.path.isfile(path):
                return path
        return None

    def init_system_tray(self):
        """Create the native Windows system tray icon (NotifyIcon) next to the clock."""
        if sys.platform != 'win32' or not self._window:
            return False
        form = getattr(self._window, 'native', None)
        if form is None:
            return False
        with self._tray_lock:
            if self._tray_icon is not None:
                return True
        try:
            import importlib
            try:
                clr = importlib.import_module("clr")
                clr.AddReference("System.Windows.Forms")
                clr.AddReference("System.Drawing")
            except Exception:
                pass
            winforms = importlib.import_module("System.Windows.Forms")
            drawing = importlib.import_module("System.Drawing")
            MethodInvoker = getattr(winforms, "MethodInvoker", None)
        except Exception as exc:
            _log.debug(f"WinForms tray unavailable: {exc}")
            return False

        created_event = threading.Event()
        created_ok = [False]

        def _create_tray():
            try:
                with self._tray_lock:
                    if self._tray_icon is not None:
                        created_ok[0] = True
                        return
                    notify = winforms.NotifyIcon()
                    icon_obj = None
                    icon_path = self._resolve_app_icon_path()
                    if icon_path:
                        try:
                            icon_obj = drawing.Icon(icon_path)
                        except Exception:
                            icon_obj = None
                    if icon_obj is None:
                        try:
                            icon_obj = getattr(form, "Icon", None)
                        except Exception:
                            icon_obj = None
                    if icon_obj is None:
                        icon_obj = drawing.SystemIcons.Application
                    notify.Icon = icon_obj
                    notify.Text = "AuraMedia"

                    menu = winforms.ContextMenuStrip()
                    handlers = []

                    def _on_show(sender, args):
                        threading.Thread(target=self.restore_from_tray, daemon=True, name="TrayRestore").start()

                    def _on_open_folder(sender, args):
                        threading.Thread(target=self.open_folder, daemon=True, name="TrayOpenFolder").start()

                    def _on_quit(sender, args):
                        self.quit_app()

                    def _on_mouse_click(sender, args):
                        try:
                            if args.Button == winforms.MouseButtons.Left:
                                threading.Thread(target=self.restore_from_tray, daemon=True, name="TrayClickRestore").start()
                        except Exception:
                            pass

                    def _on_double_click(sender, args):
                        threading.Thread(target=self.restore_from_tray, daemon=True, name="TrayDblRestore").start()

                    item_show = winforms.ToolStripMenuItem("فتح AuraMedia")
                    item_show.Click += _on_show
                    item_folder = winforms.ToolStripMenuItem("فتح مجلد التحميلات")
                    item_folder.Click += _on_open_folder
                    sep = winforms.ToolStripSeparator()
                    item_quit = winforms.ToolStripMenuItem("إنهاء البرنامج")
                    item_quit.Click += _on_quit

                    menu.Items.Add(item_show)
                    menu.Items.Add(item_folder)
                    menu.Items.Add(sep)
                    menu.Items.Add(item_quit)

                    notify.ContextMenuStrip = menu
                    notify.MouseClick += _on_mouse_click
                    notify.MouseDoubleClick += _on_double_click
                    notify.Visible = True

                    handlers.extend([_on_show, _on_open_folder, _on_quit, _on_mouse_click, _on_double_click])
                    self._tray_icon = notify
                    self._tray_menu = menu
                    self._tray_handlers = handlers
                    created_ok[0] = True
                    _log.info("Windows system tray icon initialized")
            except Exception as exc:
                _log.warning(f"System tray init failed: {exc}")
            finally:
                created_event.set()

        try:
            if MethodInvoker and getattr(form, "InvokeRequired", False):
                form.BeginInvoke(MethodInvoker(_create_tray))
                created_event.wait(timeout=2.0)
            else:
                _create_tray()
        except Exception as exc:
            _log.warning(f"System tray dispatch failed: {exc}")
            return False
        return bool(created_ok[0])

    def cleanup_system_tray(self):
        """Remove and dispose the Windows system tray icon cleanly on exit."""
        lock = getattr(self, "_tray_lock", None)
        if lock is not None:
            with lock:
                notify = getattr(self, "_tray_icon", None)
                menu = getattr(self, "_tray_menu", None)
                self._tray_icon = None
                self._tray_menu = None
                self._tray_handlers = []
        else:
            notify = getattr(self, "_tray_icon", None)
            menu = getattr(self, "_tray_menu", None)
            self._tray_icon = None
            self._tray_menu = None
            self._tray_handlers = []
        if notify is None and menu is None:
            return
        form = getattr(getattr(self, '_window', None), 'native', None)

        def _dispose():
            try:
                if notify is not None:
                    notify.Visible = False
                    notify.Dispose()
            except Exception:
                pass
            try:
                if menu is not None:
                    menu.Dispose()
            except Exception:
                pass

        try:
            if form is not None and not getattr(form, "IsDisposed", False):
                import importlib
                winforms = importlib.import_module("System.Windows.Forms")
                MethodInvoker = getattr(winforms, "MethodInvoker", None)
                if MethodInvoker and getattr(form, "InvokeRequired", False):
                    form.BeginInvoke(MethodInvoker(_dispose))
                    return
            _dispose()
        except Exception:
            _dispose()

    def hide_to_tray(self, show_notice=True):
        """Hide the main window into the Windows system tray next to the clock."""
        if not self._window:
            return {"ok": False, "hidden": False}
        tray_ready = self.init_system_tray()
        if not tray_ready:
            return {"ok": False, "hidden": False}

        self._hidden_to_tray = True
        self._main_hidden_by_user = True
        form = getattr(self._window, 'native', None)

        if form is not None:
            def _do_hide():
                try:
                    if self._tray_icon is not None:
                        self._tray_icon.Visible = True
                    form.ShowInTaskbar = False
                    form.Hide()
                    if show_notice and not self._tray_balloon_shown and self._tray_icon is not None:
                        self._tray_balloon_shown = True
                        try:
                            import importlib
                            winforms = importlib.import_module("System.Windows.Forms")
                            self._tray_icon.ShowBalloonTip(
                                2800,
                                "AuraMedia",
                                "البرنامج يعمل في الخلفية بجانب الساعة — اضغط على الأيقونة لإعادته",
                                winforms.ToolTipIcon.Info,
                            )
                        except Exception:
                            pass
                except Exception as exc:
                    _log.debug(f"Hide to tray UI action note: {exc}")

            try:
                import importlib
                winforms = importlib.import_module("System.Windows.Forms")
                MethodInvoker = getattr(winforms, "MethodInvoker", None)
                # Always post async with BeginInvoke so FormClosing finishes cancelling before Hide()
                if MethodInvoker and hasattr(form, "BeginInvoke") and not getattr(form, "IsDisposed", False):
                    form.BeginInvoke(MethodInvoker(_do_hide))
                else:
                    _do_hide()
            except Exception:
                _do_hide()
        else:
            try:
                self._window.hide()
            except Exception:
                pass
        _log.info("Main window minimized to Windows system tray")
        return {"ok": True, "hidden": True}

    def restore_from_tray(self):
        """Restore the main window from the system tray and bring it to foreground."""
        if not self._window:
            return {"ok": False, "restored": False}
        self._hidden_to_tray = False
        self._main_hidden_by_user = False
        form = getattr(self._window, 'native', None)

        if form is not None:
            try:
                import importlib
                winforms = importlib.import_module("System.Windows.Forms")
                FormWindowState = getattr(winforms, "FormWindowState", None)
                MethodInvoker = getattr(winforms, "MethodInvoker", None)

                def _do_restore():
                    try:
                        form.ShowInTaskbar = True
                        form.Visible = True
                        if FormWindowState and form.WindowState == FormWindowState.Minimized:
                            form.WindowState = FormWindowState.Normal
                        form.Show()
                        form.Activate()
                        form.BringToFront()
                    except Exception:
                        pass

                if MethodInvoker and getattr(form, "InvokeRequired", False):
                    form.BeginInvoke(MethodInvoker(_do_restore))
                else:
                    _do_restore()
            except Exception as exc:
                _log.debug(f"WinForms tray restore note: {exc}")

        try:
            self._window.show()
            self._window.restore()
        except Exception:
            pass

        if sys.platform == 'win32':
            try:
                user32 = ctypes.windll.user32
                hwnd = 0
                if form is not None and hasattr(form, 'Handle'):
                    try:
                        hwnd = int(form.Handle.ToInt64())
                    except Exception:
                        try:
                            hwnd = int(str(form.Handle))
                        except Exception:
                            hwnd = 0
                if not hwnd:
                    hwnd = user32.FindWindowW(None, "AuraMedia") or user32.FindWindowW(None, "SDN")
                if hwnd:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    user32.ShowWindow(hwnd, 5)  # SW_SHOW
                    user32.SetForegroundWindow(hwnd)
                    user32.BringWindowToTop(hwnd)
                    if hasattr(user32, 'SwitchToThisWindow'):
                        user32.SwitchToThisWindow(hwnd, True)
            except Exception as exc:
                _log.debug(f"Win32 tray foreground note: {exc}")
        return {"ok": True, "restored": True}

    def _start_single_instance_restore_listener(self):
        """Listen on a Win32 named event so launching SDN again restores it from the tray."""
        if sys.platform != 'win32':
            return
        if self._restore_event_handle is not None:
            return
        try:
            kernel32 = ctypes.windll.kernel32
            ev = kernel32.CreateEventW(None, False, False, "SDN_Downloader_Ultra_RestoreEvent")
            if not ev:
                return
            self._restore_event_handle = ev

            def _watch_restore():
                while not self._restore_event_stop.is_set():
                    try:
                        res = kernel32.WaitForSingleObject(ev, 500)
                        if self._restore_event_stop.is_set():
                            break
                        if res == 0:  # WAIT_OBJECT_0
                            self.restore_from_tray()
                    except Exception:
                        time.sleep(0.5)

            threading.Thread(target=_watch_restore, daemon=True, name="SDN-TrayWakeListener").start()
        except Exception as exc:
            _log.debug(f"Restore event listener skipped: {exc}")

    _CLIPBOARD_MEDIA_HOSTS = (
        ("youtube.com", "YouTube"),
        ("youtu.be", "YouTube"),
        ("tiktok.com", "TikTok"),
        ("instagram.com", "Instagram"),
        ("facebook.com", "Facebook"),
        ("fb.watch", "Facebook"),
        ("x.com", "X"),
        ("twitter.com", "X"),
        ("soundcloud.com", "SoundCloud"),
        ("vimeo.com", "Vimeo"),
        ("reddit.com", "Reddit"),
        ("twitch.tv", "Twitch"),
        ("dailymotion.com", "Dailymotion"),
        ("pinterest.com", "Pinterest"),
        ("pin.it", "Pinterest"),
    )
    _CLIPBOARD_DIRECT_MEDIA_RE = re.compile(
        r"\.(?:mp4|mkv|webm|mov|mp3|m4a|flac|wav|opus|ogg)(?:\?.*)?$",
        re.IGNORECASE,
    )

    @classmethod
    def _detect_supported_media_url(cls, raw_text):
        """Return (clean_url, platform_label) if raw_text is a single supported media URL."""
        text = str(raw_text or "").strip()
        if not text or len(text) > 1500 or "\n" in text or "\r" in text or " " in text:
            return None, ""
        if not re.match(r"^https?://", text, flags=re.IGNORECASE):
            return None, ""
        try:
            parsed = urllib.parse.urlparse(text)
            host = (parsed.hostname or "").lower().lstrip("www.")
            if not host:
                return None, ""
            for domain, label in cls._CLIPBOARD_MEDIA_HOSTS:
                if host == domain or host.endswith("." + domain):
                    # Ignore bare homepages like https://youtube.com/
                    if not parsed.path or parsed.path.strip("/") == "":
                        return None, ""
                    return text, label
            if cls._CLIPBOARD_DIRECT_MEDIA_RE.search(parsed.path or ""):
                return text, "رابط مباشر"
        except Exception:
            return None, ""
        return None, ""

    def _is_main_window_foreground(self):
        if sys.platform != "win32":
            return False
        if getattr(self, "_hidden_to_tray", False) or getattr(self, "_main_hidden_by_user", False):
            return False
        try:
            form = getattr(self._window, "native", None) if self._window else None
            if form is None or getattr(form, "IsDisposed", False):
                return False
            hwnd = int(form.Handle.ToInt64())
            fg = ctypes.windll.user32.GetForegroundWindow()
            return bool(hwnd and fg and int(fg) == hwnd)
        except Exception:
            return False

    def _trigger_clipboard_quick_action(self, url, action):
        """Execute quick action from the floating Smart Clipboard Popup."""
        try:
            if action == "open":
                self.restore_from_tray()
                self.handle_extension_url(url)
            elif action == "mp3":
                self.quick_download_from_browser(url, quality="mp3", mode="single")
            else:
                self.quick_download_from_browser(url, quality="best", mode="single")
        except Exception as exc:
            _log.debug(f"Clipboard popup action failed: {exc}")

    def _show_clipboard_popup(self, url, platform_label):
        """Display a sleek Smoked Obsidian & Titanium Chrome toast popup above the Windows taskbar."""
        if sys.platform != "win32":
            return False
        form = getattr(self._window, "native", None) if self._window else None
        if form is None or getattr(form, "IsDisposed", False):
            return False
        try:
            import importlib
            winforms = importlib.import_module("System.Windows.Forms")
            drawing = importlib.import_module("System.Drawing")
            MethodInvoker = getattr(winforms, "MethodInvoker", None)
            if MethodInvoker is None:
                return False

            def _create_popup():
                try:
                    prev = getattr(self, "_clipboard_popup_form", None)
                    if prev is not None and not getattr(prev, "IsDisposed", False):
                        try:
                            prev.Close()
                            prev.Dispose()
                        except Exception:
                            pass

                    popup = winforms.Form()
                    popup.FormBorderStyle = getattr(winforms.FormBorderStyle, "None")
                    popup.StartPosition = winforms.FormStartPosition.Manual
                    popup.ShowInTaskbar = False
                    popup.TopMost = True
                    popup.Size = drawing.Size(356, 118)
                    popup.BackColor = drawing.Color.FromArgb(11, 14, 20)  # #0B0E14 Smoked Obsidian
                    popup.RightToLeft = winforms.RightToLeft.Yes
                    popup.RightToLeftLayout = False

                    wa = winforms.Screen.PrimaryScreen.WorkingArea
                    popup.Location = drawing.Point(wa.Right - popup.Width - 16, wa.Bottom - popup.Height - 16)

                    # Hairline titanium border panel
                    border_panel = winforms.Panel()
                    border_panel.Dock = winforms.DockStyle.Fill
                    border_panel.BackColor = drawing.Color.FromArgb(30, 36, 48)
                    border_panel.Padding = winforms.Padding(1)
                    inner = winforms.Panel()
                    inner.Dock = winforms.DockStyle.Fill
                    inner.BackColor = drawing.Color.FromArgb(11, 14, 20)
                    border_panel.Controls.Add(inner)
                    popup.Controls.Add(border_panel)

                    # Header title
                    lbl_title = winforms.Label()
                    lbl_title.Text = f"AuraMedia  •  رابط {platform_label}"
                    lbl_title.ForeColor = drawing.Color.FromArgb(248, 250, 252)
                    lbl_title.Font = drawing.Font("Segoe UI", 9.5, drawing.FontStyle.Bold)
                    lbl_title.AutoSize = False
                    lbl_title.TextAlign = drawing.ContentAlignment.MiddleRight
                    lbl_title.SetBounds(42, 10, 298, 22)
                    inner.Controls.Add(lbl_title)

                    # Close X button
                    btn_close = winforms.Button()
                    btn_close.Text = "✕"
                    btn_close.FlatStyle = winforms.FlatStyle.Flat
                    btn_close.FlatAppearance.BorderSize = 0
                    btn_close.BackColor = drawing.Color.FromArgb(11, 14, 20)
                    btn_close.ForeColor = drawing.Color.FromArgb(148, 163, 184)
                    btn_close.Font = drawing.Font("Segoe UI", 9.0, drawing.FontStyle.Regular)
                    btn_close.SetBounds(10, 8, 26, 24)
                    inner.Controls.Add(btn_close)

                    # Truncated URL preview
                    short_url = url if len(url) <= 48 else (url[:45] + "...")
                    lbl_url = winforms.Label()
                    lbl_url.Text = short_url
                    lbl_url.RightToLeft = winforms.RightToLeft.No
                    lbl_url.ForeColor = drawing.Color.FromArgb(148, 163, 184)
                    lbl_url.Font = drawing.Font("Consolas", 8.5, drawing.FontStyle.Regular)
                    lbl_url.AutoSize = False
                    lbl_url.TextAlign = drawing.ContentAlignment.MiddleLeft
                    lbl_url.SetBounds(14, 36, 326, 20)
                    inner.Controls.Add(lbl_url)

                    # Action Buttons: Video (Titanium Chrome), MP3 (Obsidian Slate), Open (Ghost)
                    btn_video = winforms.Button()
                    btn_video.Text = "تنزيل فيديو"
                    btn_video.FlatStyle = winforms.FlatStyle.Flat
                    btn_video.FlatAppearance.BorderSize = 0
                    btn_video.BackColor = drawing.Color.FromArgb(241, 245, 249)
                    btn_video.ForeColor = drawing.Color.FromArgb(8, 10, 15)
                    btn_video.Font = drawing.Font("Segoe UI", 9.0, drawing.FontStyle.Bold)
                    btn_video.SetBounds(218, 68, 122, 34)
                    inner.Controls.Add(btn_video)

                    btn_mp3 = winforms.Button()
                    btn_mp3.Text = "صوت MP3"
                    btn_mp3.FlatStyle = winforms.FlatStyle.Flat
                    btn_mp3.FlatAppearance.BorderSize = 1
                    btn_mp3.FlatAppearance.BorderColor = drawing.Color.FromArgb(46, 56, 74)
                    btn_mp3.BackColor = drawing.Color.FromArgb(22, 28, 40)
                    btn_mp3.ForeColor = drawing.Color.FromArgb(241, 245, 249)
                    btn_mp3.Font = drawing.Font("Segoe UI", 9.0, drawing.FontStyle.Bold)
                    btn_mp3.SetBounds(106, 68, 104, 34)
                    inner.Controls.Add(btn_mp3)

                    btn_open = winforms.Button()
                    btn_open.Text = "فتح"
                    btn_open.FlatStyle = winforms.FlatStyle.Flat
                    btn_open.FlatAppearance.BorderSize = 1
                    btn_open.FlatAppearance.BorderColor = drawing.Color.FromArgb(35, 43, 58)
                    btn_open.BackColor = drawing.Color.FromArgb(15, 19, 28)
                    btn_open.ForeColor = drawing.Color.FromArgb(148, 163, 184)
                    btn_open.Font = drawing.Font("Segoe UI", 9.0, drawing.FontStyle.Regular)
                    btn_open.SetBounds(14, 68, 84, 34)
                    inner.Controls.Add(btn_open)

                    timer = winforms.Timer()
                    timer.Interval = 9500

                    def _dismiss(_s=None, _e=None):
                        try:
                            timer.Stop()
                            timer.Dispose()
                        except Exception:
                            pass
                        try:
                            if not getattr(popup, "IsDisposed", False):
                                popup.Close()
                                popup.Dispose()
                        except Exception:
                            pass
                        if getattr(self, "_clipboard_popup_form", None) is popup:
                            self._clipboard_popup_form = None

                    def _on_action(kind):
                        def _cb(_s, _e):
                            _dismiss()
                            threading.Thread(
                                target=self._trigger_clipboard_quick_action,
                                args=(url, kind),
                                daemon=True,
                                name=f"SDN-ClipAct-{kind}",
                            ).start()
                        return _cb

                    btn_close.Click += _dismiss
                    btn_video.Click += _on_action("video")
                    btn_mp3.Click += _on_action("mp3")
                    btn_open.Click += _on_action("open")
                    timer.Tick += _dismiss

                    self._clipboard_popup_form = popup
                    popup.Show()
                    timer.Start()
                except Exception as inner_exc:
                    _log.debug(f"Clipboard popup render skipped: {inner_exc}")

            form.BeginInvoke(MethodInvoker(_create_popup))
            return True
        except Exception as exc:
            _log.debug(f"Clipboard popup dispatch skipped: {exc}")
            return False

    def _start_clipboard_watcher(self):
        """Start background clipboard monitor thread for Smart Clipboard Popup."""
        if sys.platform != "win32":
            return
        if getattr(self, "_clipboard_thread", None) is not None and self._clipboard_thread.is_alive():
            return
        self._clipboard_stop.clear()
        try:
            self._last_clipboard_seen = str(get_clipboard_text() or "").strip()
        except Exception:
            self._last_clipboard_seen = ""

        def _watch_loop():
            while not self._clipboard_stop.is_set():
                try:
                    if getattr(self, "_clipboard_watcher", True):
                        raw = str(get_clipboard_text() or "").strip()
                        if raw and raw != self._last_clipboard_seen:
                            self._last_clipboard_seen = raw
                            url, platform = self._detect_supported_media_url(raw)
                            if url and not self._is_main_window_foreground():
                                self._show_clipboard_popup(url, platform)
                except Exception:
                    pass
                self._clipboard_stop.wait(1.0)

        t = threading.Thread(target=_watch_loop, daemon=True, name="SDN-ClipboardWatcher")
        self._clipboard_thread = t
        t.start()

    def _shutdown_background_services(self):
        """Cleanly tear down tray icon, clipboard watcher, scheduler, AirBeam, and child windows before exit."""
        try:
            self._clipboard_stop.set()
        except Exception:
            pass
        try:
            self._restore_event_stop.set()
            if self._restore_event_handle and sys.platform == 'win32':
                try:
                    ctypes.windll.kernel32.SetEvent(self._restore_event_handle)
                    ctypes.windll.kernel32.CloseHandle(self._restore_event_handle)
                except Exception:
                    pass
                self._restore_event_handle = None
        except Exception:
            pass
        self.cleanup_system_tray()
        try:
            self._scheduler_stop.set()
        except Exception:
            pass
        try:
            self.stop_airbeam_share()
        except Exception:
            pass
        if getattr(self, "_sniffer_win", None) is not None:
            try:
                self._sniffer_win.destroy()
            except Exception:
                pass
        if getattr(self, "_youtube_browser_win", None) is not None:
            try:
                self._youtube_browser_win.destroy()
            except Exception:
                pass

    def handle_main_closing(self):
        """Handle main window close (X): hide to system tray unless explicitly quitting."""
        if getattr(self, "_force_quit", False) or getattr(self, "_update_restart_started", False):
            self._shutdown_background_services()
            return True

        if getattr(self, "_minimize_to_tray", True):
            try:
                res = self.hide_to_tray(show_notice=True)
                if res.get("ok"):
                    return False
            except Exception as exc:
                _log.debug(f"Minimize to tray fallback to close: {exc}")

        if getattr(self, "_youtube_browser_win", None) is not None and self._window:
            try:
                self._main_hidden_by_user = True
                self._window.hide()
                return False
            except Exception:
                pass

        self._shutdown_background_services()
        return True

    def quit_app(self):
        """Explicitly exit SDN completely (e.g. from the system tray Exit menu)."""
        self._force_quit = True
        self._shutdown_background_services()
        form = getattr(self._window, 'native', None) if self._window else None
        try:
            if form is not None and not getattr(form, "IsDisposed", False):
                import importlib
                winforms = importlib.import_module("System.Windows.Forms")
                MethodInvoker = getattr(winforms, "MethodInvoker", None)
                if MethodInvoker and hasattr(form, "BeginInvoke"):
                    form.BeginInvoke(MethodInvoker(form.Close))
                    return {"ok": True, "quitting": True}
            if self._window:
                self._window.destroy()
        except Exception as exc:
            _log.debug(f"Quit close note: {exc}")
        return {"ok": True, "quitting": True}

    def close_window(self):
        """Close the main desktop window cleanly (hides to tray when minimize-to-tray is active)."""
        if self.handle_main_closing() is False:
            return {"ok": True, "hidden": True}
        self._force_quit = True
        try:
            if self._window:
                self._window.destroy()
        except Exception:
            pass
        return {"ok": True}

    def get_app_info(self):
        try:
            import yt_dlp
            yt_dlp_version = getattr(yt_dlp.version, '__version__', 'unknown')
        except Exception:
            yt_dlp_version = 'unknown'
        return {
            'version': CURRENT_APP_VERSION,
            'bundled_version': BUNDLED_APP_VERSION,
            'hotpatched': bool(ACTIVE_LIVE_UPDATE_DIR),
            'repo': GITHUB_REPO,
            'yt_dlp_version': yt_dlp_version,
            'save_dir': self.save_dir,
        }

    def _read_history_raw(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
        try:
            with self._history_lock:
                if os.path.exists(config_path):
                    with open(config_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, list):
                        return data
        except (json.JSONDecodeError, IOError) as e:
            _log.warning(f"History file unreadable, preserving file on disk: {e}")
        except Exception as e:
            _log.debug(f"History load skipped: {e}")
        return []

    def get_history(self):
        data = self._read_history_raw()
        for item in data:
            if isinstance(item, dict):
                if item.get('filepath'):
                    item['file_exists'] = os.path.exists(item['filepath'])
                if item.get('playlist_dir'):
                    item['playlist_dir_exists'] = os.path.isdir(item['playlist_dir'])
                if item.get('playlist_title'):
                    item['playlist_title'] = _clean_playlist_title(item['playlist_title'], max_len=48)
        return data

    def get_history_file_states(self):
        """Return a mapping of normalized {filepath: exists} for all history items."""
        history = self.get_history()
        states = {}
        for item in history:
            fp = item.get('filepath')
            if fp:
                norm = os.path.normcase(os.path.normpath(str(fp)))
                exists = bool(item.get('file_exists', os.path.exists(fp)))
                states[norm] = exists
                states[str(fp)] = exists
        return states

    def _start_history_file_watcher(self):
        """Lightweight file watcher (3.5s interval + JSON mtime cache) for history items."""
        def _watcher_loop():
            last_states = {}
            cached_history = []
            cached_hist_sig = None
            hist_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
            while True:
                time.sleep(3.5)
                win = getattr(self, '_window', None)
                if not win:
                    continue
                try:
                    st = os.stat(hist_path)
                    sig = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
                if sig != cached_hist_sig:
                    cached_history = self._read_history_raw()
                    cached_hist_sig = sig
                if not cached_history:
                    continue

                current_states = {}
                state_changed = False
                for item in cached_history[:200]:
                    fp = item.get('filepath') if isinstance(item, dict) else None
                    if fp:
                        norm = os.path.normcase(os.path.normpath(str(fp)))
                        exists = os.path.exists(fp)
                        current_states[norm] = exists
                        current_states[str(fp)] = exists
                        if norm in last_states:
                            if last_states[norm] != exists:
                                state_changed = True
                        else:
                            last_states[norm] = exists

                if state_changed:
                    last_states = current_states
                    try:
                        js = f"if (window.onHistoryFileStateChange) window.onHistoryFileStateChange({json.dumps(current_states)});"
                        win.evaluate_js(js)
                    except Exception:
                        pass
                else:
                    last_states = current_states

        threading.Thread(target=_watcher_loop, daemon=True, name="HistoryFileWatcher").start()

    def add_history(self, item):
        if not isinstance(item, dict):
            return False
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
        try:
            with self._history_lock:
                history = self._read_history_raw()
                # A media URL may legitimately be downloaded multiple times at different
                # qualities. Deduplicate only the exact output file.
                item_path = os.path.normcase(os.path.normpath(str(item.get('filepath') or '')))
                item_stem = os.path.splitext(item_path)[0] if item_path else ''
                if item_path:
                    cleaned_history = []
                    for existing in history:
                        ex_raw = str(existing.get('filepath') or '')
                        ex_norm = os.path.normcase(os.path.normpath(ex_raw)) if ex_raw else ''
                        if ex_norm == item_path:
                            continue
                        # Drop stale pre-conversion ghost entry (e.g. temp .m4a replaced by final .mp3)
                        if item_stem and ex_norm and os.path.splitext(ex_norm)[0] == item_stem and not os.path.exists(ex_raw):
                            continue
                        cleaned_history.append(existing)
                    history = cleaned_history
                history.insert(0, item)
                history = history[:2000]
                self._atomic_write_json(config_path, history)
            return True
        except Exception as e:
            _log.warning(f"Failed to save history: {e}")
            return False

    def clear_history(self):
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
        try:
            with self._history_lock:
                if os.path.exists(config_path):
                    os.remove(config_path)
            _log.info("History cleared")
            return True
        except Exception as e:
            _log.warning(f"Failed to clear history: {e}")
            return False

    def delete_history_item(self, filepath_or_url):
        """Remove a single item from history preferring exact filepath, then URL, then title."""
        if not filepath_or_url:
            return {'success': False}
        raw_target = str(filepath_or_url)
        norm_target = os.path.normcase(os.path.normpath(raw_target))
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
        with self._history_lock:
            history = self._read_history_raw()
            match_idx = -1
            for i, item in enumerate(history):
                fp = os.path.normcase(os.path.normpath(str(item.get('filepath') or '')))
                if fp and fp == norm_target:
                    match_idx = i
                    break
            if match_idx < 0:
                for i, item in enumerate(history):
                    if str(item.get('url') or '') == raw_target:
                        match_idx = i
                        break
            if match_idx < 0:
                for i, item in enumerate(history):
                    if str(item.get('title') or '') == raw_target:
                        match_idx = i
                        break
            if match_idx >= 0:
                new_history = history[:match_idx] + history[match_idx + 1:]
                try:
                    self._atomic_write_json(config_path, new_history)
                    return {'success': True}
                except Exception as e:
                    _log.warning(f"Failed to delete history item: {e}")
        return {'success': False}

    def delete_history_group(self, playlist_dir):
        """Remove all history entries belonging to a specific playlist directory."""
        if not playlist_dir:
            return {'success': False, 'removed': 0}
        norm_dir = os.path.normcase(os.path.normpath(str(playlist_dir)))
        config_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
        with self._history_lock:
            history = self._read_history_raw()
            kept = []
            removed = 0
            for item in history:
                pdir = os.path.normcase(os.path.normpath(str(item.get('playlist_dir') or ''))) if item.get('playlist_dir') else ''
                if pdir and pdir == norm_dir:
                    removed += 1
                else:
                    kept.append(item)
            if removed > 0:
                try:
                    self._atomic_write_json(config_path, kept)
                    return {'success': True, 'removed': removed}
                except Exception as e:
                    _log.warning(f"Failed to delete history group: {e}")
                    return {'success': False, 'removed': 0}
        return {'success': False, 'removed': 0}

    @staticmethod
    def _resolve_downloaded_filepath(file_path, output_ext=''):
        """Resolve the actual on-disk media file path (handles pre-FFmpeg .m4a -> .mp3 paths)."""
        if not file_path:
            return ''
        raw_fp = os.path.normpath(str(file_path))
        if os.path.isfile(raw_fp):
            return raw_fp
        stem, _ = os.path.splitext(raw_fp)
        candidates = []
        clean_ext = str(output_ext or '').strip().lstrip('.').lower()
        if clean_ext:
            candidates.append(f"{stem}.{clean_ext}")
        for ext in ('mp3', 'm4a', 'mp4', 'mkv', 'webm', 'opus', 'flac', 'wav'):
            c = f"{stem}.{ext}"
            if c not in candidates:
                candidates.append(c)
        for cand in candidates:
            if os.path.isfile(cand):
                return cand
        return raw_fp

    def _notify_history_updated(self, force=False):
        win = getattr(self, '_window', None)
        if not win:
            return
        now = time.monotonic()
        last_ts = getattr(self, '_last_hist_notify_ts', 0.0)
        if not force and (now - last_ts) < 0.28:
            return
        self._last_hist_notify_ts = now
        try:
            win.evaluate_js("if (window.refreshHistoryUI) window.refreshHistoryUI();")
        except Exception:
            pass

    def _record_download_history_item(
        self,
        filepath,
        *,
        title='',
        quality='',
        media_type='video',
        url='',
        is_playlist_item=False,
        playlist_title='',
        playlist_dir='',
        output_ext='',
        notify=True,
    ):
        """Record any completed single or playlist item into persistent history immediately."""
        resolved_fp = self._resolve_downloaded_filepath(filepath, output_ext=output_ext)
        if not resolved_fp:
            return False
        ext_lower = os.path.splitext(resolved_fp)[1].lower()
        _IMAGE_HIST_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif', '.tiff', '.heic', '.svg')
        is_audio = (
            str(media_type or '').lower() == 'audio'
            or ext_lower in ('.mp3', '.m4a', '.aac', '.wav', '.flac', '.opus', '.ogg', '.wma')
        )
        is_image = (
            str(media_type or '').lower() == 'image'
            or ext_lower in _IMAGE_HIST_EXTS
        )
        is_file = str(media_type or '').lower() == 'file' and not is_image and not is_audio
        clean_title = str(title or '').strip()
        if not clean_title or clean_title.startswith(('http://', 'https://')):
            clean_title = Path(resolved_fp).stem or 'وسائط محمّلة'
        clean_quality = str(quality or '').strip() or (
            'صوت MP3' if is_audio else ('صورة' if is_image else ('ملف' if is_file else 'فيديو'))
        )
        eff_pl_dir = ''
        eff_pl_title = ''
        if is_playlist_item:
            eff_pl_dir = os.path.normpath(str(playlist_dir or os.path.dirname(resolved_fp)))
            eff_pl_title = _clean_playlist_title(playlist_title or Path(eff_pl_dir).name or 'قائمة تشغيل', max_len=48)
        item = {
            'title': clean_title,
            'quality': clean_quality,
            'type': 'audio' if is_audio else ('image' if is_image else ('file' if is_file else 'video')),
            'filepath': resolved_fp,
            'url': str(url or ''),
            'date': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
            'is_playlist_item': bool(is_playlist_item),
            'playlist_title': eff_pl_title,
            'playlist_dir': eff_pl_dir,
        }
        ok = self.add_history(item)
        if ok and notify:
            self._notify_history_updated(force=False)
        return ok

    # ================================================================
    # Window & File system utilities
    # ================================================================
    def set_window(self, window):
        self._window = window

    def get_save_dir(self):
        return self.save_dir

    def open_folder(self, path=None):
        now = time.time()
        if hasattr(self, '_last_open_folder_time') and (now - self._last_open_folder_time < 1.5):
            _log.debug("Debounced duplicate open_folder call")
            return
        self._last_open_folder_time = now
        target = str(path or self.save_dir or '').strip()
        try:
            if not target:
                return
            norm_target = os.path.normpath(target)
            if not os.path.isdir(norm_target):
                # Never execute arbitrary files passed to open_folder; only open parent directory
                # if it lives under save_dir or matches a known history entry.
                parent_dir = os.path.dirname(norm_target)
                save_abs = os.path.normcase(os.path.abspath(self.save_dir or ''))
                cand_abs = os.path.normcase(os.path.abspath(norm_target))
                known_fp = any(
                    os.path.normcase(os.path.abspath(str(it.get('filepath') or ''))) == cand_abs
                    for it in (self.get_history() or [])
                    if it.get('filepath')
                )
                in_save_dir = bool(save_abs and (cand_abs == save_abs or cand_abs.startswith(save_abs + os.sep)))
                if parent_dir and os.path.isdir(parent_dir) and (in_save_dir or known_fp):
                    norm_target = parent_dir
                else:
                    return
            if sys.platform == 'win32':
                os.startfile(norm_target)
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', norm_target])
            else:
                subprocess.Popen(['xdg-open', norm_target])
            _log.debug(f"Opened folder: {norm_target}")
        except Exception as e:
            _log.warning(f"Failed to open folder: {e}")

    def locate_file(self, filepath):
        now = time.time()
        if hasattr(self, '_last_locate_file_time') and (now - self._last_locate_file_time < 1.5):
            _log.debug("Debounced duplicate locate_file call")
            return
        self._last_locate_file_time = now
        try:
            if not filepath:
                return self.open_folder()
            norm_path = os.path.normpath(filepath)
            if os.path.exists(norm_path):
                if sys.platform == 'win32':
                    subprocess.Popen(['explorer.exe', '/select,', norm_path])
                elif sys.platform == 'darwin':
                    subprocess.Popen(['open', '-R', norm_path])
                else:
                    self.open_folder(os.path.dirname(norm_path))
                _log.debug(f"Located file: {norm_path}")
            else:
                self.open_folder(os.path.dirname(norm_path) if os.path.dirname(norm_path) else None)
        except Exception as e:
            _log.warning(f"Failed to locate file: {e}")
            self.open_folder()

    def play_file(self, filepath):
        """Open or play media file using native system handler."""
        _PLAYABLE_EXTS = {
            '.mp3', '.m4a', '.aac', '.flac', '.ogg', '.wav', '.opus', '.wma',
            '.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv', '.m4v', '.ts',
            '.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp', '.avif', '.svg', '.pdf',
        }
        try:
            norm_path = os.path.normpath(str(filepath or ''))
            if os.path.isfile(norm_path) and Path(norm_path).suffix.lower() in _PLAYABLE_EXTS:
                if sys.platform == 'win32':
                    os.startfile(norm_path)
                elif sys.platform == 'darwin':
                    subprocess.Popen(['open', norm_path])
                else:
                    subprocess.Popen(['xdg-open', norm_path])
                return {'success': True}
        except Exception as e:
            _log.warning(f"Failed to play file: {e}")
        return {'success': False}

    def check_duplicate(self, url=None, title=None, target_type=None, is_playlist=None, total_count=None):
        """Check if URL or title has already been downloaded into save_dir or history to prevent duplicate waste.
        Respects format: downloading MP3 when video exists (or vice versa) is allowed!
        Only flags duplicate if the SAME format (video vs video, or audio vs audio) already exists.
        Supports full playlist duplicate detection as well."""
        history = self.get_history() or []
        import re

        AUDIO_EXTS = {'.mp3', '.m4a', '.flac', '.wav', '.opus', '.ogg', '.wma', '.aac'}
        VIDEO_EXTS = {'.mp4', '.mkv', '.webm', '.avi', '.mov', '.flv', '.wmv', '.m4v'}
        VALID_MEDIA_EXTS = AUDIO_EXTS | VIDEO_EXTS

        # Normalize target_type: 'audio', 'video', or None (check both)
        norm_target = None
        if target_type:
            tt_str = str(target_type).strip().lower()
            if tt_str in ('audio', 'mp3', 'm4a', 'flac', 'opus', 'wav', 'aac') or 'audio' in tt_str or 'صوت' in tt_str:
                norm_target = 'audio'
            elif tt_str in ('video', 'mp4', 'mkv', 'webm', 'avi', 'mov', 'فيديو') or 'video' in tt_str:
                norm_target = 'video'

        def _get_entry_type(entry_name_or_ext, hist_item=None):
            if hist_item:
                h_type = str(hist_item.get('type') or '').lower()
                if h_type == 'audio':
                    return 'audio'
                if h_type == 'video':
                    return 'video'
                h_quality = str(hist_item.get('quality') or '').lower()
                if 'mp3' in h_quality or 'صوت' in h_quality:
                    return 'audio'
                if 'video' in h_quality or 'فيديو' in h_quality:
                    return 'video'
            if entry_name_or_ext:
                s = str(entry_name_or_ext).strip().lower()
                if not s.startswith('.'):
                    s = Path(s).suffix.lower()
                if s in AUDIO_EXTS:
                    return 'audio'
                if s in VIDEO_EXTS:
                    return 'video'
            return None

        # Check for playlist duplicate (respect explicit is_playlist=False)
        is_pl = (
            bool(is_playlist)
            if is_playlist is not None
            else (('list=' in str(url or '')) or ('/playlist' in str(url or '')))
        )
        if is_pl:
            target_exts = AUDIO_EXTS if norm_target == 'audio' else VIDEO_EXTS
            # 1. Check if playlist folder exists in save_dir and contains files of the target format
            if os.path.exists(self.save_dir):
                norm_p_title = title.strip().lower() if title else ""
                try:
                    with os.scandir(self.save_dir) as entries:
                        for entry in entries:
                            if entry.is_dir():
                                e_name_lower = entry.name.strip().lower()
                                is_match = False
                                if norm_p_title and e_name_lower == norm_p_title:
                                    is_match = True
                                elif 'watch later' in e_name_lower or 'مشاهدة لاحقاً' in e_name_lower or 'مشاهده لاحقا' in e_name_lower:
                                    if 'WL' in (url or '').upper() or 'watch later' in norm_p_title or 'مشاهدة' in norm_p_title or 'مشاهده' in norm_p_title:
                                        is_match = True
                                
                                if is_match:
                                    matching_files = []
                                    with os.scandir(entry.path) as sub_entries:
                                        for sub_entry in sub_entries:
                                            if sub_entry.is_file():
                                                fext = Path(sub_entry.name).suffix.lower()
                                                if fext in target_exts and os.path.getsize(sub_entry.path) > 1024:
                                                    matching_files.append(sub_entry.path)
                                    if len(matching_files) >= 1:
                                        tot = int(total_count) if (total_count and int(total_count) > 0) else None
                                        if tot and len(matching_files) < tot:
                                            _log.info(f"Playlist folder partial match: {entry.name} ({len(matching_files)}/{tot} items in {norm_target})")
                                            return {
                                                'is_duplicate': False,
                                                'is_partial': True,
                                                'is_playlist': True,
                                                'matched_title': entry.name,
                                                'filepath': entry.path,
                                                'reason': 'playlist_partial',
                                                'format': norm_target or 'media',
                                                'existing_count': len(matching_files),
                                                'total_count': tot,
                                                'remaining_count': tot - len(matching_files),
                                                'count': len(matching_files)
                                            }
                                        _log.info(f"Playlist folder duplicate found: {entry.name} ({len(matching_files)} items in {norm_target})")
                                        return {
                                            'is_duplicate': True,
                                            'is_playlist': True,
                                            'matched_title': entry.name,
                                            'filepath': entry.path,
                                            'reason': 'playlist_folder_exists',
                                            'format': norm_target or 'media',
                                            'count': len(matching_files),
                                            'total_count': tot or len(matching_files)
                                        }
                except Exception as ex:
                    _log.debug(f"Playlist folder scan exception: {ex}")

            # 2. Check history for playlist items with target format
            if url and 'list=' in url:
                m_list = re.search(r'list=([a-zA-Z0-9_-]+)', url)
                if m_list:
                    list_id = m_list.group(1)
                    hist_matches = 0
                    first_fp = ''
                    for h in history:
                        h_url = h.get('url', '')
                        if list_id in h_url:
                            fp = h.get('filepath', '')
                            if fp and os.path.exists(fp):
                                if _get_entry_type(fp, hist_item=h) == norm_target:
                                    hist_matches += 1
                                    if not first_fp:
                                        first_fp = fp
                    if hist_matches >= 3:
                        tot = int(total_count) if (total_count and int(total_count) > 0) else None
                        if tot and hist_matches < tot:
                            return {
                                'is_duplicate': False,
                                'is_partial': True,
                                'is_playlist': True,
                                'matched_title': title or 'قائمة تشغيل سابقة',
                                'filepath': first_fp,
                                'reason': 'playlist_partial_history',
                                'format': norm_target or 'media',
                                'existing_count': hist_matches,
                                'total_count': tot,
                                'remaining_count': tot - hist_matches,
                                'count': hist_matches
                            }
                        return {
                            'is_duplicate': True,
                            'is_playlist': True,
                            'matched_title': title or 'قائمة تشغيل سابقة',
                            'filepath': first_fp,
                            'reason': 'playlist_history',
                            'format': norm_target or 'media',
                            'count': hist_matches,
                            'total_count': tot or hist_matches
                        }

        # If checking a playlist and it was not a full duplicate, never fall through to single-video duplicate matching!
        if is_pl:
            return {'is_duplicate': False, 'matched_title': '', 'filepath': ''}

        def _norm_title(t):
            if not t:
                return ""
            t = re.sub(r'\.(?:mp4|mkv|webm|avi|mov|flv|wmv|m4v|mp3|m4a|flac|wav|opus|ogg|wma|aac)$', '', t, flags=re.IGNORECASE)
            t = re.sub(r'[\(\[\{].*?[\)\]\}]', '', t)
            t = re.sub(r'(?:official\s*(?:music\s*)?video|official\s*audio|lyrics?|full\s*album|4k|hd|1080p|720p|480p|360p)', '', t, flags=re.IGNORECASE)
            return "".join(c for c in t if c.isalnum()).lower()

        def _is_match(t1, t2):
            if not t1 or not t2:
                return False
            r1 = "".join(c for c in t1 if c.isalnum()).lower()
            r2 = "".join(c for c in t2 if c.isalnum()).lower()
            if r1 and r2 and r1 == r2:
                return True
            c1 = _norm_title(t1)
            c2 = _norm_title(t2)
            if c1 and c2 and c1 == c2:
                return True
            for a, b in ((c1, c2), (r1, r2)):
                if a and b:
                    shorter, longer = min(len(a), len(b)), max(len(a), len(b))
                    if shorter >= 8 and (a in b or b in a) and (shorter / longer >= 0.80):
                        return True
            return False

        # 1. Check history by URL
        if url:
            from downloader import clean_url
            try:
                cleaned = clean_url(url)
            except Exception:
                cleaned = url.split('&')[0]

            v_id = None
            m = re.search(r'(?:v=|\/shorts\/|youtu\.be\/)([a-zA-Z0-9_-]{11})', url)
            if m:
                v_id = m.group(1)

            for h in history:
                h_url = h.get('url', '')
                if not h_url:
                    continue
                is_url_match = False
                if v_id:
                    hm = re.search(r'(?:v=|\/shorts\/|youtu\.be\/)([a-zA-Z0-9_-]{11})', h_url)
                    if hm and hm.group(1) == v_id:
                        is_url_match = True
                if not is_url_match:
                    try:
                        clean_h = clean_url(h_url)
                    except Exception:
                        clean_h = h_url.split('&')[0]
                    if h_url == url or (cleaned and clean_h and cleaned == clean_h):
                        is_url_match = True

                if is_url_match:
                    fp = h.get('filepath', '')
                    if not fp or os.path.exists(fp):
                        h_entry_type = _get_entry_type(fp, hist_item=h)
                        if norm_target and h_entry_type and h_entry_type != norm_target:
                            # Different format: e.g. existing is audio, user wants video -> ALLOWED!
                            continue
                        return {
                            'is_duplicate': True,
                            'matched_title': h.get('title') or 'مقطع سابق',
                            'filepath': fp,
                            'reason': 'url',
                            'format': h_entry_type or norm_target or 'media'
                        }

        # 2. Check history and save_dir by title
        if title:
            # Check history
            for h in history:
                h_title = h.get('title', '')
                if h_title and _is_match(title, h_title):
                    fp = h.get('filepath', '')
                    if not fp or os.path.exists(fp):
                        h_entry_type = _get_entry_type(fp, hist_item=h)
                        if norm_target and h_entry_type and h_entry_type != norm_target:
                            # Different format: e.g. existing is audio, user wants video -> ALLOWED!
                            continue
                        return {
                            'is_duplicate': True,
                            'matched_title': h_title,
                            'filepath': fp,
                            'reason': 'title',
                            'format': h_entry_type or norm_target or 'media'
                        }

            # Check save_dir files (and subfolders for playlists)
            if os.path.exists(self.save_dir):
                def _scan_folder(folder_path, depth=0):
                    if depth > 1:
                        return None
                    try:
                        with os.scandir(folder_path) as entries:
                            for entry in entries:
                                if entry.is_file():
                                    ext = Path(entry.name).suffix.lower()
                                    if ext not in VALID_MEDIA_EXTS:
                                        continue
                                    stem = Path(entry.name).stem
                                    if _is_match(title, stem):
                                        entry_type = _get_entry_type(ext)
                                        if norm_target and entry_type and entry_type != norm_target:
                                            continue
                                        return {
                                            'is_duplicate': True,
                                            'matched_title': entry.name,
                                            'filepath': entry.path,
                                            'reason': 'file_exists',
                                            'format': entry_type or norm_target or 'media'
                                        }
                                elif entry.is_dir() and depth == 0:
                                    res_sub = _scan_folder(entry.path, depth=depth + 1)
                                    if res_sub:
                                        return res_sub
                    except Exception:
                        pass
                    return None

                disk_match = _scan_folder(self.save_dir)
                if disk_match:
                    return disk_match

        return {'is_duplicate': False, 'matched_title': '', 'filepath': ''}

    def choose_folder(self):
        if self._window:
            result = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=self.save_dir)
            if result and len(result) > 0:
                self.save_dir = result[0]
                self._save_config()
                _log.info(f"Save directory changed to: {self.save_dir}")
                return self.save_dir
        return self.save_dir

    def choose_cookie_file(self):
        if self._window:
            file_types = ('Cookie Files (*.txt)', 'All files (*.*)')
            result = self._window.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=False, file_types=file_types)
            if result and len(result) > 0:
                _log.debug(f"Cookie file selected: {result[0]}")
                return result[0]
        return ""

    # ================================================================
    # Music Player APIs (Disk-Persisted Across Restarts & Updates)
    # ================================================================
    def _audio_library_path(self):
        return os.path.join(os.path.expanduser("~"), ".sdn_audio_library.json")

    def _read_audio_library_raw(self):
        path = self._audio_library_path()
        default = {'manual_tracks': [], 'cleared_all': False, 'hidden_paths': []}
        try:
            with self._audio_lib_lock:
                if os.path.exists(path):
                    with open(path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    if isinstance(data, dict):
                        return {
                            'manual_tracks': data.get('manual_tracks') if isinstance(data.get('manual_tracks'), list) else [],
                            'cleared_all': bool(data.get('cleared_all', False)),
                            'hidden_paths': data.get('hidden_paths') if isinstance(data.get('hidden_paths'), list) else [],
                        }
        except Exception as e:
            _log.debug(f"Audio library state read skipped: {e}")
        return default

    def get_audio_library_state(self):
        """Return persisted manual/saved audio tracks (with fresh playable URLs) + clear/hidden flags."""
        raw = self._read_audio_library_raw()
        tracks = []
        seen = set()
        for entry in raw.get('manual_tracks') or []:
            fp = entry.get('filepath') if isinstance(entry, dict) else (str(entry) if entry else '')
            uploader = (entry.get('uploader') if isinstance(entry, dict) else None) or 'مضافة يدوياً'
            if not fp:
                continue
            try:
                p_obj = Path(fp).resolve()
                norm = os.path.normcase(str(p_obj))
                if norm in seen or not p_obj.is_file():
                    continue
                seen.add(norm)
                tracks.append(self._build_audio_track(p_obj, uploader))
            except Exception as err:
                _log.debug(f"Skipped missing persisted audio track {fp}: {err}")
        return {
            'tracks': tracks,
            'cleared_all': bool(raw.get('cleared_all', False)),
            'hidden_paths': [str(p) for p in (raw.get('hidden_paths') or []) if p],
            'has_saved_state': os.path.exists(self._audio_library_path()),
        }

    def save_audio_library_state(self, state):
        """Persist manual/pinned audio tracks and clear/hidden state to ~/.sdn_audio_library.json."""
        if not isinstance(state, dict):
            return {'ok': False}
        clean_manual = []
        seen = set()
        for entry in (state.get('manual_tracks') or []):
            fp = entry.get('filepath') if isinstance(entry, dict) else (str(entry) if entry else '')
            uploader = (entry.get('uploader') if isinstance(entry, dict) else None) or 'مضافة يدوياً'
            if not fp:
                continue
            norm = os.path.normcase(os.path.normpath(str(fp)))
            if norm in seen:
                continue
            seen.add(norm)
            clean_manual.append({'filepath': os.path.normpath(str(fp)), 'uploader': str(uploader)})
        clean_hidden = []
        seen_h = set()
        for hp in (state.get('hidden_paths') or [])[-2000:]:
            s = str(hp or '').strip()
            if s and s not in seen_h:
                seen_h.add(s)
                clean_hidden.append(s)
        payload = {
            'manual_tracks': clean_manual[:2000],
            'cleared_all': bool(state.get('cleared_all', False)),
            'hidden_paths': clean_hidden,
        }
        try:
            with self._audio_lib_lock:
                self._atomic_write_json(self._audio_library_path(), payload)
            return {'ok': True, 'count': len(clean_manual)}
        except Exception as e:
            _log.warning(f"Failed to save audio library state: {e}")
            return {'ok': False, 'error': str(e)}

    # ── Multi-Source Synced & Plain Lyrics Engine ─────────────────────────────
    @staticmethod
    def _lyrics_cache_path():
        return os.path.join(os.path.expanduser('~'), '.sdn_lyrics_cache.json')

    @staticmethod
    def _normalize_lyrics_text(text):
        s = str(text or '').lower()
        # Strip Arabic diacritics/tashkeel & tatweel
        s = re.sub(r'[\u064b-\u065f\u0670\u0640]', '', s)
        s = s.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا').replace('ة', 'ه').replace('ى', 'ي')
        s = re.sub(r'[^\w\u0600-\u06ff]+', ' ', s)
        return re.sub(r'\s+', ' ', s).strip()

    @staticmethod
    def _build_lyrics_candidates(raw_title, raw_artist='', custom_query=''):
        cq = str(custom_query or '').strip()
        if cq:
            return [cq]

        s = str(raw_title or '').strip()
        # Strip file extension if accidentally passed
        s = re.sub(r'\.(?:mp3|m4a|aac|flac|ogg|wav|opus|wma)$', '', s, flags=re.IGNORECASE)
        # Strip YouTube bracket IDs, format tags, and leading/trailing playlist numbers
        s = re.sub(r'\s*\[[a-zA-Z0-9_-]{10,12}\]\s*', ' ', s)
        s = re.sub(r'\s*\[(?:MP3|M4A|OPUS|FLAC|WAV|Best|1080p|720p|4K|\d{8}-\d{6}(?:-[a-z0-9-]+)?)\]\s*', ' ', s, flags=re.IGNORECASE)
        s = re.sub(r'^\d{1,3}\s*[-–—._]\s*', '', s)
        s = re.sub(r'\s*[-–—]\s*\d{2,3}\s*$', '', s)
        # Strip noisy release descriptors & years
        noise_pat = (
            r'[\(\[\{]\s*(?:official\s*(?:music\s*)?(?:video|lyrics?\s*video|audio|visualizer|hd|4k)|'
            r'music\s*video|lyrics?\s*video|lyric\s*video|audio|video|hd|hq|4k|live|remix|cover|'
            r'حصريا|حصرياً|فيديو\s*كليب|كليب|بالكلمات|كلمات|أغنية|اغنية|\d{4})\s*[\)\]\}]'
        )
        s = re.sub(noise_pat, ' ', s, flags=re.IGNORECASE)
        s = re.sub(r'\b(?:official\s*(?:music\s*)?(?:video|lyrics?\s*video|audio)|lyrics?\s*video|حصرياً|حصريا|فيديو\s*كليب|بالكلمات)\b', ' ', s, flags=re.IGNORECASE)
        s = re.sub(r'\s{2,}', ' ', s).strip(' -–—|')

        generic_artists = {'', 'sdn audio', 'صوتيات', 'مجلد التنزيلات', 'مضافة يدوياً', 'unknown', 'unknown artist'}
        artist_clean = str(raw_artist or '').strip()
        if artist_clean.lower() in generic_artists:
            artist_clean = ''

        candidates = []
        seen_norm = set()

        def _add(cand):
            c = re.sub(r'\s{2,}', ' ', str(cand or '')).strip(' -–—|')
            c = re.sub(r'\b(?:19\d{2}|20\d{2})\b', '', c).strip(' -–—|')
            c = re.sub(r'\s{2,}', ' ', c).strip()
            if len(c) < 2:
                return
            nk = DownloaderBridgeAPI._normalize_lyrics_text(c)
            if nk and nk not in seen_norm:
                seen_norm.add(nk)
                candidates.append(c)

        pipe_chunks = [p.strip() for p in re.split(r'\s*[|丨｜]\s*', s) if p.strip()]
        # Pattern like: "شيرين | على بالي | ليالي سعودية مصرية | 2024"
        if len(pipe_chunks) >= 2 and not re.search(r'\s[-–—]\s', pipe_chunks[0]) and not re.search(r'\s[-–—]\s', pipe_chunks[1]):
            _add(f"{pipe_chunks[0]} {pipe_chunks[1]}")
            _add(pipe_chunks[1])

        # Bilingual or dash-separated chunks: "تامر عاشور - هيجيلي موجوع | Tamer Ashour - Haygely Mawgow3"
        for chunk in pipe_chunks[:2]:
            dash_parts = [d.strip() for d in re.split(r'\s+[-–—]\s+', chunk) if d.strip()]
            if len(dash_parts) >= 2:
                _add(f"{dash_parts[0]} {dash_parts[1]}")
                _add(dash_parts[1])  # Song title alone handles mixed-script catalog entries (e.g. English artist + Arabic title)
            else:
                _add(chunk)

        if artist_clean and pipe_chunks:
            _add(f"{artist_clean} {pipe_chunks[0]}")
        _add(re.sub(r'\s*[-–—|]\s*', ' ', s))
        return candidates[:5]

    @staticmethod
    def _read_local_lyrics(filepath):
        """Check sidecar .lrc/.txt files and embedded mutagen audio tags."""
        fp = str(filepath or '').strip()
        if not fp or not os.path.isfile(fp):
            return None
        base = os.path.splitext(fp)[0]
        for ext in ('.lrc', '.txt'):
            sidecar = base + ext
            if os.path.isfile(sidecar):
                try:
                    raw = Path(sidecar).read_text(encoding='utf-8', errors='replace').strip()
                    if raw:
                        is_synced = bool(re.search(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]', raw))
                        return {
                            'synced_lyrics': raw if is_synced else '',
                            'plain_lyrics': re.sub(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*', '', raw).strip() if is_synced else raw,
                            'source': 'ملف محلي',
                        }
                except Exception:
                    pass
        try:
            import mutagen
            audio = mutagen.File(fp)
            if audio and getattr(audio, 'tags', None):
                tags = audio.tags
                text = ''
                # MP3 ID3 USLT frames
                for k, v in tags.items():
                    kl = str(k).lower()
                    if kl.startswith('uslt') or kl in ('©lyr', 'lyrics', 'unsyncedlyrics'):
                        val = getattr(v, 'text', v)
                        if isinstance(val, (list, tuple)):
                            val = '\n'.join(str(x) for x in val if x)
                        text = str(val or '').strip()
                        if text:
                            break
                if text:
                    is_synced = bool(re.search(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]', text))
                    return {
                        'synced_lyrics': text if is_synced else '',
                        'plain_lyrics': re.sub(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*', '', text).strip() if is_synced else text,
                        'source': 'وسوم الملف',
                    }
        except Exception:
            pass
        return None

    def _read_lyrics_cache(self):
        path = self._lyrics_cache_path()
        try:
            if os.path.isfile(path):
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
        return {}

    def _write_lyrics_cache_entry(self, key, entry):
        if not key or not isinstance(entry, dict):
            return
        lock = getattr(self, '_lyrics_lock', None)
        if lock is None:
            lock = threading.RLock()
            self._lyrics_lock = lock
        try:
            with lock:
                cache = self._read_lyrics_cache()
                cache[key] = entry
                if len(cache) > 250:
                    # Drop oldest keys while preserving recent entries
                    for old_k in list(cache.keys())[:-250]:
                        cache.pop(old_k, None)
                self._atomic_write_json(self._lyrics_cache_path(), cache)
        except Exception as e:
            _log.debug(f"Lyrics cache save skipped: {e}")

    @staticmethod
    def _score_lrclib_hit(item, candidate_norm, duration_sec=0.0):
        if not isinstance(item, dict):
            return -1
        synced = str(item.get('syncedLyrics') or '').strip()
        plain = str(item.get('plainLyrics') or '').strip()
        if not synced and not plain:
            return -1
        score = 0.0
        if synced:
            score += 22.0
        item_text = DownloaderBridgeAPI._normalize_lyrics_text(
            f"{item.get('artistName') or ''} {item.get('trackName') or ''}"
        )
        cand_tokens = [w for w in candidate_norm.split() if len(w) >= 2]
        item_tokens = set(item_text.split())
        if cand_tokens:
            matches = sum(1 for w in cand_tokens if w in item_tokens or w in item_text)
            score += (matches / len(cand_tokens)) * 45.0
        try:
            item_dur = float(item.get('duration') or 0)
            if duration_sec and duration_sec > 15 and item_dur > 15:
                diff = abs(item_dur - duration_sec)
                if diff <= 8:
                    score += 30.0
                elif diff <= 20:
                    score += 18.0
                elif diff <= 40:
                    score += 6.0
        except Exception:
            pass
        return score

    def fetch_song_lyrics(self, title='', artist='', duration=0, filepath='', custom_query='', force_refresh=False):
        """Fetch synced (LRC) or plain lyrics from local tags, disk cache, LRCLIB, or Lyrics.ovh."""
        title_str = str(title or '').strip()
        artist_str = str(artist or '').strip()
        custom_str = str(custom_query or '').strip()
        try:
            dur_sec = float(duration or 0)
        except Exception:
            dur_sec = 0.0

        # Tier 0: Local sidecar / embedded lyrics (unless user explicitly ran a custom online query)
        if not custom_str and not force_refresh:
            local_hit = self._read_local_lyrics(filepath)
            if local_hit:
                return {
                    'ok': True,
                    'found': True,
                    'synced': bool(local_hit.get('synced_lyrics')),
                    'synced_lyrics': local_hit.get('synced_lyrics', ''),
                    'plain_lyrics': local_hit.get('plain_lyrics', ''),
                    'track_name': title_str,
                    'artist_name': artist_str,
                    'source': local_hit.get('source', 'ملف محلي'),
                    'query_used': title_str,
                }

        cache_key = self._normalize_lyrics_text(custom_str or title_str)
        # Tier 1: Local persistent disk cache (~/.sdn_lyrics_cache.json)
        if cache_key and not force_refresh:
            cached = self._read_lyrics_cache().get(cache_key)
            if isinstance(cached, dict) and (cached.get('synced_lyrics') or cached.get('plain_lyrics')):
                return {
                    'ok': True,
                    'found': True,
                    'synced': bool(cached.get('synced_lyrics')),
                    'synced_lyrics': str(cached.get('synced_lyrics') or ''),
                    'plain_lyrics': str(cached.get('plain_lyrics') or ''),
                    'track_name': str(cached.get('track_name') or title_str),
                    'artist_name': str(cached.get('artist_name') or artist_str),
                    'source': str(cached.get('source') or 'LRCLIB'),
                    'query_used': str(cached.get('query_used') or custom_str or title_str),
                    'cached': True,
                }

        candidates = self._build_lyrics_candidates(title_str, artist_str, custom_str)
        if not candidates:
            return {'ok': True, 'found': False, 'message': 'يرجى تشغيل أغنية أولاً للبحث عن كلماتها.'}

        import urllib.request
        headers = {'User-Agent': f'SDN-Downloader-Ultra/{CURRENT_APP_VERSION}', 'Accept': 'application/json'}

        def _http_get_json(url, timeout=7):
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, 'status', 200) != 200:
                    return None
                return json.loads(resp.read().decode('utf-8', errors='replace'))

        best_item = None
        best_score = -1.0
        best_query = candidates[0]

        # Tier 2: LRCLIB multi-candidate search (free, high Arabic & English synced coverage)
        for cand in candidates:
            try:
                q_url = 'https://lrclib.net/api/search?' + urllib.parse.urlencode({'q': cand})
                items = _http_get_json(q_url, timeout=7)
                if not isinstance(items, list):
                    continue
                cand_norm = self._normalize_lyrics_text(cand)
                for item in items[:15]:
                    sc = self._score_lrclib_hit(item, cand_norm, dur_sec)
                    if sc > best_score:
                        best_score = sc
                        best_item = item
                        best_query = cand
                # Early exit on a strong synced hit to keep latency snappy
                if best_item and best_item.get('syncedLyrics') and best_score >= 58.0:
                    break
            except Exception as e:
                _log.debug(f"LRCLIB search failed for '{cand}': {e}")

        if best_item:
            synced_txt = str(best_item.get('syncedLyrics') or '').strip()
            plain_txt = str(best_item.get('plainLyrics') or '').strip()
            if not plain_txt and synced_txt:
                plain_txt = re.sub(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*', '', synced_txt).strip()
            result_entry = {
                'synced_lyrics': synced_txt,
                'plain_lyrics': plain_txt,
                'track_name': str(best_item.get('trackName') or title_str),
                'artist_name': str(best_item.get('artistName') or artist_str),
                'source': 'LRCLIB',
                'query_used': best_query,
            }
            if cache_key:
                self._write_lyrics_cache_entry(cache_key, result_entry)
            return {
                'ok': True,
                'found': True,
                'synced': bool(synced_txt),
                **result_entry,
            }

        # Tier 3: Lyrics.ovh fallback when Artist - Title structure is present
        ovh_source = custom_str or title_str
        dash_split = [p.strip() for p in re.split(r'\s+[-–—]\s+', ovh_source.split('|')[0]) if p.strip()]
        if len(dash_split) >= 2:
            a_part, t_part = dash_split[0], dash_split[1]
            try:
                ovh_url = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(a_part)}/{urllib.parse.quote(t_part)}"
                payload = _http_get_json(ovh_url, timeout=6)
                lyr = str((payload or {}).get('lyrics') or '').strip()
                if lyr:
                    result_entry = {
                        'synced_lyrics': '',
                        'plain_lyrics': lyr,
                        'track_name': t_part,
                        'artist_name': a_part,
                        'source': 'Lyrics.ovh',
                        'query_used': f"{a_part} - {t_part}",
                    }
                    if cache_key:
                        self._write_lyrics_cache_entry(cache_key, result_entry)
                    return {
                        'ok': True,
                        'found': True,
                        'synced': False,
                        **result_entry,
                    }
            except Exception as e:
                _log.debug(f"Lyrics.ovh fallback failed: {e}")

        return {
            'ok': True,
            'found': False,
            'synced': False,
            'synced_lyrics': '',
            'plain_lyrics': '',
            'query_used': candidates[0],
            'message': 'لم يتم العثور على كلمات مطابقة لهذه الأغنية تلقائياً. يمكنك تعديل الاسم والبحث مجدداً.',
        }

    _SKIP_SCAN_DIR_NAMES = frozenset({
        '.git', '.venv', 'venv', '.gradle', '.idea', '.vscode', '.agents', '.cache',
        'node_modules', '__pycache__', 'site-packages', 'build', 'dist', 'android',
        'appdata', 'windows', 'program files', 'program files (x86)', 'programdata',
        '$recycle.bin', 'system volume information', 'tmp', 'temp', 'logs',
    })

    def scan_music_folder(self, folder_path=None):
        """Fast bounded scan of download folder (skips dev/system trees so Desktop never freezes)."""
        scan_dir = folder_path or self.save_dir
        if not scan_dir or not os.path.isdir(scan_dir):
            return {'tracks': [], 'folder': scan_dir}
        audio_exts = {'.mp3', '.m4a', '.aac', '.flac', '.ogg', '.wav', '.opus', '.wma'}
        root_norm = os.path.abspath(scan_dir)
        root_depth = root_norm.rstrip(os.sep).count(os.sep)
        max_depth = 3
        max_dirs = 250
        max_tracks = 1500
        dirs_visited = 0
        found_items = []  # (mtime, Path, uploader)

        try:
            for dirpath, dirnames, filenames in os.walk(root_norm, topdown=True, followlinks=False):
                dirs_visited += 1
                cur_depth = dirpath.rstrip(os.sep).count(os.sep) - root_depth
                if cur_depth >= max_depth or dirs_visited >= max_dirs:
                    dirnames[:] = []
                else:
                    dirnames[:] = [
                        d for d in dirnames
                        if not d.startswith(('.', '_', '$'))
                        and d.lower() not in self._SKIP_SCAN_DIR_NAMES
                    ]

                uploader = os.path.basename(dirpath) if dirpath != root_norm else 'مجلد التنزيلات'
                for fname in filenames:
                    ext = os.path.splitext(fname)[1].lower()
                    if ext not in audio_exts:
                        continue
                    full_p = os.path.join(dirpath, fname)
                    try:
                        st = os.stat(full_p)
                        found_items.append((st.st_mtime, full_p, uploader, st))
                    except OSError:
                        continue
                    if len(found_items) >= max_tracks:
                        break
                if len(found_items) >= max_tracks or dirs_visited >= max_dirs:
                    break
        except Exception as e:
            _log.warning(f"Music scan error: {e}")

        found_items.sort(key=lambda item: item[0], reverse=True)
        tracks = []
        for _, full_p, uploader, st in found_items:
            try:
                tracks.append(self._build_audio_track(full_p, uploader, eager_prepare=False, pre_stat=st))
            except Exception as file_err:
                _log.debug(f"Music scan skipped {full_p}: {file_err}")

        _log.info(f"Scanned {len(tracks)} audio files in {scan_dir} ({dirs_visited} dirs)")
        return {'tracks': tracks, 'folder': scan_dir}

    def add_music_files(self):
        """Open file dialog to pick audio files to add to the player"""
        if self._window:
            file_types = (
                'Audio Files (*.mp3;*.m4a;*.aac;*.flac;*.ogg;*.wav;*.opus;*.wma)',
                'All files (*.*)'
            )
            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=True,
                file_types=file_types
            )
            if result:
                tracks = []
                for fpath in result:
                    try:
                        path_obj = Path(fpath).resolve()
                        if path_obj.is_file():
                            tracks.append(self._build_audio_track(path_obj, 'مضافة يدوياً'))
                    except Exception as file_err:
                        _log.debug(f"Skipped unreadable picked file {fpath}: {file_err}")
                if tracks:
                    try:
                        cur_state = self._read_audio_library_raw()
                        existing_manual = list(cur_state.get('manual_tracks') or [])
                        existing_hidden = set(str(x) for x in (cur_state.get('hidden_paths') or []))
                        for tr in tracks:
                            fp_str = tr.get('filepath') or ''
                            if fp_str:
                                existing_manual.append({'filepath': fp_str, 'uploader': tr.get('uploader') or 'مضافة يدوياً'})
                                existing_hidden.discard(fp_str.replace('\\', '/').strip().lower())
                        self.save_audio_library_state({
                            'manual_tracks': existing_manual,
                            'cleared_all': bool(cur_state.get('cleared_all', False)),
                            'hidden_paths': list(existing_hidden),
                        })
                    except Exception as save_err:
                        _log.debug(f"Persist picked audio tracks skipped: {save_err}")
                return {'tracks': tracks}
        return {'tracks': []}

    def delete_music_track(self, filepath):
        """Delete an audio file from disk"""
        audio_exts = {'.mp3', '.m4a', '.aac', '.flac', '.ogg', '.wav', '.opus', '.wma'}
        try:
            if filepath and os.path.isfile(filepath) and Path(filepath).suffix.lower() in audio_exts:
                os.remove(filepath)
                _log.info(f"Deleted music file: {filepath}")
                return {'ok': True}
            return {'ok': False, 'error': 'الملف الصوتي غير موجود أو غير مدعوم'}
        except Exception as e:
            _log.warning(f"Delete music error: {e}")
            return {'ok': False, 'error': str(e)}

    _AUDIO_DUP_EXTS = frozenset({'.mp3', '.m4a', '.aac', '.flac', '.ogg', '.wav', '.opus', '.wma'})
    _AUDIO_FORMAT_PRIORITY = {
        'FLAC': 60, 'WAV': 55, 'MP3': 45, 'M4A': 40, 'OPUS': 35, 'OGG': 30, 'AAC': 25, 'WMA': 15
    }

    @staticmethod
    def _extract_audio_source_id(raw_text):
        """Extract canonical YouTube (11-char) or TikTok/IG (15-22 digit) bracketed media ID if present."""
        text = str(raw_text or '')
        m_yt = re.search(r'\[([A-Za-z0-9_-]{11})\]', text)
        if m_yt:
            cand = m_yt.group(1)
            # Exclude quality/date tags that happen to be 11 chars
            if not re.fullmatch(r'\d{8}-\d{2}', cand):
                return f"id:{cand}"
        m_num = re.search(r'\[(\d{15,22})\]', text)
        if m_num:
            return f"id:{m_num.group(1)}"
        return ''

    @staticmethod
    def _normalize_audio_dup_title(raw_title):
        """Normalize a track filename/title for duplicate matching across Arabic & Latin variants."""
        s = str(raw_title or '').strip()
        if not s:
            return ''
        # Strip file extension if accidentally included
        s = re.sub(r'\.(?:mp3|m4a|aac|flac|ogg|wav|opus|wma)$', '', s, flags=re.IGNORECASE)
        # Strip bracketed IDs, quality tags, and AuraMedia timestamp suffixes
        s = re.sub(r'\[[^\]]{1,40}\]', ' ', s)
        # Strip trailing copy counters like (1), (2), - Copy, نسخة
        s = re.sub(r'(?:\s*\(\s*\d{1,3}\s*\)|\s*[-–—]\s*(?:copy|نسخة)(?:\s*\d+)?|\s+copy(?:\s*\d+)?)+$', '', s, flags=re.IGNORECASE)
        # Strip leading playlist numbering (e.g. "01 - ", "12. ")
        s = re.sub(r'^\s*\d{1,3}\s*[-–—.)]\s*', '', s)
        # Strip trailing bitrate/quality descriptors
        s = re.sub(r'\b(?:320k|256k|192k|128k|mp3|hq|hd|official\s+audio|official\s+video|lyrics|audio)\b', ' ', s, flags=re.IGNORECASE)
        # Normalize Arabic diacritics, tatweel, and letter variants
        s = re.sub(r'[\u0610-\u061A\u064B-\u065F\u0670\u0640]', '', s)
        s = s.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا').replace('ة', 'ه').replace('ى', 'ي')
        # Keep only Arabic/Latin letters and digits
        s = re.sub(r'[^\w\u0600-\u06FF]+', ' ', s.lower())
        s = re.sub(r'\s+', ' ', s).strip()
        return s

    @staticmethod
    def _file_sha256(filepath):
        h = hashlib.sha256()
        with open(filepath, 'rb') as fh:
            while True:
                chunk = fh.read(262144)
                if not chunk:
                    break
                h.update(chunk)
        return h.hexdigest()

    def _score_track_keep_priority(self, item):
        """Higher score = better original copy to keep (quality > size > cleaner filename > older)."""
        fmt_score = self._AUDIO_FORMAT_PRIORITY.get(str(item.get('format') or '').upper(), 10)
        size = int(item.get('size') or 0)
        raw_name = os.path.basename(str(item.get('filepath') or item.get('title') or ''))
        # Penalize obvious duplicate suffixes like "(1)", "copy", or timestamped AuraMedia duplicates
        is_copy_name = bool(re.search(r'\(\s*\d{1,3}\s*\)|copy|نسخة|\[\d{8}-\d{6}', raw_name, flags=re.IGNORECASE))
        clean_penalty = 0 if not is_copy_name else -1
        return (fmt_score, size, clean_penalty, -len(raw_name))

    def find_duplicate_music_tracks(self, tracks=None):
        """Detect duplicate audio tracks by exact file hash, source media ID, or normalized title."""
        if tracks is None:
            scanned = self.scan_music_folder()
            raw_list = list(scanned.get('tracks') or [])
        else:
            raw_list = list(tracks or [])

        # Deduplicate exact identical filepath references first so the same file isn't listed twice
        seen_paths = set()
        items = []
        for idx, t in enumerate(raw_list):
            if not isinstance(t, dict):
                continue
            fp = str(t.get('filepath') or '').strip()
            norm_fp = os.path.normcase(os.path.abspath(fp)) if fp else f"mem:{idx}:{t.get('title') or ''}"
            if norm_fp in seen_paths:
                continue
            seen_paths.add(norm_fp)

            size = int(t.get('size') or 0)
            exists = bool(fp and os.path.isfile(fp))
            if exists and size <= 0:
                try:
                    size = os.path.getsize(fp)
                except OSError:
                    size = 0
            title_raw = str(t.get('title') or (Path(fp).stem if fp else 'مقطع صوتي'))
            fmt = str(t.get('format') or (Path(fp).suffix.lstrip('.').upper() if fp else '')).upper()
            items.append({
                'idx': idx,
                'title': title_raw,
                'filepath': fp,
                'uploader': str(t.get('uploader') or ''),
                'format': fmt,
                'size': size,
                'exists': exists,
                'source_id': self._extract_audio_source_id(title_raw) or self._extract_audio_source_id(fp),
                'norm_title': self._normalize_audio_dup_title(title_raw),
            })

        n = len(items)
        if n < 2:
            return {'ok': True, 'groups': [], 'total_groups': 0, 'total_duplicates': 0, 'reclaimable_bytes': 0}

        # Union-Find to cleanly merge overlapping duplicate relationships with strongest reason
        parent = list(range(n))
        reason_rank = {}  # pair/root -> (rank: 3=exact, 2=source_id, 1=title)

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b, rank):
            ra, rb = find(a), find(b)
            if ra == rb:
                reason_rank[ra] = max(reason_rank.get(ra, 0), rank)
                return
            parent[rb] = ra
            reason_rank[ra] = max(reason_rank.get(ra, 0), reason_rank.get(rb, 0), rank)

        # Tier 1: Exact file content match (only hash files that share an identical non-zero byte size)
        by_size = {}
        for i, it in enumerate(items):
            if it['exists'] and it['size'] > 0:
                by_size.setdefault(it['size'], []).append(i)
        for sz, idxs in by_size.items():
            if len(idxs) < 2:
                continue
            by_hash = {}
            for i in idxs:
                try:
                    h = self._file_sha256(items[i]['filepath'])
                    by_hash.setdefault(h, []).append(i)
                except OSError:
                    continue
            for h_idxs in by_hash.values():
                if len(h_idxs) >= 2:
                    first = h_idxs[0]
                    for other in h_idxs[1:]:
                        union(first, other, 3)

        # Tier 2: Same canonical media source ID ([videoId])
        by_src_id = {}
        for i, it in enumerate(items):
            if it['source_id']:
                by_src_id.setdefault(it['source_id'], []).append(i)
        for idxs in by_src_id.values():
            if len(idxs) >= 2:
                first = idxs[0]
                for other in idxs[1:]:
                    union(first, other, 2)

        # Tier 3: Same normalized title (at least 3 chars so short tokens don't false-positive)
        by_title = {}
        for i, it in enumerate(items):
            if len(it['norm_title']) >= 3:
                by_title.setdefault(it['norm_title'], []).append(i)
        for idxs in by_title.values():
            if len(idxs) >= 2:
                first = idxs[0]
                for other in idxs[1:]:
                    union(first, other, 1)

        # Collect multi-item clusters
        clusters = {}
        for i in range(n):
            r = find(i)
            clusters.setdefault(r, []).append(i)

        reason_map = {
            3: ('exact', 'ملف مطابق 100%'),
            2: ('source_id', 'نفس المصدر'),
            1: ('title', 'نفس الاسم'),
        }

        groups = []
        total_duplicates = 0
        reclaimable_bytes = 0
        for root_idx, idxs in clusters.items():
            if len(idxs) < 2:
                continue
            members = [items[i] for i in idxs]
            members.sort(key=self._score_track_keep_priority, reverse=True)
            rank = reason_rank.get(root_idx, 1)
            r_code, r_label = reason_map.get(rank, ('title', 'نفس الاسم'))

            group_items = []
            for pos, m in enumerate(members):
                is_keep = (pos == 0)
                if not is_keep:
                    total_duplicates += 1
                    reclaimable_bytes += int(m['size'] or 0)
                group_items.append({
                    'title': m['title'],
                    'filepath': m['filepath'],
                    'uploader': m['uploader'],
                    'format': m['format'],
                    'size': m['size'],
                    'is_original': is_keep,
                    'selected': not is_keep,
                })

            groups.append({
                'display_title': members[0]['title'],
                'reason': r_code,
                'reason_label': r_label,
                'count': len(group_items),
                'items': group_items,
            })

        # Sort groups: exact matches first, then most copies, then largest size
        rank_order = {'exact': 3, 'source_id': 2, 'title': 1}
        groups.sort(
            key=lambda g: (rank_order.get(g['reason'], 0), g['count'], sum(x['size'] for x in g['items'])),
            reverse=True,
        )
        return {
            'ok': True,
            'groups': groups,
            'total_groups': len(groups),
            'total_duplicates': total_duplicates,
            'reclaimable_bytes': reclaimable_bytes,
        }

    def delete_music_tracks_batch(self, filepaths):
        """Safely delete multiple duplicate audio files from disk in one call."""
        deleted = []
        failed = []
        freed_bytes = 0
        for raw_fp in (filepaths or []):
            fp = str(raw_fp or '').strip()
            if not fp:
                continue
            try:
                p = Path(fp)
                if p.is_file() and p.suffix.lower() in self._AUDIO_DUP_EXTS:
                    sz = p.stat().st_size
                    os.remove(fp)
                    deleted.append(fp)
                    freed_bytes += sz
                    _log.info(f"Batch-deleted duplicate music file: {fp}")
                else:
                    failed.append({'filepath': fp, 'error': 'الملف غير موجود أو غير مدعوم'})
            except Exception as e:
                _log.warning(f"Batch delete music error ({fp}): {e}")
                failed.append({'filepath': fp, 'error': str(e)})
        return {
            'ok': len(deleted) > 0 or len(failed) == 0,
            'deleted': deleted,
            'failed': failed,
            'deleted_count': len(deleted),
            'freed_bytes': freed_bytes,
        }

    def get_audio_tags(self, filepath):
        """Read ID3/MP4/Vorbis metadata and embedded cover art from an audio file."""
        fp = str(filepath or '').strip()
        if not fp or not os.path.isfile(fp) or Path(fp).suffix.lower() not in self._AUDIO_DUP_EXTS:
            return {'ok': False, 'error': 'الملف الصوتي غير موجود أو غير مدعوم'}
        p = Path(fp)
        ext = p.suffix.lower()
        title = p.stem
        artist = ''
        album = ''
        duration = 0.0
        cover_data_url = ''
        try:
            import mutagen
            from mutagen.id3 import ID3
            from mutagen.mp4 import MP4
            from mutagen.flac import FLAC

            audio = None
            try:
                audio = mutagen.File(fp)
                if audio is not None and getattr(audio, 'info', None) is not None:
                    duration = float(getattr(audio.info, 'length', 0.0) or 0.0)
            except Exception:
                audio = None

            if ext == '.mp3':
                try:
                    tags = ID3(fp)
                    if 'TIT2' in tags and tags['TIT2'].text:
                        title = str(tags['TIT2'].text[0])
                    if 'TPE1' in tags and tags['TPE1'].text:
                        artist = str(tags['TPE1'].text[0])
                    if 'TALB' in tags and tags['TALB'].text:
                        album = str(tags['TALB'].text[0])
                    for k in tags.keys():
                        if k.startswith('APIC'):
                            apic = tags[k]
                            mime = getattr(apic, 'mime', 'image/jpeg') or 'image/jpeg'
                            cover_data_url = f"data:{mime};base64,{base64.b64encode(apic.data).decode('ascii')}"
                            break
                except Exception:
                    pass
            elif ext in {'.m4a', '.aac'}:
                mp4 = MP4(fp)
                if mp4.tags:
                    if '\xa9nam' in mp4.tags:
                        title = str(mp4.tags['\xa9nam'][0])
                    if '\xa9ART' in mp4.tags:
                        artist = str(mp4.tags['\xa9ART'][0])
                    if '\xa9alb' in mp4.tags:
                        album = str(mp4.tags['\xa9alb'][0])
                    if 'covr' in mp4.tags and mp4.tags['covr']:
                        raw_cov = bytes(mp4.tags['covr'][0])
                        mime = 'image/png' if raw_cov.startswith(b'\x89PNG') else 'image/jpeg'
                        cover_data_url = f"data:{mime};base64,{base64.b64encode(raw_cov).decode('ascii')}"
            elif ext == '.flac':
                fl = FLAC(fp)
                if 'title' in fl:
                    title = str(fl['title'][0])
                if 'artist' in fl:
                    artist = str(fl['artist'][0])
                if 'album' in fl:
                    album = str(fl['album'][0])
                if fl.pictures:
                    pic = fl.pictures[0]
                    mime = getattr(pic, 'mime', 'image/jpeg') or 'image/jpeg'
                    cover_data_url = f"data:{mime};base64,{base64.b64encode(pic.data).decode('ascii')}"
            elif audio is not None and getattr(audio, 'tags', None):
                tmap = audio.tags
                if 'title' in tmap:
                    title = str(tmap['title'][0])
                if 'artist' in tmap:
                    artist = str(tmap['artist'][0])
                if 'album' in tmap:
                    album = str(tmap['album'][0])
        except Exception as exc:
            _log.debug(f"get_audio_tags fallback for {fp}: {exc}")

        return {
            'ok': True,
            'filepath': fp,
            'title': title,
            'artist': artist,
            'album': album,
            'format': ext.lstrip('.').upper(),
            'size': p.stat().st_size,
            'duration_sec': round(duration, 1),
            'cover_data_url': cover_data_url,
        }

    def choose_cover_image(self):
        """Open file picker to select an album cover image for audio tag editing."""
        if not self._window:
            return {'ok': False, 'error': 'النافذة غير جاهزة'}
        try:
            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=('Image Files (*.jpg;*.jpeg;*.png;*.webp)', 'All files (*.*)'),
            )
            if not result:
                return {'ok': False, 'cancelled': True}
            img_path = str(result[0])
            if not os.path.isfile(img_path):
                return {'ok': False, 'error': 'الصورة غير موجودة'}
            raw = Path(img_path).read_bytes()
            if len(raw) > 8 * 1024 * 1024:
                return {'ok': False, 'error': 'حجم الصورة كبير جداً (الحد الأقصى 8MB)'}
            ext = Path(img_path).suffix.lower()
            mime = 'image/png' if ext == '.png' else ('image/webp' if ext == '.webp' else 'image/jpeg')
            return {
                'ok': True,
                'path': img_path,
                'data_url': f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
            }
        except Exception as exc:
            return {'ok': False, 'error': str(exc)}

    def save_audio_tags(self, filepath, title='', artist='', album='', cover_path=''):
        """Save ID3/MP4/Vorbis title, artist, album, and optional cover image directly into the file."""
        fp = str(filepath or '').strip()
        if not fp or not os.path.isfile(fp) or Path(fp).suffix.lower() not in self._AUDIO_DUP_EXTS:
            return {'ok': False, 'error': 'الملف الصوتي غير موجود أو غير مدعوم'}
        ext = Path(fp).suffix.lower()
        clean_title = str(title or '').strip()
        clean_artist = str(artist or '').strip()
        clean_album = str(album or '').strip()
        cov_path = str(cover_path or '').strip()
        cov_bytes = None
        cov_mime = 'image/jpeg'
        if cov_path and os.path.isfile(cov_path):
            cov_bytes = Path(cov_path).read_bytes()
            if cov_bytes.startswith(b'\x89PNG'):
                cov_mime = 'image/png'
            elif Path(cov_path).suffix.lower() == '.webp':
                cov_mime = 'image/webp'

        try:
            if ext == '.mp3':
                from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TALB, APIC
                try:
                    tags = ID3(fp)
                except ID3NoHeaderError:
                    tags = ID3()
                if clean_title:
                    tags.setall('TIT2', [TIT2(encoding=3, text=clean_title)])
                if clean_artist:
                    tags.setall('TPE1', [TPE1(encoding=3, text=clean_artist)])
                else:
                    tags.delall('TPE1')
                if clean_album:
                    tags.setall('TALB', [TALB(encoding=3, text=clean_album)])
                else:
                    tags.delall('TALB')
                if cov_bytes:
                    tags.delall('APIC')
                    tags.add(APIC(encoding=3, mime=cov_mime, type=3, desc='Cover', data=cov_bytes))
                tags.save(fp, v2_version=3)
            elif ext in {'.m4a', '.aac'}:
                from mutagen.mp4 import MP4, MP4Cover
                mp4 = MP4(fp)
                if mp4.tags is None:
                    mp4.add_tags()
                if clean_title:
                    mp4.tags['\xa9nam'] = [clean_title]
                if clean_artist:
                    mp4.tags['\xa9ART'] = [clean_artist]
                elif '\xa9ART' in mp4.tags:
                    del mp4.tags['\xa9ART']
                if clean_album:
                    mp4.tags['\xa9alb'] = [clean_album]
                elif '\xa9alb' in mp4.tags:
                    del mp4.tags['\xa9alb']
                if cov_bytes:
                    fmt = MP4Cover.FORMAT_PNG if cov_mime == 'image/png' else MP4Cover.FORMAT_JPEG
                    mp4.tags['covr'] = [MP4Cover(cov_bytes, imageformat=fmt)]
                mp4.save()
            elif ext == '.flac':
                from mutagen.flac import FLAC, Picture
                fl = FLAC(fp)
                if clean_title:
                    fl['title'] = clean_title
                if clean_artist:
                    fl['artist'] = clean_artist
                elif 'artist' in fl:
                    del fl['artist']
                if clean_album:
                    fl['album'] = clean_album
                elif 'album' in fl:
                    del fl['album']
                if cov_bytes:
                    fl.clear_pictures()
                    pic = Picture()
                    pic.type = 3
                    pic.mime = cov_mime
                    pic.desc = 'Cover'
                    pic.data = cov_bytes
                    fl.add_picture(pic)
                fl.save()
            else:
                import mutagen
                audio = mutagen.File(fp, easy=True)
                if audio is None:
                    return {'ok': False, 'error': 'صيغة الملف لا تدعم تعديل الوسوم'}
                if clean_title:
                    audio['title'] = clean_title
                if clean_artist:
                    audio['artist'] = clean_artist
                if clean_album:
                    audio['album'] = clean_album
                audio.save()

            cover_data_url = ''
            if cov_bytes:
                cover_data_url = f"data:{cov_mime};base64,{base64.b64encode(cov_bytes).decode('ascii')}"
            _log.info(f"Updated audio tags for: {fp}")
            return {
                'ok': True,
                'filepath': fp,
                'title': clean_title or Path(fp).stem,
                'artist': clean_artist,
                'album': clean_album,
                'cover_data_url': cover_data_url,
            }
        except Exception as exc:
            _log.warning(f"save_audio_tags error ({fp}): {exc}")
            return {'ok': False, 'error': f"تعذر حفظ بيانات الملف: {exc}"}

    def normalize_music_tracks(self, filepaths, target_lufs=-14.0):
        """Normalize audio loudness to broadcast-standard LUFS (-14 LUFS) using FFmpeg loudnorm."""
        paths = [str(p or '').strip() for p in (filepaths or []) if str(p or '').strip()]
        if not paths:
            return {'ok': False, 'error': 'لا توجد ملفات محددة للتوحيد'}

        ffmpeg_bin = ''
        try:
            dl = self._ensure_downloader()
            ffmpeg_bin = getattr(dl, 'ffmpeg_path', '') or ''
        except Exception:
            pass
        if not ffmpeg_bin or (not os.path.isfile(ffmpeg_bin) and not shutil.which(ffmpeg_bin)):
            ffmpeg_bin = shutil.which('ffmpeg') or ''
        if not ffmpeg_bin:
            return {'ok': False, 'error': 'محرك FFmpeg غير متوفر لتوحيد مستوى الصوت'}

        lufs = max(-24.0, min(-8.0, float(target_lufs or -14.0)))
        normalized = []
        failed = []
        creationflags = 0x08000000 if sys.platform == 'win32' else 0

        codec_map = {
            '.mp3': ['-c:a', 'libmp3lame', '-b:a', '320k'],
            '.m4a': ['-c:a', 'aac', '-b:a', '256k'],
            '.aac': ['-c:a', 'aac', '-b:a', '256k'],
            '.flac': ['-c:a', 'flac'],
            '.wav': ['-c:a', 'pcm_s16le'],
            '.ogg': ['-c:a', 'libvorbis', '-q:a', '6'],
            '.opus': ['-c:a', 'libopus', '-b:a', '192k'],
        }

        for fp in paths:
            p = Path(fp)
            ext = p.suffix.lower()
            if not p.is_file() or ext not in codec_map:
                failed.append({'filepath': fp, 'error': 'ملف غير موجود أو صيغة غير مدعومة'})
                continue
            tmp_out = p.with_name(f".{p.stem}.norm_{int(time.time() * 1000)}{ext}")
            try:
                cmd = [
                    ffmpeg_bin, '-y', '-hide_banner', '-loglevel', 'error',
                    '-i', str(p),
                    '-af', f'loudnorm=I={lufs:.1f}:TP=-1.5:LRA=11',
                    '-map', '0:a:0',
                    '-map', '0:v?',
                    '-c:v', 'copy',
                    '-map_metadata', '0',
                    *codec_map[ext],
                    str(tmp_out),
                ]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    timeout=180,
                    creationflags=creationflags,
                )
                if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
                    os.replace(str(tmp_out), str(p))
                    normalized.append(fp)
                else:
                    if tmp_out.exists():
                        try:
                            tmp_out.unlink()
                        except OSError:
                            pass
                    failed.append({'filepath': fp, 'error': (proc.stderr or 'فشل FFmpeg').strip()[:160]})
            except Exception as exc:
                if tmp_out.exists():
                    try:
                        tmp_out.unlink()
                    except OSError:
                        pass
                failed.append({'filepath': fp, 'error': str(exc)})

        _log.info(f"Loudness normalized {len(normalized)}/{len(paths)} track(s) to {lufs} LUFS")
        return {
            'ok': len(normalized) > 0,
            'normalized_count': len(normalized),
            'failed_count': len(failed),
            'normalized': normalized,
            'failed': failed,
            'target_lufs': lufs,
        }

    # ================================================================
    # Download & Media methods with Ultra error handling
    # ================================================================
    def get_clipboard(self):
        return get_clipboard_text()

    def validate_link(self, url, proxy=None):
        try:
            from downloader import validate_link
            result = validate_link(url, proxy=proxy)
            _log.debug(f"Link validation: {result.get('valid')} - {url[:60]}...")
            return result
        except Exception as e:
            from downloader import clean_error_message
            _log.warning(f"Link validation exception: {e}")
            return {'valid': False, 'reason': clean_error_message(e, url=url)}

    def _ensure_downloader(self):
        if not self.downloader:
            from downloader import MediaDownloader
            self.downloader = MediaDownloader(browser_sniffer=self._sniff_media_via_webview)
            _log.info("MediaDownloader initialized")
        return self.downloader

    def _sniff_media_via_webview(self, url, timeout=8.5):
        """Extract live media streams from JS-heavy pages OUT-OF-PROCESS via headless Edge/Chrome.

        Running out-of-process guarantees zero WinForms STA thread contention, zero COM
        cross-thread deadlocks, and zero 'Not Responding' UI freezes even on ad-heavy sites.
        """
        browser_exe = None
        if sys.platform == 'win32':
            cand_paths = [
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            ]
            for cp in cand_paths:
                if os.path.isfile(cp):
                    browser_exe = cp
                    break
        if not browser_exe:
            for bin_name in ('msedge', 'chromium', 'google-chrome', 'chrome'):
                found = shutil.which(bin_name)
                if found:
                    browser_exe = found
                    break
        if not browser_exe:
            return None

        with self._sniffer_lock:
            tmp_profile = tempfile.mkdtemp(prefix='sdn_sniff_')
            try:
                cmd = [
                    browser_exe,
                    '--headless=new',
                    '--disable-gpu',
                    '--no-sandbox',
                    '--mute-audio',
                    '--no-first-run',
                    '--no-default-browser-check',
                    '--disable-extensions',
                    '--disable-background-networking',
                    '--virtual-time-budget=4500',
                    f'--user-data-dir={tmp_profile}',
                    '--dump-dom',
                    str(url),
                ]
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
                )
                try:
                    raw_out, _ = proc.communicate(timeout=max(4.0, float(timeout)))
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                        raw_out, _ = proc.communicate(timeout=2.0)
                    except Exception:
                        raw_out = b''
                html = raw_out.decode('utf-8', errors='replace') if raw_out else ''
                if not html:
                    return None

                ignore_re = re.compile(
                    r'(doubleclick|googlesyndication|googletagmanager|google-analytics|exoclick|'
                    r'juicyads|trafficjunky|popads|recaptcha|favicon|sprite|preview_sprite|1x1|'
                    r'\.(?:css|js|svg|png|jpg|jpeg|gif|webp|woff2?|ico)(?:[?#]|$))',
                    re.IGNORECASE,
                )

                def _score_media(m_url):
                    low = m_url.lower()
                    if '.m3u8' in low:
                        return 0
                    if '.mpd' in low:
                        return 1
                    if re.search(r'(preview|trailer|teaser|sample|_thumb)', low):
                        return 4
                    if re.search(r'(1080|720|hd|high|alt_url)', low):
                        return 2
                    return 3

                seen = set()
                captured = []

                def _record(cand):
                    if not cand:
                        return
                    u = str(cand).replace('\\/', '/').replace('&amp;', '&').strip(' "\'\r\n\t')
                    u = re.sub(r'^function/\d+/', '', u, flags=re.IGNORECASE)
                    if not u.startswith(('http://', 'https://')):
                        return
                    if u in seen or ignore_re.search(u):
                        return
                    seen.add(u)
                    captured.append((_score_media(u), u))

                for m in re.finditer(
                    r'https?://[^\s"\'<>\\]+?(?:\.(?:m3u8|mpd|mp4|webm|mov|m4v|mp3|m4a)(?:[?#&][^\s"\'<>\\]*)?|/get_file/[^\s"\'<>\\]+)',
                    html,
                    re.IGNORECASE,
                ):
                    _record(m.group(0))
                for m in re.finditer(
                    r'<(?:video|source|audio)[^>]+(?:src|data-src)=["\']([^"\']+)["\']',
                    html,
                    re.IGNORECASE,
                ):
                    _record(urllib.parse.urljoin(url, m.group(1)))

                page_title = ''
                t_m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                if not t_m:
                    t_m = re.search(r'<title[^>]*>([^<]+)</title>', html, re.I)
                if t_m:
                    page_title = re.sub(r'\s+', ' ', t_m.group(1)).strip()

                page_thumb = ''
                th_m = re.search(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
                if th_m:
                    page_thumb = th_m.group(1).strip()

                if not captured:
                    # Fallback for JS-rendered photo pages (Instagram/Pinterest/X/galleries): extract real high-res images
                    img_junk_re = re.compile(
                        r'(?:favicon|apple-touch-icon|sprite|spacer|blank|pixel|1x1|tracking|beacon|'
                        r'avatar|emoji|smiley|badge|loader|spinner|placeholder|doubleclick|googlesyndication|'
                        r'googletagmanager|google-analytics|\.(?:ico|svg|css|js)(?:[?#]|$))',
                        re.IGNORECASE,
                    )
                    img_seen = set()
                    img_cands = []

                    def _add_sniff_img(raw_img):
                        if not raw_img:
                            return
                        iu = urllib.parse.urljoin(url, str(raw_img).replace('\\/', '/').replace('&amp;', '&').strip(' "\'\r\n\t'))
                        if not iu.startswith(('http://', 'https://')) or iu in img_seen or img_junk_re.search(iu):
                            return
                        img_seen.add(iu)
                        i_ext_m = re.search(r'\.(jpg|jpeg|png|webp|gif|avif|bmp)(?:[/?#&]|$)', urllib.parse.urlsplit(iu).path.rstrip('/'), re.I)
                        i_ext = i_ext_m.group(1).lower() if i_ext_m else 'jpg'
                        if i_ext == 'jpeg':
                            i_ext = 'jpg'
                        img_cands.append({'url': iu, 'ext': i_ext})

                    if page_thumb:
                        _add_sniff_img(page_thumb)
                    for im_m in re.finditer(r'<img\b([^>]{1,1200})>', html, re.I):
                        attrs = im_m.group(1)
                        wm = re.search(r'\bwidth=["\']?(\d+)', attrs, re.I)
                        hm = re.search(r'\bheight=["\']?(\d+)', attrs, re.I)
                        if (wm and int(wm.group(1)) < 64) or (hm and int(hm.group(1)) < 64):
                            continue
                        sm = re.search(r'\b(?:data-original|data-src|src)=["\']([^"\']+)["\']', attrs, re.I)
                        if sm:
                            _add_sniff_img(sm.group(1))
                        if len(img_cands) >= 10:
                            break
                    if not img_cands:
                        return None
                    top_img = img_cands[0]
                    return {
                        'target_url': top_img['url'],
                        'extra_images': img_cands[1:10],
                        'title': page_title,
                        'thumbnail': top_img['url'],
                        'referer': url,
                        'cookie_header': '',
                        'user_agent': '',
                        'ext': top_img['ext'],
                        'is_audio': False,
                        'is_direct_file': True,
                        'is_image': True,
                    }

                captured.sort(key=lambda item: item[0])
                best_url = captured[0][1]
                backups = [u for _, u in captured[1:5]]

                ext_m = re.search(r'\.([a-z0-9]{2,5})(?:[/?#&]|$)', urllib.parse.urlsplit(best_url).path.rstrip('/'), re.I)
                ext = ext_m.group(1).lower() if ext_m else 'mp4'
                return {
                    'target_url': best_url,
                    'backup_urls': backups,
                    'title': page_title,
                    'thumbnail': page_thumb,
                    'referer': url,
                    'cookie_header': '',
                    'user_agent': '',
                    'ext': ext,
                    'is_audio': ext in {'mp3', 'm4a', 'aac', 'ogg', 'opus', 'flac', 'wav'},
                }
            except Exception as ex:
                _log.debug(f"Out-of-process browser sniffer skipped: {ex}")
                return None
            finally:
                shutil.rmtree(tmp_profile, ignore_errors=True)

    @staticmethod
    def _sanitize_browser_playlist_items(raw_items):
        """Normalize and validate playlist items captured from the live YouTube browser DOM."""
        if not isinstance(raw_items, list):
            return []
        cleaned = []
        seen_urls = set()
        for pos, item in enumerate(raw_items[:200], 1):
            if not isinstance(item, dict):
                continue
            item_url = str(item.get('url') or '').strip()
            item_id = str(item.get('id') or '').strip()
            if not item_url and item_id and re.match(r'^[a-zA-Z0-9_-]{11}$', item_id):
                item_url = f"https://www.youtube.com/watch?v={item_id}"
            if not item_url.startswith(('http://', 'https://')):
                continue
            if item_url in seen_urls:
                continue
            seen_urls.add(item_url)
            title = str(item.get('title') or '').strip()[:240] or f"مقطع {len(cleaned) + 1}"
            duration = str(item.get('duration') or '').strip()[:32]
            thumb = str(item.get('thumbnail') or '').strip()
            if not thumb and item_id:
                thumb = f"https://i.ytimg.com/vi/{item_id}/hqdefault.jpg"
            cleaned.append({
                'index': len(cleaned) + 1,
                'id': item_id,
                'title': title,
                'url': item_url,
                'duration': duration,
                'thumbnail': thumb,
                'selected': True,
            })
        return cleaned

    def _cache_browser_playlist(self, url, items, title=None):
        sanitized = self._sanitize_browser_playlist_items(items)
        if len(sanitized) < 2:
            return sanitized
        cache = getattr(self, '_browser_playlist_cache', None)
        if cache is None:
            cache = {}
            self._browser_playlist_cache = cache
        entry = {
            'items': sanitized,
            'title': _clean_playlist_title(title or 'قائمة تشغيل', max_len=60) if title else '',
            'ts': time.time(),
        }
        norm_key = str(url or '').strip()
        if norm_key:
            cache[norm_key] = entry
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(norm_key).query)
            lid = (qs.get('list') or [''])[0].strip()
            if lid:
                cache[f"list:{lid}"] = entry
        except Exception:
            pass
        return sanitized

    def _lookup_browser_playlist(self, url):
        cache = getattr(self, '_browser_playlist_cache', None) or {}
        if not cache:
            return None
        now = time.time()
        candidates = [str(url or '').strip()]
        try:
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(candidates[0]).query)
            lid = (qs.get('list') or [''])[0].strip()
            if lid:
                candidates.append(f"list:{lid}")
        except Exception:
            pass
        for key in candidates:
            entry = cache.get(key)
            if entry and (now - float(entry.get('ts') or 0)) <= 180.0 and len(entry.get('items') or []) >= 2:
                return entry
        return None

    def fetch_info(self, url, browser_cookies='none', proxy=None):
        try:
            cached_pl = self._lookup_browser_playlist(url)
            if cached_pl:
                from downloader import build_download_options, clean_url
                items = list(cached_pl['items'])
                video_options, audio_options = build_download_options()
                pl_title = cached_pl.get('title') or f"قائمة تشغيل ({len(items)} مقطع)"
                _log.info(f"Serving {len(items)} live browser playlist items immediately for: {pl_title}")
                return {
                    'data': {
                        'is_playlist': True,
                        'title': pl_title,
                        'uploader': 'YouTube',
                        'thumbnail': items[0].get('thumbnail', '') if items else '',
                        'entry_count': len(items),
                        'items': items,
                        'video_options': video_options,
                        'audio_options': audio_options,
                        'cleaned_url': clean_url(url, keep_mix_playlist=True),
                    },
                    'error': None,
                }

            self._ensure_downloader()
            
            clean_proxy = (proxy or '').strip() or None
            info = self.downloader.fetch_info(url, browser_cookies=browser_cookies, proxy=clean_proxy)
            title = info.get('title', 'Unknown') if isinstance(info, dict) else 'Unknown'
            _log.debug(f"Fetched info for: {title[:50]}...")
            return {'data': info, 'error': None}
        except Exception as e:
            from downloader import clean_error_message
            err_msg = clean_error_message(e, url=url)
            _log.error(f"Fetch info failed for {url[:60]}: {err_msg}")
            return {'data': None, 'error': err_msg}

    def start_download(self, url, option, browser_cookies='none', _queue_id=None):
        with self._dl_state_lock:
            if self._download_thread and self._download_thread.is_alive():
                return {'started': False, 'error': 'يوجد تنزيل آخر قيد التنفيذ.'}
            if not isinstance(option, dict):
                return {'started': False, 'error': 'خيار التنزيل غير صالح.'}

        # Format-aware duplicate check for single item & playlist downloads (skip for direct image/file downloads)
        if not option.get('allow_duplicate') and option.get('type') != 'file':
            target_type = option.get('type', 'video')
            if target_type not in ('audio', 'video'):
                target_type = 'audio' if 'mp3' in str(option.get('ext', '')).lower() else 'video'
            title = option.get('media_title') or option.get('title')
            is_playlist = bool(option.get('is_playlist'))
            total_items_count = int(option.get('playlist_count') or len(option.get('playlist_items') or []) or 0) if is_playlist else 1
            dup = self.check_duplicate(url, title, target_type=target_type, is_playlist=is_playlist, total_count=total_items_count)
            if dup and dup.get('is_duplicate'):
                type_name = "صوت (Audio)" if target_type == 'audio' else "فيديو (Video)"
                if dup.get('is_playlist'):
                    return {
                        'started': False,
                        'error': f"⚠️ جميع مقاطع هذه القائمة ({dup.get('count', 0)} مقطع) موجودة مسبقاً بنفس الصيغة ({type_name}) في مجلد التنزيلات!"
                    }
                return {
                    'started': False,
                    'error': f"⚠️ هذا المقطع موجود بالفعل بنفس الصيغة ({type_name}) في مجلد التنزيلات!"
                }

        _log.info(f"Download queued: {url[:80]}... (type: {option.get('type', 'video')})")
        with self._dl_state_lock:
            if self._download_thread and self._download_thread.is_alive():
                return {'started': False, 'error': 'يوجد تنزيل آخر قيد التنفيذ.'}
            if _queue_id is not None:
                self._active_queue_id = _queue_id
            thread = threading.Thread(
                target=self._async_download,
                args=(url, option, browser_cookies),
                daemon=True,
                name=f"DL-{url[:20]}"
            )
            self._download_thread = thread
            thread.start()
        return {'started': True}

    def cancel_download(self):
        self._cancel_requested = True
        self._active_yt_hud = None
        if self.downloader:
            self.downloader.cancel()
        workers_map = getattr(self, '_batch_workers', None) or {}
        with self._dl_state_lock:
            active_workers = list(workers_map.values())
        for _, worker_dl in active_workers:
            try:
                if worker_dl:
                    worker_dl.cancel()
            except Exception:
                pass
        # Also cancel remaining queued items in an active batch so Stop truly stops the batch
        cancelled_queued = False
        if active_workers or getattr(self, '_active_queue_id', None):
            with self._queue_lock:
                for qx in getattr(self, '_queue_items', []):
                    if qx.get('status') == 'queued':
                        qx['status'] = 'cancelled'
                        qx['error'] = 'تم إلغاء التنزيل.'
                        cancelled_queued = True
                if cancelled_queued:
                    self._save_queue_items()
            if cancelled_queued:
                self._notify_queue_updated()
        _log.info("Download cancellation requested")
        if self._window:
            try:
                self._window.evaluate_js("if (window.handleDownloadCancelled) window.handleDownloadCancelled();")
            except Exception:
                pass
        if getattr(self, '_youtube_browser_win', None):
            try:
                self._youtube_browser_win.evaluate_js("if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress('🛑 تم إيقاف التنزيل');")
            except Exception:
                pass
        return {'cancelled': True}

    # ================================================================
    # YTDLnis Queue, Scheduler & Batch .txt Management
    # ================================================================
    @staticmethod
    def _get_queue_file():
        return os.path.join(os.path.expanduser("~"), ".sdn_queue.json")

    def _load_queue_items(self):
        try:
            qfile = self._get_queue_file()
            if os.path.isfile(qfile):
                with open(qfile, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    for item in data:
                        if item.get('status') == 'downloading':
                            item['status'] = 'queued'
                    return data[:5000]
        except Exception:
            pass
        return []

    def _save_queue_items(self):
        try:
            with open(self._get_queue_file(), 'w', encoding='utf-8') as f:
                json.dump(self._queue_items[:5000], f, ensure_ascii=False, indent=2)
        except Exception as e:
            _log.debug(f"Save queue failed: {e}")

    def _notify_queue_updated(self):
        if self._window:
            try:
                self._window.evaluate_js("if (window.renderPcQueueModal) window.renderPcQueueModal();")
            except Exception:
                pass

    def _queue_scheduler_loop(self):
        while not self._scheduler_stop.is_set():
            try:
                self._dispatch_next_queue_item()
            except Exception as ex:
                _log.debug(f"Queue scheduler error: {ex}")
            self._scheduler_stop.wait(timeout=5.0)

    def _emit_batch_progress(self, force=False):
        if not self._window:
            return
        now = time.monotonic()
        with self._dl_state_lock:
            if not force and (now - getattr(self, '_last_batch_ipc', 0.0)) < 0.14:
                return
            self._last_batch_ipc = now
            bprog = dict(getattr(self, '_batch_progress', {}) or {})
        if not bprog:
            return
        with self._queue_lock:
            active_items = [x for x in self._queue_items if x.get('status') == 'downloading']
            queued_items = [x for x in self._queue_items if x.get('status') == 'queued']
            done_items = [x for x in self._queue_items if x.get('status') == 'completed']
        active_n = max(1, len(bprog))
        avg_pct = sum(float(v.get('percent') or 0.0) for v in bprog.values()) / active_n
        titles = [v.get('title') for v in bprog.values() if v.get('title')]
        disp_title = titles[0] if titles else f"دفعة روابط ({active_n} متوازي)"
        payload = {
            'status': 'downloading',
            'percent': max(0.0, min(99.5, avg_pct)),
            'item_percent': max(0.0, min(100.0, avg_pct)),
            'downloaded_str': f"{len(done_items)}/{len(done_items) + len(active_items) + len(queued_items)}",
            'total_str': f"{len(active_items) + len(queued_items)} متبقي",
            'speed_str': f"⚡ متوازي ×{active_n}",
            'eta_str': '',
            'item_title': disp_title,
        }
        try:
            self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
        except Exception:
            pass

    def _run_batch_queue_worker(self, item):
        from downloader import MediaDownloader, clean_error_message
        q_id = item['id']
        url = item['url']
        option = dict(item.get('option') or {})
        browser_cookies = item.get('cookies', 'none')
        worker_dl = MediaDownloader(browser_sniffer=self._sniff_media_via_webview)
        start_t = time.time()

        with self._dl_state_lock:
            workers_map = getattr(self, '_batch_workers', None)
            if workers_map is None:
                self._batch_workers = {}
                workers_map = self._batch_workers
            workers_map[q_id] = (threading.current_thread(), worker_dl)
            bprog = getattr(self, '_batch_progress', None)
            if bprog is None:
                self._batch_progress = {}
                bprog = self._batch_progress
            bprog[q_id] = {'percent': 0.0, 'title': option.get('media_title') or url[:50]}

        def _worker_progress(p_data):
            with self._dl_state_lock:
                bp = getattr(self, '_batch_progress', None)
                if bp is not None and q_id in bp:
                    bp[q_id]['percent'] = float(p_data.get('percent') or 0.0)
                    if p_data.get('item_title'):
                        bp[q_id]['title'] = p_data['item_title']
            self._emit_batch_progress(force=False)

        _log.info(f"Batch worker queued: {url[:80]}... (type: {option.get('type', 'video')})")
        try:
            result = worker_dl.download(
                url,
                option,
                self.save_dir,
                progress_callback=_worker_progress,
                status_callback=None,
                browser_cookies=browser_cookies,
            )
            elapsed = time.time() - start_t
            _log.info(f"Batch item complete: {result.get('count', 0)} file(s) ({elapsed:.1f}s)")
            downloaded_files = result.get('files') or []
            media_title = option.get('media_title') or ''
            quality_label = option.get('label') or option.get('quality_tag') or 'جودة افتراضية'
            media_type = option.get('type') or 'video'
            for file_item in downloaded_files:
                filepath = file_item.get('filepath') or ''
                is_audio_file = bool(file_item.get('is_audio')) or media_type == 'audio' or filepath.lower().endswith(('.mp3', '.m4a', '.wav', '.flac', '.opus'))
                self._record_download_history_item(
                    filepath,
                    title=file_item.get('title') or media_title,
                    quality='صوت MP3' if is_audio_file else quality_label,
                    media_type='audio' if is_audio_file else media_type,
                    url=url,
                    output_ext=option.get('ext') or ('mp3' if is_audio_file else 'mp4'),
                    notify=False,
                )
            self._notify_history_updated(force=True)
            resolved_q_title = (downloaded_files[0].get('title') if downloaded_files else None) or ''
            with self._queue_lock:
                for qx in self._queue_items:
                    if qx.get('id') == q_id:
                        qx['status'] = 'completed'
                        qx['filepath'] = result.get('filepath') or ''
                        if resolved_q_title and not str(resolved_q_title).startswith(('http://', 'https://')):
                            qx['title'] = resolved_q_title
                self._save_queue_items()
            self._notify_queue_updated()
        except Exception as e:
            elapsed = time.time() - start_t
            error_message = clean_error_message(e, url=url)
            _log.error(f"Batch item failed after {elapsed:.1f}s: {error_message}")
            is_cancelled = 'إلغاء' in error_message
            with self._queue_lock:
                for qx in self._queue_items:
                    if qx.get('id') == q_id:
                        qx['status'] = 'cancelled' if is_cancelled else 'failed'
                        qx['error'] = error_message
                self._save_queue_items()
            self._notify_queue_updated()
            if self._window and not is_cancelled:
                try:
                    self._window.evaluate_js(f"toast({json.dumps(error_message)}, 'error');")
                except Exception:
                    pass
        finally:
            remaining_active = 0
            with self._dl_state_lock:
                workers_map = getattr(self, '_batch_workers', None) or {}
                workers_map.pop(q_id, None)
                bprog = getattr(self, '_batch_progress', None) or {}
                bprog.pop(q_id, None)
                remaining_active = len(workers_map)
            if remaining_active == 0:
                with self._queue_lock:
                    has_more = any(x.get('status') == 'queued' for x in self._queue_items)
                    completed_cnt = sum(1 for x in self._queue_items if x.get('status') == 'completed')
                if not has_more and self._window:
                    try:
                        if completed_cnt > 0:
                            payload = {
                                'status': 'complete',
                                'count': completed_cnt,
                                'directory': self.save_dir,
                                'media_type': option.get('type') or 'video',
                            }
                            self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                        else:
                            self._window.evaluate_js("if (window.handleDownloadCancelled) window.handleDownloadCancelled();")
                    except Exception:
                        pass
            threading.Thread(target=self._dispatch_next_queue_item, daemon=True).start()

    def _dispatch_next_queue_item(self):
        with self._dl_state_lock:
            single_busy = bool(self._download_thread and self._download_thread.is_alive())
            workers_map = getattr(self, '_batch_workers', None)
            if workers_map is None:
                self._batch_workers = {}
                workers_map = self._batch_workers
            # Prune finished batch worker threads
            for wid in [k for k, (th, _) in list(workers_map.items()) if not th.is_alive()]:
                workers_map.pop(wid, None)
            active_batch = len(workers_map)
        if single_busy:
            return

        now_ms = int(time.time() * 1000)
        to_launch = []
        use_parallel_batch = False
        with self._queue_lock:
            ready = [
                item for item in self._queue_items
                if item.get('status') == 'queued'
                or (item.get('status') == 'scheduled' and int(item.get('schedule_at_ms') or 0) <= now_ms)
            ]
            if not ready:
                return
            first_turbo = bool((ready[0].get('option') or {}).get('turbo', True))
            use_parallel_batch = first_turbo and (active_batch > 0 or len(ready) >= 2)
            max_slots = 3 if use_parallel_batch else 1
            avail = max(0, max_slots - active_batch)
            if avail <= 0:
                return
            for item in ready[:avail]:
                item['status'] = 'downloading'
                to_launch.append(item)
            if not use_parallel_batch and to_launch:
                with self._dl_state_lock:
                    self._active_queue_id = to_launch[0]['id']
            self._save_queue_items()

        if not to_launch:
            return
        self._notify_queue_updated()

        if use_parallel_batch:
            for item in to_launch:
                t = threading.Thread(
                    target=self._run_batch_queue_worker,
                    args=(item,),
                    daemon=True,
                    name=f"BatchDL-{item['id'][-6:]}",
                )
                with self._dl_state_lock:
                    self._batch_workers[item['id']] = (t, None)
                t.start()
            return

        picked = to_launch[0]
        res = self.start_download(
            picked['url'],
            picked.get('option') or {},
            browser_cookies=picked.get('cookies', 'none'),
            _queue_id=picked['id'],
        )
        if not res.get('started'):
            with self._queue_lock:
                picked['status'] = 'failed'
                picked['error'] = res.get('error') or 'تعذر البدء'
                with self._dl_state_lock:
                    self._active_queue_id = None
                self._save_queue_items()
            self._notify_queue_updated()

    def _make_queue_item(self, clean_u, option, browser_cookies='none', schedule_at_ms=None):
        now_ms = int(time.time() * 1000)
        sched_ms = int(schedule_at_ms or 0)
        seq = next(_QUEUE_SEQ)
        item_id = f"q_{now_ms}_{seq}"
        return {
            'id': item_id,
            'url': clean_u,
            'title': (option or {}).get('media_title') or (option or {}).get('title') or clean_u,
            'option': dict(option or {}),
            'cookies': browser_cookies or 'none',
            'schedule_at_ms': sched_ms,
            'status': 'scheduled' if sched_ms > now_ms + 2000 else 'queued',
            'created_at_ms': now_ms,
            'error': '',
        }

    def enqueue_download(self, url, option, browser_cookies='none', schedule_at_ms=None):
        clean_u = str(url or '').strip()
        if not clean_u:
            return {'ok': False, 'error': 'رابط غير صالح'}
        item = self._make_queue_item(clean_u, option, browser_cookies=browser_cookies, schedule_at_ms=schedule_at_ms)
        with self._queue_lock:
            self._queue_items.insert(0, item)
            self._save_queue_items()
        self._notify_queue_updated()
        if item['status'] == 'queued':
            threading.Thread(target=self._dispatch_next_queue_item, daemon=True).start()
        return {'ok': True, 'item': item}

    def enqueue_batch_downloads(self, urls, option, browser_cookies='none', schedule_at_ms=None):
        new_items = []
        for raw_u in (urls or []):
            u = str(raw_u or '').strip()
            if u.startswith(('http://', 'https://')):
                opt_copy = dict(option or {})
                opt_copy['allow_duplicate'] = True
                new_items.append(self._make_queue_item(u, opt_copy, browser_cookies=browser_cookies, schedule_at_ms=schedule_at_ms))
        if not new_items:
            return {'ok': True, 'added': 0}
        has_immediate = any(it['status'] == 'queued' for it in new_items)
        with self._queue_lock:
            self._queue_items = new_items + self._queue_items
            self._save_queue_items()
        self._notify_queue_updated()
        if has_immediate:
            threading.Thread(target=self._dispatch_next_queue_item, daemon=True).start()
        return {'ok': True, 'added': len(new_items)}

    def get_download_queue(self):
        with self._queue_lock:
            return list(self._queue_items)

    def cancel_queue_item(self, item_id):
        cancel_active = False
        batch_dl_to_cancel = None
        with self._queue_lock:
            before = len(self._queue_items)
            with self._dl_state_lock:
                if item_id and self._active_queue_id == item_id:
                    cancel_active = True
                workers_map = getattr(self, '_batch_workers', None) or {}
                if item_id and item_id in workers_map:
                    batch_dl_to_cancel = workers_map[item_id][1]
            self._queue_items = [x for x in self._queue_items if x.get('id') != item_id]
            self._save_queue_items()
        if batch_dl_to_cancel is not None:
            try:
                batch_dl_to_cancel.cancel()
            except Exception:
                pass
        if cancel_active:
            self.cancel_download()
        self._notify_queue_updated()
        return {'ok': len(self._queue_items) != before}

    def clear_queue_history(self):
        with self._queue_lock:
            self._queue_items = [x for x in self._queue_items if x.get('status') in ('downloading', 'queued', 'scheduled')]
            self._save_queue_items()
        self._notify_queue_updated()
        return {'ok': True}

    def import_batch_file(self):
        if not self._window:
            return {'ok': False, 'urls': []}
        try:
            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=('Text files (*.txt)', 'All files (*.*)'),
            )
            if not result:
                return {'ok': False, 'urls': []}
            fp = result[0]
            with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
            urls = []
            for m in re.findall(r'https?://[^\s<>"\'\]]+', content):
                if m not in urls:
                    urls.append(m)
            return {'ok': True, 'urls': urls, 'filename': os.path.basename(fp)}
        except Exception as e:
            return {'ok': False, 'urls': [], 'error': str(e)}

    # ================================================================
    # Playlist Session Persistence & Automatic Resumption System
    # ================================================================
    @staticmethod
    def _get_playlist_session_file():
        return os.path.join(os.path.expanduser("~"), ".sdn_playlist_session.json")

    def _save_playlist_session(self, session_data):
        session_file = self._get_playlist_session_file()
        try:
            with self._playlist_session_lock:
                self._atomic_write_json(session_file, session_data)
            _log.debug(f"Saved playlist session: {session_data.get('completed_count')}/{session_data.get('total_count')}")
        except Exception as e:
            _log.warning(f"Failed to save playlist session: {e}")

    def _load_playlist_session(self):
        session_file = self._get_playlist_session_file()
        try:
            with self._playlist_session_lock:
                if not os.path.exists(session_file):
                    return None
                with open(session_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        return data
        except Exception as e:
            _log.warning(f"Failed to load playlist session: {e}")
        return None

    def get_unfinished_playlist_session(self):
        """Returns any active/interrupted playlist session so the user can resume remaining videos."""
        session = self._load_playlist_session()
        if session:
            rem = session.get('remaining_indices') or []
            comp = session.get('completed_indices') or session.get('completed_items') or []
            total = session.get('total_count') or session.get('playlist_count') or 0
            comp_cnt = len(comp) if comp else int(session.get('completed_count') or 0)
            if not rem and total > comp_cnt and not session.get('selected_subset'):
                completed_set = {
                    (x.get('index') if isinstance(x, dict) else x)
                    for x in comp
                    if (x.get('index') if isinstance(x, dict) else x) is not None
                }
                rem = [i for i in range(1, total + 1) if i not in completed_set]
                session['remaining_indices'] = rem
            status = session.get('status', 'in_progress')
            if len(rem) > 0 and status in ('in_progress', 'paused', 'interrupted'):
                session['total_count'] = total if total > 0 else (comp_cnt + len(rem))
                session['completed_count'] = comp_cnt
                session['remaining_count'] = len(rem)
                session['playlist_title'] = session.get('playlist_title') or session.get('title') or 'قائمة تشغيل'
                opt = session.get('option') or {}
                session['mode'] = 'audio' if opt.get('type') == 'audio' else ('mixed' if opt.get('mixed_playlist') else 'video')
                return {
                    'has_session': True,
                    'session': session
                }
        return {'has_session': False}

    def discard_unfinished_playlist_session(self):
        """Discards any saved playlist session when user cancels or when completed."""
        session_file = self._get_playlist_session_file()
        try:
            if os.path.exists(session_file):
                os.remove(session_file)
            _log.info("Discarded active playlist session")
            return {'success': True, 'discarded': True}
        except Exception as e:
            _log.warning(f"Error removing playlist session: {e}")
            return {'success': False, 'discarded': False, 'error': str(e)}

    def resume_playlist_download(self):
        """Resumes downloading the remaining items from an interrupted playlist session."""
        session_info = self.get_unfinished_playlist_session()
        if not session_info.get('has_session'):
            return {'success': False, 'resumed': False, 'error': 'لا توجد جلسة قائمة تشغيل محفوظة للاستئناف.'}

        session = session_info['session']
        url = session.get('url')
        option = session.get('option') or {}
        remaining = session.get('remaining_indices') or []

        if not url or not remaining:
            self.discard_unfinished_playlist_session()
            return {'success': False, 'resumed': False, 'error': 'بيانات الجلسة غير مكتملة.'}

        # Configure download option to target ONLY remaining indices
        resume_opt = dict(option)
        resume_opt['is_playlist'] = True
        resume_opt['playlist_items'] = remaining
        resume_opt['playlist_count'] = len(remaining)
        resume_opt['is_resumed_session'] = True
        resume_opt['resumed_from_total'] = session.get('total_count', len(remaining))
        resume_opt['previously_completed'] = session.get('completed_count', 0)

        _log.info(f"Resuming playlist '{session.get('title')}' with {len(remaining)} remaining items: {remaining}")
        res = self.start_download(url, resume_opt, browser_cookies=resume_opt.get('cookies', 'none'))
        started = bool(res.get('started'))
        return {
            'success': started,
            'resumed': started,
            'message': f"تم استئناف التنزيل بنجاح ({len(remaining)} مقطع متبقي)",
            'remaining_count': len(remaining),
            'total_count': session.get('total_count'),
            'completed_count': session.get('completed_count'),
            'title': session.get('title'),
            'error': res.get('error')
        }

    def set_auto_update_enabled(self, enabled=True):
        """Respect the user's auto-update preference from the settings screen."""
        self._auto_update_enabled = bool(enabled)
        _log.info(f"Automatic updates {'enabled' if self._auto_update_enabled else 'disabled'} by user")
        return {'ok': True, 'enabled': self._auto_update_enabled}

    def update_ytdlp_engine(self, force=True):
        """Update the yt-dlp extraction engine (verified PyPI wheel when packaged)."""
        try:
            from downloader import auto_update_ytdlp
            result = auto_update_ytdlp(force=bool(force))
            _log.info(f"Manual yt-dlp engine update: {result}")
            return result
        except Exception as e:
            _log.error(f"Manual yt-dlp engine update failed: {e}")
            return {'updated': False, 'reason': str(e), 'version': 'unknown'}

    def restart_app(self):
        """Relaunch the application so a staged engine update takes effect."""
        try:
            if getattr(sys, 'frozen', False):
                subprocess.Popen([sys.executable], close_fds=True)
            else:
                subprocess.Popen([sys.executable, os.path.abspath(__file__)], close_fds=True)
            _log.info("Restarting application for engine update")
            self._force_quit = True
            self.cleanup_system_tray()
            time.sleep(0.2)
            try:
                if self._window:
                    self._window.destroy()
            except Exception:
                pass
            os._exit(0)
            return {'success': True}
        except Exception as e:
            _log.error(f"Restart failed: {e}")
            return {'success': False, 'error': str(e)}

    # ================================================================
    # YouTube In-App Login & Session Management
    # ================================================================
    @staticmethod
    def _check_cookie_auth(cookies):
        if not cookies:
            return False
        from http.cookies import BaseCookie
        keys = set()
        for c in cookies:
            if isinstance(c, BaseCookie):
                for morsel in c.values():
                    k = getattr(morsel, "key", "")
                    if k:
                        keys.add(k)
            elif isinstance(c, dict):
                k = c.get("name") or c.get("key") or ""
                if k:
                    keys.add(k)
            elif hasattr(c, "key"):
                k = getattr(c, "key", "")
                if k:
                    keys.add(k)
        return "LOGIN_INFO" in keys or ("SID" in keys and "SAPISID" in keys)

    def get_youtube_login_status(self):
        try:
            from downloader import is_youtube_logged_in
            logged_in = is_youtube_logged_in()
            return {'logged_in': logged_in}
        except Exception as e:
            _log.warning(f"Error checking YouTube login status: {e}")
            return {'logged_in': False, 'error': str(e)}

    def logout_youtube(self):
        try:
            from downloader import logout_youtube
            res = logout_youtube()
            _log.info("Logged out from YouTube session")
            return {'success': res}
        except Exception as e:
            _log.error(f"Error logging out from YouTube: {e}")
            return {'success': False, 'error': str(e)}

    def start_youtube_login(self):
        """Open a dedicated window for YouTube login and extract session cookies automatically (Strict Single Instance)."""
        if getattr(self, '_youtube_login_opening', False):
            return {'started': False, 'already_open': True}

        win = getattr(self, '_youtube_login_win', None)
        if win is not None:
            form = getattr(win, 'native', None)
            is_alive = True
            try:
                if form is not None and hasattr(form, 'IsDisposed') and form.IsDisposed:
                    is_alive = False
            except Exception:
                pass
            if is_alive:
                try:
                    win.restore()
                    win.show()
                except Exception:
                    pass
                return {'started': True, 'already_open': True}

        self._youtube_login_opening = True
        threading.Thread(target=self._run_youtube_login_flow, daemon=True).start()
        return {'started': True}

    def _run_youtube_login_flow(self):
        try:
            import webview
            from downloader import save_cookies_to_netscape_file, get_youtube_session_cookie_path

            login_url = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"
            login_win = webview.create_window(
                title='تسجيل الدخول إلى YouTube - AuraMedia',
                url=login_url,
                width=620,
                height=740,
                resizable=True,
                background_color='#0f0f0f'
            )
            self._youtube_login_win = login_win
            try:
                login_win.events.shown += lambda: apply_windows_frame_theme(
                    login_win, is_light=bool(getattr(self, "_light_theme", False))
                )
            except Exception:
                pass

            def on_closed():
                self._youtube_login_win = None
                self._youtube_login_opening = False

            login_win.events.closed += on_closed

            def monitor_cookies():
                cookie_path = get_youtube_session_cookie_path()
                max_checks = 180
                consecutive_errors = 0
                for _ in range(max_checks):
                    time.sleep(1.5)
                    try:
                        if not getattr(self, '_youtube_login_win', None):
                            break
                        cookies = login_win.get_cookies()
                        consecutive_errors = 0
                        if not cookies:
                            continue
                        if self._check_cookie_auth(cookies):
                            if save_cookies_to_netscape_file(cookies, cookie_path):
                                _log.info("YouTube session cookies saved successfully")
                                try:
                                    login_win.destroy()
                                except Exception:
                                    pass
                                self._youtube_login_win = None
                                self._youtube_login_opening = False
                                if self._window:
                                    self._window.evaluate_js("if (window.onYouTubeLoginComplete) window.onYouTubeLoginComplete(true);")
                                return
                    except Exception as ex:
                        err_txt = str(ex).lower()
                        consecutive_errors += 1
                        if ('destroyed' in err_txt or 'closed' in err_txt or 'disposed' in err_txt) or consecutive_errors >= 5:
                            break
                self._youtube_login_win = None
                self._youtube_login_opening = False

            threading.Thread(target=monitor_cookies, daemon=True).start()

        except Exception as e:
            self._youtube_login_win = None
            self._youtube_login_opening = False
            _log.error(f"Failed to start YouTube login flow: {e}")
            if self._window:
                self._window.evaluate_js(f"if (window.onYouTubeLoginComplete) window.onYouTubeLoginComplete(false, {json.dumps(str(e))});")
        finally:
            self._youtube_login_opening = False

    # ================================================================
    # In-App YouTube Smart Browser with AdBlocker & IDM Download Sniffer
    # ================================================================
    def open_youtube_browser(self, start_url=None):
        """Open the integrated Ad-Free YouTube Browser with IDM-style Floating Download Widget (Strict Single Instance)."""
        if getattr(self, '_youtube_browser_opening', False):
            return {'success': True, 'already_open': True}

        win = getattr(self, '_youtube_browser_win', None)
        if win is not None:
            form = getattr(win, 'native', None)
            is_alive = True
            try:
                if form is not None and hasattr(form, 'IsDisposed') and form.IsDisposed:
                    is_alive = False
            except Exception:
                pass

            if is_alive:
                try:
                    if form is not None:
                        try:
                            import importlib
                            winforms = importlib.import_module("System.Windows.Forms")
                            FormWindowState = getattr(winforms, "FormWindowState", None)
                            MethodInvoker = getattr(winforms, "MethodInvoker", None)
                            def _act_yt():
                                form.Visible = True
                                if FormWindowState and form.WindowState == FormWindowState.Minimized:
                                    form.WindowState = FormWindowState.Normal
                                form.Show()
                                form.Activate()
                                form.BringToFront()
                                if start_url:
                                    try:
                                        win.load_url(start_url)
                                    except Exception:
                                        pass
                            if MethodInvoker and getattr(form, "InvokeRequired", False):
                                form.BeginInvoke(MethodInvoker(_act_yt))
                            else:
                                _act_yt()
                        except Exception:
                            pass

                    win.restore()
                    win.show()
                    try:
                        import ctypes
                        user32 = ctypes.windll.user32
                        hwnd = 0
                        if form is not None and hasattr(form, 'Handle'):
                            try:
                                hwnd = int(form.Handle.ToInt64())
                            except Exception:
                                hwnd = 0
                        if not hwnd:
                            hwnd = user32.FindWindowW(None, 'متصفح YouTube الذكي - AuraMedia (بدون إعلانات + تحميل فوري)')
                        if hwnd:
                            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                            user32.ShowWindow(hwnd, 5)  # SW_SHOW
                            user32.SetForegroundWindow(hwnd)
                            user32.BringWindowToTop(hwnd)
                            if hasattr(user32, 'SwitchToThisWindow'):
                                user32.SwitchToThisWindow(hwnd, True)
                    except Exception:
                        pass
                    return {'success': True, 'already_open': True}
                except Exception as ex:
                    _log.debug(f"Focusing existing YouTube browser failed, reopening: {ex}")
                    self._youtube_browser_win = None

        self._youtube_browser_opening = True
        threading.Thread(target=self._run_youtube_browser, args=(start_url,), daemon=True).start()
        return {'success': True}

    def _run_youtube_browser(self, start_url=None):
        try:
            import webview
            target_url = start_url or "https://www.youtube.com"
            bridge = YouTubeBrowserBridge(self)

            browser_win = webview.create_window(
                title='متصفح YouTube الذكي - AuraMedia (بدون إعلانات + تحميل فوري)',
                url=target_url,
                width=1180,
                height=780,
                resizable=True,
                background_color='#0f0f0f',
                js_api=bridge
            )
            browser_win._is_sdn_youtube_browser = True
            self._youtube_browser_win = browser_win
            self._youtube_browser_opening = False
            try:
                browser_win.events.shown += lambda: apply_windows_frame_theme(
                    browser_win, is_light=bool(getattr(self, "_light_theme", False))
                )
            except Exception:
                pass

            is_closed = [False]

            def on_closed():
                is_closed[0] = True
                self._youtube_browser_win = None
                self._youtube_browser_opening = False
                if getattr(self, '_main_hidden_by_user', False) and getattr(self, '_window', None):
                    self.restore_from_tray()

            def on_loaded():
                try:
                    browser_win.evaluate_js(_adblock_script())
                    hud = getattr(self, '_active_yt_hud', None)
                    if hud and self._download_thread and self._download_thread.is_alive():
                        browser_win.evaluate_js(
                            f"if (window.updateSdnBrowserProgress) window.updateSdnBrowserProgress({json.dumps(hud['pct'])}, {json.dumps(hud['idx'])}, {json.dumps(hud['cnt'])}, {json.dumps(hud['spd'])}, {json.dumps(hud['title'])}, {json.dumps(hud['folder'])}, {json.dumps(hud['is_pl'])});"
                        )
                except Exception as ex:
                    _log.debug(f"on_loaded injection note: {ex}")

            try:
                browser_win.events.loaded += on_loaded
                browser_win.events.closed += on_closed
            except Exception as e_ev:
                _log.debug(f"Events hook note: {e_ev}")

            def inject_loop():
                # Keep running as long as the browser window is open
                last_cookie_sync = 0
                while not is_closed[0]:
                    try:
                        browser_win.evaluate_js(
                            "if (!window.__sdn_ublock_installed) { " + _adblock_script() + " } else { if (window.sdnLoopTick) { window.sdnLoopTick(); } else if (window.dismissAdsAndDialogs) { window.dismissAdsAndDialogs(); } }"
                        )
                    except Exception as e:
                        err = str(e).lower()
                        if 'destroyed' in err or 'closed' in err or 'disposed' in err:
                            break

                    now = time.time()
                    if now - last_cookie_sync > 5.0:
                        last_cookie_sync = now
                        try:
                            cookies = browser_win.get_cookies()
                            if self._check_cookie_auth(cookies):
                                from downloader import save_cookies_to_netscape_file, get_youtube_session_cookie_path
                                save_cookies_to_netscape_file(cookies, get_youtube_session_cookie_path())
                                if self._window and not getattr(self, '_yt_browser_auth_synced', False):
                                    self._yt_browser_auth_synced = True
                                    self._window.evaluate_js("if (window.onYouTubeLoginComplete) window.onYouTubeLoginComplete(true);")
                        except Exception:
                            pass

                    time.sleep(1.0)

            threading.Thread(target=inject_loop, daemon=True).start()

        except Exception as e:
            self._youtube_browser_opening = False
            _log.error(f"Failed to open YouTube browser: {e}")

    def _notify_browser_toast(self, msg, toast_type='info', is_dup=False, dup_url=None, quality='best', mode='single', title=None, filepath=None, is_downloading=False):
        if getattr(self, '_youtube_browser_win', None):
            try:
                action_data = None
                if is_dup and dup_url:
                    action_data = {'url': dup_url, 'quality': quality, 'mode': mode, 'title': title or '', 'filepath': filepath or ''}
                elif filepath:
                    action_data = {'filepath': filepath or ''}
                if is_downloading:
                    if not action_data:
                        action_data = {}
                    action_data['is_downloading'] = True
                js_call = f"if (window.showSdnToast) window.showSdnToast({json.dumps(msg)}, {json.dumps(toast_type)}, {json.dumps(action_data)});"
                self._youtube_browser_win.evaluate_js(js_call)
            except Exception as e:
                _log.debug(f"Could not notify browser toast: {e}")

    def quick_download_from_browser(self, url, quality="best", mode="single", force=False, title=None, playlist_items_data=None):
        """Called from the in-app YouTube Browser to download directly in background without switching windows."""
        now = time.time()
        if hasattr(self, '_last_quick_download_time') and (now - self._last_quick_download_time < 0.8):
            _log.info("Debounced rapid duplicate download_url call")
            return {'success': True, 'debounced': True}
        self._last_quick_download_time = now
        self._cancel_requested = False

        _log.info(
            f"Direct browser quick download: {url} (quality: {quality}, mode: {mode}, "
            f"force: {force}, dom_items: {len(playlist_items_data) if isinstance(playlist_items_data, list) else 0})"
        )

        if mode == "playlist_select":
            self.load_url_in_main(url, auto_playlist_select=True, playlist_items_data=playlist_items_data, playlist_title=title)
            return {'success': True, 'mode': 'playlist_select'}

        # Guard against concurrent download conflicts across main & browser flows
        with self._dl_state_lock:
            dl_busy = bool(self._download_thread and self._download_thread.is_alive())
        if dl_busy or (self.downloader and getattr(self.downloader, '_download_lock', None) and self.downloader._download_lock.locked()):
            self._notify_browser_toast("⚠️ هناك عملية تنزيل جارية بالفعل. يرجى الانتظار حتى تكتمل أو النقر على '🛑 إيقاف التنزيل الحالي'.", 'warning', is_downloading=True)
            if getattr(self, '_youtube_browser_win', None):
                try:
                    self._youtube_browser_win.evaluate_js("if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress();")
                except Exception:
                    pass
            return {'success': False, 'busy': True}

        is_audio = (str(quality).lower() == 'mp3' or 'audio' in str(quality).lower())
        target_type = 'audio' if is_audio else 'video'
        is_pl = (mode == 'playlist_all')

        # If downloading a single video/audio, clean the URL so mix/radio playlist params are discarded
        if mode == 'single' or not is_pl:
            from downloader import clean_url
            url = clean_url(url, keep_mix_playlist=False)

        # Duplicate check before downloading (only for single videos; playlists use item_duplicate_filter inside downloader):
        if not force and not is_pl:
            dup_info = self.check_duplicate(url=url, title=title, target_type=target_type, is_playlist=False)
            if dup_info.get('is_duplicate'):
                format_name = 'صوت MP3' if is_audio else 'فيديو'
                msg = f"⚠️ هذا المقطع تم تنزيله مسبقاً بصيغة ({format_name}) وهو موجود بالفعل في جهازك!"
                self._notify_browser_toast(msg, 'warning', is_dup=True, dup_url=url, quality=quality, mode=mode, title=title, filepath=dup_info.get('filepath'))
                if getattr(self, '_youtube_browser_win', None):
                    try:
                        self._youtube_browser_win.evaluate_js("if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress();")
                    except Exception:
                        pass
                return {'success': False, 'duplicate': True, 'msg': msg}

        if is_audio:
            option = {
                'type': 'audio',
                'quality_tag': 'MP3',
                'label': 'صوت MP3 (320kbps)',
                'ext': 'mp3',
                'format_id': 'bestaudio[ext=m4a]/bestaudio/best',
                'media_title': title or 'مقطع صوتي',
                'turbo': True
            }
        else:
            height = None
            if '1080' in str(quality):
                height = 1080
            elif '720' in str(quality):
                height = 720
            elif '480' in str(quality):
                height = 480

            from downloader import _video_selector
            option = {
                'type': 'video',
                'quality_tag': quality if quality != 'best' else 'Best',
                'label': f'فيديو ({quality})',
                'ext': 'mp4',
                'format_id': _video_selector(height),
                'media_title': title or 'مقطع فيديو',
                'turbo': True
            }

        if is_pl or mode == 'playlist_all':
            # Convert standard watch?v=...&list=PL... URLs to canonical /playlist?list=PL... so yt-dlp downloads ALL items reliably
            try:
                _p = urllib.parse.urlsplit(url)
                _qs = urllib.parse.parse_qs(_p.query)
                _list_id = (_qs.get('list') or [''])[0].strip()
                if _list_id:
                    _is_mix = _list_id.upper().startswith(('RD', 'UL', 'PU'))
                    if not _is_mix and 'youtube.com' in (_p.hostname or '').lower():
                        url = f"https://www.youtube.com/playlist?list={urllib.parse.quote(_list_id)}"
                    elif _is_mix and not option.get('playlist_count'):
                        option['playlist_count'] = 50
            except Exception:
                pass

            option['is_playlist'] = True
            option['playlist_mode'] = 'all'
            sanitized_dom_items = self._cache_browser_playlist(url, playlist_items_data, title=title)
            if sanitized_dom_items and len(sanitized_dom_items) >= 2:
                option['playlist_item_details'] = sanitized_dom_items
                option['playlist_count'] = len(sanitized_dom_items)
                _log.info(f"Attached {len(sanitized_dom_items)} exact browser DOM playlist items for direct download")
            clean_display_pl = _clean_playlist_title(title or 'قائمة تشغيل', max_len=48)
            option['playlist_title'] = clean_display_pl
            option['media_title'] = clean_display_pl

            # Pre-create the dedicated folder on disk right away so the user immediately sees it!
            raw_pl = str(title or option.get('media_title') or 'قائمة تشغيل').strip()
            clean_pl = _clean_playlist_title(raw_pl, max_len=42, for_folder=True)
            target_pl_folder = os.path.join(self.save_dir, clean_pl)
            try:
                os.makedirs(target_pl_folder, exist_ok=True)
                option['playlist_dir'] = target_pl_folder
                _log.info(f"Pre-created playlist directory immediately: {target_pl_folder}")
            except Exception as _e_pl_dir:
                _log.debug(f"Pre-create playlist dir note: {_e_pl_dir}")

        if force:
            option['allow_duplicate'] = True

        folder_name = Path(self.save_dir).name or self.save_dir
        q_label = option.get('label') or str(quality)
        if option.get('is_playlist'):
            self._notify_browser_toast(f"🚀 بدأ تنزيل كامل قائمة التشغيل ({q_label})...", 'info')
        else:
            self._notify_browser_toast(f"🚀 بدأ التنزيل المباشر ({q_label})...", 'info')

        # Immediately show active download card on main window and browser
        active_title = title or option.get('media_title') or ('قائمة تشغيل' if is_pl else 'المقطع')
        active_folder = option.get('playlist_dir') if (is_pl or option.get('is_playlist')) else self.save_dir
        init_pl_count = int(option.get('playlist_count') or 0) if (is_pl or option.get('is_playlist')) else 1
        self._active_yt_hud = {
            'pct': 0, 'idx': 1, 'cnt': init_pl_count, 'spd': 'جاري التحضير...',
            'title': active_title, 'folder': active_folder, 'is_pl': bool(is_pl or option.get('is_playlist'))
        }
        if self._window:
            try:
                initial_payload = {
                    'status': 'downloading',
                    'percent': 0.5,
                    'speed_str': 'جاري البدء...',
                    'msg': f"بدء تنزيل: {active_title}",
                    'item_title': active_title,
                    'playlist_index': 1 if (is_pl or option.get('is_playlist')) else None,
                    'playlist_count': init_pl_count if (is_pl or option.get('is_playlist')) else None,
                }
                self._window.evaluate_js(f'updateProgress({json.dumps(initial_payload)})')
            except Exception as ex:
                _log.debug(f"Initial main window progress note: {ex}")

        if getattr(self, '_youtube_browser_win', None):
            try:
                self._youtube_browser_win.evaluate_js(
                    f"if (window.updateSdnBrowserProgress) window.updateSdnBrowserProgress(0, 1, {json.dumps(init_pl_count)}, 'جاري التحضير...', {json.dumps(active_title)}, {json.dumps(active_folder)}, {json.dumps(bool(is_pl or option.get('is_playlist')))});"
                )
            except Exception:
                pass

        start_t = time.time()
        last_item_idx = [0]

        def run_direct_dl():
            try:
                _run_direct_dl_body()
            finally:
                self._active_yt_hud = None
                with self._dl_state_lock:
                    if self._download_thread is threading.current_thread():
                        self._download_thread = None
                threading.Thread(target=self._dispatch_next_queue_item, daemon=True).start()

        def _run_direct_dl_body():
            playlist_session = None
            if is_pl or option.get('is_playlist'):
                p_items = list(option.get('playlist_items') or [])
                total_cnt = int(option.get('playlist_count') or len(p_items) or 0)
                playlist_session = {
                    'url': url,
                    'title': option.get('media_title') or title or 'قائمة تشغيل',
                    'total_count': total_cnt,
                    'completed_count': 0,
                    'completed_indices': [],
                    'remaining_indices': p_items if p_items else [],
                    'selected_subset': bool(p_items),
                    'option': option,
                    'status': 'in_progress',
                    'save_dir': self.save_dir,
                    'timestamp': time.time()
                }
                self._save_playlist_session(playlist_session)

            completed_seen = set()
            completed_items_count = [0]

            def on_playlist_item_complete(p_idx, item_title, file_path):
                key = (p_idx, file_path) if file_path else p_idx
                if key in completed_seen:
                    return
                completed_seen.add(key)

                completed_items_count[0] += 1
                c_num = completed_items_count[0]
                total = playlist_session.get('total_count', 0) if playlist_session else 0
                if total and total > 1:
                    self._notify_browser_toast(f"✅ تم تنزيل {c_num} من {total}", 'success')
                else:
                    self._notify_browser_toast(f"✅ تم تنزيل {c_num}", 'success')

                # Record EVERY finished playlist or single item into history IMMEDIATELY
                # (so even if stopped partway through a 50-item playlist, every downloaded track is in History!)
                if file_path:
                    try:
                        pl_flag = bool(is_pl or option.get('is_playlist'))
                        self._record_download_history_item(
                            file_path,
                            title=item_title or (option.get('media_title') if not pl_flag else ''),
                            quality=option.get('label') or quality,
                            media_type=option.get('type') or 'video',
                            url=url,
                            is_playlist_item=pl_flag,
                            playlist_title=(option.get('playlist_title') or option.get('media_title') or title or 'قائمة تشغيل') if pl_flag else '',
                            playlist_dir=active_folder if pl_flag else '',
                            output_ext=option.get('ext') or ('mp3' if option.get('type') == 'audio' else 'mp4'),
                            notify=True,
                        )
                    except Exception as ex_h:
                        _log.debug(f"Quick DL live history record note: {ex_h}")

                if playlist_session and p_idx is not None:
                    try:
                        idx = int(p_idx)
                        if idx not in playlist_session['completed_indices']:
                            playlist_session['completed_indices'].append(idx)
                        if idx in playlist_session['remaining_indices']:
                            playlist_session['remaining_indices'].remove(idx)
                        playlist_session['completed_count'] = len(playlist_session['completed_indices'])
                        playlist_session['remaining_count'] = len(playlist_session['remaining_indices'])
                        playlist_session['timestamp'] = time.time()
                        self._save_playlist_session(playlist_session)
                    except Exception as ex:
                        _log.debug(f"Quick DL session item update note: {ex}")

            last_progress_info = {'item_title': title or '', 'playlist_index': 1, 'playlist_count': option.get('playlist_count')}
            last_ipc_emit = [0.0]

            def progress_cb(p_data):
                if p_data.get('item_title'):
                    last_progress_info['item_title'] = p_data['item_title']
                if p_data.get('playlist_index'):
                    last_progress_info['playlist_index'] = p_data['playlist_index']
                if p_data.get('playlist_count'):
                    last_progress_info['playlist_count'] = p_data['playlist_count']

                if playlist_session and p_data.get('playlist_count'):
                    p_count = int(p_data['playlist_count'])
                    session_dirty = False
                    if p_count > playlist_session.get('total_count', 0):
                        playlist_session['total_count'] = p_count
                        session_dirty = True
                    if not playlist_session.get('selected_subset'):
                        completed = set(playlist_session.get('completed_indices', []))
                        all_needed = sorted(i for i in range(1, p_count + 1) if i not in completed)
                        if len(all_needed) != playlist_session.get('remaining_count'):
                            playlist_session['remaining_indices'] = all_needed
                            playlist_session['remaining_count'] = len(all_needed)
                            session_dirty = True
                    if session_dirty:
                        self._save_playlist_session(playlist_session)

                now_mono = time.monotonic()
                is_terminal_tick = p_data.get('status') not in ('downloading', None)
                if not is_terminal_tick and (now_mono - last_ipc_emit[0]) < 0.12:
                    return
                last_ipc_emit[0] = now_mono

                if self._window:
                    try:
                        self._window.evaluate_js(f'updateProgress({json.dumps(p_data)})')
                    except Exception as ex:
                        _log.debug(f"Direct DL progress evaluate_js error: {ex}")

                pct = p_data.get('percent', 0)
                p_idx = p_data.get('playlist_index')
                p_cnt = p_data.get('playlist_count')
                spd = p_data.get('speed_str', '')
                it_title = p_data.get('item_title') or (f"مقطع {p_idx}" if p_idx else "")
                self._active_yt_hud = {
                    'pct': pct, 'idx': p_idx or 1, 'cnt': p_cnt or init_pl_count, 'spd': spd,
                    'title': it_title, 'folder': active_folder, 'is_pl': bool(is_pl or option.get('is_playlist'))
                }

                if getattr(self, '_youtube_browser_win', None):
                    try:
                        self._youtube_browser_win.evaluate_js(
                            f"if (window.updateSdnBrowserProgress) window.updateSdnBrowserProgress({json.dumps(pct)}, {json.dumps(p_idx)}, {json.dumps(p_cnt)}, {json.dumps(spd)}, {json.dumps(it_title)}, {json.dumps(active_folder)}, {json.dumps(bool(is_pl or option.get('is_playlist')))});"
                        )
                    except Exception:
                        pass

            def status_cb(msg):
                clean_title = last_progress_info.get('item_title') or title or ''
                if msg and str(msg).startswith("🎵 "):
                    msg_title = re.sub(r"^🎵\s*", "", str(msg))
                    msg_title = re.sub(r"\s*\(\d+/\d+\)$", "", msg_title).strip()
                    if msg_title:
                        clean_title = msg_title
                        last_progress_info['item_title'] = clean_title
                p_idx = last_progress_info.get('playlist_index') or 1
                is_multi = bool(is_pl or option.get('is_playlist'))
                p_cnt = last_progress_info.get('playlist_count') or (init_pl_count if is_multi else 1)

                friendly_msg = msg if msg else (f"🎵 {clean_title}" if clean_title else "جاري التنزيل المباشر...")

                if self._window:
                    try:
                        payload = {
                            'status': 'processing',
                            'msg': friendly_msg,
                            'item_title': clean_title,
                            'playlist_index': p_idx if is_multi else None,
                            'playlist_count': p_cnt if is_multi else None
                        }
                        self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                    except Exception:
                        pass

                is_starting_msg = bool(msg and ('جاري بدء' in str(msg) or 'جاري الاتصال' in str(msg)))
                if getattr(self, '_youtube_browser_win', None) and not is_starting_msg:
                    try:
                        calc_pct = round(((p_idx - 1 + 0.95) / p_cnt) * 100) if (is_multi and p_cnt and p_cnt > 1) else 95
                        speed_txt = f"معالجة ({p_idx}/{p_cnt})" if (is_multi and p_cnt and p_cnt > 1) else "معالجة الصوت/الفيديو..."
                        self._active_yt_hud = {
                            'pct': calc_pct, 'idx': p_idx, 'cnt': p_cnt, 'spd': speed_txt,
                            'title': clean_title, 'folder': active_folder, 'is_pl': is_multi
                        }
                        self._youtube_browser_win.evaluate_js(
                            f"if (window.updateSdnBrowserProgress) window.updateSdnBrowserProgress({calc_pct}, {json.dumps(p_idx)}, {json.dumps(p_cnt)}, {json.dumps(speed_txt)}, {json.dumps(clean_title)}, {json.dumps(active_folder)}, {json.dumps(is_multi)});"
                        )
                    except Exception:
                        pass

            try:
                init_title = title or option.get('media_title') or ''
                status_cb(f"🎵 {init_title}" if init_title else "⚡ جاري بدء التنزيل السريع...")
                if getattr(self, '_youtube_browser_win', None):
                    try:
                        self._youtube_browser_win.evaluate_js(
                            f"if (window.updateSdnBrowserProgress) window.updateSdnBrowserProgress(0, 1, {json.dumps(option.get('playlist_count'))}, '⚡ جاري الاتصال...', {json.dumps(init_title or 'جاري التحضير...')});"
                        )
                    except Exception:
                        pass
                self._ensure_downloader()
                if getattr(self, '_cancel_requested', False):
                    from downloader import DownloadCancelled
                    raise DownloadCancelled("Download cancelled by user")
                browser_cookies = getattr(self, 'last_browser_cookies', 'none') or 'none'

                download_target_dir = option.get('playlist_dir') if (is_pl or option.get('is_playlist')) else self.save_dir
                result = self.downloader.download(
                    url, option, download_target_dir,
                    progress_callback=progress_cb,
                    status_callback=status_cb,
                    browser_cookies=browser_cookies,
                    item_complete_callback=on_playlist_item_complete
                )

                downloaded_files = result.get('files') or []
                media_type = option.get('type') or 'video'
                media_title = option.get('media_title') or (downloaded_files[0].get('title') if downloaded_files else 'وسائط محملة')

                if media_type == 'audio':
                    for file_item in downloaded_files:
                        file_item['is_audio'] = True
                        filepath = file_item.get('filepath') or ''
                        if filepath:
                            prepared = self.prepare_media_playback(filepath)
                            file_item['playable_url'] = (
                                prepared.get('url')
                                if prepared.get('ok')
                                else self._register_media_file(filepath)
                            )
                            file_item['playback_ready'] = bool(prepared.get('ok'))
                            file_item['playback_transcoded'] = bool(prepared.get('transcoded'))
                            file_item['playback_error'] = prepared.get('error', '')

                pl_flag_done = bool(is_pl or option.get('is_playlist') or result.get('is_playlist'))
                pl_dir_done = (result.get('playlist_dir') or active_folder) if pl_flag_done else ''
                pl_title_done = (option.get('playlist_title') or option.get('media_title') or title or Path(pl_dir_done).name or 'قائمة تشغيل') if pl_flag_done else ''
                for file_item in downloaded_files:
                    self._record_download_history_item(
                        file_item.get('filepath') or '',
                        title=file_item.get('title') or ('' if pl_flag_done else media_title),
                        quality=option.get('label') or quality,
                        media_type=media_type,
                        url=url,
                        is_playlist_item=pl_flag_done,
                        playlist_title=pl_title_done,
                        playlist_dir=pl_dir_done,
                        output_ext=option.get('ext') or ('mp3' if media_type == 'audio' else 'mp4'),
                        notify=False,
                    )
                self._notify_history_updated(force=True)

                if is_pl or option.get('is_playlist'):
                    self.discard_unfinished_playlist_session()

                if getattr(self, '_youtube_browser_win', None):
                    try:
                        target_dir = result.get('playlist_dir') or result.get('directory') or self.save_dir
                        item_count = len(downloaded_files)
                        if is_pl or option.get('is_playlist'):
                            done_msg = f"🎉 اكتمل تنزيل جميع المقاطع بنجاح ({item_count} مقطع)!"
                        else:
                            first_name = Path(downloaded_files[0].get('filepath') if downloaded_files else '').stem or media_title
                            done_msg = f"✅ اكتمل تنزيل: {first_name[:35]} بنجاح!"
                        self._youtube_browser_win.evaluate_js(
                            f"if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress({json.dumps(done_msg)}, {json.dumps(target_dir)});"
                        )
                    except Exception:
                        pass

                if len(downloaded_files) > 1 or option.get('is_playlist'):
                    first_fp = downloaded_files[0].get('filepath') if downloaded_files else self.save_dir
                    self._notify_browser_toast(f"✅ تم اكتمال تنزيل كامل القائمة ({len(downloaded_files)} عنصر) بنجاح!", 'success', filepath=first_fp)
                else:
                    first_fp = downloaded_files[0].get('filepath') if downloaded_files else ''
                    first_name = Path(first_fp).name if first_fp else media_title
                    self._notify_browser_toast(f"✅ تم اكتمال تنزيل: {first_name} بنجاح!", 'success', filepath=first_fp)

                if self._window:
                    try:
                        payload = {
                            'status': 'complete',
                            'title': media_title,
                            'quality': option.get('label') or quality,
                            'filepath': result.get('filepath') or (downloaded_files[0]['filepath'] if downloaded_files else ''),
                            'files': downloaded_files,
                            'count': result.get('count', len(downloaded_files)),
                            'directory': result.get('directory') or self.save_dir,
                            'media_type': media_type,
                            'is_playlist': bool(result.get('is_playlist')),
                            'elapsed': round(time.time() - start_t, 1),
                        }
                        self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                    except Exception as ex:
                        _log.debug(f"Complete evaluate_js: {ex}")

            except Exception as e:
                _log.error(f"Direct browser download failed: {e}")
                self._notify_history_updated(force=True)
                err_txt = str(e)
                is_cancelled = ('إلغاء' in err_txt) or ('cancel' in err_txt.lower())
                short_err = f"🛑 تم إلغاء التنزيل" if is_cancelled else f"❌ خطأ أثناء التنزيل: {err_txt[:70]}"
                self._notify_browser_toast(short_err, 'warning' if is_cancelled else 'error')
                if getattr(self, '_youtube_browser_win', None):
                    try:
                        self._youtube_browser_win.evaluate_js(
                            f"if (window.resetSdnBrowserProgress) window.resetSdnBrowserProgress({json.dumps(short_err)});"
                        )
                    except Exception:
                        pass
                if self._window:
                    try:
                        payload = {
                            'status': 'cancelled' if is_cancelled else 'error',
                            'error': short_err,
                        }
                        self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                    except Exception:
                        pass

        with self._dl_state_lock:
            if self._download_thread and self._download_thread.is_alive():
                return {'success': False, 'busy': True}
            direct_thread = threading.Thread(target=run_direct_dl, daemon=True, name="DirectBrowserDL")
            self._download_thread = direct_thread
            direct_thread.start()
        return {'success': True}

    def load_url_in_main(self, url, auto_playlist_select=False, playlist_items_data=None, playlist_title=None):
        """Send URL to main window input bar, restore/unhide, bring to foreground, and fetch info."""
        if playlist_items_data:
            self._cache_browser_playlist(url, playlist_items_data, title=playlist_title)
        if self._window:
            self.restore_from_tray()
            import json
            safe_url = json.dumps(str(url))
            safe_auto = json.dumps(bool(auto_playlist_select))
            def _push():
                for delay in (0.05, 0.25, 0.6):
                    if delay > 0:
                        time.sleep(delay)
                    try:
                        js = f"""
                        (function() {{
                            if (window.onBrowserSendUrl) {{
                                window.onBrowserSendUrl({safe_url}, {safe_auto});
                                return 'SENT';
                            }}
                            window.__pendingBrowserUrl = {safe_url};
                            window.__pendingAutoPlaylist = {safe_auto};
                            return 'QUEUED';
                        }})()
                        """
                        res = self._window.evaluate_js(js)
                        if res == 'SENT':
                            break
                    except Exception as ex:
                        _log.debug(f"Push to main error: {ex}")
            threading.Thread(target=_push, daemon=True).start()
        return {'success': True}

    def _async_download(self, url, option, browser_cookies):
        start_t = time.time()
        is_playlist = bool(option.get('is_playlist') or option.get('mixed_playlist'))
        playlist_session = None

        if is_playlist:
            existing_sess = self._load_playlist_session()
            if option.get('is_resumed_session') and existing_sess and existing_sess.get('url') == url:
                playlist_session = existing_sess
                playlist_session['status'] = 'in_progress'
                playlist_session['timestamp'] = time.time()
                self._save_playlist_session(playlist_session)
            else:
                p_items = list(option.get('playlist_items') or [])
                total_cnt = int(option.get('playlist_count') or len(p_items) or 1)
                if not p_items and total_cnt > 0:
                    p_items = list(range(1, total_cnt + 1))
                playlist_session = {
                    'url': url,
                    'title': option.get('media_title') or 'قائمة تشغيل',
                    'total_count': total_cnt,
                    'completed_count': 0,
                    'completed_indices': [],
                    'remaining_indices': p_items,
                    'selected_subset': bool(option.get('playlist_items')),
                    'option': option,
                    'status': 'in_progress',
                    'save_dir': self.save_dir,
                    'timestamp': time.time()
                }
                self._save_playlist_session(playlist_session)

        completed_seen = set()
        completed_items_count = [0]

        def on_playlist_item_complete(p_idx, item_title, file_path):
            key = (p_idx, file_path) if file_path else p_idx
            if key in completed_seen:
                return
            completed_seen.add(key)

            completed_items_count[0] += 1
            c_num = completed_items_count[0]
            total = playlist_session.get('total_count', 0) if playlist_session else 0

            if is_playlist or (total and total > 1):
                if total and total > 1:
                    item_toast = f"✅ تم تنزيل {c_num} من {total}"
                else:
                    item_toast = f"✅ تم تنزيل {c_num}"

                if self._window:
                    try:
                        self._window.evaluate_js(f"toast({json.dumps(item_toast)}); if (window.incrementDlCounter) window.incrementDlCounter();")
                    except Exception:
                        pass

                self._notify_browser_toast(item_toast, 'success')

            # Record EVERY finished playlist/single item into history immediately
            if file_path:
                try:
                    _pl_dir = option.get('playlist_dir') or os.path.dirname(os.path.normpath(str(file_path)))
                    self._record_download_history_item(
                        file_path,
                        title=item_title or (option.get('media_title') if not is_playlist else ''),
                        quality=option.get('label') or option.get('quality_tag') or '',
                        media_type=option.get('type') or 'video',
                        url=url,
                        is_playlist_item=bool(is_playlist),
                        playlist_title=(option.get('playlist_title') or option.get('media_title') or 'قائمة تشغيل') if is_playlist else '',
                        playlist_dir=_pl_dir if is_playlist else '',
                        output_ext=option.get('ext') or ('mp3' if option.get('type') == 'audio' else 'mp4'),
                        notify=True,
                    )
                except Exception as ex_h:
                    _log.debug(f"Async DL live history record note: {ex_h}")

            if playlist_session and p_idx is not None:
                try:
                    idx = int(p_idx)
                    if idx not in playlist_session['completed_indices']:
                        playlist_session['completed_indices'].append(idx)
                    if idx in playlist_session['remaining_indices']:
                        playlist_session['remaining_indices'].remove(idx)
                    playlist_session['completed_count'] = len(playlist_session['completed_indices'])
                    playlist_session['remaining_count'] = len(playlist_session['remaining_indices'])
                    playlist_session['timestamp'] = time.time()
                    self._save_playlist_session(playlist_session)
                except Exception as ex:
                    _log.debug(f"Session item update exception: {ex}")

        last_progress_info = {'item_title': option.get('media_title') or option.get('title') or '', 'playlist_index': 1, 'playlist_count': option.get('playlist_count')}

        def progress_callback(p_data):
            if p_data.get('item_title'):
                last_progress_info['item_title'] = p_data['item_title']
            if p_data.get('playlist_index'):
                last_progress_info['playlist_index'] = p_data['playlist_index']
            if p_data.get('playlist_count'):
                last_progress_info['playlist_count'] = p_data['playlist_count']

            if playlist_session and p_data.get('playlist_count'):
                p_count = int(p_data['playlist_count'])
                session_dirty = False
                if p_count > playlist_session.get('total_count', 0):
                    playlist_session['total_count'] = p_count
                    session_dirty = True
                if not playlist_session.get('selected_subset'):
                    completed = set(playlist_session.get('completed_indices', []))
                    all_needed = sorted(i for i in range(1, p_count + 1) if i not in completed)
                    if len(all_needed) != playlist_session.get('remaining_count'):
                        playlist_session['remaining_indices'] = all_needed
                        playlist_session['remaining_count'] = len(all_needed)
                        session_dirty = True
                if session_dirty:
                    self._save_playlist_session(playlist_session)
            now_mono = time.monotonic()
            is_terminal_tick = p_data.get('status') not in ('downloading', None)
            if not is_terminal_tick and (now_mono - last_progress_info.get('_last_ipc', 0.0)) < 0.12:
                return
            last_progress_info['_last_ipc'] = now_mono
            if self._window:
                try:
                    self._window.evaluate_js(f'updateProgress({json.dumps(p_data)})')
                except Exception as ex:
                    _log.debug(f"Progress evaluate_js error: {ex}")

        def status_callback(msg):
            clean_title = last_progress_info.get('item_title') or option.get('media_title') or option.get('title') or ''
            p_idx = last_progress_info.get('playlist_index')
            p_cnt = last_progress_info.get('playlist_count')

            friendly_msg = msg
            if clean_title:
                pl_part = f" ({p_idx}/{p_cnt})" if (p_cnt and p_cnt > 1) else ""
                friendly_msg = f"🎵 {clean_title}{pl_part}"
            elif not str(friendly_msg).startswith("🎵"):
                friendly_msg = "⚡ جاري التنزيل المباشر..."

            if self._window:
                try:
                    payload = {
                        'status': 'processing',
                        'msg': friendly_msg,
                        'item_title': clean_title,
                        'playlist_index': p_idx,
                        'playlist_count': p_cnt
                    }
                    self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                except Exception as ex:
                    _log.debug(f"Status evaluate_js error: {ex}")

        try:
            self._ensure_downloader()
            if option.get('mixed_playlist'):
                video_indices = option.get('playlist_video_items') or []
                audio_indices = option.get('playlist_audio_items') or []
                downloaded_files = []
                last_result = {}

                all_item_details = list(option.get('playlist_item_details') or [])
                if video_indices:
                    v_set = set(video_indices)
                    v_opt = dict(option)
                    v_opt['type'] = 'video'
                    v_opt['playlist_items'] = video_indices
                    v_opt['playlist_count'] = len(video_indices)
                    if all_item_details:
                        v_opt['playlist_item_details'] = [d for d in all_item_details if isinstance(d, dict) and d.get('index') in v_set]
                    v_opt['mixed_playlist'] = False
                    status_callback(f"🎬 جاري تنزيل {len(video_indices)} مقطع فيديو محدد من القائمة...")
                    res_v = self.downloader.download(
                        url, v_opt, self.save_dir,
                        progress_callback=progress_callback,
                        status_callback=status_callback,
                        browser_cookies=browser_cookies,
                        item_complete_callback=on_playlist_item_complete
                    )
                    downloaded_files.extend(res_v.get('files') or [])
                    last_result = res_v

                if audio_indices:
                    a_set = set(audio_indices)
                    a_opt = dict(option)
                    a_opt['type'] = 'audio'
                    a_opt['ext'] = 'mp3'
                    a_opt['quality_tag'] = 'MP3'
                    a_opt['format_id'] = 'bestaudio/best'
                    a_opt['label'] = 'صوت MP3'
                    a_opt['playlist_items'] = audio_indices
                    a_opt['playlist_count'] = len(audio_indices)
                    if all_item_details:
                        a_opt['playlist_item_details'] = [d for d in all_item_details if isinstance(d, dict) and d.get('index') in a_set]
                    a_opt['mixed_playlist'] = False
                    status_callback(f"🎵 جاري تنزيل {len(audio_indices)} مقطع صوتي MP3 محدد من القائمة...")
                    res_a = self.downloader.download(
                        url, a_opt, self.save_dir,
                        progress_callback=progress_callback,
                        status_callback=status_callback,
                        browser_cookies=browser_cookies,
                        item_complete_callback=on_playlist_item_complete
                    )
                    a_files = res_a.get('files') or []
                    for f in a_files:
                        f['is_audio'] = True
                    downloaded_files.extend(a_files)
                    last_result = res_a

                result = {
                    'files': downloaded_files,
                    'count': len(downloaded_files),
                    'directory': last_result.get('directory') or self.save_dir,
                    'filepath': downloaded_files[0].get('filepath') if downloaded_files else '',
                    'is_playlist': True,
                    'media_type': 'mixed'
                }
            else:
                result = self.downloader.download(
                    url, option, self.save_dir,
                    progress_callback=progress_callback,
                    status_callback=status_callback,
                    browser_cookies=browser_cookies,
                    item_complete_callback=on_playlist_item_complete
                )
            
            if is_playlist:
                self.discard_unfinished_playlist_session()
            
            elapsed = time.time() - start_t
            _log.info(f"Download complete: {result.get('count', 0)} file(s) ({elapsed:.1f}s)")

            media_title = option.get('media_title') or 'وسائط محمّلة'
            quality_label = option.get('label') or option.get('quality_tag') or 'جودة افتراضية'
            media_type = option.get('type') or 'video'
            downloaded_files = result.get('files') or []

            for file_item in downloaded_files:
                filepath = file_item.get('filepath') or ''
                is_audio_file = bool(file_item.get('is_audio')) or media_type == 'audio' or filepath.lower().endswith(('.mp3', '.m4a', '.wav', '.flac', '.opus'))
                if is_audio_file and filepath:
                    prepared = self.prepare_media_playback(filepath)
                    file_item['playable_url'] = (
                        prepared.get('url')
                        if prepared.get('ok')
                        else self._register_media_file(filepath)
                    )
                    file_item['playback_ready'] = bool(prepared.get('ok'))
                    file_item['playback_transcoded'] = bool(prepared.get('transcoded'))
                    file_item['playback_error'] = prepared.get('error', '')
                    file_item['is_audio'] = True

            pl_flag_async = bool(is_playlist or result.get('is_playlist'))
            pl_dir_async = (result.get('playlist_dir') or result.get('directory') or option.get('playlist_dir') or '') if pl_flag_async else ''
            pl_title_async = (option.get('playlist_title') or option.get('media_title') or (Path(pl_dir_async).name if pl_dir_async else '') or 'قائمة تشغيل') if pl_flag_async else ''
            for file_item in downloaded_files:
                filepath = file_item.get('filepath') or ''
                is_audio_file = bool(file_item.get('is_audio')) or media_type == 'audio' or filepath.lower().endswith(('.mp3', '.m4a', '.wav', '.flac', '.opus'))
                self._record_download_history_item(
                    filepath,
                    title=file_item.get('title') or ('' if pl_flag_async else media_title),
                    quality='صوت MP3' if is_audio_file else quality_label,
                    media_type='audio' if is_audio_file else 'video',
                    url=url,
                    is_playlist_item=pl_flag_async,
                    playlist_title=pl_title_async,
                    playlist_dir=pl_dir_async,
                    output_ext=option.get('ext') or ('mp3' if is_audio_file else 'mp4'),
                    notify=False,
                )
            self._notify_history_updated(force=True)
            
            if self._active_queue_id:
                resolved_q_title = (downloaded_files[0].get('title') if downloaded_files else None) or ''
                with self._queue_lock:
                    for qx in self._queue_items:
                        if qx.get('id') == self._active_queue_id:
                            qx['status'] = 'completed'
                            qx['filepath'] = result.get('filepath') or ''
                            if resolved_q_title and not str(resolved_q_title).startswith(('http://', 'https://')):
                                qx['title'] = resolved_q_title
                    self._save_queue_items()
                self._notify_queue_updated()

            if self._window:
                try:
                    payload = {
                        'status': 'complete',
                        'filepath': result.get('filepath') or '',
                        'files': downloaded_files,
                        'count': result.get('count', len(downloaded_files)),
                        'directory': result.get('directory') or self.save_dir,
                        'media_type': result.get('media_type') or media_type,
                        'is_playlist': bool(result.get('is_playlist')),
                        'elapsed': round(elapsed, 1),
                    }
                    self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                except Exception as ex:
                    _log.warning(f"Complete evaluate_js error: {ex}")
        except Exception as e:
            elapsed = time.time() - start_t
            _log.warning(f"Raw download error ({type(e).__name__}): {e}")
            try:
                from downloader import clean_error_message
                error_message = clean_error_message(e)
            except Exception:
                error_message = str(e)
            _log.error(f"Download failed after {elapsed:.1f}s: {error_message}")
            self._notify_history_updated(force=True)
            if self._active_queue_id:
                with self._queue_lock:
                    for qx in self._queue_items:
                        if qx.get('id') == self._active_queue_id:
                            qx['status'] = 'cancelled' if 'إلغاء' in error_message else 'failed'
                            qx['error'] = error_message
                    self._save_queue_items()
                self._notify_queue_updated()
            if self._window:
                try:
                    payload = {
                        'status': 'cancelled' if 'إلغاء' in error_message else 'error',
                        'error': error_message,
                    }
                    self._window.evaluate_js(f'updateProgress({json.dumps(payload)})')
                except Exception as ex:
                    _log.warning(f"Error evaluate_js error: {ex}")
        finally:
            with self._dl_state_lock:
                self._download_thread = None
                self._active_queue_id = None
            threading.Thread(target=self._dispatch_next_queue_item, daemon=True).start()

    def resize_window(self, width, height):
        if self._window:
            try:
                self._window.resize(int(width), int(height))
            except Exception as e:
                _log.debug(f"Window resize failed: {e}")

    # ================================================================
    # Ultra: App Update & Installer Launch
    # ================================================================
    def check_app_update(self):
        import urllib.request
        import urllib.error
        tag_name = ""
        body = ""
        assets = []
        release_html_url = f"https://github.com/{GITHUB_REPO}/releases/latest"

        # Tier 1: Try GitHub REST API
        try:
            req = urllib.request.Request(
                f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest",
                headers={
                    'User-Agent': f'SDN-Downloader-App/{CURRENT_APP_VERSION}',
                    'Accept': 'application/vnd.github+json',
                }
            )
            with urllib.request.urlopen(req, timeout=6) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                tag_name = str(data.get('tag_name') or '').lstrip('v')
                body = data.get('body', '')
                assets = data.get('assets', [])
                release_html_url = data.get('html_url', release_html_url)
        except Exception as api_err:
            _log.info(f"GitHub REST API update check rate-limited or unavailable ({api_err}); using rate-limit-free fallbacks...")

        # Tier 2: Fallback to HTML redirect on github.com (immune to GitHub API 60 req/hr rate limits)
        if not tag_name:
            try:
                class NoRedirect(urllib.request.HTTPRedirectHandler):
                    def redirect_request(self, req, fp, code, msg, headers, newurl):
                        return None

                opener = urllib.request.build_opener(NoRedirect)
                req_html = urllib.request.Request(
                    f"https://github.com/{GITHUB_REPO}/releases/latest",
                    headers={'User-Agent': f'SDN-Downloader-App/{CURRENT_APP_VERSION}'}
                )
                try:
                    with opener.open(req_html, timeout=6) as resp_html:
                        target_url = resp_html.geturl()
                except urllib.error.HTTPError as he:
                    target_url = he.headers.get('Location') or ''

                if target_url and '/tag/' in target_url:
                    raw_tag = target_url.split('/tag/')[-1].split('/')[0].strip()
                    tag_name = raw_tag.lstrip('v')
                    release_html_url = target_url
            except Exception as html_err:
                _log.debug(f"HTML redirect fallback check failed: {html_err}")

        # Tier 3: Fallback to raw repository version.py (immune to rate limits)
        if not tag_name:
            try:
                raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/version.py"
                req_raw = urllib.request.Request(raw_url, headers={'User-Agent': f'SDN-Downloader-App/{CURRENT_APP_VERSION}'})
                with urllib.request.urlopen(req_raw, timeout=6) as resp_raw:
                    content = resp_raw.read().decode('utf-8')
                    m_v = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', content)
                    if m_v:
                        tag_name = m_v.group(1).lstrip('v')
            except Exception as raw_err:
                _log.debug(f"Raw version fallback check failed: {raw_err}")

        if not tag_name:
            return {'has_update': False, 'current_version': CURRENT_APP_VERSION, 'error': 'offline_or_rate_limited'}

        if _version_key(tag_name) > _version_key(CURRENT_APP_VERSION):
            hotpatch = _release_asset_details(assets, WINDOWS_HOTPATCH_ASSET) if assets else None
            portable = _release_asset_details(assets, WINDOWS_PORTABLE_ASSET) if assets else None
            installer = _release_asset_details(assets, WINDOWS_INSTALLER_ASSET) if assets else None

            hotpatch_url = hotpatch.get('url') if hotpatch else None
            portable_url = (portable.get('url') if portable else None) or f"https://github.com/{GITHUB_REPO}/releases/download/v{tag_name}/{WINDOWS_PORTABLE_ASSET}"
            installer_url = (installer.get('url') if installer else None) or f"https://github.com/{GITHUB_REPO}/releases/download/v{tag_name}/{WINDOWS_INSTALLER_ASSET}"

            if hotpatch and hotpatch_url and hotpatch.get('sha256'):
                preferred_url = hotpatch_url
                preferred_sha256 = hotpatch.get('sha256')
                preferred_size = hotpatch.get('size')
                update_kind = 'hotpatch'
            else:
                preferred_url = portable_url if portable_url else (installer_url or release_html_url)
                preferred_sha256 = portable.get('sha256') if portable else (installer.get('sha256') if installer else None)
                preferred_size = portable.get('size') if portable else (installer.get('size') if installer else None)
                update_kind = 'portable' if portable else 'installer'

            return {
                'has_update': True,
                'latest_version': tag_name,
                'current_version': CURRENT_APP_VERSION,
                'download_url': preferred_url,
                'html_url': release_html_url,
                'sha256': preferred_sha256,
                'size': preferred_size,
                'update_kind': update_kind,
                'hotpatch_url': hotpatch_url,
                'hotpatch_sha256': hotpatch.get('sha256') if hotpatch else None,
                'hotpatch_size': hotpatch.get('size') if hotpatch else None,
                'portable_url': portable_url,
                'portable_sha256': portable.get('sha256') if portable else None,
                'portable_size': portable.get('size') if portable else None,
                'installer_url': installer_url,
                'installer_sha256': installer.get('sha256') if installer else None,
                'installer_size': installer.get('size') if installer else None,
                'notes': body or f'تحديث جديد SDN v{tag_name} يتضمن تحسينات وميزات جديدة.'
            }

        return {'has_update': False, 'current_version': CURRENT_APP_VERSION, 'latest_version': tag_name}

    def _current_application_path(self):
        if getattr(sys, 'frozen', False):
            return Path(sys.executable).resolve()
        return Path(__file__).resolve()

    def _can_replace_current_executable(self):
        """Check whether the packaged app can safely replace itself in place."""
        if not getattr(sys, 'frozen', False):
            return False
        target = self._current_application_path()
        if target.suffix.lower() != '.exe' or not target.is_file():
            return False
        try:
            with tempfile.NamedTemporaryFile(
                mode='wb',
                prefix='.sdn-update-probe-',
                suffix='.tmp',
                dir=str(target.parent),
                delete=True,
            ) as probe:
                probe.write(b'SDN')
                probe.flush()
            return True
        except OSError as exc:
            _log.info(f"Direct in-place update unavailable for {target.parent}: {exc}")
            return False

    def _is_installed_instance(self):
        """Check whether the running app was installed via installer or is a standalone portable binary."""
        if not getattr(sys, 'frozen', False):
            return False
        target = self._current_application_path()
        parent = target.parent
        if (
            (parent / 'Uninstall.exe').is_file()
            or (parent / 'unins000.exe').is_file()
            or (parent / '_internal').is_dir()
            or (parent / 'version.json').is_file()
            or target.name.lower() in ('auramedia.exe', 'sdn_downloader.exe')
        ):
            return True
        return False

    def _can_apply_hotpatch(self):
        """Return True if the fast partial hot-patch directory is writable."""
        return bool(bundle_updater is not None and bundle_updater.can_write_live_update_dir())

    def _select_full_update_package(self, update_info):
        """Select a full Windows EXE package (installer or portable) as fallback."""
        is_installed = self._is_installed_instance()
        if is_installed and update_info.get('installer_url'):
            return {
                'kind': 'installer',
                'url': update_info.get('installer_url'),
                'sha256': update_info.get('installer_sha256'),
                'size': update_info.get('installer_size'),
            }
        if self._can_replace_current_executable() and update_info.get('portable_url'):
            return {
                'kind': 'portable',
                'url': update_info.get('portable_url'),
                'sha256': update_info.get('portable_sha256'),
                'size': update_info.get('portable_size'),
            }
        if update_info.get('installer_url'):
            return {
                'kind': 'installer',
                'url': update_info.get('installer_url'),
                'sha256': update_info.get('installer_sha256'),
                'size': update_info.get('installer_size'),
            }
        return None

    def _select_update_package(self, update_info):
        """Prefer fast ~160 KB SPKG1 hot-patch when available, else silent installer or portable exe."""
        if (
            update_info.get('hotpatch_url')
            and update_info.get('hotpatch_sha256')
            and self._can_apply_hotpatch()
        ):
            return {
                'kind': 'hotpatch',
                'url': update_info.get('hotpatch_url'),
                'sha256': update_info.get('hotpatch_sha256'),
                'size': update_info.get('hotpatch_size'),
            }
        return self._select_full_update_package(update_info)

    def _is_trusted_update_url(self, target_url, package_kind):
        try:
            parsed = urllib.parse.urlsplit(str(target_url))
            final_host = (parsed.hostname or '').lower()
            expected_suffix = '.spkg' if package_kind == 'hotpatch' else '.exe'
            return (
                parsed.scheme == 'https'
                and (
                    final_host in TRUSTED_UPDATE_HOSTS
                    or final_host.endswith('.githubusercontent.com')
                )
                and str(target_url).lower().endswith(expected_suffix)
            )
        except Exception:
            return False

    def apply_app_update(self, download_url=None):
        _log.info(f"apply_app_update requested with url: {download_url}")
        if getattr(self, '_update_download_active', False):
            return {'success': True, 'status': 'already_downloading'}

        update_info = self.latest_update_info
        if not update_info or not update_info.get('has_update'):
            update_info = self.check_app_update()
            if update_info.get('has_update'):
                self.latest_update_info = update_info

        if not update_info or not update_info.get('has_update'):
            return {'success': False, 'error': 'لا يوجد تحديث جديد متاح'}

        package = self._select_update_package(update_info)
        if not package or not package.get('url'):
            return {'success': False, 'error': 'لا توجد حزمة تحديث مناسبة لـ Windows'}

        if not self._is_trusted_update_url(package['url'], package['kind']):
            return {'success': False, 'error': 'تم رفض رابط تحديث غير موثوق'}

        if not package.get('sha256'):
            return {'success': False, 'error': 'تعذر التحقق من بصمة التحديث الآمنة'}

        self._update_download_active = True
        self.pending_update_path = None
        self.pending_update_kind = None
        self.pending_update_sha256 = None
        self.pending_update_size = None

        def _download_and_verify_package(pkg):
            import urllib.request

            pkg_kind = pkg['kind']
            pkg_url = str(pkg['url'])
            pkg_sha256 = str(pkg['sha256'])
            pkg_size = int(pkg.get('size') or 0)

            temp_dir = tempfile.gettempdir()
            if pkg_kind == 'hotpatch':
                update_filename = f"SDN_Update_Hotpatch_{int(time.time())}.spkg"
            else:
                package_label = 'Portable' if pkg_kind == 'portable' else 'Setup'
                update_filename = f"SDN_Update_{package_label}_{int(time.time())}.exe"
            update_path = os.path.join(temp_dir, update_filename)

            try:
                _log.info(f"Downloading {pkg_kind} update from: {pkg_url}")
                req = urllib.request.Request(
                    pkg_url,
                    headers={'User-Agent': f'SDN-Downloader-App/{CURRENT_APP_VERSION}'},
                )
                digest = hashlib.sha256()
                with urllib.request.urlopen(req, timeout=180) as resp, open(update_path, 'wb') as out_f:
                    parsed_final = urllib.parse.urlsplit(resp.geturl())
                    final_host = (parsed_final.hostname or '').lower()
                    if parsed_final.scheme != 'https' or (
                        final_host not in TRUSTED_UPDATE_HOSTS
                        and not final_host.endswith('.githubusercontent.com')
                    ):
                        raise RuntimeError('تم رفض مصدر تحديث غير موثوق.')

                    total_size = int(resp.headers.get('content-length', 0) or 0) or pkg_size
                    downloaded = 0
                    chunk_size = 64 * 1024 if pkg_kind == 'hotpatch' else 512 * 1024
                    while True:
                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break
                        out_f.write(chunk)
                        digest.update(chunk)
                        downloaded += len(chunk)
                        pct = min(int((downloaded / total_size) * 100), 99) if total_size > 0 else 50
                        if self._window:
                            payload = {
                                'status': 'downloading',
                                'pct': pct,
                                'downloaded': downloaded,
                                'total': total_size,
                                'update_kind': pkg_kind,
                            }
                            self._window.evaluate_js(
                                f'if (typeof onUpdateProgress === "function") '
                                f'onUpdateProgress({json.dumps(payload)});'
                            )

                file_size = os.path.getsize(update_path)
                if pkg_kind == 'hotpatch':
                    if file_size < 64:
                        raise RuntimeError('حزمة التحديث السريع أصغر من الحجم المتوقع.')
                    if pkg_size and downloaded != pkg_size:
                        raise RuntimeError('حجم حزمة التحديث لا يطابق الإصدار المنشور.')
                    with open(update_path, 'rb') as update_file:
                        if update_file.read(2) != b'\x1f\x8b':
                            raise RuntimeError('حزمة التحديث السريع تالفة أو غير صالحة.')
                    if digest.hexdigest().lower() != pkg_sha256.lower():
                        raise RuntimeError('فشل التحقق من بصمة حزمة التحديث.')
                    if bundle_updater is None:
                        raise RuntimeError('وحدة التحديث السريع غير متوفرة.')
                    bundle_updater.stage_spkg_bundle(
                        update_path,
                        expected_version=update_info.get('latest_version'),
                        bundled_version=BUNDLED_APP_VERSION,
                    )
                else:
                    if file_size < 1024 * 1024:
                        raise RuntimeError('ملف التحديث أصغر من الحجم المتوقع.')
                    if pkg_size and downloaded != pkg_size:
                        raise RuntimeError('حجم ملف التحديث لا يطابق الإصدار المنشور.')
                    with open(update_path, 'rb') as update_file:
                        if update_file.read(2) != b'MZ':
                            raise RuntimeError('ملف التحديث ليس ملف Windows صالحًا.')
                    if digest.hexdigest().lower() != pkg_sha256.lower():
                        raise RuntimeError('فشل التحقق من بصمة ملف التحديث.')

                return update_path, pkg_kind, pkg_sha256.lower(), downloaded
            except Exception:
                try:
                    if os.path.exists(update_path):
                        os.remove(update_path)
                except Exception:
                    pass
                raise

        def _do_update():
            try:
                try:
                    update_path, final_kind, final_sha, downloaded = _download_and_verify_package(package)
                except Exception as exc:
                    if (
                        package['kind'] == 'hotpatch'
                        and bundle_updater is not None
                        and isinstance(exc, bundle_updater.HotpatchRequiresFullUpdateError)
                    ):
                        _log.info(f"Hot-patch requires full core update ({exc}); falling back to full EXE package")
                        fallback_pkg = self._select_full_update_package(update_info)
                        if (
                            fallback_pkg
                            and fallback_pkg.get('url')
                            and fallback_pkg.get('sha256')
                            and self._is_trusted_update_url(fallback_pkg['url'], fallback_pkg['kind'])
                        ):
                            update_path, final_kind, final_sha, downloaded = _download_and_verify_package(fallback_pkg)
                        else:
                            raise
                    else:
                        raise

                self.pending_update_path = update_path
                self.pending_update_kind = final_kind
                self.pending_update_sha256 = final_sha
                self.pending_update_size = downloaded
                _log.info(f"Verified {final_kind} update ready: {update_path}")
                clean_path = update_path.replace('\\', '/')
                if self._window:
                    payload = {
                        'status': 'complete',
                        'update_path': clean_path,
                        'setup_path': clean_path,
                        'update_kind': final_kind,
                        'bundle_size': downloaded,
                    }
                    self._window.evaluate_js(f'if (typeof onUpdateProgress === "function") onUpdateProgress({json.dumps(payload)});')

            except Exception as e:
                _log.error(f"Update download failed: {e}")
                if self._window:
                    payload = {'status': 'error', 'error': f'فشل التنزيل التلقائي: {str(e)}'}
                    self._window.evaluate_js(f'if (typeof onUpdateProgress === "function") onUpdateProgress({json.dumps(payload)});')
            finally:
                self._update_download_active = False

        threading.Thread(target=_do_update, daemon=True, name="UpdateDownloader").start()
        return {'success': True, 'update_kind': package['kind']}

    def _resolve_pending_update(self, update_path=None):
        pending = getattr(self, 'pending_update_path', None)
        if not pending:
            raise RuntimeError('ملف التحديث غير موجود')

        pending_path = Path(pending).resolve(strict=True)
        requested = str(update_path or '').strip()
        if requested and requested != 'undefined':
            requested_path = Path(requested).resolve(strict=True)
            if os.path.normcase(str(requested_path)) != os.path.normcase(str(pending_path)):
                raise RuntimeError('تم رفض مسار تحديث غير متوقع')

        update_kind = getattr(self, 'pending_update_kind', None)
        min_bytes = 64 if update_kind == 'hotpatch' else (1024 * 1024)
        expected_magic = b'\x1f\x8b' if update_kind == 'hotpatch' else b'MZ'

        if pending_path.stat().st_size < min_bytes:
            raise RuntimeError('ملف التحديث غير مكتمل')
        expected_size = int(getattr(self, 'pending_update_size', 0) or 0)
        if expected_size and pending_path.stat().st_size != expected_size:
            raise RuntimeError('تغيّر حجم ملف التحديث بعد تنزيله')

        digest = hashlib.sha256()
        with pending_path.open('rb') as update_file:
            first_chunk = update_file.read(1024 * 1024)
            if not first_chunk.startswith(expected_magic):
                raise RuntimeError('ملف التحديث غير صالح')
            digest.update(first_chunk)
            while True:
                chunk = update_file.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)

        expected_sha256 = str(getattr(self, 'pending_update_sha256', '') or '').lower()
        if not expected_sha256 or digest.hexdigest().lower() != expected_sha256:
            raise RuntimeError('تغيّرت بصمة ملف التحديث بعد تنزيله')
        return pending_path

    def _launch_portable_updater(self, update_path):
        if not getattr(sys, 'frozen', False):
            raise RuntimeError('التحديث الصامت يعمل من النسخة المبنية فقط')

        target_path = self._current_application_path()
        if not self._can_replace_current_executable():
            raise RuntimeError('مجلد البرنامج لا يسمح بالتحديث المباشر')

        log_dir = Path.home() / '.sdn_logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / 'sdn_update.log'
        backup_path = target_path.with_name(target_path.name + '.old')
        script_path = Path(tempfile.gettempdir()) / f"SDN_SilentUpdater_{os.getpid()}_{int(time.time())}.ps1"
        script_path.write_text(SILENT_PORTABLE_UPDATER_SCRIPT, encoding='utf-8-sig')

        powershell = (
            shutil.which('powershell.exe')
            or os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe')
        )
        if not os.path.isfile(powershell):
            script_path.unlink(missing_ok=True)
            raise RuntimeError('تعذر العثور على أداة التحديث الصامت في Windows')

        command = [
            powershell,
            '-NoLogo',
            '-NoProfile',
            '-NonInteractive',
            '-ExecutionPolicy', 'Bypass',
            '-WindowStyle', 'Hidden',
            '-File', str(script_path),
            '-ParentPid', str(os.getpid()),
            '-UpdatePath', str(update_path),
            '-TargetPath', str(target_path),
            '-BackupPath', str(backup_path),
            '-LogPath', str(log_path),
            '-ScriptPath', str(script_path),
        ]
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
        )
        _log.info(f"Silent portable updater launched for: {target_path}")

    def _launch_silent_installer(self, update_path):
        target_dir = self._current_application_path().parent
        installer_log = Path(tempfile.gettempdir()) / 'SDN_Silent_Installer.log'
        command = [
            str(update_path),
            '/VERYSILENT',
            '/SUPPRESSMSGBOXES',
            '/NORESTART',
            '/SP-',
            '/CLOSEAPPLICATIONS',
            '/RESTARTAPPLICATIONS',
            '/LANG=arabic',
            '/MERGETASKS=!desktopicon',
            f'/DIR={target_dir}',
            f'/LOG={installer_log}',
        ]
        try:
            subprocess.Popen(
                command,
                cwd=str(target_dir),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
            )
            _log.info(f"Silent installer launched for directory: {target_dir}")
        except OSError as exc:
            if sys.platform == 'win32' and getattr(exc, 'winerror', None) == 740:
                params = subprocess.list2cmdline(command[1:])
                ret = ctypes.windll.shell32.ShellExecuteW(
                    None, 'runas', str(update_path), params, str(target_dir), 0
                )
                rc = int(ret or 0)
                if rc <= 32:
                    if rc in (5, 1223):
                        raise RuntimeError(
                            'تم إلغاء طلب صلاحيات المسؤول — اضغط إعادة التشغيل ووافق على نافذة الصلاحيات لإكمال التحديث.'
                        )
                    raise RuntimeError(f'تعذر تشغيل المثبّت بصلاحيات المسؤول (كود {rc})')
                _log.info(f"Silent installer launched with UAC elevation for directory: {target_dir}")
                return
            raise

    def _launch_hotpatch_relaunch(self, update_path):
        global _single_instance_mutex
        if bundle_updater is None:
            raise RuntimeError('وحدة التحديث السريع غير متوفرة')

        manifest = bundle_updater.commit_staged_bundle(
            fallback_spkg_path=update_path,
            bundled_version=BUNDLED_APP_VERSION,
        )
        try:
            Path(update_path).unlink(missing_ok=True)
        except OSError:
            pass

        if sys.platform == 'win32' and _single_instance_mutex:
            try:
                ctypes.windll.kernel32.CloseHandle(_single_instance_mutex)
            except Exception:
                pass
            _single_instance_mutex = None

        if getattr(sys, 'frozen', False):
            cmd = [sys.executable, '--sdn-restarting']
        else:
            cmd = [sys.executable, str(Path(__file__).resolve()), '--sdn-restarting']

        clean_env = os.environ.copy()
        clean_env.pop('_MEIPASS2', None)
        clean_env['PYINSTALLER_RESET_ENVIRONMENT'] = '1'

        creationflags = 0
        if sys.platform == 'win32':
            creationflags = (
                getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)
                | getattr(subprocess, 'DETACHED_PROCESS', 0)
            )

        subprocess.Popen(
            cmd,
            cwd=str(self._current_application_path().parent),
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            creationflags=creationflags,
        )
        _log.info(f"Hot-patch v{manifest.get('version')} committed; relaunching SDN")

    def restart_and_apply_update(self, update_path=None):
        if getattr(self, '_update_restart_started', False):
            return {'success': True, 'status': 'already_started'}

        try:
            verified_path = self._resolve_pending_update(update_path)
            update_kind = getattr(self, 'pending_update_kind', None)
            if update_kind == 'hotpatch':
                self._launch_hotpatch_relaunch(verified_path)
            elif update_kind == 'portable':
                self._launch_portable_updater(verified_path)
            elif update_kind == 'installer':
                self._launch_silent_installer(verified_path)
            else:
                raise RuntimeError('نوع حزمة التحديث غير معروف')

            self._update_restart_started = True
            self._force_quit = True
            self.cleanup_system_tray()
            _log.info(f"Closing SDN to apply {update_kind} update in the background")
            time.sleep(0.25 if update_kind == 'hotpatch' else 0.35)
            try:
                if self._window:
                    self._window.destroy()
            except Exception:
                pass
            os._exit(0)
            return {'success': True}
        except Exception as e:
            self._update_restart_started = False
            _log.error(f"Silent update launch failed: {e}")
            return {'success': False, 'error': str(e)}

    def launch_installer(self, setup_path=None):
        """Compatibility alias for older bundled UI code."""
        return self.restart_and_apply_update(setup_path)

    def get_extension_folder(self):
        """Return a persistent, ready-to-load path for the SDN browser extension."""
        candidates = []
        if ACTIVE_LIVE_UPDATE_DIR is not None:
            candidates.append(str(ACTIVE_LIVE_UPDATE_DIR / 'extension'))
        if getattr(sys, 'frozen', False):
            exe_dir = os.path.dirname(os.path.abspath(sys.executable))
            candidates.append(os.path.join(exe_dir, 'extension'))
            candidates.append(os.path.join(getattr(sys, '_MEIPASS', ''), 'extension'))
        else:
            candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'extension'))

        for cand in candidates:
            if cand and os.path.isfile(os.path.join(cand, 'manifest.json')):
                # If inside ephemeral _MEIPASS, mirror into persistent LocalAppData so Chrome keeps it across restarts!
                meipass = getattr(sys, '_MEIPASS', '')
                if meipass and os.path.normcase(cand).startswith(os.path.normcase(meipass)):
                    persist = os.path.join(
                        os.environ.get('LOCALAPPDATA', os.path.expanduser('~')),
                        'SDN', 'Chrome_Extension'
                    )
                    try:
                        shutil.copytree(cand, persist, dirs_exist_ok=True)
                        return persist
                    except Exception:
                        pass
                return cand
        return ''

    def open_extension_folder(self):
        """Open the SDN browser extension folder in Windows Explorer and return its path."""
        ext_dir = self.get_extension_folder()
        if not ext_dir or not os.path.isdir(ext_dir):
            return {'ok': False, 'error': 'لم يتم العثور على مجلد الإضافة'}
        try:
            self.open_folder(ext_dir)
            return {'ok': True, 'path': ext_dir}
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def open_chrome_extension_setup(self):
        """Launch Google Chrome / Edge automatically to install the SDN browser extension."""
        try:
            import version as _ver_mod
            chrome_store_id = str(getattr(_ver_mod, "CHROME_WEB_STORE_ID", "") or "").strip()
            edge_store_id = str(getattr(_ver_mod, "EDGE_ADDONS_ID", "") or "").strip()
        except Exception:
            chrome_store_id = ""
            edge_store_id = ""

        ext_dir = self.get_extension_folder()
        b_name, b_exe, b_ext_url = _find_installed_chromium_browser()

        # Verify local bridge server (127.0.0.1:4567) is reachable; fallback cleanly to local install.html
        setup_url = "http://127.0.0.1:4567/install-extension"
        bridge_ready = False
        try:
            with socket.create_connection(("127.0.0.1", 4567), timeout=0.35):
                bridge_ready = True
        except OSError:
            bridge_ready = False
        if not bridge_ready and ext_dir:
            fallback_html = os.path.join(ext_dir, "install.html")
            if os.path.isfile(fallback_html):
                setup_url = "file:///" + fallback_html.replace("\\", "/")

        if chrome_store_id and (b_name in ("Google Chrome", "Brave", "Opera") or not edge_store_id):
            urls = [f"https://chromewebstore.google.com/detail/{chrome_store_id}"]
        elif edge_store_id and b_name == "Microsoft Edge":
            urls = [f"https://microsoftedge.microsoft.com/addons/detail/{edge_store_id}"]
        else:
            urls = [b_ext_url or "chrome://extensions", setup_url]

        try:
            if b_exe and os.path.isfile(b_exe):
                subprocess.Popen(
                    [b_exe, *urls],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=False,
                )
                _log.info(f"Opened {b_name} for SDN extension setup: {urls}")
                threading.Timer(0.35, _bring_browser_window_to_front, args=(b_name,)).start()
                return {"ok": True, "browser": b_name, "ext_dir": ext_dir, "urls": urls}

            import webbrowser
            opened = webbrowser.open(urls[-1])
            if not opened and os.name == "nt":
                os.startfile(urls[-1])
            _log.info(f"Opened default browser for SDN extension setup: {urls[-1]}")
            return {"ok": True, "browser": "المتصفح الافتراضي", "ext_dir": ext_dir, "urls": urls}
        except Exception as e:
            _log.error(f"open_chrome_extension_setup failed: {e}")
            return {"ok": False, "error": str(e), "ext_dir": ext_dir}

    # ================================================================
    # MEDIA MAGIC STUDIO: Instant Video->MP3, Viral GIF, 30s Ringtone
    # ================================================================
    def convert_local_media(self, filepath, mode='mp3', start_sec=0, duration_sec=None):
        """Transform a downloaded media file into MP3, animated GIF, or 30s Ringtone via FFmpeg."""
        try:
            source = Path(str(filepath or '')).resolve(strict=True)
            if not source.is_file():
                return {'ok': False, 'error': 'الملف غير موجود على الجهاز'}

            mode = str(mode or 'mp3').strip().lower()
            if mode not in ('mp3', 'gif', 'ringtone'):
                return {'ok': False, 'error': 'نوع التحويل غير مدعوم'}

            try:
                start_val = max(0.0, float(start_sec or 0))
            except (TypeError, ValueError):
                start_val = 0.0

            from downloader import get_ffmpeg_path
            ffmpeg_path = get_ffmpeg_path()

            suffix_map = {
                'mp3': ('_audio', '.mp3'),
                'gif': ('_clip', '.gif'),
                'ringtone': ('_ringtone', '.mp3'),
            }
            tag, ext = suffix_map[mode]
            stem = source.stem
            if stem.endswith(tag):
                stem = stem[:-len(tag)] or 'SDN_Media'

            out_path = source.parent / f"{stem}{tag}{ext}"
            counter = 1
            while out_path.exists():
                out_path = source.parent / f"{stem}{tag}_{counter}{ext}"
                counter += 1

            cmd = [ffmpeg_path, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y']
            if start_val > 0:
                cmd += ['-ss', str(start_val)]
            cmd += ['-i', str(source)]

            if mode == 'mp3':
                cmd += ['-vn', '-c:a', 'libmp3lame', '-b:a', '320k', '-id3v2_version', '3', str(out_path)]
            elif mode == 'gif':
                try:
                    dur_val = max(1.0, min(15.0, float(duration_sec))) if duration_sec else 6.0
                except (TypeError, ValueError):
                    dur_val = 6.0
                vf = "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse=dither=bayer"
                cmd += ['-t', str(dur_val), '-vf', vf, '-loop', '0', str(out_path)]
            else:  # ringtone (30s with smooth fade-in & fade-out)
                try:
                    dur_val = max(5.0, min(40.0, float(duration_sec))) if duration_sec else 30.0
                except (TypeError, ValueError):
                    dur_val = 30.0
                fade_out_start = max(1.0, dur_val - 2.0)
                af = f"afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.1f}:d=2.0"
                cmd += ['-t', str(dur_val), '-vn', '-af', af, '-c:a', 'libmp3lame', '-b:a', '192k', str(out_path)]

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding='utf-8',
                errors='replace',
                timeout=300,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0,
            )
            if proc.returncode != 0 or not out_path.is_file() or out_path.stat().st_size == 0:
                try:
                    out_path.unlink(missing_ok=True)
                except OSError:
                    pass
                detail = (proc.stderr or proc.stdout or 'FFmpeg failed').strip()
                _log.warning(f"Media Magic ({mode}) failed for {source.name}: {detail[:300]}")
                return {'ok': False, 'error': 'تعذر تحويل الملف — تأكد أن الملف يحتوي على الصوت/الفيديو المطلوب'}

            _log.info(f"Media Magic ({mode}) created: {out_path}")
            return {
                'ok': True,
                'mode': mode,
                'output_path': str(out_path),
                'filename': out_path.name,
                'size_bytes': out_path.stat().st_size,
            }
        except subprocess.TimeoutExpired:
            return {'ok': False, 'error': 'انتهت مهلة التحويل — الملف كبير جداً'}
        except Exception as e:
            _log.warning(f"convert_local_media error: {e}")
            return {'ok': False, 'error': f'حدث خطأ: {e}'}

    # ================================================================
    # LYRIC-TO-TRACK: Search by lyric line + 1-click MP3 + synced .lrc
    # ================================================================
    def search_by_lyrics(self, query='', mode='all', limit=35):
        """Search songs by lyric snippet, title, or full artist catalog across LRCLIB + iTunes + YouTube."""
        if studio_features is None:
            return {'ok': False, 'results': [], 'error': 'وحدة البحث بالكلمات غير متوفرة'}
        try:
            return studio_features.search_tracks_by_lyrics(query, CURRENT_APP_VERSION, mode=mode, limit=limit)
        except Exception as e:
            _log.warning(f"search_by_lyrics error: {e}")
            return {'ok': False, 'results': [], 'error': f'تعذر البحث بالكلمات: {e}'}

    def resolve_track_preview(self, youtube_url=''):
        """Resolve an on-demand playable audio stream URL for YouTube search results."""
        if studio_features is None:
            return {'ok': False, 'error': 'وحدة المعاينة غير متوفرة'}
        try:
            return studio_features.resolve_youtube_preview_url(youtube_url)
        except Exception as e:
            return {'ok': False, 'error': str(e)}

    def download_lyric_track(self, title='', artist='', synced_lyrics='', plain_lyrics='', youtube_url=''):
        """Resolve & download a track found by lyrics/artist straight to MP3 + save synced .lrc sidecar."""
        try:
            t_str = str(title or '').strip()
            a_str = str(artist or '').strip()
            yt_direct = str(youtube_url or '').strip()
            if not t_str and not yt_direct:
                return {'ok': False, 'error': 'اسم الأغنية مطلوب'}

            from downloader import get_ffmpeg_path, _activate_user_ytdlp
            try:
                _activate_user_ytdlp()
            except Exception:
                pass
            import yt_dlp

            ffmpeg_path = get_ffmpeg_path()
            out_dir = Path(self.save_dir or os.path.join(os.path.expanduser('~'), 'Downloads')).resolve()
            out_dir.mkdir(parents=True, exist_ok=True)

            search_term = f"{a_str} - {t_str} official audio" if a_str and a_str not in ('فنان غير معروف', 'YouTube') else f"{t_str} official audio"
            safe_base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', ' ', f"{a_str} - {t_str}" if a_str and a_str not in ('فنان غير معروف', 'YouTube') and a_str.lower() not in t_str.lower() else t_str).strip()
            safe_base = re.sub(r'\s+', ' ', safe_base)[:90].strip(' .') or 'SDN_Track'
            out_stem = out_dir / safe_base
            idx = 1
            while (out_stem.with_suffix('.mp3')).exists():
                out_stem = out_dir / f"{safe_base} ({idx})"
                idx += 1

            ydl_opts = {
                'format': 'bestaudio/best',
                'default_search': 'ytsearch1',
                'noplaylist': True,
                'quiet': True,
                'no_warnings': True,
                'ffmpeg_location': os.path.dirname(ffmpeg_path) if os.path.isfile(ffmpeg_path) else ffmpeg_path,
                'outtmpl': str(out_stem) + '.%(ext)s',
                'writethumbnail': True,
                'postprocessors': [
                    {'key': 'FFmpegExtractAudio', 'preferredcodec': 'mp3', 'preferredquality': '320'},
                    {'key': 'EmbedThumbnail'},
                    {'key': 'FFmpegMetadata'},
                ],
                'socket_timeout': 25,
                'retries': 3,
            }

            target_spec = yt_direct if re.match(r'^https?://', yt_direct, flags=re.IGNORECASE) else f"ytsearch1:{search_term}"
            info_url = yt_direct
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(target_spec, download=True)
                if isinstance(info, dict) and info.get('entries'):
                    ent = info['entries'][0] or {}
                    info_url = str(ent.get('webpage_url') or info_url)
                elif isinstance(info, dict):
                    info_url = str(info.get('webpage_url') or info_url)

            mp3_path = out_stem.with_suffix('.mp3')
            if not mp3_path.is_file():
                for ext in ('.m4a', '.opus', '.webm', '.ogg'):
                    cand = out_stem.with_suffix(ext)
                    if cand.is_file():
                        mp3_path = cand
                        break

            for thumb_ext in ('.webp', '.jpg', '.jpeg', '.png'):
                try:
                    out_stem.with_suffix(thumb_ext).unlink(missing_ok=True)
                except OSError:
                    pass

            if not mp3_path.is_file():
                return {'ok': False, 'error': 'تعذر العثور على صوت الأغنية وتحميلها'}

            synced_clean = str(synced_lyrics or '').strip()
            plain_clean = str(plain_lyrics or '').strip()
            # Auto-enrich missing lyrics via LRCLIB right after download when track came from iTunes/YouTube
            if not synced_clean and not plain_clean and t_str:
                try:
                    auto_lrc = self.fetch_song_lyrics(title=t_str, artist=a_str)
                    if isinstance(auto_lrc, dict) and auto_lrc.get('found'):
                        synced_clean = str(auto_lrc.get('synced_lyrics') or '').strip()
                        plain_clean = str(auto_lrc.get('plain_lyrics') or '').strip()
                except Exception:
                    pass
            lrc_saved = False
            if synced_clean:
                try:
                    mp3_path.with_suffix('.lrc').write_text(synced_clean, encoding='utf-8')
                    lrc_saved = True
                except OSError:
                    pass
            elif plain_clean:
                try:
                    mp3_path.with_suffix('.txt').write_text(plain_clean, encoding='utf-8')
                    lrc_saved = True
                except OSError:
                    pass

            if synced_clean or plain_clean:
                try:
                    cache_key = self._normalize_lyrics_text(mp3_path.stem)
                    if cache_key:
                        self._write_lyrics_cache_entry(cache_key, {
                            'synced_lyrics': synced_clean,
                            'plain_lyrics': plain_clean or re.sub(r'\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]\s*', '', synced_clean).strip(),
                            'track_name': t_str,
                            'artist_name': a_str,
                            'source': 'LRCLIB',
                            'query_used': safe_base,
                        })
                except Exception:
                    pass

            self.add_history({
                'title': mp3_path.stem,
                'quality': '320kbps MP3 (بحث بالكلمات)',
                'type': 'audio',
                'filepath': str(mp3_path),
                'url': info_url,
                'date': time.strftime('%Y-%m-%d %H:%M'),
            })
            track_obj = self._build_audio_track(str(mp3_path), a_str or 'SDN Audio', eager_prepare=False)
            return {
                'ok': True,
                'filepath': str(mp3_path),
                'filename': mp3_path.name,
                'lrc_saved': lrc_saved,
                'track': track_obj,
            }
        except Exception as e:
            _log.warning(f"download_lyric_track error: {e}")
            return {'ok': False, 'error': f'تعذر تنزيل الأغنية: {e}'}

    # ================================================================
    # STUDIO AUDIO REMIX EXPORTER (Slowed / 8D / Bass / Vocal / Karaoke)
    # ================================================================
    def export_audio_remix(self, filepath, mood='slowed'):
        """Export the active audio track with its studio DSP filter baked into a new MP3."""
        if studio_features is None:
            return {'ok': False, 'error': 'وحدة تصدير الريمكس غير متوفرة'}
        try:
            from downloader import get_ffmpeg_path
            res = studio_features.export_audio_remix_file(filepath, mood, get_ffmpeg_path())
            if res.get('ok') and res.get('output_path'):
                out_p = res['output_path']
                self.add_history({
                    'title': Path(out_p).stem,
                    'quality': f"MP3 320kbps ({res.get('label', mood)})",
                    'type': 'audio',
                    'filepath': out_p,
                    'url': '',
                    'date': time.strftime('%Y-%m-%d %H:%M'),
                })
                res['track'] = self._build_audio_track(out_p, 'ريمكس SDN', eager_prepare=False)
            return res
        except Exception as e:
            _log.warning(f"export_audio_remix error: {e}")
            return {'ok': False, 'error': f'حدث خطأ أثناء حفظ الريمكس: {e}'}

    # ================================================================
    # AUTO-DJ CONTINUOUS MIXTAPE BUILDER (FFmpeg acrossfade)
    # ================================================================
    def create_mixtape(self, filepaths, mixtape_name='ميكس SDN DJ', crossfade_sec=5):
        """Merge selected audio files into a single continuous DJ crossfade MP3 mixtape."""
        if studio_features is None:
            return {'ok': False, 'error': 'وحدة دمج الميكس غير متوفرة'}
        try:
            from downloader import get_ffmpeg_path
            res = studio_features.build_continuous_mixtape(
                filepaths=list(filepaths or []),
                output_dir=self.save_dir or os.path.join(os.path.expanduser('~'), 'Downloads'),
                mixtape_name=mixtape_name,
                crossfade_sec=crossfade_sec,
                ffmpeg_path=get_ffmpeg_path(),
            )
            if res.get('ok') and res.get('output_path'):
                out_p = res['output_path']
                self.add_history({
                    'title': Path(out_p).stem,
                    'quality': f"DJ Mixtape • {res.get('track_count', 0)} أغنية",
                    'type': 'audio',
                    'filepath': out_p,
                    'url': '',
                    'date': time.strftime('%Y-%m-%d %H:%M'),
                })
                res['track'] = self._build_audio_track(out_p, 'ميكس DJ', eager_prepare=False)
            return res
        except Exception as e:
            _log.warning(f"create_mixtape error: {e}")
            return {'ok': False, 'error': f'تعذر إنشاء الميكس: {e}'}

    # ================================================================
    # SDN AIRBEAM: Local Wi-Fi QR Code Transfer (PC -> Mobile)
    # ================================================================
    def _get_airbeam(self):
        if getattr(self, '_airbeam_mgr', None) is None and studio_features is not None:
            self._airbeam_mgr = studio_features.AirBeamManager()
        return getattr(self, '_airbeam_mgr', None)

    def start_airbeam_share(self, filepath):
        """Start an ephemeral local Wi-Fi HTTP share and return an offline SVG QR code."""
        mgr = self._get_airbeam()
        if mgr is None:
            return {'ok': False, 'error': 'وحدة AirBeam غير متوفرة'}
        try:
            return mgr.start_share(filepath)
        except Exception as e:
            _log.warning(f"start_airbeam_share error: {e}")
            return {'ok': False, 'error': f'تعذر تشغيل AirBeam: {e}'}

    def get_airbeam_status(self):
        """Return live AirBeam transfer counter & active session status."""
        mgr = self._get_airbeam()
        if mgr is None:
            return {'active': False, 'downloads': 0, 'active_transfers': 0}
        return mgr.get_status()

    def stop_airbeam_share(self):
        """Stop the local Wi-Fi AirBeam server when the user closes the share modal."""
        mgr = getattr(self, '_airbeam_mgr', None)
        if mgr is not None:
            return mgr.stop_share()
        return {'ok': True}

    # ================================================================
    # SMART AUTO-ORGANIZER: Neat Subfolders by Media Type
    # ================================================================
    def organize_downloads_folder(self):
        """Organize loose completed media files in save_dir into clean Arabic subfolders."""
        try:
            root = Path(self.save_dir)
            if not root.is_dir():
                return {'ok': False, 'error': 'مجلد الحفظ غير موجود'}

            video_exts = {'.mp4', '.mkv', '.webm', '.mov', '.avi', '.m4v', '.flv', '.ts'}
            audio_exts = {'.mp3', '.m4a', '.wav', '.flac', '.ogg', '.opus', '.aac', '.wma'}
            gif_exts = {'.gif'}

            moved_map = {}
            counts = {'فيديوهات': 0, 'صوتيات': 0, 'نغمات': 0, 'صور متحركة GIF': 0}

            for entry in list(root.iterdir()):
                if not entry.is_file() or entry.name.startswith('.'):
                    continue
                ext = entry.suffix.lower()
                if ext in ('.part', '.ytdl', '.tmp', '.crdownload'):
                    continue

                if ext in video_exts:
                    bucket = 'فيديوهات'
                elif ext in gif_exts:
                    bucket = 'صور متحركة GIF'
                elif ext in audio_exts:
                    bucket = 'نغمات' if '_ringtone' in entry.stem.lower() else 'صوتيات'
                else:
                    continue

                target_dir = root / bucket
                target_dir.mkdir(exist_ok=True)
                dest = target_dir / entry.name
                idx = 1
                while dest.exists():
                    dest = target_dir / f"{entry.stem}_{idx}{entry.suffix}"
                    idx += 1
                try:
                    shutil.move(str(entry), str(dest))
                    moved_map[os.path.normcase(os.path.normpath(str(entry)))] = str(dest)
                    counts[bucket] += 1
                except Exception as exc:
                    _log.debug(f"Could not move {entry.name}: {exc}")

            total_moved = sum(counts.values())
            if total_moved > 0 and moved_map:
                hist_path = os.path.join(os.path.expanduser("~"), ".sdn_history.json")
                try:
                    with self._history_lock:
                        items = self._read_history_raw()
                        changed = False
                        for it in items:
                            if isinstance(it, dict) and it.get('filepath'):
                                norm = os.path.normcase(os.path.normpath(str(it['filepath'])))
                                if norm in moved_map:
                                    it['filepath'] = moved_map[norm]
                                    changed = True
                        if changed:
                            self._atomic_write_json(hist_path, items)
                except Exception as exc:
                    _log.debug(f"History sync after organize skipped: {exc}")

            parts = [f"{k}: {v}" for k, v in counts.items() if v > 0]
            return {
                'ok': True,
                'moved': total_moved,
                'counts': counts,
                'summary': ' • '.join(parts) if parts else 'المجلد مرتب بالفعل',
            }
        except Exception as e:
            _log.warning(f"organize_downloads_folder error: {e}")
            return {'ok': False, 'error': str(e)}


# ================================================================
# ULTRA MAIN - Optimized startup sequence
# ================================================================
_single_instance_mutex = None


def _ensure_single_instance() -> bool:
    """Allow only one running copy; focus the existing window instead."""
    global _single_instance_mutex
    if sys.platform != 'win32':
        return True
    try:
        is_restarting = '--sdn-restarting' in sys.argv
        if is_restarting:
            time.sleep(0.65)
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        max_attempts = 20 if is_restarting else 1
        handle = None
        for attempt in range(max_attempts):
            handle = kernel32.CreateMutexW(None, False, "SDN_Downloader_Ultra_SingleInstance")
            if not handle:
                return True
            if kernel32.GetLastError() != 183:  # Not ERROR_ALREADY_EXISTS
                _single_instance_mutex = handle
                return True
            if attempt + 1 < max_attempts:
                try:
                    kernel32.CloseHandle(handle)
                except Exception:
                    pass
                time.sleep(0.15)
            else:
                # Signal the running instance (even if hidden in the system tray) to restore itself
                try:
                    ev = kernel32.OpenEventW(0x0002, False, "SDN_Downloader_Ultra_RestoreEvent")
                    if ev:
                        kernel32.SetEvent(ev)
                        kernel32.CloseHandle(ev)
                except Exception:
                    pass
                user32 = ctypes.windll.user32
                hwnd = user32.FindWindowW(None, "AuraMedia") or user32.FindWindowW(None, "SDN")
                if hwnd:
                    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                    user32.ShowWindow(hwnd, 5)  # SW_SHOW
                    user32.SetForegroundWindow(hwnd)
                _log.info("Another SDN instance is already running; focusing it and exiting")
                return False
        return True
    except Exception as e:
        _log.debug(f"Single instance check skipped: {e}")
        return True


def _purge_stale_webview_http_cache(user_data_dir: str, current_version: str) -> None:
    """Clear only WebView2 HTTP/Code disk cache when UI version changes (preserves cookies & settings)."""
    try:
        root = Path(user_data_dir)
        root.mkdir(parents=True, exist_ok=True)
        marker = root / '.last_ui_version'
        prev = marker.read_text(encoding='utf-8').strip() if marker.is_file() else ''
        if prev != str(current_version):
            for rel in (
                Path('EBWebView') / 'Default' / 'Cache',
                Path('EBWebView') / 'Default' / 'Code Cache',
            ):
                cache_dir = root / rel
                if cache_dir.is_dir():
                    shutil.rmtree(cache_dir, ignore_errors=True)
            marker.write_text(str(current_version), encoding='utf-8')
            _log.info(f"Cleared stale WebView2 HTTP cache for UI transition {prev or 'none'} -> {current_version}")
    except Exception as exc:
        _log.debug(f"WebView2 HTTP cache purge skipped: {exc}")


def main():
    _log.info(f"🚀 SDN v{CURRENT_APP_VERSION} starting...")

    if not _ensure_single_instance():
        return

    api = DownloaderBridgeAPI()
    
    base_dir = getattr(sys, '_MEIPASS', os.path.dirname(os.path.abspath(__file__)))
    html_file = None
    if ACTIVE_LIVE_UPDATE_DIR is not None:
        live_html = ACTIVE_LIVE_UPDATE_DIR / 'ui' / 'index.html'
        if live_html.is_file():
            html_file = str(live_html)
            _log.info(f"Using hot-patched UI v{CURRENT_APP_VERSION}: {html_file}")
    if not html_file:
        html_file = os.path.join(base_dir, 'ui', 'index.html')
    
    if not os.path.exists(html_file):
        # Fallback: look in www/ for Capacitor
        html_file = os.path.join(base_dir, 'www', 'index.html')
        _log.warning(f"ui/index.html not found, falling back to: {html_file}")

    _log.info(f"Creating window with UI: {html_file}")
    
    # Wait briefly for preloader to finish (non-blocking with timeout)
    _preload_done.wait(timeout=2.0)

    initial_light = bool(getattr(api, '_light_theme', False))
    _set_preferred_app_mode_win32(initial_light)
    initial_bg = WINDOW_FRAME_THEMES["light" if initial_light else "dark"]["bg"]

    window = webview.create_window(
        title='AuraMedia',
        url=html_file,
        width=1080,
        height=740,
        min_size=(640, 560),
        resizable=True,
        background_color=initial_bg,
        js_api=api
    )
    api.set_window(window)

    def _sync_main_frame():
        is_light_now = bool(getattr(api, '_light_theme', False))
        apply_windows_frame_theme(window, is_light=is_light_now)

    def _on_main_shown():
        _sync_main_frame()
        api.init_system_tray()
        api._start_single_instance_restore_listener()
        api._start_clipboard_watcher()
        # Re-apply briefly after first DWM composition pass so Windows 10/11 dark titlebar locks in cleanly
        def _delayed_repaint():
            time.sleep(0.18)
            _sync_main_frame()
        threading.Thread(target=_delayed_repaint, daemon=True, name="FrameThemeSync").start()

    try:
        window.events.shown += _on_main_shown
        window.events.loaded += _sync_main_frame
    except Exception:
        pass
    if ACTIVE_LIVE_UPDATE_DIR is not None and bundle_updater is not None:
        bundle_updater.mark_live_update_healthy()

    window.events.closing += api.handle_main_closing
    
    user_data_dir = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), 'SDN', 'WebView2_Data')
    os.makedirs(user_data_dir, exist_ok=True)
    _purge_stale_webview_http_cache(user_data_dir, CURRENT_APP_VERSION)
    # Let WebView2 use its default Windows GPU policy without unsafe driver blocklist overrides
    os.environ.pop('WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS', None)
    _install_pywebview_frame_theme_hook(lambda: bool(getattr(api, '_light_theme', False)))
    _log.info(f"App ready in {time.time() - api._startup_time:.2f}s - starting WebView with persistent storage: {user_data_dir}")
    webview.start(debug=False, private_mode=False, storage_path=user_data_dir)


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
