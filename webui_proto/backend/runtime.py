"""Runtime of the chains for the web UI: live (the chains mod: VIEWS + STATE over its control port) or mock (sandbox).

Both give the same normalized record per chain id (`rt`), merged into the Chain JSON by server.chain_json:
    {state, running, ping_ms, exit_ip, exit_country, exit_country_name, exit_flag, checked_at, error, retry_in, via,
     users, active, hops: [{index, ref, status, ping_ms, note, error, nested, cands, fav, fav_n, reserve_n,
     reserve_ok, par}], units: {uid: {active, ok, ms, error, running, kill, via}}, parallel_paths, mock}
"parallel_paths" ("Главный ∥ мост", STATE "parallel" of chains_units): {main: {alive, ms}, bridge: {alive, ms,
unit_id}} | None (the mode is off / not running as units).
"dup_vps" ("Дублирование через VPS", STATE "dup_vps" of chains_units): {running, error, stats} | None.
hop "par" ("Резервный узел" in parallel, STATE "par" of the mod): [{sid, ok, ms, main, active}] - the own probe of every
member of the hop's level (main - the hop's own proxy; active - this member carries the level now: priority failover,
the first one alive in order, 18.11.2026); [] - none / not probed yet. A row with "donor": true - the out-of-queue
donor of that level (RESERVE2_DONOR_CONTRACT.md 2.3: always the last member).
"donor" (STATE[cid]["donor"] of the mod): {key ("<hop>" | "u:<uid>"): {sid, from, from_name, from_hop, mode, since,
ok, ms, active}} - the donors the levels hold now ({} - none).
"shared_vless" (STATE[cid]["shared_vless"] of the mod): {stable_since, signaled_at, signaled_sid, converging_to,
state} | None - shared VLESS convergence / reserve stability signal state (SHARED_VLESS_MAIN_RESERVE_CONTRACT.md).
Unknown (mod down, chain not in VIEWS yet): state "unknown", everything else None / empty.
No secrets here: VIEWS / STATE carry names, refs, ports, check results only.
"""

from __future__ import annotations

import hashlib
import random
import threading
import time
from typing import Any, Callable, Optional

from mod_client import ModClient, ModError

POLL_S = 1.0
NODES_EVERY_S = 3.0
#: 19.11.2026 (CPU): no open live view (no /api/events stream, no /api/main/events stream) -> the poller of the
#: mod only refreshes this rarely; REST reads still get a fresh answer through ensure_fresh(), actions wake() it
IDLE_POLL_S = 15.0
DOWN_AFTER_SOFT_MISSES = 3      # LiveRuntime: timeouts in a row before mod_up=False (a refused port - at once)
START_DELAY_S = 2.0


def flag_code(flag: str) -> str:
    flag = str(flag or "")
    if len(flag) == 2 and all(0x1F1E6 <= ord(c) <= 0x1F1FF for c in flag):
        return "".join(chr(ord(c) - 0x1F1E6 + ord("A")) for c in flag)
    return ""


def _status(ok: Any) -> str:
    return "ok" if ok is True else "dead" if ok is False else "unknown"


def unknown(chain: dict) -> dict:
    hops = chain.get("hops") or []
    return {"state": "unknown", "running": None, "ping_ms": None, "exit_ip": None, "exit_country": None,
            "exit_country_name": None, "exit_flag": None, "checked_at": None, "error": None, "retry_in": None,
            "via": None, "users": None, "active": None, "units": {}, "parallel_paths": None, "dup_vps": None,
            "hops": [{"index": i, "ref": h.get("ref"), "status": "unknown", "ping_ms": None, "note": None,
                      "error": None, "nested": None, "cands": [], "fav": None, "fav_n": None, "reserve_n": None,
                      "reserve_ok": None, "par": []} for i, h in enumerate(hops)],
            "donor": {}, "shared_vless": None, "mock": False}


def chain_state(running: Optional[bool], ok: Optional[bool], error: str, auto: bool = False) -> str:
    if running:
        if ok is True:
            return "up"
        if ok is False or error:
            return "error"
        return "starting"
    if error and auto:
        return "error"
    return "down"


