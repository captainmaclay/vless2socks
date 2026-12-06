"""Seamless local SOCKS5 TCP+UDP failover multiplexer for PrivateAWG hops.

Why this exists:
  PrivateAWG runs a private mihomo process whose WireGuard/AmneziaWG engine holds ONE
  long-lived SOCKS5 UDP ASSOCIATE session to its dialer-proxy (`bridge-hop`).
  When hop 1 has multiple parallel entries (e.g. 3xVLESS -> AWG, 3xAWG -> AWG, 2xAWG -> 2xAWG)
  and the active entry dies (hard TCP/UDP disconnect OR silent ISP/DPI blackhole), xray's
  `bridge-in` inbound does NOT close mihomo's already-open UDP ASSOCIATE session, so WireGuard
  packets keep going into the dead outbound forever until the entire chain is restarted.

How UdpBridgeMux solves this transparently (zero restart of mihomo or xray):
  - Accepts mihomo's single long-lived SOCKS5 UDP ASSOCIATE on 127.0.0.1:<listen_port>.
  - Maintains an internal upstream UDP ASSOCIATE to the highest-priority live entry port
    from `upstreams` (e.g. [port_primary, port_reserve_1, port_reserve_2]).
  - Enforces `allowed_dests` (SYSTEM_PROFILE_SPEC 15.7): only packets addressed to the AWG
    server's host/IP:port are forwarded; everything else is dropped (fail-closed).
  - Hard failure (upstream TCP control EOF / RST / ECONNREFUSED / UDP send error):
    immediately closes the dead upstream association, opens a new one on the next healthy
    entry (~0.05-0.3s), and immediately replays the most recent WireGuard packet.
  - Silent blackhole (ISP/DPI freeze: >=2 outgoing UDP packets with 0 replies for
    `blackhole_timeout_s`, default 2.5s):
    marks the active entry degraded for `bad_cooldown_s`, switches to the next entry, and
    replays the latest WireGuard packet (~2.5-3.0s).
  - Make-before-break failback:
    while riding a backup entry (idx > 0), periodically probes higher-priority entries whose
    cooldown expired via a lightweight non-blocking SOCKS5 HTTP /generate_204 check; once a
    higher-priority entry is healthy again, opens its UDP ASSOCIATE first and atomically
    swaps it in (0 ms gap). If the recovered entry turns out to blackhole UDP, its cooldown
    is extended to prevent ping-pong.
"""

from __future__ import annotations

import errno
import ipaddress
import select
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .logging_setup import get_logger

__all__ = [
    "UdpBridgeMux",
    "parse_socks5_udp_dest",
    "UDP_SOCKET_BUF_BYTES",
    "MAX_BATCH_PACKETS",
]

log = get_logger("udp_bridge_mux")

DEFAULT_BLACKHOLE_TIMEOUT_S = 6.0
DEFAULT_BLACKHOLE_MAX_TIMEOUT_S = 30.0
DEFAULT_BLACKHOLE_MIN_TX = 6
DEFAULT_BAD_COOLDOWN_S = 30.0
DEFAULT_MAX_BAD_COOLDOWN_S = 300.0
DEFAULT_FAILBACK_BACKOFF_BASE = 2.5
DEFAULT_FAILBACK_INTERVAL_S = 10.0
DEFAULT_FAILBACK_PROBE_TIMEOUT_S = 2.5
DEFAULT_CONNECT_TIMEOUT_S = 2.0
DEFAULT_ALL_DEAD_RETRY_S = 0.35
DEFAULT_REPLAY_MAX_AGE_S = 2.0
UDP_SOCKET_BUF_BYTES = 4 * 1024 * 1024
MAX_BATCH_PACKETS = 64
_ERR_LOG_INTERVAL_S = 5.0

_WOULDBLOCK_ERRNOS = {
    errno.EAGAIN,
    errno.EWOULDBLOCK,
    10035,  # WSAEWOULDBLOCK on Windows
}
_TRANSIENT_UPSTREAM_UDP_ERRNOS = {
    errno.EMSGSIZE,
    errno.ENOBUFS,
    10040,  # WSAEMSGSIZE on Windows
    10055,  # WSAENOBUFS on Windows
}
_FATAL_SOCKET_ERRNOS = {
    errno.EBADF,
    getattr(errno, "ENOTSOCK", 10038),
    10038,  # WSAENOTSOCK on Windows
}


