"""Sandbox of the Proxies tab: the same ops and reply shapes as host_web/proxies.py + proxies_extra.py.

Fake upstreams live in the "_" keys of the shared demo nodes (state["nodes"], filled lazily by _ensure): "_url"
(a syntactically valid but fake link: RFC 5737 addresses, made-up keys), "_lock" ...; the proxy groups, the node key
"killswitch" and the On-Bridge service chains are shared with the Overview sandbox (one truth, as live). Nothing runs, nothing
goes to the network or the user's files: a subscription is "downloaded" from a fake body built from its URL, the
.conf rows come parsed from the backend (local text / uploaded files), OpenVPN profiles are only validated.
The pure helpers are the host's own (host_web.proxies*), so validation and summaries are identical.
"""

from __future__ import annotations

import copy
import time
import zlib

from main_ui.ctx import HostError
from main_ui.sandbox import sb_op
from main_ui.sandbox.nodes import find as _find_node

FAKE_UUID = "5a1d0b7e-0000-4000-8000-0000000000{:02d}"
FAKE_PRIV = "SANDBOXprivateKEYnotREAL{:02d}xxxxxxxxxxxxxxxxx="
FAKE_PUB = "SANDBOXpeerPUBLICkeyNOTreal{:02d}xxxxxxxxxxxxxx="
FAKE_SOCKS_PASS = "sandbox-pass-07"


def _host():
    """The host's pure helpers (repo root is on sys.path in the backend)."""
    from host_web import WebError, proxies as hp, proxies_extra as hx
    return WebError, hp, hx


def _wrap(fn):
    """WebError of a shared helper -> HostError (same text and code as the live host)."""
    def run(*a, **kw):
        WebError, _, _ = _host()
        try:
            return fn(*a, **kw)
        except WebError as e:
            raise HostError(e.text, e.code)
    return run


def seed() -> dict:
    return {
        "subs": [],
        "logs": {}, "seq": {}, "globe": {}, "ks": {}, "tokens": {},
        "onbridge": {},
        "sets": [{"id": "set1", "name": "Быстрые NL+DE", "sids": ["Proxy-1", "Proxy-2"]}],
        "workspace": None,
        "ovpn_installed": False,
    }


def _fake_url(n: dict) -> str:
    from vless2socks.url import AmneziaWGServer, SocksServer, WireGuardServer
    i = int(n["sid"].split("-")[1])
    name = n.get("name", "")
    p = n.get("proto")
    if p == "vless":
        return (f"vless://{FAKE_UUID.format(i)}@vless{i}.example.net:443?type=tcp&security=tls"
                f"&sni=vless{i}.example.net#{name.replace(' ', '%20')}")
    if p == "wireguard":
        return WireGuardServer(address=f"198.51.100.{i}", port=51820, secret_key=FAKE_PRIV.format(i),
                               peer_public_key=FAKE_PUB.format(i), dns=["1.1.1.1"], remark=name).to_url()
    if p == "amneziawg":
        return AmneziaWGServer(awg={"Jc": "4", "Jmin": "40", "Jmax": "70", "S1": "20", "H1": "1"},
                               address=f"198.51.100.{i}", port=51820, secret_key=FAKE_PRIV.format(i),
                               peer_public_key=FAKE_PUB.format(i), remark=name).to_url()
    if p == "socks5":
        return SocksServer(address="198.51.100.77", port=1080, username="demo", password=FAKE_SOCKS_PASS,
                           remark=name).to_url()
    if p == "openvpn":
        return f"openvpn://198.51.100.{i}:1194/?proto=udp&profile=SANDBOX%2Fclient.ovpn#{name.replace(' ', '%20')}"
    return ""


def _ensure(state: dict) -> dict:
    """Lazily give every demo node its sandbox-only keys; returns the tab's state."""
    tab = state.setdefault("proxies", seed())
    for n in state["nodes"]:
        n.setdefault("killswitch", n["sid"] == "Proxy-1")      # one key with the Overview (sandbox/overview.py)
        if "_url" in n:
            continue
        n["_url"] = _fake_url(n)
        n["_lock"] = "закреплён за профилем «Рабочий» (SystemProfile)" if n["sid"] == "Proxy-1" else ""
        n["_tag"] = {"text": "🔒 Профиль: Рабочий", "color": "#89b4fa"} if n["sid"] == "Proxy-1" else {"text": "", "color": ""}
        n["_state"] = ""
        n["_sub"] = ""
        n["_ip_at"] = time.time() - 3600 * 5 if n.get("running") else 0
        n["_ovpn"] = {"username": "demo-user", "has_password": True} if n.get("proto") == "openvpn" else None
        n["_geo"] = n.get("country", "")
        if n["sid"] not in tab["logs"]:
            _log(state, n["sid"], f"Демо-узел {n.get('name', '')} :{n['port']} (песочница)")
            if n.get("running"):
                _log(state, n["sid"], f"готов: SOCKS5 127.0.0.1:{n['port']} | HTTP :{n['port'] + 10000}")
    _tick(state)
    return tab


def _tick(state: dict) -> None:
    """Timed sandbox checks: the globe and the killswitch check finish ~1 s after they start."""
    tab = state["proxies"]
    now = time.time()
    for sid, g in list(tab["globe"].items()):
        if g["state"] == "checking" and now >= g["until"]:
            n = next((x for x in state["nodes"] if x["sid"] == sid), None)
            ok = bool(n and n.get("running") and (n.get("proto") != "amneziawg" or n.get("healthy")))
            if ok:
                n["ip_confirmed"] = True
                n["_ip_at"] = now
                tab["globe"].pop(sid, None)
                _log(state, sid, f"🌐 [Проверка связи] {n['name']} :{n['port']}: доступен")
            else:
                tab["globe"][sid] = {"state": "fail", "until": now + 2.0}
                if n:
                    n["ip_confirmed"] = False
                    why = n.get("upstream_reason") or ("туннель не отвечает" if n.get("running") else "узел остановлен")
                    _log(state, sid, f"🌐 [Проверка связи] {n['name']} :{n['port']}: {why}")
        elif g["state"] == "fail" and now >= g["until"]:
            tab["globe"].pop(sid, None)
    for sid, k in tab["ks"].items():
        if k.get("state") == "running" and now >= k.get("until", 0):
            n = next((x for x in state["nodes"] if x["sid"] == sid), None)
            exit_ip = (n or {}).get("ip") or "203.0.113.50"
            k.update(state="ok", text=f"✓ [KILLSWITCH SAFE] Реальный IP: 192.0.2.1 != Выходной IP: {exit_ip}. Утечек нет.")
            _log(state, sid, k["text"])


