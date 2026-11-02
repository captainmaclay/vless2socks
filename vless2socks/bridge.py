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
