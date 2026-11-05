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
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import traceback
import urllib.parse
import weakref
from collections import deque
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, simpledialog, ttk
from typing import Any, Callable, Iterable, Optional

import autostart
import backup_manager
import geo_ip
import proxy_groups
import system_profiles
import profile_tails
import chrome_launch
import ordering
from tooltip import Tooltip
import service_names
from vless2socks import __version__ as APP_VERSION
import mod_host                       # mods: separate processes, known by manifest only (MODS_CONTRACT.md)
import mod_cards                      # overview cards pushed by mods (MODS_CONTRACT.md Stage 3)
import ip_history
import wsl_gui_update
import profile_delete
import workspaces
import tab_drag
import settings_manager
import subscriptions
import proxy_watcher
import updater
from macui import MAC, MacButton, MacCheckRow, MacDivider, MacSegmented, MacTabChip, refresh_icon, ui_font
import re
import responsive
from responsive import Adaptive, AdaptiveRow, variants
from overview_view import Button as OverviewButton, CardModel, HeaderModel, HintModel, OverviewView, TopologyModel
from i18n import get_current_language, load_language_preference, save_language_preference, t
from entry_clipboard import attach_clipboard_and_context_menu as _attach_clipboard
from openvpn_dialog import open_openvpn_dialog, profile_dir as openvpn_profile_dir, summary as openvpn_summary
from vless2socks.paths import APP_DIR, FROZEN, bundled, instance_config_path, migrate_instance_configs, unpack_bundled_bin
from vless2socks.power_watcher import PowerBroadcastWatcher
from vless2socks.wsl_watchdog import WSL_OPERATION_LOCK, WslWatchdog
from vless2socks.ipc_server import SingleInstanceIpcServer, request_show_running_instance
from vless2socks.tunnel_probe import probe_socks5_tunnel
try:
    from vendor_c_accounts import get_vendor_c_account_for_port, get_default_account_num
except ImportError:
    try:
        from claude_accounts import get_vendor_c_account_for_port, get_default_account_num
    except ImportError:
        def get_vendor_c_account_for_port(port, cfg=None):
            return {
                "port": port,
                "account_num": 1,
                "email": "",
                "name": "",
                "org_type": "",
                "logged_in": False,
            }

        def get_default_account_num(port, cfg=None):
            return 1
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
            return True
    except (OSError, socket.timeout):
        return False


def find_free_port(start: int = BASE_PORT, host: str = "127.0.0.1", exclude: set[int] | None = None) -> int:
    """Find first available port."""
    exclude = exclude or set()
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
        if table.get(pid, (0, ""))[1] == "xray.exe":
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
#: Proxies starting at the same time on "Start all" / autostart
START_CONCURRENCY = 6
START_SPACING_MS = 400
SP_PICK_PAGE = 6                    # nodes per page of the "Pick a SystemProxy" window (SPEC 8.4)
SP_PIN_TOP_KEY = "sp_pin_top"       # Options -> View: SystemProfiles pinned above the list / groups / WorkSpace views
CONSOLE_AUTOSTART_KEY = "profiles_console_autostart"   # Options -> View: open the Пульт профилей with vless2socks
HOST_IP_MASK = "***.***.***.***"   # host IP on the Overview until the eye is clicked
TOPOLOGY_PERIOD_S = 120.0     # Main-Proxy-Bridge line: host / tunnel IPs re-measured this often
BRIDGE_PROBE_INTERVAL_S = 10.0  # end-to-end probe period of an On-Bridge proxy (others: 20 s)
BRIDGE_FALLBACK_THRESHOLD = 2  # failed end-to-end probes (20 s apart) before a bridged node goes direct
SP_UPKEEP_PERIOD_S = 180.0      # SystemProfile nodes: fresh IP check + On-Bridge bridge measurement this often
SP_BRIDGE_PROBE_TIMEOUT_S = 6.0  # one bridge -> node's server measurement
SP_BRIDGE_ROTATE_COOLDOWN_S = 600.0  # a working but slower bridge is swapped at most this often (restart)
#: How often the Watcher checks TelegramProxy end to end (a DC must answer through it)
TELEGRAM_SELF_CHECK_S = 60.0
TELEGRAM_SELF_CHECK_FAST_S = 5.0    # check period until Telegram answers (start, after a failure): quick pick
TELEGRAM_PICK_TIMEOUT_S = 4.0       # MTProto probe timeout of the quick pick (all TelegramProxies at once)
TELEGRAM_PROBE_TIMEOUT_S = 6.0
TG_RESTART_FAILS = 6           # silent Telegram relays in a row through one TelegramProxy -> the Watcher restarts it
TG_RESTART_COOLDOWN_S = 90.0   # ... at most once per this period per proxy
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


def submit_background(fn, *args):
    """Run fn in the shared background pool; returns its Future."""
    global _BACKGROUND_POOL
    with _BACKGROUND_POOL_LOCK:
        if _BACKGROUND_POOL is None:
            from concurrent.futures import ThreadPoolExecutor
            _BACKGROUND_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="bg")
    return _BACKGROUND_POOL.submit(fn, *args)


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


@functools.lru_cache(maxsize=8)
def _log_via_ref(ref, msg: str) -> None:
    """UI-queue callback of _run_bg workers (GUI thread): log if the app is still alive."""
    app = ref()
    if app is not None:
        app._log(msg)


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


# ── Vendor C line ("Vendor C [N]: email") ─────────────────────
def vendor_c_display(port, cfg: dict, info: Optional[dict] = None) -> tuple[int, str, bool]:
    """(profile number, email, has account) for the "Vendor C [N]: email" line.

    The overview badges edited by the user win: N comes from the System_Proxy badge
    ("System_Proxy (4 профиль)" -> 4), the email from the account badge; without them,
    the detected profile and its logged-in email."""
    if info is None:
        info = get_vendor_c_account_for_port(port, cfg)
    num = info.get("account_num") or get_default_account_num(port, cfg)
    label = str(cfg.get("system_proxy_label", "")).strip()
    match = re.search(r"\((\d+)", label) or re.search(r"\d+", label)
    if match:
        num = int(match.group(match.lastindex or 0))
    email = str(cfg.get("account_label", "")).strip()
    if not email and info.get("logged_in") and info.get("email"):
        email = info["email"]
    return num, email or "Не авторизован", bool(email)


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
        # TUN for applications (vless2socks/app_tun.py)
        self.app_tun_entry: Optional[tk.Entry] = None
        self.app_tun_btn: Optional[tk.Button] = None
        self.app_tun_lbl: Optional[tk.Label] = None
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
        self._consecutive_unhealthy = 0

        # Flags: System_Proxy & Work_Proxy & TelegramProxy
        self.system_proxy_var: Optional[tk.BooleanVar] = None
        self.work_proxy_var: Optional[tk.BooleanVar] = None
        self.telegram_proxy_var: Optional[tk.BooleanVar] = None
        self.bridge_node_var: Optional[tk.BooleanVar] = None
        self.on_bridge_var: Optional[tk.BooleanVar] = None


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
            if val:
                self.claude_info_lbl.pack(side=tk.LEFT, padx=(0, 12))
                self.refresh_sp_lock()
            else:
                self.claude_info_lbl.pack_forget()
        self.app.save_all()
        self.app.update_overview_card(self)

    def _route_lock_reason(self) -> str:
        """'' when the node's route may change; otherwise why not (pinned to a SystemProfile, I4)."""
        reason = getattr(self.app, "_sp_lock_reason", None)
        return reason(self) if callable(reason) else ""

    def _confirm_pinned_url_change(self, new_url: str) -> bool:
        """SYSTEM_PROFILE_SPEC.md 7.9: a new vless link of a node pinned to a SystemProfile changes the
        profile's exit IP - ask first. True: go on with new_url; False: the old link is put back in the
        field and stays. Nodes that are not pinned, or an unchanged link, pass without a question."""
        old_url = str(self.cfg.get("url", "")).strip()
        new_url = (new_url or "").strip()
        if not old_url or new_url == old_url or not self._route_lock_reason():
            return True
        if threading.current_thread() is not threading.main_thread():
            return False                 # no dialogs off the GUI thread: keep the saved link
        profile = None
        try:
            profile = self.app._sp_profile_of(self)
        except Exception:
            pass
        pid = profile["id"] if profile else "?"
        logical = profile.get("logical", "?") if profile else "?"
        ok = messagebox.askyesno(
            t("sp_ip_change_title"),
            t("sp_ip_change_warn", name=self.get_display_name(), logical=logical, id=pid),
            icon=messagebox.WARNING, parent=self.app,
        )
        if ok:
            self._log(f"🧩 [SystemProfile] new vless link for Profile-{pid}: exit IP will change")
            return True
        if self.url_entry is not None:
            try:
                self.url_entry.delete(0, tk.END)
                self.url_entry.insert(0, old_url)
            except Exception:
                pass
        return False

    def refresh_sp_lock(self) -> None:
        """A node pinned to a SystemProfile keeps its route (SYSTEM_PROFILE_SPEC.md I4, 7.9): host, port and the
        System_Proxy flag are read-only in its tab (and typed values go back to the saved ones); the
        SystemProfile line follows the pin."""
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
        line = getattr(self.app, "_sp_node_line", None)
        if lbl is not None and callable(line):
            text, has_account = line(self)
            try:
                lbl.config(text=text, fg=C["peach"] if has_account else C["subtext"])
            except tk.TclError:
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
        self.ip_globe_label = tk.Label(ip_row, text="🌐", font=("Segoe UI", 10), bg=C["card"])
        self.ip_globe_label.pack(side=tk.LEFT)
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

        # the node's SystemProfile (SYSTEM_PROFILE_SPEC.md 8.3), set by refresh_sp_lock below
        self.claude_info_lbl = tk.Label(flags_frame, text="", font=("Segoe UI", 9, "bold"), fg=C["subtext"], bg=bg)
        if self.is_system_proxy():
            self.claude_info_lbl.pack(side=tk.LEFT, padx=(0, 12))
        self.refresh_sp_lock()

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
        self.on_bridge_var = tk.BooleanVar(value=self.is_on_bridge())
        tk.Checkbutton(
            flags_frame, text=f" ↪ {t('lbl_on_bridge')}", variable=self.on_bridge_var,
            font=("Segoe UI", 9, "bold"), fg=C["blue"], bg=bg,
            selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
            command=lambda: self.set_on_bridge(bool(self.on_bridge_var.get())),
        ).pack(side=tk.LEFT, padx=(0, 12))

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

        # 3.8. TUN for applications: these programs (TCP and UDP - e.g. Discord voice) go through this proxy
        tun_frame = tk.Frame(self.frame, bg=bg)
        tun_frame.pack(fill=tk.X, padx=px, pady=(2, 4))
        tk.Label(
            tun_frame, text=t("lbl_app_tun"), font=("Segoe UI", 9, "bold"),
            fg=C["subtext"], bg=bg
        ).pack(side=tk.LEFT, padx=(0, 8))
        self.app_tun_entry = tk.Entry(
            tun_frame, font=("Consolas", 9), bg=C["overlay"], fg=C["text"],
            insertbackground=C["text"], relief=tk.FLAT, borderwidth=4, width=26,
        )
        self.app_tun_entry.insert(0, str(self.cfg.get("appTun", "") or ""))
        self.app_tun_entry.pack(side=tk.LEFT)
        attach_clipboard_and_context_menu(self.app_tun_entry)
        self.app_tun_btn = tk.Button(
            tun_frame, text=t("btn_app_tun_on"), font=("Segoe UI", 9, "bold"),
            bg=MAC["dark_btn"], fg=C["blue"], activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"],
            relief=tk.FLAT, padx=10, pady=3, cursor="hand2", command=self.toggle_app_tun,
        )
        self.app_tun_btn.pack(side=tk.LEFT, padx=(6, 4))
        tk.Button(
            tun_frame, text="🔍", font=("Segoe UI", 9), bg=C["overlay"], fg=C["text"],
            activebackground=C["hover"], relief=tk.FLAT, padx=6, pady=2, cursor="hand2",
            command=self.show_app_tun_report,
        ).pack(side=tk.LEFT, padx=(0, 8))
        self.app_tun_lbl = tk.Label(tun_frame, text="", font=("Segoe UI", 8), fg=C["muted"], bg=bg,
                                    anchor="w", justify=tk.LEFT, wraplength=420)
        self.app_tun_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._refresh_app_tun_ui()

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

        return submit_background(worker)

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

    # ── TUN for applications ───────────────────────────────────
    def _app_tun_port(self) -> int:
        try:
            return int(self.get_listen()[1])
        except ValueError:
            return 0

    def _refresh_app_tun_ui(self, schedule: bool = True) -> None:
        """Button and status of the app TUN for this proxy; re-checks every 2 s while the tab exists."""
        btn, lbl = self.app_tun_btn, self.app_tun_lbl
        try:
            if not btn or not btn.winfo_exists():
                return
        except tk.TclError:
            return
        from vless2socks.app_tun import manager
        mgr = manager()
        st = mgr.status()
        port = self._app_tun_port()
        mine = [r for r in mgr.rules if r.port == port]
        apps = ", ".join(a for r in mine for a in r.apps)
        if mine and st.state == "running":
            btn.config(text=t("btn_app_tun_off"), state=tk.NORMAL)
            lbl.config(text=t("app_tun_running").format(apps=apps, iface=mgr.egress or "auto"), fg=C["green"])
        elif mine and st.state == "starting":
            btn.config(text=t("btn_app_tun_off"), state=tk.DISABLED)
            lbl.config(text=st.msg, fg=C["yellow"])
        else:
            btn.config(text=t("btn_app_tun_on"), state=tk.NORMAL)
            if mine and st.msg and st.msg != "остановлен":
                lbl.config(text=f"TUN: {st.msg}", fg=C["red"])
            else:
                lbl.config(text=t("app_tun_hint"), fg=C["muted"])
        if schedule:
            try:
                btn.after(2000, self._refresh_app_tun_ui)
            except tk.TclError:
                pass

    def _app_tun_entry_alive(self) -> bool:
        try:
            return bool(self.app_tun_entry) and bool(self.app_tun_entry.winfo_exists())
        except tk.TclError:
            return False

    def app_tun_apps(self) -> list[str]:
        """Programs for the app TUN: the tab field if the tab is built, else the saved cfg."""
        from vless2socks.app_tun import parse_apps
        text = self.app_tun_entry.get() if self._app_tun_entry_alive() else self.cfg.get("appTun", "")
        return parse_apps(text)

    def set_app_tun_apps(self, text: str) -> list[str]:
        """Save the program list (Overview context menu / tab field) and show it in the tab field."""
        from vless2socks.app_tun import parse_apps
        apps = parse_apps(text)
        self.cfg["appTun"] = ", ".join(apps)
        if self._app_tun_entry_alive():
            self.app_tun_entry.delete(0, tk.END)
            self.app_tun_entry.insert(0, self.cfg["appTun"])
        self.app.save_all()
        return apps

    def app_tun_state(self) -> str:
        """"running" / "starting" if the app TUN currently has a rule for this proxy, else "off"."""
        from vless2socks.app_tun import manager
        mgr = manager()
        st = mgr.status()
        if st.state in ("running", "starting") and any(r.port == self._app_tun_port() for r in mgr.rules):
            return st.state
        return "off"

    def app_tun_report_text(self) -> str:
        """What the app TUN sent into this proxy (from the mihomo log) - the answer to "does Discord go through it?"."""
        from vless2socks.app_tun import manager
        mgr = manager()
        port = self._app_tun_port()
        state = self.app_tun_state()
        apps = ", ".join(self.app_tun_apps()) or t("ctx_app_tun_no_apps")
        rep = mgr.traffic_report(port)
        lines = [t("app_tun_report_head").format(apps=apps, port=port,
                 state={"running": t("ctx_app_tun_on"), "starting": t("ctx_app_tun_starting")}.get(state, t("ctx_app_tun_off")))]
        if state == "off":
            lines.append(t("app_tun_report_off"))
        lines.append(t("app_tun_report_counts").format(tcp=rep.tcp, udp=rep.udp))
        if rep.other:
            lines.append(t("app_tun_report_other").format(n=rep.other))
        if state != "off" and not rep.total:
            lines.append(t("app_tun_report_none"))
        if rep.recent:
            lines.append("")
            lines.append(t("app_tun_report_recent"))
            lines.extend("  " + r for r in rep.recent)
        return "\n".join(lines)

    def show_app_tun_report(self) -> None:
        messagebox.showinfo(t("lbl_app_tun").rstrip(":"), self.app_tun_report_text())

    def toggle_app_tun(self) -> None:
        """Turn the app TUN on/off for this proxy (one UAC prompt; rules of other proxies are kept)."""
        from vless2socks.app_tun import AppRule, AppTunError, manager
        mgr = manager()
        port = self._app_tun_port()
        apps = self.set_app_tun_apps(", ".join(self.app_tun_apps()))

        st = mgr.status()
        active = st.state in ("running", "starting")
        others = [r for r in mgr.rules if r.port != port] if active else []
        mine_on = active and any(r.port == port for r in mgr.rules)
        if mine_on:
            rules = others
        else:
            if not apps:
                messagebox.showwarning(t("lbl_app_tun"), t("msg_app_tun_no_apps"))
                return
            if not self.running and not messagebox.askyesno(t("lbl_app_tun"), t("msg_app_tun_proxy_stopped")):
                return
            rules = others + [AppRule(apps, port, label=str(self.cfg.get("name", "")))]

        def worker():
            err = ""
            try:
                if rules:
                    mgr.start(rules)
                    res = mgr.wait_started()
                    if res.state != "running":
                        err = res.msg
                else:
                    mgr.stop()
            except AppTunError as exc:
                err = str(exc)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"

            def done():
                if err:
                    self._log(f"TUN для приложений: {err}")
                    messagebox.showerror(t("lbl_app_tun"), err)
                elif rules:
                    self._log("TUN для приложений включён: " + "; ".join(
                        f"{', '.join(r.apps)} -> {r.host}:{r.port}" for r in rules))
                else:
                    self._log("TUN для приложений выключен")
                for inst in getattr(self.app, "instances", []) or [self]:
                    if hasattr(inst, "_refresh_app_tun_ui"):
                        inst._refresh_app_tun_ui(schedule=False)
            self._dispatch_ui(done)

        if self.app_tun_btn:
            self.app_tun_btn.config(state=tk.DISABLED)
        if self.app_tun_lbl:
            self.app_tun_lbl.config(text=t("app_tun_uac"), fg=C["yellow"])
        threading.Thread(target=worker, daemon=True).start()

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
            clip = self.app.clipboard_get().strip()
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
                raw_text = dlg.clipboard_get().strip()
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
            with_bridge = self._bridge_route_active() and bool(getattr(self, "_bridge_port", None))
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
        e = ip_history.entry(port) if port else {}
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
            globe.config(fg=C["green"] if v["confirmed"] else C["muted"])
            lbl.config(text=t("ip_line", summary=self.ip_summary()) if v["ip"] else t("ip_never_confirmed"))
        except tk.TclError:
            pass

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
            else:
                self.start(blocking=True)
        else:
            self.toggle_async()

    def toggle_async(self):
        if self.is_transitioning:
            return
        if self.running or (self.process and self.process.poll() is None):
            self.stop_async()
        else:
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

        # Write instance config
        with open(self.config_path, "w", encoding="utf-8") as f:
            json.dump(self._runtime_cfg(), f, indent=2, ensure_ascii=False)

        self._log(f"Starting proxy on {host}:{port}...")
        self._set_state("starting")

        if not _xray_fetch_failed and xray_required_but_missing(self.config_path):
            self._fetch_xray_then_start()
            return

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

        self.running = True
        self.healthy = False
        self.is_transitioning = False
        now = time.time()
        self._start_time = now
        self._last_tunnel_probe = now + 15.0
        self._upstream_failures = 0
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

                cmd = proxy_command(self.config_path)
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    cwd=str(ROOT_DIR),
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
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
        self._consecutive_unhealthy = 0
        self._was_healthy = False
        self._log(f"Started (PID {proc.pid})")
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

    def _on_start_failed(self, err, callback=None):
        self.is_transitioning = False
        self._log(f"Launch error: {err}")
        self._set_state("error")
        self.app.update_overview_card(self)
        if callback:
            try:
                callback(False)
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
        self._recovery_restart_count = 0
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
        self._recovery_restart_count = 0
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

    def _reader(self, proc=None):
        proc = proc or self.process
        if not proc or not proc.stderr:
            return
        try:
            while True:
                raw = proc.stderr.readline()
                # Anything but a non-empty bytes line means the pipe is closed
                if not isinstance(raw, bytes) or not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip()
                if line:
                    self._log(line)
                    if "готов:" in line or "ready:" in line.lower():
                        self.healthy = True
                        self._reconnect_attempt = 0
                        self.app.after(0, self._notify_bridge_up)
                        if self.frame:
                            self.app.after(0,lambda: self._set_state("running"))
        except Exception:
            pass

    def _watcher(self, proc=None):
        proc = proc or self.process
        if not proc:
            return
        proc.wait()
        code = proc.returncode
        if self._manual_stop:
            return
        self._log(f"Process terminated (exit code {code})")
        self.running = False
        self.process = None
        self.healthy = False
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
        if not is_port_alive(h, p, timeout=timeout):
            return False

        # 2. If running, periodically verify actual outbound tunnel connectivity
        if self.running and not self.is_transitioning:
            now = time.time()
            start_time = getattr(self, "_start_time", 0.0)
            # Never run active tunnel probe during startup grace period
            if (now - start_time) < STARTUP_GRACE_PERIOD_S:
                return True

            # On-Bridge proxies are probed twice as often: a dead route is noticed in ~20 s
            probe_every = BRIDGE_PROBE_INTERVAL_S if self._bridge_route_active() else 20.0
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
                    else:
                        deep = self._deep_probe()
                        ok, reason = probe_socks5_tunnel(h, p, timeout=4.0 if deep else 2.5, deep=deep)
                    if not ok:
                        self._upstream_failures = getattr(self, "_upstream_failures", 0) + 1
                        self._upstream_reason = reason
                        if self._upstream_failures >= self._upstream_fail_limit():
                            return False
                    else:
                        self._upstream_failures = 0
                        self._upstream_reason = ""
                except Exception:
                    pass
            elif getattr(self, "_upstream_failures", 0) >= self._upstream_fail_limit():
                # Between probes keep the verdict of the last one (no green flicker)
                return False

        return True

    def apply_health_status(self, alive: bool) -> bool:
        """Apply health status on main thread. Returns True if status changed."""
        if self.is_transitioning:
            return False

        changed = False
        now = time.time()

        if self.running:
            if alive:
                # _upstream_failures belongs to the tunnel probe (check_health_sync): polls between
                # probes say "alive" and used to zero it, so three failed probes in a row never added up
                self._consecutive_unhealthy = 0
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
                        # Process is still warming up. Keep 'starting' state, never restart during warmup.
                        if self.healthy:
                            self.healthy = False
                            self._set_state("starting")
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
                        self.restart(blocking=False)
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
                if self._manual_stop:
                    # User stopped proxy, but an orphan process is still holding the port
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
        b = bool(val)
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
        """On-Bridge, not a bridge itself, and not yet fallen back to direct."""
        return self.is_on_bridge() and not self.is_bridge_node() and not getattr(self, "_bridge_direct", False)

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
        if not (self.running and via and self._bridge_route_active()):
            self._log("🌉 [Bridge IP] not checked: the proxy does not go through a bridge now")
            return False
        via = int(via)
        bridge_inst = self.app._bridge_instance(via) if hasattr(self.app, "_bridge_instance") else None
        bridge_name = bridge_inst.get_display_name() if bridge_inst is not None else ""

        def work():
            try:
                geo_ip.invalidate_cache("127.0.0.1", via)
            except Exception:
                pass
            data = geo_ip.fetch_geo_via_socks("127.0.0.1", via)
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

    def _deep_probe(self) -> bool:
        """End-to-end probe (8.5): SystemProfile nodes, On-Bridge nodes and the bridges themselves."""
        return self.is_system_proxy() or self.is_on_bridge() or self.is_bridge_node()

    def _runtime_cfg(self) -> dict:
        """What goes into instances/.instance_<id>.json for main.py: the saved cfg, plus "bridgeVia"
        (local port of the bridge picked now) for a flagged node. Never written to instances.json."""
        from vless2socks import bridge
        cfg = dict(self.cfg)
        cfg.pop("bridgeVia", None)
        self._bridge_port = None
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


