"""Ephemeral port guard (webui_proto/docs/EPHEMERAL_GUARD.md, 19.11.2026).

Watches how full the TCP dynamic (ephemeral) port range is and, under pressure, frees what is safe to free:

* every ``interval_s`` (30 s; 10 s once the range is at the warn level) it reads the TCP table
  (iphlpapi ``GetExtendedTcpTable``, ``TCP_TABLE_OWNER_PID_ALL``, IPv4 + IPv6) and counts the local ports of the
  dynamic range in use - by state and by pid; the pids of vless2socks itself (xray*.exe, mihomo, the python /
  vless2socks.exe of the app) are told by the path of their exe inside the app folder, never by the image name;
* ``Bound`` sockets (a port taken, no connection) are not in that table: a slow CIM query
  (MSFT_NetTCPConnection State=100, ~30-40 s) adds their ports (united with the table's: most of them share a port
  with a row of it) at most every ``bound_probe_s`` (15 min), in a child process of below-normal priority;
  until it returns they are unknown (``bound: null``);
* thresholds: warn 60 %, act 75 %, critical 90 % (``WARN_PCT``, ``ACT_PCT``, ``CRITICAL_PCT``);
* at act / critical, at most once in ``ACTION_EVERY_S`` (2 min):
  - as administrator: the surplus idle loopback ESTABLISHED connections between OUR xray processes (both ends
    ours, the server end a listen port of an xray of ours, not a UI / IPC port) are closed with
    ``SetTcpEntry(MIB_TCP_STATE_DELETE_TCB)`` - only the oldest beyond ``KEEP_PER_GROUP`` of one
    (client pid, server pid, server port) group, only those seen for ``MIN_AGE_S`` already, at most
    ``CLOSE_CAP`` a pass; IPv4 only (``SetTcpEntry`` has no IPv6 form);
  - without the rights (or on ERROR_ACCESS_DENIED 5 / 317 from SetTcpEntry) nothing is closed and no process is
    killed: ``on_pressure(report)`` gets the culprits (pid, role, ports held) so that the Watcher can restart the
    greediest xray in its own way;
  - TIME_WAIT cannot be freed - it is only reported;
* ``dry_run`` logs what would be closed and closes nothing.

API: ``start(on_pressure=None, dry_run=False, interval_s=30) -> Thread``, ``stop()``, ``snapshot() -> dict``.
Log: ``logs/ephemeral_guard.log`` (short lines; one line per level change, the same level again at most every
``LOG_EVERY_S``) and the ``log`` callable given to :func:`start` (the Watcher's log).
"""

from __future__ import annotations

import ctypes
import ipaddress
import logging
import logging.handlers
import os
import re
import socket
import subprocess
import sys
import threading
import time
from collections import Counter, defaultdict
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

try:
    from .paths import APP_DIR
except Exception:  # noqa: BLE001 - imported outside the package
    APP_DIR = Path(__file__).resolve().parent.parent

__all__ = ["WARN_PCT", "ACT_PCT", "CRITICAL_PCT", "RUNAWAY_CULPRIT_PORTS", "Conn", "Guard", "start", "stop",
           "snapshot", "level_for", "has_runaway_chain", "parse_dynamic_range", "classify", "pick_candidates",
           "RateLimiter", "read_tcp_table"]

# ---- constants -----------------------------------------------------------------------------------------------
WARN_PCT = 60.0
ACT_PCT = 75.0
CRITICAL_PCT = 90.0
RUNAWAY_CULPRIT_PORTS = 3000    # one chain xray holding this many dynamic-range rows is a storm even at warn

INTERVAL_S = 30.0               # normal pass
FAST_INTERVAL_S = 10.0          # at warn and above
ACTION_EVERY_S = 120.0          # closing / on_pressure at most once in this
LOG_EVERY_S = 300.0             # the same level logged again at most once in this
KEEP_PER_GROUP = 64             # loopback connections kept per (client pid, server pid, server port)
MIN_AGE_S = 300.0               # a connection must be seen this long before it may be closed
CLOSE_CAP = 200                 # closed at most this many a pass
BOUND_PROBE_S = 900.0           # the slow Bound query at most this often (0 = never)
BOUND_PROBE_TIMEOUT_S = 120.0
TOP_N = 10