def _configure_udp_socket(sock: socket.socket) -> None:
    """Configure a local UDP relay socket for high-throughput WireGuard bursts on Windows/POSIX."""
    if sys.platform == "win32" and hasattr(socket, "SIO_UDP_CONNRESET"):
        try:
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        except (OSError, ValueError):
            pass
    for opt in (socket.SO_RCVBUF, socket.SO_SNDBUF):
        try:
            sock.setsockopt(socket.SOL_SOCKET, opt, UDP_SOCKET_BUF_BYTES)
        except OSError:
            pass
    try:
        sock.setblocking(False)
    except OSError:
        pass


def _is_wouldblock(exc: OSError) -> bool:
    if isinstance(exc, (BlockingIOError, InterruptedError)):
        return True
    err = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    return err in _WOULDBLOCK_ERRNOS or err == errno.EINTR


def _is_fatal_udp_sock_error(exc: OSError, sock: socket.socket, stopped: bool) -> bool:
    if stopped or sock.fileno() < 0:
        return True
    err = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    return err in _FATAL_SOCKET_ERRNOS


def _is_transient_upstream_udp_error(exc: OSError) -> bool:
    err = getattr(exc, "winerror", None) or getattr(exc, "errno", None)
    return err in _TRANSIENT_UPSTREAM_UDP_ERRNOS


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("eof")
        buf.extend(chunk)
    return bytes(buf)


def _read_socks5_req(sock: socket.socket) -> tuple[int, str, int, bytes]:
    hdr = _recv_exact(sock, 4)
    ver, cmd, _rsv, atyp = hdr
    if ver != 5:
        raise ValueError(f"bad socks5 version {ver}")
    if atyp == 1:
        raw_addr = _recv_exact(sock, 4)
        host = socket.inet_ntoa(raw_addr)
    elif atyp == 3:
        ln = _recv_exact(sock, 1)
        dom = _recv_exact(sock, ln[0])
        raw_addr = ln + dom
        host = dom.decode("utf-8", errors="replace").lower()
    elif atyp == 4:
        raw_addr = _recv_exact(sock, 16)
        host = socket.inet_ntop(socket.AF_INET6, raw_addr).lower()
    else:
        raise ValueError(f"bad socks5 atyp {atyp}")
    raw_port = _recv_exact(sock, 2)
    port = struct.unpack("!H", raw_port)[0]
    return cmd, host, port, hdr + raw_addr + raw_port


def _read_socks5_reply(sock: socket.socket) -> tuple[int, str, int, bytes]:
    hdr = _recv_exact(sock, 4)
    ver, rep, _rsv, atyp = hdr
    if ver != 5:
        raise ValueError(f"bad socks5 reply version {ver}")
    if atyp == 1:
        raw_addr = _recv_exact(sock, 4)
        ip = socket.inet_ntoa(raw_addr)
    elif atyp == 3:
        ln = _recv_exact(sock, 1)
        dom = _recv_exact(sock, ln[0])
        raw_addr = ln + dom
        ip = dom.decode("utf-8", errors="replace")
    elif atyp == 4:
        raw_addr = _recv_exact(sock, 16)
        ip = socket.inet_ntop(socket.AF_INET6, raw_addr)
    else:
        raise ValueError(f"bad socks5 reply atyp {atyp}")
    raw_port = _recv_exact(sock, 2)
    port = struct.unpack("!H", raw_port)[0]
    return rep, ip, port, hdr + raw_addr + raw_port


def parse_socks5_udp_dest(pkt: bytes) -> Optional[tuple[str, int]]:
    """Extract (host_or_ip_lower, port) from a SOCKS5 UDP datagram header. None if malformed/fragmented."""
    if len(pkt) < 10:
        return None
    if pkt[0] != 0 or pkt[1] != 0 or pkt[2] != 0:
        return None
    atyp = pkt[3]
    if atyp == 1:
        if len(pkt) < 10:
            return None
        host = socket.inet_ntoa(pkt[4:8])
        port = struct.unpack("!H", pkt[8:10])[0]
        return host, port
    if atyp == 3:
        dlen = pkt[4]
        if len(pkt) < 7 + dlen:
            return None
        host = pkt[5 : 5 + dlen].decode("utf-8", errors="replace").lower()
        port = struct.unpack("!H", pkt[5 + dlen : 7 + dlen])[0]
        return host, port
    if atyp == 4:
        if len(pkt) < 22:
            return None
        host = socket.inet_ntop(socket.AF_INET6, pkt[4:20]).lower()
        port = struct.unpack("!H", pkt[20:22])[0]
        return host, port
    return None


