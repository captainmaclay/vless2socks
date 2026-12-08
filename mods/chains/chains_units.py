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
  node; an ordinary chain: generate_204 through the probe port of the last hop ("generate_204" here and below =
  chain_runtime.probe: the connectivity-check quorum AND a real site; 13.11.2026 also the sites of the programs of
  mod "Приложения" that go through the chain - discord.com for Discord, apps_model.probe_hosts; the target is
  ("probe", hop, hosts)). chains_failover.record: two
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
- "Главный ∥ мост" (chains_model.parallel_main, 17.11.2026): the front's bal-bridge is a round robin over via-main
  (the main node's socket, system_tun_port) and par-<active unit> (chain_front, `parallel`). A switch moves only
  bal-chain (`api bo` of bal-bridge would fix one outbound) and replaces the bridge participant (set_par_bridge:
  ado of the new one, then rmo of the old one) - no restart. The main node is probed every tick through its socket
  (the same target as the units); MAIN_FAILS_OUT failures in a row - via-main out of the front (rmo), the first
  success - back (ado). No via-main when the System TUN is off or the main node rides this chain's own node (a
  loop). While the main node answers, the chain is not "все единицы лежат" (the node still reaches its server).
  The units' bridge-in lets the observatory's probe through (www.gstatic.com:80, chain_front.PAR_PROBE_DEST).
- "Дублирование через VPS" (vless2socks.dup_vps_model, dup_vps.json; 17.11.2026): a chain with the mode on (node mode)
  runs its own udp_dup (`python -m vless2socks.udp_dup` / frozen `vless2socks.exe --udp-dup`, the args of
  dup_vps_model.udp_dup_argv + --stats-file + --parent-pid) next to the front: started by keep(), watched every tick,
  restarted after an exit with a backoff (DUP_BACKOFF_MIN_S doubling up to DUP_BACKOFF_MAX_S, reset after
  DUP_STABLE_S of a stable run), stopped when the mode goes off / the chain stops; its stats file -> STATE "dup_vps".
  The mode switched on / off on a running chain restarts the exit node (its xray gets / loses the "dup-wg" outbound,
  xray/runner._apply_dup_vps). A chain without the mode: nothing of this runs.