def _ms(v: Any) -> Optional[int]:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def parallel_paths(par: Any) -> Optional[dict]:
    """STATE "parallel" (chains_units._par_state) -> Chain.parallel_paths: {main: {alive, ms}, bridge: {alive, ms,
    unit_id}}; None when absent. "alive" is true only for a verdict "works" (unknown yet - false)."""
    if not isinstance(par, dict):
        return None
    m = par.get("main") if isinstance(par.get("main"), dict) else {}
    b = par.get("bridge") if isinstance(par.get("bridge"), dict) else {}
    m_alive, b_alive = m.get("alive") is True, b.get("alive") is True
    return {"main": {"alive": m_alive, "ms": _ms(m.get("ms")) if m_alive else None},
            "bridge": {"alive": b_alive, "ms": _ms(b.get("ms")) if b_alive else None,
                       "unit_id": str(b.get("unit_id") or "") or None}}


def dup_vps_state(dup: Any) -> Optional[dict]:
    """STATE "dup_vps" (chains_units._dup_state: udp_dup of the chain) -> {running, error, stats}; None - absent."""
    if not isinstance(dup, dict):
        return None
    return {"running": dup.get("running") is True, "error": str(dup.get("error") or "") or None,
            "stats": dup.get("stats") if isinstance(dup.get("stats"), dict) else None}


def donor_state(raw: Any) -> dict:
    """STATE[cid]["donor"] (chains_watcher, RESERVE2_DONOR_CONTRACT.md 2.3) -> rt "donor": {key: {sid, from,
    from_name, from_hop, mode, since, ok, ms, active}}; {} - none / absent."""
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for key, d in raw.items():
        if not isinstance(d, dict) or not d.get("sid"):
            continue
        fh = d.get("from_hop")
        out[str(key)] = {"sid": str(d.get("sid") or ""), "from": str(d.get("from") or "") or None,
                         "from_name": str(d.get("from_name") or "") or None,
                         "from_hop": int(fh) if isinstance(fh, int) and not isinstance(fh, bool) else None,
                         "mode": "via" if d.get("mode") == "via" else "member",
                         "since": d.get("since") if isinstance(d.get("since"), (int, float)) else None,
                         "ok": d.get("ok") if isinstance(d.get("ok"), bool) else None, "ms": _ms(d.get("ms")),
                         "active": d.get("active") if isinstance(d.get("active"), bool) else None}
    return out


def shared_vless_state(raw: Any) -> Optional[dict]:
    """STATE[cid]["shared_vless"] (chains_watcher, SHARED_VLESS_MAIN_RESERVE_CONTRACT.md) -> rt "shared_vless":
    {stable_since, signaled_at, signaled_sid, converging_to, state} | None when absent."""
    if not isinstance(raw, dict) or not raw:
        return None
    out = dict(raw)
    for k in ("stable_since", "signaled_at"):
        v = out.get(k)
        if isinstance(v, str):
            out[k] = v.strip() or None
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
        else:
            out[k] = None
    for k in ("signaled_sid", "converging_to", "state"):
        out[k] = str(out.get(k) or "") or None
    return out


