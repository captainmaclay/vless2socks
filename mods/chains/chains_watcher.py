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
import chains_shared_vless
import chains_texts
import chains_units
import chains_on_demand

INTERVAL = 20.0                                   # a step while a chain is down / undecided / backing off
                                                  # (= preset "max"; the loop takes step_interval() - the speed
                                                  # preset of ⚙, vless2socks.chain_speed, 19.11.2026)
# 19.11.2026: the trigger model (a longer idle step, rarer re-checks of healthy chains / parallel members / "fast"
# candidates) was rolled back by the user (failover over CPU): every probe on every 20 s step again. Only the extra
# speed stays - an xray exit (EXIT_HOOKS), wake() and a back-off that ends wake the step earlier.
IDLE_INTERVAL = INTERVAL                          # 19.11.2026: back to 20 s always (user: failover over CPU)
HEALTHY_RECHECK_S = 0.0                           # 19.11.2026: 0 - a full probe every step as before
RESERVE_RECHECK_S = 0.0                           # 19.11.2026: 0 - the parallel members every step as before
START_GAP = 60.0
# 19.11.2026 (double restart of chain-30: autopick, then 10-20 s later "sig_changed: hop 1: pool" - 69 of 159 restarts a
# day): the hop keys below are left out of the restart signature (sig_chain). chain_runtime.build_chain_config takes
# no hop key at all (only the hop count and the chain port) - what a hop dials comes in as its URLs / candidate URLs /
# sockets, already in the signature. These keys only choose WHICH proxy the hop gets (its "ref" stays in) or are the
# stored pool shown in the windows: "pool" (the last computed pool; hops 2..N - their candidates are hashed as
# candidate_urls), "pool_exclude" / "pref" / "bridge_src" (how hop 1 of a service chain computes
# its bridge pool), "sets" / "set" (the favorites the pool is computed from).
SIG_SKIP_HOP_KEYS = frozenset({"pool", "pool_exclude", "pref", "bridge_src", "sets", "set", "parallel_sets"})


def sig_chain(chain: dict) -> dict:
    """The chain as the restart signature sees it: every hop without SIG_SKIP_HOP_KEYS (a shallow copy - the chain
    itself is not changed)."""
    out = dict(chain or {})
    out["hops"] = [{k: v for k, v in (h or {}).items() if k not in SIG_SKIP_HOP_KEYS}
                   for h in (chain or {}).get("hops") or []]
    return out


def step_interval() -> float:
    """The step of the speed preset of ⚙ stored now (vless2socks.chain_speed "watcher_s", 19.11.2026: read live, no
    restart); unreadable - INTERVAL (= preset "max")."""
    try:
        from vless2socks import chain_speed
        return float(chain_speed.watcher_s())
    except Exception:                                  # noqa: BLE001
        return INTERVAL
ON_DEMAND_GAP_S = chains_units.ON_DEMAND_GAP_S    # lean startup: on-demand starts of hop 1 candidates (16.11.2026)
BACKOFF = (30.0, 60.0, 120.0, 300.0)
CARRIER_RETRY_CAP_S = 15.0                        # bridgeless On-Bridge ("@main"/"@reserve*"): cap retry backoff
DEAD_CHAIN_FAST_CYCLES = 3                        # fast recovery cycles before exponential dead-exit backoff
DEAD_CHAIN_BACKOFF = (15.0, 30.0, 60.0, 120.0, 300.0, 600.0)
DEAD_CHAIN_RETRY_CAP_S = 600.0                    # max retry backoff for persistently dead exit chains
SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S = chains_shared_vless.SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S
HOP1_CORRELATED_FAIL_WINDOW_S = 30.0              # sliding window for cross-chain hop-1 e2e failure correlation
HOP1_SHARED_FAIL_COOLDOWN_S = 90.0                # cooldown for a hop-1 sid failing >=2 chains in the window
NET_CHANGED_FILE = "net_changed.ts"               # written to runtime/mods/chains/net_changed.ts on physical net switch
NET_CHANGED_POLL_S = 1.0                          # poll interval during idle sleep for immediate net_changed wakeup
_is_target_node_healthy_for_converge = chains_shared_vless._is_target_node_healthy_for_converge
NODE_FAST_RESTART_COOLDOWN_S = 20.0               # min gap between immediate NODE_RESTARTs on "выход не отвечает"
NODE_FAST_RESTART_MAX = 2                         # consecutive fast NODE_RESTARTs before normal backoff
CARRIER_RETURN_S = 20.0                           # primary carrier must stay healthy this long before returning
EXIT_IP_EVERY = 600.0                             # (and after every (re)start / path change)
SHARED_RETRY_S = 30.0                             # chains_model.shares_bridges: retry at most every 30 s (17.11.2026)
BAD_BRIDGE_S = 600.0                              # a bridge that did not carry the node: skipped for this chain
PAR_SET_BAD_S = 120.0                             # a dead parallel-set member: skipped before rotating back
VIA_PROBE_S = 8.0                                 # a bridge's own port (5 s cut live bridges under load, 17.11.2026)
PROBE_S = 8.0
PROBE_RETRY_PAUSE_S = 1.0                         # between the tries of a failed probe
PROBE_TRIES = 3                                   # a probe: up to 3 tries in all (decision of the user 09.11.2026:
PROBE_BUDGET_S = 15.0                             # lost packets) - every try of one probe within 15 s
NODE_SETTLE_S = 15.0                              # wait for the exit node to settle (before / after NODE_RESTART)
NODE_POLL_S = 0.5
SOCKET_SCHEME = "socket:"                         # == chain_runtime.SOCKET_SCHEME: a candidate = a node's own socket
MAIN_PAR_ID = getattr(chains_model, "MAIN_PARALLEL_ID", "@main")  # runtime-only hop-1 parallel Main Node member
MAIN2_PAR_ID = getattr(chains_model, "MAIN2_PARALLEL_ID", "@main2")
MAIN_PAR_IDS = (MAIN_PAR_ID, MAIN2_PAR_ID)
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


