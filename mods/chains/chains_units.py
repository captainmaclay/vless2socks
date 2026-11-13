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
  After a (re)start of the front in node mode (11.11.2026): a WireGuard / AmneziaWG node is restarted
  (NODE_RESTART: its UDP session died with the old front and does not come back by itself, live 08.11.2026) - but
  never while the front routes to block: then once, when the front leaves block. A TCP node (VLESS / SOCKS5 ...)
  is NOT restarted: the front comes back on the same public bridge port and the node's next connections dial it
  again; the node is only watched through its own socket (NODE_WATCH_S, outside block) and restarted when it does
  not come back. A unit restart, a switch or a unit added / removed never restarts the node.
  The front's routing target is tracked (`_Run.front_target`, None - block): every switch is decided against it,
  `api bo` is sent only when the target changes and is tried 1 + len(API_RETRY_S) times before the front restarts.
- chains.log names the cause of every outage / restart: `reason=<code>` (R_* below) and the data (the probe, the
  bridge hop-1 probe, fails N/3, last OK, the changed config fields, xray rc / stderr, the profiles a node cuts).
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
POOL_WORKERS = 40                                # re-pick: the whole pool at once (13.11.2026: 31 of 35 AmneziaWG
                                                 # servers of chain-20 dead - each one takes the full probe timeout,
                                                 # 8 at a time made one re-pick round ~30 s while the traffic waited)
SOCKET_SCHEME = "socket:"
API_RETRY_S = (0.5, 1.5)                         # pauses before the 2nd / 3rd try of a failed `api bo` (13:58
                                                 # 11.11.2026: one try under the load of 243 xray starts failed and
                                                 # restarted every front and every exit node)
UDP_NODES = ("wireguard", "amneziawg")           # node protocols whose session dies with the front (NODE_RESTART)
BLOCK_ERROR = "все единицы лежат - killswitch цепочки, узел ждёт"
NO_FRONT = "<no front>"                        # _Run.front_target before the first front start
# reason=<code> tokens of chains.log (grep): why a unit / chain / front / node went down or was restarted
R_E2E_TIMEOUT, R_E2E_FAIL, R_PORT_CLOSED = "e2e_timeout", "e2e_fail", "port_closed"
R_BRIDGE_DEAD, R_BRIDGE_GONE, R_PROC_EXIT = "bridge_dead", "bridge_gone", "proc_exit"
R_SIG, R_API, R_POOL_SILENT, R_POOL_EMPTY = "sig_changed", "api_failed", "pool_silent", "pool_empty"
R_WARMUP, R_REPICK, R_MANUAL, R_START, R_DRAIN = "warmup", "repick", "manual", "start", "drain"
R_KILL, R_LIFT, R_NODE_WATCH = "killswitch", "lift", "node_watch"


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
        self.parts: dict = {}                       # what its running config was built of (the restart reason)
        self.last_ok: Optional[float] = None        # wall clock of its last passed end-to-end probe
        self.exit_logged = False                    # its xray exited: logged once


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
        # clock of the first failed probe of the active unit (or of the switch to block): the traffic of the chain
        # does not work from then until the switch to a working unit - logged with the switch as the downtime
        self.down_since: Optional[float] = None
        self.down_wall: Optional[float] = None    # the same moment, wall clock (for the log)
        # what the RUNNING front routes to (None - block; NO_FRONT - never started): every switch is decided
        # against it, not against `active` (11.11.2026: keep() reset `active` while the front stayed in block)
        self.front_target: Any = NO_FRONT
        self.front_parts: dict = {}               # public port / bridge / node server of the running front
        self.front_why = ""                       # why the front is about to be restarted (api_failed ...)
        self.node_pending = ""                    # NODE_RESTART due once the front leaves block (its reason)
        self.node_watch_why = ""
        self.why: dict[str, tuple] = {}           # uid -> (reason code, text) of its last outage
        self.api_error = ""                       # why the last `api bo` failed (rc / stderr / timeout)
        self.repick_said: dict[str, str] = {}     # uid -> the last re-pick state logged (transitions only)


def _wall(t: Optional[float]) -> str:
    return time.strftime("%H:%M:%S", time.localtime(t)) if t else "never"


