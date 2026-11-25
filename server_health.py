"""Server health history and ranking (no Tk).

Every status check of a proxy's remote server (the periodic GUI sweep through the local SOCKS of a running
proxy, a timed request through that SOCKS, an application-level probe of the server of a proxy that is not
running) is recorded here per *server*:
``server_key`` names the remote end (``scheme://host:port``), so two proxies on the same server share one
history. ``HealthStore.score`` / ``rank`` turn that history into an order (reliable and fast first) that
Auto-Rotation (auto_rotation.py) uses to pick the next server.

The store lives in ``runtime/server_health.json``: loaded on first use, written atomically, debounced
(at most once per ``SAVE_DEBOUNCE_S``), a corrupt file is ignored.

Every sample carries the *source* of its latency. Only the sources in ``TRUSTED_PING_SOURCES`` count towards
the ping part of the score: on a machine whose IPv4 goes through an app TUN (mihomo fake-ip / local stack) a
plain TCP connect is completed by the local stack (0.4-3 ms "to the USA"), so ``tcp`` and unlabelled samples
(the GUI sweep, old files) count for availability only. Trusted: ``socks`` (time to the first answer of a
request through the local SOCKS of a running proxy), ``tls`` (connect + time to the first TLS record of the
server - the local stack cannot answer it), ``greet`` (connect + the SOCKS5 greeting answer of a SOCKS5
server). A latency below ``MIN_PLAUSIBLE_MS`` to a non-LAN address is dropped as the local stack.

Public API: server_key, HealthStore (record / stats / score / rank / flush / last_ts / note_attempt),
get_store, probe_tcp, probe_tls, probe_socks5_greet, probe_via_socks, probe_target, probe_spec, AsyncChecker
(start / stop / submit), get_checker, check_pool.
"""

from __future__ import annotations

import ipaddress
import json
import math
import os
import queue
import re
import socket
import ssl
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    from vless2socks.paths import APP_DIR
except Exception:  # pragma: no cover - the module is used without the package only in odd test setups
    APP_DIR = Path(__file__).resolve().parent

__all__ = ["server_key", "HealthStore", "get_store", "probe_tcp", "probe_tls", "probe_socks5_greet",
           "probe_via_socks", "probe_target", "probe_spec", "AsyncChecker", "get_checker", "check_pool",
           "STORE_FILE", "TRUSTED_PING_SOURCES", "MIN_PLAUSIBLE_MS",
           "SRC_SOCKS", "SRC_TLS", "SRC_GREET", "SRC_TCP", "SRC_AWG"]

STORE_FILE = APP_DIR / "runtime" / "server_health.json"
#: samples kept per server
HISTORY_LEN = 50
#: a change is written to disk at most this long after it was recorded
SAVE_DEBOUNCE_S = 5.0
#: weight of a sample halves every HALF_LIFE_S (old results count less)
HALF_LIFE_S = 3600.0
#: success rate assumed for a server without history ("neutral-low") and how many (decayed) samples it takes
#: for the measured rate to outweigh it by half
PRIOR_SUCCESS = 0.3
PRIOR_WEIGHT = 3.0
#: ping at which the ping part of the score is one half
PING_REF_MS = 300.0
#: each failure in a row multiplies the score by this (up to FAIL_PENALTY_MAX failures)
FAIL_PENALTY = 0.6
FAIL_PENALTY_MAX = 6
#: keys kept in the file at most (the least recently checked go first)
MAX_KEYS = 5000
#: latency sources (the 4th field of a sample); only the trusted ones count towards the ping part of the score
SRC_SOCKS = "socks"      # through the local SOCKS of a running proxy: real round trip through the server
SRC_TLS = "tls"          # idle TLS / Reality server: TCP connect + the first TLS record of the server
SRC_GREET = "greet"      # idle SOCKS5 server: TCP connect + its SOCKS5 greeting answer
SRC_AWG = "awg_hs"       # idle WireGuard / AmneziaWG server: cryptographic Noise_IKpsk2 UDP handshake
SRC_TCP = "tcp"          # idle, plain TCP connect: a TUN local stack completes it - availability only
TRUSTED_PING_SOURCES = frozenset({SRC_SOCKS, SRC_TLS, SRC_GREET, SRC_AWG})
#: a latency below this to a non-LAN address is a local stack (app TUN, fake-ip), not the server
MIN_PLAUSIBLE_MS = 2.0

_SCHEME_ALIASES = {"socks": "socks5", "socks5h": "socks5", "wireguard": "wg", "amneziawg": "awg",
                   "ovpn": "openvpn"}
_UDP_SCHEMES = {"wg", "awg"}


