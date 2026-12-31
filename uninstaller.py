# -*- coding: utf-8 -*-
"""SDN Downloader Ultra - Uninstaller"""
import os
import sys
import time
import subprocess
import shutil
import winreg
import ctypes

def is_admin():
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False

def show_msg(text, title="AuraMedia", flags=0x40):
    ctypes.windll.user32.MessageBoxW(0, text, title, flags)

def ask_yes_no(text, title="AuraMedia"):
    # MB_YESNO = 0x04, MB_ICONQUESTION = 0x20
    res = ctypes.windll.user32.MessageBoxW(0, text, title, 0x04 | 0x20)
    return res == 6  # IDYES = 6

def _is_safe_install_dir(install_dir):
    if not install_dir or not os.path.isdir(install_dir):
        return False
    norm = os.path.normcase(os.path.abspath(install_dir)).rstrip("\\/")
    # Reject drive roots, user profile, Desktop, Downloads, Program Files, Windows, etc.
    drive, tail = os.path.splitdrive(norm)
    if not tail:
        return False
    blocked = {
        os.path.normcase(os.path.abspath(os.environ.get(k, ""))).rstrip("\\/")
        for k in ("USERPROFILE", "WINDIR", "SYSTEMROOT", "PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA", "APPDATA", "TEMP")
        if os.environ.get(k)
    }
    user_prof = os.environ.get("USERPROFILE", "")
    if user_prof:
        for sub in ("Desktop", "Downloads", "Documents", "Pictures", "Videos", "Music", "OneDrive"):
            blocked.add(os.path.normcase(os.path.abspath(os.path.join(user_prof, sub))).rstrip("\\/"))
    if norm in blocked:
        return False
    has_exe = any(os.path.isfile(os.path.join(install_dir, f)) for f in ("AuraMedia.exe", "AuraMedia_Standalone.exe", "SDN_Downloader.exe", "SDN_Downloader_Standalone.exe", "Uninstall.exe"))
    has_marker = os.path.isfile(os.path.join(install_dir, "version.json")) or norm.endswith(("auramedia", "sdn downloader ultra"))
    return has_exe and has_marker


def _shortcut_dirs():
    dirs = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            for val_name in ("Desktop", "Programs"):
                try:
                    raw, _ = winreg.QueryValueEx(key, val_name)
                    expanded = os.path.expandvars(str(raw))
                    if expanded and expanded not in dirs:
                        dirs.append(expanded)
                except OSError:
                    pass
    except OSError:
        pass
    user_profile = os.environ.get("USERPROFILE", "")
    app_data = os.environ.get("APPDATA", "")
    for d in (
        os.path.join(user_profile, "Desktop"),
        os.path.join(user_profile, "OneDrive", "Desktop"),
        os.path.join(app_data, "Microsoft", "Windows", "Start Menu", "Programs"),
    ):
        if d and d not in dirs:
            dirs.append(d)
    return dirs


def run_uninstall(install_dir, parent_pid=None, worker_path=None):
    install_dir = os.path.abspath(install_dir or "")
    if not _is_safe_install_dir(install_dir):
        show_msg("تعذر إلغاء التثبيت: المجلد المحدد لا يبدو كمجلد تثبيت AuraMedia صالح.", "تنبيه أمني", flags=0x30)
        return

    if parent_pid:
        try:
            pid_int = int(parent_pid)
            p = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", f"Wait-Process -Id {pid_int} -Timeout 5 -ErrorAction SilentlyContinue"],
                creationflags=0x08000000,
            )
            p.wait(timeout=6)
        except Exception:
            time.sleep(1)

    # 1. Kill any running instances
    for proc_img in ("AuraMedia.exe", "AuraMedia_Standalone.exe", "SDN_Downloader.exe", "SDN_Downloader_Standalone.exe"):
        subprocess.run(["taskkill", "/f", "/im", proc_img], capture_output=True, creationflags=0x08000000)
    time.sleep(0.5)

    # 2. Remove Shortcuts
    shortcut_names = [
        "AuraMedia.lnk",
        "إلغاء تثبيت AuraMedia.lnk",
        "SDN Downloader Ultra.lnk",
        "SDN.lnk",
        "إلغاء تثبيت SDN Downloader Ultra.lnk"
    ]
    for d in _shortcut_dirs():
        for s in shortcut_names:
            p = os.path.join(d, s)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass

    # 3. Remove Registry keys (HKCU, HKLM, WOW6432Node)
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for subkey in (
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall\AuraMedia",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\AuraMedia",
            r"Software\Microsoft\Windows\CurrentVersion\Uninstall\SDN_Downloader_Ultra",
            r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\SDN_Downloader_Ultra",
        ):
            try:
                winreg.DeleteKey(hive, subkey)
            except Exception:
                pass

    # 4. Safely remove installation files in Python, then schedule folder/worker cleanup via PowerShell (no shell=True!)
    for entry in os.listdir(install_dir):
        full = os.path.join(install_dir, entry)
        try:
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full, ignore_errors=True)
            else:
                os.remove(full)
        except Exception:
            pass

    ps_env = os.environ.copy()
    ps_env["SDN_CLEAN_DIR"] = install_dir
    ps_env["SDN_CLEAN_WORKER"] = worker_path or ""
    ps_cleanup = (
        "Start-Sleep -Seconds 2; "
        "if ($env:SDN_CLEAN_DIR -and (Test-Path -LiteralPath $env:SDN_CLEAN_DIR)) { Remove-Item -LiteralPath $env:SDN_CLEAN_DIR -Recurse -Force -ErrorAction SilentlyContinue }; "
        "if ($env:SDN_CLEAN_WORKER -and (Test-Path -LiteralPath $env:SDN_CLEAN_WORKER)) { Remove-Item -LiteralPath $env:SDN_CLEAN_WORKER -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cleanup],
        env=ps_env,
        creationflags=0x08000000,
    )

    show_msg("تمت إزالة ملفات AuraMedia وجدولة التنظيف النهائي للمجلد.", "اكتمل إلغاء التثبيت")

def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        target_dir = sys.argv[2] if len(sys.argv) > 2 else ""
        parent_pid = int(sys.argv[3]) if len(sys.argv) > 3 and sys.argv[3].isdigit() else None
        worker_exe = os.path.abspath(sys.argv[0]) if getattr(sys, "frozen", False) else None
        run_uninstall(target_dir, parent_pid, worker_exe)
        sys.exit(0)

    # Normal user launch: confirm uninstall
    if not ask_yes_no("هل أنت متأكد من رغبتك في إلغاء تثبيت برنامج AuraMedia بالكامل؟", "تأكيد إلغاء التثبيت"):
        sys.exit(0)

    # Copy self to a unique temp path and launch worker so that install directory files can be removed
    my_exe = os.path.abspath(sys.argv[0])
    install_dir = os.path.dirname(my_exe)

    temp_uninst = os.path.join(os.environ.get("TEMP", os.path.expanduser("~")), f"sdn_uninstaller_{os.getpid()}.exe")
    try:
        shutil.copy2(my_exe, temp_uninst)
        subprocess.Popen([temp_uninst, "--worker", install_dir, str(os.getpid())])
    except Exception:
        show_msg("تعذر تجهيز ملف إلغاء التثبيت المؤقت. أغلق التطبيق وأعد المحاولة.", "خطأ", flags=0x10)
        sys.exit(1)

if __name__ == "__main__":
    main()
