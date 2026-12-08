"""Runtime of a proxy chain (MODS_CONTRACT.md, "Mod chains (Chains)", Runtime): the xray config of a chain, the
chain's xray process, probes.

One xray per running chain: outbound `hop1` = socks to the local port of the running hop-1 node; outbound `hop<k>`
(k >= 2) = the proxy of hop k built from its URL and dialled through `hop<k-1>` (sockopt.dialerProxy). Inbounds:
`chain-in` (socks, UDP on) on the chain port, `chain-http` on port + HTTP_OFFSET, and `probe-<k>` -> `hop<k>`: a
probe through probe-k tests the chain up to hop k (the globe of every hop).

Exit-node mode (a busy WireGuard exit, MODS_CONTRACT "Exit node"): `hop<N>` = socks to the local port of the exit
NODE (no dialerProxy) and the inbound `bridge-in` (socks, UDP on) on the bridge port goes to `hop<N-1>`: the node
dials its WireGuard server through it (On-Bridge through the chain) and keeps its own socket and key.

Socket hops (decision of the user 09.11.2026, hop "socket"): `hop<k>` = socks to the local port of a RUNNING node
(any proto) without dialerProxy - the node keeps its own route (direct or its own On-Bridge chain) and its key;
the hops after it are dialled through it. An auto-pick candidate "socket:<port>" is the same for a candidate.

The config holds the keys of hops 2..N: it is written only to runtime/mods/chains/<id>/config.json, removed on
stop, never logged; error texts are cut and masked.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlsplit

from .noconsole import no_window_kwargs
from .url import AmneziaWGServer, ConfigError, OpenVPNServer, SocksServer, VlessServer, WireGuardServer, parse_proxy_url
from .xray import config_builder

__all__ = ["ChainError", "build_chain_config", "signature", "free_port", "ChainProcess", "kill_orphans", "probe",
           "exit_ip", "HTTP_OFFSET", "PROBE_URL", "SOCKET_SCHEME", "socket_url", "PRIVATE_PREFIX", "server_dest",
           "BLOCK_TAG"]

HTTP_OFFSET = 10000                      # == chains_model.HTTP_OFFSET (no import: chains_model is a root module)
PROBE_HOST = "www.gstatic.com"
PROBE_PATH = "/generate_204"
PROBE_URL = f"http://{PROBE_HOST}{PROBE_PATH}"
# probe(): one answering host is not "the path works". A half-dead tunnel (13.11.2026: AmneziaWG server gone,
# the old mihomo still let www.gstatic.com and 1.1.1.1 through and nothing else) passed the single-target probe
# for hours - the failover never switched. Now: hosts of independent providers, PROBE_QUORUM must answer.
# (host, path, expected status code, a text the body must contain or "")
PROBE_TARGETS = (
    (PROBE_HOST, PROBE_PATH, "204", ""),
    ("www.msftconnecttest.com", "/connecttest.txt", "200", "Microsoft Connect Test"),
    ("captive.apple.com", "/hotspot-detect.html", "200", "Success"),
)
PROBE_QUORUM = 2
# ...and the quorum is not enough either (13.11.2026, chain-20 :1906): the half-dead AmneziaWG units passed all
# three connectivity-check hosts above (204 / 200 / 200) while Discord, google, github, wikipedia - every real site -
# timed out; the failover kept the broken unit active and Discord did not load. Connectivity-check hosts are
# exactly what such a tunnel lets through. Now a real site must answer too: a TLS handshake (host by name - the
# exit resolves it) with ONE of these (different providers; reachable from Russia and abroad).
REAL_TARGETS = ("github.com", "www.microsoft.com", "www.wikipedia.org")
START_TIMEOUT_S = 5.0                    # the chain-in port must open within this
STOP_TIMEOUT_S = 3.0
CONFIG_NAME = "config.json"
PID_NAME = "pid"
LOG_NAME = "xray.log"

_SNIFFING = {"enabled": True, "destOverride": ["http", "tls", "quic"], "routeOnly": False}


class ChainError(RuntimeError):
    """A chain cannot be built or started; the message (Russian) says why and holds no secrets."""


# ── config ──
_OWN_PROCESS_SCHEMES = (("amneziawg://", "AmneziaWG"), ("awg://", "AmneziaWG"), ("openvpn://", "OpenVPN"),
                        ("ovpn://", "OpenVPN"))


def _hop_outbound(k: int, url: str) -> dict:
    lower = str(url or "").strip().lower()
    for scheme, title in _OWN_PROCESS_SCHEMES:
        if lower.startswith(scheme):
            raise ChainError(f"звено {k}: {title} работает в своём процессе - только первым звеном")
    try:
        server = parse_proxy_url(url, strict=False)
    except (ConfigError, ValueError, OSError):
        raise ChainError(f"звено {k}: ссылка прокси не разбирается") from None
    if isinstance(server, AmneziaWGServer):
        raise ChainError(f"звено {k}: AmneziaWG работает в своём процессе - только первым звеном")
    if isinstance(server, OpenVPNServer):
        raise ChainError(f"звено {k}: OpenVPN работает в своём процессе - только первым звеном")
    if isinstance(server, SocksServer):
        out = config_builder._socks_outbound(server)
    elif isinstance(server, WireGuardServer):
        out = config_builder._wireguard_outbound(server)
        wg_s = out.setdefault("settings", {})
        cur_mtu = int(wg_s.get("mtu") or 0)
        if cur_mtu <= 0 or cur_mtu > 1280:
            wg_s["mtu"] = 1280
    elif isinstance(server, VlessServer):
        out = config_builder._vless_outbound(server)
    else:
        raise ChainError(f"звено {k}: тип прокси не поддерживается в цепочке")
    out["tag"] = f"hop{k}"
    out.pop("sendThrough", None)
    stream = out.setdefault("streamSettings", {})
    stream.setdefault("sockopt", {})["dialerProxy"] = f"hop{k - 1}"
    return out


SOCKET_SCHEME = "socket:"                # an auto-pick candidate "socket:<port>": the local socket of a running node


def socket_url(port: int) -> str:
    """The auto-pick candidate form of a running node used through its own local socket (no secrets in it)."""
    return f"{SOCKET_SCHEME}{int(port)}"


def _socket_cand_port(url: Any) -> int:
    """The port of a "socket:<port>" candidate, 0 - an ordinary proxy URL."""
    text = str(url or "").strip()
    if not text.lower().startswith(SOCKET_SCHEME) or text.lower().startswith(SOCKET_SCHEME + "//"):
        return 0
    try:
        port = int(text[len(SOCKET_SCHEME):])
    except ValueError:
        return -1
    return port if 1 <= port <= 65535 else -1


def _socket_outbound(tag: str, port: int) -> dict:
    """A socks outbound to the local socket of a running node: no dialerProxy - the node keeps its own route."""
    return {"tag": tag, "protocol": "socks", "settings": {"servers": [{"address": "127.0.0.1", "port": int(port)}]}}


CHAIN_CONN_IDLE_S = 45
PROBE_CONN_IDLE_S = 15
PROBE_USER_LEVEL = 1


def chain_policy() -> dict:
    """Xray policy levels for chain processes: cut idle connIdle from Xray's 300 s default so
    observatory / probe keep-alive sockets do not accumulate into hundreds of ESTABLISHED ports
    on shared chains (:1914 / :1906), while keeping real user traffic (WG 25 s, Discord ~41 s) intact."""
    return {
        "levels": {
            "0": {"handshake": 4, "connIdle": CHAIN_CONN_IDLE_S, "uplinkOnly": 2, "downlinkOnly": 5},
            str(PROBE_USER_LEVEL): {"handshake": 4, "connIdle": PROBE_CONN_IDLE_S, "uplinkOnly": 1, "downlinkOnly": 2},
        }
    }


def _socks_in(tag: str, port: int, udp: bool, sniff: bool = True, user_level: Optional[int] = None) -> dict:
    settings: dict = {"auth": "noauth", "udp": bool(udp), "ip": "127.0.0.1"}
    if user_level is not None:
        settings["userLevel"] = int(user_level)
    inbound = {"tag": tag, "listen": "127.0.0.1", "port": int(port), "protocol": "socks",
               "settings": settings}
    if sniff:
        inbound["sniffing"] = copy.deepcopy(_SNIFFING)
    return inbound


# ── bridge-in: only to the server of the node that dials through it (SYSTEM_PROFILE_SPEC.md 15.7) ──
BLOCK_TAG = "block"


def server_dest(url: str) -> tuple[str, int]:
    """(host, port) of the proxy server in a proxy link - where the node dials through the chain's bridge-in.
    ChainError (no secrets in it) when the link has no server."""
    try:
        server = parse_proxy_url(url, strict=False)
        host, port = str(server.address or "").strip().strip("[]"), int(server.port)
    except (ConfigError, ValueError, OSError, AttributeError, TypeError):
        try:                                      # a link the parser refuses: its authority host:port still counts
            parts = urlsplit(str(url or "").strip())
            host, port = str(parts.hostname or ""), int(parts.port or 0)
        except (ValueError, TypeError):
            raise ChainError("нет адреса сервера узла для моста цепочки") from None
    if not host or not 1 <= port <= 65535:
        raise ChainError("нет адреса сервера узла для моста цепочки")
    return host.lower(), port


#: bridge_dests entry "anything": the bridge port carries all the node's traffic (a WireGuard split tunnel node)
ANY_DEST = ("*", 0)


def split_tunnel_url(url: str) -> bool:
    """A WireGuard link (not AmneziaWG) with AllowedIPs short of 0.0.0.0/0: such a node sends everything outside
    AllowedIPs through its bridge (xray config_builder, decision of the user 17.11.2026) - the chain's bridge-in
    lets it out with the bridge's IP (ANY_DEST) instead of the 15.7 lock."""
    try:
        server = parse_proxy_url(url, strict=False)
    except Exception:                             # noqa: BLE001 - a bad link keeps the lock
        return False
    if not isinstance(server, WireGuardServer) or isinstance(server, AmneziaWGServer):
        return False
    allowed = {str(a).strip() for a in (getattr(server, "allowed_ips", None) or [])}
    return bool(allowed) and not allowed & {"0.0.0.0/0", "::/0"}