# ── server identity ──
def _cfg_of(inst_or_cfg: Any) -> dict:
    if isinstance(inst_or_cfg, dict):
        return inst_or_cfg
    cfg = getattr(inst_or_cfg, "cfg", None)
    if isinstance(cfg, dict):
        return cfg
    cfg = getattr(inst_or_cfg, "config", None)
    return cfg if isinstance(cfg, dict) else {}


def _fmt_host(host: str) -> str:
    host = str(host).strip().strip("[]").lower()
    return f"[{host}]" if ":" in host else host


_URL_RE = re.compile(r"^([a-z0-9+.-]+)://(?:[^@/?#]*@)?(\[[^\]]+\]|[^:/?#]+)(?::(\d+))?", re.I)


@lru_cache(maxsize=4096)
def _endpoint_of_url(url: str) -> tuple[str, str, int, str] | None:
    """(scheme, host, port, network) of a proxy URL / raw WireGuard conf, None when it has no server."""
    url = url.strip()
    if not url:
        return None
    try:
        from vless2socks.url import (AmneziaWGServer, OpenVPNServer, SocksServer, VlessServer,
                                     WireGuardServer, parse_proxy_url)
        srv = parse_proxy_url(url, strict=False)
        if isinstance(srv, AmneziaWGServer):
            scheme = "awg"
        elif isinstance(srv, WireGuardServer):
            scheme = "wg"
        elif isinstance(srv, VlessServer):
            scheme = "vless"
        elif isinstance(srv, SocksServer):
            scheme = "socks5"
        elif isinstance(srv, OpenVPNServer):
            scheme = "openvpn"
        else:
            scheme = ""
        host, port = str(getattr(srv, "address", "") or ""), int(getattr(srv, "port", 0) or 0)
        if scheme and host and port:
            net = "udp" if scheme in _UDP_SCHEMES else str(getattr(srv, "network", "") or "tcp").lower()
            if scheme == "openvpn":
                net = str(getattr(srv, "proto", "udp") or "udp").lower()
            elif scheme in ("vless", "socks5"):
                net = "tcp"
            return scheme, host, port, net
    except Exception:
        pass
    m = _URL_RE.match(url)
    if not m or not m.group(3):
        return None
    scheme = _SCHEME_ALIASES.get(m.group(1).lower(), m.group(1).lower())
    net = "udp" if scheme in _UDP_SCHEMES else "tcp"
    return scheme, m.group(2).strip("[]"), int(m.group(3)), net


def _endpoint(inst_or_cfg: Any) -> tuple[str, str, int, str] | None:
    if isinstance(inst_or_cfg, str):
        return _endpoint_of_url(inst_or_cfg)
    cfg = _cfg_of(inst_or_cfg)
    url = str(cfg.get("url", "") or "").strip()
    if url:
        return _endpoint_of_url(url)
    # a WireGuard config kept as text / fields rather than a URL
    for field in ("conf", "wg_conf", "awg_conf"):
        text = cfg.get(field)
        if isinstance(text, str) and "[interface]" in text.lower():
            return _endpoint_of_url(text)
    host = cfg.get("address") or cfg.get("server") or cfg.get("host")
    port = cfg.get("port")
    if host and port:
        try:
            scheme = _SCHEME_ALIASES.get(str(cfg.get("type", "") or cfg.get("protocol", "")).lower(),
                                         str(cfg.get("type", "") or cfg.get("protocol", "") or "tcp").lower())
            return scheme, str(host), int(port), "udp" if scheme in _UDP_SCHEMES else "tcp"
        except (TypeError, ValueError):
            return None
    return None


def server_key(inst_or_cfg: Any) -> str:
    """Stable identity of the remote server: ``scheme://host:port`` (``vless://1.2.3.4:443``, ``wg://h:51820``
    from the Endpoint). Takes a ProxyInstance-like object (``.cfg`` dict with ``url``), a config dict or a URL.
    Empty string when no server can be told."""
    ep = _endpoint(inst_or_cfg)
    if not ep:
        return ""
    scheme, host, port, _net = ep
    return f"{scheme}://{_fmt_host(host)}:{port}"


def probe_target(inst_or_cfg: Any) -> tuple[str, int] | None:
    """(host, port) a TCP probe can check, None when the server speaks UDP (WireGuard / AmneziaWG / OpenVPN
    over UDP - a TCP connect says nothing about them) or is unknown."""
    ep = _endpoint(inst_or_cfg)
    if not ep or ep[3] == "udp":
        return None
    return ep[1], ep[2]


_SECURITY_RE = re.compile(r"[?&]security=(tls|reality|xtls)\b", re.I)
_SNI_RE = re.compile(r"[?&](?:sni|serverName|peer)=([^&#]+)", re.I)


