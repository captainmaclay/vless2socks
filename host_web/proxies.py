"""host_web: the Proxies tab (docs/main/api_proxies.md) - one node's fields, upstream, checks, log.

Everything runs on the Tk thread over the live ProxyInstance / VlessApp logic; edits are saved with app.save_all as in
Tk. Before a save the node's Tk widgets (if its tab is built) get the new values: VlessApp.save_all reads them
(ProxyInstance.get_config), a stale widget would put the old value back.

Secrets: no reply carries links, keys or passwords, except the explicit secret ops (proxies.secret,
proxies.export_conf - danger=True, token). Upstream summaries never fall back to the raw link; log lines are scrubbed.
Imports / subscriptions / On-Bridge / OpenVPN: proxies_extra.py (loaded from here).
"""

from __future__ import annotations

import re
import sys
import threading
import time
from typing import Any, Optional

from host_web import WebError, op
from host_web.nodes import find

AWG = ("amneziawg://", "awg://")
WG = ("wireguard://", "wg://")
SCHEMES = ("vless://", "socks5://", "socks://") + WG + AWG + ("openvpn://", "ovpn://")
UNSUPPORTED = ("vmess://", "trojan://", "ss://", "ssr://", "hysteria://", "hysteria2://", "hy2://", "tuic://")

# ── scrubbing: no link / key ever leaves through a log line or an error text ──
_LINK_RE = re.compile(r"\b(vless|vmess|trojan|ssr?|socks5?|wireguard|wg|amneziawg|awg|openvpn|ovpn|hy2|hysteria2?|tuic)"
                      r"://[^\s'\"<>]+", re.I)
_HTTP_RE = re.compile(r"\b(https?://[^\s/'\"<>?#]+)[/?#][^\s'\"<>]*", re.I)
_KEY_RE = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{40,}={0,2}")
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)


def scrub(text: Any) -> str:
    s = str(text)
    s = _LINK_RE.sub(lambda m: f"{m.group(1)}://***", s)
    s = _HTTP_RE.sub(lambda m: f"{m.group(1)}/***", s)
    s = _KEY_RE.sub("***", s)
    return _UUID_RE.sub("***", s)


def gui_module(app):
    """The module of gui.py in this process ("__main__" when gui.py runs as a script)."""
    for inst in list(getattr(app, "instances", []) or []):
        mod = sys.modules.get(type(inst).__module__)
        if mod is not None and hasattr(mod, "ProxyInstance"):
            return mod
    import gui                                    # noqa: PLC0415 - only when there is no node at all
    return gui


# ── hooks: the log ring sequence and the Killswitch check result (no change in gui.py) ──
_hooked: set = set()
_hook_lock = threading.Lock()


def hook(inst) -> None:
    cls = type(inst)
    if cls in _hooked:
        return
    with _hook_lock:
        if cls in _hooked:
            return
        orig_log = cls._log
        orig_state = cls._set_state

        def _log(self, msg):
            orig_log(self, msg)
            d = self.__dict__
            with _hook_lock:
                d["_web_seq"] = d.get("_web_seq", max(0, len(self.log_lines) - 1)) + 1
            ks = d.get("_web_ks")
            if ks and ks.get("state") == "running":
                text = str(msg)
                if "KILLSWITCH SAFE" in text or "системный туннель" in text:
                    ks.update(state="ok", text=scrub(text), at=time.time())
                elif "KILLSWITCH ALERT" in text or "УТЕЧКА" in text:
                    ks.update(state="fail", text=scrub(text), at=time.time())
                elif "Статус проверки" in text:
                    ks.update(state="info", text=scrub(text), at=time.time())

        def _set_state(self, state):
            if threading.current_thread() is threading.main_thread():
                self.__dict__["_web_state"] = state
            orig_state(self, state)

        cls._log = _log
        cls._set_state = _set_state
        _hooked.add(cls)


def seq_of(inst) -> int:
    with _hook_lock:
        return inst.__dict__.setdefault("_web_seq", len(inst.log_lines))


# ── node view ──
def proto_of(url: Any) -> str:
    u = str(url or "").strip().lower()
    if u.startswith("vless://"):
        return "vless"
    if u.startswith(("socks5://", "socks://")):
        return "socks5"
    if u.startswith(WG):
        return "wireguard"
    if u.startswith(AWG):
        return "amneziawg"
    if u.startswith(("openvpn://", "ovpn://")):
        return "openvpn"
    return ""


AWG_ENGINE_CHOICES = ("", "auto", "mihomo", "xray-native", "awg-wireproxy")


def _upstream_reason_of(inst) -> str:
    raw = getattr(inst, "upstream_reason", "") or getattr(inst, "_upstream_reason", "") or ""
    return scrub(raw) if raw else ""