def from_view(chain: dict, view: Optional[dict], st: Optional[dict]) -> dict:
    """VIEW dict (chain_strip.view_to_dict + service/owner/users/auto) + STATE[cid] -> rt."""
    if not isinstance(view, dict):
        return unknown(chain)
    st = st if isinstance(st, dict) else {}
    running = st.get("running") if isinstance(st.get("running"), bool) else bool(view.get("running"))
    ok = view.get("ok") if isinstance(view.get("ok"), bool) else None
    error = str(view.get("error") or st.get("error") or "")
    cands = st.get("cands") if isinstance(st.get("cands"), dict) else {}
    par = st.get("par") if isinstance(st.get("par"), dict) else {}
    vhops = [h for h in view.get("hops") or [] if isinstance(h, dict)]
    hops_out = []
    for i, h in enumerate(chain.get("hops") or []):
        ref = str(h.get("ref") or "")
        vh = vhops[i] if i < len(vhops) else None
        if vh is not None and str(vh.get("ref") or "") not in ("", ref):
            vh = None                           # the mod has not seen this edit yet: no verdict for the new hop
        if vh is None:
            hops_out.append(unknown({"hops": [h]})["hops"][0] | {"index": i})
            continue
        ms = None
        for c in cands.get(str(i)) or []:
            if isinstance(c, dict) and str(c.get("sid") or "") == ref and isinstance(c.get("ms"), (int, float)):
                ms = int(c["ms"])
                break
        hops_out.append({
            "index": i, "ref": ref, "status": _status(vh.get("ok")), "ping_ms": ms,
            "note": str(vh.get("note") or "") or None, "error": str(vh.get("error") or "") or None,
            "nested": list(vh["nested"]) if isinstance(vh.get("nested"), list) and vh["nested"] else None,
            "cands": [{"sid": str(c.get("sid") or ""), "name": str(c.get("name") or ""), "ok": c.get("ok"),
                       "ms": c.get("ms")} for c in vh.get("cands") or [] if isinstance(c, dict)],
            "fav": str(vh.get("fav") or "") or None, "fav_n": vh.get("fav_n"),
            "reserve_n": vh.get("reserve_n"), "reserve_ok": vh.get("reserve_ok"),
            "par": [{"sid": str(r.get("sid") or ""), "ok": r.get("ok") if isinstance(r.get("ok"), bool) else None,
                     "ms": _ms(r.get("ms")), "main": r.get("main") is True,
                     # priority failover (18.11.2026): this member carries the level now (the mod's par_active)
                     "active": r.get("active") if isinstance(r.get("active"), bool) else None,
                     # the out-of-queue donor of this level (RESERVE2_DONOR_CONTRACT.md 2.3): the last member
                     **({"donor": True} if r.get("donor") is True else {})}
                    for r in par.get(str(i)) or [] if isinstance(r, dict)]})
    flag = str(view.get("flag") or "") or None
    units = {}
    for u in st.get("units") or []:
        if isinstance(u, dict) and u.get("id"):
            units[str(u["id"])] = {k: u.get(k) for k in ("active", "ok", "ms", "error", "running", "kill", "via")}
    return {
        "state": chain_state(running, ok, error, bool(view.get("auto"))), "running": running,
        "ping_ms": view.get("ping_ms") if isinstance(view.get("ping_ms"), int) else None,
        "exit_ip": str(view.get("ip") or "") or None, "exit_flag": flag, "exit_country": flag_code(flag or "") or None,
        "exit_country_name": str(st.get("country") or "") or None,
        "checked_at": str(view.get("at") or "") or None, "error": error or None,
        "retry_in": int(st["retry_in"]) if isinstance(st.get("retry_in"), (int, float)) else None,
        "via": st.get("via") if isinstance(st.get("via"), int) and st.get("via") else None,
        "users": [str(x) for x in view.get("users") or []], "active": st.get("active") or None,
        "units": units, "parallel_paths": parallel_paths(st.get("parallel")),
        "dup_vps": dup_vps_state(st.get("dup_vps")), "hops": hops_out, "donor": donor_state(st.get("donor")),
        "shared_vless": shared_vless_state(st.get("shared_vless")), "mock": False}


