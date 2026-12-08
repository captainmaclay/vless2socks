"""WireGuard / AmneziaWG Clock Guard (TAI64N anti-replay protection).

WireGuard (and AmneziaWG) embed an encrypted TAI64N UTC timestamp from the client's wall
clock into every Noise_IKpsk2 handshake initiation. The server keeps the highest TAI64N
timestamp ever seen per peer in RAM and silently drops any handshake with an older timestamp
until either real UTC catches up or the server reloads the peer.

If Windows jumps forward in UTC (e.g. reading local-time RTC with an EST/MSK mismatch after
wake/boot) and a WireGuard node handshakes before NTP corrects the clock backward, the peer
gets locked out on the server for hours regardless of restarts or Wi-Fi switches.

This module provides a 3-part defense:
  1. Wall-clock vs monotonic-clock jump detection (detects forward/backward shifts live).
  2. Real-UTC quorum from independent HTTP `Date:` response headers (passively fed by
     existing `socks_client.http_get_via_socks5` probes, plus an on-demand quick probe
     when starting WG/AWG without a fresh quorum). Works even when UDP/123 NTP is blocked.
  3. Persisted per-peer `max_sent_utc` watermark (`runtime/wg_clock_guard.json`, keyed by
     endpoint + hashed public key — never stores private keys).
     - Blocks WG/AWG launch when local UTC is ahead of real UTC (> FUTURE_SKEW_BLOCK_S),
       preventing server poisoning and optionally triggering `w32tm /resync /force`.
     - Diagnoses TAI64N rollback (`now_utc < max_sent_utc`) so watcher stops useless
       15-second restart loops and surfaces the exact unlock time in the UI, while
       automatically clearing the watermark if a periodic check succeeds (server restarted).
"""

from __future__ import annotations

import datetime as _dt
import email.utils as _email_utils
import hashlib
import ipaddress
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional
from urllib.parse import parse_qs, urlsplit

log = logging.getLogger("vless2socks.wg_clock_guard")

WG_SCHEMES = ("wireguard", "wg", "amneziawg", "awg")

# Thresholds (seconds)
JUMP_THRESHOLD_S = 30.0          # wall vs monotonic drift that invalidates cached samples
FUTURE_SKEW_BLOCK_S = 45.0       # local UTC ahead of real UTC by >45s -> block WG start
SKEW_WARN_S = 45.0               # local UTC behind real UTC by >45s -> trigger NTP resync
SAMPLE_TTL_S = 300.0             # HTTP Date samples stay valid for 5 min (unless clock jumps)
QUORUM_MIN_PROVIDERS = 2         # >=2 independent domains must agree
QUORUM_AGREE_S = 15.0            # max spread between agreeing providers
ROLLBACK_TOLERANCE_S = 5.0       # small jitter tolerance against persisted max_sent_utc
RESYNC_COOLDOWN_S = 60.0         # throttle w32tm /resync calls
STATE_SAVE_MIN_INTERVAL_S = 60.0 # throttle steady-state disk saves on ok=True
PROBE_TIMEOUT_S = 2.0            # quick active HTTP Date probe budget

# Independent HTTP hosts for on-demand real-UTC check (plain HTTP HEAD, minimal bytes)
DATE_PROBE_HOSTS: tuple[tuple[str, int, str], ...] = (
    ("www.gstatic.com", 80, "/generate_204"),
    ("cp.cloudflare.com", 80, "/generate_204"),
    ("www.msftconnecttest.com", 80, "/connecttest.txt"),
)

_DEFAULT_STATE_PATH = Path(__file__).resolve().parent.parent / "runtime" / "wg_clock_guard.json"


@dataclass(frozen=True)
class ClockGuardDecision:
    allowed: bool
    reason: str = ""                     # "", "clock_ahead", "clock_unverified", "tai64n_rollback"
    skew_s: Optional[float] = None       # local_utc - real_utc (>0 means local clock is ahead)
    blocked_until_utc: Optional[float] = None
    message: str = ""


def is_wg_url(url: str) -> bool:
    s = str(url or "").strip().lower()
    return any(s.startswith(f"{sch}://") for sch in WG_SCHEMES)