def _log(state: dict, sid: str, msg: str) -> None:
    tab = state.setdefault("proxies", seed())
    lines = tab["logs"].setdefault(sid, [])
    lines.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
    del lines[:-500]
    tab["seq"][sid] = tab["seq"].get(sid, 0) + 1


def _err(text: str, code: str = ""):
    raise HostError(text, code)


def _node(state, sid) -> dict:
    _ensure(state)
    return _find_node(state, str(sid))


def _groups(state) -> list:
    """The proxy groups: one list with the Overview sandbox (live: settings.json proxy_groups for both tabs)."""
    from main_ui.sandbox.overview import _s as _ov
    return _ov(state)["groups"]


def _shown_ws(state) -> dict | None:
    """The shown WorkSpace (live: proxy_watcher.scope_ws): the header's choice (sandbox app) or this tab's seed."""
    app = state.get("app") or {}
    ws_id = app.get("workspace") if isinstance(app, dict) else ""
    if ws_id:
        w = next((x for x in app.get("workspaces") or [] if x.get("id") == ws_id), None)
        if w:
            return {"id": w["id"], "name": w["name"], "groups": list(w.get("groups") or [])}
    return state["proxies"]["workspace"]


def _ws_member(n: dict, ws: dict) -> bool:
    if ws["id"] in (n.get("workspaces_excluded") or []):
        return False
    return ws["id"] in (n.get("workspaces") or []) or bool(set(n.get("groups") or []) & set(ws.get("groups") or []))


def _ws_public(ws):
    return {"id": ws["id"], "name": ws["name"]} if ws else None


def _public(n: dict) -> dict:
    return {k: v for k, v in n.items() if not k.startswith("_")}


def _state_of(n: dict) -> str:
    if n.get("transitioning"):
        return "starting"
    if n.get("running"):
        if n.get("healthy"):
            return "running"
        if n.get("_awg_probe_done") or n.get("upstream_reason") or n.get("_state") == "error":
            return "error"
        return "starting"
    if n.get("reserved"):
        return "reserved"
    return "error" if n.get("_state") == "error" else "stopped"


def _proto(n) -> str:
    _, hp, _ = _host()
    return hp.proto_of(n.get("_url"))


def _row(state, n: dict) -> dict:
    proto = _proto(n)
    is_awg = proto == "amneziawg"
    probe = n.get("awg_probe") if is_awg else None
    return {
        "sid": n["sid"], "name": n.get("name") or n["sid"], "order": float(n.get("order", 0)), "port": n["port"],
        "flag": n.get("flag", ""), "country": n.get("country", ""), "proto": proto,
        "has_url": bool(n.get("_url")), "state": _state_of(n), "running": bool(n.get("running")),
        "healthy": bool(n.get("healthy")),
        "unhealthy": bool(n.get("running") and not n.get("healthy")),
        "upstream_reason": str(n.get("upstream_reason") or ""),
        "awg_engine": str(n.get("awg_engine") or "") if is_awg else "",
        "awg_active_engine": str(n.get("awg_active_engine") or "") if is_awg else "",
        "awg_probe": copy.deepcopy(probe) if isinstance(probe, dict) else None,
        "transitioning": bool(n.get("transitioning")),
        "system_proxy": bool(n.get("system_proxy")), "work_proxy": bool(n.get("work_proxy")),
        "telegram_proxy": bool(n.get("telegram_proxy")), "bridge": bool(n.get("bridge")),
        "onbridge": n["sid"] in state["proxies"]["onbridge"], "reserved": bool(n.get("reserved")),
        "groups": list(n.get("groups") or []), "killswitch": bool(n.get("killswitch")),
        "tun_bypass": bool(n.get("tun_bypass")),
        **_hold_of(n),
    }


PAUSE_S = 10 * 60          # live: node_backoff.PAUSE_STEPS_S[0]


def _hold_of(n: dict) -> dict:
    """Watcher stop-list / back-off pause (live: node_backoff.view via host_web.proxies.hold_of)."""
    h = n.get("_hold") or {}
    until = float(h.get("until") or 0)
    if h.get("hold") == "stop":
        return {"hold": "stop", "hold_until": 0, "hold_text": ""}
    if h.get("hold") == "pause" and until > time.time():
        return {"hold": "pause", "hold_until": until, "hold_text": time.strftime("%H:%M", time.localtime(until))}
    return {"hold": "", "hold_until": 0, "hold_text": ""}


def _ip_summary(n) -> str:
    ip = n.get("ip") or n.get("ip_shown")
    if not ip:
        return ""
    at = n.get("_ip_at") or 0
    parts = [ip]
    if at:
        parts.append(time.strftime("%d.%m.%y %H:%M", time.localtime(at)))
    parts.append("0 дн. без смены")
    return " · ".join(parts)


def _geo_text(n) -> str:
    cc = n.get("country") or n.get("_geo") or ""
    if n.get("running") and n.get("ip"):
        return f"{n.get('flag', '')} {cc} • IP: {n['ip']}"
    if cc:
        return f"{n.get('flag', '') or '🌐'} {cc} (по ремарке) • запустите прокси для проверки IP"
    return "Ещё не проверено (запустите прокси или нажмите «Проверить»)"


