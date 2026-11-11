"""Runner of failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C, MODS_CONTRACT.md "Failover sub-chains
(10.11.2026)"): the front and the units of every chain with sub-chains, their probes and the switch.

The Watcher (chains_watcher.Watcher._keep_up) hands a chain with "subs" to `Units.keep` every step (20 s, and at
once on wake); the rest happens here, in one thread per chain:
- keep(): the units' stable internal ports (chains_failover.allocate_unit_ports, saved), node mode as in the
  Watcher (NODE_CHAIN_BRIDGE of the node to the PUBLIC bridge port - the front's; the node's link -> the 15.7
  servers), the URLs of hops 2..N, every unit started (its own xray, `<chain id>.<unit id>`) with its own bridge as
  hop 1, the front (`<chain id>.front`, vless2socks.chain_front) on the public ports; the front is restarted only
  when its public ports / the node's server changed. A unit added / removed (a sub) changes the RUNNING front
  through its API (`api ado` / `api rmo`, chain_front.add_unit / remove_unit; a removed one once it is not active):
  no connection breaks, the node is not restarted; only when the API fails the front is restarted (logged).
  After a (re)start of the front in node mode the running node is restarted (NODE_RESTART: its session died with
  the old front); a unit restart, a switch or a unit added / removed never restarts the node.
- tick() every TICK_S (~2 s): every unit not in killswitch is probed end to end in parallel - node mode with a
  VLESS / SOCKS5 node: a TLS / SOCKS5 handshake with the node's server through the unit's `probe-node`
  (bridge.measure_server); WireGuard / AmneziaWG nodes: generate_204 through the probe port of the hop before the
  node; an ordinary chain: generate_204 through the probe port of the last hop. chains_failover.record: two
  failures in a row - killswitch (the unit is restarted closed: chain-in / chain-http / bridge-in -> blackhole) and a
  re-pick worker starts for it. chains_failover.choose_active: the active unit while it works, else the working one
  with the lowest ping - the front is switched through the xray API (`api bo`; when the API does not answer the
  front is restarted with the new selector) and the roles are swapped and stored (merged); none - the front goes to
  block (killswitch of the whole chain: the node waits, nobody goes direct).
  Warm-up (WARMUP_S after the runner starts): a failure of a unit whose own bridge does not answer yet is not
  counted (the pool is still starting) - the front leaves the unit, no killswitch.
- every unit rides the pool of ITS OWN hop 1 (chains_failover.bridge_pool(..., uid), 10.11.2026: a sub-chain has
  its own favorites / auto / pool; never a Russian / Belarusian bridge for a sub; favorites bridges exclusive).
- the re-pick worker of a unit in killswitch: the running bridges of the unit's pool (chains_failover.bridge_pool,
  the ones of other units last; the new bridge is stored in the unit's hop 1 - set_ref) are measured through THEIR OWN sockets (the handshake with the node's server, or
  generate_204), the best one becomes the unit's bridge (stored), the unit restarts closed with it and its
  end-to-end probe must pass; only then the killswitch is lifted (the unit restarts open) and it may become active.
- WireGuard / AmneziaWG node after a switch: its UDP session to the old unit is gone with it; the node is probed
  through its own socket for NODE_WATCH_S and restarted (NODE_RESTART) only when it does not come back by itself.

Injectable (the tests run keep / tick / repick without threads): the Watcher (host, runtime, load / save, clock),
`measure` (bridge.measure_server), `server_of` (bridge.server_of), `switch` (chain_front.switch), `handler`
(add_unit / remove_unit of the running front: chain_front), `xray`.
"""

from __future__ import annotations

import copy
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

import chains_failover
import chains_model

TICK_S = 2.0
PROBE_S = 6.0                                    # one end-to-end probe of a unit (the tick is ~2 s); 4 s gave
                                                 # false failures under load (chain-14: 58 switches / h, 11.11.2026)
DRAIN_S = 120.0                                  # an active unit that failed while its own bridge answers: the
                                                 # front leaves it at once, its process lives this long (live TCP
                                                 # streams finish) and is repaired afterwards
REPICK_S = 5.0                                   # a unit in killswitch without a working bridge: try again
BAD_S = 120.0                                    # a bridge that failed a unit is tried last for this long
NODE_WATCH_S = 12.0                              # WG / AWG node after a switch: back by itself within this, else restart
WARMUP_S = 180.0                                 # after the runner of a chain starts (program / mod start): a failed
                                                 # probe of a unit whose own bridge does not answer yet is NOT counted
                                                 # - the pool is still starting (36 AmneziaWG mihomo take 1-2 min;
                                                 # 11.11.2026: chains 13..20 went to killswitch at every start)
WORKERS = 8
SOCKET_SCHEME = "socket:"


def _front():
    from vless2socks import chain_front
    return chain_front


def _bridge():
    from vless2socks import bridge
    return bridge


def _xray_path():
    from vless2socks.xray.binary import find_xray
    return find_xray()


class _Unit:
    """A running unit: its process, signature, probe ports and bridge."""

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self.proc: Any = None
        self.sig = ""
        self.ref = ""
        self.via = 0
        self.port = 0
        self.bridge_port = 0
        self.probes: list[int] = []
        self.probe_node = 0
        self.kill = False
        self.config: Optional[dict] = None
        self.drain_until: Optional[float] = None    # left by the front, its live connections finish (no restart)


