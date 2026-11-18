"""Mod "Приложения" (mods/apps): TUN for applications - the data model (MODS_CONTRACT.md, "Mod apps").

Pure: no tkinter, no gui import. The host (Overview: category "📦 Приложения", the proxy-card menu) and the mod
(window, Watcher) both read it; only the mod writes it.

Storage: settings.json -> "apps" (so it travels with every .hbak backup and restore):

    {"version": 1, "watcher": false, "counters": {"discord": 2},
     "instances": [
       {"id": "app-1a2b3c", "name": "Приложение1", "auto": true,
        "apps": [
          {"sys": "discord1", "exe": "Discord.exe", "name": "Discord",
           "subs": [{"proto": "vless", "proxies": ["Proxy-3", "Proxy-7"]},
                    {"proto": "wireguard", "proxies": ["Proxy-12"]}]}]}]}

Names (decision of the user 06.11.2026):
- An application (one .exe) is a logical proxy group with a SERVICE name `<stem><N>` ("discord1"): given once from
  the .exe name, never changed, never reused (`counters` keeps the last number of every stem, the next copy is +1).
  Links are kept by service names; the user's name ("Discord") is what every screen shows.
- A subgroup is the type of proxy inside the group: service name `<app sys>.<proto>` ("discord1.vless"); its
  proxies are proxy service names (cfg "sid", `Proxy-<n>`, service_names.py), in the user's order.
- An instance ("Приложение1") holds several .exe; the auto flag (Watcher keeps its TUN up) is per instance.

TUN (vless2socks/app_tun.py): one mihomo for all applications. A group with several proxies is a fallback group in
the order subgroups -> proxies: the first live proxy carries the traffic, a dead one hands over to the next.

Chains (MODS_CONTRACT.md, "Mod apps: a chain inside an application"): a subgroup of the type "chain"
({"proto": "chain", "proxies": ["chain-3"]}) holds chain ids of settings.json "chains" (chains_model.py), not proxy
sids. It is not a proxy: memberships / member_sids / needed_sids / subgroups (the Overview) skip it; rules() takes the
local ports of its chains (chains_model.ports) in the same fallback order. The user names of the chains live in
"chains" only (chain_item_title reads them).
"""

from __future__ import annotations

import copy
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

SETTINGS_KEY = "apps"
VERSION = 1
LEGACY_CFG_KEY = "appTun"                 # the old per-proxy program list (proxy tab "TUN для приложений")
CATEGORY_ID = "sys:apps"                  # Overview system category (proxy_groups.SYSTEM_CATEGORIES)
CATEGORY_NAME = "Приложения"
CATEGORY_ICON = "📦"
MAX_NAME_LEN = 40

#: Proxy types a subgroup can have: (id, shown name, URL schemes of instances.json "url")
PROTOS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("vless", "VLESS", ("vless://",)),
    ("wireguard", "WireGuard", ("wireguard://", "wg://")),
    ("amneziawg", "AmneziaWG", ("amneziawg://", "awg://")),
    ("socks5", "SOCKS5", ("socks5://", "socks://")),
    ("openvpn", "OpenVPN", ("openvpn://", "ovpn://")),
    ("chain", "Цепочка", ()),                     # chains of the mod "chains": items are chain ids, not sids
)
PROTO_IDS = tuple(p[0] for p in PROTOS)
CHAIN = "chain"
CHAIN_ICON = "⛓"
PROXY_PROTOS = tuple(p for p in PROTO_IDS if p != CHAIN)     # subgroups of proxies (cfg sid items)

_STEM_RE = re.compile(r"[^a-z0-9_-]+")
_SYS_RE = re.compile(r"^([a-z0-9_-]+?)(\d+)$")


# ── types of proxies ──
def proto_title(proto: str) -> str:
    return next((title for pid, title, _ in PROTOS if pid == proto), proto)


def proto_of_url(url: Any) -> str:
    """"vless://..." -> "vless"; "" for an empty or unknown link (instances.json "url")."""
    text = str(url or "").strip().lower()
    for pid, _title, schemes in PROTOS:
        if text.startswith(schemes):
            return pid
    return ""


