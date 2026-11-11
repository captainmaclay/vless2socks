"""Failover sub-chains of a chain (SYSTEM_PROFILE_SPEC.md 15.8 C, MODS_CONTRACT.md "Failover sub-chains"): the pure
model - storage in settings.json "chains", ports of the units, roles, the health state machine. No tkinter, no IO.

A chain may have up to MAX_SUBS sub-chains. A UNIT is the main one or a sub: the same hops as the chain except hop 1
(every unit rides its own bridge, the bridges of the units differ where the pool allows it), its own xray process on
its own STABLE internal ports. Storage (only while the chain has subs):

    "unit": {"id": "unit-1", "port": 1907, "bridge_port": 2004}          # the main unit (hop 1 = hops[0].ref)
    "subs": [{"id": "unit-2", "ref": "Proxy-2", "port": 1908, "bridge_port": 2005, "hop": {...}}, ...]
    "failover": "standard"                                               # "Стандартная отказоустойчивость"

Every sub has its OWN hop 1 ("hop", a hop of chains_model with kind "proxy" and ref = its bridge, 10.11.2026):
its favorites, auto, pool, lock; "ref" mirrors hop["ref"] (an old record without "hop" reads hop 1 of the main
unit with the ref of the sub). Hops 2..N are the same for every unit.

`port` - the unit's internal chain port (CHAIN_PORTS; SOCKS, HTTP on port + HTTP_OFFSET), `bridge_port` - its
internal bridge port (BRIDGE_PORTS; node mode only, 0 otherwise). 0 - not allocated yet (the Watcher allocates it at
the first start, chains_failover.allocate_unit_ports). The chain's own `port` / `bridge_port` stay its PUBLIC ports -
the front holds them. The main unit is the active one; a switch swaps the roles (`swap`): the ids, refs and ports go
with the units (a unit keeps its process), only which of them is the main one changes.

chains_model imports this module (normalize, port allocation); this module imports chains_model only lazily.
"""

from __future__ import annotations

import copy
import re
from typing import Any, Callable, Optional

MAX_SUBS = 3
UNIT_PREFIX = "unit-"
_UNIT_RE = re.compile(r"^unit-(\d+)$")
FAILS_TO_SWITCH = 3                       # the active unit fails this many probes in a row -> switch at once
                                          # (2 switched chain-14 58 times / h on slow answers, 11.11.2026)


def _cm():
    import chains_model
    return chains_model


def _int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ── reading ──
def has_subs(chain: Optional[dict]) -> bool:
    return bool((chain or {}).get("subs"))


def units(chain: Optional[dict]) -> list[dict]:
    """[{"id", "ref", "port", "bridge_port", "main"}] - the main unit first, then the subs in order; [] without subs."""
    c = chain or {}
    if not has_subs(c):
        return []
    hops = c.get("hops") or [{}]
    main = c.get("unit") or {}
    out = [{"id": str(main.get("id") or "unit-1"), "ref": str(hops[0].get("ref") or ""),
            "port": _int(main.get("port")), "bridge_port": _int(main.get("bridge_port")), "main": True}]
    for s in c.get("subs") or []:
        ref = str(s.get("ref") or "") or str((s.get("hop") if isinstance(s.get("hop"), dict) else {}).get("ref")
                                            or "")
        out.append({"id": str(s.get("id") or ""), "ref": ref, "port": _int(s.get("port")),
                    "bridge_port": _int(s.get("bridge_port")), "main": False})
    return out


def main_id(chain: Optional[dict]) -> str:
    return str(((chain or {}).get("unit") or {}).get("id") or "unit-1")


def _sub(chain: Optional[dict], uid: Optional[str]) -> Optional[dict]:
    if not uid:
        return None
    return next((s for s in (chain or {}).get("subs") or [] if isinstance(s, dict) and s.get("id") == uid), None)


