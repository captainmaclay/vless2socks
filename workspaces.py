"""WorkSpace: a named selection of proxy groups and single proxies (SYSTEM_PROFILE_SPEC.md 17).

A WorkSpace does not own anything: a group or a proxy sent to WorkSpace{N} stays where it was
(its groups, other WorkSpaces). It is a setup for the Watcher (watch only what matters) and a
view of the Overview (the proxies of the WorkSpace, split by their logical groups).

Storage (both travel with .hbak backups):
- settings.json -> "workspaces": [{"id", "number", "name", "groups": [group ids]}]
- a proxy's own config (instances.json) -> "workspaces": [workspace ids] for single proxies.

A proxy is in WorkSpace W when W is in its "workspaces" or one of its groups is in W["groups"].
"""

from __future__ import annotations

import uuid
from typing import Any, Iterable, Optional, Sequence

import proxy_groups
import settings_manager

SETTINGS_KEY = "workspaces"
CFG_KEY = "workspaces"
#: WorkSpaces this proxy was taken out of although one of its groups is in them
EXCLUDE_KEY = "workspaces_excluded"
VIEW_PREFIX = "ws:"


def load() -> list[dict]:
    raw = settings_manager.get_setting(SETTINGS_KEY, []) or []
    out = []
    for w in raw if isinstance(raw, list) else []:
        if isinstance(w, dict) and w.get("id") and isinstance(w.get("number"), int):
            out.append({"id": str(w["id"]), "number": int(w["number"]),
                        "name": str(w.get("name") or f"WorkSpace{w['number']}"),
                        "groups": [str(g) for g in w.get("groups", []) if g]})
    return sorted(out, key=lambda w: w["number"])


def save(items: Sequence[dict]) -> None:
    settings_manager.set_setting(SETTINGS_KEY, [
        {"id": w["id"], "number": w["number"], "name": w["name"], "groups": list(w.get("groups", []))}
        for w in items])


def get(ws_id: Optional[str]) -> Optional[dict]:
    return next((w for w in load() if w["id"] == ws_id), None)


def create() -> dict:
    """WorkSpace{N+1} (numbers are never reused while a higher one exists)."""
    items = load()
    number = max((w["number"] for w in items), default=0) + 1
    ws = {"id": f"ws_{uuid.uuid4().hex[:10]}", "number": number, "name": f"WorkSpace{number}", "groups": []}
    items.append(ws)
    save(items)
    return ws


def rename(ws_id: str, name: str) -> Optional[dict]:
    name = " ".join(str(name or "").split())
    items = load()
    for w in items:
        if w["id"] == ws_id:
            w["name"] = name or f"WorkSpace{w['number']}"
            save(items)
            return w
    return None


def delete(ws_id: str) -> bool:
    items = load()
    kept = [w for w in items if w["id"] != ws_id]
    if len(kept) == len(items):
        return False
    save(kept)
    return True


def set_group(ws_id: str, group_id: str, member: bool) -> bool:
    items = load()
    for w in items:
        if w["id"] == ws_id:
            groups = [g for g in w["groups"] if g != group_id]
            if member:
                groups.append(group_id)
            changed = groups != w["groups"]
            w["groups"] = groups
            if changed:
                save(items)
            return changed
    return False


def drop_group(group_id: str) -> None:
    """A deleted group leaves every WorkSpace."""
    items = load()
    if any(group_id in w["groups"] for w in items):
        for w in items:
            w["groups"] = [g for g in w["groups"] if g != group_id]
        save(items)


# ── single proxies (their own config) ──
def ids_of(cfg: dict[str, Any]) -> list[str]:
    raw = cfg.get(CFG_KEY, [])
    return [str(x) for x in raw] if isinstance(raw, list) else []


def excluded_of(cfg: dict[str, Any]) -> list[str]:
    raw = cfg.get(EXCLUDE_KEY, [])
    return [str(x) for x in raw] if isinstance(raw, list) else []


def _set_list(cfg: dict[str, Any], key: str, ids: list) -> None:
    if ids:
        cfg[key] = ids
    else:
        cfg.pop(key, None)


def set_proxy(cfg: dict[str, Any], ws_id: str, member: bool) -> bool:
    """Send the proxy to the WorkSpace by itself (also lifts an exclusion) / take that away."""
    before = (ids_of(cfg), excluded_of(cfg))
    ids = [x for x in ids_of(cfg) if x != ws_id]
    if member:
        ids.append(ws_id)
        _set_list(cfg, EXCLUDE_KEY, [x for x in excluded_of(cfg) if x != ws_id])
    _set_list(cfg, CFG_KEY, ids)
    return (ids_of(cfg), excluded_of(cfg)) != before


def remove_proxy(ws: dict, cfg: dict[str, Any]) -> bool:
    """Take the proxy out of the WorkSpace whichever way it got in: its own reference goes, and when one
    of its groups is in the WorkSpace it is excluded (the group stays). The proxy itself is untouched."""
    changed = set_proxy(cfg, ws["id"], False)
    if any(g in ws["groups"] for g in proxy_groups.group_ids_of(cfg)) and ws["id"] not in excluded_of(cfg):
        _set_list(cfg, EXCLUDE_KEY, excluded_of(cfg) + [ws["id"]])
        changed = True
    return changed


def contains(ws: dict, cfg: dict[str, Any]) -> bool:
    """Is the proxy (its config) in the WorkSpace: sent by itself or through one of its groups (unless it
    was taken out of this WorkSpace - EXCLUDE_KEY)."""
    if ws["id"] in ids_of(cfg):
        return True
    if ws["id"] in excluded_of(cfg):
        return False
    return any(g in ws["groups"] for g in proxy_groups.group_ids_of(cfg))


def members(ws: dict, instances: Iterable[Any]) -> list[Any]:
    return [i for i in instances if contains(ws, i.cfg)]


# ── Overview view ──
def view_mode(ws_id: str) -> str:
    return f"{VIEW_PREFIX}{ws_id}"


def id_of_view(mode: Optional[str]) -> Optional[str]:
    if isinstance(mode, str) and mode.startswith(VIEW_PREFIX):
        return mode[len(VIEW_PREFIX):] or None
    return None


def forget(cfg: dict[str, Any], ws_id: str) -> None:
    """A deleted WorkSpace leaves no trace in the proxy's config (references and exclusions)."""
    _set_list(cfg, CFG_KEY, [x for x in ids_of(cfg) if x != ws_id])
    _set_list(cfg, EXCLUDE_KEY, [x for x in excluded_of(cfg) if x != ws_id])