DEFAULT_RANGE = (49152, 16384)  # (start, count)
PROTECTED_PORTS = frozenset({10199, 10198, 8765})   # IPC, the mod profiles / web UI
OUR_IMAGES = ("xray", "mihomo", "python", "pythonw", "vless2socks")

# MIB_TCP_STATE
STATE_NAMES = {1: "CLOSED", 2: "LISTEN", 3: "SYN_SENT", 4: "SYN_RCVD", 5: "ESTABLISHED", 6: "FIN_WAIT1",
               7: "FIN_WAIT2", 8: "CLOSE_WAIT", 9: "CLOSING", 10: "LAST_ACK", 11: "TIME_WAIT", 12: "DELETE_TCB",
               100: "BOUND"}
ESTABLISHED, LISTEN, TIME_WAIT, DELETE_TCB = 5, 2, 11, 12
ERROR_ACCESS_DENIED = 5
ERROR_ACCESS_DENIED_317 = 317   # what SetTcpEntry really returns without the rights (documented quirk)
ERROR_INSUFFICIENT_BUFFER = 122
TCP_TABLE_OWNER_PID_ALL = 5
AF_INET, AF_INET6 = 2, 23

LEVELS = ("ok", "warn", "act", "critical")


# ---- pure logic --------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Conn:
    """One row of the TCP table."""
    family: int        # 4 | 6
    state: int
    laddr: str
    lport: int
    raddr: str
    rport: int
    pid: int

    @property
    def key(self) -> tuple:
        return (self.family, self.laddr, self.lport, self.raddr, self.rport, self.pid)


def level_for(pct: float) -> str:
    if pct >= CRITICAL_PCT:
        return "critical"
    if pct >= ACT_PCT:
        return "act"
    if pct >= WARN_PCT:
        return "warn"
    return "ok"


def parse_dynamic_range(text: str) -> tuple[int, int]:
    """``netsh int ipv4 show dynamicport tcp`` (any UI language) -> (start, count); the default when unreadable."""
    nums = [int(n) for n in re.findall(r":\s*(\d+)", text or "")]
    if len(nums) >= 2 and 1 <= nums[0] <= 65535 and 1 <= nums[1] <= 65536 and nums[0] + nums[1] - 1 <= 65535:
        return nums[0], nums[1]
    return DEFAULT_RANGE