@lru_cache(maxsize=4096)
def _tls_of_url(url: str) -> tuple[bool, str]:
    """(server speaks TLS / Reality, SNI) of a proxy URL."""
    try:
        from vless2socks.url import parse_proxy_url
        srv = parse_proxy_url(url, strict=False)
        sec = str(getattr(srv, "security", "") or "").lower()
        if sec:
            return sec in ("tls", "reality", "xtls"), str(getattr(srv, "sni", "") or "")
    except Exception:
        pass
    m = _SNI_RE.search(url)
    tls = bool(_SECURITY_RE.search(url)) or url.lower().startswith(("trojan://", "https://"))
    return tls, (m.group(1) if m else "")


def _raw_url_of(inst_or_cfg: Any) -> str:
    if isinstance(inst_or_cfg, str):
        return inst_or_cfg.strip()
    cfg = _cfg_of(inst_or_cfg)
    url = str(cfg.get("url", "") or "").strip()
    if url:
        return url
    for field in ("conf", "wg_conf", "awg_conf"):
        text = cfg.get(field)
        if isinstance(text, str) and "[interface]" in text.lower():
            return text.strip()
    return ""


def probe_spec(inst_or_cfg: Any) -> tuple[str, str, int, str] | None:
    """How the server of a proxy that is not running is probed: ``(source, host, port, extra)`` - SRC_TLS for a
    TLS / Reality server (probe_tls, extra=sni), SRC_GREET for a SOCKS5 server (probe_socks5_greet),
    SRC_AWG for a WireGuard / AmneziaWG server with valid keys (awg_probe.probe_awg_handshake, extra=url/conf),
    SRC_TCP otherwise (plain connect: availability only, and not even that under an app TUN); None when unprobeable."""
    ep = _endpoint(inst_or_cfg)
    if not ep:
        return None
    scheme, host, port, net = ep
    if net == "udp":
        if scheme in _UDP_SCHEMES:
            raw = _raw_url_of(inst_or_cfg)
            if raw:
                try:
                    from vless2socks.awg_probe import can_probe_handshake
                    if can_probe_handshake(raw):
                        return SRC_AWG, host, port, raw
                except Exception:
                    pass
        return None
    if scheme == "socks5":
        return SRC_GREET, host, port, ""
    url = _raw_url_of(inst_or_cfg)
    tls, sni = _tls_of_url(url) if url else (False, "")
    return (SRC_TLS if tls else SRC_TCP), host, port, sni


# ── store ──

