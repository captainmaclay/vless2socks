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
import json
import os
import re
import socket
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
        if item.get("type") in HOP_TYPES:
            h["type"] = item["type"]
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
    out: list[str] = []
    for sid in raw if isinstance(raw, list) else []:
        if isinstance(sid, str) and sid.strip() and sid.strip() not in out:
            out.append(sid.strip())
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
            if port not in CHAIN_PORTS or port in seen_ports:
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
                node_hop = 1                                    # the node of an On-Bridge chain is hop 2
            if not 1 <= node_hop < len(hops):
                node_hop = 0
            chain = {"id": cid, "name": name, "named": bool(c.get("named", False)),
                     "auto": bool(c.get("auto", True)), "port": port,
                     "owner": str(c.get("owner") or "") if isinstance(c.get("owner"), str) else "",
                     "hops": hops, "exit_node": bool(node_hop), "node_hop": node_hop,
                     "bridge_port": bridge}
            if service:
                chain["service"], chain["node"] = SERVICE_ONBRIDGE, c["node"].strip()
            elif isinstance(c.get("clone_of"), str) and _ID_RE.match(c["clone_of"]):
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
        out["counter"] = counter
        _normalize_hop_ids(out, raw)
        _normalize_sets(out, raw)
        _normalize_failover(out, raw)
    except Exception:                       # never raise: a hand edit must not break the mods
        return empty()
    return out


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
        sets_.append({"id": sid, "name": name, "type": types[0], "types": types,
                      "proxies": _clean_pool(s.get("proxies"))})
    for c in out["chains"]:
        for h in list(c["hops"]) + _sub_hops(c):
            ids = hop_sets(h)
            keep = [x for x in ids if x.startswith(BUILTIN_SET) or x in seen]
            if keep != ids:
                _store_sets(h, keep)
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
    return data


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
        return 1                                # On-Bridge: hop 2 is the node, whatever its proto / state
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
    before = len(data.get("chains", []))
    data["chains"] = [c for c in data.get("chains", []) if c.get("id") != cid]
    return len(data["chains"]) != before


# ── hops ──
def insert_hop(chain: dict, index: int, hop_: dict) -> None:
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
    if is_service(chain):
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
    if is_service(chain) and index >= 1:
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
    if is_service(chain):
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
    """What a reserved hop holds in reserve: its current proxy, and its pool while auto-pick works (a 🔒 hop holds
    only the current one - the pool waits for later)."""
    h = hop_ or {}
    if not hop_reserve(h):
        return []
    sids = [str(h.get("ref") or "")]
    if hop_auto(h):
        sids += _clean_pool(h.get("pool"))
    return _clean_pool(sids)


def reserve_owner(data: Optional[dict], sid: str, ids: Optional[Iterable[str]] = None) -> str:
    """The chain that holds proxy `sid` in reserve by the data: the FIRST chain (data order) with a reserved hop
    whose reserve_pool has it ("" - none). `ids` - only those chains count (e.g. the ones kept up)."""
    keep = None if ids is None else set(ids)
    for c in (data or {}).get("chains", []):
        if keep is not None and c.get("id") not in keep:
            continue
        for h in c.get("hops") or []:
            if sid in reserve_pool(h):
                return str(c.get("id") or "")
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
        for c in data.get("chains", []):
            if c.get("id") == cid:
                break                               # only an EARLIER chain owns it (one owner, data order)
            if any(sid in reserve_pool(h) for h in c.get("hops") or []):
                return f"зарезервирован цепочкой {c.get('name') or c.get('id')}"
    r = reserved_of(node)
    if r and r.get("chain") != cid:
        other = find(data or {}, str(r["chain"])) if data is not None else None
        held = other is not None and any(sid in reserve_pool(h) for h in other.get("hops") or [])
        if data is None or held:
            return f"зарезервирован цепочкой {r.get('name') or (other or {}).get('name') or r['chain']}"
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
    """{sid: chain id} - what the chains hold in reserve: the reserve_pool of every reserved hop of the chains
    `ids` (None - every chain; the Watcher passes the ones it keeps up), minus the proxies with a reserve_problem
    (System_Proxy, an application subgroup, an earlier owner...). One owner per proxy."""
    keep = None if ids is None else set(ids)
    out: dict[str, str] = {}
    for c in (data or {}).get("chains", []):
        cid = str(c.get("id") or "")
        if keep is not None and cid not in keep:
            continue
        for h in c.get("hops") or []:
            for sid in reserve_pool(h):
                if sid in out:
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
    if is_service(chain) and index >= 1:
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
    if is_service(chain) and index >= 1:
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
    if types is not None:
        kinds = _clean_types(list(types))
        if not kinds:
            raise ValueError("неизвестный тип набора")
        s["type"], s["types"] = kinds[0], kinds
    return s


