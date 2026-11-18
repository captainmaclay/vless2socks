"""«Обновить GUI_WSL версию»: Claude Desktop (WSL GUI) of the chosen SystemProfiles to the latest release.

Claude Desktop in WSL is the apt package claude-desktop from the official repository
(/etc/apt/sources.list.d/claude-desktop.list); every GUI set of a distro runs the same package, the sets differ
only by the launcher claude-gui-N and the data folder /home/<user>/.claude-N. So an update is done once per
distro of the chosen profiles:

  1. apt update of that one source list and apt install --only-upgrade claude-desktop, through the SOCKS port
     the profile is pinned to (socks5h: names resolved on the far side, like every other traffic of the set);
     the next pinned port of the chosen profiles is tried when one does not answer;
  2. the package owns /usr/bin/claude-desktop and the .desktop file: the links of the set (protocol handler
     wrapper /usr/local/bin/claude-desktop) are put back after the upgrade;
  3. GUI windows of the chosen profiles that were open are closed and started again through their shortcut
     {L}_GUI (the same chain as from the Desktop: IP check with the toast, block off the pin).

Open GUI windows of profiles that were not chosen keep the old version in memory until they are restarted.
Used by the main GUI (SystemProfile menu, Overview selection) and by the Пульт профилей.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import system_profiles

PACKAGE = "claude-desktop"
SOURCE_LIST = "/etc/apt/sources.list.d/claude-desktop.list"
DEFAULT_DISTRO = "Ubuntu-24.04"
APT_TIMEOUT = 900                 # s: the package is ~100 MB
TITLE = "Обновить GUI_WSL версию"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class Target:
    pid: int
    logical: int
    title: str
    distro: str
    port: Optional[int]
    running: bool = False


@dataclass
class Result:
    ok: bool = True
    lines: list = field(default_factory=list)        # summary for the final message
    versions: dict = field(default_factory=dict)     # distro -> (before, after)
    restarted: list = field(default_factory=list)    # titles of the GUIs started again
    still_old: list = field(default_factory=list)    # titles of open GUIs not chosen (old version in memory)


def _title(p: dict) -> str:
    name = p.get("name") or f"Profile-{p['id']}"
    return f"{{{p.get('logical') or p['id']}}} {name}"


def has_gui(p: dict) -> bool:
    return bool(system_profiles.installed(p)[1])


def targets(pids, data: Optional[dict] = None) -> tuple[list, list]:
    """(targets, skipped): the chosen profiles with an installed WSL GUI set; skipped - titles of the others."""
    data = data if data is not None else system_profiles.load()
    out, skipped = [], []
    for pid in pids:
        try:
            p = system_profiles.get(data, int(pid))
        except (system_profiles.SystemProfileError, ValueError):
            continue
        if not has_gui(p):
            skipped.append(_title(p))
            continue
        conf = system_profiles.gui_launcher_settings(int(p["id"]))
        port = p.get("pinned_port")
        out.append(Target(int(p["id"]), int(p.get("logical") or p["id"]), _title(p),
                          conf.get("DISTRO") or DEFAULT_DISTRO, int(port) if port is not None else None))
    return out, skipped


def _wsl(distro: str, script: str, timeout: float, run=subprocess.run) -> tuple[int, str]:
    script = script.replace("\r", "")
    try:
        r = run(["wsl.exe", "-d", distro, "-u", "root", "--", "bash", "-c", script],
                capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        return 124, f"таймаут {int(timeout)} с"
    except OSError as e:
        return 127, str(e)
    out = (r.stdout or b"").decode("utf-8", "replace") + (r.stderr or b"").decode("utf-8", "replace")
    return r.returncode, out


def _gui_pattern(pid: int) -> str:
    return rf"(--user-data-dir=|--database=)/home/[^/ ]+/\.claude-{int(pid)}/|/usr/local/bin/claude-gui-{int(pid)}( |$)"


def running_gui_pids(distro: str, run=subprocess.run) -> set:
    """SystemProfile ids whose WSL GUI (launcher or Claude Desktop) runs now in the distro."""
    # only the GUI's own marks: a WSL-CLI of the same profile also has .claude-N in its paths
    code, out = _wsl(distro, "ps -eo args= | grep -oE -- '(--user-data-dir=/home/[^/ ]+/\\.claude-[0-9]+/"
                             "|/usr/local/bin/claude-gui-[0-9]+( |$))' | grep -oE '[0-9]+/?( |$)' "
                             "| grep -oE '[0-9]+' | sort -u", 30, run)
    return {int(x) for x in out.split() if x.isdigit()} if code == 0 else set()


def apt_script(port: int) -> str:
    """Upgrade of claude-desktop only (its own source list), through socks5h://127.0.0.1:<port>."""
    proxy = f"socks5h://127.0.0.1:{int(port)}"
    return f"""
unset http_proxy https_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY all_proxy
export DEBIAN_FRONTEND=noninteractive
P="-o Acquire::http::Proxy={proxy} -o Acquire::https::Proxy={proxy} -o Acquire::Retries=2"
L="-o Dir::Etc::sourcelist={SOURCE_LIST} -o Dir::Etc::sourceparts=- -o APT::Get::List-Cleanup=0"
before=$(dpkg-query -W -f='${{Version}}' {PACKAGE} 2>/dev/null)
echo "V2S_BEFORE=$before"
[ -f {SOURCE_LIST} ] || {{ echo "V2S_ERROR=нет {SOURCE_LIST}"; exit 12; }}
apt-get $P $L update 2>&1 || {{ echo "V2S_ERROR=apt update через :{port} не прошёл"; exit 10; }}
cand=$(apt-cache policy {PACKAGE} | awk '/Candidate:/{{print $2}}')
echo "V2S_CANDIDATE=$cand"
if [ -n "$cand" ] && [ "$cand" != "$before" ]; then
    apt-get $P $L install -y --only-upgrade -o Dpkg::Options::=--force-confold {PACKAGE} 2>&1 \\
        || {{ echo "V2S_ERROR=apt install не прошёл"; exit 11; }}
fi
# the package owns these: put the set's protocol handler wrapper back (add_vendor_c_gui_instance.py)
if [ -x /usr/local/bin/claude-desktop ]; then
    ln -sf /usr/local/bin/claude-desktop /usr/bin/claude-desktop
    sed -i 's|^Exec=claude-desktop.*|Exec=/usr/local/bin/claude-desktop %U|; s|^Exec=/usr/bin/claude-desktop.*|Exec=/usr/local/bin/claude-desktop %U|' \\
        /usr/share/applications/com.anthropic.Claude.desktop 2>/dev/null
    update-desktop-database 2>/dev/null
fi
echo "V2S_AFTER=$(dpkg-query -W -f='${{Version}}' {PACKAGE} 2>/dev/null)"
"""