def _detail(state, n: dict) -> dict:
    _, hp, _ = _host()
    tab = state["proxies"]
    d = _row(state, n)
    h, _, _p = str(n.get("listen", "")).rpartition(":")
    ob = tab["onbridge"].get(n["sid"])
    globe = tab["globe"].get(n["sid"], {}).get("state", "idle")
    ks = tab["ks"].get(n["sid"])
    is_ovpn = d["proto"] == "openvpn"
    d.update({
        "host": h or "127.0.0.1", "listen": n.get("listen", ""), "http_port": n["port"] + 10000,
        "order_text": hp._order_text(float(n.get("order", 0))), "geo_text": _geo_text(n),
        "verified": bool(n.get("running") and n.get("ip")),
        "upstream_summary": hp.summary_of(n.get("_url", "")),
        "on_bridge_classic": bool(n.get("on_bridge")) and not ob,
        "onbridge_chain": ({"id": ob["id"], "name": ob["name"], "text": f"⛓ {ob['name']}"} if ob else None),
        "onbridge_refusal": "OpenVPN работает своим процессом и не ходит через мост цепочки" if is_ovpn else "",
        "chain_bridge": None,
        "reserved": n.get("reserved"),
        "reserve_reason": (f"{n['name']}: зарезервирован цепочкой {n['reserved'].get('name', '')}. Пока цепочка держит "
                           f"этот выход, прокси нельзя запустить.") if n.get("reserved") else "",
        "route_lock": n.get("_lock", ""), "tag_label": dict(n.get("_tag") or {"text": "", "color": ""}),
        "subscription": n.get("_sub", ""),
        "ip": {"ip": n.get("ip_shown") or "", "flag": n.get("flag", ""), "country": n.get("country", ""),
               "summary": _ip_summary(n), "confirmed": bool(n.get("running") and n.get("ip_confirmed")),
               "stable_days": 0, "at": n.get("_ip_at") or 0},
        "globe": globe, "ks_check": dict(ks) if ks else None, "log_seq": tab["seq"].get(n["sid"], 0),
    })
    d["reserved"] = n.get("reserved") or None
    return d


def _out(state, n) -> dict:
    return {"node": _detail(state, n)}


# ── reads ──
@sb_op("proxies.list")
def proxies_list(state, args):
    tab = _ensure(state)
    classic = sum(1 for n in state["nodes"] if n.get("on_bridge") and not n.get("bridge") and n["sid"] not in tab["onbridge"])
    return {"items": [_row(state, n) for n in state["nodes"]], "workspace": _ws_public(_shown_ws(state)),
            "classic_onbridge": classic}


@sb_op("proxies.get")
def proxies_get(state, args):
    return _out(state, _node(state, args["sid"]))


@sb_op("proxies.checks")
def proxies_checks(state, args):
    tab = _ensure(state)
    out = {}
    for sid in [str(s) for s in args.get("sids") or []][:8]:
        n = next((x for x in state["nodes"] if x["sid"] == sid), None)
        if n is None:
            continue
        proto = _proto(n)
        is_awg = proto == "amneziawg"
        probe = n.get("awg_probe") if is_awg else None
        out[sid] = {"state": _state_of(n), "healthy": bool(n.get("healthy")),
                    "unhealthy": bool(n.get("running") and not n.get("healthy")),
                    "upstream_reason": str(n.get("upstream_reason") or ""),
                    "awg_active_engine": str(n.get("awg_active_engine") or "") if is_awg else "",
                    "awg_probe": copy.deepcopy(probe) if isinstance(probe, dict) else None,
                    "globe": tab["globe"].get(sid, {}).get("state", "idle"),
                    "ks": (tab["ks"].get(sid) or {}).get("state", ""), "geo": _geo_text(n), "ip": _ip_summary(n),
                    "seq": tab["seq"].get(sid, 0), "flag": n.get("flag", "")}
    return {"checks": out}


@sb_op("proxies.log")
def proxies_log(state, args):
    n = _node(state, args["sid"])
    tab = state["proxies"]
    seq = tab["seq"].get(n["sid"], 0)
    lines = list(tab["logs"].get(n["sid"], []))
    after = int(args.get("after") or 0)
    if after > 0:
        new = max(0, seq - after)
        lines = lines[-new:] if new else []
    _, hp, _ = _host()
    return {"seq": seq, "lines": [hp.scrub(x) for x in lines]}


@sb_op("proxies.ip_history")
def proxies_ip_history(state, args):
    n = _node(state, args["sid"])
    rows = []
    if n.get("ip_shown"):
        now = time.time()
        rows = [
            {"kind": "ip", "from": now - 3600 * 5, "to": now - 60, "n": 12, "result": "✓", "ip": n["ip_shown"],
             "info": n.get("country", "")},
            {"kind": "ip", "from": now - 86400, "to": now - 86400 + 600, "n": 2, "result": "✗", "ip": "",
             "info": "timeout"},
            {"kind": "ip", "from": now - 86400 * 3, "to": now - 86400 * 2, "n": 30, "result": "✓",
             "ip": n["ip_shown"], "info": n.get("country", "")},
        ]
    head = f"IP {_ip_summary(n)}" if n.get("ip_shown") else "IP ещё не подтверждён"
    return {"head": head, "days": 60, "rows": rows}


@sb_op("proxies.secret")
def proxies_secret(state, args):
    n = _node(state, args["sid"])
    return {"sid": n["sid"], "proto": _proto(n), "url": n.get("_url", "")}


