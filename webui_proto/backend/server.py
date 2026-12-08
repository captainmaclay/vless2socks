"""Web prototype of the "Цепочки" tab: FastAPI over the CURRENT chains business logic (chains_model, chains_failover,
apps_model). Two modes (configure()):

live (default of app_window): the real settings.json "chains" / "apps" through chains_model.load / save_merged
    (3-way merge with the snapshot loaded for the request, prefer="theirs": edits of the Tk window / the app made
    meanwhile stay), REFRESH to the chains mod + host + mod apps after every write (chains_model.notify), runtime from
    the chains mod control port (runtime.LiveRuntime: VIEWS + STATE, START / STOP / CHECK), nodes from host NODE_LIST.
sandbox: a copy (data/sandbox_settings.json, data/sandbox_nodes.json), mocked runtime ("mock": true); a stub
    settings_manager keeps every default settings access inside the sandbox.

Never logs or returns secrets (no NODE_CONF, no urls, no key hashes).
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlsplit

log = logging.getLogger("webui.server")

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if getattr(sys, "frozen", False):
    PROJECT = Path(sys.executable).resolve().parent
    PROTO = PROJECT / "webui"
else:
    PROTO = HERE.parent
    PROJECT = PROTO.parent
MODS_CHAINS = PROJECT / "mods" / "chains"
for _p in (str(PROJECT),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
if str(MODS_CHAINS) not in sys.path:
    sys.path.append(str(MODS_CHAINS))       # chains_host (live only); never shadows the root modules

# ── settings_manager stub (sandbox only) ──
import types as _types  # noqa: E402
_STUB = _types.ModuleType("settings_manager")
_STUB.__webui_stub__ = True
_STUB.get_setting = lambda key, default=None: sb_get(key, default)
_STUB.set_setting = lambda key, value: sb_set(key, value)


_STUB_SYSTUN_MODES = (
    "manual",
    "dual_awg",
    "triple_vless_plus_awg",
    "triple_vless_awg",
    "triple_awg_awg",
    "dual_awg_dual_awg",
)
_STUB_SYSTUN_MODE_ALIASES = {
    "2awg": "dual_awg",
    "2xawg": "dual_awg",
    "triple_awg": "dual_awg",
    "3awg": "dual_awg",
    "3xawg": "dual_awg",
    "via_reserve": "dual_awg",
    "via_reserves": "dual_awg",
    "reserve_dual_awg": "dual_awg",
    "3vless+awg": "triple_vless_plus_awg",
    "3vless+1awg": "triple_vless_plus_awg",
    "3vless_plus_awg": "triple_vless_plus_awg",
    "triple_vless_plus_awg": "triple_vless_plus_awg",
}
_STUB_DEFAULT_SYSTUN_MODE = "dual_awg"


def _stub_norm_mode(v: Any) -> str:
    if isinstance(v, str):
        s = v.strip().lower()
        s = _STUB_SYSTUN_MODE_ALIASES.get(s, s)
        if s in _STUB_SYSTUN_MODES:
            return s
    return _STUB_DEFAULT_SYSTUN_MODE


def _stub_clean_sets(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in v:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _stub_norm_systun(raw: Any) -> dict:
    """settings_manager.normalize_system_tun for the sandbox (the model reads "system_tun" through it)."""
    raw = raw if isinstance(raw, dict) else {}
    p = raw.get("port")
    try:
        p = 1888 if isinstance(p, bool) else int(p)
    except (TypeError, ValueError):
        p = 1888
    p = p if 1024 <= p <= 55535 else 1888
    p2 = raw.get("port2")
    try:
        p2 = 1889 if isinstance(p2, bool) else int(p2)
    except (TypeError, ValueError):
        p2 = 1889
    p2 = p2 if 1024 <= p2 <= 55535 else 1889
    if p2 == p:
        p2 = p + 1 if p < 55535 else 1889
    m2 = raw.get("main2_enabled") is True
    ts = 2 if (m2 and not isinstance(raw.get("tun_slot"), bool) and raw.get("tun_slot") == 2) else 1
    cs = 2 if (m2 and not isinstance(raw.get("chains_slot"), bool) and raw.get("chains_slot") == 2) else 1
    name = str(raw.get("tun_name") or "").strip()
    mode = _stub_norm_mode(raw.get("mode"))
    mode2 = _stub_norm_mode(raw.get("mode2"))
    return {"enabled": raw.get("enabled") is True, "port": p,
            "tun_name": name if name and len(name) <= 32 and all(ch.isalnum() or ch in "-_." for ch in name)
            else "v2s-system",
            "main2_enabled": m2, "port2": p2, "tun_slot": ts, "chains_slot": cs,
            "mode": mode, "entry_sets": _stub_clean_sets(raw.get("entry_sets")),
            "exit_sets": _stub_clean_sets(raw.get("exit_sets")),
            "mode2": mode2, "entry_sets2": _stub_clean_sets(raw.get("entry_sets2")),
            "exit_sets2": _stub_clean_sets(raw.get("exit_sets2"))}


_STUB.SYSTEM_TUN_KEY = "system_tun"
_STUB.DEFAULT_SYSTEM_TUN_PORT2 = 1889
_STUB.SYSTEM_TUN_MODES = _STUB_SYSTUN_MODES
_STUB.DEFAULT_SYSTEM_TUN_MODE = _STUB_DEFAULT_SYSTUN_MODE
_STUB.normalize_system_tun = _stub_norm_systun
_STUB.get_system_tun = lambda: _stub_norm_systun(sb_get("system_tun"))
_STUB.system_tun_enabled = lambda: _STUB.get_system_tun()["enabled"]


def _install_stub() -> None:
    sys.modules["settings_manager"] = _STUB


def _remove_stub() -> None:
    if getattr(sys.modules.get("settings_manager"), "__webui_stub__", False):
        del sys.modules["settings_manager"]


_install_stub()                                  # safe default until configure(): nothing reaches settings.json

import apps_model  # noqa: E402  (pure, no tkinter)
import chains_failover  # noqa: E402
import chains_model as cm  # noqa: E402
import runtime as rtm  # noqa: E402
from fastapi import Body, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import FileResponse, JSONResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from mod_client import ModClient, ModError  # noqa: E402
from sse_starlette.sse import EventSourceResponse  # noqa: E402
from vless2socks import dup_vps_model as dvm  # noqa: E402  (pure; "Дублирование через VPS", dup_vps.json)

DATA_DIR = Path(os.environ.get("PROTO_DATA_DIR") or (PROTO / "data" if getattr(sys, "frozen", False) else HERE / "data"))
SANDBOX = DATA_DIR / "sandbox_settings.json"
NODES_FILE = DATA_DIR / "sandbox_nodes.json"
SANDBOX_DUP = DATA_DIR / "sandbox_dup_vps.json"   # sandbox: "Дублирование через VPS" (a demo VPS, never the live one)
LIVE_SETTINGS = PROJECT / "settings.json"
LIVE_INSTANCES = PROJECT / "instances.json"
SSE_EVERY_S = 1.0
CHROME_WAIT_S = 25.0
NOTIFY_SOURCE = "webui"                          # chains_model.notify: REFRESH to host + mod apps + mod chains


def find_dist() -> Path:
    """frontend build: frozen - <exe dir>\\webui\\dist or sys._MEIPASS\\webui\\dist; dev - webui_proto\\frontend\\dist."""
    cands = []
    if os.environ.get("WEBUI_DIST"):              # tests / parallel builds: an explicit build folder
        return Path(os.environ["WEBUI_DIST"])
    if getattr(sys, "frozen", False):
        cands.append(Path(sys.executable).resolve().parent / "webui" / "dist")
        if getattr(sys, "_MEIPASS", None):
            cands.append(Path(sys._MEIPASS) / "webui" / "dist")
    cands.append(HERE.parent / "frontend" / "dist")
    cands.append(PROJECT / "webui_proto" / "frontend" / "dist")
    return next((c for c in cands if (c / "index.html").is_file()), cands[0])


DIST = find_dist()

_lock = threading.RLock()


class _B:
    """The configured backend (module state)."""
    mode = "sandbox"
    get: Callable[..., Any]
    set_: Callable[[str, Any], None]
    rt: Any = None
    host: Any = None                             # chains_host.HostAPI-like (live)
    dup_file: Optional[Path] = SANDBOX_DUP       # dup_vps.json: None - dup_vps_model.path() (live), sandbox - its copy
    mod: Optional[ModClient] = None
    notify: Optional[Callable[[], None]] = None  # after a write (live)
    opener: Optional[Callable[[str], bool]] = None
    chrome: Optional[Callable[[str], str]] = None
    path_resolve: Optional[Callable[..., Any]] = None
    instances: Path = LIVE_INSTANCES


B = _B()


# ── json files ──
def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        for attempt in range(10):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


_FLAG_RE = re.compile("([\U0001F1E6-\U0001F1FF]{2})")


def _node_of(cfg: dict) -> Optional[dict]:
    """A NODE_LIST-like dict (only what the chains model and the UI need; no links, keys, emails)."""
    sid = str(cfg.get("sid") or "")
    if not sid:
        return None
    url = str(cfg.get("url") or "")
    remark = unquote(url.split("#", 1)[1]) if "#" in url else ""
    name = str(cfg.get("name") or "").strip() or remark.strip() or sid
    m = _FLAG_RE.search(remark or name)
    flag = m.group(1) if m else ""
    listen = str(cfg.get("listen") or "")
    try:
        port = int(listen.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        port = 0
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        host = ""
    return {"sid": sid, "name": name, "remark": remark, "proto": apps_model.proto_of_url(url), "port": port,
            "listen": listen, "host": host, "flag": flag, "country": rtm.flag_code(flag),
            "bridge": bool(cfg.get("bridge")), "bridge_node": bool(cfg.get("bridge")), "running": False,
            "healthy": False, "system_proxy": bool(cfg.get("system_proxy")), "work_proxy": bool(cfg.get("work_proxy")),
            "order": cfg.get("order", 0), "reserved": None, "chain_bridge": None, "onbridge_chain": None,
            "tun_bypass": cfg.get("tun_bypass") is True}


def _stamp(path: Optional[Path]) -> Optional[tuple]:
    """(path, mtime_ns, size) of a file, None when it cannot be stat-ed."""
    if path is None:
        return None
    try:
        st = Path(path).stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


#: 19.11.2026 (CPU): instances.json parsed once per change (mtime, size), not per SSE tick / request
_INST_CACHE: dict[str, tuple] = {}


def nodes_of_instances(path: Path) -> list[dict]:
    key = _stamp(path)
    hit = _INST_CACHE.get(str(path))
    if key is not None and hit is not None and hit[0] == key:
        return copy.deepcopy(hit[1])
    out = _nodes_of_instances(path)
    if key is not None:
        _INST_CACHE[str(path)] = (key, copy.deepcopy(out))
    return out


def _nodes_of_instances(path: Path) -> list[dict]:
    raw = _read_json(path, [])
    items = raw if isinstance(raw, list) else next((v for v in raw.values() if isinstance(v, list)), []) \
        if isinstance(raw, dict) else []
    return [n for n in (_node_of(c) for c in items if isinstance(c, dict)) if n]


# ── sandbox ──
def init_sandbox(fresh: bool = True, settings_src: Path = LIVE_SETTINGS, instances_src: Path = LIVE_INSTANCES) -> None:
    """Copy the live settings (read only) into the sandbox, derive the node list from instances.json."""
    with _lock:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if fresh or not SANDBOX.exists():
            if settings_src.exists():
                shutil.copyfile(settings_src, SANDBOX)
                sb_raw = _read_json(SANDBOX, {})
                sb_chains = (sb_raw.get("chains") or {}).get("chains")
                if isinstance(sb_chains, list) and any(isinstance(c, dict) and c.get("telegram_proxy") for c in sb_chains):
                    for c in sb_chains:
                        if isinstance(c, dict):
                            c.pop("telegram_proxy", None)
                    _write_json(SANDBOX, sb_raw)
            else:
                _write_json(SANDBOX, {"chains": cm.empty()})
        if fresh or not NODES_FILE.exists():
            _write_json(NODES_FILE, nodes_of_instances(instances_src))
        if fresh or not SANDBOX_DUP.exists():
            # a ready demo VPS (documentation address, throw-away keys), no chain yet: the checkbox works in the sandbox
            dvm.save(dvm.gen_keys({"vps_host": "203.0.113.10"}), SANDBOX_DUP)
            _DUP_CACHE.clear()
        if isinstance(B.rt, rtm.MockRuntime):
            B.rt.clear()
        if fresh and "_SB_PROBE" in globals():
            _SB_PROBE.update(until=0.0, at=None, results={})


def sb_get(key: str, default: Any = None) -> Any:
    with _lock:
        return copy.deepcopy(_read_json(SANDBOX, {}).get(key, default))


def sb_set(key: str, value: Any) -> None:
    with _lock:
        s = _read_json(SANDBOX, {})
        s[key] = copy.deepcopy(value)
        _write_json(SANDBOX, s)


B.get, B.set_, B.rt = sb_get, sb_set, rtm.MockRuntime()


# ── configure ──
def configure(mode: str = "live", *, keep: bool = False, get=None, set_=None, mod: Optional[ModClient] = None,
              host=None, notify=None, opener=None, chrome=None, path_resolve=None, instances: Optional[Path] = None,
              poll: bool = True) -> None:
    """Bind the backend to the live settings + the chains mod, or to the sandbox. Tests inject get / set_ / mod /
    host / notify / opener (never the live settings.json)."""
    if mode not in ("live", "sandbox"):
        raise ValueError(f"mode must be live or sandbox, not {mode!r}")
    old = B.rt
    if isinstance(old, rtm.LiveRuntime):
        old.stop_polling()
    B.mode = mode
    B.opener, B.chrome, B.path_resolve = opener, chrome, path_resolve
    B.instances = instances or LIVE_INSTANCES
    B.dup_file = Path(os.environ["PROTO_DUP_VPS_FILE"]) if os.environ.get("PROTO_DUP_VPS_FILE") else (
        SANDBOX_DUP if mode == "sandbox" else None)
    _DUP_CACHE.clear()
    _SPEED_RUNNING.clear()
    if mode == "sandbox":
        _install_stub()
        B.get, B.set_ = get or sb_get, set_ or sb_set
        B.rt = rtm.MockRuntime()
        B.host, B.mod, B.notify = host, mod, notify
        if get is None:
            init_sandbox(fresh=not keep)
        return
    _remove_stub()
    if get is None or set_ is None:
        import settings_manager                  # the real one (the stub was removed above)
        get = get or settings_manager.get_setting
        set_ = set_ or settings_manager.set_setting
    B.get, B.set_ = get, set_
    B.mod = mod or ModClient()
    if host is None:
        import chains_host
        host = chains_host.HostAPI(timeout=3.0)
    B.host = host
    B.notify = notify if notify is not None else _default_notify
    B.rt = rtm.LiveRuntime(B.mod, nodes_fn=lambda: B.host.node_list())
    B.rt.listeners.append(_check_event)
    B.rt.active_fn = _live_watched
    if poll:
        B.rt.start()
    else:
        B.rt.poll_once()


def _default_notify() -> None:
    """REFRESH to the chains mod (our client, when up) + chains_model.notify for host and mod apps."""
    if B.mod is not None:
        B.mod.refresh()

    def send(target: str, line: str):
        if target == cm.MOD_ID:
            return None                          # sent above through our own client
        return cm._default_send(target, line)
    cm.notify(NOTIFY_SOURCE, send=send)


def live() -> bool:
    return B.mode == "live"


def after_write() -> None:
    """Live: REFRESH the mod / host / mod apps in a thread; wake the runtime poller."""
    if not live():
        return
    fn = B.notify

    def work():
        try:
            if fn:
                fn()
        except Exception:
            pass
        if B.rt is not None:
            B.rt.wake()
    threading.Thread(target=work, daemon=True, name="webui-notify").start()


# ── data ──
def load_nodes() -> list[dict]:
    if live():
        nodes = getattr(B.rt, "nodes", None)
        if nodes is None:
            nodes = nodes_of_instances(B.instances)      # host down: names / protos still known, nothing running
        return [dict(n) for n in nodes if isinstance(n, dict)]
    nodes = _read_json(NODES_FILE, [])
    up = B.rt.node_running() or {}
    for n in nodes:                       # mock: nodes of running chains look running
        n["running"] = bool(up.get(n["sid"]))
    return nodes


def load_apps() -> dict:
    try:
        return apps_model.load(B.get)
    except Exception:
        return apps_model.empty()


def load_data() -> dict:
    data = cm.load(B.get)
    if not hasattr(cm, "SERVICE_SYSTEM_TUN_2"):
        raw = B.get(cm.SETTINGS_KEY, None)
        raw_items = raw.get("chains") if isinstance(raw, dict) else None
        if isinstance(raw_items, list):
            raw_m2 = {str(c.get("id")): c for c in raw_items
                      if isinstance(c, dict) and c.get("service") == SYSTUN2_SERVICE and c.get("id")}
            if raw_m2:
                p2_def = _st_port2(systun_settings())
                for c in data.get("chains") or []:
                    rc = raw_m2.get(str(c.get("id") or ""))
                    if rc is not None:
                        c["service"] = SYSTUN2_SERVICE
                        rp = int(rc.get("port") or 0)
                        c["port"] = rp if SYSTUN_PORT_MIN <= rp <= SYSTUN_PORT_MAX else p2_def
                        c.pop("tun_bypass", None)
                        c.pop("parallel_main", None)
    if not live() and isinstance(B.rt, rtm.MockRuntime):        # the mock: "@reserve*" / "@main" follow those chains
        carriers: dict[str, Optional[dict]] = {}
        for slot in RESERVE_SLOTS:
            rc = reserve_chain_of(data, slot)
            B.rt.reserve_cids[slot] = rc["id"] if rc else None
            B.rt.reserve_ons[slot] = slot_on(slot)
            carriers[reserve_id(slot)] = rc
        s = systun_settings()
        mc = chains_main_chain(data)
        mc2 = systun_chain(data, slot=2)
        m_on = bool(s.get("main2_enabled")) if _st_chains_slot(s) == 2 else bool(s.get("enabled"))
        carriers[MAIN_PARALLEL_ID] = mc
        if _st_main2(s) and mc2 is not None:
            carriers[MAIN2_PARALLEL_ID] = mc2
        B.rt.carrier_chains = carriers
        B.rt.sync_main(mc["id"] if mc else None, m_on, mc)
        B.rt.levels_fn = lambda ch: pool_levels_of(ch, None, {}, data=data)
    return data


def host_up() -> bool:
    return bool(live() and getattr(B.rt, "nodes", None) is not None)


# ── serialization ──
def rt_of(chain: dict) -> dict:
    return B.rt.rt(chain)


_UNSET: Any = object()


def chain_json(chain: dict, data: dict, nodes: list, apps: dict, rt: Optional[dict] = None,
               systun_ids: Optional[set] = None, via_ctx: Any = _UNSET, rsv: Any = _UNSET,
               lent: Any = _UNSET, blocker_ctx: Any = _UNSET) -> dict:
    """`via_ctx` - systun_via_ctx of the request (GET /api/state computes it once for every chain), else computed;
    `rsv` - reserve_infos of the request (the same); `lent` - lent_map of the request (the same); `blocker_ctx` -
    through_main_blockers_ctx of the request (the same)."""
    rt = rt or rt_of(chain)
    if rsv is _UNSET:
        rsv = reserve_infos(data)
    if lent is _UNSET:
        lent = lent_map(data, nodes)
    donors = donor_map(chain, rt, nodes, systun_ids)
    if systun_ids is None:
        systun_ids = _systun_raw_ids()
    if via_ctx is _UNSET:
        try:
            via_ctx = systun_via_ctx(data, nodes, apps, systun_ids)
        except Exception:                        # noqa: BLE001 - never breaks the chain itself
            via_ctx = None
    port = int(chain.get("port") or 0) or None
    hops_out = []
    hops = chain.get("hops") or []
    front = chain_front_runs(chain)
    plevels = pool_levels_of(chain, nodes, apps, data=data)
    mslot = main_slot(chain, systun_ids)
    rslot = reserve_slot(chain)
    topo_mode, topo_mode_label, via_main_carriers, via_main_mode_label = _chain_topology_mode(
        chain, data, mslot, rslot, systun_ids
    )
    for i, h in enumerate(hops):
        carrier = is_carrier_hop(h)
        ref = str(h.get("ref") or "")
        node = cm._node(nodes, ref) if h.get("kind") == "proxy" and not carrier else None
        p = rt["hops"][i] if i < len(rt["hops"]) else rtm.unknown({"hops": [h]})["hops"][0]
        don = donors.get(str(i))
        h_mode, h_mode_label = _hop_mode_info(chain, i, h, hops, nodes, apps, mslot, rslot, data, systun_ids)
        hops_out.append({
            "index": i, "id": h.get("id"), "kind": h.get("kind"), "ref": h.get("ref"),
            "carrier": ref if carrier else None,
            "mode": h_mode,
            "mode_label": h_mode_label,
            "label": _carrier_label(ref, nodes, apps, rsv) if carrier else cm.hop_title(h, nodes, apps),
            "type": _carrier_type(ref, h, nodes, apps) if carrier else (cm.hop_type(h, nodes, apps) or None),
            "country": rtm.flag_code((node or {}).get("flag") or "") or None, "flag": (node or {}).get("flag") or None,
            "socket": cm.hop_socket(h), "fast": cm.hop_fast(h) or h.get("fast") is True,
            "reserve": cm.hop_reserve(h), "lock": bool(h.get("lock")), "auto": cm.hop_auto(h),
            "port": _carrier_port(ref, rsv) if carrier else ((node or {}).get("port") or None),
            "status": p["status"],
            "ping_ms": (p["ping_ms"] if p["ping_ms"] is not None
                        else _carrier_ping_ms(ref, data, systun_ids, rsv) if carrier and p["status"] == "ok" else None),
            # extras (not in the minimal contract)
            "role": cm.role(i, len(hops)), "pool": list(h.get("pool") or []), "sets": cm.hop_sets(h),
            "next_sets": cm.next_sets(chain, i),     # the range of the "→ next from the favorites" button
            "lock_reason": _lock_reason_for(chain, i) or None,
            "node_hop": bool(i >= 1 and i == cm.node_index(chain)),
            "running": (_carrier_running(ref, data, systun_ids, rsv) if carrier
                        else (bool((node or {}).get("running")) if node else None)),
            "note": p.get("note"),
            "error": (None if carrier and p.get("error") == "нет такого прокси" else p.get("error")),
            "nested": p.get("nested"), "cands": p.get("cands") or [],
            "fav": p.get("fav"), "fav_n": p.get("fav_n"), "reserve_n": p.get("reserve_n"),
            "reserve_ok": p.get("reserve_ok"), "checking": bool(p.get("checking")),
            # "Резервный узел" in parallel with the hop (18.11.2026): the stacked nodes of its level + why "＋" is off
            "parallel": parallel_json(h, nodes, apps, p, chain_parallel_problem(chain, i, front), plevels.get(i),
                                      rsv, data=data),
            "parallel_problem": chain_parallel_problem(chain, i, front),
            # priority failover (18.11.2026): who carries this level now - 0 the hop itself, j reserve j, None unknown
            "par_carrier": par_carrier(p) if cm.hop_parallel(h) or plevels.get(i) or don else None,
            # "Донор прокси вне очереди" (RESERVE2_DONOR_CONTRACT.md 2.4): the donor this level holds now
            "donor": don,
            # the Watcher's stop-list / pause (node_backoff, 18.11.2026): the node of this hop is held - the auto-pick
            # never takes such a node, a hop the user set keeps it and is marked here (the scheme shows it)
            "watcher_hold": hold_of(ref) if h.get("kind") == "proxy" and not carrier else None,
        })
    last = hops[-1] if hops else None
    exit_node = cm._node(nodes, last.get("ref", "")) if last and last.get("kind") == "proxy" else None
    exit_country = rt.get("exit_country")
    if not exit_country and rt.get("exit_ip"):
        exit_country = rtm.flag_code((exit_node or {}).get("flag") or "") or None
    par_reserve = par_reserve_json(chain, hops_out)
    exit_rsv = next((r for r in par_reserve if r["index"] == len(hops) - 1), None)
    if exit_rsv is not None and exit_rsv.get("country") and rt.get("exit_ip"):
        exit_country = exit_rsv["country"]           # the last hop goes through its reserve: that is the real exit
    units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
    route = exit_route_of(chain, data, nodes)
    st_set = systun_settings() if mslot else None
    return {
        "bridge": bridge_json(chain, data, nodes, apps),
        "id": chain["id"], "name": chain.get("name") or chain["id"], "owner": chain.get("owner") or "",
        "topology_mode": topo_mode,
        "topology_mode_label": topo_mode_label,
        "via_main_carriers": via_main_carriers,
        "via_main_mode_label": via_main_mode_label,
        # the main node: slot 1 switch IS settings "system_tun" "enabled", slot 2 IS "main2_enabled"; the
        # reserve node: settings "parallel_nodes" (18.11.2026)
        "enabled": (bool(st_set["enabled"]) if mslot == 1
                    else bool(_st_main2(st_set)) if mslot == 2
                    else slot_on(reserve_slot(chain)) if is_reserve(chain) else bool(chain.get("auto"))),
        # the service chain "Резервный узел" (RESERVE_CHAIN_CONTRACT.md): other chains' levels take it as "@reserve";
        # "Резервный узел 2" the same ("@reserve2"); reserve_slot - which one (RESERVE2_DONOR_CONTRACT.md 1.2)
        "reserve_node": is_reserve(chain),
        "reserve_slot": reserve_slot(chain) or None,
        # "Донор прокси вне очереди": the donors this chain holds (only the main node / reserve nodes) and the proxies
        # it lends to them now
        "donors": sorted(donors.values(), key=lambda d: (d["hop"], d["unit"] or "")),
        "lent": list((lent or {}).get(chain["id"]) or []),
        "shared_vless": rt.get("shared_vless") if isinstance(rt.get("shared_vless"), dict) else None,
        "state": rt["state"], "local_socks": port,
        "local_http": cm.http_port(port) if port else None, "exit_ip": rt.get("exit_ip"),
        "exit_country": exit_country, "hops": hops_out,
        # priority failover of "Резервный узел" (18.11.2026): the levels a reserve carries now (the real path)
        "par_reserve": par_reserve,
        # extras
        "running": rt.get("running"), "ping_ms": rt.get("ping_ms"), "exit_flag": rt.get("exit_flag"),
        "exit_country_name": rt.get("exit_country_name"), "checked_at": rt.get("checked_at"),
        "error": rt.get("error"), "retry_in": rt.get("retry_in"), "via": rt.get("via"),
        "checking": bool(rt.get("checking")),
        "service": cm.is_service(chain), "service_node": chain.get("node") or None,
        "bridgeless": is_bridgeless(chain),
        "system_tun": mslot in (1, 2),
        "main_slot": mslot or None,
        "tun_bypass": chain_bypass(chain),
        "allow_ru_by": bool(getattr(cm, "allow_ru_by", lambda c: bool((c or {}).get("allow_ru_by") is True))(chain)),
        "telegram_proxy": bool(chain.get("telegram_proxy") is True),
        # sequential "Through Главный TUN": true only while system_tun is on and the chain is neither direct nor parallel
        "through_main": chain_through_main(chain, systun_ids),
        "through_main_blockers": through_main_blockers_json(chain, data, nodes, apps,
                                                            None if blocker_ctx is _UNSET else blocker_ctx, systun_ids),
        # the main node as the first link before hop 1 (systun_via): None - the chain goes past it / it is off
        "via_main": _safe_via(chain, via_ctx, systun_ids),
        # "Параллельный Главный узел" (any chain but the main node): the main node and hop 1 / bridge at once
        "parallel_main": chain_parallel(chain),
        # "chain" - the chain's own true / false; "default" - it follows settings "parallel_main_default"
        "parallel_main_source": chain_parallel_source(chain),
        "parallel_paths": (route_paths_json(chain, route, data) if route is not None
                           else parallel_paths_json(chain, rt, data)),
        # the chain has an exit node for the two paths: its own node hop, or its exit is the socket of a node that
        # rides another chain (par_route: that chain runs them - chains_model.exit_route, 18.11.2026 chain-29)
        "exit_node": bool(cm.node_index(chain)) or route is not None,
        "par_route": route_json(route, nodes, apps) if route is not None else None,
        # "Дублирование через VPS" (dup_vps.json; the runner of the chain starts udp_dup): {enabled, ready, problems,
        # running, error, stats}; has_subchains - the chain runs as a front + units (both switches act only then)
        "dup_vps": dup_vps_json(chain, rt),
        "has_subchains": bool(units),
        "clone_of": chain.get("clone_of") or None, "named": bool(chain.get("named")),
        "apps": [{"sys": s, "label": lb} for s, lb in cm.app_users(apps, chain["id"])],
        "users": cm.users(apps, chain["id"]),
        "standard": chains_failover.is_standard(chain),
        "units": [units_json(u, nodes, rt, chain, apps, data, rsv, donors) for u in units],
        "can_add_left": cm.can_add(chain, "left", nodes, apps)[1] or None,
        "can_add_right": cm.can_add(chain, "right", nodes, apps)[1] or None,
        "mock": bool(rt.get("mock")),
    }


#: settings.json: "Главный ∥ мост" of the service On-Bridge chains without their own "parallel_main" (17.11.2026)
PARALLEL_DEFAULT_KEY = str(getattr(cm, "PARALLEL_MAIN_DEFAULT_KEY", "parallel_main_default"))
#: runtime parallel level member id for Main Node on ordinary chains (never shown as a generic reserve card)
MAIN_PARALLEL_ID = str(getattr(cm, "MAIN_PARALLEL_ID", "@main"))
MAIN2_PARALLEL_ID = str(getattr(cm, "MAIN2_PARALLEL_ID", "@main2"))
MAIN_CARRIER_IDS = (MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID)

_TOPO_MODE_LABELS: dict[str, str] = {
    "manual": "Ручной",
    "dual_awg": "2×AWG",
    "triple_vless_plus_awg": "3×VLESS + AWG",
    "triple_vless_awg": "3×VLESS → AWG",
    "triple_awg_awg": "3×AWG → AWG",
    "dual_awg_dual_awg": "2×AWG → 2×AWG",
}


def _mode_short_label(mode_id: str) -> str:
    return _TOPO_MODE_LABELS.get(str(mode_id or ""), str(mode_id or "Ручной"))


def _chain_topology_mode(chain: dict, data: dict, mslot: int, rslot: int,
                         systun_ids: Optional[Any] = None) -> tuple[str, str, list[str], Optional[str]]:
    """Compute (topology_mode, topology_mode_label, via_main_carriers, via_main_mode_label) for a chain."""
    hops = chain.get("hops") or []
    if mslot in (1, 2):
        st = systun_settings()
        m = _norm_systun_mode(st.get("mode2" if mslot == 2 else "mode"))
        lbl = _mode_short_label(m)
        if hops and is_carrier_hop(hops[0]):
            c_refs = [str(hops[0].get("ref") or "")] + [
                s for s in cm.hop_parallel(hops[0]) if is_carrier_ref(s)
            ]
            c_refs = [x for x in c_refs if x]
            if c_refs:
                if m == "dual_awg":
                    lbl = f"Через резервы ({' ∥ '.join(c_refs)}) → 2×AWG"
                else:
                    lbl = f"{lbl} через {' ∥ '.join(c_refs)}"
        return m, lbl, [], None
    if rslot in (1, 2):
        m = reserve_mode_settings(rslot)["mode"]
        return m, _mode_short_label(m), [], None
    ref0 = str(hops[0].get("ref") or "") if hops and isinstance(hops[0], dict) else ""
    rides_main = (
        ref0 in MAIN_CARRIER_IDS
        or chain_parallel(chain)
        or chain_through_main(chain, systun_ids)
    )
    if rides_main:
        st = systun_settings()
        fn_mc = getattr(cm, "default_main_carriers", None)
        if callable(fn_mc):
            mc_list = list(fn_mc(data, setting=st))
        else:
            mc_list = (
                [MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID]
                if _st_main2(st) and systun_chain(data, systun_ids, slot=2) is not None
                else [MAIN_PARALLEL_ID]
            )
        if ref0 == MAIN2_PARALLEL_ID and MAIN2_PARALLEL_ID in mc_list and len(mc_list) > 1:
            mc_list = [MAIN2_PARALLEL_ID, MAIN_PARALLEL_ID]
        m_main = _norm_systun_mode(st.get("mode2" if ref0 == MAIN2_PARALLEL_ID else "mode"))
        via_lbl = f"{' ∥ '.join(mc_list)} · {_mode_short_label(m_main)}"
        if chain_parallel(chain):
            return "parallel_main", f"Параллельно {' ∥ '.join(mc_list)}", mc_list, via_lbl
        return "through_main", f"Через {' ∥ '.join(mc_list)}", mc_list, via_lbl
    if hops and is_carrier_hop(hops[0]):
        c_refs = [ref0] + [s for s in cm.hop_parallel(hops[0]) if is_carrier_ref(s)]
        c_refs = [x for x in c_refs if x]
        return "carrier", f"Через {' ∥ '.join(c_refs)}", [], None
    return "manual", "Ручной", [], None


def _hop_mode_info(chain: dict, i: int, h: dict, hops: list, nodes: list, apps: dict,
                   mslot: int, rslot: int, data: dict, systun_ids: Optional[Any] = None) -> tuple[str, str]:
    """Compute (mode, mode_label) for a single hop in chain_json."""
    if is_carrier_hop(h):
        ref = str(h.get("ref") or "")
        carriers = [ref] + [s for s in cm.hop_parallel(h) if is_carrier_ref(s)]
        carriers = [x for x in carriers if x]
        if ref in MAIN_CARRIER_IDS:
            st = systun_settings()
            if _st_main2(st) and systun_chain(data, systun_ids, slot=2) is not None:
                other = MAIN2_PARALLEL_ID if ref == MAIN_PARALLEL_ID else MAIN_PARALLEL_ID
                if other not in carriers:
                    carriers.append(other)
            t_mode = _norm_systun_mode(st.get("mode2" if ref == MAIN2_PARALLEL_ID else "mode"))
            return "carrier", f"{' ∥ '.join(carriers)} · {_mode_short_label(t_mode)}"
        slot_k = slot_of_id(ref) or 1
        t_mode = reserve_mode_settings(slot_k)["mode"]
        return "carrier", f"{' ∥ '.join(carriers)} · {_mode_short_label(t_mode)}"
    managed_mode = ""
    if mslot in (1, 2):
        st = systun_settings()
        managed_mode = _norm_systun_mode(st.get("mode2" if mslot == 2 else "mode"))
    elif rslot in (1, 2):
        managed_mode = reserve_mode_settings(rslot)["mode"]
    if managed_mode and managed_mode != "manual":
        if managed_mode == "triple_vless_plus_awg" and i == 0:
            by_sid = {str(n.get("sid") or ""): n for n in (nodes or []) if isinstance(n, dict)}
            all_sids = [str(h.get("ref") or "")] + [s for s in cm.hop_parallel_nodes(h) if s]
            v_cnt = 0
            a_cnt = 0
            for sid in all_sids:
                if not sid:
                    continue
                p = str((by_sid.get(sid) or {}).get("proto") or "").lower()
                if not p and sid == str(h.get("ref") or ""):
                    p = str(h.get("type") or "").lower()
                if p == "amneziawg":
                    a_cnt += 1
                elif p == "vless":
                    v_cnt += 1
            if v_cnt > 0 and a_cnt > 0:
                return managed_mode, f"{v_cnt}×VLESS + {a_cnt}×AWG (∥)"
            if v_cnt > 0:
                return managed_mode, f"{v_cnt}×VLESS (∥)" if v_cnt > 1 else "1×VLESS"
            if a_cnt > 0:
                return managed_mode, f"{a_cnt}×AWG (∥)" if a_cnt > 1 else "1×AWG"
            return managed_mode, "3×VLESS + 1×AWG (∥)"
        proto = str(h.get("type") or cm.hop_type(h, nodes, apps) or "").lower()
        p_short = (
            "AWG" if proto == "amneziawg"
            else "VLESS" if proto == "vless"
            else "WG" if proto == "wireguard"
            else (proto.upper() if proto else "PROXY")
        )
        cnt = 1 + len(cm.hop_parallel_nodes(h))
        lbl = f"{cnt}×{p_short} (∥)" if cnt > 1 else f"1×{p_short}"
        return managed_mode, lbl
    par_all = cm.hop_parallel(h)
    if par_all:
        return "manual", f"Ручной · {len(par_all) + 1}∥"
    return "manual", "Ручной"


def is_carrier_ref(ref: Any) -> bool:
    fn = getattr(cm, "is_carrier_ref", None)
    if callable(fn):
        return bool(fn(ref))
    return str(ref or "") in (MAIN_PARALLEL_ID, MAIN2_PARALLEL_ID, RESERVE_ID, RESERVE2_ID)


def is_carrier_hop(hop_: Optional[dict]) -> bool:
    fn = getattr(cm, "is_carrier_hop", None)
    if callable(fn):
        return bool(fn(hop_))
    return isinstance(hop_, dict) and is_carrier_ref(hop_.get("ref"))


def is_bridgeless(chain: Optional[dict]) -> bool:
    fn = getattr(cm, "is_bridgeless_onbridge", None)
    if callable(fn):
        return bool(fn(chain))
    return bool(cm.is_service(chain) and (chain or {}).get("hops") and is_carrier_hop(chain["hops"][0]))


def _carrier_label(ref: str, nodes: list, apps: dict, rsv: Any = None) -> str:
    if ref == MAIN2_PARALLEL_ID:
        return f"{SYSTUN2_NAME} (TUN)"
    if ref == MAIN_PARALLEL_ID and _st_chains_slot(systun_settings()) == 2:
        return f"{SYSTUN2_NAME} (TUN)"
    try:
        lbl = cm.hop_title(cm.hop("proxy", ref), nodes, apps)
        if lbl and lbl != ref:
            return lbl
    except Exception:                            # noqa: BLE001
        pass
    if ref == MAIN_PARALLEL_ID:
        return "Главный узел (TUN)"
    slot = slot_of_id(ref)
    if slot:
        return (rinfo(rsv, slot) or {}).get("name") or reserve_name(slot)
    return ref


def _carrier_type(ref: str, h: dict, nodes: list, apps: dict) -> Optional[str]:
    try:
        t_ = cm.hop_type(h, nodes, apps)
        if t_:
            return t_
    except Exception:                            # noqa: BLE001
        pass
    return "tun" if ref in MAIN_CARRIER_IDS else "chain" if slot_of_id(ref) else None


def _carrier_port(ref: str, rsv: Any = None) -> Optional[int]:
    if ref == MAIN_PARALLEL_ID:
        return int(chains_main_port() or 0) or None
    if ref == MAIN2_PARALLEL_ID:
        s = systun_settings()
        return _st_port2(s) if _st_main2(s) else None
    slot = slot_of_id(ref)
    if slot:
        return (rinfo(rsv, slot) or {}).get("port") or None
    return None


def _carrier_running(ref: str, data: dict, systun_ids: Optional[Any] = None, rsv: Any = None) -> Optional[bool]:
    if ref == MAIN_PARALLEL_ID:
        s = systun_settings()
        mc = chains_main_chain(data, systun_ids)
        on = bool(_st_main2(s)) if _st_chains_slot(s) == 2 else bool(s.get("enabled"))
        return bool(on and mc and rt_of(mc).get("running"))
    if ref == MAIN2_PARALLEL_ID:
        s = systun_settings()
        mc2 = systun_chain(data, systun_ids, slot=2)
        return bool(_st_main2(s) and mc2 and rt_of(mc2).get("running"))
    slot = slot_of_id(ref)
    if slot:
        info = rinfo(rsv, slot)
        return bool(info and info.get("running"))
    return None


def _carrier_ping_ms(ref: str, data: dict, systun_ids: Optional[Any] = None, rsv: Any = None) -> Optional[int]:
    if ref == MAIN_PARALLEL_ID:
        mc = chains_main_chain(data, systun_ids)
        ms = rt_of(mc).get("ping_ms") if mc else None
        return int(ms) if isinstance(ms, int) else None
    if ref == MAIN2_PARALLEL_ID:
        mc2 = systun_chain(data, systun_ids, slot=2)
        ms = rt_of(mc2).get("ping_ms") if mc2 else None
        return int(ms) if isinstance(ms, int) else None
    slot = slot_of_id(ref)
    if slot:
        info = rinfo(rsv, slot)
        ms = (info or {}).get("ping_ms")
        return int(ms) if isinstance(ms, int) else None
    return None


def _rsvs_arg(data: Optional[dict]) -> Optional[dict]:
    g = getattr(cm, "rsvs_of", None)
    if not callable(g) or data is None:
        return None
    try:
        return g(data, on={k: slot_on(k) for k in RESERVE_SLOTS}) if _accepts(g, "on") else g(data)
    except Exception:                            # noqa: BLE001
        return None


def _wake_restart_live(cid: str) -> None:
    if not live():
        return
    mod = getattr(B.rt, "client", None) or B.mod
    if mod is not None:
        try:
            mod.refresh()
            mod.restart([cid])
        except Exception:                        # noqa: BLE001
            pass
    if B.rt is not None and hasattr(B.rt, "wake"):
        B.rt.wake()


def chain_through_main(chain: Optional[dict], raw_ids: Optional[Any] = None) -> bool:
    """Sequential "Through Главный TUN": true only while system_tun is enabled and the chain goes through it
    (not the main node itself, neither tun_bypass nor parallel_main — or bridgeless On-Bridge riding "@main")."""
    if not chain or is_systun(chain, raw_ids):
        return False
    s = systun_settings()
    if is_bridgeless(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") == MAIN_PARALLEL_ID:
        return bool(_st_main2(s)) if _st_chains_slot(s) == 2 else bool(s.get("enabled"))
    return bool(s.get("enabled") and not chain_bypass(chain) and not chain_parallel(chain))


def through_main_blockers_ctx(data: dict, nodes: list, apps: dict, raw_ids: Optional[set] = None) -> dict:
    """Shared context for through_main_blockers_json computed once per request."""
    s = systun_settings()
    tun = systun_tun_state()
    flags = {str(n.get("sid") or "") for n in nodes if n.get("tun_bypass")}
    flags |= {str(n.get("sid") or "") for n in _bypass_nodes()}
    explicit: set = set()
    if live():
        f2, explicit = _instances_flags()
        flags |= f2
    flags.discard("")
    awg = str(B.get("awg_bind_interface", "") or "").strip().lower() not in _AWG_BIND_OFF
    return {"systun_enabled": bool(s["enabled"]), "tun_state": tun, "tun_name": s["tun_name"],
            "node_flags": sorted(flags), "explicit_send": sorted(explicit),
            "awg_bound": awg, "raw_ids": raw_ids}


def through_main_blockers_json(chain: dict, data: dict, nodes: list, apps: dict,
                               bctx: Optional[dict] = None, systun_ids: Optional[set] = None) -> list[dict]:
    """Chain.through_main_blockers: [{code, text, fixable, sid?}] when through_main is active and something blocks
    the chain from actually going through the Main Node TUN; [] when not applicable or no blockers."""
    if not chain or is_systun(chain, systun_ids) or not chain_through_main(chain, systun_ids):
        return []
    if bctx is None:
        bctx = through_main_blockers_ctx(data, nodes, apps, systun_ids)
    fn = getattr(cm, "through_main_blockers", None)
    if callable(fn):
        try:
            kw: dict[str, Any] = {
                "nodes": nodes, "node_flags": bctx["node_flags"],
                "explicit_send": bctx["explicit_send"], "awg_bound": bctx["awg_bound"],
                "systun_enabled": bctx["systun_enabled"], "tun_state": bctx["tun_state"],
            }
            if _accepts(fn, "default"):
                kw["default"] = parallel_default()
            if _accepts(fn, "apps_data"):
                kw["apps_data"] = apps
            raw = fn(data, chain, **kw)
            if isinstance(raw, list):
                return [dict(item) for item in raw if isinstance(item, dict) and item.get("code")]
        except Exception:                        # noqa: BLE001
            pass
    out: list[dict] = []
    if bctx["tun_state"] == "stopped":
        out.append({"code": "tun_stopped",
                    "text": f"системный адаптер TUN ({bctx['tun_name']}) остановлен",
                    "fixable": True})
    mrp = getattr(cm, "_main_reach_problem", None)
    if callable(mrp):
        try:
            why = mrp(data, chain)
            if why:
                out.append({"code": "reserve_cycle", "text": str(why), "fixable": False})
        except Exception:                        # noqa: BLE001
            pass
    prob_fn = getattr(cm, "system_tun_problem", None)
    if callable(prob_fn):
        try:
            why = prob_fn(data, nodes)
            if why:
                out.append({"code": "systun_problem", "text": str(why), "fixable": False})
        except Exception:                        # noqa: BLE001
            pass
    main = chains_main_chain(data, systun_ids)
    cur_sids_fn = getattr(cm, "system_tun_current_sids", None)
    if main and main_slot(main, systun_ids) == 1 and callable(cur_sids_fn):
        main_sids = set(cur_sids_fn(main))
    elif main and main.get("hops"):
        main_sids = {str(main["hops"][0].get("ref") or "")}
    else:
        main_sids = set()
    main_sids.discard("")
    flags_set = set(bctx["node_flags"])
    explicit_set = set(bctx["explicit_send"])
    for sid in _entry_sids(chain, apps)[:1]:
        node = cm._node(nodes, sid) or {}
        if sid in flags_set:
            out.append({"code": "node_tun_bypass",
                        "text": "у прокси звена 1 включён собственный флаг «мимо TUN»",
                        "fixable": True, "sid": sid})
        if sid in main_sids:
            out.append({"code": "main_conflict",
                        "text": "прокси звена 1 совпадает с текущим прокси Главного узла",
                        "fixable": True, "sid": sid})
        if str(node.get("proto") or "") == "amneziawg" and bctx["awg_bound"]:
            out.append({"code": "awg_bound",
                        "text": "AmneziaWG привязан к физическому интерфейсу (awg_bind_interface)",
                        "fixable": False, "sid": sid})
        if sid in explicit_set:
            out.append({"code": "explicit_send_through",
                        "text": "у прокси звена 1 вручную задан sendThrough",
                        "fixable": False, "sid": sid})
    return out


def parallel_default() -> bool:
    """Settings "parallel_main_default" through B.get (live - settings.json, sandbox - its copy): the same value the
    chains mod reads (chains_model.parallel_main_default)."""
    try:
        return B.get(PARALLEL_DEFAULT_KEY, False) is True
    except Exception:                            # noqa: BLE001
        return False


def chain_parallel(chain: Optional[dict]) -> bool:
    """"Главный ∥ мост" of a chain (chains_model.parallel_main): any chain but the main node (18.11.2026); its own
    true / false wins, no key - settings "parallel_main_default" (service On-Bridge chains; others - off)."""
    if not chain or is_systun(chain):
        return False
    fn = getattr(cm, "parallel_main", None)
    if callable(fn):
        return bool(fn(chain, parallel_default()))
    own = chain.get("parallel_main")
    if isinstance(own, bool):
        return own
    return parallel_default() if cm.is_service(chain) else False


def chain_parallel_source(chain: Optional[dict]) -> str:
    """"chain" - the chain has its own "parallel_main"; "default" - it follows settings "parallel_main_default"."""
    return "chain" if isinstance((chain or {}).get("parallel_main"), bool) else "default"


_DUP_CACHE: dict = {}


def dup_settings() -> dict:
    """dup_vps.json (sanitized), cached by its mtime / size (chain_json reads it for every chain of every state)."""
    path = Path(B.dup_file) if B.dup_file is not None else dvm.path()
    try:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        key = (str(path), None, None)
    if _DUP_CACHE.get("key") != key:
        _DUP_CACHE.update(key=key, cfg=dvm.load(path))
    return copy.deepcopy(_DUP_CACHE["cfg"])


def dup_save(cfg: dict) -> dict:
    out = dvm.save(cfg, B.dup_file)
    _DUP_CACHE.clear()
    return out


def dup_problems(cfg: dict, cid: str) -> list:
    """Why the VPS settings cannot run for chain `cid` (the chain itself counts as chosen)."""
    return list(dvm.problems(dict(cfg, chains=[cid])))


def dup_vps_json(chain: dict, rt: Optional[dict], cfg: Optional[dict] = None) -> dict:
    """Chain.dup_vps {enabled, ready, problems, running, error, stats}: enabled - the mode is on for this chain;
    ready / problems - the VPS settings (dup_vps.json, edited through the CLI / the file, deploy/vps_engarde);
    live - STATE "dup_vps" of the chains mod (udp_dup running, its --stats-file); sandbox - an imitation."""
    try:
        cfg = dup_settings() if cfg is None else cfg
        probs = dup_problems(cfg, chain["id"])
        on = bool(dvm.enabled_for(chain, cfg))
    except Exception as e:                       # noqa: BLE001 - never breaks the chain itself
        return {"enabled": False, "ready": False, "problems": [f"dup_vps.json: {e}"], "running": None,
                "error": None, "stats": None}
    out = {"enabled": on, "ready": not probs, "problems": probs, "running": None, "error": None, "stats": None}
    if not on:
        return out
    st = (rt or {}).get("dup_vps")
    if isinstance(st, dict):
        out.update(running=st.get("running") is True, error=str(st.get("error") or "") or None,
                   stats=st.get("stats") if isinstance(st.get("stats"), dict) else None)
    elif (rt or {}).get("mock"):
        up = (rt or {}).get("state") == "up"
        out["running"] = up
        if up:
            out["stats"] = _mock_dup_stats(chain, cfg, rt)
    return out


def _mock_dup_stats(chain: dict, cfg: dict, rt: dict) -> dict:
    """Sandbox: udp_dup stats of the shape `udp_dup --stats-file` writes (two paths alive)."""
    ms = rt.get("ping_ms") or 60
    paths = [{"name": f"p1:127.0.0.1:{chains_main_port()}", "alive": True, "rtt_ms": float(ms), "first": 120, "dups": 118,
              "failures": 0, "last_error": ""},
             {"name": f"p2:127.0.0.1:{chain.get('bridge_port') or 0}", "alive": True, "rtt_ms": float(ms + 23),
              "first": 98, "dups": 120, "failures": 0, "last_error": ""}]
    return {"listen": cfg.get("listen"), "remote": f"{cfg.get('vps_host')}:{cfg.get('engarde_port')}",
            "uptime_s": 60.0, "from_wg": 240, "to_wg": 218, "unique_replies": 218, "dropped_no_path": 0,
            "alive": 2, "paths": paths}


def set_dup_vps(chain: dict, on: bool) -> None:
    """PATCH {dup_vps}: the chain id added to / removed from dup_vps.json "chains" (on also sets "enabled").
    ValueError - not a service On-Bridge chain / no sub-chains / the VPS settings not ready (on only)."""
    cid = chain["id"]
    cfg = dup_settings()
    if on:
        if not cm.is_service(chain):
            raise ValueError("«Дублирование через VPS» - только для служебной цепочки On-Bridge")
        if not chains_failover.has_subs(chain):
            raise ValueError("«Дублирование через VPS» работает только у цепочки с сабцепочками")
        probs = dup_problems(cfg, cid)
        if probs:
            raise ValueError("настройки VPS не готовы: " + "; ".join(probs))
        cfg["chains"] = [x for x in cfg["chains"] if x != cid] + [cid]
        cfg["enabled"] = True
    else:
        if cid not in cfg["chains"]:
            return
        cfg["chains"] = [x for x in cfg["chains"] if x != cid]
    dup_save(cfg)


def parallel_paths_json(chain: dict, rt: dict, data: Optional[dict] = None) -> Optional[dict]:
    """Chain.parallel_paths {main: {alive, ms}, bridge: {alive, ms, unit_id}} of a chain in "Параллельный Главный
    узел": live - STATE "parallel" of the chains mod (runtime.parallel_paths) or synthesized from main chain state +
    hop 0 status/par (@main) for ordinary chains without an exit-node front; sandbox - from the mock state (up: both
    paths alive). None - the mode is off or the chain is the main node."""
    if not chain_parallel(chain) or is_systun(chain):
        return None
    if is_bridgeless(chain) and str((chain.get("hops") or [{}])[0].get("ref") or "") == MAIN_PARALLEL_ID:
        return None
    pp = (rt or {}).get("parallel_paths")
    if isinstance(pp, dict):
        return pp
    if (rt or {}).get("mock"):
        up = rt.get("state") == "up"
        hops = rt.get("hops") or []
        h0 = hops[0] if hops else {}
        b_alive = bool(up and h0.get("status") != "dead")
        units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
        return {"main": {"alive": up, "ms": rt.get("ping_ms") if up else None},
                "bridge": {"alive": b_alive, "ms": h0.get("ping_ms") if b_alive else None,
                           "unit_id": units[0]["id"] if units else None}}
    s = systun_settings()
    main_active = bool(_st_main2(s)) if _st_chains_slot(s) == 2 else bool(s.get("enabled"))
    if not main_active:
        return None
    hops = (rt or {}).get("hops") or []
    h0 = hops[0] if hops else {}
    par0 = [r for r in (h0.get("par") or []) if isinstance(r, dict)]
    main_row = next((r for r in par0 if str(r.get("sid") or "") == MAIN_PARALLEL_ID), None)
    own_row = next((r for r in par0 if r.get("main") is True), None)
    if main_row is not None:
        m_alive = main_row.get("ok") is True
        m_ms = main_row.get("ms") if m_alive else None
    else:
        mc = chains_main_chain(data) if data is not None else None
        mrt = rt_of(mc) if mc is not None else {}
        m_alive = mrt.get("state") == "up"
        m_ms = mrt.get("ping_ms") if m_alive else None
    if own_row is not None:
        b_alive = own_row.get("ok") is True
        b_ms = own_row.get("ms") if b_alive else None
    else:
        b_alive = h0.get("status") in ("ok", "slow")
        b_ms = h0.get("ping_ms") if b_alive else None
    units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
    runits = (rt or {}).get("units") or {}
    act_u = next((u["id"] for u in units if (runits.get(u["id"]) or {}).get("active")), None)
    return {"main": {"alive": bool(m_alive), "ms": m_ms},
            "bridge": {"alive": bool(b_alive), "ms": b_ms,
                       "unit_id": act_u or (units[0]["id"] if units else None)}}


def exit_route_of(chain: dict, data: dict, nodes: list) -> Optional[dict]:
    """chains_model.exit_route (the chain that carries the exit node of a socket-exit chain), None on an older model /
    any error (never breaks the chain itself)."""
    fn = getattr(cm, "exit_route", None)
    if not callable(fn):
        return None
    try:
        return fn(data, chain, nodes)
    except Exception:                            # noqa: BLE001
        return None


def route_json(route: dict, nodes: list, apps: dict) -> dict:
    """Chain.par_route {id, name, parallel, bridge}: the chain that carries the exit node of a socket-exit chain
    (exit_route). `bridge` - its CURRENT bridge (the active failover unit's, else hop 1), the real first link of the
    socket-exit chain's traffic (decision of the user 18.11.2026: the scheme of the copy shows it instead of its own
    hop 1, which carries none of the traffic): {sid, label, type, country, flag, status, ping_ms, unit_id, units,
    parallel: [labels of that unit's reserve nodes]}; None - the route has no proxy hop 1."""
    out = {"id": route["id"], "name": route.get("name") or route["id"], "parallel": chain_parallel(route),
           "bridge": None}
    try:
        hops = route.get("hops") or []
        if not hops or hops[0].get("kind") != "proxy":
            return out
        rt = rt_of(route)
        units = chains_failover.units(route) if chains_failover.has_subs(route) else []
        runits = rt.get("units") or {}
        active = next((u for u in units if (runits.get(u["id"]) or {}).get("active")), None)
        unit = active or next((u for u in units if u["main"]), None)
        sid = str((unit or {}).get("ref") or hops[0].get("ref") or "")
        if not sid:
            return out
        node = cm._node(nodes, sid)
        h0 = (rt.get("hops") or [{}])[0] if rt.get("hops") else {}
        if unit is not None and runits.get(unit["id"]):
            r = runits[unit["id"]]
            ok = r.get("ok")
            status = "ok" if ok is True else "dead" if ok is False or r.get("kill") else "unknown"
            ms = r.get("ms") if ok is True else None
        else:
            status, ms = h0.get("status") or "unknown", h0.get("ping_ms")
        par = chains_failover.unit_parallel(route, unit["id"]) if unit is not None else cm.hop_parallel(hops[0])
        out["bridge"] = {
            "sid": sid,
            "label": _carrier_label(sid, nodes, apps) if is_carrier_ref(sid) else cm.hop_title(cm.hop("proxy", sid), nodes, apps),
            "type": _carrier_type(sid, hops[0], nodes, apps) if is_carrier_ref(sid) else ((node or {}).get("proto") or None),
            "country": rtm.flag_code((node or {}).get("flag") or "") or None, "flag": (node or {}).get("flag") or None,
            "status": status, "ping_ms": ms, "unit_id": (unit or {}).get("id"), "units": len(units),
            "parallel": [cm.hop_title(cm.hop("proxy", x), nodes, apps) for x in par],
        }
    except Exception:                            # noqa: BLE001 - never breaks the chain itself
        pass
    return out


def route_paths_json(chain: dict, route: dict, data: Optional[dict] = None) -> Optional[dict]:
    """Chain.parallel_paths of a chain whose exit node rides `route` (exit_route): the live paths of THAT chain's
    front (the node's server is reached there), while both have "Главный ∥ мост" on; None otherwise."""
    if not chain_parallel(chain) or not chain_parallel(route):
        return None
    try:
        return parallel_paths_json(route, rt_of(route), data)
    except Exception:                            # noqa: BLE001
        return None


def _safe_via(chain: dict, via_ctx: Optional[dict], systun_ids: Optional[set]) -> Optional[dict]:
    try:
        return systun_via(chain, via_ctx, systun_ids)
    except Exception:                            # noqa: BLE001
        return None


def bridge_json(chain: dict, data: dict, nodes: list, apps: dict) -> Optional[dict]:
    """Hop 1 of a service On-Bridge chain as the Tk bridge menu reads it (ChainsConsole._bridge_menu): the source
    ("group" | "sets"), its sets, the bridges of the source with the excluded ones, the effective pool, the current
    bridge, and the reasons the "exclude" / "drop" items are off. None - not a service chain."""
    if not cm.is_service(chain) or not chain.get("hops"):
        return None
    first = chain["hops"][0]
    if is_bridgeless(chain):
        ref = str(first.get("ref") or "")
        saved = chain.get("saved_bridge") if isinstance(chain.get("saved_bridge"), dict) else None
        saved_ref = str((saved or {}).get("ref") or "")
        return {
            "bridgeless": True,
            "carrier": ref,
            "source": cm.BRIDGE_SRC_GROUP,
            "sets": [],
            "sources": [],
            "excluded": [],
            "pool": [],
            "current": {"sid": ref, "name": _carrier_label(ref, nodes, apps)} if ref else None,
            "saved_bridge": ({"ref": saved_ref, "name": cm.hop_title(cm.hop("proxy", saved_ref), nodes, apps)}
                             if saved_ref else None),
            "drop_problem": "мост убран",
            "remove_set_problem": "мост убран",
        }
    src = cm.bridge_source(first)
    ids = cm.hop_sets(first) if src == cm.BRIDGE_SRC_SETS else []
    try:
        sources = list(cm.onbridge_sources(data, chain, nodes))
    except Exception:
        sources = []
    excluded = [str(x) for x in first.get("pool_exclude") or []]
    pool = list(cm.effective_pool(first, nodes, str(chain.get("node") or "")))
    ref = str(first.get("ref") or "")

    def title(sid):
        return cm.hop_title(cm.hop("proxy", sid), nodes, apps) if sid else ""
    last = len(pool) <= 1
    return {
        "source": src,
        "sets": [{"id": x, "name": str((cm.find_set(data, x) or {}).get("name") or x),
                  "size": cm.set_size(data, x, nodes)} for x in ids],
        "sources": [{"sid": x, "name": title(x), "excluded": x in excluded, "in_pool": x in pool,
                     "exclude_problem": ("последний мост пула" if x not in excluded and last and x in pool
                                         else None)} for x in sources],
        "excluded": excluded,
        "pool": pool,
        "current": {"sid": ref, "name": title(ref)} if ref else None,
        "drop_problem": "последний мост пула" if last and (ref in pool or not pool) else None,
        "remove_set_problem": "последний набор" if len(ids) == 1 else None if ids else "источник - группа Bridge",
    }


# ── "Резервный узел" in parallel with a hop (decision of the user 18.11.2026) ──
MAX_PARALLEL = int(getattr(cm, "MAX_PARALLEL", 3))
#: settings.json "parallel_nodes": ⚙ / the chain card switch "Резервный узел" (no key - on)
PARALLEL_NODES_KEY = str(getattr(cm, "PARALLEL_NODES_KEY", "parallel_nodes"))


def parallel_nodes() -> bool:
    """Settings "parallel_nodes" through B.get (live - settings.json, sandbox - its copy): the same value the chains mod
    reads (chains_model.parallel_nodes_enabled) - True unless an explicit false."""
    try:
        return B.get(PARALLEL_NODES_KEY, True) is not False
    except Exception:                            # noqa: BLE001
        return True


def _par_kw() -> dict:
    """enabled= for chains_model.parallel_* (an older model without the switch: nothing)."""
    import inspect
    try:
        ok = "enabled" in inspect.signature(cm.parallel_problem).parameters
    except (AttributeError, TypeError, ValueError):
        ok = False
    return {"enabled": parallel_nodes()} if ok else {}


def chain_front_runs(chain: dict) -> bool:
    """The chain runs as the front + units (sub-chains / "Главный ∥ мост" solo front) - its hop 1 has no parallel."""
    try:
        return bool(chains_failover.runs_front(chain, parallel_default()))
    except Exception:                            # noqa: BLE001
        return chains_failover.has_subs(chain)


def chain_parallel_problem(chain: dict, index: int, front: Optional[bool] = None) -> Optional[str]:
    """Why "＋ параллельно" of hop `index` is off (None - on); the full level says so too."""
    fn = getattr(cm, "parallel_problem", None)
    if not callable(fn):
        return "старая модель цепочек: резервный узел параллельно не поддерживается"
    why = fn(chain, index, chain_front_runs(chain) if front is None else front, **_par_kw())
    if why:
        return why
    hops = chain.get("hops") or []
    if len(cm.hop_parallel(hops[index])) >= MAX_PARALLEL:
        return cm.PAR_FULL
    return None


def _hop_par_sets(h: dict, sid: str) -> list[str]:
    """Favorites set ids bound to parallel member `sid` on hop `h` (chains_model.hop_parallel_sets or fallback)."""
    fn = getattr(cm, "hop_parallel_sets", None)
    if callable(fn):
        try:
            got = fn(h, sid)
            if isinstance(got, list):
                return [str(x) for x in got if isinstance(x, str) and x]
        except Exception:                        # noqa: BLE001
            pass
    ps_key = str(getattr(cm, "PARALLEL_SETS_KEY", "parallel_sets"))
    raw = (h or {}).get(ps_key)
    if isinstance(raw, dict):
        vals = raw.get(sid)
        if isinstance(vals, list):
            return [str(x) for x in vals if isinstance(x, str) and x]
    return []


def _set_name(data: Optional[dict], set_id: str) -> str:
    """Display name of favorites set `set_id` (falls back to `set_id`)."""
    if data is not None:
        st = cm.find_set(data, set_id)
        if st and st.get("name"):
            return str(st["name"])
    return str(set_id)


def parallel_json(h: dict, nodes: list, apps: dict, p: dict, problem: Optional[str],
                  pool_sids: Optional[list] = None, rsv: Optional[dict] = None,
                  data: Optional[dict] = None) -> list[dict]:
    """Hop.parallel: [{sid, label, type, country, flag, port, running, status, ping_ms, active, sets, set_names}] -
    the parallel reserve nodes of the hop with their own health (STATE "par" of the mod: the member's own probe;
    sandbox - mock). `active` False - stored but not used now (the hop cannot run them: `problem` other than full)."""
    fn = getattr(cm, "hop_parallel", None)
    sids = fn(h) if callable(fn) else []
    from_pool = not sids and bool(pool_sids)      # the card "Резервный узел": the global pool's default reserves
    if from_pool:
        sids = list(pool_sids or [])
    # internal "@main" (MAIN_PARALLEL_ID) is rendered as the dedicated Main Node parallel card, never as a reserve card
    sids = [s for s in sids if s != MAIN_PARALLEL_ID]
    rows = {str(r.get("sid") or ""): r for r in (p.get("par") or [])
            if isinstance(r, dict) and not r.get("main") and not r.get("donor")
            and str(r.get("sid") or "") != MAIN_PARALLEL_ID}
    inactive = bool(problem) and problem != getattr(cm, "PAR_FULL", "")
    carrier = par_carrier(p) if not inactive else None
    out = []
    for j, sid in enumerate(sids, 1):
        r = rows.get(sid) or {}
        ok = r.get("ok")
        slot = slot_of_id(sid)
        if slot:
            out.append(reserve_member_json(r, rinfo(rsv, slot), not inactive, carrier, j, from_pool, slot))
            continue
        node = cm._node(nodes, sid)
        psets = [] if from_pool else _hop_par_sets(h, sid)
        out.append({"sid": sid, "label": cm.hop_title(cm.hop("proxy", sid), nodes, apps),
                    "type": (node or {}).get("proto") or None,
                    "country": rtm.flag_code((node or {}).get("flag") or "") or None,
                    "flag": (node or {}).get("flag") or None, "port": (node or {}).get("port") or None,
                    "running": bool((node or {}).get("running")) if node else None,
                    "status": "ok" if ok is True else "dead" if ok is False else "unknown",
                    "ping_ms": r.get("ms") if ok is True else None, "active": not inactive,
                    # priority failover (18.11.2026): True - this reserve carries the level now (the hop's own proxy
                    # and the reserves before it are dead), False - it waits, None - unknown (not probed / inactive)
                    "in_use": (carrier == j) if carrier is not None else None,
                    # True - not stored at the hop: the global pool's default (card "Резервный узел", default_all)
                    "pool": from_pool,
                    "watcher_hold": hold_of(sid),
                    "sets": list(psets),
                    "set_names": [_set_name(data, x) for x in psets]})
    return out


def reserve_member_json(r: dict, rsv: Optional[dict], active: bool, carrier: Optional[int], j: int,
                        from_pool: bool, slot: int = 1) -> dict:
    """ParallelNode of the member "@reserve" / "@reserve2" (the chain "Резервный узел [2]"): label - its name,
    type "chain", port - its local SOCKS port, chain / state - the reserve chain and its state. Not up (or none) -
    "dead" (the level skips it); when the reserve chain itself is `up`, reports "ok" immediately (preferring STATE
    "par" probe ms when fresh, falling back to the reserve chain's own ping_ms) so other chains never show stale
    "не отвечает" while the reserve chain's own view is green."""
    ok = r.get("ok")
    up = bool(rsv) and rsv.get("state") == "up"
    status = "ok" if up else "dead"
    ping_ms = (r.get("ms") if ok is True else None) if status == "ok" else None
    if status == "ok" and ping_ms is None and rsv:
        ping_ms = rsv.get("ping_ms")
    return {"sid": reserve_id(slot), "label": (rsv or {}).get("name") or reserve_name(slot), "type": "chain",
            "country": (rsv or {}).get("exit_country"), "flag": (rsv or {}).get("exit_flag"),
            "port": (rsv or {}).get("port"), "running": bool((rsv or {}).get("running")) if rsv else None,
            "status": status, "ping_ms": ping_ms, "active": active,
            "in_use": (carrier == j) if carrier is not None else None, "pool": from_pool, "watcher_hold": None,
            "reserve": True, "chain": (rsv or {}).get("cid"), "state": (rsv or {}).get("state") if rsv else None,
            "slot": slot, "sets": [], "set_names": []}


#: settings.json "reserve_pool": the card "Резервный узел" (the global pool of reserve nodes, 18.11.2026)
RESERVE_POOL_KEY = str(getattr(cm, "RESERVE_POOL_KEY", "reserve_pool"))
_NO_POOL = {"nodes": [], "auto": False, "default_all": False}


def reserve_pool() -> dict:
    """settings "reserve_pool" through B.get (live - settings.json, sandbox - its copy): the same value the chains mod
    reads (chains_model.reserve_pool_settings) - {nodes, auto, default_all}."""
    fn = getattr(cm, "reserve_pool_settings", None)
    if not callable(fn):
        return dict(_NO_POOL)
    try:
        return fn(raw=B.get(RESERVE_POOL_KEY, None) or {})
    except Exception:                            # noqa: BLE001
        return dict(_NO_POOL)


def pool_levels_of(chain: Optional[dict], nodes: Optional[list], apps: dict, pool: Optional[dict] = None,
                   data: Optional[dict] = None) -> dict:
    """chains_model.pool_levels with the settings of this backend ({} - off / an older model): "reserve_pool"
    "default_all" -> the levels without their own list take "@reserve" (the reserve chain of `data`, None - loaded)."""
    fn = getattr(cm, "pool_levels", None)
    if not callable(fn):
        return {}
    try:
        pool = reserve_pool() if pool is None else pool
        if not pool.get("default_all") and not (has_slot2() and reserve2_settings()["default_all"]):
            return {}
        if data is None:
            data = cm.load(B.get)
        if has_slot2():                          # slot 2 rides in the pool ("reserve2": its final switch)
            pool = dict(pool, **{RESERVE2_KEY: {"enabled": slot_on(2),
                                                "default_all": reserve2_settings()["default_all"]}})
        return fn(chain, nodes or (), apps, pool, enabled=parallel_nodes(), **rsv_kw(data, fn))
    except Exception:                            # noqa: BLE001 - never breaks the chain itself
        return {}


# ── "Резервный узел" as a service chain (decision of the user 18.11.2026, docs/RESERVE_CHAIN_CONTRACT.md) ──
RESERVE_ID = str(getattr(cm, "RESERVE_ID", "@reserve"))
RESERVE_NAME = str(getattr(cm, "RESERVE_CHAIN_NAME", "Резервный узел"))


def is_reserve(chain: Optional[dict]) -> bool:
    """A reserve node chain of ANY slot ("Резервный узел" / "Резервный узел 2")."""
    fn = getattr(cm, "is_reserve_chain", None)
    return bool(callable(fn) and fn(chain))


# ── "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md 1): slots 1 / 2 ──
RESERVE2_ID = str(getattr(cm, "RESERVE2_ID", "@reserve2"))
RESERVE2_NAME = str(getattr(cm, "RESERVE2_CHAIN_NAME", "Резервный узел 2"))
RESERVE2_KEY = str(getattr(cm, "RESERVE2_KEY", "reserve2"))
RESERVE_SLOTS = (1, 2)
_R2_TEXTS = {"locked": "Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)",
             "self": "Резервный узел 2 не может быть резервом самого себя",
             "none": "Резервный узел 2 ещё не создан - включите «Резервный узел 2» (⚙)",
             "off": "«Резервный узел 2» выключен - включите его (⚙)",
             "twice": "Резервный узел 2 уже стоит резервом этого звена"}
N_BAD = "n: 1 или 2"


def has_slot2() -> bool:
    """The model knows "Резервный узел 2" (chains_model.rsvs_of / reserve_slot)."""
    return callable(getattr(cm, "rsvs_of", None)) and callable(getattr(cm, "reserve_slot", None))


def reserve_id(slot: int) -> str:
    return RESERVE2_ID if slot == 2 else RESERVE_ID


def reserve_name(slot: int) -> str:
    return RESERVE2_NAME if slot == 2 else RESERVE_NAME


def slot_of_id(sid: Any) -> int:
    """1 - "@reserve", 2 - "@reserve2", 0 - a proxy."""
    return 1 if sid == RESERVE_ID else 2 if sid == RESERVE2_ID else 0


def reserve_text(slot: int, kind: str) -> str:
    """chains_model.reserve_text (slot 1 - the old RESERVE_* texts)."""
    fn = getattr(cm, "reserve_text", None)
    if callable(fn):
        try:
            got = fn(slot, kind)
            if got:
                return str(got)
        except Exception:                        # noqa: BLE001
            pass
    if slot == 1:
        return str(getattr(cm, "RESERVE_" + kind.upper(), "") or kind)
    return str(getattr(cm, "RESERVE2_" + kind.upper(), "") or _R2_TEXTS.get(kind, kind))


def reserve_slot(chain: Optional[dict]) -> int:
    """0 - an ordinary chain, 1 - "Резервный узел", 2 - "Резервный узел 2"."""
    fn = getattr(cm, "reserve_slot", None)
    if callable(fn):
        try:
            return int(fn(chain) or 0)
        except Exception:                        # noqa: BLE001
            return 0
    return 1 if is_reserve(chain) else 0


def reserve2_settings() -> dict:
    """settings "reserve2" as stored: {enabled, default_all} (no key - both false)."""
    try:
        raw = B.get(RESERVE2_KEY, None)
    except Exception:                            # noqa: BLE001
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    return {"enabled": raw.get("enabled") is True, "default_all": raw.get("default_all") is True}


def reserve_mode_settings(slot: int = 1) -> dict:
    """Managed chain-mode settings for Reserve Node `slot` (1 -> reserve_pool, 2 -> reserve2):
    {mode, entry_sets, exit_sets}."""
    key = RESERVE2_KEY if slot == 2 else RESERVE_POOL_KEY
    try:
        raw = B.get(key, None)
    except Exception:                            # noqa: BLE001
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    return {
        "mode": _norm_systun_mode(raw.get("mode"), default=DEFAULT_RESERVE_MODE),
        "entry_sets": _norm_systun_sets(raw.get("entry_sets")),
        "exit_sets": _norm_systun_sets(raw.get("exit_sets")),
    }


def _reserve_mode_info(data: dict, nodes: list, slot: int = 1, cfg: Optional[dict] = None) -> dict:
    """Build mode_info for Reserve Node `slot` via chains_model.reserve_mode_info (with safe fallback)."""
    rm = reserve_mode_settings(slot) if cfg is None else cfg
    fn = getattr(cm, "reserve_mode_info", None)
    if callable(fn):
        try:
            return fn(
                data, nodes, slot=slot,
                mode=rm["mode"], entry_sets=rm["entry_sets"], exit_sets=rm["exit_sets"],
            )
        except Exception:                        # noqa: BLE001
            pass
    vless_n = sum(1 for n in (nodes or []) if isinstance(n, dict) and n.get("proto") == "vless")
    awg_n = sum(1 for n in (nodes or []) if isinstance(n, dict) and n.get("proto") == "amneziawg")
    return {
        "mode": rm["mode"],
        "vless_count": vless_n,
        "awg_count": awg_n,
        "modes": {
            "manual": {"ready": True, "degraded": False, "note": ""},
            "dual_awg": {
                "ready": awg_n >= 1,
                "degraded": 1 <= awg_n < 2,
                "note": "" if awg_n >= 2 else (f"узлов AWG: {awg_n} из 2" if awg_n >= 1 else "нужен минимум 1 узел AWG"),
            },
            "triple_vless_plus_awg": {
                "ready": vless_n >= 1 or awg_n >= 1,
                "degraded": (vless_n >= 1 or awg_n >= 1) and (vless_n < 3 or awg_n < 1),
                "note": (
                    "" if (vless_n >= 3 and awg_n >= 1)
                    else (
                        "нужен минимум 1 узел VLESS или AWG" if (vless_n < 1 and awg_n < 1)
                        else (
                            f"нет AWG (VLESS: {min(3, vless_n)} из 3)" if awg_n < 1
                            else f"VLESS: {min(3, vless_n)} из 3, AWG: {min(1, awg_n)} из 1"
                        )
                    )
                ),
            },
            "triple_vless_awg": {"ready": vless_n >= 1 and awg_n >= 1, "degraded": False, "note": ""},
            "triple_awg_awg": {"ready": awg_n >= 2, "degraded": False, "note": ""},
            "dual_awg_dual_awg": {"ready": awg_n >= 2, "degraded": False, "note": ""},
        },
        "entries": [],
        "exits": [],
        "warning": "",
    }


def _reserve_modes_json(data: dict, nodes: list) -> dict:
    """Read-only per-slot managed-mode snapshot for Reserve 1 & Reserve 2 in GET /api/state."""
    out: dict = {}
    for k in (1, 2):
        rm = reserve_mode_settings(k)
        out[str(k)] = {
            "mode": rm["mode"],
            "entry_sets": list(rm["entry_sets"]),
            "exit_sets": list(rm["exit_sets"]),
            "mode_info": _reserve_mode_info(data, nodes, k, rm),
        }
    return out


def slot_on(slot: int) -> bool:
    """The final switch of a reserve slot: 1 - settings "parallel_nodes"; 2 - "parallel_nodes" AND "reserve2"
    "enabled" (and a model that knows slot 2)."""
    if slot == 2:
        return parallel_nodes() and has_slot2() and reserve2_settings()["enabled"]
    return parallel_nodes()


def reserve_chain_of(data: Optional[dict], slot: int = 1) -> Optional[dict]:
    fn = getattr(cm, "reserve_chain", None)
    if not callable(fn):
        return None
    if slot == 1:
        rc = fn(data)
        return rc if rc is None or reserve_slot(rc) in (0, 1) else None
    if not has_slot2():
        return None
    try:
        return fn(data, slot=slot)
    except TypeError:
        return None


def _accepts(fn: Any, name: str) -> bool:
    import inspect
    try:
        ps = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in ps or any(x.kind == x.VAR_KEYWORD for x in ps.values())


def rsv_kw(data: Optional[dict], fn: Any = None) -> dict:
    """rsv= (+ rsvs= / data= of a model that knows "Резервный узел 2") for chains_model.add_parallel / set_parallel /
    parallel_candidate_problem / apply_reserve / pool_levels: the reserve chains (False - none) - "@reserve" /
    "@reserve2" are checked against them (no chain / itself / a cycle). `fn` - only the arguments it takes."""
    out: dict = {}
    f = getattr(cm, "rsv_of", None)
    if callable(f):
        out["rsv"] = f(data)
    g = getattr(cm, "rsvs_of", None)
    if callable(g) and data is not None:
        try:                                     # a slot switched off: its member is refused ("off")
            out["rsvs"] = (g(data, on={k: slot_on(k) for k in RESERVE_SLOTS}) if _accepts(g, "on") else g(data))
            out["data"] = data
        except Exception:                        # noqa: BLE001
            pass
    if fn is not None:
        out = {k: v for k, v in out.items() if _accepts(fn, k)}
    elif "rsvs" in out:
        out = {"rsv": out.get("rsv")} if "rsv" in out else {}
    return out


def reserve_info(data: Optional[dict], slot: int = 1) -> Optional[dict]:
    """The reserve chain of `slot` as a member "@reserve" / "@reserve2" of other levels: {cid, name, port, state,
    running, exit_country, exit_flag, enabled, slot}; None - there is none."""
    rc = reserve_chain_of(data, slot)
    if rc is None:
        return None
    try:
        rt = rt_of(rc)
    except Exception:                            # noqa: BLE001
        rt = {}
    on = slot_on(slot)
    return {"cid": rc["id"], "name": rc.get("name") or reserve_name(slot), "port": int(rc.get("port") or 0) or None,
            "state": (rt.get("state") or "unknown") if on else "down", "running": bool(rt.get("running")) and on,
            "ping_ms": rt.get("ping_ms") if on else None,
            "exit_country": rt.get("exit_country"), "exit_flag": rt.get("exit_flag"), "enabled": on, "slot": slot}


def reserve_infos(data: Optional[dict]) -> dict:
    """{1: reserve_info slot 1, 2: slot 2} - the `rsv` of one request."""
    return {slot: reserve_info(data, slot) for slot in RESERVE_SLOTS}


def rinfo(rsv: Any, slot: int) -> Optional[dict]:
    """The info of `slot` from an `rsv` argument: reserve_infos, or (older callers) the info of slot 1 itself."""
    if isinstance(rsv, dict) and ("cid" not in rsv) and any(k in rsv for k in RESERVE_SLOTS):
        return rsv.get(slot)
    return rsv if slot == 1 else None


# ── "Донор прокси вне очереди" (RESERVE2_DONOR_CONTRACT.md 2) ──
DONOR_KEY = str(getattr(cm, "DONOR_KEY", "donor_nodes"))
DONOR_OFF = "«Донор прокси вне очереди» выключен (⚙)"
DONOR_NONE = "нет живого прокси-донора"
DONOR_OLD = "старая модель цепочек: донор не поддерживается"


def donor_nodes() -> bool:
    """settings "donor_nodes" (no key - true; chains_model.donor_enabled)."""
    fn = getattr(cm, "donor_enabled", None)
    if callable(fn):
        try:
            return bool(fn(B.get))
        except Exception:                        # noqa: BLE001
            pass
    try:
        return B.get(DONOR_KEY, True) is not False
    except Exception:                            # noqa: BLE001
        return True


# ── "Общие VLESS-прокси Главного и Резервного узла" (SHARED_VLESS_MAIN_RESERVE_CONTRACT.md) ──
SHARED_VLESS_KEY = str(getattr(cm, "SHARED_VLESS_KEY", "main_reserve_shared_vless"))


def main_reserve_shared_vless() -> bool:
    """settings "main_reserve_shared_vless" (no key - true; chains_model.main_reserve_shared_vless_enabled)."""
    fn = getattr(cm, "main_reserve_shared_vless_enabled", None)
    if callable(fn):
        try:
            return bool(fn(B.get))
        except Exception:                        # noqa: BLE001
            pass
    try:
        return B.get(SHARED_VLESS_KEY, True) is not False
    except Exception:                            # noqa: BLE001
        return True


# ── "Разрешить адаптеры мобильного модема (USB/Wi-Fi tethering)" для System TUN ──
TUN_TETHERING_KEY = "tun_allow_tethering_adapters"


def tun_tethering_enabled() -> bool:
    """settings "tun_allow_tethering_adapters" (no key - false)."""
    try:
        return B.get(TUN_TETHERING_KEY, False) is True
    except Exception:                            # noqa: BLE001
        return False


def donor_recipient(chain: Optional[dict], systun_ids: Optional[Any] = None) -> bool:
    """Only the main node (slot 1 / slot 2) and the reserve nodes take a donor (chains_model.donor_recipient)."""
    if is_systun(chain, systun_ids if systun_ids is not None else _systun_raw_ids()):
        return True
    fn = getattr(cm, "donor_recipient", None)
    if callable(fn):
        try:
            return bool(fn(chain))
        except Exception:                        # noqa: BLE001
            pass
    return is_reserve(chain)


def donor_row(key: str, d: dict, nodes: list) -> dict:
    """DonorRow: {key, hop, unit, sid, label, type, country, flag, from_chain, from_name, from_hop, mode, since,
    status, ping_ms, in_use} of rt "donor"[key]."""
    key = str(key)
    unit = key[2:] if key.startswith("u:") else None
    try:
        hop_i = 0 if unit else int(key)
    except ValueError:
        hop_i = 0
    sid = str(d.get("sid") or "")
    node = cm._node(nodes, sid) if sid else None
    try:
        label = cm.hop_title(cm.hop("proxy", sid), nodes, {}) if sid else ""
    except Exception:                            # noqa: BLE001
        label = sid
    ok = d.get("ok")
    status = "ok" if ok is True else "dead" if ok is False else "unknown"
    return {"key": key, "hop": hop_i, "unit": unit, "sid": sid, "label": label,
            "type": (node or {}).get("proto") or None,
            "country": rtm.flag_code((node or {}).get("flag") or "") or None, "flag": (node or {}).get("flag") or None,
            "from_chain": d.get("from") or None, "from_name": d.get("from_name") or None,
            "from_hop": d.get("from_hop"), "mode": "via" if d.get("mode") == "via" else "member",
            "since": d.get("since"), "status": status, "ping_ms": d.get("ms") if status == "ok" else None,
            "in_use": d.get("active") if isinstance(d.get("active"), bool) else None}


def donor_map(chain: dict, rt: dict, nodes: list, systun_ids: Optional[set] = None) -> dict:
    """{key: DonorRow} of a recipient chain (rt "donor"); {} - none / not a recipient."""
    raw = (rt or {}).get("donor") or {}
    if not raw or not donor_recipient(chain, systun_ids):
        return {}
    return {str(k): donor_row(k, v, nodes) for k, v in raw.items() if isinstance(v, dict)}


def lent_map(data: Optional[dict], nodes: list) -> dict:
    """{donor chain id: [{hop, sid, to_chain, to_name, to_hop, to_unit, in_use}]} - Chain.lent of every chain (only
    the recipients - the main node, the reserve nodes - hold donors)."""
    out: dict = {}
    ids = _systun_raw_ids()
    for c in (data or {}).get("chains", []):
        if not isinstance(c, dict) or not donor_recipient(c, ids):
            continue
        try:
            rows = donor_map(c, rt_of(c), nodes, ids)
        except Exception:                        # noqa: BLE001
            continue
        for d in rows.values():
            if d["from_chain"]:
                out.setdefault(d["from_chain"], []).append(
                    {"hop": d["from_hop"], "sid": d["sid"], "to_chain": c["id"], "to_name": c.get("name") or c["id"],
                     "to_hop": d["hop"], "to_unit": d["unit"], "in_use": d["in_use"]})
    return out


def _sb_free(_p: int) -> bool:
    return True


def ensure_reserve(ctx: "Ctx", create: bool = True, slot: int = 1) -> Optional[dict]:
    """The reserve chain of `ctx` made now (settings "parallel_nodes" on, none yet): the old "reserve_pool" "nodes"
    migrate into it (chains_model.ensure_reserve_chain; the pool's nodes are cleared after), its port allocated
    (sandbox: no real bind check), saved; the mock starts it. Returns the chain (None - off / an older model).
    `slot` 2 - "Резервный узел 2" (on: "parallel_nodes" and "reserve2" "enabled"; no migration, no hops)."""
    fn = getattr(cm, "ensure_reserve_chain", None)
    if not callable(fn):
        return None
    rm = reserve_mode_settings(slot)
    mode_kw = (
        {"mode": rm["mode"], "entry_sets": rm["entry_sets"], "exit_sets": rm["exit_sets"]}
        if _accepts(fn, "mode") else {}
    )
    if slot == 2:
        if not has_slot2() or not _accepts(fn, "slot"):
            return None
        pool = {"nodes": [], "auto": False, "default_all": reserve2_settings()["default_all"]}
        rc, made = fn(ctx.data, ctx.nodes, enabled=slot_on(2), pool=pool, create=create, slot=2, **mode_kw)
    else:
        pool = reserve_pool()
        rc, made = fn(ctx.data, ctx.nodes, enabled=parallel_nodes(), pool=pool, create=create, **mode_kw)
    if rc is None or not made:
        return rc
    try:
        node_ports = [n.get("port") for n in ctx.nodes if n.get("port")]
        cm.allocate_port(ctx.data, rc["id"], node_ports, None if live() else _sb_free)
    except Exception:                            # noqa: BLE001 - the mod allocates it at the start
        pass
    ctx.save()
    if slot == 1 and pool.get("nodes"):
        mig = cm.reserve_migrated(pool)
        mig["mode"] = rm["mode"]
        if rm["entry_sets"]:
            mig["entry_sets"] = list(rm["entry_sets"])
        if rm["exit_sets"]:
            mig["exit_sets"] = list(rm["exit_sets"])
        B.set_(RESERVE_POOL_KEY, mig)
    rc = reserve_chain_of(ctx.data, slot)
    if not live() and rc is not None:
        B.rt.reserve_cids[slot] = rc["id"]
        if rc.get("hops"):
            B.rt.start_chain(rc["id"], rc)
    return rc


def par_carrier(p: Optional[dict]) -> Optional[int]:
    """Which member carries a "Резервный узел" level now (rt hop "par", the mod's par_active: priority failover,
    18.11.2026): 0 - the hop's own proxy (or parallel Main Node "@main"), j - reserve j (1-based, in the stored
    order); None - not probed yet."""
    rows = [r for r in ((p or {}).get("par") or [])
            if isinstance(r, dict) and str(r.get("sid") or "") != MAIN_PARALLEL_ID]
    if not rows:
        return None
    for j, r in enumerate(rows):
        if r.get("active") is True:
            return j
    if any(isinstance(r.get("active"), bool) for r in rows):
        return 0
    act = getattr(cm, "par_active", None)                    # an older mod without "active": the same order here
    return int(act(rows)) if callable(act) else None


def par_reserve_json(chain: dict, hops_out: list) -> list[dict]:
    """Chain.par_reserve: the levels whose traffic a RESERVE carries now (its own proxy is dead) -
    [{index, sid, label, country, flag}] in hop order; [] - every level goes through its own proxy."""
    out = []
    for h in hops_out:
        for r in h.get("parallel") or []:
            if r.get("in_use") is True:
                out.append({"index": h["index"], "sid": r["sid"], "label": r["label"], "country": r.get("country"),
                            "flag": r.get("flag")})
        d = h.get("donor")
        if isinstance(d, dict) and d.get("in_use") is True:     # the out-of-queue donor carries the level
            out.append({"index": h["index"], "sid": d["sid"], "label": d["label"], "country": d.get("country"),
                        "flag": d.get("flag"), "donor": True})
    return out


def hold_of(sid: Any) -> Optional[str]:
    """chains_model.watcher_hold (the Watcher's stop-list / pause of node `sid`), None - not held / older model."""
    fn = getattr(cm, "watcher_hold", None)
    if not callable(fn) or not sid:
        return None
    try:
        return fn(str(sid)) or None
    except Exception:                            # noqa: BLE001
        return None


def units_json(u: dict, nodes: list, rt: dict, chain: Optional[dict] = None, apps: Optional[dict] = None,
               data: Optional[dict] = None, rsv: Any = _UNSET, donors: Optional[dict] = None) -> dict:
    r = (rt.get("units") or {}).get(u["id"]) or {}
    out = {"id": u["id"], "main": bool(u.get("main")), "ref": u.get("ref"),
           "bridge": cm.hop_title(cm.hop("proxy", u["ref"]), nodes) if u.get("ref") else None,
           "active": r.get("active"), "ok": r.get("ok"), "ms": r.get("ms"), "error": r.get("error") or None,
           "running": r.get("running"), "kill": r.get("kill"), "via": r.get("via"),
           "watcher_hold": hold_of(u.get("ref")),
           # "Донор прокси вне очереди": the donor of this unit's hop 1 (key "u:<uid>"; the main unit - also "0")
           "donor": (donors or {}).get(f"u:{u['id']}") or ((donors or {}).get("0") if u.get("main") else None)}
    if chain is not None:
        out.update(unit_parallel_json(chain, u, nodes, apps or {}, rt, data, rsv))
    return out


def unit_parallel_json(chain: dict, u: dict, nodes: list, apps: dict, rt: dict, data: Optional[dict] = None,
                       rsv: Any = _UNSET) -> dict:
    """Unit.parallel / Unit.parallel_problem: the unit's OWN reserve nodes of hop 1 (18.11.2026 third round,
    chains_failover.unit_parallel - the main unit: hop 1 of the chain, a sub: its "hop"). The members' health -
    STATE "par" of hop 1 (the probe of the ACTIVE unit: another unit's members - unknown)."""
    try:
        if u.get("main"):
            uc = chain
        else:
            uc = chains_failover.unit_chain(chain, u["id"])
        h = (uc.get("hops") or [{}])[0]
        problem = chain_parallel_problem(uc, 0)
        if data is None:
            data = load_data()
        if rsv is _UNSET:
            rsv = reserve_infos(data)
        pool0 = pool_levels_of(uc, nodes, apps, data=data).get(0)
        hops = (rt or {}).get("hops") or []
        r = ((rt or {}).get("units") or {}).get(u["id"]) or {}
        mock = bool((rt or {}).get("mock"))
        p0 = hops[0] if hops and (mock or r.get("active")) else {}
        return {"parallel": parallel_json(h, nodes, apps, p0 or {}, problem, pool0, rsv, data=data),
                "parallel_problem": problem}
    except Exception:                            # noqa: BLE001 - never breaks the chain itself
        return {"parallel": [], "parallel_problem": None}


def status_json(chain: dict, nodes: list, rt: Optional[dict] = None, data: Optional[dict] = None,
                rsv: Any = _UNSET, lent: Any = _UNSET) -> dict:
    """The SSE "status" payload: runtime fields only."""
    rt = rt or rt_of(chain)
    if data is None:
        data = load_data()
    if rsv is _UNSET:
        rsv = reserve_infos(data)
    if lent is _UNSET:
        lent = lent_map(data, nodes)
    donors = donor_map(chain, rt, nodes)
    units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
    plevels = pool_levels_of(chain, nodes, {}, data=data)
    hops = [{"index": h["index"], "status": h["status"], "ping_ms": h["ping_ms"], "note": h.get("note"),
             "error": h.get("error"), "nested": h.get("nested"), "reserve_ok": h.get("reserve_ok"),
             "checking": bool(h.get("checking")), "donor": donors.get(str(h["index"])),
             **({"parallel": _par_status(chain, h, nodes, plevels, rsv, data=data), "par_carrier": par_carrier(h)}
                if _has_par(chain, h, plevels) or donors.get(str(h["index"])) else {})}
            for h in rt["hops"]]
    route = exit_route_of(chain, data, nodes)
    pp = route_paths_json(chain, route, data) if route is not None else parallel_paths_json(chain, rt, data)
    return {"cid": chain["id"], "state": rt["state"], "running": rt.get("running"), "ping_ms": rt.get("ping_ms"),
            "exit_ip": rt.get("exit_ip"), "exit_country": rt.get("exit_country"), "exit_flag": rt.get("exit_flag"),
            "checked_at": rt.get("checked_at"), "error": rt.get("error"), "retry_in": rt.get("retry_in"),
            "via": rt.get("via"), "checking": bool(rt.get("checking")),
            "hops": hops, "par_reserve": par_reserve_json(chain, hops),
            "parallel_paths": pp,
            "donors": sorted(donors.values(), key=lambda d: (d["hop"], d["unit"] or "")),
            "lent": list((lent or {}).get(chain["id"]) or []),
            "shared_vless": rt.get("shared_vless") if isinstance(rt.get("shared_vless"), dict) else None,
            "units": [units_json(u, nodes, rt, chain, None, data, rsv, donors) for u in units],
            "mock": bool(rt.get("mock"))}


def _has_par(chain: dict, h: dict, plevels: Optional[dict] = None) -> bool:
    hops = chain.get("hops") or []
    i = h.get("index")
    return (isinstance(i, int) and 0 <= i < len(hops)
            and bool(cm.hop_parallel(hops[i]) or (plevels or {}).get(i)))


def _par_status(chain: dict, h: dict, nodes: list, plevels: Optional[dict] = None,
                rsv: Optional[dict] = None, data: Optional[dict] = None) -> list[dict]:
    i = h["index"]
    return parallel_json(chain["hops"][i], nodes, {}, h, chain_parallel_problem(chain, i), (plevels or {}).get(i),
                         rsv, data=data)


def mock_status(chain: dict) -> dict:
    """Kept for the old tests: the status of a chain (sandbox mock)."""
    return status_json(chain, load_nodes())


def node_json(n: dict) -> dict:
    return {"id": n["sid"], "name": n.get("name") or n["sid"], "proto": n.get("proto") or "",
            "country": rtm.flag_code(n.get("flag") or "") or None, "host": n.get("host") or "",
            "flag": n.get("flag") or None, "port": n.get("port") or None, "bridge": bool(n.get("bridge")),
            "running": bool(n.get("running"))}


def sets_json(data: dict, nodes: list) -> list[dict]:
    out = []
    for t_ in cm.HOP_TYPES:
        s = cm.find_set(data, cm.BUILTIN_SET + t_)
        if s:
            out.append({"id": s["id"], "name": s.get("name"), "type": t_, "types": [t_], "builtin": True,
                        "size": cm.set_size(data, s["id"], nodes)})
    for s in data.get("sets") or []:
        out.append({"id": s["id"], "name": s.get("name"), "type": s.get("type"), "types": cm._clean_types(s),
                    "builtin": False, "size": cm.set_size(data, s["id"], nodes), "proxies": list(s.get("proxies") or []),
                    "users": len(cm.set_users(data, s["id"]))})
    return out


def meta_json() -> dict:
    m = B.rt.meta()
    return {"mode": B.mode, "mod_up": bool(m["up"]) if live() else True, "mod_version": m.get("version"),
            "host_up": host_up() if live() else None, "sandbox": not live(), "mock_runtime": not live(),
            "max_hops": cm.MAX_HOPS, "hop_types": list(cm.HOP_TYPES), "max_subs": chains_failover.STANDARD_UNITS - 1,
            "max_parallel": MAX_PARALLEL,
            "sandbox_file": None if live() else str(SANDBOX)}


# ── System TUN: the main node (build/system_tun_brief.md, decision of the user 16.11.2026) ──
#: settings.json "system_tun" {"enabled", "port", "tun_name", "main2_enabled", "port2", "tun_slot", "chains_slot"};
#: main node slot 1 = "service": "system_tun", slot 2 = "service": "system_tun_2"
SYSTUN_KEY = "system_tun"
SYSTUN_SERVICE = str(getattr(cm, "SERVICE_SYSTEM_TUN", "system_tun"))
SYSTUN2_SERVICE = str(getattr(cm, "SERVICE_SYSTEM_TUN_2", "system_tun_2"))
SYSTUN2_NAME = str(getattr(cm, "SYSTEM_TUN_2_NAME", "Главный узел 2"))
SYSTUN_MODES = (
    "manual",
    "dual_awg",
    "triple_vless_plus_awg",
    "triple_vless_awg",
    "triple_awg_awg",
    "dual_awg_dual_awg",
)
_SYSTUN_MODE_ALIASES = {
    "2awg": "dual_awg",
    "2xawg": "dual_awg",
    "triple_awg": "dual_awg",
    "3awg": "dual_awg",
    "3xawg": "dual_awg",
    "via_reserve": "dual_awg",
    "via_reserves": "dual_awg",
    "reserve_dual_awg": "dual_awg",
    "3vless+awg": "triple_vless_plus_awg",
    "3vless+1awg": "triple_vless_plus_awg",
    "3vless_plus_awg": "triple_vless_plus_awg",
    "triple_vless_plus_awg": "triple_vless_plus_awg",
}
DEFAULT_SYSTUN_MODE = "dual_awg"
DEFAULT_RESERVE_MODE = str(getattr(cm, "DEFAULT_RESERVE_MODE", "triple_vless_plus_awg"))
SYSTUN_DEFAULTS = {
    "enabled": False,
    "port": 1888,
    "tun_name": "v2s-system",
    "main2_enabled": False,
    "port2": 1889,
    "tun_slot": 1,
    "chains_slot": 1,
    "mode": DEFAULT_SYSTUN_MODE,
    "entry_sets": [],
    "exit_sets": [],
    "mode2": DEFAULT_SYSTUN_MODE,
    "entry_sets2": [],
    "exit_sets2": [],
}
SYSTUN_PORT_MIN, SYSTUN_PORT_MAX = 1024, 65535 - 10000      # the front also listens on port + 10000 (HTTP)
SYSTUN_LOCKED = "Главный узел удалить нельзя - выключите его в настройках (⚙ «Главный узел — TUN на всю систему»)"
SYSTUN2_LOCKED = "Главный узел 2 удалить нельзя - выключите его в настройках (⚙ «Главный узел — TUN на всю систему»)"
SYSTUN_PORT_BAD = f"Служебный сокет главного узла: целое число {SYSTUN_PORT_MIN}–{SYSTUN_PORT_MAX}"
SYSTUN2_ENABLE_FIRST = "Сначала включите Главный узел 2"
DEFAULT_TG_PORT = 9910


def _st_main2(s: Optional[dict]) -> bool:
    return bool((s or {}).get("main2_enabled"))


def _st_port2(s: Optional[dict]) -> int:
    try:
        v = (s or {}).get("port2", SYSTUN_DEFAULTS["port2"])
        p = SYSTUN_DEFAULTS["port2"] if isinstance(v, bool) else int(v)
        return p if SYSTUN_PORT_MIN <= p <= SYSTUN_PORT_MAX else SYSTUN_DEFAULTS["port2"]
    except (TypeError, ValueError):
        return SYSTUN_DEFAULTS["port2"]


def _st_tun_slot(s: Optional[dict]) -> int:
    if not _st_main2(s):
        return 1
    ts = (s or {}).get("tun_slot")
    return 2 if (not isinstance(ts, bool) and ts == 2) else 1


def _st_chains_slot(s: Optional[dict]) -> int:
    if not _st_main2(s):
        return 1
    cs = (s or {}).get("chains_slot")
    return 2 if (not isinstance(cs, bool) and cs == 2) else 1


def _norm_systun_mode(v: Any, default: str = DEFAULT_SYSTUN_MODE) -> str:
    if isinstance(v, str):
        s = v.strip().lower()
        s = _SYSTUN_MODE_ALIASES.get(s, s)
        if s in SYSTUN_MODES:
            return s
    return default


def _norm_systun_sets(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in v:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def systun_settings() -> dict:
    """settings "system_tun" over the defaults (a broken value -> the default of that key)."""
    raw = B.get(SYSTUN_KEY, None)
    raw = raw if isinstance(raw, dict) else {}
    out = dict(SYSTUN_DEFAULTS)
    out["enabled"] = raw.get("enabled") is True
    try:
        v = raw.get("port", SYSTUN_DEFAULTS["port"])
        p = SYSTUN_DEFAULTS["port"] if isinstance(v, bool) else int(v)
        out["port"] = p if SYSTUN_PORT_MIN <= p <= SYSTUN_PORT_MAX else SYSTUN_DEFAULTS["port"]
    except (TypeError, ValueError):
        pass
    if isinstance(raw.get("tun_name"), str) and raw["tun_name"].strip():
        out["tun_name"] = raw["tun_name"].strip()
    out["main2_enabled"] = raw.get("main2_enabled") is True
    try:
        v2 = raw.get("port2", SYSTUN_DEFAULTS["port2"])
        p2 = SYSTUN_DEFAULTS["port2"] if isinstance(v2, bool) else int(v2)
        out["port2"] = p2 if SYSTUN_PORT_MIN <= p2 <= SYSTUN_PORT_MAX else SYSTUN_DEFAULTS["port2"]
    except (TypeError, ValueError):
        pass
    if out["port2"] == out["port"]:
        out["port2"] = out["port"] + 1 if out["port"] < SYSTUN_PORT_MAX else SYSTUN_DEFAULTS["port2"]
    if out["main2_enabled"]:
        ts = raw.get("tun_slot")
        cs = raw.get("chains_slot")
        out["tun_slot"] = 2 if (not isinstance(ts, bool) and ts == 2) else 1
        out["chains_slot"] = 2 if (not isinstance(cs, bool) and cs == 2) else 1
    else:
        out["tun_slot"] = 1
        out["chains_slot"] = 1
    out["mode"] = _norm_systun_mode(raw.get("mode"))
    out["entry_sets"] = _norm_systun_sets(raw.get("entry_sets"))
    out["exit_sets"] = _norm_systun_sets(raw.get("exit_sets"))
    out["mode2"] = _norm_systun_mode(raw.get("mode2"))
    out["entry_sets2"] = _norm_systun_sets(raw.get("entry_sets2"))
    out["exit_sets2"] = _norm_systun_sets(raw.get("exit_sets2"))
    return out


def _systun_raw_ids() -> dict[str, int]:
    """Ids of the chains stored with "service": "system_tun" (1) or "system_tun_2" (2) (raw settings: a model that
    does not know the key yet would drop it in normalize)."""
    raw = B.get(cm.SETTINGS_KEY, None)
    items = raw.get("chains") if isinstance(raw, dict) else None
    out: dict[str, int] = {}
    for c in items or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        svc = c.get("service")
        if svc == SYSTUN_SERVICE:
            out[str(c["id"])] = 1
        elif svc == SYSTUN2_SERVICE:
            out[str(c["id"])] = 2
    return out


def main_slot(chain: Optional[dict], raw_ids: Optional[Any] = None) -> int:
    """1 - Main Node (slot 1, service "system_tun"), 2 - Main Node 2 (slot 2, service "system_tun_2"), 0 - other."""
    if not isinstance(chain, dict):
        return 0
    fn = getattr(cm, "main_slot", None)
    if callable(fn):
        try:
            s = int(fn(chain) or 0)
            if s in (1, 2):
                return s
        except Exception:                            # noqa: BLE001
            pass
    svc = chain.get("service")
    if svc == SYSTUN2_SERVICE:
        return 2
    if svc == SYSTUN_SERVICE:
        return 1
    cid = chain.get("id")
    if cid and raw_ids:
        if isinstance(raw_ids, dict):
            v = raw_ids.get(cid)
            if v in (1, 2):
                return int(v)
        elif cid in raw_ids:
            return 1
    fn_is = getattr(cm, "is_system_tun", None)
    if callable(fn_is) and fn_is(chain):
        return 1
    return 0


def is_systun(chain: Optional[dict], raw_ids: Optional[Any] = None) -> bool:
    return main_slot(chain, raw_ids) in (1, 2)


def systun_chain(data: dict, raw_ids: Optional[Any] = None, slot: int = 1) -> Optional[dict]:
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    want = 2 if slot == 2 else 1
    return next((c for c in data.get("chains") or [] if main_slot(c, raw_ids) == want), None)


def tun_main_chain(data: dict, raw_ids: Optional[Any] = None) -> Optional[dict]:
    """Chain driving the system TUN adapter (tun_slot, fallback slot 1)."""
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    if _st_tun_slot(systun_settings()) == 2:
        c2 = systun_chain(data, raw_ids, slot=2)
        if c2 is not None:
            return c2
    return systun_chain(data, raw_ids, slot=1)


def chains_main_chain(data: dict, raw_ids: Optional[Any] = None) -> Optional[dict]:
    """Chain acting as Main Node for chains (@main, via_main, parallel_paths; chains_slot, fallback slot 1)."""
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    if _st_chains_slot(systun_settings()) == 2:
        c2 = systun_chain(data, raw_ids, slot=2)
        if c2 is not None:
            return c2
    return systun_chain(data, raw_ids, slot=1)


def chains_main_port() -> int:
    """Active SOCKS port of Main Node for chains (port2 when main2_enabled and chains_slot == 2 else port)."""
    s = systun_settings()
    return _st_port2(s) if _st_chains_slot(s) == 2 else int(s["port"])


def tun_main_port() -> int:
    """Active SOCKS port of Main Node for system TUN (port2 when main2_enabled and tun_slot == 2 else port)."""
    s = systun_settings()
    return _st_port2(s) if _st_tun_slot(s) == 2 else int(s["port"])


def _systun_mode_info(data: dict, nodes: list, s: dict, slot: int = 1) -> dict:
    """Read-only mode availability / active entry-exit summary for Main Node slot 1 or 2."""
    fn = getattr(cm, "system_tun_mode_info", None)
    if callable(fn):
        try:
            info = fn(data, nodes, s, slot=slot)
            if isinstance(info, dict):
                return info
        except Exception:                            # noqa: BLE001
            pass
    mode = _norm_systun_mode(s.get("mode2" if slot == 2 else "mode"))
    vless_count = sum(1 for n in nodes if isinstance(n, dict) and n.get("proto") == "vless")
    awg_count = sum(1 for n in nodes if isinstance(n, dict) and n.get("proto") == "amneziawg")
    return {
        "mode": mode,
        "vless_count": vless_count,
        "awg_count": awg_count,
        "modes": {
            "manual": {"ready": True, "degraded": False, "note": ""},
            "dual_awg": {
                "ready": awg_count >= 1,
                "degraded": 1 <= awg_count < 2,
                "note": "" if awg_count >= 2 else (
                    f"узлов AWG: {awg_count} из 2" if awg_count >= 1 else "нужен минимум 1 узел AWG"
                ),
            },
            "triple_vless_plus_awg": {
                "ready": vless_count >= 1 or awg_count >= 1,
                "degraded": (vless_count >= 1 or awg_count >= 1) and (vless_count < 3 or awg_count < 1),
                "note": (
                    "" if (vless_count >= 3 and awg_count >= 1)
                    else (
                        "нужен минимум 1 узел VLESS или AWG" if (vless_count < 1 and awg_count < 1)
                        else (
                            f"нет AWG (VLESS: {min(3, vless_count)} из 3)" if awg_count < 1
                            else f"VLESS: {min(3, vless_count)} из 3, AWG: {min(1, awg_count)} из 1"
                        )
                    )
                ),
            },
            "triple_vless_awg": {
                "ready": vless_count >= 1 and awg_count >= 1,
                "degraded": 0 < vless_count < 3 and awg_count >= 1,
                "note": "" if (vless_count >= 3 and awg_count >= 1) else (
                    f"входов: {vless_count} из 3" if (vless_count >= 1 and awg_count >= 1) else "нужны узлы VLESS и AWG"
                ),
            },
            "triple_awg_awg": {
                "ready": awg_count >= 2,
                "degraded": 2 <= awg_count < 4,
                "note": "" if awg_count >= 4 else (
                    f"входов: {max(0, awg_count - 1)} из 3" if awg_count >= 2 else "нужно минимум 2 узла AWG"
                ),
            },
            "dual_awg_dual_awg": {
                "ready": awg_count >= 2,
                "degraded": 2 <= awg_count < 4,
                "note": "" if awg_count >= 4 else (
                    f"узлов AWG: {awg_count} из 4" if awg_count >= 2 else "нужно минимум 2 узла AWG"
                ),
            },
        },
        "entries": [],
        "exits": [],
        "warning": "",
    }


def systun_json(data: dict, nodes: list, apps: dict, raw_ids: Optional[Any] = None) -> dict:
    """GET /api/state "system_tun": the settings + main node chains (slot 1 & slot 2) + active role chain ids."""
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    s = systun_settings()
    c = systun_chain(data, raw_ids, slot=1)
    c2 = systun_chain(data, raw_ids, slot=2)
    cur = None
    if c and c.get("hops"):
        h = c["hops"][0]
        cur = {"sid": str(h.get("ref") or ""), "name": cm.hop_title(h, nodes, apps)}
    cur2 = None
    if c2 and c2.get("hops"):
        h2 = c2["hops"][0]
        cur2 = {"sid": str(h2.get("ref") or ""), "name": cm.hop_title(h2, nodes, apps)}
    tun_c = tun_main_chain(data, raw_ids)
    chains_c = chains_main_chain(data, raw_ids)
    return {**s,
            "chain": c["id"] if c else None,
            "current": cur,
            "state": rt_of(c)["state"] if c else None,
            "chain2": c2["id"] if c2 else None,
            "current2": cur2,
            "state2": rt_of(c2)["state"] if c2 else None,
            "tun_chain": tun_c["id"] if tun_c else None,
            "chains_chain": chains_c["id"] if chains_c else None,
            "mode_info": _systun_mode_info(data, nodes, s, slot=1),
            "mode_info2": _systun_mode_info(data, nodes, s, slot=2),
            "admin": True,
            "direct": systun_direct(data, raw_ids),
            "direct_set": direct_set_json(data, nodes),
            "direct_candidates": direct_candidates_json(data, nodes),
            "port_min": SYSTUN_PORT_MIN, "port_max": SYSTUN_PORT_MAX}


def _hostport(value: Any) -> int:
    try:
        return int(str(value or "").rsplit(":", 1)[1])
    except (IndexError, ValueError):
        return 0


def systun_port_problem(port: int, data: dict, nodes: list, own: str = "", current: Optional[int] = None) -> Optional[str]:
    """Why `port` cannot be the service socket of the main node (it and its HTTP port + 10000): the Telegram proxy,
    System / Work Proxy, a node (SOCKS / HTTP), a chain front / bridge / unit port (not the main node itself). Live:
    settings_manager.system_tun_port_problem of the core (+ the port is free now); sandbox - the same rules here.
    None - free."""
    sm = sys.modules.get("settings_manager")
    fn = getattr(sm, "system_tun_port_problem", None) if live() else None
    if callable(fn):
        def is_free(q: int) -> bool:
            import socket
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as so:
                    so.bind(("127.0.0.1", q))
                return True
            except OSError:
                return False
        try:
            return fn(port, node_ports=[int(n.get("port") or 0) for n in nodes if n.get("port")],
                      is_free=is_free, current=current) or None
        except TypeError:
            pass                                   # an older signature: the rules below
    pair = {port, cm.http_port(port)}
    try:
        tg = int(B.get("telegram_proxy_port", DEFAULT_TG_PORT) or DEFAULT_TG_PORT)
    except (TypeError, ValueError):
        tg = DEFAULT_TG_PORT
    if tg in pair:
        return f"Порт {tg} занят Telegram-прокси"
    for key, title in (("system_proxy", "System Proxy"), ("work_proxy", "Work Proxy")):
        sp = _hostport(B.get(key, ""))
        if sp and sp in pair:
            return f"Порт {sp} занят {title}"
    for n in nodes:
        np = int(n.get("port") or 0)
        if np and pair & {np, cm.http_port(np)}:
            return f"Порт {port} занят узлом «{n.get('name') or n.get('sid')}» (:{np})"
    for c in data.get("chains") or []:
        if c.get("id") == own:
            continue
        name = c.get("name") or c.get("id")
        cp = int(c.get("port") or 0)
        if cp and pair & {cp, cm.http_port(cp)}:
            return f"Порт {port} занят цепочкой «{name}»"
        if int(c.get("bridge_port") or 0) in pair:
            return f"Порт {port} занят мостом цепочки «{name}»"
        for u in chains_failover.units(c) if chains_failover.has_subs(c) else []:
            up = int(u.get("port") or 0)
            if (up and pair & {up, cm.http_port(up)}) or int(u.get("bridge_port") or 0) in pair:
                return f"Порт {port} занят сабцепочкой цепочки «{name}»"
    return None


def chain_bypass(chain: Optional[dict]) -> bool:
    """"Напрямую, мимо TUN" of a chain (addendum 16.11.2026): chains_model.tun_bypass; main nodes - always."""
    if is_systun(chain):
        return True
    fn = getattr(cm, "tun_bypass", None)
    if callable(fn):
        return bool(fn(chain, parallel_default()))
    return bool((chain or {}).get("tun_bypass") is True or chain_parallel(chain))


def _bypass_nodes() -> list[dict]:
    """Nodes with instances.json "tun_bypass": live - instances.json (read only); sandbox - the demo nodes of the
    main window sandbox (main_ui: the Overview / Proxies menus switch the flag there)."""
    if live():
        return [n for n in nodes_of_instances(B.instances) if n.get("tun_bypass")]
    try:
        from main_ui import ctx as mctx
        h = mctx.host()
        st = getattr(h, "state", None)
        if isinstance(st, dict):
            with h.lock:
                return [{"sid": n.get("sid"), "name": n.get("name") or n.get("sid"), "port": n.get("port"),
                         "host": n.get("host") or ""} for n in st.get("nodes") or [] if n.get("tun_bypass")]
    except Exception:
        pass
    return []


def _runtime_direct() -> dict:
    """runtime/system_tun.json of the core (live only): {(kind, id): entry} of "direct" - for the IPs."""
    if not live():
        return {}
    raw = _read_json(PROJECT / "runtime" / "system_tun.json", {})
    out = {}
    for d in (raw.get("direct") if isinstance(raw, dict) else None) or []:
        if isinstance(d, dict):
            out[(str(d.get("kind") or ""), str(d.get("id") or ""))] = d
    return out


def systun_direct(data: dict, raw_ids: Optional[Any] = None) -> list[dict]:
    """"Идут напрямую (белый список)": the main node(s), chains and nodes with "tun_bypass", their local sockets (+ IPs
    from runtime/system_tun.json when the core wrote it)."""
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    rt = _runtime_direct()
    s = systun_settings()
    out: list[dict] = []

    def add(kind: str, id_: str, name: str, socket_: Any) -> None:
        r = rt.get((kind, id_)) or {}
        out.append({"kind": kind, "id": id_, "name": name, "socket": int(socket_ or 0) or None,
                    "host": r.get("host") or None, "ips": [str(x) for x in r.get("ips") or []]})
    main1 = systun_chain(data, raw_ids, slot=1)
    if main1:
        add("main", main1["id"], main1.get("name") or main1["id"], s["port"])
    main2 = systun_chain(data, raw_ids, slot=2)
    if main2 and _st_main2(s):
        add("main", main2["id"], main2.get("name") or main2["id"], _st_port2(s))
    for c in data.get("chains") or []:
        if c is not main1 and c is not main2 and chain_bypass(c):
            add("chain", c["id"], c.get("name") or c["id"], c.get("port"))
    for n in _bypass_nodes():
        add("node", str(n.get("sid") or ""), str(n.get("name") or n.get("sid") or ""), n.get("port"))
    return out


# ── "через главный узел": the main node as the first link of a chain's topology (17.11.2026) ──
# Routing (vless2socks/system_tun.py build_config + gui.VlessApp._system_tun_tick / _system_tun_rebind,
# vless2socks/xray/config_builder.system_tun_mode): while the System TUN is up, ALL IPv4 of the PC goes into the
# adapter v2s-system -> MATCH -> SOCKS of the main node, except the LAN ranges and sockets bound to the physical IP.
# A chain's own xray (runtime/mods/chains/*) talks to 127.0.0.1 only (hop1 = socks to the node's local port, hops
# 2..N dialled through it, vless2socks/chain_runtime.build_chain_config) - the traffic leaves the PC from the
# process of the hop 1 NODE. That node goes past the TUN (bin/xray-direct.exe + sendThrough = the physical IP) when
# it is in chains_model.tun_direct_plan or has its own instances.json "tun_bypass" or an explicit sendThrough; an
# AmneziaWG node - when settings "awg_bind_interface" binds it to the physical interface. The plan (rule of
# 17.11.2026, decision of the user: every chain - also an On-Bridge chain whose bridge is in "Главный узел - прямые" -
# goes THROUGH the main node by default): the main node's CURRENT hop 1, the bridges of its failover units and its
# socket hops 2..N (system_tun_current_sids - always); its auto-pick candidates only while no other chain holds them
# as its entry (tun_held_sids; the main node never picks a held one - bridge_taken); the current hops / bridges of a
# chain "↗ мимо TUN" (its candidates - not). Every other node (sendThrough "none") dials its server through the TUN =
# through the main node. A hop 1 node riding another chain (NODE chain_bridge) - that chain's hop 1 decides
# (recursively). The main node off / not up / the adapter stopped - via_main None for every chain.
SYSTUN_STATUS_FILE = PROJECT / "runtime" / "system-tun" / "status.json"
#: the thresholds of vless2socks.app_tun HEARTBEAT_STALE / STARTING_STALE (not imported: no logging side effects here)
SYSTUN_HEARTBEAT_STALE, SYSTUN_STARTING_STALE = 6.0, 15.0
_AWG_BIND_OFF = ("", "off", "none", "0", "false")


def systun_tun_state() -> str:
    """The adapter v2s-system now: "running" | "starting" | "stopped". Live - runtime/system-tun/status.json of the TUN
    helper (heartbeat ~1 s; a stale one = stopped, as SystemTunManager.status); sandbox - "running" (no TUN there)."""
    if not live():
        return "running"
    st = _read_json(SYSTUN_STATUS_FILE, {})
    st = st if isinstance(st, dict) else {}
    state = str(st.get("state") or "stopped")
    try:
        age = time.time() - float(st.get("ts") or 0) / 1000
    except (TypeError, ValueError):
        age = 1e9
    if state == "running" and age > SYSTUN_HEARTBEAT_STALE:
        return "stopped"
    if state == "starting" and age > SYSTUN_STARTING_STALE:
        return "stopped"
    return state if state in ("running", "starting") else "stopped"


def _explicit_send(cfg: dict) -> bool:
    """config_builder.explicit_send_through: the node has its own sendThrough ("" / "auto" - none)."""
    val = str(cfg.get("sendThrough") or cfg.get("send_through") or "").strip()
    return bool(val) and val.lower() != "auto"


def _instances_flags() -> tuple[set, set]:
    """({sid with instances.json "tun_bypass"}, {sid with an explicit sendThrough}) - live: instances.json (read only)."""
    raw = _read_json(B.instances, [])
    items = raw if isinstance(raw, list) else next((v for v in raw.values() if isinstance(v, list)), []) \
        if isinstance(raw, dict) else []
    flags, explicit = set(), set()
    for cfg in items:
        if not isinstance(cfg, dict) or not cfg.get("sid"):
            continue
        if cfg.get("tun_bypass") is True:
            flags.add(str(cfg["sid"]))
        if _explicit_send(cfg):
            explicit.add(str(cfg["sid"]))
    return flags, explicit


def systun_via_ctx(data: dict, nodes: list, apps: dict, raw_ids: Optional[Any] = None) -> Optional[dict]:
    """What every chain of one request needs to tell whether it goes through the main node; None - nothing goes through
    it now: the option is off, the main node is not made / cannot come up (chains_model.system_tun_problem - the host
    then keeps every node bound as with the option off), or the adapter v2s-system is down (stopped)."""
    s = systun_settings()
    if not s.get("enabled"):
        return None
    if raw_ids is None:
        raw_ids = _systun_raw_ids()
    c_slot = _st_chains_slot(s)
    main = chains_main_chain(data, raw_ids)
    if main is None:
        return None
    eff_slot = main_slot(main, raw_ids) or 1
    problem = getattr(cm, "system_tun_problem", None)
    if callable(problem):
        if _accepts(problem, "slot"):
            if problem(data, nodes, slot=eff_slot):
                return None
        elif eff_slot == 1:
            if problem(data, nodes):
                return None
        elif not main.get("hops"):
            return None
    tun = systun_tun_state()
    if tun == "stopped":
        return None
    flags = {str(n.get("sid") or "") for n in nodes if n.get("tun_bypass")}
    flags |= {str(n.get("sid") or "") for n in _bypass_nodes()}
    explicit: set = set()
    if live():
        f2, explicit = _instances_flags()
        flags |= f2
    flags.discard("")
    plan_fn = getattr(cm, "tun_direct_plan", None)
    direct = set(plan_fn(data, nodes, sorted(flags))) if callable(plan_fn) else set()
    if _st_main2(s):
        c2 = systun_chain(data, raw_ids, slot=2)
        if c2 and c2.get("hops"):
            r2 = str(c2["hops"][0].get("ref") or "")
            if r2:
                direct.add(r2)
    awg = str(B.get("awg_bind_interface", "") or "").strip().lower() not in _AWG_BIND_OFF
    rt = rt_of(main)
    h = (main.get("hops") or [{}])[0]
    cur_sid = str(h.get("ref") or "")
    port = _st_port2(s) if (c_slot == 2 and eff_slot == 2) else int(s["port"])
    return {"main": main, "direct": direct | flags | explicit, "awg_bound": awg, "nodes": nodes, "apps": apps,
            "data": data, "tun": tun,
            "info": {"chain": main["id"], "name": main.get("name") or main["id"], "port": port,
                     "state": rt["state"], "exit_ip": rt.get("exit_ip"), "exit_country": rt.get("exit_country"),
                     "ping_ms": rt.get("ping_ms"), "error": rt.get("error"), "tun": tun,
                     "current": {"sid": cur_sid, "name": cm.hop_title(h, nodes, apps)} if cur_sid else None}}


def _entry_sids(chain: dict, apps: dict) -> list[str]:
    """The proxies whose node is the entry of `chain` (dials out of the PC): hop 1 (a group hop - its proxies); with
    failover sub-chains - the bridge of the active unit when the runtime knows it."""
    hops = chain.get("hops") or []
    if not hops or not isinstance(hops[0], dict):
        return []
    if chains_failover.has_subs(chain):
        units = rt_of(chain).get("units") or {}
        for u in chains_failover.units(chain):
            if (units.get(u["id"]) or {}).get("active") and u.get("ref"):
                return [str(u["ref"])]
    h = hops[0]
    if is_carrier_hop(h):
        return []
    if h.get("kind") == "group":
        sub = cm._group_sub(apps, str(h.get("ref") or ""))[2] if hasattr(cm, "_group_sub") else None
        return [str(x) for x in (sub or {}).get("proxies") or [] if x]
    return [str(h.get("ref") or "")] if h.get("ref") else []


def systun_via(chain: dict, vctx: Optional[dict], raw_ids: Optional[set] = None, _seen: Optional[set] = None
               ) -> Optional[dict]:
    """Chain "via_main": the main node is the first link of this chain's traffic (the entry node dials its server
    through the system TUN) -> {chain, name, port, state, exit_ip, exit_country, ping_ms, error, tun, current, entry:
    {sid, name}, through: chain id | None (the entry node rides that chain)}; None - the chain goes past it (see the
    block comment above) or the main node is not up as a TUN. The main node itself - always None."""
    if vctx is None or not chain or is_systun(chain, raw_ids) or chain.get("id") == vctx["main"].get("id"):
        return None
    seen = set(_seen or ())
    if chain.get("id") in seen:
        return None                               # a loop of chains riding each other: unknown - not shown
    seen.add(chain.get("id"))
    if is_bridgeless(chain):
        ref0 = str((chain.get("hops") or [{}])[0].get("ref") or "")
        if ref0 == MAIN_PARALLEL_ID:
            return None
        slot = slot_of_id(ref0)
        if slot:
            rc = reserve_chain_of(vctx["data"], slot)
            sub = systun_via(rc, vctx, raw_ids, seen) if rc is not None else None
            return {**sub, "through": rc["id"]} if sub else None
        return None
    nodes, apps, data = vctx["nodes"], vctx["apps"], vctx["data"]
    sids = _entry_sids(chain, apps)
    for sid in sids[:1]:                          # a group hop: its first proxy (as chains_model.nested_of)
        node = cm._node(nodes, sid) or {}
        cb = cm.chain_bridge_of(node) if hasattr(cm, "chain_bridge_of") else None
        if cb and cb.get("chain") != chain.get("id"):
            other = cm.find(data, str(cb["chain"]))
            if other is not None and other.get("id") == vctx["main"].get("id"):
                return {**vctx["info"], "entry": {"sid": sid, "name": str(node.get("name") or sid)},
                        "through": None}
            sub = systun_via(other, vctx, raw_ids, seen) if other is not None else None
            return {**sub, "through": other["id"]} if sub else None
        if sid in vctx["direct"]:
            return None                           # xray-direct.exe + the physical IP: past the TUN
        if str(node.get("proto") or "") == "amneziawg" and vctx["awg_bound"]:
            return None                           # mihomo bound to the physical interface (awg_bind_interface)
        return {**vctx["info"], "entry": {"sid": sid, "name": str(node.get("name") or sid)}, "through": None}
    return None


# ── the direct set of the main node "Главный узел - прямые" (build/system_tun_direct_api.md) ──
#: hop 1 of the main node is auto-picked BY DEFAULT (no sets chosen; a set the user chose for hop 1 is kept,
#: 17.11.2026) from the service favorites set "service": "system_tun_direct": the
#: proxies a probe found working directly ("auto") + the ones added by hand ("manual", a probe never removes them).
NO_DIRECT = str(getattr(cm, "NO_DIRECT", "нет узлов, работающих напрямую"))
DIRECT_OLD_CORE = "ядро vless2socks не знает набор прямых главного узла"
DIRECT_HOST_DOWN = "vless2socks не запущен - набор прямых меняется и проверяется только при работающей программе"
DIRECT_HOST_OLD = "запущенный vless2socks не знает набор прямых главного узла - нужен перезапуск vless2socks"
DIRECT_NOT_MEMBER = "узла нет в наборе прямых"
SB_PROBE_S = float(os.environ.get("PROTO_PROBE_S") or 2.5)      # sandbox: how long the imitated probe "runs"
_SB_PROBE: dict[str, Any] = {"until": 0.0, "at": None, "results": {}}
_LIVE_PROBE: dict[str, Any] = {"since": 0.0, "at": None}        # a refresh we asked the host for, until its result
LIVE_PROBE_MAX_S = 180.0


def _iso(at: Any) -> Optional[str]:
    """Epoch seconds -> ISO 8601 with the local offset; None - no time."""
    if not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
        return None
    try:
        from datetime import datetime
        return datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def _servers(nodes: list) -> dict:
    """{sid: (host, port)} of the proxy servers (no secrets). Live - from the links of instances.json (read only);
    sandbox - the host of the node list, port 443."""
    out: dict[str, tuple] = {}
    if live():
        raw = _read_json(B.instances, [])
        items = raw if isinstance(raw, list) else next((v for v in raw.values() if isinstance(v, list)), []) \
            if isinstance(raw, dict) else []
        for c in items:
            if not isinstance(c, dict) or not c.get("sid"):
                continue
            try:
                u = urlsplit(str(c.get("url") or ""))
                out[str(c["sid"])] = (u.hostname or "", u.port or 0)
            except ValueError:
                continue
        return out
    for n in nodes:
        out[str(n.get("sid") or "")] = (str(n.get("host") or ""), 443 if n.get("host") else 0)
    return out


def _probe_state() -> tuple[bool, dict]:
    """(a probe runs now, the last probe {"at", "results": {sid: {"ok", "ms", "error", "at"}}, "error"}). Live -
    runtime/system_tun_direct.json of the core (read only) + the request flag / the refresh we asked for."""
    if not live():
        return bool(_SB_PROBE["until"]), {"at": _SB_PROBE["at"], "results": _SB_PROBE["results"]}
    st = _read_json(PROJECT / "runtime" / "system_tun_direct.json", {})
    st = st if isinstance(st, dict) else {}
    probing = (PROJECT / "runtime" / "system_tun_direct.request").exists()
    if _LIVE_PROBE["since"]:
        if st.get("at") != _LIVE_PROBE["at"] or time.time() - _LIVE_PROBE["since"] > LIVE_PROBE_MAX_S:
            _LIVE_PROBE.update(since=0.0, at=None)
        else:
            probing = True
    return probing, st


def direct_set_json(data: dict, nodes: list) -> dict:
    """SYSTUN "direct_set": {nodes: [{sid, name, host, port, mode auto | manual, ok, ms, checked}], probing, checked,
    alive, warning, error} (the view of system_tun_direct.view of the core)."""
    probing, st = _probe_state()
    fn = getattr(cm, "direct_set_view", None)
    if not callable(fn):
        return {"nodes": [], "probing": probing, "checked": None, "alive": 0, "warning": "", "error": DIRECT_OLD_CORE}
    low = fn(data, nodes, _servers(nodes), st)
    rows = [{"sid": i["sid"], "name": i["name"], "host": i["host"], "port": i["port"], "mode": i["mode"],
             "ok": i["ok"], "ms": i["ms"], "checked": _iso(i["at"])} for i in low["items"]]
    return {"nodes": rows, "probing": probing, "checked": _iso(st.get("at")),
            "alive": sum(1 for r in rows if r["ok"] is True), "warning": low["warning"],
            "error": low["problem"] or str(st.get("error") or "")}


def direct_candidates_json(data: dict, nodes: list) -> list[dict]:
    """SYSTUN "direct_candidates": the VLESS proxies outside the set (to add by hand) [{sid, name, host, port}]."""
    cand, sids = getattr(cm, "direct_probe_candidates", None), getattr(cm, "direct_set_sids", None)
    if not callable(cand) or not callable(sids):
        return []
    members, servers = set(sids(data)), _servers(nodes)
    out = []
    for sid in cand(nodes):
        if sid in members:
            continue
        node = next((n for n in nodes if n.get("sid") == sid), {})
        hp = servers.get(sid) or ("", 0)
        out.append({"sid": sid, "name": str(node.get("name") or sid), "host": str(hp[0] or ""), "port": int(hp[1] or 0)})
    return out


def _sb_probe_results(nodes: list) -> dict:
    """Sandbox: an imitated direct probe of every VLESS proxy - stable per sid, about a quarter "does not answer",
    never all of them."""
    import zlib
    now = time.time()
    out = {}
    for sid in cm.direct_probe_candidates(nodes):
        h = zlib.crc32(sid.encode("utf-8"))
        ok = h % 4 != 0
        out[sid] = {"ok": ok, "ms": 60 + h % 240 if ok else None, "error": "" if ok else "не отвечает", "at": now}
    if out and not any(r["ok"] for r in out.values()):
        for sid, r in out.items():
            r.update(ok=True, ms=60 + zlib.crc32(sid.encode("utf-8")) % 240, error="")
    return out


def _sb_probe_apply(data: dict, nodes: list) -> None:
    """Sandbox: finish the imitated probe - the results go into the direct set (chains_model.apply_direct_probe)."""
    res = _sb_probe_results(nodes)
    _SB_PROBE.update(until=0.0, at=time.time(), results=res)
    cm.apply_direct_probe(data, {sid: r["ok"] for sid, r in res.items()}, nodes)


def _call_ensure_systun(ensure: Any, data: dict, nodes: list, *, port: int, enabled: bool,
                        slot: int = 1, mode: str = DEFAULT_SYSTUN_MODE,
                        entry_sets: Optional[list[str]] = None,
                        exit_sets: Optional[list[str]] = None) -> tuple[Optional[dict], bool]:
    """Call chains_model.ensure_system_tun_chain passing only supported keyword arguments."""
    kw: dict[str, Any] = {"port": port, "enabled": enabled}
    if _accepts(ensure, "slot"):
        kw["slot"] = slot
    if _accepts(ensure, "mode"):
        kw["mode"] = mode
    if _accepts(ensure, "entry_sets"):
        kw["entry_sets"] = list(entry_sets or [])
    if _accepts(ensure, "exit_sets"):
        kw["exit_sets"] = list(exit_sets or [])
    return ensure(data, nodes, **kw)


def _ensure_main2(data: dict, nodes: list, port2: int, enabled: bool, *,
                  mode: str = DEFAULT_SYSTUN_MODE, entry_sets: Optional[list[str]] = None,
                  exit_sets: Optional[list[str]] = None,
                  warnings: Optional[list[str]] = None) -> tuple[Optional[dict], bool]:
    """Ensure slot 2 Main Node chain ("Главный узел 2", service="system_tun_2") exists when enabled and keeps port2.
    Calls chains_model.ensure_system_tun_chain(..., slot=2) when supported, with a safe fallback when the model
    does not yet support slot=2 or the direct set is empty in sandbox."""
    raw_ids = _systun_raw_ids()
    ensure = getattr(cm, "ensure_system_tun_chain", None)
    c2: Optional[dict] = None
    changed = False
    if callable(ensure) and _accepts(ensure, "slot"):
        try:
            c2, changed = _call_ensure_systun(
                ensure, data, nodes, port=port2, enabled=enabled, slot=2,
                mode=mode, entry_sets=entry_sets, exit_sets=exit_sets,
            )
        except Exception as exc:                     # noqa: BLE001
            log.warning("_ensure_main2: ensure_system_tun_chain(slot=2) failed: %s", exc)
            if warnings is not None:
                warnings.append(f"Главный узел 2: ошибка подготовки цепочки ({exc})")
            c2, changed = None, False
    if c2 is None:
        c2 = systun_chain(data, raw_ids, slot=2)
    if c2 is None and enabled:
        c1 = systun_chain(data, raw_ids, slot=1)
        c1_ref = str(((c1 or {}).get("hops") or [{}])[0].get("ref") or "")
        used_entry = {str(((ch.get("hops") or [{}])[0]).get("ref") or "")
                      for ch in data.get("chains") or []
                      if isinstance(ch, dict) and not is_systun(ch, raw_ids)}
        used_entry.discard("")
        ref = ""
        ds_fn = getattr(cm, "direct_set_sids", None)
        members = list(ds_fn(data, nodes)) if callable(ds_fn) else []
        for pool_cands in (
            [x for x in members if x != c1_ref and x not in used_entry],
            [x for x in members if x not in used_entry],
            members,
        ):
            if pool_cands:
                running = [x for x in pool_cands if (cm._node(nodes, x) or {}).get("running")]
                ref = (running or pool_cands)[0]
                break
        if not ref:
            vless_sids = [str(n.get("sid") or "") for n in nodes
                          if isinstance(n, dict) and n.get("sid") and n.get("proto") == "vless"]
            all_sids = [str(n.get("sid") or "") for n in nodes if isinstance(n, dict) and n.get("sid")]
            for pool_cands in (
                [x for x in vless_sids if x != c1_ref and x not in used_entry],
                [x for x in vless_sids if x not in used_entry],
                vless_sids,
                [x for x in all_sids if x != c1_ref and x not in used_entry],
                all_sids,
            ):
                if pool_cands:
                    ref = pool_cands[0]
                    break
        if not ref and c1_ref:
            ref = c1_ref
        if ref:
            first = {"kind": "proxy", "ref": ref, "auto": True, "pool": [ref]}
            c2 = cm.new_chain(data, hops=[first], name=SYSTUN2_NAME, auto=True)
            c2.update(named=True, owner="", service=SYSTUN2_SERVICE, port=int(port2))
            chains = data.get("chains") or []
            if c2 in chains:
                chains.remove(c2)
                idx = 1 if (chains and main_slot(chains[0], raw_ids) == 1) else 0
                chains.insert(idx, c2)
            changed = True
    if c2 is not None:
        if c2.get("service") != SYSTUN2_SERVICE:
            c2["service"] = SYSTUN2_SERVICE
            changed = True
        if c2.get("port") != int(port2):
            c2["port"] = int(port2)
            changed = True
    return c2, changed


def _systun_ensure(data: dict, nodes: list, s: dict) -> tuple[Optional[dict], bool]:
    """chains_model.ensure_system_tun_chain: the chain of the main node (made when switched on and the direct set
    is not empty), hop 1 follows the set, the port - the setting. Sandbox: a chain made here starts stopped."""
    ensure = getattr(cm, "ensure_system_tun_chain", None)
    if not callable(ensure):
        return None, False
    had = systun_chain(data) is not None
    try:
        c, changed = _call_ensure_systun(
            ensure, data, nodes, port=s["port"], enabled=s["enabled"], slot=1,
            mode=s.get("mode", DEFAULT_SYSTUN_MODE),
            entry_sets=s.get("entry_sets"),
            exit_sets=s.get("exit_sets"),
        )
    except Exception:
        c, changed = None, False
    if c is not None and not had and not live():
        B.rt.set_down(c["id"])
    if _st_main2(s):
        _c2, ch2 = _ensure_main2(
            data, nodes, _st_port2(s), True,
            mode=s.get("mode2", DEFAULT_SYSTUN_MODE),
            entry_sets=s.get("entry_sets2"),
            exit_sets=s.get("exit_sets2"),
        )
        changed = changed or ch2
    return c, changed


def _sb_probe_tick() -> None:
    """Sandbox: the imitated probe ended -> its result is applied (as the host does in its Tk thread)."""
    if live() or not _SB_PROBE["until"] or time.time() < _SB_PROBE["until"]:
        return
    ctx = Ctx()
    _sb_probe_apply(ctx.data, ctx.nodes)
    _systun_ensure(ctx.data, ctx.nodes, systun_settings())
    ctx.save()


def _direct_host(op: str, **args) -> dict:
    """Live: an op of host_web/settings.py (settings.system_tun_*) through the host IPC -> its reply."""
    from main_ui import ctx as mctx
    try:
        d = mctx.host().call(op, args)
    except mctx.HostError as e:
        if e.code == "host_down":
            raise HTTPException(503, DIRECT_HOST_DOWN)
        if e.code == "unknown_op":
            raise HTTPException(501, DIRECT_HOST_OLD)
        raise HTTPException(404 if e.code == "not_found" else 400, e.text or "ошибка")
    return d if isinstance(d, dict) else {}


def _direct_reply(d: Optional[dict] = None, probing: bool = False) -> dict:
    """{"direct_set", "direct_candidates"}: the reply of the host op as it is (when it has the contract view), else
    the view computed here from the settings."""
    ctx = Ctx()
    ds = (d or {}).get("direct_set")
    if not (isinstance(ds, dict) and isinstance(ds.get("nodes"), list)):
        ds = direct_set_json(ctx.data, ctx.nodes)
    cands = (d or {}).get("candidates")
    if isinstance(cands, list):
        cands = [{"sid": str(c.get("sid") or ""), "name": str(c.get("name") or c.get("sid") or ""),
                  "host": str(c.get("host") or ""), "port": int(c.get("port") or 0)}
                 for c in cands if isinstance(c, dict)]
    else:
        cands = direct_candidates_json(ctx.data, ctx.nodes)
    if probing:
        ds = dict(ds, probing=True)
    return {"direct_set": ds, "direct_candidates": cands}


# ── helpers ──
class Ctx:
    """One request: data / nodes / apps loaded fresh; `base` - the snapshot for the 3-way merge of save()."""

    def __init__(self, unit: str = "") -> None:
        self.data, self.nodes, self.apps = load_data(), load_nodes(), load_apps()
        self.base = copy.deepcopy(self.data)
        # `?unit=<uid>` of the hop endpoints (17.11.2026): hop 1 of failover sub-chain `uid` is edited - its copy of
        # the chain (chains_failover.unit_chain) stands in the data while the request runs, save() writes hop 1 of
        # the copy back (set_unit_hop). "" / the main unit - the chain itself.
        self.unit = str(unit or "")
        self._unit_at: Optional[tuple] = None         # (index in data["chains"], the real chain) while swapped in
        self._unit_done = False                       # written back: the chain itself from now on

    def chain(self, cid: str) -> dict:
        c = cm.find(self.data, cid)
        if c is None:
            raise HTTPException(404, f"нет цепочки {cid}")
        if self.unit and self._unit_at is None and not self._unit_done:
            u = chains_failover.unit_of(c, self.unit)
            if u is None:
                raise HTTPException(404, f"нет единицы {self.unit}")
            if not u["main"]:
                k = next(i for i, x in enumerate(self.data["chains"]) if x is c)
                probe = chains_failover.unit_chain(c, self.unit)
                self.data["chains"][k] = probe
                self._unit_at = (k, c)
                return probe
        return c

    def hop_at(self, cid: str, index: int) -> tuple[dict, dict]:
        c = self.chain(cid)
        if not 0 <= index < len(c.get("hops") or []):
            raise HTTPException(404, f"нет звена {index}")
        if self._unit_at is not None and index != 0:
            raise conflict(UNIT_SHARED_HOPS)
        return c, c["hops"][index]

    def _unit_back(self) -> None:
        """The sub-chain copy out of the data: its hop 1 -> hop 1 of the unit (chains_failover.set_unit_hop)."""
        if self._unit_at is None:
            return
        k, real = self._unit_at
        probe = self.data["chains"][k]
        self.data["chains"][k] = real
        self._unit_at, self._unit_done = None, True
        try:
            chains_failover.set_unit_hop(real, self.unit, copy.deepcopy(probe["hops"][0]))
        except (ValueError, KeyError, IndexError) as e:
            raise conflict(f"звено 1 сабцепочки: {str(e).strip(chr(39))}")

    def save(self) -> None:
        """What ChainsConsole.commit does: refresh (auto names, node mode) + store (live: merged over what is stored
        now, prefer="theirs") + REFRESH to the mod / host / mod apps."""
        self._unit_back()
        m2_keep: dict[str, int] = {}
        if not hasattr(cm, "SERVICE_SYSTEM_TUN_2"):
            for c in self.data.get("chains") or []:
                if isinstance(c, dict) and c.get("service") == SYSTUN2_SERVICE and c.get("id"):
                    m2_keep[str(c["id"])] = int(c.get("port") or _st_port2(systun_settings()))
        if self.nodes:
            cm.refresh(self.data, self.nodes, self.apps)
        if live():
            self.data = cm.save_merged(self.base, self.data, prefer="theirs", get=B.get, set_=B.set_)
            self.base = copy.deepcopy(self.data)
        else:
            self.data = cm.save(self.data, B.set_)
        if m2_keep:
            restored = False
            for c in self.data.get("chains") or []:
                cid = str(c.get("id") or "")
                if cid in m2_keep:
                    if c.get("service") != SYSTUN2_SERVICE or c.get("port") != m2_keep[cid]:
                        c["service"] = SYSTUN2_SERVICE
                        c["port"] = m2_keep[cid]
                        c.pop("tun_bypass", None)
                        c.pop("parallel_main", None)
                        restored = True
            if restored:
                B.set_(cm.SETTINGS_KEY, self.data)
                if live():
                    self.base = copy.deepcopy(self.data)
        if live():
            after_write()

    def save_apps(self) -> None:
        self.apps = apps_model.save(self.apps, B.set_)
        after_write()

    def out(self, cid: str) -> dict:
        if self.unit:                                  # a unit-scoped request answers with the unit's view
            real = self._unit_at[1] if self._unit_at is not None else cm.find(self.data, cid)
            if real is None:
                raise HTTPException(404, f"нет цепочки {cid}")
            return unit_view_json(real, self.unit, self.data, self.nodes, self.apps)
        return chain_json(self.chain(cid), self.data, self.nodes, self.apps)


def conflict(why: Any) -> HTTPException:
    return HTTPException(409, str(why) or "нельзя")


UNIT_SHARED_HOPS = "звенья 2..N общие для всех единиц: они меняются у основной"


def unit_view_json(chain: dict, uid: str, data: dict, nodes: list, apps: dict) -> dict:
    """The chain as failover unit `uid` sees it (GET /api/chains/{cid}/units/{uid}, 17.11.2026): chain_json of
    chains_failover.unit_chain (hop 1 - the unit's own hop 1, hops 2..N shared) + "unit" (its id) + "units" of the
    chain (the units panel stays). 404 - no such unit."""
    u = chains_failover.unit_of(chain, uid)
    if u is None:
        raise HTTPException(404, f"нет единицы {uid}")
    full = chain_json(chain, data, nodes, apps)
    if u["main"]:
        return dict(full, unit=uid)
    view = chain_json(chains_failover.unit_chain(chain, uid), data, nodes, apps)
    return dict(view, unit=uid, units=full["units"], standard=full["standard"])


def _hop_body(body: dict) -> dict:
    try:
        return cm.hop(str(body.get("kind") or "proxy"), str(body.get("ref") or ""))
    except ValueError as e:
        raise HTTPException(422, str(e))


def _check_place(ctx: Ctx, hops: list, index: int, hop_: dict, mode: str, cid: str) -> None:
    base = list(hops) if mode == "replace" else hops[:index] + [{"kind": "proxy", "ref": "<new hop>"}] + hops[index:]
    why = cm.hop_problem(base, index, hop_, ctx.nodes, ctx.apps, chain_id=cid)
    if why:
        raise conflict(why)


def _need_mod() -> None:
    if live() and not B.rt.mod_up and not (B.mod and B.mod.ping()):
        raise HTTPException(503, "служба Цепочек не запущена")


# ── app ──
app = FastAPI(title="Цепочки — прототип API", version="0.2")


@app.exception_handler(KeyError)
async def _key_error(_req: Request, e: KeyError):
    return JSONResponse({"detail": f"не найдено: {e}"}, status_code=404)


@app.exception_handler(ModError)
async def _mod_error(_req: Request, e: ModError):
    return JSONResponse({"detail": f"служба Цепочек не ответила: {e}"}, status_code=503)


@app.get("/api/state")
def get_state():
    B.rt.ensure_fresh()
    with _lock:
        _sb_probe_tick()
        ctx = Ctx()
        ids = _systun_raw_ids()
        on = parallel_nodes()
        # the reserve node (18.11.2026): made at the first sight while "Резервный узел" is on (the old pool migrates)
        rc = reserve_chain_of(ctx.data)
        if rc is None and on:
            rc = ensure_reserve(ctx)
        # "Резервный узел 2" (RESERVE2_DONOR_CONTRACT.md 1.2): made the same way while its final switch is on
        on2 = slot_on(2)
        rc2 = reserve_chain_of(ctx.data, 2)
        if rc2 is None and on2:
            rc2 = ensure_reserve(ctx, slot=2)
        # Main 1 always first, then Main 2 (hidden when main2_enabled is False), then Reserve 1, then Reserve 2
        # (each reserve hidden while its switch is off), then all other chains
        m2_on = _st_main2(systun_settings())
        mslots = {c["id"]: main_slot(c, ids) for c in ctx.data["chains"]}
        slots = {c["id"]: reserve_slot(c) for c in ctx.data["chains"]}

        def _chain_visible(c: dict) -> bool:
            cid = c["id"]
            if mslots[cid] == 2 and not m2_on:
                return False
            if slots[cid] and not slot_on(slots[cid]):
                return False
            return True

        def _chain_order(c: dict) -> int:
            cid = c["id"]
            if mslots[cid] == 1:
                return 0
            if mslots[cid] == 2:
                return 1
            if slots[cid] == 1:
                return 2
            if slots[cid] == 2:
                return 3
            return 4

        chains = sorted((c for c in ctx.data["chains"] if _chain_visible(c)), key=_chain_order)
        try:
            via = systun_via_ctx(ctx.data, ctx.nodes, ctx.apps, ids)
        except Exception:                        # noqa: BLE001
            via = None
        try:
            bctx = through_main_blockers_ctx(ctx.data, ctx.nodes, ctx.apps, ids)
        except Exception:                        # noqa: BLE001
            bctx = None
        rsv = reserve_infos(ctx.data)
        lent = lent_map(ctx.data, ctx.nodes)
        return {"chains": [chain_json(c, ctx.data, ctx.nodes, ctx.apps, systun_ids=ids, via_ctx=via, rsv=rsv,
                                      lent=lent, blocker_ctx=bctx)
                           for c in chains],
                # the service chain "Резервный узел" (RESERVE_CHAIN_CONTRACT.md): its id while it is on, else null
                "reserve_chain": rc["id"] if rc is not None and on else None,
                # "Резервный узел 2": its id while its final switch is on, else null; "reserve2" - the stored switches
                "reserve_chain2": rc2["id"] if rc2 is not None and on2 else None,
                "reserve2": reserve2_settings(),
                # ⚙ "Донор прокси вне очереди" (settings "donor_nodes", no key - on)
                "donor_nodes": donor_nodes(),
                # ⚙ "Общие VLESS-прокси Главного и Резервного узла" (settings "main_reserve_shared_vless", no key - on)
                "main_reserve_shared_vless": main_reserve_shared_vless(),
                # ⚙ System TUN: разрешить адаптеры мобильного модема (settings "tun_allow_tethering_adapters", no key - off)
                "tun_allow_tethering_adapters": tun_tethering_enabled(),
                "nodes": [node_json(n) for n in ctx.nodes], "sets": sets_json(ctx.data, ctx.nodes),
                "failover_sets": cm.failover_sets(ctx.data), "meta": meta_json(),
                "parallel_main_default": parallel_default(),
                # ⚙ "Резервный узел" (settings "parallel_nodes"): off - no "＋" of a reserve node, nothing runs
                "parallel_nodes": parallel_nodes(),
                # the card "Резервный узел" (18.11.2026): the global pool (settings "reserve_pool")
                "reserve_pool": reserve_pool(),
                "reserve_modes": _reserve_modes_json(ctx.data, ctx.nodes),
                "system_tun": systun_json(ctx.data, ctx.nodes, ctx.apps, ids)}


@app.get("/api/mod")
def get_mod():
    B.rt.ensure_fresh()
    m = B.rt.meta()
    return {"up": bool(m["up"]), "version": m.get("version"), "host_up": host_up() if live() else None,
            "mode": B.mode}


# chains
@app.post("/api/chains")
def create_chain(body: dict = Body(default={})):
    with _lock:
        ctx = Ctx()
        hops = [_hop_body(h) for h in body.get("hops") or []]
        for i, h in enumerate(hops):
            _check_place(ctx, hops[:i], i, h, "insert", "")
        chain = cm.new_chain(ctx.data, hops=hops, name=str(body.get("name") or ""), nodes=ctx.nodes,
                             apps_data=ctx.apps)
        cid = chain["id"]
        if not live():
            B.rt.set_down(cid)
        ctx.save()
        return ctx.out(cid)


@app.delete("/api/chains/{cid}")
def delete_chain(cid: str):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if cm.is_service(c):
            raise conflict(cm.SERVICE_LOCKED)
        mslot = main_slot(c, _systun_raw_ids())
        if mslot == 1:
            raise conflict(getattr(cm, "SYSTEM_TUN_LOCKED", None) or SYSTUN_LOCKED)
        if mslot == 2:
            raise conflict(getattr(cm, "SYSTEM_TUN_2_LOCKED", None) or SYSTUN2_LOCKED)
        if is_reserve(c):
            raise conflict(reserve_text(reserve_slot(c) or 1, "locked"))
        if live():                                   # as the Tk window: the chain process goes down too
            try:                                     # (STOP before the save: the mod refuses an unknown chain)
                if B.rt.mod_up:
                    B.mod.stop(cid)
            except ModError:
                pass
        cm.remove_chain(ctx.data, cid)
        ctx.save()
        if not live():
            B.rt.m.pop(cid, None)
        return {"ok": True}


def _clear_sandbox_node_bypass(sids: list[str]) -> list[str]:
    """Sandbox: clear tun_bypass on mock nodes in sandbox_nodes.json (and main_ui sandbox host if loaded)."""
    if not sids:
        return []
    want = set(sids)
    cleared: list[str] = []
    raw = _read_json(NODES_FILE, [])
    if isinstance(raw, list):
        changed = False
        for n in raw:
            if isinstance(n, dict) and str(n.get("sid") or "") in want and n.get("tun_bypass"):
                n["tun_bypass"] = False
                cleared.append(str(n["sid"]))
                changed = True
        if changed:
            _write_json(NODES_FILE, raw)
    try:
        from main_ui import ctx as mctx
        h = mctx.host()
        st = getattr(h, "state", None)
        if isinstance(st, dict):
            with h.lock:
                for n in st.get("nodes") or []:
                    if isinstance(n, dict) and str(n.get("sid") or "") in want and n.get("tun_bypass"):
                        n["tun_bypass"] = False
                        if str(n["sid"]) not in cleared:
                            cleared.append(str(n["sid"]))
    except Exception:                            # noqa: BLE001
        pass
    return cleared


def _apply_parallel_main(data: dict, cid: str, val: Any, raw_ids: Optional[Any] = None) -> None:
    """Apply parallel_main via chains_model.set_parallel_main (or fallback); raises ValueError on refusal."""
    c_chk = cm.find(data, cid)
    if c_chk is not None and is_systun(c_chk, raw_ids):
        raise ValueError("«Главный ∥ мост» - не для главного узла")
    fn = getattr(cm, "set_parallel_main", None)
    if callable(fn):
        try:
            fn(data, cid, val, parallel_default())
        except TypeError:
            fn(data, cid, val)
        return
    if c_chk is None:
        raise KeyError(cid)
    if val is True:
        mrp = getattr(cm, "_main_reach_problem", None)
        if callable(mrp):
            why = mrp(data, c_chk)
            if why:
                raise ValueError(why)
    if val is None:
        c_chk.pop("parallel_main", None)
    else:
        c_chk["parallel_main"] = val


def _apply_through_main(data: dict, cid: str, on: bool, ensure_auto: bool = True,
                        raw_ids: Optional[Any] = None) -> None:
    """Apply through_main via chains_model.set_through_main (or fallback); raises ValueError on refusal."""
    c_chk = cm.find(data, cid)
    if c_chk is not None and is_systun(c_chk, raw_ids):
        raise ValueError("главный узел и так идёт напрямую")
    fn = getattr(cm, "set_through_main", None)
    if callable(fn):
        try:
            fn(data, cid, on, parallel_default(), ensure_auto=ensure_auto)
        except TypeError:
            fn(data, cid, on, parallel_default())
        return
    if c_chk is None:
        raise KeyError(cid)
    if on:
        mrp = getattr(cm, "_main_reach_problem", None)
        if callable(mrp):
            why = mrp(data, c_chk)
            if why:
                raise ValueError(why)
        if chain_parallel(c_chk):
            c_chk["parallel_main"] = False
        c_chk.pop("tun_bypass", None)
        if ensure_auto:
            c_chk["auto"] = True
    else:
        c_chk["tun_bypass"] = True


def _automate_main_mode(cid: str, ctx: "Ctx", c: dict, *, mode: str, was_systun: bool,
                        changed_flags: bool, actions: list[str], warnings: list[str]) -> None:
    """Post-save automation for PATCH {through_main: true} and {parallel_main: true}:
    live - clear entry node tun_bypass (through_main only), retry TUN adapter via host IPC settings.system_tun_retry,
    refresh/start/restart main & target chains via mod client (never 500 on host/mod errors -> warnings);
    sandbox - clear mock node tun_bypass (through_main only), bring main & target chains immediately up."""
    entry_sids = _entry_sids(c, ctx.apps)
    if live():
        clear_sids: list[str] = []
        if mode == "through_main" and entry_sids:
            inst_flags, _ = _instances_flags()
            clear_sids = [sid for sid in entry_sids if sid in inst_flags]
        tun_st = systun_tun_state()
        need_retry = (tun_st == "stopped") or bool(clear_sids) or (not was_systun) or (
            mode == "through_main" and changed_flags
        )
        if need_retry:
            try:
                from main_ui import ctx as mctx
                reply = mctx.host().call("settings.system_tun_retry", {
                    "enable": True,
                    "clear_node_bypass": clear_sids,
                    "force_tick": True,
                    "urgent_sids": entry_sids if mode == "through_main" else [],
                })
                if tun_st == "stopped" or not was_systun:
                    actions.append(f"перезапущен адаптер TUN ({systun_settings()['tun_name']})")
                if clear_sids or (isinstance(reply, dict) and reply.get("cleared_bypass")):
                    actions.append("снят «мимо TUN» с узла звена 1")
            except Exception as e:               # noqa: BLE001 - never 500 on host unreachable / old
                code = getattr(e, "code", "")
                if code == "host_down":
                    warnings.append("vless2socks не отвечает: перезапуск адаптера TUN не выполнен")
                elif code == "unknown_op":
                    warnings.append("запущенный vless2socks устарел: перезапустите vless2socks для перезапуска TUN")
                else:
                    warnings.append(f"не удалось перезапустить TUN: {getattr(e, 'text', None) or e}")
        mod = getattr(B.rt, "client", None) or B.mod
        if mod is not None:
            try:
                mod.refresh()
            except Exception:                    # noqa: BLE001
                pass
            main_c = chains_main_chain(ctx.data)
            if main_c is not None:
                mrt = rt_of(main_c)
                if not mrt.get("running") or mrt.get("state") in ("down", "error", "unknown"):
                    try:
                        why = mod.start(main_c["id"])
                        if why:
                            warnings.append(f"Главный узел: {why}")
                        else:
                            actions.append("запущен Главный узел")
                    except ModError as e:
                        warnings.append(f"служба Цепочек не запустила Главный узел: {e}")
            crt = rt_of(c)
            try:
                if crt.get("running"):
                    rep = mod.restart([cid])
                    if isinstance(rep, dict) and not rep.get("ok"):
                        mod.start(cid)
                    actions.append("перезапущена цепочка")
                else:
                    why = mod.start(cid)
                    if why:
                        warnings.append(f"цепочка: {why}")
                    else:
                        actions.append("запущена цепочка")
            except ModError as e:
                warnings.append(f"служба Цепочек не перезапустила цепочку: {e}")
            if B.rt is not None and hasattr(B.rt, "wake"):
                B.rt.wake()
    else:
        if mode == "through_main" and entry_sids:
            bypass_set = ({str(n.get("sid") or "") for n in ctx.nodes if n.get("tun_bypass")}
                          | {str(n.get("sid") or "") for n in _bypass_nodes()})
            clear_sids = [sid for sid in entry_sids if sid in bypass_set]
            if clear_sids:
                cleared = _clear_sandbox_node_bypass(clear_sids)
                if cleared:
                    actions.append("снят «мимо TUN» с узла звена 1")
                    ctx.nodes = load_nodes()
        main_c = chains_main_chain(ctx.data)
        if main_c is not None and main_c.get("hops"):
            prev_main = rt_of(main_c).get("state")
            if hasattr(B.rt, "set_up"):
                B.rt.set_up(main_c["id"], main_c)
            else:
                B.rt.start_chain(main_c["id"], main_c)
            if not was_systun or prev_main != "up":
                actions.append("запущен Главный узел")
        if c.get("hops"):
            if not c.get("port"):
                try:
                    cm.allocate_port(ctx.data, cid, ctx.nodes, is_free=lambda _p: True)
                    ctx.save()
                except Exception:                # noqa: BLE001
                    pass
            prev_state = rt_of(c).get("state")
            if hasattr(B.rt, "set_up"):
                B.rt.set_up(cid, c)
            else:
                B.rt.start_chain(cid, c)
            actions.append("перезапущена цепочка" if prev_state == "up" else "запущена цепочка")
    if mode == "through_main":
        rem = through_main_blockers_json(c, ctx.data, ctx.nodes, ctx.apps)
        for b in rem:
            if not b.get("fixable") or b.get("code") == "main_conflict":
                txt = str(b.get("text") or "")
                if txt and txt not in warnings:
                    warnings.append(txt)


@app.patch("/api/chains/{cid}")
def patch_chain(cid: str, body: dict = Body(...)):
    """{enabled?} - the "авто" checkbox of the card (chain["auto"]); the main node - settings "system_tun" "enabled"
    (as PUT /api/settings/system_tun: one switch, no "on here, off in ⚙" contradiction, 17.11.2026); {through_main?}
    - "Through Главный TUN": true automates enabling system_tun, clearing parallel_main / tun_bypass / node tun_bypass,
    retrying TUN and starting main + chain (returns Chain + automation: {actions, warnings}); false sets tun_bypass;
    {parallel_main?} - "Параллельный Главный узел" (chains_model.set_parallel_main, before tun_bypass; true also
    auto-enables system_tun, retries TUN if needed and starts main + chain, returning automation: {actions, warnings};
    409 for the main node / reserve cycle; null - back to settings "parallel_main_default"); {tun_bypass?} -
    "Напрямую, мимо TUN" (chains_model.set_tun_bypass; 409 for the main node and for "off" while parallel_main is on);
    {dup_vps?} - "Дублирование через VPS": the chain id in dup_vps.json "chains"; {telegram_proxy?} - mark chain for
    TelegramProxy dispatcher & Overview `sys:telegram`."""
    if isinstance(body, dict) and "enabled" in body and set(body) == {"enabled"}:
        with _lock:
            c0 = Ctx().chain(cid)
            mslot = main_slot(c0, _systun_raw_ids())
        if is_reserve(c0):                       # the reserve node: its switch IS settings "parallel_nodes"
            if not isinstance(body["enabled"], bool):
                raise HTTPException(422, "enabled: true или false")
            if reserve_slot(c0) == 2:            # "Резервный узел 2": settings "reserve2" "enabled"
                put_reserve2_setting({"enabled": body["enabled"]})
            else:
                put_parallel_nodes({"enabled": body["enabled"]})
            with _lock:
                return Ctx().out(cid)
        if mslot in (1, 2):
            if not isinstance(body["enabled"], bool):
                raise HTTPException(422, "enabled: true или false")
            if mslot == 2:
                put_system_tun({"main2_enabled": body["enabled"]})
            else:
                put_system_tun({"enabled": body["enabled"]})
            with _lock:
                return Ctx().out(cid)
    if "through_main" in body and not isinstance(body["through_main"], bool):
        raise HTTPException(422, "through_main: true или false")
    if "parallel_main" in body and body["parallel_main"] is not None and not isinstance(body["parallel_main"], bool):
        raise HTTPException(422, "parallel_main: true, false или null")
    if "tun_bypass" in body and not isinstance(body["tun_bypass"], bool):
        raise HTTPException(422, "tun_bypass: true или false")
    if "telegram_proxy" in body and not isinstance(body["telegram_proxy"], bool):
        raise HTTPException(422, "telegram_proxy: true или false")
    if body.get("through_main") is True and body.get("parallel_main") is True:
        raise conflict("нельзя одновременно включить Through Главный TUN и Параллельный Главный узел")
    if body.get("through_main") is True and body.get("tun_bypass") is True:
        raise conflict("нельзя одновременно включить Through Главный TUN и прямой режим (мимо TUN)")
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        raw_ids = _systun_raw_ids()
        actions: list[str] = []
        warnings: list[str] = []
        auto_mode: Optional[str] = None
        was_systun = bool(systun_settings()["enabled"])
        changed_flags = False

        if "enabled" in body:
            c["auto"] = bool(body["enabled"])

        if "through_main" in body:
            if body["through_main"] is True:
                if is_bridgeless(c):
                    was_auto = bool(c.get("auto"))
                    prev_ref = str((c.get("hops") or [{}])[0].get("ref") or "")
                    if not was_systun:
                        put_system_tun({"enabled": True})
                        actions.append("включён Главный узел (System TUN)")
                        ctx = Ctx()
                        c = ctx.chain(cid)
                        raw_ids = _systun_raw_ids()
                        if "enabled" in body:
                            c["auto"] = bool(body["enabled"])
                    if prev_ref != MAIN_PARALLEL_ID:
                        fn_sc = getattr(cm, "set_onbridge_carrier", None)
                        try:
                            if callable(fn_sc):
                                kw_sc: dict[str, Any] = {}
                                if _accepts(fn_sc, "rsvs"):
                                    kw_sc["rsvs"] = _rsvs_arg(ctx.data)
                                if _accepts(fn_sc, "default_par"):
                                    kw_sc["default_par"] = parallel_default()
                                fn_sc(ctx.data, cid, MAIN_PARALLEL_ID, **kw_sc)
                            else:
                                c["hops"][0]["ref"] = MAIN_PARALLEL_ID
                        except (ValueError, KeyError) as e:
                            raise conflict(str(e).strip("'"))
                        if prev_ref in (RESERVE_ID, RESERVE2_ID):
                            par = [x for x in (c["hops"][0].get("parallel") or []) if x != MAIN_PARALLEL_ID]
                            if prev_ref not in par and len(par) < MAX_PARALLEL:
                                par.insert(0, prev_ref)
                            if par:
                                c["hops"][0]["parallel"] = par
                        actions.append("выходной узел переведён на Главный узел (TUN)")
                    c.pop("tun_bypass", None)
                    if chain_parallel(c):
                        c["parallel_main"] = False
                    if "enabled" not in body and not was_auto:
                        c["auto"] = True
                        actions.append("включён автозапуск цепочки")
                    changed_flags = bool(prev_ref != MAIN_PARALLEL_ID or not was_systun)
                    auto_mode = "through_main"
                else:
                    # dry-validate refusal (main node / reserve cycle) BEFORE touching system_tun
                    try:
                        _apply_through_main(copy.deepcopy(ctx.data), cid, True, ensure_auto=True, raw_ids=raw_ids)
                    except ValueError as e:
                        raise conflict(e)
                    was_parallel = chain_parallel(c)
                    was_bypass = bool(c.get("tun_bypass"))
                    was_auto = bool(c.get("auto"))
                    if not was_systun:
                        put_system_tun({"enabled": True})
                        actions.append("включён Главный узел (System TUN)")
                        ctx = Ctx()
                        c = ctx.chain(cid)
                        raw_ids = _systun_raw_ids()
                        if "enabled" in body:
                            c["auto"] = bool(body["enabled"])
                    try:
                        _apply_through_main(ctx.data, cid, True, ensure_auto=("enabled" not in body), raw_ids=raw_ids)
                    except ValueError as e:
                        raise conflict(e)
                    if was_parallel:
                        actions.append("выключен параллельный режим")
                    if was_bypass:
                        actions.append("снят прямой режим (мимо TUN)")
                    if not was_auto and c.get("auto"):
                        actions.append("включён автозапуск цепочки")
                    changed_flags = bool(was_parallel or was_bypass or not was_systun)
                    auto_mode = "through_main"
            else:
                if is_bridgeless(c) and str((c.get("hops") or [{}])[0].get("ref") or "") == MAIN_PARALLEL_ID:
                    par_rsv = [s for s in cm.hop_parallel(c["hops"][0]) if s in (RESERVE_ID, RESERVE2_ID)]
                    if not par_rsv:
                        raise conflict("Цепочка работает без моста через Главный узел (TUN): сначала верните мост или добавьте Резервный узел")
                    fn_sc = getattr(cm, "set_onbridge_carrier", None)
                    try:
                        if callable(fn_sc):
                            fn_sc(ctx.data, cid, par_rsv[0])
                        else:
                            c["hops"][0]["ref"] = par_rsv[0]
                    except (ValueError, KeyError) as e:
                        raise conflict(str(e).strip("'"))
                try:
                    _apply_through_main(ctx.data, cid, False, ensure_auto=False, raw_ids=raw_ids)
                except ValueError as e:
                    raise conflict(e)

        if "parallel_main" in body:
            if body["parallel_main"] is True:
                try:
                    _apply_parallel_main(copy.deepcopy(ctx.data), cid, True, raw_ids=raw_ids)
                except ValueError as e:
                    raise conflict(e)
                was_auto = bool(c.get("auto"))
                if not was_systun:
                    put_system_tun({"enabled": True})
                    actions.append("включён Главный узел (System TUN)")
                    ctx = Ctx()
                    c = ctx.chain(cid)
                    raw_ids = _systun_raw_ids()
                    if "enabled" in body:
                        c["auto"] = bool(body["enabled"])
                try:
                    _apply_parallel_main(ctx.data, cid, True, raw_ids=raw_ids)
                except ValueError as e:
                    raise conflict(e)
                if "enabled" not in body and not was_auto:
                    c["auto"] = True
                    actions.append("включён автозапуск цепочки")
                changed_flags = not was_systun
                auto_mode = "parallel_main"
            else:
                try:
                    _apply_parallel_main(ctx.data, cid, body["parallel_main"], raw_ids=raw_ids)
                except ValueError as e:
                    raise conflict(e)

        if "dup_vps" in body:
            if not isinstance(body["dup_vps"], bool):
                raise HTTPException(422, "dup_vps: true или false")
            try:
                set_dup_vps(c, body["dup_vps"])
            except ValueError as e:
                raise conflict(e)
            if set(body) == {"dup_vps"}:         # dup_vps.json only (settings.json untouched): the mod is told
                after_write()
                return ctx.out(cid)
        if "tun_bypass" in body:
            fn = getattr(cm, "set_tun_bypass", None)
            try:
                if is_systun(c, raw_ids):
                    raise ValueError("главный узел и так идёт напрямую")
                if callable(fn):
                    fn(ctx.data, cid, body["tun_bypass"], parallel_default())
                elif body["tun_bypass"]:
                    c["tun_bypass"] = True
                else:
                    c.pop("tun_bypass", None)
            except ValueError as e:
                raise conflict(e)
        if "allow_ru_by" in body:
            if not isinstance(body["allow_ru_by"], bool):
                raise HTTPException(422, "allow_ru_by: true или false")
            fn = getattr(cm, "set_allow_ru_by", None)
            if callable(fn):
                fn(ctx.data, cid, body["allow_ru_by"])
            elif body["allow_ru_by"]:
                c["allow_ru_by"] = True
            else:
                c.pop("allow_ru_by", None)
        if "telegram_proxy" in body:
            fn = getattr(cm, "set_telegram_proxy", None)
            if callable(fn):
                fn(ctx.data, cid, body["telegram_proxy"])
            elif body["telegram_proxy"]:
                c["telegram_proxy"] = True
            else:
                c.pop("telegram_proxy", None)
        ctx.save()
        if auto_mode is not None:
            _automate_main_mode(cid, ctx, c, mode=auto_mode, was_systun=was_systun,
                                changed_flags=changed_flags, actions=actions, warnings=warnings)
            return {**ctx.out(cid), "automation": {"actions": actions, "warnings": warnings}}
        return ctx.out(cid)


@app.post("/api/chains/{cid}/rename")
def rename_chain(cid: str, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        ctx.chain(cid)
        try:
            cm.rename(ctx.data, cid, str(body.get("name") or ""))
        except ValueError as e:
            raise HTTPException(422, str(e))
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/clone")
def clone(cid: str):
    with _lock:
        ctx = Ctx()
        ctx.chain(cid)
        try:
            new = cm.clone_chain(ctx.data, cid, ctx.nodes, owner="")
        except ValueError as e:
            raise conflict(e)
        nid = new["id"]
        if not live():
            B.rt.set_down(nid)
        ctx.save()
        return ctx.out(nid)


# hops
def _is_service_mid(chain: dict, index: int) -> bool:
    """True when `index` is an intermediate hop (1..N-2) between hop 0 and the exit node of a service chain."""
    hops = (chain or {}).get("hops") or []
    return bool(cm.is_service(chain) and 1 <= index < len(hops) - 1)


def _is_service_exit(chain: dict, index: int) -> bool:
    """True when `index` is the exit hop (last hop, N-1 >= 1) of a service chain."""
    hops = (chain or {}).get("hops") or []
    return bool(cm.is_service(chain) and len(hops) >= 2 and index == len(hops) - 1)


def _lock_reason_for(chain: dict, index: int) -> str:
    """chains_model.lock_reason with fallback allowing intermediate hops on service chains."""
    why = cm.lock_reason(chain, index)
    if why and _is_service_mid(chain, index) and "служебной цепочки" in why:
        return ""
    return why


def _mid_service_call(c: dict, index: int, fn: Callable[[], Any]) -> Any:
    """Run `fn()` for an intermediate hop on a service chain; if an older chains_model still raises/returns
    SERVICE_LOCKED for index >= 1, retry with service/pool_source temporarily masked."""
    if not _is_service_mid(c, index):
        return fn()
    try:
        res = fn()
    except ValueError as e:
        if cm.SERVICE_LOCKED not in str(e):
            raise
    else:
        if res != cm.SERVICE_LOCKED:
            return res
    orig_svc = c.pop("service", None)
    h0 = (c.get("hops") or [{}])[0]
    orig_ps = h0.pop("pool_source", None) if isinstance(h0, dict) else None
    try:
        return fn()
    finally:
        if orig_svc is not None:
            c["service"] = orig_svc
        if orig_ps is not None and isinstance(h0, dict):
            h0["pool_source"] = orig_ps


def _hop_problem_for_chain(c: dict, base: list, index: int, hop_: dict, mode: str,
                           nodes: list, apps: dict, cid: str) -> str:
    """Validate `hop_` at `index` in `base`, allowing intermediate hops (between hop 0 and exit) on service chains."""
    if cm.is_service(c):
        if mode == "insert":
            if len(base) < 3 or not (1 <= index < len(base) - 1):
                return cm.SERVICE_LOCKED
        elif mode == "replace":
            if len(base) >= 2 and index == len(base) - 1:
                same = base[index].get("kind") == hop_.get("kind") and base[index].get("ref") == hop_.get("ref")
                return "" if same else cm.SERVICE_LOCKED
        if 1 <= index < len(base) - 1:
            why = cm.hop_problem(base, index, hop_, nodes, apps, chain_id=cid)
            if why == cm.SERVICE_LOCKED:
                base2 = [dict(x) for x in base]
                base2[0].pop("pool_source", None)
                why = cm.hop_problem(base2, index, hop_, nodes, apps, chain_id=cid)
            if not why and hop_.get("kind") == "proxy" and str(hop_.get("ref") or "") == str(c.get("node") or ""):
                why = "это звено уже есть в цепочке"
            return why
    return cm.hop_problem(base, index, hop_, nodes, apps, chain_id=cid)


def _ensure_service_node_hop(ctx: Ctx, cid: str) -> None:
    """Ensure a service chain's node_hop stays pinned to the last hop (len - 1) after save/refresh."""
    saved = cm.find(ctx.data, cid)
    if saved is None or not cm.is_service(saved):
        return
    hops = saved.get("hops") or []
    if len(hops) < 2:
        return
    want = len(hops) - 1
    if saved.get("node_hop") != want or not saved.get("exit_node"):
        saved["node_hop"] = want
        saved["exit_node"] = True
        if live():
            ctx.data = cm.save_merged(ctx.base, ctx.data, prefer="theirs", get=B.get, set_=B.set_)
            ctx.base = copy.deepcopy(ctx.data)
        else:
            ctx.data = cm.save(ctx.data, B.set_)


@app.post("/api/chains/{cid}/hops")
def add_hop(cid: str, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        hops = c.get("hops") or []
        raw_index = int(body.get("index", len(hops)))
        if cm.is_service(c):
            if len(hops) < 2 or not (1 <= raw_index <= len(hops) - 1):
                raise conflict(cm.SERVICE_LOCKED)
            if len(hops) >= cm.MAX_HOPS:
                raise conflict(f"в цепочке уже {cm.MAX_HOPS} звеньев")
            index = raw_index
            h = _hop_body(body)
            base = hops[:index] + [{"kind": "proxy", "ref": "<new hop>"}] + hops[index:]
            why = _hop_problem_for_chain(c, base, index, h, "insert", ctx.nodes, ctx.apps, cid)
            if why:
                raise conflict(why)
            fn = getattr(cm, "insert_service_hop", None)
            try:
                if callable(fn):
                    fn(c, index, h)
                else:
                    cm.insert_hop(c, index, h)
                    c["node_hop"] = len(c["hops"]) - 1
                    c["exit_node"] = True
            except ValueError as e:
                raise conflict(e)
            ctx.save()
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
            return ctx.out(cid)
        index = max(0, min(raw_index, len(hops)))
        side = "left" if index == 0 and hops else "right"
        ok, why = cm.can_add(c, side, ctx.nodes, ctx.apps)
        if not ok:
            raise conflict(why)
        h = _hop_body(body)
        _check_place(ctx, hops, index, h, "insert", cid)
        try:
            cm.insert_hop(c, index, h)
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


def _replace(ctx: Ctx, c: dict, index: int, h: dict) -> None:
    """ChainsConsole.replace_hop after the pick: a service chain - hop 0 changes bridge/carrier, intermediate hops
    1..N-2 replace normally, exit hop N-1 is SERVICE_LOCKED; else replace_hop (+ keeps socket)."""
    old = c["hops"][index]
    if old.get("lock"):
        raise conflict("звено закреплено 🔒")
    if (h.get("kind"), h.get("ref")) == (old.get("kind"), old.get("ref")):
        return
    if cm.is_service(c):
        if _is_service_exit(c, index):
            raise conflict(cm.SERVICE_LOCKED)
        if index == 0:
            ref = h["ref"]
            if is_carrier_ref(ref):
                fn = getattr(cm, "set_onbridge_carrier", None)
                if not callable(fn):
                    raise conflict(cm.SERVICE_LOCKED)
                try:
                    kw: dict[str, Any] = {}
                    if _accepts(fn, "rsvs"):
                        kw["rsvs"] = _rsvs_arg(ctx.data)
                    if _accepts(fn, "default_par"):
                        kw["default_par"] = parallel_default()
                    fn(ctx.data, c["id"], ref, **kw)
                except (ValueError, KeyError) as e:
                    raise conflict(str(e).strip("'"))
                return
            if is_bridgeless(c):
                fn = getattr(cm, "restore_onbridge_bridge", None)
                if not callable(fn):
                    raise conflict(cm.SERVICE_LOCKED)
                try:
                    fn(ctx.data, c["id"], ctx.nodes, ref=ref)
                except (ValueError, KeyError) as e:
                    raise conflict(str(e).strip("'"))
                return
            if ref not in cm.onbridge_sources(ctx.data, c, ctx.nodes) and (
                    ctx.nodes or cm.bridge_source(c["hops"][0]) == cm.BRIDGE_SRC_SETS):
                name = cm.hop_title(cm.hop("proxy", ref), ctx.nodes, ctx.apps)
                raise conflict(f"мост: {name} - не из источника мостов звена")
            try:
                cm.set_onbridge_pool(ctx.data, c["node"], pref=ref,
                                     exclude=[s for s in c["hops"][0].get("pool_exclude") or [] if s != ref],
                                     nodes=ctx.nodes)
            except (ValueError, KeyError) as e:
                raise conflict(str(e).strip("'"))
            return
        # intermediate hop (1 <= index < len(hops) - 1) on a service On-Bridge chain
        why = _hop_problem_for_chain(c, c["hops"], index, h, "replace", ctx.nodes, ctx.apps, c.get("id", ""))
        if why:
            raise conflict(why)
        socket_ = cm.hop_socket(old)
        cm.replace_hop(c, index, h)
        if socket_ and c["hops"][index].get("kind") == "proxy" and not cm.hop_socket(c["hops"][index]):
            _mid_service_call(c, index, lambda: cm.set_hop_socket(c, index, True))
    else:
        _check_place(ctx, c["hops"], index, h, "replace", c.get("id", ""))
        socket_ = cm.hop_socket(old)
        cm.replace_hop(c, index, h)
        if socket_ and c["hops"][index].get("kind") == "proxy" and not cm.hop_socket(c["hops"][index]):
            cm.set_hop_socket(c, index, True)


@app.put("/api/chains/{cid}/hops/{index}")
def put_hop(cid: str, index: int, body: dict = Body(...), unit: str = ""):
    """`unit` - hop 1 of that failover sub-chain (Ctx(unit))."""
    with _lock:
        ctx = Ctx(unit)
        c, _old = ctx.hop_at(cid, index)
        was_mid = _is_service_mid(c, index)
        _replace(ctx, c, index, _hop_body(body))
        ctx.save()
        if was_mid:
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
        return ctx.out(cid)


@app.put("/api/chains/{cid}/subs/{uid}/hop")
def put_unit_hop(cid: str, uid: str, body: dict = Body(...)):
    """{kind, ref} - hop 1 of failover unit `uid` from its mini strip (ChainsConsole.unit_hop_click -> _in_unit):
    the main unit - hop 1 of the chain itself; another unit - the same replace on the unit's copy of the chain
    (chains_failover.unit_chain standing in the data), then hop 1 of the copy -> chains_failover.set_unit_hop."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        u = chains_failover.unit_of(c, uid)
        if u is None:
            raise HTTPException(404, f"нет единицы {uid}")
        h = _hop_body(body)
        if not c.get("hops"):
            raise conflict("в цепочке нет звеньев")
        if u["main"]:
            _replace(ctx, c, 0, h)
        else:
            try:
                probe = chains_failover.unit_chain(c, uid)
            except (ValueError, KeyError) as e:
                raise conflict(f"звено 1 сабцепочки: {str(e).strip(chr(39))}")
            k = next(i for i, x in enumerate(ctx.data["chains"]) if x.get("id") == cid)
            ctx.data["chains"][k] = probe            # the copy stands in place of the chain while it is edited
            try:
                _replace(ctx, probe, 0, h)
            finally:
                ctx.data["chains"][k] = c
            try:
                chains_failover.set_unit_hop(c, uid, copy.deepcopy(probe["hops"][0]))
            except (ValueError, KeyError, IndexError) as e:
                raise conflict(f"звено 1 сабцепочки: {str(e).strip(chr(39))}")
        ctx.save()
        return ctx.out(cid)


@app.delete("/api/chains/{cid}/hops/{index}")
def delete_hop(cid: str, index: int):
    with _lock:
        ctx = Ctx()
        c, _h = ctx.hop_at(cid, index)
        if cm.is_service(c):
            if index == 0:
                fn = getattr(cm, "remove_onbridge_bridge", None)
                if not callable(fn):
                    raise conflict(cm.SERVICE_LOCKED)
                kw: dict[str, Any] = {}
                if _accepts(fn, "system_tun_on"):
                    kw["system_tun_on"] = bool(systun_settings()["enabled"])
                if _accepts(fn, "default_par"):
                    kw["default_par"] = parallel_default()
                if _accepts(fn, "rsvs"):
                    kw["rsvs"] = _rsvs_arg(ctx.data)
                try:
                    fn(ctx.data, cid, **kw)
                except (ValueError, KeyError) as e:
                    raise conflict(str(e).strip("'"))
                ctx.save()
                _wake_restart_live(cid)
                return ctx.out(cid)
            if _is_service_mid(c, index):
                if not cm.remove_hop(c, index):
                    raise conflict("у цепочки должно остаться хотя бы одно звено")
                if len(c.get("hops") or []) >= 2:
                    c["node_hop"] = len(c["hops"]) - 1
                    c["exit_node"] = True
                ctx.save()
                _ensure_service_node_hop(ctx, cid)
                _wake_restart_live(cid)
                return ctx.out(cid)
            raise conflict(cm.SERVICE_LOCKED)
        if not cm.remove_hop(c, index):
            raise conflict("у цепочки должно остаться хотя бы одно звено")
        ctx.save()
        return ctx.out(cid)


def _reserve_stops(ctx: Ctx, c: dict, index: int, cid: str) -> list:
    """ChainsConsole.reserve_stops: running nodes the reserve of hop `index` would stop (minus the unreservable)."""
    probe = copy.deepcopy(c)
    _mid_service_call(probe, index, lambda: cm.set_hop_reserve(probe, index, True, ctx.nodes))
    return [x for x in cm.nodes_to_stop(probe, index, ctx.nodes)
            if not cm.reserve_problem(x["sid"], ctx.nodes, ctx.apps, ctx.data, cid)]


@app.get("/api/chains/{cid}/hops/{index}/reserve_preview")
def reserve_preview(cid: str, index: int):
    """Before PATCH {reserve:true}: the reason it is refused, or the running nodes it would stop (ask first)."""
    with _lock:
        ctx = Ctx()
        c, _h = ctx.hop_at(cid, index)
        try:
            stops = _reserve_stops(ctx, c, index, cid)
        except (ValueError, IndexError) as e:
            return {"problem": str(e) or "нельзя", "nodes_to_stop": []}
        return {"problem": None, "nodes_to_stop": [{"sid": x.get("sid"), "name": x.get("name"),
                                                    "port": x.get("port") or None} for x in stops]}


@app.patch("/api/chains/{cid}/hops/{index}")
def patch_hop(cid: str, index: int, body: dict = Body(...), unit: str = ""):
    """`unit` - hop 1 of that failover sub-chain (Ctx(unit))."""
    with _lock:
        ctx = Ctx(unit)
        c, h = ctx.hop_at(cid, index)
        was_mid = _is_service_mid(c, index)
        _patch_hop(ctx, c, h, index, body)
        ctx.save()
        if was_mid:
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
        return ctx.out(cid)


def _patch_hop(ctx: Ctx, c: dict, h: dict, index: int, body: dict) -> None:
    try:
        if "type" in body and body["type"] and body["type"] != cm.hop_type(h, ctx.nodes, ctx.apps):
            t_ = str(body["type"])
            why = _mid_service_call(c, index, lambda: cm.type_problem(c, index, t_))
            if why:
                raise conflict(why)
            _mid_service_call(c, index, lambda: cm.set_hop_type(c, index, t_, str(body.get("ref") or ""), ctx.nodes))
        if "lock" in body:
            on = bool(body["lock"])
            why = _lock_reason_for(c, index)
            if on and why:
                raise conflict(why)
            _mid_service_call(c, index, lambda: cm.set_hop_lock(c, index, on))
        if "socket" in body:
            _mid_service_call(c, index, lambda: cm.set_hop_socket(c, index, bool(body["socket"])))
        if "fast" in body:
            _mid_service_call(c, index, lambda: cm.set_hop_fast(c, index, bool(body["fast"])))
        if "reserve" in body:
            _mid_service_call(c, index, lambda: cm.set_hop_reserve(c, index, bool(body["reserve"]), ctx.nodes))
        if "parallel" in body:                   # the whole list of the hop's parallel reserve nodes
            if not isinstance(body["parallel"], list) or not all(isinstance(x, str) for x in body["parallel"]):
                raise HTTPException(422, "parallel: список id прокси")
            clash = next((w for w in (_unit_par_clash(ctx, index, str(x)) for x in body["parallel"]) if w), "")
            if clash:
                raise ValueError(clash)
            cm.set_parallel(c, index, body["parallel"], ctx.nodes, ctx.apps, chain_front_runs(c), **_par_kw(),
                            **rsv_kw(ctx.data, cm.set_parallel))
    except (ValueError, IndexError) as e:
        raise conflict(e)


@app.post("/api/chains/{cid}/hops/{index}/move")
def move_hop(cid: str, index: int, body: dict = Body(...)):
    """{delta: -1|1} - "← Влево" / "Вправо →"."""
    with _lock:
        ctx = Ctx()
        c, _h = ctx.hop_at(cid, index)
        delta = int(body.get("delta") or 0)
        if cm.is_service(c):
            if not (_is_service_mid(c, index) and _is_service_mid(c, index + delta)):
                raise conflict(cm.SERVICE_LOCKED)
        if not cm.move_hop(c, index, delta):
            raise conflict("нельзя сдвинуть звено")
        for k in (index, index + delta):
            why = _hop_problem_for_chain(c, c["hops"], k, c["hops"][k], "replace", ctx.nodes, ctx.apps, cid)
            if why:
                raise conflict(why)
        ctx.save()
        if cm.is_service(c):
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/auto")
def hop_auto(cid: str, index: int, body: dict = Body(...), unit: str = ""):
    """{on, pool?:[sid]} - "🔄 Автоподбор…" (set_hop_auto). `unit` - hop 1 of that failover sub-chain."""
    with _lock:
        ctx = Ctx(unit)
        c, h = ctx.hop_at(cid, index)
        if _is_service_exit(c, index):
            raise conflict(cm.SERVICE_LOCKED)
        _hop_auto(c, h, index, body)
        ctx.save()
        return ctx.out(cid)


def _hop_auto(c: dict, h: dict, index: int, body: dict) -> None:
    pool = body.get("pool")
    try:
        cm.set_hop_auto(c, index, bool(body.get("on")), pool if pool is not None else h.get("pool") or [])
    except (ValueError, IndexError) as e:
        raise conflict(e)


@app.post("/api/chains/{cid}/hops/{index}/sets")
def hop_sets(cid: str, index: int, body: dict = Body(...), unit: str = ""):
    """{set_ids:[...]} - "⭐ Наборы избранного…" (bind_sets); [] - "● Один прокси" (unbind, own pool kept).
    `unit` - hop 1 of that failover sub-chain."""
    with _lock:
        ctx = Ctx(unit)
        c, _h = ctx.hop_at(cid, index)
        was_mid = _is_service_mid(c, index)
        _hop_sets(ctx, c, index, list(body.get("set_ids") or []))
        ctx.save()
        if was_mid:
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
        return ctx.out(cid)


def _hop_sets(ctx: Ctx, c: dict, index: int, ids: list) -> None:
    if _is_service_exit(c, index):
        raise conflict(cm.SERVICE_LOCKED)
    try:
        if ids:
            why = _mid_service_call(c, index, lambda: cm.sets_problem(c, index, ids, ctx.data, ctx.nodes))
            if why:
                raise conflict(why)
            _mid_service_call(c, index, lambda: cm.bind_sets(ctx.data, c, index, ids, ctx.nodes))
        else:
            _mid_service_call(c, index, lambda: cm.bind_set(ctx.data, c, index, "", ctx.nodes))
    except (ValueError, IndexError) as e:
        raise conflict(e)


@app.post("/api/chains/{cid}/hops/{index}/next")
def hop_next(cid: str, index: int, unit: str = ""):
    """"→" on a hop bound to favorites: the next proxy of its sets (chains_model.next_set_node, wraps around)
    takes the place - the same manual replace as PUT .../hops/{index} (_replace + save: the mod restarts the
    chain with it). The chain + "picked" (the new sid). `unit` - hop 1 of that failover sub-chain."""
    with _lock:
        ctx = Ctx(unit)
        c, h = ctx.hop_at(cid, index)
        if _is_service_exit(c, index):
            raise conflict(cm.SERVICE_LOCKED)
        if h.get("lock"):
            raise conflict("звено закреплено 🔒")
        was_mid = _is_service_mid(c, index)
        try:
            try:
                sid = cm.next_set_node(ctx.data, c, index, ctx.nodes, ctx.apps)
            except ValueError:
                if not was_mid:
                    raise
                orig_svc = c.pop("service", None)
                h0 = (c.get("hops") or [{}])[0]
                orig_ps = h0.pop("pool_source", None) if isinstance(h0, dict) else None
                try:
                    sid = cm.next_set_node(ctx.data, c, index, ctx.nodes, ctx.apps)
                finally:
                    if orig_svc is not None:
                        c["service"] = orig_svc
                    if orig_ps is not None and isinstance(h0, dict):
                        h0["pool_source"] = orig_ps
        except (ValueError, IndexError) as e:
            raise conflict(e)
        new = cm.hop("proxy", sid)
        if h.get("type") in cm.HOP_TYPES:
            new["type"] = h["type"]
        _replace(ctx, c, index, new)
        ctx.save()
        if was_mid:
            _ensure_service_node_hop(ctx, cid)
            _wake_restart_live(cid)
        out = ctx.out(cid)
        out["picked"] = sid
        return out


@app.get("/api/chains/{cid}/hops/{index}/menu")
def hop_menu(cid: str, index: int, unit: str = ""):
    """What the right-click menu of a hop shows: disabled items with the reason. `unit` - hop 1 of that sub-chain."""
    with _lock:
        ctx = Ctx(unit)
        c, h = ctx.hop_at(cid, index)

        def probe(fn, *a):
            try:
                p = copy.deepcopy(c)
                _mid_service_call(p, index, lambda: fn(p, index, *a))
                return None
            except (ValueError, IndexError) as e:
                return str(e)
        hops = c["hops"]
        wg = cm.wg_conflicts(c, ctx.nodes, ctx.apps)
        is_mid = _is_service_mid(c, index)
        return {
            "hop_id": h.get("id"), "service": cm.is_service(c),
            "types": {t_: _mid_service_call(c, index, lambda t_=t_: cm.type_problem(c, index, t_)) or None
                      for t_ in cm.HOP_TYPES},
            "current_type": cm.hop_type(h, ctx.nodes, ctx.apps) or None,
            "lock": _lock_reason_for(c, index) or None,
            "socket": probe(cm.set_hop_socket, True), "fast": probe(cm.set_hop_fast, True),
            "reserve": probe(lambda ch, i, on: cm.set_hop_reserve(ch, i, on, ctx.nodes), True),
            "auto": probe(cm.set_hop_auto, True, h.get("pool") or []),
            "left": None if (index > 0 and not cm.is_service(c)) or (is_mid and _is_service_mid(c, index - 1)) else "нельзя",
            "right": None if (index < len(hops) - 1 and not cm.is_service(c)) or (is_mid and _is_service_mid(c, index + 1)) else "нельзя",
            "remove": None if (len(hops) > 1 and not cm.is_service(c)) or is_mid else "нельзя",
            "sets_for": [s["id"] for s in _mid_service_call(
                c, index, lambda: cm.sets_for_hop(ctx.data, c, index, nodes=ctx.nodes)
            )],
            "wg_conflicts": [cm.conflict_text(x) for x in wg],
            "wg_conflict_items": [{"index": x.get("index"), "sid": x.get("sid"), "port": x.get("port") or None,
                                   "running": bool(x.get("running")), "apps": list(x.get("apps") or []),
                                   "text": cm.conflict_text(x)} for x in wg],
        }


@app.get("/api/chains/{cid}/candidates")
def candidates(cid: str, index: int, mode: str = "insert", type: str = "", unit: str = ""):
    """Picker list for place `index` (mode insert|replace): every node with `problem` (null = allowed). `unit` -
    hop 1 of that failover sub-chain (its copy of the chain)."""
    with _lock:
        ctx = Ctx(unit if cid != "new" else "")
        c = ctx.chain(cid) if cid != "new" else {"hops": []}
        hops = list(c.get("hops") or [])
        if mode == "parallel":                   # "＋ параллельно": a parallel reserve node of hop `index`
            if not 0 <= index < len(hops):
                raise HTTPException(404, f"нет звена {index}")
            front = chain_front_runs(c)
            kw = _par_kw()
            # the card "Резервный узел": the global pool's nodes first, in their priority ("pool": 1..N)
            prio = {sid: k for k, sid in enumerate(reserve_pool()["nodes"], 1)}
            rows = [dict(node_json(n), problem=(cm.parallel_candidate_problem(c, index, n["sid"], ctx.nodes, ctx.apps,
                                                                               front, **kw)
                                                or _unit_par_clash(ctx, index, n["sid"])) or None,
                         pool=prio.get(n["sid"]))
                    for n in ctx.nodes if not type or n.get("proto") == type]
            rows = sorted(rows, key=lambda r: (r["pool"] is None, r["pool"] or 0))
            # the chain "Резервный узел" first (18.11.2026): "@reserve" with its state (any type filter keeps it)
            if callable(getattr(cm, "reserve_chain", None)):
                rows.insert(0, reserve_candidate_json(ctx, c, index, front, kw))
                # "Резервный узел 2" second - while its switch is stored on (RESERVE2_DONOR_CONTRACT.md 1.2); both
                # may stand at one level ("@reserve" there never hides "@reserve2" and back)
                if has_slot2() and reserve2_settings()["enabled"]:
                    rows.insert(1, reserve_candidate_json(ctx, c, index, front, kw, 2))
            return rows
        base = hops if mode == "replace" else hops[:index] + [{"kind": "proxy", "ref": "<new hop>"}] + hops[index:]
        out = []
        chain_id = "" if cid == "new" else cid
        for n in ctx.nodes:
            if type and n.get("proto") != type:
                continue
            why = _hop_problem_for_chain(c, base, index, cm.hop("proxy", n["sid"]), mode,
                                         ctx.nodes, ctx.apps, chain_id)
            if not why and cid != "new" and callable(getattr(cm, "chain_geo_problem", None)):
                why = cm.chain_geo_problem(c, n["sid"], ctx.nodes)
            out.append(dict(node_json(n), problem=why or None))
        return out


def reserve_candidate_json(ctx: "Ctx", c: dict, index: int, front: Optional[bool], kw: dict,
                           slot: int = 1) -> dict:
    """The picker row of the member "@reserve" (the chain "Резервный узел"; slot 2 - "@reserve2"): a Node-like row +
    reserve: true, chain, state, slot, problem (chains_model.parallel_candidate_problem with the reserve chains of
    the request)."""
    info = reserve_info(ctx.data, slot)
    sid = reserve_id(slot)
    why = cm.parallel_candidate_problem(c, index, sid, ctx.nodes, ctx.apps, front, **kw,
                                        **rsv_kw(ctx.data, cm.parallel_candidate_problem))
    return {"id": sid, "sid": sid, "name": (info or {}).get("name") or reserve_name(slot), "proto": "chain",
            "country": (info or {}).get("exit_country"), "host": "", "flag": (info or {}).get("exit_flag"),
            "port": (info or {}).get("port"), "bridge": False, "running": bool((info or {}).get("running")),
            "problem": why or None, "pool": None, "reserve": True, "chain": (info or {}).get("cid"),
            "state": (info or {}).get("state"), "slot": slot}


def _unit_par_clash(ctx: "Ctx", index: int, sid: str) -> str:
    """A `?unit=<sub>` request on hop 1: `sid` is the bridge of ANOTHER unit of the real chain ("" - not). The unit's
    copy of the chain (Ctx.chain) holds no "subs", so parallel_candidate_problem cannot see them."""
    if index != 0 or ctx._unit_at is None or slot_of_id(sid):
        return ""
    real = ctx._unit_at[1]
    for u in chains_failover.units(real):
        if u["id"] != ctx.unit and u["ref"] == sid:
            return "уже мост основной единицы этой цепочки" if u["main"] else "уже мост сабцепочки этой цепочки"
    return ""


@app.post("/api/chains/{cid}/hops/{index}/parallel")
def add_parallel(cid: str, index: int, body: dict = Body(...), unit: str = ""):
    """{sid?, sets?} - "＋ параллельно": a parallel reserve node of hop `index` (chains_model.add_parallel /
    add_parallel_sets: at most MAX_PARALLEL; 409 with the reason - the hop cannot run one / the proxy does not fit).
    When `sets` (non-empty list of favorites set ids) is passed, picks a fitting proxy (or uses `sid`) and binds those
    favorites sets to the parallel reserve slot. `?unit=<uid>` (index 0): the OWN reserve list of that failover unit."""
    if not isinstance(body, dict):
        raise HTTPException(422, "ожидается объект {sid?, sets?}")
    sid = str(body.get("sid") or "").strip()
    raw_sets = body.get("sets")
    sets: list[str] = []
    if raw_sets is not None:
        if not isinstance(raw_sets, list) or not all(isinstance(x, str) for x in raw_sets):
            raise HTTPException(422, "sets: список id наборов")
        sets = [x.strip() for x in raw_sets if x.strip()]
    if not sid and not sets:
        raise HTTPException(422, "sid: id прокси или sets: список id наборов")
    with _lock:
        ctx = Ctx(unit)
        c, _h = ctx.hop_at(cid, index)
        if sets:
            if sid:
                clash = _unit_par_clash(ctx, index, sid)
                if clash:
                    raise conflict(clash)
            fn = getattr(cm, "add_parallel_sets", None)
            if callable(fn):
                kw: dict[str, Any] = {
                    "sid": sid,
                    "nodes": ctx.nodes,
                    "apps_data": ctx.apps,
                    "front": chain_front_runs(c),
                    **_par_kw(),
                    **rsv_kw(ctx.data, fn),
                }
                kw = {k: v for k, v in kw.items() if k != "data" and _accepts(fn, k)}
                try:
                    if not sid and ctx._unit_at is not None and index == 0:
                        cand_fn = getattr(cm, "parallel_set_candidates", None)
                        if callable(cand_fn):
                            ckw = {k: v for k, v in kw.items() if k not in ("sid", "data") and _accepts(cand_fn, k)}
                            cands = cand_fn(ctx.data, c, index, sets, **ckw)
                            picked = next((x for x in cands if not _unit_par_clash(ctx, index, x)), "")
                            if not picked:
                                raise ValueError("в выбранных наборах нет подходящего прокси для резерва")
                            kw["sid"] = picked
                    fn(ctx.data, c, index, sets, **kw)
                except (ValueError, IndexError) as e:
                    raise conflict(e)
            else:
                clean_sets: list[str] = []
                for x in sets:
                    if cm.find_set(ctx.data, x) is None:
                        raise conflict("нет такого набора")
                    if x not in clean_sets:
                        clean_sets.append(x)
                picked = sid
                if not picked:
                    union = cm.set_union(ctx.data, clean_sets, ctx.nodes)
                    front = chain_front_runs(c)
                    pkw = _par_kw()
                    rkw = rsv_kw(ctx.data, cm.parallel_candidate_problem)
                    valid = [x for x in union
                             if not cm.parallel_candidate_problem(c, index, x, ctx.nodes, ctx.apps, front, **pkw, **rkw)
                             and not _unit_par_clash(ctx, index, x)]
                    if index == 0:
                        valid.sort(key=lambda x: 0 if (cm._node(ctx.nodes, x) or {}).get("running") else 1)
                    if not valid:
                        raise conflict("в выбранных наборах нет подходящего прокси для резерва")
                    picked = valid[0]
                try:
                    cm.add_parallel(c, index, picked, ctx.nodes, ctx.apps, chain_front_runs(c), **_par_kw(),
                                    **rsv_kw(ctx.data, cm.add_parallel))
                except (ValueError, IndexError) as e:
                    raise conflict(e)
                ps_key = str(getattr(cm, "PARALLEL_SETS_KEY", "parallel_sets"))
                ps = c["hops"][index].setdefault(ps_key, {})
                if isinstance(ps, dict):
                    ps[picked] = clean_sets
            ctx.save()
            _wake_restart_live(cid)
            return ctx.out(cid)
        clash = _unit_par_clash(ctx, index, sid)
        if clash:
            raise conflict(clash)
        try:
            cm.add_parallel(c, index, sid, ctx.nodes, ctx.apps, chain_front_runs(c), **_par_kw(),
                            **rsv_kw(ctx.data, cm.add_parallel))
        except (ValueError, IndexError) as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.delete("/api/chains/{cid}/hops/{index}/parallel/{sid}")
def remove_parallel(cid: str, index: int, sid: str, unit: str = ""):
    """"×" of a parallel reserve node (404 - the hop has no such node); `?unit=<uid>` - of that unit's hop 1."""
    with _lock:
        ctx = Ctx(unit)
        c, _h = ctx.hop_at(cid, index)
        if not cm.remove_parallel(c, index, sid):
            raise HTTPException(404, f"у звена {index + 1} нет резервного узла {sid}")
        ps_key = str(getattr(cm, "PARALLEL_SETS_KEY", "parallel_sets"))
        ps = c["hops"][index].get(ps_key)
        if isinstance(ps, dict) and sid in ps:
            ps.pop(sid, None)
            if not ps:
                c["hops"][index].pop(ps_key, None)
        ctx.save()
        return ctx.out(cid)


# runtime
def _chain_now(cid: str) -> dict:
    with _lock:
        ctx = Ctx()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/globe")
def globe(cid: str, index: int, body: dict = Body(default={}), unit: str = ""):
    """🌐 of a hop (index -1 - the whole chain): Watcher.check_hop through the mod (CHECK cid index). `unit` - hop 1
    of that failover sub-chain (17.11.2026): its own node is checked (live: generate_204 through the node's SOCKS5
    right here - the mod's CHECK knows only the main unit), not hop 1 of the main unit."""
    with _lock:
        ctx = Ctx(unit)
        c = ctx.chain(cid)
        if index != -1 and not 0 <= index < len(c.get("hops") or []):
            raise HTTPException(404, f"нет звена {index}")
        sub = ctx._unit_at is not None                 # a non-main unit: its copy of the chain stands in `c`
        if sub and index != 0:
            raise conflict(UNIT_SHARED_HOPS)
        ports = [p for _s, p, up in cm.hop1_candidates(c, ctx.nodes, ctx.apps) if up and p] if sub and live() else []
        if not live():
            h = c["hops"][index]
            node = cm._node(ctx.nodes, h.get("ref", "")) or {}
            return {"ok": True, "ip": rtm.fake_ip(h.get("ref", "")), "country": rtm.flag_code(node.get("flag") or ""),
                    "flag": node.get("flag"), "ms": 120, "mock": True}
    if sub:
        return _unit_hop1_probe(ports)
    _need_mod()
    if (body or {}).get("wait"):
        res = B.rt.check(cid, index)
        B.rt.poll_once()
        return {"ok": bool(res.get("ok")), "error": res.get("error"), "chain": _chain_now(cid)}
    return {"ok": True, "started": B.rt.check_bg(cid, index)}


def _unit_hop1_probe(ports: list, timeout: float = 8.0) -> dict:
    """Live 🌐 of a sub-chain's hop 1: GET http://www.gstatic.com/generate_204 through the SOCKS5 of its running
    node(s) (gui.globe_probe) -> {ok, ms} / {ok: False, error}."""
    if not ports:
        return {"ok": False, "error": "узел звена 1 сабцепочки не запущен"}
    from vless2socks.socks_client import http_get_via_socks5

    for port in ports:
        t0 = time.time()
        loop = asyncio.new_event_loop()
        try:
            status, _body = loop.run_until_complete(asyncio.wait_for(http_get_via_socks5(
                "127.0.0.1", int(port), host="www.gstatic.com", port=80, path="/generate_204", timeout=timeout),
                timeout + 1.0))
        except Exception:
            status = ""
        finally:
            loop.close()
        parts = str(status).split()
        if len(parts) >= 2 and parts[1] == "204":
            return {"ok": True, "ms": int((time.time() - t0) * 1000)}
    return {"ok": False, "error": "узел звена 1 сабцепочки не отвечает"}


@app.post("/api/chains/{cid}/start")
def start(cid: str):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not c.get("hops"):
            raise conflict("в цепочке нет звеньев")
        if not live():
            B.rt.start_chain(cid, c)
            if not c.get("port"):             # the port is allocated in the sandbox (no real bind check)
                cm.allocate_port(ctx.data, cid, ctx.nodes, is_free=lambda p: True)
                ctx.save()
            return ctx.out(cid)
    _need_mod()
    why = B.rt.start_chain(cid)
    if why:
        raise conflict(why)
    B.rt.poll_once()
    return _chain_now(cid)


@app.post("/api/chains/{cid}/stop")
def stop(cid: str):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not live():
            B.rt.stop_chain(cid, c)
            return ctx.out(cid)
    _need_mod()
    why = B.rt.stop_chain(cid)
    if why:
        raise conflict(why)
    B.rt.poll_once()
    return _chain_now(cid)


@app.post("/api/chains/{cid}/check")
def check(cid: str):
    """⟳ of a card: CHECK cid -1 in the background (result: SSE "check" + "status")."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not live():
            if B.rt._mock(cid, c)["state"] == "up":
                B.rt.roll(cid, c)
            return ctx.out(cid)
    _need_mod()
    return {"ok": True, "started": B.rt.check_bg(cid, -1), "chain": _chain_now(cid)}


@app.post("/api/check_all")
def check_all():
    with _lock:
        ctx = Ctx()
        if not live():
            for c in ctx.data["chains"]:
                if B.rt._mock(c["id"], c)["state"] == "up":
                    B.rt.roll(c["id"], c)
            ids = _systun_raw_ids()
            via = systun_via_ctx(ctx.data, ctx.nodes, ctx.apps, ids)
            return {"ok": True, "chains": [chain_json(c, ctx.data, ctx.nodes, ctx.apps, systun_ids=ids, via_ctx=via)
                                           for c in ctx.data["chains"]]}
        chains = list(ctx.data["chains"])
    _need_mod()
    started = []
    for c in chains:
        if rt_of(c).get("running"):
            if B.rt.check_bg(c["id"], -1):
                started.append(c["id"])
    return {"ok": True, "started": started}


@app.post("/api/chains/{cid}/chrome")
def chrome(cid: str):
    """◎ Chrome: START when stopped, wait for it (<= 25 s), chrome_launch.launch_chain(cid) - in a thread."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not live():
            return {"ok": True, "mock": True, "port": c.get("port") or None,
                    "note": "прототип: Chrome не запускается"}
        running = bool(rt_of(c).get("running"))
    _need_mod()
    if not running:
        why = B.rt.start_chain(cid)
        if why:
            raise conflict(why)

    def work():
        deadline = time.monotonic() + CHROME_WAIT_S
        while time.monotonic() < deadline:
            B.rt.poll_once()
            with _lock:
                ch = cm.find(load_data(), cid)
            if ch is None or rt_of(ch).get("running"):
                break
            time.sleep(0.5)
        try:
            if B.chrome is not None:
                B.chrome(cid)
            else:
                import chrome_launch
                try:
                    chrome_launch.ensure_chain_instance(cid)
                except Exception:
                    pass
                chrome_launch.launch_chain(cid)
        except Exception as e:
            _check_event("chrome", {"cid": cid, "ok": False, "error": str(e) or type(e).__name__})
            return
        _check_event("chrome", {"cid": cid, "ok": True})
    threading.Thread(target=work, daemon=True, name="webui-chrome").start()
    return {"ok": True, "started": True}


# 17.11.2026: the chains mod is down -> the web starts it (mod_host.ensure_running: --background, PING up to 8 s),
# as the Tk tab click (app.open_mod) and the host's ServiceWatch.kick do. Tests replace MOD_STARTER.
MOD_STARTER: Optional[Callable[[], bool]] = None
_mod_start_lock = threading.Lock()
_mod_start_busy = False


def _mod_start_block(auto: bool) -> Optional[str]:
    """Why the mod is not started now: "disabled" (settings mods_disabled), "watchdog_off" (auto starts only:
    settings mods_watchdog false - the user switched the restarts of stopped mods off). None - go."""
    try:
        disabled = B.get("mods_disabled", None) or []
    except Exception:
        disabled = []
    if isinstance(disabled, list) and cm.MOD_ID in disabled:
        return "disabled"
    if auto:
        try:
            on = B.get("mods_watchdog", True)
        except Exception:
            on = True
        if on is False:
            return "watchdog_off"
    return None


def _default_mod_starter() -> bool:
    import mod_host                              # live only (the real settings_manager is in place)
    m = mod_host.find(cm.MOD_ID)
    return bool(m is not None and mod_host.ensure_running(m))


def _run_mod_start() -> bool:
    """Blocks (a worker thread / the threadpool): start the mod, poll it at once. One start at a time."""
    global _mod_start_busy
    with _mod_start_lock:
        if B.mod is not None and B.mod.ping():
            ok = True
        else:
            try:
                ok = bool((MOD_STARTER or _default_mod_starter)())
            except Exception:
                ok = False
        _mod_start_busy = False
    if B.rt is not None:
        B.rt.wake()
    return ok


@app.post("/api/mod/start")
def mod_start(body: dict = Body(default={})):
    """{auto?}: start the chains mod in the background when it is down - non-blocking, {ok, started, reason?}.
    auto=true (the web saw mod_up=false by itself) also honours settings mods_watchdog; a click (auto false) only
    mods_disabled. Already up / a start running -> started false."""
    global _mod_start_busy
    if not live():
        return {"ok": True, "mock": True, "started": False}
    why = _mod_start_block(bool((body or {}).get("auto")))
    if why:
        return {"ok": False, "started": False, "reason": why}
    if B.rt.mod_up:
        return {"ok": True, "started": False, "up": True}
    with _mod_start_lock:
        if _mod_start_busy:
            return {"ok": True, "started": False, "busy": True}
        _mod_start_busy = True
    threading.Thread(target=_run_mod_start, daemon=True, name="webui-mod-start").start()
    return {"ok": True, "started": True}


@app.post("/api/mod/show_tk")
def show_tk():
    """"Старый вид": the mod's Tk window (live). The mod is down -> started first (blocks up to ~10 s), 503 only
    when it is switched off (mods_disabled) or does not come up."""
    if not live():
        return {"ok": True, "mock": True}
    if not B.rt.mod_up and not (B.mod and B.mod.ping()):
        if _mod_start_block(False):
            raise HTTPException(503, "служба Цепочек выключена (Моды)")
        if not _run_mod_start():
            raise HTTPException(503, "служба Цепочек не запущена и не запускается")
    return {"ok": B.mod.show_tk()}


@app.post("/api/main")
def show_main():
    """"⌂ vless2socks": bring up the main window (host IPC SHOW); live only."""
    if not live():
        return {"ok": True, "mock": True}
    try:
        from vless2socks.ipc_server import request_show_running_instance
        return {"ok": bool(request_show_running_instance())}
    except Exception as e:
        raise HTTPException(503, f"vless2socks не отвечает: {type(e).__name__}")


@app.post("/api/window/chains")
def popout_chains():
    """"⧉ Открыть в отдельном окне" (16.11.2026): the Цепочки view alone in its own native window - app_window
    --app chains (host_web.launch.open_chains_webui; single instance: an open / hidden one is brought up). Live only:
    the sandbox (tests, demo) never starts a window."""
    if not live():
        return {"ok": True, "mock": True}
    try:
        from host_web import launch as web_launch
        ok, msg = web_launch.open_chains_webui(None)
    except Exception as e:
        raise HTTPException(503, f"окно цепочек не открылось: {type(e).__name__}: {e}")
    if not ok:
        raise HTTPException(503, msg)
    return {"ok": True}


@app.post("/api/chains/{cid}/focus")
def focus(cid: str):
    """FOCUS cid: the Tk window shows and lights the chain (live)."""
    with _lock:
        Ctx().chain(cid)
    if not live():
        return {"ok": True, "mock": True}
    _need_mod()
    return {"ok": B.mod.focus(cid)}


@app.post("/api/nodes/stop")
def node_stop(body: dict = Body(...)):
    """{port} - hop menu "Остановить узел :port (тот же ключ WireGuard)": host NODE_STOP."""
    try:
        port = int(body.get("port"))
    except (TypeError, ValueError):
        raise HTTPException(422, "нужен port")
    if not live():
        B.rt.nodes_up = {k: v for k, v in B.rt.nodes_up.items()
                         if not any(n.get("sid") == k and n.get("port") == port for n in load_nodes())}
        return {"ok": True, "mock": True}
    reply = B.host.node_stop(port)
    if B.rt is not None:
        B.rt.nodes_at = 0.0
        B.rt.wake()
    if not reply or not reply.get("ok"):
        return {"ok": False, "error": str((reply or {}).get("error") or "vless2socks не ответил")}
    return {"ok": True}


# ⚙ "Удалить копии AmneziaWG"
def _dedupe_plan(ctx: Ctx) -> list:
    plan = cm.key_copies(ctx.nodes or [], ctx.data, ctx.apps)
    return [{k: g.get(k) for k in ("keep", "keep_name", "drop", "drop_names")} for g in plan]   # no key hashes


def _dedupe_text(plan: list) -> str:
    if not plan:
        return "копий AmneziaWG / WireGuard с одним ключом нет"
    lines = [f"Оставить «{g['keep_name']}», удалить: " + ", ".join(g.get("drop_names") or []) for g in plan]
    return "Прокси с одним приватным ключом выбивают друг друга.\n" + "\n".join(lines)


@app.get("/api/dedupe_awg")
def dedupe_preview():
    with _lock:
        ctx = Ctx()
        plan = _dedupe_plan(ctx)
        return {"plan": plan, "text": _dedupe_text(plan), "host_up": host_up() if live() else None}


@app.post("/api/dedupe_awg")
def dedupe_run():
    """ChainsConsole.dedupe_awg without the question (the UI asked): copies -> keepers in "chains" and "apps"
    (stored merged), then host NODE_DELETE of the copies."""
    with _lock:
        ctx = Ctx()
        if live() and not host_up():
            raise HTTPException(503, "vless2socks не отвечает: список узлов недоступен")
        plan = cm.key_copies(ctx.nodes or [], ctx.data, ctx.apps)
        if not plan:
            return {"ok": True, "plan": [], "refs": 0, "app_refs": 0, "deleted": [], "refused": [],
                    "text": _dedupe_text([])}
        drop = [sid for g in plan for sid in g["drop"]]
        mapping = cm.copies_mapping(plan)
        refs = cm.replace_node_refs(ctx.data, mapping)
        if refs:
            ctx.save()
        app_refs = cm.replace_app_refs(ctx.apps, mapping)
        if app_refs:
            ctx.save_apps()
    if not live():
        return {"ok": True, "mock": True, "plan": _dedupe_plan(ctx), "refs": refs, "app_refs": app_refs,
                "deleted": [], "refused": [], "text": "прототип: узлы не удаляются"}
    res = B.host.node_delete(list(drop))
    B.rt.nodes_at = 0.0
    B.rt.wake()
    if not isinstance(res, dict) or not res.get("ok"):
        err = "vless2socks не поддерживает удаление" if isinstance(res, dict) and res.get("old") else \
            str((res or {}).get("error") or "vless2socks не ответил")
        return {"ok": False, "refs": refs, "app_refs": app_refs, "error": err, "deleted": [], "refused": []}
    refused = [{"sid": str(r.get("sid") or ""), "reason": str(r.get("reason") or "")}
               for r in res.get("refused") or [] if isinstance(r, dict)]
    deleted = [str(x) for x in res.get("deleted") or []]
    return {"ok": True, "refs": refs, "app_refs": app_refs, "deleted": deleted, "refused": refused,
            "text": f"удалено копий: {len(deleted)}" + (f", отказано: {len(refused)}" if refused else "")}


# failover sub-chains
@app.get("/api/chains/{cid}/subs")
def subs(cid: str):
    with _lock:
        ctx = Ctx()
        return ctx.out(cid)["units"]


@app.post("/api/chains/{cid}/subs")
def add_sub(cid: str):
    with _lock:
        ctx = Ctx()
        try:
            chains_failover.add_sub(ctx.chain(cid), ctx.nodes, ctx.apps, ctx.data)
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.delete("/api/chains/{cid}/subs/{uid}")
def remove_sub(cid: str, uid: str):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not chains_failover.remove_sub(c, uid):
            raise conflict("нельзя удалить эту единицу")
        ctx.save()
        return ctx.out(cid)


@app.get("/api/chains/{cid}/units/{uid}")
def unit_view(cid: str, uid: str):
    """The chain as failover unit `uid` sees it (the chain page "сабцепочка N · настройка", 17.11.2026): hop 1 - the
    unit's own, hops 2..N shared; + "unit". The hop endpoints with `?unit=uid` edit hop 1 of that unit."""
    with _lock:
        ctx = Ctx()
        return unit_view_json(ctx.chain(cid), uid, ctx.data, ctx.nodes, ctx.apps)


@app.patch("/api/chains/{cid}/units/{uid}")
def patch_unit(cid: str, uid: str, body: dict = Body(...)):
    """Hop 1 of failover unit `uid` (the main one - hop 1 of the chain) in one call: {ref?, type?, lock?, socket?,
    fast?, auto?, set_ids?} - the same rules as PUT / PATCH / .../auto / .../sets of hop 0 (they run on the unit's
    copy of the chain). The unit's view (unit_view_json); the mod restarts the unit as after any hop edit."""
    with _lock:
        ctx = Ctx(uid)
        c, h = ctx.hop_at(cid, 0)
        if body.get("ref"):
            _replace(ctx, c, 0, _hop_body({"kind": "proxy", "ref": body["ref"]}))
            h = c["hops"][0]
        _patch_hop(ctx, c, h, 0, {k: body[k] for k in ("type", "lock", "socket", "fast") if k in body})
        if "set_ids" in body:
            _hop_sets(ctx, c, 0, list(body.get("set_ids") or []))
        if "auto" in body:
            _hop_auto(c, c["hops"][0], 0, {"on": body["auto"]})
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/units/{uid}/promote")
def promote_unit(cid: str, uid: str):
    """"★ сделать основной": sub-chain `uid` becomes the main unit (its hop 1 - hop 1 of the chain), the main one
    becomes that sub-chain at its place (chains_failover.promote); hops 2..N unchanged. Saved as any hop edit -
    the mod re-applies the chain and its front goes to the new main unit (ChainsUnits._keep). The chain."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        try:
            chains_failover.promote(c, uid)
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/standard")
def standard(cid: str, body: dict = Body(...)):
    """{on} - "Стандартная отказоустойчивость"."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        try:
            if body.get("on"):
                chains_failover.apply_standard(ctx.data, c, ctx.nodes, ctx.apps)
            else:
                chains_failover.clear_standard(c)
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


# selection mode
@app.get("/api/select/system_profile")
def select_sp():
    with _lock:
        ctx = Ctx()
        return {"ids": cm.system_profile_chains(ctx.data, ctx.nodes, ctx.apps)}


@app.post("/api/select/standard")
def select_standard(body: dict = Body(...)):
    """{ids:[cid]} - "Включить Стандарт. отказоустойчивость" for the selected chains."""
    with _lock:
        ctx = Ctx()
        out: dict = {"ok": [], "skip": [], "fail": []}
        for cid in body.get("ids") or []:
            c = cm.find(ctx.data, cid)
            if c is None:
                continue
            if chains_failover.is_standard(c):
                out["skip"].append(cid)
                continue
            snap = copy.deepcopy(c)
            try:
                chains_failover.apply_standard(ctx.data, c, ctx.nodes, ctx.apps)
                out["ok"].append(cid)
            except ValueError as e:
                c.clear()
                c.update(snap)
                out["fail"].append({"id": cid, "reason": str(e)})
        if out["ok"]:
            ctx.save()
        return out


# favorites sets
@app.get("/api/sets")
def get_sets():
    with _lock:
        ctx = Ctx()
        return sets_json(ctx.data, ctx.nodes)


@app.post("/api/sets")
def create_set(body: dict = Body(...)):
    """{name, types:[...], proxies:[sid]}."""
    with _lock:
        ctx = Ctx()
        types = body.get("types") or ([body["type"]] if body.get("type") else [])
        try:
            s = cm.new_set(ctx.data, str(body.get("name") or ""), types, body.get("proxies") or [], types=types)
        except ValueError as e:
            raise HTTPException(422, str(e))
        sid = s["id"]
        ctx.save()
        return next(x for x in sets_json(ctx.data, ctx.nodes) if x["id"] == sid)


@app.put("/api/sets/{set_id}")
def put_set(set_id: str, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        try:
            cm.update_set(ctx.data, set_id, body.get("name"), body.get("proxies"), body.get("types"))
        except ValueError as e:
            raise HTTPException(422, str(e))
        cm.sync_sets(ctx.data, ctx.nodes)
        ctx.save()
        return next(x for x in sets_json(ctx.data, ctx.nodes) if x["id"] == set_id)


@app.delete("/api/sets/{set_id}")
def delete_set(set_id: str):
    with _lock:
        ctx = Ctx()
        try:
            n = cm.remove_set(ctx.data, set_id)
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return {"ok": True, "unbound_hops": n}


# settings ⚙
@app.get("/api/settings/failover")
def get_failover():
    with _lock:
        ctx = Ctx()
        return {"sets": cm.failover_sets(ctx.data)}


@app.put("/api/settings/failover")
def put_failover(body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        try:
            ids = cm.set_failover_sets(ctx.data, body.get("sets") or [])
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        return {"sets": ids}


@app.get("/api/settings/parallel_main_default")
def get_parallel_main_default():
    """⚙ "Главный ∥ мост по умолчанию": settings "parallel_main_default" -> {enabled}."""
    with _lock:
        return {"enabled": parallel_default()}


@app.put("/api/settings/parallel_main_default")
def put_parallel_main_default(body: dict = Body(...)):
    """{enabled: bool} - settings "parallel_main_default": "Главный ∥ мост" of the service On-Bridge chains without
    their own "parallel_main" (an explicit true / false of a chain wins). 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with _lock:
        if parallel_default() != body["enabled"]:
            B.set_(PARALLEL_DEFAULT_KEY, body["enabled"])
            after_write()
        return {"enabled": parallel_default()}


@app.get("/api/settings/parallel_nodes")
def get_parallel_nodes():
    """⚙ "Резервный узел": settings "parallel_nodes" -> {enabled} (no key - true)."""
    with _lock:
        return {"enabled": parallel_nodes()}


@app.put("/api/settings/parallel_nodes")
def put_parallel_nodes(body: dict = Body(...)):
    """{enabled: bool} - settings "parallel_nodes" ("Резервный узел", as the main node switch): off - the parallel
    reserve nodes stay stored but the chains mod runs none (each such chain restarts once without its levels), "＋"
    is hidden and POST .../parallel answers 409; on - they run again. 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with _lock:
        if parallel_nodes() != body["enabled"]:
            B.set_(PARALLEL_NODES_KEY, body["enabled"])
            after_write()
        # the reserve node (18.11.2026): on - made now when there is none (the old pool migrates) and started; off -
        # the mod stops it (chains_model.needed), the list hides it, it stays stored
        ctx = Ctx()
        rc = ensure_reserve(ctx) if body["enabled"] else reserve_chain_of(ctx.data)
        _mock_switch(rc, body["enabled"])
        # "Резервный узел 2" rides the same general switch (its own one stays as stored)
        on2 = slot_on(2)
        rc2 = ensure_reserve(Ctx(), slot=2) if on2 else reserve_chain_of(ctx.data, 2)
        _mock_switch(rc2, on2)
        _resync_dual_awg_mains(Ctx())
        return {"enabled": parallel_nodes()}


def _resync_dual_awg_mains(ctx: "Ctx") -> None:
    """When Reserve 1/2 availability changes, keep Main 1/2 in `dual_awg` synced (carrier hops vs 1-hop fallback)."""
    apply_mode = getattr(cm, "apply_system_tun_mode", None)
    if not callable(apply_mode):
        return
    st = systun_settings()
    changed = False
    updated: list[dict] = []
    for slot, mkey, en_k, ex_k in (
        (1, "mode", "entry_sets", "exit_sets"),
        (2, "mode2", "entry_sets2", "exit_sets2"),
    ):
        if st.get(mkey) != "dual_awg":
            continue
        mc = systun_chain(ctx.data, slot=slot)
        if mc is None:
            continue
        try:
            if apply_mode(
                ctx.data, mc, ctx.nodes,
                mode="dual_awg",
                entry_sets=st.get(en_k) or [],
                exit_sets=st.get(ex_k) or [],
                slot=slot,
            ):
                changed = True
                updated.append(mc)
        except Exception as exc:  # noqa: BLE001
            log.warning("_resync_dual_awg_mains(slot=%s) failed: %s", slot, exc)
    if changed:
        ctx.save()
        if not live():
            for mc in updated:
                if mc.get("hops") and B.rt.rt(mc)["state"] in ("up", "starting"):
                    B.rt.set_up(mc["id"], mc)


def _mock_switch(rc: Optional[dict], on: bool) -> None:
    """Sandbox: start (on, has hops, down) / stop (off) a reserve node chain as the mod would."""
    if rc is None or live():
        return
    if on and rc.get("hops"):
        if B.rt.rt(rc)["state"] == "down":
            B.rt.start_chain(rc["id"], rc)
    elif not on:
        B.rt.stop_chain(rc["id"], rc)


@app.get("/api/settings/reserve2")
def get_reserve2_setting():
    """⚙ "Резервный узел 2": settings "reserve2" "enabled" as stored -> {enabled} (no key - false)."""
    with _lock:
        return {"enabled": reserve2_settings()["enabled"]}


@app.put("/api/settings/reserve2")
def put_reserve2_setting(body: dict = Body(...)):
    """{enabled: bool} - settings "reserve2" "enabled" ("Резервный узел 2", RESERVE2_DONOR_CONTRACT.md 1.2): on - the
    chain is made when there is none (its port allocated) and started while "parallel_nodes" is on too; off - stopped
    and hidden, never removed. -> {enabled} (stored). 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with _lock:
        cur = reserve2_settings()
        if cur["enabled"] != body["enabled"]:
            raw2 = B.get(RESERVE2_KEY, None)
            stored2 = dict(raw2) if isinstance(raw2, dict) else {}
            stored2.update(enabled=body["enabled"], default_all=cur["default_all"])
            B.set_(RESERVE2_KEY, stored2)
            after_write()
        ctx = Ctx()
        on2 = slot_on(2)
        rc2 = ensure_reserve(ctx, slot=2) if on2 else reserve_chain_of(ctx.data, 2)
        _mock_switch(rc2, on2)
        _resync_dual_awg_mains(Ctx())
        return {"enabled": reserve2_settings()["enabled"]}


@app.get("/api/settings/donor_nodes")
def get_donor_nodes():
    """⚙ "Донор прокси вне очереди": settings "donor_nodes" -> {enabled} (no key - true)."""
    with _lock:
        return {"enabled": donor_nodes()}


@app.put("/api/settings/donor_nodes")
def put_donor_nodes(body: dict = Body(...)):
    """{enabled: bool} - settings "donor_nodes" (RESERVE2_DONOR_CONTRACT.md 2.1): off - the chains mod releases every
    donor (sandbox: the mock drops them). 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with _lock:
        if donor_nodes() != body["enabled"]:
            B.set_(DONOR_KEY, body["enabled"])
            after_write()
        if not body["enabled"] and isinstance(B.rt, rtm.MockRuntime):
            B.rt.donors.clear()
        return {"enabled": donor_nodes()}


@app.get("/api/settings/main_reserve_shared_vless")
def get_main_reserve_shared_vless():
    """⚙ "Общие VLESS-прокси Главного и Резервного узла": settings "main_reserve_shared_vless" -> {enabled} (no key - true)."""
    with _lock:
        return {"enabled": main_reserve_shared_vless()}


@app.put("/api/settings/main_reserve_shared_vless")
def put_main_reserve_shared_vless(body: dict = Body(...)):
    """{enabled: bool} - settings "main_reserve_shared_vless" (SHARED_VLESS_MAIN_RESERVE_CONTRACT.md): allow Main and
    Reserve nodes (System TUN, Р1, Р2) to share and gradually converge on working VLESS proxies. 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with _lock:
        if main_reserve_shared_vless() != body["enabled"]:
            B.set_(SHARED_VLESS_KEY, body["enabled"])
            after_write()
        return {"enabled": main_reserve_shared_vless()}


@app.get("/api/settings/tun_allow_tethering_adapters")
def get_tun_allow_tethering_adapters():
    """⚙ System TUN: settings "tun_allow_tethering_adapters" -> {enabled} (no key - false)."""
    with _lock:
        return {"enabled": tun_tethering_enabled()}


@app.put("/api/settings/tun_allow_tethering_adapters")
def put_tun_allow_tethering_adapters(body: dict = Body(...)):
    """{enabled: bool} - settings "tun_allow_tethering_adapters": allow System TUN to route via USB/Wi-Fi tethering
    adapters. 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    enabled = body["enabled"]
    with _lock:
        if tun_tethering_enabled() != enabled:
            B.set_(TUN_TETHERING_KEY, enabled)
            after_write()
        should_retry = live() and enabled and bool(systun_settings()["enabled"]) and systun_tun_state() == "stopped"
        res = tun_tethering_enabled()
    if should_retry:
        try:
            from main_ui import ctx as mctx
            mctx.host().call("settings.system_tun_retry", {"force_tick": True})
        except Exception:                        # noqa: BLE001 - never 500 on host unreachable / old
            pass
    return {"enabled": res}


# ── ⚙ "Скорость проверок" (speed presets of the chains mod, 19.11.2026; vless2socks/chain_speed.py) ──
from vless2socks import chain_speed  # noqa: E402

SPEED_KEY = chain_speed.KEY
_SPEED_RUNNING: dict = {}              # sandbox: {"preset": id the mock xrays run with} (in memory)


def speed_preset() -> str:
    """settings "chains_speed_preset" through B.get (unknown / missing - "max")."""
    try:
        return chain_speed.normalize(B.get(SPEED_KEY, chain_speed.DEFAULT))
    except Exception:                    # noqa: BLE001
        return chain_speed.DEFAULT


def _chains_runtime_dir() -> Path:
    """runtime/mods/chains of the live app (the configs of the running chain xrays)."""
    try:
        import mod_host
        return Path(mod_host.runtime_dir(cm.MOD_ID))
    except Exception:                    # noqa: BLE001
        return PROJECT / "runtime" / "mods" / str(getattr(cm, "MOD_ID", "chains"))


def _speed_stale(pid: str) -> list:
    """Ids of the running chains whose xray still has another preset's observatory interval. Live - the configs of
    runtime/mods/chains (only the observatory fields are read); sandbox - every running mock chain while the preset
    differs from the one the mock "started" them with."""
    if live():
        return chain_speed.stale_chains(_chains_runtime_dir(), chain_speed.PRESETS[pid])
    running = _SPEED_RUNNING.setdefault("preset", pid)
    if running == pid:
        return []
    out = []
    for c in load_data().get("chains") or []:
        try:
            if rt_of(c)["state"] in ("up", "starting"):
                out.append(str(c["id"]))
        except Exception:                # noqa: BLE001
            continue
    return out


def speed_json() -> dict:
    pid = speed_preset()
    stale = _speed_stale(pid)
    return {"preset": pid, "default": chain_speed.DEFAULT, "presets": chain_speed.presets_json(),
            "pending_restart": bool(stale), "stale": stale}


@app.get("/api/settings/chains_speed")
def get_chains_speed():
    """⚙ "Скорость проверок": the stored preset, every preset with its intervals and summary, pending_restart."""
    with _lock:
        return speed_json()


@app.put("/api/settings/chains_speed")
def put_chains_speed(body: dict = Body(...)):
    """{preset: "max"|"fast"|"eco"|"min"} - settings "chains_speed_preset". The probe cadences / the watcher step
    follow at once (the mod re-reads it, REFRESH); the observatory intervals - at the next start of each xray (see
    pending_restart, POST .../apply). 422 - unknown preset."""
    pid = body.get("preset") if isinstance(body, dict) else None
    if not isinstance(pid, str) or pid not in chain_speed.PRESETS:
        raise HTTPException(422, "preset: " + " / ".join(chain_speed.ORDER))
    with _lock:
        if not live():
            _SPEED_RUNNING.setdefault("preset", speed_preset())
        if speed_preset() != pid:
            B.set_(SPEED_KEY, pid)
            chain_speed.invalidate()
            after_write()
        return speed_json()


@app.post("/api/settings/chains_speed/apply")
def apply_chains_speed():
    """"Применить сейчас": the chain xrays with another preset's observatory start again (the chains mod's RESTART -
    the plain chain / the front and its units; their connections drop for a moment). -> GET + {restarted: [cid]}.
    503 - the chains mod is down; 409 - an older mod without RESTART (restart the mod)."""
    with _lock:
        pid = speed_preset()
        stale = _speed_stale(pid)
        if not live():
            _SPEED_RUNNING["preset"] = pid
            return dict(speed_json(), restarted=stale)
    if not stale:
        return dict(speed_json(), restarted=[])
    if B.mod is None:
        raise ModError("нет клиента")
    reply = B.mod.restart(stale)
    if not reply.get("ok"):
        if reply.get("error") == "unknown verb":
            raise HTTPException(409, "служба Цепочек старой версии: перезапустите мод, чтобы применить сейчас")
        raise HTTPException(409, str(reply.get("error") or "служба Цепочек не перезапустила цепочки"))
    if B.rt is not None:
        B.rt.wake()
    with _lock:
        return dict(speed_json(), restarted=list(reply.get("queued") or []))


@app.get("/api/donors")
def get_donors():
    """Every donor held now: {enabled, hold_s, release_s, rows: [DonorRow + {cid, name}]}."""
    B.rt.ensure_fresh()
    with _lock:
        data, nodes = load_data(), load_nodes()
        ids = _systun_raw_ids()
        rows = []
        for c in data.get("chains", []):
            if not donor_recipient(c, ids):
                continue
            for d in sorted(donor_map(c, rt_of(c), nodes, ids).values(), key=lambda d: (d["hop"], d["unit"] or "")):
                rows.append(dict(d, cid=c["id"], name=c.get("name") or c["id"]))
        return {"enabled": donor_nodes(), "hold_s": float(getattr(cm, "DONOR_HOLD_S", 6.0)),
                "release_s": float(getattr(cm, "DONOR_RELEASE_S", 60.0)), "rows": rows}


# ── the card "Резервный узел" (decision of the user 18.11.2026): the global pool of reserve nodes ──
def _applied_state(rows: list[dict], via: str, sid: str = RESERVE_ID) -> str:
    """The state of a level's reserve for GET /api/reserve applied[]: "active" - a reserve carries the level now (the
    member `sid` - "@reserve" / "@reserve2" - for via reserve / pool), "dead" - that reserve (every reserve for via
    own) is dead, else "standby"."""
    mine = [r for r in rows if r.get("sid") == sid] if via != "own" else list(rows)
    if any(r.get("in_use") is True for r in mine):
        return "active"
    if mine and all(r.get("status") == "dead" for r in mine):
        return "dead"
    return "standby"


def _slot_arg(n: Any) -> int:
    """?n= / body "n" of /api/reserve: 1 (none) or 2; else 422."""
    if n is None or n == "":
        return 1
    if isinstance(n, bool):
        raise HTTPException(422, N_BAD)
    try:
        k = int(n)
    except (TypeError, ValueError):
        raise HTTPException(422, N_BAD)
    if k not in RESERVE_SLOTS or str(n).strip() not in ("1", "2"):
        raise HTTPException(422, N_BAD)
    return k


def reserve_json(ctx: "Ctx", n: int = 1) -> dict:
    """GET /api/reserve (RESERVE_CHAIN_CONTRACT.md): {chain: cid|null, enabled (settings "parallel_nodes"),
    default_all, mode "failover", name, port, state, applied: [{cid, name, hop, unit, via own|pool|reserve, state
    standby|active|dead, label, role, sids, labels}]} - every level (and every failover unit's hop 1) that has a
    reserve: via "reserve" - "@reserve" in its own list, "pool" - "@reserve" by "default_all", "own" - only its own
    reserve proxies. `n` 2 - "Резервный узел 2" ("@reserve2", settings "reserve2"; via "own" - any other reserve,
    "@reserve" too); + n, sid, donors (the DonorRows the reserve chain holds)."""
    pool = reserve_pool()
    data = ctx.data
    rsvs = reserve_infos(data)
    rsv = rsvs.get(n)
    sid_n = reserve_id(n)
    applied = []
    for c in data.get("chains", []):
        if reserve_slot(c) == n:
            continue
        rt = rt_of(c)
        cj_hops = c.get("hops") or []
        plevels = pool_levels_of(c, ctx.nodes, ctx.apps, pool, data=data)
        front = chain_front_runs(c)
        units = chains_failover.units(c) if chains_failover.has_subs(c) else []
        for i, h in enumerate(cj_hops):
            p = rt["hops"][i] if i < len(rt.get("hops") or []) else {}
            places = [(None, h, p, plevels.get(i))]
            if i == 0 and units:                 # hop 1 of a chain with failover units: one row per unit
                places = []
                for u in units:
                    uc = c if u["main"] else chains_failover.unit_chain(c, u["id"])
                    r = (rt.get("units") or {}).get(u["id"]) or {}
                    pu = p if (rt.get("mock") or r.get("active")) else {}
                    places.append((u["id"], (uc.get("hops") or [{}])[0], pu,
                                   pool_levels_of(uc, ctx.nodes, ctx.apps, pool, data=data).get(0)))
            for uid, hh, pp, lv in places:
                own = cm.hop_parallel(hh)
                sids = own or list(lv or [])
                if not sids:
                    continue
                via = "reserve" if sid_n in own else "own" if own or sid_n not in (lv or []) else "pool"
                rows = parallel_json(hh, ctx.nodes, ctx.apps, pp or {}, chain_parallel_problem(c, i, front), lv, rsvs,
                                     data=data)
                applied.append({"cid": c["id"], "name": c.get("name") or c["id"], "hop": i, "index": i,
                                "unit": uid, "via": via, "state": _applied_state(rows, via, sid_n),
                                "role": cm.role(i, len(cj_hops)), "label": cm.hop_title(hh, ctx.nodes, ctx.apps),
                                "sids": sids, "labels": [r["label"] for r in rows],
                                "source": "pool" if via == "pool" else "own", "carrier": par_carrier(pp or {})})
    rc = reserve_chain_of(data, n)
    donors = []
    if rc is not None:
        try:
            donors = sorted(donor_map(rc, rt_of(rc), ctx.nodes).values(), key=lambda d: (d["hop"], d["unit"] or ""))
        except Exception:                        # noqa: BLE001
            donors = []
    default_all = bool(pool["default_all"]) if n == 1 else reserve2_settings()["default_all"]
    rm = reserve_mode_settings(n)
    return {"chain": (rsv or {}).get("cid"), "enabled": slot_on(n), "default_all": default_all,
            "mode": "failover", "chain_mode": rm["mode"], "entry_sets": list(rm["entry_sets"]),
            "exit_sets": list(rm["exit_sets"]), "mode_info": _reserve_mode_info(data, ctx.nodes, n, rm),
            "name": (rsv or {}).get("name") or reserve_name(n), "port": (rsv or {}).get("port"),
            "state": (rsv or {}).get("state"), "max_level": MAX_PARALLEL, "applied": applied,
            "n": n, "sid": sid_n, "donors": donors}


@app.get("/api/reserve")
def get_reserve(n: Optional[str] = None):
    """The block "Резервный узел" of the reserve chain's detail: its chain, mode, "default_all" and where it is
    applied (reserve_json); `?n=2` - "Резервный узел 2". 422 - n not 1 / 2."""
    k = _slot_arg(n)
    B.rt.ensure_fresh()
    with _lock:
        return reserve_json(Ctx(), k)


@app.put("/api/reserve")
def put_reserve(body: dict = Body(...), n: Optional[str] = None):
    """{default_all?: bool, chain_mode?: manual|triple_vless_awg|triple_awg_awg|dual_awg_dual_awg,
    entry_sets?: [str], exit_sets?: [str]} -> settings "reserve_pool" (n=1) / "reserve2" (n=2) -> reserve_json.
    422 - bad value or the old pool fields (nodes / auto: the pool became the reserve chain)."""
    if not isinstance(body, dict):
        raise HTTPException(422, "ожидается объект")
    if "nodes" in body or "auto" in body:
        raise HTTPException(422, "пул резервных узлов заменён цепочкой «Резервный узел»: меняйте её звенья и сабцепочки")
    if "default_all" in body and not isinstance(body["default_all"], bool):
        raise HTTPException(422, "default_all: true или false")
    req_mode = _parse_systun_mode(body["chain_mode"], "chain_mode") if "chain_mode" in body else None
    req_entry_sets = _parse_systun_sets(body["entry_sets"], "entry_sets") if "entry_sets" in body else None
    req_exit_sets = _parse_systun_sets(body["exit_sets"], "exit_sets") if "exit_sets" in body else None
    k = _slot_arg(n)
    mode_changed = False
    rc_id: Optional[str] = None
    apply_warnings: list[str] = []
    with _lock:
        cur_rm = reserve_mode_settings(k)
        new_mode = cur_rm["mode"] if req_mode is None else req_mode
        new_en = cur_rm["entry_sets"] if req_entry_sets is None else req_entry_sets
        new_ex = cur_rm["exit_sets"] if req_exit_sets is None else req_exit_sets
        mode_changed = (new_mode != cur_rm["mode"] or new_en != cur_rm["entry_sets"] or new_ex != cur_rm["exit_sets"])
        if k == 2:                                   # "Резервный узел 2": settings "reserve2"
            cur2 = reserve2_settings()
            raw2 = B.get(RESERVE2_KEY, None)
            stored2 = dict(raw2) if isinstance(raw2, dict) else {}
            new_def = cur2["default_all"] if "default_all" not in body else body["default_all"]
            if cur2["default_all"] != new_def or mode_changed:
                stored2.update(
                    enabled=cur2["enabled"],
                    default_all=new_def,
                    mode=new_mode,
                    entry_sets=new_en,
                    exit_sets=new_ex,
                )
                B.set_(RESERVE2_KEY, stored2)
                after_write()
        else:                                        # "Резервный узел": settings "reserve_pool"
            cur = reserve_pool()
            raw1 = B.get(RESERVE_POOL_KEY, None)
            stored1 = dict(raw1) if isinstance(raw1, dict) else {}
            new_def = bool(cur["default_all"]) if "default_all" not in body else body["default_all"]
            if bool(cur["default_all"]) != new_def or mode_changed:
                stored1.update(
                    nodes=list(cur["nodes"]),
                    auto=bool(cur["auto"]),
                    default_all=new_def,
                    mode=new_mode,
                    entry_sets=new_en,
                    exit_sets=new_ex,
                )
                B.set_(RESERVE_POOL_KEY, stored1)
                after_write()
        ctx = Ctx()
        rc = reserve_chain_of(ctx.data, k)
        if mode_changed:
            if rc is None and slot_on(k):
                try:
                    rc = ensure_reserve(ctx, slot=k)
                except Exception as exc:             # noqa: BLE001
                    log.warning("put_reserve(slot=%s): ensure_reserve failed: %s", k, exc)
                    apply_warnings.append(f"Не удалось создать резервную цепочку ({exc})")
            elif rc is not None:
                apply_fn = getattr(cm, "apply_reserve_mode", None)
                if callable(apply_fn):
                    try:
                        if apply_fn(
                            ctx.data, rc, ctx.nodes, mode=new_mode, entry_sets=new_en, exit_sets=new_ex, slot=k,
                        ):
                            ctx.save()
                            rc = reserve_chain_of(ctx.data, k)
                    except Exception as exc:         # noqa: BLE001
                        log.warning("put_reserve(slot=%s): apply_reserve_mode(%s) failed: %s", k, new_mode, exc)
                        apply_warnings.append(f"Не удалось применить режим {new_mode} ({exc})")
            if not live() and rc is not None and slot_on(k) and rc.get("hops"):
                B.rt.set_up(rc["id"], rc)
        rc_id = rc["id"] if rc is not None else None
        res = reserve_json(Ctx(), k)
    if live() and mode_changed and rc_id and slot_on(k):
        mod = getattr(B.rt, "client", None) or B.mod
        if mod is not None:
            try:
                mod.refresh()
                mod.restart([rc_id])
            except Exception as exc:                 # noqa: BLE001
                log.warning("put_reserve(slot=%s): mod.restart(%s) failed: %s", k, rc_id, exc)
                apply_warnings.append(f"Не удалось перезапустить резервный узел ({exc})")
    if apply_warnings:
        res["apply_warnings"] = apply_warnings
    return res


def _apply_body(body: Any) -> tuple[str, Optional[int], Optional[str]]:
    if not isinstance(body, dict):
        raise HTTPException(422, "ожидается объект {cid, hop?, unit?}")
    cid = str(body.get("cid") or "")
    hop = body.get("hop", body.get("index"))
    if hop is not None and (not isinstance(hop, int) or isinstance(hop, bool)):
        raise HTTPException(422, "hop: номер звена (с 0) или null")
    unit = body.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise HTTPException(422, "unit: id единицы или null")
    return cid, hop, (unit or None)


def _reserve_apply(body: Any, add: bool, n: Optional[str] = None) -> dict:
    cid, hop, unit = _apply_body(body)
    k = _slot_arg(n if n not in (None, "") else body.get("n"))
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if add:
            if not parallel_nodes():
                raise conflict(cm.PAR_OFF)
            if k == 2 and not slot_on(2):
                raise conflict(reserve_text(2, "off"))
            if reserve_slot(c) == k:
                raise conflict(reserve_text(k, "self"))
            if reserve_chain_of(ctx.data, k) is None:
                raise conflict(reserve_text(k, "none"))
        kw = rsv_kw(ctx.data, cm.apply_reserve)
        if k == 2:
            if not _accepts(cm.apply_reserve, "slot"):
                raise conflict(reserve_text(2, "none"))
            kw["slot"] = 2
        try:
            done, skipped = cm.apply_reserve(c, hop, unit, add=add, front=chain_front_runs(c), **_par_kw(), **kw)
        except IndexError:
            raise HTTPException(404, f"нет звена {hop}")
        except KeyError:
            raise HTTPException(404, f"нет единицы {unit}")
        if done:
            ctx.save()
        return {"applied": done, "skipped": skipped, "chain": ctx.out(cid), "reserve": reserve_json(Ctx(), k)}


@app.post("/api/reserve/apply")
def post_reserve_apply(body: dict = Body(...), n: Optional[str] = None):
    """{cid, hop?: int | null, unit?: str | null} - "Применить": "@reserve" (the chain "Резервный узел") becomes an OWN
    reserve of hop `hop` of chain `cid` (`unit` - hop 1 of that failover unit; neither - every hop AND every unit's
    hop 1), next to the reserves it has (at most 3 per level). -> {applied: [{hop, unit}], skipped: [{hop, unit,
    reason}], chain, reserve}. 404 - no chain / hop / unit; 409 - "Резервный узел" off / the reserve chain itself / no
    reserve chain. `?n=2` (or "n" in the body; the query wins) - "@reserve2" ("Резервный узел 2")."""
    return _reserve_apply(body, True, n)


@app.delete("/api/reserve/apply")
def delete_reserve_apply(body: dict = Body(...), n: Optional[str] = None):
    """{cid, hop?, unit?} - "Снять": "@reserve" leaves those lists (the same targets as POST). -> {applied: [{hop,
    unit}] (removed), skipped: [{hop, unit, reason}], chain, reserve}. 404 - no chain / hop / unit. `?n=2` - of
    "@reserve2"."""
    return _reserve_apply(body, False, n)


@app.get("/api/settings/system_tun")
def get_system_tun():
    """⚙ "Главный узел — TUN на всю систему": settings "system_tun" + the main node chain (see GET /api/state)."""
    with _lock:
        _sb_probe_tick()
        ctx = Ctx()
        return systun_json(ctx.data, ctx.nodes, ctx.apps)


@app.post("/api/settings/system_tun/direct/refresh")
def post_system_tun_direct_refresh():
    """"Обновить прямые": the direct probe of every VLESS proxy starts in the background -> {direct_set (probing:
    true), direct_candidates}; poll GET /api/settings/system_tun (~2 s) until probing is false. Live - the host op
    settings.system_tun_direct_refresh (503 - vless2socks is down, 501 - it is older); sandbox - an imitation."""
    with _lock:
        if live():
            at = _probe_state()[1].get("at")
            d = _direct_host("settings.system_tun_direct_refresh")
            _LIVE_PROBE.update(since=time.time(), at=at)
            return _direct_reply(d, probing=True)
        if not callable(getattr(cm, "apply_direct_probe", None)):
            raise HTTPException(501, DIRECT_OLD_CORE)
        _sb_probe_tick()
        if not _SB_PROBE["until"]:
            _SB_PROBE["until"] = time.time() + SB_PROBE_S
        return _direct_reply()


@app.post("/api/settings/system_tun/direct")
def post_system_tun_direct(body: dict = Body(...)):
    """{sid} - the VLESS proxy joins the direct set by hand ("manual": a probe never removes it; an auto member
    becomes manual) -> {direct_set, direct_candidates}. 400 - no such proxy / not VLESS."""
    sid = str(body.get("sid") or "").strip() if isinstance(body, dict) else ""
    if not sid:
        raise HTTPException(400, "нужен sid узла")
    with _lock:
        if live():
            return _direct_reply(_direct_host("settings.system_tun_direct_add", sid=sid))
        add = getattr(cm, "direct_set_add", None)
        if not callable(add):
            raise HTTPException(501, DIRECT_OLD_CORE)
        ctx = Ctx()
        try:
            add(ctx.data, sid, ctx.nodes or [{"sid": ""}])
        except ValueError as e:
            raise HTTPException(400, str(e))
        _systun_ensure(ctx.data, ctx.nodes, systun_settings())
        ctx.save()
        return _direct_reply()


@app.delete("/api/settings/system_tun/direct/{sid}")
def delete_system_tun_direct(sid: str):
    """The proxy leaves the direct set (an auto one comes back when a later probe finds it alive) -> {direct_set,
    direct_candidates}. 404 - it is not in the set. The set got empty: direct_set.error = "нет узлов, работающих
    напрямую" (the main node and the TUN do not come up)."""
    with _lock:
        if live():
            return _direct_reply(_direct_host("settings.system_tun_direct_remove", sid=sid))
        rm = getattr(cm, "direct_set_remove", None)
        if not callable(rm):
            raise HTTPException(501, DIRECT_OLD_CORE)
        ctx = Ctx()
        if not rm(ctx.data, sid):
            raise HTTPException(404, DIRECT_NOT_MEMBER)
        _systun_ensure(ctx.data, ctx.nodes, systun_settings())
        ctx.save()
        return _direct_reply()


_SYSTUN_PUT_KEYS = {
    "enabled", "port", "tun_name", "main2_enabled", "port2", "tun_slot", "chains_slot",
    "mode", "entry_sets", "exit_sets", "mode2", "entry_sets2", "exit_sets2",
}


def _parse_systun_port(v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).strip().isdigit():
        raise HTTPException(422, SYSTUN_PORT_BAD)
    port = int(str(v).strip())
    if not SYSTUN_PORT_MIN <= port <= SYSTUN_PORT_MAX:
        raise HTTPException(422, SYSTUN_PORT_BAD)
    return port


def _parse_systun_slot(v: Any, field: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v not in (1, 2):
        raise HTTPException(422, f"{field}: 1 или 2")
    return v


def _parse_systun_mode(v: Any, field: str) -> str:
    if isinstance(v, str):
        s = v.strip().lower()
        s = _SYSTUN_MODE_ALIASES.get(s, s)
        if s in SYSTUN_MODES:
            return s
    raise HTTPException(422, f"{field}: одно из {', '.join(SYSTUN_MODES)}")


def _parse_systun_sets(v: Any, field: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise HTTPException(422, f"{field}: список строк")
    out: list[str] = []
    seen: set[str] = set()
    for item in v:
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


@app.put("/api/settings/system_tun")
def put_system_tun(body: dict = Body(...)):
    """{enabled?, port?, tun_name?, main2_enabled?, port2?, tun_slot?, chains_slot?,
    mode?, entry_sets?, exit_sets?, mode2?, entry_sets2?, exit_sets2?} - stored in settings "system_tun".
    422 - bad value/type, 409 - port conflict or selecting slot 2 while main2_enabled is false.
    Manages Main Node 1 ("service": "system_tun") and Main Node 2 ("service": "system_tun_2"), and independent
    role selection for system TUN (tun_slot) and chains (chains_slot)."""
    if not isinstance(body, dict) or not (_SYSTUN_PUT_KEYS & set(body)):
        raise HTTPException(422, "нужно хотя бы одно поле настройки system_tun")
    tun_slot_changed = False
    chains_slot_changed = False
    port2_changed = False
    main2_toggled_on = False
    main2_toggled_off = False
    slot1_mode_changed = False
    slot2_mode_changed = False
    c1_id: Optional[str] = None
    c2_id: Optional[str] = None
    affected_live_cids: list[str] = []
    apply_warnings: list[str] = []
    with _lock:
        ctx = Ctx()
        cur = systun_settings()
        new = dict(cur)
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise HTTPException(422, "enabled: true или false")
            new["enabled"] = body["enabled"]
        if "tun_name" in body:
            tn = body["tun_name"]
            if not isinstance(tn, str):
                raise HTTPException(422, "tun_name: строка")
            tn = tn.strip()
            if not tn or len(tn) > 32 or not all(ch.isalnum() or ch in "-_." for ch in tn):
                raise HTTPException(422, "tun_name: 1–32 символа (буквы, цифры, - _ .)")
            new["tun_name"] = tn
        if "main2_enabled" in body:
            if not isinstance(body["main2_enabled"], bool):
                raise HTTPException(422, "main2_enabled: true или false")
            new["main2_enabled"] = body["main2_enabled"]
        if "port" in body:
            new["port"] = _parse_systun_port(body["port"])
        if "port2" in body:
            new["port2"] = _parse_systun_port(body["port2"])
        if "mode" in body:
            new["mode"] = _parse_systun_mode(body["mode"], "mode")
        if "entry_sets" in body:
            new["entry_sets"] = _parse_systun_sets(body["entry_sets"], "entry_sets")
        if "exit_sets" in body:
            new["exit_sets"] = _parse_systun_sets(body["exit_sets"], "exit_sets")
        if "mode2" in body:
            new["mode2"] = _parse_systun_mode(body["mode2"], "mode2")
        if "entry_sets2" in body:
            new["entry_sets2"] = _parse_systun_sets(body["entry_sets2"], "entry_sets2")
        if "exit_sets2" in body:
            new["exit_sets2"] = _parse_systun_sets(body["exit_sets2"], "exit_sets2")
        req_tun_slot = _parse_systun_slot(body["tun_slot"], "tun_slot") if "tun_slot" in body else None
        req_chains_slot = _parse_systun_slot(body["chains_slot"], "chains_slot") if "chains_slot" in body else None

        if (req_tun_slot == 2 or req_chains_slot == 2) and not new["main2_enabled"]:
            raise conflict(SYSTUN2_ENABLE_FIRST)
        if not new["main2_enabled"]:
            new["tun_slot"] = 1
            new["chains_slot"] = 1
        else:
            if req_tun_slot is not None:
                new["tun_slot"] = req_tun_slot
            if req_chains_slot is not None:
                new["chains_slot"] = req_chains_slot

        # Port collision checks
        if "port2" in body:
            if {new["port2"], cm.http_port(new["port2"])} & {new["port"], cm.http_port(new["port"])}:
                raise conflict("Порт Главного узла 2 совпадает с портом Главного узла 1")
            if new["port2"] != cur["port2"]:
                c2_cur = systun_chain(ctx.data, slot=2)
                why = systun_port_problem(new["port2"], ctx.data, ctx.nodes,
                                          own=c2_cur["id"] if c2_cur else "", current=cur["port2"])
                if why:
                    raise conflict(why)
        if "port" in body:
            if new["main2_enabled"] and ({new["port"], cm.http_port(new["port"])} & {new["port2"], cm.http_port(new["port2"])}):
                raise conflict("Порт Главного узла 1 совпадает с портом Главного узла 2")
            if new["port"] != cur["port"]:
                c1_cur = systun_chain(ctx.data, slot=1)
                why = systun_port_problem(new["port"], ctx.data, ctx.nodes,
                                          own=c1_cur["id"] if c1_cur else "", current=cur["port"])
                if why:
                    raise conflict(why)
            if not new["main2_enabled"] and new["port"] == new["port2"]:
                new["port2"] = new["port"] + 1 if new["port"] < SYSTUN_PORT_MAX else SYSTUN_DEFAULTS["port2"]

        tun_slot_changed = (new["tun_slot"] != cur["tun_slot"])
        chains_slot_changed = (new["chains_slot"] != cur["chains_slot"])
        port2_changed = (new["port2"] != cur["port2"])
        main2_toggled_on = (new["main2_enabled"] and not cur["main2_enabled"])
        main2_toggled_off = (not new["main2_enabled"] and cur["main2_enabled"])
        slot1_mode_changed = (
            new["mode"] != cur["mode"]
            or new["entry_sets"] != cur["entry_sets"]
            or new["exit_sets"] != cur["exit_sets"]
        )
        slot2_mode_changed = (
            new["mode2"] != cur["mode2"]
            or new["entry_sets2"] != cur["entry_sets2"]
            or new["exit_sets2"] != cur["exit_sets2"]
        )

        raw = B.get(SYSTUN_KEY, None)
        stored = dict(raw) if isinstance(raw, dict) else {}
        stored.update(
            enabled=new["enabled"],
            port=new["port"],
            tun_name=new["tun_name"],
            main2_enabled=new["main2_enabled"],
            port2=new["port2"],
            tun_slot=new["tun_slot"],
            chains_slot=new["chains_slot"],
            mode=new["mode"],
            entry_sets=new["entry_sets"],
            exit_sets=new["exit_sets"],
            mode2=new["mode2"],
            entry_sets2=new["entry_sets2"],
            exit_sets2=new["exit_sets2"],
        )
        if stored != raw:
            B.set_(SYSTUN_KEY, stored)
            after_write()

        # Auto-enable & create Reserve 1 & Reserve 2 before building Main Node 1/2 in `dual_awg`
        want_reserves = bool(
            (new["enabled"] and new["mode"] == "dual_awg" and (
                "enabled" in body or "mode" in body or not cur["enabled"] or slot1_mode_changed
                or systun_chain(ctx.data, slot=1) is None
            ))
            or (new["main2_enabled"] and new["mode2"] == "dual_awg" and (
                "main2_enabled" in body or "mode2" in body or not cur["main2_enabled"] or slot2_mode_changed
                or systun_chain(ctx.data, slot=2) is None
            ))
            or (slot1_mode_changed and new["mode"] == "dual_awg")
            or (slot2_mode_changed and new["mode2"] == "dual_awg")
        )
        reserves_touched = False
        if want_reserves:
            if not parallel_nodes():
                B.set_(PARALLEL_NODES_KEY, True)
                after_write()
                reserves_touched = True
            raw2 = B.get(RESERVE2_KEY, None)
            stored2 = dict(raw2) if isinstance(raw2, dict) else {}
            if stored2.get("enabled") is not True:
                stored2["enabled"] = True
                stored2.setdefault("default_all", False)
                B.set_(RESERVE2_KEY, stored2)
                after_write()
                reserves_touched = True
            for rslot in RESERVE_SLOTS:
                rc_cur = reserve_chain_of(ctx.data, rslot)
                if isinstance(rc_cur, dict) and not rc_cur.get("tun_bypass") and rc_cur.get("parallel_main") is not True:
                    rc_cur["tun_bypass"] = True
                    reserves_touched = True
                rc_ens = ensure_reserve(ctx, create=True, slot=rslot)
                if isinstance(rc_ens, dict) and not rc_ens.get("tun_bypass") and rc_ens.get("parallel_main") is not True:
                    rc_ens["tun_bypass"] = True
                    reserves_touched = True
            rel_awg = getattr(cm, "release_reserve_extra_awg", None)
            if callable(rel_awg) and rel_awg(ctx.data, ctx.nodes):
                reserves_touched = True

        # Main Node 1: chains_model.ensure_system_tun_chain
        ensure = getattr(cm, "ensure_system_tun_chain", None)
        apply_mode = getattr(cm, "apply_system_tun_mode", None)
        filled = False
        changed1 = False
        if callable(ensure):
            if (not live() and (new["enabled"] or new["main2_enabled"])
                    and callable(getattr(cm, "apply_direct_probe", None))
                    and cm.direct_set(ctx.data) is None):
                _sb_probe_apply(ctx.data, ctx.nodes)
                filled = True
            had1 = systun_chain(ctx.data, slot=1) is not None
            try:
                c1, changed1 = _call_ensure_systun(
                    ensure, ctx.data, ctx.nodes, port=new["port"], enabled=new["enabled"], slot=1,
                    mode=new["mode"], entry_sets=new["entry_sets"], exit_sets=new["exit_sets"],
                )
            except Exception as exc:                 # noqa: BLE001
                log.warning("put_system_tun(slot=1): ensure_system_tun_chain failed: %s", exc)
                apply_warnings.append(f"Главный узел 1: ошибка подготовки цепочки ({exc})")
                c1, changed1 = None, False
            if (c1 is not None and slot1_mode_changed and new["mode"] != "manual"
                    and callable(apply_mode)):
                try:
                    if apply_mode(ctx.data, c1, ctx.nodes, mode=new["mode"],
                                  entry_sets=new["entry_sets"], exit_sets=new["exit_sets"], slot=1):
                        changed1 = True
                except Exception as exc:             # noqa: BLE001
                    log.warning("put_system_tun(slot=1): apply_system_tun_mode(%s) failed: %s", new["mode"], exc)
                    apply_warnings.append(f"Главный узел 1: не удалось применить режим {new['mode']} ({exc})")
            if changed1 and c1 is not None and not had1 and not live():
                B.rt.set_down(c1["id"])

        # Main Node 2: ensure when enabled, or keep port2/mode2 synced if chain2 exists
        c2 = systun_chain(ctx.data, slot=2)
        changed2 = False
        if new["main2_enabled"] or (c2 is not None and (port2_changed or slot2_mode_changed)):
            c2, changed2 = _ensure_main2(
                ctx.data, ctx.nodes, new["port2"], new["main2_enabled"],
                mode=new["mode2"], entry_sets=new["entry_sets2"], exit_sets=new["exit_sets2"],
                warnings=apply_warnings,
            )
            if (c2 is not None and slot2_mode_changed and new["mode2"] != "manual"
                    and callable(apply_mode)):
                try:
                    if apply_mode(ctx.data, c2, ctx.nodes, mode=new["mode2"],
                                  entry_sets=new["entry_sets2"], exit_sets=new["exit_sets2"], slot=2):
                        changed2 = True
                except Exception as exc:             # noqa: BLE001
                    log.warning("put_system_tun(slot=2): apply_system_tun_mode(%s) failed: %s", new["mode2"], exc)
                    apply_warnings.append(f"Главный узел 2: не удалось применить режим {new['mode2']} ({exc})")

        # Re-sync Reserve 1 & 2 after Main 1/2 so reserves avoid AWG keys reserved by Main nodes
        if want_reserves:
            apply_rsv = getattr(cm, "apply_reserve_mode", None)
            if callable(apply_rsv):
                for rslot in RESERVE_SLOTS:
                    rc_cur = reserve_chain_of(ctx.data, rslot)
                    if rc_cur is not None:
                        rm_cfg = reserve_mode_settings(rslot)
                        try:
                            if apply_rsv(
                                ctx.data, rc_cur, ctx.nodes,
                                mode=rm_cfg["mode"],
                                entry_sets=rm_cfg["entry_sets"],
                                exit_sets=rm_cfg["exit_sets"],
                                slot=rslot,
                            ):
                                reserves_touched = True
                        except Exception as exc:     # noqa: BLE001
                            log.warning("put_system_tun: resync apply_reserve_mode(slot=%s) failed: %s", rslot, exc)

        if changed1 or changed2 or filled or reserves_touched:
            ctx.save()

        # Re-read chains after save
        c1 = systun_chain(ctx.data, slot=1)
        c1_id = c1["id"] if c1 else None
        c2 = systun_chain(ctx.data, slot=2)
        c2_id = c2["id"] if c2 else None

        if not live():
            if want_reserves:
                for rslot in RESERVE_SLOTS:
                    rc_now = reserve_chain_of(ctx.data, rslot)
                    if rc_now is not None:
                        B.rt.reserve_cids[rslot] = rc_now["id"]
                        if rc_now.get("hops"):
                            B.rt.set_up(rc_now["id"], rc_now)
            if c1 is not None and slot1_mode_changed and c1.get("hops"):
                if B.rt.rt(c1)["state"] in ("up", "starting"):
                    B.rt.set_up(c1["id"], c1)
            if c2 is not None:
                if new["main2_enabled"] and c2.get("hops"):
                    if main2_toggled_on or port2_changed or slot2_mode_changed or B.rt.rt(c2)["state"] == "down":
                        B.rt.set_up(c2["id"], c2)
                elif main2_toggled_off:
                    B.rt.stop_chain(c2["id"], c2)
                elif slot2_mode_changed and c2.get("hops") and B.rt.rt(c2)["state"] in ("up", "starting"):
                    B.rt.set_up(c2["id"], c2)
            # Sync MockRuntime's active Main Node for chains ('@main') immediately
            ctx.data = load_data()
        else:
            if chains_slot_changed:
                raw_ids_now = _systun_raw_ids()
                for ch in ctx.data.get("chains") or []:
                    if is_systun(ch, raw_ids_now):
                        continue
                    h0_ref = str(((ch.get("hops") or [{}])[0]).get("ref") or "")
                    if (h0_ref == MAIN_PARALLEL_ID or chain_parallel(ch) or chain_through_main(ch, raw_ids_now)):
                        if rt_of(ch).get("running"):
                            affected_live_cids.append(ch["id"])

        res = systun_json(ctx.data, ctx.nodes, ctx.apps)

    # Live side effects (outside _lock, best-effort, never 500)
    if live():
        active_tun_slot = int(res.get("tun_slot") or 1)
        active_tun_mode_changed = (
            (active_tun_slot == 1 and slot1_mode_changed)
            or (active_tun_slot == 2 and slot2_mode_changed)
        )
        if (tun_slot_changed or active_tun_mode_changed) and res.get("enabled"):
            try:
                from main_ui import ctx as mctx
                mctx.host().call("settings.system_tun_retry", {"force_tick": True})
            except Exception as exc:                 # noqa: BLE001
                log.warning("put_system_tun: settings.system_tun_retry failed: %s", exc)
                apply_warnings.append(f"Не удалось обновить системный TUN ({exc})")
        mod = getattr(B.rt, "client", None) or B.mod
        if mod is not None:
            try:
                if slot1_mode_changed and c1_id:
                    mod.refresh()
                    mod.restart([c1_id])
                if main2_toggled_on and c2_id:
                    mod.refresh()
                    mod.start(c2_id)
                elif main2_toggled_off and c2_id:
                    mod.stop(c2_id)
                elif (port2_changed or slot2_mode_changed) and c2_id and res.get("main2_enabled"):
                    mod.refresh()
                    mod.restart([c2_id])
                if chains_slot_changed and affected_live_cids:
                    mod.refresh()
                    mod.restart(affected_live_cids)
            except Exception as exc:                 # noqa: BLE001
                log.warning("put_system_tun: mod restart/sync failed: %s", exc)
                apply_warnings.append(f"Не удалось перезапустить затронутые цепочки ({exc})")
        if B.rt is not None and hasattr(B.rt, "wake"):
            B.rt.wake()
    if apply_warnings:
        res["apply_warnings"] = apply_warnings
    return res


# service On-Bridge chain: bridge hop menu
def _bridge(cid: str, fn, recheck: bool = False, unit: str = "") -> dict:
    """`unit` - the bridge hop 1 of that failover sub-chain (its copy stands in the data: the onbridge_* functions
    find it by the node)."""
    with _lock:
        ctx = Ctx(unit)
        c = ctx.chain(cid)
        if not cm.is_service(c):
            raise conflict("не служебная цепочка On-Bridge")
        try:
            extra = fn(ctx, c["node"])
        except ValueError as e:
            raise conflict(e)
        ctx.save()
        out = ctx.out(cid)
        if isinstance(extra, tuple):
            out["dropped"] = {"old": extra[0], "new": extra[1]}
    if recheck and live() and B.rt.mod_up:          # as the Tk window: the Watcher re-picks the bridge now
        B.rt.check_bg(cid, -1)
    return out


@app.post("/api/chains/{cid}/bridge/source")
def bridge_source(cid: str, body: dict = Body(...), unit: str = ""):
    """{source:"group"|"sets", set_ids?}."""
    return _bridge(cid, lambda ctx, node: cm.set_onbridge_source(
        ctx.data, node, str(body.get("source") or cm.BRIDGE_SRC_GROUP), body.get("set_ids"), nodes=ctx.nodes),
        unit=unit)


@app.post("/api/chains/{cid}/bridge/sets")
def bridge_add_sets(cid: str, body: dict = Body(...), unit: str = ""):
    return _bridge(cid, lambda ctx, node: cm.add_onbridge_sets(ctx.data, node, body.get("set_ids") or [], ctx.nodes),
                   unit=unit)


@app.delete("/api/chains/{cid}/bridge/sets/{set_id}")
def bridge_remove_set(cid: str, set_id: str, unit: str = ""):
    return _bridge(cid, lambda ctx, node: cm.remove_onbridge_set(ctx.data, node, set_id, ctx.nodes), unit=unit)


@app.post("/api/chains/{cid}/bridge/exclude")
def bridge_exclude(cid: str, body: dict = Body(...), unit: str = ""):
    """{sid, on} - "🚫 Исключить мост" / "↩ Вернуть мост"."""
    on = bool(body.get("on", True))
    return _bridge(cid, lambda ctx, node: cm.exclude_onbridge_bridge(
        ctx.data, node, str(body.get("sid") or ""), on, ctx.nodes), recheck=on, unit=unit)


@app.post("/api/chains/{cid}/bridge/drop")
def bridge_drop(cid: str, unit: str = ""):
    return _bridge(cid, lambda ctx, node: cm.drop_current_bridge(ctx.data, node, ctx.nodes), recheck=True,
                   unit=unit)


@app.post("/api/chains/{cid}/bridge/restore")
def bridge_restore(cid: str, body: dict = Body(default={})):
    """Restore a proxy bridge on a bridgeless service On-Bridge chain: {ref?: str} -> Chain."""
    ref = str((body or {}).get("ref") or "").strip()
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not cm.is_service(c):
            raise conflict("не служебная цепочка On-Bridge")
        fn = getattr(cm, "restore_onbridge_bridge", None)
        if not callable(fn):
            raise conflict(cm.SERVICE_LOCKED)
        try:
            fn(ctx.data, cid, ctx.nodes, ref=ref)
        except (ValueError, KeyError) as e:
            raise conflict(str(e).strip("'"))
        ctx.save()
        _wake_restart_live(cid)
        return ctx.out(cid)


# apps of a chain ("+ App.exe" page)
_PATHS: dict[tuple, Any] = {}                    # (exe, stored) -> app_paths.Found (resolved once per process)


def _resolve_path(exe: str, stored: str) -> dict:
    key = (exe, stored)
    if key not in _PATHS:
        fn = B.path_resolve
        if fn is None:
            if not live():
                return {"path": stored or None, "found": bool(stored), "source": "stored" if stored else None}
            import app_paths
            fn = app_paths.resolve
        try:
            _PATHS[key] = fn(exe, stored)
        except Exception:
            return {"path": stored or None, "found": False, "source": None}
    f = _PATHS[key]
    return {"path": getattr(f, "path", "") or None, "found": bool(getattr(f, "found", False)),
            "source": getattr(f, "source", "") or None}


@app.get("/api/chains/{cid}/apps")
def chain_apps(cid: str, paths: bool = True):
    """The programs going through the chain (app_list_page.rows_of) with their paths (app_paths.resolve)."""
    import app_list_page
    with _lock:
        ctx = Ctx()
        ctx.chain(cid)
        labels = dict(cm.app_users(ctx.apps, cid))
        rows = app_list_page.rows_of(ctx.apps, cid)
    out = []
    for r in rows:
        d = {"sys": r.key, "label": labels.get(r.key) or r.name, "name": r.name, "exe": r.exe,
             "instance": r.instance, "others": r.others, "path": r.stored or None, "found": None, "source": None}
        if paths:
            d.update(_resolve_path(r.exe, r.stored))
        out.append(d)
    return out


@app.post("/api/chains/{cid}/apps")
def chain_apps_add(cid: str, body: dict = Body(...)):
    """{exe} - attach a program (apps_model.attach_chain; settings "apps" fresh, stored, REFRESH)."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        owner_inst, _ = apps_model.find_app(ctx.apps, str(c.get("owner") or ""))
        try:
            app_, _created = apps_model.attach_chain(ctx.apps, cid, str(body.get("exe") or ""),
                                                     iid=(owner_inst or {}).get("id", ""))
        except ValueError as e:
            raise HTTPException(422, str(e))
        ctx.save_apps()
        _PATHS.clear()
        return ctx.out(cid)


@app.delete("/api/chains/{cid}/apps/{sys_name}")
def chain_apps_detach(cid: str, sys_name: str):
    with _lock:
        ctx = Ctx()
        ctx.chain(cid)
        _, a = apps_model.find_app(ctx.apps, sys_name)
        if a is None or not apps_model.detach_chain(a, cid):
            raise HTTPException(404, "программа не идёт через эту цепочку")
        ctx.save_apps()
        return ctx.out(cid)


@app.post("/api/open_path")
def open_path(body: dict = Body(...)):
    """{path} - Explorer with the file selected (app_list_page.reveal). Live only; the path must be a known
    program path of some chain's app (no arbitrary paths)."""
    path = str(body.get("path") or "").strip()
    if not path:
        raise HTTPException(422, "нужен path")
    if not live():
        return {"ok": False, "mock": True, "note": "прототип: проводник не открывается"}
    known = {str(getattr(f, "path", "") or "").lower() for f in _PATHS.values()}
    if path.lower() not in known:
        with _lock:
            apps = load_apps()
        known |= {str(a.get("path") or "").lower() for i in apps.get("instances") or [] for a in i.get("apps") or []}
    if path.lower() not in known:
        raise HTTPException(403, "путь не из списка программ цепочек")
    fn = B.opener
    if fn is None:
        import app_list_page
        fn = app_list_page.reveal
    return {"ok": bool(fn(path))}


# sandbox
@app.post("/api/sandbox/reset")
def sandbox_reset():
    if live():
        raise conflict("режим live: песочницы нет")
    init_sandbox(fresh=True)
    if B.get(SHARED_VLESS_KEY, True) is not True:
        B.set_(SHARED_VLESS_KEY, True)
    if B.get(TUN_TETHERING_KEY, False) is not False:
        B.set_(TUN_TETHERING_KEY, False)
    if B.get(SPEED_KEY, chain_speed.DEFAULT) != chain_speed.DEFAULT:
        B.set_(SPEED_KEY, chain_speed.DEFAULT)
    raw_st = B.get(SYSTUN_KEY, None)
    if isinstance(raw_st, dict) and (raw_st.get("main2_enabled") or raw_st.get("tun_slot") == 2 or raw_st.get("chains_slot") == 2):
        st_clean = dict(raw_st, main2_enabled=False, tun_slot=1, chains_slot=1)
        B.set_(SYSTUN_KEY, st_clean)
    B.rt.clear()
    _SPEED_RUNNING.clear()
    return {"ok": True}


def _mock_states(data: dict) -> dict:
    """chains_model.donor_pick `states` from the mock (the shape C builds from Watcher.chain_state)."""
    out = {}
    for c in data.get("chains", []):
        try:
            rt = rt_of(c)
        except Exception:                        # noqa: BLE001
            continue
        hops = [True if h.get("status") in ("ok", "slow") else False if h.get("status") == "dead" else None
                for h in rt.get("hops") or []]
        running = bool(rt.get("running"))
        out[c["id"]] = {
            "ok": True if rt.get("state") == "up" else False if rt.get("state") == "error" else None,
            "running": running, "hops": hops,
            "par": {str(h["index"]): list(h.get("par") or []) for h in rt.get("hops") or [] if h.get("par")},
            "units": [dict(u, id=uid) for uid, u in (rt.get("units") or {}).items()],
            "cands": {}, "ping_ms": rt.get("ping_ms")}
    return out


@app.post("/api/sandbox/donor")
def sandbox_donor(body: dict = Body(...)):
    """Sandbox only (409 in live): {cid, hop, unit?, dead: bool} - the mock marks that level of a recipient (the main
    node / a reserve node) dead and picks a donor with chains_model.donor_pick over the mock states -> {donor:
    DonorRow | null, problem: str | null}; dead false - the level lives again, its donor is released. 404 - no chain
    / hop / unit; 422 - a bad body."""
    if live():
        raise conflict("режим live: песочницы нет")
    if not isinstance(body, dict) or not isinstance(body.get("cid"), str) or not isinstance(body.get("dead"), bool):
        raise HTTPException(422, "ожидается {cid, hop, unit?, dead: bool}")
    unit = body.get("unit")
    if unit is not None and not isinstance(unit, str):
        raise HTTPException(422, "unit: id единицы или null")
    unit = unit or None
    hop = body.get("hop", 0 if unit else None)
    if not isinstance(hop, int) or isinstance(hop, bool):
        raise HTTPException(422, "hop: номер звена (с 0)")
    cid = body["cid"]
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if not 0 <= hop < len(c.get("hops") or []):
            raise HTTPException(404, f"нет звена {hop}")
        if unit is not None:
            if hop != 0:
                raise HTTPException(422, "unit: только звено 1 (hop 0)")
            if chains_failover.unit_of(c, unit) is None:
                raise HTTPException(404, f"нет единицы {unit}")
        key = f"u:{unit}" if unit else str(hop)
        rt = B.rt
        rt.donors.setdefault(cid, {}).pop(key, None)
        if not body["dead"]:
            rt.dead_levels.get(cid, set()).discard(key)
            return {"donor": None, "problem": None}
        rt.dead_levels.setdefault(cid, set()).add(key)
        if not donor_nodes():
            return {"donor": None, "problem": DONOR_OFF}
        if not donor_recipient(c):
            return {"donor": None, "problem": str(getattr(cm, "DONOR_NOT_RECIPIENT", "")
                                                  or "донор - только для Главного и Резервных узлов")}
        fn = getattr(cm, "donor_pick", None)
        if not callable(fn):
            return {"donor": None, "problem": DONOR_OLD}
        ids = _systun_raw_ids()
        is_main = is_systun(c, ids)
        is_rsv = is_reserve(c)
        if is_main:
            # Main is never blocked by Reserve-held donors
            lent = [d["sid"] for ocid, x in rt.donors.items()
                    if not is_reserve(cm.find(ctx.data, ocid)) for d in x.values()]
        else:
            lent = [d["sid"] for x in rt.donors.values() for d in x.values()]
        skip = (sorted(cm.main_protected_sids(ctx.data))
                if (is_rsv and callable(getattr(cm, "main_protected_sids", None))) else ())
        try:
            pick = fn(ctx.data, c, hop, ctx.nodes, ctx.apps, _mock_states(ctx.data), unit=unit, skip=skip, lent=lent)
        except Exception as e:                   # noqa: BLE001 - the model's reason
            return {"donor": None, "problem": str(e) or DONOR_NONE}
        if not pick:
            return {"donor": None, "problem": DONOR_NONE}
        picked_sid = str(pick.get("sid") or "")
        if is_main and picked_sid:
            # Main preempts any Reserve donor currently holding picked_sid
            for ocid in list(rt.donors):
                if ocid != cid and is_reserve(cm.find(ctx.data, ocid)):
                    for okey in [k for k, vd in (rt.donors.get(ocid) or {}).items()
                                 if isinstance(vd, dict) and vd.get("sid") == picked_sid]:
                        rt.donors[ocid].pop(okey, None)
                    if not rt.donors.get(ocid):
                        rt.donors.pop(ocid, None)
        d = {"sid": picked_sid, "from": pick.get("from_cid"), "from_name": pick.get("from_name"),
             "from_hop": pick.get("from_hop"), "mode": "via" if pick.get("mode") == "via" else "member",
             "since": time.time(), "ok": True, "ms": pick.get("ms") if isinstance(pick.get("ms"), int) else None,
             "active": True}
        rt.donors[cid][key] = d
        return {"donor": donor_row(key, d, ctx.nodes), "problem": None}


# the main window web UI (/api/main/..., docs/main/API_MAIN.md) - before the SPA catch-all below
import main_ui  # noqa: E402
from main_ui import mod_profiles as _main_mod_profiles  # noqa: E402
app.include_router(main_ui.router)
app.include_router(_main_mod_profiles.backup_router)


# SSE
_SSE_QUEUES: list = []                           # [(loop, asyncio.Queue)] of the open /api/events


def _live_watched() -> bool:
    """A live view is open: an /api/events or /api/main/events stream (LiveRuntime polls fast only then)."""
    if _SSE_QUEUES:
        return True
    try:
        from main_ui import ctx as mctx
        return bool(mctx._QUEUES)
    except Exception:                            # noqa: BLE001
        return True


def _check_event(name: str, data: dict) -> None:
    """From worker threads: push an event to every open SSE stream."""
    for loop, q in list(_SSE_QUEUES):
        try:
            loop.call_soon_threadsafe(q.put_nowait, (name, data))
        except RuntimeError:
            pass


#: 19.11.2026 (CPU): live - the SSE snapshot is shared by every /api/events stream and recomputed only when its
#: inputs changed (the runtime rev: mod VIEWS/STATE/nodes/checks; settings.json, instances.json, dup_vps.json stamps)
#: or SNAP_MAX_AGE_S passed (any other source: apps / systun status files, time-based staleness - not all in the key,
#: so the cap is short, ~1 SSE tick); the sandbox (mock jitter) - every tick as before
SNAP_MAX_AGE_S = 1.5
_SNAP: dict[str, Any] = {"key": None, "at": 0.0, "val": None}
_SNAP_LOCK = threading.Lock()


def _settings_stamp() -> Any:
    sm = sys.modules.get("settings_manager")
    fn = getattr(sm, "file_stamp", None)
    if callable(fn):
        try:
            return (fn(), getattr(sm, "_save_gen", 0))
        except Exception:                        # noqa: BLE001
            pass
    return _stamp(LIVE_SETTINGS)


def _snapshot_key() -> Optional[tuple]:
    if not live() or B.rt is None or not hasattr(B.rt, "rev"):
        return None
    try:
        dup = B.dup_file or dvm.path()
    except Exception:                            # noqa: BLE001
        dup = None
    return (B.rt.rev, id(B.get), _settings_stamp(), _stamp(B.instances), _stamp(dup) if dup else None)


def _snapshot() -> tuple[dict, dict, str]:
    """(meta, {cid: status}, fingerprint of chains + apps) - blocking, for asyncio.to_thread. Live: cached while
    nothing it is built from changed (the same tuple object comes back - the streams skip the diff then)."""
    key = _snapshot_key()
    if key is not None:
        with _SNAP_LOCK:
            if _SNAP["key"] == key and _SNAP["val"] is not None and time.monotonic() - _SNAP["at"] < SNAP_MAX_AGE_S:
                return _SNAP["val"]
    val = _snapshot_build()
    if key is not None:
        with _SNAP_LOCK:
            _SNAP.update(key=key, at=time.monotonic(), val=val)
    return val


def _snapshot_build() -> tuple[dict, dict, str]:
    with _lock:
        data = load_data()
        apps = load_apps()
        nodes = load_nodes()
        if not live():
            for c in data["chains"]:
                B.rt.jitter(c)
        rsv = reserve_infos(data)
        lent = lent_map(data, nodes)
        items = {c["id"]: status_json(c, nodes, None, data, rsv, lent) for c in data["chains"]}
    fp = hashlib.md5(json.dumps([data, apps, systun_settings(), [n.get("sid") for n in _bypass_nodes()],
                                 parallel_nodes(), reserve_pool(), reserve2_settings(), donor_nodes(),
                                 main_reserve_shared_vless(), tun_tethering_enabled()],
                                sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    m = B.rt.meta()
    return {"up": bool(m["up"]), "version": m.get("version")}, items, fp


@app.get("/api/events")
async def events(request: Request):
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue()
    entry = (loop, q)

    async def gen():
        _SSE_QUEUES.append(entry)
        last: dict[str, str] = {}
        last_meta: Optional[dict] = None
        last_fp: Optional[str] = None
        last_snap: Any = None
        if B.rt is not None and hasattr(B.rt, "wake"):
            B.rt.wake()                          # an idle runtime poller (no stream was open): fresh data now
        try:
            while True:
                if await request.is_disconnected():
                    break
                snap = await asyncio.to_thread(_snapshot)
                if snap is not last_snap:          # live, nothing changed: the same cached tuple - no diff work
                    last_snap = snap
                    meta, items, fp = snap
                    if meta != last_meta:
                        last_meta = meta
                        yield {"event": "mod", "data": json.dumps(meta, ensure_ascii=False)}
                    if last_fp is not None and (fp != last_fp or set(items) != set(last)):
                        yield {"event": "changed", "data": json.dumps({"reason": "settings"})}
                    last_fp = fp
                    for cid in [c for c in last if c not in items]:
                        last.pop(cid, None)
                    for cid, it in items.items():
                        text = json.dumps(it, ensure_ascii=False, sort_keys=True)
                        if last.get(cid) != text:
                            last[cid] = text
                            yield {"event": "status", "data": json.dumps(it, ensure_ascii=False)}
                deadline = loop.time() + SSE_EVERY_S
                while True:
                    left = deadline - loop.time()
                    if left <= 0:
                        break
                    try:
                        name, data = await asyncio.wait_for(q.get(), timeout=left)
                    except asyncio.TimeoutError:
                        break
                    yield {"event": name, "data": json.dumps(data, ensure_ascii=False)}
        finally:
            if entry in _SSE_QUEUES:
                _SSE_QUEUES.remove(entry)
    return EventSourceResponse(gen())


# frontend
INDEX_HEADERS = {"Cache-Control": "no-cache, no-store, must-revalidate"}
if DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "нет такого API")
        f = (DIST / path).resolve()
        if path and f.is_file() and DIST.resolve() in f.parents and f.name != "index.html":
            return FileResponse(f)
        # index.html names the hashed bundles of THIS build: never reused from the cache after a rebuild (a stale one
        # points at deleted assets -> the page never mounts, a dark window; 16.11.2026)
        return FileResponse(DIST / "index.html", headers=INDEX_HEADERS)


def run(host: str = "127.0.0.1", port: int = 8765, keep: bool = False, mode: str = "sandbox") -> None:
    import uvicorn
    configure(mode, keep=keep)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    run(keep="--keep-sandbox" in sys.argv, mode="live" if "--live" in sys.argv else "sandbox")