def server_key(url: str) -> str:
    """A short hash of the node's server host:port (no secret in it): two nodes with one key dial the same server
    (I3 by server, decision of the user 10.11.2026). "" - no server in the link."""
    try:
        host, port = server_dest(url)
    except ChainError:
        return ""
    return hashlib.sha1(f"{host}:{port}".encode("utf-8")).hexdigest()[:12]


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _resolve(host: str, port: int) -> list[str]:
    """The addresses a host name has now (a WireGuard / AmneziaWG endpoint is dialled by IP); [] on failure."""
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (OSError, UnicodeError):
        return []
    return sorted({str(info[4][0]).split("%", 1)[0] for info in infos})


def _bridge_rules(tag: str, hop_tag: str, dests: list) -> list[dict]:
    """bridge-in `tag` -> `hop_tag` only for the node's server (host:port; a host name also by the IPs it resolves
    to now), everything else -> blackhole: the bridge's exit IP never reaches anyone but the node's server."""
    by_port: dict[int, tuple[set, set]] = {}
    if tuple(ANY_DEST) in {tuple(d) for d in dests}:   # split tunnel WireGuard node: everything to the hop
        return [{"type": "field", "inboundTag": [tag], "outboundTag": hop_tag}]
    for host, port in dests:
        ips, names = by_port.setdefault(int(port), (set(), set()))
        if _is_ip(host):
            ips.add(host)
        else:
            names.add(host)
            ips.update(_resolve(host, int(port)))
    rules = []
    for port, (ips, names) in sorted(by_port.items()):
        if ips:
            rules.append({"type": "field", "inboundTag": [tag], "ip": sorted(ips), "port": str(port),
                          "outboundTag": hop_tag})
        if names:
            rules.append({"type": "field", "inboundTag": [tag], "domain": [f"full:{n}" for n in sorted(names)],
                          "port": str(port), "outboundTag": hop_tag})
    rules.append({"type": "field", "inboundTag": [tag], "outboundTag": BLOCK_TAG})
    return rules


def _bridge_dests_of(bridge_dests: Optional[dict], i: int) -> list:
    raw = (bridge_dests or {}).get(i) or (bridge_dests or {}).get(str(i)) or []
    out = []
    for item in raw:
        try:
            host, port = str(item[0]).strip().strip("[]").lower(), int(item[1])
        except (TypeError, ValueError, IndexError):
            raise ChainError(f"звено {i + 1}: неверный адрес сервера для моста цепочки") from None
        if (host, port) == ANY_DEST:
            out.append(ANY_DEST)
            continue
        if not host or not 1 <= port <= 65535:
            raise ChainError(f"звено {i + 1}: неверный адрес сервера для моста цепочки")
        out.append((host, port))
    if not out:                                   # fail closed: no open bridge port
        raise ChainError(f"звено {i + 1}: нет адреса сервера для моста цепочки")
    return out