# ── edits ──
@sb_op("proxies.update")
def proxies_update(state, args):
    WebError, hp, _ = _host()
    n = _node(state, args["sid"])
    try:
        if "name" in args:
            n["name"] = str(args["name"] or "").strip()[:120] or n["sid"]
        if "order" in args:
            v = hp.parse_order(args["order"])
            n["order"] = int(v) if v.is_integer() else v
            state["nodes"].sort(key=lambda x: (float(x.get("order", 0)), x["sid"]))
        if "host" in args or "port" in args:
            h0, _, p0 = n["listen"].rpartition(":")
            host = str(args.get("host", h0) or "").strip() or "127.0.0.1"
            if any(c.isspace() for c in host):
                raise WebError("Некорректный адрес (host)", "bad_args")
            try:
                port = int(str(args.get("port", p0)).strip())
            except ValueError:
                raise WebError("Порт - целое число 1..55535", "bad_args")
            if not 1 <= port <= 55535:
                raise WebError("Порт - целое число 1..55535 (HTTP-порт = порт + 10000)", "bad_args")
            for o in state["nodes"]:
                if o is not n and port in (o["port"], o["port"] + 10000, o["port"] - 10000):
                    raise WebError(f"Порт {port} занят узлом {o['name']} (:{o['port']})", "port_taken")
            if (host, port) != (h0, int(p0)):
                if n.get("_lock"):
                    raise WebError(f"Адрес и порт защищённого узла не меняются: {n['_lock']}", "locked")
                n["listen"], n["port"] = f"{host}:{port}", port
        if "system_proxy" in args:
            b = hp._bool(args["system_proxy"])
            if not b and n.get("_lock"):
                raise WebError(f"System_Proxy защищённого узла не снимается: {n['_lock']}", "locked")
            n["system_proxy"] = b
        for k in ("work_proxy", "telegram_proxy"):
            if k in args:
                n[k] = hp._bool(args[k])
        if "tun_bypass" in args:             # "Напрямую, мимо TUN" (instances.json "tun_bypass", 16.11.2026)
            if hp._bool(args["tun_bypass"]):
                n["tun_bypass"] = True
            else:
                n.pop("tun_bypass", None)
        if "awg_engine" in args:
            raw_eng = args["awg_engine"]
            if raw_eng is not None and not isinstance(raw_eng, str):
                raise WebError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy", "bad_args")
            val = str(raw_eng or "").strip().lower()
            if val not in hp.AWG_ENGINE_CHOICES:
                raise WebError("движок AmneziaWG: auto, mihomo, xray-native или awg-wireproxy", "bad_args")
            n["awg_engine"] = val
        if "bridge" in args:
            n["bridge"] = n["bridge_node"] = hp._bool(args["bridge"])
        if "groups" in args:
            known = {g["id"] for g in _groups(state)}
            n["groups"] = [str(g) for g in args["groups"] or [] if str(g) in known]
        if "killswitch" in args:
            b = hp._bool(args["killswitch"])
            if b != bool(n.get("killswitch")):
                n["killswitch"] = b
                _log(state, n["sid"], "Killswitch АКТИВИРОВАН (весь трафик привязан к прокси, утечки блокируются)."
                     if b else "Killswitch ВЫКЛЮЧЕН.")
                if b and n.get("running"):
                    state["proxies"]["ks"][n["sid"]] = {"state": "running", "text": "", "at": time.time(),
                                                        "until": time.time() + 1.0}
    except WebError as e:
        raise HostError(e.text, e.code)
    return _out(state, n)


def _set_url(state, n, url: str, confirm: bool) -> bool:
    old = n.get("_url", "")
    if url == old:
        return False
    if n.get("_lock") and old and not confirm:
        raise HostError(f"{n['name']}: {n['_lock']}. Новая ссылка меняет выходной IP всего, что идёт через этот узел. "
                        f"Сохранить новую ссылку?", "pinned")
    n["_url"] = url
    n["proto"] = _proto(n)
    try:
        from vless2socks.url import parse_proxy_url
        srv = parse_proxy_url(url, strict=False)
        _log(state, n["sid"], f"Configured {n['proto']} upstream: {srv.describe().split('://')[0]}://{srv.address}:{srv.port}")
    except Exception:
        pass
    return True


def _start(state, n) -> None:
    from main_ui.sandbox.nodes import _set_running, _settings_awg_engine
    if (n.get("_hold") or {}).get("hold") == "pause":     # a start by the user clears the back-off pause
        n.pop("_hold", None)
        _log(state, n["sid"], "👁 [Watcher] пауза снята: узел запущен пользователем (песочница)")
    _set_running(n, True, settings_engine=_settings_awg_engine(state))
    if n.get("healthy"):
        n["_state"] = ""
        n["_ip_at"] = time.time()
        n["ip_confirmed"] = True
        if not n.get("country"):
            n["country"], n["flag"] = "NL", "🇳🇱"
        _log(state, n["sid"], f"готов: SOCKS5 127.0.0.1:{n['port']} | HTTP :{n['port'] + 10000} (песочница)")
        if n.get("proto") == "amneziawg":
            _log(state, n["sid"], f"AWG_ENGINE={n.get('awg_active_engine') or 'mihomo'}")
            _log(state, n["sid"], f"✓ [AmneziaWG] туннель подтверждён ({n.get('awg_active_engine')}, TLS ✓, UDP ✓, 42 мс)")
    else:
        n["_state"] = "error"
        n["ip_confirmed"] = False
        _log(state, n["sid"], f"✕ [AmneziaWG] проверка туннеля не пройдена (tls): {n.get('upstream_reason')}")


@sb_op("proxies.apply")
def proxies_apply(state, args):
    WebError, hp, _ = _host()
    n = _node(state, args["sid"])
    if "url" in args and args["url"] is not None:
        _set_url(state, n, _wrap(hp.normalize_url)(args["url"]), hp._bool(args.get("confirm_pinned")))
    if "host" in args or "port" in args:
        proxies_update(state, {"sid": n["sid"], **{k: args[k] for k in ("host", "port") if k in args}})
    if "killswitch" in args:
        n["killswitch"] = hp._bool(args["killswitch"])
    if not n.get("_url"):
        _err("Введите ссылку VLESS", "no_url")
    err = hp._url_kind_error(n["_url"])
    if err:
        _err(err, "bad_args")
    if n.get("reserved"):
        _err(f"{n['name']}: зарезервирован цепочкой {n['reserved'].get('name', '')}", "reserved")
    action = "restart" if n.get("running") else "start"
    if action == "restart":
        _log(state, n["sid"], "Restarting proxy...")
    _start(state, n)
    return {"node": _detail(state, n), "action": action}


@sb_op("proxies.toggle")
def proxies_toggle(state, args):
    from main_ui.sandbox.nodes import _set_running
    _, hp, _ = _host()
    n = _node(state, args["sid"])
    if n.get("running"):
        _set_running(n, False)
        n["ip_confirmed"] = False
        _log(state, n["sid"], "Proxy stopped (песочница)")
        return {"node": _detail(state, n), "action": "stop"}
    if not n.get("_url"):
        _err("Введите ссылку VLESS", "no_url")
    err = hp._url_kind_error(n["_url"])
    if err:
        _err(err, "bad_args")
    if n.get("reserved"):
        _err(f"{n['name']}: зарезервирован цепочкой {n['reserved'].get('name', '')}. Пока цепочка держит этот выход, "
             f"прокси нельзя запустить.", "reserved")
    _start(state, n)
    return {"node": _detail(state, n), "action": "start"}