class HealthStore:
    """Thread-safe per-server history: last HISTORY_LEN samples ``(ts, ok, latency_ms|None, source)``
    (``samples()`` gives the first three, ``samples(with_source=True)`` all four)."""

    def __init__(self, path: str | os.PathLike | None = None, debounce_s: float = SAVE_DEBOUNCE_S):
        self.path = Path(path) if path is not None else STORE_FILE
        self.debounce_s = float(debounce_s)
        self._lock = threading.RLock()
        self._data: dict[str, deque] = {}
        self._dirty = False
        self._timer: threading.Timer | None = None
        self._attempts: dict[tuple[str, str], float] = {}     # (key, source) -> last probe that recorded nothing
        self._load()

    # persistence
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return                                    # missing or corrupt: start empty
        servers = raw.get("servers") if isinstance(raw, dict) else None
        if not isinstance(servers, dict):
            return
        for key, samples in servers.items():
            if not isinstance(key, str) or not isinstance(samples, list):
                continue
            dq: deque = deque(maxlen=HISTORY_LEN)
            for s in samples[-HISTORY_LEN:]:
                try:
                    ts, ok, lat = float(s[0]), bool(s[1]), s[2]
                    lat = None if lat is None else float(lat)
                    src = str(s[3]) if len(s) > 3 and s[3] else ""     # old files: no source (ping untrusted)
                except Exception:
                    continue
                dq.append((ts, ok, lat, src))
            if dq:
                self._data[key] = dq

    def flush(self) -> None:
        """Write now (when anything changed since the last write)."""
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self._dirty:
                return
            items = sorted(self._data.items(), key=lambda kv: kv[1][-1][0] if kv[1] else 0.0, reverse=True)
            payload = {"version": 1,
                       "servers": {k: [[round(ts, 3), ok, None if lat is None else round(lat, 1), src]
                                       for ts, ok, lat, src in dq] for k, dq in items[:MAX_KEYS]}}
            self._dirty = False
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
            for attempt in range(6):
                try:
                    os.replace(tmp, self.path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(0.05)
        except Exception:
            try:
                tmp.unlink()
            except Exception:
                pass
            with self._lock:
                self._dirty = True                    # try again with the next change

    def _schedule_save(self) -> None:
        if self._timer is not None:
            return
        timer = threading.Timer(self.debounce_s, self.flush)
        timer.daemon = True
        self._timer = timer
        timer.start()

    # data
    def record(self, key: str, ok: bool, latency_ms: float | None, ts: float | None = None,
               source: str = "") -> None:
        """One check. ``source`` says where the latency came from (SRC_*); without one (the GUI sweep, any
        caller that does not say) the sample counts for availability, its latency not (TRUSTED_PING_SOURCES)."""
        if not key:
            return
        sample = (float(ts if ts is not None else time.time()), bool(ok),
                  None if latency_ms is None else float(latency_ms), str(source or ""))
        with self._lock:
            dq = self._data.get(key)
            if dq is None:
                dq = self._data[key] = deque(maxlen=HISTORY_LEN)
            dq.append(sample)
            self._dirty = True
            self._schedule_save()

    def samples(self, key: str, with_source: bool = False) -> list[tuple]:
        """``(ts, ok, latency_ms|None)`` oldest first; ``with_source``: ``(ts, ok, latency_ms|None, source)``."""
        with self._lock:
            got = list(self._data.get(key, ()))
        return got if with_source else [s[:3] for s in got]

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data)

    def note_attempt(self, key: str, source: str, ts: float | None = None) -> None:
        """A probe that recorded nothing (a failed SOCKS probe of a running proxy: its up / down is the GUI
        sweep's to record) still counts for the rate limit of check_pool. In memory only."""
        if key:
            with self._lock:
                self._attempts[(key, source)] = float(ts if ts is not None else time.time())

    def last_ts(self, key: str, source: str) -> float | None:
        """Time of the last sample (or noted attempt) of that source, None when there is none."""
        with self._lock:
            got = [s[0] for s in self._data.get(key, ()) if s[3] == source]
            att = self._attempts.get((key, source))
        if att is not None:
            got.append(att)
        return max(got, default=None)

    @staticmethod
    def _trusted_ping(sample: tuple) -> float | None:
        """The latency of an OK sample when its source is trusted (TRUSTED_PING_SOURCES), else None."""
        _ts, ok, lat, src = sample
        return lat if ok and lat is not None and src in TRUSTED_PING_SOURCES else None

    def stats(self, key: str) -> dict:
        """``avg_ping_ms`` / ``ping_samples`` / ``last_ping_ts`` / ``ping_source``: trusted latencies only;
        ``samples`` / ``success_rate`` / ``consecutive_fails`` / ``last_*_ts``: every sample."""
        samples = self.samples(key, with_source=True)
        n = len(samples)
        oks = [s for s in samples if s[1]]
        pinged = [s for s in oks if self._trusted_ping(s) is not None]
        fails = 0
        for s in reversed(samples):
            if s[1]:
                break
            fails += 1
        return {
            "samples": n,
            "success_rate": (len(oks) / n) if n else 0.0,
            "avg_ping_ms": (sum(s[2] for s in pinged) / len(pinged)) if pinged else None,
            "ping_samples": len(pinged),
            "last_ping_ts": pinged[-1][0] if pinged else None,
            "ping_source": pinged[-1][3] if pinged else None,
            "last_ok_ts": max((s[0] for s in oks), default=None),
            "last_check_ts": max((s[0] for s in samples), default=None),
            "consecutive_fails": fails,
        }

    def score(self, key: str, now: float | None = None) -> float:
        """Higher is better (0..100). Reliability: success rate with exponential decay of old samples, pulled
        towards PRIOR_SUCCESS while there are few samples; ping (decayed average of the OK samples with a
        trusted latency source - TRUSTED_PING_SOURCES; none: the neutral middle) scales it by 0.7..1.0; every
        failure in a row costs FAIL_PENALTY. An unknown server scores ~26 (neutral-low)."""
        samples = self.samples(key, with_source=True)
        now = time.time() if now is None else now
        w_sum = w_ok = p_sum = p_w = 0.0
        for sample in samples:
            ts, ok = sample[0], sample[1]
            w = 0.5 ** (max(0.0, now - ts) / HALF_LIFE_S)
            w_sum += w
            if ok:
                w_ok += w
                lat = self._trusted_ping(sample)
                if lat is not None:
                    p_sum += w * lat
                    p_w += w
        reliability = (w_ok + PRIOR_SUCCESS * PRIOR_WEIGHT) / (w_sum + PRIOR_WEIGHT)
        ping_part = 0.5 if p_w <= 0 else 1.0 / (1.0 + (p_sum / p_w) / PING_REF_MS)
        score = 100.0 * reliability * (0.7 + 0.3 * ping_part)
        fails = 0
        for s in reversed(samples):
            if s[1]:
                break
            fails += 1
        if fails:
            score *= FAIL_PENALTY ** min(fails, FAIL_PENALTY_MAX)
        return 0.0 if math.isnan(score) else score

    def rank(self, keys: Iterable[str]) -> list[str]:
        """Keys best first (equal scores keep the given order); duplicates dropped."""
        now = time.time()
        uniq = list(dict.fromkeys(k for k in keys))
        scored = {k: self.score(k, now) for k in uniq}
        return sorted(uniq, key=lambda k: -scored[k])


