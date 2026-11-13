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
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import unquote, urlsplit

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

DATA_DIR = Path(os.environ.get("PROTO_DATA_DIR") or (PROTO / "data" if getattr(sys, "frozen", False) else HERE / "data"))
SANDBOX = DATA_DIR / "sandbox_settings.json"
NODES_FILE = DATA_DIR / "sandbox_nodes.json"
LIVE_SETTINGS = PROJECT / "settings.json"
LIVE_INSTANCES = PROJECT / "instances.json"
SSE_EVERY_S = 1.0
CHROME_WAIT_S = 25.0
NOTIFY_SOURCE = "webui"                          # chains_model.notify: REFRESH to host + mod apps + mod chains


def find_dist() -> Path:
    """frontend build: frozen - <exe dir>\\webui\\dist or sys._MEIPASS\\webui\\dist; dev - webui_proto\\frontend\\dist."""
    cands = []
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
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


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
            "order": cfg.get("order", 0), "reserved": None, "chain_bridge": None, "onbridge_chain": None}


def nodes_of_instances(path: Path) -> list[dict]:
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
            else:
                _write_json(SANDBOX, {"chains": cm.empty()})
        if fresh or not NODES_FILE.exists():
            _write_json(NODES_FILE, nodes_of_instances(instances_src))
        if isinstance(B.rt, rtm.MockRuntime):
            B.rt.clear()


def sb_get(key: str, default: Any = None) -> Any:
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
    return cm.load(B.get)


def host_up() -> bool:
    return bool(live() and getattr(B.rt, "nodes", None) is not None)


# ── serialization ──
def rt_of(chain: dict) -> dict:
    return B.rt.rt(chain)


def chain_json(chain: dict, data: dict, nodes: list, apps: dict, rt: Optional[dict] = None) -> dict:
    rt = rt or rt_of(chain)
    port = int(chain.get("port") or 0) or None
    hops_out = []
    hops = chain.get("hops") or []
    for i, h in enumerate(hops):
        node = cm._node(nodes, h.get("ref", "")) if h.get("kind") == "proxy" else None
        p = rt["hops"][i] if i < len(rt["hops"]) else rtm.unknown({"hops": [h]})["hops"][0]
        hops_out.append({
            "index": i, "id": h.get("id"), "kind": h.get("kind"), "ref": h.get("ref"),
            "label": cm.hop_title(h, nodes, apps), "type": cm.hop_type(h, nodes, apps) or None,
            "country": rtm.flag_code((node or {}).get("flag") or "") or None, "flag": (node or {}).get("flag") or None,
            "socket": cm.hop_socket(h), "fast": cm.hop_fast(h) or h.get("fast") is True,
            "reserve": cm.hop_reserve(h), "lock": bool(h.get("lock")), "auto": cm.hop_auto(h),
            "port": (node or {}).get("port") or None, "status": p["status"], "ping_ms": p["ping_ms"],
            # extras (not in the minimal contract)
            "role": cm.role(i, len(hops)), "pool": list(h.get("pool") or []), "sets": cm.hop_sets(h),
            "lock_reason": cm.lock_reason(chain, i) or None,
            "node_hop": bool(i >= 1 and i == cm.node_index(chain)),
            "running": bool((node or {}).get("running")) if node else None,
            "note": p.get("note"), "error": p.get("error"), "nested": p.get("nested"), "cands": p.get("cands") or [],
            "fav": p.get("fav"), "fav_n": p.get("fav_n"), "reserve_n": p.get("reserve_n"),
            "reserve_ok": p.get("reserve_ok"), "checking": bool(p.get("checking")),
        })
    last = hops[-1] if hops else None
    exit_node = cm._node(nodes, last.get("ref", "")) if last and last.get("kind") == "proxy" else None
    exit_country = rt.get("exit_country")
    if not exit_country and rt.get("exit_ip"):
        exit_country = rtm.flag_code((exit_node or {}).get("flag") or "") or None
    units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
    return {
        "bridge": bridge_json(chain, data, nodes, apps),
        "id": chain["id"], "name": chain.get("name") or chain["id"], "owner": chain.get("owner") or "",
        "enabled": bool(chain.get("auto")), "state": rt["state"], "local_socks": port,
        "local_http": cm.http_port(port) if port else None, "exit_ip": rt.get("exit_ip"),
        "exit_country": exit_country, "hops": hops_out,
        # extras
        "running": rt.get("running"), "ping_ms": rt.get("ping_ms"), "exit_flag": rt.get("exit_flag"),
        "exit_country_name": rt.get("exit_country_name"), "checked_at": rt.get("checked_at"),
        "error": rt.get("error"), "retry_in": rt.get("retry_in"), "via": rt.get("via"),
        "checking": bool(rt.get("checking")),
        "service": cm.is_service(chain), "service_node": chain.get("node") or None,
        "clone_of": chain.get("clone_of") or None, "named": bool(chain.get("named")),
        "apps": [{"sys": s, "label": lb} for s, lb in cm.app_users(apps, chain["id"])],
        "users": cm.users(apps, chain["id"]),
        "standard": chains_failover.is_standard(chain),
        "units": [units_json(u, nodes, rt) for u in units],
        "can_add_left": cm.can_add(chain, "left", nodes, apps)[1] or None,
        "can_add_right": cm.can_add(chain, "right", nodes, apps)[1] or None,
        "mock": bool(rt.get("mock")),
    }