def _built_hop(chain: dict, ref: str) -> dict:
    """Hop 1 of an old sub-chain without "hop": a copy of hop 1 of the main unit with the sub's bridge."""
    hops = chain.get("hops") or []
    h = copy.deepcopy(hops[0]) if hops else {"kind": "proxy"}
    h.pop("id", None)                        # the hop service id belongs to hop 1 of the chain
    h["ref"] = str(ref or "")
    return h


def unit_hop(chain: dict, uid: Optional[str]) -> dict:
    """Hop 1 of unit `uid` - the LIVE dict: the main unit (uid None / "" / its id) - chain["hops"][0]; a sub - its
    "hop" (an old record gets it built from hop 1 of the main unit and stored in the sub). KeyError - no unit."""
    s = _sub(chain, uid)
    if s is None:
        hops = chain.get("hops") or []
        if (not uid or uid == main_id(chain)) and hops:
            return hops[0]
        raise KeyError(uid)
    h = s.get("hop")
    if not isinstance(h, dict) or h.get("kind") != "proxy":
        h = s["hop"] = _built_hop(chain, str(s.get("ref") or ""))
    elif s.get("ref") and h.get("ref") != s["ref"]:
        h["ref"] = str(s["ref"])            # "ref" is the source of truth (an old writer changed only it)
    return h


def unit_chain(chain: dict, uid: Optional[str]) -> dict:
    """A deep copy of the chain where hops[0] is hop 1 of unit `uid`, without "subs" / "unit": a plain chain (the
    picture of the unit, chains_model.pool_candidates of its hop 1). KeyError - no unit."""
    h = copy.deepcopy(unit_hop(chain, uid))
    c = copy.deepcopy({k: v for k, v in chain.items() if k not in ("subs", "unit")})
    if c.get("hops"):
        c["hops"][0] = h
    return c


def set_unit_hop(chain: dict, uid: Optional[str], hop: dict) -> None:
    """Replace hop 1 of unit `uid` (the main unit - hops[0], its hop service id stays) with `hop` cleaned as any
    hop 1 (chains_model._clean_hops); the sub's "ref" follows. ValueError: not a proxy hop with a ref, no unit."""
    cm = _cm()
    if not isinstance(hop, dict):
        raise ValueError("звено 1 единицы - не звено")
    got = cm._clean_hops([hop])
    if not got or got[0].get("kind") != "proxy":
        raise ValueError("звено 1 единицы - только прокси (с выбранным прокси)")
    h = got[0]
    h.pop("id", None)
    s = _sub(chain, uid)
    if s is None:
        hops = chain.get("hops") or []
        if not hops or (uid and uid != main_id(chain)):
            raise ValueError("нет такой единицы")
        hid = hops[0].get("id")
        if hid:
            h["id"] = hid
        hops[0].clear()
        hops[0].update(h)
        return
    if isinstance(s.get("hop"), dict):
        s["hop"].clear()
        s["hop"].update(h)
    else:
        s["hop"] = h
    s["ref"] = h["ref"]


def unit_of(chain: Optional[dict], uid: str) -> Optional[dict]:
    return next((u for u in units(chain) if u["id"] == uid), None)


def unit_ports(data: Optional[dict], key: str = "port", skip: Optional[tuple] = None) -> set[int]:
    """Every internal port `key` ("port" / "bridge_port") of every unit of every chain; `skip` - (chain id, unit
    id) left out (the unit being allocated)."""
    out: set[int] = set()
    for c in (data or {}).get("chains", []):
        for u in units(c):
            if skip and (c.get("id"), u["id"]) == skip:
                continue
            if u.get(key):
                out.add(int(u[key]))
    return out


def sub_problem(chain: Optional[dict], nodes=(), apps_data=None) -> str:
    """Why "＋ Сабцепочка" is not possible ("" - it is)."""
    return _problem(chain, nodes, apps_data, count=True)


