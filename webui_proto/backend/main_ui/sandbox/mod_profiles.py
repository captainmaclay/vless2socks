"""Sandbox of the web section of mod "profiles" (#/mods/profiles): demo SystemProfiles in memory with the same op
names / reply shapes as mods/profiles/web_api.py (WEB <json> of the mod control port 10198, live).

Not an @sb_op module on purpose: the ops are the mod's, not the host's (host_web has no "mod_profiles.*" ops, the
parity test pairs host ops with sandbox ops). main_ui/mod_profiles.py calls call(state, op, args) directly; the
state lives in the SandboxHost state under "mod_profiles" (seeded lazily, dropped by /api/main/sandbox/reset).
Nothing is started (CLI / GUI / Chrome / agy only recorded in "launched"), no file, no WSL, no network; demo
emails are @example.com, prompts are short demo texts.
"""

from __future__ import annotations

import copy
import importlib.util
import ipaddress
import itertools
import time
from pathlib import Path
from typing import Any

from main_ui.ctx import HostError

KEY = "mod_profiles"
REORDERABLE = ("wslcli", "cli", "gui")
KINDS = ("cli", "gui", "wslcli", "chrome", "agy")
ENV_COMPONENTS = ("claude_win", "claude_gui_wsl", "claude_cli_wsl", "agy", "chrome")
ENV_LABELS = {
    "claude_win": "Claude-Win",
    "claude_gui_wsl": "Claude-Gui-wsl",
    "claude_cli_wsl": "Claude-Cli-wsl",
    "agy": "agy",
    "chrome": "Chrome",
}
PLACEHOLDER = "<<ВЫБЕРИТЕ SystemProxy кнопкой \"Выбрать прокси\">>"
TAILS_LOG = r"C:\vless2socks\logs\profile_tails.log"

# nodes of the mod's NODE_LIST view besides the shared demo nodes (free / pinned System_Proxy for the picker)
EXTRA_NODES = [
    {"sid": "Proxy-21", "port": 1101, "name": "FI SystemProxy", "running": True, "healthy": True, "system_proxy": True,
     "ip": "198.51.100.21", "country": "Finland", "ip_confirmed": True, "ip_at": 1763100000, "order": 21,
     "proto": "vless", "on_bridge": True, "bridge": {"summary": "мост Proxy-3 · IP 198.51.100.3 · 14.11.26 10:00",
                                                       "confirmed": True}},
    {"sid": "Proxy-22", "port": 1102, "name": "SE SystemProxy", "running": False, "healthy": False,
     "system_proxy": True, "ip": "", "country": "", "order": 22, "proto": "vless"},
    {"sid": "Proxy-23", "port": 1103, "name": "PL SystemProxy", "running": True, "healthy": True, "system_proxy": True,
     "ip": "198.51.100.23", "country": "Poland", "order": 23, "proto": "vless"},
    {"sid": "Proxy-24", "port": 1104, "name": "CZ OpenVPN", "running": True, "healthy": False, "system_proxy": True,
     "ip": "198.51.100.24", "country": "Czechia", "order": 24, "proto": "openvpn"},
    {"sid": "Proxy-25", "port": 1105, "name": "LV SystemProxy", "running": False, "healthy": False,
     "system_proxy": True, "ip": "", "country": "", "order": 25, "proto": "vless"},
]


def _p(pid, logical, name, port, sid, email, inst, agy=False, manual_ip="", pos=None):
    return {"id": pid, "logical": logical, "name": name, "pinned_port": port, "pinned_sid": sid, "email": email,
            "email_manual": "", "manual_ip": manual_ip, "agy": agy, "dnd_pos": pos,
            "_installed": dict(zip(("cli", "gui", "wslcli"), inst))}