def bridge_json(chain: dict, data: dict, nodes: list, apps: dict) -> Optional[dict]:
    """Hop 1 of a service On-Bridge chain as the Tk bridge menu reads it (ChainsConsole._bridge_menu): the source
    ("group" | "sets"), its sets, the bridges of the source with the excluded ones, the effective pool, the current
    bridge, and the reasons the "exclude" / "drop" items are off. None - not a service chain."""
    if not cm.is_service(chain) or not chain.get("hops"):
        return None
    first = chain["hops"][0]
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


def units_json(u: dict, nodes: list, rt: dict) -> dict:
    r = (rt.get("units") or {}).get(u["id"]) or {}
    return {"id": u["id"], "main": bool(u.get("main")), "ref": u.get("ref"),
            "bridge": cm.hop_title(cm.hop("proxy", u["ref"]), nodes) if u.get("ref") else None,
            "active": r.get("active"), "ok": r.get("ok"), "ms": r.get("ms"), "error": r.get("error") or None,
            "running": r.get("running"), "kill": r.get("kill"), "via": r.get("via")}


def status_json(chain: dict, nodes: list, rt: Optional[dict] = None) -> dict:
    """The SSE "status" payload: runtime fields only."""
    rt = rt or rt_of(chain)
    units = chains_failover.units(chain) if chains_failover.has_subs(chain) else []
    return {"cid": chain["id"], "state": rt["state"], "running": rt.get("running"), "ping_ms": rt.get("ping_ms"),
            "exit_ip": rt.get("exit_ip"), "exit_country": rt.get("exit_country"), "exit_flag": rt.get("exit_flag"),
            "checked_at": rt.get("checked_at"), "error": rt.get("error"), "retry_in": rt.get("retry_in"),
            "via": rt.get("via"), "checking": bool(rt.get("checking")),
            "hops": [{"index": h["index"], "status": h["status"], "ping_ms": h["ping_ms"], "note": h.get("note"),
                      "error": h.get("error"), "nested": h.get("nested"), "reserve_ok": h.get("reserve_ok"),
                      "checking": bool(h.get("checking"))} for h in rt["hops"]],
            "units": [units_json(u, nodes, rt) for u in units], "mock": bool(rt.get("mock"))}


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
            "max_hops": cm.MAX_HOPS, "hop_types": list(cm.HOP_TYPES), "max_subs": chains_failover.MAX_SUBS,
            "sandbox_file": None if live() else str(SANDBOX)}


# ── helpers ──
class Ctx:
    """One request: data / nodes / apps loaded fresh; `base` - the snapshot for the 3-way merge of save()."""

    def __init__(self) -> None:
        self.data, self.nodes, self.apps = load_data(), load_nodes(), load_apps()
        self.base = copy.deepcopy(self.data)

    def chain(self, cid: str) -> dict:
        c = cm.find(self.data, cid)
        if c is None:
            raise HTTPException(404, f"нет цепочки {cid}")
        return c

    def hop_at(self, cid: str, index: int) -> tuple[dict, dict]:
        c = self.chain(cid)
        if not 0 <= index < len(c.get("hops") or []):
            raise HTTPException(404, f"нет звена {index}")
        return c, c["hops"][index]

    def save(self) -> None:
        """What ChainsConsole.commit does: refresh (auto names, node mode) + store (live: merged over what is stored
        now, prefer="theirs") + REFRESH to the mod / host / mod apps."""
        if self.nodes:
            cm.refresh(self.data, self.nodes, self.apps)
        if live():
            self.data = cm.save_merged(self.base, self.data, prefer="theirs", get=B.get, set_=B.set_)
            self.base = copy.deepcopy(self.data)
            after_write()
        else:
            self.data = cm.save(self.data, B.set_)

    def save_apps(self) -> None:
        self.apps = apps_model.save(self.apps, B.set_)
        after_write()

    def out(self, cid: str) -> dict:
        return chain_json(self.chain(cid), self.data, self.nodes, self.apps)