class LiveRuntime:
    """Polls the mod (VIEWS + STATE) every POLL_S in a daemon thread; the last answer is cached. mod_up / version
    follow PING-like success of VIEWS. Thread-safe reads."""

    mock = False

    def __init__(self, client: Optional[ModClient] = None, poll_s: float = POLL_S,
                 nodes_fn: Optional[Callable[[], Optional[list]]] = None) -> None:
        self.client = client or ModClient()
        self.poll_s = poll_s
        self.nodes_fn = nodes_fn
        self._lock = threading.Lock()
        self.views: dict[str, dict] = {}
        self.state: dict[str, dict] = {}
        self.mod_up = False
        self.version: Optional[str] = None
        self.polled_at = 0.0
        self.soft_misses = 0                     # timeouts of the mod in a row (poll_once)
        self.nodes: Optional[list] = None
        self.nodes_at = 0.0
        self.checks: dict[tuple, dict] = {}     # (cid, index) -> {"state": running|ok|fail, "error", "at"}
        self.listeners: list[Callable[[str, dict], None]] = []
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        #: bumped when anything rt()/meta()/node_running() returns changed (views, state, mod_up, version, nodes,
        #: checks): the SSE snapshot of server.py is recomputed only then (19.11.2026, CPU)
        self.rev = 0
        #: () -> bool: somebody watches live (an SSE stream is open); None - always (the old behaviour)
        self.active_fn: Optional[Callable[[], bool]] = None
        self.idle_s = IDLE_POLL_S

    def _bump(self) -> None:
        self.rev += 1

    # ── polling ──
    def poll_once(self) -> None:
        """VIEWS + STATE. 17.11.2026 hysteresis: the connection is not made (ModError.refused: nothing listens - the
        mod is gone) -> down at once; the mod took it but timed out / broke the reply (alive but busy: 40 probe
        threads, the GIL) -> down only after DOWN_AFTER_SOFT_MISSES such polls in a row, the last answer is kept
        meanwhile (no false "Служба Цепочки не запущена" banner)."""
        try:
            views = self.client.views()
            state = self.client.state()
            up = True
        except ModError as e:
            views, state, up = [], {}, False
            if not getattr(e, "refused", False):
                with self._lock:
                    self.soft_misses = getattr(self, "soft_misses", 0) + 1
                    if self.mod_up and self.soft_misses < DOWN_AFTER_SOFT_MISSES:
                        self.polled_at = time.time()          # a busy mod: keep what it said last
                        return
        with self._lock:
            self.soft_misses = 0
        version = self.version
        if up and (not self.mod_up or version is None):
            version = self.client.version()
        nviews = {str(v.get("id")): v for v in views if v.get("id")}
        nstate = {str(k): v for k, v in state.items() if isinstance(v, dict)}
        with self._lock:
            if (nviews != self.views or nstate != self.state or up != self.mod_up
                    or (version if up else None) != self.version):
                self._bump()
            self.views = nviews
            self.state = nstate
            self.mod_up, self.version = up, (version if up else None)
            self.polled_at = time.time()
        if self.nodes_fn is not None and time.time() - self.nodes_at >= NODES_EVERY_S:
            try:
                nodes = self.nodes_fn()
            except Exception:
                nodes = None
            with self._lock:
                if nodes != self.nodes:
                    self._bump()
                self.nodes, self.nodes_at = nodes, time.time()

    def _busy(self) -> bool:
        try:
            return self.active_fn is None or bool(self.active_fn())
        except Exception:
            return True

    def ensure_fresh(self, max_age: float = 2.5) -> None:
        if not self._busy():                     # idle poller (no live view): REST reads as fresh as before
            max_age = min(max_age, self.poll_s)
        if time.time() - self.polled_at > max_age:
            self.poll_once()

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop():
            while not self._stop.is_set():
                try:
                    self.poll_once()
                except Exception:
                    pass
                self._wake.wait(self.poll_s if self._busy() else max(self.poll_s, self.idle_s))
                self._wake.clear()
        self._thread = threading.Thread(target=loop, daemon=True, name="webui-mod-poll")
        self._thread.start()

    def stop_polling(self) -> None:
        self._stop.set()
        self._wake.set()

    def wake(self) -> None:
        self._wake.set()

    # ── reads ──
    def meta(self) -> dict:
        with self._lock:
            return {"up": self.mod_up, "version": self.version}

    def rt(self, chain: dict) -> dict:
        cid = str(chain.get("id") or "")
        with self._lock:
            up, view, st = self.mod_up, self.views.get(cid), self.state.get(cid)
            checks = {k[1]: v for k, v in self.checks.items() if k[0] == cid}
        out = from_view(chain, view, st) if up else unknown(chain)
        if up and view is None:                  # not seen by the mod yet (just created): not running
            out.update(state="down", running=False)
        for h in out["hops"]:
            c = checks.get(h["index"])
            h["checking"] = bool(c and c["state"] == "running")
        out["checking"] = bool(checks.get(-1, {}).get("state") == "running")
        return out

    def node_running(self) -> Optional[dict]:
        with self._lock:
            if self.nodes is None:
                return None
            return {str(n.get("sid")): bool(n.get("running")) for n in self.nodes if isinstance(n, dict)}

    # ── actions (blocking: worker threads only) ──
    def start_chain(self, cid: str) -> str:
        if not self.mod_up and not self.client.ping():
            raise ModError("служба Цепочек не запущена")
        why = self.client.start(cid)
        self.wake()
        return why

    def stop_chain(self, cid: str) -> str:
        if not self.mod_up and not self.client.ping():
            raise ModError("служба Цепочек не запущена")
        why = self.client.stop(cid)
        self.wake()
        return why

    def check(self, cid: str, index: int = -1) -> dict:
        """CHECK, blocking; the progress goes to the listeners ("check" events)."""
        key = (cid, int(index))
        with self._lock:
            if key in self.checks and self.checks[key]["state"] == "running":
                return {"ok": False, "error": "проверка уже идёт", "busy": True}
            self.checks[key] = {"state": "running", "at": time.time()}
            self._bump()
        self._emit("check", {"cid": cid, "index": int(index), "state": "running"})
        try:
            res = self.client.check(cid, index)
        except ModError as e:
            res = {"ok": False, "error": f"служба Цепочек не ответила ({e})"}
        state = "ok" if res.get("ok") else "fail"
        with self._lock:
            self.checks.pop(key, None)
            self._bump()
        ev = {"cid": cid, "index": int(index), "state": state}
        if res.get("error"):
            ev["error"] = str(res["error"])
        self._emit("check", ev)
        self.wake()
        return res

    def check_bg(self, cid: str, index: int = -1) -> bool:
        with self._lock:
            if (cid, int(index)) in self.checks:
                return False
        threading.Thread(target=lambda: self.check(cid, index), daemon=True, name="webui-check").start()
        return True

    def _emit(self, name: str, data: dict) -> None:
        for fn in list(self.listeners):
            try:
                fn(name, data)
            except Exception:
                pass