_DONOR_LOCK = threading.RLock()                   # a bare Watcher (tests: Watcher.__new__) has no _lock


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
        self._par_main_ports: dict[str, int] = {}  # chain id -> Main Node socket port used on level 0 (ordinary parallel_main)
        self._par_act: dict[str, dict] = {}       # chain id -> {hop index: sid of the member carrying the level}
        self._par_set_bad: dict[tuple, dict] = {}  # (cid, unit, hop index) -> {sid: clock} of dead set members
        self._bad_bridges: dict[str, dict] = {}   # chain id -> {bridge sid: clock} - alive, but did not carry the node
        self._bad_node_hops: dict[str, dict] = {} # chain id -> {node sid: clock} - failed auto node-hop picks
        self._nh_repick_seen: dict[str, str] = {} # chain id -> last occupied/held node_hop sid that bypassed backoff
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
        # "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md §1.3): {slot: the reserve chain of this step | False}
        self.reserve_rcs: dict = {}
        self._step_data: Optional[dict] = None    # what this step loaded (read only: the donor checks)
        # "Донор прокси вне очереди" (§2.3): memory only - never settings.json / a hop ref / a BridgeClaims claim
        self._donors: dict[str, dict] = {}        # chain id -> {"<hop index>" | "u:<unit id>": the donor}
        self._dead_since: dict[tuple, float] = {}  # (chain id, key) -> clock since the whole level is dead
        self._alive_since: dict[tuple, float] = {}  # (chain id, key) -> clock since an own member answers again
        self._donor_bad: dict[tuple, dict] = {}   # (chain id, key) -> {sid: clock} - a donor that did not carry
        self._donor_hk: dict[str, str] = {}       # chain id -> _hops_key of the chain its donors were given for
        self.privates: dict[str, list] = {}       # chain id -> the private AmneziaWG copies (chain_awg.PrivateAWG)
        self._reserved: dict[str, str] = {}       # sid -> chain id: reserved on the host (confirmed this step)
        self._reserve_errs: dict[str, str] = {}   # sid -> why it is not reserved
        self._reserve_try: dict[str, tuple] = {}  # sid -> (chain id, clock, error) of the last NODE_RESERVE
        self._released_at: dict[str, float] = {}  # sid -> clock of the last release
        self._reserve_old: Optional[float] = None  # clock when the host answered UNKNOWN to NODE_RESERVE
        self._fast_at: dict[tuple, float] = {}     # (chain id, hop index) -> clock of the last switch
        # trigger model (19.11.2026): chain id -> clock of its last full check / "fast" measure / parallel probe;
        # the chains whose xray exited by itself (chain_runtime.EXIT_HOOKS) - checked in full on the next step
        self._checked_at: dict[str, float] = {}
        self._fast_meas_at: dict[str, float] = {}
        self._par_at: dict[str, float] = {}
        self._trig: set[str] = set()
        self._healthy_now: dict[str, bool] = {}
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
        self.shared_vless = chains_shared_vless.SharedVlessCoordinator(clock=clock, now_text=now_text)
        self.units = chains_units.Units(self, **(units or {}))
        self._custom_system_tun_port = system_tun_port
        self.system_tun_port = system_tun_port or chains_model.system_tun_port
        self._hop1_fail_events: dict[str, dict[str, float]] = {}
        self._hop1_shared_cooldown: dict[str, float] = {}
        self._dead_exit_streak: dict[str, int] = {}
        self._dead_exit_hk: dict[str, str] = {}
        self._last_pick_at: dict[str, float] = {}
        self._skip_destr_logged: dict[str, str] = {}
        self._net_changed_seen: Optional[tuple[int, str]] = self._read_net_changed_marker()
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

    def _clear_units_state(self, cid: str) -> None:
        """Drop stale failover-unit keys (`units`, `active`) when a chain runs without a front."""
        with self._lock:
            st = self.chain_state.get(cid)
            if st is not None:
                st.pop("units", None)
                st.pop("active", None)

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
            self._reset_dead_exit_streak(cid)
        self.wake()

    def manual_stop(self, cid: str) -> None:
        """Stops at once (call from a thread, not Tk): the chain stays down until a hand start or the mod exits."""
        with self._lock:
            self.manual.discard(cid)
            self.held.add(cid)
            self._reset_dead_exit_streak(cid, clear_retry=True)
        with self._step_lock:
            self._stop_chain(cid)
            self.bridges.release(cid)                  # no longer kept: its bridges are free (17.11.2026)
            self._sv().clear_source(cid)
            self._put(cid, running=False, ok=None, error="")
            self._sv_publish(cid)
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
                if c:
                    self._reset_dead_exit_streak(c, clear_retry=True)
        self.wake()

    def _healthy(self, cid: str) -> bool:
        """Trigger model (19.11.2026): the plain chain is up (its last check passed, no error), its xray runs, it did
        not exit by itself meanwhile and its last full check is younger than HEALTHY_RECHECK_S - no probe now."""
        with self._lock:
            if cid in self._trig or cid in self._force:
                return False
            st = dict(self.chain_state.get(cid) or {})
        at = self._checked_at.get(cid)
        if at is None or self.clock() - at >= HEALTHY_RECHECK_S:
            return False
        if st.get("ok") is not True or st.get("error"):
            return False
        proc = self.procs.get(cid)
        try:
            return bool(proc is not None and proc.running())
        except Exception:                              # noqa: BLE001
            return False

    def _on_exit(self, proc_id: str) -> None:
        """chain_runtime.EXIT_HOOKS: a plain chain's xray exited by itself - the next step (now) checks it in full."""
        cid = str(proc_id)
        if cid in self.procs:
            with self._lock:
                self._trig.add(cid)
            self.log(f"{cid}: xray exited by itself - checked now (trigger)")
            self.wake()

    def _step_pause(self) -> float:
        """How long the loop waits for the next step: the step of the speed preset (step_interval(), "max" =
        INTERVAL) while a chain is down / undecided, the host is down, the startup is not over or a runner of
        sub-chains is not steady; else the same (IDLE_INTERVAL when set apart from INTERVAL). A back-off ending
        earlier shortens it; wake() / an xray exit end it at once."""
        now = self.clock()
        with self._lock:
            busy = (self.host_up is not True or not self._boot_done or bool(self._trig) or bool(self._force)
                    or any(st.get("running") and (st.get("ok") not in (True, "main") or st.get("error"))
                           for st in self.chain_state.values()))
            retry = [t - now for t in self._retry_at.values()]
        if not busy:
            try:
                busy = any(not self.units._steady(r) for r in list(self.units.runs.values()))
            except Exception:                          # noqa: BLE001
                busy = True
        step = step_interval()
        pause = step if busy else max(step, IDLE_INTERVAL if IDLE_INTERVAL != INTERVAL else step)
        if retry:
            pause = min(pause, max(1.0, min(retry) + 0.5))
        return pause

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
        self.__dict__.get("_par_main_ports", {}).pop(cid, None)
        self._restart_why.pop(cid, None)          # a reason of a restart that will not come (stopped)
        with self._lock:                          # an exit trigger of a chain we stop is moot (no busy pause forever)
            self._trig.discard(cid)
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
                self._sv().clear_source(cid)
                self._put(cid, running=False)
                self._sv_publish(cid)
        self._store()

    def wanted(self, data: dict, apps: dict) -> list[str]:
        try:
            need = list(chains_model.needed(data, apps))
        except Exception as e:
            self.log(f"needed: {e}")
            need = []
        with self._lock:
            manual, held = set(self.manual), set(self.held)
        main2_on: Optional[bool] = None
        out: list[str] = []
        for c in data.get("chains", []):
            cid = c["id"]
            if chains_model.main_slot(c) == 2:
                if main2_on is None:
                    try:
                        main2_on = bool(chains_model.main2_enabled())
                    except Exception:
                        main2_on = False
                if not main2_on:
                    continue
            if (cid in need or cid in manual) and cid not in held:
                out.append(cid)
        return out

    def step(self) -> str:
        """One pass; returns: error, host_down, idle, done."""
        with self._step_lock:
            try:
                data = self.load()
            except Exception as e:
                self.log(f"load: {e}")
                return "error"
            net_changed = self._poll_net_changed(data)
            with self._lock:                               # a new step: the old bases go (not of a busy chain's copy)
                late = {id(d) for d in self._busy.values()}
            self._bases = {k: v for k, v in self._bases.items() if k in late}
            self._remember(data)                           # what this step loaded (_save_data merges over it)
            # the reserve node (18.11.2026, a service chain): its port is the member "@reserve" of other chains' levels
            try:
                self.reserve_rc = copy.deepcopy(chains_model.reserve_chain(data)) or False
            except Exception:                              # noqa: BLE001 - an older model: no reserve chain
                self.reserve_rc = None
            # "Резервный узел 2" (§1.3): every slot; slot 1 stays self.reserve_rc (the callers / tests read it)
            try:
                try:                                       # "Резервный узел 2" switched off: its member is left out
                    on = {2: bool(chains_model.reserve_settings(2).get("enabled"))}
                except Exception:                          # noqa: BLE001 - unreadable settings: as stored
                    on = None
                self.reserve_rcs = {int(k): (copy.deepcopy(v) or False)
                                    for k, v in chains_model.rsvs_of(data, on).items()}
                self.reserve_rc = self.reserve_rcs.get(1, False)
            except AttributeError:                         # an older model: slot 1 only
                self.reserve_rcs = {1: self.reserve_rc}
            except Exception as e:                         # noqa: BLE001 - never costs the step
                self.log(f"reserve slots: {type(e).__name__}: {e}")
                self.reserve_rcs = {1: self.reserve_rc}
            self._step_data = data
            try:
                self._donor_step(data)
            except Exception as e:                         # noqa: BLE001 - never costs the step
                self.log(f"donor: {type(e).__name__}: {e}")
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
                    self._sv().clear_source(cid)
                    self._put(cid, running=False)
                    self._sv_publish(cid)
                    # its donors (§2.3) go too: a stopped recipient never keeps a proxy lent (no restart)
                    self._donor_drop(cid, reason="donor_drop", why="цепочка остановлена", restart=False)
            with self._lock:
                for cid in [c for c in self.chain_state if c not in ids]:
                    del self.chain_state[cid]
                    self._sv().clear_source(cid)
            with self._lock:
                if not self._boot_done:
                    self._boot_want = set(keep)
            jobs = [cid for cid in keep if chains_model.find(data, cid) is not None]
            with self._lock:
                busy = set(self._busy)
            if busy & set(jobs):                       # still kept up by an earlier step: never twice at once
                self.log(f"step: still busy since an earlier step, skipped: {', '.join(sorted(busy & set(jobs)))}")
                jobs = [cid for cid in jobs if cid not in busy]
            if net_changed and jobs:
                jobs = self._prioritize_jobs_for_net_change(data, jobs)
                main_jobs = [cid for cid in jobs if self._is_main_tun_chain(chains_model.find(data, cid))]
                rest_jobs = [cid for cid in jobs if cid not in set(main_jobs)]
            else:
                main_jobs, rest_jobs = [], jobs
            for batch_idx, batch in enumerate([b for b in (main_jobs, rest_jobs) if b]):
                if self.parallel and len(batch) > 1:
                    # one chain per thread (a slow one - probes, a node settling - no longer delays the others); each
                    # works on its OWN copy of the data (its own merge base): _save_data merges it over what is stored
                    own = {}
                    for cid in batch:
                        mine = copy.deepcopy(data)
                        self._remember(mine)
                        own[cid] = mine
                    self._run_parallel(own, batch, nodes, apps)
                    try:
                        data = self.load()
                        self._remember(data)
                        self._step_data = data
                    except Exception as e:                     # noqa: BLE001 - keep existing snapshot on load error
                        self.log(f"step reload: {type(e).__name__}: {e}")
                else:
                    for cid in batch:
                        self._keep_one(data, cid, nodes, apps)
                if net_changed and batch_idx == 0 and main_jobs and rest_jobs:
                    self._store()                              # publish Main recovery immediately before other chains
            self._boot_report()
            try:
                fresh_nodes = self.host.node_list()
                if fresh_nodes is not None:
                    self.nodes = nodes = fresh_nodes
            except Exception:                                  # noqa: BLE001 - keep current step's node snapshot
                pass
            try:
                self._shared_vless_signals(data, nodes)
            except Exception as e:                             # noqa: BLE001 - never costs the step
                self.log(f"shared_vless signals: {type(e).__name__}: {e}")
            try:
                self._shared_vless_converge(data, nodes, apps)
            except Exception as e:                             # noqa: BLE001 - never costs the step
                self.log(f"shared_vless converge: {type(e).__name__}: {e}")
            try:
                self._od_tick()
            except Exception as e:
                self.log(f"on-demand sweep: {type(e).__name__}: {e}")
            self.result = "done" if keep else "idle"
            self._store()
            return self.result

    def _sync_system_tun(self, data: dict, nodes: list) -> None:
        """The chain(s) of the main node (16.11.2026): never made here (the host makes them on the switch-on - one
        writer, no twin chains); their ports follow settings "system_tun" "port"/"port2" and they stay first. A changed
        port changes the signature: the front restarts on the new port (and the host restarts the TUN). Hop 1 with no
        sets / on the direct set "Главный узел - прямые" follows that set (only its members; a proxy that left the
        set is replaced); hop 1 on favorites sets the user chose is left as it is (17.11.2026)."""
        changed_any = False
        if chains_model.system_tun_chain(data, slot=1) is not None:
            _chain, changed = chains_model.ensure_system_tun_chain(
                data, nodes, port=self.system_tun_port(), create=False, slot=1)
            if changed:
                self.log(f"system_tun: the main node synced (port :{self.system_tun_port()})")
                changed_any = True
        if chains_model.system_tun_chain(data, slot=2) is not None:
            try:
                p2 = chains_model.system_tun_port(slot=2)
            except TypeError:
                p2 = int(chains_model._system_tun_setting()["port2"])
            _chain2, changed2 = chains_model.ensure_system_tun_chain(
                data, nodes, port=p2, create=False, slot=2)
            if changed2:
                self.log(f"system_tun: main node 2 synced (port :{p2})")
                changed_any = True
        for rslot in getattr(chains_model, "RESERVE_SLOTS", (1, 2)):
            rc = chains_model.reserve_chain(data, rslot)
            if rc is not None:
                apply_rsv = getattr(chains_model, "apply_reserve_mode", None)
                if callable(apply_rsv) and apply_rsv(data, rc, nodes, slot=rslot):
                    self.log(f"reserve: reserve node {rslot} mode synced")
                    changed_any = True
        if changed_any:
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

    def restart_chains(self, cids, why: str = "reason=speed_preset: the speed preset of ⚙ applied") -> list:
        """Restart the xray of these chains (the plain one / the front and every unit) on the next step - on the step
        thread, never here (POST /api/settings/chains_speed/apply: a new observatory interval of the speed preset
        is taken only by a new start). Connections of those chains drop for a moment. -> the ids queued."""
        ids = [str(c) for c in (cids or []) if str(c or "").strip()]
        if not ids:
            return []
        with self._lock:
            self.__dict__.setdefault("_restart_req", set()).update(ids)
            for c in ids:
                self._restart_why[c] = why
                self._force.add(c)
                self._retry_at.pop(c, None)
                self._fails.pop(c, None)
                self._reset_dead_exit_streak(c)
                self._note_chain_pick(c)
        self.wake()
        return ids

    def _take_restart(self, cid: str) -> bool:
        """A restart_chains() request of `cid`: its sig is dropped (the plain chain starts again) and its runner of
        sub-chains is stopped (units.keep starts the front and the units again) - on the step thread."""
        with self._lock:
            req = self.__dict__.get("_restart_req")
            if not req or cid not in req:
                return False
            req.discard(cid)
        self.sigs.pop(cid, None)
        try:
            if self.units.has(cid):
                self.units.stop(cid)
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: restart: {type(e).__name__}: {e}")
        self.log(f"{cid}: restart requested - {self._restart_why.get(cid) or 'reason=restart'}")
        return True

    def _keep_up(self, data: dict, chain: dict, nodes: list, apps) -> None:
        cid = chain["id"]
        if chains_model.main_slot(chain) == 2 and not chains_model.main2_enabled():
            if self.is_running(cid):
                self._stop_chain(cid)
                self.bridges.release(cid)
                self._sv().clear_source(cid)
            self._put(cid, running=False)
            return
        self._check_user_edit_streak_reset(cid, chain)
        self._take_restart(cid)
        with self._lock:
            forced = cid in self._force
            self._force.discard(cid)
        self._healthy_now[cid] = not forced and self._healthy(cid)
        service = chains_model.is_service(chain)
        carrier_hop = bool(chain.get("hops") and chains_model.is_carrier_hop(chain["hops"][0]))
        left = False
        try:                                           # the donors given for other hops / no longer allowed go
            self._donor_sync(cid, chain, data=data)
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: donor: {type(e).__name__}: {e}")
        if service and not carrier_hop:                # On-Bridge of a node: the bridge pool follows NODE_LIST
            with self._pick_lock:
                chain = self._sync_pool(self._fresh(data), chains_model.find(data, cid) or chain, nodes)
        # Auto node-hop occupied by another chain or put on Watcher pause/stoplist: bypass backoff once so the
        # chain switches to the next free pool proxy immediately instead of sitting blocked for up to 300 s.
        _nh_ni, _nh_sid, _nh_issue, _nh_can = self._node_hop_issue(data, chain, nodes)
        _nh_seen = self.__dict__.setdefault("_nh_repick_seen", {})
        if _nh_issue and _nh_can:
            nh_bypass = _nh_seen.get(cid) != _nh_sid
            _nh_seen[cid] = _nh_sid
        else:
            _nh_seen.pop(cid, None)
            nh_bypass = False
        if chains_failover.runs_front(chain) and not chains_failover.has_openvpn(chain, nodes):
            # failover sub-chains (15.8 C): the front and the units; never for OpenVPN (10.11.2026); "Главный ∥ мост"
            # of a chain without subs - the front with its main unit alone (chains_failover.solo_front, 18.11.2026)
            self._stop_plain(cid)                      # the public ports go to the front
            if forced or nh_bypass or self.clock() >= self._retry_at.get(cid, 0.0):
                self.units.keep(data, chain, nodes, apps, forced or nh_bypass)
            self.units.exit_ip(cid)
            return
        if self.units.has(cid):                        # the last sub-chain was removed: the plain chain again
            self.units.stop(cid)
        self._clear_units_state(cid)                   # also drop stale units/active loaded from state.json
        now = self.clock()
        if carrier_hop:
            # Bridgeless On-Bridge: hop 1 is a carrier chain ("@main" / "@reserve" / "@reserve2"),
            # resolved directly to its local SOCKS port without proxy candidate/claim/geo-block/repick logic.
            self.bridges.release(cid)
            if not forced and now < self._retry_at.get(cid, 0.0):
                self._put(cid, running=self.is_running(cid))
                return
            if not chain.get("port"):
                node_ports = [p for p in (_port(n) for n in nodes) if p]
                with self._pick_lock:
                    self._fresh(data)
                    chains_model.allocate_port(data, cid, node_ports, self.port_free)
                    self._save_data(data)
                self._notify()
                chain = chains_model.find(data, cid) or chain
            via, carrier_err = self._resolve_carrier_via(data, chain)
            if not via:
                if self.is_running(cid):
                    self._stop_chain(cid)
                self._put(cid, ok=False, hops=[False] + [None] * (len(chain["hops"]) - 1), via=None,
                          running=False, at=self.now_text(), ping_ms=None)
                if service:                            # strict: the node waits on the chain bridge, never direct
                    got = self._exit_node(data, chain, nodes, start=False, apps=apps)
                    if isinstance(got, str):
                        carrier_err += f"; {got}"
                self._failed(cid, carrier_err, CARRIER_RETRY_CAP_S)
                return
            on_fb = False
            on_donor = False
        else:
            self.__dict__.get("_carrier_override", {}).pop(cid, None)
            self.__dict__.get("_carrier_primary_ok", {}).pop(cid, None)
            candidates = list(chains_model.hop1_candidates(chain, nodes, apps) or [])
            if service and chain["hops"][0].get("ref") not in self._pool(chain, nodes):
                candidates, left = [], True                # the bridge left the pool: not used, not started, repick now
            held = self._hop1_hold(chain)
            if held:                                       # the Watcher holds the auto hop's bridge (19.11.2026): out of
                candidates, left = [], True                # the pool for the hold - not used, not started, repick now
            with self._pick_lock:                          # the bridges the other chains hold NOW
                chain = chains_model.find(self._fresh(data), cid) or chain
                taken = chains_model.bridge_taken(data, chain, str(chain["hops"][0].get("ref") or ""), nodes)
                # one bridge - one unit / plain hop 1 over every chain the mod keeps up (BridgeClaims, 17.11.2026); a
                # manual hop 1 claims it too (others never take it) and rides it whatever happens
                busy = "" if taken else self._claim_hop1(chain)
            if taken or busy:                              # a favorites bridge held by a chain that outranks this one
                candidates, left = [], True                # (decision of the user 10.11.2026): repick a free one now
            self._start_stopped(chain, candidates, nodes, apps)
            self._start_hop0_parallel(chain, nodes, apps)
            now = self.clock()
            first_left = left and cid not in self._pool_left        # once: not again on every step while it waits
            if left:
                self._pool_left.add(cid)
            else:
                self._pool_left.discard(cid)
            if not forced and not first_left and not nh_bypass and now < self._retry_at.get(cid, 0.0):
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
            h0_cur = (chain.get("hops") or [{}])[0]
            ref0_cur = str(h0_cur.get("ref") or "")
            avoid_cooled_cur = bool(
                not hold and ref0_cur and chains_model.hop_auto(h0_cur) and not h0_cur.get("lock")
                and (
                    ref0_cur in self._bad(cid)
                    or (self._is_hop1_cooled_down(ref0_cur) and self.state_of(cid).get("ok") is not True)
                )
            )
            via = None if (hold or avoid_cooled_cur) else self._pick_via(cid, [c for c in candidates if c[2]])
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
                    if not via and avoid_cooled_cur and ref0_cur not in self._bad(cid):
                        via = self._pick_via(cid, [c for c in candidates if c[2]])
                    if not via:                            # lean startup: the rest of the pool is not kept up
                        self._start_on_demand(data, chain, nodes, apps)
                if not via and own_sets:                   # the whole own pool is dead: the direct set, in memory only
                    via = self._fallback_via(data, chain, nodes, apps)
                    on_fb = bool(via)
                    if on_fb and not hold:
                        self._fb_recheck_at[cid] = self.clock() + FALLBACK_RECHECK_S
            on_donor = False
            if not hold and self._donor_recipient(chain):
                # (в) the donor "вне очереди" (§2.3, mode "via"): only after the re-pick of hop 1 and the main node's
                # fallback direct set found nothing; a memory-only loan as _fb_sid (no ref, no claim)
                try:
                    via, on_donor = self._donor_via(data, chain, nodes, apps, via)
                except Exception as e:                     # noqa: BLE001 - never costs the chain
                    self.log(f"{cid}: donor: {type(e).__name__}: {e}")
                on_fb = on_fb and not on_donor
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
                ref1 = str(chain["hops"][0].get("ref") or "")
                if held and self.is_running(cid):
                    self.log(f"{cid}: bridge1 {ref1} - {held}, no other live bridge in the pool: the chain is stopped"
                             " (the held node is out of the auto-pick pool until the hold ends); reason=watcher_hold")
                    self._stop_chain(cid)                  # never kept on a held node
                self._put(cid, running=self.is_running(cid))
                all_busy = self._all_busy(data, chain, nodes, apps)
                geo = (f"bridge1: {blocked[0][1]} - нет разрешённого живого моста"
                       if blocked and blocked[0][0] == 0 else
                       f"bridge1: {ref1} - {held}: узел вне пула автоподбора, другого живого моста нет" if held else
                       f"bridge1: {taken} - нет свободного живого моста из наборов избранного" if taken else
                       f"bridge1: {busy} - {chains_units.ALL_BUSY}" if busy and all_busy else
                       f"bridge1: {busy} - нет свободного живого моста" if busy else
                       f"bridge1: {chains_units.ALL_BUSY}" if all_busy else "")
                if service:                                # strict: the node waits on the chain bridge, never direct
                    why = geo or self._no_bridge(chain, nodes, apps, dead, left)
                    got = self._exit_node(data, chain, nodes, start=False, apps=apps)
                    if isinstance(got, str):
                        why += f"; {got}"
                    # the On-Bridge of a WireGuard node (WorkProxy :1030): no long backoff - the next live bridge soon
                    self._failed(cid, why, SHARED_RETRY_S if chains_model.shares_bridges(chain, nodes) else None)
                    return
                self._failed(cid, geo or chains_model.hop1_problem(chain, nodes, apps, dead), self._donor_cap(cid))
                return
        if (chains_model.hop_fast(chain["hops"][0]) and not on_fb and not on_donor   # fastest pick of hop 1 (09.11.2026)
                and not (self._healthy_now.get(cid)
                         and self.clock() - self._fast_meas_at.get(cid, -1e18) < FAST_HOLD_S)):
            self._fast_meas_at[cid] = self.clock()   # measured every FAST_HOLD_S while up (19.11.2026: every step)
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
            got = self._exit_node(data, chain, nodes, apps=apps)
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
        try:
            chain = self._rotate_hop0_parallel_sets(data, chain, nodes, apps)
        except Exception as e:                             # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: parallel sets hop 1: {type(e).__name__}: {e}")
        par = self.parallel_members(chain, nodes, apps, ni, socket_ports, private_cur)
        # private AmneziaWG copies of reserved hops: the hop itself, its AmneziaWG candidates, and parallel members
        private_cand = {(i, j) for i, items in cands.items() if chains_model.hop_reserve(chain["hops"][i])
                        for j, (sid, _u) in enumerate(items) if _proto(nodes, sid) == "amneziawg"}
        private_par = {(i, j) for i, items in par.items() if i >= 1 and chains_model.hop_reserve(chain["hops"][i])
                       for j, (sid, u) in enumerate(items)
                       if _proto(nodes, sid) == "amneziawg" and not str(u or "").startswith(SOCKET_SCHEME)}
        extra = {"socket_ports": dict(socket_ports)} if socket_ports else {}   # only when used (older runtimes)
        priv_sig = [f"{i}:{u}" for i, (_s, u) in sorted(private_cur.items())]
        priv_sig += [f"{i}:p:{par[i][j][0]}:{par[i][j][1]}" for i, j in sorted(private_par)]
        if priv_sig:
            extra["private"] = priv_sig
        if bridge_dests:                               # the node hop's server: a changed link restarts the chain
            extra["bridge_dests"] = dict(bridge_dests)
        if par:                                        # "Резервный узел" in parallel: a member added / gone restarts
            dons = {i: (self._donor_of(cid, str(i)) or {}).get("sid") for i in par}
            extra["parallel_urls"] = [
                f"{i}:main:{sid}:{u}" if (i == 0 and sid in MAIN_PAR_IDS)
                else f"{i}:donor:{sid}:{u}" if (j == len(items) - 1 and sid == dons.get(i))
                else f"{i}:{sid}:{u}"
                for i, items in sorted(par.items())
                for j, (sid, u) in enumerate(items)
            ]
        sig = self.rt.signature(sig_chain(chain), via, urls, exit_port=exit_p, bridge_port=bridge, node_hop=ni or None,
                                candidate_urls=cand_urls, **extra)
        restarted = False
        priv_dead = self._privates_dead(cid)
        if priv_dead:                  # a private mihomo died: the chain starts again with it
            self.log(f"{cid}: a private AmneziaWG copy exited - restart; reason=proc_exit")
            self._restart_why[cid] = "reason=proc_exit: a private AmneziaWG copy exited"
            self.sigs.pop(cid, None)
        need_restart = not self.is_running(cid) or self.sigs.get(cid) != sig
        if need_restart and self.is_running(cid) and not priv_dead:
            parts = self._plain_parts(sig_chain(chain), via, urls, exit_p, bridge, ni, cand_urls, extra)
            if (
                cid not in self._force
                and self._is_main_tun_chain(chain)
                and self.state_of(cid).get("ok") is True
                and self._is_reserve_only_sig_diff(self.sig_parts.get(cid) or {}, parts)
            ):
                deferred = self.__dict__.setdefault("_deferred_main_sig", {})
                if deferred.get(cid) != sig:
                    deferred[cid] = sig
                    self.log(
                        f"{cid}: deferred reserve-only restart while main TUN chain is healthy "
                        f"({chains_units._diff(self.sig_parts.get(cid) or {}, parts)}); reason=skip_destructive_on_main"
                    )
                need_restart = False
        if need_restart:
            self.__dict__.get("_deferred_main_sig", {}).pop(cid, None)
            parts = self._plain_parts(sig_chain(chain), via, urls, exit_p, bridge, ni, cand_urls, extra)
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
            run_par: dict = {}
            par_ports: dict = {}
            par_main_port = 0
            for i, items in sorted(par.items()):
                p0 = self.rt.free_port()
                members = []
                for j, (sid, url) in enumerate(items):
                    if (i, j) in private_par:
                        mport = self.rt.free_port()
                        launch.append((i, f"{i + 1}-p{j + 1}", url, mport, False))
                        url = f"{SOCKET_SCHEME}{mport}"
                    members.append((sid, url, self.rt.free_port()))
                spec: dict = {"probe": p0, "members": [(url, pp) for _s, url, pp in members]}
                if i == 0 and items and items[0][0] == MAIN_PAR_ID and chains_model.parallel_main(chain):
                    spec["parallel_main"] = True
                    try:
                        par_main_port = int(str(items[0][1]).split(":", 1)[1])
                    except (ValueError, IndexError):
                        par_main_port = 0
                run_par[i] = spec
                own_ref = str(chain["hops"][i].get("ref") or "")
                if i == 0 and self._has_carrier_hop0(chain):
                    own_ref = self.__dict__.get("_carrier_override", {}).get(cid) or own_ref
                par_ports[i] = [(own_ref, p0)] + [(sid, pp) for sid, _u, pp in members]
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
                        dest = _runtime().server_dest(item[2])
                        bucket = rdests.setdefault(item[0], [])
                        if dest not in bucket:
                            bucket.append(dest)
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
            if par_main_port:
                self.__dict__.setdefault("_par_main_ports", {})[cid] = par_main_port
            else:
                self.__dict__.get("_par_main_ports", {}).pop(cid, None)
            prev_via = self.via.get(cid)
            was_started_before = (old is not None) or (cid in self._boot_started)
            self.via[cid] = via
            if prev_via and via and int(prev_via) != int(via):
                self._reset_dead_exit_streak(cid)
            if launch:
                hop0_via_ports = self._build_hop0_via_ports(cid, via, par.get(0) or [], nodes)
                why = self._start_privates(
                    cid, launch, rbridges, len(chain["hops"]),
                    hop0_via_ports=hop0_via_ports if len(hop0_via_ports) >= 2 else None,
                )
                if why:
                    self._stop_chain(cid)
                    self._put(cid, ok=False, via=via, running=False, at=self.now_text(), ping_ms=None)
                    self._failed(cid, why)
                    return
            restarted = True
            if was_started_before:
                self._note_chain_pick(cid)
            self._ip_at.pop(cid, None)
            self.boot_started(cid)
            self.log(f"{cid}: started via :{via} on :{chain['port']}"
                     + (f", node hop {ni + 1} :{exit_p}, bridge :{bridge}" if exit_p else "")
                     + "".join(f", socket hop {i + 1} :{p}" for i, p in sorted(socket_ports.items()))
                     + (f", private AmneziaWG: {len(launch)}" if launch else "") + f"; {why}")
            if exit_p and not self._in_dead_exit_backoff(cid):  # its WireGuard session died with the old chain process
                self._restart_exit_node(str(chain["hops"][ni].get("ref") or ""), int(exit_p),
                                        why=f"the chain restarted ({why})", cid=cid)
        self._put(cid, reserved=sorted(s for s, c in self._reserved.items() if c == cid))
        if restarted or not self._healthy_now.get(cid) or self._privates_dead(cid):
            self._checked_at[cid] = self.clock()
            with self._lock:
                self._trig.discard(cid)
            self._check(cid, chain, via, restarted, hosts=_app_hosts(apps, cid))
            ok_now = self.state_of(cid).get("ok") is True
        else:
            ok_now = True                             # up and checked within HEALTHY_RECHECK_S: no probe (trigger model)
        if not ok_now or restarted or self.clock() - self._par_at.get(cid, -1e18) >= RESERVE_RECHECK_S:
            self._par_at[cid] = self.clock()          # the reserve members: on a failure / restart, else rarely
            self._probe_parallel(cid)

    def _build_hop0_via_ports(self, cid: str, via: Optional[int], par0_items: list, nodes: list) -> list[int]:
        """Build ordered local SOCKS5 upstream ports for PrivateAWG / UdpBridgeMux on hop 0.
        Keeps primary `via` first when running/valid, and includes only additional parallel hop-0
        ports whose backing nodes/carriers are running and not in hold/failed/bad state."""
        by_sid = {str(n.get("sid") or ""): n for n in (nodes or []) if isinstance(n, dict) and n.get("sid")}
        by_port = {int(_port(n)): n for n in (nodes or []) if isinstance(n, dict) and _port(n)}
        out: list[int] = []

        if via is not None:
            try:
                vp = int(via)
            except (TypeError, ValueError):
                vp = 0
            if 1 <= vp <= 65535:
                pnode = by_port.get(vp)
                if pnode is None or (bool(pnode.get("running")) and not pnode.get("transitioning")):
                    out.append(vp)

        bad_sids = self._bad(cid) | self._par_set_bad_now(cid, 0)
        st = self.state_of(cid)
        par0_rows = (st.get("par") or {}).get("0") or []
        prev_par_dead = {
            str(r.get("sid") or "")
            for r in par0_rows
            if isinstance(r, dict) and r.get("ok") is False and r.get("sid")
        }
        rsvs = self._rsvs()
        step_data = self.__dict__.get("_step_data")

        for sid, raw_u in (par0_items or []):
            txt = str(raw_u or "").strip()
            if not txt.lower().startswith(SOCKET_SCHEME):
                continue
            try:
                mp = int(txt[len(SOCKET_SCHEME):])
            except ValueError:
                continue
            if not (1 <= mp <= 65535) or mp in out:
                continue
            sid_s = str(sid or "")
            if sid_s in MAIN_PAR_IDS or self._reserve_slot(sid_s):
                ccid = self._carrier_chain_id(step_data, sid_s)
                if ccid:
                    cst = self.state_of(ccid)
                    if cst and (not cst.get("running") or cst.get("ok") is False):
                        continue
                out.append(mp)
                continue
            node = by_sid.get(sid_s) if sid_s else by_port.get(mp)
            if node is None or not node.get("running") or node.get("transitioning"):
                continue
            if node.get("ok") is False or bool(node.get("error")) or bool(node.get("failed")):
                continue
            nsid = sid_s or str(node.get("sid") or "")
            if nsid and (
                chains_model.watcher_hold(nsid)
                or nsid in bad_sids
                or nsid in prev_par_dead
            ):
                continue
            out.append(mp)
        return out

    # ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
    def parallel_members(self, chain: dict, nodes: list, apps, ni: int, socket_ports: Optional[dict] = None,
                         private: Optional[dict] = None, hop1: bool = True, first_only: bool = False,
                         donor_key: Optional[str] = None) -> dict:
        """{hop index: [(sid, url | "socket:<port>"), ...]} - the parallel reserve nodes the chain runs now
        (chains_model.hop_parallel of every hop chains_model.parallel_problem allows - any hop of the row, 18.11.2026;
        nothing with settings "parallel_nodes" off): hop 1 (a proxy / an app group; `hop1` False - not even it) - a
        RUNNING node through its socket (a stopped one is started and joins the next start; a bridge another chain
        holds is left out); hops 2..N - the URL (NODE_CONF) of a VLESS / WireGuard / SOCKS5 proxy dialled through the
        level before, and next to the node hop / a socket / reserved hop (chains_model.own_process_member) a node of
        its own process through its socket (started when stopped). The node hop, a socket hop, a reserved hop keep
        their own outbound as member 0. A member without a socket / URL now is left out (the level runs with the
        rest). `socket_ports` / `private` / `ni` - kept for the callers (no longer exclude a hop). `first_only` -
        hop 1 alone (chains_units: every failover unit's OWN list, called with chains_failover.unit_chain).
        The donor "вне очереди" (RESERVE2_DONOR_CONTRACT.md §2.3) of a level is its LAST member (after the own proxy
        and reserves 1..3; also with "parallel_nodes" off): key "<hop index>", hop 1 of a unit - `donor_key`
        ("u:<unit id>"); never a BridgeClaims check (a loan, the holder stays)."""
        out: dict = {}
        hops = chain.get("hops") or []
        by_sid = {str(n.get("sid") or ""): n for n in nodes or []}
        cid = str(chain.get("id") or "")
        # the card "Резервный узел" (18.11.2026): a level without its own list takes the global pool's reserves when
        # settings "reserve_pool" "default_all" is on (chains_model.pool_levels; {} - off); "Резервный узел 2"
        # (§1.3) - the slots with their default_all, in order
        rsvs = self._rsvs()
        rsv = rsvs.get(1)                               # the reserve chain of this step (False - none, None - unknown)
        data = self.__dict__.get("_step_data")
        try:
            try:
                levels = chains_model.pool_levels(chain, nodes, apps, rsv=rsv, rsvs=rsvs, data=data)
            except TypeError:                          # an older model: slot 1 only
                levels = chains_model.pool_levels(chain, nodes, apps, rsv=rsv)
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: reserve pool: {type(e).__name__}: {e}")
            levels = {}
        for i, h in enumerate(hops):
            if (i == 0 and not hop1) or (i > 0 and first_only):
                continue
            sids = chains_model.hop_parallel(h) or list(levels.get(i) or [])
            has_carrier0 = (i == 0 and self._has_carrier_hop0(chain))
            ov_ref = (self.__dict__.get("_carrier_override", {}).get(cid) or "") if has_carrier0 else ""
            if has_carrier0:
                for cref in self._carrier_candidates(chain):
                    if cref not in sids:
                        sids.append(cref)
            if ov_ref:
                primary_ref = str(h.get("ref") or "")
                sids = [s for s in sids if s != ov_ref]
                if primary_ref and primary_ref != ov_ref and primary_ref not in sids:
                    sids.append(primary_ref)
            elif h.get("kind") == "proxy" and h.get("ref"):
                sids = [s for s in sids if s != str(h.get("ref") or "")]
            items = []
            if sids and not chains_model.parallel_problem(chain, i):
                items = self._level_members(chain, i, h, sids, rsvs, by_sid, nodes, apps, skip_ref=ov_ref)
            active_h0 = ov_ref or str(h.get("ref") or "")
            bridgeless_non_main = (
                chains_model.is_bridgeless_onbridge(chain)
                and active_h0 not in MAIN_PAR_IDS
            )
            if i == 0 and hop1 and (not ni or bridgeless_non_main):
                m_legs = self._via_main_ports(chain, data, nodes)
                if m_legs:
                    ins = 0
                    for mref, mport in m_legs:
                        if mref == active_h0:
                            continue
                        if all(s != mref for s, _u in items):
                            items.insert(ins, (mref, f"{SOCKET_SCHEME}{mport}"))
                            ins += 1
            if (i == 0 and hop1 and not has_carrier0
                    and not chains_model.is_system_tun(chain)
                    and not chains_model.is_reserve_chain(chain)
                    and not chains_model.parallel_main(chain)
                    and not chains_model.tun_bypass(chain)):
                tm_legs = self._via_main_ports(chain, data, nodes, for_through_main=True)
                if len(tm_legs) >= 2:
                    ins = 0
                    for mref, mport in tm_legs:
                        if all(s != mref for s, _u in items):
                            items.insert(ins, (mref, f"{SOCKET_SCHEME}{mport}"))
                            ins += 1
            key = donor_key if (i == 0 and donor_key) else (None if first_only else str(i))
            got = self._donor_member(chain, i, key, by_sid, nodes, apps) if key else None
            if got and all(s != got[0] for s, _u in items):
                items.append(got)                      # LAST: the own proxy and reserves 1..3 go first
            if items:
                out[i] = items
        return out

    @staticmethod
    def _has_carrier_hop0(chain: Optional[dict]) -> bool:
        """True when hop 0 of `chain` is a virtual carrier ref ('@main'/'@main2'/'@reserve'/'@reserve2'),
        covering both bridgeless On-Bridge chains and Main Node chains riding Reserve carriers."""
        hops = (chain or {}).get("hops") or []
        return bool(hops and chains_model.is_carrier_hop(hops[0]))

    def _chains_main_port(self) -> int:
        """Active Main Node SOCKS port for other chains riding Main Node (follows chains_slot unless custom injected)."""
        custom = self.__dict__.get("_custom_system_tun_port")
        if custom is not None:
            return int(custom() or 0)
        if "_custom_system_tun_port" not in self.__dict__:
            fn = self.__dict__.get("system_tun_port")
            if fn is not None and fn is not chains_model.system_tun_port:
                return int(fn() or 0)
        fn = getattr(chains_model, "chains_main_port", None) or chains_model.system_tun_port
        return int(fn() or 0)

    def _carrier_chain_id(self, data: Optional[dict], ref: str) -> str:
        ref = str(ref or "")
        if ref == MAIN_PAR_ID:
            main_fn = getattr(chains_model, "chains_main_chain", None) or chains_model.system_tun_chain
            mc = main_fn(data) if data is not None else None
            return str(mc.get("id") or "") if isinstance(mc, dict) else ""
        if ref == MAIN2_PAR_ID:
            mc2 = chains_model.system_tun_chain(data, slot=2) if data is not None else None
            return str(mc2.get("id") or "") if isinstance(mc2, dict) else ""
        slot = self._reserve_slot(ref)
        if slot:
            rc = self._rsvs().get(slot)
            if not isinstance(rc, dict) and data is not None:
                rc = chains_model.reserve_chain(data, slot)
            return str(rc.get("id") or "") if isinstance(rc, dict) else ""
        return ""

    def _carrier_is_dead(self, data: Optional[dict], ref: str) -> bool:
        ccid = self._carrier_chain_id(data, ref)
        if not ccid:
            return False
        cst = self.state_of(ccid)
        return bool(cst and (cst.get("running") is False or cst.get("ok") is False))

    def _carrier_port(self, data: Optional[dict], ref: str) -> tuple[Optional[int], str]:
        """Resolve a single virtual carrier ref ('@main' / '@main2' / '@reserve' / '@reserve2') to its local SOCKS port."""
        ref = str(ref or "")
        if ref == MAIN_PAR_ID:
            try:
                st_on = bool(chains_model.system_tun_on())
            except Exception:                          # noqa: BLE001
                st_on = False
            main_fn = getattr(chains_model, "chains_main_chain", None) or chains_model.system_tun_chain
            main = main_fn(data) if data is not None else None
            try:
                mport = self._chains_main_port()
            except Exception:                          # noqa: BLE001
                mport = 0
            if not st_on or main is None or not (1 <= mport <= 65535):
                return None, "Главный узел выключен / нет порта"
            return mport, ""
        if ref == MAIN2_PAR_ID:
            try:
                m2_on = bool(chains_model.main2_enabled())
            except Exception:                          # noqa: BLE001
                m2_on = False
            main2 = chains_model.system_tun_chain(data, slot=2) if data is not None else None
            mport2 = 0
            try:
                mport2 = int(chains_model.system_tun_port(slot=2) or 0)
            except Exception:                          # noqa: BLE001
                mport2 = 0
            if not (1 <= mport2 <= 65535) and isinstance(main2, dict):
                mport2 = int(main2.get("port") or 0)
            if not m2_on or main2 is None or not (1 <= mport2 <= 65535):
                return None, "Главный узел 2 выключен / нет порта"
            return mport2, ""
        slot = self._reserve_slot(ref)
        if slot:
            rsvs = self._rsvs()
            rc = rsvs.get(slot)
            if rc is None and data is not None:
                rc = chains_model.reserve_chain(data, slot) or False
            try:
                enabled = bool(chains_model.reserve_settings(slot).get("enabled"))
            except Exception:                          # noqa: BLE001
                enabled = True
            port = int(rc.get("port") or 0) if isinstance(rc, dict) else 0
            if not enabled or not isinstance(rc, dict) or not (1 <= port <= 65535):
                msg = ("Резервный узел выключен / нет порта" if slot == 1
                       else "Резервный узел 2 выключен / нет порта")
                return None, msg
            return port, ""
        return None, f"bridge1: неизвестный несущий узел {ref}"

    def _carrier_candidates(self, chain: dict) -> list[str]:
        """Ordered carrier refs configured on hop 1 of a carrier-backed chain (primary first, then parallel;
        automatically adds '@main2' alongside '@main' when Main 2 is enabled)."""
        h0 = (chain.get("hops") or [{}])[0]
        out: list[str] = []
        primary = str(h0.get("ref") or "")
        if chains_model.is_carrier_ref(primary):
            out.append(primary)
        for sid in chains_model.hop_parallel(h0):
            if chains_model.is_carrier_ref(sid) and sid not in out:
                out.append(sid)
        non_mr = not chains_model.is_system_tun(chain) and not chains_model.is_reserve_chain(chain)
        if chains_model.parallel_main(chain) and MAIN_PAR_ID not in out:
            out.append(MAIN_PAR_ID)
        if non_mr and (MAIN_PAR_ID in out or MAIN2_PAR_ID in out):
            data = self.__dict__.get("_step_data")
            try:
                m2_on = bool(chains_model.main2_enabled())
            except Exception:                          # noqa: BLE001
                m2_on = False
            if MAIN_PAR_ID in out and MAIN2_PAR_ID not in out and m2_on:
                if data is None or chains_model.system_tun_chain(data, slot=2) is not None:
                    out.append(MAIN2_PAR_ID)
            if MAIN2_PAR_ID in out and MAIN_PAR_ID not in out:
                if data is None or chains_model.system_tun_chain(data, slot=1) is not None:
                    out.append(MAIN_PAR_ID)
        return out

    def _resolve_carrier_via(self, data: dict, chain: dict) -> tuple[Optional[int], str]:
        """Local SOCKS port of a carrier hop ('@main' / '@main2' / '@reserve' / '@reserve2'),
        honoring memory-only carrier failover overrides and skipping explicitly dead carriers when a live alt exists."""
        cid = str(chain.get("id") or "")
        primary = str(((chain.get("hops") or [{}])[0]).get("ref") or "")
        ov_map = self.__dict__.setdefault("_carrier_override", {})
        ov_ref = ov_map.get(cid)
        if ov_ref:
            port, _err = self._carrier_port(data, ov_ref)
            if port and not self._carrier_is_dead(data, ov_ref):
                return port, ""
            ov_map.pop(cid, None)
            self.__dict__.get("_carrier_primary_ok", {}).pop(cid, None)
        port, err = self._carrier_port(data, primary)
        if port and not self._carrier_is_dead(data, primary):
            return port, ""
        # Primary carrier is off, has no port, or is explicitly down: fail over to a live parallel carrier
        for alt in self._carrier_candidates(chain):
            if alt == primary:
                continue
            alt_port, _alt_err = self._carrier_port(data, alt)
            if alt_port and not self._carrier_is_dead(data, alt):
                ov_map[cid] = alt
                return alt_port, ""
        if port:
            return port, ""
        for alt in self._carrier_candidates(chain):
            if alt == primary:
                continue
            alt_port, _alt_err = self._carrier_port(data, alt)
            if alt_port:
                ov_map[cid] = alt
                return alt_port, ""
        return None, err

    def _via_main_ports(self, chain: dict, data: Optional[dict] = None, nodes: Optional[list] = None,
                        *, for_through_main: bool = False) -> list[tuple[str, int]]:
        """Ordered [(carrier_ref, port), ...] of Main Node carrier legs for a non-Main chain:
        - parallel_main: [('@main', p1)] or [('@main', p1), ('@main2', p2)] when Main 2 is enabled & alive;
        - for_through_main=True: [('@main', p1), ('@main2', p2)] only when both Main 1 and Main 2 are enabled & alive."""
        if not chain or chains_model.is_system_tun(chain):
            return []
        if for_through_main:
            if chains_model.is_reserve_chain(chain) or chains_model.tun_bypass(chain) or chains_model.parallel_main(chain):
                return []
        else:
            if not chains_model.parallel_main(chain):
                return []
        try:
            if not chains_model.system_tun_on():
                return []
        except Exception:                              # noqa: BLE001
            return []
        if data is None:
            data = self.__dict__.get("_step_data")
        if data is None and callable(self.__dict__.get("load")):
            try:
                data = self.load()
            except Exception:                          # noqa: BLE001
                data = None
        if data is None:
            return []
        main_fn = getattr(chains_model, "chains_main_chain", None) or chains_model.system_tun_chain
        main = main_fn(data)
        cid = str(chain.get("id") or "")
        if main is None or (cid and str(main.get("id") or "") == cid):
            return []
        reach = getattr(chains_model, "_main_reach_problem", None)
        if reach is not None:
            try:
                if reach(data, chain):
                    return []
            except Exception:                          # noqa: BLE001
                return []
        if cid and nodes:
            by_sid = {str(n.get("sid") or ""): n for n in nodes if isinstance(n, dict)}
            for sid in chains_model.system_tun_current_sids(data):
                cb = chains_model.chain_bridge_of(by_sid.get(sid))
                if cb and str(cb.get("chain") or "") == cid:
                    return []
        legs: list[tuple[str, int]] = []
        try:
            p1 = self._chains_main_port()
        except Exception:                              # noqa: BLE001
            p1 = 0
        if 1 <= p1 <= 65535:
            legs.append((MAIN_PAR_ID, int(p1)))
        p2, _err2 = self._carrier_port(data, MAIN2_PAR_ID)
        if p2 and 1 <= int(p2) <= 65535 and all(p != int(p2) for _r, p in legs):
            if not self._carrier_is_dead(data, MAIN2_PAR_ID):
                legs.append((MAIN2_PAR_ID, int(p2)))
        elif p2 and 1 <= int(p2) <= 65535 and len(legs) == 1 and legs[0][1] == int(p2):
            # chains_slot == 2: @main resolved to port2; also add Main 1 as secondary leg when alive
            m1 = chains_model.system_tun_chain(data, slot=1)
            p1_alt = int((m1 or {}).get("port") or 0) if isinstance(m1, dict) else 0
            if 1 <= p1_alt <= 65535 and p1_alt != int(p2):
                legs.append((MAIN2_PAR_ID, p1_alt))
        if for_through_main and len(legs) < 2:
            return []
        return legs

    def _parallel_main_port(self, chain: dict, data: Optional[dict] = None, nodes: Optional[list] = None) -> int:
        """Local SOCKS port of the primary Main Node for ordinary chains with `parallel_main` on hop 1, 0 when off /
        missing / would form a cycle."""
        legs = self._via_main_ports(chain, data, nodes)
        return legs[0][1] if legs else 0

    def _rsvs(self) -> dict:
        """{slot: the reserve chain | False | None} of this step (slot 1 - self.reserve_rc, as before)."""
        rsvs = dict(self.__dict__.get("reserve_rcs") or {})
        if "reserve_rc" in self.__dict__ or 1 not in rsvs:
            rsvs[1] = self.__dict__.get("reserve_rc")
        return rsvs

    def _reserve_slot(self, sid: str) -> int:
        try:
            return int(chains_model.slot_of_id(sid) or 0)
        except AttributeError:                         # an older model: "@reserve" only
            return 1 if sid == chains_model.RESERVE_ID else 0

    def _level_members(self, chain: dict, i: int, h: dict, sids: list, rsvs: dict, by_sid: dict, nodes: list,
                       apps, skip_ref: str = "") -> list:
        cid = str(chain.get("id") or "")
        data = self.__dict__.get("_step_data")
        items = []
        active_ref = skip_ref or (str(h.get("ref") or "") if h.get("kind") == "proxy" else "")
        for sid in sids:
            if active_ref and sid == active_ref:
                continue
            if sid in MAIN_PAR_IDS:
                mport, _merr = self._carrier_port(data, sid)
                if mport:
                    items.append((sid, f"{SOCKET_SCHEME}{mport}"))
                continue
            slot = self._reserve_slot(sid)
            if slot:
                # "@reserve" / "@reserve2" (18.11.2026, §1.3): the chain "Резервный узел <slot>" through its local SOCKS
                # port (no dialerProxy - it is a path of its own, any level); never its own reserve / a cycle (through
                # the main node, Р1 <-> Р2); no port yet - left out; the reserve chain down - the port does not
                # answer, the member is dead
                rc = rsvs.get(slot)
                port = int(rc.get("port") or 0) if isinstance(rc, dict) else 0
                if port and not self._reserve_problem(chain, rc, slot, data):
                    items.append((sid, f"{SOCKET_SCHEME}{port}"))
                continue
            node = by_sid.get(sid)
            own_proc = node is not None and str(node.get("proto") or "") not in chains_model.CHAIN_PROTOS
            if (i >= 1 and chains_model.hop_reserve(h) and node is not None
                    and str(node.get("proto") or "") == "amneziawg"):
                if self.__dict__.get("_reserved", {}).get(sid) != cid:
                    continue
                conf = self.host.node_conf(sid)
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if url:
                    items.append((sid, url))
                continue
            if i == 0 or (own_proc and chains_model.own_process_member(chain, i)):
                port = _port(node) if node else 0
                if not port:
                    continue
                if i == 0 and self._hop1_claims(chain):
                    shared_ok = chains_units._shared_vless_ok(chain, sid, nodes)
                    caller_main = chains_model.is_system_tun(chain)
                    if any(h.cid != cid and not (shared_ok and h.shared)
                           and not (caller_main and chains_units._rank_tier(h.rank) == 2)
                           for h in self.bridges.holders(sid)):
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
        return items

    @staticmethod
    def _reserve_problem(chain: dict, rc: Any, slot: int, data: Optional[dict]) -> str:
        """chains_model.reserve_member_problem of slot `slot` (the safety net: never itself, never a cycle)."""
        try:
            return chains_model.reserve_member_problem(chain, rc, slot, data)
        except TypeError:                              # an older model: slot 1 only
            return chains_model.reserve_member_problem(chain, rc) if slot == 1 else "старая модель: нет слота 2"

    # ── "Донор прокси вне очереди" (RESERVE2_DONOR_CONTRACT.md §2.3, decision of the user 18.11.2026) ──
    # A level of the main node / "Резервный узел 1|2" dead as a whole (the own proxy, reserves 1..3, "@reserve*",
    # default_all; the auto-pick / bridge rotation / re-pick of hop 1 / the fallback direct set found nobody) for
    # DONOR_HOLD_S: a live proxy another chain carries now (chains_model.donor_pick) becomes the LAST member of that
    # level ("member") or, hop 1 of a plain chain without a live via, its via ("via", as _fb_sid). Memory only: no
    # settings.json, no hop ref, no BridgeClaims claim, no NODE_START / NODE_STOP of the donor's node.
    def _dd(self, name: str) -> dict:
        return self.__dict__.setdefault(name, {})

    def _dlock(self):
        return self.__dict__.get("_lock") or _DONOR_LOCK

    @staticmethod
    def _dconst(name: str, default: float) -> float:
        return float(getattr(chains_model, name, default))

    def _donor_on(self) -> bool:
        """settings "donor_nodes" (no key - on); an older model without donors - off."""
        f = getattr(chains_model, "donor_enabled", None)
        try:
            return bool(f()) if f is not None else False
        except Exception:                              # noqa: BLE001
            return False

    @staticmethod
    def _donor_recipient(chain: Optional[dict]) -> bool:
        f = getattr(chains_model, "donor_recipient", None)
        try:
            return bool(f(chain)) if f is not None and chain else False
        except Exception:                              # noqa: BLE001
            return False

    def _donor_of(self, cid: str, key: str) -> Optional[dict]:
        return (self._dd("_donors").get(cid) or {}).get(key)

    def donors_of(self, cid: str) -> dict:
        """{key: donor} of the chain (a copy)."""
        with self._dlock():
            return {k: dict(d) for k, d in (self._dd("_donors").get(cid) or {}).items()}

    def all_donors(self) -> dict:
        """{cid: {key: donor}} snapshot of every active donor (lock-safe copy)."""
        with self._dlock():
            return {cid: {k: dict(d) for k, d in ds.items()}
                    for cid, ds in self._dd("_donors").items() if isinstance(ds, dict)}

    @staticmethod
    def _donor_where(key: str, d: dict) -> str:
        where = f"hop {int(d.get('index') or 0) + 1}"
        return f"{where} ({d.get('unit')})" if key.startswith("u:") and d.get("unit") else where

    @staticmethod
    def _main_ids(data: Optional[dict]) -> set[str]:
        fn = getattr(chains_model, "system_tun_chains", None)
        if callable(fn):
            try:
                return {str(c.get("id") or "") for c in fn(data) if isinstance(c, dict) and c.get("id")}
            except Exception:                          # noqa: BLE001
                pass
        return {str(c.get("id") or "") for c in (data or {}).get("chains", [])
                if isinstance(c, dict) and c.get("id") and chains_model.is_system_tun(c)}

    def _main_donor_sids(self, data: Optional[dict]) -> set[str]:
        """Proxy sids currently held as active donors by any Main node (Main 1 / Main 2)."""
        main_ids = self._main_ids(data)
        if not main_ids:
            return set()
        with self._dlock():
            return {str(d.get("sid") or "") for mcid in main_ids
                    for d in (self._dd("_donors").get(mcid) or {}).values()
                    if isinstance(d, dict) and d.get("sid")}

    def _main_active_sids(self, data: Optional[dict]) -> set[str]:
        """All proxy sids protected for Main 1 / Main 2: static refs/units/parallels (`main_protected_sids`),
        active fallback direct-set proxies (`_fb_sid`), active Main donors (`_donors`), and Main `BridgeClaims`."""
        out: set[str] = set()
        fn = getattr(chains_model, "main_protected_sids", None)
        if callable(fn):
            try:
                out.update(fn(data))
            except Exception:                          # noqa: BLE001
                pass
        main_ids = self._main_ids(data)
        if main_ids:
            with self._dlock():
                fb = self.__dict__.get("_fb_sid") or {}
                for mcid in main_ids:
                    fsid = str(fb.get(mcid) or "")
                    if fsid:
                        out.add(fsid)
                    for d in (self._dd("_donors").get(mcid) or {}).values():
                        if isinstance(d, dict) and d.get("sid"):
                            out.add(str(d.get("sid") or ""))
            br = self.__dict__.get("bridges")
            if br is not None and callable(getattr(br, "owned_by_cids", None)):
                try:
                    out.update(br.owned_by_cids(main_ids))
                except Exception:                      # noqa: BLE001
                    pass
        return out

    def _main_donor_pending(self, data: Optional[dict]) -> bool:
        """True when an enabled, non-held Main node has a fresh unresolved `_dead_since` waiting to assign a donor
        (has not already failed donor selection for this outage): Reserve defers donor assignment to avoid churn."""
        main_ids = self._main_ids(data)
        if not main_ids:
            return False
        rcp = self.__dict__.get("_donor_rcp")
        if rcp is not None:
            main_ids = main_ids & set(rcp)
        held = set(self.__dict__.get("held") or ())
        if held:
            main_ids = main_ids - held
        if not main_ids:
            return False
        now = self.clock()
        max_wait = max(self._dconst("DONOR_HOLD_S", 6.0) * 3.0, 30.0)
        with self._dlock():
            dead = self._dd("_dead_since")
            tried_at = self._dd("_donor_tried_at")
            donors = self._dd("_donors")
            for k, dead_t in list(dead.items()):
                mcid, key = k[0], k[1]
                if mcid not in main_ids:
                    continue
                d = (donors.get(mcid) or {}).get(key)
                if d is not None and d.get("ok") is not False:
                    continue
                if tried_at.get(k, -1e18) >= dead_t:
                    continue
                if now - dead_t > max_wait:
                    continue
                return True
        return False

    def _donor_step(self, data: dict) -> None:
        """Every step: the recipients of this step; rule (5) "donor_nodes" off - every donor goes; a chain gone - its
        donors and timers go; any Reserve donor colliding with a Main node is preempted immediately."""
        chains = [c for c in (data or {}).get("chains", []) if isinstance(c, dict)]
        ids = {str(c.get("id") or "") for c in chains}
        self._donor_rcp = {str(c.get("id") or "") for c in chains if self._donor_recipient(c) and self._slot_on(c)}
        on = self._donor_on()
        with self._dlock():
            donor_cids = list(self._dd("_donors"))
        for cid in donor_cids:
            if cid not in ids:
                self._donor_drop(cid, reason="donor_drop", why="цепочки больше нет", restart=False)
            elif not on:
                self._donor_drop(cid, reason="donor_drop", why="выключен «Донор прокси вне очереди»")
            elif cid not in self._donor_rcp:           # "Резервный узел k" switched off (§2.1: enabled ones only)
                self._donor_drop(cid, reason="donor_drop", why="цепочка не получает доноров", restart=False)
        main_ids = self._main_ids(data)
        main_sids = self._main_active_sids(data)
        if main_ids or main_sids:
            for cid, ds in self.all_donors().items():
                ch = chains_model.find(data, cid)
                if ch is None or not chains_model.is_reserve_chain(ch):
                    continue
                for key, d in ds.items():
                    if str(d.get("from") or "") in main_ids or str(d.get("sid") or "") in main_sids:
                        self._donor_drop(cid, key, reason="donor_preempted", why="донор передан Главному узлу")
        with self._dlock():
            for name in ("_dead_since", "_alive_since", "_donor_bad", "_donor_tried_at"):
                box = self._dd(name)
                for k in [k for k in box if k[0] not in self._donor_rcp]:
                    del box[k]

    @staticmethod
    def _slot_on(chain: dict) -> bool:
        """Main 1 - always; Main 2 - while main2_enabled(); "Резервный узел k" - while reserve_settings(k) "enabled" (§2.1)."""
        if chains_model.main_slot(chain) == 2:
            try:
                return bool(chains_model.main2_enabled())
            except Exception:                          # noqa: BLE001
                return False
        try:
            slot = int(chains_model.reserve_slot(chain) or 0)
        except AttributeError:                         # an older model: no slots
            return True
        if not slot:
            return True
        try:
            return bool(chains_model.reserve_settings(slot).get("enabled"))
        except Exception:                              # noqa: BLE001 - unreadable settings: as stored
            return True

    def _donor_sync(self, cid: str, chain: dict, data: Optional[dict] = None) -> None:
        """Rules (4) and (5) at the keep of the chain: its hops changed (_hops_key), it is no longer a recipient,
        "donor_nodes" is off - every donor of the chain goes (one restart). For Reserve chains, any donor belonging
        to or claimed by a Main node is preempted immediately."""
        ds = self.donors_of(cid)
        if not ds:
            return
        if not self._donor_on():
            self._donor_drop(cid, reason="donor_drop", why="выключен «Донор прокси вне очереди»")
        elif not self._donor_recipient(chain):
            self._donor_drop(cid, reason="donor_drop", why="цепочка не получает доноров")
        elif self._dd("_donor_hk").get(cid) not in (None, self._hops_key(chain)):
            self._donor_drop(cid, reason="donor_drop", why="звенья цепочки изменились")
        elif chains_model.is_reserve_chain(chain):
            cur_data = data if data is not None else self.__dict__.get("_step_data")
            main_ids = self._main_ids(cur_data)
            main_sids = self._main_active_sids(cur_data)
            for key, d in ds.items():
                if str(d.get("from") or "") in main_ids or str(d.get("sid") or "") in main_sids:
                    self._donor_drop(cid, key, reason="donor_preempted", why="донор передан Главному узлу")

    def _donor_states(self) -> dict:
        """chains_model.donor_pick `states`: Watcher.chain_state without the rows of the donors themselves."""
        with self._dlock():
            st = {cid: dict(v) for cid, v in (self.__dict__.get("chain_state") or {}).items() if isinstance(v, dict)}
        for v in st.values():
            v["running"] = bool(v.get("running"))
            v["par"] = {k: [dict(r) for r in rows or [] if not (isinstance(r, dict) and r.get("donor"))]
                        for k, rows in (v.get("par") or {}).items()}
            v.pop("donor", None)
        return st

    def _donor_lent(self, exclude_shared_vless_nodes: Optional[list] = None,
                    data: Optional[dict] = None, for_chain: Optional[dict] = None) -> set:
        """Proxy sids currently lent as donors.
        - `for_chain` is Main (`is_system_tun`): Reserve-held donors are EXCLUDED so Reserve never blocks Main.
        - `for_chain` is Reserve (`is_reserve_chain`): Main-held donors are ALWAYS included (never stripped even when
          `exclude_shared_vless_nodes` is set - Reserve may never share or compete on a Main donor)."""
        with self._dlock():
            donors_copy = {cid: dict(ds) for cid, ds in self._dd("_donors").items()}
        caller_main = chains_model.is_system_tun(for_chain) if for_chain is not None else False
        caller_rsv = chains_model.is_reserve_chain(for_chain) if for_chain is not None else False
        if exclude_shared_vless_nodes is None and not caller_main:
            return {str(d.get("sid")) for ds in donors_copy.values() for d in ds.values() if d.get("sid")}
        out: set = set()
        for cid, ds in donors_copy.items():
            ch = chains_model.find(data, cid) if data else None
            holder_main = chains_model.is_system_tun(ch) if ch is not None else False
            holder_rsv = chains_model.is_reserve_chain(ch) if ch is not None else False
            if caller_main and holder_rsv:
                continue                               # Reserve-held donors NEVER block Main
            for d in ds.values():
                sid = str(d.get("sid") or "")
                if not sid:
                    continue
                if exclude_shared_vless_nodes is not None and self._is_vless_node(exclude_shared_vless_nodes, sid):
                    if caller_rsv:
                        # Reserve may NEVER share a Main-held donor even with shared_vless enabled
                        if holder_rsv:
                            continue
                    elif caller_main:
                        if holder_main:
                            continue
                    else:
                        if (self._is_main_or_reserve(ch) if ch is not None else True) and not holder_main:
                            continue
                out.add(sid)
        return out

    def _donor_bad_now(self, k: tuple) -> set:
        now = self.clock()
        bad_s = self._dconst("DONOR_BAD_S", 120.0)
        with self._dlock():
            marks = self._dd("_donor_bad").get(k) or {}
            for sid in [s for s, t in marks.items() if now - t >= bad_s]:
                del marks[sid]
            return set(marks)

    def _donor_publish(self, cid: str) -> None:
        """STATE[cid]["donor"] = {key: {sid, from, from_name, from_hop, mode, since, ok, ms, active}} (no donor -
        the key goes)."""
        ds = self.donors_of(cid)
        if ds:
            self._put(cid, donor={k: {f: d.get(f) for f in ("sid", "from", "from_name", "from_hop", "mode", "since",
                                                               "ok", "ms", "active")} for k, d in ds.items()})
            return
        with self._dlock():
            st = (self.__dict__.get("chain_state") or {}).get(cid)
            if st is not None:
                st.pop("donor", None)

    def _donor_restart(self, cid: str, why: str) -> None:
        rw = self._dd("_restart_why")
        if not (why.startswith("reason=donor_drop:") and str(rw.get(cid) or "").startswith("reason=shared_vless_converge")):
            rw[cid] = why
        self._dd("sigs").pop(cid, None)
        with self._dlock():
            self.__dict__.setdefault("_force", set()).add(cid)
        self._dd("_retry_at").pop(cid, None)
        self._dd("_fails").pop(cid, None)
        try:
            self.wake()
        except Exception:                              # noqa: BLE001 - a bare Watcher (tests)
            pass

    def _donor_drop(self, cid: str, key: Optional[str] = None, reason: str = "donor_drop", why: str = "",
                    restart: bool = True) -> list:
        """The donor of `key` (None - every donor of the chain) goes: logged, one restart, STATE updated."""
        with self._dlock():
            ds = self._dd("_donors").get(cid) or {}
            gone = [(k, ds.pop(k)) for k in ([key] if key else list(ds)) if k in ds]
            if not ds:
                self._dd("_donors").pop(cid, None)
                self._dd("_donor_hk").pop(cid, None)
            if key is None:
                for name in ("_alive_since", "_dead_since", "_donor_tried_at"):
                    box = self._dd(name)
                    for bk in [bk for bk in box if bk[0] == cid]:
                        del box[bk]
            else:
                for name in ("_alive_since", "_dead_since", "_donor_tried_at"):
                    self._dd(name).pop((cid, key), None)
        for k, d in gone:
            self._sv().clear_donor(cid, hop=d.get("index"), unit=d.get("unit"))
            self.log(f"{cid}: donor {self._donor_where(k, d)}: {d.get('sid')} from {d.get('from')} left"
                     + (f" ({why})" if why else "") + f"; reason={reason}")
        if gone and restart:
            k, d = gone[0]
            self._donor_restart(cid, f"reason={reason}: {self._donor_where(k, d)} {d.get('sid')}"
                                     + (f" ({why})" if why else ""))
        if gone:
            self._donor_publish(cid)
            self._sv_publish(cid)
        return gone

    def _donor_assign(self, cid: str, key: str, index: int, unit: Optional[str], dead_for: float,
                      mode: str = "member", chain: Optional[dict] = None, data: Optional[dict] = None,
                      nodes: Optional[list] = None, apps: Any = None) -> Optional[dict]:
        """chains_model.donor_pick for the dead level; pick + preemption + commit are atomic under `_dlock()`
        (restarts and logs run outside `_dlock()`). Reserve chains NEVER borrow from or share with Main nodes and
        defer while an enabled Main node is waiting for a donor; Main nodes preempt Reserve-held donors immediately."""
        pick_fn = getattr(chains_model, "donor_pick", None)
        if pick_fn is None:
            return None
        if data is None:
            try:
                data = self.load()
            except Exception:                          # noqa: BLE001
                data = self.__dict__.get("_step_data")
        chain = chains_model.find(data or {}, cid) or chain
        if chain is None or not self._donor_recipient(chain):
            return None
        nodes = list(self.__dict__.get("nodes") or []) if nodes is None else nodes
        if apps is None:
            try:
                apps = self.load_apps()
            except Exception:                          # noqa: BLE001
                apps = None
        k = (cid, key)
        is_main = chains_model.is_system_tun(chain)
        is_rsv = chains_model.is_reserve_chain(chain)
        sv_on = self._sv_enabled()
        states = self._donor_states()
        preempted: list[tuple[str, str, dict]] = []
        d: Optional[dict] = None
        log_none = False
        with self._dlock():
            if is_rsv and self._main_donor_pending(data):
                return None
            skip_set = set(self._donor_bad_now(k))
            main_ids = self._main_ids(data)
            main_sids = self._main_active_sids(data) if is_rsv else set()
            if is_rsv:
                skip_set |= main_sids
            skip_arg = tuple(sorted(skip_set))
            lent_all = tuple(sorted(self._donor_lent(data=data, for_chain=chain)))
            pick = pick_fn(data, chain, index, nodes, apps, states, unit=unit,
                           skip=skip_arg, lent=lent_all)
            if (not pick or not pick.get("sid")) and sv_on and self._is_main_or_reserve(chain):
                # VLESS donor sharing fallback: Main 1<->Main 2 or R1<->R2 ONLY; Reserve NEVER shares a Main donor
                lent_non_shared = tuple(sorted(self._donor_lent(
                    exclude_shared_vless_nodes=nodes, data=data, for_chain=chain)))
                if set(lent_non_shared) != set(lent_all):
                    pick = pick_fn(data, chain, index, nodes, apps, states, unit=unit,
                                   skip=skip_arg, lent=lent_non_shared)
            if is_rsv and pick and (str(pick.get("sid") or "") in main_sids
                                    or str(pick.get("from_cid") or "") in main_ids):
                pick = None
            now = self.clock()
            if not pick or not pick.get("sid"):
                self._dd("_donor_tried_at")[k] = now
                said = self._dd("_donor_none_at")
                if now - said.get(k, -1e18) >= self._dconst("DONOR_RELEASE_S", 60.0):
                    said[k] = now
                    log_none = True
            else:
                picked_sid = str(pick["sid"])
                if is_main:
                    donors_all = self._dd("_donors")
                    for rcid in list(donors_all):
                        if rcid == cid:
                            continue
                        rch = chains_model.find(data or {}, rcid)
                        if rch is None or not chains_model.is_reserve_chain(rch):
                            continue
                        rds = donors_all.get(rcid) or {}
                        for rkey in [rk for rk, rd in list(rds.items()) if str(rd.get("sid") or "") == picked_sid]:
                            rd = rds.pop(rkey)
                            self._dd("_alive_since").pop((rcid, rkey), None)
                            self._dd("_dead_since").pop((rcid, rkey), None)
                            self._dd("_donor_tried_at").pop((rcid, rkey), None)
                            preempted.append((rcid, rkey, rd))
                        if not rds:
                            donors_all.pop(rcid, None)
                            self._dd("_donor_hk").pop(rcid, None)
                d = {"sid": picked_sid, "from": pick.get("from_cid"), "from_name": pick.get("from_name"),
                     "from_hop": pick.get("from_hop"), "mode": mode, "since": self.now_text(), "t": now, "ok": None,
                     "ms": pick.get("ms"), "active": False, "index": int(index), "unit": unit}
                self._dd("_donors").setdefault(cid, {})[key] = d
                self._dd("_donor_hk")[cid] = self._hops_key(chain)
                self._dd("_dead_since").pop(k, None)
                self._dd("_alive_since").pop(k, None)
                self._dd("_donor_none_at").pop(k, None)
                self._dd("_donor_tried_at").pop(k, None)
        if d is None:
            if log_none:
                where = f"hop {index + 1}" + (f" ({unit})" if unit else "")
                self.log(f"{cid}: donor {where}: the level is dead {int(dead_for)} s - no live proxy of another"
                         " chain fits")
            return None
        for rcid, rkey, rd in preempted:
            self._sv().clear_donor(rcid, hop=rd.get("index"), unit=rd.get("unit"))
            rwhere = self._donor_where(rkey, rd)
            self.log(f"{rcid}: donor {rwhere}: {rd.get('sid')} from {rd.get('from')} left"
                     " (донор передан Главному узлу); reason=donor_preempted")
            self._donor_restart(rcid, f"reason=donor_preempted: {rwhere} {rd.get('sid')} (донор передан Главному узлу)")
            self._donor_publish(rcid)
            self._sv_publish(rcid)
        where = self._donor_where(key, d)
        self.log(f"{cid}: donor {where}: {d['sid']} from {d['from']} (level dead {int(dead_for)} s); reason=donor")
        self._donor_restart(cid, f"reason=donor: {where} {d['sid']} from {d['from']}")
        self._donor_publish(cid)
        return d

    def _donor_rotate(self, cid: str, key: str) -> Optional[dict]:
        """Rule (2): the donor is dead too - marked bad for DONOR_BAD_S, the next one at once (one restart)."""
        d = self._donor_of(cid, key)
        if d is None:
            return None
        k = (cid, key)
        with self._dlock():
            self._dd("_donor_bad").setdefault(k, {})[str(d.get("sid"))] = self.clock()
        self._donor_drop(cid, key, reason="donor_rotate", why="донор не отвечает", restart=False)
        got = self._donor_assign(cid, key, int(d.get("index") or 0), d.get("unit"),
                                 self._dconst("DONOR_HOLD_S", 6.0), d.get("mode") or "member")
        if got is None:
            self._donor_restart(cid, f"reason=donor_rotate: {self._donor_where(key, d)} {d.get('sid')} does not"
                                     " answer, no other donor")
        else:                                          # the restart is the rotation's (§2.3 reason=donor_rotate)
            self._donor_restart(cid, f"reason=donor_rotate: {self._donor_where(key, d)} {d.get('sid')} does not"
                                     f" answer -> {got['sid']} from {got.get('from')}")
        return got

    def _donor_level(self, cid: str, key: str, index: int, unit: Optional[str], own_alive: bool,
                     drow: Optional[dict], can_assign: bool, mode: str = "member") -> Optional[dict]:
        """One observation of a level: `own_alive` - a member of its own (the own proxy / a reserve) answers, `drow`
        - the donor's own row ({"ok", "ms", "active"}) or None. Assigns after DONOR_HOLD_S of a dead level (the
        donor is the last resort), releases after DONOR_RELEASE_S of an own member alive (rule 1), rotates a dead
        donor after DONOR_HOLD_S (rule 2). Returns a donor just assigned."""
        now = self.clock()
        k = (cid, key)
        release_s = self._dconst("DONOR_RELEASE_S", 60.0)
        hold_s = self._dconst("DONOR_HOLD_S", 6.0)
        donor_on = self._donor_on()
        action: Optional[tuple] = None
        with self._dlock():
            dead, alive = self._dd("_dead_since"), self._dd("_alive_since")
            d = self._donor_of(cid, key)
            if d is not None:
                if drow is not None:
                    d.update(ok=bool(drow.get("ok")), ms=drow.get("ms") if drow.get("ok") else None,
                             active=bool(drow.get("active")))
                if own_alive:
                    dead.pop(k, None)
                    since = alive.setdefault(k, now)
                    if now - since >= release_s:
                        action = ("release", now - since)
                else:
                    alive.pop(k, None)
                    if drow is not None and not drow.get("ok"):
                        since = dead.setdefault(k, now)
                        if now - since >= hold_s:
                            action = ("rotate", 0.0)
                    else:
                        dead.pop(k, None)
            else:
                alive.pop(k, None)
                if can_assign:
                    if own_alive or cid not in self.__dict__.get("_donor_rcp", ()) or not donor_on:
                        dead.pop(k, None)
                    else:
                        since = dead.setdefault(k, now)
                        if now - since >= hold_s:
                            action = ("assign", now - since)
        if action is None:
            return None
        if action[0] == "release":
            self._donor_drop(cid, key, reason="donor_release", why=f"своё звено отвечает {int(action[1])} s")
            return None
        if action[0] == "rotate":
            self._donor_rotate(cid, key)
            return None
        return self._donor_assign(cid, key, index, unit, action[1], mode)

    def _donor_observe(self, cid: str, key: str, index: int, unit: Optional[str], rows: list,
                       drow: Optional[dict], can_assign: bool) -> Optional[dict]:
        """(а): the rows of a level (without the donor's own row) - dead when none answers."""
        return self._donor_level(cid, key, index, unit, any(r.get("ok") for r in rows), drow, can_assign)

    def _donor_dead(self, cid: str, key: str, index: int, assign: bool = True) -> Optional[dict]:
        """(б): _check found level `index` dead and the auto-pick found nobody. `assign` False (a level with members:
        its rows decide) - only the hold timer starts (the retry comes after DONOR_HOLD_S, _donor_cap)."""
        if not assign:
            if cid in self.__dict__.get("_donor_rcp", ()) and self._donor_on():
                with self._dlock():
                    if self._donor_of(cid, key) is None:
                        self._dd("_dead_since").setdefault((cid, key), self.clock())
            return None
        return self._donor_level(cid, key, index, None, False, None, True)

    def _donor_ok(self, cid: str) -> None:
        """The chain answers end to end: no level of it is dead (the hold timers go), a "via" donor carries it."""
        with self._dlock():
            dead = self._dd("_dead_since")
            for k in [k for k in dead if k[0] == cid and not k[1].startswith("u:") and self._donor_of(*k) is None]:
                del dead[k]
        d = self._donor_of(cid, "0")
        if d is not None and d.get("mode") == "via":
            with self._dlock():
                self._dd("_dead_since").pop((cid, "0"), None)   # it carries: its rotation timer goes
            d.update(ok=True, active=True)
            self._donor_publish(cid)
        self._note_ready_donors(cid)

    def _donor_cap(self, cid: str) -> Optional[float]:
        """The back-off of a failed recipient while a level waits for its donor: at most DONOR_HOLD_S (the donor
        comes after the hold, not after 30-300 s)."""
        if cid not in self.__dict__.get("_donor_rcp", ()) or not self._donor_on():
            return None
        hold = self._dconst("DONOR_HOLD_S", 6.0)
        now = self.clock()
        with self._dlock():
            pending = any(k[0] == cid and now - t < hold + 1.0 for k, t in self._dd("_dead_since").items())
        return hold if pending else None

    def _donor_port(self, d: dict, nodes: list) -> int:
        node = next((n for n in nodes or [] if str(n.get("sid") or "") == str(d.get("sid"))), None)
        return int(_port(node) or 0) if node is not None and node.get("running") else 0

    def _donor_via(self, data: dict, chain: dict, nodes: list, apps, via: Optional[int]) -> tuple:
        """(в) hop 1 of a plain recipient without a live via (after _repick_hop1 / _fallback_via): the donor's
        running node through its socket - (via, True). Its own via back - the donor stays until it has answered
        DONOR_RELEASE_S (one restart, rule 1), unless donor_problem rejects it (e.g. preempted by Main)."""
        cid = str(chain["id"])
        key, k = "0", (cid, "0")
        now = self.clock()
        main_prot = getattr(chains_model, "DONOR_MAIN_PROTECTED", "донор принадлежит Главному узлу")
        with self._dlock():
            dead, alive = self._dd("_dead_since"), self._dd("_alive_since")
            d = self._donor_of(cid, key)
            if d is not None and d.get("mode") != "via":
                d = None                               # a "member" donor of hop 1: the xray ladder carries it
            if via:
                dead.pop(k, None)
                if d is None:
                    return via, False
                since = alive.setdefault(k, now)
            else:
                alive.pop(k, None)
                since = 0.0
        if via:
            why = self._donor_problem(chain, 0, d, nodes, apps, data)
            if why:
                rsn = "donor_preempted" if why == main_prot else "donor_drop"
                self._donor_drop(cid, key, reason=rsn, why=why)
                return via, False
            if now - since >= self._dconst("DONOR_RELEASE_S", 60.0):
                self._donor_drop(cid, key, reason="donor_release", why=f"своё звено 1 отвечает {int(now - since)} s")
                return via, False
            port = self._donor_port(d, nodes)
            if port:
                return port, True
            self._donor_drop(cid, key, reason="donor_drop", why="узел-донор не запущен")
            return via, False
        if d is not None:
            why = self._donor_problem(chain, 0, d, nodes, apps, data)
            port = 0 if why else self._donor_port(d, nodes)
            if port:
                d["active"] = True
                return port, True
            rsn = "donor_preempted" if why == main_prot else "donor_drop"
            self._donor_drop(cid, key, reason=rsn, why=why or "узел-донор не запущен")
        if not self._donor_on() or cid not in self.__dict__.get("_donor_rcp", {cid}):
            with self._dlock():
                self._dd("_dead_since").pop(k, None)
            return None, False
        with self._dlock():
            since = self._dd("_dead_since").setdefault(k, now)
        if now - since < self._dconst("DONOR_HOLD_S", 6.0):
            return None, False
        got = self._donor_assign(cid, key, 0, None, now - since, "via", chain=chain, data=data, nodes=nodes,
                                 apps=apps)
        port = self._donor_port(got, nodes) if got else 0
        if got and port:
            got["active"] = True
            return port, True
        if got:
            self._donor_drop(cid, key, reason="donor_drop", why="узел-донор не запущен", restart=False)
        return None, False

    def _donor_problem(self, chain: dict, index: int, d: dict, nodes: list, apps, data: Optional[dict]) -> str:
        """Rule (3): chains_model.donor_problem of the donor now ("" - fine). For Reserve chains, also rejects any
        donor sourced from or currently active on any Main node."""
        if chains_model.is_reserve_chain(chain):
            sid = str((d or {}).get("sid") or "")
            from_cid = str((d or {}).get("from") or "")
            if from_cid and from_cid in self._main_ids(data):
                return getattr(chains_model, "DONOR_MAIN_PROTECTED", "донор принадлежит Главному узлу")
            if sid and sid in self._main_active_sids(data):
                return getattr(chains_model, "DONOR_MAIN_PROTECTED", "донор принадлежит Главному узлу")
        f = getattr(chains_model, "donor_problem", None)
        if f is None:
            return ""
        try:
            return str(f(chain, index, str(d.get("sid")), nodes, apps, data, unit=d.get("unit")) or "")
        except Exception as e:                         # noqa: BLE001 - a broken check never drops a donor
            self.log(f"{chain.get('id')}: donor_problem: {type(e).__name__}: {e}")
            return ""

    def _donor_member(self, chain: dict, i: int, key: str, by_sid: dict, nodes: list, apps) -> Optional[tuple]:
        """The donor "member" of level `i` (key `key`) as (sid, url | "socket:<port>") - hop 1 / a node of its own
        process: its running node's socket; hops 2..N: NODE_CONF URL. A donor_problem drops it at once (rule 3)."""
        cid = str(chain.get("id") or "")
        d = self._donor_of(cid, key)
        if d is None or d.get("mode") != "member":
            return None
        why = self._donor_problem(chain, i, d, nodes, apps, self.__dict__.get("_step_data"))
        if why:
            main_prot = getattr(chains_model, "DONOR_MAIN_PROTECTED", "донор принадлежит Главному узлу")
            self._donor_drop(cid, key, reason="donor_preempted" if why == main_prot else "donor_drop", why=why)
            return None
        sid = str(d.get("sid"))
        node = by_sid.get(sid)
        own_proc = node is not None and str(node.get("proto") or "") not in chains_model.CHAIN_PROTOS
        if i == 0 or (own_proc and chains_model.own_process_member(chain, i)):
            port = _port(node) if node else 0
            return (sid, f"{SOCKET_SCHEME}{int(port)}") if port and node.get("running") else None
        if own_proc:
            return None
        conf = self.host.node_conf(sid)
        url = (conf or {}).get("url") if (conf or {}).get("ok") else None
        return (sid, url) if url else None

    def _donor_units(self, cid: str, uid: str, dead: bool, other_ok: bool, bridge_up: bool,
                     main_kill: Optional[bool] = None) -> Optional[dict]:
        """(г) a front chain: hop 1 is dead when the front has no eligible unit; the donor goes into the main unit's
        own hop-1 list (key "u:<main unit>") while its bridge runs. Another unit eligible again for
        DONOR_RELEASE_S - released (rule 1); the main unit's own rows decide too (_probe_parallel). The main unit
        in its killswitch again with the donor (`main_kill`) and nothing eligible DONOR_HOLD_S - rotated (rule 2)."""
        key = f"u:{uid}"
        k = (cid, key)
        now = self.clock()
        release_s = self._dconst("DONOR_RELEASE_S", 60.0)
        hold_s = self._dconst("DONOR_HOLD_S", 6.0)
        donor_on = self._donor_on()
        action: Optional[tuple] = None
        with self._dlock():
            dead_t, alive = self._dd("_dead_since"), self._dd("_alive_since")
            if self._donor_of(cid, key) is not None:
                if other_ok:
                    dead_t.pop(k, None)
                    since = alive.setdefault(k, now)
                    if now - since >= release_s:
                        action = ("release", now - since)
                else:
                    alive.pop(k, None)                 # "continuously" (rule 1): a break starts it over
                    # rule (2): with the donor the main unit fell into its killswitch again (`main_kill`; None - not
                    # known: nothing eligible is enough) and no unit is eligible for DONOR_HOLD_S - the next donor
                    if dead and bridge_up and main_kill is not False:
                        since = dead_t.setdefault(k, now)
                        if now - since >= hold_s:
                            action = ("rotate", 0.0)
                    else:
                        dead_t.pop(k, None)
            else:
                if not dead or not bridge_up or cid not in self.__dict__.get("_donor_rcp", ()) or not donor_on:
                    dead_t.pop(k, None)
                else:
                    since = dead_t.setdefault(k, now)
                    if now - since >= hold_s:
                        action = ("assign", now - since)
        if action is None:
            return None
        if action[0] == "release":
            self._donor_drop(cid, key, reason="donor_release", why=f"другая единица работает {int(action[1])} s")
            return None
        if action[0] == "rotate":
            return self._donor_rotate(cid, key)
        return self._donor_assign(cid, key, 0, uid, action[1], "member")

    def _probe_parallel(self, cid: str, ports: Optional[dict] = None, unit: Optional[str] = None) -> None:
        """The health of every member of the parallel levels (its own probe inbound par-<k>-<j>): STATE "par" -
        {"<hop index>": [{"sid", "ok", "ms", "main"}]} (main - the hop's own proxy; the donor's row - "donor": true).
        No levels - the key goes. `unit` - the active failover unit whose levels these are (hop 1 - its own list).
        Detection (а) of the donor (§2.3): a level whose every member (the own proxy, reserves 1..3, "@reserve*",
        default_all) is dead; the donor's release / rotation - by the same rows."""
        ports = self.par_ports.get(cid) if ports is None else ports
        if not ports:
            with self._lock:
                st = self.chain_state.get(cid)
                if st is not None:
                    st.pop("par", None)
                    if unit is None:
                        st.pop("parallel", None)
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
        dead_by_hop: dict[int, list[str]] = {}
        par_main_state: Optional[dict] = None
        par_main_port_active = bool(self.__dict__.get("_par_main_ports", {}).get(cid))
        for i, items in sorted(ports.items()):
            rows = []
            for j, (sid, p) in enumerate(items):
                ok, ms = res.get(int(p), (False, None))
                row = {"sid": sid, "ok": bool(ok), "ms": ms if ok else None, "main": j == 0}
                if int(i) == 0 and j == 1 and sid == MAIN_PAR_ID and par_main_port_active:
                    row["main_parallel"] = True
                rows.append(row)
            is_par_main = (int(i) == 0 and len(rows) >= 2 and rows[1]["sid"] == MAIN_PAR_ID
                           and par_main_port_active)
            if is_par_main:
                own_ok, main_ok = bool(rows[0]["ok"]), bool(rows[1]["ok"])
                if own_ok or main_ok:
                    for j, r in enumerate(rows):
                        r["active"] = (j == 0 and own_ok) or (j == 1 and main_ok)
                    if own_ok and main_ok:
                        acts[str(i)] = f"{rows[0]['sid']}+{MAIN_PAR_ID}"
                    else:
                        acts[str(i)] = rows[0]["sid"] if own_ok else MAIN_PAR_ID
                else:
                    act = chains_model.par_active(rows)
                    acts[str(i)] = rows[act]["sid"] if rows else ""
                    for j, r in enumerate(rows):
                        r["active"] = j == act
                mport = int(self.__dict__.get("_par_main_ports", {}).get(cid) or 0)
                if not mport:
                    try:
                        mport = self._chains_main_port()
                    except Exception:                  # noqa: BLE001
                        mport = 0
                par_main_state = {
                    "main": {"alive": main_ok, "ms": rows[1]["ms"], "port": mport or None,
                             "in_front": True, "off": None},
                    "bridge": {"alive": own_ok, "ms": rows[0]["ms"], "unit_id": unit},
                }
            else:
                # priority failover (18.11.2026): the member that carries the level now - the first one alive, as the
                # chain's xray ladder (chain_runtime._add_levels); "active" on that row only
                act = chains_model.par_active(rows)
                acts[str(i)] = rows[act]["sid"] if rows else ""
                for j, r in enumerate(rows):
                    r["active"] = j == act
            out[str(i)] = rows
            key = f"u:{unit}" if (unit and int(i) == 0) else str(i)
            d = self._donor_of(cid, key)
            if d is not None and len(rows) > 1 and rows[-1]["sid"] == d.get("sid"):
                rows[-1]["donor"] = True
            for j, r in enumerate(rows):
                if (j == 0 or r.get("ok") or r.get("donor") or r.get("main_parallel")
                        or r["sid"] in chains_model.CARRIER_IDS):
                    continue
                dead_by_hop.setdefault(int(i), []).append(str(r["sid"]))
            try:                                       # (а): front chains decide hop 1 by their units (г)
                self._donor_observe(cid, key, int(i), unit if key.startswith("u:") else None,
                                    [r for r in rows if not r.get("donor")],
                                    next((r for r in rows if r.get("donor")), None), not key.startswith("u:"))
            except Exception as e:                     # noqa: BLE001 - never costs the chain
                self.log(f"{cid}: donor: {type(e).__name__}: {e}")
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
                if unit is None and prev.get("0") != acts.get("0"):
                    self._recover_udp_exit_after_switch(cid, prev.get("0") or "-", acts.get("0") or "-")
        if unit is None and cid in self.__dict__.get("_carrier_override", {}):
            self._check_carrier_return(cid, out.get("0") or [])
        if par_main_state is not None:
            self._put(cid, par=out, parallel=par_main_state)
        else:
            if unit is None:
                with self._lock:
                    st = self.chain_state.get(cid)
                    if st is not None:
                        st.pop("parallel", None)
            self._put(cid, par=out)
        self._donor_publish(cid)
        if self.state_of(cid).get("ok") is True:
            self._note_ready_donors(cid)
        if dead_by_hop:
            try:
                self._rotate_dead_parallel_sets(cid, dead_by_hop, unit=unit)
            except Exception as e:                     # noqa: BLE001 - never costs the chain
                self.log(f"{cid}: parallel sets rotate: {type(e).__name__}: {e}")

    def _recover_udp_exit_after_switch(self, cid: str, old_member: str, new_member: str) -> None:
        """When hop 1 switches its active parallel carrier/member on a plain chain with a WireGuard / AmneziaWG
        exit node (e.g. WorkProxy) or PrivateAWG hop, verify with a quick probe. With UdpBridgeMux active on
        PrivateAWG the tunnel stays up seamlessly; if it still stopped answering, trigger fast recovery."""
        try:
            chain = chains_model.find(self.__dict__.get("_step_data") or {}, cid)
            if chain is None or not chain.get("port"):
                return
            ni = chains_model.node_index(chain)
            if not ni:
                privs = self.privates.get(cid) or []
                if not privs:
                    return
                fast_at = self.__dict__.setdefault("_node_fast_at", {})
                now = self.clock()
                if now - fast_at.get(cid, -1e18) < NODE_FAST_RESTART_COOLDOWN_S:
                    return
                cport = int(chain["port"])
                ok_now, _ms = self._probe(cport, timeout=4.0)
                if ok_now:
                    return
                fast_at[cid] = now
                self.log(f"{cid}: PrivateAWG did not answer after hop 1 switch ({old_member} -> {new_member})"
                         " - scheduling fast recovery")
                self._restart_why[cid] = f"reason=udp_recover: hop 1 {old_member} -> {new_member}"
                self.sigs.pop(cid, None)
                with self._lock:
                    self._force.add(cid)
                self._retry_at.pop(cid, None)
                self._fails.pop(cid, None)
                self.wake()
                return
            sid = str((chain.get("hops") or [{}])[ni].get("ref") or "")
            nodes = self.nodes or []
            if _proto(nodes, sid) not in ("wireguard", "amneziawg"):
                return
            node = next((n for n in nodes if str(n.get("sid") or "") == sid), None)
            if not node or not node.get("running") or not _port(node):
                return
            fast_at = self.__dict__.setdefault("_node_fast_at", {})
            now = self.clock()
            if now - fast_at.get(cid, -1e18) < NODE_FAST_RESTART_COOLDOWN_S:
                return
            cport = int(chain["port"])
            ok_now, _ms = self._probe(cport, timeout=4.0)
            if ok_now:
                return
            fast_at[cid] = now
            restarted = self._restart_exit_node(
                sid, int(_port(node)),
                why=f"смена носителя hop 1 ({old_member} -> {new_member})", cid=cid,
            )
            if restarted:
                ok2, ms2 = self._probe(cport, timeout=PROBE_S)
                if ok2:
                    self._fails.pop(cid, None)
                    self._retry_at.pop(cid, None)
                    self._reset_dead_exit_streak(cid)
                    self._put(cid, ok=True, ping_ms=ms2, hops=[True] * len(chain.get("hops") or []),
                              error="", running=True, at=self.now_text())
        except Exception as e:                         # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: udp exit recover: {type(e).__name__}: {e}")

    def _check_carrier_return(self, cid: str, rows0: list) -> None:
        """While a bridgeless On-Bridge chain runs on a memory-only carrier failover override, watch its
        original primary carrier in par[0]: once healthy for CARRIER_RETURN_S, return to it."""
        try:
            chain = chains_model.find(self.__dict__.get("_step_data") or {}, cid)
            if chain is None or not self._has_carrier_hop0(chain):
                self.__dict__.get("_carrier_override", {}).pop(cid, None)
                self.__dict__.get("_carrier_primary_ok", {}).pop(cid, None)
                return
            primary = str(((chain.get("hops") or [{}])[0]).get("ref") or "")
            row = next((r for r in rows0 if r.get("sid") == primary), None)
            ok_since = self.__dict__.setdefault("_carrier_primary_ok", {})
            now = self.clock()
            bad_until = (self.__dict__.get("_carrier_bad_until") or {}).get((cid, primary), 0.0)
            if now < bad_until:
                ok_since.pop(cid, None)
                return
            if row is not None and row.get("ok") is True:
                t0 = ok_since.setdefault(cid, now)
                if now - t0 >= CARRIER_RETURN_S:
                    self.__dict__.get("_carrier_override", {}).pop(cid, None)
                    ok_since.pop(cid, None)
                    self._restart_why[cid] = f"reason=carrier_return: {primary} снова работает"
                    self.log(f"{cid}: carrier {primary} healthy {int(now - t0)} s - returning from override")
                    with self._lock:
                        self._force.add(cid)
                    self._retry_at.pop(cid, None)
                    self._fails.pop(cid, None)
                    self._reset_dead_exit_streak(cid)
                    self.wake()
            else:
                ok_since.pop(cid, None)
        except Exception as e:                         # noqa: BLE001
            self.log(f"{cid}: carrier return: {type(e).__name__}: {e}")

    def _failover_carrier(self, cid: str, chain: dict, via: int, *, bad_for_exit: bool = False) -> Optional[str]:
        """For a bridgeless On-Bridge chain whose primary/current carrier failed probe-1 (or failed to carry the
        exit node after NODE_FAST_RESTART_MAX fast restarts), probe the remaining configured carrier refs in parallel
        and switch the memory-only override to the first live one."""
        data = self.__dict__.get("_step_data")
        ov_map = self.__dict__.setdefault("_carrier_override", {})
        bad_map = self.__dict__.setdefault("_carrier_bad_until", {})
        now = self.clock()
        primary = str(((chain.get("hops") or [{}])[0]).get("ref") or "")
        cur_ref = ov_map.get(cid) or primary
        cands: list[tuple[str, int]] = []
        for ref in self._carrier_candidates(chain):
            if ref == cur_ref:
                continue
            p, _err = self._carrier_port(data, ref)
            if p and int(p) != int(via):
                cands.append((ref, int(p)))
        if not cands:
            return None
        res = self._probe_many([p for _r, p in cands], VIA_PROBE_S)
        chosen = next(
            (ref for ref, p in cands
             if (res.get(p) or (False, None))[0] and now >= bad_map.get((cid, ref), 0.0)),
            None,
        )
        if not chosen:
            chosen = next((ref for ref, p in cands if (res.get(p) or (False, None))[0]), None)
        if not chosen:
            return None
        if bad_for_exit and cur_ref:
            bad_map[(cid, cur_ref)] = now + BAD_BRIDGE_S
        if chosen == primary:
            ov_map.pop(cid, None)
        else:
            ov_map[cid] = chosen
        self.__dict__.get("_carrier_primary_ok", {}).pop(cid, None)
        why_txt = "не довозит выход" if bad_for_exit else "не отвечает"
        self._restart_why[cid] = f"reason=carrier_failover: {cur_ref} {why_txt} -> {chosen}"
        with self._lock:
            self._force.add(cid)
        self._retry_at.pop(cid, None)
        self._fails.pop(cid, None)
        self._reset_dead_exit_streak(cid)
        self.wake()
        return chosen

    def _par_set_bad_now(self, cid: str, index: int, unit: Optional[str] = None) -> set:
        now = self.clock()
        k = (str(cid), str(unit or ""), int(index))
        with self._dlock():
            box = self._dd("_par_set_bad").get(k) or {}
            for sid in [s for s, t in box.items() if now - t >= PAR_SET_BAD_S]:
                del box[sid]
            return set(box)

    def _mark_par_set_bad(self, cid: str, index: int, sid: str, unit: Optional[str] = None) -> None:
        k = (str(cid), str(unit or ""), int(index))
        with self._dlock():
            self._dd("_par_set_bad").setdefault(k, {})[str(sid)] = self.clock()

    def _par_set_unusable_cands(self, data: dict, chain: dict, index: int, sets: list[str],
                                nodes: list, apps, skip: set) -> set:
        """Candidates from `sets` that cannot serve as a live replacement right now (added to `skip`):
        on hop 0 (or own-process members), probes running candidate sockets so only live running proxies qualify;
        on dialled hops 2..N, skips candidates without a usable NODE_CONF URL."""
        by_sid = {str(n.get("sid") or ""): n for n in nodes or [] if isinstance(n, dict)}
        union = chains_model.set_union(data, sets, nodes)
        cur_par = set(chains_model.hop_parallel((chain.get("hops") or [{}])[index]))
        unusable: set = set()
        probe_list: list[tuple[str, int]] = []
        for cand in union:
            if cand in skip or cand in cur_par or chains_model.watcher_hold(cand):
                unusable.add(cand)
                continue
            node = by_sid.get(cand)
            own_proc = node is not None and str(node.get("proto") or "") not in chains_model.CHAIN_PROTOS
            hop_cur = (chain.get("hops") or [{}])[index] if index < len(chain.get("hops") or []) else {}
            if (index >= 1 and chains_model.hop_reserve(hop_cur) and node is not None
                    and str(node.get("proto") or "") == "amneziawg"):
                cid = str(chain.get("id") or "")
                conf = self.host.node_conf(cand) if getattr(self, "host", None) is not None else None
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if not url or chains_model.reserve_problem(cand, nodes, apps, data, cid):
                    unusable.add(cand)
            elif index == 0 or (own_proc and chains_model.own_process_member(chain, index)):
                port = _port(node) if node else 0
                if not node or not node.get("running") or not port:
                    unusable.add(cand)
                    continue
                if index == 0 and self._hop1_claims(chain):
                    shared_ok = chains_units._shared_vless_ok(chain, cand, nodes)
                    caller_main = chains_model.is_system_tun(chain)
                    if any(h.cid != str(chain.get("id") or "") and not (shared_ok and h.shared)
                           and not (caller_main and chains_units._rank_tier(h.rank) == 2)
                           for h in self.bridges.holders(cand)):
                        unusable.add(cand)
                        continue
                probe_list.append((cand, int(port)))
            elif own_proc:
                unusable.add(cand)
            else:
                conf = self.host.node_conf(cand) if getattr(self, "host", None) is not None else None
                url = (conf or {}).get("url") if (conf or {}).get("ok") else None
                if not url:
                    unusable.add(cand)
        if probe_list:
            res = self._probe_many([p for _s, p in probe_list], VIA_PROBE_S)
            for cand, port in probe_list:
                ok, _ms = res.get(port, (False, None))
                if not ok:
                    unusable.add(cand)
        return unusable

    def _rotate_hop0_parallel_sets(self, data: dict, chain: dict, nodes: list, apps) -> dict:
        """Before building config: on hop 0, if a parallel-set member is not running / missing / on watcher_hold
        while a live running proxy from its bound set(s) is available, auto-rotate it in place and save."""
        hops = (chain or {}).get("hops") or []
        if not hops:
            return chain
        h0 = hops[0]
        ps = chains_model.hop_parallel_sets(h0)
        if not ps:
            return chain
        cid = str(chain.get("id") or "")
        by_sid = {str(n.get("sid") or ""): n for n in nodes or [] if isinstance(n, dict)}
        for sid in list(ps):
            node = by_sid.get(sid)
            not_ready = (node is None or not node.get("running") or bool(chains_model.watcher_hold(sid)))
            if not not_ready:
                continue
            bad = self._par_set_bad_now(cid, 0) | {sid}
            unusable = self._par_set_unusable_cands(data, chain, 0, ps[sid], nodes, apps, bad)
            skip = bad | unusable
            with self._pick_lock:
                self._fresh(data)
                cur_chain = chains_model.find(data, cid) or chain
                new_sid = chains_model.rotate_parallel_set_member(
                    data, cur_chain, 0, sid, nodes=nodes, apps_data=apps, skip=skip, prefer_running=True,
                )
                if new_sid:
                    self._mark_par_set_bad(cid, 0, sid)
                    self._save_data(data)
                    self._notify()
                    self._note_chain_pick(cid)
                    self._restart_why[cid] = f"reason=par_set_rotate: hop 1 {sid} -> {new_sid}"
                    self.log(f"{cid}: parallel set hop 1: {sid} (not ready) -> {new_sid}; reason=par_set_rotate")
                    chain = chains_model.find(data, cid) or cur_chain
        return chain

    def _rotate_dead_parallel_sets(self, cid: str, dead_by_hop: dict[int, list[str]],
                                   unit: Optional[str] = None) -> bool:
        """When a parallel reserve member with bound `parallel_sets` failed its probe, auto-rotate it to the next
        live/fitting proxy from its bound set(s), save, and schedule a clean restart (guarded against loops)."""
        step_data = self.__dict__.get("_step_data")
        if step_data is None and callable(self.__dict__.get("load")):
            try:
                step_data = self.load()
            except Exception:                          # noqa: BLE001
                step_data = None
        chain0 = chains_model.find(step_data or {}, cid)
        if chain0 is None:
            return False
        targets: list[tuple[int, str, list[str]]] = []
        for idx, sids in sorted(dead_by_hop.items()):
            try:
                h = (chains_failover.unit_hop(chain0, unit) if (unit and idx == 0)
                     else (chain0.get("hops") or [])[idx])
            except (KeyError, IndexError):
                continue
            for sid in sids:
                sets = chains_model.hop_parallel_sets(h, sid)
                if sets:
                    targets.append((idx, sid, sets))
        if not targets:
            return False
        nodes = list(self.__dict__.get("nodes") or [])
        try:
            apps = self.load_apps() if callable(self.__dict__.get("load_apps")) else None
        except Exception:                              # noqa: BLE001
            apps = None
        rotated_any = False
        for idx, sid, sets in targets:
            self._mark_par_set_bad(cid, idx, sid, unit=unit)
            bad = self._par_set_bad_now(cid, idx, unit=unit)
            probe_chain = (chains_failover.unit_chain(chain0, unit)
                           if (unit and idx == 0 and chains_failover.unit_of(chain0, unit) is not None)
                           else chain0)
            unusable = self._par_set_unusable_cands(step_data, probe_chain, idx, sets, nodes, apps, bad)
            skip = bad | unusable
            with self._pick_lock:
                data = self.load()
                self._remember(data)
                cur_chain = chains_model.find(data, cid)
                if cur_chain is None:
                    continue
                if unit and idx == 0 and chains_failover.unit_of(cur_chain, unit) is not None:
                    u_chain = chains_failover.unit_chain(cur_chain, unit)
                    new_sid = chains_model.rotate_parallel_set_member(
                        data, u_chain, 0, sid, nodes=nodes, apps_data=apps, skip=skip, prefer_running=True,
                    )
                    if new_sid:
                        chains_failover.set_unit_hop(cur_chain, unit, copy.deepcopy(u_chain["hops"][0]))
                else:
                    new_sid = chains_model.rotate_parallel_set_member(
                        data, cur_chain, idx, sid, nodes=nodes, apps_data=apps, skip=skip,
                        prefer_running=(idx == 0),
                    )
                if new_sid:
                    self._save_data(data)
                    self._notify()
                    rotated_any = True
                    self._note_chain_pick(cid)
                    self._restart_why[cid] = f"reason=par_set_rotate: hop {idx + 1} {sid} -> {new_sid}"
                    self.log(f"{cid}: parallel set hop {idx + 1}: {sid} (dead) -> {new_sid}; reason=par_set_rotate")
        if rotated_any:
            defer_main = (
                unit is None
                and self._is_main_tun_chain(chain0)
                and self.is_running(cid)
                and self.state_of(cid).get("ok") is True
            )
            if defer_main:
                self.log(
                    f"{cid}: parallel set reserve saved; skipping destructive restart while main TUN chain is healthy; "
                    f"reason=skip_destructive_on_main"
                )
            else:
                self.sigs.pop(cid, None)
                with self._lock:
                    self._force.add(cid)
                self._retry_at.pop(cid, None)
                self._fails.pop(cid, None)
                try:
                    self.wake()
                except Exception:                          # noqa: BLE001
                    pass
        return rotated_any

    # ── Main + Reserve shared VLESS coordination, preference, stability signals & gradual convergence ──
    def _is_main_tun_chain(self, chain: Optional[dict]) -> bool:
        """True when `chain` is a Main / System-TUN chain (by `is_system_tun` flag OR main/TUN port match)."""
        if not isinstance(chain, dict) or not chain:
            return False
        if chains_model.is_system_tun(chain):
            return True
        cport = _int(chain.get("port"))
        if cport <= 0:
            return False
        main_ports: set[int] = set()
        for getter in (
            self.__dict__.get("system_tun_port"),
            self._chains_main_port,
            getattr(chains_model, "tun_main_port", None),
        ):
            if callable(getter):
                try:
                    p = int(getter() or 0)
                    if 1 <= p <= 65535:
                        main_ports.add(p)
                except Exception:                          # noqa: BLE001
                    pass
        try:
            if chains_model.main2_enabled():
                p2 = int(chains_model.system_tun_port(slot=2) or 0)
                if 1 <= p2 <= 65535:
                    main_ports.add(p2)
        except Exception:                                  # noqa: BLE001
            pass
        return cport in main_ports

    def _note_chain_pick(self, cid: str, now: Optional[float] = None) -> None:
        """Record that `cid` just auto-picked or restarted so `shared_vless_converge` respects post-pick cooldown."""
        cid_s = str(cid or "")
        if not cid_s:
            return
        clock_fn = self.__dict__.get("clock") or time.monotonic
        t = clock_fn() if now is None else float(now)
        with self._dlock():
            self.__dict__.setdefault("_last_pick_at", {})[cid_s] = t
        self._sv().note_pick(cid_s, now=t)
        self.__dict__.get("_skip_destr_logged", {}).pop(cid_s, None)

    def _is_target_node_healthy_for_converge(self, arg1: Any, arg2: Any = None) -> bool:
        """Verify `target_sid` is present in current `nodes`, running, not transitioning, not paused/dropped
        by rotation or Watcher, and not in active cross-chain hop-1 failure cooldown.
        Accepts either `(target_sid, nodes=None)` or `(nodes, target_sid)`."""
        if isinstance(arg1, str):
            target_sid = arg1
            nodes = self.__dict__.get("nodes") if arg2 is None else arg2
        else:
            nodes = arg1
            target_sid = str(arg2 or "")
        sid = str(target_sid or "").strip()
        if not sid:
            return False
        if self._is_hop1_cooled_down(sid):
            return False
        return chains_shared_vless._is_target_node_healthy_for_converge(nodes, sid)

    # ── cross-chain hop-1 failure correlation ──
    def _active_hop1_sid(self, cid: str, chain: Optional[dict], via: Optional[int] = None) -> str:
        """Return the real hop-1 proxy `sid` that `chain` is currently riding ("" for virtual carriers / unknown)."""
        if not isinstance(chain, dict):
            return ""
        fb = (self.__dict__.get("_fb_sid") or {}).get(cid)
        if fb and not chains_model.is_carrier_ref(fb):
            return str(fb)
        d0 = self._donor_of(cid, "0")
        if d0 is not None and d0.get("mode") == "via" and d0.get("sid"):
            dsid = str(d0.get("sid") or "")
            if not chains_model.is_carrier_ref(dsid):
                return dsid
        hops = chain.get("hops") or []
        nodes = list(self.__dict__.get("nodes") or [])
        via_port = _int(via) or _int((self.__dict__.get("via") or {}).get(cid))
        if hops:
            h0 = hops[0] or {}
            ref0 = str(h0.get("ref") or "") if h0.get("kind") == "proxy" else ""
            if ref0 and not chains_model.is_carrier_ref(ref0):
                if via_port and nodes:
                    n0 = next((n for n in nodes if isinstance(n, dict) and str(n.get("sid") or "") == ref0), None)
                    p0 = _port(n0) if n0 is not None else 0
                    if p0 and int(p0) != via_port:
                        by_port = next((n for n in nodes if isinstance(n, dict) and _port(n) == via_port), None)
                        if by_port is not None and by_port.get("sid"):
                            bsid = str(by_port["sid"])
                            if not chains_model.is_carrier_ref(bsid):
                                return bsid
                return ref0
        if via_port and nodes:
            by_port = next((n for n in nodes if isinstance(n, dict) and _port(n) == via_port), None)
            if by_port is not None and by_port.get("sid"):
                bsid = str(by_port["sid"])
                if not chains_model.is_carrier_ref(bsid):
                    return bsid
        return ""

    def _is_hop1_cooled_down(self, sid: str, now: Optional[float] = None) -> bool:
        sid_s = str(sid or "").strip()
        if not sid_s:
            return False
        clock_fn = self.__dict__.get("clock") or time.monotonic
        t = clock_fn() if now is None else float(now)
        with self._dlock():
            box = self.__dict__.setdefault("_hop1_shared_cooldown", {})
            for k in [k for k, until in list(box.items()) if t >= until]:
                del box[k]
            return t < box.get(sid_s, 0.0)

    def _cooled_down_hop1_sids(self, now: Optional[float] = None) -> set[str]:
        clock_fn = self.__dict__.get("clock") or time.monotonic
        t = clock_fn() if now is None else float(now)
        with self._dlock():
            box = self.__dict__.setdefault("_hop1_shared_cooldown", {})
            for k in [k for k, until in list(box.items()) if t >= until]:
                del box[k]
            return set(box)

    def _clear_hop1_e2e_failure(self, cid: str, hop1_sid: str = "") -> None:
        cid_s = str(cid or "")
        if not cid_s:
            return
        with self._dlock():
            ev_all = self.__dict__.get("_hop1_fail_events") or {}
            keys = [hop1_sid] if hop1_sid else list(ev_all)
            for s in keys:
                bucket = ev_all.get(s)
                if isinstance(bucket, dict):
                    bucket.pop(cid_s, None)
                    if not bucket:
                        ev_all.pop(s, None)

    def _record_hop1_e2e_failure(self, cid: str, hop1_sid: str,
                                 now: Optional[float] = None) -> tuple[bool, list[str]]:
        """Record an e2e / `выход не отвечает` failure on `hop1_sid` for chain `cid`.
        When >=2 distinct chains fail on `hop1_sid` within `HOP1_CORRELATED_FAIL_WINDOW_S`, marks `hop1_sid`
        cooled down for `HOP1_SHARED_FAIL_COOLDOWN_S` and returns `(True, peer_cids_to_recover)`."""
        cid_s = str(cid or "").strip()
        sid_s = str(hop1_sid or "").strip()
        if not cid_s or not sid_s or chains_model.is_carrier_ref(sid_s):
            return False, []
        clock_fn = self.__dict__.get("clock") or time.monotonic
        t = clock_fn() if now is None else float(now)
        win_s = float(HOP1_CORRELATED_FAIL_WINDOW_S)
        cool_s = float(HOP1_SHARED_FAIL_COOLDOWN_S)
        peers: list[str] = []
        triggered = False
        already_cooled = False
        all_cids: list[str] = []
        with self._dlock():
            ev_all = self.__dict__.setdefault("_hop1_fail_events", {})
            bucket = ev_all.setdefault(sid_s, {})
            for ocid in [k for k, ts in list(bucket.items()) if (t - ts) > win_s]:
                del bucket[ocid]
            bucket[cid_s] = t
            all_cids = sorted(bucket)
            cool_box = self.__dict__.setdefault("_hop1_shared_cooldown", {})
            for k in [k for k, until in list(cool_box.items()) if t >= until]:
                del cool_box[k]
            already_cooled = t < cool_box.get(sid_s, 0.0)
            if len(bucket) >= 2:
                cool_box[sid_s] = t + cool_s
                triggered = True
                peers = [c for c in all_cids if c != cid_s]
        if triggered:
            self.log(f"{cid_s}: correlated hop-1 failure on {sid_s} across {len(all_cids)} chains"
                     f" ({', '.join(all_cids)}) -> cooldown {int(cool_s)} s; reason=hop1_correlated_fail")
            return True, peers
        if already_cooled:
            return True, []
        return False, []

    def _recover_peers_on_correlated_hop1(self, hop1_sid: str, peer_cids: list[str]) -> None:
        """Wake and immediately rotate peer chains that also failed on `hop1_sid` inside the correlation window."""
        if not hop1_sid or not peer_cids:
            return
        now = self.clock()
        busy = set(self.__dict__.get("_busy") or ())
        for ocid in peer_cids:
            with self._dlock():
                self.__dict__.setdefault("_bad_bridges", {}).setdefault(ocid, {})[hop1_sid] = now
                self.__dict__.setdefault("_retry_at", {}).pop(ocid, None)
                self.__dict__.setdefault("_fails", {}).pop(ocid, None)
                self.__dict__.setdefault("_force", set()).add(ocid)
            if hasattr(self, "units") and ocid in self.units.runs:
                rrun = self.units.runs.get(ocid)
                if rrun is not None:
                    try:
                        self.units.wake_repicks(rrun)
                        rrun.kick.set()
                    except Exception:                      # noqa: BLE001
                        pass
                continue
            if ocid in busy:
                continue
            try:
                data = self.load()
                ochain = chains_model.find(data, ocid)
            except Exception:                              # noqa: BLE001
                ochain = None
            if ochain is None:
                continue
            oh0 = ((ochain.get("hops") or [{}])[0]) if ochain.get("hops") else {}
            if (oh0.get("kind") == "proxy" and str(oh0.get("ref") or "") == hop1_sid
                    and chains_model.hop_auto(oh0) and not oh0.get("lock")):
                new_sid = self._rotate_bridge(ocid, ochain)
                if new_sid:
                    self._restart_why[ocid] = (
                        f"reason=autopick: correlated hop-1 failure on {hop1_sid} -> {new_sid}"
                    )
        try:
            self.wake()
        except Exception:                                  # noqa: BLE001
            pass

    def _on_unit_hop1_e2e_fail(self, cid: str, hop1_sid: str) -> None:
        """Callback from `Units.tick` when a failover unit hits killswitch on an e2e failure."""
        corr, peers = self._record_hop1_e2e_failure(cid, hop1_sid)
        if corr and peers:
            self._recover_peers_on_correlated_hop1(hop1_sid, peers)

    # ── physical network change signal (`runtime/mods/chains/net_changed.ts`) ──
    def _net_changed_path(self) -> Optional[Path]:
        rt_dir_fn = self.__dict__.get("runtime_dir")
        if not callable(rt_dir_fn):
            return None
        try:
            return Path(rt_dir_fn()) / NET_CHANGED_FILE
        except Exception:                                  # noqa: BLE001
            return None

    def _read_net_changed_marker(self) -> Optional[tuple[int, str]]:
        path = self._net_changed_path()
        if path is None:
            return None
        try:
            st = path.stat()
            txt = path.read_text(encoding="utf-8", errors="replace").strip()
            return (int(st.st_mtime_ns), txt)
        except OSError:
            return None

    def _has_new_net_changed(self) -> bool:
        marker = self._read_net_changed_marker()
        return marker is not None and marker != self.__dict__.get("_net_changed_seen")

    def _poll_net_changed(self, data: Optional[dict] = None) -> bool:
        """Poll `runtime/mods/chains/net_changed.ts` at the start of watcher ticks.
        On a new signal: clear retry backoffs for Main/Reserve chains immediately, reset dead-exit streaks,
        and mark Main/Reserve for immediate probe/recovery."""
        marker = self._read_net_changed_marker()
        if marker is None or marker == self.__dict__.get("_net_changed_seen"):
            return False
        self._net_changed_seen = marker
        if data is None and callable(self.__dict__.get("load")):
            try:
                data = self.load()
            except Exception:                              # noqa: BLE001
                data = self.__dict__.get("_step_data")
        chains = [c for c in (data or {}).get("chains", []) if isinstance(c, dict)]
        cleared_cids: list[str] = []
        onbridge_cids: list[str] = []
        with self._dlock():
            self._net_gen = int(self.__dict__.get("_net_gen", 0)) + 1
            self._reset_dead_exit_streak(None, clear_retry=True)
            self.__dict__.get("_hop1_fail_events", {}).clear()
            self.__dict__.get("_hop1_shared_cooldown", {}).clear()
            bad_carrier = self.__dict__.get("_carrier_bad_until") or {}
            pending_nc = self.__dict__.setdefault("_net_changed_pending", set())
            for ch in chains:
                cid = str(ch.get("id") or "")
                if not cid:
                    continue
                is_mr = self._is_main_tun_chain(ch) or self._is_main_or_reserve(ch)
                is_ob = chains_model.is_bridgeless_onbridge(ch)
                if is_mr or is_ob:
                    self.__dict__.setdefault("_retry_at", {}).pop(cid, None)
                    self.__dict__.setdefault("_fails", {}).pop(cid, None)
                    self.__dict__.setdefault("_checked_at", {}).pop(cid, None)
                    self.__dict__.setdefault("_node_fast_n", {}).pop(cid, None)
                    self.__dict__.setdefault("_node_fast_at", {}).pop(cid, None)
                    self.__dict__.setdefault("_force", set()).add(cid)
                    if is_mr:
                        cleared_cids.append(cid)
                    else:
                        onbridge_cids.append(cid)
                        pending_nc.add(cid)
                        for k in [k for k in list(bad_carrier) if isinstance(k, tuple) and k and k[0] == cid]:
                            bad_carrier.pop(k, None)
        if hasattr(self, "units"):
            for rcid, rrun in list(self.units.runs.items()):
                if self._is_main_tun_chain(rrun.chain) or self._is_main_or_reserve(rrun.chain):
                    try:
                        with rrun.lock:
                            for ur in rrun.units.values():
                                ur.probed_at = None
                            rrun.par_probed_at = None
                        self.units.wake_repicks(rrun)
                        rrun.kick.set()
                    except Exception:                      # noqa: BLE001
                        pass
        ts_label = marker[1] or str(marker[0])
        extra_ob = f" (+ On-Bridge: {', '.join(onbridge_cids)})" if onbridge_cids else ""
        self.log(f"network change detected ({ts_label}): cleared backoffs for"
                 f" {', '.join(cleared_cids) or 'Main/Reserve'}{extra_ob} and prioritized Main recovery; reason=net_changed")
        return True

    def _wg_clock_guard(self):
        """Return injected or singleton WgClockGuard."""
        g = self.__dict__.get("clock_guard")
        if g is not None:
            return g
        from vless2socks import wg_clock_guard
        return wg_clock_guard.get_guard()

    def _exit_node_url(self, sid: str) -> str:
        """Cached NODE_CONF URL of a WireGuard/AmneziaWG exit node (never logged)."""
        sid_s = str(sid or "").strip()
        if not sid_s:
            return ""
        cache = self.__dict__.setdefault("_wg_url_cache", {})
        if sid_s in cache:
            return cache[sid_s]
        host = self.__dict__.get("host")
        if host is None or not callable(getattr(host, "node_conf", None)):
            return ""
        try:
            conf = host.node_conf(sid_s) or {}
        except Exception:                                  # noqa: BLE001
            return ""
        url = str(conf.get("url") or "").strip() if conf.get("ok") else ""
        if url:
            cache[sid_s] = url
        return url

    def _wg_clock_check_for_chain(self, chain: dict, nodes: list):
        """Check Clock Guard status for a chain whose exit node is WireGuard/AmneziaWG."""
        try:
            ni = chains_model.node_index(chain)
            if ni is None or not (0 <= ni < len(chain.get("hops") or [])):
                return None
            sid = str((chain["hops"][ni] or {}).get("ref") or "")
            if _proto(nodes or [], sid) not in ("wireguard", "amneziawg"):
                return None
            url = self._exit_node_url(sid)
            if not url:
                return None
            return self._wg_clock_guard().check_peer_status(url)
        except Exception:                                  # noqa: BLE001
            return None

    def _note_wg_chain_ok(self, chain: dict, nodes: list) -> None:
        """Notify Clock Guard that a WireGuard/AmneziaWG exit chain succeeded (updates/clears TAI64N watermark)."""
        try:
            ni = chains_model.node_index(chain)
            if ni is None or not (0 <= ni < len(chain.get("hops") or [])):
                return
            sid = str((chain["hops"][ni] or {}).get("ref") or "")
            if _proto(nodes or [], sid) not in ("wireguard", "amneziawg"):
                return
            url = self._exit_node_url(sid)
            if url:
                self._wg_clock_guard().note_peer_ok(url)
        except Exception:                                  # noqa: BLE001
            pass

    def _carrier_ref_of_chain(self, chain: Optional[dict]) -> Optional[str]:
        if not chain:
            return None
        if self._is_main_tun_chain(chain):
            return MAIN2_PAR_ID if chains_model.main_slot(chain) == 2 else MAIN_PAR_ID
        rslot = chains_model.reserve_slot(chain)
        if rslot == 1:
            return "@reserve"
        if rslot and int(rslot) >= 2:
            return f"@reserve{int(rslot)}"
        return None

    def _notify_dependents_on_carrier_up(self, carrier_cid: str, carrier_chain: dict, restarted: bool) -> None:
        """When Main/Reserve recovers (or restarts cleanly), wake dependent carrier-backed chains (On-Bridge or Main
        riding Reserve) that are unhealthy or awaiting post-net_changed refresh so stale UDP sockets recover immediately."""
        cref = self._carrier_ref_of_chain(carrier_chain)
        if not cref:
            return
        data = self.__dict__.get("_step_data") or {}
        chains = [c for c in data.get("chains", []) if isinstance(c, dict)]
        if not chains:
            return
        ov_map = self.__dict__.get("_carrier_override") or {}
        pending_nc = self.__dict__.setdefault("_net_changed_pending", set())
        woke: list[str] = []
        with self._dlock():
            for ch in chains:
                ocid = str(ch.get("id") or "")
                if not ocid or ocid == carrier_cid or not self._has_carrier_hop0(ch):
                    continue
                primary = str(((ch.get("hops") or [{}])[0]).get("ref") or "")
                active_ref = ov_map.get(ocid) or primary
                if active_ref != cref:
                    continue
                st_ok = (self.chain_state.get(ocid) or {}).get("ok") is True
                need_wake = (not st_ok) or (ocid in pending_nc) or restarted
                if not need_wake:
                    continue
                self.__dict__.setdefault("_retry_at", {}).pop(ocid, None)
                self.__dict__.setdefault("_fails", {}).pop(ocid, None)
                self.__dict__.setdefault("_checked_at", {}).pop(ocid, None)
                self.__dict__.setdefault("_node_fast_n", {}).pop(ocid, None)
                self.__dict__.setdefault("_node_fast_at", {}).pop(ocid, None)
                self.__dict__.setdefault("_force", set()).add(ocid)
                woke.append(ocid)
        if woke:
            self.log(f"{carrier_cid}: carrier {cref} up -> waking dependent On-Bridge chains: {', '.join(woke)}")
            try:
                self.wake()
            except Exception:                              # noqa: BLE001
                pass

    def _prioritize_jobs_for_net_change(self, data: Optional[dict], jobs: list[str]) -> list[str]:
        """Order step jobs so Main/System-TUN chains probe/recover FIRST, then Reserve chains, then others."""
        def _tier(cid: str) -> int:
            ch = chains_model.find(data or {}, cid)
            if self._is_main_tun_chain(ch):
                return 0
            if chains_model.is_reserve_chain(ch):
                return 1
            return 2
        return sorted(jobs, key=_tier)

    # ── dead-exit exponential backoff & streak reset ──
    def _in_dead_exit_backoff(self, cid: str) -> bool:
        """True after `DEAD_CHAIN_FAST_CYCLES` consecutive failed checks without reaching `ok=True`."""
        return int((self.__dict__.get("_dead_exit_streak") or {}).get(str(cid or ""), 0)) >= DEAD_CHAIN_FAST_CYCLES

    def _reset_dead_exit_streak(self, cid: Optional[str] = None, *, clear_retry: bool = False) -> None:
        with self._dlock():
            streaks = self.__dict__.setdefault("_dead_exit_streak", {})
            hks = self.__dict__.setdefault("_dead_exit_hk", {})
            fast_n = self.__dict__.get("_node_fast_n") or {}
            fast_at = self.__dict__.get("_node_fast_at") or {}
            if cid is None:
                affected = list(streaks)
                streaks.clear()
                hks.clear()
                fast_n.clear()
                fast_at.clear()
                if clear_retry:
                    retry_box = self.__dict__.get("_retry_at") or {}
                    fails_box = self.__dict__.get("_fails") or {}
                    for c in affected:
                        retry_box.pop(c, None)
                        fails_box.pop(c, None)
            else:
                cid_s = str(cid or "")
                streaks.pop(cid_s, None)
                hks.pop(cid_s, None)
                fast_n.pop(cid_s, None)
                fast_at.pop(cid_s, None)
                if clear_retry:
                    (self.__dict__.get("_retry_at") or {}).pop(cid_s, None)
                    (self.__dict__.get("_fails") or {}).pop(cid_s, None)

    def _check_user_edit_streak_reset(self, cid: str, chain: dict) -> None:
        """Reset dead-exit backoff streak immediately if the user edited the chain's hops / node_hop."""
        hks = self.__dict__.get("_dead_exit_hk") or {}
        prev_hk = hks.get(cid)
        if prev_hk is not None and prev_hk != self._hops_key(chain):
            self._reset_dead_exit_streak(cid, clear_retry=True)

    def _sv(self) -> chains_shared_vless.SharedVlessCoordinator:
        sv = self.__dict__.get("shared_vless")
        if sv is None:
            clock = self.__dict__.get("clock") or time.monotonic
            now_text = self.__dict__.get("now_text") or _now_text
            sv = chains_shared_vless.SharedVlessCoordinator(clock=clock, now_text=now_text)
            self.shared_vless = sv
        return sv

    @staticmethod
    def _sv_enabled() -> bool:
        fn = getattr(chains_model, "main_reserve_shared_vless_enabled", None)
        if fn is None:
            return False
        try:
            return bool(fn())
        except Exception:                                  # noqa: BLE001
            return False

    @staticmethod
    def _is_main_or_reserve(chain: Optional[dict]) -> bool:
        if not chain:
            return False
        fn = getattr(chains_model, "is_main_or_reserve", None)
        if fn is not None:
            try:
                return bool(fn(chain))
            except Exception:                              # noqa: BLE001
                return False
        try:
            return bool(chains_model.is_system_tun(chain) or chains_model.reserve_slot(chain))
        except Exception:                                  # noqa: BLE001
            return False

    @staticmethod
    def _is_vless_node(nodes: list, sid: Any) -> bool:
        sid = str(sid or "")
        if not sid:
            return False
        fn = getattr(chains_model, "is_vless_node", None)
        if fn is not None:
            try:
                return bool(fn(nodes, sid))
            except Exception:                              # noqa: BLE001
                return False
        return _proto(nodes, sid).lower() == "vless"

    def _sv_states(self) -> dict:
        with self._dlock():
            return {cid: dict(v) for cid, v in (self.__dict__.get("chain_state") or {}).items()
                    if isinstance(v, dict)}

    def _sv_publish(self, cid: str) -> None:
        """Update STATE[cid]['shared_vless'] when active; remove the key cleanly when idle / disabled."""
        sv_state = self._sv().state_for(cid, now=self.clock()) if self._sv_enabled() else None
        if sv_state:
            self._put(cid, shared_vless=sv_state)
            return
        with self._dlock():
            st = (self.__dict__.get("chain_state") or {}).get(cid)
            if st is not None:
                st.pop("shared_vless", None)

    def _note_ready_donors(self, cid: str) -> None:
        """Arm convergence when a donor on Main/Reserve has confirmed end-to-end ok=True."""
        if not self._sv_enabled():
            return
        data = self.__dict__.get("_step_data")
        if data is None:
            try:
                data = self.load()
            except Exception:                              # noqa: BLE001
                data = None
        chain = chains_model.find(data or {}, cid)
        if not self._is_main_or_reserve(chain):
            return
        nodes = list(self.__dict__.get("nodes") or [])
        now = self.clock()
        sv = self._sv()
        armed_any = False
        for _k, d in self.donors_of(cid).items():
            sid = str(d.get("sid") or "")
            if d.get("ok") is True and sid and self._is_vless_node(nodes, sid):
                sv.note_donor_ready(cid, sid, int(d.get("index") or 0), d.get("unit"), now=now)
                armed_any = True
        if armed_any:
            self._sv_publish(cid)

    def _on_subchain_switch(self, cid: str, uid: str, sid: str) -> None:
        """Arm convergence when a Main/Reserve front switches to an eligible subchain riding VLESS `sid`."""
        if not self._sv_enabled() or not sid:
            return
        run = self.units.runs.get(cid) if hasattr(self, "units") else None
        chain = run.chain if run is not None and run.chain else None
        if chain is None:
            data = self.__dict__.get("_step_data")
            if data is None:
                try:
                    data = self.load()
                except Exception:                          # noqa: BLE001
                    data = None
            chain = chains_model.find(data or {}, cid)
        if not self._is_main_or_reserve(chain):
            return
        nodes = list(run.nodes if (run is not None and run.nodes) else (self.__dict__.get("nodes") or []))
        if not self._is_vless_node(nodes, sid):
            return
        self._sv().note_subchain_switch(cid, uid, sid, now=self.clock())
        self._sv_publish(cid)

    def _preferred_vless_sids(self, cid: str, data: Optional[dict] = None,
                              nodes: Optional[list] = None) -> list[str]:
        """Working VLESS sids preferred for Main/Reserve repicks: signaled Reserve sids first, then working peer
        Main/Reserve VLESS proxies, then armed convergence targets and other working VLESS proxies."""
        if not self._sv_enabled():
            return []
        if data is None:
            data = self.__dict__.get("_step_data")
            if data is None:
                try:
                    data = self.load()
                except Exception:                          # noqa: BLE001
                    data = None
        chain = chains_model.find(data or {}, cid)
        if not self._is_main_or_reserve(chain):
            return []
        nodes = list(self.__dict__.get("nodes") or []) if nodes is None else list(nodes)
        sv = self._sv()
        is_rsv = chains_model.is_reserve_chain(chain)
        blocked_main_donors = self._main_donor_sids(data) if is_rsv else set()
        cooled_hop1 = self._cooled_down_hop1_sids()
        out: list[str] = []
        sig_sids = [s for s in sv.signaled_sids(exclude_cid=cid)
                    if self._is_vless_node(nodes, s) and s not in blocked_main_donors and s not in cooled_hop1]
        for s in sig_sids:
            if s not in out:
                out.append(s)
        work_fn = getattr(chains_model, "working_vless_proxies", None)
        if work_fn is not None and data:
            try:
                try:
                    rows = list(work_fn(data, self._sv_states(), nodes, skip_cid=cid, signaled=sig_sids,
                                        exclude_main_donors=is_rsv) or [])
                except TypeError:
                    rows = list(work_fn(data, self._sv_states(), nodes, skip_cid=cid, signaled=sig_sids) or [])
            except Exception:                              # noqa: BLE001
                rows = []
            for r in rows:
                s = str((r or {}).get("sid") or "")
                if (s and s not in out and s not in blocked_main_donors and s not in cooled_hop1
                        and self._is_vless_node(nodes, s)):
                    out.append(s)
        for ent in sv.armed_targets(exclude_cid=cid, now=self.clock()):
            s = str(ent.get("sid") or "")
            if (s and s not in out and s not in blocked_main_donors and s not in cooled_hop1
                    and self._is_vless_node(nodes, s)):
                out.append(s)
        return out

    def _active_vless_of(self, cid: str, chain: dict, st: dict,
                         nodes: list) -> tuple[str, int, Optional[str], Optional[int], bool]:
        """Extract active working VLESS `(sid, hop, unit, ms, from_donor)` of running `ok=True` chain `cid`.
        Never misattributes a donor-carried unit/hop to its dead stored `ref`."""
        run = self.units.runs.get(cid) if hasattr(self, "units") else None
        if run is not None and self.units.running(cid):
            with run.lock:
                uid = run.active
                h = run.health.get(uid) if uid else None
                ur = run.units.get(uid) if uid else None
                eligible = bool(uid and h is not None and h.eligible() and ur is not None)
                u_ref = str(ur.ref or "") if ur is not None else ""
                u_ms = h.ms if h is not None else None
            if eligible:
                # Donor on this active unit takes precedence: never leak dead ur.ref while donor carries it
                d_u = self._donor_of(cid, f"u:{uid}")
                if d_u is not None:
                    dsid = str(d_u.get("sid") or "")
                    if d_u.get("ok") is True and self._is_vless_node(nodes, dsid):
                        dms = d_u.get("ms") if d_u.get("ms") is not None else u_ms
                        return dsid, 0, uid, dms, True
                    return "", 0, None, None, False
                # Active parallel/donor row on hop 0 takes precedence if carrying traffic
                par0 = (st.get("par") or {}).get("0") or []
                act_par = next((r for r in par0 if isinstance(r, dict) and r.get("active")), None)
                if act_par is not None:
                    if act_par.get("ok"):
                        rsid = str(act_par.get("sid") or "")
                        if self._is_vless_node(nodes, rsid):
                            rms = act_par.get("ms") if act_par.get("ms") is not None else u_ms
                            return rsid, 0, uid, rms, bool(act_par.get("donor"))
                    return "", 0, None, None, False
                if u_ref and self._is_vless_node(nodes, u_ref):
                    return u_ref, 0, uid, u_ms, False
            return "", 0, None, None, False
        if not st.get("running") or st.get("ok") is not True:
            return "", 0, None, None, False
        hops_ok = st.get("hops")
        if isinstance(hops_ok, list) and hops_ok and not all(x is True for x in hops_ok):
            return "", 0, None, None, False
        # Front chain represented via state only (e.g. units list in state)
        for urow in st.get("units") or []:
            if isinstance(urow, dict) and urow.get("active") and urow.get("ok") is True and not urow.get("kill"):
                uid = str(urow.get("id") or "")
                d_u = (self._donor_of(cid, f"u:{uid}") if uid else None) or (
                    (st.get("donor") or {}).get(f"u:{uid}") if uid and isinstance(st.get("donor"), dict) else None)
                if isinstance(d_u, dict) and d_u.get("sid"):
                    dsid = str(d_u.get("sid") or "")
                    if d_u.get("ok") is True and self._is_vless_node(nodes, dsid):
                        return dsid, 0, uid or None, d_u.get("ms") if d_u.get("ms") is not None else urow.get("ms"), True
                    return "", 0, None, None, False
                usid = str(urow.get("ref") or "")
                if self._is_vless_node(nodes, usid):
                    return usid, 0, uid or None, urow.get("ms"), False
                return "", 0, None, None, False
        # Plain chain: check active "via" donor on hop 0 (never leak dead hops[0]["ref"] while donor is present)
        d0 = self._donor_of(cid, "0")
        if d0 is not None and d0.get("mode") == "via":
            dsid = str(d0.get("sid") or "")
            if d0.get("ok") is True and self._is_vless_node(nodes, dsid):
                return dsid, 0, None, st.get("ping_ms"), True
            return "", 0, None, None, False
        # Plain chain: check active parallel/donor row on hop 0
        par0 = (st.get("par") or {}).get("0") or []
        act_par = next((r for r in par0 if isinstance(r, dict) and r.get("active")), None)
        if act_par is not None:
            if act_par.get("ok"):
                rsid = str(act_par.get("sid") or "")
                if self._is_vless_node(nodes, rsid):
                    rms = act_par.get("ms") if act_par.get("ms") is not None else st.get("ping_ms")
                    return rsid, 0, None, rms, bool(act_par.get("donor"))
            return "", 0, None, None, False
        # Plain chain: fallback direct set
        fb = self._fb_sid.get(cid) if hasattr(self, "_fb_sid") else None
        if fb and self._is_vless_node(nodes, fb):
            return str(fb), 0, None, st.get("ping_ms"), False
        # Plain chain: hop 0 ref (when state records `via`, verify it matches ref0's port so stale ok never leaks)
        hops = chain.get("hops") or []
        if hops:
            ref0 = str((hops[0] or {}).get("ref") or "")
            if ref0 and self._is_vless_node(nodes, ref0):
                st_via = int(st.get("via") or 0)
                if st_via:
                    node0 = next((n for n in nodes if str(n.get("sid") or "") == ref0), None)
                    p0 = int(_port(node0) or 0) if node0 is not None else 0
                    if p0 and st_via != p0:
                        return "", 0, None, None, False
                return ref0, 0, None, st.get("ping_ms"), False
        return "", 0, None, None, False

    def _shared_vless_signals(self, data: Optional[dict] = None, nodes: Optional[list] = None,
                              only_cid: str = "") -> list[dict]:
        """Observe enabled Reserve chains (Р1 / Р2) and dispatch stability signals to donors & subchains."""
        sv = self._sv()
        if not self._sv_enabled():
            cleared = sv.clear_all()
            for cid in cleared:
                self._sv_publish(cid)
            return []
        if data is None:
            data = self.__dict__.get("_step_data")
            if data is None:
                try:
                    data = self.load()
                except Exception:                          # noqa: BLE001
                    return []
        nodes = list(self.__dict__.get("nodes") or []) if nodes is None else list(nodes)
        now = self.clock()
        emitted: list[dict] = []
        rslot_fn = getattr(chains_model, "reserve_slot", None)
        if rslot_fn is None:
            return []
        chains = [c for c in (data or {}).get("chains", []) if isinstance(c, dict)]
        for chain in chains:
            cid = str(chain.get("id") or "")
            if not cid or (only_cid and cid != only_cid):
                continue
            slot = int(rslot_fn(chain) or 0)
            if not slot:
                continue
            if not self._slot_on(chain):
                sv.clear_source(cid)
                self._sv_publish(cid)
                continue
            st = self.state_of(cid)
            run = self.units.runs.get(cid) if hasattr(self, "units") else None
            if run is not None:
                running = self.units.running(cid)
                with run.lock:
                    act = run.health.get(run.active) if run.active else None
                    chain_ok = bool(running and act is not None and act.eligible())
            else:
                running = bool(st.get("running"))
                hops_ok = st.get("hops")
                chain_ok = bool(running and st.get("ok") is True
                                and (not isinstance(hops_ok, list) or not hops_ok or all(x is True for x in hops_ok)))
            if running and chain_ok:
                active_sid, hop, unit, ms, from_donor = self._active_vless_of(cid, chain, st, nodes)
            else:
                active_sid, hop, unit, ms, from_donor = "", 0, None, None, False
            sig = sv.observe_reserve(
                cid, slot, running=running, chain_ok=chain_ok, active_sid=active_sid,
                hop=hop, unit=unit, ms=ms, from_donor=from_donor, now=now,
            )
            self._sv_publish(cid)
            if sig is not None:
                sig_sid = str(sig["sid"])
                self.log(f"{cid}: reserve stable ({int(sig['stable_for'])} s, chain up on {sig_sid})"
                         " -> signal to donors and subchains; reason=reserve_stable_signal")
                # 1. Clear bad-marks for the newly proven-working VLESS proxy across bridges, donors, and units
                with self._lock:
                    for marks in list(self._bad_bridges.values()):
                        if isinstance(marks, dict):
                            marks.pop(sig_sid, None)
                with self._dlock():
                    for marks in list(self._dd("_donor_bad").values()):
                        if isinstance(marks, dict):
                            marks.pop(sig_sid, None)
                    said = self._dd("_donor_none_at")
                    tried = self._dd("_donor_tried_at")
                    rcp = set(self.__dict__.get("_donor_rcp") or ())
                    for box in (said, tried):
                        for k in [k for k in box if not rcp or k[0] in rcp]:
                            del box[k]
                # 2. Signal subchains of all running Main/Reserve front chains (wake sleeping repicks + clear bad)
                if hasattr(self, "units"):
                    for rcid, rrun in list(self.units.runs.items()):
                        if not self._is_main_or_reserve(rrun.chain):
                            continue
                        self.units.wake_repicks(rrun, clear_bad_sid=sig_sid)
                # 3. Unblock backed-off / down Main/Reserve plain peers and wake Watcher immediately
                with self._lock:
                    for ch_other in chains:
                        ocid = str(ch_other.get("id") or "")
                        if not ocid or ocid == cid or not self._is_main_or_reserve(ch_other):
                            continue
                        ost = self.chain_state.get(ocid) or {}
                        if ost.get("ok") is not True or ocid in self._retry_at:
                            self._retry_at.pop(ocid, None)
                            self._force.add(ocid)
                try:
                    self.wake()
                except Exception:                          # noqa: BLE001
                    pass
                emitted.append(sig)
        return emitted

    def _shared_vless_tick(self, cid: str) -> None:
        """Hook called at the end of Units.tick(cid) for Reserve signals, e2e tracking, and in-flight confirm."""
        if not self._sv_enabled():
            return
        run = self.units.runs.get(cid) if hasattr(self, "units") else None
        if run is None:
            return
        with run.lock:
            chain = run.chain
            if not chain or not self._is_main_or_reserve(chain):
                return
            nodes = list(run.nodes or self.__dict__.get("nodes") or [])
            act_uid = run.active
            act_h = run.health.get(act_uid) if act_uid else None
            act_eligible = bool(act_uid and act_h is not None and act_h.eligible())
            act_ms = act_h.ms if act_h is not None else None
        now = self.clock()
        sv = self._sv()
        # If the active unit is carried by a hop-1 donor and just confirmed e2e eligible, mark donor ok=True & arm!
        if act_eligible and act_uid:
            d = self._donor_of(cid, f"u:{act_uid}")
            if d is not None:
                with self._dlock():
                    d["ok"] = True
                    d["active"] = True
                    if act_ms is not None:
                        d["ms"] = act_ms
                self._donor_publish(cid)
                self._note_ready_donors(cid)
        st = self.state_of(cid)
        active_sid, _hop, _unit, _ms, from_donor = self._active_vless_of(cid, chain, st, nodes)
        sv.observe_e2e(cid, active_sid, bool(active_sid), now=now)
        infl = sv.in_flight
        if (infl is not None and infl.get("cid") == cid and act_eligible
                and active_sid == infl.get("target_sid") and not from_donor):
            sv.confirm_switch(cid, True, now=now)
            self._sv_publish(cid)
        rslot_fn = getattr(chains_model, "reserve_slot", None)
        if rslot_fn is not None and int(rslot_fn(chain) or 0):
            data = self.__dict__.get("_step_data")
            if data is None:
                try:
                    data = self.load()
                except Exception:                          # noqa: BLE001
                    data = {"chains": [chain]}
            self._shared_vless_signals(data=data, nodes=nodes, only_cid=cid)

    def _managed_vless_failing(self, cid: str, st: dict, nodes: list, cur_ref: str, chain_e2e_ok: bool) -> bool:
        """True when a managed VLESS-entry chain (triple_vless_awg) is down, has an error,
        or its current hop-1 primary VLESS is failing / stopped / held / marked bad."""
        if not chain_e2e_ok or bool(st.get("error")):
            return True
        par0 = (st.get("par") or {}).get("0") or []
        if cur_ref:
            cur_row = next((r for r in par0 if isinstance(r, dict) and str(r.get("sid") or "") == cur_ref), None)
            if cur_row is not None and cur_row.get("ok") is False:
                return True
            cur_node = next((n for n in nodes if str(n.get("sid") or "") == cur_ref), None)
            if cur_node is None or not cur_node.get("running"):
                return True
            if chains_model.watcher_hold(cur_ref) or cur_ref in self._bad(cid):
                return True
        return False

    def _shared_vless_converge(self, data: Optional[dict] = None, nodes: Optional[list] = None,
                               apps: Any = None) -> Optional[dict]:
        """Gradual staggered convergence of running Main/Reserve chains onto proven-working VLESS proxies.
        Starts at most ONE switch per pass, only after end-to-end connectivity is confirmed + held."""
        sv = self._sv()
        if not self._sv_enabled():
            cleared = sv.clear_all()
            for c in cleared:
                self._sv_publish(c)
            return None
        if data is None:
            data = self.__dict__.get("_step_data")
            if data is None:
                try:
                    data = self.load()
                except Exception:                          # noqa: BLE001
                    return None
        nodes = list(self.__dict__.get("nodes") or []) if nodes is None else list(nodes)
        now = self.clock()
        states = self._sv_states()
        chains = [c for c in (data or {}).get("chains", []) if isinstance(c, dict)]

        # 1. Track e2e readiness for every running Main/Reserve chain and confirm any completed in-flight switch
        active_map: dict[str, tuple[str, int, Optional[str], Optional[int], bool]] = {}
        for ch in chains:
            cid = str(ch.get("id") or "")
            if not cid or not self._is_main_or_reserve(ch):
                continue
            st = states.get(cid) or {}
            act = self._active_vless_of(cid, ch, st, nodes)
            active_map[cid] = act
            sv.observe_e2e(cid, act[0], bool(act[0]), now=now)

        infl = sv.in_flight
        if infl is not None:
            ic = str(infl.get("cid") or "")
            tsid = str(infl.get("target_sid") or "")
            started_at = float(infl.get("started_at") or 0.0)
            act_ic = active_map.get(ic)
            if act_ic is not None and act_ic[0] == tsid and not act_ic[4]:
                is_ic_front = hasattr(self, "units") and ic in self.units.runs and self.units.running(ic)
                if is_ic_front:
                    sv.confirm_switch(ic, True, now=now)
                    self._sv_publish(ic)
                else:
                    # Plain chain: require a NEW post-switch check on target_sid's port (never confirm stale ok!)
                    checked_at = self._checked_at.get(ic)
                    st_ic = states.get(ic) or {}
                    st_via = int(st_ic.get("via") or 0)
                    tnode = next((n for n in nodes if str(n.get("sid") or "") == tsid), None)
                    tport = int(_port(tnode) or 0) if tnode is not None else 0
                    if checked_at is not None and checked_at > started_at and (not tport or not st_via or st_via == tport):
                        sv.confirm_switch(ic, True, now=now)
                        self._sv_publish(ic)

        target_fn = getattr(chains_model, "shared_vless_target", None)
        if target_fn is None:
            return None

        def _call_target(ch_arg, unit_arg, triggers):
            try:
                return target_fn(data, ch_arg, 0, states, nodes=nodes, apps_data=apps,
                                 unit=unit_arg, signaled=triggers, only_sids=triggers)
            except TypeError:                              # older model without only_sids
                res = target_fn(data, ch_arg, 0, states, nodes=nodes, apps_data=apps,
                                unit=unit_arg, signaled=triggers)
                return res if (res is not None and str(res.get("sid") or "") in triggers) else None

        # 2. Evaluate Main/Reserve chains that already have confirmed end-to-end connectivity (Main 1/2 ALWAYS first)
        for p_cid, p_at in list((self.__dict__.get("_last_pick_at") or {}).items()):
            prev_sv_at = sv.last_pick_at(p_cid)
            if prev_sv_at is None or float(p_at) > prev_sv_at:
                sv.note_pick(p_cid, now=float(p_at))
        ordered_chains = sorted(chains, key=lambda c: 0 if self._is_main_tun_chain(c) else 1)
        main_donor_sids = self._main_donor_sids(data)
        for ch in ordered_chains:
            cid = str(ch.get("id") or "")
            if not cid or not (self._is_main_or_reserve(ch) or self._is_main_tun_chain(ch)):
                continue
            if not self._slot_on(ch):
                continue
            is_ch_main = self._is_main_tun_chain(ch)
            is_ch_rsv = chains_model.is_reserve_chain(ch)
            st = states.get(cid) or {}
            run = self.units.runs.get(cid) if hasattr(self, "units") else None
            is_front = run is not None and self.units.running(cid)
            run_order: list[str] = []
            if is_front:
                with run.lock:
                    act_uid = run.active
                    act_h = run.health.get(act_uid) if act_uid else None
                    act_ur = run.units.get(act_uid) if act_uid else None
                    chain_e2e_ok = bool(act_uid and act_h is not None and act_h.eligible())
                    cur_ref = str(act_ur.ref or "") if act_ur is not None else ""
                    run_order = list(run.order)
                has_donor = bool(self._donor_of(cid, f"u:{act_uid}")) if act_uid else False
            else:
                act_uid = None
                hops_ok = st.get("hops")
                chain_e2e_ok = bool(st.get("running") and st.get("ok") is True
                                    and (not isinstance(hops_ok, list) or not hops_ok
                                         or all(x is True for x in hops_ok)))
                cur_ref = str(((ch.get("hops") or [{}])[0]).get("ref") or "")
                has_donor = bool(self._donor_of(cid, "0"))
            managed_fn = getattr(chains_model, "chain_managed_mode", None)
            managed_mode = (managed_fn(ch) if callable(managed_fn)
                            else getattr(chains_model, "MAIN_MODE_MANUAL", "manual"))
            is_managed = managed_mode != getattr(chains_model, "MAIN_MODE_MANUAL", "manual")
            is_managed_vless = managed_mode in (
                getattr(chains_model, "MAIN_MODE_TRIPLE_VLESS_AWG", "triple_vless_awg"),
                getattr(chains_model, "MAIN_MODE_TRIPLE_VLESS_PLUS_AWG", "triple_vless_plus_awg"),
            )
            managed_vless_rescue = (
                is_managed_vless
                and self._managed_vless_failing(cid, st, nodes, cur_ref, chain_e2e_ok)
            )
            if not chain_e2e_ok and not managed_vless_rescue:
                continue
            # Managed multi-entry modes (3xVLESS -> AWG, 3xAWG -> AWG, 2xAWG -> 2xAWG) deliberately diversify
            # their hop-1 entries across Main/Reserve and run seamless UDP failover across their own slots.
            # Converging a healthy managed chain onto a peer's VLESS restarts it unnecessarily and fights with
            # `_apply_managed_chain_mode` deprioritization (causing a 30s restart ping-pong).
            # However, when a managed VLESS-entry chain (triple_vless_awg) is failing / down / degraded,
            # allow it to rescue onto a proven working VLESS donor instead of starving.
            if is_managed and not has_donor and not managed_vless_rescue:
                continue

            sig_sids = [s for s in sv.signaled_sids(exclude_cid=cid)
                        if self._is_vless_node(nodes, s)
                        and self._is_target_node_healthy_for_converge(nodes, s)
                        and not (is_ch_rsv and s in main_donor_sids)]
            armed_all = sv.armed_targets(now=now)
            armed_sids = [str(a["sid"]) for a in armed_all
                          if self._is_vless_node(nodes, a.get("sid"))
                          and self._is_target_node_healthy_for_converge(nodes, str(a.get("sid") or ""))
                          and not (is_ch_rsv and str(a.get("sid") or "") in main_donor_sids)]
            peer_e2e_sids: list[str] = []
            if managed_vless_rescue:
                for ocid, oact in active_map.items():
                    if ocid == cid:
                        continue
                    osid = str(oact[0] or "")
                    if (osid and self._is_vless_node(nodes, osid)
                            and self._is_target_node_healthy_for_converge(nodes, osid)
                            and not (is_ch_rsv and osid in main_donor_sids)):
                        peer_e2e_sids.append(osid)
            trigger_sids = list(dict.fromkeys(sig_sids + armed_sids + peer_e2e_sids))
            if not trigger_sids:
                continue
            actual_healthy = bool(chain_e2e_ok and not st.get("error"))
            is_destructive = (not is_front) and actual_healthy
            if is_ch_main and is_destructive:
                cand_sid = next((s for s in trigger_sids if s and s != cur_ref), "")
                if cand_sid:
                    _ok_m, why_m = sv.try_begin_switch(
                        cid, cand_sid, now, chain_e2e_ok=True,
                        target_e2e_since=sv.target_e2e_since(cand_sid),
                        reason="skip_destructive_on_main", states=states,
                        is_main=True, destructive=True, nodes=nodes,
                    )
                    if why_m == "skip_destructive_on_main":
                        skip_box = self.__dict__.setdefault("_skip_destr_logged", {})
                        if skip_box.get(cid) != cand_sid:
                            skip_box[cid] = cand_sid
                            self.log(f"{cid}: shared VLESS converge -> {cand_sid} blocked on healthy non-units"
                                     " main chain; reason=skip_destructive_on_main")
                continue

            # Pick convergence target: for front chains check active unit AND standby units' pools!
            target = None
            if is_front:
                check_units = ([act_uid] if act_uid else []) + [u for u in run_order if u != act_uid]
                for u_try in check_units:
                    cand_t = _call_target(ch, u_try, trigger_sids)
                    if (cand_t is not None and cand_t.get("in_pool")
                            and self._is_target_node_healthy_for_converge(nodes, str(cand_t.get("sid") or ""))):
                        target = cand_t
                        break
            else:
                cand_t = _call_target(ch, None, trigger_sids)
                if (cand_t is not None and cand_t.get("in_pool")
                        and self._is_target_node_healthy_for_converge(nodes, str(cand_t.get("sid") or ""))):
                    target = cand_t

            if target is None and has_donor:
                own_armed = [a for a in armed_all if a.get("cid") == cid and a.get("kind") == "donor"
                             and int(a.get("hop") or 0) == 0]
                for a in own_armed:
                    asid = str(a.get("sid") or "")
                    if not asid or asid == cur_ref or not self._is_vless_node(nodes, asid):
                        continue
                    if not self._is_target_node_healthy_for_converge(nodes, asid):
                        continue
                    if is_ch_rsv and asid in main_donor_sids:
                        continue
                    node_a = next((n for n in nodes if str(n.get("sid") or "") == asid), None)
                    port_a = _port(node_a) if node_a and node_a.get("running") else 0
                    if not port_a:
                        continue
                    if is_front:
                        check_units = ([act_uid] if act_uid else []) + [u for u in run_order if u != act_uid]
                        in_any = any(asid in {c["sid"] for c in chains_failover.bridge_pool(
                            ch, nodes, apps, data, uid=u_try)} for u_try in check_units)
                    else:
                        in_any = asid in {c["sid"] for c in chains_model.pool_candidates(
                            ch, 0, nodes=nodes, apps_data=apps, data=data) if not c["why"]}
                    if in_any:
                        target = {"sid": asid, "from_cid": cid, "from_name": ch.get("name") or cid,
                                  "from_hop": 0, "from_unit": act_uid, "ms": None, "peer": True,
                                  "signaled": False, "from_donor": True, "in_pool": True, "port": int(port_a)}
                        break
            if target is None or not target.get("in_pool"):
                continue
            target_sid = str(target.get("sid") or "")
            target_port = int(target.get("port") or 0)
            if not target_sid or not target_port:
                continue
            if not self._is_target_node_healthy_for_converge(nodes, target_sid):
                continue
            if is_ch_rsv and target_sid in main_donor_sids:
                continue
            act_cur = active_map.get(cid)
            if (cur_ref == target_sid or (act_cur is not None and act_cur[0] == target_sid and not act_cur[4])) and not has_donor:
                continue
            # Never touch locked / non-auto hop 0 on a plain chain
            if not is_front:
                h0 = (ch.get("hops") or [{}])[0]
                if h0.get("lock") or not chains_model.hop_auto(h0):
                    continue
            actual_healthy = bool(chain_e2e_ok and not st.get("error"))
            is_destructive = (not is_front) and actual_healthy
            cooldown_gate_s = (
                SHARED_VLESS_CONVERGE_POST_PICK_COOLDOWN_S
                if (actual_healthy and not managed_vless_rescue) else 0.0
            )
            t_since = sv.target_e2e_since(target_sid)
            reason = ("reserve_stable_signal" if target_sid in sig_sids
                      else "donor_ready" if target.get("from_donor")
                      else "managed_vless_rescue" if (managed_vless_rescue and target_sid not in armed_sids)
                      else "subchain_switch")
            ok_go, why_no = sv.try_begin_switch(
                cid, target_sid, now, chain_e2e_ok=True, target_e2e_since=t_since, reason=reason, states=states,
                is_main=is_ch_main, destructive=is_destructive,
                post_pick_cooldown_s=cooldown_gate_s, nodes=nodes,
            )
            if not ok_go:
                if why_no == "skip_destructive_on_main":
                    skip_box = self.__dict__.setdefault("_skip_destr_logged", {})
                    if skip_box.get(cid) != target_sid:
                        skip_box[cid] = target_sid
                        self.log(f"{cid}: shared VLESS converge -> {target_sid} blocked on healthy non-units"
                                 " main chain; reason=skip_destructive_on_main")
                continue
            self._sv_publish(cid)

            if is_front:
                ok_sw, how = self.units.converge_unit(cid, target_sid, target_port, nodes, apps, data, reason=reason)
                if not ok_sw:
                    sv.cancel_switch(cid)
                    self._sv_publish(cid)
                    continue
                if how in ("switched_existing", "converged_standby"):
                    sv.confirm_switch(cid, True, now=now)
                    self._sv_publish(cid)
                self.log(f"{cid}: shared VLESS converge -> {target_sid} ({how}, from {target.get('from_cid')});"
                         " reason=shared_vless_converge")
                return {"cid": cid, "target_sid": target_sid, "how": how, "reason": reason}

            # Plain chain: verify target answers locally, update hop 0 ref with shared claim, force clean restart
            ok_p, _ms_p = self._probe(target_port, VIA_PROBE_S)
            if not ok_p:
                sv.cancel_switch(cid)
                self._sv_publish(cid)
                continue
            if not self._set_hop_ref(cid, 0, target_sid, data):
                sv.cancel_switch(cid)
                self._sv_publish(cid)
                continue
            with self._lock:
                if cid in self._bad_bridges:
                    self._bad_bridges[cid].pop(target_sid, None)
            self._restart_why[cid] = f"reason=shared_vless_converge: hop 1 {cur_ref} -> {target_sid} ({reason})"
            self.sigs.pop(cid, None)
            with self._lock:
                self._force.add(cid)
            self._retry_at.pop(cid, None)
            self._fails.pop(cid, None)
            self.log(f"{cid}: shared VLESS converge hop 1 {cur_ref} -> {target_sid} (from {target.get('from_cid')});"
                     " reason=shared_vless_converge")
            try:
                self.wake()
            except Exception:                              # noqa: BLE001
                pass
            return {"cid": cid, "target_sid": target_sid, "how": "plain_restart", "reason": reason}
        return None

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
        priv_primary = [x for x in (extra.get("private") or ()) if ":p:" not in str(x)]
        out.update({"via": via, "port": chain.get("port") or 0, "hop URLs": h(urls), "exit node port": exit_p or 0,
                    "bridge": bridge or 0, "node hop": ni or 0, "candidates": h(cand_urls),
                    "socket hops": str(sorted((extra.get("socket_ports") or {}).items())),
                    "node server": str(extra.get("bridge_dests") or ""), "private": h(extra.get("private")),
                    "private primary": h(priv_primary),
                    "parallel": h(extra.get("parallel_urls"))})
        return out

    @staticmethod
    def _is_reserve_only_sig_diff(old_parts: dict, new_parts: dict) -> bool:
        """True when old_parts and new_parts differ ONLY in non-primary reserve/parallel/candidate fields
        (so a healthy running Main TUN chain does not need a destructive stop/start)."""
        if not old_parts or not new_parts:
            return False
        primary_scalar_keys = (
            "via", "port", "hop URLs", "exit node port", "bridge", "node hop",
            "socket hops", "node server", "private primary",
        )
        for k in primary_scalar_keys:
            if old_parts.get(k) != new_parts.get(k):
                return False
        old_hops = {k for k in old_parts if k.startswith("hop ")}
        new_hops = {k for k in new_parts if k.startswith("hop ")}
        if old_hops != new_hops:
            return False
        reserve_hop_keys = {"parallel", "parallel_sets"}
        for hk in old_hops:
            oh = old_parts.get(hk)
            nh = new_parts.get(hk)
            if not isinstance(oh, dict) or not isinstance(nh, dict):
                if oh != nh:
                    return False
                continue
            for subk in set(oh) | set(nh):
                if subk in reserve_hop_keys:
                    continue
                if oh.get(subk) != nh.get(subk):
                    return False
        return True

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
            par_sids = (set(chains_model.hop_parallel(h))
                        if reserve and not chains_model.parallel_problem(chain, i) else set())
            for c in chains_model.pool_candidates(chain, i, nodes=nodes, apps_data=apps, data=data):
                if c["why"] or c["sid"] == h.get("ref"):
                    continue
                if reserve and self._reserved.get(c["sid"]) != cid:
                    continue
                if reserve and c["sid"] in par_sids and _proto(nodes, c["sid"]) in chains_model.RESERVE_PROTOS:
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

    @staticmethod
    def _hop1_hold(chain: dict) -> str:
        """The Watcher holds the bridge of the auto hop 1 (chains_model.picked_hold, 19.11.2026): out of the pool."""
        fn = getattr(chains_model, "picked_hold", None)
        try:
            return fn((chain.get("hops") or [{}])[0]) if fn is not None else ""
        except Exception:                              # noqa: BLE001 - never costs the chain
            return ""

    def _held_by_others(self, chain: dict, nodes: Optional[list] = None) -> set:
        """The bridges other units / chains of the mod hold (never picked for hop 1 of this plain chain)."""
        if not self._hop1_claims(chain):
            return set()
        shared_sids = chains_units._shared_vless_sids(chain, self.nodes or [] if nodes is None else nodes)
        return self.bridges.busy_set(str(chain.get("id") or ""), "", shared_sids=shared_sids, rank=self._rank(chain))

    def _claim_hop1(self, chain: dict) -> str:
        """Hop 1 of the plain chain claims its stored bridge: "" - it holds it (free / its own / it outranks the
        holder: a conflict that was there); else "мост занят: <holder>" - an auto hop re-picks a free one. A manual
        hop (chains_units.manual_hop) rides it anyway - "" (logged once)."""
        if not self._hop1_claims(chain) or chains_model.is_carrier_hop((chain.get("hops") or [{}])[0]):
            return ""
        cid, first = str(chain["id"]), chain["hops"][0]
        sid = str(first.get("ref") or "")
        if self._fb_sid.get(cid) and self.bridges.owned(cid, "") == self._fb_sid[cid]:
            return ""                                  # on the fallback direct set (memory only): it holds that one
        shared = chains_units._shared_vless_ok(chain, sid, self.nodes or [])
        got, other = self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain), shared=shared)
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
            busy = self._held_by_others(chain, nodes)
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
            # never a bridge another unit / chain of the mod holds (BridgeClaims, 17.11.2026);
            # Main/Reserve may co-hold VLESS bridges when enabled
            shared = chains_units._shared_vless_ok(chain, sid, self.nodes or [])
            got, other = self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain),
                                            steal=False, shared=shared)
            if not got:
                self.log(f"{cid}: auto-pick hop 1: {sid} is held by {other.who if other else '?'} - not taken;"
                         " reason=bridge_taken")
                return False
        chain["hops"][index]["ref"] = sid
        self._save_data(data)
        self._notify()
        self._note_chain_pick(cid)
        self._restart_why[cid] = f"reason=autopick: hop {index + 1} {old} -> {sid}"
        self.log(f"{cid}: auto-pick hop {index + 1}: {old} -> {sid} - the chain restarts with it"
                 + (" (and its exit node)" if chains_model.node_index(chain) else "") + "; reason=autopick")
        return True

    def _repick_hop1(self, data: dict, chain: dict, nodes: list, apps) -> Optional[int]:
        """Hop 1 (auto) does not answer: the running pool proxies are probed through their local ports, the lowest
        ping wins (with preferred working VLESS proxies ranked ahead for Main/Reserve) and becomes the hop (saved).
        Returns its port, None when none answers."""
        cid = chain["id"]
        current = chain["hops"][0].get("ref")
        bad = self._bad(cid) | self._held_by_others(chain, nodes)       # + the bridges other units / chains hold
        cooled = self._cooled_down_hop1_sids()
        # probed outside the pick lock, IN PARALLEL (fix 17.11.2026): one by one a dead candidate costs up to
        # PROBE_BUDGET_S (3 tries), and a big pool of running dead proxies (the main node on "Главный узел -
        # прямые", 76 proxies, most cut by the provider) kept hop 1 down for minutes before the live one was reached
        all_pool_cands = list(chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data))
        want = [(c["sid"], int(c["port"]))
                for c in all_pool_cands
                if not c["why"] and c["running"] and c["port"]
                and c["sid"] != current and c["sid"] not in bad and c["sid"] not in cooled]
        res = self._probe_many([p for _s, p in want], VIA_PROBE_S)
        live = [(ms or 0, sid, port) for sid, port in want     # (ms, sid, port)
                for ok, ms in [res.get(port, (False, None))] if ok]
        if not live and cooled:
            # Deprioritized fallback: try cooled-down hop-1 sids (excluding current & chain-local bad) only if
            # no healthy un-cooled alternative exists in the pool.
            want_cooled = [(c["sid"], int(c["port"]))
                           for c in all_pool_cands
                           if not c["why"] and c["running"] and c["port"]
                           and c["sid"] != current and c["sid"] not in bad and c["sid"] in cooled]
            if want_cooled:
                res_c = self._probe_many([p for _s, p in want_cooled], VIA_PROBE_S)
                live = [(ms or 0, sid, port) for sid, port in want_cooled
                        for ok, ms in [res_c.get(port, (False, None))] if ok]
        managed_fn = getattr(chains_model, "chain_managed_mode", None)
        is_managed = callable(managed_fn) and managed_fn(chain) != getattr(chains_model, "MAIN_MODE_MANUAL", "manual")
        pref = self._preferred_vless_sids(cid, data=data, nodes=nodes)
        if not live and is_managed and pref:
            # Last-resort rescue: if every non-bad candidate failed, retry proven-working preferred VLESS
            # even if previously marked bad on this chain (still respecting BridgeClaims & pool constraints).
            held_others = self._held_by_others(chain, nodes)
            pref_set = {s for s in pref if s != current}
            want_rescue = [
                (c["sid"], int(c["port"]))
                for c in chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data)
                if not c["why"] and c["running"] and c["port"]
                and c["sid"] in pref_set and c["sid"] not in held_others
            ]
            if want_rescue:
                res_r = self._probe_many([p for _s, p in want_rescue], VIA_PROBE_S)
                live = [(ms or 0, sid, port) for sid, port in want_rescue
                        for ok, ms in [res_r.get(port, (False, None))] if ok]
        if not live:
            return None
        pref_rank = {s: idx for idx, s in enumerate(pref)}
        peer_used: set[str] = set()
        if is_managed:
            for och in (data or {}).get("chains") or []:
                if not isinstance(och, dict) or str(och.get("id") or "") == cid:
                    continue
                if not self._is_main_or_reserve(och):
                    continue
                oh0 = ((och.get("hops") or [{}])[0]) if och.get("hops") else {}
                oref = str(oh0.get("ref") or "")
                if oref:
                    peer_used.add(oref)
                for ps in chains_model.hop_parallel(oh0):
                    peer_used.add(str(ps))
        with self._pick_lock:                          # the pick: on the data as stored NOW (another chain may
            self._fresh(data)                          # have taken a favorites bridge while we probed)
            chain = chains_model.find(data, cid) or chain
            busy = self._held_by_others(chain, nodes)
            free = {c["sid"] for c in chains_model.pool_candidates(chain, 0, nodes=nodes, apps_data=apps, data=data)
                    if not c["why"] and c["sid"] not in busy}
            live = [x for x in live if x[1] in free]
            if not live:
                return None
            if is_managed:
                # Preserve diversity first (distinct healthy candidates not held by Main/Reserve peers),
                # then fall back to proven working peer VLESS (`pref_rank`) rather than starving a dead chain.
                best = min(live, key=lambda x: (x[1] in peer_used, x[1] not in pref_rank, pref_rank.get(x[1], 10 ** 9), x[0]))
            else:
                best = min(live, key=lambda x: (x[1] not in pref_rank, pref_rank.get(x[1], 10 ** 9), x[0]))
            if best[1] in (self._bad_bridges.get(cid) or {}):
                self._bad_bridges[cid].pop(best[1], None)
            self._set_hop_ref(cid, 0, best[1], data)
        return int(best[2])

    def _fallback_via(self, data: dict, chain: dict, nodes: list, apps) -> Optional[int]:
        """The main node on the user's own sets and every proxy of them is dead (decision of the user 17.11.2026):
        hop 1 rides a proxy of the service direct set meanwhile - the current fallback first, then the running
        members probed in parallel (preferred working VLESS first, then lowest ping wins), the stopped ones are
        started on demand for the next step. The fallback lives in memory only: the ref in settings.json stays the
        user's (no _set_hop_ref). Members of the hop's own pool are skipped (already tried by the re-pick). Returns
        its port, None - none answers."""
        cid = chain["id"]
        try:
            own = set(chains_model.effective_pool(chain["hops"][0], nodes)) | {str(chain["hops"][0].get("ref") or "")}
            sids = [s for s in chains_model.direct_set_sids(data, nodes) if s not in own]
            cands = [c for c in chains_model.pool_candidates(chain, 0, sids=sids, nodes=nodes, apps_data=apps,
                                                             data=data) if not c["why"] and c["port"]]
        except Exception as e:
            self.log(f"{cid}: fallback direct set: {type(e).__name__}: {e}")
            cands = []
        bad = self._bad(cid) | self._held_by_others(chain, nodes)       # never a bridge another unit / chain holds
        cooled = self._cooled_down_hop1_sids()
        cur = self._fb_sid.get(cid)
        run = {c["sid"]: int(c["port"]) for c in cands if c["running"] and c["sid"] not in bad}
        if cur in run and cur not in cooled:
            ok, _ms = self._probe(run[cur], VIA_PROBE_S)
            if ok:
                return run[cur]
        want = [(s, p) for s, p in run.items() if s != cur and s not in cooled]
        if not want and cooled:
            want = [(s, p) for s, p in run.items() if s != cur]
        res = self._probe_many([p for _s, p in want], VIA_PROBE_S)
        live = [(ms or 0, sid, port) for sid, port in want for ok, ms in [res.get(port, (False, None))] if ok]
        if live:
            pref = self._preferred_vless_sids(cid, data=data, nodes=nodes)
            pref_rank = {s: idx for idx, s in enumerate(pref)}
            _ms, sid, port = min(live, key=lambda x: (x[1] in cooled, x[1] not in pref_rank, pref_rank.get(x[1], 10 ** 9), x[0]))
            shared = chains_units._shared_vless_ok(chain, sid, nodes)
            if self._hop1_claims(chain) and not self.bridges.claim(sid, cid, "", self._who(chain), self._rank(chain),
                                                                   steal=False, shared=shared)[0]:
                return None                            # taken by another chain meanwhile: the next step
            self._fb_sid[cid] = sid
            self._note_chain_pick(cid)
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
        _net_gen_start = int(self.__dict__.get("_net_gen", 0))
        _cg_dec = None
        _prev_ok = (self.chain_state.get(cid) or {}).get("ok") is True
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
                donor_via = (self._donor_of(cid, "0") or {}).get("mode") == "via"
                ni_cur = chains_model.node_index(chain)
                _hop1_sid = self._active_hop1_sid(cid, chain, via)
                _corr_hop1 = False
                _corr_peers: list[str] = []
                if _hop1_sid and not (bad == 0 and donor_via):
                    _nh_skip_corr = False
                    if bad >= 1 and bad == ni_cur:
                        _, _, _nh_issue_pre, _ = self._node_hop_issue(self._step_data or {}, chain, self.nodes or [])
                        _nh_skip_corr = bool(_nh_issue_pre)
                    if not _nh_skip_corr:
                        _corr_hop1, _corr_peers = self._record_hop1_e2e_failure(cid, _hop1_sid)
                        if _corr_peers:
                            self._recover_peers_on_correlated_hop1(_hop1_sid, _corr_peers)
                _h0_obj = (chain.get("hops") or [{}])[0]
                if bad == 0 and donor_via:
                    # the donor of hop 1 ("via", §2.3 rule 2) does not carry the chain for DONOR_HOLD_S: marked bad,
                    # the next one at once
                    dsid = self._donor_of(cid, "0").get("sid")
                    with self._dlock():
                        since = self._dd("_dead_since").setdefault((cid, "0"), self.clock())
                    if self.clock() - since >= self._dconst("DONOR_HOLD_S", 6.0):
                        error += f" - донор {dsid} не отвечает, следующий"
                        self._donor_rotate(cid, "0")
                    else:
                        error += f" - донор {dsid} не отвечает"
                elif (_corr_hop1 and _h0_obj.get("kind") == "proxy"
                      and chains_model.hop_auto(_h0_obj) and not _h0_obj.get("lock")):
                    new = self._rotate_bridge(cid, chain)
                    if new:
                        self._restart_why[cid] = (
                            f"reason=autopick: correlated hop-1 failure on {_hop1_sid} -> {new}"
                        )
                        error += f" - сбой hop 1 ({_hop1_sid}) на нескольких цепочках, автоподбор: {new}, перезапуск"
                    else:
                        error += f" - сбой hop 1 ({_hop1_sid}), ни один другой живой мост пула не найден"
                elif bad >= 1 and bad == ni_cur:
                    # Node hop (e.g. AmneziaWG exit): if occupied by another chain or held by Watcher, switch the
                    # node hop immediately; otherwise try rotating bridge1 first, and if no other bridge exists (or
                    # hop 1 isn't auto), repick the next free proxy from the node hop's own auto pool.
                    _ni_d = self._step_data or {}
                    _ni_nodes = self.nodes or []
                    _, _nh_sid, _nh_issue, _nh_can = self._node_hop_issue(_ni_d, chain, _ni_nodes)
                    if _nh_issue and _nh_can:
                        new_nh = self._repick_node_hop(cid, bad, why=_nh_issue)
                        if new_nh:
                            error += f" - автоподбор выхода: {new_nh}, перезапуск"
                        else:
                            error += f" - {_nh_issue}, нет другого свободного узла в пуле"
                    elif bad == 1 and hops[0] and chains_model.hop_auto(chain["hops"][0]):
                        new = self._rotate_bridge(cid, chain)        # the bridge is alive but does not carry the node
                        if new:
                            error += f" - мост не довозит узел, другой мост: {new}, перезапуск"
                        elif _nh_can:
                            new_nh = self._repick_node_hop(cid, bad, why="выход не отвечает", mark_bad=True)
                            if new_nh:
                                error += f" - автоподбор выхода: {new_nh}, перезапуск"
                            else:
                                error += " - ни один другой живой мост или свободный узел выхода не найден"
                        else:
                            error += " - ни один другой живой мост пула (довозящий узел) не найден"
                    elif _nh_can:
                        new_nh = self._repick_node_hop(cid, bad, why="выход не отвечает", mark_bad=True)
                        if new_nh:
                            error += f" - автоподбор выхода: {new_nh}, перезапуск"
                        else:
                            error += " - автоподбор выхода: нет другого свободного узла в пуле"
                    with self._lock:
                        _already_forced = cid in self._force
                    _cg_dec = self._wg_clock_check_for_chain(chain, _ni_nodes)
                    _cg_blocks_restart = bool(_cg_dec and _cg_dec.reason in ("clock_ahead", "clock_unverified", "tai64n_rollback"))
                    if _cg_blocks_restart and _cg_dec is not None and _cg_dec.message:
                        error = f"{chains_model.role(bad, n)} не отвечает - {_cg_dec.message}"
                    _net_changed_mid = int(self.__dict__.get("_net_gen", 0)) != _net_gen_start
                    if (not _already_forced and not _nh_issue and not _cg_blocks_restart
                            and not _net_changed_mid and all(hops[:ni_cur])
                            and (_proto(_ni_nodes, _nh_sid) in ("wireguard", "amneziawg")
                                 or chains_model.is_bridgeless_onbridge(chain))):
                        _nobj = next((x for x in _ni_nodes if str(x.get("sid") or "") == _nh_sid), None)
                        _nport = _port(_nobj) if _nobj else 0
                        _fn = self.__dict__.setdefault("_node_fast_n", {})
                        _fat = self.__dict__.setdefault("_node_fast_at", {})
                        _now_f = self.clock()
                        if (_nport and _nobj and _nobj.get("running")
                                and not self._in_dead_exit_backoff(cid)
                                and _fn.get(cid, 0) < NODE_FAST_RESTART_MAX
                                and _now_f - _fat.get(cid, -1e18) >= NODE_FAST_RESTART_COOLDOWN_S):
                            _fn[cid] = _fn.get(cid, 0) + 1
                            _fat[cid] = _now_f
                            if self._restart_exit_node(
                                _nh_sid, int(_nport),
                                why=f"выход не отвечает при живом bridge1 (быстрый перезапуск #{_fn[cid]})",
                                cid=cid,
                            ):
                                _ok2, _ms2 = self._probe(port, hosts=hosts)
                                if _ok2:
                                    ok, ms = True, _ms2
                                    hops, error = [True] * n, ""
                                    _fn.pop(cid, None)
                                else:
                                    error += " - быстрый перезапуск узла не помог"
                        if (not ok and chains_model.is_bridgeless_onbridge(chain)
                                and int(self.__dict__.get("_net_gen", 0)) == _net_gen_start
                                and (_fn.get(cid, 0) >= NODE_FAST_RESTART_MAX or self._in_dead_exit_backoff(cid))):
                            new_carrier = self._failover_carrier(cid, chain, via, bad_for_exit=True)
                            if new_carrier:
                                _fn.pop(cid, None)
                                _fat.pop(cid, None)
                                error += f" - переключение на {new_carrier}, перезапуск"
                elif bad >= 1 and chains_model.hop_auto(chain["hops"][bad]):
                    new = self._repick_hop(cid, bad)
                    if new:
                        error += f" - автоподбор: {new}, перезапуск"
                    elif (self.cand_ports.get(cid) or {}).get(bad):
                        error += " - автоподбор: ни один прокси пула не отвечает"
                elif bad == 0 and self._has_carrier_hop0(chain):
                    new_carrier = self._failover_carrier(cid, chain, via)
                    if new_carrier:
                        error += f" - переключение на {new_carrier}, перезапуск"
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
                with self._lock:
                    repicked = cid in self._force
                if not ok and not repicked and not (bad == 0 and donor_via):
                    # (б) the donor (§2.3): the level is dead and the auto-pick / bridge rotation found nobody; a
                    # level with members is decided by its rows (_probe_parallel, (а)) - here only its timer starts
                    try:
                        members = bad in (self.par_ports.get(cid) or {})
                        if self._donor_dead(cid, str(bad), bad, assign=not members) and not members:
                            error += " - донор вне очереди, перезапуск"
                    except Exception as e:             # noqa: BLE001 - never costs the chain
                        self.log(f"{cid}: donor: {type(e).__name__}: {e}")
        if ok:
            self._donor_ok(cid)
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
            self._reset_dead_exit_streak(cid)
            self._clear_hop1_e2e_failure(cid)
            self.__dict__.get("_net_changed_pending", set()).discard(cid)
            self._note_wg_chain_ok(chain, self.nodes or [])
            if (self._is_main_tun_chain(chain) or self._is_main_or_reserve(chain)) and (restarted or not _prev_ok):
                try:
                    self._notify_dependents_on_carrier_up(cid, chain, restarted=restarted)
                except Exception as e:
                    self.log(f"{cid}: carrier wake dependents: {type(e).__name__}: {e}")
            try:
                self._fast_hops(cid, chain)
            except Exception as e:
                self.log(f"{cid}: fast: {type(e).__name__}: {e}")
        else:
            if int(self.__dict__.get("_net_gen", 0)) != _net_gen_start:
                # Network switched while this step was running: do not enter backoff on stale pre-switch probes
                self._retry_at.pop(cid, None)
                self._fails.pop(cid, None)
                self.__dict__.get("_node_fast_n", {}).pop(cid, None)
                self.__dict__.get("_node_fast_at", {}).pop(cid, None)
                with self._lock:
                    self._force.add(cid)
                try:
                    self.wake()
                except Exception:
                    pass
                return
            self._check_user_edit_streak_reset(cid, chain)
            with self._lock:
                repicked = cid in self._force
            if repicked:                          # auto-pick chose another proxy: no back-off, restart now
                self.sigs.pop(cid, None)
                self._restart_why.setdefault(cid, f"reason=check_failed: the chain did not answer ({error})")
                self._put(cid, error=error)
            elif _cg_dec is not None and _cg_dec.reason in ("clock_ahead", "clock_unverified", "tai64n_rollback"):
                # Clock Guard active: keep chain process alive, do not thrash restarts, re-check gently
                cg_delay = 120.0 if _cg_dec.reason == "tai64n_rollback" else 30.0
                self._failed(cid, error, delay_override=cg_delay)
            else:
                streaks = self.__dict__.setdefault("_dead_exit_streak", {})
                streak = int(streaks.get(cid, 0)) + 1
                streaks[cid] = streak
                self.__dict__.setdefault("_dead_exit_hk", {})[cid] = self._hops_key(chain)
                ni_exit = chains_model.node_index(chain)
                keep_running_xray = (
                    self.is_running(cid)
                    and (
                        streak >= DEAD_CHAIN_FAST_CYCLES
                        or (bool(ni_exit) and len(hops) > ni_exit and hops[ni_exit] is False and all(hops[:ni_exit]))
                    )
                )
                if not keep_running_xray:
                    self.sigs.pop(cid, None)      # after the back-off: started again (skipped when xray/bridge1 is healthy or in deep backoff)
                self._restart_why.setdefault(cid, f"reason=check_failed: the chain did not answer ({error})")
                cap = self._donor_cap(cid)
                if streak <= DEAD_CHAIN_FAST_CYCLES:
                    if self._has_carrier_hop0(chain):
                        cap = CARRIER_RETRY_CAP_S if cap is None else min(cap, CARRIER_RETRY_CAP_S)
                    self._failed(cid, error, cap)
                else:
                    idx = min(streak - DEAD_CHAIN_FAST_CYCLES - 1, len(DEAD_CHAIN_BACKOFF) - 1)
                    exp_delay = min(DEAD_CHAIN_RETRY_CAP_S, float(DEAD_CHAIN_BACKOFF[idx]))
                    if self._has_carrier_hop0(chain):
                        delay = exp_delay
                    else:
                        n_fails = self._fails.get(cid, 0)
                        base_delay = BACKOFF[min(n_fails, len(BACKOFF) - 1)]
                        if streak >= DEAD_CHAIN_FAST_CYCLES + 2 and base_delay >= BACKOFF[-1]:
                            base_delay = min(DEAD_CHAIN_RETRY_CAP_S, base_delay * 2.0)
                        delay = min(DEAD_CHAIN_RETRY_CAP_S, max(base_delay, exp_delay))
                    if cap is not None:
                        delay = min(delay, float(cap))
                    self._failed(cid, error, delay_override=delay)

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
        bad = self._bad(cid) | self._held_by_others(chain, nodes) | self._cooled_down_hop1_sids()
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
        """NODE_RESERVE for every proxy the kept chains hold in reserve (chains_model.reserved_sids plus parallel
        AmneziaWG members on reserved hops 2..N), release of the nodes reserved by a chain that no longer holds them.
        Confirmed reserves -> self._reserved."""
        want = dict(chains_model.reserved_sids(data, nodes, apps, ids=keep))
        keep_set = set(keep or ())
        for c in (data or {}).get("chains", []):
            cid = str(c.get("id") or "")
            if cid not in keep_set:
                continue
            for i, h in enumerate(c.get("hops") or []):
                if i < 1 or not chains_model.hop_reserve(h):
                    continue
                for sid in chains_model.hop_parallel(h):
                    if sid in want or _proto(nodes, sid) != "amneziawg":
                        continue
                    if not chains_model.reserve_problem(sid, nodes, apps, data, cid):
                        want[sid] = cid
        by_sid = {str(n.get("sid") or ""): n for n in nodes}
        reserved: dict[str, str] = {}
        errs: dict[str, str] = {}
        for sid, node in by_sid.items():
            r = chains_model.reserved_of(node)
            if r and want.get(sid) != r.get("chain"):
                self._release(sid, force=bool(want.get(sid)))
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

    def _start_privates(self, cid: str, launch: list, rbridges: dict, n: int,
                        hop0_via_ports: Optional[list[int]] = None) -> str:
        """Start the private AmneziaWG copies of the reserved hops (after the chain xray: their bridge-in is up);
        "" - fine, else the error (the hop itself did not start). A candidate that did not start only drops out."""
        chain_dir = Path(self.runtime_dir()) / cid
        procs = []
        for i, name, url, port, own in launch:
            p = self.awg_factory(chain_dir, name)
            try:
                if i == 1 and hop0_via_ports and len(hop0_via_ports) >= 2:
                    def _log_sw(old_p: int, new_p: int, why_sw: str, _name: str = name) -> None:
                        self.log(f"{cid}: seamless UDP switch awg-{_name}: :{old_p} -> :{new_p} ({why_sw})")
                    try:
                        p.launch(url, rbridges[i], port, via_ports=list(hop0_via_ports), on_switch=_log_sw)
                    except TypeError:
                        p.launch(url, rbridges[i], port)
                else:
                    p.launch(url, rbridges[i], port)
            except Exception as e:
                if own:
                    self.privates[cid] = [proc for proc, _i, _o in procs]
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
                try:
                    p.stop()
                except Exception:
                    pass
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
        if chain.get("hops") and chains_model.is_carrier_hop(chain["hops"][0]):
            via, _err = self._resolve_carrier_via(self.__dict__.get("_step_data") or self.load(), chain)
            if via and int(via) not in ports:
                ports.append(int(via))
            return ports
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
                    self._reset_dead_exit_streak(cid, clear_retry=True)
                else:
                    st.update(ok=False, ping_ms=None, error=st.get("error") or "цепочка не отвечает")
            elif ok:
                for k in range(index + 1):           # hop k answers: every hop before it does too
                    hops[k] = True
                if index == n - 1:                   # probe-N leaves the same way as the chain port
                    hops = [True] * n
                    st.update(ok=True, ping_ms=ms, error="")
                    self._reset_dead_exit_streak(cid, clear_retry=True)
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
        if _proto(self.nodes or [], sid) in ("wireguard", "amneziawg"):
            url = self._exit_node_url(sid)
            if url:
                dec = self._wg_clock_guard().check_peer_status(url)
                if not dec.allowed:
                    self.log((f"{cid}: " if cid else "")
                             + f"NODE_RESTART {sid} :{port} blocked by Clock Guard ({dec.reason}): {dec.message}")
                    return False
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

    def _node_hop_issue(self, data: dict, chain: dict, nodes: list) -> tuple[int, str, str, bool]:
        """Check whether the chain's node hop (`node_index`) is currently unusable (missing, no port, riding another
        active chain, held as another outranking chain's node hop, or paused/stoplisted by Watcher on an auto hop).
        Returns (ni, sid, issue_text, can_repick)."""
        ni = chains_model.node_index(chain or {})
        if not ni:
            return 0, "", "", False
        hops = (chain or {}).get("hops") or []
        if ni >= len(hops):
            return 0, "", "", False
        cid = str(chain.get("id") or "")
        hop = hops[ni]
        sid = str(hop.get("ref") or "")
        role = chains_model.role(ni, len(hops))
        can_repick = chains_model._picks_itself(hop) and not chains_model._is_service_exit(chain, ni)
        held = self.__dict__.get("held") or ()
        node = next((x for x in (nodes or []) if str(x.get("sid") or "") == sid), None)
        if node is None:
            return ni, sid, f"{role}: нет в vless2socks", can_repick
        if not _port(node):
            return ni, sid, f"{role}: у узла нет порта", can_repick
        cb = chains_model.chain_bridge_of(node)
        if cb and cb.get("chain") != cid:
            other_cid = str(cb.get("chain") or "")
            other = chains_model.find(data, other_cid) if isinstance(data, dict) else None
            if other is not None and other_cid not in held:
                return ni, sid, f"{role}: узел уже едет по цепочке {other.get('name') or other_cid}", can_repick
        taken = chains_model.node_hop_taken(data, chain, sid, held=held) if isinstance(data, dict) else ""
        if taken:
            return ni, sid, f"{role}: {taken}", can_repick
        if can_repick:
            hold = chains_model.watcher_hold(sid)
            if hold:
                return ni, sid, f"{role}: {hold}", can_repick
        return ni, sid, "", can_repick

    def _repick_node_hop_locked(self, data: dict, chain: dict, ni: int, nodes: list, apps=None,
                                skip=(), why: str = "", mark_bad: bool = False) -> tuple[Optional[str], str]:
        """Auto-pick the next free usable node from `chain["hops"][ni]`'s pool (under `_pick_lock`).
        Skips nodes occupied by another active chain (`chain_bridge` / `node_hop_holders`), paused/stoplisted by
        Watcher (`watcher_hold`), missing/portless, or geo-blocked. Prefers already-running nodes for fastest
        recovery. Returns (new_sid | None, old_sid_to_clear_bridge)."""
        cid = str(chain.get("id") or "")
        hops = chain.get("hops") or []
        if not (1 <= ni < len(hops)):
            return None, ""
        hop = hops[ni]
        if not (chains_model._picks_itself(hop) and not chains_model._is_service_exit(chain, ni)):
            return None, ""
        old_sid = str(hop.get("ref") or "")
        held = self.__dict__.get("held") or ()
        now = self.clock()
        bad_all = self.__dict__.setdefault("_bad_node_hops", {})
        bad_map = bad_all.setdefault(cid, {})
        if mark_bad and old_sid:
            bad_map[old_sid] = now
        for k in [k for k, ts in list(bad_map.items()) if now - ts >= BAD_BRIDGE_S]:
            bad_map.pop(k, None)
        bad_s = set(bad_map)
        skip_s = {str(s) for s in (skip or ()) if s} | ({old_sid} if old_sid else set())
        by_sid = {str(n.get("sid") or ""): n for n in (nodes or []) if isinstance(n, dict) and n.get("sid")}
        cands = chains_model.pool_candidates(chain, ni, nodes=nodes, apps_data=apps, data=data)

        def _cb_other(csid: str, allow_reserve: bool = False) -> bool:
            nobj = by_sid.get(csid)
            cb = chains_model.chain_bridge_of(nobj) if nobj is not None else None
            if not cb or cb.get("chain") == cid:
                return False
            ocid = str(cb.get("chain") or "")
            other = chains_model.find(data, ocid)
            if other is None or ocid in held:
                return False
            if allow_reserve and chains_model.is_system_tun(chain) and chains_model.is_reserve_chain(other):
                return False
            return True

        def _eligible(ignore_bad: bool = False) -> list[dict]:
            out = []
            for c in cands:
                csid = str(c.get("sid") or "")
                if not csid or csid in skip_s or c.get("why"):
                    continue
                if not ignore_bad and csid in bad_s:
                    continue
                if _cb_other(csid, allow_reserve=False):
                    continue
                out.append(c)
            return out

        picked_list = _eligible(ignore_bad=False) or _eligible(ignore_bad=True)
        # Main fallback: if NO completely free node exists in the pool, Main may preempt a Reserve chain's node hop
        # (never another Main chain, never a Watcher-held node).
        if not picked_list and chains_model.is_system_tun(chain):
            nh_no_rsv = chains_model.node_hop_holders(data, chain, held=held, ignore_reserve=True)
            for c in cands:
                csid = str(c.get("sid") or "")
                if not csid or csid in skip_s or csid in bad_s:
                    continue
                nobj = by_sid.get(csid)
                if nobj is None or not _port(nobj):
                    continue
                if chains_model.watcher_hold(csid):
                    continue
                if _cb_other(csid, allow_reserve=True):
                    continue
                if chains_model.node_hop_taken(data, chain, csid, nh_no_rsv, held=held, ignore_reserve=True):
                    continue
                if chains_model.geo_problem(chain, csid, nodes, apps):
                    continue
                if any(j != ni and h.get("kind") == "proxy" and h.get("ref") == csid for j, h in enumerate(hops)):
                    continue
                picked_list.append(c)
        if not picked_list:
            return None, ""
        # Prefer already-running, non-transitioning nodes (fastest recovery), preserving pool order within each group.
        picked_list.sort(key=lambda c: (
            not bool(c.get("running")),
            bool((by_sid.get(str(c.get("sid") or "")) or {}).get("transitioning")),
        ))
        new_sid = str(picked_list[0]["sid"])
        old_node = by_sid.get(old_sid)
        old_cb = chains_model.chain_bridge_of(old_node) if old_node is not None else None
        clear_old = old_sid if (old_cb and old_cb.get("chain") == cid) else ""
        hop["ref"] = new_sid
        self._save_data(data)
        self._notify()
        self._note_chain_pick(cid)
        self._retry_at.pop(cid, None)
        self._fails.pop(cid, None)
        self._reset_dead_exit_streak(cid)
        self.__dict__.get("_nh_repick_seen", {}).pop(cid, None)
        role = chains_model.role(ni, len(hops))
        self.log(f"{cid}: auto-pick {role} (node hop): {old_sid} -> {new_sid}"
                 + (f" ({why})" if why else "") + "; reason=autopick")
        return new_sid, clear_old

    def _repick_node_hop(self, cid: str, index: int, why: str = "", mark_bad: bool = False) -> Optional[str]:
        """Thread-safe wrapper for `_repick_node_hop_locked` (called from `_check`): picks the next free node hop
        from the pool, clears our old bridge if we owned it, and schedules an immediate restart (no back-off)."""
        try:
            apps = self.load_apps()
        except Exception:
            apps = None
        clear_old = ""
        with self._pick_lock:
            data = self.load()
            self._remember(data)
            chain = chains_model.find(data, cid)
            if chain is None:
                return None
            new_sid, clear_old = self._repick_node_hop_locked(
                data, chain, index, self.nodes or [], apps, why=why, mark_bad=mark_bad)
        if clear_old:
            self._clear_bridge(clear_old, force=True)
        if not new_sid:
            return None
        self._restart_why[cid] = f"reason=autopick: node hop {index + 1} -> {new_sid}" + (f" ({why})" if why else "")
        with self._lock:
            self._force.add(cid)
        self.wake()
        return new_sid

    def _exit_node(self, data: dict, chain: dict, nodes: list, start: bool = True, apps=None):
        with self._pick_lock:                          # bridge port, NODE_CHAIN_BRIDGE, NODE_START: one chain at a time
            self._fresh(data)
            res, clear_old = self._exit_node_locked(
                data, chains_model.find(data, chain["id"]) or chain, nodes, start, apps=apps)
        if clear_old:
            self._clear_bridge(clear_old, force=True)
        return res

    def _exit_node_locked(self, data: dict, chain: dict, nodes: list, start: bool = True, apps=None):
        """The node of the node hop (node mode; the exit or a hop in the middle) is made to ride the chain: ((node
        port, bridge port) | error text, old_sid_to_clear_bridge). If the node hop is auto-pickable and its current
        proxy is occupied by another chain, paused/stoplisted by Watcher, or missing, immediately repicks the next
        free proxy from its pool instead of blocking the chain."""
        cid = chain["id"]
        n = len(chain["hops"])
        ni = chains_model.node_index(chain) or n - 1
        role = chains_model.role(ni, n)
        clear_old = ""
        _ni, sid, issue, can_repick = self._node_hop_issue(data, chain, nodes)
        if issue:
            if can_repick:
                new_sid, clear_old = self._repick_node_hop_locked(
                    data, chain, ni, nodes, apps=apps, skip=(sid,), why=issue)
                if new_sid:
                    chain = chains_model.find(data, cid) or chain
                    sid = new_sid
                else:
                    # Main preempting Reserve as last resort when no completely free node exists in the pool
                    node_cur = next((x for x in nodes if str(x.get("sid") or "") == sid), None)
                    cb_cur = chains_model.chain_bridge_of(node_cur) if node_cur is not None else None
                    other_cur = (chains_model.find(data, str(cb_cur.get("chain") or ""))
                                 if cb_cur and cb_cur.get("chain") != cid else None)
                    can_preempt = (chains_model.is_system_tun(chain) and other_cur is not None
                                   and chains_model.is_reserve_chain(other_cur)
                                   and node_cur is not None and _port(node_cur)
                                   and not chains_model.watcher_hold(sid))
                    if not can_preempt:
                        return f"{issue} - нет другого свободного узла в пуле", clear_old
            else:
                return issue, clear_old
        node = next((x for x in nodes if str(x.get("sid") or "") == sid), None)
        if node is None:
            return f"{role}: нет в vless2socks", clear_old
        port = _port(node)
        if not port:
            return f"{role}: у узла нет порта", clear_old
        cb = chains_model.chain_bridge_of(node)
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
                    return f"{role}: vless2socks не ответил на NODE_CHAIN_BRIDGE", clear_old
                if reply.get("old"):
                    return "vless2socks старый: нет NODE_CHAIN_BRIDGE", clear_old
                if not reply.get("ok"):
                    return f"{role}: {reply.get('error') or 'NODE_CHAIN_BRIDGE не прошёл'}", clear_old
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
        return (port, bridge), clear_old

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
        if last in ports and self._healthy_now.get(cid):
            return last                               # up and still running: no probe (trigger model, 19.11.2026)
        if last in ports:
            ports.remove(last)
            ports.insert(0, last)
        for port in ports:
            ok, _ = self._probe(port, VIA_PROBE_S)
            if ok:
                return port
        return None

    def _failed(self, cid: str, error: str, cap: Optional[float] = None,
                delay_override: Optional[float] = None) -> None:
        """The chain could not be kept up: retry after BACKOFF (`cap` - at most that long)."""
        n = self._fails.get(cid, 0)
        if delay_override is not None:
            delay = float(delay_override)
        else:
            delay = BACKOFF[min(n, len(BACKOFF) - 1)]
            if cap is not None:
                delay = min(delay, float(cap))
        self._fails[cid] = n + 1
        self._retry_at[cid] = self.clock() + delay
        self.log(f"{cid}: {error} - retry in {int(delay)} s")
        self._put(cid, error=error)

    def _start_hop0_parallel(self, chain: dict, nodes: list, apps) -> None:
        """Start stopped direct nodes in hop 1's parallel list so multi-entry modes (e.g. 3xVLESS -> AWG,
        3xAWG -> AWG, 2xAWG -> 2xAWG) bring up all entry slots in one step even when hop 1's ref is stopped too."""
        hops = (chain or {}).get("hops") or []
        if not hops or chains_model.parallel_problem(chain, 0):
            return
        sids = chains_model.hop_parallel_nodes(hops[0])
        if not sids:
            return
        cid = str(chain.get("id") or "")
        by_sid = {str(n.get("sid") or ""): n for n in nodes or [] if isinstance(n, dict)}
        reserved = self.__dict__.get("_reserved") or {}
        to_start = []
        for sid in sids:
            node = by_sid.get(sid)
            port = _port(node) if node else 0
            if not node or not port or node.get("running") or node.get("transitioning"):
                continue
            if chains_model.reserved_of(node) or sid in reserved:
                continue
            if self._hop1_claims(chain):
                shared_ok = chains_units._shared_vless_ok(chain, sid, nodes)
                caller_main = chains_model.is_system_tun(chain)
                if any(h.cid != cid and not (shared_ok and h.shared)
                       and not (caller_main and chains_units._rank_tier(h.rank) == 2)
                       for h in self.bridges.holders(sid)):
                    continue
            to_start.append((sid, int(port), False))
        if to_start:
            self._start_stopped(chain, to_start, nodes, apps)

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
        bad = self._bad(cid) | self._held_by_others(chain, nodes)       # never a bridge another unit / chain holds (17.11.2026)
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
        try:                                        # trigger model: a chain xray that exits wakes the step
            self.rt.on_exit(self._on_exit)
        except Exception:                           # noqa: BLE001 - an injected runtime without hooks
            pass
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
            try:
                pause = self._step_pause()
            except Exception:                       # noqa: BLE001
                pause = INTERVAL
            deadline = self.clock() + max(0.0, float(pause))
            while not self._stop.is_set():
                rem = deadline - self.clock()
                if rem <= 0:
                    break
                if self._wake.wait(min(NET_CHANGED_POLL_S, rem)):
                    break
                if self._has_new_net_changed():
                    break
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
        chains_units.shutdown_many_pool()          # 19.11.2026: the shared probe pool of Units._many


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
