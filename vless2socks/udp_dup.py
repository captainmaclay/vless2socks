"""UDP duplicator ("дублирование пакетов"): every datagram from a local WireGuard is sent at once over N SOCKS5
UDP-ASSOCIATE paths to one remote (an engarde-server on the user's VPS); the replies of all paths come back,
the first copy goes to WireGuard, the rest are dropped (a ring of hashes). One dead path does not cost a packet:
the other path(s) already carried it, so switching takes zero time.

    WG (endpoint 127.0.0.1:<listen>) -> udp_dup -> socks5 127.0.0.1:1888 (main node)  -> VPS engarde -> wg0
                                               \\-> socks5 127.0.0.1:<chain bridge port> -/

Every upstream lives on its own: TCP control connection kept open (RFC 1928: the association dies with it), a
failed / silent upstream reconnects with exponential backoff, the others never wait for it.

Pure stdlib. CLI:
    python -m vless2socks.udp_dup --listen 127.0.0.1:51999 --remote VPS:59401 \\
        --upstream socks5://127.0.0.1:1888 --upstream socks5://127.0.0.1:2000 [--stats 10]
    python -m vless2socks.udp_dup check --upstream socks5://127.0.0.1:1888 --upstream socks5://127.0.0.1:2000
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import ipaddress
import json
import os
import random
import socket
import struct
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlsplit

DEFAULT_LISTEN = "127.0.0.1:51999"
DEDUP_SIZE = 8192                    # replies remembered for dedup (WG: every packet has a unique counter)
CONNECT_TIMEOUT_S = 8.0
BACKOFF_MIN_S = 0.5
BACKOFF_MAX_S = 30.0
STALE_S = 60.0                       # path sent >= STALE_MIN_TX packets but heard nothing this long -> reconnect
STALE_MIN_TX = 3

# WireGuard message types (first byte, little-endian u32 type with 3 reserved zero bytes)
WG_HANDSHAKE_INIT, WG_HANDSHAKE_RESP = 1, 2
WG_INIT_LEN, WG_RESP_LEN = 148, 92


class SocksError(Exception):
    pass


# ── addresses ──────────────────────────────────────────────────────────────────────────────────────────────────
def parse_hostport(text: str, default_port: int = 0) -> tuple[str, int]:
    """'host:port' / '[v6]:port' -> (host, port). ValueError on junk."""
    text = str(text or "").strip()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest.lstrip(":")
    elif text.count(":") == 1:
        host, _, port = text.partition(":")
    elif text.count(":") > 1:                     # a bare IPv6 address without a port
        host, port = text, ""
    else:
        host, port = text, ""
    port_i = int(port) if port else int(default_port)
    if not host or not 1 <= port_i <= 65535:
        raise ValueError(f"bad address: {text!r}")
    return host, port_i


@dataclass
class UpstreamSpec:
    host: str
    port: int
    user: str = ""
    password: str = ""
    name: str = ""

    @classmethod
    def parse(cls, url: str, name: str = "") -> "UpstreamSpec":
        """socks5://[user:pass@]host:port (also socks5h://, socks://, or bare host:port)."""
        text = str(url or "").strip()
        if "://" not in text:
            text = "socks5://" + text
        parts = urlsplit(text)
        if parts.scheme.lower() not in ("socks5", "socks5h", "socks"):
            raise ValueError(f"upstream must be socks5://: {url!r}")
        if not parts.hostname or not parts.port:
            raise ValueError(f"upstream needs host:port: {url!r}")
        return cls(parts.hostname, int(parts.port), unquote(parts.username or ""), unquote(parts.password or ""),
                   name or f"{parts.hostname}:{parts.port}")


def socks_addr(host: str, port: int) -> bytes:
    """SOCKS5 ATYP + DST.ADDR + DST.PORT."""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raw = host.encode("idna")
        if len(raw) > 255:
            raise ValueError("domain too long")
        return b"\x03" + bytes([len(raw)]) + raw + struct.pack("!H", port)
    if ip.version == 4:
        return b"\x01" + ip.packed + struct.pack("!H", port)
    return b"\x04" + ip.packed + struct.pack("!H", port)


def udp_header(host: str, port: int) -> bytes:
    """RSV(2) FRAG(1)=0 + address: the prefix of every SOCKS5 UDP datagram."""
    return b"\x00\x00\x00" + socks_addr(host, port)


