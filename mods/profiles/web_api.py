"""WEB <json> of the profiles mod control port (10198): the main window's web section #/mods/profiles
(webui_proto backend main_ui/mod_profiles.py) - everything the Пульт профилей window and its dialogs do, as data.

    WEB {"op": "state", "args": {}}   ->   {"ok": true, ...}  |  {"ok": false, "error": "...", "code": "..."}

One JSON line in, one out (on the control connection's own thread, never the Tk thread). Data changes go through
store.Store (load -> change -> save -> notify: the Tk console and the Overview cards follow); nodes come from the
host's NODE_LIST (host_api); settings (sort_default, button order, Desktop shortcuts) are written by this process
the same way the Tk console writes them. Windows of Tk that only build a prompt (repin, install, delete, tails)
become data: the web shows the prompt and copies it itself. Long work (WSL restart, GUI_WSL update) runs as a job
in a thread: "job" polls its log.

No tkinter here; every side effect is injectable (tests/test_profiles_web_api.py never touches files, ports, WSL).
"""

from __future__ import annotations

import ipaddress
import json
import threading
import time
import uuid
from typing import Any, Callable, Optional

import host_api
import profile_delete
import profile_tails
import system_profiles as sp
import wsl_gui_update

SORT_DEFAULT_KEY = "sort_default"
BUTTONS_ORDER_KEY = "profiles_console_buttons"
REORDERABLE = ("wslcli", "cli", "gui")
KINDS = ("cli", "gui", "wslcli", "chrome", "agy")
JOBS_MAX = 20
LINES_MAX = 2000


class WebError(Exception):
    def __init__(self, text: str, code: str = ""):
        super().__init__(text)
        self.text, self.code = text, code


def _ru(key: str, **kw: Any) -> str:
    try:
        import texts
        return texts.tr(key, "ru", **kw)
    except Exception:                                    # pragma: no cover - host i18n always there
        return key


def error_text(err: Exception) -> str:
    """Russian text of a refused store operation (dialogs.error_text, always ru: the web section is Russian)."""
    code = getattr(err, "code", "")
    detail = getattr(err, "detail", "")
    if code == "readonly":
        return _ru("sp_err_readonly", error=detail)
    if code == "host_down":
        return f"{host_api.HOST_NAME} не запущен - список узлов недоступен"
    if code == "running":
        procs = getattr(err, "processes", []) or []
        return _ru("sp_err_running", id=detail) + ("\n\n" + "\n".join(procs[:12]) if procs else "")
    text = _ru(f"sp_err_{code}", id=detail, port=detail, error=detail) if code else str(err)
    if not code or text == f"sp_err_{code}":
        text = str(err)
    return f"{text}\n\n{detail}" if detail and detail not in text else text


def normalize_order(order) -> list:
    out = []
    for k in order if isinstance(order, (list, tuple)) else ():
        if k in REORDERABLE and k not in out:
            out.append(k)
    return out + [k for k in REORDERABLE if k not in out]


def ip_date(ts) -> str:
    try:
        return time.strftime("%d.%m.%y %H:%M", time.localtime(float(ts))) if ts else ""
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _node_name(node: dict) -> str:
    return str(node.get("name") or node.get("sid") or f":{host_api.node_port(node)}")


def _is_bridge_node(node: Optional[dict]) -> bool:
    return bool(node) and (node.get("bridge_node") is True or node.get("bridge") is True)


def _bridge_part(node: Optional[dict]) -> Optional[dict]:
    for key in ("bridge_view", "bridge_info", "bridge"):
        v = (node or {}).get(key)
        if isinstance(v, dict):
            return v
    return None


def current_text(profile: dict, node: Optional[dict]) -> str:
    if profile.get("pinned_port") is None:
        return ""
    ip = (node or {}).get("ip", "") or ""
    sid = (node or {}).get("sid") or profile.get("pinned_sid") or ""
    name = _node_name(node) if node is not None else _ru("sp_node_missing")
    return (f"{sid} " if sid else "") + f"\"{name}\" (порт {profile['pinned_port']}" + (f", IP {ip})" if ip else ")")


