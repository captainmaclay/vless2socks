"""Front of a chain with failover sub-chains (SYSTEM_PROFILE_SPEC.md 15.8 C, MODS_CONTRACT.md "Failover sub-chains
(10.11.2026)"): the xray configs, no processes of its own (chain_runtime.ChainProcess runs them).

A chain with sub-chains runs as UNITS (chains_failover.units: the main one and up to 3 subs), each a whole copy of
the chain in its own xray on its own internal ports, and ONE front xray that holds the PUBLIC ports of the chain:

    client -> chain-in / chain-http (public)  -> balancer bal-chain  -> socks <unit>.c -> 127.0.0.1:<unit port>
    node   -> bridge-in (public bridge port)  -> balancer bal-bridge -> socks <unit>.b -> 127.0.0.1:<unit bridge port>

The outbound `block` (blackhole) is the FIRST outbound: what no rule takes is dropped. The selector of both
balancers is the active unit only; a switch overrides them through the xray API (`xray api bo`, RoutingService on
127.0.0.1:<api port>) without a restart: new connections go to the new unit at once; "block" as the target sends
everything to blackhole (all units down - the killswitch of the whole chain). Checked on xray 26.10.21.
Units come and go WITHOUT a restart of the front (HandlerService of the same API): a new unit -> `xray api ado`
(its outbounds `<uid>.c` / `<uid>.b`, JSON on stdin), a removed one -> `xray api rmo` (once it is not active).
Checked on xray 26.10.21: the override takes an outbound added through the API at once (the selector of the
balancer need not match it - it stays the exact tag of the unit active at the start, never a prefix: a prefix
would spread the connections over every unit until the first override; an override to a missing tag drops), and
neither ado nor rmo breaks the connections that run (rmo of a missing tag answers 0, ado of an existing one 1).
The public bridge-in keeps the lock of 15.7: only the node's server, else blackhole (chain_runtime._bridge_rules
with the balancer instead of an outbound), no sniffing.

"Главный ∥ мост" (parallel_main of a service On-Bridge chain, active-active, 17.11.2026; `parallel` of
build_front_config): the node's bridge traffic goes to BOTH the main node and the current bridge at once, never
switched between them:

    node -> bridge-in -> bal-bridge (roundRobin over "via-main" + "par-*", fallbackTag block)
            via-main      -> socks 127.0.0.1:<system_tun_port> (the main node's socket)
            par-<unit id> -> socks 127.0.0.1:<that unit's bridge port> (the current bridge = the active unit)

A burstObservatory (PAR_PROBE_INTERVAL, sampling 2, timeout 5 s, PROBE_URL) keeps a dead participant out of the
round robin; none alive - block. `api bo` of bal-bridge is NEVER sent in this mode (an override fixes one
outbound, the round robin is gone) - switch(parallel=True) moves only bal-chain; the bridge participant is replaced
through the API (set_par_bridge: `ado` of the new one first, then `rmo` of the old one), the main one is taken out /
put back by set_via_main (its health, mods/chains/chains_units). Checked on xray 26.10.21. The probe of par-*
crosses the unit's bridge-in (15.7 lock): the unit's bridge_dests carry www.gstatic.com:80 in this mode.

A unit config is chain_runtime.build_chain_config of the unit's copy of the chain, post-processed (unit_config):
- killswitch: chain-in, chain-http and every bridge-in* -> block (the first rule);
- node mode: an extra inbound `probe-node` (socks, no sniffing) with the 15.7 lock, routed like bridge-in (to the
  hop before the node): the end-to-end probe of the unit (a TLS / SOCKS5 handshake with the node's server through
  the unit's bridge) works while its public ports are closed.
"""

from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import threading
from typing import Any, Callable, Optional

from . import chain_runtime
from .chain_runtime import BLOCK_TAG, HTTP_OFFSET, ChainError, _bridge_rules, _socks_in
from .noconsole import no_window_kwargs