Injectable (the tests run keep / tick / repick without threads): the Watcher (host, runtime, load / save, clock),
`measure` (bridge.measure_server), `server_of` (bridge.server_of), `switch` (chain_front.switch), `handler`
(add_unit / remove_unit of the running front: chain_front), `xray`.
"""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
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
# whole-pool re-pick sweeps running at once over ALL units / chains (17.11.2026, chain-22 "Главный узел": its 7 units
# in killswitch each swept 39 bridges x 40 workers every REPICK_S - ~270 probes of 6 connections at once, every
# probe ran past PROBE_S, even the bridges answering in 0.6 s alone failed: "pool silent" forever)
POOL_SWEEPS = 2
# a re-pick sweep reserves the free bridges it probes (decision of the user 18.11.2026: units of "Главный узел",
# "Резервный узел" and WorkProxy swept one pool at once, picked the same best bridge and lost it to each other -
# 912 "taken meanwhile" a day, each loser stayed in killswitch longer): reserved ones are busy for every other pick
# until the sweep ends (released at once) or this long (a sweep that died)
RESERVE_S = 60.0
_POOL_SWEEP = threading.BoundedSemaphore(POOL_SWEEPS)
# 19.11.2026: Units._many took a NEW ThreadPoolExecutor on every tick of every chain (threads made and joined every
# ~2 s per chain); now one lazy pool per mod process, shared by every Units, closed by shutdown_many_pool() when the
# mod stops (Watcher.stop). Each call still runs at most `workers` of its ports at once (its own window), so the
# parallelism of one call is as before; the cap leaves room for POOL_SWEEPS whole-pool sweeps and the ticks at once.
MANY_MAX_WORKERS = POOL_SWEEPS * POOL_WORKERS + 32
_MANY_POOL: Optional[ThreadPoolExecutor] = None
_MANY_LOCK = threading.Lock()


def _many_pool() -> ThreadPoolExecutor:
    """The shared probe pool of _many, made on first use (again after shutdown_many_pool)."""
    global _MANY_POOL
    with _MANY_LOCK:
        if _MANY_POOL is None:
            _MANY_POOL = ThreadPoolExecutor(max_workers=MANY_MAX_WORKERS, thread_name_prefix="chains-many")
        return _MANY_POOL


def shutdown_many_pool() -> None:
    """The mod stops: the shared pool takes no more work, its threads end after the probes in flight (no wait)."""
    global _MANY_POOL
    with _MANY_LOCK:
        pool, _MANY_POOL = _MANY_POOL, None
    if pool is not None:
        pool.shutdown(wait=False)
SOCKET_SCHEME = "socket:"
_MAIN_PAR_ID = getattr(chains_model, "MAIN_PARALLEL_ID", "@main")
ON_DEMAND_GAP_S = 60.0                           # lean startup: a bridge started on demand is not started again
                                                 # (and the next ones wait) for this long while NODE_LIST shows it
                                                 # stopped
API_RETRY_S = (0.5, 1.5)                         # pauses before the 2nd / 3rd try of a failed `api bo` (13:58
                                                 # 11.11.2026: one try under the load of 243 xray starts failed and
                                                 # restarted every front and every exit node)
UDP_NODES = ("wireguard", "amneziawg")           # node protocols whose session dies with the front (NODE_RESTART)
BLOCK_ERROR = "все единицы лежат - killswitch цепочки, узел ждёт"
MAIN_FAILS_OUT = 3                               # parallel mode: failed probes of the main node in a row (and the
                                                 # first of them FAIL_SPAN_S old) -> via-main leaves the front (rmo)
# probe cadence and hysteresis (18.11.2026: chain-22 "Главный узел" units went killswitch / repick every 30-60 s and
# via-main of 7 parallel chains flapped out / in every few seconds - every unit and the main node were probed every
# 2 s tick, 7 chains probed :1888 each on their own, the first passed probe put via-main back; the probes themselves
# loaded the node: answers of 5-6 s against the 6 s timeout)
# A unit / the main node whose last probe passed: probed every PROBE_EVERY_S; after a failure - every tick until it
# is decided. The reserve units and the parallel members every RESERVE_EVERY_S (= PROBE_EVERY_S) and AT ONCE when the
# active unit / the main node fails. 19.11.2026: the rarer CPU cadence (30 / 150 / 15 s) was rolled back by the user
# (failover over CPU); only the extra speed stays - an xray that exits wakes the runner at once (EXIT_HOOKS).
PROBE_EVERY_S = 10.0                             # 19.11.2026: back to the original 10 s (user: failover over CPU)
RESERVE_EVERY_S = 10.0                           # 19.11.2026: back to 10 s - the reserves as often as before
# ^ preset "max" of vless2socks.chain_speed (19.11.2026): Units read the preset of ⚙ live (probe_every_s /
#   reserve_every_s properties); these stay the fallback when it cannot be read
IDLE_TICK_S = TICK_S                             # the tick while everything is up and decided (TICK_S as before)
FAIL_SPAN_S = chains_failover.FAIL_SPAN_S        # killswitch / via-main out: N fails in a row spanning at least this
MAIN_OKS_IN = 3                                  # via-main back in the front: passed probes in a row...
MAIN_HOLD_S = 30.0                               # ...and at least this long out of the front; doubled on every
MAIN_HOLD_MAX_S = 300.0                          # new exit within MAIN_FLAP_S of the last one (up to MAIN_HOLD_MAX_S)
MAIN_FLAP_S = 600.0
SHARED_TTL_S = 5.0                               # one probe of the same socket + target serves every chain this long
DUP_BACKOFF_MIN_S = 2.0                          # udp_dup exited: restarted after 2, 4, 8 ... s
DUP_BACKOFF_MAX_S = 60.0
DUP_STABLE_S = 60.0                              # a udp_dup that ran this long resets the backoff
DUP_STATS_S = 5                                  # udp_dup --stats: the stats file is rewritten this often
NO_FRONT = "<no front>"                        # _Run.front_target before the first front start
# reason=<code> tokens of chains.log (grep): why a unit / chain / front / node went down or was restarted
R_E2E_TIMEOUT, R_E2E_FAIL, R_PORT_CLOSED = "e2e_timeout", "e2e_fail", "port_closed"
R_BRIDGE_DEAD, R_BRIDGE_GONE, R_PROC_EXIT = "bridge_dead", "bridge_gone", "proc_exit"
R_SIG, R_API, R_POOL_SILENT, R_POOL_EMPTY = "sig_changed", "api_failed", "pool_silent", "pool_empty"
R_WARMUP, R_REPICK, R_MANUAL, R_START, R_DRAIN = "warmup", "repick", "manual", "start", "drain"
R_KILL, R_LIFT, R_NODE_WATCH = "killswitch", "lift", "node_watch"
R_BRIDGE_TAKEN = "bridge_taken"                  # the unit's bridge is held by another unit / chain (BridgeClaims)
ALL_BUSY = "все мосты пула заняты другими цепочками"


class _Claim:
    __slots__ = ("cid", "uid", "who", "rank", "since", "shared")

    def __init__(self, cid: str, uid: str, who: str, rank: tuple, since: float, shared: bool = False) -> None:
        self.cid, self.uid, self.who, self.rank, self.since, self.shared = cid, uid, who, rank, since, bool(shared)


def _rank_tier(rank: Optional[tuple]) -> int:
    """Priority tier from a BridgeClaims rank tuple: 0 = Main (System TUN), 1 = ordinary (default), 2 = Reserve."""
    if isinstance(rank, (tuple, list)) and rank:
        try:
            return int(rank[0])
        except (TypeError, ValueError):
            return 1
    return 1


class BridgeClaims:
    """Exclusive bridges at run time (decision of the user 17.11.2026: chains took bridges from each other - :1017 of
    chain-22/unit-4 and chain-26/unit-2 at once, chain-14 unit-1 and unit-3 on Proxy-215, chain-17 on Proxy-156 of
    the main node): one bridge (hop 1 proxy, its sid) belongs to at most ONE unit of all the chains the mod keeps up
    - the units of every Units run (uid) and hop 1 of every plain chain the Watcher keeps (uid ""). A unit in
    killswitch keeps its bridge. Every pick (re-pick, on-demand, auto-pick of a plain hop 1, a new sub) skips the
    bridges held by another owner; an owner holds one bridge (a new claim releases its old one).
    Exception (Main + Reserve shared VLESS): claims with `shared=True` from DIFFERENT chains (`c.cid != cid`) may
    co-hold the same VLESS bridge without evicting each other; same-chain units and non-shared claims stay strictly
    single-owner.
    A conflict that is already there (two stored refs on one bridge - an old run, an edit, the main node's plan) is
    settled by `rank` (smaller wins: the main node (System TUN), a manual / locked hop, the active unit), a tie - the
    one that holds it already (it took it first); the loser re-picks (Units: killswitch + re-pick, reason
    bridge_taken; plain: auto-pick), the holder never notices. A manual hop that loses runs on anyway (it cannot
    re-pick) and is said in the log. Not a bridge: the main node's socket of "Главный ∥ мост" (via-main), the public
    bridge port of a front, the duplicate VPS - they are ports, never claimed."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self._lock = threading.RLock()
        self._sweep_lock = threading.Lock()
        self._by_sid: dict[str, list[_Claim]] = {}
        self._resv: dict[str, list[_Claim]] = {}    # sid -> sweeps probing it now (`since` - deadline)

    def _resv_list(self, sid: str) -> list[_Claim]:
        lst = self._resv.get(sid)
        if not lst:
            return []
        now = self.clock()
        alive = [r for r in lst if now < r.since]
        if not alive:
            self._resv.pop(sid, None)
            return []
        if len(alive) != len(lst):
            self._resv[sid] = alive
        return alive

    def _resv_of(self, sid: str) -> Optional[_Claim]:
        lst = self._resv_list(sid)
        return lst[0] if lst else None

    def reserve(self, sids: list, cid: str, uid: str = "", who: str = "", ttl: float = RESERVE_S,
                shared: bool = False, shared_sids: Optional[set] = None,
                rank: Optional[tuple] = None) -> list:
        """A re-pick sweep of (cid, uid) takes the bridges of `sids` that nobody else holds or reserves - for the
        probes of its sweep (no other pick may take them meanwhile). Main (tier 0) ignores Reserve (tier 2) claims
        and sweep reservations so Reserve never starves Main. Returns those it reserved (order kept)."""
        out = []
        r_tuple = tuple(rank or ())
        caller_main = _rank_tier(r_tuple) == 0
        with self._lock:
            until = self.clock() + float(ttl)
            for sid in sids:
                sid = str(sid or "")
                if not sid:
                    continue
                is_sh = bool(shared or (shared_sids and sid in shared_sids))
                cur = self._by_sid.get(sid) or []
                others = [c for c in cur if (c.cid, c.uid) != (cid, uid)
                          and not (caller_main and _rank_tier(c.rank) == 2)]
                if others and not (is_sh and all(c.shared and c.cid != cid for c in others)):
                    continue
                rlist = self._resv_list(sid)
                rothers = [r for r in rlist if (r.cid, r.uid) != (cid, uid)
                           and not (caller_main and _rank_tier(r.rank) == 2)]
                if rothers and not (is_sh and all(r.shared and r.cid != cid for r in rothers)):
                    continue
                kept = [r for r in rothers if is_sh and r.shared and r.cid != cid]
                self._resv[sid] = kept + [_Claim(cid, uid, who or f"{cid}/{uid or 'hop 1'}", r_tuple, until, shared=is_sh)]
                out.append(sid)
        return out

    def unreserve(self, cid: str, uid: str = "") -> None:
        with self._lock:
            for s in list(self._resv):
                kept = [r for r in self._resv[s] if (r.cid, r.uid) != (cid, uid)]
                if kept:
                    self._resv[s] = kept
                else:
                    del self._resv[s]

    def reserved_by_others(self, cid: str, uid: str = "", shared_sids: Optional[set] = None,
                           rank: Optional[tuple] = None) -> set:
        caller_main = _rank_tier(rank) == 0
        with self._lock:
            out: set = set()
            for s in list(self._resv):
                is_sh = bool(shared_sids and s in shared_sids)
                for r in self._resv_list(s):
                    if (r.cid, r.uid) == (cid, uid):
                        continue
                    if caller_main and _rank_tier(r.rank) == 2:
                        continue
                    if is_sh and r.shared and r.cid != cid:
                        continue
                    out.add(s)
                    break
            return out

    def holders(self, sid: str) -> list[_Claim]:
        with self._lock:
            return list(self._by_sid.get(str(sid or "")) or ())

    def holder(self, sid: str) -> Optional[_Claim]:
        with self._lock:
            lst = self._by_sid.get(str(sid or ""))
            return lst[0] if lst else None

    def owned(self, cid: str, uid: str = "") -> str:
        """The bridge (cid, uid) holds ("" - none)."""
        with self._lock:
            for s, lst in self._by_sid.items():
                if any((c.cid, c.uid) == (cid, uid) for c in lst):
                    return s
            return ""

    def owned_by_cids(self, cids: set) -> set[str]:
        """All bridge sids currently held by any chain in `cids` (including co-held shared claims)."""
        want = {str(c) for c in (cids or ()) if c}
        if not want:
            return set()
        with self._lock:
            return {s for s, lst in self._by_sid.items() if any(c.cid in want for c in lst)}

    def busy(self, sid: str, cid: str, uid: str = "", shared: bool = False,
             rank: Optional[tuple] = None) -> str:
        """Why (cid, uid) may not take `sid` ("" - free or its own / co-holdable): "мост занят: <who>"."""
        sid = str(sid or "")
        caller_main = _rank_tier(rank) == 0
        with self._lock:
            cur = self._by_sid.get(sid) or []
            others = [c for c in cur if (c.cid, c.uid) != (cid, uid)
                      and not (caller_main and _rank_tier(c.rank) == 2)]
            if others:
                blockers = [c for c in others if not (shared and c.shared and c.cid != cid)]
                if blockers:
                    return f"мост занят: {blockers[0].who}"
            mine = any((c.cid, c.uid) == (cid, uid) for c in cur)
            if not mine:
                rothers = [r for r in self._resv_list(sid)
                           if (r.cid, r.uid) != (cid, uid) and not (shared and r.shared and r.cid != cid)
                           and not (caller_main and _rank_tier(r.rank) == 2)]
                if rothers:
                    return f"мост проверяет: {rothers[0].who}"
            return ""

    def busy_set(self, cid: str, uid: str = "", shared_sids: Optional[set] = None,
                 rank: Optional[tuple] = None) -> set:
        """Every bridge held by another owner than (cid, uid), or reserved by another owner's re-pick sweep.
        When caller is Main (tier 0), Reserve (tier 2) claims and sweep reservations are ignored."""
        caller_main = _rank_tier(rank) == 0
        with self._lock:
            out: set = set()
            for s, lst in self._by_sid.items():
                is_sh = bool(shared_sids and s in shared_sids)
                for c in lst:
                    if (c.cid, c.uid) == (cid, uid):
                        continue
                    if caller_main and _rank_tier(c.rank) == 2:
                        continue
                    if is_sh and c.shared and c.cid != cid:
                        continue
                    out.add(s)
                    break
            return out | self.reserved_by_others(cid, uid, shared_sids=shared_sids, rank=rank)

    def _drop_owner(self, cid: str, uid: str, keep_sid: str = "") -> None:
        for s in list(self._by_sid):
            if s == keep_sid:
                continue
            kept = [c for c in self._by_sid[s] if (c.cid, c.uid) != (cid, uid)]
            if kept:
                self._by_sid[s] = kept
            else:
                del self._by_sid[s]

    def claim(self, sid: str, cid: str, uid: str = "", who: str = "", rank: tuple = (),
              steal: bool = True, shared: bool = False) -> tuple:
        """(cid, uid) takes `sid` (its old bridge is released): (True, None) - it was free / its own / co-held;
        (True, the evicted claim) - held by another owner of a worse rank (a conflict that was there - the stored ref
        of the claimant is that bridge: the claimant wins); (False, the holder) - held by another owner (an equal or
        better rank: the holder keeps it). `steal` False (a pick of a NEW bridge): never from an equal/ordinary owner,
        EXCEPT Main (tier 0) ALWAYS preempts Reserve (tier 2) even when `steal=False`; Reserve (tier 2) NEVER evicts
        Main (tier 0) even when `steal=True`. `shared` True: may co-hold with other chains' `shared=True` claims."""
        sid = str(sid or "")
        if not sid:
            return False, None
        caller_tier = _rank_tier(rank)
        with self._lock:
            cur = list(self._by_sid.get(sid) or [])
            mine = next((c for c in cur if (c.cid, c.uid) == (cid, uid)), None)
            others = [c for c in cur if (c.cid, c.uid) != (cid, uid)]
            keep = [c for c in others if (shared and c.shared and c.cid != cid)]
            blockers = [c for c in others if not (shared and c.shared and c.cid != cid)]
            if blockers:
                if caller_tier == 2 and any(_rank_tier(c.rank) == 0 for c in blockers):
                    return False, next(c for c in blockers if _rank_tier(c.rank) == 0)
                if not steal:
                    if not (caller_tier == 0 and all(_rank_tier(c.rank) == 2 for c in blockers)):
                        return False, blockers[0]
                else:
                    loser = next((c for c in blockers if not tuple(rank) < tuple(c.rank)), None)
                    if loser is not None:
                        return False, loser
            if not mine and not steal:
                rothers = [r for r in self._resv_list(sid)
                           if (r.cid, r.uid) != (cid, uid) and not (shared and r.shared and r.cid != cid)
                           and not (caller_tier == 0 and _rank_tier(r.rank) == 2)]
                if rothers:
                    return False, rothers[0]             # another sweep probes it now: a new pick never takes it
            if caller_tier == 0 and not shared:
                rkept = [r for r in self._resv_list(sid) if _rank_tier(r.rank) != 2]
                if rkept:
                    self._resv[sid] = rkept
                else:
                    self._resv.pop(sid, None)
            self._drop_owner(cid, uid, keep_sid=sid)
            new_claim = _Claim(cid, uid, who or f"{cid}/{uid or 'hop 1'}", tuple(rank),
                               mine.since if mine is not None else self.clock(), shared=bool(shared))
            self._by_sid[sid] = keep + [new_claim]
            return True, (blockers[0] if blockers else None)

    def release(self, cid: str, uid: Optional[str] = None) -> None:
        """The bridges of chain `cid` (uid None - every unit and its hop 1; else that unit / "" - the plain hop 1)."""
        with self._lock:
            for s in list(self._by_sid):
                kept = [c for c in self._by_sid[s] if not (c.cid == cid and (uid is None or c.uid == uid))]
                if kept:
                    self._by_sid[s] = kept
                else:
                    del self._by_sid[s]

    def snapshot(self) -> dict:
        with self._lock:
            return {s: (lst[0].cid, lst[0].uid) for s, lst in self._by_sid.items() if lst}

    def reservations(self) -> dict:
        with self._lock:
            return {s: (lst[0].cid, lst[0].uid) for s in list(self._resv) if (lst := self._resv_list(s))}


def claim_rank(chain: Optional[dict], hop: Optional[dict], active: bool) -> tuple:
    """BridgeClaims rank of an owner (smaller wins a conflict): Main (0) < ordinary (1) < Reserve (2),
    then manual / locked hop 1, then active."""
    tier = 0 if chains_model.is_system_tun(chain) else 2 if chains_model.is_reserve_chain(chain) else 1
    return (tier, 0 if manual_hop(hop) else 1, 0 if active else 1)


def manual_hop(hop: Optional[dict]) -> bool:
    """Hop 1 set by hand (no auto-pick / locked): it never re-picks - its bridge is taken (BridgeClaims), and when it
    loses a conflict it rides its bridge anyway."""
    h = hop or {}
    return bool(h.get("lock")) or not (chains_model.hop_auto(h) or h.get("pool_source"))


def _front():
    from vless2socks import chain_front
    return chain_front


def _speed(name: str, default: float) -> float:
    """One cadence of the speed preset stored now (vless2socks.chain_speed); unreadable - `default` (= "max")."""
    try:
        from vless2socks import chain_speed
        return float(getattr(chain_speed, name)())
    except Exception:                                # noqa: BLE001 - never costs a probe
        return float(default)


def _bridge():
    from vless2socks import bridge
    return bridge


def _xray_path():
    from vless2socks.xray.binary import find_xray
    return find_xray()


def _norm_dests(raw: Any) -> list:
    """[(host, port)] as chain_runtime wants them in bridge_dests (host lower case, port int); items may be
    (host, port) pairs or "host:port" strings ("[v6]:port" too); bad ones are skipped, no duplicates."""
    out: list = []
    for item in raw or []:
        try:
            if isinstance(item, str):
                host, _sep, port = item.strip().rpartition(":")
            else:
                host, port = item[0], item[1]
            host, port = str(host).strip().strip("[]").lower(), int(port)
        except (TypeError, ValueError, IndexError):
            continue
        if host and 1 <= port <= 65535 and (host, port) not in out:
            out.append((host, port))
    return out


def bridge_extra_dests(chain: Optional[dict]) -> list:
    """More servers the node may reach through the bridge-in of `chain` (the 15.7 lock) besides its own server:
    vless2socks.dup_vps_model.bridge_extra_dests(chain) (the duplicate VPS of the node, another module; missing /
    failing - none). [(host, port)]."""
    try:
        from vless2socks import dup_vps_model
        return _norm_dests(dup_vps_model.bridge_extra_dests(chain))
    except ImportError:
        return []
    except Exception:
        return []


def _dup_model():
    from vless2socks import dup_vps_model
    return dup_vps_model


def udp_dup_command(args: list, frozen: Optional[bool] = None, executable: Optional[str] = None) -> list:
    """How udp_dup is started: dev - this python with `-m vless2socks.udp_dup` (cwd: the project root); frozen - the
    same exe with `--udp-dup` (gui.main dispatches it to vless2socks.udp_dup.main)."""
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    exe = executable or sys.executable
    if frozen:
        return [exe, "--udp-dup", *args]
    return [exe, "-m", "vless2socks.udp_dup", *args]


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _spawn_dup(cmd: list, log_path: Path, cwd: Path):
    """subprocess.Popen of udp_dup: no console window, its output appended to `log_path`."""
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    with open(log_path, "ab") as log:
        return subprocess.Popen(cmd, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=flags)


def par_probe_dest() -> tuple:
    """Parallel mode: what the front's observatory dials through a unit's bridge-in (www.gstatic.com, 80)."""
    try:
        return tuple(_front().PAR_PROBE_DEST)
    except Exception:
        return ("www.gstatic.com", 80)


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
        self.par_ports: dict = {}                   # "Резервный узел": {hop index: [(sid, probe port), ...]}
        self.probed_at: Optional[float] = None      # Watcher clock of its last end-to-end probe (PROBE_EVERY_S)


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
        self.node_repick_wake = ""                # last node sid we woke Watcher to repick (avoid wake spam)
        self.stop = threading.Event()
        self.kick = threading.Event()             # wakes the loop at once (an xray exited, a failure, stop)
        self.repick_wake = threading.Event()      # wakes sleeping repick workers (e.g. reserve_stable_signal)
        self.repick_events: dict[str, threading.Event] = {}
        self.probed_now = False                   # this tick probed something (_publish: a verdict)
        self.par_probed_at: Optional[float] = None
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
        # "Главный ∥ мост" (parallel_main): the mode, the main node's socket port in it (0 - no via-main: the System
        # TUN is off / it rides this chain's node), the bridge participant in the RUNNING front ((uid, its bridge
        # port) | None), via-main in the running front, the main node's health (its probes through its socket)
        self.parallel = False
        self.par_main_port = 0
        self.par_main_why = ""
        self.par_bridge: Optional[tuple] = None
        self.main_in_front = False
        self.main_fails = 0
        self.main_oks = 0                         # passed probes in a row while via-main is out (MAIN_OKS_IN)
        self.main_fail_since: Optional[float] = None
        self.main_out_at: Optional[float] = None  # when via-main last left the front
        self.main_hold = MAIN_HOLD_S              # how long it stays out at least (grows on flapping)
        self.main_probed_at: Optional[float] = None
        self.main_ok: Optional[bool] = None
        self.main_ms: Optional[int] = None
        # "Дублирование через VPS": the wanted udp_dup args (None - the mode is off), its process, the backoff, the
        # node-side signature (the "dup-wg" outbound of the exit node; a change restarts the node; None - not seen yet)
        self.dup_argv: Optional[list] = None
        self.dup_proc: Any = None
        self.dup_fails = 0
        self.dup_retry_at = 0.0
        self.dup_started = 0.0
        self.dup_error = ""
        self.dup_node_sig: Optional[str] = None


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
                 port_open: Optional[Callable[[int], bool]] = None,
                 main_port: Optional[Callable[[dict, dict], Any]] = None,
                 dup_popen: Optional[Callable[..., Any]] = None, dup_cfg: Optional[Callable[[], dict]] = None,
                 probe_every_s: Optional[float] = None, fail_span_s: float = FAIL_SPAN_S,
                 main_oks_in: int = MAIN_OKS_IN, main_hold_s: float = MAIN_HOLD_S,
                 shared_ttl_s: float = SHARED_TTL_S, reserve_every_s: Optional[float] = None,
                 idle_tick_s: Optional[float] = None) -> None:
        self.w = watcher
        # the cadences (19.11.2026, speed presets of ⚙): given - fixed (tests); None - the preset stored now
        # (vless2socks.chain_speed, re-read live: a new preset needs no restart of the mod)
        self._probe_fixed = None if probe_every_s is None else float(probe_every_s)
        self._reserve_fixed = None if reserve_every_s is None else float(reserve_every_s)
        # the idle tick: IDLE_TICK_S for the real tick; a test tick (tick_s < TICK_S) keeps its own pace
        self.idle_tick_s = (float(idle_tick_s) if idle_tick_s is not None else
                            max(float(tick_s), IDLE_TICK_S) if tick_s >= TICK_S else float(tick_s))
        self.fail_span_s = float(fail_span_s)
        self.main_oks_in = max(1, int(main_oks_in))
        self.main_hold_s = float(main_hold_s)
        self.shared_ttl_s = float(shared_ttl_s)
        self._shared: dict = {}                           # (port, target) -> [clock, result, lock]
        self._shared_lock = threading.Lock()
        # "Дублирование через VPS": (cmd, log_path, cwd) -> a Popen-like (poll / terminate / wait / kill / pid);
        # () -> dup_vps.json settings (default dup_vps_model.load)
        self._dup_popen = dup_popen or _spawn_dup
        self._dup_cfg = dup_cfg
        # parallel mode: (data, chain) -> (the main node's socket port | 0, why none) - default _main_port_of
        self._main_port = main_port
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
        # exclusive bridges over every chain of the mod (the Watcher's one: its plain chains claim there too)
        if threads:                                       # an xray of a front / unit exited: its runner now
            try:
                self.rt.on_exit(self._on_exit)
            except Exception:                             # noqa: BLE001 - an injected runtime without hooks
                pass
        claims = getattr(watcher, "bridges", None)
        self.claims: BridgeClaims = claims if isinstance(claims, BridgeClaims) else             BridgeClaims(getattr(watcher, "clock", None) or time.monotonic)

    @property
    def probe_every_s(self) -> float:
        """The active path / the main node: a passed probe is repeated after this (the speed preset)."""
        if self._probe_fixed is not None:
            return self._probe_fixed
        return _speed("probe_every_s", PROBE_EVERY_S)

    @property
    def reserve_every_s(self) -> float:
        """The reserve units / the parallel members: never more often than the active path; probe_every_s <= 0
        (tests) - every tick as before."""
        probe = self.probe_every_s
        if probe <= 0:
            return probe
        if self._reserve_fixed is not None:
            return max(probe, self._reserve_fixed)
        return max(probe, _speed("reserve_every_s", RESERVE_EVERY_S))

    # ── helpers ──
    @property
    def rt(self):
        return self.w.rt

    def _on_exit(self, proc_id: str) -> None:
        """chain_runtime.EXIT_HOOKS: "<chain id>.<unit id>" / "<chain id>.front" exited by itself - its runner
        ticks now (the exit is logged, the front leaves the unit) and the Watcher keeps it up (restart)."""
        hit = False
        for cid, run in list(self.runs.items()):
            if str(proc_id).startswith(f"{cid}."):
                run.kick.set()
                hit = True
        if hit:
            try:
                self.w.wake()
            except Exception:                             # noqa: BLE001
                pass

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
            if target and target[0] == "node":
                # the node's own socket: a split tunnel WireGuard node answers the internet probe by its fallback
                # (the bridge), not by its tunnel - its own AllowedIPs subnets are asked instead (probe_split)
                split = getattr(self.rt, "node_split_targets", None)
                targets = split(int(port)) if callable(split) else []
                if targets:
                    ok, ms = self.rt.probe_split(int(port), targets, timeout, node_port=int(port))
                else:
                    ok, ms = self.rt.probe(int(port), timeout)
                return bool(ok), ms if ok else None
            hosts = tuple(target[2]) if target and len(target) > 2 and target[2] else ()
            if hosts:
                ok, ms = self.rt.probe(int(port), timeout, hosts=hosts)
            else:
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
                # "Главный ∥ мост": only bal-chain - bal-bridge stays the round robin (chain_front.switch)
                res = fn(self.xray(), run.api_port, active, bool(run.bridge) and not run.parallel)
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
        run.kick.set()
        run.repick_wake.set()
        with run.lock:
            for ev in list(run.repick_events.values()):
                ev.set()
            for u in list(run.units.values()):
                self._stop_unit(run, u)
            run.units.clear()
            self.claims.release(cid)                 # its bridges are free for the other chains
            self._stop_proc(run.front, f"{cid}: front")
            run.front = None
            if run.dup_proc is not None or run.dup_argv is not None:
                self._dup_stop(run, "the chain stopped")
                run.dup_argv = None
                try:
                    self.w._put(cid, dup_vps=None)
                except Exception:
                    pass
        if run.parallel or (run.chain and chains_model.parallel_main(run.chain)):
            try:
                self.w._put(cid, parallel=None)          # no front - no parallel paths shown
            except Exception:
                pass
        clear_u = getattr(self.w, "_clear_units_state", None)
        if callable(clear_u):
            try:
                clear_u(cid)
            except Exception:
                pass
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
            # with subs, or "Главный ∥ мост" without them (chains_failover.solo_front: one unit, 18.11.2026)
            if chain is None or not chains_failover.runs_front(chain):
                self.stop(cid)
                return
            try:
                self._keep(run, data, chain, nodes, apps)
            except Exception as e:
                run.error = f"{type(e).__name__}: {e}"
                self.log(f"{cid}: units: {run.error}")
            try:
                self._sync_dup(run)
            except Exception as e:
                self.log(f"{cid}: dup: {type(e).__name__}: {e}")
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
            got = w._exit_node(data, chain, nodes, apps=apps)
            if isinstance(got, str):
                return self._fail(run, got)
            exit_p, bridge = got
            chain = chains_model.find(data, cid) or chain
            ni = chains_model.node_index(chain) or ni
            sid = str(chain["hops"][ni].get("ref") or "")
            if run.node_repick_wake and run.node_repick_wake != sid:
                run.node_repick_wake = ""
            conf = w.host.node_conf(sid)
            nurl = (conf or {}).get("url") if (conf or {}).get("ok") else None
            rt = _rt_pure()
            try:
                if not nurl:
                    raise rt.ChainError("звено-узел: нет данных прокси от vless2socks")
                dests = [rt.server_dest(nurl)]
                # WireGuard split tunnel node (WorkProxy :1030): what is outside AllowedIPs leaves through this
                # bridge too, with the bridge's IP (decision of the user 17.11.2026) - the front's and the units'
                # bridge-in carry it all, as chains_watcher does for a plain chain
                if rt.split_tunnel_url(nurl):
                    dests.append(rt.ANY_DEST)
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
        if run.target[0] == "probe":
            # the sites of the programs that go through this chain must answer too (13.11.2026: Discord)
            hosts = _app_hosts(apps, cid)
            if hosts:
                run.target = ("probe", run.target[1], hosts)
        run.bridge = int(bridge or 0)
        # "Главный ∥ мост" (node mode only): the main node's socket next to the bridge in the front
        par = bool(ni) and bool(run.bridge) and chains_model.parallel_main(chain)
        mport, mwhy = self._main_port_of(data, chain) if par else (0, "")
        if par != run.parallel or mport != run.par_main_port:
            if par:
                self.log(f"{cid}: parallel mode (main node ∥ bridge): "
                         + (f"via-main :{mport}" if mport else f"no via-main - {mwhy}"))
            elif run.parallel:
                self.log(f"{cid}: parallel mode off")
            run.main_fails, run.main_ok, run.main_ms = 0, None, None
            run.main_oks, run.main_fail_since, run.main_probed_at = 0, None, None
            run.main_in_front = bool(mport)
        run.parallel, run.par_main_port, run.par_main_why = par, int(mport or 0), mwhy
        if ni:                                   # more servers of the node (its duplicate VPS, dup_vps_model)
            dests = dests + [d for d in bridge_extra_dests(chain) if d not in dests]
        unit_dests = list(dests)
        if par and par_probe_dest() not in unit_dests:
            unit_dests.append(par_probe_dest())  # the observatory's probe of par-* crosses the unit's bridge-in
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
        # "Резервный узел" in parallel with any hop (18.11.2026): hops 2..N - the same members in every unit (the node
        # hop - next to the node's socket); hop 1 (third round) - every unit's OWN list (chains_failover.unit_parallel:
        # the main unit - hop 1 of the chain, a sub - its "hop") next to its OWN bridge - the unit's bridge dead, the
        # level goes on through a member of that unit
        try:
            par = w.parallel_members(chain, nodes, apps, ni, sockets, hop1=False)
        except Exception as e:                   # noqa: BLE001 - never costs the chain
            self.log(f"{cid}: parallel reserve nodes: {type(e).__name__}: {e}")
            par = {}
        par1: dict = {}
        for u in chains_failover.front_units(chain):
            try:
                # the donor "вне очереди" of hop 1 (RESERVE2_DONOR_CONTRACT.md §2.3 (г)): the LAST member of the main
                # unit's own list (key "u:<unit id>"), while no unit of the front is eligible
                got = w.parallel_members(chains_failover.unit_chain(chain, u["id"]), nodes, apps, ni, sockets,
                                         hop1=True, first_only=True, donor_key=f"u:{u['id']}").get(0)
            except Exception as e:               # noqa: BLE001 - never costs the chain
                self.log(f"{cid}: {u['id']}: parallel reserve nodes of hop 1: {type(e).__name__}: {e}")
                got = None
            if got:
                par1[u["id"]] = got
        run.build = {"urls": urls, "sockets": sockets, "exit_p": exit_p, "ni": ni, "dests": dests,
                     "unit_dests": unit_dests, "parallel": par, "par1": par1}
        # the front still routes to block: its error stays (11.11.2026: it was wiped here every keep)
        run.error = BLOCK_ERROR if run.front is not None and run.front_target is None else ""
        # 4. the units
        units = chains_failover.front_units(chain)
        was_main = run.order[0] if run.order else None
        run.order = [u["id"] for u in units]
        # "★ сделать основной" (chains_failover.promote, 17.11.2026): the stored main unit changed under a running
        # front that routes to the former main one - the front follows to the new main one when it works
        promoted = run.order[0] if (run.order and was_main and run.order[0] != was_main
                                    and run.active == was_main and run.front is not None) else None
        for uid in [x for x in run.units if x not in run.order]:   # a removed sub
            self._stop_unit(run, run.units.pop(uid))
            run.health.pop(uid, None)
            self.claims.release(cid, uid)
        gone = run.active is not None and run.active not in run.order and run.front is not None
        if run.active is not None and run.active not in run.order and not gone:
            run.active = None                    # removed while no front runs: _ensure_front picks the best one
        if run.active is None and run.front_target == NO_FRONT:
            # the very first start only (no front yet): the main unit. A front in block keeps active None -
            # resetting it here made _choose think the front already routed to the main unit (11.11.2026)
            run.active = run.order[0] if run.order else None
        self.claims.release(cid, "")             # the plain hop 1 of this chain (it ran without subs before)
        # every unit claims its stored bridge (BridgeClaims, 17.11.2026): (True, evicted | None) / (False, holder)
        for u in units:
            self._claim(run, chain, u["id"], u["ref"])
        claimed = {u["id"]: self._held(cid, u["id"], u["ref"]) for u in units}   # after all: one may evict another
        pools = {}                               # every unit: the pool of ITS hop 1 (10.11.2026)
        fresh = getattr(w, "_fresh", None)
        if fresh is not None:                    # the bridges the other chains hold NOW (parallel step)
            with w._pick_lock:
                fresh(data)
        for u in units:
            # the bridge it holds at run time stays in its pool whatever the stored refs of another chain say
            mine = u["ref"] if claimed[u["id"]][0] else ""
            try:
                pools[u["id"]] = {c["sid"]: c for c in chains_failover.bridge_pool(chain, nodes, apps, data,
                                                                                    uid=u["id"], keep_taken=mine)}
            except Exception as e:
                self.log(f"{cid}: {u['id']}: pool: {type(e).__name__}: {e}")
                pools[u["id"]] = {}
        candidates = []
        holds = {u["id"]: _unit_hold(chain, u["id"]) for u in units}
        for u in units:
            node = next((x for x in nodes if str(x.get("sid") or "") == u["ref"]), None)
            # a bridge the Watcher holds (stop-list / pause) is out of an auto unit's pool: never started for it
            # (19.11.2026: the mod kept starting the paused ref - the unit stuck on it, the Watcher counted the starts)
            if node is not None and not holds[u["id"]]:
                candidates.append((u["ref"], chains_model._node_port(node), bool(node.get("running"))))
        w._start_stopped(chain, [c for c in candidates if c[1]], nodes, apps)
        for u in units:
            uid = u["id"]
            ur = run.units.setdefault(uid, _Unit(uid))
            h = run.health.setdefault(uid, chains_failover.UnitHealth(uid))
            ur.port, ur.bridge_port = int(u["port"]), int(u["bridge_port"])
            cand = pools.get(uid, {}).get(u["ref"])
            got, other = claimed[uid]
            taken = ""
            if not got and other is not None and not manual_hop(_unit_hop(chain, uid)):
                cand = None                     # one bridge - one unit over every chain (17.11.2026): re-pick
                taken = f"мост {u['ref']} занят: {other.who} - подбирает другой"
            via = int(cand["port"]) if cand and cand.get("running") and cand.get("port") else 0
            ur.ref = u["ref"]
            if taken and not h.kill:
                self.log(f"{cid}: {uid} killswitch; reason={R_BRIDGE_TAKEN}: its bridge {u['ref']} is held by"
                         f" {other.who} (it holds it first / outranks) - a free bridge is re-picked")
                h.error = f"killswitch: {taken}"
                self._killswitch(run, ur, h, taken, diag=(R_BRIDGE_TAKEN, taken, False))
                continue
            if not via and not h.kill and self._donor_open(cid, uid):
                # opened by the donor of hop 1 (no unit eligible) while its own bridge has no via (held by the Watcher,
                # geo-blocked, stopped or out of pool): the donor carries it - keep the unit running open (never close
                # it back into killswitch, otherwise the chain flaps up/down every keep and blames every donor in turn)
                if ur.via:
                    self._start_unit(run, ur, False)
                continue
            if not via and not h.kill:                           # its bridge left the pool / is not running
                why_rejected = ""
                if not holds[uid] and not cand:
                    mine = u["ref"] if claimed[uid][0] else ""
                    why_rejected = chains_failover.bridge_reject_reason(
                        chain, u["ref"], nodes, apps, data, uid=uid, keep_taken=mine
                    )
                self._killswitch(run, ur, h, f"мост {u['ref']}: {holds[uid]} - вне пула, подбирает другой"
                                 if holds[uid] else (why_rejected or "мост не в пуле, занят или не запущен")
                                 if not cand else "мост не запущен")
                continue
            if via:
                ur.via = via
                self._start_unit(run, ur, h.kill)
            if h.kill:
                self._start_repick(run, uid)
        if gone:                                 # the active unit was removed: the best one left (or block)
            self._switch_to(run, chains_failover.choose_active(None, run.health),
                            (R_MANUAL, f"the active unit {run.active} was removed (sub-chain deleted)"))
        elif promoted and run.health.get(promoted) is not None and run.health[promoted].eligible():
            self._switch_to(run, promoted, (R_MANUAL, f"{promoted} made the main one by the user"))
        # 5. the front
        if self._ensure_front(run):
            self.w._fails.pop(cid, None)
            self.w._retry_at.pop(cid, None)
        self._probe_parallel(run)

    def _probe_parallel(self, run: _Run) -> None:
        """"Резервный узел": the health of the parallel members as the ACTIVE unit sees them (its par-* probe
        inbounds) -> STATE "par" (chains_watcher._probe_parallel), in a thread - keep() never waits for it."""
        ur = run.units.get(run.active or "") if run.active else None
        ports = dict(ur.par_ports) if ur is not None and ur.par_ports else {}
        probe = getattr(self.w, "_probe_parallel", None)
        if probe is None:
            return
        if not ports:
            probe(run.cid, {})
            return
        unit = run.active                          # hop 1 of these levels is the active unit's own list (donor key)
        if getattr(run, "par_probing", False):
            return
        now = self.w.clock()                       # every PROBE_EVERY_S, not every keep (18.11.2026)
        if not self._is_due(getattr(run, "par_probed_at", None), now, self.reserve_every_s):
            return
        run.par_probed_at = now
        run.par_probing = True

        def work():
            try:
                try:
                    probe(run.cid, ports, unit=unit)
                except TypeError:                  # a watcher without donors
                    probe(run.cid, ports)
            finally:
                run.par_probing = False
        threading.Thread(target=work, daemon=True, name=f"par-probe-{run.cid}").start()

    # ── exclusive bridges (BridgeClaims, decision of the user 17.11.2026) ──
    def _who(self, run: _Run, uid: str) -> str:
        name = str((run.chain or {}).get("name") or "") or run.cid
        return f"{name} ({run.cid}/{uid})" if uid else f"{name} ({run.cid})"

    def _claim(self, run: _Run, chain: dict, uid: str, sid: str, steal: bool = True) -> tuple:
        """Unit `uid` claims bridge `sid` (its rank: the main node / manual hop / active unit). An evicted owner is
        logged here; it leaves the bridge by itself (its next keep / tick: killswitch + re-pick)."""
        if not sid:
            return False, None
        if not _claims_on(chain):
            return True, None
        try:
            hop = chains_failover.unit_hop(chain, uid)
        except KeyError:
            hop = (chain.get("hops") or [{}])[0]
        shared = _shared_vless_ok(chain, sid, run.nodes)
        got, other = self.claims.claim(sid, run.cid, uid, self._who(run, uid),
                                       claim_rank(chain, hop, run.active == uid), steal=steal, shared=shared)
        if got and other is not None:
            self.log(f"{run.cid}: {uid}: bridge {sid} was held by {other.who} too - it stays with {uid} (the main node"
                     f" / a manual hop / the active unit outranks); {other.who} re-picks; reason={R_BRIDGE_TAKEN}")
        elif not got and other is not None and steal and manual_hop(hop):
            key = f"shared:{sid}:{other.cid}/{other.uid}"
            if run.repick_said.get(f"{uid}#claim") != key:
                run.repick_said[f"{uid}#claim"] = key
                self.log(f"{run.cid}: {uid}: its manual bridge {sid} is held by {other.who} - a manual hop rides it"
                         f" anyway (it never re-picks); reason={R_BRIDGE_TAKEN}")
        return got, other

    def _held(self, cid: str, uid: str, sid: str) -> tuple:
        """(True, None) - (cid, uid) holds `sid` now; (False, the holder | None)."""
        run = self.runs.get(cid)
        if run is not None and run.chain and not _claims_on(run.chain):
            return True, None
        holders = self.claims.holders(sid)
        if any((c.cid, c.uid) == (cid, uid) for c in holders):
            return True, None
        return False, (holders[0] if holders else None)

    def _lost(self, run: _Run, ur: _Unit) -> Optional[_Claim]:
        """Another owner holds the bridge of this (auto) unit now (it outranked it): that holder, else None."""
        if not ur.ref:
            return None
        got, other = self._held(run.cid, ur.uid, ur.ref)
        if got or other is None or manual_hop(_unit_hop(run.chain, ur.uid)):
            return None
        return other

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
            extra["bridge_dests"] = {b["ni"]: list(b.get("unit_dests") or b["dests"])}
        upar = self._unit_par(run, ur)
        if upar:
            extra["parallel_urls"] = [
                f"{i}:main:{sid}:{u}" if (i == 0 and j == 0 and sid == _MAIN_PAR_ID) else f"{i}:{sid}:{u}"
                for i, items in sorted(upar.items())
                for j, (sid, u) in enumerate(items)
            ]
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
                    "node server": str(b.get("unit_dests") or b.get("dests") or ""),
                    # "Резервный узел": hops 2..N shared + hop 1 of THIS unit (its own list)
                    "parallel": hashlib.sha256("\n".join(
                        f"{i}:main:{sid}:{u}" if (i == 0 and j == 0 and sid == _MAIN_PAR_ID) else f"{i}:{sid}:{u}"
                        for i, items in sorted(self._unit_par(run, ur).items())
                        for j, (sid, u) in enumerate(items)).encode("utf-8")).hexdigest()[:8],
                    "killswitch": "on" if ur.kill else "off"})
        return out

    @staticmethod
    def _unit_par(run: _Run, ur: _Unit) -> dict:
        """{hop index: [(sid, url | "socket:<port>")]} of the unit's xray: hops 2..N - shared by every unit, hop 1 - the
        unit's own reserve list (run.build "par1", chains_failover.unit_parallel; 18.11.2026 third round)."""
        b = run.build or {}
        out = {int(i): list(items) for i, items in (b.get("parallel") or {}).items() if int(i) != 0 and items}
        own = (b.get("par1") or {}).get(ur.uid)
        if own:
            out[0] = list(own)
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
            kw["bridge_dests"] = {b["ni"]: list(b.get("unit_dests") or b["dests"])}
        par_ports: dict = {}
        upar = self._unit_par(run, ur)
        if upar:                                 # "Резервный узел" in parallel with any hop (hop 1: next to ur.ref)
            run_par: dict = {}
            for i, items in sorted(upar.items()):
                items = [(sid, url) for sid, url in items if not (i == 0 and sid == ur.ref)]   # never its own bridge
                if not items:
                    continue
                p0 = self.rt.free_port()
                members = [(sid, url, self.rt.free_port()) for sid, url in items]
                spec: dict = {"probe": p0, "members": [(url, pp) for _s, url, pp in members]}
                if i == 0 and items[0][0] == _MAIN_PAR_ID:
                    spec["parallel_main"] = True
                run_par[i] = spec
                ref = ur.ref if i == 0 else str(((run.chain.get("hops") or [])[i] or {}).get("ref") or "")
                par_ports[i] = [(ref, p0)] + [(sid, pp) for sid, _u, pp in members]
            if run_par:
                kw["parallel"] = run_par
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
        ur.par_ports = par_ports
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
        par_cfg = self._par_cfg(run)
        sig = _front().front_signature(run.port, run.bridge or None, b.get("dests"), par_cfg)
        parts = {"public port": run.port, "public bridge port": run.bridge or 0,
                 "node server": ",".join(sorted(f"{h}:{p}" for h, p in (b.get("dests") or [])))}
        if par_cfg is not None:
            parts["parallel"] = f"main node :{run.par_main_port}" if run.par_main_port else "bridge only"
        if (_alive(run.front) and run.front_sig == sig and run.api_port and self._sync_front(run, cover)
                and self._sync_par(run)):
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
        if par_cfg is not None:
            par_cfg = dict(par_cfg, bridge=active)
        try:
            api = self.rt.free_port()
            if par_cfg is None:
                cfg = _front().build_front_config(run.port, units, active, api, run.bridge or None, b.get("dests"))
            else:
                cfg = _front().build_front_config(run.port, units, active, api, run.bridge or None, b.get("dests"),
                                                  parallel=par_cfg)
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
        run.par_bridge = (active, run.units[active].bridge_port) if (
            par_cfg is not None and active and active in run.units) else None
        run.main_in_front = bool(par_cfg is not None and par_cfg.get("main") and run.par_main_port)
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

    # ── "Главный ∥ мост" (parallel mode) ──
    def _main_port_of(self, data: dict, chain: dict) -> tuple:
        """(the main node's socket port | 0, why none): 0 when the System TUN is off / has no main node, or when the
        main node rides this chain's own node NOW (system_tun_current_sids) - via-main would loop into itself."""
        if self._main_port is not None:
            try:
                got = self._main_port(data, chain)
            except Exception as e:
                return 0, f"{type(e).__name__}: {e}"
            if isinstance(got, tuple):
                return int(got[0] or 0), str(got[1] if len(got) > 1 else "")
            return int(got or 0), "" if got else "no main node"
        try:
            if not chains_model.system_tun_on():
                return 0, "System TUN is off"
            main_fn = getattr(chains_model, "chains_main_chain", None) or chains_model.system_tun_chain
            mc = main_fn(data)
            if mc is None:
                return 0, "no main node"
            node = str(chain.get("node") or "")
            if not node:                         # an ordinary chain (18.11.2026): the ref of its node hop
                ni = chains_model.node_index(chain)
                node = str((chain.get("hops") or [{}])[ni].get("ref") or "") if ni else ""
            if node and node in chains_model.system_tun_current_sids(data):
                return 0, f"the main node rides this chain's node {node} (a loop)"
            has_w_main = (
                callable(getattr(type(self.w), "_chains_main_port", None))
                or callable(getattr(self.w, "__dict__", {}).get("_chains_main_port"))
            )
            port_fn = (
                self.w._chains_main_port if has_w_main
                else (getattr(chains_model, "chains_main_port", None) or chains_model.system_tun_port)
            )
            mport = int(port_fn() or 0)
            if chains_model.main_slot(mc) == 1 and chains_model.chains_main_slot() == 2 and int(mc.get("port") or 0) > 0:
                mport = int(mc.get("port"))
            return mport, ""
        except Exception as e:
            return 0, f"{type(e).__name__}: {e}"

    def _par_cfg(self, run: _Run) -> Optional[dict]:
        """The `parallel` of chain_front.build_front_config / front_signature (None - the mode is off)."""
        if not run.parallel or not run.bridge:
            return None
        return {"main_port": run.par_main_port, "main": bool(run.par_main_port) and run.main_in_front,
                "bridge": run.active}

    def _par_api(self, name: str):
        """chain_front.set_par_bridge / set_via_main - of the injected handler when it has them (tests)."""
        if self._handler is not None:
            return getattr(self._handler, name, None)
        return getattr(_front(), name)

    def _sync_par(self, run: _Run) -> bool:
        """Parallel mode: the bridge participant of the running front follows the active unit (`ado` of the new one,
        then `rmo` of the old one; no active unit - the old one stays while its unit exists: the observatory keeps a
        dead one out). False - the API failed (restart the front)."""
        if not run.parallel or not run.bridge or run.front is None:
            return True
        cur = run.par_bridge
        uid = run.active if run.active in run.units else (cur[0] if cur and cur[0] in run.units else None)
        want = (uid, run.units[uid].bridge_port) if uid else None
        if want == cur:
            return True
        fn = self._par_api("set_par_bridge")
        if fn is None:
            run.par_bridge = want
            return True
        try:
            ok = bool(fn(self.xray(), run.api_port, want[0] if want else None, want[1] if want else 0,
                         cur[0] if cur else None))
        except Exception:
            ok = False
        if not ok:
            det = self._api_detail(self._handler or _front())
            run.front_why = f"reason={R_API}: parallel bridge participant -> {uid or 'none'} failed" + (
                f": {det}" if det else "")
            self.log(f"{run.cid}: parallel: bridge participant {cur[0] if cur else 'none'} -> {uid or 'none'}"
                     " failed - the front restarts" + (f": {det}" if det else ""))
            return False
        run.par_bridge = want
        self.log(f"{run.cid}: parallel: bridge participant {cur[0] if cur else 'none'} -> {uid or 'none'}"
                 " (api ado / rmo, no restart; via-main untouched)")
        return True

    def _main_health(self, run: _Run, ok: bool, ms: Optional[int]) -> None:
        """Parallel mode: one probe of the main node through its socket. Out of the running front: MAIN_FAILS_OUT
        failures in a row, the first of them FAIL_SPAN_S old. Back in: MAIN_OKS_IN passed in a row and at least
        main_hold s out (the hold doubles on every new exit within MAIN_FLAP_S, up to MAIN_HOLD_MAX_S)."""
        now = self.w.clock()
        if ok:
            run.main_fails, run.main_fail_since, run.main_ok, run.main_ms = 0, None, True, ms
            if run.main_in_front:
                run.main_oks = 0
                return
            run.main_oks += 1
            held = run.main_out_at is None or now - run.main_out_at >= run.main_hold
            if run.main_oks < self.main_oks_in or not held:
                return
            if self._set_main(run, run.par_main_port):
                run.main_in_front, run.main_oks = True, 0
                self.log(f"{run.cid}: parallel: the main node answers again ({ms} ms, {self.main_oks_in} probes in a"
                         f" row) - via-main back in the front")
            return
        run.main_oks = 0
        run.main_fails += 1
        run.main_ms = None
        if run.main_fail_since is None:
            run.main_fail_since = now
        if run.main_fails < MAIN_FAILS_OUT or (self.fail_span_s > 0 and now - run.main_fail_since < self.fail_span_s):
            return
        run.main_ok = False
        if run.main_in_front and self._set_main(run, 0):
            run.main_in_front = False
            flap = run.main_out_at is not None and now - run.main_out_at < MAIN_FLAP_S
            run.main_hold = min(MAIN_HOLD_MAX_S, run.main_hold * 2) if flap else self.main_hold_s
            run.main_out_at = now
            code, text = self._probe_fail(run.par_main_port)
            self.log(f"{run.cid}: parallel: the main node :{run.par_main_port} failed {run.main_fails} probes -"
                     f" via-main out of the front for at least {int(run.main_hold)} s (the bridge carries alone);"
                     f" reason={code}: {text}")

    def _set_main(self, run: _Run, port: int) -> bool:
        """via-main into (`port`) / out of (0) the running front. False - the API failed (tried again next tick)."""
        if run.front is None or not run.api_port:
            return False
        fn = self._par_api("set_via_main")
        if fn is None:
            return True
        try:
            ok = bool(fn(self.xray(), run.api_port, int(port or 0) or None))
        except Exception:
            ok = False
        if not ok:
            det = self._api_detail(self._handler or _front())
            self.log(f"{run.cid}: parallel: api {'ado' if port else 'rmo'} via-main failed"
                     + (f": {det}" if det else ""))
        return ok

    def main_alive(self, run: _Run) -> bool:
        """Parallel mode: the main node carries the node's traffic now (in the front and not failed)."""
        return bool(run.parallel and run.par_main_port and run.main_in_front and run.main_ok is not False)

    def _par_state(self, run: _Run) -> Optional[dict]:
        """The live state of both paths (STATE "parallel"; None - the mode is off): main - the main node's socket,
        bridge - the bridge participant (its unit's health). Also covers ordinary sub-chain chains (`not run.bridge`)
        whose hop-1 level runs `parallel_main` inside each unit's xray."""
        if run.parallel:
            uid = run.par_bridge[0] if run.par_bridge else None
            h = run.health.get(uid) if uid else None
            b_alive = None if h is None or (h.ok is None and not h.kill) else bool(h.eligible() and h.ok)
            return {"main": {"alive": run.main_ok if run.par_main_port else False, "ms": run.main_ms,
                             "port": run.par_main_port or None, "in_front": run.main_in_front,
                             "off": run.par_main_why or None},
                    "bridge": {"alive": b_alive, "ms": h.ms if h is not None and b_alive else None, "unit_id": uid}}
        if run.bridge or not (run.chain and chains_model.parallel_main(run.chain)):
            return None
        uid = run.active or (run.order[0] if run.order else None)
        par1 = ((run.build or {}).get("par1") or {}).get(uid or "") or []
        mport = 0
        if par1 and par1[0][0] == _MAIN_PAR_ID:
            try:
                mport = int(str(par1[0][1]).split(":", 1)[1])
            except (ValueError, IndexError):
                mport = 0
        try:
            st = self.w.state_of(run.cid) if hasattr(self.w, "state_of") else {}
        except Exception:                                  # noqa: BLE001
            st = {}
        par0 = (st.get("par") or {}).get("0") or []
        main_row = next((r for r in par0 if isinstance(r, dict) and r.get("sid") == _MAIN_PAR_ID), None)
        own_row = par0[0] if par0 and isinstance(par0[0], dict) else None
        if main_row is not None:
            if not mport:
                try:
                    has_w_main = (
                        callable(getattr(type(self.w), "_chains_main_port", None))
                        or callable(getattr(self.w, "__dict__", {}).get("_chains_main_port"))
                    )
                    port_fn = (
                        self.w._chains_main_port if has_w_main
                        else (getattr(self.w, "system_tun_port", None)
                              or getattr(chains_model, "chains_main_port", None)
                              or chains_model.system_tun_port)
                    )
                    mport = int(port_fn() or 0)
                except Exception:                          # noqa: BLE001
                    mport = 0
            main_ok = bool(main_row.get("ok"))
            own_ok = bool(own_row.get("ok")) if own_row is not None else None
            return {
                "main": {"alive": main_ok, "ms": main_row.get("ms") if main_ok else None,
                         "port": mport or None, "in_front": True, "off": None},
                "bridge": {"alive": own_ok, "ms": own_row.get("ms") if own_ok else None, "unit_id": uid},
            }
        if not mport:
            return None
        h = run.health.get(uid) if uid else None
        b_alive = None if h is None or (h.ok is None and not h.kill) else bool(h.eligible() and h.ok)
        return {
            "main": {"alive": None, "ms": None, "port": mport, "in_front": True, "off": None},
            "bridge": {"alive": b_alive, "ms": h.ms if h is not None and b_alive else None, "unit_id": uid},
        }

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
            # parallel mode: the node's bridge is not in block while via-main is in the front
            if run.front_target is None and not (run.parallel and run.main_in_front):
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
            # Node hop occupied by another chain or put on Watcher pause/stoplist: wake Watcher at once to repick
            # a free node from the hop's pool instead of letting units thrash on a dead/stolen exit node.
            if run.node:
                nsid = str(run.node[0] or "")
                ni = chains_model.node_index(run.chain or {})
                nh = (run.chain.get("hops") or [])[ni] if ni and ni < len(run.chain.get("hops") or []) else {}
                can_rp = bool(ni) and chains_model._picks_itself(nh) and not chains_model._is_service_exit(run.chain, ni)
                if nsid and can_rp:
                    nobj = next((x for x in (run.nodes or []) if str(x.get("sid") or "") == nsid), None)
                    cb = chains_model.chain_bridge_of(nobj) if nobj is not None else None
                    cb_other = bool(cb and cb.get("chain") != cid and str(cb.get("chain")) not in self.w.held)
                    nh_hold = bool(chains_model.watcher_hold(nsid))
                    if (cb_other or nh_hold) and run.node_repick_wake != nsid:
                        run.node_repick_wake = nsid
                        self.w._retry_at.pop(cid, None)
                        with self.w._lock:
                            self.w._force.add(cid)
                        self.w.wake()
            for ur in list(run.units.values()):         # its bridge went to an owner that outranks it: re-pick
                h = run.health.get(ur.uid)
                other = self._lost(run, ur) if h is not None and not h.kill else None
                if other is not None:
                    why = f"мост {ur.ref} занят: {other.who} - подбирает другой"
                    self.log(f"{cid}: {ur.uid} killswitch; reason={R_BRIDGE_TAKEN}: its bridge {ur.ref} went to"
                             f" {other.who} (it outranks) - a free bridge is re-picked")
                    self._killswitch(run, ur, h, why, diag=(R_BRIDGE_TAKEN, why, False))
            for ur in run.units.values():               # a unit xray that exited by itself: logged once
                if ur.proc is not None and not ur.exit_logged and not _alive(ur.proc):
                    ur.exit_logged = True
                    code = _exit_code(ur.proc)
                    run.why[ur.uid] = (R_PROC_EXIT, f"its xray exited (code {code})")
                    self.log(f"{cid}: {ur.uid} xray process exited (code {code})"
                             + (" - the ACTIVE unit" if ur.uid == run.active else "")
                             + f" - restarted by the next keep; reason={R_PROC_EXIT}")
            now = self.w.clock()
            todo = [(ur.uid, self._probe_port(run, ur)) for ur in run.units.values()
                    if _alive(ur.proc) and not run.health.get(ur.uid, chains_failover.UnitHealth("")).kill
                    and self._due(ur.probed_at, run.health.get(ur.uid), now,
                                  self.probe_every_s if ur.uid == run.active else self.reserve_every_s)]
            target = run.target
            # "Главный ∥ мост": the main node is probed through its socket with the same target (its path to the
            # node's server); one probe serves every chain that asks within SHARED_TTL_S
            mport = int(run.par_main_port or 0) if run.parallel and _alive(run.front) else 0
            if mport and run.main_fails == 0 and run.main_in_front and not self._is_due(run.main_probed_at, now):
                mport = 0
            if mport:
                run.main_probed_at = now
            todo = [(uid, p) for uid, p in todo if p]
            for uid, _p in todo:
                run.units[uid].probed_at = now
            run.probed_now = bool(todo or mport)
        res = self._many([p for _u, p in todo] + ([mport] if mport else []), target,
                         shared=(mport,) if mport else ())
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
                if not ok and uid == run.active and uid not in warming:
                    self._reserves_now(run, uid)            # the trigger: the reserves are needed - probed now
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
                if chains_failover.record(h, ok, ms, now=self.w.clock(), span=self.fail_span_s):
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
                    if code != R_PROC_EXIT and ur.ref:
                        corr_fn = getattr(self.w, "_on_unit_hop1_e2e_fail", None)
                        if callable(corr_fn):
                            try:
                                corr_fn(cid, str(ur.ref))
                            except Exception:                  # noqa: BLE001
                                pass
            if mport and run.parallel and mport == run.par_main_port:
                m_res = res.get(mport, (False, None))
                if not m_res[0]:
                    self._reserves_now(run, "")             # the main node fails: the bridge units are needed
                self._main_health(run, *m_res)
            self._drained(run)
            self._choose(run)
            self._donor_tick(run)
            self._node_watch(run)
            self._dup_watch(run)
            self._publish(run)
        sv_tick = getattr(self.w, "_shared_vless_tick", None)
        if sv_tick is not None:
            try:
                sv_tick(cid)
            except Exception as e:                          # noqa: BLE001 - never costs the tick
                self.log(f"{cid}: shared_vless: {type(e).__name__}: {e}")

    def _donor_tick(self, run: _Run) -> None:
        """(г) the donor "вне очереди" (RESERVE2_DONOR_CONTRACT.md §2.3) of a front chain: hop 1 is dead when no unit
        of the front is eligible; after DONOR_HOLD_S the watcher gives the main unit a donor (the last member of its
        own hop-1 list, while its bridge runs) - the main unit is opened (killswitch off, probed as usual: eligible
        when the path through the donor answers). Another unit eligible for DONOR_RELEASE_S - the donor goes; the main
        unit in its killswitch again with the donor (no unit eligible DONOR_HOLD_S) - the next donor (rule 2)."""
        fn = getattr(self.w, "_donor_units", None)
        if fn is None or not run.order:
            return
        main = run.order[0]
        h, ur = run.health.get(main), run.units.get(main)
        dead = not any(x.eligible() for x in run.health.values())
        other = any(x.eligible() for uid, x in run.health.items() if uid != main)
        try:
            try:
                got = fn(run.cid, main, dead, other, bool(ur is not None and ur.via),
                         main_kill=bool(h is not None and h.kill))
            except TypeError:                    # a watcher without the rotation of a unit's donor
                got = fn(run.cid, main, dead, other, bool(ur is not None and ur.via))
        except Exception as e:                   # noqa: BLE001 - never costs the chain
            self.log(f"{run.cid}: donor: {type(e).__name__}: {e}")
            return
        if got and h is not None and h.kill:
            h.kill, h.fails, h.ok, h.error, h.fail_since = False, 0, None, "", None
            self.log(f"{run.cid}: {main} opened with the donor {got.get('sid')} of hop 1 (no unit was eligible);"
                     " reason=donor")

    def _donor_open(self, cid: str, uid: str) -> bool:
        """Unit `uid` has the donor of hop 1 now (Watcher._donor_of, key "u:<uid>")."""
        fn = getattr(self.w, "_donor_of", None)
        try:
            return bool(fn is not None and fn(cid, f"u:{uid}") is not None)
        except Exception:                                  # noqa: BLE001
            return False

    def _warming(self, run: _Run, failed: list) -> set:
        """The units of `failed` whose failure is not counted: within warmup_s of the runner's start, the unit has
        never answered yet (`last_ok is None`), and its own bridge (hop 1, its local socket) does not answer
        generate_204 either - the pool is still starting. A unit that already worked once, a bridge that answers,
        or the end of the warm-up: counted as usual."""
        if not failed or self.warmup_s <= 0 or run.born is None or self.w.clock() - run.born >= self.warmup_s:
            return set()
        with run.lock:
            via = {uid: run.units[uid].via for uid in failed
                   if uid in run.units and run.units[uid].via and run.units[uid].last_ok is None}
        if not via:
            return set()
        res = self._many(list(via.values()), ("probe", 0))
        return {uid for uid, p in via.items() if not res.get(int(p), (False, None))[0]}

    def _is_due(self, at: Optional[float], now: float, every: Optional[float] = None) -> bool:
        every = self.probe_every_s if every is None else float(every)
        return at is None or every <= 0 or now - at >= every

    def _due(self, at: Optional[float], h, now: float, every: Optional[float] = None) -> bool:
        """A unit is probed: its last probe failed / it has no verdict yet (every tick until decided) or its last
        passed probe is `every` old (the active one PROBE_EVERY_S, a reserve RESERVE_EVERY_S)."""
        if h is None or h.fails or h.ok is not True:
            return True
        return self._is_due(at, now, every)

    @staticmethod
    def _reserves_now(run: _Run, failed: str) -> None:
        """Trigger (19.11.2026): the active unit / the main node failed a probe - every other unit is probed on the
        next tick (its verdict may be RESERVE_EVERY_S old) and so are the parallel members."""
        for ur in run.units.values():
            if ur.uid != failed:
                ur.probed_at = None
        run.par_probed_at = None
        run.kick.set()

    def _steady(self, run: _Run) -> bool:
        """Nothing to decide: every running unit up and decided, the front routes to the active one, no node
        watch, no re-pick, warm-up over, the main node (parallel) in the front and answering - the idle tick."""
        try:
            if run.stop.is_set() or not _alive(run.front) or not run.active or run.down_since is not None:
                return False
            if run.node_watch is not None or run.node_pending or run.repicking:
                return False
            if run.born is not None and self.warmup_s > 0 and self.w.clock() - run.born < self.warmup_s:
                return False
            if run.parallel and run.par_main_port and (not run.main_in_front or run.main_fails
                                                       or run.main_ok is not True):
                return False
            if run.dup_argv is not None and run.dup_proc is None:
                return False
            for ur in run.units.values():
                h = run.health.get(ur.uid)
                if h is None or h.kill or h.fails or h.ok is not True or not _alive(ur.proc):
                    return False
                if ur.drain_until is not None:
                    return False
            return True
        except Exception:                                  # noqa: BLE001 - when in doubt: the fast tick
            return False

    def _shared_measure(self, port: int, target) -> tuple:
        """One probe of `port` + `target` for every chain asking within SHARED_TTL_S (the main node :1888 is probed
        by every parallel chain): the first asks, the others wait for it and take its result."""
        if self.shared_ttl_s <= 0:
            return self.measure(port, target)
        key = (int(port), repr(target))
        with self._shared_lock:
            ent = self._shared.setdefault(key, [None, None, threading.Lock()])
        with ent[2]:
            now = self.w.clock()
            if ent[0] is not None and ent[1] is not None and now - ent[0] < self.shared_ttl_s:
                return ent[1]
            res = self.measure(port, target)
            ent[0], ent[1] = self.w.clock(), res
            return res

    def _many(self, ports: list, target, workers: int = WORKERS, shared: tuple = ()) -> dict:
        ports = [int(p) for p in dict.fromkeys(ports) if p]
        if not ports:
            return {}
        shared = {int(p) for p in shared if p}

        def one(p):
            return self._shared_measure(p, target) if p in shared else self.measure(p, target)
        if len(ports) == 1 or not self.threads:
            return {p: one(p) for p in ports}
        # 19.11.2026: the shared pool (_many_pool) instead of a new one per call - at most `workers` of this call at
        # once (a window as max_workers was), every port waited for, the results in the order of `ports`, the first
        # failure in that order raised (as ex.map did)
        limit = max(1, min(int(workers or 1), len(ports)))
        futs: dict = {}
        running: set = set()
        left = iter(ports)
        pool = _many_pool()
        for p in left:
            try:
                f = pool.submit(one, p)
            except RuntimeError:                   # the pool was shut down meanwhile (mod stop): a fresh one
                pool = _many_pool()
                f = pool.submit(one, p)
            futs[p] = f
            running.add(f)
            if len(running) >= limit:
                _done, running = wait(running, return_when=FIRST_COMPLETED)
        wait(running)
        return {p: futs[p].result() for p in ports}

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
                h.kill, h.fails, h.error, h.ok, h.fail_since = False, 0, "", True, None     # eligible again (choose_active keeps it)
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
                h.kill, h.fails, h.error, h.ok, h.fail_since = False, 0, "", True, None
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
        # "Главный ∥ мост": only the bridge participant follows (via-main untouched, no restart)
        if run.parallel and run.front is not None and not self._sync_par(run):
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
                run.order = [u["id"] for u in chains_failover.front_units(stored)] or run.order
        node = run.node
        if node and node[2] in UDP_NODES and not restarted:
            run.node_watch = self.w.clock() + NODE_WATCH_S
            run.node_watch_why = f"the switch {old} -> {new}"
        ur_new = run.units.get(new)
        h_new = run.health.get(new)
        if ur_new is not None and ur_new.ref and h_new is not None and h_new.eligible():
            donor_of = getattr(self.w, "_donor_of", None)
            has_donor = bool(donor_of is not None and donor_of(run.cid, f"u:{new}") is not None)
            if not has_donor:
                arm_sid = ur_new.ref
                st_now = self.w.state_of(run.cid) if hasattr(self.w, "state_of") else {}
                par0 = (st_now.get("par") or {}).get("0") or []
                act_par = next((r for r in par0 if isinstance(r, dict) and r.get("active")), None)
                if act_par is not None:
                    if act_par.get("donor"):
                        arm_sid = ""
                    elif act_par.get("ok") is True and act_par.get("sid"):
                        arm_sid = str(act_par.get("sid") or "")
                    elif act_par.get("ok") is False:
                        arm_sid = ""
                on_sw = getattr(self.w, "_on_subchain_switch", None)
                if arm_sid and on_sw is not None:
                    try:
                        on_sw(run.cid, new, arm_sid)
                    except Exception as e:                      # noqa: BLE001 - never costs the switch
                        self.log(f"{run.cid}: shared_vless subchain switch: {type(e).__name__}: {e}")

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
        ok, _ms = self.measure(run.node[1], ("node",), PROBE_S)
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
        ev = threading.Event()
        run.repick_events[uid] = ev

        def work():
            try:
                while not run.stop.is_set():
                    if self.repick(run.cid, uid):
                        return
                    ev.wait(REPICK_S)
                    ev.clear()
                    if run.stop.is_set():
                        return
            finally:
                with run.lock:
                    run.repicking.discard(uid)
                    if run.repick_events.get(uid) is ev:
                        run.repick_events.pop(uid, None)
        threading.Thread(target=work, daemon=True, name=f"chains-repick-{run.cid}-{uid}").start()

    def wake_repicks(self, run: _Run, clear_bad_sid: str = "") -> None:
        """Wake the front loop and any sleeping repick workers of `run`; start repicks for idle killed units."""
        with run.lock:
            if clear_bad_sid:
                for marks in list(run.bad.values()):
                    if isinstance(marks, dict):
                        marks.pop(clear_bad_sid, None)
            run.kick.set()
            run.repick_wake.set()
            for ev in list(run.repick_events.values()):
                ev.set()
            for uid, uh in list(run.health.items()):
                if uh.kill and uid not in run.repicking:
                    self._start_repick(run, uid)

    def _start_more(self, run: _Run, uid: str, full: list, bad: set) -> None:
        """Lean startup (chains_model.lean_reserve, 16.11.2026): the Watcher keeps up only the bridges the units ride
        and a few spares, so when no running bridge of the unit's pool works, the next stopped candidates of the
        pool (not refused lately, never tried ones first, in pool order) are started through the host
        (Watcher._start_stopped) - chains_model.ON_DEMAND_START per round; while one of them is not shown running
        yet (ON_DEMAND_GAP_S) no more are started; the next re-pick measures them once NODE_LIST shows them running.
        Off (lean off) - nothing: the Watcher keeps the whole pool up."""
        try:
            if chains_model.lean_reserve() is None:
                return
        except Exception:
            return
        start = getattr(self.w, "_start_stopped", None)
        if start is None:
            return
        now = self.w.clock()
        od = self.__dict__.setdefault("_on_demand_at", {})      # sid -> clock of its on-demand start
        stopped = [(c["sid"], int(c["port"]), False) for c in full
                   if not c["running"] and c["port"] and c["sid"] not in bad]
        recent = {s for s, at in od.items() if now - at < ON_DEMAND_GAP_S}
        if any(s in recent for s, _p, _r in stopped):
            return                                  # started a moment ago, NODE_LIST does not show it running yet
        # never tried ones first (a node that would not come up is not tried again before the others)
        want = sorted(stopped, key=lambda x: x[0] in od)[:chains_model.ON_DEMAND_START]
        if not want:
            return
        # booked (stopped later when no one uses it), at most ON_DEMAND_MAX unused at once (chains_on_demand)
        admit = getattr(self.w, "_od_admit", None)
        if admit is not None:
            ok = {w[0] for w in admit(want, run.nodes, f"{run.cid}/{uid}")}
            want = [w for w in want if w[0] in ok]
            if not want:
                return
        for s, _p, _r in want:
            od[s] = now
        self.log(f"{run.cid}: {uid}: no working running bridge in its pool - starting on demand:"
                 f" {', '.join(s for s, _p, _r in want)}; reason={R_POOL_EMPTY}")
        try:
            start(run.chain, want, run.nodes, run.apps)
        except Exception as e:
            self.log(f"{run.cid}: {uid}: on-demand start: {type(e).__name__}: {e}")

    def repick(self, cid: str, uid: str) -> bool:
        """One try for a unit in killswitch: True - a working bridge was found and the end-to-end probe passed (the
        killswitch is off), or the unit is gone / not in killswitch. The bridges its sweep reserved are released
        when it ends (the one it took stays claimed)."""
        try:
            return self._repick(cid, uid)
        finally:
            self.claims.unreserve(cid, uid)

    def _repick(self, cid: str, uid: str) -> bool:
        run = self.runs.get(cid)
        if run is None:
            return True
        with run.lock:
            h, ur = run.health.get(uid), run.units.get(uid)
            if h is None or ur is None or not h.kill:
                return True
            chain, nodes, apps, target = run.chain, run.nodes, run.apps, run.target
            now = self.w.clock()
            bad = {s for s, at in (run.bad.get(uid) or {}).items() if now - at < BAD_S}
            # the bridges every other unit / chain holds (its own units too, in killswitch as well): never taken
            # (BridgeClaims, decision of the user 17.11.2026); Main/Reserve may share VLESS proxies when enabled;
            # Main (tier 0) ignores Reserve (tier 2) claims and sweep reservations
            shared_sids = _shared_vless_sids(chain, nodes)
            ur_rank = claim_rank(chain, _unit_hop(chain, uid), run.active == uid)
            busy = self.claims.busy_set(cid, uid, shared_sids=shared_sids, rank=ur_rank) if _claims_on(chain) else set()
            mine = ur.ref if self._held(cid, uid, ur.ref)[0] else ""
            hold = _unit_hold(chain, uid)            # its own bridge held by the Watcher: out of its pool (19.11.2026)
        held: list = []
        try:
            try:
                data = self.w.load()        # the bridges of the other chains (exclusive favorites bridges)
            except Exception:
                data = None
            # the pool of THIS unit's hop 1 (10.11.2026); exclusive favorites, never Russia / Belarus
            raw = [c for c in chains_failover.bridge_pool(chain, nodes, apps, data, uid=uid, keep_taken=mine)
                   if c["port"]]
            full = [c for c in raw if c["sid"] not in busy]
            held = [c for c in raw if c["sid"] in busy]
            pool = [c for c in full if c["running"]]
        except Exception as e:
            self.log(f"{cid}: {uid}: pool: {e}")
            pool = full = []
        if not pool:
            resv_others = (self.claims.reserved_by_others(cid, uid, shared_sids=shared_sids, rank=ur_rank)
                           if _claims_on(chain) else set())
            if not (resv_others & {c["sid"] for c in held if c["running"]}):
                self._start_more(run, uid, full, bad)
                with run.lock:
                    if held and not full:
                        h.error = f"killswitch: {ALL_BUSY} ({len(held)}) - ждёт свободный" + (
                            f"; {ur.ref}: {hold} - вне пула до снятия блока" if hold else "")
                        self._say(run, uid, f"{R_POOL_EMPTY}:busy",
                                  f"{cid}: {uid} repick: all {len(held)} bridges of its pool are held by other chains /"
                                  f" units - none taken, stays in killswitch; reason={R_POOL_EMPTY}")
                    else:
                        why_rejected = ""
                        if not hold and not full and not held and ur.ref:
                            why_rejected = chains_failover.bridge_reject_reason(
                                chain, ur.ref, nodes, apps, data, uid=uid, keep_taken=mine
                            )
                        h.error = "killswitch: нет живого моста в пуле" + (
                            f" ({len(held)} заняты другими цепочками - запускает свободные)" if held else "") + (
                            f"; {ur.ref}: {hold} - вне пула до снятия блока" if hold else "") + (
                            f"; {why_rejected}" if why_rejected else "")
                        self._say(run, uid, R_POOL_EMPTY, f"{cid}: {uid} repick: no running free bridge in its pool"
                                                          + (f" ({len(held)} held by other chains / units)" if held
                                                             else "")
                                                          + (f" ({why_rejected})" if why_rejected else "")
                                                          + f"; reason={R_POOL_EMPTY}")
                return False
        # a server target: the handshake through the candidate's own socket; else generate_204 through it
        cand_target = target if target and target[0] == "server" else ("probe", 0)
        # Main/Reserve shared VLESS preference: signaled Reserve / working peer VLESS proxies tried before full sweep
        preferred: list[str] = []
        pref_fn = getattr(self.w, "_preferred_vless_sids", None)
        if pref_fn is not None:
            try:
                preferred = list(pref_fn(cid, data=data, nodes=nodes) or [])
            except Exception:                              # noqa: BLE001 - never costs the repick
                preferred = []
        pref_rank = {s: idx for idx, s in enumerate(preferred)}
        cooled_sids: set[str] = set()
        cooled_fn = getattr(self.w, "_cooled_down_hop1_sids", None)
        if callable(cooled_fn):
            try:
                cooled_sids = set(cooled_fn() or ())
            except Exception:                              # noqa: BLE001
                cooled_sids = set()
        bad_or_cooled = bad | cooled_sids
        # its own bridge first, alone: answers - no sweep of the whole pool (17.11.2026)
        own = next((c for c in pool if int(c["port"]) == int(ur.via or 0) and c["sid"] not in bad_or_cooled), None)
        good = []
        if own is not None:
            ok, ms = self.measure(int(own["port"]), cand_target)
            if ok:
                good = [(ms, own)]
        if not good and pref_rank:
            pref_cands = [c for c in pool if c["sid"] in pref_rank and c["sid"] not in bad_or_cooled
                          and (own is None or c["sid"] != own["sid"])]
            pref_cands.sort(key=lambda c: pref_rank[c["sid"]])
            if pref_cands:
                res_pref = self._many([int(c["port"]) for c in pref_cands], cand_target)
                good = [(res_pref.get(int(c["port"]), (False, None))[1], c) for c in pref_cands
                        if res_pref.get(int(c["port"]), (False, None))[0]]
        if not good:
            sweep_lock = self.claims._sweep_lock if _claims_on(chain) else None
            if sweep_lock is not None:
                sweep_lock.acquire()
            try:
                with _POOL_SWEEP:               # serialize sweeps AND recompute free pool inside so queued units see freed bridges
                    if _claims_on(chain):
                        resv_now = self.claims.reserved_by_others(cid, uid, shared_sids=shared_sids, rank=ur_rank)
                        busy_now = self.claims.busy_set(cid, uid, shared_sids=shared_sids, rank=ur_rank)
                        held_only = busy_now - resv_now
                        cand_running = [c for c in raw if c["running"] and c["sid"] not in held_only]
                        mine_now = set(self.claims.reserve([c["sid"] for c in cand_running], cid, uid, self._who(run, uid),
                                                           shared_sids=shared_sids, rank=ur_rank))
                        others = len(cand_running) - len(mine_now)
                        pool = [c for c in cand_running if c["sid"] in mine_now]
                        if not pool:
                            with run.lock:
                                h.error = f"killswitch: все {others} свободных мостов пула сейчас проверяют другие узлы - ждёт"
                                self._say(run, uid, f"{R_POOL_EMPTY}:resv",
                                          f"{cid}: {uid} repick: all {others} free bridges of its pool are being probed by other"
                                          f" units now - waits for them (no competition); reason={R_POOL_EMPTY}")
                            return False
                    res = self._many([int(c["port"]) for c in pool], cand_target, workers=POOL_WORKERS)
                    good = [(res.get(int(c["port"]), (False, None))[1], c) for c in pool
                            if res.get(int(c["port"]), (False, None))[0]]
                    if _claims_on(chain):
                        # Release the rest of the pool before releasing _sweep_lock so the next queued unit
                        # can sweep all remaining free bridges instead of seeing 0/1; reserve only the top pick
                        # we are about to test end-to-end (subsequent fallback picks re-check via _claim).
                        self.claims.unreserve(cid, uid)
                        if good:
                            good.sort(key=lambda x: (x[1]["sid"] in bad, x[1]["sid"] in cooled_sids,
                                                     x[1]["sid"] not in pref_rank,
                                                     pref_rank.get(x[1]["sid"], 10 ** 9),
                                                     x[0] if x[0] is not None else 10 ** 9))
                            self.claims.reserve([good[0][1]["sid"]], cid, uid, self._who(run, uid),
                                                shared_sids=shared_sids, rank=ur_rank)
            finally:
                if sweep_lock is not None:
                    sweep_lock.release()
        answered = f"{len(good)}/{len(pool)}"
        if not good:
            self._start_more(run, uid, full, bad)
            with run.lock:
                h.error = "killswitch: ни один мост пула не отвечает"
                names = ", ".join(str(c["sid"]) for c in pool[:6]) + (", ..." if len(pool) > 6 else "")
                self._say(run, uid, R_POOL_SILENT, f"{cid}: {uid} repick: pool silent: {answered} candidates answered"
                                                   f" ({names}); reason={R_POOL_SILENT}")
            return False
        old_ref = ur.ref
        good.sort(key=lambda x: (x[1]["sid"] in bad, x[1]["sid"] in cooled_sids, x[1]["sid"] not in pref_rank,
                                 pref_rank.get(x[1]["sid"], 10 ** 9),
                                 x[0] if x[0] is not None else 10 ** 9))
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
                    # still free NOW over every chain of the mod (a pick never takes a bridge from its holder)
                    got, other = self._claim(run, chain, uid, sid, steal=False)
                    if not got:
                        self._say(run, uid, f"busy:{sid}", f"{cid}: {uid} repick: bridge {sid} was taken by"
                                  f" {other.who if other else '?'} meanwhile - next; reason={R_BRIDGE_TAKEN}")
                        continue
                    if self._edit(cid, put) is False:
                        run.bad.setdefault(uid, {})[sid] = self.w.clock()
                        self.claims.release(cid, uid)
                        if ur.ref:
                            self._claim(run, chain, uid, ur.ref, steal=False)     # back on its old one
                        continue
                    ur.ref = sid
                elif not self._claim(run, chain, uid, c["sid"], steal=False)[0]:
                    continue                    # its own one went to another owner meanwhile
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
                if old_ref != c["sid"]:
                    note_fn = getattr(self.w, "_note_chain_pick", None)
                    if callable(note_fn):
                        try:
                            note_fn(cid)
                        except Exception:                  # noqa: BLE001
                            pass
                self._publish(run, store=True)
                return True
        return False

    def _say(self, run: _Run, uid: str, key: str, msg: str) -> None:
        """A re-pick state line - only when it changed (the worker tries every REPICK_S)."""
        if run.repick_said.get(uid) != key:
            run.repick_said[uid] = key
            self.log(msg)

    def converge_unit(self, cid: str, target_sid: str, target_port: int, nodes: list, apps,
                      data: Optional[dict] = None, reason: str = "shared_vless_converge") -> tuple[bool, str]:
        """Gradually converge a running front/units chain `cid` onto working VLESS `target_sid`.
        Zero-downtime when a standby unit already rides `target_sid` or can be prepared closed and verified e2e
        before switching the front. Never writes a ref outside the unit's pool."""
        health_fn = getattr(self.w, "_is_target_node_healthy_for_converge", None)
        if callable(health_fn):
            try:
                if not health_fn(target_sid, nodes):
                    return False, "target_unhealthy"
            except Exception:                              # noqa: BLE001
                pass
        run = self.runs.get(cid)
        if run is None or not _alive(run.front):
            return False, "not_running"
        with run.lock:
            act_uid = run.active
            act_h = run.health.get(act_uid) if act_uid else None
            if not act_uid or act_h is None or not act_h.eligible():
                return False, "chain_not_e2e_ready"
            act_ur = run.units.get(act_uid)
            if act_ur is not None and act_ur.ref == target_sid:
                return False, "already_on_target"
            # Case A: another unit already rides `target_sid` and is eligible -> switch front with zero downtime
            for uid in run.order:
                if uid == act_uid:
                    continue
                ur_o = run.units.get(uid)
                h_o = run.health.get(uid)
                if (ur_o is not None and ur_o.ref == target_sid and h_o is not None and h_o.eligible()
                        and _alive(ur_o.proc) and self._lost(run, ur_o) is None):
                    self._switch_to(run, uid, ("shared_vless_converge",
                                               f"{uid} already rides working VLESS {target_sid} ({reason})"))
                    self._publish(run, store=True)
                    return True, "switched_existing"
            # Case B: choose a non-active unit (prefer one already referencing target_sid or in killswitch)
            chain = run.chain
            same_u = next((uid for uid in run.order if uid != act_uid and run.units.get(uid)
                           and run.units[uid].ref == target_sid), None)
            cand_uids: list[str] = []
            if same_u:
                cand_uids.append(same_u)
            for uid in run.order:
                if uid != act_uid and uid not in cand_uids and run.health.get(uid) and run.health[uid].kill:
                    cand_uids.append(uid)
            for uid in run.order:
                if uid != act_uid and uid not in cand_uids:
                    cand_uids.append(uid)
            if not cand_uids:
                cand_uids.append(act_uid)
            pick_uid = None
            for uid in cand_uids:
                if uid not in run.units or uid not in run.health or uid in run.repicking:
                    continue
                if manual_hop(_unit_hop(chain, uid)):
                    continue
                keep = target_sid if run.units[uid].ref == target_sid else ""
                try:
                    pool_sids = {c["sid"] for c in chains_failover.bridge_pool(
                        chain, nodes, apps, data, uid=uid, keep_taken=keep)}
                except Exception:                          # noqa: BLE001
                    pool_sids = set()
                if target_sid in pool_sids:
                    pick_uid = uid
                    break
            if pick_uid is None:
                return False, "not_in_pool"
            ur = run.units[pick_uid]
            h = run.health[pick_uid]
            target = run.target
            is_solo = (pick_uid == act_uid)
            old_ref, old_via = ur.ref, ur.via
            was_kill = bool(h.kill)
        if is_solo:
            cand_target = target if target and target[0] == "server" else ("probe", 0)
            ok_p, _ms_p = self.measure(int(target_port), cand_target)
            if not ok_p:
                return False, "probe_failed"

        def _rollback_locked() -> None:
            if old_ref and ur.ref != old_ref:
                self._edit(cid, lambda d, ch, u=pick_uid, s=old_ref: chains_failover.set_ref(ch, u, s))
                ur.ref = old_ref
                self._claim(run, run.chain, pick_uid, old_ref, steal=False)
            elif ur.ref != old_ref:
                ur.ref = old_ref
                self.claims.release(cid, pick_uid)
            ur.via = old_via
            h.kill = was_kill
            if old_via:
                self._start_unit(run, ur, was_kill)
            elif was_kill:
                self._stop_unit(run, ur)
                ur.kill = True

        with run.lock:
            if run.stop.is_set() or run.units.get(pick_uid) is not ur or pick_uid in run.repicking:
                return False, "stopped"
            got, _other = self._claim(run, run.chain, pick_uid, target_sid, steal=False)
            if not got:
                return False, "claim_busy"
            if ur.ref != target_sid:
                self._edit(cid, lambda d, ch, u=pick_uid, s=target_sid: chains_failover.set_ref(ch, u, s))
                ur.ref = target_sid
            ur.via = int(target_port)
            if is_solo:
                if not self._start_unit(run, ur, False):
                    _rollback_locked()
                    return False, "start_failed"
                # Force a fresh end-to-end probe on target_sid before tick() may confirm in_flight
                h.ok, h.ms, h.fails, h.fail_since = None, None, 0, None
                ur.probed_at = None
                run.kick.set()
                self.log(f"{cid}: {pick_uid}: converged hop 1 {old_ref} -> {target_sid} (:{target_port});"
                         f" reason=shared_vless_converge ({reason})")
                self._publish(run, store=True)
                return True, "converged_solo"
            if not self._start_unit(run, ur, True):
                _rollback_locked()
                return False, "start_failed"
            probe_port = self._probe_port(run, ur)
        ok_e2e, ms_e2e = self.measure(probe_port, target) if probe_port else (False, None)
        with run.lock:
            if run.stop.is_set() or run.units.get(pick_uid) is not ur:
                return False, "stopped"
            if not ok_e2e:
                run.bad.setdefault(pick_uid, {})[target_sid] = self.w.clock()
                _rollback_locked()
                return False, "e2e_failed"
            chains_failover.lift(h, ms_e2e)
            if not self._start_unit(run, ur, False):
                _rollback_locked()
                return False, "start_failed"
            self._switch_to(run, pick_uid, ("shared_vless_converge",
                                            f"{pick_uid} converged onto working VLESS {target_sid} ({ms_e2e} ms, {reason})"))
            self._publish(run, store=True)
            return True, "converged_standby"

    # ── "Дублирование через VPS" (udp_dup of the chain) ──
    def _dup_settings(self) -> dict:
        return (self._dup_cfg or _dup_model().load)()

    def _dup_stats_path(self, run: _Run) -> Path:
        return Path(self.w.runtime_dir()) / f"udp_dup_{run.cid}.json"

    def _dup_want(self, run: _Run) -> tuple:
        """(udp_dup args | None - the mode is off for this chain, the node-side signature "" - off). Only node mode
        (the exit node dials the public bridge port: the bridge path of udp_dup); a broken / missing model - off."""
        if not run.node or not run.bridge:
            return None, ""
        try:
            m = _dup_model()
            cfg = self._dup_settings()
            if not m.enabled_for(run.chain, cfg):
                return None, ""
            args = list(m.udp_dup_argv(dict(run.chain, bridge_port=run.bridge), cfg))
            sig = json.dumps(m.wireguard_outbound(cfg), sort_keys=True)
        except Exception as e:
            if run.dup_error != f"model: {e}":
                run.dup_error = f"model: {e}"
                self.log(f"{run.cid}: dup: dup_vps_model: {type(e).__name__}: {e} - duplication off")
            return None, ""
        args += ["--stats", str(DUP_STATS_S), "--stats-file", str(self._dup_stats_path(run)),
                 "--parent-pid", str(os.getpid())]
        return args, sig

    def _sync_dup(self, run: _Run) -> None:
        """keep(): the wanted udp_dup of the chain (re)started / stopped; the mode switched on / off (or its WireGuard
        settings changed) on a running chain - the exit node restarts (its xray config gets / loses "dup-wg")."""
        want, sig = self._dup_want(run)
        if want != run.dup_argv:
            if run.dup_proc is not None:
                self._dup_stop(run, "the settings changed" if want else "duplication off")
            if want is not None:
                self.log(f"{run.cid}: dup: duplication through the VPS on (udp_dup {' '.join(want[:4])} ...)")
            run.dup_argv = want
            run.dup_fails, run.dup_retry_at = 0, 0.0
            if want is None:
                run.dup_error = ""
        if run.node:                             # (a keep that failed before the node is known: nothing to compare)
            if run.dup_node_sig is not None and sig != run.dup_node_sig:
                self._node_restart(run, "duplication through the VPS " + ("on / changed" if sig else "off")
                                   + " - the node's xray config changes (dup-wg)")
            run.dup_node_sig = sig
        self._dup_watch(run)

    def _dup_watch(self, run: _Run) -> None:
        """Every tick: a udp_dup that exited is restarted after the backoff; a stable one resets it."""
        if run.dup_argv is None or run.stop.is_set():
            return
        now = self.w.clock()
        p = run.dup_proc
        if p is not None:
            try:
                rc = p.poll()
            except Exception:
                rc = -1
            if rc is None:
                if run.dup_fails and now - run.dup_started >= DUP_STABLE_S:
                    run.dup_fails = 0
                return
            run.dup_proc = None
            self._dup_backoff(run, now, f"udp_dup exited (code {rc})")
            return
        if now < run.dup_retry_at:
            return
        cmd = udp_dup_command(run.dup_argv)
        log_path = Path(self.w.runtime_dir()) / f"udp_dup_{run.cid}.log"
        try:
            run.dup_proc = self._dup_popen(cmd, log_path, _project_root())
        except Exception as e:
            run.dup_proc = None
            self._dup_backoff(run, now, f"udp_dup did not start: {type(e).__name__}: {e}")
            return
        run.dup_started = now
        run.dup_error = ""
        self.log(f"{run.cid}: dup: udp_dup started (pid {getattr(run.dup_proc, 'pid', '?')}), log {log_path}")

    def _dup_backoff(self, run: _Run, now: float, why: str) -> None:
        run.dup_fails += 1
        delay = min(DUP_BACKOFF_MAX_S, DUP_BACKOFF_MIN_S * 2 ** (run.dup_fails - 1))
        run.dup_retry_at = now + delay
        run.dup_error = f"{why} - перезапуск через {delay:g} с"
        self.log(f"{run.cid}: dup: {why} - restart in {delay:g} s (failure {run.dup_fails})")

    def _dup_stop(self, run: _Run, why: str) -> None:
        p, run.dup_proc = run.dup_proc, None
        if p is not None:
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(3)
                    except Exception:
                        p.kill()
                        p.wait(3)
            except Exception:
                pass
            self.log(f"{run.cid}: dup: udp_dup stopped ({why})")
        try:
            self._dup_stats_path(run).unlink()
        except OSError:
            pass

    def _dup_state(self, run: _Run) -> Optional[dict]:
        """STATE "dup_vps": None - the mode is off for the chain; {running, error, stats} - stats: the last JSON of
        udp_dup --stats-file (None until written / while it does not run)."""
        if run.dup_argv is None:
            return None
        running = _alive_popen(run.dup_proc)
        stats = None
        if running:
            try:
                stats = json.loads(self._dup_stats_path(run).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                stats = None
        return {"running": running, "error": run.dup_error or None,
                "stats": stats if isinstance(stats, dict) else None}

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
                         port=(run.chain or {}).get("port"), parallel=self._par_state(run),
                         dup_vps=self._dup_state(run))
        err = run.error
        main_up = self.main_alive(run) and run.main_ok is True
        if main_up and err == BLOCK_ERROR:
            err = ""                             # "Главный ∥ мост": the node reaches its server through the main node
        if main_up and not err and ok is not True:
            ok = "main"                          # no unit works, the main node does: the node's traffic flows
        if err or ok is not None:
            # a verdict of this round: "проверено" moves (13.11.2026: it stayed at the last plain-chain check,
            # a day old, while the units were probed every tick - the card looked checked and healthy)
            try:
                upd["at"] = self.w.now_text()
            except Exception:
                pass
        if err:
            upd.update(ok=False, ping_ms=None, error=err, hops=[None] * n)
        elif ok == "main":
            upd.update(ok=True, ping_ms=run.main_ms, error="", hops=[None] + [True] * (n - 1))
        elif ok is True:
            via = run.units[run.active].via if run.active in run.units else None
            upd.update(ok=True, ping_ms=act.ms, error="", hops=[True] * n, via=via)
        elif ok is False:
            upd.update(ok=False, ping_ms=None, hops=[None] * n,
                       error=act.error if act is not None and act.error else "все единицы лежат - killswitch цепочки")
        probed, run.probed_now = run.probed_now, False
        try:
            if not store and not probed:
                # 19.11.2026 (CPU): an idle tick with nothing new - no state write, no window refresh
                try:
                    cur = self.w.state_of(run.cid)
                except Exception:                  # noqa: BLE001 - a watcher without state_of: as before
                    cur = None
                if cur is not None and all(cur.get(k) == v for k, v in upd.items() if k != "at"):
                    return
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
        """tick_s while anything is undecided; idle_tick_s when steady (19.11.2026, CPU); run.kick (an xray exit,
        a failure, stop) ends the wait at once."""
        while not run.stop.is_set():
            started = time.monotonic()
            try:
                self.tick(run.cid)
            except Exception as e:
                self.log(f"{run.cid}: tick: {type(e).__name__}: {e}")
            if run.stop.is_set():
                return
            pause = self.idle_tick_s if self._steady(run) else self.tick_s
            if run.kick.wait(max(0.2, pause - (time.monotonic() - started))):
                run.kick.clear()
                if run.stop.is_set():
                    return