def parse_marks(out: str) -> dict:
    return dict(re.findall(r"^V2S_([A-Z]+)=(.*)$", out, re.M))


def stop_script(pid: int) -> str:
    """Close the GUI of set N: the launcher first (it would start a killed app again), then the app."""
    pid = int(pid)
    return f"""
pkill -TERM -f '/usr/local/bin/claude-gui-{pid}( |$)' 2>/dev/null
pkill -TERM -f 'claude-desktop.*--user-data-dir=/home/[^/ ]+/\\.claude-{pid}/' 2>/dev/null
for i in 1 2 3 4 5 6 7 8 9 10; do
    pgrep -f -- '{_gui_pattern(pid)}' >/dev/null || break
    sleep 0.5
done
pkill -9 -f -- '{_gui_pattern(pid)}' 2>/dev/null
rm -f /home/*/.claude-{pid}/Singleton* 2>/dev/null
true
"""


def start_gui(t: Target, startfile=None) -> str:
    """Start the GUI of the set through its shortcut {L}_GUI; '' or the error."""
    lnk = system_profiles.find_shortcut("gui", t.logical)
    if lnk is None:
        return f"ярлык {system_profiles.shortcut_name('gui', t.logical)} не найден"
    try:
        (startfile or os.startfile)(str(lnk))
    except OSError as e:
        return str(e)
    return ""