def conflict(why: Any) -> HTTPException:
    return HTTPException(409, str(why) or "нельзя")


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
        ctx = Ctx()
        return {"chains": [chain_json(c, ctx.data, ctx.nodes, ctx.apps) for c in ctx.data["chains"]],
                "nodes": [node_json(n) for n in ctx.nodes], "sets": sets_json(ctx.data, ctx.nodes),
                "failover_sets": cm.failover_sets(ctx.data), "meta": meta_json()}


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


@app.patch("/api/chains/{cid}")
def patch_chain(cid: str, body: dict = Body(...)):
    """{enabled} - the "авто" checkbox of the card (chain["auto"])."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if "enabled" in body:
            c["auto"] = bool(body["enabled"])
        ctx.save()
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
@app.post("/api/chains/{cid}/hops")
def add_hop(cid: str, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        hops = c.get("hops") or []
        index = max(0, min(int(body.get("index", len(hops))), len(hops)))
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
    """ChainsConsole.replace_hop after the pick: a service chain - the chosen bridge becomes the preferred one of
    its pool (must be from the bridge source); else replace_hop (+ the place stays "via the node's socket")."""
    old = c["hops"][index]
    if old.get("lock"):
        raise conflict("звено закреплено 🔒")
    if (h.get("kind"), h.get("ref")) == (old.get("kind"), old.get("ref")):
        return
    if cm.is_service(c):
        if index != 0:
            raise conflict(cm.SERVICE_LOCKED)
        ref = h["ref"]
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
    else:
        _check_place(ctx, c["hops"], index, h, "replace", c.get("id", ""))
        socket_ = cm.hop_socket(old)
        cm.replace_hop(c, index, h)
        if socket_ and c["hops"][index].get("kind") == "proxy" and not cm.hop_socket(c["hops"][index]):
            cm.set_hop_socket(c, index, True)


@app.put("/api/chains/{cid}/hops/{index}")
def put_hop(cid: str, index: int, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        c, _old = ctx.hop_at(cid, index)
        _replace(ctx, c, index, _hop_body(body))
        ctx.save()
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
            raise conflict(cm.SERVICE_LOCKED)
        if not cm.remove_hop(c, index):
            raise conflict("у цепочки должно остаться хотя бы одно звено")
        ctx.save()
        return ctx.out(cid)


def _reserve_stops(ctx: Ctx, c: dict, index: int, cid: str) -> list:
    """ChainsConsole.reserve_stops: running nodes the reserve of hop `index` would stop (minus the unreservable)."""
    probe = copy.deepcopy(c)
    cm.set_hop_reserve(probe, index, True, ctx.nodes)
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
def patch_hop(cid: str, index: int, body: dict = Body(...)):
    with _lock:
        ctx = Ctx()
        c, h = ctx.hop_at(cid, index)
        try:
            if "type" in body and body["type"] and body["type"] != cm.hop_type(h, ctx.nodes, ctx.apps):
                t_ = str(body["type"])
                why = cm.type_problem(c, index, t_)
                if why:
                    raise conflict(why)
                cm.set_hop_type(c, index, t_, str(body.get("ref") or ""), ctx.nodes)
            if "lock" in body:
                on = bool(body["lock"])
                why = cm.lock_reason(c, index)
                if on and why:
                    raise conflict(why)
                cm.set_hop_lock(c, index, on)
            if "socket" in body:
                cm.set_hop_socket(c, index, bool(body["socket"]))
            if "fast" in body:
                cm.set_hop_fast(c, index, bool(body["fast"]))
            if "reserve" in body:
                cm.set_hop_reserve(c, index, bool(body["reserve"]), ctx.nodes)
        except (ValueError, IndexError) as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/move")
def move_hop(cid: str, index: int, body: dict = Body(...)):
    """{delta: -1|1} - "← Влево" / "Вправо →"."""
    with _lock:
        ctx = Ctx()
        c, _h = ctx.hop_at(cid, index)
        if cm.is_service(c):
            raise conflict(cm.SERVICE_LOCKED)
        delta = int(body.get("delta") or 0)
        if not cm.move_hop(c, index, delta):
            raise conflict("нельзя сдвинуть звено")
        for k in (index, index + delta):
            why = cm.hop_problem(c["hops"], k, c["hops"][k], ctx.nodes, ctx.apps, chain_id=cid)
            if why:
                raise conflict(why)
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/auto")
def hop_auto(cid: str, index: int, body: dict = Body(...)):
    """{on, pool?:[sid]} - "🔄 Автоподбор…" (set_hop_auto)."""
    with _lock:
        ctx = Ctx()
        c, h = ctx.hop_at(cid, index)
        pool = body.get("pool")
        try:
            cm.set_hop_auto(c, index, bool(body.get("on")), pool if pool is not None else h.get("pool") or [])
        except (ValueError, IndexError) as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/sets")
def hop_sets(cid: str, index: int, body: dict = Body(...)):
    """{set_ids:[...]} - "⭐ Наборы избранного…" (bind_sets); [] - "● Один прокси" (unbind, own pool kept)."""
    with _lock:
        ctx = Ctx()
        c, _h = ctx.hop_at(cid, index)
        ids = list(body.get("set_ids") or [])
        try:
            if ids:
                why = cm.sets_problem(c, index, ids, ctx.data, ctx.nodes)
                if why:
                    raise conflict(why)
                cm.bind_sets(ctx.data, c, index, ids, ctx.nodes)
            else:
                cm.bind_set(ctx.data, c, index, "", ctx.nodes)
        except (ValueError, IndexError) as e:
            raise conflict(e)
        ctx.save()
        return ctx.out(cid)


@app.get("/api/chains/{cid}/hops/{index}/menu")
def hop_menu(cid: str, index: int):
    """What the right-click menu of a hop shows: disabled items with the reason."""
    with _lock:
        ctx = Ctx()
        c, h = ctx.hop_at(cid, index)

        def probe(fn, *a):
            try:
                fn(copy.deepcopy(c), index, *a)
                return None
            except (ValueError, IndexError) as e:
                return str(e)
        hops = c["hops"]
        wg = cm.wg_conflicts(c, ctx.nodes, ctx.apps)
        return {
            "hop_id": h.get("id"), "service": cm.is_service(c),
            "types": {t_: cm.type_problem(c, index, t_) or None for t_ in cm.HOP_TYPES},
            "current_type": cm.hop_type(h, ctx.nodes, ctx.apps) or None,
            "lock": cm.lock_reason(c, index) or None,
            "socket": probe(cm.set_hop_socket, True), "fast": probe(cm.set_hop_fast, True),
            "reserve": probe(lambda ch, i, on: cm.set_hop_reserve(ch, i, on, ctx.nodes), True),
            "auto": probe(cm.set_hop_auto, True, h.get("pool") or []),
            "left": None if index > 0 and not cm.is_service(c) else "нельзя",
            "right": None if index < len(hops) - 1 and not cm.is_service(c) else "нельзя",
            "remove": None if len(hops) > 1 and not cm.is_service(c) else "нельзя",
            "sets_for": [s["id"] for s in cm.sets_for(ctx.data, hop_=h, nodes=ctx.nodes)],
            "wg_conflicts": [cm.conflict_text(x) for x in wg],
            "wg_conflict_items": [{"index": x.get("index"), "sid": x.get("sid"), "port": x.get("port") or None,
                                   "running": bool(x.get("running")), "apps": list(x.get("apps") or []),
                                   "text": cm.conflict_text(x)} for x in wg],
        }


@app.get("/api/chains/{cid}/candidates")
def candidates(cid: str, index: int, mode: str = "insert", type: str = ""):
    """Picker list for place `index` (mode insert|replace): every node with `problem` (null = allowed)."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid) if cid != "new" else {"hops": []}
        hops = list(c.get("hops") or [])
        base = hops if mode == "replace" else hops[:index] + [{"kind": "proxy", "ref": "<new hop>"}] + hops[index:]
        out = []
        for n in ctx.nodes:
            if type and n.get("proto") != type:
                continue
            why = cm.hop_problem(base, index, cm.hop("proxy", n["sid"]), ctx.nodes, ctx.apps,
                                 chain_id="" if cid == "new" else cid)
            out.append(dict(node_json(n), problem=why or None))
        return out


