"""🗑 Удалить профиль: the window with the prompt that deletes SystemProfiles completely (SYSTEM_PROFILE_SPEC.md 7.10).

One profile (card menu in the Overview and the Пульт) or several (the 🗑 button when more than one profile is
checked). Like "Change SystemProxy" (8.4, I6) the window changes nothing itself: it builds the personal prompt
for an agent - the profiles' data, the set parts, the order inventory -> plan -> "да" -> SP_UNPIN / SP_DELETE
through the GUI (backup + removal of every part, profile_tails) -> check -> report. Shared by the GUI and the
Пульт (own process), the same way as wsl_gui_update.run_with_window.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Callable, Optional

import host_api
import profile_tails
import system_profiles

__all__ = ["TITLE", "TEMPLATE", "delete_values", "render_prompt", "open_window"]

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


def open_window(master, pids, colors: Optional[dict] = None, data: Optional[dict] = None,
                node_text: Optional[Callable[[dict], str]] = None, show: bool = True,
                log: Callable[[str], None] = lambda s: None):
    """Modal window: who is deleted, the prompt (read-only, scrolls) and "Скопировать промпт". Returns it
    (None and a message when the prompt cannot be built, e.g. a profile is gone)."""
    import tkinter as tk
    from tkinter import messagebox, scrolledtext
    pids = [int(p) for p in pids]
    if not pids:
        messagebox.showinfo(TITLE, "Отметьте галочками профили, которые нужно удалить.", parent=master)
        return None
    try:
        prompt = render_prompt(pids, data, node_text)
    except (OSError, system_profiles.SystemProfileError) as e:
        messagebox.showerror(TITLE, f"Промпт не собран: {e}", parent=master)
        return None
    c = {"bg": "#1e1e2e", "surface": "#181825", "text": "#cdd6f4", "subtext": "#a6adc8", "muted": "#6c7086",
         "red": "#f38ba8", "peach": "#fab387", "blue": "#89b4fa", "control": "#313244"}
    c.update(colors or {})
    many = len(pids) > 1
    win = tk.Toplevel(master)
    if not show:
        win.withdraw()                                   # built for checks only: never mapped
    win.title(f"🗑 {TITLE}" + (f" - {len(pids)} профиля(ей)" if many else f" - Profile-{pids[0]}"))
    win.configure(bg=c["bg"])
    win.transient(master)
    head = (f"🗑 Удалить {len(pids)} профиля(ей) со всеми наборами" if many
            else f"🗑 Удалить Profile-{pids[0]} со всеми наборами")
    tk.Label(win, text=head, font=("Segoe UI", 12, "bold"), fg=c["red"], bg=c["bg"], anchor="w").pack(
        fill=tk.X, padx=14, pady=(10, 0))
    tk.Label(win, text=("Окно ничего не удаляет само. Скопируйте промпт и запустите его в Claude Code ДРУГОГО "
                        "профиля: агент составит опись, покажет план и после вашего \"да\" удалит профиль(и), "
                        "наборы CLI / GUI / WSL-CLI и все их части с бэкапом."),
             font=("Segoe UI", 9), fg=c["subtext"], bg=c["bg"], justify=tk.LEFT, anchor="w", wraplength=760).pack(
        fill=tk.X, padx=14, pady=(6, 0))
    text = scrolledtext.ScrolledText(win, height=20, width=104, wrap=tk.WORD, font=("Consolas", 9),
                                     bg=c["surface"], fg=c["text"], relief=tk.FLAT, borderwidth=0)
    text.pack(fill=tk.BOTH, expand=True, padx=14, pady=(10, 0))
    text.insert("1.0", prompt)
    text.config(state=tk.DISABLED)
    tk.Label(win, text=(f"Удаляются: профиль в {host_api.HOST_NAME}, %USERPROFILE%\\.claude-N, C:\\Vendor-C-Profiles\\Cli-Profile-N, "
                        "лаунчеры и ярлыки набора, ключ Claude Code, WSL: claude-gui-N / claude-cli-N и дом "
                        "/home/<user>/.claude-N. Прокси (SystemProxy) остаётся."),
             font=("Segoe UI", 9), fg=c["peach"], bg=c["bg"], justify=tk.LEFT, anchor="w", wraplength=760).pack(
        fill=tk.X, padx=14, pady=(8, 0))
    bar = tk.Frame(win, bg=c["bg"])
    bar.pack(fill=tk.X, padx=14, pady=12)

    def copy():
        win.clipboard_clear()
        win.clipboard_append(prompt)
        copy_btn.config(text="✓ Промпт скопирован")
        log(f"🗑 [SystemProfile] delete prompt copied: " + ", ".join(f"Profile-{p}" for p in pids))

    copy_btn = tk.Button(bar, text="📋 Скопировать промпт", command=copy, relief=tk.FLAT, padx=12, pady=4,
                         bg=c["red"], fg=c["bg"], activebackground=c["red"], activeforeground=c["bg"],
                         font=("Segoe UI", 9, "bold"), cursor="hand2")
    copy_btn.pack(side=tk.LEFT)
    tk.Button(bar, text="Закрыть", command=win.destroy, relief=tk.FLAT, padx=12, pady=4, bg=c["control"],
              fg=c["text"], font=("Segoe UI", 9)).pack(side=tk.RIGHT)
    win.pd_prompt = prompt
    win.pd_text = text
    win.pd_copy = copy_btn
    win.pd_pids = pids
    if show:
        win.update_idletasks()
        try:
            x = master.winfo_rootx() + max(0, (master.winfo_width() - win.winfo_reqwidth()) // 2)
            y = master.winfo_rooty() + max(0, (master.winfo_height() - win.winfo_reqheight()) // 3)
            win.geometry(f"+{max(0, x)}+{max(0, y)}")
        except tk.TclError:
            pass
        win.grab_set()
        copy_btn.focus_set()
    return win
