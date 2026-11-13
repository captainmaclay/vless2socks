"""Runtime of the chains for the web UI: live (the chains mod: VIEWS + STATE over its control port) or mock (sandbox).

Both give the same normalized record per chain id (`rt`), merged into the Chain JSON by server.chain_json:
    {state, running, ping_ms, exit_ip, exit_country, exit_country_name, exit_flag, checked_at, error, retry_in, via,
     users, active, hops: [{index, ref, status, ping_ms, note, error, nested, cands, fav, fav_n, reserve_n,
     reserve_ok}], units: {uid: {active, ok, ms, error, running, kill, via}}, mock}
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
            "via": None, "users": None, "active": None, "units": {},
            "hops": [{"index": i, "ref": h.get("ref"), "status": "unknown", "ping_ms": None, "note": None,
                      "error": None, "nested": None, "cands": [], "fav": None, "fav_n": None, "reserve_n": None,
                      "reserve_ok": None} for i, h in enumerate(hops)],
            "mock": False}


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


def from_view(chain: dict, view: Optional[dict], st: Optional[dict]) -> dict:
    """VIEW dict (chain_strip.view_to_dict + service/owner/users/auto) + STATE[cid] -> rt."""
    if not isinstance(view, dict):
        return unknown(chain)
    st = st if isinstance(st, dict) else {}
    running = st.get("running") if isinstance(st.get("running"), bool) else bool(view.get("running"))
    ok = view.get("ok") if isinstance(view.get("ok"), bool) else None
    error = str(view.get("error") or st.get("error") or "")
    cands = st.get("cands") if isinstance(st.get("cands"), dict) else {}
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
            "reserve_n": vh.get("reserve_n"), "reserve_ok": vh.get("reserve_ok")})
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
        "units": units, "hops": hops_out, "mock": False}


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
        self.nodes: Optional[list] = None
        self.nodes_at = 0.0
        self.checks: dict[tuple, dict] = {}     # (cid, index) -> {"state": running|ok|fail, "error", "at"}
        self.listeners: list[Callable[[str, dict], None]] = []
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake = threading.Event()

    # ── polling ──
    def poll_once(self) -> None:
        try:
            views = self.client.views()
            state = self.client.state()
            up = True
        except ModError:
            views, state, up = [], {}, False
        version = self.version
        if up and (not self.mod_up or version is None):
            version = self.client.version()
        with self._lock:
            self.views = {str(v.get("id")): v for v in views if v.get("id")}
            self.state = {str(k): v for k, v in state.items() if isinstance(v, dict)}
            self.mod_up, self.version = up, (version if up else None)
            self.polled_at = time.time()
        if self.nodes_fn is not None and time.time() - self.nodes_at >= NODES_EVERY_S:
            try:
                nodes = self.nodes_fn()
            except Exception:
                nodes = None
            with self._lock:
                self.nodes, self.nodes_at = nodes, time.time()

    def ensure_fresh(self, max_age: float = 2.5) -> None:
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
                self._wake.wait(self.poll_s)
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
        self._emit("check", {"cid": cid, "index": int(index), "state": "running"})
        try:
            res = self.client.check(cid, index)
        except ModError as e:
            res = {"ok": False, "error": f"служба Цепочек не ответила ({e})"}
        state = "ok" if res.get("ok") else "fail"
        with self._lock:
            self.checks.pop(key, None)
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


class MockRuntime:
    """The old sandbox mock: auto chains up, start -> starting -> up after 2 s, random pings."""

    mock = True

    def __init__(self) -> None:
        self.m: dict[str, dict] = {}
        self.nodes_up: dict[str, bool] = {}
        self.listeners: list = []
        self.mod_up = True
        self.version = "mock"

    def clear(self) -> None:
        self.m.clear()
        self.nodes_up.clear()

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
            m = self.m[cid] = {"state": "up" if up else "down", "since": 0.0, "pings": {}, "checked": 0.0}
        if m["state"] == "starting" and time.time() - m["since"] >= START_DELAY_S:
            m["state"] = "up"
        return m

    def set_down(self, cid: str) -> None:
        self.m[cid] = {"state": "down", "since": 0.0, "pings": {}, "checked": 0.0}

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
        if m["state"] == "up" and (not m["pings"] or len(m["pings"]) != len(hops)):
            self.roll(cid, chain)
        out = unknown(chain)
        for i, h in enumerate(out["hops"]):
            st, ms = m["pings"].get(i, ("unknown", None)) if m["state"] == "up" else ("unknown", None)
            h.update(status=st, ping_ms=ms, checking=False)
        up = m["state"] == "up" and hops
        out.update(state=m["state"], running=m["state"] in ("up", "starting"), mock=True, checking=False,
                   exit_ip=fake_ip(hops[-1].get("ref", "")) if up else None,
                   ping_ms=sum(ms or 0 for _s, ms in m["pings"].values()) or None if up else None,
                   checked_at=time.strftime("%H:%M", time.localtime(m["checked"])) if m["checked"] else None,
                   error=None)
        return out

    def start_chain(self, cid: str, chain: dict) -> str:
        if not chain.get("hops"):
            return "в цепочке нет звеньев"
        self._mock(cid, chain).update(state="starting", since=time.time(), pings={})
        for h in chain.get("hops") or []:
            if h.get("kind") == "proxy":
                self.nodes_up[h["ref"]] = True
        return ""

    def stop_chain(self, cid: str, chain: dict) -> str:
        self._mock(cid, chain).update(state="down", pings={})
        for h in chain.get("hops") or []:
            if h.get("kind") == "proxy":
                self.nodes_up[h["ref"]] = False
        return ""
