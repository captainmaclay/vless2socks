"""Fast SOCKS5 Upstream Tunnel Health Probe.

Two depths:

- shallow (default): SOCKS5 greeting + CONNECT to a fast IP (1.1.1.1 / 8.8.8.8). Cheap, catches a
  dead local listener or a zombie socket after sleep. It does NOT prove the upstream works: xray
  answers CONNECT with "succeeded" before it has reached the VLESS server, so a node whose server
  is down (or whose Reality handshake fails) still passes.
- deep: real HTTP requests by host name through the tunnel to hosts of independent providers
  (DEEP_TARGETS: gstatic generate_204, msftconnecttest, captive.apple), the status code and the body checked;
  DEEP_QUORUM of them must answer right, asked in parallel. Used for System_Proxy, On-Bridge and bridge nodes.
  Why names and quorum (13.11.2026): a half-dead AmneziaWG path (server gone, the old mihomo still running)
  answered every IP:80 with Cloudflare's 301 (routing by Host: 1.1.1.1) and every DNS-over-TCP query - the
  old IP probes (HEAD 1.1.1.1:80, DNS 8.8.8.8:53) passed for hours while Discord and the web were dead.
"""

from __future__ import annotations

import ipaddress
import os
import queue
import random
import socket
import ssl
import struct
import threading
import time
from concurrent.futures import Future, as_completed
from typing import Any, Optional, Sequence, Tuple

TARGETS = [
    ("1.1.1.1", 53),
    ("1.1.1.1", 80),
    ("8.8.8.8", 53),
]

# Deep probe: (host, path, expected status code, text the body must contain when it came with the head)
DEEP_TARGETS = [
    ("www.gstatic.com", "/generate_204", "204", ""),
    ("www.msftconnecttest.com", "/connecttest.txt", "200", "Microsoft Connect Test"),
    ("captive.apple.com", "/hotspot-detect.html", "200", "Success"),
]
#: this many DEEP_TARGETS must answer right for a deep probe to pass
DEEP_QUORUM = 2

# Real TLS targets (domain resolved remotely by the tunnel exit + real TLS handshake):
# catches half-dead AWG tunnels where plain HTTP captive portals return 204/301 while HTTPS hangs.
REAL_TLS_TARGETS = (
    ("www.google.com", 443),
    ("cloudflare.com", 443),
    ("github.com", 443),
)

# Ping targets of server_health.probe_via_socks (the round trip through the server, no DNS in the time):
# (ip, port) - port 80 speaks HTTP, port 53 DNS over TCP. NOT a health verdict - an interceptor answers them
# (13.11.2026), the verdict is the deep probe above.
PING_TARGETS = [
    ("1.1.1.1", 80),
    ("8.8.8.8", 53),
    ("1.1.1.1", 53),
]

# 19.11.2026 (TIME_WAIT / threads): a probe socket is closed only when its answer is read or the probe is given up, so
# SO_LINGER {on, 0} resets it instead of leaving a TIME_WAIT on our side (the same as bridge._no_time_wait /
# socks_client._no_time_wait); the deep probe asks its targets on one long-lived bounded pool (its threads reused)
# instead of a ThreadPoolExecutor made and shut per probe. DEEP_WORKERS = len(DEEP_TARGETS) x the deep probes that
# may run at once with nothing queued; more wait in the queue (each target is still bounded by its own timeout).
DEEP_WORKERS = 32

_LINGER_OFF = struct.pack("HH" if os.name == "nt" else "ii", 1, 0)


def _no_time_wait(s: socket.socket) -> None:
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, _LINGER_OFF)
    except (OSError, AttributeError, ValueError):
        pass