def _app_hosts(apps: Any, cid: str) -> tuple:
    """The sites of the programs of mod "Приложения" that go through chain `cid` (apps_model.probe_hosts)."""
    if not isinstance(apps, dict):
        return ()
    try:
        import apps_model
        return tuple(apps_model.probe_hosts(apps, cid))
    except Exception:
        return ()


def _claims_on(chain: Optional[dict]) -> bool:
    """The units of this chain hold their bridges (BridgeClaims): not a chain that rides a node's own socket (its hop
    1 carries none of its traffic - chains_model.rides_node_socket, as bridge_holders)."""
    return not chains_model.rides_node_socket(chain)


def _shared_vless_ok(chain: Optional[dict], sid: str, nodes: Any = ()) -> bool:
    """Main / Reserve (Р1 / Р2) may co-hold the same VLESS proxy when main_reserve_shared_vless is enabled."""
    if not chain or not sid:
        return False
    en_fn = getattr(chains_model, "main_reserve_shared_vless_enabled", None)
    mr_fn = getattr(chains_model, "is_main_or_reserve", None)
    vl_fn = getattr(chains_model, "is_vless_node", None)
    if en_fn is None or mr_fn is None or vl_fn is None:
        return False
    try:
        return bool(en_fn() and mr_fn(chain) and vl_fn(nodes, str(sid)))
    except Exception:                                      # noqa: BLE001
        return False