def set_users(data: dict, set_id: str) -> list[tuple[dict, int]]:
    """(chain, hop index) of every hop bound to the set (one of its "sets")."""
    return [(c, i) for c in (data or {}).get("chains", []) for i, h in enumerate(c.get("hops") or [])
            if set_id in hop_sets(h)]


def remove_set(data: dict, set_id: str) -> int:
    """Remove a user set; it leaves the "sets" of every hop (a hop left with none keeps its last pool as its own).
    Returns how many hops were bound."""
    users_ = set_users(data, set_id)
    for c, i in users_:
        h = c["hops"][i]
        _store_sets(h, [x for x in hop_sets(h) if x != set_id])
    before = len(data.get("sets", []) or [])
    data["sets"] = [s for s in data.get("sets", []) or [] if s.get("id") != set_id]
    if before == len(data["sets"]):
        raise KeyError(set_id)
    for c in data.get("chains", []):           # hop 1 of the failover sub-chains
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
    / AmneziaWG of every set; a socket hop: any; a plain hop: one type - of the sets, or its own type when every
    set has it (a set of several types never narrows the hop), or WireGuard + AmneziaWG on hops 2..N of an ordinary
    chain (a reserve to be turned on); else - mixed types are refused."""
    h = chain["hops"][index]
    kinds = _union_types(sets_)
    if hop_reserve(h):
        for st in sets_:
            if not any(t_ in RESERVE_PROTOS for t_ in _clean_types(st)):
                types = " + ".join(proto_title(t_) for t_ in _clean_types(st))
                return None, f"набор типа {types}: в резервном звене только WireGuard / AmneziaWG"
        return list(RESERVE_PROTOS), ""
    if hop_socket(h):
        return None, ""
    if index == 0 and is_service(chain):
        return None, ""                     # the bridge of a service chain: any proxy (it runs on its own socket)
    if len(kinds) == 1:
        return kinds, ""
    own = hop_type(h, nodes)
    if own and all(own in _clean_types(st) for st in sets_):
        return [own], ""
    if index >= 1 and not is_service(chain) and kinds and all(t_ in RESERVE_PROTOS for t_ in kinds):
        return kinds, ""
    return None, "в обычном звене нельзя смешивать типы: " + " + ".join(proto_title(t_) for t_ in kinds)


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
    if is_service(chain) and index >= 1:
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
    if not 1 <= index < len(hops) or is_service(chain):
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
        elif len(kinds) == 1:
            h["type"] = kinds[0]
        else:
            h.pop("type", None)             # mixed sets: no stored type (hop_type - the proto of its proxy)
    union = set_union(data, ids, nodes, types=types)
    ref = str(h.get("ref") or "")
    sure = bool(nodes) or not any(x.startswith(BUILTIN_SET) for x in ids)    # the membership is known
    if not _keep_ref and sure and ref not in union:
        if union:
            ref = h["ref"] = union[0]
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


def _sync_hop(data: dict, c: dict, i: int, h: dict, nodes=()) -> bool:
    """sync_sets of one hop `i` of chain `c` (h is c["hops"][i]). True - changed."""
    changed = False
    if h.get("kind") != "proxy":
        return False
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
        if not kinds or (h.get("type") and not hop_socket(h) and not hop_reserve(h)
                         and h["type"] not in kinds) \
                or (hop_reserve(h) and not any(t_ in RESERVE_PROTOS for t_ in kinds)):
            continue
        keep.append(ref)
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
    SystemProfile chain never goes through an IP it does not know)."""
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
    """Why proxy `sid` may not be a hop of `chain` by the SystemProfile geo rule ("" - may). Only for SystemProfile
    chains while the setting is on; the System_Proxy nodes themselves (the SP node, its own server) are not
    checked - the rule is about the way to them."""
    if not (geo_block_on() if on is None else on):
        return ""
    node = _node(nodes, str(sid))
    if node is not None and node.get("system_proxy"):
        return ""
    if not sp_chain(chain, nodes, apps_data):
        return ""
    return blocked_country(node)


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


