"""Fast SOCKS5 Upstream Tunnel Health Probe.

Two depths:

- shallow (default): SOCKS5 greeting + CONNECT to a fast IP (1.1.1.1 / 8.8.8.8). Cheap, catches a
  dead local listener or a zombie socket after sleep. It does NOT prove the upstream works: xray
  answers CONNECT with "succeeded" before it has reached the VLESS server, so a node whose server
  is down (or whose Reality handshake fails) still passes.
- deep: after CONNECT, exchange real bytes with the target through the tunnel (HTTP HEAD to
  1.1.1.1:80, else a DNS-over-TCP query to 8.8.8.8:53 / 1.1.1.1:53). Only an answer that came back
  through the upstream counts. Used for System_Proxy nodes (SystemProfile sets).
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

# Deep probe: (ip, port) - port 80 speaks HTTP, port 53 DNS over TCP
DEEP_TARGETS = [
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


def _recv_some(s: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = s.recv(n - len(buf))
        if not chunk:
            break
        buf += chunk
    return buf


def _exchange(s: socket.socket, target_port: int) -> bool:
    """Talk to the target through an established tunnel; True when a real answer came back."""
    if target_port == 80:
        s.sendall(_HTTP_HEAD)
        return _recv_some(s, 5) == b"HTTP/"
    s.sendall(_dns_query())
    head = _recv_some(s, 4)
    # length prefix, then the same query id
    return len(head) == 4 and head[2:4] == b"\x56\x32"


def probe_socks5_tunnel(host: str, port: int, timeout: float = 2.5, deep: bool = False) -> Tuple[bool, str]:
    """Tests if the SOCKS5 proxy can successfully establish an outbound TCP tunnel.

    Returns (True, message) if tunnel is active, (False, reason) if broken. With deep=True the
    tunnel must also carry a real request/answer to the target (see module docstring).
    """
    targets = DEEP_TARGETS if deep else TARGETS
    last_reason = "Upstream tunnel unreachable (timed out or refused)"
    for target_ip, target_port in targets:
        try:
            with socket.create_connection((host, port), timeout=timeout) as s:
                s.settimeout(timeout)
                # 1. SOCKS5 Greeting: 1 method (No Authentication)
                s.sendall(b"\x05\x01\x00")
                resp = s.recv(2)
                if resp != b"\x05\x00":
                    return False, f"Handshake rejected: {resp.hex() if resp else 'empty'}"

                # 2. SOCKS5 CONNECT Request (IPv4)
                ip_bytes = socket.inet_aton(target_ip)
                port_bytes = target_port.to_bytes(2, "big")
                req = b"\x05\x01\x00\x01" + ip_bytes + port_bytes
                s.sendall(req)

                reply = _recv_some(s, 10)
                if len(reply) < 2 or reply[1] != 0:
                    # Target rejected by the server: try the next one before declaring failure
                    continue
                if not deep:
                    return True, "Tunnel active"
                # 3. Deep: a real answer must come back through the upstream
                if _exchange(s, target_port):
                    return True, "Tunnel active (end-to-end)"
                last_reason = "Upstream does not answer (CONNECT accepted, no data through the tunnel)"
        except (socket.timeout, OSError):
            if deep:
                last_reason = "Upstream does not answer (CONNECT accepted, no data through the tunnel)"
            continue
        except Exception as e:
            return False, str(e)

    return False, last_reason