def _problem(chain: Optional[dict], nodes=(), apps_data=None, count: bool = True) -> str:
    c = chain or {}
    hops = c.get("hops") or []
    if not hops:
        return "в цепочке нет звеньев"
    if count and len(c.get("subs") or []) >= MAX_SUBS:
        return f"не больше {MAX_SUBS} сабцепочек"
    if hops[0].get("kind") != "proxy":
        return "bridge1 - группа приложения: сабцепочки только у цепочки с прокси в bridge1"
    if hops[0].get("lock"):
        return "bridge1 закреплён 🔒: сабцепочке нечего подбирать"
    cm = _cm()
    if any(cm.hop_reserve(h) for h in hops[1:]):
        return "резервные звенья (приватные копии) с сабцепочками не поддерживаются"
    if has_openvpn(c, nodes):
        return OPENVPN_NO_SUBS
    return ""


#: decision of the user 10.11.2026: no failover sub-chains for OpenVPN (it cannot ride a chain bridge, 15.8 A3)
OPENVPN_NO_SUBS = "OpenVPN: сабцепочки не поддерживаются"


def has_openvpn(chain: Optional[dict], nodes=()) -> bool:
    """A hop 2..N of the chain (or its node) is OpenVPN: by the hop type or by NODE_LIST (hop 1 - the bridge - is
    picked per unit and is not the protocol of the chain)."""
    c = chain or {}
    refs = {str(c.get("node") or "")}
    for h in (c.get("hops") or [])[1:]:
        if h.get("type") == "openvpn":
            return True
        if h.get("kind") == "proxy":
            refs.add(str(h.get("ref") or ""))
    for n in nodes or ():
        if isinstance(n, dict) and str(n.get("sid") or "") in refs and n.get("proto") == "openvpn":
            return True
    return False


def bridge_pool(chain: dict, nodes=(), apps_data=None, data=None, uid: Optional[str] = None) -> list[dict]:
    """The bridges unit `uid` (None / the main id - the main unit) may take: chains_model.pool_candidates of ITS
    hop 1 (the dynamic bridge pool of a service chain, the favorites / own pool of an auto hop) without the refused
    ones; a hop 1 without a pool (or locked) - the proxy of that hop itself. Bridges of a sub-chain, and of an auto
    main unit of a chain with subs, are never from Russia / Belarus (chains_model.unit_bridge_unfit).
    [{"sid", "port", "running", ...}]."""
    cm = _cm()
    if not chain.get("hops"):
        return []
    sub = _sub(chain, uid)
    uc = unit_chain(chain, uid) if sub is not None else chain
    h = uc["hops"][0]
    auto = bool((cm.hop_auto(h) or h.get("pool_source")) and not h.get("lock"))
    if auto:
        out = [c for c in cm.pool_candidates(uc, 0, nodes=nodes, apps_data=apps_data, data=data) if not c["why"]]
    else:
        out = [c for c in cm.pool_candidates(uc, 0, sids=[h.get("ref", "")], nodes=nodes, apps_data=apps_data,
                                             data=data) if not c["why"]]
    if sub is not None or (auto and has_subs(chain)):
        out = [c for c in out if not cm.unit_bridge_unfit(cm._node(nodes, c["sid"]))]
    return out


def free_bridge(chain: dict, nodes=(), apps_data=None, data=None, skip_unit: str = "") -> str:
    """A bridge for a (new) unit `skip_unit` (from ITS pool): the first pool bridge not used by another unit,
    running ones first; else the first running one; else the ref of its hop 1. A favorites hop 1 never shares:
    ValueError when no free bridge is left."""
    sub = _sub(chain, skip_unit)
    uid = skip_unit if sub is not None else None
    used = {u["ref"] for u in units(chain) if u["id"] != skip_unit} or {str((chain.get("hops") or [{}])[0]
                                                                           .get("ref") or "")}
    pool = bridge_pool(chain, nodes, apps_data, data, uid=uid)
    for want_running in (True, False):
        for c in pool:
            if c["sid"] not in used and (c["running"] or not want_running):
                return c["sid"]
    cm = _cm()
    first = unit_hop(chain, uid) if (uid or chain.get("hops")) else {}
    if cm.favorites_bridge({"hops": [first]}) or (sub is not None and cm.hop_sets(first)):
        # favorites bridges are never shared (decision of the user 10.11.2026)
        raise ValueError("нет свободного моста в наборах избранного: все заняты другими цепочками и единицами "
                         "(или из России / Беларуси)")
    running = [c["sid"] for c in pool if c["running"]]
    return running[0] if running else str(first.get("ref") or "")


