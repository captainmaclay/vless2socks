"""Overview cards pushed by mods (MODS_CONTRACT.md, Stage 3 - MOD_CARDS). Pure: no tkinter.

A mod sends ``MOD_CARDS <mod_id> <json>`` to the host IPC; the host validates it here (parse), keeps the
last push per mod (CardsStore) and draws the cards while the push is fresh (live). The mod owns the profile
part of a card; the host fills the node part from ``node_port`` at every redraw.

Stage 4 (MODS_STAGE4_PLAN.md 5.0): api 2 adds section ``topology`` / ``reorder_action`` / ``bulk_actions`` and
badge ``edit.validate``; the host commands are generic (``node.*``, ``view.section``) - the old ``sp.*``
commands are refused. CardsStore keeps a cache on disk (``<cache_root>/<mod_id>/cards.json``) so the
section is drawn (stale) while the mod is not running.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

API = 2
MAX_BYTES = 256 * 1024
LIVE_SECONDS = 45

COLORS = ("peach", "muted", "text", "green", "yellow", "red", "blue")
BUTTON_STYLES = ("control", "accent")

# kind "host": cmd -> allowed arg counts (before the text the host appends on an inline badge edit)
HOST_COMMANDS: dict[str, tuple[int, ...]] = {
    "node.copy_ip": (1,),
    "node.bridge_setup": (1,),
    "node.show": (1,),
    "view.section": (1,),
}
VALIDATORS = ("ip",)                          # BADGE.edit.validate: checked by the host before the action
CACHE_FILE = "cards.json"


class CardsError(ValueError):
    """A MOD_CARDS push or an action that does not follow the contract."""


# ── validation helpers ─────────────────────────────────────────────

def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str(obj: dict, key: str, where: str, default: Optional[str] = None, required: bool = False) -> str:
    if key not in obj or obj[key] is None:
        if required:
            raise CardsError(f"{where}: '{key}' is required")
        return default if default is not None else ""
    v = obj[key]
    if not isinstance(v, str):
        raise CardsError(f"{where}: '{key}' must be a string")
    return v


def _opt_str(obj: dict, key: str, where: str) -> Optional[str]:
    v = obj.get(key)
    if v is None:
        return None
    if not isinstance(v, str):
        raise CardsError(f"{where}: '{key}' must be a string or null")
    return v


def _dict(v: Any, where: str) -> dict:
    if not isinstance(v, dict):
        raise CardsError(f"{where}: must be an object")
    return v


def _list(obj: dict, key: str, where: str) -> list:
    v = obj.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise CardsError(f"{where}: '{key}' must be a list")
    return v


def check_action(action: dict) -> tuple[str, str, list]:
    """("host"|"mod", cmd_or_id, args) of a valid ACTION; CardsError otherwise.
    Host commands must be whitelisted (HOST_COMMANDS) with an allowed number of args."""
    if not isinstance(action, dict):
        raise CardsError("action: must be an object")
    kind = action.get("kind")
    args = action.get("args", [])
    if args is None:
        args = []
    if not isinstance(args, list):
        raise CardsError("action: 'args' must be a list")
    for a in args:
        if not (a is None or isinstance(a, (str, int, float, bool))):
            raise CardsError("action: args must be JSON scalars")
    if kind == "host":
        cmd = action.get("cmd")
        if not isinstance(cmd, str) or cmd not in HOST_COMMANDS:
            raise CardsError(f"action: unknown host command {cmd!r}")
        if len(args) not in HOST_COMMANDS[cmd]:
            raise CardsError(f"action: {cmd} takes {HOST_COMMANDS[cmd]} args, got {len(args)}")
        return "host", cmd, list(args)
    if kind == "mod":
        aid = action.get("id")
        if not isinstance(aid, str) or not aid:
            raise CardsError("action: mod action needs a non-empty 'id'")
        return "mod", aid, list(args)
    raise CardsError(f"action: unknown kind {kind!r}")


def _action(obj: dict, key: str, where: str) -> Optional[dict]:
    v = obj.get(key)
    if v is None:
        return None
    kind, name, args = check_action(v)
    return {"kind": kind, ("cmd" if kind == "host" else "id"): name, "args": args}


def _button(v: Any, where: str) -> dict:
    b = _dict(v, where)
    style = _str(b, "style", where, "control")
    if style not in BUTTON_STYLES:
        style = "control"
    enabled = b.get("enabled", True)
    if not isinstance(enabled, bool):
        raise CardsError(f"{where}: 'enabled' must be a bool")
    return {
        "text": _str(b, "text", where, required=True),
        "short": _opt_str(b, "short", where),
        "name": _str(b, "name", where, ""),
        "enabled": enabled,
        "style": style,
        "action": _action(b, "action", where),
    }


def _badge(v: Any, where: str) -> dict:
    b = _dict(v, where)
    edit = b.get("edit")
    if edit is not None:
        e = _dict(edit, f"{where}.edit")
        act = _action(e, "action", f"{where}.edit")
        if act is None:
            raise CardsError(f"{where}.edit: 'action' is required")
        validate = e.get("validate")
        if validate is not None and validate not in VALIDATORS:
            raise CardsError(f"{where}.edit: 'validate' must be one of {VALIDATORS} or null")
        edit = {"value": _str(e, "value", f"{where}.edit", ""), "action": act, "validate": validate}
    return {
        "text": _str(b, "text", where, required=True),
        "color": _str(b, "color", where, "text"),
        "action": _action(b, "action", where),
        "edit": edit,
    }


def _card(v: Any, where: str) -> dict:
    c = _dict(v, where)
    key = c.get("key")
    if _is_int(key):
        key = str(key)
    if not isinstance(key, str) or not key:
        raise CardsError(f"{where}: 'key' must be a non-empty string")
    port = c.get("node_port")
    if port is not None and not (_is_int(port) and 0 < port < 65536):
        raise CardsError(f"{where}: 'node_port' must be a port number or null")
    select = c.get("select")
    if _is_int(select):
        select = str(select)
    if select is not None and not isinstance(select, str):
        raise CardsError(f"{where}: 'select' must be a string or null")
    return {
        "key": key,
        "order_text": _str(c, "order_text", where, ""),
        "order_action": _action(c, "order_action", where),
        "name": _str(c, "name", where, required=True),
        "rename_action": _action(c, "rename_action", where),
        "node_port": port,
        "node_label": _str(c, "node_label", where, "SystemProxy"),
        "no_node_text": _str(c, "no_node_text", where, ""),
        "badges": [_badge(b, f"{where}.badges[{i}]") for i, b in enumerate(_list(c, "badges", where))],
        "buttons": [_button(b, f"{where}.buttons[{i}]") for i, b in enumerate(_list(c, "buttons", where))],
        "select": select,
        "context_action": _action(c, "context_action", where),
    }


def parse(raw: str, mod_id: str) -> dict:
    """Validate one MOD_CARDS JSON line of mod ``mod_id``; the normalized dict (optional fields filled
    with their defaults). CardsError with the reason otherwise."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        raise CardsError("payload must be a string")
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise CardsError(f"payload larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as err:
        raise CardsError(f"bad JSON: {err}") from None
    data = _dict(data, "payload")
    api = data.get("api")
    if not _is_int(api) or api < 1:
        raise CardsError("payload: 'api' must be a positive integer")
    if api > API:
        raise CardsError("api too new")
    if data.get("mod") != mod_id:
        raise CardsError(f"payload: 'mod' must be {mod_id!r}")
    rev = data.get("rev", 0)
    if not _is_int(rev):
        raise CardsError("payload: 'rev' must be an integer")
    section = _dict(data.get("section"), "section")
    key = section.get("key")
    if not isinstance(key, str) or not key:
        raise CardsError("section: 'key' must be a non-empty string")
    if not isinstance(section.get("cards"), list):
        raise CardsError("section: 'cards' (a list, may be empty) is required")
    cards = [_card(c, f"cards[{i}]") for i, c in enumerate(section["cards"])]
    seen: set = set()
    for c in cards:
        if c["key"] in seen:
            raise CardsError(f"section: duplicate card key {c['key']!r}")
        seen.add(c["key"])
    button = section.get("button")
    topology = section.get("topology")
    if topology is not None:
        topology = _dict(topology, "section.topology")
        topology = {"label": _str(topology, "label", "section.topology", required=True)}
    bulk = []
    for i, b in enumerate(_list(section, "bulk_actions", "section")):
        where = f"section.bulk_actions[{i}]"
        btn = _button(b, where)
        if btn["action"] is None:
            raise CardsError(f"{where}: 'action' is required")
        n = b.get("min_selected", 1)
        if not _is_int(n) or n < 1:
            raise CardsError(f"{where}: 'min_selected' must be a positive integer")
        btn["min_selected"] = n
        bulk.append(btn)
    return {
        "api": api,
        "mod": mod_id,
        "rev": rev,
        "lang": _str(data, "lang", "payload", ""),
        "section": {
            "key": key,
            "icon": _str(section, "icon", "section", ""),
            "name": _str(section, "name", "section", required=True),
            "count_text": _str(section, "count_text", "section", ""),
            "button": None if button is None else _button(button, "section.button"),
            "hint": _opt_str(section, "hint", "section"),
            "hint_always": section.get("hint_always") is True,
            "cards": cards,
            "topology": topology,
            "reorder_action": _action(section, "reorder_action", "section"),
            "bulk_actions": bulk,
        },
    }


def write_cache(path: Path, data: Any, saved_at: float) -> None:
    """``{"saved_at": <epoch s>, "data": data}`` written atomically (tmp + replace)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"saved_at": saved_at, "data": data}, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_cache(path: Path) -> tuple[Any, float]:
    """(data, saved_at) of a cache file; ValueError / OSError when missing or broken."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or "data" not in doc:
        raise ValueError("not a cache document")
    at = doc.get("saved_at")
    if isinstance(at, bool) or not isinstance(at, (int, float)):
        raise ValueError("'saved_at' missing")
    return doc["data"], float(at)


class CardsStore:
    """Last push per mod with its time; thread-safe (IPC thread writes, GUI thread reads).
    With ``cache_root`` every changed push is also written to ``<cache_root>/<mod_id>/cards.json``
    (``saved_at`` from ``wall``) and :meth:`load_cached` reads them back at start: :meth:`cached`
    gives the last push even when it is not live (the host draws it as a stale section)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, cache_root: Optional[Path] = None,
                 wall: Callable[[], float] = time.time, log: Optional[Callable[[str], None]] = None):
        self._clock = clock
        self._wall = wall
        self._log = log
        self.cache_root = Path(cache_root) if cache_root is not None else None
        self._lock = threading.Lock()
        self._data: dict[str, dict] = {}
        self._at: dict[str, float] = {}
        self._saved: dict[str, float] = {}          # mod_id -> epoch seconds of the last push / cache

    def _cache_path(self, mod_id: str) -> Optional[Path]:
        return None if self.cache_root is None else self.cache_root / mod_id / CACHE_FILE

    def load_cached(self, mod_ids) -> None:
        """Read the cache of each mod (installed mods only); a broken cache is ignored with a log line.
        A cached push is never live - only :meth:`cached` gives it."""
        for mod_id in mod_ids:
            path = self._cache_path(mod_id)
            if path is None or not path.exists():
                continue
            try:
                raw, saved_at = read_cache(path)
                data = parse(json.dumps(raw, ensure_ascii=False), mod_id)
            except (OSError, ValueError) as err:
                if self._log:
                    self._log(f"⚠️ [Mods] {mod_id}: cards cache ignored - {err}")
                continue
            with self._lock:
                if mod_id not in self._data:
                    self._data[mod_id] = data
                    self._saved[mod_id] = saved_at

    def cached(self, mod_id: str) -> Optional[tuple[dict, float]]:
        """(last push, saved_at epoch s) whether live or not; None when the mod never pushed / no cache."""
        with self._lock:
            data = self._data.get(mod_id)
            if data is None:
                return None
            return data, self._saved.get(mod_id, 0.0)

    def put(self, mod_id: str, data: dict) -> bool:
        """Store a push (its time is now); True when its content changed (rev or JSON differs) or the
        mod's cards were not live before (so the host redraws when they come back)."""
        now = self._clock()
        wall = self._wall()
        with self._lock:
            old = self._data.get(mod_id)
            was_live = mod_id in self._at and now - self._at[mod_id] < LIVE_SECONDS
            self._data[mod_id] = data
            self._at[mod_id] = now
            self._saved[mod_id] = wall
        same = old is not None and json.dumps(old, sort_keys=True, ensure_ascii=False) == json.dumps(
            data, sort_keys=True, ensure_ascii=False)
        if not same:
            self._write_cache(mod_id, data, wall)
        if old is None or not was_live:
            return True
        return not same

    def _write_cache(self, mod_id: str, data: dict, wall: float) -> None:
        path = self._cache_path(mod_id)
        if path is None:
            return
        try:
            write_cache(path, data, wall)
        except OSError as err:
            if self._log:
                self._log(f"⚠️ [Mods] {mod_id}: cards cache not written - {err}")

    def live(self, mod_id: str) -> Optional[dict]:
        """The mod's last push while it is younger than LIVE_SECONDS; None when never pushed or stale."""
        with self._lock:
            at = self._at.get(mod_id)
            if at is None or self._clock() - at >= LIVE_SECONDS:
                return None
            return self._data.get(mod_id)

    def forget(self, mod_id: str) -> None:
        with self._lock:
            self._data.pop(mod_id, None)
            self._at.pop(mod_id, None)
            self._saved.pop(mod_id, None)


def color(name: str, palette: dict) -> str:
    """Semantic color name -> hex of the host palette; unknown -> palette["text"]."""
    if isinstance(name, str) and name in COLORS and name in palette:
        return palette[name]
    return palette["text"]
