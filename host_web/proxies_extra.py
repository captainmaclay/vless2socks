"""host_web: the Proxies tab, part 2 - upstream editors (SOCKS5 / WireGuard / AmneziaWG / OpenVPN), pasted .conf,
the batch of .conf, subscriptions, On-Bridge via a chain. Loaded by host_web/proxies.py.

The pure helpers (fields -> link, link -> masked form, .conf -> fields, rows of a .conf batch) are shared with the
sandbox (webui_proto/backend/main_ui/sandbox/proxies.py), so both answer the same.
"""

from __future__ import annotations

import base64
import secrets as _secrets
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Optional

from host_web import WebError, op
from host_web.proxies import (_bool, _call, _changed, detail, find, gui_module, node, proto_of, scrub, set_url)

# ── pure helpers (no app) ──


def _ip_list(v) -> list[str]:
    if isinstance(v, (list, tuple)):
        return [str(x).strip() for x in v if str(x).strip()]
    return [x.strip() for x in str(v or "").split(",") if x.strip()]


def _int(v, default: int) -> int:
    s = str(v if v is not None else "").strip()
    return int(s) if s.isdigit() else default


def _port(v) -> int:
    try:
        p = int(str(v).strip())
    except (TypeError, ValueError):
        raise WebError("Укажите порт 1-65535", "bad_args")
    if not 1 <= p <= 65535:
        raise WebError("Укажите порт 1-65535", "bad_args")
    return p


def current_server(url: str):
    try:
        from vless2socks.url import parse_proxy_url
        return parse_proxy_url(str(url or ""), strict=False) if str(url or "").strip() else None
    except Exception:
        return None


def build_upstream(proto: str, payload: dict, current_url: str) -> str:
    """The link of a new upstream from the editor's payload. Secret fields left null keep the current value
    (the form shows them masked); validation as in the Tk dialogs."""
    from vless2socks.url import (AmneziaWGServer, SocksServer, WireGuardServer, parse_awg_text, parse_socks_link)
    from host_web.proxies import normalize_url
    cur = current_server(current_url)
    if proto == "vless":
        url = str(payload.get("url") or "").strip()
        out = normalize_url(url)
        if proto_of(out) == "vless":
            from vless2socks.url import parse_vless_url
            try:
                parse_vless_url(out, strict=False)
            except Exception as e:
                raise WebError(f"Ссылка VLESS не разбирается: {scrub(e)}", "bad_args")
        return out
    if proto == "socks5":
        if payload.get("link") is not None:
            text = str(payload.get("link") or "").strip()
            try:
                return parse_socks_link(text).to_url()
            except Exception as e:
                raise WebError(f"Не удалось прочитать ссылку: {scrub(e)}. Формат: socks5://логин:пароль@адрес:порт",
                               "bad_args")
        f = payload.get("fields") or {}
        addr = str(f.get("address") or "").strip()
        if not addr:
            raise WebError("Укажите адрес", "bad_args")
        port = _port(f.get("port"))
        pw = f.get("password")
        if pw is None:
            pw = getattr(cur, "password", "") if isinstance(cur, SocksServer) else ""
        try:
            return SocksServer(address=addr, port=port, username=str(f.get("username") or "").strip(),
                               password=str(pw or ""), version=5, remark=str(f.get("name") or "").strip()).to_url()
        except Exception as e:
            raise WebError(scrub(e), "bad_args")
    if proto in ("wireguard", "amneziawg"):
        f = payload.get("fields") or {}
        old = cur if isinstance(cur, WireGuardServer) else None
        priv = f.get("private_key")
        priv = (old.secret_key if old else "") if priv is None else str(priv).strip()
        psk = f.get("psk")
        psk = (old.preshared_key if old else "") if psk is None else str(psk).strip()
        pub = str(f.get("public_key") or "").strip()
        addr = str(f.get("address") or "").strip()
        if not priv:
            raise WebError("Укажите закрытый ключ (PrivateKey)", "bad_args")
        if not pub:
            raise WebError("Укажите публичный ключ сервера (PublicKey)", "bad_args")
        if not addr:
            raise WebError("Укажите адрес", "bad_args")
        port = _port(f.get("port"))
        kw = dict(address=addr, port=port, secret_key=priv, peer_public_key=pub,
                  local_address=_ip_list(f.get("local_address")) or ["10.0.0.2/32"],
                  allowed_ips=_ip_list(f.get("allowed_ips")), preshared_key=psk, mtu=_int(f.get("mtu"), 1420),
                  keep_alive=_int(f.get("keepalive"), 0), dns=_ip_list(f.get("dns")), remark=str(f.get("name") or "").strip())
        try:
            if proto == "amneziawg":
                srv = AmneziaWGServer(awg=parse_awg_text(str(f.get("awg_text") or "")), **kw)
            else:
                srv = WireGuardServer(**kw)
            return srv.to_url()
        except WebError:
            raise
        except Exception as e:
            raise WebError(scrub(e), "bad_args")
    raise WebError(f"неизвестный протокол {proto}", "bad_args")