def new_unit_hop(chain: dict, nodes=(), data=None) -> dict:
    """Hop 1 of a new sub-chain (decision of the user 10.11.2026): auto from the failover sets
    (chains_model.failover_sets, "Bridge отказоустойчивости"); a service chain - favorites bridges ("bridge_src":
    "sets", any proxy type); an ordinary chain - an auto hop bound to the sets. The ref is picked by free_bridge."""
    cm = _cm()
    ids = cm.failover_sets(data)
    hops = chain.get("hops") or []
    if cm.is_service(chain):
        h = {"kind": "proxy", "ref": "", "auto": True, "pool": [], "pool_source": cm.POOL_BRIDGE,
             "pool_exclude": [], "pref": "", "bridge_src": cm.BRIDGE_SRC_SETS}
        cm._store_sets(h, ids)
        h["pool"] = cm.onbridge_pool(data, dict(chain, hops=[h] + list(hops[1:])), nodes)
        return h
    h = {"kind": "proxy", "ref": "", "auto": True}
    cm._store_sets(h, ids)
    kinds = cm._union_types([st for st in (cm.find_set(data, x) for x in ids) if st])
    if len(kinds) == 1:
        h["type"] = kinds[0]
    h["pool"] = cm.set_union(data, ids, nodes)
    return h


# ── editing ──
def _next_id(chain: dict) -> str:
    n = 0
    for u in [chain.get("unit") or {}] + list(chain.get("subs") or []):
        m = _UNIT_RE.match(str(u.get("id") or ""))
        if m:
            n = max(n, int(m.group(1)))
    return f"{UNIT_PREFIX}{n + 1}"


def add_sub(chain: dict, nodes=(), apps_data=None, data=None) -> dict:
    """A new sub-chain (ValueError with the reason when it is not possible, nothing changed): its own hop 1
    (new_unit_hop: auto from the failover sets), its bridge - free_bridge (free in every chain and unit, not from
    Russia / Belarus); its ports are allocated by the Watcher at the first start."""
    why = sub_problem(chain, nodes, apps_data)
    if why:
        raise ValueError(why)
    return _add(chain, nodes, apps_data, data)