__all__ = ["BAL_CHAIN", "BAL_BRIDGE", "BAL_BRIDGE_FB", "API_TAG", "PROBE_NODE", "API_SERVICES", "unit_tag",
           "unit_outbounds", "build_front_config", "front_units", "unit_config", "api_bo_args", "api_ado_args",
           "api_rmo_args", "switch", "add_unit", "remove_unit", "front_signature", "front_dir", "unit_dir",
           "last_error", "VIA_MAIN", "PAR_PREFIX", "PAR_PROBE_DEST", "par_tag", "par_outbound", "via_main_outbound",
           "set_par_bridge", "set_via_main", "parallel_of"]

BAL_CHAIN = "bal-chain"
BAL_BRIDGE = "bal-bridge"
BAL_BRIDGE_FB = "bal-bridge-fb"                        # parallel mode: fallback to via-main only when par-* is down
VIA_MAIN = "via-main"                                  # parallel mode: the main node's socket
PAR_PREFIX = "par-"                                    # parallel mode: the current bridge (par-<unit id>)
PAR_PROBE_INTERVAL = "10s"                             # burstObservatory: 10 s is the least that works (26.10.21)
# ^ preset "max"; the config takes chain_speed.front_observatory_interval() (the speed preset of ⚙, 19.11.2026) -
#   on the next start of the front's xray
PAR_PROBE_SAMPLING = 2
PAR_PROBE_TIMEOUT = "5s"
PAR_PROBE_DEST = (chain_runtime.PROBE_HOST, 80)        # what the probe of par-* dials through the unit's bridge-in
API_TAG = "api"
PROBE_NODE = "probe-node"
API_TIMEOUT_S = 5.0
API_SERVICES = ["RoutingService", "HandlerService"]     # bo / ado / rmo of the running front
_BAL_PLACEHOLDER = "\x00balancer"


def unit_tag(uid: str, kind: str) -> str:
    """The front's outbound of unit `uid`: kind "c" - its chain port, "b" - its bridge port."""
    return f"{uid}.{kind}"


def _front_probe_interval() -> str:
    """The burstObservatory interval of the speed preset (chain_speed); unreadable - PAR_PROBE_INTERVAL."""
    try:
        from . import chain_speed
        return chain_speed.front_observatory_interval()
    except Exception:                                  # noqa: BLE001
        return PAR_PROBE_INTERVAL


def front_dir(cid: str) -> str:
    """The ChainProcess id (runtime folder) of the front of chain `cid`."""
    return f"{cid}.front"


def unit_dir(cid: str, uid: str) -> str:
    """The ChainProcess id (runtime folder) of unit `uid` of chain `cid`."""
    return f"{cid}.{uid}"


def _target(active: Optional[str], kind: str) -> str:
    return unit_tag(active, kind) if active else BLOCK_TAG


def unit_outbounds(uid: str, port: Any, bridge_port: Any = 0, node_mode: bool = False) -> list[dict]:
    """The front's outbounds of unit `uid`: `<uid>.c` (socks -> 127.0.0.1:port), node mode also `<uid>.b`."""
    out = [{"tag": unit_tag(uid, "c"), "protocol": "socks", "settings": {
        "servers": [{"address": "127.0.0.1", "port": _port(port, uid)}]}}]
    if node_mode:
        out.append({"tag": unit_tag(uid, "b"), "protocol": "socks", "settings": {
            "servers": [{"address": "127.0.0.1", "port": _port(bridge_port, f"{uid}: мост")}]}})
    return out


def par_tag(uid: str) -> str:
    """Parallel mode: the front's outbound of the bridge participant (unit `uid`'s bridge port)."""
    return f"{PAR_PREFIX}{uid}"


def par_outbound(uid: str, bridge_port: Any) -> dict:
    """Parallel mode: `par-<uid>` - socks to 127.0.0.1:<unit uid's bridge port> (the current bridge)."""
    return {"tag": par_tag(uid), "protocol": "socks", "settings": {
        "servers": [{"address": "127.0.0.1", "port": _port(bridge_port, f"{uid}: мост")}]}}