# runtime
def _chain_now(cid: str) -> dict:
    with _lock:
        ctx = Ctx()
        return ctx.out(cid)


@app.post("/api/chains/{cid}/hops/{index}/globe")
def globe(cid: str, index: int, body: dict = Body(default={})):
    """🌐 of a hop (index -1 - the whole chain): Watcher.check_hop through the mod (CHECK cid index)."""
    with _lock:
        ctx = Ctx()
        c = ctx.chain(cid)
        if index != -1 and not 0 <= index < len(c.get("hops") or []):
            raise HTTPException(404, f"нет звена {index}")
        if not live():
            h = c["hops"][index]
            node = cm._node(ctx.nodes, h.get("ref", "")) or {}
            return {"ok": True, "ip": rtm.fake_ip(h.get("ref", "")), "country": rtm.flag_code(node.get("flag") or ""),
                    "flag": node.get("flag"), "ms": 120, "mock": True}
    _need_mod()
    if (body or {}).get("wait"):
        res = B.rt.check(cid, index)
        B.rt.poll_once()
        return {"ok": bool(res.get("ok")), "error": res.get("error"), "chain": _chain_now(cid)}
    return {"ok": True, "started": B.rt.check_bg(cid, index)}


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
            return {"ok": True, "chains": [chain_json(c, ctx.data, ctx.nodes, ctx.apps) for c in ctx.data["chains"]]}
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