class _Run:
    """One chain with sub-chains: the front, the units, their health."""

    def __init__(self, cid: str) -> None:
        self.cid = cid
        self.lock = threading.RLock()
        self.front: Any = None
        self.front_sig = ""
        self.front_units: dict = {}
        self.api_port = 0
        self.port = 0
        self.bridge = 0                          # public bridge port (node mode)
        self.units: dict[str, _Unit] = {}
        self.health: dict[str, chains_failover.UnitHealth] = {}
        self.active: Optional[str] = None
        self.order: list[str] = []               # unit ids, the main one first (as stored)
        self.target: Optional[tuple] = None      # ("server", host, port, sni, tls, socks) | ("probe", hop index)
        self.node: Optional[tuple] = None        # (sid, port, proto) of the node hop
        self.build: dict = {}                    # what a unit config needs (urls, exit_p, ni, dests, sockets)
        self.chain: dict = {}
        self.nodes: list = []
        self.apps: Any = None
        self.repicking: set[str] = set()
        self.bad: dict[str, dict[str, float]] = {}   # uid -> {bridge sid: clock}
        self.node_watch: Optional[float] = None
        self.stop = threading.Event()
        self.thread: Optional[threading.Thread] = None
        self.error = ""
        self.born: Optional[float] = None         # clock of the first keep(): the warm-up counts from it
        self.warm_logged: set[str] = set()


