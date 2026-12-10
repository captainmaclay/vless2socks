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
    'vless2socks.app_ip_guard',
    'vless2socks.openvpn',
    'vless2socks.toast_ui',
    'vless2socks.vless',
    'vless2socks.wg_clock_guard',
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
    'profiles_backup',
    'texts',
    'verify_and_notify',
    'web_api',
    # mod "apps" (mods/apps/): headless daemon, its Watcher, host IPC client, web API, texts; apps_model is
    # the host's module (root of the project) - listed here too, the mod imports it
    'apps_console',
    'apps_watcher',
    'apps_host',
    'apps_texts',
    'apps_web',
    'apps_model',
    # mod "chains" (mods/chains/): headless daemon, its Watcher, host IPC client, texts; chains_model,
    # chain_strip (the chain picture, also used by the mod "apps") and vless2socks.chain_runtime are the host's
    # modules (root / package of the project) - listed here too, the mods import them
    'chains_console',
    'chains_watcher',
    'chains_host',
    'chains_texts',
    'chains_units',              # failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C): the runner,
    'chains_failover',           # the model (root) and the front configs (package)
    'chains_model',
    'chain_strip',
    'vless2socks.chain_runtime',
    'vless2socks.chain_awg',
    'vless2socks.chain_front',
    'vless2socks.chain_speed',
    'vless2socks.dup_vps_model',   # "Дублирование через VPS": the model + udp_dup (exe --udp-dup, chains_units)
    'vless2socks.udp_dup',
    'vless2socks.udp_bridge_mux',
    'vless2socks.system_tun',
    'vless2socks.awg_backends',
    'vless2socks.awg_probe',
    'vless2socks.app_tun',
    'vless2socks.direct_probe',
    'vless2socks.ephemeral_guard',
    'vless2socks.ipc_server',
    'vless2socks.power_watcher',
    'vless2socks.session_env',
    'vless2socks.telegram_proxy',
    'vless2socks.tunnel_probe',
    'vless2socks.winroute',
    'globe_check',               # manual check by a click on a globe (08.11.2026): host, mods chains and apps
    'runpy',
]

# Web UI of the chains tab (webui_proto/, MODS_CONTRACT.md "web UI"): "vless2socks.exe --webui chains" ->
# main.run_webui -> app_window.run (pywebview window + FastAPI/uvicorn server) in its own process. The backend
# modules (webui_proto/backend/*.py, not the tests) are hidden imports found through pathex; the built SPA
# (webui_proto/frontend/dist, build.bat runs npm first) ships as data -> sys._MEIPASS/webui/dist (a webui/dist
# folder next to the exe wins). backend/data/ (sandbox copies of the user's settings) is NOT bundled.
# pywebview on Windows = WinForms + EdgeChromium (WebView2) via pythonnet: hook-webview / hook-clr /
# hook-uvicorn of pyinstaller-hooks-contrib collect the DLLs and the uvicorn submodules; the platform modules
# are imported lazily by webview.guilib, so they are listed here (pywebview docs, "Freezing").
WEBUI_BACKEND = os.path.join(root, 'webui_proto', 'backend')
WEBUI_DIST = os.path.join(root, 'webui_proto', 'frontend', 'dist')
WEBUI_PATHS = [WEBUI_BACKEND] if os.path.isdir(WEBUI_BACKEND) else []
WEBUI_IMPORTS = sorted(
    name[:-3] for name in (os.listdir(WEBUI_BACKEND) if WEBUI_PATHS else [])
    if name.endswith('.py') and not name.startswith('test_')
) + [
    'fastapi',
    'fastapi.staticfiles',
    'fastapi.responses',
    'starlette',
    'sse_starlette',
    'sse_starlette.sse',
    'uvicorn',
    'webview',
    'webview.platforms.winforms',
    'webview.platforms.edgechromium',
    'clr',
    'clr_loader',
    'pythonnet',
]
# the main window web UI: backend package main_ui (+ sandbox) and the host side host_web - both import their tab
# modules by name at run time (importlib), so every module is listed (tests excluded)
def _pkg_modules(base, pkg):
    out = []
    top = os.path.join(base, *pkg.split('.'))
    for folder, dirs, files in os.walk(top):
        dirs[:] = [d for d in dirs if d != '__pycache__']
        rel = os.path.relpath(folder, base).replace(os.sep, '.')
        for name in files:
            if name.endswith('.py') and not name.startswith('test_'):
                out.append(rel if name == '__init__.py' else f'{rel}.{name[:-3]}')
    return sorted(out)


WEBUI_IMPORTS += _pkg_modules(WEBUI_BACKEND, 'main_ui') if WEBUI_PATHS else []
WEBUI_IMPORTS += _pkg_modules(root, 'host_web')
WEBUI_DATAS = []
if os.path.isfile(os.path.join(WEBUI_DIST, 'index.html')):
    for folder, dirs, files in os.walk(WEBUI_DIST):
        rel = os.path.join('webui', 'dist', os.path.relpath(folder, WEBUI_DIST))
        for name in files:
            WEBUI_DATAS.append((os.path.join(folder, name), os.path.normpath(rel)))
else:
    print('WARNING: webui_proto/frontend/dist is not built - "--webui" will have no UI (build.bat builds it)')

a = Analysis(
    [os.path.join(root, 'gui.py')],
    pathex=[root] + MOD_PATHS + WEBUI_PATHS,
    binaries=[],
    datas=[
        (os.path.join(root, 'config.example.json'), '.'),
        (os.path.join(root, 'instances.example.json'), '.'),
        (os.path.join(root, 'settings.example.json'), '.'),
        (os.path.join(root, 'app_icon.ico'), '.'),
        (os.path.join(root, 'v2s.ico'), '.'),        # Пульт профилей: window, taskbar and tray icon (SPEC 20)
    ] + MOD_DATAS + WEBUI_DATAS,
    hiddenimports=[
        'backup_manager',
        'geo_ip',
        'settings_manager',
        'i18n',
        'main',
        'tools',
        'tools.get_xray',
        'tools.get_mihomo',
        'vless2socks.app_tun',
        'pystray',
        'PIL',
        'cryptography',
        'proxy_watcher',
        'mod_host',
        'mod_cards',
        'mod_nodes',
    ] + CORE_IMPORTS + MOD_IMPORTS + WEBUI_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', '_tkinter', 'tcl', 'tk'],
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
