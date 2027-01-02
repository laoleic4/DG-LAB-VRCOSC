# -*- mode: python ; coding: utf-8 -*-

import os
import ssl
from pathlib import Path

# Include the SSL runtime data if this Python distribution requires it.
ssl_aux = Path(ssl.__file__).with_name("codex-rejected-cas.pem")

# 获取项目根目录
project_root = os.path.dirname(os.path.abspath(SPEC))
build_metadata = os.path.join(project_root, 'src', 'build-info.json')
if not os.path.isfile(build_metadata):
    raise FileNotFoundError('Run generate_version.ps1 before building the executable.')

a = Analysis(
    ['src/app.py'],
    pathex=[os.path.join(project_root, 'src')],
    binaries=[],
    datas=([(str(ssl_aux), ".")] if ssl_aux.is_file() else []) + [
        # Keep build identity inside the executable as well as beside it in the ZIP.
        (build_metadata, '.'),
        (os.path.join(project_root, 'src', 'resources', 'install_update.ps1'), 'resources'),
        # 添加翻译文件
        (os.path.join(project_root, 'src', 'locales', 'zh.yml'), 'locales'),
        (os.path.join(project_root, 'src', 'locales', 'en.yml'), 'locales'),
        (os.path.join(project_root, 'src', 'locales', 'ja.yml'), 'locales'),
        # 添加图标文件
        (os.path.join(project_root, 'docs', 'images', 'fish-cake.ico'), 'docs/images'),
    ],
    hiddenimports=[
        'websockets.asyncio.client',
        # bleak 的后端在运行时按平台动态导入，PyInstaller 无法静态发现
        'bleak',
        'bleak.backends.characteristic',
        'bleak.backends.scanner',
        'bleak.backends.client',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pydglab_ws', 'PyQt5', 'PyQt6', 'PySide2'],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='DG-LAB-VRCOSC',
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
    icon=os.path.join(project_root, 'docs', 'images', 'fish-cake.ico'),
)
