"""Bridge / On-Bridge: vless2socks proxies used as the first hop of other proxies (SYSTEM_PROFILE_SPEC.md 15).

A proxy with the flag **Bridge** (system group 🌉 Bridge) can carry others. A proxy with the setting
**On-Bridge** does not dial its VLESS server from the host; its xray outbound goes through the
local SOCKS5 of a bridge (``sockopt.dialerProxy``):

    host_ip -> bridge (its VLESS server) -> On-Bridge proxy's VLESS server -> Vendor C

The exit IP of the On-Bridge proxy (what Claude and sites see) does not change: the bridge only
carries the encrypted connection to its server. The first bridge (Overview order) that is up and
has not failed the proxy is taken; when it does not carry the proxy, the next one is tried, and
after all of them the proxy goes direct. Both are set on the proxy: Overview right click and the
proxy's tab. The mode through the system tunnel (Happ, Throne) was dropped on 02.11.2026: Happ sent
our servers "direct" through its own NAT, which failed under 235 nodes.

Also here: reading the Windows default routes, used to find the physical adapter that xray
outbounds are bound to (``sendThrough``) when they do not go through a bridge.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Iterable, Optional

#: Former Options list of bridge ports (02.11.2026); moved once into the Bridge flag (gui._migrate_bridge_ports)
SETTING_PORTS = "bridge_ports"
OUTBOUND_TAG = "bridge-hop"

_LOCAL_PREFIXES = ("127.", "169.254.")


# ── bridge ports ─────────────────────────────────────────────
def parse_ports(raw) -> list[int]:
    """'1191, 1192 1193' / [1191, ...] -> [1191, 1192, 1193] (order kept, duplicates and junk dropped)."""
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").replace(";", ",").replace(" ", ",").split(",")
    ports: list[int] = []
    for item in items:
        try:
            port = int(str(item).strip())
        except ValueError:
            continue
        if 1 <= port <= 65535 and port not in ports:
            ports.append(port)
    return ports


def format_ports(ports: Iterable[int]) -> str:
    return ", ".join(str(p) for p in ports)


def pick_port(ports: list[int], own_port: int, failed: Iterable[int], state) -> Optional[int]:
    """The bridge for a node: the first listed port that is not the node itself, has not failed it,
    and whose node is up (state(port) -> "up" | "starting" | "down" | None when no such node).
    A bridge still starting is taken only when none is up. None: no bridge left - go direct."""
    failed = set(failed)
    candidates = [p for p in ports if p != own_port and p not in failed]
    for wanted in ("up", "starting"):
        for p in candidates:
            if state(p) == wanted:
                return p
    return None


def preferred_ports(ports: list[int], preferred: Optional[int], strict: bool = False) -> list[int]:
    """The bridge choice of an On-Bridge proxy (SYSTEM_PROFILE_SPEC.md 15.4): the chosen bridge first, then
    the others in Overview order; strict - only the chosen one (when it fails the proxy goes direct).
    No choice, or the chosen proxy is no longer a bridge -> the list as it is (auto)."""
    if preferred is None or int(preferred) not in ports:
        return list(ports)
    preferred = int(preferred)
    return [preferred] if strict else [preferred] + [p for p in ports if p != preferred]


def via_value(port: int) -> str:
    return f"127.0.0.1:{port}"


def outbound(via: str) -> dict:
    """The SOCKS5 outbound to the bridge node's local port."""
    host, _, port = via.rpartition(":")
    return {"tag": OUTBOUND_TAG, "protocol": "socks",
            "settings": {"servers": [{"address": host or "127.0.0.1", "port": int(port)}]}}


# ── Windows default routes ──────────────────────────────────
@dataclass
class Route:
    mask: str
    gateway: str
    iface: str


def parse_default_routes(out: str) -> list[Route]:
    """IPv4 routes whose destination is 0.0.0.0 (the default one and split halves like 0/1)."""
    routes: list[Route] = []
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1].count(".") == 3:
            routes.append(Route(parts[1], parts[2], parts[3]))
    return routes


