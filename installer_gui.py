import os
import sys
import multiprocessing

# Allow .NET Framework (pythonnet / pywebview) to load Python.Runtime.dll even on
# systems where Internet Settings ZoneMap marks file:// as Zone 3 or from remote/OneDrive paths.
os.environ.setdefault("COMPLUS_LoadFromRemoteSources", "1")

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8')

if __name__ == '__main__':
    multiprocessing.freeze_support()

import shutil
import subprocess
import threading
import time
import winreg
import base64
import ctypes
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
import webview
import webview.util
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
except Exception:
    pass
from version import APP_VERSION
try:
    from version import CHROME_WEB_STORE_ID, EDGE_ADDONS_ID, FIREFOX_ADDON_URL
except Exception:
    CHROME_WEB_STORE_ID = ""
    EDGE_ADDONS_ID = ""
    FIREFOX_ADDON_URL = ""

try:
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
        f"SDN.Downloader.Ultra.Installer.{APP_VERSION}"
    )
except Exception:
    pass


def find_installed_chromium_browser():
    """Find Google Chrome (preferred), Microsoft Edge, Brave, or Opera executable on Windows."""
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


def find_installed_firefox():
    """Locate Mozilla Firefox executable on Windows if installed."""
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe") as k:
                val, _ = winreg.QueryValueEx(k, None)
                clean_val = os.path.expandvars(str(val or "")).strip().strip('"')
                if clean_val and os.path.isfile(clean_val):
                    return clean_val
        except OSError:
            pass
    for p in (
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Mozilla Firefox", "firefox.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Mozilla Firefox", "firefox.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Mozilla Firefox", "firefox.exe"),
    ):
        clean_p = os.path.expandvars(str(p or "")).strip().strip('"')
        if clean_p and os.path.isfile(clean_p):
            return clean_p
    found = shutil.which("firefox.exe")
    return found if (found and os.path.isfile(found)) else None


def register_external_store_extensions():
    """Register official Chrome Web Store (Chrome & Brave) and Edge Add-ons external extension keys when IDs are set."""
    registered = []
    if CHROME_WEB_STORE_ID:
        crx_url = "https://clients2.google.com/service/update2/crx"
        for label, key_path in (
            ("chrome", rf"Software\Google\Chrome\Extensions\{CHROME_WEB_STORE_ID}"),
            ("brave", rf"Software\BraveSoftware\Brave-Browser\Extensions\{CHROME_WEB_STORE_ID}"),
        ):
            try:
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                    winreg.SetValueEx(key, "update_url", 0, winreg.REG_SZ, crx_url)
                registered.append(label)
            except Exception:
                pass
    if EDGE_ADDONS_ID:
        try:
            key_path = rf"Software\Microsoft\Edge\Extensions\{EDGE_ADDONS_ID}"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, "update_url", 0, winreg.REG_SZ, "https://edge.microsoft.com/extensionwebstorebase/v1/crx")
            registered.append("edge")
        except Exception:
            pass
    return registered


def launch_browser_extension_prompt(install_dir, wait_for_sdn_server=True):
    """Automatically open Chrome/Brave/Edge (and Firefox if AMO URL is configured) right after setup."""
    register_external_store_extensions()
    launched_any = False

    # If Firefox is installed and official AMO URL/XPI is configured, prompt 1-click install in Firefox
    if FIREFOX_ADDON_URL:
        ff_exe = find_installed_firefox()
        if ff_exe:
            try:
                subprocess.Popen(
                    [ff_exe, FIREFOX_ADDON_URL],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=False,
                )
                launched_any = True
            except Exception:
                pass

    b_name, b_exe, b_ext_url = find_installed_chromium_browser()
    if not b_exe:
        return launched_any

    if CHROME_WEB_STORE_ID and (b_name in ("Google Chrome", "Brave", "Opera") or not EDGE_ADDONS_ID):
        urls = [f"https://chromewebstore.google.com/detail/{CHROME_WEB_STORE_ID}"]
    elif EDGE_ADDONS_ID and b_name == "Microsoft Edge":
        urls = [f"https://microsoftedge.microsoft.com/addons/detail/{EDGE_ADDONS_ID}"]
    else:
        # Wait briefly for SDN's local bridge (127.0.0.1:4567) to start so the live setup page loads cleanly.
        setup_url = None
        if wait_for_sdn_server:
            import socket
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                try:
                    with socket.create_connection(("127.0.0.1", 4567), timeout=0.25):
                        setup_url = "http://127.0.0.1:4567/install-extension"
                        break
                except OSError:
                    time.sleep(0.2)
        if not setup_url:
            fallback_html = os.path.join(install_dir, "extension", "install.html")
            if os.path.isfile(fallback_html):
                setup_url = "file:///" + fallback_html.replace("\\", "/")
            else:
                setup_url = "http://127.0.0.1:4567/install-extension"
        urls = [b_ext_url or "chrome://extensions", setup_url]

    try:
        subprocess.Popen(
            [b_exe, *urls],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=False,
        )
        return True
    except Exception:
        return launched_any


def get_bundle_dir():
    if getattr(sys, 'frozen', False):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def is_user_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _ensure_dir_writable(path):
    """Create destination folder and verify write access before copying binaries."""
    os.makedirs(path, exist_ok=True)
    probe = os.path.join(path, f".sdn_write_probe_{os.getpid()}.tmp")
    with open(probe, "wb") as f:
        f.write(b"1")
    try:
        os.remove(probe)
    except Exception:
        pass


