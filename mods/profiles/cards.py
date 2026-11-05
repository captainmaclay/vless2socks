"""Overview cards of mod "profiles" for the host (MODS_CONTRACT.md, Stage 3 - MOD_CARDS).

Pure: no tkinter, no gui / mod_cards imports. build_cards() turns the GET_SYSTEM_PROFILES reply into the
contract JSON of the SystemProfile section; the content is the same as gui.py `_sp_rows` / `_sp_card_model`
(the profile part only: the host fills the node part - dot, node line, geo, globe, bridge - from node_port).

Host modules are used for now (stage 4 moves them): system_profiles (display order, installed CLI / GUI /
WSL-CLI, shown email), service_names (shown name), ordering + settings_manager (the ⇅ default sort),
proxy_groups (section id / icon / name) and i18n (texts in ru / en).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import i18n
import ordering
import proxy_groups
import service_names
import settings_manager
import system_profiles

API = 1
MOD_ID = "profiles"
NODE_LABEL = "SystemProxy"
LANGS = ("ru", "en")


def tr(key: str, lang: str, **kwargs: Any) -> str:
    """i18n text of key in lang (not the process-wide language), en when the key is missing in lang."""
    val = i18n.TRANSLATIONS.get(lang, {}).get(key)
    if val is None:
        val = i18n.TRANSLATIONS["en"].get(key, key)
    if kwargs:
        try:
            return val.format(**kwargs)
        except (KeyError, IndexError, ValueError):
            return val
    return val


def settings_language(get=None) -> str:
    """The app's language (settings.json "language", as i18n.load_language_preference)."""
    lang = (get or settings_manager.get_setting)("language", "en")
    return lang if lang in LANGS else "en"


def host(cmd: str, *args: Any) -> dict:
    return {"kind": "host", "cmd": cmd, "args": list(args)}


def _installed(p: dict) -> dict:
    cli, gui = system_profiles.installed(p)
    return {"cli": cli, "gui": gui, "wslcli": system_profiles.installed_wslcli(p)}


def card_of(p: dict, lang: str, installed: Callable[[dict], dict] = _installed) -> dict:
    """One card (gui.py _sp_card_model, profile part)."""
    pid = int(p["id"])
    port = p.get("pinned_port")
    email = system_profiles.shown_email(p)
    manual_ip = p.get("manual_ip", "") or ""
    badges = [
        {"text": f" 👤 {email or tr('sp_not_signed_in', lang)} ", "color": "peach" if email else "muted",
         "action": None, "edit": {"value": email, "action": host("sp.set_email", pid)}},
        {"text": f" 📍 {manual_ip or tr('sp_manual_ip_none', lang)} ", "color": "text" if manual_ip else "muted",
         "action": None, "edit": {"value": manual_ip, "action": host("sp.set_manual_ip", pid)}},
    ]
    have = installed(p)
    for kind, label in (("wslcli", "WSL-CLI"), ("cli", "CLI"), ("gui", "GUI")):
        ok = bool(have.get(kind))
        badges.append({"text": f" {label} ✓ " if ok else f" {label} – ", "color": "green" if ok else "muted",
                       "action": host("sp.open_component", pid, kind) if ok else None, "edit": None})
    buttons = [
        {"text": "…", "short": None, "name": "sp_sid", "enabled": True, "style": "control",
         "action": host("sp.service_names", pid)},
        {"text": tr("btn_chrome", lang), "short": "◎", "name": "sp_chrome", "enabled": port is not None,
         "style": "control", "action": host("sp.chrome", pid)},
        {"text": tr("sp_btn_node", lang), "short": None, "name": "sp_node", "enabled": True, "style": "control",
         "action": host("sp.repin", pid)},
    ]
    return {
        "key": str(pid),
        "order_text": f"{{{p['logical']}}}",
        "order_action": host("sp.logical", pid),
        "name": service_names.shown_name(p.get("name") or "", service_names.profile_sid(p)),
        "rename_action": host("sp.rename", pid),
        "node_port": int(port) if port is not None else None,
        "node_label": NODE_LABEL,
        # gui: "not pinned" without a pin, "no proxy on port :N" when pinned to a port with no node
        "no_node_text": tr("sp_not_pinned", lang) if port is None else f"{tr('sp_node_missing', lang)} :{port}",
        "badges": badges,
        "buttons": buttons,
        "select": str(pid),
        "context_action": host("sp.context_menu", pid),
    }


def build_cards(data: dict, lang: str, rev: int, *, sort_default: Optional[bool] = None,
                installed: Callable[[dict], dict] = _installed) -> dict:
    """The MOD_CARDS JSON (as a dict) from a GET_SYSTEM_PROFILES reply {"ok", "profiles", "error"}.
    sort_default: the ⇅ toggle (None: read settings.json "sort_default", as gui._sort_default)."""
    lang = lang if lang in LANGS else "en"
    if sort_default is None:
        sort_default = ordering.is_default(settings_manager.get_setting)
    # display_ordered needs "logical" (the reply always has it); copies: the caller's data stays as it is
    profiles = [{**p, "logical": p.get("logical") or p["id"]}
                for p in (data or {}).get("profiles") or [] if isinstance(p, dict) and "id" in p]
    shown = system_profiles.display_ordered({"profiles": profiles}, bool(sort_default))
    error = (data or {}).get("error") or ""
    if error:
        hint = tr("sp_store_error", lang, error=error)
    elif not shown:
        hint = tr("sp_empty_hint", lang)
    else:
        hint = None
    cat = proxy_groups.system_category(proxy_groups.PROFILE_CATEGORY_ID)
    return {
        "api": API, "mod": MOD_ID, "rev": int(rev), "lang": lang,
        "section": {
            "key": proxy_groups.PROFILE_CATEGORY_ID,
            "icon": cat["icon"], "name": cat["name"], "count_text": f"({len(shown)})",
            "button": {"text": tr("sp_btn_create", lang), "short": None, "name": "sp_create", "enabled": True,
                       "style": "accent", "action": host("sp.create")},
            "hint": hint,
            "cards": [card_of(p, lang, installed) for p in shown],
        },
    }