def _awg_probe_of(inst, proto: str) -> Optional[dict]:
    if proto != "amneziawg":
        return None
    p = getattr(inst, "awg_probe", None)
    if not isinstance(p, dict):
        return None
    out = dict(p)
    if out.get("error"):
        out["error"] = scrub(out["error"])
    return out


def state_of(inst) -> str:
    st = inst.__dict__.get("_web_state", "")
    if inst.is_transitioning:
        return st if st in ("starting", "stopping") else ("stopping" if inst.running and st == "stopping" else "starting")
    if inst.running:
        if inst.healthy:
            return "running"
        if getattr(inst, "_awg_probe_done", False) or _upstream_reason_of(inst) or st == "error":
            return "error"
        return "starting"
    if callable(getattr(inst, "is_reserved", None)) and inst.is_reserved():
        return "reserved"
    return "error" if st == "error" else "stopped"


def summary_of(url: str) -> str:
    """One line about the upstream - host:port, type, remark; never the link (a broken one -> a plain note)."""
    url = str(url or "").strip()
    proto = proto_of(url)
    if not url:
        return ""
    try:
        from vless2socks.url import parse_proxy_url
        srv = parse_proxy_url(url, strict=False)
    except Exception:
        return "ссылка не разбирается" if proto else "неподдерживаемая ссылка"
    name = f"[{srv.remark}] " if getattr(srv, "remark", "") else ""
    addr = f"{srv.address}:{srv.port}"
    if proto == "vless":
        sec = getattr(srv, "security", "") or "none"
        net = getattr(srv, "network", "") or "tcp"
        return f"{name}{addr} (VLESS • {net} • {sec})"
    if proto == "socks5":
        user = f" • user: {srv.username}" if getattr(srv, "username", "") else " • no-auth"
        return f"{name}{addr} (SOCKS{getattr(srv, 'version', 5)}{user})"
    if proto in ("wireguard", "amneziawg"):
        ip = f" • IP: {','.join(srv.local_address)}" if getattr(srv, "local_address", None) else ""
        n = len(getattr(srv, "allowed_ips", None) or [])
        al = f" • Allowed: {n} subnets" if n else ""
        if proto == "amneziawg":
            awg = getattr(srv, "awg", None) or {}
            ob = f" • obfuscation: {len(awg)} params" if awg else " • no obfuscation"
            return f"{name}{addr} (AmneziaWG{ip}{ob}{al})"
        return f"{name}{addr} (WireGuard{ip}{al})"
    if proto == "openvpn":
        via = f" • через {srv.via}" if getattr(srv, "via", "") else ""
        return f"{name}{addr}/{getattr(srv, 'proto', 'udp')} (OpenVPN{via})"
    return f"{name}{addr}"


def _port_of(inst) -> int:
    try:
        return int(inst.get_listen()[1])
    except (ValueError, TypeError):
        return 0


def _order_text(v: float) -> str:
    return str(int(v)) if float(v).is_integer() else str(v)


def _call(app, name: str, *args, default=None):
    fn = getattr(app, name, None)
    if not callable(fn):
        return default
    try:
        return fn(*args)
    except Exception:
        return default


def row(app, inst) -> dict:
    """Light row of the side list."""
    geo = inst.geo_info or {}
    url = str(inst.cfg.get("url", ""))
    proto = proto_of(url)
    ob = inst.onbridge_chain() if hasattr(inst, "onbridge_chain") else None
    is_awg = proto == "amneziawg"
    return {
        "sid": inst.cfg.get("sid", ""), "name": inst.get_display_name(), "order": inst.get_order(),
        "port": _port_of(inst), "flag": geo.get("flag", ""), "country": geo.get("country", ""),
        "proto": proto, "has_url": bool(url.strip()), "state": state_of(inst),
        "running": bool(inst.running), "healthy": bool(inst.healthy),
        "unhealthy": bool(inst.running and not inst.healthy),
        "upstream_reason": _upstream_reason_of(inst),
        "awg_engine": str(inst.cfg.get("awg_engine") or "") if is_awg else "",
        "awg_active_engine": str(getattr(inst, "awg_active_engine", "") or "") if is_awg else "",
        "awg_probe": _awg_probe_of(inst, proto),
        "transitioning": bool(inst.is_transitioning),
        "system_proxy": inst.is_system_proxy(), "work_proxy": inst.is_work_proxy(),
        "telegram_proxy": inst.is_telegram_proxy(), "bridge": inst.is_bridge_node(),
        "onbridge": bool(ob), "reserved": bool(_call(inst, "is_reserved", default=False)),
        "groups": _call(inst, "get_group_ids", default=[]) or [],
        "killswitch": bool(inst.cfg.get("killswitch", _port_of(inst) == 1015)),
        "tun_bypass": inst.cfg.get("tun_bypass") is True,
        **hold_of(inst),
    }