def peer_key(url: str) -> Optional[str]:
    """Stable, secret-free identifier for a WireGuard / AmneziaWG peer (`proto:host:port|pkhash`)."""
    raw = str(url or "").strip()
    if not is_wg_url(raw):
        return None
    try:
        u = urlsplit(raw)
    except Exception:
        return None
    scheme = (u.scheme or "").lower()
    if scheme == "wg":
        scheme = "wireguard"
    elif scheme == "awg":
        scheme = "amneziawg"
    host = (u.hostname or "").strip().lower()
    port = u.port or 51820
    if not host:
        return None
    qs = parse_qs(u.query, keep_blank_values=False)
    # Include both peer public key and client identity hash (never raw private key) so rotating
    # client keypair gets a fresh TAI64N slot on the server!
    peer_pk = (qs.get("peer_pk") or qs.get("publickey") or qs.get("public_key") or qs.get("pub") or [""])[0]
    priv_pk = (qs.get("pk") or qs.get("privatekey") or qs.get("private_key") or [u.username or ""])[0]
    ident_src = f"{peer_pk.strip()}|{priv_pk.strip()}".encode("utf-8", errors="ignore")
    ident_hash = hashlib.sha256(ident_src).hexdigest()[:12]
    return f"{scheme}:{host}:{port}|{ident_hash}"


def peer_endpoint(url: str) -> str:
    try:
        u = urlsplit(str(url or "").strip())
        host = (u.hostname or "").strip().lower()
        port = u.port or 51820
        return f"{host}:{port}" if host else ""
    except Exception:
        return ""


def _provider_of_host(host: str) -> Optional[str]:
    """Normalize hostname to an independent provider bucket (registrable domain); reject IPs/LAN."""
    h = str(host or "").strip().lower().rstrip(".")
    if not h or h == "localhost":
        return None
    try:
        ipaddress.ip_address(h)
        return None
    except ValueError:
        pass
    parts = [p for p in h.split(".") if p]
    if len(parts) < 2:
        return None
    if parts[-1] in ("local", "lan", "internal", "home", "corp"):
        return None
    return ".".join(parts[-2:])


def parse_http_date(value: str) -> Optional[float]:
    """Parse RFC 7231 / RFC 2822 HTTP Date header into POSIX UTC timestamp."""
    s = str(value or "").strip()
    if not s:
        return None
    try:
        dt = _email_utils.parsedate_to_datetime(s)
        if dt is None:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        ts = dt.timestamp()
        # Sanity range: 2020-01-01 .. 2100-01-01
        if 1577836800.0 <= ts <= 4102444800.0:
            return float(ts)
    except Exception:
        return None
    return None


def extract_date_from_http_head(head_bytes: bytes) -> Optional[float]:
    """Extract and parse `Date:` header from raw HTTP response header block."""
    if not head_bytes:
        return None
    try:
        lines = head_bytes.split(b"\r\n")[1:]
    except Exception:
        return None
    for line in lines:
        if len(line) > 5 and line[:5].lower() == b"date:":
            val = line[5:].decode("latin-1", errors="ignore").strip()
            return parse_http_date(val)
    return None