@sb_op("proxies.hold")
def proxies_hold(state, args):
    n = _node(state, args["sid"])
    action = str(args.get("action") or "")
    if action not in ("stop", "unstop", "pause", "unpause"):
        _err("действие: stop, unstop, pause, unpause", "bad_args")
    cur = _hold_of(n)["hold"]
    if action == "stop":
        n["_hold"] = {"hold": "stop", "until": 0}
        _log(state, n["sid"], "👁 [Watcher] стоп-лист +: Watcher и авторотация не трогают узел (песочница)")
    elif action == "unstop" and cur == "stop":
        n.pop("_hold", None)
        _log(state, n["sid"], "👁 [Watcher] стоп-лист -: узел снова под Watcher (песочница)")
    elif action == "pause" and cur != "stop":
        n["_hold"] = {"hold": "pause", "until": time.time() + PAUSE_S}
        _log(state, n["sid"], f"👁 [Watcher] пауза до {_hold_of(n)['hold_text']} (песочница)")
    elif action == "unpause" and cur == "pause":
        n.pop("_hold", None)
        _log(state, n["sid"], "👁 [Watcher] пауза снята (песочница)")
    return {"node": _detail(state, n), "action": action}


@sb_op("proxies.holds")
def proxies_holds(state, args):
    _ensure(state)
    stop, paused = [], []
    for n in state["nodes"]:
        h = _hold_of(n)
        if h["hold"] == "stop":
            stop.append({"sid": n["sid"], "name": n.get("name", ""), "port": n["port"], "at": 0, "note": "sandbox"})
        elif h["hold"] == "pause":
            paused.append({"sid": n["sid"], "until": h["hold_until"], "until_text": h["hold_text"], "level": 1,
                           "name": n.get("name", ""), "port": n["port"], "reason": "sandbox"})
    return {"stoplist": stop, "paused": paused, "fail_limit": 3, "pause_steps_s": [600, 1800, 7200, 21600]}


def _new_node(state, name: str, url: str = "", port: int | None = None, order=None, groups=()) -> dict:
    nums = [int(n["sid"].split("-")[1]) for n in state["nodes"]]
    i = max(nums, default=0) + 1
    used = {n["port"] for n in state["nodes"]}
    if port is None:
        port = 1080
        while port in used or port + 10000 in used or port - 10000 in used:
            port += 1
    if order is None:
        order = int(max((float(n.get("order", 0)) for n in state["nodes"]), default=0)) + 1
    n = {
        "sid": f"Proxy-{i}", "port": port, "listen": f"127.0.0.1:{port}", "name": name or f"Proxy {order}",
        "order": order, "running": False, "healthy": False, "transitioning": False,
        "system_proxy": False, "work_proxy": False, "telegram_proxy": False, "bridge": False, "bridge_node": False,
        "on_bridge": False, "ip": "", "country": "", "flag": "", "proto": "", "server_key": f"srv{i:04d}",
        "key_hash": "", "groups": list(groups), "workspaces": [], "ip_shown": "", "ip_at": "", "ip_confirmed": False,
        "chain_bridge": None, "onbridge_chain": None, "reserved": None,
        "_url": url, "killswitch": False, "_lock": "", "_tag": {"text": "", "color": ""}, "_state": "", "_sub": "",
        "_ip_at": 0, "_ovpn": None, "_geo": "",
        "awg_engine": "", "awg_active_engine": "", "awg_probe": None, "upstream_reason": "", "_awg_probe_done": False,
    }
    n["proto"] = _proto(n)
    state["nodes"].append(n)
    _log(state, n["sid"], f"Новый узел {n['name']} :{port} (песочница)")
    return n


@sb_op("proxies.add")
def proxies_add(state, args):
    _ensure(state)
    n = _new_node(state, str(args.get("name") or "").strip()[:120])
    return _out(state, n)


@sb_op("proxies.delete_check")
def proxies_delete_check(state, args):
    _ensure(state)
    sids = [str(s) for s in args.get("sids") or []]
    nodes = [_find_node(state, s) for s in sids]
    locked = [{"sid": n["sid"], "name": n["name"], "reason": n.get("_lock") or
               (f"зарезервирован цепочкой {n['reserved'].get('name', '')}" if n.get("reserved") else "")}
              for n in nodes if n.get("_lock") or n.get("reserved")]
    return {"workspace": _ws_public(_shown_ws(state)), "locked": locked, "last": len(nodes) >= len(state["nodes"]),
            "names": [{"sid": n["sid"], "name": n["name"], "port": n["port"]} for n in nodes]}


@sb_op("proxies.ws_remove")
def proxies_ws_remove(state, args):
    _ensure(state)
    ws = _shown_ws(state)
    if not ws:
        _err("WorkSpace не выбран", "bad_args")
    n = 0
    for sid in args.get("sids") or []:
        node = _find_node(state, str(sid))
        if not _ws_member(node, ws):
            continue
        if ws["id"] in (node.get("workspaces") or []):
            node["workspaces"].remove(ws["id"])
        if set(node.get("groups") or []) & set(ws.get("groups") or []):
            node.setdefault("workspaces_excluded", []).append(ws["id"])
        n += 1
    return {"removed": n, "workspace": _ws_public(ws)}


@sb_op("proxies.free_port")
def proxies_free_port(state, args):
    from main_ui.sandbox.nodes import _set_running
    n = _node(state, args["sid"])
    if n.get("running"):
        _set_running(n, False)
    msg = f"Порты {n['port']} и {n['port'] + 10000} свободны (песочница: ничего не завершено)"
    _log(state, n["sid"], msg)
    return {"ok_kill": True, "message": msg, "node": _detail(state, n)}


@sb_op("proxies.verify_killswitch")
def proxies_verify_ks(state, args):
    n = _node(state, args["sid"])
    if not n.get("running"):
        _err("Запустите прокси перед проверкой утечки.", "stopped")
    state["proxies"]["ks"][n["sid"]] = {"state": "running", "text": "", "at": time.time(), "until": time.time() + 1.0}
    _log(state, n["sid"], "🛡️ [KILLSWITCH] Проверка защиты от утечек...")
    return {"started": True, "node": _detail(state, n)}


@sb_op("proxies.check_geo")
def proxies_check_geo(state, args):
    n = _node(state, args["sid"])
    if not n.get("running"):
        n["ip_confirmed"] = False
        _log(state, n["sid"], f"Geo IP: SOCKS5 — остановлен (порт {n['port']} не отвечает)")
        return {"started": False, "node": _detail(state, n)}
    n["_ip_at"] = time.time()
    n["ip_confirmed"] = True
    _log(state, n["sid"], f"Geo IP: {n.get('flag', '')} {n.get('country', '')} ({n.get('ip', '')})")
    return {"started": True, "node": _detail(state, n)}