def unit_bridge_unfit(node: Optional[dict]) -> str:
    """Why the proxy cannot be the bridge of a failover unit ("" - it can): its IP is in Russia / Belarus (by the
    country of the node, always - not only for SystemProfile chains)."""
    n = node or {}
    flag = str(n.get("flag") or "")
    country = " ".join(str(n.get("country") or "").split())
    if flag in _BLOCKED_FLAGS or country.lower() in _BLOCKED_NAMES:
        return f"IP {country or flag} - мост отказоустойчивости не из России и Беларуси"
    return ""


def geo_blocked_hops(chain: dict, nodes=(), apps_data=None, on: Optional[bool] = None) -> list[tuple[int, str]]:
    """[(hop index, reason)] of the hops the geo rule forbids now (the node hop of node mode is the node itself -
    not checked; a group hop - when ALL its proxies are forbidden)."""
    if not (geo_block_on() if on is None else on) or not nodes or not sp_chain(chain, nodes, apps_data):
        return []
    out = []
    ni = node_index(chain)
    for i, h in enumerate((chain or {}).get("hops") or []):
        if i and i == ni:
            continue
        if h.get("kind") == "group":
            sids = list((_group_sub(apps_data, str(h.get("ref") or ""))[2] or {}).get("proxies") or [])
            whys = [geo_problem(chain, sid, nodes, apps_data, True) for sid in sids]
            if whys and all(whys):
                out.append((i, whys[0]))
            continue
        why = geo_problem(chain, str(h.get("ref") or ""), nodes, apps_data, True)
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
        own = str((chain or {}).get("node") or "") if is_service(chain) else ""
        sids = effective_pool(hops[index], nodes, own) if hops[index].get("kind") == "proxy" else []
    out: list[dict] = []
    for sid in sids:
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
                why = geo_problem(chain, str(sid), nodes, apps_data)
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
                    why = geo_problem(chain, str(sid), nodes, apps_data)
                item["why"] = why
                out.append(item)
                continue
            if not why and index >= 1 and item["proto"] in NODE_HOP_PROTOS:
                why = f"{proto_title(item['proto'])} - узел-звено (свой процесс): автоподбором не берётся"
            if not why and index >= 1 and item["proto"] == "wireguard" and (node.get("running")
                                                                            or _app_labels(apps_data, str(sid))):
                why = f"ключ WireGuard занят узлом :{item['port']} - не подбирается"
            if not why and index == 0 and not item["port"]:
                why = "у узла нет порта"
            if not why and index == 0:      # a favorites bridge is never shared (decision of the user 10.11.2026)
                why = bridge_taken(data, chain, str(sid))
            if not why and item["proto"] in RESERVE_PROTOS:
                owner = _reserved_by_other(str(sid), node, data, str((chain or {}).get("id") or ""))
                if owner:
                    why = f"зарезервирован цепочкой {owner}"
            if not why:
                why = geo_problem(chain, str(sid), nodes, apps_data)
            item["why"] = why
        out.append(item)
    return out


def remove_hop(chain: dict, index: int) -> bool:
    """False for a bad index and for the last hop (a chain keeps at least one)."""
    hops = chain.get("hops", [])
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
    a, b = hops[index], hops[j]
    if (a["kind"] == "group" and j != 0) or (b["kind"] == "group" and index != 0):
        return False
    hops[index], hops[j] = b, a
    return True