class DaemonPool:
    """A bounded pool of reused DAEMON threads (also used by ipc_server and geo_ip). Unlike ThreadPoolExecutor, whose
    workers are joined at interpreter exit, a task still blocked here (a probe in its timeout, an IPC reply waiting
    for a mod) never holds the exit - the same as the daemon thread per task it replaces. Threads start on demand
    (no idle one free and fewer than max_workers alive) and then wait for the next task; more tasks wait in the queue.
    submit() -> concurrent.futures.Future (cancel() drops a task not started yet)."""

    def __init__(self, max_workers: int, name: str) -> None:
        self.max_workers = max(1, int(max_workers))
        self.name = name
        self._q: "queue.SimpleQueue" = queue.SimpleQueue()
        self._idle = threading.Semaphore(0)
        self._lock = threading.Lock()
        self._threads: list = []
        self._shut = False

    @property
    def size(self) -> int:
        """Threads started (alive) - never above max_workers."""
        with self._lock:
            return sum(1 for t in self._threads if t.is_alive())

    def submit(self, fn, *args) -> Future:
        fut: Future = Future()
        with self._lock:
            if self._shut:
                raise RuntimeError(f"{self.name}: pool is shut down")
            self._q.put((fut, fn, args))
            if not self._idle.acquire(blocking=False):
                self._threads = [t for t in self._threads if t.is_alive()]
                if len(self._threads) < self.max_workers:
                    t = threading.Thread(target=self._work, daemon=True,
                                         name=f"{self.name}-{len(self._threads)}")
                    self._threads.append(t)
                    t.start()
        return fut

    def shutdown(self) -> None:
        """No new tasks; the threads end after the tasks already queued (not waited for)."""
        with self._lock:
            self._shut = True
            for _ in self._threads:
                self._q.put(None)

    def _work(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            fut, fn, args = item
            if fut.set_running_or_notify_cancel():
                try:
                    fut.set_result(fn(*args))
                except BaseException as e:  # noqa: BLE001 - goes to the future
                    fut.set_exception(e)
            del item, fut, fn, args
            self._idle.release()


_DEEP_POOL = DaemonPool(DEEP_WORKERS, "tunnel-deep")


def _deep_pool() -> DaemonPool:
    return _DEEP_POOL


_HTTP_HEAD = b"HEAD / HTTP/1.1\r\nHost: 1.1.1.1\r\nUser-Agent: vless2socks-probe\r\nConnection: close\r\n\r\n"


def _dns_query() -> bytes:
    """DNS-over-TCP query: A record of one.one.one.one (length-prefixed)."""
    qname = b"".join(bytes([len(p)]) + p for p in (b"one", b"one", b"one", b"one")) + b"\x00"
    msg = struct.pack(">HHHHHH", 0x5632, 0x0100, 1, 0, 0, 0) + qname + struct.pack(">HH", 1, 1)
    return struct.pack(">H", len(msg)) + msg


def _exchange(s: socket.socket, target_port: int) -> bool:
    """Talk to a PING_TARGETS target through an established tunnel; True when an answer came back."""
    if target_port == 80:
        s.sendall(_HTTP_HEAD)
        return _recv_some(s, 5) == b"HTTP/"
    s.sendall(_dns_query())
    head = _recv_some(s, 4)
    return len(head) == 4 and head[2:4] == b"\x56\x32"


def _recv_some(s: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def _connect(host: str, port: int, target_ip: str, target_port: int, timeout: float):
    """SOCKS5 greeting + CONNECT. (socket, "") when the proxy accepted, (None, why) otherwise; why "rejected" -
    the greeting was refused (the proxy is wrong, other targets will not help), "" - this target was refused.
    The socket is set to SO_LINGER {on, 0}: whoever closes it (here or the caller) resets it, no TIME_WAIT."""
    s = socket.create_connection((host, port), timeout=timeout)
    _no_time_wait(s)
    try:
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00")                       # 1 method: no authentication
        resp = s.recv(2)
        if resp != b"\x05\x00":
            s.close()
            return None, f"Handshake rejected: {resp.hex() if resp else 'empty'}"
        try:
            addr = b"\x01" + socket.inet_aton(target_ip)
        except OSError:                                   # a host name: ATYP 3, resolved by the proxy
            name = target_ip.encode("idna")
            addr = b"\x03" + bytes([len(name)]) + name
        s.sendall(b"\x05\x01\x00" + addr + target_port.to_bytes(2, "big"))
        reply = _recv_some(s, 10)
        if len(reply) < 2 or reply[1] != 0:
            s.close()
            return None, ""
        return s, ""
    except BaseException:
        s.close()
        raise


def _http_answer(s: socket.socket, limit: int = 4096) -> bytes:
    data = b""
    while len(data) < limit:
        chunk = s.recv(limit - len(data))
        if not chunk:
            break
        data += chunk
        if b"\r\n\r\n" in data:
            head, _, body = data.partition(b"\r\n\r\n")
            if body or b"content-length: 0" in head.lower():
                break
    return data


def _deep_one(host: str, port: int, target: tuple, timeout: float) -> tuple:
    """("ok" | "fail" | "rejected", text) of one deep target: GET by name through the tunnel."""
    name, path, code, text = target
    try:
        s, why = _connect(host, port, name, 80, timeout)
    except (socket.timeout, OSError):
        return "fail", ""
    except Exception as e:
        return "rejected", str(e)
    if s is None:
        return ("rejected", why) if why else ("fail", "")
    try:
        with s:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: {name}\r\nUser-Agent: vless2socks-probe\r\n"
                      f"Connection: close\r\n\r\n".encode("ascii"))
            data = _http_answer(s)
    except (socket.timeout, OSError):
        return "fail", ""
    head, _, body = data.partition(b"\r\n\r\n")
    parts = head.split(b"\r\n", 1)[0].split()
    if len(parts) < 2 or not parts[0].startswith(b"HTTP/") or parts[1].decode("latin-1") != code:
        return "fail", ""
    if text and text.encode() not in body:
        return "fail", ""
    return "ok", ""


def _deep_probe(host: str, port: int, timeout: float) -> Tuple[bool, str]:
    need = min(DEEP_QUORUM, len(DEEP_TARGETS))
    passed: list = []
    failed = 0
    ex = _deep_pool()
    futs: dict = {}
    try:
        futs = {ex.submit(_deep_one, host, port, t, timeout): t for t in DEEP_TARGETS}
        for fut in as_completed(futs):
            verdict, text = fut.result()
            if verdict == "rejected":
                return False, text
            if verdict == "ok":
                passed.append(futs[fut][0])
                if len(passed) >= need:
                    return True, "Tunnel active (end-to-end)"
            else:
                failed += 1
                if len(DEEP_TARGETS) - failed < need:
                    break
        if passed:
            return False, (f"Upstream half-dead: only {', '.join(passed)} answered "
                           f"({len(passed)}/{need} needed)")
        return False, "Upstream does not answer (CONNECT accepted, no data through the tunnel)"
    finally:
        for fut in futs:                                # the verdict is known: targets not started yet are dropped
            fut.cancel()


_TLS_CTX_LOCK = threading.Lock()
_TLS_VERIFY_CTX: Optional[ssl.SSLContext] = None


def _default_tls_context() -> ssl.SSLContext:
    """Shared verified SSLContext (avoids re-reading the Windows cert store on every probe)."""
    global _TLS_VERIFY_CTX
    ctx = _TLS_VERIFY_CTX
    if ctx is None:
        with _TLS_CTX_LOCK:
            if _TLS_VERIFY_CTX is None:
                _TLS_VERIFY_CTX = ssl.create_default_context()
            ctx = _TLS_VERIFY_CTX
    return ctx


def _read_socks5_reply(s: socket.socket) -> tuple[int, str, int]:
    """Read a complete RFC 1928 SOCKS5 reply -> (rep, bnd_host, bnd_port). Raises OSError on EOF/malformed."""
    head = _recv_some(s, 4)
    if len(head) < 4 or head[0] != 0x05:
        raise OSError(f"malformed SOCKS5 reply header: {head.hex()}")
    rep, atyp = head[1], head[3]
    if atyp == 0x01:
        raw_addr = _recv_some(s, 4)
        if len(raw_addr) < 4:
            raise OSError("truncated IPv4 SOCKS5 reply")
        bnd_host = socket.inet_ntoa(raw_addr)
    elif atyp == 0x04:
        raw_addr = _recv_some(s, 16)
        if len(raw_addr) < 16:
            raise OSError("truncated IPv6 SOCKS5 reply")
        bnd_host = socket.inet_ntop(socket.AF_INET6, raw_addr)
    elif atyp == 0x03:
        ln_b = _recv_some(s, 1)
        if not ln_b:
            raise OSError("truncated domain length in SOCKS5 reply")
        raw_addr = _recv_some(s, ln_b[0])
        if len(raw_addr) < ln_b[0]:
            raise OSError("truncated domain in SOCKS5 reply")
        bnd_host = raw_addr.decode("latin-1", "replace")
    else:
        raise OSError(f"unsupported SOCKS5 ATYP {atyp}")
    raw_port = _recv_some(s, 2)
    if len(raw_port) < 2:
        raise OSError("truncated port in SOCKS5 reply")
    bnd_port = struct.unpack(">H", raw_port)[0]
    return rep, bnd_host, bnd_port


def _encode_socks5_addr(host: str, port: int) -> bytes:
    clean = str(host or "").strip().strip("[]")
    try:
        ip = ipaddress.ip_address(clean)
        if ip.version == 4:
            return b"\x01" + ip.packed + struct.pack(">H", int(port))
        return b"\x04" + ip.packed + struct.pack(">H", int(port))
    except ValueError:
        name = clean.encode("idna")
        return b"\x03" + bytes([len(name)]) + name + struct.pack(">H", int(port))


def socks5_udp_associate(
    host: str, port: int, *, timeout: float = 3.5
) -> tuple[Optional[socket.socket], str, int, str]:
    """Perform RFC 1928 SOCKS5 UDP ASSOCIATE.

    Returns ``(tcp_control_sock, relay_host, relay_port, error)``. Caller MUST keep
    ``tcp_control_sock`` open for the duration of the UDP exchange and close it afterward.
    """
    conn_host = "127.0.0.1" if host in ("", "0.0.0.0", "::", "[::]") else host
    tcp = None
    try:
        tcp = socket.create_connection((conn_host, int(port)), timeout=timeout)
        _no_time_wait(tcp)
        tcp.settimeout(timeout)
        tcp.sendall(b"\x05\x01\x00")
        greet = _recv_some(tcp, 2)
        if greet != b"\x05\x00":
            tcp.close()
            return None, "", 0, f"Handshake rejected: {greet.hex() if greet else 'empty'}"
        # CMD=0x03 (UDP ASSOCIATE), DST=0.0.0.0:0
        tcp.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
        rep, bnd_host, bnd_port = _read_socks5_reply(tcp)
        if rep != 0:
            tcp.close()
            return None, "", 0, f"UDP ASSOCIATE rejected (code {rep})"
        if not bnd_port:
            tcp.close()
            return None, "", 0, "UDP ASSOCIATE returned port 0"
        relay_host = conn_host if bnd_host in ("", "0.0.0.0", "::", "::0") else bnd_host
        return tcp, relay_host, bnd_port, ""
    except (socket.timeout, OSError) as exc:
        if tcp is not None:
            try:
                tcp.close()
            except OSError:
                pass
        return None, "", 0, str(exc)


def pack_socks5_udp(dst_host: str, dst_port: int, payload: bytes) -> bytes:
    """Wrap a UDP datagram in an RFC 1928 SOCKS5 UDP request header (RSV=0, FRAG=0)."""
    return b"\x00\x00\x00" + _encode_socks5_addr(dst_host, dst_port) + payload


def unpack_socks5_udp(datagram: bytes) -> Optional[tuple[str, int, bytes]]:
    """Unwrap an RFC 1928 SOCKS5 UDP reply header -> ``(src_host, src_port, payload)`` or None."""
    if len(datagram) < 10:
        return None
    if datagram[2] != 0:
        return None  # fragmented SOCKS5 UDP not supported
    atyp = datagram[3]
    if atyp == 0x01:
        if len(datagram) < 10:
            return None
        host = socket.inet_ntoa(datagram[4:8])
        port = struct.unpack_from(">H", datagram, 8)[0]
        return host, port, datagram[10:]
    if atyp == 0x04:
        if len(datagram) < 22:
            return None
        host = socket.inet_ntop(socket.AF_INET6, datagram[4:20])
        port = struct.unpack_from(">H", datagram, 20)[0]
        return host, port, datagram[22:]
    if atyp == 0x03:
        ln = datagram[4]
        end = 5 + ln
        if len(datagram) < end + 2:
            return None
        host = datagram[5:end].decode("latin-1", "replace")
        port = struct.unpack_from(">H", datagram, end)[0]
        return host, port, datagram[end + 2:]
    return None


def _connect_exact(host: str, port: int, target_host: str, target_port: int, timeout: float):
    """SOCKS5 greeting + CONNECT reading the exact variable-length reply (safe for TLS follow-up)."""
    conn_host = "127.0.0.1" if host in ("", "0.0.0.0", "::", "[::]") else host
    s = socket.create_connection((conn_host, int(port)), timeout=timeout)
    _no_time_wait(s)
    try:
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00")
        resp = _recv_some(s, 2)
        if resp != b"\x05\x00":
            s.close()
            return None, f"Handshake rejected: {resp.hex() if resp else 'empty'}"
        s.sendall(b"\x05\x01\x00" + _encode_socks5_addr(target_host, target_port))
        rep, _bh, _bp = _read_socks5_reply(s)
        if rep != 0:
            s.close()
            return None, f"CONNECT rejected (code {rep})"
        return s, ""
    except BaseException:
        s.close()
        raise


def _tls_one(
    host: str,
    port: int,
    target_host: str,
    target_port: int,
    timeout: float,
    ssl_context: Optional[ssl.SSLContext],
) -> tuple[bool, Optional[int], str]:
    deadline = time.perf_counter() + max(0.1, float(timeout))
    sock = None
    try:
        left = deadline - time.perf_counter()
        if left <= 0:
            return False, None, "timeout"
        started = time.perf_counter()
        sock, why = _connect_exact(host, port, target_host, target_port, left)
        if sock is None:
            return False, None, why or "CONNECT failed"
        left = deadline - time.perf_counter()
        if left <= 0:
            return False, None, "timeout"
        sock.settimeout(left)
        ctx = ssl_context if ssl_context is not None else _default_tls_context()
        tls = ctx.wrap_socket(sock, server_hostname=target_host, do_handshake_on_connect=False)
        sock = tls
        tls.settimeout(left)
        tls.do_handshake()
        ms = max(1, int(round((time.perf_counter() - started) * 1000)))
        return True, ms, f"TLS OK ({target_host})"
    except socket.timeout:
        return False, None, f"TLS timeout ({target_host})"
    except ssl.SSLError as exc:
        return False, None, f"TLS error ({target_host}): {getattr(exc, 'reason', '') or exc}"
    except OSError as exc:
        return False, None, f"TLS IO error ({target_host}): {exc}"
    finally:
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass


def probe_socks5_tls(
    host: str,
    port: int,
    *,
    targets: Sequence[tuple[str, int]] = REAL_TLS_TARGETS,
    timeout: float = 4.5,
    ssl_context: Optional[ssl.SSLContext] = None,
) -> tuple[bool, Optional[int], str]:
    """SOCKS5 CONNECT (remote DNS for domain targets) + real TLS handshake.

    Catches half-dead AWG tunnels where plain HTTP captive portals return 204/301 while HTTPS hangs.
    Returns ``(ok, rtt_ms, detail_or_error)``.
    """
    target_list = list(targets or ())
    if not target_list:
        return False, None, "no TLS targets"
    if len(target_list) == 1:
        th, tp = target_list[0]
        return _tls_one(host, port, th, tp, timeout, ssl_context)

    ex = _deep_pool()
    futs: dict = {}
    last_err = "TLS handshake failed"
    try:
        futs = {
            ex.submit(_tls_one, host, port, th, tp, timeout, ssl_context): (th, tp)
            for th, tp in target_list
        }
        for fut in as_completed(futs):
            ok, ms, msg = fut.result()
            if ok:
                return True, ms, msg
            if msg:
                last_err = msg
        return False, None, last_err
    finally:
        for fut in futs:
            fut.cancel()


def _build_dns_a_query(qname: str, txid: int) -> bytes:
    labels = [p.encode("idna") for p in str(qname or "cloudflare.com").strip(".").split(".") if p]
    q = b"".join(bytes([len(lbl)]) + lbl for lbl in labels) + b"\x00"
    return struct.pack(">HHHHHH", txid & 0xFFFF, 0x0100, 1, 0, 0, 0) + q + struct.pack(">HH", 1, 1)


def probe_socks5_udp(
    host: str,
    port: int,
    *,
    dns_server: str = "1.1.1.1",
    dns_port: int = 53,
    qname: str = "cloudflare.com",
    timeout: float = 3.5,
) -> tuple[bool, Optional[int], str]:
    """Real SOCKS5 UDP ASSOCIATE (RFC 1928) -> DNS A query -> verify matching DNS response."""
    deadline = time.perf_counter() + max(0.1, float(timeout))
    tcp_sock = None
    udp_sock = None
    try:
        left = deadline - time.perf_counter()
        if left <= 0:
            return False, None, "UDP timeout"
        tcp_sock, relay_host, relay_port, err = socks5_udp_associate(host, port, timeout=left)
        if tcp_sock is None:
            return False, None, err or "UDP ASSOCIATE failed"

        txid = random.randint(1, 0xFFFF)
        txid_bytes = struct.pack(">H", txid)
        query = _build_dns_a_query(qname, txid)
        pkt = pack_socks5_udp(dns_server, int(dns_port), query)

        fam = socket.AF_INET6 if ":" in relay_host else socket.AF_INET
        udp_sock = socket.socket(fam, socket.SOCK_DGRAM)
        started = time.perf_counter()
        udp_sock.sendto(pkt, (relay_host, relay_port))

        while True:
            left = deadline - time.perf_counter()
            if left <= 0:
                return False, None, f"UDP DNS timeout ({dns_server}:{dns_port})"
            udp_sock.settimeout(left)
            try:
                raw, _peer = udp_sock.recvfrom(4096)
            except socket.timeout:
                return False, None, f"UDP DNS timeout ({dns_server}:{dns_port})"
            except OSError as exc:
                return False, None, f"UDP error: {exc}"
            unpacked = unpack_socks5_udp(raw)
            if unpacked is None:
                continue
            _sh, _sp, payload = unpacked
            if len(payload) >= 12 and payload[:2] == txid_bytes and (payload[2] & 0x80) != 0:
                ms = max(1, int(round((time.perf_counter() - started) * 1000)))
                return True, ms, f"UDP DNS OK ({dns_server}:{dns_port})"
    except OSError as exc:
        return False, None, f"UDP error: {exc}"
    finally:
        if udp_sock is not None:
            try:
                udp_sock.close()
            except OSError:
                pass
        if tcp_sock is not None:
            try:
                tcp_sock.close()
            except OSError:
                pass


def probe_awg_tunnel(
    port: int,
    *,
    host: str = "127.0.0.1",
    timeout: float = 6.0,
    check_udp: bool = False,
    tls_targets: Sequence[tuple[str, int]] = REAL_TLS_TARGETS,
    ssl_context: Optional[ssl.SSLContext] = None,
    dns_server: str = "1.1.1.1",
    dns_port: int = 53,
    dns_qname: str = "cloudflare.com",
) -> dict[str, Any]:
    """Tier-2 End-to-End AmneziaWG / WireGuard tunnel verification through local SOCKS5.

    Runs HTTP quorum (DEEP_TARGETS) + real TLS handshake (probe_socks5_tls) + optional UDP DNS
    (probe_socks5_udp). ``ok`` is True ONLY when BOTH ``tcp_http_ok`` AND ``tls_ok`` are True.
    When ``check_udp=True``, ``udp_ok`` is reported honestly without falsely marking TCP/HTTPS
    down if an upstream bridge drops UDP.
    """
    total = max(0.5, float(timeout))
    http_timeout = min(total, max(0.5, total * 0.6))
    tls_timeout = min(total, max(0.5, total * 0.75))
    udp_timeout = min(total, max(0.5, total * 0.6))

    tcp_http_ok, http_msg = _deep_probe(host, int(port), http_timeout)
    if not tcp_http_ok:
        return {
            "ok": False,
            "tcp_http_ok": False,
            "tls_ok": False,
            "udp_ok": None,
            "ms": None,
            "stage": "http",
            "error": http_msg,
        }

    tls_ok, tls_ms, tls_msg = probe_socks5_tls(
        host, int(port), targets=tls_targets, timeout=tls_timeout, ssl_context=ssl_context
    )
    if not tls_ok:
        return {
            "ok": False,
            "tcp_http_ok": True,
            "tls_ok": False,
            "udp_ok": None,
            "ms": None,
            "stage": "tls",
            "error": tls_msg,
        }

    udp_ok: Optional[bool] = None
    udp_err = ""
    if check_udp:
        u_ok, _u_ms, u_msg = probe_socks5_udp(
            host, int(port), dns_server=dns_server, dns_port=dns_port,
            qname=dns_qname, timeout=udp_timeout,
        )
        udp_ok = bool(u_ok)
        if not udp_ok:
            udp_err = f"UDP warning: {u_msg}"

    return {
        "ok": True,
        "tcp_http_ok": True,
        "tls_ok": True,
        "udp_ok": udp_ok,
        "ms": tls_ms,
        "stage": "ok",
        "error": udp_err,
    }


def probe_socks5_tunnel(
    host: str,
    port: int,
    timeout: float = 2.5,
    deep: bool = False,
    require_tls: bool = False,
) -> Tuple[bool, str]:
    """Tests if the SOCKS5 proxy can successfully establish an outbound TCP tunnel.

    Returns (True, message) if tunnel is active, (False, reason) if broken. With deep=True the
    tunnel must also carry real requests/answers to DEEP_QUORUM providers (see module docstring).
    With require_tls=True a real TLS handshake through the tunnel must also succeed.
    """
    if deep:
        ok, msg = _deep_probe(host, port, timeout)
        if not ok:
            return False, msg
        if require_tls:
            tls_ok, _ms, tls_msg = probe_socks5_tls(host, port, timeout=max(timeout, 4.5))
            if not tls_ok:
                return False, f"TLS failed: {tls_msg}"
        return True, msg
    last_reason = "Upstream tunnel unreachable (timed out or refused)"
    for target_ip, target_port in TARGETS:
        try:
            s, why = _connect(host, port, target_ip, target_port, timeout)
        except (socket.timeout, OSError):
            continue
        except Exception as e:
            return False, str(e)
        if s is None:
            if why:
                return False, why
            continue                                   # target rejected: try the next one
        s.close()
        if require_tls:
            tls_ok, _ms, tls_msg = probe_socks5_tls(host, port, timeout=max(timeout, 4.5))
            if not tls_ok:
                return False, f"TLS failed: {tls_msg}"
        return True, "Tunnel active"
    return False, last_reason