def hold_of(inst) -> dict:
    """Watcher stop-list / back-off pause (node_backoff): hold "stop" | "pause" | "", hold_until (Unix time, 0 when not
    paused) and hold_text ("HH:MM" of the pause end)."""
    try:
        import node_backoff
        v = node_backoff.view(inst)
        return {"hold": v["hold"], "hold_until": v["until"], "hold_text": v["until_text"]}
    except Exception:
        return {"hold": "", "hold_until": 0, "hold_text": ""}


def user_start(inst) -> None:
    """A start by the user from the web UI: the back-off pause of the node is cleared (ProxyInstance._user_start)."""
    fn = getattr(inst, "_user_start", None)
    if callable(fn):
        try:
            fn()
        except Exception:
            pass


def detail(app, inst) -> dict:
    """Everything the node panel shows (no secrets)."""
    hook(inst)
    d = row(app, inst)
    G = gui_module(app)
    h, p = inst.get_listen()
    url = str(inst.cfg.get("url", ""))
    geo = inst.geo_info or {}
    try:
        ipv = inst.ip_view()
    except Exception:
        ipv = {"ip": "", "flag": "", "country": "", "updated_at": 0, "stable_days": 0, "confirmed": False}
    try:
        ip_sum = inst.ip_summary()
    except Exception:
        ip_sum = ""
    cb = _call(inst, "chain_bridge")
    res = _call(inst, "chain_reserve")
    ob = _call(inst, "onbridge_chain")
    label = _call(app, "_node_tag_label", inst, default=("", "")) or ("", "")
    try:
        cb_text = G.chain_bridge_text(cb, app) if cb else ""
    except Exception:
        cb_text = ""
    try:
        ob_text = G.onbridge_text(app, ob) if ob else ""
    except Exception:
        ob_text = ""
    try:
        geo_text = inst._format_geo_text()
    except Exception:
        geo_text = ""
    ks = inst.__dict__.get("_web_ks")
    d.update({
        "host": h, "listen": f"{h}:{p}", "http_port": inst.get_http_port(), "order_text": _order_text(inst.get_order()),
        "geo_text": geo_text, "verified": bool(geo.get("verified")),
        "upstream_summary": summary_of(url),
        "on_bridge_classic": bool(inst.cfg.get("on_bridge")) and not ob,
        "onbridge_chain": {"id": ob.get("id", ""), "name": ob.get("name", ""), "text": ob_text} if ob else None,
        "onbridge_refusal": _call(inst, "onbridge_refusal", default="") or "",
        "chain_bridge": ({"chain": cb.get("chain", ""), "port": cb.get("port"), "text": cb_text} if cb and not ob else None),
        "reserved": ({"chain": res.get("chain", ""), "name": G.chain_reserve_name(res)} if res else None),
        "reserve_reason": (_call(inst, "reserve_reason", default="") or "") if res else "",
        "route_lock": _call(app, "_node_lock_reason", inst, default="") or "",
        "tag_label": {"text": label[0] or "", "color": label[1] or ""},
        "subscription": str(inst.cfg.get("subscription", "") or ""),
        "ip": {"ip": ipv.get("ip", ""), "flag": ipv.get("flag", ""), "country": ipv.get("country", ""),
               "summary": ip_sum, "confirmed": bool(ipv.get("confirmed")),
               "stable_days": int(ipv.get("stable_days") or 0), "at": ipv.get("updated_at", 0) or 0},
        "globe": _call(app, "_globe_state", inst, default="idle") or "idle",
        "ks_check": dict(ks) if ks else None,
        "log_seq": seq_of(inst),
    })
    return d


def _changed(app, inst, *, tabs: bool = True) -> None:
    """After an edit: widgets <- cfg, save_all, redraw (Tk tab, Overview card)."""
    push_widgets(inst)
    app.save_all()
    for name in ("update_overview_card",):
        _call(app, name, inst)
    if tabs:
        _call(app, "refresh_current_page_tabs")


def push_widgets(inst) -> None:
    """The node's Tk widgets (when its tab is built) take the values of cfg - save_all reads the widgets."""
    def setv(var, val):
        if var is not None:
            try:
                var.set(val)
            except Exception:
                pass

    def sete(entry, val):
        if entry is None:
            return
        try:
            st = str(entry.cget("state"))
            entry.config(state="normal")
            entry.delete(0, "end")
            entry.insert(0, val)
            entry.config(state=st)
        except Exception:
            pass

    url = str(inst.cfg.get("url", "") or "")
    proto = proto_of(url) or "vless"
    setv(getattr(inst, "proto_var", None), proto)
    sete(getattr(inst, "url_entry", None), url if proto == "vless" else "")
    h, p = inst.get_listen()
    sete(getattr(inst, "host_entry", None), h)
    sete(getattr(inst, "port_entry", None), p)
    setv(getattr(inst, "killswitch_var", None), bool(inst.cfg.get("killswitch", p == "1015")))
    for var, key in (("system_proxy_var", "system_proxy"), ("work_proxy_var", "work_proxy"),
                     ("telegram_proxy_var", "telegram_proxy"), ("bridge_node_var", "bridge")):
        if key in inst.cfg:
            setv(getattr(inst, var, None), bool(inst.cfg.get(key)))


