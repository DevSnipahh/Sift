import sysconfig
packages=__import__("pathlib").Path(sysconfig.get_path("platlib"))
from PyInstaller.utils.hooks import collect_all

from pathlib import Path
webroot = Path(SPECPATH) / 'static'
datas = [(str(p), 'static') for p in webroot.iterdir() if p.suffix in ('.html', '.css', '.js', '.svg')]
datas += [(str(packages / 'cv2/data/haarcascade_frontalface_default.xml'), 'cv2/data')]
binaries = [(str(packages / 'pillow_jxl_plugin.libs/*'), 'pillow_jxl_plugin.libs')]
hiddenimports = []
tmp_ret = collect_all('resvg_py')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pillow_heif')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('pillow_jxl')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['PySide6', 'matplotlib', 'tkinter'],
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
    name='Sift',
    icon=str(webroot / 'Sift.ico'),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