def wg_fields(srv, with_secrets: bool) -> dict:
    from vless2socks.url import AmneziaWGServer
    out = {
        "name": srv.remark or "", "address": srv.address, "port": srv.port, "public_key": srv.peer_public_key,
        "local_address": ",".join(srv.local_address or []), "allowed_ips": ",".join(srv.allowed_ips or []),
        "dns": ",".join(srv.dns or []), "mtu": srv.mtu or 1420, "keepalive": srv.keep_alive or "",
        "awg_text": srv.awg_text() if isinstance(srv, AmneziaWGServer) else "",
        "has_private_key": bool(srv.secret_key), "has_psk": bool(srv.preshared_key),
    }
    if with_secrets:
        out["private_key"] = srv.secret_key
        out["psk"] = srv.preshared_key
    return out


def upstream_form(url: str, profile_reader=None) -> dict:
    """The editor's form of the current upstream, secrets masked (has_* flags)."""
    from vless2socks.url import OpenVPNServer, SocksServer, WireGuardServer
    url = str(url or "").strip()
    proto = proto_of(url)
    srv = current_server(url)
    form: dict[str, Any] = {"proto": proto, "has_url": bool(url), "valid": srv is not None, "fields": {}}
    if isinstance(srv, SocksServer):
        form["fields"] = {"name": srv.remark, "address": srv.address, "port": srv.port, "username": srv.username,
                          "has_password": bool(srv.password)}
    elif isinstance(srv, WireGuardServer):
        form["fields"] = wg_fields(srv, False)
    elif isinstance(srv, OpenVPNServer):
        f = {"name": srv.remark, "via": srv.via, "remote": srv.address, "port": srv.port, "proto": srv.proto,
             "has_profile": False, "username": "", "has_password": False, "has_key_password": False, "inline": []}
        if profile_reader:
            f.update(profile_reader(srv))
        form["fields"] = f
    return form


def parse_conf(text: str, kind: str) -> dict:
    """A pasted / loaded WireGuard or AmneziaWG .conf (or wg:// awg:// link) -> the editor's fields (with the keys:
    it is the user's own input going back to their form). An AmneziaWG config in the WireGuard editor switches it."""
    from vless2socks.url import AmneziaWGServer, WireGuardServer, parse_proxy_url, parse_wireguard_conf
    text = str(text or "").strip().lstrip("﻿")
    if not text:
        raise WebError("Пустой текст", "bad_args")
    try:
        if "[interface]" in text.lower():
            srv = parse_wireguard_conf(text, strict=False)
        else:
            srv = parse_proxy_url(text, strict=False)
    except Exception as e:
        raise WebError(f"Некорректный файл конфигурации WireGuard: {scrub(e)}", "bad_args")
    if not isinstance(srv, WireGuardServer):
        raise WebError("Это не конфигурация WireGuard / AmneziaWG", "bad_args")
    awg = isinstance(srv, AmneziaWGServer)
    return {"kind": "amneziawg" if awg else "wireguard", "switched_to_awg": awg and kind != "amneziawg",
            "fields": wg_fields(srv, True)}