def node(app, sid: str):
    inst = find(app, sid)
    hook(inst)
    return inst


# ── reads ──
@op("proxies.list")
def proxies_list(app, args: dict) -> dict:
    insts = list(app.instances)
    for i in insts[:1]:
        hook(i)
    ws = None
    try:
        import proxy_watcher
        w = proxy_watcher.scope_ws()
        ws = {"id": w.get("id", ""), "name": w.get("name", "")} if w else None
    except Exception:
        ws = None
    try:
        classic = int(app._onbridge_classic_count())
    except Exception:
        classic = 0
    return {"items": [row(app, i) for i in insts], "workspace": ws, "classic_onbridge": classic}


@op("proxies.get")
def proxies_get(app, args: dict) -> dict:
    return {"node": detail(app, node(app, str(args["sid"])))}


@op("proxies.checks")
def proxies_checks(app, args: dict) -> dict:
    """Light view of the watched nodes for the SSE poller: state, globe, killswitch check, geo, IP line."""
    out = {}
    for sid in [str(s) for s in args.get("sids") or []][:8]:
        try:
            inst = node(app, sid)
        except WebError:
            continue
        ks = inst.__dict__.get("_web_ks")
        try:
            geo_text = inst._format_geo_text()
        except Exception:
            geo_text = ""
        try:
            ip_sum = inst.ip_summary()
        except Exception:
            ip_sum = ""
        proto = proto_of(inst.cfg.get("url"))
        out[sid] = {"state": state_of(inst), "healthy": bool(inst.healthy),
                    "unhealthy": bool(inst.running and not inst.healthy),
                    "upstream_reason": _upstream_reason_of(inst),
                    "awg_active_engine": str(getattr(inst, "awg_active_engine", "") or "") if proto == "amneziawg" else "",
                    "awg_probe": _awg_probe_of(inst, proto),
                    "globe": _call(app, "_globe_state", inst, default="idle") or "idle",
                    "ks": (ks or {}).get("state", ""), "geo": geo_text, "ip": ip_sum, "seq": seq_of(inst),
                    "flag": (inst.geo_info or {}).get("flag", "")}
    return {"checks": out}


@op("proxies.log")
def proxies_log(app, args: dict) -> dict:
    """Tail of the node's log after `after` (a sequence number; 0 - the whole tail of 500 lines). Lines scrubbed."""
    inst = node(app, str(args["sid"]))
    seq = seq_of(inst)
    after = int(args.get("after") or 0)
    lines = list(inst.log_lines)
    if after > 0:
        new = max(0, seq - after)
        lines = lines[-new:] if new else []
    return {"seq": seq, "lines": [scrub(x) for x in lines]}


@op("proxies.ip_history")
def proxies_ip_history(app, args: dict) -> dict:
    import ip_history
    inst = node(app, str(args["sid"]))
    port = _port_of(inst)
    try:
        head = f"IP {inst.ip_summary()}" if inst.ip_view().get("ip") else "IP ещё не подтверждён"
    except Exception:
        head = ""
    items = [("ip", r) for r in (ip_history.history(port) if port else [])]
    items += [("bridge", r) for r in (ip_history.bridge_history(port) if port else [])]
    items.sort(key=lambda kr: kr[1].get("to", kr[1].get("at", 0)) or 0, reverse=True)
    rows = []
    for kind, r in items:
        if kind == "bridge" and "event" in r:
            ev = r["event"]
            text = {"on": "On-Bridge включён", "off": "On-Bridge выключен"}.get(ev) or (
                "мост: авто" if r.get("port") is None else
                f"мост: :{r['port']}" + (" (только он)" if r.get("strict") else ""))
            rows.append({"kind": "event", "from": r.get("at", 0), "to": 0, "n": 0, "result": "🌉", "ip": "", "info": text})
        else:
            ok = bool(r.get("ok"))
            info = r.get("country", "") if ok else scrub(r.get("error", ""))
            if kind == "bridge":
                info = f"🌉 :{r.get('port', '')} {r.get('name', '')}".rstrip() + " · " + info
            rows.append({"kind": kind, "from": r.get("from", 0), "to": r.get("to", 0), "n": int(r.get("n", 1) or 1),
                         "result": ("🌉" if kind == "bridge" else "") + ("✓" if ok else "✗"),
                         "ip": r.get("ip", "") if ok else "", "info": info})
    return {"head": head, "days": getattr(ip_history, "RETENTION_DAYS", 60), "rows": rows}