def _node(nodes, sid: str) -> Optional[dict]:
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
    node = _node(nodes, ref)
    if nodes and node is None:
        return "нет такого прокси"
    if hops and hops[0].get("pool_source") == POOL_BRIDGE:     # a service chain (the On-Bridge of a node)
        same = index < len(hops) and hops[index].get("kind") == kind and hops[index].get("ref") == ref
        if index >= 1 and not same:
            return SERVICE_LOCKED
        if index == 0 and not same and bridge_source(hops[0]) == BRIDGE_SRC_SETS:
            own = str(hops[1].get("ref") or "") if len(hops) > 1 else ""
            why = bridge_unfit(node, own) if nodes else ("это сам узел цепочки" if ref == own else "")
            if why:
                return f"мост служебной цепочки: {why}"
        elif index == 0 and not same and nodes and not (node or {}).get("bridge"):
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
    if not hops:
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
    exclude = set(_clean_pool(h.get("pool_exclude"))) | ({own} if own else set())
    if h.get("pool_source") == POOL_BRIDGE and bridge_source(h) == BRIDGE_SRC_SETS:
        # favorites bridges: the pool computed from the sets (_sync_bridge_sets) is stored in "pool"
        sids = _clean_pool(h.get("pool"))
        if nodes:
            sids = [s for s in sids if not bridge_unfit(_node(nodes, s), own)]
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
        free = [s for s in pool if not bridge_taken(data, chain, s)]     # favorites bridges are never shared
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
    if first.get("kind") == "proxy" and first.get("ref"):
        out.append(("", str(first["ref"])))
    for s in chain.get("subs") or [] if isinstance(chain.get("subs"), list) else []:
        if isinstance(s, dict) and s.get("ref"):
            out.append((str(s.get("id") or ""), str(s["ref"])))
    return out


def _outranks(data: dict, holder: dict, chain: dict) -> bool:
    """The holder chain keeps a shared bridge against `chain`: a holder not bound by the rule (its hop 1 is not
    auto from favorites) always, else the one earlier in "chains"."""
    if not favorites_bridge(holder):
        return True
    ids = [str(c.get("id") or "") for c in (data or {}).get("chains", [])]
    a, b = str(holder.get("id") or ""), str((chain or {}).get("id") or "")
    return (ids.index(a) if a in ids else 10 ** 6) < (ids.index(b) if b in ids else 10 ** 6)


def bridge_holders(data: Optional[dict], chain: Optional[dict]) -> dict[str, tuple[str, bool]]:
    """{bridge sid: (who holds it, outranks this chain)} - the hop 1 bridges of every OTHER chain and of its
    failover units. A favorites hop 1 (favorites_bridge) does not pick such a bridge; its current bridge yields
    only to a holder that outranks it (_outranks: no ping-pong of two chains on one bridge)."""
    out: dict[str, tuple[str, bool]] = {}
    me = str((chain or {}).get("id") or "")
    for c in (data or {}).get("chains", []) if isinstance(data, dict) else []:
        if not isinstance(c, dict) or str(c.get("id") or "") == me:
            continue
        name = str(c.get("name") or c.get("id") or "")
        rank_main = _outranks(data, c, chain or {})
        sub_hops = {str(s.get("id") or ""): s.get("hop") for s in c.get("subs") or []
                    if isinstance(s, dict) and isinstance(s.get("hop"), dict)} \
            if isinstance(c.get("subs"), list) else {}
        for uid, sid in _unit_refs(c):
            # a sub-chain with its own hop 1 (10.11.2026): bound by the rule by ITS hop
            rank = _outranks(data, {"id": c.get("id"), "hops": [sub_hops[uid]]}, chain or {}) \
                if uid in sub_hops else rank_main
            who = f"{name} ({uid})" if uid else name
            if sid not in out or (rank and not out[sid][1]):
                out[sid] = (who, rank)
    return out


def bridge_taken(data: Optional[dict], chain: Optional[dict], sid: str) -> str:
    """Why the favorites hop 1 of `chain` cannot take bridge `sid` ("" - it can): another chain or unit holds it.
    A bridge the chain (hop 1 or one of its failover units) has now is refused only by a holder that outranks
    the chain."""
    if data is None or not favorites_bridge(chain):
        return ""
    got = bridge_holders(data, chain).get(str(sid or ""))
    if got is None:
        return ""
    if not got[1] and str(sid) in {s for _u, s in _unit_refs(chain or {})}:
        return ""
    return f"{BRIDGE_TAKEN}: {got[0]}"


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
    current = _int(chain.get("bridge_port"))
    if current in BRIDGE_PORTS and current not in others:
        return current
    for p in BRIDGE_PORTS:
        if p not in others and is_free(p):
            chain["bridge_port"] = p
            return p
    raise RuntimeError("нет свободного порта моста для цепочки (2000-2099)")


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
        proto = str(hops[1].get("type") or "") if len(hops) > 1 else ""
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
    """Chains to keep up, in data order: the `auto` ones + those in a chain subgroup of an application of an
    instance with `auto`, while the apps Watcher is on."""
    used: set[str] = set()
    if isinstance(apps_data, dict) and apps_data.get("watcher"):
        for inst, _app, ids in _app_chain_uses(apps_data):
            if inst.get("auto", True):
                used.update(ids)
    return [c["id"] for c in (data or {}).get("chains", []) if c.get("auto") or c.get("id") in used]