def update(pids, log: Callable[[str], None] = print, restart: bool = True, run=subprocess.run,
           startfile=None, data: Optional[dict] = None) -> Result:
    """The whole update of the chosen profiles (blocking: call it from a thread)."""
    res = Result()
    chosen, skipped = targets(pids, data)
    if skipped:
        log(f"Без WSL GUI (пропущены): {', '.join(skipped)}")
    if not chosen:
        res.ok = False
        res.lines.append("У выбранных профилей нет установленного WSL GUI.")
        return res
    by_distro: dict = {}
    for t in chosen:
        by_distro.setdefault(t.distro, []).append(t)
    for distro, group in by_distro.items():
        log(f"── {distro}: {', '.join(t.title for t in group)}")
        running = running_gui_pids(distro, run)
        for t in group:
            t.running = t.pid in running
        ports = list(dict.fromkeys(t.port for t in group if t.port is not None))
        if not ports:
            res.ok = False
            res.lines.append(f"{distro}: профили не закреплены за SystemProxy - нет порта для загрузки")
            continue
        marks, err = {}, ""
        for port in ports:
            log(f"apt: репозиторий Claude Desktop через SOCKS :{port}...")
            code, out = _wsl(distro, apt_script(port), APT_TIMEOUT, run)
            marks = parse_marks(out)
            for line in out.splitlines():
                line = line.strip()
                if line and not line.startswith("V2S_") and re.match(r"^(Get|Hit|Err|E:|W:|Unpacking|Setting up|Fetched|Preparing)", line):
                    log("   " + line[:160])
            if code == 0:
                err = ""
                break
            err = marks.get("ERROR") or f"код {code}: {out.strip().splitlines()[-1][:200] if out.strip() else ''}"
            log(f"   ✗ {err}")
            if code not in (10, 124):                # not a network failure: another port will not help
                break
        if err:
            res.ok = False
            res.lines.append(f"{distro}: обновить не удалось - {err}")
            continue
        before, after = marks.get("BEFORE", "?"), marks.get("AFTER", "?")
        res.versions[distro] = (before, after)
        if before == after:
            log(f"✓ Уже последняя версия: {after}")
            res.lines.append(f"{distro}: Claude Desktop {after} - уже последняя версия")
            continue
        log(f"✓ Claude Desktop {before} → {after}")
        res.lines.append(f"{distro}: Claude Desktop {before} → {after}")
        chosen_ids = {t.pid for t in group}
        others = sorted(running - chosen_ids)
        if others:
            try:
                every = {int(p["id"]): _title(p) for p in (data or system_profiles.load()).get("profiles", [])}
            except Exception:
                every = {}
            res.still_old += [every.get(i, f"Profile-{i}") for i in others]
        if not restart:
            continue
        for t in group:
            if not t.running:
                continue
            log(f"Перезапуск GUI {t.title}...")
            _wsl(distro, stop_script(t.pid), 40, run)
            time.sleep(1.0)
            e = start_gui(t, startfile)
            if e:
                log(f"   ✗ не запущен: {e}")
                res.lines.append(f"{t.title}: GUI закрыт, но не запущен снова ({e})")
            else:
                res.restarted.append(t.title)
    if res.restarted:
        res.lines.append("Перезапущены: " + ", ".join(res.restarted))
    if res.still_old:
        res.lines.append("Открыты на старой версии до перезапуска (не выбраны): " + ", ".join(res.still_old))
    return res


def confirm_text(pids, data: Optional[dict] = None) -> tuple[str, bool]:
    """(text of the confirmation, something to update)."""
    chosen, skipped = targets(pids, data)
    if not chosen:
        return "У выбранных профилей нет установленного WSL GUI - обновлять нечего.", False
    lines = [f"Обновить Claude Desktop (WSL GUI) до последней версии для: {', '.join(t.title for t in chosen)}?", "",
             "Пакет claude-desktop один на весь дистрибутив WSL - он скачивается через SOCKS-порт профиля.",
             "Открытые окна GUI выбранных профилей закроются и откроются снова (через ярлык {L}_GUI, с проверкой IP).",
             "Окна других профилей останутся на старой версии до их перезапуска."]
    if skipped:
        lines += ["", f"Без WSL GUI, пропускаются: {', '.join(skipped)}"]
    return "\n".join(lines), True


