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


def _socks_in(tag: str, port: int, udp: bool, sniff: bool = True) -> dict:
    inbound = {"tag": tag, "listen": "127.0.0.1", "port": int(port), "protocol": "socks",
               "settings": {"auth": "noauth", "udp": bool(udp), "ip": "127.0.0.1"}}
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
                       bridge_dests: Optional[dict] = None) -> dict:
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
    `block`; no sniffing on it (the route is by the real target). No servers for a bridge port - ChainError."""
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
        inbounds.append(_socks_in(f"probe-{k}", p, False))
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
            inbounds.append(_socks_in(f"cand-{i + 1}-{j}", int(cport), False))
            rules.append({"type": "field", "inboundTag": [f"cand-{i + 1}-{j}"], "outboundTag": out["tag"]})
    if bridge_rules:
        rules += bridge_rules
        outbounds.append({"tag": BLOCK_TAG, "protocol": "blackhole", "settings": {"response": {"type": "none"}}})
    return {
        # no access log: it would list every site visited; warnings only
        "log": {"loglevel": "warning", "access": "none"},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "routing": {"domainStrategy": "AsIs", "rules": rules},
    }


def signature(chain: dict, via: int, urls: list[str], exit_port: Optional[int] = None,
              bridge_port: Optional[int] = None, node_hop: Optional[int] = None,
              candidate_urls: Optional[list] = None, socket_ports: Optional[dict] = None,
              private: Optional[list] = None, bridge_dests: Optional[dict] = None) -> str:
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
                           .hexdigest()} if private else {})}, sort_keys=True, ensure_ascii=False)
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


class ChainProcess:
    """The xray of one chain: config and pid in <runtime_dir>/<chain_id>/."""

    def __init__(self, chain_id: str, runtime_dir: Path, xray: Optional[Path] = None, popen=subprocess.Popen):
        self.chain_id = str(chain_id)
        self.dir = Path(runtime_dir) / self.chain_id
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
def probe(port: int, timeout: float = 8.0) -> tuple[bool, Optional[int]]:
    """End-to-end probe through the SOCKS5 on 127.0.0.1:port: (ok, ms).

    PROBE_QUORUM hosts of PROBE_TARGETS (independent providers) must answer as expected. All are asked in
    parallel and the probe ends as soon as the quorum is reached (the rest cancelled) or can no longer be
    reached - so it never takes longer than one `timeout`. ms - how long the first right answer took."""
    from .socks_client import http_get_via_socks5

    started = time.monotonic()

    async def one(target) -> Optional[float]:
        host, path, code, text = target
        try:
            status, body = await asyncio.wait_for(
                http_get_via_socks5("127.0.0.1", int(port), host=host, port=80, path=path, timeout=timeout),
                timeout + 1.0)
        except Exception:
            return None
        parts = str(status).split()
        # the body is checked: a captive page / an interceptor answers 200 with its own (or nothing)
        if len(parts) < 2 or parts[1] != code or (text and text not in str(body)):
            return None
        return time.monotonic() - started

    async def run() -> list:
        tasks = [asyncio.ensure_future(one(t)) for t in PROBE_TARGETS]
        need = min(PROBE_QUORUM, len(tasks))
        done: list = []
        failed = 0
        try:
            for fut in asyncio.as_completed(tasks):
                took = await fut
                if took is None:
                    failed += 1
                    if len(tasks) - failed < need:
                        break                           # the quorum can no longer be reached
                else:
                    done.append(took)
                    if len(done) >= need:
                        break
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return done if len(done) >= need else []

    loop = asyncio.new_event_loop()
    try:
        done = loop.run_until_complete(run())
    except Exception:
        return False, None
    finally:
        loop.close()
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
