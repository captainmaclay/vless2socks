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

import socket
import struct
from typing import Tuple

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

# Ping targets of server_health.probe_via_socks (the round trip through the server, no DNS in the time):
# (ip, port) - port 80 speaks HTTP, port 53 DNS over TCP. NOT a health verdict - an interceptor answers them
# (13.11.2026), the verdict is the deep probe above.
PING_TARGETS = [
    ("1.1.1.1", 80),
    ("8.8.8.8", 53),
    ("1.1.1.1", 53),
]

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
    the greeting was refused (the proxy is wrong, other targets will not help), "" - this target was refused."""
    s = socket.create_connection((host, port), timeout=timeout)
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
    from concurrent.futures import ThreadPoolExecutor, as_completed

    need = min(DEEP_QUORUM, len(DEEP_TARGETS))
    passed: list = []
    failed = 0
    ex = ThreadPoolExecutor(max_workers=len(DEEP_TARGETS))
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
        ex.shutdown(wait=False, cancel_futures=True)


def probe_socks5_tunnel(host: str, port: int, timeout: float = 2.5, deep: bool = False) -> Tuple[bool, str]:
    """Tests if the SOCKS5 proxy can successfully establish an outbound TCP tunnel.

    Returns (True, message) if tunnel is active, (False, reason) if broken. With deep=True the
    tunnel must also carry real requests/answers to DEEP_QUORUM providers (see module docstring).
    """
    if deep:
        return _deep_probe(host, port, timeout)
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
        return True, "Tunnel active"
    return False, last_reason