def is_loopback(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def classify(rows: Iterable[Conn], dyn: tuple[int, int], ours: dict[int, dict],
             bound: Optional[dict[int, list]] = None) -> dict:
    """Usage of the dynamic range: unique (family, local port) in the range among all rows, united with the ports
    of the Bound sockets (pid -> [(family, port)], from the slow probe; most of them share a port with a row of
    the table, so they are united, not added). -> {"used", "size", "pct", "level", "by_state", "by_pid",
    "ours_by_pid", "bound", "bound_extra"}."""
    lo, size = dyn
    hi = lo + size - 1
    used_ports: set = set()
    by_state: Counter = Counter()
    by_pid: Counter = Counter()
    for c in rows:
        if not (lo <= c.lport <= hi):
            continue
        used_ports.add((c.family, c.lport))
        by_state[STATE_NAMES.get(c.state, str(c.state))] += 1
        by_pid[c.pid] += 1
    bound_total = bound_extra = None
    if bound is not None:
        bound_total = bound_extra = 0
        for pid, ports in bound.items():
            for fam, port in ports:
                if not (lo <= port <= hi):
                    continue
                bound_total += 1
                by_state["BOUND"] += 1
                if (fam, port) not in used_ports:
                    used_ports.add((fam, port))
                    bound_extra += 1
                    by_pid[pid] += 1
    used = min(len(used_ports), size)
    pct = round(100.0 * used / size, 1) if size else 0.0
    ours_by_pid = {pid: n for pid, n in by_pid.items() if pid in ours}
    return {"used": used, "size": size, "range": [lo, hi], "pct": pct, "level": level_for(pct),
            "by_state": dict(by_state), "by_pid": dict(by_pid), "ours_by_pid": ours_by_pid,
            "bound": bound_total, "bound_extra": bound_extra}


def listen_ports(rows: Iterable[Conn]) -> dict[int, int]:
    """local port -> pid of the LISTEN rows."""
    return {c.lport: c.pid for c in rows if c.state == LISTEN}


def pick_candidates(rows: Iterable[Conn], ours: dict[int, dict], first_seen: dict[tuple, float], now: float,
                    keep: int = KEEP_PER_GROUP, min_age: float = MIN_AGE_S, cap: int = CLOSE_CAP,
                    protected: Iterable[int] = PROTECTED_PORTS) -> list[Conn]:
    """The connections that may be closed: IPv4 ESTABLISHED, both ends loopback, the client an xray of ours, the
    server end a listen port of an xray of ours (not a protected port), seen for `min_age` already; per
    (client pid, server pid, server port) only the oldest beyond the `keep` youngest; at most `cap` overall,
    the biggest surplus first."""
    rows = list(rows)
    prot = set(protected)
    lst = listen_ports(rows)
    groups: dict[tuple, list[Conn]] = defaultdict(list)
    for c in rows:
        if c.state != ESTABLISHED or c.family != 4:
            continue
        if not (is_loopback(c.laddr) and is_loopback(c.raddr)):
            continue
        if c.lport in prot or c.rport in prot:
            continue
        if c.lport in lst:                       # the server side of a pair (its local port listens)
            continue
        srv_pid = lst.get(c.rport)
        cli, srv = ours.get(c.pid), ours.get(srv_pid) if srv_pid is not None else None
        if not cli or not srv or not cli.get("xray") or not srv.get("xray"):
            continue
        groups[(c.pid, srv_pid, c.rport)].append(c)
    out: list[tuple[int, Conn]] = []
    for conns in groups.values():
        if len(conns) <= keep:
            continue
        conns.sort(key=lambda c: first_seen.get(c.key, now))          # oldest first
        surplus = conns[:len(conns) - keep]
        old = [c for c in surplus if now - first_seen.get(c.key, now) >= min_age]
        out.extend((len(conns), c) for c in old)
    out.sort(key=lambda t: (-t[0], first_seen.get(t[1].key, now)))
    return [c for _, c in out[:max(0, cap)]]


def culprits(stats: dict, ours: dict[int, dict], top: int = TOP_N) -> list[dict]:
    """Our pids by ports of the range held, the greediest first."""
    res = []
    for pid, n in sorted(stats.get("ours_by_pid", {}).items(), key=lambda t: -t[1])[:top]:
        info = ours.get(pid, {})
        res.append({"pid": pid, "role": info.get("role", ""), "image": info.get("image", ""), "ports": n,
                    "established": info.get("est", 0), "bound": info.get("bound", 0)})
    return res


def has_runaway_chain(culprits_list: Iterable[dict], threshold: int = RUNAWAY_CULPRIT_PORTS) -> bool:
    """True when a single chain xray holds at least `threshold` dynamic-range rows (a storm even below ACT_PCT)."""
    for c in culprits_list or ():
        role = str(c.get("role") or "")
        if role.startswith("chain-") and int(c.get("ports") or 0) >= threshold:
            return True
    return False


class RateLimiter:
    """At most once in `every` seconds per key."""

    def __init__(self, every: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.every = float(every)
        self.clock = clock
        self._last: dict[Any, float] = {}

    def ready(self, key: Any = None) -> bool:
        t = self._last.get(key)
        return t is None or self.clock() - t >= self.every

    def hit(self, key: Any = None) -> bool:
        """True (and the time noted) when allowed now."""
        if not self.ready(key):
            return False
        self._last[key] = self.clock()
        return True


# ---- Windows ---------------------------------------------------------------------------------------------------
class MIB_TCPROW_OWNER_PID(ctypes.Structure):
    _fields_ = [("dwState", wintypes.DWORD), ("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD),
                ("dwOwningPid", wintypes.DWORD)]


class MIB_TCP6ROW_OWNER_PID(ctypes.Structure):
    _fields_ = [("ucLocalAddr", ctypes.c_ubyte * 16), ("dwLocalScopeId", wintypes.DWORD),
                ("dwLocalPort", wintypes.DWORD), ("ucRemoteAddr", ctypes.c_ubyte * 16),
                ("dwRemoteScopeId", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD),
                ("dwState", wintypes.DWORD), ("dwOwningPid", wintypes.DWORD)]


class MIB_TCPROW(ctypes.Structure):
    _fields_ = [("dwState", wintypes.DWORD), ("dwLocalAddr", wintypes.DWORD), ("dwLocalPort", wintypes.DWORD),
                ("dwRemoteAddr", wintypes.DWORD), ("dwRemotePort", wintypes.DWORD)]


def _port(dw: int) -> int:
    return socket.ntohs(dw & 0xFFFF)


def _iphlp():
    return ctypes.WinDLL("iphlpapi.dll")


def _table(af: int, row_t) -> list:
    fn = _iphlp().GetExtendedTcpTable
    fn.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL, wintypes.ULONG, ctypes.c_int,
                   wintypes.ULONG]
    fn.restype = wintypes.DWORD
    size = wintypes.DWORD(0)
    fn(None, ctypes.byref(size), False, af, TCP_TABLE_OWNER_PID_ALL, 0)
    for _ in range(5):
        buf = ctypes.create_string_buffer(size.value + 64 * ctypes.sizeof(row_t))
        size = wintypes.DWORD(ctypes.sizeof(buf))
        rc = fn(buf, ctypes.byref(size), False, af, TCP_TABLE_OWNER_PID_ALL, 0)
        if rc == 0:
            n = ctypes.cast(buf, ctypes.POINTER(wintypes.DWORD))[0]
            off = ctypes.sizeof(wintypes.DWORD)
            if ctypes.alignment(row_t) > off:
                off = ctypes.alignment(row_t)
            arr = (row_t * n).from_buffer_copy(buf, off) if n else []
            return list(arr)
        if rc != ERROR_INSUFFICIENT_BUFFER:
            raise OSError(rc, f"GetExtendedTcpTable af={af}: {rc}")
    raise OSError(ERROR_INSUFFICIENT_BUFFER, "GetExtendedTcpTable: the table keeps growing")


def read_tcp_table() -> list[Conn]:
    """The IPv4 + IPv6 TCP table (read only)."""
    out: list[Conn] = []
    for r in _table(AF_INET, MIB_TCPROW_OWNER_PID):
        out.append(Conn(4, r.dwState, socket.inet_ntoa(r.dwLocalAddr.to_bytes(4, "little")), _port(r.dwLocalPort),
                        socket.inet_ntoa(r.dwRemoteAddr.to_bytes(4, "little")), _port(r.dwRemotePort),
                        r.dwOwningPid))
    for r in _table(AF_INET6, MIB_TCP6ROW_OWNER_PID):
        out.append(Conn(6, r.dwState, socket.inet_ntop(socket.AF_INET6, bytes(r.ucLocalAddr)),
                        _port(r.dwLocalPort), socket.inet_ntop(socket.AF_INET6, bytes(r.ucRemoteAddr)),
                        _port(r.dwRemotePort), r.dwOwningPid))
    return out


def set_tcp_delete(c: Conn) -> int:
    """SetTcpEntry(DELETE_TCB) of one IPv4 row -> the Win32 code (0 = closed)."""
    if c.family != 4:
        return 50  # ERROR_NOT_SUPPORTED
    row = MIB_TCPROW(DELETE_TCB, int.from_bytes(socket.inet_aton(c.laddr), "little"), socket.htons(c.lport),
                     int.from_bytes(socket.inet_aton(c.raddr), "little"), socket.htons(c.rport))
    fn = _iphlp().SetTcpEntry
    fn.argtypes = [ctypes.POINTER(MIB_TCPROW)]
    fn.restype = wintypes.DWORD
    return int(fn(ctypes.byref(row)))


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def exe_path(pid: int) -> str:
    """The full image path of `pid` ("" when it cannot be opened)."""
    if pid <= 4:
        return ""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    h = k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wintypes.DWORD(len(buf))
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                   ctypes.POINTER(wintypes.DWORD)]
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value
        return ""
    finally:
        k32.CloseHandle(h)


def _no_window() -> dict:
    if sys.platform != "win32":
        return {}
    return {"creationflags": 0x08000000 | 0x00004000}    # CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS


def read_dynamic_range() -> tuple[int, int]:
    try:
        out = subprocess.run(["netsh", "int", "ipv4", "show", "dynamicport", "tcp"], capture_output=True,
                             timeout=10, **_no_window())
        return parse_dynamic_range(out.stdout.decode("utf-8", "replace") if out.stdout else "")
    except Exception:  # noqa: BLE001
        return DEFAULT_RANGE


def parse_bound(text: str) -> dict[int, list]:
    """Lines "<pid> <port> <local address>" -> pid -> [(family, port)]."""
    res: dict[int, list] = defaultdict(list)
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            res[int(parts[0])].append((6 if ":" in parts[2] else 4, int(parts[1])))
    return dict(res)


def read_bound(dyn: tuple[int, int]) -> Optional[dict[int, list]]:
    """Bound sockets of the dynamic range, pid -> [(family, port)] (the slow CIM query, ~30-40 s). None on failure."""
    lo, size = dyn
    cmd = ("Get-CimInstance -Namespace root/StandardCimv2 -ClassName MSFT_NetTCPConnection -Filter 'State=100' "
           f"-Property OwningProcess,LocalPort,LocalAddress | Where-Object {{ $_.LocalPort -ge {lo} -and "
           f"$_.LocalPort -le {lo + size - 1} }} | ForEach-Object {{ [string]$_.OwningProcess + ' ' + "
           "$_.LocalPort + ' ' + $_.LocalAddress }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                             timeout=BOUND_PROBE_TIMEOUT_S, **_no_window())
    except Exception:  # noqa: BLE001
        return None
    if out.returncode != 0:
        return None
    return parse_bound((out.stdout or b"").decode("utf-8", "replace"))


def role_map(app_dir: Path) -> dict[int, str]:
    """pid -> role from the chain pid files (runtime/mods/chains/<role>/pid)."""
    res: dict[int, str] = {}
    base = Path(app_dir) / "runtime" / "mods" / "chains"
    try:
        for f in base.glob("*/pid"):
            try:
                res[int(f.read_text(encoding="ascii").strip())] = f.parent.name
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    return res


def our_process(path: str, app_dir: Path) -> Optional[dict]:
    """{"image", "xray"} when `path` is an exe of the app (inside `app_dir`) of one of OUR_IMAGES."""
    if not path:
        return None
    try:
        p = os.path.normcase(os.path.abspath(path))
        root = os.path.normcase(os.path.abspath(str(app_dir)))
    except (OSError, ValueError):
        return None
    if not (p == root or p.startswith(root.rstrip("\\/") + os.sep)):
        return None
    image = os.path.splitext(os.path.basename(p))[0]
    if not any(image == n or image.startswith(n + "-") or image.startswith(n + "_") for n in OUR_IMAGES):
        return None
    return {"image": image, "xray": image.startswith("xray")}


# ---- the guard -------------------------------------------------------------------------------------------------
class Guard:
    def __init__(self, on_pressure: Optional[Callable[[dict], Any]] = None, dry_run: bool = False,
                 interval_s: float = INTERVAL_S, log: Optional[Callable[[str], Any]] = None,
                 app_dir: Optional[Path] = None, reader: Callable[[], list] = read_tcp_table,
                 closer: Callable[[Conn], int] = set_tcp_delete, admin: Optional[bool] = None,
                 bound_probe_s: float = BOUND_PROBE_S, clock: Callable[[], float] = time.monotonic,
                 protected: Iterable[int] = PROTECTED_PORTS, read_only: bool = False,
                 file_log: bool = True, exe_of: Callable[[int], str] = None) -> None:  # type: ignore[assignment]
        self.exe_of = exe_of or exe_path
        self.read_only = bool(read_only)
        self.on_pressure = on_pressure
        self.dry_run = bool(dry_run)
        self.interval_s = float(interval_s)
        self.app_dir = Path(app_dir or APP_DIR)
        self.reader, self.closer, self.clock = reader, closer, clock
        self.admin = is_admin() if admin is None else bool(admin)
        self.denied = False                      # SetTcpEntry said "access denied": report-only from now on
        self.bound_probe_s = float(bound_probe_s)
        prot = set(protected)
        try:
            from .ipc_server import DEFAULT_IPC_PORT
            prot.add(int(DEFAULT_IPC_PORT))
        except Exception:  # noqa: BLE001
            pass
        self.protected = frozenset(prot)
        self._ext_log = log
        self._file_log = None if read_only or not file_log else _file_logger(self.app_dir)
        self._dyn: Optional[tuple[int, int]] = None
        self._first_seen: dict[tuple, float] = {}
        self._exe_cache: dict[int, str] = {}
        self._bound: Optional[dict[int, list]] = None
        self._bound_at: Optional[float] = None
        self._bound_busy = False
        self._log_rl = RateLimiter(LOG_EVERY_S, clock)
        self._act_rl = RateLimiter(ACTION_EVERY_S, clock)
        self._last_level = "ok"
        self._snap: dict = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- logging
    def log(self, msg: str) -> None:
        try:
            if self._file_log:
                self._file_log.info(msg)
        except Exception:  # noqa: BLE001
            pass
        if self._ext_log:
            try:
                self._ext_log(f"ephemeral: {msg}")
            except Exception:  # noqa: BLE001
                pass

    # -- pieces
    def dyn_range(self) -> tuple[int, int]:
        if self._dyn is None:
            self._dyn = read_dynamic_range()
        return self._dyn

    def ours(self, rows: list[Conn]) -> dict[int, dict]:
        pids = {c.pid for c in rows if c.pid > 4}
        if self._bound:
            pids |= set(self._bound)
        for gone in set(self._exe_cache) - pids:
            self._exe_cache.pop(gone, None)
        roles = role_map(self.app_dir)
        lst: dict[int, list[int]] = defaultdict(list)
        est: Counter = Counter()
        for c in rows:
            if c.state == LISTEN:
                lst[c.pid].append(c.lport)
            elif c.state == ESTABLISHED:
                est[c.pid] += 1
        res: dict[int, dict] = {}
        for pid in pids:
            if pid not in self._exe_cache:
                self._exe_cache[pid] = self.exe_of(pid)
            info = our_process(self._exe_cache[pid], self.app_dir)
            if not info:
                continue
            ports = sorted(set(lst.get(pid, [])))
            role = roles.get(pid) or (f"{info['image']} :{ports[0]}" if ports else info["image"])
            info.update(role=role, listen=ports[:8], est=est.get(pid, 0),
                        bound=len((self._bound or {}).get(pid, ())))
            res[pid] = info
        return res

    def _maybe_probe_bound(self) -> None:
        if self.bound_probe_s <= 0 or self._bound_busy:
            return
        now = self.clock()
        if self._bound_at is not None and now - self._bound_at < self.bound_probe_s:
            return
        self._bound_busy = True
        self._bound_at = now

        def run() -> None:
            try:
                b = read_bound(self.dyn_range())
                if b is not None:
                    self._bound = b
            finally:
                self._bound_busy = False
        threading.Thread(target=run, daemon=True, name="ephemeral-bound").start()

    # -- one pass
    def pass_once(self) -> dict:
        now = self.clock()
        rows = self.reader()
        seen = {c.key for c in rows}
        for k in list(self._first_seen):
            if k not in seen:
                del self._first_seen[k]
        for k in seen:
            self._first_seen.setdefault(k, now)
        ours = self.ours(rows)
        stats = classify(rows, self.dyn_range(), ours, self._bound)
        stats["culprits"] = culprits(stats, ours)
        stats["admin"] = self.admin and not self.denied
        stats["dry_run"] = self.dry_run
        stats["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        level = stats["level"]
        action: dict = {}
        if not self.read_only:
            self._log_level(stats)
            runaway = level == "warn" and has_runaway_chain(stats["culprits"])
            if (level in ("act", "critical") or runaway) and self._act_rl.hit("act"):
                action = self._act(rows, ours, stats, now)
        stats["action"] = action
        with self._lock:
            self._snap = stats
        if not self.read_only:
            self._maybe_probe_bound()
        return stats

    def _log_level(self, s: dict) -> None:
        level = s["level"]
        changed = level != self._last_level
        if changed or (level != "ok" and self._log_rl.hit(level)):
            if changed:
                self._log_rl.hit(level)
            top = ", ".join(f"{c['role'] or c['image']}#{c['pid']}={c['ports']}" for c in s["culprits"][:3])
            bound = "?" if s["bound"] is None else s["bound"]
            tw = s["by_state"].get("TIME_WAIT", 0)
            self.log(f"{level} {s['pct']}% ({s['used']}/{s['size']}; TW {tw}, bound {bound}); top: {top or '-'}")
        self._last_level = level

    def _act(self, rows: list[Conn], ours: dict, stats: dict, now: float) -> dict:
        cands = pick_candidates(rows, ours, self._first_seen, now, protected=self.protected)
        closed = failed = 0
        mode = "dry_run" if self.dry_run else ("close" if self.admin and not self.denied else "report")
        if mode == "close":
            for c in cands:
                rc = self.closer(c)
                if rc == 0:
                    closed += 1
                elif rc in (ERROR_ACCESS_DENIED, ERROR_ACCESS_DENIED_317):
                    self.denied = True
                    mode = "report"
                    self.log(f"SetTcpEntry: access denied ({rc}) - report only")
                    break
                else:
                    failed += 1
        elif mode == "dry_run" and cands:
            ex = cands[0]
            self.log(f"dry_run: would close {len(cands)} (e.g. pid {ex.pid} {ex.laddr}:{ex.lport}->:{ex.rport})")
        if closed or failed:
            self.log(f"closed {closed} loopback conns of ours (failed {failed}, candidates {len(cands)})")
        report = {"level": stats["level"], "pct": stats["pct"], "mode": mode, "candidates": len(cands),
                  "closed": closed, "failed": failed, "culprits": stats["culprits"],
                  "time_wait": stats["by_state"].get("TIME_WAIT", 0), "admin": self.admin and not self.denied}
        if self.on_pressure is not None and (
            mode != "close" or stats["level"] == "critical" or has_runaway_chain(stats["culprits"])
        ):
            try:
                self.on_pressure(report)
            except Exception as e:  # noqa: BLE001
                self.log(f"on_pressure: {type(e).__name__}: {e}")
        return report

    # -- thread
    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._snap)

    def next_pause(self) -> float:
        lvl = self._snap.get("level", "ok") if self._snap else "ok"
        return min(self.interval_s, FAST_INTERVAL_S) if lvl != "ok" else self.interval_s

    def run(self) -> None:
        self.log(f"start (interval {self.interval_s:g}s, admin {self.admin}, dry_run {self.dry_run}, "
                 f"range {self.dyn_range()[0]}+{self.dyn_range()[1]})")
        while not self._stop.is_set():
            try:
                self.pass_once()
            except Exception as e:  # noqa: BLE001 - the guard never dies
                self.log(f"pass: {type(e).__name__}: {e}")
            self._stop.wait(self.next_pause())
        self.log("stop")

    def start(self) -> threading.Thread:
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self.run, daemon=True, name="ephemeral-guard")
            self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()


def _file_logger(app_dir: Path) -> Optional[logging.Logger]:
    lg = logging.getLogger("vless2socks.ephemeral_guard")
    if lg.handlers:
        return lg
    try:
        d = Path(app_dir) / "logs"
        d.mkdir(parents=True, exist_ok=True)
        h = logging.handlers.RotatingFileHandler(d / "ephemeral_guard.log", maxBytes=512 * 1024, backupCount=2,
                                                 encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        lg.addHandler(h)
        lg.setLevel(logging.INFO)
        lg.propagate = False
        return lg
    except OSError:
        return None


# ---- module API ------------------------------------------------------------------------------------------------
_guard: Optional[Guard] = None
_guard_lock = threading.Lock()


def start(on_pressure: Optional[Callable[[dict], Any]] = None, dry_run: bool = False, interval_s: float = INTERVAL_S,
          log: Optional[Callable[[str], Any]] = None, bound_probe_s: float = BOUND_PROBE_S) -> threading.Thread:
    """Start the guard (one per process; a second call returns the running thread)."""
    global _guard
    with _guard_lock:
        if _guard is None or _guard._thread is None or not _guard._thread.is_alive():
            _guard = Guard(on_pressure=on_pressure, dry_run=dry_run, interval_s=interval_s, log=log,
                           bound_probe_s=bound_probe_s)
        return _guard.start()


def stop() -> None:
    with _guard_lock:
        if _guard is not None:
            _guard.stop()


def snapshot() -> dict:
    """The last pass of the running guard; a one-off read-only pass when none runs."""
    g = _guard
    if g is not None and g.snapshot():
        return g.snapshot()
    return Guard(bound_probe_s=0, read_only=True, log=None, admin=False).pass_once()
