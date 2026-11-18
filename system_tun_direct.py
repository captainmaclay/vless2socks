"""The direct set of the main node "Главный узел - прямые" - the facade for the windows and host_web
(build/system_tun_direct_api.md; the model - chains_model, the probe - vless2socks/direct_probe.py).

`app` - gui.VlessApp (or a fake with `instances`). Call on the Tk thread. Nothing here blocks: the probe runs in a
background thread and its result is put into the set by the host (gui.VlessApp._system_tun_probe_done).

    view(app)        -> {"nodes": [{"sid", "name", "host", "port", "mode": "auto" | "manual", "ok": bool | None,
                         "ms": int | None, "checked": iso | None}], "probing": bool, "checked": iso | None,
                         "alive": int, "warning": str, "error": str}
    refresh(app)     -> the same view with "probing": True (the probe started / is running)
    add(app, sid)    -> the view (ValueError: no such proxy / not VLESS)
    remove(app, sid) -> the view (KeyError: not a member)
    candidates(app)  -> [{"sid", "name", "host", "port", "ok": bool | None}] - the VLESS proxies outside the set
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any, Optional

import chains_model


def _iso(at: Any) -> Optional[str]:
    """Epoch seconds -> ISO 8601 with the local offset ("2026-11-16T16:10:00+03:00"); None - no time."""
    if not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
        return None
    try:
        return datetime.fromtimestamp(at).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def nodes_of(app) -> list:
    """NODE_LIST-like rows of the proxies (gui.VlessApp._system_tun_nodes; a host without it - from instances)."""
    fn = getattr(app, "_system_tun_nodes", None)
    if fn is not None:
        return list(fn())
    import apps_model
    out = []
    for inst in list(getattr(app, "instances", None) or []):
        sid = str(inst.cfg.get("sid") or "")
        if not sid:
            continue
        try:
            port = int(str(inst.cfg.get("listen") or "").rsplit(":", 1)[1])
        except (IndexError, ValueError):
            port = 0
        out.append({"sid": sid, "proto": apps_model.proto_of_url(str(inst.cfg.get("url") or "")), "port": port,
                    "running": bool(getattr(inst, "running", False)), "name": str(inst.cfg.get("name") or sid),
                    "tun_bypass": inst.cfg.get("tun_bypass") is True})
    return out


def servers_of(app) -> dict:
    """{sid: (host, port)} of the proxy servers (from the links; no secrets)."""
    from vless2socks import chain_runtime
    out = {}
    for inst in list(getattr(app, "instances", None) or []):
        sid = str(inst.cfg.get("sid") or "")
        try:
            out[sid] = chain_runtime.server_dest(str(inst.cfg.get("url") or ""))
        except Exception:                            # noqa: BLE001
            continue
    return out


def prober_of(app):
    """The probe Controller of the host (vless2socks.direct_probe.controller()), None - no probe module."""
    fn = getattr(app, "_system_tun_prober", None)
    if fn is not None:
        return fn()
    try:
        from vless2socks import direct_probe
        return direct_probe.controller()
    except Exception:                                # noqa: BLE001
        return None


def _probe_state(app) -> dict:
    ctl = prober_of(app)
    return ctl.state() if ctl is not None else {}


def view(app) -> dict:
    """The direct set for the UI (the format - the module docstring / build/system_tun_direct_api.md)."""
    nodes, st = nodes_of(app), _probe_state(app)
    low = chains_model.direct_set_view(chains_model.load(), nodes, servers_of(app), st)
    rows = [{"sid": i["sid"], "name": i["name"], "host": i["host"], "port": i["port"], "mode": i["mode"],
             "ok": i["ok"], "ms": i["ms"], "checked": _iso(i["at"])} for i in low["items"]]
    return {"nodes": rows, "probing": bool(st.get("running")), "checked": _iso(st.get("at")),
            "alive": sum(1 for r in rows if r["ok"] is True), "warning": low["warning"],
            "error": low["problem"] or str(st.get("error") or "")}


def candidates(app) -> list:
    """The VLESS proxies that are not in the set (to add by hand), with the result of the last probe."""
    nodes, st, servers = nodes_of(app), _probe_state(app), servers_of(app)
    members = set(chains_model.direct_set_sids(chains_model.load()))
    results = st.get("results") if isinstance(st.get("results"), dict) else {}
    out = []
    for sid in chains_model.direct_probe_candidates(nodes):
        if sid in members:
            continue
        node = next((n for n in nodes if n["sid"] == sid), {})
        hp = servers.get(sid) or ("", 0)
        r = results.get(sid) if isinstance(results.get(sid), dict) else {}
        out.append({"sid": sid, "name": str(node.get("name") or sid), "host": str(hp[0] or ""),
                    "port": int(hp[1] or 0), "ok": r.get("ok") if isinstance(r.get("ok"), bool) else None})
    return out


def refresh(app) -> dict:
    """Start the direct probe now, in the background (also while the option is off); one is running - no second
    one. Returns the view with "probing": True when a probe runs."""
    ctl = prober_of(app)
    started = False
    if ctl is not None and not ctl.running:
        fn = getattr(app, "system_tun_reprobe", None)
        if fn is not None:
            started = bool(fn())
    out = view(app)
    out["probing"] = bool(started or (ctl is not None and ctl.running) or out["probing"])
    return out


def _edit(app, fn) -> None:
    nodes = nodes_of(app)
    data = chains_model.load()
    base = copy.deepcopy(data)
    fn(data, nodes)
    chains_model.save_merged(base, data)
    note = getattr(app, "_system_tun_notify_mods", None)
    if note is not None:
        note()
    tick = getattr(app, "_system_tun_tick", None)
    if tick is not None:
        try:
            tick()                                   # the chain / the bindings / the TUN follow at once
        except Exception:                            # noqa: BLE001
            pass


def add(app, sid: str) -> dict:
    """Add a VLESS proxy to the set by hand (a re-probe never removes it). ValueError - no such proxy / not VLESS."""
    _edit(app, lambda data, nodes: chains_model.direct_set_add(data, str(sid or ""), nodes))
    return view(app)


def remove(app, sid: str) -> dict:
    """Take a proxy out of the set. KeyError - it is not a member."""
    def fn(data, nodes):
        if not chains_model.direct_set_remove(data, str(sid or "")):
            raise KeyError(str(sid or ""))
    _edit(app, fn)
    return view(app)