# ── names ──
def exe_name(raw: Any) -> str:
    """'C:\\...\\Discord.exe' / 'discord' -> 'Discord.exe' / 'discord.exe' ('' for nothing)."""
    name = Path(str(raw or "").strip().strip('"')).name
    if not name:
        return ""
    return name if name.lower().endswith(".exe") else name + ".exe"


def exe_path(raw: Any) -> str:
    """The full path of a program when `raw` is one ('C:\\...\\Discord.exe'), else '' (a bare name is no path)."""
    text = str(raw or "").strip().strip('"')
    if not text or not exe_name(text) or ("\\" not in text and "/" not in text):
        return ""
    p = Path(text)
    if not p.is_absolute():
        return ""
    return str(p) if p.suffix.lower() == ".exe" else str(p.with_name(exe_name(text)))


def stem_of(exe: str) -> str:
    """'Discord.exe' -> 'discord'; anything but a-z 0-9 _ - dropped; trailing digits too (so that the number of the
    service name is never ambiguous: 'app2.exe' -> 'app'); '' -> 'app'."""
    stem = Path(exe).stem.lower() if exe else ""
    stem = _STEM_RE.sub("", stem).rstrip("0123456789")
    return stem or "app"


def default_app_name(exe: str) -> str:
    stem = Path(exe).stem if exe else ""
    return (stem[:1].upper() + stem[1:]) if stem else "App"


def clean_name(name: Any, fallback: str) -> str:
    text = " ".join(str(name or "").split())[:MAX_NAME_LEN]
    return text or fallback


def sub_sys(app: dict, proto: str) -> str:
    return f"{app['sys']}.{proto}"


def sub_title(app: dict, proto: str) -> str:
    """Shown name of a subgroup: "<user name of the app> · VLESS" ("Discord · ⛓ Цепочка" for chains)."""
    if proto == CHAIN:
        return f"{app['name']} · {CHAIN_ICON} {proto_title(proto)}"
    return f"{app['name']} · {proto_title(proto)}"


def is_chain(sub: dict) -> bool:
    return isinstance(sub, dict) and sub.get("proto") == CHAIN


def proxy_subs(app: dict) -> list:
    """The subgroups of proxies (not chains), in order."""
    return [s for s in app["subs"] if s.get("proto") != CHAIN]


def chain_ids(app: dict) -> list[str]:
    """Chain ids of the app's chain subgroup, in order ([] when it has none)."""
    return [cid for s in app["subs"] if s.get("proto") == CHAIN for cid in s["proxies"]]


def chain_name(chains: Optional[dict], cid: str) -> str:
    """The user name of a chain (settings.json "chains", shared by the mods); the id when it is not there."""
    for c in (chains or {}).get("chains") or []:
        if isinstance(c, dict) and c.get("id") == cid:
            return str(c.get("name") or cid)
    return cid


def chain_item_title(app: dict, cid: str, chains: Optional[dict] = None) -> str:
    """Shown name of one chain of the app's chain subgroup: "Discord · ⛓ discord.wireguard"."""
    return f"{app['name']} · {CHAIN_ICON} {chain_name(chains, cid)}"


# ── load / normalize / save ──
def empty() -> dict:
    return {"version": VERSION, "watcher": False, "counters": {}, "instances": []}