def _add(chain: dict, nodes, apps_data, data) -> dict:
    before = {k: copy.deepcopy(chain[k]) for k in ("unit", "subs") if k in chain}
    if not chain.get("unit"):
        chain["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
    chain.setdefault("subs", [])
    sub = {"id": _next_id(chain), "ref": "", "port": 0, "bridge_port": 0,
           "hop": new_unit_hop(chain, nodes, data)}
    chain["subs"].append(sub)
    try:
        ref = free_bridge(chain, nodes, apps_data, data, skip_unit=sub["id"])
        if not ref:
            raise ValueError("нет свободного моста в наборах Bridge отказоустойчивости")
    except ValueError:                  # no free favorites bridge: nothing is changed
        for k in ("unit", "subs"):
            chain.pop(k, None)
        chain.update(before)
        raise
    h = sub["hop"]
    h["ref"] = sub["ref"] = ref
    if not h.get("pool_source"):
        h["pool"] = _cm()._clean_pool([ref] + list(h.get("pool") or []))
    return sub


# ── "Стандартная отказоустойчивость (3 цепи)" (decision of the user 10.11.2026) ──
STANDARD = "standard"
STANDARD_UNITS = 3


def is_standard(chain: Optional[dict]) -> bool:
    return (chain or {}).get("failover") == STANDARD


def standard_problem(chain: Optional[dict], nodes=(), apps_data=None) -> str:
    """Why the chain cannot get the standard failover ("" - it can): as sub_problem, without the count."""
    return _problem(chain, nodes, apps_data, count=False)


def apply_standard(data: Optional[dict], chain: dict, nodes=(), apps_data=None) -> list[dict]:
    """The standard failover on: chain["failover"] = STANDARD and the chain gets STANDARD_UNITS units (the main one
    + subs added as by "＋ Сабцепочка"; more subs stay). Returns the added subs. ValueError with the reason -
    nothing changed."""
    why = standard_problem(chain, nodes, apps_data)
    if why:
        raise ValueError(why)
    before = {k: copy.deepcopy(chain[k]) for k in ("unit", "subs", "failover") if k in chain}
    added = []
    try:
        while 1 + len(chain.get("subs") or []) < STANDARD_UNITS:
            added.append(_add(chain, nodes, apps_data, data))
    except ValueError:
        for k in ("unit", "subs", "failover"):
            chain.pop(k, None)
        chain.update(before)
        raise
    chain["failover"] = STANDARD
    return added


def clear_standard(chain: dict) -> None:
    """The standard failover off: the flag goes and every sub-chain is deleted (a plain chain again)."""
    chain.pop("failover", None)
    chain.pop("subs", None)
    chain.pop("unit", None)


def remove_sub(chain: dict, uid: str) -> bool:
    """Delete a sub-chain (not the main unit). The last one gone - the chain works without a front again. A chain
    with the standard failover loses the flag (nothing is added back automatically)."""
    subs = list(chain.get("subs") or [])
    keep = [s for s in subs if s.get("id") != uid]
    if len(keep) == len(subs):
        return False
    chain.pop("failover", None)
    if keep:
        chain["subs"] = keep
    else:
        chain.pop("subs", None)
        chain.pop("unit", None)
    return True


def swap(chain: dict, uid: str) -> bool:
    """Unit `uid` (a sub) becomes the main one, the main one becomes that sub (at its place in the list): the ids,
    refs, ports AND hop 1 settings go with the units (the sub's "hop" becomes hops[0] - the hop service id of
    hops[0] stays there; the old hops[0] becomes the sub's "hop"). False - no such sub."""
    subs = chain.get("subs") or []
    k = next((i for i, s in enumerate(subs) if s.get("id") == uid), None)
    if k is None or not chain.get("hops"):
        return False
    main = dict(chain.get("unit") or {"id": "unit-1", "port": 0, "bridge_port": 0})
    sub = subs[k]
    first = chain["hops"][0]
    sub_hop = copy.deepcopy(unit_hop(chain, uid))
    old_hop = copy.deepcopy(first)
    hid = old_hop.pop("id", None)
    sub_hop.pop("id", None)
    if hid:
        sub_hop["id"] = hid
    first.clear()
    first.update(sub_hop)
    chain["unit"] = {"id": sub["id"], "port": _int(sub.get("port")), "bridge_port": _int(sub.get("bridge_port"))}
    subs[k] = {"id": str(main.get("id") or "unit-1"), "ref": str(old_hop.get("ref") or ""),
               "port": _int(main.get("port")), "bridge_port": _int(main.get("bridge_port")), "hop": old_hop}
    return True


def set_ref(chain: dict, uid: str, sid: str) -> bool:
    """The bridge of unit `uid` (the main unit - hop 1 itself; a sub - its "ref" and its hop 1)."""
    if (chain.get("unit") or {}).get("id") == uid:
        if not chain.get("hops"):
            return False
        chain["hops"][0]["ref"] = str(sid)
        return True
    for s in chain.get("subs") or []:
        if s.get("id") == uid:
            unit_hop(chain, uid)["ref"] = str(sid)
            s["ref"] = str(sid)
            return True
    return False


def allocate_unit_ports(data: dict, cid: str, node_ports=(), is_free: Optional[Callable[[int], bool]] = None,
                        node_mode: bool = False) -> bool:
    """Stable internal ports of every unit of the chain: a stored one stays while nobody else has it; else the first
    free of CHAIN_PORTS (not a chain / unit / node port, free right now) and, in node mode, of BRIDGE_PORTS.
    Stored in the units. True - something changed. RuntimeError - no free port."""
    cm = _cm()
    chain = cm.find(data, cid)
    if chain is None or not has_subs(chain):
        return False
    nports: set[int] = set()
    for p in node_ports or ():
        p = cm._node_port(p) if isinstance(p, dict) else _int(p)
        if p:
            nports.add(p)
    changed = False
    records = [chain.setdefault("unit", {"id": "unit-1", "port": 0, "bridge_port": 0})] + list(chain["subs"])
    for rec in records:
        uid = str(rec.get("id") or "")
        chain_ports = {c.get("port") for c in data.get("chains", []) if c.get("port")}
        taken = chain_ports | unit_ports(data, "port", skip=(cid, uid)) | nports
        cur = _int(rec.get("port"))
        if not (cur in cm.CHAIN_PORTS and cur not in taken):
            free = is_free or cm._port_free
            got = next((p for p in cm.CHAIN_PORTS if p not in taken and free(p)), 0)
            if not got:
                raise RuntimeError("нет свободного порта для сабцепочки (1900-1999)")
            rec["port"] = got
            changed = True
        if node_mode:
            bridges = {c.get("bridge_port") for c in data.get("chains", []) if c.get("bridge_port")}
            taken_b = bridges | unit_ports(data, "bridge_port", skip=(cid, uid))
            cur = _int(rec.get("bridge_port"))
            if not (cur in cm.BRIDGE_PORTS and cur not in taken_b):
                free = is_free or cm._bind_free
                got = next((p for p in cm.BRIDGE_PORTS if p not in taken_b and free(p)), 0)
                if not got:
                    raise RuntimeError("нет свободного порта моста для сабцепочки (2000-2099)")
                rec["bridge_port"] = got
                changed = True
        elif rec.get("bridge_port"):
            rec["bridge_port"] = 0
            changed = True
    return changed


# ── normalize (called by chains_model.normalize) ──
def clean(raw: dict, chain: dict, seen_ports: set, seen_bridges: set) -> None:
    """The "unit" / "subs" of a stored chain into `chain`: valid ids (unit-<N>, no repeats), at most MAX_SUBS subs
    with a ref, ports in their ranges and not taken by another chain / unit (else 0 - allocated again); subs only
    with a proxy as hop 1. No subs left - neither key."""
    cm = _cm()
    hops = chain.get("hops") or []
    subs_raw = raw.get("subs") if isinstance(raw.get("subs"), list) else []
    if not subs_raw or not hops or hops[0].get("kind") != "proxy":
        return
    seen_ids: set[str] = set()

    def ports_of(item: dict) -> tuple[int, int]:
        p, b = _int(item.get("port")), _int(item.get("bridge_port"))
        if p not in cm.CHAIN_PORTS or p in seen_ports:
            p = 0
        if p:
            seen_ports.add(p)
        if b not in cm.BRIDGE_PORTS or b in seen_bridges:
            b = 0
        if b:
            seen_bridges.add(b)
        return p, b

    main_raw = raw.get("unit") if isinstance(raw.get("unit"), dict) else {}
    mid = str(main_raw.get("id") or "")
    if not _UNIT_RE.match(mid):
        mid = "unit-1"
    seen_ids.add(mid)
    p, b = ports_of(main_raw)
    subs = []
    for s in subs_raw:
        if len(subs) >= MAX_SUBS:
            break
        if not isinstance(s, dict):
            continue
        hop_raw = s.get("hop") if isinstance(s.get("hop"), dict) else None
        ref = s["ref"].strip() if isinstance(s.get("ref"), str) else ""
        if not ref and hop_raw is not None and isinstance(hop_raw.get("ref"), str):
            ref = hop_raw["ref"].strip()
        if not ref:
            continue
        sid = str(s.get("id") or "")
        if not _UNIT_RE.match(sid) or sid in seen_ids:
            continue
        seen_ids.add(sid)
        sp, sb = ports_of(s)
        # its own hop 1 (10.11.2026): cleaned as any hop 1 ("ref" wins); an old record - hop 1 of the main unit
        got = cm._clean_hops([dict(hop_raw, ref=ref)]) if hop_raw is not None else []
        h = got[0] if got and got[0].get("kind") == "proxy" else _built_hop(chain, ref)
        h.pop("id", None)
        subs.append({"id": sid, "ref": ref, "port": sp, "bridge_port": sb, "hop": h})
    if subs:
        chain["unit"] = {"id": mid, "port": p, "bridge_port": b}
        chain["subs"] = subs
        if raw.get("failover") == STANDARD and 1 + len(subs) >= STANDARD_UNITS:
            chain["failover"] = STANDARD


# ── the health state machine (pure; the runner mods/chains/chains_units.py drives it) ──
class UnitHealth:
    """Health of one unit: `fails` in a row, last ping, killswitch. A unit is ELIGIBLE (the front may route to it)
    only when it is not in killswitch and its last probe passed."""

    def __init__(self, uid: str) -> None:
        self.uid = uid
        self.fails = 0
        self.ok: Optional[bool] = None
        self.ms: Optional[int] = None
        self.kill = False
        self.error = ""

    def eligible(self) -> bool:
        return not self.kill and self.ok is True

    def as_dict(self) -> dict:
        return {"id": self.uid, "ok": self.ok, "ms": self.ms, "kill": self.kill, "fails": self.fails,
                "error": self.error}


def record(h: UnitHealth, ok: bool, ms: Optional[int]) -> bool:
    """One end-to-end probe of a unit (not in killswitch). True - it has just failed FAILS_TO_SWITCH in a row:
    the killswitch goes on (the caller restarts it closed and re-picks its bridge)."""
    if h.kill:
        return False
    if ok:
        h.fails, h.ok, h.ms, h.error = 0, True, ms, ""
        return False
    h.fails += 1
    if h.fails >= FAILS_TO_SWITCH:
        h.ok, h.ms, h.kill = False, None, True
        h.error = "не отвечает - killswitch, подбирает мост"
        return True
    return False


def lift(h: UnitHealth, ms: Optional[int]) -> None:
    """A working bridge was found and the end-to-end probe passed: the killswitch goes off, the unit is eligible."""
    h.kill, h.fails, h.ok, h.ms, h.error = False, 0, True, ms, ""


def choose_active(active: Optional[str], health: dict) -> Optional[str]:
    """Who the front routes to: the active unit while it is eligible; else the eligible unit with the lowest ping;
    None - all are down (the front sends everything to blackhole)."""
    cur = health.get(active) if active else None
    if cur is not None and not cur.kill:
        if cur.ok is not False:
            return active
    good = [h for h in health.values() if h.eligible()]
    if not good:
        return None
    return min(good, key=lambda h: (h.ms if h.ms is not None else 10 ** 9, h.uid)).uid


def deep(x: Any) -> Any:
    return copy.deepcopy(x)


__all__ = ["MAX_SUBS", "FAILS_TO_SWITCH", "has_subs", "units", "unit_of", "unit_ports", "sub_problem",
           "has_openvpn", "OPENVPN_NO_SUBS", "bridge_pool", "free_bridge", "add_sub", "remove_sub", "swap", "set_ref",
           "allocate_unit_ports", "clean", "main_id", "unit_hop", "unit_chain", "set_unit_hop", "new_unit_hop",
           "STANDARD", "STANDARD_UNITS", "is_standard", "standard_problem", "apply_standard", "clear_standard",
           "UnitHealth", "record", "lift", "choose_active"]