def build_chain_config(chain: dict, hop1_port: int, urls: list[str], probe_ports: list[int],
                       exit_port: Optional[int] = None, bridge_port: Optional[int] = None,
                       node_hop: Optional[int] = None, candidates: Optional[dict] = None,
                       socket_ports: Optional[dict] = None, reserve_bridges: Optional[dict] = None,
                       bridge_dests: Optional[dict] = None, parallel: Optional[dict] = None) -> dict:
    """The xray config of a chain. `urls` - the URLs of the DIALLED hops 2..N in order (not the node hop, not the
    socket hops); `probe_ports` - one per hop.
    Socket hops (`socket_ports` - {hop index 1..N-1: local port of the running node}, decision of the user
    09.11.2026): such a hop is a socks outbound to the node's own socket (no dialerProxy - the node keeps its own
    route and key), the hops after it are dialled through it as usual.
    Node mode (`exit_port` - the local port of the node, `bridge_port` - the chain's bridge port, `node_hop` - the
    index 1..N-1 of the hop that is the node; None - the exit, N-1): `urls` are those of the OTHER hops 2..N; the
    node hop is a socks outbound to the node's socket (no dialerProxy), `bridge-in` goes to the hop before it (the
    node dials its WireGuard server through it), the hops after it are dialled through the node.
    Auto-pick (`candidates` - {hop index (1..N-1): [(url, probe port), ...]}): every pool candidate of that hop gets
    an outbound `hop<i+1>c<j>` dialled through the hop before it and a probe inbound `cand-<i+1>-<j>` - the Watcher
    measures them without a second process and picks the live one with the lowest ping. A candidate URL
    "socket:<port>" (socket_url) is a running node through its own socket: a socks outbound to that port without
    dialerProxy.
    Reserved hops (decision of the user 09.11.2026, hop "reserve"): a WireGuard proxy / candidate is dialled by its
    URL as any hop; an AmneziaWG one runs in a PRIVATE mihomo of the chain (vless2socks.chain_awg) and is given as
    "socket:<its port>" (socket_ports for the hop itself, a "socket:" candidate). That mihomo reaches its server
    through the hops before: `reserve_bridges` - {hop index i (1..N-1): local port} -> a socks inbound (UDP on)
    `bridge-in` (`bridge-in-<i+1>` when the chain has a node hop or several such hops) routed to `hop<i>`.
    Bridge ports are closed to anything but the server (SYSTEM_PROFILE_SPEC.md 15.7): `bridge_dests` - {index i of
    the hop that dials through a bridge port (the node hop, a reserved hop): [(host, port), ...] of its server(s)
    (server_dest)}; that bridge inbound goes to the hop before only for these, everything else -> blackhole
    `block`; no sniffing on it (the route is by the real target). No servers for a bridge port - ChainError.
    Parallel reserve nodes of a hop ("Резервный узел", decision of the user 18.11.2026; `parallel` - {hop index i
    (0..N-1): {"probe": probe port of the hop's own proxy, "members": [(url, probe port), ...]}}): see
    _add_levels - the hop becomes a LEVEL of 1 + len(members) outbounds: the hop's own proxy first, the reserves in
    order only while it is dead (priority failover, 18.11.2026)."""
    hops = list((chain or {}).get("hops") or [])
    n = len(hops)
    if not n:
        raise ChainError("в цепочке нет звеньев")
    try:
        port = int(chain.get("port") or 0)
        hop1_port = int(hop1_port)
    except (TypeError, ValueError):
        raise ChainError("у цепочки нет порта") from None
    if not 1 <= port <= 65535 - HTTP_OFFSET:
        raise ChainError("у цепочки нет порта")
    if not 1 <= hop1_port <= 65535:
        raise ChainError("bridge1: нет локального порта")
    urls = list(urls or [])
    probe_ports = [int(p) for p in probe_ports or []]
    exit_mode = bool(exit_port)
    ni = 0
    if exit_mode:
        if n < 2:
            raise ChainError("выход-узел: в цепочке нужно хотя бы 2 звена")
        ni = n - 1 if node_hop in (None, 0) else int(node_hop)
        if not 1 <= ni <= n - 1:
            raise ChainError("узел-звено: неверный номер звена")
        try:
            exit_port, bridge_port = int(exit_port), int(bridge_port or 0)
        except (TypeError, ValueError):
            raise ChainError("выход-узел: нет порта моста") from None
        if not 1 <= exit_port <= 65535:
            raise ChainError("выход: нет локального порта узла")
        if not 1 <= bridge_port <= 65535:
            raise ChainError("выход-узел: нет порта моста")
    sockets: dict[int, int] = {}
    for i, sp in (socket_ports or {}).items():
        try:
            i, sp = int(i), int(sp)
        except (TypeError, ValueError):
            raise ChainError("звено через сокет узла: неверные данные") from None
        if not 1 <= i <= n - 1 or (exit_mode and i == ni):
            raise ChainError(f"звено через сокет узла: неверное звено {i + 1}")
        if not 1 <= sp <= 65535:
            raise ChainError(f"звено {i + 1}: нет локального порта узла")
        sockets[i] = sp
    need = n - 1 - (1 if exit_mode else 0) - len(sockets)
    if len(urls) != need:
        raise ChainError(f"нужно ссылок прокси: {need}, дано: {len(urls)}")
    if len(probe_ports) != n:
        raise ChainError(f"нужно портов проверки: {n}, дано: {len(probe_ports)}")

    outbounds = [{"tag": "hop1", "protocol": "socks",
                  "settings": {"servers": [{"address": "127.0.0.1", "port": hop1_port}]}}]
    rest = iter(urls)
    for k in range(2, n + 1):
        if exit_mode and k - 1 == ni:     # the node itself: its own socket, it dials through bridge-in
            outbounds.append({"tag": f"hop{k}", "protocol": "socks",
                              "settings": {"servers": [{"address": "127.0.0.1", "port": exit_port}]}})
        elif k - 1 in sockets:            # a running node through its own socket (its own route)
            outbounds.append(_socket_outbound(f"hop{k}", sockets[k - 1]))
        else:                           # dialled through the previous hop (the node, after the node hop)
            outbounds.append(_hop_outbound(k, next(rest)))

    http_in = {"tag": "chain-http", "listen": "127.0.0.1", "port": port + HTTP_OFFSET, "protocol": "http",
               "settings": {}, "sniffing": {"enabled": True, "destOverride": ["http", "tls"], "routeOnly": False}}
    inbounds = [_socks_in("chain-in", port, True), http_in]
    rules = [{"type": "field", "inboundTag": ["chain-in", "chain-http"], "outboundTag": f"hop{n}"}]
    bridge_rules: list[dict] = []                 # after the probe / candidate rules: their own inbounds
    if exit_mode:
        inbounds.append(_socks_in("bridge-in", bridge_port, True, sniff=False))
        bridge_rules += _bridge_rules("bridge-in", f"hop{ni}", _bridge_dests_of(bridge_dests, ni))
    rbridges: dict[int, int] = {}
    for i, bp in (reserve_bridges or {}).items():
        try:
            i, bp = int(i), int(bp)
        except (TypeError, ValueError):
            raise ChainError("резервное звено: неверный порт моста") from None
        if not 1 <= i <= n - 1 or not 1 <= bp <= 65535:
            raise ChainError(f"резервное звено {i + 1}: неверный порт моста")
        if exit_mode and bp == bridge_port:
            raise ChainError(f"резервное звено {i + 1}: порт моста занят звеном-узлом")
        rbridges[i] = bp
    for i, bp in sorted(rbridges.items()):
        tag = "bridge-in" if not exit_mode and len(rbridges) == 1 else f"bridge-in-{i + 1}"
        inbounds.append(_socks_in(tag, bp, True, sniff=False))
        bridge_rules += _bridge_rules(tag, f"hop{i}", _bridge_dests_of(bridge_dests, i))
    for k, p in enumerate(probe_ports, 1):
        inbounds.append(_socks_in(f"probe-{k}", p, False, user_level=PROBE_USER_LEVEL))
        rules.append({"type": "field", "inboundTag": [f"probe-{k}"], "outboundTag": f"hop{k}"})
    for i, items in sorted((candidates or {}).items()):
        i = int(i)
        if not 1 <= i <= n - 1:
            raise ChainError(f"кандидаты автоподбора: неверное звено {i + 1}")
        for j, (url, cport) in enumerate(items, 1):
            sp = _socket_cand_port(url)
            if sp < 0:
                raise ChainError(f"кандидаты автоподбора: звено {i + 1}: неверный порт сокета узла")
            if sp:                                              # a running node: its own socket, no dialerProxy
                out = _socket_outbound(f"hop{i + 1}c{j}", sp)
            else:
                out = _hop_outbound(i + 1, url)
            out["tag"] = f"hop{i + 1}c{j}"                      # dialled through hop<i> like the hop itself
            outbounds.append(out)
            inbounds.append(_socks_in(f"cand-{i + 1}-{j}", int(cport), False, user_level=PROBE_USER_LEVEL))
            rules.append({"type": "field", "inboundTag": [f"cand-{i + 1}-{j}"], "outboundTag": out["tag"]})
    observatory = _add_levels(parallel, n, ni if exit_mode else -1, sockets, inbounds, outbounds, rules)
    if bridge_rules:
        rules += bridge_rules
        outbounds.append({"tag": BLOCK_TAG, "protocol": "blackhole", "settings": {"response": {"type": "none"}}})
    # the last hop is a node through its own socket (the exit node, a socket hop): probe() of the chain port and of
    # probe-N asks what that node lets through (a split-tunnel WireGuard node - its own subnets, 17.11.2026)
    last = exit_port if exit_mode and ni == n - 1 else sockets.get(n - 1)
    is_split_exit = bool(
        exit_mode and ni == n - 1
        and tuple(ANY_DEST) in {tuple(d) for d in _bridge_dests_of(bridge_dests, ni)}
    )
    _note_exit_node([port] + probe_ports + [int(p) for items in (candidates or {}).values() for _u, p in items],
                    [port, probe_ports[-1]], last, split_exit=is_split_exit)
    out = {
        # no access log: it would list every site visited; warnings only
        "log": {"loglevel": "warning", "access": "none"},
        "policy": chain_policy(),
        "inbounds": inbounds,
        "outbounds": outbounds,
        "routing": {"domainStrategy": "AsIs", "rules": rules},
    }
    if observatory is not None:
        out["routing"]["balancers"] = observatory.pop("balancers")
        out["observatory"] = observatory
    return out


# ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
# Priority failover (decision of the user 18.11.2026, after chain-16: a leastPing level sent ALL the traffic through
# the faster reserve KAZAKHSTAN 4 instead of the main USA node - the exit country changed): the hop's own proxy
# carries the traffic always; reserve 1, 2, 3 - in this order, only while every member before it is dead; back to the
# main one as soon as it answers again. No balancing by speed.
LEVEL_PREFIX = "lvl-"                    # the loopback inbound tag / balancer tag of a level: lvl-<k>[-<r>]
# observatory pause between rounds: a dead member leaves within this + the probe (refused - at once, silence -
# xray's 5 s) - as the ~2 s tick of the sub-chain switch / the main node probe (chains_units.TICK_S). 19.11.2026: was
# 30 s for a few hours (CPU), back to 2 s (user: failover over CPU); later 19.11.2026 max -> 5 s (CPU measure: 2 s
# cost ~7-12 % over 20 units); process exits also wake the mod (EXIT_HOOKS)
PAR_PROBE_INTERVAL = "5s"                # preset "max"; the config takes chain_speed.observatory_interval() (the
                                         # speed preset of ⚙, 19.11.2026) - on the next start of the chain's xray
PAR_STRATEGY = "random"                  # one member per balancer: random over [it] = it while the observatory says
                                         # alive; with a fallbackTag xray filters by the observatory (26.10.21)
PAR_MEMBER = "p"                         # hop<k>p0 - the hop's own proxy, hop<k>p<j> - parallel reserve node j


def par_tag(k: int, j: int) -> str:
    """The outbound of member j of level k (1-based hop number): j 0 - the hop's own proxy."""
    return f"hop{int(k)}{PAR_MEMBER}{int(j)}"


def level_tag(k: int, r: int = 0) -> str:
    """The balancer (and its loopback inbound tag) of step r of level k: r 0 - lvl-<k> (the hop's own proxy), r >= 1 -
    lvl-<k>-<r> (reserve r)."""
    return f"{LEVEL_PREFIX}{int(k)}" if not r else f"{LEVEL_PREFIX}{int(k)}-{int(r)}"


