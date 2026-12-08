#!/usr/bin/env python3
"""vless2socks — Professional Multi-Proxy GUI Manager.

Features:
- Main Overview Dashboard with real-time status and detected country flags
- Unlimited SOCKS5 proxy instances with 10-per-page pagination
- IP Geo-location & Country Zone detection on every page and in overview
- Hidden VLESS URL field with eye toggle (👁️ / 🙈) and copy button (📋)
- Options tab: Force Port Takeover, Auto-start on launch, Start minimized to tray
- Bilingual Localization (English by default, Russian toggle with original phrasing)
- AES-256-GCM Encrypted Backup (.hbak) with Master Password and SHA-256 fingerprint
- Danger Zone / Factory Reset with two-step safety confirmation
- System tray minimization and auto-recovery
"""

from __future__ import annotations

import contextlib
import functools
import io
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import traceback
import weakref
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from typing import Any, Callable, Iterable, Optional
from urllib.parse import quote

import autostart
import backup_manager
import geo_ip
import globe_check                    # manual reachability check by a click on a globe (08.11.2026)
import onbridge_dialog                # On-Bridge via chains (stage 2): bridge setup and move windows
import ipaddress
import proxy_groups
import apps_model                    # mod "Приложения": data model (settings.json "apps"), no tkinter
import chrome_launch
import ordering
import overview_filter               # Overview filter / sort by type, group, favorites set (no tkinter)
from tooltip import Tooltip
import service_names
from vless2socks import __version__ as APP_VERSION
import mod_host                       # mods: separate processes, known by manifest only (MODS_CONTRACT.md)
import mod_cards                      # overview cards pushed by mods (MODS_CONTRACT.md Stage 3)
import mod_nodes                      # node tags pushed by mods (MODS_STAGE4_PLAN.md 5.0)
import ip_history
import workspaces
import tab_drag
import settings_manager
import subscriptions
import proxy_watcher
import auto_rotation                  # Watcher mode Auto-Rotation (auto_rotation.py)
import node_backoff                   # Watcher stop-list + back-off pause (runtime/watcher_backoff.json)
import server_health
import updater
from macui import MAC, MacButton, MacCheckRow, MacDivider, MacSegmented, MacTabChip, refresh_icon, ui_font
import responsive
from responsive import Adaptive, AdaptiveRow, variants
from overview_view import Button as OverviewButton, CardModel, HeaderModel, HintModel, OverviewView, TopologyModel
from i18n import get_current_language, load_language_preference, save_language_preference, t
from entry_clipboard import attach_clipboard_and_context_menu as _attach_clipboard, clipboard_text
from openvpn_dialog import open_openvpn_dialog, profile_dir as openvpn_profile_dir, summary as openvpn_summary
from vless2socks.paths import APP_DIR, FROZEN, bundled, instance_config_path, migrate_instance_configs, unpack_bundled_bin
from vless2socks.power_watcher import PowerBroadcastWatcher
from vless2socks.wsl_watchdog import WSL_OPERATION_LOCK, WslWatchdog
from vless2socks.ipc_server import SingleInstanceIpcServer, request_show_running_instance
from vless2socks.tunnel_probe import probe_awg_tunnel, probe_socks5_tunnel
try:
    import pystray
    from PIL import Image, ImageDraw
    HAS_TRAY = True
except ImportError:
    HAS_TRAY = False

# ── WSL Proxy Isolation Integration ───────────────────────────
_WSL_ISO_DIR = APP_DIR / "wsl-proxy-isolation"
if str(_WSL_ISO_DIR) not in sys.path:
    sys.path.insert(0, str(_WSL_ISO_DIR))

try:
    import wsl_detector
    import firewall_isolate
    import isolation_tester
    HAS_WSL_ISO = True
except Exception:
    HAS_WSL_ISO = False

# ── Paths ──────────────────────────────────────────────────────
ROOT_DIR = APP_DIR
CONFIG_FILE = ROOT_DIR / "config.json"
INSTANCES_FILE = ROOT_DIR / "instances.json"
SETTINGS_FILE = ROOT_DIR / "settings.json"
NAV_TAB_ORDER_KEY = "nav_tab_order"      # settings.json: order of the main tabs (drag and drop)
MODS_TAB_ORDER_KEY = "mods_tab_order"    # settings.json: order of the tabs in the Моды row
MAIN_SCRIPT = ROOT_DIR / "main.py"

VENV_PYTHON = ROOT_DIR / ".venv" / "Scripts" / "python.exe"
PYTHON = str(VENV_PYTHON) if VENV_PYTHON.exists() else sys.executable

def proxy_command(config_path: Path | str) -> list[str]:
    """Команда запуска одного прокси — для скрипта и для сборки по-разному.
    В режиме frozen (один .exe) вызывает сам себя с флагом --cli. Отдельный vless2socks-cli.exe
    spec больше не собирает; оставшийся рядом от старой сборки файл игнорируется, иначе прокси
    работали бы на его устаревшем коде (обновление через вкладку Updates меняет только этот .exe).
    """
    if FROZEN:
        return [sys.executable, "--cli", "-c", str(config_path)]
    return [PYTHON, str(MAIN_SCRIPT), "-c", str(config_path)]


# ── Xray-core: автоустановка ───────────────────────────────────
# Профили с reality / xtls-flow / ws встроенный Python-клиент поднять не может:
# REALITY прячет ключ внутри TLS ClientHello, стандартному ssl это недоступно.
# Раньше такой профиль просто падал с советом запустить tools/get_xray.py —
# теперь бинарник докачивается сам, до первого запуска прокси.

#: Качаем в один поток на всё приложение, даже если стартуют несколько прокси.
_xray_fetch_lock = threading.Lock()
#: После неудачи не долбим сеть на каждом авто-переподключении.
_xray_fetch_failed = False


class _LogStream(io.TextIOBase):
    """Приёмник вывода загрузчика: отдаёт готовые строки в лог GUI.

    Нужен вдвойне: в windowed-сборке sys.stdout равен None, и обычный print()
    внутри загрузчика свалился бы с AttributeError.
    """

    def __init__(self, emit):
        self._emit = emit
        self._buf = ""

    def write(self, text: str) -> int:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.strip()
            if line:
                self._emit(line)
        return len(text)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit(self._buf.strip())
        self._buf = ""


def xray_required_but_missing(config_path: Path | str) -> bool:
    """Профиль пойдёт через xray, а бинарника нет?"""
    from vless2socks.config import load_config
    from vless2socks.url import ConfigError
    from vless2socks.xray import XrayNotFound, find_xray

    try:
        cfg = load_config(config_path, strict=False)
    except ConfigError:
        return False  # пусть прокси сам объяснит, что не так со ссылкой

    backend = (cfg.backend or "auto").lower()
    if backend == "python":
        return False
    from vless2socks.url import OpenVPNServer, SocksServer, WireGuardServer
    if isinstance(cfg.server, (SocksServer, WireGuardServer, OpenVPNServer)):
        pass  # SOCKS5 upstream, WireGuard and OpenVPN always require xray
    elif backend == "auto" and not getattr(cfg.server, "unsupported", None):
        return False

    try:
        find_xray(cfg.xray_path or None)
    except XrayNotFound:
        return True
    return False


def download_xray(emit) -> bool:
    """Скачать xray-core в bin/ рядом с приложением. Блокирует свой поток."""
    global _xray_fetch_failed
    from tools.get_xray import DownloadError, install

    dest = ROOT_DIR / "bin"
    stream = _LogStream(emit)
    try:
        with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
            install(None, dest)
        stream.flush()
    except (DownloadError, OSError, ValueError) as exc:
        stream.flush()
        _xray_fetch_failed = True
        emit(f"Не удалось скачать xray-core: {exc}")
        emit("Скачайте вручную: https://github.com/XTLS/Xray-core/releases")
        emit(f"и распакуйте xray.exe, geoip.dat, geosite.dat в {dest}")
        return False
    emit("xray-core установлен.")
    return True

PAGE_SIZE = 10
#: Link schemes of AmneziaWG profiles (vless2socks.url.parse_amneziawg_url)
AWG_SCHEMES = ("amneziawg://", "awg://")
RESTART_PROXIES_TIMEOUT_SEC = 45
#: How often the open RestartServices menu re-reads the TelegramProxy port / upstream
RESTART_MENU_TG_REFRESH_MS = 1000
UI_QUEUE_POLL_MS = 20
#: 19.11.2026 (CPU): the pump backs off to this while the queue stays empty (20 ms = 50 wakeups/s for nothing)
UI_QUEUE_IDLE_MS = 120
LOG_FLUSH_HIDDEN_MS = 5000   # Tk window hidden (tray / web view): the proxy logs reach the widget this rarely
AUTO_BACKUP_CHECK_S = 60.0   # the auto-backup due-check (was every 4 s housekeeping tick)
LOG_FLUSH_MS = 200          # proxy log lines reach the widget in batches, not one redraw per line
LOG_WIDGET_MAX_LINES = 500  # the log widget keeps only the tail; an unbounded Text makes every append slow
BASE_PORT = 1081

# ── Colors (Catppuccin Mocha Palette) ──────────────────────────
C = {
    "bg":       "#1e1e2e",
    "surface":  "#181825",
    "overlay":  "#313244",
    "card":     "#252538",
    "text":     "#cdd6f4",
    "subtext":  "#a6adc8",
    "muted":    "#6c7086",
    "red":      "#f38ba8",
    "green":    "#a6e3a1",
    "yellow":   "#f9e2af",
    "blue":     "#89b4fa",
    "teal":     "#94e2d5",
    "purple":   "#cba6f7",
    "orange":   "#fab387",
    "peach":    "#fab387",
    "hover":    "#45475a",
    "border":   "#45475a",

    "log_bg":   "#11111b",
    "log_fg":   "#a6adc8",
    "orange":   "#ff7700",
}

#: Check / radio marks of every context menu: bright orange (user's choice 03.11.2026; the default was dim)
MENU_CHECK_COLOR = C["orange"]


# ── Port Utilities ─────────────────────────────────────────────
def is_port_free(port: int, host: str = "127.0.0.1") -> bool:
    """Check if port is available for binding."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((host, port))
            return True
    except OSError:
        return False


_CHAIN_SIDS_CACHE: list = [None, frozenset()]
_ACTIVE_CHAIN_SIDS_CACHE: list = [None, frozenset()]


def _chain_member_sids() -> frozenset:
    """19.11.2026 (CPU): every string in settings "chains" (hops, reserves, pools, On-Bridge nodes) - a node found
    here is a main / reserve node and keeps the frequent tunnel probe. Re-walked only when settings.json changed."""
    try:
        stamp = settings_manager.file_stamp()
    except Exception:
        stamp = None
    if stamp is not None and _CHAIN_SIDS_CACHE[0] == stamp:
        return _CHAIN_SIDS_CACHE[1]
    out: set = set()
    stack = [settings_manager.get_setting("chains", None)]
    while stack:
        v = stack.pop()
        if isinstance(v, str):
            out.add(v)
        elif isinstance(v, dict):
            stack.extend(v.values())
        elif isinstance(v, (list, tuple)):
            stack.extend(v)
    res = frozenset(out)
    _CHAIN_SIDS_CACHE[0], _CHAIN_SIDS_CACHE[1] = stamp, res
    return res


def _active_chain_sids() -> frozenset:
    """Proxies actively used NOW by enabled chains (active hop refs, hop_parallel_nodes, failover unit bridges,
    and service exit nodes — NOT dormant pool/set members). Cached by settings.json file_stamp()."""
    try:
        stamp = settings_manager.file_stamp()
    except Exception:
        stamp = None
    if stamp is not None and _ACTIVE_CHAIN_SIDS_CACHE[0] == stamp:
        return _ACTIVE_CHAIN_SIDS_CACHE[1]
    out: set = set()
    try:
        import chains_model
        raw = settings_manager.get_setting("chains", None)
        if isinstance(raw, dict):
            enabled_ids = set(chains_model.needed(raw))
            for c in raw.get("chains") or []:
                if not isinstance(c, dict) or str(c.get("id") or "") not in enabled_ids:
                    continue
                out.update(chains_model._chain_sids(c))
                node_sid = str(c.get("node") or "")
                if node_sid:
                    out.add(node_sid)
    except Exception:
        pass
    res = frozenset(out)
    _ACTIVE_CHAIN_SIDS_CACHE[0], _ACTIVE_CHAIN_SIDS_CACHE[1] = stamp, res
    return res


def is_port_alive(host: str, port: int, timeout: float = 0.8) -> bool:
    """Check if port is responding via TCP/SOCKS5 connect without generating EOF errors."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            try:
                s.settimeout(min(timeout, 0.3))
                s.sendall(b"\x05\x01\x00")
                _ = s.recv(2)
            except Exception:
                pass
            _no_time_wait(s)
            return True
    except (OSError, socket.timeout):
        return False


def _no_time_wait(sock) -> None:
    """SO_LINGER {on, 0} before the close of a check socket (19.11.2026, as vless2socks/bridge.py _no_time_wait): the
    close resets the connection instead of leaving it in TIME_WAIT - the status sweep checks every node's port every
    5 s and kept thousands of TIME_WAIT sockets on the loopback. The answer is already read (or given up) by then."""
    import struct
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
    except (OSError, AttributeError, ValueError):
        pass


def find_free_port(start: int = BASE_PORT, host: str = "127.0.0.1", exclude: set[int] | None = None) -> int:
    """Find first available port (never the reserved socket of the main node, System TUN)."""
    exclude = set(exclude or set())
    try:
        exclude |= settings_manager.reserved_service_ports()
    except Exception:
        pass
    for p in range(start, start + 500):
        if p not in exclude and is_port_free(p, host):
            return p
    return start + len(exclude)


#: Our own proxy launchers: `python main.py` in a script build, `vless2socks.exe --cli` in a frozen one
#: (vless2socks-cli.exe: workers still running from builds made before the single-exe spec).
#: The GUI itself is never climbed into: it and its ancestors are protected.
_SUPERVISOR_EXE_NAMES = {"python.exe", "vless2socks.exe", "vless2socks-cli.exe"}


def _process_table() -> dict[int, tuple[int, str]]:
    """Snapshot of running processes on Windows: pid -> (parent pid, exe name in lower case)."""
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG), ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    table: dict[int, tuple[int, str]] = {}
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot in (None, wintypes.HANDLE(-1).value):
            return {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                table[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), entry.szExeFile.lower())
                ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)
    except Exception:
        return {}
    return table


def _expand_to_proxy_supervisors(
    pids: set[int],
    current_pid: int,
    table: dict[int, tuple[int, str]] | None = None,
    start_time=None,
) -> set[int]:
    """Replace an xray pid by the top of its `main.py` launcher chain.

    xray is kept alive by its launcher, so killing xray alone frees the port for a second at most: a
    launcher orphaned by a previous GUI session restarts it and fights the new instance for the port.
    Never climbs into the current process or its ancestors.
    """
    if table is None:
        table = _process_table()
    if not table:
        return set(pids)
    if start_time is None:
        start_time = _process_start_time

    protected = set()
    cursor = current_pid
    while cursor in table and cursor not in protected:
        protected.add(cursor)
        cursor = table[cursor][0]

    expanded = set()
    for pid in pids:
        target = pid
        if table.get(pid, (0, ""))[1] in ("xray.exe", "xray-direct.exe"):
            for _ in range(3):
                parent = table.get(target, (0, ""))[0]
                if parent in protected or table.get(parent, (0, ""))[1] not in _SUPERVISOR_EXE_NAMES:
                    break
                # A recorded parent pid may have been reused by an unrelated process after the real
                # parent died; a genuine parent is never younger than its child.
                born_parent, born_child = start_time(parent), start_time(target)
                if born_parent is None or born_child is None or born_parent > born_child:
                    break
                target = parent
        expanded.add(target)
    return expanded


def _process_start_time(pid: int) -> int | None:
    """Creation time of a process as a Windows FILETIME integer, or None if it cannot be read."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
                return None
            return (created.dwHighDateTime << 32) | created.dwLowDateTime
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


#: Console tools (netstat) started by the GUI at the same time. Dozens of proxies stopping or
#: taking over ports together used to start them by the hundred; the desktop heap ran out and
#: Windows failed new console programs with 0xc0000142.
_CONSOLE_TOOL_SLOTS = threading.BoundedSemaphore(4)
#: Killswitch leak checks running at the same time (each one makes outgoing connections)
_LEAK_CHECK_SLOTS = threading.BoundedSemaphore(3)
#: Proxies starting at the same time on "Start all" / autostart. The lifecycle pool has 16 workers:
#: 12 leave room for stops / restarts during a start wave.
START_CONCURRENCY = 12
START_SPACING_MS = 150
#: Program start (monotonic): the autostart timing lines count from it too
_APP_T0 = time.monotonic()
SP_PIN_TOP_KEY = "sp_pin_top"       # Options -> View: the mods' sections above the list / groups / WorkSpace views
HOST_IP_MASK = "***.***.***.***"   # host IP on the Overview until the eye is clicked
TOPOLOGY_PERIOD_S = 120.0     # Main-Proxy-Bridge line: host / tunnel IPs re-measured this often
ORDINARY_PORT_CHECK_S = 0.0    # 19.11.2026: 0 - every node's port at every 5 s sweep as before (was 15 s for a while)
ORDINARY_PROBE_INTERVAL_S = 20.0  # tunnel probe of a node that is no hop / bridge / SystemProfile (20 s as before)
TUN_IDLE_PROBE_INTERVAL_S = 180.0  # idle SYSTEM_TUN_TUNNEL node while v2s-system is active (prevents hairpin storm)
BRIDGE_PROBE_INTERVAL_S = 10.0  # end-to-end probe period of an On-Bridge proxy (others: 20 s)
BRIDGE_FALLBACK_THRESHOLD = 2  # failed end-to-end probes (20 s apart) before a bridged node goes direct
FRESH_UPKEEP_PERIOD_S = 180.0      # nodes tagged keep_fresh by a live mod: fresh IP check + bridge measurement
FRESH_BRIDGE_PROBE_TIMEOUT_S = 6.0  # one bridge -> node's server measurement
FRESH_BRIDGE_ROTATE_COOLDOWN_S = 600.0  # a working but slower bridge is swapped at most this often (restart)
#: How often the Watcher checks TelegramProxy end to end (a DC must answer through it)
TELEGRAM_SELF_CHECK_S = 60.0
TELEGRAM_SELF_CHECK_FAST_S = 5.0    # check period until Telegram answers (start, after a failure): quick pick
TELEGRAM_PICK_TIMEOUT_S = 4.0       # MTProto probe timeout of the quick pick (all TelegramProxies at once)
TELEGRAM_PROBE_TIMEOUT_S = 6.0
TG_RESTART_FAILS = 6           # silent Telegram relays in a row through one TelegramProxy -> the Watcher restarts it
TG_RESTART_COOLDOWN_S = 90.0   # ... at most once per this period per proxy
NET_CHECK_IDLE_S = 10.0        # the same check while Windows notifies of address / route changes (10 s as before)
NET_CHECK_PERIOD_S = 10.0      # physical adapter IP checked this often (xray outbounds are bound to it)   # end-to-end MTProto probe of a TelegramProxy (every 20 s, 3 failures = down)
#: Grey example in the "paste a SOCKS5 link" field (documentation address, not a real server)
SOCKS_LINK_PLACEHOLDER = "socks5://user:pass@203.0.113.10:1080"
#: Updates from GitHub Releases: first check after start, then every 15 minutes
UPDATE_FIRST_CHECK_MS = 30_000
UPDATE_CHECK_INTERVAL_MS = updater.CHECK_INTERVAL_S * 1000
#: Short background jobs (geo lookups, killswitch checks) share one pool: starting a new
#: thread from the GUI thread for each of dozens of proxies made Thread.start() wait on
#: thread start-up again and again while everything else was busy
_BACKGROUND_POOL = None
_BACKGROUND_POOL_LOCK = threading.Lock()
_TG_LOCK_INIT = threading.Lock()


def _tg_host_lock(host) -> threading.Lock:
    """Per-host lock for TelegramProxy in-flight guards (safe even on test doubles without __init__)."""
    lock = getattr(host, "_tg_ops_lock", None)
    if lock is None:
        with _TG_LOCK_INIT:
            lock = getattr(host, "_tg_ops_lock", None)
            if lock is None:
                lock = threading.Lock()
                host._tg_ops_lock = lock
    return lock


def submit_background(fn, *args):
    """Run fn in the shared background pool; returns its Future."""
    global _BACKGROUND_POOL
    with _BACKGROUND_POOL_LOCK:
        if _BACKGROUND_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _BACKGROUND_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="bg")
    return _BACKGROUND_POOL.submit(fn, *args)


_KILLSWITCH_POOL = None


def submit_killswitch(fn, *args):
    """Run fn in the dedicated killswitch leak-check pool (max 3 workers, matching
    _LEAK_CHECK_SLOTS) so boot-time leak checks never starve _BACKGROUND_POOL."""
    global _KILLSWITCH_POOL
    with _BACKGROUND_POOL_LOCK:
        if _KILLSWITCH_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _KILLSWITCH_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="killswitch")
    return _KILLSWITCH_POOL.submit(fn, *args)


_TELEGRAM_POOL = None


def submit_telegram(fn, *args):
    """Run fn in the dedicated TelegramProxy pool (max 2 workers) so quick-pick,
    dispatcher sync, and chain probes never wait behind killswitch/geo/bridge jobs."""
    global _TELEGRAM_POOL
    with _BACKGROUND_POOL_LOCK:
        if _TELEGRAM_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _TELEGRAM_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="tg")
    return _TELEGRAM_POOL.submit(fn, *args)


def shutdown_aux_pools() -> None:
    """On exit: drop pending killswitch and TelegramProxy jobs without blocking shutdown."""
    global _KILLSWITCH_POOL, _TELEGRAM_POOL
    with _BACKGROUND_POOL_LOCK:
        ks_pool, _KILLSWITCH_POOL = _KILLSWITCH_POOL, None
        tg_pool, _TELEGRAM_POOL = _TELEGRAM_POOL, None
    for pool in (ks_pool, tg_pool):
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass


_LIFECYCLE_POOL = None


def submit_lifecycle(fn, *args):
    """Proxy start/stop workers (they block on Popen / process exit). A pool: threads are
    created once and reused, so the GUI thread does not wait for a new thread to start
    on every start, stop or restart of every proxy."""
    global _LIFECYCLE_POOL
    with _BACKGROUND_POOL_LOCK:
        if _LIFECYCLE_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _LIFECYCLE_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="lifecycle")
    return _LIFECYCLE_POOL.submit(fn, *args)


_HEALTH_POOL = None
_HEALTH_POOL_CLOSED = False


def health_pool():
    """The status sweep's health-check pool (19.11.2026): one pool of HEALTH_CHECK_WORKERS threads for the whole
    process, made at the first sweep, instead of a new ThreadPoolExecutor (16 new threads) at every sweep.
    Closed on exit (shutdown_health_pool); RuntimeError after that."""
    global _HEALTH_POOL
    with _BACKGROUND_POOL_LOCK:
        if _HEALTH_POOL_CLOSED:
            raise RuntimeError("health pool is shut down")
        if _HEALTH_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _HEALTH_POOL = ThreadPoolExecutor(max_workers=HEALTH_CHECK_WORKERS, thread_name_prefix="health")
        return _HEALTH_POOL


def shutdown_health_pool() -> None:
    """On exit: the pending checks are dropped, the running ones are not waited for (they end within their timeouts)."""
    global _HEALTH_POOL, _HEALTH_POOL_CLOSED
    with _BACKGROUND_POOL_LOCK:
        pool, _HEALTH_POOL, _HEALTH_POOL_CLOSED = _HEALTH_POOL, None, True
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


#: After the last proxy of a start wave was launched, background tab building waits
#: this long: geo lookups and killswitch checks of the new proxies are still arriving
TAB_BUILD_QUIET_MS = 8000
#: Telegram port field: applied this long after typing stops (or on Enter / leaving the field)
TG_PORT_APPLY_DELAY_MS = 800
TG_PORT_MIN = 1024
#: Upper bound for the exit; the window is already hidden while proxies are killed
EXIT_TIMEOUT_S = 8.0
#: Proxy health checks run in parallel during one status sweep
HEALTH_CHECK_WORKERS = 16
#: Status sweep period (setting status_poll_interval_s) and its bounds
STATUS_POLL_INTERVAL_S = 5.0
STATUS_POLL_MIN_S = 2.0
STATUS_POLL_MAX_S = 600.0
#: Grace period during which a newly started proxy is warming up, initializing its core,
#: and binding its listening port. Health checks during this window will not trigger
#: error state or self-recovery restarts.
STARTUP_GRACE_PERIOD_S = 20.0
#: Minimum cooldown between automatic self-recovery restarts for the same proxy instance.
SELF_RECOVERY_COOLDOWN_S = 45.0
#: Consecutive failed health sweeps required on a running proxy past warmup before self-recovery.
SELF_RECOVERY_FAIL_THRESHOLD = 3
#: Maximum consecutive self-recovery attempts before pausing to prevent infinite loops.
MAX_CONSECUTIVE_RECOVERIES = 3
#: The self-recovery counter is cleared only by a run this long since its start with a good tunnel probe (19.11.2026)
RECOVERY_STABLE_S = 120.0


def recovery_count_on_stop(count: int, in_recovery: bool) -> int:
    """_recovery_restart_count after a stop (19.11.2026): kept when the stop is the first half of a self-recovery
    restart (apply_health_status -> restart -> stop_async(callback=start_async)) - zeroing it there made
    MAX_CONSECUTIVE_RECOVERIES never trigger; zeroed on any other stop (the user's / the Watcher's)."""
    return int(count or 0) if in_recovery else 0


def recovery_stable(uptime_s: float, upstream_failures: int) -> bool:
    """May a healthy poll clear _recovery_restart_count? Only a stable run (19.11.2026): up RECOVERY_STABLE_S since its
    start and no failed tunnel probe pending. Every poll said "alive" during the start grace and between probes, so a
    dead upstream restarted by self-recovery cleared the counter at once after each restart."""
    return float(uptime_s) >= RECOVERY_STABLE_S and int(upstream_failures or 0) == 0


def self_recovery_allowed(rides_chain: bool) -> bool:
    """Live-process SelfRecovery (apply_health_status) must not restart a node riding a chain (`chain_bridge`):
    the chains mod owns its bridge failover and NODE_RESTART, and an independent GUI restart unlinks
    xray-config-<port>.json mid-probe and fights chains_watcher."""
    return not bool(rides_chain)


def _probe_split_tunnel(url: str, port: int, timeout: float = 6.0) -> Optional[tuple[bool, str]]:
    """For a split-tunnel WireGuard node (e.g. WorkProxy whose AllowedIPs are corporate subnets), probe only the
    pinned target (192.168.1.138:80 by default, never scanning AllowedIPs or port 22) via chain_runtime.probe_split
    instead of probe_socks5_tunnel (which leaves via fallbackProxy and measures the bridge instead of the WireGuard
    tunnel). Returns None for non-split-tunnel nodes."""
    if not url:
        return None
    try:
        from vless2socks import chain_runtime
        if not chain_runtime.split_tunnel_url(url):
            return None
        targets = chain_runtime.node_split_targets(int(port))
        if not targets:
            from vless2socks.url import parse_proxy_url
            srv = parse_proxy_url(url, strict=False)
            targets = chain_runtime.split_targets(getattr(srv, "allowed_ips", None) or [])
        if not targets:
            return False, "split-tunnel: нет разрешённой цели проверки (192.168.1.138)"
        ok, _ms = chain_runtime.probe_split(int(port), targets, timeout=timeout, node_port=int(port))
        return (True, "") if ok else (False, "split-tunnel недоступен")
    except Exception:
        return None


def _terminate_pid(pid: int) -> bool:
    """TerminateProcess through the Win32 API: no taskkill.exe process per kill."""
    if sys.platform != "win32":
        try:
            import os
            import signal
            os.kill(pid, signal.SIGKILL)
            return True
        except Exception:
            return False
    import ctypes
    from ctypes import wintypes
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return False


def kill_process_trees(
    root_pids: "Iterable[int]",
    current_pid: int | None = None,
    table: dict[int, tuple[int, str]] | None = None,
) -> set[int]:
    """Kill every root pid with all its descendants in one pass (like taskkill /F /T, but
    without starting a process). Never touches this process or its ancestors.
    Roots go first so a launcher cannot restart its xray while the tree is torn down."""
    import os
    if current_pid is None:
        current_pid = os.getpid()
    roots = {int(p) for p in root_pids if p}
    if not roots:
        return set()
    if table is None:
        table = _process_table()

    protected = set()
    cursor = current_pid
    while cursor in table and cursor not in protected:
        protected.add(cursor)
        cursor = table[cursor][0]
    protected.add(current_pid)

    children: dict[int, list[int]] = {}
    for pid, (ppid, _name) in table.items():
        if pid != ppid:
            children.setdefault(ppid, []).append(pid)

    order: list[int] = []
    seen: set[int] = set()
    queue_ = [p for p in roots if p not in protected]
    while queue_:
        pid = queue_.pop(0)
        if pid in seen or pid in protected:
            continue
        seen.add(pid)
        order.append(pid)
        queue_.extend(children.get(pid, []))

    return {pid for pid in order if _terminate_pid(pid)}


def listening_pids_by_port(ports: "Iterable[int]") -> dict[int, set[int]]:
    """Pids bound to each of `ports` (TCP and UDP), from a single netstat run."""
    wanted = {int(p) for p in ports}
    found: dict[int, set[int]] = {}
    if not wanted:
        return found
    with _CONSOLE_TOOL_SLOTS:
        res = subprocess.run(
            ["netstat", "-ano"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, errors="replace", timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[0].upper() not in ("TCP", "UDP"):
            continue
        port_str = parts[1].rpartition(":")[2]
        try:
            port, pid = int(port_str), int(parts[-1])
        except ValueError:
            continue
        if port in wanted and pid:
            found.setdefault(port, set()).add(pid)
    return found


def free_ports(ports: "Iterable[int]", current_pid: int | None = None) -> set[int]:
    """Kill whatever still holds any of `ports` (and its proxy launcher). Ports that are
    already free cost nothing; the busy ones are found with one netstat run in total."""
    import os
    if current_pid is None:
        current_pid = os.getpid()
    busy = [p for p in ports if not is_port_free(int(p))]
    if not busy:
        return set()
    holders = set()
    for pids in listening_pids_by_port(busy).values():
        holders |= pids
    holders.discard(current_pid)
    if not holders:
        return set()
    table = _process_table()
    return kill_process_trees(_expand_to_proxy_supervisors(holders, current_pid, table), current_pid, table)


def kill_processes_on_port(port: int, current_pid: int | None = None) -> tuple[bool, str]:
    """Force kill processes holding the given port on Windows."""
    import os
    if current_pid is None:
        current_pid = os.getpid()

    try:
        pids_to_kill = {pid for pid in listening_pids_by_port([port]).get(port, set()) if pid != current_pid}
    except Exception as e:
        return False, f"Port scan error: {e}"

    if not pids_to_kill:
        if is_port_free(port):
            return True, t("port_already_free", port=port)
        return False, t("port_busy_wait", port=port)

    table = _process_table()
    pids_to_kill = _expand_to_proxy_supervisors(pids_to_kill, current_pid, table)
    killed = kill_process_trees(pids_to_kill, current_pid, table)

    time.sleep(0.4)
    if is_port_free(port) or killed:
        return True, t("port_freed", port=port, count=len(killed))
    missed = ", ".join(str(p) for p in sorted(pids_to_kill - killed))
    return False, t("port_fail_free", port=port, error=f"PID {missed}")


def extract_server_name(url: str) -> str:
    """Extract readable server host or remark from VLESS URL."""
    hint = geo_ip.extract_country_hint(url)
    if hint.get("remark"):
        return hint["remark"]
    if hint.get("host"):
        return hint["host"]
    try:
        after_at = url.split("@", 1)[1] if "@" in url else url
        hostport = after_at.split("?", 1)[0].split("#", 1)[0]
        host = hostport.split(":")[0]
        return host if host else "Proxy"
    except Exception:
        return "Proxy"


def load_base_config() -> dict:
    """Load config.json as template."""
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"url": "", "listen": "127.0.0.1:1081"}


def _url_with_remark(url: str, name: str) -> str:
    """The link with `name` as its remark, as the WireGuard editor saves it: the proxy tab shows the remark. Only the
    fragment changes: conf_batch wrote the rest (to_url() alone loses the brackets of an IPv6 server)."""
    return f"{url.partition('#')[0]}#{quote(name, safe='')}"


def format_order(val: Any) -> str:
    """Format numeric order cleanly: integer as '0', '1'; float as '1.5', '2.25'."""
    try:
        f = float(val)
        if f.is_integer():
            return str(int(f))
        return f"{f:g}"
    except (ValueError, TypeError):
        return str(val) if val is not None else "0"


def ensure_system_proxy_1015(instances: list[dict]) -> list[dict]:
    """Ensure that the default unfilled System Proxy on port 1015 (#0) exists with killswitch=True and flags."""
    found_1015 = False
    for inst in instances:
        if not isinstance(inst, dict):
            continue
        listen = str(inst.get("listen", "")).strip()
        port = None
        if ":" in listen:
            try:
                port = int(listen.rpartition(":")[2])
            except ValueError:
                pass
        elif listen.isdigit():
            port = int(listen)
        if port == 1015:
            found_1015 = True
            if not inst.get("name"):
                inst["name"] = "System Proxy"
            if "order" not in inst:
                inst["order"] = 0
            if "killswitch" not in inst:
                inst["killswitch"] = True
            if "system_proxy" not in inst and "System_Proxy" not in inst:
                inst["system_proxy"] = True
                inst["System_Proxy"] = True
            if "work_proxy" not in inst and "Work_Proxy" not in inst:
                inst["work_proxy"] = False
                inst["Work_Proxy"] = False
            if "telegram_proxy" not in inst and "TelegramProxy" not in inst:
                inst["telegram_proxy"] = False
                inst["TelegramProxy"] = False
        elif port == 1030 or "worproxy" in str(inst.get("name", "")).lower():
            if "work_proxy" not in inst and "Work_Proxy" not in inst:
                inst["work_proxy"] = True
                inst["Work_Proxy"] = True
            if "system_proxy" not in inst and "System_Proxy" not in inst:
                inst["system_proxy"] = False
                inst["System_Proxy"] = False
            if "telegram_proxy" not in inst and "TelegramProxy" not in inst:
                inst["telegram_proxy"] = False
                inst["TelegramProxy"] = False

    if not found_1015:
        system_proxy = {
            "name": "System Proxy",
            "order": 0,
            "url": "",
            "listen": "127.0.0.1:1015",
            "username": "",
            "password": "",
            "udp": True,
            "connectTimeout": 10,
            "udpIdleTimeout": 60,
            "logLevel": "info",
            "backend": "auto",
            "xrayPath": "",
            "xrayLegacyConfig": False,
            "killswitch": True,
            "system_proxy": True,
            "System_Proxy": True,
            "work_proxy": False,
            "Work_Proxy": False,
            "telegram_proxy": False,
            "TelegramProxy": False,
        }
        instances.insert(0, system_proxy)

    return instances


def load_instances() -> list[dict]:
    """Load list of instances from instances.json, ensuring System Proxy :1015 is present."""
    data = None
    try:
        with open(INSTANCES_FILE, encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, list) and raw:
            data = raw
    except Exception:
        pass

    if not data:
        data = []

    data = ensure_system_proxy_1015(data)
    return data


def save_instances(instances: list[dict]) -> None:
    """Save instances list to instances.json."""
    with open(INSTANCES_FILE, "w", encoding="utf-8") as f:
        json.dump(instances, f, indent=2, ensure_ascii=False)
        f.write("\n")


def restart_wsl() -> tuple[bool, str]:
    """Restart WSL on purpose; the lock tells the WSL watchdog this is not a hang."""
    with WSL_OPERATION_LOCK:
        return _restart_wsl_unlocked()


def _restart_wsl_unlocked() -> tuple[bool, str]:
    """Clean WSL restart: terminate running distros -> shutdown (force on a timeout) -> wait -> wake-up.
    One implementation with the profiles console's WSL-Restart button: vless2socks/wsl_restart.py."""
    from vless2socks.wsl_restart import restart_wsl as _wsl_restart
    return _wsl_restart()


# ── Tray Icon ──────────────────────────────────────────────────
def make_telegram_icon(size: int) -> Optional["Image.Image"]:
    """Telegram logo (white paper plane on a blue circle), drawn at 4x and scaled down
    for smooth edges. None when Pillow is missing."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    big = size * 4
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((0, 0, big - 1, big - 1), fill=(42, 171, 238, 255))
    s = big / 100.0
    plane = [(22, 49), (76, 27), (67, 73), (51, 61), (43, 70), (41, 58), (64, 36), (37, 55)]
    draw.polygon([(x * s, y * s) for x, y in plane], fill=(255, 255, 255, 255))
    fold = [(41, 58), (43, 70), (47, 60)]
    draw.polygon([(x * s, y * s) for x, y in fold], fill=(200, 218, 234, 255))
    return img.resize((size, size), Image.LANCZOS)


def telegram_photo(widget: tk.Misc, size: int):
    """Tk image of the Telegram logo (kept alive by the caller), or None."""
    img = make_telegram_icon(size)
    if img is None:
        return None
    try:
        from PIL import ImageTk
        return ImageTk.PhotoImage(img, master=widget)
    except Exception:
        return None


def _log_via_ref(ref, msg: str) -> None:
    """UI-queue callback of _run_bg workers (GUI thread): log if the app is still alive."""
    app = ref()
    if app is not None:
        app._log(msg)


@functools.lru_cache(maxsize=8)
def make_tray_icon(color: str = "green") -> "Image.Image":
    """Create system tray icon image (cached: it is asked for on every status change)."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    colors = {
        "green": (76, 175, 80),
        "red": (244, 67, 54),
        "yellow": (255, 193, 7),
        "gray": (158, 158, 158),
    }
    fill = colors.get(color, colors["gray"])
    margin = 4
    draw.ellipse([margin, margin, size - margin, size - margin], fill=fill, outline=(255, 255, 255, 200), width=2)
    try:
        from PIL import ImageFont
        font = ImageFont.truetype("segoeui.ttf", 28)
    except Exception:
        from PIL import ImageFont
        font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "V", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text(((size - tw) / 2, (size - th) / 2 - 2), "V", fill=(255, 255, 255), font=font)
    return img


# ── Context Menu & Clipboard Helper ────────────────────────────
def attach_clipboard_and_context_menu(widget: tk.Entry) -> None:
    """Enable Ctrl+V (EN/RU layout) and right-click context menu."""
    _attach_clipboard(widget, C)


# ── Proxy Instance Controller ──────────────────────────────────
class ProxyInstance:
    """Manages the background execution, state, and UI binding for a single SOCKS5 proxy."""
    process: Optional[subprocess.Popen] = None
    running: bool = False
    healthy: bool = False
    is_transitioning: bool = False
    _should_run: bool = False

    def __init__(self, app: "VlessApp", cfg: dict, global_id: int):
        self.app = app
        self.cfg = cfg
        self.global_id = global_id
        self.process: Optional[subprocess.Popen] = None
        self.running = False
        self.healthy = False
        self.is_transitioning = False
        self.log_lines: deque[str] = deque(maxlen=LOG_WIDGET_MAX_LINES)
        self._pending_log: list[str] = []
        self._log_lock = threading.Lock()
        self._log_flush_scheduled = False
        self.config_path = instance_config_path(global_id, ROOT_DIR)

        # Geo status
        self.geo_info: dict[str, Any] = {
            "country": "Unknown",
            "flag": "🌐",
            "ip": "",
            "verified": False,
        }
        self._init_geo_from_url()

        # UI references (when tab is active in view)
        self.frame: Optional[tk.Frame] = None
        self.url_entry: Optional[tk.Entry] = None
        self.host_entry: Optional[tk.Entry] = None
        self.port_entry: Optional[tk.Entry] = None
        self.status_dot: Optional[tk.Label] = None
        self.status_label: Optional[tk.Label] = None
        self.toggle_btn: Optional[tk.Button] = None
        self.log_text: Optional[scrolledtext.ScrolledText] = None
        self.geo_card_label: Optional[tk.Label] = None
        self.eye_btn: Optional[tk.Button] = None
        self._url_revealed = False

        # Protocol & Upstream UI
        self.proto_var: Optional[tk.StringVar] = None
        self.vless_container: Optional[tk.Frame] = None
        self.socks_container: Optional[tk.Frame] = None
        self.socks_summary_lbl: Optional[tk.Label] = None
        self.wireguard_container: Optional[tk.Frame] = None
        self.wireguard_summary_lbl: Optional[tk.Label] = None
        self.amneziawg_container: Optional[tk.Frame] = None
        self.amneziawg_summary_lbl: Optional[tk.Label] = None
        self.openvpn_container: Optional[tk.Frame] = None
        self.openvpn_summary_lbl: Optional[tk.Label] = None

        # Killswitch state & UI
        self.killswitch_var: Optional[tk.BooleanVar] = None
        self.ks_badge: Optional[tk.Label] = None

        # Name & Order UI references
        self.name_label: Optional[tk.Label] = None
        self.order_label: Optional[tk.Label] = None

        # Group selector (Proxies tab)
        self.group_menu_btn: Optional[tk.Menubutton] = None
        self.group_menu: Optional[tk.Menu] = None
        self._group_menu_vars: dict[str, tk.BooleanVar] = {}

        # Reconnect state
        #: True once the proxy was started (or adopted) and until the user stops it
        self._should_run = False
        self._manual_stop = False
        self._reconnect_attempt = 0
        self._reconnect_timer_id: Optional[str] = None
        self._upstream_failures = 0
        self._last_tunnel_probe = 0.0
        #: Bridge (bridge.py): bridge ports that did not carry this node, the one in use, and the
        #: fallback to direct once none is left; reset when the flag or the bridge list changes
        self._bridge_failed: set = set()
        self._bridge_port: Optional[int] = None
        self._bridge_direct = False
        #: bridge IP (15.4): (bridge port, time) of the last bridge IP check that passed in this run
        #: of the proxy; None: none yet - gray bridge icon
        self._bridge_ip_confirmed: Optional[tuple] = None
        #: time of the last IP check that passed in this run of the proxy (0: none yet - gray globe)
        self._ip_confirmed_at = 0.0
        self._start_time = 0.0
        self._was_healthy = False
        self._last_recovery_restart = 0.0
        self._recovery_restart_count = 0
        #: 19.11.2026: set by apply_health_status right before a self-recovery restart; the stop of that restart
        #: (_on_stop_success) keeps _recovery_restart_count, any other stop zeroes it (recovery_count_on_stop)
        self._in_recovery_restart = False
        self._consecutive_unhealthy = 0
        self._upstream_reason: str = ""
        # AmneziaWG honest startup verification & cross-backend fallback state
        self.awg_active_engine: str = ""
        self.awg_probe: Optional[dict] = None
        self._awg_probe_done: bool = False
        self._awg_fallback_tried: set[str] = set()
        self._awg_next_engine: str = ""
        self._in_awg_fallback: bool = False
        self._awg_probe_inflight: bool = False
        self._awg_verify_gen: int = 0
        self._awg_tun_bypass_applied: Optional[bool] = None

        # Flags: System_Proxy & Work_Proxy & TelegramProxy
        self.system_proxy_var: Optional[tk.BooleanVar] = None
        self.work_proxy_var: Optional[tk.BooleanVar] = None
        self.telegram_proxy_var: Optional[tk.BooleanVar] = None
        self.bridge_node_var: Optional[tk.BooleanVar] = None
        self.on_bridge_var: Optional[tk.BooleanVar] = None
        self.onbridge_chain_var: Optional[tk.BooleanVar] = None


        # Ensure port 1015 / 1016 / 1030 defaults
        _, port = self.get_listen()
        if str(port) == "1015":
            if "killswitch" not in self.cfg:
                self.cfg["killswitch"] = True
            if not self.cfg.get("name"):
                self.cfg["name"] = "System Proxy"
            if "order" not in self.cfg:
                self.cfg["order"] = 0
            if "system_proxy" not in self.cfg and "System_Proxy" not in self.cfg:
                self.cfg["system_proxy"] = True
                self.cfg["System_Proxy"] = True
            if "work_proxy" not in self.cfg and "Work_Proxy" not in self.cfg:
                self.cfg["work_proxy"] = False
                self.cfg["Work_Proxy"] = False
            if "claude_account_num" not in self.cfg:
                self.cfg["claude_account_num"] = 1
        elif str(port) == "1030" or "worproxy" in str(self.cfg.get("name", "")).lower():
            if "work_proxy" not in self.cfg and "Work_Proxy" not in self.cfg:
                self.cfg["work_proxy"] = True
                self.cfg["Work_Proxy"] = True
            if "system_proxy" not in self.cfg and "System_Proxy" not in self.cfg:
                self.cfg["system_proxy"] = False
                self.cfg["System_Proxy"] = False

    def is_system_proxy(self) -> bool:
        """Check if instance is flagged as System_Proxy."""
        if self.system_proxy_var is not None:
            return bool(self.system_proxy_var.get())
        if "system_proxy" in self.cfg:
            return bool(self.cfg["system_proxy"])
        if "System_Proxy" in self.cfg:
            return bool(self.cfg["System_Proxy"])
        _, port = self.get_listen()
        return str(port) == "1015"

    def is_work_proxy(self) -> bool:
        """Check if instance is flagged as Work_Proxy."""
        if self.work_proxy_var is not None:
            return bool(self.work_proxy_var.get())
        if "work_proxy" in self.cfg:
            return bool(self.cfg["work_proxy"])
        if "Work_Proxy" in self.cfg:
            return bool(self.cfg["Work_Proxy"])
        _, port = self.get_listen()
        return str(port) == "1030" or "worproxy" in str(self.cfg.get("name", "")).lower()

    def set_system_proxy(self, val: bool) -> None:
        """Dynamically set System_Proxy flag and persist."""
        b = bool(val)
        if not b and self._route_lock_reason():
            messagebox.showerror("vless2socks", self._route_lock_reason())
            self.app.update_overview_card(self)
            return
        self.cfg["system_proxy"] = b
        self.cfg["System_Proxy"] = b
        if self.system_proxy_var is not None:
            self.system_proxy_var.set(b)
        self.app.save_all()
        self.app.update_overview_card(self)

    def set_work_proxy(self, val: bool) -> None:
        """Dynamically set Work_Proxy flag and persist."""
        b = bool(val)
        self.cfg["work_proxy"] = b
        self.cfg["Work_Proxy"] = b
        if self.work_proxy_var is not None:
            self.work_proxy_var.set(b)
        self.app.save_all()
        self.app.update_overview_card(self)

    def _on_system_proxy_toggled(self) -> None:
        val = bool(self.system_proxy_var.get() if self.system_proxy_var else False)
        if not val and self._route_lock_reason():
            self.system_proxy_var.set(True)          # a pinned node keeps its flag (I4)
            messagebox.showerror("vless2socks", self._route_lock_reason())
            return
        self.cfg["system_proxy"] = val
        self.cfg["System_Proxy"] = val
        if hasattr(self, "claude_info_lbl") and self.claude_info_lbl:
            self.refresh_route_lock()
        self.app.save_all()
        self.app.update_overview_card(self)

    def _route_lock_reason(self) -> str:
        """'' when the node's route may change; otherwise why not: a mod protects it (node tag ``protected``,
        e.g. pinned to a SystemProfile, I4)."""
        reason = getattr(self.app, "_node_lock_reason", None)
        return reason(self) if callable(reason) else ""

    def _confirm_pinned_url_change(self, new_url: str) -> bool:
        """SYSTEM_PROFILE_SPEC.md 7.9: a new vless link of a protected node changes its exit IP (and the exit
        IP of what a mod pinned to it) - ask first. True: go on with new_url; False: the old link is put back
        in the field and stays. Free nodes, or an unchanged link, pass without a question."""
        old_url = str(self.cfg.get("url", "")).strip()
        new_url = (new_url or "").strip()
        reason = self._route_lock_reason() if old_url and new_url != old_url else ""
        if not reason:
            return True
        if threading.current_thread() is not threading.main_thread():
            return False                 # no dialogs off the GUI thread: keep the saved link
        ok = messagebox.askyesno(
            t("node_ip_change_title"),
            t("node_ip_change_warn", name=self.get_display_name(), reason=reason),
            icon=messagebox.WARNING, parent=self.app,
        )
        if ok:
            self._log(f"🧩 [Node] new vless link of a protected node: exit IP will change ({reason})")
            return True
        if self.url_entry is not None:
            try:
                self.url_entry.delete(0, tk.END)
                self.url_entry.insert(0, old_url)
            except Exception:
                pass
        return False

    def refresh_route_lock(self) -> None:
        """A protected node (a mod's node tag, e.g. pinned to a SystemProfile - SPEC I4, 7.9) keeps its route:
        host, port and the System_Proxy flag are read-only in its tab (and typed values go back to the saved
        ones); the node's label line from the mods' tags follows."""
        locked = bool(self._route_lock_reason())
        if locked:
            h, p = self.get_listen()
            for entry, value in ((self.host_entry, h), (self.port_entry, p)):
                if entry is not None:
                    try:
                        entry.config(state=tk.NORMAL)
                        entry.delete(0, tk.END)
                        entry.insert(0, value)
                    except tk.TclError:
                        pass
        for w in (self.host_entry, self.port_entry, getattr(self, "sp_chk", None)):
            if w is not None:
                try:
                    w.config(state=tk.DISABLED if locked else tk.NORMAL)
                except tk.TclError:
                    pass
        lbl = getattr(self, "claude_info_lbl", None)
        label = getattr(self.app, "_node_tag_label", None)
        if lbl is not None and callable(label):
            text, color = label(self)
            try:
                lbl.config(text=text, fg=color)
                if text and not lbl.winfo_manager():
                    lbl.pack(side=tk.LEFT, padx=(0, 12), after=self.sp_chk)
                elif not text and lbl.winfo_manager():
                    lbl.pack_forget()
            except (tk.TclError, AttributeError):
                pass

    def _on_work_proxy_toggled(self) -> None:
        val = bool(self.work_proxy_var.get() if self.work_proxy_var else False)
        self.cfg["work_proxy"] = val
        self.cfg["Work_Proxy"] = val
        self.app.save_all()
        self.app.update_overview_card(self)

    def is_telegram_proxy(self) -> bool:
        """Check if instance is flagged as TelegramProxy."""
        if self.telegram_proxy_var is not None:
            return bool(self.telegram_proxy_var.get())
        if "telegram_proxy" in self.cfg:
            return bool(self.cfg["telegram_proxy"])
        if "TelegramProxy" in self.cfg:
            return bool(self.cfg["TelegramProxy"])
        return False

    def _ensure_fallback_proxy(self) -> None:
        """WireGuard split tunnel: send traffic outside AllowedIPs through the System Proxy socket.

        Only fills the default; an explicit "fallbackProxy" in the instance config (even "") is kept.
        """
        if "fallbackProxy" in self.cfg:
            return
        if not str(self.cfg.get("url", "")).startswith(("wireguard://", "wg://", "amneziawg://", "awg://")):
            return
        if self.is_system_proxy():
            return
        system_socket = str(settings_manager.get_setting("system_proxy", "127.0.0.1:1015") or "").strip()
        if system_socket:
            self.cfg["fallbackProxy"] = system_socket

    def set_telegram_proxy(self, val: bool) -> None:
        """Dynamically set TelegramProxy flag and persist."""
        b = bool(val)
        self.cfg["telegram_proxy"] = b
        self.cfg["TelegramProxy"] = b
        if self.telegram_proxy_var is not None:
            self.telegram_proxy_var.set(b)
        self.app.save_all()
        if hasattr(self.app, "_update_telegram_dispatcher_pool"):
            self.app._update_telegram_dispatcher_pool()
        if hasattr(self.app, "watcher_refresh"):
            self.app.watcher_refresh()
        self.app.update_overview_card(self)

    def _on_telegram_proxy_toggled(self) -> None:
        val = bool(self.telegram_proxy_var.get() if self.telegram_proxy_var else False)
        self.cfg["telegram_proxy"] = val
        self.cfg["TelegramProxy"] = val
        self.app.save_all()
        if hasattr(self.app, "_update_telegram_dispatcher_pool"):
            self.app._update_telegram_dispatcher_pool()
        if hasattr(self.app, "watcher_refresh"):
            self.app.watcher_refresh()
        self.app.update_overview_card(self)



    def get_order(self) -> float:
        """Return numeric order value (>= 0). Default is 0.0 for port 1015, or global_id for others."""
        if "order" in self.cfg:
            try:
                val = float(self.cfg["order"])
                return max(0.0, val)
            except (ValueError, TypeError):
                pass
        _, port = self.get_listen()
        if str(port) == "1015":
            return 0.0
        return float(self.global_id)

    def set_order(self, new_order: float | int) -> None:
        val = max(0.0, float(new_order))
        was_open = getattr(self.app, "_open_tab_instance", lambda: None)() is self
        self.cfg["order"] = int(val) if val.is_integer() else val
        self.app.sort_instances()
        self.app.save_all()
        self.app.refresh_overview()
        # a new # can move the proxy to another page: its open tab follows it there
        self.app.refresh_current_page_tabs(follow=self if was_open else None)

    def get_display_name(self) -> str:
        """Return configured custom name or fallback to server remark / host."""
        name = str(self.cfg.get("name", "")).strip()
        if name:
            return name
        _, port = self.get_listen()
        if str(port) == "1015":
            return "System Proxy"
        return extract_server_name(self.cfg.get("url", ""))

    def set_name(self, new_name: str) -> None:
        self.cfg["name"] = new_name.strip()
        self.app.save_all()
        self.app.update_overview_card(self)
        self.app.refresh_current_page_tabs()
        if self.name_label and self.name_label.winfo_exists():
            self.name_label.config(text=self.get_display_name())

    def prompt_rename(self) -> None:
        self.app.prompt_rename_proxy(self)

    def prompt_reorder(self) -> None:
        self.app.prompt_reorder_proxy(self)

    def get_group_ids(self, known_ids: Optional[set[str]] = None) -> list[str]:
        """Ids of the groups this proxy is in (empty list = Unsorted)."""
        if known_ids is None:
            known_ids = {g["id"] for g in proxy_groups.load_groups()}
        return proxy_groups.group_ids_of(self.cfg, known_ids)

    def set_group_membership(self, group_id: str, member: bool) -> None:
        """Add this proxy to a group or take it out. Only the reference changes:
        the proxy, its port and its other groups stay as they are."""
        if member:
            changed = proxy_groups.add_group_ref(self.cfg, group_id)
        else:
            changed = proxy_groups.remove_group_ref(self.cfg, group_id)
        if changed:
            self.app.save_all()
            self.app.refresh_overview()
        self._sync_group_selector()

    def clear_groups(self) -> None:
        """Take the proxy out of every group (it becomes Unsorted)."""
        if proxy_groups.group_ids_of(self.cfg):
            proxy_groups.set_group_ids(self.cfg, [])
            self.app.save_all()
            self.app.refresh_overview()
        self._sync_group_selector()

    def _sync_group_selector(self) -> None:
        """Refresh the Proxies-tab group menu: its title and one checkbox per group."""
        btn = getattr(self, "group_menu_btn", None)
        if btn is None:
            return
        try:
            if not btn.winfo_exists():
                return
        except Exception:
            return
        groups = proxy_groups.load_groups()
        member_of = set(self.get_group_ids({g["id"] for g in groups}))
        names = [g["name"] for g in groups if g["id"] in member_of]
        btn.config(text=(f"📁 {', '.join(names)}" if names else f"📂 {t('group_unsorted')}") + "  ▾")

        menu = self.group_menu
        menu.delete(0, tk.END)
        self._group_menu_vars = {}
        for g in groups:
            var = tk.BooleanVar(value=g["id"] in member_of)
            self._group_menu_vars[g["id"]] = var
            menu.add_checkbutton(
                label=g["name"], variable=var,
                command=lambda gid=g["id"], v=var: self.set_group_membership(gid, bool(v.get())),
            )
        if groups:
            menu.add_separator()
        menu.add_command(label=f"📂 {t('group_menu_clear')}", command=self.clear_groups)
        menu.add_command(label=t("group_menu_new"), command=self._create_group_from_tab)

    def _create_group_from_tab(self) -> None:
        group = self.app.prompt_new_group(self.app, suggested=self.app.suggest_group_name())
        if group is not None:
            self.app.on_groups_changed()
            self.set_group_membership(group["id"], True)

    def _cancel_reconnect(self):
        if self._reconnect_timer_id:
            try:
                self.app.after_cancel(self._reconnect_timer_id)
            except Exception:
                pass
            self._reconnect_timer_id = None

    def is_auto_reconnect_enabled(self) -> bool:
        """Check if auto-reconnect / forced reconnect is enabled for this instance / globally."""
        if "auto_reconnect" in self.cfg:
            return bool(self.cfg["auto_reconnect"])
        if "force_restart" in self.cfg:
            return bool(self.cfg["force_restart"])
        return bool(settings_manager.get_setting("auto_reconnect", True))

    def is_force_restart_enabled(self) -> bool:
        return self.is_auto_reconnect_enabled()

    def _schedule_reconnect(self):
        if self._manual_stop:
            return
        # The Watcher decides which proxies are revived (watched + Watcher on); without
        # one (bare ProxyInstance in tests) the old per-proxy switch still applies
        decision = None
        allows = getattr(self.app, "watcher_allows", None)
        if callable(allows):
            decision = allows(self)
        if isinstance(decision, bool):
            if not decision:
                return
        elif not self.is_force_restart_enabled():
            return
        if self.running or (self.process and self.process.poll() is None):
            return

        raw_intervals = settings_manager.get_setting("reconnect_intervals", settings_manager.DEFAULT_RECONNECT_INTERVALS)
        intervals = settings_manager.parse_reconnect_intervals(raw_intervals)
        if not intervals:
            intervals = [10, 15, 30, 60, 120, 180, 30]

        if self._reconnect_attempt < len(intervals):
            delay = intervals[self._reconnect_attempt]
        else:
            delay = intervals[-1]

        self._reconnect_attempt += 1
        self._log(f"Auto-reconnect #{self._reconnect_attempt} scheduled in {delay}s...")
        self._cancel_reconnect()
        self._reconnect_timer_id = self.app.after(int(delay * 1000), self._do_reconnect)

    def _do_reconnect(self):
        self._reconnect_timer_id = None
        if self._manual_stop:
            return
        self._log(f"Auto-reconnecting proxy (attempt #{self._reconnect_attempt})...")
        self.start()

    def _init_geo_from_url(self):
        url = self.cfg.get("url", "")
        hint = geo_ip.extract_country_hint(url)
        if hint["country"] != "Unknown":
            self.geo_info["country"] = hint["country"]
            self.geo_info["flag"] = hint["flag"]

    def get_listen(self) -> tuple[str, str]:
        listen = self.cfg.get("listen", "127.0.0.1:1081")
        h, _, p = listen.rpartition(":")
        return h or "127.0.0.1", p or "1081"

    def get_http_port(self) -> int:
        _, p = self.get_listen()
        try:
            return int(p) + 10000
        except ValueError:
            return 11081

    def build_tab_ui(self, parent: ttk.Notebook) -> tk.Frame:
        """Build the Tkinter frame for this instance tab."""
        bg = C["bg"]
        fg = C["text"]
        px = 12

        self.frame = tk.Frame(parent, bg=bg)

        # 1. Top Panel: Status + Toggle + Close
        top = tk.Frame(self.frame, bg=bg)
        top.pack(fill=tk.X, padx=px, pady=(10, 4))

        self.status_dot = tk.Label(top, text="●", font=("Segoe UI", 16), fg=C["red"], bg=bg)
        self.status_dot.pack(side=tk.LEFT, padx=(0, 6))

        self.status_label = tk.Label(
            top, text=t("status_stopped"), font=("Segoe UI", 11, "bold"), fg=fg, bg=bg
        )
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.toggle_btn = tk.Button(
            top, text=t("btn_on"), font=("Segoe UI", 10, "bold"),
            bg=MAC["control"], fg=MAC["start_fg"], activebackground=MAC["control_hi"],
            activeforeground=MAC["start_fg"],
            relief=tk.FLAT, padx=14, pady=3, command=self.toggle_async,
        )
        self.toggle_btn.pack(side=tk.RIGHT, padx=(8, 0))

        close_btn = tk.Button(
            top, text="✕", font=("Segoe UI", 9, "bold"),
            bg=C["overlay"], fg=C["red"], activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=2, command=self.close_instance,
        )
        close_btn.pack(side=tk.RIGHT, padx=(4, 0))

        # 1.5. Name & Order Bar inside Proxy Tab
        name_bar = tk.Frame(self.frame, bg=bg)
        name_bar.pack(fill=tk.X, padx=px, pady=(2, 4))

        tk.Label(name_bar, text=t("lbl_proxy_name"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).pack(side=tk.LEFT, padx=(0, 4))
        self.name_label = tk.Label(name_bar, text=self.get_display_name(), font=("Segoe UI", 10, "bold"), fg=fg, bg=bg)
        self.name_label.pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(
            name_bar, text="✎", font=("Segoe UI", 9),
            bg=bg, fg=C["subtext"], activebackground=C["hover"], activeforeground=C["text"],
            relief=tk.FLAT, bd=0, padx=4, pady=0, cursor="hand2",
            command=self.prompt_rename
        ).pack(side=tk.LEFT, padx=(0, 14))

        tk.Label(name_bar, text=t("lbl_proxy_order"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).pack(side=tk.LEFT, padx=(0, 4))
        self.order_label = tk.Label(name_bar, text=f"#{format_order(self.get_order())}", font=("Consolas", 10, "bold"), fg=C["blue"], bg=bg)
        self.order_label.pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(
            name_bar, text="🔢", font=("Segoe UI", 9),
            bg=bg, fg=C["subtext"], activebackground=C["hover"], activeforeground=C["text"],
            relief=tk.FLAT, bd=0, padx=4, pady=0, cursor="hand2",
            command=self.prompt_reorder
        ).pack(side=tk.LEFT)

        # 2. Geo IP & Country Zone Card
        geo_box = tk.Frame(self.frame, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        geo_box.pack(fill=tk.X, padx=px, pady=4)

        geo_left = tk.Frame(geo_box, bg=C["card"])
        geo_left.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8, pady=6)

        tk.Label(
            geo_left, text=t("lbl_geo_zone"), font=("Segoe UI", 9, "bold"),
            fg=C["blue"], bg=C["card"]
        ).pack(anchor="w")

        self.geo_card_label = tk.Label(
            geo_left, text=self._format_geo_text(), font=("Segoe UI", 10),
            fg=C["text"], bg=C["card"]
        )
        self.geo_card_label.pack(anchor="w", pady=(2, 0))
        # IP history line (16): globe (green - confirmed in this run), last confirmed IP, date, stable days
        ip_row = tk.Frame(geo_left, bg=C["card"])
        ip_row.pack(anchor="w", pady=(2, 0))
        # click on the globe: the manual check of this node (globe_check.py; wheel while it runs, red 2 s on failure)
        self.ip_globe_label = globe_check.GlobeCanvas(ip_row, bg=C["card"], fg=C["muted"], font=("Segoe UI", 10),
                                                      spin_color=C["blue"],
                                                      on_click=lambda: self.app._globe_check_node(self))
        self.ip_globe_label.pack(side=tk.LEFT)
        Tooltip(self.ip_globe_label.widget, t("globe_check_tip"))
        self.ip_history_label = tk.Label(ip_row, text="", font=("Segoe UI", 9), fg=C["subtext"], bg=C["card"],
                                         cursor="hand2")
        self.ip_history_label.pack(side=tk.LEFT, padx=(4, 0))
        self.ip_history_label.bind("<Button-1>", lambda e: self.app.copy_proxy_ip(self))   # click copies the IP
        self.refresh_ip_labels()

        check_geo_btn = tk.Button(
            geo_box, text=t("btn_check_geo"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
            relief=tk.FLAT, padx=10, pady=3, command=self.check_geo_now,
        )
        check_geo_btn.pack(side=tk.RIGHT, padx=8, pady=6)
        tk.Button(
            geo_box, text=t("btn_ip_history"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
            relief=tk.FLAT, padx=10, pady=3, command=lambda: IpHistoryDialog(self.app, self),
        ).pack(side=tk.RIGHT, padx=(8, 0), pady=6)

        # 3. Network Settings (Host / Port / Free Port)
        settings = tk.Frame(self.frame, bg=bg)
        settings.pack(fill=tk.X, padx=px, pady=4)

        tk.Label(settings, text=t("lbl_host"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).grid(row=0, column=0, sticky="w", padx=(0, 4))
        self.host_entry = tk.Entry(
            settings, font=("Consolas", 10), width=15,
            bg=C["overlay"], fg=fg, insertbackground=fg, relief=tk.FLAT, borderwidth=3,
        )
        self.host_entry.grid(row=0, column=1, sticky="w", padx=(0, 12))
        h, p = self.get_listen()
        self.host_entry.insert(0, h)
        attach_clipboard_and_context_menu(self.host_entry)

        tk.Label(settings, text=t("lbl_port"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).grid(row=0, column=2, sticky="w", padx=(0, 4))
        self.port_entry = tk.Entry(
            settings, font=("Consolas", 10), width=7,
            bg=C["overlay"], fg=fg, insertbackground=fg, relief=tk.FLAT, borderwidth=3,
        )
        self.port_entry.grid(row=0, column=3, sticky="w")
        self.port_entry.insert(0, p)
        attach_clipboard_and_context_menu(self.port_entry)

        free_port_btn = tk.Button(
            settings, text=t("btn_free_port"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["yellow"], activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=2, command=self.free_port,
        )
        free_port_btn.grid(row=0, column=4, sticky="w", padx=(10, 0))

        # 3.5. Killswitch & IP Leak Protection
        ks_frame = tk.Frame(self.frame, bg=bg)
        ks_frame.pack(fill=tk.X, padx=px, pady=(2, 4))

        default_ks = True if str(p) == "1015" else False
        self.killswitch_var = tk.BooleanVar(value=bool(self.cfg.get("killswitch", default_ks)))

        ks_chk = tk.Checkbutton(
            ks_frame, text=f" {t('lbl_killswitch')}", variable=self.killswitch_var,
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_killswitch_toggled,
        )
        ks_chk.pack(side=tk.LEFT)

        self.ks_badge = tk.Label(
            ks_frame,
            text=f"[{t('ks_active')}]" if self.killswitch_var.get() else f"[{t('ks_off')}]",
            font=("Segoe UI", 8, "bold"),
            fg=C["green"] if self.killswitch_var.get() else C["muted"],
            bg=bg,
        )
        self.ks_badge.pack(side=tk.LEFT, padx=(6, 12))

        verify_ks_btn = tk.Button(
            ks_frame, text=t("btn_verify_leak"), font=("Segoe UI", 8),
            bg=C["overlay"], fg=C["subtext"], activebackground=C["hover"], activeforeground=C["text"],
            relief=tk.FLAT, padx=8, pady=1, command=lambda: self.verify_killswitch(manual=True),
        )
        verify_ks_btn.pack(side=tk.LEFT)

        # 3.6. Proxy Role Flags: System_Proxy, Work_Proxy
        flags_frame = tk.Frame(self.frame, bg=bg)
        flags_frame.pack(fill=tk.X, padx=px, pady=(2, 4))

        tk.Label(
            flags_frame, text=t("lbl_proxy_flags"), font=("Segoe UI", 9, "bold"),
            fg=C["subtext"], bg=bg
        ).pack(side=tk.LEFT, padx=(0, 8))

        self.system_proxy_var = tk.BooleanVar(value=self.is_system_proxy())
        sp_chk = tk.Checkbutton(
            flags_frame, text=f" {t('lbl_system_proxy')}", variable=self.system_proxy_var,
            font=("Segoe UI", 9, "bold"), fg=C["yellow"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["yellow"],
            command=self._on_system_proxy_toggled,
        )
        sp_chk.pack(side=tk.LEFT, padx=(0, 12))
        self.sp_chk = sp_chk

        # the node's label from the mods' node tags (e.g. its SystemProfile, SPEC 8.3), shown by
        # refresh_route_lock below when a mod labels the node
        self.claude_info_lbl = tk.Label(flags_frame, text="", font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=bg)
        self.refresh_route_lock()

        self.work_proxy_var = tk.BooleanVar(value=self.is_work_proxy())
        wp_chk = tk.Checkbutton(
            flags_frame, text=f" {t('lbl_work_proxy')}", variable=self.work_proxy_var,
            font=("Segoe UI", 9, "bold"), fg=C["teal"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["teal"],
            command=self._on_work_proxy_toggled,
        )
        wp_chk.pack(side=tk.LEFT, padx=(0, 12))

        self.telegram_proxy_var = tk.BooleanVar(value=self.is_telegram_proxy())
        tp_chk = tk.Checkbutton(
            flags_frame, text=f" {t('lbl_telegram_proxy')}", variable=self.telegram_proxy_var,
            font=("Segoe UI", 9, "bold"), fg=C["peach"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["peach"],
            command=self._on_telegram_proxy_toggled,
        )
        tp_chk.pack(side=tk.LEFT, padx=(0, 12))

        # 3.6. Bridge (other proxies may go through this one) / On-Bridge (go through a bridge) - 15
        self.bridge_node_var = tk.BooleanVar(value=self.is_bridge_node())
        tk.Checkbutton(
            flags_frame, text=f" 🌉 {t('lbl_bridge')}", variable=self.bridge_node_var,
            font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=lambda: self.set_bridge_node(bool(self.bridge_node_var.get())),
        ).pack(side=tk.LEFT, padx=(0, 12))
        # On-Bridge via the node's own service chain (stage 2); the classic "↪ On-Bridge" (set_on_bridge) stays in
        # the code for a roll back, not in the UI
        self.onbridge_chain_var = tk.BooleanVar(value=self.has_onbridge_chain())
        ob_why = self.onbridge_refusal()
        ob_chk = tk.Checkbutton(
            flags_frame, text=f" ⛓ {t('lbl_onbridge_chain')}", variable=self.onbridge_chain_var,
            font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            state=tk.DISABLED if ob_why and not self.has_onbridge_chain() else tk.NORMAL,
            command=lambda: self.app._onbridge_set_many([self], bool(self.onbridge_chain_var.get())),
        )
        ob_chk.pack(side=tk.LEFT, padx=(0, 12))
        if ob_why:                                  # OpenVPN: On-Bridge is not available (15.8 A3) - say why
            Tooltip(ob_chk, ob_why)
        # the node rides a chain (exit node of the mod "Цепочки"): "⛓ On-Bridge · <chain>", a click opens it;
        # its service chain: "→ <bridge now> :<port>", a click opens the bridge setup
        self.chain_bridge_label = tk.Label(flags_frame, text="", font=("Segoe UI", 9, "bold"), fg=C["blue"],
                                           bg=bg, cursor="hand2")
        self.chain_bridge_label.bind("<Button-1>", lambda _e: self._open_my_chain())
        self._chain_bridge_tip = Tooltip(self.chain_bridge_label, "")
        self.refresh_chain_bridge_label()

        # 3.7. Group membership
        group_frame = tk.Frame(self.frame, bg=bg)
        group_frame.pack(fill=tk.X, padx=px, pady=(2, 4))

        tk.Label(
            group_frame, text=t("lbl_group"), font=("Segoe UI", 9, "bold"),
            fg=C["subtext"], bg=bg
        ).pack(side=tk.LEFT, padx=(0, 8))

        # A proxy can be in several groups: a menu of checkboxes, not a single choice
        self.group_menu_btn = tk.Menubutton(
            group_frame, text="", font=("Segoe UI", 9, "bold"), relief=tk.FLAT,
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], activeforeground=C["blue"],
            padx=10, pady=3, cursor="hand2", anchor="w",
        )
        self.group_menu = tk.Menu(
            self.group_menu_btn, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
            selectcolor=MENU_CHECK_COLOR,
        )
        self.group_menu_btn.config(menu=self.group_menu)
        self.group_menu_btn.pack(side=tk.LEFT)
        self._sync_group_selector()

        # 4. Upstream Protocol & Server Configuration
        proto_frame = tk.Frame(self.frame, bg=bg)
        proto_frame.pack(fill=tk.X, padx=px, pady=4)

        # Protocol selector row
        proto_row = tk.Frame(proto_frame, bg=bg)
        proto_row.pack(fill=tk.X, pady=(0, 4))

        tk.Label(
            proto_row, text=t("lbl_protocol"), font=("Segoe UI", 9, "bold"),
            fg=C["subtext"], bg=bg
        ).pack(side=tk.LEFT, padx=(0, 10))

        current_url = self.cfg.get("url", "").strip()
        is_socks = current_url.startswith(("socks5://", "socks://"))
        is_wg = current_url.startswith(("wireguard://", "wg://")) or self.cfg.get("protocol") in ("wireguard", "wg")
        is_ovpn = current_url.startswith(("openvpn://", "ovpn://"))
        is_awg = current_url.startswith(AWG_SCHEMES)
        initial_proto = "openvpn" if is_ovpn else ("amneziawg" if is_awg else ("wireguard" if is_wg else ("socks5" if is_socks else "vless")))
        self.proto_var = tk.StringVar(value=initial_proto)

        rb_vless = tk.Radiobutton(
            proto_row, text=t("proto_vless"), variable=self.proto_var, value="vless",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_proto_changed,
        )
        rb_vless.pack(side=tk.LEFT, padx=(0, 14))

        rb_socks = tk.Radiobutton(
            proto_row, text=t("proto_socks5"), variable=self.proto_var, value="socks5",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_proto_changed,
        )
        rb_socks.pack(side=tk.LEFT, padx=(0, 14))

        rb_wg = tk.Radiobutton(
            proto_row, text=t("proto_wireguard"), variable=self.proto_var, value="wireguard",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_proto_changed,
        )
        rb_wg.pack(side=tk.LEFT, padx=(0, 14))

        rb_awg = tk.Radiobutton(
            proto_row, text=t("proto_amneziawg"), variable=self.proto_var, value="amneziawg",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_proto_changed,
        )
        rb_awg.pack(side=tk.LEFT, padx=(0, 14))

        rb_ovpn = tk.Radiobutton(
            proto_row, text=t("proto_openvpn"), variable=self.proto_var, value="openvpn",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=self._on_proto_changed,
        )
        rb_ovpn.pack(side=tk.LEFT)

        # VLESS Container
        self.vless_container = tk.Frame(proto_frame, bg=bg)
        url_header = tk.Frame(self.vless_container, bg=bg)
        url_header.pack(fill=tk.X)
        tk.Label(url_header, text=t("lbl_vless_url"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=bg).pack(side=tk.LEFT)

        input_row = tk.Frame(self.vless_container, bg=bg)
        input_row.pack(fill=tk.X, pady=(2, 4))

        self.url_entry = tk.Entry(
            input_row, font=("Consolas", 9),
            bg=C["overlay"], fg=fg, insertbackground=fg,
            relief=tk.FLAT, borderwidth=5, show="•",
        )
        self.url_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.url_entry.insert(0, current_url if (not is_socks and not is_wg and not is_ovpn) else "")
        attach_clipboard_and_context_menu(self.url_entry)

        self.eye_btn = tk.Button(
            input_row, text="👁️", font=("Segoe UI", 10),
            bg=C["overlay"], fg=fg, activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=2, command=self.toggle_url_visibility,
        )
        self.eye_btn.pack(side=tk.LEFT, padx=(0, 4))

        copy_btn = tk.Button(
            input_row, text="📋", font=("Segoe UI", 10),
            bg=C["overlay"], fg=fg, activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=2, command=self.copy_url,
        )
        copy_btn.pack(side=tk.LEFT)

        # SOCKS5 Container
        self.socks_container = tk.Frame(proto_frame, bg=bg)

        socks_card = tk.Frame(self.socks_container, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        socks_card.pack(fill=tk.X, pady=(2, 4))

        socks_info = tk.Frame(socks_card, bg=C["card"])
        socks_info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=8)

        tk.Label(
            socks_info, text=t("lbl_socks_summary"), font=("Segoe UI", 9, "bold"),
            fg=C["blue"], bg=C["card"]
        ).pack(anchor="w")

        self.socks_summary_lbl = tk.Label(
            socks_info, text=self._format_socks_summary(), font=("Consolas", 9),
            fg=C["text"], bg=C["card"], justify=tk.LEFT, wraplength=480
        )
        self.socks_summary_lbl.pack(anchor="w", pady=(2, 0))

        socks_btns = tk.Frame(socks_card, bg=C["card"])
        socks_btns.pack(side=tk.RIGHT, padx=8, pady=8)

        edit_socks_btn = tk.Button(
            socks_btns, text=t("btn_edit_socks"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=4, command=self.open_socks_dialog,
        )
        edit_socks_btn.pack(side=tk.LEFT, padx=(0, 6))

        socks_copy_btn = tk.Button(
            socks_btns, text="📋", font=("Segoe UI", 10),
            bg=C["overlay"], fg=fg, activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=3, command=self.copy_url,
        )
        socks_copy_btn.pack(side=tk.LEFT)

        # WireGuard Container
        self.wireguard_container = tk.Frame(proto_frame, bg=bg)

        wg_card = tk.Frame(self.wireguard_container, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        wg_card.pack(fill=tk.X, pady=(2, 4))

        wg_info = tk.Frame(wg_card, bg=C["card"])
        wg_info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=8)

        tk.Label(
            wg_info, text=t("lbl_wireguard_summary"), font=("Segoe UI", 9, "bold"),
            fg=C["blue"], bg=C["card"]
        ).pack(anchor="w")

        self.wireguard_summary_lbl = tk.Label(
            wg_info, text=self._format_wireguard_summary(), font=("Consolas", 9),
            fg=C["text"], bg=C["card"], justify=tk.LEFT, wraplength=480
        )
        self.wireguard_summary_lbl.pack(anchor="w", pady=(2, 0))

        wg_btns = tk.Frame(wg_card, bg=C["card"])
        wg_btns.pack(side=tk.RIGHT, padx=8, pady=8)

        edit_wg_btn = tk.Button(
            wg_btns, text=t("btn_edit_wireguard"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=4, command=self.open_wireguard_dialog,
        )
        edit_wg_btn.pack(side=tk.LEFT, padx=(0, 6))

        wg_copy_btn = tk.Button(
            wg_btns, text="📋", font=("Segoe UI", 10),
            bg=C["overlay"], fg=fg, activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=3, command=self.copy_url,
        )
        wg_copy_btn.pack(side=tk.LEFT)

        # AmneziaWG Container: the WireGuard card, own summary and dialog with obfuscation params
        self.amneziawg_container = tk.Frame(proto_frame, bg=bg)
        awg_card = tk.Frame(self.amneziawg_container, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        awg_card.pack(fill=tk.X, pady=(2, 4))
        awg_info = tk.Frame(awg_card, bg=C["card"])
        awg_info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=8)
        tk.Label(
            awg_info, text=t("lbl_amneziawg_summary"), font=("Segoe UI", 9, "bold"),
            fg=C["blue"], bg=C["card"]
        ).pack(anchor="w")
        self.amneziawg_summary_lbl = tk.Label(
            awg_info, text=self._format_amneziawg_summary(), font=("Consolas", 9),
            fg=C["text"], bg=C["card"], justify=tk.LEFT, wraplength=480
        )
        self.amneziawg_summary_lbl.pack(anchor="w", pady=(2, 0))
        awg_btns = tk.Frame(awg_card, bg=C["card"])
        awg_btns.pack(side=tk.RIGHT, padx=8, pady=8)
        tk.Button(
            awg_btns, text=t("btn_edit_amneziawg"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=4, command=self.open_amneziawg_dialog,
        ).pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(
            awg_btns, text="📋", font=("Segoe UI", 10),
            bg=C["overlay"], fg=fg, activebackground=C["hover"],
            relief=tk.FLAT, padx=8, pady=3, command=self.copy_url,
        ).pack(side=tk.LEFT)

        # OpenVPN Container
        self.openvpn_container = tk.Frame(proto_frame, bg=bg)
        ovpn_card = tk.Frame(self.openvpn_container, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        ovpn_card.pack(fill=tk.X, pady=(2, 4))
        ovpn_info = tk.Frame(ovpn_card, bg=C["card"])
        ovpn_info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=10, pady=8)
        tk.Label(
            ovpn_info, text=t("lbl_openvpn_summary"), font=("Segoe UI", 9, "bold"),
            fg=C["blue"], bg=C["card"]
        ).pack(anchor="w")
        self.openvpn_summary_lbl = tk.Label(
            ovpn_info, text=openvpn_summary(self.cfg.get("url", "")), font=("Consolas", 9),
            fg=C["text"], bg=C["card"], justify=tk.LEFT, wraplength=480
        )
        self.openvpn_summary_lbl.pack(anchor="w", pady=(2, 0))
        ovpn_btns = tk.Frame(ovpn_card, bg=C["card"])
        ovpn_btns.pack(side=tk.RIGHT, padx=8, pady=8)
        tk.Button(
            ovpn_btns, text=t("btn_edit_openvpn"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=4, command=self.open_openvpn_dialog,
        ).pack(side=tk.LEFT)

        # Show active container
        if initial_proto == "openvpn":
            self.openvpn_container.pack(fill=tk.X)
        elif initial_proto == "amneziawg":
            self.amneziawg_container.pack(fill=tk.X)
        elif initial_proto == "wireguard":
            self.wireguard_container.pack(fill=tk.X)
        elif initial_proto == "socks5":
            self.socks_container.pack(fill=tk.X)
        else:
            self.vless_container.pack(fill=tk.X)

        # Common Save & Apply button
        apply_btn = tk.Button(
            proto_frame, text=t("btn_save_apply"), font=("Segoe UI", 9, "bold"),
            bg=C["hover"], fg=fg, activebackground="#585b70",
            relief=tk.FLAT, padx=12, pady=3, command=self.apply,
        )
        apply_btn.pack(anchor="w", pady=(4, 0))

        # 5. Connection Log
        sep = tk.Frame(self.frame, height=1, bg=C["border"])
        sep.pack(fill=tk.X, padx=px, pady=6)

        tk.Label(self.frame, text=t("lbl_log"), font=("Segoe UI", 8), fg=C["muted"], bg=bg).pack(anchor="w", padx=px)

        self.log_text = scrolledtext.ScrolledText(
            self.frame, font=("Consolas", 9),
            bg=C["log_bg"], fg=C["log_fg"], insertbackground=C["log_fg"],
            relief=tk.FLAT, borderwidth=4, state=tk.DISABLED, height=7,
        )
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=px, pady=(2, 8))

        # Populate previous logs
        self.log_text.config(state=tk.NORMAL)
        for line in self.log_lines:
            self.log_text.insert(tk.END, line + "\n")
        self.log_text.see(tk.END)
        self.log_text.config(state=tk.DISABLED)

        # Restore visual status
        self._update_status_ui()
        return self.frame

    def _format_geo_text(self) -> str:
        flag = self.geo_info.get("flag", "🌐")
        country = self.geo_info.get("country", "Unknown")
        ip = self.geo_info.get("ip", "")
        verified = self.geo_info.get("verified", False)

        if verified and ip:
            return t("geo_verified", flag=flag, country=country, ip=ip)
        if country != "Unknown":
            return t("geo_offline_hint", flag=flag, country=country)
        return t("geo_not_checked")

    def _format_socks_summary(self) -> str:
        url = self.cfg.get("url", "").strip()
        if not (url.startswith("socks5://") or url.startswith("socks://")):
            return t("socks_not_configured")
        try:
            from vless2socks.url import parse_socks_url
            srv = parse_socks_url(url)
            name_part = f"[{srv.remark}] " if srv.remark else ""
            user_part = f" • user: {srv.username}" if srv.username else " • no-auth"
            return f"{name_part}{srv.address}:{srv.port} (SOCKS{srv.version}{user_part})"
        except Exception:
            return url

    def _update_socks_summary(self):
        if self.socks_summary_lbl:
            self.socks_summary_lbl.config(text=self._format_socks_summary())

    def set_killswitch(self, val: bool) -> None:
        """Turn the killswitch on/off from anywhere (Overview menu, Proxies tab checkbox)."""
        if self.killswitch_var is not None:
            self.killswitch_var.set(bool(val))
        self._apply_killswitch(bool(val))

    def _on_killswitch_toggled(self):
        self._apply_killswitch(bool(self.killswitch_var.get() if self.killswitch_var else False))

    def set_tun_bypass(self, on: bool) -> None:
        """"Напрямую, мимо TUN" (instances.json "tun_bypass"): while the System TUN is on the node runs
        bin/xray-direct.exe with sendThrough = the physical IP; VlessApp._system_tun_tick restarts it."""
        if on:
            self.cfg["tun_bypass"] = True
        else:
            self.cfg.pop("tun_bypass", None)
        self.app.save_all()
        self.app.update_overview_card(self)
        self._log(f"↗ Напрямую, мимо TUN: {'вкл' if on else 'выкл'}")
        try:
            self.app._system_tun_tick()
        except Exception:
            pass

    def _apply_killswitch(self, val: bool) -> None:
        self.cfg["killswitch"] = val
        if self.ks_badge:
            self.ks_badge.config(
                text=f"[{t('ks_active')}]" if val else f"[{t('ks_off')}]",
                fg=C["green"] if val else C["muted"],
            )
        self.app.save_all()
        self.app.update_overview_card(self)
        status_msg = f"Killswitch {'АКТИВИРОВАН (весь трафик привязан к прокси, утечки блокируются)' if val else 'ВЫКЛЮЧЕН'}."
        self._log(status_msg)
        if val and self.running:
            self.verify_killswitch(manual=False)

    def verify_killswitch(self, manual: bool = False, sync: bool = False):
        """Active leak verification: compare real ISP IP vs proxy exit IP."""
        if not self.running:
            if manual:
                messagebox.showinfo("Killswitch", "Запустите прокси перед проверкой утечки.", parent=self.app)
            return

        host, port_str = self.get_listen()
        try:
            port = int(port_str)
        except ValueError:
            port = 1081

        def worker():
            from vless2socks.ipcheck import check_ip_leak, is_system_tun_active
            # A handful at a time: with dozens of killswitch proxies starting together, every
            # check at once meant a burst of connections and route lookups
            with _LEAK_CHECK_SLOTS:
                self._log("🛡️ [KILLSWITCH] Проверка защиты от утечек...")
                is_leak, direct_ip, tunnel_ip, msg = check_ip_leak(host, port)
                # Looked up here, in the worker: on_done runs on the GUI thread
                system_tun = is_system_tun_active() if is_leak else False

            def on_done():
                if is_leak:
                    if system_tun:
                        self._log(f"ℹ️ [KILLSWITCH] Обнаружен системный туннель (Throne). Выходной IP ({tunnel_ip}) совпадает с системным. Прокси продолжает безопасную работу.")
                        return
                    self._log(f"⚠️ [KILLSWITCH ALERT] УТЕЧКА ОБНАРУЖЕНА! Реальный IP ({direct_ip}) == IP прокси ({tunnel_ip})")
                    self._log("🛡️ [KILLSWITCH] Немедленная остановка прокси для предотвращения утечки!")
                    self.stop_async(callback=lambda *_: self._set_state("error"))
                elif tunnel_ip and direct_ip and tunnel_ip != direct_ip:
                    self._log(f"✓ [KILLSWITCH SAFE] Реальный IP: {direct_ip} != Выходной IP: {tunnel_ip}. Утечек нет.")
                    if manual:
                        messagebox.showinfo(
                            "Killswitch",
                            t("killswitch_verified_safe", real_ip=direct_ip, exit_ip=tunnel_ip),
                            parent=self.app,
                        )
                else:
                    self._log(f"ℹ️ [KILLSWITCH] Статус проверки: {msg}")
                    if manual:
                        messagebox.showinfo("Killswitch", f"Статус проверки:\n{msg}", parent=self.app)

            if sync:
                on_done()
            else:
                target = self.frame if self.frame else self.app
                try:
                    target.after(0, on_done)
                except Exception:
                    on_done()

        if sync:
            worker()
            return None

        return submit_killswitch(worker)

    def _format_wireguard_summary(self) -> str:
        url = self.cfg.get("url", "").strip()
        if not (url.startswith(("wireguard://", "wg://")) or self.cfg.get("protocol") in ("wireguard", "wg")):
            return t("wireguard_not_configured")
        try:
            from vless2socks.url import parse_wireguard_url, server_from_mapping
            if url.startswith(("wireguard://", "wg://")):
                srv = parse_wireguard_url(url)
            else:
                srv = server_from_mapping(self.cfg)
            name_part = f"[{srv.remark}] " if srv.remark else ""
            ip_part = f" • IP: {','.join(srv.local_address)}" if srv.local_address else ""
            al_count = len(srv.allowed_ips) if getattr(srv, "allowed_ips", None) else 0
            al_part = f" • Allowed: {al_count} subnets" if al_count else ""
            return f"{name_part}{srv.address}:{srv.port} (WireGuard{ip_part}{al_part})"
        except Exception:
            return url

    def _update_wireguard_summary(self):
        if self.wireguard_summary_lbl:
            self.wireguard_summary_lbl.config(text=self._format_wireguard_summary())

    def _format_amneziawg_summary(self) -> str:
        url = self.cfg.get("url", "").strip()
        if not url.startswith(AWG_SCHEMES):
            return t("amneziawg_not_configured")
        try:
            from vless2socks.url import parse_amneziawg_url
            srv = parse_amneziawg_url(url)
            name_part = f"[{srv.remark}] " if srv.remark else ""
            ip_part = f" • IP: {','.join(srv.local_address)}" if srv.local_address else ""
            obfs = f" • obfuscation: {len(srv.awg)} params" if srv.awg else " • no obfuscation"
            al_count = len(srv.allowed_ips) if srv.allowed_ips else 0
            al_part = f" • Allowed: {al_count} subnets" if al_count else ""
            return f"{name_part}{srv.address}:{srv.port} (AmneziaWG{ip_part}{obfs}{al_part})"
        except Exception:
            return url

    def _update_amneziawg_summary(self):
        if self.amneziawg_summary_lbl:
            self.amneziawg_summary_lbl.config(text=self._format_amneziawg_summary())

    def open_openvpn_dialog(self):
        open_openvpn_dialog(self.app, C, self.cfg, openvpn_profile_dir(ROOT_DIR, self.global_id),
                            self._apply_openvpn_server)

    def _apply_openvpn_server(self, srv) -> None:
        """Use `srv` (vless2socks.url.OpenVPNServer) as this proxy's upstream."""
        self.cfg["url"] = srv.to_url()
        if srv.remark:
            self.cfg["name"] = srv.remark
        if self.proto_var:
            self.proto_var.set("openvpn")
        if self.openvpn_summary_lbl:
            self.openvpn_summary_lbl.config(text=openvpn_summary(self.cfg["url"]))
        self._init_geo_from_url()
        self.app.save_all()
        self.app.refresh_current_page_tabs()
        self.app.refresh_overview()
        self._log(f"Configured OpenVPN: {srv.describe()}")

    def _show_proto_container(self, val: str) -> None:
        """Show only the upstream card of protocol `val`."""
        boxes = {
            "vless": self.vless_container, "socks5": self.socks_container,
            "wireguard": self.wireguard_container, "amneziawg": self.amneziawg_container,
            "openvpn": self.openvpn_container,
        }
        for name, box in boxes.items():
            if box and name != val:
                box.pack_forget()
        box = boxes.get(val) or self.vless_container
        if box:
            box.pack(fill=tk.X)
        if val == "wireguard":
            self._update_wireguard_summary()
        elif val == "amneziawg":
            self._update_amneziawg_summary()
        elif val == "socks5":
            self._update_socks_summary()

    def _on_proto_changed(self):
        val = self.proto_var.get() if self.proto_var else "vless"
        self._show_proto_container(val)
        curr_url = self.cfg.get("url", "").strip()
        if val == "openvpn":
            if not curr_url.startswith(("openvpn://", "ovpn://")):
                self.open_openvpn_dialog()
        elif val == "wireguard":
            if not (curr_url.startswith(("wireguard://", "wg://")) or self.cfg.get("protocol") in ("wireguard", "wg")):
                self.open_wireguard_dialog()
        elif val == "amneziawg":
            if not curr_url.startswith(AWG_SCHEMES):
                self.open_amneziawg_dialog()
        elif val == "socks5":
            if not curr_url.startswith(("socks5://", "socks://")):
                self.open_socks_dialog()

    def _apply_socks_server(self, srv) -> None:
        """Use `srv` (vless2socks.url.SocksServer) as this proxy's SOCKS5 upstream."""
        self.cfg["url"] = srv.to_url()
        if self.proto_var:
            self.proto_var.set("socks5")
        self._update_socks_summary()
        self._init_geo_from_url()
        self.app.save_all()
        self.app.refresh_current_page_tabs()
        self.app.refresh_overview()
        self._log(f"Configured SOCKS5 upstream: {srv.describe()}")

    def apply_socks_link(self, text: str) -> Optional[str]:
        """Parse a pasted socks5:// link and apply it. Returns None, or the error text."""
        from vless2socks.url import parse_socks_link
        try:
            srv = parse_socks_link(text)
        except Exception as err:
            return str(err)
        self._apply_socks_server(srv)
        return None

    def open_socks_dialog(self):
        """"Configure SOCKS5": first a choice - 1) paste a socks5:// link, 2) the field editor."""
        dlg = tk.Toplevel(self.app)
        self._socks_choice_dlg = dlg
        dlg.title(t("dlg_socks_choose_title"))
        dlg.resizable(False, False)
        dlg.configure(bg=C["bg"])
        dlg.transient(self.app)
        dlg.grab_set()

        # 1. Paste a link
        grp_link = tk.LabelFrame(
            dlg, text=f" {t('socks_opt_link')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE,
        )
        grp_link.pack(fill=tk.X, padx=14, pady=(12, 6))
        tk.Label(grp_link, text=t("socks_opt_link_hint"), font=("Segoe UI", 8), fg=C["subtext"],
                 bg=C["bg"], justify=tk.LEFT).pack(anchor="w", padx=12, pady=(8, 4))
        link_ent = tk.Entry(grp_link, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=46)
        link_ent.pack(fill=tk.X, padx=12, pady=(0, 4))
        attach_clipboard_and_context_menu(link_ent)
        self._socks_link_entry = link_ent
        err_lbl = tk.Label(grp_link, text="", font=("Segoe UI", 8), fg=C["red"], bg=C["bg"],
                           justify=tk.LEFT, wraplength=440)
        err_lbl.pack(anchor="w", padx=12)
        self._socks_link_error = err_lbl

        # grey example while the field is empty and not focused
        placeholder = SOCKS_LINK_PLACEHOLDER
        state = {"ph": False}

        def show_placeholder(_e=None):
            if not link_ent.get():
                state["ph"] = True
                link_ent.insert(0, placeholder)
                link_ent.config(fg=C["muted"])

        def hide_placeholder(_e=None):
            if state["ph"]:
                state["ph"] = False
                link_ent.delete(0, tk.END)
                link_ent.config(fg=C["text"])

        def link_text() -> str:
            text = link_ent.get()
            if state["ph"]:
                # text added next to the example without clearing it first: drop the example
                return text.replace(placeholder, "", 1).strip() if text != placeholder else ""
            return text

        # any way of starting to type or paste removes the example first (a paste from the
        # right-click menu does not always move the focus into the field)
        for seq in ("<FocusIn>", "<Button-1>", "<Button-3>", "<<Paste>>", "<Key>"):
            link_ent.bind(seq, hide_placeholder, add="+")
        link_ent.bind("<FocusOut>", show_placeholder, add="+")
        self._socks_link_text = link_text

        def apply_link(_e=None):
            error = self.apply_socks_link(link_text())
            if error:
                err_lbl.config(text=t("msg_socks_link_bad", err=error))
                link_ent.focus_set()
                return
            dlg.destroy()

        tk.Button(
            grp_link, text=t("btn_socks_apply_link"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"], relief=tk.FLAT,
            padx=14, pady=3, command=apply_link,
        ).pack(anchor="e", padx=12, pady=(4, 10))
        link_ent.bind("<Return>", apply_link)

        # 2. The field editor (the old dialog)
        grp_manual = tk.LabelFrame(
            dlg, text=f" {t('socks_opt_manual')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE,
        )
        grp_manual.pack(fill=tk.X, padx=14, pady=6)

        def open_manual():
            dlg.destroy()
            self.open_socks_manual_dialog()

        tk.Label(grp_manual, text=t("socks_opt_manual_hint"), font=("Segoe UI", 8), fg=C["subtext"],
                 bg=C["bg"], justify=tk.LEFT).pack(side=tk.LEFT, padx=12, pady=10)
        tk.Button(
            grp_manual, text=t("btn_socks_manual"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["text"], activebackground=C["hover"], relief=tk.GROOVE, bd=1,
            padx=12, pady=3, command=open_manual,
        ).pack(side=tk.RIGHT, padx=12, pady=10)

        btn_bar = tk.Frame(dlg, bg=C["bg"])
        btn_bar.pack(fill=tk.X, padx=14, pady=(6, 12))
        tk.Button(
            btn_bar, text=t("btn_cancel"), font=("Segoe UI", 9), bg=C["card"], fg=C["text"],
            activebackground=C["hover"], relief=tk.GROOVE, bd=1, padx=16, pady=4, command=dlg.destroy,
        ).pack(side=tk.RIGHT)
        dlg.bind("<Escape>", lambda e: dlg.destroy())

        # a socks link already on the clipboard is offered right away
        clip = ""
        try:
            clip = clipboard_text(self.app).strip()
        except Exception:
            pass
        if clip.lower().startswith(("socks5://", "socks5h://", "socks://")) and "\n" not in clip:
            link_ent.insert(0, clip)
            link_ent.focus_set()
            link_ent.select_range(0, tk.END)
        else:
            show_placeholder()
            btn_bar.focus_set()

        dlg.update_idletasks()
        try:
            x = self.app.winfo_x() + (self.app.winfo_width() - dlg.winfo_reqwidth()) // 2
            y = self.app.winfo_y() + (self.app.winfo_height() - dlg.winfo_reqheight()) // 2
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

    def open_socks_manual_dialog(self):
        """SOCKS5 field editor: name, address, port, version, login, password."""
        from vless2socks.url import parse_socks_url, SocksServer

        url = self.cfg.get("url", "").strip()
        init_name = ""
        init_addr = ""
        init_port = ""
        init_ver = "5"
        init_user = ""
        init_pass = ""

        if url.startswith(("socks5://", "socks://")):
            try:
                srv = parse_socks_url(url)
                init_name = srv.remark
                init_addr = srv.address
                init_port = str(srv.port) if srv.port else ""
                init_ver = str(srv.version or 5)
                init_user = srv.username
                init_pass = srv.password
            except Exception:
                pass

        dlg = tk.Toplevel(self.app)
        dlg.title(t("dlg_socks_title"))
        dlg.geometry("420x460")
        dlg.resizable(False, False)
        dlg.configure(bg=C["bg"])
        dlg.transient(self.app)
        dlg.grab_set()

        try:
            x = self.app.winfo_x() + (self.app.winfo_width() - 420) // 2
            y = self.app.winfo_y() + (self.app.winfo_height() - 460) // 2
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        # ── Group: Common ─────────────────────────────────────────────
        grp_common = tk.LabelFrame(
            dlg, text=f" {t('grp_common')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE
        )
        grp_common.pack(fill=tk.X, padx=14, pady=(12, 6))

        tk.Label(grp_common, text=t("lbl_name"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=0, column=0, sticky="w", padx=(12, 10), pady=(10, 4)
        )
        name_ent = tk.Entry(grp_common, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=30)
        name_ent.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(10, 4))
        name_ent.insert(0, init_name)
        attach_clipboard_and_context_menu(name_ent)

        tk.Label(grp_common, text=t("lbl_address"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=1, column=0, sticky="w", padx=(12, 10), pady=4
        )
        addr_ent = tk.Entry(grp_common, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=30)
        addr_ent.grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=4)
        addr_ent.insert(0, init_addr)
        attach_clipboard_and_context_menu(addr_ent)

        tk.Label(grp_common, text=t("lbl_port_field"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=2, column=0, sticky="w", padx=(12, 10), pady=4
        )
        port_ent = tk.Entry(grp_common, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=30)
        port_ent.grid(row=2, column=1, sticky="ew", padx=(0, 12), pady=4)
        port_ent.insert(0, init_port)
        attach_clipboard_and_context_menu(port_ent)

        adv_btn = tk.Button(
            grp_common, text=t("btn_advanced_settings"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["subtext"], activebackground=C["hover"], activeforeground=C["text"],
            relief=tk.GROOVE, bd=1, padx=10, pady=3,
            command=lambda: messagebox.showinfo("vless2socks", "Advanced Settings:\nStandard SOCKS5 with full TCP & UDP stream tunneling via Xray.", parent=dlg),
        )
        adv_btn.grid(row=3, column=0, columnspan=2, sticky="ew", padx=12, pady=(8, 12))

        # ── Group: Socks ──────────────────────────────────────────────
        grp_socks = tk.LabelFrame(
            dlg, text=f" {t('grp_socks')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE
        )
        grp_socks.pack(fill=tk.X, padx=14, pady=6)

        tk.Label(grp_socks, text=t("lbl_version"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=0, column=0, sticky="w", padx=(12, 10), pady=(10, 4)
        )
        ver_cb = ttk.Combobox(grp_socks, values=["5"], state="readonly", font=("Consolas", 10), width=28)
        ver_cb.set(init_ver if init_ver == "5" else "5")
        ver_cb.grid(row=0, column=1, sticky="ew", padx=(0, 12), pady=(10, 4))

        tk.Label(grp_socks, text=t("lbl_username"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=1, column=0, sticky="w", padx=(12, 10), pady=4
        )
        user_ent = tk.Entry(grp_socks, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=30)
        user_ent.grid(row=1, column=1, sticky="ew", padx=(0, 12), pady=4)
        user_ent.insert(0, init_user)
        attach_clipboard_and_context_menu(user_ent)

        tk.Label(grp_socks, text=t("lbl_password"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=2, column=0, sticky="w", padx=(12, 10), pady=(4, 12)
        )
        pass_ent = tk.Entry(grp_socks, font=("Consolas", 10), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=30)
        pass_ent.grid(row=2, column=1, sticky="ew", padx=(0, 12), pady=(4, 12))
        pass_ent.insert(0, init_pass)
        attach_clipboard_and_context_menu(pass_ent)

        # ── Buttons: OK & Cancel ──────────────────────────────────────
        btn_bar = tk.Frame(dlg, bg=C["bg"])
        btn_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=14)

        def on_ok():
            addr = addr_ent.get().strip()
            p_val = port_ent.get().strip()
            name_val = name_ent.get().strip()
            user_val = user_ent.get().strip()
            pass_val = pass_ent.get().strip()

            if not addr:
                messagebox.showwarning("vless2socks", t("msg_addr_required"), parent=dlg)
                addr_ent.focus_set()
                return

            try:
                p_int = int(p_val)
                if not (1 <= p_int <= 65535):
                    raise ValueError()
            except ValueError:
                messagebox.showwarning("vless2socks", t("msg_port_required"), parent=dlg)
                port_ent.focus_set()
                return

            srv = SocksServer(
                address=addr,
                port=p_int,
                username=user_val,
                password=pass_val,
                version=5,
                remark=name_val,
            )
            self._apply_socks_server(srv)
            dlg.destroy()

        cancel_btn = tk.Button(
            btn_bar, text=t("btn_cancel"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["text"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=1, padx=16, pady=4, command=dlg.destroy,
        )
        cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))

        ok_btn = tk.Button(
            btn_bar, text=t("btn_ok"), font=("Segoe UI", 9, "bold"),
            bg=C["card"], fg=C["blue"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=2, highlightthickness=1, highlightbackground=C["blue"],
            padx=20, pady=4, command=on_ok,
        )
        ok_btn.pack(side=tk.RIGHT)

        dlg.bind("<Return>", lambda e: on_ok())
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        addr_ent.focus_set()

    def open_amneziawg_dialog(self, prefill=None):
        """AmneziaWG editor: the WireGuard dialog plus the obfuscation parameters (Jc, S1, H1...)."""
        self.open_wireguard_dialog(kind="amneziawg", prefill=prefill)

    def open_wireguard_dialog(self, kind: str = "wireguard", prefill=None):
        """Open WireGuard / AmneziaWG configuration editor and .conf importer dialog."""
        from vless2socks.url import (
            AmneziaWGServer, WireGuardServer, parse_awg_text, parse_proxy_url,
            parse_wireguard_conf, parse_wireguard_url, server_from_mapping,
        )
        import tkinter.filedialog as fd

        is_awg = kind == "amneziawg"
        dlg_name = "AmneziaWG" if is_awg else "WireGuard"

        url = self.cfg.get("url", "").strip()
        init_name = self.cfg.get("name", "")
        init_addr = ""
        init_port = "51820"
        init_priv = ""
        init_peer_pub = ""
        init_local_ip = "10.0.0.2/32"
        init_allowed_ips = ""
        init_keepalive = ""
        init_dns = ""
        init_psk = ""
        init_mtu = "1420"

        init_awg = ""
        srv = prefill
        if srv is None:
            try:
                if url.startswith(("wireguard://", "wg://") + AWG_SCHEMES) or "[interface]" in url.lower():
                    srv = parse_proxy_url(url, strict=False)
                elif self.cfg.get("protocol") in ("wireguard", "wg"):
                    srv = server_from_mapping(self.cfg)
            except Exception:
                srv = None
        # The other WireGuard flavour's keys and addresses are kept when switching the protocol.
        if isinstance(srv, WireGuardServer):
            init_name = srv.remark or init_name
            init_addr = srv.address
            init_port = str(srv.port or 51820)
            init_priv = srv.secret_key
            init_peer_pub = srv.peer_public_key
            init_local_ip = ",".join(srv.local_address) if srv.local_address else "10.0.0.2/32"
            init_allowed_ips = ",".join(srv.allowed_ips) if srv.allowed_ips else ""
            init_keepalive = str(srv.keep_alive) if srv.keep_alive else ""
            init_dns = ",".join(srv.dns) if srv.dns else ""
            init_psk = srv.preshared_key
            init_mtu = str(srv.mtu or 1420)
            if isinstance(srv, AmneziaWGServer):
                init_awg = srv.awg_text()

        dlg = tk.Toplevel(self.app)
        dlg.title(t("dlg_amneziawg_title") if is_awg else t("dlg_wireguard_title"))
        dlg_h = 680
        if is_awg:
            try:
                dlg_h = min(780, max(680, dlg.winfo_screenheight() - 80))
            except Exception:
                dlg_h = 780
        dlg.geometry(f"520x{dlg_h}")
        dlg.resizable(False, False)
        dlg.configure(bg=C["bg"])
        dlg.transient(self.app)
        dlg.grab_set()

        try:
            x = self.app.winfo_x() + (self.app.winfo_width() - 520) // 2
            y = self.app.winfo_y() + (self.app.winfo_height() - dlg_h) // 2
            dlg.geometry(f"+{max(0, x)}+{max(0, y)}")
        except Exception:
            pass

        # ── Group: Interface (Local Client) ───────────────────────────
        grp_iface = tk.LabelFrame(
            dlg, text=f" {t('grp_wireguard_interface')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE
        )
        grp_iface.pack(fill=tk.X, padx=14, pady=(10, 4))

        tk.Label(grp_iface, text=t("lbl_private_key"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=0, column=0, sticky="w", padx=(10, 8), pady=(6, 2)
        )
        priv_ent = tk.Entry(grp_iface, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        priv_ent.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=(6, 2))
        priv_ent.insert(0, init_priv)
        attach_clipboard_and_context_menu(priv_ent)

        tk.Label(grp_iface, text=t("lbl_local_ip"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=1, column=0, sticky="w", padx=(10, 8), pady=2
        )
        lip_ent = tk.Entry(grp_iface, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                           insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        lip_ent.grid(row=1, column=1, sticky="ew", padx=(0, 10), pady=2)
        lip_ent.insert(0, init_local_ip)
        attach_clipboard_and_context_menu(lip_ent)

        tk.Label(grp_iface, text=t("lbl_dns"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=2, column=0, sticky="w", padx=(10, 8), pady=2
        )
        dns_ent = tk.Entry(grp_iface, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                           insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        dns_ent.grid(row=2, column=1, sticky="ew", padx=(0, 10), pady=2)
        dns_ent.insert(0, init_dns)
        attach_clipboard_and_context_menu(dns_ent)

        tk.Label(grp_iface, text=t("lbl_mtu"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=3, column=0, sticky="w", padx=(10, 8), pady=(2, 6)
        )
        mtu_ent = tk.Entry(grp_iface, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                           insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        mtu_ent.grid(row=3, column=1, sticky="ew", padx=(0, 10), pady=(2, 6))
        mtu_ent.insert(0, init_mtu)
        attach_clipboard_and_context_menu(mtu_ent)

        # ── Group: Peer (WireGuard Server) ───────────────────────────
        grp_peer = tk.LabelFrame(
            dlg, text=f" {t('grp_wireguard_peer')} ", font=("Segoe UI", 9, "bold"),
            bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE
        )
        grp_peer.pack(fill=tk.X, padx=14, pady=4)

        tk.Label(grp_peer, text=t("lbl_peer_public_key"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=0, column=0, sticky="w", padx=(10, 8), pady=(6, 2)
        )
        pub_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                           insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        pub_ent.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=(6, 2))
        pub_ent.insert(0, init_peer_pub)
        attach_clipboard_and_context_menu(pub_ent)

        tk.Label(grp_peer, text=t("lbl_endpoint_address"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=1, column=0, sticky="w", padx=(10, 8), pady=2
        )
        addr_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        addr_ent.grid(row=1, column=1, sticky="ew", padx=(0, 10), pady=2)
        addr_ent.insert(0, init_addr)
        attach_clipboard_and_context_menu(addr_ent)

        tk.Label(grp_peer, text=t("lbl_endpoint_port"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=2, column=0, sticky="w", padx=(10, 8), pady=2
        )
        port_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        port_ent.grid(row=2, column=1, sticky="ew", padx=(0, 10), pady=2)
        port_ent.insert(0, init_port)
        attach_clipboard_and_context_menu(port_ent)

        tk.Label(grp_peer, text=t("lbl_preshared_key"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=3, column=0, sticky="w", padx=(10, 8), pady=2
        )
        psk_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                           insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        psk_ent.grid(row=3, column=1, sticky="ew", padx=(0, 10), pady=2)
        psk_ent.insert(0, init_psk)
        attach_clipboard_and_context_menu(psk_ent)

        tk.Label(grp_peer, text=t("lbl_allowed_ips"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=4, column=0, sticky="w", padx=(10, 8), pady=2
        )
        allowed_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                               insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        allowed_ent.grid(row=4, column=1, sticky="ew", padx=(0, 10), pady=2)
        allowed_ent.insert(0, init_allowed_ips)
        attach_clipboard_and_context_menu(allowed_ent)

        tk.Label(grp_peer, text=t("lbl_persistent_keepalive"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).grid(
            row=5, column=0, sticky="w", padx=(10, 8), pady=(2, 6)
        )
        keepalive_ent = tk.Entry(grp_peer, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                                 insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=34)
        keepalive_ent.grid(row=5, column=1, sticky="ew", padx=(0, 10), pady=(2, 6))
        keepalive_ent.insert(0, init_keepalive)
        attach_clipboard_and_context_menu(keepalive_ent)

        # ── Group: AmneziaWG obfuscation ──────────────────────────────
        awg_txt = None
        if is_awg:
            grp_awg = tk.LabelFrame(
                dlg, text=f" {t('grp_amneziawg_obfs')} ", font=("Segoe UI", 9, "bold"),
                bg=C["bg"], fg=C["text"], bd=1, relief=tk.GROOVE
            )
            grp_awg.pack(fill=tk.X, padx=14, pady=4)
            tk.Label(grp_awg, text=t("lbl_amneziawg_hint"), font=("Segoe UI", 8), fg=C["subtext"],
                     bg=C["bg"], justify=tk.LEFT, wraplength=470).pack(anchor="w", padx=10, pady=(4, 2))
            awg_txt = tk.Text(grp_awg, height=6, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                              insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=60, wrap=tk.NONE)
            awg_txt.pack(fill=tk.X, padx=10, pady=(0, 6))
            awg_txt.insert("1.0", init_awg)
            try:
                attach_clipboard_and_context_menu(awg_txt)
            except Exception:
                pass

        # ── Group: Common & Actions ────────────────────────────────────
        grp_cmn = tk.Frame(dlg, bg=C["bg"])
        grp_cmn.pack(fill=tk.X, padx=14, pady=(6, 2))

        tk.Label(grp_cmn, text=t("lbl_name"), font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"]).pack(side=tk.LEFT, padx=(4, 6))
        name_ent = tk.Entry(grp_cmn, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
                            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=16)
        name_ent.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        name_ent.insert(0, init_name)
        attach_clipboard_and_context_menu(name_ent)

        def make_srv(**kw) -> WireGuardServer:
            if is_awg:
                return AmneziaWGServer(awg=parse_awg_text(awg_txt.get("1.0", tk.END)), **kw)
            return WireGuardServer(**kw)

        def switch_to_awg(s) -> bool:
            """An AmneziaWG .conf in the WireGuard dialog: reopen it as AmneziaWG (plain WG can't talk to it)."""
            if is_awg or not isinstance(s, AmneziaWGServer):
                return False
            messagebox.showinfo(dlg_name, t("msg_awg_detected"), parent=dlg)
            dlg.destroy()
            if self.proto_var:
                self.proto_var.set("amneziawg")
            self._show_proto_container("amneziawg")
            self.open_amneziawg_dialog(prefill=s)
            return True

        def populate_from_srv(s: WireGuardServer):
            if awg_txt is not None and isinstance(s, AmneziaWGServer) and s.awg:
                awg_txt.delete("1.0", tk.END)
                awg_txt.insert("1.0", s.awg_text())
            if s.secret_key:
                priv_ent.delete(0, tk.END)
                priv_ent.insert(0, s.secret_key)
            if s.local_address:
                lip_ent.delete(0, tk.END)
                lip_ent.insert(0, ",".join(s.local_address))
            if getattr(s, "dns", None):
                dns_ent.delete(0, tk.END)
                dns_ent.insert(0, ",".join(s.dns))
            if s.mtu:
                mtu_ent.delete(0, tk.END)
                mtu_ent.insert(0, str(s.mtu))
            if s.peer_public_key:
                pub_ent.delete(0, tk.END)
                pub_ent.insert(0, s.peer_public_key)
            if s.address:
                addr_ent.delete(0, tk.END)
                addr_ent.insert(0, s.address)
            if s.port:
                port_ent.delete(0, tk.END)
                port_ent.insert(0, str(s.port))
            if s.preshared_key:
                psk_ent.delete(0, tk.END)
                psk_ent.insert(0, s.preshared_key)
            if getattr(s, "allowed_ips", None):
                allowed_ent.delete(0, tk.END)
                allowed_ent.insert(0, ",".join(s.allowed_ips))
            if getattr(s, "keep_alive", None):
                keepalive_ent.delete(0, tk.END)
                keepalive_ent.insert(0, str(s.keep_alive))
            if s.remark and not name_ent.get().strip():
                name_ent.delete(0, tk.END)
                name_ent.insert(0, s.remark)

        def build_current_srv() -> WireGuardServer:
            addr = addr_ent.get().strip()
            p_val = port_ent.get().strip()
            priv = priv_ent.get().strip()
            pub = pub_ent.get().strip()
            lip = lip_ent.get().strip()
            psk = psk_ent.get().strip()
            mtu_val = mtu_ent.get().strip()
            keep_val = keepalive_ent.get().strip()
            dns_val = dns_ent.get().strip()
            name_val = name_ent.get().strip()

            p_int = int(p_val) if p_val.isdigit() else 51820
            mtu_int = int(mtu_val) if mtu_val.isdigit() else 1420
            keep_int = int(keep_val) if keep_val.isdigit() else 0
            addrs = [a.strip() for a in lip.split(",") if a.strip()] or ["10.0.0.2/32"]
            allowed_list = [a.strip() for a in allowed_ent.get().strip().split(",") if a.strip()]
            dns_list = [d.strip() for d in dns_val.split(",") if d.strip()]

            return make_srv(
                address=addr,
                port=p_int,
                secret_key=priv,
                peer_public_key=pub,
                local_address=addrs,
                allowed_ips=allowed_list,
                preshared_key=psk,
                mtu=mtu_int,
                keep_alive=keep_int,
                dns=dns_list,
                remark=name_val,
            )

        def import_conf():
            file_path = fd.askopenfilename(
                title=f"{dlg_name} .conf",
                filetypes=[(f"{dlg_name} Config (*.conf)", "*.conf"), ("All files", "*.*")],
                parent=dlg,
            )
            if not file_path:
                return
            try:
                s = parse_wireguard_conf(file_path, strict=False)
                if switch_to_awg(s):
                    return
                populate_from_srv(s)
                if not name_ent.get().strip():
                    name_ent.insert(0, Path(file_path).stem)
            except Exception as e:
                messagebox.showerror(dlg_name, f"{t('msg_invalid_conf')}:\n{e}", parent=dlg)

        def paste_conf():
            try:
                raw_text = clipboard_text(dlg).strip()
            except Exception:
                messagebox.showwarning(dlg_name, "Буфер обмена пуст или недоступен", parent=dlg)
                return
            if not raw_text:
                return
            try:
                if "[interface]" in raw_text.lower():
                    s = parse_wireguard_conf(raw_text, strict=False)
                elif raw_text.startswith(("wireguard://", "wg://") + AWG_SCHEMES):
                    s = parse_proxy_url(raw_text, strict=False)
                else:
                    p = Path(raw_text.strip('"').strip("'"))
                    if p.exists() and p.is_file():
                        s = parse_wireguard_conf(p, strict=False)
                    else:
                        s = parse_wireguard_conf(raw_text, strict=False)
                if switch_to_awg(s):
                    return
                populate_from_srv(s)
            except Exception as e:
                messagebox.showerror(dlg_name, f"Не удалось разобрать конфигурацию:\n{e}", parent=dlg)

        def export_conf():
            try:
                s = build_current_srv()
                conf_text = s.to_conf()
                dlg.clipboard_clear()
                dlg.clipboard_append(conf_text)
                messagebox.showinfo(dlg_name, f"Конфигурация в формате {dlg_name} .conf скопирована в буфер обмена!", parent=dlg)
            except Exception as e:
                messagebox.showerror(dlg_name, f"Ошибка экспорта:\n{e}", parent=dlg)

        # ── Toolbar: Import / Paste / Export ───────────────────────────
        toolbar = tk.Frame(dlg, bg=C["bg"])
        toolbar.pack(fill=tk.X, padx=14, pady=(4, 6))

        imp_btn = tk.Button(
            toolbar, text=t("btn_import_conf"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["text"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=1, padx=8, pady=3, command=import_conf,
        )
        imp_btn.pack(side=tk.LEFT, padx=(0, 6))

        paste_btn = tk.Button(
            toolbar, text=t("btn_paste_conf"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["text"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=1, padx=8, pady=3, command=paste_conf,
        )
        paste_btn.pack(side=tk.LEFT, padx=(0, 6))

        exp_btn = tk.Button(
            toolbar, text=t("btn_export_conf"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["subtext"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=1, padx=8, pady=3, command=export_conf,
        )
        exp_btn.pack(side=tk.LEFT)

        # ── Buttons: OK & Cancel ──────────────────────────────────────
        btn_bar = tk.Frame(dlg, bg=C["bg"])
        btn_bar.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=12)

        def on_ok():
            addr = addr_ent.get().strip()
            p_val = port_ent.get().strip()
            priv = priv_ent.get().strip()
            pub = pub_ent.get().strip()
            lip = lip_ent.get().strip()
            psk = psk_ent.get().strip()
            mtu_val = mtu_ent.get().strip()
            keep_val = keepalive_ent.get().strip()
            dns_val = dns_ent.get().strip()
            name_val = name_ent.get().strip()

            if not priv:
                messagebox.showwarning(dlg_name, t("msg_private_key_required"), parent=dlg)
                priv_ent.focus_set()
                return
            if not pub:
                messagebox.showwarning(dlg_name, t("msg_public_key_required"), parent=dlg)
                pub_ent.focus_set()
                return
            if not addr:
                messagebox.showwarning(dlg_name, t("msg_addr_required"), parent=dlg)
                addr_ent.focus_set()
                return

            try:
                p_int = int(p_val)
                if not (1 <= p_int <= 65535):
                    raise ValueError()
            except ValueError:
                messagebox.showwarning(dlg_name, t("msg_port_required"), parent=dlg)
                port_ent.focus_set()
                return

            mtu_int = int(mtu_val) if mtu_val.isdigit() else 1420
            keep_int = int(keep_val) if keep_val.isdigit() else 0
            addrs = [a.strip() for a in lip.split(",") if a.strip()] or ["10.0.0.2/32"]
            allowed_list = [a.strip() for a in allowed_ent.get().strip().split(",") if a.strip()]
            dns_list = [d.strip() for d in dns_val.split(",") if d.strip()]

            srv = make_srv(
                address=addr,
                port=p_int,
                secret_key=priv,
                peer_public_key=pub,
                local_address=addrs,
                allowed_ips=allowed_list,
                preshared_key=psk,
                mtu=mtu_int,
                keep_alive=keep_int,
                dns=dns_list,
                remark=name_val,
            )
            wg_url = srv.to_url()
            self.cfg["url"] = wg_url
            if self.proto_var:
                self.proto_var.set(kind)
            self._update_wireguard_summary()
            self._update_amneziawg_summary()
            self._init_geo_from_url()
            self.app.save_all()
            self.app.refresh_current_page_tabs()
            self.app.refresh_overview()
            self._log(f"Configured {dlg_name} upstream: {srv.describe()}")
            dlg.destroy()

        cancel_btn = tk.Button(
            btn_bar, text=t("btn_cancel"), font=("Segoe UI", 9),
            bg=C["card"], fg=C["text"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=1, padx=16, pady=4, command=dlg.destroy,
        )
        cancel_btn.pack(side=tk.RIGHT, padx=(8, 0))

        ok_btn = tk.Button(
            btn_bar, text=t("btn_ok"), font=("Segoe UI", 9, "bold"),
            bg=C["card"], fg=C["blue"], activebackground=C["hover"],
            relief=tk.GROOVE, bd=2, highlightthickness=1, highlightbackground=C["blue"],
            padx=20, pady=4, command=on_ok,
        )
        ok_btn.pack(side=tk.RIGHT)

        dlg.bind("<Return>", lambda e: on_ok())
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        priv_ent.focus_set()

    def toggle_url_visibility(self):
        if not self.url_entry:
            return
        self._url_revealed = not self._url_revealed
        if self._url_revealed:
            self.url_entry.config(show="")
            if self.eye_btn:
                self.eye_btn.config(text="🙈", bg=C["hover"])
        else:
            self.url_entry.config(show="•")
            if self.eye_btn:
                self.eye_btn.config(text="👁️", bg=C["overlay"])

    def copy_url(self):
        val = self.proto_var.get() if self.proto_var else "vless"
        if val == "vless" and self.url_entry:
            url = self.url_entry.get().strip()
        else:
            url = self.cfg.get("url", "").strip()
        if url:
            self.app.clipboard_clear()
            self.app.clipboard_append(url)
            self._log(f"URL {t('copied_toast')}")

    def check_geo_now(self, with_bridge: Optional[bool] = None):
        """Perform live IP and Geo probe. with_bridge (15.4): also check the IP of the bridge this On-Bridge
        proxy rides now; None - only when it rides one (after a start, "Refresh all geo")."""
        if with_bridge is None:
            with_bridge = self._bridge_via_active() and bool(getattr(self, "_bridge_port", None))
        if with_bridge and self.running:
            self.check_bridge_ip_now()
        host, port_str = self.get_listen()
        try:
            port = int(port_str)
        except ValueError:
            port = 1081

        def _mark_stopped():
            self.geo_info["verified"] = False
            self._ip_confirmed_at = 0.0          # this run has no confirmed IP yet (gray globe)
            self._bridge_ip_confirmed = None     # nor a confirmed bridge IP (gray bridge icon)
            self._dispatch_ui(self.refresh_ip_labels)
            self.geo_info["ip"] = ""
            if self.frame and self.geo_card_label:
                try:
                    self.geo_card_label.config(text=f"{self._format_geo_text()} ({t('status_stopped')})")
                except Exception:
                    pass
            self._log(f"Geo IP: {t('status_stopped')} (порт {port} не отвечает)")

        if not self.running:
            _mark_stopped()
            return

        if self.geo_card_label:
            try:
                self.geo_card_label.config(text=t("geo_checking"))
            except Exception:
                pass

        url = self.url_entry.get().strip() if self.url_entry else self.cfg.get("url", "")

        def _on_result(data: dict[str, Any]):
            self.geo_info.update(data)
            self._record_ip_check(data)
            self._dispatch_ui(self.refresh_ip_labels)
            self._log(f"Geo IP: {self.geo_info.get('flag')} {self.geo_info.get('country')} ({self.geo_info.get('ip') or 'no IP'})")
            if self.frame and self.geo_card_label:
                try:
                    self.app.after(0,lambda: self.geo_card_label.config(text=self._format_geo_text()))
                except Exception:
                    pass
            self.app.update_overview_card(self)

        def _probe():
            # The port probe can take up to its full timeout, so it must not run on the GUI thread
            if not is_port_alive(host, port):
                self._dispatch_ui(_mark_stopped)
                return
            geo_ip.fetch_geo_async(host, port, _on_result, fallback_url=url)

        submit_background(_probe)

    # ── IP history (ip_history.py, SYSTEM_PROFILE_SPEC.md 16) ──
    def _record_ip_check(self, data: dict) -> None:
        """One IP check of this proxy into ip_history.json (also from the geo worker thread)."""
        try:
            port = int(self.get_listen()[1])
        except ValueError:
            return
        ok = bool(data.get("verified") and data.get("ip"))
        try:
            ip_history.record(port, ok, ip=data.get("ip", ""), country=data.get("country", ""),
                              flag=data.get("flag", ""), error=data.get("error", ""),
                              name=self.get_display_name())
        except Exception:
            pass
        if ok:
            self._ip_confirmed_at = time.time()

    def ip_view(self) -> dict:
        """What the GUI shows about the IP: the IP checked in this run, else the last confirmed one;
        when it was last confirmed, days confirmed and unchanged, and whether this run confirmed it."""
        try:
            port = int(self.get_listen()[1])
        except ValueError:
            port = 0
        # 18.11.2026 (CPU): only the scalar fields (last_*, ip_since) - entry() copied all the records per card per poll
        e = ip_history.last(port) if port else {}
        live = bool(self.geo_info.get("verified") and self.geo_info.get("ip") and self._ip_confirmed_at)
        return {
            "ip": self.geo_info.get("ip") if live else e.get("last_ip", ""),
            "flag": (self.geo_info.get("flag") if live else e.get("last_flag")) or self.geo_info.get("flag", "🌐"),
            "country": (self.geo_info.get("country") if live else e.get("last_country"))
                       or self.geo_info.get("country", "Unknown"),
            "updated_at": e.get("last_ok_at", 0.0),
            "stable_days": ip_history.stable_days(e),
            "confirmed": bool(self.running and self._ip_confirmed_at),
        }

    def ip_summary(self) -> str:
        """'185.13.159.159 · 02.11 10:15 · 5 дн.' ('' when the proxy was never confirmed)."""
        v = self.ip_view()
        if not v["ip"]:
            return ""
        parts = [v["ip"]]
        if v["updated_at"]:
            parts.append(time.strftime("%d.%m.%y %H:%M", time.localtime(v["updated_at"])))
        parts.append(t("ip_stable_days", n=v["stable_days"]))
        return " · ".join(parts)

    def refresh_ip_labels(self) -> None:
        """Proxy tab: the IP line (globe color, last confirmed IP, date, stable days)."""
        lbl, globe = getattr(self, "ip_history_label", None), getattr(self, "ip_globe_label", None)
        if lbl is None or globe is None:
            return
        try:
            v = self.ip_view()
            state = self.app._globe_state(self) if hasattr(self.app, "_globe_state") else "idle"
            idle = C["green"] if v["confirmed"] else C["muted"]
            if hasattr(globe, "show"):
                globe.show(state, C, idle)               # wheel while a manual check runs, red after a failure
            else:
                globe.config(fg=globe_check.color_of(state, C, idle))
            lbl.config(text=t("ip_line", summary=self.ip_summary()) if v["ip"] else t("ip_never_confirmed"))
        except tk.TclError:
            pass
        self.refresh_chain_bridge_label()       # the chain may have been renamed in the mod

    def _dispatch_ui(self, fn):
        """Safely schedule a function on the main thread, or invoke directly if not in Tk mainloop or test environment."""
        try:
            self.app.after(0, fn)
        except Exception:
            try:
                fn()
            except Exception:
                pass

    def _safe_log(self, msg: str):
        self._dispatch_ui(lambda: self._log(msg))

    def toggle(self, blocking: bool = True):
        if blocking:
            if self.running or (self.process and self.process.poll() is None):
                self.stop(blocking=True)
            elif not self._tell_reserved():
                self._user_start()
                self.start(blocking=True)
        else:
            self.toggle_async()

    def toggle_async(self):
        if self.is_transitioning:
            return
        if self.running or (self.process and self.process.poll() is None):
            self.stop_async()
        elif not self._tell_reserved():          # reserved by a chain: the reason, no start
            self._user_start()
            self.start_async()

    def free_port(self):
        port_str = self.port_entry.get().strip() if self.port_entry else self.get_listen()[1]
        try:
            port = int(port_str or "1081")
        except ValueError:
            messagebox.showwarning("vless2socks", t("port_invalid"))
            return

        if self.running:
            self.stop(blocking=True)

        self._log(t("port_freeing", port=port, http_port=port + 10000))
        ok, msg = kill_processes_on_port(port)
        kill_processes_on_port(port + 10000)
        self._log(msg)
        if ok:
            messagebox.showinfo("vless2socks", msg)
            self._set_state("stopped")
        else:
            messagebox.showwarning("vless2socks", msg)

    def start(self, blocking: bool = True):
        """Start proxy instance. If blocking=True, executes synchronously (test compatible)."""
        if not blocking:
            self.start_async()
            return
        self._start_internal()

    def _start_internal(self):
        if self._refuse_reserved():               # reserved exit of a chain: never started
            return
        self._manual_stop = False
        self._cancel_reconnect()

        if self.process and self.process.poll() is None:
            return

        val = self.proto_var.get() if self.proto_var else ("wireguard" if self.cfg.get("url", "").startswith(("wireguard://", "wg://")) else ("socks5" if self.cfg.get("url", "").startswith(("socks5://", "socks://")) else "vless"))
        if val == "vless" and self.url_entry:
            url = self.url_entry.get().strip()
            if not self._confirm_pinned_url_change(url):
                url = self.cfg.get("url", "").strip()
        else:
            url = self.cfg.get("url", "").strip()

        host = self.host_entry.get().strip() if self.host_entry else self.get_listen()[0]
        port = self.port_entry.get().strip() if self.port_entry else self.get_listen()[1]
        host = host or "127.0.0.1"
        port = port or "1081"

        if not url:
            messagebox.showwarning("vless2socks", t("msg_url_required"))
            return
        if not (url.startswith("vless://") or url.startswith("socks5://") or url.startswith("socks://") or url.startswith("wireguard://") or url.startswith("wg://") or url.startswith(("openvpn://", "ovpn://", "amneziawg://", "awg://"))):
            messagebox.showwarning("vless2socks", t("msg_url_prefix_any"))
            return

        # Force Port Takeover if enabled in Options
        if settings_manager.get_setting("force_port_takeover", True):
            try:
                p_int = int(port)
                http_p_int = self.get_http_port()
                if not is_port_free(p_int, host) or not is_port_free(http_p_int, host):
                    self._log(f"Force takeover: reclaiming busy ports {p_int} & {http_p_int}...")
                    free_ports([p_int, http_p_int])
                    time.sleep(0.3)
            except Exception as e:
                self._log(f"Takeover error: {e}")

        self.cfg["url"] = url
        if not self._route_lock_reason():         # a pinned node keeps its saved host:port (I4)
            self.cfg["listen"] = f"{host}:{port}"
        if self.killswitch_var is not None:
            self.cfg["killswitch"] = bool(self.killswitch_var.get())
        self._ensure_fallback_proxy()
        # Only now, with a valid URL: from here on the proxy is expected to stay up until stopped
        self._should_run = True
        self._init_geo_from_url()
        self._reset_awg_run_state(clear_fallback=False)

        # Write instance config
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(self._runtime_cfg(), f, indent=2, ensure_ascii=False)

        self._log(f"Starting proxy on {host}:{port}...")
        self._set_state("starting")

        if not _xray_fetch_failed and xray_required_but_missing(self.config_path):
            self._fetch_xray_then_start()
            return

        try:
            from vless2socks import wg_clock_guard
            if wg_clock_guard.is_wg_url(url):
                _cg_dec = wg_clock_guard.get_guard().check_start(url, bridge_port=self._wg_bridge_port())
                if not _cg_dec.allowed:
                    self._on_clock_guard_hold(_cg_dec)
                    return
                if _cg_dec.reason == "tai64n_rollback":
                    self._log(f"⏰ [CLOCK GUARD] {_cg_dec.message}")
        except Exception:
            pass

        cmd = proxy_command(self.config_path)
        try:
            self.process = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=str(ROOT_DIR),
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except Exception as e:
            self._log(f"Launch error: {e}")
            self._set_state("error")
            return
        try:
            from vless2socks import wg_clock_guard
            if wg_clock_guard.is_wg_url(url):
                wg_clock_guard.get_guard().note_peer_started(url)
        except Exception:
            pass

        self.running = True
        self.healthy = False
        self.is_transitioning = False
        now = time.time()
        self._start_time = now
        self._last_tunnel_probe = now + 15.0
        self._upstream_failures = 0
        self._port_ok_at = -1e9                 # a new process: its port is checked at the next sweep
        self._consecutive_unhealthy = 0
        self._was_healthy = False
        self._log(f"Started (PID {self.process.pid})")
        self.app.request_save()
        self.app.update_tray_icon()
        self.app.update_overview_card(self)

        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._watcher, daemon=True).start()

        self.app.after(3000, self.check_geo_now)

        if self.cfg.get("killswitch", False):
            self._log("🛡️ [KILLSWITCH] Активен: весь трафик привязан к прокси, проверка утечек запущена...")
            self.app.after(3500, lambda: self.verify_killswitch(manual=False))

    def start_async(self, callback: callable = None):
        """Asynchronously start proxy in a worker thread without blocking the GUI event loop."""
        if self.is_transitioning:
            return
        if self.process and self.process.poll() is None:
            return
        if self._refuse_reserved(callback):       # reserved exit of a chain: never started
            return

        self._manual_stop = False
        self._cancel_reconnect()

        # Gather inputs safely on the main thread
        val = self.proto_var.get() if self.proto_var else ("wireguard" if self.cfg.get("url", "").startswith(("wireguard://", "wg://")) else ("socks5" if self.cfg.get("url", "").startswith(("socks5://", "socks://")) else "vless"))
        if val == "vless" and self.url_entry:
            url = self.url_entry.get().strip()
            if not self._confirm_pinned_url_change(url):
                url = self.cfg.get("url", "").strip()
        else:
            url = self.cfg.get("url", "").strip()

        host = self.host_entry.get().strip() if self.host_entry else self.get_listen()[0]
        port = self.port_entry.get().strip() if self.port_entry else self.get_listen()[1]
        host = host or "127.0.0.1"
        port = port or "1081"

        if not url:
            messagebox.showwarning("vless2socks", t("msg_url_required"))
            return
        if not (url.startswith("vless://") or url.startswith("socks5://") or url.startswith("socks://") or url.startswith("wireguard://") or url.startswith("wg://") or url.startswith(("openvpn://", "ovpn://", "amneziawg://", "awg://"))):
            messagebox.showwarning("vless2socks", t("msg_url_prefix_any"))
            return

        self.cfg["url"] = url
        if not self._route_lock_reason():         # a pinned node keeps its saved host:port (I4)
            self.cfg["listen"] = f"{host}:{port}"
        if self.killswitch_var is not None:
            self.cfg["killswitch"] = bool(self.killswitch_var.get())
        self._ensure_fallback_proxy()
        # Only now, with a valid URL: from here on the proxy is expected to stay up until stopped
        self._should_run = True
        self._init_geo_from_url()

        self.is_transitioning = True
        self._reset_awg_run_state(clear_fallback=False)
        self._set_state("starting")
        self.app.update_overview_card(self)
        self._log(f"Starting proxy on {host}:{port}...")

        def _bg_worker():
            try:
                # Force Port Takeover if enabled in Options
                if settings_manager.get_setting("force_port_takeover", True):
                    try:
                        p_int = int(port)
                        http_p_int = self.get_http_port()
                        if not is_port_free(p_int, host) or not is_port_free(http_p_int, host):
                            self._safe_log(f"Force takeover: reclaiming busy ports {p_int} & {http_p_int}...")
                            free_ports([p_int, http_p_int])
                            time.sleep(0.3)
                    except Exception as e:
                        self._safe_log(f"Takeover error: {e}")

                # Write instance config
                with open(self.config_path, "w", encoding="utf-8") as f:
                    json.dump(self._runtime_cfg(), f, indent=2, ensure_ascii=False)

                global _xray_fetch_failed
                if not _xray_fetch_failed and xray_required_but_missing(self.config_path):
                    self._safe_log("xray-core required, fetching in background...")
                    emit = lambda msg: self._safe_log(msg)
                    if not download_xray(emit):
                        raise RuntimeError("Failed to download xray-core")

                try:
                    from vless2socks import wg_clock_guard
                    if wg_clock_guard.is_wg_url(url):
                        _cg_dec = wg_clock_guard.get_guard().check_start(
                            url, bridge_port=self._wg_bridge_port()
                        )
                        if not _cg_dec.allowed:
                            self._dispatch_ui(lambda dec=_cg_dec: self._on_clock_guard_hold(dec, callback))
                            return
                        if _cg_dec.reason == "tai64n_rollback":
                            self._safe_log(f"⏰ [CLOCK GUARD] {_cg_dec.message}")
                except Exception:
                    pass

                cmd = proxy_command(self.config_path)
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    cwd=str(ROOT_DIR),
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
                try:
                    from vless2socks import wg_clock_guard
                    if wg_clock_guard.is_wg_url(url):
                        wg_clock_guard.get_guard().note_peer_started(url)
                except Exception:
                    pass
                self._dispatch_ui(lambda: self._on_start_success(proc, callback))
                # queued after the success above, so the GUI sees "started" before any exit
                threading.Thread(target=self._reader, args=(proc,), daemon=True).start()
                threading.Thread(target=self._watcher, args=(proc,), daemon=True).start()
            except Exception as e:
                self._dispatch_ui(lambda: self._on_start_failed(e, callback))

        submit_lifecycle(_bg_worker)

    def _on_start_success(self, proc, callback=None):
        self.process = proc
        self.running = True
        self.healthy = False
        self.is_transitioning = False
        now = time.time()
        self._start_time = now
        self._last_tunnel_probe = now + 15.0
        self._upstream_failures = 0
        self._port_ok_at = -1e9                 # a new process: its port is checked at the next sweep
        self._consecutive_unhealthy = 0
        self._was_healthy = False
        self._log(f"Started (PID {proc.pid})")
        self._backoff_note_start(True)
        self.app.request_save()
        self.app.update_tray_icon()
        self.app.update_overview_card(self)
        self.app._update_header_stats()
        # The output reader and the process watcher were started by the start worker
        # (_bg_worker): Thread.start() waits for the new thread to run, and doing that twice
        # per proxy on the GUI thread added up during a start wave.

        self.app.after(3000, self.check_geo_now)
        if self.cfg.get("killswitch", False):
            self._log("🛡️ [KILLSWITCH] Активен: весь трафик привязан к прокси, проверка утечек запущена...")
            self.app.after(3500, lambda: self.verify_killswitch(manual=False))

        if callback:
            try:
                callback(True)
            except Exception:
                pass
        if self.is_reserved():                    # reserved while this start was on its way: down again
            self._log(f"🔒 [Reserve] {self.reserve_reason()} - остановка")
            self.stop_async()

    def _wg_bridge_port(self) -> Optional[int]:
        """Local SOCKS5 bridge port for an On-Bridge WireGuard/AmneziaWG node, if configured."""
        try:
            cb = self.cfg.get("chain_bridge")
            if isinstance(cb, dict) and cb.get("port"):
                p = int(cb["port"])
                if 1 <= p <= 65535:
                    return p
            bv = str(self.cfg.get("bridgeVia") or "").strip()
            if ":" in bv:
                p = int(bv.rsplit(":", 1)[1])
                if 1 <= p <= 65535:
                    return p
        except (TypeError, ValueError):
            pass
        return None

    def _on_clock_guard_hold(self, decision, callback=None):
        """Hold WireGuard/AmneziaWG launch while Windows UTC is ahead of real UTC (prevents TAI64N lockouts).
        Does not count against node_backoff; auto-retries every 15s until UTC is aligned."""
        self.is_transitioning = False
        msg = getattr(decision, "message", "") or "запуск WireGuard/AmneziaWG приостановлен из-за сдвига часов"
        self._log(f"⏰ [CLOCK GUARD] {msg}")
        self._set_state("error")
        self.app.update_overview_card(self)
        if callback:
            try:
                callback(False)
            except Exception:
                pass
        if self._should_run and not self._manual_stop and not self.running:
            self._cancel_reconnect()
            try:
                self._reconnect_timer_id = self.app.after(15000, self._clock_guard_retry)
            except Exception:
                pass

    def _clock_guard_retry(self):
        self._reconnect_timer_id = None
        if self._should_run and not self._manual_stop and not self.running and not self.is_transitioning:
            self.start_async()

    def _on_start_failed(self, err, callback=None):
        self.is_transitioning = False
        self._log(f"Launch error: {err}")
        self._backoff_note_start(False)
        self._set_state("error")
        self.app.update_overview_card(self)
        if callback:
            try:
                callback(False)
            except Exception:
                pass

    def _backoff_note_start(self, ok: bool) -> None:
        """node_backoff: one more start of this node (the back-off counts starts without a stable run)."""
        try:
            node_backoff.note_start(self, ok)
        except Exception:
            pass

    def _backoff_blocked(self) -> bool:
        """On the Watcher stop-list or on a back-off pause: no automatic restart (node_backoff)."""
        try:
            return node_backoff.blocked(self)
        except Exception:
            return False

    def _user_start(self) -> None:
        """A start by the user (the tab's Start / the web UI): the back-off pause and its counter are cleared, and the
        self-recovery counter too (19.11.2026)."""
        self._recovery_restart_count = 0
        self._in_recovery_restart = False
        tried = getattr(self, "_awg_fallback_tried", None)
        if tried is not None:
            tried.clear()
        self._awg_next_engine = ""
        self._in_awg_fallback = False
        try:
            node_backoff.manual_start(self)
        except Exception:
            pass

    def _fetch_xray_then_start(self):
        """Скачать xray-core в фоне и повторить запуск, когда он появится."""
        if not _xray_fetch_lock.acquire(blocking=False):
            self._log("xray-core уже скачивается — повторю через 5 с.")
            self.app.after(5000, self.start_async)
            return

        self._set_state("starting")
        self._log("Профиль требует xray-core (reality / xtls / ws).")

        def worker():
            emit = lambda msg: self.app.after(0, self._log, msg)
            try:
                ok = download_xray(emit)
            finally:
                _xray_fetch_lock.release()
            self.app.after(0, self.start_async if ok else lambda: self._set_state("error"))

        threading.Thread(target=worker, daemon=True).start()

    def stop(self, blocking: bool = True):
        """Stop proxy instance. If blocking=True, executes synchronously (test compatible)."""
        if not blocking:
            self.stop_async()
            return
        self._stop_internal()

    def _stop_internal(self):
        self._manual_stop = True
        self._should_run = False
        self._cancel_reconnect()
        self._reconnect_attempt = 0
        self._log("Stopping...")

        h, port_str = self.get_listen()
        try:
            port = int(port_str)
            http_port = self.get_http_port()
        except ValueError:
            port = 1081
            http_port = 11081

        proc = self.process
        if proc is not None:
            try:
                if sys.platform == "win32":
                    kill_process_trees([proc.pid])  # launcher + its xray, without a taskkill process
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1)
            except Exception as e:
                self._log(f"Stop error: {e}")

        try:
            free_ports([port, http_port])
        except Exception as e:
            self._log(f"Port cleanup error: {e}")

        for cfg_name in (f"xray-config-{port}.json", "xray-config.json"):
            cfg_p = ROOT_DIR / "runtime" / cfg_name
            if cfg_p.exists():
                try:
                    cfg_p.unlink()
                except Exception:
                    pass

        geo_ip.invalidate_cache(h, port)
        self.geo_info["verified"] = False
        self._ip_confirmed_at = 0.0          # this run has no confirmed IP yet (gray globe)
        self._bridge_ip_confirmed = None     # nor a confirmed bridge IP (gray bridge icon)
        self._dispatch_ui(self.refresh_ip_labels)
        self.geo_info["ip"] = ""
        if self.frame and self.geo_card_label:
            try:
                self.geo_card_label.config(text=self._format_geo_text())
            except Exception:
                pass

        self.process = None
        self.running = False
        self.healthy = False
        self.is_transitioning = False
        self._start_time = 0.0
        self._consecutive_unhealthy = 0
        self._upstream_failures = 0
        in_recovery = bool(getattr(self, "_in_recovery_restart", False))
        in_awg_fallback = bool(getattr(self, "_in_awg_fallback", False))
        self._recovery_restart_count = 0
        self._in_recovery_restart = False
        self._reset_awg_run_state(clear_fallback=not (in_recovery or in_awg_fallback))
        self._set_state("stopped")
        self._log("Stopped")
        self.app.update_tray_icon()
        self.app.update_overview_card(self)
        self.app._update_header_stats()

    def stop_async(self, callback: callable = None):
        """Asynchronously stop proxy in a worker thread without blocking the GUI event loop."""
        if self.is_transitioning:
            return
        if not self.running and not self.process:
            if callback:
                try:
                    callback()
                except Exception:
                    pass
            return

        self._manual_stop = True
        self._should_run = False
        self._cancel_reconnect()
        self._reconnect_attempt = 0
        self.is_transitioning = True
        self._set_state("stopping")
        self._log("Stopping...")
        self.app.update_overview_card(self)

        proc = self.process
        self.process = None
        h, port_str = self.get_listen()
        try:
            port = int(port_str)
            http_port = self.get_http_port()
        except ValueError:
            port = 1081
            http_port = 11081

        def _bg_worker():
            if proc is not None:
                try:
                    if sys.platform == "win32":
                        kill_process_trees([proc.pid])  # launcher + its xray, without a taskkill process
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=1)
                except Exception as e:
                    self._safe_log(f"Stop error: {e}")

            try:
                free_ports([port, http_port])
            except Exception as e:
                self._safe_log(f"Port cleanup error: {e}")

            for cfg_name in (f"xray-config-{port}.json", "xray-config.json"):
                cfg_p = ROOT_DIR / "runtime" / cfg_name
                if cfg_p.exists():
                    try:
                        cfg_p.unlink()
                    except Exception:
                        pass

            geo_ip.invalidate_cache(h, port)
            self._dispatch_ui(lambda: self._on_stop_success(h, port, callback))

        submit_lifecycle(_bg_worker)

    def _on_stop_success(self, host, port, callback=None):
        self.running = False
        self.healthy = False
        self.is_transitioning = False
        self._start_time = 0.0
        self._consecutive_unhealthy = 0
        self._upstream_failures = 0
        in_recovery = bool(getattr(self, "_in_recovery_restart", False))
        in_awg_fallback = bool(getattr(self, "_in_awg_fallback", False))
        self._in_recovery_restart = False
        self._recovery_restart_count = recovery_count_on_stop(
            getattr(self, "_recovery_restart_count", 0), in_recovery or in_awg_fallback
        )
        self._reset_awg_run_state(clear_fallback=not (in_recovery or in_awg_fallback))
        self.geo_info["verified"] = False
        self._ip_confirmed_at = 0.0          # this run has no confirmed IP yet (gray globe)
        self._bridge_ip_confirmed = None     # nor a confirmed bridge IP (gray bridge icon)
        self._dispatch_ui(self.refresh_ip_labels)
        self.geo_info["ip"] = ""
        if self.frame and self.geo_card_label:
            try:
                self.geo_card_label.config(text=self._format_geo_text())
            except Exception:
                pass
        self._set_state("stopped")
        self._log("Stopped")
        self.app.update_tray_icon()
        self.app.update_overview_card(self)
        self.app._update_header_stats()
        if callback:
            try:
                callback()
            except Exception:
                pass

    def restart(self, blocking: bool = True):
        """Cleanly restart this proxy instance."""
        if blocking:
            url = self.cfg.get("url", "").strip()
            if not url and self.url_entry:
                try:
                    url = self.url_entry.get().strip()
                except Exception:
                    pass
            if not url:
                return
            if self.running or (self.process and self.process.poll() is None):
                self.stop(blocking=True)
                time.sleep(0.3)
            self.start(blocking=True)
        else:
            self.restart_async()

    def restart_async(self, callback: callable = None):
        """Asynchronously and cleanly restart this proxy instance."""
        if self.is_reserved():                    # reserved exit of a chain: stopped, never started again
            if self.running or (self.process and self.process.poll() is None):
                self.stop_async()
            self._refuse_reserved(callback)
            return
        url = self.cfg.get("url", "").strip()
        if not url and self.url_entry:
            try:
                url = self.url_entry.get().strip()
            except Exception:
                pass
        if not url:
            if callback:
                try:
                    callback(False)
                except Exception:
                    pass
            return
        if self.running or (self.process and self.process.poll() is None):
            self.stop_async(callback=lambda: self.start_async(callback=callback))
        else:
            self.start_async(callback=callback)

    def apply(self):
        val = self.proto_var.get() if self.proto_var else "vless"
        if val == "vless" and self.url_entry:
            raw_url = self.url_entry.get().strip()
            if not self._confirm_pinned_url_change(raw_url):
                raw_url = str(self.cfg.get("url", "")).strip()
            if "[interface]" in raw_url.lower() or raw_url.startswith(("wireguard://", "wg://") + AWG_SCHEMES) or (raw_url.lower().endswith(".conf") and "\n" not in raw_url):
                try:
                    from vless2socks.url import parse_proxy_url, AmneziaWGServer, WireGuardServer
                    srv = parse_proxy_url(raw_url)
                    if isinstance(srv, WireGuardServer):
                        self.cfg["url"] = srv.to_url()
                        if self.proto_var:
                            self.proto_var.set("amneziawg" if isinstance(srv, AmneziaWGServer) else "wireguard")
                        self._on_proto_changed()
                    else:
                        self.cfg["url"] = raw_url
                except Exception:
                    self.cfg["url"] = raw_url
            else:
                self.cfg["url"] = raw_url
        if self.host_entry and self.port_entry and not self._route_lock_reason():
            h = self.host_entry.get().strip() or "127.0.0.1"
            p = self.port_entry.get().strip() or "1081"
            self.cfg["listen"] = f"{h}:{p}"
            if p == "1015":
                if "killswitch" not in self.cfg:
                    self.cfg["killswitch"] = True
                    if self.killswitch_var is not None:
                        self.killswitch_var.set(True)
                if not self.cfg.get("name"):
                    self.cfg["name"] = "System Proxy"
                if "order" not in self.cfg:
                    self.cfg["order"] = 0
        if self.killswitch_var is not None:
            self.cfg["killswitch"] = bool(self.killswitch_var.get())
        self._init_geo_from_url()
        self.app.save_all()
        self.app.refresh_current_page_tabs()
        self.app.refresh_overview()

        self._awg_fallback_tried.clear()
        self._awg_next_engine = ""
        self._in_awg_fallback = False
        if self.running:
            self._log("Restarting proxy...")
            self.restart_async()
        else:
            self.start_async()

    def close_instance(self):
        if len(self.app.instances) <= 1:
            messagebox.showinfo("vless2socks", t("msg_cannot_close_last"))
            return
        if not messagebox.askyesno(t("msg_confirm_delete_title"), t("msg_confirm_delete")):
            return
        self.destroy()
        self.app.remove_instance(self)

    def destroy(self):
        self._manual_stop = True
        self._should_run = False
        self._cancel_reconnect()
        self.stop()
        if self.config_path.exists():
            try:
                self.config_path.unlink()
            except Exception:
                pass

    @property
    def upstream_reason(self) -> str:
        return str(getattr(self, "_upstream_reason", "") or "")

    @upstream_reason.setter
    def upstream_reason(self, value: str) -> None:
        self._upstream_reason = str(value or "")

    @property
    def proto(self) -> str:
        return apps_model.proto_of_url(self.cfg.get("url"))

    def _is_amneziawg(self) -> bool:
        url = str(self.cfg.get("url") or "").lstrip().lower()
        return url.startswith(("amneziawg://", "awg://"))

    def _reset_awg_run_state(self, *, clear_fallback: bool = True) -> None:
        self.awg_active_engine = ""
        self.awg_probe = None
        self._awg_probe_done = False
        self._awg_probe_inflight = False
        self._awg_verify_gen = getattr(self, "_awg_verify_gen", 0) + 1
        self._upstream_reason = ""
        self._awg_tun_bypass_applied = None
        if clear_fallback:
            tried = getattr(self, "_awg_fallback_tried", None)
            if isinstance(tried, set):
                tried.clear()
            else:
                self._awg_fallback_tried = set()
            self._awg_next_engine = ""
            self._in_awg_fallback = False

    def _effective_awg_engine_setting(self) -> str:
        node_eng = str(self.cfg.get("awg_engine") or "").strip().lower()
        if node_eng in settings_manager.AWG_ENGINES:
            return node_eng
        return settings_manager.normalize_awg_engine(
            settings_manager.get_setting(settings_manager.AWG_ENGINE_KEY, "auto")
        )

    def _consume_output_line(self, line: str, proc=None) -> None:
        m_eng = re.search(r"AWG_ENGINE=([a-z0-9_-]+)", line)
        if m_eng:
            eng = m_eng.group(1).strip().lower()
            if eng in ("mihomo", "xray-native", "awg-wireproxy"):
                self.awg_active_engine = eng
        if "готов:" in line or "ready:" in line.lower():
            if self._is_amneziawg():
                # Never mark AmneziaWG green just because the local SOCKS5 opened: verify HTTP+TLS+UDP right away.
                self.healthy = False
                self._awg_probe_done = False
                self._schedule_awg_startup_verify(proc)
            else:
                self.healthy = True
                self._reconnect_attempt = 0
                self.app.after(0, self._notify_bridge_up)
                if self.frame:
                    self.app.after(0, lambda: self._set_state("running"))

    def _schedule_awg_startup_verify(self, proc=None) -> None:
        if getattr(self, "_awg_probe_inflight", False):
            return
        gen = getattr(self, "_awg_verify_gen", 0)
        threading.Thread(
            target=self._verify_awg_startup,
            args=(proc, gen),
            daemon=True,
            name=f"awg-verify-{self.global_id}",
        ).start()

    def _verify_awg_startup(self, proc=None, gen: Optional[int] = None) -> Optional[dict]:
        """Immediate Tier-2 HTTP+TLS+UDP verification after an AmneziaWG local SOCKS5 opens."""
        if gen is None:
            gen = getattr(self, "_awg_verify_gen", 0)
        if getattr(self, "_awg_probe_inflight", False):
            return None
        self._awg_probe_inflight = True
        cur_proc = proc or self.process
        try:
            h, p_str = self.get_listen()
            p = int(p_str)
            res = probe_awg_tunnel(p, host=h or "127.0.0.1", timeout=6.0, check_udp=True)
            res = dict(res) if isinstance(res, dict) else {"ok": False, "error": "invalid probe result"}
            res["checked_at"] = time.time()
        except Exception as exc:
            res = {
                "ok": False, "tcp_http_ok": False, "tls_ok": False, "udp_ok": None,
                "ms": None, "stage": "error", "error": str(exc), "checked_at": time.time(),
            }
        finally:
            self._awg_probe_inflight = False

        if gen != getattr(self, "_awg_verify_gen", 0):
            return res
        if not self.running or (cur_proc is not None and self.process is not None and self.process is not cur_proc):
            return res

        self._dispatch_ui(lambda r=res, g=gen: self._apply_awg_startup_result(r, g))
        return res

    def _apply_awg_startup_result(self, res: dict, gen: int) -> None:
        if gen != getattr(self, "_awg_verify_gen", 0) or not self.running:
            return
        self._awg_probe_done = True
        self.awg_probe = dict(res)
        self._last_tunnel_probe = time.time()
        if res.get("ok") is True:
            self.healthy = True
            self._upstream_failures = 0
            self._upstream_reason = ""
            self._reconnect_attempt = 0
            self._was_healthy = True
            self._awg_fallback_tried.clear()
            self._in_awg_fallback = False
            try:
                from vless2socks import wg_clock_guard
                wg_clock_guard.get_guard().note_peer_ok(self.cfg.get("url") or "")
            except Exception:
                pass
            self._set_state("running")
            udp_mark = "✓" if res.get("udp_ok") is True else ("✕" if res.get("udp_ok") is False else "—")
            eng_txt = self.awg_active_engine or "auto"
            ms_txt = f"{res['ms']} мс" if res.get("ms") is not None else "—"
            self._log(f"✓ [AmneziaWG] туннель подтверждён ({eng_txt}, TLS ✓, UDP {udp_mark}, {ms_txt})")
            self.app.after(0, self._notify_bridge_up)
            self.app.update_overview_card(self)
            self.app._update_header_stats()
            return

        self.healthy = False
        err_msg = str(res.get("error") or "нет подключения по AmneziaWG")
        self._upstream_reason = err_msg
        self._upstream_failures = max(1, getattr(self, "_upstream_failures", 0))
        self._set_state("error")
        self._log(f"✕ [AmneziaWG] проверка туннеля не пройдена ({res.get('stage') or 'probe'}): {err_msg}")
        self.app.update_overview_card(self)
        self.app._update_header_stats()
        self._try_awg_fallback()

    def _try_awg_fallback(self) -> bool:
        """If engine is 'auto', try the next compatible AWG backend not yet attempted in this run."""
        if self._manual_stop or self._effective_awg_engine_setting() != "auto":
            return False
        try:
            from vless2socks import awg_backends
            from vless2socks.url import AmneziaWGServer, parse_proxy_url
            srv = parse_proxy_url(str(self.cfg.get("url") or ""), strict=False)
            if not isinstance(srv, AmneziaWGServer):
                return False
            via = f"127.0.0.1:{self._bridge_port}" if getattr(self, "_bridge_port", None) else ""
            bind_if = str(settings_manager.get_setting(settings_manager.AWG_BIND_KEY, "") or "").strip()
            order = awg_backends.fallback_order("auto", srv, via=via, bind_interface=bind_if)
            cur_eng = str(self.awg_active_engine or "").strip().lower()
            if cur_eng:
                self._awg_fallback_tried.add(cur_eng)
            elif order:
                self._awg_fallback_tried.add(order[0])
            nxt = next((e for e in order if e not in self._awg_fallback_tried), None)
            if not nxt:
                return False
            self._awg_fallback_tried.add(nxt)
            self._awg_next_engine = nxt
            self._in_awg_fallback = True
            self._log(f"AmneziaWG fallback: {cur_eng or (order[0] if order else 'auto')} -> {nxt}")
            self.restart_async()
            return True
        except Exception:
            return False

    def _reader(self, proc=None):
        proc = proc or self.process
        if not proc or (not proc.stderr and not proc.stdout):
            return

        def _drain_stdout():
            out_pipe = getattr(proc, "stdout", None)
            if out_pipe is None or out_pipe is getattr(proc, "stderr", None):
                return
            try:
                while True:
                    raw = out_pipe.readline()
                    if not isinstance(raw, bytes) or not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if line:
                        self._consume_output_line(line, proc)
            except Exception:
                pass

        stdout_t = None
        if getattr(proc, "stdout", None) is not None and proc.stdout is not getattr(proc, "stderr", None):
            stdout_t = threading.Thread(target=_drain_stdout, daemon=True)
            stdout_t.start()
        try:
            err_pipe = getattr(proc, "stderr", None)
            if err_pipe is not None:
                while True:
                    raw = err_pipe.readline()
                    # Anything but a non-empty bytes line means the pipe is closed
                    if not isinstance(raw, bytes) or not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").rstrip()
                    if line:
                        self._log(line)
                        self._consume_output_line(line, proc)
        except Exception:
            pass
        finally:
            if stdout_t is not None:
                stdout_t.join(timeout=0.2)

    def _watcher(self, proc=None):
        proc = proc or self.process
        if not proc:
            return
        proc.wait()
        code = proc.returncode
        if self._manual_stop:
            return
        self._log(f"Process terminated (exit code {code})")
        try:
            node_backoff.note_exit(self, code)
        except Exception:
            pass
        self.running = False
        self.process = None
        self.healthy = False
        self._reset_awg_run_state(clear_fallback=False)
        h, port_str = self.get_listen()
        try:
            p = int(port_str)
            free_ports([p, self.get_http_port()])
            geo_ip.invalidate_cache(h, p)
        except Exception:
            pass
        try:
            if self.frame:
                self.app.after(0,lambda: self._set_state("error"))
            self.app.after(0, self.app.update_tray_icon)
            self.app.update_overview_card(self)

            if self.is_auto_reconnect_enabled():
                self.app.after(0, self._schedule_reconnect)
        except Exception:
            pass

    def check_health_sync(self, timeout: float = 0.6) -> bool:
        """Non-UI health check method safe to run in a background worker thread."""
        h, p_str = self.get_listen()
        try:
            p = int(p_str)
        except ValueError:
            return False

        # 1. Quick local loopback port check
        # 19.11.2026 (CPU): an ordinary node (no hop / bridge / SystemProfile / WorkProxy / TelegramProxy / userspace
        # tunnel) whose process runs and whose port answered within ORDINARY_PORT_CHECK_S is not knocked on at every
        # sweep (every 5 s x ~160 nodes woke each node process). Its exit is seen at once anyway (_watcher: proc.wait);
        # the nodes that matter keep the check at every sweep.
        now_m = time.monotonic()
        if now_m - getattr(self, "_port_ok_at", -1e9) < ORDINARY_PORT_CHECK_S and self._port_check_relaxed():
            pass
        elif not is_port_alive(h, p, timeout=timeout):
            self._port_ok_at = -1e9
            return False
        else:
            self._port_ok_at = now_m

        # 2. If running, periodically verify actual outbound tunnel connectivity
        if self.running and not self.is_transitioning:
            now = time.time()
            start_time = getattr(self, "_start_time", 0.0)
            # Never run active tunnel probe during startup grace period
            if (now - start_time) < STARTUP_GRACE_PERIOD_S:
                if self._is_amneziawg():
                    return bool(getattr(self, "_awg_probe_done", False) and self.healthy)
                return True

            # On-Bridge proxies are probed twice as often: a dead route is noticed in ~20 s
            # 19.11.2026 (CPU): only the nodes that matter keep 20 s (SystemProfile / On-Bridge / chain hops / bridges /
            # userspace tunnels / TelegramProxy); an ordinary node is probed every ORDINARY_PROBE_INTERVAL_S;
            # while System TUN is active, an idle non-direct (SYSTEM_TUN_TUNNEL) node not active in any enabled chain
            # or pinned profile is throttled to TUN_IDLE_PROBE_INTERVAL_S (>= 120 s) so 100+ idle nodes never hairpin.
            idle_tun = self._is_idle_tun_node()
            if idle_tun:
                probe_every = TUN_IDLE_PROBE_INTERVAL_S
            elif self._bridge_via_active():
                probe_every = BRIDGE_PROBE_INTERVAL_S
            elif (self._deep_probe() or self.is_telegram_proxy()
                  or str(self.cfg.get("sid") or "") in _chain_member_sids()):
                probe_every = 20.0
            else:
                probe_every = ORDINARY_PROBE_INTERVAL_S
            if now - getattr(self, "_last_tunnel_probe", 0.0) >= probe_every:
                self._last_tunnel_probe = now
                try:
                    # System_Proxy nodes (SystemProfile sets): end-to-end probe - xray accepts a
                    # SOCKS CONNECT before reaching the server, so the shallow probe passes a dead upstream
                    if self.is_telegram_proxy():
                        # TelegramProxy: a Telegram DC must answer MTProto through this proxy (resPQ) -
                        # its server can be up for the web and still not reach Telegram (02.11.2026)
                        from vless2socks.telegram_proxy import probe_mtproto
                        ok, reason = probe_mtproto(h, p, timeout=TELEGRAM_PROBE_TIMEOUT_S)
                    elif self._is_amneziawg():
                        res = probe_awg_tunnel(p, host=h or "127.0.0.1", timeout=6.0, check_udp=False)
                        res = dict(res) if isinstance(res, dict) else {"ok": False, "error": "probe error"}
                        res["checked_at"] = time.time()
                        prev_probe = getattr(self, "awg_probe", None)
                        if (
                            res.get("ok")
                            and res.get("udp_ok") is None
                            and isinstance(prev_probe, dict)
                            and prev_probe.get("udp_ok") is not None
                        ):
                            res["udp_ok"] = prev_probe["udp_ok"]
                        self.awg_probe = res
                        self._awg_probe_done = True
                        ok = bool(res.get("ok"))
                        reason = str(res.get("error") or ("" if ok else "нет подключения по AmneziaWG"))
                    else:
                        split_res = _probe_split_tunnel(str(self.cfg.get("url") or ""), p, timeout=6.0)
                        if split_res is not None:
                            ok, reason = split_res
                        else:
                            deep = False if idle_tun else self._deep_probe()
                            ok, reason = probe_socks5_tunnel(h, p, timeout=4.0 if deep else 2.5, deep=deep)
                    if not ok:
                        self._upstream_failures = getattr(self, "_upstream_failures", 0) + 1
                        self._upstream_reason = reason
                        if self._upstream_failures >= self._upstream_fail_limit() or (self._is_amneziawg() and not self.healthy):
                            return False
                    else:
                        self._upstream_failures = 0
                        self._upstream_reason = ""
                except Exception:
                    if self._is_amneziawg() and not self.healthy:
                        return False
            elif self._is_amneziawg() and not getattr(self, "_awg_probe_done", False):
                return False
            elif getattr(self, "_upstream_failures", 0) >= self._upstream_fail_limit():
                # Between probes keep the verdict of the last one (no green flicker)
                return False
            elif self._is_amneziawg() and not self.healthy:
                return False

        return True

    def _port_check_relaxed(self) -> bool:
        """check_health_sync: may this node skip the port check of a sweep (ORDINARY_PORT_CHECK_S)?"""
        proc = getattr(self, "process", None)
        if not (self.running and not self.is_transitioning and proc is not None):
            return False
        try:
            if proc.poll() is not None:
                return False
        except Exception:
            return False
        return not (self._bridge_via_active() or self._deep_probe() or self.is_telegram_proxy()
                    or self.is_work_proxy() or str(self.cfg.get("sid") or "") in _chain_member_sids())

    def apply_health_status(self, alive: bool) -> bool:
        """Apply health status on main thread. Returns True if status changed."""
        if self.is_transitioning:
            return False

        changed = False
        now = time.time()

        if self.running:
            if alive:
                if self._is_amneziawg() and not getattr(self, "_awg_probe_done", False):
                    return False
                # _upstream_failures belongs to the tunnel probe (check_health_sync): polls between
                # probes say "alive" and used to zero it, so three failed probes in a row never added up
                self._consecutive_unhealthy = 0
                # 19.11.2026: the self-recovery counter is cleared by a stable run only (recovery_stable) - the start
                # grace and the polls between tunnel probes say "alive" too, which zeroed it after every restart
                if recovery_stable(now - getattr(self, "_start_time", 0.0), getattr(self, "_upstream_failures", 0)):
                    self._recovery_restart_count = 0
                self._was_healthy = True
                if not self.healthy:
                    self.healthy = True
                    self._reconnect_attempt = 0
                    self._set_state("running")
                    self.app.update_overview_card(self)
                    changed = True
                    self._notify_bridge_up()
            elif not alive:
                has_live_process = bool(self.process and self.process.poll() is None)
                if has_live_process:
                    start_time = getattr(self, "_start_time", 0.0)
                    is_warming_up = (now - start_time) < STARTUP_GRACE_PERIOD_S
                    if is_warming_up:
                        # Process is still warming up. Keep 'starting' state (or 'error' if AWG startup probe already failed),
                        # never restart during warmup.
                        if self.healthy:
                            self.healthy = False
                            self._set_state("error" if (self._is_amneziawg() and getattr(self, "_awg_probe_done", False)) else "starting")
                            self.app.update_overview_card(self)
                            changed = True
                        return changed

                    # Process has passed warmup window and is unhealthy
                    self._consecutive_unhealthy = getattr(self, "_consecutive_unhealthy", 0) + 1
                    if self.healthy:
                        self.healthy = False
                        self._set_state("error")
                        self.app.update_overview_card(self)
                        changed = True
                        # a bridge went down: the On-Bridge proxies riding it move on now (auto-rotation)
                        if self.is_bridge_node() and hasattr(self.app, "_on_bridge_down"):
                            self.app._on_bridge_down(self)

                    # On-Bridge: this bridge does not carry the proxy - quick pick of a bridge that does
                    # (or direct when none), at once, without the self-recovery cooldown
                    if (getattr(self, "_upstream_failures", 0) >= BRIDGE_FALLBACK_THRESHOLD
                            and self._bridge_route_active() and not self._manual_stop):
                        self._consecutive_unhealthy = 0
                        self._repick_bridge(getattr(self, "_upstream_reason", "") or "no egress")
                        return True

                    # Only consider self-recovery after confirmed consecutive failures
                    if (
                        not self._manual_stop
                        and self.is_auto_reconnect_enabled()
                        and self._consecutive_unhealthy >= SELF_RECOVERY_FAIL_THRESHOLD
                        and not self._backoff_blocked()          # stop-list / back-off pause (node_backoff)
                        and self_recovery_allowed(self.rides_chain())
                        and not self._is_idle_tun_node()         # suppress hairpin restart storm on idle TUN nodes
                    ):
                        last_rec = getattr(self, "_last_recovery_restart", 0.0)
                        rec_count = getattr(self, "_recovery_restart_count", 0)
                        time_since_rec = now - last_rec

                        if time_since_rec < SELF_RECOVERY_COOLDOWN_S:
                            # In cooldown: do not restart in a rapid loop
                            return changed

                        if rec_count >= MAX_CONSECUTIVE_RECOVERIES:
                            # Max recovery attempts reached; back off to prevent endless thrashing
                            self._log(
                                f"⚠️ [SelfRecovery] Max restart attempts ({MAX_CONSECUTIVE_RECOVERIES}) reached for live process. Pausing auto-recovery."
                            )
                            self._last_recovery_restart = now + 60.0  # extended backoff
                            return changed

                        self._last_recovery_restart = now
                        self._recovery_restart_count = rec_count + 1
                        self._consecutive_unhealthy = 0
                        self._log(
                            f"🔄 [SelfRecovery] Dead upstream tunnel detected with live process (recovery attempt #{self._recovery_restart_count}). Restarting instance..."
                        )
                        self._in_recovery_restart = True     # its stop keeps the counter (recovery_count_on_stop)
                        self.restart(blocking=False)
                        if not self._manual_stop:
                            # no stop was started (restart went straight to a start, or did nothing): no stale flag
                            self._in_recovery_restart = False
                elif self._reconnect_timer_id is None:
                    # Nothing of ours is behind this instance any more - e.g. a process adopted from a
                    # previous GUI session has died. Drop the stale "running" flag, otherwise
                    # _schedule_reconnect() refuses to act and the proxy stays down forever.
                    self.healthy = False
                    self.running = False
                    self.process = None
                    self._set_state("error")
                    if not self._manual_stop and self.is_auto_reconnect_enabled():
                        self._schedule_reconnect()
                    self.app.update_overview_card(self)
                    changed = True
        else:
            if alive:
                if self._manual_stop or self.is_reserved():
                    # User stopped proxy (or a chain reserved it), but an orphan process is still holding the port
                    h, port_str = self.get_listen()
                    try:
                        p = int(port_str)
                        threading.Thread(
                            target=lambda: (free_ports([p, self.get_http_port()]), geo_ip.invalidate_cache(h, p)),
                            daemon=True
                        ).start()
                    except Exception:
                        pass
                elif self._reconnect_timer_id is not None:
                    pass
                else:
                    # Preexisting process detected on port
                    self.running = True
                    self.healthy = True
                    self._should_run = True
                    self._was_healthy = True
                    self._start_time = now - STARTUP_GRACE_PERIOD_S
                    self._set_state("running")
                    self.app.update_overview_card(self)
                    changed = True
                    self._notify_bridge_up()
            else:
                if self.healthy:
                    self.healthy = False
                    self._set_state("stopped")
                    self.app.update_overview_card(self)
                    changed = True
                # Safety net: the proxy is supposed to be up, nothing is running and no retry is
                # pending (a failed launch, a watcher thread that never got to schedule one, ...)
                if (
                    self._should_run
                    and not self._manual_stop
                    and self._reconnect_timer_id is None
                    and self.is_auto_reconnect_enabled()
                ):
                    self._schedule_reconnect()
                    changed = True
        return changed

    def poll_health(self):
        """Synchronous poll method for backwards compatibility."""
        alive = self.check_health_sync()
        if self.apply_health_status(alive):
            self.app.update_tray_icon()
            self.app.update_overview_card(self)
            self.app._update_header_stats()

    def _set_state(self, state: str):
        if threading.current_thread() is not threading.main_thread():
            self._dispatch_ui(lambda s=state: self._set_state(s))
            return
        h, port = self.get_listen()
        http_port = self.get_http_port()
        states = {
            # last column: the label color of the calm gray Start / Stop button (MAC start_fg / stop_fg)
            "stopped":  (C["red"],    t("status_stopped"), t("btn_on"),  MAC["start_fg"]),
            "starting": (C["yellow"], t("status_starting"), "⏳ ...",    MAC["busy_fg"]),
            "running":  (C["green"],  t("status_running", port=port, http_port=http_port), t("btn_off"), MAC["stop_fg"]),
            "stopping": (C["yellow"], "Остановка...",      "⏳ ...",    MAC["busy_fg"]),
            "error":    (C["red"],    t("status_error"),   t("btn_on"),  MAC["start_fg"]),
        }
        dot_color, label_text, btn_text, btn_color = states.get(state, states["stopped"])
        btn_state = tk.DISABLED if state in ("starting", "stopping") else tk.NORMAL
        try:
            if self.status_dot and self.status_dot.winfo_exists():
                self.status_dot.config(fg=dot_color)
            if self.status_label and self.status_label.winfo_exists():
                self.status_label.config(text=label_text)
            if self.toggle_btn and self.toggle_btn.winfo_exists():
                self.toggle_btn.config(text=btn_text, bg=MAC["control"], fg=btn_color,
                                       activeforeground=btn_color, disabledforeground=btn_color, state=btn_state)
        except Exception:
            pass

    def _update_status_ui(self):
        if self.running and self.healthy:
            self._set_state("running")
        elif self.running:
            self._set_state("starting")
        else:
            self._set_state("stopped")

    def _log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        self.log_lines.append(line)
        if self.frame and self.log_text:
            with self._log_lock:
                self._pending_log.append(line)
                schedule = not self._log_flush_scheduled
                self._log_flush_scheduled = True
            if schedule:
                try:
                    self.app.after(LOG_FLUSH_MS, self._flush_log)
                except Exception:
                    with self._log_lock:
                        self._log_flush_scheduled = False

    def _flush_log(self):
        """Write the lines collected since the last flush in one go and drop everything but the tail."""
        with self._log_lock:
            lines = self._pending_log[-LOG_WIDGET_MAX_LINES:]
            self._pending_log = []
            self._log_flush_scheduled = False
        if not self.log_text or not lines:
            return
        shown = getattr(self.app, "_tk_shown", None)
        if shown is not None and not shown():
            # 19.11.2026 (CPU): the window is hidden - keep the tail and write it in one go much later
            with self._log_lock:
                self._pending_log = (lines + self._pending_log)[-LOG_WIDGET_MAX_LINES:]
                schedule = not self._log_flush_scheduled
                self._log_flush_scheduled = True
            if schedule:
                try:
                    self.app.after(LOG_FLUSH_HIDDEN_MS, self._flush_log)
                except Exception:
                    with self._log_lock:
                        self._log_flush_scheduled = False
            return
        try:
            follow = self.log_text.yview()[1] >= 0.999  # do not yank the view while the user reads older lines
            self.log_text.config(state=tk.NORMAL)
            self.log_text.insert(tk.END, "\n".join(lines) + "\n")
            extra = int(self.log_text.index("end-1c").split(".")[0]) - 1 - LOG_WIDGET_MAX_LINES
            if extra > 0:
                self.log_text.delete("1.0", f"{extra + 1}.0")
            if follow:
                self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)
        except Exception:
            pass

    def get_config(self) -> dict:
        cfg = dict(self.cfg)
        val = self.proto_var.get() if self.proto_var else "vless"
        if val == "vless" and self.url_entry:
            typed = self.url_entry.get().strip()
            # Pinned node: a typed but not yet confirmed link (Apply / Start ask, 7.9) is not saved
            if not (self._route_lock_reason() and self.cfg.get("url") and typed != str(self.cfg.get("url")).strip()):
                cfg["url"] = typed
        if self.host_entry and self.port_entry and not self._route_lock_reason():
            h = self.host_entry.get().strip() or "127.0.0.1"
            p = self.port_entry.get().strip() or "1081"
            cfg["listen"] = f"{h}:{p}"
        if self.killswitch_var is not None:
            cfg["killswitch"] = bool(self.killswitch_var.get())
        if self.system_proxy_var is not None:
            sp_val = bool(self.system_proxy_var.get())
            cfg["system_proxy"] = sp_val
            cfg["System_Proxy"] = sp_val
        elif "system_proxy" in self.cfg or "System_Proxy" in self.cfg:
            sp_val = bool(self.cfg.get("system_proxy", self.cfg.get("System_Proxy", False)))
            cfg["system_proxy"] = sp_val
            cfg["System_Proxy"] = sp_val
        else:
            sp_val = self.is_system_proxy()
            cfg["system_proxy"] = sp_val
            cfg["System_Proxy"] = sp_val

        if self.work_proxy_var is not None:
            wp_val = bool(self.work_proxy_var.get())
            cfg["work_proxy"] = wp_val
            cfg["Work_Proxy"] = wp_val
        elif "work_proxy" in self.cfg or "Work_Proxy" in self.cfg:
            wp_val = bool(self.cfg.get("work_proxy", self.cfg.get("Work_Proxy", False)))
            cfg["work_proxy"] = wp_val
            cfg["Work_Proxy"] = wp_val
        else:
            wp_val = self.is_work_proxy()
            cfg["work_proxy"] = wp_val
            cfg["Work_Proxy"] = wp_val

        if self.telegram_proxy_var is not None:
            tp_val = bool(self.telegram_proxy_var.get())
            cfg["telegram_proxy"] = tp_val
            cfg["TelegramProxy"] = tp_val
        elif "telegram_proxy" in self.cfg or "TelegramProxy" in self.cfg:
            tp_val = bool(self.cfg.get("telegram_proxy", self.cfg.get("TelegramProxy", False)))
            cfg["telegram_proxy"] = tp_val
            cfg["TelegramProxy"] = tp_val
        else:
            tp_val = self.is_telegram_proxy()
            cfg["telegram_proxy"] = tp_val
            cfg["TelegramProxy"] = tp_val


        if "name" in self.cfg:
            cfg["name"] = self.cfg["name"]
        if "order" in self.cfg:
            cfg["order"] = self.cfg["order"]
        if "sendThrough" in self.cfg:
            cfg["sendThrough"] = self.cfg["sendThrough"]
        return cfg

    # ── Bridge / On-Bridge (vless2socks/bridge.py, SYSTEM_PROFILE_SPEC.md 15) ──
    def is_bridge_node(self) -> bool:
        """Flag "Bridge" (system group 🌉 Bridge): other proxies may go through this one."""
        return bool(self.cfg.get("bridge", False))

    def set_bridge_node(self, val: bool) -> None:
        b = bool(val)
        if b == self.is_bridge_node():
            return
        self.cfg["bridge"] = b
        if self.bridge_node_var is not None:
            self.bridge_node_var.set(b)
        self.app.save_all()
        self._log(f"🌉 [Bridge] {'is a bridge now' if b else 'is no longer a bridge'}")
        if b and self.is_on_bridge() and self.running and not self.is_transitioning:
            self.restart(blocking=False)        # a bridge itself goes direct
        self.app._on_bridges_changed(self, b)
        self.app.update_overview_card(self)

    def is_on_bridge(self) -> bool:
        """Setting "On-Bridge": this proxy reaches its server through one of the bridges."""
        return bool(self.cfg.get("on_bridge", False))

    def set_on_bridge(self, val: bool) -> None:
        """On-Bridge on / off. Since 15.8 A (10.11.2026) On-Bridge is only a service chain: on makes the node's
        service chain (VlessApp._onbridge_set_many), the classic flag is never set; off removes the chain and clears
        a classic flag left from old data (its bridge history stays, 15.4)."""
        b = bool(val)
        if b:
            self.app._onbridge_set_many([self], True)
            return
        if self.has_onbridge_chain():
            self.app._onbridge_set_many([self], False)
        if b == self.is_on_bridge():
            return
        self.cfg["on_bridge"] = b
        if self.on_bridge_var is not None:
            self.on_bridge_var.set(b)
        self._bridge_failed = set()
        self._bridge_direct = False
        self.app.save_all()
        self._record_bridge_event("on" if b else "off")        # history stays when switched off (15.4)
        self._log(f"↪ [On-Bridge] {'ON' if b else 'OFF'}" + (" - restarting to apply" if self.running else ""))
        if self.running and not self.is_transitioning:
            self.restart(blocking=False)
        self.app.update_overview_card(self)

    def _bridge_route_active(self) -> bool:
        """On-Bridge, not a bridge itself, and not yet fallen back to direct. A node that rides a chain is not
        on this route: the bridge choice, quick pick, rotation and the fall back to direct leave it alone."""
        return (self.is_on_bridge() and not self.is_bridge_node() and not getattr(self, "_bridge_direct", False)
                and not self.rides_chain())

    def _bridge_via_active(self) -> bool:
        """Goes through a local bridge port now: a bridge node (On-Bridge) or the bridge port of a chain."""
        return self.rides_chain() or self._bridge_route_active()

    # ── exit node of a chain (MODS_CONTRACT.md "Exit node: a busy WireGuard exit rides the chain") ──
    def chain_bridge(self) -> Optional[dict]:
        """{"chain": "chain-N", "port": <bridge port>} when the node rides a chain, else None (bad data too)."""
        return valid_chain_bridge(self.cfg.get("chain_bridge"))

    def rides_chain(self) -> bool:
        return self.chain_bridge() is not None

    # ── On-Bridge via a chain (stage 2): the node's own service chain "On-Bridge · <name>" ──
    def onbridge_chain(self) -> Optional[dict]:
        """The service chain of this node (settings.json "chains", service "on_bridge", node = its sid), or None."""
        sid = self.cfg.get("sid", "")
        return onbridge_chains()[0].get(sid) if sid else None

    def has_onbridge_chain(self) -> bool:
        return self.onbridge_chain() is not None

    def onbridge_refusal(self) -> str:
        """Why On-Bridge cannot be turned on for this node ("" - it can): OpenVPN runs in its own process and cannot
        ride the bridge of a chain, and the classic On-Bridge is no longer offered (15.8 A3)."""
        if apps_model.proto_of_url(self.cfg.get("url")) == "openvpn":
            return t("onbridge_openvpn")
        return ""

    def set_chain_bridge(self, cid: str = "", port: int = 0) -> bool:
        """IPC NODE_CHAIN_BRIDGE: ride the chain `cid` through its bridge port (strict, never direct); an empty
        cid clears it. Saved in instances.json; a running node restarts when it changed. True: restarting."""
        new = valid_chain_bridge({"chain": cid, "port": port}) if cid else None
        if cid and new is None:
            raise ValueError("bad arguments")
        old = self.chain_bridge()
        if new is None:
            self.cfg.pop("chain_bridge", None)
        else:
            self.cfg["chain_bridge"] = new
        changed = new != old
        if changed:
            self._bridge_failed = set()
            self._bridge_direct = False
            self._bridge_direct_wait = False
            self._bridge_auto_port = None
            self._bridge_ip_confirmed = None
        self.app.save_all()
        restart = bool(changed and self.running and not self.is_transitioning)
        if changed:
            what = f"через цепочку {new['chain']} :{new['port']}" if new else "больше не едет по цепочке"
            self._log(f"⛓ [Chain] {what}" + (" - перезапуск" if restart else ""))
        if restart:
            self.restart(blocking=False)
        elif changed and self.is_transitioning:
            self._chain_bridge_recheck()
        self.app.update_overview_card(self)
        self.refresh_chain_bridge_label()
        return restart

    CHAIN_RECHECK_MS = 3000

    def _chain_bridge_recheck(self, tries: int = 20) -> None:
        """Changed while starting / stopping: once settled, a running node whose runtime config used another
        bridge port than the one saved now is restarted (the start may have read the old cfg)."""
        def check(n=tries):
            if self not in getattr(self.app, "instances", ()):
                return
            if self.is_transitioning:
                if n > 0:
                    self.app.after(self.CHAIN_RECHECK_MS, lambda: check(n - 1))
                return
            cb = self.chain_bridge()
            if self.running and getattr(self, "_chain_bridge_applied", None) != (cb["port"] if cb else None):
                self.restart(blocking=False)
        try:
            self.app.after(self.CHAIN_RECHECK_MS, check)
        except Exception:
            pass

    def chain_bridge_badge(self) -> str:
        """" ⛓ On-Bridge · discord.wireguard " - the On-Bridge badge of a node that rides a chain; of a node with
        its service chain (stage 2): " ⛓ On-Bridge · <bridge now> :<port> " ("" when neither)."""
        ob = self.onbridge_chain()
        if ob is not None:
            return f" {onbridge_text(self.app, ob)} "
        cb = self.chain_bridge()
        return f" {chain_bridge_text(cb, self.app)} " if cb else ""

    def _open_my_chain(self) -> None:
        """Click on the On-Bridge badge / label: the service chain -> its bridge setup; another chain -> the mod."""
        if self.has_onbridge_chain() and hasattr(self.app, "_onbridge_open_dialog"):
            self.app._onbridge_open_dialog(self)
            return
        cb = self.chain_bridge()
        if cb and hasattr(self.app, "open_chains_mod"):
            self.app.open_chains_mod(cb["chain"])

    def refresh_chain_bridge_label(self) -> None:
        """Proxy tab: the "⛓ On-Bridge · <chain>" label is shown only while the node rides a chain."""
        lbl = getattr(self, "chain_bridge_label", None)
        if lbl is None:
            return
        cb = self.chain_bridge()
        ob = self.onbridge_chain()
        var = getattr(self, "onbridge_chain_var", None)
        if var is not None:
            try:
                var.set(ob is not None)
            except tk.TclError:
                pass
        try:
            if cb is None and ob is None:
                lbl.pack_forget()
                return
            tip = getattr(self, "_chain_bridge_tip", None)
            if ob is not None:
                text = onbridge_text(self.app, ob)
                lbl.config(text=text.replace("⛓ On-Bridge · ", "→ ", 1))
                if tip is not None:
                    tip.text = t("onbridge_tip", name=ob.get("name") or ob.get("id", ""),
                                 bridge=text.replace("⛓ On-Bridge · ", "", 1))
            else:
                lbl.config(text=chain_bridge_text(cb, self.app))
                if tip is not None:
                    tip.text = t("chain_bridge_tip", name=chain_name_of(cb["chain"]) or cb["chain"], port=cb["port"])
            if not lbl.winfo_ismapped():
                lbl.pack(side=tk.LEFT, padx=(0, 12))
        except tk.TclError:
            pass

    # ── reserved exit of a chain (MODS_CONTRACT.md "Fastest favorites with reserved exits") ──
    # The chain runs private copies of this WireGuard / AmneziaWG tunnel (one key = one session): while the
    # reserve holds, the node itself is stopped and no start path may bring it up (button, autostart, Watcher,
    # reconnect, power recovery, IPC NODE_START / NODE_RESTART of the mods).
    RESERVE_PROTOS = ("wireguard", "amneziawg")

    def chain_reserve(self) -> Optional[dict]:
        """{"chain": "chain-N", "name": ...} while a chain reserves this node, else None (bad data too)."""
        return valid_chain_reserve(self.cfg.get("chain_reserve"))

    def is_reserved(self) -> bool:
        return self.chain_reserve() is not None

    def reserve_reason(self) -> str:
        """"зарезервирован цепочкой <name>" while reserved, else ""."""
        res = self.chain_reserve()
        return f"зарезервирован цепочкой {chain_reserve_name(res)}" if res else ""

    def reserve_refusal(self, cid: str) -> str:
        """Why the chain `cid` may not reserve this node ("" = it may)."""
        if self.is_system_proxy():
            return "System_Proxy не может быть зарезервирован цепочкой"
        if self.is_work_proxy():
            return "Work_Proxy не может быть зарезервирован цепочкой"
        if self.is_telegram_proxy():
            return "Telegram proxy не может быть зарезервирован цепочкой"
        if self.has_onbridge_chain():
            return "у прокси свой On-Bridge (служебная цепочка) - резерв невозможен"
        cb = self.chain_bridge()
        if cb is not None:                      # rides a chain as its exit (decision of the user 09.11.2026)
            return f"узел едет по цепочке {chain_name_of(cb['chain']) or cb['chain']} - резерв невозможен"
        proto = apps_model.proto_of_url(self.cfg.get("url"))
        if proto not in self.RESERVE_PROTOS:
            return "резерв возможен только для WireGuard / AmneziaWG"
        res = self.chain_reserve()
        if res is not None and res["chain"] != cid:
            return f"уже {self.reserve_reason()}"
        return ""

    def set_chain_reserve(self, cid: str = "", name: str = "") -> bool:
        """IPC NODE_RESERVE: reserve the node for the chain `cid` (a running node is stopped) or, with an empty
        cid, release it (the node is not started by itself). Saved in instances.json. True: a stop was begun.
        ValueError with the reason (in Russian) when the node may not be reserved."""
        if not cid:
            old = self.chain_reserve()
            self.cfg.pop("chain_reserve", None)
            if old is not None:
                self._log(f"🔒 [Reserve] Резерв цепочки {chain_reserve_name(old)} снят")
            self.app.save_all()
            self.app.update_overview_card(self)
            return False
        why = self.reserve_refusal(cid)
        if why:
            raise ValueError(why)
        new = valid_chain_reserve({"chain": cid, "name": name})
        if new is None:
            raise ValueError("bad arguments")
        old = self.chain_reserve()
        if old is not None and not new["name"]:
            new["name"] = old.get("name", "")
        self.cfg["chain_reserve"] = new
        self._should_run = False
        self._cancel_reconnect()
        self.app.save_all()
        busy = bool(self.running or self.is_transitioning or (self.process and self.process.poll() is None))
        if old != new:
            self._log(f"🔒 [Reserve] Зарезервирован цепочкой {chain_reserve_name(new)}"
                      + (" - остановка" if busy else ""))
        if busy:
            if self.is_transitioning:
                self._reserve_recheck()
            else:
                self.stop_async()
        self.app.update_overview_card(self)
        return busy

    RESERVE_RECHECK_MS = 1000

    def _reserve_recheck(self, tries: int = 60) -> None:
        """Reserved while starting / stopping: once settled, a node still running is stopped."""
        def check(n=tries):
            if self not in getattr(self.app, "instances", ()) or not self.is_reserved():
                return
            if self.is_transitioning:
                if n > 0:
                    self.app.after(self.RESERVE_RECHECK_MS, lambda: check(n - 1))
                return
            if self.running or (self.process and self.process.poll() is None):
                self.stop_async()
        try:
            self.app.after(self.RESERVE_RECHECK_MS, check)
        except Exception:
            pass

    def _refuse_reserved(self, callback=None) -> bool:
        """Every start path: a reserved node is not started; the reason goes to the log and the status line.
        True: refused (callback(False) called)."""
        why = self.reserve_reason()
        if not why:
            return False
        self._should_run = False
        self._cancel_reconnect()
        self._log(f"🔒 [Reserve] Не запущен: {why}")
        if threading.current_thread() is threading.main_thread():
            try:
                if self.status_label and self.status_label.winfo_exists():
                    self.status_label.config(text=f"🔒 {why}")
            except Exception:
                pass
        if callback:
            try:
                callback(False)
            except Exception:
                pass
        return True

    def _tell_reserved(self) -> bool:
        """Start button / menu (a user's click): the reason in a dialog. True: the node is reserved."""
        why = self.reserve_reason()
        if not why:
            return False
        self._refuse_reserved()
        messagebox.showinfo("vless2socks", f"{self.get_display_name()}: {why}.\n"
                            "Пока цепочка держит этот выход, прокси нельзя запустить.")
        return True

    def reserve_badge(self) -> str:
        """" 🔒 резерв цепочки <name> " while reserved, else ""."""
        res = self.chain_reserve()
        return f" 🔒 резерв цепочки {chain_reserve_name(res)} " if res else ""

    def _open_reserving_chain(self) -> None:
        res = self.chain_reserve()
        if res and hasattr(self.app, "open_chains_mod"):
            self.app.open_chains_mod(res["chain"])

    # ── bridge choice and bridge IP (SYSTEM_PROFILE_SPEC.md 15.4) ──
    def bridge_choice(self) -> tuple:
        """(port of the chosen bridge or None for auto, strict: only that bridge)."""
        try:
            pref = int(self.cfg["bridge_pref"]) if self.cfg.get("bridge_pref") not in (None, "") else None
        except (TypeError, ValueError):
            pref = None
        return pref, bool(self.cfg.get("bridge_strict", False)) and pref is not None

    def set_bridge_choice(self, pref: Optional[int], strict: bool = False) -> bool:
        """"Bridge setup" modal: the bridge this On-Bridge proxy goes through (None: auto, the first working
        one). Saved in instances.json; a running proxy restarts through it. False when nothing changed."""
        pref = None if pref is None else int(pref)
        strict = bool(strict) and pref is not None
        if (pref, strict) == self.bridge_choice():
            return False
        if pref is None:
            self.cfg.pop("bridge_pref", None)
            self.cfg.pop("bridge_strict", None)
        else:
            self.cfg["bridge_pref"] = pref
            self.cfg["bridge_strict"] = strict
        self._bridge_failed = set()
        self._bridge_direct = False
        self.app.save_all()
        self._record_bridge_event("choice", pref, strict)
        what = "auto (first working bridge)" if pref is None else f":{pref}" + (" only" if strict else " first")
        restart = self.running and not self.is_transitioning and self.is_on_bridge() and not self.is_bridge_node()
        self._log(f"🌉 [Bridge] bridge choice: {what}" + (" - restarting to apply" if restart else ""))
        if restart:
            self.restart(blocking=False)
        self.app.update_overview_card(self)
        return True

    def _notify_bridge_up(self) -> None:
        """This node is up: as a bridge it takes back the On-Bridge nodes waiting for one (03.11.2026)."""
        try:
            if self.is_bridge_node() and hasattr(self.app, "_on_bridge_up"):
                self.app._on_bridge_up(self)
        except Exception as err:
            self._safe_log(f"⚠️ [Bridge] bridge-up hook: {err}")

    def _bridge_candidates(self) -> list:
        from vless2socks import bridge
        pref, strict = self.bridge_choice()
        return bridge.preferred_ports(self.app._bridge_ports(), pref, strict)

    def _record_bridge_event(self, event: str, port: Optional[int] = None, strict: bool = False) -> None:
        try:
            own = int(self.get_listen()[1])
            ip_history.record_bridge_event(own, event, port, strict, name=self.get_display_name())
        except Exception:
            pass

    def check_bridge_ip_now(self, done: Optional[Callable[[dict], Any]] = None) -> bool:
        """IP of the bridge this On-Bridge proxy rides now: the exit IP of the bridge's own SOCKS5 - the
        address the proxy's VLESS server sees. Fresh (no geo cache), in the background; the result goes to
        the proxy's IP history (bridge part). False when the proxy rides no bridge now (stopped, direct)."""
        via = getattr(self, "_bridge_port", None)
        if not (self.running and via and self._bridge_via_active()):
            self._log("🌉 [Bridge IP] not checked: the proxy does not go through a bridge now")
            return False
        via = int(via)
        bridge_inst = self.app._bridge_instance(via) if hasattr(self.app, "_bridge_instance") else None
        bridge_name = bridge_inst.get_display_name() if bridge_inst is not None else ""
        measure = via                       # the port the bridge IP is fetched through
        if bridge_inst is None and self.rides_chain():             # the bridge port of a chain: its name
            bridge_name = chain_bridge_text(self.chain_bridge(), self.app)
            # the chain's bridge-in reaches only this node's server (SPEC 15.7): measure through the socket of
            # hop 1 - the same exit the node's server sees
            measure = chain_bridge_measure_port(self.app, self.chain_bridge())
            if not measure:
                self._log(f"🌉 [Bridge IP] not checked: bridge :{via} of the chain reaches only the node's server "
                          "and the bridge hop has no own socket")
                return False

        def work():
            try:
                geo_ip.invalidate_cache("127.0.0.1", measure)
            except Exception:
                pass
            data = geo_ip.fetch_geo_via_socks("127.0.0.1", measure)
            ok = bool(data.get("verified") and data.get("ip"))
            try:
                ip_history.record_bridge(int(self.get_listen()[1]), ok, via, ip=data.get("ip", ""),
                                         country=data.get("country", ""), flag=data.get("flag", ""),
                                         error=data.get("error", ""), bridge_name=bridge_name,
                                         name=self.get_display_name())
            except Exception:
                pass
            if ok and getattr(self, "_bridge_port", None) == via and self.running:
                self._bridge_ip_confirmed = (via, time.time())
            self._safe_log(f"🌉 [Bridge IP] :{via} {bridge_name} -> "
                           + (f"{data.get('flag', '')} {data.get('country', '')} ({data.get('ip')})" if ok
                              else f"no IP ({data.get('error') or 'no answer'})"))
            self._dispatch_ui(lambda: self.app.update_overview_card(self))
            if done is not None:
                try:
                    done(data)
                except Exception:
                    pass

        submit_background(work)
        return True

    def bridge_view(self) -> dict:
        """What the GUI shows about the bridge of an On-Bridge proxy: the last confirmed bridge IP (from the
        IP history, it survives restarts and switching On-Bridge off), when it was checked, the bridge it
        went through, the bridge in use now, and whether this run confirmed it (green / gray icon)."""
        try:
            port = int(self.get_listen()[1])
        except ValueError:
            port = 0
        last = ip_history.bridge_last(port) if port else {}
        via = getattr(self, "_bridge_port", None) if self.running else None
        conf = getattr(self, "_bridge_ip_confirmed", None)
        return {
            "ip": last.get("last_ip", ""), "flag": last.get("last_flag", ""), "country": last.get("last_country", ""),
            "checked_at": last.get("last_ok_at", 0.0), "checked_port": last.get("port"),
            "checked_name": last.get("name", ""), "via": via,
            "direct": bool(self.running and getattr(self, "_bridge_direct", False)),
            "confirmed": bool(self.running and conf and via and conf[0] == via),
            "choice": self.bridge_choice(),
        }

    def bridge_summary(self) -> str:
        """':1191 · 5.6.7.8 · 03.11.26 10:15' - the bridge part of the cards ('' when nothing to show)."""
        v = self.bridge_view()
        parts = []
        if v["via"]:
            parts.append(f":{v['via']}")
        elif v["direct"]:
            parts.append(t("topo_fallback_direct", n="").strip(": "))
        if v["ip"]:
            ip = v["ip"]
            if v["checked_port"] and v["checked_port"] != v["via"]:
                ip += f" (:{v['checked_port']})"         # checked through another bridge than the one in use
            parts.append(ip)
            if v["checked_at"]:
                parts.append(time.strftime("%d.%m %H:%M", time.localtime(v["checked_at"])))
        elif v["via"]:
            parts.append(t("bridge_ip_never"))
        return " · ".join(parts)

    def _repick_bridge(self, reason: str) -> None:
        """The bridge in use does not carry this On-Bridge proxy: mark it failed, quick-pick a bridge that
        reaches the proxy's server (all bridges at once, a few seconds) and restart through it."""
        if getattr(self, "_bridge_picking", False):
            return
        failed_port = getattr(self, "_bridge_port", None)
        if failed_port is not None:
            self._bridge_failed = set(getattr(self, "_bridge_failed", set())) | {failed_port}
        self._log(f"🌉 [Bridge] no egress through bridge :{failed_port} ({reason}) - picking another bridge")
        self._bridge_picking = True
        self._bridge_pick_async()

    def _bridge_pick_async(self) -> None:
        threading.Thread(target=self._bridge_pick_and_restart, daemon=True, name="bridge-pick").start()

    def _bridge_pick_and_restart(self) -> None:
        """Worker: test every remaining bridge against this proxy's server, drop the ones that fail,
        then restart (the restart takes the first bridge left, or goes direct)."""
        from vless2socks import bridge
        try:
            try:
                own = int(self.get_listen()[1])
            except ValueError:
                own = 0
            failed = set(getattr(self, "_bridge_failed", set()))
            candidates = [p for p in self._bridge_candidates()
                          if p != own and p not in failed and self.app._bridge_state(p) in ("up", "starting")]
            url = str(self.cfg.get("url", ""))
            info = bridge.server_of(url)
            if info and candidates:
                results = bridge.quick_pick(candidates, *info, socks=bridge.socks_upstream(url))
                failed |= {p for p, ok in results.items() if not ok}
                good = [p for p in candidates if results.get(p)]
                self._safe_log(f"🌉 [Bridge] quick pick: {', '.join(f':{p}' for p in good) or 'no bridge'} "
                               f"reaches {info[0]}:{info[1]}" + ("" if good else " - going direct"))
            self._bridge_failed = failed
        finally:
            self._bridge_picking = False
        self._dispatch_ui(lambda: self.restart(blocking=False))

    def _upstream_fail_limit(self) -> int:
        # Through a bridge a dead route moves on sooner (~40 s): the Claude session of the set may ride on it
        return BRIDGE_FALLBACK_THRESHOLD if self._bridge_route_active() else SELF_RECOVERY_FAIL_THRESHOLD

    def _is_idle_tun_node(self) -> bool:
        """True while System TUN is active and this proxy hairpins through v2s-system (`SYSTEM_TUN_TUNNEL`) without
        serving any pinned profile (System / Work / Telegram), active bridge/chain exit, or enabled chain hop/unit."""
        if getattr(self, "_system_tun_mode", None) != "tunnel":
            return False
        app_dict = getattr(getattr(self, "app", None), "__dict__", None)
        if isinstance(app_dict, dict):
            view = app_dict.get("_system_tun_view")
            if isinstance(view, tuple) and len(view) >= 1 and not view[0]:
                return False
        for pred in ("is_system_proxy", "is_work_proxy", "is_telegram_proxy",
                     "rides_chain", "_bridge_via_active", "has_onbridge_chain"):
            fn = getattr(self, pred, None)
            if callable(fn):
                try:
                    if fn():
                        return False
                except Exception:
                    pass
        sid = str((getattr(self, "cfg", None) or {}).get("sid") or "")
        if sid and sid in _active_chain_sids():
            return False
        return True

    def _deep_probe(self) -> bool:
        """End-to-end probe (8.5): SystemProfile nodes, On-Bridge nodes and the bridges themselves; and the
        AmneziaWG / WireGuard nodes (13.11.2026): their mihomo answers CONNECT and outlives a dead server - an
        NL-FREE node behind Discord's chain stayed "healthy" on the shallow probe with almost nothing passing."""
        return (self.is_system_proxy() or self.is_on_bridge() or self.is_bridge_node() or self.rides_chain()
                or self._userspace_tunnel())

    def _userspace_tunnel(self) -> bool:
        url = str(self.cfg.get("url") or "").lstrip().lower()
        return url.startswith(("amneziawg://", "awg://", "wireguard://", "wg://"))

    def _runtime_cfg(self) -> dict:
        """_runtime_cfg_base + the System TUN binding (build/system_tun_brief.md, 16.11.2026): while it is on, auto
        sendThrough is off for every node but the hops of the main node and the nodes with an explicit sendThrough
        (config_builder.apply_system_tun). The mode is remembered: VlessApp._system_tun_tick restarts a node whose
        binding changed."""
        cfg = self._runtime_cfg_base()
        on, direct = False, frozenset()
        has_via = bool(str(cfg.get("bridgeVia") or "").strip())
        sid = str(self.cfg.get("sid") or "")
        direct_awg = self._is_amneziawg() and not has_via
        try:
            from vless2socks.xray import config_builder
            on, direct = self.app._system_tun_direct()
            exe = config_builder.ensure_direct_xray() if on else None
            self._system_tun_mode = config_builder.apply_system_tun(
                cfg, enabled=on, direct=(sid in direct or direct_awg), direct_xray=str(exe or ""))
        except Exception as err:
            self._system_tun_mode = None
            self._safe_log(f"⚠️ [System TUN] {err}")
        if self._is_amneziawg():
            next_eng = str(getattr(self, "_awg_next_engine", "") or "").strip().lower()
            if next_eng:
                cfg["awg_engine"] = next_eng
                self._awg_next_engine = ""
                self._in_awg_fallback = False
            else:
                cfg["awg_engine"] = self._effective_awg_engine_setting()
            # System TUN routing-loop fix: direct AmneziaWG (no bridgeVia) must bypass v2s-system via physical interface
            if direct_awg and (on or cfg.get("tun_bypass") is True or sid in direct or self._system_tun_mode == "direct"):
                cfg["tun_bypass"] = True
                cfg["system_tun_mode"] = "direct"
            self._awg_tun_bypass_applied = bool(cfg.get("tun_bypass") is True)
            bind_val = str(
                cfg.get("bind_interface")
                or settings_manager.get_setting(settings_manager.AWG_BIND_KEY, "")
                or ""
            ).strip()
            if bind_val:
                cfg["bind_interface"] = bind_val
        return cfg

    def _runtime_cfg_base(self) -> dict:
        """What goes into instances/.instance_<id>.json for main.py: the saved cfg, plus "bridgeVia"
        (local port of the bridge picked now) for a flagged node. Never written to instances.json."""
        from vless2socks import bridge
        cfg = dict(self.cfg)
        cfg.pop("bridgeVia", None)
        self._bridge_port = None
        cb = self.chain_bridge()
        self._chain_bridge_applied = cb["port"] if cb else None
        if cb is not None:
            # exit node of a chain: always through the chain's bridge port - no pick, no quick pick, no rotation
            # and no fall back to direct (direct is what the provider blocks), MODS_CONTRACT.md "Exit node"
            self._bridge_direct = False
            self._bridge_direct_wait = False
            self._bridge_port = cb["port"]
            cfg["bridgeVia"] = bridge.via_value(cb["port"])
            self._safe_log(f"⛓ [Chain] через цепочку {cb['chain']} :{cb['port']}")
            return cfg
        if self._bridge_route_active():
            try:
                own = int(self.get_listen()[1])
            except ValueError:
                own = 0
            failed = getattr(self, "_bridge_failed", set())
            auto = getattr(self, "_bridge_auto_port", None)        # SystemProfile upkeep chose it (04.11.2026)
            if (auto is not None and auto != own and auto not in failed and auto in self._bridge_candidates()
                    and self.app._bridge_state(auto) == "up"):
                port = auto
            else:
                self._bridge_auto_port = None
                port = bridge.pick_port(self._bridge_candidates(), own, failed, self.app._bridge_state)
            if port is None:
                self._bridge_direct = True
                # bridges are there but none is up yet (GUI start: this node came up before the bridges) -
                # not a failure: the first bridge that comes up takes the node back (_on_bridge_up, 03.11.2026)
                self._bridge_direct_wait = any(p != own and p not in failed for p in self._bridge_candidates())
                self._safe_log("🌉 [Bridge] no bridge up yet - going direct, back to a bridge when one is up"
                               if self._bridge_direct_wait else "🌉 [Bridge] no bridge left for this node - going direct")
            else:
                self._bridge_direct_wait = False
                self._bridge_port = port
                cfg["bridgeVia"] = bridge.via_value(port)
                self._safe_log(f"🌉 [Bridge] route through bridge :{port}")
        return cfg


def _center_over(win: tk.Toplevel, parent: tk.Misc) -> None:
    """Place a dialog at the center of its parent window, using the dialog's natural size."""
    try:
        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - w) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - h) // 3
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
    except Exception:
        pass


def geo_text_of(inst: "ProxyInstance") -> str:
    """Card geo line (SYSTEM_PROFILE_SPEC.md 16): flag, country, then the IP checked now or the last confirmed
    one with the date it was last confirmed and the days it has been confirmed and unchanged."""
    v = inst.ip_view()
    flag = "" if v["flag"] in ("", "🌐") else f"{v['flag']} "     # the globe is drawn before it already
    text = f"{flag}{v['country']}"
    summary = inst.ip_summary()
    return f"{text} · {summary}" if summary else text


def globe_color_of(inst: "ProxyInstance") -> str:
    """Green globe: an IP check passed in this run of the proxy; gray: not (yet) / stopped."""
    return C["green"] if inst.ip_view()["confirmed"] else C["muted"]


GLOBE_PROBE_HOST, GLOBE_PROBE_PATH = "www.gstatic.com", "/generate_204"


def globe_probe(port: int, timeout: float = 8.0) -> bool:
    """The manual check of a node (click on its globe): GET http://www.gstatic.com/generate_204 through its SOCKS5
    on 127.0.0.1:port answers 204 within ``timeout``. Blocking - call it from a worker thread."""
    import asyncio
    from vless2socks.socks_client import http_get_via_socks5

    async def run():
        return await asyncio.wait_for(
            http_get_via_socks5("127.0.0.1", int(port), host=GLOBE_PROBE_HOST, port=80, path=GLOBE_PROBE_PATH,
                                timeout=timeout), timeout + 1.0)

    loop = asyncio.new_event_loop()
    try:
        status, _body = loop.run_until_complete(run())
    except Exception:
        return False
    finally:
        loop.close()
    parts = str(status).split()
    return len(parts) >= 2 and parts[1] == "204"


def shows_bridge(inst: Optional["ProxyInstance"]) -> bool:
    """On-Bridge proxies (not bridges themselves) show the bridge part on their cards (15.4); a node that rides
    a chain counts as On-Bridge too (its bridge is the chain's bridge port)."""
    if inst is None:
        return False
    if (inst.is_on_bridge() and not inst.is_bridge_node()) or inst.rides_chain():
        return True
    has = getattr(inst, "has_onbridge_chain", None)          # service chain made, the mod not applied it yet
    return bool(has()) if has is not None else False


# ── exit node of a chain (mod "Цепочки", MODS_CONTRACT.md "Exit node") ──
#: bridge ports of the chains (chains_model.BRIDGE_PORTS)
CHAIN_BRIDGE_PORTS = range(2000, 2100)


def valid_chain_bridge(raw) -> Optional[dict]:
    """{"chain": "chain-N", "port": 2000..2099} normalized, None for anything else."""
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("chain") or "")
    try:
        port = int(raw.get("port"))
    except (TypeError, ValueError):
        return None
    if not (cid.startswith("chain-") and cid[6:].isdigit() and int(cid[6:]) > 0) or port not in CHAIN_BRIDGE_PORTS:
        return None
    return {"chain": cid, "port": port}


def parse_chain_bridge_args(args) -> Optional[tuple]:
    """NODE_CHAIN_BRIDGE arguments -> (sid, chain id, port); (sid, "", 0) clears; None: bad arguments."""
    if not isinstance(args, (list, tuple)) or len(args) != 3 or not str(args[0]).strip():
        return None
    sid, cid, raw = str(args[0]), str(args[1]), str(args[2])
    if cid == "-" and raw == "0":
        return sid, "", 0
    cb = valid_chain_bridge({"chain": cid, "port": raw if raw.isdigit() else None})
    return (sid, cb["chain"], cb["port"]) if cb else None


# ── reserved exit of a chain (MODS_CONTRACT.md "Fastest favorites with reserved exits") ──
def valid_chain_reserve(raw) -> Optional[dict]:
    """{"chain": "chain-N", "name": "<chain name at reserve time>"} normalized, None for anything else."""
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("chain") or "").strip()
    if not (cid.startswith("chain-") and cid[6:].isdigit() and int(cid[6:]) > 0):
        return None
    return {"chain": cid, "name": str(raw.get("name") or "").strip()[:120]}


def parse_node_reserve_args(args) -> Optional[tuple]:
    """NODE_RESERVE arguments ([sid, chain id, name] - the name is the rest of the line) -> (sid, chain id, name);
    "<sid> - 0" / "<sid> - -" / "<sid> -" -> (sid, "", "") = release; None: bad arguments."""
    if not isinstance(args, (list, tuple)) or len(args) not in (2, 3) or not str(args[0]).strip():
        return None
    sid, cid = str(args[0]).strip(), str(args[1]).strip()
    rest = str(args[2]).strip() if len(args) > 2 else ""
    if cid == "-":
        return (sid, "", "") if rest in ("", "0", "-") else None
    res = valid_chain_reserve({"chain": cid, "name": rest})
    return (sid, res["chain"], res["name"]) if res else None


def node_reserved(inst) -> bool:
    """A node a chain reserved (ProxyInstance.is_reserved); anything without it (fakes of tests) - False."""
    fn = getattr(inst, "is_reserved", None)
    try:
        return callable(fn) and fn() is True
    except Exception:
        return False


def chain_reserve_name(res: Optional[dict]) -> str:
    """The user name of the reserving chain now (renamed in the mod), else the name given at reserve time, else id."""
    if not res:
        return ""
    return chain_name_of(res["chain"]) or res.get("name") or res["chain"]


#: (stamp of settings.json, {chain id: user name}) - the names are read again only when the file changed
_chain_names_cache: Optional[tuple] = None


def chain_names() -> dict:
    """{chain id: user name} of settings.json "chains" (chains_model); {} when it cannot be read."""
    global _chain_names_cache
    # 18.11.2026: settings_manager.file_stamp - the same (path, mtime_ns, size), one stat per read_scope (NODE_LIST)
    stamp = settings_manager.file_stamp()
    if stamp is not None and _chain_names_cache is not None and _chain_names_cache[0] == stamp:
        return _chain_names_cache[1]
    try:
        import chains_model
        names = {c.get("id"): str(c.get("name") or "") for c in chains_model.load().get("chains", [])}
    except Exception:
        names = {}
    if stamp is not None:
        _chain_names_cache = (stamp, names)
    return names


def chain_name_of(cid: str) -> str:
    return chain_names().get(cid, "")


#: start tiers of the nodes the chains need (startup order): hop 1 candidates / bridges, other hops, exit nodes
CHAIN_TIER_HOP1, CHAIN_TIER_HOP, CHAIN_TIER_EXIT = 0, 1, 2          # = chains_model.TIER_*


def chain_start_tiers(instances, data: Optional[dict] = None, apps_data=None) -> dict:
    """{sid: tier} of the nodes the chains kept up wait for (chains_model.start_tiers: hop 1 / bridges 0, other
    hops and service nodes 1, exits 2). {} when the data cannot be read. Lean startup (chains_model.lean_reserve,
    16.11.2026): only the refs / prefs of the hops and units plus the spare candidates - the same set the Watcher
    keeps up (auto_rotation.chain_nodes)."""
    try:
        import chains_model
        if data is None:
            data = chains_model.load()
        if apps_data is None:
            apps_data = apps_model.load()
        reserve = chains_model.lean_reserve()
    except Exception:
        return {}
    return chains_model.start_tiers(data, apps_data, instances, reserve)


def startup_log_file(line: str) -> None:
    """Best effort: one line to logs/startup.log next to settings.json (the host log lives in memory only)."""
    try:
        folder = Path(settings_manager.SETTINGS_FILE).parent / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        with open(folder / "startup.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")
    except Exception:
        pass


def autostart_timer(app, queued: list, chain_nodes: set):
    """on_launched of the startup wave: one "⏱ [Autostart]" line when the chain nodes are all launched and one
    when every autostart proxy is, to the host log and logs/startup.log (seconds since the autostart began;
    the time since the program start in brackets)."""
    t0 = time.monotonic()
    left_all = {id(i) for i in queued}
    left_chain = {id(i) for i in chain_nodes}
    n_all, n_chain = len(left_all), len(left_chain)
    ok = {"all": 0, "chain": 0}

    def line(text):
        now = time.monotonic()
        msg = f"⏱ [Autostart] {text} in {now - t0:.1f} s (since autostart; {now - _APP_T0:.1f} s since app start)"
        app._log(msg)
        submit_background(startup_log_file, msg)

    def chain_line():
        line(f"chain nodes: {ok['chain']} started" + (f" of {n_chain}" if ok["chain"] != n_chain else ""))

    def all_line():
        line(f"all: {ok['all']} proxies" + (f" of {n_all}" if ok["all"] != n_all else ""))

    def on_launched(inst, started):
        key = id(inst)
        if key in left_chain:
            left_chain.discard(key)
            ok["chain"] += bool(started)
            if not left_chain:
                chain_line()
        if key in left_all:
            left_all.discard(key)
            ok["all"] += bool(started)
            if not left_all:
                all_line()

    if not n_chain:
        chain_line()
    if not n_all:
        all_line()
    return on_launched


def chain_bridge_measure_port(app, cb: Optional[dict]) -> Optional[int]:
    """The port to check the bridge IP of a node riding the chain `cb` through: the chain's bridge-in is open only
    to the node's server (SYSTEM_PROFILE_SPEC.md 15.7), so the IP is fetched through the own socket of the hop
    before the node - hop 1 (a running proxy) when the node is hop 2, as in every service chain. None - no such
    socket (the node is hop 3+ or hop 1 is not a running proxy)."""
    if not cb:
        return None
    try:
        import chains_model
        chain = chains_model.find(chains_model.load(), cb["chain"])
        if chain is None or chains_model.node_index(chain) != 1:
            return None
        hop1 = (chain.get("hops") or [{}])[0] or {}
        sid = str(hop1.get("ref") or "")
        if hop1.get("kind", "proxy") != "proxy" or not sid:
            return None
        inst = next((i for i in getattr(app, "instances", ()) if i.cfg.get("sid", "") == sid), None)
        if inst is None or not inst.running:
            return None
        return int(inst.get_listen()[1])
    except Exception:
        return None


def chain_bridge_text(cb: dict, app=None) -> str:
    """"⛓ On-Bridge · discord.wireguard" (the chain id when the chain has no name / is unknown); the service chain
    of an On-Bridge node (stage 2): "⛓ On-Bridge · <bridge now> :<its port>" when `app` is given."""
    chain = onbridge_chains()[1].get(cb["chain"]) if app is not None else None
    if chain is not None:
        return onbridge_text(app, chain)
    return f"⛓ On-Bridge · {chain_name_of(cb['chain']) or cb['chain']}"


# ── On-Bridge via chains (stage 2, build/onbridge_chains_brief.md) ──
#: (stamp of settings.json, {node sid: service chain}, {chain id: service chain})
_onbridge_cache: Optional[tuple] = None


def _is_service_chain(chain: dict) -> bool:
    import chains_model
    is_service = getattr(chains_model, "is_service", None)
    if is_service is not None:
        try:
            return bool(is_service(chain))
        except Exception:
            return False
    return chain.get("service") == getattr(chains_model, "SERVICE_ONBRIDGE", "on_bridge")


def onbridge_chains() -> tuple:
    """({node sid: service chain "On-Bridge · <node>"}, {chain id: that chain}) of settings.json "chains"; read
    again only when the file changed (every card asks at every redraw)."""
    global _onbridge_cache
    # 18.11.2026: settings_manager.file_stamp - the same (path, mtime_ns, size), one stat per read_scope (NODE_LIST);
    # py-spy: this stat per node (several times per node) was ~8% of the GUI process
    stamp = settings_manager.file_stamp()
    if stamp is not None and _onbridge_cache is not None and _onbridge_cache[0] == stamp:
        return _onbridge_cache[1], _onbridge_cache[2]
    by_node, by_id = {}, {}
    try:
        import chains_model
        for c in chains_model.load().get("chains", []):
            if _is_service_chain(c) and c.get("node"):
                by_node.setdefault(str(c["node"]), c)
                by_id[c.get("id")] = c
    except Exception:
        by_node, by_id = {}, {}
    if stamp is not None:
        _onbridge_cache = (stamp, by_node, by_id)
    return by_node, by_id


def onbridge_reset_cache() -> None:
    global _onbridge_cache, _chain_names_cache
    _onbridge_cache = None
    _chain_names_cache = None


def onbridge_bridge_of(app, chain: dict):
    """(bridge sid now = ref of hop 1, the bridge proxy or None) of a service chain."""
    hops = (chain or {}).get("hops") or [{}]
    sid = str((hops[0] or {}).get("ref") or "")
    inst = next((i for i in getattr(app, "instances", ()) if sid and i.cfg.get("sid", "") == sid), None)
    return sid, inst


def onbridge_text(app, chain: dict) -> str:
    """"⛓ On-Bridge · SWEDEN 3 :1191" - the bridge now of a service chain (its sid when the proxy is gone;
    "waits for a bridge" when there is none)."""
    sid, inst = onbridge_bridge_of(app, chain)
    if inst is not None:
        try:
            port = inst.get_listen()[1]
        except Exception:
            port = ""
        return f"⛓ On-Bridge · {inst.get_display_name()} :{port}"
    return f"⛓ On-Bridge · {sid or t('onbridge_waiting')}"


def bridge_color_of(inst: "ProxyInstance") -> str:
    """Green bridge icon: the IP of the bridge in use was checked in this run of the proxy; gray: not."""
    return C["green"] if inst.bridge_view()["confirmed"] else C["muted"]


# ── New WorkSpace dialog (workspaces.py, SYSTEM_PROFILE_SPEC.md 17) ──
class WorkspaceCreateDialog(tk.Toplevel):
    """"+" next to the header WorkSpace selector: a name, the source shown ("Display": all proxies or one
    WorkSpace), then groups and proxies picked with mass selection. "Create" makes the WorkSpace and shows it."""

    def __init__(self, app: "VlessApp", show: bool = True):
        super().__init__(app)
        self.app = app
        bg = C["bg"]
        self.title(t("ws_create_title"))
        self.configure(bg=bg)
        self.transient(app)
        fam = ui_font(app).cget("family")
        number = max((w["number"] for w in workspaces.load()), default=0) + 1

        top = tk.Frame(self, bg=bg)
        top.pack(fill=tk.X, padx=12, pady=(12, 4))
        tk.Label(top, text=t("ws_create_name"), font=(fam, 9), fg=C["subtext"], bg=bg).grid(row=0, column=0, sticky="w")
        self.name_var = tk.StringVar(master=self, value=f"WorkSpace{number}")
        tk.Entry(top, textvariable=self.name_var, font=(fam, 10), width=28, bg=C["overlay"], fg=C["text"],
                 insertbackground=C["text"], relief=tk.FLAT).grid(row=0, column=1, sticky="w", padx=(8, 0), ipady=2)
        tk.Label(top, text=t("ws_create_source"), font=(fam, 9), fg=C["subtext"], bg=bg).grid(
            row=1, column=0, sticky="w", pady=(6, 0))
        self._sources = [("", t("ws_all_proxies"))] + [(w["id"], w["name"]) for w in workspaces.load()]
        self.source_var = tk.StringVar(master=self, value=self._sources[0][1])
        src = ttk.Combobox(top, textvariable=self.source_var, values=[n for _, n in self._sources],
                           state="readonly", width=26)
        src.grid(row=1, column=1, sticky="w", padx=(8, 0), pady=(6, 0))
        src.bind("<<ComboboxSelected>>", lambda e: self._fill())

        mass = tk.Frame(self, bg=bg)
        mass.pack(fill=tk.X, padx=12, pady=(6, 4))
        for text, cmd in ((t("btn_select_all"), self.select_all), (t("btn_clear_selection"), self.clear_all),
                          (t("filter_updated_today"), self.select_updated_today)):
            MacButton(mass, text=text, variant="secondary", command=cmd).pack(side=tk.LEFT, padx=(0, 6))

        box = tk.Frame(self, bg=bg)
        box.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 6))
        self._canvas = tk.Canvas(box, bg=bg, highlightthickness=0, width=560, height=380)
        sb = ttk.Scrollbar(box, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=sb.set)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._inner = tk.Frame(self._canvas, bg=bg)
        self._canvas.create_window((0, 0), window=self._inner, anchor="nw")
        self._inner.bind("<Configure>", lambda e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))

        bottom = tk.Frame(self, bg=bg)
        bottom.pack(fill=tk.X, padx=12, pady=(0, 12))
        self.count_lbl = tk.Label(bottom, text="", font=(fam, 9), fg=C["subtext"], bg=bg)
        self.count_lbl.pack(side=tk.LEFT)
        MacButton(bottom, text=t("btn_cancel_dialog"), variant="secondary", command=self.destroy).pack(side=tk.RIGHT)
        MacButton(bottom, text=t("ws_create_btn"), variant="primary", command=self.create).pack(side=tk.RIGHT, padx=(0, 6))

        self.group_vars: dict = {}
        self.proxy_vars: dict = {}
        self._fill()
        self.bind("<Escape>", lambda e: self.destroy())
        if show:
            _center_over(self, app)
            try:
                self.grab_set()
            except tk.TclError:
                pass
        else:
            self.withdraw()

    def source_pool(self) -> list:
        """Proxies offered: all, or those of the WorkSpace picked as "Display"."""
        ws_id = next((i for i, n in self._sources if n == self.source_var.get()), "")
        ws = workspaces.get(ws_id) if ws_id else None
        return workspaces.members(ws, self.app.instances) if ws is not None else list(self.app.instances)

    def _fill(self) -> None:
        for w in self._inner.winfo_children():
            w.destroy()
        bg, fam = C["bg"], ui_font(self.app).cget("family")
        pool = self.source_pool()
        groups = proxy_groups.load_groups()
        known = {g["id"] for g in groups}
        self.group_vars, self.proxy_vars = {}, {}

        def check(text, var, color):
            tk.Checkbutton(self._inner, text=text, variable=var, font=(fam, 9), fg=color, bg=bg,
                           selectcolor=C["overlay"], activebackground=bg, activeforeground=C["blue"],
                           anchor="w", command=self._update_count).pack(fill=tk.X, anchor="w")

        tk.Label(self._inner, text=t("ws_create_groups"), font=(fam, 8, "bold"), fg=C["subtext"], bg=bg).pack(
            anchor="w", pady=(2, 2))
        for g in groups:
            n = sum(1 for i in pool if g["id"] in i.get_group_ids(known))
            if not n:
                continue
            var = tk.BooleanVar(master=self, value=False)
            self.group_vars[g["id"]] = var
            check(f"📁 {g['name']}   ({n})", var, C["text"])
        tk.Label(self._inner, text=t("ws_create_proxies"), font=(fam, 8, "bold"), fg=C["subtext"], bg=bg).pack(
            anchor="w", pady=(8, 2))
        for inst in pool:
            var = tk.BooleanVar(master=self, value=False)
            self.proxy_vars[inst] = var
            check(f"{inst.get_display_name()}   :{inst.get_listen()[1]}", var, C["text"])
        self._update_count()

    def _update_count(self) -> None:
        try:
            self.count_lbl.config(text=t("ws_create_count", groups=sum(v.get() for v in self.group_vars.values()),
                                         proxies=sum(v.get() for v in self.proxy_vars.values())))
        except tk.TclError:
            pass

    def select_all(self) -> None:
        for v in list(self.group_vars.values()) + list(self.proxy_vars.values()):
            v.set(True)
        self._update_count()

    def clear_all(self) -> None:
        for v in list(self.group_vars.values()) + list(self.proxy_vars.values()):
            v.set(False)
        self._update_count()

    def select_updated_today(self) -> None:
        """Mass selection: only the proxies whose IP was confirmed today (groups are left as they are)."""
        for inst, v in self.proxy_vars.items():
            v.set(self.app._ip_updated_today(inst))
        self._update_count()

    def create(self) -> Optional[dict]:
        ws = workspaces.create()
        workspaces.rename(ws["id"], self.name_var.get())
        for gid, v in self.group_vars.items():
            if v.get():
                workspaces.set_group(ws["id"], gid, True)
        for inst, v in self.proxy_vars.items():
            if v.get():
                workspaces.set_proxy(inst.cfg, ws["id"], True)
        ws = workspaces.get(ws["id"])
        self.app._log(f"🗂 [WorkSpace] created {ws['name']}: {len(workspaces.members(ws, self.app.instances))} proxies")
        self.destroy()
        self.app._ws_changed()
        self.app.set_current_workspace(ws["id"])
        return ws


# ── Bridge setup dialog (vless2socks/bridge.py, SYSTEM_PROFILE_SPEC.md 15.4) ──
class BridgeSetupDialog(tk.Toplevel):
    """Right click on an On-Bridge proxy (or on a profile card whose pinned node is On-Bridge) ->
    "Bridge setup": which bridge (a proxy with the 🌉 Bridge flag) this proxy goes through.

    "Auto" - the first working bridge in Overview order (as before). A chosen bridge is tried first and,
    when it does not carry the proxy, the others follow; "only this bridge" - no others (then direct).
    Each row: state, name, port and the last IP of that bridge. "Save" applies (a running proxy restarts)."""

    AUTO = "auto"

    def __init__(self, app: "VlessApp", inst: "ProxyInstance", show: bool = True):
        super().__init__(app)
        self.app, self.inst = app, inst
        bg = C["bg"]
        self.title(t("bridge_setup_title", name=inst.get_display_name()))
        self.configure(bg=bg)
        self.resizable(False, False)
        self.transient(app)
        fam = ui_font(app).cget("family")
        pref, strict = inst.bridge_choice()
        try:
            own = int(inst.get_listen()[1])
        except ValueError:
            own = 0
        self.bridges = [b for b in app._bridge_nodes() if int(b.get_listen()[1]) != own]
        ports = [int(b.get_listen()[1]) for b in self.bridges]

        tk.Label(self, text=t("bridge_setup_head", name=inst.get_display_name(), port=own), font=(fam, 10, "bold"),
                 fg=C["text"], bg=bg).pack(anchor="w", padx=12, pady=(10, 2))
        v = inst.bridge_view()
        now_text = (t("bridge_setup_now_via", port=v["via"]) if v["via"] else
                    t("bridge_setup_now_direct") if v["direct"] else t("bridge_setup_now_stopped"))
        if v["ip"]:
            now_text += " · " + t("bridge_setup_last_ip", ip=v["ip"], when=time.strftime(
                "%d.%m.%y %H:%M", time.localtime(v["checked_at"])) if v["checked_at"] else "")
        self.now_label = tk.Label(self, text=now_text, font=(fam, 9), fg=C["subtext"], bg=bg)
        self.now_label.pack(anchor="w", padx=12, pady=(0, 8))

        self.choice_var = tk.StringVar(master=self, value=str(pref) if pref in ports else self.AUTO)
        box = tk.Frame(self, bg=C["card"])
        box.pack(fill=tk.X, padx=12)
        self.radios = {}
        self._radio(box, self.AUTO, t("bridge_setup_auto"), C["text"], fam)
        for b, port in zip(self.bridges, ports):
            state = app._bridge_state(port)
            mark = {"up": ("●", C["green"]), "starting": ("●", C["yellow"])}.get(state, ("●", C["red"]))
            last = ip_history.last(port)        # 18.11.2026: scalar fields only, no copy of the records
            ip = last.get("last_ip", "")
            label = f"{b.get_display_name()} :{port}" + (f" · {ip}" if ip else "")
            self._radio(box, str(port), label, C["text"], fam, mark=mark)
        if not self.bridges:
            tk.Label(box, text=t("bridge_setup_none"), font=(fam, 9), fg=C["muted"], bg=C["card"],
                     justify=tk.LEFT).pack(anchor="w", padx=10, pady=6)
        if pref is not None and pref not in ports:
            tk.Label(self, text=t("bridge_setup_pref_gone", port=pref), font=(fam, 8), fg=C["yellow"],
                     bg=bg).pack(anchor="w", padx=12, pady=(4, 0))

        self.strict_var = tk.BooleanVar(master=self, value=bool(strict and pref in ports))
        self.strict_check = tk.Checkbutton(
            self, text=t("bridge_setup_strict"), variable=self.strict_var, font=(fam, 9), fg=C["text"], bg=bg,
            selectcolor=C["overlay"], activebackground=bg, activeforeground=C["text"], anchor="w")
        self.strict_check.pack(anchor="w", padx=8, pady=(8, 0))
        tk.Label(self, text=t("bridge_setup_hint"), font=(fam, 8), fg=C["subtext"], bg=bg, justify=tk.LEFT,
                 wraplength=420).pack(anchor="w", padx=12, pady=(2, 8))
        self.choice_var.trace_add("write", lambda *_: self._sync_strict())
        self._sync_strict()

        bar = tk.Frame(self, bg=bg)
        bar.pack(fill=tk.X, padx=12, pady=(0, 10))
        self.btn_check = tk.Button(bar, text=f"🌐🌉 {t('ctx_check_ip_bridge')}", font=(fam, 9), bg=C["overlay"],
                                   fg=C["text"], relief=tk.FLAT, padx=10, pady=3,
                                   command=lambda: app._check_ip_many([inst], with_bridge=True),
                                   state=tk.NORMAL if inst.running else tk.DISABLED)
        self.btn_check.pack(side=tk.LEFT)
        tk.Button(bar, text=t("btn_cancel"), font=(fam, 9), bg=C["overlay"], fg=C["text"], relief=tk.FLAT,
                  padx=12, pady=3, command=self.destroy).pack(side=tk.RIGHT)
        tk.Button(bar, text=t("bridge_btn_save"), font=(fam, 9, "bold"), bg=C["blue"], fg=C["bg"], relief=tk.FLAT,
                  padx=12, pady=3, command=self.save).pack(side=tk.RIGHT, padx=(0, 6))
        self.bind("<Escape>", lambda e: self.destroy())
        self.bind("<Return>", lambda e: self.save())
        if show:
            _center_over(self, app)
            try:
                self.grab_set()
            except tk.TclError:
                pass
        else:
            self.withdraw()

    def _radio(self, parent, value: str, label: str, fg: str, fam: str, mark=None) -> None:
        row = tk.Frame(parent, bg=C["card"])
        row.pack(fill=tk.X, padx=6, pady=1)
        if mark is not None:
            tk.Label(row, text=mark[0], fg=mark[1], bg=C["card"], font=(fam, 9)).pack(side=tk.LEFT, padx=(4, 0))
        rb = tk.Radiobutton(row, text=label, value=value, variable=self.choice_var, font=(fam, 9), fg=fg,
                            bg=C["card"], selectcolor=C["overlay"], activebackground=C["card"],
                            activeforeground=C["text"], anchor="w")
        rb.pack(side=tk.LEFT, fill=tk.X)
        self.radios[value] = rb

    def _sync_strict(self) -> None:
        auto = self.choice_var.get() == self.AUTO
        if auto:
            self.strict_var.set(False)
        try:
            self.strict_check.configure(state=tk.DISABLED if auto else tk.NORMAL)
        except tk.TclError:
            pass

    def selected(self) -> tuple:
        """(chosen bridge port or None for auto, strict)."""
        value = self.choice_var.get()
        if value == self.AUTO:
            return None, False
        return int(value), bool(self.strict_var.get())

    def save(self) -> bool:
        pref, strict = self.selected()
        changed = self.inst.set_bridge_choice(pref, strict)
        self.destroy()
        return changed


# ── IP history dialog (ip_history.py, SYSTEM_PROFILE_SPEC.md 16) ──
class IpHistoryDialog(tk.Toplevel):
    """Proxy tab -> "Connection history": the IP checks of the last 60 days, newest first.
    Consecutive checks with the same outcome are one row (from - to, number of checks)."""

    def __init__(self, app: "VlessApp", inst: "ProxyInstance", show: bool = True):
        super().__init__(app)
        self.app, self.inst = app, inst
        bg = C["bg"]
        self.title(t("ip_history_title", name=inst.get_display_name()))
        self.configure(bg=bg)
        self.transient(app)
        v = inst.ip_view()
        head = t("ip_line", summary=inst.ip_summary()) if v["ip"] else t("ip_never_confirmed")
        tk.Label(self, text=head, font=("Segoe UI", 10, "bold"), fg=C["text"], bg=bg).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(self, text=t("ip_history_hint", days=ip_history.RETENTION_DAYS), font=("Segoe UI", 8),
                 fg=C["subtext"], bg=bg).pack(anchor="w", padx=12, pady=(0, 6))
        cols = ("from", "to", "n", "result", "ip", "info")
        frame = tk.Frame(self, bg=bg)
        frame.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 6))
        self.tree = ttk.Treeview(frame, columns=cols, show="headings", height=14)
        widths = {"from": 120, "to": 120, "n": 60, "result": 70, "ip": 130, "info": 260}
        for c in cols:
            self.tree.heading(c, text=t(f"ip_col_{c}"))
            self.tree.column(c, width=widths[c], anchor="w", stretch=(c == "info"))
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.rows = []
        try:
            port = int(inst.get_listen()[1])
        except ValueError:
            port = 0
        fmt = lambda ts: time.strftime("%d.%m.%y %H:%M", time.localtime(ts)) if ts else ""
        items = [("ip", r) for r in (ip_history.history(port) if port else [])]
        # On-Bridge (15.4): bridge IP checks and On-Bridge on / off / choice events, kept after On-Bridge is off
        items += [("bridge", r) for r in (ip_history.bridge_history(port) if port else [])]
        items.sort(key=lambda kr: kr[1].get("to", 0), reverse=True)
        for kind, r in items:
            if kind == "bridge" and "event" in r:
                text = t(f"ip_bridge_event_{r['event']}") if r["event"] in ("on", "off") else (
                    t("ip_bridge_event_auto") if r.get("port") is None else
                    t("ip_bridge_event_choice", port=r["port"]) + (f" ({t('bridge_strict_short')})" if r.get("strict") else ""))
                row = (fmt(r.get("at")), "", "", "🌉", "", text)
            elif kind == "bridge":
                ok = bool(r.get("ok"))
                where = f"🌉 :{r.get('port', '')} {r.get('name', '')}".rstrip()
                row = (fmt(r.get("from")), fmt(r.get("to")), str(r.get("n", 1)),
                       "🌉✓" if ok else "🌉✗", r.get("ip", "") if ok else "",
                       f"{where} · " + (r.get("country", "") if ok else r.get("error", "")))
            else:
                ok = bool(r.get("ok"))
                row = (fmt(r.get("from")), fmt(r.get("to")), str(r.get("n", 1)),
                       "✓" if ok else "✗", r.get("ip", "") if ok else "",
                       r.get("country", "") if ok else r.get("error", ""))
            self.rows.append(row)
            self.tree.insert("", tk.END, values=row)
        if not self.rows:
            self.tree.insert("", tk.END, values=("", "", "", "", "", t("ip_history_empty")))
        tk.Button(self, text=t("btn_close_dialog"), font=("Segoe UI", 9), bg=C["overlay"], fg=C["text"],
                  relief=tk.FLAT, padx=12, pady=3, command=self.destroy).pack(anchor="e", padx=12, pady=(0, 10))
        self.bind("<Escape>", lambda e: self.destroy())
        if show:
            _center_over(self, app)
            try:
                self.grab_set()
            except tk.TclError:
                pass
        else:
            self.withdraw()


# ── Proxy Groups Manager Dialog ───────────────────────────────
class GroupsManagerDialog(tk.Toplevel):
    """Modal list of proxy groups (10 per page): create, rename with ✎, delete with ✕.

    The window has no fixed size: it takes exactly the room its rows need, and the
    page switcher is shown only when there are at least two pages.
    """

    def __init__(self, app: "VlessApp"):
        super().__init__(app)
        self.app = app
        self.page = 0
        bg = C["bg"]
        self.title(t("dlg_groups_title"))
        self.configure(bg=bg)
        self.resizable(False, False)
        self.transient(app)

        header = tk.Frame(self, bg=bg)
        header.pack(fill=tk.X, padx=16, pady=(14, 8))
        tk.Label(
            header, text=f"📁 {t('dlg_groups_title')}", font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg,
        ).pack(side=tk.LEFT)
        tk.Button(
            header, text=t("btn_new_group"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["green"], activebackground=MAC["dark_btn_hi"], activeforeground=C["green"], highlightthickness=1, highlightbackground=C["green"], highlightcolor=C["green"],
            relief=tk.FLAT, padx=10, pady=3, cursor="hand2", command=self._create,
        ).pack(side=tk.RIGHT, padx=(24, 0))

        self.rows_frame = tk.Frame(self, bg=bg)
        self.rows_frame.pack(fill=tk.X, padx=16)

        self.pager = tk.Frame(self, bg=bg)
        self.prev_btn = tk.Button(
            self.pager, text="◀", font=("Segoe UI", 9, "bold"), bg=C["overlay"], fg=C["text"],
            activebackground=C["hover"], relief=tk.FLAT, padx=10, pady=1, cursor="hand2",
            command=lambda: self._go(-1),
        )
        self.prev_btn.pack(side=tk.LEFT)
        self.page_lbl = tk.Label(self.pager, text="", font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg)
        self.page_lbl.pack(side=tk.LEFT, padx=10)
        self.next_btn = tk.Button(
            self.pager, text="▶", font=("Segoe UI", 9, "bold"), bg=C["overlay"], fg=C["text"],
            activebackground=C["hover"], relief=tk.FLAT, padx=10, pady=1, cursor="hand2",
            command=lambda: self._go(1),
        )
        self.next_btn.pack(side=tk.LEFT)

        self.footer = tk.Frame(self, bg=bg)
        self.footer.pack(fill=tk.X, padx=16, pady=(10, 14))
        tk.Button(
            self.footer, text=t("btn_close_dialog"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
            relief=tk.FLAT, padx=12, pady=3, cursor="hand2", command=self.destroy,
        ).pack(side=tk.RIGHT)

        self.bind("<Escape>", lambda e: self.destroy())
        self.render()
        _center_over(self, app)
        self._regrab()

    def _regrab(self):
        """Nested dialogs take the grab away; take it back so this window stays modal."""
        try:
            if self.winfo_exists():
                self.grab_set()
                self.focus_force()
        except Exception:
            pass

    def render(self):
        bg = C["bg"]
        for w in self.rows_frame.winfo_children():
            w.destroy()

        groups = proxy_groups.load_groups()
        counts = proxy_groups.member_counts(inst.cfg for inst in self.app.instances)

        rows, self.page = proxy_groups.page_slice(groups, self.page)
        if not groups:
            tk.Label(
                self.rows_frame, text=t("groups_empty"), font=("Segoe UI", 9, "italic"),
                fg=C["muted"], bg=bg, pady=10,
            ).pack(anchor="w")

        for g in rows:
            row = tk.Frame(self.rows_frame, bg=C["card"])
            row.pack(fill=tk.X, pady=2)
            tk.Label(
                row, text=f"📁 {g['name']}", font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"],
                width=28, anchor="w",
            ).pack(side=tk.LEFT, padx=(10, 6), pady=6)
            tk.Label(
                row, text=t("group_proxy_count", count=counts.get(g["id"], 0)), font=("Segoe UI", 9),
                fg=C["subtext"], bg=C["card"], width=11, anchor="w",
            ).pack(side=tk.LEFT, padx=(0, 6))
            tk.Button(
                row, text="✕", font=("Segoe UI", 10, "bold"), bg=C["card"], fg=C["red"],
                activebackground=C["hover"], activeforeground=C["red"], relief=tk.FLAT, bd=0,
                padx=8, cursor="hand2", command=lambda grp=g: self._delete(grp),
            ).pack(side=tk.RIGHT, padx=(0, 6))
            tk.Button(
                row, text="✎", font=("Segoe UI", 9), bg=C["card"], fg=C["subtext"],
                activebackground=C["hover"], activeforeground=C["text"], relief=tk.FLAT, bd=0,
                padx=6, cursor="hand2", command=lambda grp=g: self._rename(grp),
            ).pack(side=tk.RIGHT)

        pages = proxy_groups.page_count(len(groups))
        if pages >= 2:
            self.page_lbl.config(text=t("groups_page_info", page=self.page + 1, pages=pages))
            self.prev_btn.config(state=tk.NORMAL if self.page > 0 else tk.DISABLED)
            self.next_btn.config(state=tk.NORMAL if self.page < pages - 1 else tk.DISABLED)
            if not self.pager.winfo_manager():
                self.pager.pack(padx=16, pady=(8, 0), before=self.footer)
        else:
            self.pager.pack_forget()

        # Drop any previous size so the window shrinks or grows to its content
        self.geometry("")

    def _go(self, delta: int):
        self.page += delta
        self.render()

    def _create(self):
        group = self.app.prompt_new_group(self)
        if group is not None:
            self.page = proxy_groups.page_count(len(proxy_groups.load_groups())) - 1
            self.app.on_groups_changed()
            self.render()
        self._regrab()

    def _rename(self, group: dict):
        if self.app.prompt_rename_group(group, self):
            self.app.on_groups_changed()
            self.render()
        self._regrab()

    def _delete(self, group: dict):
        if self.app.delete_group_flow(group, self):
            self.render()
        self._regrab()


# ── Group Tab Picker Dialog ───────────────────────────────────
class GroupTabPickerDialog(tk.Toplevel):
    """Modal checklist of groups (10 per page); every checked group opens as an Overview tab.

    Groups that already have a tab are shown checked and disabled. Like the groups
    manager, the window takes only the room its rows need and shows the page switcher
    only from two pages on.
    """

    def __init__(self, app: "VlessApp"):
        super().__init__(app)
        self.app = app
        self.page = 0
        self.chosen: list[str] = []
        self._vars: dict[str, tk.BooleanVar] = {}
        bg = C["bg"]
        self.title(t("dlg_pick_groups_title"))
        self.configure(bg=bg)
        self.resizable(False, True)
        self.transient(app)

        header = tk.Frame(self, bg=bg)
        header.pack(fill=tk.X, padx=16, pady=(14, 2))
        tk.Label(
            header, text=f"📁 {t('dlg_pick_groups_title')}", font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg,
        ).pack(side=tk.LEFT)
        tk.Button(
            header, text=t("btn_new_group"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["green"], activebackground=MAC["dark_btn_hi"], activeforeground=C["green"], highlightthickness=1, highlightbackground=C["green"], highlightcolor=C["green"],
            relief=tk.FLAT, padx=10, pady=3, cursor="hand2", command=self._create,
        ).pack(side=tk.RIGHT, padx=(24, 0))
        tk.Label(self, text=t("pick_groups_hint"), font=("Segoe UI", 8), fg=C["subtext"], bg=bg).pack(anchor="w", padx=16, pady=(0, 8))

        # footer first (side=BOTTOM) so the buttons stay visible whatever the list height
        self.footer = tk.Frame(self, bg=bg)
        self.footer.pack(side=tk.BOTTOM, fill=tk.X, padx=16, pady=(10, 14))

        self.pager = tk.Frame(self, bg=bg)
        nav = dict(font=("Segoe UI", 9, "bold"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                   relief=tk.FLAT, padx=10, pady=1, cursor="hand2")
        self.prev_btn = tk.Button(self.pager, text="◀", command=lambda: self._go(-1), **nav)
        self.prev_btn.pack(side=tk.LEFT)
        self.page_lbl = tk.Label(self.pager, text="", font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg)
        self.page_lbl.pack(side=tk.LEFT, padx=10)
        self.next_btn = tk.Button(self.pager, text="▶", command=lambda: self._go(1), **nav)
        self.next_btn.pack(side=tk.LEFT)

        # the rows scroll inside a canvas: the window never grows past the screen (10.11.2026)
        box = tk.Frame(self, bg=bg)
        box.pack(fill=tk.BOTH, expand=True, padx=(16, 4))
        self._canvas = tk.Canvas(box, bg=bg, highlightthickness=0, bd=0)
        self._sb = ttk.Scrollbar(box, orient="vertical", command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._sb.set)
        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.rows_frame = tk.Frame(self._canvas, bg=bg)
        self._rows_win = self._canvas.create_window((0, 0), window=self.rows_frame, anchor="nw")
        self.rows_frame.bind("<Configure>", lambda e: self._canvas.configure(scrollregion=self._canvas.bbox("all")))
        self._canvas.bind("<Configure>", lambda e: self._canvas.itemconfigure(self._rows_win, width=e.width))
        self.bind("<MouseWheel>", self._on_wheel)

        self.open_btn = tk.Button(
            self.footer, text=t("btn_open_group_tabs"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"], disabledforeground=C["muted"],
            relief=tk.FLAT, padx=12, pady=3, cursor="hand2", command=self._confirm,
        )
        self.open_btn.pack(side=tk.RIGHT)
        tk.Button(
            self.footer, text=t("btn_cancel"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
            relief=tk.FLAT, padx=12, pady=3, cursor="hand2", command=self.destroy,
        ).pack(side=tk.RIGHT, padx=(0, 6))

        self.bind("<Escape>", lambda e: self.destroy())
        self.render()
        _center_over(self, app)
        self._regrab()

    def _regrab(self):
        try:
            if self.winfo_exists():
                self.grab_set()
                self.focus_force()
        except Exception:
            pass

    def render(self):
        bg = C["bg"]
        for w in self.rows_frame.winfo_children():
            w.destroy()
        groups = proxy_groups.load_groups()
        open_tabs = set(proxy_groups.get_group_tabs())
        counts = proxy_groups.member_counts(inst.cfg for inst in self.app.instances)

        # System categories first, always there (even with no groups yet), set apart from
        # the user's groups by a line and some space
        tk.Label(
            self.rows_frame, text=t("pick_system_categories").upper(), font=("Segoe UI", 7, "bold"),
            fg=C["subtext"], bg=bg,
        ).pack(anchor="w", pady=(0, 2))
        for cat in proxy_groups.SYSTEM_CATEGORIES:
            if cat is proxy_groups.TYPE_CATEGORIES[0]:
                # the proxy types (08.11.2026): every proxy is in the category of its link type
                tk.Label(
                    self.rows_frame, text=t("pick_type_categories").upper(), font=("Segoe UI", 7, "bold"),
                    fg=C["subtext"], bg=bg,
                ).pack(anchor="w", pady=(8, 2))
            if cat["id"] == proxy_groups.PROFILE_CATEGORY_ID:
                count = self.app._mod_section_count(cat["id"])         # the mods' cards of that section
            else:
                count = sum(1 for inst in self.app.instances if proxy_groups.in_system_category(cat["id"], inst))
            self._add_row(cat["id"], f"{cat['icon']} {cat['name']}", count, cat["id"] in open_tabs)
        tk.Frame(self.rows_frame, bg=C["overlay"], height=1).pack(fill=tk.X, pady=(10, 8))
        tk.Label(
            self.rows_frame, text=t("pick_user_groups").upper(), font=("Segoe UI", 7, "bold"),
            fg=C["subtext"], bg=bg,
        ).pack(anchor="w", pady=(0, 2))

        rows, self.page = proxy_groups.page_slice(groups, self.page)
        if not groups:
            tk.Label(
                self.rows_frame, text=t("groups_empty"), font=("Segoe UI", 9, "italic"),
                fg=C["muted"], bg=bg, pady=10,
            ).pack(anchor="w")

        for g in rows:
            self._add_row(g["id"], f"📁 {g['name']}", counts.get(g["id"], 0), g["id"] in open_tabs)

        pages = proxy_groups.page_count(len(groups))
        if pages >= 2:
            self.page_lbl.config(text=t("groups_page_info", page=self.page + 1, pages=pages))
            self.prev_btn.config(state=tk.NORMAL if self.page > 0 else tk.DISABLED)
            self.next_btn.config(state=tk.NORMAL if self.page < pages - 1 else tk.DISABLED)
            if not self.pager.winfo_manager():
                self.pager.pack(side=tk.BOTTOM, padx=16, pady=(8, 0), after=self.footer)
        else:
            self.pager.pack_forget()
        self._sync_open_btn()
        self._fit_list()

    def _fit_list(self):
        """Size the list to its rows, but no taller than the screen allows; the scrollbar shows only when needed."""
        self.update_idletasks()
        want_w = self.rows_frame.winfo_reqwidth()
        want_h = self.rows_frame.winfo_reqheight()
        chrome = self.winfo_reqheight() - self._canvas.winfo_reqheight()   # header + hint + pager + footer
        max_h = max(160, int(self.winfo_screenheight() * 0.85) - chrome - 60)
        h = min(want_h, max_h)
        self._canvas.configure(width=want_w, height=h)
        if want_h > h:
            if not self._sb.winfo_manager():
                self._sb.pack(side=tk.RIGHT, fill=tk.Y, before=self._canvas)
        else:
            self._sb.pack_forget()
        self._canvas.yview_moveto(0)
        self.geometry("")

    def _on_wheel(self, event):
        first, last = self._canvas.yview()
        if first > 0.0 or last < 1.0:
            self._canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")
        return "break"

    def _add_row(self, gid: str, title: str, count: int, is_open: bool):
        """One checkbox row; a group (or category) that already has a tab is checked and disabled."""
        var = self._vars.setdefault(gid, tk.BooleanVar(value=False))
        if is_open:
            var.set(True)
        row = tk.Frame(self.rows_frame, bg=C["card"])
        row.pack(fill=tk.X, pady=2)
        label = title + (f"   {t('group_tab_already_open')}" if is_open else "")
        tk.Checkbutton(
            row, text=f" {label}", variable=var, font=("Segoe UI", 10, "bold"),
            fg=C["muted"] if is_open else C["text"], bg=C["card"], selectcolor=C["surface"],
            activebackground=C["card"], activeforeground=C["blue"], disabledforeground=C["muted"],
            anchor="w", width=40, state=tk.DISABLED if is_open else tk.NORMAL,
            command=lambda g=gid: self._toggle(g),
        ).pack(side=tk.LEFT, padx=(8, 6), pady=2)
        tk.Label(
            row, text=t("group_proxy_count", count=count), font=("Segoe UI", 9),
            fg=C["subtext"], bg=C["card"], width=11, anchor="w",
        ).pack(side=tk.LEFT, padx=(0, 10))
        if gid == proxy_groups.APPS_CATEGORY_ID:
            # right click: the applications of the mod "Приложения" (the menu belongs to this dialog: its grab)
            for w in (row, *row.winfo_children()):
                w.bind("<Button-3>", lambda e: self.app._apps_open_category_menu(e.x_root, e.y_root, parent=self),
                       add="+")

    def _toggle(self, gid: str):
        if self._vars[gid].get():
            if gid not in self.chosen:
                self.chosen.append(gid)
        elif gid in self.chosen:
            self.chosen.remove(gid)
        self._sync_open_btn()

    def _sync_open_btn(self):
        self.open_btn.config(state=tk.NORMAL if self.chosen else tk.DISABLED)

    def _go(self, delta: int):
        self.page += delta
        self.render()

    def _create(self):
        group = self.app.prompt_new_group(self, suggested=self.app.suggest_group_name())
        if group is not None:
            self.app.on_groups_changed()
            self._vars[group["id"]] = tk.BooleanVar(value=True)
            self.chosen.append(group["id"])
            self.page = proxy_groups.page_count(len(proxy_groups.load_groups())) - 1
            self.render()
        self._regrab()

    def _confirm(self):
        chosen = list(self.chosen)
        self.destroy()
        self.app.open_group_tabs(chosen)


# ── Add Subscription Wizard ───────────────────────────────────
class SubscriptionDialog(tk.Toplevel):
    """Modal wizard: subscription type → URL → target group → async import → summary."""

    def __init__(self, app: "VlessApp"):
        super().__init__(app)
        self.app = app
        bg = C["bg"]
        self.title(t("dlg_sub_title"))
        self.configure(bg=bg)
        self.resizable(False, False)
        self.transient(app)

        self.type_var = tk.StringVar(value=subscriptions.TYPE_VLESS)
        self.url_var = tk.StringVar()
        self.group_mode_var = tk.StringVar()
        self.new_group_var = tk.StringVar()
        self.start_after_var = tk.BooleanVar(value=False)
        self._busy = False

        head = tk.Frame(self, bg=bg)
        head.pack(fill=tk.X, padx=18, pady=(14, 4))
        tk.Label(head, text=f"🔗 {t('dlg_sub_title')}", font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(side=tk.LEFT)
        self.step_lbl = tk.Label(head, text="", font=("Segoe UI", 9), fg=C["subtext"], bg=bg)
        self.step_lbl.pack(side=tk.RIGHT)

        self.body = tk.Frame(self, bg=bg)
        self.body.pack(fill=tk.BOTH, padx=18, pady=(4, 6))

        self.status_lbl = tk.Label(self, text="", font=("Segoe UI", 9), fg=C["red"], bg=bg, wraplength=480, justify=tk.LEFT, anchor="w")
        self.status_lbl.pack(fill=tk.X, padx=18)

        footer = tk.Frame(self, bg=bg)
        footer.pack(fill=tk.X, padx=18, pady=(8, 14))
        btn = dict(font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=12, pady=3, cursor="hand2")
        self.next_btn = tk.Button(footer, bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"], **btn)
        self.next_btn.pack(side=tk.RIGHT)
        self.back_btn = tk.Button(footer, text=t("btn_sub_back"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"], **btn)
        self.back_btn.pack(side=tk.RIGHT, padx=(0, 6))
        self.cancel_btn = tk.Button(
            footer, text=t("btn_cancel"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
            command=self._close, **btn,
        )
        self.cancel_btn.pack(side=tk.LEFT)

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda e: self._close())
        self.show_type_step()
        _center_over(self, app)
        self.grab_set()
        self.focus_force()

    # Steps
    def _clear(self, step: int):
        for w in self.body.winfo_children():
            w.destroy()
        self.status_lbl.config(text="", fg=C["red"])
        self.step_lbl.config(text=t("sub_step", step=step, steps=3) if step else "")

    def _fit(self):
        self.geometry("")

    def show_type_step(self):
        self._clear(1)
        bg = C["bg"]
        tk.Label(self.body, text=t("lbl_sub_type"), font=("Segoe UI", 10, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 6))
        tk.Radiobutton(
            self.body, text=f" {t('sub_type_vless')}", variable=self.type_var, value=subscriptions.TYPE_VLESS,
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=bg, selectcolor=C["card"],
            activebackground=bg, activeforeground=C["blue"],
        ).pack(anchor="w")
        tk.Label(
            self.body, text=t("sub_type_vless_desc"), font=("Segoe UI", 8), fg=C["subtext"], bg=bg,
            wraplength=460, justify=tk.LEFT,
        ).pack(anchor="w", padx=(26, 0), pady=(0, 4))
        self.back_btn.pack_forget()
        self.next_btn.config(text=t("btn_sub_next"), command=self.show_url_step, state=tk.NORMAL)
        self._fit()

    def show_url_step(self):
        self._clear(2)
        bg = C["bg"]
        tk.Label(self.body, text=t("lbl_sub_url"), font=("Segoe UI", 10, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 6))
        entry = tk.Entry(
            self.body, textvariable=self.url_var, font=("Consolas", 10), width=56,
            bg=C["card"], fg=C["text"], insertbackground=C["text"], relief=tk.FLAT,
        )
        entry.pack(fill=tk.X, ipady=4)
        attach_clipboard_and_context_menu(entry)
        entry.bind("<Return>", lambda e: self._url_next())
        entry.focus_set()
        tk.Label(self.body, text=t("sub_url_hint"), font=("Segoe UI", 8), fg=C["subtext"], bg=bg).pack(anchor="w", pady=(4, 0))
        # side=RIGHT: packing after "Next" keeps "Back" to its left
        self.back_btn.pack(side=tk.RIGHT, padx=(0, 6), after=self.next_btn)
        self.back_btn.config(command=self.show_type_step)
        self.next_btn.config(text=t("btn_sub_next"), command=self._url_next, state=tk.NORMAL)
        self._fit()

    def _url_next(self):
        try:
            self.url_var.set(subscriptions.validate_subscription_url(self.url_var.get()))
        except subscriptions.SubscriptionError:
            self.status_lbl.config(text=t("err_sub_bad_url"))
            return
        self.show_group_step()

    def show_group_step(self):
        self._clear(3)
        bg = C["bg"]
        groups = proxy_groups.load_groups()
        self._groups = groups
        if not self.group_mode_var.get():
            self.group_mode_var.set("existing" if groups else "new")
        if not groups and self.group_mode_var.get() == "existing":
            self.group_mode_var.set("new")
        if not self.new_group_var.get():
            self.new_group_var.set(self.app.suggest_group_name())

        tk.Label(self.body, text=t("lbl_sub_group"), font=("Segoe UI", 10, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 6))
        radio = dict(variable=self.group_mode_var, font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg,
                     selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"], command=self._sync_group_inputs)

        row1 = tk.Frame(self.body, bg=bg)
        row1.pack(fill=tk.X, pady=2)
        tk.Radiobutton(row1, text=f" {t('sub_group_existing')}", value="existing",
                       state=tk.NORMAL if groups else tk.DISABLED, **radio).pack(side=tk.LEFT)
        self.group_combo = ttk.Combobox(row1, state="readonly", width=30, font=("Segoe UI", 9),
                                        values=[g["name"] for g in groups])
        if groups:
            self.group_combo.current(0)
        self.group_combo.pack(side=tk.RIGHT)

        row2 = tk.Frame(self.body, bg=bg)
        row2.pack(fill=tk.X, pady=2)
        tk.Radiobutton(row2, text=f" {t('sub_group_new')}", value="new", **radio).pack(side=tk.LEFT)
        self.new_group_entry = tk.Entry(
            row2, textvariable=self.new_group_var, font=("Segoe UI", 9), width=32,
            bg=C["card"], fg=C["text"], insertbackground=C["text"], relief=tk.FLAT,
        )
        self.new_group_entry.pack(side=tk.RIGHT, ipady=2)

        tk.Checkbutton(
            self.body, text=f" {t('sub_start_after')}", variable=self.start_after_var,
            font=("Segoe UI", 9), fg=C["text"], bg=bg, selectcolor=C["card"],
            activebackground=bg, activeforeground=C["blue"],
        ).pack(anchor="w", pady=(10, 0))
        tk.Label(
            self.body, text=t("sub_ports_hint", port=subscriptions.get_start_port()),
            font=("Segoe UI", 8), fg=C["subtext"], bg=bg,
        ).pack(anchor="w", pady=(4, 0))

        self._sync_group_inputs()
        self.back_btn.config(command=self.show_url_step)
        self.next_btn.config(text=t("btn_sub_add"), command=self.start_import, state=tk.NORMAL)
        self._fit()

    def _sync_group_inputs(self):
        existing = self.group_mode_var.get() == "existing"
        self.group_combo.config(state="readonly" if existing else tk.DISABLED)
        self.new_group_entry.config(state=tk.DISABLED if existing else tk.NORMAL)

    # Import
    def _target_group(self) -> tuple[Optional[str], Optional[str]]:
        """(existing group id, new group name); validates the new name up front."""
        if self.group_mode_var.get() == "existing":
            idx = self.group_combo.current()
            if 0 <= idx < len(self._groups):
                return self._groups[idx]["id"], None
            raise proxy_groups.GroupNameError("empty")
        name = self.new_group_var.get()
        proxy_groups.validate_new_name(name)
        return None, name

    def start_import(self):
        if self._busy:
            return
        try:
            group_id, new_name = self._target_group()
        except proxy_groups.GroupNameError as err:
            key = "err_group_name_taken" if err.code == "taken" else "err_group_name_empty"
            self.status_lbl.config(text=t(key, name=err.name), fg=C["red"])
            return

        self._busy = True
        for b in (self.next_btn, self.back_btn):
            b.config(state=tk.DISABLED)
        self.status_lbl.config(text=f"⏳ {t('sub_loading')}", fg=C["yellow"])

        url = self.url_var.get()
        existing_urls = [str(inst.cfg.get("url", "")) for inst in self.app.instances]
        fallback = self.app._subscription_fallback_proxies()
        start_after = bool(self.start_after_var.get())

        def worker():
            try:
                body, route = subscriptions.fetch_subscription(url, fallback, log=self.app._log)
                parsed = subscriptions.extract_vless_links(subscriptions.decode_subscription(body), existing_urls)
                outcome = ("ok", parsed, route)
            except subscriptions.SubscriptionError as err:
                outcome = ("error", err, None)
            except Exception as err:  # never leave the dialog stuck in "loading"
                outcome = ("error", subscriptions.SubscriptionError("network", str(err)), None)
            self.app.after(0, lambda: self._finish_import(outcome, url, group_id, new_name, start_after))

        threading.Thread(target=worker, daemon=True, name="subscription-import").start()

    def _finish_import(self, outcome, url, group_id, new_name, start_after):
        if not self.winfo_exists():
            return
        self._busy = False
        kind, payload, route = outcome
        if kind == "error":
            self._show_error(payload)
            return
        parsed: subscriptions.ParsedSubscription = payload
        if not parsed.links:
            self._show_error(subscriptions.SubscriptionError("no_new_links"), parsed)
            return
        try:
            result = self.app.add_subscription_proxies(url, parsed.links, group_id, new_name, start_after)
        except subscriptions.SubscriptionError as err:
            self._show_error(err)
            return
        except proxy_groups.GroupNameError as err:
            self._show_error(subscriptions.SubscriptionError("group", t(
                "err_group_name_taken" if err.code == "taken" else "err_group_name_empty", name=err.name)))
            return
        self.show_result(result, parsed, route)

    def _show_error(self, err: "subscriptions.SubscriptionError", parsed=None):
        messages = {
            "bad_url": t("err_sub_bad_url"),
            "network": t("err_sub_network"),
            "http_status": t("err_sub_http", code=err.detail),
            "bad_format": t("err_sub_format"),
            "too_large": t("err_sub_format"),
            "no_ports": t("err_sub_no_ports", count=err.detail),
            "group": err.detail,
        }
        if err.code == "no_new_links" and parsed is not None:
            text = t("err_sub_no_links", dup=parsed.duplicates, other=parsed.unsupported, bad=parsed.invalid)
        else:
            text = messages.get(err.code, str(err))
        self.status_lbl.config(text=f"⚠️ {text}", fg=C["red"])
        for b in (self.next_btn, self.back_btn):
            b.config(state=tk.NORMAL)
        self._fit()

    def show_result(self, result: dict, parsed: "subscriptions.ParsedSubscription", route: str):
        self._clear(0)
        bg = C["bg"]
        ports = result["ports"]
        tk.Label(
            self.body, text=f"✅ {t('sub_result_added', count=len(ports), first=ports[0], last=ports[-1], group=result['group_name'])}",
            font=("Segoe UI", 10, "bold"), fg=C["green"], bg=bg, wraplength=480, justify=tk.LEFT,
        ).pack(anchor="w", pady=(0, 6))
        tk.Label(
            self.body, text=t("sub_result_skipped", dup=parsed.duplicates, other=parsed.unsupported, bad=parsed.invalid),
            font=("Segoe UI", 9), fg=C["subtext"], bg=bg, wraplength=480, justify=tk.LEFT,
        ).pack(anchor="w")
        tk.Label(
            self.body, text=t("sub_result_route", route=t("sub_route_direct") if route == "direct" else route),
            font=("Segoe UI", 8), fg=C["muted"], bg=bg,
        ).pack(anchor="w", pady=(4, 0))
        self.back_btn.pack_forget()
        self.cancel_btn.pack_forget()
        self.next_btn.config(text=t("btn_close_dialog"), command=self._close, state=tk.NORMAL)
        self._fit()

    def _close(self):
        if self._busy:
            return  # the import is still running; its result would have nowhere to go
        self.destroy()


# ── Custom Styled Orange Checkbox ──────────────────────────────
class OrangeCheckbox(tk.Canvas):
    """Custom high-contrast checkbox widget with a bright orange checkmark."""

    def __init__(
        self,
        parent,
        variable: tk.BooleanVar,
        command=None,
        bg: str = "#252538",
        orange_color: str = "#ff7700",
        size: int = 18,
    ):
        super().__init__(
            parent,
            width=size,
            height=size,
            bg=bg,
            highlightthickness=0,
            cursor="hand2",
        )
        self.variable = variable
        self.command = command
        self.orange_color = orange_color
        self.bg_color = bg
        self.size = size
        self.bind("<Button-1>", self._toggle)
        self.bind("<KeyPress-space>", self._toggle)
        self.bind("<Return>", self._toggle)
        self._trace_id = None
        if hasattr(self.variable, "trace_add"):
            try:
                self._trace_id = self.variable.trace_add("write", lambda *_: self.redraw())
            except Exception:
                pass
        self.redraw()

    def _toggle(self, event=None):
        try:
            val = bool(self.variable.get())
        except Exception:
            val = False
        self.variable.set(not val)
        if self.command:
            self.command()

    def redraw(self):
        if not self.winfo_exists():
            return
        self.delete("all")
        try:
            checked = bool(self.variable.get())
        except Exception:
            checked = False
        s = self.size
        # Outer box
        box_outline = self.orange_color if checked else "#55556a"
        inner_bg = "#181825"
        self.create_rectangle(1, 1, s - 2, s - 2, outline=box_outline, fill=inner_bg, width=1.5)
        if checked:
            # Bright orange checkmark
            self.create_line(
                int(s * 0.22), int(s * 0.50),
                int(s * 0.40), int(s * 0.72),
                int(s * 0.74), int(s * 0.28),
                fill=self.orange_color,
                width=2.5,
                capstyle=tk.ROUND,
                joinstyle=tk.ROUND,
            )

    def destroy(self):
        try:
            if hasattr(self, "_trace_id") and self._trace_id and hasattr(self.variable, "trace_remove"):
                self.variable.trace_remove("write", self._trace_id)
        except Exception:
            pass
        super().destroy()


# ── RestartServices Floating HUD / Log Window ─────────────────
class RestartHUDWindow(tk.Toplevel):
    """Semi-transparent floating log monitor for RestartServices in bottom-right corner.
    Auto-closes after 20s unless pinned via the pin button (📌). Can also be closed by (✕).
    """
    AUTO_CLOSE_SEC: int = 20

    def __init__(self, parent):
        super().__init__(parent)
        self.app = parent
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.92)
        self.overrideredirect(True)
        self.configure(bg=C["border"])

        self.is_pinned: bool = False
        self.in_progress: bool = True
        self.countdown_sec: int = self.AUTO_CLOSE_SEC
        self._timer_id: Optional[str] = None
        self._drag_start_x: int = 0
        self._drag_start_y: int = 0

        # Geometry & position in bottom-right corner of primary screen
        target_w = 420
        target_h = 220
        try:
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            x = max(10, sw - target_w - 20)
            y = max(10, sh - target_h - 60)
        except Exception:
            x, y = 800, 500
        self.geometry(f"{target_w}x{target_h}+{x}+{y}")

        # Container with 1px accent border
        border_frame = tk.Frame(self, bg=C["blue"], padx=1, pady=1)
        border_frame.pack(fill=tk.BOTH, expand=True)

        main_box = tk.Frame(border_frame, bg=C["card"])
        main_box.pack(fill=tk.BOTH, expand=True)

        # 1. Header (Draggable)
        self.header = tk.Frame(main_box, bg=C["surface"], height=32, padx=8, pady=4)
        self.header.pack(fill=tk.X)
        self.header.bind("<Button-1>", self._start_drag)
        self.header.bind("<B1-Motion>", self._do_drag)

        # Title
        self.title_lbl = tk.Label(
            self.header,
            text=f"🔄  {t('restart_hud_title')}",
            font=("Segoe UI", 9, "bold"),
            fg=C["text"],
            bg=C["surface"],
        )
        self.title_lbl.pack(side=tk.LEFT)
        self.title_lbl.bind("<Button-1>", self._start_drag)
        self.title_lbl.bind("<B1-Motion>", self._do_drag)

        # Right buttons: Close (✕), Pin (📌), Status Badge
        self.close_btn = tk.Button(
            self.header,
            text="✕",
            font=("Segoe UI", 9, "bold"),
            fg=C["subtext"],
            bg=C["surface"],
            activeforeground=C["red"],
            activebackground=C["overlay"],
            relief=tk.FLAT,
            bd=0,
            padx=6,
            cursor="hand2",
            command=self.close,
        )
        self.close_btn.pack(side=tk.RIGHT, padx=(4, 0))

        self.pin_btn = tk.Button(
            self.header,
            text="📌",
            font=("Segoe UI", 9),
            fg=C["subtext"],
            bg=C["surface"],
            activeforeground=C["orange"],
            activebackground=C["overlay"],
            relief=tk.FLAT,
            bd=0,
            padx=4,
            cursor="hand2",
            command=self.toggle_pin,
        )
        self.pin_btn.pack(side=tk.RIGHT, padx=(4, 0))

        self.status_badge = tk.Label(
            self.header,
            text="🔄 ...",
            font=("Segoe UI", 8),
            fg=C["yellow"],
            bg=C["surface"],
        )
        self.status_badge.pack(side=tk.RIGHT, padx=(0, 4))

        # 2. Log Text Area
        log_frame = tk.Frame(main_box, bg=C["log_bg"], padx=4, pady=4)
        log_frame.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(
            log_frame,
            font=("Consolas", 8),
            bg=C["log_bg"],
            fg=C["log_fg"],
            relief=tk.FLAT,
            bd=0,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        self.log_scrollbar = tk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=self.log_scrollbar.set)
        self.log_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.log_text.tag_config("SUCCESS", foreground=C["green"])
        self.log_text.tag_config("INFO", foreground=C["blue"])
        self.log_text.tag_config("WARN", foreground=C["yellow"])
        self.log_text.tag_config("ERROR", foreground=C["red"])
        self.log_text.tag_config("TIME", foreground=C["muted"])

        # Start countdown ticker
        self._schedule_tick()

    def _start_drag(self, event):
        self._drag_start_x = event.x
        self._drag_start_y = event.y

    def _do_drag(self, event):
        x = self.winfo_x() + (event.x - self._drag_start_x)
        y = self.winfo_y() + (event.y - self._drag_start_y)
        self.geometry(f"+{x}+{y}")

    def toggle_pin(self):
        self.is_pinned = not self.is_pinned
        if self.is_pinned:
            self.pin_btn.config(fg=C["orange"], bg=C["overlay"])
            self.status_badge.config(text=f"📌 {t('restart_hud_pinned')}", fg=C["orange"])
        else:
            self.pin_btn.config(fg=C["subtext"], bg=C["surface"])
            self.countdown_sec = self.AUTO_CLOSE_SEC
            if not self.in_progress:
                self.status_badge.config(text=f"⏱ {self.AUTO_CLOSE_SEC}s", fg=C["muted"])

    def log(self, msg: str):
        if not self.winfo_exists():
            return
        ts = time.strftime("%H:%M:%S")

        tag = "INFO"
        if "✅" in msg or "✓" in msg or "Finished" in msg or "successfully" in msg:
            tag = "SUCCESS"
        elif "⚠️" in msg or "Warn" in msg:
            tag = "WARN"
        elif "❌" in msg or "Error" in msg or "failed" in msg:
            tag = "ERROR"

        def _append():
            try:
                if not self.winfo_exists():
                    return
                self.log_text.config(state=tk.NORMAL)
                self.log_text.insert(tk.END, f"[{ts}] ", "TIME")
                self.log_text.insert(tk.END, f"{msg}\n", tag)
                self.log_text.see(tk.END)
                self.log_text.config(state=tk.DISABLED)
            except Exception:
                pass

        if self.winfo_exists():
            self.after(0, _append)

    def set_finished(self, summary: str = ""):
        self.in_progress = False
        self.countdown_sec = self.AUTO_CLOSE_SEC
        try:
            if self.winfo_exists() and not self.is_pinned:
                self.status_badge.config(text=f"⏱ {self.AUTO_CLOSE_SEC}s", fg=C["muted"])
        except Exception:
            pass

    def _schedule_tick(self):
        if not self.winfo_exists():
            return
        if not self.is_pinned and not self.in_progress:
            self.countdown_sec -= 1
            if self.countdown_sec <= 0:
                self.close()
                return
            try:
                self.status_badge.config(text=f"⏱ {self.countdown_sec}s", fg=C["muted"])
            except Exception:
                pass
        self._timer_id = self.after(1000, self._schedule_tick)

    def close(self):
        if self._timer_id:
            try:
                self.after_cancel(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        if hasattr(self.app, "restart_hud_win") and self.app.restart_hud_win == self:
            self.app.restart_hud_win = None
        try:
            if self.winfo_exists():
                self.destroy()
        except Exception:
            pass


#: url -> server_key / server_dest: NODE_LIST and the System TUN tick (every 4 s) asked them per node, and each parses
#: the whole link (py-spy 19.11.2026: parse_proxy_url under server_key ~6% of the GUI process). Same link - same
#: answer (both are pure functions of the link).
_SERVER_KEY_CACHE: dict = {}
_SERVER_DEST_CACHE: dict = {}
_URL_CACHE_MAX = 4096


def _node_server_key(url) -> str:
    """NODE_LIST "server_key" (I3 by server, 10.11.2026): a hash of the server host:port, never the link."""
    url = str(url or "")
    got = _SERVER_KEY_CACHE.get(url)
    if got is not None:
        return got
    try:
        from vless2socks.chain_runtime import server_key
        out = server_key(url)
    except Exception:
        return ""
    if len(_SERVER_KEY_CACHE) >= _URL_CACHE_MAX:
        _SERVER_KEY_CACHE.clear()
    _SERVER_KEY_CACHE[url] = out
    return out


def _server_dest_cached(url) -> tuple:
    """chain_runtime.server_dest of the link, remembered per link (only an answer: a link without a server raises
    its ChainError every time, as server_dest does)."""
    url = str(url or "")
    got = _SERVER_DEST_CACHE.get(url)
    if got is None:
        from vless2socks import chain_runtime
        got = chain_runtime.server_dest(url)
        if len(_SERVER_DEST_CACHE) >= _URL_CACHE_MAX:
            _SERVER_DEST_CACHE.clear()
        _SERVER_DEST_CACHE[url] = got
    return got


_KEY_HASH_CACHE: dict = {}          # url -> key_hash: NODE_LIST asks every few seconds for every node


def _node_key_hash(url) -> str:
    """NODE_LIST "key_hash" (copies of AmneziaWG, 11.11.2026): the first 12 hex chars of sha256 of the private key
    of a WireGuard / AmneziaWG proxy; "" for any other proxy or a link that does not parse. Never the key itself."""
    url = str(url or "")
    if url in _KEY_HASH_CACHE:
        return _KEY_HASH_CACHE[url]
    out = ""
    try:
        import hashlib
        from vless2socks.url import parse_proxy_url
        key =str(getattr(parse_proxy_url(url, strict=False), "secret_key", "") or "").strip()
        if key:
            out = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    except Exception:
        out = ""
    if len(_KEY_HASH_CACHE) > 4096:
        _KEY_HASH_CACHE.clear()
    _KEY_HASH_CACHE[url] = out
    return out


# ── Main Application Window ───────────────────────────────────
class VlessApp(tk.Tk):

    def __init__(self):
        super().__init__()
        self.option_add("*Menu.selectColor", MENU_CHECK_COLOR)   # menus without their own selectcolor

        # Telegram port: the old default 1373 becomes 9910 (once; a custom port is kept)
        try:
            settings_manager.migrate_legacy_telegram_port()
        except Exception:
            pass

        # Worker threads never touch Tk directly: their after() calls land in this queue
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()
        self._drain_ui_queue()

        self.title(t("app_title"))
        self._init_window_geometry()
        self.configure(bg=C["bg"])

        # State
        self.instances: list[ProxyInstance] = []
        self.current_page: int = 0
        self._tray_icon: Optional[pystray.Icon] = None
        self._tray_thread: Optional[threading.Thread] = None
        self._hidden = False
        self._tg_ops_lock = threading.Lock()
        self._tg_self_check_busy = False
        self._tg_sync_busy = False
        self._tg_chain_health_busy = False

        # RestartServices State & Checkbox Preferences
        self._restart_menu_open = False
        self.restart_menu_win: Optional[tk.Toplevel] = None
        self.restart_hud_win: Optional[RestartHUDWindow] = None
        self.btn_restart_services: Optional[tk.Button] = None
        self.btn_restart_arrow: Optional[tk.Button] = None
        self.restart_wsl_var = tk.BooleanVar(value=bool(settings_manager.get_setting("restart_wsl", True)))
        self.restart_work_proxy_var = tk.BooleanVar(value=bool(settings_manager.get_setting("restart_work_proxy", True)))
        self.restart_system_proxy_var = tk.BooleanVar(value=bool(settings_manager.get_setting("restart_system_proxy", True)))
        self.restart_telegram_proxy_var = tk.BooleanVar(value=bool(settings_manager.get_setting("restart_telegram_proxy", True)))

        # Protocols & Window State Handlers
        self.protocol("WM_DELETE_WINDOW", self._hide_to_tray)
        self.bind("<Unmap>", self._on_main_unmap, add="+")
        self.bind("<Map>", self._on_main_map, add="+")
        self.bind("<Deactivate>", self._on_main_deactivate, add="+")

        # Proxy configs live in instances/ now: move the ones left in the root by older versions
        try:
            migrate_instance_configs(ROOT_DIR)
        except Exception:
            pass
        self._load_saved_data()

        # Watcher: which proxies start with the program and are kept up
        self.watcher_enabled = proxy_watcher.is_enabled()
        self.watcher_targets = proxy_watcher.get_targets([g["id"] for g in proxy_groups.load_groups()])
        self.watcher_reviver = proxy_watcher.Reviver()
        self._load_watcher_backoff()
        self._watcher_menu_open = False
        self.watcher_menu_win = None
        self._build_main_ui()
        self._update_telegram_dispatcher_pool()
        self._setup_tray()
        self._poll_loop()
        # Mods with an autostart setting open with the program (Пульт профилей: SPEC 20.5); "service" mods
        # start in the background (--background, tray only); IPC answers before the mod asks for its data
        self._start_mods()

        # Single-Instance IPC & Wake-from-sleep Auto-Recovery
        self._power_watcher = PowerBroadcastWatcher(on_resume=self._on_power_resume)
        self._power_watcher.start()
        self._ipc_server = SingleInstanceIpcServer(
            on_show=self._ipc_on_show,
            on_restart=self._ipc_on_restart,
            on_refresh=self._ipc_on_refresh,
            on_command=self._ipc_on_command,
            on_other=self._ipc_on_other,
        )
        self._ipc_server.start()

        # WSL watchdog: recovers a hung WSL, leaves a healthy or stopped one alone
        self.wsl_watchdog = WslWatchdog(
            enabled=bool(settings_manager.get_setting("wsl_watchdog_enabled", True)),
            auto_recover=bool(settings_manager.get_setting("wsl_watchdog_auto_recover", True)),
            recover_gui=bool(settings_manager.get_setting("wsl_watchdog_recover_gui", False)),
            on_log=self._log,
            on_alert=self._tray_notify,
            on_change=self._tray_refresh_menu,
        )
        self.wsl_watchdog.start()

        # Startup: the Watcher starts the proxies it watches (nothing when it is off)
        self.after(500, self.watcher_initial_start)

        # Updates: first check once the proxies are up, then every 15 minutes
        self.after(UPDATE_FIRST_CHECK_MS, self._update_check_tick)

        # Startup Options: keep the Windows Run entry in line with the saved flag
        try:
            autostart.sync_from_settings()
        except Exception:
            pass

        # Startup Options: Start minimized to tray. "webui_default" (SPEC main 15, 15.11.2026): the Tk window is not
        # shown either - the web view opens instead, unless the start goes to the tray
        from host_web import launch as _web_launch
        start_tray = bool(settings_manager.get_setting("start_minimized_tray", True))
        web_default = _web_launch.wants_web()
        if HAS_TRAY and (start_tray or web_default):
            self.after(100, self._hide_to_tray)
        if web_default and not start_tray:
            self.after(self.WEBUI_START_MS, lambda: _web_launch.open_main_webui(self))

    def sort_instances(self):
        """Sort instances ascending by numeric order (>= 0), then by global_id."""
        self.instances.sort(key=lambda inst: (inst.get_order(), inst.global_id))

    def _load_saved_data(self):
        raw_instances = load_instances()
        sids_added = service_names.ensure_proxy_sids(raw_instances)      # SPEC 21: every proxy has its service name
        self.instances = [ProxyInstance(self, cfg, idx) for idx, cfg in enumerate(raw_instances)]
        self.sort_instances()
        if not self.instances:
            base = load_base_config()
            self.instances = [ProxyInstance(self, base, 0)]
        if sids_added:
            self.save_all()
        self._migrate_bridge_ports()
        self._apps_migrate_legacy()
        self._onbridge_auto_migrate()

    def _onbridge_auto_migrate(self) -> dict:
        """15.8 A2: a node with the classic "on_bridge": true in instances.json (an old backup, a hand edit) moves to
        its service chain at the GUI start - the same move as "Перенести On-Bridge на цепочки…" (onbridge_migrate,
        backup first), without the window, logged. Nodes it cannot move (OpenVPN, no bridges, ...) stay as they are
        and are tried again at the next start. Returns the result of _onbridge_migrate ({} - nothing to move)."""
        if not any(i.is_on_bridge() and not i.is_bridge_node() and not i.has_onbridge_chain()
                   for i in self.instances):
            return {}
        try:
            plan = self._onbridge_plan()
            if not any(p.get("action") == "chain" for p in plan):
                for p in plan:
                    self._log(f"⛓ [On-Bridge] {p.get('name') or p.get('sid')}: {p.get('why')}")
                return {}
            res = self._onbridge_migrate()
        except Exception as err:                    # never stops the start; tried again next start
            self._log(f"⚠️ [On-Bridge] auto move to chains: {err}")
            return {"ok": False, "error": str(err)}
        if res.get("ok"):
            text = t("onbridge_auto_migrated", done=res.get("done", 0), skip=res.get("skip", 0),
                     err=res.get("errors", 0), backup=res.get("backup", ""))
            self._log(f"⛓ [On-Bridge] {text}")
        return res

    def _apps_migrate_legacy(self) -> int:
        """Once: the proxy tab's former "TUN для приложений" (cfg "appTun") moves to the mod "Приложения"
        (apps_model.migrate_legacy: an instance per proxy with programs). The key is dropped from instances.json,
        so a second start finds nothing. Returns the number of proxies that had the key."""
        cfgs = [inst.cfg for inst in self.instances]
        if not any(apps_model.LEGACY_CFG_KEY in cfg for cfg in cfgs):
            return 0
        try:
            data = apps_model.load()
            before = sum(len(i["apps"]) for i in data["instances"])
            touched = apps_model.migrate_legacy(data, cfgs)
            data = apps_model.save(data)
            moved = sum(len(i["apps"]) for i in data["instances"]) - before
            for cfg in touched:
                cfg.pop(apps_model.LEGACY_CFG_KEY, None)
            self.save_all()
        except Exception as err:            # keep "appTun": the move is retried next start
            self._log(f"⚠️ [Apps] could not move «TUN для приложений» to the mod: {err}")
            return 0
        self._log(t("apps_migrated_log", n=len(touched), apps=moved))
        return len(touched)

    def manual_refresh_ui(self) -> None:
        """⟳ in the header: redraw the Overview, mod cards and route locks; the live mods get REFRESH (they
        re-read their data - e.g. system_profiles.json written by an agent - and push)."""
        self._refresh_views()
        self._log("⟳ [UI] refreshed")

    def _build_main_ui(self):
        # 1. Top Header Bar (active and visible across all pages)
        self.top_bar = tk.Frame(self, bg=C["surface"], height=46)
        self.top_bar.pack(fill=tk.X)

        # WorkSpace shown (17): its name and ▾ where the app badge was; "+" next to it creates one
        title_badge = MacButton(
            self.top_bar, text=self._ws_badge_variants()[0], variant="primary",
            font=ui_font(self, 9, True), padx=10, pady=4, command=self.open_workspace_menu,
        )
        title_badge.pack(side=tk.LEFT, padx=(10, 2), pady=8)
        self.title_badge = title_badge
        self.workspace_btn = title_badge
        self.ws_add_btn = MacButton(self.top_bar, text="+", variant="ghost", font=ui_font(self, 10, True),
                                    padx=6, pady=2, command=self.open_workspace_create_dialog)
        self.ws_add_btn.pack(side=tk.LEFT, padx=(0, 8), pady=8)

        self.count_label = tk.Label(
            self.top_bar, text="", font=(ui_font(self).cget("family"), 9, "bold"), fg=C["text"], bg=C["surface"],
        )
        self.count_label.pack(side=tk.LEFT, padx=4)

        # Quick Add Button in header (far right)
        self.add_proxy_btn = MacButton(
            self.top_bar, text=t("btn_new_tab"), variant="success", command=self.add_new_instance,
        )
        self.add_proxy_btn.pack(side=tk.RIGHT, padx=(4, 10), pady=8)

        # Batch add of .conf: WireGuard, AirVPN, AmneziaWG (conf_batch_dialog.py)
        self.add_conf_btn = MacButton(
            self.top_bar, text=t("btn_conf_batch"), variant="success", command=self.open_conf_batch_dialog,
        )
        self.add_conf_btn.pack(side=tk.RIGHT, padx=(0, 2), pady=8)
        Tooltip(self.add_conf_btn, lambda: t("cb_tip"))

        # "🌐 Новый интерфейс": the main window web UI in its own process (host_web/launch.py)
        from host_web import launch as _web_launch
        self.webui_btn = MacButton(self.top_bar, text=_web_launch.text("btn"), variant="ghost",
                                   command=lambda: _web_launch.open_main_webui(self))
        self.webui_btn.pack(side=tk.RIGHT, padx=(0, 6), pady=8)
        Tooltip(self.webui_btn, lambda: _web_launch.text("tip"))

        # RestartServices split button (directly adjacent to Add Button)
        self.restart_container = tk.Frame(self.top_bar, bg=C["surface"])
        self.restart_container.pack(side=tk.RIGHT, padx=(0, 6), pady=8)

        # its width covers every label it shows, so it never shifts its neighbours
        self.btn_restart_services = MacButton(
            self.restart_container, text=f"🔄 {t('btn_restart_services')}", variant="primary",
            command=self.execute_restart_services,
            width_labels=(f"⏳ {t('msg_restart_in_progress')}", f"✅ {t('btn_restart_services')}"),
        )
        self.btn_restart_services.pack(side=tk.LEFT)

        self.btn_restart_arrow = MacButton(
            self.restart_container, text="▼", variant="secondary", padx=8,
            font=ui_font(self, 8, True), command=self.toggle_restart_services_menu,
        )
        self.btn_restart_arrow.pack(side=tk.LEFT, padx=(3, 0), fill=tk.Y)

        # Manual UI refresh (03.11.2026): compact grey button left of RestartServices - redraws and asks the
        # mods to re-read their data (pins made by an agent / the Пульт); restarts nothing
        # a drawn Material "refresh" icon (a ⟳ glyph came from a fallback font and sat off-centre); square,
        # as tall as the neighbouring buttons, the icon exactly in the middle
        icon_px = max(14, int(int(ui_font(self).metrics("linespace")) * 0.95))
        self._refresh_ui_icon = refresh_icon(self, icon_px, MAC["label"])
        self.btn_refresh_ui = MacButton(
            self.top_bar, text="", image=self._refresh_ui_icon, variant="secondary", padx=0,
            command=self.manual_refresh_ui,
        )
        self.btn_refresh_ui.pack(side=tk.RIGHT, padx=(0, 6), pady=8)
        Tooltip(self.btn_refresh_ui, lambda: t("refresh_ui_tip"))

        # "Update version": left of RestartServices, shown only while a newer release is out
        self.btn_update_version = MacButton(
            self.top_bar, text=f"⬆ {t('btn_update_version')}", variant="violet",
            command=self.start_update,
        )

        # 2. Main Navigation Notebook
        style = ttk.Style()
        style.theme_use("default")
        style.configure("TNotebook", background=C["bg"], borderwidth=0)
        family = ui_font(self).cget("family")
        style.configure(
            "TNotebook.Tab",
            background=C["surface"], foreground=MAC["label_2"],
            padding=[14, 7], font=(family, 9, "bold"), borderwidth=0, focuscolor=C["surface"],
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", C["bg"]), ("active", MAC["control"])],
            foreground=[("selected", MAC["label"]), ("active", MAC["label"])],
        )

        self.nav_notebook = ttk.Notebook(self)
        self.nav_notebook.pack(fill=tk.BOTH, expand=True)

        # Tab 1: Overview
        self.overview_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.overview_frame, text=t("nav_overview"))
        self._build_overview_tab()

        # Tab "Моды": its page is a second row of tabs that slides down when the tab is opened.
        # One tab per installed and enabled mod (mods/<id>/manifest.json, MODS_CONTRACT.md); a click opens
        # the mod's own window (a separate process). Mod "profiles" = the Пульт профилей (SPEC 20).
        self.mods_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.mods_frame, text=t("nav_mods"))
        self.mods_notebook = ttk.Notebook(self.mods_frame)
        self.mods_notebook.place(x=0, y=0, relwidth=1, relheight=1)
        self._create_mods_row()

        # Tabs 2-6 get their (empty) pages right away so the tab strip is complete, but their
        # contents are built one per event-loop turn after the window is already on screen.
        # Tab 2: Proxies (Paginated)
        self.proxies_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.proxies_frame, text=t("nav_proxies"))

        # Tab 3: Options (NEW)
        self.options_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.options_frame, text=t("nav_options"))

        # Tab 4: Backup & Security
        self.backup_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.backup_frame, text=t("nav_backup"))

        # Tab 5: WSL Isolation Guard
        self.wsl_iso_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.wsl_iso_frame, text=t("nav_wsl_isolation"))

        # Tab 6: Localization
        self.loc_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.loc_frame, text=t("nav_localization"))

        # Tab 7: Updates
        self.update_frame = tk.Frame(self.nav_notebook, bg=C["bg"])
        self.nav_notebook.add(self.update_frame, text=t("nav_update"))

        self._pending_tab_builders = [
            self._build_proxies_tab,
            self._build_options_tab,
            self._build_backup_tab,
            self._build_wsl_isolation_tab,
            self._build_localization_tab,
            self._build_update_tab,
        ]
        # Each tab is built the first time it is opened. Building them in the background
        # right after launch landed in the middle of the proxies' start wave and froze the
        # window for up to a second per tab.
        self._tab_builder_for = {
            str(self.proxies_frame): self._build_proxies_tab,
            str(self.options_frame): self._build_options_tab,
            str(self.backup_frame): self._build_backup_tab,
            str(self.wsl_iso_frame): self._build_wsl_isolation_tab,
            str(self.loc_frame): self._build_localization_tab,
            str(self.update_frame): self._build_update_tab,
        }
        # Opening a tab that is not built yet builds everything that is still pending
        self.nav_notebook.bind("<<NotebookTabChanged>>", self._on_nav_tab_changed, add="+")

        # Every tab (both rows) can be dragged to another place; the order is kept in settings.json
        self._nav_tab_keys = {
            "overview": self.overview_frame, "mods": self.mods_frame, "proxies": self.proxies_frame,
            "options": self.options_frame, "backup": self.backup_frame, "wsl": self.wsl_iso_frame,
            "localization": self.loc_frame, "update": self.update_frame,
        }
        self._restore_tab_order(self.nav_notebook, self._nav_tab_keys, NAV_TAB_ORDER_KEY)
        restore_keys = dict(self._mods_tab_keys)
        if self.profiles_frame is not None:
            restore_keys.setdefault("profile", self.profiles_frame)   # order saved before the mods (old key)
        self._restore_tab_order(self.mods_notebook, restore_keys, MODS_TAB_ORDER_KEY)
        self._nav_reorder = tab_drag.NotebookReorder(
            self.nav_notebook,
            on_reorder=lambda order: self._save_tab_order(order, self._nav_tab_keys, NAV_TAB_ORDER_KEY))
        self._mods_reorder = tab_drag.NotebookReorder(
            self.mods_notebook,
            on_reorder=lambda order: self._save_tab_order(order, self._mods_tab_keys, MODS_TAB_ORDER_KEY),
            on_click=self._on_mods_tab_click)

        self._update_header_stats()

    def _restore_tab_order(self, nb, keys: dict, setting: str) -> None:
        """Put the tabs in the order saved in settings.json; tabs it does not name stay after them."""
        saved = settings_manager.get_setting(setting) or []
        if not isinstance(saved, list):
            return
        pos = 0
        for key in saved:
            frame = keys.get(key)
            if frame is None:
                continue
            try:
                nb.insert(pos, frame)
                pos += 1
            except tk.TclError:
                pass

    def _save_tab_order(self, order: list, keys: dict, setting: str) -> None:
        by_path = {str(f): k for k, f in keys.items()}
        names = [by_path[str(p)] for p in order if str(p) in by_path]
        settings_manager.set_setting(setting, names)
        self._log("🗂 [GUI] tab order: " + ", ".join(names))
        self.after_idle(self._relayout)

    def _on_mods_tab_click(self, tab_id) -> None:
        """A click (not a drag) on a tab of the Моды row: open that mod."""
        for mod_id, frame in getattr(self, "_mod_frames", {}).items():
            if str(tab_id) == str(frame):
                self.open_mod(mod_id)
                return

    def _create_mods_row(self) -> None:
        """Find the mods and give every enabled one a tab in the Моды row (keys "mod:<id>" for the saved
        order); no mods -> one placeholder page. ``self.profiles_frame`` = the tab of mod "profiles" or None."""
        self._all_mods = list(mod_host.discover(log=self._log))      # enabled or not: caches, relays, backups
        self._mods = [m for m in self._all_mods if mod_host.is_enabled(m)]
        self._mod_relay = None
        self._node_tags_store()                          # pinned nodes stay protected from the first draw
        self._mod_cards_store()
        self._mod_frames = {}
        self._mods_tab_keys = {}
        self._mods_placeholder = None
        for m in self._mods:
            frame = tk.Frame(self.mods_notebook, bg=C["bg"])
            self.mods_notebook.add(frame, text=self._mod_tab_text(m))
            self._mod_frames[m.id] = frame
            self._mods_tab_keys[f"mod:{m.id}"] = frame
        if not self._mods:
            self._mods_placeholder = tk.Frame(self.mods_notebook, bg=C["bg"])
            self.mods_notebook.add(self._mods_placeholder, text=t("mods_none_tab"))
        self.profiles_frame = self._mod_frames.get("profiles")
        if self._mods:
            self._log("🎛 [Mods] " + ", ".join(f"{m.id} {m.version}" for m in self._mods))
        self._build_profiles_tab()

    @staticmethod
    def _mod_tab_text(m) -> str:
        return f"{m.icon} {m.title(get_current_language())}"

    def _mod(self, mod_id: str):
        """The manifest of an installed, enabled mod, or None."""
        return next((m for m in getattr(self, "_mods", None) or [] if m.id == mod_id), None)

    def _slide_down_mods(self) -> None:
        """Моды opened: its row of tabs slides down from under the main tab strip."""
        job = getattr(self, "_mods_slide_job", None)
        if job is not None:
            try:
                self.after_cancel(job)
            except tk.TclError:
                pass
        height = max(24, int(36 * self._ui_scale()))
        state = {"y": -height}

        def step():
            y = state["y"]
            self.mods_notebook.place_configure(y=y)
            if y >= 0:
                self._mods_slide_job = None
                return
            state["y"] = min(0, y + max(2, int(-y * 0.35)))
            self._mods_slide_job = self.after(15, step)

        step()

    def _build_next_deferred_tab(self):
        """Build one pending tab, then yield to the event loop before the next one."""
        pending = getattr(self, "_pending_tab_builders", None)
        if not pending:
            return
        quiet_since = getattr(self, "_start_queue_idle_at", None)
        if getattr(self, "_start_queue_busy", False) or (
                quiet_since is not None and (time.monotonic() - quiet_since) * 1000 < TAB_BUILD_QUIET_MS):
            # proxies are (still) starting: building tabs now only adds GUI-thread stalls
            self.after(500, self._build_next_deferred_tab)
            return
        builder = pending.pop(0)
        try:
            self._run_tab_builder(builder)
        except Exception as err:
            self._log(f"⚠️ [GUI] Tab build failed ({builder.__name__}): {err}")
        if pending:
            self.after(15, self._build_next_deferred_tab)

    def _on_nav_tab_changed(self, event=None):
        # The event also fires for the initial Overview selection, which needs nothing extra
        try:
            selected = self.nav_notebook.select()
        except Exception:
            return
        if selected == str(getattr(self, "mods_frame", "")):
            self._slide_down_mods()                      # second row; "Профиль" in it opens the console
            return
        if selected != str(self.overview_frame):
            self._ensure_tab_built(selected)

    def _build_profiles_tab(self) -> None:
        """(Re)build every page of the Моды row in the current language and retitle its tabs.
        The name is kept from the time the row had only "Профиль" (_apply_language and tests call it)."""
        lang = get_current_language()
        for m in getattr(self, "_mods", None) or []:
            frame = self._mod_frames.get(m.id)
            if frame is None:
                continue
            for widget in frame.winfo_children():
                widget.destroy()
            self._build_mod_page(frame, m, lang)
            try:
                self.mods_notebook.tab(frame, text=self._mod_tab_text(m))
            except tk.TclError:
                pass
        ph = getattr(self, "_mods_placeholder", None)
        if ph is not None:
            for widget in ph.winfo_children():
                widget.destroy()
            box = tk.Frame(ph, bg=C["bg"])
            box.place(relx=0.5, rely=0.4, anchor="center")
            tk.Label(box, text=f"🎛 {t('mods_none')}", bg=C["bg"], fg=C["text"],
                     font=(self._font_family(), 14, "bold")).pack(pady=(0, 8))
            tk.Label(box, text=t("mods_none_hint", folder=str(mod_host.mods_dirs()[0])), bg=C["bg"],
                     fg=C["subtext"], justify="center", wraplength=520,
                     font=(self._font_family(), 10)).pack()
            try:
                self.mods_notebook.tab(ph, text=t("mods_none_tab"))
            except tk.TclError:
                pass

    def _build_mod_page(self, frame, m, lang: str) -> None:
        """Generic page of a mod: icon, title, description, version, "Open"."""
        box = tk.Frame(frame, bg=C["bg"])
        box.place(relx=0.5, rely=0.4, anchor="center")
        tk.Label(box, text=f"{m.icon} {m.title(lang)}", bg=C["bg"], fg=C["text"],
                 font=(self._font_family(), 16, "bold")).pack(pady=(0, 8))
        about = m.about(lang)
        if about:
            tk.Label(box, text=about, bg=C["bg"], fg=C["subtext"], justify="center",
                     wraplength=520, font=(self._font_family(), 10)).pack(pady=(0, 6))
        tk.Label(box, text=t("mod_version", version=m.version), bg=C["bg"], fg=C["subtext"],
                 font=(self._font_family(), 9)).pack(pady=(0, 14))
        MacButton(box, text=t("mod_open"), command=lambda mod_id=m.id: self.open_mod(mod_id),
                  variant="secondary").pack()
        if m.autostart_setting:
            var = tk.BooleanVar(value=bool(settings_manager.get_setting(m.autostart_setting, True)))
            self.__dict__.setdefault("_mod_autostart_vars", {})[m.id] = var
            tk.Checkbutton(box, text=f"  {t('mod_autostart')}", variable=var, bg=C["bg"], fg=C["text"],
                           selectcolor=C["surface"], activebackground=C["bg"], activeforeground=C["text"],
                           font=(self._font_family(), 9),
                           command=lambda key=m.autostart_setting, v=var: settings_manager.set_setting(
                               key, bool(v.get()))).pack(pady=(12, 0))

    def _font_family(self) -> str:
        try:
            return tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            return "Segoe UI"

    WEBUI_START_MS = 1000              # host start with "webui_default": the web view opens this long after the IPC

    def open_mod(self, mod_id: str) -> None:
        """The user opens a mod (tab, "Открыть", tray, "▶ Запустить"): with "webui_default" (SPEC main 15) the web
        view on "mods/<id>" and the mod started in the background when it is down; else its Tk window.
        Mod "profiles" (15.11.2026, "меню профилей в отдельном окне"): its OWN web window (app_window --app profiles,
        host_web/launch.window_app), not the main shell."""
        m = self._mod(mod_id)
        if m is None:
            self._log(f"🎛 [Mods] {mod_id}: {t('mod_not_installed')}")
            return
        from host_web import launch as _web_launch
        if _web_launch.open_mod_view(self, m.id, show_tk=lambda: self.show_mod_tk(m.id)) == "web":
            self._start_service_mod(m)

    def open_mod_window(self, mod_id: str) -> bool:
        """The mod's own web window (host_web/launch.window_app: "profiles") + the mod started in the background;
        web "⚙ → Пульт профилей в отдельном окне" (POST /api/main/mods/profiles/window) and the autostart.
        False: not installed / no own window."""
        from host_web import launch as _web_launch
        m = self._mod(mod_id)
        win = _web_launch.window_app(mod_id)
        if m is None or win is None:
            return False
        _web_launch.open_main_webui(self, None, window=win)
        self._start_service_mod(m)
        return True

    def show_mod_tk(self, mod_id: str, focus: str = "") -> bool:
        """Always the mod's Tk window (web "Открыть окно мода (Tk)", the old view): mod_host.open_mod (+ FOCUS),
        its process started when it is not running (off the Tk thread). False: the mod is not installed."""
        if focus and mod_id == self.APPS_MOD_ID:
            return self.open_apps_mod(focus, tk=True)
        if focus and mod_id == self.CHAINS_MOD_ID:
            return self.open_chains_mod(focus, tk=True)
        m = self._mod(mod_id)
        if m is None:
            self._log(f"🎛 [Mods] {mod_id}: {t('mod_not_installed')}")
            return False
        show = "SHOW_TK"                     # SHOW of a mod = its default view (web); SHOW_TK = always its Tk window

        def work(say):
            try:
                say(f"{m.icon} [{m.id}] {mod_host.open_mod(m, show=show)}")
            except Exception as e:
                say(f"{m.icon} [{m.id}] {e}")
        self._run_bg(f"mod-{mod_id}", work)
        return True

    def _open_mod_web(self, m, focus: str = "") -> None:
        """open_apps_mod / open_chains_mod with "webui_default": the web view on "mods/<id>/<focus>"; the mod
        runs in the background (--background, no window) - started when it does not answer PING."""
        from host_web import launch as _web_launch
        _web_launch.open_main_webui(self, _web_launch.mod_route(m.id, focus))
        self._start_service_mod(m)

    def _start_mods(self) -> None:
        """At program start, MOD_SERVICE_START_MS after the IPC server came up: enabled mods with their autostart
        setting on open their window; other ``service`` mods start in the background (--background, tray only)
        when not running. Disabled mods stay down; ensure_running blocks, so it never runs on the Tk thread.
        "webui_default" (SPEC main 15): the autostart mods start in the background too - no Tk window; a mod with
        its own web window (profiles, launch.window_app) opens that window as well (as its Tk console did)."""
        from host_web import launch as _web_launch
        web_default = _web_launch.wants_web()
        for m in getattr(self, "_mods", None) or []:
            if m.autostart_setting and settings_manager.get_setting(m.autostart_setting, True) and web_default:
                if _web_launch.window_app(m.id):
                    self.after(self.MOD_SERVICE_START_MS, lambda mod_id=m.id: self.open_mod_window(mod_id))
                else:
                    self.after(self.MOD_SERVICE_START_MS, lambda mod=m: self._start_service_mod(mod))
            elif m.autostart_setting and settings_manager.get_setting(m.autostart_setting, True):
                self.after(self.MOD_SERVICE_START_MS, lambda mod_id=m.id: self.open_mod(mod_id))
            elif m.service:
                self.after(self.MOD_SERVICE_START_MS, lambda mod=m: self._start_service_mod(mod))
        self._start_mod_watch()

    def _start_mod_watch(self) -> None:
        """The enabled service mods live as long as the program (16.11.2026): mod_host.ServiceWatch PINGs them
        every WATCH_INTERVAL_S in a daemon thread and starts again (--background) the one that stopped
        answering; _exit QUITs them (_stop_mod_services). Uses gui's mod_host reference (tests: no launches)."""
        if getattr(self, "_service_watch", None) is not None:   # not "_mod_watch": that is the cards' Tk watch
            return
        watch = self._service_watch = mod_host.ServiceWatch(self._installed_mods(), ensure=mod_host.ensure_running,
                                                            send=mod_host.send_control)
        stop = self._service_watch_stop = threading.Event()

        def work(say):
            watch.log = say
            watch.run(stop)
        self._run_bg("mod-watch", work)

    def _stop_mod_services(self) -> Optional[threading.Thread]:
        """Exit: the watch ends and the service mods get QUIT, in a background thread (_exit waits for it)."""
        watch = getattr(self, "_service_watch", None)
        if watch is None:
            return None
        self._service_watch_stop.set()
        th = threading.Thread(target=watch.stop_all, daemon=True, name="mod-quit")
        th.start()
        return th

    def _start_service_mod(self, m) -> None:
        def work(say):
            try:
                if not mod_host.ensure_running(m):
                    say(f"⚠️ [Mods] {m.id}: {t('mod_not_answering', name=m.title(get_current_language()))}")
            except Exception as err:
                say(f"⚠️ [Mods] {m.id}: {err}")
        self._run_bg(f"mod-{m.id}", work)

    def open_profiles_console(self, icon=None, item=None) -> None:
        """Tray / autostart: the Пульт профилей = mod "profiles" (nothing but a log line when not installed)."""
        self.open_mod("profiles")

    def _ensure_tab_built(self, frame) -> None:
        """Build one tab now if it has not been built yet (frame widget or its path)."""
        builder = getattr(self, "_tab_builder_for", {}).get(str(frame))
        pending = getattr(self, "_pending_tab_builders", None)
        if builder is None or not pending or builder not in pending:
            return
        pending.remove(builder)
        try:
            self._run_tab_builder(builder)
        except Exception as err:
            self._log(f"⚠️ [GUI] Tab build failed ({builder.__name__}): {err}")

    def _run_tab_builder(self, builder) -> None:
        """Build a tab, then let its long descriptions wrap to the window width."""
        builder()
        for path, b in getattr(self, "_tab_builder_for", {}).items():
            if b == builder:
                try:
                    responsive.autowrap(self.nametowidget(path))
                except (KeyError, tk.TclError):
                    pass

    def _ensure_tabs_built(self):
        """Synchronously build every tab that is still pending."""
        while getattr(self, "_pending_tab_builders", None):
            self._build_next_deferred_tab()

    # ── Overview Tab ──────────────────────────────────────────
    def _build_overview_tab(self):
        bg = C["bg"]
        px = 12

        # Header bar with Batch Actions
        header = tk.Frame(self.overview_frame, bg=bg)
        header.pack(fill=tk.X, padx=px, pady=(10, 6))

        info_box = tk.Frame(header, bg=bg)
        info_box.pack(side=tk.LEFT)

        family = ui_font(self).cget("family")
        self.overview_title_lbl = tk.Label(info_box, text=t("overview_title"), font=(family, 12, "bold"), fg=C["text"], bg=bg)
        self.overview_title_lbl.pack(anchor="w")
        self.overview_subtitle_lbl = tk.Label(info_box, text=t("overview_subtitle"), font=(family, 8), fg=C["subtext"], bg=bg)
        self.overview_subtitle_lbl.pack(anchor="w")
        self.overview_header, self.overview_info_box = header, info_box

        btn_box = tk.Frame(header, bg=bg)
        btn_box.pack(side=tk.RIGHT)
        self.overview_btn_box = btn_box

        self.start_all_btn = MacButton(btn_box, text=t("btn_start_all"), variant="start", command=self.start_all)
        self.start_all_btn.pack(side=tk.LEFT, padx=3)
        self.stop_all_btn = MacButton(btn_box, text=t("btn_stop_all"), variant="stop", command=self.stop_all)
        self.stop_all_btn.pack(side=tk.LEFT, padx=3)
        self.refresh_geo_btn = MacButton(btn_box, text=t("btn_refresh_all_geo"), variant="secondary",
                                         command=self.refresh_all_geo)
        self.refresh_geo_btn.pack(side=tk.LEFT, padx=3)

        # Watcher bar: [Watcher][▾] | status pills
        self._build_watcher_bar(self.overview_frame)
        self.watcher_bar.pack(fill=tk.X, padx=px, pady=(0, 8))

        # View switcher (list / by groups) and the groups manager button
        view_bar = tk.Frame(self.overview_frame, bg=bg)
        view_bar.pack(fill=tk.X, padx=px, pady=(0, 2))
        self.view_bar = view_bar

        def _on_view_bar_width(event, last=[0]):
            # tabs placed before the window got its size (or after a resize) re-fit on
            # width changes only: placing them may change the bar's height, not its width
            if event.width != last[0]:
                last[0] = event.width
                self._place_group_tabs()

        view_bar.bind("<Configure>", _on_view_bar_width, add="+")
        # second line for the group tabs when they do not fit next to the view switch
        self.view_line2 = tk.Frame(self.overview_frame, bg=bg)

        # [ List | By groups ]  |  [Finland ×] [ALL ×]  [+ Group]
        # The view switch is one segmented control; open group tabs live after a divider
        # and look like tabs, not like a third view button.
        self.overview_view_mode = proxy_groups.get_view_mode()
        self.view_segmented = MacSegmented(
            view_bar, [(proxy_groups.VIEW_LIST, t("view_list")), (proxy_groups.VIEW_GROUPS, t("view_groups"))],
            value=self.overview_view_mode if self.overview_view_mode in (proxy_groups.VIEW_LIST, proxy_groups.VIEW_GROUPS) else "",
            command=self.set_overview_view_mode,
        )
        self.view_segmented.pack(side=tk.LEFT)
        # ⇅ sort by default: lit = by number (#, {L}); dark = the user's drag-and-drop order (SPEC 22)
        self.sort_default_btn = tk.Label(view_bar, text="⇅", font=ui_font(self, 11, True), padx=8, pady=1,
                                         cursor="hand2")
        self.sort_default_btn.pack(side=tk.LEFT, padx=(6, 0))
        self.sort_default_btn.bind("<Button-1>", lambda e: self.toggle_sort_default())
        Tooltip(self.sort_default_btn, lambda: t("sort_default_on_tip") if self._sort_default()
                else t("sort_default_off_tip"))
        self._style_sort_default_btn()
        # ⏷ filter / sort by type: a menu of types, groups and favorites sets (overview_filter.py)
        self.overview_filter_btn = tk.Label(view_bar, text=t("ovf_btn_all"), font=ui_font(self, 9), padx=8,
                                            pady=3, cursor="hand2")
        self.overview_filter_btn.pack(side=tk.LEFT, padx=(6, 6))
        self.overview_filter_btn.bind("<Button-1>", lambda e: self.open_overview_filter_menu())
        Tooltip(self.overview_filter_btn, lambda: t("ovf_btn_tip"))
        self._style_overview_filter_btn()
        self.view_divider = MacDivider(view_bar, height=22)
        self.view_divider.pack(side=tk.LEFT, fill=tk.Y)
        # child of the Overview (not of view_bar) so it can be packed on either line
        self._group_tabs_frame = tk.Frame(self.overview_frame, bg=bg)   # packed only while it has tabs
        self.add_group_tab_btn = MacButton(
            view_bar, text=t("btn_add_group_tab"), variant="tinted", command=self.open_group_tab_picker,
        )
        self.add_group_tab_btn.pack(side=tk.LEFT)
        self._rebuild_group_tabs()

        # Actions get their own row: open group tabs would push them off the view row
        actions_bar = tk.Frame(self.overview_frame, bg=bg)
        actions_bar.pack(fill=tk.X, padx=px, pady=(4, 2))
        self.actions_bar = actions_bar

        self.groups_btn = MacButton(actions_bar, text=t("btn_groups"), variant="secondary",
                                    command=self.open_groups_manager)
        self.groups_btn.pack(side=tk.RIGHT)

        self._selection_mode = False
        self._selected: set[ProxyInstance] = set()
        self._selected_mod: dict = {}                # mod id -> checked card ids ("select") of its section
        self.select_mode_btn = MacButton(actions_bar, text=t("btn_select_mode"), variant="violet",
                                         command=self.toggle_selection_mode)
        self.select_mode_btn.pack(side=tk.RIGHT, padx=(0, 6))
        self._style_select_mode_button()

        # One Telegram button: copies the link to the shared Telegram port (dispatcher)
        size = max(16, int(round(18 * float(self.winfo_fpixels("1i")) / 96.0)))
        self._tg_icon_main = telegram_photo(self, size)
        self.tg_link_button = MacButton(
            actions_bar, text="" if self._tg_icon_main else "✈", image=self._tg_icon_main,
            variant="secondary", padx=8, command=self._copy_tg_proxy_link,
        )
        self.tg_link_button.pack(side=tk.RIGHT, padx=(0, 6))

        self.add_subscription_btn = MacButton(actions_bar, text=t("btn_add_subscription"), variant="success",
                                              command=self.open_subscription_dialog)
        self.add_subscription_btn.pack(side=tk.RIGHT, padx=(0, 6))

        # Bulk actions, shown only in selection mode
        self.selection_bar = tk.Frame(self.overview_frame, bg=bg)
        for label_key, command in (("btn_select_all", self.select_all_proxies), ("btn_clear_selection", self.clear_proxy_selection)):
            MacButton(self.selection_bar, text=t(label_key), variant="secondary", command=command).pack(
                side=tk.LEFT, padx=(0, 6))
        # Filter (17): select the proxies whose IP was / was not confirmed today - the others are most
        # likely dead, handy to take them out of a WorkSpace
        self.select_filter_btn = MacButton(self.selection_bar, text=t("btn_select_filter"), variant="secondary",
                                           command=lambda: self._open_select_filter_menu(self.select_filter_btn))
        self.select_filter_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.selection_count_lbl = tk.Label(self.selection_bar, text="", font=(ui_font(self).cget("family"), 9, "bold"),
                                            fg=C["subtext"], bg=bg)
        self.selection_count_lbl.pack(side=tk.LEFT, padx=(8, 0))
        self.bulk_group_btn = MacButton(self.selection_bar, text=t("btn_move_to_group"), variant="primary")
        self.bulk_group_btn.config(command=lambda: self._open_bulk_group_menu(self.bulk_group_btn))
        self.bulk_group_btn.pack(side=tk.RIGHT)
        self.bulk_delete_btn = MacButton(self.selection_bar, text=t("btn_delete_selected"), variant="danger",
                                         command=lambda: self.delete_proxies_flow(self.selected_proxies()))
        self.bulk_delete_btn.pack(side=tk.RIGHT, padx=(0, 6))
        # bulk actions of the mods' sections (MOD_CARDS bulk_actions), shown while their cards are checked
        self.mod_bulk_frame = tk.Frame(self.selection_bar, bg=bg)
        self.mod_bulk_frame.pack(side=tk.RIGHT, padx=(0, 6))
        self.mod_bulk_btns = {}

        # Scrollable container for proxy rows
        canvas_frame = tk.Frame(self.overview_frame, bg=bg)
        canvas_frame.pack(fill=tk.BOTH, expand=True, padx=px, pady=(4, 10))
        self._overview_canvas_frame = canvas_frame

        # The proxy list is drawn as canvas items (see overview_view.py): no widget per card
        self.overview_canvas = tk.Canvas(canvas_frame, bg=bg, highlightthickness=0)
        self.overview_scrollbar = ttk.Scrollbar(canvas_frame, orient="vertical", command=self.overview_canvas.yview)
        self.overview_canvas.configure(yscrollcommand=self.overview_scrollbar.set)
        self.overview_view = OverviewView(self.overview_canvas, C)
        self.overview_canvas.is_scroll_host = True      # layout audit: content scrolls
        self._rows_cache = None
        self.after_idle(self._relayout)
        self.overview_view.on_card_context = self._open_card_context_menu
        self.overview_view.on_header_context = self._open_group_context_menu
        self.overview_view.on_card_reorder = self.on_card_reorder

        # Smooth mousewheel handling
        def _on_overview_mousewheel(event):
            try:
                if self.overview_canvas.winfo_exists():
                    self.overview_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
            except Exception:
                pass

        def _bind_overview_wheel(e):
            self.overview_canvas.bind_all("<MouseWheel>", _on_overview_mousewheel)

        def _unbind_overview_wheel(e):
            self.overview_canvas.unbind_all("<MouseWheel>")

        self.overview_canvas.bind("<Enter>", _bind_overview_wheel)
        self.overview_canvas.bind("<Leave>", _unbind_overview_wheel)

        self.overview_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.overview_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.refresh_overview()

    def update_overview_card(self, inst: ProxyInstance):
        """Mark one proxy's card(s) for a redraw. Requests are collected and applied together
        on the next idle moment: a proxy going through 4-6 states while starting costs one
        redraw, and a status-only change is just new colors (see OverviewView.update_card)."""
        if threading.current_thread() is not threading.main_thread():
            try:
                self.after(0, lambda: self.update_overview_card(inst))
            except Exception:
                pass
            return
        view = getattr(self, "overview_view", None)
        if view is None:
            return
        if inst not in view.card_slots:
            if not any(k in view.card_slots for k in self._mod_card_keys_for(inst)):
                return      # neither the proxy nor a mod card of it is on screen: nothing to draw
        dirty = self.__dict__.setdefault("_dirty_cards", set())
        dirty.add(inst)
        if not getattr(self, "_card_flush_pending", False):
            self._card_flush_pending = True
            try:
                self.after_idle(self._flush_card_updates)
            except Exception:
                self._card_flush_pending = False

    def _flush_card_updates(self):
        self._card_flush_pending = False
        dirty = getattr(self, "_dirty_cards", set())
        self._dirty_cards = set()
        view = getattr(self, "overview_view", None)
        if view is None or not dirty:
            return
        if not self._tk_shown():
            self._overview_stale = True          # 19.11.2026 (CPU): one full redraw on <Map> instead
            return
        shown_run = getattr(self, "_overview_run_shown", None) or {}
        if (any(i in shown_run and shown_run[i] != bool(getattr(i, "running", False)) for i in dirty)
                and ordering.is_running_first(settings_manager.get_setting)):
            # a proxy started / stopped: its place in the running-first order changed - one coalesced redraw
            # (refresh_overview) re-sorts the list and draws the new state; a burst of starts costs one redraw
            self.refresh_overview()
            return
        names = None
        if self.overview_view_mode == proxy_groups.VIEW_LIST:
            names = {g["id"]: g["name"] for g in proxy_groups.load_groups()}
        index = {inst: i for i, inst in enumerate(self.instances)}
        for inst in dirty:
            if inst not in view.card_slots or inst not in index:
                continue
            badge = ", ".join(names[g] for g in inst.get_group_ids(set(names))) or None if names is not None else None
            try:
                view.update_card(self._card_model(inst, index[inst], badge))
            except tk.TclError:
                pass
        # a node's state is also the dot / node line of the mod cards that draw it (node_port)
        for inst in dirty:
            for model in self._mod_card_models_for(inst):
                if model.key in view.card_slots:
                    try:
                        view.update_card(model)
                    except tk.TclError:
                        pass

    def refresh_overview(self):
        """Ask for a redraw of the Overview list. Calls are coalesced into one redraw on the
        next idle moment, so a burst (dozens of proxies changing state) costs one redraw."""
        if threading.current_thread() is not threading.main_thread():
            try:
                self.after(0, self.refresh_overview)
            except Exception:
                pass
            return
        if getattr(self, "_overview_refresh_pending", False):
            return
        self._overview_refresh_pending = True
        try:
            self.after_idle(self._render_overview)
        except Exception:
            self._overview_refresh_pending = False

    def _render_overview(self, reset_scroll: bool = False):
        """Rebuild the row models for the current view and draw them (tens of ms)."""
        self._overview_refresh_pending = False
        view = getattr(self, "overview_view", None)
        if view is None:
            return
        try:
            if not view.canvas.winfo_exists():
                return
        except Exception:
            return
        if not reset_scroll and not self._tk_shown():
            self._overview_stale = True          # 19.11.2026 (CPU): drawn once the window is shown again
            return

        if not hasattr(self, "overview_view_mode"):
            self.overview_view_mode = proxy_groups.get_view_mode()
        if not hasattr(self, "_selected"):
            self._selected = set()
        self._selected &= set(self.instances)  # forget removed proxies
        if not hasattr(self, "_selected_mod"):
            self._selected_mod = {}
        # filled by _mod_section_rows for the sections drawn now
        self._mod_card_index, self._mod_visible_keys, self._mod_live_shown = {}, {}, {}

        groups = proxy_groups.load_groups()
        known = {g["id"] for g in groups}
        names = {g["id"]: g["name"] for g in groups}
        index = {inst: i for i, inst in enumerate(self.instances)}
        member_ids = {inst: inst.get_group_ids(known) for inst in self.instances}

        tab_gid = proxy_groups.group_id_of_view(self.overview_view_mode)
        tab_group = next((g for g in groups if g["id"] == tab_gid), None)
        system_tab = proxy_groups.system_category(tab_gid)
        if tab_gid and tab_group is None and system_tab is None:
            # The tab's group vanished between refreshes: show all groups instead
            self.overview_view_mode = proxy_groups.VIEW_GROUPS

        if workspaces.id_of_view(self.overview_view_mode):
            # a WorkSpace used to be a view of its own: it is the display setting in the header now (17)
            proxy_watcher.set_scope(workspaces.id_of_view(self.overview_view_mode))
            self.overview_view_mode = proxy_groups.VIEW_GROUPS
            proxy_groups.set_view_mode(self.overview_view_mode)
        ws = proxy_watcher.scope_ws()
        # the WorkSpace shown (header selector) narrows every view to its proxies
        pool = workspaces.members(ws, self.instances) if ws is not None else self.instances
        # card order (SPEC 22): drag positions or the default by #; self.instances keeps its own order (tab pages)
        pool = self._overview_ordered(pool)
        # header filter (type / group / favorites set) and sort by type, on top of the WorkSpace narrowing
        pool = self._overview_filtered(pool, groups, member_ids)
        sp_on_top = bool(settings_manager.get_setting(SP_PIN_TOP_KEY, True))

        rows: list = []
        if tab_gid == proxy_groups.PROFILE_CATEGORY_ID or not tab_gid:
            # Main-Proxy-Bridge chain on the main Overview (and the SystemProfile tab), above the cards
            rows.append(self._topology_row())
        if tab_gid == proxy_groups.PROFILE_CATEGORY_ID:
            rows.extend(self._mod_section_rows(first=True, standalone=True, key=tab_gid))
        elif tab_gid == proxy_groups.APPS_CATEGORY_ID:
            apps_rows = self._apps_section_rows(pool, index, first=True, standalone=True)
            if not apps_rows:
                rows.append(self._header_model(system_tab, [], first=True, system=True))
                rows.append(HintModel(t("apps_empty_hint")))
            rows.extend(apps_rows)
        elif system_tab is not None:
            members = [inst for inst in pool if proxy_groups.in_system_category(tab_gid, inst)]
            rows.append(self._header_model(system_tab, members, first=True, system=True))
            if not members:
                rows.append(HintModel(t("system_category_empty_hint")))
            rows.extend(self._card_model(inst, index[inst], None) for inst in members)
        elif tab_group is not None:
            members = [inst for inst in pool if tab_group["id"] in member_ids[inst]]
            rows.append(self._header_model(tab_group, members, first=True))
            if not members:
                rows.append(HintModel(t("group_empty_hint")))
            rows.extend(self._card_model(inst, index[inst], None) for inst in members)
        elif self.overview_view_mode == proxy_groups.VIEW_GROUPS:
            # SystemProfiles go above every proxy (SYSTEM_PROFILE_SPEC.md 8.1) unless unpinned (Options -> View)
            if sp_on_top:
                rows.extend(self._mod_section_rows(first=True, standalone=False))
            if ws is not None:
                rows.append(HintModel(t("ws_view_title", name=ws["name"], n=len(pool)), italic=False))
                if not pool:
                    rows.append(HintModel(t("ws_empty_hint")))
            elif not self.instances and not groups:
                rows.append(HintModel(t("empty_overview"), italic=False, big=True))
            sections = proxy_groups.partition(pool, groups, lambda i: member_ids[i])
            for group, members in sections:
                if ws is not None and not members:
                    continue                 # a WorkSpace shows only the groups it has proxies of
                rows.append(self._header_model(group, members, first=False))
                if group is not None and not members:
                    rows.append(HintModel(t("group_empty_hint")))
                rows.extend(self._card_model(inst, index[inst], None) for inst in members)
            # the applications of the mod "Приложения" after the user's groups: their subgroups with proxies
            rows.extend(self._apps_section_rows(pool, index, first=False, standalone=False))
        else:
            if sp_on_top:
                rows.extend(self._mod_section_rows(first=True, standalone=False))
            if ws is not None:
                rows.append(HintModel(t("ws_view_title", name=ws["name"], n=len(pool)), italic=False))
                if not pool:
                    rows.append(HintModel(t("ws_empty_hint")))
            elif not self.instances:
                rows.append(HintModel(t("empty_overview"), italic=False, big=True))
            for inst in pool:
                badge = ", ".join(names[g] for g in member_ids[inst]) or None
                rows.append(self._card_model(inst, index[inst], badge))

        # checked mod cards no longer on screen are forgotten
        self._selected_mod = {mid: keys & set(self._mod_visible_keys.get(mid, ()))
                              for mid, keys in (self._selected_mod or {}).items()
                              if keys & set(self._mod_visible_keys.get(mid, ()))}
        view.render(rows, reset_scroll=reset_scroll)
        self._sync_selection_bar()

    def copy_proxy_ip(self, inst) -> str:
        """Click on the IP of a card / the proxy tab: the shown IP (checked now or last confirmed) to the clipboard."""
        ip = inst.ip_view()["ip"]
        if not ip:
            return ""
        try:
            self.clipboard_clear()
            self.clipboard_append(ip)
        except tk.TclError:
            return ""
        self._log(f"📋 IP {ip} ({inst.get_display_name()}) {t('copied_toast')}")
        try:
            if getattr(self, "status_bar", None):
                self.status_bar.set_status(f"📋 {ip} - {t('copied_toast')}", temp_sec=4)
        except Exception:
            pass
        return ip

    def _geo_text(self, inst: ProxyInstance) -> str:
        return geo_text_of(inst)

    def _globe_color(self, inst: ProxyInstance) -> str:
        return globe_color_of(inst)

    # ── manual check by a click on a globe (globe_check.py, decision of 08.11.2026) ──
    #: red after a failed check, then gray again (ms); tests make it shorter
    _globe_fail_ms = globe_check.FAIL_MS
    #: how the check runs: None - a daemon thread; tests pass ``lambda fn: fn()``
    _globe_thread = None

    def _globe_state(self, inst) -> str:
        """The manual check of this node: "checking" while it runs, "fail" for FAIL_MS after it failed, else "idle"."""
        port = self._inst_port(inst)
        return (getattr(self, "_globe_checks", None) or {}).get(port, "idle")

    def _globe_fg(self, inst) -> str:
        """The globe color of a node: red for FAIL_MS after a failed manual check, else as globe_color_of (green -
        an IP check or a manual check passed in this run, gray - not); while a check runs - the color it had."""
        return globe_check.color_of(self._globe_state(inst), C, idle=globe_color_of(inst))

    def _globe_click_of(self, inst) -> Optional[Callable[[], Any]]:
        if inst is None or self._inst_port(inst) is None:
            return None
        return lambda i=inst: self._globe_check_node(i)

    def _globe_check_node(self, inst) -> bool:
        """Click on a globe: generate_204 through the node's SOCKS5 (in a thread, ~8 s at most). A stopped node fails
        at once. Success - green (the IP counts as confirmed in this run); failure - red for 2 s, then gray.
        False: a check of this node runs already."""
        port = self._inst_port(inst)
        if port is None:
            return False

        def check() -> bool:
            if not inst.running or inst.is_transitioning:
                return False
            if callable(getattr(inst, "_is_amneziawg", None)) and inst._is_amneziawg():
                h = inst.get_listen()[0] or "127.0.0.1"
                res = probe_awg_tunnel(port, host=h, timeout=6.0, check_udp=True)
                res = dict(res) if isinstance(res, dict) else {"ok": False, "error": "probe error"}
                res["checked_at"] = time.time()
                inst._globe_awg_res = res
                return bool(res.get("ok"))
            return globe_probe(port)

        return globe_check.run_check(self, check, lambda state: self._globe_show(inst, port, state),
                                     key=("globe", port), fail_ms=self._globe_fail_ms, thread=self._globe_thread)

    def _globe_show(self, inst, port: int, state: str) -> None:
        checks = self.__dict__.setdefault("_globe_checks", {})
        if state in ("checking", "fail"):
            checks[port] = state
        else:
            checks.pop(port, None)
        is_awg = callable(getattr(inst, "_is_amneziawg", None)) and inst._is_amneziawg()
        if state == "ok":
            if inst.running:
                inst._ip_confirmed_at = time.time()      # stays green until the node stops (a new run)
                if is_awg:
                    res = getattr(inst, "_globe_awg_res", None)
                    if isinstance(res, dict):
                        inst.awg_probe = dict(res)
                    inst._awg_probe_done = True
                    inst.healthy = True
                    inst._upstream_failures = 0
                    inst._upstream_reason = ""
                    inst._set_state("running")
            self._log(f"🌐 [{t('globe_check_log')}] {inst.get_display_name()} :{port}: {t('globe_check_ok')}")
        elif state == "fail":
            inst._ip_confirmed_at = 0.0                  # not reachable now: gray after the red, never the old green
            if is_awg:
                res = getattr(inst, "_globe_awg_res", None)
                if isinstance(res, dict):
                    inst.awg_probe = dict(res)
                inst._awg_probe_done = True
                if inst.running:
                    inst.healthy = False
                    inst._upstream_reason = str((res or {}).get("error") or "нет подключения по AmneziaWG")
                    inst._set_state("error")
            why = t("globe_check_fail") if inst.running else t("globe_check_stopped")
            self._log(f"🌐 [{t('globe_check_log')}] {inst.get_display_name()} :{port}: {why}")
        self.update_overview_card(inst)
        try:
            inst.refresh_ip_labels()
        except Exception:
            pass

    def _card_model(self, inst: ProxyInstance, idx: int, group_badge: Optional[str]) -> CardModel:
        """Everything one proxy card shows, as data."""
        h, port = inst.get_listen()
        http_port = inst.get_http_port()
        flag = inst.geo_info.get("flag", "🌐")
        country = inst.geo_info.get("country", "Unknown")
        ip = inst.geo_info.get("ip", "")

        if inst.is_transitioning:
            dot = C["yellow"]
        elif inst.running and inst.healthy:
            dot = C["green"]
        elif inst.running:
            dot = C["yellow"]
        else:
            dot = C["red"]

        badges = []
        if inst.cfg.get("killswitch", False):
            badges.append((" 🛡️ KS ", C["green"]))
        if inst.cfg.get("tun_bypass") is True:               # "Напрямую, мимо TUN" (System TUN, 16.11.2026)
            badges.append((" ↗ ", C["teal"] if settings_manager.system_tun_enabled() else C["muted"]))

        # the mods' node tags: badges and the label line (e.g. its SystemProfile, SYSTEM_PROFILE_SPEC.md 8.3)
        tags = self._node_tags_for(inst)
        palette = self._mod_palette()
        badges.extend((b["text"], mod_cards.color(b["color"], palette)) for b in tags["badges"])
        sp_line = tags["label"] or None

        if inst.is_work_proxy():
            badges.append((f" {t('badge_work_proxy')} ", C["teal"]))
        if inst.is_telegram_proxy():
            badges.append((f" {t('badge_telegram_proxy')} ", C["peach"]))
        if auto_rotation.is_enabled() and auto_rotation.is_member(inst):        # member of the rotation set
            badges.append((f" {t('badge_auto_rotation')} ", C["green"]))
        # Bridge (15): a bridge for others / On-Bridge (goes through one)
        badge_clicks = {}
        if inst.rides_chain() or inst.has_onbridge_chain():
            # exit node of a chain: the chain is its bridge; the node's service chain (stage 2): its bridge now,
            # a click opens the bridge setup
            badge_clicks[len(badges)] = lambda i=inst: i._open_my_chain()
            badges.append((inst.chain_bridge_badge(), C["blue"]))
        elif inst.is_bridge_node():
            badges.append((" 🌉 Bridge ", C["blue"]))
        elif inst.is_on_bridge():
            via = getattr(inst, "_bridge_port", None)
            if inst.running and getattr(inst, "_bridge_direct", False):
                badges.append((f" ↪ On-Bridge · {t('topo_fallback_direct', n='').strip(': ')} ", C["yellow"]))
            elif inst.running and via:
                badges.append((f" ↪ On-Bridge → :{via} ", C["blue"]))
            else:
                badges.append((" ↪ On-Bridge ", C["blue"]))
        if inst.is_reserved():
            # reserved exit of a chain: the node is kept stopped; a click opens the mod chains on that chain
            badge_clicks[len(badges)] = lambda i=inst: i._open_reserving_chain()
            badges.append((inst.reserve_badge(), C["peach"]))
        if group_badge:
            badges.append((f" 📁 {group_badge} ", C["blue"]))

        # fixed width over all its labels: a status change then never moves other buttons
        widths = (t("btn_on"), t("btn_off"), "⏳ ...")
        shorts = ("▶", "⏹", "⏳")
        common = dict(bold=True, name="toggle", width_labels=widths, short_width_labels=shorts)
        if inst.is_transitioning:
            toggle = OverviewButton("⏳ ...", None, bg=MAC["control"], fg=MAC["busy_fg"], enabled=False, short="⏳", **common)
        elif inst.running:
            toggle = OverviewButton(t("btn_off"), inst.toggle_async, bg=MAC["control"], fg=MAC["stop_fg"], short="⏹", **common)
        else:
            toggle = OverviewButton(t("btn_on"), inst.toggle_async, bg=MAC["control"], fg=MAC["start_fg"], short="▶", **common)
        buttons = [toggle]
        buttons += [
            # no per-card geo button: geo is checked after every start; "Refresh all geo"
            # above the list and the proxy tab's own button re-check on demand
            OverviewButton("📁", lambda i=inst: self._open_group_menu(i, None), name="groups"),
            # "...": the permanent service name Proxy-<n> and what is linked by it (SYSTEM_PROFILE_SPEC.md 21)
            OverviewButton("…", lambda i=inst: self.show_service_names(i), name="sid"),
            # Chrome of this proxy's port (chrome_launch.py, SYSTEM_PROFILE_SPEC.md 19): IP check + toast first
            OverviewButton(t("btn_chrome"), lambda i=inst: self.open_chrome_for(i), name="chrome", short="◎"),
            OverviewButton(t("btn_view_tab"), lambda n=idx: self._jump_to_instance(n), name="view",
                           short=responsive.icon_of(t("btn_view_tab"))),
        ]
        for b in buttons:
            if b.bg == "#313244":
                b.bg = MAC["control"]
            if b.fg == "#cdd6f4":
                b.fg = MAC["label"]

        # upstream type first: "SOCKS5:" / "HTTP:" are the local inbound of every proxy (AmneziaWG too)
        ports_text = overview_filter.ports_text(inst, h, port, sp_line or f"HTTP: {h}:{http_port}")

        selecting = getattr(self, "_selection_mode", False)
        return CardModel(
            key=inst,
            dot=dot,
            order_text=f"#{format_order(inst.get_order())}",
            name=inst.get_display_name(),
            ports=ports_text,
            geo=geo_text_of(inst),
            geo_fg=C["yellow"] if inst.ip_view()["country"] != "Unknown" else C["muted"],
            globe=self._globe_fg(inst),
            on_globe_click=self._globe_click_of(inst),
            globe_spin=self._globe_state(inst) == "checking",
            on_geo_click=(lambda i=inst: self.copy_proxy_ip(i)) if inst.ip_view()["ip"] else None,
            bridge=bridge_color_of(inst) if shows_bridge(inst) else None,
            bridge_text=inst.bridge_summary() if shows_bridge(inst) else "",
            on_bridge_click=self._bridge_click_of(inst),
            on_order=lambda i=inst: self.prompt_reorder_proxy(i),
            on_rename=lambda i=inst: self.prompt_rename_proxy(i),
            badges=badges,
            badge_clicks=badge_clicks,
            buttons=buttons,
            checked=(inst in self._selected) if selecting else None,
            on_check=(lambda value, i=inst: self._on_card_selected(i, value)) if selecting else None,
        )

    # ── node part of the mods' cards ─────────────
    def _node_by_port(self, port) -> Optional[ProxyInstance]:
        """The proxy listening on ``port`` (None for no port / no such proxy)."""
        if port is None:
            return None
        for inst in self.instances:
            try:
                if int(inst.get_listen()[1]) == int(port):
                    return inst
            except ValueError:
                continue
        return None

    def _node_card_part(self, port, label: str = "SystemProxy", no_node_text: Optional[str] = None) -> dict:
        """The node part of a mod card, filled live from the node on ``port`` at every redraw
        (MODS_CONTRACT.md Stage 3): status dot,
        node line "<label>: <node> :<port> ...", geo, globe, bridge. CardModel keyword arguments.
        ``no_node_text``: the node line when there is no port or no such node (None: the built-in texts)."""
        node = self._node_by_port(port)
        if node is None:
            dot = C["red"]
            if no_node_text is not None:
                node_text = no_node_text
            else:
                node_text = f"{t('sp_not_pinned')}" if port is None else f"{t('sp_node_missing')} :{port}"
            geo, geo_fg = "", C["muted"]
        else:
            no_egress = (node.running and not node.is_transitioning
                         and getattr(node, "_upstream_failures", 0) >= SELF_RECOVERY_FAIL_THRESHOLD)
            if no_egress:
                dot = C["red"]
            elif node.is_transitioning or (node.running and not node.healthy):
                dot = C["yellow"]
            elif node.running:
                dot = C["green"]
            else:
                dot = C["red"]
            node_text = f"{node.get_display_name()} :{port}"
            if node.rides_chain() or node.has_onbridge_chain():
                node_text += f" ·{node.chain_bridge_badge().rstrip()}"
            elif node.is_on_bridge() and not node.is_bridge_node():
                via = getattr(node, "_bridge_port", None)
                node_text += (f" · ↪ :{via}" if via and node.running
                              else (f" · ↪ {t('topo_fallback_direct', n='').strip(': ')}"
                                    if getattr(node, "_bridge_direct", False) else " · ↪ On-Bridge"))
            if node.is_reserved():                   # a mod card pinned to a node a chain reserved
                node_text += f" ·{node.reserve_badge().rstrip()}"
            if no_egress:
                node_text += f" · {t('sp_no_egress')}"
            geo = geo_text_of(node)
            geo_fg = C["yellow"] if node.ip_view()["country"] != "Unknown" else C["muted"]
        return dict(
            dot=dot,
            ports=f"{label}: {node_text}",
            geo=geo,
            geo_fg=geo_fg,
            globe=self._globe_fg(node) if node is not None else None,
            on_globe_click=self._globe_click_of(node),
            globe_spin=node is not None and self._globe_state(node) == "checking",
            on_geo_click=(lambda n=node: self.copy_proxy_ip(n)) if node is not None and node.ip_view()["ip"] else None,
            bridge=bridge_color_of(node) if shows_bridge(node) else None,
            bridge_text=node.bridge_summary() if shows_bridge(node) else "",
            on_bridge_click=self._bridge_click_of(node),
        )

    def _bridge_click_of(self, inst) -> Optional[Callable[[], Any]]:
        """Click on the bridge part of a card: a node riding a chain opens the chain (mod "Цепочки"), another
        On-Bridge node - "Bridge setup"; None when the card has no bridge part."""
        if not shows_bridge(inst):
            return None
        if inst.rides_chain() or inst.has_onbridge_chain():
            return lambda i=inst: i._open_my_chain()
        return lambda i=inst: self.open_bridge_setup(i)

    # ── Service names (service_names.py, SYSTEM_PROFILE_SPEC.md 21) ──
    def service_name_lines(self, inst) -> list:
        """(label, value) lines of the "…" menu: the service name first, then what is linked by it (the mods'
        node tag ``links``, e.g. ("SystemProfile", "Profile-6"))."""
        lines = [(t("sid_service"), inst.cfg.get("sid", "")), (t("sid_user_name"), inst.get_display_name())]
        try:
            lines.append((t("sid_port"), f":{inst.get_listen()[1]}"))
        except Exception:
            pass
        lines.extend((label, value) for label, value in self._node_tags_for(inst)["links"])
        return lines

    def show_service_names(self, inst) -> None:
        """Menu at the pointer: service name (permanent), the user's name, links; a click copies the value."""
        menu = tk.Menu(self, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["text"])
        for label, value in self.service_name_lines(inst):
            menu.add_command(label=f"{label}: {value}", command=lambda v=value: self._copy_text(v))
        menu.add_separator()
        menu.add_command(label=t("sid_hint"), state=tk.DISABLED)
        x, y = self.winfo_pointerxy()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def _copy_text(self, text: str) -> None:
        try:
            self.clipboard_clear()
            self.clipboard_append(str(text).split(" (")[0])
            self._log(f"📋 {text}")
        except tk.TclError:
            pass

    # ── Chrome in Windows (chrome_launch.py, SYSTEM_PROFILE_SPEC.md 19) ──
    def open_chrome_for(self, inst: "ProxyInstance") -> None:
        try:
            port = int(inst.get_listen()[1])
        except ValueError:
            return
        self._open_chrome(port, None, inst.get_display_name())

    def _run_bg(self, name: str, work) -> None:
        """Run work(say) in a daemon thread that holds NO reference to the app: say(msg) logs through the UI
        queue with a weak reference. A worker owning the last reference would delete the Tcl interpreter from
        its own thread when the window is gone ("Tcl_AsyncDelete: async handler deleted by the wrong thread")."""
        q = getattr(self, "_ui_queue", None)
        ref = weakref.ref(self)
        if q is None:                                    # minimal test apps: no UI queue, log nothing
            def say(msg):
                pass
        else:
            def say(msg):
                q.put((0, _log_via_ref, (ref, msg)))
        threading.Thread(target=work, args=(say,), daemon=True, name=name).start()

    def _open_chrome(self, port: int, pid, what: str) -> None:
        """Off the Tk thread: instance files if missing, IP check with the toast, then Chrome."""
        def work(say):
            try:
                chrome_launch.ensure_instance(port)
                say(f"🌐 [Chrome] {what}: {chrome_launch.launch(port, pid, label=f'Chrome {what}')}")
            except Exception as e:
                say(f"🌐 [Chrome] {what}: {e}")
                if "проверка IP" not in str(e):          # a failed IP check is toasted by verify_and_notify
                    chrome_launch.toast_failure(f"Chrome {what}", str(e))
        self._run_bg(f"chrome-{port}", work)

    def _ensure_chrome_instances(self, ports) -> None:
        """New proxy from the GUI: its Chrome instance (bat + shortcuts) is created at once, in the background."""
        ports = [int(p) for p in ports]

        def work(say):
            for p in ports:
                try:
                    made = chrome_launch.ensure_instance(p)
                    if made:
                        say(f"🌐 [Chrome] instance :{p} created ({len(made)} files)")
                except Exception as e:
                    say(f"🌐 [Chrome] instance :{p}: {e}")
        self._run_bg("chrome-ensure", work)

    # ── Bridge (vless2socks/bridge.py, SYSTEM_PROFILE_SPEC.md 15) ──
    def _bridge_nodes(self) -> list:
        """Proxies flagged Bridge, in Overview order (order value, then port): the first is tried first."""
        def key(inst):
            try:
                return (inst.get_order(), int(inst.get_listen()[1]))
            except ValueError:
                return (inst.get_order(), 0)
        return sorted((i for i in self.instances if i.is_bridge_node()), key=key)

    def _bridge_ports(self) -> list:
        ports = []
        for inst in self._bridge_nodes():
            try:
                ports.append(int(inst.get_listen()[1]))
            except ValueError:
                pass
        return ports

    def _bridge_state(self, port: int):
        """'up' | 'starting' | 'down' for the bridge on this port, None when it is not a bridge."""
        for inst in self.instances:
            try:
                if int(inst.get_listen()[1]) != port or not inst.is_bridge_node():
                    continue
            except ValueError:
                continue
            if inst.running and inst.healthy and getattr(inst, "_upstream_failures", 0) == 0:
                return "up"
            if inst.running or inst.is_transitioning:
                return "starting"
            return "down"
        return None

    def _on_bridges_changed(self, inst: "ProxyInstance", added: bool) -> None:
        """A proxy became a bridge or stopped being one. Removed: On-Bridge proxies riding it start over;
        added: those that fell back to direct for want of a bridge try again."""
        try:
            port = int(inst.get_listen()[1])
        except ValueError:
            port = None
        users = [i for i in self.instances if i.is_on_bridge() and i is not inst and not i.rides_chain()]
        if added:
            affected = [i for i in users if getattr(i, "_bridge_direct", False)]
        else:
            affected = [i for i in users if getattr(i, "_bridge_port", None) == port]
        for i in affected:
            i._bridge_failed = set()
            i._bridge_direct = False
        running = [i for i in affected if i.running and not i.is_transitioning]
        if running:
            self._log(f"🌉 [Bridge] :{port} {'added' if added else 'removed'}: restarting {len(running)} On-Bridge proxies")
            self.restart_proxies_throttled(running)
        if onbridge_chains()[0]:          # the pools of the service chains follow the 🌉 Bridge flag (stage 2)
            self._onbridge_refresh_mod()
        if hasattr(self, "watcher_refresh"):
            self.watcher_refresh()
        self.refresh_overview()

    def _check_ip_many(self, instances: list, with_bridge: bool = False) -> int:
        """Overview right click -> "Check IP": a fresh IP check (no geo cache) of each proxy; the result
        goes into the IP history (16). with_bridge - "Check IP + Bridge" (15.4): also the IP of the bridge
        each On-Bridge proxy rides. Stopped proxies are skipped. Returns how many were checked."""
        checked = 0
        for inst in instances:
            if inst not in self.instances or not inst.running:
                continue
            h, p = inst.get_listen()
            try:
                geo_ip.invalidate_cache(h, int(p))
            except (ValueError, Exception):
                pass
            inst.check_geo_now(with_bridge=with_bridge and shows_bridge(inst))
            checked += 1
        self._log(f"🌐 [IP] manual check{' + bridge' if with_bridge else ''}: {checked} of {len(instances)} "
                  f"(stopped proxies skipped)")
        return checked

    def _bridge_instance(self, port: int) -> Optional["ProxyInstance"]:
        """The bridge proxy listening on `port` (None when there is no such bridge)."""
        for inst in self._bridge_nodes():
            try:
                if int(inst.get_listen()[1]) == int(port):
                    return inst
            except ValueError:
                continue
        return None

    def open_bridge_setup(self, inst: "ProxyInstance", show: bool = True) -> Optional["BridgeSetupDialog"]:
        """Right click -> "Bridge setup" (proxy card, or a profile card whose pinned node is On-Bridge). A node with
        its service chain (stage 2) gets the chain's bridge setup (onbridge_dialog.OnBridgeDialog); the classic
        dialog is left for the nodes still On-Bridge the old way (not moved yet / rolled back)."""
        if inst not in self.instances or not shows_bridge(inst):
            return None
        if inst.has_onbridge_chain():
            return self._onbridge_open_dialog(inst, show=show)
        return BridgeSetupDialog(self, inst, show=show)

    BRIDGE_UP_RETRY_MS = 5000

    def _on_bridge_up(self, bridge_inst: "ProxyInstance") -> int:
        """A bridge is up (healthy): On-Bridge nodes that went direct only because no bridge was up when they
        started (_bridge_direct_wait - e.g. right after the GUI start) restart through a bridge. Nodes whose
        bridges failed them stay direct (15, user's decision). A node still starting is tried again a bit
        later. Returns how many were restarted."""
        if bridge_inst not in self.instances or self._bridge_state(int(bridge_inst.get_listen()[1])) != "up":
            return 0
        port = int(bridge_inst.get_listen()[1])
        waiting = [i for i in self.instances
                   if i is not bridge_inst and i.is_on_bridge() and not i.is_bridge_node() and not i.rides_chain()
                   and getattr(i, "_bridge_direct", False) and getattr(i, "_bridge_direct_wait", False)
                   and port in i._bridge_candidates() and port not in getattr(i, "_bridge_failed", set())]
        ready = [i for i in waiting if not i.is_transitioning]
        for i in ready:
            i._bridge_direct = False
            i._bridge_direct_wait = False
        running = [i for i in ready if i.running]
        if running:
            self._log(f"🌉 [Bridge] :{port} is up: {len(running)} On-Bridge proxies back from direct to a bridge")
            self.restart_proxies_throttled(running)
        if len(ready) < len(waiting):                         # still starting: once more when they are up
            self.after(self.BRIDGE_UP_RETRY_MS, lambda b=bridge_inst: self._on_bridge_up(b))
        if ready:
            self.refresh_overview()
        return len(running)

    def _on_bridge_down(self, bridge_inst: "ProxyInstance") -> int:
        """Auto-rotation: a bridge stopped answering - every running On-Bridge proxy riding it re-picks a
        bridge now instead of waiting for its own probes to fail. Returns how many were moved."""
        try:
            port = int(bridge_inst.get_listen()[1])
        except ValueError:
            return 0
        riders = [i for i in self.instances if i is not bridge_inst and i.running and not i.is_transitioning
                  and i._bridge_route_active() and getattr(i, "_bridge_port", None) == port]
        if riders:
            self._log(f"🌉 [Bridge] bridge {bridge_inst.get_display_name()} :{port} does not answer - "
                      f"moving {len(riders)} On-Bridge proxies")
        for inst in riders:
            inst._repick_bridge(f"bridge :{port} down")
        return len(riders)

    def _set_on_bridge_many(self, instances: list, on: bool) -> None:
        """Selection / profile card: On-Bridge for several proxies (bridges themselves are skipped). Since 15.8 A
        only service chains (_onbridge_set_many); off also clears a classic flag left from old data."""
        self._onbridge_set_many([i for i in instances if not (on and i.is_bridge_node())], on)
        if not on:
            for inst in instances:
                if inst in self.instances and inst.is_on_bridge():
                    inst.set_on_bridge(False)
        self.refresh_overview()

    def _set_bridge_many(self, instances: list, on: bool) -> None:
        for inst in instances:
            inst.set_bridge_node(on)
        self.refresh_overview()

    # ── On-Bridge via chains (stage 2, build/onbridge_chains_brief.md) ──
    # Each On-Bridge node has its own service chain "On-Bridge · <node>" in settings.json "chains" (chains_model):
    # hop 1 - a bridge auto-picked from the group 🌉 Bridge, hop 2 - the node itself (node hop). The host only edits
    # the data and sends REFRESH to the mod chains (in the background); the mod's Watcher puts the node on the
    # chain's bridge port (NODE_CHAIN_BRIDGE) and restarts it. The host never imports mods/.
    def _onbridge_nodes(self) -> list:
        """NODE_LIST-like dicts for chains_model / onbridge_migrate (light: no geo, no WorkSpaces)."""
        out = []
        for i in list(self.instances):
            cb = i.chain_bridge()
            out.append({"sid": i.cfg.get("sid", ""), "name": i.get_display_name(), "port": self._inst_port(i),
                        "listen": str(i.cfg.get("listen", "")), "proto": apps_model.proto_of_url(i.cfg.get("url")),
                        "running": bool(i.running), "bridge": i.is_bridge_node(), "on_bridge": shows_bridge(i),
                        "chain_bridge": dict(cb, name="") if cb else None,
                        "reserved": ({"chain": i.chain_reserve()["chain"], "name": chain_reserve_name(i.chain_reserve())}
                                     if i.is_reserved() else None)})
        return out

    def _onbridge_pref_of(self, inst) -> str:
        """The classic bridge choice (bridge_pref = port of a bridge) as the sid of that bridge, "" for none."""
        pref, _strict = inst.bridge_choice()
        if pref is None:
            return ""
        found = self._bridge_instance(pref)
        return found.cfg.get("sid", "") if found is not None else ""

    def _onbridge_saved(self, data: dict, what: str, removed: Iterable = ()) -> None:
        """After an edit of the service chains: settings "chains" saved, caches dropped, the cards redrawn, REFRESH
        to the mod chains in the background. `removed`: (node, chain id) of chains switched off."""
        import chains_model
        chains_model.save(data)
        onbridge_reset_cache()
        self._log(f"⛓ [On-Bridge] {what}")
        for inst in list(self.instances):
            var = getattr(inst, "onbridge_chain_var", None)
            if var is not None:
                try:
                    var.set(inst.has_onbridge_chain())
                except tk.TclError:
                    pass
            if hasattr(inst, "refresh_chain_bridge_label"):
                inst.refresh_chain_bridge_label()
        self._onbridge_refresh_mod(removed)
        self.refresh_overview()

    # ── SystemProfile chains: no Russian / Belarusian IPs (chains_model.GEO_BLOCK_KEY, 08.11.2026) ──
    def _chains_geo_block_on(self) -> bool:
        return settings_manager.get_setting("sp_chain_geo_block", True) is not False

    def _on_chains_geo_block_toggled(self, ask=None) -> bool:
        """The Options checkbox: switching ON saves at once; switching OFF only after the warning (Yes) - else the
        box goes back on. The mod chains is told (REFRESH) so its Watcher applies the rule at once."""
        var = getattr(self, "chains_geo_block_var", None)
        want = bool(var.get()) if var is not None else not self._chains_geo_block_on()
        if not want:
            ask = ask or (lambda: messagebox.askyesno(t("sp_geo_block_warn_title"), t("sp_geo_block_warn"),
                                                       icon="warning", default="no", parent=self))
            if not ask():
                if var is not None:
                    var.set(True)
                return False
        settings_manager.set_setting("sp_chain_geo_block", bool(want))
        self._log(f"🛡 [Chains] {t('sp_geo_block_log_on' if want else 'sp_geo_block_log_off')}")
        try:
            self._onbridge_refresh_mod()
        except Exception as e:
            self._log(f"⚠️ [Chains] REFRESH: {e}")
        return True

    def _onbridge_refresh_mod(self, removed: Iterable = ()) -> None:
        """REFRESH to the mod chains - in a background thread (chains_model.notify is not used: from the GUI thread
        it would send IPC to this very host). The mod not installed / not answering: a line in the log, and the
        nodes whose chain was switched off leave its bridge port here (no Watcher to do it)."""
        # (node sid, chain id): the worker holds no proxy (a proxy holds the app - see _run_bg)
        removed = [(inst.cfg.get("sid", ""), cid) for inst, cid in removed]
        m = self._installed_mod(self.CHAINS_MOD_ID)

        def unride(app):
            for sid, cid in removed:
                for inst in [i for i in app.instances if sid and i.cfg.get("sid", "") == sid]:
                    cb = inst.chain_bridge()
                    if cb and cb["chain"] == cid and not inst.has_onbridge_chain():
                        inst.set_chain_bridge("", 0)
        if m is None:
            self._log(f"⛓ [On-Bridge] {t('chains_mod_missing')}")
            unride(self)
            return
        timeout = self.MOD_CONTROL_TIMEOUT_S
        ref = weakref.ref(self)

        def work(say):
            try:
                answer = mod_host.send_control(m, "REFRESH", timeout=timeout)
            except Exception:
                answer = None
            if answer is None:
                say(f"⛓ [On-Bridge] {t('onbridge_mod_down')}")
                app = ref()
                if app is not None and removed:
                    try:
                        app.after(0, lambda: unride(ref()) if ref() is not None else None)
                    except Exception:
                        pass
                del app
        self._run_bg("onbridge-refresh", work)

    def _onbridge_set_many(self, instances: list, on: bool) -> dict:
        """"⛓ On-Bridge через цепочку" (card menu, selection, proxy tab, SystemProfile card via NODE_SET_ON_BRIDGE):
        on - the node's service chain is made (chains_model.make_onbridge_chain; the classic bridge choice becomes
        its preferred bridge, the classic On-Bridge flag goes off - nothing is restarted here, the mod's Watcher
        moves a running node), off - the chain is removed. Bridges are skipped. Returns {"changed": [insts],
        "errors": [(inst, reason)]}."""
        import chains_model
        data = chains_model.load()
        nodes = self._onbridge_nodes()
        changed, errors, removed, classic_off = [], [], [], False
        for inst in instances:
            if inst not in self.instances:
                continue
            sid = inst.cfg.get("sid", "")
            if not sid:
                errors.append((inst, "нет служебного имени Proxy-N"))
                continue
            if on:
                if inst.is_bridge_node():
                    continue
                why = inst.onbridge_refusal()
                if why and chains_model.onbridge_chain(data, sid) is None:
                    errors.append((inst, why))
                    continue
                if chains_model.onbridge_chain(data, sid) is None:
                    try:
                        chains_model.make_onbridge_chain(data, sid, nodes, pref=self._onbridge_pref_of(inst))
                    except ValueError as err:
                        errors.append((inst, str(err)))
                        continue
                    changed.append(inst)
                if inst.cfg.get("on_bridge"):            # the classic route is replaced, its choice kept for a roll back
                    inst.cfg["on_bridge"] = False
                    if inst.on_bridge_var is not None:
                        inst.on_bridge_var.set(False)
                    classic_off = True
            else:
                chain = chains_model.onbridge_chain(data, sid)
                if chain is not None and chains_model.remove_onbridge_chain(data, sid):
                    changed.append(inst)
                    removed.append((inst, chain.get("id", "")))
        if classic_off:
            self.save_all()
        for inst, why in errors:
            self._log(f"⛓ [On-Bridge] {inst.get_display_name()}: {why}")
        if errors and len(instances) == 1:
            try:
                if getattr(self, "status_bar", None):
                    self.status_bar.set_status(f"⛓ {errors[0][0].get_display_name()}: {errors[0][1]}", temp_sec=8)
            except Exception:
                pass
        if changed:
            names = ", ".join(i.get_display_name() for i in changed[:5]) + (" …" if len(changed) > 5 else "")
            self._onbridge_saved(data, f"{'ON' if on else 'OFF'}: {names}", removed)
        else:
            for inst in instances:                      # a refused tick goes back
                var = getattr(inst, "onbridge_chain_var", None)
                if var is not None:
                    try:
                        var.set(inst.has_onbridge_chain())
                    except tk.TclError:
                        pass
            self.refresh_overview()
        return {"changed": changed, "errors": errors}

    def _onbridge_set_pool(self, inst, pref: str = "", exclude: Iterable = ()) -> Optional[dict]:
        """Bridge setup of a service chain saved: preferred bridge / bridges left out (chains_model.set_onbridge_pool)."""
        import chains_model
        sid = inst.cfg.get("sid", "")
        exclude = list(exclude)
        data = chains_model.load()
        if not sid or chains_model.onbridge_chain(data, sid) is None:
            return None
        try:
            chain = chains_model.set_onbridge_pool(data, sid, pref=pref or "", exclude=exclude,
                                                   nodes=self._onbridge_nodes())
        except (ValueError, KeyError) as err:
            self._log(f"⛓ [On-Bridge] {inst.get_display_name()}: {err}")
            return None
        self._onbridge_saved(data, f"{inst.get_display_name()}: bridge first {pref or 'auto'}, "
                                   f"left out {len(exclude)}")
        return chain

    def _onbridge_source(self, inst, source: str, set_ids: Iterable = ()) -> str:
        """"🌉 Настройка bridge…": where the bridge comes from - the group 🌉 Bridge or favorites sets
        (chains_model.set_onbridge_source, 15.8 B). "" - saved, else the reason (nothing changed)."""
        import chains_model
        sid = inst.cfg.get("sid", "")
        data = chains_model.load()
        chain = chains_model.onbridge_chain(data, sid) if sid else None
        if chain is None:
            return "нет служебной цепочки"
        ids = list(set_ids)
        if source == chains_model.BRIDGE_SRC_SETS and not ids:
            sets_now = chains_model.bridge_source(chain["hops"][0]) == chains_model.BRIDGE_SRC_SETS                 and bool(chains_model.hop_sets(chain["hops"][0]))
            return chains_model.LAST_SET if sets_now else chains_model.NO_SETS_CHOSEN
        try:
            first = chains_model.set_onbridge_source(data, sid, source, ids, self._onbridge_nodes())
        except (ValueError, KeyError) as err:
            self._log(f"⛓ [On-Bridge] {inst.get_display_name()}: {err}")
            return str(err)
        self._onbridge_saved(data, f"{inst.get_display_name()}: bridges from "
                                   f"{'sets ' + ', '.join(chains_model.hop_sets(first)) if ids else 'the group Bridge'}")
        return ""

    def _onbridge_drop_current(self, inst) -> str:
        """"Удалить текущий мост": the bridge leaves the pool, the next one takes the hop (15.8 B2)."""
        import chains_model
        sid = inst.cfg.get("sid", "")
        data = chains_model.load()
        try:
            old, new = chains_model.drop_current_bridge(data, sid, self._onbridge_nodes())
        except (ValueError, KeyError) as err:
            return str(err).strip("'")
        self._onbridge_saved(data, f"{inst.get_display_name()}: bridge {old} removed, now {new}")
        return ""

    def _onbridge_sets(self, inst) -> list:
        """The favorites sets for the setup window: [{"id", "name", "n", "checked", "why"}] (chains_model.sets_by_type
        order; checked - in the bridge pool now)."""
        import chains_model
        data = chains_model.load()
        chain = chains_model.onbridge_chain(data, inst.cfg.get("sid", ""))
        if chain is None:
            return []
        nodes = self._onbridge_nodes()
        first = chain["hops"][0]
        have = chains_model.hop_sets(first) \
            if chains_model.bridge_source(first) == chains_model.BRIDGE_SRC_SETS else []
        out = []
        for _type, items in chains_model.sets_by_type(data, nodes):
            for st in items:
                sid = str(st.get("id") or "")
                out.append({"id": sid, "name": str(st.get("name") or sid), "n": int(st.get("n") or 0),
                            "checked": sid in have,
                            "why": chains_model.sets_problem(chain, 0, [sid], data, nodes)})
        return out

    def _onbridge_bridges(self, inst) -> list:
        """The bridges for the setup window: the source of hop 1 (the group 🌉 Bridge or the favorites sets,
        chains_model.onbridge_sources) in its order, without the node itself."""
        import chains_model
        own = inst.cfg.get("sid", "")
        by_sid = {i.cfg.get("sid", ""): i for i in self.instances if i.cfg.get("sid", "")}
        out = []
        data = chains_model.load()
        chain = chains_model.onbridge_chain(data, own) if own else None
        nodes = self._onbridge_nodes()
        sources = chains_model.onbridge_sources(data, chain, nodes) if chain is not None \
            else chains_model.bridge_sids(nodes)
        for sid in sources:
            b = by_sid.get(sid)
            if b is None or sid == own:
                continue
            port = self._inst_port(b)
            out.append({"sid": sid, "name": b.get_display_name(), "port": port if port is not None else "",
                        "state": self._bridge_state(port) if port is not None else "down",
                        # 18.11.2026: ip_history.last - scalar fields only, no copy of the records
                        "ip": ip_history.last(port).get("last_ip", "") if port is not None else ""})
        return out

    def _onbridge_open_dialog(self, inst, show: bool = True):
        """"🌉 Настройка bridge…" of a node with its service chain: onbridge_dialog.OnBridgeDialog (modal)."""
        chain = inst.onbridge_chain() if inst in self.instances else None
        if chain is None:
            return None
        cid = chain.get("id", "")
        return onbridge_dialog.OnBridgeDialog(
            self, inst.get_display_name(), self._inst_port(inst) or "", chain, self._onbridge_bridges(inst),
            on_save=lambda pref, exclude, i=inst: self._onbridge_set_pool(i, pref, exclude),
            on_advanced=lambda: self.open_chains_mod(cid), colors=C, family=ui_font(self).cget("family"), show=show,
            sets=self._onbridge_sets(inst),
            on_source=lambda src, ids, i=inst: self._onbridge_source(i, src, ids),
            on_reopen=lambda i=inst, s=show: self._onbridge_open_dialog(i, show=s),
            on_drop=lambda i=inst: self._onbridge_drop_current(i))

    # ── moving the classic On-Bridge to the service chains (onbridge_migrate.py) ──
    def _onbridge_classic_count(self) -> int:
        """Proxies still On-Bridge the classic way (no service chain yet): what the move would take."""
        return sum(1 for i in self.instances
                   if i.is_on_bridge() and not i.is_bridge_node() and not i.has_onbridge_chain())

    def _onbridge_plan(self) -> list:
        import chains_model
        import onbridge_migrate
        return onbridge_migrate.plan([i.cfg for i in self.instances], chains_model.load(), self._onbridge_nodes())

    def _onbridge_migrate_flow(self, show: bool = True):
        """Menu "Перенести On-Bridge на цепочки…": the plan in a confirmation window, then _onbridge_migrate."""
        try:
            plan = self._onbridge_plan()
        except Exception as err:
            self._log(f"⚠️ [On-Bridge] plan: {err}")
            return None
        names = {i.cfg.get("sid", ""): i.get_display_name() for i in self.instances}
        return onbridge_dialog.MigrateDialog(self, plan, on_confirm=lambda: self._onbridge_migrate(),
                                             names=names, colors=C, family=ui_font(self).cget("family"), show=show)

    def _onbridge_migrate(self, dry_run: bool = False) -> dict:
        """onbridge_migrate.migrate with the LIVE cfgs of the nodes: backup of instances.json and settings.json first,
        then instances.json through save_all (the GUI holds it in memory), settings "chains", REFRESH to the mod.
        Nothing is restarted here. {"ok", "dry_run", "plan", "backup", "done", "skip", "errors"}."""
        import chains_model
        import onbridge_migrate
        cfgs = [i.cfg for i in self.instances]
        nodes = self._onbridge_nodes()
        data = chains_model.load()
        if dry_run:
            plan = onbridge_migrate.plan(cfgs, data, nodes)
            return {"ok": True, "dry_run": True, "plan": plan, "backup": "",
                    "chain": sum(1 for p in plan if p.get("action") == "chain"),
                    "skip": sum(1 for p in plan if p.get("action") != "chain")}
        plan = onbridge_migrate.plan(cfgs, data, nodes)
        if not any(p.get("action") == "chain" for p in plan):
            self._log(f"⛓ [On-Bridge] {t('onbridge_migrate_nothing')}")
            return {"ok": True, "dry_run": False, "plan": plan, "backup": "", "done": 0,
                    "skip": len(plan), "errors": 0}
        try:
            backup = str(onbridge_migrate.backup(INSTANCES_FILE, settings_manager.SETTINGS_FILE))
        except Exception as err:
            self._log(f"⚠️ [On-Bridge] backup failed, nothing moved: {err}")
            return {"ok": False, "error": f"backup failed: {err}"}
        result = onbridge_migrate.migrate(cfgs, data, nodes)
        done = [r for r in result if r.get("result") == "done"]
        errors = [r for r in result if str(r.get("result", "")).startswith("error")]
        skip = len(result) - len(done) - len(errors)
        if done:
            for inst in self.instances:
                if inst.on_bridge_var is not None:
                    inst.on_bridge_var.set(inst.is_on_bridge())
            self.save_all()
        text = t("onbridge_migrate_done", done=len(done), skip=skip, err=len(errors))
        for r in errors:
            self._log(f"⛓ [On-Bridge] {r.get('name') or r.get('sid')}: {r.get('result')}")
        if done:
            self._onbridge_saved(data, f"{text} · backup {backup}")
        else:
            self._log(f"⛓ [On-Bridge] {text} · backup {backup}")
        try:
            if getattr(self, "status_bar", None):
                self.status_bar.set_status(f"⛓ {text}", temp_sec=10)
        except Exception:
            pass
        return {"ok": True, "dry_run": False, "plan": result, "backup": backup, "done": len(done), "skip": skip,
                "errors": len(errors)}

    def _ipc_onbridge_migrate(self, args: list) -> str:
        """ONBRIDGE_MIGRATE [--dry-run] (host IPC): the move without the confirmation window (the caller asks for it
        explicitly; --dry-run shows the plan only). One line of JSON."""
        if args not in ([], ["--dry-run"]):
            return json.dumps({"ok": False, "error": "bad arguments"})
        dry = args == ["--dry-run"]

        def run():
            try:
                return json.dumps(self._onbridge_migrate(dry_run=dry), ensure_ascii=False, default=str)
            except Exception as err:
                return json.dumps({"ok": False, "error": str(err)}, ensure_ascii=False)
        return self._ipc_on_gui(run)

    def _migrate_bridge_ports(self) -> None:
        """Once: the former Options list "bridge_ports" (02.11.2026) becomes the Bridge flag of those proxies."""
        from vless2socks import bridge
        raw = settings_manager.get_setting(bridge.SETTING_PORTS, "")
        if not raw:
            return
        ports = bridge.parse_ports(raw)
        moved = []
        for inst in self.instances:
            try:
                if int(inst.get_listen()[1]) in ports and not inst.is_bridge_node():
                    inst.cfg["bridge"] = True
                    moved.append(inst.get_listen()[1])
            except ValueError:
                continue
        if moved:
            try:
                self.save_all()
            except Exception as err:          # keep the old list: the move is retried next start
                self._log(f"⚠️ [Bridge] could not save the Bridge flags: {err}")
                return
            self._log(f"🌉 [Bridge] Options list moved to the Bridge flag: {', '.join(moved)}")
        settings_manager.set_setting(bridge.SETTING_PORTS, "")

    def _refresh_topology(self) -> None:
        """Measure the host IP in the background, then redraw the Overview line."""
        if getattr(self, "_topology_busy", False):
            return
        self._topology_busy = True
        self._topology_at = time.monotonic()

        def work():
            from vless2socks import bridge
            ip = ""
            try:
                ip = bridge.fetch_host_ip()
            except Exception:
                pass

            def done():
                self._topology_busy = False
                self._host_ip = ip or getattr(self, "_host_ip", "")
                self._host_ip_at = time.time()
                self.refresh_overview()
            try:
                self.after(0, done)
            except Exception:
                self._topology_busy = False
        threading.Thread(target=work, daemon=True, name="bridge-topology").start()

    def _topology_row(self) -> TopologyModel:
        """host_ip -> bridges -> vless2socks -> Vendor C, each stage with its state color."""
        host_ip = getattr(self, "_host_ip", "")
        shown = getattr(self, "_host_ip_shown", False)      # hidden by default, not saved (spec 15)
        if not host_ip:
            host_text = t("topo_checking")
        else:
            host_text = host_ip if shown else HOST_IP_MASK
        stages = [("🖥 host", host_text, C["text"])]

        bridges = self._bridge_nodes()
        up = [b for b in bridges if self._bridge_state(int(b.get_listen()[1])) == "up"]
        # On-Bridge nodes: their service chains (stage 2) count as "via bridge" (strict: never direct); the classic
        # ones (not moved yet) as before
        chained = [i for i in self.instances if i.has_onbridge_chain()]
        flagged = [i for i in self.instances if i.is_on_bridge() and not i.is_bridge_node() and i not in chained]
        via = [i for i in flagged if i.running and getattr(i, "_bridge_port", None) and not i._bridge_direct]
        direct = [i for i in flagged if i.running and getattr(i, "_bridge_direct", False)]
        value = f"{len(up)}/{len(self._bridge_ports())}"
        if flagged or chained:
            value += f" · {t('topo_bridge_via', n=len(via) + len(chained))}"
        if direct:
            value += f" · {t('topo_fallback_direct', n=len(direct))}"
        if not self._bridge_ports():
            color = C["muted"]
        elif not up:
            color = C["red"] if flagged or chained else C["muted"]
        else:
            color = C["yellow"] if direct or len(up) < len(self._bridge_ports()) else C["green"]
        stages.append(("🌉 Bridge", value, color))

        running = [i for i in self.instances if i.running]
        healthy = [i for i in running if i.healthy]
        stages.append(("vless2socks", f"{len(healthy)}/{len(running)}",
                       C["green"] if running and len(healthy) == len(running) else C["yellow"]))

        # a stage per mod section with "topology": its cards whose node runs, is healthy and reaches out
        for _m, data, _live, _at in self._mod_sections():
            topo = data["section"].get("topology")
            if not topo:
                continue
            cards = data["section"]["cards"]
            ok = 0
            for card in cards:
                node = self._node_by_port(card["node_port"])
                if (node is not None and node.running and node.healthy
                        and getattr(node, "_upstream_failures", 0) < SELF_RECOVERY_FAIL_THRESHOLD):
                    ok += 1
            color = C["muted"] if not cards else (C["green"] if ok == len(cards) else
                                                  (C["red"] if ok == 0 else C["yellow"]))
            stages.append((topo["label"], f"{ok}/{len(cards)}", color))

        note = ""
        if getattr(self, "_host_ip_at", 0):
            note = t("topo_checked", time=time.strftime("%H:%M", time.localtime(self._host_ip_at)))
        return TopologyModel(stages=stages, button=None, note=note,
                             eye=self._toggle_host_ip if host_ip else None, eye_open=shown)

    def _toggle_host_ip(self) -> None:
        """Eye next to the host IP: show it / hide it behind asterisks again (this GUI session only)."""
        self._host_ip_shown = not getattr(self, "_host_ip_shown", False)
        self.refresh_overview()

    def restart_proxies_throttled(self, instances: list) -> int:
        """Restart proxies START_CONCURRENCY at a time, Main/Reserve direct & donor nodes first, then
        System_Proxy nodes (Vendor C sets), so a network or mode switch never stalls Main/Reserve behind 30+ proxies."""
        prio = getattr(self, "_system_tun_prioritize_instances", None)
        if callable(prio):
            order = prio(instances)
        else:
            order = sorted(instances, key=lambda i: (not i.is_system_proxy(), instances.index(i)))
        pending = deque(order)
        lock = threading.Lock()
        state = {"active": 0}

        def launch_next():
            while True:
                with lock:
                    if state["active"] >= START_CONCURRENCY or not pending:
                        return
                    inst = pending.popleft()
                    if inst not in self.instances or inst.is_transitioning:
                        continue
                    state["active"] += 1
                done = {"v": False}

                def finish(*_args, d=done):
                    with lock:
                        if d["v"]:
                            return
                        d["v"] = True
                        state["active"] -= 1
                    self.after(START_SPACING_MS, launch_next)

                try:
                    inst.restart_async(callback=finish)
                except Exception as err:
                    self._log(f"⚠️ [Restart] {inst.get_display_name()}: {err}")
                if not inst.is_transitioning:
                    finish()
                else:
                    self.after(30000, finish)

        launch_next()
        return len(order)

    # ── Mods on the Overview (MODS_CONTRACT.md Stage 3, MODS_STAGE4_PLAN.md) ─────────────
    # The host knows mods only by manifest and IPC: node tags (label / badges / links / protected /
    # keep_fresh / menu per port), sections of cards (live, or cached + stale), card and section actions,
    # the node API (NODE_*), relayed IPC commands and events. Nothing here blocks the Tk thread on a mod:
    # every send_control / request_control / ensure_running runs in a background thread.
    MOD_REFRESH_DEBOUNCE_MS = 300
    MOD_CARDS_WATCH_MS = 5000
    MOD_CONTROL_TIMEOUT_S = 2.0
    MOD_SERVICE_START_MS = 1500        # service mods are started this long after the IPC server
    IPC_GUI_WAIT_S = 15.0              # node commands wait this long for the GUI thread ("gui busy")

    def _installed_mods(self) -> list:
        """Every installed (valid) mod, enabled or not: their caches, relays and backup files count."""
        mods = self.__dict__.get("_all_mods")
        if mods is None:
            try:
                mods = list(mod_host.discover(log=self._log))
            except Exception:
                mods = []
            self._all_mods = mods
        return mods

    def _installed_mod(self, mod_id: str):
        return next((m for m in self._installed_mods() if m.id == mod_id), None)

    def _node_tags_store(self) -> "mod_nodes.NodeTagsStore":
        store = self.__dict__.get("_node_tags")
        if store is None:
            store = mod_nodes.NodeTagsStore(mod_host.runtime_root(), log=self._log)
            try:
                store.load_cached([m.id for m in self._installed_mods()])
            except Exception as err:
                self._log(f"⚠️ [Mods] node tags cache: {err}")
            store = self.__dict__.setdefault("_node_tags", store)
        return store

    def _mod_cards_store(self) -> "mod_cards.CardsStore":
        store = self.__dict__.get("_mod_cards")
        if store is None:
            store = mod_cards.CardsStore(cache_root=mod_host.runtime_root(), log=self._log)
            try:
                store.load_cached([m.id for m in self._installed_mods()])
            except Exception as err:
                self._log(f"⚠️ [Mods] cards cache: {err}")
            store = self.__dict__.setdefault("_mod_cards", store)
        return store

    def _mod_is_live(self, mod_id: str) -> bool:
        """The mod pushed cards or node tags within LIVE_SECONDS (= it is running and talks to the host)."""
        try:
            return (self._mod_cards_store().live(mod_id) is not None) or self._node_tags_store().live(mod_id)
        except Exception:
            return False

    # ── node tags (MOD_NODE_TAGS) ──
    @staticmethod
    def _inst_port(inst) -> Optional[int]:
        try:
            return int(inst.get_listen()[1])
        except (ValueError, AttributeError, TypeError, IndexError):
            return None

    @staticmethod
    def _node_flags(inst) -> dict:
        """The node's flags a mod's ``default`` tag entry may depend on."""
        out = {}
        for key, method in (("system_proxy", "is_system_proxy"), ("work_proxy", "is_work_proxy"),
                            ("telegram_proxy", "is_telegram_proxy"), ("bridge", "is_bridge_node"),
                            ("on_bridge", "is_on_bridge")):
            try:
                out[key] = bool(getattr(inst, method)())
            except Exception:
                out[key] = False
        return out

    def _node_tags_for(self, inst) -> dict:
        """The mods' tags of this node merged (mod_nodes.NodeTagsStore.merged); empty for no port."""
        port = self._inst_port(inst)
        if port is not None:
            try:
                return self._node_tags_store().merged(port, self._node_flags(inst))
            except Exception:
                pass
        return {"label": "", "label_color": "text", "badges": [], "links": [], "menu": [], "protected": ""}

    def _node_lock_reason(self, inst) -> str:
        """Why the node's route may not change ('' = free): the first ``protected`` of the mods' node tags,
        live or cached (tags never expire) - e.g. a node pinned to a SystemProfile (SPEC I4)."""
        return self._node_tags_for(inst)["protected"]

    def _node_tag_label(self, inst) -> tuple:
        """(text, colour) of the node's line in its tab and on its card; ("", ...) when no mod labels it."""
        tags = self._node_tags_for(inst)
        return tags["label"], mod_cards.color(tags["label_color"], self._mod_palette())

    def _add_node_tag_menu(self, menu: tk.Menu, inst, x_root: int, y_root: int) -> None:
        """The mods' ``menu`` items of this node, after the flag checkbuttons of its card menu."""
        items = self._node_tags_for(inst)["menu"]
        if not items:
            return
        port = self._inst_port(inst)
        menu.add_separator()
        for mod_id, item in items:
            menu.add_command(label=item["text"], command=lambda m=mod_id, a=item["action"]:
                             self._node_tag_action(m, port, a, x_root, y_root))

    def _node_tag_action(self, mod_id: str, port, action: dict, x_root: int, y_root: int) -> None:
        """A node-menu item of a mod: kind "mod" gets [port, x_root, y_root] appended; kind "host" runs."""
        try:
            kind, name, args = mod_cards.check_action(action)
            if kind == "mod":
                self._mod_send_action(mod_id, None, name, args + [port, int(x_root), int(y_root)])
            else:
                self._mod_host_action(name, args)
        except Exception as err:
            self._log(f"⚠️ [Mods] {mod_id}: node menu action refused: {err}")

    def _ipc_mod_node_tags(self, args: list) -> str:
        """``MOD_NODE_TAGS <mod_id> <json>`` from the IPC thread: validated and stored here; a changed set
        redraws the Overview and the route locks of the tabs on the GUI thread."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if len(args) != 2:
            return reply(False, error="bad arguments")
        mod_id, raw = args
        if self._installed_mod(mod_id) is None:
            return reply(False, error="mod not installed")
        try:
            data = mod_nodes.parse(raw, mod_id)
        except mod_nodes.TagsError as err:
            self._mod_push_refused(mod_id, "MOD_NODE_TAGS", err)
            return reply(False, error=str(err))
        if self._node_tags_store().put(mod_id, data):
            self.after(0, self._on_node_tags_changed)
        self._mod_watch_start()
        return reply(True)

    def _on_node_tags_changed(self) -> None:
        self.refresh_overview()
        for inst in list(self.instances):
            try:
                inst.refresh_route_lock()
            except Exception:
                pass

    def _mod_push_refused(self, mod_id: str, what: str, err) -> None:
        """A refused push is logged once per distinct reason (a mod pushes every 15 s)."""
        seen = self.__dict__.setdefault("_mod_push_errors", {})
        text = str(err)
        if seen.get((mod_id, what)) != text:
            seen[(mod_id, what)] = text
            self._log(f"⚠️ [Mods] {mod_id}: {what} refused - {text}")

    # ── sections of cards (MOD_CARDS) ──
    def _ipc_mod_cards(self, args: list) -> str:
        """``MOD_CARDS <mod_id> <json>`` from the IPC thread: validated and stored here (not on the GUI thread);
        a changed push redraws the Overview on the GUI thread."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if len(args) != 2:
            return reply(False, error="bad arguments")
        mod_id, raw = args
        if self._installed_mod(mod_id) is None:
            return reply(False, error="mod not installed")
        try:
            data = mod_cards.parse(raw, mod_id)
        except mod_cards.CardsError as err:
            self._mod_push_refused(mod_id, "MOD_CARDS", err)
            return reply(False, error=str(err))
        if self._mod_cards_store().put(mod_id, data):
            self.refresh_overview()                   # thread-safe: queued to the GUI thread
        self._mod_watch_start()
        return reply(True)

    def _mod_watch_start(self) -> None:
        if not getattr(self, "_mod_watch_pending", False):
            self._mod_watch_pending = True
            try:
                self.after(self.MOD_CARDS_WATCH_MS, self._mod_watch)
            except Exception:
                self._mod_watch_pending = False

    def _mod_watch(self) -> None:
        """GUI thread, every few seconds while a mod is live: a section whose liveness changed since it was
        drawn (live -> stale, stale -> live) is redrawn; the watch stops when no mod is live."""
        store = self._mod_cards_store()
        shown = dict(getattr(self, "_mod_live_shown", None) or {})
        if any((store.live(mod_id) is not None) != was for mod_id, was in shown.items()):
            self.refresh_overview()
        if any(self._mod_is_live(m.id) for m in self._installed_mods()):
            try:
                self.after(self.MOD_CARDS_WATCH_MS, self._mod_watch)
                return
            except Exception:
                pass
        self._mod_watch_pending = False

    def _mod_section_data(self, m):
        """(push, live, saved_at) of the mod's section: its live push, else the cached one; None when none."""
        store = self._mod_cards_store()
        live = store.live(m.id)
        cached = store.cached(m.id)
        if live is not None:
            return live, True, cached[1] if cached else time.time()
        if cached is None:
            return None
        return cached[0], False, cached[1]

    def _mod_sections(self, key: Optional[str] = None) -> list:
        """[(manifest, push, live, saved_at)] of the installed mods that have a section (live or cached), by
        id; only the sections with ``key`` when given."""
        out = []
        for m in self._installed_mods():
            try:
                found = self._mod_section_data(m)
            except Exception:
                found = None
            if found is None:
                continue
            data, live, at = found
            if key is not None and data["section"]["key"] != key:
                continue
            out.append((m, data, live, at))
        return out

    def _mod_section_count(self, key: str) -> int:
        """Cards of the mods' sections with this key (the count of a system category tab)."""
        return sum(len(d["section"]["cards"]) for _m, d, _l, _a in self._mod_sections(key))

    def _mod_section_rows(self, first: bool, standalone: bool, key: Optional[str] = None) -> list:
        """The mods' sections (header, hints, cards in the mod's order); ``standalone``: the section's own
        tab (the empty-list hint is shown; nothing at all -> "no mods")."""
        rows: list = []
        for m, data, live, at in self._mod_sections(key):
            try:
                rows.extend(self._mod_rows(m, data, live, at, first and not rows, standalone))
            except Exception as err:          # a bad push must never break the Overview
                self._log(f"⚠️ [Mods] {m.id}: section not drawn ({err})")
        if standalone and not rows:
            rows.append(HintModel(t("mods_none")))
        return rows

    def _mod_rows(self, m, data: dict, live: bool, saved_at: float, first: bool, standalone: bool) -> list:
        sec = data["section"]
        mod_id = m.id
        name = m.title(get_current_language())
        enabled = mod_host.is_enabled(m)
        actions = []
        if not live and enabled:
            actions.append(OverviewButton(t("mod_start"), lambda mid=mod_id: self.open_mod(mid), bg=MAC["control"],
                                          fg=MAC["start_fg"], bold=True, name="mod_start", short="▶"))
        head = sec["button"]
        rows: list = [HeaderModel(
            key=sec["key"], icon=sec["icon"], name=sec["name"], count_text=sec["count_text"], first=first,
            select_button=self._mod_button(mod_id, None, head) if head else None, actions=actions,
        )]
        if not live:
            when = time.strftime("%H:%M", time.localtime(saved_at)) if saved_at else "--:--"
            rows.append(HintModel(t("mod_stale_hint", name=name, time=when) if enabled
                                  else t("mod_disabled", name=name)))
        if sec["hint"] and (standalone or sec["cards"] or sec["hint_always"]):
            rows.append(HintModel(sec["hint"]))
        index = self.__dict__.setdefault("_mod_card_index", {})
        visible = []
        for card in sec["cards"]:
            model = self._mod_card_model(mod_id, card)
            index[model.key] = (mod_id, card)
            if card["select"] is not None:
                visible.append(card["select"])
            rows.append(model)
        self.__dict__.setdefault("_mod_visible_keys", {})[mod_id] = visible
        self.__dict__.setdefault("_mod_live_shown", {})[mod_id] = live
        return rows

    def _mod_card_key(self, mod_id: str, key: str):
        """Overview key of a mod card - always ("mod", mod_id, key)."""
        return ("mod", mod_id, key)

    def _mod_palette(self) -> dict:
        """Semantic badge colors of the mods -> this app's palette (C)."""
        return {name: C.get(name, C["text"]) for name in mod_cards.COLORS}

    def _mod_button(self, mod_id: str, card_key, b: dict) -> OverviewButton:
        accent = b["style"] == "accent"
        act = b["action"]
        return OverviewButton(
            b["text"], (lambda a=act: self._mod_card_action(mod_id, card_key, a)) if act else None,
            bg=MAC["control"], fg="#64a8ff" if accent else MAC["label"], bold=accent, name=b["name"],
            short=b["short"] or "", enabled=bool(b["enabled"] and act),
        )

    def _mod_card_model(self, mod_id: str, card: dict) -> CardModel:
        """A mod card -> CardModel: the profile part from the mod, the node part live from ``node_port``."""
        ck = card["key"]
        palette = self._mod_palette()
        badges, edits, clicks = [], {}, {}
        for i, b in enumerate(card["badges"]):
            badges.append((b["text"], mod_cards.color(b["color"], palette)))
            if b["edit"]:
                edits[i] = (b["edit"]["value"], lambda text, blur, e=b["edit"]:
                            self._mod_badge_edit(mod_id, ck, e, text, blur))
            if b["action"]:
                clicks[i] = lambda a=b["action"]: self._mod_card_action(mod_id, ck, a)
        checked = on_check = None
        select = card["select"]
        if select is not None and getattr(self, "_selection_mode", False):
            checked = select in (getattr(self, "_selected_mod", None) or {}).get(mod_id, set())
            on_check = lambda value, s=select: self._on_mod_selected(mod_id, s, value)
        order, rename = card["order_action"], card["rename_action"]
        return CardModel(
            key=self._mod_card_key(mod_id, ck),
            order_text=card["order_text"],
            on_order=(lambda a=order: self._mod_card_action(mod_id, ck, a)) if order else None,
            name=card["name"],
            on_rename=(lambda a=rename: self._mod_card_action(mod_id, ck, a)) if rename else None,
            **self._node_card_part(card["node_port"], card["node_label"], card["no_node_text"]),
            badges=badges,
            badge_edits=edits,
            badge_clicks=clicks,
            buttons=[self._mod_button(mod_id, ck, b) for b in card["buttons"]],
            checked=checked,
            on_check=on_check,
        )

    def _mod_card_keys_for(self, inst) -> list:
        """Overview keys of the mod cards on screen that draw this node (its state is their dot / node line)."""
        port = self._inst_port(inst)
        if port is None:
            return []
        return [k for k, (_m, card) in (getattr(self, "_mod_card_index", None) or {}).items()
                if card["node_port"] == port]

    def _mod_card_models_for(self, inst) -> list:
        """Fresh models of the mod cards on screen that draw this node."""
        index = getattr(self, "_mod_card_index", None) or {}
        return [self._mod_card_model(index[k][0], index[k][1]) for k in self._mod_card_keys_for(inst)]

    def _mod_badge_edit(self, mod_id: str, card_key, edit: dict, text: str, from_blur: bool) -> bool:
        """Inline edit of a mod badge: the host ends the edit (True) after the optional check; the result comes
        with the mod's next push. ``validate: "ip"``: empty or an IP address - else on Enter an error and the
        editor stays (False), on blur the edit is cancelled."""
        text = (text or "").strip()
        if text == (edit.get("value") or "").strip():
            return True
        if edit.get("validate") == "ip" and text:
            try:
                ipaddress.ip_address(text)
            except ValueError:
                if from_blur:
                    return True
                messagebox.showerror("vless2socks", t("sp_err_bad_ip"), parent=self)
                return False
        self._mod_card_action(mod_id, card_key, edit["action"], extra_text=text)
        return True

    def _mod_card_action(self, mod_id: str, card_key, action: Optional[dict], extra_text: Optional[str] = None,
                         pointer: Optional[tuple] = None):
        """A click / inline edit / right click on a mod card. kind "host": a whitelisted host command
        (mod_cards.HOST_COMMANDS); kind "mod": ``ACTION <json>`` to the mod in the background (started when
        it does not answer). ``extra_text``: the text of an inline edit, ``pointer``: (x_root, y_root) of a
        right click - both appended to args. Errors are logged, never raised into Tk; returns True."""
        try:
            kind, name, args = mod_cards.check_action(action)
            if extra_text is not None:
                args = args + [extra_text]
            if kind == "mod":
                if pointer is not None:
                    args = args + [int(pointer[0]), int(pointer[1])]
                self._mod_send_action(mod_id, card_key, name, args)
                return True
            self._mod_host_action(name, args)
        except Exception as err:
            self._log(f"⚠️ [Mods] {mod_id}: card {card_key} action refused: {err}")
        return True

    def _mod_section_action(self, mod_id: str, action: Optional[dict], keys: list) -> None:
        """A section-level action (bulk button, drop of a card): kind "mod" gets the card keys appended."""
        try:
            kind, name, args = mod_cards.check_action(action)
            if kind == "mod":
                self._mod_send_action(mod_id, None, name, args + [str(k) for k in keys])
            else:
                self._mod_host_action(name, args)
        except Exception as err:
            self._log(f"⚠️ [Mods] {mod_id}: section action refused: {err}")

    def _mod_host_action(self, cmd: str, args: list):
        """kind "host" of a mod: node.copy_ip / node.bridge_setup / node.show [port], view.section [key]."""
        if cmd in ("node.copy_ip", "node.bridge_setup", "node.show"):
            node = self._node_by_port(int(args[0]))
            if node is None:
                raise ValueError(f"no node on port {args[0]}")
            if cmd == "node.copy_ip":
                return self.copy_proxy_ip(node)
            if cmd == "node.bridge_setup":
                return self.open_bridge_setup(node)
            return self._show_node(node)
        if cmd == "view.section":
            return self._show_section(str(args[0]))
        raise ValueError(f"unknown host command {cmd!r}")

    def _show_node(self, node) -> None:
        """The node's tab in "Proxies" (main window raised by the caller when needed)."""
        if node in self.instances:
            self._jump_to_instance(self.instances.index(node))

    def _show_section(self, key: str) -> None:
        """The Overview with the tab of the system category / group ``key``."""
        try:
            self.nav_notebook.select(self.overview_frame)
        except Exception:
            pass
        self.set_overview_view_mode(proxy_groups.group_view_mode(key))

    @staticmethod
    def _allow_foreground() -> None:
        """Let the mod's process bring its popup to the front (Windows: AllowSetForegroundWindow(ASFW_ANY))."""
        if sys.platform != "win32":
            return
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass

    def _mod_send_action(self, mod_id: str, card_key, action_id: str, args: list) -> None:
        """``ACTION {"card", "id", "args"}`` to the mod - in the background, the mod started when needed."""
        self._allow_foreground()
        line = "ACTION " + json.dumps({"card": card_key, "id": action_id, "args": args}, ensure_ascii=False)
        self._mod_deliver(mod_id, line, start=True)

    def _mod_deliver(self, mod_id: str, line: str, start: bool = False) -> None:
        """One line to a mod's control port in a background thread. ``start``: a mod that does not answer is
        started (mod_host.ensure_running) and gets the line then; a disabled mod gets nothing."""
        m = self._installed_mod(mod_id)
        verb = line.split(" ", 1)[0]
        if m is None:
            self._log(f"⚠️ [Mods] {mod_id}: {verb} - {t('mod_not_installed')}")
            return
        name = m.title(get_current_language())
        if start and not mod_host.is_enabled(m):
            text = t("mod_disabled", name=name)
            self._log(f"🎛 [Mods] {mod_id}: {verb} - {text}")
            self._tray_notify(text)
            return
        timeout = self.MOD_CONTROL_TIMEOUT_S

        def run():
            try:
                # PING and start first, the line last and once: no answer to the line does not mean it was not
                # received, so it is never sent again (a repeated create / bulk_delete would do the work twice)
                if start and mod_host.send_control(m, "PING", timeout=timeout) != "OK" and not mod_host.ensure_running(m):
                    text = t("mod_not_answering", name=name)
                    self._log(f"⚠️ [Mods] {mod_id}: {verb} - {text}")
                    self._tray_notify(text)
                    return
                if mod_host.send_control(m, line, timeout=timeout) is None:
                    self._log(f"⚠️ [Mods] {mod_id}: {verb} - no answer, not sent again")
            except Exception as err:
                self._log(f"⚠️ [Mods] {mod_id}: {verb}: {err}")
        threading.Thread(target=run, name=f"ModControl-{mod_id}", daemon=True).start()

    def _mod_broadcast(self, line: str) -> None:
        """One line (REFRESH, EVENT ...) to every installed mod that is live (running and pushing) - in the
        background; nothing is started, failures are ignored."""
        mods = [m for m in self._installed_mods() if m.control_port and self._mod_is_live(m.id)]
        if not mods:
            return
        timeout = self.MOD_CONTROL_TIMEOUT_S

        def run():
            for m in mods:
                try:
                    mod_host.send_control(m, line, timeout=timeout)
                except Exception:
                    pass
        threading.Thread(target=run, name="ModBroadcast", daemon=True).start()

    def _mod_event(self, name: str, payload: dict) -> None:
        """Host -> mods: ``EVENT <name> <json>`` (backup_restored, services_restarted)."""
        self._mod_broadcast(f"EVENT {name} {json.dumps(payload, ensure_ascii=False)}")

    def _mod_notify_refresh(self) -> None:
        """REFRESH to the live mods (they re-read their data and push); calls within MOD_REFRESH_DEBOUNCE_MS
        are sent once."""
        if getattr(self, "_mod_refresh_pending", False):
            return
        self._mod_refresh_pending = True

        def fire():
            self._mod_refresh_pending = False
            self._mod_broadcast("REFRESH")
        try:
            self.after(self.MOD_REFRESH_DEBOUNCE_MS, fire)
        except Exception:
            self._mod_refresh_pending = False

    def _refresh_views(self) -> None:
        """Redraw everything the mods' data shows (Overview, route locks) and ask the live mods to push."""
        self._style_sort_default_btn()           # a mod may have switched ⇅ (shared setting, SPEC 22)
        self.refresh_overview()
        self._mod_notify_refresh()
        for inst in self.instances:
            try:
                inst.refresh_route_lock()
            except Exception:
                pass
        if getattr(self, "_system_tun_running", False):
            try:
                self._system_tun_tick()
            except Exception:
                pass

    # ── selection of mod cards (section bulk_actions) ──
    def _on_mod_selected(self, mod_id: str, key: str, selected: bool) -> None:
        sel = self.__dict__.setdefault("_selected_mod", {})
        keys = sel.setdefault(mod_id, set())
        if selected:
            keys.add(key)
        else:
            keys.discard(key)
        if not keys:
            sel.pop(mod_id, None)
        self._sync_selection_ui()

    def selected_mod_keys(self, mod_id: str) -> list:
        """Checked card ids ("select") of a mod in display order."""
        chosen = (getattr(self, "_selected_mod", None) or {}).get(mod_id, set())
        order = (getattr(self, "_mod_visible_keys", None) or {}).get(mod_id, [])
        return [k for k in order if k in chosen] + sorted(chosen - set(order))

    def _mod_bulk_buttons(self) -> list:
        """[(mod_id, bulk BUTTON, checked count)] for the selection bar: a section's bulk actions are shown
        while at least one of its cards is checked (enabled from ``min_selected``)."""
        out = []
        selected = getattr(self, "_selected_mod", None) or {}
        for m, data, _live, _at in self._mod_sections():
            n = len(selected.get(m.id, ()))
            if n:
                out.extend((m.id, b, n) for b in data["section"].get("bulk_actions") or [])
        return out

    def _sync_mod_bulk_buttons(self) -> None:
        frame = getattr(self, "mod_bulk_frame", None)
        if frame is None or not frame.winfo_exists():
            return
        wanted = self._mod_bulk_buttons()
        sig = [(mid, b["name"], b["text"], bool(b["enabled"] and n >= b["min_selected"])) for mid, b, n in wanted]
        if sig == getattr(self, "_mod_bulk_sig", None):
            return
        self._mod_bulk_sig = sig
        for w in frame.winfo_children():
            w.destroy()
        self.mod_bulk_btns = {}
        for (mid, b, n), (_m, _n, _t, enabled) in zip(wanted, sig):
            btn = MacButton(frame, text=b["text"], variant="violet" if b["style"] == "accent" else "secondary",
                            command=lambda m=mid, a=b["action"]: self._mod_section_action(m, a, self.selected_mod_keys(m)))
            btn.config(state=tk.NORMAL if enabled else tk.DISABLED)
            btn.pack(side=tk.LEFT, padx=(0, 6))
            self.mod_bulk_btns[(mid, b["name"] or b["text"])] = btn

    # ── host IPC: node API, relay, services (MODS_STAGE4_PLAN.md 5.0) ──
    def _ipc_on_gui(self, fn) -> str:
        """Run fn() on the GUI thread and wait for its one-line reply (IPC threads only)."""
        done = threading.Event()
        box: dict = {}

        def run():
            try:
                box["reply"] = fn()
            except Exception as err:
                box["reply"] = json.dumps({"ok": False, "error": str(err)}, ensure_ascii=False)
            finally:
                done.set()

        self.after(0, run)
        if not done.wait(self.IPC_GUI_WAIT_S):
            return json.dumps({"ok": False, "error": "gui busy"})
        return box["reply"]

    def _node_dict(self, inst, wss: Optional[list] = None, known_groups: Optional[set] = None) -> dict:
        """NODE of the node API: what a mod needs to pin, show and check a node (+ the IP part of the tab).
        18.11.2026: NODE_LIST passes the WorkSpaces and the group ids read once for all nodes (were read per node)."""
        if wss is None:
            wss = workspaces.load()
        listen = str(inst.cfg.get("listen", ""))
        geo = inst.geo_info or {}
        out = {
            "sid": inst.cfg.get("sid", ""), "port": self._inst_port(inst), "listen": listen,
            "name": inst.get_display_name(), "order": inst.get_order(), "running": bool(inst.running),
            "healthy": bool(inst.healthy), "transitioning": bool(inst.is_transitioning),
            "system_proxy": inst.is_system_proxy(), "work_proxy": inst.is_work_proxy(),
            "telegram_proxy": inst.is_telegram_proxy(), "bridge": inst.is_bridge_node(),
            "bridge_node": inst.is_bridge_node(), "on_bridge": inst.is_on_bridge(),
            "ip": geo.get("ip", ""), "country": geo.get("country", ""), "flag": geo.get("flag", ""),
            # mod "Приложения" filters its proxy pickers by these: the type of the link, the groups and the
            # WorkSpaces the proxy is in (directly or through a group, exclusions honoured - workspaces.contains)
            "proto": apps_model.proto_of_url(inst.cfg.get("url")),
            # I3 by server (10.11.2026): a hash of the server host:port, never the link itself
            "server_key": _node_server_key(inst.cfg.get("url")),
            # copies of AmneziaWG (11.11.2026): a short hash of the WireGuard / AmneziaWG private key, never the key
            "key_hash": _node_key_hash(inst.cfg.get("url")),
            "groups": inst.get_group_ids(known_groups),
            "workspaces": [w["id"] for w in wss if workspaces.contains(w, inst.cfg)],
            "awg_engine": str(inst.cfg.get("awg_engine") or ""),
            "awg_active_engine": str(getattr(inst, "awg_active_engine", "") or ""),
        }
        # the IP part (ip_shown, ip_at, ip_confirmed; for On-Bridge nodes "on_bridge" and the "bridge" part)
        out.update(self._ipc_ip_fields(inst))
        # exit node of a chain (MODS_CONTRACT.md "Exit node"): the chain, its bridge port and user name
        cb = inst.chain_bridge()
        out["chain_bridge"] = dict(cb, name=chain_name_of(cb["chain"])) if cb else None
        # On-Bridge via the node's own service chain (stage 2): its chain id, or null
        ob = inst.onbridge_chain()
        out["onbridge_chain"] = ob.get("id") if ob else None
        # reserved exit of a chain (MODS_CONTRACT.md "Fastest favorites with reserved exits"): the chain and its name
        res = inst.chain_reserve()
        out["reserved"] = {"chain": res["chain"], "name": chain_reserve_name(res)} if res else None
        return out

    def _ipc_node_list(self) -> str:
        """NODE_LIST reply (on the GUI thread). 18.11.2026 (CPU of the GUI, py-spy: NODE_LIST ~50% of the process):
        settings.json is stat-ed once for the whole reply (settings_manager.read_scope - it was stat-ed ~6 times per
        node), the WorkSpaces and the group ids are read once for all nodes. The reply is the same: a write of this
        process inside the reply is still seen at once, a write of another process - by the next poll."""
        with settings_manager.read_scope():
            wss = workspaces.load()
            known = {g["id"] for g in proxy_groups.load_groups()}
            nodes = [self._node_dict(i, wss, known) for i in list(self.instances)]
        return json.dumps({"ok": True, "nodes": nodes}, ensure_ascii=False)

    def _ipc_node_command(self, name: str, args: list) -> str:
        """NODE_* / SERVICES_RESTART from the IPC thread; the work runs on the GUI thread."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if name == "NODE_LIST":
            return self._ipc_on_gui(self._ipc_node_list)
        if name == "SERVICES_RESTART":
            which = args[0].lower() if args else ""
            if len(args) != 1 or which not in ("wsl", "work", "system", "telegram"):
                return reply(False, error="bad arguments")
            return self._ipc_on_gui(lambda: self._ipc_services_restart(which))
        if name == "NODE_CONF":
            if len(args) != 1:
                return reply(False, error="bad arguments")
            return self._ipc_on_gui(lambda: self._ipc_node_conf(args[0]))
        try:
            port = int(args[0])
            if name == "NODE_CHECK_IP" and len(args) > 1 and args[1].lower() != "bridge":
                raise ValueError(args[1])
        except (IndexError, ValueError):
            return reply(False, error="bad arguments")
        bridge = name == "NODE_CHECK_IP" and len(args) > 1

        def run():
            node = self._node_by_port(port)
            if node is None:
                return reply(False, error="no such node", port=port)
            if name == "NODE_CHECK_IP":
                if not node.running:
                    return reply(False, error="node stopped")
                if bridge and not shows_bridge(node):
                    return reply(False, error="node is not On-Bridge")
                self._check_ip_many([node], with_bridge=bridge)
                return reply(True)
            if name == "NODE_SHOW":
                self._do_show()
                self._show_node(node)
                return reply(True)
            if name == "NODE_BRIDGE_SETUP":
                self._do_show()
                self.open_bridge_setup(node)
                return reply(True)
            if name in ("NODE_START", "NODE_RESTART") and node.is_reserved():
                return reply(False, error=node.reserve_reason(), port=port)
            if name == "NODE_START":
                if not node.running and not node.is_transitioning:
                    node.start_async()
            elif name == "NODE_STOP":                        # allowed for a protected node too
                if node.running and not node.is_transitioning:
                    node.stop_async()
            elif name == "NODE_RESTART":
                if not node.is_transitioning:
                    node.restart_async()
            else:
                return reply(False, error="unknown command")
            return reply(True, running=bool(node.running))
        return self._ipc_on_gui(run)

    def _ipc_node_conf(self, sid: str) -> str:
        """NODE_CONF <Proxy-n> (mod "Цепочки", MODS_CONTRACT.md "Mod chains", Host): the proxy link of a node by its
        service name, exactly one; the chains mod dials hops 2..N from it. The link holds secrets: never logged."""
        found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
        if len(found) != 1:
            return json.dumps({"ok": False, "error": "no such node" if not found else "sid is not unique",
                               "sid": sid}, ensure_ascii=False)
        node = found[0]
        url = str(node.cfg.get("url") or "")
        return json.dumps({"ok": True, "sid": sid, "name": node.get_display_name(),
                           "proto": apps_model.proto_of_url(url), "url": url}, ensure_ascii=False)

    def _ipc_services_restart(self, which: str) -> str:
        if getattr(self, "_restart_services_busy", False):
            return json.dumps({"ok": False, "error": "restart in progress"})
        self.execute_restart_services(only=which)
        return json.dumps({"ok": True, "started": True})

    def _relay_table(self) -> dict:
        """Host IPC name -> installed mod that answers it (manifest ``ipc_commands``)."""
        table = self.__dict__.get("_mod_relay")
        if table is None:
            try:
                table = mod_host.relay_table(self._installed_mods(), log=self._log)
            except Exception:
                table = {}
            self._mod_relay = table
        return table

    def _ipc_on_other(self, name: str, line: str) -> Optional[str]:
        """IPC thread: a command the host does not know - relayed as ``IPC <line>`` to the mod that lists it
        (up to 30 s; the mod may call back NODE_LIST meanwhile - the GUI thread is free). None (= UNKNOWN)
        when no mod lists it or the mod does not answer: callers then fall back to the files (nothing is
        started for a relayed command)."""
        m = self._relay_table().get(name)
        if m is None:
            return None
        return mod_host.request_control(m, "IPC " + line, 30.0)

    # ── Proxy Groups ──────────────────────────────────────────
    def _style_view_mode_buttons(self):
        """Reflect the current view: the segmented control shows List / By groups, or
        nothing when a group tab is the view; the active tab chip is highlighted."""
        seg = getattr(self, "view_segmented", None)
        if seg is not None:
            try:
                in_tab = proxy_groups.group_id_of_view(self.overview_view_mode) is not None
                seg.set_value("" if in_tab else self.overview_view_mode)
            except tk.TclError:
                pass
        for gid, chip in getattr(self, "_group_tab_widgets", {}).items():
            try:
                chip.set_active(self.overview_view_mode == proxy_groups.group_view_mode(gid))
            except tk.TclError:
                pass

    # ── Sort toggle (ordering.py, SYSTEM_PROFILE_SPEC.md 22) ──
    def _sort_default(self) -> bool:
        return ordering.is_default(settings_manager.get_setting)

    def _style_sort_default_btn(self) -> None:
        btn = getattr(self, "sort_default_btn", None)
        if btn is None:
            return
        on = self._sort_default()
        try:
            btn.configure(bg=C["hover"] if on else MAC["control"], fg=C["blue"] if on else C["muted"])
        except tk.TclError:
            pass

    def _overview_ordered(self, insts) -> list:
        """Proxies in the order their cards are shown (SPEC 22): by #order when "sort by default" is on,
        else by cfg "dnd_pos" (never-dragged ones by #order)."""
        default = self._sort_default()

        def key(inst):
            pos = inst.cfg.get("dnd_pos")
            try:
                pos = None if pos is None else float(pos)
            except (TypeError, ValueError):
                pos = None
            return ordering.sort_key(pos, inst.get_order(), default, inst.global_id)
        return sorted(insts, key=key)

    def on_card_reorder(self, keys: list) -> None:
        """A card dropped in a new place of its section (overview_view drag and drop, SPEC 22).
        keys: that section's card keys in the new order. A mod's section -> its ``reorder_action`` with the
        card keys in the new order (the mod saves them; none: the drop is undone), proxies -> cfg "dnd_pos"
        (instances.json) for every proxy so the whole view stays as shown.
        A drop while "sort by default" is on turns it off: the order shown is the user's from now on."""
        if not keys:
            return
        if self._sort_default():
            settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, False)
            self._style_sort_default_btn()
        view = getattr(self, "overview_view", None)
        shown = [r.key for r in (view.rows if view is not None else []) if isinstance(r, CardModel)]
        if isinstance(keys[0], tuple) and keys[0][:1] == ("mod",):
            mod_id = keys[0][1]
            found = next((d for m, d, _l, _a in self._mod_sections() if m.id == mod_id), None)
            action = found["section"].get("reorder_action") if found else None
            if action is None:
                self.refresh_overview()                   # the mod does not take an order: back as it was
                return
            card_keys = [k[2] for k in keys if isinstance(k, tuple) and k[:2] == ("mod", mod_id)]
            self._mod_section_action(mod_id, action, card_keys)
            self._log(f"🎛 [Mods] {mod_id}: " + t("dnd_saved_log"))
            return
        proxies = [k for k in shown if not isinstance(k, tuple)]
        keys = list(keys)
        base = getattr(self, "_overview_base_order", None)
        if base is not None and ordering.is_running_first(settings_manager.get_setting):
            # running-first view: save the drop in the user's order (running first is not stored in dnd_pos)
            run = getattr(self, "_overview_run_shown", None) or {}
            keys = ordering.drop_order(keys, base, lambda i: run.get(i, False))
            proxies = list(base)
        # proxies of other WorkSpaces / views keep their order after the shown ones
        proxies += [i for i in self._overview_ordered(self.instances) if i not in proxies]
        for inst, pos in ordering.reorder(proxies, keys).items():
            inst.cfg["dnd_pos"] = pos
        self.save_all()
        self._log("📦 " + t("dnd_saved_log"))
        self.refresh_overview()

    def toggle_sort_default(self) -> None:
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, not self._sort_default())
        self._style_sort_default_btn()
        self.refresh_overview()

    # ── Overview filter (overview_filter.py): one menu of types, groups and favorites sets ──
    def _overview_filtered(self, pool, groups, member_ids) -> list:
        """The render pool narrowed by the header filter and ordered by type when asked; the favorites sets are
        read once per render and only while a set is the filter."""
        ref, by_type = overview_filter.load()
        sets = overview_filter.load_sets() if ref.startswith(overview_filter.SET) else []
        out = overview_filter.apply(pool, ref, by_type, groups, sets, member_ids.get)
        self._overview_filter_shown = (overview_filter.resolve(ref, groups, sets), len(out), by_type)
        self._style_overview_filter_btn()
        # running proxies above the others (default on): the first key, the order above stays inside each part;
        # the groups view keeps it inside every group (proxy_groups.partition keeps the pool order)
        self._overview_run_shown = {inst: bool(getattr(inst, "running", False)) for inst in out}
        self._overview_base_order = out
        if ordering.is_running_first(settings_manager.get_setting):
            out = ordering.running_first(out, self._overview_run_shown.get)
        return out

    def _style_overview_filter_btn(self) -> None:
        btn = getattr(self, "overview_filter_btn", None)
        if btn is None:
            return
        shown = getattr(self, "_overview_filter_shown", None)
        target, n, by_type = shown if shown else (None, 0, overview_filter.load()[1])
        if target is None:
            text = t("ovf_btn_all")
        else:
            name = target["name"] or t("ovf_other")
            text = t("ovf_btn", icon=target["icon"], name=name, n=n)
        on = target is not None or by_type
        try:
            btn.configure(text=text + (" ⇣" if by_type else ""), bg=C["hover"] if on else MAC["control"],
                          fg=C["blue"] if on else C["muted"])
        except tk.TclError:
            pass

    def open_overview_filter_menu(self) -> None:
        """Popup under the filter button: All, types, groups, favorites sets (with counts) and "sort by type"."""
        ref, by_type = overview_filter.load()
        groups = proxy_groups.load_groups()
        opts = overview_filter.options(self.instances, groups, overview_filter.load_sets())
        menu = tk.Menu(self, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["text"])
        heads = {"type": "ovf_types", "group": "ovf_groups", "set": "ovf_sets"}
        section = "all"
        for o in opts:
            if o["section"] != section:
                section = o["section"]
                menu.add_separator()
                menu.add_command(label=t(heads[section]), state=tk.DISABLED)
            label = t("ovf_all", n=o["count"]) if section == "all" else \
                t("ovf_item", icon=o["icon"], name=o["name"] or t("ovf_other"), n=o["count"])
            menu.add_command(label=("✓ " if o["ref"] == ref else "    ") + label,
                             command=lambda r=o["ref"]: self.set_overview_filter(r))
        for sec, empty in (("group", "ovf_none_groups"), ("set", "ovf_none_sets")):
            if not any(o["section"] == sec for o in opts):
                menu.add_separator()
                menu.add_command(label=t(heads[sec]) + ": " + t(empty), state=tk.DISABLED)
        menu.add_separator()
        menu.add_command(label=("✓ " if by_type else "    ") + t("ovf_sort_type"),
                         command=lambda: self.set_overview_filter(None, not by_type))
        run_first = ordering.is_running_first(settings_manager.get_setting)
        menu.add_command(label=("✓ " if run_first else "    ") + t("ovf_running_first"),
                         command=lambda: (settings_manager.set_setting(ordering.RUNNING_FIRST_KEY, not run_first),
                                          self._render_overview(reset_scroll=True)))
        btn = getattr(self, "overview_filter_btn", None)
        try:
            x, y = (btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height()) if btn is not None \
                else self.winfo_pointerxy()
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()

    def set_overview_filter(self, ref=None, by_type=None) -> None:
        """Store the Overview filter (None keeps that part) and redraw; survives a restart (settings.json)."""
        cur_ref, cur_by_type = overview_filter.load()
        overview_filter.save(cur_ref if ref is None else ref, cur_by_type if by_type is None else by_type)
        self._render_overview(reset_scroll=True)

    def set_overview_view_mode(self, mode: str):
        if mode == getattr(self, "overview_view_mode", None):
            return
        self.overview_view_mode = mode
        proxy_groups.set_view_mode(mode)
        self._style_view_mode_buttons()
        self._render_overview(reset_scroll=True)
        if hasattr(self, "_update_header_stats"):
            self._update_header_stats()          # "Tabs | Active" follow the open WorkSpace (17)

    # ── Watcher ───────────────────────────────────────────────
    def watcher_allows(self, inst) -> bool:
        """May this proxy be started / revived automatically? Never a node reserved by a chain."""
        if node_reserved(inst):
            return False
        return bool(self.watcher_enabled) and proxy_watcher.is_watched(inst, self.watcher_targets)

    def watcher_initial_start(self):
        """Program start: start only the watched proxies (nothing when the Watcher is off)."""
        if not self.watcher_enabled:
            self._log("👁 [Watcher] Off: no proxies are started automatically.")
        else:
            if auto_rotation.is_enabled():
                # Auto-Rotation: the persisted set (or, with none yet, the best N + M by the health ranking) is
                # filled now, so the start below brings up only it and the always-watched ones - never the
                # whole WorkSpace and not empty until the first rotation tick
                try:
                    plan = auto_rotation.prime(self.instances, proxy_watcher.get_scope(), proxy_watcher.scope_ws(),
                                               exclude=node_reserved)
                    if plan.start or plan.promote:
                        self._log(f"⟳ [Auto-Rotation] Startup set: {len(auto_rotation.state().active(proxy_watcher.get_scope()))} "
                                  f"proxy(ies) ({auto_rotation.get_count('vless')} VLESS + "
                                  f"{auto_rotation.get_count('awg')} AmneziaWG).")
                except Exception as err:
                    self._log(f"⚠️ [Auto-Rotation] {err}")
            to_start = proxy_watcher.startup_set(self.instances, self.watcher_targets)
            if auto_rotation.is_enabled():
                # extra startup reserve beyond the model (settings "startup_extra_reserve", 16.11.2026): the next
                # best candidates of the rotation ranking, a warm standby (not members: not revived, not stopped)
                try:
                    extra = auto_rotation.startup_extras(self.instances, proxy_watcher.get_scope(),
                                                         proxy_watcher.scope_ws(), exclude=node_reserved)
                    by_sid = {auto_rotation.member_id(i): i for i in self.instances}
                    add = [by_sid[s] for s in extra if s in by_sid and by_sid[s] not in to_start]
                    if add:
                        to_start = list(to_start) + add
                        self._log(f"⟳ [Auto-Rotation] Startup reserve beyond the model: {len(add)} proxy(ies) ("
                                  + ", ".join(i.get_display_name() for i in add) + ").")
                except Exception as err:
                    self._log(f"⚠️ [Auto-Rotation] startup reserve: {err}")
            # the nodes the chains wait for first (hop 1 / bridges, other hops, exits), then the ones Claude
            # sessions, Telegram and On-Bridge proxies depend on (02.11.2026), then the rest in their order
            tiers = chain_start_tiers(self.instances)
            tier = lambda i: tiers.get(str(i.cfg.get("sid") or ""), 99) if tiers else 99
            first = lambda i: (tier(i), not i.is_system_proxy(), not i.is_telegram_proxy(), not i.is_bridge_node())
            to_start = sorted(to_start, key=first)
            # what start_proxies_throttled queues (reserved ones stay out, as before)
            queued = [i for i in to_start if not i.running and not i.is_transitioning and not node_reserved(i)]
            chain_nodes = {i for i in queued if tier(i) < 99}
            started = self.start_proxies_throttled(to_start, on_launched=autostart_timer(self, queued, chain_nodes))
            self._log(f"👁 [Watcher] Startup: starting {started} watched proxy(ies) "
                      f"({', '.join(self.watcher_targets)}).")
            if started:
                self.refresh_overview()
                self.update_tray_icon()
                self._update_header_stats()
        self._update_telegram_dispatcher_pool()
        self.watcher_refresh()
        loop = getattr(self, "_auto_rotation_loop", None)          # minimal test apps have none
        if callable(loop) and not getattr(self, "_auto_rotation_loop_on", False):
            self._auto_rotation_loop_on = True
            self.after(auto_rotation.FIRST_TICK_MS, loop)

    def _watcher_tick(self):
        """After every health sweep: bring watched proxies that are down back up (with
        pauses), keep the TelegramProxy dispatcher running when it is watched."""
        try:
            node_backoff.sweep(self.instances)        # stable runs clear the back-off, repeat failures pause
        except Exception as err:
            self._log(f"⚠️ [Watcher] back-off: {err}")
        due = [i for i in self.watcher_reviver.due(self.instances, self.watcher_targets, self.watcher_enabled)
               if getattr(i, "_reconnect_timer_id", None) is None       # its own reconnect is pending
               and not node_reserved(i)]                                # reserved exit of a chain
        if due:
            for inst in due:
                self._log(f"👁 [Watcher] Bringing up {inst.get_display_name()} "
                          f"(attempt {self.watcher_reviver.attempts(inst)}).")
                try:
                    node_backoff.log(f"revive: {inst.get_display_name()} ({inst.cfg.get('sid', '')} :"
                                     f"{inst.get_listen()[1]}), attempt {self.watcher_reviver.attempts(inst)}",
                                     gui=False)
                except Exception:
                    pass
            self.start_proxies_throttled(due)
        tg_tick = getattr(self, "_telegram_maintenance_tick", None)
        if callable(tg_tick):
            tg_tick()
        self.watcher_refresh()

    def _load_watcher_backoff(self):
        """Program start: load runtime/watcher_backoff.json (stop-list + pauses) and route its log to the GUI log."""
        try:
            node_backoff.reset_cache()
            node_backoff.set_logger(self._log)
            snap = node_backoff.snapshot()
            if snap["stoplist"] or snap["paused"]:
                node_backoff.log(f"loaded: stop-list {len(snap['stoplist'])} node(s) ("
                                 + ", ".join(f"{e['sid']}:{e['port']}" for e in snap["stoplist"])
                                 + f"), paused {len(snap['paused'])}")
        except Exception as err:
            self._log(f"⚠️ [Watcher] back-off state: {err}")

    def watcher_hold_set(self, sid: str, action: str) -> dict:
        """The web UI (host_web proxies.hold): "stop" / "unstop" (stop-list), "pause" (by hand, the first back-off
        step), "unpause". Returns node_backoff.view of the node."""
        inst = next((i for i in self.instances if i.cfg.get("sid", "") == sid), None)
        name, port = "", 0
        if inst is not None:
            name = inst.get_display_name()
            try:
                port = int(inst.get_listen()[1] or 0)
            except (TypeError, ValueError):
                port = 0
        if action == "stop":
            node_backoff.set_stoplisted(sid, True, name, port, note="web UI")
            if inst is not None:
                self.watcher_reviver.forget(inst)
        elif action == "unstop":
            node_backoff.set_stoplisted(sid, False, name, port)
        elif action == "unpause":
            node_backoff.unpause(sid, name, port)
        elif action == "pause":
            node_backoff.pause(inst if inst is not None else sid, node_backoff.PAUSE_STEPS_S[0], "by the user",
                               name, port)
        else:
            raise ValueError(action)
        if action in ("unstop", "unpause") and getattr(self, "watcher_enabled", False):
            self.after(0, self._watcher_tick)
        if inst is not None:
            try:
                self.update_overview_card(inst)
            except Exception:
                pass
        return node_backoff.view(sid)

    def set_watcher_enabled(self, enabled: bool):
        self.watcher_enabled = bool(enabled)
        proxy_watcher.set_enabled(self.watcher_enabled)
        self._log(f"👁 [Watcher] {'On' if enabled else 'Off'}.")
        self._style_watcher_button()
        if enabled:
            self.after(0, self._watcher_tick)

    def toggle_watcher_target(self, key: str):
        known = [g["id"] for g in proxy_groups.load_groups()]
        if auto_rotation.is_enabled():
            # Auto-Rotation and All / groups are exclusive: a (greyed) target row clicked while rotating switches
            # the rotation off and brings the saved selection back with this row checked
            self.watcher_targets = proxy_watcher.set_targets(
                proxy_watcher.pick_while_rotating(self.watcher_targets, key, known), known)
            self.toggle_auto_rotation(False)
        else:
            self.watcher_targets = proxy_watcher.set_targets(
                proxy_watcher.toggle(self.watcher_targets, key, known), known)
        self._sync_watcher_rows()
        self.watcher_refresh()
        if self.watcher_enabled:
            self.after(0, self._watcher_tick)

    def _sync_watcher_rows(self):
        """Check marks of the Watcher menu: Auto-Rotation on -> its row checked, All / groups unchecked and greyed
        ("not active with Auto-Rotation"); off -> the saved selection (watcher_targets, kept meanwhile)."""
        on = auto_rotation.is_enabled()
        row = getattr(self, "_auto_rotation_row", None)
        if row is not None:
            try:
                row.set_checked(on)
            except tk.TclError:
                pass
        for k, row in getattr(self, "_watcher_rows", {}).items():
            try:
                row.set_checked(proxy_watcher.shown_checked(self.watcher_targets, k, on))
                row.set_dimmed(on, t("watcher_rotation_inactive"))
            except (tk.TclError, AttributeError):
                pass

    # ── Auto-Rotation (auto_rotation.py): only N VLESS + M AmneziaWG of the WorkSpace are kept up ──
    def toggle_auto_rotation(self, enabled: Optional[bool] = None, confirm: bool = True):
        was = auto_rotation.is_enabled()
        on = (not was) if enabled is None else bool(enabled)
        auto_rotation.set_enabled(on)
        self._log(f"⟳ [Auto-Rotation] {'On' if on else 'Off'} ({auto_rotation.get_count('vless')} VLESS + "
                  f"{auto_rotation.get_count('awg')} AmneziaWG).")
        self._sync_watcher_rows()
        self.watcher_refresh()
        if on and not was and self.watcher_enabled:
            self._auto_rotation_switched_on(confirm)
        elif on and self.watcher_enabled:
            self.after(0, self._auto_rotation_tick)
        self._auto_rotation_cards()

    def _auto_rotation_switched_on(self, confirm: bool = True):
        """Rotation just switched on: fill the set now (running healthy proxies adopted first), start the new
        places, then offer to stop the running proxies outside the pool (never the always-watched ones). No ->
        they keep running, the Watcher just no longer keeps them up."""
        scope, scope_ws = proxy_watcher.get_scope(), proxy_watcher.scope_ws()
        try:
            plan = auto_rotation.prime(self.instances, scope, scope_ws,
                                       attempts=self.watcher_reviver.attempts, exclude=node_reserved)
        except Exception as err:
            self._log(f"⚠️ [Auto-Rotation] {err}")
            plan = None
        if plan is not None and plan.start:
            by_sid = {auto_rotation.member_id(i): i for i in self.instances}
            to_start = [by_sid[s] for s in plan.start if s in by_sid and not by_sid[s].running]
            if to_start:
                self._log("⟳ [Auto-Rotation] Starting " + ", ".join(i.get_display_name() for i in to_start) + ".")
                self.start_proxies_throttled(to_start)
        self._auto_rotation_cards()
        self.watcher_refresh()
        outside = auto_rotation.outside_pool(self.instances, scope, scope_ws)
        if outside and confirm:
            self.close_watcher_menu()                    # the topmost menu would cover the question
            pool = len(auto_rotation.state().active(scope))
            if self._ask_stop_outside_pool(len(outside), pool):
                self.stop_outside_pool(outside)
            else:
                self._log(f"⟳ [Auto-Rotation] {len(outside)} proxy(ies) outside the pool left running, not watched.")
        self.after(0, self._auto_rotation_tick)

    def _ask_stop_outside_pool(self, n: int, pool: int) -> bool:
        return bool(messagebox.askyesno(
            t("ar_stop_outside_title"),
            t("ar_stop_outside_confirm", n=n, pool=pool, vless=auto_rotation.get_count("vless"),
              awg=auto_rotation.get_count("awg")), icon=messagebox.QUESTION, parent=self))

    AR_STOP_BATCH = 6          # proxies stopped at once when leaving the rotation pool
    AR_STOP_GAP_MS = 300

    def stop_outside_pool(self, insts: list) -> int:
        """Stop the given proxies a few at a time (stop_async does the work in a worker thread). Not a user's
        stop: they stay candidates for the rotation later. Always-watched ones are never stopped."""
        queue = [i for i in insts if not auto_rotation.is_pinned(i)]
        self._log(f"⟳ [Auto-Rotation] Stopping {len(queue)} proxy(ies) outside the pool.")
        ref = weakref.ref(self)

        def batch(rest):
            app = ref()
            if app is None:
                return
            for inst in rest[:app.AR_STOP_BATCH]:
                if inst.running and not inst.is_transitioning and not auto_rotation.is_member(inst, include_pending=True):
                    app.watcher_reviver.forget(inst)
                    inst.stop_async(callback=lambda i=inst: setattr(i, "_manual_stop", False))
            if rest[app.AR_STOP_BATCH:]:
                app.after(app.AR_STOP_GAP_MS, batch, rest[app.AR_STOP_BATCH:])
            else:
                app.update_tray_icon()
                app._update_header_stats()

        batch(queue)
        return len(queue)

    def _auto_rotation_loop(self):
        try:
            self._auto_rotation_tick()
        except Exception as err:
            self._log(f"⚠️ [Auto-Rotation] {err}")
        self.after(auto_rotation.TICK_MS, self._auto_rotation_loop)

    def _auto_rotation_tick(self):
        """Snapshot on the GUI thread, plan (health check of a few candidates included) in the background pool,
        apply back here (_auto_rotation_apply)."""
        if not (self.watcher_enabled and auto_rotation.is_enabled()):
            return
        engine = getattr(self, "_auto_rotation_engine", None)
        if engine is None:
            engine = self._auto_rotation_engine = auto_rotation.RotationEngine()
        if engine.busy:
            return
        scope = proxy_watcher.get_scope()
        snap = auto_rotation.snapshot(list(self.instances), scope, proxy_watcher.scope_ws(), engine.health,
                                      attempts=self.watcher_reviver.attempts, exclude=node_reserved)
        engine.busy = True
        ref = weakref.ref(self)

        def work():
            plan, err = None, None
            try:
                plan = engine.plan(snap)
            except Exception as e:
                err = e
            app = ref()
            if app is None:
                engine.busy = False
                return
            app.after(0, app._auto_rotation_apply, scope, snap, plan, err)

        submit_background(work)

    def _auto_rotation_apply(self, scope, snap, plan, err=None):
        engine = getattr(self, "_auto_rotation_engine", None)
        if engine is not None:
            engine.busy = False
        if err is not None:
            self._log(f"⚠️ [Auto-Rotation] {err}")
        if (plan is None or plan.empty or not auto_rotation.is_enabled() or not self.watcher_enabled
                or scope != proxy_watcher.get_scope()):
            return                                         # nothing to do, or a stale plan
        by_sid = {auto_rotation.member_id(i): i for i in self.instances}
        name = lambda sid: by_sid[sid].get_display_name() if sid in by_sid else sid
        for sid in plan.drop:
            self._log(f"⟳ [Auto-Rotation] {name(sid)} leaves the set ({plan.reasons.get(sid, '')}).")
            if sid in by_sid:
                self.watcher_reviver.forget(by_sid[sid])
        for sid in plan.promote:
            self._log(f"⟳ [Auto-Rotation] {name(sid)} joins the set ({plan.reasons.get(sid, '')}).")
        for sid in plan.stop:                              # started by the rotation, out of the set now
            inst = by_sid.get(sid)
            if inst is not None and inst.running and not inst.is_transitioning and not auto_rotation.is_pinned(inst):
                self._log(f"⟳ [Auto-Rotation] Stopping {name(sid)}: out of the rotation set.")
                # not a user's stop: the proxy stays a candidate for later
                inst.stop_async(callback=lambda i=inst: setattr(i, "_manual_stop", False))
        to_start = [by_sid[s] for s in plan.start if s in by_sid and not by_sid[s].running]
        auto_rotation.RotationEngine.apply(scope, plan)
        if to_start:
            self._log("⟳ [Auto-Rotation] Starting " + ", ".join(i.get_display_name() for i in to_start) + ".")
            node_backoff.log("rotation start: " + ", ".join(f"{i.get_display_name()} ({i.cfg.get('sid', '')})"
                                                            for i in to_start), gui=False)
            self.start_proxies_throttled(to_start)
        for sid in plan.drop:
            node_backoff.log(f"rotation drop: {name(sid)} ({sid}) - {plan.reasons.get(sid, '')}", gui=False)
        self._auto_rotation_cards({by_sid[s] for s in plan.drop + plan.promote if s in by_sid})
        self.watcher_refresh()

    def _auto_rotation_cards(self, insts=None):
        """Re-draw the cards whose "AR" badge may have changed (all of them when not told)."""
        for inst in (insts if insts is not None else list(self.instances)):
            try:
                self.update_overview_card(inst)
            except Exception:
                pass

    def _build_watcher_bar(self, parent):
        bg = C["bg"]
        bar = tk.Frame(parent, bg=bg)
        self.watcher_bar = bar
        box = tk.Frame(bar, bg=bg)                       # [Watcher][▾] side by side, no gap
        box.pack(side=tk.LEFT, anchor="n")
        self.watcher_btn = MacButton(box, text=f"👁  {t('watcher_btn')}", command=self._on_watcher_button)
        self.watcher_btn.pack(side=tk.LEFT)
        self.watcher_arrow = MacButton(box, text="▾", padx=8, command=self.toggle_watcher_menu)
        self.watcher_arrow.pack(side=tk.LEFT, padx=(1, 0), fill=tk.Y)
        MacDivider(bar, height=24).pack(side=tk.LEFT, anchor="n", pady=(2, 0))
        self.watcher_pills_frame = tk.Frame(bar, bg=bg)
        self.watcher_pills_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._watcher_pills = {}
        self._watcher_pills_flow = None
        self._style_watcher_button()
        self.watcher_refresh()

    def _on_watcher_button(self):
        self.set_watcher_enabled(not self.watcher_enabled)

    def _style_watcher_button(self):
        variant = "success" if self.watcher_enabled else "secondary"
        for b in (getattr(self, "watcher_btn", None), getattr(self, "watcher_arrow", None)):
            if b is not None:
                try:
                    b.config(variant=variant)
                except tk.TclError:
                    pass

    PILL_COLORS = {"ok": ("#20402b", "#a6e3a1"), "partial": ("#4a3520", "#fab387"),
                   "down": ("#4a262a", "#f38ba8"), "none": ("#2f2f38", "#9399b2")}
    # no U+FE0F (emoji presentation): Tk draws it as a wide blank after the icon
    PILL_ICONS = {proxy_watcher.FLAG_TELEGRAM: "✈", proxy_watcher.FLAG_SYSTEM: "⚙",
                  proxy_watcher.FLAG_WORK: "💼", proxy_watcher.FLAG_BRIDGE: "🌉", proxy_watcher.ALL: "◉",
                  auto_rotation.PILL_KEY: "⟳"}

    def watcher_refresh(self):
        """Re-read the status pills: TelegramProxy, SystemProxy, then All or each selected group."""
        frame = getattr(self, "watcher_pills_frame", None)
        if frame is None:
            return
        try:
            if not frame.winfo_exists():
                return
        except tk.TclError:
            return
        pills = proxy_watcher.pills(self.instances, self.watcher_targets, proxy_groups.load_groups())
        ws_scope = proxy_watcher.scope_ws()
        tg_pool = workspaces.members(ws_scope, self.instances) if ws_scope is not None else list(self.instances)
        tg_nodes = [i for i in tg_pool if i.is_telegram_proxy() and proxy_watcher.has_url(i.cfg)]
        tg_chains = self._telegram_chain_entries() if hasattr(self, "_telegram_chain_entries") else []
        tg_up = sum(1 for i in tg_nodes if i.running) + sum(1 for c in tg_chains if c.get("running"))
        tg_total = len(tg_nodes) + len(tg_chains)
        pills = [
            proxy_watcher.Pill(p.key, p.label, tg_up, tg_total) if p.key == proxy_watcher.FLAG_TELEGRAM else p
            for p in pills
        ]
        keys = [p.key for p in pills]
        if keys != list(self._watcher_pills):
            for w in frame.winfo_children():       # old pills and the old Flow's line frames
                w.destroy()
            self._watcher_pills = {}
            for p in pills:
                self._watcher_pills[p.key] = MacButton(frame, text="", interactive=False,
                                                       font=ui_font(self, 8, True), padx=9, pady=3)
            self._watcher_pills_flow = responsive.Flow(frame, left=list(self._watcher_pills.values()),
                                                       gap=int(6 * self._ui_scale()))
        for p in pills:
            icon = self.PILL_ICONS.get(p.key, "🗂" if p.key.startswith(proxy_watcher.WORKSPACE_PREFIX) else "📁")
            fill, fg = self.PILL_COLORS[p.state]
            text = f"{icon} {p.label}  {p.up}/{p.total}" if p.total else f"{icon} {p.label}  —"
            pill = self._watcher_pills[p.key]
            if pill.cget("text") != text:
                pill.config(text=text, fill=fill, fg=fg)
            else:
                pill.config(fill=fill, fg=fg)
        if self._watcher_pills_flow is not None:
            self._watcher_pills_flow.reflow()

    # watcher menu (slide-down, like RestartServices)
    def toggle_watcher_menu(self):
        if self._watcher_menu_open:
            self.close_watcher_menu()
        else:
            self.open_watcher_menu()

    def open_watcher_menu(self):
        if self._watcher_menu_open:
            return
        self._watcher_menu_open = True
        self.watcher_arrow.config(text="▴")
        win = tk.Toplevel(self)
        win.withdraw()          # hidden until placed (see open_restart_services_menu)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=MAC["accent"])
        self.watcher_menu_win = win
        inner = tk.Frame(win, bg=MAC["control"], padx=int(6 * self._ui_scale()), pady=int(6 * self._ui_scale()))
        inner.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)
        s = self._ui_scale()

        def section(text):
            tk.Label(inner, text=text.upper(), font=ui_font(self, 7, True), fg=MAC["label_3"],
                     bg=MAC["control"]).pack(anchor="w", padx=int(8 * s), pady=(int(8 * s), int(2 * s)))

        tk.Label(inner, text=t("watcher_menu_title"), font=ui_font(self, 9, True), fg=MAC["label"],
                 bg=MAC["control"]).pack(anchor="w", padx=int(8 * s), pady=(int(2 * s), int(4 * s)))
        tk.Frame(inner, bg=MAC["separator"], height=1).pack(fill=tk.X, pady=(0, int(4 * s)))
        rows = {}

        def add(key, text, hint=""):
            row = MacCheckRow(inner, text=text, checked=key in self.watcher_targets, bg=MAC["control"],
                              hint=hint, command=lambda k=key: self.toggle_watcher_target(k))
            row.pack(fill=tk.X)
            rows[key] = row

        # Scope = the WorkSpace shown in the header (17): "All proxies" and every count below follow it
        scope_ws = proxy_watcher.scope_ws()
        pool = workspaces.members(scope_ws, self.instances) if scope_ws is not None else list(self.instances)
        total = sum(1 for i in pool if proxy_watcher.has_url(i.cfg))
        all_label = t("watcher_all") if scope_ws is None else t("watcher_all_ws", name=scope_ws["name"])
        # Auto-Rotation (auto_rotation.py): a mode of its own, kept apart from the targets (rows above)
        n_vless, n_awg = auto_rotation.get_count("vless"), auto_rotation.get_count("awg")
        self._auto_rotation_row = MacCheckRow(inner, text=t("watcher_auto_rotation"),
                                              checked=auto_rotation.is_enabled(), bg=MAC["control"],
                                              hint=f"{n_vless} + {n_awg}", command=self.toggle_auto_rotation)
        self._auto_rotation_row.pack(fill=tk.X)
        tk.Label(inner, text=t("watcher_auto_rotation_desc", vless=n_vless, awg=n_awg), font=ui_font(self, 7, False),
                 fg=MAC["label_2"], bg=MAC["control"], justify=tk.LEFT, wraplength=int(300 * s),
                 ).pack(anchor="w", padx=int(32 * s), pady=(0, int(4 * s)))
        add(proxy_watcher.ALL, f"◉  {all_label}", str(total))
        section(t("watcher_flags"))
        # TelegramProxy is always watched now (no row): it must not stay down after a narrow start
        tk.Label(inner, text=t("watcher_always"), font=ui_font(self, 8, False), fg=MAC["label_2"],
                 bg=MAC["control"], justify=tk.LEFT).pack(anchor="w", padx=int(32 * s), pady=(int(2 * s), int(2 * s)))
        section(t("watcher_groups"))
        groups = proxy_groups.load_groups()
        counts = proxy_groups.member_counts(i.cfg for i in pool)
        if not groups:
            tk.Label(inner, text=t("watcher_no_groups"), font=ui_font(self, 8, False), fg=MAC["label_3"],
                     bg=MAC["control"]).pack(anchor="w", padx=int(32 * s), pady=int(4 * s))
        for g in groups:
            if scope_ws is not None and not counts.get(g["id"], 0):
                continue                          # a WorkSpace lists only the groups it has proxies of
            add(proxy_watcher.group_key(g["id"]), f"📁  {g['name']}", str(counts.get(g["id"], 0)))
        self._watcher_rows = rows
        self._sync_watcher_rows()                 # Auto-Rotation on: All / groups unchecked and greyed
        tk.Frame(inner, bg=MAC["separator"], height=1).pack(fill=tk.X, pady=(int(6 * s), int(4 * s)))
        self._watcher_menu_hint = tk.Label(inner, text=t("watcher_menu_hint"), font=ui_font(self, 7, False),
                                           fg=MAC["label_2"], bg=MAC["control"], justify=tk.LEFT)
        self._watcher_menu_hint.pack(anchor="w", padx=int(8 * s), pady=(0, int(2 * s)))

        # size from the content, the hint wraps to the rows' width
        self._watcher_menu_hint.config(wraplength=1)
        win.update_idletasks()
        width = max(int(260 * s), win.winfo_reqwidth())
        self._watcher_menu_hint.config(wraplength=width - int(32 * s))
        win.update_idletasks()
        height = win.winfo_reqheight()
        x = self.watcher_btn.winfo_rootx()
        y = self.watcher_btn.winfo_rooty() + self.watcher_btn.winfo_height() + int(3 * s)

        def slide(step=1, steps=7):
            if not self._watcher_menu_open or not win.winfo_exists():
                return
            win.geometry(f"{width}x{max(1, int(height * step / steps))}+{x}+{y}")
            if step == 1:
                win.deiconify()  # first shown already in place, as a thin strip
            if step < steps:
                self.after(12, lambda: slide(step + 1, steps))

        slide()
        if not getattr(self, "_watcher_click_bound", False):
            self.bind_all("<Button-1>", self._watcher_global_click, add="+")
            self.bind_all("<Escape>", lambda e: self.close_watcher_menu(), add="+")
            self._watcher_click_bound = True

    def _watcher_global_click(self, event):
        win = self.watcher_menu_win
        if not self._watcher_menu_open or win is None:
            return
        try:
            if not win.winfo_exists():
                return
            for w in (win, self.watcher_arrow):
                x, y = w.winfo_rootx(), w.winfo_rooty()
                if x <= event.x_root <= x + w.winfo_width() and y <= event.y_root <= y + w.winfo_height():
                    return
        except tk.TclError:
            pass
        self.close_watcher_menu()

    def close_watcher_menu(self):
        self._watcher_menu_open = False
        self._watcher_rows = {}
        self._auto_rotation_row = None
        arrow = getattr(self, "watcher_arrow", None)
        if arrow is not None:
            try:
                arrow.config(text="▾")
            except tk.TclError:
                pass
        win = getattr(self, "watcher_menu_win", None)
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self.watcher_menu_win = None

    # ── Responsive layout ─────────────────────────────────────
    def _ui_scale(self) -> float:
        try:
            return max(1.0, float(self.winfo_fpixels("1i")) / 96.0)
        except Exception:
            return 1.0

    def _init_window_geometry(self):
        """Start size in logical pixels (the old "820x620" meant physical pixels: a tiny
        window at 200% scaling), the remembered size if any, a minimum and sane proportions."""
        s = self._ui_scale()
        sw, sh = self.winfo_screenwidth() / s, self.winfo_screenheight() / s
        saved = settings_manager.get_setting("window_size_dip", None)
        if isinstance(saved, (list, tuple)) and len(saved) == 2:
            w, h = int(saved[0]), int(saved[1])
        else:
            w, h = responsive.fit_preset(responsive.COMPACT, int(sw), int(sh))
        w = max(responsive.MIN_SIZE[0], min(w, int(sw)))
        h = max(responsive.MIN_SIZE[1], min(h, int(sh) - 40))
        self.geometry(f"{int(w * s)}x{int(h * s)}")
        self.minsize(int(responsive.MIN_SIZE[0] * s), int(responsive.MIN_SIZE[1] * s))
        self._apply_aspect_lock(settings_manager.get_setting("window_aspect_lock", True))
        self._layout_key = None
        self._relayout_job = None
        self._size_save_job = None
        self.bind("<Configure>", self._on_root_configure, add="+")
        for n, lay in enumerate(responsive.LAYOUTS, start=1):
            self.bind_all(f"<Control-Key-{n}>", lambda e, k=lay.key: self.apply_layout_preset(k))

    def _apply_aspect_lock(self, enabled: bool):
        """Soft proportion range while resizing (not a fixed ratio: Snap halves and
        maximizing on any common screen still work)."""
        try:
            if enabled:
                lo, hi = responsive.ASPECT_RANGE
                self.wm_aspect(int(lo * 100), 100, int(hi * 100), 100)
            else:
                self.wm_aspect("", "", "", "")
        except tk.TclError:
            pass

    def apply_layout_preset(self, key: str):
        """Resize the window to one of the five classic proportions."""
        s = self._ui_scale()
        sw, sh = int(self.winfo_screenwidth() / s), int(self.winfo_screenheight() / s)
        w, h = responsive.fit_preset(key, sw, sh)
        try:
            if self.state() in ("zoomed", "iconic", "withdrawn"):
                self.state("normal")      # a maximized / minimized window ignores the new size
        except tk.TclError:
            pass
        self.geometry(f"{int(w * s)}x{int(h * s)}")

    def current_layout(self) -> tuple[str, int, int]:
        s = self._ui_scale()
        w, h = self.winfo_width() / s, self.winfo_height() / s
        return responsive.classify(round(w), round(h)), round(w), round(h)

    def _on_root_configure(self, event):
        if event.widget is not self:
            return
        if getattr(self, "_relayout_job", None):
            try:
                self.after_cancel(self._relayout_job)
            except Exception:
                pass
        self._relayout_job = self.after(60, self._relayout)
        if getattr(self, "_size_save_job", None):
            try:
                self.after_cancel(self._size_save_job)
            except Exception:
                pass
        self._size_save_job = self.after(1500, self._save_window_size)

    def _save_window_size(self):
        self._size_save_job = None
        try:
            if self.state() != "normal":
                return
        except tk.TclError:
            return
        _key, w, h = self.current_layout()
        if [w, h] != settings_manager.get_setting("window_size_dip", None):
            settings_manager.set_setting("window_size_dip", [w, h])

    def _adaptive_rows(self) -> dict:
        """Built once per UI build: which controls shorten together, and their variants."""
        rows = getattr(self, "_rows_cache", None)
        if rows is not None and all(
                getattr(item.widget, "winfo_exists", lambda: 0)() for row in rows.values() for item in row.items):
            return rows
        rows = {}
        s = self._ui_scale()
        if hasattr(self, "btn_restart_services"):
            from host_web import launch as _web_launch
            rows["top"] = AdaptiveRow(
                items=[
                    Adaptive(self.title_badge, self._ws_badge_variants()),
                    Adaptive(self.count_label, self._count_variants()),
                    Adaptive(self.btn_restart_services, variants(f"🔄 {t('btn_restart_services')}", t("short_restart"))),
                    Adaptive(self.add_proxy_btn, variants(t("btn_new_tab"), t("short_new_tab"), "＋")),
                    # the last level: only when nothing else helps (narrowest window with the update button out)
                    Adaptive(self.add_conf_btn, variants(t("btn_conf_batch"), t("short_conf_batch")), hide_at=3),
                    # "🌐 Новый интерфейс": only the globe (tooltip) once the header gets tight - it never hides
                    Adaptive(self.webui_btn, variants(_web_launch.text("btn"), "🌐", "🌐")),
                ],
                fixed=[self.ws_add_btn, self.btn_restart_arrow, self.btn_update_version, self.btn_refresh_ui],
                gap=int(68 * s), levels=4)      # +6: the padding of "🌐 Новый интерфейс"
        if hasattr(self, "start_all_btn"):
            rows["header"] = AdaptiveRow(
                items=[
                    Adaptive(self.start_all_btn, variants(t("btn_start_all"), t("short_start_all"))),
                    Adaptive(self.stop_all_btn, variants(t("btn_stop_all"), t("short_stop_all"))),
                    Adaptive(self.refresh_geo_btn, variants(t("btn_refresh_all_geo"), t("short_refresh_geo"))),
                ], gap=int(24 * s))
            rows["title"] = AdaptiveRow(
                items=[Adaptive(self.overview_title_lbl, [t("overview_title"), t("short_overview_title")])], levels=2)
            rows["view"] = AdaptiveRow(
                items=[
                    Adaptive(self.view_segmented, [[t("view_list"), t("view_groups")],
                                                   [t("view_list"), t("view_groups")],
                                                   [responsive.icon_of(t("view_list")), responsive.icon_of(t("view_groups"))]]),
                    Adaptive(self.add_group_tab_btn, variants(t("btn_add_group_tab"), t("btn_add_group_tab"), "+")),
                ], fixed=[self.view_divider], gap=int(8 * s))
            rows["actions"] = AdaptiveRow(
                items=[
                    Adaptive(self.add_subscription_btn, variants(t("btn_add_subscription"), t("short_add_subscription"))),
                    Adaptive(self.select_mode_btn, variants(t("btn_select_mode"), t("btn_select_mode"))),
                    Adaptive(self.groups_btn, variants(t("btn_groups"), t("btn_groups"))),
                ], fixed=[self.tg_link_button], gap=int(30 * s))
            bulk_labels = variants(t("btn_move_to_group"), t("short_move_to_group"), "📁 ▾")
            sel_items = [Adaptive(w, v) for w, v in zip(
                [c for c in self.selection_bar.winfo_children()
                 if isinstance(c, MacButton) and c not in (self.bulk_group_btn, self.bulk_delete_btn)],
                [variants(t("btn_select_all"), t("short_select_all"), "☑"),
                 variants(t("btn_clear_selection"), t("short_clear_selection"), "☐")])]
            sel_items = [a for a in sel_items if a.widget is not self.select_filter_btn]
            sel_items.append(Adaptive(self.select_filter_btn, variants(t("btn_select_filter"), "🔎 ▾", "🔎")))
            rows["selection"] = AdaptiveRow(
                items=sel_items + [Adaptive(self.selection_count_lbl, self._selected_variants()),
                                   Adaptive(self.bulk_delete_btn, variants(t("btn_delete_selected"),
                                                                           t("short_delete_selected"), "🗑")),
                                   Adaptive(self.bulk_group_btn, bulk_labels)],
                fixed=[self.mod_bulk_frame], gap=int(40 * s))
        self._rows_cache = rows
        return rows

    def _scope_instances(self) -> list:
        """The proxies the header counts and "Refresh all geo" work on: the open WorkSpace's (17), else all."""
        ws = proxy_watcher.scope_ws()
        return workspaces.members(ws, self.instances) if ws is not None else list(self.instances)

    def _count_variants(self):
        scope = self._scope_instances()
        running = sum(1 for inst in scope if inst.running)
        total = len(scope)
        full = t("count_summary", total=total, running=running)
        short = t("short_count_summary", total=total, running=running)
        return [full, short, short]

    def _selected_variants(self):
        count = len(getattr(self, "_selected", ())) + sum(
            len(keys) for keys in (getattr(self, "_selected_mod", None) or {}).values())
        return [t("lbl_selected", count=count), t("lbl_selected", count=count), t("short_selected", count=count)]

    def _fit_notebook_tabs(self):
        """Navigation tab labels: full, short, icons - whichever fits the window width."""
        nb = getattr(self, "nav_notebook", None)
        if nb is None:
            return
        frames = [(self.overview_frame, "nav_overview", None), (self.proxies_frame, "nav_proxies", None),
                  (self.options_frame, "nav_options", None), (self.backup_frame, "nav_backup", "nav_backup_short"),
                  (self.wsl_iso_frame, "nav_wsl_isolation", "nav_wsl_short"),
                  (self.loc_frame, "nav_localization", "nav_localization_short")]
        levels = [[t(k) for _f, k, _s in frames],
                  [t(sk) if sk else t(k) for _f, k, sk in frames],
                  [responsive.icon_of(t(k)) for _f, k, _s in frames]]
        family = ui_font(self).cget("family")
        font = tkfont.Font(root=self, family=family, size=9, weight="bold")
        pad = 2 * 14 + 6          # ttk tab padding [14, 7] and borders, pixels
        width = nb.winfo_width() or self.winfo_width()
        chosen = levels[-1]
        for labels in levels:
            if sum(font.measure(label) + pad for label in labels) <= width - 4:
                chosen = labels
                break
        for (frame, _k, _s), label in zip(frames, chosen):
            try:
                if nb.tab(frame, "text") != label:
                    nb.tab(frame, text=label)
            except tk.TclError:
                pass

    def _place_group_tabs(self):
        """Group tab chips: after the view switch when they fit, otherwise on their own
        line, wrapping into rows. An empty strip is not shown at all."""
        frame = getattr(self, "_group_tabs_frame", None)
        if frame is None or not frame.winfo_exists():
            return
        # tab order (not stacking order: chips are raised above their line frames)
        chips = [c for c in getattr(self, "_group_tab_widgets", {}).values() if c.winfo_exists()]
        line2 = getattr(self, "view_line2", None)
        bar = getattr(self, "view_bar", None)
        if not chips:
            frame.pack_forget()
            if line2 is not None:
                line2.pack_forget()
            return
        s = self._ui_scale()
        gap = int(6 * s)
        if bar is None:          # no view bar built (tests with a bare root)
            for c in chips:
                c.pack(side=tk.LEFT, padx=(0, gap))
            if not frame.winfo_manager():
                frame.pack(side=tk.LEFT)
            return
        chips_w = sum(c.req_size()[0] for c in chips) + gap * len(chips)
        bar_w = bar.winfo_width() if bar is not None else 0
        used = sum((w.req_size()[0] if hasattr(w, "req_size") else w.winfo_reqwidth())
                   for w in (self.view_segmented, self.view_divider, self.add_group_tab_btn,
                             getattr(self, "sort_default_btn", None), getattr(self, "overview_filter_btn", None))
                   if w is not None) + int(12 * s)
        inline = bar_w > 1 and used + chips_w <= bar_w
        # rows of chips within the available width
        avail = (bar_w - used) if inline else (bar_w if bar_w > 1 else self.winfo_width())
        # one frame per line: a grid would align columns across lines and push chips out
        lines, x = [[]], 0
        for c in chips:
            cw = c.req_size()[0] + gap
            if x and x + cw > avail:
                lines.append([])
                x = 0
            lines[-1].append(c)
            x += cw
        rows = getattr(self, "_group_tab_rows", [])
        rows = [r for r in rows if r.winfo_exists()]
        while len(rows) < len(lines):
            rows.append(tk.Frame(frame, bg=C["bg"]))
        self._group_tab_rows = rows
        for c in chips:
            c.pack_forget()
        for n, r in enumerate(rows):
            if n < len(lines):
                r.pack(side=tk.TOP, anchor="w", pady=(0, gap if (not inline and n < len(lines) - 1) else 0))
                for c in lines[n]:
                    c.pack(in_=r, side=tk.LEFT, padx=(0, gap))
                    c.tk.call("raise", c._w, r._w)   # created before the line frame: keep it on top (Canvas.lift raises items)
            else:
                r.pack_forget()
        if inline:
            if line2 is not None and line2.winfo_manager():
                line2.pack_forget()
            frame.pack(in_=bar, side=tk.LEFT, before=self.add_group_tab_btn)
        else:
            if line2 is not None and not line2.winfo_manager():
                line2.pack(fill=tk.X, padx=12, pady=(4, 0), after=bar)
            frame.pack(in_=line2, side=tk.LEFT, anchor="w")

    def _relayout(self):
        """Fit every row to the current window; called (debounced) on resize."""
        self._relayout_job = None
        if not hasattr(self, "nav_notebook"):
            return
        try:
            self.update_idletasks()
        except tk.TclError:
            return
        key, _w, _h = self.current_layout()
        s = self._ui_scale()
        self._layout_key = key
        rows = self._adaptive_rows()
        self._fit_notebook_tabs()

        top = rows.get("top")
        if top is not None:
            top.items[1].variants = self._count_variants()
            top.fit(self.top_bar.winfo_width())

        if "header" in rows:
            header_w = self.overview_header.winfo_width()
            gap = int(16 * s)
            title, sub = self.overview_title_lbl, self.overview_subtitle_lbl
            info, btns = self.overview_info_box, self.overview_btn_box
            # 1) title: full unless it does not fit even alone; subtitle only if it fits whole
            rows["title"].fit(header_w)
            show_sub = key != responsive.MINI and sub.winfo_reqwidth() <= header_w
            if show_sub and not sub.winfo_manager():
                sub.pack(anchor="w")
            elif not show_sub and sub.winfo_manager():
                sub.pack_forget()
            block_w = max(title.winfo_reqwidth(), sub.winfo_reqwidth() if show_sub else 0)
            # 2) buttons beside the title (shortening them first), else under it
            fits_beside = rows["header"].fit(header_w - block_w - gap)
            stacked = btns.winfo_manager() and btns.pack_info().get("side") == "top"
            if fits_beside == bool(stacked):
                info.pack_forget()
                btns.pack_forget()
                if fits_beside:
                    info.pack(side=tk.LEFT)
                    btns.pack(side=tk.RIGHT)
                else:
                    # both blocks top-down, else the buttons only get the space right of the title
                    info.pack(side=tk.TOP, anchor="w")
                    btns.pack(side=tk.TOP, anchor="w", pady=(6, 0))
            if not fits_beside:
                rows["header"].fit(header_w)

            rows["view"].fit(self.view_bar.winfo_width())
            self._place_group_tabs()
            rows["actions"].fit(self.actions_bar.winfo_width())
            if self.selection_bar.winfo_manager():
                rows["selection"].items[2].variants = self._selected_variants()
                rows["selection"].fit(self.selection_bar.winfo_width())

        view = getattr(self, "overview_view", None)
        if view is not None:
            view.layout_key = key
        status = getattr(self, "layout_status_lbl", None)
        if status is not None:
            try:
                lay, w, h = self.current_layout()
                status.config(text=t("lbl_layout_current", name=t(responsive.BY_KEY[lay].title_key), w=w, h=h))
            except tk.TclError:
                pass

    # ── Overview Group Tabs ───────────────────────────────────
    def _rebuild_group_tabs(self):
        """Recreate the single-group tabs from settings; drop the view of a vanished tab."""
        frame = getattr(self, "_group_tabs_frame", None)
        if frame is None:
            return
        for w in frame.winfo_children():
            w.destroy()
        self._group_tab_widgets: dict[str, MacTabChip] = {}
        names = {g["id"]: f"📁 {g['name']}" for g in proxy_groups.load_groups()}
        names.update({c["id"]: f"{c['icon']} {c['name']}" for c in proxy_groups.SYSTEM_CATEGORIES})
        tabs = proxy_groups.get_group_tabs()
        for gid in tabs:
            chip = MacTabChip(
                frame, text=names[gid],
                command=lambda g=gid: self.set_overview_view_mode(proxy_groups.group_view_mode(g)),
                on_close=lambda g=gid: self.close_group_tab(g),
            )
            chip.bind("<Button-3>", lambda e, g=gid: self._open_group_context_menu(g, e.x_root, e.y_root), add="+")
            self._group_tab_widgets[gid] = chip
        # drag and drop with animation to put the tabs in any order (saved in settings.json)
        self._tab_reorder = tab_drag.ChipReorder(frame, self._on_group_tabs_reordered, gap=int(6 * self._ui_scale()))
        self._tab_reorder.set_items(list(self._group_tab_widgets.items()))
        self._place_group_tabs()

        current_gid = proxy_groups.group_id_of_view(getattr(self, "overview_view_mode", None))
        if current_gid and current_gid not in tabs:
            self.overview_view_mode = proxy_groups.VIEW_GROUPS
            proxy_groups.set_view_mode(self.overview_view_mode)
            self._style_view_mode_buttons()

    def _on_group_tabs_reordered(self, order: list) -> None:
        """A tab was dropped (tab_drag.py): save the new order and lay the strip out again."""
        if order != proxy_groups.get_group_tabs():
            proxy_groups.set_group_tabs(order)
            self._log("📁 [Groups] tab order: " + ", ".join(
                (proxy_groups.get_group(g) or proxy_groups.system_category(g) or {"name": g})["name"] for g in order))
        self._rebuild_group_tabs()
        self._style_view_mode_buttons()

    def open_group_tabs(self, group_ids: list[str]):
        """Open tabs for the given groups and switch to the last one."""
        if not group_ids:
            return
        proxy_groups.open_group_tabs(group_ids)
        self._rebuild_group_tabs()
        self.set_overview_view_mode(proxy_groups.group_view_mode(group_ids[-1]))

    def close_group_tab(self, group_id: str):
        """✕ on a tab: close it; if it was the shown view, fall back to "By groups"."""
        was_active = self.overview_view_mode == proxy_groups.group_view_mode(group_id)
        proxy_groups.close_group_tab(group_id)
        if was_active:
            self.overview_view_mode = proxy_groups.VIEW_GROUPS
            proxy_groups.set_view_mode(self.overview_view_mode)
        self._rebuild_group_tabs()
        self.refresh_overview()

    def open_group_tab_picker(self):
        dlg = getattr(self, "_group_tab_picker", None)
        if dlg is not None and dlg.winfo_exists():
            dlg.lift()
            dlg.focus_force()
            return
        self._group_tab_picker = GroupTabPickerDialog(self)

    def _header_model(self, group: Optional[dict], members: list, first: bool,
                      system: bool = False, note: str = "", fixed_order: bool = False) -> HeaderModel:
        """Section header: a real group gets inline rename (a system category does not);
        in selection mode a non-empty section gets a select/unselect button."""
        select_button = None
        if getattr(self, "_selection_mode", False) and members:
            all_in = all(inst in self._selected for inst in members)
            select_button = OverviewButton(
                t("btn_unselect_group") if all_in else t("btn_select_group"),
                lambda m=list(members): self.toggle_group_selection(m),
                bg=MAC["control"], fg="#64a8ff", bold=True, name="select_group",
            )
        on_rename = None
        if group is not None and not system:
            gid, old_name = group["id"], group["name"]

            def on_rename(text: str, from_blur: bool, gid=gid, old_name=old_name) -> bool:
                if proxy_groups.normalize_name(text) == old_name:
                    return True
                try:
                    proxy_groups.rename_group(gid, text)
                except proxy_groups.GroupNameError as err:
                    if from_blur:
                        return True          # clicking away with an invalid name just cancels
                    self._show_group_name_error(err, self)
                    return False             # keep editing after an explicit Enter
                except KeyError:
                    return True
                self.after_idle(self.on_groups_changed)
                return True

        return HeaderModel(
            key=group["id"] if group is not None else None,
            icon=group.get("icon", "📁") if group is not None else "📂",
            name=group["name"] if group is not None else t("group_unsorted"),
            count_text=f"({len(members)})" + (f"   {note}" if note else ""),
            first=first,
            on_rename=on_rename,
            select_button=select_button,
            actions=self._group_actions(members),
            fixed_order=fixed_order,
            select_keys=tuple(members) if select_button is not None else (),
        )

    def _group_actions(self, members: list) -> list:
        """▶ / ■ next to a group header: start / stop the whole group (only proxies that need it)."""
        if not members:
            return []
        # Always active: the header is not redrawn on every proxy state change, so a disabled state
        # would go stale; each action only touches the proxies that need it
        return [
            OverviewButton("▶", lambda m=list(members): self.start_group(m), bg=MAC["control"], fg=MAC["start_fg"],
                           bold=True, name="group_start", icon="play"),
            OverviewButton("■", lambda m=list(members): self.stop_group(m), bg=MAC["control"], fg=MAC["stop_fg"],
                           bold=True, name="group_stop", icon="stop"),
        ]

    def start_group(self, members: list) -> int:
        """▶ on a group header: start its stopped proxies (queued, START_CONCURRENCY at a time)."""
        queued = self.start_proxies_throttled([i for i in members if i in self.instances])
        self._log(f"▶ [Group] start: {queued} of {len(members)} proxies queued")
        self.update_tray_icon()
        self._update_header_stats()
        self.refresh_overview()
        return queued

    def stop_group(self, members: list, confirm: bool = True) -> int:
        """■ on a group header: stop its running proxies. Running SystemProxy nodes carry Claude sessions
        (this one too) - ask first."""
        running = [i for i in members if i in self.instances and (i.running or i.process) and not i.is_transitioning]
        if not running:
            return 0
        system = [i for i in running if i.is_system_proxy()]
        if confirm and system and not messagebox.askyesno(
                t("group_stop_title"),
                t("group_stop_system_confirm", n=len(running), sys_n=len(system),
                  names=", ".join(i.get_display_name() for i in system[:5])),
                icon=messagebox.WARNING, parent=self):
            return 0
        for inst in running:
            inst.stop_async()
        self._log(f"■ [Group] stop: {len(running)} of {len(members)} proxies")
        self.update_tray_icon()
        self._update_header_stats()
        self.refresh_overview()
        return len(running)

    # ── Overview Selection Mode ───────────────────────────────
    def _style_select_mode_button(self):
        btn = getattr(self, "select_mode_btn", None)
        if btn is None:
            return
        btn.config(selected=bool(getattr(self, "_selection_mode", False)))

    def toggle_selection_mode(self):
        """Show/hide checkboxes on proxy cards together with the bulk actions bar."""
        self._selection_mode = not getattr(self, "_selection_mode", False)
        self._selected = set()
        self._selected_mod = {}
        self._style_select_mode_button()
        bar = getattr(self, "selection_bar", None)
        if bar is not None:
            if self._selection_mode:
                bar.pack(fill=tk.X, padx=12, pady=(4, 0), before=self._overview_canvas_frame)
            else:
                bar.pack_forget()
        self._render_overview()
        self._relayout()

    def _on_card_selected(self, inst: ProxyInstance, selected: bool):
        if selected:
            self._selected.add(inst)
        else:
            self._selected.discard(inst)
        self._sync_selection_ui()

    def _visible_instances(self) -> list:
        """Proxies of the open view: a WorkSpace, a group or system category tab, else all."""
        mode = getattr(self, "overview_view_mode", "")
        pool = self._scope_instances()                    # the WorkSpace shown, or all
        gid = proxy_groups.group_id_of_view(mode)
        if gid and proxy_groups.system_category(gid) is not None:
            return [i for i in pool if proxy_groups.in_system_category(gid, i)]
        if gid:
            return [i for i in pool if gid in i.get_group_ids({gid})]
        return pool

    def select_all_proxies(self):
        self._selected = set(self._visible_instances())
        self._selected_mod = {mid: set(keys) for mid, keys in (getattr(self, "_mod_visible_keys", None) or {}).items()
                              if keys}
        self._sync_selection_ui()

    def _ip_updated_today(self, inst) -> bool:
        """The proxy's IP was confirmed today (local date) - IP history (16)."""
        try:
            # 18.11.2026: ip_history.last - scalar fields only (the Overview asks per card), no copy of the records
            at = ip_history.last(int(inst.get_listen()[1])).get("last_ok_at", 0)
        except ValueError:
            return False
        return bool(at) and time.strftime("%Y-%m-%d", time.localtime(at)) == time.strftime("%Y-%m-%d")

    def select_by_updated_today(self, updated: bool = True) -> int:
        """Filter "Updated today": select the proxies of the open view whose IP was (or was not) confirmed today."""
        self._selected = {i for i in self._visible_instances() if self._ip_updated_today(i) == updated}
        self._sync_selection_ui()
        return len(self._selected)

    def _open_select_filter_menu(self, anchor) -> None:
        menu = self._ws_menu(self)
        menu.add_command(label=t("filter_updated_today"), command=lambda: self.select_by_updated_today(True))
        menu.add_command(label=t("filter_not_updated_today"), command=lambda: self.select_by_updated_today(False))
        self._select_filter_menu = menu
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def clear_proxy_selection(self):
        self._selected = set()
        self._selected_mod = {}
        self._sync_selection_ui()

    def toggle_group_selection(self, members: list):
        """Select every proxy of a section, or unselect them when all are already selected."""
        alive = [inst for inst in members if inst in self.instances]
        if alive and all(inst in self._selected for inst in alive):
            self._selected.difference_update(alive)
        else:
            self._selected.update(alive)
        self._sync_selection_ui()

    def _sync_selection_ui(self):
        """Selection changed: redraw the list (checkboxes, group buttons) and the bar."""
        if not getattr(self, "_selection_mode", False):
            return
        if self._sync_selection_in_place():
            self._sync_selection_bar()
            return
        self._render_overview()

    def _sync_selection_in_place(self) -> bool:
        """Selection changed: tick / untick the drawn checkboxes and relabel the sections' select buttons in place.
        A full redraw of a long list costs ~0.5 s per click; this costs a few canvas items.
        False: the list has to be redrawn instead (a redraw is pending, an edit or a drag is on, an unknown card)."""
        import dataclasses
        view = getattr(self, "overview_view", None)
        if (view is None or not view.rows or getattr(self, "_overview_refresh_pending", False)
                or view.editor is not None or view.dragging()):
            return False
        selected = getattr(self, "_selected", set())
        chosen_mod = getattr(self, "_selected_mod", None) or {}
        mod_index = getattr(self, "_mod_card_index", None) or {}
        changes, headers = {}, []
        for row in view.rows:
            if isinstance(row, CardModel):
                if row.checked is None:
                    continue
                key = row.key
                if isinstance(key, ProxyInstance):
                    want = key in selected
                elif isinstance(key, tuple) and len(key) == 3 and key[0] == "mod" and key in mod_index:
                    want = mod_index[key][1]["select"] in chosen_mod.get(key[1], ())
                else:
                    return False
                if want != row.checked:
                    changes[key] = want
            elif isinstance(row, HeaderModel):
                btn = row.select_button
                if btn is None or btn.name != "select_group" or not row.select_keys:
                    continue
                label = (t("btn_unselect_group") if all(i in selected for i in row.select_keys)
                         else t("btn_select_group"))
                if label != btn.label:
                    headers.append(dataclasses.replace(row, select_button=dataclasses.replace(btn, label=label)))
        if not view.set_checked(changes):
            return False
        for model in headers:
            view.update_header(model)
        return True

    def _sync_selection_bar(self):
        if not getattr(self, "_selection_mode", False):
            return
        selected = getattr(self, "_selected", set())
        try:
            if hasattr(self, "selection_count_lbl") and self.selection_count_lbl.winfo_exists():
                if not getattr(self, "_flash_active", False):
                    row = (getattr(self, "_rows_cache", None) or {}).get("selection")
                    level = row.level if row is not None else 0
                    self.selection_count_lbl.config(text=self._selected_variants()[min(level, 2)])
            for btn in (getattr(self, "bulk_group_btn", None), getattr(self, "bulk_delete_btn", None)):
                if btn is not None and btn.winfo_exists():
                    btn.config(state=tk.NORMAL if selected else tk.DISABLED)
            self._sync_mod_bulk_buttons()
        except Exception:
            pass

    def selected_proxies(self) -> list[ProxyInstance]:
        """Selected proxies in display order."""
        return [inst for inst in self.instances if inst in getattr(self, "_selected", set())]

    def add_selected_to_group(self, group_id: str) -> tuple[int, int]:
        """“Add to group”: the selected proxies also join `group_id`, keeping their other groups.

        Only references are added: no proxy is created and no port is taken.
        Returns (added, already there); saves once.
        """
        chosen = self.selected_proxies()
        added = sum(1 for inst in chosen if proxy_groups.add_group_ref(inst.cfg, group_id))
        if added:
            self.save_all()
            self.on_groups_changed()
        group = proxy_groups.get_group(group_id)
        if group is not None and chosen:
            self._flash_selection_info(t("added_to_group_info", name=group["name"], added=added, already=len(chosen) - added))
        return added, len(chosen) - added

    def _flash_selection_info(self, text: str, ms: int = 3000):
        """Show a result in the selection bar for a moment, then the usual counter again."""
        lbl = getattr(self, "selection_count_lbl", None)
        if lbl is None:
            return
        try:
            lbl.config(text=text, fg=C["green"])
        except Exception:
            return
        self._flash_active = True

        def restore():
            self._flash_active = False
            try:
                if lbl.winfo_exists():
                    lbl.config(fg=C["subtext"])
            except Exception:
                return
            self._sync_selection_bar()

        self.after(ms, restore)

    def _open_bulk_group_menu(self, anchor: tk.Widget):
        """“Add to group” for the selection: an existing group or a new one the app proposes."""
        chosen = self.selected_proxies()
        if not chosen:
            return
        menu = tk.Menu(
            self, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
        )
        known = {g["id"] for g in proxy_groups.load_groups()}
        for g in proxy_groups.load_groups():
            all_in = all(g["id"] in inst.get_group_ids(known) for inst in chosen)
            menu.add_command(
                label=f"📁 {g['name']}" + (f"   {t('group_all_already_in')}" if all_in else ""),
                state=tk.DISABLED if all_in else tk.NORMAL,
                command=lambda gid=g["id"]: self.add_selected_to_group(gid),
            )
        menu.add_separator()
        menu.add_command(label=t("group_menu_new"), command=self.add_selected_to_new_group)
        # Bridge / On-Bridge for the whole selection (SYSTEM_PROFILE_SPEC.md 15)
        menu.add_separator()
        menu.add_command(label=f"🌉 {t('ctx_bridge_on_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._set_bridge_many(c, True))
        menu.add_command(label=f"🌉 {t('ctx_bridge_off_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._set_bridge_many(c, False))
        menu.add_command(label=f"⛓ {t('ctx_onbridge_chain_on_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._onbridge_set_many(c, True))
        menu.add_command(label=f"⛓ {t('ctx_onbridge_chain_off_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._onbridge_set_many(c, False))
        classic = self._onbridge_classic_count()
        if classic:
            menu.add_command(label=f"⛓ {t('onbridge_migrate_btn', n=classic)}", command=self._onbridge_migrate_flow)
        menu.add_separator()
        menu.add_command(label=f"🌐 {t('ctx_check_ip_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._check_ip_many(c))
        if any(shows_bridge(i) for i in chosen):
            menu.add_command(label=f"🌐🌉 {t('ctx_check_ip_bridge_many', n=len(chosen))}",
                             command=lambda c=list(chosen): self._check_ip_many(c, with_bridge=True))
        menu.add_cascade(label=t("ctx_workspace_many", n=len(chosen)),
                         menu=self._ws_submenu_for_proxies(menu, list(chosen)))
        try:
            menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
        finally:
            menu.grab_release()

    def add_selected_to_new_group(self) -> Optional[dict]:
        chosen = self.selected_proxies()
        if not chosen:
            return None
        group = self.prompt_new_group(
            self, suggested=self.suggest_group_name(),
            prompt=t("new_group_for_selected_prompt", count=len(chosen)),
        )
        if group is not None:
            self.add_selected_to_group(group["id"])
        return group

    # ── mod "Приложения" (apps_model.py): Overview category, card menu, opening the mod ──
    APPS_MOD_ID = "apps"
    APPS_FOCUS_TRIES = 30              # FOCUS after open_mod: a mod just started needs a moment for its port
    APPS_FOCUS_PAUSE_S = 0.3

    def _apps_data(self) -> dict:
        try:
            return apps_model.load()
        except Exception:
            return apps_model.empty()

    def _apps_section_rows(self, pool: list, index: dict, first: bool, standalone: bool,
                           data: Optional[dict] = None) -> list:
        """Rows of the applications: per subgroup (apps_model.subgroups order) a header with the user's names
        ("Приложение1 › Discord · VLESS"), its service name and auto flag in small, then the cards of its
        proxies in the subgroup's order (from `pool`, the shown WorkSpace). standalone (the category tab): every
        subgroup; in the groups view only the subgroups that have proxies shown."""
        data = self._apps_data() if data is None else data
        by_sid = {str(inst.cfg.get("sid") or ""): inst for inst in pool}
        icon = proxy_groups.system_category(proxy_groups.APPS_CATEGORY_ID)["icon"]
        rows: list = []
        for sub in apps_model.subgroups(data):
            members = [by_sid[sid] for sid in sub.sids if sid in by_sid]
            if not members and not standalone:
                continue
            note = f"{sub.sys} · {t('apps_sub_auto') if sub.auto else t('apps_sub_manual')}"
            group = {"id": f"apps:{sub.sys}", "name": sub.title, "icon": icon}
            # the cards stand in the subgroup's fallback order, set in the mod: not moved here
            rows.append(self._header_model(group, members, first=first and not rows, system=True, note=note,
                                           fixed_order=True))
            rows.extend(self._card_model(inst, index[inst], None) for inst in members)
        return rows

    def _apps_menu(self, parent: tk.Misc) -> tk.Menu:
        return tk.Menu(parent, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["blue"], font=("Segoe UI", 9))

    def _apps_submenu_for_proxy(self, parent: tk.Menu, inst: ProxyInstance) -> tk.Menu:
        """Proxy card menu -> "📦 Приложения ›": where the proxy is (one line per subgroup, its place in the
        fallback order) - a click opens the mod on that application; then "Открыть «Приложения»"."""
        sub = self._apps_menu(parent)
        sid = str(inst.cfg.get("sid") or "")
        found = apps_model.memberships(self._apps_data()).get(sid, []) if sid else []
        if not found:
            sub.add_command(label=t("ctx_apps_not_member"), state=tk.DISABLED)
        for m in found:
            sub.add_command(label=t("ctx_apps_item", title=m.title, position=m.position),
                            command=lambda a=m.app_sys: self.open_apps_mod(a))
        if found:
            sub.add_separator()
        sub.add_command(label=t("ctx_apps_open_mod"), command=lambda: self.open_apps_mod())
        return sub

    def _apps_category_menu(self, parent: tk.Misc) -> tk.Menu:
        """The category "📦 Приложения" (tab chip, picker row, section headers): every application
        ("instance › application (proxies)") with its subgroups below it; a click opens the mod on it."""
        menu = self._apps_menu(parent)
        data = self._apps_data()
        cat = proxy_groups.system_category(proxy_groups.APPS_CATEGORY_ID)
        menu.add_command(label=f"{cat['icon']} {t('ctx_apps')}", state=tk.DISABLED)
        menu.add_separator()
        apps = [(inst, app) for inst in data["instances"] for app in inst["apps"]]
        if not apps:
            menu.add_command(label=t("ctx_apps_none"), state=tk.DISABLED)
        for inst, app in apps:
            n = sum(len(s["proxies"]) for s in app["subs"])
            menu.add_command(label=t("ctx_apps_app_line", instance=inst["name"], app=app["name"], n=n),
                             command=lambda a=app["sys"]: self.open_apps_mod(a))
            for s in app["subs"]:
                menu.add_command(label="      " + t("ctx_apps_sub_line", proto=apps_model.proto_title(s["proto"]),
                                                    n=len(s["proxies"])),
                                 command=lambda a=app["sys"]: self.open_apps_mod(a))
        menu.add_separator()
        menu.add_command(label=t("ctx_apps_open_mod"), command=lambda: self.open_apps_mod())
        return menu

    def _apps_open_category_menu(self, x_root: int, y_root: int, parent: Optional[tk.Misc] = None) -> None:
        menu = self._apps_category_menu(parent or self)
        self._apps_context_menu = menu
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    def open_apps_mod(self, app_sys: str = "", tk: bool = False) -> bool:
        """Open the mod "Приложения" (mod_host.open_mod), then FOCUS on the application `app_sys`.
        All in a background thread: the Tk thread never waits for a mod. False: the mod is not installed."""
        m = self._installed_mod(self.APPS_MOD_ID)
        if m is None:
            msg = f"📦 [Apps] {t('apps_mod_missing')}"
            self._log(msg)
            try:
                if getattr(self, "status_bar", None):
                    self.status_bar.set_status(msg, temp_sec=5)
            except Exception:
                pass
            return False
        from host_web import launch as _web_launch
        if not tk and _web_launch.wants_web():             # SPEC main 15: the web view on "mods/apps/<sys>"
            self._open_mod_web(m, app_sys)
            return True
        tries, pause = self.APPS_FOCUS_TRIES, self.APPS_FOCUS_PAUSE_S

        def work(say):
            try:
                say(f"{m.icon} [{m.id}] {mod_host.open_mod(m, show='SHOW_TK')}")
                if app_sys:
                    for _ in range(tries):
                        if mod_host.send_control(m, f"FOCUS {app_sys}") is not None:
                            break
                        time.sleep(pause)
                    else:
                        say(f"{m.icon} [{m.id}] FOCUS {app_sys}: no answer")
            except Exception as e:
                say(f"{m.icon} [{m.id}] {e}")
        self._run_bg(f"mod-{m.id}-focus", work)
        return True

    CHAINS_MOD_ID = "chains"

    def open_chains_mod(self, chain_id: str = "", tk: bool = False) -> bool:
        """Open the mod "Цепочки" (mod_host.open_mod), then FOCUS on the chain `chain_id` (the On-Bridge badge
        of a node that rides a chain). In a background thread. False: the mod is not installed."""
        m = self._installed_mod(self.CHAINS_MOD_ID)
        if m is None:
            msg = f"⛓ [Chains] {t('chains_mod_missing')}"
            self._log(msg)
            try:
                if getattr(self, "status_bar", None):
                    self.status_bar.set_status(msg, temp_sec=5)
            except Exception:
                pass
            return False
        from host_web import launch as _web_launch
        if not tk and _web_launch.wants_web():             # SPEC main 15: the web view on "mods/chains/<cid>"
            self._open_mod_web(m, chain_id)
            return True
        tries, pause = self.APPS_FOCUS_TRIES, self.APPS_FOCUS_PAUSE_S
        show = "SHOW_TK" if tk else "SHOW"                 # explicit Tk: chains' SHOW opens its own web window

        def work(say):
            try:
                say(f"{m.icon} [{m.id}] {mod_host.open_mod(m, show=show)}")
                if chain_id:
                    for _ in range(tries):
                        if mod_host.send_control(m, f"FOCUS {chain_id}") is not None:
                            break
                        time.sleep(pause)
                    else:
                        say(f"{m.icon} [{m.id}] FOCUS {chain_id}: no answer")
            except Exception as e:
                say(f"{m.icon} [{m.id}] {e}")
        self._run_bg(f"mod-{m.id}-focus", work)
        return True

    def _open_card_context_menu(self, inst: ProxyInstance, x_root: int, y_root: int):
        """Right click on a proxy card: Killswitch, the system categories (the proxy's flags),
        then — below a line — the user's groups, like the "+ Group" picker."""
        if isinstance(inst, tuple) and inst[:1] == ("mod",):
            found = (getattr(self, "_mod_card_index", None) or {}).get(inst)
            if found is not None:                   # a mod's card: its own context action (none: no menu)
                mod_id, card = found
                if card["context_action"]:
                    self._mod_card_action(mod_id, card["key"], card["context_action"], pointer=(x_root, y_root))
            return
        if inst not in self.instances:
            return
        menu = tk.Menu(
            self, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
            selectcolor=MENU_CHECK_COLOR,
        )
        ks_var = tk.BooleanVar(value=bool(inst.cfg.get("killswitch", False)))
        menu._vars = [ks_var]  # keep them alive while the menu is open
        menu.add_command(label=inst.get_display_name(), state=tk.DISABLED)
        menu.add_separator()
        menu.add_checkbutton(label=f"🛡️ {t('ctx_killswitch')}", variable=ks_var,
                             command=lambda: inst.set_killswitch(bool(ks_var.get())))
        # System TUN addendum 16.11.2026: the node goes out directly (bin/xray-direct.exe + the physical IP)
        bp_var = tk.BooleanVar(value=inst.cfg.get("tun_bypass") is True)
        menu._vars.append(bp_var)
        bp_label = "↗ Напрямую, мимо TUN"
        if not settings_manager.system_tun_enabled():
            bp_label += " (действует при включённом главном узле TUN)"
        menu.add_checkbutton(label=bp_label, variable=bp_var,
                             command=lambda: inst.set_tun_bypass(bool(bp_var.get())))
        # On-Bridge via the node's own service chain (stage 2, SYSTEM_PROFILE_SPEC.md 15): ticked = the chain
        # exists; being a bridge is the 🌉 Bridge flag among the system categories below. The classic
        # "↪ On-Bridge" (_set_on_bridge_many) stays in the code for a roll back, not in the menu.
        on_bridge_var = tk.BooleanVar(value=inst.has_onbridge_chain())
        menu._vars.append(on_bridge_var)
        ob_why = inst.onbridge_refusal() if not inst.has_onbridge_chain() else ""
        menu.add_checkbutton(label=f"⛓ {t('ctx_onbridge_unavailable', why=ob_why)}" if ob_why
                             else f"⛓ {t('ctx_onbridge_chain')}", variable=on_bridge_var,
                             state=tk.DISABLED if inst.is_bridge_node() or ob_why else tk.NORMAL,
                             command=lambda: self._onbridge_set_many([inst], bool(on_bridge_var.get())))
        menu.add_command(label=f"🌐 {t('ctx_check_ip')}", command=lambda: self._check_ip_many([inst]))
        menu.add_cascade(label=f"📦 {t('ctx_apps')}", menu=self._apps_submenu_for_proxy(menu, inst))
        if shows_bridge(inst):
            menu.add_command(label=f"🌐🌉 {t('ctx_check_ip_bridge')}",
                             command=lambda: self._check_ip_many([inst], with_bridge=True))
            menu.add_command(label=f"🌉 {t('ctx_bridge_setup')}", command=lambda: self.open_bridge_setup(inst))
        if inst.is_on_bridge() and not inst.is_bridge_node() and not inst.has_onbridge_chain():
            # still On-Bridge the classic way: the move of all such proxies to their service chains (stage 2)
            menu.add_command(label=f"⛓ {t('onbridge_migrate_btn', n=self._onbridge_classic_count())}",
                             command=self._onbridge_migrate_flow)
        menu.add_cascade(label=t("ctx_workspace"), menu=self._ws_submenu_for_proxies(menu, [inst]))

        def after_flag_change():
            # members of the system tabs, the Watcher pills and what it keeps up changed
            if hasattr(self, "watcher_refresh"):
                self.watcher_refresh()
            self.refresh_overview()
            if getattr(self, "watcher_enabled", False) and hasattr(self, "_watcher_tick"):
                self.after(0, self._watcher_tick)

        setters = {"sys:system": inst.set_system_proxy, "sys:telegram": inst.set_telegram_proxy,
                   "sys:work": inst.set_work_proxy, "sys:bridge": inst.set_bridge_node}
        menu.add_separator()
        menu.add_command(label=t("pick_system_categories"), state=tk.DISABLED)
        for cat in proxy_groups.FLAG_CATEGORIES:
            var = tk.BooleanVar(value=proxy_groups.in_system_category(cat["id"], inst))
            menu._vars.append(var)
            menu.add_checkbutton(
                label=f"{cat['icon']} {cat['name']}", variable=var,
                command=lambda s=setters[cat["id"]], v=var: (s(bool(v.get())), after_flag_change()),
            )

        # the mods' node menu items (e.g. "Open profile", "Attach to a profile…")
        self._add_node_tag_menu(menu, inst, x_root, y_root)

        groups = proxy_groups.load_groups()
        member_of = set(inst.get_group_ids({g["id"] for g in groups}))
        menu.add_separator()
        menu.add_command(label=t("pick_user_groups"), state=tk.DISABLED)
        for g in groups:
            var = tk.BooleanVar(value=g["id"] in member_of)
            menu._vars.append(var)
            menu.add_checkbutton(
                label=f"📁 {g['name']}", variable=var,
                command=lambda gid=g["id"], v=var: inst.set_group_membership(gid, bool(v.get())),
            )

        def create_and_add():
            group = self.prompt_new_group(self, suggested=self.suggest_group_name())
            if group is not None:
                self.on_groups_changed()
                inst.set_group_membership(group["id"], True)

        menu.add_command(label=t("group_menu_new"), command=create_and_add)
        menu.add_separator()
        menu.add_command(label=t("ctx_delete_proxy"), foreground=C["red"], activeforeground=C["red"],
                         command=lambda: self.delete_proxies_flow([inst]))
        self._card_context_menu = menu
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    # ── WorkSpace (workspaces.py, SYSTEM_PROFILE_SPEC.md 17) ──
    def _ws_menu(self, parent: tk.Menu) -> tk.Menu:
        return tk.Menu(parent, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["blue"], font=("Segoe UI", 9), selectcolor=MENU_CHECK_COLOR)

    def _ws_changed(self) -> None:
        self.save_all()
        if hasattr(self, "watcher_refresh"):
            self.watcher_refresh()
        self.refresh_overview()

    def _ws_set_proxies(self, instances: list, ws_id: str, member: bool) -> int:
        """Send proxies to WorkSpace{N} / take them out (their groups and other WorkSpaces stay)."""
        ws = workspaces.get(ws_id)
        if member or ws is None:
            changed = sum(1 for inst in instances if workspaces.set_proxy(inst.cfg, ws_id, member))
        else:                      # unticked: out of the WorkSpace even when it came in through a group
            changed = sum(1 for inst in instances if workspaces.remove_proxy(ws, inst.cfg))
        if changed:
            ws = workspaces.get(ws_id)
            self._log(f"🗂 [WorkSpace] {ws['name'] if ws else ws_id}: {'+' if member else '-'}{changed} proxies")
            self._ws_changed()
        return changed

    def _ws_set_group(self, group_id: str, ws_id: str, member: bool) -> bool:
        changed = workspaces.set_group(ws_id, group_id, member)
        if changed:
            self._ws_changed()
        return changed

    def _ws_new(self, then=None) -> dict:
        ws = workspaces.create()
        self._log(f"🗂 [WorkSpace] created {ws['name']}")
        if then is not None:
            then(ws)
        self._ws_changed()
        return ws

    def _ws_submenu_for_proxies(self, parent: tk.Menu, instances: list) -> tk.Menu:
        """"🗂 WorkSpace ▸" of a proxy card / selection: tick the WorkSpaces these proxies are sent to."""
        sub = self._ws_menu(parent)
        sub._vars = []
        for ws in workspaces.load():
            var = tk.BooleanVar(value=all(workspaces.contains(ws, i.cfg) for i in instances))
            sub._vars.append(var)
            sub.add_checkbutton(label=f"🗂 {ws['name']}", variable=var,
                                command=lambda w=ws["id"], v=var: self._ws_set_proxies(instances, w, bool(v.get())))
        if workspaces.load():
            sub.add_separator()
        sub.add_command(label=t("ws_new_and_add"),
                        command=lambda: self._ws_new(lambda ws: [workspaces.set_proxy(i.cfg, ws["id"], True) for i in instances]))
        return sub

    def _ws_submenu_for_group(self, parent: tk.Menu, group_id: str) -> tk.Menu:
        sub = self._ws_menu(parent)
        sub._vars = []
        for ws in workspaces.load():
            var = tk.BooleanVar(value=group_id in ws["groups"])
            sub._vars.append(var)
            sub.add_checkbutton(label=f"🗂 {ws['name']}", variable=var,
                                command=lambda w=ws["id"], v=var: self._ws_set_group(group_id, w, bool(v.get())))
        if workspaces.load():
            sub.add_separator()
        sub.add_command(label=t("ws_new_and_add"),
                        command=lambda: self._ws_new(lambda ws: workspaces.set_group(ws["id"], group_id, True)))
        return sub

    def _ws_badge_variants(self) -> list:
        """Header selector text (17): the WorkSpace shown, or "All proxies"; narrower variants for a small window."""
        ws = proxy_watcher.scope_ws()
        name = ws["name"] if ws is not None else t("ws_all_proxies")
        return [f"🗂 {name} ▾", f"🗂 {name} ▾", "🗂 ▾"]

    def set_current_workspace(self, ws_id: str) -> None:
        """Header selector: show (and let the Watcher keep up) only this WorkSpace; "" = all proxies."""
        ws_id = proxy_watcher.set_scope(ws_id)
        ws = workspaces.get(ws_id) if ws_id else None
        self._log(f"🗂 [WorkSpace] shown: {ws['name'] if ws else 'all proxies'}")
        self._sync_workspace_badge()
        self._selected = set()
        self._render_overview(reset_scroll=True)
        if hasattr(self, "_update_header_stats"):
            self._update_header_stats()
        if hasattr(self, "watcher_refresh"):
            self.watcher_refresh()
        if getattr(self, "watcher_enabled", False) and hasattr(self, "_watcher_tick"):
            self.after(0, self._watcher_tick)

    def _sync_workspace_badge(self) -> None:
        btn = getattr(self, "title_badge", None)
        variants_now = self._ws_badge_variants()
        row = (getattr(self, "_rows_cache", None) or {}).get("top")
        try:
            if row is not None:
                row.items[0].variants = variants_now
                btn.config(text=row.items[0].variant(row.level))
            elif btn is not None:
                btn.config(text=variants_now[0])
        except (tk.TclError, AttributeError, IndexError):
            pass

    def open_workspace_menu(self) -> None:
        """Header "🗂 <WorkSpace> ▾": which WorkSpace is shown (All proxies or one); rename / delete it; new one."""
        btn = getattr(self, "title_badge", None)
        menu = self._ws_menu(self)
        cur = proxy_watcher.get_scope()
        self._ws_view_var = tk.StringVar(value=cur)
        menu.add_radiobutton(label=f"{t('ws_all_proxies')}   ({len(self.instances)})", variable=self._ws_view_var,
                             value="", command=lambda: self.set_current_workspace(""))
        for ws in workspaces.load():
            n = len(workspaces.members(ws, self.instances))
            menu.add_radiobutton(label=f"🗂 {ws['name']}   ({n})", variable=self._ws_view_var, value=ws["id"],
                                 command=lambda w=ws["id"]: self.set_current_workspace(w))
        menu.add_separator()
        menu.add_command(label=t("ws_create"), command=self.open_workspace_create_dialog)
        if cur:
            menu.add_command(label=t("ws_rename"), command=lambda: self._ws_rename(cur))
            menu.add_command(label=t("ws_delete"), foreground=C["red"], activeforeground=C["red"],
                             command=lambda: self._ws_delete(cur))
        self._workspace_menu = menu
        try:
            if btn is not None:
                menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
        finally:
            menu.grab_release()

    def open_workspace_create_dialog(self, show: bool = True) -> "WorkspaceCreateDialog":
        """"+" next to the header selector: name, source ("Display": all proxies or a WorkSpace), then pick
        groups and proxies with mass selection."""
        return WorkspaceCreateDialog(self, show=show)

    def _ws_remove_flow(self, ws: dict, members: list, parent: Optional[tk.Misc] = None) -> bool:
        """Delete in a WorkSpace view: take the proxies out of this WorkSpace only; they stay in the app."""
        names = "\n".join(f"• {inst.get_display_name()} (:{inst.get_listen()[1]})" for inst in members[:15])
        if len(members) > 15:
            names += f"\n… +{len(members) - 15}"
        choice = self._ask_ws_remove(parent or self, t("ws_title"),
                                     t("ws_remove_confirm", name=ws["name"], count=len(members), names=names))
        if choice == "delete":                            # "Удалить полностью": erased from the app (11.11.2026)
            return self._delete_everywhere(members, parent or self, confirm=False)
        if choice != "ws":
            return False
        changed = sum(1 for inst in members if workspaces.remove_proxy(ws, inst.cfg))
        self._selected = getattr(self, "_selected", set()) - set(members)
        self._log(f"🗂 [WorkSpace] {ws['name']}: -{changed} proxies (the proxies stay in the app)")
        self._ws_changed()
        if hasattr(self, "_update_header_stats"):
            self._update_header_stats()
        return True

    def _ws_rename(self, ws_id: str) -> None:
        ws = workspaces.get(ws_id)
        if ws is None:
            return
        res = simpledialog.askstring(t("ws_title"), t("ws_rename_prompt", name=ws["name"]),
                                     initialvalue=ws["name"], parent=self)
        if res is not None:
            workspaces.rename(ws_id, res)
            self._sync_workspace_badge()
            self._ws_changed()

    def _ws_delete(self, ws_id: str, confirm: bool = True) -> bool:
        """Delete a WorkSpace: its groups and proxies stay as they are, only the selection goes."""
        ws = workspaces.get(ws_id)
        if ws is None:
            return False
        if confirm and not messagebox.askyesno(t("ws_title"), t("ws_delete_confirm", name=ws["name"]), parent=self):
            return False
        workspaces.delete(ws_id)
        for inst in self.instances:
            workspaces.set_proxy(inst.cfg, ws_id, False)
            workspaces.forget(inst.cfg, ws_id)            # its exclusions too
        key = proxy_watcher.workspace_key(ws_id)
        if key in getattr(self, "watcher_targets", []):
            self.watcher_targets = proxy_watcher.set_targets([k for k in self.watcher_targets if k != key])
        if proxy_watcher.get_scope() in ("", ws_id):
            self.set_current_workspace("")           # it was shown: back to all proxies
        self._log(f"🗂 [WorkSpace] deleted {ws['name']}")
        self._ws_changed()
        return True

    def _open_group_context_menu(self, group_id, x_root: int, y_root: int):
        """Right click on a section header or a group tab: rename / delete a user group
        (system categories and Unsorted have no menu; "📦 Приложения" and its subgroups: the applications)."""
        if group_id == proxy_groups.APPS_CATEGORY_ID or (isinstance(group_id, str) and group_id.startswith("apps:")):
            self._apps_open_category_menu(x_root, y_root)
            return
        group = proxy_groups.get_group(group_id)
        if group is None:
            return
        menu = tk.Menu(
            self, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
        )
        menu.add_command(label=f"📁 {group['name']}", state=tk.DISABLED)
        menu.add_separator()

        def rename():
            if self.prompt_rename_group(group, self):
                self.on_groups_changed()

        menu.add_command(label=t("ctx_rename_group"), command=rename)
        menu.add_command(label=t("ctx_delete_group"), foreground=C["red"], activeforeground=C["red"],
                         command=lambda: self.delete_group_flow(group, self))
        menu.add_separator()
        menu.add_cascade(label=t("ctx_workspace"), menu=self._ws_submenu_for_group(menu, group["id"]))
        self._group_context_menu = menu
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    def delete_proxies_flow(self, members: list, parent: Optional[tk.Misc] = None) -> bool:
        """Confirm and delete proxies (card menu, selection bar); at least one proxy stays. In a WorkSpace view
        "delete" only takes them out of the WorkSpace (17): a proxy is erased only from the general list."""
        parent = parent or self
        members = [inst for inst in members if inst in self.instances]
        if not members:
            return False
        ws = proxy_watcher.scope_ws()                     # a WorkSpace is shown: delete = take out of it
        if ws is not None:
            return self._ws_remove_flow(ws, members, parent)
        return self._delete_everywhere(members, parent)

    def _ask_ws_remove(self, parent, title: str, text: str) -> str:
        """The WorkSpace delete question with three answers: "ws" (take out of the WorkSpace), "delete" (erase from
        the app), "" (cancel / closed)."""
        result = {"v": ""}
        win = tk.Toplevel(parent)
        win.withdraw()
        win.title(title)
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        try:
            win.transient(parent.winfo_toplevel())
        except tk.TclError:
            pass
        tk.Label(win, text=text, bg=C["bg"], fg=C["text"], font=("Segoe UI", 10), justify=tk.LEFT, anchor="w",
                 wraplength=520).pack(fill=tk.X, padx=20, pady=(18, 14))
        bar = tk.Frame(win, bg=C["surface"])
        bar.pack(fill=tk.X)

        def done(value: str) -> None:
            result["v"] = value
            win.destroy()

        def button(label: str, fg: str, value: str) -> tk.Label:
            b = tk.Label(bar, text=label, bg=C["card"], fg=fg, cursor="hand2", font=("Segoe UI", 9, "bold"),
                         padx=12, pady=5)
            b.bind("<Button-1>", lambda e: done(value))
            b.bind("<Enter>", lambda e: b.configure(bg=C["hover"]))
            b.bind("<Leave>", lambda e: b.configure(bg=C["card"]))
            return b

        win.v2s_buttons = {}                              # value -> button (tests); win.v2s_done(value) answers
        win.v2s_done = done
        for label, fg, value, padx in ((t("btn_cancel"), C["subtext"], "", (4, 12)),
                                       (t("ws_remove_btn_delete"), C["red"], "delete", 4),
                                       (t("ws_remove_btn_ws"), C["blue"], "ws", 4)):
            b = button(label, fg, value)
            b.pack(side=tk.RIGHT, padx=padx, pady=10)
            win.v2s_buttons[value] = b
        win.protocol("WM_DELETE_WINDOW", lambda: done(""))
        win.bind("<Escape>", lambda e: done(""))
        win.bind("<Return>", lambda e: done("ws"))
        win.update_idletasks()
        try:
            top = parent.winfo_toplevel()
            x = top.winfo_rootx() + max(0, (top.winfo_width() - win.winfo_reqwidth()) // 2)
            y = top.winfo_rooty() + max(0, (top.winfo_height() - win.winfo_reqheight()) // 3)
            win.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        win.deiconify()
        try:
            win.grab_set()
            win.focus_set()
        except tk.TclError:
            pass
        win.wait_window()
        return result["v"]

    def _delete_everywhere(self, members: list, parent, confirm: bool = True) -> bool:
        """Erase proxies from the app (the general list's delete; "Удалить полностью" of a WorkSpace without the
        second question): protected nodes are refused, at least one proxy stays."""
        members = [inst for inst in members if inst in self.instances]
        if not members:
            return False
        locked = [f"• {inst.get_display_name()} (:{inst.get_listen()[1]}) - {self._node_lock_reason(inst)}"
                  for inst in members if self._node_lock_reason(inst)]
        if locked:                         # a protected (pinned) node is never deleted (SYSTEM_PROFILE_SPEC.md I4)
            messagebox.showerror(t("del_proxies_title"), "\n".join(locked[:15]), parent=parent)
            return False
        if len(members) >= len(self.instances):
            messagebox.showinfo(t("del_proxies_title"), t("msg_cannot_close_last"), parent=parent)
            return False
        names = "\n".join(f"• {inst.get_display_name()} (:{inst.get_listen()[1]})" for inst in members[:15])
        if len(members) > 15:
            names += f"\n… +{len(members) - 15}"
        if confirm and not messagebox.askyesno(t("del_proxies_title"),
                                               t("del_proxies_confirm", count=len(members), names=names),
                                               icon=messagebox.WARNING, parent=parent):
            return False
        self._selected = getattr(self, "_selected", set()) - set(members)
        self._remove_instances(members)
        return True

    def apply_telegram_port(self, raw) -> bool:
        """Validate and apply the Telegram port right away: save it and move the running
        dispatcher to it in the background (a restart of its listener takes a moment)."""
        status = getattr(self, "tg_port_status", None)

        def show(text: str, color: str):
            try:
                if status is not None and status.winfo_exists():
                    status.config(text=text, fg=C[color])
            except Exception:
                pass

        try:
            port = int(str(raw).strip())
        except (TypeError, ValueError):
            show(t("tg_port_invalid", min=TG_PORT_MIN, max=65535), "red")
            return False
        if not TG_PORT_MIN <= port <= 65535:
            show(t("tg_port_invalid", min=TG_PORT_MIN, max=65535), "red")
            return False

        from vless2socks import telegram_proxy
        disp = telegram_proxy.get_tg_dispatcher()
        current = settings_manager.get_telegram_proxy_port()
        if port == current and disp.listen_port == port:
            show(t("tg_port_applied", port=port), "green")
            return True
        if port != disp.listen_port and not is_port_free(port):
            show(t("tg_port_busy", port=port), "red")
            return False

        settings_manager.set_telegram_proxy_port(port)
        show(t("tg_port_applying", port=port), "yellow")

        def move():
            ok = True
            try:
                disp.set_listen_port(port)       # restarts the listener if it was running
                if disp._running:
                    ok = disp.is_running()
            except Exception:
                ok = False
            self.after(0, lambda: show(t("tg_port_applied" if ok else "tg_port_failed", port=port),
                                       "green" if ok else "red"))
            self.after(0, self.watcher_refresh)

        submit_background(move)
        return True

    def _restart_failing_telegram(self) -> list:
        """Watcher self-heal (02.11.2026): the dispatcher sees at once when Telegram gets no answer through a
        TelegramProxy, but it can only rotate among proxies that may be broken the same way. A running proxy
        with TG_RESTART_FAILS silent relays in a row is restarted (once per TG_RESTART_COOLDOWN_S) - a manual
        restart was what brought it back."""
        if not getattr(self, "watcher_enabled", False):
            return []
        try:
            from vless2socks import telegram_proxy
            disp = telegram_proxy.get_tg_dispatcher()
            failing = set(disp.failing(TG_RESTART_FAILS))
        except Exception:
            return []
        if not failing:
            return []
        now = time.monotonic()
        restarted = []
        for inst in self.instances:
            if not inst.is_telegram_proxy() or not inst.running or inst.is_transitioning:
                continue
            host, port = inst.get_listen()
            try:
                key = (host or "127.0.0.1", int(port))
            except ValueError:
                continue
            if key not in failing or now - getattr(inst, "_tg_restart_at", -1e9) < TG_RESTART_COOLDOWN_S:
                continue
            inst._tg_restart_at = now
            disp.clear_failures(*key)
            self._log(f"✈ [Watcher] TelegramProxy {inst.get_display_name()} :{port}: Telegram gets no answer through it "
                      f"({TG_RESTART_FAILS}+ in a row) - restarting")
            inst.restart(blocking=False)
            restarted.append(inst)
        return restarted

    def _check_network_route(self) -> None:
        """Every NET_CHECK_PERIOD_S, in the background: the IP of the physical adapter. Every xray binds its
        outbound to it (sendThrough); after a network change (another network, a new DHCP lease) a proxy started
        with the old IP keeps running but cannot open a single connection. Those are restarted. The first check
        after the GUI starts also catches processes adopted from the previous session (02.11.2026)."""
        if getattr(self, "_net_check_busy", False):
            return
        watch = getattr(type(self), "_net_change_watch", None)
        if watch is not None:
            watch(self)
        self._net_check_busy = True
        self._net_check_at = time.monotonic()
        running = [i for i in self.instances if i.running and not i.is_transitioning]

        def work():
            stale, phys = [], None
            try:
                from vless2socks import bridge, winroute
                phys = bridge.physical_interface(winroute.route_print_default(max_age=0))
                if phys:
                    stale = [i for i in running if self._bound_to_other_ip(i, phys)]
            except Exception:
                stale = []

            def done():
                self._net_check_busy = False
                prev = getattr(self, "_phys_ip", None)
                if phys:
                    self._phys_ip = phys
                    if prev and prev != phys:
                        self._log(f"🌐 [Network] physical adapter IP changed: {prev} -> {phys}")
                    if prev != phys:
                        wake_tun = getattr(self, "_system_tun_on_network_change", None)
                        if callable(wake_tun):
                            wake_tun(prev, phys)
                stale_now = [i for i in stale if i in self.instances and i.running and not i.is_transitioning]
                if stale_now:
                    self._log(f"🌐 [Network] {len(stale_now)} proxies are bound to an old adapter IP - restarting "
                              f"(now {phys})")
                    self.restart_proxies_throttled(stale_now)
            try:
                self.after(0, done)
            except Exception:
                self._net_check_busy = False
        threading.Thread(target=work, daemon=True, name="net-route-check").start()

    def _net_change_watch(self) -> None:
        """19.11.2026 (CPU): two daemon threads blocked in iphlpapi NotifyAddrChange / NotifyRouteChange (Windows); a
        change of an address or of a route makes the next sweep run _check_network_route at once, so the periodic
        check can be rare (NET_CHECK_IDLE_S). Started once; off Windows / on any failure the 10 s period stays."""
        if getattr(self, "_net_watch_started", False) or sys.platform != "win32":
            return
        self._net_watch_started = True
        try:
            import ctypes
            iphlp = ctypes.WinDLL("iphlpapi")
        except Exception:
            return

        def watch(fn_name: str) -> None:
            fn = getattr(iphlp, fn_name)
            fails = 0
            while fails < 5:
                try:
                    rc = fn(None, None)              # synchronous: returns when the table changes
                except Exception:
                    rc = -1
                if rc != 0:
                    fails += 1
                    time.sleep(5.0)
                    continue
                fails = 0
                self._net_check_at = -1e9            # the next sweep (<= its period) checks the adapter IP
                self._status_poll_next_at = 0.0
                try:
                    self.after(0, self._check_network_route)
                except Exception:
                    pass
            self._net_watch_on = False               # the notifications failed: back to the 10 s period

        try:
            for name in ("NotifyAddrChange", "NotifyRouteChange"):
                threading.Thread(target=watch, args=(name,), daemon=True, name=f"net-{name}").start()
            self._net_watch_on = True
        except Exception:
            self._net_watch_on = False

    def _bound_to_other_ip(self, inst, phys: str) -> bool:
        """Its running xray is bound (sendThrough) to an adapter IP that is not the physical one now.
        An address the user set explicitly, "none" and On-Bridge proxies (no sendThrough) are left alone.
        19.11.2026 (CPU): the sendThrough of a config is remembered per (file, mtime, size) - read again only when
        the config is rewritten (every running node's config was parsed at every check)."""
        explicit = str(inst.cfg.get("sendThrough") or "").strip()
        if explicit and explicit != "auto":
            return False
        try:
            port = int(inst.get_listen()[1])
            path = ROOT_DIR / "runtime" / f"xray-config-{port}.json"
            st = path.stat()
            key = (st.st_mtime_ns, st.st_size)
            cache = self.__dict__.setdefault("_bound_cache", {})
            got = cache.get(port)
            if got is not None and got[0] == key:
                bound = got[1]
            else:
                with open(path, "r", encoding="utf-8") as f:
                    bound = str(json.load(f)["outbounds"][0].get("sendThrough") or "")
                cache[port] = (key, bound)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return False
        return bool(bound) and bound.count(".") == 3 and bound != phys

    def _report_telegram_health(self):
        """Tell the Telegram dispatcher which Telegram proxies passed their tunnel probe,
        so it rotates away from a proxy whose server is down even if its port is open.

        Runs on the GUI thread: applies cached chain state immediately (`probe=False`)
        and offloads live TCP chain probing (`probe=True`) to `_TELEGRAM_POOL` with an
        in-flight guard so Tk mainloop never blocks. Returns the probe Future or None."""
        try:
            from vless2socks import telegram_proxy
            disp = telegram_proxy.get_tg_dispatcher()
        except Exception:
            return None
        for inst in getattr(self, "instances", ()):
            if not inst.is_telegram_proxy():
                continue
            try:
                host, port = inst.get_listen()
                disp.set_health(host or "127.0.0.1", int(port), bool(inst.running and inst.healthy))
            except Exception:
                pass
        chain_fn = getattr(self, "_telegram_chain_entries", None)
        if not callable(chain_fn):
            return None
        chain_entries = chain_fn(probe=False)
        for ce in chain_entries:
            if "running" not in ce:
                continue
            try:
                disp.set_health(ce["host"], int(ce["port"]),
                                bool(ce.get("running") and ce.get("healthy", True) is not False))
            except Exception:
                pass
        if not chain_entries:
            return None
        lock = _tg_host_lock(self)
        with lock:
            if getattr(self, "_tg_chain_health_busy", False):
                return None
            self._tg_chain_health_busy = True

        def _probe_chains():
            try:
                for ce in chain_fn(probe=True):
                    try:
                        disp.set_health(
                            ce["host"], int(ce["port"]),
                            bool(ce.get("running") and ce.get("healthy", True) is not False),
                        )
                    except Exception:
                        pass
            finally:
                with lock:
                    self._tg_chain_health_busy = False

        try:
            return submit_telegram(_probe_chains)
        except Exception:
            with lock:
                self._tg_chain_health_busy = False
            return None

    def _open_group_menu(self, inst: ProxyInstance, anchor: tk.Widget):
        """Popup on a card's 📁 button: tick the groups this proxy belongs to (several allowed)."""
        groups = proxy_groups.load_groups()
        member_of = set(inst.get_group_ids({g["id"] for g in groups}))
        menu = tk.Menu(
            self, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
            selectcolor=MENU_CHECK_COLOR,
        )
        menu._vars = []  # keep the BooleanVars alive while the menu is shown
        for g in groups:
            var = tk.BooleanVar(value=g["id"] in member_of)
            menu._vars.append(var)
            menu.add_checkbutton(
                label=f"📁 {g['name']}", variable=var,
                command=lambda gid=g["id"], v=var: inst.set_group_membership(gid, bool(v.get())),
            )
        if groups:
            menu.add_separator()
        menu.add_command(label=f"📂 {t('group_menu_clear')}", command=inst.clear_groups)

        def create_and_add():
            group = self.prompt_new_group(self, suggested=self.suggest_group_name())
            if group is not None:
                self.on_groups_changed()
                inst.set_group_membership(group["id"], True)

        menu.add_command(label=t("group_menu_new"), command=create_and_add)
        try:
            if anchor is not None:
                menu.tk_popup(anchor.winfo_rootx(), anchor.winfo_rooty() + anchor.winfo_height())
            else:
                menu.tk_popup(self.winfo_pointerx(), self.winfo_pointery())
        finally:
            menu.grab_release()

    def _show_group_name_error(self, err: "proxy_groups.GroupNameError", parent: tk.Misc):
        key = "err_group_name_taken" if err.code == "taken" else "err_group_name_empty"
        messagebox.showerror(t("app_title"), t(key, name=err.name), parent=parent)

    def suggest_group_name(self) -> str:
        """First free "Group N" name, offered when the app proposes a new group."""
        taken = {g["name"].casefold() for g in proxy_groups.load_groups()}
        n = 1
        while t("group_suggest_name", n=n).casefold() in taken:
            n += 1
        return t("group_suggest_name", n=n)

    def prompt_new_group(self, parent: tk.Misc, suggested: str = "", prompt: str = "") -> Optional[dict]:
        """Ask for a name (pre-filled with `suggested`) and create the group; None if cancelled."""
        initial = suggested
        while True:
            res = simpledialog.askstring(
                t("new_group_title"), prompt or t("new_group_prompt"), initialvalue=initial, parent=parent,
            )
            if res is None:
                return None
            try:
                return proxy_groups.create_group(res)
            except proxy_groups.GroupNameError as err:
                self._show_group_name_error(err, parent)
                initial = res

    def prompt_rename_group(self, group: dict, parent: tk.Misc) -> bool:
        initial = group["name"]
        while True:
            res = simpledialog.askstring(
                t("rename_group_title"), t("rename_group_prompt", name=group["name"]),
                initialvalue=initial, parent=parent,
            )
            if res is None:
                return False
            try:
                proxy_groups.rename_group(group["id"], res)
                return True
            except proxy_groups.GroupNameError as err:
                self._show_group_name_error(err, parent)
                initial = res
            except KeyError:
                return False

    def on_groups_changed(self):
        """Groups were created, renamed or deleted: refresh everything that shows them."""
        self._rebuild_group_tabs()  # renamed tab titles, tabs of deleted groups
        known = [g["id"] for g in proxy_groups.load_groups()]
        if hasattr(self, "watcher_targets"):
            fixed = proxy_watcher.normalize(self.watcher_targets, known)
            if fixed != self.watcher_targets:           # a watched group was deleted
                self.watcher_targets = proxy_watcher.set_targets(fixed, known)
            self.close_watcher_menu()
            self.watcher_refresh()
        self.refresh_overview()
        for inst in self.instances:
            inst._sync_group_selector()

    def open_groups_manager(self):
        dlg = getattr(self, "_groups_dialog", None)
        if dlg is not None and dlg.winfo_exists():
            dlg.lift()
            dlg.focus_force()
            return
        self._groups_dialog = GroupsManagerDialog(self)

    def _ask_choice(self, parent: tk.Misc, title: str, message: str, options: list[tuple[str, str, str]]) -> Optional[str]:
        """Modal dialog with one button per option (key, label, color key); None if closed."""
        result: dict[str, Optional[str]] = {"key": None}
        win = tk.Toplevel(parent)
        win.title(title)
        win.configure(bg=C["bg"])
        win.resizable(False, False)
        win.transient(parent)

        tk.Label(
            win, text=message, font=("Segoe UI", 10), fg=C["text"], bg=C["bg"],
            wraplength=420, justify=tk.LEFT, anchor="w",
        ).pack(fill=tk.X, padx=18, pady=(16, 12))

        for key, label, color in options:
            def choose(k=key):
                result["key"] = k
                win.destroy()
            tk.Button(
                win, text=label, font=("Segoe UI", 9, "bold"),
                bg=MAC["dark_btn"] if color != "overlay" else C["overlay"],
                fg=C[color] if color != "overlay" else C["text"],
                activebackground=C["hover"], activeforeground=C[color] if color != "overlay" else C["text"],
                highlightthickness=1 if color != "overlay" else 0,
                highlightbackground=C[color], highlightcolor=C[color],
                relief=tk.FLAT, padx=12, pady=5, cursor="hand2",
                anchor="w", command=choose,
            ).pack(fill=tk.X, padx=18, pady=3)
        tk.Frame(win, bg=C["bg"], height=12).pack()

        win.bind("<Escape>", lambda e: win.destroy())
        _center_over(win, parent)
        win.grab_set()
        win.focus_force()
        parent.wait_window(win)
        return result["key"]

    def delete_group_flow(self, group: dict, parent: tk.Misc) -> bool:
        """Confirm and delete a group, either alone (proxies → Unsorted) or with its proxies."""
        if not messagebox.askyesno(t("del_group_title"), t("del_group_confirm", name=group["name"]), parent=parent):
            return False

        known = {g["id"] for g in proxy_groups.load_groups()}
        members = [inst for inst in self.instances if group["id"] in inst.get_group_ids(known)]
        # Proxies are shared by reference: one that is also in another group is not deleted
        # with this group, it only leaves it
        exclusive = [inst for inst in members if inst.get_group_ids(known) == [group["id"]]]
        shared = [inst for inst in members if inst not in exclusive]
        if not members:
            # nothing to choose for an empty group: the confirmation above is enough
            proxy_groups.delete_group(group["id"])
            workspaces.drop_group(group["id"])
            self.on_groups_changed()
            return True
        choice = self._ask_choice(
            parent, t("del_group_title"), t("del_group_choice", name=group["name"], count=len(members)),
            [
                ("with_proxies", t("btn_del_group_with_proxies"), "red"),
                ("only_group", t("btn_del_group_only"), "blue"),
                ("cancel", t("btn_cancel"), "overlay"),
            ],
        )
        if choice == "only_group":
            for inst in members:
                proxy_groups.remove_group_ref(inst.cfg, group["id"])
            proxy_groups.delete_group(group["id"])
            workspaces.drop_group(group["id"])
            self.save_all()
            self.on_groups_changed()
            return True

        if choice == "with_proxies":
            if exclusive:
                names = "\n".join(f"• {inst.get_display_name()} (:{inst.get_listen()[1]})" for inst in exclusive[:15])
                if len(exclusive) > 15:
                    names += f"\n… +{len(exclusive) - 15}"
                text = t("del_group_proxies_confirm", count=len(exclusive), names=names)
                if shared:
                    text += "\n\n" + t("del_group_shared_kept", count=len(shared))
                if not messagebox.askyesno(t("del_group_title"), text, icon=messagebox.WARNING, parent=parent):
                    return False
            for inst in shared:
                proxy_groups.remove_group_ref(inst.cfg, group["id"])
            proxy_groups.delete_group(group["id"])
            workspaces.drop_group(group["id"])
            self._remove_instances(exclusive)  # saves, also the trimmed memberships of shared proxies
            self.on_groups_changed()
            return True
        return False

    def _remove_instances(self, members: list[ProxyInstance]):
        """Remove proxies from the app now; their processes are stopped in the background."""
        for inst in members:
            if inst in self.instances:
                self.instances.remove(inst)
        self.save_all()
        self.refresh_current_page_tabs()
        self.refresh_overview()
        self._update_header_stats()
        self.update_tray_icon()

        def stop_all_removed():
            for inst in members:
                try:
                    inst.destroy()
                except Exception as err:
                    self._log(f"⚠️ [Groups] Failed to stop removed proxy {inst.get_display_name()}: {err}")
            self.after(0, self.update_tray_icon)
            self.after(0, self._update_telegram_dispatcher_pool)

        threading.Thread(target=stop_all_removed, daemon=True, name="remove-group-proxies").start()

    def _jump_to_instance(self, global_idx: int):
        target_page = global_idx // PAGE_SIZE
        target_tab_idx = global_idx % PAGE_SIZE
        self.current_page = target_page
        self.nav_notebook.select(self.proxies_frame)
        self._ensure_tab_built(self.proxies_frame)
        self.refresh_current_page_tabs()
        if target_tab_idx < len(self.sub_notebook.tabs()):
            self.sub_notebook.select(target_tab_idx)

    def _copy_tg_proxy_link(self, inst=None):
        from vless2socks import telegram_proxy
        url = telegram_proxy.build_tg_socks_url()
        try:
            self.clipboard_clear()
            self.clipboard_append(url)
            self.update()
        except Exception:
            pass
        msg = t("msg_tg_link_copied", url=url)
        try:
            if hasattr(self, "status_bar") and self.status_bar:
                self.status_bar.set_status(f"📋 {url}", temp_sec=5)
            messagebox.showinfo("Telegram Proxy", msg, parent=self)
        except Exception:
            pass

    def _schedule_telegram_self_check(self, force: bool = False):
        """Submit `_telegram_self_check` to `_TELEGRAM_POOL` unless one is already in flight
        or its cadence interval has not elapsed (unless `force=True`). Returns Future or None."""
        lock = _tg_host_lock(self)
        with lock:
            if getattr(self, "_tg_self_check_busy", False):
                return None
            now = time.monotonic()
            if not force:
                period = (TELEGRAM_SELF_CHECK_S if getattr(self, "_tg_self_check_ok", False)
                          else TELEGRAM_SELF_CHECK_FAST_S)
                if now - getattr(self, "_tg_self_check_at", -1e9) < period:
                    return None
            self._tg_self_check_busy = True
            self._tg_self_check_at = now

        def _run():
            try:
                return self._telegram_self_check()
            except Exception:
                return False
            finally:
                with lock:
                    self._tg_self_check_busy = False
                    self._tg_self_check_at = time.monotonic()

        try:
            return submit_telegram(_run)
        except Exception:
            with lock:
                self._tg_self_check_busy = False
            return None

    def _schedule_telegram_sync(self):
        """Submit `_sync_telegram_dispatcher` to `_TELEGRAM_POOL` unless one is already in flight.
        Returns Future or None."""
        lock = _tg_host_lock(self)
        with lock:
            if getattr(self, "_tg_sync_busy", False):
                return None
            self._tg_sync_busy = True

        def _run():
            try:
                return self._sync_telegram_dispatcher()
            except Exception:
                return None
            finally:
                with lock:
                    self._tg_sync_busy = False

        try:
            return submit_telegram(_run)
        except Exception:
            with lock:
                self._tg_sync_busy = False
            return None

    def _telegram_maintenance_tick(self):
        """Keep the TelegramProxy dispatcher alive and self-checked (runs on the 4 s
        `_poll_loop` and after health sweeps, regardless of `watcher_enabled` or `_hidden`)."""
        chain_fn = getattr(self, "_telegram_chain_entries", None)
        has_chains = bool(chain_fn(probe=False)) if callable(chain_fn) else False
        has_tg = any(i.is_telegram_proxy() for i in getattr(self, "instances", ())) or has_chains
        if not has_tg:
            return None
        try:
            from vless2socks import telegram_proxy
            disp = telegram_proxy.get_tg_dispatcher()
            if not disp.is_running():
                return self._schedule_telegram_sync()
            return self._schedule_telegram_self_check()
        except Exception:
            return None

    def _telegram_self_check(self) -> bool:
        """Worker thread: a Telegram DC must answer through the dispatcher's port. A port
        that answers is not enough - tunnels behind it can be dead while Telegram keeps
        waiting on them. On failure the dispatcher rotates and drops its open relays."""
        from vless2socks import telegram_proxy
        disp = telegram_proxy.get_tg_dispatcher()
        chain_fn = getattr(self, "_telegram_chain_entries", None)
        if callable(chain_fn):
            try:
                chain_entries = chain_fn(probe=True)
            except Exception:
                chain_entries = []
            if chain_entries:
                disp.set_pool(list(getattr(self, "instances", ())) + chain_entries)
                for ce in chain_entries:
                    try:
                        disp.set_health(
                            ce["host"], int(ce["port"]),
                            bool(ce.get("running") and ce.get("healthy", True) is not False),
                        )
                    except Exception:
                        pass
        if not getattr(self, "_tg_self_check_ok", False):
            # Not answered yet (program start, after a failure): no 12 s wait through the dispatcher - every
            # TelegramProxy is probed at once and the first that reaches Telegram takes over (02.11.2026)
            before = disp.peek_active()
            picked = disp.pick_working(timeout=TELEGRAM_PICK_TIMEOUT_S)
            ok = picked is not None
            if ok:
                try:
                    disp.set_health(picked["host"], int(picked["port"]), True)
                except Exception:
                    pass
                if before is None or (before["host"], before["port"]) != (picked["host"], picked["port"]):
                    disp.drop_relays()         # Telegram reconnects at once through the one that answers
            self._tg_self_check_ok = ok
            if ok:
                self._log(f"✈ [TelegramProxy] Telegram answers through {picked.get('name')} :{picked['port']}")
            return ok
        ok = disp.self_check()
        self._tg_self_check_ok = bool(ok)
        if not ok:
            detail = disp.last_self_check[2]
            self._log(f"⚠️ [TelegramProxy] self-check failed ({detail}): rotated, dead tunnels dropped")
        return ok

    def _telegram_chain_entries(self, probe: bool = False) -> list:
        """Pool entries for chains marked ``telegram_proxy: True`` with a valid SOCKS port.

        On the GUI thread (`probe=False`) uses cached chains state (`runtime/mods/chains/state.json`)
        and the last probed status so it never blocks; in worker threads (`probe=True`, e.g.
        `_sync_telegram_dispatcher` / `_report_telegram_health`) probes `127.0.0.1:<port>` with a
        short timeout."""
        try:
            import chains_model
            loader = getattr(chains_model, "load_cached", None) or chains_model.load
            data = loader()
            chains = chains_model.telegram_proxy_chains(data)
        except Exception:
            return []
        if not chains:
            return []
        try:
            st_map = chains_model.load_state() or {}
        except Exception:
            st_map = {}
        cached_up = getattr(self, "_tg_chain_up", None)
        if not isinstance(cached_up, dict):
            cached_up = {}
            self._tg_chain_up = cached_up
        entries = []
        for c in chains:
            try:
                port = int(c.get("port") or 0)
            except (TypeError, ValueError):
                port = 0
            if port <= 0:
                continue
            cid = str(c.get("id") or "")
            entry = {
                "host": "127.0.0.1",
                "port": port,
                "name": f"⛓ {c.get('name') or cid}",
                "telegram_proxy": True,
                "chain_id": cid,
            }
            st = st_map.get(cid) if isinstance(st_map, dict) else None
            if probe:
                try:
                    from vless2socks import telegram_proxy
                    up = bool(telegram_proxy.is_endpoint_reachable("127.0.0.1", port, timeout=0.05))
                except Exception:
                    up = False
                cached_up[port] = up
                entry["running"] = up
                entry["healthy"] = up and (st.get("ok") is not False if isinstance(st, dict) and st.get("running") else True)
            elif isinstance(st, dict) and "running" in st:
                running = bool(st.get("running"))
                entry["running"] = running
                entry["healthy"] = running and st.get("ok", True) is not False
            elif port in cached_up:
                up = bool(cached_up[port])
                entry["running"] = up
                entry["healthy"] = up
            entries.append(entry)
        return entries

    def _update_telegram_dispatcher_pool(self):
        try:
            from vless2socks import telegram_proxy
            telegram_proxy.enable_file_log()     # runtime/telegram_proxy.log
            disp = telegram_proxy.get_tg_dispatcher()
            chain_entries = self._telegram_chain_entries(probe=False)
            disp.set_pool(list(self.instances) + chain_entries)
            tg_insts = [i for i in getattr(self, "instances", []) if i.is_telegram_proxy()]
            has_tg = bool(tg_insts or chain_entries)
            started_now = False
            if has_tg and not disp.is_running():
                # start() waits for the listener to come up; keep that wait off the GUI thread
                threading.Thread(target=disp.start, daemon=True).start()
                started_now = True
            elif not has_tg and disp.is_running():
                disp.stop()
                self._tg_self_check_ok = False
            if has_tg and (started_now or not getattr(self, "_tg_self_check_ok", False)):
                sched = getattr(self, "_schedule_telegram_self_check", None)
                if callable(sched):
                    sched(force=started_now)
        except Exception as err:
            self._log(f"⚠️ [TelegramProxy] dispatcher pool update failed: {err}")

    def _telegram_upstream_socket(self) -> Optional[str]:
        """host:port Telegram goes through now, from live state only (no network, no rotation).

        The dispatcher's current pool entry if it is still a flagged proxy; otherwise the
        first running flagged proxy, then the first flagged one; None when none is flagged."""
        flagged = []
        for inst in getattr(self, "instances", []):
            try:
                if inst.is_telegram_proxy():
                    h, p = inst.get_listen()
                    if str(p).isdigit():
                        flagged.append((f"{h or '127.0.0.1'}:{int(p)}", bool(inst.running)))
            except Exception:
                pass
        for ce in self._telegram_chain_entries(probe=False):
            try:
                flagged.append((f"{ce['host']}:{int(ce['port'])}", bool(ce.get("running", False))))
            except Exception:
                pass
        if not flagged:
            return None
        try:
            from vless2socks import telegram_proxy
            act = telegram_proxy.get_tg_dispatcher().peek_active()
            if act:
                sock = f"{act['host']}:{int(act['port'])}"
                if any(s == sock for s, _ in flagged):
                    return sock
        except Exception:
            pass
        running = [s for s, up in flagged if up]
        return running[0] if running else flagged[0][0]

    def _get_active_telegram_proxy_socket(self) -> str:
        """Current upstream socket for TelegramProxy, or 'не выбрано' / 'undefined'."""
        sock = self._telegram_upstream_socket()
        if sock:
            return sock
        lang = "ru"
        try:
            from i18n import get_current_language
            lang = get_current_language()
        except Exception:
            pass
        return "undefined" if lang.lower().startswith("en") else "не выбрано"

    def _telegram_menu_label(self) -> str:
        """RestartServices row: the dispatcher's port from the settings and the live upstream."""
        port = settings_manager.get_telegram_proxy_port()
        upstream = self._get_active_telegram_proxy_socket()
        total = (sum(1 for i in getattr(self, "instances", []) if i.is_telegram_proxy())
                 + len(self._telegram_chain_entries(probe=False)))
        if not total:
            return f"✈️  TelegramProxy :{port} ({upstream})"
        more = f" (+{total - 1})" if total > 1 else ""
        return f"✈️  TelegramProxy :{port} → {upstream}{more}"

    def _sync_telegram_dispatcher(self) -> Optional[dict]:
        """Bring the TelegramProxy dispatcher in line with the app: pool from the current
        proxies, listen port from the settings, running. A working upstream is kept
        (get_active_proxy rotates only away from a dead one). Blocking (port probes):
        call it from a worker thread."""
        from vless2socks import telegram_proxy
        disp = telegram_proxy.get_tg_dispatcher()
        disp.set_pool(list(self.instances) + self._telegram_chain_entries(probe=True))
        port = settings_manager.get_telegram_proxy_port()
        if disp.listen_port != port:
            disp.set_listen_port(port)
        active = disp.get_active_proxy()
        if not disp.is_running():
            disp.start()
        return active

    def _restart_menu_size(self) -> tuple:
        """Menu size from its content (the old fixed 265x212 was physical pixels: at 200%
        scaling half of the rows did not fit), never narrower than that design width."""
        win = self.restart_menu_win
        s = max(1.0, float(self.winfo_fpixels("1i")) / 96.0)
        hint = getattr(self, "_restart_menu_hint", None)
        if hint is not None and hint.winfo_exists():
            hint.config(wraplength=1)            # measure the rows without the hint
            win.update_idletasks()
            rows_w = max(int(238 * s), win.winfo_reqwidth() - int(26 * s))
            hint.config(wraplength=rows_w)
        win.update_idletasks()
        return max(int(265 * s), win.winfo_reqwidth()), win.winfo_reqheight()

    def _refresh_restart_menu_telegram(self):
        """Keep the TelegramProxy row of the open RestartServices menu current."""
        lbl = getattr(self, "_restart_menu_tg_label", None)
        if not self._restart_menu_open or lbl is None:
            return
        try:
            if not lbl.winfo_exists():
                return
            text = self._telegram_menu_label()
            if lbl.cget("text") != text:
                lbl.config(text=text)
                win = self.restart_menu_win
                w, h = self._restart_menu_size()
                if w > win.winfo_width() or h != win.winfo_height():
                    right = win.winfo_rootx() + win.winfo_width()
                    win.geometry(f"{w}x{h}+{max(self.winfo_rootx(), right - w)}+{win.winfo_rooty()}")
        except tk.TclError:
            return
        self.after(RESTART_MENU_TG_REFRESH_MS, self._refresh_restart_menu_telegram)

    def get_telegram_proxies(self) -> list:
        """Return list of active ProxyInstance configurations flagged as TelegramProxy."""
        proxies = []
        for inst in getattr(self, "instances", []):
            try:
                if inst.is_telegram_proxy():
                    h, p = inst.get_listen()
                    if not str(p).isdigit():
                        continue          # no valid port: not a usable upstream
                    proxies.append({
                        "id": getattr(inst, "global_id", None),
                        "name": inst.cfg.get("name", ""),
                        "host": h or "127.0.0.1",
                        "port": int(p),
                        "running": inst.running or (inst.process and inst.process.poll() is None),
                        "instance": inst,
                    })
            except Exception:
                pass
        return proxies

    def restart_telegram_proxies(self, targets: list = None) -> bool:
        """Restart proxies flagged as TelegramProxy if inactive or targeted."""
        all_ok = True
        try:
            tg_insts = []
            if targets:
                target_ports = set()
                for t in targets:
                    if isinstance(t, dict):
                        target_ports.add(t.get("port"))
                    elif hasattr(t, "get_listen"):
                        _, p = t.get_listen()
                        if str(p).isdigit():
                            target_ports.add(int(p))
                for inst in getattr(self, "instances", []):
                    _, p = inst.get_listen()
                    if int(p) in target_ports if str(p).isdigit() else False:
                        tg_insts.append(inst)
            else:
                tg_insts = [i for i in getattr(self, "instances", []) if i.is_telegram_proxy()]

            for inst in tg_insts:
                try:
                    # Живые апстримы не трогаем: если упал только диспетчер, хватит его перезапуска ниже
                    if inst.check_health_sync():
                        continue
                    self._log(f"🔄 [Watcher] Restarting telegram proxy instance {inst.cfg.get('name', '')}...")
                    inst.restart(blocking=False)
                except Exception as e:
                    self._log(f"⚠️ [Watcher] Error restarting telegram proxy: {e}")
                    all_ok = False

            # Dispatcher: current pool and port; a working upstream is kept (no forced rotation)
            try:
                self._sync_telegram_dispatcher()
            except Exception as e:
                self._log(f"⚠️ [Watcher] TelegramProxy dispatcher restart failed: {e}")
                all_ok = False
        except Exception as e:
            self._log(f"❌ [Watcher] restart_telegram_proxies failed: {e}")
            all_ok = False
        return all_ok


    def prompt_rename_proxy(self, inst: ProxyInstance):
        old_name = inst.get_display_name()
        _, port = inst.get_listen()
        res = simpledialog.askstring(
            t("rename_proxy_title"),
            t("rename_proxy_prompt", port=port),
            initialvalue=old_name,
            parent=self,
        )
        if res is not None:
            inst.set_name(res.strip())

    def _set_badge_label(self, inst: ProxyInstance, key: str, text: str, default: str) -> bool:
        """Inline badge rename on an overview card; an empty or default text restores the default label."""
        text = text.strip()
        if text == default:
            text = ""
        if text == str(inst.cfg.get(key, "")).strip():
            return True
        if text:
            inst.cfg[key] = text
        else:
            inst.cfg.pop(key, None)
        self.save_all()
        self.update_overview_card(inst)
        inst.refresh_route_lock()               # the tab's label line (mods' node tags) follows
        return True

    def prompt_reorder_proxy(self, inst: ProxyInstance):
        old_order = format_order(inst.get_order())
        res = simpledialog.askstring(
            t("reorder_proxy_title"),
            t("reorder_proxy_prompt", name=inst.get_display_name()),
            initialvalue=old_order,
            parent=self,
        )
        if res is not None:
            res_clean = res.strip().replace(",", ".")
            try:
                val = float(res_clean)
                if val < 0:
                    messagebox.showerror(t("app_title"), t("err_negative_order"), parent=self)
                    return
                inst.set_order(val)
            except ValueError:
                messagebox.showerror(t("app_title"), t("err_invalid_number"), parent=self)

    def _on_pin_top_toggled(self) -> None:
        """Options -> View: SystemProfiles above the list / groups / WorkSpace views, or only in their own group."""
        on = bool(self.sp_pin_top_var.get())
        settings_manager.set_setting(SP_PIN_TOP_KEY, on)
        self._log(f"🖼 [View] SystemProfile pinned on top: {'on' if on else 'off'}")
        self.refresh_overview()

    def _save_start_port(self) -> bool:
        """Options: persist the first port new proxies may take (part of settings.json, so of backups)."""
        try:
            port = subscriptions.parse_start_port(self.start_port_var.get())
        except ValueError:
            self.start_port_status.config(
                text=t("err_start_port", min=subscriptions.MIN_START_PORT, max=subscriptions.MAX_START_PORT), fg=C["red"],
            )
            return False
        subscriptions.set_start_port(port)
        self.start_port_var.set(str(port))
        self.start_port_status.config(text=t("start_port_saved", port=port), fg=C["green"])
        return True

    def _on_options_auto_reconnect_toggled(self):
        val = bool(self.auto_reconnect_var.get()) if hasattr(self, "auto_reconnect_var") else bool(settings_manager.get_setting("auto_reconnect", True))
        settings_manager.set_setting("auto_reconnect", val)
        settings_manager.set_setting("force_restart", val)
        if hasattr(self, "force_restart_var"):
            try:
                self.force_restart_var.set(val)
            except Exception:
                pass
        if not val:
            for inst in self.instances:
                inst._cancel_reconnect()
        self.save_all()

    def _on_force_restart_toggled(self):
        self._on_options_auto_reconnect_toggled()

    # ── Proxies Tab & Pagination ──────────────────────────────
    def _build_proxies_tab(self):
        bg = C["bg"]
        px = 10

        # Pagination Bar
        self.pagination_bar = tk.Frame(self.proxies_frame, bg=C["surface"], height=38)
        self.pagination_bar.pack(fill=tk.X)

        self.prev_page_btn = tk.Button(
            self.pagination_bar, text=t("pagination_prev"), font=("Segoe UI", 9, "bold"),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT,
            padx=10, pady=2, command=self._prev_page,
        )
        self.prev_page_btn.pack(side=tk.LEFT, padx=(10, 6), pady=6)

        self.page_info_label = tk.Label(
            self.pagination_bar, text="", font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["surface"],
        )
        self.page_info_label.pack(side=tk.LEFT, padx=8)

        self.next_page_btn = tk.Button(
            self.pagination_bar, text=t("pagination_next"), font=("Segoe UI", 9, "bold"),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT,
            padx=10, pady=2, command=self._next_page,
        )
        self.next_page_btn.pack(side=tk.LEFT, padx=6, pady=6)

        # Sub-notebook for the 10 instances of the current page
        self.sub_notebook = ttk.Notebook(self.proxies_frame)
        self.sub_notebook.pack(fill=tk.BOTH, expand=True, padx=px, pady=(6, 10))

        self.refresh_current_page_tabs()

    def _prev_page(self):
        if self.current_page > 0:
            self.current_page -= 1
            self.refresh_current_page_tabs()

    def _next_page(self):
        total_pages = max(1, (len(self.instances) + PAGE_SIZE - 1) // PAGE_SIZE)
        if self.current_page < total_pages - 1:
            self.current_page += 1
            self.refresh_current_page_tabs()

    def _open_tab_instance(self) -> Optional["ProxyInstance"]:
        """The proxy whose tab is open on the Proxies page now (None: no tab / not built)."""
        shown = getattr(self, "_page_tab_instances", None) or []
        try:
            idx = self.sub_notebook.index("current")
        except (AttributeError, tk.TclError):
            return None
        return shown[idx] if 0 <= idx < len(shown) else None

    def refresh_current_page_tabs(self, follow: Optional["ProxyInstance"] = None):
        """Render the 10 instance tabs for the current page.

        The tabs are rebuilt (forget + add), after which ttk.Notebook would select the first one: every save of a
        proxy's settings threw the user back to tab 1 (04.11.2026). The open proxy stays open: `follow` (or the
        proxy open before the rebuild, when it is still on this page) is selected again. `follow` also brings
        its page up - a proxy whose order # moved it to another page is followed there."""
        if not hasattr(self, "sub_notebook"):
            # Not built yet: it renders its tabs itself when first opened
            return
        keep = follow or self._open_tab_instance()
        if follow is not None and follow in self.instances:
            self.current_page = self.instances.index(follow) // PAGE_SIZE
        for tab_id in self.sub_notebook.tabs():
            self.sub_notebook.forget(tab_id)

        total_inst = len(self.instances)
        total_pages = max(1, (total_inst + PAGE_SIZE - 1) // PAGE_SIZE)
        if self.current_page >= total_pages:
            self.current_page = total_pages - 1

        start_idx = self.current_page * PAGE_SIZE
        end_idx = min(start_idx + PAGE_SIZE, total_inst)
        self._page_tab_instances = list(self.instances[start_idx:end_idx])

        self.page_info_label.config(
            text=t("pagination_info", page=self.current_page + 1, pages=total_pages, start=start_idx + 1 if total_inst else 0, end=end_idx, total=total_inst)
        )
        self.prev_page_btn.config(state=tk.NORMAL if self.current_page > 0 else tk.DISABLED)
        self.next_page_btn.config(state=tk.NORMAL if self.current_page < total_pages - 1 else tk.DISABLED)

        for i in range(start_idx, end_idx):
            inst = self.instances[i]
            frame = inst.build_tab_ui(self.sub_notebook)
            _, port = inst.get_listen()
            name = inst.get_display_name()
            order_str = format_order(inst.get_order())
            flag = inst.geo_info.get("flag", "🌐")
            tab_label = f" {flag} #{order_str} {name[:12]}:{port} "
            self.sub_notebook.add(frame, text=tab_label)
        if keep in self._page_tab_instances:
            self.sub_notebook.select(self._page_tab_instances.index(keep))

    # ── Options Tab (NEW) ─────────────────────────────────────
    def _build_options_tab(self):
        bg = C["bg"]
        px = 16

        opt_canvas = tk.Canvas(self.options_frame, bg=bg, highlightthickness=0)
        opt_canvas.is_scroll_host = True      # content scrolls vertically (layout audit)
        opt_scrollbar = ttk.Scrollbar(self.options_frame, orient="vertical", command=opt_canvas.yview)
        opt_content = tk.Frame(opt_canvas, bg=bg)

        opt_content.bind("<Configure>", lambda e: opt_canvas.configure(scrollregion=opt_canvas.bbox("all")))
        self.opt_canvas_window = opt_canvas.create_window((0, 0), window=opt_content, anchor="nw")
        def _on_opt_canvas_configure(e):
            opt_canvas.itemconfig(self.opt_canvas_window, width=e.width)
        opt_canvas.bind("<Configure>", _on_opt_canvas_configure)
        opt_canvas.configure(yscrollcommand=opt_scrollbar.set)

        def _on_opt_mousewheel(event):
            try:
                delta = int(-1 * (event.delta / 120)) if event.delta else 0
                if delta != 0:
                    opt_canvas.yview_scroll(delta, "units")
            except Exception:
                pass

        def _bind_opt_wheel(e):
            opt_canvas.bind_all("<MouseWheel>", _on_opt_mousewheel)

        def _unbind_opt_wheel(e):
            opt_canvas.unbind_all("<MouseWheel>")

        opt_canvas.bind("<Enter>", _bind_opt_wheel)
        opt_canvas.bind("<Leave>", _unbind_opt_wheel)
        opt_content.bind("<Enter>", _bind_opt_wheel)
        opt_content.bind("<Leave>", _unbind_opt_wheel)

        opt_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=px, pady=10)
        opt_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        tk.Label(opt_content, text=t("options_title"), font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 2))
        tk.Label(opt_content, text=t("options_subtitle"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).pack(anchor="w", pady=(0, 14))

        # 0.3. Window layout: five classic proportions, current layout, proportion range
        card_layout = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card_layout.pack(fill=tk.X, pady=6, padx=2)
        family = ui_font(self).cget("family")
        tk.Label(card_layout, text=f"  {t('opt_layout_title')}", font=(family, 10, "bold"),
                 fg=C["text"], bg=C["card"]).pack(anchor="w", padx=12, pady=(10, 2))
        self.layout_desc_lbl = tk.Label(card_layout, text=t("opt_layout_desc"), font=(family, 8), fg=C["subtext"],
                                        bg=C["card"], wraplength=700, justify=tk.LEFT)
        self.layout_desc_lbl.pack(anchor="w", padx=36, pady=(0, 6))
        self.layout_presets_frame = tk.Frame(card_layout, bg=C["card"])
        self.layout_presets_frame.pack(fill=tk.X, padx=36, pady=(2, 4))
        self.layout_preset_buttons = []
        for n, lay in enumerate(responsive.LAYOUTS, start=1):
            b = MacButton(self.layout_presets_frame, text=f"{t(lay.title_key)}  ·  {lay.preset[0]}×{lay.preset[1]}",
                          variant="secondary", command=lambda k=lay.key: self.apply_layout_preset(k),
                          font=ui_font(self, 9, False))
            self.layout_preset_buttons.append(b)
        self.layout_status_lbl = tk.Label(card_layout, text="", font=(family, 9, "bold"), fg=C["blue"], bg=C["card"])
        self.layout_status_lbl.pack(anchor="w", padx=36, pady=(2, 2))
        self.aspect_lock_var = tk.BooleanVar(value=bool(settings_manager.get_setting("window_aspect_lock", True)))

        def _on_aspect_toggle():
            settings_manager.set_setting("window_aspect_lock", bool(self.aspect_lock_var.get()))
            self._apply_aspect_lock(bool(self.aspect_lock_var.get()))

        tk.Checkbutton(card_layout, text=f"  {t('opt_layout_aspect')}", variable=self.aspect_lock_var,
                       font=(family, 9), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
                       activebackground=C["card"], activeforeground=C["blue"], command=_on_aspect_toggle,
                       wraplength=640, justify=tk.LEFT).pack(anchor="w", padx=32, pady=(0, 10))

        responsive.Flow(self.layout_presets_frame, left=self.layout_preset_buttons,
                        gap=int(6 * self._ui_scale()))

        # 0.4. View: GUI profiles (SystemProfile) pinned above the list / groups / WorkSpace views (17)
        card_view = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card_view.pack(fill=tk.X, pady=6, padx=2)
        tk.Label(card_view, text=f"  🖼 {t('opt_view_title')}", font=(family, 10, "bold"),
                 fg=C["text"], bg=C["card"]).pack(anchor="w", padx=12, pady=(10, 2))
        self.sp_pin_top_var = tk.BooleanVar(value=bool(settings_manager.get_setting(SP_PIN_TOP_KEY, True)))
        tk.Checkbutton(card_view, text=f"  {t('opt_sp_pin_top')}", variable=self.sp_pin_top_var,
                       font=(family, 9), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
                       activebackground=C["card"], activeforeground=C["blue"],
                       command=self._on_pin_top_toggled, wraplength=640, justify=tk.LEFT,
                       ).pack(anchor="w", padx=32, pady=(0, 2))
        tk.Label(card_view, text=t("opt_sp_pin_top_desc"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 10))

        # 0.45. On-Bridge via chains (stage 2): move the classic On-Bridge proxies to their service chains
        card_onbridge = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card_onbridge.pack(fill=tk.X, pady=6, padx=2)
        tk.Label(card_onbridge, text=f"  ⛓ {t('opt_onbridge_title')}", font=(family, 10, "bold"),
                 fg=C["text"], bg=C["card"]).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(card_onbridge, text=t("opt_onbridge_desc"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 6))
        self.onbridge_migrate_btn = MacButton(card_onbridge, text=f"⛓ {t('onbridge_migrate_menu')}",
                                              variant="secondary", command=self._onbridge_migrate_flow,
                                              font=ui_font(self, 9, False))
        self.onbridge_migrate_btn.pack(anchor="w", padx=36, pady=(0, 6))
        # SystemProfile chains never through Russian / Belarusian IPs (on by default; off only after a warning)
        self.chains_geo_block_var = tk.BooleanVar(value=VlessApp._chains_geo_block_on(self))
        tk.Checkbutton(card_onbridge, text=t("opt_sp_geo_block"), variable=self.chains_geo_block_var,
                       font=(family, 9, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
                       activebackground=C["card"], activeforeground=C["blue"], wraplength=640, justify=tk.LEFT,
                       command=lambda: VlessApp._on_chains_geo_block_toggled(self)).pack(anchor="w", padx=32, pady=(0, 2))
        tk.Label(card_onbridge, text=t("opt_sp_geo_block_desc"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 10))

        # 0.5. Start port for new proxies (manual "Add" and subscriptions)
        card_port = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card_port.pack(fill=tk.X, pady=6, padx=2)

        port_row = tk.Frame(card_port, bg=C["card"])
        port_row.pack(fill=tk.X, padx=12, pady=(10, 2))
        tk.Label(
            port_row, text=f"  {t('opt_start_port_title')}", font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"],
        ).pack(side=tk.LEFT)
        self.start_port_var = tk.StringVar(value=str(subscriptions.get_start_port()))
        start_port_entry = tk.Entry(
            port_row, textvariable=self.start_port_var, font=("Consolas", 10), width=7, justify=tk.CENTER,
            bg=C["overlay"], fg=C["text"], insertbackground=C["text"], relief=tk.FLAT,
        )
        start_port_entry.pack(side=tk.LEFT, padx=(8, 6), ipady=2)
        start_port_entry.bind("<Return>", lambda e: self._save_start_port())
        tk.Button(
            port_row, text=t("btn_save_start_port"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=2, cursor="hand2", command=self._save_start_port,
        ).pack(side=tk.LEFT)
        self.start_port_status = tk.Label(port_row, text="", font=("Segoe UI", 8, "bold"), fg=C["green"], bg=C["card"])
        self.start_port_status.pack(side=tk.LEFT, padx=(8, 0))
        tk.Label(
            card_port, text=t("opt_start_port_desc", min=subscriptions.MIN_START_PORT, max=subscriptions.MAX_START_PORT),
            font=("Segoe UI", 8), fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 1. Force Port Takeover
        card1 = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card1.pack(fill=tk.X, pady=6, padx=2)

        self.force_port_var = tk.BooleanVar(value=settings_manager.get_setting("force_port_takeover", True))
        cb1 = tk.Checkbutton(
            card1, text=f"  {t('opt_force_port_takeover_title')}", variable=self.force_port_var,
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"],
            command=lambda: settings_manager.set_setting("force_port_takeover", self.force_port_var.get()),
        )
        cb1.pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card1, text=t("opt_force_port_takeover_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 2. Launch with Windows
        card2 = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card2.pack(fill=tk.X, pady=6, padx=2)

        self.launch_at_startup_var = tk.BooleanVar(value=settings_manager.get_setting("launch_at_startup", False))
        cb2 = tk.Checkbutton(
            card2, text=f"  {t('opt_launch_at_startup_title')}", variable=self.launch_at_startup_var,
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"],
            command=lambda: self._set_launch_at_startup(self.launch_at_startup_var.get()),
        )
        cb2.pack(anchor="w", padx=12, pady=(10, 2))
        if not autostart.is_supported():
            cb2.config(state=tk.DISABLED)
        tk.Label(
            card2, text=t("opt_launch_at_startup_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 3. Start in Tray
        card3 = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card3.pack(fill=tk.X, pady=6, padx=2)

        self.start_tray_var = tk.BooleanVar(value=settings_manager.get_setting("start_minimized_tray", True))
        cb3 = tk.Checkbutton(
            card3, text=f"  {t('opt_start_minimized_tray_title')}", variable=self.start_tray_var,
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"],
            command=lambda: self._set_start_minimized_tray(self.start_tray_var.get()),
        )
        cb3.pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card3, text=t("opt_start_minimized_tray_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 3a. Open the new interface (web view) by default (SPEC main 15, host_web/launch.py)
        from host_web import launch as _web_launch
        card3a = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card3a.pack(fill=tk.X, pady=6, padx=2)
        self.webui_default_var = tk.BooleanVar(value=_web_launch.wants_web())
        tk.Checkbutton(
            card3a, text=f"  {_web_launch.text('opt_title')}", variable=self.webui_default_var,
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"],
            command=lambda: self._set_webui_default(self.webui_default_var.get()),
        ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card3a, text=_web_launch.text("opt_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 4. Auto-Reconnect on Failure (Watchdog)
        card4 = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card4.pack(fill=tk.X, pady=6, padx=2)

        tk.Label(
            card4, text=f"  {t('opt_watcher_intervals_title')}", font=("Segoe UI", 10, "bold"),
            fg=C["text"], bg=C["card"],
        ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(
            card4, text=t("opt_watcher_intervals_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 6))

        # Reconnect intervals row
        int_row = tk.Frame(card4, bg=C["card"])
        int_row.pack(fill=tk.X, padx=36, pady=(2, 4))

        tk.Label(
            int_row, text=t("opt_reconnect_intervals_lbl"), font=("Segoe UI", 9, "bold"),
            fg=C["text"], bg=C["card"]
        ).pack(side=tk.LEFT, padx=(0, 8))

        curr_intervals = settings_manager.get_setting("reconnect_intervals", settings_manager.DEFAULT_RECONNECT_INTERVALS)
        self.intervals_entry = tk.Entry(
            int_row, font=("Consolas", 10), width=32,
            bg=C["overlay"], fg=C["text"], insertbackground=C["text"],
            relief=tk.FLAT, borderwidth=4,
        )
        self.intervals_entry.pack(side=tk.LEFT, padx=(0, 8))
        self.intervals_entry.insert(0, str(curr_intervals))
        attach_clipboard_and_context_menu(self.intervals_entry)

        def _on_intervals_change(event=None):
            val = self.intervals_entry.get().strip()
            settings_manager.set_setting("reconnect_intervals", val)

        self.intervals_entry.bind("<KeyRelease>", _on_intervals_change)

        def _reset_intervals():
            self.intervals_entry.delete(0, tk.END)
            self.intervals_entry.insert(0, settings_manager.DEFAULT_RECONNECT_INTERVALS)
            settings_manager.set_setting("reconnect_intervals", settings_manager.DEFAULT_RECONNECT_INTERVALS)

        reset_btn = tk.Button(
            int_row, text=t("btn_reset_intervals"), font=("Segoe UI", 8, "bold"),
            bg=C["overlay"], fg=C["yellow"], activebackground=C["hover"], relief=tk.FLAT,
            padx=8, pady=2, command=_reset_intervals,
        )
        reset_btn.pack(side=tk.LEFT)

        tk.Label(
            card4, text=t("opt_reconnect_intervals_desc"), font=("Segoe UI", 8),
            fg=C["muted"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 10))

        # 4.5. Watcher Auto-Rotation: size of the rotation set (auto_rotation.py)
        card_ar = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card_ar.pack(fill=tk.X, pady=6, padx=2)
        tk.Label(card_ar, text=f"  ⟳ {t('opt_auto_rotation_title')}", font=("Segoe UI", 10, "bold"),
                 fg=C["text"], bg=C["card"]).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(card_ar, text=t("opt_auto_rotation_desc"), font=("Segoe UI", 8), fg=C["subtext"], bg=C["card"],
                 wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 6))
        ar_row = tk.Frame(card_ar, bg=C["card"])
        ar_row.pack(fill=tk.X, padx=36, pady=(2, 10))
        self.auto_rotation_spins = {}
        for kind, label in (("vless", "opt_auto_rotation_vless"), ("awg", "opt_auto_rotation_awg")):
            tk.Label(ar_row, text=t(label), font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["card"]
                     ).pack(side=tk.LEFT, padx=(0, 6))
            var = tk.StringVar(value=str(auto_rotation.get_count(kind)))

            def _save_count(*_a, k=kind, v=var):
                if v.get().strip().isdigit():
                    auto_rotation.set_count(k, v.get())

            var.trace_add("write", _save_count)
            spin = tk.Spinbox(ar_row, from_=0, to=auto_rotation.MAX_COUNT, textvariable=var, width=5,
                              font=("Consolas", 10), justify=tk.CENTER, bg=C["overlay"], fg=C["text"],
                              buttonbackground=C["overlay"], insertbackground=C["text"], relief=tk.FLAT)
            spin.pack(side=tk.LEFT, padx=(0, 18), ipady=2)
            self.auto_rotation_spins[kind] = spin

        # 5. TelegramProxy Virtual Socket Port
        card5 = tk.Frame(opt_content, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        card5.pack(fill=tk.X, pady=6, padx=2)

        tk.Label(
            card5, text=f"✈️  {t('opt_tg_proxy_port_title')}",
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"],
        ).pack(anchor="w", padx=12, pady=(10, 2))

        tk.Label(
            card5, text=t("opt_tg_proxy_port_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=36, pady=(0, 6))

        tg_port_row = tk.Frame(card5, bg=C["card"])
        tg_port_row.pack(fill=tk.X, padx=36, pady=(2, 10))

        tk.Label(
            tg_port_row, text=t("opt_tg_proxy_port_lbl"), font=("Segoe UI", 9, "bold"),
            fg=C["text"], bg=C["card"],
        ).pack(side=tk.LEFT, padx=(0, 8))

        curr_tg_port = settings_manager.get_telegram_proxy_port()
        self.tg_port_entry = tk.Entry(
            tg_port_row, font=("Consolas", 10), width=12,
            bg=C["overlay"], fg=C["text"], insertbackground=C["text"],
            relief=tk.FLAT, borderwidth=4,
        )
        self.tg_port_entry.pack(side=tk.LEFT, padx=(0, 8))
        self.tg_port_entry.insert(0, str(curr_tg_port))
        attach_clipboard_and_context_menu(self.tg_port_entry)

        def _apply_typed_port(event=None):
            self._tg_port_job = None
            self.apply_telegram_port(self.tg_port_entry.get())

        def _on_tg_port_typing(event=None):
            # applied when typing pauses, not on every key: "9910" must not go through 9, 99, 991
            if event is not None and event.keysym in ("Return", "KP_Enter", "Tab"):
                return
            job = getattr(self, "_tg_port_job", None)
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
            self._tg_port_job = self.after(TG_PORT_APPLY_DELAY_MS, _apply_typed_port)

        self.tg_port_entry.bind("<KeyRelease>", _on_tg_port_typing)
        self.tg_port_entry.bind("<Return>", _apply_typed_port)
        self.tg_port_entry.bind("<KP_Enter>", _apply_typed_port)
        self.tg_port_entry.bind("<FocusOut>", _apply_typed_port)

        def _reset_tg_port():
            self.tg_port_entry.delete(0, tk.END)
            self.tg_port_entry.insert(0, str(settings_manager.DEFAULT_TELEGRAM_PROXY_PORT))
            self.apply_telegram_port(settings_manager.DEFAULT_TELEGRAM_PROXY_PORT)

        reset_tg_btn = tk.Button(
            tg_port_row, text=t("btn_reset_tg_port"), font=("Segoe UI", 8, "bold"),
            bg=C["overlay"], fg=C["peach"], activebackground=C["hover"], relief=tk.FLAT,
            padx=8, pady=2, command=_reset_tg_port,
        )
        reset_tg_btn.pack(side=tk.LEFT)

        self.tg_port_status = tk.Label(tg_port_row, text="", font=("Segoe UI", 8, "bold"), fg=C["green"], bg=C["card"])
        self.tg_port_status.pack(side=tk.LEFT, padx=(10, 0))

        tg_link_row = tk.Frame(card5, bg=C["card"])
        tg_link_row.pack(fill=tk.X, padx=36, pady=(0, 10))
        size = max(16, int(round(16 * float(self.winfo_fpixels("1i")) / 96.0)))
        self._tg_icon_options = telegram_photo(self, size)
        self.tg_link_options_button = tk.Button(
            tg_link_row, image=self._tg_icon_options, compound=tk.LEFT,
            text=f"  {t('btn_copy_tg_link_options')}" if self._tg_icon_options else f"✈  {t('btn_copy_tg_link_options')}",
            font=("Segoe UI", 9, "bold"), bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
            relief=tk.FLAT, padx=10, pady=3, cursor="hand2", command=self._copy_tg_proxy_link,
        )
        self.tg_link_options_button.pack(side=tk.LEFT)

        # Footer note
        tk.Label(
            opt_content, text=t("opt_saved_hint"), font=("Segoe UI", 9, "bold"),
            fg=C["green"], bg=bg,
        ).pack(anchor="w", pady=(14, 4), padx=4)

    # ── Backup & Security Tab ─────────────────────────────────
    def _build_backup_tab(self):
        bg = C["bg"]
        px = 16

        b_canvas = tk.Canvas(self.backup_frame, bg=bg, highlightthickness=0)
        b_scrollbar = ttk.Scrollbar(self.backup_frame, orient="vertical", command=b_canvas.yview)
        b_content = tk.Frame(b_canvas, bg=bg)

        b_content.bind("<Configure>", lambda e: b_canvas.configure(scrollregion=b_canvas.bbox("all")))
        _b_canvas_win = b_canvas.create_window((0, 0), window=b_content, anchor="nw")
        # content follows the window width (a fixed 760 px was a 380 px column at 200% scaling)
        b_canvas.bind("<Configure>", lambda e, c=b_canvas, w=_b_canvas_win: c.itemconfig(w, width=e.width), add="+")
        b_canvas.is_scroll_host = True
        b_canvas.configure(yscrollcommand=b_scrollbar.set)

        b_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=px, pady=10)
        b_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        tk.Label(b_content, text=t("backup_title"), font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 2))
        tk.Label(b_content, text=t("backup_subtitle"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).pack(anchor="w", pady=(0, 10))

        # 1. Master Password Section
        sec1 = tk.LabelFrame(b_content, text=f"  {t('master_pwd_title')}  ", font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=C["card"], relief=tk.GROOVE)
        sec1.pack(fill=tk.X, pady=6, padx=2)

        tk.Label(sec1, text=t("master_pwd_desc"), font=("Segoe UI", 8), fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=10, pady=4)

        pwd_row = tk.Frame(sec1, bg=C["card"])
        pwd_row.pack(fill=tk.X, padx=10, pady=6)

        tk.Label(pwd_row, text=t("lbl_master_pwd"), font=("Segoe UI", 9), fg=C["text"], bg=C["card"]).pack(side=tk.LEFT, padx=(0, 6))

        self.backup_pwd_entry = tk.Entry(
            pwd_row, font=("Consolas", 10), width=28, bg=C["overlay"], fg=C["text"],
            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, show="•"
        )
        self.backup_pwd_entry.pack(side=tk.LEFT, padx=(0, 6))
        saved_pwd = backup_manager.load_backup_password()
        if saved_pwd:
            self.backup_pwd_entry.insert(0, saved_pwd)

        self._backup_pwd_visible = False
        self.eye_pwd_btn = tk.Button(
            pwd_row, text="👁️", font=("Segoe UI", 9), bg=C["overlay"], fg=C["text"],
            relief=tk.FLAT, padx=6, pady=2, command=self._toggle_backup_pwd_visibility,
        )
        self.eye_pwd_btn.pack(side=tk.LEFT, padx=(0, 8))

        save_pwd_btn = tk.Button(
            pwd_row, text=t("btn_save_pwd"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"], relief=tk.FLAT, padx=10, pady=2,
            command=self._save_master_pwd,
        )
        save_pwd_btn.pack(side=tk.LEFT)

        fp_row = tk.Frame(sec1, bg=C["card"])
        fp_row.pack(fill=tk.X, padx=10, pady=(0, 8))

        tk.Label(fp_row, text=t("lbl_pwd_fingerprint"), font=("Segoe UI", 8), fg=C["muted"], bg=C["card"]).pack(side=tk.LEFT, padx=(0, 6))
        self.fp_label = tk.Label(
            fp_row, text=backup_manager.compute_password_fingerprint(saved_pwd) or "—",
            font=("Consolas", 9, "bold"), fg=C["green"] if saved_pwd else C["muted"], bg=C["card"]
        )
        self.fp_label.pack(side=tk.LEFT)

        self.backup_pwd_entry.bind("<KeyRelease>", lambda e: self._on_pwd_key())

        # 2. Backup Folder & Auto-Backup Settings
        sec2 = tk.LabelFrame(b_content, text=f"  {t('lbl_backup_folder')} & {t('lbl_auto_backup')}  ", font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=C["card"], relief=tk.GROOVE)
        sec2.pack(fill=tk.X, pady=6, padx=2)

        # Directory selection row
        dir_row = tk.Frame(sec2, bg=C["card"])
        dir_row.pack(fill=tk.X, padx=10, pady=(8, 4))

        tk.Label(dir_row, text=t("lbl_backup_folder"), font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["card"]).pack(side=tk.LEFT, padx=(0, 6))

        curr_b_dir = str(backup_manager.get_backup_dir())
        self.backup_dir_entry = tk.Entry(
            dir_row, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4,
        )
        self.backup_dir_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))
        self.backup_dir_entry.insert(0, curr_b_dir)
        attach_clipboard_and_context_menu(self.backup_dir_entry)

        browse_btn = tk.Button(
            dir_row, text=t("btn_browse_folder"), font=("Segoe UI", 8, "bold"),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT, padx=10, pady=2,
            command=self._choose_backup_dir,
        )
        browse_btn.pack(side=tk.RIGHT)

        # Auto-backup toggle & interval
        auto_b_row = tk.Frame(sec2, bg=C["card"])
        auto_b_row.pack(fill=tk.X, padx=10, pady=(4, 2))

        self.auto_backup_var = tk.BooleanVar(value=settings_manager.get_setting("auto_backup_enabled", False))
        cb_ab = tk.Checkbutton(
            auto_b_row, text=f"  {t('lbl_auto_backup')}", variable=self.auto_backup_var,
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"],
            command=lambda: settings_manager.set_setting("auto_backup_enabled", self.auto_backup_var.get()),
        )
        cb_ab.pack(side=tk.LEFT)

        # Hours interval input
        int_frame = tk.Frame(auto_b_row, bg=C["card"])
        int_frame.pack(side=tk.LEFT, padx=(16, 0))

        tk.Label(int_frame, text=t("lbl_backup_interval"), font=("Segoe UI", 8, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT, padx=(0, 4))
        self.backup_interval_entry = tk.Entry(
            int_frame, font=("Consolas", 9), width=5, bg=C["overlay"], fg=C["text"],
            insertbackground=C["text"], relief=tk.FLAT, borderwidth=3,
        )
        self.backup_interval_entry.pack(side=tk.LEFT, padx=(0, 10))
        self.backup_interval_entry.insert(0, str(settings_manager.get_setting("backup_interval_hours", 24)))
        self.backup_interval_entry.bind(
            "<KeyRelease>",
            lambda e: settings_manager.set_setting("backup_interval_hours", self.backup_interval_entry.get().strip() or "24")
        )

        last_b_time = settings_manager.get_setting("last_backup_time", "-")
        self.last_backup_time_lbl = tk.Label(
            auto_b_row, text=t("lbl_last_backup_time", time=last_b_time),
            font=("Segoe UI", 8), fg=C["green"] if last_b_time != "-" else C["muted"], bg=C["card"]
        )
        self.last_backup_time_lbl.pack(side=tk.LEFT, padx=6)

        tk.Label(
            sec2, text=t("lbl_auto_backup_desc"), font=("Segoe UI", 8),
            fg=C["subtext"], bg=C["card"], wraplength=700, justify=tk.LEFT,
        ).pack(anchor="w", padx=32, pady=(0, 6))

        # Action buttons row
        btn_action_row = tk.Frame(sec2, bg=C["card"])
        btn_action_row.pack(anchor="w", padx=10, pady=(4, 10))

        tk.Button(
            btn_action_row, text=t("btn_export_hbak"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["green"], activebackground=MAC["dark_btn_hi"], activeforeground=C["green"], highlightthickness=1, highlightbackground=C["green"], highlightcolor=C["green"], relief=tk.FLAT, padx=14, pady=4,
            command=self._export_backup,
        ).pack(side=tk.LEFT, padx=(0, 8))

        tk.Button(
            btn_action_row, text=t("btn_restore_hbak"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["yellow"], activebackground=MAC["dark_btn_hi"], activeforeground=C["yellow"], highlightthickness=1, highlightbackground=C["yellow"], highlightcolor=C["yellow"], relief=tk.FLAT, padx=14, pady=4,
            command=self._restore_backup,
        ).pack(side=tk.LEFT)

        # 3. Available Snapshots in Folder Section
        sec3 = tk.LabelFrame(b_content, text=f"  {t('lbl_available_backups')}  ", font=("Segoe UI", 9, "bold"), fg=C["green"], bg=C["card"], relief=tk.GROOVE)
        sec3.pack(fill=tk.X, pady=6, padx=2)

        sec3_top = tk.Frame(sec3, bg=C["card"])
        sec3_top.pack(fill=tk.X, padx=10, pady=(6, 4))

        tk.Label(sec3_top, text=t("lbl_available_backups"), font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["card"]).pack(side=tk.LEFT)
        tk.Button(
            sec3_top, text=t("btn_refresh_backups"), font=("Segoe UI", 8),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT, padx=8, pady=2,
            command=self._render_available_backups,
        ).pack(side=tk.RIGHT)

        self.backup_list_container = tk.Frame(sec3, bg=C["card"])
        self.backup_list_container.pack(fill=tk.X, padx=10, pady=(2, 8))

        # 4. Danger Zone Section
        sec4 = tk.LabelFrame(b_content, text=f"  {t('danger_title')}  ", font=("Segoe UI", 9, "bold"), fg=C["red"], bg=C["card"], relief=tk.GROOVE)
        sec4.pack(fill=tk.X, pady=8, padx=2)

        tk.Label(sec4, text=t("danger_desc"), font=("Segoe UI", 8), fg=C["red"], bg=C["card"], wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=10, pady=4)

        tk.Button(
            sec4, text=t("btn_wipe_all"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["red"], activebackground=MAC["dark_btn_hi"], activeforeground=C["red"], highlightthickness=1, highlightbackground=C["red"], highlightcolor=C["red"], relief=tk.FLAT, padx=14, pady=4,
            command=self._danger_wipe_all,
        ).pack(anchor="w", padx=10, pady=(4, 10))

        # Initial render of available backups
        self._render_available_backups()

    def _choose_backup_dir(self):
        curr = self.backup_dir_entry.get().strip() or str(backup_manager.DEFAULT_BACKUP_DIR)
        d = filedialog.askdirectory(initialdir=curr, title=t("lbl_backup_folder"))
        if d:
            backup_manager.set_backup_dir(d)
            self.backup_dir_entry.delete(0, tk.END)
            self.backup_dir_entry.insert(0, d)
            self._render_available_backups()

    def _render_available_backups(self):
        for w in self.backup_list_container.winfo_children():
            w.destroy()

        b_dir = self.backup_dir_entry.get().strip() if hasattr(self, "backup_dir_entry") else str(backup_manager.get_backup_dir())
        backups = backup_manager.list_backups_in_dir(b_dir)

        if not backups:
            e_row = tk.Frame(self.backup_list_container, bg=C["card"])
            e_row.pack(fill=tk.X, pady=12)
            tk.Label(
                e_row, text=t("empty_backups_list"),
                font=("Segoe UI", 9), fg=C["subtext"], bg=C["card"]
            ).pack()
            return

        for idx, b in enumerate(backups[:12]):
            row_bg = C["card"] if idx % 2 == 0 else C["overlay"]
            row = tk.Frame(self.backup_list_container, bg=row_bg, height=32)
            row.pack(fill=tk.X, pady=1)

            tk.Label(
                row, text=f"📦 {b['filename']}", font=("Consolas", 9, "bold"),
                fg=C["text"], bg=row_bg, anchor="w"
            ).pack(side=tk.LEFT, padx=8)

            tk.Label(
                row, text=f"{b['size_kb']} KB", font=("Segoe UI", 8),
                fg=C["subtext"], bg=row_bg, width=10, anchor="center"
            ).pack(side=tk.LEFT, padx=4)

            tk.Label(
                row, text=b["modified"], font=("Segoe UI", 8),
                fg=C["subtext"], bg=row_bg, width=18, anchor="w"
            ).pack(side=tk.LEFT, padx=4)

            btn_rest = tk.Button(
                row, text=t("btn_restore_this"), font=("Segoe UI", 8, "bold"),
                bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"],
                relief=tk.FLAT, padx=8, pady=1,
                command=lambda fp=b["filepath"]: self._restore_specific_backup(fp),
            )
            btn_rest.pack(side=tk.RIGHT, padx=8)

    def _restore_specific_backup(self, filepath: str):
        pwd = self.backup_pwd_entry.get().strip()
        if not pwd:
            pwd = simpledialog.askstring("vless2socks", t("lbl_master_pwd"), show="•")
            if not pwd:
                return

        try:
            count = backup_manager.restore_encrypted_backup(filepath, pwd)
            self.stop_all()
            self._load_saved_data()
            self.current_page = 0
            if hasattr(self, "force_restart_var"):
                self.force_restart_var.set(settings_manager.get_setting("force_restart", True))
            if hasattr(self, "auto_reconnect_var"):
                self.auto_reconnect_var.set(settings_manager.get_setting("auto_reconnect", True))
            if hasattr(self, "start_port_var"):
                self.start_port_var.set(str(subscriptions.get_start_port()))
            # Startup flags: checkboxes, tray menu and the Windows Run entry follow the backup
            if hasattr(self, "start_tray_var"):
                self.start_tray_var.set(bool(settings_manager.get_setting("start_minimized_tray", False)))
            if hasattr(self, "webui_default_var"):
                from host_web import launch as _web_launch
                self.webui_default_var.set(_web_launch.wants_web())
            if hasattr(self, "launch_at_startup_var"):
                self.launch_at_startup_var.set(bool(settings_manager.get_setting("launch_at_startup", False)))
            try:
                autostart.sync_from_settings()
            except Exception:
                pass
            self._tray_refresh_menu()
            # The restored Telegram port is what the user had: never "migrate" it later,
            # and move the running dispatcher to it now
            settings_manager.set_setting("telegram_proxy_port_migrated", True)
            restored_tg_port = settings_manager.get_telegram_proxy_port()
            if hasattr(self, "tg_port_entry"):
                try:
                    self.tg_port_entry.delete(0, tk.END)
                    self.tg_port_entry.insert(0, str(restored_tg_port))
                except Exception:
                    pass
            self.apply_telegram_port(restored_tg_port)
            # ...and its language
            restored_lang = settings_manager.get_setting("language", get_current_language())
            if restored_lang != get_current_language():
                self.after_idle(lambda lang=restored_lang: self._apply_language(lang))
            self.refresh_current_page_tabs()
            self.on_groups_changed()  # restored settings.json brings its own groups
            self._update_header_stats()
            self._mod_event("backup_restored", {})    # the mods' files came back too: they re-read them
            messagebox.showinfo("vless2socks", t("restore_success", count=count))
        except Exception as e:
            messagebox.showerror("vless2socks", f"{t('restore_bad_pwd')}\n({e})")

    def _toggle_backup_pwd_visibility(self):
        self._backup_pwd_visible = not self._backup_pwd_visible
        if self._backup_pwd_visible:
            self.backup_pwd_entry.config(show="")
            self.eye_pwd_btn.config(text="🙈")
        else:
            self.backup_pwd_entry.config(show="•")
            self.eye_pwd_btn.config(text="👁️")

    def _on_pwd_key(self):
        pwd = self.backup_pwd_entry.get().strip()
        fp = backup_manager.compute_password_fingerprint(pwd)
        self.fp_label.config(text=fp or "—", fg=C["green"] if fp else C["muted"])

    def _save_master_pwd(self):
        pwd = self.backup_pwd_entry.get().strip()
        if not pwd:
            messagebox.showwarning("vless2socks", t("pwd_empty_warning"))
            return
        backup_manager.save_backup_password(pwd)
        self._on_pwd_key()
        messagebox.showinfo("vless2socks", t("pwd_saved_msg"))

    def _export_backup(self):
        pwd = self.backup_pwd_entry.get().strip()
        if not pwd:
            pwd = simpledialog.askstring("vless2socks", t("lbl_master_pwd"), show="•")
            if not pwd:
                return

        self.save_all()
        target_dir = Path(self.backup_dir_entry.get().strip()) if hasattr(self, "backup_dir_entry") else backup_manager.get_backup_dir()
        try:
            out_file = backup_manager.export_encrypted_backup(pwd, dest_dir=target_dir)
            self._render_available_backups()
            if hasattr(self, "last_backup_time_lbl"):
                now_str = time.strftime("%Y-%m-%d %H:%M:%S")
                self.last_backup_time_lbl.config(text=t("lbl_last_backup_time", time=now_str), fg=C["green"])
            messagebox.showinfo("vless2socks", t("export_success", path=str(out_file)))
        except Exception as e:
            messagebox.showerror("vless2socks", f"Export failed: {e}")

    def _restore_backup(self):
        curr_dir = self.backup_dir_entry.get().strip() if hasattr(self, "backup_dir_entry") else str(backup_manager.get_backup_dir())
        path = filedialog.askopenfilename(
            initialdir=curr_dir,
            title=t("btn_restore_hbak"),
            filetypes=[("Herdr / Vless Backup", "*.hbak"), ("All Files", "*.*")],
        )
        if not path:
            return

        self._restore_specific_backup(path)

    def _danger_wipe_all(self):
        if not messagebox.askyesno(t("danger_title"), t("danger_confirm_1")):
            return

        backup_manager.wipe_all_sensitive_data(stop_all_callback=self.stop_all)
        self._load_saved_data()
        self.current_page = 0
        self.refresh_current_page_tabs()
        self.refresh_overview()
        self._update_header_stats()
        self.backup_pwd_entry.delete(0, tk.END)
        self.fp_label.config(text="—", fg=C["muted"])
        self._render_available_backups()
        messagebox.showinfo("vless2socks", t("danger_wiped_msg"))

    # ── WSL Isolation Guard Tab ──────────────────────────────
    def _build_wsl_isolation_tab(self):
        bg = C["bg"]
        px = 16

        w_canvas = tk.Canvas(self.wsl_iso_frame, bg=bg, highlightthickness=0)
        w_scrollbar = ttk.Scrollbar(self.wsl_iso_frame, orient="vertical", command=w_canvas.yview)
        w_content = tk.Frame(w_canvas, bg=bg)

        w_content.bind("<Configure>", lambda e: w_canvas.configure(scrollregion=w_canvas.bbox("all")))
        _w_canvas_win = w_canvas.create_window((0, 0), window=w_content, anchor="nw")
        # content follows the window width (a fixed 760 px was a 380 px column at 200% scaling)
        w_canvas.bind("<Configure>", lambda e, c=w_canvas, w=_w_canvas_win: c.itemconfig(w, width=e.width), add="+")
        w_canvas.is_scroll_host = True
        w_canvas.configure(yscrollcommand=w_scrollbar.set)

        w_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=px, pady=10)
        w_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        tk.Label(w_content, text=t("wsl_title"), font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(anchor="w", pady=(0, 2))
        tk.Label(w_content, text=t("wsl_subtitle"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg, wraplength=740, justify=tk.LEFT).pack(anchor="w", pady=(0, 10))

        # Status and Controls Card
        card = tk.LabelFrame(w_content, text="  Состояние и параметры сетевого контура  ", font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=C["card"], relief=tk.GROOVE)
        card.pack(fill=tk.X, pady=6, padx=2)

        # Row 1: WSL status & Kernel status
        r1 = tk.Frame(card, bg=C["card"])
        r1.pack(fill=tk.X, padx=12, pady=6)

        tk.Label(r1, text=t("wsl_lbl_status"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_status_lbl = tk.Label(r1, text="Проверка...", font=("Segoe UI", 9), fg=C["yellow"], bg=C["card"])
        self.wsl_status_lbl.pack(side=tk.LEFT, padx=(6, 24))

        tk.Label(r1, text=t("wsl_lbl_kernel"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_kernel_lbl = tk.Label(r1, text="Проверка...", font=("Segoe UI", 9), fg=C["yellow"], bg=C["card"])
        self.wsl_kernel_lbl.pack(side=tk.LEFT, padx=(6, 0))

        # Row 2: Port selector & reachability
        r2 = tk.Frame(card, bg=C["card"])
        r2.pack(fill=tk.X, padx=12, pady=6)

        tk.Label(r2, text=t("wsl_lbl_port"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_port_var = tk.StringVar(value="1015")
        self.wsl_port_ent = tk.Entry(r2, textvariable=self.wsl_port_var, font=("Consolas", 10), width=8, bg=C["overlay"], fg=C["text"], insertbackground=C["text"], relief=tk.FLAT)
        self.wsl_port_ent.pack(side=tk.LEFT, padx=(6, 12))

        tk.Label(r2, text=t("wsl_lbl_port_status"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_port_status_lbl = tk.Label(r2, text="—", font=("Segoe UI", 9), fg=C["muted"], bg=C["card"])
        self.wsl_port_status_lbl.pack(side=tk.LEFT, padx=(6, 20))

        tk.Button(
            r2, text="Взять активный порт прокси", font=("Segoe UI", 8),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT, padx=6, pady=1,
            command=self._wsl_pick_active_port,
        ).pack(side=tk.LEFT)
        responsive.Flow(r2, left=r2.pack_slaves(), gap=int(8 * self._ui_scale()))

        # Row 3: DNS delegation & IP leak status
        r3 = tk.Frame(card, bg=C["card"])
        r3.pack(fill=tk.X, padx=12, pady=6)

        tk.Label(r3, text=t("wsl_lbl_dns"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_dns_lbl = tk.Label(r3, text="—", font=("Segoe UI", 9), fg=C["muted"], bg=C["card"])
        self.wsl_dns_lbl.pack(side=tk.LEFT, padx=(6, 24))

        tk.Label(r3, text=t("wsl_lbl_leak"), font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=C["card"]).pack(side=tk.LEFT)
        self.wsl_leak_lbl = tk.Label(r3, text="—", font=("Segoe UI", 9), fg=C["muted"], bg=C["card"])
        self.wsl_leak_lbl.pack(side=tk.LEFT, padx=(6, 0))

        # Action Buttons Bar
        btn_bar = tk.Frame(w_content, bg=bg)
        btn_bar.pack(fill=tk.X, pady=(10, 8))

        self.wsl_btn_apply = tk.Button(
            btn_bar, text=t("btn_wsl_apply"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["green"], activebackground=MAC["dark_btn_hi"], activeforeground=C["green"], highlightthickness=1, highlightbackground=C["green"], highlightcolor=C["green"], relief=tk.FLAT, padx=12, pady=5,
            command=self._wsl_apply_isolation,
        )
        self.wsl_btn_apply.pack(side=tk.LEFT, padx=(0, 6))

        self.wsl_btn_test = tk.Button(
            btn_bar, text=t("btn_wsl_test"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1, highlightbackground=C["blue"], highlightcolor=C["blue"], relief=tk.FLAT, padx=12, pady=5,
            command=self._wsl_run_diagnostic,
        )
        self.wsl_btn_test.pack(side=tk.LEFT, padx=6)

        self.wsl_btn_remove = tk.Button(
            btn_bar, text=t("btn_wsl_remove"), font=("Segoe UI", 9),
            bg=MAC["dark_btn"], fg=C["red"], activebackground=MAC["dark_btn_hi"], activeforeground=C["red"], highlightthickness=1, highlightbackground=C["red"], highlightcolor=C["red"], relief=tk.FLAT, padx=12, pady=5,
            command=self._wsl_remove_isolation,
        )
        self.wsl_btn_remove.pack(side=tk.LEFT, padx=6)

        self.wsl_btn_refresh = tk.Button(
            btn_bar, text=t("btn_wsl_refresh"), font=("Segoe UI", 9),
            bg=C["overlay"], fg=C["text"], activebackground=C["hover"], relief=tk.FLAT, padx=10, pady=5,
            command=self._wsl_refresh_status,
        )
        self.wsl_btn_refresh.pack(side=tk.LEFT, padx=6)
        responsive.Flow(btn_bar, left=btn_bar.pack_slaves(), gap=int(6 * self._ui_scale()))

        # Audit Log Box
        log_hdr = tk.Frame(w_content, bg=bg)
        log_hdr.pack(fill=tk.X, pady=(8, 2))
        log_title = tk.Label(log_hdr, text="Журнал аудита изоляции и сетевых проверок:", font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg)
        log_clear = tk.Button(
            log_hdr, text=t("btn_wsl_clear_log"), font=("Segoe UI", 8),
            bg=C["overlay"], fg=C["subtext"], activebackground=C["hover"], relief=tk.FLAT, padx=6, pady=1,
            command=self._wsl_clear_log,
        )
        responsive.Flow(log_hdr, left=[log_title], right=[log_clear])

        self.wsl_log_text = scrolledtext.ScrolledText(
            w_content, height=13, font=("Consolas", 9),
            bg="#11111b", fg=C["text"], insertbackground=C["text"],
            relief=tk.FLAT, borderwidth=1,
        )
        self.wsl_log_text.pack(fill=tk.BOTH, expand=True, pady=(2, 10))

        self.wsl_log_text.tag_config("SUCCESS", foreground=C["green"])
        self.wsl_log_text.tag_config("ERROR", foreground=C["red"])
        self.wsl_log_text.tag_config("WARN", foreground=C["yellow"])
        self.wsl_log_text.tag_config("STEP", foreground=C["blue"])
        self.wsl_log_text.tag_config("INFO", foreground=C["text"])
        self.wsl_log_text.tag_config("TIMESTAMP", foreground=C["muted"])

        # Initial refresh
        self._wsl_refresh_status()

    def _wsl_log(self, level: str, msg: str):
        if not hasattr(self, "wsl_log_text") or not self.wsl_log_text:
            return
        def _append():
            try:
                self.wsl_log_text.insert(tk.END, f"[{level:<7}] {msg}\n", level)
                self.wsl_log_text.see(tk.END)
            except Exception:
                pass
        self.after(0, _append)

    def _wsl_clear_log(self):
        if hasattr(self, "wsl_log_text") and self.wsl_log_text:
            self.wsl_log_text.delete("1.0", tk.END)

    def _wsl_pick_active_port(self):
        running_ports = []
        for inst in getattr(self, "instances", []):
            if inst.process and inst.process.poll() is None:
                running_ports.append(inst.port)
        if running_ports:
            chosen = running_ports[0]
            self.wsl_port_var.set(str(chosen))
            self._wsl_log("INFO", f"Выбран активный порт SOCKS5 {chosen} из работающего профиля.")
            self._wsl_refresh_status()
        else:
            messagebox.showinfo("vless2socks", "Нет активных запущенных прокси. Используется порт по умолчанию: 1015.")

    def _wsl_refresh_status(self):
        def _worker():
            try:
                if not HAS_WSL_ISO:
                    self.after(0, lambda: self.wsl_status_lbl.config(text="Модуль не найден", fg=C["red"]))
                    return

                installed = wsl_detector.is_wsl_installed()
                if not installed:
                    self.after(0, lambda: self.wsl_status_lbl.config(text="Не установлен", fg=C["red"]))
                    self.after(0, lambda: self.wsl_kernel_lbl.config(text="Н/Д", fg=C["muted"]))
                    return

                active_distro = wsl_detector.get_active_distro()
                self.after(0, lambda: self.wsl_status_lbl.config(text=f"OK ({active_distro})", fg=C["green"]))

                kernel_iso = firewall_isolate.check_wsl_isolation_active(distro=active_distro)
                if kernel_iso:
                    self.after(0, lambda: self.wsl_kernel_lbl.config(text="🟢 Активна (nftables)", fg=C["green"]))
                else:
                    self.after(0, lambda: self.wsl_kernel_lbl.config(text="⚪ Отключена (Direct IP)", fg=C["subtext"]))

                try:
                    port = int(self.wsl_port_var.get().strip())
                except Exception:
                    port = 1015

                p_ok, lat = isolation_tester.check_port_accessible("127.0.0.1", port, timeout=0.3)
                if not self.winfo_exists():
                    return
                if p_ok:
                    self.after(0, lambda: self.wsl_port_status_lbl.config(text=f"🟢 Доступен ({lat} ms)", fg=C["green"]))
                else:
                    self.after(0, lambda: self.wsl_port_status_lbl.config(text="🔴 Закрыт (Offline)", fg=C["red"]))
            except (RuntimeError, tk.TclError):
                pass
            except Exception as e:
                self._wsl_log("ERROR", f"Ошибка проверки статуса: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def _wsl_apply_isolation(self):
        try:
            port = int(self.wsl_port_var.get().strip())
        except ValueError:
            messagebox.showerror("vless2socks", "Некорректный номер порта.")
            return

        def _worker():
            self._wsl_log("STEP", f"=== Применение изоляции WSL2 на порт {port} ===")
            if not HAS_WSL_ISO:
                self._wsl_log("ERROR", "Модуль wsl-proxy-isolation недоступен.")
                return
            ok = firewall_isolate.apply_wsl_isolation(port=port)
            if ok:
                self._wsl_log("SUCCESS", f"✓ Сетевая тюрьма успешно активирована на порт {port}!")
                self._wsl_log("SUCCESS", f"✓ Переменные окружения socks5h://127.0.0.1:{port} настроены.")
                self.after(0, lambda: messagebox.showinfo("vless2socks", t("wsl_msg_applied")))
            else:
                self._wsl_log("ERROR", "✕ Ошибка применения правил изоляции ядра Linux.")
                self.after(0, lambda: messagebox.showerror("vless2socks", "Ошибка применения правил изоляции."))
            self._wsl_refresh_status()

        threading.Thread(target=_worker, daemon=True).start()

    def _wsl_run_diagnostic(self):
        try:
            port = int(self.wsl_port_var.get().strip())
        except ValueError:
            port = 1015

        def _worker():
            if not HAS_WSL_ISO:
                self._wsl_log("ERROR", "Модуль wsl-proxy-isolation недоступен.")
                return
            self._wsl_log("TIMESTAMP", f"--- Запуск комплексного аудита изоляции (порт {port}) ---")
            res = isolation_tester.run_isolation_audit(
                host="127.0.0.1",
                port=port,
                log_callback=self._wsl_log,
            )

            def _update_ui():
                if res["dns_leak_protected"]:
                    self.wsl_dns_lbl.config(text="🟢 Защищен (socks5h)", fg=C["green"])
                else:
                    self.wsl_dns_lbl.config(text="⚠ Не защищен", fg=C["yellow"])

                if res["direct_leak_detected"]:
                    self.wsl_leak_lbl.config(text="✕ ОБНАРУЖЕНА УТЕЧКА!", fg=C["red"])
                else:
                    self.wsl_leak_lbl.config(text="🛡️ Заблокировано (Zero Leaks)", fg=C["green"])

            self.after(0, _update_ui)
            self._wsl_refresh_status()

        threading.Thread(target=_worker, daemon=True).start()

    def _wsl_remove_isolation(self):
        if not messagebox.askyesno("vless2socks", t("wsl_msg_confirm_remove")):
            return

        def _worker():
            self._wsl_log("STEP", "=== Снятие изоляции WSL2 (восстановление прямого доступа) ===")
            if not HAS_WSL_ISO:
                return
            ok = firewall_isolate.remove_wsl_isolation()
            if ok:
                self._wsl_log("SUCCESS", "✓ Сетевая изоляция снята. Прямой доступ к интернету в WSL2 восстановлен.")
                self.after(0, lambda: messagebox.showinfo("vless2socks", t("wsl_msg_removed")))
            else:
                self._wsl_log("ERROR", "✕ Ошибка при удалении правил.")
            self._wsl_refresh_status()

        threading.Thread(target=_worker, daemon=True).start()

    # ── Localization Tab ──────────────────────────────────────
    def _build_localization_tab(self):
        bg = C["bg"]
        px = 16

        tk.Label(self.loc_frame, text=t("loc_title"), font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(anchor="w", padx=px, pady=(12, 2))
        tk.Label(self.loc_frame, text=t("loc_desc"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg).pack(anchor="w", padx=px, pady=(0, 14))

        opt_frame = tk.Frame(self.loc_frame, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        opt_frame.pack(fill=tk.X, padx=px, pady=6)

        self.lang_var = tk.StringVar(value=get_current_language())

        # Picking a language applies it at once (after this click is handled: the
        # rebuild replaces these very radio buttons)
        on_pick = lambda: self.after_idle(self._apply_language)
        r_en = tk.Radiobutton(
            opt_frame, text=t("lang_en"), variable=self.lang_var, value="en",
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"], padx=14, pady=10,
            command=on_pick,
        )
        r_en.pack(anchor="w")

        r_ru = tk.Radiobutton(
            opt_frame, text=t("lang_ru"), variable=self.lang_var, value="ru",
            font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
            activebackground=C["card"], activeforeground=C["blue"], padx=14, pady=10,
            command=on_pick,
        )
        r_ru.pack(anchor="w")

    # ── Updates (GitHub Releases) ─────────────────────────────
    def _build_update_tab(self):
        bg = C["bg"]
        px = 16
        frame = self.update_frame
        tk.Label(frame, text=t("upd_title"), font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg).pack(
            anchor="w", padx=px, pady=(12, 2))
        tk.Label(frame, text=t("upd_desc"), font=("Segoe UI", 9), fg=C["subtext"], bg=bg, justify=tk.LEFT).pack(
            anchor="w", padx=px, pady=(0, 14))

        card = tk.Frame(frame, bg=C["card"])
        card.pack(fill=tk.X, padx=px, pady=6)
        info = tk.Frame(card, bg=C["card"])
        info.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=14, pady=12)
        self.upd_current_lbl = tk.Label(info, text="", font=("Segoe UI", 10, "bold"), fg=C["text"], bg=C["card"])
        self.upd_current_lbl.pack(anchor="w")
        self.upd_latest_lbl = tk.Label(info, text="", font=("Segoe UI", 10), fg=C["text"], bg=C["card"])
        self.upd_latest_lbl.pack(anchor="w", pady=(4, 0))
        self.upd_status_lbl = tk.Label(info, text="", font=("Segoe UI", 9), fg=C["subtext"], bg=C["card"],
                                       justify=tk.LEFT, wraplength=620)
        self.upd_status_lbl.pack(anchor="w", pady=(6, 0))

        self.upd_tab_btn = MacButton(card, text=t("btn_check_updates"), variant="secondary",
                                     command=self.check_updates_now)
        self.upd_tab_btn.pack(side=tk.RIGHT, padx=14, pady=12)
        self._refresh_update_ui()

    def _update_check_tick(self):
        """Periodic check (every UPDATE_CHECK_INTERVAL_MS)."""
        self.check_updates_now(manual=False)
        self.after(UPDATE_CHECK_INTERVAL_MS, self._update_check_tick)

    def check_updates_now(self, manual: bool = True):
        """Ask GitHub for the latest release in the background."""
        if getattr(self, "_update_checking", False) or getattr(self, "_update_downloading", False):
            return
        self._update_checking = True
        self._update_status = t("upd_checking")
        self._refresh_update_ui()
        proxies = self._subscription_fallback_proxies()

        def work():
            result = updater.check(proxies)
            self.after(0, lambda: self._on_update_result(result, manual))

        submit_background(work)

    def _on_update_result(self, result, manual: bool = False):
        self._update_checking = False
        self._update_result = result
        if result.error:
            self._update_status = t("upd_error", err=result.error)
            self._log(f"⚠️ [Update] {result.error}")
        elif result.available:
            self._update_status = t("upd_available", version=result.latest.version)
            if getattr(self, "_update_announced", "") != result.latest.version:
                self._update_announced = result.latest.version
                self._log(f"⬆ [Update] {result.latest.tag} is out (now {result.current})")
        else:
            self._update_status = t("upd_up_to_date")
        self._refresh_update_ui()

    def update_available(self):
        res = getattr(self, "_update_result", None)
        return res.latest if res is not None and res.available and not res.error else None

    def _refresh_update_ui(self):
        """Header button only while an update is out; the tab button grey "Check" or violet
        "Update version"; the tab's labels."""
        latest = self.update_available()
        busy = getattr(self, "_update_downloading", False)
        hdr = getattr(self, "btn_update_version", None)
        if hdr is not None and hdr.winfo_exists():
            if latest is not None:
                hdr.config(text=f"⬆ {t('btn_update_version')} {latest.version}",
                           state=tk.DISABLED if busy else tk.NORMAL)
                if not hdr.winfo_manager():
                    hdr.pack(side=tk.RIGHT, padx=(0, 6), pady=8, after=self.restart_container)
                    self.after_idle(self._relayout)      # the header row lost room
            elif hdr.winfo_manager():
                hdr.pack_forget()
                self.after_idle(self._relayout)
        btn = getattr(self, "upd_tab_btn", None)
        if btn is not None and btn.winfo_exists():
            if latest is not None:
                btn.config(text=f"⬆ {t('btn_update_version')}", variant="violet", command=self.start_update,
                           state=tk.DISABLED if busy else tk.NORMAL)
            else:
                btn.config(text=t("btn_check_updates"), variant="secondary", command=self.check_updates_now,
                           state=tk.DISABLED if getattr(self, "_update_checking", False) else tk.NORMAL)
        res = getattr(self, "_update_result", None)
        for name, text in (
            ("upd_current_lbl", t("upd_current", version=updater.current_version())),
            ("upd_latest_lbl", t("upd_latest", version=(res.latest.version if res and res.latest else "—"),
                                 when=(time.strftime("%H:%M", time.localtime(res.checked_at)) if res else "—"))),
            ("upd_status_lbl", getattr(self, "_update_status", t("upd_not_checked"))),
        ):
            lbl = getattr(self, name, None)
            if lbl is not None and lbl.winfo_exists():
                lbl.config(text=text)

    def start_update(self):
        """"Update version": confirm, download the .exe, swap it in and restart."""
        import os
        latest = self.update_available()
        if latest is None or getattr(self, "_update_downloading", False):
            return
        if not FROZEN:
            # running from the source tree: there is no .exe to replace
            if messagebox.askyesno(t("app_title"), t("upd_source_tree", version=latest.version, url=latest.page_url)):
                import webbrowser
                webbrowser.open(latest.page_url)
            return
        if not messagebox.askyesno(t("app_title"), t("upd_confirm", version=latest.version)):
            return
        self._update_downloading = True
        self._update_status = t("upd_downloading", pct=0)
        self._refresh_update_ui()
        proxies = self._subscription_fallback_proxies()
        target = sys.executable
        dest = os.path.join(updater.download_dir(), f"vless2socks-{latest.version}.exe")

        def progress(done, total):
            if total:
                pct = int(done * 100 / total)
                if pct != getattr(self, "_update_pct", -1) and pct % 5 == 0:
                    self._update_pct = pct
                    self.after(0, lambda p=pct: self._set_update_status(t("upd_downloading", pct=p)))

        def work():
            try:
                updater.download(latest, dest, proxies, progress=progress)
                updater.launch_swap(dest, target)
            except Exception as err:
                self.after(0, lambda e=err: self._on_update_failed(e))
                return
            self.after(0, self._on_update_ready)

        # its own thread: a slow download must not hold a slot of the shared background
        # pool (geo lookups, killswitch checks)
        threading.Thread(target=work, name="update-download", daemon=True).start()

    def _set_update_status(self, text: str):
        self._update_status = text
        self._refresh_update_ui()

    def _on_update_failed(self, err):
        self._update_downloading = False
        self._set_update_status(t("upd_failed", err=err))
        self._log(f"⚠️ [Update] {err}")
        messagebox.showerror(t("app_title"), t("upd_failed", err=err))

    def _on_update_ready(self):
        self._set_update_status(t("upd_restarting"))
        self._log("⬆ [Update] downloaded; restarting into the new version")
        self.after(300, self._exit)

    def _apply_language(self, lang: Optional[str] = None):
        """Switch the interface language now. Tabs that were opened are rebuilt in the new
        language; tabs never opened stay unbuilt and come up in it when first opened."""
        selected = lang or (self.lang_var.get() if hasattr(self, "lang_var") else get_current_language())
        if selected == get_current_language():
            return
        save_language_preference(selected)

        self.title(t("app_title"))
        frames = [
            ("nav_overview", self.overview_frame, self._build_overview_tab),
            ("nav_mods", self.mods_frame, None),
            ("nav_proxies", self.proxies_frame, self._build_proxies_tab),
            ("nav_options", self.options_frame, self._build_options_tab),
            ("nav_backup", self.backup_frame, self._build_backup_tab),
            ("nav_wsl_isolation", self.wsl_iso_frame, self._build_wsl_isolation_tab),
            ("nav_localization", self.loc_frame, self._build_localization_tab),
            ("nav_update", self.update_frame, self._build_update_tab),
        ]
        pending = getattr(self, "_pending_tab_builders", [])
        for key, frame, builder in frames:
            self.nav_notebook.tab(frame, text=t(key))
            if builder is None or builder in pending:
                continue                      # not built yet: it will be, in the new language
            for widget in frame.winfo_children():
                widget.destroy()
            self._run_tab_builder(builder)
        self._build_profiles_tab()           # the Моды row: tab titles and pages of the mods

        self._update_header_stats()
        if hasattr(self, "btn_restart_services") and self.btn_restart_services and self.btn_restart_services.winfo_exists():
            self.btn_restart_services.config(text=f"🔄 {t('btn_restart_services')}")
        self._rows_cache = None          # labels changed language: rebuild the variants
        self.after_idle(self._relayout)
        if HAS_TRAY and hasattr(self, "_tray_icon") and self._tray_icon:
            self._tray_icon.menu = self._build_tray_menu()
        self.update_tray_icon()

    # ── Global Actions & Startup Routines ─────────────────────
    def autostart_configured_proxies(self):
        """Auto-start all proxies with valid URLs if autostart option is enabled."""
        to_start = []
        for inst in self.instances:
            url = inst.cfg.get("url", "").strip()
            if (url.startswith("vless://") or url.startswith("socks5://") or url.startswith("socks://") or url.startswith("wireguard://") or url.startswith("wg://") or url.startswith(("openvpn://", "ovpn://", "amneziawg://", "awg://"))) and not inst.running:
                to_start.append(inst)
        # Non-blocking and throttled: a few at a time instead of every proxy in the same instant
        started_count = self.start_proxies_throttled(to_start)
        if started_count > 0:
            self.refresh_overview()
            self.update_tray_icon()
            self._update_header_stats()
        self._update_telegram_dispatcher_pool()

    def _join_shown_workspace(self, cfgs) -> None:
        """A proxy created while a WorkSpace is shown joins it by itself (SPEC 17.1). Otherwise the shown
        WorkSpace narrows every Overview view, and the new proxy is in none of them (seen 03.11.2026: :1307
        and :1308 missing from "Списком" and from their group PaidSocks)."""
        ws = proxy_watcher.scope_ws()
        if ws is None:
            return
        for cfg in cfgs:
            workspaces.set_proxy(cfg, ws["id"], True)

    def add_new_instance(self):
        """Add a new proxy instance."""
        used_ports = set()
        for inst in self.instances:
            _, p_str = inst.get_listen()
            try:
                used_ports.add(int(p_str))
            except ValueError:
                pass
        try:
            free_port = subscriptions.allocate_ports(1, subscriptions.get_start_port(), used_ports, is_port_free)[0]
        except subscriptions.SubscriptionError:
            free_port = find_free_port(subscriptions.get_start_port(), exclude=used_ports)

        base = load_base_config()
        base["listen"] = f"127.0.0.1:{free_port}"
        base["url"] = ""

        max_order = max([inst.get_order() for inst in self.instances], default=0.0)
        next_order = float(int(max_order + 1.0)) if float(max_order + 1.0).is_integer() else (max_order + 1.0)
        base["order"] = int(next_order) if next_order.is_integer() else next_order
        base["name"] = f"Proxy {int(next_order)}" if next_order.is_integer() else f"Proxy {next_order}"

        if free_port == 1015:
            base["killswitch"] = True
            base["name"] = "System Proxy"
            base["order"] = 0

        self._join_shown_workspace([base])                  # SPEC 17.1: a new proxy joins the shown WorkSpace
        new_id = self._next_global_id()
        new_inst = ProxyInstance(self, base, new_id)
        self.instances.append(new_inst)
        self.sort_instances()

        self.current_page = (len(self.instances) - 1) // PAGE_SIZE
        self.save_all()
        self._ensure_chrome_instances([free_port])          # SPEC 19.3: every new proxy gets its Chrome
        self.refresh_current_page_tabs()
        self.refresh_overview()
        self._update_header_stats()

        tab_idx_on_page = (len(self.instances) - 1) % PAGE_SIZE
        self.nav_notebook.select(self.proxies_frame)
        self._ensure_tab_built(self.proxies_frame)
        self.refresh_current_page_tabs()
        if tab_idx_on_page < len(self.sub_notebook.tabs()):
            self.sub_notebook.select(tab_idx_on_page)

    # ── Batch add of .conf (conf_batch_dialog.py) ─────────────
    def open_conf_batch_dialog(self):
        """One window per application: a second call raises it."""
        dlg = getattr(self, "_conf_batch_dialog", None)
        if dlg is not None and dlg.alive():
            dlg.raise_window()
            return dlg
        from conf_batch_dialog import ConfBatchDialog
        self._conf_batch_dialog = ConfBatchDialog(self, self.add_conf_batch, existing=self._conf_batch_existing,
                                                  colors=C, scale=self._ui_scale())
        return self._conf_batch_dialog

    def _conf_batch_existing(self) -> list[tuple[str, str]]:
        return [(inst.get_display_name(), str(inst.cfg.get("url", ""))) for inst in self.instances]

    def add_conf_batch(self, items) -> list:
        """Stopped proxies from conf_batch.ConfItem: what the WireGuard / AmneziaWG editor saves is the link and the
        name, the type follows from the link. Ports are allocated before anything is created, so a shortage changes
        nothing. Written once; explicit flags keep a proxy on 1030 or named "...worproxy..." a plain one."""
        import conf_batch
        items = [item for item in items if item.url and not item.error]
        if not items:
            return []
        used_ports: set[int] = set()
        for inst in self.instances:
            try:
                used_ports.add(int(inst.get_listen()[1]))
            except ValueError:
                pass
        try:
            ports = subscriptions.allocate_ports(len(items), subscriptions.get_start_port(), used_ports, is_port_free)
        except subscriptions.SubscriptionError:
            ports = []
            for _ in items:
                ports.append(find_free_port(subscriptions.get_start_port(), exclude=used_ports | set(ports)))

        conf_batch.unique_names(items, [inst.get_display_name() for inst in self.instances])
        base = load_base_config()
        first_order = float(int(max((inst.get_order() for inst in self.instances), default=0.0))) + 1.0
        cfgs = []
        for offset, (item, port) in enumerate(zip(items, ports)):
            cfg = subscriptions.build_proxy_config(base, _url_with_remark(item.url, item.name), port,
                                                   first_order + offset, None, "")
            cfg.pop(subscriptions.SUB_CFG_KEY, None)
            cfg["name"] = item.name
            cfgs.append(cfg)
        self._join_shown_workspace(cfgs)                    # SPEC 17.1: a new proxy joins the shown WorkSpace
        created = []
        for cfg in cfgs:
            inst = ProxyInstance(self, cfg, self._next_global_id())
            self.instances.append(inst)
            created.append(inst)

        self.sort_instances()
        self.save_all()
        self._ensure_chrome_instances(ports)                # SPEC 19.3: every new proxy gets its Chrome
        self.refresh_current_page_tabs()
        self.refresh_overview()
        self._update_header_stats()
        self._log(t("cb_log_added", n=len(created), ports=", ".join(map(str, ports))))
        return created

    # ── Subscriptions ─────────────────────────────────────────
    def open_subscription_dialog(self):
        dlg = getattr(self, "_subscription_dialog", None)
        if dlg is not None and dlg.winfo_exists():
            dlg.lift()
            dlg.focus_force()
            return
        self._subscription_dialog = SubscriptionDialog(self)

    def _subscription_fallback_proxies(self) -> list[str]:
        """HTTP inbounds of running proxies (System Proxy first): routes to fetch a
        subscription through when the direct connection is blocked."""
        running = [inst for inst in self.instances if inst.running]
        running.sort(key=lambda inst: not inst.is_system_proxy())
        return [f"http://127.0.0.1:{inst.get_http_port()}" for inst in running]

    def add_subscription_proxies(
        self,
        url: str,
        links: list[str],
        group_id: Optional[str],
        new_group_name: Optional[str] = None,
        start_after: bool = False,
    ) -> dict:
        """Create ready-to-start vless proxies for `links` on free ports from the start port up.

        Ports are allocated before anything is created, so a shortage changes nothing.
        """
        used_ports: set[int] = set()
        for inst in self.instances:
            try:
                used_ports.add(int(inst.get_listen()[1]))
            except ValueError:
                pass
        ports = subscriptions.allocate_ports(len(links), subscriptions.get_start_port(), used_ports, is_port_free)

        if new_group_name:
            group = proxy_groups.create_group(new_group_name)
        else:
            group = proxy_groups.get_group(group_id)
        gid = group["id"] if group else None
        record = subscriptions.record_subscription(url, subscriptions.TYPE_VLESS, gid, len(links))

        base = load_base_config()
        max_order = max((inst.get_order() for inst in self.instances), default=0.0)
        first_order = float(int(max_order)) + 1.0
        created: list[ProxyInstance] = []
        for offset, (link, port) in enumerate(zip(links, ports)):
            cfg = subscriptions.build_proxy_config(base, link, port, first_order + offset, gid, record["id"])
            self._join_shown_workspace([cfg])               # SPEC 17.1: a new proxy joins the shown WorkSpace
            inst = ProxyInstance(self, cfg, self._next_global_id())
            self.instances.append(inst)
            created.append(inst)

        self.sort_instances()
        self.save_all()
        self._ensure_chrome_instances(ports)                # SPEC 19.3: every new proxy gets its Chrome
        self.refresh_current_page_tabs()
        self.on_groups_changed()
        self._update_header_stats()
        self._log(f"🔗 [Subscription] Added {len(created)} vless proxies on ports {ports[0]}-{ports[-1]}")

        if start_after:
            for inst in created:
                inst.start_async()
        return {
            "instances": created,
            "ports": ports,
            "group_id": gid,
            "group_name": group["name"] if group else t("group_unsorted"),
            "subscription": record,
        }

    def _next_global_id(self) -> int:
        """Id for a new proxy. Ids name the instances/.instance_<id>.json config files, so after a
        deletion len(instances) may belong to a live proxy; max + 1 never does."""
        return max((inst.global_id for inst in self.instances), default=-1) + 1

    def remove_instance(self, inst: ProxyInstance):
        if inst in self.instances:
            self.instances.remove(inst)
        self.save_all()
        self.refresh_current_page_tabs()
        self.refresh_overview()
        self._update_header_stats()
        self.update_tray_icon()

    def start_proxies_throttled(self, instances: list, on_launched=None) -> int:
        """Start proxies at most START_CONCURRENCY at a time, the next one as soon as a
        start finishes. Launching dozens together started every launcher, xray and
        helper tool in the same instant. Returns how many were queued. Nodes reserved by a chain are left out
        (Start all, a group's start, autostart, the Watcher): one log line names them.
        on_launched(inst, ok): once per queued proxy when its start is over (started, failed, refused, skipped)."""
        reserved = [i for i in instances if not i.running and node_reserved(i)]
        if reserved:
            self._log("🔒 [Reserve] Не запускаются (резерв цепочки): "
                      + ", ".join(f"{i.get_display_name()} ({i.reserve_reason()})" for i in reserved))
        pending = deque(inst for inst in instances
                        if not inst.running and not inst.is_transitioning and not node_reserved(inst))
        queued = len(pending)
        lock = threading.Lock()
        state = {"active": 0}
        if queued:
            self._start_queue_busy = True

        def report(inst, ok):
            if on_launched is not None:
                try:
                    on_launched(inst, ok)
                except Exception:
                    pass

        def launch_next():
            while True:
                with lock:
                    if not pending and state["active"] == 0 and getattr(self, "_start_queue_busy", False):
                        self._start_queue_busy = False
                        self._start_queue_idle_at = time.monotonic()
                    if state["active"] >= START_CONCURRENCY or not pending:
                        return
                    inst = pending.popleft()
                    skipped = inst not in self.instances or inst.running or inst.is_transitioning
                    if not skipped:
                        state["active"] += 1
                if skipped:
                    report(inst, bool(getattr(inst, "running", False)))
                    continue
                done = {"v": False}

                def finish(*args, d=done, inst=inst):
                    with lock:
                        if d["v"]:
                            return
                        d["v"] = True
                        state["active"] -= 1
                    report(inst, bool(args[0]) if args else bool(getattr(inst, "running", False)))
                    # "Started" means the launcher process exists; give its own start-up a moment
                    self.after(START_SPACING_MS, launch_next)

                try:
                    inst.start_async(callback=finish)
                except Exception as err:
                    self._log(f"⚠️ [Start] {inst.get_display_name()}: {err}")
                if not inst.is_transitioning:
                    finish()                    # refused (no URL...) or already done
                else:
                    self.after(20000, finish)   # a start that never reports back must not hold a slot

        launch_next()
        return queued

    def start_all(self):
        """Asynchronously start all proxies that are not running without blocking GUI."""
        self.start_proxies_throttled(list(self.instances))
        self.update_tray_icon()
        self._update_header_stats()

    def restart_all(self):
        """IPC RESTART: hot restart of the running proxies (stopped ones stay stopped), throttled, without blocking GUI."""
        running = [i for i in self.instances if i.running and not i.is_transitioning]
        self._log(f"🔄 [IPC] RESTART: restarting {len(running)} running proxies")
        if running:
            self.restart_proxies_throttled(running)

    def stop_all(self):
        """Asynchronously stop all proxies that are running without blocking GUI."""
        for inst in self.instances:
            if (inst.running or inst.process) and not inst.is_transitioning:
                inst.stop_async()
        self.update_tray_icon()
        self._update_header_stats()

    def refresh_all_geo(self):
        """"Refresh all geo": every proxy, or only the open WorkSpace's (17)."""
        for inst in self._scope_instances():
            inst.check_geo_now()

    def request_save(self, delay_ms: int = 1000):
        """Save instances.json soon, once for a whole burst (e.g. dozens of proxies starting)."""
        if threading.current_thread() is not threading.main_thread():
            self.after(0, lambda: self.request_save(delay_ms))
            return
        if getattr(self, "_save_pending", False):
            return
        self._save_pending = True

        def do_save():
            self._save_pending = False
            self.save_all()
        try:
            self.after(delay_ms, do_save)
        except Exception:
            self._save_pending = False
            self.save_all()

    def save_all(self):
        # a new / copied proxy gets its permanent service name before it is written (SPEC 21)
        service_names.ensure_proxy_sids([inst.cfg for inst in self.instances])
        data = [inst.get_config() for inst in self.instances]
        save_instances(data)

    def _update_header_stats(self):
        """Refresh the "Accounts | Active" counter once per burst of state changes."""
        if threading.current_thread() is not threading.main_thread():
            try:
                self.after(0, self._update_header_stats)
            except Exception:
                pass
            return
        if getattr(self, "_header_stats_pending", False):
            return
        self._header_stats_pending = True
        try:
            self.after_idle(self._update_header_stats_now)
        except Exception:
            self._update_header_stats_now()

    def _update_header_stats_now(self):
        self._header_stats_pending = False
        if not self._tk_shown():
            self._header_stats_stale = True      # 19.11.2026 (CPU): counted on <Map>
            return
        row = getattr(self, "_rows_cache", {}).get("top") if getattr(self, "_rows_cache", None) else None
        if row is not None:
            try:
                row.items[1].variants = self._count_variants()
                self.count_label.config(text=row.items[1].variant(row.level))
                return
            except tk.TclError:
                pass
        scope = self._scope_instances()
        running = sum(1 for inst in scope if inst.running)
        total = len(scope)
        try:
            if hasattr(self, "count_label") and self.count_label and self.count_label.winfo_exists():
                self.count_label.config(text=t("count_summary", total=total, running=running))
        except Exception:
            pass

    # ── RestartServices Feature & Dropdown Menu ───────────────
    def toggle_restart_services_menu(self):
        """Toggle slide-down context menu with RestartServices settings."""
        if self._restart_menu_open:
            self.close_restart_services_menu()
        else:
            self.open_restart_services_menu()

    def open_restart_services_menu(self):
        """Open sleek slide-down dropdown menu containing checkboxes for RestartServices."""
        if self._restart_menu_open:
            return

        if self.restart_menu_win and self.restart_menu_win.winfo_exists():
            try:
                self.restart_menu_win.destroy()
            except Exception:
                pass

        self._restart_menu_open = True
        if hasattr(self, "btn_restart_arrow") and self.btn_restart_arrow and self.btn_restart_arrow.winfo_exists():
            self.btn_restart_arrow.config(text="▲")

        # Create borderless toplevel popup
        self.restart_menu_win = tk.Toplevel(self)
        # hidden until it is placed: measuring the content (update_idletasks) used to draw
        # the whole menu for a moment at the window manager's default spot, top-left
        self.restart_menu_win.withdraw()
        self.restart_menu_win.overrideredirect(True)
        self.restart_menu_win.attributes("-topmost", True)
        self.restart_menu_win.configure(bg=C["border"])

        # Border frame (accent outline)
        border_frame = tk.Frame(self.restart_menu_win, bg=C["blue"], padx=1, pady=1)
        border_frame.pack(fill=tk.BOTH, expand=True)

        inner = tk.Frame(border_frame, bg=C["card"], padx=12, pady=10)
        inner.pack(fill=tk.BOTH, expand=True)

        # 1. Title / Header
        header = tk.Frame(inner, bg=C["card"])
        header.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            header, text=f"⚙️  {t('restart_menu_title')}",
            font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["card"]
        ).pack(side=tk.LEFT)

        # Separator line
        sep = tk.Frame(inner, bg=C["overlay"], height=1)
        sep.pack(fill=tk.X, pady=(0, 8))

        # Checkboxes: WSL, WorkProxy, SystemProxy, TelegramProxy
        chk_opts = [
            (f"🐧  {t('lbl_restart_wsl')}", self.restart_wsl_var, C["yellow"], "wsl"),
            (f"💼  {t('lbl_restart_work_proxy')}", self.restart_work_proxy_var, C["teal"], "work"),
            (f"⚙️  {t('lbl_restart_system_proxy')}", self.restart_system_proxy_var, C["blue"], "system"),
            (self._telegram_menu_label(), self.restart_telegram_proxy_var, C["peach"], "telegram"),
        ]

        def _restart_single(service):
            self.close_restart_services_menu()
            self.restart_single_service(service)

        for label_text, var, accent_color, service in chk_opts:
            row = tk.Frame(inner, bg=C["card"], cursor="hand2")
            row.pack(fill=tk.X, pady=3)

            lbl = tk.Label(
                row, text=label_text, font=("Segoe UI", 9, "bold"),
                fg=accent_color, bg=C["card"], cursor="hand2",
            )
            lbl.pack(side=tk.LEFT)
            if service == "telegram":
                self._restart_menu_tg_label = lbl      # kept current while the menu is open

            # Link-like hover: underline + red while the pointer is over the label
            lbl.bind("<Enter>", lambda e, l=lbl: l.config(font=("Segoe UI", 9, "bold underline"), fg=C["red"]))
            lbl.bind("<Leave>", lambda e, l=lbl, c=accent_color: l.config(font=("Segoe UI", 9, "bold"), fg=c))

            cb = OrangeCheckbox(
                row, variable=var,
                bg=C["card"],
                orange_color=C["orange"],
                size=18,
                command=self._on_restart_flags_changed,
            )
            cb.pack(side=tk.RIGHT)

            # Clicking the label restarts only this service; the checkbox (and empty row area) toggles the flag
            lbl.bind("<Button-1>", lambda e, s=service: _restart_single(s))
            row.bind("<Button-1>", lambda e, c=cb: c._toggle())

        # Footer Hint (wraps to the rows' width, set below once they are measured)
        hint_lbl = tk.Label(
            inner, text=t("restart_menu_hint"),
            font=("Segoe UI", 7), fg=C["subtext"], bg=C["card"],
            justify=tk.LEFT,
        )
        hint_lbl.pack(anchor="w", pady=(8, 0))
        self._restart_menu_hint = hint_lbl

        # Geometry & Coordinates positioning
        self.update_idletasks()
        try:
            arrow_rx = self.btn_restart_arrow.winfo_rootx()
            arrow_rw = self.btn_restart_arrow.winfo_width()
            main_ry = self.btn_restart_services.winfo_rooty()
            main_h = self.btn_restart_services.winfo_height()

            target_w, target_h = self._restart_menu_size()
            popup_x = max(self.winfo_rootx(), (arrow_rx + arrow_rw) - target_w)
            popup_y = main_ry + main_h + 3
        except Exception:
            popup_x = self.winfo_rootx() + 300
            popup_y = self.winfo_rooty() + 50
            target_w, target_h = self._restart_menu_size()
        self.after(RESTART_MENU_TG_REFRESH_MS, self._refresh_restart_menu_telegram)

        # Smooth slide-down unfolding animation
        self.restart_menu_win.geometry(f"{target_w}x4+{popup_x}+{popup_y}")
        self.restart_menu_win.deiconify()

        def _slide_step(step=1, total_steps=7):
            if not self._restart_menu_open or not self.restart_menu_win or not self.restart_menu_win.winfo_exists():
                return
            h = int(target_h * (step / total_steps))
            self.restart_menu_win.geometry(f"{target_w}x{h}+{popup_x}+{popup_y}")
            if step < total_steps:
                self.after(12, lambda: _slide_step(step + 1, total_steps))

        _slide_step()

        # Auto-dismiss watcher if parent window state is not normal (e.g. iconic / minimized / hidden)
        def _check_parent_state():
            if not getattr(self, "_restart_menu_open", False):
                return
            if not self.restart_menu_win or not self.restart_menu_win.winfo_exists():
                return
            try:
                if self.state() != "normal":
                    self.close_restart_services_menu()
                    return
            except Exception:
                self.close_restart_services_menu()
                return
            self.after(150, _check_parent_state)

        _check_parent_state()

        # Dismiss when clicked outside
        def _on_global_click(event):
            if not self._restart_menu_open or not self.restart_menu_win or not self.restart_menu_win.winfo_exists():
                return
            try:
                wx, wy = event.x_root, event.y_root
                px, py = self.restart_menu_win.winfo_rootx(), self.restart_menu_win.winfo_rooty()
                pw, ph = self.restart_menu_win.winfo_width(), self.restart_menu_win.winfo_height()
                ax, ay = self.btn_restart_arrow.winfo_rootx(), self.btn_restart_arrow.winfo_rooty()
                aw, ah = self.btn_restart_arrow.winfo_width(), self.btn_restart_arrow.winfo_height()

                if (px <= wx <= px + pw and py <= wy <= py + ph) or (ax <= wx <= ax + aw and ay <= wy <= ay + ah):
                    return
                self.close_restart_services_menu()
            except Exception:
                self.close_restart_services_menu()

        self.bind_all("<Button-1>", _on_global_click, add="+")

    def close_restart_services_menu(self):
        """Close slide-down context menu."""
        self._restart_menu_tg_label = None
        self._restart_menu_open = False
        if hasattr(self, "btn_restart_arrow") and self.btn_restart_arrow and self.btn_restart_arrow.winfo_exists():
            try:
                self.btn_restart_arrow.config(text="▼")
            except Exception:
                pass
        if hasattr(self, "restart_menu_win") and self.restart_menu_win:
            try:
                if self.restart_menu_win.winfo_exists():
                    self.restart_menu_win.destroy()
            except Exception:
                pass
        self.restart_menu_win = None

    def _on_main_unmap(self, event=None):
        """Dismiss dropdown context menu if main window is unmapped / minimized."""
        if event is None or event.widget == self:
            if getattr(self, "_restart_menu_open", False):
                self.close_restart_services_menu()

    def _on_main_deactivate(self, event=None):
        """Dismiss dropdown context menu if application loses focus to another window."""
        if getattr(self, "_restart_menu_open", False):
            self.close_restart_services_menu()

    def _on_restart_flags_changed(self):
        """Persist checkbox choices when modified by user."""
        wsl = bool(self.restart_wsl_var.get())
        work = bool(self.restart_work_proxy_var.get())
        sys_p = bool(self.restart_system_proxy_var.get())
        tg_p = bool(self.restart_telegram_proxy_var.get())
        settings_manager.set_restart_services_flags(wsl, work, sys_p, tg_p)

    def execute_restart_services(self, only: Optional[str] = None):
        """Restart all services whose checkboxes are currently checked (WSL, WorkProxy, SystemProxy, TelegramProxy).

        With ``only`` ("wsl" / "work" / "system" / "telegram") restart just that service, ignoring the checkboxes.
        """
        if only:
            wsl = only == "wsl"
            work = only == "work"
            sys_p = only == "system"
            tg_p = only == "telegram"
        else:
            wsl = bool(self.restart_wsl_var.get())
            work = bool(self.restart_work_proxy_var.get())
            sys_p = bool(self.restart_system_proxy_var.get())
            tg_p = bool(self.restart_telegram_proxy_var.get())

        if not (wsl or work or sys_p or tg_p):
            messagebox.showinfo(
                "RestartServices",
                t("msg_restart_no_selection"),
                parent=self,
            )
            return

        # Open / bring up the transparent HUD monitor in bottom-right corner
        def _ensure_hud():
            if not getattr(self, "restart_hud_win", None) or not self.restart_hud_win.winfo_exists():
                self.restart_hud_win = RestartHUDWindow(self)
            else:
                try:
                    self.restart_hud_win.deiconify()
                    self.restart_hud_win.lift()
                    self.restart_hud_win.in_progress = True
                    self.restart_hud_win.countdown_sec = RestartHUDWindow.AUTO_CLOSE_SEC
                    self.restart_hud_win.status_badge.config(text="🔄 ...", fg=C["yellow"])
                except Exception:
                    pass

        self.after(0, _ensure_hud)

        # Everything that reads widget state happens here, on the GUI thread; the worker only waits and logs.
        # Collect every proxy instance to restart (an instance with several flags is restarted once).
        groups = []
        if work:
            groups.append(("WorkProxy", lambda i: i.is_work_proxy()))
        if sys_p:
            groups.append(("SystemProxy", lambda i: i.is_system_proxy()))
        if tg_p:
            groups.append(("TelegramProxy", lambda i: i.is_telegram_proxy()))

        targets = []
        counts = {}
        for group_name, belongs in groups:
            cnt = 0
            for inst in self.instances:
                if belongs(inst):
                    cnt += 1
                    if inst not in targets:
                        targets.append(inst)
            counts[group_name] = cnt

        if tg_p:
            try:
                from vless2socks import telegram_proxy
                telegram_proxy.get_tg_dispatcher().set_pool(
                    list(self.instances) + self._telegram_chain_entries(probe=False))
            except Exception as err:
                self._log(f"⚠️ [RestartServices] TelegramProxy pool update warning: {err}")

        def _finish_hud(text):
            try:
                if getattr(self, "restart_hud_win", None) and self.restart_hud_win.winfo_exists():
                    self.restart_hud_win.set_finished(text)
            except Exception:
                pass

        self._set_restart_button_busy(True)
        self._restart_services_busy = True               # SERVICES_RESTART of a mod is refused meanwhile
        which = [name for name, on in (("wsl", wsl), ("work", work), ("system", sys_p), ("telegram", tg_p)) if on]

        def _worker():
            restarted_items = []
            try:
                # 1. Kick all proxy restarts at once: each instance stops/starts in its own worker thread
                all_done = threading.Event()
                remaining = [len(targets)]
                done_lock = threading.Lock()

                def _one_done(_ok=None):
                    with done_lock:
                        remaining[0] -= 1
                        if remaining[0] <= 0:
                            all_done.set()

                def _kick():
                    for inst in targets:
                        try:
                            if inst.is_transitioning:
                                self._log(f"⚠️ [RestartServices] {inst.get_display_name()} is busy, skipped.")
                                _one_done()
                                continue
                            inst.restart_async(callback=_one_done)
                        except Exception as err:
                            self._log(f"⚠️ [RestartServices] Proxy restart warning: {err}")
                            _one_done()

                if targets:
                    self._log(f"🔄 [RestartServices] Restarting {len(targets)} proxy instance(s) in parallel...")
                    self.after(0, _kick)
                else:
                    all_done.set()

                # 2. WSL restarts in this thread while the proxies restart in theirs
                if wsl:
                    self._log("🔄 [RestartServices] Restarting WSL...")
                    ok, msg = restart_wsl()
                    if ok:
                        restarted_items.append("WSL")
                        self._log("✅ [RestartServices] WSL successfully restarted.")
                    else:
                        self._log(f"⚠️ [RestartServices] {msg}")

                if not all_done.wait(timeout=RESTART_PROXIES_TIMEOUT_SEC):
                    self._log(f"⚠️ [RestartServices] {remaining[0]} proxy instance(s) did not confirm restart in time.")

                for group_name, cnt in counts.items():
                    if group_name != "TelegramProxy":
                        restarted_items.append(f"{group_name} ({cnt})")
                        self._log(f"✅ [RestartServices] Restarted {cnt} {group_name} instance(s).")

                # 3. TelegramProxy dispatcher: pool after the restarts (ports / flags may have
                # changed), port from the settings; the upstream changes only if it is dead
                if tg_p:
                    cnt = counts.get("TelegramProxy", 0)
                    try:
                        active = self._sync_telegram_dispatcher()
                        via = f"{active['host']}:{active['port']}" if active else "—"
                        self._log(f"✈️ [RestartServices] TelegramProxy :{settings_manager.get_telegram_proxy_port()} → {via}")
                    except Exception as err:
                        self._log(f"⚠️ [RestartServices] TelegramProxy dispatcher restart warning: {err}")
                    restarted_items.append(f"TelegramProxy ({cnt})" if cnt else "TelegramProxy")
                    self._log(f"✅ [RestartServices] Restarted TelegramProxy ({cnt} instance(s)).")

                self.after(500, self.refresh_overview)
                self.after(500, self._update_header_stats)
                summary_str = ", ".join(restarted_items) if restarted_items else "Done"
                self._log(f"🎉 [RestartServices] Finished restarting: {summary_str}.")
                self.after(0, lambda: self._set_restart_button_success(summary_str))
                self.after(0, lambda: _finish_hud(summary_str))
                self.after(0, lambda: self._mod_event("services_restarted", {"which": which}))
            except Exception as e:
                self._log(f"❌ [RestartServices] Error: {e}")
                self.after(0, lambda: self._set_restart_button_busy(False))
                self.after(0, lambda: _finish_hud("Error"))
            finally:
                self._restart_services_busy = False

        threading.Thread(target=_worker, daemon=True).start()

    def after(self, ms, func=None, *args):
        """Thread-safe ``after``: calls made from worker threads are queued and scheduled by the GUI thread."""
        if func is not None and threading.current_thread() is not threading.main_thread():
            pending = getattr(self, "_ui_queue", None)
            if pending is not None:
                pending.put((ms, func, args))
                return None
        return super().after(ms, func, *args)

    def _drain_ui_queue(self):
        """GUI-thread pump for callbacks queued by worker threads through ``after``. 19.11.2026 (CPU): adaptive -
        20 ms right after work came, then the gap doubles up to UI_QUEUE_IDLE_MS while the queue stays empty."""
        got = False
        try:
            while True:
                ms, func, args = self._ui_queue.get_nowait()
                got = True
                try:
                    super().after(ms, func, *args)
                except Exception:
                    pass
        except queue.Empty:
            pass
        except Exception:
            pass
        finally:
            gap = UI_QUEUE_POLL_MS if got else min(UI_QUEUE_IDLE_MS, getattr(self, "_ui_queue_gap", UI_QUEUE_POLL_MS) * 2)
            self._ui_queue_gap = gap
            super().after(gap, self._drain_ui_queue)

    def _tk_shown(self) -> bool:
        """19.11.2026 (CPU): is the Tk main window on screen? Hidden to tray / minimized / never shown (the web view
        is the main window) - redraws are skipped and done once on <Map> (_on_main_map)."""
        if getattr(self, "_hidden", False):
            return False
        try:
            return self.state() not in ("withdrawn", "iconic")
        except Exception:
            return True

    def _on_main_map(self, event=None):
        """The Tk window came back on screen: draw what was skipped while it was hidden."""
        if event is not None and event.widget is not self:
            return
        if getattr(self, "_overview_stale", False):
            self._overview_stale = False
            self.refresh_overview()
        if getattr(self, "_header_stats_stale", False):
            self._header_stats_stale = False
            self._update_header_stats()

    def _log(self, msg: str):
        """Application-level logger for background service operations."""
        if threading.current_thread() is not threading.main_thread():
            # The HUD and the WSL log are widgets: hand the line over to the GUI thread
            try:
                self.after(0, self._log, msg)
            except Exception:
                pass
            return
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            # a cp1251 console (started from a .bat) cannot print emoji: never let a log line
            # break the caller
            enc = getattr(sys.stdout, "encoding", None) or "ascii"
            print(line.encode(enc, "replace").decode(enc, "replace"), flush=True)
        except Exception:
            pass
        try:
            if hasattr(self, "_wsl_log"):
                self._wsl_log("INFO", msg)
        except Exception:
            pass
        try:
            if getattr(self, "restart_hud_win", None) and self.restart_hud_win.winfo_exists():
                self.restart_hud_win.log(msg)
        except Exception:
            pass

    def _set_restart_button_busy(self, busy: bool):
        """Update button state during background restart operations."""
        if not hasattr(self, "btn_restart_services") or not self.btn_restart_services or not self.btn_restart_services.winfo_exists():
            return
        if busy:
            self.btn_restart_services.config(
                text=f"⏳ {t('msg_restart_in_progress')}", state=tk.DISABLED, variant="secondary",
            )
        else:
            self.btn_restart_services.config(
                text=f"🔄 {t('btn_restart_services')}", state=tk.NORMAL, variant="primary",
            )

    def _set_restart_button_success(self, text: str):
        """Briefly show success badge on button before reverting to normal."""
        if not hasattr(self, "btn_restart_services") or not self.btn_restart_services or not self.btn_restart_services.winfo_exists():
            return
        self.btn_restart_services.config(text=f"✅ {text}", state=tk.NORMAL, variant="success")
        self.after(2500, lambda: self._set_restart_button_busy(False))

    # ── System Tray ───────────────────────────────────────────
    def _build_tray_menu(self):
        """Build tray context menu with RestartServices and its settings submenu."""
        from host_web import launch as _web_launch       # "🌐 Новый интерфейс" (main window web UI)
        return pystray.Menu(
            pystray.MenuItem(t("tray_show"), self._show_from_tray, default=True),
            pystray.MenuItem(_web_launch.text("btn"), lambda: self.after(0, lambda: _web_launch.open_main_webui(self))),
            pystray.MenuItem(_web_launch.text("old_view"), self._show_tk_from_tray),
            pystray.MenuItem(f"🎛 {t('tray_mods')}", pystray.Menu(*self._tray_mod_items()),
                             visible=lambda _: bool(getattr(self, "_mods", None))),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                f"🚀 {t('tray_launch_at_startup')}",
                self._tray_toggle_launch_at_startup,
                checked=lambda _: bool(settings_manager.get_setting("launch_at_startup", False)),
                enabled=autostart.is_supported(),
            ),
            pystray.MenuItem(
                f"📥 {t('tray_start_minimized')}",
                self._tray_toggle_start_minimized,
                checked=lambda _: bool(settings_manager.get_setting("start_minimized_tray", False)),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(f"🔄 {t('btn_restart_services')}", self._tray_restart_services),
            pystray.MenuItem(f"✈️ {t('lbl_restart_telegram_proxy')}", self._tray_restart_telegram_proxy),
            pystray.MenuItem(
                lambda _: f"🐧 {t('lbl_wsl_watchdog')}: {self._wsl_watchdog_status_text()}",
                self._tray_toggle_wsl_watchdog,
                checked=lambda _: bool(settings_manager.get_setting("wsl_watchdog_enabled", True)),
            ),
            pystray.MenuItem(
                f"⚙️ {t('restart_menu_title')}",
                pystray.Menu(
                    pystray.MenuItem(
                        f"🐧 {t('lbl_restart_wsl')}",
                        self._tray_toggle_wsl,
                        checked=lambda _: bool(settings_manager.get_setting("restart_wsl", True)),
                    ),
                    pystray.MenuItem(
                        f"💼 {t('lbl_restart_work_proxy')}",
                        self._tray_toggle_work_proxy,
                        checked=lambda _: bool(settings_manager.get_setting("restart_work_proxy", True)),
                    ),
                    pystray.MenuItem(
                        f"⚙️ {t('lbl_restart_system_proxy')}",
                        self._tray_toggle_system_proxy,
                        checked=lambda _: bool(settings_manager.get_setting("restart_system_proxy", True)),
                    ),
                    pystray.MenuItem(
                        f"✈️ {t('lbl_restart_telegram_proxy')}",
                        self._tray_toggle_telegram_proxy,
                        checked=lambda _: bool(settings_manager.get_setting("restart_telegram_proxy", True)),
                    ),
                ),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(t("tray_exit"), self._exit_from_tray),
        )

    def _setup_tray(self):
        if not HAS_TRAY:
            return

        menu = self._build_tray_menu()
        self._tray_icon = pystray.Icon(
            "vless2socks",
            icon=make_tray_icon("gray"),
            title="vless2socks",
            menu=menu,
        )
        self._tray_shown = self._tray_shown_color = None     # a new icon: the next update sets it
        self._tray_thread = threading.Thread(target=self._tray_icon.run, daemon=True)
        self._tray_thread.start()

    def _tray_restart_services(self, icon=None, item=None):
        """Trigger RestartServices from system tray context menu."""
        self.after(0, self.execute_restart_services)

    def _tray_restart_telegram_proxy(self, icon=None, item=None):
        """Restart only TelegramProxy (flagged instances + dispatcher) from system tray context menu."""
        self.after(0, lambda: self.restart_single_service("telegram"))

    def _set_launch_at_startup(self, enabled: bool):
        """Persist "Launch with Windows" and mirror it to the Run entry; keep checkbox and tray in sync."""
        ok = autostart.set_enabled(bool(enabled))
        var = getattr(self, "launch_at_startup_var", None)
        if var is not None:
            var.set(bool(enabled))
        if not ok and autostart.is_supported():
            self._log(f"⚠️ {t('opt_launch_at_startup_failed')}")
        self._tray_refresh_menu()

    def _set_webui_default(self, enabled: bool):
        """Settings "Открывать новый интерфейс по умолчанию" (settings.json "webui_default", SPEC main 15)."""
        from host_web import launch as _web_launch
        settings_manager.set_setting(_web_launch.SETTING, bool(enabled))
        var = getattr(self, "webui_default_var", None)
        if var is not None and bool(var.get()) != bool(enabled):
            var.set(bool(enabled))
        self._log(f"🌐 [GUI] {_web_launch.SETTING} = {bool(enabled)}")

    def _set_start_minimized_tray(self, enabled: bool):
        """Persist "Start in tray"; keep checkbox and tray in sync."""
        settings_manager.set_setting("start_minimized_tray", bool(enabled))
        var = getattr(self, "start_tray_var", None)
        if var is not None:
            var.set(bool(enabled))
        self._tray_refresh_menu()

    def _tray_toggle_launch_at_startup(self, icon=None, item=None):
        new_val = not bool(settings_manager.get_setting("launch_at_startup", False))
        self.after(0, lambda: self._set_launch_at_startup(new_val))

    def _tray_toggle_start_minimized(self, icon=None, item=None):
        new_val = not bool(settings_manager.get_setting("start_minimized_tray", False))
        self.after(0, lambda: self._set_start_minimized_tray(new_val))

    def _tray_toggle_telegram_proxy(self, icon=None, item=None):
        cur = bool(settings_manager.get_setting("restart_telegram_proxy", True))
        new_val = not cur
        settings_manager.set_setting("restart_telegram_proxy", new_val)
        self.restart_telegram_proxy_var.set(new_val)
        if self._tray_icon:
            self._tray_icon.update_menu()

    def restart_single_service(self, service: str):
        """Restart one RestartServices entry ("wsl" / "work" / "system" / "telegram") regardless of the checkboxes."""
        # A restart is already running (main button is disabled while busy)
        if self.btn_restart_services and str(self.btn_restart_services["state"]) == tk.DISABLED:
            return
        self.execute_restart_services(only=service)

    def _tray_toggle_wsl_watchdog(self, icon=None, item=None):
        new_val = not bool(settings_manager.get_setting("wsl_watchdog_enabled", True))
        settings_manager.set_setting("wsl_watchdog_enabled", new_val)
        self.wsl_watchdog.set_enabled(new_val)
        if self._tray_icon:
            self._tray_icon.update_menu()

    def _wsl_watchdog_status_text(self) -> str:
        watchdog = getattr(self, "wsl_watchdog", None)
        if not watchdog or not watchdog.enabled:
            return "off"
        state = watchdog.get_state()
        return "recovering" if state["recovering"] else state["status"]

    def _tray_refresh_menu(self):
        try:
            if self._tray_icon:
                self._tray_icon.update_menu()
        except Exception:
            pass

    def _tray_mod_items(self) -> list:
        """Tray submenu "Mods": one item per enabled mod."""
        lang = get_current_language()
        return [pystray.MenuItem(f"{m.icon} {m.title(lang)}", self._tray_open_mod(m.id))
                for m in getattr(self, "_mods", None) or []]

    def _tray_open_mod(self, mod_id: str):
        def run(icon=None, item=None):               # pystray counts the arguments: exactly these two
            self.after(0, lambda: self.open_mod(mod_id))
        return run

    def _tray_notify(self, message: str):
        """Balloon from the tray icon; safe from any thread, silent when there is no tray."""
        try:
            if self._tray_icon:
                self._tray_icon.notify(message[:250], "vless2socks")
        except Exception:
            pass

    def _tray_toggle_wsl(self, icon=None, item=None):
        cur = bool(settings_manager.get_setting("restart_wsl", True))
        new_val = not cur
        settings_manager.set_setting("restart_wsl", new_val)
        self.restart_wsl_var.set(new_val)
        if self._tray_icon:
            self._tray_icon.update_menu()

    def _tray_toggle_work_proxy(self, icon=None, item=None):
        cur = bool(settings_manager.get_setting("restart_work_proxy", True))
        new_val = not cur
        settings_manager.set_setting("restart_work_proxy", new_val)
        self.restart_work_proxy_var.set(new_val)
        if self._tray_icon:
            self._tray_icon.update_menu()

    def _tray_toggle_system_proxy(self, icon=None, item=None):
        cur = bool(settings_manager.get_setting("restart_system_proxy", True))
        new_val = not cur
        settings_manager.set_setting("restart_system_proxy", new_val)
        self.restart_system_proxy_var.set(new_val)
        if self._tray_icon:
            self._tray_icon.update_menu()

    def update_tray_icon(self):
        if threading.current_thread() is not threading.main_thread():
            try:
                self.after(0, self.update_tray_icon)
            except Exception:
                pass
            return
        if not self._tray_icon:
            return
        running = sum(1 for inst in self.instances if inst.running and inst.healthy)
        total_running = sum(1 for inst in self.instances if inst.running)
        if running > 0:
            color, title = "green", t("tray_running", count=running)
        elif total_running > 0:
            color, title = "yellow", t("tray_starting")
        else:
            color, title = "red", t("tray_stopped")
        # setting the icon writes an .ico and calls the shell: only when it changed (a start wave asks per proxy)
        if getattr(self, "_tray_shown", None) != (color, title):
            self._tray_shown = (color, title)
            if getattr(self, "_tray_shown_color", None) != color:
                self._tray_shown_color = color
                self._tray_icon.icon = make_tray_icon(color)
            self._tray_icon.title = title
        self._update_header_stats()

    def _hide_to_tray(self):
        self.close_restart_services_menu()
        if HAS_TRAY and self._tray_icon:
            self.withdraw()
            self._hidden = True
        else:
            self._exit()

    def _ipc_on_show(self):
        try:
            self.after(0, self._show_main_view)          # a second start / SHOW: web or Tk (SPEC main 15)
        except Exception:
            pass

    def _ipc_on_restart(self):
        try:
            self.after(0, self.restart_all)
        except Exception:
            pass

    def _ipc_on_refresh(self):
        """REFRESH / UPDATE_VENDOR_C: redraw; the live mods are asked to re-read their data and push."""
        try:
            self.after(0, self._refresh_views)
        except Exception:
            pass

    def _ipc_on_command(self, name: str, args: list) -> str:
        """Host IPC commands with arguments (MODS_STAGE4_PLAN.md 5.0), from the IPC thread; the reply is one
        line of JSON. Mods' pushes are parsed here, node commands run on the GUI thread."""
        if name in ("MOD_HELLO", "MOD_LIST"):            # read manifests/settings only: not via the GUI thread
            return mod_host.ipc_reply(name, args, app_version=APP_VERSION)
        if name == "MOD_CARDS":                          # parsed and stored here; only the redraw is on the GUI thread
            return self._ipc_mod_cards(args)
        if name == "MOD_NODE_TAGS":
            return self._ipc_mod_node_tags(args)
        if name == "NODE_SET_ON_BRIDGE":
            if len(args) != 2 or args[1] not in ("0", "1"):
                return json.dumps({"ok": False, "error": "bad arguments"})
            return self._ipc_on_gui(lambda: self._ipc_node_on_bridge(args[0], args[1] == "1"))
        if name == "ONBRIDGE_MIGRATE":
            return self._ipc_onbridge_migrate(list(args))
        if name == "NODE_CHAIN_BRIDGE":
            parsed = parse_chain_bridge_args(args)
            if parsed is None:
                return json.dumps({"ok": False, "error": "bad arguments"})
            return self._ipc_on_gui(lambda: self._ipc_node_chain_bridge(*parsed))
        if name == "NODE_RESERVE":
            parsed = parse_node_reserve_args(args)
            if parsed is None:
                return json.dumps({"ok": False, "error": "bad arguments"})
            return self._ipc_on_gui(lambda: self._ipc_node_reserve(*parsed))
        if name == "WEB":                                 # the main window web UI (host_web/, webui_proto)
            import host_web
            return host_web.handle(self, args[0] if args else "")
        if name == "NODE_DELETE":
            sids = [str(a) for a in args]
            if not sids or any(not s or any(c.isspace() for c in s) for s in sids):
                return json.dumps({"ok": False, "error": "bad arguments"})
            return self._ipc_on_gui(lambda: self._ipc_node_delete(sids))
        return self._ipc_node_command(name, args)

    def _ipc_node_delete(self, sids: list) -> str:
        """NODE_DELETE <Proxy-n> [<Proxy-n> ...] (mod "Цепочки", copies of AmneziaWG, MODS_CONTRACT.md "Mod chains"):
        delete these proxies like the UI does (_remove_instances), without a dialog - the mod asked the user. Unknown,
        protected (pinned) and chain-reserved nodes are refused; a request that would leave no proxy is refused whole.
        Reply: {"ok": true, "deleted": [sid], "refused": [{"sid", "reason"}]} | {"ok": false, "error"}."""
        members, deleted, refused = [], [], []
        for sid in dict.fromkeys(sids):                  # each sid once, order kept
            found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
            if len(found) != 1:
                refused.append({"sid": sid, "reason": "no such node" if not found else "sid is not unique"})
                continue
            inst = found[0]
            reason = self._node_lock_reason(inst) or (inst.reserve_reason() if inst.is_reserved() else "")
            if reason:
                refused.append({"sid": sid, "reason": str(reason)})
                continue
            members.append(inst)
            deleted.append(sid)
        if members and len(members) >= len(self.instances):     # at least one proxy stays (msg_cannot_close_last)
            return json.dumps({"ok": False, "error": "cannot delete the last proxy", "refused": refused},
                              ensure_ascii=False)
        if members:
            self._selected = getattr(self, "_selected", set()) - set(members)
            names = ", ".join(i.get_display_name() for i in members[:15])
            more = f" … +{len(members) - 15}" if len(members) > 15 else ""
            self._log(f"🗑 [Chains] NODE_DELETE: {len(members)} proxies deleted ({names}{more})")
            self._remove_instances(members)
        return json.dumps({"ok": True, "deleted": deleted, "refused": refused}, ensure_ascii=False)

    def _ipc_node_reserve(self, sid: str, cid: str, name: str = "") -> str:
        """NODE_RESERVE <Proxy-n> <chain-N> [<chain name>] | <Proxy-n> - 0 (mod "Цепочки", MODS_CONTRACT.md
        "Fastest favorites with reserved exits"): the chain reserves the node for its exit (a running node is
        stopped, no start path brings it up) / releases it (the node is not started by itself).
        Reply: {"ok": true, "stopped": bool} | {"ok": false, "error": "<reason>"}."""
        found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
        if len(found) != 1:
            return json.dumps({"ok": False, "error": "no such node" if not found else "sid is not unique",
                               "sid": sid}, ensure_ascii=False)
        try:
            stopped = found[0].set_chain_reserve(cid, name)
        except ValueError as err:
            return json.dumps({"ok": False, "error": str(err), "sid": sid}, ensure_ascii=False)
        return json.dumps({"ok": True, "sid": sid, "stopped": bool(stopped)}, ensure_ascii=False)

    def _ipc_node_chain_bridge(self, sid: str, cid: str, port: int) -> str:
        """NODE_CHAIN_BRIDGE <Proxy-n> <chain-N> <port> | <Proxy-n> - 0 (mod "Цепочки", MODS_CONTRACT.md "Exit node"):
        the node rides the chain through its bridge port / no longer. Reply: ok, sid, restarted."""
        found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
        if len(found) != 1:
            return json.dumps({"ok": False, "error": "no such node" if not found else "sid is not unique",
                               "sid": sid}, ensure_ascii=False)
        restarted = found[0].set_chain_bridge(cid, port)
        return json.dumps({"ok": True, "sid": sid, "restarted": bool(restarted)}, ensure_ascii=False)

    def _ipc_ip_fields(self, node: "ProxyInstance") -> dict:
        """IP part of a node for the Пульт (15.4, 16): the IP shown (checked now or last confirmed), when it was
        confirmed, the globe state, and for On-Bridge nodes the bridge part with its own icon state."""
        v = node.ip_view()
        out = {"ip_shown": v["ip"], "ip_at": v["updated_at"], "ip_confirmed": v["confirmed"],
               "on_bridge": shows_bridge(node)}
        if shows_bridge(node):
            b = node.bridge_view()
            out["bridge"] = {"via": b["via"], "ip": b["ip"], "at": b["checked_at"], "port": b["checked_port"],
                             "name": b["checked_name"], "confirmed": b["confirmed"], "direct": b["direct"],
                             "summary": node.bridge_summary()}
        return out

    def _ipc_node_on_bridge(self, sid: str, on: bool) -> str:
        """NODE_SET_ON_BRIDGE <Proxy-n> <0|1> (the SystemProfile card's On-Bridge item): since stage 2 the same as
        "⛓ On-Bridge через цепочку" in the card menu - the node's service chain is made / removed
        (_onbridge_set_many; nothing restarts here, the mod chains moves the node). The node is found only by its
        service name (21.5), exactly one; a bridge itself cannot be On-Bridge (15). Reply: sid, port, on_bridge
        (= has its service chain), chain (its id or ""), running, restarting (always false)."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
        if len(found) != 1:
            return reply(False, error="no such node" if not found else "sid is not unique", sid=sid)
        node = found[0]
        if on and node.is_bridge_node():
            return reply(False, error="node is a bridge", sid=sid)
        if on and node.onbridge_refusal() and not node.has_onbridge_chain():
            return reply(False, error=node.onbridge_refusal(), sid=sid)        # OpenVPN: no classic fall back
        res = self._onbridge_set_many([node], on)
        if res["errors"]:
            return reply(False, error=res["errors"][0][1], sid=sid)
        ob = node.onbridge_chain()
        return reply(True, sid=sid, port=node.cfg.get("listen", ""), on_bridge=ob is not None,
                     chain=(ob or {}).get("id", ""), running=bool(node.running), restarting=False)

    def _on_power_resume(self):
        self._log("⚡ [PowerWatcher] System resumed from sleep. Scheduling self-recovery in 2.5s...")
        if getattr(self, "wsl_watchdog", None):
            self.wsl_watchdog.note_resume()
        try:
            self.after(2500, self._perform_power_recovery)
        except Exception:
            pass

    def _perform_power_recovery(self):
        self._log("⚡ [PowerWatcher] Re-healing proxies and restoring tray icon after sleep...")
        self._reinit_tray()
        for inst in list(self.instances):
            try:
                if inst.running or inst._should_run:
                    inst._upstream_failures = 0
                    inst._last_tunnel_probe = 0.0
                    self._log(f"⚡ [PowerWatcher] Restarting active proxy {inst.cfg.get('name', '')}...")
                    inst.restart(blocking=False)
            except Exception as e:
                self._log(f"⚠️ [PowerWatcher] Error restarting {inst.cfg.get('name', '')}: {e}")
        self.refresh_overview()
        self.update_tray_icon()
        self._update_header_stats()

    def _reinit_tray(self):
        """Re-initializes pystray icon if the OS notification area desynced during sleep."""
        if not HAS_TRAY:
            return
        try:
            if self._tray_icon:
                self._tray_icon.stop()
        except Exception:
            pass
        self._tray_icon = None
        self._tray_thread = None
        self.after(300, self._setup_tray)
        self.after(600, self.update_tray_icon)

    def _show_from_tray(self, icon=None, item=None):
        """Tray "Показать окно" / double click: the web view with "webui_default" (SPEC main 15), else Tk."""
        self.after(0, self._show_main_view)

    def _show_tk_from_tray(self, icon=None, item=None):
        """Tray "Старый вид (Tk)": always the Tk window."""
        self.after(0, self._do_show)

    def _show_main_view(self, route: Optional[str] = None) -> str:
        """The user wants the main window (tray, IPC SHOW = a second start): web or Tk by "webui_default".
        _do_show stays the Tk window always (web "Старый вид" = app.show, NODE_SHOW)."""
        from host_web import launch as _web_launch
        return _web_launch.open_view(self, route, show_tk=self._do_show)

    def _do_show(self):
        try:
            self.deiconify()
        except Exception:
            pass
        self._hidden = False

        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = self.winfo_id()
                parent_hwnd = ctypes.windll.user32.GetAncestor(hwnd, 2)  # GA_ROOT
                target_hwnd = parent_hwnd if parent_hwnd else hwnd
                ctypes.windll.user32.ShowWindow(target_hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(target_hwnd)
            except Exception:
                pass

        try:
            self.lift()
            self.attributes("-topmost", True)
            self.attributes("-topmost", False)
            self.focus_force()
        except Exception:
            pass

    def _exit_from_tray(self, icon=None, item=None):
        self.after(0, self._exit)

    def _exit(self):
        try:                                   # the web windows hide on X (16.11.2026): "Выход" closes them for real
            from host_web import launch as _web_launch
            _web_launch.quit_webui()
        except Exception:
            pass
        if getattr(self, "_power_watcher", None):
            try:
                self._power_watcher.stop()
            except Exception:
                pass
        if getattr(self, "_ipc_server", None):
            try:
                self._ipc_server.stop()
            except Exception:
                pass
        if getattr(self, "wsl_watchdog", None):
            try:
                self.wsl_watchdog.stop()
            except Exception:
                pass
        if getattr(self, "restart_hud_win", None):
            try:
                self.restart_hud_win.close()
            except Exception:
                pass
        mods_quit = self._stop_mod_services()       # the service mods go down with vless2socks (16.11.2026)
        self.save_all()
        try:                                   # the System TUN goes down with vless2socks (never left behind)
            self._system_tun_stop()
        except Exception:
            pass
        # Out of sight at once: the proxies go down in the background, all together
        try:
            self.withdraw()
        except Exception:
            pass
        shutdown = self.shutdown_all_proxies()
        deadline = time.monotonic() + EXIT_TIMEOUT_S

        def finish():
            busy = shutdown.is_alive() or (mods_quit is not None and mods_quit.is_alive())
            if busy and time.monotonic() < deadline:
                self.after(50, finish)
                return
            if self._tray_icon:
                try:
                    self._tray_icon.stop()
                except Exception:
                    pass
            shutdown_health_pool()                   # the status sweep's pool goes down with the process
            shutdown_aux_pools()
            self.destroy()

        finish()

    def shutdown_all_proxies(self) -> threading.Thread:
        """Kill every proxy at once on exit, in a background thread.

        Stopping them one by one cost a taskkill, a wait of up to 2 s and two netstat
        runs per proxy on the GUI thread. Here all launcher/xray trees are terminated
        in one pass through the Win32 API, then a single port sweep catches leftovers
        (proxies adopted from an older session, orphaned xray).
        """
        procs = []
        ports: set[int] = set()
        files = []
        for inst in self.instances:
            inst._manual_stop = True
            inst._should_run = False
            try:
                inst._cancel_reconnect()
            except Exception:
                pass
            if inst.process is not None:
                procs.append(inst.process)
            try:
                port = int(inst.get_listen()[1])
                ports.update((port, inst.get_http_port()))
                files.append(ROOT_DIR / "runtime" / f"xray-config-{port}.json")
            except ValueError:
                pass
            files.append(inst.config_path)
            inst.process = None
            inst.running = False
            inst.healthy = False

        def worker():
            try:
                kill_process_trees([p.pid for p in procs])
            except Exception:
                pass
            try:
                server_health.get_store().flush()     # the debounced write would be lost with the process
            except Exception:
                pass
            end = time.monotonic() + 3.0
            for proc in procs:
                try:
                    proc.wait(timeout=max(0.05, end - time.monotonic()))
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
            try:
                free_ports(ports)
            except Exception:
                pass
            for path in files:
                try:
                    if path.exists():
                        path.unlink()
                except Exception:
                    pass

        thread = threading.Thread(target=worker, daemon=True, name="shutdown-proxies")
        thread.start()
        return thread

    # ── Background Poll Loop ──────────────────────────────────
    # ── Background Poll Loop (Non-blocking Asynchronous) ──────
    def _status_poll_interval_s(self) -> float:
        try:
            value = float(settings_manager.get_setting("status_poll_interval_s", STATUS_POLL_INTERVAL_S))
        except (TypeError, ValueError):
            value = STATUS_POLL_INTERVAL_S
        return min(max(value, STATUS_POLL_MIN_S), STATUS_POLL_MAX_S)

    def _schedule_status_poll(self) -> None:
        """One timer aimed at the next sweep slot (the 4 s housekeeping tick would round it up)."""
        if getattr(self, "_status_poll_job", None) is not None:
            return
        delay = getattr(self, "_status_poll_next_at", 0.0) - time.monotonic()

        def fire():
            self._status_poll_job = None
            self._start_status_sweep()
            self._schedule_status_poll()
        try:
            self._status_poll_job = self.after(max(50, int(delay * 1000)), fire)
        except Exception:
            self._status_poll_job = None

    def _start_status_sweep(self) -> None:
        """Server-status sweep on a steady cadence (status_poll_interval_s, slots counted from the previous slot,
        not from when a sweep ended). Never blocks the GUI thread: the checks run in a background pool, their
        results come back in one batch through after(). A slot that finds the previous sweep still running is
        skipped (no overlapping sweeps). Every result of a running proxy goes to server_health as availability
        only (no latency: this check has no trusted latency source, server_health.TRUSTED_PING_SOURCES); the ping
        of the rating comes from server_health.check_pool - through the local SOCKS of a running proxy (socks),
        TLS handshake / SOCKS5 greeting of an idle server (tls / greet)."""
        now = time.monotonic()
        due = getattr(self, "_status_poll_next_at", 0.0)
        if now < due:
            return
        interval = self._status_poll_interval_s()
        nxt = due + interval
        self._status_poll_next_at = nxt if nxt > now else now + interval
        # One sweep at a time: a sweep over dozens of proxies (up to 0.6 s port check plus a
        # 1 s tunnel probe each) used to outlast the 4 s period, so sweeps piled up as
        # parallel threads competing with the GUI thread.
        if getattr(self, "_poll_sweep_running", False):
            return
        self._poll_sweep_running = True
        prio = getattr(self, "_system_tun_prioritize_instances", None)
        instances = prio(list(self.instances)) if callable(prio) else list(self.instances)

        def _bg_poll():
            statuses = []
            try:
                store = server_health.get_store()

                def check(inst):
                    live = bool(getattr(inst, "running", False)) and not getattr(inst, "is_transitioning", False)
                    try:
                        alive = inst.check_health_sync(timeout=0.6)
                    except Exception:
                        return inst, None
                    if live and alive is not None:
                        skip_record = False
                        if callable(getattr(inst, "_is_amneziawg", None)) and inst._is_amneziawg():
                            if (
                                not getattr(inst, "_awg_probe_done", False)
                                or (alive and (not getattr(inst, "healthy", False) or getattr(inst, "_upstream_failures", 0) > 0))
                            ):
                                skip_record = True
                        if not skip_record:
                            try:
                                # availability only: the time of this check (port check + maybe a tunnel probe) has
                                # no latency source the score trusts - the ping is check_pool's (socks / tls / greet)
                                store.record(server_health.server_key(inst), bool(alive), None)
                            except Exception:
                                pass
                    return inst, alive

                # Checks wait on sockets, not on the CPU: run them side by side - in the one process-wide pool
                # (19.11.2026: was a new ThreadPoolExecutor of HEALTH_CHECK_WORKERS threads at every sweep)
                try:
                    pool = health_pool()
                except RuntimeError:                      # exiting: the pool is shut down
                    pool = None
                if pool is not None:
                    statuses = [(inst, alive) for inst, alive in pool.map(check, instances) if alive is not None]
                try:
                    server_health.check_pool(instances)       # ping: via SOCKS / TLS handshake, rate-limited
                except Exception:
                    pass
            finally:
                try:
                    self.after(0, lambda: self._apply_poll_results(statuses))
                except Exception:
                    self._poll_sweep_running = False

        threading.Thread(target=_bg_poll, daemon=True, name="health-sweep").start()

    def _poll_loop(self):
        # Server-status sweep: its own steady cadence (status_poll_interval_s); this 4 s tick is housekeeping
        self._start_status_sweep()
        self._schedule_status_poll()

        # Check periodic auto-backup asynchronously (19.11.2026: once per AUTO_BACKUP_CHECK_S, not every 4 s tick)
        def _bg_backup():
            try:
                ok, msg, path = backup_manager.check_and_run_auto_backup()
                if ok:
                    self.after(0, self._on_auto_backup_done)
            except Exception:
                pass
        if time.monotonic() - getattr(self, "_auto_backup_check_at", -1e9) >= AUTO_BACKUP_CHECK_S:
            self._auto_backup_check_at = time.monotonic()
            threading.Thread(target=_bg_backup, daemon=True).start()

        # Main-Proxy-Bridge topology line: re-measured every TOPOLOGY_PERIOD_S in the background
        refresh_topology = getattr(type(self), "_refresh_topology", None)
        if refresh_topology and time.monotonic() - getattr(self, "_topology_at", -1e9) >= TOPOLOGY_PERIOD_S:
            refresh_topology(self)

        # System TUN / the main node (16.11.2026): the chain, the node bindings, the TUN, runtime/system_tun.json
        tun_tick = getattr(type(self), "_system_tun_tick", None)
        if tun_tick:
            try:
                with settings_manager.read_scope():      # 19.11.2026 (CPU): one stat of settings.json per tick
                    tun_tick(self)
            except Exception as err:
                self._log(f"⚠️ [System TUN] {err}")

        # nodes tagged keep_fresh by a live mod: fresh IP check + On-Bridge auto-rotation (04.11.2026)
        upkeep = getattr(type(self), "_tagged_upkeep", None)
        if upkeep and time.monotonic() - getattr(self, "_tagged_upkeep_at", -1e9) >= FRESH_UPKEEP_PERIOD_S:
            upkeep(self)

        # TelegramProxy dispatcher upkeep & quick-pick (runs even when Tk is withdrawn or Watcher is off)
        tg_tick = getattr(self, "_telegram_maintenance_tick", None)
        if callable(tg_tick):
            try:
                tg_tick()
            except Exception:
                pass

        self.after(4000, self._poll_loop)

    # ── System TUN / the main node (build/system_tun_brief.md, decision of the user 16.11.2026) ──
    SYSTEM_TUN_RESTART_GAP_S = 60.0           # a node whose binding changed: restarted at most once per this
    SYSTEM_TUN_URGENT_GAP_S = 8.0             # ... the main node rides it now and it must go direct: this gap
    SYSTEM_TUN_RETRY_S = 60.0                 # the TUN that went down (no physical adapter, ...): started again
    SYSTEM_TUN_NO_NET_RETRY_S = 15.0          # waiting for physical adapter at boot/offline (no UAC prompt yet)
    SYSTEM_TUN_STATE_EVERY_S = 300.0          # runtime/system_tun.json: written at least this often (DNS changes)
    SYSTEM_TUN_START_TRIES = 2                # failed starts in a row (each one = a UAC prompt), then no more starts
    SYSTEM_TUN_IPS_WAIT_S = 20.0              # the first start waits for the address of the hop 1 server this long
    SYSTEM_TUN_RELOAD_GAP_S = 30.0            # a new config to the running TUN (reload): at most once per this
    SYSTEM_TUN_RELOAD_RETRY_S = 300.0         # a refused reload: tried again not before this
    SYSTEM_TUN_RESOLVE_GAP_S = 30.0           # on-demand A-record resolve for missing direct_domains: per domain gap
    SYSTEM_TUN_MAX_FALLBACK_PORTS = 3         # max alive reserve / secondary main ports in v2s-main fallback group
    _SYSTEM_TUN_IPS_LOCK = threading.Lock()   # serializes background copy-on-write updates to _system_tun_ips

    _system_tun_now = staticmethod(time.monotonic)      # the clock of the TUN supervisor (replaced in the tests)

    @staticmethod
    def _system_tun_module():
        """vless2socks.system_tun (imported lazily: the host works without it), None when missing."""
        try:
            from vless2socks import system_tun
            return system_tun
        except Exception:
            return None

    def _system_tun_nodes(self) -> list:
        """NODE_LIST-like rows of the proxies for chains_model (sid, proto, port, running, server_key)."""
        out = []
        for inst in list(self.instances):
            sid = str(inst.cfg.get("sid") or "")
            if not sid:
                continue
            try:
                port = int(inst.get_listen()[1])
            except (TypeError, ValueError):
                port = 0
            url = str(inst.cfg.get("url") or "")
            out.append({"sid": sid, "proto": apps_model.proto_of_url(url),
                        "port": port, "running": bool(inst.running), "name": inst.get_display_name(),
                        "tun_bypass": inst.cfg.get("tun_bypass") is True,
                        "server_key": _node_server_key(url)})
        return out

    def _system_tun_load_chains_state(self) -> dict:
        """Read runtime/mods/chains/state.json (cached by mtime/size unless chains_model.load_state is mocked)."""
        try:
            import chains_model
            loader = getattr(chains_model, "load_state", None)
            if not callable(loader):
                return {}
            if getattr(loader, "__module__", "") != "chains_model":
                st = loader()
                return st if isinstance(st, dict) else {}
            path_fn = getattr(chains_model, "state_path", None)
            if callable(path_fn):
                p = path_fn()
                try:
                    stat = p.stat()
                except OSError:
                    return {}
                key = (str(p), stat.st_mtime_ns, stat.st_size)
                cached = getattr(self, "_system_tun_chains_state_cache", None)
                if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == key:
                    return cached[1]
                st = loader()
                st = st if isinstance(st, dict) else {}
                self._system_tun_chains_state_cache = (key, st)
                return st
            st = loader()
            return st if isinstance(st, dict) else {}
        except Exception:
            return {}

    def _system_tun_bridge_bound_sids(self, data: Optional[dict], nodes: list = ()) -> set:
        """Proxy sids strictly bound to a bridge or reserved as a chain exit (LeakGuard invariant: NEVER direct)."""
        import chains_model
        bound: set[str] = set()
        for inst in list(getattr(self, "instances", None) or []):
            cfg = getattr(inst, "cfg", None)
            if not isinstance(cfg, dict):
                continue
            sid = str(cfg.get("sid") or "").strip()
            if not sid:
                continue
            bport = getattr(inst, "_bridge_port", None)
            has_bport = isinstance(bport, int) and not isinstance(bport, bool) and bport > 0
            if (
                (cfg.get("on_bridge") is True and cfg.get("bridge") is not True)
                or valid_chain_bridge(cfg.get("chain_bridge")) is not None
                or valid_chain_reserve(cfg.get("chain_reserve")) is not None
                or bool(str(cfg.get("bridgeVia") or "").strip())
                or has_bport
            ):
                bound.add(sid)
        for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
            if not isinstance(c, dict):
                continue
            is_svc = False
            try:
                is_svc = bool(chains_model.is_service(c))
            except Exception:
                is_svc = c.get("service") == "on_bridge"
            if is_svc and c.get("node"):
                bound.add(str(c["node"]).strip())
            hops = c.get("hops") or []
            if c.get("exit_node") is True and len(hops) >= 2 and isinstance(hops[-1], dict):
                if hops[-1].get("kind") == "proxy" and hops[-1].get("ref"):
                    bound.add(str(hops[-1]["ref"]).strip())
            for h in hops[1:]:
                if isinstance(h, dict) and chains_model.hop_reserve(h):
                    for rsid in chains_model.reserve_pool(h):
                        if rsid:
                            bound.add(str(rsid).strip())
        try:
            for rsid in chains_model.reserved_sids(data, nodes):
                if rsid:
                    bound.add(str(rsid).strip())
        except Exception:
            pass
        bound.discard("")
        return bound

    @staticmethod
    def _system_tun_chain_is_explicit_through_main(chains_model, chain: dict) -> bool:
        if not isinstance(chain, dict) or chains_model.is_system_tun(chain):
            return False
        hops = chain.get("hops") or []
        h0_ref = str((hops[0] if hops and isinstance(hops[0], dict) else {}).get("ref") or "")
        main_par_id = getattr(chains_model, "MAIN_PARALLEL_ID", "@main")
        if chains_model.is_bridgeless_onbridge(chain) and h0_ref == main_par_id:
            return True
        if (chain.get("through_main") is True or chain.get("tun_bypass") is False) and not chains_model.parallel_main(chain):
            return True
        return False

    def _system_tun_active_runtime_entry_sids(self, data: Optional[dict]) -> set:
        """Active runtime hop-0 / unit / donor sids from state.json for Main, enabled non-through_main Reserve,
        and tun_bypass chains (catches memory-only donors that never appear in settings.json)."""
        import chains_model
        states = self._system_tun_load_chains_state()
        if not states or not isinstance(data, dict):
            return set()
        out: set[str] = set()
        is_carrier = getattr(chains_model, "is_carrier_ref", lambda s: str(s or "").startswith("@"))

        def add_sid(raw) -> None:
            s = str(raw or "").strip()
            if s and not is_carrier(s):
                out.add(s)

        for c in data.get("chains", []) or []:
            if not isinstance(c, dict):
                continue
            rslot = chains_model.reserve_slot(c)
            if chains_model.is_system_tun(c):
                eligible = True
            elif rslot:
                rsv_on = (
                    chains_model.parallel_nodes_enabled()
                    if rslot == 1
                    else chains_model.reserve_settings(rslot)["enabled"]
                )
                eligible = bool(rsv_on and not VlessApp._system_tun_chain_is_explicit_through_main(chains_model, c))
            else:
                eligible = bool(chains_model.tun_bypass(c))
            if not eligible:
                continue
            cid = str(c.get("id") or "")
            st = states.get(cid)
            if not isinstance(st, dict):
                continue
            hops = c.get("hops") or []
            donors = st.get("donor")
            if isinstance(donors, dict):
                for dkey, dinfo in donors.items():
                    if not isinstance(dinfo, dict):
                        continue
                    dk = str(dkey or "")
                    is_socket_hop = False
                    if dk.isdigit() and int(dk) >= 1 and int(dk) < len(hops):
                        h = hops[int(dk)]
                        is_socket_hop = isinstance(h, dict) and chains_model.hop_socket(h)
                    if dk == "0" or dk.startswith("u:") or is_socket_hop:
                        add_sid(dinfo.get("sid"))
            par0 = (st.get("par") or {}).get("0") if isinstance(st.get("par"), dict) else None
            for row in par0 or ():
                if isinstance(row, dict):
                    add_sid(row.get("sid"))
            for urow in st.get("units") or ():
                if isinstance(urow, dict):
                    add_sid(urow.get("ref"))
        return out

    def _system_tun_compute_direct_sids(self, setting: dict, data: dict, nodes: Optional[list] = None) -> frozenset:
        """Compute direct sids for xray-direct.exe (`v2s-direct`): Main/Reserve/tun_bypass plan + verified direct_set
        VLESS + chain hop-1 VLESS donors/reserves + active runtime donors, strictly excluding bridge-bound nodes."""
        import chains_model
        if nodes is None:
            nodes = self._system_tun_nodes()
        bridge_bound = self._system_tun_bridge_bound_sids(data, nodes)
        flags = [
            str(n["sid"])
            for n in (nodes or ())
            if isinstance(n, dict) and n.get("tun_bypass") and str(n.get("sid") or "") not in bridge_bound
        ]
        try:
            base_plan = chains_model.tun_direct_plan(data, nodes, flags, setting=setting)
        except TypeError:
            base_plan = chains_model.tun_direct_plan(data, nodes, flags)
        out: set[str] = {str(sid) for sid in base_plan if sid and str(sid) not in bridge_bound}
        out.update(self._system_tun_active_runtime_entry_sids(data) - bridge_bound)

        vless_sids = {
            str(n.get("sid") or "").strip()
            for n in (nodes or ())
            if isinstance(n, dict) and str(n.get("proto") or "").lower() == "vless"
        } - {""}
        is_carrier = getattr(chains_model, "is_carrier_ref", lambda s: str(s or "").startswith("@"))
        explicit_tm_sids: set[str] = set()
        downstream_non_socket: set[str] = set()
        hop0_donor_sids: set[str] = set()
        pool_cand_sids: set[str] = set()

        def collect_hop_candidates(h: Optional[dict]) -> None:
            if not isinstance(h, dict) or h.get("kind") != "proxy":
                return
            ref = str(h.get("ref") or "").strip()
            if ref and not is_carrier(ref):
                pool_cand_sids.add(ref)
            for psid in chains_model.hop_parallel_nodes(h):
                if psid and not is_carrier(psid):
                    pool_cand_sids.add(str(psid))
            try:
                for csid in chains_model.effective_pool(h, nodes):
                    if csid and not is_carrier(csid):
                        pool_cand_sids.add(str(csid))
            except Exception:
                for csid in h.get("pool") or ():
                    if csid and not is_carrier(csid):
                        pool_cand_sids.add(str(csid))

        main_uses_rsv = {
            1: chains_model.main_uses_reserve(data, 1),
            2: chains_model.main_uses_reserve(data, 2),
        } if isinstance(data, dict) else {1: False, 2: False}
        for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
            if not isinstance(c, dict):
                continue
            hops = c.get("hops") or []
            is_main = chains_model.is_system_tun(c)
            rslot = chains_model.reserve_slot(c)
            is_exp_tm = VlessApp._system_tun_chain_is_explicit_through_main(chains_model, c)
            if is_exp_tm:
                for esid in chains_model._entry_refs(c):
                    if esid and not is_carrier(esid):
                        explicit_tm_sids.add(str(esid))
                continue
            if is_main:
                if hops:
                    collect_hop_candidates(hops[0])
                for sh in chains_model._sub_hops(c):
                    collect_hop_candidates(sh)
                for h in hops[1:]:
                    if isinstance(h, dict) and chains_model.hop_socket(h):
                        collect_hop_candidates(h)
                continue
            if rslot:
                rsv_on = (
                    chains_model.parallel_nodes_enabled()
                    if rslot == 1
                    else chains_model.reserve_settings(rslot)["enabled"]
                )
                if rsv_on or main_uses_rsv.get(rslot):
                    if hops:
                        collect_hop_candidates(hops[0])
                        h0_ref = str(hops[0].get("ref") or "").strip() if isinstance(hops[0], dict) else ""
                        if h0_ref and not is_carrier(h0_ref) and h0_ref not in bridge_bound:
                            out.add(h0_ref)
                        if isinstance(hops[0], dict):
                            for psid in chains_model.hop_parallel_nodes(hops[0]):
                                ps = str(psid or "").strip()
                                if ps and not is_carrier(ps) and ps not in bridge_bound:
                                    out.add(ps)
                    for sh in chains_model._sub_hops(c):
                        collect_hop_candidates(sh)
                    for h in hops[1:]:
                        if isinstance(h, dict) and chains_model.hop_socket(h):
                            collect_hop_candidates(h)
                continue
            if chains_model.tun_bypass(c):
                if hops:
                    collect_hop_candidates(hops[0])
                for sh in chains_model._sub_hops(c):
                    collect_hop_candidates(sh)
                continue
            # Regular / On-Bridge chain without explicit through_main: hop-1 VLESS entry is a direct/donor carrier,
            # while hops 2..N (non-socket) are downstream exits behind hop 1 and must NOT be promoted to direct.
            for esid in chains_model._entry_refs(c):
                if esid and not is_carrier(esid):
                    hop0_donor_sids.add(str(esid))
            for h in hops[1:]:
                if isinstance(h, dict) and not chains_model.hop_socket(h) and h.get("kind") == "proxy":
                    href = str(h.get("ref") or "").strip()
                    if href and not is_carrier(href):
                        downstream_non_socket.add(href)
                    for psid in chains_model.hop_parallel_nodes(h):
                        if psid and not is_carrier(psid):
                            downstream_non_socket.add(str(psid))

        direct_set_members = set(chains_model.direct_set_sids(data, nodes))
        bridge_flag_sids: set[str] = set()
        for inst in list(getattr(self, "instances", None) or []):
            cfg = getattr(inst, "cfg", None)
            if isinstance(cfg, dict) and cfg.get("bridge") is True and cfg.get("sid"):
                bridge_flag_sids.add(str(cfg["sid"]).strip())

        states = self._system_tun_load_chains_state()
        runtime_donor_sids: set[str] = set()
        if states and isinstance(data, dict):
            try:
                for row in chains_model.donor_sources(data, states, nodes):
                    src_c = chains_model.find(data, str(row.get("cid") or ""))
                    if row.get("hop") == 0 and not VlessApp._system_tun_chain_is_explicit_through_main(chains_model, src_c or {}):
                        runtime_donor_sids.add(str(row.get("sid") or "").strip())
            except Exception:
                pass

        extra_vless = (direct_set_members | pool_cand_sids | hop0_donor_sids | bridge_flag_sids | runtime_donor_sids)
        downstream_only = downstream_non_socket - (direct_set_members | pool_cand_sids | hop0_donor_sids | bridge_flag_sids)
        for sid in extra_vless:
            if (
                sid in vless_sids
                and sid not in bridge_bound
                and sid not in explicit_tm_sids
                and sid not in downstream_only
            ):
                out.add(sid)
        return frozenset(out)

    def _system_tun_priority_sids(self, data: Optional[dict] = None, nodes: Optional[list] = None) -> tuple:
        """(tier0_sids, tier1_sids) for prioritizing Main/Reserve direct & donor proxies ahead of unrelated proxies."""
        try:
            import chains_model
            if nodes is None:
                nodes = self._system_tun_nodes()
            if data is None:
                loader = getattr(chains_model, "load_cached", None) or chains_model.load
                data = loader()
            bridge_bound = self._system_tun_bridge_bound_sids(data, nodes)
            tier0: set[str] = set()
            cur = getattr(chains_model, "system_tun_current_sids", None)
            if callable(cur):
                tier0.update(str(s) for s in cur(data) if s)
            tier0.update(self._system_tun_active_runtime_entry_sids(data))
            for rslot in (1, 2):
                rc = chains_model.reserve_chain(data, rslot)
                if not isinstance(rc, dict):
                    continue
                rsv_on = (
                    chains_model.parallel_nodes_enabled()
                    if rslot == 1
                    else chains_model.reserve_settings(rslot)["enabled"]
                )
                if rsv_on and not VlessApp._system_tun_chain_is_explicit_through_main(chains_model, rc):
                    tier0.update(str(s) for s in chains_model._entry_refs(rc) if s)
            tier0 -= bridge_bound
            setting = settings_manager.get_system_tun()
            tier1 = set(self._system_tun_compute_direct_sids(setting, data, nodes)) - tier0 - bridge_bound
            return frozenset(tier0), frozenset(tier1)
        except Exception:
            return frozenset(), frozenset()

    def _system_tun_prioritize_instances(self, instances: list, data: Optional[dict] = None,
                                         nodes: Optional[list] = None) -> list:
        """Order proxy instances so Main/Reserve active & candidate direct/donor proxies come first,
        then System_Proxy nodes, then remaining proxies in their original order."""
        items = list(instances or [])
        if len(items) <= 1:
            return items
        tier0, tier1 = self._system_tun_priority_sids(data=data, nodes=nodes)

        def rank(pair: tuple) -> tuple:
            idx, inst = pair
            cfg = getattr(inst, "cfg", None)
            sid = str(cfg.get("sid") or "") if isinstance(cfg, dict) else ""
            is_sys = False
            fn = getattr(inst, "is_system_proxy", None)
            if callable(fn):
                try:
                    is_sys = fn() is True
                except Exception:
                    is_sys = False
            return (sid not in tier0, sid not in tier1, not is_sys, idx)

        return [inst for _idx, inst in sorted(enumerate(items), key=rank)]

    def _system_tun_direct(self) -> tuple:
        """(the option is on, frozenset of direct/donor sids bypassing v2s-system via xray-direct.exe) - the view of
        the last tick, else computed now (a node started before the first tick)."""
        view = getattr(self, "_system_tun_view", None)
        if view is not None:
            return view
        import chains_model
        setting = settings_manager.get_system_tun()
        if not setting["enabled"]:
            return False, frozenset()
        data, nodes = chains_model.load(), self._system_tun_nodes()
        active_slot = 2 if (setting.get("main2_enabled") and setting.get("tun_slot") == 2) else 1
        try:
            prob = chains_model.system_tun_problem(data, nodes, slot=active_slot, setting=setting)
        except TypeError:
            prob = chains_model.system_tun_problem(data, nodes)
        if prob:
            return False, frozenset()         # an empty direct set: no main node, the nodes as with the option off
        return True, self._system_tun_compute_direct_sids(setting, data, nodes)

    def _system_tun_tick(self) -> None:
        """Every 4 s on the GUI thread (cheap; the slow parts go to background threads):
        1. on - the direct set "Главный узел - прямые" and the chain of the main node are made
           (chains_model.ensure_system_tun_chain; the chain - once the set has a proxy; its port follows the
           setting, it stays first, hop 1 = only the set); the mods are told (REFRESH); the direct probe is started
           when due (_system_tun_probe_tick); an EMPTY set - no main node, no TUN, the nodes keep the bindings of
           the option off (system_tun_problem: "нет узлов, работающих напрямую");
        2. the binding of every running node is compared with what it was started with - a changed one (the option
           switched, the node became / stopped being a hop of the main node) is restarted (restart_async, at most
           once per SYSTEM_TUN_RESTART_GAP_S per node) - with no action of the user;
        3. the TUN follows the setting: on - started (again after SYSTEM_TUN_RETRY_S when it went down; the first
           start waits up to SYSTEM_TUN_IPS_WAIT_S for the address of the hop 1 server; SYSTEM_TUN_START_TRIES
           failed starts in a row - no more starts until the setting changes / system_tun_retry()), a new port /
           adapter name - restarted, off - stopped; new server names / addresses go to the running TUN with
           reload (no restart, no UAC);
        4. runtime/system_tun.json for LeakGuard: on every change of the current hop 1 / pool / setting, and every
           SYSTEM_TUN_STATE_EVERY_S (the A records may change)."""
        import chains_model
        from vless2socks.xray import config_builder
        setting = settings_manager.get_system_tun()
        on = bool(setting["enabled"])
        main2_on = bool(setting.get("main2_enabled"))
        teth = settings_manager.get_setting("tun_allow_tethering_adapters", False) is True
        prev_teth = getattr(self, "_system_tun_allow_teth", None)
        if teth != prev_teth:
            self._system_tun_allow_teth = teth
            if prev_teth is not None or teth:
                try:
                    from vless2socks import amneziawg
                    amneziawg.invalidate_interface_cache()
                except Exception:
                    pass
                if teth and on:
                    self._system_tun_unblock()
                    self._system_tun_check_at = -1e9
        if on:
            self._system_tun_ever_on = True
        elif (not main2_on
              and not getattr(self, "_system_tun_ever_on", False)
              and getattr(self, "_system_tun_sig", None) is not None
              and getattr(self, "_system_tun_state_key", None) is not None):
            self._system_tun_view = (False, frozenset())
            sync_tg = getattr(self, "_sync_tg_chains_sig", None)
            if callable(sync_tg):
                sync_tg(chains_model)
            return                            # off and never on in this run: nothing to do (cheap)
        nodes = self._system_tun_nodes()
        # re-read + normalize only when settings.json / a chains save changed (data_version); a deep copy - may change
        loader = getattr(chains_model, "load_cached", None) or chains_model.load
        data = loader()
        sync_tg = getattr(self, "_sync_tg_chains_sig", None)
        if callable(sync_tg):
            sync_tg(chains_model, data)
        problem = ""
        if on or main2_on:
            base = json.loads(json.dumps(data))
            _chain = None
            _chain2 = None
            ch1 = False
            ch2 = False
            ch_rsv = False
            want_rsv_tick = (
                ((on and setting.get("mode") == chains_model.MAIN_MODE_DUAL_AWG)
                 or (main2_on and setting.get("mode2") == chains_model.MAIN_MODE_DUAL_AWG))
                and settings_manager.get_setting(chains_model.PARALLEL_NODES_KEY, True) is not False
                and (chains_model.reserve_chain(data, 1) is None or chains_model.reserve_chain(data, 2) is None)
            )
            if want_rsv_tick and hasattr(chains_model, "ensure_main_reserves"):
                ch_rsv = chains_model.ensure_main_reserves(
                    data, nodes,
                    set_setting=settings_manager.set_setting,
                    get=settings_manager.get_setting,
                ) or ch_rsv
                if hasattr(chains_model, "release_reserve_extra_awg"):
                    ch_rsv = chains_model.release_reserve_extra_awg(data, nodes) or ch_rsv
            if on:
                _chain, ch1 = chains_model.ensure_system_tun_chain(data, nodes, port=setting["port"], enabled=True)
            if main2_on:
                _chain2, ch2 = chains_model.ensure_system_tun_chain(
                    data, nodes, port=setting["port2"], enabled=True, slot=2)
            if want_rsv_tick:
                for _k in chains_model.RESERVE_SLOTS:
                    _rc = chains_model.reserve_chain(data, _k)
                    if _rc is not None:
                        ch_rsv = chains_model.apply_reserve_mode(data, _rc, nodes, slot=_k) or ch_rsv
            if ch_rsv or ch1 or ch2:
                data = chains_model.save_merged(base, data)
                if ch1 and _chain is not None:
                    self._log("🛡 [System TUN] главный узел: "
                              f"{chains_model.system_tun_label(_chain, setting['port'])}")
                if ch2 and _chain2 is not None:
                    self._log("🛡 [System TUN] главный узел 2: "
                              f"{chains_model.system_tun_label(_chain2, setting['port2'])}")
                self._system_tun_notify_mods()
        if on:
            # the direct set "Главный узел - прямые": probed in the background (first time, every 30 min, another
            # physical IP / gateway, a request); an empty set - no main node, no TUN, the nodes as with the option off
            probe_tick = getattr(type(self), "_system_tun_probe_tick", None)
            if probe_tick:
                probe_tick(self, nodes)
            problem = chains_model.system_tun_problem(data, nodes)
            if problem != getattr(self, "_system_tun_problem", ""):
                if problem:
                    self._log(f"⚠️ [System TUN] главный узел и TUN не подняты: {problem}")
                else:
                    self._log("🛡 [System TUN] набор прямых узлов готов - главный узел поднимается")
            on = not problem
            if not on:
                setting = dict(setting, enabled=False, wanted=True)     # the option is on, the main node is not up
        self._system_tun_problem = problem
        # the hops of the main node + reserve/donor direct VLESS + chains "Напрямую, мимо TUN" + per-node "tun_bypass"
        direct = self._system_tun_compute_direct_sids(setting, data, nodes) if on else frozenset()
        self._system_tun_view = (on, direct)
        # what the main node rides NOW (hop 1, its unit bridges, socket hops, active runtime donors): a switch of hop 1
        # to a node bound to the TUN is rebound at once - no restart gap (a loop into itself)
        cur = getattr(chains_model, "system_tun_current_sids", None)
        urgent_sids = set(cur(data)) if on and callable(cur) else set()
        if on:
            urgent_sids.update(
                self._system_tun_active_runtime_entry_sids(data) - self._system_tun_bridge_bound_sids(data, nodes)
            )
        urgent = frozenset(urgent_sids)
        prim = getattr(chains_model, "system_tun_primary_sids", None)
        keep_warm = frozenset(prim(data)) if on and callable(prim) else urgent
        self._system_tun_rebind(on, direct, config_builder, urgent, keep_warm=keep_warm)
        self._system_tun_supervise(setting, data, direct)
        self._system_tun_state(setting, data, nodes, direct=direct)

    def _sync_tg_chains_sig(self, chains_model, data=None) -> None:
        """Detect changes to telegram_proxy chains on the 4 s tick and refresh the live dispatcher pool."""
        try:
            if data is None:
                loader = getattr(chains_model, "load_cached", None) or chains_model.load
                data = loader()
            tg_sig = tuple((c.get("id"), c.get("port"), c.get("name"))
                           for c in chains_model.telegram_proxy_chains(data))
            prev = getattr(self, "_tg_chains_sig", None)
            if tg_sig != prev:
                self._tg_chains_sig = tg_sig
                if prev is not None or tg_sig:
                    self._update_telegram_dispatcher_pool()
        except Exception:
            pass

    def _system_tun_notify_mods(self) -> None:
        """REFRESH to the mods after the host changed settings "chains" (in a background thread)."""
        import chains_model

        def tell():
            def send(target, line):
                return None if target == "host" else chains_model._default_send(target, line)
            chains_model.notify("host", send=send)
        threading.Thread(target=tell, daemon=True, name="system-tun-notify").start()

    @staticmethod
    def _system_tun_prober():
        """vless2socks.direct_probe.controller() (when / how the direct probe runs), None when missing."""
        try:
            from vless2socks import direct_probe
            return direct_probe.controller()
        except Exception:
            return None

    _SYSTEM_TUN_PROBE_WHY = {"manual": "по запросу", "first": "первая", "network": "сменилась сеть",
                             "period": "плановая"}

    def _system_tun_probe_tick(self, nodes: list) -> bool:
        """Start the direct probe when it is due (direct_probe.Controller.due: never probed, 30 min passed, another
        physical IP / gateway, a request of the user). Never blocks: the network is looked at and the proxies are
        asked in background threads; the result comes to _system_tun_probe_done on the GUI thread. True - started."""
        ctl = self._system_tun_prober()
        if ctl is None:
            return False
        ctl.poll_network()
        reason = ctl.due()
        if not reason:
            return False
        if reason == "network":
            wake_tun = getattr(self, "_system_tun_on_network_change", None)
            if callable(wake_tun):
                wake_tun("network", "network")
        import chains_model
        want = set(chains_model.direct_probe_candidates(nodes))
        ordered_insts = self._system_tun_prioritize_instances(list(self.instances), nodes=nodes)
        items = [{"sid": str(inst.cfg.get("sid") or ""), "url": str(inst.cfg.get("url") or "")}
                 for inst in ordered_insts if str(inst.cfg.get("sid") or "") in want]

        def done(state: dict) -> None:
            try:
                self.after(0, lambda: self._system_tun_probe_done(state))
            except Exception:
                pass
        if not ctl.start(items, reason, done):
            return False
        self._log(f"🛡 [System TUN] проба узлов напрямую ({self._SYSTEM_TUN_PROBE_WHY.get(reason, reason)}): "
                  f"{len(items)} VLESS")
        return True

    def system_tun_reprobe(self) -> bool:
        """"Обновить прямые" (the web UI, a menu): the direct probe starts now (also while the option is off - the
        set is filled, nothing is started). False - one is running already / no probe module."""
        ctl = self._system_tun_prober()
        if ctl is None or ctl.running:
            return False
        ctl.ask()
        return self._system_tun_probe_tick(self._system_tun_nodes())

    def _system_tun_probe_done(self, state: dict) -> None:
        """The result of a direct probe (GUI thread): alive proxies join the direct set as "auto", failed "auto"
        ones leave, manual ones stay (chains_model.apply_direct_probe); the chain of the main node follows the set."""
        import chains_model
        nodes = self._system_tun_nodes()
        data = chains_model.load()
        base = json.loads(json.dumps(data))
        results = {sid: r.get("ok") is True for sid, r in (state.get("results") or {}).items()
                   if isinstance(r, dict)}
        info = chains_model.apply_direct_probe(data, results, nodes)
        setting = settings_manager.get_system_tun()
        _chain, changed = chains_model.ensure_system_tun_chain(data, nodes, port=setting["port"],
                                                               enabled=bool(setting["enabled"]))
        if setting.get("main2_enabled"):
            _chain2, ch2 = chains_model.ensure_system_tun_chain(data, nodes, port=setting["port2"],
                                                                enabled=True, slot=2)
            changed = changed or ch2
        if info["changed"] or changed:
            data = chains_model.save_merged(base, data)
            self._system_tun_notify_mods()
        total = len(chains_model.direct_set_sids(data, nodes))
        text = f"🛡 [System TUN] проба напрямую: живых {info['alive']} из {len(results)}, в наборе {total}"
        if info["added"]:
            text += f", добавлено {len(info['added'])}"
        if info["removed"]:
            text += f", убрано {len(info['removed'])}"
        if state.get("error"):
            text += f" - {state['error']}"
        elif info["outage"]:
            text += " - ни один узел не ответил, набор не изменён"
        self._log(text)
        if not total:
            self._log(f"⚠️ [System TUN] {chains_model.NO_DIRECT}")
        elif total < 2:
            self._log(f"⚠️ [System TUN] {chains_model.DIRECT_FEW}")
        self._system_tun_probe_info = info

    def _system_tun_rebind(self, on: bool, direct: frozenset, config_builder,
                           urgent: frozenset = frozenset(),
                           keep_warm: frozenset | None = None) -> None:
        """Restart every running node whose binding (direct / through the TUN / off) differs from the plan - at most
        once per SYSTEM_TUN_RESTART_GAP_S per node; a node the main node rides now (`urgent`,
        chains_model.system_tun_current_sids) that must go direct - at once (through the TUN it loops into the main
        node itself: e.g. the main node switched hop 1 to a node another chain held a moment ago) - after
        SYSTEM_TUN_URGENT_GAP_S only (a restart already on its way is not repeated). A live healthy primary bridge in
        `keep_warm` (defaults to `urgent`) still bound as with the option off (auto = physical IP) is kept warm on
        switch-on; parallel reserve entries and unhealthy nodes (e.g. blocked by LeakGuard StrictFirewall on
        bin/xray.exe) always rebind to bin/xray-direct.exe immediately."""
        warm = urgent if keep_warm is None else keep_warm
        now = time.monotonic()
        for inst in list(self.instances):
            if not inst.running or inst.is_transitioning:
                continue
            proto = apps_model.proto_of_url(str(inst.cfg.get("url") or ""))
            if proto == "openvpn" or getattr(inst, "_bridge_port", None):
                continue                      # no own socket to bind (OpenVPN / through a bridge)
            sid = str(inst.cfg.get("sid") or "")
            if proto == "amneziawg":
                want_bypass = bool(on or inst.cfg.get("tun_bypass") is True or sid in direct)
                have_bypass = getattr(inst, "_awg_tun_bypass_applied", None)
                if have_bypass is None:
                    have_bypass = bool(inst.cfg.get("tun_bypass") is True)
                if want_bypass == have_bypass:
                    continue
                hurry = sid in urgent and want_bypass
                gap = self.SYSTEM_TUN_URGENT_GAP_S if hurry else self.SYSTEM_TUN_RESTART_GAP_S
                if now - getattr(inst, "_system_tun_restart_at", -1e9) < gap:
                    continue
                inst._system_tun_restart_at = now
                inst._safe_log(
                    f"🛡 [System TUN] AmneziaWG привязка выхода: {'direct' if have_bypass else 'off'} -> "
                    f"{'direct' if want_bypass else 'off'}, перезапуск"
                )
                inst.restart_async()
                continue
            want = config_builder.system_tun_mode(inst.cfg, enabled=on,
                                                  direct=sid in direct)
            have = getattr(inst, "_system_tun_mode", None)
            if config_builder.effective_send_through(want) == config_builder.effective_send_through(have):
                continue
            if (sid in warm and config_builder.effective_send_through(want) == "direct"
                    and config_builder.effective_send_through(have) == "auto"
                    and getattr(inst, "healthy", None) is not False):
                # the switch-on (17.11.2026): a healthy primary bridge the main node rides NOW was started with the
                # option off - auto sendThrough = physical IP, so keep it warm across switch-on. Parallel reserves
                # (outside keep_warm) and unhealthy nodes (blocked on bin/xray.exe by LeakGuard StrictFirewall) MUST
                # restart into bin/xray-direct.exe so they never stay permanently dead.
                continue
            hurry =str(inst.cfg.get("sid") or "") in urgent                 and config_builder.effective_send_through(want) == "direct"
            gap = self.SYSTEM_TUN_URGENT_GAP_S if hurry else self.SYSTEM_TUN_RESTART_GAP_S
            if now - getattr(inst, "_system_tun_restart_at", -1e9) < gap:
                continue
            inst._system_tun_restart_at = now
            inst._safe_log(f"🛡 [System TUN] привязка выхода: {have or 'off'} -> {want}, перезапуск")
            inst.restart_async()

    @staticmethod
    def _system_tun_active_port(setting: dict) -> int:
        if setting.get("main2_enabled") and setting.get("tun_slot") == 2:
            return int(setting.get("port2") or settings_manager.DEFAULT_SYSTEM_TUN_PORT2)
        return int(setting.get("port") or settings_manager.DEFAULT_SYSTEM_TUN_PORT)

    def _system_tun_app_rules(self, chains_data: dict) -> list:
        """Правила мода 'Приложения' (vless2socks.app_tun.AppRule) для единого v2s-system, когда Watcher включён."""
        try:
            apps_data = apps_model.load()
        except Exception:
            return []
        if not apps_data.get("watcher"):
            return []
        nodes = []
        for inst in list(self.instances):
            sid = str(inst.cfg.get("sid") or "")
            if not sid:
                continue
            is_res = getattr(inst, "is_reserved", None)
            if callable(is_res):
                try:
                    if is_res() is True:
                        continue
                except Exception:
                    pass
            try:
                port = int(inst.get_listen()[1])
            except (TypeError, ValueError):
                port = 0
            if port:
                nodes.append({"sid": sid, "port": port})
        try:
            rules = apps_model.rules(apps_data, nodes, chains=chains_data)
            from vless2socks.app_tun import AppRule
            return [AppRule(apps=list(r.apps), ports=list(r.ports), group=r.group, label=r.label) for r in rules]
        except Exception:
            return []

    @staticmethod
    def _system_tun_main_hop2_sids(data: dict, nodes=()) -> set[str]:
        """Proxy sids on hops 2..N of Main Node 1 & 2 (ref, pool, sets, parallel) so their server domains are
        resolved into hosts/direct_domains and never fall into blocked DoH under LeakGuard StrictFirewall."""
        if not isinstance(data, dict) or not data.get("chains"):
            return set()
        import chains_model
        out: set[str] = set()

        def add_sid(sid) -> None:
            s = str(sid or "").strip()
            if s and not s.startswith("@"):
                out.add(s)

        for chain in chains_model.system_tun_chains(data):
            hops = chain.get("hops") or []
            for h in hops[1:]:
                if not isinstance(h, dict):
                    continue
                if h.get("kind") == "proxy":
                    add_sid(h.get("ref"))
                for s in h.get("pool") or []:
                    add_sid(s)
                for s in chains_model.hop_parallel_nodes(h):
                    add_sid(s)
                set_ids = list(chains_model.hop_sets(h))
                for m_ids in (chains_model.hop_parallel_sets(h) or {}).values():
                    for sid_ref in m_ids:
                        if sid_ref not in set_ids:
                            set_ids.append(sid_ref)
                if set_ids:
                    for s in chains_model.set_union(data, set_ids, nodes):
                        add_sid(s)
        return out

    def _system_tun_extra_domains(self, data: dict, direct: frozenset = frozenset(), nodes=()) -> list[str]:
        """Collect server hostnames for System TUN direct_domains / hosts:
        - direct / tun_bypass nodes (`direct` plan or inst.cfg['tun_bypass'])
        - direct AmneziaWG nodes (not behind a bridge)
        - all hop 2..N nodes (ref + pool + sets + parallel) of Main Node 1 & 2 chains."""
        instances = list(getattr(self, "instances", None) or [])
        if not nodes and isinstance(data, dict) and data.get("chains"):
            nodes = [
                {"sid": str(inst.cfg.get("sid") or ""),
                 "proto": apps_model.proto_of_url(str(inst.cfg.get("url") or ""))}
                for inst in instances
                if isinstance(getattr(inst, "cfg", None), dict) and inst.cfg.get("sid")
            ]
        hop2_sids = VlessApp._system_tun_main_hop2_sids(data, nodes)
        hosts: list[str] = []
        seen: set[str] = set()
        for inst in instances:
            cfg = getattr(inst, "cfg", None)
            if not isinstance(cfg, dict):
                continue
            sid = str(cfg.get("sid") or "")
            url = str(cfg.get("url") or "")
            url_l = url.lstrip().lower()
            is_awg = url_l.startswith(("amneziawg://", "awg://")) or (
                callable(getattr(inst, "_is_amneziawg", None)) and inst._is_amneziawg() is True
            )
            is_direct_awg = is_awg and not getattr(inst, "_bridge_port", None)
            in_direct = sid in direct or cfg.get("tun_bypass") is True
            in_main_hop2 = sid in hop2_sids
            if not (in_direct or is_direct_awg or in_main_hop2):
                continue
            try:
                host = _server_dest_cached(url)[0]
            except Exception:
                continue
            if not host:
                continue
            if not in_direct and VlessApp._system_tun_is_ip(host):
                continue
            key = host.strip().strip(".").lower()
            if key and key not in seen:
                seen.add(key)
                hosts.append(host)
        return hosts

    def _system_tun_resolve_missing(self, missing: list[str]) -> bool:
        """Throttled background A-record resolution for non-IP direct_domains missing from self._system_tun_ips so
        _system_tun_reload_tick can populate mihomo 'hosts' on the next tick instead of waiting 300 s."""
        if not missing or getattr(self, "_system_tun_resolve_busy", False):
            return False
        now_fn = getattr(self, "_system_tun_now", None)
        now = now_fn() if callable(now_fn) else time.monotonic()
        gap = getattr(self, "SYSTEM_TUN_RESOLVE_GAP_S", VlessApp.SYSTEM_TUN_RESOLVE_GAP_S)
        tried = getattr(self, "_system_tun_resolve_tried", None)
        if not isinstance(tried, dict):
            tried = {}
            self._system_tun_resolve_tried = tried
        due: list[str] = []
        for raw in missing:
            name = str(raw or "").strip().strip(".").lower()
            if not name or VlessApp._system_tun_is_ip(name) or name in due:
                continue
            if now - tried.get(name, -1e9) < gap:
                continue
            due.append(name)
        if not due:
            return False
        for name in due:
            tried[name] = now
        self._system_tun_resolve_busy = True

        def work():
            try:
                import chains_model
                resolved: dict[str, list[str]] = {}
                for host in due:
                    try:
                        ips = chains_model._resolve_a(host)
                    except Exception:
                        ips = []
                    if ips:
                        resolved[host] = list(ips)
                if resolved:
                    VlessApp._system_tun_merge_ips(self, resolved)
            except Exception:
                pass
            finally:
                self._system_tun_resolve_busy = False
        threading.Thread(target=work, daemon=True, name="system-tun-resolve").start()
        return True

    def _system_tun_fallback_ports(self, setting: dict, data: dict, active_port: int) -> list[int]:
        """Collect alive local SOCKS5 ports of Reserve (Р1 / Р2) and secondary Main chains (excluding active_port,
        capped at SYSTEM_TUN_MAX_FALLBACK_PORTS) for the v2s-main fallback proxy-group."""
        if not isinstance(data, dict) or not data.get("chains"):
            return []
        try:
            import chains_model
        except Exception:
            return []
        states = self._system_tun_load_chains_state()
        mod = self._system_tun_module()
        socks_alive = getattr(mod, "_socks_alive", None)
        candidates: list[dict] = []
        for rslot in (1, 2):
            rc = chains_model.reserve_chain(data, rslot)
            if not isinstance(rc, dict):
                continue
            rsv_on = (
                chains_model.parallel_nodes_enabled()
                if rslot == 1
                else chains_model.reserve_settings(rslot)["enabled"]
            )
            if not rsv_on or VlessApp._system_tun_chain_is_explicit_through_main(chains_model, rc):
                continue
            candidates.append(rc)
        if isinstance(setting, dict) and setting.get("main2_enabled"):
            sec_slot = 1 if setting.get("tun_slot") == 2 else 2
            sec_main = chains_model.system_tun_chain(data, slot=sec_slot)
            if isinstance(sec_main, dict):
                candidates.append(sec_main)
        max_ports = int(getattr(self, "SYSTEM_TUN_MAX_FALLBACK_PORTS", VlessApp.SYSTEM_TUN_MAX_FALLBACK_PORTS))
        # Determine active main chain's hop-1 ref so independent-entry fallbacks are prioritized over shared-donor ones
        active_slot = 2 if (isinstance(setting, dict) and setting.get("main2_enabled") and setting.get("tun_slot") == 2) else 1
        active_main = chains_model.system_tun_chain(data, slot=active_slot)
        active_hop1_ref = ""
        if isinstance(active_main, dict):
            ahops = active_main.get("hops") or []
            if ahops and isinstance(ahops[0], dict):
                active_hop1_ref = str(ahops[0].get("ref") or "").strip()

        def _shares_entry(c: dict) -> bool:
            if not active_hop1_ref:
                return False
            chops = c.get("hops") or []
            if chops and isinstance(chops[0], dict):
                return str(chops[0].get("ref") or "").strip() == active_hop1_ref
            return False

        ordered_candidates = sorted(candidates, key=lambda c: (1 if _shares_entry(c) else 0))
        out: list[int] = []
        for c in ordered_candidates:
            try:
                p = int(c.get("port") or 0)
            except (TypeError, ValueError):
                continue
            if not (0 < p < 65536) or p == active_port or p in out:
                continue
            cid = str(c.get("id") or "")
            st = states.get(cid) if (cid and isinstance(states, dict)) else None
            if isinstance(st, dict):
                ok_val = st.get("ok")
                if not st.get("running") or ok_val is False:
                    alive = False
                elif ok_val is True:
                    alive = True
                elif callable(socks_alive):
                    try:
                        alive = socks_alive(p, timeout=0.05) is True
                    except TypeError:
                        alive = socks_alive(p) is True
                    except Exception:
                        alive = False
                else:
                    alive = True
            elif callable(socks_alive):
                try:
                    alive = socks_alive(p, timeout=0.05) is True
                except TypeError:
                    alive = socks_alive(p) is True
                except Exception:
                    alive = False
            else:
                alive = False
            if alive:
                out.append(p)
                if len(out) >= max_ports:
                    break
        return out

    def _system_tun_spec(self, setting: dict, data: dict, direct: frozenset):
        mod = self._system_tun_module()
        hosts = VlessApp._system_tun_extra_domains(self, data, direct)
        # never bin\xray.exe / bin\mihomo.exe: every node runs them - the direct nodes are kept off the TUN by
        # sendThrough = the physical IP (Windows sends such sockets past the TUN); they run bin\xray-direct.exe so
        # that LeakGuard can tell them apart
        # the names with addresses the host knows already (_system_tun_take_ips / _system_tun_merge_ips): the section
        # "hosts" of mihomo - an answer with no network (under the strict firewall of LeakGuard mihomo.exe has no rule
        # for DoH directly)
        known = getattr(self, "_system_tun_ips", None) or {}
        direct_hosts = {}
        missing = []
        for host in hosts:
            name = host.strip().strip(".").lower()
            if not name or VlessApp._system_tun_is_ip(name):
                continue
            if known.get(name):
                direct_hosts[name] = list(known[name])
            elif name not in missing:
                missing.append(name)
        if missing and isinstance(setting, dict) and setting.get("enabled"):
            VlessApp._system_tun_resolve_missing(self, missing)
        direct_programs = []
        try:
            from vless2socks.xray import config_builder
            dx = config_builder.ensure_direct_xray()
            if dx:
                dx_str = str(dx)
                if dx_str not in direct_programs:
                    direct_programs.append(dx_str)
        except Exception:
            pass
        try:
            from vless2socks import awg_backends
            global_eng = settings_manager.normalize_awg_engine(
                settings_manager.get_setting(settings_manager.AWG_ENGINE_KEY, "auto")
            )
            for inst in list(self.instances):
                url_l = str(inst.cfg.get("url") or "").lstrip().lower()
                if not url_l.startswith(("amneziawg://", "awg://")):
                    continue
                if getattr(inst, "_bridge_port", None):
                    continue
                eff_eng = str(getattr(inst, "awg_active_engine", "") or inst.cfg.get("awg_engine") or global_eng).strip().lower()
                if eff_eng == "awg-wireproxy":
                    wp = awg_backends.find_awg_wireproxy() or (ROOT_DIR / "bin" / awg_backends.WIREPROXY_EXE)
                    wp_str = str(wp)
                    if wp_str not in direct_programs:
                        direct_programs.append(wp_str)
                    break
        except Exception:
            pass
        active_port = VlessApp._system_tun_active_port(setting)
        app_rules = VlessApp._system_tun_app_rules(self, data)
        fallback_ports = VlessApp._system_tun_fallback_ports(self, setting, data, active_port)
        direct_server_ips: list[str] = []
        seen_ips: set[str] = set()
        for host in hosts:
            h_clean = str(host or "").strip().strip("[]")
            if h_clean and VlessApp._system_tun_is_ip(h_clean) and h_clean not in seen_ips:
                seen_ips.add(h_clean)
                direct_server_ips.append(h_clean)
        for ip_list in direct_hosts.values():
            for ip in ip_list or ():
                ip_s = str(ip or "").strip()
                if ip_s and ip_s not in seen_ips:
                    seen_ips.add(ip_s)
                    direct_server_ips.append(ip_s)
        active_slot = (
            2 if (isinstance(setting, dict) and setting.get("main2_enabled") and setting.get("tun_slot") == 2) else 1
        )
        raw_mode = (setting or {}).get("mode2" if active_slot == 2 else "mode") if isinstance(setting, dict) else None
        tun_mode = str(raw_mode or "manual").strip().lower()
        if tun_mode in ("2awg", "2xawg", "triple_awg", "3awg", "3xawg"):
            tun_mode = "dual_awg"
        explicit_mtu = (setting or {}).get("mtu") if isinstance(setting, dict) else None
        try:
            explicit_mtu_int = int(explicit_mtu) if explicit_mtu is not None and not isinstance(explicit_mtu, bool) else 0
        except (TypeError, ValueError):
            explicit_mtu_int = 0
        if 1200 <= explicit_mtu_int <= 1500:
            tun_mtu = explicit_mtu_int
        else:
            use_dual_mtu = tun_mode in ("dual_awg_dual_awg", "dual_awg")
            fallback_mtu = 1280 if use_dual_mtu else 1360
            raw_mtu = getattr(mod, "TUN_MTU_DUAL_AWG" if use_dual_mtu else "TUN_MTU_SAFE", fallback_mtu)
            tun_mtu = raw_mtu if isinstance(raw_mtu, int) and not isinstance(raw_mtu, bool) else fallback_mtu
        block_quic = bool((setting or {}).get("block_quic", True)) if isinstance(setting, dict) else True
        kw = dict(socks_port=active_port, tun_name=str(setting["tun_name"]),
                  direct_programs=direct_programs, egress="", direct_domains=hosts)
        try:
            import dataclasses
            fields = {f.name for f in dataclasses.fields(mod.SystemTunSpec)}
        except TypeError:
            fields = {"direct_hosts", "app_rules", "fallback_ports", "direct_server_ips", "mtu", "block_quic"}
        opt_fields = {
            "direct_hosts": direct_hosts,
            "app_rules": app_rules,
            "fallback_ports": fallback_ports,
            "direct_server_ips": direct_server_ips,
            "mtu": tun_mtu,
            "block_quic": block_quic,
        }
        full_kw = {**kw, **{k: v for k, v in opt_fields.items() if k in fields}}
        try:
            return mod.SystemTunSpec(**full_kw)
        except TypeError:
            pass
        # Graceful fallback for older / mock SystemTunSpec definitions
        for subset in (
            ("direct_hosts", "app_rules", "fallback_ports"),
            ("direct_hosts", "app_rules"),
            ("direct_hosts",),
            (),
        ):
            try:
                return mod.SystemTunSpec(**{**kw, **{k: opt_fields[k] for k in subset if k in fields}})
            except TypeError:
                continue
        return mod.SystemTunSpec(**kw)

    @staticmethod
    def _system_tun_is_ip(host: str) -> bool:
        try:
            ipaddress.ip_address(str(host or "").strip().strip("[]"))
            return True
        except ValueError:
            return False

    def _system_tun_merge_ips(self, mapping: dict) -> bool:
        """Copy-on-write merge of {domain: [IPv4]} into self._system_tun_ips (safe while the GUI thread reads it).
        Empty/invalid entries are ignored so previously known addresses are never lost."""
        fresh: dict[str, list[str]] = {}
        for raw_name, raw_ips in (mapping or {}).items():
            name = str(raw_name or "").strip().strip(".").lower()
            if not name or VlessApp._system_tun_is_ip(name):
                continue
            ips: list[str] = []
            for raw in raw_ips or []:
                try:
                    ip = str(ipaddress.IPv4Address(str(raw).strip()))
                except ValueError:
                    continue
                if ip not in ips:
                    ips.append(ip)
            if ips:
                fresh[name] = sorted(ips)
        if not fresh:
            return False
        with VlessApp._SYSTEM_TUN_IPS_LOCK:
            prev = getattr(self, "_system_tun_ips", None) or {}
            merged = dict(prev)
            merged.update(fresh)
            self._system_tun_ips = merged
        return merged != prev

    def _system_tun_take_ips(self, state: dict) -> None:
        """The addresses of the servers from a fresh runtime/system_tun.json state (pool / direct / probe / current:
        {"host", "ips"}) -> self._system_tun_ips {name: [IPv4]} for the "hosts" of the TUN config. A NEW dict every
        time (read from the GUI thread while a background thread calls this); a name with no address in the new
        answer (DNS failed, an empty answer) keeps the addresses known before; a name that is an IP is left out."""
        rows = []
        for key in ("pool", "direct", "probe"):
            part = state.get(key)
            rows.extend(part if isinstance(part, list) else [])
        rows.append(state.get("current"))
        mapping: dict[str, list] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("host") or "").strip().strip(".").lower()
            if not name or VlessApp._system_tun_is_ip(name):
                continue
            ips = row.get("ips") or []
            if ips:
                mapping.setdefault(name, []).extend(ips)
        VlessApp._system_tun_merge_ips(self, mapping)

    def _system_tun_ips_ready(self, data: dict, now: float) -> bool:
        """True - the TUN may be started: the address of the hop 1 server of the main node is known (it goes to the
        "hosts" of the config), there is nothing to wait for (no hop 1, its server is an IP), or
        SYSTEM_TUN_IPS_WAIT_S passed since the start was first wanted. Waiting is not a start attempt."""
        import chains_model
        from vless2socks import chain_runtime
        chain = chains_model.tun_main_chain(data) or chains_model.system_tun_chain(data)
        ref = str(((chain or {}).get("hops") or [{}])[0].get("ref") or "") if chain else ""
        host = ""
        for inst in list(self.instances) if ref else []:
            if str(inst.cfg.get("sid") or "") == ref:
                try:
                    host = str(_server_dest_cached(str(inst.cfg.get("url") or ""))[0] or "")
                except Exception:
                    host = ""
                break
        host = host.strip().strip(".").lower()
        if not host or self._system_tun_is_ip(host) or (getattr(self, "_system_tun_ips", None) or {}).get(host):
            return True
        since = getattr(self, "_system_tun_ips_wait_at", None)
        if since is None:
            self._system_tun_ips_wait_at = since = now
        if now - since < self.SYSTEM_TUN_IPS_WAIT_S:
            return False
        if not getattr(self, "_system_tun_ips_late", False):
            self._system_tun_ips_late = True
            self._log(f"⚠️ [System TUN] адрес сервера {host} не получен за {int(self.SYSTEM_TUN_IPS_WAIT_S)} с - "
                      "TUN запускается без него")
        return True

    @staticmethod
    def _system_tun_conf_sig(spec) -> str:
        """What reload can change in a running TUN: the server names, their addresses, and app rules of a spec."""
        def get(key):
            return spec.get(key) if isinstance(spec, dict) else getattr(spec, key, None)
        hosts = get("direct_hosts")
        app_rules = []
        for r in get("app_rules") or []:
            if isinstance(r, dict):
                grp = str(r.get("group") or "")
                apps = sorted(str(a).lower() for a in (r.get("apps") or []))
                ports = [int(p) for p in (r.get("ports") or ([r["port"]] if r.get("port") else []))]
            else:
                grp = str(getattr(r, "group", "") or "")
                apps = sorted(str(a).lower() for a in (getattr(r, "apps", None) or []))
                ports = [int(p) for p in (getattr(r, "ports", None) or ([getattr(r, "port", 0)] if getattr(r, "port", 0) else []))]
            app_rules.append([grp, apps, ports])
        fb_ports: list[int] = []
        for raw_p in get("fallback_ports") or []:
            if isinstance(raw_p, bool):
                continue
            try:
                p = int(raw_p)
            except (TypeError, ValueError):
                continue
            if 0 < p < 65536 and p not in fb_ports:
                fb_ports.append(p)
        return json.dumps([sorted(str(d).strip().lower() for d in get("direct_domains") or []),
                           sorted((str(k), sorted(str(ip) for ip in v))
                                  for k, v in (hosts if isinstance(hosts, dict) else {}).items()),
                           app_rules,
                           fb_ports])

    def _system_tun_unblock(self) -> None:
        """A new run of start attempts: the count and the block are dropped; the result of a start that is still
        running (an older setting) is not counted (_system_tun_epoch)."""
        self._system_tun_tries = 0
        self._system_tun_start_blocked = ""
        self._system_tun_waiting_net = False
        self._system_tun_epoch = getattr(self, "_system_tun_epoch", 0) + 1

    @staticmethod
    def _system_tun_is_no_egress(mod, st: Any) -> bool:
        """True when TUN start failed strictly because no physical interface (Wi-Fi / Ethernet) is up yet (before UAC)."""
        checker = getattr(mod, "is_no_egress_error", None)
        if callable(checker):
            try:
                res = checker(st)
                if isinstance(res, bool):
                    return res
            except Exception:
                pass
        if not isinstance(st, dict):
            return False
        if str(st.get("error_code") or "") == "no_egress":
            return True
        err = str(st.get("error") or "")
        return err.startswith("не найден физический интерфейс (Wi-Fi / Ethernet) с выходом в интернет")

    def _system_tun_chains_runtime_dir(self) -> Path:
        custom = getattr(self, "_chains_runtime_dir", None)
        if custom:
            return Path(custom)
        root = getattr(settings_manager, "ROOT_DIR", None) or ROOT_DIR
        return Path(root) / "runtime" / "mods" / "chains"

    def _system_tun_write_net_changed(self) -> Optional[Path]:
        """Write current epoch float atomically to runtime/mods/chains/net_changed.ts so chains_watcher wakes and
        prioritizes the System TUN main chain immediately; swallows all IO errors."""
        try:
            rt_dir = self._system_tun_chains_runtime_dir()
            rt_dir.mkdir(parents=True, exist_ok=True)
            target = rt_dir / "net_changed.ts"
            tmp = target.with_name(f"{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            text = f"{time.time():.6f}\n"
            try:
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, target)
            finally:
                try:
                    tmp.unlink()
                except OSError:
                    pass
            return target
        except Exception:
            return None

    def _system_tun_on_network_change(self, prev=None, phys=None) -> bool:
        """Network adapter appeared or changed IP: signal chains_watcher via runtime/mods/chains/net_changed.ts,
        prioritize Main/Reserve direct/donor rebinds & health sweep, invalidate cached interface list, and
        immediately wake a TUN waiting for a physical interface (never unblocks a real UAC rejection)."""
        self._system_tun_write_net_changed()
        self._status_poll_next_at = 0.0
        if prev and phys and prev != phys:
            try:
                tier0, tier1 = self._system_tun_priority_sids()
                prio_sids = tier0 | tier1
                if prio_sids and callable(getattr(self, "system_tun_force_rebind", None)):
                    self.system_tun_force_rebind(prio_sids)
            except Exception:
                pass
        waiting = bool(getattr(self, "_system_tun_waiting_net", False))
        blocked = str(getattr(self, "_system_tun_start_blocked", "") or "")
        blocked_no_net = bool(blocked and blocked.startswith(
            "не найден физический интерфейс (Wi-Fi / Ethernet) с выходом в интернет"
        ))
        if not waiting and not blocked_no_net:
            if getattr(self, "_system_tun_running", False):
                try:
                    from vless2socks import amneziawg
                    amneziawg.invalidate_interface_cache()
                except Exception:
                    pass
            return False
        try:
            from vless2socks import amneziawg
            amneziawg.invalidate_interface_cache()
        except Exception:
            pass
        if blocked_no_net:
            self._system_tun_unblock()
        self._system_tun_check_at = -1e9
        return True

    def system_tun_retry(self) -> bool:
        """"Запустить TUN ещё раз" (the web UI, a menu): after SYSTEM_TUN_START_TRIES failed starts the host stops
        asking for UAC (self._system_tun_start_blocked - the error text); this drops the block, the next tick
        starts the TUN again. True - the option is on (a start will be tried)."""
        try:
            from vless2socks import amneziawg
            amneziawg.invalidate_interface_cache()
        except Exception:
            pass
        self._system_tun_unblock()
        self._system_tun_check_at = -1e9
        return bool(settings_manager.get_system_tun()["enabled"])

    def clear_node_tun_bypass(self, sids) -> list[str]:
        """Clear instances.json 'tun_bypass' on the given proxy sids, save instances.json once, return cleared sids."""
        want = {str(s or "").strip() for s in (sids or ()) if str(s or "").strip()}
        if not want:
            return []
        cleared: list[str] = []
        for inst in list(getattr(self, "instances", None) or []):
            cfg = getattr(inst, "cfg", None)
            if not isinstance(cfg, dict):
                continue
            sid = str(cfg.get("sid") or "")
            if sid in want and cfg.get("tun_bypass") is True:
                cfg.pop("tun_bypass", None)
                cleared.append(sid)
                if hasattr(self, "update_overview_card"):
                    try:
                        self.update_overview_card(inst)
                    except Exception:
                        pass
                log_fn = getattr(inst, "_log", None)
                if callable(log_fn):
                    try:
                        log_fn("↗ Напрямую, мимо TUN: выкл (Through Главный TUN)")
                    except Exception:
                        pass
        if cleared and hasattr(self, "save_all"):
            self.save_all()
        return cleared

    def system_tun_force_rebind(self, sids=None) -> int:
        """Reset per-instance System TUN rebind cooldown so _system_tun_rebind restarts affected nodes immediately."""
        want = None if sids is None else {str(s or "").strip() for s in sids if str(s or "").strip()}
        count = 0
        for inst in list(getattr(self, "instances", None) or []):
            cfg = getattr(inst, "cfg", None)
            sid = str(cfg.get("sid") or "") if isinstance(cfg, dict) else ""
            if want is not None and sid not in want:
                continue
            inst._system_tun_restart_at = -1e9
            count += 1
        return count

    def _system_tun_reload_tick(self, mod, setting: dict, data: dict, direct: frozenset, now: float) -> None:
        """The TUN runs and the server names / addresses / app rules changed: the new config goes to mihomo over its
        controller (system_tun.reload - the adapter stays, no UAC), in a background thread, at most once per
        SYSTEM_TUN_RELOAD_GAP_S (app_rules changes reload at once). False (another port / adapter / egress, no
        controller, mihomo refused) is NEVER a reason to restart the TUN (a restart = UAC): one log line, again not
        before SYSTEM_TUN_RELOAD_RETRY_S."""
        if not getattr(self, "_system_tun_running", False) or not callable(getattr(mod, "reload", None)):
            return
        if now < getattr(self, "_system_tun_reload_hold", -1e9):
            return
        spec = self._system_tun_spec(setting, data, direct)
        conf = self._system_tun_conf_sig(spec)
        prev_conf = getattr(self, "_system_tun_conf", None)
        if conf == prev_conf:
            return
        urgent_reload = False
        try:
            cur_parts = json.loads(conf)
            prev_parts = json.loads(prev_conf) if isinstance(prev_conf, str) else None
            apps_changed = prev_parts is not None and (len(prev_parts) < 3 or prev_parts[2] != cur_parts[2])
            fb_changed = prev_parts is not None and (len(prev_parts) < 4 or prev_parts[3] != cur_parts[3])
            urgent_reload = apps_changed or fb_changed
        except Exception:
            urgent_reload = False
        if not urgent_reload and now - getattr(self, "_system_tun_reload_at", -1e9) < self.SYSTEM_TUN_RELOAD_GAP_S:
            return
        self._system_tun_reload_at = now
        self._system_tun_reload_busy = True

        def work():
            why = ""
            deferred = False
            try:
                ok = mod.reload(spec) is True
                if ok:
                    try:
                        deferred = getattr(mod.manager(), "_reload_deferred", False) is True
                    except Exception:
                        deferred = False
                else:
                    try:
                        why = mod.manager().error
                    except Exception:
                        why = ""
            except Exception as e:
                ok, why = False, f"{type(e).__name__}: {e}"
            try:
                if ok and deferred:
                    pass
                elif ok:
                    self._system_tun_conf = conf
                    parts = json.loads(conf)
                    apps_n = len(parts[2]) if len(parts) > 2 else 0
                    fb_n = len(parts[3]) if len(parts) > 3 else 0
                    extra = (f", приложений {apps_n}" if apps_n else "") + (f", резервов {fb_n}" if fb_n else "")
                    self._safe_log_app("🛡 [System TUN] конфиг обновлён без перезапуска: имён серверов "
                                       f"{len(parts[0])}, с адресами {len(parts[1])}{extra}")
                else:
                    self._system_tun_reload_hold = now + self.SYSTEM_TUN_RELOAD_RETRY_S
                    why = why if isinstance(why, str) and why else "причина неизвестна"
                    self._safe_log_app(f"⚠️ [System TUN] конфиг на лету не обновлён: {why}; TUN не перезапускается, "
                                       f"повтор через {int(self.SYSTEM_TUN_RELOAD_RETRY_S)} с")
            finally:
                self._system_tun_reload_busy = False
        threading.Thread(target=work, daemon=True, name="system-tun-reload").start()

    def _system_tun_supervise(self, setting: dict, data: dict, direct: frozenset) -> None:
        mod = self._system_tun_module()
        if mod is None:
            return
        active_port = self._system_tun_active_port(setting)
        sig = (bool(setting["enabled"]), active_port, str(setting["tun_name"]))
        # what the USER set (the option, not "the main node is up"): a change = a new run of start attempts
        user = (bool(setting["enabled"] or setting.get("wanted")), sig[1], sig[2])
        if user != getattr(self, "_system_tun_user", None):
            self._system_tun_user = user
            self._system_tun_unblock()
        if getattr(self, "_system_tun_busy", False) or getattr(self, "_system_tun_reload_busy", False):
            return
        last = getattr(self, "_system_tun_sig", None)
        now = self._system_tun_now()
        if not sig[0]:
            self._system_tun_ips_wait_at, self._system_tun_ips_late = None, False
            self._system_tun_waiting_net = False
        retry_gap = (self.SYSTEM_TUN_NO_NET_RETRY_S
                     if getattr(self, "_system_tun_waiting_net", False) else self.SYSTEM_TUN_RETRY_S)
        if last == sig and (not sig[0] or now - getattr(self, "_system_tun_check_at", -1e9) < retry_gap):
            if sig[0]:
                self._system_tun_reload_tick(mod, setting, data, direct, now)
            return
        if last is None and not sig[0]:
            self._system_tun_sig = sig        # off at start: nothing to stop (never touch a TUN of another run)
            return
        if sig[0] and not self._system_tun_ips_ready(data, now):
            return                            # the address of the hop 1 server is not known yet: not an attempt
        self._system_tun_check_at = now
        spec = self._system_tun_spec(setting, data, direct) if sig[0] else None
        conf = self._system_tun_conf_sig(spec) if sig[0] else None
        epoch = getattr(self, "_system_tun_epoch", 0)
        self._system_tun_busy = True

        def work():
            try:
                if not sig[0]:
                    self._system_tun_running = False
                    mod.stop()
                    self._safe_log_app("🛡 [System TUN] выключен")
                    return
                st = mod.status()
                changed = last is not None and last != sig and last[0]
                if changed and st.get("state") in ("running", "starting"):
                    self._system_tun_running = False
                    mod.stop()                # a new port / adapter name: the TUN starts again
                    st = mod.status()
                if st.get("state") == "running":
                    self._system_tun_running = True
                    self._system_tun_tries, self._system_tun_start_blocked = 0, ""
                    self._system_tun_waiting_net = False
                    return
                self._system_tun_running = False
                if st.get("state") == "starting" or getattr(self, "_system_tun_start_blocked", ""):
                    return                    # blocked: the status is still looked at, no start (= no UAC prompt)
                head = f"🛡 [System TUN] {sig[2]} -> SOCKS5 127.0.0.1:{sig[1]}: "
                ok = mod.start(spec)
                if ok:
                    self._system_tun_conf = conf
                    st = mod.wait_started()   # the UAC answer and the adapter (up to ~30 s, this thread only)
                else:
                    st = mod.status()
                st = st if isinstance(st, dict) else {}
                state = str(st.get("state") or "") if ok else "stopped"
                if state == "running":
                    self._system_tun_running = True
                    self._system_tun_tries, self._system_tun_start_blocked = 0, ""
                    self._system_tun_waiting_net = False
                    self._safe_log_app(head + "запущен")
                    return
                if state != "stopped":
                    self._system_tun_waiting_net = False
                    self._safe_log_app(head + "запускается")
                    return
                err = str(st.get("error") or "") or "TUN не запустился"
                if epoch != getattr(self, "_system_tun_epoch", 0):
                    self._safe_log_app(head + f"не запущен: {err}")      # a start of an older setting: not counted
                    return
                if not ok and self._system_tun_is_no_egress(mod, st):
                    # No physical adapter up yet (OS boot / Wi-Fi connecting / offline): UAC was never invoked,
                    # so never burn SYSTEM_TUN_START_TRIES; keep waiting and retry as soon as network appears.
                    was_waiting = bool(getattr(self, "_system_tun_waiting_net", False))
                    self._system_tun_waiting_net = True
                    if not was_waiting:
                        self._safe_log_app(head + f"ожидание сети: {err} (UAC не запрашивался, автозапуск при появлении сети)")
                    return
                self._system_tun_waiting_net = False
                tries = getattr(self, "_system_tun_tries", 0) + 1
                self._system_tun_tries = tries
                if tries >= self.SYSTEM_TUN_START_TRIES:
                    self._system_tun_start_blocked = err
                    self._safe_log_app(head + f"не запущен: {err} - попыток: {tries}, больше не запускается "
                                       "(измените настройку главного узла или запустите TUN ещё раз вручную)")
                else:
                    self._safe_log_app(head + f"не запущен: {err} (попытка {tries} из "
                                       f"{self.SYSTEM_TUN_START_TRIES})")
            except Exception as e:
                self._safe_log_app(f"⚠️ [System TUN] {type(e).__name__}: {e}")
            finally:
                self._system_tun_sig = sig
                self._system_tun_busy = False
        threading.Thread(target=work, daemon=True, name="system-tun").start()

    def _safe_log_app(self, text: str) -> None:
        try:
            self.after(0, lambda: self._log(text))
        except Exception:
            pass

    def _system_tun_stop(self) -> None:
        """Exit of vless2socks: the TUN goes down (it would send every program into a dead main node)."""
        mod = self._system_tun_module()
        if mod is None:
            return
        if getattr(self, "_system_tun_sig", None) is None and not settings_manager.system_tun_enabled():
            return
        mod.stop()

    def _system_tun_state(self, setting: dict, data: dict, nodes: list,
                          direct: Optional[frozenset] = None) -> None:
        """runtime/system_tun.json for LeakGuard (chains_model.leakguard_state; the A records resolved in a
        background thread; system_tun.write_leakguard_state writes atomically and skips an unchanged state)."""
        mod = self._system_tun_module()
        if mod is None or getattr(self, "_system_tun_state_busy", False):
            return
        import chains_model
        from vless2socks import chain_runtime
        servers = {}
        for inst in list(self.instances):
            sid = str(inst.cfg.get("sid") or "")
            if not sid:
                continue
            try:
                servers[sid] = _server_dest_cached(str(inst.cfg.get("url") or ""))
            except Exception:
                continue
        chain = chains_model.tun_main_chain(data) or chains_model.system_tun_chain(data)
        cur = str(((chain or {}).get("hops") or [{}])[0].get("ref") or "") if chain else ""
        bridge_bound = self._system_tun_bridge_bound_sids(data, nodes)
        base_flags = [n["sid"] for n in nodes if n.get("tun_bypass") and n["sid"] not in bridge_bound]
        try:
            base_plan = chains_model.tun_direct_plan(data, nodes, base_flags, setting=setting)
        except TypeError:
            base_plan = chains_model.tun_direct_plan(data, nodes, base_flags)
        extra_direct = (set(direct) - set(base_plan) - bridge_bound) if direct else set()
        flags = list(base_flags) + [s for s in sorted(extra_direct) if s not in base_flags]
        if extra_direct:
            try:
                plan = chains_model.tun_direct_plan(data, nodes, flags, setting=setting)
            except TypeError:
                plan = chains_model.tun_direct_plan(data, nodes, flags)
        else:
            plan = base_plan
        # the option is on (also while the direct set is empty and the main node is down): "probe" - the candidates
        # of the direct probe - and "direct_xray" are written, LeakGuard lets bin/xray-direct.exe probe them
        wanted = bool(setting.get("enabled") or setting.get("wanted"))
        setting = {k: v for k, v in setting.items() if k != "wanted"}
        cands = chains_model.direct_probe_candidates(nodes) if wanted else []
        extra_domains = VlessApp._system_tun_extra_domains(self, data, frozenset(plan), nodes=nodes)
        extra_names = sorted({
            d.strip().strip(".").lower()
            for d in extra_domains
            if d and not VlessApp._system_tun_is_ip(d)
        })
        key = json.dumps([setting, wanted, [(s, servers.get(s)) for s in cands],
                          (chain or {}).get("id"), cur, plan, [servers.get(s) for s in plan],
                          [(n["sid"], n["name"], n["port"]) for n in nodes if n["sid"] in plan],
                          [(c.get("id"), c.get("name"), c.get("port")) for c in data.get("chains", [])
                           if chains_model.tun_bypass(c)],
                          extra_names], sort_keys=True, default=str)
        now = time.monotonic()
        if key == getattr(self, "_system_tun_state_key", None) and \
                now - getattr(self, "_system_tun_state_at", -1e9) < self.SYSTEM_TUN_STATE_EVERY_S:
            return
        if not wanted and getattr(self, "_system_tun_state_key", None) is None \
                and not (APP_DIR / "runtime" / "system_tun.json").exists():
            self._system_tun_state_key, self._system_tun_state_at = key, now
            return                            # never on, nothing to tell LeakGuard
        self._system_tun_state_key, self._system_tun_state_at = key, now
        self._system_tun_state_busy = True
        xray = str(APP_DIR / "bin" / "xray.exe")

        def work():
            try:
                from vless2socks.xray import config_builder
                exe = config_builder.ensure_direct_xray() if wanted else None
                state = chains_model.leakguard_state(data, setting, servers, xray=xray, nodes=nodes,
                                                     node_flags=flags, direct_xray=str(exe or ""), probe=wanted)
                extra_ips: dict[str, list[str]] = {}
                if wanted and extra_names:
                    state_hosts: set[str] = set()
                    for k in ("pool", "direct", "probe"):
                        for row in (state.get(k) or []):
                            if isinstance(row, dict) and row.get("host"):
                                state_hosts.add(str(row["host"]).strip().strip(".").lower())
                    cur_row = state.get("current")
                    if isinstance(cur_row, dict) and cur_row.get("host"):
                        state_hosts.add(str(cur_row["host"]).strip().strip(".").lower())
                    for host in extra_names:
                        if host in state_hosts:
                            continue
                        try:
                            ips = chains_model._resolve_a(host)
                        except Exception:
                            ips = []
                        if ips:
                            extra_ips[host] = list(ips)
                if extra_ips:
                    VlessApp._system_tun_merge_ips(self, extra_ips)
                VlessApp._system_tun_take_ips(self, state)      # the same A records: the "hosts" of the TUN config
                mod.write_leakguard_state(state)
            except Exception as e:
                self._safe_log_app(f"⚠️ [System TUN] runtime/system_tun.json: {type(e).__name__}: {e}")
            finally:
                self._system_tun_state_busy = False
        threading.Thread(target=work, daemon=True, name="system-tun-state").start()

    def _tagged_upkeep_nodes(self) -> list:
        """Running nodes a live mod tagged ``keep_fresh`` (e.g. the ones SystemProfile sets ride)."""
        ports = self._node_tags_store().keep_fresh_ports()
        return [n for n in list(self.instances) if self._inst_port(n) in ports
                and n.running and not n.is_transitioning]

    def _tagged_upkeep(self) -> None:
        """Keeps every keep_fresh connection current (user's request 04.11.2026): a fresh IP check of each such
        running node (green globe = confirmed in this run, the mod shows the real exit IP), and for On-Bridge
        nodes a measurement of every bridge to the node's own server - a dead or much slower bridge is swapped
        for the best one (bridge.best_bridge, hysteresis + cooldown, strict choice respected). Pauses while the
        mod is not live (mod_nodes.NodeTagsStore.keep_fresh_ports)."""
        self._tagged_upkeep_at = time.monotonic()
        try:
            nodes = self._tagged_upkeep_nodes()
        except Exception as err:
            self._log(f"⚠️ [Upkeep] {err}")
            return
        for node in nodes:
            try:
                h, p = node.get_listen()
                geo_ip.invalidate_cache(h, int(p))
                node.check_geo_now()                 # + the bridge IP when it rides a bridge
            except Exception as err:
                node._safe_log(f"⚠️ [Upkeep] IP check: {err}")
        riders = [n for n in nodes if n._bridge_route_active() and getattr(n, "_bridge_port", None)
                  and not getattr(n, "_bridge_picking", False)]
        if riders:
            submit_background(lambda: self._rotate_bridges(riders))

    def _rotate_bridges(self, riders: list) -> None:
        """Worker: measure the bridges of each On-Bridge keep_fresh node against its server and move it to a
        better one when the bridge in use fails or is much slower (restart through the new bridge)."""
        from vless2socks import bridge
        for node in riders:
            try:
                pref, strict = node.bridge_choice()
                if strict:
                    continue                              # the user allowed only that bridge
                url = str(node.cfg.get("url", ""))
                info = bridge.server_of(url)
                if not info:
                    continue
                own = int(node.get_listen()[1])
                failed = set(getattr(node, "_bridge_failed", set()))
                current = getattr(node, "_bridge_port", None)
                cands = [p for p in node._bridge_candidates()
                         if p != own and p not in failed and self._bridge_state(p) == "up"]
                if current is not None and current not in cands:
                    cands.append(current)
                lat = bridge.measure_all(cands, *info, timeout=FRESH_BRIDGE_PROBE_TIMEOUT_S,
                                         socks=bridge.socks_upstream(url))
                target = bridge.best_bridge(lat, current, pref)
                shown = ", ".join(f":{p} {'-' if t is None else f'{t:.1f}s'}" for p, t in sorted(lat.items()))
                if target is None or target == current:
                    node._safe_log(f"🌉 [Upkeep] bridges: {shown} - staying on :{current}")
                    continue
                current_ok = lat.get(current) is not None
                if current_ok and time.time() - getattr(node, "_bridge_rotated_at", 0.0) < FRESH_BRIDGE_ROTATE_COOLDOWN_S:
                    continue                              # works, only slower: not more often than the cooldown
                node._bridge_auto_port = target
                node._bridge_rotated_at = time.time()
                node._record_bridge_event("auto", target)
                node._safe_log(f"🌉 [Upkeep] bridges: {shown} - :{current} "
                               f"{'is slow' if current_ok else 'does not reach the server'}, moving to :{target}")

                def restart(n=node):
                    if n in self.instances and n.running and not n.is_transitioning:
                        n.restart(blocking=False)
                node._dispatch_ui(restart)
            except Exception as err:
                node._safe_log(f"⚠️ [Upkeep] bridge rotation: {err}")

    def _apply_poll_results(self, statuses):
        # 19.11.2026 (CPU): one stat of settings.json for the whole tick (Watcher / Reviver / rotation read it per
        # node: py-spy ~5% of the GUI process); writes of this process are seen at once (settings_manager.read_scope)
        with settings_manager.read_scope():
            self._poll_sweep_running = False
            changed = False
            for inst, alive in statuses:
                if inst in self.instances:
                    if inst.apply_health_status(alive):
                        changed = True
            self._report_telegram_health()
            heal = getattr(type(self), "_restart_failing_telegram", None)
            if heal is not None:
                heal(self)
            net_check = getattr(type(self), "_check_network_route", None)
            # 19.11.2026 (CPU): with the address / route change notifications of Windows on (_net_change_watch: a
            # change re-checks at the next sweep) the periodic check is only a fallback - every NET_CHECK_IDLE_S
            net_every = NET_CHECK_IDLE_S if getattr(self, "_net_watch_on", False) else NET_CHECK_PERIOD_S
            if net_check is not None and time.monotonic() - getattr(self, "_net_check_at", -1e9) >= net_every:
                net_check(self)
            self._watcher_tick()
            if changed:
                self.update_tray_icon()
                self._update_header_stats()

    def _on_auto_backup_done(self):
        if hasattr(self, "backup_list_container"):
            self._render_available_backups()
            if hasattr(self, "last_backup_time_lbl"):
                now_str = settings_manager.get_setting("last_backup_time", "-")
                self.last_backup_time_lbl.config(text=t("lbl_last_backup_time", time=now_str), fg=C["green"])


#: На случай, если шаблона не оказалось и в сборке.
_FALLBACK_CONFIG = {
    "url": "",
    "listen": "127.0.0.1:1081",
    "username": "",
    "password": "",
    "udp": True,
    "connectTimeout": 10,
    "udpIdleTimeout": 60,
    "logLevel": "info",
    "backend": "auto",
    "xrayPath": "",
    "xrayLegacyConfig": False,
}


def _bootstrap_files() -> None:
    """Первый запуск: создать отсутствующие файлы из зашитых шаблонов и распаковать bin/."""
    try:
        unpack_bundled_bin()
    except Exception:
        pass

    plan = (
        (CONFIG_FILE, "config.example.json", _FALLBACK_CONFIG),
        (INSTANCES_FILE, "instances.example.json", [_FALLBACK_CONFIG]),
        (SETTINGS_FILE, "settings.example.json", settings_manager.DEFAULT_SETTINGS),
    )
    for target, template, fallback in plan:
        if target.exists():
            continue
        source = bundled(template)
        if source.is_file() and source != target:
            shutil.copyfile(source, target)
        else:
            target.write_text(
                json.dumps(fallback, indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )


def _fatal(details: str) -> None:
    """Показать ошибку запуска окном: в сборке без консоли её иначе не видно."""
    print(details, file=sys.stderr)
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("vless2socks — ошибка запуска", details)
        root.destroy()
    except Exception:
        pass


def _show_already_running_notice(duration_ms: int = 1200) -> None:
    """Отображает окно уведомления о том, что программа уже запущена, на duration_ms миллисекунд и закрывается."""
    try:
        root = tk.Tk()
        root.title("vless2socks")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#1e1e2e")

        frame = tk.Frame(root, bg="#1e1e2e", highlightbackground="#89b4fa", highlightthickness=2, padx=24, pady=16)
        frame.pack(fill="both", expand=True)

        tk.Label(
            frame,
            text="⚠️  " + t("already_running"),
            font=("Segoe UI", 11, "bold"),
            fg="#cdd6f4",
            bg="#1e1e2e"
        ).pack()

        root.update_idletasks()
        w = root.winfo_reqwidth()
        h = root.winfo_reqheight()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        x = (sw - w) // 2
        y = (sh - h) // 2
        root.geometry(f"{w}x{h}+{x}+{y}")

        root.after(duration_ms, root.destroy)
        root.mainloop()
    except Exception:
        pass


_LOCK_FILE_HANDLE = None


def _acquire_instance_lock() -> bool:
    """Пытается захватить блокировку единственного экземпляра приложения.
    Возвращает True, если экземпляр первый, False — если уже запущен.
    """
    global _LOCK_FILE_HANDLE
    lock_path = ROOT_DIR / ".vless2socks.lock"
    try:
        if sys.platform == "win32":
            import msvcrt
            f = open(lock_path, "a+b")
            f.seek(0)
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                _LOCK_FILE_HANDLE = f
                return True
            except (BlockingIOError, PermissionError, OSError):
                f.close()
                return False
        else:
            import fcntl
            f = open(lock_path, "a+b")
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                _LOCK_FILE_HANDLE = f
                return True
            except (BlockingIOError, PermissionError, OSError):
                f.close()
                return False
    except Exception:
        return True


def _release_instance_lock() -> None:
    """Освобождает блокировку приложения."""
    global _LOCK_FILE_HANDLE
    if _LOCK_FILE_HANDLE is not None:
        try:
            if sys.platform == "win32":
                import msvcrt
                _LOCK_FILE_HANDLE.seek(0)
                msvcrt.locking(_LOCK_FILE_HANDLE.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(_LOCK_FILE_HANDLE.fileno(), fcntl.LOCK_UN)
            _LOCK_FILE_HANDLE.close()
        except Exception:
            pass
        _LOCK_FILE_HANDLE = None


def main():
    # Started from inside a Claude Code session: its markers must not reach the CLI instances we start
    # (else "Transcript saving is off - inherited CLAUDE_CODE_CHILD_SESSION marker"), vless2socks/session_env.py
    from vless2socks.session_env import scrub_session_env
    scrub_session_env()
    # Если запущен с аргументами командной строки (фоновый прокси от GUI или прямой запуск)
    argv = sys.argv[1:]
    if "--webui" in argv:                            # web UI of a tab in its own process (main.run_webui)
        import main as cli_module
        return cli_module.run_webui(argv)
    if argv[:1] == ["--udp-dup"]:                    # udp_dup of a chain ("Дублирование через VPS", chains_units)
        from vless2socks import udp_dup
        return udp_dup.main(argv[1:])
    if "--mod-restart" in argv:                      # "Обновить" in a mod's window: restart it from outside
        return mod_host.restart_cli(argv)
    if "--mod" in argv:                              # a mod in its own process (frozen exe, MODS_CONTRACT.md)
        i = argv.index("--mod")
        return mod_host.run_mod_in_process(argv[i + 1] if i + 1 < len(argv) else "", rest=argv[i + 2:])
    if "--profiles-console" in argv:                 # old switch of the Пульт профилей = mod "profiles" (SPEC 20)
        return mod_host.run_mod_in_process("profiles", rest=[])
    if argv:
        try:
            unpack_bundled_bin()
        except Exception:
            pass
        if "--cli" in argv:
            argv = [a for a in argv if a != "--cli"]
            import main as cli_module
            return cli_module.main(argv)
        if any(arg in argv for arg in ("-c", "--config", "-u", "--url", "--test", "--doctor", "--ip", "--help", "-h")):
            import main as cli_module
            return cli_module.main(argv)

    # Проверка на множественный запуск GUI
    if not _acquire_instance_lock():
        try:
            if request_show_running_instance():
                return 0
        except Exception:
            pass
        _show_already_running_notice(1200)
        return 0

    try:
        _bootstrap_files()
        app = VlessApp()
    except Exception:
        _fatal(
            f"Не удалось запустить программу.\n\nРабочая папка: {ROOT_DIR}\n\n"
            f"{traceback.format_exc()}"
        )
        _release_instance_lock()
        return 1

    try:
        app.mainloop()
    finally:
        _release_instance_lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())
