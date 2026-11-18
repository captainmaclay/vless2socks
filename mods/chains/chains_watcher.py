"""Watcher of mod "chains": keeps the chains up and checks them (MODS_CONTRACT.md "# Mod chains", Watcher).

One step (`step()`, every INTERVAL s in its own thread and at once on `wake()`):
1. settings.json "chains" + "apps" -> the chains to keep up = chains_model.needed (auto ones + the ones in a
   subgroup of an apps application with auto while the apps Watcher is on) + the ones started by hand in the
   window, minus the ones stopped by hand (until a hand start or the mod exits). A running chain not to be kept up
   (or deleted) is stopped.
2. NODE_LIST of the host. None (the host does not answer) -> nothing else changes.
3. Per chain: the stopped hop-1 nodes are started with NODE_START (once per START_GAP s per node); `via` = the
   first candidate of chains_model.hop1_candidates whose local port answers a probe (the last `via` is tried
   first); the URLs of hops 2..N come from NODE_CONF; the chain gets a port (chains_model.allocate_port, saved);
   the chain process (chain_runtime.ChainProcess) is started when it is not running or the signature (hops, via,
   port, URLs hash) changed.
4. The check: a probe through the chain port (generate_204, ms); when it answers every hop answered, else every
   probe port (one per hop) is probed to tell which hop is broken. The exit IP is asked after a (re)start and
   every EXIT_IP_EVERY s. The result goes to state.json (chains_model.save_state).
5. A failure (no live bridge1, no URL, a start error, the chain does not answer) backs off BACKOFF s (30, 60, 120,
   300) per chain; the process of a chain that did not answer is restarted after the back-off.
6. Exit-node mode (chains_model.decide_exit_mode, set by chains_model.refresh every step): the chain gets a bridge
   port (chains_model.allocate_bridge_port, saved); when NODE_LIST "chain_bridge" of the exit node is not (this
   chain, bridge port) the host is told NODE_CHAIN_BRIDGE <sid> <chain id> <port>; a stopped exit node is started
   (NODE_START, once per START_GAP s); the config is built with exit_port = the node's port. A node whose
   chain_bridge points to a chain that is deleted, stopped by hand, or no longer has it as its exit-node exit gets
   NODE_CHAIN_BRIDGE <sid> - 0. The mod exiting does not clear it (the service comes back).
   After EVERY (re)start of the chain process in exit-node mode the running exit node is restarted (NODE_RESTART
   <node port>, after it settles - NODE_LIST "transitioning"): its WireGuard UDP session to the bridge port died
   with the old chain process and the node does not come back by itself (seen live 08.11.2026). No chain restart -
   no node restart.
7. The full probe through the chain port is tried twice before it counts as failed; when the probe of the LAST hop
   (probe-N, the same way out as the chain port) answers, the chain answers: the result and the error always agree
   (never "hops all true" with "выход не отвечает").
8. check_hop(cid, index) - the manual check of one globe (a click; any thread but Tk): -1 the chain port, 0 the
   local port of the hop-1 node (via, else the running candidates), k the probe port of hop k of the running chain
   (a stopped chain: False). The result of a running chain goes to its state (no contradiction with the totals).
9. Hop auto-pick (decision of the user 08.11.2026; hop "auto" + "pool", chains_model.pool_candidates): hop 1 - when
   its proxy does not answer, the running pool proxies are probed through their local ports and the one with the
   lowest ping becomes the hop (written to "ref", saved). Hops 2..N - the chain config carries every usable pool
   candidate as an extra outbound with a probe inbound (chain_runtime candidates); when the check names that hop as
   broken, the candidates are probed and the live one with the lowest ping becomes the hop; the chain restarts at
   once (no back-off). Busy WireGuard keys and the node hop are never auto-picked.
10. On-Bridge via chains (stage 2, chains_model.is_service): the service chain of a node runs as any chain in node
   mode (node_hop 1: NODE_CHAIN_BRIDGE, NODE_START, NODE_RESTART after a chain restart). Its hop 1 pool is dynamic
   (chains_model.effective_pool: the NODE_LIST bridges, pref first, minus the excluded; the last one is stored in
   hop 1 "pool"; favorites bridges "bridge_src": "sets" - the union of the sets, computed by chains_model.refresh);
   the bridge is auto-picked by the lowest ping when it fails and at once when it left the pool (the
   flag Bridge taken off / excluded). No live bridge - the node still rides the chain bridge and waits (strict, the
   decision of the user: never direct), the error says "нет живого моста".
11. Socket hops (decision of the user 09.11.2026, chains_model.hop_socket; the clone of a service chain has its node
   as one): a RUNNING node of a socket hop 2..N goes to the config as its own socket (chain_runtime socket_ports, no
   URL, no NODE_CHAIN_BRIDGE - the node keeps its own route, e.g. its service chain, which is never touched); a
   stopped one of CHAIN_PROTOS is dialled by its URL; a stopped AmneziaWG / OpenVPN is started (NODE_START, once
   per START_GAP s) and the chain waits with "<role>: узел не запущен - запускается" and the usual back-off.
   Auto-pick of a socket hop: a running pool node is a candidate through its socket ("socket:<port>"), a stopped
   one (CHAIN_PROTOS) through its URL; the probes and the choice are as for any hop (the "socket" flag stays).
12. Fastest pick (decision of the user 09.11.2026, hop "fast", chains_model.hop_fast): every step the live
   candidates of a fast hop are measured in parallel - hop 1: the local ports of the running pool nodes and the
   current `via`; hops 2..N (after a check that passed): the probe inbound of the hop and its candidates
   (cand-*) - and the hop switches to a candidate faster by more than FAST_GAIN_PCT AND FAST_GAIN_MS, at most
   every FAST_HOLD_S per hop; a failure switches at once (auto-pick above). The pick is written only through
   _set_hop_ref (🔒 / a changed hop is left alone) and _save_data (merge). The measures go to the state
   ("cands": {"<hop index>": [{"sid", "ok", "ms"}]}).
13. Reserved hops (hop "reserve", chains_model.hop_reserve): for the chains kept up every proxy of
   chains_model.reserved_sids is reserved on the host (NODE_RESERVE <sid> <chain id>; the host stops the node
   and refuses to start it); a proxy no longer to be reserved (removed from the pool, the hop / chain changed or
   deleted, stopped by hand, reserve off) is released (NODE_RESERVE <sid> - 0). A host without the command ->
   "vless2socks старый: нет NODE_RESERVE": nothing is reserved, the chain with a reserved hop is not run. Only
   reserved proxies are used: the current one not reserved -> another reserved one of the pool, else the error.
   The chain runs PRIVATE copies: WireGuard - dialled by its URL (candidates as usual); AmneziaWG - one private
   mihomo per proxy (vless2socks.chain_awg, "socket:<port>" in xray) reaching its server through `bridge-in` of
   the chain (-> the hop before); they are started with the chain process and stopped / restarted with it; a
   private mihomo that died restarts the chain.
14. Failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C, chains_failover): a chain with "subs" is handed to the
   runner chains_units.Units after its bridge pool is synced (service chains): the front and the units, their
   probes every ~2 s and the switch live there; the plain path above is not used for it (its process is stopped -
   the front holds the public ports). Stopping the chain (by hand, not kept, deleted, the mod exits) stops the
   runner too; a chain whose last sub was removed goes back to the plain path.
15. Parallel chains (11.11.2026): step 3 runs the wanted chains in parallel (PARALLEL, at most CHAIN_WORKERS
   threads; step() returns when all are done), each on its own copy of the data (its own merge base). Every pick or
   write of a shared choice (ports, bridge / hop picks, NODE_START, NODE_CHAIN_BRIDGE, the units' stores) is made
   under _pick_lock on the data as stored NOW (_fresh); probes, process starts and node waits run outside it.
   A step waits for its chains at most STEP_WAIT_S (17.11.2026): a chain still busy goes on in its own thread and
   the next steps skip it until it ends (one chain is never kept up twice at once).
   Startup timing goes to the log: "startup: <cid> started in N s", "startup: <cid> up in N s", "startup: all N
   wanted chains up in N s" / "startup: K of N up after 300 s".
16. The main node (System TUN, build/system_tun_brief.md, 16.11.2026; chains_model.is_system_tun): the chain
   service "system_tun" is kept up (warm: its units pick / probe their bridges) whether settings "system_tun"
   "enabled" is on or off - "off" only means no TUN (chains_model.needed, 17.11.2026); its front
   listens on settings "system_tun" "port" (_sync_system_tun every step; the host makes the chain on the switch-on).
   Hop 1 is auto-picked from its pool (by default the direct set "Главный узел - прямые"; favorites sets the user
   chose for hop 1 are kept and walked instead, 17.11.2026) as any auto hop; in addition a hop-1 proxy that
   answers locally but not further (the check names bridge1) is replaced at once by the live pool proxy with the
   lowest ping (_rotate_bridge: marked bad for BAD_BRIDGE_S). The user's sets all dead (decision of the user
   17.11.2026): hop 1 rides a member of the direct set meanwhile (_fallback_via; in memory only - the ref in
   settings.json stays the user's; the state error says so), the user's sets are tried again every
   FALLBACK_RECHECK_S and taken back on the first live answer; a fallback that does not carry the node is marked bad
   and the next one is taken at once.

The runtime (vless2socks.chain_runtime), host, loaders, clock and the state store are injectable: the tests run
step() with fakes. NODE_CONF URLs are never logged.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

import chains_failover
import chains_model
import chains_texts
import chains_units
import chains_on_demand

INTERVAL = 20.0
START_GAP = 60.0
ON_DEMAND_GAP_S = chains_units.ON_DEMAND_GAP_S    # lean startup: on-demand starts of hop 1 candidates (16.11.2026)
BACKOFF = (30.0, 60.0, 120.0, 300.0)
EXIT_IP_EVERY = 600.0
SHARED_RETRY_S = 30.0                             # chains_model.shares_bridges: retry at most every 30 s (17.11.2026)
BAD_BRIDGE_S = 600.0                              # a bridge that did not carry the node: skipped for this chain
VIA_PROBE_S = 8.0                                 # a bridge's own port (5 s cut live bridges under load, 17.11.2026)
PROBE_S = 8.0
PROBE_RETRY_PAUSE_S = 1.0                         # between the tries of a failed probe
PROBE_TRIES = 3                                   # a probe: up to 3 tries in all (decision of the user 09.11.2026:
PROBE_BUDGET_S = 15.0                             # lost packets) - every try of one probe within 15 s
NODE_SETTLE_S = 15.0                              # wait for the exit node to settle (before / after NODE_RESTART)
NODE_POLL_S = 0.5
SOCKET_SCHEME = "socket:"                         # == chain_runtime.SOCKET_SCHEME: a candidate = a node's own socket
FAST_GAIN_PCT = chains_model.FAST_GAIN_PCT        # "fast": faster by more than 30 %
FAST_GAIN_MS = chains_model.FAST_GAIN_MS          # ... and by more than 100 ms
FAST_HOLD_S = chains_model.FAST_HOLD_S            # ... at most every 300 s per hop (a failure: at once)
PROBE_WORKERS = 40
FALLBACK_RECHECK_S = 120.0                        # the main node on the fallback direct set: its own sets again
                                                  # 13.11.2026: 16 -> 40 - a pool of mostly dead servers (31/35) waits the
                                                  # full probe budget each; the whole pool is measured in one round
PARALLEL = True                                   # the wanted chains of one step are kept up in parallel
CHAIN_WORKERS = 8                                 # ... by at most this many threads
STEP_WAIT_S = 60.0                                # ... a step waits for them at most this long (17.11.2026)
STARTUP_REPORT_S = 300.0                          # "startup: K of N up after 300 s" when not all are up by then


def _runtime():
    from vless2socks import chain_runtime
    return chain_runtime


def _app_hosts(apps, cid: str) -> tuple:
    """The sites of the programs of mod "Приложения" that go through chain `cid` (apps_model.probe_hosts)."""
    if not isinstance(apps, dict):
        return ()
    try:
        import apps_model
        return tuple(apps_model.probe_hosts(apps, cid))
    except Exception:
        return ()


def _apps_load() -> dict:
    import apps_model
    return apps_model.load()


def _runtime_dir() -> Path:
    import mod_host
    return mod_host.runtime_dir(chains_model.MOD_ID)


def _awg_factory(chain_dir: Path, name: str):
    """A private AmneziaWG copy of a reserved hop (vless2socks.chain_awg.PrivateAWG)."""
    from vless2socks import chain_awg
    return chain_awg.PrivateAWG(chain_dir, name)


def _now_text() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


class Watcher:
    exit_ip_every = EXIT_IP_EVERY

    def __init__(self, host, load: Callable[[], dict] = chains_model.load,
                 load_apps: Callable[[], dict] = _apps_load, rt: Any = None,
                 runtime_dir: Optional[Callable[[], Path]] = None,
                 save: Callable[[dict], Any] = chains_model.save,
                 save_state: Callable[[dict], Any] = chains_model.save_state,
                 load_state: Callable[[], dict] = chains_model.load_state,
                 notify: Callable[[str], Any] = chains_model.notify,
                 clock: Callable[[], float] = time.monotonic, now_text: Callable[[], str] = _now_text,
                 on_change: Optional[Callable[[], Any]] = None, log: Optional[Callable[[str], Any]] = None,
                 port_free: Optional[Callable[[int], bool]] = None,
                 sleep: Callable[[float], Any] = time.sleep,
                 awg_factory: Optional[Callable[[Path, str], Any]] = None,
                 units: Optional[dict] = None, parallel: Optional[bool] = None,
                 workers: Optional[int] = None,
                 system_tun_port: Optional[Callable[[], int]] = None,
                 on_demand_file: Optional[Path] = None, wall: Callable[[], float] = time.time) -> None:
        self.host = host
        self.parallel = PARALLEL if parallel is None else bool(parallel)
        self.workers = max(1, int(workers or CHAIN_WORKERS))
        self.awg_factory = awg_factory or _awg_factory
        self.sleep = sleep
        self.port_free = port_free               # chains_model.allocate_port is_free (None: really bind)
        self.load = load
        self.load_apps = load_apps
        self._rt = rt
        self.runtime_dir = runtime_dir or _runtime_dir
        self.save = save
        self.save_state = save_state
        self.notify = notify
        self.clock = clock
        self.now_text = now_text
        self.on_change = on_change
        self.log = log or (lambda msg: None)
        self._step_lock = threading.RLock()      # one step / hand start-stop at a time (they may wait on probes)
        self._lock = threading.RLock()           # the state the window reads: never held while waiting
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.procs: dict[str, Any] = {}          # chain id -> ChainProcess
        self.sigs: dict[str, str] = {}
        self.probe_ports: dict[str, list[int]] = {}
        self.via: dict[str, int] = {}
        self.started_hops: dict[str, str] = {}   # chain id -> the hops the running process was built for
        self.cand_ports: dict[str, dict] = {}     # chain id -> {hop index: [(sid, probe port), ...]} (auto-pick)
        # chain id -> {hop index: [(sid, probe port), ...]}: "Резервный узел" in parallel - the hop's own proxy first
        # (par-<k>-0), then its parallel reserve nodes (par-<k>-<j>); probed by _check for their own health
        self.par_ports: dict[str, dict] = {}
        self._par_act: dict[str, dict] = {}       # chain id -> {hop index: sid of the member carrying the level}
        self._bad_bridges: dict[str, dict] = {}   # chain id -> {bridge sid: clock} - alive, but did not carry the node
        self.manual: set[str] = set()            # started by hand: kept up although not needed
        self.held: set[str] = set()              # stopped by hand: not kept up until a hand start
        self._fails: dict[str, int] = {}
        self._retry_at: dict[str, float] = {}
        self._down_at: dict[str, float] = {}     # chain id -> clock of ok: True -> False (the downtime in the log)
        self._restart_why: dict[str, str] = {}   # chain id -> "reason=<code>: ..." of its next (re)start (the log)
        self.sig_parts: dict[str, dict] = {}     # chain id -> what its running process was built of (the log)
        self._ip_at: dict[str, float] = {}
        self._started_at: dict[str, float] = {}  # node sid -> clock of the last NODE_START
        self._bridged: dict[str, tuple] = {}     # node sid -> (chain id, bridge port, clock) of the last set
        self._cleared_at: dict[str, float] = {}  # node sid -> clock of the last clear
        self._force: set[str] = set()
        self._bases: dict = {}                   # id(data) -> (data, what was loaded): merge base of _save_data
        self._pool_left: set[str] = set()        # service chains whose bridge left the pool (repicked at once)
        # the main node on the user's own sets, all of them dead: the fallback proxy of the direct set (17.11.2026)
        self._fb_sid: dict[str, str] = {}        # chain id -> the fallback sid (memory only: the ref is not changed)
        self._fb_recheck_at: dict[str, float] = {}   # chain id -> clock of the next try of the user's own sets
        self.privates: dict[str, list] = {}       # chain id -> the private AmneziaWG copies (chain_awg.PrivateAWG)
        self._reserved: dict[str, str] = {}       # sid -> chain id: reserved on the host (confirmed this step)
        self._reserve_errs: dict[str, str] = {}   # sid -> why it is not reserved
        self._reserve_try: dict[str, tuple] = {}  # sid -> (chain id, clock, error) of the last NODE_RESERVE
        self._released_at: dict[str, float] = {}  # sid -> clock of the last release
        self._reserve_old: Optional[float] = None  # clock when the host answered UNKNOWN to NODE_RESERVE
        self._fast_at: dict[tuple, float] = {}     # (chain id, hop index) -> clock of the last switch
        self._save_lock = threading.RLock()       # one load-merge-save of "chains" at a time (the runner too)
        # chains run in parallel: every PICK / WRITE of a shared choice (ports, bridge / hop picks, NODE_START,
        # NODE_CHAIN_BRIDGE) is made under this lock on the data as stored NOW; probes and waits run outside it
        self._pick_lock = threading.RLock()
        self._copies: set[int] = set()            # ids of the chains' own data copies of a parallel step
        self._busy: dict[str, dict] = {}          # chain id -> its data copy: kept up in its thread right now
        self.step_wait = STEP_WAIT_S              # a parallel step waits for its chains at most this long
        self._store_lock = threading.Lock()       # one state.json write at a time (one tmp file)
        self._boot_at = clock()                   # startup timing (run_loop resets it): "startup: ..." log lines
        self._boot_up: dict[str, float] = {}      # chain id -> seconds to its first OK
        self._boot_started: set[str] = set()
        self._boot_want: set[str] = set()
        self._boot_done = False
        # failover sub-chains (15.8 C): `units` - keyword arguments of chains_units.Units (tests: no threads, fakes)
        # one bridge - one unit / plain hop 1 over every chain of the mod (chains_units.BridgeClaims, 17.11.2026)
        self.bridges = chains_units.BridgeClaims(clock)
        self.units = chains_units.Units(self, **(units or {}))
        self.system_tun_port = system_tun_port or chains_model.system_tun_port
        # the nodes started on demand and stopping the unused ones (chains_on_demand, 17.11.2026): the book is kept
        # in runtime/mods/chains/on_demand.json for the real mod; a run with its own runtime_dir (tests) - memory only
        # unless `on_demand_file` is given
        if on_demand_file is None and runtime_dir is None:
            try:
                on_demand_file = _runtime_dir() / chains_on_demand.FILE_NAME
            except Exception:
                on_demand_file = None
        self.on_demand = chains_on_demand.OnDemandBook(on_demand_file, wall=wall, log=lambda m: self.log(m))
        self._od_sweep_at = clock() + chains_on_demand.FIRST_SWEEP_S
        try:
            loaded = load_state()
        except Exception:
            loaded = {}
        self.chain_state: dict[str, dict] = {k: dict(v) for k, v in (loaded or {}).items() if isinstance(v, dict)}
        for st in self.chain_state.values():
            st["running"] = False                # nothing of a past run is up (kill_orphans)
        self.result = ""
        self.host_up: Optional[bool] = None
        self.nodes: Optional[list] = None

    @property
    def rt(self):
        if self._rt is None:
            self._rt = _runtime()
        return self._rt

    # ── state for the window ──
    def snapshot(self) -> dict:
        with self._lock:
            now = self.clock()
            out = {cid: dict(st) for cid, st in self.chain_state.items()}
            for cid, st in out.items():
                st["retry_in"] = max(0, int(round(self._retry_at.get(cid, 0) - now))) if st.get("error") else 0
            return {"chains": out, "result": self.result, "host": self.host_up}

    def state_of(self, cid: str) -> dict:
        with self._lock:
            return dict(self.chain_state.get(cid) or {})

    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def _put(self, cid: str, **kw) -> None:
        with self._lock:
            st = self.chain_state.setdefault(cid, {})
            moved = [f"{k}: {st.get(k)!r} -> {kw[k]!r}" for k in ("running", "ok", "error")
                     if k in kw and st.get(k) != kw[k] and (k != "error" or kw[k] or st.get(k))]
            down = ""
            if "ok" in kw and st.get("ok") != kw["ok"]:
                if st.get("ok") is True and kw["ok"] is False:
                    self._down_at[cid] = self.clock()
                elif kw["ok"] is True and cid in self._down_at:
                    sec = self.clock() - self._down_at.pop(cid)
                    down = ", downtime " + (f"{sec:.1f} s" if sec < 60 else
                                            "{} min {:02d} s".format(*divmod(int(round(sec)), 60)))
            st.update(kw)
        if kw.get("ok") is True:
            self._boot_ok(cid)
        if moved:                                       # transitions only: the log shows when and why it fell
            try:
                ms = kw.get("ping_ms")
                self.log(f"{cid}: " + "; ".join(moved) + (f" ({ms} ms)" if ms else "") + down)
            except Exception:
                pass

    def _store(self) -> None:
        with self._lock:
            data = {cid: {k: v for k, v in st.items() if k != "retry_in"} for cid, st in self.chain_state.items()}
        try:
            with self._store_lock:
                self.save_state(data)
        except Exception as e:
            self.log(f"state: {e}")
        self._changed()

    # ── startup timing (how fast the chains come up after the Watcher starts) ──
    def _boot_s(self) -> int:
        return int(round(self.clock() - self._boot_at))

    def boot_started(self, cid: str) -> None:
        """The chain's process (or front) started: logged once after the Watcher starts."""
        with self._lock:
            if cid in self._boot_started:
                return
            self._boot_started.add(cid)
        self.log(f"startup: {cid} started in {self._boot_s()} s")

    def _boot_ok(self, cid: str) -> None:
        with self._lock:
            if cid in self._boot_up:
                return
            self._boot_up[cid] = self.clock() - self._boot_at
        self.log(f"startup: {cid} up in {self._boot_s()} s")
        self._boot_report()

    def _boot_report(self) -> None:
        """Once: every wanted chain up, or how many after STARTUP_REPORT_S."""
        with self._lock:
            if self._boot_done or not self._boot_want:
                return
            up = len(self._boot_want & set(self._boot_up))
            n = len(self._boot_want)
            took = self.clock() - self._boot_at
            if up < n and took < STARTUP_REPORT_S:
                return
            self._boot_done = True
            if up == n:          # the last one's own time (a chain dropped later must not stretch it, 11.11.2026)
                took = max(self._boot_up[c] for c in self._boot_want)
        if up == n:
            self.log(f"startup: all {n} wanted chains up in {int(round(took))} s")
        else:
            self.log(f"startup: {up} of {n} up after {int(STARTUP_REPORT_S)} s")

    # ── hand start / stop / check (window, control port) ──
    def manual_start(self, cid: str) -> None:
        with self._lock:
            self.manual.add(cid)
            self.held.discard(cid)
            self._fails.pop(cid, None)
            self._retry_at.pop(cid, None)
        self.wake()

    def manual_stop(self, cid: str) -> None:
        """Stops at once (call from a thread, not Tk): the chain stays down until a hand start or the mod exits."""
        with self._lock:
            self.manual.discard(cid)
            self.held.add(cid)
        with self._step_lock:
            self._stop_chain(cid)
            self.bridges.release(cid)                  # no longer kept: its bridges are free (17.11.2026)
            self._put(cid, running=False, ok=None, error="")
            try:
                service = chains_model.is_service(chains_model.find(self.load(), cid) or {})
            except Exception:
                service = False
            # a SERVICE chain (On-Bridge of a node) keeps its node on the chain bridge: it waits, never direct
            sids = set() if service else {sid for sid, b in self._bridged.items() if b[0] == cid}
            for node in [] if service else list(self.nodes or []):
                cb = chains_model.chain_bridge_of(node)
                if cb and cb.get("chain") == cid:
                    sids.add(str(node.get("sid") or ""))
            for sid in sorted(sids):                 # the exit node no longer rides the stopped chain
                self._clear_bridge(sid, force=True)
            self._release_chain(cid)                 # its reserved proxies may start again
        self._store()

    def check(self, cid: Optional[str] = None) -> None:
        """Check now (one chain or all): the back-off is skipped, the exit IP is asked again."""
        with self._lock:
            ids = [cid] if cid else list(self.chain_state) + list(self.procs)
            for c in ids:
                self._retry_at.pop(c, None)
                self._ip_at.pop(c, None)
                self._force.add(c)
        self.wake()

    def is_running(self, cid: str) -> bool:
        proc = self.procs.get(cid)
        try:
            return bool(proc is not None and proc.running()) or self.units.running(cid)
        except Exception:
            return False

    # ── one step ──
    def _stop_chain(self, cid: str) -> None:
        self.units.stop(cid)                         # failover sub-chains: the front and the units
        self._stop_plain(cid)

    def _stop_plain(self, cid: str) -> None:
        """The chain's own xray (a chain without sub-chains) and its private copies."""
        proc = self.procs.pop(cid, None)
        self.sigs.pop(cid, None)
        self.probe_ports.pop(cid, None)
        self.started_hops.pop(cid, None)
        self.cand_ports.pop(cid, None)
        self.par_ports.pop(cid, None)
        self._restart_why.pop(cid, None)          # a reason of a restart that will not come (stopped)
        self._stop_privates(cid)
        if proc is not None:
            try:
                proc.stop()
                self.log(f"{cid}: stopped")
            except Exception as e:
                self.log(f"{cid}: stop: {e}")

    def stop_all(self) -> None:
        with self._step_lock:
            for cid in list(self.procs) + self.units.ids():
                self._stop_chain(cid)
                self.bridges.release(cid)                  # no longer kept: its bridges are free (17.11.2026)
                self._put(cid, running=False)
        self._store()

    def wanted(self, data: dict, apps: dict) -> list[str]:
        try:
            need = list(chains_model.needed(data, apps))
        except Exception as e:
            self.log(f"needed: {e}")
            need = []
        with self._lock:
            manual, held = set(self.manual), set(self.held)
        ids = [c["id"] for c in data.get("chains", [])]
        return [cid for cid in ids if (cid in need or cid in manual) and cid not in held]

    def step(self) -> str:
        """One pass; returns: error, host_down, idle, done."""
        with self._step_lock:
            try:
                data = self.load()
            except Exception as e:
                self.log(f"load: {e}")
                return "error"
            with self._lock:                               # a new step: the old bases go (not of a busy chain's copy)
                late = {id(d) for d in self._busy.values()}
            self._bases = {k: v for k, v in self._bases.items() if k in late}
            self._remember(data)                           # what this step loaded (_save_data merges over it)
            # the reserve node (18.11.2026, a service chain): its port is the member "@reserve" of other chains' levels
            try:
                self.reserve_rc = copy.deepcopy(chains_model.reserve_chain(data)) or False
            except Exception:                              # noqa: BLE001 - an older model: no reserve chain
                self.reserve_rc = None
            try:
                apps = self.load_apps()
            except Exception:
                apps = None
            keep = self.wanted(data, apps)
            ids = {c["id"] for c in data.get("chains", [])}
            nodes = self.host.node_list()
            if nodes is None:
                self.host_up = False
                self.result = "host_down"
                self._changed()
                return "host_down"
            self.host_up = True
            self.nodes = nodes
            try:                                       # the main node (System TUN): its port follows the setting
                self._sync_system_tun(data, nodes)
                keep = self.wanted(data, apps)
            except Exception as e:
                self.log(f"system_tun: {type(e).__name__}: {e}")
            try:                                       # auto names + exit-node mode (chains_model.refresh)
                if chains_model.refresh(data, nodes, apps):
                    self._save_data(data)
                    self._notify()
            except Exception as e:
                self.log(f"refresh: {e}")
            try:
                self._sync_bridges(data, nodes)
            except Exception as e:
                self.log(f"chain_bridge: {e}")
            try:
                self._sync_reserves(data, nodes, apps, keep)
            except Exception as e:
                self.log(f"reserve: {type(e).__name__}: {e}")
            for cid in list(self.procs) + self.units.ids():
                if cid not in keep and cid not in self._busy:   # a busy one: stopped by a step after it ends
                    self._stop_chain(cid)
                    self.bridges.release(cid)                  # no longer kept: its bridges are free (17.11.2026)
                    self._put(cid, running=False)
            with self._lock:
                for cid in [c for c in self.chain_state if c not in ids]:
                    del self.chain_state[cid]
            with self._lock:
                if not self._boot_done:
                    self._boot_want = set(keep)
            jobs = [cid for cid in keep if chains_model.find(data, cid) is not None]
            with self._lock:
                busy = set(self._busy)
            if busy & set(jobs):                       # still kept up by an earlier step: never twice at once
                self.log(f"step: still busy since an earlier step, skipped: {', '.join(sorted(busy & set(jobs)))}")
                jobs = [cid for cid in jobs if cid not in busy]
            if self.parallel and len(jobs) > 1:
                # one chain per thread (a slow one - probes, a node settling - no longer delays the others); each
                # works on its OWN copy of the data (its own merge base): _save_data merges it over what is stored
                own = {}
                for cid in jobs:
                    mine = copy.deepcopy(data)
                    self._remember(mine)
                    own[cid] = mine
                self._run_parallel(own, jobs, nodes, apps)
            else:
                for cid in jobs:
                    self._keep_one(data, cid, nodes, apps)
            self._boot_report()
            try:
                self._od_tick()
            except Exception as e:
                self.log(f"on-demand sweep: {type(e).__name__}: {e}")
            self.result = "done" if keep else "idle"
            self._store()
            return self.result

    def _sync_system_tun(self, data: dict, nodes: list) -> None:
        """The chain of the main node (16.11.2026): never made here (the host makes it on the switch-on - one
        writer, no twin chains); its port follows settings "system_tun" "port" and it stays first. A changed port
        changes the signature: the front restarts on the new port (and the host restarts the TUN). Hop 1 with no
        sets / on the direct set "Главный узел - прямые" follows that set (only its members; a proxy that left the
        set is replaced); hop 1 on favorites sets the user chose is left as it is (17.11.2026)."""
        if chains_model.system_tun_chain(data) is None:
            return
        _chain, changed = chains_model.ensure_system_tun_chain(data, nodes, port=self.system_tun_port(),
                                                               create=False)
        if changed:
            self.log(f"system_tun: the main node synced (port :{self.system_tun_port()})")
            self._save_data(data)
            self._notify()

    def _run_parallel(self, own: dict, jobs: list, nodes: list, apps) -> None:
        """The chains of a parallel step, one daemon thread each (at most `workers` at once). The step waits for them
        at most `step_wait` s (fix 17.11.2026: one chain hanging for minutes held every other chain - 03:29-03:40 the
        chains without units were not kept up at all); a chain still busy then goes on alone and the next steps skip
        it until it ends (never two of one chain at once). stop() ends the wait at once."""
        gate = threading.BoundedSemaphore(min(self.workers, len(jobs)))
        done = {cid: threading.Event() for cid in jobs}
        with self._lock:
            self._busy.update(own)
            self._copies = {id(d) for d in self._busy.values()}

        def run(cid: str) -> None:
            try:
                with gate:
                    if not self._stop.is_set():
                        self._keep_one(own[cid], cid, nodes, apps)
            finally:
                with self._lock:
                    self._busy.pop(cid, None)
                    held = cid in self.held
                if self._stop.is_set() or held:
                    self._stop_chain(cid)              # stopped (all / by hand) while it was being kept up
                    self.bridges.release(cid)                  # no longer kept: its bridges are free (17.11.2026)
                done[cid].set()
        for cid in jobs:
            threading.Thread(target=run, args=(cid,), daemon=True, name=f"chains-keep-{cid}").start()
        end = time.monotonic() + float(self.step_wait)
        for cid in jobs:
            while not done[cid].is_set() and not self._stop.is_set() and time.monotonic() < end:
                done[cid].wait(min(0.2, max(0.0, end - time.monotonic())))
        late = [cid for cid in jobs if not done[cid].is_set()]
        with self._lock:                               # the copies of the chains still busy stay "copies"
            self._copies = {id(d) for d in self._busy.values()}
        if late and not self._stop.is_set():
            self.log(f"step: not done in {int(self.step_wait)} s, left running alone: {', '.join(late)}")

    def _keep_one(self, data: dict, cid: str, nodes: list, apps) -> None:
        chain = chains_model.find(data, cid)
        if chain is None:
            return
        try:
            self._keep_up(data, chain, nodes, apps)
        except Exception as e:                         # one chain never stops the others
            self.log(f"{cid}: {type(e).__name__}: {e}")
            self._failed(cid, str(e) or type(e).__name__)

    def _fresh(self, data: dict) -> dict:
        """A chain's own copy of a parallel step catches up with the store (see _sync_data); the shared data of a
        sequential step is current already (every change of this step went through it)."""
        if id(data) in self._copies:
            self._sync_data(data)
        return data

    def _sync_data(self, data: dict) -> dict:
        """`data` (this chain's copy) catches up with what is stored NOW (the picks of the other chains) - our
        unsaved change stays (merge3). Call under _pick_lock before a pick that must see the others."""
        with self._save_lock:
            entry = self._bases.get(id(data))
            base = entry[1] if entry is not None and entry[0] is data else None
            try:
                fresh = self.load()
            except Exception as e:
                self.log(f"load: {e}")
                return data
            merged = chains_model.merge3(base, data, fresh, prefer="theirs") if base is not None else fresh
            data.clear()
            data.update(copy.deepcopy(merged))
            self._bases[id(data)] = (data, copy.deepcopy(fresh))   # the stored one: our change is still ours
        return data

    @staticmethod
    def _hops_key(chain: dict) -> str:
        return json.dumps([chain.get("hops") or [], chains_model.node_index(chain)], sort_keys=True,
                          ensure_ascii=False)

    def _drop_stale(self, cid: str, chain: dict) -> None:
        """The chain cannot be (re)started now (no live bridge1, the exit node or a URL missing): a process built
        for OTHER hops is stopped - it routed the chain port to the old exit (live 08.11.2026: bridge1 and the exit
        were replaced, the new bridge1 was dead, :1901 kept going to the old exit node and never answered). A
        process of the same hops stays (its via may come back)."""
        if self.is_running(cid) and self.started_hops.get(cid) not in (None, self._hops_key(chain)):
            self.log(f"{cid}: the hops changed and the chain cannot start - the old process is stopped")
            self._stop_chain(cid)

    def _keep_up(self, data: dict, chain: dict, nodes: list, apps) -> None:
        cid = chain["id"]
        with self._lock:
            forced = cid in self._force
            self._force.discard(cid)
        service = chains_model.is_service(chain)
        left = False
        if service:                                    # On-Bridge of a node: the bridge pool follows NODE_LIST
            with self._pick_lock:
                chain = self._sync_pool(self._fresh(data), chains_model.find(data, cid) or chain, nodes)
        if chains_failover.runs_front(chain) and not chains_failover.has_openvpn(chain, nodes):
            # failover sub-chains (15.8 C): the front and the units; never for OpenVPN (10.11.2026); "Главный ∥ мост"
            # of a chain without subs - the front with its main unit alone (chains_failover.solo_front, 18.11.2026)
            self._stop_plain(cid)                      # the public ports go to the front
            if forced or self.clock() >= self._retry_at.get(cid, 0.0):
                self.units.keep(data, chain, nodes, apps, forced)
            self.units.exit_ip(cid)
            return
        if self.units.has(cid):                        # the last sub-chain was removed: the plain chain again
            self.units.stop(cid)
        candidates = list(chains_model.hop1_candidates(chain, nodes, apps) or [])
        if service and chain["hops"][0].get("ref") not in self._pool(chain, nodes):
            candidates, left = [], True                # the bridge left the pool: not used, not started, repick now
        with self._pick_lock:                          # the bridges the other chains hold NOW
            chain = chains_model.find(self._fresh(data), cid) or chain
            taken = chains_model.bridge_taken(data, chain, str(chain["hops"][0].get("ref") or ""), nodes)
            # one bridge - one unit / plain hop 1 over every chain the mod keeps up (BridgeClaims, 17.11.2026); a
            # manual hop 1 claims it too (others never take it) and rides it whatever happens
            busy = "" if taken else self._claim_hop1(chain)
        if taken or busy:                              # a favorites bridge held by a chain that outranks this one
            candidates, left = [], True                # (decision of the user 10.11.2026): repick a free one now
        self._start_stopped(chain, candidates, nodes, apps)
        now = self.clock()
        first_left = left and cid not in self._pool_left        # once: not again on every step while it waits
        if left:
            self._pool_left.add(cid)
        else:
            self._pool_left.discard(cid)
        if not forced and not first_left and now < self._retry_at.get(cid, 0.0):
            self._put(cid, running=self.is_running(cid))
            return
        if not chain.get("port"):
            node_ports = [p for p in (_port(n) for n in nodes) if p]
            with self._pick_lock:                      # never the port another chain just took
                self._fresh(data)
                chains_model.allocate_port(data, cid, node_ports, self.port_free)
                self._save_data(data)
            self._notify()
            chain = chains_model.find(data, cid) or chain
        # the main node on the user's own sets (17.11.2026): while on the fallback direct set its own sets are tried
        # again only every FALLBACK_RECHECK_S
        own_sets = chains_model.is_system_tun(chain) and bool(chains_model.main_hop1_user_sets(data, chain))
        if not own_sets:
            self._fallback_off(cid)
        hold = own_sets and cid in self._fb_sid and now < self._fb_recheck_at.get(cid, 0.0)
        on_fb = False
        via = None if hold else self._pick_via(cid, [c for c in candidates if c[2]])
        blocked = chains_model.geo_blocked_hops(chain, nodes, apps)
        for i, why in blocked:                         # SystemProfile chain through a Russian / Belarusian IP
            h = chain["hops"][i]
            if i == 0 and chains_model.hop_auto(h):
                continue                               # hop 1 auto: repicked below from the allowed pool
            if i >= 1 and chains_model.hop_auto(h) and self._geo_repick(data, chain, i, nodes, apps):
                chain = chains_model.find(data, cid) or chain
                continue
            role = chains_model.role(i, len(chain["hops"]))
            if self.is_running(cid):
                self.log(f"{cid}: {role} - {why}: the chain is stopped")
            self._stop_chain(cid)
            self._put(cid, ok=False, running=False, at=self.now_text(), ping_ms=None)
            self._failed(cid, f"{role}: {why}")
            return
        if via and blocked and blocked[0][0] == 0:
            via = None                                 # the current bridge is forbidden: take an allowed one
        if not via and chains_model.hop_auto((chain.get("hops") or [{}])[0]):
            if not hold:
                via = self._repick_hop1(data, chain, nodes, apps)
                chain = chains_model.find(data, cid) or chain
                if not via:                            # lean startup: the rest of the pool is not kept up
                    self._start_on_demand(data, chain, nodes, apps)
            if not via and own_sets:                   # the whole own pool is dead: the direct set, in memory only
                via = self._fallback_via(data, chain, nodes, apps)
                on_fb = bool(via)
                if on_fb and not hold:
                    self._fb_recheck_at[cid] = self.clock() + FALLBACK_RECHECK_S
        if via and not on_fb and cid in self._fb_sid:
            self.log(f"{cid}: hop 1 back on the user's own sets (the fallback {self._fb_sid[cid]} is left)")
            self._fallback_off(cid)
        if not via:
            self._put(cid, ok=False, hops=[False] + [None] * (len(chain["hops"]) - 1), via=None,
                      running=self.is_running(cid), at=self.now_text(), ping_ms=None)
            dead = [p for _s, p, r in candidates if r]
            self._drop_stale(cid, chain)
            if blocked and blocked[0][0] == 0 and self.is_running(cid):
                self.log(f"{cid}: bridge1 - {blocked[0][1]}, no allowed bridge: the chain is stopped")
                self._stop_chain(cid)                  # never on through a forbidden bridge
            if (taken or busy) and self.is_running(cid):
                self.log(f"{cid}: bridge1 - {taken or busy}, no free bridge: the chain is stopped"
                         + ("; reason=bridge_taken" if busy else ""))
                self._stop_chain(cid)                  # a bridge is never shared
            self._put(cid, running=self.is_running(cid))
            all_busy = self._all_busy(data, chain, nodes, apps)
            geo = (f"bridge1: {blocked[0][1]} - нет разрешённого живого моста"
                   if blocked and blocked[0][0] == 0 else
                   f"bridge1: {taken} - нет свободного живого моста из наборов избранного" if taken else
                   f"bridge1: {busy} - {chains_units.ALL_BUSY}" if busy and all_busy else
                   f"bridge1: {busy} - нет свободного живого моста" if busy else
                   f"bridge1: {chains_units.ALL_BUSY}" if all_busy else "")
            if service:                                # strict: the node waits on the chain bridge, never direct
                why = geo or self._no_bridge(chain, nodes, apps, dead, left)
                got = self._exit_node(data, chain, nodes, start=False)
                if isinstance(got, str):
                    why += f"; {got}"
                # the On-Bridge of a WireGuard node (WorkProxy :1030): no long backoff - the next live bridge soon
                self._failed(cid, why, SHARED_RETRY_S if chains_model.shares_bridges(chain, nodes) else None)
                return
            self._failed(cid, geo or chains_model.hop1_problem(chain, nodes, apps, dead))
            return
        if chains_model.hop_fast(chain["hops"][0]) and not on_fb:   # fastest pick of hop 1 (09.11.2026)
            via = self._fast_hop1(data, chain, nodes, apps, via)
            chain = chains_model.find(data, cid) or chain
        why = self._reserve_gate(data, chain, nodes, apps)
        chain = chains_model.find(data, cid) or chain
        if why:                                        # a reserved hop cannot run: not on a key held by a node
            if self.is_running(cid):
                self.log(f"{cid}: {why}: the chain is stopped")
            self._stop_chain(cid)
            self._put(cid, ok=False, via=via, running=False, at=self.now_text(), ping_ms=None, reserved=[])
            self._failed(cid, why)
            return
        exit_p = bridge = None
        ni = 0
        bridge_dests: dict = {}                        # hop index -> [(host, port)] its bridge port may reach
        dialled = list(enumerate(chain["hops"]))[1:]
        if chains_model.node_index(chain):
            got = self._exit_node(data, chain, nodes)
            if isinstance(got, str):
                self._drop_stale(cid, chain)
                self._put(cid, ok=False, via=via, running=self.is_running(cid), at=self.now_text(), ping_ms=None)
                self._failed(cid, got)
                return
            exit_p, bridge = got
            chain = chains_model.find(data, cid) or chain
            ni = chains_model.node_index(chain)
            dialled = [(i, h) for i, h in enumerate(chain["hops"]) if i >= 1 and i != ni]   # the node hop: its socket
            # bridge-in is open only to the node's own server (SYSTEM_PROFILE_SPEC.md 15.7): its address from its link
            nconf = self.host.node_conf(str(chain["hops"][ni].get("ref") or ""))
            nurl = (nconf or {}).get("url") if (nconf or {}).get("ok") else None
            rt = _runtime()                            # pure helpers of the real runtime (not the process API)
            try:
                if not nurl:
                    raise rt.ChainError("звено-узел: нет данных прокси от vless2socks")
                bridge_dests = {ni: [rt.server_dest(nurl)]}
                # WireGuard split tunnel node: what is outside AllowedIPs leaves through this bridge too, with the
                # bridge's IP (decision of the user 17.11.2026, WorkProxy :1030) - the bridge port carries it all
                if rt.split_tunnel_url(nurl):
                    bridge_dests[ni].append(rt.ANY_DEST)
                # "Главный ∥ мост" (parallel_main): the probe of the bridge path (generate_204) is let through too
                if chains_model.parallel_main(chain):
                    bridge_dests[ni] += [d for d in [chains_units.par_probe_dest()] if d not in bridge_dests[ni]]
                # more servers of the node (its duplicate VPS): vless2socks.dup_vps_model, another module - missing
                # or failing - skipped (chains_units.bridge_extra_dests: [(host, port)], "host:port" accepted)
                try:
                    from vless2socks import dup_vps_model
                    extra = chains_units._norm_dests(dup_vps_model.bridge_extra_dests(chain))
                    bridge_dests[ni] += [d for d in extra if d not in bridge_dests[ni]]
                except ImportError:
                    pass
                except Exception as e:                 # noqa: BLE001 - never costs the chain itself
                    self.log(f"{cid}: dup_vps_model.bridge_extra_dests: {type(e).__name__}: {e}")
            except rt.ChainError as err:
                self._drop_stale(cid, chain)
                self._put(cid, ok=False, via=via, running=self.is_running(cid), at=self.now_text(), ping_ms=None)
                self._failed(cid, str(err))
                return
        urls = []
        socket_ports: dict = {}
        private_cur: dict = {}                         # hop index -> (sid, url): a reserved AmneziaWG hop itself
        for i, hop in dialled:
            if chains_model.hop_reserve(hop) and _proto(nodes, hop.get("ref")) == "amneziawg":
                conf = self.host.node_conf(hop.get("ref", ""))
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if not url:
                    role = chains_model.role(i, len(chain["hops"]))
                    self._drop_stale(cid, chain)
                    self._put(cid, ok=False, via=via, running=self.is_running(cid), at=self.now_text(),
                              ping_ms=None)
                    self._failed(cid, f"{role}: нет в vless2socks" if conf
                                 else f"{role}: нет данных прокси от vless2socks")
                    return
                private_cur[i] = (str(hop.get("ref") or ""), url)   # its private mihomo: a socket hop at start
                continue
            if chains_model.hop_socket(hop):           # through the node's own socket (09.11.2026)
                sp = chains_model.socket_port(hop, nodes)
                if sp:                                 # the node runs: its socket, no URL
                    socket_ports[i] = sp
                    continue
                waiting = self._start_socket_node(hop, nodes)
                if waiting:                            # its own process (AmneziaWG, OpenVPN): only through it
                    role = chains_model.role(i, len(chain["hops"]))
                    self._drop_stale(cid, chain)
                    self._put(cid, ok=False, via=via, running=self.is_running(cid), at=self.now_text(),
                              ping_ms=None)
                    self._failed(cid, f"{role}: {waiting}")
                    return
                # a stopped proxy of CHAIN_PROTOS: dialled by the chain through the previous hop as usual
            conf = self.host.node_conf(hop.get("ref", "")) if hop.get("kind") == "proxy" else None
            url = (conf or {}).get("url") if (conf or {}).get("ok") else None
            if not url:
                role = chains_model.role(i, len(chain["hops"]))
                self._drop_stale(cid, chain)
                self._put(cid, ok=False, via=via, running=self.is_running(cid), at=self.now_text(), ping_ms=None)
                self._failed(cid, f"{role}: нет в vless2socks" if conf else f"{role}: нет данных прокси от vless2socks")
                return
            urls.append(url)
        cands = self._auto_candidates(chain, nodes, apps, ni, data)
        cand_urls = [u for items in cands.values() for _sid, u in items]
        par = self.parallel_members(chain, nodes, apps, ni, socket_ports, private_cur)
        # private AmneziaWG copies of reserved hops: the hop itself and its AmneziaWG candidates
        private_cand = {(i, j) for i, items in cands.items() if chains_model.hop_reserve(chain["hops"][i])
                        for j, (sid, _u) in enumerate(items) if _proto(nodes, sid) == "amneziawg"}
        extra = {"socket_ports": dict(socket_ports)} if socket_ports else {}   # only when used (older runtimes)
        if private_cur:
            extra["private"] = [f"{i}:{u}" for i, (_s, u) in sorted(private_cur.items())]
        if bridge_dests:                               # the node hop's server: a changed link restarts the chain
            extra["bridge_dests"] = dict(bridge_dests)
        if par:                                        # "Резервный узел" in parallel: a member added / gone restarts
            extra["parallel_urls"] = [f"{i}:{sid}:{u}" for i, items in sorted(par.items()) for sid, u in items]
        sig = self.rt.signature(chain, via, urls, exit_port=exit_p, bridge_port=bridge, node_hop=ni or None,
                                candidate_urls=cand_urls, **extra)
        restarted = False
        if self._privates_dead(cid):                  # a private mihomo died: the chain starts again with it
            self.log(f"{cid}: a private AmneziaWG copy exited - restart; reason=proc_exit")
            self._restart_why[cid] = "reason=proc_exit: a private AmneziaWG copy exited"
            self.sigs.pop(cid, None)
        if not self.is_running(cid) or self.sigs.get(cid) != sig:
            parts = self._plain_parts(chain, via, urls, exit_p, bridge, ni, cand_urls, extra)
            why = self._restart_why.pop(cid, "")
            old = self.procs.get(cid)
            if why:
                pass
            elif old is None:
                why = "reason=start: no process was running (first start / stopped before)"
            elif not _alive(old):
                code = chains_units._exit_code(old)
                why = f"reason=proc_exit: the chain xray exited (code {code})"
            else:
                why = f"reason=sig_changed: {chains_units._diff(self.sig_parts.get(cid) or {}, parts)}"
            self._stop_chain(cid)
            probe_ports = [self.rt.free_port() for _ in chain["hops"]]
            cand_ports = {i: [(sid, self.rt.free_port()) for sid, _u in items] for i, items in cands.items()}
            run_sockets = dict(socket_ports)
            launch: list = []                          # (hop index, name, url, port) of the private copies
            for i, (sid, url) in sorted(private_cur.items()):
                port = self.rt.free_port()
                run_sockets[i] = port
                launch.append((i, f"{i + 1}-0", url, port, True))
            run_cands = {}
            for i, items in cands.items():
                row = []
                for j, (sid, url) in enumerate(items):
                    port = cand_ports[i][j][1]
                    if (i, j) in private_cand:
                        mport = self.rt.free_port()
                        launch.append((i, f"{i + 1}-{j + 1}", url, mport, False))
                        url = f"{SOCKET_SCHEME}{mport}"
                    row.append((url, port))
                run_cands[i] = row
            rbridges: dict = {}
            for i in sorted({x[0] for x in launch}):
                if not ni and not rbridges and len({x[0] for x in launch}) == 1:
                    with self._pick_lock:
                        self._fresh(data)
                        before = (chains_model.find(data, cid) or chain).get("bridge_port")
                        rbridges[i] = chains_model.allocate_bridge_port(data, cid, self.port_free)
                        if rbridges[i] != before:
                            self._save_data(data)
                    chain = chains_model.find(data, cid) or chain
                else:
                    rbridges[i] = self.rt.free_port()
            kw = {k: v for k, v in extra.items() if k not in ("private", "parallel_urls")}
            run_par: dict = {}
            par_ports: dict = {}
            for i, items in sorted(par.items()):
                p0 = self.rt.free_port()
                members = [(sid, url, self.rt.free_port()) for sid, url in items]
                run_par[i] = {"probe": p0, "members": [(url, pp) for _s, url, pp in members]}
                par_ports[i] = [(str(chain["hops"][i].get("ref") or ""), p0)] + [(sid, pp) for sid, _u, pp in members]
            if run_par:
                kw["parallel"] = run_par
            if run_sockets:
                kw["socket_ports"] = run_sockets
            if rbridges:
                kw["reserve_bridges"] = rbridges
                # the private AmneziaWG copies reach only their own servers through their bridge port (15.7)
                rdests = {i: list(v) for i, v in (kw.get("bridge_dests") or {}).items()}
                try:
                    for item in launch:                # (hop index, name, url, port, current)
                        rdests.setdefault(item[0], []).append(_runtime().server_dest(item[2]))
                except _runtime().ChainError as err:
                    self._put(cid, ok=False, via=via, running=False, at=self.now_text(), ping_ms=None)
                    self._failed(cid, str(err))
                    return
                kw["bridge_dests"] = rdests
            try:
                config = self.rt.build_chain_config(
                    chain, via, urls, probe_ports, exit_port=exit_p, bridge_port=bridge, node_hop=ni or None,
                    candidates=run_cands or None, **kw)
                proc = self.rt.ChainProcess(cid, Path(self.runtime_dir()))
                proc.start(config)
            except Exception as e:
                self._put(cid, ok=False, via=via, running=False, at=self.now_text(), ping_ms=None)
                self._failed(cid, str(e) or type(e).__name__)
                return
            self.procs[cid], self.sigs[cid], self.probe_ports[cid] = proc, sig, probe_ports
            self.sig_parts[cid] = parts
            self.started_hops[cid] = self._hops_key(chain)
            self.cand_ports[cid] = cand_ports
            self.par_ports[cid] = par_ports
            self.via[cid] = via
            if launch:
                why = self._start_privates(cid, launch, rbridges, len(chain["hops"]))
                if why:
                    self._stop_chain(cid)
                    self._put(cid, ok=False, via=via, running=False, at=self.now_text(), ping_ms=None)
                    self._failed(cid, why)
                    return
            restarted = True
            self._ip_at.pop(cid, None)
            self.boot_started(cid)
            self.log(f"{cid}: started via :{via} on :{chain['port']}"
                     + (f", node hop {ni + 1} :{exit_p}, bridge :{bridge}" if exit_p else "")
                     + "".join(f", socket hop {i + 1} :{p}" for i, p in sorted(socket_ports.items()))
                     + (f", private AmneziaWG: {len(launch)}" if launch else "") + f"; {why}")
            if exit_p:                                  # its WireGuard session died with the old chain process
                self._restart_exit_node(str(chain["hops"][ni].get("ref") or ""), int(exit_p),
                                        why=f"the chain restarted ({why})", cid=cid)
        self._put(cid, reserved=sorted(s for s, c in self._reserved.items() if c == cid))
        self._check(cid, chain, via, restarted, hosts=_app_hosts(apps, cid))
        self._probe_parallel(cid)

    # ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
    def parallel_members(self, chain: dict, nodes: list, apps, ni: int, socket_ports: Optional[dict] = None,
                         private: Optional[dict] = None, hop1: bool = True, first_only: bool = False) -> dict:
        """{hop index: [(sid, url | "socket:<port>"), ...]} - the parallel reserve nodes the chain runs now
        (chains_model.hop_parallel of every hop chains_model.parallel_problem allows - any hop of the row, 18.11.2026;
        nothing with settings "parallel_nodes" off): hop 1 (a proxy / an app group; `hop1` False - not even it) - a
        RUNNING node through its socket (a stopped one is started and joins the next start; a bridge another chain
        holds is left out); hops 2..N - the URL (NODE_CONF) of a VLESS / WireGuard / SOCKS5 proxy dialled through the
        level before, and next to the node hop / a socket / reserved hop (chains_model.own_process_member) a node of
        its own process through its socket (started when stopped). The node hop, a socket hop, a reserved hop keep
        their own outbound as member 0. A member without a socket / URL now is left out (the level runs with the
        rest). `socket_ports` / `private` / `ni` - kept for the callers (no longer exclude a hop). `first_only` -
        hop 1 alone (chains_units: every failover unit's OWN list, called with chains_failover.unit_chain)."""
        out: dict = {}
        hops = chain.get("hops") or []
        by_sid = {str(n.get("sid") or ""): n for n in nodes or []}
        cid = str(chain.get("id") or "")
        # the card "Резервный узел" (18.11.2026): a level without its own list takes the global pool's reserves when
        # settings "reserve_pool" "default_all" is on (chains_model.pool_levels; {} - off)
        rsv = self.__dict__.get("reserve_rc")           # the reserve chain of this step (False - none, None - unknown)
        try:
            levels = chains_model.pool_levels(chain, nodes, apps, rsv=rsv)
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: reserve pool: {type(e).__name__}: {e}")
            levels = {}
        for i, h in enumerate(hops):
            sids = chains_model.hop_parallel(h) or list(levels.get(i) or [])
            if not sids or (i == 0 and not hop1) or (i > 0 and first_only):
                continue
            if chains_model.parallel_problem(chain, i):
                continue
            items = []
            for sid in sids:
                if h.get("kind") == "proxy" and sid == str(h.get("ref") or ""):
                    continue
                if sid == chains_model.RESERVE_ID:
                    # "@reserve" (18.11.2026): the chain "Резервный узел" through its local SOCKS port (no dialerProxy -
                    # it is a path of its own, any level); never its own reserve / a cycle through the main node; no
                    # port yet - left out; the reserve chain down - the port does not answer, the member is dead
                    port = int((rsv or {}).get("port") or 0) if isinstance(rsv, dict) else 0
                    if port and not chains_model.reserve_member_problem(chain, rsv):
                        items.append((sid, f"{SOCKET_SCHEME}{port}"))
                    continue
                node = by_sid.get(sid)
                own_proc = node is not None and str(node.get("proto") or "") not in chains_model.CHAIN_PROTOS
                if i == 0 or (own_proc and chains_model.own_process_member(chain, i)):
                    port = _port(node) if node else 0
                    if not port:
                        continue
                    if i == 0 and self._hop1_claims(chain):
                        holder = self.bridges.holder(sid)
                        if holder is not None and holder.cid != cid:
                            continue                   # a bridge is never shared (BridgeClaims, 17.11.2026)
                    if node.get("running"):
                        items.append((sid, f"{SOCKET_SCHEME}{int(port)}"))
                    else:
                        self._start_stopped(chain, [(sid, int(port), False)], nodes, apps)
                    continue
                if own_proc:
                    continue
                conf = self.host.node_conf(sid)
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if url:
                    items.append((sid, url))
            if items:
                out[i] = items
        return out

    def _probe_parallel(self, cid: str, ports: Optional[dict] = None) -> None:
        """The health of every member of the parallel levels (its own probe inbound par-<k>-<j>): STATE "par" -
        {"<hop index>": [{"sid", "ok", "ms", "main"}]} (main - the hop's own proxy). No levels - the key goes."""
        ports = self.par_ports.get(cid) if ports is None else ports
        if not ports:
            with self._lock:
                st = self.chain_state.get(cid)
                if st is not None:
                    st.pop("par", None)
            self.__dict__.setdefault("_par_act", {}).pop(cid, None)
            return
        flat = [p for items in ports.values() for _s, p in items]
        try:
            res = self._probe_many(flat)
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: parallel probe: {type(e).__name__}: {e}")
            return
        out = {}
        acts = {}
        for i, items in sorted(ports.items()):
            rows = []
            for j, (sid, p) in enumerate(items):
                ok, ms = res.get(int(p), (False, None))
                rows.append({"sid": sid, "ok": bool(ok), "ms": ms if ok else None, "main": j == 0})
            # priority failover (18.11.2026): the member that carries the level now - the first one alive, as the
            # chain's xray ladder (chain_runtime._add_levels); "active" on that row only
            act = chains_model.par_active(rows)
            acts[str(i)] = rows[act]["sid"] if rows else ""
            for j, r in enumerate(rows):
                r["active"] = j == act
            out[str(i)] = rows
        known = self.__dict__.setdefault("_par_act", {})
        prev = known.get(cid)
        known[cid] = acts
        if prev is not None and prev != acts:
            moved = ", ".join(f"hop {int(i) + 1}: {prev.get(i) or '-'} -> {a or '-'}" for i, a in acts.items()
                              if prev.get(i) != a)
            if moved:                                  # the path changed: the exit IP / country is asked again
                self.log(f"{cid}: reserve node level: {moved}")
                with self._lock:
                    self._ip_at.pop(cid, None)
        self._put(cid, par=out)

    @staticmethod
    def _plain_parts(chain: dict, via, urls: list, exit_p, bridge, ni, cand_urls: list, extra: dict) -> dict:
        """What the chain process is built of, readable (chains_units._diff names the changed ones)."""
        import hashlib

        def h(items) -> str:
            return hashlib.sha256("\n".join(map(str, items or [])).encode("utf-8")).hexdigest()[:8]
        out: dict = {}
        for i, hop in enumerate(chain.get("hops") or []):
            out[f"hop {i + 1}"] = {str(k): json.dumps(v, sort_keys=True, ensure_ascii=False)
                                   for k, v in (hop or {}).items()}
        out.update({"via": via, "port": chain.get("port") or 0, "hop URLs": h(urls), "exit node port": exit_p or 0,
                    "bridge": bridge or 0, "node hop": ni or 0, "candidates": h(cand_urls),
                    "socket hops": str(sorted((extra.get("socket_ports") or {}).items())),
                    "node server": str(extra.get("bridge_dests") or ""), "private": h(extra.get("private")),
                    "parallel": h(extra.get("parallel_urls"))})
        return out

    def _start_socket_node(self, hop: dict, nodes: list) -> str:
        """A socket hop whose node is stopped: a proxy of CHAIN_PROTOS is dialled by the chain ("" - go on with its
        URL); a node of its own process (AmneziaWG, OpenVPN) is usable only through its socket - it is started
        (NODE_START, once per START_GAP s) and the text of the wait is returned."""
        sid = str(hop.get("ref") or "")
        node = next((x for x in nodes if str(x.get("sid") or "") == sid), None)
        if node is None or str(node.get("proto") or "") in chains_model.CHAIN_PROTOS:
            return ""
        port = _port(node)
        if not port:
            return "у узла нет порта"
        if not node.get("transitioning"):
            now = self.clock()
            with self._pick_lock:
                last = self._started_at.get(sid)
                go = last is None or now - last >= START_GAP
                if go:
                    self._started_at[sid] = now
            if go:
                try:
                    self.host.node_start(int(port))
                    self.log(f"NODE_START {sid} :{port} (socket hop)")
                except Exception as e:
                    self.log(f"NODE_START {sid}: {e}")
        return "узел не запущен - запускается"

    # ── hop auto-pick ──
    def _auto_candidates(self, chain: dict, nodes: list, apps, ni: int, data: Optional[dict] = None) -> dict:
        """{hop index: [(sid, url), ...]} - the usable pool candidates of every auto hop 2..N (not the node hop, not
        the proxy the hop has now), with their URLs from NODE_CONF (a proxy without one is skipped). A socket hop:
        a running candidate is its own socket ("socket:<port>", chain_runtime.socket_url - no NODE_CONF), a stopped
        one (CHAIN_PROTOS only, chains_model.pool_candidates) its URL. A reserved hop: only the proxies reserved for
        this chain on the host, by their URLs (an AmneziaWG one becomes a private mihomo at start)."""
        out: dict = {}
        cid = str(chain.get("id") or "")
        for i, h in enumerate(chain.get("hops") or []):
            if i == 0 or i == ni or not chains_model.hop_auto(h):
                continue
            items = []
            sock = chains_model.hop_socket(h)
            reserve = chains_model.hop_reserve(h)
            for c in chains_model.pool_candidates(chain, i, nodes=nodes, apps_data=apps, data=data):
                if c["why"] or c["sid"] == h.get("ref"):
                    continue
                if reserve and self._reserved.get(c["sid"]) != cid:
                    continue
                if sock and c["running"] and c["port"]:
                    items.append((c["sid"], f"{SOCKET_SCHEME}{int(c['port'])}"))
                    continue
                conf = self.host.node_conf(c["sid"])
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if url:
                    items.append((c["sid"], url))
            if items:
                out[i] = items
        return out

    # ── On-Bridge via chains (service chains) ──
    @staticmethod
    def _pool(chain: dict, nodes: list) -> list:
        return chains_model.effective_pool((chain.get("hops") or [{}])[0], nodes, str(chain.get("node") or ""))

    def _sync_pool(self, data: dict, chain: dict, nodes: list) -> dict:
        """The bridge pool of a service chain is dynamic (every NODE_LIST "bridge": true, pref first, minus the
        excluded and the node): the last computed one is stored in hop 1 "pool" (for the windows)."""
        pool = self._pool(chain, nodes)
        first = chain["hops"][0]
        if pool != list(first.get("pool") or []):
            first["pool"] = pool
            self._save_data(data)
            self._notify()
            self.log(f"{chain['id']}: bridge pool: {len(pool)}")
        return chains_model.find(data, chain["id"]) or chain

    def _no_bridge(self, chain: dict, nodes: list, apps, dead: list, left: bool) -> str:
        """The error of a service chain without a live bridge (the node waits for one)."""
        pool = self._pool(chain, nodes)
        if not pool:
            first = (chain.get("hops") or [{}])[0]
            if chains_model.bridge_source(first) == chains_model.BRIDGE_SRC_SETS and not chains_model.hop_sets(first):
                return f"bridge1: {chains_model.SETS_GONE}"
            if chains_model.bridge_source(first) == chains_model.BRIDGE_SRC_SETS:
                return "bridge1: нет живого моста - в наборах избранного нет годных мостов"
            return "bridge1: нет живого моста - в пуле нет мостов (отметьте прокси флагом 🌉 Bridge)"
        if left:
            return f"bridge1: нет живого моста - ни один из мостов пула ({len(pool)}) не отвечает"
        detail = chains_model.hop1_problem(chain, nodes, apps, dead)
        if detail.startswith("bridge1: "):
            detail = detail[len("bridge1: "):]
        if len(pool) > 1:
            detail += ", другие мосты пула не отвечают"
        return f"bridge1: нет живого моста - {detail}"

    # ── exclusive bridges over every chain of the mod (chains_units.BridgeClaims, decision of the user 17.11.2026) ──
    @staticmethod
    def _hop1_claims(chain: dict) -> bool:
        """Hop 1 of this plain chain holds a bridge: a proxy hop 1 (a group hop - the group's proxies are shared by
        design), not a chain that rides a node's own socket (its hop 1 carries none of its traffic)."""
        first = (chain.get("hops") or [{}])[0]
        return first.get("kind") == "proxy" and bool(first.get("ref")) and not chains_model.rides_node_socket(chain)

    @staticmethod
    def _who(chain: dict) -> str:
        return f"{chain.get('name') or chain.get('id')} ({chain.get('id')})"

    @staticmethod
    def _rank(chain: dict) -> tuple:
        return chains_units.claim_rank(chain, (chain.get("hops") or [{}])[0], True)

    def _held_by_others(self, chain: dict) -> set:
        """The bridges other units / chains of the mod hold (never picked for hop 1 of this plain chain)."""
        return self.bridges.busy_set(str(chain.get("id") or ""), "") if self._hop1_claims(chain) else set()

    def _claim_hop1(self, chain: dict) -> str:
        """Hop 1 of the plain chain claims its stored bridge: "" - it holds it (free / its own / it outranks the
        holder: a conflict that was there); else "мост занят: <holder>" - an auto hop re-picks a free one. A manual
        hop (chains_units.manual_hop) rides it anyway - "" (logged once)."""
        if not self._hop1_claims(chain):
            return ""
        cid, first = str(chain["id"]), chain["hops"][0]
        sid = str(first.get("ref") or "")
        if self._fb_sid.get(cid) and self.bridges.owned(cid, "") == self._fb_sid[cid]:
            return ""                                  # on the fallback direct set (memory only): it holds that one
        got, other = self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain))
        if got and other is not None:
            self.log(f"{cid}: bridge {sid} was held by {other.who} too - it stays with this chain (the main node / a"
                     f" manual hop outranks); {other.who} re-picks; reason=bridge_taken")
        if got or other is None:
            return ""
        if chains_units.manual_hop(first):
            key = f"{sid}:{other.cid}/{other.uid}"
            said = self.__dict__.setdefault("_shared_said", {})
            if said.get(cid) != key:
                said[cid] = key
                self.log(f"{cid}: its manual hop 1 {sid} is held by {other.who} - rides it anyway (a manual hop never"
                         " re-picks); reason=bridge_taken")
            return ""
        return f"мост занят: {other.who}"

    def _all_busy(self, data: dict, chain: dict, nodes: list, apps) -> bool:
        """Every usable bridge of the auto hop 1 pool is held by another unit / chain (the error says so)."""
        try:
            if not self._hop1_claims(chain) or not chains_model.hop_auto(chain["hops"][0]):
                return False
            busy = self._held_by_others(chain)
            usable = [c["sid"] for c in chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data)
                      if not c["why"] and c["port"]]
            return bool(usable) and all(s in busy for s in usable)
        except Exception:
            return False

    def _set_hop_ref(self, cid: str, index: int, sid: str, data: Optional[dict] = None) -> bool:
        with self._pick_lock:
            return self._set_hop_ref_locked(cid, index, sid, data)

    def _set_hop_ref_locked(self, cid: str, index: int, sid: str, data: Optional[dict] = None) -> bool:
        if data is None:
            data = self.load()
            self._remember(data)
        chain = chains_model.find(data, cid)
        if chain is None or not 0 <= index < len(chain.get("hops") or []):
            return False
        old = chain["hops"][index].get("ref")
        # the hop as it is stored NOW (fix 09.11.2026): pinned (🔒) or changed by the user since this step loaded it -
        # the auto-pick leaves it alone (it used to write its old snapshot back: the user's hop and lock were lost)
        try:
            now = chains_model.find(self.load(), cid)
        except Exception:
            now = None
        hop_now = (now or {}).get("hops") or []
        if now is None or not 0 <= index < len(hop_now) or hop_now[index].get("lock") \
                or hop_now[index].get("ref") != old or hop_now[index].get("kind") != "proxy":
            self.log(f"{cid}: auto-pick hop {index + 1}: the hop was pinned / changed meanwhile - left as it is")
            return False
        if index == 0 and self._hop1_claims(chain):
            # never a bridge another unit / chain of the mod holds (BridgeClaims, 17.11.2026)
            got, other = self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain), steal=False)
            if not got:
                self.log(f"{cid}: auto-pick hop 1: {sid} is held by {other.who if other else '?'} - not taken;"
                         " reason=bridge_taken")
                return False
        chain["hops"][index]["ref"] = sid
        self._save_data(data)
        self._notify()
        self._restart_why[cid] = f"reason=autopick: hop {index + 1} {old} -> {sid}"
        self.log(f"{cid}: auto-pick hop {index + 1}: {old} -> {sid} - the chain restarts with it"
                 + (" (and its exit node)" if chains_model.node_index(chain) else "") + "; reason=autopick")
        return True

    def _repick_hop1(self, data: dict, chain: dict, nodes: list, apps) -> Optional[int]:
        """Hop 1 (auto) does not answer: the running pool proxies are probed through their local ports, the lowest
        ping wins and becomes the hop (saved). Returns its port, None when none answers."""
        cid = chain["id"]
        current = chain["hops"][0].get("ref")
        bad = self._bad(cid) | self._held_by_others(chain)       # + the bridges other units / chains hold (17.11.2026)
        # probed outside the pick lock, IN PARALLEL (fix 17.11.2026): one by one a dead candidate costs up to
        # PROBE_BUDGET_S (3 tries), and a big pool of running dead proxies (the main node on "Главный узел -
        # прямые", 76 proxies, most cut by the provider) kept hop 1 down for minutes before the live one was reached
        want = [(c["sid"], int(c["port"]))
                for c in chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data)
                if not c["why"] and c["running"] and c["port"] and c["sid"] != current and c["sid"] not in bad]
        res = self._probe_many([p for _s, p in want], VIA_PROBE_S)
        live = [(ms or 0, sid, port) for sid, port in want     # (ms, sid, port)
                for ok, ms in [res.get(port, (False, None))] if ok]
        if not live:
            return None
        with self._pick_lock:                          # the pick: on the data as stored NOW (another chain may
            self._fresh(data)                          # have taken a favorites bridge while we probed)
            chain = chains_model.find(data, cid) or chain
            busy = self._held_by_others(chain)
            free = {c["sid"] for c in chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data)
                    if not c["why"] and c["sid"] not in busy}
            live = [x for x in live if x[1] in free]
            if not live:
                return None
            best = min(live, key=lambda x: x[0])
            self._set_hop_ref(cid, 0, best[1], data)
        return int(best[2])

    def _fallback_via(self, data: dict, chain: dict, nodes: list, apps) -> Optional[int]:
        """The main node on the user's own sets and every proxy of them is dead (decision of the user 17.11.2026):
        hop 1 rides a proxy of the service direct set meanwhile - the current fallback first, then the running
        members probed in parallel (the lowest ping wins), the stopped ones are started on demand for the next step.
        The fallback lives in memory only: the ref in settings.json stays the user's (no _set_hop_ref). Members of
        the hop's own pool are skipped (already tried by the re-pick). Returns its port, None - none answers."""
        cid = chain["id"]
        try:
            own = set(chains_model.effective_pool(chain["hops"][0], nodes)) | {str(chain["hops"][0].get("ref") or "")}
            sids = [s for s in chains_model.direct_set_sids(data, nodes) if s not in own]
            cands = [c for c in chains_model.pool_candidates(chain, 0, sids=sids, nodes=nodes, apps_data=apps,
                                                             data=data) if not c["why"] and c["port"]]
        except Exception as e:
            self.log(f"{cid}: fallback direct set: {type(e).__name__}: {e}")
            cands = []
        bad = self._bad(cid) | self._held_by_others(chain)       # never a bridge another unit / chain holds (17.11.2026)
        cur = self._fb_sid.get(cid)
        run = {c["sid"]: int(c["port"]) for c in cands if c["running"] and c["sid"] not in bad}
        if cur in run:
            ok, _ms = self._probe(run[cur], VIA_PROBE_S)
            if ok:
                return run[cur]
        want = [(s, p) for s, p in run.items() if s != cur]
        res = self._probe_many([p for _s, p in want], VIA_PROBE_S)
        live = [(ms or 0, sid, port) for sid, port in want for ok, ms in [res.get(port, (False, None))] if ok]
        if live:
            _ms, sid, port = min(live, key=lambda x: x[0])
            if self._hop1_claims(chain) and not self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain),
                                                                   steal=False)[0]:
                return None                            # taken by another chain meanwhile: the next step
            self._fb_sid[cid] = sid
            self.log(f"{cid}: hop 1 - no proxy of the user's own sets answers: the fallback direct set {sid} :{port}"
                     f" (memory only, the own sets again in {int(FALLBACK_RECHECK_S)} s); reason=fallback_direct")
            return port
        self._fallback_off(cid)
        self._start_on_demand(data, chain, nodes, apps, sids=sids)
        return None

    def _fallback_off(self, cid: str) -> None:
        self._fb_sid.pop(cid, None)
        self._fb_recheck_at.pop(cid, None)

    def _fallback_bad(self, cid: str, sid: str) -> None:
        """The fallback proxy did not carry the main node: marked for BAD_BRIDGE_S, the next one is taken at once."""
        self._bad_bridges.setdefault(cid, {})[sid] = self.clock()
        self._fb_sid.pop(cid, None)
        self._restart_why[cid] = f"reason=fallback_direct: the fallback {sid} does not answer"
        with self._lock:
            self._force.add(cid)
        self._retry_at.pop(cid, None)
        self._fails.pop(cid, None)
        self.wake()

    def _geo_repick(self, data: dict, chain: dict, index: int, nodes: list, apps) -> bool:
        """A forbidden hop 2..N with auto-pick: the first allowed pool proxy takes its place (no probe: the chain
        restarts with it and the usual check / auto-pick follow)."""
        with self._pick_lock:
            self._fresh(data)
            chain = chains_model.find(data, chain["id"]) or chain
            for c in chains_model.pool_candidates(chain, index, nodes=nodes, apps_data=apps, data=data):
                if not c["why"] and c["sid"] != chain["hops"][index].get("ref"):
                    return self._set_hop_ref(chain["id"], index, c["sid"], data)
        return False

    def _bad(self, cid: str) -> set:
        now = self.clock()
        marks = self._bad_bridges.get(cid) or {}
        for sid in [s for s, at in marks.items() if now - at >= BAD_BRIDGE_S]:
            del marks[sid]
        return set(marks)

    def _rotate_bridge(self, cid: str, chain: dict) -> Optional[str]:
        """The node hop (hop 2) does not answer while bridge1 does: this bridge does not carry the node (e.g. the
        provider of that bridge blocks WireGuard; live 08.11.2026 - the WG nodes worked through GERMANY 5 and died
        on 02-Russia). The bridge is marked for BAD_BRIDGE_S for this chain and the live pool bridge with the lowest
        ping (not marked) takes its place; the chain restarts at once. As the classic On-Bridge quick pick did."""
        current = str(chain["hops"][0].get("ref") or "")
        self._bad_bridges.setdefault(cid, {})[current] = self.clock()
        try:
            apps = self.load_apps()
        except Exception:
            apps = None
        data = self.load()
        self._remember(data)                           # _save_data merges over this base; without it the pick is lost
        port = self._repick_hop1(data, chain, self.nodes or [], apps)
        if not port:
            return None
        data = self.load()
        new = str((chains_model.find(data, cid) or {}).get("hops", [{}])[0].get("ref") or "")
        self._restart_why[cid] = (f"reason=autopick: the bridge {current} answers but does not carry the node"
                                  f" (hop 2) -> {new or '?'}")
        with self._lock:
            self._force.add(cid)
        self._retry_at.pop(cid, None)
        self._fails.pop(cid, None)
        self.wake()
        return new or None

    def _repick_hop(self, cid: str, index: int) -> Optional[str]:
        """Hop `index` (2..N, auto) is broken: its candidates are probed through their probe inbounds, the live one
        with the lowest ping becomes the hop (saved) and the chain is restarted at once. Returns the new sid."""
        best = None
        items = (self.cand_ports.get(cid) or {}).get(index, [])
        res = self._probe_many([p for _s, p in items])
        for sid, port in items:
            ok, ms = res.get(port, (False, None))
            if ok and (best is None or (ms or 0) < best[0]):
                best = (ms or 0, sid)
        if best is None or not self._set_hop_ref(cid, index, best[1]):
            return None
        self._fast_at[(cid, index)] = self.clock()     # a failure switch also starts the hold of "fast"
        with self._lock:
            self._force.add(cid)
        self._retry_at.pop(cid, None)
        self._fails.pop(cid, None)
        self.wake()
        return best[1]

    def _probe(self, port: int, timeout: float = PROBE_S, hosts: tuple = ()) -> tuple:
        """Up to PROBE_TRIES tries (a lost packet is not "down"), all of them - with the pauses - within
        PROBE_BUDGET_S: each try gets at most `timeout` and its share of what is left of the budget. `hosts` - the
        sites of the programs that go through the chain (apps_model.probe_hosts): they must answer too."""
        start = self.clock()
        for k in range(PROBE_TRIES):
            left_tries = PROBE_TRIES - k
            left = PROBE_BUDGET_S - (self.clock() - start) - PROBE_RETRY_PAUSE_S * (left_tries - 1)
            if k and left < 0.5:
                break
            try:
                # the FIRST try gets the whole `timeout` (fix 17.11.2026: the even share PROBE_BUDGET_S / 3 = 4.3 s cut
                # every try of a probe; under the mod's load - dozens of probes in parallel - a live bridge answers in
                # 3-6 s, so "запущен, но не пропускает трафик" / "pool silent 0/N" while it worked), the retries share
                # what is left of the budget
                share = left - 0.5 * (left_tries - 1) if k == 0 else left / left_tries
                t = max(0.5, min(float(timeout), share))
                ok, ms = self.rt.probe(int(port), t, hosts=hosts) if hosts else self.rt.probe(int(port), t)
            except Exception:
                ok, ms = False, None
            if ok:
                return True, ms
            if k < PROBE_TRIES - 1:
                self.sleep(PROBE_RETRY_PAUSE_S)
        return False, None

    def _check(self, cid: str, chain: dict, via: int, restarted: bool, hosts: tuple = ()) -> None:
        n = len(chain["hops"])
        port = int(chain["port"])
        ok, ms = self._probe(port, hosts=hosts)  # one timeout is not "the chain is down": _probe tries again
        if ok:
            hops: list = [True] * n
            error = ""
        else:
            hops = []
            ports = list(self.probe_ports.get(cid, []))
            for k, p in enumerate(ports):
                # probe-N leaves the same way as the chain port: the programs' sites are asked there as well
                h_ok, h_ms = self._probe(p, hosts=hosts if k == n - 1 else ())
                hops.append(h_ok)
                if k == n - 1 and h_ok:              # probe-N leaves the same way as the chain port: it works
                    ok, ms = True, h_ms
            if ok:
                hops, error = [True] * n, ""
            else:
                bad = next((k for k, h in enumerate(hops) if not h), n - 1)
                if len(hops) < n:
                    hops += [None] * (n - len(hops))
                hops[bad] = False
                error = f"{chains_model.role(bad, n)} не отвечает"
                if bad >= 1 and chains_model.hop_auto(chain["hops"][bad]):
                    new = self._repick_hop(cid, bad)
                    if new:
                        error += f" - автоподбор: {new}, перезапуск"
                    elif (self.cand_ports.get(cid) or {}).get(bad):
                        error += " - автоподбор: ни один прокси пула не отвечает"
                elif bad == 0 and self._fb_sid.get(cid):
                    # the fallback direct set proxy (17.11.2026) does not carry the main node: the next one now
                    fb = self._fb_sid[cid]
                    self._fallback_bad(cid, fb)
                    error += f" - запасной набор прямых: {fb} не отвечает, следующий"
                elif bad == 0 and chains_model.is_system_tun(chain) and chains_model.hop_auto(chain["hops"][0]):
                    # the main node: its hop-1 proxy answers locally but not further - the next pool proxy now
                    new = self._rotate_bridge(cid, chain)
                    if new:
                        self._restart_why[cid] = f"reason=autopick: the main node hop 1 does not answer -> {new}"
                        error += f" - автоподбор: {new}, перезапуск"
                    else:
                        error += " - автоподбор: ни один прокси пула не отвечает"
                elif (bad == 1 and hops[0] and chains_model.node_index(chain) == 1
                      and chains_model.hop_auto(chain["hops"][0])):
                    new = self._rotate_bridge(cid, chain)        # the bridge is alive but does not carry the node
                    if new:
                        error += f" - мост не довозит узел, другой мост: {new}, перезапуск"
                    else:
                        error += " - ни один другой живой мост пула (довозящий узел) не найден"
        if ok and self._fb_sid.get(cid):                # up, but on the fallback direct set: said in the state
            error = _text("main_fallback", sid=self._fb_sid[cid])
        upd: dict[str, Any] = dict(ok=bool(ok), ping_ms=ms if ok else None, hops=hops, via=via, error=error,
                                   running=True, at=self.now_text(), port=chain.get("port"))
        now = self.clock()
        if ok and (restarted or now - self._ip_at.get(cid, -1e18) >= EXIT_IP_EVERY):
            try:
                geo = self.rt.exit_ip(int(chain["port"])) or {}
            except Exception:
                geo = {}
            self._ip_at[cid] = now
            if geo.get("ip"):
                upd.update(ip=geo.get("ip"), country=geo.get("country", ""), flag=geo.get("flag", ""))
        self._put(cid, **upd)
        if ok:
            self._fails.pop(cid, None)
            self._retry_at.pop(cid, None)
            try:
                self._fast_hops(cid, chain)
            except Exception as e:
                self.log(f"{cid}: fast: {type(e).__name__}: {e}")
        else:
            self.sigs.pop(cid, None)              # after the back-off: started again
            self._restart_why.setdefault(cid, f"reason=check_failed: the chain did not answer ({error})")
            with self._lock:
                repicked = cid in self._force
            if repicked:                          # auto-pick chose another proxy: no back-off, restart now
                self._put(cid, error=error)
            else:
                self._failed(cid, error)

    # ── fastest pick (decision of the user 09.11.2026) ──
    def _probe_many(self, ports: list, timeout: float = PROBE_S) -> dict:
        """{port: (ok, ms)} - the ports probed in parallel."""
        ports = [int(p) for p in dict.fromkeys(ports) if p]
        if not ports:
            return {}
        if len(ports) == 1:
            return {ports[0]: self._probe(ports[0], timeout)}
        with ThreadPoolExecutor(max_workers=min(PROBE_WORKERS, len(ports))) as ex:
            res = list(ex.map(lambda p: self._probe(p, timeout), ports))
        return dict(zip(ports, res))

    def _fast_switch(self, cid: str, index: int, cur_ms, best_ms) -> bool:
        """Switch hop `index` to the best candidate? The current one fails - at once; else only when the best is
        faster by more than FAST_GAIN_PCT and FAST_GAIN_MS and the last switch of the hop was FAST_HOLD_S ago."""
        if best_ms is None:
            return False
        if cur_ms is None:
            return True
        gain = float(cur_ms) - float(best_ms)
        if gain <= FAST_GAIN_MS or gain <= float(cur_ms) * FAST_GAIN_PCT:
            return False
        last = self._fast_at.get((cid, index))
        return last is None or self.clock() - last >= FAST_HOLD_S

    def _put_cands(self, cid: str, index: int, rows: list) -> None:
        with self._lock:
            st = self.chain_state.setdefault(cid, {})
            cands = dict(st.get("cands") or {}) if isinstance(st.get("cands"), dict) else {}
            cands[str(index)] = rows
            st["cands"] = cands

    def _fast_hop1(self, data: dict, chain: dict, nodes: list, apps, via: int) -> int:
        """Hop 1 "fast": the current `via` and the running pool proxies are measured through their local ports in
        parallel; the best one takes the place by _fast_switch. Returns the port to use."""
        cid = chain["id"]
        current = str(chain["hops"][0].get("ref") or "")
        bad = self._bad(cid) | self._held_by_others(chain)       # + the bridges other units / chains hold (17.11.2026)
        items = [(c["sid"], int(c["port"])) for c in chains_model.pool_candidates(chain, 0, nodes=nodes,
                                                                                  apps_data=apps, data=data)
                 if not c["why"] and c["running"] and c["port"] and c["sid"] != current and c["sid"] not in bad
                 and int(c["port"]) != int(via)]
        if not items:
            return via
        res = self._probe_many([via] + [p for _s, p in items], VIA_PROBE_S)
        cur_ok, cur_ms = res.get(int(via), (False, None))   # _probe already tried it up to PROBE_TRIES times
        rows = [{"sid": current, "ok": bool(cur_ok), "ms": cur_ms if cur_ok else None}]
        best = None
        for sid, port in items:
            ok, ms = res.get(port, (False, None))
            rows.append({"sid": sid, "ok": bool(ok), "ms": ms if ok else None})
            if ok and (best is None or (ms or 0) < best[0]):
                best = (ms or 0, sid, port)
        self._put_cands(cid, 0, rows)
        if best is None or not self._fast_switch(cid, 0, cur_ms if cur_ok else None, best[0]):
            return via
        with self._pick_lock:                          # still free NOW (exclusive favorites bridges)
            self._fresh(data)
            fresh = chains_model.find(data, cid) or chain
            if chains_model.bridge_taken(data, fresh, best[1], nodes) or not self._set_hop_ref(cid, 0, best[1], data):
                return via
        self._fast_at[(cid, 0)] = self.clock()
        self._restart_why[cid] = (f"reason=fast: hop 1 {current} -> {best[1]}"
                                  f" ({cur_ms if cur_ok else '-'} ms -> {best[0]} ms)")
        self.log(f"{cid}: fast hop 1: {current} -> {best[1]}, {cur_ms if cur_ok else '-'} ms -> {best[0]} ms - the"
                 " chain restarts" + (" (and its exit node)" if chains_model.node_index(chain) else "")
                 + "; reason=fast")
        return int(best[2])

    def _fast_hops(self, cid: str, chain: dict) -> Optional[str]:
        """Hops 2..N "fast" of a running chain that answers: the probe inbound of the hop and its candidates
        (cand-*) are measured in parallel (both go through the hop before); the best candidate takes the place by
        _fast_switch, the chain restarts at once. One switch per step. Returns the new sid."""
        probes = self.probe_ports.get(cid) or []
        for i, h in enumerate(chain.get("hops") or []):
            if i == 0 or not chains_model.hop_fast(h) or i >= len(probes):
                continue
            items = (self.cand_ports.get(cid) or {}).get(i) or []
            if not items:
                continue
            res = self._probe_many([probes[i]] + [p for _s, p in items])
            cur_ok, cur_ms = res.get(int(probes[i]), (False, None))
            if not cur_ok:
                cur_ok, cur_ms = self._probe(probes[i])
            rows = [{"sid": str(h.get("ref") or ""), "ok": bool(cur_ok), "ms": cur_ms if cur_ok else None}]
            best = None
            for sid, port in items:
                ok, ms = res.get(int(port), (False, None))
                rows.append({"sid": sid, "ok": bool(ok), "ms": ms if ok else None})
                if ok and (best is None or (ms or 0) < best[0]):
                    best = (ms or 0, sid)
            self._put_cands(cid, i, rows)
            if best is None or not self._fast_switch(cid, i, cur_ms if cur_ok else None, best[0]):
                continue
            if not self._set_hop_ref(cid, i, best[1]):
                continue
            self._fast_at[(cid, i)] = self.clock()
            self._restart_why[cid] = (f"reason=fast: hop {i + 1} {h.get('ref') or '-'} -> {best[1]}"
                                      f" ({cur_ms if cur_ok else '-'} ms -> {best[0]} ms)")
            self.log(f"{cid}: fast hop {i + 1}: {h.get('ref') or '-'} -> {best[1]}, {cur_ms if cur_ok else '-'} ms ->"
                     f" {best[0]} ms, restart" + (" (and its exit node)" if chains_model.node_index(chain) else "")
                     + "; reason=fast")
            with self._lock:
                self._force.add(cid)
            self.sigs.pop(cid, None)
            self.wake()
            return best[1]
        return None

    # ── reserved hops (decision of the user 09.11.2026) ──
    def _sync_reserves(self, data: dict, nodes: list, apps, keep: list) -> None:
        """NODE_RESERVE for every proxy the kept chains hold in reserve (chains_model.reserved_sids), release of
        the nodes reserved by a chain that no longer holds them. Confirmed reserves -> self._reserved."""
        want = chains_model.reserved_sids(data, nodes, apps, ids=keep)
        by_sid = {str(n.get("sid") or ""): n for n in nodes}
        reserved: dict[str, str] = {}
        errs: dict[str, str] = {}
        for sid, node in by_sid.items():
            r = chains_model.reserved_of(node)
            if r and sid not in want:
                self._release(sid)
            elif r and want.get(sid) == r.get("chain"):
                reserved[sid] = want[sid]
        now = self.clock()
        if self._reserve_old is not None and now - self._reserve_old < START_GAP:
            self._reserved, self._reserve_errs = reserved, {s: chains_model.OLD_HOST_RESERVE for s in want}
            return
        self._reserve_old = None
        for sid, cid in want.items():
            if sid in reserved:
                continue
            last = self._reserve_try.get(sid)
            if last and last[0] == cid and last[2] and now - last[1] < START_GAP:
                errs[sid] = last[2]
                continue
            reply = self.host.node_reserve(sid, cid)
            if reply is None:
                err = "vless2socks не ответил на NODE_RESERVE"
            elif reply.get("old"):
                self._reserve_old = now
                self._reserve_try.clear()
                self._reserved = reserved
                self._reserve_errs = {s: chains_model.OLD_HOST_RESERVE for s in want}
                self.log(chains_model.OLD_HOST_RESERVE)
                return
            elif not reply.get("ok"):
                err = str(reply.get("error") or "NODE_RESERVE не прошёл")[:200]
            else:
                err = ""
            self._reserve_try[sid] = (cid, now, err)
            if err:
                errs[sid] = err
                self.log(f"NODE_RESERVE {sid} {cid}: {err}")
                continue
            reserved[sid] = cid
            self._released_at.pop(sid, None)
            self.log(f"NODE_RESERVE {sid} {cid}")
            if (by_sid.get(sid) or {}).get("running"):   # the host stops it: the key must be free first
                self._wait_node(sid, lambda x: not x.get("running"))
        self._reserved, self._reserve_errs = reserved, errs

    def _release(self, sid: str, force: bool = False) -> None:
        if not sid:
            return
        now = self.clock()
        last = self._released_at.get(sid)
        if not force and last is not None and now - last < START_GAP:
            return
        self._released_at[sid] = now
        self._reserved.pop(sid, None)
        self._reserve_try.pop(sid, None)
        try:
            reply = self.host.node_reserve(sid, "-")
            self.log(f"NODE_RESERVE {sid} - 0: {'ok' if (reply or {}).get('ok') else reply}")
        except Exception as e:
            self.log(f"NODE_RESERVE {sid} - 0: {e}")

    def _release_chain(self, cid: str) -> None:
        """A chain stopped by hand: every proxy reserved by it is released (NODE_LIST and what this mod set)."""
        sids = {sid for sid, c in self._reserved.items() if c == cid}
        for node in list(self.nodes or []):
            r = chains_model.reserved_of(node)
            if r and r.get("chain") == cid:
                sids.add(str(node.get("sid") or ""))
        for sid in sorted(sids):
            self._release(sid, force=True)

    def _reserve_gate(self, data: dict, chain: dict, nodes: list, apps) -> str:
        """The reserved hops of the chain use only proxies reserved for it on the host: a current one that is not
        -> another reserved one of the pool (auto-pick), else the reason ("" - fine)."""
        cid = chain["id"]
        n = len(chain.get("hops") or [])
        for i in range(1, n):
            h = chain["hops"][i]
            if not chains_model.hop_reserve(h):
                continue
            if self._reserve_old is not None:
                return chains_model.OLD_HOST_RESERVE
            sid = str(h.get("ref") or "")
            if self._reserved.get(sid) == cid:
                continue
            role = chains_model.role(i, n)
            if chains_model.hop_auto(h):
                alt = next((s for s in chains_model.reserve_pool(h) if s != sid and self._reserved.get(s) == cid),
                           None)
                if alt and self._set_hop_ref(cid, i, alt, data):
                    chain = chains_model.find(data, cid) or chain
                    continue
            why = (self._reserve_errs.get(sid) or chains_model.reserve_problem(sid, nodes, apps, data, cid)
                   or "не зарезервирован")
            return f"{role}: {why}"
        return ""

    def _start_privates(self, cid: str, launch: list, rbridges: dict, n: int) -> str:
        """Start the private AmneziaWG copies of the reserved hops (after the chain xray: their bridge-in is up);
        "" - fine, else the error (the hop itself did not start). A candidate that did not start only drops out."""
        chain_dir = Path(self.runtime_dir()) / cid
        procs = []
        for i, name, url, port, own in launch:
            p = self.awg_factory(chain_dir, name)
            try:
                p.launch(url, rbridges[i], port)
            except Exception as e:
                if own:
                    self.privates[cid] = procs
                    return f"{chains_model.role(i, n)}: AmneziaWG: {str(e)[:160]}"
                self.log(f"{cid}: private AmneziaWG hop {i + 1}: {str(e)[:160]}")
                continue
            procs.append((p, i, own))
        self.privates[cid] = [p for p, _i, _o in procs]
        for p, i, own in procs:
            try:
                p.wait()
            except Exception as e:
                if own:
                    return f"{chains_model.role(i, n)}: AmneziaWG: {str(e)[:160]}"
                self.log(f"{cid}: private AmneziaWG hop {i + 1}: {str(e)[:160]}")
        self.privates[cid] = [p for p, _i, _o in procs if _alive(p)]
        return ""

    def _stop_privates(self, cid: str) -> None:
        for p in self.privates.pop(cid, None) or []:
            try:
                p.stop()
            except Exception as e:
                self.log(f"{cid}: private AmneziaWG stop: {e}")

    def _privates_dead(self, cid: str) -> bool:
        return any(not _alive(p) for p in self.privates.get(cid) or [])

    # ── manual check (a click on a globe) ──
    def check_hop(self, cid: str, index: int) -> bool:
        """The manual check of one globe (any thread but Tk; it waits for the probe): index -1 - the chain port,
        0 - the local port of the hop-1 node, k - the probe port of hop k of the running chain. A stopped chain: hop
        1 is probed through its node, the others are False at once. The result of a running chain is stored."""
        try:
            data = self.load()
        except Exception:
            return False
        chain = chains_model.find(data, cid)
        if chain is None:
            return False
        hops = chain.get("hops") or []
        n = len(hops)
        index = int(index)
        if index >= n or n == 0:
            return False
        running = self.is_running(cid)
        ms = None
        if index < 0:
            if not running or not chain.get("port"):
                return False
            ok, ms = self._probe(int(chain["port"]))
        elif index == 0:
            ok = False
            for port in self._hop1_ports(cid, chain, running):
                ok, ms = self._probe(port, VIA_PROBE_S)
                if ok:
                    break
        else:
            ports = self.probe_ports.get(cid) or self.units.probe_ports(cid)
            if not running or index >= len(ports):
                return False
            ok, ms = self._probe(ports[index])
        if running:
            self._record_check(cid, n, index, ok, ms)
        return ok

    def _hop1_ports(self, cid: str, chain: dict, running: bool) -> list:
        ports: list = []
        if running and self.via.get(cid):
            ports.append(int(self.via[cid]))
        nodes = self.nodes
        if nodes is None:
            try:
                nodes = self.host.node_list()
            except Exception:
                nodes = None
        try:
            apps = self.load_apps()
        except Exception:
            apps = None
        for _sid, port, up in chains_model.hop1_candidates(chain, nodes or [], apps) or []:
            if up and port and int(port) not in ports:
                ports.append(int(port))
        return ports

    def _record_check(self, cid: str, n: int, index: int, ok: bool, ms) -> None:
        """A manual result of a running chain into its state, so that the totals and the hops agree."""
        with self._lock:
            st = self.chain_state.setdefault(cid, {})
            hops = list(st.get("hops") or []) if isinstance(st.get("hops"), list) else []
            hops = (hops + [None] * n)[:n]
            if index < 0:
                if ok:
                    hops = [True] * n
                    st.update(ok=True, ping_ms=ms, error="")
                else:
                    st.update(ok=False, ping_ms=None, error=st.get("error") or "цепочка не отвечает")
            elif ok:
                for k in range(index + 1):           # hop k answers: every hop before it does too
                    hops[k] = True
                if index == n - 1:                   # probe-N leaves the same way as the chain port
                    hops = [True] * n
                    st.update(ok=True, ping_ms=ms, error="")
            else:
                hops[index] = False
                bad = next(k for k, h in enumerate(hops) if h is False)
                st.update(ok=False, ping_ms=None, error=f"{chains_model.role(bad, n)} не отвечает")
            if st.get("ok") is False and all(h is True for h in hops):
                hops[n - 1] = None                   # never "every hop answers" with a dead chain
            st.update(hops=hops, at=self.now_text(), running=True)
        self._store()

    # ── exit-node mode ──
    def _node_now(self, sid: str) -> Optional[dict]:
        try:
            nodes = self.host.node_list()
        except Exception:
            nodes = None
        return next((x for x in nodes or [] if str(x.get("sid") or "") == sid), None)

    def _wait_node(self, sid: str, ready: Callable[[dict], bool]) -> Optional[dict]:
        """NODE_LIST until the node of `sid` is `ready` (up to NODE_SETTLE_S); the last seen node or None."""
        node = None
        for _ in range(max(1, int(NODE_SETTLE_S / NODE_POLL_S))):
            node = self._node_now(sid)
            if node is None or ready(node):
                return node
            self.sleep(NODE_POLL_S)
        return node

    def _restart_exit_node(self, sid: str, port: int, why: str = "", cid: str = "") -> bool:
        """After a (re)start of the chain: the running exit node is restarted (NODE_RESTART) and waited for, so that
        its WireGuard session goes through the new chain process. A stopped node is left alone (NODE_START starts it
        on the running chain). The log names `why` and the SystemProfiles the restart cuts (11.11.2026)."""
        node = self._wait_node(sid, lambda x: not x.get("transitioning"))
        if node is None or not node.get("running") or node.get("transitioning"):
            return False
        try:
            reply = self.host.node_restart(int(port))
        except Exception as e:
            self.log(f"NODE_RESTART {sid}: {e}")
            return False
        done = bool((reply or {}).get("ok"))
        try:
            hits = self.units.affects(port)
        except Exception:
            hits = f"(:{port})"
        why = why or "exit node, the chain was restarted"
        self.log((f"{cid}: " if cid else "") + f"NODE_RESTART {sid} :{port} ({why}); {hits}: {'ok' if done else reply}")
        if not done:
            return False
        self.sleep(NODE_POLL_S)
        self._wait_node(sid, lambda x: bool(x.get("running")) and not x.get("transitioning"))
        return True

    def _save_data(self, data: dict) -> None:
        """Store the Watcher's change of "chains" MERGED over what is stored now (chains_model.merge3 with what this
        step loaded): a step lasts minutes (probes, nodes settling), and storing its snapshot whole reverted every
        edit the user made meanwhile (live 09.11.2026: a hop replaced and locked came back as the old proxy, the
        lock gone). On a conflict the stored (the user's) value wins. `data` becomes the merged result."""
        with self._save_lock:
            self._save_data_locked(data)

    def _save_data_locked(self, data: dict) -> None:
        entry = self._bases.get(id(data))
        base = entry[1] if entry is not None and entry[0] is data else None
        try:
            fresh = self.load()
        except Exception as e:
            self.log(f"load: {e}")
            return
        if base is None:
            # never the whole snapshot (fix 09.11.2026: a repick in the middle of a step dropped the step's base and
            # the next store wrote the step's old snapshot whole - a service chain just made in the Overview and
            # the chains counter were reverted): without a base our change is not known - nothing is stored
            self.log("chains: a store without its base is skipped (the stored data is kept)")
            data.clear()
            data.update(copy.deepcopy(fresh))
            self._remember(data)
            return
        merged = chains_model.merge3(base, data, fresh, prefer="theirs")
        stored = self.save(merged)
        stored = stored if isinstance(stored, dict) else merged
        if stored is not data:
            data.clear()
            data.update(copy.deepcopy(stored))
        self._remember(data)

    def _remember(self, data: dict) -> None:
        """`data` as it is now is the merge base of its next store (the object itself is kept with it: its id is
        never taken by another dict while the entry lives)."""
        self._bases[id(data)] = (data, copy.deepcopy(data))

    def _exit_node(self, data: dict, chain: dict, nodes: list, start: bool = True):
        with self._pick_lock:                          # bridge port, NODE_CHAIN_BRIDGE, NODE_START: one chain at a time
            self._fresh(data)
            return self._exit_node_locked(data, chains_model.find(data, chain["id"]) or chain, nodes, start)

    def _exit_node_locked(self, data: dict, chain: dict, nodes: list, start: bool = True):
        """The node of the node hop (node mode; the exit or a hop in the middle) is made to ride the chain: (node
        port, bridge port), or the error text. start=False - a stopped node is not started (a service chain without
        a live bridge: the node only waits on the chain bridge)."""
        cid = chain["id"]
        n = len(chain["hops"])
        ni = chains_model.node_index(chain) or n - 1
        role = chains_model.role(ni, n)
        sid = str(chain["hops"][ni].get("ref") or "")
        node = next((x for x in nodes if str(x.get("sid") or "") == sid), None)
        if node is None:
            return f"{role}: нет в vless2socks"
        port = _port(node)
        if not port:
            return f"{role}: у узла нет порта"
        cb = chains_model.chain_bridge_of(node)
        if cb and cb.get("chain") != cid:
            other = chains_model.find(data, str(cb.get("chain")))
            if other is not None and str(cb.get("chain")) not in self.held:
                return f"{role}: узел уже едет по цепочке {other.get('name') or cb.get('chain')}"
        before = chain.get("bridge_port")
        bridge = chains_model.allocate_bridge_port(data, cid, self.port_free)
        if bridge != before:
            self._save_data(data)
            self._notify()
        now = self.clock()
        if not cb or cb.get("chain") != cid or _int(cb.get("port")) != bridge:
            last = self._bridged.get(sid)
            if not last or last[:2] != (cid, bridge) or now - last[2] >= START_GAP:
                reply = self.host.node_chain_bridge(sid, cid, bridge)
                if reply is None:
                    return f"{role}: vless2socks не ответил на NODE_CHAIN_BRIDGE"
                if reply.get("old"):
                    return "vless2socks старый: нет NODE_CHAIN_BRIDGE"
                if not reply.get("ok"):
                    return f"{role}: {reply.get('error') or 'NODE_CHAIN_BRIDGE не прошёл'}"
                self._bridged[sid] = (cid, bridge, now)
                self._cleared_at.pop(sid, None)
                self.log(f"NODE_CHAIN_BRIDGE {sid} {cid} :{bridge}")
        if start and not node.get("running") and not node.get("transitioning"):
            last = self._started_at.get(sid)
            if last is None or now - last >= START_GAP:
                self._started_at[sid] = now
                try:
                    self.host.node_start(int(port))
                    self.log(f"NODE_START {sid} :{port} (exit node)")
                except Exception as e:
                    self.log(f"NODE_START {sid}: {e}")
        return port, bridge

    def _sync_bridges(self, data: dict, nodes: list) -> None:
        """Clear chain_bridge of the nodes whose chain is deleted, stopped by hand, or no longer has the node as
        its exit-node exit."""
        with self._lock:
            held = set(self.held)
        for node in nodes:
            cb = chains_model.chain_bridge_of(node)
            if not cb:
                continue
            sid = str(node.get("sid") or "")
            ccid = str(cb.get("chain"))
            chain = chains_model.find(data, ccid)
            hops = (chain or {}).get("hops") or []
            ni = chains_model.node_index(chain) if chain is not None else 0
            # a SERVICE chain stopped by hand keeps its node on the chain bridge: the node waits (On-Bridge is
            # strict - never direct, decision of the user 08.11.2026); an ordinary chain stopped by hand lets it go
            kept = ccid not in held or chains_model.is_service(chain or {})
            fine = (chain is not None and kept and bool(ni)
                    and hops[ni].get("kind") == "proxy" and hops[ni].get("ref") == sid)
            if not fine:
                self._clear_bridge(sid)

    def _clear_bridge(self, sid: str, force: bool = False) -> None:
        if not sid:
            return
        now = self.clock()
        last = self._cleared_at.get(sid)
        if not force and last is not None and now - last < START_GAP:
            return
        self._cleared_at[sid] = now
        self._bridged.pop(sid, None)
        try:
            reply = self.host.clear_chain_bridge(sid)
            self.log(f"NODE_CHAIN_BRIDGE {sid} - 0: {'ok' if (reply or {}).get('ok') else reply}")
        except Exception as e:
            self.log(f"NODE_CHAIN_BRIDGE {sid} - 0: {e}")

    def _pick_via(self, cid: str, running: list) -> Optional[int]:
        """The first running hop-1 candidate whose local port answers; the last `via` first."""
        ports = [int(p) for _, p, _ in running if p]
        last = self.via.get(cid)
        if last in ports:
            ports.remove(last)
            ports.insert(0, last)
        for port in ports:
            ok, _ = self._probe(port, VIA_PROBE_S)
            if ok:
                return port
        return None

    def _failed(self, cid: str, error: str, cap: Optional[float] = None) -> None:
        """The chain could not be kept up: retry after BACKOFF (`cap` - at most that long)."""
        n = self._fails.get(cid, 0)
        delay = BACKOFF[min(n, len(BACKOFF) - 1)]
        if cap is not None:
            delay = min(delay, float(cap))
        self._fails[cid] = n + 1
        self._retry_at[cid] = self.clock() + delay
        self.log(f"{cid}: {error} - retry in {int(delay)} s")
        self._put(cid, error=error)

    def _start_stopped(self, chain: dict, candidates: list, nodes: list, apps) -> None:
        by_sid = {str(n.get("sid") or ""): n for n in nodes}
        now = self.clock()
        for sid, port, running in candidates:
            node = by_sid.get(sid)
            if running or not node or node.get("transitioning"):
                continue
            with self._pick_lock:                      # two chains on one node: one NODE_START
                last = self._started_at.get(sid)
                if last is not None and now - last < START_GAP:
                    continue
                self._started_at[sid] = now
            try:
                self.host.node_start(int(port))
                self.log(f"NODE_START {sid} :{port}")
            except Exception as e:
                self.log(f"NODE_START {sid}: {e}")

    def _start_on_demand(self, data: dict, chain: dict, nodes: list, apps, sids: Optional[list] = None) -> None:
        """Lean startup (chains_model.lean_reserve, 16.11.2026): hop 1 (auto) has no working running candidate and
        the Watcher of the host keeps up only the refs and a few spares of the pools - the next stopped candidates
        of the pool (not refused lately, never tried ones first) are started (chains_model.ON_DEMAND_START per
        round, none more while one of them is not shown running yet - ON_DEMAND_GAP_S); the next step re-picks
        among them. Lean off - nothing (the host keeps the whole pool up). `sids` - these proxies instead of the pool
        (the fallback direct set of the main node, 17.11.2026: started whatever the lean setting)."""
        try:
            if sids is None and chains_model.lean_reserve() is None:
                return
            cands = [c for c in chains_model.pool_candidates(chain, 0, sids=sids, nodes=nodes, apps_data=apps,
                                                             data=data)
                     if not c["why"] and c["port"]]
        except Exception as e:
            self.log(f"{chain.get('id')}: on-demand start: {type(e).__name__}: {e}")
            return
        cid = chain["id"]
        now = self.clock()
        bad = self._bad(cid) | self._held_by_others(chain)       # never a bridge another unit / chain holds (17.11.2026)
        od = self.__dict__.setdefault("_on_demand_at", {})     # sid -> clock of its on-demand start
        ref = str((chain.get("hops") or [{}])[0].get("ref") or "")     # started by _keep_up itself
        stopped = [c for c in cands if not c["running"] and c["sid"] not in bad and c["sid"] != ref]
        recent = {s for s, at in od.items() if now - at < ON_DEMAND_GAP_S}
        if any(c["sid"] in recent for c in stopped):
            return                                     # started a moment ago, NODE_LIST does not show it yet
        want = sorted(stopped, key=lambda c: c["sid"] in od)[:chains_model.ON_DEMAND_START]
        if not want:
            return
        # booked (stopped later when no one uses it), at most ON_DEMAND_MAX unused at once (chains_on_demand)
        ok = {s for s, *_r in self._od_admit([(c["sid"], int(c["port"])) for c in want], nodes, cid)}
        want = [c for c in want if c["sid"] in ok]
        if not want:
            return
        for c in want:
            od[c["sid"]] = now
        self.log(f"{cid}: hop 1 has no working running candidate - starting on demand: "
                 f"{', '.join(c['sid'] for c in want)}; reason=pool_empty")
        self._start_stopped(chain, [(c["sid"], int(c["port"]), False) for c in want], nodes, apps)

    # ── the nodes started on demand (chains_on_demand, 17.11.2026) ──
    def _od_busy(self, nodes: Optional[list]) -> dict:
        """{sid: who uses it}: the chains as stored, the apps, the live state, BridgeClaims and the units."""
        try:
            data = self.load()
        except Exception:
            data = None
        try:
            apps = self.load_apps()
        except Exception:
            apps = None
        with self._lock:
            state = {cid: dict(st) for cid, st in self.chain_state.items()}
        return chains_on_demand.busy_reasons(nodes, data=data, apps=apps, state=state, watcher=self,
                                             profiles=getattr(self.units, "_profiles", None))

    def _od_stop(self, port: int):
        return self.host.node_stop(int(port))

    def _od_admit(self, want: list, nodes: Optional[list], by: str = "") -> list:
        """[(sid, port, ...)] to start on demand -> the ones that may start (booked); see OnDemandBook.admit."""
        try:
            return self.on_demand.admit(want, nodes, self._od_busy(nodes), self._od_stop, by)
        except Exception as e:
            self.log(f"on-demand book: {type(e).__name__}: {e}")
            return list(want)

    def _od_tick(self, force: bool = False) -> list:
        """Every SWEEP_S (from the step): the booked nodes idle ON_DEMAND_IDLE_S and used by no one are stopped."""
        now = self.clock()
        if not force and (now < self._od_sweep_at or not self.on_demand.sids()):
            return []
        self._od_sweep_at = now + chains_on_demand.SWEEP_S
        nodes = self.host.node_list()                  # fresh: the step's list is as old as the step
        if nodes is None:
            return []
        return self.on_demand.sweep(nodes, self._od_busy(nodes), self._od_stop)

    def _notify(self) -> None:
        try:
            threading.Thread(target=lambda: self.notify("chains"), daemon=True, name="chains-notify").start()
        except Exception:
            pass

    # ── the loop ──
    def wake(self) -> None:
        self._wake.set()

    def run_loop(self) -> None:
        with self._lock:                            # startup timing counts from here
            self._boot_at = self.clock()
            self._boot_up.clear()
            self._boot_started.clear()
            self._boot_want, self._boot_done = set(), False
        self.log("startup: watcher started")
        try:
            killed = self.rt.kill_orphans(Path(self.runtime_dir()))
            if killed:
                self.log(f"killed {killed} xray of a past run")
        except Exception as e:
            self.log(f"kill_orphans: {e}")
        while not self._stop.is_set():
            try:
                self.step()
            except Exception as e:                  # one broken step never stops the Watcher
                self.log(f"step: {type(e).__name__}: {e}")
            if self._stop.is_set():
                break
            self._wake.wait(INTERVAL)
            self._wake.clear()

    def start(self) -> "Watcher":
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self.run_loop, daemon=True, name="chains-watcher")
            self._thread.start()
        return self

    def stop(self) -> None:
        """The loop ends and every chain process of this mod is stopped."""
        self._stop.set()
        self._wake.set()
        self.stop_all()


def _text(key: str, **kw: Any) -> str:
    """chains_texts in the app's language; ru when the settings cannot be read."""
    try:
        return chains_texts.t(key, **kw)
    except Exception:
        return chains_texts.tr(key, "ru", **kw)


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _alive(p) -> bool:
    try:
        return bool(p.running())
    except Exception:
        return False


def _proto(nodes, sid) -> str:
    node = next((x for x in nodes or [] if str(x.get("sid") or "") == str(sid or "")), None)
    return str((node or {}).get("proto") or "")


def _port(node: dict) -> Optional[int]:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return None