def export_conf(fields: dict, kind: str, current_url: str) -> str:
    url = build_upstream(kind, {"fields": fields}, current_url)
    srv = current_server(url)
    if srv is None or not hasattr(srv, "to_conf"):
        raise WebError("не удалось собрать .conf", "bad_args")
    return srv.to_conf()


def batch_type(item) -> str:
    if getattr(item, "provider", "") == "airvpn":
        return "AirVPN"
    return "AmneziaWG" if getattr(item, "kind", "") == "amneziawg" else "WireGuard"


def batch_rows(items) -> list[dict]:
    rows = []
    for i, it in enumerate(items):
        tt = batch_type(it) if not it.error else ""
        rows.append({"i": i, "name": it.name, "kind": it.kind, "type_title": tt,
                     "badge": "!" if it.error else {"AirVPN": "AV", "AmneziaWG": "AWG"}.get(tt, "WG"),
                     "endpoint": it.endpoint, "error": scrub(it.error), "duplicate": it.duplicate,
                     "checked": not it.error and not it.duplicate})
    return rows


def items_from(raw: list) -> list:
    import conf_batch
    out = []
    for r in raw or []:
        if not isinstance(r, dict):
            continue
        out.append(conf_batch.ConfItem(source=str(r.get("source") or ""), name=str(r.get("name") or ""),
                                       kind=str(r.get("kind") or ""), provider=str(r.get("provider") or ""),
                                       url=str(r.get("url") or ""), endpoint=str(r.get("endpoint") or ""),
                                       error=str(r.get("error") or "")))
    return out


def sub_host(url: str) -> str:
    from urllib.parse import urlsplit
    try:
        p = urlsplit(str(url or ""))
        return f"{p.scheme}://{p.hostname or ''}" + (f":{p.port}" if p.port else "")
    except ValueError:
        return ""


SUB_ERR = {
    "bad_url": "Введите URL, начинающийся с http:// или https://",
    "network": "Не удалось загрузить подписку ни напрямую, ни через работающие прокси.",
    "http_status": "Сервер подписки ответил HTTP {detail}.",
    "bad_format": "Ответ - не подписка (ожидались ссылки vless://, текстом или base64).",
    "too_large": "Подписка больше 5 МБ.",
    "no_ports": "Не хватает свободных портов от стартового (не хватает {detail}).",
}


def sub_error(e) -> WebError:
    code = getattr(e, "code", "") or "network"
    text = SUB_ERR.get(code, str(e)).format(detail=scrub(getattr(e, "detail", "") or ""))
    return WebError(text, f"sub_{code}")


# ── tokens: links of a batch / a subscription stay on this side between "read" and "add" ──
_TOKENS: dict[str, dict] = {}
_TOKEN_TTL = 1800.0


def put_token(data: dict) -> str:
    now = time.time()
    for k in [k for k, v in _TOKENS.items() if now - v.get("_at", now) > _TOKEN_TTL]:
        _TOKENS.pop(k, None)
    tok = _secrets.token_hex(8)
    _TOKENS[tok] = dict(data, _at=now)
    return tok


def get_token(tok: str, kind: str) -> dict:
    d = _TOKENS.get(str(tok or ""))
    if not d or d.get("kind") != kind:
        raise WebError("список устарел - прочитайте заново", "not_found")
    return d


# ── upstream ops ──


def _profile_reader(srv) -> dict:
    """What the OpenVPN form may show about the built profile: login (not the password), what is inline."""
    out: dict = {}
    try:
        prof = Path(srv.profile)
        if not prof.is_file():
            return out
        out["has_profile"] = True
        from vless2socks.openvpn import parse_ovpn
        out["inline"] = sorted(parse_ovpn(prof.read_text(encoding="utf-8")).inline)
        auth = prof.parent / "auth.txt"
        if auth.is_file():
            lines = auth.read_text(encoding="utf-8").splitlines()
            out["username"] = lines[0] if lines else ""
            out["has_password"] = len(lines) > 1 and bool(lines[1])
        out["has_key_password"] = (prof.parent / "askpass.txt").is_file()
    except Exception:
        pass
    return out


@op("proxies.upstream_form")
def proxies_upstream_form(app, args: dict) -> dict:
    inst = node(app, str(args["sid"]))
    return {"form": upstream_form(str(inst.cfg.get("url", "")), _profile_reader)}