def strip_udp_header(data: bytes) -> Optional[bytes]:
    """Payload of a SOCKS5 UDP datagram; None - malformed or fragmented (FRAG != 0, dropped by the RFC)."""
    if len(data) < 4 or data[2] != 0:
        return None
    atyp = data[3]
    if atyp == 1:
        off = 4 + 4
    elif atyp == 4:
        off = 4 + 16
    elif atyp == 3:
        if len(data) < 5:
            return None
        off = 5 + data[4]
    else:
        return None
    off += 2
    if len(data) < off:
        return None
    return data[off:]


async def _read_addr(reader: asyncio.StreamReader) -> tuple[str, int]:
    atyp = (await reader.readexactly(1))[0]
    if atyp == 1:
        host = socket.inet_ntop(socket.AF_INET, await reader.readexactly(4))
    elif atyp == 4:
        host = socket.inet_ntop(socket.AF_INET6, await reader.readexactly(16))
    elif atyp == 3:
        n = (await reader.readexactly(1))[0]
        host = (await reader.readexactly(n)).decode("idna", "replace")
    else:
        raise SocksError(f"bad ATYP {atyp}")
    port = struct.unpack("!H", await reader.readexactly(2))[0]
    return host, port


async def socks5_udp_associate(spec: UpstreamSpec, timeout: float = CONNECT_TIMEOUT_S
                               ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, tuple[str, int]]:
    """Open the TCP control connection, do UDP ASSOCIATE; -> (reader, writer, relay (host, port)).
    The association lives while the writer stays open."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection(spec.host, spec.port), timeout)
    try:
        async def talk() -> tuple[str, int]:
            methods = b"\x00\x02" if spec.user else b"\x00"
            writer.write(b"\x05" + bytes([len(methods)]) + methods)
            await writer.drain()
            ver, method = await reader.readexactly(2)
            if ver != 5:
                raise SocksError("not a SOCKS5 server")
            if method == 2:
                u, p = spec.user.encode(), spec.password.encode()
                writer.write(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
                await writer.drain()
                _, status = await reader.readexactly(2)
                if status != 0:
                    raise SocksError("auth refused")
            elif method != 0:
                raise SocksError("no acceptable auth method")
            writer.write(b"\x05\x03\x00" + socks_addr("0.0.0.0", 0))
            await writer.drain()
            ver, rep, _rsv = await reader.readexactly(3)
            if rep != 0:
                raise SocksError(f"UDP ASSOCIATE refused (REP={rep}): udp disabled on the inbound?")
            host, port = await _read_addr(reader)
            if host in ("0.0.0.0", "::", ""):
                host = spec.host                 # RFC: unspecified - the relay is on the proxy's own address
            return host, port
        relay = await asyncio.wait_for(talk(), timeout)
        return reader, writer, relay
    except BaseException:
        writer.close()
        raise


def _relay_bind(relay: tuple[str, int]) -> tuple[int, tuple[str, int]]:
    """(family, local bind) for the socket that talks to a SOCKS5 UDP relay: a loopback relay - from loopback (the
    proxy may check the client's address), otherwise any address of the right family."""
    family = socket.AF_INET6 if ":" in relay[0] else socket.AF_INET
    if relay[0] in ("127.0.0.1", "::1"):
        return family, (relay[0], 0)
    return family, ("::" if family == socket.AF_INET6 else "0.0.0.0", 0)


def _udp_socket(family: int, bind: tuple[str, int]) -> socket.socket:
    sock = socket.socket(family, socket.SOCK_DGRAM)
    if sys.platform == "win32" and hasattr(socket, "SIO_UDP_CONNRESET"):
        try:                                     # an ICMP port-unreachable must not kill the receive loop
            sock.ioctl(socket.SIO_UDP_CONNRESET, False)
        except OSError:
            pass
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
    except OSError:
        pass
    try:
        sock.bind(bind)
        sock.setblocking(False)
    except BaseException:
        sock.close()
        raise
    return sock


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, on_data: Callable[[bytes, Any], None]):
        self.on_data = on_data

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.on_data(data, addr)

    def error_received(self, exc: Exception) -> None:       # ICMP errors: ignore, the path watchdog decides
        pass


