# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all, collect_data_files

rf_datas, rf_binaries, rf_hidden = collect_all('rapidfuzz')
occ_datas, occ_binaries, occ_hidden = collect_all('opencc')

datas = collect_data_files('qtawesome') + rf_datas + occ_datas + [('assets', 'assets')]
binaries = rf_binaries + occ_binaries
hiddenimports = list(dict.fromkeys(
    ['qtawesome', 'qtpy', 'yt_dlp', 'PyQt6.QtMultimedia', 'difflib', 'rapidfuzz', 'rapidfuzz.fuzz', 'opencc']
    + rf_hidden
    + occ_hidden
))

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='LyricNow',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/app_icon.ico'],
    version='version_info.txt',
    manifest='LyricNow.manifest',
)
