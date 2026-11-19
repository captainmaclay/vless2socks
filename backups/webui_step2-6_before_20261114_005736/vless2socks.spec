# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for vless2socks standalone single-file GUI; xray goes in bin/ next to the exe."""

import os
import sys

block_cipher = None
root = os.path.dirname(os.path.abspath(SPEC))

CORE_IMPORTS = [
    'vless2socks',
    'vless2socks.backend',
    'vless2socks.config',
    'vless2socks.doctor',
    'vless2socks.ipcheck',
    'vless2socks.logging_setup',
    'vless2socks.noconsole',
    'vless2socks.paths',
    'vless2socks.protocol',
    'vless2socks.relay',
    'vless2socks.selftest',
    'vless2socks.socks5',
    'vless2socks.socks_client',
    'vless2socks.transport',
    'vless2socks.url',
    'vless2socks.amneziawg',
    'vless2socks.vless',
    'vless2socks.xray',
    'vless2socks.xray.binary',
    'vless2socks.xray.config_builder',
    'vless2socks.xray.runner',
]

# Mods (MODS_CONTRACT.md): mods/<id>/ ships inside the exe as data (sys._MEIPASS/mods, found by
# mod_host.mods_dirs()); a mods/ folder next to the exe is searched first and wins for the same id.
# "vless2socks.exe --mod <id>" runs the mod's main.py via runpy. The host never imports mod code, so the
# modules a mod imports must be bundled here as hidden imports, found through pathex.
MODS_DIR = os.path.join(root, 'mods')
MOD_DATAS = []
MOD_PATHS = []
if os.path.isdir(MODS_DIR):
    for mod_id in sorted(os.listdir(MODS_DIR)):
        mod_root = os.path.join(MODS_DIR, mod_id)
        if not os.path.isfile(os.path.join(mod_root, 'manifest.json')):
            continue
        MOD_PATHS.append(mod_root)
        for folder, dirs, files in os.walk(mod_root):
            dirs[:] = [d for d in dirs if d != '__pycache__' and not d.startswith('.')]
            rel = os.path.relpath(folder, root)
            for name in files:
                if not name.endswith(('.pyc', '.pyo')):
                    MOD_DATAS.append((os.path.join(folder, name), rel))
MOD_IMPORTS = [
    'profiles_console',          # mod "profiles" (mods/profiles/profiles_console.py), imported by its main.py
    # mod "profiles": modules moved out of the host in stage 4 (MODS_STAGE4_PLAN.md) + the mod's own modules
    'system_profiles',
    'profile_tails',
    'profile_delete',
    'vendor_c_accounts',
    'claude_accounts',
    'wsl_gui_update',
    'cards',
    'store',
    'host_api',
    'node_tags',
    'dialogs',
    'texts',
    # mod "apps" (mods/apps/): the window, its Watcher, the proxy picker, host IPC client, texts; apps_model is
    # the host's module (root of the project) - listed here too, the mod imports it
    'apps_console',
    'apps_watcher',
    'apps_picker',
    'apps_host',
    'apps_texts',
    'apps_model',
    # mod "chains" (mods/chains/): the window, its Watcher, the hop picker, host IPC client, texts; chains_model,
    # chain_strip (the chain picture, also used by the mod "apps") and vless2socks.chain_runtime are the host's
    # modules (root / package of the project) - listed here too, the mods import them
    'chains_console',
    'chains_watcher',
    'chains_host',
    'chains_picker',
    'chains_texts',
    'chains_units',              # failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C): the runner, the window rows,
    'chains_subs_ui',            # the model (root) and the front configs (package)
    'chains_failover',
    'chains_model',
    'chain_strip',
    'vless2socks.chain_runtime',
    'vless2socks.chain_awg',
    'vless2socks.chain_front',
    'globe_check',               # manual check by a click on a globe (08.11.2026): host, mods chains and apps
    'runpy',
]

a = Analysis(
    [os.path.join(root, 'gui.py')],
    pathex=[root] + MOD_PATHS,
    binaries=[],
    datas=[
        (os.path.join(root, 'config.example.json'), '.'),
        (os.path.join(root, 'instances.example.json'), '.'),
        (os.path.join(root, 'settings.example.json'), '.'),
        (os.path.join(root, 'app_icon.ico'), '.'),
        (os.path.join(root, 'v2s.ico'), '.'),        # Пульт профилей: window, taskbar and tray icon (SPEC 20)
    ] + MOD_DATAS,
    hiddenimports=[
        'backup_manager',
        'geo_ip',
        'settings_manager',
        'i18n',
        'tray_widget',
        'main',
        'tools',
        'tools.get_xray',
        'tools.get_mihomo',
        'vless2socks.app_tun',
        'pystray',
        'PIL',
        'cryptography',
        'macui',
        'proxy_watcher',
        'mod_host',
        'mod_cards',
        'mod_nodes',
    ] + CORE_IMPORTS + MOD_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='vless2socks',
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
    icon=os.path.join(root, 'app_icon.ico') if os.path.exists(os.path.join(root, 'app_icon.ico')) else None,
)