@op("proxies.set_upstream")
def proxies_set_upstream(app, args: dict) -> dict:
    """OK of a SOCKS5 / WireGuard / AmneziaWG editor or the VLESS field: the link changes and is saved (no restart,
    as in Tk; a protected node asks first - code "pinned" until confirm_pinned)."""
    inst = node(app, str(args["sid"]))
    proto = str(args.get("proto") or "")
    url = build_upstream(proto, args, str(inst.cfg.get("url", "")))
    if set_url(app, inst, url, _bool(args.get("confirm_pinned"))):
        new_proto = proto_of(url)
        if new_proto == "socks5" and (args.get("fields") or {}).get("name"):
            pass
        _changed(app, inst)
        _call(app, "refresh_overview")
        srv = current_server(url)
        inst._log(f"Configured {new_proto} upstream: {scrub(srv.describe()) if srv else ''}")
    return {"node": detail(app, inst), "needs_restart": bool(inst.running)}


@op("proxies.parse_conf", tk=False)
def proxies_parse_conf(app, args: dict) -> dict:
    return parse_conf(str(args.get("text") or ""), str(args.get("kind") or "wireguard"))


@op("proxies.export_conf", danger=True)
def proxies_export_conf(app, args: dict) -> dict:
    """SECRET: "📄 Копировать как .conf" - the .conf with the keys (null secrets - the node's current ones)."""
    cur = ""
    if args.get("sid"):
        cur = str(find(app, str(args["sid"])).cfg.get("url", ""))
    return {"text": export_conf(args.get("fields") or {}, str(args.get("kind") or "wireguard"), cur)}


# ── OpenVPN ──
_OVPN_INSTALL: dict = {"state": "", "text": ""}


@op("openvpn.status", tk=False)
def openvpn_status(app, args: dict) -> dict:
    try:
        from vless2socks.openvpn import find_openvpn
        exe = find_openvpn()
    except Exception:
        exe = None
    return {"installed": bool(exe), "exe": str(exe or ""), "install": dict(_OVPN_INSTALL)}


@op("openvpn.install", danger=True, tk=False)
def openvpn_install(app, args: dict) -> dict:
    """[Установить OpenVPN]: winget in the background (as openvpn_dialog.py)."""
    if _OVPN_INSTALL.get("state") == "running":
        raise WebError("установка уже идёт", "busy")
    import subprocess
    import sys

    def work():
        _OVPN_INSTALL.update(state="running", text="Установка OpenVPN через winget…")
        try:
            r = subprocess.run(["winget", "install", "--id", "OpenVPNTechnologies.OpenVPN", "-e", "--silent",
                                "--accept-package-agreements", "--accept-source-agreements"],
                               capture_output=True, text=True, timeout=900,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0)
            _OVPN_INSTALL.update(state="done" if r.returncode == 0 else "fail",
                                 text="OpenVPN установлен" if r.returncode == 0 else f"winget: код {r.returncode}")
        except Exception as e:
            _OVPN_INSTALL.update(state="fail", text=scrub(e))
    threading.Thread(target=work, daemon=True, name="web-openvpn-install").start()
    return {"started": True}


def ovpn_validate(args: dict, have_profile: bool) -> None:
    if not str(args.get("ovpn_text") or "").strip() and not have_profile:
        raise WebError("Загрузите или вставьте профиль .ovpn", "bad_args")
    via = str(args.get("via") or "").strip()
    if via:
        h, _, p = via.rpartition(":")
        if not h or not p.isdigit() or not 1 <= int(p) <= 65535:
            raise WebError("Прокси для подключения - host:port", "bad_args")
    for tag, a in (args.get("attachments") or {}).items():
        if tag not in ("ca", "cert", "key", "pkcs12", "tls-auth", "tls-crypt", "tls-crypt-v2"):
            raise WebError(f"неизвестное вложение {tag}", "bad_args")
        if not isinstance(a, dict) or not a.get("b64"):
            raise WebError(f"пустой файл {tag}", "bad_args")