def seed() -> dict:
    return {
        "profiles": [
            _p(1, 1, "Основной", 1081, "Proxy-1", "alpha@example.com", (True, True, True), agy=True),
            _p(2, 2, "", 1101, "Proxy-21", "beta@example.com", (True, False, True)),
            _p(3, 3, "Тест", None, "", "", (False, False, False), manual_ip="192.0.2.7"),
            _p(4, 4, "", 1102, "Proxy-22", "", (False, True, False)),
        ],
        "retired": [{"id": 7, "state": "stuck", "tails": [
            {"kind": "cli_profile", "path": r"C:\Users\demo\.claude-7", "note": "файл занят"}]}],
        "running": {"4": ["claude-desktop (WSL, Profile-4)"]},
        "settings": {"sort_default": False, "profiles_console_buttons": list(REORDERABLE),
                     "vendor_desktop_shortcuts": True},
        "launched": [], "jobs": {}, "log": ["2026-11-14 10:00 Profile-7: остались хвосты (1)"],
        "next_id": 5,
    }


def _st(root: dict) -> dict:
    if KEY not in root:
        root[KEY] = seed()
    return root[KEY]


def _nodes(root: dict) -> list:
    shared = [{k: v for k, v in n.items() if not k.startswith("_")} for n in root.get("nodes") or []]
    return shared + copy.deepcopy(EXTRA_NODES)


def _by_port(nodes: list, port) -> dict | None:
    if port is None:
        return None
    return next((n for n in nodes if int(n.get("port") or 0) == int(port)), None)


def _get(st: dict, pid) -> dict:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        raise HostError("плохие аргументы: id", "bad_args") from None
    for p in st["profiles"]:
        if p["id"] == pid:
            return p
    raise HostError("Этого SystemProfile больше нет.", "no_profile")


def _sid(p: dict) -> str:
    return f"Profile-{p['id']}"


def _title(p: dict) -> str:
    return f"{{{p['logical']}}} · {p.get('name') or _sid(p)}"


def _node_name(n: dict) -> str:
    return str(n.get("name") or n.get("sid") or f":{n.get('port')}")


def _current(p: dict, node: dict | None) -> str:
    if p.get("pinned_port") is None:
        return ""
    ip = (node or {}).get("ip") or ""
    sid = (node or {}).get("sid") or p.get("pinned_sid") or ""
    name = _node_name(node) if node else "нет прокси на порту"
    return (f"{sid} " if sid else "") + f"\"{name}\" (порт {p['pinned_port']}" + (f", IP {ip})" if ip else ")")


def _target(n: dict) -> str:
    extra = "".join(f", {x}" for x in (f"IP {n['ip']}" if n.get("ip") else "", n.get("country") or "") if x)
    return (f"{n['sid']} " if n.get("sid") else "") + f"\"{_node_name(n)}\" (порт {n['port']}{extra})"


def _row(p: dict, nodes: list) -> dict:
    node = _by_port(nodes, p.get("pinned_port"))
    n = node or {}
    if node is None:
        dot = "down"
    elif n.get("running") and n.get("healthy"):
        dot = "up"
    elif n.get("running"):
        dot = "unhealthy"
    else:
        dot = "down"
    bridge_node = bool(n.get("bridge_node")) or n.get("bridge") is True
    ovpn = n.get("proto") == "openvpn" and not n.get("on_bridge")
    b = n.get("bridge") if isinstance(n.get("bridge"), dict) else {}
    inst = p["_installed"]
    return {
        "id": p["id"], "logical": p["logical"], "sid": _sid(p), "user_name": p.get("name") or "",
        "name": p.get("name") or _sid(p), "email": p.get("email_manual") or p.get("email") or "",
        "email_detected": p.get("email") or "", "email_manual": p.get("email_manual") or "",
        "manual_ip": p.get("manual_ip") or "", "port": p.get("pinned_port"),
        "node_sid": n.get("sid") or p.get("pinned_sid") or "", "node": n.get("name") or "", "node_found": node is not None,
        "ip": n.get("ip") or n.get("ip_shown") or p.get("manual_ip") or "", "country": n.get("country") or "",
        "dot": dot, "ip_confirmed": bool(n.get("ip_confirmed")),
        "ip_at": time.strftime("%d.%m.%y %H:%M", time.localtime(n["ip_at"])) if isinstance(n.get("ip_at"), (int, float)) and n.get("ip_at") else "",
        "running": bool(n.get("running")), "on_bridge": bool(n.get("on_bridge")),
        "bridge": ({"summary": str(b.get("summary") or "IP моста не проверен"), "confirmed": bool(b.get("confirmed"))}
                   if n.get("on_bridge") else None),
        "dnd_pos": p.get("dnd_pos"),
        "installed": {"cli": inst["cli"], "gui": inst["gui"], "wslcli": inst["wslcli"],
                      "chrome": p.get("pinned_port") is not None},
        "agy": bool(p.get("agy")),
        "menu": {"bridge_node": bridge_node, "shows_bridge": bool(n.get("on_bridge")) and not bridge_node,
                 "on_bridge_disabled": node is None or bridge_node or not n.get("sid") or ovpn,
                 "on_bridge_why": "недоступен для OpenVPN (свой процесс OpenVPN не умеет ехать по мосту цепочки)" if ovpn else ""},
    }