_STORE: HealthStore | None = None
_STORE_LOCK = threading.Lock()


def get_store() -> HealthStore:
    global _STORE
    with _STORE_LOCK:
        if _STORE is None:
            _STORE = HealthStore()
        return _STORE


# ── probes ──
def _resolve(host: str, port: int, timeout: float) -> list:
    """getaddrinfo bounded by timeout (it has none of its own: a dead DNS holds it ~10 s). Runs in a daemon
    thread, so a lookup left hanging never holds up the program's exit."""
    box: list = []

    def run():
        try:
            box.append(socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM))
        except Exception:
            box.append([])
    t = threading.Thread(target=run, daemon=True, name="srv-health-dns")
    t.start()
    t.join(timeout)
    return box[0] if box else []


_LAN_NETS = tuple(ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "127.0.0.0/8",
    "::1/128", "fc00::/7", "fe80::/10"))


def _is_lan(ip: str) -> bool:
    """Loopback, link-local or a private LAN range. NOT LAN: 198.18.0.0/15 (fake-ip of an app TUN - Python
    calls it private), CGNAT 100.64.0.0/10, public addresses, names."""
    try:
        addr = ipaddress.ip_address(str(ip).strip("[]").split("%", 1)[0])
    except ValueError:
        return str(ip).strip().lower() == "localhost"
    if getattr(addr, "ipv4_mapped", None):
        addr = addr.ipv4_mapped
    return any(addr in net for net in _LAN_NETS if net.version == addr.version)


def plausible_ms(ms: float | None, ip: str) -> float | None:
    """``ms`` unless it is too fast to have reached a non-LAN address (below MIN_PLAUSIBLE_MS: the local
    stack of an app TUN answered) - then None."""
    if ms is None or ms >= MIN_PLAUSIBLE_MS or _is_lan(ip):
        return ms
    return None


def _connect(host: str, port: int, timeout: float):
    """Yields (socket, ip, perf_counter at connect start) for each address that connects, until the deadline;
    the caller closes the socket. Name resolution is not timed."""
    deadline = time.monotonic() + timeout
    try:
        infos = _resolve(host, int(port), timeout)
    except (ValueError, TypeError):
        return
    for family, stype, proto, _canon, addr in infos:
        left = deadline - time.monotonic()
        if left <= 0:
            return
        sock = socket.socket(family, stype, proto)
        try:
            sock.settimeout(left)
            started = time.perf_counter()
            sock.connect(addr)
        except OSError:
            sock.close()
            continue
        yield sock, str(addr[0]), started


def _tcp_connect(host: str, port: int, timeout: float) -> tuple[float | None, str]:
    for sock, ip, started in _connect(host, port, timeout):
        try:
            return (time.perf_counter() - started) * 1000.0, ip
        finally:
            sock.close()
    return None, ""


def probe_tcp(host: str, port: int, timeout: float = 2.0) -> float | None:
    """TCP connect latency to host:port in ms (name resolution not counted), None when it does not connect.
    NOT a ping under an app TUN (its local stack completes the connect) - check_pool records it as SRC_TCP."""
    return _tcp_connect(host, port, timeout)[0]


def _timed_answer(host: str, port: int, timeout: float, payload: bytes,
                  accept: Callable[[bytes], bool]) -> tuple[bool, float | None]:
    """Connect, send ``payload``, wait for the first bytes of the answer. (ok, ms): ok - the server answered
    and ``accept`` liked it; ms - connect start to the first answer byte (the local stack of an app TUN can
    complete a connect, never answer for the server), None when implausible or not ok."""
    for sock, ip, started in _connect(host, port, timeout):
        try:
            sock.sendall(payload)
            first = sock.recv(16)
            ms = (time.perf_counter() - started) * 1000.0
        except OSError:
            return False, None                     # connected, no answer: the server (or its route) is dead
        finally:
            sock.close()
        if not first or not accept(first):
            return False, None
        return True, plausible_ms(ms, ip)
    return False, None


