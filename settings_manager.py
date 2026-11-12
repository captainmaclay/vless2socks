"""Settings manager for vlesstosocks5.

Stores persistent user preferences in settings.json:
- language ('en' by default, 'ru')
- force_port_takeover (True by default): Reclaim busy ports before starting proxy
- autostart_proxies (True by default): Start all configured proxies on app launch
- force_restart (True by default): Automatically restart proxies on crash or disconnect
- start_minimized_tray (False by default): Launch minimized in system tray
- launch_at_startup (False by default): Start together with Windows (HKCU Run entry)
- auto_reconnect (True by default): Automatically attempt to restart failed proxies
- reconnect_intervals ("10, 15, 30, 60, 120, 180, 30" by default): Retry backoff schedule
- auto_backup_enabled (False by default): Periodic background backup
- backup_interval_hours (24 by default): Backup interval in hours
- backup_dir: Folder for saving .hbak backups
- last_backup_time: Timestamp of last successful backup
- backup_password: Master encryption password
- awg_bind_interface ("" by default): AmneziaWG to its server directly via "auto-physical" / an interface alias
- app_tun_vpn_clients (absent by default): extra / replacing VPN clients of the app-TUN egress registry
  (vless2socks/app_tun.py VPN_CLIENTS; list of {name, processes, interfaces, descriptions, priority})
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from vless2socks.paths import APP_DIR

ROOT_DIR = APP_DIR
SETTINGS_FILE = ROOT_DIR / "settings.json"

DEFAULT_BACKUP_DIR = str(Path.home() / "Documents" / "VlessBackups")
DEFAULT_RECONNECT_INTERVALS = "10, 15, 30, 60, 120, 180, 30"

DEFAULT_SETTINGS: dict[str, Any] = {
    "language": "en",
    # chains of SystemProfile nodes never go through Russian / Belarusian IPs (chains_model.GEO_BLOCK_KEY, 08.11.2026)
    "sp_chain_geo_block": True,
    "force_port_takeover": True,
    "autostart_proxies": True,
    "force_restart": True,
    "start_minimized_tray": False,
    "launch_at_startup": False,
    "auto_reconnect": True,
    # server-status sweep (gui.VlessApp._start_status_sweep): one parallel sweep every N seconds, steady cadence
    "status_poll_interval_s": 5,
    "reconnect_intervals": DEFAULT_RECONNECT_INTERVALS,
    "auto_backup_enabled": False,
    "backup_interval_hours": 24,
    "backup_dir": DEFAULT_BACKUP_DIR,
    "last_backup_time": "-",
    "backup_password": "",
    "system_proxy": "127.0.0.1:1015",
    "work_proxy": "127.0.0.1:1030",
    "System_Proxy": True,
    "Work_Proxy": True,
    "restart_wsl": True,
    "restart_work_proxy": True,
    "restart_system_proxy": True,
    "wsl_watchdog_enabled": True,
    "wsl_watchdog_auto_recover": True,
    "wsl_watchdog_recover_gui": False,
    "proxy_start_port": 1080,
    # Options -> View: GUI profiles (SystemProfile) pinned above the list / groups / WorkSpace views
    "sp_pin_top": True,
    # Options -> View: Vendor C set installers (add_vendor_c_*_instance.py) put {L}_CLI / {L}_GUI / {L}_WSL_CLI
    # shortcuts on the Desktop too (SYSTEM_PROFILE_SPEC.md 5); the ink folders always get them
    "vendor_desktop_shortcuts": True,
    # WorkSpaces (workspaces.py): [{"id", "number", "name", "groups"}]
    "workspaces": [],
    # WorkSpace shown in the GUI and watched by the Watcher ("" = all proxies)
    "workspace_current": "",
    # AmneziaWG (vless2socks.amneziawg.resolve_bind_interface): WireGuard UDP to the AWG server straight through the
    # home router, past Happ / v2s-apps TUN and any VPN. "" = off (routing table, as before), "auto-physical" = the
    # real adapter of the default route (Wi-Fi / Ethernet), else an interface alias. Only direct dialing (no bridge).
    "awg_bind_interface": "",
}


def parse_reconnect_intervals(raw_val: Any) -> list[int]:
    """Parse comma-separated intervals string into list of positive integers in seconds."""
    if isinstance(raw_val, list):
        parsed = [int(x) for x in raw_val if str(x).isdigit() and int(x) > 0]
        return parsed if parsed else [10, 15, 30, 60, 120, 180, 30]
    if isinstance(raw_val, str):
        parts = [p.strip() for p in raw_val.split(",") if p.strip()]
        res = []
        for p in parts:
            try:
                v = int(p)
                if v > 0:
                    res.append(v)
            except ValueError:
                pass
        return res if res else [10, 15, 30, 60, 120, 180, 30]
    return [10, 15, 30, 60, 120, 180, 30]


#: Parsed settings.json, reused while the file is unchanged (path, mtime, size). The GUI
#: asks for settings constantly (every status check reads auto_reconnect, ...); parsing
#: the file each time cost GUI-thread time under load.
_cache: tuple[str, tuple[int, int], dict[str, Any]] | None = None


def _snapshot() -> dict[str, Any]:
    """The settings as stored now, WITHOUT a copy: callers only read it (load_settings / get_setting copy).
    Copying the whole dict per call was the cost: get_setting("language") behind every translated text deep-copied
    all of settings.json (chains, apps, ...) - ~5 ms each, hundreds of times per redraw of the Цепочки window."""
    global _cache
    path = SETTINGS_FILE
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if _cache is not None and stamp is not None and _cache[0] == str(path) and _cache[1] == stamp:
        return _cache[2]

    cfg = dict(DEFAULT_SETTINGS)
    if stamp is not None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cfg.update(data)
            _cache = (str(path), stamp, copy.deepcopy(cfg))
            return _cache[2]
        except Exception:
            pass
    return cfg


def load_settings() -> dict[str, Any]:
    """Load settings from settings.json, falling back to defaults (a copy of its own: the caller may change it)."""
    return copy.deepcopy(_snapshot())


#: os.replace onto settings.json can meet a reader holding the file open (another process: the host and a mod
#: both write it); Windows then refuses with PermissionError for a moment - retried this many times.
_REPLACE_TRIES = 6
_REPLACE_PAUSE = 0.05


def save_settings(settings: dict[str, Any]) -> None:
    """Save full settings dict to settings.json.

    Atomic: written to a temporary file next to it, then os.replace - a reader in another process (the host
    and a mod both write settings.json) sees either the old or the new file, never half of one."""
    global _cache
    path = Path(SETTINGS_FILE)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
            f.write("\n")
        for attempt in range(_REPLACE_TRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_TRIES - 1:
                    raise
                time.sleep(_REPLACE_PAUSE)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
    _cache = None


def get_setting(key: str, default: Any = None) -> Any:
    """Get single setting value (a copy of that value only, not of the whole settings)."""
    cfg = _snapshot()
    if default is not None:
        return copy.deepcopy(cfg.get(key, default))
    return copy.deepcopy(cfg.get(key, DEFAULT_SETTINGS.get(key)))


def set_setting(key: str, value: Any) -> None:
    """Update and persist a single setting value."""
    cfg = load_settings()
    cfg[key] = value
    save_settings(cfg)


def get_system_proxy_target() -> str:
    """Get configured endpoint for System_Proxy, default 127.0.0.1:1015."""
    return str(get_setting("system_proxy", "127.0.0.1:1015"))


def get_work_proxy_target() -> str:
    """Get configured endpoint for Work_Proxy, default 127.0.0.1:1030."""
    return str(get_setting("work_proxy", "127.0.0.1:1030"))


def is_system_proxy_enabled() -> bool:
    """Check if System_Proxy flag is active."""
    return bool(get_setting("System_Proxy", get_setting("system_proxy_flag", True)))


def is_work_proxy_enabled() -> bool:
    """Check if Work_Proxy flag is active."""
    return bool(get_setting("Work_Proxy", get_setting("work_proxy_flag", True)))


def get_restart_services_flags() -> dict[str, bool]:
    """Get active flags for RestartServices."""
    return {
        "wsl": bool(get_setting("restart_wsl", True)),
        "work_proxy": bool(get_setting("restart_work_proxy", True)),
        "system_proxy": bool(get_setting("restart_system_proxy", True)),
        "telegram_proxy": bool(get_setting("restart_telegram_proxy", True)),
    }


def set_restart_services_flags(
    wsl: bool,
    work_proxy: bool,
    system_proxy: bool,
    telegram_proxy: bool = True,
) -> None:
    """Persist user checkbox choices for RestartServices."""
    cfg = load_settings()
    cfg["restart_wsl"] = bool(wsl)
    cfg["restart_work_proxy"] = bool(work_proxy)
    cfg["restart_system_proxy"] = bool(system_proxy)
    cfg["restart_telegram_proxy"] = bool(telegram_proxy)
    save_settings(cfg)


DEFAULT_TELEGRAM_PROXY_PORT = 9910
#: The default before 9910; a saved value equal to it is moved to the new default once
LEGACY_TELEGRAM_PROXY_PORT = 1373


def migrate_legacy_telegram_port() -> bool:
    """One-time move of a saved 1373 (the old default) to 9910. A port the user chose
    explicitly, anything other than 1373, is kept. Returns True if it changed the setting."""
    if get_setting("telegram_proxy_port_migrated", False):
        return False
    cfg = load_settings()
    changed = False
    try:
        if int(cfg.get("telegram_proxy_port", DEFAULT_TELEGRAM_PROXY_PORT)) == LEGACY_TELEGRAM_PROXY_PORT:
            cfg["telegram_proxy_port"] = DEFAULT_TELEGRAM_PROXY_PORT
            changed = True
    except (TypeError, ValueError):
        pass
    cfg["telegram_proxy_port_migrated"] = True
    save_settings(cfg)
    return changed


def get_telegram_proxy_port() -> int:
    """Return user-configured TelegramProxy virtual socket port (default 9910)."""
    val = get_setting("telegram_proxy_port", DEFAULT_TELEGRAM_PROXY_PORT)
    try:
        p = int(val)
        if 1 <= p <= 65535:
            return p
    except Exception:
        pass
    return DEFAULT_TELEGRAM_PROXY_PORT


def set_telegram_proxy_port(port: int) -> None:
    """Persist user-configured TelegramProxy virtual socket port."""
    p = int(port)
    set_setting("telegram_proxy_port", p)


