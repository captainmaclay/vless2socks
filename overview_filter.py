"""Filter / sort of the Overview cards (user, 12.11.2026): one control in the Overview header narrows the proxy
cards to a proxy type (vless, AmneziaWG, WireGuard, ...), a user group ("finland") or a favorites set of the mod
"chains" ("Избранное", chains_model user sets), and may order the cards by type. No Tk here: the GUI asks
`options` for the menu, `parse` for the stored choice and `apply` for the pool of a render.

Stored in settings.json under SETTINGS_KEY: {"ref": "<filter>", "by_type": bool}; "ref" is "" (all),
"type:<proto>" (TYPE_CATEGORIES proto, or "other" for an unknown link), "group:<group id>" or "set:<set id>".
A filter that points to a deleted group / set shows every proxy (it is kept, so a restored one comes back).
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

import proxy_groups

SETTINGS_KEY = "overview_filter"
ALL = ""
TYPE, GROUP, SET = "type:", "group:", "set:"
OTHER = "other"                      # a proxy whose link has no known type

#: type order of the cards and of the menu: TYPE_CATEGORIES order, unknown types last
TYPE_ORDER: tuple[str, ...] = tuple(c["proto"] for c in proxy_groups.TYPE_CATEGORIES)
_RANK = {p: i for i, p in enumerate(TYPE_ORDER)}
_PROTO_ATTR = "_ovf_proto"           # per instance cache: (url, proto)


# ── stored choice ──
def parse(raw: Any) -> tuple[str, bool]:
    """(filter ref, sort by type) of the stored value; junk -> ("", False)."""
    if not isinstance(raw, dict):
        return ALL, False
    ref = raw.get("ref")
    ref = ref.strip() if isinstance(ref, str) else ""
    if not ref.startswith((TYPE, GROUP, SET)) or ref in (TYPE, GROUP, SET):
        ref = ALL
    return ref, bool(raw.get("by_type"))


def dump(ref: str, by_type: bool) -> dict:
    return {"ref": str(ref or ""), "by_type": bool(by_type)}


def load(get: Optional[Callable[..., Any]] = None) -> tuple[str, bool]:
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    try:
        return parse(get(SETTINGS_KEY, None))
    except Exception:
        return ALL, False


def save(ref: str, by_type: bool, set_: Optional[Callable[[str, Any], None]] = None) -> None:
    if set_ is None:
        import settings_manager
        set_ = settings_manager.set_setting
    set_(SETTINGS_KEY, dump(ref, by_type))


# ── proxy type ──
def proto_of(inst: Any) -> str:
    """The type of the proxy (proxy_groups.proto_of_cfg), OTHER when unknown; cached on the instance while its
    link stays the same."""
    cfg = getattr(inst, "cfg", None)
    url = str(cfg.get("url") or "") if isinstance(cfg, dict) else ""
    cached = getattr(inst, _PROTO_ATTR, None)
    if isinstance(cached, tuple) and cached[0] == url:
        return cached[1]
    proto = proxy_groups.proto_of_cfg(cfg) or OTHER
    try:
        setattr(inst, _PROTO_ATTR, (url, proto))
    except Exception:
        pass
    return proto


def type_rank(proto: str) -> int:
    return _RANK.get(proto, len(TYPE_ORDER))


def sort_by_type(pool: Iterable[Any]) -> list:
    """Cards ordered by type (TYPE_ORDER, unknown last); the order inside a type stays (stable sort)."""
    return sorted(pool, key=lambda inst: type_rank(proto_of(inst)))


def type_title(proto: str) -> tuple[str, str]:
    """(icon, title) of a type."""
    cat = next((c for c in proxy_groups.TYPE_CATEGORIES if c["proto"] == proto), None)
    return (cat["icon"], cat["name"]) if cat else ("❔", "")


def ports_text(inst: Any, host: str, port: Any, tail: str) -> str:
    """The ports line of an Overview card: the upstream type first ("AmneziaWG · SOCKS5: 127.0.0.1:1324  |  ..."),
    since "SOCKS5:" / "HTTP:" are the local inbound of every proxy, not its type; no type for an unknown link."""
    name = type_title(proto_of(inst))[1]
    return f"{name + ' · ' if name else ''}SOCKS5: {host}:{port}  |  {tail}"


# ── favorites sets of the mod "chains" ──
def user_sets(chains_data: Any) -> list[dict]:
    """The user favorites sets (chains_model normalized data "sets"): [{"id", "name", "types", "proxies"}]."""
    items = (chains_data or {}).get("sets") if isinstance(chains_data, dict) else None
    out = []
    for s in items if isinstance(items, list) else []:
        if isinstance(s, dict) and str(s.get("id") or ""):
            types = s.get("types") if isinstance(s.get("types"), list) and s.get("types") else [s.get("type")]
            out.append({"id": str(s["id"]), "name": str(s.get("name") or s["id"]),
                        "types": [str(x) for x in types if x],
                        "proxies": [str(x) for x in s.get("proxies") or [] if isinstance(x, str)]})
    return out


def load_sets() -> list[dict]:
    """User favorites sets of settings.json "chains" ([] when the mod data cannot be read)."""
    try:
        import chains_model
        return user_sets(chains_model.load())
    except Exception:
        return []


def set_member_sids(set_: Mapping) -> frozenset:
    return frozenset(set_.get("proxies") or ())


def in_set(inst: Any, set_: Mapping, sids: Optional[frozenset] = None) -> bool:
    """A proxy is in a set (as chains_model.set_members with NODE_LIST): its service name is in the set and its type
    is one of the set's types."""
    cfg = getattr(inst, "cfg", None)
    sid = str(cfg.get("sid") or "") if isinstance(cfg, dict) else ""
    if not sid or sid not in (sids if sids is not None else set_member_sids(set_)):
        return False
    types = set_.get("types") or ()
    return not types or proto_of(inst) in types