@op("proxies.secret", danger=True)
def proxies_secret(app, args: dict) -> dict:
    """SECRET: the node's link (the 👁 / 📋 of the upstream). Never logged."""
    inst = node(app, str(args["sid"]))
    return {"sid": inst.cfg.get("sid", ""), "proto": proto_of(inst.cfg.get("url")), "url": str(inst.cfg.get("url", ""))}


# ── edits ──
def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def parse_order(raw) -> float:
    s = str(raw).strip().replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        raise WebError("Введите число (например 0, 1, 1.5)", "bad_args")
    if v != v or v in (float("inf"), float("-inf")):
        raise WebError("Введите число (например 0, 1, 1.5)", "bad_args")
    if v < 0:
        raise WebError("Номер не может быть отрицательным (минимум 0)", "bad_args")
    return v


def check_listen(app, inst, host: str, port) -> tuple[str, int]:
    """Stricter than Tk (SPEC 2.4): host without spaces, port 1..55535 (HTTP = port + 10000), not another node's."""
    host = str(host or "").strip() or "127.0.0.1"
    if any(c.isspace() for c in host) or len(host) > 253:
        raise WebError("Некорректный адрес (host)", "bad_args")
    try:
        p = int(str(port).strip())
    except (TypeError, ValueError):
        raise WebError("Порт - целое число 1..55535", "bad_args")
    if not 1 <= p <= 55535:
        raise WebError("Порт - целое число 1..55535 (HTTP-порт = порт + 10000)", "bad_args")
    for other in app.instances:
        if other is inst:
            continue
        op_ = _port_of(other)
        if op_ and p in (op_, op_ + 10000, op_ - 10000):
            raise WebError(f"Порт {p} занят узлом {other.get_display_name()} (:{op_})", "port_taken")
    return host, p


def _set_listen(app, inst, host: str, port: int) -> None:
    reason = _call(app, "_node_lock_reason", inst, default="")
    cur_h, cur_p = inst.get_listen()
    if (host, str(port)) == (cur_h, cur_p):
        return
    if reason:
        raise WebError(f"Адрес и порт защищённого узла не меняются: {reason}", "locked")
    inst.cfg["listen"] = f"{host}:{port}"
    if port == 1015:
        inst.cfg.setdefault("killswitch", True)
        if not inst.cfg.get("name"):
            inst.cfg["name"] = "System Proxy"
        inst.cfg.setdefault("order", 0)


@op("proxies.update")
def proxies_update(app, args: dict) -> dict:
    """Fields of one node, each as its Tk control does it: name, order, host/port, killswitch, flags, groups."""
    inst = node(app, str(args["sid"]))
    changed = False
    tabs = False
    if "name" in args:
        inst.cfg["name"] = str(args["name"] or "").strip()[:120]
        changed = tabs = True
    if "order" in args:
        v = parse_order(args["order"])
        inst.cfg["order"] = int(v) if v.is_integer() else v
        _call(app, "sort_instances")
        changed = tabs = True
    if "host" in args or "port" in args:
        h0, p0 = inst.get_listen()
        host, port = check_listen(app, inst, args.get("host", h0), args.get("port", p0))
        _set_listen(app, inst, host, port)
        changed = tabs = True
    if "system_proxy" in args:
        b = _bool(args["system_proxy"])
        reason = _call(app, "_node_lock_reason", inst, default="")
        if not b and reason:
            raise WebError(f"System_Proxy защищённого узла не снимается: {reason}", "locked")
        inst.cfg["system_proxy"] = inst.cfg["System_Proxy"] = b
        changed = True
    if "work_proxy" in args:
        b = _bool(args["work_proxy"])
        inst.cfg["work_proxy"] = inst.cfg["Work_Proxy"] = b
        changed = True
    if "telegram_proxy" in args:
        b = _bool(args["telegram_proxy"])
        inst.cfg["telegram_proxy"] = inst.cfg["TelegramProxy"] = b
        changed = True
    if "tun_bypass" in args:                 # "Напрямую, мимо TUN" (instances.json "tun_bypass", 16.11.2026)
        if _bool(args["tun_bypass"]):
            inst.cfg["tun_bypass"] = True
        else:
            inst.cfg.pop("tun_bypass", None)
        changed = True
    if "awg_engine" in args:
        raw_eng = args["awg_engine"]
        if raw_eng is not None and not isinstance(raw_eng, str):
            raise WebError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy", "bad_args")
        val = str(raw_eng or "").strip().lower()
        if val not in AWG_ENGINE_CHOICES:
            raise WebError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy", "bad_args")
        if val:
            inst.cfg["awg_engine"] = val
        else:
            inst.cfg.pop("awg_engine", None)
        changed = True
    if "groups" in args:
        import proxy_groups
        known = {g["id"] for g in proxy_groups.load_groups()}
        ids = [str(g) for g in (args["groups"] or []) if str(g) in known]
        proxy_groups.set_group_ids(inst.cfg, ids)
        changed = True
    if changed:
        _changed(app, inst, tabs=tabs)
        if "telegram_proxy" in args:
            _call(app, "_update_telegram_dispatcher_pool")
            _call(app, "watcher_refresh")
        if "groups" in args or "order" in args:
            _call(app, "refresh_overview")
    # setters that do more than a field (log, checks, restarts) - the Tk methods themselves
    if "killswitch" in args:
        b = _bool(args["killswitch"])
        if b != bool(inst.cfg.get("killswitch", _port_of(inst) == 1015)) or "killswitch" not in inst.cfg:
            push_widgets(inst)
            inst.set_killswitch(b)                     # save_all, log; a running node is checked at once
            if b and inst.running:
                inst.__dict__["_web_ks"] = {"state": "running", "text": "", "at": time.time()}
    if "bridge" in args:
        b = _bool(args["bridge"])
        if b != inst.is_bridge_node():
            push_widgets(inst)
            inst.set_bridge_node(b)
    return {"node": detail(app, inst)}