def get_default_install_dir():
    local_app_data = os.environ.get('LOCALAPPDATA', os.path.expanduser('~\\AppData\\Local'))
    return os.path.join(local_app_data, 'Programs', 'AuraMedia')


def get_real_desktop():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            val, _ = winreg.QueryValueEx(key, "Desktop")
            expanded = os.path.expandvars(val)
            if os.path.exists(expanded):
                return expanded
    except Exception:
        pass
    onedrive_desktop = os.path.join(os.path.expanduser('~'), 'OneDrive', 'Desktop')
    if os.path.exists(onedrive_desktop):
        return onedrive_desktop
    return os.path.join(os.path.expanduser('~'), 'Desktop')


def get_real_start_menu():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            val, _ = winreg.QueryValueEx(key, "Programs")
            expanded = os.path.expandvars(val)
            if os.path.exists(expanded):
                return expanded
    except Exception:
        pass
    return os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Start Menu', 'Programs')


def _fast_copy_file(src, dst, bufsize=4 * 1024 * 1024):
    """High-throughput file copy with 4MB buffer for near-instant installs."""
    os.makedirs(os.path.dirname(dst) or '.', exist_ok=True)
    with open(src, 'rb') as fsrc, open(dst, 'wb') as fdst:
        shutil.copyfileobj(fsrc, fdst, length=bufsize)
    try:
        shutil.copystat(src, dst)
    except Exception:
        pass


def _files_match_fast(src, dst):
    """Fast check whether destination already matches source (size + head/tail 64KB)."""
    try:
        if not (os.path.isfile(src) and os.path.isfile(dst)):
            return False
        s1 = os.stat(src)
        s2 = os.stat(dst)
        if s1.st_size != s2.st_size:
            return False
        chunk = 65536
        with open(src, 'rb') as f1, open(dst, 'rb') as f2:
            if f1.read(chunk) != f2.read(chunk):
                return False
            if s1.st_size > chunk:
                f1.seek(max(0, s1.st_size - chunk))
                f2.seek(max(0, s2.st_size - chunk))
                if f1.read(chunk) != f2.read(chunk):
                    return False
        return True
    except Exception:
        return False


def check_dir_is_installation(folder):
    """
    Check if a folder contains an existing SDN Downloader Ultra installation.
    Returns: (is_installed: bool, version: str | None)
    """
    if not folder or not os.path.isdir(folder):
        return False, None
    has_exe = any(
        os.path.exists(os.path.join(folder, exe_name))
        for exe_name in ('AuraMedia.exe', 'AuraMedia_Standalone.exe', 'SDN_Downloader.exe', 'SDN_Downloader_Standalone.exe')
    )
    has_vjson = os.path.exists(os.path.join(folder, 'version.json'))
    has_uninst = os.path.exists(os.path.join(folder, 'Uninstall.exe'))
    if has_exe or has_uninst:
        ver = None
        if has_vjson:
            try:
                with open(os.path.join(folder, 'version.json'), 'r', encoding='utf-8') as f:
                    ver = json.load(f).get('version')
            except Exception:
                pass
        return True, ver
    return False, None


def find_existing_installation():
    """
    Search Windows Registry and known standard locations for an existing installation of SDN Downloader Ultra.
    Returns: (install_dir: str | None, version: str | None)
    """
    subkeys = [
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AuraMedia",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\AuraMedia",
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\SDN_Downloader_Ultra",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\SDN_Downloader_Ultra"
    ]
    hives = [
        winreg.HKEY_CURRENT_USER,
        winreg.HKEY_LOCAL_MACHINE
    ]
    for hive in hives:
        for subkey in subkeys:
            try:
                with winreg.OpenKey(hive, subkey) as key:
                    loc = None
                    ver = None
                    try:
                        loc, _ = winreg.QueryValueEx(key, "InstallLocation")
                    except OSError:
                        pass
                    try:
                        ver, _ = winreg.QueryValueEx(key, "DisplayVersion")
                    except OSError:
                        pass

                    if loc and os.path.isdir(loc):
                        is_inst, f_ver = check_dir_is_installation(loc)
                        if is_inst:
                            return loc, (f_ver or ver)
                        return loc, ver
            except OSError:
                pass

    local_app_data = os.environ.get('LOCALAPPDATA', '')
    prog_files = os.environ.get('ProgramFiles', '')
    prog_files_x86 = os.environ.get('ProgramFiles(x86)', '')
    default_checks = [
        os.path.join(local_app_data, 'Programs', 'AuraMedia') if local_app_data else None,
        os.path.join(prog_files, 'AuraMedia') if prog_files else None,
        os.path.join(prog_files_x86, 'AuraMedia') if prog_files_x86 else None,
        os.path.join(local_app_data, 'Programs', 'SDN Downloader Ultra') if local_app_data else None,
        os.path.join(prog_files, 'SDN Downloader Ultra') if prog_files else None,
        os.path.join(prog_files_x86, 'SDN Downloader Ultra') if prog_files_x86 else None,
    ]
    for p in default_checks:
        if p and os.path.isdir(p):
            is_inst, ver = check_dir_is_installation(p)
            if is_inst:
                return p, ver

    return None, None