# ── filter ──
def resolve(ref: str, groups: Sequence[Mapping], sets: Sequence[Mapping]) -> Optional[dict]:
    """The filter target of a ref: {"kind", "key", "name", "icon"}; None - all (or a deleted group / set)."""
    if ref.startswith(TYPE):
        proto = ref[len(TYPE):]
        if proto != OTHER and proto not in TYPE_ORDER:
            return None
        icon, name = type_title(proto)
        return {"kind": "type", "key": proto, "name": name, "icon": icon}
    if ref.startswith(GROUP):
        g = next((g for g in groups if g.get("id") == ref[len(GROUP):]), None)
        return {"kind": "group", "key": g["id"], "name": g.get("name") or g["id"], "icon": "📁"} if g else None
    if ref.startswith(SET):
        s = next((s for s in sets if s.get("id") == ref[len(SET):]), None)
        return {"kind": "set", "key": s["id"], "name": s.get("name") or s["id"], "icon": "★", "set": s} \
            if s else None
    return None


def predicate(ref: str, groups: Sequence[Mapping], sets: Sequence[Mapping],
              member_ids: Optional[Callable[[Any], Iterable[str]]] = None) -> Optional[Callable[[Any], bool]]:
    """A cheap test of a card for the filter (resolved once per render); None - no filter (all, or the group /
    set of the filter is gone). `member_ids(inst)` - the group ids of a proxy (the render has them already)."""
    target = resolve(ref, groups, sets)
    if target is None:
        return None
    kind, key = target["kind"], target["key"]
    if kind == "type":
        return lambda inst: proto_of(inst) == key
    if kind == "group":
        if member_ids is None:
            known = {g["id"] for g in groups}
            member_ids = lambda inst: inst.get_group_ids(known)          # noqa: E731
        return lambda inst: key in member_ids(inst)
    set_ = target["set"]
    sids = set_member_sids(set_)
    return lambda inst: in_set(inst, set_, sids)


def apply(pool: Iterable[Any], ref: str, by_type: bool, groups: Sequence[Mapping] = (),
          sets: Sequence[Mapping] = (), member_ids: Optional[Callable[[Any], Iterable[str]]] = None) -> list:
    """The pool of a render narrowed by the filter, then ordered by type when asked (the order inside stays)."""
    test = predicate(ref, groups, sets, member_ids)
    out = [inst for inst in pool if test(inst)] if test is not None else list(pool)
    return sort_by_type(out) if by_type else out


def options(instances: Sequence[Any], groups: Sequence[Mapping], sets: Sequence[Mapping],
            member_ids: Optional[Callable[[Any], Iterable[str]]] = None) -> list[dict]:
    """Menu entries: [{"section": "all"|"type"|"group"|"set", "ref", "icon", "name", "count"}]. Every type of
    TYPE_CATEGORIES (and "other" while some proxy has an unknown link), every user group, every user set."""
    protos = [proto_of(i) for i in instances]
    out = [{"section": "all", "ref": ALL, "icon": "", "name": "", "count": len(instances)}]
    for proto in TYPE_ORDER + ((OTHER,) if OTHER in protos else ()):
        icon, name = type_title(proto)
        out.append({"section": "type", "ref": TYPE + proto, "icon": icon, "name": name,
                    "count": protos.count(proto)})
    if member_ids is None:
        known = {g["id"] for g in groups}
        member_ids = lambda inst: inst.get_group_ids(known)              # noqa: E731
    ids = [set(member_ids(i)) for i in instances]
    for g in groups:
        out.append({"section": "group", "ref": GROUP + g["id"], "icon": "📁", "name": g.get("name") or g["id"],
                    "count": sum(1 for m in ids if g["id"] in m)})
    for s in sets:
        sids = set_member_sids(s)
        out.append({"section": "set", "ref": SET + s["id"], "icon": "★", "name": s.get("name") or s["id"],
                    "count": sum(1 for i in instances if in_set(i, s, sids))})
    return out