def _add_levels(parallel: Optional[dict], n: int, ni: int, sockets: dict, inbounds: list, outbounds: list,
                rules: list) -> Optional[dict]:
    """Hop k (= index i + 1) with parallel reserve nodes becomes a LEVEL (checked on xray 26.10.21, 18.11.2026; any
    hop of the chain - hop 1, the node hop `ni`, a socket hop of `sockets` too):
    its own outbound is renamed hop<k>p0, every reserve node j is hop<k>p<j> (a URL dialled through hop<k-1> like
    the hop itself; hop 1 - "socket:<port>" of a running node; any level - "socket:<port>" of the reserve chain
    "Резервный узел", member "@reserve", 18.11.2026: a socks outbound without dialerProxy - a path of its own), and
    `hop<k>` becomes a loopback outbound into the routing (inbound tag lvl-<k>). PRIORITY FAILOVER (18.11.2026, second decision): a ladder of one-member balancers -
        lvl-<k>   selector [hop<k>p0]  fallbackTag lvl-<k>-1 (loopback)
        lvl-<k>-r selector [hop<k>p<r>] fallbackTag lvl-<k>-<r+1> (loopback) ... the last reserve: fallbackTag hop<k>p0
    (strategy PAR_STRATEGY: with a fallbackTag xray keeps only the members the observatory sees alive; a member not
    observed yet is not alive - so before the first round and with every member dead the ladder ends on the hop's
    own proxy, as without reserves). So everything that used hop<k> - the next hop's dialerProxy, chain-in, probe-k,
    bridge-in - goes through hop<k>p0 while it answers, else through the first live reserve in order (TCP and UDP);
    one observatory (PROBE_URL every PAR_PROBE_INTERVAL, concurrent) over all the levels, no restart. A probe inbound
    per member: par-<k>-<j> -> hop<k>p<j> (its own health; the mod shows which member carries the level by the same
    order - chains_model.par_active). Returns the observatory with "balancers" or None."""
    if not parallel:
        return None
    by_tag = {o.get("tag"): o for o in outbounds}
    selectors: list[str] = []
    balancers: list[dict] = []
    for i, spec in sorted(((int(k), v) for k, v in parallel.items()), key=lambda x: x[0]):
        spec = spec if isinstance(spec, dict) else {"members": list(spec or [])}
        members = list(spec.get("members") or [])
        if not members:
            continue
        # at most 9 members (the selector hop<k>p<j> is a PREFIX: p1 would match p10..): the hop's own proxy, up to
        # MAX_PARALLEL = 3 reserves and the donor "вне очереди" (RESERVE2_DONOR_CONTRACT.md §2.3: member 4, the LAST
        # one - after the own proxy and reserves 1..3; it is never stored, only the chains mod adds it)
        assert len(members) <= 9, f"level {i + 1}: {len(members)} members (max 9)"
        k = i + 1
        if not 0 <= i <= n - 1:
            raise ChainError(f"резервный узел: неверное звено {k}")
        # the node hop / a socket hop (18.11.2026, second round): its own outbound is the node's socket (no
        # dialerProxy) - renamed hop<k>p0 as any other; the members are dialled through hop<k-1> (a URL) or are a
        # running node's socket, so with the node's socket dead the level goes on through a member
        own = by_tag.get(f"hop{k}")
        if own is None:
            raise ChainError(f"звено {k}: нет звена для резервного узла")
        own["tag"] = par_tag(k, 0)
        for j, (url, pport) in enumerate(members, 1):
            sp = _socket_cand_port(url)
            if sp < 0 or (i == 0 and not sp):
                raise ChainError(f"резервный узел звена {k}: нужен порт запущенного узла")
            out = _socket_outbound(par_tag(k, j), sp) if sp else _hop_outbound(k, url)
            out["tag"] = par_tag(k, j)                   # dialled through hop<k-1> - the level before, too
            outbounds.append(out)
            inbounds.append(_socks_in(f"par-{k}-{j}", int(pport), False, user_level=PROBE_USER_LEVEL))
            rules.append({"type": "field", "inboundTag": [f"par-{k}-{j}"], "outboundTag": par_tag(k, j)})
        if spec.get("probe"):
            inbounds.append(_socks_in(f"par-{k}-0", int(spec["probe"]), False, user_level=PROBE_USER_LEVEL))
            rules.append({"type": "field", "inboundTag": [f"par-{k}-0"], "outboundTag": par_tag(k, 0)})
        outbounds.append({"tag": f"hop{k}", "protocol": "loopback", "settings": {"inboundTag": level_tag(k)}})
        m = len(members)
        if i == 0 and spec.get("parallel_main") is True:
            # Level 1 parallel Main Node: hop1p0 (own proxy) and hop1p1 (Main Node socket) share traffic via
            # roundRobin while both are alive; if either dies the observatory keeps the live one with zero restart;
            # only if BOTH fail does lvl-1 fall back to reserves 2..m in priority failover order.
            fb0 = level_tag(k, 2) if m >= 2 else par_tag(k, 0)
            if m >= 2:
                outbounds.append({"tag": fb0, "protocol": "loopback", "settings": {"inboundTag": fb0}})
            rules.append({"type": "field", "inboundTag": [level_tag(k, 0)], "balancerTag": level_tag(k, 0)})
            balancers.append({"tag": level_tag(k, 0), "selector": [par_tag(k, 0), par_tag(k, 1)],
                              "strategy": {"type": "roundRobin"}, "fallbackTag": fb0})
            for r in range(2, m + 1):
                if r < m:
                    fb = level_tag(k, r + 1)
                    outbounds.append({"tag": fb, "protocol": "loopback", "settings": {"inboundTag": fb}})
                else:
                    fb = par_tag(k, 0)                   # every member dead / not observed yet: the hop's own proxy
                rules.append({"type": "field", "inboundTag": [level_tag(k, r)], "balancerTag": level_tag(k, r)})
                balancers.append({"tag": level_tag(k, r), "selector": [par_tag(k, r)],
                                  "strategy": {"type": PAR_STRATEGY}, "fallbackTag": fb})
        else:
            for r in range(m + 1):                       # r 0 - the hop's own proxy, 1..m - the reserves in order
                if r < m:
                    fb = level_tag(k, r + 1)
                    outbounds.append({"tag": fb, "protocol": "loopback", "settings": {"inboundTag": fb}})
                else:
                    fb = par_tag(k, 0)                   # every member dead / not observed yet: the hop's own proxy
                rules.append({"type": "field", "inboundTag": [level_tag(k, r)], "balancerTag": level_tag(k, r)})
                # the selector is a PREFIX: hop<k>p<r> never matches another member (at most MAX_PARALLEL = 3 reserves)
                balancers.append({"tag": level_tag(k, r), "selector": [par_tag(k, r)],
                                  "strategy": {"type": PAR_STRATEGY}, "fallbackTag": fb})
        selectors.append(f"hop{k}{PAR_MEMBER}")
    if not balancers:
        return None
    return {"subjectSelector": selectors, "probeUrl": PROBE_URL, "probeInterval": _par_probe_interval(),
            "enableConcurrency": True, "balancers": balancers}


def _par_probe_interval() -> str:
    """The observatory pause of the speed preset (chain_speed); unreadable - PAR_PROBE_INTERVAL."""
    try:
        from . import chain_speed
        return chain_speed.observatory_interval()
    except Exception:                    # noqa: BLE001
        return PAR_PROBE_INTERVAL


def signature(chain: dict, via: int, urls: list[str], exit_port: Optional[int] = None,
              bridge_port: Optional[int] = None, node_hop: Optional[int] = None,
              candidate_urls: Optional[list] = None, socket_ports: Optional[dict] = None,
              private: Optional[list] = None, bridge_dests: Optional[dict] = None,
              parallel_urls: Optional[list] = None) -> str:
    """What makes two runs of a chain equal (hops, via, port, URLs, exit-node mode and its ports, the socket hops
    and their ports, the candidates - "socket:<port>" ones too, the private AmneziaWG copies of reserved hops -
    `private`, stable stand-ins of them, not their ports): restart only when it changed. The URLs are only
    hashed."""
    sockets = sorted((int(i), int(p)) for i, p in (socket_ports or {}).items())
    dests = sorted((int(i), sorted(f"{h}:{p}" for h, p in v)) for i, v in (bridge_dests or {}).items() if v)
    url_hash = hashlib.sha256("\n".join(str(u) for u in urls or []).encode("utf-8")).hexdigest()
    body = json.dumps({"hops": (chain or {}).get("hops") or [], "port": (chain or {}).get("port") or 0,
                       "via": int(via or 0), "urls": url_hash, "exit": int(exit_port or 0),
                       "bridge": int(bridge_port or 0) if exit_port else 0,
                       "node_hop": int(node_hop or 0) if exit_port else 0,
                       "cands": hashlib.sha256("\n".join(str(u) for u in candidate_urls or []).encode("utf-8"))
                       .hexdigest() if candidate_urls else "",
                       **({"sockets": sockets} if sockets else {}),
                       **({"bridge_dests": dests} if dests else {}),
                       **({"private": hashlib.sha256("\n".join(str(u) for u in private).encode("utf-8"))
                           .hexdigest()} if private else {}),
                       # "Резервный узел" in parallel: "<hop index>:<sid>:<url | socket:port>" of every member
                       **({"parallel": hashlib.sha256("\n".join(str(u) for u in parallel_urls).encode("utf-8"))
                           .hexdigest()} if parallel_urls else {})}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]


