"""Auto-Rotation: a Watcher mode that keeps up only a small, healthy rotation set of the current WorkSpace.

With Auto-Rotation on, the Watcher keeps up ONLY
* the rotation set of the current WorkSpace (proxy_watcher.get_scope): N VLESS + M AmneziaWG servers
  (Options: ``auto_rotation_vless_count`` = 15, ``auto_rotation_awg_count`` = 5);
* the always-watched proxies (proxy_watcher.always_watched: SystemProxy = the SystemProfile flag, WorkProxy,
  Bridge, TelegramProxy) - they never count toward the set and are never stopped by the rotation;
* the nodes the chains kept up need (chains_model.needed_nodes: bridges, hops, exits) - kept up and, like the
  nodes a chain reserved, never rotated or stopped (is_pinned).
Everything else of the WorkSpace is neither started nor revived (a running one is left alone, unless the
rotation itself started it: rotation-started proxies that leave the set are stopped to save resources).

Selection: candidates are ranked by the health history (server_health: success rate and ping -> score).
A running, healthy proxy is adopted first (it is verified already and costs nothing); then the best by score
(a server with little history scores neutral-low). The set is sticky (runtime/auto_rotation.json, per
WorkSpace): a healthy member is swapped only when a candidate beats it by a clear margin (hysteresis), after it
held its place MIN_HOLD_S, at most one swap per SWAP_COOLDOWN_S.

Replenishment: a member that stops answering (FAIL_THRESHOLD consecutive failed checks, or the Reviver gave up
after REVIVE_GIVE_UP attempts) or that the user stopped leaves the set. The missing places are filled from the
rest of the WorkSpace pool of the same type: an economical background TCP check of the few best stored
candidates (PROBE_FACTOR per missing place), then the best ones are started as *pending* and become members once
they run healthy (PENDING_TIMEOUT_S, else they are dropped and the next one is tried).

Stop-list / back-off pause (node_backoff.py): a stop-listed node is neither picked nor stopped (pinned in the
snapshot); a paused one is not a candidate until its pause is over (a member that pauses leaves the set).

This module has no Tk code. The planner (``compute_plan``) is pure; the GUI snapshots the proxies
(``snapshot``), runs ``RotationEngine.plan`` in a background thread and applies the plan on the GUI thread.
Spec: SYSTEM_PROFILE_SPEC.md, section "Auto-Rotation".
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence

import node_backoff
import settings_manager

ENABLED_KEY = "auto_rotation_enabled"
VLESS_COUNT_KEY = "auto_rotation_vless_count"
AWG_COUNT_KEY = "auto_rotation_awg_count"
DEFAULT_VLESS_COUNT = 15
DEFAULT_AWG_COUNT = 5
MAX_COUNT = 200

VLESS = "vless"
AWG = "awg"
KINDS = (VLESS, AWG)
COUNT_KEYS = {VLESS: VLESS_COUNT_KEY, AWG: AWG_COUNT_KEY}
DEFAULT_COUNTS = {VLESS: DEFAULT_VLESS_COUNT, AWG: DEFAULT_AWG_COUNT}

#: Watcher pill key of the rotation set
PILL_KEY = "auto_rotation"

FAIL_THRESHOLD = 3          # consecutive failed health checks -> a member leaves the set
REVIVE_GIVE_UP = 3          # Reviver attempts without success -> a member leaves the set
PENDING_TIMEOUT_S = 120.0   # a started candidate must run healthy within this time
MIN_HOLD_S = 30 * 60.0      # a member keeps its place at least this long against "slightly better" ones
SWAP_COOLDOWN_S = 10 * 60.0 # at most one voluntary swap per this period (per WorkSpace)
SWAP_MARGIN_ABS = 10.0      # hysteresis: a candidate must beat the worst member by max(abs, rel * |score|)
SWAP_MARGIN_REL = 0.2       # (server_health.score is 0..100, an unknown server ~26)
SWAP_MIN_SAMPLES = 5        # a swap-in candidate needs this much history
PROBE_FACTOR = 3            # TCP checks per missing place (economical replenishment)
MAX_PROBES = 24
TICK_MS = 30_000            # the GUI's rotation tick
FIRST_TICK_MS = 20_000

STATE_VERSION = 1


# ── settings ──
def is_enabled() -> bool:
    return bool(settings_manager.get_setting(ENABLED_KEY, False))


def set_enabled(enabled: bool) -> None:
    settings_manager.set_setting(ENABLED_KEY, bool(enabled))


def clamp_count(value: Any, default: int) -> int:
    try:
        n = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_COUNT, n))


def get_count(kind: str) -> int:
    default = DEFAULT_COUNTS[kind]
    return clamp_count(settings_manager.get_setting(COUNT_KEYS[kind], default), default)


def set_count(kind: str, value: Any) -> int:
    n = clamp_count(value, get_count(kind))
    settings_manager.set_setting(COUNT_KEYS[kind], n)
    return n


def limits() -> dict[str, int]:
    return {k: get_count(k) for k in KINDS}


#: Extra startup reserve (16.11.2026, SYSTEM_PROFILE_SPEC.md 27.7): at program start the Watcher starts this many
#: proxies of the scope in addition to the model (N VLESS + M AmneziaWG) - the next best candidates by the same
#: ranking (rank_key), not members: never revived and never stopped by the rotation; a member that fails is replaced
#: by an up and healthy one first, so they are a warm standby. 0 - none (the default).
EXTRA_KEY = "startup_extra_reserve"
DEFAULT_EXTRA = 0
MAX_EXTRA = 50


def get_extra(get: Optional[Callable[..., Any]] = None) -> int:
    get = get or settings_manager.get_setting
    try:
        raw = get(EXTRA_KEY, DEFAULT_EXTRA)
        n = DEFAULT_EXTRA if isinstance(raw, bool) else int(str(raw).strip())
    except (TypeError, ValueError):
        return DEFAULT_EXTRA
    return max(0, min(MAX_EXTRA, n))


# ── classification ──
def kind_of_cfg(cfg: Any) -> str:
    """"vless" / "awg" (AmneziaWG: amneziawg:// or awg://, or a raw .conf with the AWG fields); "" for the rest
    (socks5, plain WireGuard, OpenVPN, chains): those never rotate."""
    import proxy_groups
    proto = proxy_groups.proto_of_cfg(cfg)
    if proto == "vless":
        return VLESS
    if proto == "amneziawg":
        return AWG
    return ""


def kind_of(inst: Any) -> str:
    return kind_of_cfg(getattr(inst, "cfg", None))


def member_id(inst_or_cfg: Any) -> str:
    """The stable id of a proxy in the rotation state: its permanent service name (sid, "Proxy-n"),
    else its listen address."""
    cfg = inst_or_cfg if isinstance(inst_or_cfg, dict) else getattr(inst_or_cfg, "cfg", {}) or {}
    sid = str(cfg.get("sid") or "").strip()
    return sid or f"listen:{str(cfg.get('listen') or '').strip()}"


def chain_nodes(instances: Iterable[Any]) -> set:
    """sids of the nodes the chains kept up need (chains_model.needed_nodes: hops, pools, sets, bridges of
    service chains, exits riding a chain); an empty set when the chains cannot be read. Lean startup (setting
    "lean_startup", on by default, 16.11.2026): of the pools / sets only the refs / prefs of the hops and units plus
    "chains_bridge_reserve" spare candidates per chain - the rest of a pool is started by the chains mod on demand."""
    try:
        import chains_model
        return chains_model.needed_nodes(instances)
    except Exception:
        return set()


def is_chain_node(inst: Any, chain_sids: Optional[set] = None) -> bool:
    """A node a chain kept up needs (12.11.2026: the chain bridges stayed down under the rotation and the chains
    sat in killswitch). `chain_sids`: chain_nodes() of all proxies, taken once by a caller checking many."""
    if chain_sids is None:
        chain_sids = chain_nodes([inst])
    sid = str((getattr(inst, "cfg", None) or {}).get("sid") or "")
    return bool(sid) and sid in chain_sids


def _reserved(inst: Any) -> bool:
    """A node a chain reserved (ProxyInstance.is_reserved; gui.node_reserved)."""
    fn = getattr(inst, "is_reserved", None)
    try:
        return callable(fn) and fn() is True
    except Exception:
        return False


def is_pinned(inst: Any, chain_sids: Optional[set] = None) -> bool:
    """Kept up whatever the rotation: the Watcher's always-watched flags (SystemProxy = the SystemProfile flag,
    WorkProxy, Bridge, TelegramProxy), the nodes the chains need (is_chain_node) and the nodes a chain reserved.
    They never count toward the set and are never stopped by it."""
    import proxy_watcher
    try:
        return bool(proxy_watcher.always_watched(inst)) or _reserved(inst) or is_chain_node(inst, chain_sids)
    except Exception:
        return False


# ── health (server_health, injected for tests) ──
_EMPTY_STATS = {"samples": 0, "success_rate": 0.0, "avg_ping_ms": None, "last_ok_ts": None,
                "last_check_ts": None, "consecutive_fails": 0}


class Health:
    """Adapter over server_health (another module owns it): key / stats / score / probe. Every function can be
    injected; without server_health everything degrades to "no history" (score 0, no probing)."""

    def __init__(self, key_fn: Optional[Callable[[Any], str]] = None,
                 stats_fn: Optional[Callable[[str], dict]] = None,
                 score_fn: Optional[Callable[[str], float]] = None,
                 probe_fn: Optional[Callable[[list], None]] = None):
        self._key_fn, self._stats_fn, self._score_fn, self._probe_fn = key_fn, stats_fn, score_fn, probe_fn

    @staticmethod
    def _module():
        try:
            import server_health
            return server_health
        except Exception:
            return None

    def key(self, inst: Any) -> str:
        if self._key_fn is not None:
            return str(self._key_fn(inst))
        sh = self._module()
        if sh is not None:
            try:
                key = str(sh.server_key(inst) or "")
                if key:
                    return key
            except Exception:
                pass
        return member_id(inst)

    def stats(self, key: str) -> dict:
        try:
            if self._stats_fn is not None:
                got = self._stats_fn(key)
            else:
                sh = self._module()
                got = sh.get_store().stats(key) if sh is not None else None
        except Exception:
            got = None
        out = dict(_EMPTY_STATS)
        if isinstance(got, dict):
            out.update(got)
        return out

    def score(self, key: str) -> float:
        try:
            if self._score_fn is not None:
                return float(self._score_fn(key))
            sh = self._module()
            return float(sh.get_store().score(key)) if sh is not None else 0.0
        except Exception:
            return 0.0

    def probe(self, instances: list, timeout_s: float = 30.0, *,
              extra_running_keys: Optional[Iterable[str]] = None) -> None:
        """Rate-limited server probes of the candidates (server_health.check_pool): a running proxy - a request
        through its local SOCKS (source "socks"), an idle TLS / Reality server - TCP connect + TLS handshake
        ("tls"), an idle SOCKS5 server - its greeting ("greet"), an idle WireGuard / AmneziaWG server -
        Noise_IKpsk2 UDP handshake ("awg_hs"); a plain connect ("tcp") counts for availability only
        (spec §27.3 / §27.5 / §28). Results land in the health store. Blocks (worker thread) until every
        queued instance answered or timeout_s passed."""
        if not instances:
            return
        if self._probe_fn is not None:
            self._probe_fn(instances)
            return
        sh = self._module()
        if sh is None or not hasattr(sh, "check_pool"):
            return
        cond = threading.Condition()
        got = {"n": 0}

        def on_result(*_args, **_kw):
            with cond:
                got["n"] += 1
                cond.notify_all()

        try:
            queued = sh.check_pool(list(instances), on_result=on_result,
                                   extra_running_keys=extra_running_keys)   # non-blocking, rate-limited
        except TypeError:
            queued = sh.check_pool(list(instances), on_result=on_result)
        except Exception:
            return
        want = len(queued or ())
        with cond:
            cond.wait_for(lambda: got["n"] >= want, timeout=timeout_s)
        try:
            sh.get_store().flush()
        except Exception:
            pass


# ── snapshot (GUI thread) ──
@dataclass(frozen=True)
class Cand:
    """One proxy of the WorkSpace pool as the planner sees it (taken on the GUI thread)."""
    sid: str
    kind: str
    key: str = ""
    running: bool = False
    healthy: bool = False
    transitioning: bool = False
    manual_stop: bool = False
    revive_attempts: int = 0


@dataclass
class Snapshot:
    scope: str
    cands: list                                   # list[Cand]: rotatable proxies of the scope
    running: set = field(default_factory=set)     # sids of every running proxy (any scope)
    pinned: set = field(default_factory=set)      # sids of always-watched proxies (never stopped by rotation)
    insts: dict = field(default_factory=dict)     # sid -> instance (for probing / starting)
    busy_awg_keys: set = field(default_factory=set)  # server_keys of ALL running/transitioning/reserved AWG nodes


def snapshot(instances: Iterable[Any], scope: str, scope_ws: Any, health: Health,
             attempts: Callable[[Any], int] = lambda i: 0,
             exclude: Callable[[Any], bool] = lambda i: False) -> Snapshot:
    """Take what the planner needs from the live instances (GUI thread). `exclude`: proxies that may not be
    started automatically (e.g. a chain's reserved exit)."""
    import workspaces
    snap = Snapshot(scope=scope or "", cands=[])
    instances = list(instances)
    chain_sids = chain_nodes(instances)
    sh_mod = Health._module()
    for inst in instances:
        sid = member_id(inst)
        running = bool(getattr(inst, "running", False))
        transitioning = bool(getattr(inst, "is_transitioning", False))
        reserved = _reserved(inst)
        if running:
            snap.running.add(sid)
        cfg = getattr(inst, "cfg", {}) or {}
        kind = kind_of_cfg(cfg)
        if kind == AWG and (running or transitioning or reserved):
            hk = health.key(inst)
            if hk:
                snap.busy_awg_keys.add(hk)
            if sh_mod is not None:
                try:
                    sk = str(sh_mod.server_key(inst) or "")
                    if sk:
                        snap.busy_awg_keys.add(sk)
                except Exception:
                    pass
        if node_backoff.is_stoplisted(inst):
            snap.pinned.add(sid)            # stop-list: never picked, never stopped by the rotation
            continue
        if is_pinned(inst, chain_sids):
            snap.pinned.add(sid)
            continue
        if not kind or (scope_ws is not None and not workspaces.contains(scope_ws, cfg)):
            continue
        try:
            if exclude(inst) or node_backoff.is_paused(inst):     # back-off pause: not picked meanwhile
                continue
        except Exception:
            continue
        snap.insts[sid] = inst
        snap.cands.append(Cand(
            sid=sid, kind=kind, key=health.key(inst), running=running,
            healthy=running and bool(getattr(inst, "healthy", True)),
            transitioning=transitioning,
            manual_stop=bool(getattr(inst, "_manual_stop", False)),
            revive_attempts=int(attempts(inst) or 0)))
    return snap


# ── persistent state ──
def state_path() -> Path:
    """runtime/auto_rotation.json next to settings.json (tests: their temp settings folder)."""
    return Path(settings_manager.SETTINGS_FILE).parent / "runtime" / "auto_rotation.json"


def _empty_scope() -> dict:
    return {"members": {k: [] for k in KINDS}, "pending": {}, "joined": {}, "last_swap": 0.0}


class RotationState:
    """Members per WorkSpace scope ("" = all proxies) and the proxies the rotation started itself."""

    def __init__(self, data: Optional[dict] = None):
        data = data if isinstance(data, dict) else {}
        self.scopes: dict[str, dict] = {}
        for scope, raw in (data.get("scopes") or {}).items():
            if not isinstance(raw, dict):
                continue
            sc = _empty_scope()
            members = raw.get("members") or {}
            for k in KINDS:
                sc["members"][k] = [str(s) for s in (members.get(k) or []) if s]
            sc["pending"] = {str(s): float(v) for s, v in (raw.get("pending") or {}).items()
                             if isinstance(v, (int, float))}
            sc["joined"] = {str(s): float(v) for s, v in (raw.get("joined") or {}).items()
                            if isinstance(v, (int, float))}
            sc["last_swap"] = float(raw.get("last_swap") or 0.0)
            self.scopes[str(scope)] = sc
        self.started: set[str] = {str(s) for s in (data.get("started") or []) if s}

    def scope(self, scope: str) -> dict:
        return self.scopes.setdefault(str(scope or ""), _empty_scope())

    def members(self, scope: str, kind: Optional[str] = None) -> list[str]:
        sc = self.scopes.get(str(scope or ""))
        if sc is None:
            return []
        if kind is not None:
            return list(sc["members"].get(kind, []))
        return [s for k in KINDS for s in sc["members"].get(k, [])]

    def pending(self, scope: str) -> dict:
        sc = self.scopes.get(str(scope or ""))
        return dict(sc["pending"]) if sc else {}

    def active(self, scope: str) -> set:
        """Members and pending candidates: what the Watcher keeps up."""
        return set(self.members(scope)) | set(self.pending(scope))

    def to_dict(self) -> dict:
        return {"version": STATE_VERSION, "started": sorted(self.started),
                "scopes": {s: {"members": {k: list(v["members"][k]) for k in KINDS},
                               "pending": dict(v["pending"]), "joined": dict(v["joined"]),
                               "last_swap": v["last_swap"]} for s, v in self.scopes.items()}}

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "RotationState":
        path = Path(path or state_path())
        try:
            with open(path, "r", encoding="utf-8") as f:
                return cls(json.load(f))
        except (OSError, ValueError):
            return cls()

    def save(self, path: Optional[Path] = None) -> None:
        path = Path(path or state_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


_STATE: Optional[RotationState] = None
_STATE_PATH: Optional[Path] = None
_LOCK = threading.RLock()


def state() -> RotationState:
    """The process-wide rotation state (loaded once per state file)."""
    global _STATE, _STATE_PATH
    with _LOCK:
        path = state_path()
        if _STATE is None or _STATE_PATH != path:
            _STATE, _STATE_PATH = RotationState.load(path), path
        return _STATE


def save_state() -> None:
    with _LOCK:
        if _STATE is not None:
            try:
                _STATE.save(_STATE_PATH)
            except OSError:
                pass


def reset_cache() -> None:
    """Forget the loaded state (tests; the next call reads the file again)."""
    global _STATE, _STATE_PATH
    with _LOCK:
        _STATE, _STATE_PATH = None, None


def is_member(inst: Any, scope: Optional[str] = None, include_pending: bool = False) -> bool:
    """Is the proxy in the rotation set of the scope (default: the current WorkSpace)?"""
    if scope is None:
        import proxy_watcher
        scope = proxy_watcher.get_scope()
    st = state()
    sid = member_id(inst)
    with _LOCK:
        if sid in st.members(scope):
            return True
        return include_pending and sid in st.pending(scope)


# ── the planner (pure) ──
@dataclass
class Plan:
    promote: list = field(default_factory=list)   # sids: become members now (pending verified / already up)
    start: list = field(default_factory=list)     # sids: start and verify (become pending)
    drop: list = field(default_factory=list)      # sids: leave the set (members or pending)
    stop: list = field(default_factory=list)      # sids: rotation-started, out of the set, running -> stop
    reasons: dict = field(default_factory=dict)   # sid -> why (log)
    kinds: dict = field(default_factory=dict)     # sid -> kind of every promoted / started sid

    @property
    def empty(self) -> bool:
        return not (self.promote or self.start or self.drop or self.stop)


def _failed(c: Cand, st: dict) -> bool:
    fails = int(st.get("consecutive_fails") or 0)
    if c.running:
        return not c.healthy and fails >= FAIL_THRESHOLD
    if c.transitioning:
        return False
    return fails >= FAIL_THRESHOLD or c.revive_attempts >= REVIVE_GIVE_UP


def rank_key(c: Cand, st: dict, score: float) -> tuple:
    """Best first: up and healthy (free to adopt), then by the health score (server_health pulls a server with
    little history towards a neutral-low prior, so the most-often-working ones come first)."""
    return (0 if (c.running and c.healthy) else 1, -score)


def eligible(c: Cand, st: dict) -> bool:
    """May this non-member join? Not stopped by the user, not starting/stopping, not failing now."""
    if c.manual_stop and not c.running:
        return False
    if c.transitioning:
        return False
    if c.running:
        return c.healthy
    return int(st.get("consecutive_fails") or 0) < FAIL_THRESHOLD


def swap_margin(member_score: float) -> float:
    return max(SWAP_MARGIN_ABS, SWAP_MARGIN_REL * abs(member_score))


def missing(snap_cands: Sequence[Cand], scope_state: dict, limit_by_kind: dict) -> dict:
    """Places to fill per kind before any checking (what the background probe is for)."""
    by_sid = {c.sid: c for c in snap_cands}
    out = {}
    for kind in KINDS:
        alive = [s for s in scope_state["members"].get(kind, []) if s in by_sid]
        alive += [s for s in scope_state["pending"] if s in by_sid and by_sid[s].kind == kind]
        out[kind] = max(0, int(limit_by_kind.get(kind, 0)) - len(set(alive)))
    return out


def probe_list(cands: Sequence[Cand], scope_state: dict, limit_by_kind: dict, health: Health,
               *, busy_awg_keys: Iterable[str] = ()) -> list:
    """Economical replenishment: the few non-running, non-member candidates worth a server probe - PROBE_FACTOR
    per missing place, best stored score first. Interleaves kinds so stopped AWG candidates (probed via
    server_health awg_hs handshake) are never starved by VLESS under MAX_PROBES, deduplicates AWG endpoints,
    and skips any AWG endpoint with a running / transitioning / reserved instance."""
    need = missing(cands, scope_state, limit_by_kind)
    by_sid = {c.sid: c for c in cands}
    taken = set(m for k in KINDS for m in scope_state["members"].get(k, [])) | set(scope_state["pending"])
    taken_awg_keys = {by_sid[s].key for s in taken if s in by_sid and by_sid[s].kind == AWG and by_sid[s].key}
    taken_awg_keys |= {c.key for c in cands if c.kind == AWG and (c.running or c.transitioning) and c.key}
    taken_awg_keys |= {str(k) for k in (busy_awg_keys or ()) if k}
    per_kind: list[list[str]] = []
    for kind in KINDS:
        n = need.get(kind, 0)
        if n <= 0:
            continue
        pool = [c for c in cands if c.kind == kind and c.sid not in taken and not c.running
                and not c.transitioning and not c.manual_stop]
        pool.sort(key=lambda c: rank_key(c, health.stats(c.key), health.score(c.key)))
        picked: list[str] = []
        seen_keys = set(taken_awg_keys) if kind == AWG else set()
        want = n * PROBE_FACTOR
        for c in pool:
            if kind == AWG and c.key:
                if c.key in seen_keys:
                    continue
                seen_keys.add(c.key)
            picked.append(c.sid)
            if len(picked) >= want:
                break
        if picked:
            per_kind.append(picked)
    out: list[str] = []
    idx = 0
    while len(out) < MAX_PROBES and any(idx < len(lst) for lst in per_kind):
        for lst in per_kind:
            if idx < len(lst):
                out.append(lst[idx])
                if len(out) >= MAX_PROBES:
                    break
        idx += 1
    return out


def compute_plan(snap: Snapshot, scope_state: dict, started: Iterable[str], limit_by_kind: dict,
                 health: Health, now: Optional[float] = None) -> Plan:
    """What to change in the rotation set of `snap.scope` (pure: reads the health store, changes nothing)."""
    now = time.time() if now is None else now
    plan = Plan()
    by_sid = {c.sid: c for c in snap.cands}
    stats = {c.sid: health.stats(c.key) for c in snap.cands}
    scores = {c.sid: health.score(c.key) for c in snap.cands}
    pending = dict(scope_state.get("pending") or {})
    joined = scope_state.get("joined") or {}

    def drop(sid, why):
        if sid not in plan.drop:
            plan.drop.append(sid)
            plan.reasons[sid] = why

    kept: dict[str, list] = {k: [] for k in KINDS}
    # 1. pending candidates: up and healthy -> members; timed out / failed -> out
    for sid, since in pending.items():
        c = by_sid.get(sid)
        if c is None:
            drop(sid, "gone")
        elif c.running and c.healthy:
            plan.promote.append(sid)
            plan.kinds[sid] = c.kind
            plan.reasons[sid] = "verified"
            kept[c.kind].append(sid)
        elif (now - float(since) > PENDING_TIMEOUT_S and not c.transitioning) or (c.manual_stop and not c.running):
            drop(sid, "pending_failed")
        else:
            kept[c.kind].append(sid)
    # 2. members: gone from the pool / stopped by the user / failing -> out
    for kind in KINDS:
        for sid in scope_state["members"].get(kind, []):
            c = by_sid.get(sid)
            if c is None or c.kind != kind:
                drop(sid, "gone")
            elif c.manual_stop and not c.running and not c.transitioning:
                drop(sid, "user_stopped")
            elif _failed(c, stats[sid]):
                drop(sid, "failed")
            elif sid not in kept[kind]:
                kept[kind].append(sid)
    # 2b. deduplicate kept AWG members/pending by server_key (endpoint host:port): two configs on the
    # same server must not occupy multiple rotation slots simultaneously
    if len(kept[AWG]) > 1:
        by_awg_key: dict[str, list[str]] = {}
        for sid in kept[AWG]:
            c = by_sid.get(sid)
            k = c.key if c is not None else ""
            if k:
                by_awg_key.setdefault(k, []).append(sid)
        for _k, group in by_awg_key.items():
            if len(group) <= 1:
                continue
            # keep the best one (running+healthy first, then higher score, non-pending preferred on tie)
            group_sorted = sorted(
                group,
                key=lambda s: (
                    0 if (by_sid[s].running and by_sid[s].healthy) else 1,
                    0 if (s not in pending or s in plan.promote) else 1,
                    -scores.get(s, 0.0),
                ),
            )
            for dup_sid in group_sorted[1:]:
                if dup_sid in kept[AWG]:
                    kept[AWG].remove(dup_sid)
                if dup_sid in plan.promote:
                    plan.promote.remove(dup_sid)
                drop(dup_sid, "duplicate_endpoint")
    # 3. limit lowered: the worst ones go (pending first)
    for kind in KINDS:
        limit = max(0, int(limit_by_kind.get(kind, 0)))
        if len(kept[kind]) > limit:
            order = sorted(kept[kind], key=lambda s: (s not in pending or s in plan.promote,
                                                      scores.get(s, 0.0)))
            for sid in order[:len(kept[kind]) - limit]:
                kept[kind].remove(sid)
                if sid in plan.promote:
                    plan.promote.remove(sid)
                drop(sid, "over_limit")
    # 4. fill the missing places with the best eligible candidates
    taken = {s for k in KINDS for s in kept[k]} | set(plan.drop)
    filled = False
    for kind in KINDS:
        need = max(0, int(limit_by_kind.get(kind, 0))) - len(kept[kind])
        if need <= 0:
            continue
        pool = [c for c in snap.cands if c.kind == kind and c.sid not in taken and eligible(c, stats[c.sid])]
        pool.sort(key=lambda c: rank_key(c, stats[c.sid], scores[c.sid]))
        used_keys = {by_sid[s].key for s in kept[kind] if s in by_sid and by_sid[s].key} if kind == AWG else set()
        added = 0
        for c in pool:
            if kind == AWG and c.key:
                if c.key in used_keys:
                    continue
                used_keys.add(c.key)
            filled = True
            plan.kinds[c.sid] = kind
            kept[kind].append(c.sid)
            if c.running and c.healthy:
                plan.promote.append(c.sid)
                plan.reasons[c.sid] = "adopted"
            else:
                plan.start.append(c.sid)
                plan.reasons[c.sid] = "fill"
            added += 1
            if added >= need:
                break
    # 5. hysteresis: one voluntary swap when a candidate clearly beats the worst settled member
    if not filled and not plan.drop and now - float(scope_state.get("last_swap") or 0.0) >= SWAP_COOLDOWN_S:
        best_swap = None
        taken = {s for k in KINDS for s in kept[k]}
        for kind in KINDS:
            settled = [s for s in kept[kind] if s not in pending and s not in plan.promote
                       and now - float(joined.get(s, now)) >= MIN_HOLD_S]
            if not settled:
                continue
            worst = min(settled, key=lambda s: scores.get(s, 0.0))
            other_awg_keys = (
                {by_sid[s].key for s in kept[AWG] if s != worst and s in by_sid and by_sid[s].key}
                if kind == AWG else set()
            )
            pool = [c for c in snap.cands if c.kind == kind and c.sid not in taken
                    and not (kind == AWG and c.key and c.key in other_awg_keys)
                    and eligible(c, stats[c.sid]) and int(stats[c.sid].get("samples") or 0) >= SWAP_MIN_SAMPLES]
            if not pool:
                continue
            cand = max(pool, key=lambda c: scores[c.sid])
            gain = scores[cand.sid] - scores.get(worst, 0.0)
            if gain > swap_margin(scores.get(worst, 0.0)) and (best_swap is None or gain > best_swap[0]):
                best_swap = (gain, kind, worst, cand)
        if best_swap is not None:
            _gain, kind, worst, cand = best_swap
            drop(worst, "swapped")
            plan.kinds[cand.sid] = kind
            if cand.running and cand.healthy:
                plan.promote.append(cand.sid)
                plan.reasons[cand.sid] = "swap_in"
            else:
                plan.start.append(cand.sid)
                plan.reasons[cand.sid] = "swap_in"
    # 6. rotation-started proxies that are running but out of the set (any scope) -> stop
    active = {s for k in KINDS for s in kept[k]} | set(plan.start)
    for sid in sorted(set(started)):
        if sid in snap.running and sid not in active and sid not in snap.pinned:
            plan.stop.append(sid)
            plan.reasons.setdefault(sid, "left_set")
    return plan


def apply_plan(st: RotationState, scope: str, plan: Plan, now: Optional[float] = None) -> None:
    """Write the plan into the state (GUI thread, after starting / stopping)."""
    now = time.time() if now is None else now
    with _LOCK:
        sc = st.scope(scope)
        for sid in plan.drop:
            for k in KINDS:
                if sid in sc["members"][k]:
                    sc["members"][k].remove(sid)
            sc["pending"].pop(sid, None)
            sc["joined"].pop(sid, None)
            if plan.reasons.get(sid) == "swapped":
                sc["last_swap"] = now
        for sid in plan.promote:
            kind = plan.kinds.get(sid)
            sc["pending"].pop(sid, None)
            if kind in KINDS and sid not in sc["members"][kind]:
                sc["members"][kind].append(sid)
                sc["joined"][sid] = now
        for sid in plan.start:
            sc["pending"][sid] = now
            st.started.add(sid)
        for sid in plan.stop:
            st.started.discard(sid)


class RotationEngine:
    """Glue for the GUI: plan(snapshot) in a worker thread (probing included), apply on the GUI thread."""

    def __init__(self, health: Optional[Health] = None):
        self.health = health or Health()
        self.busy = False

    def plan(self, snap: Snapshot, now: Optional[float] = None) -> Plan:
        st = state()
        with _LOCK:
            sc = json.loads(json.dumps(st.scope(snap.scope)))   # a copy: the GUI thread may apply meanwhile
            started = set(st.started)
        lim = limits()
        busy = set(getattr(snap, "busy_awg_keys", ()) or ())
        to_probe = probe_list(snap.cands, sc, lim, self.health, busy_awg_keys=busy)
        if to_probe:
            self.health.probe(
                [snap.insts[s] for s in to_probe if s in snap.insts],
                extra_running_keys=busy,
            )
        return compute_plan(snap, sc, started, lim, self.health, now)

    @staticmethod
    def apply(scope: str, plan: Plan, now: Optional[float] = None) -> None:
        apply_plan(state(), scope, plan, now)
        save_state()


def prime(instances: Iterable[Any], scope: str, scope_ws: Any, health: Optional[Health] = None,
          attempts: Callable[[Any], int] = lambda i: 0, exclude: Callable[[Any], bool] = lambda i: False,
          now: Optional[float] = None) -> Plan:
    """Fill the rotation set of the scope right now, on the calling thread, without probing: at program start
    (so the Watcher starts the persisted set, or a freshly ranked one when nothing is persisted yet - never the
    whole WorkSpace) and when the rotation is switched on (running healthy proxies are adopted first). The plan
    is applied (new places become pending, so proxy_watcher.startup_set includes them); nothing is stopped here
    - the regular tick does that. Returns the applied plan (its `start` = the sids the caller must start)."""
    health = health or Health()
    snap = snapshot(instances, scope, scope_ws, health, attempts=attempts, exclude=exclude)
    st = state()
    with _LOCK:
        sc = json.loads(json.dumps(st.scope(snap.scope)))
        started = set(st.started)
    plan = compute_plan(snap, sc, started, limits(), health, now)
    plan.stop = []
    if not plan.empty:
        apply_plan(st, snap.scope, plan, now)
        save_state()
    return plan


def extra_reserve(snap: Snapshot, scope_state: dict, n: int, health: Health) -> list:
    """The extra startup reserve (pure): `n` sids of the scope beyond the rotation set - not members / pending, not
    running, eligible - best first by rank_key over both kinds (the order the rotation fills its places in)."""
    if n <= 0:
        return []
    by_sid = {c.sid: c for c in snap.cands}
    taken = {s for k in KINDS for s in (scope_state.get("members") or {}).get(k, [])}
    taken |= set(scope_state.get("pending") or {})
    used_awg_keys = {by_sid[s].key for s in taken if s in by_sid and by_sid[s].kind == AWG and by_sid[s].key}
    stats = {c.sid: health.stats(c.key) for c in snap.cands}
    pool = [c for c in snap.cands if c.sid not in taken and not c.running and eligible(c, stats[c.sid])]
    pool.sort(key=lambda c: rank_key(c, stats[c.sid], health.score(c.key)))
    out: list[str] = []
    for c in pool:
        if c.kind == AWG and c.key:
            if c.key in used_awg_keys:
                continue
            used_awg_keys.add(c.key)
        out.append(c.sid)
        if len(out) >= n:
            break
    return out


def startup_extras(instances: Iterable[Any], scope: str, scope_ws: Any, health: Optional[Health] = None,
                   exclude: Callable[[Any], bool] = lambda i: False, n: Optional[int] = None) -> list:
    """Program start (after prime): the extra startup reserve of the scope (get_extra() when `n` is None)."""
    n = get_extra() if n is None else n
    if n <= 0:
        return []
    health = health or Health()
    snap = snapshot(instances, scope, scope_ws, health, exclude=exclude)
    with _LOCK:
        sc = json.loads(json.dumps(state().scope(snap.scope)))
    return extra_reserve(snap, sc, n, health)


def outside_pool(instances: Iterable[Any], scope: Optional[str] = None, scope_ws: Any = None) -> list:
    """Running proxies of the scope that the rotation does not keep up: not a member / pending candidate and not
    pinned (always-watched, chain nodes, reserved - those are never stopped). What the "stop proxies outside the pool?" question offers to
    stop when the rotation is switched on. `scope_ws` None = all proxies."""
    if scope is None:
        import proxy_watcher
        scope = proxy_watcher.get_scope()
    import workspaces
    st = state()
    with _LOCK:
        active = st.active(scope)
    out = []
    instances = list(instances)
    chain_sids = chain_nodes(instances)
    for inst in instances:
        if (not getattr(inst, "running", False) or getattr(inst, "is_transitioning", False)
                or is_pinned(inst, chain_sids)):
            continue
        if scope_ws is not None and not workspaces.contains(scope_ws, getattr(inst, "cfg", {}) or {}):
            continue
        if member_id(inst) in active:
            continue
        out.append(inst)
    return out


def forget_started(sids: Iterable[str]) -> None:
    """The rotation no longer owns these proxies (e.g. the user started / stopped them by hand)."""
    with _LOCK:
        st = state()
        for s in sids:
            st.started.discard(s)
    save_state()


def counts(instances: Sequence[Any], scope: Optional[str] = None) -> tuple[int, int]:
    """(running, total) of the confirmed rotation set of the scope, for the Watcher pill."""
    if scope is None:
        import proxy_watcher
        scope = proxy_watcher.get_scope()
    members = set(state().members(scope))
    if not members:
        return 0, 0
    by_sid = {member_id(i): i for i in instances}
    present = [by_sid[s] for s in members if s in by_sid]
    return sum(1 for i in present if getattr(i, "running", False)), len(present)
