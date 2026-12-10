"""Chain application list helpers (pure Python, no Tkinter).

Used by webui_proto/backend/server.py and main_ui/mod_apps.py to list programs attached
to a chain (`rows_of`) and reveal their executable in Explorer (`reveal`).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional

SEARCHING = "searching"
FOUND = "found"
MISSING = "missing"
UNKNOWN = "unknown"

AVATAR_COLORS = ("blue", "peach", "teal", "purple", "green", "yellow", "red")

TEXTS_RU = {
    "title": "Приложения цепочки",
    "add": "+ App.exe",
    "empty": "К этой цепочке не прикреплено ни одной программы",
    "empty_hint": "Нажмите \"+ App.exe\" - программа пойдёт через цепочку в TUN",
    "searching": "ищу путь…",
    "unknown": "путь не найден - программа не запущена и не найдена в обычных папках",
    "missing": "файл не найден: {path}",
    "reveal": "Папка",
    "detach": "Отвязать",
    "reveal_tip": "Показать файл в Проводнике",
    "detach_tip": "Программа больше не идёт через эту цепочку (в \"Приложениях\" она остаётся)",
    "count": "{n} прогр.",
    "note": "Через цепочку программы ходят в TUN \"Приложений\" (Watcher). Путь: из выбранного .exe, иначе - "
            "запущенный процесс, реестр, обычные папки установки.",
    "source_stored": "выбран при добавлении",
    "source_running": "по запущенной программе",
    "source_registry": "из реестра",
    "source_folder": "найден в папке установки",
}
TEXTS_EN = {
    "title": "Chain applications",
    "add": "+ App.exe",
    "empty": "No program is attached to this chain",
    "empty_hint": "Press \"+ App.exe\" - the program will go through the chain in the TUN",
    "searching": "looking for the path…",
    "unknown": "path not found - the program is not running and not in the usual folders",
    "missing": "file not found: {path}",
    "reveal": "Folder",
    "detach": "Detach",
    "reveal_tip": "Show the file in Explorer",
    "detach_tip": "The program no longer goes through this chain (it stays in \"Applications\")",
    "count": "{n} progr.",
    "note": "Through the chain the programs go in the TUN of \"Applications\" (Watcher). Path: the picked .exe, else "
            "the running process, the registry, the usual install folders.",
    "source_stored": "picked when added",
    "source_running": "from the running program",
    "source_registry": "from the registry",
    "source_folder": "found in the install folder",
}


def texts(lang: str) -> dict:
    return dict(TEXTS_EN if str(lang or "").lower().startswith("en") else TEXTS_RU)


@dataclass(frozen=True)
class AppRow:
    key: str
    name: str
    exe: str
    instance: str
    stored: str = ""
    path: str = ""
    state: str = SEARCHING
    source: str = ""
    others: int = 0


def rows_of(apps_data: Optional[dict], cid: str) -> list[AppRow]:
    """The programs whose chain subgroup holds `cid`, in the stored order (path not known yet: SEARCHING)."""
    out: list[AppRow] = []
    if not isinstance(apps_data, dict):
        return out
    for inst in apps_data.get("instances") or []:
        for app in inst.get("apps") or []:
            chains = [c for s in app.get("subs") or [] if s.get("proto") == "chain" for c in s.get("proxies") or []]
            if cid not in chains:
                continue
            out.append(AppRow(
                key=str(app.get("sys") or ""),
                name=str(app.get("name") or app.get("exe") or ""),
                exe=str(app.get("exe") or ""),
                instance=str(inst.get("name") or ""),
                stored=str(app.get("path") or ""),
                others=len(chains) - 1,
            ))
    return out


def rows_signature(rows: list[AppRow]) -> tuple:
    return tuple((r.key, r.name, r.exe, r.instance, r.stored, r.others) for r in rows)


def with_found(row: AppRow, found: Any) -> AppRow:
    path = str(getattr(found, "path", "") or "")
    if not path:
        return replace(row, path="", state=UNKNOWN, source="")
    state = FOUND if getattr(found, "exists", False) else MISSING
    return replace(row, path=path, state=state, source=str(getattr(found, "source", "") or ""))


def avatar_color(exe: str, colors: dict) -> str:
    keys = [k for k in AVATAR_COLORS if k in colors] or ["blue"]
    n = int(hashlib.sha1(str(exe or "").lower().encode("utf-8")).hexdigest()[:6], 16)
    return colors.get(keys[n % len(keys)], "#89b4fa")


def initial(name: str) -> str:
    text = "".join(ch for ch in str(name or "") if ch.isalnum())
    return (text[:1] or "?").upper()


def ellipsize_middle(text: str, fits: Callable[[str], bool]) -> str:
    if fits(text) or len(text) < 4:
        return text if fits(text) else ""
    lo, hi = 1, len(text) - 1
    best = "…"
    while lo <= hi:
        keep = (lo + hi) // 2
        head = keep // 2
        cand = text[:head] + "…" + text[len(text) - (keep - head):]
        if fits(cand):
            best, lo = cand, keep + 1
        else:
            hi = keep - 1
    return best


def reveal(path: str, popen=None) -> bool:
    """Open Explorer with the file selected (run in a worker thread)."""
    import subprocess
    import sys
    if not path:
        return False
    try:
        if sys.platform == "win32":
            (popen or subprocess.Popen)(["explorer", "/select,", path])
        else:
            import os
            (popen or subprocess.Popen)(["xdg-open", os.path.dirname(path)])
        return True
    except OSError:
        return False