class InstallerAPI:
    def __init__(self):
        self._window = None
        existing_dir, existing_ver = find_existing_installation()
        if existing_dir:
            self.install_dir = existing_dir
            self.is_update = True
            self.existing_version = existing_ver
        else:
            self.install_dir = get_default_install_dir()
            self.is_update = False
            self.existing_version = None
        self.exe_path = None
        self._auto_launch = False
        self._autostart_pending = False
        self._autostart_opts = (True, True, True)

    def set_window(self, window):
        self._window = window

    def get_install_info(self):
        return {
            "install_dir": self.install_dir,
            "is_update": self.is_update,
            "existing_version": self.existing_version or "",
            "app_version": APP_VERSION,
            "is_admin": is_user_admin(),
            "autostart": bool(self._autostart_pending),
            "autostart_opts": list(self._autostart_opts),
        }

    def get_default_dir(self):
        return self.install_dir

    def choose_install_dir(self):
        if self._window:
            res = self._window.create_file_dialog(webview.FOLDER_DIALOG, directory=self.install_dir)
            if res and len(res) > 0:
                selected = res[0]
                self.install_dir = selected
                is_inst, ver = check_dir_is_installation(selected)
                self.is_update = is_inst
                self.existing_version = ver
                return {
                    "path": self.install_dir,
                    "is_update": self.is_update,
                    "existing_version": self.existing_version or "",
                    "app_version": APP_VERSION
                }
        return {
            "path": self.install_dir,
            "is_update": self.is_update,
            "existing_version": self.existing_version or "",
            "app_version": APP_VERSION
        }

    def minimize_window(self):
        try:
            if self._window:
                self._window.minimize()
        except Exception:
            pass

    def close_window(self):
        try:
            if self._window:
                self._window.destroy()
        except Exception:
            pass
        # Guarantee clean exit even if WinForms/WebView2 event loop lingers
        def _force_exit():
            time.sleep(0.35)
            os._exit(0)
        threading.Thread(target=_force_exit, daemon=True).start()

    def start_install(self, target_dir, create_desktop, auto_launch=False, install_ext=True):
        if getattr(self, '_installing', False):
            return
        self._installing = True
        self._auto_launch = bool(auto_launch)
        self._install_ext = bool(install_ext)
        if target_dir:
            target_dir = target_dir.strip()
            is_inst, ver = check_dir_is_installation(target_dir)
            if is_inst:
                self.install_dir = target_dir
                self.is_update = True
                self.existing_version = ver
            else:
                norm_target = os.path.normpath(target_dir).lower()
                if not norm_target.endswith('sdn downloader ultra'):
                    target_dir = os.path.join(target_dir, 'SDN Downloader Ultra')
                self.install_dir = target_dir
                is_inst, ver = check_dir_is_installation(self.install_dir)
                if is_inst:
                    self.is_update = True
                    self.existing_version = ver

        threading.Thread(
            target=self._run_installation,
            args=(create_desktop,),
            daemon=True
        ).start()

    def _update_progress(self, percent, text, is_done=False, step=0, elapsed=0.0):
        if self._window:
            try:
                safe_text = json.dumps(str(text))
                js = f"updateInstallProgress({int(percent)}, {safe_text}, {str(is_done).lower()}, {int(step)}, {round(float(elapsed), 2)});"
                self._window.evaluate_js(js)
            except Exception:
                pass

    def _show_error(self, title, details, is_permission=False, target_path=""):
        if self._window:
            try:
                t_js = json.dumps(str(title), ensure_ascii=False)
                d_js = json.dumps(str(details), ensure_ascii=False)
                p_js = json.dumps(str(target_path or ""), ensure_ascii=False)
                perm_js = "true" if is_permission else "false"
                adm_js = "true" if is_user_admin() else "false"
                js = (
                    f"if (window.showInstallError) "
                    f"{{ window.showInstallError({t_js}, {d_js}, {perm_js}, {p_js}, {adm_js}); }} "
                    f"else if (window.updateInstallProgress) "
                    f"{{ window.updateInstallProgress(0, {d_js}, false, 0, 0); }}"
                )
                self._window.evaluate_js(js)
                return
            except Exception:
                pass
        self._update_progress(0, f"{title}: {details}", is_done=False, step=0, elapsed=0.0)

    def relaunch_as_admin(self, target_dir="", create_desktop=True, auto_launch=True, install_ext=True):
        """Relaunch the installer elevated via Windows UAC (runas) keeping user choices."""
        chosen = (target_dir or self.install_dir or get_default_install_dir()).strip()
        flags = (
            f'--dir="{chosen}" --autostart '
            f'--desktop={1 if create_desktop else 0} '
            f'--launch={1 if auto_launch else 0} '
            f'--ext={1 if install_ext else 0}'
        )
        if getattr(sys, 'frozen', False):
            exe = sys.executable
            params = flags
            work_dir = os.path.dirname(sys.executable)
        else:
            exe = sys.executable
            script_path = os.path.abspath(__file__)
            params = f'"{script_path}" {flags}'
            work_dir = os.path.dirname(script_path)
        try:
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, work_dir, 1)
            if int(ret) > 32:
                self.close_window()
                return {"ok": True}
            return {"ok": False, "error": "تم إلغاء طلب صلاحيات المسؤول — يمكنك اختيار مجلد آخر."}
        except Exception as exc:
            return {"ok": False, "error": f"تعذّر تشغيل التثبيت كمسؤول: {exc}"}

    def _terminate_running_sdn(self):
        """Fast process termination: zero delay when SDN is not running."""
        CREATE_NO_WINDOW = 0x08000000
        killed_any = False
        for img in ('AuraMedia.exe', 'AuraMedia_Standalone.exe', 'SDN_Downloader.exe', 'SDN_Downloader_Standalone.exe'):
            try:
                res = subprocess.run(
                    ['taskkill', '/f', '/im', img],
                    capture_output=True,
                    creationflags=CREATE_NO_WINDOW,
                    timeout=5,
                )
                if res.returncode == 0:
                    killed_any = True
            except Exception:
                pass
        if killed_any:
            time.sleep(0.25)

    def _run_installation(self, create_desktop):
        started_at = time.perf_counter()
        try:
            init_msg = 'جاري تجهيز التحديث السريع...' if self.is_update else 'جاري تجهيز مجلد التثبيت...'
            self._update_progress(12, init_msg, step=1, elapsed=time.perf_counter() - started_at)

            self._terminate_running_sdn()
            _ensure_dir_writable(self.install_dir)

            copy_msg = 'جاري تحديث ملفات البرنامج بسرعة فائقة...' if self.is_update else 'جاري نسخ ملفات البرنامج بسرعة فائقة...'
            self._update_progress(32, copy_msg, step=2, elapsed=time.perf_counter() - started_at)
            bundle_dir = get_bundle_dir()

            # 1. Main Application Executable (AuraMedia.exe)
            src_exe = os.path.join(bundle_dir, 'AuraMedia_Standalone.exe')
            if not os.path.exists(src_exe):
                src_exe = os.path.join(bundle_dir, 'dist', 'AuraMedia_Standalone.exe')
            if not os.path.exists(src_exe):
                src_exe = os.path.join(os.path.dirname(bundle_dir), 'dist', 'AuraMedia_Standalone.exe')

            dest_exe = os.path.join(self.install_dir, 'AuraMedia.exe')
            if os.path.exists(src_exe):
                backup_exe = os.path.join(self.install_dir, 'AuraMedia.exe.old')
                staged_exe = os.path.join(self.install_dir, 'AuraMedia.exe.new')
                copied = False
                last_err = None
                for _ in range(15):
                    try:
                        if os.path.exists(staged_exe):
                            os.remove(staged_exe)
                        _fast_copy_file(src_exe, staged_exe)
                        if os.path.exists(backup_exe):
                            try:
                                os.remove(backup_exe)
                            except Exception:
                                pass
                        if os.path.exists(dest_exe):
                            os.replace(dest_exe, backup_exe)
                        try:
                            os.replace(staged_exe, dest_exe)
                        except Exception:
                            if os.path.exists(backup_exe) and not os.path.exists(dest_exe):
                                os.replace(backup_exe, dest_exe)
                            raise
                        copied = True
                        break
                    except Exception as exc:
                        last_err = exc
                        time.sleep(0.25)
                if not copied:
                    if os.path.exists(staged_exe):
                        try:
                            os.remove(staged_exe)
                        except Exception:
                            pass
                    if last_err is not None:
                        raise last_err
                    raise RuntimeError('فشل تحديث AuraMedia.exe')
                # Clean up legacy SDN_Downloader.exe if upgrading in-place
                legacy_exe = os.path.join(self.install_dir, 'SDN_Downloader.exe')
                if os.path.exists(legacy_exe):
                    try:
                        os.remove(legacy_exe)
                    except Exception:
                        pass

            # 2. Clean up conflicting loose runtime DLLs only inside a dedicated AuraMedia/SDN install directory
            if os.path.normcase(os.path.abspath(self.install_dir)).rstrip("\\/").endswith(("auramedia", "sdn downloader ultra")):
                import glob
                for pattern in ('python3*.dll', 'vcruntime140*.dll', 'msvcp140*.dll', 'WebView2Loader*.dll', 'AuraMedia.exe.old', 'SDN_Downloader.exe.old'):
                    for loose_f in glob.glob(os.path.join(self.install_dir, pattern)):
                        try:
                            os.remove(loose_f)
                        except Exception:
                            pass

            self._update_progress(58, 'جاري مزامنة الأصول والواجهة...', step=2, elapsed=time.perf_counter() - started_at)

            # 3-8 & 10-11. Parallel copy of auxiliary assets & smart skip for unchanged binaries
            dest_uninst = os.path.join(self.install_dir, 'Uninstall.exe')
            dest_icon = os.path.join(self.install_dir, 'app_icon.ico')
            has_uninst_exe = False

            def _copy_configs():
                for cfg_name in ('settings.json', 'app.config', 'engine.ini'):
                    src_cfg = os.path.join(bundle_dir, 'config', cfg_name)
                    if not os.path.exists(src_cfg):
                        src_cfg = os.path.join(bundle_dir, 'assets', 'config', cfg_name)
                    if not os.path.exists(src_cfg):
                        src_cfg = os.path.join(os.path.dirname(bundle_dir), 'assets', 'config', cfg_name)
                    if os.path.exists(src_cfg):
                        dest_cfg = os.path.join(self.install_dir, cfg_name)
                        if self.is_update and cfg_name == 'settings.json' and os.path.exists(dest_cfg):
                            continue
                        try:
                            shutil.copy2(src_cfg, dest_cfg)
                        except Exception:
                            pass

            def _copy_trees():
                src_locales = os.path.join(bundle_dir, 'locales')
                if not os.path.exists(src_locales):
                    src_locales = os.path.join(os.path.dirname(bundle_dir), 'locales')
                if os.path.exists(src_locales):
                    try:
                        shutil.copytree(src_locales, os.path.join(self.install_dir, 'locales'), dirs_exist_ok=True)
                    except Exception:
                        pass

                for cand in (
                    os.path.join(bundle_dir, '_internal'),
                    os.path.join(bundle_dir, 'assets', '_internal'),
                    os.path.join(os.path.dirname(bundle_dir), 'assets', '_internal'),
                    os.path.join(bundle_dir, 'dist', 'SDN_Downloader_App', '_internal'),
                ):
                    if os.path.exists(cand):
                        try:
                            shutil.copytree(cand, os.path.join(self.install_dir, '_internal'), dirs_exist_ok=True)
                        except Exception:
                            pass
                        break

                src_ui = os.path.join(bundle_dir, 'ui')
                if not os.path.exists(src_ui):
                    src_ui = os.path.join(os.path.dirname(bundle_dir), 'ui')
                if os.path.exists(src_ui):
                    shutil.copytree(src_ui, os.path.join(self.install_dir, 'ui'), dirs_exist_ok=True)

                src_ext = os.path.join(bundle_dir, 'extension')
                if not os.path.exists(src_ext):
                    src_ext = os.path.join(os.path.dirname(bundle_dir), 'extension')
                if os.path.exists(src_ext):
                    try:
                        shutil.copytree(src_ext, os.path.join(self.install_dir, 'extension'), dirs_exist_ok=True)
                    except Exception:
                        pass

                docs_dir = os.path.join(self.install_dir, 'docs')
                os.makedirs(docs_dir, exist_ok=True)
                src_docs = os.path.join(bundle_dir, 'docs')
                if not os.path.exists(src_docs):
                    src_docs = os.path.join(os.path.dirname(bundle_dir), 'docs')
                if os.path.exists(src_docs) and os.path.isdir(src_docs):
                    shutil.copytree(src_docs, docs_dir, dirs_exist_ok=True)
                for doc_name, doc_target in [('README.md', 'README.txt'), ('LICENSE', 'LICENSE.txt'), ('THIRD_PARTY_NOTICES.md', 'THIRD_PARTY_NOTICES.txt')]:
                    src_doc = os.path.join(bundle_dir, doc_name)
                    if not os.path.exists(src_doc):
                        src_doc = os.path.join(os.path.dirname(bundle_dir), doc_name)
                    if os.path.exists(src_doc):
                        try:
                            shutil.copy2(src_doc, os.path.join(docs_dir, doc_target))
                        except Exception:
                            pass

            def _copy_aux_binaries():
                # Optional standalone ffmpeg.exe only if bundled externally (not already inside exe)
                src_ffmpeg = os.path.join(bundle_dir, 'ffmpeg.exe')
                if os.path.isfile(src_ffmpeg):
                    dst_ffmpeg = os.path.join(self.install_dir, 'ffmpeg.exe')
                    if not _files_match_fast(src_ffmpeg, dst_ffmpeg):
                        _fast_copy_file(src_ffmpeg, dst_ffmpeg)

                src_icon = os.path.join(bundle_dir, 'app_icon.ico')
                if not os.path.exists(src_icon):
                    src_icon = os.path.join(os.path.dirname(bundle_dir), 'app_icon.ico')
                if os.path.exists(src_icon) and not _files_match_fast(src_icon, dest_icon):
                    try:
                        shutil.copy2(src_icon, dest_icon)
                    except Exception:
                        pass

                for cand in (
                    os.path.join(bundle_dir, 'Uninstall.exe'),
                    os.path.join(bundle_dir, 'dist', 'Uninstall.exe'),
                    os.path.join(os.path.dirname(bundle_dir), 'dist', 'Uninstall.exe'),
                ):
                    if os.path.exists(cand):
                        if not _files_match_fast(cand, dest_uninst):
                            _fast_copy_file(cand, dest_uninst)
                        return True
                return os.path.exists(dest_uninst)

            with ThreadPoolExecutor(max_workers=3) as pool:
                f_cfg = pool.submit(_copy_configs)
                f_tree = pool.submit(_copy_trees)
                f_bin = pool.submit(_copy_aux_binaries)
                f_cfg.result()
                f_tree.result()
                has_uninst_exe = bool(f_bin.result())

            # 9. Version and installation metadata (version.json)
            version_info = {
                "name": "AuraMedia",
                "version": APP_VERSION,
                "publisher": "AuraMedia",
                "engine": "yt-dlp + FFmpeg",
                "platform": "Windows x64",
                "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "is_update": self.is_update,
                "previous_version": self.existing_version if self.is_update else None
            }
            try:
                with open(os.path.join(self.install_dir, "version.json"), "w", encoding="utf-8") as vf:
                    json.dump(version_info, vf, ensure_ascii=False, indent=2)
            except Exception:
                pass

            old_vbs = os.path.join(self.install_dir, 'uninstall.vbs')
            if os.path.exists(old_vbs):
                try:
                    os.remove(old_vbs)
                except Exception:
                    pass

            self.exe_path = dest_exe
            icon_path_for_lnk = dest_icon if os.path.exists(dest_icon) else dest_exe

            short_msg = 'جاري تحديث الاختصارات وتسجيل النظام...' if self.is_update else 'جاري إنشاء الاختصارات وتسجيل النظام...'
            self._update_progress(82, short_msg, step=3, elapsed=time.perf_counter() - started_at)
            app_name = "AuraMedia"

            # Batch all shortcut requests into ONE fast call (~40ms total!)
            shortcuts_to_create = []
            desktop_folder = get_real_desktop()
            possible_desktop_dirs = [
                desktop_folder,
                os.path.join(os.path.expanduser('~'), 'Desktop'),
                os.path.join(os.path.expanduser('~'), 'OneDrive', 'Desktop'),
                r'C:\Users\Public\Desktop'
            ]
            possible_names = [f"{app_name}.lnk", "SDN.lnk", "SDN Downloader.lnk", "SDN Downloader Ultra.lnk"]

            existing_shortcuts = []
            for d in set(possible_desktop_dirs):
                if os.path.isdir(d):
                    for n in possible_names:
                        p = os.path.join(d, n)
                        if os.path.isfile(p) and p not in existing_shortcuts:
                            existing_shortcuts.append(p)

            if self.is_update:
                if existing_shortcuts:
                    primary_dir = os.path.dirname(existing_shortcuts[0]) or desktop_folder
                    primary_shortcut = os.path.join(primary_dir, f"{app_name}.lnk")
                    shortcuts_to_create.append((dest_exe, primary_shortcut, icon_path_for_lnk, ""))
                    for dup in existing_shortcuts:
                        try:
                            if os.path.abspath(dup) != os.path.abspath(primary_shortcut):
                                os.remove(dup)
                        except Exception:
                            pass
            else:
                if create_desktop:
                    primary_shortcut = os.path.join(desktop_folder, f"{app_name}.lnk")
                    shortcuts_to_create.append((dest_exe, primary_shortcut, icon_path_for_lnk, ""))
                    for dup in existing_shortcuts:
                        try:
                            if os.path.abspath(dup) != os.path.abspath(primary_shortcut):
                                os.remove(dup)
                        except Exception:
                            pass

            start_menu = get_real_start_menu()
            for legacy_sm in ("SDN Downloader Ultra.lnk", "SDN.lnk", "إلغاء تثبيت SDN Downloader Ultra.lnk"):
                legacy_sm_path = os.path.join(start_menu, legacy_sm)
                if os.path.isfile(legacy_sm_path):
                    try:
                        os.remove(legacy_sm_path)
                    except Exception:
                        pass
            start_shortcut = os.path.join(start_menu, f"{app_name}.lnk")
            shortcuts_to_create.append((dest_exe, start_shortcut, icon_path_for_lnk, ""))

            if has_uninst_exe and os.path.exists(dest_uninst):
                uninst_shortcut = os.path.join(start_menu, f"إلغاء تثبيت {app_name}.lnk")
                shortcuts_to_create.append((dest_uninst, uninst_shortcut, dest_uninst, ""))
            else:
                uninstaller_cmd = self._create_uninstaller_script(dest_exe)
                if uninstaller_cmd and os.path.exists(uninstaller_cmd):
                    uninst_shortcut = os.path.join(start_menu, f"إلغاء تثبيت {app_name}.lnk")
                    shortcuts_to_create.append(("wscript.exe", uninst_shortcut, icon_path_for_lnk, f'//nologo "{uninstaller_cmd}"'))

            self._create_shortcuts_batch(shortcuts_to_create)
            try:
                ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
            except Exception:
                pass
            self._register_uninstall(dest_exe, dest_uninst if has_uninst_exe else None)
            if getattr(self, '_install_ext', False):
                register_external_store_extensions()

            elapsed = time.perf_counter() - started_at
            done_msg = (
                f'تم التحديث بنجاح إلى v{APP_VERSION} خلال {elapsed:.1f} ثانية!'
                if self.is_update
                else f'تم التثبيت بنجاح خلال {elapsed:.1f} ثانية!'
            )
            self._update_progress(100, done_msg, is_done=True, step=4, elapsed=elapsed)

            if self._auto_launch and self._window:
                time.sleep(0.55)
                self.launch_app()
            elif getattr(self, '_install_ext', False) and self._window:
                threading.Thread(
                    target=launch_browser_extension_prompt,
                    args=(self.install_dir, False),
                    daemon=True,
                ).start()

        except Exception as e:
            self._installing = False
            err_str = str(e)
            is_perm = (
                isinstance(e, PermissionError)
                or getattr(e, 'winerror', None) == 5
                or 'WinError 5' in err_str
                or 'Access is denied' in err_str
            )
            if is_perm:
                self._show_error(
                    'مطلوب صلاحيات المسؤول للكتابة في هذا المجلد',
                    'رفض نظام Windows إنشاء أو نسخ الملفات داخل المجلد المحدد (WinError 5). اضغط «تشغيل كمسؤول» لإكمال التثبيت تلقائياً، أو اختر مجلداً آخر.',
                    is_permission=True,
                    target_path=self.install_dir,
                )
            else:
                self._show_error(
                    'تعذّر إكمال التثبيت',
                    err_str,
                    is_permission=False,
                    target_path=self.install_dir,
                )
            if not self._window:
                raise
            return

    def _create_uninstaller_script(self, target_exe):
        install_folder = os.path.dirname(target_exe)
        uninstaller_path = os.path.join(install_folder, 'uninstall.vbs')

        script_content = (
            'On Error Resume Next\n'
            'Set WshShell = CreateObject("WScript.Shell")\n'
            'Set fso = CreateObject("Scripting.FileSystemObject")\n'
            '\n'
            'WshShell.Run "taskkill /f /im AuraMedia.exe", 0, True\n'
            'WshShell.Run "taskkill /f /im AuraMedia_Standalone.exe", 0, True\n'
            'WshShell.Run "taskkill /f /im SDN_Downloader.exe", 0, True\n'
            'WshShell.Run "taskkill /f /im SDN_Downloader_Standalone.exe", 0, True\n'
            '\n'
            'Set env = WshShell.Environment("Process")\n'
            'userProfile = env("USERPROFILE")\n'
            'appData = env("APPDATA")\n'
            '\n'
            'fso.DeleteFile userProfile & "\\Desktop\\AuraMedia.lnk", True\n'
            'fso.DeleteFile userProfile & "\\OneDrive\\Desktop\\AuraMedia.lnk", True\n'
            'fso.DeleteFile userProfile & "\\Desktop\\SDN Downloader Ultra.lnk", True\n'
            'fso.DeleteFile userProfile & "\\OneDrive\\Desktop\\SDN Downloader Ultra.lnk", True\n'
            'fso.DeleteFile appData & "\\Microsoft\\Windows\\Start Menu\\Programs\\AuraMedia.lnk", True\n'
            'fso.DeleteFile appData & "\\Microsoft\\Windows\\Start Menu\\Programs\\\u0625\u0644\u063a\u0627\u0621 \u062a\u062b\u0628\u064a\u062a AuraMedia.lnk", True\n'
            'fso.DeleteFile appData & "\\Microsoft\\Windows\\Start Menu\\Programs\\SDN Downloader Ultra.lnk", True\n'
            'fso.DeleteFile appData & "\\Microsoft\\Windows\\Start Menu\\Programs\\\u0625\u0644\u063a\u0627\u0621 \u062a\u062b\u0628\u064a\u062a SDN Downloader Ultra.lnk", True\n'
            '\n'
            'WshShell.RegDelete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\AuraMedia\\"\n'
            'WshShell.RegDelete "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\SDN_Downloader_Ultra\\"\n'
            '\n'
            'installDir = fso.GetParentFolderName(WScript.ScriptFullName)\n'
            'targetExeFile = installDir & "\\AuraMedia.exe"\n'
            'internalDir = installDir & "\\_internal"\n'
            'uiDir = installDir & "\\ui"\n'
            '\n'
            'If fso.FileExists(targetExeFile) Then fso.DeleteFile targetExeFile, True\n'
            'If fso.FolderExists(internalDir) Then fso.DeleteFolder internalDir, True\n'
            'If fso.FolderExists(uiDir) Then fso.DeleteFolder uiDir, True\n'
            '\n'
            'scriptPath = WScript.ScriptFullName\n'
            'cmdStr = "cmd /c timeout /t 2 /nobreak >nul & del /f /q """ & scriptPath & """ & rmdir """ & installDir & """"\n'
            'WshShell.Run cmdStr, 0, False\n'
        )
        try:
            with open(uninstaller_path, 'w', encoding='utf-16') as f:
                f.write(script_content)
        except Exception:
            pass
        return uninstaller_path

    def _create_shortcuts_batch(self, items):
        """Create multiple .lnk shortcuts in ONE ~40ms WScript call (with PowerShell fallback)."""
        if not items:
            return
        CREATE_NO_WINDOW = 0x08000000

        def _vbs_esc(s):
            return str(s or '').replace('"', '""')

        lines = ['On Error Resume Next', 'Set sh = CreateObject("WScript.Shell")']
        for target_exe, shortcut_path, icon_path, args in items:
            if not icon_path or not os.path.exists(icon_path):
                icon_path = target_exe
            work_dir = os.path.dirname(target_exe) if os.path.dirname(target_exe) else self.install_dir
            lines.append(f'Set sc = sh.CreateShortcut("{_vbs_esc(shortcut_path)}")')
            lines.append(f'sc.TargetPath = "{_vbs_esc(target_exe)}"')
            if args:
                lines.append(f'sc.Arguments = "{_vbs_esc(args)}"')
            lines.append(f'sc.WorkingDirectory = "{_vbs_esc(work_dir)}"')
            lines.append(f'sc.IconLocation = "{_vbs_esc(icon_path)},0"')
            lines.append('sc.Save')

        vbs_path = None
        try:
            fd, vbs_path = tempfile.mkstemp(prefix='sdn_sc_', suffix='.vbs', dir=self.install_dir)
            os.close(fd)
            with open(vbs_path, 'w', encoding='utf-16') as f:
                f.write('\r\n'.join(lines) + '\r\n')
            res = subprocess.run(
                ['wscript.exe', '//nologo', '//B', vbs_path],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
                timeout=8,
            )
            if res.returncode == 0:
                return
        except Exception:
            pass
        finally:
            if vbs_path and os.path.exists(vbs_path):
                try:
                    os.remove(vbs_path)
                except Exception:
                    pass

        for target_exe, shortcut_path, icon_path, args in items:
            self._create_shortcut(target_exe, shortcut_path, icon_path, args=args or None)

    def _create_shortcut(self, target_exe, shortcut_path, icon_path=None, args=None):
        if not icon_path or not os.path.exists(icon_path):
            icon_path = target_exe

        ps_script = (
            "$WshShell = New-Object -ComObject WScript.Shell; "
            "$Shortcut = $WshShell.CreateShortcut($env:SDN_SHORTCUT_PATH); "
            "$Shortcut.TargetPath = $env:SDN_TARGET_EXE; "
            "if ($env:SDN_SHORTCUT_ARGS) { $Shortcut.Arguments = $env:SDN_SHORTCUT_ARGS }; "
            "$Shortcut.WorkingDirectory = $env:SDN_WORK_DIR; "
            "$Shortcut.IconLocation = ($env:SDN_ICON_PATH + ',0'); "
            "$Shortcut.Save()"
        )
        try:
            env = os.environ.copy()
            env["SDN_SHORTCUT_PATH"] = str(shortcut_path)
            env["SDN_TARGET_EXE"] = str(target_exe)
            env["SDN_SHORTCUT_ARGS"] = str(args or "")
            env["SDN_WORK_DIR"] = str(os.path.dirname(target_exe))
            env["SDN_ICON_PATH"] = str(icon_path)
            encoded_script = base64.b64encode(ps_script.encode('utf-16-le')).decode('ascii')
            CREATE_NO_WINDOW = 0x08000000
            subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded_script],
                capture_output=True,
                env=env,
                creationflags=CREATE_NO_WINDOW
            )
        except Exception:
            pass

    def _register_uninstall(self, target_exe, uninstaller_cmd=None):
        try:
            install_folder = os.path.dirname(target_exe)
            if uninstaller_cmd and uninstaller_cmd.lower().endswith('.exe') and os.path.exists(uninstaller_cmd):
                uninst_string = f'"{uninstaller_cmd}"'
                uninst_icon = f'"{uninstaller_cmd}",0'
            elif uninstaller_cmd and os.path.exists(uninstaller_cmd):
                uninst_string = f'wscript.exe //nologo "{uninstaller_cmd}"'
                uninst_icon = f'"{target_exe}",0'
            else:
                uninst_string = f'cmd /c rmdir /s /q "{install_folder}"'
                uninst_icon = f'"{target_exe}",0'

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AuraMedia"
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
                winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, "AuraMedia")
                winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
                winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "AuraMedia")
                winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, install_folder)
                winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, uninst_icon)
                winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, uninst_string)
                winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, 145000)
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\SDN_Downloader_Ultra")
            except OSError:
                pass
        except Exception:
            pass

    def launch_app(self):
        try:
            if self.exe_path and os.path.exists(self.exe_path):
                working_dir = os.path.dirname(self.exe_path)
                subprocess.Popen([self.exe_path], cwd=working_dir)
                if getattr(self, '_install_ext', False):
                    launch_browser_extension_prompt(self.install_dir, wait_for_sdn_server=True)
            self.close_window()
        except Exception:
            self.close_window()