def _shared_vless_sids(chain: Optional[dict], nodes: Any = ()) -> set[str]:
    """Every VLESS sid in `nodes` that `chain` may co-hold with other Main / Reserve chains."""
    if not chain or not nodes:
        return set()
    en_fn = getattr(chains_model, "main_reserve_shared_vless_enabled", None)
    mr_fn = getattr(chains_model, "is_main_or_reserve", None)
    vl_fn = getattr(chains_model, "is_vless_node", None)
    if en_fn is None or mr_fn is None or vl_fn is None:
        return set()
    try:
        if not (en_fn() and mr_fn(chain)):
            return set()
        return {str(n.get("sid") or "") for n in nodes if isinstance(n, dict) and n.get("sid")
                and vl_fn(nodes, str(n.get("sid")))}
    except Exception:                                      # noqa: BLE001
        return set()


def _unit_hop(chain: Optional[dict], uid: str) -> dict:
    try:
        return chains_failover.unit_hop(chain or {}, uid)
    except (KeyError, IndexError, TypeError):
        return ((chain or {}).get("hops") or [{}])[0]


def _unit_hold(chain: Optional[dict], uid: str) -> str:
    """The Watcher holds the bridge of unit `uid` whose hop 1 picks itself (chains_model.picked_hold, 19.11.2026):
    out of its pool for the time of the hold - never started for the unit, the unit re-picks."""
    fn = getattr(chains_model, "picked_hold", None)
    try:
        return fn(_unit_hop(chain, uid)) if fn is not None else ""
    except Exception:                                      # noqa: BLE001 - never costs the chain
        return ""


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


def _alive_popen(proc) -> bool:
    """A Popen(-like) still running."""
    try:
        return bool(proc is not None and proc.poll() is None)
    except Exception:
        return False


def _alive(proc) -> bool:
    try:
        return bool(proc is not None and proc.running())
    except Exception:
        return False