def target_text(node: dict) -> str:
    sid = node.get("sid") or ""
    ip, country = node.get("ip", "") or "", node.get("country", "") or ""
    parts = [f"IP {ip}" if ip else "", country if country not in ("", "Unknown") else ""]
    extra = "".join(f", {x}" for x in parts if x)
    return (f"{sid} " if sid else "") + f"\"{_node_name(node)}\" (порт {host_api.node_port(node)}{extra})"


def free_nodes(nodes: Optional[list], data: dict) -> list:
    """System_Proxy nodes not pinned to any profile; running first (dialogs.repin_candidates)."""
    pinned = {p.get("pinned_port") for p in data.get("profiles") or [] if p.get("pinned_port") is not None}
    free = [n for n in nodes or [] if sp.is_system_proxy(n) and host_api.node_port(n) not in pinned]
    return sorted(free, key=lambda n: (not n.get("running"), float(n.get("order") or 0), host_api.node_port(n) or 0))


def _title(p: dict) -> str:
    return f"{{{p['logical']}}} · {p.get('name') or sp.profile_sid(p)}"


class WebApi:
    def __init__(self, store, host, *, get_setting: Optional[Callable] = None, set_setting: Optional[Callable] = None,
                 launch: Optional[Callable[[dict, str], str]] = None, refresh_host: Optional[Callable[[], Any]] = None,
                 on_change: Optional[Callable[[], Any]] = None, spawn: Optional[Callable] = None,
                 wsl_restart: Optional[Callable[[], tuple]] = None,
                 wsl_update: Optional[Callable[..., Any]] = None, now: Optional[Callable[[], str]] = None) -> None:
        self.store = store
        self.host = host
        if get_setting is None or set_setting is None:
            import settings_manager
            get_setting = get_setting or settings_manager.get_setting
            set_setting = set_setting or settings_manager.set_setting
        self.get = get_setting
        self.set = set_setting
        self.launch = launch or default_launch
        self.refresh_host = refresh_host or (lambda: host.refresh())
        self.on_change = on_change or (lambda: None)
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="profiles-web-job").start())
        self.wsl_restart = wsl_restart or default_wsl_restart(host)
        self.wsl_update = wsl_update or wsl_gui_update.update
        self.now = now or (lambda: time.strftime("%d.%m.%Y %H:%M"))
        self.jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    # ── transport ──
    def handle(self, line: str) -> str:
        try:
            req = json.loads(line or "{}")
            if not isinstance(req, dict):
                raise ValueError
        except ValueError:
            return _dump({"ok": False, "error": "плохой JSON", "code": "bad_args"})
        try:
            res = self.call(str(req.get("op") or ""), req.get("args") if isinstance(req.get("args"), dict) else {})
        except WebError as e:
            return _dump({"ok": False, "error": e.text, "code": e.code})
        except (sp.SystemProfileError, OSError) as e:
            code = getattr(e, "code", "") or "refused"
            return _dump({"ok": False, "error": error_text(e), "code": code})
        except (KeyError, IndexError, TypeError, ValueError) as e:
            return _dump({"ok": False, "error": f"плохие аргументы: {e}", "code": "bad_args"})
        out = {"ok": True}
        out.update(res or {})
        return _dump(out)

    def call(self, op: str, args: dict) -> dict:
        if op == "SP_BACKUP_EXPORT":
            op = "backup_export"
        elif op == "SP_BACKUP_IMPORT":
            op = "backup_import"
        fn = getattr(self, "op_" + op, None) if op.replace("_", "").isalnum() else None
        if fn is None:
            raise WebError(f"нет операции {op}", "unknown_op")
        return fn(args)

    # ── helpers ──
    def _data(self) -> dict:
        data, err = self.store.read()
        if err:
            raise sp.SystemProfileError("readonly", err)
        return data

    def _profile(self, data: dict, pid) -> dict:
        try:
            return sp.get(data, int(pid))
        except sp.SystemProfileError:
            raise WebError(_ru("sp_err_no_profile"), "not_found") from None

    def _nodes(self) -> Optional[list]:
        try:
            return self.host.node_list()
        except Exception:
            return None

    def _notify_host(self) -> None:
        self.spawn(lambda: _quiet(self.refresh_host))

    def row(self, p: dict, nodes: Optional[list]) -> dict:
        live = nodes is not None
        node = host_api.by_port(nodes, p.get("pinned_port")) if live else None
        cli, gui = sp.installed(p)
        if node is None:
            dot = "down" if (p.get("pinned_port") is None or live) else "unknown"
        elif node.get("running") and node.get("healthy"):
            dot = "up"
        elif node.get("running"):
            dot = "unhealthy"
        else:
            dot = "down"
        n = node or {}
        bridge = None
        if n.get("on_bridge"):
            b = _bridge_part(node) or {}
            bridge = {"summary": str(b.get("summary") or ("IP моста не проверен" if b.get("via") else "")),
                      "confirmed": bool(b.get("confirmed"))}
        sid = sp.profile_sid(p)
        ovpn = n.get("proto") == "openvpn" and not n.get("on_bridge")
        return {
            "id": int(p["id"]), "logical": int(p.get("logical") or p["id"]), "sid": sid,
            "user_name": (p.get("name") or "").strip(), "name": (p.get("name") or "").strip() or sid,
            "email": sp.shown_email(p), "email_detected": (p.get("email") or "").strip(),
            "email_manual": (p.get("email_manual") or "").strip(), "manual_ip": p.get("manual_ip") or "",
            "port": p.get("pinned_port"), "node_sid": n.get("sid", "") or p.get("pinned_sid", "") or "",
            "node": n.get("name", "") or "", "node_found": node is not None,
            "ip": n.get("ip", "") or n.get("ip_shown", "") or p.get("manual_ip", "") or "",
            "country": n.get("country", "") or "", "dot": dot, "ip_confirmed": bool(n.get("ip_confirmed")),
            "ip_at": ip_date(n.get("ip_at")), "running": bool(n.get("running")),
            "on_bridge": bool(n.get("on_bridge")), "bridge": bridge, "dnd_pos": p.get("dnd_pos"),
            "installed": {"cli": bool(cli), "gui": bool(gui), "wslcli": bool(sp.installed_wslcli(p)),
                          "chrome": p.get("pinned_port") is not None},
            "agy": bool(sp.agy_enabled(p)),
            "menu": {"bridge_node": _is_bridge_node(node), "shows_bridge": bool(n.get("on_bridge")) and not _is_bridge_node(node),
                     "on_bridge_disabled": node is None or _is_bridge_node(node) or not n.get("sid") or ovpn,
                     "on_bridge_why": _ru("onbridge_openvpn") if ovpn else ""},
        }

    # ── read ──
    def op_state(self, args: dict) -> dict:
        data, err = self.store.read()
        nodes = self._nodes() if not err else None
        default = bool(self.get(SORT_DEFAULT_KEY, False))
        from ordering import sort_key
        profiles = sorted(sp.ordered(data), key=lambda p: sort_key(p.get("dnd_pos"), int(p.get("logical") or p["id"]),
                                                                   default, int(p["id"])))
        busy = self.store.tails_busy()
        return {
            "rows": [self.row(p, nodes) for p in profiles], "live": nodes is not None, "error": err or "",
            "sort_default": default, "buttons": normalize_order(self.get(BUTTONS_ORDER_KEY, list(REORDERABLE))),
            "desktop_shortcuts": bool(self.get(sp.DESKTOP_SHORTCUTS_KEY, True)),
            "retired": [{"id": int(r["id"]), "state": "checking" if int(r["id"]) in busy else r.get("state", "stuck"),
                         "n": len(r.get("tails") or [])} for r in data.get("retired") or []],
            "jobs": [self._job_brief(j) for j in self.jobs.values() if not j["done"]],
        }

    def op_service_names(self, args: dict) -> dict:
        data = self._data()
        p = self._profile(data, args["id"])
        node = host_api.by_port(self._nodes(), p.get("pinned_port"))
        lines = [{"label": _ru("sid_service"), "value": sp.profile_sid(p)},
                 {"label": _ru("sid_user_name"), "value": p.get("name") or "-"}]
        if node is not None:
            lines.append({"label": _ru("sid_pinned_node"),
                          "value": f"{node.get('sid') or '?'} ({_node_name(node)} :{p['pinned_port']})"})
        elif p.get("pinned_sid"):
            lines.append({"label": _ru("sid_pinned_node"), "value": f"{p['pinned_sid']} (:{p.get('pinned_port')})"})
        return {"lines": lines, "hint": _ru("sid_hint")}

    def op_candidates(self, args: dict) -> dict:
        nodes = self._nodes()
        if nodes is None:
            raise WebError(f"{host_api.HOST_NAME} не запущен - список узлов недоступен", "host_down")
        out = []
        for n in free_nodes(nodes, self._data()):
            out.append({"sid": n.get("sid") or "", "name": _node_name(n), "port": host_api.node_port(n),
                        "running": bool(n.get("running")), "ip": n.get("ip") or "",
                        "country": "" if (n.get("country") or "") in ("", "Unknown") else n.get("country"),
                        "target": target_text(n)})
        return {"nodes": out, "hint": _ru("sp_pick_hint") if out else _ru("sp_pick_empty")}

    # ── edits ──
    def op_rename(self, args: dict) -> dict:
        p = self.store.set_name(int(args["id"]), str(args.get("name") or "").strip())
        return {"profile": {"id": p["id"], "name": p.get("name", "")}}

    def op_logical(self, args: dict) -> dict:
        try:
            changes = self.store.set_logical(int(args["id"]), args.get("value"))
        except sp.SystemProfileError as e:
            if e.code == "bad_logical":
                raise WebError(_ru("sp_err_bad_logical"), "bad_args") from None
            raise
        return {"changes": {str(k): list(v) for k, v in (changes or {}).items()}}

    def op_email(self, args: dict) -> dict:
        self.store.set_email_manual(int(args["id"]), str(args.get("text") or ""))
        return {}

    def op_manual_ip(self, args: dict) -> dict:
        text = str(args.get("text") or "").strip()
        if text:
            try:
                ipaddress.ip_address(text)
            except ValueError:
                raise WebError(_ru("sp_err_bad_ip"), "bad_args") from None
        self.store.set_manual_ip(int(args["id"]), text)
        return {}

    def op_agy(self, args: dict) -> dict:
        p = self.store.set_agy(int(args["id"]), bool(args.get("on")))
        return {"agy": bool(p.get("agy"))}

    def op_order(self, args: dict) -> dict:
        ids = [int(i) for i in args["ids"]]
        self.store.set_positions(ids)
        turned_off = False
        if bool(self.get(SORT_DEFAULT_KEY, False)):
            self.set(SORT_DEFAULT_KEY, False)
            turned_off = True
        self._notify_host()
        _quiet(self.on_change)
        return {"ids": ids, "sort_default": False if turned_off else bool(self.get(SORT_DEFAULT_KEY, False))}

    def op_sort_default(self, args: dict) -> dict:
        on = bool(args.get("on"))
        self.set(SORT_DEFAULT_KEY, on)
        self._notify_host()
        _quiet(self.on_change)
        return {"sort_default": on}

    def op_buttons(self, args: dict) -> dict:
        order = normalize_order(args.get("order"))
        self.set(BUTTONS_ORDER_KEY, list(order))
        _quiet(self.on_change)
        return {"buttons": order}

    def op_desktop_shortcuts(self, args: dict) -> dict:
        on = bool(args.get("on"))
        self.set(sp.DESKTOP_SHORTCUTS_KEY, on)
        return {"desktop_shortcuts": on}

    def op_create(self, args: dict) -> dict:
        p = self.store.create()
        port = args.get("port")
        if port not in (None, ""):
            p = self.store.pin(int(p["id"]), int(port))
        return {"profile": {"id": p["id"], "logical": p["logical"], "port": p.get("pinned_port")}}

    def op_pin(self, args: dict) -> dict:
        p = self.store.pin(int(args["id"]), int(args["port"]))
        return {"profile": {"id": p["id"], "port": p.get("pinned_port")}}

    def op_unpin_check(self, args: dict) -> dict:
        pid = int(args["id"])
        p = self._profile(self._data(), pid)
        if p.get("pinned_port") is None:
            raise WebError("Profile-%d не закреплён" % pid, "not_pinned")
        running = list(self.store.running(pid))
        return {"running": running[:12], "port": p["pinned_port"],
                "text": (_ru("sp_err_running", id=pid) if running else _ru("sp_unpin_confirm", id=pid, port=p["pinned_port"]))}

    def op_unpin(self, args: dict) -> dict:
        old = self.store.unpin(int(args["id"]), check=True)
        return {"old_port": old}

    # ── nodes (by the host) ──
    def op_check_ip(self, args: dict) -> dict:
        pid = int(args["id"])
        p = self._profile(self._data(), pid)
        port = p.get("pinned_port")
        if port is None:
            raise WebError("профиль не закреплён за узлом", "not_pinned")
        err = host_api.error_of(self.host.node_check_ip(int(port), bool(args.get("bridge"))),
                                f"{host_api.HOST_NAME} не запущен")
        if err:
            raise WebError(f"Check IP :{port}: {err}", "refused")
        return {"port": int(port)}

    def op_on_bridge(self, args: dict) -> dict:
        sid, on = str(args["sid"]), bool(args.get("on"))
        err = host_api.error_of(self.host.node_set_on_bridge(sid, on), f"{host_api.HOST_NAME} не запущен")
        if err:
            raise WebError(f"On-Bridge {sid}: {err}", "refused")
        return {"sid": sid, "on": on}

    # ── launch (CLI / GUI / WSL-CLI / Chrome / agy) ──
    def op_launch(self, args: dict) -> dict:
        kind = str(args.get("kind") or "")
        if kind not in KINDS:
            raise WebError(f"неизвестная кнопка {kind}", "bad_args")
        p = self._profile(self._data(), args["id"])
        if kind in ("chrome", "agy") and p.get("pinned_port") is None:
            raise WebError(f"Profile-{p['id']} не закреплён ни за каким SystemProxy", "not_pinned")
        if kind == "agy" and not sp.agy_enabled(p):
            raise WebError("agy не добавлен на карточку", "bad_args")
        return {"started": self.launch(p, kind) or kind}

    # ── prompts (windows of Tk that change nothing themselves) ──
    def op_repin(self, args: dict) -> dict:
        pid = int(args["id"])
        p = self._profile(self._data(), pid)
        nodes = self._nodes()
        cur = current_text(p, host_api.by_port(nodes, p.get("pinned_port")))
        target = ""
        if args.get("port") not in (None, ""):
            n = host_api.by_port(nodes, args["port"])
            if n is None:
                raise WebError(f"нет узла на порту :{args['port']}", "not_found")
            target = target_text(n)
        now = str(args.get("now") or self.now())
        values = sp.repin_values(p, cur, target, now=now)
        prompt = sp.render_repin_prompt(values)
        install = ""
        if p.get("pinned_port") is not None:
            try:
                install = sp.render_install_prompt(sp.install_values(p, cur, now=now))
            except (OSError, sp.SystemProfileError):
                install = ""
        return {
            "title": _ru("sp_repin_title", title=_title(p)), "now": now,
            "current": cur or _ru("sp_not_pinned"), "email": sp.shown_email(p) or _ru("sp_not_signed_in"),
            "manual_ip": p.get("manual_ip") or _ru("sp_manual_ip_none"), "target": target,
            "prompt": prompt, "placeholder": sp.TARGET_PLACEHOLDER,
            "install_head": (_ru("sp_install_head", port=p["pinned_port"]) if p.get("pinned_port") is not None
                             else _ru("sp_install_head_none")),
            "install_prompt": install, "install_text": install or _ru("sp_install_unpinned"),
            "warning": _ru("sp_repin_warning", id=pid),
        }

    def op_install_prompt(self, args: dict) -> dict:
        pid = int(args["id"])
        p = self._profile(self._data(), pid)
        raw_components = args.get("components")
        if not isinstance(raw_components, (list, tuple)):
            raise WebError("Выберите хотя бы один компонент для установки.", "bad_args")
        try:
            selected = sp.normalize_env_components(raw_components)
        except sp.SystemProfileError as e:
            raise WebError(f"Некорректные компоненты: {e.detail}", "bad_args") from None
        nodes = self._nodes()
        cur = current_text(p, host_api.by_port(nodes, p.get("pinned_port")))
        target = ""
        target_port: Optional[int] = None
        if args.get("port") not in (None, ""):
            n = host_api.by_port(nodes, args["port"])
            if n is None:
                raise WebError(f"нет узла на порту :{args['port']}", "not_found")
            target = target_text(n)
            target_port = host_api.node_port(n)
        now = str(args.get("now") or self.now())
        values = sp.env_install_values(
            p, cur, selected, target=target, target_port=target_port, now=now, host_name=host_api.HOST_NAME,
        )
        prompt = sp.render_env_install_prompt(values)
        pinned = p.get("pinned_port") is not None
        return {
            "title": f"Установка окружения - {_title(p)}",
            "now": now,
            "current": cur or _ru("sp_not_pinned"),
            "email": sp.shown_email(p) or _ru("sp_not_signed_in"),
            "manual_ip": p.get("manual_ip") or _ru("sp_manual_ip_none"),
            "pinned": pinned,
            "port": p.get("pinned_port") if pinned else target_port,
            "target": target,
            "components": selected,
            "labels": [sp.ENV_COMPONENT_LABELS[c] for c in selected],
            "ready": pinned or bool(target),
            "placeholder": sp.TARGET_PLACEHOLDER,
            "prompt": prompt,
            "warning": (f"Это окно ничего не меняет. Промпт запускайте в Claude Code ДРУГОГО профиля "
                        f"(не Profile-{pid}): агент покажет план и спросит вас перед любым изменением."),
        }

    def op_delete_prompt(self, args: dict) -> dict:
        pids = [int(x) for x in args.get("ids") or []]
        if not pids:
            raise WebError("Отметьте галочками профили, которые нужно удалить.", "bad_args")
        data = self._data()
        nodes = self._nodes()
        try:
            prompt = profile_delete.render_prompt(
                pids, data, lambda p: current_text(p, host_api.by_port(nodes, p.get("pinned_port"))), now=self.now())
        except sp.SystemProfileError as e:
            raise WebError(f"Промпт не собран: {error_text(e)}", getattr(e, "code", "") or "refused") from None
        many = len(pids) > 1
        return {"ids": pids, "prompt": prompt,
                "head": (f"🗑 Удалить {len(pids)} профиля(ей) со всеми наборами" if many
                         else f"🗑 Удалить Profile-{pids[0]} со всеми наборами")}

    def op_tails(self, args: dict) -> dict:
        data, _ = self.store.read()
        retired = list(data.get("retired") or [])
        busy = self.store.tails_busy()
        lines = []
        for r in retired:
            state = (_ru("tails_state_checking") if int(r["id"]) in busy
                     else _ru(f"tails_state_{r.get('state', 'stuck')}"))
            lines.append(_ru("tails_line", id=r["id"], state=state, n=len(r.get("tails") or [])))
        return {"lines": lines, "none": _ru("tails_none"), "log": profile_tails.read_log() or "",
                "log_path": str(profile_tails.TAILS_LOG), "prompt": profile_tails.cleanup_prompt(retired)}

    def op_tails_recheck(self, args: dict) -> dict:
        ids = self.store.tails_recheck_all()
        return {"ids": ids}

    # ── portable profiles backup (.v2sprof, SP_BACKUP_EXPORT / SP_BACKUP_IMPORT) ──
    def op_backup_export(self, args: dict) -> dict:
        import profiles_backup

        try:
            res = self.store.backup_export(
                password=str(args.get("password") or ""),
                source_app=args.get("source_app") or None,
            )
        except profiles_backup.ProfilesBackupError as e:
            raise WebError(str(e), e.code) from None
        res.pop("ok", None)
        return res

    def op_backup_import(self, args: dict) -> dict:
        import profiles_backup

        try:
            res = self.store.backup_import(
                data_b64=str(args.get("data_b64") or ""),
                password=str(args.get("password") or ""),
                mode=str(args.get("mode") or "merge"),
            )
        except profiles_backup.ProfilesBackupError as e:
            raise WebError(str(e), e.code) from None
        self._notify_host()
        _quiet(self.on_change)
        res.pop("ok", None)
        return res

    # ── jobs: GUI_WSL update, WSL restart ──
    def op_wsl_gui_confirm(self, args: dict) -> dict:
        pids = [int(x) for x in args.get("ids") or []]
        if not pids:
            return {"ok_to_run": False, "text": _ru("update_wsl_gui_none")}
        text, ok = wsl_gui_update.confirm_text(pids, self._data())
        return {"ok_to_run": bool(ok), "text": text}

    def op_wsl_gui_update(self, args: dict) -> dict:
        pids = [int(x) for x in args.get("ids") or []]
        _, ok = wsl_gui_update.confirm_text(pids, self._data()) if pids else ("", False)
        if not ok:
            raise WebError("У выбранных профилей нет установленного WSL GUI - обновлять нечего.", "bad_args")
        job = self._new_job("wsl_gui", f"⬆ {wsl_gui_update.TITLE}")

        def work():
            try:
                res = self.wsl_update(pids, lambda line: self._job_line(job, line))
                ok_, lines = bool(res.ok), list(res.lines)
            except Exception as e:                       # never leave the job hanging
                ok_, lines = False, [f"Ошибка: {e}"]
            self._job_done(job, ok_, lines)
            _quiet(self.store.notify)
        self.spawn(work)
        return {"job": self._job_brief(job)}

    def op_wsl_restart(self, args: dict) -> dict:
        busy = [j for j in self.jobs.values() if j["kind"] == "wsl_restart" and not j["done"]]
        if busy:
            return {"job": self._job_brief(busy[0])}
        job = self._new_job("wsl_restart", "WSL-Restart")

        def work():
            try:
                ok_, msg = self.wsl_restart()
            except Exception as e:
                ok_, msg = False, f"WSL не перезапущен: {e}"
            self._job_done(job, bool(ok_), [str(msg)])
        self.spawn(work)
        return {"job": self._job_brief(job)}

    def op_job(self, args: dict) -> dict:
        job = self.jobs.get(str(args.get("id") or ""))
        if job is None:
            raise WebError("нет такой задачи", "not_found")
        return {"job": {**self._job_brief(job), "lines": list(job["lines"])}}

    def _new_job(self, kind: str, title: str) -> dict:
        job = {"id": uuid.uuid4().hex[:12], "kind": kind, "title": title, "lines": [], "done": False, "ok": None,
               "result": [], "started": time.time()}
        with self._lock:
            self.jobs[job["id"]] = job
            for k in sorted(self.jobs, key=lambda k: self.jobs[k]["started"])[:-JOBS_MAX]:
                if self.jobs[k]["done"]:
                    del self.jobs[k]
        return job

    def _job_line(self, job: dict, line: str) -> None:
        with self._lock:
            job["lines"].append(str(line))
            del job["lines"][:-LINES_MAX]

    def _job_done(self, job: dict, ok: bool, lines: list) -> None:
        with self._lock:
            job["done"], job["ok"], job["result"] = True, ok, [str(x) for x in lines]

    @staticmethod
    def _job_brief(job: dict) -> dict:
        return {k: job[k] for k in ("id", "kind", "title", "done", "ok", "result")}