def _default_http_probe(port: int, timeout: float = DEFAULT_FAILBACK_PROBE_TIMEOUT_S) -> bool:
    """Lightweight SOCKS5 HTTP GET /generate_204 check on a local upstream port."""
    sock: Optional[socket.socket] = None
    try:
        sock = socket.create_connection(("127.0.0.1", int(port)), timeout=timeout)
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if _recv_exact(sock, 2) != b"\x05\x00":
            return False
        host = b"www.gstatic.com"
        req = b"\x05\x01\x00\x03" + bytes([len(host)]) + host + struct.pack("!H", 80)
        sock.sendall(req)
        rep, _ip, _p, _raw = _read_socks5_reply(sock)
        if rep != 0:
            return False
        sock.sendall(b"GET /generate_204 HTTP/1.1\r\nHost: www.gstatic.com\r\nConnection: close\r\n\r\n")
        resp = sock.recv(256)
        return b" 204 " in resp or b" 200 " in resp
    except Exception:
        return False
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def _close_quiet(sock: Optional[socket.socket]) -> None:
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


@dataclass
class _UpstreamAssoc:
    idx: int
    port: int
    tcp_sock: socket.socket
    udp_sock: socket.socket
    udp_addr: tuple[str, int]
    opened_at: float
    from_failback: bool = False

    def close(self) -> None:
        _close_quiet(self.tcp_sock)
        _close_quiet(self.udp_sock)