@op("proxies.set_openvpn")
def proxies_set_openvpn(app, args: dict) -> dict:
    """[Сохранить] of the OpenVPN profile: build_profile -> instances/openvpn/<global_id>/client.ovpn (certificates
    inside, auth.txt / askpass.txt next to it); null passwords keep the saved ones; empty profile text keeps the
    built profile."""
    from vless2socks.openvpn import build_profile, parse_ovpn
    from vless2socks.url import OpenVPNServer, parse_openvpn_url
    G = gui_module(app)
    inst = node(app, str(args["sid"]))
    url = str(inst.cfg.get("url", ""))
    cur = None
    if proto_of(url) == "openvpn":
        try:
            cur = parse_openvpn_url(url)
        except Exception:
            cur = None
    cur_prof = Path(cur.profile) if cur and cur.profile else None
    have = bool(cur_prof and cur_prof.is_file())
    ovpn_validate(args, have)
    text = str(args.get("ovpn_text") or "").strip()
    if not text:
        text = cur_prof.read_text(encoding="utf-8")
    dest = Path(G.openvpn_profile_dir(G.ROOT_DIR, inst.global_id))
    username = str(args.get("username") or "").strip()
    password = args.get("password")
    key_password = args.get("key_password")
    if password is None:
        password = ""
        auth = dest / "auth.txt"
        if auth.is_file():
            lines = auth.read_text(encoding="utf-8").splitlines()
            if lines and lines[0] == username and len(lines) > 1:
                password = lines[1]
    if key_password is None:
        ap = dest / "askpass.txt"
        key_password = ap.read_text(encoding="utf-8").strip() if ap.is_file() else ""
    tmp = Path(tempfile.mkdtemp(prefix="v2s_web_ovpn_"))
    try:
        attachments = {}
        for tag, a in (args.get("attachments") or {}).items():
            p = tmp / (Path(str(a.get("name") or tag)).name or tag)
            p.write_bytes(base64.b64decode(str(a["b64"])))
            attachments[tag] = p
        kd = str(args.get("key_direction") or "")
        try:
            prof = build_profile(text, dest, attachments=attachments,
                                 base_dir=cur_prof.parent if cur_prof else None, username=username,
                                 password=str(password or ""), key_password=str(key_password or ""),
                                 key_direction=kd if "tls-auth" in attachments else "")
            info = parse_ovpn(prof.read_text(encoding="utf-8"))
            if info.auth_user_pass and not username:
                raise WebError("Профиль требует логин (auth-user-pass): заполните логин и пароль", "bad_args")
            srv = OpenVPNServer(address=info.remote, port=info.port, proto=info.proto, profile=str(prof),
                                remark=str(args.get("name") or "").strip(), via=str(args.get("via") or "").strip())
        except WebError:
            raise
        except Exception as e:
            raise WebError(f"Профиль не собран: {scrub(e)}", "bad_args")
    finally:
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    new_url = srv.to_url()
    if new_url != url:
        set_url(app, inst, new_url, True)
    if srv.remark:
        inst.cfg["name"] = srv.remark
    _changed(app, inst)
    _call(app, "refresh_overview")
    inst._log(f"Configured OpenVPN: {scrub(srv.describe())}")
    return {"node": detail(app, inst), "needs_restart": bool(inst.running)}


# ── batch of .conf ──


@op("conf_batch.read")
def conf_batch_read(app, args: dict) -> dict:
    """Rows of a batch parsed by the backend (conf_batch.read_paths / read_text): duplicates against the existing
    proxies (endpoint + private key) and within the list; the links stay here under a token."""
    import conf_batch
    items = items_from(args.get("items"))
    if not items:
        raise WebError("ничего не прочитано", "bad_args")
    if len(items) > 500:
        raise WebError("слишком много записей (до 500)", "bad_args")
    existing = [(i.get_display_name(), str(i.cfg.get("url", ""))) for i in app.instances]
    conf_batch.mark_duplicates(items, existing)
    tok = put_token({"kind": "conf_batch", "items": items})
    return {"token": tok, "rows": batch_rows(items)}