@app.post("/api/mod/show_tk")
def show_tk():
    """"Старый вид": the mod's Tk window (live)."""
    if not live():
        return {"ok": True, "mock": True}
    _need_mod()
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


# service On-Bridge chain: bridge hop menu
def _bridge(cid: str, fn, recheck: bool = False) -> dict:
    with _lock:
        ctx = Ctx()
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
def bridge_source(cid: str, body: dict = Body(...)):
    """{source:"group"|"sets", set_ids?}."""
    return _bridge(cid, lambda ctx, node: cm.set_onbridge_source(
        ctx.data, node, str(body.get("source") or cm.BRIDGE_SRC_GROUP), body.get("set_ids"), nodes=ctx.nodes))


@app.post("/api/chains/{cid}/bridge/sets")
def bridge_add_sets(cid: str, body: dict = Body(...)):
    return _bridge(cid, lambda ctx, node: cm.add_onbridge_sets(ctx.data, node, body.get("set_ids") or [], ctx.nodes))


@app.delete("/api/chains/{cid}/bridge/sets/{set_id}")
def bridge_remove_set(cid: str, set_id: str):
    return _bridge(cid, lambda ctx, node: cm.remove_onbridge_set(ctx.data, node, set_id, ctx.nodes))


@app.post("/api/chains/{cid}/bridge/exclude")
def bridge_exclude(cid: str, body: dict = Body(...)):
    """{sid, on} - "🚫 Исключить мост" / "↩ Вернуть мост"."""
    on = bool(body.get("on", True))
    return _bridge(cid, lambda ctx, node: cm.exclude_onbridge_bridge(
        ctx.data, node, str(body.get("sid") or ""), on, ctx.nodes), recheck=on)


@app.post("/api/chains/{cid}/bridge/drop")
def bridge_drop(cid: str):
    return _bridge(cid, lambda ctx, node: cm.drop_current_bridge(ctx.data, node, ctx.nodes), recheck=True)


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
        if cm.is_service(c):
            raise conflict(cm.SERVICE_LOCKED)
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
    B.rt.clear()
    return {"ok": True}


# SSE
_SSE_QUEUES: list = []                           # [(loop, asyncio.Queue)] of the open /api/events


def _check_event(name: str, data: dict) -> None:
    """From worker threads: push an event to every open SSE stream."""
    for loop, q in list(_SSE_QUEUES):
        try:
            loop.call_soon_threadsafe(q.put_nowait, (name, data))
        except RuntimeError:
            pass


def _snapshot() -> tuple[dict, dict, str]:
    """(meta, {cid: status}, fingerprint of chains + apps) - blocking, for asyncio.to_thread."""
    with _lock:
        data = load_data()
        apps = load_apps()
        nodes = load_nodes()
        if not live():
            for c in data["chains"]:
                B.rt.jitter(c)
        items = {c["id"]: status_json(c, nodes) for c in data["chains"]}
    fp = hashlib.md5(json.dumps([data, apps], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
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
        try:
            while True:
                if await request.is_disconnected():
                    break
                meta, items, fp = await asyncio.to_thread(_snapshot)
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
if DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets", check_dir=False), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            raise HTTPException(404, "нет такого API")
        f = (DIST / path).resolve()
        if path and f.is_file() and DIST.resolve() in f.parents:
            return FileResponse(f)
        return FileResponse(DIST / "index.html")


def run(host: str = "127.0.0.1", port: int = 8765, keep: bool = False, mode: str = "sandbox") -> None:
    import uvicorn
    configure(mode, keep=keep)
    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    run(keep="--keep-sandbox" in sys.argv, mode="live" if "--live" in sys.argv else "sandbox")
