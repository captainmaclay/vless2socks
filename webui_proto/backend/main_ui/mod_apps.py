"""Web section of the mod "Приложения" (TUN for applications) in the main window: /api/main/mod/apps/...
(docs/main/api_mod_apps.md). The same functions as the Tk window of the mod (mods/apps/apps_console.py,
apps_picker.py, apps_chain_chooser.py) on the same models (apps_model, chains_model).

Data (settings.json "apps" / "chains"): edited here, as the web view of the chains mod does (server.py): live - the
real settings through server.B.get / B.set_ ("chains" merged over what is stored now), then REFRESH to the host, the
mod apps (it re-reads at once, its Watcher wakes) and the mod chains; sandbox - main_ui/sandbox/mod_apps.py (demo
data in memory). Runtime of the mod (Watcher / TUN, scheduler task, log, traffic, update): live - the control port
of the mod (apps_client.py, `WEB <json>`, mods/apps/apps_web.py; an older mod -> runtime "нужен перезапуск мода",
editing still works); sandbox - mocked. Globe checks: live - generate_204 through the local port
(vless2socks.chain_runtime.probe), hop k - CHECK of the mod chains; sandbox - by the demo "running".

SSE (/api/main/events): "mod_apps" {rev} when the data or the runtime changed (poll every 2 s).
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException

from main_ui import ctx

_PROJECT = Path(__file__).resolve().parents[3]
_MOD_DIR = _PROJECT / "mods" / "apps"
if str(_PROJECT) not in sys.path:                 # apps_model / chains_model live at the repo root (server.py adds it too;
    sys.path.insert(0, str(_PROJECT))             # test_parity imports main_ui without server.py)
if str(_MOD_DIR) not in sys.path:
    sys.path.append(str(_MOD_DIR))                # apps_texts (never shadows a module of the backend)

import apps_model  # noqa: E402
import chains_model as cm  # noqa: E402
from apps_client import AppsModClient, AppsModError, AppsModOld, AppsModRefused  # noqa: E402

try:
    from apps_texts import tr as _tr  # noqa: E402
except Exception:                                  # noqa: BLE001
    _tr = None

router = APIRouter()
_lock = threading.RLock()
LANG = "ru"
# ⚙ of the section "Создавать дубль цепочки" (settings.json, bool, no key - off): choosing an ORDINARY chain for an
# application gives the app its own copy of it (clone_chain, owner = the app, its own port; clone_of finds it again)
# instead of sharing the chosen chain. Service On-Bridge chains are copied always, whatever the switch says.
CLONE_KEY = "apps_chain_clone"
# ⚙ of the section "Проверять IP при запуске приложений" (settings.json, bool, no key - on by default)
LAUNCH_IP_CHECK_KEY = "apps_launch_ip_check"


def t(key: str, **kw) -> str:
    if _tr is None:
        return key
    return _tr(key, LANG, **kw)


# ── stores ──
class LiveStore:
    """Live: the real settings (server.B), the host's NODE_LIST (server runtime), the mod's control port."""

    live = True
    client = AppsModClient()

    def __init__(self) -> None:
        import server
        self.server = server

    def get(self, key: str, default: Any = None) -> Any:
        return self.server.B.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.server.B.set_(key, value)

    def nodes(self) -> list:
        return self.server.load_nodes()

    def after_write(self) -> None:
        self.server.after_write()

    def groups(self) -> list:
        try:
            import proxy_groups
            return [{"id": g["id"], "name": g["name"]} for g in proxy_groups.load_groups()]
        except Exception:                           # noqa: BLE001
            return []

    def workspaces(self) -> list:
        try:
            import workspaces
            return [{"id": w["id"], "name": w["name"]} for w in workspaces.load()]
        except Exception:                           # noqa: BLE001
            return []

    def chain_rt(self, chain: dict, nodes: list, apps: dict) -> dict:
        try:
            return self.server.B.rt.rt(chain)
        except Exception:                           # noqa: BLE001
            import runtime
            return runtime.unknown(chain)

    def note(self, text: str) -> None:
        pass                                        # the mod's window shows its own status line

    def runtime(self) -> dict:
        try:
            d = self.client.web("state")
            d["available"] = True
            return d
        except AppsModOld as e:
            return {"available": False, "reason": "old", "text": str(e)}
        except AppsModError:
            return {"available": False, "reason": "down", "text": "мод «Приложения» не запущен - состояние TUN недоступно"}

    def _web(self, op: str, timeout: Optional[float] = None, **args) -> dict:
        try:
            return self.client.web(op, timeout=timeout, **args)
        except AppsModOld as e:
            raise HTTPException(501, str(e))
        except AppsModRefused as e:
            raise HTTPException(404 if e.code == "not_found" else 409, str(e))
        except AppsModError:
            raise HTTPException(503, "мод «Приложения» не запущен")

    def log_lines(self, after: int = 0) -> list:
        return self._web("log", after=after).get("lines") or []

    def task(self, do: str) -> dict:
        return self._web("task", do=do)

    def traffic(self, sys_name: str, apps: dict, chains: dict, nodes: list) -> dict:
        return self._web("traffic", timeout=8.0, sys=sys_name)

    def update(self) -> dict:
        return self._web("update")

    def probe(self, port: int, nodes: list, chains: dict) -> bool:
        from vless2socks import chain_runtime
        ok, _ms = chain_runtime.probe(int(port))
        return bool(ok)

    def chain_check(self, cid: str, index: int, chain: dict, nodes: list) -> bool:
        mod = self.server.B.mod
        if mod is None:
            return False
        try:
            return bool(mod.check(cid, index, timeout=20.0).get("ok"))
        except Exception:                           # noqa: BLE001
            return False

    def path_of(self, sys_name: str, exe: str, stored: str) -> dict:
        return self.server._resolve_path(exe, stored)

    def reveal(self, path: str) -> dict:
        return self.server.open_path({"path": path})

    def sandbox_set(self, body: dict) -> dict:
        raise HTTPException(409, "только в песочнице")


@contextmanager
def store():
    """The store of the current mode under the section lock (and the sandbox host lock)."""
    with _lock:
        if ctx.live():
            yield LiveStore()
            return
        h = ctx.host()
        from main_ui.sandbox.mod_apps import SandboxStore
        with h.lock:
            yield SandboxStore(h.state)


# ── data helpers ──
class Data:
    """One request: apps / chains / nodes loaded fresh; `base` - "chains" as loaded (3-way merge on save)."""

    def __init__(self, s) -> None:
        self.s = s
        try:
            self.apps = apps_model.load(s.get)
        except Exception:                           # noqa: BLE001
            self.apps = apps_model.empty()
        try:
            self.chains = cm.load(s.get)
        except Exception:                           # noqa: BLE001
            self.chains = cm.empty()
        self.base = copy.deepcopy(self.chains)
        self.nodes = [n for n in (s.nodes() or []) if isinstance(n, dict) and n.get("sid")]

    def app(self, sys_name: str) -> dict:
        _, app = apps_model.find_app(self.apps, sys_name)
        if app is None:
            raise HTTPException(404, f"нет программы {sys_name}")
        return app

    def inst(self, iid: str) -> dict:
        inst = apps_model.instance(self.apps, iid)
        if inst is None:
            raise HTTPException(404, f"нет приложения {iid}")
        return inst

    def chain(self, cid: str) -> dict:
        c = cm.find(self.chains, cid)
        if c is None:
            raise HTTPException(404, t("chain_error", error=t("chain_missing")))
        return c

    def app_chain(self, app: dict) -> Optional[dict]:
        for cid in apps_model.chain_ids(app):
            c = cm.find(self.chains, cid)
            if c is not None:
                return c
        return None

    def shown_chain(self, sys_name: str) -> dict:
        c = self.app_chain(self.app(sys_name))
        if c is None:
            raise HTTPException(404, t("chain_error", error=t("chain_missing")))
        return c

    def editable(self, sys_name: str) -> dict:
        c = self.shown_chain(sys_name)
        if cm.is_service(c):
            raise HTTPException(409, t("chain_error", error=cm.SERVICE_LOCKED))
        return c

    def save_apps(self) -> None:
        self.apps = apps_model.save(self.apps, self.s.set)

    def save_chains(self) -> None:
        if self.nodes:
            cm.refresh(self.chains, self.nodes, self.apps)
        self.chains = cm.save_merged(self.base, self.chains, prefer="mine", get=self.s.get, set_=self.s.set)
        self.base = copy.deepcopy(self.chains)

    def port_free(self):
        return None if self.s.live else (lambda _p: True)


def chain_clone_on(s) -> bool:
    """The switch "Создавать дубль цепочки" (settings CLONE_KEY): only a real true turns it on."""
    try:
        return s.get(CLONE_KEY, False) is True
    except Exception:                               # noqa: BLE001
        return False


def launch_ip_check_on(s) -> bool:
    """The switch "Проверять IP при запуске приложений" (settings LAUNCH_IP_CHECK_KEY): true by default."""
    try:
        v = s.get(LAUNCH_IP_CHECK_KEY, True)
        return True if v is None else bool(v)
    except Exception:                               # noqa: BLE001
        return True


def gives_copy(chain: dict, sys_name: str, clone_on: bool) -> bool:
    """Choosing `chain` for the application `sys_name` gives the app a copy, not the chain itself: a service On-Bridge
    chain - always; an ordinary one - when the switch is on and the chain is not the app's own already."""
    if cm.is_service(chain):
        return True
    return bool(clone_on and sys_name and str(chain.get("owner") or "") != sys_name)


