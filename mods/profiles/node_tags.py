"""Node tags of mod "profiles" for the host (MODS_STAGE4_PLAN.md 5.0 MOD_NODE_TAGS, 5.B step 4).

Pure: no tkinter, no host gui imports. build_tags() turns the store's profiles into the MOD_NODE_TAGS JSON: per
pinned port its SystemProfile line (label on the proxy tab and the card's ports line), badges, the "…" link,
the route lock (`protected`), keep_fresh and the node menu items; plus the `default` entry of SystemProxy nodes
no profile is pinned to. Texts as gui.py had them before stage 4 (_sp_title / _sp_node_line / _card_model).

Safety rules (5.E 1): the push always says "complete": true; it is built only from a store that loaded fine -
a store error means NO tags push at all (the host keeps the last complete set, tags never expire).
"""

from __future__ import annotations

from typing import Any, Optional

import proxy_groups
import service_names
import system_profiles as sp
from texts import tr

API = 2
MOD_ID = "profiles"
LANGS = ("ru", "en")


def title_of(p: dict) -> str:
    """'SystemProfile {L} · <shown name>' (gui _sp_title)."""
    name = service_names.shown_name(p.get("name") or "", sp.profile_sid(p))
    return f"SystemProfile {{{p.get('logical') or p['id']}}} · {name}"


def host(cmd: str, *args: Any) -> dict:
    return {"kind": "host", "cmd": cmd, "args": list(args)}


def mod(action_id: str, *args: Any) -> dict:
    return {"kind": "mod", "id": action_id, "args": list(args)}


def entry_of(p: dict, lang: str) -> dict:
    """Tags of the node a profile is pinned to."""
    title = title_of(p)
    email = sp.shown_email(p)
    shown = email or tr("sp_not_signed_in", lang)
    color = "peach" if email else "muted"
    return {
        "label": f"{title}: {shown}",
        "label_color": color,
        "badges": [{"text": f" 🧩 {title} ", "color": "yellow"}, {"text": f" 👤 {shown} ", "color": color}],
        "links": [[tr("sid_profile", lang), sp.profile_sid(p)]],
        "protected": tr("sp_err_node_locked", lang, title=title),
        "keep_fresh": True,
        "menu": [
            {"text": tr("sp_ctx_open_profile", lang, title=title),
             "action": host("view.section", proxy_groups.PROFILE_CATEGORY_ID)},
            {"text": tr("sp_ctx_unpin", lang), "action": mod("unpin", int(p["id"]))},
        ],
    }


def default_entry(lang: str) -> dict:
    """SystemProxy nodes no profile is pinned to."""
    text = f"SystemProxy · {tr('sp_not_pinned', lang)}"
    return {
        "when": "system_proxy",
        "label": text, "label_color": "muted",
        "badges": [{"text": f" 🧩 {text} ", "color": "muted"}],
        "menu": [{"text": tr("tag_attach", lang), "action": mod("node_menu")}],
    }


def build_tags(data: dict, lang: str, rev: int, nodes: Optional[list] = None) -> dict:
    """The MOD_NODE_TAGS JSON (as a dict) from {"profiles": [...]} (a store snapshot or a GET_SYSTEM_PROFILES
    shaped reply). Raises ValueError when the data carries a store error: tags are never built from it.
    nodes (NODE_LIST) is not needed: a pin protects its port whether or not a node listens there."""
    if (data or {}).get("error"):
        raise ValueError(f"store error: {data['error']}")
    lang = lang if lang in LANGS else "en"
    out: dict = {}
    for p in (data or {}).get("profiles") or []:
        if not isinstance(p, dict) or "id" not in p or p.get("pinned_port") is None:
            continue
        try:
            port = int(p["pinned_port"])
        except (TypeError, ValueError):
            continue
        out[str(port)] = entry_of(p, lang)
    return {"api": API, "mod": MOD_ID, "rev": int(rev), "complete": True,
            "nodes": out, "default": default_entry(lang)}