@sb_op("proxies.globe")
def proxies_globe(state, args):
    n = _node(state, args["sid"])
    g = state["proxies"]["globe"].get(n["sid"])
    if g and g["state"] == "checking":
        _err("проверка этого узла уже идёт", "busy")
    state["proxies"]["globe"][n["sid"]] = {"state": "checking", "until": time.time() + (1.0 if n.get("running") else 0.3)}
    return {"started": True, "node": _detail(state, n)}


@sb_op("proxies.groups")
def proxies_groups(state, args):
    _ensure(state)
    return {"groups": [{"id": g["id"], "name": g["name"]} for g in _groups(state)]}


@sb_op("proxies.group_create")
def proxies_group_create(state, args):
    tab = _ensure(state)
    name = " ".join(str(args.get("name") or "").split())
    if not name:
        _err("Имя группы не может быть пустым", "bad_args")
    groups = _groups(state)
    if any(g["name"].casefold() == name.casefold() for g in groups):
        _err(f"Группа «{name}» уже существует", "taken")
    i = 1
    while any(g["id"] == f"g{i}" for g in groups):
        i += 1
    g = {"id": f"g{i}", "name": name}
    groups.append(g)
    out = {"group": dict(g)}
    if args.get("sid"):
        n = _node(state, args["sid"])
        n.setdefault("groups", []).append(g["id"])
        out["node"] = _detail(state, n)
    return out


@sb_op("proxies.meta")
def proxies_meta(state, args):
    _, hp, _ = _host()
    return {"start_port": 1080, "schemes": [s.rstrip(":/") for s in hp.SCHEMES],
            "unsupported": [s.rstrip(":/") for s in hp.UNSUPPORTED]}


# ── upstream ──
def _ovpn_reader_for(n):
    def reader(srv):
        o = n.get("_ovpn") or {}
        return {"has_profile": True, "inline": ["ca", "cert", "key"], "username": o.get("username", ""),
                "has_password": bool(o.get("has_password")), "has_key_password": False}
    return reader


@sb_op("proxies.upstream_form")
def proxies_upstream_form(state, args):
    _, _, hx = _host()
    n = _node(state, args["sid"])
    return {"form": hx.upstream_form(n.get("_url", ""), _ovpn_reader_for(n))}


@sb_op("proxies.set_upstream")
def proxies_set_upstream(state, args):
    _, hp, hx = _host()
    n = _node(state, args["sid"])
    url = _wrap(hx.build_upstream)(str(args.get("proto") or ""), args, n.get("_url", ""))
    _set_url(state, n, url, hp._bool(args.get("confirm_pinned")))
    return {"node": _detail(state, n), "needs_restart": bool(n.get("running"))}


@sb_op("proxies.parse_conf")
def proxies_parse_conf(state, args):
    _, _, hx = _host()
    return _wrap(hx.parse_conf)(str(args.get("text") or ""), str(args.get("kind") or "wireguard"))


@sb_op("proxies.export_conf")
def proxies_export_conf(state, args):
    _, _, hx = _host()
    cur = _node(state, args["sid"]).get("_url", "") if args.get("sid") else ""
    return {"text": _wrap(hx.export_conf)(args.get("fields") or {}, str(args.get("kind") or "wireguard"), cur)}


@sb_op("openvpn.status")
def openvpn_status(state, args):
    tab = _ensure(state)
    return {"installed": tab["ovpn_installed"], "exe": "", "install": {"state": "", "text": ""}}


@sb_op("openvpn.install")
def openvpn_install(state, args):
    _err("в песочнице установка OpenVPN не выполняется", "sandbox")


@sb_op("proxies.set_openvpn")
def proxies_set_openvpn(state, args):
    from vless2socks.openvpn import parse_ovpn
    from vless2socks.url import OpenVPNServer
    _, hp, hx = _host()
    n = _node(state, args["sid"])
    have = hp.proto_of(n.get("_url")) == "openvpn"
    _wrap(hx.ovpn_validate)(args, have)
    text = str(args.get("ovpn_text") or "")
    if text.strip():
        info = parse_ovpn(text)
        if not info.remote:
            _err("Профиль не собран: в профиле нет директивы remote (адрес сервера)", "bad_args")
        atts = set((args.get("attachments") or {}).keys())
        if "pkcs12" not in info.inline and "ca" not in info.inline and not atts & {"ca", "pkcs12"}:
            _err("Профиль не собран: нет сертификата CA: добавьте ca.crt или PKCS#12 (.p12)", "bad_args")
        if info.auth_user_pass and not str(args.get("username") or "").strip():
            _err("Профиль требует логин (auth-user-pass): заполните логин и пароль", "bad_args")
        remote, port, proto = info.remote, info.port, info.proto
    else:
        from vless2socks.url import parse_openvpn_url
        cur = parse_openvpn_url(n["_url"])
        remote, port, proto = cur.address, cur.port, cur.proto
    try:
        srv = OpenVPNServer(address=remote, port=port, proto=proto, profile="SANDBOX/client.ovpn",
                            remark=str(args.get("name") or "").strip(), via=str(args.get("via") or "").strip())
    except Exception as e:
        _err(f"Профиль не собран: {hp.scrub(e)}", "bad_args")
    _set_url(state, n, srv.to_url(), True)
    if srv.remark:
        n["name"] = srv.remark
    o = n.get("_ovpn") or {}
    user = str(args.get("username") or "").strip()
    n["_ovpn"] = {"username": user, "has_password": bool(args.get("password")) or (
        args.get("password") is None and bool(o.get("has_password")) and o.get("username") == user)}
    return {"node": _detail(state, n), "needs_restart": bool(n.get("running"))}


# ── batch of .conf ──
def _token(state, data: dict) -> str:
    import secrets
    tok = secrets.token_hex(8)
    state["proxies"]["tokens"][tok] = data
    return tok


def _get_token(state, tok, kind) -> dict:
    d = state["proxies"]["tokens"].get(str(tok or ""))
    if not d or d.get("kind") != kind:
        _err("список устарел - прочитайте заново", "not_found")
    return d


@sb_op("conf_batch.read")
def conf_batch_read(state, args):
    import conf_batch
    _, _, hx = _host()
    _ensure(state)
    items = hx.items_from(args.get("items"))
    if not items:
        _err("ничего не прочитано", "bad_args")
    conf_batch.mark_duplicates(items, [(n["name"], n.get("_url", "")) for n in state["nodes"]])
    return {"token": _token(state, {"kind": "conf_batch", "items": items}), "rows": hx.batch_rows(items)}