def pick_batch(args: dict) -> list:
    d = get_token(args.get("token"), "conf_batch")
    items = d["items"]
    out = []
    for sel in args.get("items") or []:
        i = int(sel.get("i", -1)) if isinstance(sel, dict) else int(sel)
        if not 0 <= i < len(items) or items[i].error or not items[i].url:
            continue
        it = items[i]
        name = str((sel.get("name") if isinstance(sel, dict) else "") or "").strip()
        if name:
            it.name = name[:120]
        out.append(it)
    if not out:
        raise WebError("не отмечено ни одной записи", "bad_args")
    return out


@op("conf_batch.add")
def conf_batch_add(app, args: dict) -> dict:
    """[Добавить]: stopped proxies on free ports (allocated first), unique names (app.add_conf_batch)."""
    chosen = pick_batch(args)
    created = app.add_conf_batch(chosen)
    _TOKENS.pop(str(args.get("token")), None)
    return {"created": [{"sid": i.cfg.get("sid", ""), "name": i.get_display_name(),
                         "port": int(i.get_listen()[1])} for i in created]}


# ── subscriptions ──


@op("subscriptions.preview")
def subscriptions_preview(app, args: dict) -> dict:
    """Lines of a downloaded / pasted subscription (the backend fetched and decoded them): new vless links counted
    against the existing proxies; the links stay here under a token."""
    import subscriptions
    url = str(args.get("url") or "").strip()
    if url:
        try:
            url = subscriptions.validate_subscription_url(url)
        except subscriptions.SubscriptionError as e:
            raise sub_error(e)
    lines = [str(x) for x in args.get("lines") or []]
    parsed = subscriptions.extract_vless_links(lines, [str(i.cfg.get("url", "")) for i in app.instances])
    tok = put_token({"kind": "sub", "url": url, "links": parsed.links})
    return {"token": tok, "count": len(parsed.links), "duplicates": parsed.duplicates,
            "unsupported": parsed.unsupported + int(args.get("unsupported_extra") or 0), "invalid": parsed.invalid,
            "route": str(args.get("route") or ""), "url_host": sub_host(url)}


@op("subscriptions.add")
def subscriptions_add(app, args: dict) -> dict:
    import proxy_groups
    import subscriptions
    d = get_token(args.get("token"), "sub")
    if not d["links"]:
        raise WebError("Нет новых vless-прокси", "sub_no_links")
    new_group = str(args.get("new_group") or "").strip() or None
    gid = str(args.get("group_id") or "") or None
    if new_group:
        try:
            proxy_groups.validate_new_name(new_group)
        except proxy_groups.GroupNameError as e:
            raise WebError("Имя группы не может быть пустым" if e.code == "empty"
                           else f"Группа «{new_group}» уже существует", "bad_args")
        gid = None
    elif gid and proxy_groups.get_group(gid) is None:
        raise WebError("группа не найдена", "not_found")
    try:
        res = app.add_subscription_proxies(d.get("url") or "", d["links"], gid, new_group, _bool(args.get("start_after")))
    except subscriptions.SubscriptionError as e:
        raise sub_error(e)
    _TOKENS.pop(str(args.get("token")), None)
    return {"ports": res["ports"], "group_id": res["group_id"], "group_name": res["group_name"],
            "subscription": res["subscription"].get("id", ""),
            "created": [i.cfg.get("sid", "") for i in res["instances"]]}


@op("subscriptions.list")
def subscriptions_list(app, args: dict) -> dict:
    import subscriptions
    return {"subscriptions": [{"id": s.get("id", ""), "url_host": sub_host(s.get("url", "")), "type": s.get("type", ""),
                               "group": s.get("group", ""), "last_added": s.get("last_added", 0),
                               "updated": s.get("updated", "")} for s in subscriptions.load_subscriptions()]}


# ── On-Bridge via a chain ──


@op("onbridge.set")
def onbridge_set(app, args: dict) -> dict:
    """⛓ On-Bridge через цепочку [x]: the node's service chain made / removed (nothing restarted here)."""
    inst = node(app, str(args["sid"]))
    on = _bool(args.get("on"))
    if on and inst.is_bridge_node():
        raise WebError("мост не может ходить через мост", "bad_args")
    res = app._onbridge_set_many([inst], on)
    if res.get("errors"):
        raise WebError(scrub(res["errors"][0][1]), "refused")
    return {"node": detail(app, inst)}