def _url_kind_error(url: str) -> Optional[str]:
    low = url.strip().lower()
    if not low:
        return "Введите ссылку VLESS"
    if low.startswith(UNSUPPORTED):
        return f"{low.split('://')[0]}:// не поддерживается: только vless, socks5, wireguard, amneziawg, openvpn"
    if not low.startswith(SCHEMES) and "[interface]" not in low:
        return "Ссылка должна начинаться с vless://, socks5://, wireguard://, amneziawg:// или openvpn://"
    return None


def normalize_url(raw: str) -> str:
    """The VLESS field: a WireGuard / AmneziaWG .conf text or link turns into our link (as Tk apply)."""
    from vless2socks.url import WireGuardServer, parse_proxy_url
    raw = str(raw or "").strip()
    err = _url_kind_error(raw)
    if err:
        raise WebError(err, "bad_args")
    low = raw.lower()
    try:
        srv = parse_proxy_url(raw, strict=False)
    except Exception as e:
        raise WebError(f"Ссылка не разбирается: {scrub(e)}", "bad_args")
    if "[interface]" in low or low.startswith(WG + AWG):
        if isinstance(srv, WireGuardServer):
            return srv.to_url()
    return raw


def set_url(app, inst, url: str, confirm: bool) -> bool:
    """New upstream link (already validated). Protected node + another link: refused with code "pinned" until
    confirmed (SYSTEM_PROFILE_SPEC 7.9). True: changed."""
    old = str(inst.cfg.get("url", "")).strip()
    if url == old:
        return False
    reason = _call(app, "_node_lock_reason", inst, default="")
    if reason and old and not confirm:
        raise WebError(f"{inst.get_display_name()}: {reason}. Новая ссылка меняет выходной IP всего, что идёт через "
                       f"этот узел. Сохранить новую ссылку?", "pinned")
    inst.cfg["url"] = url
    if reason and old:
        inst._log(f"🧩 [Node] new link of a protected node: exit IP will change ({reason})")
    try:
        inst._init_geo_from_url()
    except Exception:
        pass
    return True


@op("proxies.apply")
def proxies_apply(app, args: dict) -> dict:
    """"💾 Сохранить и перезапустить": url (VLESS field), listen, killswitch; save; running -> restart, else start."""
    inst = node(app, str(args["sid"]))
    if "url" in args and args["url"] is not None:
        set_url(app, inst, normalize_url(args["url"]), _bool(args.get("confirm_pinned")))
    if "host" in args or "port" in args:
        h0, p0 = inst.get_listen()
        host, port = check_listen(app, inst, args.get("host", h0), args.get("port", p0))
        _set_listen(app, inst, host, port)
    if "killswitch" in args:
        inst.cfg["killswitch"] = _bool(args["killswitch"])
    url = str(inst.cfg.get("url", "")).strip()
    if not url:
        _changed(app, inst)
        raise WebError("Введите ссылку VLESS", "no_url")
    err = _url_kind_error(url)
    if err:
        raise WebError(err, "bad_args")
    _changed(app, inst)
    _call(app, "refresh_overview")
    if inst.is_reserved():
        raise WebError(str(inst.reserve_reason()), "reserved")
    user_start(inst)
    if inst.running:
        inst._log("Restarting proxy...")
        if not inst.is_transitioning:
            inst.restart_async()
        action = "restart"
    else:
        if not inst.is_transitioning:
            inst.start_async()
        action = "start"
    return {"node": detail(app, inst), "action": action}