def _exit_code(proc) -> Any:
    """The exit code of a ChainProcess (its Popen) that exited, None when unknown."""
    p = getattr(proc, "_proc", None) or proc
    try:
        return p.poll() if hasattr(p, "poll") else getattr(p, "returncode", None)
    except Exception:
        return None


def _diff(old: dict, new: dict) -> str:
    """'via 1262 -> 1310; hop 2: ref, pool' - what changed between two part dicts (the restart reason)."""
    out = []
    for k in sorted(set(old) | set(new)):
        a, b = old.get(k), new.get(k)
        if a == b:
            continue
        if isinstance(a, dict) or isinstance(b, dict):
            keys = sorted(str(x) for x in set(a or {}) | set(b or {}) if (a or {}).get(x) != (b or {}).get(x))
            out.append(f"{k}: " + ", ".join(keys))
        else:
            out.append(f"{k} {a if a not in (None, '') else '-'} -> {b if b not in (None, '') else '-'}")
    return "; ".join(out) or "nothing (the same config)"


_PROFILES: dict = {"key": None, "map": {}}


def profiles_of_port(port: Any, path: Optional[Path] = None) -> list:
    """The SystemProfiles (numbers - "logical") pinned to node port `port` (system_profiles.json "pinned_port"):
    whom a NODE_RESTART of that node cuts. Cached by the file's mtime; never raises."""
    try:
        if path is None:
            from vless2socks.paths import APP_DIR
            path = Path(APP_DIR) / "system_profiles.json"
        st = Path(path).stat()
        key = (str(path), st.st_mtime_ns)
        if _PROFILES["key"] != key:
            import json
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            m: dict = {}
            for pr in (data or {}).get("profiles") or []:
                try:
                    m.setdefault(int(pr.get("pinned_port") or 0), []).append(int(pr.get("logical") or pr.get("id")))
                except (TypeError, ValueError):
                    continue
            _PROFILES.update(key=key, map={k: sorted(v) for k, v in m.items()})
        return list(_PROFILES["map"].get(int(port), []))
    except Exception:
        return []


def affects_text(port: Any, nums: list) -> str:
    """'affects profile 5 (:1313)' / 'affects profiles 5, 6 (:1313)' / 'affects no system profile (:1313)'."""
    if not nums:
        return f"affects no system profile (:{port})"
    return ("affects profile " if len(nums) == 1 else "affects profiles ") + ", ".join(map(str, nums)) + f" (:{port})"


def fmt_downtime(sec: float) -> str:
    """12.3 s / 2 min 08 s - the downtime in the log."""
    sec = max(0.0, float(sec))
    if sec < 60:
        return f"{sec:.1f} s"
    m, s = divmod(int(round(sec)), 60)
    return f"{m} min {s:02d} s"