def _client_hello(sni: str) -> bytes:
    """A real TLS ClientHello (the ssl module's own; the handshake is never finished)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    out = ssl.MemoryBIO()
    obj = ctx.wrap_bio(ssl.MemoryBIO(), out, server_hostname=sni or None)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return out.read()


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(str(host).strip("[]"))
        return True
    except ValueError:
        return False


def probe_tls(host: str, port: int, sni: str = "", timeout: float = 3.0) -> tuple[bool, float | None]:
    """TLS / Reality server: ClientHello (SNI ``sni``, else the host name) and the time from connect start to
    the first TLS record of the answer (ServerHello or an alert - either way the server spoke). (ok, ms)."""
    name = sni or ("" if _is_ip(host) else str(host))
    try:
        hello = _client_hello(name)
    except (ssl.SSLError, ValueError):
        hello = _client_hello("")
    return _timed_answer(host, port, timeout, hello,
                         lambda b: len(b) >= 2 and b[0] in (0x15, 0x16) and b[1] == 0x03)


def probe_socks5_greet(host: str, port: int, timeout: float = 2.0) -> tuple[bool, float | None]:
    """SOCKS5 server: greeting (no auth / user-pass offered) and the time to its answer ``05 xx``. (ok, ms)."""
    return _timed_answer(host, port, timeout, b"\x05\x02\x00\x02", lambda b: b[0] == 0x05)


def probe_via_socks(socks_host: str, socks_port: int, timeout: float = 4.0,
                    server_host: str = "", *, proto: str = "",
                    require_tls: bool = False) -> tuple[bool, float | None]:
    """Through the local SOCKS5 of a running proxy: CONNECT to a fast target and a real request / answer
    (tunnel_probe.PING_TARGETS: HTTP HEAD to 1.1.1.1:80, else DNS over TCP) - the time from the CONNECT to the
    answer is the round trip through the server. For AmneziaWG / WireGuard nodes (or when ``require_tls=True``),
    uses ``tunnel_probe.probe_awg_tunnel`` (HTTP quorum + real TLS handshake) instead of ``PING_TARGETS`` so
    half-dead AWG tunnels never record fake trusted pings. (ok, ms); ms below MIN_PLAUSIBLE_MS for a non-LAN
    ``server_host`` is dropped."""
    host = "127.0.0.1" if socks_host in ("", "0.0.0.0", "::", "[::]") else socks_host
    norm_proto = str(proto or "").strip().lower()
    if require_tls or norm_proto in ("awg", "amneziawg", "wg", "wireguard"):
        from vless2socks.tunnel_probe import probe_awg_tunnel
        try:
            res = probe_awg_tunnel(int(socks_port), host=host, timeout=timeout, check_udp=False)
        except Exception:
            return False, None
        if not res.get("ok"):
            return False, None
        ms = res.get("ms")
        return True, plausible_ms(float(ms) if ms is not None else None, server_host or "0.0.0.0")
    from vless2socks.tunnel_probe import PING_TARGETS, _exchange, _recv_some
    for target_ip, target_port in PING_TARGETS:
        try:
            with socket.create_connection((host, int(socks_port)), timeout=timeout) as s:
                s.settimeout(timeout)
                s.sendall(b"\x05\x01\x00")
                if _recv_some(s, 2) != b"\x05\x00":
                    return False, None
                started = time.perf_counter()
                s.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(target_ip) + target_port.to_bytes(2, "big"))
                reply = _recv_some(s, 10)
                if len(reply) < 2 or reply[1] != 0:
                    continue
                if not _exchange(s, target_port):
                    continue
                ms = (time.perf_counter() - started) * 1000.0
                return True, plausible_ms(ms, server_host or "0.0.0.0")
        except (OSError, ValueError):
            continue
    return False, None


# ── background checks ──
def _default_key(item: Any) -> str:
    if isinstance(item, str):
        return item
    try:
        return server_key(item)
    except Exception:
        return ""


class AsyncChecker:
    """Runs checks off the caller's thread: a daemon dispatcher thread feeds a small pool (at most
    ``max_workers`` checks at once). Items whose key is already queued or in flight are dropped.
    ``check_fn(item)`` returns ``(ok, latency_ms)``, ``(ok, latency_ms, source)`` (SRC_*, see HealthStore.record)
    or None (record nothing). Each result is recorded in the store (under the item's server key) and passed to
    ``on_result(item, ok, latency_ms)`` - called from a worker thread: a Tk caller marshals it with
    ``root.after``."""

    def __init__(self, store: HealthStore | None = None,
                 on_result: Callable[[Any, bool, float | None], None] | None = None,
                 max_workers: int | None = None, key_fn: Callable[[Any], str] | None = None):
        self.store = store
        self.on_result = on_result
        self.max_workers = max_workers or max(1, min(8, os.cpu_count() or 4))
        self.key_fn = key_fn or _default_key
        self._queue: queue.Queue = queue.Queue()
        self._inflight: set = set()
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(self.max_workers)
        self._pool: ThreadPoolExecutor | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _store(self) -> HealthStore:
        return self.store if self.store is not None else get_store()

    def start(self) -> "AsyncChecker":
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop = threading.Event()
            self._slots = threading.Semaphore(self.max_workers)   # cancelled jobs of a stopped run never gave theirs back
            self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="srv-health")
            self._thread = threading.Thread(target=self._dispatch, daemon=True, name="srv-health-dispatch")
            self._thread.start()
        return self

    def stop(self, wait: bool = False) -> None:
        self._stop.set()
        self._queue.put(None)
        with self._lock:
            pool, self._pool = self._pool, None
            thread, self._thread = self._thread, None
            self._inflight.clear()
        if pool is not None:
            pool.shutdown(wait=wait, cancel_futures=True)
        if wait and thread is not None:
            thread.join(timeout=5)
        self._queue = queue.Queue()

    def in_flight(self) -> int:
        with self._lock:
            return len(self._inflight)

    def submit(self, items: Iterable[Any], check_fn: Callable[[Any], tuple[bool, float | None]],
               on_result: Callable[[Any, bool, float | None], None] | None = None) -> list[Any]:
        """Queue checks; returns the items accepted (the others are already queued / in flight)."""
        if self._thread is None or not self._thread.is_alive():
            self.start()
        accepted = []
        for item in items:
            key = self.key_fn(item) or ("id", id(item))
            with self._lock:
                if key in self._inflight:
                    continue
                self._inflight.add(key)
            accepted.append(item)
            self._queue.put((item, key, check_fn, on_result))
        return accepted

    def _dispatch(self) -> None:
        q, slots, pool, stop = self._queue, self._slots, self._pool, self._stop
        while not stop.is_set():
            job = q.get()
            if job is None or stop.is_set():
                break
            while not slots.acquire(timeout=0.5):      # all workers busy; stop() must still end this thread
                if stop.is_set():
                    return
            try:
                pool.submit(self._run, *job, slots)
            except RuntimeError:                       # pool shut down meanwhile
                slots.release()
                break

    def _run(self, item, key, check_fn, on_result, slots) -> None:
        try:
            source, skip = "", False
            try:
                got = check_fn(item)
                if got is None:                         # nothing to record (the check says so)
                    ok, latency, skip = False, None, True
                else:
                    ok, latency = got[0], got[1]
                    source = str(got[2]) if len(got) > 2 and got[2] else ""
                    ok = bool(ok)
                    latency = None if latency is None or not ok else float(latency)
            except Exception:
                ok, latency = False, None
            if isinstance(key, str) and key and not skip:
                try:
                    self._store().record(key, ok, latency, source=source)
                except Exception:
                    pass
            for cb in (on_result, self.on_result):
                if cb is not None:
                    try:
                        cb(item, ok, latency)
                    except Exception:
                        pass
        finally:
            with self._lock:
                self._inflight.discard(key)
            slots.release()


_CHECKER: AsyncChecker | None = None


def get_checker() -> AsyncChecker:
    global _CHECKER
    with _STORE_LOCK:
        if _CHECKER is None:
            _CHECKER = AsyncChecker()
        return _CHECKER


#: check_pool: at most this many servers per call, and a server is not checked again sooner than this
POOL_MAX_PER_CYCLE = 6
POOL_MIN_INTERVAL_S = 300.0


def _is_active_or_reserved(inst: Any) -> bool:
    """True if the instance is running, transitioning (starting/stopping), or chain-reserved."""
    if getattr(inst, "running", False) or getattr(inst, "is_transitioning", False):
        return True
    res = getattr(inst, "is_reserved", None)
    try:
        if callable(res) and res() is True:
            return True
    except Exception:
        pass
    return False


def check_pool(instances: Iterable[Any], on_result: Callable[[Any, bool, float | None], None] | None = None,
               *, max_per_cycle: int = POOL_MAX_PER_CYCLE, min_interval_s: float = POOL_MIN_INTERVAL_S,
               timeout: float = 2.0, store: HealthStore | None = None,
               checker: AsyncChecker | None = None, socks_timeout: float = 4.0,
               extra_running_keys: Iterable[str] | None = None) -> list[Any]:
    """Latency / availability probes of the servers of the pool, rate-limited: a server probed within
    ``min_interval_s`` is skipped, the longest unprobed go first, at most ``max_per_cycle`` per call, one
    probe per server. Non-blocking: returns the instances whose probe was queued.

    - running and healthy proxy (not in transition, not TelegramProxy - its SOCKS may serve Telegram only):
      probe_via_socks through its local SOCKS (``get_listen()``), SRC_SOCKS - the real round trip through the
      server. Only a success is recorded (up / down of a running proxy is the GUI sweep's), a failure only
      counts for the rate limit. Rate limit by the last SRC_SOCKS sample (the sweep records every few s).
    - not running: probe_spec - TLS / Reality: probe_tls (SRC_TLS); SOCKS5 server: probe_socks5_greet
      (SRC_GREET); stopped WireGuard / AmneziaWG: awg_probe.probe_awg_handshake (SRC_AWG, trusted RTT -
      NEVER run when any instance on the same server_key is running, transitioning, or chain-reserved, or
      listed in ``extra_running_keys``); else a plain connect (SRC_TCP, latency not trusted); a connect
      faster than MIN_PLAUSIBLE_MS to a non-LAN address is the local stack of an app TUN - it proves nothing
      and is not recorded.
    - OpenVPN over UDP and incomplete WG/AWG links without keys are skipped."""
    checker = checker if checker is not None else get_checker()
    store = store if store is not None else checker._store()      # results are recorded in the checker's store
    now = time.time()
    picked: dict[str, tuple[float, Any, tuple]] = {}
    insts = list(instances)
    running_keys: set[str] = {str(k) for k in (extra_running_keys or ()) if k}
    for i in insts:
        if _is_active_or_reserved(i):
            try:
                k = server_key(i)
                if k:
                    running_keys.add(k)
            except Exception:
                pass
    # running proxies first: a server one of them is on is measured through it, not probed from outside
    for inst in sorted(insts, key=lambda i: not getattr(i, "running", False)):
        try:
            key = server_key(inst)
            if not key or key in picked:
                continue
            if getattr(inst, "running", False):
                listen = _socks_listen(inst)
                if listen is None:
                    continue
                last = store.last_ts(key, SRC_SOCKS)
                ep = _endpoint(inst)
                srv_host = ep[1] if ep else ""
                srv_port = ep[2] if ep else 0
                srv_proto = ep[0] if ep else ""
                plan: tuple = (SRC_SOCKS, listen[0], listen[1], (srv_host, srv_port, srv_proto))
            else:
                if _is_active_or_reserved(inst):
                    continue                                       # transitioning or chain-reserved: never probe
                spec = probe_spec(inst)
                if spec is None:
                    continue
                if spec[0] == SRC_AWG and key in running_keys:
                    continue                                       # never disturb an active/reserved AWG/WG session
                last = max((t for t in (store.stats(key)["last_check_ts"], store.last_ts(key, SRC_TCP),
                                        store.last_ts(key, SRC_AWG))
                            if t is not None), default=None)
                plan = spec
        except Exception:
            continue
        if last is not None and now - last < min_interval_s:
            continue
        picked[key] = (last or 0.0, inst, plan)
    order = sorted(picked.values(), key=lambda p: p[0])[:max(0, int(max_per_cycle))]
    items = [inst for _last, inst, _plan in order]
    if not items:
        return []
    plans = {id(inst): plan for _last, inst, plan in order}

    def check(inst):
        plan = plans.get(id(inst))
        if plan is None:
            return False, None
        source, host, port = plan[0], plan[1], plan[2]
        key = server_key(inst)
        if source == SRC_SOCKS:
            srv_host, _srv_port, srv_proto = plan[3]
            ok, ms = probe_via_socks(host, port, timeout=socks_timeout, server_host=srv_host, proto=srv_proto)
            if not ok:
                store.note_attempt(key, SRC_SOCKS)
                return None
            return True, ms, SRC_SOCKS
        if source == SRC_AWG:
            if _is_active_or_reserved(inst):
                return None
            from vless2socks.awg_probe import probe_awg_handshake
            res = probe_awg_handshake(plan[3], timeout=timeout)
            ok = res.get("ok")
            if ok is None:
                store.note_attempt(key, SRC_AWG)
                return None
            if not ok:
                return False, None, SRC_AWG
            raw_ms = res.get("ms")
            ms = plausible_ms(float(raw_ms) if raw_ms is not None else None, host)
            return True, ms, SRC_AWG
        if source == SRC_TLS:
            ok, ms = probe_tls(host, port, sni=plan[3], timeout=timeout)
            return ok, ms, SRC_TLS
        if source == SRC_GREET:
            ok, ms = probe_socks5_greet(host, port, timeout=timeout)
            return ok, ms, SRC_GREET
        ms, ip = _tcp_connect(host, port, timeout)
        if ms is not None and plausible_ms(ms, ip) is None:
            store.note_attempt(key, SRC_TCP)        # the local stack answered: nothing known about the server
            return None
        return ms is not None, ms, SRC_TCP

    return checker.submit(items, check, on_result=on_result)


def _socks_listen(inst: Any) -> tuple[str, int] | None:
    """(host, port) of the local SOCKS of a running, healthy proxy that can be measured through it."""
    if getattr(inst, "is_transitioning", False) or not getattr(inst, "healthy", True):
        return None
    try:
        tg = getattr(inst, "is_telegram_proxy", None)
        if callable(tg) and tg():
            return None
        get_listen = getattr(inst, "get_listen", None)
        if get_listen is None:
            return None
        h, p = get_listen()
        port = int(p)
    except Exception:
        return None
    return (str(h or "127.0.0.1"), port) if 0 < port < 65536 else None
