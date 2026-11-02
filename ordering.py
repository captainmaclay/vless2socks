"""Card order: the user's drag-and-drop order or the default one (SYSTEM_PROFILE_SPEC.md 22).

Proxies keep their drag position in cfg "dnd_pos" (instances.json), SystemProfiles in "dnd_pos" of
system_profiles.json - both files are in the .hbak backups, so the order is backed up and restored.
The toggle "sort by default" (settings.json "sort_default", also in backups) shows the cards by their number
(#order of proxies, {L} of profiles) without touching the saved drag positions; turning it off brings the
drag order back. The Overview of the main GUI and the Пульт профилей share the toggle.
"""

from __future__ import annotations

from typing import Any, Callable, Hashable, Iterable, Optional

SORT_DEFAULT_KEY = "sort_default"


def is_default(get_setting: Callable[[str, Any], Any]) -> bool:
    return bool(get_setting(SORT_DEFAULT_KEY, False))


def sort_key(pos: Optional[float], number: float, default: bool, tie: Any = 0) -> tuple:
    """Default: by number. Drag mode: by the drag position, items never dragged by their number."""
    if default or pos is None:
        return (float(number), float(number), tie)
    return (float(pos), float(number), tie)


def reorder(displayed: Iterable[Hashable], section_new: list) -> dict:
    """New drag positions after a drop. displayed: every card key of the view in the order shown (duplicates of
    a key - a proxy in two groups - count once, at their first place); section_new: the keys of the section the
    drop happened in, in their new order. The section's places in the whole list get the section's new order;
    returns {key: position} for every displayed key (0, 1, 2 ...), so the whole view is what the user sees."""
    seen: list = []
    for k in displayed:
        if k not in seen:
            seen.append(k)
    section = set(section_new)
    queue = [k for k in section_new if k in seen]
    out = [queue.pop(0) if k in section and queue else k for k in seen]
    return {k: float(i) for i, k in enumerate(out)}


def move(keys: list, src: int, dst: int) -> list:
    """keys with the item at src moved to index dst (index in the list without it)."""
    keys = list(keys)
    item = keys.pop(src)
    keys.insert(max(0, min(dst, len(keys))), item)
    return keys