def tunnel_interfaces(out: str) -> list[str]:
    """Interface IPs that look like a system tunnel (Happ, Throne...): they own a split default route
    (0.0.0.0/1, /5...) or an on-link default route; plus the Throne/sing-tun range 172.19.x."""
    found: list[str] = []
    for r in parse_default_routes(out):
        if r.iface.startswith(_LOCAL_PREFIXES):
            continue
        if r.mask != "0.0.0.0" or not r.gateway[:1].isdigit() or r.iface.startswith("172.19."):
            if r.iface not in found:
                found.append(r.iface)
    return found


def physical_interface(out: str) -> Optional[str]:
    """IP of the physical adapter: a full default route with a real gateway that is not a tunnel.
    (Not simply the first 0.0.0.0/0 line: Happ adds its own 10.6.7.2 -> 10.6.7.1 one, order varies.)"""
    tunnels = set(tunnel_interfaces(out))
    for r in parse_default_routes(out):
        if r.mask != "0.0.0.0" or not r.gateway[:1].isdigit():
            continue
        if r.iface in tunnels or r.iface.startswith(_LOCAL_PREFIXES + ("172.19.",)):
            continue
        return r.iface
    return None


def fetch_host_ip(timeout: float = 10.0) -> str:
    """Public IP of the physical adapter, as the killswitch measures it (blocking, network)."""
    from .ipcheck import fetch_ip_direct

    try:
        ip, _service, _err = asyncio.run(fetch_ip_direct(timeout=timeout))
        return ip
    except Exception:
        return ""


# ── quick pick: which bridge reaches the On-Bridge proxy's server (SYSTEM_PROFILE_SPEC.md 15) ──
def reaches_server(bridge_port: int, host: str, port: int, sni: str = "", tls: bool = True,
                   timeout: float = 4.0, bridge_host: str = "127.0.0.1", socks: bool = False) -> bool:
    """Through the bridge's local SOCKS5: CONNECT to the server, then (TLS / Reality) a TLS handshake
    with the server's SNI, or (socks upstream) a SOCKS5 greeting the server has to answer. xray answers
    CONNECT before it reaches the upstream, so only an answer of the server itself proves the bridge
    carries traffic to it (04.11.2026: socks upstreams used to pass on the CONNECT reply alone, so a dead
    bridge looked fine). Plain VLESS without TLS: the CONNECT reply has to do."""
    return measure_server(bridge_port, host, port, sni, tls, timeout, bridge_host, socks) is not None


_PROBE_SSL_CTX = None


def _probe_ssl_context():
    """One shared client context for the handshake probes (no verification, so no CA store).

    18.11.2026: ssl.create_default_context() per probe re-read the whole Windows certificate store each time -
    py-spy on the chains mod: ~80% of its CPU in SSLContext._load_windows_store_certs, the mod pinned at one core
    (GIL), its probes took 8 s instead of 0.5 s, every unit of "Главный узел" failed its 6 s timeout, the front went
    to block and the system TUN (all traffic of Chrome) went dead. An SSLContext is safe to share between threads."""
    global _PROBE_SSL_CTX
    ctx = _PROBE_SSL_CTX
    if ctx is None:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        _PROBE_SSL_CTX = ctx
    return ctx


def _no_time_wait(sock) -> None:
    """SO_LINGER {on, 0}: close() of a probe socket resets the connection instead of leaving it in TIME_WAIT.

    18.11.2026: the probes of the chains mod (every failover unit every 2 s, 6+ connections each) kept ~1.5-3k of the
    12k TIME_WAIT sockets on the loopback against the 16k ephemeral ports (netstat) - every bind / connect of every
    process (the 113 xray too) gets slower near that edge, and an exhausted range fails probes for nothing. A probe
    socket is closed only when its answer is already read (or the probe is given up), so nothing is lost by it."""
    import os
    import socket
    import struct
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if os.name == "nt" else "ii", 1, 0))
    except (OSError, AttributeError, ValueError):
        pass