def normalize(raw: Any) -> dict:
    """Any stored value -> a valid model. Broken parts are dropped, never raise. Service names stay as stored;
    a duplicate one (hand edit, broken restore) is dropped with its proxies so that two apps never share a name."""
    out = empty()
    if not isinstance(raw, dict):
        return out
    out["watcher"] = bool(raw.get("watcher", False))
    counters = raw.get("counters") if isinstance(raw.get("counters"), dict) else {}
    out["counters"] = {str(k): int(v) for k, v in counters.items() if isinstance(v, int) and not isinstance(v, bool) and v > 0}
    seen_ids: set[str] = set()
    seen_sys: set[str] = set()
    for n, inst in enumerate(raw.get("instances") or [], 1):
        if not isinstance(inst, dict):
            continue
        iid = str(inst.get("id") or "")
        if not iid or iid in seen_ids:
            iid = new_id()
        seen_ids.add(iid)
        item = {"id": iid, "name": clean_name(inst.get("name"), f"Приложение{n}"),
                "auto": bool(inst.get("auto", True)), "apps": []}
        for app in inst.get("apps") or []:
            if not isinstance(app, dict):
                continue
            exe = exe_name(app.get("exe"))
            sys_name = str(app.get("sys") or "")
            if not exe or not _SYS_RE.match(sys_name) or sys_name in seen_sys:
                continue
            seen_sys.add(sys_name)
            subs, protos = [], set()
            for sub in app.get("subs") or []:
                if not isinstance(sub, dict) or sub.get("proto") not in PROTO_IDS or sub["proto"] in protos:
                    continue
                protos.add(sub["proto"])
                proxies: list[str] = []
                for sid in sub.get("proxies") or []:
                    if isinstance(sid, str) and sid and sid not in proxies:
                        proxies.append(sid)
                subs.append({"proto": sub["proto"], "proxies": proxies})
            entry = {"sys": sys_name, "exe": exe, "name": clean_name(app.get("name"), default_app_name(exe)),
                     "subs": subs}
            path = exe_path(app.get("path"))
            if path and exe_name(path).lower() == exe.lower():        # "path" only when known (old data has none)
                entry["path"] = path
            item["apps"].append(entry)
            m = _SYS_RE.match(sys_name)
            stem, num = m.group(1), int(m.group(2))
            out["counters"][stem] = max(out["counters"].get(stem, 0), num)
        out["instances"].append(item)
    return out


def load(get: Optional[Callable[..., Any]] = None) -> dict:
    if get is None:
        import settings_manager
        get = settings_manager.get_setting
    return normalize(get(SETTINGS_KEY, None))


def save(data: dict, set_: Optional[Callable[[str, Any], None]] = None) -> dict:
    """Normalize and store; returns what was stored."""
    if set_ is None:
        import settings_manager
        set_ = settings_manager.set_setting
    data = normalize(data)
    set_(SETTINGS_KEY, copy.deepcopy(data))
    return data


# ── editing (all functions change `data` in place and return the new / found item) ──
def new_id() -> str:
    return "app-" + uuid.uuid4().hex[:8]


def instance(data: dict, iid: str) -> Optional[dict]:
    return next((i for i in data["instances"] if i["id"] == iid), None)


def find_app(data: dict, sys_name: str) -> tuple[Optional[dict], Optional[dict]]:
    """(instance, app) of the app with this service name."""
    for inst in data["instances"]:
        for app in inst["apps"]:
            if app["sys"] == sys_name:
                return inst, app
    return None, None


def add_instance(data: dict, name: str = "") -> dict:
    taken = {i["name"] for i in data["instances"]}
    n = len(data["instances"]) + 1
    while f"Приложение{n}" in taken:
        n += 1
    inst = {"id": new_id(), "name": clean_name(name, f"Приложение{n}"), "auto": True, "apps": []}
    data["instances"].append(inst)
    return inst


def next_sys(data: dict, exe: str) -> str:
    """'Discord.exe' -> 'discord<N>': N = last number of this stem ever given + 1 (never reused)."""
    stem = stem_of(exe)
    used = data.setdefault("counters", {}).get(stem, 0)
    for inst in data["instances"]:
        for app in inst["apps"]:
            m = _SYS_RE.match(app["sys"])
            if m and m.group(1) == stem:
                used = max(used, int(m.group(2)))
    return f"{stem}{used + 1}"


def add_app(data: dict, iid: str, exe_raw: str, name: str = "") -> dict:
    """Add a program to an instance: a new logical proxy group with a new service name."""
    inst = instance(data, iid)
    exe = exe_name(exe_raw)
    if inst is None:
        raise KeyError(iid)
    if not exe:
        raise ValueError("empty program name")
    sys_name = next_sys(data, exe)
    m = _SYS_RE.match(sys_name)
    data["counters"][m.group(1)] = int(m.group(2))
    app = {"sys": sys_name, "exe": exe, "name": clean_name(name, default_app_name(exe)), "subs": []}
    path = exe_path(exe_raw)
    if path:
        app["path"] = path
    inst["apps"].append(app)
    return app


def set_path(app: dict, raw: Any) -> bool:
    """Remember where the program lives (the same .exe only). True when it changed."""
    path = exe_path(raw)
    if not path or exe_name(path).lower() != str(app.get("exe") or "").lower() or app.get("path") == path:
        return False
    app["path"] = path
    return True