def free_port() -> int:
    """A free ephemeral port on 127.0.0.1 right now (probe inbounds)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ── process ──
_SECRET_RES = (
    re.compile(r"[a-z][a-z0-9+.-]*://\S+", re.I),                                   # links
    re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I),  # UUIDs
    re.compile(r"[A-Za-z0-9+/_-]{20,}={0,2}"),                                      # keys (base64 and alike)
)


def _mask(text: str) -> str:
    for rx in _SECRET_RES:
        text = rx.sub("***", text)
    return text


def _tail(path: Path, limit: int = 600) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 4096))
            raw = f.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return _mask(" | ".join(lines[-4:]))[-limit:]


def _port_open(port: int, timeout: float = 0.2) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _chain_in_port(config: dict) -> int:
    for inb in config.get("inbounds", []) or []:
        if inb.get("tag") == "chain-in":
            return int(inb.get("port") or 0)
    return 0


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# 19.11.2026 (CPU, trigger model): callbacks run when a chain / unit / front xray EXITS BY ITSELF (not on stop()):
# hook(chain_id). A daemon thread per running process blocks in Popen.wait() (no polling, ~0 CPU); the chains mod
# wakes its Watcher / the runner of that chain at once instead of finding the exit on its next tick.
EXIT_HOOKS: list = []


def on_exit(hook) -> None:
    """Register hook(chain_id) for an unexpected exit of any ChainProcess (once per hook)."""
    if hook not in EXIT_HOOKS:
        EXIT_HOOKS.append(hook)


def _watch_exit(owner: "ChainProcess", proc) -> None:
    try:
        proc.wait()
    except Exception:
        return
    if owner._proc is not proc:                # stopped / replaced by us: not an outage
        return
    for hook in list(EXIT_HOOKS):
        try:
            hook(owner.chain_id)
        except Exception:
            pass


class ChainProcess:
    """The xray of one chain: config and pid in <runtime_dir>/<chain_id>/."""

    def __init__(self, chain_id: str, runtime_dir: Path, xray: Optional[Path] = None, popen=subprocess.Popen):
        self.chain_id = str(chain_id)
        self.dir = Path(runtime_dir) / self.chain_id
        _note_runtime_dir(Path(runtime_dir))
        self.xray = Path(xray) if xray else None
        self._popen = popen
        self._proc = None
        self.pid: Optional[int] = None

    @property
    def config_path(self) -> Path:
        return self.dir / CONFIG_NAME

    @property
    def pid_path(self) -> Path:
        return self.dir / PID_NAME

    def _xray(self) -> Path:
        if self.xray is None:
            from .xray.binary import XrayNotFound, find_xray
            try:
                self.xray = find_xray()
            except XrayNotFound:
                raise ChainError("не найден xray (bin/xray.exe)") from None
        return self.xray

    def start(self, config: dict) -> None:
        """Write config.json, start xray (no console window), write the pid, wait up to START_TIMEOUT_S for the
        chain-in port. ChainError (with the masked tail of the xray output) when it does not come up."""
        if self.running():
            self.stop()
        xray = self._xray()
        port = _chain_in_port(config)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(json.dumps(config, ensure_ascii=False, indent=1), encoding="utf-8")
        log_path = self.dir / LOG_NAME
        try:
            with open(log_path, "wb") as log:
                self._proc = self._popen(
                    [str(xray), "run", "-c", str(self.config_path)],
                    stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    cwd=str(xray.parent), **no_window_kwargs())
        except OSError as err:
            self._proc = None
            _unlink(self.config_path)
            raise ChainError(f"xray не запустился: {err.strerror or err}") from None
        self.pid = getattr(self._proc, "pid", None)
        try:
            self.pid_path.write_text(str(self.pid or ""), encoding="utf-8")
        except OSError:
            pass
        deadline = time.monotonic() + START_TIMEOUT_S
        while True:
            if self._proc.poll() is not None:
                break
            if port and _port_open(port):
                if EXIT_HOOKS and isinstance(self._proc, subprocess.Popen):
                    threading.Thread(target=_watch_exit, args=(self, self._proc), daemon=True,
                                     name=f"xray-exit-{self.chain_id}").start()
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        exited = self._proc.poll() is not None
        self.stop()
        tail = _tail(log_path)
        why = "xray цепочки завершился" if exited else f"порт цепочки не открылся за {START_TIMEOUT_S:g} с"
        raise ChainError(f"{why}" + (f": {tail}" if tail else ""))

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(STOP_TIMEOUT_S)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(STOP_TIMEOUT_S)
            except Exception:
                pass
        self.pid = None
        _unlink(self.pid_path)
        _unlink(self.config_path)              # it holds the keys of hops 2..N

    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None


# ── orphans of a previous run ──
def _proc_info(pid: int) -> Optional[tuple[str, float]]:
    """(exe file name in lower case, creation time as unix seconds) of a live process; None when it is gone."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        handle = k32.OpenProcess(0x1000, False, int(pid))         # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        try:
            code = wintypes.DWORD()
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:   # STILL_ACTIVE
                return None
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                return None
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return None
            ft = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            return Path(buf.value).name.lower(), ft / 1e7 - 11644473600.0
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        name = Path(f"/proc/{int(pid)}/comm").read_text().strip().lower()
        return name, Path(f"/proc/{int(pid)}").stat().st_ctime
    except (OSError, ValueError):
        return None