class UdpBridgeMux:
    """Local SOCKS5 TCP+UDP failover bridge for PrivateAWG over multiple upstream SOCKS5 ports."""

    def __init__(
        self,
        upstreams: list[int],
        *,
        allowed_dests: Optional[list[tuple[str, int]]] = None,
        listen_port: int = 0,
        name: str = "awg-mux",
        blackhole_timeout_s: float = DEFAULT_BLACKHOLE_TIMEOUT_S,
        blackhole_max_timeout_s: float = DEFAULT_BLACKHOLE_MAX_TIMEOUT_S,
        blackhole_min_tx: int = DEFAULT_BLACKHOLE_MIN_TX,
        bad_cooldown_s: float = DEFAULT_BAD_COOLDOWN_S,
        max_bad_cooldown_s: Optional[float] = None,
        failback_interval_s: float = DEFAULT_FAILBACK_INTERVAL_S,
        failback_probe: Optional[Callable[[int, float], bool]] = None,
        connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
        clock: Callable[[], float] = time.monotonic,
        on_switch: Optional[Callable[[int, int, str], None]] = None,
    ) -> None:
        cleaned: list[int] = []
        for p in upstreams or []:
            try:
                ip = int(p)
            except (TypeError, ValueError):
                continue
            if 1 <= ip <= 65535 and ip not in cleaned:
                cleaned.append(ip)
        if not cleaned:
            raise ValueError("UdpBridgeMux requires at least one valid upstream port")
        self.upstreams: list[int] = cleaned
        self.name = str(name or "awg-mux")
        self._requested_port = int(listen_port or 0)
        self.listen_port: int = 0

        self.blackhole_timeout_s = max(0.3, float(blackhole_timeout_s))
        self.blackhole_max_timeout_s = max(self.blackhole_timeout_s, float(blackhole_max_timeout_s))
        self.blackhole_min_tx = max(1, int(blackhole_min_tx))
        self.bad_cooldown_s = max(0.05, float(bad_cooldown_s))
        if max_bad_cooldown_s is None:
            self.max_bad_cooldown_s = max(self.bad_cooldown_s, DEFAULT_MAX_BAD_COOLDOWN_S)
        else:
            self.max_bad_cooldown_s = max(self.bad_cooldown_s, float(max_bad_cooldown_s))
        self.failback_interval_s = max(0.5, float(failback_interval_s))
        self._failback_probe = failback_probe or _default_http_probe
        self.connect_timeout_s = max(0.2, float(connect_timeout_s))
        self._clock = clock
        self._on_switch = on_switch

        # SYSTEM_PROFILE_SPEC 15.7 allowlist: None means unrestricted (tests only), non-None is fail-closed
        self._allowed: Optional[set[tuple[str, int]]] = None
        if allowed_dests is not None:
            allow: set[tuple[str, int]] = set()
            for host, port in allowed_dests:
                h = str(host or "").strip().strip("[]").lower()
                try:
                    p = int(port)
                except (TypeError, ValueError):
                    continue
                if h and 1 <= p <= 65535:
                    try:
                        h = str(ipaddress.ip_address(h)).lower()
                    except ValueError:
                        pass
                    allow.add((h, p))
            self._allowed = allow

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._srv: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None
        self._active_socks: set[socket.socket] = set()

        # Shared telemetry & cooldown state
        self._active_idx: int = 0
        self._bad_until: dict[int, float] = {}
        self._failback_strikes: dict[int, int] = {}
        self._switches: int = 0
        self._failbacks: int = 0
        self._udp_tx: int = 0
        self._udp_rx: int = 0
        self._udp_blocked: int = 0
        self._last_switch_reason: str = ""
        self._consec_blackhole_switches: int = 0

    def effective_blackhole_timeout_s(self) -> float:
        """Effective blackhole timeout: fast base timeout during the first cycle through upstreams,
        then exponential backoff (`base * 2**cycle`, capped at `blackhole_max_timeout_s`) when full
        cycles across all upstreams produce zero reply packets."""
        with self._lock:
            n = max(1, len(self.upstreams))
            cycle = self._consec_blackhole_switches // n
        if cycle <= 0:
            return self.blackhole_timeout_s
        exp = min(cycle, 20)
        return min(self.blackhole_max_timeout_s, self.blackhole_timeout_s * (2 ** exp))

    def reset_blackhole_backoff(self) -> None:
        """Reset consecutive blackhole switch counter so the next failover uses the fast base timeout."""
        with self._lock:
            self._consec_blackhole_switches = 0

    def update_upstreams(self, upstreams: list[int]) -> list[int]:
        """Replace the upstream port list and reset cooldown / blackhole backoff state."""
        cleaned: list[int] = []
        for p in upstreams or []:
            try:
                ip = int(p)
            except (TypeError, ValueError):
                continue
            if 1 <= ip <= 65535 and ip not in cleaned:
                cleaned.append(ip)
        if not cleaned:
            raise ValueError("UdpBridgeMux requires at least one valid upstream port")
        with self._lock:
            self.upstreams = cleaned
            self._active_idx = 0
            self._bad_until.clear()
            self._failback_strikes.clear()
            self._consec_blackhole_switches = 0
        return list(cleaned)

    @property
    def active_index(self) -> int:
        with self._lock:
            return self._active_idx

    @property
    def active_port(self) -> int:
        with self._lock:
            idx = self._active_idx
        return self.upstreams[idx] if 0 <= idx < len(self.upstreams) else self.upstreams[0]

    def stats(self) -> dict:
        with self._lock:
            idx = self._active_idx
            n = max(1, len(self.upstreams))
            consec = self._consec_blackhole_switches
            cycle = consec // n
            eff_bh = (
                self.blackhole_timeout_s
                if cycle <= 0
                else min(self.blackhole_max_timeout_s, self.blackhole_timeout_s * (2 ** min(cycle, 20)))
            )
            return {
                "listen_port": self.listen_port,
                "upstreams": list(self.upstreams),
                "active_idx": idx,
                "active_port": self.upstreams[idx] if 0 <= idx < len(self.upstreams) else 0,
                "switches": self._switches,
                "failbacks": self._failbacks,
                "udp_tx": self._udp_tx,
                "udp_rx": self._udp_rx,
                "udp_blocked": self._udp_blocked,
                "last_switch_reason": self._last_switch_reason,
                "consec_blackhole_switches": consec,
                "effective_blackhole_timeout_s": eff_bh,
                "failback_strikes": dict(self._failback_strikes),
            }

    def running(self) -> bool:
        return self._srv is not None and not self._stop.is_set()

    def start(self) -> int:
        if self._srv is not None:
            return self.listen_port
        self._stop.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", self._requested_port))
        srv.listen(64)
        srv.settimeout(0.25)
        self.listen_port = int(srv.getsockname()[1])
        self._srv = srv
        self._thread = threading.Thread(target=self._accept_loop, daemon=True, name=f"udp-mux-{self.name}")
        self._thread.start()
        return self.listen_port

    def stop(self) -> None:
        self._stop.set()
        srv, self._srv = self._srv, None
        _close_quiet(srv)
        with self._lock:
            socks = list(self._active_socks)
            self._active_socks.clear()
        for s in socks:
            _close_quiet(s)
        t, self._thread = self._thread, None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.0)

    def _dest_allowed(self, host: str, port: int) -> bool:
        if self._allowed is None:
            return True
        h = str(host or "").strip().strip("[]").lower()
        try:
            h = str(ipaddress.ip_address(h)).lower()
        except ValueError:
            pass
        return (h, int(port)) in self._allowed

    def _track(self, s: socket.socket) -> None:
        with self._lock:
            self._active_socks.add(s)

    def _untrack(self, s: socket.socket) -> None:
        with self._lock:
            self._active_socks.discard(s)

    def _mark_bad(self, idx: int, multiplier: float = 1.0) -> None:
        dur = min(self.max_bad_cooldown_s, self.bad_cooldown_s * max(1.0, float(multiplier)))
        until = self._clock() + dur
        with self._lock:
            self._bad_until[idx] = max(self._bad_until.get(idx, 0.0), until)

    def _candidate_order(self, exclude_idx: Optional[int] = None) -> list[int]:
        now = self._clock()
        with self._lock:
            bad_snap = dict(self._bad_until)
        n = len(self.upstreams)
        healthy = [i for i in range(n) if i != exclude_idx and now >= bad_snap.get(i, 0.0)]
        cooled = sorted(
            (i for i in range(n) if i != exclude_idx and now < bad_snap.get(i, 0.0)),
            key=lambda i: (bad_snap.get(i, 0.0), i),
        )
        order = healthy + cooled
        if exclude_idx is not None and 0 <= exclude_idx < n:
            order.append(exclude_idx)
        return order

    def _open_upstream_udp(self, idx: int, *, from_failback: bool = False) -> Optional[_UpstreamAssoc]:
        port = self.upstreams[idx]
        tcp_sock: Optional[socket.socket] = None
        udp_sock: Optional[socket.socket] = None
        try:
            tcp_sock = socket.create_connection(("127.0.0.1", port), timeout=self.connect_timeout_s)
            tcp_sock.settimeout(self.connect_timeout_s)
            tcp_sock.sendall(b"\x05\x01\x00")
            if _recv_exact(tcp_sock, 2) != b"\x05\x00":
                raise OSError("socks5 greet failed")
            tcp_sock.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
            rep, up_ip, up_port, _raw = _read_socks5_reply(tcp_sock)
            if rep != 0 or not (1 <= up_port <= 65535):
                raise OSError(f"socks5 udp associate rep={rep}")
            if up_ip in ("0.0.0.0", "::", ""):
                up_ip = "127.0.0.1"
            tcp_sock.settimeout(None)
            udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp_sock.bind(("127.0.0.1", 0))
            _configure_udp_socket(udp_sock)
            self._track(tcp_sock)
            self._track(udp_sock)
            return _UpstreamAssoc(
                idx=idx,
                port=port,
                tcp_sock=tcp_sock,
                udp_sock=udp_sock,
                udp_addr=(up_ip, up_port),
                opened_at=self._clock(),
                from_failback=from_failback,
            )
        except Exception:
            _close_quiet(tcp_sock)
            _close_quiet(udp_sock)
            return None

    def _close_assoc(self, assoc: Optional[_UpstreamAssoc]) -> None:
        if assoc is None:
            return
        self._untrack(assoc.tcp_sock)
        self._untrack(assoc.udp_sock)
        assoc.close()

    def _pick_and_open_udp(self, exclude_idx: Optional[int] = None) -> Optional[_UpstreamAssoc]:
        for idx in self._candidate_order(exclude_idx=exclude_idx):
            if self._stop.is_set():
                return None
            assoc = self._open_upstream_udp(idx)
            if assoc is not None:
                return assoc
            self._mark_bad(idx)
        return None

    def _note_switch(self, old_port: int, new_idx: int, reason: str, *, is_failback: bool = False) -> None:
        new_port = self.upstreams[new_idx]
        with self._lock:
            self._active_idx = new_idx
            self._last_switch_reason = reason
            if old_port and old_port != new_port:
                if is_failback:
                    self._failbacks += 1
                else:
                    self._switches += 1
        if old_port and old_port != new_port:
            kind = "failback" if is_failback else "failover"
            log.info("%s: UDP %s :%d -> :%d (%s)", self.name, kind, old_port, new_port, reason)
            if self._on_switch is not None:
                try:
                    self._on_switch(old_port, new_port, reason)
                except Exception:
                    pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            srv = self._srv
            if srv is None:
                break
            try:
                cli, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    break
                time.sleep(0.05)
                continue
            threading.Thread(
                target=self._handle_client, args=(cli,), daemon=True, name=f"udp-mux-cli-{self.name}"
            ).start()

    def _handle_client(self, cli: socket.socket) -> None:
        self._track(cli)
        try:
            cli.settimeout(5.0)
            hdr = _recv_exact(cli, 2)
            if hdr[0] != 5:
                return
            _methods = _recv_exact(cli, hdr[1])
            cli.sendall(b"\x05\x00")
            cmd, host, port, raw_req = _read_socks5_req(cli)
            if cmd == 1:
                self._handle_tcp_connect(cli, host, port, raw_req)
            elif cmd == 3:
                self._handle_udp_associate(cli)
            else:
                cli.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
        except Exception:
            pass
        finally:
            self._untrack(cli)
            _close_quiet(cli)

    def _handle_tcp_connect(self, cli: socket.socket, host: str, port: int, raw_req: bytes) -> None:
        if not self._dest_allowed(host, port):
            cli.sendall(b"\x05\x02\x00\x01\x00\x00\x00\x00\x00\x00")
            return
        up: Optional[socket.socket] = None
        for idx in self._candidate_order():
            if self._stop.is_set():
                return
            uport = self.upstreams[idx]
            cand: Optional[socket.socket] = None
            try:
                cand = socket.create_connection(("127.0.0.1", uport), timeout=self.connect_timeout_s)
                cand.settimeout(5.0)
                cand.sendall(b"\x05\x01\x00")
                if _recv_exact(cand, 2) != b"\x05\x00":
                    raise OSError("greet")
                cand.sendall(raw_req)
                rep, _ip, _p, raw_rep = _read_socks5_reply(cand)
                if rep != 0:
                    raise OSError(f"rep={rep}")
                cli.sendall(raw_rep)
                up = cand
                break
            except Exception:
                _close_quiet(cand)
                self._mark_bad(idx)
        if up is None:
            cli.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
            return
        self._track(up)
        try:
            cli.settimeout(None)
            up.settimeout(None)
            socks = [cli, up]
            while not self._stop.is_set():
                r, _, _ = select.select(socks, [], [], 0.25)
                for s in r:
                    data = s.recv(16384)
                    if not data:
                        return
                    dst = up if s is cli else cli
                    dst.sendall(data)
        except OSError:
            pass
        finally:
            self._untrack(up)
            _close_quiet(up)

    def _handle_udp_associate(self, cli_tcp: socket.socket) -> None:
        udp_cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp_cli.bind(("127.0.0.1", 0))
        _configure_udp_socket(udp_cli)
        my_udp_port = udp_cli.getsockname()[1]
        self._track(udp_cli)
        cur: Optional[_UpstreamAssoc] = None
        last_err_log_at: float = 0.0

        def _log_transient(where: str, exc: BaseException) -> None:
            nonlocal last_err_log_at
            now_l = self._clock()
            if (now_l - last_err_log_at) >= _ERR_LOG_INTERVAL_S:
                last_err_log_at = now_l
                log.debug("%s: transient UDP %s error ignored: %s", self.name, where, exc)

        try:
            cur = self._pick_and_open_udp()
            if cur is not None:
                self._note_switch(0, cur.idx, "initial")

            cli_tcp.settimeout(None)
            reply = b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", my_udp_port)
            cli_tcp.sendall(reply)

            client_addr: Optional[tuple[str, int]] = None
            unanswered_since: Optional[float] = None
            tx_since_rx: int = 0
            last_tx_at: float = 0.0
            last_tx_pkt: Optional[bytes] = None
            last_retry_at: float = 0.0

            # Non-blocking background failback state (make-before-break)
            fb_lock = threading.Lock()
            fb_ready_idx: Optional[int] = None
            fb_probing: bool = False
            last_fb_check: float = self._clock()

            def _launch_failback_probe(cur_idx: int) -> None:
                nonlocal fb_probing, fb_ready_idx
                now_p = self._clock()
                with self._lock:
                    bad_snap = dict(self._bad_until)
                targets = [i for i in range(cur_idx) if now_p >= bad_snap.get(i, 0.0)]
                if not targets:
                    return
                with fb_lock:
                    if fb_probing:
                        return
                    fb_probing = True

                def _worker() -> None:
                    nonlocal fb_probing, fb_ready_idx
                    found: Optional[int] = None
                    try:
                        for cand_idx in targets:
                            if self._stop.is_set():
                                break
                            if self._failback_probe(self.upstreams[cand_idx], DEFAULT_FAILBACK_PROBE_TIMEOUT_S):
                                found = cand_idx
                                break
                            self._mark_bad(cand_idx)
                    finally:
                        with fb_lock:
                            if found is not None:
                                fb_ready_idx = found
                            fb_probing = False

                threading.Thread(target=_worker, daemon=True, name=f"udp-mux-fb-{self.name}").start()

            def _switch_upstream(reason: str, *, cooldown_mult: float = 1.0) -> None:
                nonlocal cur, unanswered_since, tx_since_rx, last_fb_check
                old = cur
                old_idx = old.idx if old is not None else None
                old_port = old.port if old is not None else 0
                if old is not None:
                    # Exponential penalty when a failed-back upstream blackholes/dies shortly after failback
                    grace_s = max(self.blackhole_timeout_s * 4.0, self.bad_cooldown_s)
                    if old.from_failback and (self._clock() - old.opened_at) < grace_s:
                        with self._lock:
                            strikes = self._failback_strikes.get(old.idx, 0) + 1
                            self._failback_strikes[old.idx] = strikes
                        cooldown_mult = max(cooldown_mult, DEFAULT_FAILBACK_BACKOFF_BASE ** min(strikes, 12))
                    self._mark_bad(old.idx, multiplier=cooldown_mult)
                    self._close_assoc(old)
                    cur = None
                unanswered_since = None
                tx_since_rx = 0
                new_assoc = self._pick_and_open_udp(exclude_idx=old_idx)
                if new_assoc is not None:
                    cur = new_assoc
                    last_fb_check = self._clock()
                    self._note_switch(old_port, cur.idx, reason, is_failback=False)
                    # Replay the latest WireGuard packet immediately so roaming happens in 1 RTT
                    if last_tx_pkt is not None and (self._clock() - last_tx_at) <= DEFAULT_REPLAY_MAX_AGE_S:
                        try:
                            cur.udp_sock.sendto(last_tx_pkt, cur.udp_addr)
                            with self._lock:
                                self._udp_tx += 1
                            unanswered_since = self._clock()
                            tx_since_rx = 1
                        except OSError:
                            pass

            while not self._stop.is_set():
                # 1. Check if background failback probe found a live higher-priority upstream (make-before-break)
                if cur is not None and cur.idx > 0:
                    fb_idx: Optional[int] = None
                    with fb_lock:
                        if fb_ready_idx is not None:
                            fb_idx = fb_ready_idx
                            fb_ready_idx = None
                    if fb_idx is not None and fb_idx < cur.idx:
                        new_assoc = self._open_upstream_udp(fb_idx, from_failback=True)
                        if new_assoc is not None:
                            old_port = cur.port
                            self._close_assoc(cur)
                            cur = new_assoc
                            unanswered_since = None
                            tx_since_rx = 0
                            last_fb_check = self._clock()
                            self._note_switch(old_port, cur.idx, "primary recovered", is_failback=True)
                        else:
                            self._mark_bad(fb_idx)

                socks = [cli_tcp, udp_cli]
                if cur is not None:
                    socks.append(cur.tcp_sock)
                    socks.append(cur.udp_sock)

                try:
                    r, _, _ = select.select(socks, [], [], 0.2)
                except (OSError, ValueError):
                    if cur is not None:
                        _switch_upstream("select error")
                        continue
                    break

                now = self._clock()
                switched_this_tick = False

                for s in r:
                    if s is cli_tcp:
                        try:
                            data = cli_tcp.recv(1024)
                        except OSError as exc:
                            if _is_wouldblock(exc):
                                continue
                            return
                        if not data:
                            return
                    elif cur is not None and s is cur.tcp_sock:
                        try:
                            data = cur.tcp_sock.recv(1024)
                        except OSError as exc:
                            if _is_wouldblock(exc):
                                continue
                            data = b""
                        if not data:
                            _switch_upstream("upstream eof")
                            switched_this_tick = True
                            break
                    elif s is udp_cli:
                        batch_tx = 0
                        batch_blocked = 0
                        eff_bh_tx: Optional[float] = None
                        for _ in range(MAX_BATCH_PACKETS):
                            try:
                                pkt, addr = udp_cli.recvfrom(65535)
                            except OSError as exc:
                                if _is_wouldblock(exc):
                                    break
                                if _is_fatal_udp_sock_error(exc, udp_cli, self._stop.is_set()):
                                    if batch_tx or batch_blocked:
                                        with self._lock:
                                            self._udp_tx += batch_tx
                                            self._udp_blocked += batch_blocked
                                    return
                                # Never drop cli_tcp / mihomo's single UDP ASSOCIATE on transient UDP errors!
                                _log_transient("client recvfrom", exc)
                                break
                            client_addr = addr
                            if self._allowed is not None:
                                dest = parse_socks5_udp_dest(pkt)
                                if dest is None or not self._dest_allowed(dest[0], dest[1]):
                                    batch_blocked += 1
                                    continue
                            prev_tx_at = last_tx_at
                            last_tx_pkt = pkt
                            last_tx_at = now
                            if cur is None and (now - last_retry_at) >= DEFAULT_ALL_DEAD_RETRY_S:
                                last_retry_at = now
                                cur = self._pick_and_open_udp()
                                if cur is not None:
                                    self._note_switch(0, cur.idx, "recovered")
                            if cur is not None:
                                try:
                                    cur.udp_sock.sendto(pkt, cur.udp_addr)
                                    batch_tx += 1
                                    if eff_bh_tx is None:
                                        eff_bh_tx = self.effective_blackhole_timeout_s()
                                    if unanswered_since is None or (prev_tx_at and (now - prev_tx_at) >= eff_bh_tx):
                                        unanswered_since = now
                                        tx_since_rx = 1
                                    else:
                                        tx_since_rx += 1
                                except OSError as exc:
                                    if _is_wouldblock(exc) or _is_transient_upstream_udp_error(exc):
                                        _log_transient("upstream sendto", exc)
                                        break
                                    if batch_tx or batch_blocked:
                                        with self._lock:
                                            self._udp_tx += batch_tx
                                            self._udp_blocked += batch_blocked
                                        batch_tx = 0
                                        batch_blocked = 0
                                    _switch_upstream("udp send error")
                                    switched_this_tick = True
                                    break
                        if batch_tx or batch_blocked:
                            with self._lock:
                                self._udp_tx += batch_tx
                                self._udp_blocked += batch_blocked
                        if switched_this_tick:
                            break
                    elif cur is not None and s is cur.udp_sock:
                        batch_rx = 0
                        for _ in range(MAX_BATCH_PACKETS):
                            try:
                                pkt, _addr = cur.udp_sock.recvfrom(65535)
                            except OSError as exc:
                                if _is_wouldblock(exc):
                                    break
                                if _is_transient_upstream_udp_error(exc):
                                    _log_transient("upstream recvfrom", exc)
                                    continue
                                if batch_rx:
                                    unanswered_since = None
                                    tx_since_rx = 0
                                    with self._lock:
                                        self._udp_rx += batch_rx
                                        self._consec_blackhole_switches = 0
                                    batch_rx = 0
                                _switch_upstream("udp recv error")
                                switched_this_tick = True
                                break
                            batch_rx += 1
                            if client_addr is not None:
                                try:
                                    udp_cli.sendto(pkt, client_addr)
                                except OSError as exc:
                                    if _is_wouldblock(exc):
                                        _log_transient("client sendto wouldblock", exc)
                                    elif _is_fatal_udp_sock_error(exc, udp_cli, self._stop.is_set()):
                                        with self._lock:
                                            self._udp_rx += batch_rx
                                        return
                                    else:
                                        _log_transient("client sendto", exc)
                        if batch_rx:
                            unanswered_since = None
                            tx_since_rx = 0
                            clear_strikes = (
                                cur is not None
                                and cur.from_failback
                                and (now - cur.opened_at) >= max(self.blackhole_timeout_s * 4.0, self.bad_cooldown_s)
                            )
                            cur_idx_ok = cur.idx if cur is not None else -1
                            with self._lock:
                                self._udp_rx += batch_rx
                                self._consec_blackhole_switches = 0
                                if clear_strikes:
                                    self._failback_strikes.pop(cur_idx_ok, None)
                        if switched_this_tick:
                            break

                if switched_this_tick:
                    continue

                # 2. Silent blackhole detector (ISP/DPI freeze: outgoing packets without any reply)
                if (
                    cur is not None
                    and unanswered_since is not None
                    and tx_since_rx >= self.blackhole_min_tx
                ):
                    eff_bh_timeout = self.effective_blackhole_timeout_s()
                    if (now - unanswered_since) >= eff_bh_timeout:
                        elapsed = now - unanswered_since
                        with self._lock:
                            self._consec_blackhole_switches += 1
                        _switch_upstream(f"blackhole {elapsed:.1f}s, tx={tx_since_rx}")
                        continue

                # 3. Periodic non-blocking failback check when riding a backup upstream
                if (
                    cur is not None
                    and cur.idx > 0
                    and len(self.upstreams) > 1
                    and (now - last_fb_check) >= self.failback_interval_s
                ):
                    last_fb_check = now
                    _launch_failback_probe(cur.idx)
        finally:
            self._close_assoc(cur)
            self._untrack(udp_cli)
            _close_quiet(udp_cli)