def add_sub(app: dict, proto: str) -> dict:
    """The subgroup of this type (created at the end when missing)."""
    if proto not in PROTO_IDS:
        raise ValueError(proto)
    for sub in app["subs"]:
        if sub["proto"] == proto:
            return sub
    sub = {"proto": proto, "proxies": []}
    app["subs"].append(sub)
    return sub


def set_proxies(app: dict, proto: str, sids: Iterable[str]) -> dict:
    sub = add_sub(app, proto)
    out: list[str] = []
    for sid in sids:
        if sid and sid not in out:
            out.append(sid)
    sub["proxies"] = out
    return sub


def remove_sub(app: dict, proto: str) -> bool:
    before = len(app["subs"])
    app["subs"] = [s for s in app["subs"] if s["proto"] != proto]
    return len(app["subs"]) != before


def move(items: list, index: int, delta: int) -> bool:
    j = index + delta
    if not (0 <= index < len(items) and 0 <= j < len(items)):
        return False
    items[index], items[j] = items[j], items[index]
    return True


def remove_app(data: dict, sys_name: str) -> bool:
    for inst in data["instances"]:
        before = len(inst["apps"])
        inst["apps"] = [a for a in inst["apps"] if a["sys"] != sys_name]
        if len(inst["apps"]) != before:
            return True
    return False


# ── the applications of a chain (the page "Приложения цепочки" of both mods, 13.11.2026) ──
def put_chain_first(app: dict, cid: str) -> None:
    """The chain subgroup goes FIRST in the app's fallback order, with `cid` first in it."""
    sub = next((s for s in app["subs"] if s["proto"] == CHAIN), None)
    if sub is None:
        sub = {"proto": CHAIN, "proxies": []}
    else:
        app["subs"].remove(sub)
    app["subs"].insert(0, sub)
    sub["proxies"] = [cid] + [c for c in sub["proxies"] if c != cid]


def apps_of_chain(data: dict, cid: str) -> list[tuple[dict, dict]]:
    """(instance, app) of every application whose chain subgroup holds `cid`, in the stored order."""
    return [(inst, app) for inst in data["instances"] for app in inst["apps"] if cid in chain_ids(app)]


# The site each known program needs (lower-case .exe -> hosts): the probe of a chain that carries the program
# checks a TLS handshake with them too (chain_runtime.probe hosts=). 13.11.2026: chain-20 passed every probe while
# its active unit let no real site through - Discord did not load and the failover never switched.
APP_PROBE_HOSTS: dict[str, tuple[str, ...]] = {
    "discord.exe": ("discord.com",),
    "discordptb.exe": ("discord.com",),
    "discordcanary.exe": ("discord.com",),
    "telegram.exe": ("telegram.org",),
    "ayugram.exe": ("telegram.org",),
}


def probe_hosts(data: Optional[dict], cid: str) -> tuple[str, ...]:
    """The hosts the probe of chain `cid` must reach: the sites of the programs that go through it (in their
    stored order, no repeats; () when none is known or `data` is not there). Never raises."""
    try:
        out: list[str] = []
        for _inst, app in apps_of_chain(data or empty(), cid):
            for h in APP_PROBE_HOSTS.get(str(app.get("exe") or "").lower(), ()):
                if h not in out:
                    out.append(h)
        return tuple(out)
    except Exception:
        return ()


def attach_chain(data: dict, cid: str, exe_raw: str, iid: str = "", name: str = "") -> tuple[dict, bool]:
    """"+ App.exe" of a chain: the program goes through `cid` - its chain subgroup first, the chain first in it.
    A program already known (the same .exe; the one in instance `iid` first) gets the chain; else a new application
    in instance `iid` (else the first one, else a new instance). Returns (app, created). ValueError - no program."""
    exe = exe_name(exe_raw)
    if not exe:
        raise ValueError("empty program name")
    known = [(inst, app) for inst in data["instances"] for app in inst["apps"] if app["exe"].lower() == exe.lower()]
    known.sort(key=lambda pair: pair[0]["id"] != iid)
    if known:
        app, created = known[0][1], False
        set_path(app, exe_raw)
    else:
        inst = instance(data, iid) if iid else None
        if inst is None:
            inst = data["instances"][0] if data["instances"] else add_instance(data)
        app, created = add_app(data, inst["id"], exe_raw, name), True
    put_chain_first(app, cid)
    return app, created