class Units:
    def __init__(self, watcher, measure: Optional[Callable[..., Any]] = None,
                 server_of: Optional[Callable[[str], Any]] = None, switch: Optional[Callable[..., bool]] = None,
                 xray: Any = None, threads: bool = True, tick_s: float = TICK_S, handler: Any = None,
                 warmup_s: Optional[float] = None, profiles: Optional[Callable[[int], list]] = None,
                 port_open: Optional[Callable[[int], bool]] = None) -> None:
        self.w = watcher
        self._profiles = profiles or profiles_of_port     # node port -> SystemProfile numbers (the NODE_RESTART log)
        self._port_open = port_open or _port_open
        self._failed_in: dict[int, float] = {}            # port -> seconds its last failed probe took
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

    def affects(self, port: Any) -> str:
        """'affects profile 5 (:1313)' - the SystemProfiles a restart of the node on `port` cuts."""
        try:
            nums = list(self._profiles(int(port)) or [])
        except Exception:
            nums = []
        return affects_text(port, nums)

    def _sleep(self, sec: float) -> None:
        try:
            (getattr(self.w, "sleep", None) or time.sleep)(sec)
        except Exception:
            pass

    def measure(self, port: int, target: tuple, timeout: float = PROBE_S) -> tuple[bool, Optional[int]]:
        """One end-to-end probe through the socks on 127.0.0.1:port: (ok, ms). A failure remembers how long it
        took (timeout vs. a quick refusal - the reason in the log)."""
        t0 = time.monotonic()
        ok, ms = self._measure_once(port, target, timeout)
        if not ok:
            self._failed_in[int(port or 0)] = time.monotonic() - t0
        return ok, ms

    def _probe_fail(self, port: int, timeout: float = PROBE_S) -> tuple[str, str]:
        """(reason code, text) of the last failed probe through `port`: timeout / quick failure / port closed."""
        took = self._failed_in.get(int(port or 0))
        if took is not None and took >= timeout * 0.9:
            return R_E2E_TIMEOUT, f"end-to-end probe: no answer in {timeout:g} s (timeout)"
        try:
            closed = bool(port) and not self._port_open(int(port))
        except Exception:
            closed = False
        if closed:
            return R_PORT_CLOSED, f"end-to-end probe: its probe port :{port} is closed"
        ms = f" after {int(took * 1000)} ms" if took is not None else ""
        return R_E2E_FAIL, f"end-to-end probe failed{ms} (refused / reset / bad answer)"

    def _measure_once(self, port: int, target: tuple, timeout: float = PROBE_S) -> tuple[bool, Optional[int]]:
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
        """`api bo` of the running front to `active` (None - block), tried 1 + len(API_RETRY_S) times with short
        pauses (a busy machine answers late, 13:58 11.11.2026). False - run.api_error says why (rc / stderr)."""
        run.api_error = ""
        if not run.api_port or run.front is None:
            run.api_error = "the front is not running"
            return False
        if not _alive(run.front):
            run.api_error = f"the front xray exited (code {_exit_code(run.front)})"
            return False
        fn = self._switch or _front().switch
        errs: list = []
        for k in range(1 + len(API_RETRY_S)):
            try:
                res = fn(self.xray(), run.api_port, active, bool(run.bridge))
                ok, detail = (bool(res[0]), str(res[1] or "")) if isinstance(res, tuple) else (bool(res), "")
            except Exception as e:
                ok, detail = False, f"{type(e).__name__}: {e}"
            if ok:
                if errs:
                    self.log(f"{run.cid}: api bo -> {active or 'block'} answered on try {k + 1} (before: {errs[-1]})"
                             " - no front restart")
                return True
            if not detail and self._switch is None:
                detail = _front().last_error()
            errs.append(detail or "xray api answered non-zero")
            if k < len(API_RETRY_S):
                self._sleep(API_RETRY_S[k])
        run.api_error = f"api bo -> {active or 'block'} failed {len(errs)} tries, last: {errs[-1]}"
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
        # the front still routes to block: its error stays (11.11.2026: it was wiped here every keep)
        run.error = BLOCK_ERROR if run.front is not None and run.front_target is None else ""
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
        if run.active is not None and run.active not in run.order and not gone:
            run.active = None                    # removed while no front runs: _ensure_front picks the best one
        if run.active is None and run.front_target == NO_FRONT:
            # the very first start only (no front yet): the main unit. A front in block keeps active None -
            # resetting it here made _choose think the front already routed to the main unit (11.11.2026)
            run.active = run.order[0] if run.order else None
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
            self._switch_to(run, chains_failover.choose_active(None, run.health),
                            (R_MANUAL, f"the active unit {run.active} was removed (sub-chain deleted)"))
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

    def _unit_parts(self, run: _Run, ur: _Unit) -> dict:
        """What the unit's config is built of, readable: the restart reason names the changed ones."""
        import hashlib
        import json
        b = run.build
        out: dict = {}
        try:
            for i, hop in enumerate(self._unit_chain(run, ur).get("hops") or []):
                out[f"hop {i + 1}"] = {str(k): json.dumps(v, sort_keys=True, ensure_ascii=False)
                                       for k, v in (hop or {}).items()}
        except Exception:
            pass
        urls = "\n".join(map(str, b.get("urls") or []))
        out.update({"via": ur.via, "port": ur.port, "bridge_port": ur.bridge_port if b.get("exit_p") else 0,
                    "exit node port": b.get("exit_p") or 0, "node hop": b.get("ni") or 0,
                    "hop URLs": hashlib.sha256(urls.encode("utf-8")).hexdigest()[:8],
                    "socket hops": str(sorted((b.get("sockets") or {}).items())),
                    "node server": str(b.get("dests") or ""), "killswitch": "on" if ur.kill else "off"})
        return out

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
        parts = self._unit_parts(run, ur)
        if not ur.parts:
            why = (R_START, "first start")
        elif ur.proc is not None and not _alive(ur.proc):
            why = (R_PROC_EXIT, f"its xray exited (code {_exit_code(ur.proc)})")
        elif ur.proc is None:
            why = (R_START, "was not running (stopped / its start failed)")
        else:
            changed = [k for k in set(ur.parts) | set(parts) if ur.parts.get(k) != parts.get(k)]
            if changed == ["killswitch"]:
                why = (R_KILL, "closed (killswitch on)") if ur.kill else (R_LIFT, "opened (killswitch off)")
            else:
                why = (R_SIG, f"config changed: {_diff(ur.parts, parts)}")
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
        ur.proc, ur.sig, ur.probes, ur.config, ur.parts = proc, sig, probes, cfg, parts
        ur.exit_logged = False
        self.log(f"{run.cid}: {ur.uid} started via :{ur.via} on :{ur.port}"
                 + (f", bridge :{ur.bridge_port}" if b.get("exit_p") else "") + (" (killswitch)" if ur.kill else "")
                 + f"; reason={why[0]}: {why[1]}")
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
                det = self._api_detail(h)
                run.front_why = f"reason={R_API}: api ado {uid} failed" + (f": {det}" if det else "")
                self.log(f"{run.cid}: api ado {uid} failed - the front restarts" + (f": {det}" if det else ""))
                return False
            run.front_units[uid] = ports
            self.log(f"{run.cid}: {uid} added to the front (api ado, no restart)")
        for uid in [x for x in run.front_units if x not in cover and x != run.active]:
            try:
                ok = bool(h.remove_unit(self.xray(), run.api_port, uid, bridge=bridge))
            except Exception:
                ok = False
            if not ok:
                det = self._api_detail(h)
                run.front_why = f"reason={R_API}: api rmo {uid} failed" + (f": {det}" if det else "")
                self.log(f"{run.cid}: api rmo {uid} failed - the front restarts" + (f": {det}" if det else ""))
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
        parts = {"public port": run.port, "public bridge port": run.bridge or 0,
                 "node server": ",".join(sorted(f"{h}:{p}" for h, p in (b.get("dests") or [])))}
        if _alive(run.front) and run.front_sig == sig and run.api_port and self._sync_front(run, cover):
            return True
        if run.front_why:
            why = run.front_why
        elif run.front is None and run.front_target == NO_FRONT:
            why = f"reason={R_START}: first start"
        elif run.front is not None and not _alive(run.front):
            why = f"reason={R_PROC_EXIT}: the front xray exited (code {_exit_code(run.front)})"
        elif run.front is None:
            why = f"reason={R_START}: the front was not running (its last start failed)"
        elif run.front_sig and run.front_sig != sig:
            why = f"reason={R_SIG}: {_diff(run.front_parts, parts)}"
        else:
            why = f"reason={R_API}: the front API did not answer"
        run.front_why = ""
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
        run.front, run.front_sig, run.api_port, run.front_parts = proc, sig, api, parts
        run.front_units = cover
        run.active = active
        run.front_target = active
        if active is None:
            run.error = BLOCK_ERROR
        self.w._ip_at.pop(run.cid, None)
        started = getattr(self.w, "boot_started", None)
        if started is not None:
            started(run.cid)
        self.log(f"{run.cid}: front on :{run.port}" + (f", bridge :{run.bridge}" if run.bridge else "")
                 + f" -> {active or 'block'}; {why}")
        if run.node and run.bridge:
            self._node_after_front(run, why)
        return True

    @staticmethod
    def _api_detail(h) -> str:
        fn = getattr(h, "last_error", None)
        try:
            return str(fn() or "") if callable(fn) else ""
        except Exception:
            return ""

    def _node_after_front(self, run: _Run, why: str) -> None:
        """The front (re)started in node mode. A WireGuard / AmneziaWG node: its UDP session died with the old
        front - NODE_RESTART, deferred while the front routes to block (once it leaves block). A TCP node: its next
        connections dial the same public bridge port again - no restart, only watched (NODE_WATCH_S)."""
        sid, port, proto = run.node
        if proto in UDP_NODES:
            reason = f"the front restarted ({why}) - the {proto} node's UDP session died with the old front"
            if run.front_target is None:
                run.node_pending = reason
                self.log(f"{run.cid}: NODE_RESTART {sid} deferred: the front routes to block - once it leaves block;"
                         f" {self.affects(port)}")
                return
            run.node_pending = ""
            self._node_restart(run, reason)
            return
        run.node_pending = ""
        run.node_watch = self.w.clock() + NODE_WATCH_S
        run.node_watch_why = f"the front restart ({why})"
        self.log(f"{run.cid}: node {sid} :{port} ({proto or '?'}, TCP) not restarted after the front restart: its next"
                 f" connections dial the same bridge :{run.bridge}; watched {NODE_WATCH_S:g} s, NODE_RESTART only if"
                 " it does not answer")

    def _node_restart(self, run: _Run, why: str) -> None:
        sid, port = run.node[0], run.node[1]
        try:
            self.w._restart_exit_node(sid, port, why=why, cid=run.cid)
        except Exception as e:
            self.log(f"{run.cid}: NODE_RESTART: {e}")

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
            for ur in run.units.values():               # a unit xray that exited by itself: logged once
                if ur.proc is not None and not ur.exit_logged and not _alive(ur.proc):
                    ur.exit_logged = True
                    code = _exit_code(ur.proc)
                    run.why[ur.uid] = (R_PROC_EXIT, f"its xray exited (code {code})")
                    self.log(f"{cid}: {ur.uid} xray process exited (code {code})"
                             + (" - the ACTIVE unit" if ur.uid == run.active else "")
                             + f" - restarted by the next keep; reason={R_PROC_EXIT}")
            todo = [(ur.uid, self._probe_port(run, ur)) for ur in run.units.values()
                    if _alive(ur.proc) and not run.health.get(ur.uid, chains_failover.UnitHealth("")).kill]
            target = run.target
        todo = [(uid, p) for uid, p in todo if p]
        res = self._many([p for _u, p in todo], target)
        warming = self._warming(run, [uid for uid, p in todo if not res.get(p, (False, None))[0]])
        with run.lock:
            if run.stop.is_set():
                return
            dead: list = []                             # (unit, its health, probe port): killswitch now
            for uid, port in todo:
                h = run.health.get(uid)
                ur = run.units.get(uid)
                if h is None or ur is None or h.kill:
                    continue
                ok, ms = res.get(port, (False, None))
                if ok:
                    ur.last_ok = time.time()
                if uid == run.active and uid not in warming:
                    if not ok and run.down_since is None:
                        run.down_since, run.down_wall = self.w.clock(), time.time()
                    elif ok and run.down_since is not None:
                        run.down_since = run.down_wall = None     # a blip: the active unit answers again
                if uid in warming:
                    # the pool is still starting: not a failure of the path - not counted (the front leaves it)
                    h.ok, h.ms, h.error = False, None, "мост ещё стартует - проверка не засчитана"
                    run.why[uid] = (R_WARMUP, f"its bridge {ur.ref} :{ur.via} is still starting (pool warming up)")
                    if uid not in run.warm_logged:
                        run.warm_logged.add(uid)
                        self.log(f"{cid}: {uid} bridge :{ur.via} not up yet (warm-up) - probe not counted;"
                                 f" reason={R_WARMUP}")
                    continue
                if chains_failover.record(h, ok, ms):
                    dead.append((ur, h, port))
            if dead:
                # why each one died: its own bridge (hop 1) probed in parallel - dead bridge vs. the path past it
                bres = self._many([ur.probes[0] for ur, _h, _p in dead if ur.probes], ("probe", 0))
                for ur, h, port in dead:
                    b_ok, b_ms = bres.get(int(ur.probes[0]), (False, None)) if ur.probes else (False, None)
                    code, text = self._probe_fail(port)
                    bridge = f"hop 1, {ur.ref} :{ur.via}"
                    if not _alive(ur.proc):
                        code, text = R_PROC_EXIT, f"its xray exited (code {_exit_code(ur.proc)})"
                    elif not b_ok:
                        code, text = R_BRIDGE_DEAD, f"bridge ({bridge}) dead - its own probe failed too; {text}"
                    else:
                        text = f"bridge alive ({bridge}, {b_ms} ms), path past it dead - {text}"
                    text += f"; fails {h.fails}/{chains_failover.FAILS_TO_SWITCH}, last OK {_wall(ur.last_ok)}"
                    self.log(f"{cid}: {ur.uid} failed {chains_failover.FAILS_TO_SWITCH} probes - killswitch;"
                             f" reason={code}: {text}")
                    self._killswitch(run, ur, h, "", diag=(code, text, bool(b_ok)))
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

    def _many(self, ports: list, target, workers: int = WORKERS) -> dict:
        ports = [int(p) for p in dict.fromkeys(ports) if p]
        if not ports:
            return {}
        if len(ports) == 1 or not self.threads:
            return {p: self.measure(p, target) for p in ports}
        with ThreadPoolExecutor(max_workers=min(workers, len(ports))) as ex:
            return dict(zip(ports, ex.map(lambda p: self.measure(p, target), ports)))

    def _killswitch(self, run: _Run, ur: _Unit, h, why: str, diag: Optional[tuple] = None) -> None:
        """The unit is closed at once (its ports -> blackhole), the front leaves it, its bridge is re-picked.
        `why` - a reason found by keep (its bridge left the pool ...); `diag` - (reason code, text, its bridge
        answers) of failed probes (tick)."""
        h.kill, h.ok, h.ms = True, False, None
        h.error = why or "не отвечает - killswitch, подбирает мост"
        was_active = run.active == ur.uid
        if diag is None:
            diag = (R_BRIDGE_GONE, why or "killswitch", False)
            self.log(f"{run.cid}: {ur.uid} killswitch; reason={diag[0]}: {why} (hop 1 {ur.ref or '-'})")
        code, text, bridge_ok = diag
        run.why[ur.uid] = (code, text)
        # its own bridge answers: slow answers of the exit server / a flaky probe, not a dead path - no restart now
        drain = (was_active and bool(ur.via) and not why and DRAIN_S > 0 and _alive(ur.proc) and bool(bridge_ok))
        if drain:
            others = {k: v for k, v in run.health.items() if k != ur.uid}
            spare = chains_failover.choose_active(None, others) or next(
                (u.uid for u in run.units.values() if u.uid != ur.uid and u.drain_until is not None
                 and _alive(u.proc)), None)
            if spare is None:
                # no other unit to take the traffic: blocking would only cut the live connections - it stays
                # active, the front is not touched (no `api bo` to block and back)
                h.kill, h.fails, h.error, h.ok = False, 0, "", True     # eligible again (choose_active keeps it)
                self.log(f"{run.cid}: {ur.uid} kept active (no other unit, its bridge answers) - killswitch not"
                         f" applied; reason={code}")
                self._publish(run, store=True)
                return
            # the live connections finish; new ones already go to the next unit (11.11.2026)
            ur.drain_until = self.w.clock() + DRAIN_S
            h.error = "отдыхает после сбоя проверки - текущие соединения дорабатывают"
        if was_active:
            self._choose(run, (code, f"{ur.uid} out: {text}"))
        if drain:
            self.log(f"{run.cid}: {ur.uid} killswitch -> draining {int(DRAIN_S)} s (its bridge answers): live"
                     f" connections finish, new ones go to {run.active or 'block'}, then repaired; reason={code}")
            self._publish(run, store=True)
            return
        how = ("its bridge is dead" if code == R_BRIDGE_DEAD else "its bridge left the pool" if why
               else "its xray is not running" if not _alive(ur.proc) else "not the active unit (nothing to drain)"
               if not was_active else "drain is off")
        self.log(f"{run.cid}: {ur.uid} killswitch -> repair now ({how}): restart closed + bridge re-pick;"
                 f" reason={code}")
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
                self.log(f"{run.cid}: {ur.uid} drain over - repaired (restart closed + bridge re-pick);"
                         f" reason={R_DRAIN}")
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

    def _routed(self, run: _Run) -> Optional[str]:
        """What the front routes to NOW (None - block); `active` when no front runs."""
        if run.front is not None and run.front_target != NO_FRONT:
            return run.front_target
        return run.active

    def _choose(self, run: _Run, why: Optional[tuple] = None) -> None:
        new = chains_failover.choose_active(run.active, run.health)
        if new is None:                            # nothing eligible: a draining unit (its bridge answered) is better
            ur = next((u for u in run.units.values() if u.drain_until is not None and _alive(u.proc)), None)
            h = run.health.get(ur.uid) if ur is not None else None
            if ur is not None and h is not None:
                ur.drain_until = None
                h.kill, h.fails, h.error, h.ok = False, 0, "", True
                self.log(f"{run.cid}: {ur.uid} back from drain (no other unit)")
                new = ur.uid
                why = (R_DRAIN, f"{ur.uid} back from drain: no other unit works")
        # decided against what the front REALLY routes to (a stale `active` never hides a front left in block)
        if new != run.active or new != self._routed(run):
            self._switch_to(run, new, why)

    def _switch_why(self, run: _Run, old: Optional[str], new: Optional[str]) -> tuple:
        """(reason code, text) of a switch old -> new found by _choose."""
        def out(uid):
            h = run.health.get(uid)
            code, text = run.why.get(uid) or (R_KILL, (h.error if h is not None else "") or "not eligible")
            return code, text
        if new is None:
            rows = []
            for uid in run.order:
                h = run.health.get(uid)
                if h is not None:
                    rows.append(f"{uid}: {(run.why.get(uid) or ('', h.error or 'no probe yet'))[1]}")
            code = out(old)[0] if old else R_KILL
            return code, "no unit works - " + "; ".join(rows)
        if old is None:
            h = run.health.get(new)
            return R_REPICK, f"{new} works again ({h.ms if h is not None else '?'} ms)"
        h = run.health.get(old)
        if h is None:
            return R_MANUAL, f"{old} is gone"
        if not h.eligible():
            code, text = out(old)
            return code, f"{old} out: {text}"
        return R_MANUAL, f"{new} chosen"

    def _switch_to(self, run: _Run, new: Optional[str], why: Optional[tuple] = None) -> None:
        """The front to unit `new` (None - block): the API override (only when the front routes elsewhere), else
        a restart of the front; the roles are swapped and stored (the new active one is the main one)."""
        old = self._routed(run)
        if why is None:
            why = self._switch_why(run, old, new)
        run.active = new
        if run.front is not None and run.front_target != new:
            if self._do_switch(run, new):
                run.front_target = new
            else:
                self.log(f"{run.cid}: api bo did not answer - the front restarts; reason={R_API}: {run.api_error}")
                run.front_why = f"reason={R_API}: {run.api_error}"
                run.front_sig = ""
                self._ensure_front(run)
        if old == new:                             # the front already routes there: nothing changed for traffic
            if new is not None:
                run.error = ""
            return
        down = ""
        if new is None:
            if run.down_since is None:
                run.down_since, run.down_wall = self.w.clock(), time.time()
        elif run.down_since is not None:
            since = time.strftime("%H:%M:%S", time.localtime(run.down_wall)) if run.down_wall else "?"
            down = f", downtime {fmt_downtime(self.w.clock() - run.down_since)} (no traffic since {since})"
            run.down_since = run.down_wall = None
        self.log(f"{run.cid}: switch {old or 'block'} -> {new or 'block'}{down}; reason={why[0]}: {why[1]}")
        if new is None:
            run.error = BLOCK_ERROR
            return
        run.error = ""
        restarted = False
        if old is None and run.node_pending and run.node and self._routed(run) == new:
            pending, run.node_pending = run.node_pending, ""
            self._node_restart(run, f"{pending}; deferred while the front was in block")
            restarted = True
        if run.order and run.order[0] != new:
            self._edit(run.cid, lambda d, c: chains_failover.swap(c, new))
            stored = chains_model.find(self._load() or {}, run.cid)
            if stored is not None:
                run.chain = stored
                run.order = [u["id"] for u in chains_failover.units(stored)] or run.order
        node = run.node
        if node and node[2] in UDP_NODES and not restarted:
            run.node_watch = self.w.clock() + NODE_WATCH_S
            run.node_watch_why = f"the switch {old} -> {new}"

    def _node_watch(self, run: _Run) -> None:
        """A WireGuard / AmneziaWG node after a switch: back by itself (its own socket answers) or restarted."""
        if run.node_watch is None or not run.node:
            return
        act = run.health.get(run.active) if run.active else None
        if self._routed(run) is None or act is None or not act.eligible():
            # the front routes to block / to a unit that does not work: the node cannot answer - never restarted
            # for that; the watch counts again from when the path works
            run.node_watch = max(run.node_watch, self.w.clock() + NODE_WATCH_S)
            return
        ok, _ms = self.measure(run.node[1], ("probe", 0), PROBE_S)
        if ok:
            run.node_watch = None
            return
        if self.w.clock() >= run.node_watch:
            run.node_watch = None
            code, text = self._probe_fail(run.node[1])
            why = (f"reason={R_NODE_WATCH}: the node did not come back within {NODE_WATCH_S:g} s after"
                   f" {run.node_watch_why or 'the switch'} while {run.active} works ({text})")
            self.log(f"{run.cid}: the node {run.node[0]} did not come back after {run.node_watch_why or 'the switch'}"
                     " - NODE_RESTART")
            self._node_restart(run, why)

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
                self._say(run, uid, R_POOL_EMPTY, f"{cid}: {uid} repick: no running free bridge in its pool;"
                                                  f" reason={R_POOL_EMPTY}")
            return False
        # a server target: the handshake through the candidate's own socket; else generate_204 through it
        cand_target = target if target and target[0] == "server" else ("probe", 0)
        res = self._many([int(c["port"]) for c in pool], cand_target, workers=POOL_WORKERS)
        good = [(res.get(int(c["port"]), (False, None))[1], c) for c in pool
                if res.get(int(c["port"]), (False, None))[0]]
        answered = f"{len(good)}/{len(pool)}"
        if not good:
            with run.lock:
                h.error = "killswitch: ни один мост пула не отвечает"
                names = ", ".join(str(c["sid"]) for c in pool[:6]) + (", ..." if len(pool) > 6 else "")
                self._say(run, uid, R_POOL_SILENT, f"{cid}: {uid} repick: pool silent: {answered} candidates answered"
                                                   f" ({names}); reason={R_POOL_SILENT}")
            return False
        old_ref = ur.ref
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
                    self._say(run, uid, f"e2e:{c['sid']}",
                              f"{cid}: {uid} repick: bridge {c['sid']} answers ({_ms} ms) but the path past it does"
                              f" not ({self._probe_fail(port)[1]}) - next; reason={R_REPICK}")
                    continue
                chains_failover.lift(h, ms)
                if not self._start_unit(run, ur, False):
                    h.kill, h.ok = True, False
                    continue
                dropped = (run.why.get(uid) or ("", h.error or "?"))[1]
                how = (f"{old_ref} -> {c['sid']} ({old_ref} dropped: {dropped})" if old_ref != c["sid"]
                       else f"the same bridge {c['sid']} works again (it failed: {dropped})")
                self.log(f"{cid}: {uid}: bridge {c['sid']} works ({ms} ms) - killswitch lifted; reason={R_REPICK}:"
                         f" {how}; {answered} pool candidates answered")
                run.repick_said.pop(uid, None)
                run.why.pop(uid, None)
                self._choose(run)
                self._publish(run, store=True)
                return True
        return False

    def _say(self, run: _Run, uid: str, key: str, msg: str) -> None:
        """A re-pick state line - only when it changed (the worker tries every REPICK_S)."""
        if run.repick_said.get(uid) != key:
            run.repick_said[uid] = key
            self.log(msg)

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
        if run.error or ok is not None:
            # a verdict of this round: "проверено" moves (13.11.2026: it stayed at the last plain-chain check,
            # a day old, while the units were probed every tick - the card looked checked and healthy)
            try:
                upd["at"] = self.w.now_text()
            except Exception:
                pass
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


def _port_open(port: int, timeout: float = 0.5) -> bool:
    """Something listens on 127.0.0.1:port (the probe port of a unit)."""
    import socket
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _alive(proc) -> bool:
    try:
        return bool(proc is not None and proc.running())
    except Exception:
        return False
