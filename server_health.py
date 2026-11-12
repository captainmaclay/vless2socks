"""Server health history and ranking (no Tk).

Every status check of a proxy's remote server (the periodic GUI sweep through the local SOCKS of a running
proxy, a cheap TCP connect to the server of a proxy that is not running) is recorded here per *server*:
``server_key`` names the remote end (``scheme://host:port``), so two proxies on the same server share one
history. ``HealthStore.score`` / ``rank`` turn that history into an order (reliable and fast first) that
Auto-Rotation (auto_rotation.py) uses to pick the next server.

The store lives in ``runtime/server_health.json``: loaded on first use, written atomically, debounced
(at most once per ``SAVE_DEBOUNCE_S``), a corrupt file is ignored.

Public API: server_key, HealthStore (record / stats / score / rank / flush), get_store, probe_tcp,
probe_target, AsyncChecker (start / stop / submit), get_checker, check_pool.
"""

from __future__ import annotations

import json
import math
import os
import queue
import re
import socket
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

__all__ = ["server_key", "HealthStore", "get_store", "probe_tcp", "probe_target", "AsyncChecker",
           "get_checker", "check_pool", "STORE_FILE"]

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


# ── store ──

class HealthStore:
    """Thread-safe per-server history: last HISTORY_LEN samples ``(ts, ok, latency_ms|None)``."""

    def __init__(self, path: str | os.PathLike | None = None, debounce_s: float = SAVE_DEBOUNCE_S):
        self.path = Path(path) if path is not None else STORE_FILE
        self.debounce_s = float(debounce_s)
        self._lock = threading.RLock()
        self._data: dict[str, deque] = {}
        self._dirty = False
        self._timer: threading.Timer | None = None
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
                except Exception:
                    continue
                dq.append((ts, ok, lat))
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
                       "servers": {k: [[round(ts, 3), ok, None if lat is None else round(lat, 1)]
                                       for ts, ok, lat in dq] for k, dq in items[:MAX_KEYS]}}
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
    def record(self, key: str, ok: bool, latency_ms: float | None, ts: float | None = None) -> None:
        if not key:
            return
        sample = (float(ts if ts is not None else time.time()), bool(ok),
                  None if latency_ms is None else float(latency_ms))
        with self._lock:
            dq = self._data.get(key)
            if dq is None:
                dq = self._data[key] = deque(maxlen=HISTORY_LEN)
            dq.append(sample)
            self._dirty = True
            self._schedule_save()

    def samples(self, key: str) -> list[tuple[float, bool, float | None]]:
        with self._lock:
            return list(self._data.get(key, ()))

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data)

    def stats(self, key: str) -> dict:
        samples = self.samples(key)
        n = len(samples)
        oks = [s for s in samples if s[1]]
        pings = [s[2] for s in oks if s[2] is not None]
        fails = 0
        for s in reversed(samples):
            if s[1]:
                break
            fails += 1
        return {
            "samples": n,
            "success_rate": (len(oks) / n) if n else 0.0,
            "avg_ping_ms": (sum(pings) / len(pings)) if pings else None,
            "last_ok_ts": max((s[0] for s in oks), default=None),
            "last_check_ts": max((s[0] for s in samples), default=None),
            "consecutive_fails": fails,
        }

    def score(self, key: str, now: float | None = None) -> float:
        """Higher is better (0..100). Reliability: success rate with exponential decay of old samples, pulled
        towards PRIOR_SUCCESS while there are few samples; ping (decayed average of OK samples) scales it by
        0.7..1.0; every failure in a row costs FAIL_PENALTY. An unknown server scores ~26 (neutral-low)."""
        samples = self.samples(key)
        now = time.time() if now is None else now
        w_sum = w_ok = p_sum = p_w = 0.0
        for ts, ok, lat in samples:
            w = 0.5 ** (max(0.0, now - ts) / HALF_LIFE_S)
            w_sum += w
            if ok:
                w_ok += w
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


def probe_tcp(host: str, port: int, timeout: float = 2.0) -> float | None:
    """TCP connect latency to host:port in ms (name resolution not counted), None when it does not connect."""
    deadline = time.monotonic() + timeout
    try:
        infos = _resolve(host, int(port), timeout)
    except (ValueError, TypeError):
        return None
    for family, stype, proto, _canon, addr in infos:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        sock = socket.socket(family, stype, proto)
        try:
            sock.settimeout(left)
            started = time.perf_counter()
            sock.connect(addr)
            return (time.perf_counter() - started) * 1000.0
        except OSError:
            continue
        finally:
            try:
                sock.close()
            except OSError:
                pass
    return None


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
    Each result is recorded in the store (under the item's server key) and passed to ``on_result(item, ok,
    latency_ms)`` - called from a worker thread: a Tk caller marshals it with ``root.after``."""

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
            try:
                ok, latency = check_fn(item)
                ok = bool(ok)
                latency = None if latency is None or not ok else float(latency)
            except Exception:
                ok, latency = False, None
            if isinstance(key, str) and key:
                try:
                    self._store().record(key, ok, latency)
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


def check_pool(instances: Iterable[Any], on_result: Callable[[Any, bool, float | None], None] | None = None,
               *, max_per_cycle: int = POOL_MAX_PER_CYCLE, min_interval_s: float = POOL_MIN_INTERVAL_S,
               timeout: float = 2.0, store: HealthStore | None = None,
               checker: AsyncChecker | None = None) -> list[Any]:
    """Cheap TCP probe of the servers of proxies that are NOT running (``inst.running`` false). Rate-limited:
    servers checked within ``min_interval_s`` are skipped, the longest unchecked go first, at most
    ``max_per_cycle`` per call; one probe per server. UDP servers (wg / awg) are skipped. Non-blocking:
    returns the instances whose probe was queued."""
    checker = checker if checker is not None else get_checker()
    store = store if store is not None else checker._store()      # results are recorded in the checker's store
    now = time.time()
    picked: dict[str, tuple[float, Any]] = {}
    for inst in instances:
        if getattr(inst, "running", False):
            continue
        try:
            if probe_target(inst) is None:
                continue
            key = server_key(inst)
        except Exception:
            continue
        if not key or key in picked:
            continue
        last = store.stats(key)["last_check_ts"]
        if last is not None and now - last < min_interval_s:
            continue
        picked[key] = (last or 0.0, inst)
    order = sorted(picked.values(), key=lambda p: p[0])[:max(0, int(max_per_cycle))]
    items = [inst for _last, inst in order]
    if not items:
        return []

    def check(inst):
        target = probe_target(inst)
        if target is None:
            return False, None
        ms = probe_tcp(target[0], target[1], timeout=timeout)
        return ms is not None, ms

    return checker.submit(items, check, on_result=on_result)
