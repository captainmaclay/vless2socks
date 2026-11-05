"""Overview cards of mod "profiles" for the host (MODS_CONTRACT.md Stage 3 - MOD_CARDS, MODS_STAGE4_PLAN.md 4).

Pure: no tkinter, no gui / mod_cards imports. build_cards() turns the store's profiles ({"profiles", "error"},
the shape of GET_SYSTEM_PROFILES) into the contract JSON of the SystemProfile section; the content is the same
as gui.py `_sp_card_model` had (the profile part only: the host fills the node part - dot, node line, geo,
globe, bridge - from node_port).

Stage 4: every profile action is a mod action ({"kind": "mod", "id": ...}) that comes back to this mod as
ACTION on its control port (profiles_console.py -> dialogs.py); only node.* / view.section stay host commands.
Section: topology {"label": "Vendor C"}, reorder_action (drag order), bulk_actions (⬆ GUI_WSL, 🗑).

Host libraries used (MODS_STAGE4_PLAN.md 5.0): service_names (shown name only), ordering + settings_manager
(the ⇅ default sort), proxy_groups (section id / icon / name) and i18n (texts in ru / en, via texts.py).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import ordering
import proxy_groups
import service_names
import settings_manager
import system_profiles
import texts

API = 2
MOD_ID = "profiles"
NODE_LABEL = "SystemProxy"
LANGS = texts.LANGS
TOPOLOGY_LABEL = "Vendor C"
tr = texts.tr


def settings_language(get=None) -> str:
    """The app's language (settings.json "language", as i18n.load_language_preference)."""
    return texts.settings_language(get or settings_manager.get_setting)


def host(cmd: str, *args: Any) -> dict:
    return {"kind": "host", "cmd": cmd, "args": list(args)}


def mod(action_id: str, *args: Any) -> dict:
    """A mod action: comes back as ACTION {"card", "id", "args"} on the mod's control port."""
    return {"kind": "mod", "id": action_id, "args": list(args)}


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
         "action": None, "edit": {"value": email, "action": mod("set_email", pid), "validate": None}},
        {"text": f" 📍 {manual_ip or tr('sp_manual_ip_none', lang)} ", "color": "text" if manual_ip else "muted",
         "action": None, "edit": {"value": manual_ip, "action": mod("set_manual_ip", pid), "validate": "ip"}},
    ]
    have = installed(p)
    for kind, label in (("wslcli", "WSL-CLI"), ("cli", "CLI"), ("gui", "GUI")):
        ok = bool(have.get(kind))
        badges.append({"text": f" {label} ✓ " if ok else f" {label} – ", "color": "green" if ok else "muted",
                       "action": mod("open_component", pid, kind) if ok else None, "edit": None})
    buttons = [
        {"text": "…", "short": None, "name": "sp_sid", "enabled": True, "style": "control",
         "action": mod("service_names", pid)},
        {"text": tr("btn_chrome", lang), "short": "◎", "name": "sp_chrome", "enabled": port is not None,
         "style": "control", "action": mod("chrome", pid)},
        {"text": tr("sp_btn_node", lang), "short": None, "name": "sp_node", "enabled": True, "style": "control",
         "action": mod("repin", pid)},
    ]
    return {
        "key": str(pid),
        "order_text": f"{{{p['logical']}}}",
        "order_action": mod("logical", pid),
        "name": service_names.shown_name(p.get("name") or "", system_profiles.profile_sid(p)),
        "rename_action": mod("rename", pid),
        "node_port": int(port) if port is not None else None,
        "node_label": NODE_LABEL,
        # gui: "not pinned" without a pin, "no proxy on port :N" when pinned to a port with no node
        "no_node_text": tr("sp_not_pinned", lang) if port is None else f"{tr('sp_node_missing', lang)} :{port}",
        "badges": badges,
        "buttons": buttons,
        "select": str(pid),
        "context_action": mod("context_menu", pid),        # host appends x_root, y_root
    }


def build_cards(data: dict, lang: str, rev: int, *, sort_default: Optional[bool] = None,
                installed: Callable[[dict], dict] = _installed) -> dict:
    """The MOD_CARDS JSON (as a dict) from {"profiles", "error"} (store snapshot / GET_SYSTEM_PROFILES shape).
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
                       "style": "accent", "action": mod("create")},
            "hint": hint,
            "hint_always": bool(error),      # a store error shows in the common list too, an empty section does not
            "cards": [card_of(p, lang, installed) for p in shown],
            # the host counts the running healthy nodes of these cards in its topology (G9)
            "topology": {"label": TOPOLOGY_LABEL},
            # drop inside the section: the host appends [keys in the new order]
            "reorder_action": mod("reorder"),
            # selection bar while >= 1 card is checked: the host appends [checked keys in display order]
            "bulk_actions": [
                {"text": tr("bulk_wsl_gui", lang), "short": None, "name": "sp_bulk_wsl_gui", "enabled": True,
                 "style": "control", "action": mod("bulk_update_wsl_gui"), "min_selected": 1},
                {"text": tr("bulk_delete", lang), "short": None, "name": "sp_bulk_delete", "enabled": True,
                 "style": "control", "action": mod("bulk_delete"), "min_selected": 2},
            ],
        },
    }