class Units:
    def __init__(self, watcher, measure: Optional[Callable[..., Any]] = None,
                 server_of: Optional[Callable[[str], Any]] = None, switch: Optional[Callable[..., bool]] = None,
                 xray: Any = None, threads: bool = True, tick_s: float = TICK_S, handler: Any = None,
                 warmup_s: Optional[float] = None) -> None:
        self.w = watcher
        self.warmup_s = WARMUP_S if warmup_s is None else float(warmup_s)
        self._measure = measure
        self._server_of = server_of
        self._switch = switch
        self._handler = handler
        self._xray = xray
        self.threads = threads
        self.tick_s = tick_s
        self.runs: dict[str, _Run] = {}
        self._lock = threading.RLock()

    # ── helpers ──
    @property
    def rt(self):
        return self.w.rt

    def log(self, msg: str) -> None:
        try:
            self.w.log(msg)
        except Exception:
            pass

    def measure(self, port: int, target: tuple, timeout: float = PROBE_S) -> tuple[bool, Optional[int]]:
        """One end-to-end probe through the socks on 127.0.0.1:port: (ok, ms)."""
        try:
            if target and target[0] == "server":
                fn = self._measure or _bridge().measure_server
                _k, host, sport, sni, tls, socks = target
                took = fn(int(port), host, int(sport), sni, tls, timeout, socks=socks)
                if isinstance(took, bool) or took is None:
                    return False, None
                return True, max(1, int(round(float(took) * 1000)))
            ok, ms = self.rt.probe(int(port), timeout)
            return bool(ok), ms if ok else None
        except Exception:
            return False, None

    def _server(self, url: str):
        fn = self._server_of or _bridge().server_of
        try:
            return fn(url)
        except Exception:
            return None

    def xray(self):
        if self._xray is None:
            self._xray = _xray_path()
        return self._xray

    def _do_switch(self, run: _Run, active: Optional[str]) -> bool:
        if not run.api_port or run.front is None:
            return False
        fn = self._switch or _front().switch
        try:
            return bool(fn(self.xray(), run.api_port, active, bool(run.bridge)))
        except Exception as e:
            self.log(f"{run.cid}: api bo: {type(e).__name__}: {e}")
            return False

    def _load(self) -> Optional[dict]:
        try:
            return self.w.load()
        except Exception as e:
            self.log(f"load: {e}")
            return None

    def _edit(self, cid: str, fn: Callable[[dict, dict], Any]) -> Any:
        """Change chain `cid` as it is stored NOW and store it merged (what others stored meanwhile stays)."""
        # the pick lock first (the Watcher's order): a port / bridge chosen here never meets one another chain
        # is choosing in parallel
        pick = getattr(self.w, "_pick_lock", None) or self._lock
        lock = getattr(self.w, "_save_lock", None) or self._lock
        with pick, lock:
            base = self._load()
            if base is None:
                return None
            mine = copy.deepcopy(base)
            chain = chains_model.find(mine, cid)
            if chain is None:
                return None
            out = fn(mine, chain)
            if mine == base:
                return out
            fresh = self._load()
            merged = chains_model.merge3(base, mine, fresh if fresh is not None else base, prefer="theirs")
            try:
                self.w.save(merged)
            except Exception as e:
                self.log(f"{cid}: save: {e}")
                return out
        try:
            self.w._notify()
        except Exception:
            pass
        return out

    # ── public ──
    def has(self, cid: str) -> bool:
        return cid in self.runs

    def ids(self) -> list[str]:
        return list(self.runs)

    def running(self, cid: str) -> bool:
        run = self.runs.get(cid)
        return bool(run is not None and _alive(run.front))

    def probe_ports(self, cid: str) -> list[int]:
        """The probe ports of the active unit (the manual check of hops 2..N)."""
        run = self.runs.get(cid)
        if run is None or not run.active or run.active not in run.units:
            return []
        return list(run.units[run.active].probes)

    def stop(self, cid: str) -> None:
        with self._lock:
            run = self.runs.pop(cid, None)
        if run is None:
            return
        run.stop.set()
        with run.lock:
            for u in list(run.units.values()):
                self._stop_unit(run, u)
            run.units.clear()
            self._stop_proc(run.front, f"{cid}: front")
            run.front = None
        self.log(f"{cid}: front and units stopped")

    def stop_all(self) -> None:
        for cid in list(self.runs):
            self.stop(cid)

    @staticmethod
    def _stop_proc(proc, what: str = "") -> None:
        if proc is None:
            return
        try:
            proc.stop()
        except Exception:
            pass

    def _stop_unit(self, run: _Run, u: _Unit) -> None:
        self._stop_proc(u.proc)
        u.proc = None
        u.sig = ""

    # ── keep (from the Watcher step) ──
    def keep(self, data: dict, chain: dict, nodes: list, apps, forced: bool = False) -> None:
        cid = chain["id"]
        with self._lock:
            run = self.runs.get(cid)
            if run is None:
                run = self.runs[cid] = _Run(cid)
                run.born = self.w.clock()
        with run.lock:
            # the chain as stored NOW (under the lock of the run: a re-pick stored meanwhile is never undone)
            fresh = self._load()
            chain = chains_model.find(fresh, cid) if fresh else None
            if chain is None or not chains_failover.has_subs(chain):
                self.stop(cid)
                return
            try:
                self._keep(run, data, chain, nodes, apps)
            except Exception as e:
                run.error = f"{type(e).__name__}: {e}"
                self.log(f"{cid}: units: {run.error}")
            self._publish(run, store=True)
        if self.threads and not run.stop.is_set() and (run.thread is None or not run.thread.is_alive()):
            run.thread = threading.Thread(target=self._loop, args=(run,), daemon=True, name=f"chains-units-{cid}")
            run.thread.start()

    def _keep(self, run: _Run, data: dict, chain: dict, nodes: list, apps) -> None:
        w = self.w
        cid = run.cid
        ni = chains_model.node_index(chain)
        # 1. the public port of the chain (the front's)
        node_ports = [p for p in (chains_model._node_port(n) for n in nodes) if p]
        if not chain.get("port"):
            self._edit(cid, lambda d, c: chains_model.allocate_port(d, cid, node_ports, w.port_free))
            chain = chains_model.find(self._load() or {}, cid) or chain
        run.nodes, run.apps = nodes, apps
        n = len(chain["hops"])
        # 2. node mode: the node rides the PUBLIC bridge port (the front's); its server is the 15.7 lock
        exit_p = bridge = None
        dests: list = []
        dialled = list(enumerate(chain["hops"]))[1:]
        run.node, run.target = None, ("probe", n - 1)
        if ni:
            got = w._exit_node(data, chain, nodes)
            if isinstance(got, str):
                return self._fail(run, got)
            exit_p, bridge = got
            sid = str(chain["hops"][ni].get("ref") or "")
            conf = w.host.node_conf(sid)
            nurl = (conf or {}).get("url") if (conf or {}).get("ok") else None
            rt = _rt_pure()
            try:
                if not nurl:
                    raise rt.ChainError("звено-узел: нет данных прокси от vless2socks")
                dests = [rt.server_dest(nurl)]
            except rt.ChainError as err:
                return self._fail(run, str(err))
            proto = next((str(x.get("proto") or "") for x in nodes if str(x.get("sid") or "") == sid), "")
            run.node = (sid, int(exit_p), proto)
            srv = self._server(nurl)
            if srv:
                host, sport, sni, tls = srv
                run.target = ("server", str(host), int(sport), str(sni or ""), bool(tls),
                              bool(_bridge().socks_upstream(nurl)))
            else:
                run.target = ("probe", ni - 1)          # WireGuard / AmneziaWG: generate_204 up to the hop before
            dialled = [(i, h) for i, h in enumerate(chain["hops"]) if i >= 1 and i != ni]
        run.bridge = int(bridge or 0)
        # stable internal ports of every unit (after the public ones: they never take them)
        if self._edit(cid, lambda d, c: chains_failover.allocate_unit_ports(d, cid, node_ports, w.port_free,
                                                                            node_mode=bool(ni))):
            chain = chains_model.find(self._load() or {}, cid) or chain
        run.chain = chain
        run.port = int(chain.get("port") or 0)
        # 3. hops 2..N (the same for every unit; no auto-pick of hops 2..N here)
        urls, sockets = [], {}
        for i, hop in dialled:
            role = chains_model.role(i, n)
            if chains_model.hop_socket(hop):
                sp = chains_model.socket_port(hop, nodes)
                if sp:
                    sockets[i] = sp
                    continue
                waiting = w._start_socket_node(hop, nodes)
                if waiting:
                    return self._fail(run, f"{role}: {waiting}")
            conf = w.host.node_conf(hop.get("ref", "")) if hop.get("kind") == "proxy" else None
            url = (conf or {}).get("url") if (conf or {}).get("ok") else None
            if not url:
                return self._fail(run, f"{role}: нет в vless2socks" if conf
                                  else f"{role}: нет данных прокси от vless2socks")
            urls.append(url)
        run.build = {"urls": urls, "sockets": sockets, "exit_p": exit_p, "ni": ni, "dests": dests}
        run.error = ""
        # 4. the units
        units = chains_failover.units(chain)
        run.order = [u["id"] for u in units]
        for uid in [x for x in run.units if x not in run.order]:   # a removed sub
            self._stop_unit(run, run.units.pop(uid))
            run.health.pop(uid, None)
        pools = {}                               # every unit: the pool of ITS hop 1 (10.11.2026)
        fresh = getattr(w, "_fresh", None)
        if fresh is not None:                    # the bridges the other chains hold NOW (parallel step)
            with w._pick_lock:
                fresh(data)
        for u in units:
            try:
                pools[u["id"]] = {c["sid"]: c for c in chains_failover.bridge_pool(chain, nodes, apps, data,
                                                                                    uid=u["id"])}
            except Exception as e:
                self.log(f"{cid}: {u['id']}: pool: {type(e).__name__}: {e}")
                pools[u["id"]] = {}
        candidates = []
        for u in units:
            node = next((x for x in nodes if str(x.get("sid") or "") == u["ref"]), None)
            if node is not None:
                candidates.append((u["ref"], chains_model._node_port(node), bool(node.get("running"))))
        w._start_stopped(chain, [c for c in candidates if c[1]], nodes, apps)
        gone = run.active is not None and run.active not in run.order and run.front is not None
        if run.active not in run.order:          # the first start: the main unit; a removed active one: see below
            run.active = run.order[0] if run.order and not gone else None
        seen: set = set()
        for u in units:
            uid = u["id"]
            ur = run.units.setdefault(uid, _Unit(uid))
            h = run.health.setdefault(uid, chains_failover.UnitHealth(uid))
            ur.port, ur.bridge_port = int(u["port"]), int(u["bridge_port"])
            exclusive = _exclusive(chain, uid)              # favorites bridges are never shared (10.11.2026)
            cand = pools.get(uid, {}).get(u["ref"])
            if exclusive and u["ref"] in seen:
                cand = None                                     # an earlier unit of this chain has this bridge
            seen.add(u["ref"])
            via = int(cand["port"]) if cand and cand.get("running") and cand.get("port") else 0
            ur.ref = u["ref"]
            if not via and not h.kill:                           # its bridge left the pool / is not running
                self._killswitch(run, ur, h, "мост не в пуле, занят или не запущен" if not cand
                                 else "мост не запущен")
                continue
            if via:
                ur.via = via
                self._start_unit(run, ur, h.kill)
            if h.kill:
                self._start_repick(run, uid)
        if gone:                                 # the active unit was removed: the best one left (or block)
            self._switch_to(run, chains_failover.choose_active(None, run.health))
        # 5. the front
        if self._ensure_front(run):
            self.w._fails.pop(cid, None)
            self.w._retry_at.pop(cid, None)

    def _fail(self, run: _Run, why: str) -> None:
        run.error = why
        self.w._put(run.cid, ok=False, running=self.running(run.cid), at=self.w.now_text(), ping_ms=None, error=why)
        self.w._failed(run.cid, why)

    def _unit_sig(self, run: _Run, ur: _Unit) -> str:
        b = run.build
        uchain = self._unit_chain(run, ur)
        extra: dict = {}
        if b.get("sockets"):
            extra["socket_ports"] = dict(b["sockets"])
        if b.get("dests"):
            extra["bridge_dests"] = {b["ni"]: list(b["dests"])}
        sig = self.rt.signature(uchain, ur.via, b.get("urls") or [], exit_port=b.get("exit_p"),
                                bridge_port=ur.bridge_port if b.get("exit_p") else None,
                                node_hop=b.get("ni") or None, **extra)
        return f"{sig}:{int(bool(ur.kill))}"

    def _unit_chain(self, run: _Run, ur: _Unit) -> dict:
        """The config chain of the unit: hops 2..N of the chain, hop 1 - the unit's own bridge (only kind / ref /
        type: its pool / favorites never restart the unit)."""
        try:
            uchain = chains_failover.unit_chain(run.chain, ur.uid)
        except KeyError:
            uchain = copy.deepcopy({k: v for k, v in run.chain.items() if k not in ("subs", "unit")})
        uchain["port"] = ur.port
        uchain["bridge_port"] = ur.bridge_port
        first = uchain["hops"][0]
        uchain["hops"][0] = {k: first[k] for k in ("kind", "type") if k in first}
        uchain["hops"][0]["kind"] = "proxy"
        uchain["hops"][0]["ref"] = ur.ref
        return uchain

    def _start_unit(self, run: _Run, ur: _Unit, kill: bool) -> bool:
        """(Re)start the unit's xray when it is not running or its signature changed; `kill` - closed."""
        ur.kill = bool(kill)
        if not ur.via or not ur.port:
            return False
        sig = self._unit_sig(run, ur)
        if _alive(ur.proc) and ur.sig == sig:
            return True
        self._stop_unit(run, ur)
        b = run.build
        n = len(run.chain.get("hops") or [])
        probes = [self.rt.free_port() for _ in range(n)]
        kw: dict = {}
        if b.get("sockets"):
            kw["socket_ports"] = dict(b["sockets"])
        if b.get("dests"):
            kw["bridge_dests"] = {b["ni"]: list(b["dests"])}
        try:
            cfg = self.rt.build_chain_config(self._unit_chain(run, ur), ur.via, b.get("urls") or [], probes,
                                             exit_port=b.get("exit_p"),
                                             bridge_port=ur.bridge_port if b.get("exit_p") else None,
                                             node_hop=b.get("ni") or None, **kw)
            pnode = None
            if b.get("ni") and b.get("dests"):
                ur.probe_node = self.rt.free_port()
                pnode = (ur.probe_node, f"hop{b['ni']}", list(b["dests"]))
            else:
                ur.probe_node = 0
            cfg = _front().unit_config(cfg, kill=ur.kill, probe_node=pnode)
            proc = self.rt.ChainProcess(_front().unit_dir(run.cid, ur.uid), Path(self.w.runtime_dir()))
            proc.start(cfg)
        except Exception as e:
            ur.proc, ur.sig = None, ""
            h = run.health.get(ur.uid)
            if h is not None:
                h.error = (str(e) or type(e).__name__)[:200]
            self.log(f"{run.cid}: {ur.uid}: start: {str(e)[:200]}")
            return False
        ur.proc, ur.sig, ur.probes, ur.config = proc, sig, probes, cfg
        self.log(f"{run.cid}: {ur.uid} started via :{ur.via} on :{ur.port}"
                 + (f", bridge :{ur.bridge_port}" if b.get("exit_p") else "") + (" (killswitch)" if ur.kill else ""))
        return True

    def _sync_front(self, run: _Run, cover: dict) -> bool:
        """The running front gets the outbounds of a new unit (`api ado`) and loses those of a removed one that
        is not active (`api rmo`) - no restart, no connection breaks. False - the API failed (restart the front)."""
        h = self._handler or _front()
        bridge = bool(run.bridge)
        for uid, ports in cover.items():
            if run.front_units.get(uid) == ports:
                continue
            try:
                ok = bool(h.add_unit(self.xray(), run.api_port, uid, ports[0], ports[1], bridge=bridge,
                                     replace=uid in run.front_units))
            except Exception:
                ok = False
            if not ok:
                self.log(f"{run.cid}: api ado {uid} failed - the front restarts")
                return False
            run.front_units[uid] = ports
            self.log(f"{run.cid}: {uid} added to the front (api ado, no restart)")
        for uid in [x for x in run.front_units if x not in cover and x != run.active]:
            try:
                ok = bool(h.remove_unit(self.xray(), run.api_port, uid, bridge=bridge))
            except Exception:
                ok = False
            if not ok:
                self.log(f"{run.cid}: api rmo {uid} failed - the front restarts")
                return False
            run.front_units.pop(uid, None)
            self.log(f"{run.cid}: {uid} removed from the front (api rmo, no restart)")
        return True

    def _ensure_front(self, run: _Run) -> bool:
        """The front runs with every unit of the chain in it: restarted only when its public ports / the node's
        server changed (or it is not running); units added / removed through its API (restart if that fails)."""
        b = run.build
        cover = {uid: (u.port, u.bridge_port if run.bridge else 0) for uid, u in run.units.items()}
        sig = _front().front_signature(run.port, run.bridge or None, b.get("dests"))
        if _alive(run.front) and run.front_sig == sig and run.api_port and self._sync_front(run, cover):
            return True
        self._stop_proc(run.front)
        run.front = None
        units = [{"id": uid, "port": u.port, "bridge_port": u.bridge_port} for uid, u in run.units.items()]
        active = run.active if run.active in run.health and not run.health[run.active].kill else \
            chains_failover.choose_active(run.active, run.health)
        try:
            api = self.rt.free_port()
            cfg = _front().build_front_config(run.port, units, active, api, run.bridge or None, b.get("dests"))
            proc = self.rt.ChainProcess(_front().front_dir(run.cid), Path(self.w.runtime_dir()))
            proc.start(cfg)
        except Exception as e:
            run.error = f"фронт цепочки: {str(e)[:200]}"
            self.log(f"{run.cid}: front: {str(e)[:200]}")
            return False
        run.front, run.front_sig, run.api_port = proc, sig, api
        run.front_units = cover
        run.active = active
        self.w._ip_at.pop(run.cid, None)
        started = getattr(self.w, "boot_started", None)
        if started is not None:
            started(run.cid)
        self.log(f"{run.cid}: front on :{run.port}" + (f", bridge :{run.bridge}" if run.bridge else "")
                 + f" -> {active or 'block'}")
        if run.node and run.bridge:                     # the node's session died with the old front
            try:
                self.w._restart_exit_node(run.node[0], run.node[1])
            except Exception as e:
                self.log(f"{run.cid}: NODE_RESTART: {e}")
        return True

    # ── probes ──
    def _probe_port(self, run: _Run, ur: _Unit) -> int:
        if run.target and run.target[0] == "server":
            return ur.probe_node
        k = run.target[1] if run.target else len(ur.probes) - 1
        return ur.probes[k] if 0 <= k < len(ur.probes) else 0

    def tick(self, cid: str) -> None:
        """One round: every open unit probed end to end in parallel, the failures counted, the switch."""
        run = self.runs.get(cid)
        if run is None:
            return
        with run.lock:
            todo = [(ur.uid, self._probe_port(run, ur)) for ur in run.units.values()
                    if _alive(ur.proc) and not run.health.get(ur.uid, chains_failover.UnitHealth("")).kill]
            target = run.target
        todo = [(uid, p) for uid, p in todo if p]
        res = self._many([p for _u, p in todo], target)
        warming = self._warming(run, [uid for uid, p in todo if not res.get(p, (False, None))[0]])
        with run.lock:
            if run.stop.is_set():
                return
            for uid, port in todo:
                h = run.health.get(uid)
                ur = run.units.get(uid)
                if h is None or ur is None or h.kill:
                    continue
                ok, ms = res.get(port, (False, None))
                if uid in warming:
                    # the pool is still starting: not a failure of the path - not counted (the front leaves it)
                    h.ok, h.ms, h.error = False, None, "мост ещё стартует - проверка не засчитана"
                    if uid not in run.warm_logged:
                        run.warm_logged.add(uid)
                        self.log(f"{cid}: {uid} bridge :{ur.via} not up yet (warm-up) - probe not counted")
                    continue
                if chains_failover.record(h, ok, ms):
                    self.log(f"{cid}: {uid} failed {chains_failover.FAILS_TO_SWITCH} probes - killswitch")
                    self._killswitch(run, ur, h, "")
            self._drained(run)
            self._choose(run)
            self._node_watch(run)
            self._publish(run)

    def _warming(self, run: _Run, failed: list) -> set:
        """The units of `failed` whose failure is not counted: within warmup_s of the runner's start and their own
        bridge (hop 1, its local socket) does not answer generate_204 either - the pool is still starting. A bridge
        that answers means the failure is past it: counted as usual. After the warm-up - nothing."""
        if not failed or self.warmup_s <= 0 or run.born is None or self.w.clock() - run.born >= self.warmup_s:
            return set()
        with run.lock:
            via = {uid: run.units[uid].via for uid in failed if uid in run.units and run.units[uid].via}
        if not via:
            return set()
        res = self._many(list(via.values()), ("probe", 0))
        return {uid for uid, p in via.items() if not res.get(int(p), (False, None))[0]}

    def _many(self, ports: list, target) -> dict:
        ports = [int(p) for p in dict.fromkeys(ports) if p]
        if not ports:
            return {}
        if len(ports) == 1 or not self.threads:
            return {p: self.measure(p, target) for p in ports}
        with ThreadPoolExecutor(max_workers=min(WORKERS, len(ports))) as ex:
            return dict(zip(ports, ex.map(lambda p: self.measure(p, target), ports)))

    def _killswitch(self, run: _Run, ur: _Unit, h, why: str) -> None:
        """The unit is closed at once (its ports -> blackhole), the front leaves it, its bridge is re-picked."""
        h.kill, h.ok, h.ms = True, False, None
        h.error = why or "не отвечает - killswitch, подбирает мост"
        was_active = run.active == ur.uid
        # its own bridge answers: slow answers of the exit server / a flaky probe, not a dead path - no restart now
        drain = (was_active and bool(ur.via) and not why and DRAIN_S > 0
                 and _alive(ur.proc) and self._bridge_alive(ur))
        if was_active:
            self._choose(run)
        if drain and run.active is None:
            # no other unit to take the traffic: blocking would only cut the live connections - it stays active
            h.kill, h.fails, h.error, h.ok = False, 0, "", True     # eligible again (choose_active keeps it)
            self._switch_to(run, ur.uid)
            self.log(f"{run.cid}: {ur.uid} kept active (no other unit, its bridge answers)")
            self._publish(run, store=True)
            return
        if drain:
            # the live connections finish; new ones already go to the next unit (11.11.2026)
            ur.drain_until = self.w.clock() + DRAIN_S
            h.error = "отдыхает после сбоя проверки - текущие соединения дорабатывают"
            self.log(f"{run.cid}: {ur.uid} draining {int(DRAIN_S)} s (its bridge answers)")
            self._publish(run, store=True)
            return
        self._repair(run, ur)

    def _bridge_alive(self, ur: _Unit) -> bool:
        """The unit's own bridge (hop 1) reaches the internet: probe-1 (generate_204 through hop 1)."""
        port = ur.probes[0] if ur.probes else 0
        if not port:
            return False
        ok, _ms = self.measure(port, ("probe", 0), PROBE_S)
        return bool(ok)

    def _drained(self, run: _Run) -> None:
        """Units whose drain is over: repaired now (restart in killswitch + bridge re-pick, as a failed one)."""
        now = self.w.clock()
        for ur in list(run.units.values()):
            if ur.drain_until is not None and now >= ur.drain_until:
                self.log(f"{run.cid}: {ur.uid} drain over - repaired")
                self._repair(run, ur)

    def _repair(self, run: _Run, ur: _Unit) -> None:
        ur.drain_until = None
        if ur.via:
            self._start_unit(run, ur, True)
        else:
            self._stop_unit(run, ur)
            ur.kill = True
        run.bad.setdefault(ur.uid, {})[ur.ref] = self.w.clock()
        self._start_repick(run, ur.uid)
        self._publish(run, store=True)

    def _choose(self, run: _Run) -> None:
        new = chains_failover.choose_active(run.active, run.health)
        if new is None:                            # nothing eligible: a draining unit (its bridge answered) is better
            ur = next((u for u in run.units.values() if u.drain_until is not None and _alive(u.proc)), None)
            h = run.health.get(ur.uid) if ur is not None else None
            if ur is not None and h is not None:
                ur.drain_until = None
                h.kill, h.fails, h.error, h.ok = False, 0, "", True
                self.log(f"{run.cid}: {ur.uid} back from drain (no other unit)")
                new = ur.uid
        if new != run.active:
            self._switch_to(run, new)

    def _switch_to(self, run: _Run, new: Optional[str]) -> None:
        """The front to unit `new` (None - block): the API override, else a restart of the front; the roles are
        swapped and stored (the new active one is the main one)."""
        old = run.active
        run.active = new
        if run.front is not None and not self._do_switch(run, new):
            self.log(f"{run.cid}: api bo did not answer - the front restarts")
            run.front_sig = ""
            self._ensure_front(run)
        self.log(f"{run.cid}: switch {old or 'block'} -> {new or 'block'}")
        if new is None:
            run.error = "все единицы лежат - killswitch цепочки, узел ждёт"
            return
        run.error = ""
        if run.order and run.order[0] != new:
            self._edit(run.cid, lambda d, c: chains_failover.swap(c, new))
            stored = chains_model.find(self._load() or {}, run.cid)
            if stored is not None:
                run.chain = stored
                run.order = [u["id"] for u in chains_failover.units(stored)] or run.order
        node = run.node
        if node and node[2] in ("wireguard", "amneziawg"):
            run.node_watch = self.w.clock() + NODE_WATCH_S

    def _node_watch(self, run: _Run) -> None:
        """A WireGuard / AmneziaWG node after a switch: back by itself (its own socket answers) or restarted."""
        if run.node_watch is None or not run.node:
            return
        ok, _ms = self.measure(run.node[1], ("probe", 0), PROBE_S)
        if ok:
            run.node_watch = None
            return
        if self.w.clock() >= run.node_watch:
            run.node_watch = None
            self.log(f"{run.cid}: the node {run.node[0]} did not come back after the switch - NODE_RESTART")
            try:
                self.w._restart_exit_node(run.node[0], run.node[1])
            except Exception as e:
                self.log(f"{run.cid}: NODE_RESTART: {e}")

    # ── re-pick of a unit in killswitch ──
    def _start_repick(self, run: _Run, uid: str) -> None:
        if not self.threads or uid in run.repicking or run.stop.is_set():
            return
        run.repicking.add(uid)

        def work():
            try:
                while not run.stop.is_set():
                    if self.repick(run.cid, uid):
                        return
                    if run.stop.wait(REPICK_S):
                        return
            finally:
                run.repicking.discard(uid)
        threading.Thread(target=work, daemon=True, name=f"chains-repick-{run.cid}-{uid}").start()

    def repick(self, cid: str, uid: str) -> bool:
        """One try for a unit in killswitch: True - a working bridge was found and the end-to-end probe passed (the
        killswitch is off), or the unit is gone / not in killswitch."""
        run = self.runs.get(cid)
        if run is None:
            return True
        with run.lock:
            h, ur = run.health.get(uid), run.units.get(uid)
            if h is None or ur is None or not h.kill:
                return True
            chain, nodes, apps, target = run.chain, run.nodes, run.apps, run.target
            others = {u.ref for u in run.units.values() if u.uid != uid and not run.health[u.uid].kill}
            now = self.w.clock()
            bad = {s for s, at in (run.bad.get(uid) or {}).items() if now - at < BAD_S}
        try:
            try:
                data = self.w.load()        # the bridges of the other chains (exclusive favorites bridges)
            except Exception:
                data = None
            # the pool of THIS unit's hop 1 (10.11.2026); exclusive favorites, never Russia / Belarus
            pool = [c for c in chains_failover.bridge_pool(chain, nodes, apps, data, uid=uid)
                    if c["running"] and c["port"]]
            if _exclusive(chain, uid):
                pool = [c for c in pool if c["sid"] not in others]
        except Exception as e:
            self.log(f"{cid}: {uid}: pool: {e}")
            pool = []
        if not pool:
            with run.lock:
                h.error = "killswitch: нет живого моста в пуле"
            return False
        # a server target: the handshake through the candidate's own socket; else generate_204 through it
        cand_target = target if target and target[0] == "server" else ("probe", 0)
        res = self._many([int(c["port"]) for c in pool], cand_target)
        good = [(res.get(int(c["port"]), (False, None))[1], c) for c in pool
                if res.get(int(c["port"]), (False, None))[0]]
        if not good:
            with run.lock:
                h.error = "killswitch: ни один мост пула не отвечает"
            return False
        good.sort(key=lambda x: (x[1]["sid"] in bad, x[1]["sid"] in others, x[0] if x[0] is not None else 10 ** 9))
        for _ms, c in good[:3]:
            with run.lock:
                if run.stop.is_set() or run.units.get(uid) is not ur:
                    return True
                if ur.ref != c["sid"]:
                    sid = c["sid"]
                    excl = _exclusive(chain, uid)

                    def put(d, ch, sid=sid, excl=excl):
                        # still free in the data as stored NOW (another chain may have taken it meanwhile)
                        if excl and sid not in {x["sid"] for x in chains_failover.bridge_pool(ch, nodes, apps, d,
                                                                                               uid=uid)}:
                            return False
                        chains_failover.set_ref(ch, uid, sid)
                        return True
                    if self._edit(cid, put) is False:
                        run.bad.setdefault(uid, {})[sid] = self.w.clock()
                        continue
                    ur.ref = sid
                ur.via = int(c["port"])
                if not self._start_unit(run, ur, True):
                    continue
                port = self._probe_port(run, ur)
            ok, ms = self.measure(port, target) if port else (False, None)
            with run.lock:
                if not ok:
                    run.bad.setdefault(uid, {})[c["sid"]] = self.w.clock()
                    h.error = f"killswitch: мост {c['sid']} не довозит - подбирает дальше"
                    continue
                chains_failover.lift(h, ms)
                if not self._start_unit(run, ur, False):
                    h.kill, h.ok = True, False
                    continue
                self.log(f"{cid}: {uid}: bridge {c['sid']} works ({ms} ms) - killswitch lifted")
                self._choose(run)
                self._publish(run, store=True)
                return True
        return False

    # ── state ──
    def state(self, cid: str) -> dict:
        run = self.runs.get(cid)
        if run is None:
            return {}
        rows = []
        for uid in run.order:
            ur, h = run.units.get(uid), run.health.get(uid)
            if ur is None or h is None:
                continue
            rows.append({"id": uid, "ref": ur.ref, "main": uid == (run.order[0] if run.order else ""),
                         "active": uid == run.active, "ok": h.ok, "ms": h.ms, "kill": h.kill,
                         "error": h.error, "via": ur.via, "running": _alive(ur.proc)})
        return {"units": rows, "active": run.active}

    def _publish(self, run: _Run, store: bool = False) -> None:
        st = self.state(run.cid)
        n = len((run.chain or {}).get("hops") or []) or 1
        act = run.health.get(run.active) if run.active else None
        ok = False if act is None else None if act.ok is None and not act.kill else act.eligible()
        upd: dict = dict(units=st.get("units", []), active=st.get("active"), running=self.running(run.cid),
                         port=(run.chain or {}).get("port"))
        if run.error:
            upd.update(ok=False, ping_ms=None, error=run.error, hops=[None] * n)
        elif ok is True:
            via = run.units[run.active].via if run.active in run.units else None
            upd.update(ok=True, ping_ms=act.ms, error="", hops=[True] * n, via=via)
        elif ok is False:
            upd.update(ok=False, ping_ms=None, hops=[None] * n,
                       error=act.error if act is not None and act.error else "все единицы лежат - killswitch цепочки")
        try:
            self.w._put(run.cid, **upd)
            if store:
                self.w._store()
            else:
                self.w._changed()
        except Exception:
            pass

    def exit_ip(self, cid: str) -> None:
        """The exit IP through the front (after a front start and every EXIT_IP_EVERY s) - from the Watcher step."""
        run = self.runs.get(cid)
        if run is None or not run.port or not _alive(run.front) or not run.active:
            return
        h = run.health.get(run.active)
        if h is None or not h.eligible():
            return
        now = self.w.clock()
        if now - self.w._ip_at.get(cid, -1e18) < getattr(self.w, "exit_ip_every", 600.0):
            return
        self.w._ip_at[cid] = now
        try:
            geo = self.rt.exit_ip(int(run.port)) or {}
        except Exception:
            geo = {}
        if geo.get("ip"):
            self.w._put(cid, ip=geo.get("ip"), country=geo.get("country", ""), flag=geo.get("flag", ""))

    # ── the loop ──
    def _loop(self, run: _Run) -> None:
        while not run.stop.is_set():
            started = time.monotonic()
            try:
                self.tick(run.cid)
            except Exception as e:
                self.log(f"{run.cid}: tick: {type(e).__name__}: {e}")
            if run.stop.wait(max(0.2, self.tick_s - (time.monotonic() - started))):
                return


def _exclusive(chain: dict, uid: str) -> bool:
    """Hop 1 of unit `uid` is a favorites bridge (never shared with another unit / chain, 10.11.2026)."""
    try:
        h = chains_failover.unit_hop(chain, uid)
    except KeyError:
        return chains_model.favorites_bridge(chain)
    return chains_model.favorites_bridge({"hops": [h]}) or bool(
        chains_failover._sub(chain, uid) is not None and chains_model.hop_sets(h))


def _rt_pure():
    from vless2socks import chain_runtime
    return chain_runtime


def _alive(proc) -> bool:
    try:
        return bool(proc is not None and proc.running())
    except Exception:
        return False