# ── one path ───────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class PathStats:
    name: str
    alive: bool = False
    tx_pkts: int = 0
    tx_bytes: int = 0
    rx_pkts: int = 0
    rx_bytes: int = 0
    first: int = 0                       # replies this path delivered first (the others' copies were dups)
    dups: int = 0                        # replies of this path dropped as duplicates
    connects: int = 0
    failures: int = 0
    last_error: str = ""
    last_rx: float = 0.0                 # monotonic
    rtt_ms: Optional[float] = None       # WG handshake init -> response on this path
    relay: str = ""

    def as_dict(self, now: Optional[float] = None) -> dict:
        now = time.monotonic() if now is None else now
        d = {k: v for k, v in self.__dict__.items() if k != "last_rx"}
        d["last_rx_age_s"] = round(now - self.last_rx, 1) if self.last_rx else None
        if self.rtt_ms is not None:
            d["rtt_ms"] = round(self.rtt_ms, 1)
        return d


class _Upstream:
    def __init__(self, dup: "Duplicator", spec: UpstreamSpec):
        self.dup = dup
        self.spec = spec
        self.stats = PathStats(spec.name)
        self.transport: Optional[asyncio.DatagramTransport] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self.relay: Optional[tuple[str, int]] = None
        self.tx_since_rx = 0
        self.assoc_at = 0.0
        self.task: Optional[asyncio.Task] = None
        self._kick: Optional[asyncio.Event] = None

    @property
    def alive(self) -> bool:
        return self.stats.alive and self.transport is not None and self.relay is not None

    def send(self, packet: bytes) -> None:
        if not self.alive:
            return
        try:
            self.transport.sendto(packet, self.relay)
        except (OSError, AttributeError) as err:
            self.fail(f"send: {err}")
            return
        self.stats.tx_pkts += 1
        self.stats.tx_bytes += len(packet)
        self.tx_since_rx += 1

    def fail(self, why: str) -> None:
        """Mark down at once (no more sends) and wake the runner to reconnect."""
        if self.stats.alive:
            self.stats.failures += 1
        self.stats.alive = False
        self.stats.last_error = why
        if self._kick is not None:
            self._kick.set()

    def _on_datagram(self, data: bytes, addr: Any) -> None:
        payload = strip_udp_header(data)
        if payload is None:
            return
        self.stats.rx_pkts += 1
        self.stats.rx_bytes += len(payload)
        self.stats.last_rx = time.monotonic()
        self.tx_since_rx = 0
        self.dup._reply(self, payload)

    def _close(self) -> None:
        self.stats.alive = False
        if self.transport is not None:
            self.transport.close()
        if self.writer is not None:
            self.writer.close()
        self.transport = self.writer = self.relay = None

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        backoff = BACKOFF_MIN_S
        while not self.dup.closing:
            self._kick = asyncio.Event()
            try:
                reader, writer, relay = await socks5_udp_associate(self.spec, self.dup.connect_timeout)
                self.writer = writer                     # closed by _close() whatever fails below
                sock = _udp_socket(*_relay_bind(relay))
                try:
                    transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._on_datagram),
                                                                       sock=sock)
                except BaseException:
                    sock.close()
                    raise
                self.transport, self.relay = transport, relay
                self.stats.relay = f"{relay[0]}:{relay[1]}"
                self.stats.connects += 1
                self.stats.alive = True
                self.stats.last_error = ""
                self.tx_since_rx = 0
                self.assoc_at = time.monotonic()
                backoff = BACKOFF_MIN_S
                self.dup._log(f"[{self.spec.name}] up, relay {self.stats.relay}")
                eof = asyncio.ensure_future(reader.read(1))         # the server closes the control conn -> down
                kick = asyncio.ensure_future(self._kick.wait())
                try:
                    while True:
                        done, _ = await asyncio.wait({eof, kick}, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
                        if eof in done:
                            self.fail("control connection closed")
                            break
                        if kick in done:
                            break
                        if self._stale():
                            self.fail(f"no reply for {self.dup.stale_s:.0f}s")
                            break
                finally:
                    for t in (eof, kick):
                        t.cancel()
            except asyncio.CancelledError:
                self._close()
                raise
            except Exception as err:                      # noqa: BLE001 - any failure: retry later
                self.stats.alive = False
                self.stats.failures += 1
                self.stats.last_error = f"{type(err).__name__}: {err}"
            self._close()
            if self.dup.closing:
                break
            self.dup._log(f"[{self.spec.name}] down ({self.stats.last_error}); retry in {backoff:.1f}s")
            await asyncio.sleep(backoff * (0.8 + 0.4 * random.random()))
            backoff = min(backoff * 2, self.dup.backoff_max)

    def _stale(self) -> bool:
        if self.dup.stale_s <= 0 or self.tx_since_rx < STALE_MIN_TX:
            return False
        ref = max(self.stats.last_rx, self.assoc_at)
        return time.monotonic() - ref > self.dup.stale_s


# ── the duplicator ─────────────────────────────────────────────────────────────────────────────────────────────
class Duplicator:
    """listen: local UDP (host, port) for WireGuard; remote: (host, port) of engarde-server (a domain is sent to the
    proxy as is, resolved at the exit); upstreams: SOCKS5 specs."""

    def __init__(self, listen: tuple[str, int], remote: tuple[str, int], upstreams: list[UpstreamSpec], *,
                 dedup_size: int = DEDUP_SIZE, stale_s: float = STALE_S, connect_timeout: float = CONNECT_TIMEOUT_S,
                 backoff_max: float = BACKOFF_MAX_S, log: Optional[Callable[[str], None]] = None):
        if not upstreams:
            raise ValueError("at least one upstream")
        self.listen = listen
        self.remote = remote
        self.header = udp_header(*remote)
        self.paths = [_Upstream(self, s) for s in upstreams]
        self.stale_s = float(stale_s)
        self.connect_timeout = float(connect_timeout)
        self.backoff_max = float(backoff_max)
        self.closing = False
        self.local: Optional[asyncio.DatagramTransport] = None
        self.local_addr: Optional[tuple] = None
        self.peer: Any = None                          # the WG endpoint that last sent us a packet
        self._seen: set = set()
        self._ring: collections.deque = collections.deque()
        self._dedup_size = int(dedup_size)
        self._init_at: Optional[float] = None
        self._log_fn = log
        self.started = time.monotonic()
        self.local_rx = self.local_tx = self.dropped_no_path = self.unique_replies = 0

    def _log(self, msg: str) -> None:
        if self._log_fn:
            self._log_fn(msg)

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        family = socket.AF_INET6 if ":" in self.listen[0] else socket.AF_INET
        sock = _udp_socket(family, self.listen)
        self.local, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._from_wg), sock=sock)
        self.local_addr = sock.getsockname()
        for p in self.paths:
            p.task = asyncio.ensure_future(p.run())

    async def close(self) -> None:
        self.closing = True
        for p in self.paths:
            if p.task:
                p.task.cancel()
        for p in self.paths:
            if p.task:
                try:
                    await p.task
                except (asyncio.CancelledError, Exception):
                    pass
            p._close()
        if self.local:
            self.local.close()

    async def wait_any_alive(self, timeout: float = 10.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(p.alive for p in self.paths):
                return True
            await asyncio.sleep(0.02)
        return False

    async def wait_all_alive(self, timeout: float = 10.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if all(p.alive for p in self.paths):
                return True
            await asyncio.sleep(0.02)
        return False

    # WG -> all paths
    def _from_wg(self, data: bytes, addr: Any) -> None:
        self.peer = addr
        self.local_rx += 1
        if len(data) == WG_INIT_LEN and data[0] == WG_HANDSHAKE_INIT:
            self._init_at = time.monotonic()
        packet = self.header + data
        sent = False
        for p in self.paths:
            if p.alive:
                p.send(packet)
                sent = True
        if not sent:
            self.dropped_no_path += 1

    # a path -> WG (first copy only)
    def _reply(self, path: _Upstream, payload: bytes) -> None:
        if (self._init_at is not None and len(payload) == WG_RESP_LEN and payload[0] == WG_HANDSHAKE_RESP):
            path.stats.rtt_ms = (time.monotonic() - self._init_at) * 1000.0
        key = hash(payload)
        if key in self._seen:
            path.stats.dups += 1
            return
        self._seen.add(key)
        self._ring.append(key)
        if len(self._ring) > self._dedup_size:
            self._seen.discard(self._ring.popleft())
        path.stats.first += 1
        self.unique_replies += 1
        if self.peer is not None and self.local is not None:
            self.local.sendto(payload, self.peer)
            self.local_tx += 1

    def stats(self) -> dict:
        now = time.monotonic()
        return {"listen": f"{self.local_addr[0]}:{self.local_addr[1]}" if self.local_addr else "",
                "remote": f"{self.remote[0]}:{self.remote[1]}", "uptime_s": round(now - self.started, 1),
                "wg_peer": str(self.peer) if self.peer else None, "from_wg": self.local_rx, "to_wg": self.local_tx,
                "unique_replies": self.unique_replies, "dropped_no_path": self.dropped_no_path,
                "alive": sum(1 for p in self.paths if p.alive), "paths": [p.stats.as_dict(now) for p in self.paths]}


# ── the UDP-through-path checker (DNS query via SOCKS5 UDP) ───────────────────────────────────────────────────
def dns_query(name: str, qid: int) -> bytes:
    q = b"".join(bytes([len(label)]) + label.encode("idna") for label in name.strip(".").split(".")) + b"\x00"
    return struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0) + q + struct.pack("!HH", 1, 1)


def _parse_dns_answers(resp: bytes) -> list[str]:
    """A records of a DNS response (best effort)."""
    try:
        qd, an = struct.unpack("!HH", resp[4:8])
        off = 12
        def skip_name(o: int) -> int:
            while True:
                n = resp[o]
                if n == 0:
                    return o + 1
                if n & 0xC0 == 0xC0:
                    return o + 2
                o += 1 + n
        for _ in range(qd):
            off = skip_name(off) + 4
        out = []
        for _ in range(an):
            off = skip_name(off)
            typ, _cls, _ttl, rdlen = struct.unpack("!HHIH", resp[off:off + 10])
            off += 10
            if typ == 1 and rdlen == 4:
                out.append(socket.inet_ntoa(resp[off:off + 4]))
            off += rdlen
        return out
    except (IndexError, struct.error):
        return []


async def check_path(spec: UpstreamSpec, dns: tuple[str, int] = ("1.1.1.1", 53), name: str = "example.com",
                     timeout: float = 5.0, tries: int = 3) -> dict:
    """One DNS query through the path's SOCKS5 UDP: {"path", "ok", "rtt_ms", "answers", "error"}."""
    res: dict = {"path": spec.name, "ok": False, "rtt_ms": None, "answers": [], "error": ""}
    loop = asyncio.get_running_loop()
    writer = transport = None
    try:
        _reader, writer, relay = await socks5_udp_associate(spec, timeout)
        res["relay"] = f"{relay[0]}:{relay[1]}"
        got: asyncio.Queue = asyncio.Queue()
        sock = _udp_socket(*_relay_bind(relay))
        try:
            transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(lambda d, a: got.put_nowait(d)),
                                                               sock=sock)
        except BaseException:
            sock.close()
            raise
        hdr = udp_header(*dns)
        per_try = max(0.5, timeout / max(1, tries))
        for _ in range(max(1, tries)):
            qid = random.randint(1, 0xFFFF)
            t0 = time.monotonic()
            transport.sendto(hdr + dns_query(name, qid), relay)
            end = t0 + per_try
            while time.monotonic() < end:
                try:
                    data = await asyncio.wait_for(got.get(), max(0.01, end - time.monotonic()))
                except asyncio.TimeoutError:
                    break
                payload = strip_udp_header(data)
                if payload and len(payload) >= 12 and struct.unpack("!H", payload[:2])[0] == qid:
                    res.update(ok=True, rtt_ms=round((time.monotonic() - t0) * 1000, 1),
                               answers=_parse_dns_answers(payload))
                    return res
        res["error"] = f"no DNS reply from {dns[0]}:{dns[1]} via UDP (udp off on the inbound, or a hop drops UDP)"
    except asyncio.TimeoutError:
        res["error"] = "timeout connecting / associating"
    except Exception as err:                              # noqa: BLE001
        res["error"] = f"{type(err).__name__}: {err}"
    finally:
        if transport is not None:
            transport.close()
        if writer is not None:
            writer.close()
    return res