def detach_chain(app: dict, cid: str) -> bool:
    """The program no longer goes through `cid` (its chain subgroup without it; an empty one goes away)."""
    sub = next((s for s in app["subs"] if s["proto"] == CHAIN), None)
    if sub is None or cid not in sub["proxies"]:
        return False
    sub["proxies"] = [c for c in sub["proxies"] if c != cid]
    if not sub["proxies"]:
        app["subs"].remove(sub)
    return True


def remove_instance(data: dict, iid: str) -> bool:
    before = len(data["instances"])
    data["instances"] = [i for i in data["instances"] if i["id"] != iid]
    return len(data["instances"]) != before


# ── membership (host: Overview category and the proxy-card menu) ──
@dataclass(frozen=True)
class Membership:
    """A proxy in a subgroup: where it belongs, by service names, with the names to show."""
    instance_id: str
    instance_name: str
    app_sys: str
    app_name: str
    exe: str
    proto: str
    position: int                       # 1-based place in the subgroup (fallback order)

    @property
    def sub_sys(self) -> str:
        return f"{self.app_sys}.{self.proto}"

    @property
    def title(self) -> str:
        """"Приложение1 › Discord · VLESS" - the user's names only."""
        return f"{self.instance_name} › {self.app_name} · {proto_title(self.proto)}"


def memberships(data: dict) -> dict[str, list[Membership]]:
    """proxy sid -> where it is (in instance / app / subgroup order)."""
    out: dict[str, list[Membership]] = {}
    for inst in data["instances"]:
        for app in inst["apps"]:
            for sub in proxy_subs(app):                 # chains are not proxies
                for pos, sid in enumerate(sub["proxies"], 1):
                    out.setdefault(sid, []).append(Membership(
                        inst["id"], inst["name"], app["sys"], app["name"], app["exe"], sub["proto"], pos))
    return out


def member_sids(data: dict) -> set[str]:
    return set(memberships(data))


@dataclass(frozen=True)
class SubgroupView:
    """One subgroup of the Overview category, in display order."""
    instance_name: str
    app_name: str
    app_sys: str
    exe: str
    proto: str
    sids: tuple[str, ...]
    auto: bool

    @property
    def sys(self) -> str:
        return f"{self.app_sys}.{self.proto}"

    @property
    def title(self) -> str:
        return f"{self.instance_name} › {self.app_name} · {proto_title(self.proto)}"


def subgroups(data: dict) -> list[SubgroupView]:
    """Subgroups of proxies (the Overview shows proxy cards; a chain subgroup has none)."""
    out = []
    for inst in data["instances"]:
        for app in inst["apps"]:
            for sub in proxy_subs(app):
                out.append(SubgroupView(inst["name"], app["name"], app["sys"], app["exe"], sub["proto"],
                                        tuple(sub["proxies"]), inst["auto"]))
    return out


# ── TUN rules (Watcher) ──
@dataclass
class GroupRule:
    """One application group for mihomo: its programs -> fallback over `ports` (in order)."""
    group: str                          # app service name, e.g. "discord1"
    apps: list[str]                     # ["Discord.exe"]
    ports: list[int]
    sids: list[str] = field(default_factory=list)
    label: str = ""
    chains: list[str] = field(default_factory=list)     # ids of the chains whose ports are in `ports`