# ── mock (sandbox) ──
def _seed(*parts: Any) -> random.Random:
    return random.Random(hashlib.md5("|".join(map(str, parts)).encode()).hexdigest())


def fake_ip(ref: str) -> str:
    r = _seed("ip", ref)
    return f"{r.choice([5, 31, 45, 77, 91, 104, 141, 146, 185, 193, 212])}.{r.randint(1, 254)}.{r.randint(1, 254)}." \
           f"{r.randint(2, 254)}"


_CARRIER_REFS = ("@main", "@reserve", "@reserve2")


class MockRuntime:
    """The old sandbox mock: auto chains up, start -> starting -> up after 2 s, random pings."""

    mock = True

    def __init__(self) -> None:
        self.m: dict[str, dict] = {}
        self.nodes_up: dict[str, bool] = {}
        self.listeners: list = []
        self.mod_up = True
        self.version = "mock"
        # the reserve nodes (18.11.2026, server.load_data sets these) by slot (1 - "Резервный узел", 2 - "Резервный
        # узел 2", RESERVE2_DONOR_CONTRACT.md): their chain ids, their final switch (slot 1 - settings
        # "parallel_nodes", slot 2 - and "reserve2" "enabled"); the levels "default_all" gives a chain ({hop index:
        # ["@reserve", "@reserve2"]}). reserve_cid / reserve_on - slot 1 (the older attributes).
        self.reserve_cids: dict[int, Optional[str]] = {1: None, 2: None}
        self.reserve_ons: dict[int, bool] = {1: True, 2: False}
        self.main_cid: Optional[str] = None
        self.main_on: bool = False
        self.carrier_chains: dict[str, Optional[dict]] = {}
        self.levels_fn: Optional[Callable[[dict], dict]] = None
        # "Донор прокси вне очереди" (RESERVE2_DONOR_CONTRACT.md 2.4, POST /api/sandbox/donor): the levels marked dead
        # {cid: {key}} and the donors they hold {cid: {key: {sid, from, from_name, from_hop, mode, since, ok, ms,
        # active}}}; key "<hop>" | "u:<uid>"
        self.dead_levels: dict[str, set] = {}
        self.donors: dict[str, dict] = {}
        self.shared_vless: dict[str, dict] = {}

    @property
    def reserve_cid(self) -> Optional[str]:
        return self.reserve_cids.get(1)

    @reserve_cid.setter
    def reserve_cid(self, v: Optional[str]) -> None:
        self.reserve_cids[1] = v

    @property
    def reserve_on(self) -> bool:
        return bool(self.reserve_ons.get(1))

    @reserve_on.setter
    def reserve_on(self, v: bool) -> None:
        self.reserve_ons[1] = bool(v)

    def clear(self) -> None:
        self.m.clear()
        self.nodes_up.clear()
        self.dead_levels.clear()
        self.donors.clear()
        self.shared_vless.clear()
        self.main_cid = None
        self.main_on = False
        self.carrier_chains.clear()

    def sync_main(self, cid: Optional[str], on: bool, chain: Optional[dict] = None) -> None:
        """Update the active Main Node for chains ('@main' carrier, follows chains_slot 1 | 2)."""
        self.main_cid = cid
        self.main_on = bool(on)
        self.carrier_chains["@main"] = chain

    def _slot_of(self, cid: str) -> int:
        return next((k for k, v in self.reserve_cids.items() if v and v == cid), 0)

    def _reserve_up(self, slot: int) -> bool:
        rm = self.m.get(self.reserve_cids.get(slot) or "")
        if rm is not None and rm["state"] == "starting" and time.time() - rm["since"] >= START_DELAY_S:
            rm["state"] = "up"
        return bool(self.reserve_ons.get(slot) and rm is not None and rm["state"] == "up")

    def _carrier_status(self, ref: str) -> tuple[str, Optional[int]]:
        """Compute (status, ping_ms) of a carrier hop ('@main', '@reserve', '@reserve2') from Main/Reserve state."""
        if ref == "@main":
            cid = self.main_cid or ""
            on = bool(self.main_on)
        elif ref == "@reserve":
            cid = self.reserve_cids.get(1) or ""
            on = bool(self.reserve_ons.get(1))
        elif ref == "@reserve2":
            cid = self.reserve_cids.get(2) or ""
            on = bool(self.reserve_ons.get(2))
        else:
            return ("unknown", None)
        if not on or not cid:
            return ("dead", None)
        cm_m = self.m.get(cid)
        cc = self.carrier_chains.get(ref)
        if cm_m is None and isinstance(cc, dict):
            cm_m = self._mock(cid, cc)
        if cm_m is not None and cm_m["state"] == "starting" and time.time() - cm_m["since"] >= START_DELAY_S:
            cm_m["state"] = "up"
        if cm_m is None or cm_m["state"] != "up":
            return ("dead", None)
        if not cm_m.get("pings") and isinstance(cc, dict):
            self.set_up(cid, cc)
            cm_m = self.m.get(cid) or cm_m
        ms = sum(v or 0 for _s, v in (cm_m.get("pings") or {}).values()) or _seed("ping", ref).randint(35, 160)
        return ("ok", int(ms))

    def meta(self) -> dict:
        return {"up": True, "version": "mock"}

    def ensure_fresh(self, max_age: float = 0) -> None:
        pass

    def start(self) -> None:
        pass

    def wake(self) -> None:
        pass

    def node_running(self) -> Optional[dict]:
        return dict(self.nodes_up)

    def _mock(self, cid: str, chain: Optional[dict] = None) -> dict:
        m = self.m.get(cid)
        if m is None:
            up = bool(chain and chain.get("auto") and chain.get("hops"))
            slot = self._slot_of(cid)
            if slot and not self.reserve_ons.get(slot):
                up = False                       # the reserve node off: the mod keeps it stopped
            m = self.m[cid] = {"state": "up" if up else "down", "since": 0.0, "pings": {}, "checked": 0.0}
        if m["state"] == "starting" and time.time() - m["since"] >= START_DELAY_S:
            m["state"] = "up"
        return m

    def set_down(self, cid: str) -> None:
        self.m[cid] = {"state": "down", "since": 0.0, "pings": {}, "checked": 0.0}

    def set_up(self, cid: str, chain: Optional[dict] = None) -> None:
        """Sandbox automation: bring a chain immediately to state 'up' with deterministic ok pings."""
        m = self._mock(cid, chain)
        m["state"] = "up"
        m["since"] = 0.0
        if chain is not None:
            pings = {}
            for i, h in enumerate(chain.get("hops") or []):
                ms = int(_seed("ping", h.get("ref")).randint(35, 260))
                pings[i] = ("ok", ms)
                if h.get("kind") == "proxy" and h.get("ref") and h.get("ref") not in _CARRIER_REFS:
                    self.nodes_up[h["ref"]] = True
            m["pings"] = pings
            m["checked"] = time.time()

    def roll(self, cid: str, chain: dict) -> None:
        m = self._mock(cid, chain)
        pings = {}
        for i, h in enumerate(chain.get("hops") or []):
            r = random.random()
            ms = int(_seed("ping", h.get("ref")).randint(35, 260) * random.uniform(0.85, 1.2))
            pings[i] = ("dead", None) if r < 0.05 else ("slow", ms + random.randint(400, 900)) if r < 0.15 \
                else ("ok", ms)
        m["pings"] = pings
        m["checked"] = time.time()

    def jitter(self, chain: dict) -> None:
        m = self._mock(chain["id"], chain)
        if m["state"] == "up" and m["pings"]:
            for i, (st, ms) in list(m["pings"].items()):
                if ms is not None:
                    m["pings"][i] = (st, max(5, int(ms * random.uniform(0.9, 1.1))))

    def rt(self, chain: dict) -> dict:
        cid = chain["id"]
        m = self._mock(cid, chain)
        hops = chain.get("hops") or []
        if m["state"] == "up":
            if not m["pings"]:
                self.roll(cid, chain)
            elif len(m["pings"]) != len(hops):
                pings = {}
                for i, h in enumerate(hops):
                    ref = str(h.get("ref") or "")
                    ms = int(_seed("ping", ref).randint(35, 260))
                    pings[i] = ("ok", ms)
                    if h.get("kind") == "proxy" and ref and ref not in _CARRIER_REFS:
                        self.nodes_up[ref] = True
                m["pings"] = pings
        out = unknown(chain)
        try:
            levels = (self.levels_fn(chain) or {}) if self.levels_fn is not None else {}
        except Exception:                        # noqa: BLE001 - the mock never breaks a chain
            levels = {}
        reserve_up = {1: self._reserve_up(1), 2: self._reserve_up(2)}
        dead = self.dead_levels.get(cid) or set()
        donors = self.donors.get(cid) or {}
        for i, h in enumerate(out["hops"]):
            ref = str(hops[i].get("ref") or "") if i < len(hops) else ""
            if i == 0 and ref in _CARRIER_REFS:
                st, ms = self._carrier_status(ref) if m["state"] == "up" else ("unknown", None)
            else:
                st, ms = m["pings"].get(i, ("unknown", None)) if m["state"] == "up" else ("unknown", None)
            # POST /api/sandbox/donor {dead: true}: the whole level is dead (its own proxy and every reserve)
            keys = [str(i)] + (sorted(k for k in dead | set(donors) if str(k).startswith("u:")) if i == 0 else [])
            lvl_dead = m["state"] == "up" and any(k in dead for k in keys)
            don_key = next((k for k in keys if k in donors), None)
            if lvl_dead:
                st, ms = "dead", None
            h.update(status=st, ping_ms=ms, checking=False)
            # "Резервный узел" in parallel: every member alive with its own (stable) ping while the chain is up
            sids = [x for x in (hops[i].get("parallel") or []) if isinstance(x, str)] if i < len(hops) else []
            if not sids:                         # "reserve_pool" "default_all": "@reserve" at a level without its own
                sids = [x for x in levels.get(i) or [] if isinstance(x, str)]
            if i == 0:                           # + the own reserve lists of the failover sub-chains (18.11.2026)
                for s_ in chain.get("subs") or []:
                    for x in ((s_ or {}).get("hop") or {}).get("parallel") or [] if isinstance(s_, dict) else []:
                        if isinstance(x, str) and x not in sids:
                            sids.append(x)
            if (sids or don_key) and m["state"] == "up":
                # priority failover (18.11.2026): the hop's own proxy carries the level while it answers, else the
                # first reserve (the mock has every reserve alive)
                # "@reserve" / "@reserve2" (the chains "Резервный узел" / "Резервный узел 2", both may stand at one
                # level) answer only while that chain is up; a dead level (sandbox donor) - only its donor answers
                own_ok = st != "dead"
                oks = [False if lvl_dead else reserve_up[1] if sid == "@reserve" else reserve_up[2]
                       if sid == "@reserve2" else True for sid in sids]
                first = next((j for j, ok in enumerate(oks) if ok), None)
                h["par"] = ([{"sid": str(hops[i].get("ref") or ""), "ok": own_ok, "ms": ms if own_ok else None,
                              "main": True, "active": own_ok}]
                            + [{"sid": sid, "ok": oks[j], "ms": _seed("ping", sid).randint(35, 260) if oks[j] else None,
                                "main": False, "active": not own_ok and j == first} for j, sid in enumerate(sids)])
                if don_key is not None:          # the donor: the LAST member, carries only a dead level
                    d = donors[don_key]
                    d_on = not own_ok and first is None and d.get("ok") is not False
                    d["active"] = d_on
                    h["par"].append({"sid": d["sid"], "ok": d.get("ok") is not False, "ms": d.get("ms"),
                                     "main": False, "active": d_on, "donor": True})
        out["donor"] = {k: dict(v) for k, v in donors.items()} if m["state"] == "up" else {}
        sv = self.shared_vless.get(cid)
        out["shared_vless"] = shared_vless_state(sv) if m["state"] == "up" and isinstance(sv, dict) else None
        up = m["state"] == "up" and hops
        hop_pings = dict(m["pings"])
        if up and hops and str(hops[0].get("ref") or "") in _CARRIER_REFS and out["hops"]:
            hop_pings[0] = (out["hops"][0]["status"], out["hops"][0]["ping_ms"])
        out.update(state=m["state"], running=m["state"] in ("up", "starting"), mock=True, checking=False,
                   exit_ip=fake_ip(hops[-1].get("ref", "")) if up else None,
                   ping_ms=sum(ms or 0 for _s, ms in hop_pings.values()) or None if up else None,
                   checked_at=time.strftime("%H:%M", time.localtime(m["checked"])) if m["checked"] else None,
                   error=None)
        if (chain.get("parallel_main") is True and chain.get("service") not in ("system_tun", "system_tun_2")
                and not (chain.get("service") == "on_bridge" and hops and hops[0].get("ref") == "@main")):
            h0 = out["hops"][0] if out["hops"] else {}
            b_alive = bool(up and h0.get("status") != "dead")
            u0 = (chain.get("unit") or {}).get("id") if chain.get("subs") else None
            out["parallel_paths"] = {
                "main": {"alive": bool(up), "ms": out["ping_ms"] if up else None},
                "bridge": {"alive": b_alive, "ms": h0.get("ping_ms") if b_alive else None, "unit_id": u0},
            }
        return out

    def start_chain(self, cid: str, chain: dict) -> str:
        if not chain.get("hops"):
            return "в цепочке нет звеньев"
        self._mock(cid, chain).update(state="starting", since=time.time(), pings={})
        for h in chain.get("hops") or []:
            if h.get("kind") == "proxy" and h.get("ref") not in _CARRIER_REFS:
                self.nodes_up[h["ref"]] = True
        return ""

    def stop_chain(self, cid: str, chain: dict) -> str:
        self._mock(cid, chain).update(state="down", pings={})
        for h in chain.get("hops") or []:
            if h.get("kind") == "proxy" and h.get("ref") not in _CARRIER_REFS:
                self.nodes_up[h["ref"]] = False
        return ""
