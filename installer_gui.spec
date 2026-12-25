# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

datas = [
    ('ui', 'ui'),
]
if os.path.exists('locales'):
    datas.append(('locales', 'locales'))
if os.path.exists('assets/config'):
    datas.append(('assets/config', 'config'))
if os.path.exists('assets/_internal'):
    datas.append(('assets/_internal', '_internal'))
if os.path.exists('app_icon.ico'):
    datas.append(('app_icon.ico', '.'))
if os.path.exists('dist/SDN_Downloader_Standalone.exe'):
    datas.append(('dist/SDN_Downloader_Standalone.exe', '.'))
if os.path.exists('dist/Uninstall.exe'):
    datas.append(('dist/Uninstall.exe', '.'))
# Note: ffmpeg.exe is already bundled inside SDN_Downloader_Standalone.exe (sys._MEIPASS),
# so skipping a duplicate copy here cuts setup size in half and doubles extraction speed.
if os.path.exists('docs'):
    datas.append(('docs', 'docs'))
if os.path.exists('extension'):
    datas.append(('extension', 'extension'))
if os.path.exists('README.md'):
    datas.append(('README.md', 'docs'))
if os.path.exists('LICENSE'):
    datas.append(('LICENSE', 'docs'))
if os.path.exists('THIRD_PARTY_NOTICES.md'):
    datas.append(('THIRD_PARTY_NOTICES.md', 'docs'))

binaries = []
hiddenimports = ['webview', 'version']

for pkg in ('webview', 'pythonnet', 'clr_loader'):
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
    ['installer_gui.py'],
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
    name='SDN_Downloader_Setup',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='app_icon.ico' if os.path.exists('app_icon.ico') else None
)