def _shown_name(node: Optional[dict], sid: str) -> str:
    if node:
        name = " ".join(str(node.get("name") or "").split())
        return name or str(node.get("sid") or sid)
    return sid


def _node_port(node: dict) -> Optional[int]:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        return int(str(node.get("listen", "")).rsplit(":", 1)[1])
    except (IndexError, ValueError, TypeError):
        return None


def node_json(n: dict) -> dict:
    return {"sid": n["sid"], "name": _shown_name(n, n["sid"]), "port": _node_port(n), "running": bool(n.get("running")),
            "transitioning": bool(n.get("transitioning")), "proto": n.get("proto") if "proto" in n else None,
            "groups": list(n.get("groups") or []) if "groups" in n else None,
            "workspaces": list(n.get("workspaces") or []) if "workspaces" in n else None,
            "reserved": bool(n.get("reserved"))}


def chain_view(d: Data, chain: dict) -> dict:
    """The picture of a chain (what chain_strip draws): hops with role, title, type, status, flags."""
    rt = d.s.chain_rt(chain, d.nodes, d.apps) or {}
    rhops = rt.get("hops") or []
    hops = chain.get("hops") or []
    out = []
    for i, h in enumerate(hops):
        r = rhops[i] if i < len(rhops) and isinstance(rhops[i], dict) else {}
        st = cm.find_set(d.chains, h.get("set") or "") if h.get("set") else None
        out.append({"index": i, "role": cm.role(i, len(hops)), "kind": h.get("kind"), "ref": h.get("ref"),
                    "title": cm.hop_title(h, d.nodes, d.apps), "proto": cm.hop_proto(h, d.nodes, d.apps) or "",
                    "status": r.get("status") or "unknown", "ping_ms": r.get("ping_ms"),
                    "fast": cm.hop_fast(h) or h.get("fast") is True, "reserve": cm.hop_reserve(h),
                    "set": (st or {}).get("name") or None, "socket": cm.hop_socket(h),
                    "lock": cm.lock_reason(chain, i) or None})
    left = cm.can_add(chain, "left", d.nodes, d.apps)
    right = cm.can_add(chain, "right", d.nodes, d.apps)
    state = rt.get("state") or "unknown"
    return {"id": chain["id"], "name": chain.get("name") or chain["id"], "port": chain.get("port") or None,
            "state": state, "ok": state == "up", "ping_ms": rt.get("ping_ms"), "exit_ip": rt.get("exit_ip"),
            "service": cm.is_service(chain), "owner": chain.get("owner") or "", "hops": out,
            "can_left": {"ok": bool(left[0]), "why": left[1] or ""},
            "can_right": {"ok": bool(right[0]), "why": right[1] or ""}, "draft": False}


def draft_default(app: dict) -> list:
    return [{"kind": "group", "ref": f"{app['sys']}.vless"}] if any(s["proto"] == "vless" for s in app["subs"]) else []


def clean_hops(raw: Any) -> list:
    out = []
    for h in raw or []:
        if isinstance(h, dict) and h.get("kind") in ("proxy", "group") and str(h.get("ref") or ""):
            out.append({"kind": h["kind"], "ref": str(h["ref"])})
    return out


