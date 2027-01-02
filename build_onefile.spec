# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

datas = [('ui', 'ui')]
if os.path.exists('app_icon.ico'):
    datas.append(('app_icon.ico', '.'))
if os.path.exists('extension'):
    datas.append(('extension', 'extension'))
binaries = []
if os.path.exists('ffmpeg.exe'):
    binaries.append(('ffmpeg.exe', '.'))
if os.path.exists('qjs.exe'):
    binaries.append(('qjs.exe', '.'))
hiddenimports = [
    'requests', 'urllib.parse', 'urllib.request', 'urllib.error',
    'http.server', 'http.cookiejar', 'wsgiref.simple_server',
    'app_logger', 'bundle_updater', 'concurrent.futures', 'certifi', 'urllib3',
    'version',
    'optparse', 'sqlite3', 'fileinput', 'html', 'html.parser', '_markupbase', 'unicodedata',
    'yt_dlp.utils', 'yt_dlp.extractor', 'yt_dlp.postprocessor', 'yt_dlp.networking._curlcffi',
    'curl_cffi', 'curl_cffi.requests', 'cffi',
    'mutagen', 'mutagen.mp4', 'mutagen.flac', 'mutagen.oggopus', 'mutagen.oggvorbis',
]

for pkg in ('webview', 'pythonnet', 'clr_loader', 'yt_dlp', 'yt_dlp_ejs', 'mutagen', 'curl_cffi'):
    try:
        tmp_ret = collect_all(pkg)
        datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
    except Exception as e:
        print(f'Warning: collect_all({pkg}) failed: {e}')

try:
    import webview
    pyw_lib = os.path.join(os.path.dirname(webview.__file__), 'lib')
    if os.path.exists(pyw_lib):
        runtimes_dir = os.path.join(pyw_lib, 'runtimes')
        if os.path.exists(runtimes_dir):
            for platform_name in ('win-x64', 'win-x86', 'win-arm64'):
                native_dir = os.path.join(runtimes_dir, platform_name, 'native')
                if os.path.exists(native_dir):
                    datas.append((native_dir, f'{platform_name}/native'))
except Exception:
    pass

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'unittest', 'pydoc'],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='AuraMedia_Standalone',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir='.',
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app_icon.ico' if os.path.exists('app_icon.ico') else None
)