#: start tiers of the nodes the chains need (startup order): hop 1 candidates / bridges, other hops, exit nodes
TIER_HOP1, TIER_HOP, TIER_EXIT = 0, 1, 2


def start_tiers(data: Optional[dict], apps_data, instances: Iterable[Any] = ()) -> dict:
    """{sid: tier} of the nodes the chains kept up (needed: auto chains + the ones apps use) wait for: hop 1 refs /
    pools / user favorites sets / apps group members and the bridges of service chains (tier 0), the refs and
    pools of hops 2..N and the node of a service chain (1), the exit nodes riding such a chain (2). The built-in
    sets "all:<type>" are not expanded (every proxy of a type). `instances`: the live proxies (is_bridge_node,
    chain_bridge - duck typed). {} when the data cannot be read."""
    try:
        keep = set(needed(data, apps_data))
    except Exception:
        return {}
    tiers: dict = {}

    def add(sid, tier):
        if isinstance(sid, str) and sid and tier < tiers.get(sid, 99):
            tiers[sid] = tier

    def add_hop(h, tier):
        if h.get("kind") == "group":
            sub = _group_sub(apps_data, h.get("ref", ""))[2]
            for sid in (sub or {}).get("proxies") or []:
                add(sid, tier)
            return
        if h.get("kind") != "proxy" or h.get("reserve"):      # reserved hops run private copies
            return
        add(h.get("ref"), tier)
        add(h.get("pref"), tier)
        for sid in h.get("pool") or []:
            add(sid, tier)
        for ref in hop_sets(h):
            s = find_set(data, ref)
            if s and not s.get("builtin"):
                for sid in s.get("proxies") or []:
                    add(sid, tier)

    instances = list(instances or ())
    try:
        for c in data.get("chains", []) or []:
            if c.get("id") not in keep:
                continue
            hops = list(c.get("hops") or [])
            first = hops[0] if hops else {}
            for i, h in enumerate(hops):
                add_hop(h, TIER_HOP1 if i == 0 else TIER_HOP)
            for h in _sub_hops(c):                             # hop 1 of failover sub-chains
                add_hop(h, TIER_HOP1)
            if is_service(c):
                add(c.get("node"), TIER_HOP)
                if first.get("pool_source") == POOL_BRIDGE and bridge_source(first) != BRIDGE_SRC_SETS:
                    for inst in instances:                    # bridges of the group 🌉 Bridge
                        if getattr(inst, "is_bridge_node", lambda: False)():
                            add((getattr(inst, "cfg", None) or {}).get("sid"), TIER_HOP1)
        for inst in instances:
            cb = getattr(inst, "chain_bridge", lambda: None)()
            if cb and cb.get("chain") in keep:
                add((getattr(inst, "cfg", None) or {}).get("sid"), TIER_EXIT)
    except Exception:
        pass
    return tiers


def needed_nodes(instances: Iterable[Any] = (), data: Optional[dict] = None, apps_data=None) -> set:
    """sids of the nodes the chains kept up need (start_tiers keys) - Auto-Rotation keeps them up and never stops
    them (SYSTEM_PROFILE_SPEC.md 27). "chains" / "apps" are read from the settings when not given; an empty set
    when they cannot be read."""
    try:
        if data is None:
            data = load()
        if apps_data is None:
            import apps_model
            apps_data = apps_model.load()
    except Exception:
        return set()
    return set(start_tiers(data, apps_data, instances))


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
            if h.get("kind") != "proxy":
                continue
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