def shows_bridge(inst: Optional["ProxyInstance"]) -> bool:
    """On-Bridge proxies (not bridges themselves) show the bridge part on their cards (15.4)."""
    return inst is not None and inst.is_on_bridge() and not inst.is_bridge_node()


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
            last = ip_history.entry(port)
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
        self.resizable(False, False)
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

        self.rows_frame = tk.Frame(self, bg=bg)
        self.rows_frame.pack(fill=tk.X, padx=16)

        self.pager = tk.Frame(self, bg=bg)
        nav = dict(font=("Segoe UI", 9, "bold"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                   relief=tk.FLAT, padx=10, pady=1, cursor="hand2")
        self.prev_btn = tk.Button(self.pager, text="◀", command=lambda: self._go(-1), **nav)
        self.prev_btn.pack(side=tk.LEFT)
        self.page_lbl = tk.Label(self.pager, text="", font=("Segoe UI", 9, "bold"), fg=C["text"], bg=bg)
        self.page_lbl.pack(side=tk.LEFT, padx=10)
        self.next_btn = tk.Button(self.pager, text="▶", command=lambda: self._go(1), **nav)
        self.next_btn.pack(side=tk.LEFT)

        self.footer = tk.Frame(self, bg=bg)
        self.footer.pack(fill=tk.X, padx=16, pady=(10, 14))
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
            if cat["id"] == proxy_groups.PROFILE_CATEGORY_ID:
                count = len(self.app.system_profiles_data["profiles"])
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
                self.pager.pack(padx=16, pady=(8, 0), before=self.footer)
        else:
            self.pager.pack_forget()
        self._sync_open_btn()
        self.geometry("")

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
            anchor="w", width=30, state=tk.DISABLED if is_open else tk.NORMAL,
            command=lambda g=gid: self._toggle(g),
        ).pack(side=tk.LEFT, padx=(8, 6), pady=4)
        tk.Label(
            row, text=t("group_proxy_count", count=count), font=("Segoe UI", 9),
            fg=C["subtext"], bg=C["card"], width=11, anchor="w",
        ).pack(side=tk.LEFT, padx=(0, 10))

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
        self._watcher_menu_open = False
        self.watcher_menu_win = None
        self._build_main_ui()
        self._update_telegram_dispatcher_pool()
        self._setup_tray()
        self._poll_loop()
        # Mods with an autostart setting open with the program (Пульт профилей: SPEC 20.5, its setting is
        # CONSOLE_AUTOSTART_KEY); IPC answers before the mod asks for its data
        for m in self._mods:
            if m.autostart_setting and settings_manager.get_setting(m.autostart_setting, True):
                self.after(1500, lambda mod_id=m.id: self.open_mod(mod_id))

        # Single-Instance IPC & Wake-from-sleep Auto-Recovery
        self._power_watcher = PowerBroadcastWatcher(on_resume=self._on_power_resume)
        self._power_watcher.start()
        self._ipc_server = SingleInstanceIpcServer(
            on_show=self._ipc_on_show,
            on_restart=self._ipc_on_restart,
            on_refresh=self._ipc_on_refresh,
            on_command=self._ipc_on_command,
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

        # Startup Options: Start minimized to tray
        if HAS_TRAY and settings_manager.get_setting("start_minimized_tray", True):
            self.after(100, self._hide_to_tray)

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
        self._load_system_profiles()
        self.after(self.SP_WATCH_MS, self._sp_watch_file)
        self._link_profile_sids()
        self._migrate_bridge_ports()
        if (getattr(self, "system_profiles_data", None) or {}).get("retired"):
            # numbers locked by tails of deleted profiles (SPEC 23): checked again a bit after the start
            self.after(4000, self._sp_tails_recheck_all)

    def _load_system_profiles(self):
        """SystemProfiles (system_profiles.json). A broken file is never reset: the GUI shows the error
        and keeps the profiles read-only until the file is fixed."""
        self.system_profiles_error = ""
        try:
            self.system_profiles_data = system_profiles.load()
        except Exception as err:
            self.system_profiles_data = system_profiles.empty()
            self.system_profiles_error = f"{system_profiles.STORE_FILE}: {err}"
            self._log(f"⚠️ [SystemProfile] {self.system_profiles_error} - profiles are read-only")
        self._sp_file_stamp = self._sp_stamp()

    # ── system_profiles.json written outside the GUI (agent, Пульт, scripts): picked up live (03.11.2026) ──
    SP_WATCH_MS = 2000

    def _sp_stamp(self):
        try:
            st = system_profiles.STORE_FILE.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _sp_reload_from_disk(self, force: bool = False) -> bool:
        """Re-read system_profiles.json; True when the profiles changed (views redrawn). The GUI's own saves
        leave the file equal to its data, so only outside changes count. A file caught mid-write or broken
        is left for the next try; the data in memory stays."""
        stamp = self._sp_stamp()
        if not force and stamp == getattr(self, "_sp_file_stamp", None):
            return False
        try:
            data = system_profiles.load()
        except Exception:
            return False
        self._sp_file_stamp = stamp
        was_error = bool(self.system_profiles_error)
        self.system_profiles_error = ""
        if data == self.system_profiles_data and not was_error:
            return False
        self.system_profiles_data = data
        self._log("🧩 [SystemProfile] system_profiles.json changed outside the GUI - reloaded")
        self._sp_refresh_views()
        return True

    def _sp_watch_file(self) -> None:
        try:
            self._sp_reload_from_disk()
        except Exception as err:
            self._log(f"⚠️ [SystemProfile] reload: {err}")
        try:
            self.after(self.SP_WATCH_MS, self._sp_watch_file)
        except Exception:
            pass

    def manual_refresh_ui(self) -> None:
        """⟳ in the header: re-read system_profiles.json and redraw the Overview, profile cards and locks."""
        changed = self._sp_reload_from_disk(force=True)
        if not changed:
            self._sp_refresh_views()
        self._log("⟳ [UI] refreshed" + (" - SystemProfiles re-read from disk" if changed else ""))

    def _link_profile_sids(self) -> None:
        """Pins made before service names get the sid of their node (SPEC 21); saved once."""
        if self.system_profiles_error:
            return
        try:
            if system_profiles.link_node_sids(self.system_profiles_data, [i.cfg for i in self.instances]):
                system_profiles.save(self.system_profiles_data)
                self._log("🧩 [SystemProfile] pins linked to the nodes' service names")
        except Exception as err:
            self._log(f"⚠️ [SystemProfile] service names: {err}")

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

        # Manual UI refresh (03.11.2026): compact grey button left of RestartServices - re-reads
        # system_profiles.json (pins made by an agent / the Пульт) and redraws; restarts nothing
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
        self._mods = [m for m in mod_host.discover(log=self._log) if mod_host.is_enabled(m)]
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

    def _font_family(self) -> str:
        try:
            return tkfont.nametofont("TkDefaultFont").actual("family")
        except Exception:
            return "Segoe UI"

    def open_mod(self, mod_id: str) -> None:
        """Bring a mod's window up, start its process when it is not running (off the Tk thread)."""
        m = self._mod(mod_id)
        if m is None:
            self._log(f"🎛 [Mods] {mod_id}: {t('mod_not_installed')}")
            return

        def work(say):
            try:
                say(f"{m.icon} [{m.id}] {mod_host.open_mod(m)}")
            except Exception as e:
                say(f"{m.icon} [{m.id}] {e}")
        self._run_bg(f"mod-{mod_id}", work)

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
        self._selected_sp: set[int] = set()          # SystemProfile ids (their cards get checkboxes too)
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
        # SystemProfiles checked: Claude Desktop of their WSL GUI to the latest version (wsl_gui_update.py)
        self.bulk_wsl_gui_btn = MacButton(self.selection_bar, text=t("btn_update_wsl_gui"), variant="violet",
                                          command=lambda: self.update_wsl_gui(self.selected_profiles()))
        self.bulk_wsl_gui_btn.pack(side=tk.RIGHT, padx=(0, 6))
        # 🗑 more than one SystemProfile checked: delete them with all their sets (window with the prompt, 7.10);
        # shown only then (_sync_selection_bar)
        self.bulk_sp_delete_btn = MacButton(self.selection_bar, text="🗑", variant="danger", padx=10,
                                            command=lambda: self.open_profile_delete(self.selected_profiles()))
        self.bulk_sp_delete_tip = Tooltip(self.bulk_sp_delete_btn, lambda: t("sp_bulk_delete_tip"))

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
            if not any(k in view.card_slots for k in self._sp_card_keys_for(inst)):
                return      # neither the proxy nor its SystemProfile is on screen: nothing to draw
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
        # a pinned node's state is also its SystemProfile card's dot (the mod's card when its cards are live)
        for inst in dirty:
            for model in self._sp_card_models_for(inst):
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

        if not hasattr(self, "overview_view_mode"):
            self.overview_view_mode = proxy_groups.get_view_mode()
        if not hasattr(self, "_selected"):
            self._selected = set()
        self._selected &= set(self.instances)  # forget removed proxies
        if not hasattr(self, "_selected_sp"):
            self._selected_sp = set()
        self._sp_visible_ids = []                # filled by _sp_rows when the SystemProfile section is shown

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
        sp_on_top = bool(settings_manager.get_setting(SP_PIN_TOP_KEY, True))

        rows: list = []
        if tab_gid == proxy_groups.PROFILE_CATEGORY_ID or not tab_gid:
            # Main-Proxy-Bridge chain on the main Overview (and the SystemProfile tab), above the cards
            rows.append(self._topology_row())
        if tab_gid == proxy_groups.PROFILE_CATEGORY_ID:
            rows.extend(self._sp_rows(first=True, standalone=True))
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
                rows.extend(self._sp_rows(first=True, standalone=False))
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
        else:
            if sp_on_top:
                rows.extend(self._sp_rows(first=True, standalone=False))
            if ws is not None:
                rows.append(HintModel(t("ws_view_title", name=ws["name"], n=len(pool)), italic=False))
                if not pool:
                    rows.append(HintModel(t("ws_empty_hint")))
            elif not self.instances:
                rows.append(HintModel(t("empty_overview"), italic=False, big=True))
            for inst in pool:
                badge = ", ".join(names[g] for g in member_ids[inst]) or None
                rows.append(self._card_model(inst, index[inst], badge))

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

        # A SystemProxy shows its SystemProfile (number and email live there, SYSTEM_PROFILE_SPEC.md 8.3)
        sp_line = None
        if inst.is_system_proxy():
            profile = self._sp_profile_of(inst)
            sp_line, has_account = self._sp_node_line(inst, profile)
            if profile is not None:
                email = system_profiles.shown_email(profile)
                badges.append((f" 🧩 {self._sp_title(profile)} ", C["yellow"]))
                badges.append((f" 👤 {email or t('sp_not_signed_in')} ", C["peach"] if has_account else C["muted"]))
            else:
                badges.append((f" 🧩 SystemProxy · {t('sp_not_pinned')} ", C["muted"]))

        if inst.is_work_proxy():
            badges.append((f" {t('badge_work_proxy')} ", C["teal"]))
        if inst.is_telegram_proxy():
            badges.append((f" {t('badge_telegram_proxy')} ", C["peach"]))
        # Bridge (15): a bridge for others / On-Bridge (goes through one)
        if inst.is_bridge_node():
            badges.append((" 🌉 Bridge ", C["blue"]))
        elif inst.is_on_bridge():
            via = getattr(inst, "_bridge_port", None)
            if inst.running and getattr(inst, "_bridge_direct", False):
                badges.append((f" ↪ On-Bridge · {t('topo_fallback_direct', n='').strip(': ')} ", C["yellow"]))
            elif inst.running and via:
                badges.append((f" ↪ On-Bridge → :{via} ", C["blue"]))
            else:
                badges.append((" ↪ On-Bridge ", C["blue"]))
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

        if sp_line:
            ports_text = f"SOCKS5: {h}:{port}  |  {sp_line}"
        else:
            ports_text = f"SOCKS5: {h}:{port}  |  HTTP: {h}:{http_port}"

        selecting = getattr(self, "_selection_mode", False)
        return CardModel(
            key=inst,
            dot=dot,
            order_text=f"#{format_order(inst.get_order())}",
            name=inst.get_display_name(),
            ports=ports_text,
            geo=geo_text_of(inst),
            geo_fg=C["yellow"] if inst.ip_view()["country"] != "Unknown" else C["muted"],
            globe=globe_color_of(inst),
            on_geo_click=(lambda i=inst: self.copy_proxy_ip(i)) if inst.ip_view()["ip"] else None,
            bridge=bridge_color_of(inst) if shows_bridge(inst) else None,
            bridge_text=inst.bridge_summary() if shows_bridge(inst) else "",
            on_bridge_click=(lambda i=inst: self.open_bridge_setup(i)) if shows_bridge(inst) else None,
            on_order=lambda i=inst: self.prompt_reorder_proxy(i),
            on_rename=lambda i=inst: self.prompt_rename_proxy(i),
            badges=badges,
            buttons=buttons,
            checked=(inst in self._selected) if selecting else None,
            on_check=(lambda value, i=inst: self._on_card_selected(i, value)) if selecting else None,
        )

    # ── SystemProfile (SYSTEM_PROFILE_SPEC.md 8) ─────────────
    # A SystemProfile card is keyed ("system_profile", id); it has no checkbox and no Start/Stop:
    # it runs nothing, its dot shows the pinned SystemProxy node.
    SP_CARD = "system_profile"

    def _sp_node(self, profile: dict) -> Optional[ProxyInstance]:
        """The proxy listening on the profile's pinned port (the port is the node's identity)."""
        return self._node_by_port(profile.get("pinned_port"))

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

    def _sp_installed(self, profile: dict) -> tuple[bool, bool]:
        return system_profiles.installed(profile)

    def _node_card_part(self, port, label: str = "SystemProxy", no_node_text: Optional[str] = None) -> dict:
        """The node part of a profile card, filled live from the node on ``port`` at every redraw - the same
        for the built-in SystemProfile cards and the cards a mod pushes (MODS_CONTRACT.md Stage 3): status dot,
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
            if node.is_on_bridge() and not node.is_bridge_node():
                via = getattr(node, "_bridge_port", None)
                node_text += (f" · ↪ :{via}" if via and node.running
                              else (f" · ↪ {t('topo_fallback_direct', n='').strip(': ')}"
                                    if getattr(node, "_bridge_direct", False) else " · ↪ On-Bridge"))
            if no_egress:
                node_text += f" · {t('sp_no_egress')}"
            geo = geo_text_of(node)
            geo_fg = C["yellow"] if node.ip_view()["country"] != "Unknown" else C["muted"]
        return dict(
            dot=dot,
            ports=f"{label}: {node_text}",
            geo=geo,
            geo_fg=geo_fg,
            globe=globe_color_of(node) if node is not None else None,
            on_geo_click=(lambda n=node: self.copy_proxy_ip(n)) if node is not None and node.ip_view()["ip"] else None,
            bridge=bridge_color_of(node) if shows_bridge(node) else None,
            bridge_text=node.bridge_summary() if shows_bridge(node) else "",
            on_bridge_click=(lambda n=node: self.open_bridge_setup(n)) if shows_bridge(node) else None,
        )

    def _sp_card_model(self, profile: dict) -> CardModel:
        pid, logical = profile["id"], profile["logical"]
        port = profile.get("pinned_port")

        badges, edits = [], {}
        # The logical number is shown once, as {L} on the left; clicking it edits it (no "№ L" badge)
        email = system_profiles.shown_email(profile)
        edits[len(badges)] = (email, lambda text, blur, p=pid: self._sp_set_email(p, text, blur))
        badges.append((f" 👤 {email or t('sp_not_signed_in')} ", C["peach"] if email else C["muted"]))
        manual_ip = profile.get("manual_ip", "")
        edits[len(badges)] = (manual_ip, lambda text, blur, p=pid: self._sp_set_manual_ip(p, text, blur))
        badges.append((f" 📍 {manual_ip or t('sp_manual_ip_none')} ", C["text"] if manual_ip else C["muted"]))
        cli, gui = self._sp_installed(profile)
        wslcli = system_profiles.installed_wslcli(profile)          # WSL CLI Claude N (SPEC 18)
        # installed component: a click on its badge starts its shortcut {L}_CLI / {L}_GUI / {L}_WSL_CLI (SPEC 8.6)
        clicks = {}
        for kind, label, ok in (("wslcli", "WSL-CLI", wslcli), ("cli", "CLI", cli), ("gui", "GUI", gui)):
            if ok:
                clicks[len(badges)] = lambda k=kind, p=pid: self._sp_open_component(p, k)
            badges.append((f" {label} ✓ " if ok else f" {label} – ", C["green"] if ok else C["muted"]))

        # SystemProxy: the "Change SystemProxy" window (prompt for an agent); jumping to the node is in the menu
        buttons = [OverviewButton(
            "…", lambda p=pid: self.show_service_names(None, p), bg=MAC["control"], fg=MAC["label"], name="sp_sid",
        ), OverviewButton(
            # Chrome of the port the profile is pinned to NOW (read at click, SPEC 19)
            t("btn_chrome"), lambda p=pid: self.open_chrome_for_profile(p),
            bg=MAC["control"], fg=MAC["label"], name="sp_chrome", short="◎", enabled=port is not None,
        ), OverviewButton(
            t("sp_btn_node"), lambda p=pid: self._open_repin_modal(p),
            bg=MAC["control"], fg=MAC["label"], name="sp_node",
        )]
        return CardModel(
            key=(self.SP_CARD, pid),
            order_text=f"{{{logical}}}",
            on_order=lambda p=pid: self._sp_prompt_logical(p),
            name=service_names.shown_name(profile.get("name") or "", service_names.profile_sid(profile)),
            **self._node_card_part(port),
            on_rename=lambda p=pid: self._sp_prompt_rename(p),
            badges=badges,
            badge_edits=edits,
            badge_clicks=clicks,
            buttons=buttons,
            # "☑ Выделить": profiles are checked too (bulk "⬆ Обновить GUI_WSL")
            checked=(pid in self._selected_sp) if getattr(self, "_selection_mode", False) else None,
            on_check=((lambda value, p=pid: self._on_sp_selected(p, value))
                      if getattr(self, "_selection_mode", False) else None),
        )

    def _sp_open_component(self, pid: int, kind: str) -> None:
        """CLI / GUI / WSL-CLI badge: start the component's own shortcut {L}_CLI / {L}_GUI / {L}_WSL_CLI - the
        same chain as from the Desktop (its bat checks the IP with the toast and blocks a launch off the pin)."""
        try:
            profile = system_profiles.get(system_profiles.load(), pid)
        except (system_profiles.SystemProfileError, OSError, ValueError) as e:
            self._sp_error(e)
            return
        lnk = system_profiles.find_shortcut(kind, profile["logical"])
        name = system_profiles.shortcut_name(kind, profile["logical"])
        if lnk is None:
            self._log(f"🧩 [SystemProfile] Profile-{pid}: {name} not found in the shortcut folders")
            messagebox.showwarning("vless2socks", t("sp_shortcut_missing", name=name))
            return
        try:
            os.startfile(str(lnk))
            self._log(f"🧩 [SystemProfile] Profile-{pid}: {name} started")
        except OSError as e:
            self._log(f"🧩 [SystemProfile] Profile-{pid}: {name}: {e}")
            messagebox.showerror("vless2socks", f"{name}: {e}")

    # ── Service names (service_names.py, SYSTEM_PROFILE_SPEC.md 21) ──
    def service_name_lines(self, inst=None, pid=None) -> list:
        """(label, value) lines of the "…" menu: the service name first, then what is linked by it."""
        if pid is not None:
            try:
                p = system_profiles.get(self.system_profiles_data, pid)
            except system_profiles.SystemProfileError:
                return []
            lines = [(t("sid_service"), service_names.profile_sid(p)),
                     (t("sid_user_name"), p.get("name") or "-")]
            node = self._sp_node(p)
            if node is not None:
                lines.append((t("sid_pinned_node"), f"{node.cfg.get('sid', '?')} ({node.get_display_name()} :{p['pinned_port']})"))
            elif p.get("pinned_sid"):
                lines.append((t("sid_pinned_node"), f"{p['pinned_sid']} (:{p.get('pinned_port')})"))
            return lines
        lines = [(t("sid_service"), inst.cfg.get("sid", "")), (t("sid_user_name"), inst.get_display_name())]
        try:
            lines.append((t("sid_port"), f":{inst.get_listen()[1]}"))
        except Exception:
            pass
        profile = self._sp_profile_of(inst) if inst.is_system_proxy() else None
        if profile is not None:
            lines.append((t("sid_profile"), service_names.profile_sid(profile)))
        return lines

    def show_service_names(self, inst=None, pid=None) -> None:
        """Menu at the pointer: service name (permanent), the user's name, links; a click copies the value."""
        menu = tk.Menu(self, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                       activeforeground=C["text"])
        for label, value in self.service_name_lines(inst, pid):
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

    def open_chrome_for_profile(self, pid: int) -> None:
        """The port comes from system_profiles.json at the click (vless2socks is the source of truth)."""
        try:
            port = chrome_launch.port_of_profile(pid)
        except (chrome_launch.ChromeLaunchError, system_profiles.SystemProfileError) as e:
            self._log(f"🌐 [Chrome] Profile-{pid}: {e}")
            chrome_launch.toast_failure(f"Chrome Profile-{pid}", str(e))
            return
        self._open_chrome(port, pid, f"Profile-{pid}")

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
        users = [i for i in self.instances if i.is_on_bridge() and i is not inst]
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
        """Right click -> "Bridge setup" (proxy card, or a profile card whose pinned node is On-Bridge)."""
        if inst not in self.instances or not shows_bridge(inst):
            return None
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
                   if i is not bridge_inst and i.is_on_bridge() and not i.is_bridge_node()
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
        """Selection / profile card: On-Bridge for several proxies (bridges themselves are skipped)."""
        for inst in instances:
            if on and inst.is_bridge_node():
                continue
            inst.set_on_bridge(on)
        self.refresh_overview()

    def _set_bridge_many(self, instances: list, on: bool) -> None:
        for inst in instances:
            inst.set_bridge_node(on)
        self.refresh_overview()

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
        flagged = [i for i in self.instances if i.is_on_bridge() and not i.is_bridge_node()]
        via = [i for i in flagged if i.running and getattr(i, "_bridge_port", None) and not i._bridge_direct]
        direct = [i for i in flagged if i.running and getattr(i, "_bridge_direct", False)]
        value = f"{len(up)}/{len(self._bridge_ports())}"
        if flagged:
            value += f" · {t('topo_bridge_via', n=len(via))}"
        if direct:
            value += f" · {t('topo_fallback_direct', n=len(direct))}"
        if not self._bridge_ports():
            color = C["muted"]
        elif not up:
            color = C["red"] if flagged else C["muted"]
        else:
            color = C["yellow"] if direct or len(up) < len(self._bridge_ports()) else C["green"]
        stages.append(("🌉 Bridge", value, color))

        running = [i for i in self.instances if i.running]
        healthy = [i for i in running if i.healthy]
        stages.append(("vless2socks", f"{len(healthy)}/{len(running)}",
                       C["green"] if running and len(healthy) == len(running) else C["yellow"]))

        profiles = system_profiles.ordered(self.system_profiles_data) if not self.system_profiles_error else []
        ok = 0
        for p in profiles:
            node = self._sp_node(p)
            if (node is not None and node.running and node.healthy
                    and getattr(node, "_upstream_failures", 0) < SELF_RECOVERY_FAIL_THRESHOLD):
                ok += 1
        vc_color = C["muted"] if not profiles else (C["green"] if ok == len(profiles) else
                                                    (C["red"] if ok == 0 else C["yellow"]))
        stages.append(("Vendor C", f"{ok}/{len(profiles)}", vc_color))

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
        """Restart proxies START_CONCURRENCY at a time, System_Proxy nodes (Vendor C sets) first,
        so a mode switch does not restart 200+ xray at once."""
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

    def _sp_rows(self, first: bool, standalone: bool) -> list:
        """The SystemProfile section: header with "+ SystemProfile", then the cards by logical number.
        While the profiles mod's pushed cards are live (MODS_CONTRACT.md Stage 3) they are drawn instead;
        the built-in rows below are the fallback."""
        live = self._mod_cards_live(self.PROFILES_MOD)
        self._mod_cards_shown = live is not None
        if live is not None:
            try:
                return self._mod_sp_rows(self.PROFILES_MOD, live, first, standalone)
            except Exception as err:          # a bad push must never break the Overview: built-in rows
                self._log(f"⚠️ [mods] {self.PROFILES_MOD}: cards not drawn ({err}) - built-in rows")
                self._mod_cards_shown = False
        self._mod_card_index = {}
        cat = proxy_groups.system_category(proxy_groups.PROFILE_CATEGORY_ID)
        profiles = system_profiles.display_ordered(self.system_profiles_data, self._sort_default())
        rows: list = [HeaderModel(
            key=proxy_groups.PROFILE_CATEGORY_ID, icon=cat["icon"], name=cat["name"],
            count_text=f"({len(profiles)})", first=first,
            select_button=OverviewButton(t("sp_btn_create"), self._sp_create, bg=MAC["control"],
                                         fg="#64a8ff", bold=True, name="sp_create"),
        )]
        if self.system_profiles_error:
            rows.append(HintModel(t("sp_store_error", error=self.system_profiles_error)))
        elif not profiles and standalone:
            rows.append(HintModel(t("sp_empty_hint")))
        self._sp_visible_ids = [int(p["id"]) for p in profiles]
        self._selected_sp &= {int(p["id"]) for p in (self.system_profiles_data or {}).get("profiles", [])}
        rows.extend(self._sp_card_model(p) for p in profiles)
        return rows

    # ── cards pushed by mods (MODS_CONTRACT.md Stage 3 - MOD_CARDS) ─────────────
    PROFILES_MOD = "profiles"
    MOD_REFRESH_DEBOUNCE_MS = 300
    MOD_CARDS_WATCH_MS = 5000

    def _mod_cards_store(self) -> "mod_cards.CardsStore":
        store = self.__dict__.get("_mod_cards")
        if store is None:
            store = self.__dict__.setdefault("_mod_cards", mod_cards.CardsStore())
        return store

    def _mod_cards_live(self, mod_id: str) -> Optional[dict]:
        """The mod's last MOD_CARDS push while it is fresh, else None (then the built-in rows are drawn)."""
        try:
            return self._mod_cards_store().live(mod_id)
        except Exception:
            return None

    def _ipc_mod_cards(self, args: list) -> str:
        """``MOD_CARDS <mod_id> <json>`` from the IPC thread: validated and stored here (not on the GUI thread);
        a changed push redraws the Overview on the GUI thread."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if len(args) != 2:
            return reply(False, error="bad arguments")
        mod_id, raw = args
        try:
            data = mod_cards.parse(raw, mod_id)
        except mod_cards.CardsError as err:
            return reply(False, error=str(err))
        changed = self._mod_cards_store().put(mod_id, data)
        if changed:
            self.refresh_overview()                   # thread-safe: queued to the GUI thread
        if not getattr(self, "_mod_cards_watch_pending", False):
            self._mod_cards_watch_pending = True
            self.after(self.MOD_CARDS_WATCH_MS, self._mod_cards_watch)
        return reply(True)

    def _mod_cards_watch(self) -> None:
        """GUI thread, every few seconds while a mod's cards are live: when they go stale (no push for
        LIVE_SECONDS) the Overview is redrawn once with the built-in rows, then the watch stops."""
        live = self._mod_cards_live(self.PROFILES_MOD) is not None
        if live != bool(getattr(self, "_mod_cards_shown", False)):
            self.refresh_overview()
        if live:
            try:
                self.after(self.MOD_CARDS_WATCH_MS, self._mod_cards_watch)
                return
            except Exception:
                pass
        self._mod_cards_watch_pending = False

    def _mod_card_key(self, mod_id: str, key: str):
        """Overview key of a mod card: the profiles mod's cards keep the built-in keys (SP_CARD, id), so
        selection, per-card updates, the context menu and drag order work as before."""
        if mod_id == self.PROFILES_MOD and str(key).isdigit():
            return (self.SP_CARD, int(key))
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
        """A mod card -> CardModel: the profile part from the mod, the node part live from ``node_port``
        (the same _node_card_part as the built-in cards)."""
        ck = card["key"]
        palette = self._mod_palette()
        badges, edits, clicks = [], {}, {}
        for i, b in enumerate(card["badges"]):
            badges.append((b["text"], mod_cards.color(b["color"], palette)))
            if b["edit"]:
                edits[i] = (b["edit"]["value"], lambda text, blur, a=b["edit"]["action"]:
                            self._mod_card_action(mod_id, ck, a, text, from_blur=blur))
            if b["action"]:
                clicks[i] = lambda a=b["action"]: self._mod_card_action(mod_id, ck, a)
        checked = on_check = None
        select = card["select"]
        if (mod_id == self.PROFILES_MOD and select is not None and select.isdigit()
                and getattr(self, "_selection_mode", False)):
            checked = int(select) in self._selected_sp
            on_check = lambda value, p=int(select): self._on_sp_selected(p, value)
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

    def _mod_sp_rows(self, mod_id: str, data: dict, first: bool, standalone: bool = False) -> list:
        """The profiles section from the mod's live push: its header (button, hint) and cards in its order."""
        sec = data["section"]
        head = sec["button"]
        rows: list = [HeaderModel(
            key=sec["key"], icon=sec["icon"], name=sec["name"], count_text=sec["count_text"], first=first,
            select_button=self._mod_button(mod_id, None, head) if head else None,
        )]
        # as the built-in rows: the empty-list hint only on the profiles' own tab, a store error always
        if sec["hint"] and (standalone or sec["cards"] or getattr(self, "system_profiles_error", "")):
            rows.append(HintModel(sec["hint"]))
        index: dict = {}
        cards = []
        for card in sec["cards"]:
            model = self._mod_card_model(mod_id, card)
            index[model.key] = (mod_id, card)
            cards.append(model)
        self._mod_card_index = index
        self._sp_visible_ids = [int(c["select"]) for c in sec["cards"] if (c["select"] or "").isdigit()]
        self._selected_sp &= {int(p["id"]) for p in (self.system_profiles_data or {}).get("profiles", [])}
        rows.extend(cards)
        return rows

    def _sp_card_keys_for(self, inst: ProxyInstance) -> list:
        """Overview keys of the profile cards that draw this node (the mod's cards while they are shown)."""
        live = self._mod_cards_live(self.PROFILES_MOD) if getattr(self, "_mod_cards_shown", False) else None
        if live is not None:
            port = self._inst_port(inst)
            return [self._mod_card_key(self.PROFILES_MOD, c["key"]) for c in live["section"]["cards"]
                    if port is not None and c["node_port"] == port]
        profile = self._sp_profile_of(inst) if hasattr(self, "system_profiles_data") else None
        return [] if profile is None else [(self.SP_CARD, profile["id"])]

    def _sp_card_models_for(self, inst: ProxyInstance) -> list:
        """Fresh models of the profile cards that draw this node (its state is their dot / node line)."""
        live = self._mod_cards_live(self.PROFILES_MOD) if getattr(self, "_mod_cards_shown", False) else None
        if live is not None:
            port = self._inst_port(inst)
            return [self._mod_card_model(self.PROFILES_MOD, c) for c in live["section"]["cards"]
                    if port is not None and c["node_port"] == port]
        profile = self._sp_profile_of(inst) if hasattr(self, "system_profiles_data") else None
        return [] if profile is None else [self._sp_card_model(profile)]

    @staticmethod
    def _inst_port(inst) -> Optional[int]:
        try:
            return int(inst.get_listen()[1])
        except (ValueError, AttributeError, TypeError, IndexError):
            return None

    def _mod_control(self, mod_id: str, cmd: str) -> Optional[str]:
        """One line to the mod's control port (any thread; blocks up to ~1 s); None when not reachable."""
        m = next((m for m in getattr(self, "_mods", None) or [] if m.id == mod_id), None)
        if m is None:
            m = mod_host.find(mod_id)
        if m is None:
            return None
        return mod_host.send_control(m, cmd)

    def _mod_control_async(self, mod_id: str, cmd: str) -> None:
        verb = cmd.split(" ", 1)[0]

        def run():
            try:
                if self._mod_control(mod_id, cmd) is None:
                    self._log(f"⚠️ [mods] {mod_id}: {verb} not delivered (mod not answering)")
            except Exception as err:
                self._log(f"⚠️ [mods] {mod_id}: {verb}: {err}")
        threading.Thread(target=run, name=f"ModControl-{mod_id}", daemon=True).start()

    def _mod_notify_refresh(self) -> None:
        """The host changed SystemProfiles: tell the profiles mod (REFRESH) so it re-reads and pushes its cards.
        Only while its cards are live (a mod that does not push has nothing to redraw); calls within
        MOD_REFRESH_DEBOUNCE_MS are sent once; failures are ignored."""
        if self._mod_cards_live(self.PROFILES_MOD) is None:
            return
        if getattr(self, "_mod_refresh_pending", False):
            return
        self._mod_refresh_pending = True

        def fire():
            self._mod_refresh_pending = False
            self._mod_control_async(self.PROFILES_MOD, "REFRESH")
        try:
            self.after(self.MOD_REFRESH_DEBOUNCE_MS, fire)
        except Exception:
            self._mod_refresh_pending = False

    def _mod_card_action(self, mod_id: str, card_key, action: Optional[dict], extra_text: Optional[str] = None,
                         event=None, from_blur: bool = False):
        """A click / inline edit / right click on a mod card. kind "host": a whitelisted host method
        (mod_cards.HOST_COMMANDS); kind "mod": ``ACTION <json>`` to the mod's control port in the background.
        ``extra_text``: the text of an inline badge edit (appended to args). Returns the HeaderModel on_rename
        result for edits (True: the edit is over). Errors are logged, never raised into Tk."""
        try:
            kind, name, args = mod_cards.check_action(action)
            if extra_text is not None:
                args = args + [extra_text]
            if kind == "mod":
                line = json.dumps({"card": card_key, "id": name, "args": args}, ensure_ascii=False)
                self._mod_control_async(mod_id, f"ACTION {line}")
                return True
            return self._mod_host_action(name, args, event, from_blur)
        except Exception as err:
            self._log(f"⚠️ [mods] {mod_id}: card {card_key} action refused: {err}")
            return True

    def _mod_host_action(self, cmd: str, args: list, event=None, from_blur: bool = False):
        """kind "host" of a mod card: the whitelisted command -> the host method the built-in cards use."""
        if cmd == "sp.create":
            return self._sp_create()
        if cmd in ("node.copy_ip", "node.bridge_setup"):
            node = self._node_by_port(int(args[0]))
            if node is None:
                raise ValueError(f"no node on port {args[0]}")
            return self.copy_proxy_ip(node) if cmd == "node.copy_ip" else self.open_bridge_setup(node)
        pid = int(args[0])
        if cmd == "sp.logical":
            return self._sp_prompt_logical(pid)
        if cmd == "sp.rename":
            return self._sp_prompt_rename(pid)
        if cmd in ("sp.set_email", "sp.set_manual_ip"):
            if len(args) != 2 or not isinstance(args[1], str):
                raise ValueError(f"{cmd}: needs [pid, text]")
            setter = self._sp_set_email if cmd == "sp.set_email" else self._sp_set_manual_ip
            return setter(pid, args[1], from_blur)
        if cmd == "sp.open_component":
            if args[1] not in ("cli", "gui", "wslcli"):
                raise ValueError(f"unknown component {args[1]!r}")
            return self._sp_open_component(pid, args[1])
        if cmd == "sp.service_names":
            return self.show_service_names(None, pid)
        if cmd == "sp.chrome":
            return self.open_chrome_for_profile(pid)
        if cmd == "sp.repin":
            return self._open_repin_modal(pid)
        if cmd == "sp.context_menu":
            if isinstance(event, tuple):
                x, y = event
            elif event is not None:
                x, y = event.x_root, event.y_root
            else:
                x, y = self.winfo_pointerxy()
            return self._open_sp_context_menu(pid, x, y)
        raise ValueError(f"unknown host command {cmd!r}")

    def _sp_profile_of(self, inst: ProxyInstance) -> Optional[dict]:
        try:
            return system_profiles.profile_for_port(self.system_profiles_data, int(inst.get_listen()[1]))
        except (ValueError, AttributeError):
            return None

    def _sp_title(self, profile: dict) -> str:
        name = service_names.shown_name(profile.get("name") or "", service_names.profile_sid(profile))
        return f"SystemProfile {{{profile['logical']}}} · {name}"

    def _sp_node_line(self, inst: ProxyInstance, profile: Optional[dict] = None) -> tuple[str, bool]:
        """The node's SystemProfile line (card and proxy tab): 'SystemProfile {L} · Profile-N: email', or not pinned."""
        if profile is None:
            profile = self._sp_profile_of(inst)
        if profile is None:
            return f"SystemProxy · {t('sp_not_pinned')}", False
        email = system_profiles.shown_email(profile)
        return f"{self._sp_title(profile)}: {email or t('sp_not_signed_in')}", bool(email)

    def _sp_error(self, err: Exception) -> None:
        code = getattr(err, "code", "")
        text = t(f"sp_err_{code}") if code else str(err)
        if text == f"sp_err_{code}":           # no translation for this code
            text = str(err)
        detail = getattr(err, "detail", "")
        messagebox.showerror(t("sp_title"), f"{text}\n\n{detail}" if detail and detail not in text else text, parent=self)

    def _sp_change(self, change) -> Any:
        """Apply change(data) to a copy, save it, then take it: a failed save never leaves the GUI
        with data that is not on disk. Returns change's result, or None when refused / failed."""
        if self.system_profiles_error:
            messagebox.showerror(t("sp_title"), t("sp_err_readonly", error=self.system_profiles_error), parent=self)
            return None
        data = json.loads(json.dumps(self.system_profiles_data))
        try:
            result = change(data)
            system_profiles.save(data)
        except (system_profiles.SystemProfileError, OSError) as err:
            self._sp_error(err)
            return None
        self.system_profiles_data = data
        self.refresh_overview()
        self._mod_notify_refresh()
        return result if result is not None else True

    def _sp_create(self) -> None:
        """New SystemProfile with the smallest free number (SPEC 23): a number locked by tails of a deleted
        profile is skipped; before a number is given out a quick disk check makes sure nothing of an older
        Profile-N is there - if something is, N is locked (stuck, see the tails log) and the next one is taken."""
        found: list = []

        def change(d):
            while True:
                pid = system_profiles.free_id(d)
                tails = profile_tails.quick_scan(pid)
                if not tails:
                    return system_profiles.create(d, pid=pid)
                system_profiles.lock_id(d, pid, "stuck", [{**tl, "note": tl.get("note") or "найдено до выдачи номера"}
                                                          for tl in tails])
                found.append((pid, tails))

        profile = self._sp_change(change)
        for pid, tails in found:
            profile_tails.log_result(pid, {"state": "stuck", "tails": tails, "checked_at": int(time.time())},
                                     "найдено на диске при создании профиля - номер пропущен")
            self._log(f"🧹 [SystemProfile] number {pid} skipped: {len(tails)} tail(s) of an older Profile-{pid} on disk "
                      f"(Options -> Advanced)")
        if profile:
            self._log(f"🧩 [SystemProfile] created Profile-{profile['id']} (№ {profile['logical']})")
        self._refresh_tails_panel()

    # ── tails of deleted SystemProfiles (profile_tails.py, SPEC 23) ──
    def _sp_tails_check(self, pid: int, clean: bool = True, reason: str = "") -> None:
        """Off the Tk thread: backup + remove the tails of deleted Profile-N (clean) and scan again; the result
        releases the number (nothing left) or keeps it locked with the tails written to the tails log."""
        running = getattr(self, "_tails_running", None)
        if running is None:
            running = self._tails_running = set()
        if pid in running:
            return
        running.add(pid)
        ref = weakref.ref(self)

        def work():
            try:
                res = profile_tails.run(pid, clean=clean)
            except Exception as e:                       # a failed check never releases the number
                res = {"state": "stuck", "tails": [{"kind": "error", "path": "profile_tails.run", "side": "windows",
                                                     "note": f"{type(e).__name__}: {e}"}],
                       "failed": [], "backup": "", "checked_at": int(time.time())}
            try:
                profile_tails.log_result(pid, res, reason)
            except OSError:
                pass
            app = ref()
            if app is not None:
                app.after(0, lambda: app._sp_tails_done(pid, res))

        threading.Thread(target=work, name=f"sp-tails-{pid}", daemon=True).start()

    def _sp_tails_done(self, pid: int, res: dict) -> None:
        getattr(self, "_tails_running", set()).discard(pid)
        if self._sp_change(lambda d: system_profiles.tails_result(d, pid, res) or True) is None:
            return
        if res["state"] == "clean":
            self._log(f"🧹 [SystemProfile] Profile-{pid}: no tails left" + (f" (backup {res['backup']})" if res.get("backup") else "")
                      + f" - number {pid} is free again")
        else:
            self._log(f"🧹 [SystemProfile] Profile-{pid}: {len(res['tails'])} tail(s) left ({res['state']}) - number {pid} "
                      f"stays locked; details and a cleanup prompt: Options -> Advanced")
        self._refresh_tails_panel()

    def _sp_tails_recheck_all(self) -> None:
        for r in list((getattr(self, "system_profiles_data", None) or {}).get("retired") or []):
            self._sp_tails_check(int(r["id"]), clean=True, reason="повторная проверка")

    def _sp_prompt_rename(self, pid: int) -> None:
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return
        res = simpledialog.askstring(t("sp_title"), t("sp_rename_prompt", id=pid),
                                     initialvalue=profile.get("name", ""), parent=self)
        if res is not None:
            self._sp_change(lambda d: system_profiles.set_name(d, pid, res))

    def _sp_prompt_logical(self, pid: int) -> None:
        """Click on {L}: ask for a new logical number (the card shows it only there, no badge)."""
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return
        while True:
            res = simpledialog.askstring(t("sp_title"), t("sp_logical_prompt", id=pid),
                                         initialvalue=str(profile.get("logical", "")), parent=self)
            if res is None or self._sp_set_logical(pid, res, False):
                return

    def _sp_set_logical(self, pid: int, text: str, from_blur: bool) -> bool:
        """Inline edit of № (logical number): a number held by another profile is swapped; shortcuts
        {L}_CLI / {L}_GUI / {L}_WSL_CLI follow (renamed before saving, renamed back if the save fails)."""
        try:
            logical = int(text.strip())
            if logical < 1:
                raise ValueError
        except ValueError:
            if from_blur:
                return True                  # clicking away with a bad number just cancels
            self.bell()
            return False
        if self.system_profiles_error:
            messagebox.showerror(t("sp_title"), t("sp_err_readonly", error=self.system_profiles_error), parent=self)
            return True
        data = json.loads(json.dumps(self.system_profiles_data))
        try:
            changes = system_profiles.set_logical(data, pid, logical)
            if not changes:
                return True
            system_profiles.rename_shortcuts(changes)
        except system_profiles.SystemProfileError as err:
            self._sp_error(err)
            return True
        try:
            system_profiles.save(data)
        except OSError as err:
            try:
                system_profiles.rename_shortcuts({p: (new, old) for p, (old, new) in changes.items()})
            except system_profiles.SystemProfileError:
                pass
            self._sp_error(err)
            return True
        self.system_profiles_data = data
        self._log("🧩 [SystemProfile] № " + ", ".join(f"Profile-{p}: {o} -> {n}" for p, (o, n) in changes.items()))
        self.refresh_overview()
        self._mod_notify_refresh()
        return True

    def _sp_set_email(self, pid: int, text: str, from_blur: bool) -> bool:
        """Inline edit of the email: typed text becomes the manual label; empty (or the detected
        email itself) goes back to the detected one."""
        text = text.strip()
        try:
            detected = system_profiles.get(self.system_profiles_data, pid).get("email", "")
        except system_profiles.SystemProfileError:
            return True
        self._sp_change(lambda d: system_profiles.set_email_manual(d, pid, "" if text == detected else text))
        return True

    def _sp_set_manual_ip(self, pid: int, text: str, from_blur: bool) -> bool:
        try:
            system_profiles.set_manual_ip(json.loads(json.dumps(self.system_profiles_data)), pid, text)
        except system_profiles.SystemProfileError as err:
            if from_blur:
                return True
            self._sp_error(err)
            return False
        self._sp_change(lambda d: system_profiles.set_manual_ip(d, pid, text))
        return True

    def _sp_delete(self, pid: int) -> None:
        """Only a profile with no pinned node (SYSTEM_PROFILE_SPEC.md 7.8) and with its set's processes stopped.
        Its tails (CLI profile, work folders, launchers, shortcuts, WSL home...) are then backed up and removed
        in the background; the number stays locked until a check finds nothing left (23)."""
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return
        if profile.get("pinned_port") is not None:
            self._sp_error(system_profiles.SystemProfileError("pinned", str(profile["pinned_port"])))
            return
        if not messagebox.askyesno(t("sp_title"), t("sp_delete_confirm", id=pid, backup=profile_tails.BACKUP_ROOT),
                                   parent=self):
            return
        self._log(f"🧩 [SystemProfile] Profile-{pid}: checking that its CLI / GUI are stopped...")

        def check():
            running = system_profiles.running_set_processes(pid)
            self.after(0, lambda: finish(running))

        def finish(running):
            if running:
                messagebox.showerror(t("sp_title"), t("sp_err_running_delete", id=pid) + "\n\n" + "\n".join(running[:12]),
                                     parent=self)
                return
            if self._sp_change(lambda d: system_profiles.delete(d, pid)):
                self._log(f"🧩 [SystemProfile] deleted Profile-{pid}; removing its tails in the background (number {pid} locked)")
                self._refresh_tails_panel()
                self._sp_tails_check(pid, clean=True, reason="удаление профиля")

        threading.Thread(target=check, name=f"sp-delete-check-{pid}", daemon=True).start()

    def _open_sp_context_menu(self, pid: int, x_root: int, y_root: int) -> None:
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return
        menu = tk.Menu(
            self, tearoff=0, bg=C["surface"], fg=C["text"],
            activebackground=C["hover"], activeforeground=C["blue"], font=("Segoe UI", 9),
        )
        menu.add_command(label=f"🧩 {{{profile['logical']}}} · {profile.get('name') or f'Profile-{pid}'}", state=tk.DISABLED)
        menu.add_separator()
        node = self._sp_node(profile)
        if node in self.instances:
            menu.add_command(label=t("sp_ctx_open_node", name=node.get_display_name(), port=profile["pinned_port"]),
                             command=lambda n=self.instances.index(node): self._jump_to_instance(n))
        menu.add_command(label=t("sp_ctx_change_node"), command=lambda: self._open_repin_modal(pid))
        if profile.get("pinned_port") is not None:
            menu.add_command(label=t("sp_ctx_unpin"), command=lambda: self._sp_unpin_flow(pid))
        if node in self.instances:
            # On-Bridge of the pinned node: reach its server through a bridge (15); exit IP unchanged
            via_var = tk.BooleanVar(value=node.is_on_bridge())
            menu._vars = [via_var]
            menu.add_separator()
            menu.add_checkbutton(label=f"↪ {t('sp_ctx_on_bridge', port=profile['pinned_port'])}", variable=via_var,
                                 state=tk.DISABLED if node.is_bridge_node() else tk.NORMAL,
                                 command=lambda n=node, v=via_var: self._set_on_bridge_many([n], bool(v.get())))
            menu.add_command(label=f"🌐 {t('sp_ctx_check_ip', port=profile['pinned_port'])}",
                             command=lambda n=node: self._check_ip_many([n]))
            if shows_bridge(node):
                menu.add_command(label=f"🌐🌉 {t('ctx_check_ip_bridge')}",
                                 command=lambda n=node: self._check_ip_many([n], with_bridge=True))
                menu.add_command(label=f"🌉 {t('ctx_bridge_setup')}", command=lambda n=node: self.open_bridge_setup(n))
        menu.add_separator()
        menu.add_command(label=t("sp_ctx_update_wsl_gui"), command=lambda: self.update_wsl_gui([pid]),
                         state=tk.NORMAL if wsl_gui_update.has_gui(profile) else tk.DISABLED)
        menu.add_separator()
        menu.add_command(label=t("sp_ctx_rename"), command=lambda: self._sp_prompt_rename(pid))
        # the whole profile with its CLI / GUI / WSL-CLI sets: a window with the prompt for an agent (7.10)
        menu.add_command(label=t("sp_ctx_delete_full"), foreground=C["red"], activeforeground=C["red"],
                         command=lambda: self.open_profile_delete([pid]))
        self._sp_context_menu = menu
        try:
            menu.tk_popup(x_root, y_root)
        finally:
            menu.grab_release()

    def _add_sp_node_menu(self, menu: tk.Menu, inst: ProxyInstance) -> None:
        """SystemProfile items of a SystemProxy card menu (SYSTEM_PROFILE_SPEC.md 7.3, 7.6, 8.3)."""
        menu.add_separator()
        profile = self._sp_profile_of(inst)
        if profile is not None:
            pid = profile["id"]
            menu.add_command(label=t("sp_ctx_open_profile", title=self._sp_title(profile)),
                             command=lambda: self.set_overview_view_mode(
                                 proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)))
            menu.add_command(label=t("sp_ctx_unpin"), command=lambda: self._sp_unpin_flow(pid))
            return
        sub = tk.Menu(menu, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                      activeforeground=C["blue"], font=("Segoe UI", 9))
        for p in system_profiles.ordered(self.system_profiles_data):
            title = f"{{{p['logical']}}} · {p.get('name') or 'Profile-' + str(p['id'])}"
            if p.get("pinned_port") is not None:
                # pinning is permanent: a pinned profile changes its node only by the agent (SystemProxy button)
                sub.add_command(label=t("sp_attach_taken", title=title, port=p["pinned_port"]), state=tk.DISABLED)
            else:
                sub.add_command(label=title, command=lambda pid=p["id"]: self._sp_pin(pid, inst))
        if sub.index(tk.END) is not None:
            sub.add_separator()

        def create_and_pin():
            created = self._sp_change(lambda d: system_profiles.create(d))
            if created:
                self._sp_pin(created["id"], inst)

        sub.add_command(label=t("sp_ctx_attach_new"), command=create_and_pin)
        menu._sp_submenu = sub
        menu.add_cascade(label=t("sp_ctx_attach"), menu=sub)

    def _sp_pin(self, pid: int, inst: ProxyInstance) -> bool:
        """First pinning of a SystemProxy node (SYSTEM_PROFILE_SPEC.md 7.3); permanent at this stage."""
        try:
            port = int(inst.get_listen()[1])
        except ValueError:
            return False
        nodes = [i.get_config() for i in self.instances]
        if not self._sp_change(lambda d: system_profiles.pin(d, pid, port, nodes)):
            return False
        self._log(f"🧩 [SystemProfile] Profile-{pid} pinned to {inst.get_display_name()} :{port}")
        self.update_overview_card(inst)
        inst.refresh_sp_lock()
        return True

    def _sp_unpin_flow(self, pid: int) -> None:
        """Unpin only with the set's processes stopped (7.6); the check (WSL call) runs off the GUI thread."""
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return
        port = profile.get("pinned_port")
        if port is None:
            return
        self._log(f"🧩 [SystemProfile] Profile-{pid}: checking that its CLI / GUI are stopped...")

        def check():
            running = system_profiles.running_set_processes(pid)
            self.after(0, lambda: finish(running))

        def finish(running):
            if running:
                messagebox.showerror(t("sp_title"), t("sp_err_running", id=pid) + "\n\n" + "\n".join(running[:12]), parent=self)
                return
            if not messagebox.askyesno(t("sp_title"), t("sp_unpin_confirm", id=pid, port=port), parent=self):
                return
            if self._sp_change(lambda d: system_profiles.unpin(d, pid)):
                self._log(f"🧩 [SystemProfile] Profile-{pid} unpinned from :{port}; its CLI / GUI launches are blocked until a new SystemProxy is pinned")
                for inst in self.instances:
                    if inst.get_listen()[1] == str(port):
                        inst.refresh_sp_lock()
                        self.update_overview_card(inst)

        threading.Thread(target=check, name=f"sp-unpin-check-{pid}", daemon=True).start()

    def _sp_lock_reason(self, inst: ProxyInstance) -> str:
        """Why the node's route may not change ('' = free): it is pinned to a SystemProfile (I4)."""
        profile = self._sp_profile_of(inst) if hasattr(self, "system_profiles_data") else None
        return t("sp_err_node_locked", title=self._sp_title(profile)) if profile is not None else ""

    def _sp_repin_candidates(self) -> list[ProxyInstance]:
        """Nodes a SystemProfile may move to: System_Proxy flag, not pinned to any SystemProfile."""
        return [i for i in self.instances if i.is_system_proxy() and self._sp_profile_of(i) is None]

    def _sp_node_desc(self, inst: ProxyInstance) -> str:
        ip, country = inst.geo_info.get("ip", ""), inst.geo_info.get("country", "")
        extra = " · ".join(x for x in (ip, country if country != "Unknown" else "") if x)
        sid = inst.cfg.get("sid") or ""
        return (f"{sid} · " if sid else "") + f"{inst.get_display_name()} :{inst.get_listen()[1]}" + (f" · {extra}" if extra else "")

    def _open_repin_modal(self, pid: int, show: bool = True) -> Optional[tk.Toplevel]:
        """"Change SystemProxy" window (SYSTEM_PROFILE_SPEC.md 8.4): it changes nothing itself (I6) - it builds
        the personal prompt for an agent working by SYSTEM_PROFILE_REPIN_SPEC.md; only the new SystemProxy is typed."""
        try:
            profile = system_profiles.get(self.system_profiles_data, pid)
        except system_profiles.SystemProfileError:
            return None
        node = self._sp_node(profile)
        current = ""
        if profile.get("pinned_port") is not None:
            ip = node.geo_info.get("ip", "") if node is not None else ""
            sid = (node.cfg.get("sid") if node is not None else "") or profile.get("pinned_sid") or ""
            name = node.get_display_name() if node is not None else t("sp_node_missing")
            # the service name first: the agent links by it, the user's name is only a label (SPEC 21.2)
            current = (f"{sid} " if sid else "") + f"\"{name}\" (порт {profile['pinned_port']}" + (f", IP {ip})" if ip else ")")
        try:
            template = system_profiles.REPIN_TEMPLATE.read_text(encoding="utf-8")
        except OSError as err:
            self._sp_error(err)
            return None
        opened = time.strftime("%d.%m.%Y %H:%M")

        win = tk.Toplevel(self)
        if not show:
            win.withdraw()               # built for checks only: never mapped
        win.title(t("sp_repin_title", title=f"{{{profile['logical']}}} · {profile.get('name') or f'Profile-{pid}'}"))
        win.configure(bg=C["bg"])
        win.transient(self)
        pad = dict(padx=14, pady=(10, 0))

        tk.Label(win, text=t("sp_repin_title", title=self._sp_title(profile)), font=("Segoe UI", 12, "bold"),
                 fg=C["text"], bg=C["bg"], anchor="w").pack(fill=tk.X, **pad)
        now_text = "\n".join((
            f"{t('sp_repin_current')}: {current or t('sp_not_pinned')}",
            f"{t('sp_repin_email')}: {system_profiles.shown_email(profile) or t('sp_not_signed_in')}",
            f"{t('sp_repin_manual_ip')}: {profile.get('manual_ip') or t('sp_manual_ip_none')}",
        ))
        tk.Label(win, text=now_text, font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"], justify=tk.LEFT,
                 anchor="w").pack(fill=tk.X, **pad)

        # New SystemProxy: picked in a list of the free SystemProxy nodes (not typed), so the prompt always
        # carries the node's service name and parameters (SPEC 8.4, 21.5)
        pick_row = tk.Frame(win, bg=C["bg"])
        pick_row.pack(fill=tk.X, **pad)
        tk.Label(pick_row, text=t("sp_repin_new"), font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["bg"],
                 anchor="w").pack(side=tk.LEFT)
        chosen: dict = {"inst": None}
        choice_lbl = tk.Label(pick_row, text=t("sp_repin_none_picked"), font=("Segoe UI", 9), fg=C["subtext"],
                              bg=C["bg"], anchor="w")
        pick_btn = tk.Button(pick_row, text=t("sp_repin_pick"), bg=MAC["accent"], fg="#ffffff", relief=tk.FLAT,
                             padx=12, pady=3, font=("Segoe UI", 9, "bold"), activebackground=MAC["accent"],
                             cursor="hand2", command=lambda: self._open_sp_picker(win, set_target, show=show))
        pick_btn.pack(side=tk.LEFT, padx=(10, 10))
        choice_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        win.sp_pick_button = pick_btn
        win.sp_choice_label = choice_lbl

        text = scrolledtext.ScrolledText(win, height=12, width=104, wrap=tk.WORD, font=("Consolas", 9),
                                         bg=C["surface"], fg=C["text"], relief=tk.FLAT, borderwidth=0)
        text.pack(fill=tk.BOTH, expand=True, padx=14, pady=(10, 0))
        text.tag_configure("todo", background=C["yellow"], foreground="#1d1d1f")
        win.sp_text = text

        # Every prompt field has its own copy button right under it, named after what it copies (03.11.2026);
        # an active one is blue, an inactive one grey with a hint why (a blue disabled button was unreadable)
        def copy_button(parent, command) -> tk.Button:
            return tk.Button(parent, command=command, relief=tk.FLAT, padx=12, pady=4, fg="#ffffff",
                             font=("Segoe UI", 9, "bold"), activebackground=MAC["accent"],
                             activeforeground="#ffffff", disabledforeground=C["subtext"], cursor="hand2")

        def set_copy_state(btn: tk.Button, hint: tk.Label, enabled: bool, hint_text: str = "") -> None:
            btn.config(state=tk.NORMAL if enabled else tk.DISABLED,
                       bg=MAC["accent"] if enabled else MAC["control"], cursor="hand2" if enabled else "arrow")
            hint.config(text="" if enabled else hint_text)

        repin_row = tk.Frame(win, bg=C["bg"])
        repin_row.pack(fill=tk.X, padx=14, pady=(6, 0))

        # Second, compact prompt "Install the set" (SPEC 8.4): CLI / GUI / WSL CLI on the pinned node's port, also
        # done by an agent (howToCreate.md 5-7); only for a pinned profile (I2)
        pinned = profile.get("pinned_port") is not None
        tk.Label(win, text=t("sp_install_head", port=profile["pinned_port"]) if pinned else t("sp_install_head_none"),
                 font=("Segoe UI", 9, "bold"), fg=C["text"], bg=C["bg"], anchor="w").pack(fill=tk.X, padx=14,
                                                                                         pady=(14, 0))
        install_text = scrolledtext.ScrolledText(win, height=6, width=104, wrap=tk.WORD, font=("Consolas", 9),
                                                 bg=C["surface"], fg=C["text"], relief=tk.FLAT, borderwidth=0)
        install_text.pack(fill=tk.BOTH, expand=True, padx=14, pady=(6, 0))
        win.sp_install_text = install_text
        win.sp_install_prompt = ""
        if pinned:
            try:
                win.sp_install_prompt = system_profiles.render_install_prompt(
                    system_profiles.install_values(profile, current, now=opened))
            except (OSError, system_profiles.SystemProfileError) as err:
                self._log(f"⚠️ [SystemProfile] Profile-{pid}: install prompt not built ({err})")
        install_text.insert("1.0", win.sp_install_prompt or t("sp_install_unpinned"))
        install_text.config(state=tk.DISABLED)
        install_row = tk.Frame(win, bg=C["bg"])
        install_row.pack(fill=tk.X, padx=14, pady=(6, 0))

        tk.Label(win, text=t("sp_repin_warning", id=pid), font=("Segoe UI", 9), fg=C["peach"], bg=C["bg"],
                 justify=tk.LEFT, anchor="w", wraplength=760).pack(fill=tk.X, **pad)
        bar = tk.Frame(win, bg=C["bg"])
        bar.pack(fill=tk.X, padx=14, pady=12)

        def target() -> str:
            inst = chosen["inst"]
            return self._sp_target_text(inst) if inst is not None else ""

        def set_target(inst) -> None:
            chosen["inst"] = inst
            choice_lbl.config(text=self._sp_target_text(inst) if inst is not None else t("sp_repin_none_picked"),
                              fg=C["text"] if inst is not None else C["subtext"])
            copy_btn.config(text=t("sp_repin_copy"))
            render()

        def render(*_):
            values = system_profiles.repin_values(profile, current, target(), now=opened)
            prompt = system_profiles.render_repin_prompt(values, template)
            text.config(state=tk.NORMAL)
            text.delete("1.0", tk.END)
            text.insert("1.0", prompt)
            start = "1.0"
            while True:
                pos = text.search(system_profiles.TARGET_PLACEHOLDER, start, stopindex=tk.END)
                if not pos:
                    break
                end = f"{pos}+{len(system_profiles.TARGET_PLACEHOLDER)}c"
                text.tag_add("todo", pos, end)
                start = end
            text.config(state=tk.DISABLED)
            set_copy_state(copy_btn, copy_hint, bool(target()), t("sp_repin_copy_hint"))
            win.sp_prompt = prompt

        def copy():
            render()
            self.clipboard_clear()
            self.clipboard_append(win.sp_prompt)
            copy_btn.config(text=t("sp_repin_copied"))
            self._log(f"🧩 [SystemProfile] Profile-{pid}: repin prompt copied (new SystemProxy: {target()})")

        copy_btn = copy_button(repin_row, copy)
        copy_btn.config(text=t("sp_repin_copy"))
        copy_btn.pack(side=tk.LEFT)
        copy_hint = tk.Label(repin_row, font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"], anchor="w")
        copy_hint.pack(side=tk.LEFT, padx=(10, 0))

        def copy_install():
            self.clipboard_clear()
            self.clipboard_append(win.sp_install_prompt)
            install_btn.config(text=t("sp_install_copied"))
            self._log(f"🧩 [SystemProfile] Profile-{pid}: install-set prompt copied (port {profile['pinned_port']})")

        install_btn = copy_button(install_row, copy_install)
        install_btn.config(text=t("sp_install_copy"))
        install_btn.pack(side=tk.LEFT)
        install_hint = tk.Label(install_row, font=("Segoe UI", 9), fg=C["subtext"], bg=C["bg"], anchor="w")
        install_hint.pack(side=tk.LEFT, padx=(10, 0))
        set_copy_state(install_btn, install_hint, bool(win.sp_install_prompt), t("sp_install_copy_hint"))

        tk.Button(bar, text=t("sp_repin_close"), command=win.destroy, bg=MAC["control"], fg=MAC["label"],
                  relief=tk.FLAT, padx=12, pady=4, font=("Segoe UI", 9)).pack(side=tk.RIGHT)
        win.sp_install_button = install_btn
        win.sp_install_hint = install_hint
        win.sp_copy_button = copy_btn
        win.sp_copy_hint = copy_hint
        win.sp_render = render
        win.sp_set_target = set_target
        render()
        if show:
            win.update_idletasks()
            x = self.winfo_rootx() + max(0, (self.winfo_width() - win.winfo_reqwidth()) // 2)
            y = self.winfo_rooty() + max(0, (self.winfo_height() - win.winfo_reqheight()) // 3)
            win.geometry(f"+{x}+{y}")
            win.grab_set()
            pick_btn.focus_set()
        return win

    def _sp_target_text(self, inst: ProxyInstance) -> str:
        """The new node in the repin prompt: service name first (the link key, SPEC 21.5), the user's name in
        quotes as a label, then port, IP and country: 'Proxy-n "<name>" (порт P, IP X, Country)'."""
        sid = inst.cfg.get("sid") or ""
        ip, country = inst.geo_info.get("ip", ""), inst.geo_info.get("country", "")
        parts = [f"IP {ip}" if ip else "", country if country not in ("", "Unknown") else ""]
        extra = "".join(f", {x}" for x in parts if x)
        return (f"{sid} " if sid else "") + f"\"{inst.get_display_name()}\" (порт {inst.get_listen()[1]}{extra})"

    def _open_sp_picker(self, parent: tk.Misc, on_pick, show: bool = True) -> tk.Toplevel:
        """"Pick a SystemProxy" window of the repin window, in the style of the subscription wizard (SPEC 8.4):
        the free SystemProxy nodes (flag System_Proxy, not pinned to any SystemProfile) as radio toggles -
        "Proxy-n · name" and a line ":port · state · IP · country". Running nodes first; a stopped one is shown
        but cannot be picked (REPIN_SPEC: node B runs). Pages of SP_PICK_PAGE; the page switch and "Page x / y"
        appear only when there is more than one page. "Pick" (or double click) calls on_pick(inst) and closes."""
        bg = C["bg"]
        dlg = tk.Toplevel(parent)
        if not show:
            dlg.withdraw()
        dlg.title(t("sp_pick_title"))
        dlg.configure(bg=bg)
        dlg.resizable(False, False)
        dlg.transient(parent)
        cands = sorted(self._sp_repin_candidates(), key=lambda i: (not i.running, i.get_order()))
        pages = max(1, (len(cands) + SP_PICK_PAGE - 1) // SP_PICK_PAGE)
        state = {"page": 0}
        by_key: dict = {f"n{k}": inst for k, inst in enumerate(cands)}
        var = tk.StringVar(dlg, value="")

        head = tk.Frame(dlg, bg=bg)
        head.pack(fill=tk.X, padx=18, pady=(14, 4))
        tk.Label(head, text=f"🧭 {t('sp_pick_title')}", font=("Segoe UI", 12, "bold"), fg=C["text"], bg=bg
                 ).pack(side=tk.LEFT)
        page_lbl = tk.Label(head, text="", font=("Segoe UI", 9), fg=C["subtext"], bg=bg)
        page_lbl.pack(side=tk.RIGHT)
        tk.Label(dlg, text=t("sp_pick_hint") if cands else t("sp_pick_empty"), font=("Segoe UI", 8),
                 fg=C["subtext"], bg=bg, wraplength=480, justify=tk.LEFT, anchor="w"
                 ).pack(fill=tk.X, padx=18, pady=(0, 6))
        body = tk.Frame(dlg, bg=bg)
        body.pack(fill=tk.BOTH, padx=18, pady=(4, 6))

        footer = tk.Frame(dlg, bg=bg)
        footer.pack(fill=tk.X, padx=18, pady=(8, 14))
        btn = dict(font=("Segoe UI", 9, "bold"), relief=tk.FLAT, padx=12, pady=3, cursor="hand2")
        ok = tk.Button(footer, text=f"{t('sp_pick_ok')} ►", state=tk.DISABLED, bg=MAC["dark_btn"], fg=C["blue"],
                       activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"], highlightthickness=1,
                       highlightbackground=C["blue"], highlightcolor=C["blue"], **btn)
        ok.pack(side=tk.RIGHT)
        tk.Button(footer, text=t("btn_cancel"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                  command=dlg.destroy, **btn).pack(side=tk.LEFT)
        nav = tk.Frame(footer, bg=bg)
        prev_btn = tk.Button(nav, text="◄", bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                             command=lambda: go(-1), **btn)
        next_btn = tk.Button(nav, text="►", bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                             command=lambda: go(1), **btn)
        prev_btn.pack(side=tk.LEFT, padx=(0, 4))
        next_btn.pack(side=tk.LEFT)
        if pages > 1:                       # page switch only when there is more than one page
            nav.pack(side=tk.RIGHT, padx=(0, 12))

        def selected():
            return by_key.get(var.get())

        def on_select(*_):
            inst = selected()
            ok.config(state=tk.NORMAL if (inst is not None and inst.running) else tk.DISABLED)

        def choose(*_):
            inst = selected()
            if inst is None or not inst.running:
                return
            dlg.destroy()
            on_pick(inst)

        def draw():
            for w in body.winfo_children():
                w.destroy()
            page = state["page"]
            page_lbl.config(text=t("sp_pick_page", page=page + 1, pages=pages) if pages > 1 else "")
            prev_btn.config(state=tk.NORMAL if page > 0 else tk.DISABLED)
            next_btn.config(state=tk.NORMAL if page < pages - 1 else tk.DISABLED)
            start = page * SP_PICK_PAGE
            for k, inst in list(by_key.items())[start:start + SP_PICK_PAGE]:
                sid = inst.cfg.get("sid") or ""
                ip, country = inst.geo_info.get("ip", ""), inst.geo_info.get("country", "")
                desc = " · ".join(x for x in (
                    f":{inst.get_listen()[1]}", t("sp_pick_running") if inst.running else t("sp_pick_stopped"),
                    ip, "" if country in ("", "Unknown") else country) if x)
                rb = tk.Radiobutton(
                    body, text=f" {sid} · {inst.get_display_name()}" if sid else f" {inst.get_display_name()}",
                    variable=var, value=k, command=on_select, font=("Segoe UI", 10, "bold"),
                    fg=C["text"], bg=bg, selectcolor=C["card"], activebackground=bg, activeforeground=C["blue"],
                    disabledforeground=C["subtext"], state=tk.NORMAL if inst.running else tk.DISABLED)
                rb.pack(anchor="w")
                lbl = tk.Label(body, text=desc, font=("Segoe UI", 8), fg=C["subtext"], bg=bg,
                               wraplength=460, justify=tk.LEFT)
                lbl.pack(anchor="w", padx=(26, 0), pady=(0, 4))
                if inst.running:
                    for w in (rb, lbl):
                        w.bind("<Double-Button-1>", lambda e, key=k: (var.set(key), on_select(), choose()))
            dlg.geometry("")

        def go(step):
            state["page"] = min(max(0, state["page"] + step), pages - 1)
            draw()

        ok.config(command=choose)
        dlg.protocol("WM_DELETE_WINDOW", dlg.destroy)
        dlg.bind("<Escape>", lambda e: dlg.destroy())
        dlg.bind("<Return>", choose)
        draw()
        dlg.sp_var, dlg.sp_ok, dlg.sp_rows, dlg.sp_choose, dlg.sp_on_select = var, ok, by_key, choose, on_select
        dlg.sp_go, dlg.sp_nav, dlg.sp_page_label, dlg.sp_body = go, nav, page_lbl, body
        parent.sp_picker = dlg
        if show:
            _center_over(dlg, parent)
            dlg.grab_set()
            dlg.focus_force()
        return dlg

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
        keys: that section's card keys in the new order. Profiles -> "dnd_pos" in system_profiles.json,
        proxies -> cfg "dnd_pos" (instances.json) for every proxy so the whole view stays as shown.
        A drop while "sort by default" is on turns it off: the order shown is the user's from now on."""
        if not keys:
            return
        if self._sort_default():
            settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, False)
            self._style_sort_default_btn()
        view = getattr(self, "overview_view", None)
        shown = [r.key for r in (view.rows if view is not None else []) if isinstance(r, CardModel)]
        if isinstance(keys[0], tuple) and keys[0][:1] == (self.SP_CARD,):
            profiles = [k for k in shown if isinstance(k, tuple) and k[:1] == (self.SP_CARD,)]
            positions = ordering.reorder(profiles, list(keys))
            # profiles not on screen (none today) keep their places after the shown ones
            rest = [p["id"] for p in system_profiles.display_ordered(self.system_profiles_data, False)
                    if (self.SP_CARD, p["id"]) not in positions]
            pos = {k[1]: v for k, v in positions.items()}
            pos.update({pid: float(len(pos) + i) for i, pid in enumerate(rest)})
            if self._sp_change(lambda d: system_profiles.set_positions(d, pos)):
                self._log("🧩 [SystemProfile] " + t("dnd_saved_log"))
            return
        proxies = [k for k in shown if not isinstance(k, tuple)]
        # proxies of other WorkSpaces / views keep their order after the shown ones
        proxies += [i for i in self._overview_ordered(self.instances) if i not in proxies]
        for inst, pos in ordering.reorder(proxies, list(keys)).items():
            inst.cfg["dnd_pos"] = pos
        self.save_all()
        self._log("📦 " + t("dnd_saved_log"))
        self.refresh_overview()

    def toggle_sort_default(self) -> None:
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, not self._sort_default())
        self._style_sort_default_btn()
        self.refresh_overview()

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
        """May this proxy be started / revived automatically?"""
        return bool(self.watcher_enabled) and proxy_watcher.is_watched(inst, self.watcher_targets)

    def watcher_initial_start(self):
        """Program start: start only the watched proxies (nothing when the Watcher is off)."""
        if not self.watcher_enabled:
            self._log("👁 [Watcher] Off: no proxies are started automatically.")
        else:
            to_start = proxy_watcher.startup_set(self.instances, self.watcher_targets)
            # the ones Claude sessions, Telegram and On-Bridge proxies depend on start first (02.11.2026)
            first = lambda i: (not i.is_system_proxy(), not i.is_telegram_proxy(), not i.is_bridge_node())
            to_start = sorted(to_start, key=first)
            started = self.start_proxies_throttled(to_start)
            self._log(f"👁 [Watcher] Startup: starting {started} watched proxy(ies) "
                      f"({', '.join(self.watcher_targets)}).")
            if started:
                self.refresh_overview()
                self.update_tray_icon()
                self._update_header_stats()
        self._update_telegram_dispatcher_pool()
        self.watcher_refresh()

    def _watcher_tick(self):
        """After every health sweep: bring watched proxies that are down back up (with
        pauses), keep the TelegramProxy dispatcher running when it is watched."""
        due = [i for i in self.watcher_reviver.due(self.instances, self.watcher_targets, self.watcher_enabled)
               if getattr(i, "_reconnect_timer_id", None) is None]      # its own reconnect is pending
        if due:
            for inst in due:
                self._log(f"👁 [Watcher] Bringing up {inst.get_display_name()} "
                          f"(attempt {self.watcher_reviver.attempts(inst)}).")
            self.start_proxies_throttled(due)
        if self.watcher_enabled and any(i.is_telegram_proxy() and self.watcher_allows(i) for i in self.instances):
            try:
                from vless2socks import telegram_proxy
                if not telegram_proxy.get_tg_dispatcher().is_running():
                    submit_background(self._sync_telegram_dispatcher)
                elif time.monotonic() - getattr(self, "_tg_self_check_at", 0.0) >= (
                        TELEGRAM_SELF_CHECK_S if getattr(self, "_tg_self_check_ok", False) else TELEGRAM_SELF_CHECK_FAST_S):
                    # until Telegram answers (after a start or a failure) every 15 s, then every 60 s
                    self._tg_self_check_at = time.monotonic()
                    submit_background(self._telegram_self_check)
            except Exception:
                pass
        self.watcher_refresh()

    def set_watcher_enabled(self, enabled: bool):
        self.watcher_enabled = bool(enabled)
        proxy_watcher.set_enabled(self.watcher_enabled)
        self._log(f"👁 [Watcher] {'On' if enabled else 'Off'}.")
        self._style_watcher_button()
        if enabled:
            self.after(0, self._watcher_tick)

    def toggle_watcher_target(self, key: str):
        known = [g["id"] for g in proxy_groups.load_groups()]
        self.watcher_targets = proxy_watcher.set_targets(
            proxy_watcher.toggle(self.watcher_targets, key, known), known)
        for k, row in getattr(self, "_watcher_rows", {}).items():
            try:
                row.set_checked(k in self.watcher_targets)
            except tk.TclError:
                pass
        self.watcher_refresh()
        if self.watcher_enabled:
            self.after(0, self._watcher_tick)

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
                  proxy_watcher.FLAG_WORK: "💼", proxy_watcher.FLAG_BRIDGE: "🌉", proxy_watcher.ALL: "◉"}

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
            rows["top"] = AdaptiveRow(
                items=[
                    Adaptive(self.title_badge, self._ws_badge_variants()),
                    Adaptive(self.count_label, self._count_variants()),
                    Adaptive(self.btn_restart_services, variants(f"🔄 {t('btn_restart_services')}", t("short_restart"))),
                    Adaptive(self.add_proxy_btn, variants(t("btn_new_tab"), t("short_new_tab"), "＋")),
                ],
                fixed=[self.ws_add_btn, self.btn_restart_arrow, self.btn_update_version, self.btn_refresh_ui], gap=int(60 * s))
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
                 if isinstance(c, MacButton) and c not in (self.bulk_group_btn, self.bulk_delete_btn,
                                                           self.bulk_wsl_gui_btn)],
                [variants(t("btn_select_all"), t("short_select_all"), "☑"),
                 variants(t("btn_clear_selection"), t("short_clear_selection"), "☐")])]
            sel_items = [a for a in sel_items if a.widget is not self.select_filter_btn]
            sel_items.append(Adaptive(self.select_filter_btn, variants(t("btn_select_filter"), "🔎 ▾", "🔎")))
            rows["selection"] = AdaptiveRow(
                items=sel_items + [Adaptive(self.selection_count_lbl, self._selected_variants()),
                                   Adaptive(self.bulk_wsl_gui_btn, variants(t("btn_update_wsl_gui"),
                                                                            t("short_update_wsl_gui"), "⬆")),
                                   Adaptive(self.bulk_delete_btn, variants(t("btn_delete_selected"),
                                                                           t("short_delete_selected"), "🗑")),
                                   Adaptive(self.bulk_group_btn, bulk_labels)],
                gap=int(40 * s))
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
        count = len(getattr(self, "_selected", ())) + len(getattr(self, "_selected_sp", ()))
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
                   for w in (self.view_segmented, self.view_divider, self.add_group_tab_btn)) + int(12 * s)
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
                      system: bool = False) -> HeaderModel:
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
            count_text=f"({len(members)})",
            first=first,
            on_rename=on_rename,
            select_button=select_button,
            actions=self._group_actions(members),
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
        self._selected_sp = set()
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
        self._selected_sp = set(getattr(self, "_sp_visible_ids", []))
        self._sync_selection_ui()

    def _on_sp_selected(self, pid: int, selected: bool):
        if selected:
            self._selected_sp.add(int(pid))
        else:
            self._selected_sp.discard(int(pid))
        self._sync_selection_ui()

    def selected_profiles(self) -> list[int]:
        """Checked SystemProfile ids in display order."""
        chosen = getattr(self, "_selected_sp", set())
        order = getattr(self, "_sp_visible_ids", []) or sorted(chosen)
        return [p for p in order if p in chosen] + sorted(chosen - set(order))

    def _sp_node_text(self, profile: dict) -> str:
        """The pinned node for the delete prompt: 'Proxy-n "name" (порт P, IP X)' - service name first (21.5)."""
        node = self._sp_node(profile)
        if node is None:
            return ""
        sid = node.cfg.get("sid") or profile.get("pinned_sid") or ""
        ip = node.geo_info.get("ip", "")
        return (f"{sid} " if sid else "") + f"\"{node.get_display_name()}\" (порт {profile['pinned_port']}" + \
            (f", IP {ip})" if ip else ")")

    def open_profile_delete(self, pids: list, show: bool = True):
        """🗑 Удалить профиль (one from the card menu, several from the 🗑 of the selection bar): the window with
        the prompt for an agent - profile_delete.py, the same window as in the Пульт (SYSTEM_PROFILE_SPEC.md 7.10)."""
        colors = {"bg": C["bg"], "surface": C["surface"], "text": C["text"], "subtext": C["subtext"],
                  "muted": C["muted"], "red": C["red"], "peach": C["peach"], "blue": C["blue"], "control": C["hover"]}
        self._profile_delete_win = profile_delete.open_window(
            self, pids, colors, data=self.system_profiles_data, node_text=self._sp_node_text, show=show,
            log=self._log)
        return self._profile_delete_win

    def update_wsl_gui(self, pids: list) -> None:
        """⬆ Обновить GUI_WSL версию: Claude Desktop of the profiles' WSL GUI to the latest (wsl_gui_update.py)."""
        if not pids:
            messagebox.showinfo(wsl_gui_update.TITLE, t("update_wsl_gui_none"), parent=self)
            return
        colors = {"bg": C["bg"], "surface": C["surface"], "text": C["text"], "muted": C["muted"],
                  "green": C["green"], "red": C["red"], "purple": "#b9a3ff"}
        self._wsl_gui_update_win = wsl_gui_update.run_with_window(
            self, pids, colors, on_done=lambda res: self.after(0, self._sp_refresh_views))

    def _ip_updated_today(self, inst) -> bool:
        """The proxy's IP was confirmed today (local date) - IP history (16)."""
        try:
            at = ip_history.entry(int(inst.get_listen()[1])).get("last_ok_at", 0)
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
        self._selected_sp = set()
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
        self._render_overview()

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
            btn = getattr(self, "bulk_wsl_gui_btn", None)
            if btn is not None and btn.winfo_exists():
                btn.config(state=tk.NORMAL if getattr(self, "_selected_sp", None) else tk.DISABLED)
            trash = getattr(self, "bulk_sp_delete_btn", None)
            if trash is not None and trash.winfo_exists():
                if len(getattr(self, "_selected_sp", None) or ()) > 1:
                    if not trash.winfo_manager():           # right next to ⬆ GUI_WSL, on its left
                        trash.pack(side=tk.RIGHT, padx=(0, 6), after=btn)
                else:
                    trash.pack_forget()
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
        menu.add_command(label=f"↪ {t('ctx_on_bridge_on_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._set_on_bridge_many(c, True))
        menu.add_command(label=f"↪ {t('ctx_on_bridge_off_many', n=len(chosen))}",
                         command=lambda c=list(chosen): self._set_on_bridge_many(c, False))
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

    def _app_tun_submenu(self, parent: tk.Menu, inst: ProxyInstance) -> tk.Menu:
        """Overview right click -> "Apps via TUN": status, on/off, edit the program list (same as the tab row)."""
        sub = tk.Menu(parent, tearoff=0, bg=C["surface"], fg=C["text"], activebackground=C["hover"],
                      activeforeground=C["blue"], font=("Segoe UI", 9))
        apps = inst.app_tun_apps()
        state = inst.app_tun_state()
        apps_text = ", ".join(apps) or t("ctx_app_tun_no_apps")
        status = {"running": t("ctx_app_tun_on"), "starting": t("ctx_app_tun_starting")}.get(state, t("ctx_app_tun_off"))
        sub.add_command(label=f"{status}: {apps_text}", state=tk.DISABLED)
        sub.add_separator()

        def edit_apps() -> bool:
            res = simpledialog.askstring(t("lbl_app_tun").rstrip(":"), t("ctx_app_tun_prompt"),
                                         initialvalue=", ".join(inst.app_tun_apps()) or "Discord.exe", parent=self)
            if res is None:
                return False
            inst.set_app_tun_apps(res)
            inst._refresh_app_tun_ui(schedule=False)
            return True

        def turn_on():
            if not inst.app_tun_apps() and not edit_apps():
                return
            inst.toggle_app_tun()

        if state == "off":
            sub.add_command(label=t("btn_app_tun_on"), command=turn_on)
        else:
            sub.add_command(label=t("btn_app_tun_off"), command=inst.toggle_app_tun,
                            state=tk.NORMAL if state == "running" else tk.DISABLED)
        sub.add_command(label=f"✎ {t('ctx_app_tun_edit')}", command=edit_apps)
        sub.add_command(label=f"🔍 {t('ctx_app_tun_report')}", command=inst.show_app_tun_report)
        return sub

    def _open_card_context_menu(self, inst: ProxyInstance, x_root: int, y_root: int):
        """Right click on a proxy card: Killswitch, the system categories (the proxy's flags),
        then — below a line — the user's groups, like the "+ Group" picker."""
        if isinstance(inst, tuple) and inst[:1] in ((self.SP_CARD,), ("mod",)):
            found = ((getattr(self, "_mod_card_index", None) or {}).get(inst)
                     if getattr(self, "_mod_cards_shown", False) else None)
            if found is not None:                   # a mod's card: its own context action (none: no menu)
                mod_id, card = found
                if card["context_action"]:
                    self._mod_card_action(mod_id, card["key"], card["context_action"], event=(x_root, y_root))
                return
            if inst[:1] == (self.SP_CARD,):
                self._open_sp_context_menu(inst[1], x_root, y_root)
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
        # On-Bridge (SYSTEM_PROFILE_SPEC.md 15): go through a bridge; being a bridge is the 🌉 Bridge
        # flag among the system categories below
        on_bridge_var = tk.BooleanVar(value=inst.is_on_bridge())
        menu._vars.append(on_bridge_var)
        menu.add_checkbutton(label=f"↪ {t('ctx_on_bridge')}", variable=on_bridge_var,
                             state=tk.DISABLED if inst.is_bridge_node() else tk.NORMAL,
                             command=lambda: self._set_on_bridge_many([inst], bool(on_bridge_var.get())))
        menu.add_command(label=f"🌐 {t('ctx_check_ip')}", command=lambda: self._check_ip_many([inst]))
        menu.add_cascade(label=f"🔀 {t('lbl_app_tun').rstrip(':')}", menu=self._app_tun_submenu(menu, inst))
        if shows_bridge(inst):
            menu.add_command(label=f"🌐🌉 {t('ctx_check_ip_bridge')}",
                             command=lambda: self._check_ip_many([inst], with_bridge=True))
            menu.add_command(label=f"🌉 {t('ctx_bridge_setup')}", command=lambda: self.open_bridge_setup(inst))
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

        if inst.is_system_proxy():
            self._add_sp_node_menu(menu, inst)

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
        if not messagebox.askyesno(t("ws_title"), t("ws_remove_confirm", name=ws["name"], count=len(members), names=names),
                                   parent=parent or self):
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
        (system categories and Unsorted have no menu)."""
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
        locked = [f"• {inst.get_display_name()} (:{inst.get_listen()[1]}) - {self._sp_lock_reason(inst)}"
                  for inst in members if self._sp_lock_reason(inst)]
        if locked:                         # a pinned node is never deleted (SYSTEM_PROFILE_SPEC.md I4)
            messagebox.showerror(t("del_proxies_title"), "\n".join(locked[:15]), parent=parent)
            return False
        if len(members) >= len(self.instances):
            messagebox.showinfo(t("del_proxies_title"), t("msg_cannot_close_last"), parent=parent)
            return False
        names = "\n".join(f"• {inst.get_display_name()} (:{inst.get_listen()[1]})" for inst in members[:15])
        if len(members) > 15:
            names += f"\n… +{len(members) - 15}"
        if not messagebox.askyesno(t("del_proxies_title"), t("del_proxies_confirm", count=len(members), names=names),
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

    def _bound_to_other_ip(self, inst, phys: str) -> bool:
        """Its running xray is bound (sendThrough) to an adapter IP that is not the physical one now.
        An address the user set explicitly, "none" and On-Bridge proxies (no sendThrough) are left alone."""
        explicit = str(inst.cfg.get("sendThrough") or "").strip()
        if explicit and explicit != "auto":
            return False
        try:
            port = int(inst.get_listen()[1])
            with open(ROOT_DIR / "runtime" / f"xray-config-{port}.json", "r", encoding="utf-8") as f:
                bound = str(json.load(f)["outbounds"][0].get("sendThrough") or "")
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return False
        return bool(bound) and bound.count(".") == 3 and bound != phys

    def _report_telegram_health(self):
        """Tell the Telegram dispatcher which Telegram proxies passed their tunnel probe,
        so it rotates away from a proxy whose server is down even if its port is open."""
        try:
            from vless2socks import telegram_proxy
            disp = telegram_proxy.get_tg_dispatcher()
        except Exception:
            return
        for inst in self.instances:
            if not inst.is_telegram_proxy():
                continue
            try:
                host, port = inst.get_listen()
                disp.set_health(host or "127.0.0.1", int(port), bool(inst.running and inst.healthy))
            except Exception:
                pass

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

    def _telegram_self_check(self) -> bool:
        """Worker thread: a Telegram DC must answer through the dispatcher's port. A port
        that answers is not enough - tunnels behind it can be dead while Telegram keeps
        waiting on them. On failure the dispatcher rotates and drops its open relays."""
        from vless2socks import telegram_proxy
        disp = telegram_proxy.get_tg_dispatcher()
        if not getattr(self, "_tg_self_check_ok", False):
            # Not answered yet (program start, after a failure): no 12 s wait through the dispatcher - every
            # TelegramProxy is probed at once and the first that reaches Telegram takes over (02.11.2026)
            before = disp.peek_active()
            picked = disp.pick_working(timeout=TELEGRAM_PICK_TIMEOUT_S)
            ok = picked is not None
            if ok and (before is None or (before["host"], before["port"]) != (picked["host"], picked["port"])):
                disp.drop_relays()             # Telegram reconnects at once through the one that answers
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

    def _update_telegram_dispatcher_pool(self):
        try:
            from vless2socks import telegram_proxy
            telegram_proxy.enable_file_log()     # runtime/telegram_proxy.log
            disp = telegram_proxy.get_tg_dispatcher()
            disp.set_pool(self.instances)
            tg_insts = [i for i in getattr(self, "instances", []) if i.is_telegram_proxy()]
            if tg_insts and not disp.is_running():
                # start() waits for the listener to come up; keep that wait off the GUI thread
                threading.Thread(target=disp.start, daemon=True).start()
            elif not tg_insts and disp.is_running():
                disp.stop()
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
        total = sum(1 for i in getattr(self, "instances", []) if i.is_telegram_proxy())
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
        disp.set_pool(self.instances)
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
        lbl = getattr(inst, "claude_info_lbl", None)
        if lbl is not None and inst.is_system_proxy():
            # the tab's "Vendor C [N]: email" line follows the badges too
            _, port = inst.get_listen()
            num, email, has_account = vendor_c_display(port, inst.cfg)
            try:
                lbl.config(text=f"Vendor C [{num}]: {email}", fg=C["peach"] if has_account else C["subtext"])
            except tk.TclError:
                pass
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

    def _on_sp_pin_top_toggled(self) -> None:
        """Options -> View: SystemProfiles above the list / groups / WorkSpace views, or only in their own group."""
        on = bool(self.sp_pin_top_var.get())
        settings_manager.set_setting(SP_PIN_TOP_KEY, on)
        self._log(f"🖼 [View] SystemProfile pinned on top: {'on' if on else 'off'}")
        self.refresh_overview()

    def _on_vendor_desktop_toggled(self) -> None:
        """Options -> View: Vendor C set installers also create {L}_CLI / {L}_GUI / {L}_WSL_CLI on the Desktop."""
        on = bool(self.vendor_desktop_var.get())
        settings_manager.set_setting(system_profiles.DESKTOP_SHORTCUTS_KEY, on)
        self._log(f"🖼 [View] Vendor C shortcuts on the Desktop: {'on' if on else 'off'}")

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
                       command=self._on_sp_pin_top_toggled, wraplength=640, justify=tk.LEFT,
                       ).pack(anchor="w", padx=32, pady=(0, 2))
        tk.Label(card_view, text=t("opt_sp_pin_top_desc"), font=(family, 8), fg=C["subtext"], bg=C["card"],
                 wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 6))
        # Пульт профилей opens with vless2socks (SPEC 20.5), on by default; in settings.json -> in backups
        self.console_autostart_var = tk.BooleanVar(
            value=bool(settings_manager.get_setting(CONSOLE_AUTOSTART_KEY, True)))
        tk.Checkbutton(card_view, text=f"  {t('opt_console_autostart')}", variable=self.console_autostart_var,
                       font=(family, 9), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
                       activebackground=C["card"], activeforeground=C["blue"],
                       command=lambda: settings_manager.set_setting(
                           CONSOLE_AUTOSTART_KEY, bool(self.console_autostart_var.get())),
                       wraplength=640, justify=tk.LEFT,
                       ).pack(anchor="w", padx=32, pady=(0, 2))
        # Vendor C set installers put shortcuts on the Desktop too (SPEC 5); in settings.json -> in backups
        self.vendor_desktop_var = tk.BooleanVar(
            value=bool(settings_manager.get_setting(system_profiles.DESKTOP_SHORTCUTS_KEY, True)))
        tk.Checkbutton(card_view, text=f"  {t('opt_vendor_desktop_shortcuts')}", variable=self.vendor_desktop_var,
                       font=(family, 9), fg=C["text"], bg=C["card"], selectcolor=C["overlay"],
                       activebackground=C["card"], activeforeground=C["blue"],
                       command=self._on_vendor_desktop_toggled, wraplength=640, justify=tk.LEFT,
                       ).pack(anchor="w", padx=32, pady=(0, 2))
        tk.Label(card_view, text=t("opt_vendor_desktop_shortcuts_desc"), font=(family, 8), fg=C["subtext"],
                 bg=C["card"], wraplength=700, justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 10))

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

        self._build_advanced_options(opt_content)

        # Footer note
        tk.Label(
            opt_content, text=t("opt_saved_hint"), font=("Segoe UI", 9, "bold"),
            fg=C["green"], bg=bg,
        ).pack(anchor="w", pady=(14, 4), padx=4)

    def _build_advanced_options(self, parent) -> None:
        """Options -> "Расширенные / Advanced" (spoiler, closed by default): tails of deleted SystemProfiles
        (SPEC 23.5) - locked numbers, the tails log, "Check again" and the prompt for a safe manual cleanup."""
        family = "Segoe UI"
        wrap = tk.Frame(parent, bg=C["bg"])
        wrap.pack(fill=tk.X, pady=(10, 2), padx=2)
        body = tk.Frame(wrap, bg=C["card"], relief=tk.FLAT, borderwidth=1)
        toggle = tk.Button(wrap, text=f"▸ {t('opt_advanced')}", font=(family, 10, "bold"), fg=C["text"], bg=C["bg"],
                           activebackground=C["bg"], activeforeground=C["blue"], relief=tk.FLAT, anchor="w",
                           cursor="hand2", bd=0)
        toggle.pack(fill=tk.X)

        def flip():
            if body.winfo_manager():
                body.pack_forget()
                toggle.config(text=f"▸ {t('opt_advanced')}")
            else:
                body.pack(fill=tk.X, pady=(4, 0))
                toggle.config(text=f"▾ {t('opt_advanced')}")
                self._refresh_tails_panel()

        toggle.config(command=flip)
        self.advanced_toggle, self.advanced_body = toggle, body

        tk.Label(body, text=f"  🧹 {t('tails_title')}", font=(family, 10, "bold"), fg=C["text"], bg=C["card"]
                 ).pack(anchor="w", padx=12, pady=(10, 2))
        tk.Label(body, text=t("tails_desc"), font=(family, 8), fg=C["subtext"], bg=C["card"], wraplength=700,
                 justify=tk.LEFT).pack(anchor="w", padx=36, pady=(0, 6))
        self.tails_status_lbl = tk.Label(body, text="", font=(family, 9), fg=C["text"], bg=C["card"], justify=tk.LEFT,
                                         anchor="w")
        self.tails_status_lbl.pack(fill=tk.X, padx=36)
        row = tk.Frame(body, bg=C["card"])
        row.pack(fill=tk.X, padx=36, pady=(6, 4))
        btn = dict(font=(family, 9, "bold"), relief=tk.FLAT, padx=10, pady=3, cursor="hand2")
        self.tails_check_btn = tk.Button(row, text=t("tails_check"), bg=MAC["dark_btn"], fg=C["blue"],
                                         activebackground=MAC["dark_btn_hi"], activeforeground=C["blue"],
                                         highlightthickness=1, highlightbackground=C["blue"],
                                         command=self._sp_tails_recheck_all, **btn)
        self.tails_check_btn.pack(side=tk.LEFT)
        tk.Button(row, text=t("tails_open_log"), bg=C["overlay"], fg=C["text"], activebackground=C["hover"],
                  command=self._open_tails_log, **btn).pack(side=tk.LEFT, padx=(6, 0))

        tk.Label(body, text=t("tails_log_title", path=profile_tails.TAILS_LOG), font=(family, 8, "bold"),
                 fg=C["subtext"], bg=C["card"], anchor="w").pack(fill=tk.X, padx=36, pady=(6, 2))
        self.tails_log_text = scrolledtext.ScrolledText(body, height=8, wrap=tk.WORD, font=("Consolas", 8),
                                                        bg=C["surface"], fg=C["text"], relief=tk.FLAT, borderwidth=0)
        self.tails_log_text.pack(fill=tk.X, padx=36)
        tk.Label(body, text=t("tails_prompt_title"), font=(family, 8, "bold"), fg=C["subtext"], bg=C["card"],
                 anchor="w").pack(fill=tk.X, padx=36, pady=(8, 2))
        self.tails_prompt_text = scrolledtext.ScrolledText(body, height=8, wrap=tk.WORD, font=("Consolas", 8),
                                                           bg=C["surface"], fg=C["text"], relief=tk.FLAT, borderwidth=0)
        self.tails_prompt_text.pack(fill=tk.X, padx=36)
        prow = tk.Frame(body, bg=C["card"])
        prow.pack(fill=tk.X, padx=36, pady=(6, 12))
        self.tails_copy_btn = tk.Button(prow, text=t("tails_copy_prompt"), bg=MAC["accent"], fg="#ffffff",
                                        activebackground=MAC["accent"], command=self._copy_tails_prompt, **btn)
        self.tails_copy_btn.pack(side=tk.RIGHT)

    def _refresh_tails_panel(self) -> None:
        """Locked numbers, the tail of the log and the cleanup prompt in Options -> Advanced (if built)."""
        lbl = getattr(self, "tails_status_lbl", None)
        try:
            if lbl is None or not lbl.winfo_exists():
                return
        except tk.TclError:
            return
        retired = list((getattr(self, "system_profiles_data", None) or {}).get("retired") or [])
        busy = getattr(self, "_tails_running", set())
        lines = []
        for r in retired:
            state = t("tails_state_checking") if int(r["id"]) in busy else t(f"tails_state_{r.get('state', 'stuck')}")
            lines.append(t("tails_line", id=r["id"], state=state, n=len(r.get("tails") or [])))
        lbl.config(text="\n".join(lines) or t("tails_none"), fg=C["text"] if lines else C["green"])
        for widget, text in ((self.tails_log_text, profile_tails.read_log() or t("tails_log_empty")),
                             (self.tails_prompt_text, profile_tails.cleanup_prompt(retired))):
            widget.config(state=tk.NORMAL)
            widget.delete("1.0", tk.END)
            widget.insert("1.0", text)
            widget.config(state=tk.DISABLED)
        self.tails_log_text.see(tk.END)

    def _open_tails_log(self) -> None:
        path = profile_tails.TAILS_LOG
        if not path.exists():
            messagebox.showinfo(t("tails_title"), t("tails_log_empty"), parent=self)
            return
        try:
            os.startfile(str(path))
        except OSError as e:
            messagebox.showerror(t("tails_title"), str(e), parent=self)

    def _copy_tails_prompt(self) -> None:
        retired = list((getattr(self, "system_profiles_data", None) or {}).get("retired") or [])
        self.clipboard_clear()
        self.clipboard_append(profile_tails.cleanup_prompt(retired))
        self.tails_copy_btn.config(text=t("tails_prompt_copied"))
        self._log("🧹 [SystemProfile] tails cleanup prompt copied")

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

    def start_proxies_throttled(self, instances: list) -> int:
        """Start proxies at most START_CONCURRENCY at a time, the next one as soon as a
        start finishes. Launching dozens together started every launcher, xray and
        helper tool in the same instant. Returns how many were queued."""
        pending = deque(inst for inst in instances if not inst.running and not inst.is_transitioning)
        queued = len(pending)
        lock = threading.Lock()
        state = {"active": 0}
        if queued:
            self._start_queue_busy = True

        def launch_next():
            while True:
                with lock:
                    if not pending and state["active"] == 0 and getattr(self, "_start_queue_busy", False):
                        self._start_queue_busy = False
                        self._start_queue_idle_at = time.monotonic()
                    if state["active"] >= START_CONCURRENCY or not pending:
                        return
                    inst = pending.popleft()
                    if inst not in self.instances or inst.running or inst.is_transitioning:
                        continue
                    state["active"] += 1
                done = {"v": False}

                def finish(*_args, d=done):
                    with lock:
                        if d["v"]:
                            return
                        d["v"] = True
                        state["active"] -= 1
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
                telegram_proxy.get_tg_dispatcher().set_pool(self.instances)
            except Exception as err:
                self._log(f"⚠️ [RestartServices] TelegramProxy pool update warning: {err}")

        def _finish_hud(text):
            try:
                if getattr(self, "restart_hud_win", None) and self.restart_hud_win.winfo_exists():
                    self.restart_hud_win.set_finished(text)
            except Exception:
                pass

        self._set_restart_button_busy(True)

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
            except Exception as e:
                self._log(f"❌ [RestartServices] Error: {e}")
                self.after(0, lambda: self._set_restart_button_busy(False))
                self.after(0, lambda: _finish_hud("Error"))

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
        """GUI-thread pump for callbacks queued by worker threads through ``after``."""
        try:
            while True:
                ms, func, args = self._ui_queue.get_nowait()
                try:
                    super().after(ms, func, *args)
                except Exception:
                    pass
        except queue.Empty:
            pass
        except Exception:
            pass
        finally:
            super().after(UI_QUEUE_POLL_MS, self._drain_ui_queue)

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
        return pystray.Menu(
            pystray.MenuItem(t("tray_show"), self._show_from_tray, default=True),
            pystray.MenuItem(f"🧩 {t('profiles_console_title')}", self.open_profiles_console,
                             visible=lambda _: self._mod("profiles") is not None),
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
            self._tray_icon.icon = make_tray_icon("green")
            self._tray_icon.title = t("tray_running", count=running)
        elif total_running > 0:
            self._tray_icon.icon = make_tray_icon("yellow")
            self._tray_icon.title = t("tray_starting")
        else:
            self._tray_icon.icon = make_tray_icon("red")
            self._tray_icon.title = t("tray_stopped")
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
            self.after(0, self._do_show)
        except Exception:
            pass

    def _ipc_on_restart(self):
        try:
            self.after(0, self.restart_all)
        except Exception:
            pass

    def _ipc_on_refresh(self):
        """REFRESH / UPDATE_VENDOR_C: redraw. Accounts live in SystemProfiles (SP_SET_EMAIL); nothing is
        guessed per port or written into instances.json any more (SYSTEM_PROFILE_SPEC.md 9.1)."""
        try:
            self.after(0, self._sp_refresh_views)
        except Exception:
            pass

    def _sp_refresh_views(self):
        self._style_sort_default_btn()           # the Пульт профилей may have switched ⇅ (shared setting, 22)
        self.refresh_overview()
        self._mod_notify_refresh()               # the profiles mod re-reads and pushes its cards
        for inst in self.instances:
            if inst.is_system_proxy():
                inst.refresh_sp_lock()

    def _ipc_on_command(self, name: str, args: list) -> str:
        """SystemProfile IPC commands (SYSTEM_PROFILE_SPEC.md 10), from the IPC thread. Data changes run on the
        GUI thread (the GUI owns system_profiles.json); the reply is one line of JSON."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if name in ("MOD_HELLO", "MOD_LIST"):            # read manifests/settings only: not via the GUI thread
            return mod_host.ipc_reply(name, args, app_version=APP_VERSION)
        if name == "MOD_CARDS":                          # parsed and stored here; only the redraw is on the GUI thread
            return self._ipc_mod_cards(args)
        try:
            pid = int(args[0]) if name not in ("GET_SYSTEM_PROFILES", "SP_SET_ORDER", "NODE_SET_ON_BRIDGE") else None
            if name == "SP_SET_ORDER":
                [int(x) for x in args[0].split(",")]
            if name == "NODE_SET_ON_BRIDGE" and (len(args) != 2 or args[1] not in ("0", "1")):
                raise ValueError(name)
        except (IndexError, ValueError):
            return reply(False, error="bad arguments")
        if name in ("SP_UNPIN", "SP_DELETE"):
            running = system_profiles.running_set_processes(pid)       # slow (WSL): here, not on the GUI thread
            if running:
                return reply(False, error="set is running", processes=running)

        done = threading.Event()
        box: dict = {}

        def run():
            try:
                box["reply"] = self._ipc_sp_apply(name, pid, args[1:] if pid is not None else args)
            except Exception as err:
                box["reply"] = reply(False, error=str(err))
            finally:
                done.set()

        self.after(0, run)
        if not done.wait(15):
            return reply(False, error="gui busy")
        return box["reply"]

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
        """NODE_SET_ON_BRIDGE <Proxy-n> <0|1>: the same as "↪ On-Bridge" in the card menu (set_on_bridge: save,
        history event, restart of a running node). The node is found only by its service name (21.5), exactly
        one; a bridge itself cannot be On-Bridge (15). Reply: sid, port, on_bridge, running, restarting."""
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        found = [i for i in self.instances if i.cfg.get("sid", "") == sid]
        if len(found) != 1:
            return reply(False, error="no such node" if not found else "sid is not unique", sid=sid)
        node = found[0]
        if on and node.is_bridge_node():
            return reply(False, error="node is a bridge", sid=sid)
        restarting = bool(on != node.is_on_bridge() and node.running and not node.is_transitioning)
        node.set_on_bridge(on)
        return reply(True, sid=sid, port=node.cfg.get("listen", ""), on_bridge=node.is_on_bridge(),
                     running=bool(node.running), restarting=restarting)

    def _ipc_sp_apply(self, name: str, pid: Optional[int], rest: list) -> str:
        def reply(ok: bool, **extra) -> str:
            return json.dumps({"ok": ok, **extra}, ensure_ascii=False)

        if name == "GET_SYSTEM_PROFILES":
            profiles = []
            for p in system_profiles.ordered(self.system_profiles_data):
                node = self._sp_node(p)
                profiles.append({**p, "node": None if node is None else {
                    "name": node.get_display_name(), "running": bool(node.running),
                    "healthy": bool(node.healthy), "ip": node.geo_info.get("ip", ""),
                    "country": node.geo_info.get("country", ""), "system_proxy": node.is_system_proxy(),
                    "sid": node.cfg.get("sid", ""), **self._ipc_ip_fields(node)}})
            return reply(True, profiles=profiles, error=self.system_profiles_error or None)
        if name in ("SP_CHECK_IP", "SP_CHECK_IP_BRIDGE"):      # Пульт: IP (+ bridge IP) of the pinned node
            node = self._sp_node(system_profiles.get(self.system_profiles_data, pid))
            if node is None:
                return reply(False, error="no pinned node")
            if not node.running:
                return reply(False, error="node stopped")
            bridge = name == "SP_CHECK_IP_BRIDGE"
            if bridge and not shows_bridge(node):
                return reply(False, error="node is not On-Bridge")
            self._check_ip_many([node], with_bridge=bridge)
            return reply(True)
        if name == "NODE_SET_ON_BRIDGE":                     # agent: On-Bridge by service name (REPIN_SPEC step 2)
            return self._ipc_node_on_bridge(rest[0], rest[1] == "1")
        if self.system_profiles_error:
            return reply(False, error="read-only: " + self.system_profiles_error)
        data = json.loads(json.dumps(self.system_profiles_data))
        try:
            if name == "SP_SET_EMAIL":
                system_profiles.set_email(data, pid, rest[0] if rest else "")
            elif name == "SP_PIN":
                system_profiles.pin(data, pid, int(rest[0]), [i.get_config() for i in self.instances])
            elif name == "SP_UNPIN":
                system_profiles.unpin(data, pid)
            elif name == "SP_SET_NAME":                      # the user's name; the service name stays (21)
                system_profiles.set_name(data, pid, urllib.parse.unquote(rest[0]) if rest else "")
            elif name == "SP_SET_ORDER":                     # drag order from the Пульт профилей (22)
                order = [int(x) for x in rest[0].split(",")]
                system_profiles.set_positions(data, {p: i for i, p in enumerate(order)})
            elif name == "SP_DELETE":                        # agent of the "Delete profile" prompt (7.10)
                system_profiles.delete(data, pid)            # refuses a pinned profile: SP_UNPIN first
            system_profiles.save(data)
        except (system_profiles.SystemProfileError, OSError, IndexError, ValueError) as err:
            return reply(False, error=getattr(err, "code", "") or str(err), detail=getattr(err, "detail", ""))
        self.system_profiles_data = data
        self._log(f"🧩 [SystemProfile] IPC {name} Profile-{pid}" + (f" :{rest[0]}" if name == "SP_PIN" and rest else ""))
        self._sp_refresh_views()
        if name == "SP_DELETE":                              # same as the GUI's delete: number locked, tails cleaned
            self._refresh_tails_panel()
            self._sp_tails_check(pid, clean=True, reason="удаление профиля (промпт)")
            return reply(True, id=pid, state="cleaning", backup_root=str(profile_tails.BACKUP_ROOT))
        if pid is None:
            return reply(True)
        return reply(True, profile=system_profiles.get(data, pid))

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
        self.after(0, self._do_show)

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
        self.save_all()
        # Out of sight at once: the proxies go down in the background, all together
        try:
            self.withdraw()
        except Exception:
            pass
        shutdown = self.shutdown_all_proxies()
        deadline = time.monotonic() + EXIT_TIMEOUT_S

        def finish():
            if shutdown.is_alive() and time.monotonic() < deadline:
                self.after(50, finish)
                return
            if self._tray_icon:
                try:
                    self._tray_icon.stop()
                except Exception:
                    pass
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
    def _poll_loop(self):
        # One sweep at a time: a sweep over dozens of proxies (up to 0.6 s port check plus a
        # 1 s tunnel probe each) used to outlast the 4 s period, so sweeps piled up as
        # parallel threads competing with the GUI thread.
        if not getattr(self, "_poll_sweep_running", False):
            self._poll_sweep_running = True
            instances = list(self.instances)

            def _bg_poll():
                statuses = []
                try:
                    from concurrent.futures import ThreadPoolExecutor

                    def check(inst):
                        try:
                            return inst, inst.check_health_sync(timeout=0.6)
                        except Exception:
                            return inst, None

                    # Checks wait on sockets, not on the CPU: run them side by side
                    with ThreadPoolExecutor(max_workers=HEALTH_CHECK_WORKERS, thread_name_prefix="health") as pool:
                        statuses = [(inst, alive) for inst, alive in pool.map(check, instances) if alive is not None]
                finally:
                    try:
                        self.after(0, lambda: self._apply_poll_results(statuses))
                    except Exception:
                        self._poll_sweep_running = False

            threading.Thread(target=_bg_poll, daemon=True, name="health-sweep").start()

        # Check periodic auto-backup asynchronously
        def _bg_backup():
            try:
                ok, msg, path = backup_manager.check_and_run_auto_backup()
                if ok:
                    self.after(0, self._on_auto_backup_done)
            except Exception:
                pass
        threading.Thread(target=_bg_backup, daemon=True).start()

        # Main-Proxy-Bridge topology line: re-measured every TOPOLOGY_PERIOD_S in the background
        refresh_topology = getattr(type(self), "_refresh_topology", None)
        if refresh_topology and time.monotonic() - getattr(self, "_topology_at", -1e9) >= TOPOLOGY_PERIOD_S:
            refresh_topology(self)

        # SystemProfile nodes: fresh IP check + On-Bridge auto-rotation every SP_UPKEEP_PERIOD_S (04.11.2026)
        sp_upkeep = getattr(type(self), "_sp_upkeep", None)
        if sp_upkeep and time.monotonic() - getattr(self, "_sp_upkeep_at", -1e9) >= SP_UPKEEP_PERIOD_S:
            sp_upkeep(self)

        self.after(4000, self._poll_loop)

    def _sp_upkeep_nodes(self) -> list:
        """Running nodes pinned to a SystemProfile (the ones the CLI / GUI / WSL-CLI / Chrome sets ride)."""
        nodes = []
        for p in system_profiles.ordered(getattr(self, "system_profiles_data", None) or {"profiles": []}):
            if p.get("pinned_port") is None:
                continue
            node = self._sp_node(p)
            if node is not None and node.running and not node.is_transitioning and node not in nodes:
                nodes.append(node)
        return nodes

    def _sp_upkeep(self) -> None:
        """Keeps every SystemProfile connection current (user's request 04.11.2026): a fresh IP check of each
        pinned running node (green globe = confirmed in this run, the Пульт shows the real exit IP), and for
        On-Bridge nodes a measurement of every bridge to the node's own server - a dead or much slower bridge
        is swapped for the best one (bridge.best_bridge, hysteresis + cooldown, strict choice respected)."""
        self._sp_upkeep_at = time.monotonic()
        try:
            nodes = self._sp_upkeep_nodes()
        except Exception as err:
            self._log(f"⚠️ [SP upkeep] {err}")
            return
        for node in nodes:
            try:
                h, p = node.get_listen()
                geo_ip.invalidate_cache(h, int(p))
                node.check_geo_now()                 # + the bridge IP when it rides a bridge
            except Exception as err:
                node._safe_log(f"⚠️ [SP upkeep] IP check: {err}")
        riders = [n for n in nodes if n._bridge_route_active() and getattr(n, "_bridge_port", None)
                  and not getattr(n, "_bridge_picking", False)]
        if riders:
            submit_background(lambda: self._sp_rotate_bridges(riders))

    def _sp_rotate_bridges(self, riders: list) -> None:
        """Worker: measure the bridges of each On-Bridge SystemProfile node against its server and move it
        to a better one when the bridge in use fails or is much slower (restart through the new bridge)."""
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
                lat = bridge.measure_all(cands, *info, timeout=SP_BRIDGE_PROBE_TIMEOUT_S,
                                         socks=bridge.socks_upstream(url))
                target = bridge.best_bridge(lat, current, pref)
                shown = ", ".join(f":{p} {'-' if t is None else f'{t:.1f}s'}" for p, t in sorted(lat.items()))
                if target is None or target == current:
                    node._safe_log(f"🌉 [SP upkeep] bridges: {shown} - staying on :{current}")
                    continue
                current_ok = lat.get(current) is not None
                if current_ok and time.time() - getattr(node, "_bridge_rotated_at", 0.0) < SP_BRIDGE_ROTATE_COOLDOWN_S:
                    continue                              # works, only slower: not more often than the cooldown
                node._bridge_auto_port = target
                node._bridge_rotated_at = time.time()
                node._record_bridge_event("auto", target)
                node._safe_log(f"🌉 [SP upkeep] bridges: {shown} - :{current} "
                               f"{'is slow' if current_ok else 'does not reach the server'}, moving to :{target}")

                def restart(n=node):
                    if n in self.instances and n.running and not n.is_transitioning:
                        n.restart(blocking=False)
                node._dispatch_ui(restart)
            except Exception as err:
                node._safe_log(f"⚠️ [SP upkeep] bridge rotation: {err}")

    def _apply_poll_results(self, statuses):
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
        if net_check is not None and time.monotonic() - getattr(self, "_net_check_at", -1e9) >= NET_CHECK_PERIOD_S:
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
    if "--mod" in argv:                              # a mod in its own process (frozen exe, MODS_CONTRACT.md)
        i = argv.index("--mod")
        return mod_host.run_mod_in_process(argv[i + 1] if i + 1 < len(argv) else "")
    if "--profiles-console" in argv:                 # old switch of the Пульт профилей = mod "profiles" (SPEC 20)
        return mod_host.run_mod_in_process("profiles")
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