@op("proxies.toggle")
def proxies_toggle(app, args: dict) -> dict:
    """▶ Старт / ⏹ Стоп of the tab: the start refuses an empty or foreign link and a reserved node."""
    inst = node(app, str(args["sid"]))
    if inst.is_transitioning:
        raise WebError("узел запускается или останавливается", "busy")
    if inst.running or (inst.process and inst.process.poll() is None):
        inst.stop_async()
        return {"node": detail(app, inst), "action": "stop"}
    url = str(inst.cfg.get("url", "")).strip()
    if not url:
        raise WebError("Введите ссылку VLESS", "no_url")
    err = _url_kind_error(url)
    if err:
        raise WebError(err, "bad_args")
    if inst.is_reserved():
        raise WebError(str(inst.reserve_reason()), "reserved")
    user_start(inst)
    inst.start_async()
    return {"node": detail(app, inst), "action": "start"}


HOLD_ACTIONS = ("stop", "unstop", "pause", "unpause")


@op("proxies.hold")
def proxies_hold(app, args: dict) -> dict:
    """Watcher stop-list / back-off pause of a node: action "stop" (on the stop-list: the Watcher and the
    Auto-Rotation never touch it), "unstop", "pause" (by hand, 10 min), "unpause". Nothing is started or stopped."""
    inst = node(app, str(args["sid"]))
    action = str(args.get("action") or "")
    if action not in HOLD_ACTIONS:
        raise WebError(f"действие: {', '.join(HOLD_ACTIONS)}", "bad_args")
    fn = getattr(app, "watcher_hold_set", None)
    if not callable(fn):
        raise WebError("запущенный vless2socks не знает стоп-лист - нужен перезапуск", "unknown_op")
    fn(str(inst.cfg.get("sid", "")), action)
    return {"node": detail(app, inst), "action": action}


@op("proxies.holds")
def proxies_holds(app, args: dict) -> dict:
    """Every hold: {"stoplist": [{sid, name, port, at, note}], "paused": [{sid, until, until_text, level, ...}],
    "fail_limit", "pause_steps_s"} (runtime/watcher_backoff.json)."""
    import node_backoff
    return node_backoff.snapshot()


@op("proxies.add")
def proxies_add(app, args: dict) -> dict:
    """＋ Добавить SOCKS (add_new_instance without switching the Tk window): first free port from the start port,
    order max+1, name "Proxy N", the shown WorkSpace joined, a Chrome instance; empty link."""
    import subscriptions
    G = gui_module(app)
    used = {p for p in (_port_of(i) for i in app.instances) if p}
    try:
        port = subscriptions.allocate_ports(1, subscriptions.get_start_port(), used, G.is_port_free)[0]
    except subscriptions.SubscriptionError:
        port = G.find_free_port(subscriptions.get_start_port(), exclude=used)
    base = G.load_base_config()
    base["listen"] = f"127.0.0.1:{port}"
    base["url"] = ""
    max_order = max([i.get_order() for i in app.instances], default=0.0)
    nxt = float(int(max_order + 1.0)) if float(max_order + 1.0).is_integer() else max_order + 1.0
    base["order"] = int(nxt) if nxt.is_integer() else nxt
    base["name"] = str(args.get("name") or "").strip()[:120] or (f"Proxy {int(nxt)}" if nxt.is_integer() else f"Proxy {nxt}")
    if port == 1015:
        base["killswitch"] = True
        base["name"] = "System Proxy"
        base["order"] = 0
    _call(app, "_join_shown_workspace", [base])
    new_id = max((i.global_id for i in app.instances), default=-1) + 1
    inst = G.ProxyInstance(app, base, new_id)
    app.instances.append(inst)
    hook(inst)
    _call(app, "sort_instances")
    app.save_all()
    _call(app, "_ensure_chrome_instances", [port])
    _call(app, "refresh_current_page_tabs")
    _call(app, "refresh_overview")
    _call(app, "_update_header_stats")
    return {"node": detail(app, inst)}


@op("proxies.delete_check")
def proxies_delete_check(app, args: dict) -> dict:
    """What a delete would do (delete_proxies_flow): the shown WorkSpace (then "take out" / "delete fully"),
    protected nodes (refused), the last proxy."""
    sids = [str(s) for s in args.get("sids") or []]
    insts = [find(app, s) for s in sids]
    locked = []
    for i in insts:
        why = _call(app, "_node_lock_reason", i, default="")
        if why:
            locked.append({"sid": i.cfg.get("sid", ""), "name": i.get_display_name(), "reason": why})
        elif _call(i, "is_reserved", default=False):
            locked.append({"sid": i.cfg.get("sid", ""), "name": i.get_display_name(), "reason": str(i.reserve_reason())})
    ws = None
    try:
        import proxy_watcher
        w = proxy_watcher.scope_ws()
        ws = {"id": w.get("id", ""), "name": w.get("name", "")} if w else None
    except Exception:
        ws = None
    return {"workspace": ws, "locked": locked, "last": len(insts) >= len(app.instances),
            "names": [{"sid": i.cfg.get("sid", ""), "name": i.get_display_name(), "port": _port_of(i)} for i in insts]}