def via_main_outbound(main_port: Any) -> dict:
    """Parallel mode: `via-main` - socks to 127.0.0.1:<system_tun_port> (the main node's socket)."""
    return {"tag": VIA_MAIN, "protocol": "socks", "settings": {
        "servers": [{"address": "127.0.0.1", "port": _port(main_port, "главный узел")}]}}


def parallel_of(parallel: Any) -> Optional[dict]:
    """The normalized `parallel` of build_front_config / front_signature: None - off; else {"main_port": int (0 - no
    via-main: the main node is off or rides this chain's node - a loop), "main": include via-main now (its health),
    "bridge": the unit of the bridge participant (None - the active one)}."""
    if not parallel:
        return None
    p = parallel if isinstance(parallel, dict) else {}
    try:
        mp = int(p.get("main_port") or 0)
    except (TypeError, ValueError):
        mp = 0
    if not 1 <= mp <= 65535:
        mp = 0
    bridge = p.get("bridge")
    return {"main_port": mp, "main": bool(p.get("main", True)) and bool(mp),
            "bridge": str(bridge) if bridge else None}


def _port(value: Any, what: str) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        raise ChainError(f"фронт цепочки: нет порта ({what})") from None
    if not 1 <= port <= 65535:
        raise ChainError(f"фронт цепочки: нет порта ({what})")
    return port


def build_front_config(port: int, units: list, active: Optional[str], api_port: int,
                       bridge_port: Optional[int] = None, bridge_dests: Optional[list] = None,
                       parallel: Optional[dict] = None) -> dict:
    """The front xray: `port` - the public chain port (SOCKS5; HTTP on port + HTTP_OFFSET), `units` -
    [{"id", "port", "bridge_port"}] (their internal ports), `active` - the unit the balancers select (None - block),
    `api_port` - the API (API_SERVICES) on 127.0.0.1. Node mode: `bridge_port` - the public bridge port (the node's
    bridgeVia), `bridge_dests` - [(host, port)] of the node's server (15.7; none - ChainError, fail closed).
    `parallel` (node mode only; parallel_of) - "Главный ∥ мост": bal-bridge is a roundRobin over via-main (when
    "main") and par-<bridge unit> with fallbackTag block and a burstObservatory over both."""
    port = _port(port, "цепочка")
    if port > 65535 - HTTP_OFFSET:
        raise ChainError("фронт цепочки: нет порта (цепочка)")
    api_port = _port(api_port, "API")
    if not units:
        raise ChainError("фронт цепочки: нет единиц")
    node_mode = bool(bridge_port)
    outbounds: list[dict] = [{"tag": BLOCK_TAG, "protocol": "blackhole", "settings": {"response": {"type": "none"}}}]
    ids = []
    for u in units:
        uid = str(u.get("id") or "")
        if not uid or uid in ids:
            raise ChainError("фронт цепочки: неверная единица")
        ids.append(uid)
        outbounds.extend(unit_outbounds(uid, u.get("port"), u.get("bridge_port"), node_mode))
    if active is not None and active not in ids:
        active = None
    http_in = {"tag": "chain-http", "listen": "127.0.0.1", "port": port + HTTP_OFFSET, "protocol": "http",
               "settings": {}}
    inbounds = [_socks_in("chain-in", port, True, sniff=False), http_in]
    rules: list[dict] = [{"type": "field", "inboundTag": ["chain-in", "chain-http"], "balancerTag": BAL_CHAIN}]
    balancers = [{"tag": BAL_CHAIN, "selector": [_target(active, "c")]}]
    observatory: Optional[dict] = None
    if node_mode:
        bport = _port(bridge_port, "мост")
        dests = chain_runtime._bridge_dests_of({1: list(bridge_dests or [])}, 1)
        inbounds.append(_socks_in("bridge-in", bport, True, sniff=False))
        for rule in _bridge_rules("bridge-in", _BAL_PLACEHOLDER, dests):
            if rule.get("outboundTag") == _BAL_PLACEHOLDER:
                del rule["outboundTag"]
                rule["balancerTag"] = BAL_BRIDGE
            rules.append(rule)
        par = parallel_of(parallel)
        if par is None:
            balancers.append({"tag": BAL_BRIDGE, "selector": [_target(active, "b")]})
        else:
            if par["main"]:
                outbounds.append(via_main_outbound(par["main_port"]))
            puid = par["bridge"] if par["bridge"] in ids else active
            if puid:
                bp = next(u.get("bridge_port") for u in units if str(u.get("id") or "") == puid)
                outbounds.append(par_outbound(puid, bp))
            outbounds.append({"tag": BAL_BRIDGE_FB, "protocol": "loopback",
                              "settings": {"inboundTag": BAL_BRIDGE_FB}})
            rules.append({"type": "field", "inboundTag": [BAL_BRIDGE_FB], "balancerTag": BAL_BRIDGE_FB})
            balancers.append({"tag": BAL_BRIDGE, "selector": [PAR_PREFIX],
                              "strategy": {"type": chain_runtime.PAR_STRATEGY}, "fallbackTag": BAL_BRIDGE_FB})
            balancers.append({"tag": BAL_BRIDGE_FB, "selector": [VIA_MAIN],
                              "strategy": {"type": chain_runtime.PAR_STRATEGY}, "fallbackTag": BLOCK_TAG})
            observatory = {"subjectSelector": [VIA_MAIN, PAR_PREFIX], "pingConfig": {
                "destination": chain_runtime.PROBE_URL, "interval": _front_probe_interval(),
                "sampling": PAR_PROBE_SAMPLING, "timeout": PAR_PROBE_TIMEOUT}}
    out = {
        "log": {"loglevel": "warning", "access": "none"},
        "policy": chain_runtime.chain_policy(),
        "api": {"tag": API_TAG, "listen": f"127.0.0.1:{api_port}", "services": list(API_SERVICES)},
        "inbounds": inbounds,
        "outbounds": outbounds,
        "routing": {"domainStrategy": "AsIs", "rules": rules, "balancers": balancers},
    }
    if observatory is not None:
        out["burstObservatory"] = observatory
    return out