def _sort_key(p: dict, default: bool) -> tuple:
    pos = p.get("dnd_pos")
    if default or pos is None:
        return (float(p["logical"]), float(p["logical"]), p["id"])
    return (float(pos), float(p["logical"]), p["id"])


def _free(st: dict, nodes: list) -> list:
    pinned = {p["pinned_port"] for p in st["profiles"] if p.get("pinned_port") is not None}
    free = [n for n in nodes if n.get("system_proxy") and int(n["port"]) not in pinned]
    return sorted(free, key=lambda n: (not n.get("running"), float(n.get("order") or 0), int(n["port"])))


def _pin(st: dict, nodes: list, pid, port) -> dict:
    p = _get(st, pid)
    if p.get("pinned_port") is not None:
        raise HostError(f"already_pinned\n\n{p['pinned_port']}", "already_pinned")
    node = _by_port(nodes, port)
    if node is None:
        raise HostError(f"нет узла на порту :{port}", "no_node")
    if not node.get("system_proxy"):
        raise HostError(f"узел :{port} без флага System_Proxy", "not_system_proxy")
    if any(q.get("pinned_port") == int(port) for q in st["profiles"]):
        raise HostError(f"узел :{port} уже закреплён за другим профилем", "node_taken")
    p["pinned_port"], p["pinned_sid"] = int(port), node.get("sid") or ""
    return p


def _job(st: dict, kind: str, title: str, lines: list, ok: bool, result: list) -> dict:
    jid = f"j{len(st['jobs']) + 1}"
    job = {"id": jid, "kind": kind, "title": title, "done": True, "ok": ok, "result": result, "lines": lines}
    st["jobs"][jid] = job
    return job


def _brief(job: dict) -> dict:
    return {k: job[k] for k in ("id", "kind", "title", "done", "ok", "result")}


def _ids(args: dict) -> list:
    try:
        return [int(x) for x in args.get("ids") or []]
    except (TypeError, ValueError):
        raise HostError("плохие аргументы: ids", "bad_args") from None