# ── running ────────────────────────────────────────────────────────────────────────────────────────────────────
PARENT_CHECK_S = 2.0


def pid_alive(pid: int) -> bool:
    """Process `pid` still runs (--parent-pid). Unknown - True (never exit by mistake)."""
    if pid <= 0:
        return True
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            handle = k32.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5                    # ACCESS_DENIED: it exists
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == 259                               # STILL_ACTIVE
            finally:
                k32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def run(coro):
    """Run a coroutine on a selector loop (UDP + TCP, the same on every Python / OS)."""
    loop = asyncio.SelectorEventLoop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _serve(args) -> int:
    specs = [UpstreamSpec.parse(u, f"p{i + 1}:{UpstreamSpec.parse(u).name}") for i, u in enumerate(args.upstream)]
    dup = Duplicator(parse_hostport(args.listen), parse_hostport(args.remote), specs, stale_s=args.stale,
                     log=lambda m: print(time.strftime("%H:%M:%S"), m, flush=True))
    await dup.start()
    print(f"udp_dup: listen {dup.stats()['listen']} -> {args.remote} via {len(specs)} path(s)", flush=True)
    parent = int(getattr(args, "parent_pid", 0) or 0)
    period = args.stats if args.stats > 0 else 3600
    try:
        while True:
            if parent:                       # started by the chains mod: never outlive it (the listen port stays free)
                due = time.monotonic() + period
                while time.monotonic() < due:
                    await asyncio.sleep(min(PARENT_CHECK_S, max(0.05, due - time.monotonic())))
                    if not pid_alive(parent):
                        print(time.strftime("%H:%M:%S"), f"parent {parent} gone - exit", flush=True)
                        return 0
            else:
                await asyncio.sleep(period)
            if args.stats > 0:
                st = dup.stats()
                if args.stats_file:
                    tmp = args.stats_file + ".tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(st, f, ensure_ascii=False, indent=1)
                    os.replace(tmp, args.stats_file)
                else:
                    print(json.dumps(st, ensure_ascii=False), flush=True)
    finally:
        await dup.close()