def node_ports(nodes: Iterable[dict]) -> dict[str, int]:
    """NODE_LIST -> {sid: port}."""
    out: dict[str, int] = {}
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        try:
            sid, port = str(n.get("sid") or ""), int(n.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if sid and port:
            out[sid] = port
    return out


def chain_ports(chains: Optional[dict], state: Optional[dict] = None) -> dict[str, int]:
    """{chain id: local port} of settings.json "chains" (chains_model.ports): a chain without a port is left out.
    With `state` (chains_model.load_state()) a chain whose last check failed (ok false) is left out too; a chain
    with no state entry stays (not checked yet)."""
    if not chains:
        return {}
    import chains_model
    try:
        ports = dict(chains_model.ports(chains))
    except Exception:
        return {}
    out: dict[str, int] = {}
    for cid, port in ports.items():
        try:
            port = int(port or 0)
        except (TypeError, ValueError):
            continue
        entry = (state or {}).get(cid)
        if port and not (isinstance(entry, dict) and entry.get("ok") is False):
            out[str(cid)] = port
    return out


def rules(data: dict, nodes: Iterable[dict], only_auto: bool = True, chains: Optional[dict] = None,
          chain_state: Optional[dict] = None) -> list[GroupRule]:
    """Rules of the apps the Watcher keeps up: every app of an instance with the auto flag (all instances with
    only_auto=False) that has at least one proxy known to the host or one chain with a port (`chains` - settings.json
    "chains", see chain_ports). Proxies the host no longer has are skipped. The order is the fallback order:
    subgroups -> their proxies / chains."""
    ports_of = node_ports(nodes)
    chain_port = chain_ports(chains, chain_state)
    out: list[GroupRule] = []
    seen_exe: set[str] = set()
    for inst in data["instances"]:
        if only_auto and not inst["auto"]:
            continue
        for app in inst["apps"]:
            ports: list[int] = []
            sids: list[str] = []
            used_chains: list[str] = []
            for sub in app["subs"]:
                chain = sub["proto"] == CHAIN
                for ref in sub["proxies"]:
                    port = chain_port.get(ref) if chain else ports_of.get(ref)
                    if not port:
                        continue
                    (used_chains if chain else sids).append(ref)
                    if port not in ports:
                        ports.append(port)
            # one program can be in one group only (mihomo takes the first PROCESS-NAME rule)
            if not ports or app["exe"].lower() in seen_exe:
                continue
            seen_exe.add(app["exe"].lower())
            out.append(GroupRule(app["sys"], [app["exe"]], ports, sids, f"{inst['name']} › {app['name']}",
                                 used_chains))
    return out


def needed_sids(data: dict, only_auto: bool = True) -> list[str]:
    """Proxies the Watcher keeps running (the selected ones of the auto apps), in order, no repeats."""
    out: list[str] = []
    for inst in data["instances"]:
        if only_auto and not inst["auto"]:
            continue
        for app in inst["apps"]:
            for sub in proxy_subs(app):                 # chains: kept up by the mod "chains"
                for sid in sub["proxies"]:
                    if sid not in out:
                        out.append(sid)
    return out


def signature(rule_list: Iterable[GroupRule]) -> list:
    """What makes two TUN configs equal (Watcher: restart only when it changed)."""
    return [[r.group, [a.lower() for a in r.apps], list(r.ports)] for r in rule_list]


def duplicate_exes(data: dict) -> dict[str, list[str]]:
    """exe (lower case) -> service names of the apps that have it, for exe in more than one app."""
    seen: dict[str, list[str]] = {}
    for inst in data["instances"]:
        for app in inst["apps"]:
            seen.setdefault(app["exe"].lower(), []).append(app["sys"])
    return {k: v for k, v in seen.items() if len(v) > 1}


# ── migration of the old per-proxy field ──
def parse_legacy(text: Any) -> list[str]:
    items = text if isinstance(text, (list, tuple)) else str(text or "").replace(";", ",").split(",")
    out: list[str] = []
    for raw in items:
        exe = exe_name(raw)
        if exe and exe.lower() not in {e.lower() for e in out}:
            out.append(exe)
    return out


def migrate_legacy(data: dict, cfgs: Iterable[dict]) -> list[dict]:
    """The proxy tab's "TUN для приложений" (cfg "appTun") -> the mod: one instance per proxy that had programs
    (named after the proxy), every program an app with one subgroup of the proxy's type holding that proxy.
    Returns the cfgs that had the field (the caller drops it from them and saves instances.json)."""
    touched = []
    for cfg in cfgs:
        exes = parse_legacy(cfg.get(LEGACY_CFG_KEY))
        if LEGACY_CFG_KEY in cfg:
            touched.append(cfg)
        sid = str(cfg.get("sid") or "")
        proto = proto_of_url(cfg.get("url")) or "vless"
        if not exes or not sid:
            continue
        shown = " ".join(str(cfg.get("name") or "").split()) or sid
        inst = add_instance(data, f"TUN: {shown}"[:MAX_NAME_LEN])
        for exe in exes:
            app = add_app(data, inst["id"], exe)
            set_proxies(app, proto, [sid])
    return touched