def _fmt_duration(seconds: float) -> str:
    sec = max(0, int(round(abs(seconds))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h and m:
        return f"{h} ч {m} мин"
    if h:
        return f"{h} ч"
    if m:
        return f"{m} мин {s} с" if s and m < 5 else f"{m} мин"
    return f"{s} с"


def _fmt_utc_and_local(ts: float) -> str:
    try:
        dt_utc = _dt.datetime.fromtimestamp(ts, tz=_dt.timezone.utc)
        dt_loc = dt_utc.astimezone()
        return f"{dt_utc.strftime('%H:%M')} UTC ({dt_loc.strftime('%H:%M')} локально)"
    except Exception:
        return f"{int(ts)}"


def _in_test_env() -> bool:
    return bool(
        os.environ.get("PYTEST_CURRENT_TEST")
        or os.environ.get("VLESS2SOCKS_DISABLE_CLOCK_PROBE")
        or "unittest" in sys.modules
        or "pytest" in sys.modules
    )


def _default_resync_windows() -> bool:
    """Best-effort non-blocking Windows NTP resync (succeeds when elevated; harmless otherwise)."""
    if sys.platform != "win32" or _in_test_env():
        return False
    try:
        kw = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
        r = subprocess.run(
            ["w32tm", "/resync", "/force"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=8,
            **kw,
        )
        return r.returncode == 0
    except Exception:
        return False


def _http_head_date_direct(host: str, port: int, path: str, timeout: float) -> Optional[float]:
    sock = None
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
        sock.settimeout(timeout)
        req = (
            f"HEAD {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "User-Agent: vless2socks\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 8192:
            chunk = sock.recv(2048)
            if not chunk:
                break
            raw += chunk
        head = raw.partition(b"\r\n\r\n")[0]
        return extract_date_from_http_head(head)
    except Exception:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


def _http_head_date_via_socks5(
    socks_port: int, host: str, port: int, path: str, timeout: float
) -> Optional[float]:
    sock = None
    try:
        sock = socket.create_connection(("127.0.0.1", int(socks_port)), timeout=timeout)
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        if sock.recv(2) != b"\x05\x00":
            return None
        hb = host.encode("ascii")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + int(port).to_bytes(2, "big"))
        head_rep = sock.recv(4)
        if len(head_rep) < 4 or head_rep[1] != 0:
            return None
        atyp = head_rep[3]
        if atyp == 1:
            sock.recv(6)
        elif atyp == 4:
            sock.recv(18)
        elif atyp == 3:
            n = sock.recv(1)
            if n:
                sock.recv(n[0] + 2)
        req = (
            f"HEAD {path} HTTP/1.1\r\n"
            f"Host: {host}\r\n"
            "User-Agent: vless2socks\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        sock.sendall(req)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 8192:
            chunk = sock.recv(2048)
            if not chunk:
                break
            raw += chunk
        head = raw.partition(b"\r\n\r\n")[0]
        return extract_date_from_http_head(head)
    except Exception:
        return None
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


class WgClockGuard:
    """Thread-safe WireGuard / AmneziaWG clock skew & TAI64N rollback guard."""

    def __init__(
        self,
        *,
        state_path: Optional[Path] = _DEFAULT_STATE_PATH,
        wall_clock: Callable[[], float] = time.time,
        mono_clock: Callable[[], float] = time.monotonic,
        resync_fn: Optional[Callable[[], bool]] = None,
        active_probe_enabled: Optional[bool] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._state_path = Path(state_path) if state_path is not None else None
        self._wall = wall_clock
        self._mono = mono_clock
        self._resync_fn = resync_fn if resync_fn is not None else _default_resync_windows
        self._active_probe_enabled = (not _in_test_env()) if active_probe_enabled is None else bool(active_probe_enabled)

        now_w = float(self._wall())
        now_m = float(self._mono())
        self._last_wall = now_w
        self._last_mono = now_m
        self._suspect_future = False
        self._last_jump_delta = 0.0
        self._last_resync_mono = -1e18
        self._last_save_mono = -1e18

        # provider -> (mono_ts, skew_s) where skew_s = local_wall_at_sample - server_utc
        self._samples: dict[str, tuple[float, float]] = {}
        # peer_key -> {"max_sent_utc": float, "updated_at": float, "endpoint": str}
        self._peers: dict[str, dict] = {}
        self._persisted_last_wall: Optional[float] = None
        self._load_state()

    # ── persistence ──
    def _load_state(self) -> None:
        if self._state_path is None:
            return
        try:
            if not self._state_path.exists():
                return
            raw = json.loads(self._state_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(raw, dict):
                peers = raw.get("peers")
                if isinstance(peers, dict):
                    for k, v in peers.items():
                        if isinstance(v, dict) and isinstance(v.get("max_sent_utc"), (int, float)):
                            self._peers[str(k)] = {
                                "max_sent_utc": float(v["max_sent_utc"]),
                                "updated_at": float(v.get("updated_at") or v["max_sent_utc"]),
                                "endpoint": str(v.get("endpoint") or ""),
                            }
                lw = raw.get("last_wall_utc")
                if isinstance(lw, (int, float)):
                    self._persisted_last_wall = float(lw)
        except Exception as exc:
            log.debug("wg_clock_guard load failed: %s", exc)

    def _save_state_locked(self, *, force: bool = False) -> None:
        if self._state_path is None:
            return
        now_m = float(self._mono())
        if not force and (now_m - self._last_save_mono) < STATE_SAVE_MIN_INTERVAL_S:
            return
        self._last_save_mono = now_m
        payload = {
            "peers": self._peers,
            "last_wall_utc": float(self._wall()),
        }
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self._state_path)
        except Exception as exc:
            log.debug("wg_clock_guard save failed: %s", exc)

    # ── jump detection ──
    def _poll_jump_locked(self) -> float:
        """Detect live wall-clock jumps relative to monotonic clock. Returns drift (s) if jumped, else 0."""
        now_w = float(self._wall())
        now_m = float(self._mono())
        dw = now_w - self._last_wall
        dm = now_m - self._last_mono
        drift = dw - dm
        self._last_wall = now_w
        self._last_mono = now_m
        if abs(drift) >= JUMP_THRESHOLD_S:
            self._samples.clear()
            self._last_jump_delta = drift
            if drift > 0:
                self._suspect_future = True
                log.warning(
                    "wg_clock_guard: forward wall-clock jump detected (+%.1fs); holding WG/AWG until UTC quorum",
                    drift,
                )
            else:
                # Clock moved backward: clear suspect_future so we re-verify cleanly
                self._suspect_future = False
                log.warning(
                    "wg_clock_guard: backward wall-clock jump detected (%.1fs); invalidated cached UTC samples",
                    drift,
                )
            return drift
        return 0.0

    # ── HTTP Date quorum ──
    def record_http_date(self, host: str, server_utc: Optional[float]) -> None:
        """Record an HTTP `Date:` timestamp observed from `host`."""
        if server_utc is None:
            return
        provider = _provider_of_host(host)
        if not provider:
            return
        try:
            srv = float(server_utc)
        except (TypeError, ValueError):
            return
        if not (1577836800.0 <= srv <= 4102444800.0):
            return
        with self._lock:
            self._poll_jump_locked()
            now_w = float(self._wall())
            now_m = float(self._mono())
            skew = now_w - srv
            self._samples[provider] = (now_m, skew)
            # Clear suspect_future once we have a fresh quorum that says clock is NOT ahead
            q_skew = self._quorum_skew_locked(now_m)
            if q_skew is not None and q_skew <= FUTURE_SKEW_BLOCK_S:
                self._suspect_future = False

    def _quorum_skew_locked(self, now_m: Optional[float] = None) -> Optional[float]:
        """Return median `local_utc - real_utc` if >=QUORUM_MIN_PROVIDERS fresh providers agree."""
        t = float(self._mono()) if now_m is None else float(now_m)
        fresh: list[float] = []
        for prov in list(self._samples):
            ts_m, skew = self._samples[prov]
            if (t - ts_m) > SAMPLE_TTL_S or (t - ts_m) < -5.0:
                self._samples.pop(prov, None)
            else:
                fresh.append(skew)
        if len(fresh) < QUORUM_MIN_PROVIDERS:
            return None
        fresh.sort()
        # Find largest agreeing cluster within QUORUM_AGREE_S
        best_cluster: list[float] = []
        for i in range(len(fresh)):
            cluster = [x for x in fresh[i:] if (x - fresh[i]) <= QUORUM_AGREE_S]
            if len(cluster) > len(best_cluster):
                best_cluster = cluster
        if len(best_cluster) < QUORUM_MIN_PROVIDERS:
            return None
        mid = len(best_cluster) // 2
        if len(best_cluster) % 2 == 1:
            return best_cluster[mid]
        return 0.5 * (best_cluster[mid - 1] + best_cluster[mid])

    def estimate_skew(self) -> Optional[float]:
        with self._lock:
            self._poll_jump_locked()
            return self._quorum_skew_locked()

    def has_fresh_quorum(self) -> bool:
        return self.estimate_skew() is not None

    def refresh_real_utc(
        self,
        socks_ports: Iterable[int] = (),
        *,
        timeout: float = PROBE_TIMEOUT_S,
    ) -> Optional[float]:
        """Actively query independent HTTP Date headers (via socks_ports and/or direct) until quorum."""
        if not self._active_probe_enabled:
            return self.estimate_skew()
        ports = []
        for p in socks_ports or ():
            try:
                pi = int(p)
            except (TypeError, ValueError):
                continue
            if 1 <= pi <= 65535 and pi not in ports:
                ports.append(pi)

        done = threading.Event()

        def _probe_one(host: str, port: int, path: str, sp: Optional[int]) -> None:
            if done.is_set():
                return
            ts = (
                _http_head_date_via_socks5(sp, host, port, path, timeout)
                if sp is not None
                else _http_head_date_direct(host, port, path, timeout)
            )
            if ts is not None:
                self.record_http_date(host, ts)
                if self.has_fresh_quorum():
                    done.set()

        threads: list[threading.Thread] = []
        # Try through provided SOCKS bridges first (works when direct internet is filtered),
        # plus direct in parallel so it also works before bridges are up.
        targets: list[tuple[str, int, str, Optional[int]]] = []
        for sp in ports[:2]:
            for host, port, path in DATE_PROBE_HOSTS:
                targets.append((host, port, path, sp))
        for host, port, path in DATE_PROBE_HOSTS:
            targets.append((host, port, path, None))

        for host, port, path, sp in targets:
            th = threading.Thread(
                target=_probe_one, args=(host, port, path, sp), daemon=True, name="wg-clock-probe"
            )
            th.start()
            threads.append(th)

        done.wait(timeout=max(0.2, float(timeout)))
        return self.estimate_skew()

    def _maybe_trigger_resync_locked(self) -> None:
        now_m = float(self._mono())
        if (now_m - self._last_resync_mono) < RESYNC_COOLDOWN_S:
            return
        self._last_resync_mono = now_m
        fn = self._resync_fn
        if fn is None:
            return
        threading.Thread(target=fn, daemon=True, name="wg-clock-resync").start()

    # ── peer TAI64N tracking ──
    def note_peer_started(self, url: str) -> None:
        """Record that a WG/AWG peer actually launched and may send TAI64N at current wall UTC."""
        pk = peer_key(url)
        if not pk:
            return
        with self._lock:
            self._poll_jump_locked()
            skew = self._quorum_skew_locked()
            # Never poison our own watermark if we already know the local clock is ahead
            if skew is not None and skew > FUTURE_SKEW_BLOCK_S:
                return
            now_w = float(self._wall())
            entry = self._peers.get(pk)
            prev = float(entry["max_sent_utc"]) if entry else 0.0
            if now_w > prev:
                self._peers[pk] = {
                    "max_sent_utc": now_w,
                    "updated_at": now_w,
                    "endpoint": peer_endpoint(url),
                }
                self._save_state_locked(force=True)

    def note_peer_ok(self, url: str) -> None:
        """Record a confirmed working WG/AWG tunnel.
        If the peer was previously flagged as rolled back (e.g. server WG was restarted),
        resets `max_sent_utc` down to `now_w` so normal operation resumes immediately."""
        pk = peer_key(url)
        if not pk:
            return
        with self._lock:
            self._poll_jump_locked()
            now_w = float(self._wall())
            entry = self._peers.get(pk)
            prev = float(entry["max_sent_utc"]) if entry else 0.0
            was_rollback = prev > now_w + ROLLBACK_TOLERANCE_S
            self._peers[pk] = {
                "max_sent_utc": now_w if was_rollback else max(prev, now_w),
                "updated_at": now_w,
                "endpoint": peer_endpoint(url),
            }
            self._save_state_locked(force=was_rollback)

    def peer_rollback_until(self, url: str) -> Optional[float]:
        """Return `max_sent_utc` if `now_utc` is behind what this peer already sent, else None."""
        pk = peer_key(url)
        if not pk:
            return None
        with self._lock:
            self._poll_jump_locked()
            entry = self._peers.get(pk)
            if not entry:
                return None
            max_utc = float(entry.get("max_sent_utc") or 0.0)
            now_w = float(self._wall())
            if max_utc > now_w + ROLLBACK_TOLERANCE_S:
                return max_utc
            return None

    # ── main decision gates ──
    def check_start(
        self,
        url: str,
        *,
        bridge_port: Optional[int] = None,
        extra_socks_ports: Iterable[int] = (),
        trigger_resync: bool = True,
        allow_active_probe: bool = True,
    ) -> ClockGuardDecision:
        """Pre-flight check before launching a WireGuard / AmneziaWG process.

        Blocks launch (`allowed=False`) if:
          - Local UTC is confirmed ahead of real UTC by > FUTURE_SKEW_BLOCK_S (`clock_ahead`), OR
          - A live forward wall-clock jump was just detected and real UTC is not yet verified (`clock_unverified`).

        Returns `allowed=True` with `reason="tai64n_rollback"` when local UTC rolled back behind a
        previously sent watermark — allowing gentle checks in case the server restarted, while letting
        callers suppress aggressive restart loops and show the exact diagnosis.
        """
        if not is_wg_url(url):
            return ClockGuardDecision(allowed=True)

        with self._lock:
            self._poll_jump_locked()
            skew = self._quorum_skew_locked()
            suspect = self._suspect_future

        if skew is None and allow_active_probe and self._active_probe_enabled:
            ports = [p for p in ([bridge_port] + list(extra_socks_ports or ())) if p]
            skew = self.refresh_real_utc(socks_ports=ports)

        with self._lock:
            self._poll_jump_locked()
            if skew is None:
                skew = self._quorum_skew_locked()
            suspect = self._suspect_future

            if skew is not None and skew > FUTURE_SKEW_BLOCK_S:
                if trigger_resync:
                    self._maybe_trigger_resync_locked()
                msg = (
                    f"часы спешат на +{_fmt_duration(skew)} относительно UTC — "
                    "запуск WireGuard/AmneziaWG приостановлен, чтобы сервер не заблокировал handshake (TAI64N); "
                    "синхронизируйте время Windows"
                )
                return ClockGuardDecision(
                    allowed=False,
                    reason="clock_ahead",
                    skew_s=skew,
                    message=msg,
                )

            if skew is None and suspect:
                if trigger_resync:
                    self._maybe_trigger_resync_locked()
                msg = (
                    f"зафиксирован скачок часов вперёд (+{_fmt_duration(self._last_jump_delta)}) — "
                    "ожидание проверки UTC перед запуском WireGuard/AmneziaWG"
                )
                return ClockGuardDecision(
                    allowed=False,
                    reason="clock_unverified",
                    skew_s=None,
                    message=msg,
                )

            if skew is not None and skew < -SKEW_WARN_S and trigger_resync:
                self._maybe_trigger_resync_locked()

            # Check persisted TAI64N rollback
            pk = peer_key(url)
            entry = self._peers.get(pk) if pk else None
            now_w = float(self._wall())
            if entry:
                max_utc = float(entry.get("max_sent_utc") or 0.0)
                if max_utc > now_w + ROLLBACK_TOLERANCE_S:
                    rem = max_utc - now_w
                    msg = (
                        f"откат системных часов: сервер WireGuard помнит TAI64N до {_fmt_utc_and_local(max_utc)} "
                        f"(осталось ~{_fmt_duration(rem)} или перезапуск WG на сервере)"
                    )
                    return ClockGuardDecision(
                        allowed=True,
                        reason="tai64n_rollback",
                        skew_s=skew,
                        blocked_until_utc=max_utc,
                        message=msg,
                    )

            return ClockGuardDecision(allowed=True, skew_s=skew)

    def check_peer_status(self, url: str) -> ClockGuardDecision:
        """Non-blocking status check for watcher ticks (no network probe)."""
        return self.check_start(url, trigger_resync=True, allow_active_probe=False)


_GUARD_LOCK = threading.Lock()
_GUARD_SINGLETON: Optional[WgClockGuard] = None


def get_guard() -> WgClockGuard:
    global _GUARD_SINGLETON
    with _GUARD_LOCK:
        if _GUARD_SINGLETON is None:
            _GUARD_SINGLETON = WgClockGuard()
        return _GUARD_SINGLETON


def record_http_date(host: str, server_utc: Optional[float]) -> None:
    try:
        get_guard().record_http_date(host, server_utc)
    except Exception:
        pass


def record_http_head(host: str, head_bytes: bytes) -> None:
    try:
        ts = extract_date_from_http_head(head_bytes)
        if ts is not None:
            get_guard().record_http_date(host, ts)
    except Exception:
        pass
