"""Node tags pushed by mods (MODS_STAGE4_PLAN.md 5.0, MOD_NODE_TAGS). Pure: no tkinter.

A mod sends ``MOD_NODE_TAGS <mod_id> <json>`` to the host IPC: per proxy port a ``label`` (proxy tab and
the card's ports text), ``badges``, ``links`` (lines of the card's "…" menu), ``protected`` (the reason the
node's route must not change - a pinned node), ``keep_fresh`` (the host keeps its IP / bridge fresh) and
``menu`` items (appended to the card's context menu); a ``default`` entry applies to the nodes without an
entry whose flag ``when`` is on.

Rules that keep a pinned node protected (risk 5.E.1):
- a push must say ``"complete": true`` - it replaces the mod's whole previous set;
- tags NEVER expire: they stay (and are cached on disk) until the same mod pushes a new complete set;
  a port missing from a new push loses its tags (= unpinned);
- ``keep_fresh`` counts only while the mod is live (pushed within LIVE_SECONDS).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import mod_cards

API = 2
MAX_BYTES = 256 * 1024
LIVE_SECONDS = mod_cards.LIVE_SECONDS
CACHE_FILE = "node_tags.json"
#: node flags a "default" entry may depend on (``when``)
WHEN_FLAGS = ("system_proxy", "work_proxy", "telegram_proxy", "bridge", "on_bridge", "any")


class TagsError(ValueError):
    """A MOD_NODE_TAGS push that does not follow the contract."""


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _text(obj: dict, key: str, where: str, default: str = "") -> str:
    v = obj.get(key)
    if v is None:
        return default
    if not isinstance(v, str):
        raise TagsError(f"{where}: '{key}' must be a string")
    return v


def _color(obj: dict, key: str, where: str) -> str:
    v = _text(obj, key, where, "text")
    return v if v in mod_cards.COLORS else "text"


def _list(obj: dict, key: str, where: str) -> list:
    v = obj.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        raise TagsError(f"{where}: '{key}' must be a list")
    return v


def _entry(v: Any, where: str, default: bool = False) -> dict:
    if not isinstance(v, dict):
        raise TagsError(f"{where}: must be an object")
    badges = []
    for i, b in enumerate(_list(v, "badges", where)):
        w = f"{where}.badges[{i}]"
        if not isinstance(b, dict):
            raise TagsError(f"{w}: must be an object")
        text = _text(b, "text", w)
        if not text:
            raise TagsError(f"{w}: 'text' is required")
        badges.append({"text": text, "color": _color(b, "color", w)})
    links = []
    for i, ln in enumerate(_list(v, "links", where)):
        if (not isinstance(ln, (list, tuple)) or len(ln) != 2
                or not all(isinstance(x, str) for x in ln)):
            raise TagsError(f"{where}.links[{i}]: must be [label, value] strings")
        links.append([ln[0], ln[1]])
    menu = []
    for i, item in enumerate(_list(v, "menu", where)):
        w = f"{where}.menu[{i}]"
        if not isinstance(item, dict):
            raise TagsError(f"{w}: must be an object")
        text = _text(item, "text", w)
        if not text:
            raise TagsError(f"{w}: 'text' is required")
        try:
            kind, name, args = mod_cards.check_action(item.get("action"))
        except mod_cards.CardsError as err:
            raise TagsError(f"{w}: {err}") from None
        menu.append({"text": text, "action": {"kind": kind, ("cmd" if kind == "host" else "id"): name,
                                              "args": args}})
    keep = v.get("keep_fresh", False)
    if not isinstance(keep, bool):
        raise TagsError(f"{where}: 'keep_fresh' must be a bool")
    out = {
        "label": _text(v, "label", where),
        "label_color": _color(v, "label_color", where),
        "badges": badges,
        "links": links,
        "protected": _text(v, "protected", where),
        "keep_fresh": keep,
        "menu": menu,
    }
    if default:
        when = _text(v, "when", where, "system_proxy")
        if when not in WHEN_FLAGS:
            raise TagsError(f"{where}: 'when' must be one of {WHEN_FLAGS}")
        out["when"] = when
        # a node without its own entry is not pinned by the mod: never protected, never kept fresh
        out["protected"] = ""
        out["keep_fresh"] = False
    return out


def parse(raw: str, mod_id: str) -> dict:
    """Validate one MOD_NODE_TAGS JSON line of mod ``mod_id``; the normalized dict
    (``nodes`` keyed by the port as a string). TagsError with the reason otherwise."""
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8", errors="replace")
    if not isinstance(raw, str):
        raise TagsError("payload must be a string")
    if len(raw.encode("utf-8")) > MAX_BYTES:
        raise TagsError(f"payload larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as err:
        raise TagsError(f"bad JSON: {err}") from None
    if not isinstance(data, dict):
        raise TagsError("payload: must be an object")
    api = data.get("api")
    if not _is_int(api) or api < 1:
        raise TagsError("payload: 'api' must be a positive integer")
    if api > API:
        raise TagsError("api too new")
    if data.get("mod") != mod_id:
        raise TagsError(f"payload: 'mod' must be {mod_id!r}")
    rev = data.get("rev", 0)
    if not _is_int(rev):
        raise TagsError("payload: 'rev' must be an integer")
    if data.get("complete") is not True:
        raise TagsError("payload: 'complete': true is required (a push replaces the whole set)")
    nodes_in = data.get("nodes")
    if nodes_in is None:
        nodes_in = {}
    if not isinstance(nodes_in, dict):
        raise TagsError("payload: 'nodes' must be an object {port: entry}")
    nodes = {}
    for key, entry in nodes_in.items():
        try:
            port = int(str(key).strip())
        except ValueError:
            raise TagsError(f"nodes: {key!r} is not a port") from None
        if not 0 < port < 65536:
            raise TagsError(f"nodes: {key!r} is not a port")
        nodes[str(port)] = _entry(entry, f"nodes[{port}]")
    default = data.get("default")
    if default is not None:
        default = _entry(default, "default", default=True)
    return {"api": api, "mod": mod_id, "rev": rev, "complete": True, "nodes": nodes, "default": default}


def _flag_on(flags: dict, when: str) -> bool:
    if when == "any":
        return True
    return bool((flags or {}).get(when))


def _same(a: Optional[dict], b: Optional[dict]) -> bool:
    if a is None or b is None:
        return a is b

    def strip(d):
        return {k: v for k, v in d.items() if k != "rev"}
    return json.dumps(strip(a), sort_keys=True, ensure_ascii=False) == json.dumps(strip(b), sort_keys=True,
                                                                                    ensure_ascii=False)


class NodeTagsStore:
    """Last complete tag set per mod; thread-safe (IPC thread writes, GUI thread reads).

    ``cache_root`` / <mod_id> / node_tags.json keeps every changed set (written atomically) so pinned nodes
    stay protected after a restart while the mod is not running; ``clock`` gives epoch seconds (both the
    ``saved_at`` of the cache and the liveness of a mod)."""

    def __init__(self, cache_root: Optional[Path], clock: Callable[[], float] = time.time,
                 log: Optional[Callable[[str], None]] = None):
        self.cache_root = Path(cache_root) if cache_root is not None else None
        self._clock = clock
        self._log = log
        self._lock = threading.RLock()
        self._data: dict[str, dict] = {}
        self._pushed_at: dict[str, float] = {}       # live pushes only (not the cache)
        self._saved_at: dict[str, float] = {}

    # ── cache ──
    def _cache_path(self, mod_id: str) -> Optional[Path]:
        return None if self.cache_root is None else self.cache_root / mod_id / CACHE_FILE

    def load_cached(self, mod_ids: Iterable[str]) -> None:
        """Read the cached set of each mod (call with the INSTALLED mods only); broken caches are ignored
        with a log line. A mod that already pushed keeps its live set."""
        for mod_id in mod_ids:
            path = self._cache_path(mod_id)
            if path is None or not path.exists():
                continue
            try:
                raw, saved_at = mod_cards.read_cache(path)
                data = parse(json.dumps(raw, ensure_ascii=False), mod_id)
            except (OSError, ValueError) as err:
                self._say(f"⚠️ [Mods] {mod_id}: node tags cache ignored - {err}")
                continue
            with self._lock:
                if mod_id not in self._data:
                    self._data[mod_id] = data
                    self._saved_at[mod_id] = saved_at

    def _say(self, msg: str) -> None:
        if self._log:
            try:
                self._log(msg)
            except Exception:
                pass

    # ── pushes ──
    def put(self, mod_id: str, data: dict) -> bool:
        """Store a complete set (from :func:`parse`); True when it differs from the previous one (the cache
        is then rewritten) or the mod was not live before."""
        if not isinstance(data, dict) or data.get("complete") is not True:
            raise TagsError("only a complete set can be stored")
        now = self._clock()
        with self._lock:
            old = self._data.get(mod_id)
            was_live = self._live(mod_id, now)
            self._data[mod_id] = data
            self._pushed_at[mod_id] = now
            changed = not _same(old, data)
            if changed or mod_id not in self._saved_at:
                self._saved_at[mod_id] = now
        if changed:
            path = self._cache_path(mod_id)
            if path is not None:
                try:
                    mod_cards.write_cache(path, data, now)
                except OSError as err:
                    self._say(f"⚠️ [Mods] {mod_id}: node tags cache not written - {err}")
        return changed or not was_live

    def forget(self, mod_id: str) -> None:
        """Drop a mod from memory (a mod no longer installed); its cache file stays."""
        with self._lock:
            self._data.pop(mod_id, None)
            self._pushed_at.pop(mod_id, None)
            self._saved_at.pop(mod_id, None)

    # ── reads ──
    def _live(self, mod_id: str, now: float) -> bool:
        at = self._pushed_at.get(mod_id)
        return at is not None and now - at < LIVE_SECONDS

    def live(self, mod_id: str) -> bool:
        """The mod pushed within LIVE_SECONDS (a cached set alone is never live)."""
        with self._lock:
            return self._live(mod_id, self._clock())

    def mods(self) -> list:
        with self._lock:
            return sorted(self._data)

    def data(self, mod_id: str) -> Optional[dict]:
        with self._lock:
            return self._data.get(mod_id)

    def for_port(self, port: int, flags: Optional[dict] = None) -> list:
        """[(mod_id, entry)] for the node on ``port``, by mod id: the mod's own entry, else its ``default``
        entry when the node's flag ``when`` is on."""
        try:
            key = str(int(port))
        except (TypeError, ValueError):
            return []
        out = []
        with self._lock:
            for mod_id in sorted(self._data):
                d = self._data[mod_id]
                entry = d["nodes"].get(key)
                if entry is None:
                    dflt = d.get("default")
                    if dflt and _flag_on(flags or {}, dflt.get("when", "system_proxy")):
                        entry = dflt
                if entry is not None:
                    out.append((mod_id, entry))
        return out

    def lock_reason(self, port: int, flags: Optional[dict] = None) -> str:
        """First non-empty ``protected`` over the mods' tags of this port (live or cached); "" = free."""
        for _mod_id, entry in self.for_port(port, flags):
            if entry.get("protected"):
                return entry["protected"]
        return ""

    def merged(self, port: int, flags: Optional[dict] = None) -> dict:
        """Everything the host draws for one node, the mods merged: labels joined " · " (colour of the first),
        badges / links concatenated, menu items as (mod_id, item), first ``protected``."""
        entries = self.for_port(port, flags)
        labels = [e["label"] for _m, e in entries if e.get("label")]
        color = next((e["label_color"] for _m, e in entries if e.get("label")), "text")
        return {
            "label": " · ".join(labels),
            "label_color": color,
            "badges": [b for _m, e in entries for b in e.get("badges", [])],
            "links": [ln for _m, e in entries for ln in e.get("links", [])],
            "menu": [(m, item) for m, e in entries for item in e.get("menu", [])],
            "protected": next((e["protected"] for _m, e in entries if e.get("protected")), ""),
        }

    def keep_fresh_ports(self) -> set:
        """Ports with ``keep_fresh`` in the sets of LIVE mods (upkeep pauses while a mod is down)."""
        out = set()
        with self._lock:
            now = self._clock()
            for mod_id, d in self._data.items():
                if not self._live(mod_id, now):
                    continue
                for key, entry in d["nodes"].items():
                    if entry.get("keep_fresh"):
                        out.add(int(key))
        return out