@sb_op("conf_batch.add")
def conf_batch_add(state, args):
    import conf_batch
    _ensure(state)
    d = _get_token(state, args.get("token"), "conf_batch")
    items = d["items"]
    chosen = []
    for sel in args.get("items") or []:
        i = int(sel.get("i", -1)) if isinstance(sel, dict) else int(sel)
        if 0 <= i < len(items) and not items[i].error and items[i].url:
            it = items[i]
            nm = str((sel.get("name") if isinstance(sel, dict) else "") or "").strip()
            if nm:
                it.name = nm[:120]
            chosen.append(it)
    if not chosen:
        _err("не отмечено ни одной записи", "bad_args")
    conf_batch.unique_names(chosen, [n["name"] for n in state["nodes"]])
    first = int(max((float(n.get("order", 0)) for n in state["nodes"]), default=0)) + 1
    created = []
    for k, it in enumerate(chosen):
        n = _new_node(state, it.name, it.url, order=first + k)
        created.append({"sid": n["sid"], "name": n["name"], "port": n["port"]})
    state["proxies"]["tokens"].pop(str(args.get("token")), None)
    return {"created": created}


# ── subscriptions ──
def _fake_body(url: str) -> list:
    """A fake subscription (no network): 3 vless links from the URL, a vmess and a broken vless."""
    low = url.lower()
    if "fail" in low:
        raise HostError("Не удалось загрузить подписку ни напрямую, ни через работающие прокси.", "sub_network")
    if "format" in low:
        raise HostError("Ответ - не подписка (ожидались ссылки vless://, текстом или base64).", "sub_bad_format")
    h = zlib.crc32(url.encode()) % 900 + 100
    if "empty" in low:
        return ["vmess://eyJhZGQiOiJleGFtcGxlIn0=", "trojan://x@203.0.113.9:443"]
    return [f"vless://5a1d0b7e-{h:04d}-4000-8000-0000000000{k:02d}@sub{k}.example.org:443?type=tcp&security=tls"
            f"#SUB%20{h}-{k}" for k in range(1, 4)] + ["vmess://eyJhZGQiOiJleGFtcGxlIn0=", "vless://broken"]


@sb_op("subscriptions.preview")
def subscriptions_preview(state, args):
    import subscriptions
    _, _, hx = _host()
    _ensure(state)
    url = str(args.get("url") or "").strip()
    if url:
        try:
            subscriptions.validate_subscription_url(url)
        except subscriptions.SubscriptionError as e:
            w = hx.sub_error(e)
            _err(w.text, w.code)
    lines = args.get("lines")
    route = str(args.get("route") or "")
    extra = int(args.get("unsupported_extra") or 0)
    if lines is None:
        lines = _fake_body(url)
        route = "напрямую (песочница)"
    parsed = subscriptions.extract_vless_links([str(x) for x in lines], [n.get("_url", "") for n in state["nodes"]])
    tok = _token(state, {"kind": "sub", "url": url, "links": parsed.links})
    return {"token": tok, "count": len(parsed.links), "duplicates": parsed.duplicates,
            "unsupported": parsed.unsupported + extra, "invalid": parsed.invalid, "route": route,
            "url_host": hx.sub_host(url)}


@sb_op("subscriptions.add")
def subscriptions_add(state, args):
    import subscriptions
    _, hp, _ = _host()
    tab = _ensure(state)
    d = _get_token(state, args.get("token"), "sub")
    if not d["links"]:
        _err("Нет новых vless-прокси", "sub_no_links")
    gid = str(args.get("group_id") or "") or None
    new_group = str(args.get("new_group") or "").strip()
    if new_group:
        g = proxies_group_create(state, {"name": new_group})["group"]
        gid = g["id"]
    elif gid and not any(g["id"] == gid for g in _groups(state)):
        _err("группа не найдена", "not_found")
    gname = next((g["name"] for g in _groups(state) if g["id"] == gid), "Unsorted")
    url = d.get("url") or ""
    rec = next((s for s in tab["subs"] if s["url"] == url), None)
    if rec is None:
        rec = {"id": f"sub_{zlib.crc32(url.encode()):08x}", "url": url}
        tab["subs"].append(rec)
    rec.update(type="vless", group=gid or "", last_added=len(d["links"]), updated=time.strftime("%Y-%m-%d %H:%M:%S"))
    first = int(max((float(n.get("order", 0)) for n in state["nodes"]), default=0)) + 1
    created, ports = [], []
    for k, link in enumerate(d["links"]):
        n = _new_node(state, subscriptions.link_name(link), link, order=first + k, groups=[gid] if gid else [])
        n["_sub"] = rec["id"]
        created.append(n["sid"])
        ports.append(n["port"])
        if hp._bool(args.get("start_after")):
            _start(state, n)
    tab["tokens"].pop(str(args.get("token")), None)
    return {"ports": ports, "group_id": gid, "group_name": gname, "subscription": rec["id"], "created": created}


@sb_op("subscriptions.list")
def subscriptions_list(state, args):
    _, _, hx = _host()
    tab = _ensure(state)
    return {"subscriptions": [{"id": s["id"], "url_host": hx.sub_host(s["url"]), "type": s.get("type", ""),
                               "group": s.get("group", ""), "last_added": s.get("last_added", 0),
                               "updated": s.get("updated", "")} for s in tab["subs"]]}


# ── On-Bridge via a chain ──
def _bridges(state, n, chain) -> list:
    hop = chain["hops"][0]
    if hop.get("bridge_src") == "sets":
        sids = []
        for st in state["proxies"]["sets"]:
            if st["id"] in hop.get("sets", []):
                sids += [s for s in st["sids"] if s not in sids]
        pool = [x for x in state["nodes"] if x["sid"] in sids and x["sid"] != n["sid"]]
    else:
        pool = [x for x in state["nodes"] if x.get("bridge") and x["sid"] != n["sid"]]
    return pool