def call(root: dict, op: str, args: dict) -> dict:   # noqa: C901 - one table of the mod's ops
    st = _st(root)
    nodes = _nodes(root)
    s = st["settings"]
    if op == "state":
        default = bool(s["sort_default"])
        rows = [_row(p, nodes) for p in sorted(st["profiles"], key=lambda p: _sort_key(p, default))]
        return {"rows": rows, "live": True, "error": "", "sort_default": default,
                "buttons": list(s["profiles_console_buttons"]), "desktop_shortcuts": bool(s["vendor_desktop_shortcuts"]),
                "retired": [{"id": r["id"], "state": r["state"], "n": len(r["tails"])} for r in st["retired"]],
                "jobs": [_brief(j) for j in st["jobs"].values() if not j["done"]]}
    if op == "service_names":
        p = _get(st, args.get("id"))
        node = _by_port(nodes, p.get("pinned_port"))
        lines = [{"label": "Служебное название (неизменное)", "value": _sid(p)},
                 {"label": "Название (ваше, изменяемое)", "value": p.get("name") or "-"}]
        if node:
            lines.append({"label": "Закреплённый узел", "value": f"{node['sid']} ({_node_name(node)} :{p['pinned_port']})"})
        return {"lines": lines, "hint": "Клик по строке - копировать. Связи - по служебному названию."}
    if op == "candidates":
        out = [{"sid": n["sid"], "name": _node_name(n), "port": int(n["port"]), "running": bool(n.get("running")),
                "ip": n.get("ip") or "", "country": n.get("country") or "", "target": _target(n)} for n in _free(st, nodes)]
        return {"nodes": out, "hint": ("Свободные SystemProxy (флаг System_Proxy, не закреплены ни за каким SystemProfile). "
                                       "Выбрать можно только запущенный.") if out else
                "Свободных SystemProxy нет: поставьте флаг System_Proxy у прокси (он не должен быть закреплён за другим SystemProfile)."}
    if op == "rename":
        p = _get(st, args.get("id"))
        p["name"] = str(args.get("name") or "").strip()
        return {"profile": {"id": p["id"], "name": p["name"]}}
    if op == "logical":
        p = _get(st, args.get("id"))
        try:
            n = int(str(args.get("value")).strip())
            if n < 1:
                raise ValueError
        except ValueError:
            raise HostError("Номер - целое число от 1.", "bad_args") from None
        changes = {}
        if n != p["logical"]:
            for q in st["profiles"]:
                if q is not p and q["logical"] == n:
                    changes[str(q["id"])] = [n, p["logical"]]
                    q["logical"] = p["logical"]
            changes[str(p["id"])] = [p["logical"], n]
            p["logical"] = n
        return {"changes": changes}
    if op == "email":
        p = _get(st, args.get("id"))
        text = str(args.get("text") or "").strip()
        p["email_manual"] = "" if text == p.get("email") else text
        return {}
    if op == "manual_ip":
        p = _get(st, args.get("id"))
        text = str(args.get("text") or "").strip()
        if text:
            try:
                text = str(ipaddress.ip_address(text))
            except ValueError:
                raise HostError("Это не IP-адрес.", "bad_args") from None
        p["manual_ip"] = text
        return {}
    if op == "agy":
        p = _get(st, args.get("id"))
        p["agy"] = bool(args.get("on"))
        return {"agy": p["agy"]}
    if op == "order":
        ids = _ids(args)
        for i, pid in enumerate(ids):
            _get(st, pid)["dnd_pos"] = float(i)
        s["sort_default"] = False
        return {"ids": ids, "sort_default": False}
    if op == "sort_default":
        s["sort_default"] = bool(args.get("on"))
        return {"sort_default": s["sort_default"]}
    if op == "buttons":
        order = [k for k in dict.fromkeys(args.get("order") or []) if k in REORDERABLE]
        order += [k for k in REORDERABLE if k not in order]
        s["profiles_console_buttons"] = order
        return {"buttons": order}
    if op == "desktop_shortcuts":
        s["vendor_desktop_shortcuts"] = bool(args.get("on"))
        return {"desktop_shortcuts": s["vendor_desktop_shortcuts"]}
    if op == "create":
        used = {p["id"] for p in st["profiles"]} | {r["id"] for r in st["retired"]}
        pid = next(i for i in itertools.count(1) if i not in used)
        logical = max((p["logical"] for p in st["profiles"]), default=0) + 1
        p = _p(pid, logical, "", None, "", "", (False, False, False))
        st["profiles"].append(p)
        if args.get("port") not in (None, ""):
            try:
                _pin(st, nodes, pid, int(args["port"]))
            except HostError:
                st["profiles"].remove(p)
                raise
        return {"profile": {"id": p["id"], "logical": p["logical"], "port": p.get("pinned_port")}}
    if op == "pin":
        p = _pin(st, nodes, args.get("id"), int(args.get("port")))
        return {"profile": {"id": p["id"], "port": p["pinned_port"]}}
    if op == "unpin_check":
        p = _get(st, args.get("id"))
        if p.get("pinned_port") is None:
            raise HostError(f"Profile-{p['id']} не закреплён", "not_pinned")
        running = list(st["running"].get(str(p["id"]), []))
        text = (f"Profile-{p['id']}: его CLI / GUI запущены. Закройте их и повторите открепление." if running else
                f"Открепить Profile-{p['id']} от :{p['pinned_port']}?\n\nCLI и GUI этого профиля не запустятся, пока "
                f"агент не закрепит новый SystemProxy (кнопка SystemProxy).")
        return {"running": running, "port": p["pinned_port"], "text": text}
    if op == "unpin":
        p = _get(st, args.get("id"))
        running = st["running"].get(str(p["id"]), [])
        if running:
            raise HostError(f"Profile-{p['id']}: его CLI / GUI запущены. Закройте их и повторите открепление.\n\n"
                            + "\n".join(running), "running")
        old, p["pinned_port"], p["pinned_sid"] = p.get("pinned_port"), None, ""
        return {"old_port": old}
    if op == "check_ip":
        p = _get(st, args.get("id"))
        if p.get("pinned_port") is None:
            raise HostError("профиль не закреплён за узлом", "not_pinned")
        return {"port": p["pinned_port"]}
    if op == "on_bridge":
        sid = str(args.get("sid") or "")
        for n in EXTRA_NODES + (root.get("nodes") or []):
            if n.get("sid") == sid:
                return {"sid": sid, "on": bool(args.get("on"))}
        raise HostError(f"On-Bridge {sid}: no such node", "refused")
    if op == "launch":
        kind = str(args.get("kind") or "")
        if kind not in KINDS:
            raise HostError(f"неизвестная кнопка {kind}", "bad_args")
        p = _get(st, args.get("id"))
        if kind in ("chrome", "agy") and p.get("pinned_port") is None:
            raise HostError(f"Profile-{p['id']} не закреплён ни за каким SystemProxy", "not_pinned")
        if kind == "agy" and not p.get("agy"):
            raise HostError("agy не добавлен на карточку", "bad_args")
        if kind in REORDERABLE and not p["_installed"][kind]:
            word = {"cli": "CLI", "gui": "GUI", "wslcli": "WSL_CLI"}[kind]
            raise HostError(f"Ярлык {p['logical']}_{word} не найден (Рабочий стол, C:\\MyFiles\\Proxy\\ink, proxys\\ink)",
                            "no_shortcut")
        st["launched"].append({"id": p["id"], "kind": kind})
        names = {"cli": f"{p['logical']}_CLI", "gui": f"{p['logical']}_GUI", "wslcli": f"{p['logical']}_WSL_CLI",
                 "chrome": f"Chrome Profile-{p['id']}", "agy": "agy"}
        return {"started": names[kind]}
    if op == "repin":
        p = _get(st, args.get("id"))
        cur = _current(p, _by_port(nodes, p.get("pinned_port")))
        target = ""
        if args.get("port") not in (None, ""):
            n = _by_port(nodes, args["port"])
            if n is None:
                raise HostError(f"нет узла на порту :{args['port']}", "not_found")
            target = _target(n)
        now = str(args.get("now") or "14.11.2026 12:00")
        prompt = (f"Песочница: промпт смены SystemProxy ({now})\n\nПрофиль: {_sid(p)} {{{p['logical']}}} "
                  f"\"{p.get('name') or _sid(p)}\"\nСейчас закреплён: {cur or 'не закреплён'}\n"
                  f"Новый SystemProxy: {target or PLACEHOLDER}\n\nАгент: покажи план и спроси перед любым изменением.\n")
        install = (f"Песочница: промпт установки набора CLI / GUI / WSL CLI для {_sid(p)} на порт {p['pinned_port']}.\n"
                   if p.get("pinned_port") is not None else "")
        return {"title": f"Смена SystemProxy - {_title(p)}", "now": now, "current": cur or "не закреплён",
                "email": p.get("email_manual") or p.get("email") or "Не авторизован",
                "manual_ip": p.get("manual_ip") or "IP не задан", "target": target, "prompt": prompt,
                "placeholder": PLACEHOLDER,
                "install_head": (f"Установка набора (CLI / GUI / WSL CLI на порт {p['pinned_port']}) - промпт для агента:"
                                 if p.get("pinned_port") is not None else "Установка набора (CLI / GUI / WSL CLI):"),
                "install_prompt": install,
                "install_text": install or ("Сначала закрепите SystemProxy: набор ставится только для SystemProfile с "
                                            "закреплённым узлом (на порт этого узла)."),
                "warning": (f"Это окно ничего не меняет. Оба промпта запускайте в Claude Code ДРУГОГО профиля (не "
                            f"Profile-{p['id']}): агент покажет план и спросит вас перед любым изменением.")}
    if op == "install_prompt":
        p = _get(st, args.get("id"))
        raw_c = args.get("components")
        if not isinstance(raw_c, (list, tuple)) or not raw_c:
            raise HostError("Выберите хотя бы один компонент для установки.", "bad_args")
        norm = [str(x).strip().lower() for x in raw_c if str(x).strip()]
        bad = [x for x in norm if x not in ENV_LABELS]
        if bad:
            raise HostError(f"Некорректные компоненты: {', '.join(bad)}", "bad_args")
        selected = [c for c in ENV_COMPONENTS if c in norm]
        if not selected:
            raise HostError("Выберите хотя бы один компонент для установки.", "bad_args")
        cur = _current(p, _by_port(nodes, p.get("pinned_port")))
        target = ""
        target_port = None
        if args.get("port") not in (None, ""):
            n = _by_port(nodes, args["port"])
            if n is None:
                raise HostError(f"нет узла на порту :{args['port']}", "not_found")
            target = _target(n)
            target_port = int(n["port"])
        now = str(args.get("now") or "14.11.2026 12:00")
        labels = [ENV_LABELS[c] for c in selected]
        pinned = p.get("pinned_port") is not None
        eff_port = p.get("pinned_port") if pinned else target_port
        port_s = str(eff_port) if eff_port is not None else "<PORT>"
        proxy_line = (
            f"Закреплённый SystemProxy: {cur}" if pinned
            else f"Новый SystemProxy: {target or PLACEHOLDER}"
        )
        steps = "\n".join(f"- {ENV_LABELS[c]} (порт {port_s})" for c in selected)
        prompt = (
            f"Песочница: промпт установки окружения ({', '.join(labels)}) ({now})\n\n"
            f"Профиль: {_sid(p)} {{{p['logical']}}} \"{p.get('name') or _sid(p)}\"\n"
            f"{proxy_line}\n\n"
            f"Выбранные компоненты:\n{steps}\n\n"
            f"Агент: проверь узел, покажи план и жди \"да\" перед любым изменением.\n"
        )
        return {
            "title": f"Установка окружения - {_title(p)}",
            "now": now,
            "current": cur or "не закреплён",
            "email": p.get("email_manual") or p.get("email") or "Не авторизован",
            "manual_ip": p.get("manual_ip") or "IP не задан",
            "pinned": pinned,
            "port": eff_port,
            "target": target,
            "components": selected,
            "labels": labels,
            "ready": pinned or bool(target),
            "placeholder": PLACEHOLDER,
            "prompt": prompt,
            "warning": (f"Это окно ничего не меняет. Промпт запускайте в Claude Code ДРУГОГО профиля "
                        f"(не Profile-{p['id']}): агент покажет план и спросит вас перед любым изменением."),
        }
    if op == "delete_prompt":
        ids = _ids(args)
        if not ids:
            raise HostError("Отметьте галочками профили, которые нужно удалить.", "bad_args")
        ps = [_get(st, i) for i in ids]
        lines = "\n".join(f"- {_sid(p)} {{{p['logical']}}}: SystemProxy {_current(p, _by_port(nodes, p.get('pinned_port'))) or 'не закреплён'}"
                          for p in ps)
        many = len(ids) > 1
        return {"ids": ids, "prompt": f"Песочница: промпт удаления профилей\n\n{lines}\n\nАгент: опись -> план -> \"да\" -> SP_UNPIN / SP_DELETE.\n",
                "head": f"🗑 Удалить {len(ids)} профиля(ей) со всеми наборами" if many else f"🗑 Удалить Profile-{ids[0]} со всеми наборами"}
    if op == "tails":
        lines = [f"Profile-{r['id']}: {'остались хвосты' if r['state'] == 'stuck' else r['state']}, хвостов: {len(r['tails'])}"
                 for r in st["retired"]]
        return {"lines": lines, "none": "Заблокированных номеров нет: все хвосты очищены.", "log": "\n".join(st["log"]),
                "log_path": TAILS_LOG, "prompt": "Песочница: промпт безопасной очистки хвостов\n"
                + "\n".join(f"- Profile-{r['id']}: {r['state']}" for r in st["retired"]) + "\n"}
    if op == "tails_recheck":
        st["log"].append(f"{time.strftime('%Y-%m-%d %H:%M')} повторная проверка (песочница)")
        return {"ids": [r["id"] for r in st["retired"]]}
    if op == "wsl_gui_confirm":
        ids = _ids(args)
        if not ids:
            return {"ok_to_run": False, "text": "Отметьте галочками SystemProfile с установленным WSL GUI (на карточках профилей)."}
        with_gui = [_get(st, i) for i in ids if _get(st, i)["_installed"]["gui"]]
        if not with_gui:
            return {"ok_to_run": False, "text": "У выбранных профилей нет установленного WSL GUI - обновлять нечего."}
        return {"ok_to_run": True, "text": "Обновить Claude Desktop (WSL GUI) до последней версии для: "
                + ", ".join(f"{{{p['logical']}}} {p.get('name') or _sid(p)}" for p in with_gui) + "?\n\n"
                "Пакет claude-desktop один на весь дистрибутив WSL - он скачивается через SOCKS-порт профиля."}
    if op == "wsl_gui_update":
        ids = _ids(args)
        with_gui = [p for p in (_get(st, i) for i in ids) if p["_installed"]["gui"]]
        if not with_gui:
            raise HostError("У выбранных профилей нет установленного WSL GUI - обновлять нечего.", "bad_args")
        job = _job(st, "wsl_gui", "⬆ Обновить GUI_WSL версию",
                   ["── Ubuntu-24.04: " + ", ".join(_sid(p) for p in with_gui), "apt: песочница - ничего не скачивается"],
                   True, ["Ubuntu-24.04: Claude Desktop 1.0 - уже последняя версия (песочница)"])
        return {"job": _brief(job)}
    if op == "wsl_restart":
        job = _job(st, "wsl_restart", "WSL-Restart", [], True, ["WSL перезапущен (песочница)"])
        return {"job": _brief(job)}
    if op == "job":
        job = st["jobs"].get(str(args.get("id") or ""))
        if job is None:
            raise HostError("нет такой задачи", "not_found")
        return {"job": {**_brief(job), "lines": list(job["lines"])}}
    if op in ("backup_export", "SP_BACKUP_EXPORT"):
        pb = _load_profiles_backup()
        store_view = {
            "version": 1,
            "next_id": st["next_id"],
            "profiles": [{k: v for k, v in p.items() if not k.startswith("_")} for p in st["profiles"]],
            "retired": copy.deepcopy(st["retired"]),
        }
        try:
            res = pb.export_profiles_data(
                store_view,
                password=str(args.get("password") or ""),
                source_app="vless2socks",
            )
        except pb.ProfilesBackupError as e:
            raise HostError(str(e), e.code) from None
        return res
    if op in ("backup_import", "SP_BACKUP_IMPORT"):
        pb = _load_profiles_backup()
        existing_view = {
            "version": 1,
            "next_id": st["next_id"],
            "profiles": [{k: v for k, v in p.items() if not k.startswith("_")} for p in st["profiles"]],
            "retired": copy.deepcopy(st["retired"]),
        }
        inst_by_id = {int(p["id"]): dict(p.get("_installed") or {"cli": False, "gui": False, "wslcli": False})
                      for p in st["profiles"]}
        try:
            new_store, res = pb.import_profiles_data(
                existing_view,
                str(args.get("data_b64") or ""),
                password=str(args.get("password") or ""),
                mode=str(args.get("mode") or "merge"),
                nodes=nodes,
            )
        except pb.ProfilesBackupError as e:
            raise HostError(str(e), e.code) from None
        st["profiles"] = [
            {**p, "_installed": inst_by_id.get(int(p["id"]), {"cli": False, "gui": False, "wslcli": False})}
            for p in new_store["profiles"]
        ]
        st["retired"] = list(new_store.get("retired") or [])
        st["next_id"] = int(new_store.get("next_id") or 1)
        return res
    raise HostError(f"нет операции {op}", "unknown_op")


def _load_profiles_backup():
    project_root = Path(__file__).resolve().parents[4]
    mod_path = project_root / "mods" / "profiles" / "profiles_backup.py"
    spec = importlib.util.spec_from_file_location("_v2s_sb_profiles_backup", mod_path)
    if spec is None or spec.loader is None:
        raise HostError("profiles_backup.py не найден", "mod_missing")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