def _onbridge_view(app, inst) -> dict:
    import chains_model
    chain = inst.onbridge_chain()
    if chain is None:
        raise WebError("у узла нет служебной цепочки On-Bridge", "not_found")
    hop1 = (chain.get("hops") or [{}])[0] or {}
    excluded = [str(s) for s in (hop1.get("pool_exclude") or [])]
    bridges = app._onbridge_bridges(inst)
    sids = [b["sid"] for b in bridges]
    pref = str(hop1.get("pref") or "")
    now = str(hop1.get("ref") or "")
    out_b = [{"sid": b["sid"], "name": b.get("name", ""), "port": b.get("port", ""), "state": b.get("state", "down"),
              "ip": b.get("ip", ""), "in_pool": b["sid"] not in excluded, "now": b["sid"] == now} for b in bridges]
    now_b = next((b for b in bridges if b["sid"] == now), None)
    return {"chain": {"id": chain.get("id", ""), "name": chain.get("name", "")},
            "source": "sets" if chains_model.bridge_source(hop1) == chains_model.BRIDGE_SRC_SETS else "group",
            "sets": app._onbridge_sets(inst), "bridges": out_b, "pref": pref if pref in sids else "",
            "now": now, "now_text": f"{now_b['name']} :{now_b['port']}" if now_b else now,
            "node": {"sid": inst.cfg.get("sid", ""), "name": inst.get_display_name(), "port": inst.get_listen()[1]}}


@op("onbridge.get")
def onbridge_get(app, args: dict) -> dict:
    return _onbridge_view(app, node(app, str(args["sid"])))


@op("onbridge.save_pool")
def onbridge_save_pool(app, args: dict) -> dict:
    """[Сохранить] of the On-Bridge window: the bridge first (or auto) and the bridges left out of the pool."""
    inst = node(app, str(args["sid"]))
    view = _onbridge_view(app, inst)
    sids = [b["sid"] for b in view["bridges"]]
    exclude = [str(s) for s in args.get("exclude") or [] if str(s) in sids]
    pref = str(args.get("pref") or "")
    if sids and len(set(exclude)) >= len(sids):
        raise WebError("Отметьте хотя бы один мост", "bad_args")
    if pref and (pref not in sids or pref in exclude):
        raise WebError("первым можно выбрать только мост из пула", "bad_args")
    if app._onbridge_set_pool(inst, pref, exclude) is None:
        raise WebError("не сохранено (см. лог)", "refused")
    return _onbridge_view(app, inst)


@op("onbridge.source")
def onbridge_source(app, args: dict) -> dict:
    inst = node(app, str(args["sid"]))
    why = app._onbridge_source(inst, str(args.get("source") or "group"), [str(s) for s in args.get("set_ids") or []])
    if why:
        raise WebError(scrub(why), "refused")
    return _onbridge_view(app, inst)


@op("onbridge.drop")
def onbridge_drop(app, args: dict) -> dict:
    inst = node(app, str(args["sid"]))
    why = app._onbridge_drop_current(inst)
    if why:
        raise WebError(scrub(why), "refused")
    return _onbridge_view(app, inst)


@op("onbridge.migrate_plan")
def onbridge_migrate_plan(app, args: dict) -> dict:
    plan = app._onbridge_plan()
    names = {i.cfg.get("sid", ""): i.get_display_name() for i in app.instances}
    return {"plan": [dict(p, pref_name=names.get(p.get("pref", ""), p.get("pref", ""))) for p in plan]}


@op("onbridge.migrate", danger=True)
def onbridge_migrate(app, args: dict) -> dict:
    """[Перенести (n)]: backup of instances.json + settings.json, then the move (gui._onbridge_migrate)."""
    res = app._onbridge_migrate()
    if not res.get("ok", True):
        raise WebError(scrub(res.get("error") or "перенос не выполнен"))
    return {k: res.get(k) for k in ("plan", "backup", "done", "skip", "errors")}