def draft_view(d: Data, app: dict, hops: list) -> dict:
    fake = {"hops": hops}
    left = cm.can_add(fake, "left", d.nodes, d.apps)
    right = cm.can_add(fake, "right", d.nodes, d.apps)
    return {"id": "", "name": t("chain_new"), "port": None, "state": "unknown", "ok": None, "ping_ms": None,
            "exit_ip": None, "service": False, "owner": app["sys"], "draft": True,
            "hops": [{"index": i, "role": f"bridge{i + 1}", "kind": h["kind"], "ref": h["ref"],
                      "title": cm.hop_title(h, d.nodes, d.apps), "proto": cm.hop_proto(h, d.nodes, d.apps) or "",
                      "status": "unknown", "ping_ms": None, "fast": False, "reserve": False, "set": None,
                      "socket": False, "lock": None} for i, h in enumerate(hops)],
            "can_left": {"ok": bool(left[0]), "why": left[1] or ""},
            "can_right": {"ok": bool(right[0]), "why": right[1] or ""}}


def build_state(s) -> dict:
    d = Data(s)
    by_sid = {n["sid"]: n for n in d.nodes}
    nodes_known = bool(d.nodes) or s.live is False
    dups = apps_model.duplicate_exes(d.apps)
    insts = []
    for inst in d.apps["instances"]:
        apps_out = []
        for app in inst["apps"]:
            have = {x["proto"] for x in app["subs"]}
            subs = []
            for sub in app["subs"]:
                chain = sub["proto"] == apps_model.CHAIN
                items = []
                for x in sub["proxies"]:
                    if chain:
                        c = cm.find(d.chains, x)
                        v = chain_view(d, c) if c else None
                        items.append({"id": x, "name": apps_model.chain_name(d.chains, x) if c else x,
                                      "known": c is not None, "ok": bool(v and v["ok"]),
                                      "port": (c or {}).get("port") or None})
                    else:
                        n = by_sid.get(x)
                        items.append({"id": x, "name": _shown_name(n, x), "known": n is not None or not nodes_known,
                                      "running": bool(n and n.get("running")), "port": _node_port(n) if n else None})
                subs.append({"proto": sub["proto"], "key": apps_model.sub_sys(app, sub["proto"]),
                             "title": apps_model.proto_title(sub["proto"]), "chain": chain, "items": items})
            c = d.app_chain(app)
            apps_out.append({
                "sys": app["sys"], "name": app["name"], "exe": app["exe"], "path": app.get("path") or "",
                "subs": subs, "dup_others": [x for x in dups.get(app["exe"].lower(), []) if x != app["sys"]],
                "free_protos": [{"proto": p, "title": tl} for p, tl, _ in apps_model.PROTOS
                                if p not in have and p != apps_model.CHAIN],
                "can_chain": apps_model.CHAIN not in have,
                "chain": chain_view(d, c) if c else None,
                "draft_default": draft_default(app),
                "capps_n": len(apps_model.apps_of_chain(d.apps, c["id"])) if c else 0,
            })
        insts.append({"id": inst["id"], "name": inst["name"], "auto": bool(inst["auto"]), "apps": apps_out})
    nodes = [node_json(n) for n in d.nodes]
    return {
        "mode": "live" if s.live else "sandbox", "mock": not s.live,
        "watcher": bool(d.apps.get("watcher")), "instances": insts,
        "nodes": nodes, "legacy": bool(nodes) and not any(n["proto"] is not None for n in nodes),
        "host_up": bool(d.nodes) if s.live else True,
        "groups": s.groups(), "workspaces": s.workspaces(),
        "protos": [{"proto": p, "title": tl} for p, tl, _ in apps_model.PROTOS if p != apps_model.CHAIN],
        "chain_protos": list(cm.CHAIN_PROTOS),
        "chains_n": len([c for c in d.chains.get("chains") or [] if isinstance(c, dict)]),
        "chain_clone": chain_clone_on(s),
        "launch_ip_check": launch_ip_check_on(s),
        "runtime": s.runtime(),
    }