async def _check(args) -> int:
    specs = [UpstreamSpec.parse(u) for u in args.upstream]
    dns = parse_hostport(args.dns, 53)
    results = await asyncio.gather(*(check_path(s, dns, args.name, args.timeout) for s in specs))
    for r in results:
        if r["ok"]:
            print(f"OK    {r['path']:<24} UDP passes: {r['rtt_ms']} ms, {args.name} -> {', '.join(r['answers']) or '?'}")
        else:
            print(f"FAIL  {r['path']:<24} {r['error']}")
    if args.json:
        print(json.dumps(results, ensure_ascii=False))
    return 0 if all(r["ok"] for r in results) else 1


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "check":
        ap = argparse.ArgumentParser(prog="python -m vless2socks.udp_dup check",
                                     description="Does UDP pass through each SOCKS5 path? (a DNS query via UDP ASSOCIATE)")
        ap.add_argument("--upstream", action="append", required=True, help="socks5://host:port (repeat)")
        ap.add_argument("--dns", default="1.1.1.1:53")
        ap.add_argument("--name", default="example.com")
        ap.add_argument("--timeout", type=float, default=6.0)
        ap.add_argument("--json", action="store_true")
        return run(_check(ap.parse_args(argv[1:])))
    ap = argparse.ArgumentParser(prog="python -m vless2socks.udp_dup",
                                 description="Duplicate WireGuard UDP over several SOCKS5 paths to one engarde-server")
    ap.add_argument("--listen", default=DEFAULT_LISTEN, help="local UDP for the WG endpoint (127.0.0.1:51999)")
    ap.add_argument("--remote", required=True, help="engarde-server host:port on the VPS")
    ap.add_argument("--upstream", action="append", required=True, help="socks5://host:port (repeat, 2+)")
    ap.add_argument("--stale", type=float, default=STALE_S, help="reconnect a path silent this long (0 - off)")
    ap.add_argument("--stats", type=float, default=0, help="print stats JSON every N s")
    ap.add_argument("--stats-file", default="", help="write stats JSON to this file instead of stdout")
    ap.add_argument("--parent-pid", type=int, default=0, help="exit when this process is gone (the chains mod)")
    args = ap.parse_args(argv)
    try:
        return run(_serve(args)) or 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