def _ob_view(state, n) -> dict:
    chain = state["proxies"]["onbridge"].get(n["sid"])
    if chain is None:
        _err("у узла нет служебной цепочки On-Bridge", "not_found")
    hop = chain["hops"][0]
    bridges = _bridges(state, n, chain)
    sids = [b["sid"] for b in bridges]
    if hop.get("ref") not in sids:
        live = [b for b in bridges if b["sid"] not in hop.get("pool_exclude", [])]
        hop["ref"] = (hop.get("pref") if hop.get("pref") in sids else (live[0]["sid"] if live else ""))
    now_b = next((b for b in bridges if b["sid"] == hop.get("ref")), None)
    sets = [{"id": st["id"], "name": st["name"], "n": len(st["sids"]), "checked": st["id"] in hop.get("sets", []),
             "why": ""} for st in state["proxies"]["sets"]]
    return {"chain": {"id": chain["id"], "name": chain["name"]}, "source": hop.get("bridge_src", "group"),
            "sets": sets,
            "bridges": [{"sid": b["sid"], "name": b["name"], "port": b["port"],
                         "state": "up" if b.get("running") else "down", "ip": b.get("ip_shown", ""),
                         "in_pool": b["sid"] not in hop.get("pool_exclude", []), "now": b["sid"] == hop.get("ref")}
                        for b in bridges],
            "pref": hop.get("pref", "") if hop.get("pref") in sids else "", "now": hop.get("ref", ""),
            "now_text": f"{now_b['name']} :{now_b['port']}" if now_b else "",
            "node": {"sid": n["sid"], "name": n["name"], "port": str(n["port"])}}


@sb_op("onbridge.set")
def onbridge_set(state, args):
    _, hp, _ = _host()
    n = _node(state, args["sid"])
    on = hp._bool(args.get("on"))
    tab = state["proxies"]
    if on:
        if n.get("bridge"):
            _err("мост не может ходить через мост", "bad_args")
        if _proto(n) == "openvpn" and n["sid"] not in tab["onbridge"]:
            _err("OpenVPN работает своим процессом и не ходит через мост цепочки", "refused")
        if n["sid"] not in tab["onbridge"]:
            num = len(tab["onbridge"]) + 1
            tab["onbridge"][n["sid"]] = {"id": f"chain-ob{num}", "name": f"On-Bridge · {n['name']}",
                                         "hops": [{"bridge_src": "group", "pref": "", "pool_exclude": [], "sets": [],
                                                   "ref": ""}]}
            _log(state, n["sid"], f"⛓ [On-Bridge] ON: {n['name']}")
        n["on_bridge"] = False
        n["onbridge_chain"] = tab["onbridge"][n["sid"]]["id"]
    else:
        if tab["onbridge"].pop(n["sid"], None):
            _log(state, n["sid"], f"⛓ [On-Bridge] OFF: {n['name']}")
        n["onbridge_chain"] = None
    return _out(state, n)


@sb_op("onbridge.get")
def onbridge_get(state, args):
    return _ob_view(state, _node(state, args["sid"]))


@sb_op("onbridge.save_pool")
def onbridge_save_pool(state, args):
    n = _node(state, args["sid"])
    view = _ob_view(state, n)
    sids = [b["sid"] for b in view["bridges"]]
    exclude = [str(s) for s in args.get("exclude") or [] if str(s) in sids]
    pref = str(args.get("pref") or "")
    if sids and len(set(exclude)) >= len(sids):
        _err("Отметьте хотя бы один мост", "bad_args")
    if pref and (pref not in sids or pref in exclude):
        _err("первым можно выбрать только мост из пула", "bad_args")
    hop = state["proxies"]["onbridge"][n["sid"]]["hops"][0]
    hop.update(pref=pref, pool_exclude=exclude)
    if hop.get("ref") in exclude or (pref and hop.get("ref") != pref):
        hop["ref"] = ""
    _log(state, n["sid"], f"⛓ [On-Bridge] {n['name']}: bridge first {pref or 'auto'}, left out {len(exclude)}")
    return _ob_view(state, n)


@sb_op("onbridge.source")
def onbridge_source(state, args):
    n = _node(state, args["sid"])
    _ob_view(state, n)
    hop = state["proxies"]["onbridge"][n["sid"]]["hops"][0]
    src = str(args.get("source") or "group")
    ids = [str(s) for s in args.get("set_ids") or [] if any(st["id"] == s for st in state["proxies"]["sets"])]
    if src == "sets" and not ids:
        _err("выберите хотя бы один набор избранного", "refused")
    hop.update(bridge_src=src, sets=ids if src == "sets" else [], pool_exclude=[], pref="", ref="")
    return _ob_view(state, n)


@sb_op("onbridge.drop")
def onbridge_drop(state, args):
    n = _node(state, args["sid"])
    view = _ob_view(state, n)
    hop = state["proxies"]["onbridge"][n["sid"]]["hops"][0]
    pool = [b["sid"] for b in view["bridges"] if b["in_pool"]]
    if len(pool) <= 1:
        _err("нельзя исключить последний мост: пул мостов был бы пуст", "refused")
    old = hop.get("ref")
    hop["pool_exclude"] = list(hop.get("pool_exclude", [])) + [old]
    if hop.get("pref") == old:
        hop["pref"] = ""
    hop["ref"] = ""
    return _ob_view(state, n)


@sb_op("onbridge.migrate_plan")
def onbridge_migrate_plan(state, args):
    tab = _ensure(state)
    plan = []
    for n in state["nodes"]:
        if not n.get("on_bridge") or n.get("bridge"):
            continue
        skip = "уже есть служебная цепочка" if n["sid"] in tab["onbridge"] else (
            "OpenVPN / AmneziaWG - свой процесс" if _proto(n) in ("openvpn", "amneziawg") else "")
        plan.append({"sid": n["sid"], "name": n["name"], "port": n["port"], "proto": _proto(n), "pref": "",
                     "pref_port": None, "strict": False, "action": "skip" if skip else "chain", "why": skip,
                     "note": "", "pref_name": ""})
    return {"plan": plan}


@sb_op("onbridge.migrate")
def onbridge_migrate(state, args):
    plan = onbridge_migrate_plan(state, {})["plan"]
    done = []
    for p in plan:
        if p["action"] == "chain":
            onbridge_set(state, {"sid": p["sid"], "on": True})
            done.append(p["sid"])
    return {"plan": plan, "backup": "sandbox/backups/onbridge_demo", "done": done,
            "skip": [p["sid"] for p in plan if p["action"] == "skip"], "errors": []}