def front_units(config: dict) -> dict:
    """{unit id: (port, bridge port | 0)} the running front config routes to (its outbounds)."""
    out: dict[str, list] = {}
    for ob in (config or {}).get("outbounds") or []:
        tag = str(ob.get("tag") or "")
        if "." not in tag or ob.get("protocol") != "socks":
            continue
        uid, kind = tag.rsplit(".", 1)
        try:
            p = int(ob["settings"]["servers"][0]["port"])
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        row = out.setdefault(uid, [0, 0])
        row[0 if kind == "c" else 1] = p
    return {k: (v[0], v[1]) for k, v in out.items()}


def front_signature(port: int, bridge_port: Optional[int], bridge_dests: Optional[list],
                    parallel: Optional[dict] = None) -> str:
    """What makes two fronts equal apart from their units (public ports, the node's server, the parallel mode and
    the main node's port in it): restart when changed. The participants of the parallel mode (the bridge unit, the
    main one in / out by its health) are not in it: they change through the API."""
    obj: dict = {"port": int(port or 0), "bridge": int(bridge_port or 0),
                 "dests": sorted(f"{h}:{p}" for h, p in (bridge_dests or []))}
    par = parallel_of(parallel) if bridge_port else None
    if par is not None:                               # the old signature stays the same while the mode is off
        obj["parallel"] = {"main_port": par["main_port"]}
    body = json.dumps(obj, sort_keys=True)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:32]


def _bridge_in_tags(config: dict) -> list[str]:
    return [str(i.get("tag")) for i in config.get("inbounds") or [] if str(i.get("tag") or "").startswith("bridge-in")]