def measure_server(bridge_port: int, host: str, port: int, sni: str = "", tls: bool = True,
                   timeout: float = 4.0, bridge_host: str = "127.0.0.1", socks: bool = False) -> Optional[float]:
    """reaches_server with the time it took (seconds), None when the bridge does not reach the server."""
    import socket
    import ssl
    import time

    started = time.monotonic()
    try:
        s = socket.create_connection((bridge_host, bridge_port), timeout=timeout)
    except OSError:
        return None
    try:
        _no_time_wait(s)
        s.settimeout(timeout)
        s.sendall(b"\x05\x01\x00")
        if s.recv(2) != b"\x05\x00":
            return False
        name = host.encode("idna")
        s.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + int(port).to_bytes(2, "big"))
        reply = s.recv(10)
        if len(reply) < 2 or reply[1] != 0:
            return None
        if socks:
            # the upstream SOCKS5 server must answer a greeting (no auth / user-pass): version byte 5
            s.sendall(b"\x05\x02\x00\x02")
            if s.recv(2)[:1] != b"\x05":
                return None
            return time.monotonic() - started
        if not tls:
            return time.monotonic() - started
        ctx = _probe_ssl_context()
        with ctx.wrap_socket(s, server_hostname=sni or host, do_handshake_on_connect=False) as t:
            t.do_handshake()
        return time.monotonic() - started
    except (OSError, ssl.SSLError, ValueError):
        return None
    finally:
        try:
            s.close()
        except OSError:
            pass


def quick_pick(bridge_ports: list, host: str, port: int, sni: str = "", tls: bool = True,
               timeout: float = 4.0, socks: bool = False) -> dict:
    """All bridges at once (a few seconds in total): {bridge_port: reaches the server}."""
    return {p: t is not None for p, t in measure_all(bridge_ports, host, port, sni, tls, timeout, socks).items()}


def measure_all(bridge_ports: list, host: str, port: int, sni: str = "", tls: bool = True,
                timeout: float = 4.0, socks: bool = False) -> dict:
    """All bridges at once: {bridge_port: seconds to reach the server, None - does not reach it}."""
    from concurrent.futures import ThreadPoolExecutor

    if not bridge_ports:
        return {}
    with ThreadPoolExecutor(max_workers=min(8, len(bridge_ports)), thread_name_prefix="bridge-pick") as pool:
        results = list(pool.map(lambda p: measure_server(p, host, port, sni, tls, timeout, socks=socks),
                                bridge_ports))
    return dict(zip(bridge_ports, results))


def best_bridge(latencies: dict, current: Optional[int], preferred: Optional[int] = None,
                slower: float = 1.8, margin: float = 0.7) -> Optional[int]:
    """Auto-rotation of an On-Bridge node (04.11.2026): the bridge it should ride, given measured latencies
    {port: seconds | None}. Keeps the current bridge while it works and is not much slower than the best
    (hysteresis: `slower` times AND `margin` seconds slower), so a node is not restarted for noise. The
    user's preferred bridge wins while it works within the same tolerance. None: no bridge works."""
    good = {p: t for p, t in latencies.items() if t is not None}
    if not good:
        return None
    best = min(good, key=lambda p: good[p])

    def fine(p) -> bool:
        return p in good and not (good[p] > good[best] * slower and good[p] - good[best] > margin)

    if preferred is not None and fine(preferred):
        return preferred
    if current is not None and fine(current):
        return current
    return best


def server_of(url: str):
    """(host, port, sni, tls) of a vless / socks proxy URL, None when it cannot go through a bridge."""
    try:
        from .url import SocksServer, VlessServer, parse_proxy_url
        srv = parse_proxy_url(url, strict=False)
    except Exception:
        return None
    if isinstance(srv, VlessServer):
        tls = str(srv.security or "").lower() in ("tls", "reality", "xtls")
        return srv.address, int(srv.port), srv.sni or "", tls
    if isinstance(srv, SocksServer):
        return srv.address, int(srv.port), "", False
    return None


def socks_upstream(url: str) -> bool:
    """The node's server is a SOCKS5 proxy (its probe through a bridge speaks SOCKS5 to it)."""
    try:
        from .url import SocksServer, parse_proxy_url
        return isinstance(parse_proxy_url(url, strict=False), SocksServer)
    except Exception:
        return False