# ── defaults of the real mod process ──
def default_launch(p: dict, kind: str) -> str:
    """The same as a click on the Tk card (profiles_console.run): shortcut / Chrome in a thread / agy console."""
    import profiles_console as pc
    if kind == "agy":
        pc.open_agy(int(p["id"]))
        return "agy"
    if kind == "chrome":
        pid = int(p["id"])

        def work():
            import chrome_launch
            try:
                pc.open_chrome(pid)
            except Exception as e:
                if "проверка IP" not in str(e):
                    chrome_launch.toast_failure(f"Chrome Profile-{pid}", str(e))
        threading.Thread(target=work, daemon=True, name="profiles-web-chrome").start()
        return f"Chrome Profile-{pid}"
    try:
        return pc.open_component({"id": int(p["id"]), "logical": int(p.get("logical") or p["id"])}, kind)
    except FileNotFoundError as e:
        raise WebError(str(e), "no_shortcut") from None


def default_wsl_restart(host) -> Callable[[], tuple]:
    def run():
        import profiles_console as pc
        return pc.restart_wsl_any(host)
    return run


def _quiet(fn) -> None:
    try:
        fn()
    except Exception:
        pass


def _dump(d: dict) -> str:
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"), default=str)


def handle(console, line: str) -> str:
    """profiles_console.control_reply "WEB <json>": one WebApi per console (its jobs live there)."""
    api = getattr(console, "_web_api", None)
    if api is None:
        api = WebApi(console.store, console.host, on_change=getattr(console, "refresh_once", None))
        console._web_api = api
    return api.handle(line)
