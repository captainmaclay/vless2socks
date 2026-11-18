"""host_web: shared node ops used by several tabs (Overview, Proxies). Never returns links / keys / passwords."""

from __future__ import annotations

from host_web import WebError, op


def find(app, sid: str):
    found = [i for i in app.instances if i.cfg.get("sid", "") == sid]
    if not found:
        raise WebError(f"нет узла {sid}", "not_found")
    if len(found) > 1:
        raise WebError(f"sid {sid} не уникален")
    return found[0]


def node(app, inst) -> dict:
    """The NODE of the node API (gui._node_dict) - names, ports, flags, IP, chain links; no secrets."""
    return app._node_dict(inst)


@op("nodes.list")
def nodes_list(app, args: dict) -> dict:
    return {"nodes": [node(app, i) for i in list(app.instances)]}


@op("nodes.states")
def nodes_states(app, args: dict) -> dict:
    """Light runtime state of every node (for 1 s polling): no workspaces / ip history work."""
    out = []
    for i in list(app.instances):
        geo = i.geo_info or {}
        out.append({"sid": i.cfg.get("sid", ""), "running": bool(i.running), "healthy": bool(i.healthy),
                    "transitioning": bool(i.is_transitioning), "ip": geo.get("ip", ""),
                    "flag": geo.get("flag", ""), "country": geo.get("country", "")})
    return {"states": out}


def _run(app, sid: str, what: str) -> dict:
    inst = find(app, sid)
    if what in ("start", "restart") and inst.is_reserved():
        raise WebError(str(inst.reserve_reason()), "reserved")
    if what in ("start", "restart"):
        fn = getattr(inst, "_user_start", None)        # a start by the user clears the Watcher back-off pause
        if callable(fn):
            try:
                fn()
            except Exception:
                pass
    if what == "start":
        if not inst.running and not inst.is_transitioning:
            inst.start_async()
    elif what == "stop":                               # allowed for a protected node too (as NODE_STOP)
        if inst.running and not inst.is_transitioning:
            inst.stop_async()
    elif what == "restart":
        if not inst.is_transitioning:
            inst.restart_async()
    return {"node": node(app, inst)}


@op("nodes.start")
def nodes_start(app, args: dict) -> dict:
    return _run(app, str(args["sid"]), "start")


@op("nodes.stop")
def nodes_stop(app, args: dict) -> dict:
    return _run(app, str(args["sid"]), "stop")


@op("nodes.restart")
def nodes_restart(app, args: dict) -> dict:
    return _run(app, str(args["sid"]), "restart")


@op("nodes.delete")
def nodes_delete(app, args: dict) -> dict:
    """NODE_DELETE semantics: protected / reserved refused, the last proxy stays."""
    import json
    sids = [str(s) for s in args.get("sids") or []]
    if not sids:
        raise WebError("не выбраны узлы", "bad_args")
    d = json.loads(app._ipc_node_delete(sids))
    if not d.get("ok"):
        raise WebError(str(d.get("error") or "отказ"))
    d.pop("ok", None)
    return d