# ── Tk: confirmation + progress window (main GUI and Пульт) ──
AUTO_CLOSE_S = 10        # the progress window closes itself this many seconds after the result


def _make_modal(win, master) -> None:
    """The progress window is modal: over its owner, on top of other windows, input to the rest of the app blocked."""
    import tkinter as tk
    try:
        if master is not None and master.winfo_viewable():
            win.transient(master)
        win.attributes("-topmost", True)
        win.wait_visibility()
        win.grab_set()
        win.focus_force()
    except tk.TclError:
        pass


def run_with_window(master, pids, colors: Optional[dict] = None, on_done: Optional[Callable[[Result], Any]] = None,
                    data: Optional[dict] = None):
    """Ask, then update in a thread with a small log window; returns the window or None (cancelled)."""
    import tkinter as tk
    from tkinter import messagebox
    pids = [int(p) for p in pids]
    try:
        text, ok = confirm_text(pids, data)
    except Exception as e:
        messagebox.showerror(TITLE, str(e), parent=master)
        return None
    if not ok:
        messagebox.showinfo(TITLE, text, parent=master)
        return None
    if not messagebox.askokcancel(TITLE, text, parent=master):
        return None
    c = {"bg": "#1e1e2e", "surface": "#181825", "text": "#cdd6f4", "muted": "#6c7086", "green": "#a6e3a1",
         "red": "#f38ba8", "purple": "#cba6f7"}
    c.update(colors or {})
    win = tk.Toplevel(master)
    win.title(TITLE)
    win.configure(bg=c["bg"])
    win.geometry("640x360")
    head = tk.Label(win, text=f"⬆ {TITLE}…", bg=c["bg"], fg=c["purple"], font=("Segoe UI", 10, "bold"), anchor="w")
    head.pack(fill=tk.X, padx=10, pady=(8, 4))
    box = tk.Text(win, bg=c["surface"], fg=c["text"], relief="flat", font=("Consolas", 9), wrap="word",
                  insertbackground=c["text"], height=14)
    box.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 6))
    close = tk.Button(win, text="Закрыть", state=tk.DISABLED, command=win.destroy, relief="flat",
                      bg=c["surface"], fg=c["text"], activebackground=c["surface"], padx=14)
    close.pack(anchor="e", padx=10, pady=(0, 8))
    _make_modal(win, master)

    def add(line: str) -> None:
        def put():
            try:
                box.insert(tk.END, line + "\n")
                box.see(tk.END)
            except tk.TclError:
                pass
        try:
            win.after(0, put)
        except (tk.TclError, RuntimeError):
            pass

    def finish(res: Result) -> None:
        try:
            head.configure(text=("✓ " if res.ok else "✗ ") + TITLE + (": готово" if res.ok else ": ошибка"),
                           fg=c["green"] if res.ok else c["red"])
            box.insert(tk.END, "\n" + "\n".join(res.lines) + "\n")
            box.see(tk.END)
            close.configure(state=tk.NORMAL)
            tick(AUTO_CLOSE_S)
        except tk.TclError:
            pass
        if on_done is not None:
            on_done(res)

    def tick(left: int) -> None:
        """After the result: «Закрыть (N)» counts down, the window closes itself at 0."""
        try:
            if left <= 0:
                win.destroy()
                return
            close.configure(text=f"Закрыть ({left})")
            win.after(1000, lambda: tick(left - 1))
        except tk.TclError:
            pass

    def work():
        try:
            res = update(pids, add, data=data)
        except Exception as e:                       # never leave the window hanging
            res = Result(ok=False, lines=[f"Ошибка: {e}"])
        try:
            win.after(0, lambda: finish(res))
        except (tk.TclError, RuntimeError):
            pass
    threading.Thread(target=work, daemon=True, name="wsl-gui-update").start()
    return win
