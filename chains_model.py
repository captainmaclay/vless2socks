"""Mod "Цепочки" (mods/chains): proxy chains - the data model (MODS_CONTRACT.md, "Mod chains (Chains)").

Pure: no tkinter, no gui import. The host, the mod "chains" and the mod "apps" read it; the two mods write it.

Storage: settings.json -> "chains" (travels with every .hbak backup):

    {"version": 1, "counter": 3,
     "chains": [
       {"id": "chain-3", "name": "discord.wireguard", "auto": true, "port": 1903, "owner": "discord1",
        "hops": [{"kind": "group", "ref": "discord1.vless"},
                 {"kind": "proxy", "ref": "Proxy-240"}]}]}

- `id` - service id `chain-<N>`, N = counter + 1: given once, never changed, never reused. Every link uses it.
- `name` - the user's name (auto name, double click - rename), shared by both mods; not a key.
- `port` - the chain's SOCKS5 port from CHAIN_PORTS (HTTP on port + HTTP_OFFSET), kept while the chain exists.
- `hops` - in traffic order. Hop 1 is used through the local port of the running node(s) (any proto, or an apps
  group `<app sys>.<proto>`); hops 2..N are dialled through the previous hop, only CHAIN_PROTOS there.
- `node_hop` - node mode (decide_node_hop): the index (1..N-1) of the first hop that is a busy WireGuard proxy, so
  its NODE is that hop - the node rides the chain On-Bridge through `bridge_port` (BRIDGE_PORTS) and keeps its own
  socket and key; the hops after it are dialled through the node's socket. 0 - none. `exit_node` = bool(node_hop)
  (the name of the first version, when only the exit could be a node).
- hop auto-pick (decision of the user 08.11.2026): a proxy hop may carry `"auto": true` and `"pool": [sid, ...]` -
  when that hop fails, the Watcher picks the live proxy of the pool with the lowest ping and writes it to `ref`.
  The keys are present only when set (a plain hop stays {"kind", "ref"}).
- On-Bridge via chains (stage 2, decision of the user 08.11.2026): every On-Bridge node has its OWN service chain
  ("service": "on_bridge", "node": <sid>; make_onbridge_chain): hop 1 - a bridge auto-picked from the group
  🌉 Bridge (NODE_LIST "bridge": true; hop keys "pool_source": "bridge", "pool_exclude", "pref" - effective_pool),
  hop 2 - the node itself in node mode (node_hop 1). The keys are present only in such chains / hops.
  Favorites bridges (decision of the user 10.11.2026): hop 1 of a service chain takes its bridges either from the
  group 🌉 Bridge (default) or from the union of favorites sets ("bridge_src": "sets" + "sets"; bridge_source,
  set_onbridge_source, add_onbridge_sets, remove_onbridge_set, exclude_onbridge_bridge, drop_current_bridge).
- Fastest favorites with reserved exits (decision of the user 09.11.2026): "sets" ("Избранное" in the windows) may
  hold several types ("types"; "type" = the first one); a hop "fast": true - the Watcher keeps the working
  candidate with the lowest ping (FAST_GAIN_PCT / FAST_GAIN_MS / FAST_HOLD_S); a hop 2..N "reserve": true - its
  WireGuard / AmneziaWG pool is reserved on the host (NODE_RESERVE: the node is stopped and not started) and the
  chain runs private copies (hop_reserve, reserve_problem, reserved_sids, nodes_to_stop).

Runtime state (the last check) is NOT in settings: runtime/mods/chains/state.json (load_state / save_state).
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import socket
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

SETTINGS_KEY = "chains"
VERSION = 1
MAX_NAME_LEN = 40
MAX_HOPS = 8
MOD_ID = "chains"
APPS_MOD_ID = "apps"
CHAIN_PORTS = range(1900, 2000)
#: bridge ports of the chains in exit-node mode (the exit node dials its WireGuard server through it)
BRIDGE_PORTS = range(2000, 2100)
HTTP_OFFSET = 10000
#: protos allowed on hops 2..N (dialled by the chain's own xray through the previous hop)
CHAIN_PROTOS = ("vless", "wireguard", "socks5")
#: protos that run in their own process (mihomo / OpenVPN): only as hop 1, through the node's local port
OWN_PROCESS_PROTOS = ("amneziawg", "openvpn")
#: own-process protos that may still be a hop 2..N - as the NODE hop: the node's own process (mihomo) dials its
#: server through the chain's bridge port (dialer-proxy, 08.11.2026); never dialled by the chain's xray itself
NODE_HOP_PROTOS = ("amneziawg",)
HOP_KINDS = ("proxy", "group")
#: the service chain of the On-Bridge of a node (chain "service")
SERVICE_ONBRIDGE = "on_bridge"
#: the main node (System TUN, build/system_tun_brief.md, 16.11.2026): slot 1 & optional slot 2
SERVICE_SYSTEM_TUN = "system_tun"
SERVICE_SYSTEM_TUN_2 = "system_tun_2"
MAIN_SERVICES = (SERVICE_SYSTEM_TUN, SERVICE_SYSTEM_TUN_2)
MAIN_SLOTS = (1, 2)
MAIN_MODE_MANUAL = "manual"
MAIN_MODE_DUAL_AWG = "dual_awg"
MAIN_MODE_TRIPLE_AWG = MAIN_MODE_DUAL_AWG
MAIN_MODE_TRIPLE_VLESS_PLUS_AWG = "triple_vless_plus_awg"
MAIN_MODE_TRIPLE_VLESS_AWG = "triple_vless_awg"
MAIN_MODE_TRIPLE_AWG_AWG = "triple_awg_awg"
MAIN_MODE_DUAL_AWG_DUAL_AWG = "dual_awg_dual_awg"
DEFAULT_MAIN_MODE = MAIN_MODE_DUAL_AWG
DEFAULT_RESERVE_MODE = MAIN_MODE_TRIPLE_VLESS_PLUS_AWG
MAIN_MODES: tuple[str, ...] = (
    MAIN_MODE_MANUAL,
    MAIN_MODE_DUAL_AWG,
    MAIN_MODE_TRIPLE_VLESS_PLUS_AWG,
    MAIN_MODE_TRIPLE_VLESS_AWG,
    MAIN_MODE_TRIPLE_AWG_AWG,
    MAIN_MODE_DUAL_AWG_DUAL_AWG,
)
_MAIN_MODE_ALIASES: dict[str, str] = {
    "2awg": MAIN_MODE_DUAL_AWG,
    "2xawg": MAIN_MODE_DUAL_AWG,
    "triple_awg": MAIN_MODE_DUAL_AWG,
    "3awg": MAIN_MODE_DUAL_AWG,
    "3xawg": MAIN_MODE_DUAL_AWG,
    "via_reserve": MAIN_MODE_DUAL_AWG,
    "via_reserves": MAIN_MODE_DUAL_AWG,
    "reserve_dual_awg": MAIN_MODE_DUAL_AWG,
    "3vless+awg": MAIN_MODE_TRIPLE_VLESS_PLUS_AWG,
    "3vless+1awg": MAIN_MODE_TRIPLE_VLESS_PLUS_AWG,
    "3vless_plus_awg": MAIN_MODE_TRIPLE_VLESS_PLUS_AWG,
    "triple_vless_plus_awg": MAIN_MODE_TRIPLE_VLESS_PLUS_AWG,
}
MAIN_MODE_SPECS: dict[str, dict[str, Any]] = {
    MAIN_MODE_DUAL_AWG: {
        "entry_proto": "amneziawg",
        "entry_slots": 2,
        "exit_proto": "",
        "exit_slots": 0,
        "via_reserve_default": True,
    },
    MAIN_MODE_TRIPLE_VLESS_PLUS_AWG: {
        "entry_proto": "vless",
        "entry_slots": 3,
        "extra_entry_proto": "amneziawg",
        "extra_entry_slots": 1,
        "exit_proto": "",
        "exit_slots": 0,
    },
    MAIN_MODE_TRIPLE_VLESS_AWG: {
        "entry_proto": "vless",
        "entry_slots": 3,
        "exit_proto": "amneziawg",
        "exit_slots": 1,
    },
    MAIN_MODE_TRIPLE_AWG_AWG: {
        "entry_proto": "amneziawg",
        "entry_slots": 3,
        "exit_proto": "amneziawg",
        "exit_slots": 1,
    },
    MAIN_MODE_DUAL_AWG_DUAL_AWG: {
        "entry_proto": "amneziawg",
        "entry_slots": 2,
        "exit_proto": "amneziawg",
        "exit_slots": 2,
    },
}
_MAIN_MODE_LABELS: dict[str, str] = {
    MAIN_MODE_MANUAL: "Ручной",
    MAIN_MODE_DUAL_AWG: "2×AWG",
    MAIN_MODE_TRIPLE_VLESS_PLUS_AWG: "3×VLESS + AWG",
    MAIN_MODE_TRIPLE_VLESS_AWG: "3×VLESS → AWG",
    MAIN_MODE_TRIPLE_AWG_AWG: "3×AWG → AWG",
    MAIN_MODE_DUAL_AWG_DUAL_AWG: "2×AWG → 2×AWG",
}


def _norm_managed_mode(value: Any, default: str = DEFAULT_MAIN_MODE) -> str:
    s = str(value or "").strip().lower()
    s = _MAIN_MODE_ALIASES.get(s, s)
    return s if s in MAIN_MODES else default
SYSTEM_TUN_NAME = "Главный узел"
SYSTEM_TUN_2_NAME = "Главный узел 2"
SYSTEM_TUN_SET = "all:vless"                # the OLD hop 1 pool of the main node (replaced by the direct set)
#: the service favorites set "Главный узел - прямые" (16.11.2026): the VLESS proxies that work DIRECTLY through the
#: physical adapter - the only hop 1 pool of the main node. A set of data["sets"] with "service": this value and
#: "auto": [sids the probe added]; a member that is not in "auto" was added by hand (never removed by a re-probe).
SERVICE_DIRECT_SET = "system_tun_direct"
DIRECT_SET_NAME = "Главный узел - прямые"
DIRECT_SET_TYPE = "vless"
DIRECT_AUTO, DIRECT_MANUAL = "auto", "manual"
NO_DIRECT = "нет узлов, работающих напрямую"
DIRECT_FEW = "в наборе прямых только один рабочий узел - у главного узла нет резерва"
DIRECT_SET_LOCKED = "служебный набор \"Главный узел - прямые\" удалить нельзя"
SYSTEM_TUN_LOCKED = "Главный узел нельзя удалить - выключите \"Главный узел + системный TUN\" в настройках"
#: hop 1 "pool_source" of a service chain: the pool is every bridge of NODE_LIST (dynamic)
POOL_BRIDGE = "bridge"
#: why the hops of a service chain (but its bridge) cannot be changed in the window of chains
SERVICE_LOCKED = "служебная цепочка On-Bridge: меняется из Обзора"
NO_BRIDGES = "нет мостов: отметьте прокси флагом 🌉 Bridge"
#: hop 1 "bridge_src" of a service chain: the group 🌉 Bridge (default, key absent) or favorites sets ("sets")
BRIDGE_SRC_GROUP = "group"
BRIDGE_SRC_SETS = "sets"
NO_SET_BRIDGES = "в наборах нет прокси, годных как мост"
NO_SETS_CHOSEN = "выберите хотя бы один набор избранного"
LAST_SET = ("нельзя удалить последний набор: пул мостов был бы пуст - добавьте другой набор "
            "или переключите мост на группу 🌉 Bridge")
LAST_SOURCE = "нельзя: пул мостов был бы пуст (служебной цепочке нужен хотя бы один мост)"
LAST_BRIDGE = "нельзя исключить последний мост: пул мостов был бы пуст"
#: the favorites sets of a service bridge were deleted (decision of the user 10.11.2026): the node stays without a
#: bridge (it waits, never direct, no fall back to the group 🌉 Bridge) until the user picks sets or the group
SETS_GONE = "наборы избранного моста удалены - узел без моста (выберите наборы или группу 🌉 Bridge)"
#: a favorites hop 1 never shares its bridge with another chain or failover unit (decision of the user 10.11.2026)
BRIDGE_TAKEN = "мост уже занят"
CHAIN_SUB = "chain"                      # apps subgroup type that holds chain ids

#: hop types (decision of the user 09.11.2026): the proxy types of vless2socks; a hop keeps its type ("type"),
#: its pool / set holds proxies of that type only
HOP_TYPES = ("vless", "wireguard", "amneziawg", "socks5", "openvpn")
#: the built-in set of a type: every proxy of vless2socks of that type (dynamic, NODE_LIST order)
BUILTIN_SET = "all:"
MAX_SETS = 64

#: fastest favorites with reserved exits (decision of the user 09.11.2026)
#: a reserved hop 2..N ("reserve"): its pool holds only these (one key = one session: the chain runs private copies)
RESERVE_PROTOS = ("wireguard", "amneziawg")
#: "fast": switch to a candidate faster by more than FAST_GAIN_PCT AND FAST_GAIN_MS, at most every FAST_HOLD_S
FAST_GAIN_PCT = 0.30
FAST_GAIN_MS = 100
FAST_HOLD_S = 300.0
OLD_HOST_RESERVE = "vless2socks старый: нет NODE_RESERVE"

_ID_RE = re.compile(r"^chain-(\d+)$")
_HOP_ID_RE = re.compile(r"^hop-(\d+)$")
_SET_ID_RE = re.compile(r"^set-(\d+)$")
_GROUP_RE = re.compile(r"^([a-z0-9_-]+?\d+)\.([a-z0-9_]+)$")

_PROTO_TITLES = {"vless": "VLESS", "wireguard": "WireGuard", "amneziawg": "AmneziaWG", "socks5": "SOCKS5",
                 "openvpn": "OpenVPN", "chain": "Цепочка"}


def proto_title(proto: str) -> str:
    return _PROTO_TITLES.get(proto, proto)


# ── load / normalize / save ──
def empty() -> dict:
    return {"version": VERSION, "counter": 0, "chains": []}


def _clean_name(name: Any) -> str:
    return " ".join(str(name or "").split())[:MAX_NAME_LEN]


def _clean_hops(raw: Any) -> list[dict]:
    """Valid hops in order: kind proxy / group with a non-empty ref; a group only as hop 1; at most MAX_HOPS."""
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if len(out) >= MAX_HOPS:
            break
        if not isinstance(item, dict) or item.get("kind") not in HOP_KINDS:
            continue
        ref = item.get("ref")
        if not isinstance(ref, str) or not ref.strip():
            continue
        if item["kind"] == "group" and out:
            continue
        h = {"kind": item["kind"], "ref": ref.strip()}
        if isinstance(item.get("id"), str) and _HOP_ID_RE.match(item["id"]):
            h["id"] = item["id"]
        if item.get("type") in HOP_TYPES or (item.get("type") == "carrier" and is_carrier_ref(ref)):
            h["type"] = item["type"]
        if item["kind"] == "group":                             # "Резервный узел" next to an app group hop 1 too
            par = [x for x in _clean_pool(item.get(PARALLEL_KEY)) if x != MAIN_PARALLEL_ID][:MAX_PARALLEL]
            if par:
                h[PARALLEL_KEY] = par
                ps = _clean_parallel_sets(item.get(PARALLEL_SETS_KEY), par)
                if ps:
                    h[PARALLEL_SETS_KEY] = ps
        if item["kind"] == "proxy":
            if item.get("lock") is True:
                h["lock"] = True
            if item.get("fast") is True:
                h["fast"] = True
            if item.get("reserve") is True and out:             # hops 2..N: private copies of reserved proxies
                h["reserve"] = True
            elif item.get("socket") is True and out:            # hops 2..N (hop 1 always uses the node socket)
                h["socket"] = True
            _store_sets(h, hop_sets(item))
            par = [x for x in _clean_pool(item.get(PARALLEL_KEY))
                   if x != h["ref"] and x != MAIN_PARALLEL_ID][:MAX_PARALLEL]
            if par:                                             # "Резервный узел" in parallel (18.11.2026)
                h[PARALLEL_KEY] = par
                ps = _clean_parallel_sets(item.get(PARALLEL_SETS_KEY), par)
                if ps:
                    h[PARALLEL_SETS_KEY] = ps
            pool = _clean_pool(item.get("pool"))
            dynamic = not out and item.get("pool_source") == POOL_BRIDGE      # hop 1 of a service chain
            if item.get("auto") is True or pool or dynamic:
                h["auto"] = item.get("auto") is True
                h["pool"] = pool
            if dynamic:
                h["pool_source"] = POOL_BRIDGE
                h["pool_exclude"] = _clean_pool(item.get("pool_exclude"))
                h["pref"] = item["pref"].strip() if isinstance(item.get("pref"), str) else ""
                if item.get("bridge_src") == BRIDGE_SRC_SETS:   # even with no set left: no bridge (SETS_GONE)
                    h["bridge_src"] = BRIDGE_SRC_SETS
        out.append(h)
    return out


def _clean_pool(raw: Any) -> list[str]:
    # 18.11.2026 (CPU): "not in out" on the list made it quadratic - the pools of the sets ("Все VLESS", hundreds of
    # sids) are cleaned on every load / pool count (~5% of the GIL samples of the chains mod, py-spy); a set of the
    # seen ones, the same list in the same order
    out: list[str] = []
    seen: set = set()
    for sid in raw if isinstance(raw, list) else []:
        if isinstance(sid, str):
            s = sid.strip()
            if s and s not in seen:
                seen.add(s)
                out.append(s)
    return out


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def normalize(raw: Any) -> dict:
    """Any stored value -> a valid model; never raises. Broken chains / hops are dropped, a repeated or bad id gets
    a new one, a repeated port is cleared (allocated again at start), counter is raised to the largest N."""
    out = empty()
    try:
        if not isinstance(raw, dict):
            return out
        items = [c for c in (raw.get("chains") if isinstance(raw.get("chains"), list) else []) if isinstance(c, dict)]
        # the main nodes (System TUN): slot 1 first, optional slot 2 second (their ports are reserved before others)
        main1 = next((c for c in items if c.get("service") == SERVICE_SYSTEM_TUN and _clean_hops(c.get("hops"))),
                     None)
        main2 = next((c for c in items if c.get("service") == SERVICE_SYSTEM_TUN_2 and c is not main1
                      and _clean_hops(c.get("hops"))), None)
        mains_raw = [c for c in (main1, main2) if c is not None]
        if mains_raw:
            items = mains_raw + [c for c in items if c is not main1 and c is not main2]
        # the reserve node (18.11.2026): exactly one chain keeps the flag "reserve_node" (never the main node / an
        # On-Bridge service chain); it may have no hops yet
        rsv_raw = next((c for c in items if c.get(RESERVE_NODE_KEY) is True and c is not main1 and c is not main2
                        and c.get("service") != SERVICE_ONBRIDGE), None)
        # "Резервный узел 2" (18.11.2026): the first chain with "reserve_node": 2 (an int), not the main node / an
        # On-Bridge chain / the reserve node 1
        rsv2_raw = next((c for c in items if type(c.get(RESERVE_NODE_KEY)) is int and c.get(RESERVE_NODE_KEY) == 2
                         and c is not main1 and c is not main2 and c is not rsv_raw
                         and c.get("service") != SERVICE_ONBRIDGE), None)
        counter = max(_int(raw.get("counter")), 0)
        for c in items:
            m = _ID_RE.match(str(c.get("id") or ""))
            if m:
                counter = max(counter, int(m.group(1)))
        seen_ids: set[str] = set()
        seen_ports: set[int] = set()
        seen_bridges: set[int] = set()
        seen_names: set[str] = set()
        pairs: list[tuple[dict, dict]] = []
        for c in items:
            cid = str(c.get("id") or "")
            if not _ID_RE.match(cid) or cid in seen_ids:
                counter += 1
                cid = f"chain-{counter}"
            seen_ids.add(cid)
            port = _int(c.get("port"))
            system_tun = (c is main1 or c is main2)
            if system_tun:                    # its port is the setting system_tun.port / port2 (any, not CHAIN_PORTS)
                port = port if 1 <= port <= 65535 - HTTP_OFFSET and port not in seen_ports else 0
            elif port not in CHAIN_PORTS or port in seen_ports:
                port = 0
            if port:
                seen_ports.add(port)
            bridge = _int(c.get("bridge_port"))
            if bridge not in BRIDGE_PORTS or bridge in seen_bridges:
                bridge = 0
            if bridge:
                seen_bridges.add(bridge)
            name = _clean_name(c.get("name"))
            if not name:
                name = _free_name("Цепочка", seen_names, numbered=True)
            seen_names.add(name)
            hops = _clean_hops(c.get("hops"))
            node_hop = _int(c.get("node_hop"))
            if not node_hop and c.get("exit_node") is True:          # the first version: the exit only
                node_hop = len(hops) - 1
            service = (c.get("service") == SERVICE_ONBRIDGE and isinstance(c.get("node"), str)
                       and bool(c["node"].strip()) and len(hops) >= 2)
            if service:
                node_hop = len(hops) - 1                        # the node of an On-Bridge chain is always the exit hop
            if not 1 <= node_hop < len(hops):
                node_hop = 0
            chain = {"id": cid, "name": name, "named": bool(c.get("named", False)),
                     "auto": bool(c.get("auto", True)), "port": port,
                     "owner": str(c.get("owner") or "") if isinstance(c.get("owner"), str) else "",
                     "hops": hops, "exit_node": bool(node_hop), "node_hop": node_hop,
                     "bridge_port": bridge}
            if service:
                chain["service"], chain["node"] = SERVICE_ONBRIDGE, c["node"].strip()
                if is_carrier_hop(hops[0]):
                    h0 = hops[0]
                    h0["auto"] = False
                    h0["pool"] = []
                    h0.pop("pool_source", None)
                    h0.pop("pool_exclude", None)
                    h0.pop("pref", None)
                    h0.pop("bridge_src", None)
                    _store_sets(h0, [])
                    if PARALLEL_KEY in h0:
                        par = [x for x in _clean_pool(h0.get(PARALLEL_KEY))
                               if x != h0["ref"] and x != MAIN_PARALLEL_ID][:MAX_PARALLEL]
                        if par:
                            h0[PARALLEL_KEY] = par
                            _store_parallel_sets(h0, hop_parallel_sets(h0))
                        else:
                            h0.pop(PARALLEL_KEY, None)
                            h0.pop(PARALLEL_SETS_KEY, None)
                    else:
                        h0.pop(PARALLEL_SETS_KEY, None)
                    sb = _clean_saved_bridge(c.get("saved_bridge"))
                    if sb:
                        chain["saved_bridge"] = sb
            elif system_tun:
                chain["service"] = SERVICE_SYSTEM_TUN if c is main1 else SERVICE_SYSTEM_TUN_2
                if c.get("direct_awg_only") is True:
                    chain["direct_awg_only"] = True
            if (c is rsv_raw or c is rsv2_raw) and not service:
                chain[RESERVE_NODE_KEY] = True if c is rsv_raw else 2
                _drop_own_reserve(hops, chain)    # never a reserve of itself (the other slot stays)
            if c.get("tun_bypass") is True and not system_tun:     # "Напрямую, мимо TUN" (16.11.2026)
                chain["tun_bypass"] = True
            elif c.get("through_main") is True and chain.get(RESERVE_NODE_KEY):
                chain["through_main"] = True
            if c.get("allow_ru_by") is True:                     # per-chain ⚙: allow RU/BY nodes on all hops
                chain["allow_ru_by"] = True
            if c.get(TELEGRAM_PROXY_KEY) is True:                # per-chain Telegram Proxy upstream flag
                chain[TELEGRAM_PROXY_KEY] = True
            # "Главный ∥ мост" (17.11.2026): any chain but the main node (18.11.2026, decision of the user: any chain
            # may have "Прямой режим" + "Главный ∥ мост"); an explicit false is kept too - it beats settings
            # "parallel_main_default" of the On-Bridge chains (no key - the chain follows the default)
            if isinstance(c.get("parallel_main"), bool) and not system_tun:
                chain["parallel_main"] = c["parallel_main"]
            if isinstance(c.get("clone_of"), str) and _ID_RE.match(c["clone_of"]):
                chain["clone_of"] = c["clone_of"]
            out["chains"].append(chain)
            pairs.append((c, chain))
        for c, chain in pairs:                # failover sub-chains (15.8 C): after every chain port is known
            try:
                import chains_failover
                chains_failover.clean(c, chain, seen_ports, seen_bridges)
            except Exception:                 # a broken "subs" never costs the chain itself
                chain.pop("subs", None)
                chain.pop("unit", None)
            if is_bridgeless_onbridge(chain):
                chain.pop("subs", None)
                chain.pop("unit", None)
                chain.pop("failover", None)
                chain.pop("standard", None)
                if str((chain.get("hops") or [{}])[0].get("ref") or "") in MAIN_CARRIER_IDS:
                    chain.pop("tun_bypass", None)
            if chain.get(RESERVE_NODE_KEY):   # its sub-chains: never a reserve of itself either
                _drop_own_reserve(_sub_hops(chain), chain)
        out["counter"] = counter
        _normalize_hop_ids(out, raw)
        _normalize_sets(out, raw)
        _normalize_failover(out, raw)
    except Exception:                       # never raise: a hand edit must not break the mods
        return empty()
    return out


def _drop_own_reserve(hops: Iterable[dict], chain: dict) -> None:
    """Drop the reserve chain's OWN member id ("@reserve" of slot 1, "@reserve2" of slot 2) from its hop lists; the
    other slot's id stays."""
    k = reserve_slot(chain)
    if not k:
        return
    own = reserve_id(k)
    for h in hops:
        if isinstance(h, dict) and own in (h.get(PARALLEL_KEY) or []):
            h[PARALLEL_KEY] = [x for x in h[PARALLEL_KEY] if x != own]
            if not h[PARALLEL_KEY]:
                del h[PARALLEL_KEY]


def _normalize_hop_ids(out: dict, raw: dict) -> None:
    """Hop service ids `hop-<N>` (given on demand, ensure_hop_id): a repeated one is dropped (given again when
    needed); "hop_counter" is kept only once an id was given and never goes down (ids are never reused)."""
    counter = max(_int(raw.get("hop_counter")), 0)
    seen: set[str] = set()
    for c in out["chains"]:
        for h in c["hops"]:
            hid = h.get("id")
            if not hid:
                continue
            if hid in seen:
                del h["id"]
                continue
            seen.add(hid)
            counter = max(counter, int(_HOP_ID_RE.match(hid).group(1)))
    if counter:
        out["hop_counter"] = counter


def _normalize_sets(out: dict, raw: dict) -> None:
    """User sets of proxies (decision of the user 09.11.2026): {"id": "set-<N>", "name", "type", "proxies"};
    a hop bound to an unknown set loses the binding (its last pool stays)."""
    counter = max(_int(raw.get("set_counter")), 0)
    items = raw.get("sets") if isinstance(raw.get("sets"), list) else []
    sets_: list[dict] = []
    seen: set[str] = set()
    names: set[str] = set()
    for s in items:
        if len(sets_) >= MAX_SETS or not isinstance(s, dict) or not _clean_types(s):
            continue
        sid = str(s.get("id") or "")
        m = _SET_ID_RE.match(sid)
        if m:
            counter = max(counter, int(m.group(1)))
    for s in items:
        types = _clean_types(s) if isinstance(s, dict) else []
        if len(sets_) >= MAX_SETS or not types:
            continue
        sid = str(s.get("id") or "")
        if not _SET_ID_RE.match(sid) or sid in seen:
            counter += 1
            sid = f"set-{counter}"
        seen.add(sid)
        name = _clean_name(s.get("name")) or _free_name(_set_default_name(types), names)
        names.add(name)
        entry = {"id": sid, "name": name, "type": types[0], "types": types,
                 "proxies": _clean_pool(s.get("proxies"))}
        if s.get("service") == SERVICE_DIRECT_SET and not any(x.get("service") for x in sets_):
            # the direct set of the main node: exactly one; "auto" - the members the probe added
            entry["service"] = SERVICE_DIRECT_SET
            entry["auto"] = [x for x in _clean_pool(s.get("auto")) if x in entry["proxies"]]
        sets_.append(entry)
    for c in out["chains"]:
        for h in list(c["hops"]) + _sub_hops(c):
            ids = hop_sets(h)
            keep = [x for x in ids if x.startswith(BUILTIN_SET) or x in seen]
            if keep != ids:
                _store_sets(h, keep)
            if PARALLEL_SETS_KEY in h:
                ps = hop_parallel_sets(h)
                cleaned_ps: dict[str, list[str]] = {}
                for m_sid, m_ids in ps.items():
                    kept_m = [x for x in m_ids if x.startswith(BUILTIN_SET) or x in seen]
                    if kept_m:
                        cleaned_ps[m_sid] = kept_m
                _store_parallel_sets(h, cleaned_ps)
    if counter or sets_:
        out["set_counter"] = counter
        out["sets"] = sets_


def _sub_hops(chain: Optional[dict]) -> list[dict]:
    """Hop 1 of every failover sub-chain of the chain (chains_failover: sub "hop", 10.11.2026)."""
    subs = (chain or {}).get("subs")
    return [s["hop"] for s in subs if isinstance(s, dict) and isinstance(s.get("hop"), dict)] \
        if isinstance(subs, list) else []


def _normalize_failover(out: dict, raw: dict) -> None:
    """"failover": {"sets": [...]} - the favorites the failover units take their bridges from (10.11.2026): only
    known sets (built-in `all:<type>` and user sets of out["sets"]); none left - the key is dropped (the default)."""
    fo = raw.get(FAILOVER_KEY)
    if not isinstance(fo, dict):
        return
    known = {str(s.get("id")) for s in out.get("sets", []) or []}
    ids = [x for x in _clean_set_ids(fo.get("sets")) if _set_ref_ok(x) and (x.startswith(BUILTIN_SET) or x in known)]
    if ids:
        out[FAILOVER_KEY] = {"sets": ids}


def _clean_types(raw: Any) -> list[str]:
    """The types of a set: "types" (a list, several types for a mixed hop), else the old single "type"; only
    HOP_TYPES, no repeats, in order. [] - not a valid set."""
    if isinstance(raw, dict):
        items = raw.get("types") if isinstance(raw.get("types"), list) and raw.get("types") else [raw.get("type")]
    elif isinstance(raw, str):
        items = [raw]
    else:
        items = list(raw or [])
    out: list[str] = []
    for t_ in items:
        if t_ in HOP_TYPES and t_ not in out:
            out.append(t_)
    return out


def _set_default_name(types: list[str]) -> str:
    return "Набор " + " + ".join(proto_title(t_) for t_ in types)


def set_types(set_ref: str, data: Optional[dict]) -> list[str]:
    """The types of a set ([] unknown); a built-in set `all:<type>` - [its type]."""
    s = find_set(data, set_ref)
    return _clean_types(s) if s else []


def _set_ref_ok(ref: str) -> bool:
    if ref.startswith(BUILTIN_SET):
        return ref[len(BUILTIN_SET):] in HOP_TYPES
    return bool(_SET_ID_RE.match(ref))


_MISSING = object()


def merge3(base: Any, mine: Any, theirs: Any, prefer: str = "theirs") -> Any:
    """Three-way merge of "chains" (fix 09.11.2026): `base` - what the writer loaded, `mine` - what it has now,
    `theirs` - what is stored NOW. Only what the writer changed since `base` goes over `theirs`; a field both
    changed differently - `prefer` ("theirs" / "mine") wins. Dicts merge by key, the chains list by chain id, other
    lists of the same length (hops) by index. Live bug: the Watcher stored its step snapshot (loaded minutes
    before) over the whole key and reverted a hop the user had replaced and locked meanwhile."""
    if _eq(mine, base):
        return _cp(theirs)
    if _eq(theirs, base) or _eq(theirs, mine):
        return _cp(mine)
    if isinstance(base, dict) and isinstance(mine, dict) and isinstance(theirs, dict):
        out: dict = {}
        keys = list(theirs) + [k for k in mine if k not in theirs] + [k for k in base if k not in theirs
                                                                       and k not in mine]
        for k in keys:
            b, m, t = base.get(k, _MISSING), mine.get(k, _MISSING), theirs.get(k, _MISSING)
            if k == "sets" and all(_str_list(x) for x in (b, m, t)):
                # the favorites of a hop (09.11.2026): one value, never merged item by item
                v = _cp(m) if _eq(t, b) else _cp(t) if _eq(m, b) or prefer == "theirs" else _cp(m)
                if v is not _MISSING:
                    out[k] = v
                continue
            v = merge3(b, m, t, prefer)
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(base, list) and isinstance(mine, list) and isinstance(theirs, list):
        if _by_id(base) and _by_id(mine) and _by_id(theirs):
            return _merge_by_id(base, mine, theirs, prefer)
        if len(base) == len(mine) == len(theirs):
            return [merge3(b, m, t, prefer) for b, m, t in zip(base, mine, theirs)]
    return _cp(theirs if prefer == "theirs" else mine)


def _str_list(x: Any) -> bool:
    return x is _MISSING or (isinstance(x, list) and all(isinstance(i, str) for i in x))


def _cp(x: Any) -> Any:
    return x if x is _MISSING else copy.deepcopy(x)


def _eq(a: Any, b: Any) -> bool:
    if a is _MISSING or b is _MISSING:
        return a is b
    return a == b


def _by_id(items: list) -> bool:
    """A list merged by id: the chains (`chain-<N>`) and the sub-chains of a chain (`unit-<N>`, 15.8 C)."""
    return all(isinstance(x, dict) and isinstance(x.get("id"), str)
               and str(x.get("id", "")).startswith(("chain-", "unit-")) for x in items)


def _merge_by_id(base: list, mine: list, theirs: list, prefer: str) -> list:
    b = {x["id"]: x for x in base}
    m = {x["id"]: x for x in mine}
    t = {x["id"]: x for x in theirs}
    order = [x["id"] for x in theirs] + [x["id"] for x in mine if x["id"] not in t]
    out = []
    for cid in order:
        v = merge3(b.get(cid, _MISSING), m.get(cid, _MISSING), t.get(cid, _MISSING), prefer)
        if v is not _MISSING:
            out.append(v)
    return out


def save_merged(base: dict, mine: dict, prefer: str = "theirs", get: Optional[Callable[..., Any]] = None,
                set_: Optional[Callable[[str, Any], None]] = None) -> dict:
    """Store `mine` merged over what is stored now (merge3 with `base` - what the writer loaded): the changes of
    other writers (the window, the other mod, another process) made since `base` are kept. Returns the stored."""
    theirs = load(get)
    return save(merge3(normalize(base), normalize(mine), theirs, prefer), set_)


def load(get: Optional[Callable[..., Any]] = None) -> dict:
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    try:
        return normalize(get(SETTINGS_KEY, None))
    except Exception:
        return empty()


def save(data: dict, set_: Optional[Callable[[str, Any], None]] = None) -> dict:
    """Normalize and store; returns what was stored."""
    if set_ is None:
        import settings_manager
        set_ = settings_manager.set_setting
    data = normalize(data)
    set_(SETTINGS_KEY, copy.deepcopy(data))
    global _SAVES
    _SAVES += 1
    return data


# ── cheap "changed?" check (19.11.2026, CPU): a poller (gui.py's System TUN check) skips its deepcopy + normalize
# while nothing was stored. The token = (saves through save() in this process, settings.json mtime_ns, size): any
# writer - this process or another one - changes it. Usage: tok = chains_model.data_version(); if tok != last: ...
_SAVES = 0


def data_version() -> tuple:
    """A token that changes whenever the stored chains may have changed (never raises)."""
    try:
        import settings_manager
        st = os.stat(settings_manager.SETTINGS_FILE)
        return (_SAVES, st.st_mtime_ns, st.st_size)
    except Exception:                                  # noqa: BLE001 - no file / no settings module
        return (_SAVES, None, None)


_LOAD_CACHE: dict = {"ver": None, "data": None}


def load_cached() -> dict:
    """load() re-read only when data_version() changed; returns a deep copy (the caller may change it). Only for
    the default settings source."""
    ver = data_version()
    if ver[1] is None or _LOAD_CACHE["ver"] != ver or _LOAD_CACHE["data"] is None:
        _LOAD_CACHE.update(ver=ver, data=load())
    return copy.deepcopy(_LOAD_CACHE["data"])


# ── chains ──
def find(data: dict, cid: str) -> Optional[dict]:
    return next((c for c in (data or {}).get("chains", []) if c.get("id") == cid), None)


def hop(kind: str, ref: str) -> dict:
    if kind not in HOP_KINDS:
        raise ValueError(f"unknown hop kind: {kind!r}")
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("empty hop ref")
    return {"kind": kind, "ref": ref}


def _free_name(base: str, taken: Iterable[str], numbered: bool = False) -> str:
    """base itself (numbered: base1, base2, ...) when free, else "base 2", "base 3"...; at most MAX_NAME_LEN."""
    taken = set(taken)
    if numbered:
        n = 1
        while f"{base}{n}" in taken:
            n += 1
        return f"{base}{n}"[:MAX_NAME_LEN]
    base = base[:MAX_NAME_LEN]
    if base not in taken:
        return base
    n = 2
    while True:
        tail = f" {n}"
        name = base[:MAX_NAME_LEN - len(tail)].rstrip() + tail
        if name not in taken:
            return name
        n += 1


def auto_name(data: dict, hops, nodes=(), apps_data=None, app_name: str = "", owner: str = "",
              skip: str = "") -> str:
    """Default user name: of an application `<app name>.<proto of the exit>` (lower case, spaces -> "-") - the
    application is `app_name`, else the owner (`owner` app sys), else the app of a group hop 1; otherwise
    `<title of hop 1>.<proto of the exit>`; no hops - `Цепочка<N>`. A taken name gets " 2", " 3"... (`skip` - the
    chain id whose own name does not count as taken)."""
    taken = {c.get("name", "") for c in (data or {}).get("chains", []) if not skip or c.get("id") != skip}
    hops = list(hops or [])
    if not hops:
        return _free_name("Цепочка", taken, numbered=True)
    proto = hop_proto(hops[-1], nodes, apps_data)
    app_name = " ".join(str(app_name or "").split())
    if not app_name:
        app = _app(apps_data, owner)[1] if owner else None
        if app is None and hops[0].get("kind") == "group":
            app = _group_sub(apps_data, hops[0].get("ref", ""))[1]
        if app is not None:
            app_name = " ".join(str(app.get("name") or app.get("sys") or "").split())
    if app_name:
        base = f"{app_name}.{proto}" if proto else app_name
        base = base.lower().replace(" ", "-")
    else:
        first = hop_title(hops[0], nodes, apps_data)
        base = f"{first}.{proto}" if proto else first
    return _free_name(_clean_name(base) or "Цепочка", taken)


def new_chain(data: dict, hops=(), name: str = "", owner: str = "", auto: bool = True, nodes=(),
              apps_data=None, app_name: str = "") -> dict:
    """A new chain at the end of data["chains"]: id chain-<counter+1>, the auto name when `name` is empty."""
    counter = max(_int(data.get("counter")), 0)
    for c in data.setdefault("chains", []):
        m = _ID_RE.match(str(c.get("id") or ""))
        if m:
            counter = max(counter, int(m.group(1)))
    cid = f"chain-{counter + 1}"
    data["counter"] = counter + 1
    clean = _clean_hops([dict(h) for h in hops or []])
    named = bool(_clean_name(name))
    chain = {"id": cid, "name": _clean_name(name) or auto_name(data, clean, nodes, apps_data, app_name, owner),
             "named": named, "auto": bool(auto), "port": 0, "owner": str(owner or ""), "hops": clean,
             "exit_node": False, "node_hop": 0, "bridge_port": 0}
    data["chains"].append(chain)
    return chain


def rename(data: dict, cid: str, name: str) -> str:
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    text = _clean_name(name)
    if not text:
        raise ValueError("empty chain name")
    chain["name"] = text
    chain["named"] = True                   # the user named it: the auto name no longer follows the hops
    return text


def retitle(data: dict, nodes=(), apps_data=None) -> bool:
    """The auto name follows the hops (fix 08.11.2026: a chain made with one hop kept "Discord · WireGuard.wireguard"
    after its hops changed): every chain the user has not renamed gets auto_name of its current hops. Needs the
    node list for proxy hops (without it a title would be a bare sid) - else such chains are left alone. True when
    a name changed."""
    changed = False
    for c in (data or {}).get("chains", []):
        hops = c.get("hops") or []
        if c.get("named") or not hops:
            continue
        if not nodes and any(h.get("kind") == "proxy" for h in hops):
            continue
        name = auto_name(data, hops, nodes, apps_data, owner=str(c.get("owner") or ""), skip=c.get("id", ""))
        if name and name != c.get("name"):
            c["name"] = name
            changed = True
    return changed


def node_index(chain: dict) -> int:
    """The stored node hop of a chain (1..N-1), 0 - none (`exit_node` of the first version - the exit)."""
    hops = (chain or {}).get("hops") or []
    i = _int((chain or {}).get("node_hop"))
    if not i and (chain or {}).get("exit_node") is True:
        i = len(hops) - 1
    return i if 1 <= i < len(hops) else 0


def _busy_wg(chain: dict, hop_: dict, nodes, apps_data) -> bool:
    """A WireGuard proxy hop whose key is busy: its node runs, an application subgroup holds it, or it already rides
    this chain (NODE chain_bridge)."""
    if hop_.get("kind") != "proxy":
        return False
    sid = str(hop_.get("ref") or "")
    node = _node(nodes, sid)
    if node is None or str(node.get("proto") or "") != "wireguard":
        return False
    if node.get("running") or _app_labels(apps_data, sid):
        return True
    cb = chain_bridge_of(node)
    return bool(cb and cb.get("chain") == (chain or {}).get("id"))


def _node_only(hop_: dict, nodes) -> bool:
    """A proxy hop whose proto may be a hop 2..N only as the node hop (AmneziaWG: its own mihomo)."""
    if (hop_ or {}).get("kind") != "proxy":
        return False
    return str((_node(nodes, str(hop_.get("ref") or "")) or {}).get("proto") or "") in NODE_HOP_PROTOS


def decide_node_hop(chain: dict, nodes=(), apps_data=None) -> int:
    """Node mode (MODS_CONTRACT "Exit node", generalized 08.11.2026): the FIRST hop 2..N that is a busy WireGuard
    proxy becomes the node hop - a WireGuard key keeps one session, so the chain uses the node's own socket for
    that hop, the node rides the chain through the bridge port, the hops after it are dialled through the node.
    One node hop per chain (one bridge port): a second busy WireGuard hop stays a conflict (wg_conflicts).
    0 - none. Unknown nodes - the current value."""
    hops = (chain or {}).get("hops") or []
    if is_service(chain) and len(hops) >= 2:
        return len(hops) - 1                    # On-Bridge: the last hop is the exit node, whatever its proto / state
    if not nodes:
        return node_index(chain)
    for i, h in enumerate(hops):                # AmneziaWG hop 2..N: always the node hop (its own mihomo)
        if i >= 1 and not hop_socket(h) and not hop_reserve(h) and _node_only(h, nodes):
            return i
    for i, h in enumerate(hops):                # a reserved hop runs private copies: never the node hop
        if i >= 1 and not hop_socket(h) and not hop_reserve(h) and _busy_wg(chain, h, nodes, apps_data):
            return i
    return 0


def decide_exit_mode(chain: dict, nodes=(), apps_data=None) -> bool:
    """The node hop is the exit (the last hop, N >= 2)."""
    i = decide_node_hop(chain, nodes, apps_data)
    return bool(i) and i == len((chain or {}).get("hops") or []) - 1


def refresh(data: dict, nodes=(), apps_data=None) -> bool:
    """After an edit and on every Watcher step: the auto names follow the hops (retitle) and every chain gets its
    node hop (decide_node_hop; `exit_node` = bool(node_hop)). True when something changed (then store)."""
    changed = retitle(data, nodes, apps_data)
    changed = sync_sets(data, nodes) or changed
    if nodes:
        for c in (data or {}).get("chains", []):
            i = decide_node_hop(c, nodes, apps_data)
            if i != _int(c.get("node_hop")) or bool(i) != bool(c.get("exit_node")):
                c["node_hop"], c["exit_node"] = i, bool(i)
                changed = True
    return changed


def chain_bridge_of(node: Optional[dict]) -> Optional[dict]:
    """NODE "chain_bridge" ({"chain", "port", "name"}) when the node rides a chain, else None."""
    cb = (node or {}).get("chain_bridge")
    if isinstance(cb, dict) and str(cb.get("chain") or ""):
        return cb
    return None


def nested_of(hop_: dict, nodes=(), data=None, apps_data=None, own: str = "") -> Optional[tuple]:
    """A hop whose node rides ANOTHER chain (a chain inside a chain): (chain id, its name, "A → B" - the titles of
    its hops); None otherwise. A group hop - its first proxy that rides a chain. `own` - the chain the hop is in
    (its own exit node rides it: not nested)."""
    ref = str((hop_ or {}).get("ref") or "")
    if (hop_ or {}).get("kind") == "group":
        sids = list((_group_sub(apps_data, ref)[2] or {}).get("proxies") or [])
    else:
        sids = [ref]
    for sid in sids:
        cb = chain_bridge_of(_node(nodes, sid))
        if not cb or cb.get("chain") == own:
            continue
        cid = str(cb["chain"])
        chain = find(data or {}, cid)
        name = str((chain or {}).get("name") or cb.get("name") or cid)
        text = " → ".join(hop_title(h, nodes, apps_data) for h in (chain or {}).get("hops") or [])
        return cid, name, text
    return None


def node_port(chain: dict, nodes=()) -> int:
    """The local port of the node of the node hop, 0 when unknown / none."""
    i = node_index(chain)
    hops = (chain or {}).get("hops") or []
    if not i or hops[i].get("kind") != "proxy":
        return 0
    node = _node(nodes, str(hops[i].get("ref") or ""))
    return _node_port(node) if node else 0


exit_port = node_port                       # the name of the first version (the exit was the only node hop)


def remove_chain(data: dict, cid: str) -> bool:
    """Remove the chain; the main node (System TUN) and the reserve node are never removed (only the option is
    switched off)."""
    if is_system_tun(find(data, cid)) or is_reserve_chain(find(data, cid)):
        return False
    before = len(data.get("chains", []))
    data["chains"] = [c for c in data.get("chains", []) if c.get("id") != cid]
    return len(data["chains"]) != before


# ── hops ──
def _is_service_exit(chain: Optional[dict], index: int) -> bool:
    """True when `index` is the locked exit node hop of a service On-Bridge chain (always the last hop)."""
    hops = (chain or {}).get("hops") or []
    return is_service(chain) and len(hops) >= 2 and index == len(hops) - 1


def can_insert_between(chain: Optional[dict], index: int) -> tuple[bool, str]:
    """May an intermediate hop be inserted at `index` (between hops[index-1] and hops[index])? (ok, why not)."""
    hops = list((chain or {}).get("hops") or [])
    if len(hops) >= MAX_HOPS:
        return False, f"в цепочке уже {MAX_HOPS} звеньев"
    idx = int(index)
    if is_service(chain):
        if len(hops) < 2 or not (1 <= idx <= len(hops) - 1):
            return False, SERVICE_LOCKED
        return True, ""
    if not (1 <= idx <= len(hops) - 1):
        return False, "неверная позиция вставки между звеньями"
    return True, ""


def insert_service_hop(chain: dict, index: int, hop_: dict) -> None:
    """Insert an intermediate hop on a service On-Bridge chain at `1 <= index <= len(hops) - 1`
    (between hop 0 and the exit node), updating `node_hop` to `len(hops) - 1`."""
    if not is_service(chain):
        raise ValueError("не служебная цепочка On-Bridge")
    hops = chain.setdefault("hops", [])
    if len(hops) >= MAX_HOPS:
        raise ValueError(f"a chain has at most {MAX_HOPS} hops")
    idx = int(index)
    if len(hops) < 2 or not (1 <= idx <= len(hops) - 1):
        raise ValueError(SERVICE_LOCKED)
    kind = (hop_ or {}).get("kind")
    ref = str((hop_ or {}).get("ref") or "").strip()
    if kind != "proxy" or not ref:
        raise ValueError("промежуточное звено должно быть прокси")
    new_h: dict = {"kind": "proxy", "ref": ref}
    if (hop_ or {}).get("type") in HOP_TYPES:
        new_h["type"] = hop_["type"]
    hops.insert(idx, new_h)
    chain["node_hop"] = len(hops) - 1
    chain["exit_node"] = True


def insert_hop(chain: dict, index: int, hop_: dict) -> None:
    if is_service(chain):
        insert_service_hop(chain, index, hop_)
        return
    hops = chain.setdefault("hops", [])
    if len(hops) >= MAX_HOPS:
        raise ValueError(f"a chain has at most {MAX_HOPS} hops")
    hops.insert(max(0, min(int(index), len(hops))), {"kind": hop_["kind"], "ref": hop_["ref"]})


def replace_hop(chain: dict, index: int, hop_: dict) -> None:
    hops = chain.setdefault("hops", [])
    if not 0 <= index < len(hops):
        raise IndexError(index)
    old = hops[index]
    hops[index] = {"kind": hop_["kind"], "ref": hop_["ref"]}
    if old.get("pool_source") == POOL_BRIDGE and hop_["kind"] == "proxy":     # the bridge of a service chain
        hops[index].update({k: copy.deepcopy(v) for k, v in old.items() if k not in ("kind", "ref")})
        return
    new = hops[index]
    if old.get("id"):                       # the place keeps its service id (the hop slot, not the proxy)
        new["id"] = old["id"]
    if hop_["kind"] == "proxy":
        if old.get("lock"):
            new["lock"] = True
        if old.get("socket") is True and index >= 1:      # the place stays "through the node's own socket"
            new["socket"] = True
        if old.get("fast") is True:
            new["fast"] = True
        if old.get("reserve") is True and index >= 1:     # the place stays reserved (its pool: the new proxy)
            new["reserve"], new["auto"], new["pool"] = True, True, [hop_["ref"]]
        if hop_sets(old) and old.get("kind") == "proxy":
            _store_sets(new, hop_sets(old))             # sync_sets fills the pool
            new["auto"], new["pool"] = True, [hop_["ref"]]
        par = [s for s in hop_parallel(old) if s != hop_["ref"]]
        if par:                                         # the place keeps its parallel reserve nodes
            new[PARALLEL_KEY] = par
            ps = {s: list(ids) for s, ids in hop_parallel_sets(old).items() if s in par}
            if ps:
                new[PARALLEL_SETS_KEY] = ps
    if hop_.get("type") in HOP_TYPES:
        new["type"] = hop_["type"]


def hop_auto(hop_: Optional[dict]) -> bool:
    """The hop is picked automatically from its pool when it fails (a dynamic pool - "pool_source" - counts even
    when the last computed one is empty). A locked hop (🔒 "lock") is never picked automatically."""
    h = hop_ or {}
    return bool(h.get("kind") == "proxy" and h.get("auto") and not h.get("lock")
                and (h.get("pool") or h.get("pool_source") == POOL_BRIDGE))


# ── a hop through the node's own socket, clones (decision of the user 09.11.2026) ──
def hop_socket(hop_: Optional[dict]) -> bool:
    """Hop 2..N "socket": a RUNNING node of it is used through its own local socket (any proto: WireGuard,
    AmneziaWG...) - the node keeps its own route (direct or its On-Bridge chain) and its key; nothing rides this
    chain. A stopped proxy of CHAIN_PROTOS is dialled through the previous hop as usual."""
    h = hop_ or {}
    return bool(h.get("kind") == "proxy" and h.get("socket") is True)


def socket_port(hop_: Optional[dict], nodes=()) -> int:
    """The local port the chain uses for a socket hop now (its node runs), 0 - dial it / unknown."""
    if not hop_socket(hop_):
        return 0
    node = _node(nodes, str((hop_ or {}).get("ref") or ""))
    return _node_port(node) if node and node.get("running") else 0


def set_hop_socket(chain: dict, index: int, on: bool) -> dict:
    hops = (chain or {}).get("hops") or []
    if not 1 <= index < len(hops):
        raise ValueError("через сокет узла - только звенья 2..N (bridge1 и так через сокет)")
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("через сокет - только звено-прокси")
    if _is_service_exit(chain, index):
        raise ValueError(SERVICE_LOCKED)
    if on:
        h["socket"] = True
        h.pop("reserve", None)              # a reserved hop never uses the node (the node is stopped)
        h.pop("type", None)                 # several types in its pool: no type of its own, no (one-type) set
        _store_sets(h, [])
    else:
        h.pop("socket", None)
    return h


# ── fastest favorites with reserved exits (decision of the user 09.11.2026) ──
def hop_fast(hop_: Optional[dict]) -> bool:
    """"fast" on a hop with auto-pick: the Watcher measures every live candidate all the time and takes the
    working one with the lowest ping (FAST_GAIN_PCT / FAST_GAIN_MS / FAST_HOLD_S), not only on a failure."""
    h = hop_ or {}
    return bool(h.get("fast") is True and hop_auto(h))


def hop_reserve(hop_: Optional[dict]) -> bool:
    """"reserve" on a proxy hop 2..N: every WireGuard / AmneziaWG proxy of its pool is RESERVED by the chain while
    it is kept up (the host stops the node and refuses to start it) and the chain runs private copies of them."""
    h = hop_ or {}
    return bool(h.get("kind") == "proxy" and h.get("reserve") is True)


def set_hop_fast(chain: dict, index: int, on: bool) -> dict:
    """"fast" of hop `index` (a proxy hop; it acts while the hop has auto-pick and is not 🔒)."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("быстрейший - только у звена-прокси (у группы свой порядок резерва)")
    if _is_service_exit(chain, index):
        raise ValueError(SERVICE_LOCKED)
    if on:
        h["fast"] = True
        if not h.get("pool"):
            h["pool"] = [h["ref"]]
        h["auto"] = True
    else:
        h.pop("fast", None)
    return h


def set_hop_reserve(chain: dict, index: int, on: bool, nodes=()) -> dict:
    """"reserve" of hop `index` (2..N of an ordinary chain, a WireGuard / AmneziaWG proxy): on - auto-pick on, the
    current proxy in the pool, no "socket" (a reserved hop never uses the node: the node is stopped), no stored
    type (the pool mixes WireGuard and AmneziaWG); a bound set that does not fit is unbound by sync_sets.
    ValueError - the reason."""
    hops = (chain or {}).get("hops") or []
    if not 1 <= index < len(hops):
        raise ValueError("резервное звено - только звенья 2..N")
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("резервное звено - только звено-прокси")
    if _is_service_exit(chain, index):
        raise ValueError(SERVICE_LOCKED)
    if not on:
        h.pop("reserve", None)
        return h
    proto = str((_node(nodes, str(h.get("ref") or "")) or {}).get("proto") or "")
    if nodes and proto not in RESERVE_PROTOS:
        raise ValueError(f"резервное звено - только WireGuard / AmneziaWG, а прокси - {proto_title(proto) or '?'}")
    h["reserve"] = True
    h.pop("socket", None)
    h.pop("type", None)
    h["auto"] = True
    pool = _clean_pool(h.get("pool"))
    if h["ref"] not in pool:
        pool.insert(0, h["ref"])
    h["pool"] = pool                        # a bound set that does not fit (no WireGuard / AmneziaWG): sync_sets
    return h


def reserve_pool(hop_: Optional[dict]) -> list[str]:
    """What a reserved hop holds in reserve: its current proxy, its parallel reserve proxies, and its pool while
    auto-pick works (a 🔒 hop holds only the current and parallel ones - the pool waits for later)."""
    h = hop_ or {}
    if not hop_reserve(h):
        return []
    sids = [str(h.get("ref") or "")] + hop_parallel_nodes(h)
    if hop_auto(h):
        sids += _clean_pool(h.get("pool"))
    return _clean_pool(sids)


# ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
# hop["parallel"] = [sid, ...]: proxies that run AT THE SAME TIME as the hop at its level (as "Главный ∥ мост" does
# for the bridge): the chain's xray holds every one of them next to the hop's own proxy; PRIORITY FAILOVER (decision
# of the user 18.11.2026, after chain-16 went out through the faster reserve KZ instead of the main US node): the
# hop's own proxy carries the level always, reserve 1, 2, 3 - in this order only while all before it are dead, back
# to the main one as soon as it answers (chain_runtime._add_levels: a ladder of one-member balancers + fallbackTag,
# observatory every 2 s; par_active - which member carries the level now) - no restart, no re-pick. ANY hop of the row (decision
# of the user 18.11.2026, second round): hop 1 (also an app group, also of a chain with sub-chains / "Главный ∥ мост"
# - there every unit has ITS OWN list next to its own bridge: the main unit - this hop, a sub - its "hop" (third
# round, chains_failover.PAR_OWN / unit_parallel; an older shared list is copied to every sub on read)) - running
# nodes through their sockets; hops
# 2..N (also the node hop, a socket hop, a reserved hop: the member is an alternative outbound of the same level
# next to the hop's own socket / private copy) - VLESS / WireGuard / SOCKS5 dialled through the level before, and
# next to a node / socket / reserved hop also a node of its own process (AmneziaWG, OpenVPN) through its socket.
# settings.json "parallel_nodes" (⚙ / the chain card switch "Резервный узел"): false - every stored member is kept
# but nothing runs ("＋" hidden, the cards inactive).
PARALLEL_KEY = "parallel"
PARALLEL_SETS_KEY = "parallel_sets"
MAX_PARALLEL = 3
PARALLEL_NODES_KEY = "parallel_nodes"
#: runtime-only member id for Main Node on parallel hop-1 of ordinary chains (NEVER stored in hop.parallel,
#: NOT counted toward MAX_PARALLEL)
MAIN_PARALLEL_ID = "@main"
MAIN2_PARALLEL_ID = "@main2"
MAIN_CARRIER_IDS = (MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID)
PAR_OFF = "«Резервный узел» выключен в настройках - включите его (⚙ или переключатель «Резервный узел» в карточке)"
PAR_FULL = f"у звена уже {MAX_PARALLEL} резервных узла - больше нельзя"
# kept for older importers (18.11.2026, first round: these hops had no "＋"); no longer returned by parallel_problem
PAR_FRONT = ("bridge1 цепочки с сабцепочками или «Главный ∥ мост» уже резервируют единицы (у каждой свой мост): "
             "добавьте сабцепочку")
PAR_GROUP = "bridge1 - группа приложения: у неё свой порядок резерва"
PAR_NODE = ("звено-узел работает своим процессом (свой ключ, мост цепочки): параллельный узел ему не поставить - "
            "путь к узлу резервируют «Главный ∥ мост» и сабцепочки")
PAR_SOCKET = ("звено через сокет узла: узел держит свой маршрут - параллельный резервный узел не поддерживается "
              "(выключите «через сокет узла»)")
PAR_RESERVE = "резервное звено (приватные копии ключей) - параллельный резервный узел не поддерживается"


def parallel_nodes_enabled(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "parallel_nodes" ("Резервный узел", ⚙): True by default and when the settings cannot be read
    (the members stored before the switch existed keep running); only an explicit false turns it off."""
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            return True
    try:
        return get(PARALLEL_NODES_KEY, True) is not False
    except Exception:
        return True


def hop_parallel(hop_: Optional[dict]) -> list[str]:
    """The parallel reserve nodes of a hop (sids, at most MAX_PARALLEL, never the hop's own ref or MAIN_PARALLEL_ID):
    a proxy hop or an app group hop 1."""
    h = hop_ or {}
    if h.get("kind") not in HOP_KINDS:
        return []
    ref = str(h.get("ref") or "") if h.get("kind") == "proxy" else ""
    return [s for s in _clean_pool(h.get(PARALLEL_KEY)) if s != ref and s != MAIN_PARALLEL_ID][:MAX_PARALLEL]


def hop_parallel_nodes(hop_: Optional[dict]) -> list[str]:
    """hop_parallel without the special carrier members CARRIER_IDS ("@main" / "@main2" / "@reserve" / "@reserve2"
    - service chains, not proxies): the proxies a hop holds as reserves (node starts, ref counts, bridge claims,
    the direct plan of the TUN)."""
    return [s for s in hop_parallel(hop_) if s not in CARRIER_IDS]


def _clean_parallel_sets(raw: Any, members: Iterable[str]) -> dict[str, list[str]]:
    if not isinstance(raw, dict):
        return {}
    allowed = set(members or ())
    out: dict[str, list[str]] = {}
    for sid, raw_ids in raw.items():
        if not isinstance(sid, str):
            continue
        s = sid.strip()
        if not s or s not in allowed or s in CARRIER_IDS:
            continue
        ids = [x for x in _clean_set_ids(raw_ids) if _set_ref_ok(x)]
        if ids:
            out[s] = ids
    return out


def _store_parallel_sets(h: dict, mapping: Optional[dict]) -> None:
    cleaned = _clean_parallel_sets(mapping, hop_parallel(h))
    if cleaned:
        h[PARALLEL_SETS_KEY] = cleaned
    else:
        h.pop(PARALLEL_SETS_KEY, None)


def hop_parallel_sets(hop_: Optional[dict], sid: Optional[str] = None) -> Any:
    """Favorites sets bound to parallel reserve member(s) of `hop_`.
    If `sid` is given: `list[str]` of cleaned set ids for that `sid` (only if `sid in hop_parallel(hop_)`).
    If `sid` is None: `dict[str, list[str]]` for all members in `hop_parallel(hop_)` that have sets."""
    h = hop_ or {}
    cleaned = _clean_parallel_sets(h.get(PARALLEL_SETS_KEY), hop_parallel(h))
    if sid is not None:
        return list(cleaned.get(str(sid or "").strip(), []))
    return cleaned


def parallel_set_candidates(data: Optional[dict], chain: dict, index: int, set_ids: Iterable[str],
                            nodes=(), apps_data=None, front: Optional[bool] = None,
                            enabled: Optional[bool] = None, rsv: Any = None,
                            rsvs: Optional[dict] = None) -> list[str]:
    """Proxies from the union of `set_ids` that pass `parallel_candidate_problem` for hop `index`
    (skipping nodes held by `watcher_hold`). For `index == 0`, running proxies come first."""
    clean_ids = _clean_set_ids(set_ids)
    if not clean_ids:
        return []
    union = set_union(data, clean_ids, nodes)
    ok: list[str] = []
    for cand in union:
        if watcher_hold(cand):
            continue
        why = parallel_candidate_problem(chain, index, cand, nodes=nodes, apps_data=apps_data,
                                         front=front, enabled=enabled, rsv=rsv, rsvs=rsvs, data=data)
        if not why:
            ok.append(cand)
    if index == 0 and nodes:
        ok.sort(key=lambda s: not bool((_node(nodes, s) or {}).get("running")))
    return ok


def add_parallel_sets(data: Optional[dict], chain: dict, index: int, set_ids: Iterable[str], *,
                      sid: str = "", nodes=(), apps_data=None, front: Optional[bool] = None,
                      enabled: Optional[bool] = None, rsv: Any = None,
                      rsvs: Optional[dict] = None) -> tuple[dict, str]:
    """Add a parallel reserve slot on hop `index` backed by favorites `set_ids`.
    Validates that at least one existing set is given, picks `sid` (given or first valid from
    `parallel_set_candidates`), calls `add_parallel`, stores `h[PARALLEL_SETS_KEY][sid]`, and returns `(h, sid)`."""
    hops = (chain or {}).get("hops") or []
    if 0 <= index < len(hops) and len(hop_parallel(hops[index])) >= MAX_PARALLEL:
        raise ValueError(PAR_FULL)
    why = parallel_problem(chain, index, front, enabled)
    if why:
        raise ValueError(why)
    clean_ids = _clean_set_ids(set_ids)
    if not clean_ids:
        raise ValueError(NO_SETS_CHOSEN)
    for x in clean_ids:
        st = find_set(data, x) if _set_ref_ok(x) else None
        if st is None or not _clean_types(st):
            raise ValueError(f"нет такого набора: {x}")
    chosen = str(sid or "").strip()
    if not chosen:
        cands = parallel_set_candidates(data, chain, index, clean_ids, nodes=nodes, apps_data=apps_data,
                                        front=front, enabled=enabled, rsv=rsv, rsvs=rsvs)
        if not cands:
            raise ValueError("в выбранных наборах нет подходящего прокси для резервного узла")
        chosen = cands[0]
    h = add_parallel(chain, index, chosen, nodes=nodes, apps_data=apps_data, front=front,
                     enabled=enabled, rsv=rsv, rsvs=rsvs, data=data)
    ps = hop_parallel_sets(h)
    ps[chosen] = list(clean_ids)
    _store_parallel_sets(h, ps)
    return h, chosen


def rotate_parallel_set_member(data: Optional[dict], chain: dict, index: int, sid: str, *,
                               nodes=(), apps_data=None, skip: Iterable[str] = (),
                               prefer_running: bool = True) -> Optional[str]:
    """Rotate parallel member `sid` on hop `index` to the next fitting proxy from its bound `parallel_sets`.
    Replaces `sid` in-place in `h["parallel"]`, moves `h[PARALLEL_SETS_KEY][new_sid] = sets`, and returns `new_sid`
    (or `None` when no replacement fits)."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return None
    h = hops[index]
    sid = str(sid or "").strip()
    cur = hop_parallel(h)
    if not sid or sid not in cur:
        return None
    sets = hop_parallel_sets(h, sid)
    if not sets:
        return None
    union = set_union(data, sets, nodes)
    if not union:
        return None
    if sid in union:
        start = union.index(sid) + 1
        ordered = union[start:] + union[:start]
    else:
        ordered = list(union)
    excl = {sid} | set(cur) | {str(x).strip() for x in (skip or ()) if str(x or "").strip()}
    tmp = dict(chain)
    tmp_hops = [dict(x) for x in hops]
    tmp_h = dict(h)
    rest_par = [x for x in cur if x != sid]
    if rest_par:
        tmp_h[PARALLEL_KEY] = rest_par
    else:
        tmp_h.pop(PARALLEL_KEY, None)
    tmp_hops[index] = tmp_h
    tmp["hops"] = tmp_hops
    valid: list[str] = []
    for cand in ordered:
        if cand in excl or watcher_hold(cand):
            continue
        why = parallel_candidate_problem(tmp, index, cand, nodes=nodes, apps_data=apps_data, data=data)
        if not why:
            valid.append(cand)
    if not valid:
        return None
    if prefer_running and nodes:
        valid.sort(key=lambda s: not bool((_node(nodes, s) or {}).get("running")))
    new_sid = valid[0]
    ps = hop_parallel_sets(h)
    ps.pop(sid, None)
    pos = cur.index(sid)
    new_par = list(cur)
    new_par[pos] = new_sid
    h[PARALLEL_KEY] = new_par
    ps[new_sid] = list(sets)
    _store_parallel_sets(h, ps)
    return new_sid


def _runs_front(chain: dict) -> bool:
    try:
        import chains_failover
        return chains_failover.runs_front(chain)
    except Exception:                          # noqa: BLE001 - no settings: as without the front
        return bool(chain.get("subs"))


def parallel_problem(chain: Optional[dict], index: int, front: Optional[bool] = None,
                     enabled: Optional[bool] = None) -> str:
    """Why hop `index` cannot run parallel reserve nodes ("" - it can; the stored ones of such a hop are not used).
    Any hop of the row can (18.11.2026); only settings "parallel_nodes" off (`enabled` - its value, None - read)
    stops them all — except a Main Node in a managed mode (`!= "manual"`), where parallel slots are part of the mode.
    `front` - kept for the callers (hop 1 of a front chain runs them in every unit now)."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return "нет такого звена"
    managed_main = is_system_tun(chain) and system_tun_mode(main_slot(chain)) != MAIN_MODE_MANUAL
    if not managed_main and not (parallel_nodes_enabled() if enabled is None else enabled):
        return PAR_OFF
    if hops[index].get("kind") not in HOP_KINDS:
        return "звено не поддерживает резервный узел"
    return ""


def own_process_member(chain: dict, index: int) -> bool:
    """A node of its own process (AmneziaWG, OpenVPN) may be a reserve node of hop `index` through its own socket
    (no dialerProxy - as the hop itself): hop 1, the node hop, a socket hop, a reserved hop (its own outbound is a
    socket / private copy too)."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return False
    h = hops[index]
    return index == 0 or (index >= 1 and index == node_index(chain)) or hop_socket(h) or hop_reserve(h)


def _unit_bridges(chain: dict) -> list[str]:
    """The bridges (hop 1 refs) of the chain's failover sub-chains."""
    out = []
    for s in (chain or {}).get("subs") or []:
        if not isinstance(s, dict):
            continue
        hop_ = s.get("hop") if isinstance(s.get("hop"), dict) else {}
        ref = str(s.get("ref") or hop_.get("ref") or "")
        if ref:
            out.append(ref)
    return out


def parallel_candidate_problem(chain: dict, index: int, sid: str, nodes=(), apps_data=None,
                               front: Optional[bool] = None, enabled: Optional[bool] = None,
                               rsv: Any = None, rsvs: Optional[dict] = None, data: Optional[dict] = None) -> str:
    """Why proxy `sid` cannot be a parallel reserve node of hop `index` ("" - it can). `sid` RESERVE_ID ("@reserve")
    / RESERVE2_ID ("@reserve2") - the chain "Резервный узел" / "Резервный узел 2" (reserve_member_problem of that
    slot; `rsvs` {slot: chain / False - none / RSV_OFF - switched off / None - not checked}, without it {1: `rsv`};
    `data` - the missing slots from it + the cycle graph reserve_loop). "@reserve" and "@reserve2" may stand at
    several levels of one chain and TOGETHER at one level (only the same id twice is refused; both count in
    MAX_PARALLEL)."""
    why = parallel_problem(chain, index, front, enabled)
    if why:
        return why
    hops = chain.get("hops") or []
    h = hops[index]
    sid = str(sid or "").strip()
    if not sid:
        return "не выбран прокси"
    if sid in MAIN_CARRIER_IDS:
        return "Главный узел добавляется переключателем «Параллельный Главный узел»"
    if sid in RESERVE_IDS:
        slot = slot_of_id(sid)
        if sid in hop_parallel(h) or (h.get("kind") == "proxy" and str(h.get("ref") or "") == sid):
            return reserve_text(slot, "twice")
        return reserve_member_problem(chain, _rsv_for(slot, rsv, rsvs, data), slot, data)
    if h.get("kind") == "proxy" and sid == str(h.get("ref") or ""):
        return "это сам узел звена"
    if sid in hop_parallel(h):
        return "уже резервный узел этого звена"
    for i, o in enumerate(hops):
        if i != index and ((o.get("kind") == "proxy" and str(o.get("ref") or "") == sid) or sid in hop_parallel(o)):
            return f"уже в цепочке ({role(i, len(hops))})"
    if sid in _unit_bridges(chain):
        return "уже мост сабцепочки этой цепочки"
    node = _node(nodes, sid)
    if nodes and node is None:
        return "нет такого прокси"
    geo = geo_problem(chain, sid, nodes, apps_data) if nodes else ""
    if geo:
        return geo
    if index == 0:                              # through its own socket, as hop 1 itself
        if nodes and not _node_port(node):
            return "у узла нет локального порта"
        base = [dict(x) for x in hops]
        base[0] = {k: v for k, v in hops[0].items() if k != PARALLEL_KEY}
        base[0]["kind"] = "proxy"               # an app group hop 1: the member is a proxy in its place
        base[0]["ref"] = "\x00"                 # hop_problem: a new proxy at place 1, not "the same one"
        why = hop_problem(base, 0, hop("proxy", sid), nodes, apps_data, chain_id=str(chain.get("id") or ""))
        return why if why != "это звено уже есть в цепочке" else "уже в цепочке"
    proto = str((node or {}).get("proto") or "")
    if nodes and proto not in CHAIN_PROTOS:
        if own_process_member(chain, index):    # next to a node / socket / reserved hop: through its own socket
            return "" if _node_port(node) else "у узла нет локального порта"
        return (f"{proto_title(proto) or 'этот тип'} работает в своём процессе: параллельно обычному звену 2..N - "
                "только VLESS / WireGuard / SOCKS5 (узел своего процесса - к звену-узлу или звену через сокет узла)")
    cb = chain_bridge_of(node)
    if cb and cb.get("chain") != chain.get("id"):
        return f"узел уже едет по цепочке {cb.get('name') or cb.get('chain')}: параллельно его не поставить"
    if proto == "wireguard" and _busy_wg(chain, hop("proxy", sid), nodes, apps_data):
        return ("ключ WireGuard занят (узел запущен или стоит в приложении) - два сеанса одного ключа выбивают "
                "друг друга")
    return ""


def add_parallel(chain: dict, index: int, sid: str, nodes=(), apps_data=None, front: Optional[bool] = None,
                 enabled: Optional[bool] = None, rsv: Any = None, rsvs: Optional[dict] = None,
                 data: Optional[dict] = None) -> dict:
    """"＋ параллельно": proxy `sid` (or RESERVE_ID - the chain "Резервный узел") becomes a parallel reserve node of
    hop `index`. ValueError - the reason. `rsv` - as parallel_candidate_problem."""
    hops = (chain or {}).get("hops") or []
    if 0 <= index < len(hops) and len(hop_parallel(hops[index])) >= MAX_PARALLEL:
        raise ValueError(PAR_FULL)
    why = parallel_candidate_problem(chain, index, sid, nodes, apps_data, front, enabled, rsv, rsvs, data)
    if why:
        raise ValueError(why)
    h = hops[index]
    h[PARALLEL_KEY] = hop_parallel(h) + [str(sid).strip()]
    return h


def remove_parallel(chain: dict, index: int, sid: str) -> bool:
    """"×" of a parallel reserve node: False - hop `index` has no such node."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return False
    h = hops[index]
    cur = hop_parallel(h)
    if sid not in cur:
        return False
    left = [s for s in cur if s != sid]
    if left:
        h[PARALLEL_KEY] = left
    else:
        h.pop(PARALLEL_KEY, None)
    _store_parallel_sets(h, hop_parallel_sets(h))
    return True


def set_parallel(chain: dict, index: int, sids: Iterable[str], nodes=(), apps_data=None,
                 front: Optional[bool] = None, enabled: Optional[bool] = None, rsv: Any = None,
                 rsvs: Optional[dict] = None, data: Optional[dict] = None) -> dict:
    """The whole list of parallel reserve nodes of hop `index` (PATCH {parallel: [...]}): [] - none. Every new one is
    checked as add_parallel; nothing changes on a ValueError."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    want = _clean_pool(list(sids or []))
    if len(want) > MAX_PARALLEL:
        raise ValueError(PAR_FULL)
    h = hops[index]
    keep = copy.deepcopy(h)
    old_ps = hop_parallel_sets(h)
    h.pop(PARALLEL_KEY, None)
    try:
        for sid in want:
            add_parallel(chain, index, sid, nodes, apps_data, front, enabled, rsv, rsvs, data)
    except ValueError:
        h.clear()
        h.update(keep)
        raise
    _store_parallel_sets(h, old_ps)
    return h


# ── "Резервный узел" card: the global pool of reserve nodes (decision of the user 18.11.2026) ──
# settings.json "reserve_pool" = {"nodes": [sid, ...] (priority 1..N, at most MAX_POOL), "auto": bool,
# "default_all": bool}: the card "Резервный узел" (right after the main node in the chain list) keeps it; "＋ резерв"
# of a hop offers these nodes first; "default_all" (off by default - no chain restarts unexpectedly) - a level WITHOUT
# its own reserves takes the first fitting pool nodes (at most MAX_PARALLEL; "auto" - the healthy ones first) as its
# reserves; a hop's own list ("parallel") always wins. No key - an empty pool, nothing changes (no migration needed:
# the stored per-hop lists and "parallel_nodes" are kept as they are).
RESERVE_POOL_KEY = "reserve_pool"
MAX_POOL = 10


def reserve_pool_settings(get: Optional[Callable[..., Any]] = None, raw: Any = None) -> dict:
    """(NOT reserve_pool(hop) - the reserve of a hop, a different function with an older name) settings "reserve_pool" normalized: {"nodes": [sid, ...], "auto": bool, "default_all": bool}; `raw` - the stored
    value as is (None - read through `get` / settings_manager)."""
    if raw is None:
        if get is None:
            try:
                import settings_manager
                get = settings_manager.get_setting
            except Exception:
                get = None
        try:
            raw = get(RESERVE_POOL_KEY, None) if get is not None else None
        except Exception:
            raw = None
    raw = raw if isinstance(raw, dict) else {}
    return {"nodes": _clean_pool(raw.get("nodes"))[:MAX_POOL], "auto": raw.get("auto") is True,
            "default_all": raw.get("default_all") is True}


def pool_order(pool: dict, nodes=()) -> list[str]:
    """The pool nodes in the order a level takes them: the priority order; "auto" - the healthy ones (NODE_LIST
    "healthy") first, each group in priority order."""
    sids = list((pool or {}).get("nodes") or [])
    if not (pool or {}).get("auto") or not nodes:
        return sids
    ok = {str(n.get("sid") or "") for n in nodes or () if isinstance(n, dict) and n.get("healthy")}
    return [s for s in sids if s in ok] + [s for s in sids if s not in ok]


def pool_fit(chain: dict, index: int, nodes=(), apps_data=None, pool: Optional[dict] = None,
             limit: int = MAX_PARALLEL, enabled: Optional[bool] = None) -> list[str]:
    """The pool nodes (pool_order) that fit hop `index` as reserves next to its own list (parallel_candidate_problem,
    the ones taken counted), at most `limit`."""
    pool = reserve_pool_settings() if pool is None else pool
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops) or limit <= 0:
        return []
    tmp = dict(chain)
    tmp["hops"] = [dict(h) for h in hops]
    out: list[str] = []
    for sid in pool_order(pool, nodes):
        if len(out) >= limit:
            break
        tmp["hops"][index][PARALLEL_KEY] = hop_parallel(hops[index]) + out
        try:
            why = parallel_candidate_problem(tmp, index, sid, nodes, apps_data, enabled=enabled)
        except Exception:                      # noqa: BLE001 - a broken node never breaks the chain
            why = "?"
        if not why:
            out.append(sid)
    return out


def pool_levels(chain: Optional[dict], nodes=(), apps_data=None, pool: Optional[dict] = None,
                enabled: Optional[bool] = None, rsv: Any = None, rsvs: Optional[dict] = None,
                data: Optional[dict] = None) -> dict[int, list[str]]:
    """{hop index: ["@reserve", "@reserve2"]} - every level WITHOUT its own list takes the reserve chains whose
    "default_all" is on, in slot order (18.11.2026: the reserve node is a service chain, no longer a pool of
    proxies). Slot 1: settings "reserve_pool" "default_all" (`pool`); slot 2: `pool`["reserve2"] ({"enabled",
    "default_all"}, reserve_settings(2)) - `pool` None reads both from the settings, a `pool` without "reserve2"
    - slot 2 off (the old callers). {} - "parallel_nodes" off (`enabled`) / the chain is a reserve chain itself
    (default_all never gives reserves to the reserve chains) / no slot fits. A slot is left out while
    reserve_member_problem says so: its chain `rsvs`[k] (without `rsvs` - {1: `rsv`}, `data` fills the rest) is
    False (none) / RSV_OFF / a cycle through the main node / reserve_loop (with `data`); None - not checked (the
    runner leaves the member out while it has no port)."""
    read = pool is None
    pool = reserve_pool_settings() if pool is None else pool
    if not (parallel_nodes_enabled() if enabled is None else enabled):
        return {}
    hops = (chain or {}).get("hops") or []
    if not hops or is_reserve_chain(chain):
        return {}
    p2 = pool.get(RESERVE2_KEY) if isinstance(pool, dict) else None
    if not isinstance(p2, dict):
        p2 = reserve_settings(2) if read else {"enabled": False, "default_all": False}
    on = {1: bool(pool.get("default_all")),
          2: bool(p2.get("default_all")) and p2.get("enabled", True) is not False}
    ids: list[str] = []
    for k in RESERVE_SLOTS:
        if not on[k]:
            continue
        r = _rsv_for(k, rsv, rsvs, data)
        if k != 1 and r is None and rsvs is None and data is None:
            continue                            # slot 2 is never given without knowing its chain
        if reserve_member_problem(chain or {}, r, k, data):
            continue
        ids.append(reserve_id(k))
    if not ids:
        return {}
    out: dict[int, list[str]] = {}
    for i, h in enumerate(hops):
        if h.get("kind") in HOP_KINDS and not hop_parallel(h):
            own = str(h.get("ref") or "") if h.get("kind") == "proxy" else ""
            m = [x for x in ids if x != own]
            if m:
                out[i] = m
    return out


def level_parallel(chain: Optional[dict], index: int, nodes=(), apps_data=None, pool: Optional[dict] = None,
                   levels: Optional[dict] = None, rsv: Any = None, rsvs: Optional[dict] = None,
                   data: Optional[dict] = None) -> tuple[list[str], bool]:
    """(the reserves hop `index` runs, True - they come from "default_all" = the chains "Резервный узел" /
    "Резервный узел 2"): its own list, else pool_levels (`levels` - computed once by the caller)."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return [], False
    own = hop_parallel(hops[index])
    if own:
        return own, False
    if levels is None:
        levels = pool_levels(chain, nodes, apps_data, pool, rsv=rsv, rsvs=rsvs, data=data)
    got = list(levels.get(index) or [])
    return got, bool(got)


def par_active(rows: Iterable[Any]) -> int:
    """Which member of a "Резервный узел" level carries its traffic (priority failover, 18.11.2026 second decision -
    the same order as chain_runtime._add_levels): `rows` - the members in order (0 - the hop's own proxy, then the
    reserves), each a bool / None or a dict with "ok"; the first one that answers (ok True). None answers - 0: the
    xray ladder ends on the hop's own proxy (as before the first observation)."""
    for j, r in enumerate(rows or []):
        ok = r.get("ok") if isinstance(r, dict) else r
        if ok is True:
            return j
    return 0


# ── "Резервный узел" as a SERVICE CHAIN (decision of the user 18.11.2026, webui_proto/docs/RESERVE_CHAIN_CONTRACT.md) ──
# The reserve node is no longer a pool of proxies but ONE ordinary chain with the flag "reserve_node": true (made by
# the main node's pattern: ensure_reserve_chain on the switch-on, never removed - hidden while settings
# "parallel_nodes" is off), with every customization of a chain (hops, auto, sets, "Прямой режим", sub-chains /
# failover units). Its own local port (CHAIN_PORTS) is the reserve of other chains: a level's member RESERVE_ID
# ("@reserve") in hop "parallel" (and in a unit's own list) is an outbound into the SOCKS port of the reserve chain
# (the chains mod: "socket:<port>", chain_runtime._add_levels - the same priority failover ladder, observatory 2 s);
# the reserve chain down - its port does not answer - the member is dead. "reserve_pool" "default_all" gives the
# levels without their own list "@reserve" (pool_levels). The old "reserve_pool" "nodes" are migrated once into the
# new chain: hop 1 - the first node ("auto" - an auto hop over all of them), a failover sub-chain per next node.
RESERVE_ID = "@reserve"
RESERVE_NODE_KEY = "reserve_node"
RESERVE_CHAIN_NAME = "Резервный узел"
RESERVE_LOCKED = "Резервный узел нельзя удалить - выключите «Резервный узел» в настройках (⚙)"
RESERVE_SELF = "Резервный узел не может быть резервом самого себя"
RESERVE_NONE = "Резервный узел ещё не создан - включите «Резервный узел» (⚙)"
RESERVE_TWICE = "Резервный узел уже стоит резервом этого звена"
RESERVE_CYCLE = ("цикл: Резервный узел идёт через Главный узел («Главный ∥ мост» или без «Прямого режима») - "
                 "Главному узлу его резервом не взять")
RESERVE_CYCLE_OFF = ("Главный узел берёт Резервный узел резервом: Резервному узлу нельзя идти через Главный узел "
                     "(«Главный ∥ мост» / выключить «Прямой режим») - сначала снимите «@reserve» у Главного узла")

# ── "Резервный узел 2" (decision of the user 18.11.2026, webui_proto/docs/RESERVE2_DONOR_CONTRACT.md §1.1) ──
# The second reserve chain: the same service chain as "Резервный узел" in slot 2 - flag "reserve_node": 2 (an int:
# the old code's `is True` sees an ordinary chain - a safe rollback), member id "@reserve2", settings "reserve2"
# {"enabled": false, "default_all": false}; it runs while "parallel_nodes" (the common switch of the reserves) AND
# "reserve2" "enabled" are on. No migration: a new one has no hops. "@reserve" and "@reserve2" may stand at one
# level together (both count in MAX_PARALLEL); a reserve chain may take the OTHER slot explicitly (never itself,
# never in a cycle - reserve_loop); "default_all" never gives reserves to the reserve chains.
RESERVE2_ID = "@reserve2"
RESERVE_IDS = (RESERVE_ID, RESERVE2_ID)
CARRIER_IDS = (MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID, RESERVE_ID, RESERVE2_ID)
_SAVED_BRIDGE_KEYS = ("ref", "pool_source", "bridge_src", "bridge_source", "sets", "pref", "pool_exclude")


def is_carrier_ref(ref: Any) -> bool:
    """True for a virtual carrier hop ref ("@main" / "@main2" / "@reserve" / "@reserve2")."""
    return str(ref or "") in CARRIER_IDS


def is_carrier_hop(hop_: Optional[dict]) -> bool:
    """True when `hop_` is a carrier hop ("@main" / "@main2" / "@reserve" / "@reserve2")."""
    return isinstance(hop_, dict) and is_carrier_ref(hop_.get("ref"))


def default_reserve_carriers(data: Optional[dict], *, slot: int = 1,
                             get: Optional[Callable[..., Any]] = None) -> list[str]:
    """Ordered enabled & cycle-free reserve carrier refs for a Main Node chain:
    slot 1 -> ['@reserve', '@reserve2'], slot 2 -> ['@reserve2', '@reserve'] for existing & enabled reserve chains,
    or [] when no reserve chains exist / are enabled."""
    order = (2, 1) if int(slot or 1) == 2 else (1, 2)
    out: list[str] = []
    for k in order:
        rc = reserve_chain(data, k)
        if not isinstance(rc, dict):
            continue
        if reserve_rides_main(rc):
            continue
        try:
            st = reserve_settings(k) if get is None else reserve_settings(k, get=get)
            if not st.get("enabled"):
                continue
        except Exception:
            if k == 2:
                continue
        out.append(reserve_id(k))
    return out


def default_main_carriers(data: Optional[dict], *, setting: Optional[dict] = None,
                          get: Optional[Callable[..., Any]] = None) -> list[str]:
    """Ordered Main Node carrier refs for Tier-3 chains: ['@main', '@main2'] when both Main 1 and Main 2
    exist and Main 2 is enabled, else ['@main']."""
    if setting is not None:
        st = _norm_system_tun_setting(setting, get)
        m2_on = bool(st.get("main2_enabled"))
    else:
        try:
            m2_on = bool(main2_enabled() if get is None else main2_enabled(get))
        except Exception:
            m2_on = False
    if m2_on and system_tun_chain(data, slot=1) is not None and system_tun_chain(data, slot=2) is not None:
        return [MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID]
    return [MAIN_PARALLEL_ID]


def is_bridgeless_onbridge(chain: Optional[dict]) -> bool:
    """True when `chain` is a service On-Bridge chain whose sole proxy bridge was removed (rides a carrier directly)."""
    hops = (chain or {}).get("hops") or []
    return is_service(chain) and len(hops) >= 2 and is_carrier_hop(hops[0])


def _clean_saved_bridge(raw: Any) -> dict:
    if not isinstance(raw, dict):
        return {}
    out: dict = {}
    for k in ("ref", "pool_source", "bridge_src", "bridge_source", "pref"):
        if isinstance(raw.get(k), str):
            out[k] = raw[k].strip()
    if "sets" in raw:
        sets = _clean_set_ids(raw.get("sets"))
        if sets:
            out["sets"] = sets
    if "pool_exclude" in raw:
        out["pool_exclude"] = _clean_pool(raw.get("pool_exclude"))
    for k in ("was_through_main", "was_parallel_main"):
        if raw.get(k) is True:
            out[k] = True
    return out
RESERVE_SLOTS = (1, 2)
RESERVE2_KEY = "reserve2"
RESERVE2_CHAIN_NAME = "Резервный узел 2"
RESERVE2_LOCKED = "Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)"
RESERVE2_SELF = "Резервный узел 2 не может быть резервом самого себя"
RESERVE2_NONE = "Резервный узел 2 ещё не создан - включите «Резервный узел 2» (⚙)"
RESERVE2_OFF = "«Резервный узел 2» выключен - включите его (⚙)"
RESERVE2_TWICE = "Резервный узел 2 уже стоит резервом этого звена"
RESERVE2_CYCLE = ("цикл: Резервный узел 2 идёт через Главный узел («Главный ∥ мост» или без «Прямого режима») - "
                  "Главному узлу его резервом не взять")
RESERVE2_CYCLE_OFF = ("Главный узел берёт Резервный узел 2 резервом: Резервному узлу 2 нельзя идти через Главный "
                      "узел («Главный ∥ мост» / выключить «Прямой режим») - сначала снимите «@reserve2» у Главного "
                      "узла")
RESERVE_LOOP = "цикл резервов: {path} - такой резерв никогда не поднимется"
#: an `rsvs` value: the reserve chain of the slot exists but the slot is switched off (reserve_text(slot, "off"))
RSV_OFF = "off"

_RESERVE_TEXTS = {
    1: {"locked": RESERVE_LOCKED, "self": RESERVE_SELF, "none": RESERVE_NONE, "off": PAR_OFF,
        "twice": RESERVE_TWICE, "cycle": RESERVE_CYCLE, "cycle_off": RESERVE_CYCLE_OFF,
        "missing": "Резервного узла у звена нет", "name": RESERVE_CHAIN_NAME},
    2: {"locked": RESERVE2_LOCKED, "self": RESERVE2_SELF, "none": RESERVE2_NONE, "off": RESERVE2_OFF,
        "twice": RESERVE2_TWICE, "cycle": RESERVE2_CYCLE, "cycle_off": RESERVE2_CYCLE_OFF,
        "missing": "Резервного узла 2 у звена нет", "name": RESERVE2_CHAIN_NAME},
}


def reserve_text(slot: int, kind: str) -> str:
    """The text of the reserve chain of `slot` (1 / 2): kind locked, self, none, off (slot 1 - PAR_OFF: its switch is
    "parallel_nodes"), twice, cycle, cycle_off (+ missing, name). KeyError - no such slot / kind."""
    return _RESERVE_TEXTS[int(slot)][kind]


def reserve_id(slot: int) -> str:
    """The member id of the reserve chain of `slot`: 1 - "@reserve", 2 - "@reserve2". ValueError - no such slot."""
    if slot not in RESERVE_SLOTS or isinstance(slot, bool):
        raise ValueError(f"reserve slot: {slot!r}")
    return RESERVE_IDS[slot - 1]


def slot_of_id(sid: Any) -> int:
    """The slot of a member id ("@reserve" - 1, "@reserve2" - 2), 0 - not a reserve chain."""
    s = str(sid or "").strip()
    return RESERVE_IDS.index(s) + 1 if s in RESERVE_IDS else 0


def reserve_slot(chain: Optional[dict]) -> int:
    """The slot of a reserve chain: "reserve_node" true - 1, 2 (an int, not a bool) - 2; 0 - not a reserve chain."""
    v = (chain or {}).get(RESERVE_NODE_KEY)
    if v is True:
        return 1
    if type(v) is int and v == 2:
        return 2
    return 0


def is_reserve_chain(chain: Optional[dict]) -> bool:
    """A service chain "Резервный узел" / "Резервный узел 2" (any slot; one per slot, never the main node)."""
    return bool(reserve_slot(chain))


is_reserve = is_reserve_chain


def reserve_chain(data: Optional[dict], slot: int = 1) -> Optional[dict]:
    """The reserve chain of `slot` in `data` (None - none)."""
    return next((c for c in (data or {}).get("chains", []) if isinstance(c, dict) and reserve_slot(c) == slot), None)


def rsvs_of(data: Optional[dict], on: Optional[dict] = None) -> dict:
    """{1: the reserve chain or False, 2: ...} - the `rsvs` of the reserve checks. `on` {slot: bool} (optional) - a
    slot switched off whose chain exists gets RSV_OFF (its member refused with reserve_text(slot, "off"))."""
    out: dict = {}
    for k in RESERVE_SLOTS:
        rc = reserve_chain(data, k) or False
        if rc and on is not None and on.get(k) is False:
            rc = RSV_OFF
        out[k] = rc
    return out


def reserve_settings(slot: int, get: Optional[Callable[..., Any]] = None) -> dict:
    """{"enabled": the result, "stored": the stored switch, "default_all": bool} of the reserve chain of `slot`.
    Slot 1: "parallel_nodes" (True by default) + "reserve_pool" "default_all"; slot 2: "reserve2" {"enabled",
    "default_all"} (both False by default), enabled = "parallel_nodes" AND "reserve2" "enabled". `get` - the settings
    reader (None - settings_manager; unreadable - the defaults)."""
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            get = None
    common = parallel_nodes_enabled(get) if get is not None else True
    if slot == 1:
        pool = reserve_pool_settings(get) if get is not None else {"default_all": False}
        return {"enabled": common, "stored": common, "default_all": pool.get("default_all") is True}
    if slot != 2:
        raise ValueError(f"reserve slot: {slot!r}")
    try:
        raw = get(RESERVE2_KEY, None) if get is not None else None
    except Exception:
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    stored = raw.get("enabled") is True
    return {"enabled": bool(common and stored), "stored": stored, "default_all": raw.get("default_all") is True}


def _rsv_for(slot: int, rsv: Any = None, rsvs: Optional[dict] = None, data: Optional[dict] = None) -> Any:
    """The reserve chain argument of slot `slot`: `rsvs`[slot]; without it - `rsv` for slot 1 (the old callers);
    else from `data` (False - none); None - not checked."""
    if isinstance(rsvs, dict) and slot in rsvs:
        return rsvs[slot]
    if slot == 1 and rsv is not None:
        return rsv
    if data is not None:
        return reserve_chain(data, slot) or False
    return None


def reserve_rides_main(rc: Optional[dict], default: Optional[bool] = None) -> bool:
    """The reserve chain reaches the net through the main node: "Главный ∥ мост" on or "Прямой режим" off."""
    return isinstance(rc, dict) and bool(rc) and (parallel_main(rc, default) or not tun_bypass(rc, default))


def uses_reserve(chain: Optional[dict], slot: Optional[int] = None) -> bool:
    """A hop / a unit of the chain holds the member of `slot` in its own list or as a carrier hop (None - any reserve chain)."""
    ids = RESERVE_IDS if slot is None else (reserve_id(slot),)
    hops = list((chain or {}).get("hops") or [])
    if hops and isinstance(hops[0], dict) and str(hops[0].get("ref") or "") in ids:
        return True
    return any(s in ids for h in hops + _sub_hops(chain or {})
               for s in hop_parallel(h))


def main_uses_reserve(data: Optional[dict], slot: Optional[int] = None) -> bool:
    return any(uses_reserve(c, slot) for c in system_tun_chains(data))


def _chain_label(c: Optional[dict]) -> str:
    ms = main_slot(c)
    if ms == 2:
        return SYSTEM_TUN_2_NAME
    if ms == 1:
        return SYSTEM_TUN_NAME
    k = reserve_slot(c)
    if k:
        return reserve_text(k, "name")
    return str((c or {}).get("name") or (c or {}).get("id") or "?")


def _active_main_chains(data: Optional[dict]) -> list[dict]:
    """Distinct main node chains currently serving chains and/or system TUN."""
    out: list[dict] = []
    for mc in (chains_main_chain(data), tun_main_chain(data)):
        if mc is not None and mc not in out:
            out.append(mc)
    return out


def _reserve_graph(data: Optional[dict]) -> dict[str, list[str]]:
    """The reserve edges of `data` (explicit lists only): X -> Rk while X holds "@reserve_k" in a hop / unit list;
    Rk -> the active main node(s) while Rk rides main (reserve_rides_main). default_all is soft: pool_levels never
    gives a slot that would close a cycle on this graph."""
    g: dict[str, list[str]] = {}
    mains = _active_main_chains(data)
    rcs = {k: reserve_chain(data, k) for k in RESERVE_SLOTS}
    for c in (data or {}).get("chains", []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        out = g.setdefault(cid, [])
        for k, rc in rcs.items():
            if rc is not None and str(rc.get("id") or "") != cid and uses_reserve(c, k):
                out.append(str(rc.get("id") or ""))
        if reserve_slot(c) and reserve_rides_main(c):
            for main in mains:
                mid = str(main.get("id") or "")
                if main is not c and mid and mid not in out:
                    out.append(mid)
    return g


def _graph_path(g: dict, src: str, dst: str) -> list[str]:
    """The shortest path src -> ... -> dst (ids, both ends included), [] - none."""
    prev: dict[str, Optional[str]] = {src: None}
    queue = [src]
    while queue:
        cur = queue.pop(0)
        if cur == dst:
            path = []
            node: Optional[str] = cur
            while node is not None:
                path.append(node)
                node = prev[node]
            return path[::-1]
        for nxt in g.get(cur, []):
            if nxt not in prev:
                prev[nxt] = cur
                queue.append(nxt)
    return []


def _loop_text(data: Optional[dict], ids: list[str], first: Optional[dict] = None) -> str:
    names = []
    for i, cid in enumerate(ids):
        c = first if (first is not None and i in (0, len(ids) - 1)) else find(data or {}, cid)
        names.append(_chain_label(c))
    return RESERVE_LOOP.format(path=" → ".join(names))


def reserve_loop(data: Optional[dict], chain: Optional[dict], slot: int) -> str:
    """"" - `chain` may take "@reserve_<slot>" without a cycle; else RESERVE_LOOP with the path ("Главный узел →
    Резервный узел → Резервный узел 2 → Главный узел"): the edge chain -> R_slot is refused while `chain` is
    reachable from R_slot (Р1 <-> Р2, Главный -> Р1 -> Р2 -> Главный, Rk through the main node). The reserve
    chain itself / no such chain - "" (reserve_member_problem says that)."""
    rc = reserve_chain(data, slot)
    cid = str((chain or {}).get("id") or "")
    if rc is None or not cid or str(rc.get("id") or "") == cid:
        return ""
    path = _graph_path(_reserve_graph(data), str(rc.get("id") or ""), cid)
    if not path:
        return ""
    return _loop_text(data, [cid] + path, chain)


def _main_reach_problem(data: Optional[dict], chain: Optional[dict]) -> str:
    """Reserve chain `chain` is about to ride the main node ("Главный ∥ мост" on / "Прямой режим" off): refused while
    an active main node reaches it (directly - reserve_text(slot, "cycle_off"), through another reserve chain -
    RESERVE_LOOP)."""
    k = reserve_slot(chain)
    mains = _active_main_chains(data)
    if not k or not mains:
        return ""
    g = _reserve_graph(data)
    cid = str((chain or {}).get("id") or "")
    for main in mains:
        path = _graph_path(g, str(main.get("id") or ""), cid)
        if path:
            if len(path) == 2:
                return reserve_text(k, "cycle_off")
            return _loop_text(data, path + [path[0]])
    return ""


def reserve_member_problem(chain: dict, rsv: Any = None, slot: int = 1, data: Optional[dict] = None) -> str:
    """Why `chain` cannot take the member of `slot` ("@reserve" / "@reserve2") as a reserve ("" - it can): the
    reserve chain of that slot itself (no self reference); `rsv` - that reserve chain (dict) / False - there is none
    / RSV_OFF - switched off / None - not checked (with `data` - taken from it); the main node while the reserve
    chain rides the main node (a cycle: the main node dead -> its reserve -> through the main node); the other
    reserve chain holding this one (a cycle Р1 <-> Р2); with `data` - any cycle of reserve_loop."""
    if reserve_slot(chain) == slot:
        return reserve_text(slot, "self")
    if rsv is None and data is not None:
        rsv = reserve_chain(data, slot) or False
    if rsv is None:
        return ""
    if rsv == RSV_OFF:
        return reserve_text(slot, "off")
    if not isinstance(rsv, dict):
        return reserve_text(slot, "none")
    if str(rsv.get("id") or "") == str((chain or {}).get("id") or ""):
        return reserve_text(slot, "self")
    if is_system_tun(chain) and reserve_rides_main(rsv):
        return reserve_text(slot, "cycle")
    own = reserve_slot(chain)
    if own and uses_reserve(rsv, own):              # Rk holds this reserve chain: Rj -> Rk -> Rj
        return _loop_text(data, [str(chain.get("id") or ""), str(rsv.get("id") or ""), str(chain.get("id") or "")],
                          chain) if data is not None else RESERVE_LOOP.format(
            path=" → ".join([_chain_label(chain), _chain_label(rsv), _chain_label(chain)]))
    if data is not None:
        return reserve_loop(data, chain, slot)
    return ""


def rsv_of(data: Optional[dict]) -> Any:
    """The `rsv` argument of the "@reserve" checks for `data`: the reserve chain, False - none."""
    return reserve_chain(data) or False


def reserve_mode_settings(slot: int = 1, get: Optional[Callable[..., Any]] = None, raw: Any = None) -> dict[str, Any]:
    """Normalized managed-mode settings of a reserve chain (`slot` 1 -> settings "reserve_pool", `slot` 2 -> settings
    "reserve2"): {"mode": manual|triple_vless_awg|triple_awg_awg|dual_awg_dual_awg, "entry_sets": [...],
    "exit_sets": [...]}."""
    reserve_id(slot)
    if raw is None:
        if get is None:
            try:
                import settings_manager
                get = settings_manager.get_setting
            except Exception:
                get = None
        key = RESERVE2_KEY if slot == 2 else RESERVE_POOL_KEY
        try:
            raw = get(key, None) if get is not None else None
        except Exception:
            raw = None
    raw = raw if isinstance(raw, dict) else {}
    mode = _norm_managed_mode(raw.get("mode"), DEFAULT_RESERVE_MODE)
    return {
        "mode": mode,
        "entry_sets": _clean_pool(raw.get("entry_sets")),
        "exit_sets": _clean_pool(raw.get("exit_sets")),
    }


def reserve_mode(slot: int = 1, get: Optional[Callable[..., Any]] = None) -> str:
    """Managed mode of reserve chain `slot` (1 or 2): manual | triple_vless_awg | triple_awg_awg | dual_awg_dual_awg."""
    return str(reserve_mode_settings(slot, get=get)["mode"])


def reserve_mode_sets(slot: int = 1, get: Optional[Callable[..., Any]] = None) -> tuple[list[str], list[str]]:
    """Optional (entry_sets, exit_sets) configured for reserve chain `slot` (1 or 2)."""
    st = reserve_mode_settings(slot, get=get)
    return list(st["entry_sets"]), list(st["exit_sets"])


def chain_managed_mode(chain: Optional[dict], get: Optional[Callable[..., Any]] = None) -> str:
    """Managed topology mode of a Main (slot 1/2) or Reserve (slot 1/2) chain, or `manual` for all other chains."""
    if not isinstance(chain, dict):
        return MAIN_MODE_MANUAL
    ms = main_slot(chain)
    if ms:
        return system_tun_mode(ms, get=get)
    rs = reserve_slot(chain)
    if rs:
        return reserve_mode(rs, get=get)
    return MAIN_MODE_MANUAL


def ensure_reserve_chain(data: dict, nodes=(), enabled: Optional[bool] = None, pool: Optional[dict] = None,
                         create: bool = True, slot: int = 1, *, mode: Optional[str] = None,
                         entry_sets: Optional[Iterable[str]] = None,
                         exit_sets: Optional[Iterable[str]] = None) -> tuple[Optional[dict], bool]:
    """The chain "Резервный узел" (slot 1) / "Резервный узел 2" (slot 2): made on the first switch-on (`enabled` -
    the result of its switch, None - reserve_settings(slot); `create`), once, never removed (hidden while off).
    Slot 1: a new chain takes over the old "reserve_pool" "nodes" (`pool`, None - read; nodes NODE_LIST drops
    unknown ones when given): hop 1 - the first node (pool "auto" - an auto hop over all of them), a failover
    sub-chain per next node in priority order; an empty pool - a chain without hops (the user builds it). Slot 2:
    no migration, no hops. "Прямой режим" on (the reserve never rides the main node it may back up). When a managed
    mode (`triple_vless_awg`, `triple_awg_awg`, `dual_awg_dual_awg`) is configured for `slot`, applies/maintains
    its 2-hop topology via `apply_reserve_mode`. Returns (the chain or None, changed); the caller clears
    "reserve_pool" "nodes" after a migration (reserve_migrated)."""
    reserve_id(slot)
    if enabled is None:
        enabled = parallel_nodes_enabled() if slot == 1 else reserve_settings(slot)["enabled"]
    chain = reserve_chain(data, slot)
    made = False
    if chain is None:
        if not (enabled and create):
            return None, False
        sids: list[str] = []
        if slot == 1:
            pool = reserve_pool_settings() if pool is None else pool
            sids = [s for s in pool.get("nodes") or []
                    if s not in RESERVE_IDS and (not nodes or _node(nodes, s) is not None)]
        hops: list[dict] = []
        if sids:
            first: dict = {"kind": "proxy", "ref": sids[0]}
            if (pool or {}).get("auto"):
                first.update(auto=True, pool=list(sids))
            hops.append(first)
        taken = {c.get("name", "") for c in data.get("chains", [])}
        chain = new_chain(data, hops=hops, name=_free_name(reserve_text(slot, "name"), taken), auto=True)
        chain.update(named=True, owner="", tun_bypass=True)
        chain[RESERVE_NODE_KEY] = True if slot == 1 else slot
        if len(sids) > 1:
            chain["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
            chain["subs"] = [{"id": f"unit-{k}", "ref": s, "port": 0, "bridge_port": 0,
                              "hop": {"kind": "proxy", "ref": s}, "par_own": True} for k, s in enumerate(sids[1:], 2)]
        made = True
    if mode is not None:
        eff_mode = _norm_managed_mode(mode, DEFAULT_RESERVE_MODE)
    elif isinstance(pool, dict) and "mode" in pool:
        eff_mode = _norm_managed_mode(pool.get("mode"), DEFAULT_RESERVE_MODE)
    else:
        eff_mode = reserve_mode(slot)
    changed = made
    if eff_mode in MAIN_MODE_SPECS:
        eff_en = (
            entry_sets if entry_sets is not None
            else ((pool or {}).get("entry_sets") if isinstance(pool, dict) and "entry_sets" in pool else None)
        )
        eff_ex = (
            exit_sets if exit_sets is not None
            else ((pool or {}).get("exit_sets") if isinstance(pool, dict) and "exit_sets" in pool else None)
        )
        changed = apply_reserve_mode(
            data, chain, nodes, mode=eff_mode, entry_sets=eff_en, exit_sets=eff_ex, slot=slot,
        ) or changed
    return chain, changed


def ensure_main_reserves(
    data: dict,
    nodes=(),
    *,
    set_setting: Optional[Callable[[str, Any], Any]] = None,
    get: Optional[Callable[..., Any]] = None,
) -> bool:
    """Ensure Reserve 1 (@reserve) and Reserve 2 (@reserve2) are enabled, created, and cycle-free
    (`tun_bypass=True` when `parallel_main` is not explicitly True) so Main Node 1/2 in `dual_awg`
    route via `@reserve ∥ @reserve2` instead of falling back to 1-hop `2×AWG`."""
    changed = False
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            get = None
    if callable(set_setting):
        try:
            par_on = (get(PARALLEL_NODES_KEY, True) is not False) if callable(get) else True
        except Exception:
            par_on = True
        if not par_on:
            set_setting(PARALLEL_NODES_KEY, True)
            changed = True
        try:
            raw2 = get(RESERVE2_KEY, None) if callable(get) else None
        except Exception:
            raw2 = None
        stored2 = dict(raw2) if isinstance(raw2, dict) else {}
        if stored2.get("enabled") is not True:
            stored2["enabled"] = True
            stored2.setdefault("default_all", False)
            set_setting(RESERVE2_KEY, stored2)
            changed = True
    for k in RESERVE_SLOTS:
        rc = reserve_chain(data, k)
        if isinstance(rc, dict) and not rc.get("tun_bypass") and rc.get("parallel_main") is not True:
            rc["tun_bypass"] = True
            changed = True
        rm_cfg = reserve_mode_settings(k, get=get) if callable(get) else {
            "mode": DEFAULT_RESERVE_MODE, "entry_sets": [], "exit_sets": [],
        }
        pool = reserve_pool_settings(get) if (k == 1 and callable(get)) else None
        rc, ch = ensure_reserve_chain(
            data, nodes, enabled=True, pool=pool, create=True, slot=k,
            mode=rm_cfg["mode"], entry_sets=rm_cfg["entry_sets"], exit_sets=rm_cfg["exit_sets"],
        )
        if ch:
            changed = True
        if isinstance(rc, dict) and not rc.get("tun_bypass") and rc.get("parallel_main") is not True:
            rc["tun_bypass"] = True
            changed = True
    return changed


def release_reserve_extra_awg(data: dict, nodes=()) -> bool:
    """Temporarily drop non-reserved extra AWG member(s) from Reserve 1/2 single-hop `triple_vless_plus_awg`
    chains (only when at least one non-AWG entry remains on hop 0) so Main Node 1/2 in `dual_awg` get priority
    for AWG keys before `apply_reserve_mode` re-assigns any leftover AWG to Reserve 1/2."""
    changed = False
    for k in RESERVE_SLOTS:
        rc = reserve_chain(data, k)
        if not isinstance(rc, dict):
            continue
        hops = rc.get("hops") or []
        if len(hops) != 1 or not isinstance(hops[0], dict):
            continue
        h0 = hops[0]
        if h0.get("kind") != "proxy" or hop_reserve(h0) or is_carrier_hop(h0):
            continue
        all_sids = _clean_pool([str(h0.get("ref") or "")] + hop_parallel_nodes(h0))
        non_awg = [s for s in all_sids if str((_node(nodes, s) or {}).get("proto") or "") != "amneziawg"]
        if not non_awg or len(non_awg) == len(all_sids):
            continue
        h0["ref"] = non_awg[0]
        h0["type"] = str((_node(nodes, non_awg[0]) or {}).get("proto") or h0.get("type") or "vless")
        if len(non_awg) > 1:
            h0[PARALLEL_KEY] = non_awg[1:]
        else:
            h0.pop(PARALLEL_KEY, None)
        if isinstance(h0.get("pool"), list):
            h0["pool"] = [s for s in h0["pool"] if str((_node(nodes, s) or {}).get("proto") or "") != "amneziawg"]
        changed = True
    return changed


def reserve_migrated(pool: Optional[dict]) -> dict:
    """settings "reserve_pool" after the migration into the reserve chain: the nodes are gone (the chain holds them),
    "default_all" (and any configured managed mode/sets) stays."""
    p = pool or {}
    out: dict[str, Any] = {"nodes": [], "auto": False, "default_all": p.get("default_all") is True}
    raw_mode = _norm_managed_mode(p.get("mode"), "") if p.get("mode") is not None else ""
    if raw_mode in MAIN_MODES:
        out["mode"] = raw_mode
    en = _clean_pool(p.get("entry_sets"))
    ex = _clean_pool(p.get("exit_sets"))
    if en:
        out["entry_sets"] = en
    if ex:
        out["exit_sets"] = ex
    return out


def apply_reserve(chain: dict, hop: Optional[int] = None, unit: Optional[str] = None, add: bool = True,
                  rsv: Any = None, enabled: Optional[bool] = None,
                  front: Optional[bool] = None, slot: int = 1, rsvs: Optional[dict] = None,
                  data: Optional[dict] = None) -> tuple[list[dict], list[dict]]:
    """"Применить" / "снять" the reserve chain of `slot` ("@reserve" / "@reserve2") as a reserve of chain `chain`:
    `unit` - hop 1 of that failover unit (its own list; `hop` None / 0); `hop` - that level (0 with sub-chains - the
    main unit's hop 1); neither - every level AND every unit's hop 1. Returns (done [{hop, unit}], skipped [{hop,
    unit, reason}]). IndexError / KeyError - no such hop / unit. `rsv` / `rsvs` / `data` - as
    parallel_candidate_problem (the other slot's member stays where it is)."""
    import chains_failover
    sid = reserve_id(slot)
    hops = chain.get("hops") or []
    targets: list[tuple[int, Optional[str]]] = []
    if unit:
        if hop not in (None, 0):
            raise IndexError(hop)
        if chains_failover.unit_of(chain, unit) is None:
            raise KeyError(unit)
        targets = [(0, None if unit == chains_failover.main_id(chain) else unit)]
    elif hop is not None:
        if not 0 <= hop < len(hops):
            raise IndexError(hop)
        targets = [(hop, None)]
    else:
        targets = [(i, None) for i in range(len(hops))]
        targets += [(0, u["id"]) for u in chains_failover.units(chain) if not u["main"]]
    done: list[dict] = []
    skipped: list[dict] = []
    for i, uid in targets:
        h = chains_failover.unit_hop(chain, uid) if uid else hops[i]
        row = {"hop": i, "unit": uid}
        cur = hop_parallel(h)
        if not add:
            if sid in cur:
                left = [s for s in cur if s != sid]
                if left:
                    h[PARALLEL_KEY] = left
                else:
                    h.pop(PARALLEL_KEY, None)
                done.append(row)
            else:
                skipped.append(dict(row, reason=reserve_text(slot, "missing")))
            continue
        if sid in cur:
            skipped.append(dict(row, reason=reserve_text(slot, "twice")))
            continue
        if len(cur) >= MAX_PARALLEL:
            skipped.append(dict(row, reason=PAR_FULL))
            continue
        probe = chains_failover.unit_chain(chain, uid) if uid else chain
        why = parallel_candidate_problem(probe, i, sid, (), None, front, enabled, rsv, rsvs, data)
        if why:
            skipped.append(dict(row, reason=why))
            continue
        h[PARALLEL_KEY] = cur + [sid]
        done.append(row)
    return done, skipped


def parallel_refs(chain: Optional[dict]) -> list[tuple[int, str]]:
    """(hop index, sid) of every parallel reserve node a chain may run (hops whose parallel_problem is "" without
    the front check - the runner decides that one)."""
    out: list[tuple[int, str]] = []
    for i, h in enumerate((chain or {}).get("hops") or []):
        for sid in hop_parallel(h):
            out.append((i, sid))
    return out


def _reserve_active_sids(hop_: Optional[dict]) -> list[str]:
    """Active proxy(ies) of a reserved hop: its current `ref` and `parallel` members (excluding dormant `pool`)."""
    h = hop_ or {}
    if not hop_reserve(h):
        return []
    return _clean_pool([str(h.get("ref") or "")] + hop_parallel_nodes(h))


def _hop1_entry_sids(data: Optional[dict], exclude_cid: str = "", ids: Optional[Iterable[str]] = None) -> set[str]:
    """Proxies actively ridden as hop-1 entry (`ref` + `parallel`) by OTHER chains (so a dormant pool candidate of
    another chain's reserved hop never reserves and stops a live entry AWG node)."""
    keep = None if ids is None else set(ids)
    out: set[str] = set()
    for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        if (exclude_cid and cid == exclude_cid) or (keep is not None and cid not in keep):
            continue
        hops = c.get("hops") or []
        if hops and isinstance(hops[0], dict) and hops[0].get("kind") == "proxy":
            ref = str(hops[0].get("ref") or "").strip()
            if ref and not ref.startswith("@"):
                out.add(ref)
            for s in hop_parallel_nodes(hops[0]):
                out.add(s)
    return out


def reserve_owner(data: Optional[dict], sid: str, ids: Optional[Iterable[str]] = None) -> str:
    """The chain that holds proxy `sid` in reserve by the data ("" - none).
    Two-tier priority:
    1. Active `ref` / `parallel` of a reserved hop (first chain in data order) ALWAYS wins over another chain's
       dormant auto-pick `pool` candidate.
    2. Dormant `pool` candidates (first chain in data order), skipping proxies actively ridden as hop-1 entry of
       another chain."""
    sid = str(sid or "").strip()
    if not sid or not isinstance(data, dict):
        return ""
    keep = None if ids is None else set(ids)
    chains = [c for c in data.get("chains", []) if isinstance(c, dict) and (keep is None or c.get("id") in keep)]
    for c in chains:
        for h in c.get("hops") or []:
            if sid in _reserve_active_sids(h):
                return str(c.get("id") or "")
    for c in chains:
        cid = str(c.get("id") or "")
        for h in c.get("hops") or []:
            if sid in reserve_pool(h):
                if sid in _hop1_entry_sids(data, exclude_cid=cid, ids=ids):
                    break
                return cid
    return ""


def reserved_of(node: Optional[dict]) -> Optional[dict]:
    """NODE "reserved" ({"chain", "name"}) when a chain reserves the node, else None."""
    r = (node or {}).get("reserved")
    if isinstance(r, dict) and str(r.get("chain") or ""):
        return r
    return None


def reserve_problem(sid: str, nodes=(), apps_data=None, data=None, cid: str = "") -> str:
    """Why proxy `sid` cannot be reserved by chain `cid` ("" - it can): not WireGuard / AmneziaWG, a System_Proxy
    / Work_Proxy / Telegram proxy, a node with its own On-Bridge (service chain), a node that rides a chain, a proxy
    in an ordinary (non-chain) subgroup of an application, a proxy reserved by another chain (an earlier chain of
    the data with it in a reserved hop, or NODE "reserved" of a chain not in the data / without it). A running node
    is NOT a reason: reserving stops it (nodes_to_stop)."""
    sid = str(sid or "")
    node = _node(nodes, sid)
    if nodes and node is None:
        return "нет в vless2socks"
    if node is not None:
        proto = str(node.get("proto") or "")
        if proto not in RESERVE_PROTOS:
            return f"резерв - только WireGuard / AmneziaWG, а прокси - {proto_title(proto) or '?'}"
        for key, title in (("system_proxy", "System_Proxy"), ("work_proxy", "Work_Proxy"),
                           ("telegram_proxy", "прокси Telegram")):
            if node.get(key):
                return f"{title}: не резервируется"
        if node.get("onbridge_chain"):
            return "у узла свой On-Bridge (служебная цепочка): не резервируется"
        cb = chain_bridge_of(node)
        if cb:
            return f"узел едет по цепочке {cb.get('name') or cb.get('chain')}: не резервируется"
    if data is not None and onbridge_chain(data, sid) is not None:
        return "у узла свой On-Bridge (служебная цепочка): не резервируется"
    labels = _app_labels(apps_data, sid)
    if labels:
        return "стоит в подгруппе приложения " + ", ".join(labels) + ": не резервируется"
    if data is not None:
        owner = reserve_owner(data, sid)
        if owner and owner != cid:
            oc = find(data, owner) or {}
            return f"зарезервирован цепочкой {oc.get('name') or owner}"
        if cid:
            own_c = find(data, cid)
            own_active = own_c is not None and any(sid in _reserve_active_sids(h) for h in own_c.get("hops") or [])
            if not own_active and sid in _hop1_entry_sids(data, exclude_cid=cid):
                return "используется как вход другой цепочки: не резервируется"
    r = reserved_of(node)
    if r and r.get("chain") != cid:
        if data is None:
            return f"зарезервирован цепочкой {r.get('name') or r['chain']}"
        rc_id = str(r["chain"])
        if reserve_owner(data, sid) == rc_id:
            other = find(data, rc_id) or {}
            return f"зарезервирован цепочкой {r.get('name') or other.get('name') or rc_id}"
    return ""


def _reserved_by_other(sid: str, node: Optional[dict], data: Optional[dict], cid: str) -> str:
    """The name of ANOTHER chain that reserves the proxy (NODE "reserved", else the data), "" - none."""
    r = reserved_of(node)
    if r and r.get("chain") != cid:
        return str(r.get("name") or r.get("chain"))
    owner = reserve_owner(data, sid) if data is not None else ""
    if owner and owner != cid:
        return str((find(data, owner) or {}).get("name") or owner)
    return ""


def reserved_sids(data: dict, nodes=(), apps_data=None, ids: Optional[Iterable[str]] = None) -> dict[str, str]:
    """{sid: chain id} - what the chains hold in reserve: two-pass ownership (active `ref`+`parallel` first, then
    dormant `pool` candidates that are not actively ridden as hop-1 entry of another chain), minus any proxy with a
    reserve_problem. One owner per proxy."""
    keep = None if ids is None else set(ids)
    chains = [c for c in (data or {}).get("chains", [])
              if isinstance(c, dict) and (keep is None or str(c.get("id") or "") in keep)]
    out: dict[str, str] = {}
    # Pass 1: active ref + parallel of reserved hops
    for c in chains:
        cid = str(c.get("id") or "")
        for h in c.get("hops") or []:
            for sid in _reserve_active_sids(h):
                if sid in out:
                    continue
                if not reserve_problem(sid, nodes, apps_data, data, cid):
                    out[sid] = cid
    # Pass 2: dormant pool candidates of reserved hops (never stealing another chain's active ref or hop-1 entry)
    for c in chains:
        cid = str(c.get("id") or "")
        other_entries = _hop1_entry_sids(data, exclude_cid=cid, ids=ids)
        for h in c.get("hops") or []:
            for sid in reserve_pool(h):
                if sid in out or sid in other_entries:
                    continue
                if not reserve_problem(sid, nodes, apps_data, data, cid):
                    out[sid] = cid
    return out


def nodes_to_stop(chain: dict, index: int, nodes=(), pool: Optional[Iterable[str]] = None) -> list[dict]:
    """The RUNNING nodes that reserving hop `index` would stop (to ask the user first): [{"sid", "name", "port"}]
    of its reserve pool (or of `pool` - e.g. the pool being chosen in the dialog), only WireGuard / AmneziaWG."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return []
    h = hops[index]
    sids = _clean_pool(list(pool)) if pool is not None else (reserve_pool(h) or _clean_pool(
        [h.get("ref")] + list(h.get("pool") or [])))
    out = []
    for sid in sids:
        node = _node(nodes, sid)
        if node is None or not node.get("running") or str(node.get("proto") or "") not in RESERVE_PROTOS:
            continue
        r = reserved_of(node)
        if r and r.get("chain") == (chain or {}).get("id"):
            continue                                # already ours (the host stopped it / it is stopping)
        out.append({"sid": sid, "name": hop_title(hop("proxy", sid), nodes), "port": _node_port(node)})
    return out


def clone_of(data: dict, cid: str, owner: str = "") -> Optional[dict]:
    """The clone of chain `cid` made for `owner` ("" - any), None when there is none."""
    return next((c for c in (data or {}).get("chains", []) if c.get("clone_of") == cid
                 and (not owner or c.get("owner") == owner)), None)


def clone_chain(data: dict, cid: str, nodes=(), owner: str = "", name: str = "") -> dict:
    """A copy of chain `cid` as an ORDINARY chain (decision of the user 09.11.2026): "clone_of" = cid, the given
    owner, auto. A service On-Bridge chain is never used by applications itself - its clone is: hop 1 = the
    bridge with the pool computed now (an own pool, auto), the node = a hop through the node's own SOCKET (the node
    keeps riding its service chain - one route, one key, no race), so its place can be auto-picked among WireGuard,
    AmneziaWG and other endpoints. An ordinary chain - the same hops (without hop ids). KeyError - no such chain."""
    src = find(data, cid)
    if src is None:
        raise KeyError(cid)
    hops = []
    for i, h in enumerate(src.get("hops") or []):
        # no "reserve": a reserved proxy has ONE owner (the original); the copy's hop stays an ordinary one
        c = {k: copy.deepcopy(v) for k, v in h.items() if k not in ("id", "reserve")}
        if is_service(src):
            if i == 0:
                own = str(src.get("node") or "")
                pool = effective_pool(h, nodes, own) if nodes else _clean_pool(h.get("pool"))
                c = {"kind": "proxy", "ref": h.get("ref") or (pool[0] if pool else ""), "auto": True,
                     "pool": _clean_pool([h.get("ref")] + pool) if h.get("ref") else pool}
                if hop_parallel(h):                     # the parallel bridges go with the copy
                    c[PARALLEL_KEY] = hop_parallel(h)
                    ps = hop_parallel_sets(h)
                    if ps:
                        c[PARALLEL_SETS_KEY] = ps
            elif i == node_index(src):
                c = {"kind": "proxy", "ref": str(src.get("node") or h.get("ref") or ""), "socket": True}
        hops.append(c)
    hops = [h for h in hops if h.get("ref")]
    base = _clean_name(name) or f"{src.get('name') or cid} · копия"
    taken = {c.get("name", "") for c in (data or {}).get("chains", [])}
    chain = new_chain(data, hops=[], name=_free_name(base, taken), owner=owner, auto=True)
    chain["hops"] = _clean_hops(hops)
    chain["clone_of"] = cid
    return chain


# ── hop id, type, lock, sets (decision of the user 09.11.2026) ──
def ensure_hop_id(data: dict, chain: dict, index: int) -> str:
    """The service id of hop `index` (`hop-<N>`), given now when it has none (on the hop menu): N = hop_counter + 1,
    never changed, never reused; it stays with the place when the proxy is replaced, moves with the hop."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("id"):
        return h["id"]
    counter = max(_int((data or {}).get("hop_counter")), 0)
    for c in (data or {}).get("chains", []):
        for x in c.get("hops") or []:
            m = _HOP_ID_RE.match(str(x.get("id") or ""))
            if m:
                counter = max(counter, int(m.group(1)))
    data["hop_counter"] = counter + 1
    h["id"] = f"hop-{counter + 1}"
    return h["id"]


def find_hop(data: dict, hop_id: str) -> tuple[Optional[dict], int]:
    """(chain, index) of the hop with the service id, (None, -1) when there is none."""
    for c in (data or {}).get("chains", []):
        for i, h in enumerate(c.get("hops") or []):
            if hop_id and h.get("id") == hop_id:
                return c, i
    return None, -1


def hop_type(hop_: Optional[dict], nodes=(), apps_data=None) -> str:
    """The type of the hop in the chain: the stored "type", else the proto of its proxy / group ("" unknown)."""
    h = hop_ or {}
    ref = str(h.get("ref") or "")
    if ref in MAIN_CARRIER_IDS:
        return "tun"
    if ref in RESERVE_IDS:
        return "chain"
    if h.get("type") in HOP_TYPES:
        return h["type"]
    proto = hop_proto(h, nodes, apps_data)
    return proto if proto in HOP_TYPES else ""


def type_problem(chain: dict, index: int, type_: str) -> str:
    """Why hop `index` cannot be of type `type_` at its place ("" - can): the protos of hops 2..N (CHAIN_PROTOS and
    the node-hop AmneziaWG), a group / service hop keeps its own."""
    hops = (chain or {}).get("hops") or []
    if type_ not in HOP_TYPES:
        return "неизвестный тип"
    if not 0 <= index < len(hops):
        return "нет такого звена"
    h = hops[index]
    if h.get("kind") == "group":
        return "группа приложения: тип задан группой"
    if _is_service_exit(chain, index):
        return SERVICE_LOCKED
    if index == 0 or type_ in CHAIN_PROTOS or type_ in NODE_HOP_PROTOS:
        return ""
    return f"{proto_title(type_)} работает в своём процессе: только первым звеном (bridge1)"


def set_hop_type(chain: dict, index: int, type_: str, ref: str = "", nodes=()) -> dict:
    """Change the type of hop `index`: `ref` - the proxy of the new type that takes the place (needed when the
    current one is of another type). A set of another type is unbound, the own pool keeps only proxies of the new
    type (with NODE_LIST). ValueError - the reason."""
    why = type_problem(chain, index, type_)
    if why:
        raise ValueError(why)
    h = chain["hops"][index]
    ref = str(ref or "").strip()
    if ref:
        node = _node(nodes, ref)
        if nodes and str((node or {}).get("proto") or "") != type_:
            raise ValueError(f"прокси не типа {proto_title(type_)}")
        h["ref"] = ref
    elif nodes and str((_node(nodes, h["ref"]) or {}).get("proto") or "") != type_:
        raise ValueError(f"выберите прокси типа {proto_title(type_)}")
    h["type"] = type_
    ids = hop_sets(h)
    keep = [x for x in ids if set_type(x, None) in ("", type_)]
    if keep != ids:
        _store_sets(h, keep)
    if nodes and h.get("pool"):
        h["pool"] = [s for s in h["pool"] if str((_node(nodes, s) or {}).get("proto") or "") == type_ or s == h["ref"]]
        if h["ref"] not in h["pool"]:
            h["pool"].insert(0, h["ref"])
    return h


def lock_reason(chain: dict, index: int) -> str:
    """Why auto-pick never works on hop `index` by itself ("" - it may): the node hop keeps the node's own socket,
    the node of a service chain, a group has its own fallback order."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return ""
    h = hops[index]
    if h.get("kind") == "group":
        return "группа приложения: свой порядок резерва, автоподбора звена нет"
    if _is_service_exit(chain, index):
        return "узел служебной цепочки On-Bridge: автоподбора нет"
    if index >= 1 and index == node_index(chain):
        return "звено-узел (свой сокет узла): автоподбором не меняется"
    return ""


def set_hop_lock(chain: dict, index: int, on: bool) -> dict:
    """🔒 hop `index`: on - auto-pick never changes it (the pool / set stay for later), off - as before."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("закрепить можно только звено-прокси")
    if _is_service_exit(chain, index):
        raise ValueError(SERVICE_LOCKED)
    if on:
        h["lock"] = True
    else:
        h.pop("lock", None)
    return h


def set_type(set_ref: str, data: Optional[dict]) -> str:
    """The (first) type of a set ("" unknown); a built-in set `all:<type>` - its type. Several types: set_types."""
    ref = str(set_ref or "")
    if ref.startswith(BUILTIN_SET):
        t_ = ref[len(BUILTIN_SET):]
        return t_ if t_ in HOP_TYPES else ""
    s = find_set(data, ref) if data is not None else None
    return str((s or {}).get("type") or "")


def find_set(data: Optional[dict], set_ref: str) -> Optional[dict]:
    """The set by id: a user set of data["sets"], or the built-in `all:<type>` ({"builtin": True})."""
    ref = str(set_ref or "")
    if ref.startswith(BUILTIN_SET):
        t_ = ref[len(BUILTIN_SET):]
        if t_ in HOP_TYPES:
            return {"id": ref, "name": f"Все {proto_title(t_)}", "type": t_, "types": [t_], "proxies": [],
                    "builtin": True}
        return None
    return next((s for s in (data or {}).get("sets", []) or [] if s.get("id") == ref), None)


def hop_set_types(hop_: Optional[dict], nodes=(), apps_data=None) -> Optional[list[str]]:
    """The types a set / pool of the hop may give it: a reserved hop - RESERVE_PROTOS, a socket hop - any (None),
    another proxy hop - [its type] ([] - unknown type: any set fits, its own types are kept)."""
    h = hop_ or {}
    if hop_reserve(h):
        return list(RESERVE_PROTOS)
    if hop_socket(h):
        return None
    t_ = hop_type(h, nodes, apps_data)
    return [t_] if t_ else []


def set_fits(set_: Optional[dict], hop_: Optional[dict], nodes=(), apps_data=None) -> bool:
    """A set fits the hop: a plain hop - its type is one of the set's types; a reserved hop - the set has WireGuard
    or AmneziaWG; a socket hop (mixed) - any set."""
    if not set_:
        return False
    types = _clean_types(set_)
    want = hop_set_types(hop_, nodes, apps_data)
    if want is None or not want:
        return bool(types)
    return any(t_ in types for t_ in want)


def sets_for(data: Optional[dict], type_: str = "", hop_: Optional[dict] = None, nodes=()) -> list[dict]:
    """The sets ("Избранное") a hop may take. `hop_` given - by set_fits (a reserved hop: the WireGuard / AmneziaWG
    sets, a socket hop: every set), the built-in sets of the fitting types first; else - a hop of type `type_`:
    the built-in "Все <type>" first, then the user sets having that type (also among several)."""
    user = list((data or {}).get("sets", []) or [])
    if hop_ is not None:
        want = hop_set_types(hop_, nodes)
        if want is None:
            builtin_types = list(HOP_TYPES)
        elif want:
            builtin_types = want
        else:
            builtin_types = [type_] if type_ in HOP_TYPES else list(HOP_TYPES)
        out = [find_set(data, BUILTIN_SET + t_) for t_ in builtin_types]
        out += [s for s in user if set_fits(s, hop_, nodes)]
        return [s for s in out if s]
    out = [find_set(data, BUILTIN_SET + type_)] if type_ in HOP_TYPES else []
    out += [s for s in user if type_ in _clean_types(s)]
    return [s for s in out if s]


def sets_for_hop(data: Optional[dict], chain: dict, index: int, nodes=()) -> list[dict]:
    """All sets (built-in + user) that may be bound to hop `index` of `chain` via bind_sets (sets_problem == "").
    Unlike `sets_for(..., hop_=h)`, this does not lock the picker to the hop's current proxy protocol."""
    all_sets = [find_set(data, BUILTIN_SET + t_) for t_ in HOP_TYPES] + list((data or {}).get("sets", []) or [])
    return [s for s in all_sets if isinstance(s, dict) and s.get("id")
            and not sets_problem(chain, index, [s["id"]], data, nodes)]


def new_set(data: dict, name: str, type_: Any, proxies: Iterable[str] = (), types: Optional[Iterable[str]] = None
            ) -> dict:
    """A user set ("Избранное") of proxies: id `set-<N>` (never reused), the name (free text, a taken one gets
    " 2"). `type_` - one type or a list; `types` - several types (a mixed hop, e.g. WireGuard + AmneziaWG of a
    reserved exit); "type" stays the first one (old readers)."""
    kinds = _clean_types(list(types) if types is not None else ([type_] if isinstance(type_, str) else type_))
    if not kinds:
        raise ValueError("неизвестный тип набора")
    sets_ = data.setdefault("sets", [])
    if len(sets_) >= MAX_SETS:
        raise ValueError(f"наборов не больше {MAX_SETS}")
    counter = max(_int(data.get("set_counter")), 0)
    for s in sets_:
        m = _SET_ID_RE.match(str(s.get("id") or ""))
        if m:
            counter = max(counter, int(m.group(1)))
    data["set_counter"] = counter + 1
    taken = {s.get("name", "") for s in sets_}
    text = _clean_name(name) or _set_default_name(kinds)
    s = {"id": f"set-{counter + 1}", "name": _free_name(text, taken), "type": kinds[0], "types": kinds,
         "proxies": _clean_pool(list(proxies or []))}
    sets_.append(s)
    return s


def update_set(data: dict, set_id: str, name: Optional[str] = None, proxies: Optional[Iterable[str]] = None,
               types: Optional[Iterable[str]] = None) -> dict:
    s = find_set(data, set_id)
    if s is None or s.get("builtin"):
        raise KeyError(set_id)
    if name is not None and _clean_name(name):
        taken = {x.get("name", "") for x in data.get("sets", []) if x is not s}
        s["name"] = _free_name(_clean_name(name), taken)
    if proxies is not None:
        s["proxies"] = _clean_pool(list(proxies))
    if types is not None and s.get("service") != SERVICE_DIRECT_SET:    # the direct set stays VLESS
        kinds = _clean_types(list(types))
        if not kinds:
            raise ValueError("неизвестный тип набора")
        s["type"], s["types"] = kinds[0], kinds
    if s.get("service") == SERVICE_DIRECT_SET:      # a member put in by hand is a manual one
        s["auto"] = [x for x in _clean_pool(s.get("auto")) if x in s["proxies"]]
    return s


def set_users(data: dict, set_id: str) -> list[tuple[dict, int]]:
    """(chain, hop index) of every hop bound to the set (one of its "sets")."""
    return [(c, i) for c in (data or {}).get("chains", []) for i, h in enumerate(c.get("hops") or [])
            if set_id in hop_sets(h)]


def remove_set(data: dict, set_id: str) -> int:
    """Remove a user set; it leaves the "sets" of every hop (a hop left with none keeps its last pool as its own).
    Returns how many hops were bound. ValueError - the service direct set of the main node (never removed)."""
    if (find_set(data, set_id) or {}).get("service") == SERVICE_DIRECT_SET:
        raise ValueError(DIRECT_SET_LOCKED)
    users_ = set_users(data, set_id)
    for c, i in users_:
        h = c["hops"][i]
        _store_sets(h, [x for x in hop_sets(h) if x != set_id])
    before = len(data.get("sets", []) or [])
    data["sets"] = [s for s in data.get("sets", []) or [] if s.get("id") != set_id]
    if before == len(data["sets"]):
        raise KeyError(set_id)
    for c in data.get("chains", []):           # hop 1 of the failover sub-chains + parallel_sets on all hops
        for h in list(c.get("hops") or []) + _sub_hops(c):
            if PARALLEL_SETS_KEY in h:
                ps = hop_parallel_sets(h)
                cleaned_ps = {s: [x for x in ids if x != set_id] for s, ids in ps.items()}
                _store_parallel_sets(h, cleaned_ps)
        for h in _sub_hops(c):
            if set_id in hop_sets(h):
                _store_sets(h, [x for x in hop_sets(h) if x != set_id])
    fo = data.get(FAILOVER_KEY)
    if isinstance(fo, dict) and set_id in _clean_set_ids(fo.get("sets")):
        left = [x for x in _clean_set_ids(fo.get("sets")) if x != set_id]
        if left:
            fo["sets"] = left
        else:
            data.pop(FAILOVER_KEY, None)        # back to the default (FAILOVER_DEFAULT_SETS)
    return len(users_)


# ── a hop of several favorites (decision of the user 09.11.2026) ──
def hop_sets(hop_: Optional[dict]) -> list[str]:
    """The favorites of a hop: "sets" (ids of user sets and built-in `all:<type>`, in order, no repeats); an old
    hop with only "set" - [set]. "set" is written = the first id for old readers; a "set" that differs from the
    first of "sets" was rebound by an old writer - it wins."""
    h = hop_ or {}
    raw = h.get("sets")
    ids: list[str] = []
    for x in raw if isinstance(raw, list) else []:
        if isinstance(x, str) and x.strip() and _set_ref_ok(x.strip()) and x.strip() not in ids:
            ids.append(x.strip())
    one = h.get("set").strip() if isinstance(h.get("set"), str) and _set_ref_ok(h.get("set").strip()) else ""
    if ids and (not one or one == ids[0]):
        return ids
    return [one] if one else []


def _store_sets(h: dict, ids: Iterable[str]) -> None:
    """Write the favorites of a hop: "sets" and "set" (the first one) only while some are chosen."""
    ids = _clean_pool(list(ids or []))
    if ids:
        h["sets"], h["set"] = ids, ids[0]
    else:
        h.pop("sets", None)
        h.pop("set", None)


def _clean_set_ids(set_ids: Any) -> list[str]:
    if isinstance(set_ids, str):
        set_ids = [set_ids] if set_ids else []
    return _clean_pool([x for x in set_ids or [] if isinstance(x, str)])


def _union_types(sets_: list) -> list[str]:
    out: list[str] = []
    for st in sets_:
        for t_ in _clean_types(st):
            if t_ not in out:
                out.append(t_)
    return out


def _sets_types(chain: dict, index: int, sets_: list, nodes=()) -> tuple[Optional[list[str]], str]:
    """(the proxy types the hop takes from these sets - None any, the problem "" - none). A reserved hop: WireGuard
    / AmneziaWG of every set; a socket hop or hop 1 (index == 0, runs on its own local socket): any sets/types;
    hops 2..N: any types permitted by type_problem (mixing allowed; a hop with an explicit stored `type` present in
    every set keeps that type for legacy bind_set compatibility)."""
    h = chain["hops"][index]
    kinds = _union_types(sets_)
    if hop_reserve(h):
        for st in sets_:
            if not any(t_ in RESERVE_PROTOS for t_ in _clean_types(st)):
                types = " + ".join(proto_title(t_) for t_ in _clean_types(st))
                return None, f"набор типа {types}: в резервном звене только WireGuard / AmneziaWG"
        return list(RESERVE_PROTOS), ""
    if hop_socket(h) or index == 0:
        return None, ""
    if len(kinds) == 1:
        return kinds, ""
    stored = h.get("type") if h.get("type") in HOP_TYPES else ""
    if stored and all(stored in _clean_types(st) for st in sets_):
        return [stored], ""
    if not kinds:
        return [], ""
    return kinds, ""


def set_union(data: Optional[dict], set_ids: Iterable[str], nodes=(), types: Optional[Iterable[str]] = None
              ) -> list[str]:
    """The proxies of the sets in the order of the sets, no repeats (a built-in set - by NODE_LIST); `types` - only
    proxies of those types (with NODE_LIST)."""
    out: list[str] = []
    for sid in _clean_set_ids(set_ids):
        if find_set(data, sid) is None:
            continue
        for x in set_members(data, sid, nodes, types=types):
            if x not in out:
                out.append(x)
    return out


def next_in_order(order: Iterable[str], current: str, usable: Optional[Iterable[str]] = None) -> str:
    """The proxy after `current` in `order` (wraps around; `current` itself is never returned): the first one of
    `usable` (None - any). `current` not in `order` - the first usable of `order`. "" - none."""
    seq = _clean_pool(list(order or []))
    ok = None if usable is None else set(usable)
    start = seq.index(current) + 1 if current in seq else 0
    for k in range(len(seq)):
        sid = seq[(start + k) % len(seq)]
        if sid != current and (ok is None or sid in ok):
            return sid
    return ""


def next_sets(chain: Optional[dict], index: int) -> list[str]:
    """The favorites sets the GUI shows as chosen for hop `index` - the range of the "→ next" button: a proxy hop -
    its "sets"; the bridge of a service chain - its sets only while the bridge source is "sets" (with the group
    🌉 Bridge a leftover "sets" key is not a choice). [] - no button."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return []
    h = hops[index]
    if not isinstance(h, dict) or h.get("kind") != "proxy":
        return []
    if h.get("pool_source") == POOL_BRIDGE and bridge_source(h) != BRIDGE_SRC_SETS:
        return []
    return hop_sets(h)


def next_set_node(data: Optional[dict], chain: dict, index: int, nodes=(), apps_data=None) -> str:
    """The "→ next from the favorites" button (decision of the user 16.11.2026): the proxy of the hop's favorites
    sets (set_union in the order of the sets, as the GUI chose them) after the current one, wrapping around; with
    NODE_LIST only the ones the auto-pick may take there (pool_candidates without a reason). ValueError: no sets,
    no other proxy."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    ids = next_sets(chain, index)
    if not ids:
        raise ValueError("у звена нет наборов избранного")
    if h.get("pool_source") == POOL_BRIDGE:
        # the bridge of a service chain: ONLY the bridges ticked in the bridge panel - the union of its sets
        # (onbridge_sources) minus the unticked ones ("pool_exclude"); never the group 🌉 Bridge / the old pool
        excl = set(_clean_pool(h.get("pool_exclude")))
        order = [s for s in onbridge_sources(data, chain, nodes) if s not in excl]
    else:
        order = set_union(data, ids, nodes, types=_pool_types(data, chain, index, ids, nodes))
    # only the proxies of the chosen sets themselves (fix 16.11.2026: the button walked other sets / direct
    # proxies): every filter below may only drop items of this list, never add any
    allowed = set(set_union(data, ids, nodes))
    order = [s for s in order if s in allowed]
    usable = None
    if nodes:
        usable = [c["sid"] for c in pool_candidates(chain, index, sids=order, nodes=nodes, apps_data=apps_data,
                                                    data=data) if not c["why"]]
    sid = next_in_order(order, str(h.get("ref") or ""), usable)
    if not sid:
        raise ValueError("в наборах избранного нет другого подходящего прокси")
    return sid


def set_size(data: Optional[dict], set_id: str, nodes=()) -> int:
    """The number of proxies of a set (a built-in one - by NODE_LIST; of its types with NODE_LIST)."""
    if find_set(data, set_id) is None:
        return 0
    return len(set_members(data, set_id, nodes))


def sets_by_type(data: Optional[dict], nodes=()) -> list[tuple[str, list[dict]]]:
    """[(type, [set, ...])] in HOP_TYPES order for the favorites list of a hop: the built-in "Все <type>" first,
    then the user sets by name; a set of several types - in the group of its first type. Every set dict is a copy
    with "n" - its number of proxies (set_size). A group without proxies of its type and without user sets is left
    out."""
    user = [st for st in (data or {}).get("sets", []) or [] if isinstance(st, dict) and _clean_types(st)]
    out = []
    for t_ in HOP_TYPES:
        own = sorted((st for st in user if _clean_types(st)[0] == t_),
                     key=lambda st: (str(st.get("name") or "").casefold(), str(st.get("id") or "")))
        builtin = find_set(data, BUILTIN_SET + t_)
        n = set_size(data, builtin["id"], nodes)
        if not own and not n:
            continue
        items = [dict(builtin, n=n)] + [dict(copy.deepcopy(st), n=set_size(data, str(st.get("id") or ""), nodes))
                                         for st in own]
        out.append((t_, items))
    return out


def sets_problem(chain: dict, index: int, set_ids: Iterable[str], data: Optional[dict], nodes=()) -> str:
    """Why hop `index` cannot take its auto-pick range from these favorites ("" - can): an unknown set, a type not
    allowed at that place (type_problem), mixed types in a plain hop (allowed: a reserved hop WireGuard +
    AmneziaWG, a hop through the node's socket), a group hop, hops 2..N of a service chain. One set works too."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        return "нет такого звена"
    h = hops[index]
    if h.get("kind") != "proxy":
        return "группа приложения: свой порядок резерва, избранного нет"
    if _is_service_exit(chain, index):
        return SERVICE_LOCKED
    sets_ = []
    for sid in _clean_set_ids(set_ids):
        st = find_set(data, sid)
        if st is None or not _clean_types(st):
            return "нет такого набора"
        sets_.append(st)
    if not sets_:
        return ""
    types, why = _sets_types(chain, index, sets_, nodes)
    if why:
        return why
    if hop_socket(h) or hop_reserve(h):
        return ""                           # a socket hop takes any running node; a reserved one WG / AWG only
    for t_ in types or []:
        why = type_problem(chain, index, t_)
        if why:
            return why
    return ""


def sets_need_reserve(chain: dict, index: int, set_ids: Iterable[str], data: Optional[dict], nodes=()) -> bool:
    """True: these favorites on hop 2..N of an ordinary chain are all WireGuard / AmneziaWG with AmneziaWG among
    them, and the hop is not reserved yet (AmneziaWG on hops 2..N without the reserve is the node hop - no
    auto-pick): the window asks to turn the reserve on. A socket hop never needs it (it uses running nodes)."""
    hops = (chain or {}).get("hops") or []
    if not 1 <= index < len(hops) or _is_service_exit(chain, index):
        return False
    h = hops[index]
    if h.get("kind") != "proxy" or hop_reserve(h) or hop_socket(h):
        return False
    sets_ = [find_set(data, x) for x in _clean_set_ids(set_ids)]
    if not sets_ or any(st is None for st in sets_):
        return False
    kinds = _union_types(sets_)
    return bool(kinds) and all(t_ in RESERVE_PROTOS for t_ in kinds) and "amneziawg" in kinds


def _pool_types(data: Optional[dict], chain: dict, index: int, ids: list, nodes=()) -> Optional[list[str]]:
    """The proxy types the pool of a hop bound to these sets takes (None - any); a broken combination (stored by
    hand / an old writer) - the types of the sets."""
    sets_ = [st for st in (find_set(data, x) for x in ids) if st]
    types, why = _sets_types(chain, index, sets_, nodes)
    if why:
        return _union_types(sets_)
    return types


def bind_sets(data: dict, chain: dict, index: int, set_ids: Iterable[str], nodes=(), _keep_ref: bool = False
              ) -> dict:
    """Hop `index` takes its auto-pick range from the union of the favorites (decision of the user 09.11.2026):
    auto on, "sets" (+ "set" = the first), the pool = set_union of the types the hop takes, the current proxy
    first; the current proxy stays when it is in the union, else the first of the union takes the place
    (ValueError "в наборах нет прокси" - the union is empty with NODE_LIST). The stored type: the one type of the
    sets, mixed - none (a set of several types never narrows the hop's own type). [] - unbind all (the hop keeps its
    last pool as its own). ValueError(sets_problem) - not allowed."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("набор - только у звена-прокси (у группы свой порядок резерва)")
    ids = _clean_set_ids(set_ids)
    if not ids:
        _store_sets(h, [])
        return h
    why = sets_problem(chain, index, ids, data, nodes)
    if why:
        raise ValueError(why)
    sets_ = [find_set(data, x) for x in ids]
    types, _why = _sets_types(chain, index, sets_, nodes)
    if not hop_reserve(h) and not hop_socket(h):
        kinds, own = _union_types(sets_), hop_type(h, nodes)
        if _keep_ref and own:               # bind_set: the hop keeps its own type (old behaviour)
            h["type"] = own
            types = [own]
        elif len(kinds) == 1:
            h["type"] = kinds[0]
        else:
            h.pop("type", None)             # mixed sets: no stored type (hop_type - the proto of its proxy)
    union = set_union(data, ids, nodes, types=types)
    ref = str(h.get("ref") or "")
    sure = bool(nodes) or not any(x.startswith(BUILTIN_SET) for x in ids)    # the membership is known
    if not _keep_ref and sure and ref not in union:
        if union:
            pick = union[0]
            if nodes:
                # Prefer the first usable free proxy (not occupied by another chain, not on Watcher hold)
                probe_chain = chain
                if index >= 1 and not node_index(chain) and any(t_ in NODE_HOP_PROTOS for t_ in (types or ())):
                    probe_chain = dict(chain, exit_node=True, node_hop=index)
                cands = pool_candidates(probe_chain, index, sids=union, nodes=nodes, data=data)
                free = next((c["sid"] for c in cands if not c["why"]), None)
                if free:
                    pick = free
            ref = h["ref"] = pick
        elif nodes:
            raise ValueError("в наборах нет прокси")
    h["auto"] = True
    _store_sets(h, ids)
    h["pool"] = _clean_pool(([ref] if ref else []) + union)
    return h


def bind_set(data: dict, chain: dict, index: int, set_id: str, nodes=()) -> dict:
    """One set (the compatible form of bind_sets): the hop keeps its current proxy and its own type, the set must
    fit the hop (set_fits); "" - unbind (the last pool stays as its own). ValueError: a group hop, a set that does
    not fit the hop, an unknown set."""
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("набор - только у звена-прокси (у группы свой порядок резерва)")
    if not set_id:
        return bind_sets(data, chain, index, [], nodes)
    s = find_set(data, set_id)
    if s is None:
        raise ValueError("нет такого набора")
    if not set_fits(s, h, nodes):
        types = " + ".join(proto_title(t_) for t_ in _clean_types(s))
        if hop_reserve(h):
            raise ValueError(f"набор типа {types}: в резервном звене только WireGuard / AmneziaWG")
        raise ValueError(f"набор типа {types}, а звено - {proto_title(hop_type(h, nodes))}")
    return bind_sets(data, chain, index, [set_id], nodes, _keep_ref=True)


def set_members(data: dict, set_id: str, nodes=(), first: str = "", types: Optional[Iterable[str]] = None,
                apps_data=None) -> list[str]:
    """The proxies of a set as a pool: `first` (the hop's current proxy) first; with NODE_LIST only proxies of the
    set's types (and of `types` when given - the types the hop takes, hop_set_types); the built-in set - every
    proxy of that type in NODE_LIST order. `apps_data` - unused (kept for the callers of the windows)."""
    s = find_set(data, set_id)
    if s is None:
        return [first] if first else []
    kinds = _clean_types(s)
    if types is not None and list(types):
        kinds = [t_ for t_ in kinds if t_ in list(types)]
    if s.get("builtin"):
        sids = [str(n.get("sid")) for n in nodes or () if isinstance(n, dict) and n.get("sid")
                and str(n.get("proto") or "") in kinds]
    else:
        sids = list(s.get("proxies") or [])
        if nodes:
            sids = [x for x in sids if _node(nodes, x) is None and kinds
                    or str((_node(nodes, x) or {}).get("proto") or "") in kinds]
    out = _clean_pool(([first] if first else []) + sids)
    return out


def sync_sets(data: dict, nodes=()) -> bool:
    """Every step / edit: a stored type of a proxy hop follows its proxy (NODE_LIST); a set that is unknown or no
    longer fits the hop leaves its "sets"; a hop bound to sets gets the union of ALL its sets (of the types it
    takes) as its pool, the current proxy first (a built-in set needs NODE_LIST). True - changed."""
    changed = False
    for c in (data or {}).get("chains", []):
        for i, h in enumerate(c.get("hops") or []):
            changed = _sync_hop(data, c, i, h, nodes) or changed
        hops = c.get("hops") or []
        for s in c.get("subs") or [] if isinstance(c.get("subs"), list) and hops else []:
            h = s.get("hop") if isinstance(s, dict) else None
            if isinstance(h, dict):                  # hop 1 of a failover sub-chain: as hop 1 of the chain
                unit = dict(c, hops=[h] + list(hops[1:]))
                changed = _sync_hop(data, unit, 0, h, nodes) or changed
    return changed


def _sync_parallel_sets(data: dict, c: dict, i: int, h: dict, nodes=()) -> bool:
    """sync_sets for `parallel_sets` on hop `i`: prune missing set ids and orphan keys; if a bound parallel member
    is no longer in the union of its bound sets (or deleted from `nodes`), rotate it via `rotate_parallel_set_member`
    (keeping `sid` if no replacement exists). True - changed."""
    raw_ps = h.get(PARALLEL_SETS_KEY)
    if not raw_ps:
        return False
    changed = False
    ps = hop_parallel_sets(h)
    if ps != raw_ps:
        _store_parallel_sets(h, ps)
        changed = True
    for sid in list(hop_parallel(h)):
        sets = ps.get(sid)
        if not sets:
            continue
        keep = [x for x in sets if find_set(data, x) is not None]
        if keep != sets:
            changed = True
            if keep:
                ps[sid] = keep
            else:
                ps.pop(sid, None)
            _store_parallel_sets(h, ps)
        if not keep:
            continue
        if any(x.startswith(BUILTIN_SET) for x in keep) and not nodes:
            continue
        union = set_union(data, keep, nodes)
        missing_node = bool(nodes and _node(nodes, sid) is None)
        missing_union = sid not in union
        if missing_node or missing_union:
            new_sid = rotate_parallel_set_member(data, c, i, sid, nodes=nodes, prefer_running=(i == 0))
            if new_sid:
                changed = True
                ps = hop_parallel_sets(h)
    return changed


def _sync_hop(data: dict, c: dict, i: int, h: dict, nodes=()) -> bool:
    """sync_sets of one hop `i` of chain `c` (h is c["hops"][i]). True - changed."""
    changed = _sync_parallel_sets(data, c, i, h, nodes)
    if h.get("kind") != "proxy" or is_carrier_hop(h):
        return changed
    if h.get("pool_source") == POOL_BRIDGE:
        if i == 0 and is_service(c):
            changed = _sync_bridge_sets(data, c, nodes) or changed
        return changed
    proto = str((_node(nodes, str(h.get("ref") or "")) or {}).get("proto") or "") if nodes else ""
    if proto in HOP_TYPES and h.get("type") and h["type"] != proto:     # stored only when set
        h["type"] = proto
        changed = True
    ids = hop_sets(h)
    if not ids:
        if "sets" in h or "set" in h:
            _store_sets(h, [])
            changed = True
        return changed
    keep = []
    for ref in ids:
        s = find_set(data, ref)
        kinds = _clean_types(s) if s else []
        if not kinds or (i >= 1 and h.get("type") and not hop_socket(h) and not hop_reserve(h)
                         and h["type"] not in kinds) \
                or (hop_reserve(h) and not any(t_ in RESERVE_PROTOS for t_ in kinds)):
            continue
        keep.append(ref)
    if i == 0 and keep and h.get("type") and len(_union_types([find_set(data, x) for x in keep if find_set(data, x)])) > 1:
        h.pop("type", None)
        changed = True
    if keep != ids or (keep and (h.get("sets") != keep or h.get("set") != keep[0])):
        _store_sets(h, keep)
        changed = True
    if not keep:
        return changed
    if any(x.startswith(BUILTIN_SET) for x in keep) and not nodes:
        return changed
    union = set_union(data, keep, nodes, types=_pool_types(data, c, i, keep, nodes))
    ref = str(h.get("ref") or "")
    pool = _clean_pool(([ref] if ref else []) + union)
    if pool != h.get("pool") or h.get("auto") is not True:
        h["pool"], h["auto"] = pool, True
        changed = True
    return changed


def set_hop_auto(chain: dict, index: int, on: bool, pool: Iterable[str] = ()) -> dict:
    """Auto-pick of hop `index`: on / off and its pool (the current proxy is kept in the pool). A group hop has its
    own fallback order - refused. Returns the hop."""
    hops = chain.get("hops", [])
    if not 0 <= index < len(hops):
        raise IndexError(index)
    h = hops[index]
    if h.get("kind") != "proxy":
        raise ValueError("автоподбор - только у звена-прокси (у группы свой порядок резерва)")
    clean = _clean_pool(list(pool or []))
    if on and h["ref"] not in clean:
        clean.insert(0, h["ref"])
    if on or clean:
        h["auto"], h["pool"] = bool(on), clean
    else:
        h.pop("auto", None)
        h.pop("pool", None)
    return h


# ── SystemProfile chains never go through Russian / Belarusian IPs (decision of the user 08.11.2026) ──
GEO_BLOCK_KEY = "sp_chain_geo_block"            # settings.json, default True; switched off only after a warning
_BLOCKED_FLAGS = ("🇷🇺", "🇧🇾")
_BLOCKED_NAMES = ("russia", "russian federation", "belarus", "россия", "беларусь", "белоруссия")
#: Cloudflare WARP Anycast publishes localized client GeoIP (e.g. RU/BY via DME PoP) even though egress goes
#: through Cloudflare's global network (AS13335), not a Russian/Belarusian VPS.
_CF_WARP_NETS = (
    ipaddress.ip_network("104.28.0.0/16"),
    ipaddress.ip_network("2a09:bac0::/29"),
)
_CF_WARP_PUBKEY = "bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo="


def is_cloudflare_warp(node: Optional[dict]) -> bool:
    """True when the node is a Cloudflare WARP tunnel (egress IP in WARP Anycast CIDRs or canonical WARP pubkey)."""
    if not isinstance(node, dict):
        return False
    for key in ("ip", "ip_shown"):
        raw_ip = str(node.get(key) or "").strip()
        if not raw_ip:
            continue
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if any(addr in net for net in _CF_WARP_NETS):
            return True
    raw_url = str(node.get("url") or "")
    if raw_url:
        if _CF_WARP_PUBKEY in raw_url or _CF_WARP_PUBKEY in urllib.parse.unquote(raw_url):
            return True
    return False


def geo_block_on(get: Optional[Callable[..., Any]] = None) -> bool:
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            return True
    try:
        return get(GEO_BLOCK_KEY, True) is not False
    except Exception:
        return True


def sp_chain(chain: dict, nodes=(), apps_data=None) -> bool:
    """The chain takes part in a SystemProfile: one of its proxies (any hop, the proxies of a group hop, the node
    of a service chain) is a System_Proxy node (NODE_LIST "system_proxy")."""
    sids = [str((chain or {}).get("node") or "")]
    for h in (chain or {}).get("hops") or []:
        if h.get("kind") == "group":
            sids += list((_group_sub(apps_data, str(h.get("ref") or ""))[2] or {}).get("proxies") or [])
        else:
            sids.append(str(h.get("ref") or ""))
    return any(bool((_node(nodes, sid) or {}).get("system_proxy")) for sid in sids if sid)


def blocked_country(node: Optional[dict]) -> str:
    """"" - the node's exit country is allowed; else the reason: Russia / Belarus, or not checked yet (a
    SystemProfile chain never goes through an IP it does not know). Applies to every node, including Cloudflare WARP
    whose exit GeoIP resolves to Russia / Belarus."""
    if not node:
        return "нет в vless2socks"
    flag = str(node.get("flag") or "")
    country = " ".join(str(node.get("country") or "").split())
    if flag in _BLOCKED_FLAGS or country.lower() in _BLOCKED_NAMES:
        return f"IP {country or flag} - запрещено для цепочек SystemProfile"
    if not country and not flag:
        return "страна IP ещё не проверена - для цепочек SystemProfile не берётся"
    return ""


def geo_problem(chain: dict, sid: str, nodes=(), apps_data=None, on: Optional[bool] = None) -> str:
    """Why proxy `sid` may not be a hop of `chain` by the geo rule ("" - may).
    - If per-chain ``allow_ru_by`` is True (⚙ of the chain): allowed for all hops/nodes of this chain.
    - For SystemProfile chains while ``sp_chain_geo_block`` is on: strict ``blocked_country`` (blocks RU/BY and
      unchecked countries; System_Proxy nodes themselves and Cloudflare WARP are exempt).
    - For all chains while per-chain ``allow_ru_by`` is False: blocks nodes with IP in Russia / Belarus on every hop
      (``chain_geo_problem``; Cloudflare WARP and System_Proxy nodes are exempt)."""
    if allow_ru_by(chain):
        return ""
    node = _node(nodes, str(sid))
    if node is not None and node.get("system_proxy"):
        return ""
    if (geo_block_on() if on is None else on) and sp_chain(chain, nodes, apps_data):
        return blocked_country(node)
    return chain_geo_problem(chain, str(sid), nodes)


def is_system_profile_chain(chain: Optional[dict], nodes=(), apps_data=None) -> bool:
    """A SystemProfile chain (the same test as the geo rule, sp_chain): its exit / its node of a service chain /
    any of its proxies is a System_Proxy node (NODE_LIST "system_proxy")."""
    return bool(chain) and sp_chain(chain, nodes, apps_data)


def system_profile_chains(data: Optional[dict], nodes=(), apps_data=None) -> list[str]:
    """The ids of the SystemProfile chains (is_system_profile_chain), in the order of "chains"."""
    return [str(c.get("id") or "") for c in (data or {}).get("chains", []) or []
            if isinstance(c, dict) and is_system_profile_chain(c, nodes, apps_data)]


# ── Bridge of the failover units (decision of the user 10.11.2026) ──
FAILOVER_KEY = "failover"                       # data["failover"] = {"sets": [...]}
FAILOVER_DEFAULT_SETS = ["all:amneziawg"]       # the built-in "Все AmneziaWG"


def failover_sets(data: Optional[dict]) -> list[str]:
    """The favorites sets new failover units take their bridges from: data["failover"]["sets"] (known sets only),
    else FAILOVER_DEFAULT_SETS."""
    fo = (data or {}).get(FAILOVER_KEY) if isinstance(data, dict) else None
    ids = _clean_set_ids(fo.get("sets")) if isinstance(fo, dict) else []
    ids = [x for x in ids if _set_ref_ok(x) and find_set(data, x) is not None]
    return ids or list(FAILOVER_DEFAULT_SETS)


def set_failover_sets(data: dict, ids: Iterable[str]) -> list[str]:
    """Store the failover sets. ValueError: an empty list, an unknown set. Returns what is stored."""
    clean = _clean_set_ids(list(ids or []) if not isinstance(ids, str) else ids)
    if not clean:
        raise ValueError(NO_SETS_CHOSEN)
    for x in clean:
        st = find_set(data, x) if _set_ref_ok(x) else None
        if st is None or not _clean_types(st):
            raise ValueError(f"нет такого набора: {x}")
    fo = data.get(FAILOVER_KEY) if isinstance(data.get(FAILOVER_KEY), dict) else {}
    fo["sets"] = list(clean)
    data[FAILOVER_KEY] = fo
    return list(clean)


ALLOW_RU_BY_KEY = "allow_ru_by"


def allow_ru_by(chain: Optional[dict]) -> bool:
    """Per-chain setting (⚙ of the chain): True when nodes with IP in Russia / Belarus are allowed on all hops."""
    return bool((chain or {}).get(ALLOW_RU_BY_KEY) is True)


def set_allow_ru_by(data: dict, cid: str, on: bool) -> dict:
    """Switch per-chain ``allow_ru_by``: True - store explicit flag, False - remove (default: RU/BY forbidden)."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if on:
        chain[ALLOW_RU_BY_KEY] = True
    else:
        chain.pop(ALLOW_RU_BY_KEY, None)
    return chain


TELEGRAM_PROXY_KEY = "telegram_proxy"


def is_telegram_proxy(chain: Optional[dict]) -> bool:
    """True when the chain is marked as a Telegram Proxy upstream."""
    return bool((chain or {}).get(TELEGRAM_PROXY_KEY) is True)


def set_telegram_proxy(data: dict, cid: str, on: bool) -> dict:
    """Switch per-chain ``telegram_proxy``: True - store explicit flag, False - remove."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if on:
        chain[TELEGRAM_PROXY_KEY] = True
    else:
        chain.pop(TELEGRAM_PROXY_KEY, None)
    return chain


def telegram_proxy_chains(data: Optional[dict]) -> list[dict]:
    """All chains marked with ``telegram_proxy: True``, in storage order."""
    return [c for c in (data or {}).get("chains", []) if isinstance(c, dict) and is_telegram_proxy(c)]


def unit_bridge_unfit(node: Optional[dict], chain: Optional[dict] = None) -> str:
    """Why the proxy cannot be used by a chain whose RU/BY filter is active ("" - it can): its IP is in Russia /
    Belarus (applies to every node, including Cloudflare WARP nodes whose exit GeoIP is RU/BY).
    If `chain` has ``allow_ru_by=True`` (⚙ setting of the chain), always returns ""."""
    if chain is not None and allow_ru_by(chain):
        return ""
    n = node or {}
    flag = str(n.get("flag") or "")
    country = " ".join(str(n.get("country") or "").split())
    if flag in _BLOCKED_FLAGS or country.lower() in _BLOCKED_NAMES:
        return f"IP {country or flag} - узлы из России и Беларуси запрещены (настройка ⚙ цепочки)"
    return ""


def chain_geo_problem(chain: Optional[dict], sid: str, nodes=()) -> str:
    """Per-chain RU/BY check for ANY hop/node of `chain` ("" - allowed)."""
    if allow_ru_by(chain):
        return ""
    node = _node(nodes, str(sid))
    if node is None or node.get("system_proxy"):
        return ""
    return unit_bridge_unfit(node, chain)


def geo_blocked_hops(chain: dict, nodes=(), apps_data=None, on: Optional[bool] = None) -> list[tuple[int, str]]:
    """[(hop index, reason)] of the hops the geo rule forbids now (the node hop of node mode is the node itself -
    not checked; a group hop - when ALL its proxies are forbidden). Applies to SystemProfile chains (strict RU/BY +
    unchecked when geo_block_on) AND to all chains whose per-chain RU/BY filter is active (allow_ru_by is False)."""
    if not nodes or allow_ru_by(chain):
        return []
    is_sp = sp_chain(chain, nodes, apps_data)
    strict = (geo_block_on() if on is None else on) and is_sp
    if on is False and is_sp:
        return []
    out = []
    ni = node_index(chain)
    for i, h in enumerate((chain or {}).get("hops") or []):
        if i and i == ni:
            continue
        if is_carrier_hop(h):
            continue
        if h.get("kind") == "group":
            sids = list((_group_sub(apps_data, str(h.get("ref") or ""))[2] or {}).get("proxies") or [])
            whys = [geo_problem(chain, sid, nodes, apps_data, strict) for sid in sids]
            if whys and all(whys):
                out.append((i, whys[0]))
            continue
        why = geo_problem(chain, str(h.get("ref") or ""), nodes, apps_data, strict)
        if why:
            out.append((i, why))
    return out


def pool_candidates(chain: dict, index: int, sids: Optional[Iterable[str]] = None, nodes=(), apps_data=None,
                    data=None) -> list[dict]:
    """The proxies that may take place `index` of the chain by auto-pick (the pool of the hop, or `sids` - e.g.
    every proxy for the pool dialog): [{"sid", "name", "proto", "port", "running", "why"}] in order; `why` "" - may
    be picked, else the reason in Russian (a proto not allowed there, a node that rides another chain, a WireGuard
    key held by a running node - probing it through the chain would knock the node out)."""
    hops = list((chain or {}).get("hops") or [])
    if not 0 <= index < len(hops):
        return []
    if sids is None:                        # a dynamic pool (On-Bridge bridges) is computed from NODE_LIST
        if is_carrier_hop(hops[index]):
            return []
        own = str((chain or {}).get("node") or "") if is_service(chain) else ""
        sids = effective_pool(hops[index], nodes, own) if hops[index].get("kind") == "proxy" else []
    out: list[dict] = []
    # 18.11.2026: the geo setting once per call, not per candidate (a stat of settings.json each time - py-spy on
    # the chains mod: the top stat caller, pool_candidates -> geo_problem -> geo_block_on)
    geo_on = geo_block_on()
    holders: Optional[dict] = None
    nh_holders: Optional[dict] = None
    is_node_hop = index >= 1 and index == node_index(chain)
    for sid in sids:
        if is_carrier_ref(sid):
            continue
        node = _node(nodes, str(sid))
        item = {"sid": str(sid), "name": hop_title(hop("proxy", str(sid)), nodes, apps_data),
                "proto": str((node or {}).get("proto") or ""), "port": _node_port(node) if node else 0,
                "running": bool((node or {}).get("running")), "why": ""}
        if node is None:
            item["why"] = "нет в vless2socks"
        elif index >= 1 and hop_reserve(hops[index]):
            # a reserved hop (09.11.2026): WireGuard / AmneziaWG only, the chain runs a private copy - a running
            # node is no reason (the host stops it), the node-hop / socket rules do not apply
            why = reserve_problem(str(sid), nodes, apps_data, data, str((chain or {}).get("id") or ""))
            if not why and any(i != index and h.get("kind") == "proxy" and h.get("ref") == str(sid)
                               for i, h in enumerate(hops)):
                why = "это звено уже есть в цепочке"
            if not why:
                why = geo_problem(chain, str(sid), nodes, apps_data, geo_on)
            item["why"] = why
        else:
            base = [h for h in hops]
            why = hop_problem(base, index, hop("proxy", str(sid)), nodes, apps_data,
                              chain_id=str((chain or {}).get("id") or ""))
            if why == "это звено уже есть в цепочке" and hops[index].get("ref") == str(sid):
                why = ""
            want = hops[index].get("type") if hops[index].get("kind") == "proxy" and not hop_socket(hops[index]) \
                else ""                     # a socket hop takes several types (no type of its own)
            if not why and want in HOP_TYPES and item["proto"] != want and hops[index].get("ref") != str(sid):
                why = f"тип звена {proto_title(want)}, а прокси - {proto_title(item['proto'])}"
            if index >= 1 and hop_socket(hops[index]):
                # through the node's own socket (09.11.2026): any running node; a stopped one only when the chain
                # can dial it itself (CHAIN_PROTOS, a WireGuard key held by nobody)
                if why and why.startswith(("узел уже едет по цепочке", "тип прокси", "AmneziaWG", "OpenVPN")):
                    why = ""
                if not why and not item["running"] and item["proto"] not in CHAIN_PROTOS:
                    why = f"{proto_title(item['proto'])}: через сокет - только запущенный узел"
                if not why and not item["running"] and item["proto"] == "wireguard" \
                        and _app_labels(apps_data, str(sid)):
                    why = f"ключ WireGuard занят приложением - не подбирается"
                if not why and item["proto"] in RESERVE_PROTOS:
                    owner = _reserved_by_other(str(sid), node, data, str((chain or {}).get("id") or ""))
                    if owner:
                        why = f"зарезервирован цепочкой {owner}"
                if not why:
                    why = geo_problem(chain, str(sid), nodes, apps_data, geo_on)
                item["why"] = why
                out.append(item)
                continue
            if not why and index >= 1 and not is_node_hop and item["proto"] in NODE_HOP_PROTOS:
                why = f"{proto_title(item['proto'])} - узел-звено (свой процесс): автоподбором не берётся"
            if not why and is_node_hop and not item["port"]:
                why = "у узла нет порта"
            if not why and is_node_hop and data is not None:
                if nh_holders is None:
                    nh_holders = node_hop_holders(data, chain)
                why = node_hop_taken(data, chain, str(sid), nh_holders)
            if not why and index >= 1 and not is_node_hop and item["proto"] == "wireguard" and (
                    node.get("running") or _app_labels(apps_data, str(sid))):
                why = f"ключ WireGuard занят узлом :{item['port']} - не подбирается"
            if not why and index == 0 and not item["port"]:
                why = "у узла нет порта"
            if not why and index == 0:      # a favorites bridge is never shared (decision of the user 10.11.2026)
                if holders is None and data is not None:   # once per call, not per candidate (19.11.2026, CPU)
                    holders = bridge_holders(data, chain, nodes=nodes)
                why = bridge_taken(data, chain, str(sid), nodes, holders)
            if not why and item["proto"] in RESERVE_PROTOS:
                owner = _reserved_by_other(str(sid), node, data, str((chain or {}).get("id") or ""))
                if owner:
                    why = f"зарезервирован цепочкой {owner}"
            if not why:
                why = geo_problem(chain, str(sid), nodes, apps_data, geo_on)
            item["why"] = why
        out.append(item)
    # the Watcher's stop-list / pauses (18.11.2026): never auto-picked; the node a user-set hop holds stays usable
    h = hops[index]
    for item in out:
        if not item["why"] and (item["sid"] != str(h.get("ref") or "") or _picks_itself(h)):
            item["why"] = watcher_hold(item["sid"])
    return out


# ── the Watcher's stop-list and pauses (node_backoff, runtime/watcher_backoff.json; decision of the user 18.11.2026) ──
# The auto-pick of the chains (a hop's pool, an On-Bridge bridge, a failover unit's bridge, the spares of the lean
# start "по запросу") never takes a node the user put on the Watcher's stop-list or a node the Watcher paused (it did
# not come up several times in a row). A hop the USER set (a fixed / locked one, a reserve node) keeps its node - it
# is not skipped silently: the API marks it (Hop.watcher_hold, ParallelNode.watcher_hold) and the scheme shows it.
# The state file is read here (read-only, re-read when its mtime changes): node_backoff caches its state per process
# for the Watcher's own counters - the chains mod must see the GUI's changes without touching those counters.
HOLD_STOP = "узел в стоп-листе Watcher"
HOLD_PAUSE = "узел на паузе Watcher"
_HOLD_CACHE: dict = {"path": None, "mtime": None, "stop": set(), "until": {}}
HOLD_STAT_S = 0.5                # 18.11.2026: the state file is stat'ed at most this often (_hold_state)


def _hold_state() -> tuple[set, dict]:
    try:
        import node_backoff
        path = node_backoff.state_path()
    except Exception:                                      # noqa: BLE001 - no module / settings: no hold
        return set(), {}
    c = _HOLD_CACHE
    # 18.11.2026 (CPU): watcher_hold runs per candidate of every pool count (pool_candidates, many per second from the
    # units' keep) and each one did a stat of the state file (~2% of the samples, py-spy). The stat at most every
    # HOLD_STAT_S: a stop-list / pause change is seen up to 0.5 s later (the Watcher's pauses are minutes long)
    now = time.monotonic()
    if c["path"] == str(path) and now - c.get("checked", -1e9) < HOLD_STAT_S:
        return c["stop"], c["until"]
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        mtime = None
    c["checked"] = now
    if c["path"] != str(path) or c["mtime"] != mtime:
        stop, until = set(), {}
        if mtime is not None:
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                raw = raw if isinstance(raw, dict) else {}
                stop = {str(k) for k in (raw.get("stoplist") or {}) if k}
                for k, v in (raw.get("nodes") or {}).items():
                    try:
                        u = float((v or {}).get("until") or 0) if isinstance(v, dict) else 0.0
                    except (TypeError, ValueError):
                        u = 0.0
                    if k and u > 0:
                        until[str(k)] = u
            except (OSError, ValueError):
                stop, until = set(), {}
        c.update(path=str(path), mtime=mtime, stop=stop, until=until)
    return c["stop"], c["until"]


def watcher_hold(sid: Any, now: Optional[float] = None) -> str:
    """Why the Watcher holds node `sid` ("" - it does not): HOLD_STOP (the user's stop-list) or HOLD_PAUSE with the
    end of the pause ("узел на паузе Watcher до 14:20")."""
    sid = str(sid or "").strip()
    if not sid:
        return ""
    try:
        stop, until = _hold_state()
    except Exception:                                      # noqa: BLE001 - never costs a chain
        return ""
    if sid in stop:
        return HOLD_STOP
    u = until.get(sid, 0.0)
    if u > (time.time() if now is None else now):
        return f"{HOLD_PAUSE} до {time.strftime('%H:%M', time.localtime(u))}"
    return ""


def _picks_itself(h: dict) -> bool:
    """The hop takes its node by auto-pick (auto / a dynamic bridge pool) and is not locked by the user."""
    return bool((hop_auto(h) or h.get("pool_source")) and not h.get("lock"))


def picked_hold(h: Optional[dict]) -> str:
    """The Watcher holds ("" - not) the current node of a hop that takes its node by auto-pick (_picks_itself).
    19.11.2026 (bug: chain-30, a sub on a paused warpgen-1014511): such a node is out of the pool for the time of
    the hold - the chains mod never starts it for the hop and the hop leaves it (re-pick); no other node in the pool -
    the hop waits dead (killswitch / the donor of the main node), its stored ref is only the last pick. A hop the
    user set (fixed / 🔒) keeps its node - "" here."""
    if not isinstance(h, dict) or h.get("kind") != "proxy" or not _picks_itself(h):
        return ""
    return watcher_hold(h.get("ref"))


def remove_hop(chain: dict, index: int) -> bool:
    """False for a bad index and for the last hop (a chain keeps at least one).
    On a service On-Bridge chain, only intermediate hops (1 <= index < len(hops) - 1) may be removed here
    (updating node_hop to len(hops) - 1); hop 0 uses remove_onbridge_bridge and the exit hop is locked."""
    hops = chain.get("hops", [])
    if is_service(chain):
        if len(hops) < 3 or not (1 <= index < len(hops) - 1):
            return False
        del hops[index]
        chain["node_hop"] = len(hops) - 1
        chain["exit_node"] = True
        return True
    if len(hops) <= 1 or not 0 <= index < len(hops):
        return False
    del hops[index]
    return True


def move_hop(chain: dict, index: int, delta: int) -> bool:
    """Swap with the neighbour; False when out of range or a group would leave the place of hop 1."""
    hops = chain.get("hops", [])
    j = index + delta
    if not (0 <= index < len(hops) and 0 <= j < len(hops)) or index == j:
        return False
    if is_service(chain) and (index in (0, len(hops) - 1) or j in (0, len(hops) - 1)):
        return False
    a, b = hops[index], hops[j]
    if (a["kind"] == "group" and j != 0) or (b["kind"] == "group" and index != 0):
        return False
    hops[index], hops[j] = b, a
    return True


#: 19.11.2026 (CPU, py-spy on the chains mod: _node ~40% of the process): (the NODE_LIST list, its length,
#: {sid: (position, node)}) of the last list looked up. The mod looks nodes up by sid per candidate of every pool
#: (pool_candidates, bridge_taken, hop_title, ...) - a linear scan each made a re-pick quadratic in the nodes.
_NODE_INDEX: tuple = (None, 0, {})


def _node(nodes, sid: str) -> Optional[dict]:
    global _NODE_INDEX
    if isinstance(nodes, list) and len(nodes) > 8:
        ref, n, idx = _NODE_INDEX
        if ref is not nodes or n != len(nodes):
            idx = {}
            for pos, x in enumerate(nodes):
                if isinstance(x, dict):
                    idx.setdefault(str(x.get("sid") or ""), (pos, x))
            _NODE_INDEX = (nodes, len(nodes), idx)
        got = idx.get(sid)
        # the same list changed in place (an item replaced, a sid edited): the hit is checked, a miss scanned
        if got is not None and nodes[got[0]] is got[1] and str(got[1].get("sid") or "") == sid:
            return got[1]
    return next((n for n in nodes or () if isinstance(n, dict) and str(n.get("sid") or "") == sid), None)


def _app(apps_data, app_sys: str) -> tuple[Optional[dict], Optional[dict]]:
    for inst in (apps_data or {}).get("instances", []) if isinstance(apps_data, dict) else []:
        for app in inst.get("apps", []) or []:
            if app.get("sys") == app_sys:
                return inst, app
    return None, None


def _group_sub(apps_data, ref: str) -> tuple[Optional[dict], Optional[dict], Optional[dict]]:
    """(instance, app, subgroup) of the apps group `<app sys>.<proto>`."""
    m = _GROUP_RE.match(ref or "")
    if not m:
        return None, None, None
    inst, app = _app(apps_data, m.group(1))
    if app is None:
        return None, None, None
    sub = next((s for s in app.get("subs", []) or [] if s.get("proto") == m.group(2)), None)
    return inst, app, sub


def hop_problem(hops, index: int, hop_: dict, nodes=(), apps_data=None, chain_id: str = "") -> str:
    """Why `hop_` cannot take place `index` (0 = hop 1) of the chain `hops`; "" when it can. The hop now at `index`
    (if any) is the one being replaced: it is not counted as a repeat. A node that rides a chain other than
    `chain_id` (NODE chain_bridge) may only be hop 1 (a chain inside a chain)."""
    hops = list(hops or [])
    kind = (hop_ or {}).get("kind")
    ref = str((hop_ or {}).get("ref") or "")
    if kind not in HOP_KINDS or not ref:
        return "неизвестный тип звена"
    if not 0 <= index <= len(hops) or index >= MAX_HOPS:
        return f"в цепочке не больше {MAX_HOPS} звеньев"
    repeated = any(h.get("kind") == kind and h.get("ref") == ref for i, h in enumerate(hops) if i != index)
    if kind == "group":
        if index != 0:
            return "группа приложения может быть только первым звеном (bridge1)"
        if _group_sub(apps_data, ref)[2] is None:
            return "нет такой группы приложений"
        return "это звено уже есть в цепочке" if repeated else ""
    if repeated:
        return "это звено уже есть в цепочке"
    if index == 0 and is_carrier_ref(ref):
        return ""
    node = _node(nodes, ref)
    if nodes and node is None:
        return "нет такого прокси"
    is_svc_hops = bool(hops and len(hops) >= 2
                       and (hops[0].get("pool_source") == POOL_BRIDGE or is_carrier_hop(hops[0])))
    if is_svc_hops:     # a service chain (the On-Bridge of a node, bridged or bridgeless)
        same = index < len(hops) and hops[index].get("kind") == kind and hops[index].get("ref") == ref
        exit_idx = len(hops) - 1
        own = str(hops[exit_idx].get("ref") or "")
        if index >= exit_idx and not same:
            return SERVICE_LOCKED
        if index < exit_idx and ref == own and not same:
            return "это сам узел цепочки"
        if index == 0 and not same and hops[0].get("pool_source") == POOL_BRIDGE:
            if bridge_source(hops[0]) == BRIDGE_SRC_SETS:
                why = bridge_unfit(node, own) if nodes else ("это сам узел цепочки" if ref == own else "")
                if why:
                    return f"мост служебной цепочки: {why}"
            elif nodes and not (node or {}).get("bridge"):
                return "bridge1 служебной цепочки On-Bridge - только мост (прокси с флагом 🌉 Bridge)"
    if index == 0:
        return ""
    if hop_socket(hop_) or (index < len(hops) and hop_socket(hops[index])):
        return ""                           # through the node's own socket: any proto, the node keeps its own route
    if hop_reserve(hop_) or (index < len(hops) and hop_reserve(hops[index])):
        proto = str((node or {}).get("proto") or "")
        if nodes and proto not in RESERVE_PROTOS:
            return f"резервное звено - только WireGuard / AmneziaWG, а прокси - {proto_title(proto) or '?'}"
        return ""                           # reserved: the chain runs a private copy (xray / its own mihomo)
    cb = chain_bridge_of(node)
    if cb and cb.get("chain") != chain_id:
        return f"узел уже едет по цепочке {cb.get('name') or cb.get('chain')}: только bridge1 (вложенная цепочка)"
    proto = str((node or {}).get("proto") or "")
    if proto in CHAIN_PROTOS:
        return ""
    if proto in NODE_HOP_PROTOS:
        if is_svc_hops and index < len(hops) - 1:
            return (f"{proto_title(proto)} - узел-звено, а в служебной цепочке On-Bridge "
                    f"звено-узел уже занято выходом ({hop_title(hops[-1], nodes, apps_data)})")
        # the node hop: its own process dials through the chain's bridge port - one node hop per chain
        other = next((i for i, h in enumerate(hops) if i >= 1 and i != index and _node_only(h, nodes)), None)
        if other is not None:
            return (f"{proto_title(proto)} - узел-звено, а в цепочке уже есть звено-узел "
                    f"{hop_title(hops[other], nodes, apps_data)}: второй - только первым звеном (bridge1)")
        return ""
    if proto in OWN_PROCESS_PROTOS:
        return f"{proto_title(proto)} работает в своём процессе: только первым звеном (bridge1)"
    return "тип прокси неизвестен"


def can_add(chain: dict, side: str, nodes=(), apps_data=None) -> tuple[bool, str]:
    """May a hop be added on the left (a new hop 1) / right (a new exit)? (ok, why not)."""
    if side not in ("left", "right"):
        raise ValueError(side)
    hops = list((chain or {}).get("hops", []))
    if is_service(chain):
        return False, SERVICE_LOCKED
    if len(hops) >= MAX_HOPS:
        return False, f"в цепочке уже {MAX_HOPS} звеньев"
    if side == "left" and hops:
        first = hops[0]
        title = hop_title(first, nodes, apps_data)
        if first.get("kind") == "group":
            return False, f"{title} - группа приложения: она может быть только первым звеном"
        proto = hop_proto(first, nodes, apps_data)
        if proto in NODE_HOP_PROTOS:
            if any(i >= 1 and _node_only(h, nodes) for i, h in enumerate(hops)):
                return False, f"{title} не может стать вторым звеном: в цепочке уже есть звено-узел AmneziaWG"
        elif proto not in CHAIN_PROTOS:
            why = (f"{proto_title(proto)} работает в своём процессе" if proto in OWN_PROCESS_PROTOS
                   else "тип прокси неизвестен")
            return False, f"{title} не может стать вторым звеном: {why}"
    return True, ""


def role(index: int, count: int) -> str:
    """"bridge1", "bridge2", ...; the last hop is "выход"."""
    return "выход" if index == count - 1 else f"bridge{index + 1}"


def hop_title(hop_: dict, nodes=(), apps_data=None) -> str:
    """Group: "Discord · VLESS"; proxy: the user's name of the node; unknown - the ref."""
    ref = str((hop_ or {}).get("ref") or "")
    if ref == MAIN_PARALLEL_ID:
        return "Главный узел (TUN)"
    if ref == MAIN2_PARALLEL_ID:
        return f"{SYSTEM_TUN_2_NAME} (TUN)"
    if ref == RESERVE_ID:
        return RESERVE_CHAIN_NAME
    if ref == RESERVE2_ID:
        return RESERVE2_CHAIN_NAME
    if (hop_ or {}).get("kind") == "group":
        _inst, app, _sub = _group_sub(apps_data, ref)
        if app is None:
            return ref
        return f"{app.get('name') or app.get('sys')} · {proto_title(ref.rsplit('.', 1)[1])}"
    node = _node(nodes, ref)
    name = " ".join(str((node or {}).get("name") or "").split())
    return name or ref


def hop_proto(hop_: dict, nodes=(), apps_data=None) -> str:
    """Group: its proto (the part after the dot); proxy: NODE "proto" ("" when unknown)."""
    ref = str((hop_ or {}).get("ref") or "")
    if (hop_ or {}).get("kind") == "group":
        return ref.rsplit(".", 1)[1] if "." in ref else ""
    return str((_node(nodes, ref) or {}).get("proto") or "")


def wg_conflicts(chain: dict, nodes=(), apps_data=None) -> list[dict]:
    """WireGuard hops 2..N whose key is busy elsewhere (fix 08.11.2026). A WireGuard server keeps ONE session per
    key - the side that did the last handshake wins - so the chain and the node of the same proxy knock each other
    out. One entry per such hop: {"index", "sid", "port", "running", "apps": ["Приложение1 › Discord", ...]}:
    `running` - the node itself is up now; `apps` - applications whose subgroups hold the proxy (the apps Watcher
    starts it again while the instance has `auto`)."""
    out: list[dict] = []
    hops = (chain or {}).get("hops") or []
    for i, h in enumerate(hops):
        if i == 0 or h.get("kind") != "proxy":
            continue
        if i == node_index(chain):
            continue                        # node mode: the running node IS this hop
        if hop_reserve(h):
            continue                        # reserved: the host stops the node, the chain runs a private copy
        node = _node(nodes, str(h.get("ref") or ""))
        if hop_socket(h) and (node or {}).get("running"):
            continue                        # through the running node's own socket: the key stays with the node
        if hop_socket(h) and not _app_labels(apps_data, h["ref"]):
            continue                        # stopped, held by nobody: the chain dials it alone
        if node is None or str(node.get("proto") or "") != "wireguard":
            continue
        apps = _app_labels(apps_data, h["ref"])
        running = bool(node.get("running"))
        if running or apps:
            out.append({"index": i, "sid": h["ref"], "port": _node_port(node), "running": running, "apps": apps})
    return out


def _app_labels(apps_data, sid: str) -> list[str]:
    """"Приложение1 › Discord" of every application whose proxy subgroup holds the proxy `sid`."""
    out: list[str] = []
    for inst in (apps_data or {}).get("instances", []) if isinstance(apps_data, dict) else []:
        for app in inst.get("apps", []) or []:
            for sub in app.get("subs", []) or []:
                if sub.get("proto") != CHAIN_SUB and sid in (sub.get("proxies") or []):
                    label = f"{inst.get('name', '')} › {app.get('name') or app.get('sys', '')}"
                    if label not in out:
                        out.append(label)
    return out


def conflict_text(c: dict) -> str:
    """The warning of one wg_conflicts entry, in Russian."""
    parts = []
    if c.get("running"):
        parts.append(f"этот ключ WireGuard уже использует запущенный узел :{c.get('port')} - они будут выбивать "
                     f"друг друга; остановите узел")
    if c.get("apps"):
        parts.append("прокси стоит в приложении " + ", ".join(c["apps"]) + " - его Watcher поднимает узел снова; "
                     "уберите прокси из подгруппы")
    return "; ".join(parts)


def hop1_problem(chain: dict, nodes=(), apps_data=None, dead=()) -> str:
    """Why hop 1 has no live proxy (fix 08.11.2026: "нет живого прокси" said nothing): `dead` - ports that are
    running but did not pass a probe."""
    hops = (chain or {}).get("hops") or []
    if not hops:
        return "bridge1: нет звеньев"
    title = hop_title(hops[0], nodes, apps_data)
    cands = hop1_candidates(chain, nodes, apps_data)
    if not cands:
        return f"bridge1: {title} - нет в vless2socks"
    running = [(s, p) for s, p, r in cands if r]
    if not running:
        if len(cands) == 1:
            return f"bridge1: {title} (:{cands[0][1]}) не запущен"
        return f"bridge1: {title} - ни один из {len(cands)} прокси не запущен"
    if len(cands) == 1:
        return f"bridge1: {title} (:{running[0][1]}) запущен, но не пропускает трафик"
    ports = ", ".join(f":{p}" for _s, p in running)
    return f"bridge1: {title} - запущенные прокси ({ports}) не пропускают трафик"


def _node_port(node: dict) -> int:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return 0


def hop1_candidates(chain: dict, nodes, apps_data=None) -> list[tuple[str, int, bool]]:
    """(sid, port, running) of hop 1: the proxy itself or the group's proxies in their order; only the proxies
    the host knows (NODE_LIST) with a port; a SystemProfile chain without the proxies the geo rule forbids."""
    hops = (chain or {}).get("hops", [])
    if not hops or is_carrier_hop(hops[0]):
        return []
    first = hops[0]
    if first.get("kind") == "group":
        sub = _group_sub(apps_data, first.get("ref", ""))[2]
        sids = list((sub or {}).get("proxies") or [])
    else:
        sids = [first.get("ref", "")]
    out: list[tuple[str, int, bool]] = []
    for sid in sids:
        node = _node(nodes, sid)
        port = _node_port(node) if node else 0
        if port and all(s != sid for s, _p, _r in out) and not geo_problem(chain, sid, nodes, apps_data):
            out.append((sid, port, bool(node.get("running"))))
    return out


# ── On-Bridge via chains (stage 2) ──
def is_service(chain: Optional[dict]) -> bool:
    """The service chain of the On-Bridge of a node (make_onbridge_chain; changed from the Overview)."""
    return bool((chain or {}).get("service") == SERVICE_ONBRIDGE and (chain or {}).get("node"))


def onbridge_chain(data: dict, node_sid: str) -> Optional[dict]:
    """The service On-Bridge chain of the node `node_sid`, None when it has none."""
    sid = str(node_sid or "")
    if not sid:
        return None
    return next((c for c in (data or {}).get("chains", []) if is_service(c) and c.get("node") == sid), None)


def bridge_sids(nodes) -> list[str]:
    """The bridges: sids of NODE_LIST with "bridge": true, in NODE_LIST order."""
    out: list[str] = []
    for n in nodes or ():
        sid = str(n.get("sid") or "") if isinstance(n, dict) else ""
        if sid and n.get("bridge") is True and sid not in out:
            out.append(sid)
    return out


def effective_pool(hop_: Optional[dict], nodes=(), own: str = "") -> list[str]:
    """The pool the auto-pick takes from. "pool_source" "bridge": every bridge of NODE_LIST (in its order), "pref"
    first, minus "pool_exclude", minus `own` (the node of the chain); unknown nodes - the last computed "pool". Any
    other hop - its "pool"."""
    h = hop_ or {}
    if is_carrier_hop(h):
        return []
    exclude = set(_clean_pool(h.get("pool_exclude"))) | ({own} if own else set())
    if h.get("pool_source") == POOL_BRIDGE and bridge_source(h) == BRIDGE_SRC_SETS:
        # favorites bridges: the pool computed from the sets (_sync_bridge_sets) is stored in "pool"
        sids = _clean_pool(h.get("pool"))
        if nodes:
            # 18.11.2026: one sid -> node index instead of a linear _node() per pool entry (quadratic on every
            # view of the chains mod - py-spy: ~17% of its CPU in _node via effective_pool / view_of)
            by_sid = {}
            for n in nodes:
                if isinstance(n, dict):
                    by_sid.setdefault(str(n.get("sid") or ""), n)
            sids = [s for s in sids if not bridge_unfit(by_sid.get(s), own)]
        pref = str(h.get("pref") or "")
        if pref in sids:
            sids.remove(pref)
            sids.insert(0, pref)
    elif h.get("pool_source") == POOL_BRIDGE and nodes:
        sids = bridge_sids(nodes)
        pref = str(h.get("pref") or "")
        if pref in sids:
            sids.remove(pref)
            sids.insert(0, pref)
    else:
        sids = _clean_pool(h.get("pool"))
    return [s for s in sids if s not in exclude]


def make_onbridge_chain(data: dict, node_sid: str, nodes=(), pref: str = "", exclude=()) -> dict:
    """The service On-Bridge chain of the node (the existing one when it has one): "On-Bridge · <node name>", auto,
    hops [the bridge (auto-pick from effective_pool), the node], node_hop 1. ValueError: no sid, a node in its own
    process that cannot ride the bridge of a chain (OpenVPN; AmneziaWG can - its mihomo dials through the bridge
    port, 08.11.2026), no bridges."""
    sid = str(node_sid or "").strip()
    if not sid:
        raise ValueError("нет sid узла")
    have = onbridge_chain(data, sid)
    if have is not None:
        return have
    node = _node(nodes, sid)
    proto = str((node or {}).get("proto") or "")
    if proto in OWN_PROCESS_PROTOS and proto not in NODE_HOP_PROTOS:
        raise ValueError(f"{proto_title(proto)}: On-Bridge недоступен - "
                         "свой процесс не умеет ехать по мосту цепочки")
    pref = str(pref or "").strip()
    if pref == sid:
        pref = ""
    first = {"kind": "proxy", "ref": "", "auto": True, "pool": [], "pool_source": POOL_BRIDGE,
             "pool_exclude": [s for s in _clean_pool(list(exclude or [])) if s != pref], "pref": pref}
    pool = effective_pool(first, nodes, own=sid)
    if pref and (not nodes or pref in bridge_sids(nodes)):
        ref = pref                          # a pref that is no bridge (any more) only waits for its flag
    else:
        ref = pool[0] if pool else next((s for s in bridge_sids(nodes) if s != sid), "")
    if not ref:
        raise ValueError(NO_BRIDGES)
    first["ref"], first["pool"] = ref, pool
    name = " ".join(str((node or {}).get("name") or sid).split())
    taken = {c.get("name", "") for c in (data or {}).get("chains", [])}
    chain = new_chain(data, hops=[first, hop("proxy", sid)], name=_free_name(f"On-Bridge · {name}", taken),
                      auto=True)
    chain.update(named=True, owner="", service=SERVICE_ONBRIDGE, node=sid, node_hop=1, exit_node=True)
    return chain


def set_onbridge_pool(data: dict, node_sid: str, pref: str = "", exclude=(), nodes=()) -> dict:
    """The bridges of the service chain of the node: `pref` - the preferred bridge (first in the pool and the hop
    now; "" - none), `exclude` - bridges not to use. An excluded current bridge gives way to the next one of the
    last computed pool (the Watcher picks by ping anyway). KeyError - the node has no service chain."""
    chain = onbridge_chain(data, node_sid)
    if chain is None:
        raise KeyError(node_sid)
    first = chain["hops"][0]
    pref = str(pref or "").strip()
    if pref == chain.get("node"):
        pref = ""
    excl = [s for s in _clean_pool(list(exclude or [])) if s != pref]
    first.update(auto=True, pool_source=POOL_BRIDGE, pref=pref, pool_exclude=excl)
    if bridge_source(first) == BRIDGE_SRC_SETS:         # favorites bridges: recomputed from the sets
        first["pool"] = onbridge_pool(data, chain, nodes)
    else:
        rest = [s for s in _clean_pool(first.get("pool")) if s not in excl and s != pref]
        first["pool"] = ([pref] if pref else []) + rest
    if pref:
        first["ref"] = pref
    elif first.get("ref") in excl and first["pool"]:
        first["ref"] = first["pool"][0]
    return chain


def remove_onbridge_chain(data: dict, node_sid: str) -> bool:
    """Remove the service chain of the node; True when there was one."""
    sid = str(node_sid or "")
    before = len((data or {}).get("chains", []))
    data["chains"] = [c for c in data.get("chains", []) if not (is_service(c) and c.get("node") == sid)]
    return len(data["chains"]) != before


def remove_onbridge_bridge(
    data: dict,
    cid: str,
    *,
    system_tun_on: Optional[bool] = None,
    default_par: Optional[bool] = None,
    rsvs: Optional[dict] = None,
) -> dict:
    """Remove the sole proxy bridge on a service On-Bridge chain so the exit node rides the Main Node ("@main")
    and/or Reserve Node ("@reserve" / "@reserve2") directly. Saves previous bridge config in `saved_bridge`."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    hops = chain.get("hops") or []
    if not is_service(chain) or len(hops) < 2:
        raise ValueError("убрать мост можно только у служебной цепочки On-Bridge")
    h0 = hops[0]
    if is_carrier_hop(h0):
        raise ValueError("у цепочки уже убран мост — замените узел или верните мост")
    par_list = list(hop_parallel(h0))
    if not par_list:
        par_list = list(pool_levels(chain, rsvs=rsvs, data=data).get(0) or [])
    st_on = globals()["system_tun_on"]() if system_tun_on is None else bool(system_tun_on)
    par_main_was = parallel_main(chain, default_par)
    has_main = bool(st_on and (not tun_bypass(chain, default_par) or par_main_was))
    rsv_list = [s for s in par_list if s in (RESERVE_ID, RESERVE2_ID)]
    if has_main:
        primary = MAIN_PARALLEL_ID
        kept_parallel = [s for s in par_list if s != primary]
    elif rsv_list or par_list:
        primary = (rsv_list or par_list)[0]
        kept_parallel = [s for s in par_list if s != primary]
    else:
        raise ValueError(
            "Нельзя убрать единственный мост без замены: включите «Through Главный TUN» / "
            "«Параллельный Главный узел» или добавьте «Резервный узел» к звену 1"
        )
    prev_tun_bypass = bool(chain.get("tun_bypass") is True)
    saved = {k: copy.deepcopy(h0[k]) for k in _SAVED_BRIDGE_KEYS if k in h0}
    if primary == MAIN_PARALLEL_ID:
        if par_main_was:
            saved["was_parallel_main"] = True
        elif not prev_tun_bypass:
            saved["was_through_main"] = True
    chain["saved_bridge"] = saved
    new_h0: dict = {"kind": "proxy", "ref": primary, "auto": False, "pool": []}
    if h0.get("id"):
        new_h0["id"] = h0["id"]
    if kept_parallel:
        new_h0[PARALLEL_KEY] = kept_parallel
        kept_ps = {s: list(ids) for s, ids in hop_parallel_sets(h0).items() if s in kept_parallel}
        if kept_ps:
            new_h0[PARALLEL_SETS_KEY] = kept_ps
    chain["hops"][0] = new_h0
    chain.pop("subs", None)
    chain.pop("unit", None)
    chain.pop("failover", None)
    chain.pop("standard", None)
    if primary == MAIN_PARALLEL_ID:
        chain.pop("tun_bypass", None)
        if par_main_was:
            chain["parallel_main"] = False
    return chain


def restore_onbridge_bridge(data: dict, cid: str, nodes=(), ref: str = "") -> dict:
    """Restore a proxy bridge on a bridgeless On-Bridge chain (no-op if it already has a proxy bridge)."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if not is_service(chain):
        raise ValueError("вернуть мост можно только у служебной цепочки On-Bridge")
    if not is_bridgeless_onbridge(chain):
        return chain
    own = str(chain.get("node") or "")
    other_refs = {own} | {str(h.get("ref") or "") for h in (chain.get("hops") or [])[1:] if h.get("kind") == "proxy"}
    saved = chain.get("saved_bridge") if isinstance(chain.get("saved_bridge"), dict) else {}
    chosen = str(ref or "").strip()
    if chosen and is_carrier_ref(chosen):
        raise ValueError("выберите прокси-мост")
    if not chosen:
        chosen = str(saved.get("ref") or "").strip()
    if chosen in other_refs or is_carrier_ref(chosen):
        chosen = ""
    if not chosen and nodes:
        cands = [s for s in bridge_sids(nodes) if s not in other_refs]
        held = bridge_holders(data, chain, nodes=nodes)
        free = [s for s in cands if s not in held]
        chosen = (free or cands or [""])[0]
    if not chosen:
        raise ValueError(NO_BRIDGES)
    old_h0 = chain["hops"][0]
    new_h0: dict = {
        "kind": "proxy",
        "ref": chosen,
        "auto": True,
        "pool": [],
        "pool_source": POOL_BRIDGE,
        "pool_exclude": [s for s in _clean_pool(saved.get("pool_exclude")) if s != chosen],
        "pref": str(saved.get("pref") or "").strip(),
    }
    if old_h0.get("id"):
        new_h0["id"] = old_h0["id"]
    bsrc = saved.get("bridge_src") or saved.get("bridge_source")
    if bsrc == BRIDGE_SRC_SETS:
        new_h0["bridge_src"] = BRIDGE_SRC_SETS
        _store_sets(new_h0, _clean_set_ids(saved.get("sets")))
    kept_par = [s for s in hop_parallel(old_h0) if s != chosen]
    if kept_par:
        new_h0[PARALLEL_KEY] = kept_par
        kept_ps = {s: list(ids) for s, ids in hop_parallel_sets(old_h0).items() if s in kept_par}
        if kept_ps:
            new_h0[PARALLEL_SETS_KEY] = kept_ps
    chain["hops"][0] = new_h0
    chain.pop("saved_bridge", None)
    if saved.get("was_parallel_main") is True:
        chain["parallel_main"] = True
    elif saved.get("was_through_main") is True:
        chain.pop("tun_bypass", None)
    if nodes:
        new_h0["pool"] = onbridge_pool(data, chain, nodes)
    return chain


def set_onbridge_carrier(data: dict, cid: str, carrier: str) -> dict:
    """Switch a service On-Bridge chain directly to a carrier ("@main" / "@reserve" / "@reserve2")."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    hops = chain.get("hops") or []
    if not is_service(chain) or len(hops) < 2:
        raise ValueError("сменить несущий узел можно только у служебной цепочки On-Bridge")
    carrier = str(carrier or "").strip()
    if carrier not in CARRIER_IDS:
        raise ValueError(f"неизвестный несущий узел: {carrier!r}")
    if carrier in MAIN_CARRIER_IDS:
        why = _main_reach_problem(data, chain)
        if why:
            raise ValueError(why)
    else:
        slot = slot_of_id(carrier)
        why = reserve_member_problem(chain, rsv=None, slot=slot, data=data)
        if why:
            raise ValueError(why)
    h0 = hops[0]
    par_main_was = parallel_main(chain)
    if not is_carrier_hop(h0):
        prev_tun_bypass = bool(chain.get("tun_bypass") is True)
        saved = {k: copy.deepcopy(h0[k]) for k in _SAVED_BRIDGE_KEYS if k in h0}
        if carrier in MAIN_CARRIER_IDS:
            if par_main_was:
                saved["was_parallel_main"] = True
            elif not prev_tun_bypass:
                saved["was_through_main"] = True
        chain["saved_bridge"] = saved
    kept_par = [s for s in hop_parallel(h0) if s != carrier]
    new_h0: dict = {"kind": "proxy", "ref": carrier, "auto": False, "pool": []}
    if h0.get("id"):
        new_h0["id"] = h0["id"]
    if kept_par:
        new_h0[PARALLEL_KEY] = kept_par
        kept_ps = {s: list(ids) for s, ids in hop_parallel_sets(h0).items() if s in kept_par}
        if kept_ps:
            new_h0[PARALLEL_SETS_KEY] = kept_ps
    chain["hops"][0] = new_h0
    chain.pop("subs", None)
    chain.pop("unit", None)
    chain.pop("failover", None)
    chain.pop("standard", None)
    if carrier in MAIN_CARRIER_IDS:
        chain.pop("tun_bypass", None)
        if par_main_was or chain.get("parallel_main") is True:
            chain["parallel_main"] = False
    return chain


# ── favorites bridges of a service chain (decision of the user 10.11.2026) ──
def bridge_source(hop_: Optional[dict]) -> str:
    """Where hop 1 of a service chain takes its bridges: BRIDGE_SRC_SETS ("bridge_src": "sets") or BRIDGE_SRC_GROUP
    (the group 🌉 Bridge - the default). "sets" with no set left (the sets were deleted) stays "sets" with an empty
    pool: the node is without a bridge and waits (decision of the user 10.11.2026, no fall back to the group)."""
    h = hop_ or {}
    if h.get("pool_source") == POOL_BRIDGE and h.get("bridge_src") == BRIDGE_SRC_SETS:
        return BRIDGE_SRC_SETS
    return BRIDGE_SRC_GROUP


def bridge_unfit(node: Optional[dict], own: str = "", data: Optional[dict] = None) -> str:
    """Why a favorites proxy cannot be the bridge of the service chain of node `own` ("" - it can): unknown, the
    node itself, a proxy that is On-Bridge itself (NODE_LIST "on_bridge", its own service chain in `data`) or one
    that rides a chain (NODE_LIST "chain_bridge")."""
    n = node or {}
    sid = str(n.get("sid") or "")
    if not sid:
        return "нет в vless2socks"
    if sid == own:
        return "это сам узел цепочки"
    if n.get("on_bridge") is True or (data is not None and onbridge_chain(data, sid) is not None):
        return "сам ходит через мост (On-Bridge)"
    cb = chain_bridge_of(n)
    if cb:
        return f"сам едет по цепочке {cb.get('name') or cb.get('chain')}"
    return ""


def onbridge_sources(data: Optional[dict], chain: dict, nodes=()) -> list[str]:
    """Every bridge the source of hop 1 offers, BEFORE "pool_exclude" (for the windows: a tick per bridge): the
    group 🌉 Bridge without the node itself, or the union of the favorites sets without the proxies that cannot be
    a bridge (bridge_unfit)."""
    first = (chain.get("hops") or [{}])[0]
    own = str(chain.get("node") or "")
    if bridge_source(first) != BRIDGE_SRC_SETS:
        return [s for s in bridge_sids(nodes) if s != own] if nodes else \
            [s for s in _clean_pool(first.get("pool")) + _clean_pool(first.get("pool_exclude")) if s != own]
    union = set_union(data, hop_sets(first), nodes)
    if nodes:
        return [s for s in union if not bridge_unfit(_node(nodes, s), own, data)]
    return [s for s in union if s != own]


def onbridge_pool(data: Optional[dict], chain: dict, nodes=()) -> list[str]:
    """The bridge pool of hop 1 of the service chain now: the group 🌉 Bridge (effective_pool) or the union of its
    favorites sets (set_union, any proxy type; without the node itself, proxies that are On-Bridge themselves or
    ride a chain), "pref" first, minus "pool_exclude". Without NODE_LIST the user sets are taken as they are."""
    first = (chain.get("hops") or [{}])[0]
    own = str(chain.get("node") or "")
    if bridge_source(first) != BRIDGE_SRC_SETS:
        return effective_pool(first, nodes, own)
    union = onbridge_sources(data, chain, nodes)
    pref = str(first.get("pref") or "")
    if pref in union:
        union.remove(pref)
        union.insert(0, pref)
    excl = set(_clean_pool(first.get("pool_exclude")))
    return [s for s in union if s not in excl]


def _bridge_ref(first: dict, pool: list, nodes=()) -> str:
    """The bridge that takes hop 1 after an edit: the current one while it is in the pool, else `pref`, else the
    first running pool proxy, else the first of the pool (the Watcher then keeps the live one with the lowest ping)."""
    ref = str(first.get("ref") or "")
    if ref in pool:
        return ref
    pref = str(first.get("pref") or "")
    if pref in pool:
        return pref
    running = [s for s in pool if (_node(nodes, s) or {}).get("running")]
    return (running or pool or [ref])[0]


def _sync_bridge_sets(data: dict, chain: dict, nodes=()) -> bool:
    """sync_sets for hop 1 of a service chain: unknown sets leave "sets" (none left - the hop stays on favorites
    with an empty pool: the node is without a bridge, SETS_GONE); favorites bridges get their pool computed
    (onbridge_pool) into "pool". True - changed."""
    first = chain["hops"][0]
    changed = False
    if first.get("bridge_src") == BRIDGE_SRC_SETS:
        ids = hop_sets(first)
        keep = [x for x in ids if find_set(data, x) is not None]
        if keep != ids or (keep and (first.get("sets") != keep or first.get("set") != keep[0])):
            _store_sets(first, keep)
            changed = True
        if not keep:
            if first.get("pool"):
                first["pool"] = []
                changed = True
            return changed
    elif "sets" in first or "set" in first:
        _store_sets(first, [])                  # sets count on the bridge only with "bridge_src": "sets"
        changed = True
    if bridge_source(first) != BRIDGE_SRC_SETS:
        return changed
    if any(x.startswith(BUILTIN_SET) for x in hop_sets(first)) and not nodes:
        return changed
    pool = onbridge_pool(data, chain, nodes)
    if pool != first.get("pool"):
        first["pool"] = pool
        changed = True
    return changed


def _service_first(data: dict, node_sid: str) -> tuple[dict, dict]:
    chain = onbridge_chain(data, node_sid)
    if chain is None:
        raise KeyError(node_sid)
    return chain, chain["hops"][0]


def _apply_bridges(data: dict, chain: dict, nodes=(), empty: str = LAST_SOURCE) -> list[str]:
    """Recompute the pool of hop 1 and its bridge after an edit; ValueError(`empty`) - the pool would be empty
    (checked with NODE_LIST, or for favorites without built-in sets - the membership is known then)."""
    first = chain["hops"][0]
    pool = onbridge_pool(data, chain, nodes)
    sure = bool(nodes) or (bridge_source(first) == BRIDGE_SRC_SETS
                           and not any(x.startswith(BUILTIN_SET) for x in hop_sets(first)))
    if not pool and sure:
        raise ValueError(empty)
    first["pool"] = pool
    if pool:
        held = bridge_holders(data, chain, nodes=nodes) if data is not None else None
        free = [s for s in pool if not bridge_taken(data, chain, s, nodes, held)]     # favorites bridges are never shared
        first["ref"] = _bridge_ref(first, free or pool, nodes)
    return pool


def set_onbridge_source(data: dict, node_sid: str, source: str, set_ids: Optional[Iterable[str]] = None,
                        nodes=()) -> dict:
    """Switch where the bridge of the node's service chain comes from: BRIDGE_SRC_GROUP - the group 🌉 Bridge,
    BRIDGE_SRC_SETS - the union of the favorites `set_ids` (None - the sets it has). The current bridge stays
    while it is in the new pool. ValueError: an unknown source / set, no set chosen, an empty pool (nothing is
    changed then). KeyError - the node has no service chain. Returns hop 1."""
    chain, first = _service_first(data, node_sid)
    if source not in (BRIDGE_SRC_GROUP, BRIDGE_SRC_SETS):
        raise ValueError("неизвестный источник мостов")
    before = copy.deepcopy(first)
    try:
        if source == BRIDGE_SRC_GROUP:
            first.pop("bridge_src", None)
            _store_sets(first, [])
            _apply_bridges(data, chain, nodes, NO_BRIDGES)
        else:
            ids = _clean_set_ids(hop_sets(first) if set_ids is None else set_ids)
            if not ids:
                raise ValueError(NO_SETS_CHOSEN)
            why = sets_problem(chain, 0, ids, data, nodes)
            if why:
                raise ValueError(why)
            _store_sets(first, ids)
            first["bridge_src"] = BRIDGE_SRC_SETS
            first.pop("type", None)             # any proxy type may be the bridge (no type filter on the pool)
            _apply_bridges(data, chain, nodes, NO_SET_BRIDGES)
    except ValueError:
        first.clear()
        first.update(before)
        raise
    first["auto"] = True
    return first


def add_onbridge_sets(data: dict, node_sid: str, set_ids: Iterable[str], nodes=()) -> dict:
    """Add favorites sets to the bridge pool (the hop switches to favorites bridges when it was on the group)."""
    _chain, first = _service_first(data, node_sid)
    have = hop_sets(first) if bridge_source(first) == BRIDGE_SRC_SETS else []
    return set_onbridge_source(data, node_sid, BRIDGE_SRC_SETS, have + _clean_set_ids(set_ids), nodes)


def remove_onbridge_set(data: dict, node_sid: str, set_id: str, nodes=()) -> dict:
    """Remove one favorites set from the bridge pool. The last set, or a pool that would be empty, is refused:
    ValueError(LAST_SET / LAST_SOURCE)."""
    _chain, first = _service_first(data, node_sid)
    ids = hop_sets(first) if bridge_source(first) == BRIDGE_SRC_SETS else []
    if set_id not in ids:
        raise ValueError("этого набора нет в пуле мостов")
    left = [x for x in ids if x != set_id]
    if not left:
        raise ValueError(LAST_SET)
    try:
        return set_onbridge_source(data, node_sid, BRIDGE_SRC_SETS, left, nodes)
    except ValueError as err:
        if str(err) == NO_SET_BRIDGES:
            raise ValueError(LAST_SOURCE) from None
        raise


def exclude_onbridge_bridge(data: dict, node_sid: str, bridge: str, on: bool = True, nodes=()) -> dict:
    """Leave one bridge out of the pool (on) or take it back (off). An excluded preferred bridge stops being
    preferred; an excluded current bridge gives way at once (_bridge_ref: a running one of the pool first). The
    last bridge of the pool cannot be left out: ValueError(LAST_BRIDGE). Returns hop 1."""
    chain, first = _service_first(data, node_sid)
    bridge = str(bridge or "").strip()
    if not bridge:
        raise ValueError("нет моста")
    before = copy.deepcopy(first)
    excl = _clean_pool(first.get("pool_exclude"))
    if on:
        if bridge not in excl:
            excl.append(bridge)
        if first.get("pref") == bridge:
            first["pref"] = ""
    else:
        excl = [s for s in excl if s != bridge]
    first["pool_exclude"] = excl
    try:
        _apply_bridges(data, chain, nodes, LAST_BRIDGE)
    except ValueError:
        first.clear()
        first.update(before)
        raise
    return first


def drop_current_bridge(data: dict, node_sid: str, nodes=()) -> tuple[str, str]:
    """"Удалить текущий мост": the bridge hop 1 rides now leaves the pool (pool_exclude) and the next one takes its
    place at once (the Watcher then keeps the live one with the lowest ping). (old sid, new sid); ValueError - it
    is the last bridge of the pool."""
    _chain, first = _service_first(data, node_sid)
    old = str(first.get("ref") or "")
    first = exclude_onbridge_bridge(data, node_sid, old, True, nodes)
    return old, str(first.get("ref") or "")


# ── exclusive favorites bridges (decision of the user 10.11.2026) ──
def favorites_bridge(chain: Optional[dict]) -> bool:
    """Hop 1 is auto-picked from favorites sets: a service chain with "bridge_src": "sets", or an ordinary chain
    whose auto hop 1 takes its range from favorites. Such a hop never takes a proxy that is already the bridge
    (hop 1) of another chain or of a failover unit (bridge_holders)."""
    hops = (chain or {}).get("hops") or []
    if not hops or not hop_auto(hops[0]):
        return False
    first = hops[0]
    if first.get("pool_source") == POOL_BRIDGE:
        return bridge_source(first) == BRIDGE_SRC_SETS
    return bool(hop_sets(first))


def _unit_refs(chain: dict) -> list[tuple[str, str]]:
    """[(unit id or "", bridge sid)] of the chain: the main hop 1 and every failover sub-chain (15.8 C)."""
    hops = chain.get("hops") or []
    first = hops[0] if hops else {}
    out = []
    if first.get("kind") == "proxy" and first.get("ref") and not is_carrier_hop(first):
        out.append(("", str(first["ref"])))
    for s in chain.get("subs") or [] if isinstance(chain.get("subs"), list) else []:
        if isinstance(s, dict) and s.get("ref") and not is_carrier_ref(s.get("ref")):
            out.append((str(s.get("id") or ""), str(s["ref"])))
    return out


def _outranks(data: dict, holder: dict, chain: dict) -> bool:
    """The holder chain keeps a shared bridge against `chain`: Main (System TUN) always outranks Reserve and a Reserve
    chain never outranks Main; otherwise a holder not bound by the rule (its hop 1 is not auto from favorites) always,
    else the one earlier in "chains"."""
    if is_system_tun(chain) and is_reserve_chain(holder):
        return False
    if is_system_tun(holder) and is_reserve_chain(chain):
        return True
    if not favorites_bridge(holder):
        return True
    ids = [str(c.get("id") or "") for c in (data or {}).get("chains", [])]
    a, b = str(holder.get("id") or ""), str((chain or {}).get("id") or "")
    return (ids.index(a) if a in ids else 10 ** 6) < (ids.index(b) if b in ids else 10 ** 6)


def bridge_holders(data: Optional[dict], chain: Optional[dict], nodes=(),
                   shared_vless: Optional[bool] = None) -> dict[str, tuple[str, bool]]:
    """{bridge sid: (who holds it, outranks this chain)} - the hop 1 bridges of every OTHER chain and of its
    failover units. A favorites hop 1 (favorites_bridge) does not pick such a bridge; its current bridge yields
    only to a holder that outranks it (_outranks: no ping-pong of two chains on one bridge).
    Reserve chains NEVER block Main (System TUN) chains: when `is_system_tun(chain)`, Reserve holders are skipped.
    When Main/Reserve shared VLESS is enabled and `nodes` is given, VLESS bridges held by another Main/Reserve
    chain are not treated as exclusive holders for a Main/Reserve `chain`."""
    out: dict[str, tuple[str, bool]] = {}
    me = str((chain or {}).get("id") or "")
    caller_main = is_system_tun(chain)
    allow_shared = (bool(nodes) and is_main_or_reserve(chain)
                    and (main_reserve_shared_vless_enabled() if shared_vless is None else bool(shared_vless)))
    for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
        if not isinstance(c, dict) or str(c.get("id") or "") == me or rides_node_socket(c):
            continue
        if caller_main and is_reserve_chain(c):
            continue
        peer_shared = allow_shared and is_main_or_reserve(c)
        name = str(c.get("name") or c.get("id") or "")
        rank_main = _outranks(data, c, chain or {})
        sub_hops = {str(s.get("id") or ""): s.get("hop") for s in c.get("subs") or []
                    if isinstance(s, dict) and isinstance(s.get("hop"), dict)} \
            if isinstance(c.get("subs"), list) else {}
        for uid, sid in _unit_refs(c):
            if peer_shared and is_vless_node(nodes, sid):
                continue
            # a sub-chain with its own hop 1 (10.11.2026): bound by the rule by ITS hop (preserve Main/Reserve role)
            if uid in sub_hops:
                sub_holder = {"id": c.get("id"), "hops": [sub_hops[uid]]}
                if c.get("service"):
                    sub_holder["service"] = c["service"]
                if c.get(RESERVE_NODE_KEY):
                    sub_holder[RESERVE_NODE_KEY] = c[RESERVE_NODE_KEY]
                rank = _outranks(data, sub_holder, chain or {})
            else:
                rank = rank_main
            who = f"{name} ({uid})" if uid else name
            if sid not in out or (rank and not out[sid][1]):
                out[sid] = (who, rank)
        # parallel bridges of hop 1 ("Резервный узел", 18.11.2026): never picked by another chain; a chain that has
        # one of them now keeps it (rank False: no ping-pong)
        for sid in hop_parallel_nodes((c.get("hops") or [{}])[0]):
            if peer_shared and is_vless_node(nodes, sid):
                continue
            if sid not in out:
                out[sid] = (f"{name} (∥ bridge1)", False)
        for uid, sh in sub_hops.items():                # every sub-chain's own reserve list (18.11.2026)
            for sid in hop_parallel_nodes(sh):
                if peer_shared and is_vless_node(nodes, sid):
                    continue
                if sid not in out:
                    out[sid] = (f"{name} ({uid} ∥ bridge1)", False)
    return out


def rides_node_socket(chain: Optional[dict]) -> bool:
    """The last hop of the chain is a node through its own socket (hop_socket, e.g. chain-25 "Ktalk · WorkProxy" ->
    :1030): the chain port goes straight to that socket (chain_runtime: chain-in -> hop N), hop 1 carries none of
    its traffic - such a chain holds no favorites bridge (bridge_holders, 17.11.2026)."""
    hops = (chain or {}).get("hops") or []
    return len(hops) >= 2 and hop_socket(hops[-1])


def exit_route(data: Optional[dict], chain: Optional[dict], nodes=()) -> Optional[dict]:
    """The chain that carries the exit node of `chain` when that exit is the node's own socket (18.11.2026, chain-29
    "Discord · USA_SOCKS-1" - the clone of the On-Bridge chain-19 "On-Bridge · USA_SOCKS-1"): the last hop is a socket
    hop (rides_node_socket - the chain port goes straight to :1306, its hop 1 carries none of its traffic) and that
    node is the NODE HOP of another chain (its service On-Bridge chain, or NODE chain_bridge): the node reaches its
    server through that chain's front, so "Главный ∥ мост" of `chain` runs there (main node ∥ bridge up to the exit
    node). None - no such chain (the exit is dialled, or the node rides nothing). The main node is never a route."""
    if not rides_node_socket(chain):
        return None
    hops = (chain or {}).get("hops") or []
    sid = str(hops[-1].get("ref") or "")
    own = str((chain or {}).get("id") or "")
    if not sid:
        return None

    def ok(c: Optional[dict]) -> bool:
        if not c or c.get("id") == own or is_system_tun(c):
            return False
        i = node_index(c)
        return bool(i) and str(((c.get("hops") or [])[i]).get("ref") or "") == sid

    cb = chain_bridge_of(_node(nodes, sid)) if nodes else None
    if cb:
        c = find(data or {}, str(cb.get("chain") or ""))
        if ok(c):
            return c
    found = [c for c in (data or {}).get("chains", []) if ok(c)]
    found.sort(key=lambda c: not is_service(c))          # the node's own service On-Bridge chain first
    return found[0] if found else None


def has_exit_node(data: Optional[dict], chain: Optional[dict], nodes=()) -> bool:
    """The chain has an exit node for "Главный ∥ мост" (the main node ∥ the bridge up to that node's server): its own
    node hop (node_index), or its exit is the socket of a node that rides another chain (exit_route)."""
    return bool(node_index(chain or {})) or exit_route(data, chain, nodes) is not None


def shares_bridges(chain: Optional[dict], nodes=()) -> bool:
    """The service On-Bridge chain of the Work_Proxy WireGuard node (NODE "work_proxy", :1030 - one WG session, the
    user's work network): its hop 1 takes any live bridge of its pool, also one another chain holds (17.11.2026:
    "pool silent 0/N" while every live favorites bridge was held by other chains kept the work network down)."""
    if not is_service(chain):
        return False
    node = _node(nodes, str((chain or {}).get("node") or ""))
    return bool((node or {}).get("work_proxy")) and str((node or {}).get("proto") or "") == "wireguard"


def bridge_taken(data: Optional[dict], chain: Optional[dict], sid: str, nodes=(), holders: Optional[dict] = None) -> str:
    """Why the favorites hop 1 of `chain` cannot take bridge `sid` ("" - it can): another chain or unit holds it.
    A bridge the chain (hop 1 or one of its failover units) has now is refused only by a holder that outranks
    the chain. A chain that shares bridges (shares_bridges: On-Bridge of a WireGuard node, `nodes` given) - never.
    `holders` - bridge_holders(data, chain, nodes=nodes) computed once by a caller asking about many bridges (19.11.2026, CPU)."""
    if (data is None or is_carrier_ref(sid) or is_bridgeless_onbridge(chain)
            or not favorites_bridge(chain) or shares_bridges(chain, nodes)):
        return ""
    got = (holders if holders is not None else bridge_holders(data, chain, nodes=nodes)).get(str(sid or ""))
    if got is None:
        return ""
    if not got[1] and str(sid) in {s for _u, s in _unit_refs(chain or {})}:
        return ""
    return f"{BRIDGE_TAKEN}: {got[0]}"


NODE_HOP_TAKEN = "узел уже занят цепочкой"


def _node_hop_outranks(data: dict, holder: dict, chain: dict) -> bool:
    """Does `holder` keep a shared node hop against `chain`? Main always outranks Reserve and Reserve never outranks
    Main; otherwise a locked/manual node hop outranks an auto one, else the chain earlier in `data["chains"]`."""
    if is_system_tun(chain) and is_reserve_chain(holder):
        return False
    if is_system_tun(holder) and is_reserve_chain(chain):
        return True
    hni = node_index(holder)
    cni = node_index(chain)
    h_hop = (holder.get("hops") or [])[hni] if hni else {}
    c_hop = (chain.get("hops") or [])[cni] if cni else {}
    h_auto = _picks_itself(h_hop) and not _is_service_exit(holder, hni)
    c_auto = _picks_itself(c_hop) and not _is_service_exit(chain, cni)
    if not h_auto and c_auto:
        return True
    if h_auto and not c_auto:
        return False
    ids = [str(c.get("id") or "") for c in (data or {}).get("chains", [])]
    a, b = str(holder.get("id") or ""), str((chain or {}).get("id") or "")
    return (ids.index(a) if a in ids else 10 ** 6) < (ids.index(b) if b in ids else 10 ** 6)


def node_hop_holders(data: Optional[dict], chain: Optional[dict], held: Iterable[str] = (),
                     ignore_reserve: bool = False) -> dict[str, tuple[str, bool]]:
    """{sid: (who holds it, outranks this chain)} - the node hop (exit_node / node_hop) of every OTHER active chain
    in `data`. Skips `held` chains and disabled Main 2. When `ignore_reserve=True` and caller is Main, Reserve
    holders are skipped (pass-2 preemption when no completely free node exists)."""
    out: dict[str, tuple[str, bool]] = {}
    if not isinstance(data, dict):
        return out
    me = str((chain or {}).get("id") or "")
    held_s = {str(x) for x in (held or ()) if x}
    caller_main = is_system_tun(chain)
    for c in data.get("chains", []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        if not cid or cid == me or cid in held_s:
            continue
        if main_slot(c) == 2 and not main2_enabled():
            continue
        if ignore_reserve and caller_main and is_reserve_chain(c):
            continue
        ni = node_index(c)
        if not ni:
            continue
        h = (c.get("hops") or [])[ni]
        if h.get("kind") != "proxy":
            continue
        sid = str(h.get("ref") or "")
        if not sid or is_carrier_ref(sid):
            continue
        name = str(c.get("name") or cid)
        rank = _node_hop_outranks(data, c, chain or {})
        if sid not in out or (rank and not out[sid][1]):
            out[sid] = (name, rank)
    return out


def node_hop_taken(data: Optional[dict], chain: Optional[dict], sid: str, holders: Optional[dict] = None,
                   held: Iterable[str] = (), ignore_reserve: bool = False) -> str:
    """Why the node hop of `chain` cannot take proxy `sid` ("" - it can): another chain holds it as its node hop.
    The proxy `chain` currently has at its own node hop yields only to a holder that outranks `chain` (no ping-pong)."""
    if data is None or not sid or is_carrier_ref(sid):
        return ""
    ni = node_index(chain or {})
    if not ni:
        return ""
    got = (holders if holders is not None
           else node_hop_holders(data, chain, held=held, ignore_reserve=ignore_reserve)).get(str(sid))
    if got is None:
        return ""
    cur = str(((chain or {}).get("hops") or [])[ni].get("ref") or "")
    if not got[1] and str(sid) == cur:
        return ""
    return f"{NODE_HOP_TAKEN} {got[0]}"


# ── ports ──
def http_port(port: int) -> int:
    return int(port) + HTTP_OFFSET


def _port_free(port: int) -> bool:
    for p in (port, http_port(port)):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind(("127.0.0.1", p))
        except OSError:
            return False
    return True


def ports(data: dict) -> dict[str, int]:
    """chain id -> its port (only the chains that have one)."""
    return {c["id"]: c["port"] for c in (data or {}).get("chains", []) if c.get("port")}


def allocate_port(data: dict, cid: str, node_ports=(), is_free: Optional[Callable[[int], bool]] = None) -> int:
    """The chain's port: the stored one while no other chain / node has it; else the first port of CHAIN_PORTS not
    used by another chain, not a node port and free right now (SOCKS and HTTP). Stored in the chain."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    is_free = is_free or _port_free
    nodes: set[int] = set()
    for p in node_ports or ():
        p = _node_port(p) if isinstance(p, dict) else _int(p)
        if p:
            nodes.add(p)
    others = {c.get("port") for c in data.get("chains", []) if c is not chain and c.get("port")}
    import chains_failover
    others |= chains_failover.unit_ports(data, "port")       # the internal ports of failover sub-chains (15.8 C)
    current = _int(chain.get("port"))
    if is_system_tun(chain):                # the main node: always the port of the setting system_tun.port / port2
        if main_slot(chain) == 2:
            try:
                port = system_tun_port(slot=2)
            except TypeError:
                port = int(_system_tun_setting()["port2"])
        else:
            port = system_tun_port()
        if port in others or port in nodes:
            raise RuntimeError(f"порт главного узла :{port} занят другой цепочкой / прокси - смените его в настройках")
        chain["port"] = port
        return port
    others |= reserved_ports()              # the socket of the main node (whether the option is on or not)
    if current in CHAIN_PORTS and current not in others and current not in nodes:
        return current
    for p in CHAIN_PORTS:
        if p not in others and p not in nodes and is_free(p):
            chain["port"] = p
            return p
    raise RuntimeError("нет свободного порта для цепочки (1900-1999)")


def _bind_free(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", int(port)))
        return True
    except OSError:
        return False


def allocate_bridge_port(data: dict, cid: str, is_free: Optional[Callable[[int], bool]] = None) -> int:
    """The bridge port of a chain in exit-node mode: the stored one while no other chain has it; else the first
    port of BRIDGE_PORTS not used by another chain and free right now. Stored in the chain (stable: the exit node
    is set to it on the host)."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    is_free = is_free or _bind_free
    others = {c.get("bridge_port") for c in data.get("chains", []) if c is not chain and c.get("bridge_port")}
    import chains_failover
    others |= chains_failover.unit_ports(data, "bridge_port")   # the units' internal bridge ports (15.8 C)
    others |= reserved_ports()              # the socket of the main node
    current = _int(chain.get("bridge_port"))
    if current in BRIDGE_PORTS and current not in others:
        return current
    for p in BRIDGE_PORTS:
        if p not in others and is_free(p):
            chain["bridge_port"] = p
            return p
    raise RuntimeError("нет свободного порта моста для цепочки (2000-2099)")


# ── the main node: the chain of the System TUN (build/system_tun_brief.md, decision of the user 16.11.2026) ──
def _system_tun_setting(get: Optional[Callable[..., Any]] = None) -> dict:
    import settings_manager
    if get is None:
        return settings_manager.get_system_tun()
    return settings_manager.normalize_system_tun(get(settings_manager.SYSTEM_TUN_KEY, None))


def _norm_system_tun_setting(setting: Optional[dict], get: Optional[Callable[..., Any]] = None) -> dict:
    if setting is None:
        return _system_tun_setting(get)
    try:
        import settings_manager
        return settings_manager.normalize_system_tun(setting)
    except Exception:
        return dict(setting) if isinstance(setting, dict) else {}


def system_tun_mode(slot: int = 1, get: Optional[Callable[..., Any]] = None) -> str:
    """Configured mode for Main Node `slot` (1 or 2): manual | triple_awg | triple_vless_awg | triple_awg_awg | dual_awg_dual_awg."""
    try:
        st = _system_tun_setting(get)
        return _norm_managed_mode(st.get("mode2" if slot == 2 else "mode"), DEFAULT_MAIN_MODE)
    except Exception:
        return DEFAULT_MAIN_MODE


def system_tun_mode_sets(slot: int = 1, get: Optional[Callable[..., Any]] = None) -> tuple[list[str], list[str]]:
    """(entry_sets, exit_sets) configured for Main Node `slot` (1 or 2)."""
    try:
        st = _system_tun_setting(get)
        ek = "entry_sets2" if slot == 2 else "entry_sets"
        xk = "exit_sets2" if slot == 2 else "exit_sets"
        return _clean_pool(st.get(ek)), _clean_pool(st.get(xk))
    except Exception:
        return [], []


def system_tun_on(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "system_tun" "enabled" (off by default; False when the settings cannot be read)."""
    try:
        return bool(_system_tun_setting(get)["enabled"])
    except Exception:
        return False


def main2_enabled(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "system_tun" "main2_enabled" (False by default and when settings cannot be read)."""
    try:
        return bool(_system_tun_setting(get)["main2_enabled"])
    except Exception:
        return False


def tun_main_slot(get: Optional[Callable[..., Any]] = None) -> int:
    """Which Main Node slot (1 or 2) drives the system TUN adapter."""
    try:
        st = _system_tun_setting(get)
        return 2 if st["main2_enabled"] and st["tun_slot"] == 2 else 1
    except Exception:
        return 1


def chains_main_slot(get: Optional[Callable[..., Any]] = None) -> int:
    """Which Main Node slot (1 or 2) drives Chains ("Through Главный TUN" / parallel_main / @main)."""
    try:
        st = _system_tun_setting(get)
        return 2 if st["main2_enabled"] and st["chains_slot"] == 2 else 1
    except Exception:
        return 1


def system_tun_port(get: Optional[Callable[..., Any]] = None, slot: Optional[int] = None) -> int:
    """settings.json "system_tun" "port" (slot 1, default 1888) or "port2" (slot 2, default 1889)."""
    try:
        st = _system_tun_setting(get)
        return int(st["port2"] if slot == 2 else st["port"])
    except Exception:
        return 1889 if slot == 2 else 1888


def tun_main_port(get: Optional[Callable[..., Any]] = None) -> int:
    """SOCKS port of the Main Node currently selected to drive the system TUN adapter."""
    if tun_main_slot(get) == 2:
        try:
            return system_tun_port(get, slot=2)
        except TypeError:
            return int(_system_tun_setting(get)["port2"])
    return system_tun_port(get)


def chains_main_port(get: Optional[Callable[..., Any]] = None) -> int:
    """SOCKS port of the Main Node currently selected to drive Chains."""
    if chains_main_slot(get) == 2:
        try:
            return system_tun_port(get, slot=2)
        except TypeError:
            return int(_system_tun_setting(get)["port2"])
    return system_tun_port(get)


def reserved_ports(get: Optional[Callable[..., Any]] = None) -> set[int]:
    """The ports no other chain / unit / bridge port may take: the socket(s) of the main node(s) and HTTP port(s)."""
    p = system_tun_port(get)
    out = {p, http_port(p)}
    if main2_enabled(get):
        try:
            p2 = system_tun_port(get, slot=2)
        except TypeError:
            p2 = int(_system_tun_setting(get)["port2"])
        out.update({p2, http_port(p2)})
    return out


def main_slot(chain: Optional[dict]) -> int:
    """Return 1 for Main Node 1 (`system_tun`), 2 for Main Node 2 (`system_tun_2`), 0 otherwise."""
    svc = (chain or {}).get("service")
    if svc == SERVICE_SYSTEM_TUN:
        return 1
    if svc == SERVICE_SYSTEM_TUN_2:
        return 2
    return 0


def is_system_tun(chain: Optional[dict]) -> bool:
    """True for either Main Node chain (slot 1 `system_tun` or slot 2 `system_tun_2`)."""
    return main_slot(chain) in MAIN_SLOTS


def system_tun_chain(data: Optional[dict], slot: Optional[int] = None) -> Optional[dict]:
    """Return Main Node chain for `slot` (None or 1 -> slot 1; 2 -> slot 2)."""
    want = 2 if slot == 2 else 1
    return next((c for c in (data or {}).get("chains", []) if main_slot(c) == want), None)


def system_tun_chains(data: Optional[dict]) -> list[dict]:
    """All present Main Node chains ordered by slot (slot 1, then slot 2)."""
    out: list[dict] = []
    for slot in MAIN_SLOTS:
        c = system_tun_chain(data, slot=slot)
        if c is not None:
            out.append(c)
    return out


def tun_main_chain(data: Optional[dict], get: Optional[Callable[..., Any]] = None) -> Optional[dict]:
    """Main Node chain currently selected to drive the system TUN (falls back to slot 1 if slot 2 missing)."""
    if tun_main_slot(get) == 2:
        try:
            c2 = system_tun_chain(data, slot=2)
        except TypeError:
            c2 = None
        if c2 is not None:
            return c2
    return system_tun_chain(data)


def chains_main_chain(data: Optional[dict], get: Optional[Callable[..., Any]] = None) -> Optional[dict]:
    """Main Node chain currently selected to drive Chains (falls back to slot 1 if slot 2 missing)."""
    if chains_main_slot(get) == 2:
        try:
            c2 = system_tun_chain(data, slot=2)
        except TypeError:
            c2 = None
        if c2 is not None:
            return c2
    return system_tun_chain(data)


def system_tun_label(chain: Optional[dict], port: int = 0) -> str:
    """The mark of the main node in the lists: "Главный узел · TUN · :1888" (or slot 2)."""
    p = int(port or (chain or {}).get("port") or 0)
    title = SYSTEM_TUN_2_NAME if main_slot(chain) == 2 else SYSTEM_TUN_NAME
    return f"{title} · TUN" + (f" · :{p}" if p else "")


def _proto_sids(nodes, proto: str) -> list[str]:
    out: list[str] = []
    for n in nodes or ():
        sid = str(n.get("sid") or "") if isinstance(n, dict) else ""
        if sid and str(n.get("proto") or "") == proto and sid not in out:
            out.append(sid)
    return out


# ── the direct set of the main node: "Главный узел - прямые" (16.11.2026) ──
def direct_set(data: Optional[dict]) -> Optional[dict]:
    """The service favorites set of the main node (SERVICE_DIRECT_SET), None - not made yet."""
    return next((s for s in (data or {}).get("sets", []) or []
                 if isinstance(s, dict) and s.get("service") == SERVICE_DIRECT_SET), None)


def ensure_direct_set(data: dict) -> tuple[dict, bool]:
    """The direct set, made empty when missing (a user set of data["sets"]: shown and edited as any favorites
    set, type VLESS). A set of that name (VLESS) that lost its service mark (an older normalize dropped it) gets it
    back with auto = [] - every member a manual one - instead of a twin "... 2" (17.11.2026). Returns (the set,
    made)."""
    s = direct_set(data)
    if s is not None:
        if not isinstance(s.get("auto"), list):
            s["auto"] = []
        return s, False
    s = next((x for x in data.get("sets", []) or [] if isinstance(x, dict) and not x.get("service")
              and x.get("name") == DIRECT_SET_NAME and (x.get("types") or [x.get("type")]) == [DIRECT_SET_TYPE]),
             None)
    if s is not None:
        s["service"], s["auto"] = SERVICE_DIRECT_SET, []
        return s, True
    s = new_set(data, DIRECT_SET_NAME, DIRECT_SET_TYPE)
    s["service"], s["auto"] = SERVICE_DIRECT_SET, []
    return s, True


def direct_set_sids(data: Optional[dict], nodes=()) -> list[str]:
    """The members of the direct set in their order; with NODE_LIST - only the VLESS proxies the host knows."""
    s = direct_set(data)
    sids = _clean_pool((s or {}).get("proxies"))
    if nodes:
        sids = [x for x in sids if str((_node(nodes, x) or {}).get("proto") or "") == DIRECT_SET_TYPE]
    return sids


def direct_set_mode(data: Optional[dict], sid: str) -> str:
    """"auto" (added by the probe), "manual" (added by hand: a re-probe never removes it), "" - not a member."""
    s = direct_set(data) or {}
    if sid not in _clean_pool(s.get("proxies")):
        return ""
    return DIRECT_AUTO if sid in _clean_pool(s.get("auto")) else DIRECT_MANUAL


def direct_set_add(data: dict, sid: str, nodes=()) -> dict:
    """Add a proxy to the direct set BY HAND (an auto member becomes a manual one). ValueError: not a VLESS proxy of
    NODE_LIST (when `nodes` is given). Returns the set."""
    sid = str(sid or "").strip()
    if not sid:
        raise ValueError("нет узла")
    if nodes:
        node = _node(nodes, sid)
        if node is None:
            raise ValueError(f"нет узла {sid}")
        if str(node.get("proto") or "") != DIRECT_SET_TYPE:
            raise ValueError("в набор прямых добавляются только узлы VLESS")
    s, _made = ensure_direct_set(data)
    if sid not in s["proxies"]:
        s["proxies"] = _clean_pool(list(s["proxies"]) + [sid])
    s["auto"] = [x for x in _clean_pool(s.get("auto")) if x != sid]
    return s


def direct_set_remove(data: dict, sid: str) -> bool:
    """Take a proxy out of the direct set (a manual or an auto one; an auto one comes back with the next probe
    that finds it alive). False - it was not a member."""
    s = direct_set(data)
    sid = str(sid or "")
    if s is None or sid not in _clean_pool(s.get("proxies")):
        return False
    s["proxies"] = [x for x in _clean_pool(s.get("proxies")) if x != sid]
    s["auto"] = [x for x in _clean_pool(s.get("auto")) if x != sid]
    return True


def direct_probe_candidates(nodes) -> list[str]:
    """The proxies a direct probe asks: every VLESS proxy of NODE_LIST."""
    return _proto_sids(nodes, DIRECT_SET_TYPE)


def apply_direct_probe(data: dict, results: dict, nodes=()) -> dict:
    """Put the result of a direct probe ({sid: True | False}; a proxy that was not asked - no key) into the direct
    set: an alive proxy joins it as "auto"; an "auto" member that failed leaves; a manual member stays whatever the
    result; a member that is no longer a VLESS proxy of NODE_LIST leaves (with `nodes`). NOT ONE proxy alive (no
    network at all - not "these servers are cut") - nothing is removed. Returns {"added", "removed", "alive",
    "outage", "changed"}."""
    s, made = ensure_direct_set(data)
    known = set(_proto_sids(nodes, DIRECT_SET_TYPE)) if nodes else None
    res = {str(k): bool(v) for k, v in (results or {}).items() if known is None or str(k) in known}
    alive = [sid for sid, ok in res.items() if ok]
    outage = bool(res) and not alive
    proxies, auto = _clean_pool(s.get("proxies")), _clean_pool(s.get("auto"))
    added: list[str] = []
    removed: list[str] = []
    for sid in list(proxies):
        gone = known is not None and sid not in known
        if gone or (sid in auto and res.get(sid) is False and not outage):
            proxies.remove(sid)
            removed.append(sid)
    order = [x for x in _proto_sids(nodes, DIRECT_SET_TYPE) if x in res] if nodes else list(res)
    for sid in order:
        if res[sid] and sid not in proxies:
            proxies.append(sid)
            auto.append(sid)
            added.append(sid)
    auto = [x for x in auto if x in proxies]
    changed = made or proxies != _clean_pool(s.get("proxies")) or auto != _clean_pool(s.get("auto"))
    s["proxies"], s["auto"] = proxies, auto
    return {"added": added, "removed": removed, "alive": len(alive), "outage": outage, "changed": bool(changed)}


def _extract_host(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if "://" in s:
        try:
            h = urllib.parse.urlsplit(s).hostname
            if h:
                return h.strip().lower()
        except Exception:
            pass
    if s.startswith("["):
        end = s.find("]")
        if end > 1:
            return s[1:end].strip().lower()
    if s.count(":") == 1:
        host, port = s.rsplit(":", 1)
        if port.isdigit():
            s = host
    return s.strip().lower()


def _node_host(node: Any) -> str:
    """Extract lowercase host/IP (without port) from `node` (`host`, `server`, or `url`), falling back to
    `server_key` (the NODE_LIST server hash when raw host/url is omitted), else ''."""
    if not isinstance(node, dict):
        return ""
    for key in ("host", "server", "url"):
        val = node.get(key)
        if isinstance(val, str) and val.strip():
            h = _extract_host(val)
            if h:
                return h
    sk = node.get("server_key")
    if isinstance(sk, str) and sk.strip():
        h = _extract_host(sk) if "://" in sk else sk.strip().lower()
        if h:
            return h
    return ""


def _pick_distinct_sids(
    candidates: Iterable[str],
    count: int,
    nodes=(),
    *,
    exclude_sids: Iterable[str] = (),
    exclude_hosts: Iterable[str] = (),
    keep: Iterable[str] = (),
) -> list[str]:
    """Pick up to `count` proxy sids from `candidates`:
    - preserves valid `keep` first (avoiding churn on a live chain), then `running=True` + `healthy=True`,
      then other `running=True` (unknown health before explicitly `healthy=False`), then stopped;
    - Pass 1 prefers distinct hosts (excluding `exclude_hosts`);
    - Pass 2 fills remaining slots with distinct sids when there are fewer distinct hosts (preferring non-excluded
      hosts first), gracefully degrading when fewer than `count` candidates exist."""
    if count <= 0:
        return []
    excl_sids = {str(s).strip() for s in (exclude_sids or ()) if str(s or "").strip()}
    excl_hosts = {str(h).strip().lower() for h in (exclude_hosts or ()) if str(h or "").strip()}
    ordered = [s for s in _clean_pool(list(candidates or ())) if s not in excl_sids]
    if not ordered:
        return []
    cand_set = set(ordered)
    keep_list = [s for s in _clean_pool(list(keep or ())) if s in cand_set]
    keep_set = set(keep_list)
    rest = [s for s in ordered if s not in keep_set]

    def _node_rank(sid: str) -> int:
        n = _node(nodes, sid) or {}
        if not n.get("running"):
            return 3
        h = n.get("healthy")
        if h is True:
            return 0
        if h is False:
            return 2
        return 1

    priority = keep_list + sorted(rest, key=_node_rank)

    picked: list[str] = []
    picked_set: set[str] = set()
    used_hosts: set[str] = set(excl_hosts)

    for sid in priority:
        if len(picked) >= count:
            break
        host = _node_host(_node(nodes, sid))
        if host and host in used_hosts:
            continue
        picked.append(sid)
        picked_set.add(sid)
        if host:
            used_hosts.add(host)

    if len(picked) < count:
        for sid in priority:
            if len(picked) >= count:
                break
            if sid in picked_set:
                continue
            host = _node_host(_node(nodes, sid))
            if host and host in excl_hosts:
                continue
            picked.append(sid)
            picked_set.add(sid)

    if len(picked) < count:
        for sid in priority:
            if len(picked) >= count:
                break
            if sid in picked_set:
                continue
            picked.append(sid)
            picked_set.add(sid)

    return picked


def _valid_mode_sets(data: Optional[dict], set_ids: Iterable[str], proto: str) -> list[str]:
    out: list[str] = []
    for sid in _clean_set_ids(set_ids):
        if not _set_ref_ok(sid):
            continue
        st = find_set(data, sid)
        if st is None:
            continue
        if proto in _clean_types(st) and sid not in out:
            out.append(sid)
    return out


def _has_existing_mode_sets(data: Optional[dict], set_ids: Iterable[str]) -> bool:
    """True when at least one id in `set_ids` resolves to an existing user or built-in set."""
    for sid in _clean_set_ids(set_ids):
        if _set_ref_ok(sid) and find_set(data, sid) is not None:
            return True
    return False


def _mode_sets_incompatible(data: Optional[dict], set_ids: Iterable[str], proto: str) -> bool:
    """True when `set_ids` is non-empty and contains existing set(s), yet NONE of them supports `proto`."""
    req = _clean_set_ids(set_ids)
    if not req:
        return False
    if _valid_mode_sets(data, req, proto):
        return False
    return _has_existing_mode_sets(data, req)


def _mode_candidates(
    data: Optional[dict],
    nodes,
    proto: str,
    set_ids: Iterable[str] = (),
    *,
    prefer_direct: bool = False,
) -> tuple[list[str], list[str]]:
    """Return `(candidates, valid_sets)` for a managed mode hop of protocol `proto`.
    When `set_ids` contains existing set(s) yet none supports `proto` (e.g. a saved VLESS-only set after switching
    to an AWG-entry mode), falls back to protocol default candidates instead of returning empty.
    Explicit compatible-proto sets with 0 matching nodes or entirely deleted/missing sets still return `([], ...)`."""
    req_sets = _clean_set_ids(set_ids)
    known = {str(n.get("sid") or "") for n in (nodes or ()) if isinstance(n, dict) and n.get("sid")} if nodes else None
    if req_sets:
        valid = _valid_mode_sets(data, req_sets, proto)
        if valid:
            union = set_union(data, valid, nodes, types=[proto])
            if known is not None:
                union = [s for s in union if s in known]
            return _clean_pool(union), valid
        if not _has_existing_mode_sets(data, req_sets):
            return [], []
        # Protocol-incompatible saved sets: fall back to protocol defaults instead of returning empty.
    all_proto = _proto_sids(nodes, proto)
    if prefer_direct and proto == DIRECT_SET_TYPE:
        ds = direct_set_sids(data, nodes)
        extra = [s for s in all_proto if s not in set(ds)]
        return _clean_pool(ds + extra), []
    return all_proto, []


def _mode_missing_reason(mode: str, en_cands: list[str], ex_cands: list[str],
                         entry_sets: Iterable[str] = (), exit_sets: Iterable[str] = ()) -> str:
    label = _MAIN_MODE_LABELS.get(mode, mode)
    has_en_sets = bool(_clean_set_ids(entry_sets))
    has_ex_sets = bool(_clean_set_ids(exit_sets))
    if mode == MAIN_MODE_DUAL_AWG:
        return f"Для режима {label} нужен минимум 1 узел AWG" + (" в выбранных наборах входа" if has_en_sets else "")
    if mode == MAIN_MODE_TRIPLE_VLESS_PLUS_AWG:
        if has_en_sets or has_ex_sets:
            return f"Для режима {label} нужен минимум 1 узел VLESS или AWG в выбранных наборах"
        return f"Для режима {label} нужен минимум 1 узел VLESS или AWG"
    if mode == MAIN_MODE_TRIPLE_VLESS_AWG:
        if not en_cands and not ex_cands:
            return f"Для режима {label} нужен минимум 1 узел VLESS и 1 узел AWG"
        if not en_cands:
            return f"Для режима {label} нужен минимум 1 узел VLESS" + (" в выбранных наборах входа" if has_en_sets else "")
        return f"Для режима {label} нужен минимум 1 узел AWG" + (" в выбранных наборах выхода" if has_ex_sets else "")
    if has_en_sets or has_ex_sets:
        if not en_cands:
            return f"Для режима {label} нужен минимум 1 узел AWG в выбранных наборах входа"
        if not ex_cands:
            return f"Для режима {label} нужен минимум 1 узел AWG в выбранных наборах выхода"
        return f"Для режима {label} нужно минимум 2 разных узла AWG (вход и выход)"
    return f"Для режима {label} нужно минимум 2 узла AWG (вход и выход)"


def _mode_achievable_counts(
    en_cands: list[str],
    ex_cands: list[str],
    en_slots: int,
    ex_slots: int,
    *,
    extra_en_slots: int = 0,
) -> tuple[bool, int, int]:
    en_set = set(en_cands)
    if ex_slots <= 0 and extra_en_slots > 0:
        ex_set = set(ex_cands) - en_set
        got_en = min(en_slots, len(en_set))
        got_extra = min(extra_en_slots, len(ex_set))
        return (got_en >= 1 or got_extra >= 1), got_en, got_extra
    if ex_slots <= 0:
        got_en = min(en_slots, len(en_set))
        return (got_en >= 1), got_en, 0
    ex_set = set(ex_cands)
    total_union = len(en_set | ex_set)
    if not en_set or not ex_set or total_union < 2:
        return False, 0, 0
    en_only = len(en_set - ex_set)
    ex_only = len(ex_set - en_set)
    shared_n = len(en_set & ex_set)
    if total_union >= en_slots + ex_slots:
        need_sh = max(0, ex_slots - ex_only)
    else:
        need_sh = max(0, 1 - ex_only)
    got_en = min(en_slots, en_only + max(0, shared_n - need_sh))
    got_ex = min(ex_slots, total_union - got_en, len(ex_set))
    return (got_en >= 1 and got_ex >= 1), got_en, got_ex


def _collect_peer_sids_hosts(
    chains: Iterable[Optional[dict]], nodes=(),
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """Collect (entry_sids, entry_hosts, exit_sids, exit_hosts) across hop 0 & hop 1 (ref + parallel) of peer chains
    so Main Node 2 / Reserve 1 / Reserve 2 prefer independent servers when available."""
    en_sids: list[str] = []
    en_hosts: list[str] = []
    ex_sids: list[str] = []
    ex_hosts: list[str] = []
    for c in chains:
        if not isinstance(c, dict):
            continue
        hops = c.get("hops") or []
        if len(hops) >= 1 and isinstance(hops[0], dict) and hops[0].get("kind") == "proxy":
            for sid in _clean_pool([str(hops[0].get("ref") or "")] + hop_parallel_nodes(hops[0])):
                if is_carrier_ref(sid):
                    continue
                if sid not in en_sids:
                    en_sids.append(sid)
                h = _node_host(_node(nodes, sid))
                if h and h not in en_hosts:
                    en_hosts.append(h)
        if len(hops) >= 2 and isinstance(hops[1], dict) and hops[1].get("kind") == "proxy":
            for sid in _clean_pool([str(hops[1].get("ref") or "")] + hop_parallel_nodes(hops[1])):
                if is_carrier_ref(sid):
                    continue
                if sid not in ex_sids:
                    ex_sids.append(sid)
                h = _node_host(_node(nodes, sid))
                if h and h not in ex_hosts:
                    ex_hosts.append(h)
    return tuple(en_sids), tuple(en_hosts), tuple(ex_sids), tuple(ex_hosts)


def _reserved_by_other_chains(data: Optional[dict], chain: Optional[dict], cid: str = "") -> set[str]:
    """Proxy sids actively held by `reserve=True` hops (`ref` + `parallel`) of OTHER chains (excluding dormant pool
    candidates so chains sharing an AWG set can cleanly partition keys)."""
    own_id = str(cid or (chain or {}).get("id") or "")
    out: set[str] = set()
    for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
        if not isinstance(c, dict) or (chain is not None and c is chain) or (own_id and str(c.get("id") or "") == own_id):
            continue
        if main_slot(c) == 2:
            try:
                if not main2_enabled():
                    continue
            except Exception:
                pass
        for h in (c.get("hops") or [])[1:]:
            if isinstance(h, dict) and hop_reserve(h):
                for sid in _reserve_active_sids(h):
                    out.add(sid)
    return out


def _filter_mode_hop_candidates(
    data: Optional[dict],
    nodes,
    chain: Optional[dict],
    entry_proto: str,
    exit_proto: str,
    en_cands: list[str],
    ex_cands: list[str],
    *,
    cid: str = "",
    apps=None,
) -> tuple[list[str], list[str]]:
    """Filter out watcher-held, other-chain-reserved, and unreservable candidates for managed mode hops."""
    eff_cid = str(cid or (chain or {}).get("id") or "")
    other_reserved = _reserved_by_other_chains(data, chain, cid=eff_cid)
    en_out = [s for s in en_cands if not watcher_hold(s)]
    if entry_proto in RESERVE_PROTOS and other_reserved:
        en_out = [s for s in en_out if s not in other_reserved]
    if not exit_proto:
        return en_out, []
    other_entries = _hop1_entry_sids(data) if (not eff_cid and isinstance(data, dict)) else set()
    ex_out = [
        s for s in ex_cands
        if not watcher_hold(s)
        and s not in other_reserved
        and s not in other_entries
        and not reserve_problem(s, nodes, apps, data, eff_cid)
    ]
    return en_out, ex_out


def _apply_managed_chain_mode(
    data: dict,
    chain: dict,
    nodes=(),
    *,
    mode: str,
    entry_sets: Iterable[str] = (),
    exit_sets: Iterable[str] = (),
    deprio_chains: Iterable[Optional[dict]] = (),
    apps=None,
) -> bool:
    """Shared 2-hop topology builder for managed modes (`triple_vless_awg`, `triple_awg_awg`, `dual_awg_dual_awg`)
    used by Main Node 1, Main Node 2, Reserve Node 1, and Reserve Node 2.
    - Excludes watcher-held nodes, AWG keys reserved by other chains (`_reserved_by_other_chains`), and exits with
      `reserve_problem(...)` without ever falling back to other chains' reserved keys.
    - Prioritizes VLESS `direct_set` members even inside user-selected `entry_sets`, while protecting an already
      working/running VLESS ref on an established managed chain (even in `fallback_vless`).
    - Keeps `hop1["pool"]` scoped strictly to the picked exit key(s) (never monopolizing an entire AWG set) and
      leaves `sets` off managed hops so `sync_sets` never expands `hop1["pool"]` or ping-pongs `hop0["pool"]`."""
    if not isinstance(chain, dict):
        return False
    mode = _norm_managed_mode(mode, "")
    if mode == MAIN_MODE_MANUAL or mode not in MAIN_MODE_SPECS:
        return False
    spec = MAIN_MODE_SPECS[mode]
    entry_proto = spec["entry_proto"]
    entry_slots = int(spec["entry_slots"])
    extra_entry_proto = str(spec.get("extra_entry_proto") or "")
    extra_entry_slots = int(spec.get("extra_entry_slots") or 0)
    exit_proto = spec["exit_proto"]
    exit_slots = int(spec["exit_slots"])
    has_exit = exit_slots > 0 and bool(exit_proto)
    has_extra_entry = bool(not has_exit and extra_entry_proto and extra_entry_slots > 0)
    cid = str(chain.get("id") or "")
    via_reserve = bool(
        not has_exit
        and not has_extra_entry
        and is_system_tun(chain)
        and mode == MAIN_MODE_DUAL_AWG
        and spec.get("via_reserve_default")
        and chain.get("direct_awg_only") is not True
    )
    res_carriers = default_reserve_carriers(data, slot=main_slot(chain)) if via_reserve else []
    use_carrier_hop0 = bool(via_reserve and res_carriers)

    req_entry_sets = _clean_set_ids(entry_sets)
    raw_entry_cands, valid_entry_sets = _mode_candidates(
        data, nodes, entry_proto, req_entry_sets, prefer_direct=(entry_proto == DIRECT_SET_TYPE)
    )
    if has_exit:
        raw_exit_cands, _valid_exit_sets = _mode_candidates(data, nodes, exit_proto, exit_sets, prefer_direct=False)
    elif has_extra_entry:
        raw_exit_cands, _valid_exit_sets = _mode_candidates(data, nodes, extra_entry_proto, exit_sets, prefer_direct=False)
    else:
        raw_exit_cands = []

    other_reserved = _reserved_by_other_chains(data, chain, cid=cid)
    if use_carrier_hop0:
        _en_unused, entry_cands = _filter_mode_hop_candidates(
            data, nodes, chain, entry_proto, entry_proto, raw_entry_cands, raw_entry_cands, cid=cid, apps=apps,
        )
        exit_cands = []
    elif has_extra_entry:
        entry_cands = [s for s in raw_entry_cands if not watcher_hold(s)]
        if entry_proto in RESERVE_PROTOS and other_reserved:
            entry_cands = [s for s in entry_cands if s not in other_reserved]
        exit_cands = [
            s for s in raw_exit_cands
            if not watcher_hold(s)
            and (extra_entry_proto not in RESERVE_PROTOS or s not in other_reserved)
        ]
    else:
        entry_cands, exit_cands = _filter_mode_hop_candidates(
            data, nodes, chain, entry_proto, exit_proto, raw_entry_cands, raw_exit_cands, cid=cid, apps=apps,
        )

    if has_exit:
        if not entry_cands or not exit_cands or len(set(entry_cands) | set(exit_cands)) < 2:
            return False
    elif has_extra_entry:
        if not entry_cands and not exit_cands:
            return False
    else:
        if not entry_cands:
            return False

    entry_cand_set = set(entry_cands)
    extra_cand_set = set(exit_cands) if has_extra_entry else set()
    direct_all = (
        [s for s in direct_set_sids(data, nodes) if s in entry_cand_set]
        if entry_proto == DIRECT_SET_TYPE else []
    )
    if entry_proto == DIRECT_SET_TYPE and direct_all:
        if valid_entry_sets:
            # Within user-selected VLESS entry_sets, prioritize proxies verified to work directly first.
            ds_set = set(direct_all)
            direct_entry = [s for s in entry_cands if s in ds_set]
            entry_cands = direct_entry + [s for s in entry_cands if s not in ds_set]
        else:
            direct_entry = list(direct_all)
    else:
        direct_entry = []

    def _proto_of(sid: str) -> str:
        n = _node(nodes, sid)
        p = str((n or {}).get("proto") or "").strip().lower()
        if p in HOP_TYPES:
            return p
        if has_extra_entry and sid in extra_cand_set:
            return extra_entry_proto
        if sid in entry_cand_set:
            return entry_proto
        return entry_proto

    hops = chain.get("hops") or []
    old_h0 = hops[0] if len(hops) >= 1 and isinstance(hops[0], dict) else None
    old_h1 = hops[1] if len(hops) >= 2 and isinstance(hops[1], dict) else None
    if use_carrier_hop0:
        if old_h0 and is_carrier_hop(old_h0) and old_h1 and old_h1.get("kind") == "proxy":
            keep_entry = _clean_pool([str(old_h1.get("ref") or "")] + hop_parallel_nodes(old_h1))
        elif old_h0 and old_h0.get("kind") == "proxy" and not is_carrier_hop(old_h0):
            keep_entry = _clean_pool([str(old_h0.get("ref") or "")] + hop_parallel_nodes(old_h0))
        else:
            keep_entry = []
    else:
        if (not has_exit and not has_extra_entry
                and old_h0 and is_carrier_hop(old_h0)
                and old_h1 and old_h1.get("kind") == "proxy"):
            keep_entry = _clean_pool([str(old_h1.get("ref") or "")] + hop_parallel_nodes(old_h1))
        else:
            keep_entry = (
                _clean_pool([str(old_h0.get("ref") or "")] + hop_parallel_nodes(old_h0))
                if old_h0 and old_h0.get("kind") == "proxy" and not is_carrier_hop(old_h0) else []
            )
    keep_exit = (
        _clean_pool([str(old_h1.get("ref") or "")] + hop_parallel_nodes(old_h1))
        if old_h1 and old_h1.get("kind") == "proxy" else []
    )
    keep_entry = [
        s for s in keep_entry
        if not watcher_hold(s) and (_node(nodes, s) or {}).get("healthy") is not False
    ]
    keep_extra: list[str] = []
    if has_extra_entry:
        keep_extra = [
            s for s in keep_entry
            if _proto_of(s) == extra_entry_proto
            and s in extra_cand_set
            and (extra_entry_proto not in RESERVE_PROTOS or s not in other_reserved)
        ]
        keep_entry = [
            s for s in keep_entry
            if _proto_of(s) == entry_proto and s in entry_cand_set
        ]
    if entry_proto in RESERVE_PROTOS and other_reserved:
        keep_entry = [s for s in keep_entry if s not in other_reserved]
    if use_carrier_hop0:
        keep_entry = [s for s in keep_entry if not reserve_problem(s, nodes, apps, data, cid)]
    keep_exit = [
        s for s in keep_exit
        if not watcher_hold(s)
        and (_node(nodes, s) or {}).get("healthy") is not False
        and s not in other_reserved
        and not reserve_problem(s, nodes, apps, data, cid)
    ]

    deprio_en_sids, deprio_en_hosts, deprio_ex_sids, deprio_ex_hosts = _collect_peer_sids_hosts(deprio_chains, nodes)
    deprio_all_sids = tuple(dict.fromkeys(deprio_en_sids + deprio_ex_sids))
    deprio_all_hosts = tuple(dict.fromkeys(deprio_en_hosts + deprio_ex_hosts))
    deprio_en_sids = deprio_all_sids
    deprio_en_hosts = deprio_all_hosts
    deprio_ex_sids = deprio_all_sids
    deprio_ex_hosts = deprio_all_hosts

    # Stability guard for VLESS entries: deprioritization and `direct_entry` preference are for picking NEW/missing
    # entry slots, NEVER a reason to evict an already-working/running VLESS ref on an established managed chain
    # (even when it lives in `fallback_vless` outside `direct_entry`), which would fight with `_repick_hop1` / Watcher.
    established_managed = bool(
        (
            old_h0 and not old_h1
            and old_h0.get("kind") == "proxy"
            and not is_carrier_hop(old_h0)
            and bool(keep_entry or keep_extra)
        ) if has_extra_entry else (
            old_h0 and old_h1
            and str(old_h0.get("type") or "") == entry_proto
            and str(old_h1.get("type") or "") == exit_proto
            and hop_reserve(old_h1)
        )
    )
    protected_entry_ref = ""
    if entry_proto == DIRECT_SET_TYPE and old_h0 and (has_extra_entry or str(old_h0.get("type") or "") == entry_proto) and keep_entry:
        cur_ref = keep_entry[0]
        cur_node = _node(nodes, cur_ref)
        cur_ok = cur_ref in entry_cand_set and (
            not nodes
            or (cur_node is not None and bool(cur_node.get("running")) and cur_node.get("healthy") is not False)
        )
        if cur_ok:
            deprio_en_sids = tuple(s for s in deprio_en_sids if s != cur_ref)
            cur_host = _node_host(cur_node)
            if cur_host:
                deprio_en_hosts = tuple(h for h in deprio_en_hosts if h != cur_host)
            if established_managed:
                protected_entry_ref = cur_ref
    if has_extra_entry and keep_extra:
        cur_extra = keep_extra[0]
        cur_extra_node = _node(nodes, cur_extra)
        if cur_extra in extra_cand_set and (
            not nodes or (cur_extra_node is not None and bool(cur_extra_node.get("running")) and cur_extra_node.get("healthy") is not False)
        ):
            deprio_ex_sids = tuple(s for s in deprio_ex_sids if s != cur_extra)
            cur_extra_host = _node_host(cur_extra_node)
            if cur_extra_host:
                deprio_ex_hosts = tuple(h for h in deprio_ex_hosts if h != cur_extra_host)

    def _pick(cands, count, *, exclude_sids=(), exclude_hosts=(), keep=(), deprio_sids=(), deprio_hosts=()):
        if not deprio_sids and not deprio_hosts:
            return _pick_distinct_sids(cands, count, nodes, exclude_sids=exclude_sids,
                                       exclude_hosts=exclude_hosts, keep=keep)
        first = _pick_distinct_sids(
            cands, count, nodes,
            exclude_sids=tuple(exclude_sids) + tuple(deprio_sids),
            exclude_hosts=tuple(exclude_hosts) + tuple(deprio_hosts),
            keep=keep,
        )
        if len(first) >= count:
            return first
        return _pick_distinct_sids(
            cands, count, nodes,
            exclude_sids=exclude_sids,
            exclude_hosts=exclude_hosts,
            keep=first + [s for s in keep if s not in set(first)],
        )

    if has_extra_entry:
        if direct_entry:
            if protected_entry_ref and protected_entry_ref not in set(direct_entry):
                vless_picked = [protected_entry_ref]
                if len(vless_picked) < entry_slots:
                    used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in vless_picked) if h]
                    from_direct = _pick(
                        direct_entry, entry_slots - len(vless_picked),
                        exclude_sids=vless_picked, exclude_hosts=used_hosts, keep=keep_entry[1:],
                        deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                    )
                    vless_picked = vless_picked + from_direct
            else:
                vless_picked = _pick(
                    direct_entry, entry_slots, keep=keep_entry,
                    deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                )
            if len(vless_picked) < entry_slots:
                fallback_vless = [s for s in entry_cands if s not in set(direct_entry) and s not in set(vless_picked)]
                if fallback_vless:
                    used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in vless_picked) if h]
                    extra_vless = _pick(
                        fallback_vless, entry_slots - len(vless_picked),
                        exclude_sids=vless_picked, exclude_hosts=used_hosts, keep=keep_entry,
                        deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                    )
                    vless_picked = vless_picked + extra_vless
        elif entry_cands:
            vless_picked = _pick(
                entry_cands, entry_slots, keep=keep_entry,
                deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
            )
        else:
            vless_picked = []
        if keep_entry and keep_entry[0] in vless_picked and vless_picked[0] != keep_entry[0]:
            vless_picked = [keep_entry[0]] + [s for s in vless_picked if s != keep_entry[0]]

        used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in vless_picked) if h]
        awg_picked = _pick(
            exit_cands, extra_entry_slots,
            exclude_sids=vless_picked, exclude_hosts=used_hosts, keep=keep_extra,
            deprio_sids=deprio_ex_sids, deprio_hosts=deprio_ex_hosts,
        ) if exit_cands else []
        if keep_extra and keep_extra[0] in awg_picked and awg_picked[0] != keep_extra[0]:
            awg_picked = [keep_extra[0]] + [s for s in awg_picked if s != keep_extra[0]]

        combined = (vless_picked + awg_picked)[:1 + MAX_PARALLEL]
        if not combined:
            return False
        hop0 = {
            "kind": "proxy",
            "ref": combined[0],
            "type": _proto_of(combined[0]),
            "auto": True,
            "pool": _clean_pool(combined + [s for s in entry_cands + exit_cands if s not in set(combined)]),
        }
        if old_h0 and isinstance(old_h0.get("id"), str) and _HOP_ID_RE.match(old_h0["id"]):
            hop0["id"] = old_h0["id"]
        if len(combined) > 1:
            hop0[PARALLEL_KEY] = combined[1:4]
        new_hops = [hop0]
    else:
        exit_set = set(exit_cands)
        entry_only = [s for s in entry_cands if s not in exit_set]
        shared = [s for s in entry_cands if s in exit_set]
        exit_only = [s for s in exit_cands if s not in entry_cand_set]
        total_distinct = len(entry_only) + len(shared) + len(exit_only)
        if total_distinct >= entry_slots + exit_slots:
            need_shared_for_exit = max(0, exit_slots - len(exit_only))
        else:
            need_shared_for_exit = max(0, 1 - len(exit_only))
        max_shared_for_entry = max(0, len(shared) - need_shared_for_exit)

        if direct_entry:
            if protected_entry_ref and protected_entry_ref not in set(direct_entry):
                entry_picked = [protected_entry_ref]
                if len(entry_picked) < entry_slots:
                    used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in entry_picked) if h]
                    from_direct = _pick(
                        direct_entry, entry_slots - len(entry_picked),
                        exclude_sids=entry_picked, exclude_hosts=used_hosts, keep=keep_entry[1:],
                        deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                    )
                    entry_picked = entry_picked + from_direct
            else:
                entry_picked = _pick(
                    direct_entry, entry_slots, keep=keep_entry,
                    deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                )
            if len(entry_picked) < entry_slots:
                fallback_vless = [s for s in entry_cands if s not in set(direct_entry) and s not in set(entry_picked)]
                if fallback_vless:
                    used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in entry_picked) if h]
                    extra_picked = _pick(
                        fallback_vless, entry_slots - len(entry_picked),
                        exclude_sids=entry_picked, exclude_hosts=used_hosts, keep=keep_entry,
                        deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                    )
                    entry_picked = entry_picked + extra_picked
        elif len(shared) <= max_shared_for_entry:
            entry_picked = _pick(
                entry_cands, entry_slots, keep=keep_entry,
                deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
            )
        elif not entry_only:
            entry_picked = _pick(
                shared, min(entry_slots, max_shared_for_entry), keep=keep_entry,
                deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
            )
        else:
            deprio_en_set = set(deprio_en_sids)
            deprio_en_host_set = set(deprio_en_hosts)
            fresh_entry_only = [
                s for s in entry_only
                if s not in deprio_en_set and (_node_host(_node(nodes, s)) not in deprio_en_host_set)
            ]
            entry_picked = _pick(
                fresh_entry_only, entry_slots, keep=keep_entry,
                deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
            ) if fresh_entry_only else []
            if len(entry_picked) < entry_slots and max_shared_for_entry > 0:
                rem = min(entry_slots - len(entry_picked), max_shared_for_entry)
                used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in entry_picked) if h]
                more = _pick(
                    shared, rem, exclude_sids=entry_picked, exclude_hosts=used_hosts, keep=keep_entry,
                    deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                )
                entry_picked = entry_picked + more
            if len(entry_picked) < entry_slots:
                rem_eo = [s for s in entry_only if s not in set(entry_picked)]
                if rem_eo:
                    used_hosts = [h for h in (_node_host(_node(nodes, s)) for s in entry_picked) if h]
                    more_eo = _pick(
                        rem_eo, entry_slots - len(entry_picked),
                        exclude_sids=entry_picked, exclude_hosts=used_hosts, keep=keep_entry,
                        deprio_sids=deprio_en_sids, deprio_hosts=deprio_en_hosts,
                    )
                    entry_picked = entry_picked + more_eo

        if not entry_picked:
            return False
        if keep_entry and keep_entry[0] in entry_picked and entry_picked[0] != keep_entry[0]:
            entry_picked = [keep_entry[0]] + [s for s in entry_picked if s != keep_entry[0]]

        if not has_exit:
            if use_carrier_hop0:
                awg_picked = entry_picked[:entry_slots]
                hop0: dict[str, Any] = {
                    "kind": "proxy",
                    "ref": res_carriers[0],
                    "type": "carrier",
                    "auto": False,
                }
                if old_h0 and isinstance(old_h0.get("id"), str) and _HOP_ID_RE.match(old_h0["id"]):
                    hop0["id"] = old_h0["id"]
                if len(res_carriers) > 1:
                    hop0[PARALLEL_KEY] = list(res_carriers[1:])
                hop1: dict[str, Any] = {
                    "kind": "proxy",
                    "ref": awg_picked[0],
                    "type": entry_proto,
                    "auto": True,
                    "reserve": True,
                    "pool": list(awg_picked),
                }
                if old_h1 and isinstance(old_h1.get("id"), str) and _HOP_ID_RE.match(old_h1["id"]):
                    hop1["id"] = old_h1["id"]
                if len(awg_picked) > 1:
                    hop1[PARALLEL_KEY] = awg_picked[1:entry_slots]
                new_hops = [hop0, hop1]
            else:
                entry_pool = _clean_pool(entry_picked + list(entry_cands))
                hop0 = {
                    "kind": "proxy",
                    "ref": entry_picked[0],
                    "type": entry_proto,
                    "auto": True,
                    "pool": entry_pool,
                }
                if old_h0 and isinstance(old_h0.get("id"), str) and _HOP_ID_RE.match(old_h0["id"]):
                    hop0["id"] = old_h0["id"]
                if len(entry_picked) > 1:
                    hop0[PARALLEL_KEY] = entry_picked[1:entry_slots]
                new_hops = [hop0]
        else:
            entry_hosts = [h for h in (_node_host(_node(nodes, s)) for s in entry_picked) if h]
            exit_picked = _pick(
                exit_cands, exit_slots, exclude_sids=entry_picked, exclude_hosts=entry_hosts, keep=keep_exit,
                deprio_sids=deprio_ex_sids, deprio_hosts=deprio_ex_hosts,
            )
            if not exit_picked:
                return False
            if keep_exit and keep_exit[0] in exit_picked and exit_picked[0] != keep_exit[0]:
                exit_picked = [keep_exit[0]] + [s for s in exit_picked if s != keep_exit[0]]

            entry_pool = _clean_pool(entry_picked + [s for s in entry_cands if s not in set(exit_picked)])
            # Keep reserved exit pool strictly to picked exit key(s) so one chain never reserves an entire shared AWG set
            # (chains_watcher._sync_reserves claims every sid in reserve_pool(hop1)).
            exit_pool = list(exit_picked)

            hop0 = {
                "kind": "proxy",
                "ref": entry_picked[0],
                "type": entry_proto,
                "auto": True,
                "pool": entry_pool,
            }
            if old_h0 and isinstance(old_h0.get("id"), str) and _HOP_ID_RE.match(old_h0["id"]):
                hop0["id"] = old_h0["id"]
            if len(entry_picked) > 1:
                hop0[PARALLEL_KEY] = entry_picked[1:entry_slots]

            hop1: dict[str, Any] = {
                "kind": "proxy",
                "ref": exit_picked[0],
                "type": exit_proto,
                "auto": True,
                "reserve": True,
                "pool": exit_pool,
            }
            if old_h1 and isinstance(old_h1.get("id"), str) and _HOP_ID_RE.match(old_h1["id"]):
                hop1["id"] = old_h1["id"]
            if exit_slots > 1 and len(exit_picked) > 1:
                hop1[PARALLEL_KEY] = exit_picked[1:exit_slots]
            new_hops = [hop0, hop1]

    before = json.dumps(
        {"hops": chain.get("hops"), "node_hop": chain.get("node_hop"), "exit_node": chain.get("exit_node")},
        sort_keys=True, default=str,
    )
    chain["hops"] = new_hops
    chain["node_hop"] = 0
    chain["exit_node"] = False
    after = json.dumps(
        {"hops": chain.get("hops"), "node_hop": chain.get("node_hop"), "exit_node": chain.get("exit_node")},
        sort_keys=True, default=str,
    )
    return after != before


def apply_system_tun_mode(
    data: dict,
    chain: dict,
    nodes=(),
    *,
    mode: Optional[str] = None,
    entry_sets: Optional[Iterable[str]] = None,
    exit_sets: Optional[Iterable[str]] = None,
    slot: Optional[int] = None,
    apps=None,
) -> bool:
    """Build / maintain the 2-hop topology of a Main Node chain for a managed mode (`triple_vless_awg`,
    `triple_awg_awg`, `dual_awg_dual_awg`). In `manual` mode returns False without modifying hops.
    When entry or exit has no suitable nodes, leaves existing hops intact and returns False."""
    if not isinstance(chain, dict):
        return False
    target = 2 if (slot == 2 or (slot is None and main_slot(chain) == 2)) else 1
    if mode is None:
        mode = system_tun_mode(target)
    if entry_sets is None or exit_sets is None:
        def_en, def_ex = system_tun_mode_sets(target)
        if entry_sets is None:
            entry_sets = def_en
        if exit_sets is None:
            exit_sets = def_ex
    peers = [system_tun_chain(data, slot=1)] if target == 2 else []
    return _apply_managed_chain_mode(
        data, chain, nodes, mode=mode, entry_sets=entry_sets or (), exit_sets=exit_sets or (),
        deprio_chains=peers, apps=apps,
    )


def apply_reserve_mode(
    data: dict,
    chain: dict,
    nodes=(),
    *,
    mode: Optional[str] = None,
    entry_sets: Optional[Iterable[str]] = None,
    exit_sets: Optional[Iterable[str]] = None,
    slot: Optional[int] = None,
    apps=None,
) -> bool:
    """Build / maintain the 2-hop topology of a Reserve Node chain (slot 1 or 2) for a managed mode.
    Deprioritizes active Main Node 1 & 2 servers (and Reserve 1 for Reserve 2) so reserves stay independent."""
    if not isinstance(chain, dict):
        return False
    target = 2 if (slot == 2 or (slot is None and reserve_slot(chain) == 2)) else 1
    if mode is None:
        mode = reserve_mode(target)
    if entry_sets is None or exit_sets is None:
        def_en, def_ex = reserve_mode_sets(target)
        if entry_sets is None:
            entry_sets = def_en
        if exit_sets is None:
            exit_sets = def_ex
    peers: list[Optional[dict]] = list(system_tun_chains(data))
    if target == 2:
        peers.append(reserve_chain(data, 1))
    return _apply_managed_chain_mode(
        data, chain, nodes, mode=mode, entry_sets=entry_sets or (), exit_sets=exit_sets or (),
        deprio_chains=peers, apps=apps,
    )


def _build_mode_info(
    data: Optional[dict],
    nodes,
    chain: Optional[dict],
    *,
    mode: str,
    entry_sets: Iterable[str],
    exit_sets: Iterable[str],
    problem_text: str = "",
    cid: str = "",
    apps=None,
) -> dict[str, Any]:
    mode = _norm_managed_mode(mode, DEFAULT_MAIN_MODE)
    en_sets = _clean_pool(entry_sets)
    ex_sets = _clean_pool(exit_sets)
    eff_cid = str(cid or (chain or {}).get("id") or "")

    vless_count = len(_proto_sids(nodes, "vless"))
    awg_count = len(_proto_sids(nodes, "amneziawg"))

    modes_out: dict[str, dict[str, Any]] = {
        MAIN_MODE_MANUAL: {"ready": True, "degraded": False, "note": ""},
    }
    for m, spec in MAIN_MODE_SPECS.items():
        en_slots = int(spec["entry_slots"])
        ex_slots = int(spec["exit_slots"])
        extra_en_proto = str(spec.get("extra_entry_proto") or "")
        extra_en_slots = int(spec.get("extra_entry_slots") or 0)
        has_exit = ex_slots > 0 and bool(spec["exit_proto"])
        has_extra_entry = bool(not has_exit and extra_en_proto and extra_en_slots > 0)
        ex_proto_for_sets = spec["exit_proto"] if has_exit else (extra_en_proto if has_extra_entry else "")
        en_incompat = _mode_sets_incompatible(data, en_sets, spec["entry_proto"])
        ex_incompat = _mode_sets_incompatible(data, ex_sets, ex_proto_for_sets) if ex_proto_for_sets else False
        raw_en_cands, _ = _mode_candidates(
            data, nodes, spec["entry_proto"], en_sets, prefer_direct=(spec["entry_proto"] == DIRECT_SET_TYPE)
        )
        raw_ex_cands, _ = (
            _mode_candidates(data, nodes, ex_proto_for_sets, ex_sets, prefer_direct=False)
            if ex_proto_for_sets else ([], [])
        )
        if has_extra_entry:
            other_reserved = _reserved_by_other_chains(data, chain, cid=eff_cid)
            en_cands = [s for s in raw_en_cands if not watcher_hold(s)]
            if spec["entry_proto"] in RESERVE_PROTOS and other_reserved:
                en_cands = [s for s in en_cands if s not in other_reserved]
            ex_cands = [
                s for s in raw_ex_cands
                if not watcher_hold(s)
                and (extra_en_proto not in RESERVE_PROTOS or s not in other_reserved)
            ]
        elif (not has_exit and is_system_tun(chain) and m == MAIN_MODE_DUAL_AWG
                and spec.get("via_reserve_default") and (chain or {}).get("direct_awg_only") is not True
                and default_reserve_carriers(data, slot=main_slot(chain))):
            _en_u, en_cands = _filter_mode_hop_candidates(
                data, nodes, chain, spec["entry_proto"], spec["entry_proto"], raw_en_cands, raw_en_cands,
                cid=eff_cid, apps=apps,
            )
            ex_cands = []
        else:
            en_cands, ex_cands = _filter_mode_hop_candidates(
                data, nodes, chain, spec["entry_proto"], spec["exit_proto"], raw_en_cands, raw_ex_cands,
                cid=eff_cid, apps=apps,
            )
        fallback_note = ""
        if en_incompat and ex_incompat:
            fallback_note = "сохранённые наборы не подходят по протоколу — использованы все узлы"
        elif en_incompat:
            p_lbl = "AWG" if spec["entry_proto"] == "amneziawg" else proto_title(spec["entry_proto"])
            fallback_note = f"наборы входа не содержат {p_lbl} — использованы все узлы"
        elif ex_incompat:
            p_lbl = "AWG" if ex_proto_for_sets == "amneziawg" else proto_title(ex_proto_for_sets)
            if has_extra_entry:
                fallback_note = f"наборы AWG не содержат {p_lbl} — использованы все узлы"
            else:
                fallback_note = f"наборы выхода не содержат {p_lbl} — использованы все узлы"

        ready, got_en, got_ex = _mode_achievable_counts(
            en_cands, ex_cands, en_slots, ex_slots, extra_en_slots=extra_en_slots,
        )
        if not ready:
            if has_extra_entry:
                note = (
                    "нет свободных узлов VLESS и AWG"
                    if (raw_en_cands or raw_ex_cands)
                    else "нужен минимум 1 узел VLESS или AWG"
                )
            elif not has_exit:
                note = "нет свободных узлов AWG" if raw_en_cands else "нужен минимум 1 узел AWG"
            elif m == MAIN_MODE_TRIPLE_VLESS_AWG:
                if not en_cands and not ex_cands:
                    note = "нужен минимум 1 VLESS и 1 AWG"
                elif not en_cands:
                    note = "нет свободных узлов VLESS" if raw_en_cands else "нет подходящих узлов VLESS"
                else:
                    note = "нет свободных узлов AWG для выхода" if raw_ex_cands else "нет подходящих узлов AWG"
            else:
                if not en_cands and not ex_cands:
                    note = "нет свободных узлов AWG" if (raw_en_cands or raw_ex_cands) else "нужно минимум 2 узла AWG"
                elif not en_cands:
                    note = "нет свободных узлов AWG для входа" if raw_en_cands else "нет узлов AWG для входа"
                elif not ex_cands:
                    note = "нет свободных узлов AWG для выхода" if raw_ex_cands else "нет узлов AWG для выхода"
                else:
                    note = "нужно минимум 2 разных узла AWG"
            modes_out[m] = {"ready": False, "degraded": False, "note": note}
        else:
            if has_extra_entry:
                degraded = got_en < en_slots or got_ex < extra_en_slots
                deg_parts = []
                if degraded:
                    if got_ex < extra_en_slots:
                        deg_parts.append(f"нет AWG (VLESS: {got_en} из {en_slots})")
                    else:
                        deg_parts.append(f"VLESS: {got_en} из {en_slots}, AWG: {got_ex} из {extra_en_slots}")
            elif not has_exit:
                degraded = got_en < en_slots
                deg_parts = [f"узлов AWG: {got_en} из {en_slots}"] if degraded else []
            else:
                degraded = got_en < en_slots or got_ex < ex_slots
                deg_parts = []
                if got_en < en_slots:
                    deg_parts.append(f"входов: {got_en} из {en_slots}")
                if got_ex < ex_slots:
                    deg_parts.append(f"выходов: {got_ex} из {ex_slots}")
            deg_text = ", ".join(deg_parts)
            if deg_text and fallback_note:
                note = f"{deg_text}; {fallback_note}"
            else:
                note = deg_text or fallback_note
            modes_out[m] = {"ready": True, "degraded": degraded, "note": note}

    def _slot_row(sid: str, fallback_proto: str = "") -> dict[str, Any]:
        node = _node(nodes, sid) or {}
        return {
            "sid": sid,
            "name": str(node.get("name") or sid),
            "proto": str(node.get("proto") or fallback_proto),
            "running": bool(node.get("running")),
        }

    def _carrier_slot_row(cref: str) -> dict[str, Any]:
        rslot = slot_of_id(cref)
        rc = reserve_chain(data, rslot) if rslot else (
            system_tun_chain(data, slot=2 if cref == MAIN2_PARALLEL_ID else 1)
            if cref in MAIN_CARRIER_IDS else None
        )
        if rslot:
            cname = str((rc or {}).get("name") or reserve_text(rslot, "name"))
        elif cref == MAIN2_PARALLEL_ID:
            cname = str((rc or {}).get("name") or SYSTEM_TUN_2_NAME)
        elif cref == MAIN_PARALLEL_ID:
            cname = str((rc or {}).get("name") or SYSTEM_TUN_NAME)
        else:
            cname = cref
        return {
            "sid": cref,
            "name": cname,
            "proto": "chain",
            "running": bool(rc is not None and bool(rc.get("hops"))),
        }

    hops = (chain or {}).get("hops") or []
    entries: list[dict[str, Any]] = []
    exits: list[dict[str, Any]] = []
    if (mode == MAIN_MODE_DUAL_AWG and len(hops) >= 2 and is_carrier_hop(hops[0])
            and isinstance(hops[1], dict) and hops[1].get("kind") == "proxy"):
        c_refs = _clean_pool(
            [str(hops[0].get("ref") or "")]
            + [s for s in hop_parallel(hops[0]) if is_carrier_ref(s)]
        )
        entries = [_carrier_slot_row(cref) for cref in c_refs if is_carrier_ref(cref)]
        x_sids = _clean_pool([str(hops[1].get("ref") or "")] + hop_parallel_nodes(hops[1]))
        exits = [_slot_row(s, str(hops[1].get("type") or "")) for s in x_sids]
    else:
        if len(hops) >= 1 and isinstance(hops[0], dict) and hops[0].get("kind") == "proxy":
            e_sids = _clean_pool([str(hops[0].get("ref") or "")] + hop_parallel_nodes(hops[0]))
            entries = [_slot_row(s, str(hops[0].get("type") or "")) for s in e_sids]
        if len(hops) >= 2 and isinstance(hops[1], dict) and hops[1].get("kind") == "proxy":
            x_sids = _clean_pool([str(hops[1].get("ref") or "")] + hop_parallel_nodes(hops[1]))
            exits = [_slot_row(s, str(hops[1].get("type") or "")) for s in x_sids]
        if mode in MAIN_MODE_SPECS and int(MAIN_MODE_SPECS[mode]["exit_slots"]) <= 0:
            exits = []

    warning = ""
    if mode != MAIN_MODE_MANUAL:
        opt = modes_out[mode]
        if not opt["ready"]:
            warning = problem_text or opt["note"]
        elif opt["degraded"]:
            warning = f"Неполный резерв ({opt['note']})"
        elif opt["note"]:
            warning = opt["note"][0].upper() + opt["note"][1:]

    return {
        "mode": mode,
        "vless_count": vless_count,
        "awg_count": awg_count,
        "modes": modes_out,
        "entries": entries,
        "exits": exits,
        "warning": warning,
    }


def system_tun_mode_info(
    data: Optional[dict],
    nodes=(),
    setting: Optional[dict] = None,
    slot: int = 1,
    *,
    apps=None,
) -> dict[str, Any]:
    """Read-only summary of Main Node mode readiness, degradation and current entry/exit slots for UI/API."""
    target = 2 if slot == 2 else 1
    st = _norm_system_tun_setting(setting)
    mode = _norm_managed_mode(st.get("mode2" if target == 2 else "mode"), DEFAULT_MAIN_MODE)
    entry_sets = _clean_pool(st.get("entry_sets2" if target == 2 else "entry_sets"))
    exit_sets = _clean_pool(st.get("exit_sets2" if target == 2 else "exit_sets"))
    chain = system_tun_chain(data, slot=target)
    cid = str((chain or {}).get("id") or "")
    prob = system_tun_problem(data, nodes, slot=target, setting=st, apps=apps) if mode != MAIN_MODE_MANUAL else ""
    return _build_mode_info(
        data, nodes, chain, mode=mode, entry_sets=entry_sets, exit_sets=exit_sets,
        problem_text=prob, cid=cid, apps=apps,
    )


def reserve_mode_info(
    data: Optional[dict],
    nodes=(),
    slot: int = 1,
    *,
    mode: Optional[str] = None,
    entry_sets: Optional[Iterable[str]] = None,
    exit_sets: Optional[Iterable[str]] = None,
    get: Optional[Callable[..., Any]] = None,
    apps=None,
) -> dict[str, Any]:
    """Read-only summary of Reserve Node (slot 1 or 2) mode readiness, degradation and current entry/exit slots."""
    target = 2 if slot == 2 else 1
    st = reserve_mode_settings(target, get=get) if (mode is None or entry_sets is None or exit_sets is None) else {}
    eff_mode = _norm_managed_mode(mode if mode is not None else st.get("mode"), DEFAULT_RESERVE_MODE)
    eff_en = entry_sets if entry_sets is not None else st.get("entry_sets") or []
    eff_ex = exit_sets if exit_sets is not None else st.get("exit_sets") or []
    chain = reserve_chain(data, target)
    cid = str((chain or {}).get("id") or "")
    return _build_mode_info(
        data, nodes, chain, mode=eff_mode, entry_sets=eff_en, exit_sets=eff_ex, cid=cid, apps=apps,
    )


def system_tun_problem(
    data: Optional[dict],
    nodes=(),
    slot: Optional[int] = None,
    *,
    get: Optional[Callable[..., Any]] = None,
    setting: Optional[dict] = None,
    apps=None,
) -> str:
    """Why the main node (and the system TUN) cannot come up ("" - it can):
    - manual mode: the direct set is empty (unless hop 1 uses user sets) or chain not made yet;
    - managed modes: checks entry proto + exit AWG availability (respecting entry_sets/exit_sets, watcher holds,
      other-chain reservations, and reserve_problem) without requiring the VLESS direct set."""
    st = _norm_system_tun_setting(setting, get) if setting is not None else None
    if slot in MAIN_SLOTS:
        target = int(slot)
    elif st is not None:
        target = 2 if (st.get("main2_enabled") and st.get("tun_slot") == 2) else 1
    else:
        target = tun_main_slot(get) if main2_enabled(get) else 1
    mode = (
        _norm_managed_mode(st.get("mode2" if target == 2 else "mode"), DEFAULT_MAIN_MODE)
        if st is not None else system_tun_mode(target, get=get)
    )
    chain = system_tun_chain(data, slot=target)
    if mode != MAIN_MODE_MANUAL:
        spec = MAIN_MODE_SPECS[mode]
        has_exit = int(spec["exit_slots"]) > 0 and bool(spec["exit_proto"])
        extra_en_proto = str(spec.get("extra_entry_proto") or "")
        extra_en_slots = int(spec.get("extra_entry_slots") or 0)
        has_extra_entry = bool(not has_exit and extra_en_proto and extra_en_slots > 0)
        ex_proto_for_sets = spec["exit_proto"] if has_exit else (extra_en_proto if has_extra_entry else "")
        if st is not None:
            en_sets = _clean_pool(st.get("entry_sets2" if target == 2 else "entry_sets"))
            ex_sets = _clean_pool(st.get("exit_sets2" if target == 2 else "exit_sets"))
        else:
            en_sets, ex_sets = system_tun_mode_sets(target, get=get)
        if nodes:
            en_incompat = _mode_sets_incompatible(data, en_sets, spec["entry_proto"])
            ex_incompat = _mode_sets_incompatible(data, ex_sets, ex_proto_for_sets) if ex_proto_for_sets else False
            raw_en, _ = _mode_candidates(
                data, nodes, spec["entry_proto"], en_sets, prefer_direct=(spec["entry_proto"] == DIRECT_SET_TYPE)
            )
            raw_ex, _ = (
                _mode_candidates(data, nodes, ex_proto_for_sets, ex_sets, prefer_direct=False)
                if ex_proto_for_sets else ([], [])
            )
            if has_extra_entry:
                other_reserved = _reserved_by_other_chains(data, chain, cid=str((chain or {}).get("id") or ""))
                en_cands = [s for s in raw_en if not watcher_hold(s)]
                if spec["entry_proto"] in RESERVE_PROTOS and other_reserved:
                    en_cands = [s for s in en_cands if s not in other_reserved]
                ex_cands = [
                    s for s in raw_ex
                    if not watcher_hold(s)
                    and (extra_en_proto not in RESERVE_PROTOS or s not in other_reserved)
                ]
            elif (not has_exit and mode == MAIN_MODE_DUAL_AWG and spec.get("via_reserve_default")
                    and (chain or {}).get("direct_awg_only") is not True
                    and default_reserve_carriers(data, slot=target)):
                _en_u, en_cands = _filter_mode_hop_candidates(
                    data, nodes, chain, spec["entry_proto"], spec["entry_proto"], raw_en, raw_en,
                    cid=str((chain or {}).get("id") or ""), apps=apps,
                )
                ex_cands = []
            else:
                en_cands, ex_cands = _filter_mode_hop_candidates(
                    data, nodes, chain, spec["entry_proto"], spec["exit_proto"], raw_en, raw_ex,
                    cid=str((chain or {}).get("id") or ""), apps=apps,
                )
            if has_extra_entry:
                if not en_cands and not ex_cands:
                    return _mode_missing_reason(
                        mode, en_cands, ex_cands,
                        () if en_incompat else en_sets,
                        () if ex_incompat else ex_sets,
                    )
            elif not has_exit:
                if not en_cands:
                    return _mode_missing_reason(mode, en_cands, [], () if en_incompat else en_sets, ())
            elif not en_cands or not ex_cands or len(set(en_cands) | set(ex_cands)) < 2:
                return _mode_missing_reason(
                    mode, en_cands, ex_cands,
                    () if en_incompat else en_sets,
                    () if ex_incompat else ex_sets,
                )
            if chain is None:
                return "главный узел 2 ещё не создан" if target == 2 else "главный узел ещё не создан"
            return ""
        if chain is None:
            return "главный узел 2 ещё не создан" if target == 2 else "главный узел ещё не создан"
        hops = chain.get("hops") or []
        if not has_exit:
            if len(hops) >= 2 and is_carrier_hop(hops[0]) and str(hops[1].get("ref") or ""):
                return ""
            if len(hops) >= 1 and str(hops[0].get("ref") or "") and not is_carrier_hop(hops[0]):
                return ""
        elif len(hops) >= 2 and str(hops[0].get("ref") or "") and str(hops[1].get("ref") or ""):
            return ""
        return _mode_missing_reason(mode, [], [], en_sets, ex_sets)
    if chain is not None and main_hop1_user_sets(data, chain):
        # hop 1 on the user's own favorites set(s) (decision of the user 17.11.2026): the direct set is not needed
        h = (chain.get("hops") or [{}])[0]
        return "" if str(h.get("ref") or "") or effective_pool(h, nodes) else NO_DIRECT
    if not direct_set_sids(data, nodes):
        return NO_DIRECT
    if chain is None:
        return "главный узел 2 ещё не создан" if target == 2 else "главный узел ещё не создан"
    return ""


def direct_set_view(data: Optional[dict], nodes=(), servers: Optional[dict] = None, probe: Optional[dict] = None
                    ) -> dict:
    """The direct set for the windows / the web UI: {"set" (its id or None), "name", "items": [{"sid", "name",
    "host", "port", "mode" auto | manual, "ok" (the last probe: True / False / None - not asked), "ms", "error",
    "at" (epoch s of that probe)}], "total", "manual", "alive" (members whose last probe passed; None - no probe
    yet), "problem" (NO_DIRECT when empty), "warning" (DIRECT_FEW: fewer than 2 alive)}. `servers` - {sid: (host,
    port)}, `probe` - the state of vless2socks.direct_probe ({"results": {sid: {"ok", "ms", "error", "at"}}})."""
    s = direct_set(data)
    results = (probe or {}).get("results") if isinstance((probe or {}).get("results"), dict) else {}
    items: list[dict] = []
    for sid in _clean_pool((s or {}).get("proxies")):
        node = _node(nodes, sid) or {}
        hp = (servers or {}).get(sid) or ("", 0)
        r = results.get(sid) if isinstance(results.get(sid), dict) else {}
        items.append({"sid": sid, "name": str(node.get("name") or sid), "host": str(hp[0] or ""),
                      "port": _int(hp[1]), "mode": direct_set_mode(data, sid),
                      "ok": r.get("ok") if isinstance(r.get("ok"), bool) else None,
                      "ms": _int(r.get("ms")) or None, "error": str(r.get("error") or ""),
                      "at": r.get("at") if isinstance(r.get("at"), (int, float)) else None})
    probed = any(i["ok"] is not None for i in items)
    alive = sum(1 for i in items if i["ok"] is True) if probed else None
    live = len(items) if alive is None else alive + sum(1 for i in items if i["ok"] is None)
    return {"set": (s or {}).get("id"), "name": str((s or {}).get("name") or DIRECT_SET_NAME), "items": items,
            "total": len(items), "manual": sum(1 for i in items if i["mode"] == DIRECT_MANUAL), "alive": alive,
            "problem": "" if items else NO_DIRECT, "warning": DIRECT_FEW if items and live < 2 else ""}


def main_hop1_user_sets(data: Optional[dict], chain: Optional[dict] = None) -> list[str]:
    """The favorites sets the USER chose for hop 1 of the main node (decision of the user 17.11.2026: "разрешить ему
    свой набор избранного") - kept as they are: never rebound to the direct set on a refresh / restart / migration;
    auto-pick, failover and the "→ next" button walk them. [] - hop 1 has no sets or only the direct set (the
    DEFAULT: hop 1 then follows the direct set, _direct_hop1)."""
    chain = system_tun_chain(data) if chain is None else chain
    hops = (chain or {}).get("hops") or []
    if not hops or not isinstance(hops[0], dict):
        return []
    ids = hop_sets(hops[0])
    d = direct_set(data)
    if not ids or (d is not None and ids == [d.get("id")]):
        return []
    return ids


def _direct_hop1(data: dict, chain: dict, nodes=()) -> bool:
    """The DEFAULT of hop 1 of the main node: a hop with NO sets is bound to the direct set (the same for a hop
    bound to the direct set alone): "sets" = [the set], the current proxy is a member (a running one first; a
    stranger is replaced, the lock does not hold it), the pool = the members. A hop on sets the user chose
    (main_hop1_user_sets) / a group hop / no direct set - untouched. True - changed."""
    s = direct_set(data)
    hops = chain.get("hops") or []
    if s is None or not hops or hops[0].get("kind") != "proxy" or hops[0].get("pool_source"):
        return False
    if main_hop1_user_sets(data, chain):
        return False
    h = hops[0]
    before = json.dumps(h, sort_keys=True, default=str)
    members = direct_set_sids(data, nodes)
    if members and str(h.get("ref") or "") not in members:
        running = [x for x in members if (_node(nodes, x) or {}).get("running")]
        h["ref"] = (running or members)[0]
    ref = str(h.get("ref") or "")
    if h.get("type") and h["type"] != DIRECT_SET_TYPE:
        h["type"] = DIRECT_SET_TYPE
    _store_sets(h, [s["id"]])
    h["auto"] = True
    # the same pool sync_sets computes for a hop bound to the set (no flip-flop between the two writers)
    h["pool"] = _clean_pool(([ref] if ref else []) + set_union(data, [s["id"]], nodes, types=[DIRECT_SET_TYPE]))
    return json.dumps(h, sort_keys=True, default=str) != before


def ensure_system_tun_chain(
    data: dict,
    nodes=(),
    port: Optional[int] = None,
    enabled: Optional[bool] = None,
    create: bool = True,
    slot: int = 1,
    mode: Optional[str] = None,
    entry_sets: Optional[Iterable[str]] = None,
    exit_sets: Optional[Iterable[str]] = None,
) -> tuple[Optional[dict], bool]:
    """The chain of the main node (slot 1 or slot 2): made on the first switch-on (`enabled` and `create`; once,
    never removed when the option goes off), its port follows the setting (`port`), slot 1 stays first and slot 2
    stays right after slot 1.
    - In `manual` mode: hop 1 is auto-picked by default from the service set "Главный узел - прямые" (direct_set).
      For slot 1 an empty direct set creates no chain (NO_DIRECT); for slot 2 falls back to available proxies.
    - In managed modes (`triple_vless_awg`, `triple_awg_awg`, `dual_awg_dual_awg`): creates the chain even when
      `direct_set` is empty (as long as entry nodes exist for the mode), applies `apply_system_tun_mode`, and does
      NOT call `_direct_hop1`.
    Returns (the chain or None, changed)."""
    slot = 2 if slot == 2 else 1
    if port is None:
        if slot == 2:
            try:
                port = system_tun_port(slot=2)
            except TypeError:
                port = int(_system_tun_setting()["port2"])
        else:
            port = system_tun_port()
    if enabled is None:
        enabled = main2_enabled() if slot == 2 else system_tun_on()
    if mode is None:
        mode = system_tun_mode(slot)
    mode = _norm_managed_mode(mode, DEFAULT_MAIN_MODE)
    if entry_sets is None or exit_sets is None:
        def_en, def_ex = system_tun_mode_sets(slot)
        if entry_sets is None:
            entry_sets = def_en
        if exit_sets is None:
            exit_sets = def_ex
    managed = mode != MAIN_MODE_MANUAL
    port = int(port)
    changed = False
    if not managed and enabled and create:
        _set, changed = ensure_direct_set(data)
    chain = system_tun_chain(data, slot=slot)
    if chain is None:
        if not (enabled and create):
            return None, False
        if managed:
            spec = MAIN_MODE_SPECS[mode]
            entry_cands, _ = _mode_candidates(
                data, nodes, spec["entry_proto"], entry_sets,
                prefer_direct=(spec["entry_proto"] == DIRECT_SET_TYPE),
            )
            entry_cands = [s for s in entry_cands if not watcher_hold(s)]
            if spec["entry_proto"] in RESERVE_PROTOS:
                other_res = _reserved_by_other_chains(data, None)
                entry_cands = [s for s in entry_cands if s not in other_res]
            if not entry_cands:
                return None, changed
            healthy = [
                s for s in entry_cands
                if (_node(nodes, s) or {}).get("running") and (_node(nodes, s) or {}).get("healthy") is True
            ]
            running = [s for s in entry_cands if (_node(nodes, s) or {}).get("running")]
            if slot == 2:
                c1 = system_tun_chain(data, slot=1)
                c1_ref = str(((c1 or {}).get("hops") or [{}])[0].get("ref") or "") if c1 else ""
                diff_healthy = [s for s in healthy if s != c1_ref]
                diff_running = [s for s in running if s != c1_ref]
                diff_all = [s for s in entry_cands if s != c1_ref]
                ref = (diff_healthy or healthy or diff_running or running or diff_all or entry_cands)[0]
            else:
                ref = (healthy or running or entry_cands)[0]
            first = {"kind": "proxy", "ref": ref, "type": spec["entry_proto"], "auto": True, "pool": [ref]}
        else:
            members = direct_set_sids(data, nodes)
            if not members:
                if slot == 1:
                    return None, changed
                vless_sids = [str(n.get("sid") or "") for n in (nodes or ())
                              if isinstance(n, dict) and n.get("sid") and str(n.get("proto") or "") == DIRECT_SET_TYPE]
                any_sids = [str(n.get("sid") or "") for n in (nodes or ()) if isinstance(n, dict) and n.get("sid")]
                members = vless_sids or any_sids
                if not members:
                    return None, changed
            running = [s for s in members if (_node(nodes, s) or {}).get("running")]
            if slot == 2:
                c1 = system_tun_chain(data, slot=1)
                c1_ref = str(((c1 or {}).get("hops") or [{}])[0].get("ref") or "") if c1 else ""
                diff_running = [s for s in running if s != c1_ref]
                diff_all = [s for s in members if s != c1_ref]
                ref = (diff_running or running or diff_all or members)[0]
            else:
                ref = (running or members)[0]
            first = {"kind": "proxy", "ref": ref, "auto": True, "pool": [ref]}
        taken = {c.get("name", "") for c in data.get("chains", [])}
        base_name = SYSTEM_TUN_2_NAME if slot == 2 else SYSTEM_TUN_NAME
        svc = SERVICE_SYSTEM_TUN_2 if slot == 2 else SERVICE_SYSTEM_TUN
        chain = new_chain(data, hops=[first], name=_free_name(base_name, taken), auto=True)
        chain.update(named=True, owner="", service=svc)
        changed = True
    if managed:
        changed = apply_system_tun_mode(
            data, chain, nodes, mode=mode, entry_sets=entry_sets, exit_sets=exit_sets, slot=slot
        ) or changed
    else:
        changed = _direct_hop1(data, chain, nodes) or changed
    if chain.get("port") != port:
        chain["port"] = port
        changed = True
    for c in data.get("chains", []):            # no other chain on the main node's port (allocated again)
        if c is not chain and c.get("port") in (port, http_port(port)):
            c["port"] = 0
            changed = True
    chains = data.get("chains", [])
    target_idx = 1 if (slot == 2 and chains and main_slot(chains[0]) == 1) else 0
    if chains and (target_idx >= len(chains) or chains[target_idx] is not chain):
        if chain in chains:
            chains.remove(chain)
        chains.insert(min(target_idx, len(chains)), chain)
        changed = True
    return chain, changed


def _entry_refs(chain: dict) -> list[str]:
    """The proxies whose node processes a chain dials out of the PC through NOW: hop 1 (and the bridge of every
    failover unit) and the socket hops 2..N - only the current refs, never the auto-pick candidates."""
    out: list[str] = []
    for _uid, sid in _unit_refs(chain):
        if sid not in out:
            out.append(sid)
    for h in [(chain.get("hops") or [{}])[0]] + _sub_hops(chain):   # parallel bridges of hop 1 of every unit
        for sid in hop_parallel_nodes(h):
            if sid not in out:
                out.append(sid)
    for h in (chain.get("hops") or [])[1:]:
        if isinstance(h, dict) and hop_socket(h) and h.get("ref") and str(h["ref"]) not in out:
            out.append(str(h["ref"]))
    return out


def tun_held_sids(data: Optional[dict]) -> set[str]:
    """The proxies another chain (not the main node, not a reserve node, not "Напрямую, мимо TUN") holds NOW as its
    entry (_entry_refs: hop 1 / the bridge of a failover unit / a socket hop) - they dial their servers through the
    system TUN = through the main node (decision of the user 17.11.2026), so they are never direct only because the
    main node COULD pick them; the main node does not pick them either (bridge_taken: a favorites hop 1 never shares
    a bridge). Reserve chains never block the main node's direct auto-pick even when tun_bypass is off."""
    out: set[str] = set()
    for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
        if isinstance(c, dict) and not is_reserve_chain(c) and not tun_bypass(c):
            out.update(_entry_refs(c))
    return out


def system_tun_current_sids(data: Optional[dict]) -> list[str]:
    """The proxies the main node(s) ride NOW: hop 1 (+ parallel entries, + the bridges of failover units) and socket
    hops 2..N of both Main 1 and Main 2 (when present). They go out directly ALWAYS - through the TUN they would loop
    into v2s-system; the host rebinds such a node at once (gui.VlessApp._system_tun_rebind: no restart gap)."""
    out: list[str] = []
    for chain in system_tun_chains(data):
        for sid in _entry_refs(chain):
            if sid not in out:
                out.append(sid)
    return out


def system_tun_primary_sids(data: Optional[dict]) -> list[str]:
    """Primary entry refs of the main node(s) (unit refs + socket hops 2..N, EXCLUDING hop-1 parallel reserve nodes).
    Used by gui._system_tun_rebind so only live primary bridges stay warm across switch-on while parallel reserves
    always rebind immediately to bin/xray-direct.exe (never staying blocked on bin/xray.exe under LeakGuard)."""
    out: list[str] = []
    for chain in system_tun_chains(data):
        for _uid, sid in _unit_refs(chain):
            if sid and sid not in out:
                out.append(sid)
        for h in (chain.get("hops") or [])[1:]:
            if isinstance(h, dict) and hop_socket(h) and h.get("ref"):
                sid = str(h["ref"])
                if sid not in out:
                    out.append(sid)
    return out


def system_tun_direct_sids(
    data: Optional[dict],
    nodes=(),
    *,
    get: Optional[Callable[..., Any]] = None,
    setting: Optional[dict] = None,
) -> list[str]:
    """The proxies of the main node(s) (Main 1 and Main 2 when present) that dial their servers DIRECTLY through
    the physical adapter (sendThrough = its IP), so neither Main Node ever loops into v2s-system:
    - current hop 1 (+ parallel entries), unit bridges and socket hops 2..N (system_tun_current_sids) - always;
    - auto-pick candidates of those hops (excluding tun_held_sids held by other chains).
    In managed modes (`mode != "manual"`), hop 1 is NOT restricted to the VLESS direct_set (includes `ref`,
    `parallel`, and `pool` of hop 1 directly). Empty - no main node."""
    chains = system_tun_chains(data)
    if not chains:
        return []
    st = _norm_system_tun_setting(setting, get) if setting is not None else None
    direct_members = set(direct_set_sids(data, nodes))
    out: list[str] = []
    chain_meta: list[tuple[dict, bool, Optional[set[str]]]] = []
    for chain in chains:
        slot = main_slot(chain) or 1
        mode = (
            _norm_managed_mode(st.get("mode2" if slot == 2 else "mode"), DEFAULT_MAIN_MODE)
            if st is not None else system_tun_mode(slot, get=get)
        )
        managed = mode != MAIN_MODE_MANUAL
        own_sets = bool(main_hop1_user_sets(data, chain))
        members = None if (own_sets or managed) else direct_members
        chain_meta.append((chain, own_sets, members))
        first_h0 = (chain.get("hops") or [{}])[0] if (chain.get("hops") or []) else {}
        first = str((first_h0 or {}).get("ref") or "")
        for sid in _entry_refs(chain):
            if is_carrier_ref(sid):
                continue
            if (members is None or sid != first or sid in members) and sid not in out:
                out.append(sid)
        # When Main rides over @reserve/@reserve2, Reserve hop-0 entries must stay direct (bypass TUN).
        if isinstance(first_h0, dict) and is_carrier_hop(first_h0):
            cref_list = [first] + [s for s in hop_parallel(first_h0) if s in RESERVE_IDS]
            for cref in cref_list:
                rslot = slot_of_id(cref)
                if not rslot:
                    continue
                rc = reserve_chain(data, rslot)
                if isinstance(rc, dict) and not reserve_rides_main(rc):
                    for sid in _entry_refs(rc):
                        if sid and not is_carrier_ref(sid) and sid not in out:
                            out.append(sid)
    held = tun_held_sids(data) - set(out)

    def add(sid: str, only: Optional[set] = None) -> None:
        if sid and sid not in out and sid not in held and (only is None or sid in only):
            out.append(sid)

    def candidates(h: Optional[dict], only: Optional[set] = None) -> None:
        if isinstance(h, dict) and h.get("kind") == "proxy" and hop_auto(h):
            for sid in effective_pool(h, nodes):
                add(sid, only)

    for chain, own_sets, members in chain_meta:
        hops = chain.get("hops") or []
        if hops:
            candidates(hops[0], members)
        if own_sets:
            # ... and the members of the direct set: the fallback of hop 1 when the user's sets are all dead (17.11.2026)
            for sid in direct_set_sids(data, nodes):
                add(sid)
        for h in _sub_hops(chain):
            candidates(h)
        for h in hops[1:]:
            if hop_socket(h):
                candidates(h)
    return out


def tun_bypass(chain: Optional[dict], default: Optional[bool] = None) -> bool:
    """"Напрямую, мимо TUN" (build/system_tun_brief.md, addendum 16.11.2026): the chain's hops and the bridges of
    its hop 1 go out directly (bin/xray-direct.exe + the physical IP) while the System TUN is on. The main node -
    always; an On-Bridge chain in "Главный ∥ мост" (parallel_main) - always too: its bridge path must not ride the
    main node, it is the second path next to it. A bridgeless On-Bridge chain riding "@main" goes through the Main
    Node TUN directly, so never tun_bypass. `default` - as parallel_main."""
    if is_bridgeless_onbridge(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") in MAIN_CARRIER_IDS:
        return False
    return bool(is_system_tun(chain) or (chain or {}).get("tun_bypass") is True or parallel_main(chain, default))


#: settings.json: "Главный ∥ мост" of the service On-Bridge chains without their own "parallel_main" (17.11.2026)
PARALLEL_MAIN_DEFAULT_KEY = "parallel_main_default"


def parallel_main_default(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "parallel_main_default" (False by default and when the settings cannot be read)."""
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            return False
    try:
        return get(PARALLEL_MAIN_DEFAULT_KEY, False) is True
    except Exception:
        return False


def parallel_main(chain: Optional[dict], default: Optional[bool] = None) -> bool:
    """"Главный ∥ мост" (active-active, 17.11.2026): the service On-Bridge chain's node reaches its server through
    the main node (System TUN socket) AND the current bridge at once (round robin in the front, chain_front), no
    switching between them; a change of the bridge changes only the bridge participant. Any chain but the main node
    (18.11.2026: an ordinary chain with a locked exit node too - chains_failover.solo_front). The chain's own
    "parallel_main" (true / false) wins; no key - `default` (None: settings "parallel_main_default"), which is the
    default of the service On-Bridge chains only (an ordinary chain without its own value - off)."""
    if not chain or is_system_tun(chain):
        return False
    if is_bridgeless_onbridge(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") in MAIN_CARRIER_IDS:
        return False
    own = chain.get("parallel_main")
    if isinstance(own, bool):
        return own
    if not is_service(chain):
        return False
    return bool(parallel_main_default() if default is None else default)


def parallel_main_source(chain: Optional[dict]) -> str:
    """"chain" - the chain has its own "parallel_main"; "default" - it follows settings "parallel_main_default"."""
    return "chain" if isinstance((chain or {}).get("parallel_main"), bool) else "default"


def set_parallel_main(data: dict, cid: str, on: Optional[bool], default: Optional[bool] = None) -> dict:
    """Switch "Главный ∥ мост" of a chain: True / False - stored explicitly (beats the default), None - back to
    settings "parallel_main_default" (the key removed). Any chain (18.11.2026) but the main node. KeyError - no such
    chain; ValueError - the main node.
    On for a chain whose exit node rides another chain (exit_route, chain-29 -> its On-Bridge chain-19): the two
    paths run in THAT chain's front (the node's one session to its server), so that chain is switched on too when it
    is off (its own true); off never touches it (other chains may ride the same node). `default` - as
    parallel_main."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if is_system_tun(chain):
        raise ValueError("«Главный ∥ мост» - не для главного узла")
    if on is True:
        why = _main_reach_problem(data, chain)     # a reserve chain the main node reaches (directly / through Rk)
        if why:
            raise ValueError(why)
    if on is None:
        chain.pop("parallel_main", None)
    else:
        chain["parallel_main"] = bool(on)
    if on is True:
        route = exit_route(data, chain)
        if route is not None and not parallel_main(route, default):
            route["parallel_main"] = True
    return chain


def set_tun_bypass(data: dict, cid: str, on: bool, default: Optional[bool] = None) -> dict:
    """Switch "Напрямую, мимо TUN" of a chain (the main node: always on - refused; a chain in "Главный ∥ мост" -
    its own or by settings "parallel_main_default" (`default`, as parallel_main): always on while that mode is on -
    turning it off is refused). KeyError - no such chain."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if is_system_tun(chain):
        raise ValueError("главный узел и так идёт напрямую")
    if on and is_bridgeless_onbridge(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") in MAIN_CARRIER_IDS:
        raise ValueError("цепочка без моста идёт через Главный узел (TUN) — сначала переключите на Резервный узел или верните мост")
    if not on and parallel_main(chain, default):
        raise ValueError("в режиме «Главный ∥ мост» цепочка всегда идёт напрямую - сначала выключите его")
    if not on:
        why = _main_reach_problem(data, chain)
        if why:
            raise ValueError(why)
    if on:
        chain.pop("through_main", None)
        chain["tun_bypass"] = True
    else:
        chain.pop("tun_bypass", None)
        if is_reserve_chain(chain):
            chain["through_main"] = True
    return chain


def through_main_blockers(
    data: Optional[dict],
    chain: Optional[dict],
    nodes=(),
    node_flags: Iterable[str] = (),
    explicit_send: Iterable[str] = (),
    awg_bound: bool = False,
    systun_enabled: Optional[bool] = None,
    tun_state: str = "running",
    default: Optional[bool] = None,
    apps_data=None,
) -> list[dict]:
    """Explain everything preventing `chain` from going sequentially through the Main Node TUN.
    Returns list of dicts `{"code": str, "text": str, "fixable": bool, ...}` (empty for Main Node itself)."""
    if not isinstance(chain, dict) or is_system_tun(chain):
        return []
    out: list[dict] = []
    enabled = system_tun_on() if systun_enabled is None else bool(systun_enabled)
    if not enabled:
        out.append({
            "code": "systun_off",
            "text": "Главный узел (System TUN) выключен",
            "fixable": True,
        })
    if str(tun_state or "").strip().lower() == "stopped":
        out.append({
            "code": "tun_stopped",
            "text": "системный адаптер TUN (v2s-system) остановлен",
            "fixable": True,
        })
    if parallel_main(chain, default):
        out.append({
            "code": "parallel_main_on",
            "text": "включён режим «Параллельный Главный узел»",
            "fixable": True,
        })
    if chain.get("tun_bypass") is True and not (
        is_bridgeless_onbridge(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") in MAIN_CARRIER_IDS
    ):
        out.append({
            "code": "tun_bypass_on",
            "text": "у цепочки включён прямой режим (мимо TUN)",
            "fixable": True,
        })

    bypass_flags = {str(s or "").strip() for s in (node_flags or ()) if str(s or "").strip()}
    for n in nodes or ():
        if isinstance(n, dict) and n.get("tun_bypass") is True and n.get("sid"):
            bypass_flags.add(str(n["sid"]).strip())
    explicit_set = {str(s or "").strip() for s in (explicit_send or ()) if str(s or "").strip()}
    main_sids = set(system_tun_current_sids(data))

    entry_sids: list[str] = []
    hops = chain.get("hops") or []
    h0 = hops[0] if hops and isinstance(hops[0], dict) else None
    if h0 is not None:
        if h0.get("kind") == "proxy" and not is_carrier_hop(h0):
            ref = str(h0.get("ref") or "").strip()
            if ref:
                entry_sids.append(ref)
        elif h0.get("kind") == "group" and apps_data is not None:
            sub = _group_sub(apps_data, str(h0.get("ref") or ""))[2]
            for x in (sub or {}).get("proxies") or []:
                sx = str(x or "").strip()
                if sx and sx not in entry_sids:
                    entry_sids.append(sx)

    for sid in entry_sids:
        if sid in bypass_flags:
            out.append({
                "code": "node_tun_bypass",
                "text": "у прокси звена 1 включён собственный флаг «мимо TUN»",
                "fixable": True,
                "sid": sid,
            })
        if sid in main_sids:
            out.append({
                "code": "main_conflict",
                "text": "прокси звена 1 совпадает с текущим прокси Главного узла",
                "fixable": True,
                "sid": sid,
            })
        node = _node(nodes, sid)
        proto = str((node or {}).get("proto") or (h0.get("type") if h0 else "") or "").strip().lower()
        if awg_bound and proto == "amneziawg":
            out.append({
                "code": "awg_bound",
                "text": "AmneziaWG привязан к физическому интерфейсу (awg_bind_interface)",
                "fixable": False,
                "sid": sid,
            })
        if sid in explicit_set:
            out.append({
                "code": "explicit_send_through",
                "text": "у прокси звена 1 вручную задан sendThrough",
                "fixable": False,
                "sid": sid,
            })

    why = _main_reach_problem(data, chain)
    if why:
        out.append({
            "code": "reserve_cycle",
            "text": why,
            "fixable": False,
        })
    return out


def set_through_main(
    data: dict,
    cid: str,
    on: bool,
    default: Optional[bool] = None,
    ensure_auto: bool = True,
) -> dict:
    """Switch sequential routing through the Main Node TUN ("Through Главный TUN").
    - on=True: refuses Main Node and reserve cycles (_main_reach_problem); turns off parallel_main
      explicitly (beats parallel_main_default on service chains); clears tun_bypass; sets auto=True
      when ensure_auto is True.
    - on=False: enables direct mode (tun_bypass=True) without disturbing parallel_main."""
    chain = find(data, cid)
    if chain is None:
        raise KeyError(cid)
    if is_system_tun(chain):
        raise ValueError("главный узел и так идёт напрямую")
    if on:
        why = _main_reach_problem(data, chain)
        if why:
            raise ValueError(why)
        if parallel_main(chain, default):
            chain["parallel_main"] = False
        chain.pop("tun_bypass", None)
        if is_reserve_chain(chain):
            chain["through_main"] = True
        if ensure_auto:
            chain["auto"] = True
    else:
        chain.pop("through_main", None)
        chain["tun_bypass"] = True
    return chain


def _chain_sids(chain: dict, nodes=()) -> list[str]:
    """The proxies a chain "Напрямую, мимо TUN" runs NOW: the ref of each proxy hop (the bridge of a service chain,
    the node of it) and the bridge of each failover unit - not the auto-pick candidates (17.11.2026: a candidate -
    e.g. every bridge of the group 🌉 Bridge - would take the other chains' bridges past the main node; a candidate
    the chain switches to becomes direct on the next tick of the host)."""
    out: list[str] = []
    for h in list(chain.get("hops") or []) + _sub_hops(chain):
        if isinstance(h, dict) and h.get("kind") in HOP_KINDS:
            own = [str(h.get("ref") or "")] if h.get("kind") == "proxy" and not is_carrier_hop(h) else []
            for sid in own + hop_parallel_nodes(h):                     # + its parallel reserve nodes
                if sid and sid not in out:
                    out.append(sid)
    for _uid, sid in _unit_refs(chain):
        if sid not in out:
            out.append(sid)
    return out


def tun_direct_plan(data: Optional[dict], nodes=(), node_flags: Iterable[str] = (),
                    *, setting: Optional[dict] = None) -> dict[str, list]:
    """{sid: [(kind, id), ...]} of every proxy that goes out directly while the System TUN is on: ("main", sid) -
    the main node (system_tun_direct_sids: its current hop 1 / unit bridges / socket hops + its auto-pick candidates
    no other chain holds), ("node", sid) - the node's own flag (`node_flags`: sids with instances.json
    "tun_bypass"), ("chain", chain id) - the current hops / bridges of a chain with "tun_bypass" (_chain_sids).
    Every other node - also a bridge of an On-Bridge chain that is in the direct set - goes through the TUN = through
    the main node (17.11.2026)."""
    plan: dict[str, list] = {}

    def add(sid: str, why: tuple) -> None:
        if sid and why not in plan.setdefault(sid, []):
            plan[sid].append(why)

    for sid in system_tun_direct_sids(data, nodes, setting=setting):
        add(sid, ("main", sid))
    for sid in node_flags or ():
        add(str(sid), ("node", str(sid)))
    for c in (data or {}).get("chains", []):
        if not isinstance(c, dict) or is_system_tun(c):
            continue
        rslot = reserve_slot(c)
        if rslot:
            rsv_on = parallel_nodes_enabled() if rslot == 1 else reserve_settings(rslot)["enabled"]
            explicit_through_main = (
                (c.get("through_main") is True or c.get("tun_bypass") is False)
                and not parallel_main(c)
            )
            if rsv_on and not explicit_through_main:
                for sid in _chain_sids(c, nodes):
                    add(sid, ("chain", str(c.get("id") or "")))
            continue
        if tun_bypass(c):
            for sid in _chain_sids(c, nodes):
                add(sid, ("chain", str(c.get("id") or "")))
    return plan


def _resolve_a(host: str) -> list[str]:
    host = str(host or "").strip().strip("[]")
    if not host:
        return []
    try:
        import ipaddress
        ip = ipaddress.ip_address(host)
        return [str(ip)] if ip.version == 4 else []
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return []
    out: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in out:
            out.append(ip)
    return out


def leakguard_state(data: Optional[dict], setting: dict, servers: dict, xray: str = "",
                    resolve: Optional[Callable[[str], list]] = None, nodes=(), node_flags: Iterable[str] = (),
                    direct_xray: str = "", probe: Optional[bool] = None) -> dict:
    """runtime/system_tun.json for LeakGuard (build/system_tun_brief.md 6; system_tun.write_leakguard_state adds
    "updated"): `setting` - settings "system_tun" (normalized), `servers` - {sid: (host, port)} of the proxies
    (from their links), `resolve(host) -> [IPv4]` (default: A records now). "current" - hop 1 of the main node
    now, "pool" - system_tun_direct_sids (the hops of the main node), each with its IPs; "direct_xray" - the copy
    of xray the direct nodes run, "direct" - the white list (tun_direct_plan): {"kind": main|node|chain, "id",
    "name", "socket" (the local port of the node / the chain front), "sid", "host", "port", "ips"} per proxy and
    reason. "probe" - [{"sid", "host", "port", "ips"}] of every candidate of the direct probe
    (direct_probe_candidates: every VLESS proxy - what bin/xray-direct.exe dials while probing), written while
    `probe` (default: setting "enabled") - ALSO when the direct set is empty and "enabled" is false, so that
    LeakGuard can let the probe through and the set can fill."""
    resolve = resolve or _resolve_a
    active_slot = 2 if (setting.get("main2_enabled") and setting.get("tun_slot") == 2) else 1
    chain = system_tun_chain(data, slot=active_slot) or system_tun_chain(data, slot=1)
    active_port = int(setting.get("port2") or 0) if active_slot == 2 else int(setting.get("port") or 0)
    cache: dict[str, list] = {}

    def item(sid: str, *, with_proto: bool = True) -> Optional[dict]:
        hp = servers.get(sid)
        if not hp:
            return None
        host, port = str(hp[0] or ""), int(hp[1] or 0)
        if host not in cache:
            try:
                cache[host] = sorted(set(resolve(host) or []))
            except Exception:
                cache[host] = []
        row = {"sid": sid, "host": host, "port": port, "ips": list(cache[host])}
        if with_proto:
            node = _node(nodes, sid) or {}
            row["proto"] = str(node.get("proto") or "")
        return row

    cur_sid = str(((chain or {}).get("hops") or [{}])[0].get("ref") or "") if chain else ""
    pool = [x for x in (item(s) for s in system_tun_direct_sids(data, nodes, setting=setting)) if x is not None]
    direct: list[dict] = []
    for sid, whys in tun_direct_plan(data, nodes, node_flags, setting=setting).items():
        it = item(sid)
        if it is None:
            continue
        node = _node(nodes, sid) or {}
        for kind, ident in whys:
            if kind == "chain":
                c = find(data or {}, ident) or {}
                name, sock = str(c.get("name") or ident), int(c.get("port") or 0)
            else:
                name, sock = str(node.get("name") or sid), _node_port(node) if node else 0
            direct.append({"kind": kind, "id": ident, "name": name, "socket": sock, "sid": sid,
                           "host": it["host"], "port": it["port"], "ips": list(it["ips"]),
                           "proto": it["proto"]})
    # an empty direct set: the main node and the TUN are not up - LeakGuard keeps the rules of the option off
    return {"version": 1, "enabled": bool(setting.get("enabled")) and chain is not None and bool(
        pool or not system_tun_problem(data, nodes, slot=main_slot(chain) or 1, setting=setting)),
            "port": active_port, "tun_name": str(setting.get("tun_name") or ""),
            "chain": str((chain or {}).get("id") or ""), "xray": str(xray or ""),
            "current": item(cur_sid) if cur_sid else None, "pool": pool,
            "direct_xray": str(direct_xray or ""), "direct": direct,
            "probe": [x for x in (item(s, with_proto=False) for s in direct_probe_candidates(nodes)) if x is not None]
            if (bool(setting.get("enabled")) if probe is None else probe) else []}


# ── links from the mod "apps" ──
def _app_chain_uses(apps_data) -> list[tuple[dict, dict, list]]:
    out = []
    for inst in (apps_data or {}).get("instances", []) if isinstance(apps_data, dict) else []:
        for app in inst.get("apps", []) or []:
            for sub in app.get("subs", []) or []:
                if sub.get("proto") == CHAIN_SUB:
                    out.append((inst, app, list(sub.get("proxies") or [])))
    return out


def users(apps_data, cid: str) -> list[str]:
    """Who uses the chain: "Приложение1 › Discord" for every application with it in its chain subgroup."""
    out: list[str] = []
    for inst, app, ids in _app_chain_uses(apps_data):
        if cid in ids:
            label = f"{inst.get('name', '')} › {app.get('name') or app.get('sys', '')}"
            if label not in out:
                out.append(label)
    return out


def app_users(apps_data, cid: str) -> list[tuple[str, str]]:
    """(app sys, "Приложение1 › Discord") of every application with the chain in its chain subgroup."""
    out: list[tuple[str, str]] = []
    for inst, app, ids in _app_chain_uses(apps_data):
        if cid in ids:
            item = (str(app.get("sys") or ""), f"{inst.get('name', '')} › {app.get('name') or app.get('sys', '')}")
            if item not in out:
                out.append(item)
    return out


def service_for_apps(chain: Optional[dict], nodes=()) -> bool:
    """A service On-Bridge chain of a WireGuard node (NODE_LIST proto, else the stored hop type). Since 09.11.2026
    (clones) an application takes ANY service chain as its clone; this tells the WireGuard ones apart."""
    if not is_service(chain):
        return False
    sid = str(chain.get("node") or "")
    proto = str((_node(nodes, sid) or {}).get("proto") or "")
    if not proto:
        hops = chain.get("hops") or []
        proto = str(hops[-1].get("type") or "") if len(hops) > 1 else ""
    return proto == "wireguard"


def chain_holders(data: dict, apps_data, cid: str, nodes=(), own_app: str = "") -> list[str]:
    """Who holds the chain besides the application `own_app`: "Приложение1 › Discord" of other applications, and
    "цепочка <name>" of other chains that ride it (a hop whose node rides this chain - NODE chain_bridge)."""
    out = [label for sys_, label in app_users(apps_data, cid) if sys_ != own_app]
    for c in (data or {}).get("chains", []):
        if c.get("id") == cid:
            continue
        for h in c.get("hops") or []:
            if h.get("kind") != "proxy":
                continue
            cb = chain_bridge_of(_node(nodes, str(h.get("ref") or "")))
            own_node = is_service(c) and h.get("ref") == c.get("node")
            if cb and cb.get("chain") == cid and not own_node:
                label = f"цепочка {c.get('name') or c.get('id')}"
                if label not in out:
                    out.append(label)
    return out


def app_chain_problem(data: dict, apps_data, cid: str, app_sys: str = "", nodes=()) -> str:
    """Why the application `app_sys` may not take the chain ("" - may; "нет такой цепочки"). Any chain may be
    taken: a service On-Bridge chain is given to the application as its CLONE (clone_chain, decision of the user
    09.11.2026) - the original itself is never put into an application."""
    chain = find(data, cid)
    if chain is None:
        return "нет такой цепочки"
    return ""                               # a service chain is given to an application as its clone (clone_chain)


def needed(data: dict, apps_data) -> list[str]:
    """Chains to keep up, in data order: the `auto` ones + those marked `telegram_proxy` + those in a chain subgroup
    of an application of an instance with `auto`, while the apps Watcher is on."""
    used: set[str] = set()
    if isinstance(apps_data, dict) and apps_data.get("watcher"):
        for inst, _app, ids in _app_chain_uses(apps_data):
            if inst.get("auto", True):
                used.update(ids)
    tun1_on: Optional[bool] = None
    tun2_on: Optional[bool] = None
    out: list[str] = []
    for c in (data or {}).get("chains", []):
        ms = main_slot(c)
        if ms == 1:
            # the main node (17.11.2026, decision of the user): kept up - its failover units pick and probe their
            # bridges - ALSO while the option is off ("off" = no TUN / system routes, gui VlessApp._system_tun_tick),
            # so that the switch-on puts the TUN over an already found live unit at once (no restart, no killswitch
            # / blackhole wait); only while hop 1 has a proxy: the direct set (the default) / the user's sets (else
            # NO_DIRECT - nothing to keep warm)
            if tun1_on is None:
                tun1_on = not system_tun_problem(data, slot=1)
            if tun1_on:
                out.append(c["id"])
            continue
        if ms == 2:
            if tun2_on is None:
                tun2_on = main2_enabled() and not system_tun_problem(data, slot=2)
            if tun2_on:
                out.append(c["id"])
            continue
        k = reserve_slot(c)
        if k:
            # the reserve nodes (18.11.2026): kept up while their switch is on ("parallel_nodes"; slot 2 - AND
            # "reserve2" "enabled") and they have a hop (other chains' levels dial the port); off - stopped and
            # hidden, never removed
            if c.get("hops") and (parallel_nodes_enabled() if k == 1 else reserve_settings(k)["enabled"]):
                out.append(c["id"])
            continue
        if c.get("auto") or c.get("telegram_proxy") is True or c.get("id") in used:
            out.append(c["id"])
    return out


#: start tiers of the nodes the chains need (startup order): hop 1 candidates / bridges, other hops, exit nodes
TIER_HOP1, TIER_HOP, TIER_EXIT = 0, 1, 2

#: Lean startup (16.11.2026, SYSTEM_PROFILE_SPEC.md 27.7): the Watcher keeps up (and starts at program start) only
#: the nodes the chains use NOW - the ref / pref of every hop and unit, the node of a service chain, the exits riding
#: a chain - plus LEAN_RESERVE_KEY spare candidates per chain from its pools, not every proxy of every pool / set.
#: The chains mod starts the next stopped candidates itself when no running one works (on-demand start).
LEAN_KEY = "lean_startup"
LEAN_RESERVE_KEY = "chains_bridge_reserve"
DEFAULT_LEAN_RESERVE = 1
MAX_LEAN_RESERVE = 10
#: candidates the chains mod starts per round when its running pool is empty / silent (lean only)
ON_DEMAND_START = 2


def lean_reserve(get: Optional[Callable[..., Any]] = None) -> Optional[int]:
    """The spare candidates per chain while the lean startup is on (0..MAX_LEAN_RESERVE), None - off (the Watcher
    keeps up every pool / set member, as before 16.11.2026)."""
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    try:
        if get(LEAN_KEY, True) is False:
            return None
        raw = get(LEAN_RESERVE_KEY, DEFAULT_LEAN_RESERVE)
        n = DEFAULT_LEAN_RESERVE if isinstance(raw, bool) else int(raw)
    except Exception:
        return DEFAULT_LEAN_RESERVE
    return max(0, min(MAX_LEAN_RESERVE, n))


def start_tiers(data: Optional[dict], apps_data, instances: Iterable[Any] = (), reserve: Optional[int] = None) -> dict:
    """{sid: tier} of the nodes the chains kept up (needed: auto chains + the ones apps use) wait for: hop 1 refs /
    pools / user favorites sets / apps group members and the bridges of service chains (tier 0), the refs and
    pools of hops 2..N and the node of a service chain (1), the exit nodes riding such a chain (2). The built-in
    sets "all:<type>" are not expanded (every proxy of a type). `instances`: the live proxies (is_bridge_node,
    chain_bridge - duck typed). {} when the data cannot be read.
    `reserve` (lean startup, lean_reserve()): not None - of the pools / favorites sets / apps groups only the refs
    and prefs of the hops and units are taken, plus `reserve` spare candidates per chain (the first ones of its
    auto pools in order that no chain uses yet and no chain reserved); a locked hop - only its ref."""
    try:
        keep = set(needed(data, apps_data))
    except Exception:
        return {}
    lean = reserve is not None
    tiers: dict = {}
    spares: dict = {}                                    # lean: chain id -> [(tier, [candidate sids])]

    def add(sid, tier):
        if isinstance(sid, str) and sid and tier < tiers.get(sid, 99):
            tiers[sid] = tier

    def add_hop(h, tier, cid=""):
        for sid in hop_parallel_nodes(h):               # parallel reserve nodes run all the time (any hop, 18.11)
            add(sid, tier)
        if h.get("kind") == "group":
            sub = _group_sub(apps_data, h.get("ref", ""))[2]
            sids = list((sub or {}).get("proxies") or [])
            if lean:                                     # the group's order is its reserve order
                for sid in sids[:1]:
                    add(sid, tier)
                spares.setdefault(cid, []).append((tier, sids[1:]))
                return
            for sid in sids:
                add(sid, tier)
            return
        if h.get("kind") != "proxy" or h.get("reserve"):      # reserved hops run private copies
            return
        if not is_carrier_hop(h):
            add(h.get("ref"), tier)
        add(h.get("pref"), tier)
        cands = list(h.get("pool") or [])
        for ref in hop_sets(h):
            s = find_set(data, ref)
            if s and not s.get("builtin"):
                cands += list(s.get("proxies") or [])
        cands = [x for x in cands if not watcher_hold(x)]   # the Watcher's stop-list / pauses: never a candidate
        if lean:
            if hop_auto(h):                              # a locked / fixed hop never takes another proxy
                spares.setdefault(cid, []).append((tier, cands))
            return
        for sid in cands:
            add(sid, tier)

    instances = list(instances or ())
    try:
        for c in data.get("chains", []) or []:
            if c.get("id") not in keep:
                continue
            cid = str(c.get("id"))
            hops = list(c.get("hops") or [])
            first = hops[0] if hops else {}
            for i, h in enumerate(hops):
                add_hop(h, TIER_HOP1 if i == 0 else TIER_HOP, cid)
            for h in _sub_hops(c):                             # hop 1 of failover sub-chains
                add_hop(h, TIER_HOP1, cid)
            for s in c.get("subs") or []:                      # the bridge a unit rides now
                if isinstance(s, dict):
                    add(s.get("ref"), TIER_HOP1)
            if is_service(c):
                add(c.get("node"), TIER_HOP)
                if first.get("pool_source") == POOL_BRIDGE and bridge_source(first) != BRIDGE_SRC_SETS:
                    for inst in instances:                    # bridges of the group Bridge
                        if getattr(inst, "is_bridge_node", lambda: False)():
                            add((getattr(inst, "cfg", None) or {}).get("sid"), TIER_HOP1)
        for inst in instances:
            cb = getattr(inst, "chain_bridge", lambda: None)()
            if cb and cb.get("chain") in keep:
                add((getattr(inst, "cfg", None) or {}).get("sid"), TIER_EXIT)
        if lean and reserve:
            _add_spares(tiers, spares, reserve)
    except Exception:
        pass
    return tiers


def _add_spares(tiers: dict, spares: dict, reserve: int) -> None:
    """Lean startup: `reserve` spare candidates per chain (in chain order), each one used by no chain yet - so two
    chains on one favorites set get their own spares (favorites bridges are exclusive). Never filtered by the live
    proxies: the set must be the same whether the Watcher asks for all proxies or for one (is_chain_node([inst])); a
    node a chain reserved is never started by the Watcher anyway (gui.node_reserved)."""
    for _cid, pools in spares.items():
        got = 0
        for tier, cands in pools:
            for sid in cands:
                if got >= reserve:
                    break
                if not isinstance(sid, str) or not sid or sid in tiers or watcher_hold(sid):
                    continue
                tiers[sid] = tier
                got += 1


def needed_nodes(instances: Iterable[Any] = (), data: Optional[dict] = None, apps_data=None,
                 reserve: Any = "setting") -> set:
    """sids of the nodes the chains kept up need (start_tiers keys) - Auto-Rotation keeps them up and never stops
    them (SYSTEM_PROFILE_SPEC.md 27). "chains" / "apps" are read from the settings when not given; an empty set
    when they cannot be read. `reserve`: "setting" - lean_reserve() (the lean startup is on by default), None - every
    pool / set member (as before 16.11.2026), a number - lean with that many spares per chain."""
    try:
        if data is None:
            data = load()
        if apps_data is None:
            import apps_model
            apps_data = apps_model.load()
        if reserve == "setting":
            reserve = lean_reserve()
    except Exception:
        return set()
    return set(start_tiers(data, apps_data, instances, reserve))


# ── copies of one WireGuard / AmneziaWG key (decision of the user 11.11.2026) ──
#: protos whose nodes carry a private key (NODE_LIST "key_hash"): one key = one session on the server, so copies
#: with one key knock each other off; "Удалить копии AmneziaWG" keeps one node per key (key_copies)
KEY_PROTOS = ("wireguard", "amneziawg")


def node_ref_counts(data: Optional[dict], apps_data=None) -> dict[str, int]:
    """sid -> how many places of "chains" (hop refs, pools, prefs, service nodes, favorites sets) and of "apps"
    (proxy subgroups) name it."""
    counts: dict[str, int] = {}

    def add(sid: Any) -> None:
        if isinstance(sid, str) and sid:
            counts[sid] = counts.get(sid, 0) + 1
    for c in (data or {}).get("chains", []) or []:
        if is_service(c):
            add(c.get("node"))
        for h in list(c.get("hops") or []) + _sub_hops(c):
            for sid in hop_parallel_nodes(h):           # an app group hop 1 too (18.11.2026)
                add(sid)
            if h.get("kind") != "proxy":
                continue
            if not is_carrier_hop(h):
                add(h.get("ref"))
            for sid in h.get("pool") or []:
                add(sid)
            add(h.get("pref"))
    for s in (data or {}).get("sets", []) or []:
        for sid in s.get("proxies") or []:
            add(sid)
    for sub in _app_proxy_subs(apps_data):
        for sid in sub.get("proxies") or []:
            add(sid)
    return counts


def key_copies(nodes, data: Optional[dict], apps_data=None) -> list[dict]:
    """Groups of WireGuard / AmneziaWG nodes sharing one private key (the same non-empty "key_hash"), 2+ only, in
    NODE_LIST order: [{"key", "keep", "keep_name", "drop": [sid], "drop_names": [name]}]. The keeper: the node
    referenced most (node_ref_counts), then a running one, then the first in NODE_LIST."""
    groups: dict[str, list[tuple[int, dict]]] = {}
    seen: set[str] = set()
    for i, n in enumerate(nodes or ()):
        if not isinstance(n, dict):
            continue
        sid, key = str(n.get("sid") or ""), str(n.get("key_hash") or "").strip()
        if not sid or not key or sid in seen or str(n.get("proto") or "") not in KEY_PROTOS:
            continue
        seen.add(sid)
        groups.setdefault(key, []).append((i, n))
    counts = node_ref_counts(data, apps_data)
    out: list[dict] = []
    for key, items in groups.items():
        if len(items) < 2:
            continue
        _i, keep = min(items, key=lambda x: (-counts.get(str(x[1]["sid"]), 0), not x[1].get("running"), x[0]))
        drop = [n for _i, n in items if n is not keep]
        out.append({"key": key, "keep": str(keep["sid"]), "keep_name": str(keep.get("name") or keep["sid"]),
                    "drop": [str(n["sid"]) for n in drop],
                    "drop_names": [str(n.get("name") or n["sid"]) for n in drop]})
    return out


def copies_mapping(plan: Iterable[dict]) -> dict[str, str]:
    """key_copies -> {dropped sid: keeper sid}."""
    return {sid: g["keep"] for g in plan or () for sid in g.get("drop") or []}


def _swap_list(items: Any, mapping: dict[str, str]) -> tuple[list, int]:
    """Every mapped sid -> its keeper, no repeats left; (new list, how many were mapped)."""
    out: list = []
    n = 0
    for sid in items if isinstance(items, list) else []:
        if sid in mapping:
            sid, n = mapping[sid], n + 1
        if sid not in out:
            out.append(sid)
    return out, n


def replace_node_refs(data: dict, mapping: dict[str, str]) -> int:
    """Every reference of a dropped sid in "chains" -> its keeper (in place): hop refs (failover subs too), pools and
    prefs, favorites sets (no repeats in a list); a dropped sid leaves "pool_exclude" (excluding it would exclude the
    keeper); the node of a service chain moves only when the keeper has no service chain yet. Returns the count."""
    if not mapping:
        return 0
    n = 0
    for c in (data or {}).get("chains", []) or []:
        if is_service(c) and c["node"] in mapping:
            new = mapping[c["node"]]
            if not any(is_service(o) and o.get("node") == new for o in data["chains"]):
                c["node"], n = new, n + 1
        for h in list(c.get("hops") or []) + _sub_hops(c):
            if h.get("kind") == "group" and isinstance(h.get(PARALLEL_KEY), list):     # an app group hop 1
                old_ps = hop_parallel_sets(h)
                par, k = _swap_list(h[PARALLEL_KEY], mapping)
                n += k
                if par:
                    h[PARALLEL_KEY] = par
                    if old_ps:
                        _store_parallel_sets(h, {mapping.get(s, s): ids for s, ids in old_ps.items()})
                else:
                    h.pop(PARALLEL_KEY, None)
                    h.pop(PARALLEL_SETS_KEY, None)
            if h.get("kind") != "proxy":
                continue
            if h.get("ref") in mapping:
                h["ref"], n = mapping[h["ref"]], n + 1
            if isinstance(h.get("pool"), list):
                h["pool"], k = _swap_list(h["pool"], mapping)
                n += k
            if isinstance(h.get("pool_exclude"), list):
                left = [s for s in h["pool_exclude"] if s not in mapping]
                n += len(h["pool_exclude"]) - len(left)
                h["pool_exclude"] = left
            if h.get("pref") in mapping:
                h["pref"], n = mapping[h["pref"]], n + 1
            if isinstance(h.get(PARALLEL_KEY), list):
                old_ps = hop_parallel_sets(h)
                par, k = _swap_list(h[PARALLEL_KEY], mapping)
                par = [x for x in par if x != h.get("ref")]
                n += k
                if par:
                    h[PARALLEL_KEY] = par
                    if old_ps:
                        _store_parallel_sets(h, {mapping.get(s, s): ids for s, ids in old_ps.items()})
                else:
                    h.pop(PARALLEL_KEY, None)
                    h.pop(PARALLEL_SETS_KEY, None)
        for s in c.get("subs") or [] if isinstance(c.get("subs"), list) else []:
            if isinstance(s, dict) and isinstance(s.get("hop"), dict):
                s["ref"] = s["hop"].get("ref", s.get("ref"))      # "ref" mirrors hop 1 of the sub
    for st in (data or {}).get("sets", []) or []:
        if isinstance(st.get("proxies"), list):
            st["proxies"], k = _swap_list(st["proxies"], mapping)
            n += k
    return n


def _app_proxy_subs(apps_data) -> list[dict]:
    """Every proxy subgroup of settings "apps" (a "chain" subgroup holds chain ids, not sids)."""
    out: list[dict] = []
    for inst in (apps_data or {}).get("instances", []) or [] if isinstance(apps_data, dict) else []:
        for app in (inst.get("apps") or []) if isinstance(inst, dict) else []:
            for sub in (app.get("subs") or []) if isinstance(app, dict) else []:
                if isinstance(sub, dict) and sub.get("proto") != CHAIN_SUB:
                    out.append(sub)
    return out


def replace_app_refs(apps_data: Optional[dict], mapping: dict[str, str]) -> int:
    """The same for settings "apps" (in place): the proxies of every proxy subgroup, no repeats. Returns the count."""
    n = 0
    for sub in _app_proxy_subs(apps_data) if mapping else []:
        sub["proxies"], k = _swap_list(sub.get("proxies"), mapping)
        n += k
    return n


# ── runtime state (not in settings) ──
def state_path() -> Path:
    import mod_host
    return mod_host.runtime_dir(MOD_ID) / "state.json"


def load_state() -> dict:
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ── telling the others ──
def _default_send(target: str, line: str) -> Optional[str]:
    if target == "host":
        from vless2socks.ipc_server import DEFAULT_IPC_PORT, send_ipc_command
        return send_ipc_command(line, port=DEFAULT_IPC_PORT, timeout=2.0)
    import mod_host
    m = mod_host.find(target)
    if m is None or not m.control_port:
        return None
    return mod_host.send_control(m, line)


def notify(source: str, send: Optional[Callable[[str, str], Optional[str]]] = None) -> None:
    """After "chains" was saved: host IPC REFRESH (Overview) + REFRESH to the OTHER mod (apps <-> chains), skipped
    when it is not installed / not running. `send(target, line)`: target "host" or a mod id (tests fake it).
    Never raises."""
    send = send or _default_send
    others = {MOD_ID: [APPS_MOD_ID], APPS_MOD_ID: [MOD_ID]}.get(source, [APPS_MOD_ID, MOD_ID])
    for target in ["host", *others]:
        try:
            send(target, "REFRESH")
        except Exception:
            pass


# ── "Донор прокси вне очереди" (decision of the user 18.11.2026, webui_proto/docs/RESERVE2_DONOR_CONTRACT.md §2) ──
# A level of the main node / a reserve chain dead as a whole (its own proxy and every reserve, also "@reserve*" and
# default_all) for DONOR_HOLD_S: the chains mod borrows a live working proxy of ANOTHER chain (a proxy, never a
# chain port: no edges in the chain graph, no cycles) as the LAST member of that level - only in the Watcher's
# memory, never stored, never counted in MAX_PARALLEL; released when the level's own member is up for
# DONOR_RELEASE_S, rotated when the donor is dead (bad for DONOR_BAD_S). These are the pure functions of it.
DONOR_KEY = "donor_nodes"
DONOR_HOLD_S = 6.0
DONOR_RELEASE_S = 60.0
DONOR_BAD_S = 120.0
DONOR_NOT_RECIPIENT = "донор - только для Главного и Резервных узлов"
DONOR_RESERVED = "ключ зарезервирован цепочкой {name} (приватные копии) - донором не годится"
DONOR_WG_URL = "WireGuard / AmneziaWG по ссылке: один ключ - один сеанс, донором не годится"
DONOR_RIDES = "узел едет по цепочке {name} - донором не годится"
DONOR_NOT_RUNNING = "донором звена 1 может быть только запущенный узел"
DONOR_SPECIAL = "Резервный узел - цепочка, не прокси: донором не годится"
DONOR_MAIN_PROTECTED = "донор принадлежит Главному узлу"
#: the protocols a donor of hops 2..N never takes by URL (one key - one session; OpenVPN has no URL outbound)
_DONOR_SOCKET_ONLY = ("wireguard", "amneziawg", "openvpn")


def main_protected_sids(data: Optional[dict]) -> set[str]:
    """All proxy sids referenced anywhere on any Main node (Main 1 / Main 2, `is_system_tun`): hop refs, unit refs,
    and parallel members on every hop (including hop 1 and failover units) - regardless of current health/ok/killswitch.
    Reserve nodes must never borrow or compete for any of these proxies as donors."""
    out: set[str] = set()
    for c in system_tun_chains(data):
        for h in c.get("hops") or []:
            if not isinstance(h, dict):
                continue
            if h.get("kind") == "proxy":
                ref = str(h.get("ref") or "").strip()
                if ref and not is_carrier_ref(ref):
                    out.add(ref)
            for sid in hop_parallel_nodes(h):
                if sid and not is_carrier_ref(sid):
                    out.add(sid)
        for _uid, sid in _unit_refs(c):
            if sid and not is_carrier_ref(sid):
                out.add(sid)
        for sh in _sub_hops(c):
            if sh.get("kind") == "proxy":
                ref = str(sh.get("ref") or "").strip()
                if ref and not is_carrier_ref(ref):
                    out.add(ref)
            for sid in hop_parallel_nodes(sh):
                if sid and not is_carrier_ref(sid):
                    out.add(sid)
    return out


def donor_enabled(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "donor_nodes" ("Донор прокси вне очереди", ⚙): True by default and when the settings cannot be
    read; only an explicit false turns it off. Independent of "parallel_nodes"."""
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            return True
    try:
        return get(DONOR_KEY, True) is not False
    except Exception:
        return True


def donor_recipient(chain: Optional[dict]) -> bool:
    """Only the main node and the reserve chains (any slot) take a donor."""
    return bool(chain) and (is_system_tun(chain) or is_reserve_chain(chain))


def _node_country(nodes, sid: str) -> str:
    node = _node(nodes, sid) or {}
    return " ".join(str(node.get("country") or "").split()) or str(node.get("flag") or "")


def _cand_ms(st: dict, j: int, sid: str) -> Optional[int]:
    for r in ((st.get("cands") or {}).get(str(j)) or []):
        if isinstance(r, dict) and str(r.get("sid") or "") == sid:
            return _int(r.get("ms")) or None
    return None


def donor_sources(data: Optional[dict], states: Optional[dict], nodes=(), skip_cid: str = "",
                  exclude_main: bool = False) -> list[dict]:
    """The working proxies of the chains (data order) that may be lent: [{sid, cid, name, hop, unit, ms, country,
    mode_hint}]. A chain X gives what carries its level j now: the `par` row with active=true (not a donor itself),
    else the hop's ref; only while X is running, ok, hops[j] true, the hop is a proxy (not a reserved hop), the sid is
    not a reserve chain; a front chain (units) gives its level 0 as the refs of its units with ok. `states` -
    {cid: {"ok", "running", "hops", "par": {"<i>": [rows]}, "units": [{"id","ok","ms","active"}], "cands",
    "ping_ms"}}. mode_hint: "socket" - hop 1 / a unit / an own-process place (a running node's socket), else
    "url". `exclude_main` True skips Main nodes (`is_system_tun`) so Reserve chains never borrow from Main."""
    import chains_failover
    out: list[dict] = []
    for c in (data or {}).get("chains", []):
        if not isinstance(c, dict):
            continue
        if exclude_main and is_system_tun(c):
            continue
        cid = str(c.get("id") or "")
        if not cid or cid == skip_cid:
            continue
        st = (states or {}).get(cid) or {}
        if not st.get("running") or st.get("ok") is not True:
            continue
        hops = c.get("hops") or []
        hs = list(st.get("hops") or [])
        par = st.get("par") or {}
        name = str(c.get("name") or cid)
        st_units = [u for u in st.get("units") or [] if isinstance(u, dict)]
        front = chains_failover.has_subs(c) or bool(st_units)
        for j, h in enumerate(hops):
            if j >= len(hs) or hs[j] is not True:
                continue
            if h.get("kind") != "proxy" or hop_reserve(h):
                continue
            if j == 0 and front:
                refs = {u["id"]: u["ref"] for u in chains_failover.units(c)}
                refs.setdefault(chains_failover.main_id(c), str(h.get("ref") or ""))
                for u in st_units:
                    uid = str(u.get("id") or "")
                    sid = str(refs.get(uid) or "")
                    if u.get("ok") is not True or not sid or is_carrier_ref(sid):
                        continue
                    out.append({"sid": sid, "cid": cid, "name": name, "hop": 0, "unit": uid,
                                "ms": _int(u.get("ms")) or None, "country": _node_country(nodes, sid),
                                "mode_hint": "socket"})
                continue
            rows = [r for r in par.get(str(j)) or [] if isinstance(r, dict)]
            act = next((r for r in rows if r.get("active")), None)
            if act is not None:
                if act.get("donor"):
                    continue                    # a borrowed proxy is never lent on
                sid = str(act.get("sid") or "")
                ms = _int(act.get("ms")) or None
            else:
                sid = str(h.get("ref") or "")
                ms = _cand_ms(st, j, sid)
            if not sid or is_carrier_ref(sid):
                continue
            out.append({"sid": sid, "cid": cid, "name": name, "hop": j, "unit": None, "ms": ms,
                        "country": _node_country(nodes, sid),
                        "mode_hint": "socket" if j == 0 or own_process_member(c, j) else "url"})
    return out


def donor_problem(chain: dict, index: int, sid: str, nodes=(), apps_data=None, data: Optional[dict] = None,
                  unit: Optional[str] = None) -> str:
    """Why proxy `sid` cannot be a donor of level `index` (`unit` - hop 1 of that failover unit) of `chain` ("" - it
    can): not a recipient (DONOR_NOT_RECIPIENT); the checks of a reserve member (parallel_candidate_problem with the
    reserves on - the donor bypasses PAR_OFF and MAX_PARALLEL); a key reserved by a chain (DONOR_RESERVED);
    WireGuard / AmneziaWG / OpenVPN on hops 2..N except through a running node's socket at an own-process place
    (DONOR_WG_URL); a node riding a chain (DONOR_RIDES); hop 1 - only a running node (DONOR_NOT_RUNNING); the
    Watcher holds the node (watcher_hold)."""
    import chains_failover
    if not donor_recipient(chain):
        return DONOR_NOT_RECIPIENT
    sid = str(sid or "").strip()
    if is_carrier_ref(sid):
        return DONOR_SPECIAL
    if is_reserve_chain(chain) and data is not None and sid in main_protected_sids(data):
        return DONOR_MAIN_PROTECTED
    if unit:
        if index != 0:
            return "нет такого звена"
        why = chains_failover.unit_parallel_problem(chain, unit, sid, nodes, apps_data, enabled=True)
        probe = (chains_failover.unit_chain(chain, unit)
                 if unit != chains_failover.main_id(chain) and chains_failover.unit_of(chain, unit) else chain)
    else:
        why = parallel_candidate_problem(chain, index, sid, nodes, apps_data, enabled=True)
        probe = chain
    if why:
        return why
    node = _node(nodes, sid)
    r = reserved_of(node)
    owner = str((r or {}).get("name") or (r or {}).get("chain") or "")
    if not owner and data is not None:
        oc = reserve_owner(data, sid)
        if oc:
            owner = str((find(data, oc) or {}).get("name") or oc)
    if owner:
        return DONOR_RESERVED.format(name=owner)
    if node is not None:
        proto = str(node.get("proto") or "")
        if index >= 1 and proto in _DONOR_SOCKET_ONLY and not (own_process_member(probe, index)
                                                                and node.get("running")):
            return DONOR_WG_URL
        cb = chain_bridge_of(node)
        if cb:
            return DONOR_RIDES.format(name=cb.get("name") or cb.get("chain"))
        if index == 0 and not node.get("running"):
            return DONOR_NOT_RUNNING
    return watcher_hold(sid)


def donor_pick(data: Optional[dict], chain: dict, index: int, nodes=(), apps_data=None,
               states: Optional[dict] = None, unit: Optional[str] = None, skip: Iterable[str] = (),
               lent: Iterable[str] = ()) -> Optional[dict]:
    """The donor for the dead level `index` (`unit` - hop 1 of that unit) of recipient `chain`: {sid, from_cid,
    from_name, from_hop, from_unit, mode: "member" | "via", ms, country}; None - none fits. From donor_sources of
    the other chains, never a sid of `skip` (bad / tried) or `lent` (already lent), donor_problem "". Ranked: the
    same exit country as the dead proxy (the last hop only), a place of the same type (hop 1 from hop 1 / a unit,
    2..N from 2..N), lower ms (unknown last), the chains' data order. mode "via" - hop 1 of a chain without a front
    and without reserve members at level 0 in `states` (the hop goes through the donor's socket, as
    _fallback_via), else "member" (the last member of the level's ladder)."""
    import chains_failover
    if not donor_recipient(chain):
        return None
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops) or (unit and index != 0):
        return None
    cid = str(chain.get("id") or "")
    skip_s, lent_s = {str(s) for s in skip or ()}, {str(s) for s in lent or ()}
    last = index == len(hops) - 1
    if unit:
        try:
            dead_ref = str(chains_failover.unit_hop(chain, unit).get("ref") or "")
        except KeyError:
            return None
    else:
        dead_ref = str(hops[index].get("ref") or "") if hops[index].get("kind") == "proxy" else ""
    dead_country = _node_country(nodes, dead_ref) if (last and dead_ref) else ""
    best: Optional[tuple] = None
    seen: set = set()
    for order, s in enumerate(donor_sources(data, states, nodes, skip_cid=cid,
                                            exclude_main=is_reserve_chain(chain))):
        sid = s["sid"]
        if sid in skip_s or sid in lent_s or sid in seen:
            continue
        seen.add(sid)
        try:
            if donor_problem(chain, index, sid, nodes, apps_data, data, unit):
                continue
        except Exception:                      # noqa: BLE001 - a broken node never breaks the pick
            continue
        same_type = (s["hop"] == 0) == (index == 0)
        key = (bool(dead_country) and s["country"] != dead_country, not same_type, s["ms"] is None,
               s["ms"] or 0, order)
        if best is None or key < best[0]:
            best = (key, s)
    if best is None:
        return None
    s = best[1]
    mode = "member"
    if index == 0 and not unit and not chains_failover.runs_front(chain):
        rows = (((states or {}).get(cid) or {}).get("par") or {}).get("0") or []
        if not any(isinstance(r, dict) and not r.get("donor") and not r.get("main") for r in rows):
            mode = "via"
    return {"sid": s["sid"], "from_cid": s["cid"], "from_name": s["name"], "from_hop": s["hop"],
            "from_unit": s["unit"], "mode": mode, "ms": s["ms"], "country": s["country"]}


# ── Main + Reserve shared VLESS policy & working-VLESS convergence ──
SHARED_VLESS_KEY = "main_reserve_shared_vless"
SHARED_VLESS_CONVERGE_HOLD_S = 10.0
SHARED_VLESS_STAGGER_S = 15.0
SHARED_VLESS_SWITCH_TIMEOUT_S = 30.0
RESERVE_STABLE_SIGNAL_S = 15.0


def main_reserve_shared_vless_enabled(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json "main_reserve_shared_vless": True by default and when the settings cannot be read;
    only an explicit False turns it off."""
    if get is None:
        try:
            import settings_manager
            get = settings_manager.get_setting
        except Exception:
            return True
    try:
        return get(SHARED_VLESS_KEY, True) is not False
    except Exception:
        return True


def is_main_or_reserve(chain: Optional[dict]) -> bool:
    """True for the Main node (System TUN) or a Reserve node (Р1 / Р2)."""
    return isinstance(chain, dict) and bool(chain) and (is_system_tun(chain) or is_reserve_chain(chain))


def is_vless_node(nodes, sid: str) -> bool:
    """True when `sid` exists in `nodes` and its protocol is VLESS (empty `nodes` -> False)."""
    sid = str(sid or "").strip()
    if not sid or not nodes:
        return False
    node = _node(nodes, sid)
    return node is not None and str(node.get("proto") or "").lower() == "vless"


def can_share_vless(chain_a: Optional[dict], chain_b: Optional[dict], sid: str, nodes=(),
                    enabled: Optional[bool] = None) -> bool:
    """True iff Main/Reserve VLESS sharing is enabled, both chains are Main/Reserve, and `sid` is a VLESS node."""
    on = main_reserve_shared_vless_enabled() if enabled is None else bool(enabled)
    return on and is_main_or_reserve(chain_a) and is_main_or_reserve(chain_b) and is_vless_node(nodes, sid)


def working_vless_proxies(data: Optional[dict], states: Optional[dict], nodes=(), skip_cid: str = "",
                          signaled: Iterable[str] = (), exclude_main_donors: bool = False) -> list[dict]:
    """Proven-working VLESS proxies from running chains with confirmed end-to-end connectivity
    (`st.get("running") and st.get("ok") is True`, and end-to-end `hops[-1] is True` or an `ok=True` active unit).
    Returns deduplicated rows sorted by `(not signaled, not peer, ms is None, ms or 0, data_order)`.
    When `exclude_main_donors=True`, any proxy currently serving as an active donor (`from_donor=True`) on any Main
    node (`is_system_tun`) is excluded so Reserve chains never converge onto Main's active donor."""
    import chains_failover
    if not nodes or not isinstance(data, dict) or not isinstance(states, dict):
        return []
    signaled_set = {str(s).strip() for s in signaled or () if str(s or "").strip()}
    main_donor_sids: set[str] = set()
    if exclude_main_donors:
        for mc in system_tun_chains(data):
            mcid = str(mc.get("id") or "")
            mst = states.get(mcid)
            if not isinstance(mst, dict):
                continue
            mdonors = mst.get("donor")
            if isinstance(mdonors, dict):
                for md in mdonors.values():
                    if isinstance(md, dict) and md.get("sid"):
                        main_donor_sids.add(str(md.get("sid") or "").strip())
            mpar = mst.get("par")
            if isinstance(mpar, dict):
                for rows in mpar.values():
                    for mr in rows or ():
                        if isinstance(mr, dict) and mr.get("donor") and mr.get("sid"):
                            main_donor_sids.add(str(mr.get("sid") or "").strip())
    best_by_sid: dict[str, tuple[tuple, dict]] = {}
    order = 0

    def record(sid: str, cid: str, name: str, hop_idx: int, unit_id: Optional[str], ms: Optional[int],
               peer: bool, from_donor: bool) -> None:
        nonlocal order
        sid = str(sid or "").strip()
        if not sid or is_carrier_ref(sid) or not is_vless_node(nodes, sid):
            return
        if exclude_main_donors and sid in main_donor_sids:
            return
        if watcher_hold(sid):
            return
        node = _node(nodes, sid)
        if node is None or reserved_of(node) or chain_bridge_of(node):
            return
        is_sig = sid in signaled_set
        ms_val = _int(ms) or None
        row = {
            "sid": sid,
            "cid": cid,
            "name": name,
            "hop": hop_idx,
            "unit": unit_id,
            "ms": ms_val,
            "peer": peer,
            "signaled": is_sig,
            "from_donor": bool(from_donor),
            "port": _node_port(node),
            "running": bool(node.get("running")),
        }
        key = (not is_sig, not peer, ms_val is None, ms_val or 0, order)
        order += 1
        prev = best_by_sid.get(sid)
        if prev is None or key < prev[0]:
            best_by_sid[sid] = (key, row)

    for c in data.get("chains", []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        if not cid or cid == skip_cid:
            continue
        st = states.get(cid)
        if not isinstance(st, dict) or not st.get("running") or st.get("ok") is not True:
            continue
        hops = c.get("hops") or []
        if not hops:
            continue
        hs = list(st.get("hops") or [])
        st_units = [u for u in st.get("units") or [] if isinstance(u, dict)]
        has_active_ok_unit = any(
            u.get("ok") is True and not u.get("kill") and u.get("active") is True
            for u in st_units
        )
        e2e_ok = (bool(hs) and hs[-1] is True) or has_active_ok_unit
        if not e2e_ok:
            continue
        par = st.get("par") if isinstance(st.get("par"), dict) else {}
        donors = st.get("donor") if isinstance(st.get("donor"), dict) else {}
        name = str(c.get("name") or cid)
        peer = is_main_or_reserve(c)
        front = chains_failover.has_subs(c) or bool(st_units)
        active_uid = str(st.get("active") or "") or next(
            (str(u.get("id") or "") for u in st_units if u.get("active") is True),
            "",
        )

        for j, h in enumerate(hops):
            if not isinstance(h, dict) or hop_reserve(h):
                continue
            rows = [r for r in par.get(str(j)) or [] if isinstance(r, dict)]
            act = next((r for r in rows if r.get("active")), None)
            if j == 0 and front:
                dead_main_sids: set[str] = set()
                if act is not None and act.get("ok") is not False:
                    act_sid = str(act.get("sid") or "")
                    act_ms = _int(act.get("ms")) or _cand_ms(st, 0, act_sid)
                    record(act_sid, cid, name, 0, active_uid or None, act_ms, peer, bool(act.get("donor")))
                    for r in rows:
                        if r.get("main") and r.get("ok") is False and str(r.get("sid") or "") != act_sid:
                            dead_main_sids.add(str(r.get("sid") or ""))
                refs = {u["id"]: u["ref"] for u in chains_failover.units(c)}
                refs.setdefault(chains_failover.main_id(c), str(h.get("ref") or ""))
                for u in st_units:
                    if u.get("ok") is not True or u.get("kill"):
                        continue
                    uid = str(u.get("id") or "")
                    u_donor = donors.get(f"u:{uid}") if uid else None
                    if isinstance(u_donor, dict) and u_donor.get("sid"):
                        if u_donor.get("ok") is True:
                            dsid = str(u_donor.get("sid") or "")
                            dms = _int(u_donor.get("ms")) or _int(u.get("ms")) or _cand_ms(st, 0, dsid)
                            record(dsid, cid, name, 0, uid or None, dms, peer, True)
                        continue
                    sid = str(u.get("ref") or refs.get(uid) or "")
                    if uid == active_uid and sid in dead_main_sids:
                        continue
                    ms = _int(u.get("ms")) or _cand_ms(st, 0, sid)
                    record(sid, cid, name, 0, uid or None, ms, peer, False)
                continue
            if j >= len(hs) or hs[j] is not True:
                continue
            if act is not None:
                if act.get("ok") is not False:
                    act_sid = str(act.get("sid") or "")
                    act_ms = _int(act.get("ms")) or _cand_ms(st, j, act_sid)
                    record(act_sid, cid, name, j, None, act_ms, peer, bool(act.get("donor")))
                continue
            j_donor = donors.get(str(j))
            if isinstance(j_donor, dict) and j_donor.get("sid"):
                if j_donor.get("ok") is True:
                    dsid = str(j_donor.get("sid") or "")
                    dms = _int(j_donor.get("ms")) or _cand_ms(st, j, dsid)
                    record(dsid, cid, name, j, None, dms, peer, True)
                continue
            if h.get("kind") != "proxy":
                continue
            sid = str(h.get("ref") or "")
            ms = _cand_ms(st, j, sid)
            if ms is None and len(hops) == 1:
                ms = _int(st.get("ping_ms")) or None
            record(sid, cid, name, j, None, ms, peer, False)

    return [row for _key, row in sorted(best_by_sid.values(), key=lambda x: x[0])]


def shared_vless_target(data: Optional[dict], chain: dict, index: int, states: Optional[dict], nodes=(),
                        apps_data=None, unit: Optional[str] = None, signaled: Iterable[str] = (),
                        skip: Iterable[str] = (), only_sids: Optional[Iterable[str]] = None) -> Optional[dict]:
    """Best working VLESS proxy for Main/Reserve chain `chain` at hop `index` (or failover `unit` on hop 0)
    to converge onto. When `only_sids` is given, restricts candidates to those sids before ranking.
    Prefers `in_pool=True` candidates first, then `(not signaled, not peer, ms is None, ms or 0)`."""
    import chains_failover
    if not main_reserve_shared_vless_enabled() or not is_main_or_reserve(chain):
        return None
    hops = (chain or {}).get("hops") or []
    if not 0 <= index < len(hops) or (unit and index != 0):
        return None
    only_set: Optional[set[str]] = None
    if only_sids is not None:
        only_set = {str(s).strip() for s in only_sids if str(s or "").strip()}
        if not only_set:
            return None
    if unit:
        try:
            uh = chains_failover.unit_hop(chain, unit)
            probe_chain = chains_failover.unit_chain(chain, unit)
        except KeyError:
            return None
    else:
        uh = hops[index]
        probe_chain = chain
    cid = str(chain.get("id") or "")
    cands = working_vless_proxies(data, states, nodes, skip_cid=cid, signaled=signaled,
                                  exclude_main_donors=is_reserve_chain(chain))
    if not cands:
        return None
    skip_set = {str(s).strip() for s in skip or () if str(s or "").strip()}
    cur_ref = str(uh.get("ref") or "").strip() if isinstance(uh, dict) and uh.get("kind") == "proxy" else ""
    is_front_hop0 = index == 0 and bool(unit or chains_failover.has_subs(chain))
    if is_front_hop0:
        pool_sids = {c["sid"] for c in chains_failover.bridge_pool(chain, nodes, apps_data, data, uid=unit)}
    else:
        pool_sids = {
            c["sid"]
            for c in pool_candidates(probe_chain, index, nodes=nodes, apps_data=apps_data, data=data)
            if not c["why"]
        }
    geo_on = geo_block_on()
    probe_hops = list(probe_chain.get("hops") or [])
    best: Optional[tuple[tuple, dict]] = None
    for idx, row in enumerate(cands):
        sid = row["sid"]
        if only_set is not None and sid not in only_set:
            continue
        if sid in skip_set or (cur_ref and sid == cur_ref):
            continue
        node = _node(nodes, sid)
        if node is None:
            continue
        if index == 0:
            if not row["running"] or not row["port"]:
                continue
        if chain_geo_problem(probe_chain, sid, nodes):
            continue
        if hop_problem(probe_hops, index, hop("proxy", sid), nodes, apps_data, chain_id=cid):
            continue
        if geo_problem(probe_chain, sid, nodes, apps_data, geo_on):
            continue
        if watcher_hold(sid):
            continue
        in_pool = sid in pool_sids
        key = (not in_pool, not row["signaled"], not row["peer"], row["ms"] is None, row["ms"] or 0, idx)
        if best is None or key < best[0]:
            best = (key, {
                "sid": sid,
                "from_cid": row["cid"],
                "from_name": row["name"],
                "from_hop": row["hop"],
                "from_unit": row["unit"],
                "ms": row["ms"],
                "peer": row["peer"],
                "signaled": row["signaled"],
                "from_donor": row["from_donor"],
                "in_pool": in_pool,
                "port": row["port"],
            })
    return best[1] if best is not None else None
