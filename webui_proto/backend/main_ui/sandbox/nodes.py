"""Sandbox: shared demo nodes (state["nodes"]) + the shared node ops (same shapes as host_web/nodes.py).

A node here is the NODE of the node API (gui._node_dict) plus sandbox-only keys starting with "_" (the proxies tab
keeps its demo upstream there - fake, never real links). Tabs may add keys they need to their own seed or to
the nodes in their seed(), but must not rename these.
"""

from __future__ import annotations

import copy
import time

from main_ui.sandbox import sb_op

_FLAGS = {"NL": "🇳🇱", "DE": "🇩🇪", "FI": "🇫🇮", "US": "🇺🇸", "KZ": "🇰🇿"}


def _n(i: int, name: str, cc: str, proto: str, *, running=False, groups=(), system=False, work=False,
       telegram=False, bridge=False, on_bridge=False) -> dict:
    port = 1080 + i
    return {
        "sid": f"Proxy-{i}", "port": port, "listen": f"127.0.0.1:{port}", "name": name, "order": i,
        "running": running, "healthy": running, "transitioning": False,
        "system_proxy": system, "work_proxy": work, "telegram_proxy": telegram, "bridge": bridge,
        "bridge_node": bridge, "on_bridge": on_bridge,
        "ip": f"203.0.113.{10 + i}" if running else "", "country": cc if running else "",
        "flag": _FLAGS.get(cc, "") if running else "", "proto": proto, "server_key": f"srv{i:04d}",
        "key_hash": f"k{i:04d}" if proto in ("wireguard", "amneziawg") else "",
        "groups": list(groups), "workspaces": [], "ip_shown": f"203.0.113.{10 + i}" if running else "",
        "ip_at": "", "ip_confirmed": running, "chain_bridge": None, "onbridge_chain": None, "reserved": None,
        "awg_engine": "", "awg_active_engine": "", "awg_probe": None, "upstream_reason": "", "_awg_probe_done": False,
    }


SEED_NODES = [
    _n(1, "NL Amsterdam VLESS", "NL", "vless", running=True, groups=["g1"], system=True),
    _n(2, "DE Frankfurt VLESS", "DE", "vless", running=True, groups=["g1"], work=True),
    _n(3, "FI Helsinki VLESS", "FI", "vless", bridge=True, groups=["g2"]),
    _n(4, "US WireGuard", "US", "wireguard", running=True, telegram=True),
    _n(5, "KZ AmneziaWG", "KZ", "amneziawg", groups=["g2"]),
    _n(6, "SOCKS local", "NL", "socks5"),
    _n(7, "NL OpenVPN", "NL", "openvpn"),
    _n(8, "DE On-Bridge", "DE", "vless", on_bridge=True, running=True),
]


def seed() -> list:
    return copy.deepcopy(SEED_NODES)


def find(state: dict, sid: str) -> dict:
    for n in state["nodes"]:
        if n["sid"] == sid:
            return n
    from main_ui.ctx import HostError
    raise HostError(f"нет узла {sid}", "not_found")


def public(n: dict) -> dict:
    return {k: v for k, v in n.items() if not k.startswith("_")}


@sb_op("app.ping")
def ping(state, args):
    return {"api": 1, "version": "sandbox"}


@sb_op("nodes.list")
def nodes_list(state, args):
    return {"nodes": [public(n) for n in state["nodes"]]}


@sb_op("nodes.states")
def nodes_states(state, args):
    return {"states": [{k: n[k] for k in ("sid", "running", "healthy", "transitioning", "ip", "flag", "country")}
                       for n in state["nodes"]]}


def _set_running(n: dict, on: bool, *, settings_engine: str = "auto") -> None:
    if not on:
        n["running"] = n["healthy"] = False
        n["ip"] = n["ip_shown"] = ""
        n["ip_confirmed"] = False
        n["awg_active_engine"] = ""
        n["awg_probe"] = None
        n["upstream_reason"] = ""
        n["_awg_probe_done"] = False
        return
    i = int(n["sid"].split("-")[1])
    if n.get("proto") == "amneziawg":
        eff = str(n.get("awg_engine") or "").strip().lower() or str(settings_engine or "auto").strip().lower()
        if eff == "awg-wireproxy":
            n["running"] = True
            n["healthy"] = False
            n["_awg_probe_done"] = True
            n["awg_active_engine"] = "awg-wireproxy"
            n["upstream_reason"] = "TLS timeout (www.google.com)"
            n["awg_probe"] = {
                "ok": False, "tcp_http_ok": True, "tls_ok": False, "udp_ok": None,
                "ms": None, "stage": "tls", "error": "TLS timeout (www.google.com)", "checked_at": time.time(),
            }
            n["ip"] = n["ip_shown"] = ""
            n["ip_confirmed"] = False
            return
        active = "xray-native" if eff == "xray-native" else "mihomo"
        n["running"] = True
        n["healthy"] = True
        n["_awg_probe_done"] = True
        n["awg_active_engine"] = active
        n["upstream_reason"] = ""
        n["awg_probe"] = {
            "ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": True,
            "ms": 42, "stage": "ok", "error": "", "checked_at": time.time(),
        }
        n["ip"] = n["ip_shown"] = f"203.0.113.{10 + i}"
        return
    n["running"] = n["healthy"] = True
    n["ip"] = n["ip_shown"] = f"203.0.113.{10 + i}"


def _settings_awg_engine(state: dict) -> str:
    return str(((state.get("settings") or {}).get("values") or {}).get("awg_engine") or "auto")


@sb_op("nodes.start")
def nodes_start(state, args):
    n = find(state, args["sid"])
    if n.get("reserved"):
        from main_ui.ctx import HostError
        raise HostError(f"узел зарезервирован цепочкой {n['reserved'].get('name', '')}", "reserved")
    if (n.get("_hold") or {}).get("hold") == "pause":   # a start by the user clears the Watcher back-off pause
        n.pop("_hold", None)
    _set_running(n, True, settings_engine=_settings_awg_engine(state))
    return {"node": public(n)}


@sb_op("nodes.stop")
def nodes_stop(state, args):
    n = find(state, args["sid"])
    _set_running(n, False)
    return {"node": public(n)}


@sb_op("nodes.restart")
def nodes_restart(state, args):
    n = find(state, args["sid"])
    _set_running(n, True, settings_engine=_settings_awg_engine(state))
    return {"node": public(n)}


@sb_op("nodes.delete")
def nodes_delete(state, args):
    sids = [str(s) for s in args.get("sids") or []]
    deleted, refused = [], []
    for sid in sids:
        n = next((x for x in state["nodes"] if x["sid"] == sid), None)
        if n is None:
            refused.append({"sid": sid, "reason": "no such node"})
        elif n.get("reserved"):
            refused.append({"sid": sid, "reason": "reserved"})
        elif n.get("_sp_pinned") or n.get("_lock"):
            refused.append({"sid": sid, "reason": "protected"})
        elif len(state["nodes"]) - len(deleted) <= 1:
            refused.append({"sid": sid, "reason": "cannot delete the last proxy"})
        else:
            deleted.append(sid)
    state["nodes"] = [n for n in state["nodes"] if n["sid"] not in deleted]
    return {"deleted": deleted, "refused": refused}