def _kill(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        handle = k32.OpenProcess(0x0001, False, int(pid))         # PROCESS_TERMINATE
        if not handle:
            return False
        try:
            return bool(k32.TerminateProcess(handle, 1))
        finally:
            k32.CloseHandle(handle)
    try:
        import signal
        os.kill(int(pid), signal.SIGTERM)
        return True
    except OSError:
        return False


def kill_orphans(runtime_dir: Path) -> int:
    """At mod start: kill the xray of every pid file left by a previous run of the mod and remove the pid files
    (and the configs with keys). A process is killed only when it is alive, its exe is xray and it was started
    before its pid file was written (a reused pid of a node's xray is never touched). Returns how many."""
    killed = 0
    root = Path(runtime_dir)
    try:
        dirs = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return 0
    for d in dirs:
        killed += _kill_private(d)
        pid_file = d / PID_NAME
        if not pid_file.is_file():
            continue
        try:
            written = pid_file.stat().st_mtime
            pid = int(pid_file.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            pid = 0
            written = 0.0
        info = _proc_info(pid) if pid > 0 else None
        if info is not None:
            name, created = info
            if name in ("xray.exe", "xray") and created <= written + 2.0:
                if _kill(pid):
                    killed += 1
        _unlink(pid_file)
        _unlink(d / CONFIG_NAME)
    return killed


PRIVATE_PREFIX = "awg-"                   # <chain dir>/awg-<hop>-<n>/: a private mihomo of a reserved hop
_PRIVATE_EXES = ("mihomo.exe", "mihomo")


def _kill_private(chain_dir: Path) -> int:
    """The private mihomo processes of a chain left by a past run (chain_awg.PrivateAWG): killed only when alive,
    a mihomo and started before its pid file; the pid file, the config (keys) and the folder are removed."""
    killed = 0
    try:
        subs = [p for p in Path(chain_dir).iterdir() if p.is_dir() and p.name.startswith(PRIVATE_PREFIX)]
    except OSError:
        return 0
    for d in subs:
        pid_file = d / PID_NAME
        try:
            written = pid_file.stat().st_mtime
            pid = int(pid_file.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            pid, written = 0, 0.0
        info = _proc_info(pid) if pid > 0 else None
        if info is not None:
            name, created = info
            if name in _PRIVATE_EXES and created <= written + 2.0 and _kill(pid):
                killed += 1
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    return killed


# ── probes ──
# 18.11.2026 (CPU): probe() / probe_split() ran each probe in an event loop of its own (asyncio.new_event_loop ->
# an IOCP port + a loopback socketpair - a TCP connection on Windows, left in TIME_WAIT on both ephemeral ports -
# plus a default executor of its own whose 3-5 threads were made and ended per probe). The chains mod probes every
# failover unit every 2 s: ~1900 such TIME_WAIT pairs on the loopback at a time (netstat), 12k TIME_WAIT in all
# against the 16k ephemeral ports, ~150+ threads made a second; the kernel time of the mod was 0.96 core of its
# 1.4. Now one long-lived loop in a daemon thread runs the same coroutines (run_coroutine_threadsafe), with one
# shared executor that reuses its threads. Same targets, quorum, timeouts and result; PROBE_THREADS is far above the
# handshakes ever open at once (a per-probe executor was capped at min(32, cpus + 4) per probe too), so nothing
# queues. Called from that loop's own thread (never by the callers here) - a private loop as before.
# 19.11.2026: the TLS handshakes run on the loop itself (_tls_probe), nothing of the probes goes to the executor any
# more (the SOCKS5 is dialled by IP - no getaddrinfo); a small pool stays for anything that still might.
PROBE_THREADS = 8
_probe_loop_lock = threading.Lock()
_probe_loop_box: dict = {"loop": None, "thread": None}


def _shared_probe_loop() -> asyncio.AbstractEventLoop:
    with _probe_loop_lock:
        loop, thread = _probe_loop_box["loop"], _probe_loop_box["thread"]
        if loop is not None and thread is not None and thread.is_alive() and not loop.is_closed():
            return loop
        from concurrent.futures import ThreadPoolExecutor
        loop = asyncio.new_event_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=PROBE_THREADS, thread_name_prefix="probe-io"))
        thread = threading.Thread(target=loop.run_forever, daemon=True, name="chain-probe-loop")
        thread.start()
        _probe_loop_box.update(loop=loop, thread=thread)
        return loop


def _run_probe(make: Any, guard: float) -> Any:
    """make() -> the coroutine of a probe, run to its end on the shared probe loop; its exception is raised here.
    `guard` - seconds after which a probe that never ended (its own timeouts bound it far below) is cancelled and
    TimeoutError raised: a stuck shared loop costs a failed probe, never a hung caller."""
    if threading.current_thread() is _probe_loop_box["thread"]:
        loop = asyncio.new_event_loop()                 # the old way (re-entered from the loop itself)
        try:
            return loop.run_until_complete(make())
        finally:
            loop.close()
    fut = asyncio.run_coroutine_threadsafe(make(), _shared_probe_loop())
    try:
        return fut.result(guard)
    except BaseException:
        fut.cancel()
        raise


# 19.11.2026 (py-spy: the chains mod 1.5-3.6% CPU, 63% of it in the kernel, the ephemeral ports near the edge): a
# probe asked 3 HTTP targets + 3 TLS handshakes at once, and a cancelled loser of the TLS race (_tls_ok in a thread
# of the executor, now gone) ran its handshake to the end anyway. Now (a) the handshake runs on the probe loop itself
# (_tls_probe: loop.start_tls over the SOCKS5 stream, the shared bridge._probe_ssl_context); a cancelled one aborts
# its transport - the socket is reset at once (socks_client.hard_close); (b) the targets are started one by one
# (_staggered, happy-eyeballs-like): the next one when the one before failed, when a success still leaves the
# quorum short, or when nothing answered for PROBE_STAGGER_S. All of them share the deadline of the probe (started +
# timeout), so a later target never stretches it: same quorum, timeouts and result; a dead path is not seen later.
PROBE_STAGGER_S = 1.25


def _abort(transport) -> None:
    """Close a probe transport now: abort() (no graceful TLS / TCP close the probe would never wait for); a plain
    one - socks_client.hard_close (SO_LINGER {1, 0}: a reset, no TIME_WAIT - on the proactor loop too)."""
    if transport is None:
        return
    if getattr(transport, "_sock", None) is None:      # the TLS layer: aborts its plain transport under it
        try:
            transport.abort()
        except Exception:
            pass
        return
    from .socks_client import hard_close
    hard_close(transport)


async def _tls_probe(port: int, host: str, timeout: float) -> bool:
    """A TLS handshake with host:443 (by name) through the SOCKS5 on 127.0.0.1:port, on the running loop (it took
    the place of _tls_ok - measure_server in a thread of the executor, 19.11.2026). Cancelled / timed out - the
    socket is reset at once. The handshake runs shielded: a cancelled start_tls would close the plain transport
    itself, gracefully (a FIN, our end in TIME_WAIT); here the socket is reset first (socks_client.hard_close), then
    the handshake is cancelled and awaited."""
    from .bridge import _probe_ssl_context
    from .socks_client import _no_time_wait, hard_close, open_via_socks5

    loop = asyncio.get_running_loop()
    started = time.monotonic()
    plain = tls = None
    try:
        _reader, writer = await asyncio.wait_for(
            open_via_socks5("127.0.0.1", int(port), host, 443, timeout=timeout), timeout)
        plain = writer.transport
        _no_time_wait(plain)                            # SO_LINGER {1, 0} at once (hard_close sets it again)
        left = max(0.05, timeout - (time.monotonic() - started))
        shake = asyncio.ensure_future(
            loop.start_tls(plain, plain.get_protocol(), _probe_ssl_context(), server_hostname=host,
                           ssl_handshake_timeout=left + 5.0))   # never first: its own abort is a FIN
        try:
            tls = await asyncio.wait_for(asyncio.shield(shake), left)
        except BaseException:
            hard_close(plain)                           # the reset first, then the handshake ends on its own
            shake.cancel()
            await asyncio.gather(shake, return_exceptions=True)
            raise
        return tls is not None
    except Exception:
        return False
    finally:
        _abort(tls)
        _abort(plain)


def _failed(result: Any) -> bool:
    return result is None or result is False


async def _staggered(makers: list, need: int, step: Optional[float] = None) -> list:
    """Run makers[i]() (coroutines; None / False - failed, anything else - succeeded) one after another until `need`
    succeeded: the next is started when one failed, when a success leaves `need` short of the running ones, or when
    nothing ended for `step` seconds (a slow one does not hold the rest). The successes in the order they came,
    [] - fewer than `need` (known as soon as the rest can no longer make it). The rest are cancelled and awaited."""
    step = PROBE_STAGGER_S if step is None else float(step)
    total = len(makers)
    need = min(int(need), total)
    if need <= 0:
        return []
    pending: set = set()
    good: list = []
    failed = 0
    nxt = 0

    def launch() -> None:
        nonlocal nxt
        pending.add(asyncio.ensure_future(makers[nxt]()))
        nxt += 1

    try:
        launch()
        while pending:
            done, _ = await asyncio.wait(pending, timeout=step if nxt < total else None,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                launch()                                # nothing ended within `step`: the next one too
                continue
            for t in done:
                pending.discard(t)
                r = None if t.cancelled() or t.exception() is not None else t.result()
                if _failed(r):
                    failed += 1
                else:
                    good.append(r)
            if len(good) >= need or total - failed < need:
                break
            while nxt < total and len(good) + len(pending) < need:
                launch()                                # a failure / a success short of `need`: the next at once
        return good if len(good) >= need else []
    finally:
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


# ── a split-tunnel exit node (17.11.2026; pinned-target rule 04.12.2026) ──
# chain-24 "On-Bridge · WorkProxy" / chain-25 "Ktalk · WorkProxy": the last hop is a WireGuard node (Proxy-7 :1030)
# whose AllowedIPs are only the work subnets; everything else (www.gstatic.com, all of PROBE_TARGETS / REAL_TARGETS)
# leaves the node by its fallbackProxy (the bridge) or nowhere. The ordinary probe measured that fallback, not the
# WireGuard tunnel.
# Rule (user decision 04.12.2026): NEVER scan arbitrary AllowedIPs (/32 hosts or subnet .1) and NEVER probe SSH
# port 22 (sending HTTP HEAD to port 22 on unrelated corporate hosts such as 192.168.1.220 triggers RST and looks
# like port scanning). Probe ONLY explicitly allowed target(s) - by default the user's own hosts 192.168.1.138:80
# and 192.168.1.110:8080 (optionally overridden via settings.json "split_probe_targets"), and only when the node's
# AllowedIPs actually route that private IPv4 address into the WireGuard tunnel (otherwise fail closed with []).
SPLIT_DEFAULT_HOSTS = ("192.168.1.138", "192.168.1.110:8080")
SPLIT_PORTS = (80,)                      # HTTP port 80 only; never port 22 (SSH)
SPLIT_FORBIDDEN_PORTS = frozenset({22})
SPLIT_PARALLEL = 4                       # connections at once; the first answer ends the probe
SPLIT_MAX_HOSTS = 16                     # cap on explicitly configured targets
SPLIT_HELLO = b"GET / HTTP/1.0\r\n\r\n"


def _split_hello(ip: str, port: int) -> bytes:
    """HTTP/1.1 GET probe payload: some internal nginx servers (e.g. 192.168.1.138:80) drop HEAD with empty EOF/444."""
    host = ip if int(port) == 80 else f"{ip}:{int(port)}"
    return f"GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode("ascii")
NODE_CONFIG = "xray-config-{port}.json"  # == xray.runner.write_config: the xray config of the node on that port
_DEFAULT_ROUTES = frozenset({"0.0.0.0/0", "::/0"})

_exit_nodes: dict[int, int] = {}         # chain port / probe-N port -> local port of the node that is the last hop
_split_exit_ports: set[int] = set()      # chain port / probe-N ports pinned to split-tunnel probing (never fallback)
_runtime_dirs: list = []                 # folders of the nodes' configs (<runtime>; learnt from <runtime>/mods/chains)
_split_cache: dict = {}                  # config path -> (mtime, settings_sig, targets)
_split_good: dict[int, tuple] = {}       # node port -> (ip, port) that answered last
_split_settings_cache: dict = {}         # settings path -> (mtime, tuple[str, ...])


def _note_runtime_dir(chains_dir: Path) -> None:
    """ChainProcess(runtime_dir=<runtime>/mods/chains): the nodes' xray configs are in <runtime>."""
    try:
        root = Path(chains_dir).resolve().parent.parent
    except (OSError, RuntimeError, ValueError):
        return
    if root not in _runtime_dirs:
        _runtime_dirs.insert(0, root)


def _note_exit_node(ports: list, last_ports: list, node_port: Optional[int], *, split_exit: bool = False) -> None:
    """A chain config was built: its ports forget what they meant before; the chain port and probe-N (the ways that
    end at the last hop) remember the node of the last hop (`node_port`; None - the last hop is dialled by URL).
    When `split_exit` is True (ANY_DEST split-tunnel WireGuard exit) or the node's config already exposes split
    routes, those ports are pinned to split probing so a transient missing xray-config-<port>.json during
    NODE_RESTART never falls back to the ordinary internet probe."""
    for p in ports:
        try:
            ip = int(p)
        except (TypeError, ValueError):
            continue
        _exit_nodes.pop(ip, None)
        _split_exit_ports.discard(ip)
    if node_port:
        np = int(node_port)
        warmed = node_split_targets(np)          # pre-warm before NODE_RESTART unlinks xray-config-<port>.json
        mark_split = bool(split_exit or warmed)
        for p in last_ports:
            ip = int(p)
            _exit_nodes[ip] = np
            if mark_split:
                _split_exit_ports.add(ip)


def exit_node_port(port: int) -> int:
    """The local port of the node that is the last hop of the chain behind `port` (chain port / probe-N); 0 - none."""
    try:
        return int(_exit_nodes.get(int(port)) or 0)
    except (TypeError, ValueError):
        return 0


def _node_config_paths(node_port: int) -> list[Path]:
    dirs = list(_runtime_dirs) + [Path(__file__).resolve().parent.parent / "runtime"]
    out: list[Path] = []
    for d in dirs:
        p = Path(d) / NODE_CONFIG.format(port=int(node_port))
        if p not in out:
            out.append(p)
    return out


def _split_routes(config: dict) -> Optional[list[str]]:
    """The AllowedIPs of the WireGuard outbound of a node's xray config when they are NOT the whole internet (a
    split tunnel); None - not a WireGuard node or a full tunnel."""
    found: list[str] = []
    wg = False
    for out in (config or {}).get("outbounds") or []:
        if not isinstance(out, dict) or str(out.get("protocol") or "").lower() != "wireguard":
            continue
        wg = True
        for peer in (out.get("settings") or {}).get("peers") or []:
            for a in (peer or {}).get("allowedIPs") or []:
                a = str(a).strip()
                if a and a not in found:
                    found.append(a)
    if not wg or not found or _DEFAULT_ROUTES & set(found):
        return None
    return found


def _parse_split_target(raw: Any) -> Optional[tuple[str, Optional[int]]]:
    """Parse one pinned split-tunnel target ('ip', 'ip:port', or (ip, port)).
    Only private non-loopback/non-link-local IPv4 addresses are allowed; ports in SPLIT_FORBIDDEN_PORTS (22/SSH)
    are always rejected."""
    host_part: Any
    port_part: Any = None
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        host_part, port_part = raw[0], raw[1]
    else:
        s = str(raw or "").strip()
        if not s:
            return None
        if ":" in s:
            host_part, port_part = s.rsplit(":", 1)
        else:
            host_part = s
    try:
        addr = ipaddress.ip_address(str(host_part).strip())
    except ValueError:
        return None
    if addr.version != 4 or not addr.is_private or addr.is_loopback or addr.is_link_local:
        return None
    if port_part is not None and str(port_part).strip() != "":
        try:
            p = int(str(port_part).strip())
        except ValueError:
            return None
        if not (1 <= p <= 65535) or p in SPLIT_FORBIDDEN_PORTS:
            return None
        return (str(addr), p)
    return (str(addr), None)


def _settings_paths() -> list[Path]:
    dirs = [Path(d).resolve().parent for d in _runtime_dirs] + [Path(__file__).resolve().parent.parent]
    out: list[Path] = []
    for d in dirs:
        p = d / "settings.json"
        if p not in out:
            out.append(p)
    return out


def _configured_split_targets() -> tuple[str, ...]:
    """Explicitly allowed split-tunnel probe targets: settings.json 'split_probe_targets' if set, else
    SPLIT_DEFAULT_HOSTS (('192.168.1.138', '192.168.1.110:8080')). Never scans AllowedIPs."""
    for path in _settings_paths():
        key = str(path)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        cached = _split_settings_cache.get(key)
        if cached and cached[0] == mtime:
            if cached[1]:
                return cached[1]
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw = data.get("split_probe_targets") if isinstance(data, dict) else None
        items: list[str] = []
        if isinstance(raw, str):
            raw_list = [x.strip() for x in raw.split(",") if x.strip()]
        elif isinstance(raw, (list, tuple)):
            raw_list = list(raw)
        else:
            raw_list = []
        for entry in raw_list:
            parsed = _parse_split_target(entry)
            if not parsed:
                continue
            label = f"{parsed[0]}:{parsed[1]}" if parsed[1] is not None else parsed[0]
            if label not in items:
                items.append(label)
        val = tuple(items)
        _split_settings_cache[key] = (mtime, val)
        if val:
            return val
    return SPLIT_DEFAULT_HOSTS


def split_targets(routes: list, allowed_targets: Optional[list] = None) -> list[str]:
    """Pinned split-tunnel probe targets covered by `routes`.
    Rule (04.12.2026): NEVER enumerate AllowedIPs (/32 hosts or subnet .1 addresses) and never probe unrelated
    corporate servers. Only explicitly pinned private IPv4 targets (SPLIT_DEFAULT_HOSTS =
    ('192.168.1.138', '192.168.1.110:8080') or settings.json 'split_probe_targets') that fall inside a private
    IPv4 network of `routes` are returned; empty list (fail-closed) if none of the pinned targets are routed
    through this tunnel."""
    nets: list[ipaddress.IPv4Network] = []
    for r in routes or []:
        try:
            net = ipaddress.ip_network(str(r).strip(), strict=False)
        except ValueError:
            continue
        if net.version != 4 or net.prefixlen == 0 or not net.is_private or net.is_loopback or net.is_link_local:
            continue
        nets.append(net)
    if not nets:
        return []
    candidates = list(allowed_targets) if allowed_targets is not None else list(_configured_split_targets())
    out: list[str] = []
    for raw in candidates:
        parsed = _parse_split_target(raw)
        if not parsed:
            continue
        ip_str, port = parsed
        addr = ipaddress.ip_address(ip_str)
        if not any(addr in net for net in nets):
            continue
        label = f"{ip_str}:{port}" if port is not None else ip_str
        if label not in out:
            out.append(label)
    return out[:SPLIT_MAX_HOSTS]


def node_split_targets(node_port: int) -> list[str]:
    """split_targets of the node on `node_port` when it is a split-tunnel WireGuard node (read from its xray config,
    cached by mtime); [] - not one / no config / no pinned target covered by routes. Never raises.
    When xray-config-<port>.json is transiently missing or unreadable during NODE_RESTART (XrayProcess.stop() unlinks
    it before start() rewrites it), keep returning the last cached non-empty split targets so probe() never falls back
    to the ordinary internet probe (which leaves via the node's fallback outbound and falsely reports a dead WG tunnel
    as up)."""
    fallback_cached: Optional[list[str]] = None
    pinned_sig = _configured_split_targets()
    for path in _node_config_paths(node_port):
        key = str(path)
        cached = _split_cache.get(key)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            if cached and cached[2] and fallback_cached is None:
                fallback_cached = list(cached[2])
            continue
        if cached and cached[0] == mtime and cached[1] == pinned_sig:
            return list(cached[2])
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            if cached and cached[2]:
                return list(cached[2])
            return []
        routes = _split_routes(data if isinstance(data, dict) else {})
        targets = split_targets(routes) if routes else []
        _split_cache[key] = (mtime, pinned_sig, targets)
        return list(targets)
    return fallback_cached if fallback_cached is not None else []


def probe_split(port: int, targets: list, timeout: float = 8.0, node_port: int = 0) -> tuple[bool, Optional[int]]:
    """A probe through a split-tunnel node: (ok, ms). Connects ONLY to the pinned targets ('ip', 'ip:port', or
    (ip, port)) on SPLIT_PORTS ((80,) by default; ports in SPLIT_FORBIDDEN_PORTS such as 22/SSH are always skipped)
    through the SOCKS5 on 127.0.0.1:port, sending an HTTP/1.1 GET (_split_hello) and aborting right after the first
    response byte; ok as soon as one sends anything back (a refused / silent port and a dead tunnel send nothing).
    ms - until that answer."""
    from .socks_client import open_via_socks5

    pairs: list[tuple[str, int]] = []
    for raw in targets or []:
        parsed = _parse_split_target(raw)
        if not parsed:
            continue
        ip_str, explicit_port = parsed
        ports = (explicit_port,) if explicit_port is not None else SPLIT_PORTS
        for p in ports:
            if p not in SPLIT_FORBIDDEN_PORTS and (ip_str, int(p)) not in pairs:
                pairs.append((ip_str, int(p)))
    good = _split_good.get(int(node_port or 0))
    if good in pairs:
        pairs.remove(good)
        pairs.insert(0, good)
    if not pairs:
        return False, None
    started = time.monotonic()

    async def one(ip: str, p: int, sem: asyncio.Semaphore) -> Optional[tuple]:
        async with sem:
            left = timeout - (time.monotonic() - started)
            if left <= 0.05:
                return None
            writer = None
            try:
                reader, writer = await asyncio.wait_for(
                    open_via_socks5("127.0.0.1", int(port), ip, p, timeout=left), left)
                writer.write(_split_hello(ip, p))
                await writer.drain()
                left = timeout - (time.monotonic() - started)
                data = await asyncio.wait_for(reader.read(1), max(0.05, left))
            except Exception:
                return None
            finally:
                if writer is not None:
                    _abort(writer.transport)            # 19.11.2026: a reset, no TIME_WAIT
            return (time.monotonic() - started, (ip, p)) if data else None

    async def run() -> Optional[tuple]:
        sem = asyncio.Semaphore(SPLIT_PARALLEL)
        rest = pairs
        if good and pairs[0] == good:                   # the last good one alone first: one connection per check
            try:                                        # half of the time at most: the rest is for the others
                got = await asyncio.wait_for(one(*good, asyncio.Semaphore(1)), timeout / 2)
            except asyncio.TimeoutError:
                got = None
            if got is not None:
                return got
            rest = pairs[1:]
        tasks = [asyncio.ensure_future(one(ip, p, sem)) for ip, p in rest]
        try:
            for fut in asyncio.as_completed(tasks):
                got = await fut
                if got is not None:
                    return got
            return None
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    try:                                                # 18.11.2026: the shared probe loop (_run_probe)
        got = _run_probe(lambda: asyncio.wait_for(run(), timeout + 1.0), timeout + 10.0)
    except Exception:
        got = None
    if not got:
        return False, None
    took, pair = got
    if node_port:
        _split_good[int(node_port)] = pair
    return True, max(1, int(round(took * 1000)))


def _split_probe_of(port: int) -> Optional[tuple]:
    """(node port, targets) when the way behind `port` ends at a split-tunnel node, else None.
    A port pinned in _split_exit_ports returns (node, []) rather than None when the node's config file has not been
    written yet so probe() fails closed instead of probing the node's fallback outbound."""
    node = exit_node_port(port)
    if not node:
        return None
    targets = node_split_targets(node)
    if targets:
        return (node, targets)
    try:
        if int(port) in _split_exit_ports:
            return (node, [])
    except (TypeError, ValueError):
        pass
    return None


def probe(port: int, timeout: float = 8.0, hosts: Any = ()) -> tuple[bool, Optional[int]]:
    """End-to-end probe through the SOCKS5 on 127.0.0.1:port: (ok, ms).

    PROBE_QUORUM hosts of PROBE_TARGETS (independent providers) must answer as expected, AND a real site must
    answer: a TLS handshake with one of REAL_TARGETS, AND with every host of `hosts` (the sites of the
    applications that go through this chain - discord.com for Discord; apps_model.probe_hosts). The quorum and the
    real site run side by side, the targets of each one by one (_staggered, 19.11.2026: the third HTTP target only
    when one of the first two failed or keeps silent for PROBE_STAGGER_S); the app hosts are all asked at once (each
    must answer). The probe ends as soon as everything is reached (the rest cancelled) or can no longer be, and all
    share one deadline - it never takes longer than one `timeout`. ms - how long the first right answer of the
    quorum took.
    The way behind `port` ends at a split-tunnel WireGuard node (build_chain_config noted it; the node's AllowedIPs
    are not the whole internet): probe_split through the node's own subnets instead - the internet hosts above and
    `hosts` leave such a node by its fallback, not by the chain (17.11.2026, chain-24 / chain-25 WorkProxy)."""
    from .socks_client import http_get_via_socks5

    split = _split_probe_of(port)
    if split:
        return probe_split(port, split[1], timeout, node_port=split[0])
    started = time.monotonic()
    deadline = started + float(timeout)                 # one deadline for every target, however late it starts
    must = [str(h).strip() for h in (hosts or ()) if str(h or "").strip()]
    must = list(dict.fromkeys(must))

    def left() -> float:
        return max(0.05, deadline - time.monotonic())

    async def tls(host: str) -> bool:
        try:
            return bool(await asyncio.wait_for(_tls_probe(port, host, left()), left() + 1.0))
        except Exception:
            return False

    async def real() -> bool:
        """One of REAL_TARGETS answers (one by one, _staggered; the first success wins)."""
        return bool(await _staggered([lambda h=h: tls(h) for h in REAL_TARGETS], 1))

    async def sites() -> bool:
        """The real site and every application host answer."""
        checks = [asyncio.ensure_future(real())] + [asyncio.ensure_future(tls(h)) for h in must]
        try:
            for fut in asyncio.as_completed(checks):
                if not await fut:
                    return False                        # one failed: no need to wait for the rest
            return True
        finally:
            for t in checks:
                t.cancel()
            await asyncio.gather(*checks, return_exceptions=True)

    async def one(target) -> Optional[float]:
        host, path, code, text = target
        try:
            wait = left()
            status, body = await asyncio.wait_for(
                http_get_via_socks5("127.0.0.1", int(port), host=host, port=80, path=path, timeout=wait),
                wait + 1.0)
        except Exception:
            return None
        parts = str(status).split()
        # the body is checked: a captive page / an interceptor answers 200 with its own (or nothing)
        if len(parts) < 2 or parts[1] != code or (text and text not in str(body)):
            return None
        return time.monotonic() - started

    async def run() -> list:
        """PROBE_QUORUM of PROBE_TARGETS answer (one by one, _staggered): [the times of the answers], [] - no."""
        return await _staggered([lambda t=t: one(t) for t in PROBE_TARGETS], PROBE_QUORUM)

    async def both() -> list:
        quorum, real_ok = asyncio.ensure_future(run()), asyncio.ensure_future(sites())
        try:
            for fut in asyncio.as_completed([quorum, real_ok]):
                got = await fut
                if not got:
                    return []                           # either part failed: the probe failed
            return quorum.result()
        finally:
            for t in (quorum, real_ok):
                t.cancel()
            await asyncio.gather(quorum, real_ok, return_exceptions=True)

    try:                                                # 18.11.2026: the shared probe loop (_run_probe)
        done = _run_probe(both, timeout + 10.0)
    except Exception:
        return False, None
    if not done:
        return False, None
    return True, max(1, int(round(min(done) * 1000)))


def exit_ip(port: int, timeout: float = 10.0) -> dict:
    """The exit IP through the chain: {"ip", "country", "flag"}, {} when it is not known."""
    try:
        import geo_ip
        geo_ip.invalidate_cache("127.0.0.1", int(port))
        data = geo_ip.fetch_geo_via_socks("127.0.0.1", int(port), timeout=timeout)
    except Exception:
        return {}
    if not data or not data.get("verified") or not data.get("ip"):
        return {}
    return {"ip": str(data["ip"]), "country": str(data.get("country") or ""), "flag": str(data.get("flag") or "")}