def main():
    args_lower = [arg.lower() for arg in sys.argv]
    is_silent = any(flag in args_lower for flag in ('--silent', '-s', '/silent', '/verysilent'))

    if is_silent:
        log_path = None
        for arg in sys.argv:
            if arg.upper().startswith('/LOG='):
                log_path = arg.split('=', 1)[1].strip('\"\'')
        try:
            api = InstallerAPI()
            target_dir = None
            for arg in sys.argv:
                if arg.upper().startswith('/DIR='):
                    target_dir = arg.split('=', 1)[1].strip('\"\'')
                elif arg.lower().startswith('--dir='):
                    target_dir = arg.split('=', 1)[1].strip('\"\'')

            if target_dir:
                api.install_dir = target_dir
                is_inst, ver = check_dir_is_installation(target_dir)
                if is_inst:
                    api.is_update = True
                    api.existing_version = ver

            api._run_installation(create_desktop=not api.is_update)
            if log_path:
                try:
                    with open(log_path, 'a', encoding='utf-8') as lf:
                        lf.write(f"OK updated to {APP_VERSION} in {api.install_dir}\n")
                except Exception:
                    pass
            api.launch_app()
            sys.exit(0)
        except Exception as exc:
            if log_path:
                try:
                    with open(log_path, 'a', encoding='utf-8') as lf:
                        lf.write(f"ERROR: {exc}\n")
                except Exception:
                    pass
            sys.exit(1)

    api = InstallerAPI()

    # Parse interactive CLI flags (e.g., when relaunched elevated via UAC)
    opt_desktop = True
    opt_launch = True
    opt_ext = True
    for arg in sys.argv[1:]:
        low = arg.lower()
        if arg.upper().startswith('/DIR=') or low.startswith('--dir='):
            cli_dir = arg.split('=', 1)[1].strip('\"\'')
            if cli_dir:
                api.install_dir = cli_dir
                is_inst, ver = check_dir_is_installation(cli_dir)
                api.is_update = is_inst
                api.existing_version = ver
        elif low == '--autostart':
            api._autostart_pending = True
        elif low.startswith('--desktop='):
            opt_desktop = low.split('=', 1)[1] not in ('0', 'false', 'no')
        elif low.startswith('--launch='):
            opt_launch = low.split('=', 1)[1] not in ('0', 'false', 'no')
        elif low.startswith('--ext='):
            opt_ext = low.split('=', 1)[1] not in ('0', 'false', 'no')
    api._autostart_opts = (opt_desktop, opt_launch, opt_ext)

    bundle_dir = get_bundle_dir()
    html_file = os.path.join(bundle_dir, 'ui', 'installer.html')

    window_title = f"تحديث AuraMedia ({APP_VERSION})" if api.is_update else f"تثبيت AuraMedia ({APP_VERSION})"
    window = webview.create_window(
        title=window_title,
        url=html_file,
        width=680,
        height=490,
        resizable=False,
        frameless=True,
        easy_drag=False,
        background_color='#090D16',
        js_api=api
    )
    api.set_window(window)

    def _on_loaded():
        def _push_info():
            try:
                time.sleep(0.15)
                info_json = json.dumps(api.get_install_info(), ensure_ascii=False)
                window.evaluate_js(f"window.applyInstallInfo && window.applyInstallInfo({info_json});")
            except Exception:
                pass
        threading.Thread(target=_push_info, daemon=True).start()

    try:
        window.events.loaded += _on_loaded
    except Exception:
        pass
    webview.start(debug=False)


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