@op("proxies.ws_remove")
def proxies_ws_remove(app, args: dict) -> dict:
    """"Убрать из WorkSpace" (the shown one): the proxies stay in the app."""
    import proxy_watcher
    import workspaces
    ws = proxy_watcher.scope_ws()
    if ws is None:
        raise WebError("WorkSpace не выбран", "bad_args")
    insts = [find(app, str(s)) for s in args.get("sids") or []]
    n = sum(1 for i in insts if workspaces.remove_proxy(ws, i.cfg))
    app._log(f"🗂 [WorkSpace] {ws['name']}: -{n} proxies (the proxies stay in the app)")
    _call(app, "_ws_changed")
    _call(app, "_update_header_stats")
    return {"removed": n, "workspace": {"id": ws.get("id", ""), "name": ws.get("name", "")}}


@op("proxies.free_port", danger=True)
def proxies_free_port(app, args: dict) -> dict:
    """🔓 Освободить порт: a running node stops first, then every process on the port and port+10000 is killed."""
    G = gui_module(app)
    inst = node(app, str(args["sid"]))
    port = _port_of(inst)
    if not port:
        raise WebError("Некорректный номер порта", "bad_args")
    if inst.running:
        inst.stop(blocking=True)
    inst._log(f"Освобождение портов {port} (SOCKS5) и {port + 10000} (HTTP)...")
    ok, msg = G.kill_processes_on_port(port)
    G.kill_processes_on_port(port + 10000)
    inst._log(msg)
    if ok:
        inst._set_state("stopped")
    return {"ok_kill": bool(ok), "message": scrub(msg), "node": detail(app, inst)}


@op("proxies.verify_killswitch")
def proxies_verify_ks(app, args: dict) -> dict:
    """🛡️ Проверить Killswitch: a leak stops the node (Tk logic); the result comes as ks_check / log."""
    inst = node(app, str(args["sid"]))
    if not inst.running:
        raise WebError("Запустите прокси перед проверкой утечки.", "stopped")
    inst.__dict__["_web_ks"] = {"state": "running", "text": "", "at": time.time()}
    inst.verify_killswitch(manual=False)
    return {"started": True, "node": detail(app, inst)}


@op("proxies.check_geo")
def proxies_check_geo(app, args: dict) -> dict:
    """🔍 Проверить IP и гео (with_bridge: also the bridge IP of an On-Bridge node)."""
    inst = node(app, str(args["sid"]))
    wb = args.get("with_bridge")
    inst.check_geo_now(None if wb is None else _bool(wb))
    return {"started": bool(inst.running), "node": detail(app, inst)}


@op("proxies.globe")
def proxies_globe(app, args: dict) -> dict:
    """🌐: generate_204 through the node (a stopped node fails at once). busy - a check runs already."""
    inst = node(app, str(args["sid"]))
    started = _call(app, "_globe_check_node", inst, default=False)
    if not started:
        raise WebError("проверка этого узла уже идёт", "busy")
    return {"started": True, "node": detail(app, inst)}


@op("proxies.groups")
def proxies_groups(app, args: dict) -> dict:
    import proxy_groups
    return {"groups": [{"id": g["id"], "name": g["name"]} for g in proxy_groups.load_groups()]}


@op("proxies.group_create")
def proxies_group_create(app, args: dict) -> dict:
    """➕ Новая группа… (of the node's group menu): create, then the node joins it."""
    import proxy_groups
    name = str(args.get("name") or "")
    try:
        g = proxy_groups.create_group(name)
    except proxy_groups.GroupNameError as e:
        code = getattr(e, "code", "") or ""
        if "empty" in str(code) or not name.strip():
            raise WebError("Имя группы не может быть пустым", "bad_args")
        raise WebError(f"Группа «{name.strip()}» уже существует", "taken")
    _call(app, "on_groups_changed")
    out: dict = {"group": {"id": g["id"], "name": g["name"]}}
    sid = args.get("sid")
    if sid:
        inst = node(app, str(sid))
        proxy_groups.add_group_ref(inst.cfg, g["id"])
        _changed(app, inst, tabs=False)
        _call(app, "refresh_overview")
        out["node"] = detail(app, inst)
    return out


@op("proxies.meta")
def proxies_meta(app, args: dict) -> dict:
    import subscriptions
    return {"start_port": subscriptions.get_start_port(), "schemes": [s.rstrip(":/") for s in SCHEMES],
            "unsupported": [s.rstrip(":/") for s in UNSUPPORTED]}


from host_web import proxies_extra  # noqa: E402,F401 - the rest of the tab's ops
