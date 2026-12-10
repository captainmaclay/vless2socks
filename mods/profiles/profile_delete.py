"""🗑 Удалить профиль: prompt builder for deleting SystemProfiles completely (SYSTEM_PROFILE_SPEC.md 7.10).

One profile or several: builds the personal prompt for an agent - the profiles' data, the set parts, the order
inventory -> plan -> "да" -> SP_UNPIN / SP_DELETE through the mod (backup + removal of every part, profile_tails)
-> check -> report. Pure Python (no tkinter).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Optional

import profile_tails
import system_profiles

__all__ = ["TITLE", "TEMPLATE", "delete_values", "render_prompt"]

MOD_DIR = Path(__file__).resolve().parent
TITLE = "Удалить профиль"
_PRIMARY_TEMPLATE = system_profiles.APP_DIR / "new_claude" / "prompts" / "system_profile_delete_prompt.md"
_BUNDLED_TEMPLATE = MOD_DIR / "prompts" / "system_profile_delete_prompt.md"
TEMPLATE = _PRIMARY_TEMPLATE if _PRIMARY_TEMPLATE.exists() else (
    _BUNDLED_TEMPLATE if _BUNDLED_TEMPLATE.exists() else _PRIMARY_TEMPLATE
)


def _profiles(pids, data: dict) -> list[dict]:
    out = []
    for pid in pids:
        out.append(system_profiles.get(data, int(pid)))       # SystemProfileError for an unknown id
    return out


def profile_line(p: dict, node_text: Optional[Callable[[dict], str]] = None) -> str:
    """'- Profile-N {L} "name", почта ..., узел ..., установлено CLI ✓ GUI - WSL-CLI ✓, профиль CLI ..., дом WSL ...'"""
    pid = int(p["id"])
    cli, gui = system_profiles.installed(p)
    marks = ", ".join(f"{n} {'✓' if ok else '-'}" for n, ok in
                      (("CLI", cli), ("GUI", gui), ("WSL-CLI", system_profiles.installed_wslcli(p))))
    if p.get("pinned_port") is None:
        node = "не закреплён"
    else:
        node = (node_text(p) if node_text else "") or \
            ((p.get("pinned_sid") + " ") if p.get("pinned_sid") else "") + f"порт {p['pinned_port']}"
    wsl_user = system_profiles.gui_launcher_settings(pid).get("WSL_USER") or "<wsl_user>"
    name = (p.get("name") or "").strip()
    return (f"- Profile-{pid} {{{p['logical']}}}" + (f" \"{name}\"" if name else "")
            + f": почта {system_profiles.shown_email(p) or 'не авторизован'}; SystemProxy {node}; установлено: {marks}\n"
            + f"  профиль CLI {system_profiles.USER_HOME / f'.claude-{pid}'}, "
            + f"рабочая папка {system_profiles.cli_workdir(pid)}, "
            + f"дом WSL /home/{wsl_user}/.claude-{pid}")


def delete_values(pids, data: Optional[dict] = None, node_text: Optional[Callable[[dict], str]] = None,
                  now: Optional[str] = None) -> dict[str, str]:
    data = data if data is not None else system_profiles.load()
    profiles = _profiles(pids, data)
    ids = [int(p["id"]) for p in profiles]
    what = (f"SystemProfile Profile-{ids[0]}" if len(ids) == 1
            else f"{len(ids)} SystemProfile ({', '.join(f'Profile-{i}' for i in ids)})")
    return {
        "WHAT": what,
        "IDS": ", ".join(str(i) for i in ids),
        "PROFILES": "\n".join(profile_line(p, node_text) for p in profiles),
        "WIN_PROFILES": ", ".join(str(system_profiles.USER_HOME / f".claude-{i}") for i in ids),
        "PROJECT_DIR": str(system_profiles.APP_DIR),
        "SPEC_PATH": str(system_profiles.APP_DIR / "SYSTEM_PROFILE_SPEC.md"),
        "BACKUP_ROOT": str(profile_tails.BACKUP_ROOT),
        "LOG_PATH": str(profile_tails.TAILS_LOG),
        "DATE": now or time.strftime("%d.%m.%Y %H:%M"),
    }


def render_prompt(pids, data: Optional[dict] = None, node_text: Optional[Callable[[dict], str]] = None,
                  now: Optional[str] = None, template: Optional[str] = None) -> str:
    """The prompt text (template after '---8<---', every {{NAME}} filled - an unknown one is an error)."""
    if template is None:
        template = Path(TEMPLATE).read_text(encoding="utf-8")
    return system_profiles.render_repin_prompt(delete_values(pids, data, node_text, now), template)
