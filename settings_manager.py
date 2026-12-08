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

import contextlib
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

AWG_ENGINE_KEY = "awg_engine"
AWG_BIND_KEY = "awg_bind_interface"
TUN_ALLOW_TETHERING_KEY = "tun_allow_tethering_adapters"
AWG_ENGINES: tuple[str, ...] = ("auto", "mihomo", "xray-native", "awg-wireproxy")


def normalize_awg_engine(value: Any) -> str:
    """Return a valid AmneziaWG engine id or 'auto'."""
    s = str(value or "").strip().lower()
    return s if s in AWG_ENGINES else "auto"

DEFAULT_SETTINGS: dict[str, Any] = {
    "language": "en",
    # chains of SystemProfile nodes never go through Russian / Belarusian IPs (chains_model.GEO_BLOCK_KEY, 08.11.2026)
    "sp_chain_geo_block": True,
    "force_port_takeover": True,
    "autostart_proxies": True,
    "force_restart": True,
    "start_minimized_tray": False,
    # the web view of the main window opens by default (host_web/launch.py wants_web, 15.11.2026)
    "webui_default": True,
    # Моды -> ⚙: the host keeps the enabled service mods up - starts the ones not answering (mod_host.ServiceWatch,
    # WATCHDOG_KEY, 16.11.2026); off - no restarts
    "mods_watchdog": True,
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
    # AmneziaWG (vless2socks.amneziawg.resolve_bind_interface / awg_backends):
    # - awg_engine: "auto" (default) | "mihomo" | "xray-native" | "awg-wireproxy"
    # - awg_bind_interface: WireGuard UDP to the AWG server straight through the home router, past Happ / v2s-apps TUN
    #   and any VPN. "" = off (routing table, or auto-physical when System TUN bypass applies), "auto-physical" = the
    #   real adapter of the default route (Wi-Fi / Ethernet), else an interface alias. Only direct dialing (no bridge).
    AWG_ENGINE_KEY: "auto",
    AWG_BIND_KEY: "",
    # System TUN & AWG: allow non-VPN virtual tethering adapters (PdaNet / USB RNDIS) with a 0.0.0.0/0 route
    # as a fallback when no strict hardware (Wi-Fi / Ethernet) adapter is up.
    TUN_ALLOW_TETHERING_KEY: False,
    # Lean startup (chains_model.lean_reserve, SYSTEM_PROFILE_SPEC.md 27.7, 16.11.2026): with Auto-Rotation the
    # Watcher starts / keeps up of the chain pools only the bridges and hops the chains use now plus
    # "chains_bridge_reserve" spare candidates per chain; the chains mod starts more on demand. False - every pool
    # and favorites set member, as before
    "lean_startup": True,
    "chains_bridge_reserve": 1,
    # extra startup reserve (auto_rotation.EXTRA_KEY, 16.11.2026): proxies started at program start beyond the
    # Auto-Rotation model (N VLESS + M AmneziaWG), the next best by the rotation ranking; 0 - none
    "startup_extra_reserve": 0,
    # "Главный ∥ мост" (chains_model.parallel_main_default, 17.11.2026): the mode of the service On-Bridge chains
    # without their own "parallel_main" (an explicit true / false of a chain wins)
    "parallel_main_default": False,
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

#: 18.11.2026 (CPU of the GUI): one stat of settings.json per read-only request instead of one per get_setting.
#: py-spy on the live GUI: NODE_LIST stat-ed settings.json ~6 times per node (workspaces, groups, On-Bridge chains,
#: chain names) - ~10% of the process. Inside read_scope() the first stamp of the thread is reused; any
#: save_settings of this process (any thread) bumps _save_gen and so drops it at once. Outside a scope (the mods,
#: everything else) nothing changes: every call stats the file as before.
_scope = threading.local()
_save_gen = 0


@contextlib.contextmanager
def read_scope():
    """Reuse one stamp of settings.json for the reads of this thread inside the block (nested blocks share the
    outer one). Only for short read-only work (one IPC reply): a write of ANOTHER process that lands during the
    block is seen by the next block, i.e. by the next request; writes of this process are seen at once."""
    depth = getattr(_scope, "depth", 0)
    _scope.depth = depth + 1
    try:
        yield
    finally:
        _scope.depth = depth
        if depth == 0:
            _scope.memo = None


def file_stamp() -> tuple[str, int, int] | None:
    """(path, mtime_ns, size) of settings.json now, None when it cannot be stat-ed (inside read_scope: the stamp
    taken at the first call of the block, while this process saved nothing since)."""
    path = SETTINGS_FILE
    key = str(path)
    in_scope = getattr(_scope, "depth", 0) > 0
    if in_scope:
        memo = getattr(_scope, "memo", None)
        if memo is not None and memo[0] == _save_gen and memo[1] == key:
            return memo[2]
    gen = _save_gen
    try:
        st = Path(path).stat()
        stamp: tuple[str, int, int] | None = (key, st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    if in_scope:
        _scope.memo = (gen, key, stamp)
    return stamp


def _snapshot() -> dict[str, Any]:
    """The settings as stored now, WITHOUT a copy: callers only read it (load_settings / get_setting copy).
    Copying the whole dict per call was the cost: get_setting("language") behind every translated text deep-copied
    all of settings.json (chains, apps, ...) - ~5 ms each, hundreds of times per redraw of the Цепочки window."""
    global _cache
    path = SETTINGS_FILE
    # 18.11.2026: the stamp through file_stamp() (one stat per read_scope block, see above); same (mtime, size)
    fs = file_stamp()
    stamp = (fs[1], fs[2]) if fs is not None else None
    if _cache is not None and stamp is not None and _cache[0] == str(path) and _cache[1] == stamp:
        return _cache[2]

    cfg = dict(DEFAULT_SETTINGS)
    if stamp is not None:
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    cfg.update(data)
            # the keys really present in the file (set_setting's skip must not count a default as stored)
            _cache = (str(path), stamp, copy.deepcopy(cfg), frozenset(data) if isinstance(data, dict) else frozenset())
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
    global _cache, _save_gen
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
    _save_gen += 1          # 18.11.2026: drops the stamp memo of every read_scope (file_stamp)


def get_setting(key: str, default: Any = None) -> Any:
    """Get single setting value (a copy of that value only, not of the whole settings)."""
    cfg = _snapshot()
    if key == "app_tun_vpn_clients":
        return _app_tun_clients(cfg, default)
    if default is not None:
        return copy.deepcopy(cfg.get(key, default))
    return copy.deepcopy(cfg.get(key, DEFAULT_SETTINGS.get(key)))


def _app_tun_clients(cfg: dict[str, Any], default: Any = None) -> Any:
    """"app_tun_vpn_clients" + (System TUN on) its adapter as the VPN client of the highest priority: the app-TUN
    (v2s-apps) then leaves through v2s-system, i.e. through the main node, not past it (app_tun.choose_egress)."""
    raw = cfg.get("app_tun_vpn_clients", default)
    st = normalize_system_tun(cfg.get(SYSTEM_TUN_KEY))
    if not st["enabled"]:
        return copy.deepcopy(raw)
    items = [x for x in (raw if isinstance(raw, list) else []) if not (
        isinstance(x, dict) and str(x.get("name") or "") == SYSTEM_TUN_CLIENT)]
    items.append({"name": SYSTEM_TUN_CLIENT, "processes": [], "interfaces": [st["tun_name"]],
                  "descriptions": [], "priority": 1})
    return copy.deepcopy(items)


def set_setting(key: str, value: Any) -> None:
    """Update and persist a single setting value. 19.11.2026 (CPU / disk): a value equal to the stored one is not
    written again (settings.json is rewritten whole; callers set the same flag on every tick / click)."""
    snap = _snapshot()
    stored = _cache[3] if _cache is not None and _cache[2] is snap else frozenset()
    if key in stored and file_stamp() is not None:
        try:
            if snap[key] == value and type(snap[key]) is type(value):
                return
        except Exception:
            pass
    cfg = copy.deepcopy(snap)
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




# ── System TUN / the main node (build/system_tun_brief.md, decision of the user 16.11.2026) ──
#: settings.json "system_tun": {"enabled", "port", "tun_name"}. `port` - the service socket of the main node (the
#: front of the chain service="system_tun": SOCKS5 + UDP on 127.0.0.1:<port>, HTTP on port + 10000 as every chain);
#: reserved for the main node: no proxy / chain / bridge / TelegramProxy may take it (reserved_service_ports).
SYSTEM_TUN_KEY = "system_tun"
SYSTEM_TUN_2_KEY = "system_tun_2"
SYSTEM_TUN_MODES: tuple[str, ...] = (
    "manual",
    "dual_awg",
    "triple_vless_plus_awg",
    "triple_vless_awg",
    "triple_awg_awg",
    "dual_awg_dual_awg",
)
_SYSTEM_TUN_MODE_ALIASES: dict[str, str] = {
    "2awg": "dual_awg",
    "2xawg": "dual_awg",
    "triple_awg": "dual_awg",
    "3awg": "dual_awg",
    "3xawg": "dual_awg",
    "via_reserve": "dual_awg",
    "via_reserves": "dual_awg",
    "reserve_dual_awg": "dual_awg",
    "3vless+awg": "triple_vless_plus_awg",
    "3vless+1awg": "triple_vless_plus_awg",
    "3vless_plus_awg": "triple_vless_plus_awg",
    "triple_vless_plus_awg": "triple_vless_plus_awg",
}
DEFAULT_SYSTEM_TUN_MODE = "dual_awg"
DEFAULT_SYSTEM_TUN_PORT = 1888
DEFAULT_SYSTEM_TUN_PORT2 = 1889
DEFAULT_SYSTEM_TUN_NAME = "v2s-system"
SYSTEM_TUN_PORT_MIN = 1024
#: the chain front also listens on port + 10000 (HTTP), so the SOCKS port is at most 65535 - 10000
SYSTEM_TUN_PORT_MAX = 65535 - 10000
SERVICE_HTTP_OFFSET = 10000
#: the VPN client name of the System TUN adapter for app_tun.vpn_clients (get_setting "app_tun_vpn_clients")
SYSTEM_TUN_CLIENT = "vless2socks System TUN"
DEFAULT_SETTINGS[SYSTEM_TUN_KEY] = {
    "enabled": False,
    "port": DEFAULT_SYSTEM_TUN_PORT,
    "tun_name": DEFAULT_SYSTEM_TUN_NAME,
    "main2_enabled": False,
    "port2": DEFAULT_SYSTEM_TUN_PORT2,
    "tun_slot": 1,
    "chains_slot": 1,
    "mode": DEFAULT_SYSTEM_TUN_MODE,
    "entry_sets": [],
    "exit_sets": [],
    "mode2": DEFAULT_SYSTEM_TUN_MODE,
    "entry_sets2": [],
    "exit_sets2": [],
}


def _port_or(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        p = int(value)
    except (TypeError, ValueError):
        return default
    return p if SYSTEM_TUN_PORT_MIN <= p <= SYSTEM_TUN_PORT_MAX else default


def _tun_name_or(value: Any) -> str:
    name = str(value or "").strip()
    ok = name and len(name) <= 32 and all(ch.isalnum() or ch in "-_." for ch in name)
    return name if ok else DEFAULT_SYSTEM_TUN_NAME


def _bump_port2(port: int) -> int:
    cand = port + 1
    if SYSTEM_TUN_PORT_MIN <= cand <= SYSTEM_TUN_PORT_MAX:
        return cand
    return DEFAULT_SYSTEM_TUN_PORT2 if DEFAULT_SYSTEM_TUN_PORT2 != port else port - 1


def _system_tun_mode_or(value: Any) -> str:
    s = str(value or "").strip().lower()
    s = _SYSTEM_TUN_MODE_ALIASES.get(s, s)
    return s if s in SYSTEM_TUN_MODES else DEFAULT_SYSTEM_TUN_MODE


def _clean_str_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            s = item.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def normalize_system_tun(raw: Any) -> dict[str, Any]:
    """Any stored value -> normalized system_tun dict with slot 1 & slot 2 fields (defaults for anything broken)."""
    raw = raw if isinstance(raw, dict) else {}
    port = _port_or(raw.get("port"), DEFAULT_SYSTEM_TUN_PORT)
    main2_enabled = raw.get("main2_enabled") is True
    port2 = _port_or(raw.get("port2"), DEFAULT_SYSTEM_TUN_PORT2)
    if port2 == port:
        port2 = _bump_port2(port)
    raw_tun_slot = raw.get("tun_slot")
    raw_chains_slot = raw.get("chains_slot")
    tun_slot = 2 if (main2_enabled and not isinstance(raw_tun_slot, bool) and raw_tun_slot == 2) else 1
    chains_slot = 2 if (main2_enabled and not isinstance(raw_chains_slot, bool) and raw_chains_slot == 2) else 1
    return {
        "enabled": raw.get("enabled") is True,
        "port": port,
        "tun_name": _tun_name_or(raw.get("tun_name")),
        "main2_enabled": main2_enabled,
        "port2": port2,
        "tun_slot": tun_slot,
        "chains_slot": chains_slot,
        "mode": _system_tun_mode_or(raw.get("mode")),
        "entry_sets": _clean_str_list(raw.get("entry_sets")),
        "exit_sets": _clean_str_list(raw.get("exit_sets")),
        "mode2": _system_tun_mode_or(raw.get("mode2")),
        "entry_sets2": _clean_str_list(raw.get("entry_sets2")),
        "exit_sets2": _clean_str_list(raw.get("exit_sets2")),
    }


def get_system_tun() -> dict[str, Any]:
    """The System TUN setting, normalized (off by default)."""
    return normalize_system_tun(_snapshot().get(SYSTEM_TUN_KEY))


def system_tun_enabled() -> bool:
    return bool(get_system_tun()["enabled"])


def _hostport_port(value: Any) -> int:
    try:
        return int(str(value or "").rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0


def _instances_ports() -> set[int]:
    """SOCKS ports of every proxy of instances.json (their HTTP port is SOCKS + 10000)."""
    out: set[int] = set()
    try:
        with open(ROOT_DIR / "instances.json", "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return out
    items = data if isinstance(data, list) else (data.get("instances") if isinstance(data, dict) else None)
    for cfg in items or []:
        if isinstance(cfg, dict):
            p = _hostport_port(cfg.get("listen"))
            if p:
                out.add(p)
    return out


def reserved_service_ports(settings: dict[str, Any] | None = None) -> set[int]:
    """Ports no proxy / chain / bridge may take: the socket of the main node (SOCKS and its HTTP port), whether the
    option is on or off (the port stays the main node's), plus slot 2's ports while main2_enabled is True. The
    allocators of proxies (subscriptions.allocate_ports), chains and bridge ports (chains_model.allocate_port /
    allocate_bridge_port) skip them."""
    cfg = settings if settings is not None else _snapshot()
    st = normalize_system_tun(cfg.get(SYSTEM_TUN_KEY))
    out = {st["port"], st["port"] + SERVICE_HTTP_OFFSET}
    if st["main2_enabled"]:
        out.update({st["port2"], st["port2"] + SERVICE_HTTP_OFFSET})
    return out


def system_tun_port_problem(port: Any, *, node_ports: Any = None, chains: Any = None,
                            settings: dict[str, Any] | None = None, is_free: Any = None,
                            current: int | None = None, slot: int = 1) -> str:
    """Why `port` cannot be the socket of the main node ("" - it can). Checked like the other service ports:
    the range, TelegramProxy, System / Work Proxy, every proxy (SOCKS and HTTP = +10000), every chain front and
    bridge port (except the main node chain of the same slot itself), and - unless it is the port in use now
    (`current`) - that the port and its HTTP port are free right now (`is_free(port) -> bool`; None - not checked).
    `node_ports` - the SOCKS ports of the proxies (None: instances.json); `chains` - settings "chains" (None: the
    settings)."""
    txt = f"Введите порт {SYSTEM_TUN_PORT_MIN}–{SYSTEM_TUN_PORT_MAX}"
    if isinstance(port, bool):
        return txt
    try:
        p = int(port)
    except (TypeError, ValueError):
        return txt
    if not SYSTEM_TUN_PORT_MIN <= p <= SYSTEM_TUN_PORT_MAX:
        return txt
    cfg = settings if settings is not None else _snapshot()
    pair = {p, p + SERVICE_HTTP_OFFSET}
    tg = cfg.get("telegram_proxy_port", DEFAULT_TELEGRAM_PROXY_PORT)
    try:
        if int(tg) in pair:
            return f"Порт {int(tg)} занят TelegramProxy"
    except (TypeError, ValueError):
        pass
    for key, title in (("system_proxy", "System Proxy"), ("work_proxy", "Work Proxy")):
        sp = _hostport_port(cfg.get(key))
        if sp and sp in pair:
            return f"Порт {sp} занят {title}"
    for np in (_instances_ports() if node_ports is None else node_ports) or ():
        try:
            np = int(np)
        except (TypeError, ValueError):
            continue
        if np and pair & {np, np + SERVICE_HTTP_OFFSET}:
            return f"Порт {p} занят прокси :{np}"
    raw = cfg.get("chains") if chains is None else chains
    own_service = SYSTEM_TUN_2_KEY if int(slot or 1) == 2 else SYSTEM_TUN_KEY
    st_now = normalize_system_tun(cfg.get(SYSTEM_TUN_KEY))
    for c in (raw.get("chains") if isinstance(raw, dict) else None) or []:
        if not isinstance(c, dict):
            continue
        svc = c.get("service")
        if svc == own_service:
            continue
        if svc == SYSTEM_TUN_2_KEY and not st_now["main2_enabled"]:
            continue
        name = str(c.get("name") or c.get("id") or "")
        try:
            cp = int(c.get("port") or 0)
            bp = int(c.get("bridge_port") or 0)
        except (TypeError, ValueError):
            continue
        if svc in (SYSTEM_TUN_KEY, SYSTEM_TUN_2_KEY) and current is not None and cp == int(current):
            continue
        if cp and pair & {cp, cp + SERVICE_HTTP_OFFSET}:
            return f"Порт {p} занят цепочкой {name}"
        if bp and bp in pair:
            return f"Порт {p} занят мостом цепочки {name}"
    if is_free is not None and p != current:
        for q in sorted(pair):
            try:
                free = bool(is_free(q))
            except Exception:
                free = False
            if not free:
                return f"Порт {q} занят"
    return ""


def set_system_tun(enabled: Any = None, port: Any = None, tun_name: Any = None,
                   main2_enabled: Any = None, port2: Any = None, tun_slot: Any = None,
                   chains_slot: Any = None, mode: Any = None, entry_sets: Any = None,
                   exit_sets: Any = None, mode2: Any = None, entry_sets2: Any = None,
                   exit_sets2: Any = None, *, is_free: Any = None, node_ports: Any = None) -> dict[str, Any]:
    """Change the System TUN setting (only the given fields); new ports and slots are validated
    (ValueError with the reason in Russian). Returns the stored setting."""
    cfg = load_settings()
    cur = normalize_system_tun(cfg.get(SYSTEM_TUN_KEY))
    new = dict(cur)
    if enabled is not None:
        if not isinstance(enabled, bool):
            raise ValueError("enabled: нужно true/false")
        new["enabled"] = enabled
    if main2_enabled is not None:
        if not isinstance(main2_enabled, bool):
            raise ValueError("main2_enabled: нужно true/false")
        new["main2_enabled"] = main2_enabled
        if not main2_enabled:
            new["tun_slot"] = 1
            new["chains_slot"] = 1
    if port is not None:
        if isinstance(port, bool):
            raise ValueError(f"Введите порт {SYSTEM_TUN_PORT_MIN}–{SYSTEM_TUN_PORT_MAX}")
        try:
            p1 = int(port)
        except (TypeError, ValueError):
            raise ValueError(f"Введите порт {SYSTEM_TUN_PORT_MIN}–{SYSTEM_TUN_PORT_MAX}")
        if new["main2_enabled"] and port2 is None and p1 == int(new["port2"]):
            raise ValueError("Порт Главного узла 2 совпадает с портом Главного узла 1")
        why = system_tun_port_problem(port, node_ports=node_ports, settings=cfg, is_free=is_free,
                                      current=cur["port"], slot=1)
        if why:
            raise ValueError(why)
        new["port"] = p1
    if port2 is not None:
        if isinstance(port2, bool):
            raise ValueError(f"Введите порт {SYSTEM_TUN_PORT_MIN}–{SYSTEM_TUN_PORT_MAX}")
        try:
            p2 = int(port2)
        except (TypeError, ValueError):
            raise ValueError(f"Введите порт {SYSTEM_TUN_PORT_MIN}–{SYSTEM_TUN_PORT_MAX}")
        if p2 == int(new["port"]):
            raise ValueError("Порт Главного узла 2 совпадает с портом Главного узла 1")
        why = system_tun_port_problem(port2, node_ports=node_ports, settings=cfg, is_free=is_free,
                                      current=cur["port2"], slot=2)
        if why:
            raise ValueError(why)
        new["port2"] = p2
    if int(new["port2"]) == int(new["port"]):
        if new["main2_enabled"]:
            raise ValueError("Порт Главного узла 2 совпадает с портом Главного узла 1")
        new["port2"] = _bump_port2(int(new["port"]))
    if tun_name is not None:
        name = str(tun_name or "").strip()
        if _tun_name_or(name) != name:
            raise ValueError("Имя адаптера: латиница, цифры, - _ . (до 32 символов)")
        new["tun_name"] = name
    if tun_slot is not None:
        if isinstance(tun_slot, bool) or tun_slot not in (1, 2):
            raise ValueError("tun_slot: нужно 1 или 2")
        if tun_slot == 2 and not new["main2_enabled"]:
            raise ValueError("Сначала включите Главный узел 2")
        new["tun_slot"] = int(tun_slot)
    if chains_slot is not None:
        if isinstance(chains_slot, bool) or chains_slot not in (1, 2):
            raise ValueError("chains_slot: нужно 1 или 2")
        if chains_slot == 2 and not new["main2_enabled"]:
            raise ValueError("Сначала включите Главный узел 2")
        new["chains_slot"] = int(chains_slot)
    for key, val in (("mode", mode), ("mode2", mode2)):
        if val is not None:
            if not isinstance(val, str):
                raise ValueError(f"{key}: допустимые режимы: {', '.join(SYSTEM_TUN_MODES)}")
            clean_mode = val.strip().lower()
            clean_mode = _SYSTEM_TUN_MODE_ALIASES.get(clean_mode, clean_mode)
            if clean_mode not in SYSTEM_TUN_MODES:
                raise ValueError(f"{key}: допустимые режимы: {', '.join(SYSTEM_TUN_MODES)}")
            new[key] = clean_mode
    for key, val in (("entry_sets", entry_sets), ("exit_sets", exit_sets),
                     ("entry_sets2", entry_sets2), ("exit_sets2", exit_sets2)):
        if val is not None:
            if not isinstance(val, (list, tuple)) or any(not isinstance(x, str) for x in val):
                raise ValueError(f"{key}: нужен список строк")
            new[key] = _clean_str_list(val)
    cfg[SYSTEM_TUN_KEY] = new
    save_settings(cfg)
    return new