def unit_config(config: dict, kill: bool = False, probe_node: Optional[tuple] = None) -> dict:
    """A unit's chain config (build_chain_config) made a unit: `kill` - its public-like ports (chain-in, chain-http,
    every bridge-in) go to blackhole; `probe_node` - (port, hop tag, [(host, port)]): the inbound `probe-node`
    with the 15.7 lock to `hop tag` (the hop before the node) - the end-to-end probe of the unit that works in
    killswitch too. A copy; the input is not changed."""
    cfg = copy.deepcopy(config)
    inbounds = cfg.setdefault("inbounds", [])
    routing = cfg.setdefault("routing", {"domainStrategy": "AsIs", "rules": []})
    rules = routing.setdefault("rules", [])
    outbounds = cfg.setdefault("outbounds", [])
    need_block = bool(kill)
    if probe_node:
        pport, hop_tag, dests = probe_node
        dests = chain_runtime._bridge_dests_of({1: list(dests or [])}, 1)
        inbounds.append(_socks_in(PROBE_NODE, _port(pport, "проба узла"), False, sniff=False))
        rules.extend(_bridge_rules(PROBE_NODE, str(hop_tag), dests))
        need_block = True
    if kill:
        tags = [t for t in ("chain-in", "chain-http") if any(i.get("tag") == t for i in inbounds)]
        tags += _bridge_in_tags(cfg)
        rules.insert(0, {"type": "field", "inboundTag": tags, "outboundTag": BLOCK_TAG})
    if need_block and not any(o.get("tag") == BLOCK_TAG for o in outbounds):
        outbounds.append({"tag": BLOCK_TAG, "protocol": "blackhole", "settings": {"response": {"type": "none"}}})
    return cfg


def killed(config: dict) -> bool:
    """The unit config is in killswitch (its first rule sends chain-in to block)."""
    rules = ((config or {}).get("routing") or {}).get("rules") or []
    return bool(rules) and rules[0].get("outboundTag") == BLOCK_TAG and "chain-in" in (rules[0].get("inboundTag") or [])


def api_bo_args(xray: Any, api_port: int, balancer: str, target: str) -> list[str]:
    """`xray api bo` (balancer override) of the running front: --server right after "bo" (xray 26.10.21)."""
    return [str(xray), "api", "bo", f"--server=127.0.0.1:{int(api_port)}", "-b", str(balancer), str(target)]


def api_ado_args(xray: Any, api_port: int) -> list[str]:
    """`xray api ado` (add outbounds) of the running front, the config ({"outbounds": [...]}) on stdin."""
    return [str(xray), "api", "ado", f"--server=127.0.0.1:{int(api_port)}", "stdin:"]


def api_rmo_args(xray: Any, api_port: int, tags: list) -> list[str]:
    """`xray api rmo` (remove outbounds by tag) of the running front."""
    return [str(xray), "api", "rmo", f"--server=127.0.0.1:{int(api_port)}"] + [str(t) for t in tags]


_last = threading.local()                               # the detail of the last failed API call (per thread)


def last_error() -> str:
    """Why the last API call of THIS thread failed ("" - it passed): the return code and stderr of xray, or the
    timeout / exception (chains.log: the reason of a front restart, 11.11.2026)."""
    return str(getattr(_last, "err", "") or "")


def _detail(args: list, res: Any = None, exc: Optional[BaseException] = None) -> str:
    what = " ".join(str(a) for a in list(args)[1:4])          # api bo --server=...
    if exc is not None:
        if isinstance(exc, subprocess.TimeoutExpired):
            return f"{what}: no answer in {API_TIMEOUT_S:g} s (timeout)"
        return f"{what}: {type(exc).__name__}: {str(exc)[:160]}"
    rc = getattr(res, "returncode", None)
    err = getattr(res, "stderr", b"") or getattr(res, "stdout", b"") or b""
    if isinstance(err, bytes):
        err = err.decode("utf-8", "replace")
    err = " ".join(str(err).split())[:200]
    return f"{what}: rc={rc}" + (f", stderr: {err}" if err else "")


def _call(run: Callable[..., Any], args: list, data: Optional[bytes] = None) -> bool:
    kw: dict = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    _last.err = ""
    try:
        res = run(args, capture_output=True, timeout=API_TIMEOUT_S, **kw, **no_window_kwargs())
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        _last.err = _detail(args, exc=e)
        return False
    if getattr(res, "returncode", 1) == 0:
        return True
    _last.err = _detail(args, res)
    return False