def rev_of(state: dict) -> str:
    rt = dict(state.get("runtime") or {})
    snap = dict(rt.get("snapshot") or {})
    snap.pop("retry_in", None)
    rt["snapshot"] = snap
    body = {k: v for k, v in state.items() if k != "runtime"}
    body["runtime"] = rt
    return hashlib.sha1(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


# ── routes: read ──
@router.get("/mod/apps/state")
def get_state():
    with store() as s:
        st = build_state(s)
    st["rev"] = rev_of(st)
    return st


@router.get("/mod/apps/chain_clone")
def get_chain_clone():
    """⚙ "Создавать дубль цепочки": settings "apps_chain_clone" -> {enabled} (no key - false)."""
    with store() as s:
        return {"enabled": chain_clone_on(s)}


@router.put("/mod/apps/chain_clone")
def put_chain_clone(body: Any = Body(...)):
    """{enabled: bool} - settings "apps_chain_clone"; 422 - not a bool. Nothing else changes: the chains already
    chosen stay as they are, the switch works from the next choice of a chain."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with store() as s:
        if chain_clone_on(s) != body["enabled"]:
            s.set(CLONE_KEY, body["enabled"])
            s.after_write()
        return {"enabled": chain_clone_on(s)}


@router.get("/mod/apps/launch_ip_check")
def get_launch_ip_check():
    """⚙ "Проверять IP при запуске приложений": settings "apps_launch_ip_check" -> {enabled} (no key - true)."""
    with store() as s:
        return {"enabled": launch_ip_check_on(s)}


@router.put("/mod/apps/launch_ip_check")
def put_launch_ip_check(body: Any = Body(...)):
    """{enabled: bool} - settings "apps_launch_ip_check"; 422 - not a bool."""
    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(422, "enabled: true или false")
    with store() as s:
        if launch_ip_check_on(s) != body["enabled"]:
            s.set(LAUNCH_IP_CHECK_KEY, body["enabled"])
            s.after_write()
        return {"enabled": launch_ip_check_on(s)}


@router.post("/mod/apps/verify_ip")
def verify_ip(body: dict = Body(...)):
    """On-demand IP check for one configured app: {sys, toast?} -> VerifyResult dict."""
    sys_name = str(body.get("sys") or "").strip()
    want_toast = bool(body.get("toast", False))
    if not sys_name:
        raise HTTPException(422, "нужен sys")
    with store() as s:
        d = Data(s)
        inst, app = apps_model.find_app(d.apps, sys_name)
        if inst is None or app is None:
            raise HTTPException(404, f"нет программы {sys_name}")
        if not s.live:
            rt = s.runtime()
            snap = (rt.get("snapshot") or {}) if isinstance(rt, dict) else {}
            tun_ok = bool(d.apps.get("watcher")) and bool(inst.get("auto", True)) and snap.get("tun") == "running"
            rules = apps_model.rules(d.apps, d.nodes, only_auto=False, chains=d.chains)
            rule = next((r for r in rules if any(a.lower() == app["exe"].lower() for a in r.apps)), None)
            port = int(rule.ports[0]) if (rule and rule.ports) else 0
            ok = bool(tun_ok and port)
            return {
                "ok": ok,
                "app_sys": app["sys"],
                "app_name": app["name"],
                "exe": app["exe"],
                "port": port,
                "target_name": (d.app_chain(app) or {}).get("name") or (f":{port}" if port else ""),
                "detected_ip": "203.0.113.200" if ok else "",
                "expected_ip": "203.0.113.200" if ok else "",
                "country": "Germany" if ok else "",
                "tun_name": "v2s-system" if tun_ok else "",
                "tun_ok": tun_ok,
                "title": "IP: 203.0.113.200 (Germany)" if ok else ("TUN не активен!" if not tun_ok else "Прокси не назначен"),
                "detail": "IP совпадает · TUN v2s-system (песочница)" if ok else "Проверьте Watcher / прокси (песочница)",
            }
        apps_snap = copy.deepcopy(d.apps)
        chains_snap = copy.deepcopy(d.chains)
        nodes_snap = copy.deepcopy(d.nodes)
        inst_snap = copy.deepcopy(inst)
        app_snap = copy.deepcopy(app)
    from vless2socks.app_ip_guard import spawn_detached_toast, verify_app_ip
    try:
        chain_state = cm.load_state()
    except Exception:
        chain_state = {}
    res = verify_app_ip(inst_snap, app_snap, apps_snap, nodes_snap, chains_snap, chain_state)
    if want_toast:
        spawn_detached_toast(res)
    return res.to_dict()


@router.get("/mod/apps/log")
def get_log(after: int = 0):
    with store() as s:
        return {"lines": s.log_lines(after)}


def _group_items(d: Data, own: str) -> list:
    own_items, other = [], []
    for inst in d.apps["instances"]:
        for app in inst["apps"]:
            for sub in apps_model.proxy_subs(app):
                item = {"ref": apps_model.sub_sys(app, sub["proto"]), "proto": sub["proto"],
                        "title": f"{inst['name']} › {app['name']} · {apps_model.proto_title(sub['proto'])}"}
                (own_items if app["sys"] == own else other).append(item)
    return own_items + other


def _hops_for(d: Data, app: dict, body_hops: Any) -> tuple[Optional[dict], list]:
    c = d.app_chain(app)
    if c is not None:
        return c, list(c["hops"])
    hops = clean_hops(body_hops) if body_hops is not None else draft_default(app)
    return None, hops


@router.post("/mod/apps/hop_candidates")
def hop_candidates(body: dict = Body(...)):
    """{sys, index, replace, hops?(draft)} -> rows of the hop picker: groups of the applications (hop 1 only), then
    every proxy; `reason` - why it cannot take the place (chains_model.hop_problem), "" - allowed."""
    with store() as s:
        d = Data(s)
        app = d.app(str(body.get("sys") or ""))
        chain, hops = _hops_for(d, app, body.get("hops"))
        index = int(body.get("index") or 0)
        replace = bool(body.get("replace"))
        if not 0 <= index <= len(hops) or (replace and index >= len(hops)):
            raise HTTPException(422, "нет такого места в цепочке")
        base = list(hops) if replace else list(hops[:index]) + [{"kind": "proxy", "ref": ""}] + list(hops[index:])
        cid = chain["id"] if chain else ""

        def problem(h):
            try:
                return cm.hop_problem(base, index, h, d.nodes, d.apps, chain_id=cid) or ""
            except Exception as e:                  # noqa: BLE001
                return str(e)
        rows = []
        if index == 0:
            for g in _group_items(d, app["sys"]):
                h = {"kind": "group", "ref": g["ref"]}
                rows.append({"hop": h, "title": g["title"], "proto": g["proto"], "node": None, "reason": problem(h)})
        for n in d.nodes:
            h = {"kind": "proxy", "ref": n["sid"]}
            rows.append({"hop": h, "title": _shown_name(n, n["sid"]), "proto": n.get("proto") or "",
                         "node": node_json(n), "reason": problem(h)})
        rows.sort(key=lambda r: bool(r["reason"]))       # stable: allowed first, each part in its order
        current = hops[index] if replace else None
        role = (cm.role(index, len(hops)) if chain else f"bridge{index + 1}") if replace else \
            ("bridge1" if index == 0 else "выход")
        return {"rows": rows, "current": current, "protos": list(cm.CHAIN_PROTOS) if index > 0 else [],
                "title": t("hop_pick_role", role=role, app=app["name"])}


@router.post("/mod/apps/draft")
def draft(body: dict = Body(...)):
    """{sys, hops} -> the picture of a chain not created yet (titles, types, what may be added)."""
    with store() as s:
        d = Data(s)
        app = d.app(str(body.get("sys") or ""))
        return draft_view(d, app, clean_hops(body.get("hops")))


@router.get("/mod/apps/chooser")
def chooser(sys: str = ""):
    """Every assembled chain for "Выбрать ▾" / "Другая ▾": the picture, owner, users, service, `problem` - why this
    application may not take it; `copy` - choosing it gives the app a copy (a service chain, or any chain not the
    app's own while "Создавать дубль цепочки" is on), `clone` - the name of the copy the app already has ("" - a new
    one will be made); `chain_clone` - the switch itself."""
    with store() as s:
        d = Data(s)
        app = d.app(sys) if sys else None
        shown = d.app_chain(app) if app else None
        clone_on = chain_clone_on(s)
        out = []
        for c in d.chains.get("chains") or []:
            if not isinstance(c, dict):
                continue
            service = cm.is_service(c)
            owner = str(c.get("owner") or "")
            inst, oapp = apps_model.find_app(d.apps, owner) if owner else (None, None)
            label = f"{inst['name']} › {oapp['name']}" if oapp is not None and inst is not None else owner
            problem = cm.app_chain_problem(d.chains, d.apps, c["id"], sys, d.nodes) if service else ""
            copy_ = bool(sys) and gives_copy(c, sys, clone_on)
            clone = cm.clone_of(d.chains, c["id"], owner=sys) if copy_ else None
            out.append({"id": c["id"], "name": c.get("name") or c["id"], "view": chain_view(d, c), "owner": label,
                        "users": cm.users(d.apps, c["id"]), "service": service, "problem": problem or "",
                        "copy": copy_,
                        "clone": (clone.get("name") or clone["id"]) if clone else "",
                        "search": " ".join(cm.hop_title(h, d.nodes, d.apps) for h in c.get("hops") or [])})
        return {"items": out, "current": shown["id"] if shown else "", "chain_clone": clone_on,
                "title": t("chooser_title", app=app["name"]) if app else t("chooser_title_plain")}


def _new_set_types(d: Data, h: dict) -> list:
    if cm.hop_reserve(h):
        return list(cm.RESERVE_PROTOS)
    tp = cm.hop_type(h, d.nodes, d.apps)
    return [tp] if tp else []


@router.get("/mod/apps/hop_menu")
def hop_menu(sys: str, index: int):
    """The items of the hop menu of the mini editor (Избранное ▸, ⚡, 🛡) with their states."""
    with store() as s:
        d = Data(s)
        chain = d.shown_chain(sys)
        hops = chain["hops"]
        if not 0 <= index < len(hops):
            raise HTTPException(404, f"нет звена {index}")
        h = hops[index]
        proxy = h.get("kind") == "proxy"
        service = cm.is_service(chain)
        tp = cm.hop_type(h, d.nodes, d.apps)
        want = cm.hop_set_types(h, d.nodes, d.apps)
        sets = [{"id": st["id"], "name": st["name"],
                 "n": len(cm.set_members(d.chains, st["id"], d.nodes, types=want))}
                for st in cm.sets_for(d.chains, tp, hop_=h, nodes=d.nodes)]
        cur = cm.find_set(d.chains, h.get("set") or "")
        types = _new_set_types(d, h)
        return {"sets": sets, "current": str(h.get("set") or ""), "current_name": (cur or {}).get("name") or "",
                "sets_ok": bool(proxy and not service and index != cm.node_index(chain) and not cm.hop_socket(h)),
                "fast": h.get("fast") is True, "fast_ok": bool(proxy and not (service and index)),
                "reserve": cm.hop_reserve(h), "reserve_ok": bool(proxy and index >= 1 and not service),
                "new_types": types, "new_label": t("fav_new", type=" + ".join(cm.proto_title(x) for x in types) or "?"),
                "count": len(hops), "service": service}


@router.get("/mod/apps/wizard")
def wizard(step: int = 1, sys: str = ""):
    """One step of "⚡ Цепочка из избранного…": the fitting favorites with their counts."""
    with store() as s:
        d = Data(s)
        app = d.app(sys)
        if step == 1:
            tp, types, hop_ = "vless", ["vless"], None
        else:
            types = list(cm.RESERVE_PROTOS)
            tp, hop_ = types[0], {"kind": "proxy", "ref": "-", "reserve": True}
        sets = cm.sets_for(d.chains, tp) if hop_ is None else cm.sets_for(d.chains, tp, hop_=hop_, nodes=d.nodes)
        items = [{"id": st["id"], "name": st["name"], "n": len(cm.set_members(d.chains, st["id"], d.nodes, types=types))}
                 for st in sets]
        tt = " + ".join(cm.proto_title(x) for x in types)
        return {"items": items, "types": types, "reserve": step != 1,
                "title": t("fav_step1_title" if step == 1 else "fav_step2_title", app=app["name"]),
                "head": t("fav_step1_head" if step == 1 else "fav_step2_head"), "new_label": t("fav_new", type=tt),
                "new_title": t("fav_set_title_new", type=tt)}


@router.post("/mod/apps/set_candidates")
def set_candidates(body: dict = Body(...)):
    """{types, reserve, sys?, index?} -> proxies of the types for the favorites dialog; `reason` - why it cannot be
    reserved (reserve only), "" - may be chosen."""
    with store() as s:
        d = Data(s)
        types = [str(x) for x in body.get("types") or [] if x]
        cid = ""
        if body.get("sys") and body.get("index") is not None:
            try:
                cid = d.shown_chain(str(body["sys"]))["id"]
            except HTTPException:
                cid = ""
        rows = []
        for n in d.nodes:
            if types and (n.get("proto") or "") not in types:
                continue
            reason = cm.reserve_problem(n["sid"], d.nodes, d.apps, d.chains, cid) if body.get("reserve") else ""
            rows.append({**node_json(n), "reason": reason or ""})
        return {"rows": rows}


@router.get("/mod/apps/capps")
def capps(cid: str):
    """The page "+ App.exe": the programs going through the chain (app_list_page.rows_of) with their paths."""
    import app_list_page
    with store() as s:
        d = Data(s)
        c = d.chain(cid)
        rows = app_list_page.rows_of(d.apps, cid)
        out = []
        for r in rows:
            item = {"sys": r.key, "name": r.name, "exe": r.exe, "instance": r.instance, "others": r.others,
                    "path": r.stored or None, "found": None, "source": None}
            try:
                item.update(s.path_of(r.key, r.exe, r.stored))
            except Exception:                       # noqa: BLE001
                pass
            out.append(item)
        return {"chain": {"id": c["id"], "name": c.get("name") or c["id"], "port": c.get("port") or None,
                          "service": cm.is_service(c)},
                "subtitle": t("capps_sub", name=c.get("name") or cid, port=c.get("port") or "—", n=len(out)),
                "rows": out}


# ── routes: actions ──
def _done(d: Data, text: str = "", **extra) -> dict:
    if text:
        d.s.note(text)
    d.s.after_write()
    return {"ok": True, "status": text, **extra}


def _pick_check(d: Data, hops: list, index: int, h: dict, replace: bool, cid: str) -> None:
    base = list(hops) if replace else list(hops[:index]) + [{"kind": "proxy", "ref": ""}] + list(hops[index:])
    why = cm.hop_problem(base, index, h, d.nodes, d.apps, chain_id=cid)
    if why:
        raise HTTPException(409, t("chain_error", error=why))


def _hop_of(body: dict) -> dict:
    hops = clean_hops([body.get("hop")])
    if not hops:
        raise HTTPException(422, "hop: {kind: proxy|group, ref}")
    return hops[0]


def _clone_for(d: Data, cid: str, sys_name: str, app_name: str) -> tuple[Optional[dict], bool]:
    have = cm.clone_of(d.chains, cid, owner=sys_name)
    if have is not None:
        return have, False
    src = cm.find(d.chains, cid) or {}
    node = str(src.get("node") or "")
    if not cm.is_service(src):                      # "Discord · DE → KZ": a copy of an ordinary chain keeps its name
        what = str(src.get("name") or cid)
    elif node and d.nodes:
        what = cm.hop_title(cm.hop("proxy", node), d.nodes)
    else:
        what = str(src.get("name") or cid).replace("On-Bridge · ", "")
    try:
        clone = cm.clone_chain(d.chains, cid, d.nodes, owner=sys_name, name=f"{app_name} · {what}" if app_name else "")
    except Exception as e:                          # noqa: BLE001
        raise HTTPException(409, t("chain_error", error=str(e)))
    try:
        cm.allocate_port(d.chains, clone["id"], node_ports=d.nodes, is_free=d.port_free())
    except Exception:                               # noqa: BLE001 - the mod "chains" gives it when it starts
        pass
    return clone, True


def _stop_text(stops: list) -> str:
    return t("fav_stop_ask", nodes="\n".join(t("fav_stop_line", name=x.get("name") or x.get("sid"),
                                                  port=x.get("port") or "?") for x in stops))


def _free_chain_name(data: dict, base: str) -> str:
    taken = {c.get("name", "") for c in (data or {}).get("chains", [])}
    limit = getattr(cm, "MAX_NAME_LEN", 40)
    base = " ".join(str(base).split())[:limit]
    if base not in taken:
        return base
    n = 2
    while True:
        tail = f" {n}"
        name = base[:limit - len(tail)].rstrip() + tail
        if name not in taken:
            return name
        n += 1


def _wizard_set(data: dict, spec: Any, types: list) -> str:
    if not isinstance(spec, dict):
        raise ValueError("нет шага")
    if spec.get("id"):
        if cm.find_set(data, spec["id"]) is None:
            raise ValueError(t("chain_missing"))
        return spec["id"]
    res = spec.get("new")
    if not isinstance(res, dict):
        raise ValueError("не выбрано избранное")
    kinds = [x for x in res.get("types") or types if x in types] or list(types)
    return cm.new_set(data, res.get("name") or "", kinds[0], res.get("proxies") or [], types=kinds)["id"]


def act(s, op: str, a: dict) -> dict:  # noqa: C901 - one dispatch, like the window's methods
    d = Data(s)
    sys_name = str(a.get("sys") or "")

    # watcher / instances / programs
    if op == "watcher":
        d.apps["watcher"] = bool(a.get("on"))
        d.save_apps()
        return _done(d)
    if op == "instance_add":
        inst = apps_model.add_instance(d.apps, str(a.get("name") or ""))
        d.save_apps()
        return _done(d, iid=inst["id"])
    if op == "instance_rename":
        inst = d.inst(str(a.get("iid") or ""))
        inst["name"] = apps_model.clean_name(str(a.get("name") or ""), inst["name"])
        d.save_apps()
        return _done(d)
    if op == "instance_delete":
        d.inst(str(a.get("iid") or ""))
        apps_model.remove_instance(d.apps, str(a["iid"]))
        d.save_apps()
        return _done(d)
    if op == "instance_auto":
        inst = d.inst(str(a.get("iid") or ""))
        inst["auto"] = bool(a.get("on"))
        d.save_apps()
        return _done(d)
    if op == "app_add":
        d.inst(str(a.get("iid") or ""))
        exe = str(a.get("exe") or "").strip()
        if not exe:
            raise HTTPException(422, t("ask_program"))
        try:
            app = apps_model.add_app(d.apps, str(a["iid"]), exe, str(a.get("name") or ""))
        except (KeyError, ValueError) as e:
            raise HTTPException(422, str(e).strip("'\"") or "плохое имя программы")
        d.save_apps()
        return _done(d, sys=app["sys"])
    if op == "app_rename":
        app = d.app(sys_name)
        app["name"] = apps_model.clean_name(str(a.get("name") or ""), app["name"])
        d.save_apps()
        return _done(d)
    if op == "app_delete":
        d.app(sys_name)
        apps_model.remove_app(d.apps, sys_name)
        d.save_apps()
        return _done(d)

    # subgroups
    if op in ("sub_remove", "sub_move", "sub_set", "sub_order"):
        app = d.app(sys_name)
        proto = str(a.get("proto") or "")
        if op == "sub_remove":
            if not apps_model.remove_sub(app, proto):
                raise HTTPException(404, f"нет подгруппы {proto}")
        elif op == "sub_move":
            index = next((i for i, x in enumerate(app["subs"]) if x["proto"] == proto), -1)
            if not apps_model.move(app["subs"], index, int(a.get("delta") or 0)):
                return {"ok": True, "status": "", "changed": False}
        elif op == "sub_order":
            order = [str(x) for x in a.get("order") or []]
            have = [x["proto"] for x in app["subs"]]
            if sorted(order) != sorted(have):
                raise HTTPException(422, "order: все подгруппы приложения")
            by = {x["proto"]: x for x in app["subs"]}
            app["subs"] = [by[p] for p in order]
        else:
            if proto not in apps_model.PROXY_PROTOS:
                raise HTTPException(422, f"тип {proto}")
            sids = list(dict.fromkeys(str(x) for x in a.get("proxies") or [] if x))
            if not sids and not any(x["proto"] == proto for x in app["subs"]):
                return {"ok": True, "status": "", "changed": False}
            apps_model.set_proxies(app, proto, sids)
        d.save_apps()
        return _done(d)

    # the chain of an application
    if op == "chain_create":
        app = d.app(sys_name)
        if d.app_chain(app) is not None:
            raise HTTPException(409, "у приложения уже есть цепочка")
        hops = clean_hops(a.get("hops"))
        if not hops:
            raise HTTPException(422, t("chain_draft_no_bridge"))
        for i, h in enumerate(hops):
            _pick_check(d, hops[:i], i, h, False, "")
        chain = cm.new_chain(d.chains, hops, owner=sys_name, nodes=d.nodes, apps_data=d.apps, app_name=app["name"])
        try:
            cm.allocate_port(d.chains, chain["id"], node_ports=d.nodes, is_free=d.port_free())
        except Exception:                           # noqa: BLE001
            pass
        d.save_chains()
        apps_model.put_chain_first(app, chain["id"])
        d.save_apps()
        made = cm.find(d.chains, chain["id"]) or chain
        return _done(d, t("chain_created", name=made.get("name") or chain["id"], app=app["name"]), cid=chain["id"])
    if op in ("chain_insert", "chain_replace"):
        chain = d.editable(sys_name)
        index = int(a.get("index") or 0)
        h = _hop_of(a)
        replace = op == "chain_replace"
        if replace and not 0 <= index < len(chain["hops"]):
            raise HTTPException(404, f"нет звена {index}")
        if not replace:
            ok, why = cm.can_add(chain, "left" if index == 0 else "right", d.nodes, d.apps)
            if not ok:
                raise HTTPException(409, why)
        _pick_check(d, chain["hops"], index, h, replace, chain["id"])
        if replace:
            socket = cm.hop_socket(chain["hops"][index])
            cm.replace_hop(chain, index, h)
            if socket and h["kind"] == "proxy" and not cm.hop_socket(chain["hops"][index]):
                cm.set_hop_socket(chain, index, True)
        else:
            cm.insert_hop(chain, index, h)
        d.save_chains()
        return _done(d)
    if op == "chain_remove_hop":
        chain = d.editable(sys_name)
        if not cm.remove_hop(chain, int(a.get("index") or 0)):
            raise HTTPException(409, t("chain_last_hop"))
        d.save_chains()
        return _done(d)
    if op == "chain_move_hop":
        chain = d.editable(sys_name)
        if not cm.move_hop(chain, int(a.get("index") or 0), int(a.get("delta") or 0)):
            return {"ok": True, "status": "", "changed": False}
        d.save_chains()
        return _done(d)
    if op == "chain_rename":
        chain = d.editable(sys_name)
        try:
            cm.rename(d.chains, chain["id"], str(a.get("name") or ""))
        except (KeyError, ValueError) as e:
            raise HTTPException(422, str(e).strip("'\""))
        d.save_chains()
        return _done(d)
    if op == "chain_use":
        app = d.app(sys_name)
        cid = str(a.get("cid") or "")
        orig_cid = cid
        chain = d.chain(cid)
        text = ""
        if cm.is_service(chain):
            why = cm.app_chain_problem(d.chains, d.apps, cid, sys_name, d.nodes)
            if why:
                raise HTTPException(409, t("chooser_blocked", why=why))
            orig = chain.get("name") or cid
            clone, made = _clone_for(d, cid, sys_name, app["name"])
            if made:
                d.save_chains()
            cid = clone["id"]
            chain = cm.find(d.chains, cid) or clone
            text = t("chain_cloned" if made else "chain_clone_used", orig=orig, name=chain.get("name") or cid,
                     app=app["name"])
        elif gives_copy(chain, sys_name, chain_clone_on(s)):
            # "Создавать дубль цепочки": the app's own copy of the ordinary chain - the existing one or a new one
            orig = chain.get("name") or cid
            clone, made = _clone_for(d, cid, sys_name, app["name"])
            if made:
                d.save_chains()
            cid = clone["id"]
            chain = cm.find(d.chains, cid) or clone
            text = t("chain_dup_made" if made else "chain_dup_used", orig=orig, name=chain.get("name") or cid,
                     app=app["name"])
        apps_model.put_chain_first(app, cid)
        sub = next((x for x in app["subs"] if x["proto"] == apps_model.CHAIN), None)
        if sub is not None and orig_cid != cid:
            sub["proxies"] = [x for x in sub["proxies"] if x != orig_cid]
        d.save_apps()
        return _done(d, text or t("chain_used", name=chain.get("name") or cid, app=app["name"]), cid=cid)
    if op == "chain_bind_set":
        chain = d.editable(sys_name)
        index, set_id = int(a.get("index") or 0), str(a.get("set") or "")
        try:
            n = len(cm.bind_set(d.chains, chain, index, set_id, d.nodes).get("pool") or [])
        except (ValueError, IndexError, KeyError) as e:
            raise HTTPException(409, t("set_error", error=str(e).strip("'\"")))
        d.save_chains()
        st = cm.find_set(d.chains, set_id) if set_id else None
        return _done(d, t("set_bound", name=st["name"], n=n) if st else t("set_unbound"))
    if op == "chain_new_set":
        chain = d.editable(sys_name)
        index = int(a.get("index") or 0)
        if not 0 <= index < len(chain["hops"]):
            raise HTTPException(404, f"нет звена {index}")
        types = _new_set_types(d, chain["hops"][index])
        if not types:
            raise HTTPException(409, t("set_error", error="тип звена неизвестен"))
        kinds = [x for x in a.get("types") or types if x in types] or list(types)
        try:
            st = cm.new_set(d.chains, str(a.get("name") or ""), kinds[0], [str(x) for x in a.get("proxies") or []],
                            types=kinds)
        except (ValueError, KeyError) as e:
            raise HTTPException(422, t("set_error", error=str(e).strip("'\"")))
        err = ""
        try:
            cm.bind_set(d.chains, chain, index, st["id"], d.nodes)
        except (ValueError, IndexError) as e:
            err = str(e)
        d.save_chains()
        st = cm.find_set(d.chains, st["id"]) or st
        return _done(d, t("set_error", error=err) if err else
                     t("set_saved", name=st["name"], n=len(st.get("proxies") or [])), set=st["id"])
    if op == "chain_fast":
        chain = d.editable(sys_name)
        on = bool(a.get("on"))
        try:
            cm.set_hop_fast(chain, int(a.get("index") or 0), on)
        except (ValueError, IndexError, KeyError) as e:
            raise HTTPException(409, t("chain_error", error=str(e).strip("'\"")))
        d.save_chains()
        return _done(d, t("fast_on" if on else "fast_off"))
    if op == "chain_reserve":
        chain = d.editable(sys_name)
        index, on = int(a.get("index") or 0), bool(a.get("on"))
        if not 0 <= index < len(chain["hops"]):
            raise HTTPException(404, f"нет звена {index}")
        if on and not a.get("confirmed"):
            stops = cm.nodes_to_stop(chain, index, d.nodes)
            if stops:
                return {"ok": False, "confirm": _stop_text(stops), "title": t("fav_stop_title")}
        try:
            cm.set_hop_reserve(chain, index, on, d.nodes)
        except (ValueError, IndexError, KeyError) as e:
            raise HTTPException(409, t("chain_error", error=str(e).strip("'\"")))
        d.save_chains()
        return _done(d, t("reserve_on" if on else "reserve_off"))
    if op == "fav_chain":
        app = d.app(sys_name)
        exit_types = list(cm.RESERVE_PROTOS)
        mine = d.chains
        try:
            vsid = _wizard_set(mine, a.get("first"), ["vless"])
            wsid = _wizard_set(mine, a.get("second"), exit_types)
            vpool = cm.set_members(mine, vsid, d.nodes, types=["vless"])
            if not vpool:
                raise ValueError(t("fav_empty_vless", name=cm.find_set(mine, vsid)["name"]))
            wpool = [x for x in cm.set_members(mine, wsid, d.nodes, types=exit_types)
                     if not cm.reserve_problem(x, d.nodes, d.apps, mine, "")]
            if not wpool:
                raise ValueError(t("fav_empty_exit", name=cm.find_set(mine, wsid)["name"]))
            name = _free_chain_name(mine, t("fav_chain_name", app=app["name"]))
            chain = cm.new_chain(mine, [cm.hop("proxy", vpool[0]), cm.hop("proxy", wpool[0])], name=name,
                                 owner=sys_name, nodes=d.nodes, apps_data=d.apps, app_name=app["name"])
            cm.bind_set(mine, chain, 0, vsid, d.nodes)
            cm.set_hop_fast(chain, 0, True)
            cm.set_hop_reserve(chain, 1, True, d.nodes)
            cm.bind_set(mine, chain, 1, wsid, d.nodes)
            cm.set_hop_fast(chain, 1, True)
        except (ValueError, IndexError, KeyError) as e:
            raise HTTPException(409, t("chain_error", error=str(e).strip("'\"")))
        stops = cm.nodes_to_stop(chain, 1, d.nodes)
        if stops and not a.get("confirmed"):
            return {"ok": False, "confirm": _stop_text(stops), "title": t("fav_stop_title")}
        try:
            cm.allocate_port(mine, chain["id"], node_ports=d.nodes, is_free=d.port_free())
        except Exception:                           # noqa: BLE001
            pass
        d.save_chains()
        apps_model.put_chain_first(app, chain["id"])
        d.save_apps()
        made = cm.find(d.chains, chain["id"]) or chain
        return _done(d, t("fav_created", name=made.get("name") or chain["id"], app=app["name"]), cid=chain["id"])

    # the page "+ App.exe" of a chain
    if op == "capps_attach":
        cid = str(a.get("cid") or "")
        chain = d.chain(cid)
        exe = str(a.get("exe") or "").strip()
        if not exe:
            raise HTTPException(422, t("ask_program"))
        owner_inst, _ = apps_model.find_app(d.apps, str(chain.get("owner") or ""))
        try:
            app, _created = apps_model.attach_chain(d.apps, cid, exe, iid=(owner_inst or {}).get("id", ""))
        except ValueError as e:
            raise HTTPException(422, str(e))
        d.save_apps()
        return _done(d, t("capps_attached", app=app["name"], name=chain.get("name") or cid), sys=app["sys"])
    if op == "capps_detach":
        cid = str(a.get("cid") or "")
        chain = d.chain(cid)
        app = d.app(sys_name)
        if not apps_model.detach_chain(app, cid):
            raise HTTPException(404, "программа не идёт через эту цепочку")
        d.save_apps()
        return _done(d, t("capps_detached", app=app["name"], name=chain.get("name") or cid))

    # runtime of the mod
    if op == "task":
        do = str(a.get("do") or "")
        if do not in ("install", "remove"):
            raise HTTPException(422, "do: install | remove")
        return {"ok": True, **s.task(do)}
    if op == "update":
        return {"ok": True, **s.update()}
    if op == "traffic":
        d.app(sys_name)
        try:
            return {"ok": True, **s.traffic(sys_name, d.apps, d.chains, d.nodes)}
        except KeyError:
            raise HTTPException(404, f"нет программы {sys_name}")
    raise HTTPException(422, f"неизвестное действие {op}")


@router.post("/mod/apps/action")
def action(body: dict = Body(...)):
    """{op, ...args} - one change, as the button / menu item of the Tk window does (see act())."""
    op = str(body.get("op") or "")
    args = {k: v for k, v in body.items() if k != "op"}
    with store() as s:
        return act(s, op, args)


def _probe_target(s, d: Data, body: dict) -> tuple[str, Any]:
    kind = str(body.get("kind") or "")
    if kind == "proxy":
        n = next((x for x in d.nodes if x["sid"] == str(body.get("sid") or "")), None)
        return "port", (_node_port(n) if n else None)
    if kind == "chain":
        c = cm.find(d.chains, str(body.get("cid") or ""))
        return "port", ((c or {}).get("port") or None)
    if kind == "hop":
        app = d.app(str(body.get("sys") or ""))
        chain, hops = _hops_for(d, app, body.get("hops"))
        index = int(body.get("index") if body.get("index") is not None else -1)
        if index < 0:
            return "port", (chain or {}).get("port") or None
        if index == 0:
            ports = []
            for _sid, port, up in cm.hop1_candidates({"hops": hops}, d.nodes, d.apps) or []:
                if up and port and int(port) not in ports:
                    ports.append(int(port))
            return "ports", ports
        return "check", (chain, index)
    raise HTTPException(422, "kind: proxy | chain | hop")


@router.post("/mod/apps/probe")
def probe(body: dict = Body(...)):
    """A click on a globe: {kind: proxy, sid} | {kind: chain, cid} | {kind: hop, sys, index, hops?} -> {ok}.
    Blocking (generate_204 through the local port / CHECK of the mod chains) outside the section lock."""
    with store() as s:
        d = Data(s)
        how, target = _probe_target(s, d, body)
        if not s.live:                               # the sandbox answers at once (no network)
            if how == "port":
                return {"ok": bool(target) and s.probe(int(target), d.nodes, d.chains)}
            if how == "ports":
                return {"ok": any(s.probe(p, d.nodes, d.chains) for p in target)}
            chain, index = target
            return {"ok": bool(chain) and s.chain_check(chain["id"], index, chain, d.nodes)}
    s = LiveStore()
    if how == "port":
        return {"ok": bool(target) and s.probe(int(target), [], {})}
    if how == "ports":
        return {"ok": any(s.probe(p, [], {}) for p in target)}
    chain, index = target
    return {"ok": bool(chain) and s.chain_check(chain["id"], index, chain, [])}


@router.post("/mod/apps/reveal")
def reveal(body: dict = Body(...)):
    path = str(body.get("path") or "").strip()
    if not path:
        raise HTTPException(422, "нужен path")
    with store() as s:
        return s.reveal(path)


@router.post("/mod/apps/_sandbox")
def sandbox_set(body: dict = Body(...)):
    """Sandbox only (e2e / demo): {task?, code_stale?, chain_ok?: {cid: bool}, log?: text}."""
    if ctx.live():
        raise HTTPException(409, "только в песочнице")
    with store() as s:
        return s.sandbox_set(body)


# ── SSE ──
_last: dict = {"rev": None}


@ctx.poller(every=2.0)
def poll_mod_apps() -> list:
    try:
        with store() as s:
            st = build_state(s)
    except Exception:                               # noqa: BLE001
        return []
    rev = rev_of(st)
    if rev == _last["rev"]:
        return []
    first = _last["rev"] is None
    _last["rev"] = rev
    return [] if first else [("mod_apps", {"rev": rev})]
