"""Shared VLESS coordination for Main (System TUN) and Reserve (Р1 / Р2) chains.

Provides:
1. Gradual / staggered switching gate across Main + Reserve chains:
   - At most one Main/Reserve convergence switch in flight at a time (`in_flight`).
   - Minimum stagger pause (`SHARED_VLESS_STAGGER_S`) between consecutive switches.
   - Requires the switching chain to already have working end-to-end connectivity
     AND the target VLESS proxy to have confirmed end-to-end connectivity for at
     least `SHARED_VLESS_CONVERGE_HOLD_S`.
2. Armed convergence triggers:
   - Armed when a donor on Main/Reserve confirms end-to-end `ok=True`.
   - Armed when a Main/Reserve front switches to an eligible subchain riding VLESS.
3. Reserve stability signal to donors and subchains:
   - Tracks continuous end-to-end `ok=True` on an enabled Reserve chain (Р1 / Р2).
   - After `RESERVE_STABLE_SIGNAL_S` continuous seconds, emits a signal once (and
     again only if its active VLESS proxy changes or after a drop + re-stabilization)
     so donors and dead subchains wake up and converge onto a real working VLESS proxy.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import chains_model

DEFAULT_CONVERGE_HOLD_S = 10.0
DEFAULT_STAGGER_S = 15.0
DEFAULT_SWITCH_TIMEOUT_S = 30.0
DEFAULT_RESERVE_STABLE_SIGNAL_S = 15.0
SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S = 180.0
DEFAULT_POST_PICK_COOLDOWN_S = SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S

_ROT_CACHE: dict[str, Any] = {"path": None, "mtime": None, "started": set(), "active": set()}
_ROT_LOCK = threading.Lock()


def _node_port(node: dict) -> int:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return 0


def _is_rotation_dropped(sid: str) -> bool:
    """True when Auto-Rotation started `sid` earlier and subsequently dropped it from the active rotation set."""
    if not sid:
        return False
    try:
        import auto_rotation
        if not auto_rotation.is_enabled():
            return False
        mem_state = getattr(auto_rotation, "_STATE", None)
        if mem_state is not None:
            started_mem = set(getattr(mem_state, "started", None) or ())
            if sid in started_mem:
                scopes_mem = getattr(mem_state, "scopes", None) or {}
                active_mem = {
                    str(m)
                    for sc in scopes_mem.values() if isinstance(sc, dict)
                    for m in (
                        [x for lst in (sc.get("members") or {}).values() if isinstance(lst, list) for x in lst]
                        + list((sc.get("pending") or {}).keys())
                    )
                    if m
                }
                if sid not in active_mem:
                    return True
        path = Path(auto_rotation.state_path())
    except Exception:  # noqa: BLE001
        return False
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return False
    with _ROT_LOCK:
        if _ROT_CACHE["path"] != str(path) or _ROT_CACHE["mtime"] != mtime:
            started: set[str] = set()
            active: set[str] = set()
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    started = {str(s) for s in (raw.get("started") or ()) if s}
                    for sc in (raw.get("scopes") or {}).values():
                        if not isinstance(sc, dict):
                            continue
                        for lst in (sc.get("members") or {}).values():
                            if isinstance(lst, list):
                                active.update(str(x) for x in lst if x)
                        for p_sid in (sc.get("pending") or {}):
                            if p_sid:
                                active.add(str(p_sid))
            except (OSError, ValueError):
                started, active = set(), set()
            _ROT_CACHE.update(path=str(path), mtime=mtime, started=started, active=active)
        return sid in _ROT_CACHE["started"] and sid not in _ROT_CACHE["active"]


def _is_target_node_healthy_for_converge(nodes: Any, target_sid: str) -> bool:
    """Verify `target_sid` is present in current `nodes`, running, not transitioning,
    not unhealthy/failed, and not paused/held or dropped by rotation."""
    sid = str(target_sid or "").strip()
    if not sid or not nodes:
        return False
    node = next((n for n in (nodes or ()) if isinstance(n, dict) and str(n.get("sid") or "") == sid), None)
    if node is None:
        return False
    if not bool(node.get("running")) or bool(node.get("transitioning")):
        return False
    if ("port" in node or "listen" in node) and _node_port(node) <= 0:
        return False
    if node.get("healthy") is False or node.get("ok") is False:
        return False
    if bool(node.get("error")) or bool(node.get("failed")):
        return False
    if any(bool(node.get(k)) for k in (
        "paused", "watcher_paused", "hold", "watcher_hold",
        "dropped", "rotation_dropped", "rotation_drop",
    )):
        return False
    if node.get("in_rotation") is False:
        return False
    rot_status = str(node.get("rotation") or "").strip().lower()
    if rot_status in ("dropped", "drop", "gone", "stopping", "stopped", "paused"):
        return False
    try:
        if chains_model.watcher_hold(sid):
            return False
    except Exception:  # noqa: BLE001
        pass
    try:
        if chains_model.reserved_of(node) or chains_model.chain_bridge_of(node):
            return False
    except Exception:  # noqa: BLE001
        pass
    if _is_rotation_dropped(sid):
        return False
    return True


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _const(name: str, default: float) -> float:
    try:
        return float(getattr(chains_model, name, default))
    except Exception:  # noqa: BLE001
        return float(default)


class SharedVlessCoordinator:
    """Thread-safe runtime coordinator for Main + Reserve shared VLESS convergence and signals."""

    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 now_text: Callable[[], str] = _now_text) -> None:
        self.clock = clock
        self.now_text = now_text
        self._lock = threading.RLock()
        self._in_flight: Optional[dict[str, Any]] = None
        self._last_switch_at: Optional[float] = None
        self._last_switch_is_main: bool = False
        self._e2e_ready: dict[tuple[str, str], float] = {}
        # Armed convergence sources:
        #   key = (cid, kind, hop, unit) -> {kind, cid, sid, hop, unit, since, updated_at}
        self._armed: dict[tuple[str, str, int, str], dict[str, Any]] = {}
        # Reserve stability tracking:
        self._stable_since: dict[str, float] = {}
        self._stable_since_text: dict[str, str] = {}
        self._signals: dict[str, dict[str, Any]] = {}
        # Post-autopick / restart cooldown timestamps per chain:
        self._last_pick_at: dict[str, float] = {}
        self._seq = 0

    # ── inspection properties ──
    @property
    def in_flight(self) -> Optional[dict[str, Any]]:
        with self._lock:
            return dict(self._in_flight) if self._in_flight is not None else None

    @property
    def last_switch_at(self) -> Optional[float]:
        with self._lock:
            return self._last_switch_at

    @property
    def e2e_ready(self) -> dict[tuple[str, str], float]:
        with self._lock:
            return dict(self._e2e_ready)

    @property
    def signals(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {cid: dict(sig) for cid, sig in self._signals.items()}

    # ── e2e readiness tracking ──
    def observe_e2e(self, cid: str, sid: str, ok: bool, now: Optional[float] = None) -> Optional[float]:
        """Record end-to-end connectivity of `cid` on VLESS `sid`.
        Resets `_e2e_ready` and prunes stale `_armed` entries when `ok is not True` or active sid changes."""
        cid = str(cid or "")
        sid = str(sid or "")
        t = self.clock() if now is None else float(now)
        with self._lock:
            if not cid:
                return None
            if ok is True and sid:
                for k in [k for k in self._e2e_ready if k[0] == cid and k[1] != sid]:
                    del self._e2e_ready[k]
                # Prune armed triggers for `cid` whose sid is no longer active on `cid`
                for k in [k for k, ent in self._armed.items() if k[0] == cid and ent.get("sid") != sid]:
                    del self._armed[k]
                return self._e2e_ready.setdefault((cid, sid), t)
            if sid:
                self._e2e_ready.pop((cid, sid), None)
                for k in [k for k, ent in self._armed.items() if k[0] == cid and ent.get("sid") == sid]:
                    del self._armed[k]
            else:
                for k in [k for k in self._e2e_ready if k[0] == cid]:
                    del self._e2e_ready[k]
                for k in [k for k in self._armed if k[0] == cid]:
                    del self._armed[k]
            return None

    def e2e_since(self, cid: str, sid: str) -> Optional[float]:
        with self._lock:
            return self._e2e_ready.get((str(cid or ""), str(sid or "")))

    def target_e2e_since(self, sid: str, exclude_cid: str = "") -> Optional[float]:
        """Earliest confirmed end-to-end timestamp for `sid` across e2e_ready, armed triggers, and signals."""
        sid = str(sid or "")
        exclude_cid = str(exclude_cid or "")
        if not sid:
            return None
        times: list[float] = []
        with self._lock:
            for (c, s), t in self._e2e_ready.items():
                if s == sid and (not exclude_cid or c != exclude_cid):
                    times.append(t)
            for ent in self._armed.values():
                if ent.get("sid") == sid and (not exclude_cid or ent.get("cid") != exclude_cid):
                    times.append(float(ent["since"]))
            for c, sig in self._signals.items():
                if sig.get("sid") == sid and (not exclude_cid or c != exclude_cid):
                    times.append(float(sig["since"]))
        return min(times) if times else None

    # ── post-autopick / restart cooldown tracking ──
    def note_pick(self, cid: str, now: Optional[float] = None) -> None:
        """Record that `cid` just auto-picked or restarted so `shared_vless_converge` cools down."""
        cid_s = str(cid or "")
        if not cid_s:
            return
        t = self.clock() if now is None else float(now)
        with self._lock:
            self._last_pick_at[cid_s] = t

    def last_pick_at(self, cid: str) -> Optional[float]:
        with self._lock:
            return self._last_pick_at.get(str(cid or ""))

    def clear_pick_cooldown(self, cid: str = "") -> None:
        with self._lock:
            if cid:
                self._last_pick_at.pop(str(cid), None)
            else:
                self._last_pick_at.clear()

    # ── gradual / staggered switching gate ──
    def _can_start_locked(
        self,
        cid: str,
        target_sid: str,
        t: float,
        *,
        chain_e2e_ok: bool,
        target_e2e_since: Optional[float],
        e2e_hold_s: Optional[float] = None,
        stagger_s: Optional[float] = None,
        switch_timeout_s: Optional[float] = None,
        is_main: bool = False,
        destructive: bool = False,
        post_pick_cooldown_s: Optional[float] = None,
        nodes: Optional[list] = None,
    ) -> tuple[bool, str]:
        hold_s = _const("SHARED_VLESS_CONVERGE_HOLD_S", DEFAULT_CONVERGE_HOLD_S) if e2e_hold_s is None else float(e2e_hold_s)
        stag_s = _const("SHARED_VLESS_STAGGER_S", DEFAULT_STAGGER_S) if stagger_s is None else float(stagger_s)
        to_s = _const("SHARED_VLESS_SWITCH_TIMEOUT_S", DEFAULT_SWITCH_TIMEOUT_S) if switch_timeout_s is None else float(switch_timeout_s)
        cooldown_s = (
            _const("SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S", SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S)
            if post_pick_cooldown_s is None else float(post_pick_cooldown_s)
        )

        if not cid or not target_sid:
            return False, "invalid_target"
        if is_main and destructive and chain_e2e_ok:
            return False, "skip_destructive_on_main"
        if not chain_e2e_ok:
            return False, "chain_not_e2e_ready"
        if nodes is not None and not _is_target_node_healthy_for_converge(nodes, target_sid):
            return False, "target_unhealthy"
        last_pick = self._last_pick_at.get(cid)
        if chain_e2e_ok and last_pick is not None and cooldown_s > 0.0 and (t - last_pick) < cooldown_s:
            return False, "post_pick_cooldown"
        if target_e2e_since is None or (t - float(target_e2e_since)) < hold_s:
            return False, "e2e_hold"

        if self._in_flight is not None:
            other_cid = str(self._in_flight.get("cid") or "")
            started_at = float(self._in_flight.get("started_at") or 0.0)
            other_is_main = bool(self._in_flight.get("is_main"))
            if other_cid == cid:
                return False, f"in_flight:{cid}"
            if is_main and not other_is_main:
                # A Reserve in-flight switch must NEVER block a Main node from converging
                pass
            elif (t - started_at) >= to_s:
                self._in_flight = None
                self._last_switch_at = t
                self._last_switch_is_main = other_is_main
            else:
                return False, f"in_flight:{other_cid}"

        if self._last_switch_at is not None and (t - self._last_switch_at) < stag_s:
            if not (is_main and not self._last_switch_is_main):
                return False, "stagger_wait"
        return True, ""

    def can_start_switch(
        self,
        cid: str,
        target_sid: str,
        now: Optional[float] = None,
        *,
        chain_e2e_ok: bool,
        target_e2e_since: Optional[float],
        states: Optional[dict[str, Any]] = None,
        e2e_hold_s: Optional[float] = None,
        stagger_s: Optional[float] = None,
        switch_timeout_s: Optional[float] = None,
        is_main: bool = False,
        destructive: bool = False,
        post_pick_cooldown_s: Optional[float] = None,
        nodes: Optional[list] = None,
    ) -> tuple[bool, str]:
        """Gate for starting a gradual convergence switch of Main/Reserve chain `cid` onto `target_sid`.
        Never blindly auto-confirms an in-flight switch from stale `states[other_cid]['ok']`; an in-flight
        switch completes only via explicit `confirm_switch` (after a verified post-switch probe) or timeout."""
        del states
        t = self.clock() if now is None else float(now)
        with self._lock:
            return self._can_start_locked(
                str(cid or ""), str(target_sid or ""), t,
                chain_e2e_ok=chain_e2e_ok, target_e2e_since=target_e2e_since,
                e2e_hold_s=e2e_hold_s, stagger_s=stagger_s, switch_timeout_s=switch_timeout_s,
                is_main=is_main, destructive=destructive,
                post_pick_cooldown_s=post_pick_cooldown_s, nodes=nodes,
            )

    def try_begin_switch(
        self,
        cid: str,
        target_sid: str,
        now: Optional[float] = None,
        *,
        chain_e2e_ok: bool,
        target_e2e_since: Optional[float],
        reason: str = "",
        states: Optional[dict[str, Any]] = None,
        e2e_hold_s: Optional[float] = None,
        stagger_s: Optional[float] = None,
        switch_timeout_s: Optional[float] = None,
        is_main: bool = False,
        destructive: bool = False,
        post_pick_cooldown_s: Optional[float] = None,
        nodes: Optional[list] = None,
    ) -> tuple[bool, str]:
        """Atomically check the gradual switch gate and mark `cid` in-flight under a single lock."""
        del states
        cid_s, sid_s = str(cid or ""), str(target_sid or "")
        t = self.clock() if now is None else float(now)
        with self._lock:
            ok, why = self._can_start_locked(
                cid_s, sid_s, t,
                chain_e2e_ok=chain_e2e_ok, target_e2e_since=target_e2e_since,
                e2e_hold_s=e2e_hold_s, stagger_s=stagger_s, switch_timeout_s=switch_timeout_s,
                is_main=is_main, destructive=destructive,
                post_pick_cooldown_s=post_pick_cooldown_s, nodes=nodes,
            )
            if not ok:
                return False, why
            self._in_flight = {
                "cid": cid_s,
                "target_sid": sid_s,
                "started_at": t,
                "reason": str(reason or ""),
                "is_main": bool(is_main),
            }
            return True, ""

    def begin_switch(self, cid: str, target_sid: str, now: Optional[float] = None,
                     reason: str = "", is_main: bool = False) -> dict[str, Any]:
        """Mark `cid` as currently performing a gradual convergence switch to `target_sid`."""
        t = self.clock() if now is None else float(now)
        with self._lock:
            self._in_flight = {
                "cid": str(cid),
                "target_sid": str(target_sid),
                "started_at": t,
                "reason": str(reason or ""),
                "is_main": bool(is_main),
            }
            return dict(self._in_flight)

    def confirm_switch(self, cid: str, ok: bool, now: Optional[float] = None) -> bool:
        """Complete an in-flight switch for `cid`, advancing the stagger timer."""
        t = self.clock() if now is None else float(now)
        with self._lock:
            if self._in_flight is None or self._in_flight.get("cid") != str(cid):
                return False
            target_sid = str(self._in_flight.get("target_sid") or "")
            was_main = bool(self._in_flight.get("is_main"))
            self._in_flight = None
            self._last_switch_at = t
            self._last_switch_is_main = was_main
            if ok and target_sid:
                self._e2e_ready.setdefault((str(cid), target_sid), t)
            return True

    def cancel_switch(self, cid: str) -> bool:
        """Abort an in-flight switch for `cid` without advancing `last_switch_at`."""
        with self._lock:
            if self._in_flight is None or self._in_flight.get("cid") != str(cid):
                return False
            self._in_flight = None
            return True

    # ── armed convergence triggers ──
    def note_donor_ready(self, cid: str, sid: str, hop: int, unit: Optional[str],
                         now: Optional[float] = None) -> Optional[dict[str, Any]]:
        """Arm convergence when a donor on Main/Reserve has confirmed end-to-end `ok=True`."""
        cid, sid = str(cid or ""), str(sid or "")
        if not cid or not sid:
            return None
        t = self.clock() if now is None else float(now)
        key = (cid, "donor", int(hop), str(unit or ""))
        with self._lock:
            prev = self._armed.get(key)
            since = float(prev["since"]) if (prev is not None and prev.get("sid") == sid) else t
            entry = {
                "kind": "donor",
                "cid": cid,
                "sid": sid,
                "hop": int(hop),
                "unit": unit,
                "since": since,
                "updated_at": t,
            }
            self._armed[key] = entry
            self._e2e_ready.setdefault((cid, sid), since)
            return dict(entry)

    def clear_donor(self, cid: str, hop: Optional[int] = None, unit: Optional[str] = None) -> None:
        """Clear armed donor trigger(s) for `cid` when a donor is released/dropped/rotated."""
        cid = str(cid or "")
        with self._lock:
            for k in list(self._armed):
                if k[0] != cid or k[1] != "donor":
                    continue
                if hop is not None and k[2] != int(hop):
                    continue
                if unit is not None and k[3] != str(unit):
                    continue
                del self._armed[k]

    def note_subchain_switch(self, cid: str, unit: str, sid: str,
                             now: Optional[float] = None) -> Optional[dict[str, Any]]:
        """Arm convergence when Main/Reserve switches front to an eligible subchain riding VLESS `sid`."""
        cid, unit, sid = str(cid or ""), str(unit or ""), str(sid or "")
        if not cid or not sid:
            return None
        t = self.clock() if now is None else float(now)
        key = (cid, "subchain", 0, "")
        with self._lock:
            prev = self._armed.get(key)
            since = float(prev["since"]) if (prev is not None and prev.get("sid") == sid) else t
            entry = {
                "kind": "subchain",
                "cid": cid,
                "sid": sid,
                "hop": 0,
                "unit": unit,
                "since": since,
                "updated_at": t,
            }
            self._armed[key] = entry
            self._e2e_ready.setdefault((cid, sid), since)
            return dict(entry)

    def clear_source(self, cid: str) -> None:
        """Clear all armed sources, e2e readiness, signals and in-flight state for `cid`."""
        cid = str(cid or "")
        with self._lock:
            for k in [k for k in self._armed if k[0] == cid]:
                del self._armed[k]
            for k in [k for k in self._e2e_ready if k[0] == cid]:
                del self._e2e_ready[k]
            self._stable_since.pop(cid, None)
            self._stable_since_text.pop(cid, None)
            self._signals.pop(cid, None)
            self._last_pick_at.pop(cid, None)
            if self._in_flight is not None and self._in_flight.get("cid") == cid:
                self._in_flight = None

    def clear_all(self) -> set[str]:
        """Clear all coordinator state (e.g. when main_reserve_shared_vless is toggled off).
        Returns the set of chain ids whose state was cleared."""
        with self._lock:
            affected: set[str] = set()
            affected.update(k[0] for k in self._armed)
            affected.update(k[0] for k in self._e2e_ready)
            affected.update(self._stable_since)
            affected.update(self._signals)
            if self._in_flight is not None and self._in_flight.get("cid"):
                affected.add(str(self._in_flight["cid"]))
            self._armed.clear()
            self._e2e_ready.clear()
            self._stable_since.clear()
            self._stable_since_text.clear()
            self._signals.clear()
            self._last_pick_at.clear()
            self._in_flight = None
            self._last_switch_at = None
            self._last_switch_is_main = False
            return affected

    def armed_targets(self, exclude_cid: str = "", now: Optional[float] = None) -> list[dict[str, Any]]:
        """Return active armed VLESS targets with their `since` timestamps."""
        exclude_cid = str(exclude_cid or "")
        t = self.clock() if now is None else float(now)
        out: list[dict[str, Any]] = []
        with self._lock:
            for ent in self._armed.values():
                if exclude_cid and ent.get("cid") == exclude_cid:
                    continue
                row = dict(ent)
                row["age"] = max(0.0, t - float(ent["since"]))
                out.append(row)
        out.sort(key=lambda r: (float(r["since"]), str(r["cid"]), str(r["sid"])))
        return out

    # ── reserve stability signal to donors & subchains ──
    def observe_reserve(
        self,
        cid: str,
        slot: int,
        *,
        running: bool,
        chain_ok: bool,
        active_sid: str,
        hop: int = 0,
        unit: Optional[str] = None,
        ms: Optional[int] = None,
        from_donor: bool = False,
        now: Optional[float] = None,
        stable_s: Optional[float] = None,
    ) -> Optional[dict[str, Any]]:
        """Track continuous end-to-end stability of a Reserve chain and emit a signal once stable."""
        cid = str(cid or "")
        sid = str(active_sid or "").strip()
        t = self.clock() if now is None else float(now)
        need_s = _const("RESERVE_STABLE_SIGNAL_S", DEFAULT_RESERVE_STABLE_SIGNAL_S) if stable_s is None else float(stable_s)

        with self._lock:
            if not cid or not running or not chain_ok or not sid:
                self._stable_since.pop(cid, None)
                self._stable_since_text.pop(cid, None)
                self._signals.pop(cid, None)
                for k in [k for k in self._e2e_ready if k[0] == cid]:
                    del self._e2e_ready[k]
                return None

            self._e2e_ready.setdefault((cid, sid), t)
            if cid not in self._stable_since:
                self._stable_since[cid] = t
                self._stable_since_text[cid] = self.now_text()
            since = self._stable_since[cid]
            stable_for = max(0.0, t - since)
            if stable_for < need_s:
                return None

            prev = self._signals.get(cid)
            if prev is not None and prev.get("sid") == sid:
                prev.update(
                    slot=int(slot),
                    hop=int(hop),
                    unit=unit,
                    ms=ms,
                    stable_for=stable_for,
                    from_donor=bool(from_donor),
                )
                return None

            self._seq += 1
            sig: dict[str, Any] = {
                "cid": cid,
                "slot": int(slot),
                "sid": sid,
                "hop": int(hop),
                "unit": unit,
                "ms": ms,
                "since": since,
                "at": self.now_text(),
                "stable_for": stable_for,
                "from_donor": bool(from_donor),
                "targets": ["donors", "subchains"],
                "seq": self._seq,
            }
            self._signals[cid] = sig
            return dict(sig)

    def signaled_sids(self, exclude_cid: str = "") -> list[str]:
        """Active signaled working VLESS sids from stable Reserve chains, lowest ping first."""
        exclude_cid = str(exclude_cid or "")
        with self._lock:
            rows = [dict(sig) for c, sig in self._signals.items() if not exclude_cid or c != exclude_cid]
        rows.sort(key=lambda s: (s.get("ms") is None, s.get("ms") if s.get("ms") is not None else 10**9,
                                 int(s.get("slot") or 0), str(s.get("cid") or "")))
        out: list[str] = []
        for s in rows:
            sid = str(s.get("sid") or "")
            if sid and sid not in out:
                out.append(sid)
        return out

    def state_for(self, cid: str, now: Optional[float] = None) -> Optional[dict[str, Any]]:
        """Concise diagnostic dict for STATE[cid]['shared_vless'] (None when nothing active)."""
        cid = str(cid or "")
        if not cid:
            return None
        with self._lock:
            sig = self._signals.get(cid)
            stable_since_t = self._stable_since.get(cid)
            stable_since_txt = self._stable_since_text.get(cid)
            infl = self._in_flight if (self._in_flight is not None and self._in_flight.get("cid") == cid) else None
            armed = [ent for ent in self._armed.values() if ent.get("cid") == cid]
            if sig is None and stable_since_t is None and infl is None and not armed:
                return None
            if infl is not None:
                state = "converging"
            elif sig is not None:
                state = "signaled"
            elif stable_since_t is not None:
                state = "stabilizing"
            else:
                state = "armed"
            return {
                "stable_since": stable_since_txt,
                "signaled_at": sig.get("at") if sig is not None else None,
                "signaled_sid": sig.get("sid") if sig is not None else None,
                "converging_to": infl.get("target_sid") if infl is not None else None,
                "state": state,
            }