def add_unit(xray: Any, api_port: int, uid: str, port: int, bridge_port: int = 0, bridge: bool = False,
             replace: bool = False, run: Callable[..., Any] = subprocess.run) -> bool:
    """Add the outbounds of unit `uid` to the running front (`replace` - remove its old ones first: its ports
    changed). True when xray answered 0. Never raises (a bad port - False)."""
    try:
        obs = unit_outbounds(uid, port, bridge_port, bridge)
    except ChainError:
        return False
    if replace and not remove_unit(xray, api_port, uid, bridge, run=run):
        return False
    body = json.dumps({"outbounds": obs}).encode("utf-8")
    return _call(run, api_ado_args(xray, api_port), body)


def remove_unit(xray: Any, api_port: int, uid: str, bridge: bool = False,
                run: Callable[..., Any] = subprocess.run) -> bool:
    """Remove the outbounds of unit `uid` from the running front (a missing tag is no error). Never raises."""
    tags = [unit_tag(uid, "c")] + ([unit_tag(uid, "b")] if bridge else [])
    return _call(run, api_rmo_args(xray, api_port, tags))


def set_par_bridge(xray: Any, api_port: int, new_uid: Optional[str], new_bridge_port: Any = 0,
                   old_uid: Optional[str] = None, run: Callable[..., Any] = subprocess.run) -> bool:
    """Parallel mode: the bridge participant of the running front becomes unit `new_uid` (its bridge port): `ado`
    of par-<new> FIRST, then `rmo` of par-<old> (the round robin never runs without a bridge while one is there);
    `new_uid` None - only the old one is removed. The same unit - its outbound replaced (a changed port). True when
    xray answered 0 every time. Never raises."""
    errs = []
    if new_uid:
        try:
            ob = par_outbound(new_uid, new_bridge_port)
        except ChainError:
            _last.err = f"{par_tag(new_uid)}: нет порта моста"
            return False
        if old_uid == new_uid:                       # the same unit, its port changed: replace
            if not _call(run, api_rmo_args(xray, api_port, [par_tag(old_uid)])):
                return False
            old_uid = None
        if not _call(run, api_ado_args(xray, api_port), json.dumps({"outbounds": [ob]}).encode("utf-8")):
            return False
    if old_uid and old_uid != new_uid:
        if not _call(run, api_rmo_args(xray, api_port, [par_tag(old_uid)])):
            errs.append(last_error())
    _last.err = "; ".join(errs)
    return not errs


def set_via_main(xray: Any, api_port: int, main_port: Optional[int],
                 run: Callable[..., Any] = subprocess.run) -> bool:
    """Parallel mode: via-main into the running front (`main_port` - the main node's socket; `ado`) or out of it
    (None / 0 - `rmo`: the main node failed its probes). True when xray answered 0. Never raises."""
    if not main_port:
        return _call(run, api_rmo_args(xray, api_port, [VIA_MAIN]))
    try:
        ob = via_main_outbound(main_port)
    except ChainError:
        _last.err = f"{VIA_MAIN}: нет порта главного узла"
        return False
    return _call(run, api_ado_args(xray, api_port), json.dumps({"outbounds": [ob]}).encode("utf-8"))


def switch(xray: Any, api_port: int, active: Optional[str], bridge: bool,
           run: Callable[..., Any] = subprocess.run, parallel: bool = False) -> bool:
    """Point the balancers of the running front at unit `active` (None - block): True when every override
    answered 0. Never raises. `parallel` ("Главный ∥ мост") - only bal-chain: an override of bal-bridge would fix
    one outbound and end the round robin (its bridge participant changes by set_par_bridge)."""
    bridge = bool(bridge) and not parallel
    pairs = [(BAL_CHAIN, _target(active, "c"))] + ([(BAL_BRIDGE, _target(active, "b"))] if bridge else [])
    ok = True
    errs = []
    for bal, target in pairs:
        if not _call(run, api_bo_args(xray, api_port, bal, target)):
            ok = False
            errs.append(f"{bal} -> {target}: " + last_error().split(": ", 1)[-1])
    _last.err = "; ".join(errs)
    return ok
