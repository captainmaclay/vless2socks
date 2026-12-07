#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tails of a deleted SystemProfile N (SYSTEM_PROFILE_SPEC.md 7.8, 23): everything on disk that belongs to
Profile-N by its service number N. Found, backed up, removed and checked again in the background, so the
number N can be given to a new SystemProfile without anything of the old one left over.

    scan(pid)       - what is left of Profile-N (Windows and WSL), [] = clean
    run(pid)        - backup + remove what can be removed automatically, then scan again
    quick_scan(pid) - cheap Windows-only check used before a number is given out

What cannot be removed (in use, access denied, WSL unreachable, a part this module never removes by itself)
is a "tail": it is written to the tails log (TAILS_LOG) with what it is and why it stayed, and the number N
stays locked (system_profiles.json -> retired) until a later check finds nothing.

CLI (for an agent following the cleanup prompt; the GUI owns system_profiles.json):
    python profile_tails.py --scan N            # list the tails of Profile-N, change nothing
    python profile_tails.py --clean N --yes     # backup + remove + scan again, append to the tails log
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Optional

import system_profiles as sp
from vless2socks.paths import APP_DIR

MOD_DIR = Path(__file__).resolve().parent


def _default_backup_root() -> Path:
    try:
        import backup_manager
        base = getattr(backup_manager, "DEFAULT_BACKUP_DIR", None)
        if base:
            return Path(base) / "profiles"
    except Exception:
        pass
    return sp.USER_HOME / "Documents" / "VlessBackups" / "profiles"


TAILS_LOG = APP_DIR / "logs" / "profile_tails.log"
BACKUP_ROOT = _default_backup_root()
PROXY_DIRS: Optional[tuple] = None   # None = (system_profiles.CLI_BAT_DIR, <project>\proxys), read at call time
SKILLS_SOURCES = Path(r"C:\myFiles\mainSkill-claude\sources.json")
_PRIMARY_CLEANUP_PROMPT = APP_DIR / "new_claude" / "prompts" / "profile_tails_cleanup_prompt.md"
_BUNDLED_CLEANUP_PROMPT = MOD_DIR / "prompts" / "profile_tails_cleanup_prompt.md"
CLEANUP_PROMPT = _PRIMARY_CLEANUP_PROMPT if _PRIMARY_CLEANUP_PROMPT.exists() else (
    _BUNDLED_CLEANUP_PROMPT if _BUNDLED_CLEANUP_PROMPT.exists() else _PRIMARY_CLEANUP_PROMPT
)
NEW_CLAUDE = APP_DIR / "new_claude"
WSL_ENABLED = True                 # tests switch WSL off

# kinds of tails; auto = removed by run(), manual = only reported (the prompt tells how to remove safely)
KINDS = {
    "running": "процессы набора N запущены",
    "win_profile": "профиль CLI Windows (%USERPROFILE%\\.claude-N: токены, история, сессии)",
    "win_workdir": "рабочая папка CLI (C:\\Vendor-C-Profiles\\Cli-Profile-N)",
    "agy_home": "дом Antigravity CLI (%USERPROFILE%\\.agy-N: ~/.gemini и сохранённый вход agy профиля)",
    "agy_workdir": "рабочая папка agy (C:\\Vendor-C-Profiles\\Agy-Profile-N)",
    "credential":"токен в Диспетчере учётных данных Windows (Claude Code-credentials-*)",
    "bat": "батник набора N (C:\\MyFiles\\Proxy, proxys)",
    "vbs": "VBS-лаунчер GUI N (C:\\MyFiles\\herdrCenter)",
    "shortcut": "ярлык набора N (Рабочий стол, Proxy\\ink, proxys\\ink)",
    "skills": "регистрация ~/.claude-N в claude_homes (mainSkill-claude\\sources.json)",
    "wsl_launcher": "лаунчер WSL (/usr/local/bin/claude-gui-N, claude-cli-N)",
    "wsl_home": "домашний каталог WSL (/home/<user>/.claude-N: Claude Desktop, keyring, Chrome-профиль)",
    "wsl_workdir": "рабочая папка WSL CLI (/home/<user>/WslCli-Profile-N)",
    "wsl_run": "runtime-каталог WSL (/run/user/<uid>/claude-N)",
    "wsl_unreachable": "WSL не ответил - его часть не проверена",
}


def _tail(kind: str, path: str, note: str = "", side: str = "windows") -> dict[str, Any]:
    return {"kind": kind, "path": str(path), "note": note, "side": side}


def _num_re(pid: int) -> re.Pattern:
    """'.claude-N' / 'Profile-N' / '_N.' not followed by another digit (7 must not match 17 or 70)."""
    return re.compile(rf"(\.claude-{pid}|Profile-{pid}|claude_gui_{pid}|WslCli_{pid}|GUI_{pid})(?!\d)", re.I)


# ── Windows ──────────────────────────────────────────────────

def _scan_shortcuts_fallback() -> list[dict[str, Any]]:
    """Self-contained shortcut scanner when APP_DIR/new_claude/remove_vendor_c_socket.py is absent."""
    dirs = [
        str(sp.USER_HOME / "Desktop"),
        str(sp.CLI_BAT_DIR / "ink"),
        str(sp.CLI_BAT_DIR),
        str(APP_DIR / "proxys" / "ink"),
        str(APP_DIR / "proxys"),
    ]
    ps_dirs = ", ".join("'" + d.replace("'", "''") + "'" for d in dirs)
    ps = (
        "[Console]::OutputEncoding = [Text.Encoding]::UTF8\n"
        "$w = New-Object -ComObject WScript.Shell\n"
        f"$dirs = @({ps_dirs})\n"
        "$r = foreach ($d in $dirs) { if (Test-Path -LiteralPath $d) {\n"
        "    Get-ChildItem -LiteralPath $d -Filter *.lnk -File | ForEach-Object {\n"
        "        $s = $w.CreateShortcut($_.FullName)\n"
        "        [pscustomobject]@{ path = $_.FullName; target = $s.TargetPath; args = $s.Arguments; icon = $s.IconLocation } } } }\n"
        "ConvertTo-Json -Compress -InputObject @($r)\n"
    )
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        text = r.stdout.decode("utf-8", "replace").strip()
        if not text:
            return []
        parsed = json.loads(text)
        return parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
    except (OSError, ValueError, subprocess.SubprocessError):
        return []


def _scan_shortcuts() -> list[dict[str, Any]]:
    if NEW_CLAUDE.is_dir():
        if str(NEW_CLAUDE) not in sys.path:
            sys.path.insert(0, str(NEW_CLAUDE))
        try:
            import remove_vendor_c_socket as rm
            return rm.scan_shortcuts()
        except ImportError:
            pass
    return _scan_shortcuts_fallback()


def _credentials_fallback(profile: Path) -> list[str]:
    """Windows Credential Manager keys 'Claude Code-credentials-<sha256(config dir)[:8]>' of this profile."""
    prof = str(profile)
    variants = {prof, prof.lower(), prof.replace("\\", "/"), prof.lower().replace("\\", "/")}
    hashes = {hashlib.sha256(v.encode("utf-8")).hexdigest()[:8] for v in variants}
    out = subprocess.run(["cmdkey", "/list"], capture_output=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.decode("utf-8", "replace")
    return [m.group(1) for m in re.finditer(r"target=(Claude Code-credentials-([0-9a-f]{8}))", out)
            if m.group(2) in hashes]


def _credentials(profile: Path) -> list[str]:
    if NEW_CLAUDE.is_dir():
        if str(NEW_CLAUDE) not in sys.path:
            sys.path.insert(0, str(NEW_CLAUDE))
        try:
            import remove_vendor_c_socket as rm
            return rm.credential_targets(str(profile))
        except ImportError:
            pass
        except (OSError, subprocess.SubprocessError):
            return []
    try:
        return _credentials_fallback(profile)
    except (OSError, subprocess.SubprocessError):
        return []


def _unregister_skills_fallback(profile_dir: str) -> bool:
    if not SKILLS_SOURCES.exists():
        return False
    entry = "~/" + os.path.basename(profile_dir)
    text = SKILLS_SOURCES.read_text(encoding="utf-8")
    cfg = json.loads(text)
    if entry not in cfg.get("claude_homes", []):
        return False
    homes = [h for h in cfg["claude_homes"] if h != entry]
    tools_dir = SKILLS_SOURCES.parent / "tools"
    if tools_dir.is_dir():
        if str(tools_dir) not in sys.path:
            sys.path.insert(0, str(tools_dir))
        try:
            from add_profile import rewrite_homes
            new_text = rewrite_homes(text, homes)
            if new_text is not None and json.loads(new_text)["claude_homes"] == homes:
                SKILLS_SOURCES.write_text(new_text, encoding="utf-8")
                return True
        except Exception:
            pass
    cfg["claude_homes"] = homes
    SKILLS_SOURCES.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return True


def _set_bats(pid: int) -> list[Path]:
    """Bats of set N: by name (GUI / WSL CLI) and by content (CLI bats are named by port, they hold .claude-N)."""
    rx = _num_re(pid)
    names = {f"Vendor_C_WslCli_{pid}.bat", f"Vendor_C_GUI_{pid}.bat", f"Claude_GUI_{pid}.bat"}
    found = []
    for d in (PROXY_DIRS or (sp.CLI_BAT_DIR, APP_DIR / "proxys")):
        d = Path(d)
        if not d.is_dir():
            continue
        for f in d.glob("*.bat"):
            if f.name in names:
                found.append(f)
            elif re.fullmatch(r"(Vendor_C|Claude)_(Socket|GUI_Socket)_\d+\.bat", f.name, re.I):
                try:
                    if rx.search(f.read_text(encoding="utf-8", errors="replace")):
                        found.append(f)
                except OSError:
                    pass
    return found


def quick_scan(pid: int) -> list[dict[str, Any]]:
    """Cheap Windows-only check (no PowerShell, no WSL): before a number is given to a new SystemProfile."""
    pid = int(pid)
    out = []
    for kind, path in (("win_profile", sp.USER_HOME / f".claude-{pid}"),
                       ("win_workdir", sp.cli_workdir(pid)),
                       ("agy_home", sp.agy_home(pid)),
                       ("agy_workdir", sp.agy_workdir(pid)),
                       ("vbs", sp.GUI_VBS_DIR / f"run_claude_gui_{pid}.vbs")):
        if path.exists():
            out.append(_tail(kind, path))
    out += [_tail("bat", b) for b in _set_bats(pid)]
    return out


def _skills_registered(pid: int) -> bool:
    try:
        cfg = json.loads(SKILLS_SOURCES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return f"~/.claude-{pid}" in (cfg.get("claude_homes") or [])


def scan_windows(pid: int, shortcuts: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    pid = int(pid)
    out = quick_scan(pid)
    profile = sp.USER_HOME / f".claude-{pid}"
    for target in (_credentials(profile) if profile.exists() else []):
        out.append(_tail("credential", target))
    if _skills_registered(pid):
        out.append(_tail("skills", f"~/.claude-{pid}"))
    rx = _num_re(pid)
    bat_names = {b.name.lower() for b in _set_bats(pid)}
    for s in (shortcuts if shortcuts is not None else _scan_shortcuts()):
        ref = f"{s.get('target') or ''} {s.get('args') or ''}"
        base = os.path.basename((s.get("target") or "")).lower()
        if rx.search(ref) or base in bat_names:
            out.append(_tail("shortcut", s["path"]))
    return out


# ── WSL ──────────────────────────────────────────────────────

def _fallback_default_distro() -> str:
    try:
        out = subprocess.check_output(["wsl.exe", "-l", "-q"], text=True, errors="ignore",
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        distros = [line.strip().replace("\x00", "") for line in out.splitlines() if line.strip().replace("\x00", "")]
        for pref in ("Ubuntu-24.04", "Ubuntu"):
            if pref in distros:
                return pref
        if distros:
            return distros[0]
    except Exception:
        pass
    return "Ubuntu-24.04"


def _fallback_wsl_user(distro: str) -> str:
    try:
        user = subprocess.check_output(
            ["wsl.exe", "-d", distro, "bash", "-c", "id -un 1000 2>/dev/null || whoami"],
            text=True, errors="ignore", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).strip()
        if user and user != "root":
            return user
    except Exception:
        pass
    return "ubuntu"


def _wsl_params(pid: int) -> tuple[str, str]:
    conf = sp.gui_launcher_settings(pid)
    if conf.get("DISTRO") and conf.get("WSL_USER"):
        return conf["DISTRO"], conf["WSL_USER"]
    get_default_distro = _fallback_default_distro
    get_wsl_user = _fallback_wsl_user
    if NEW_CLAUDE.is_dir():
        if str(NEW_CLAUDE) not in sys.path:
            sys.path.insert(0, str(NEW_CLAUDE))
        try:
            from add_vendor_c_gui_instance import get_default_distro as _gd, get_wsl_user as _gu
            get_default_distro, get_wsl_user = _gd, _gu
        except ImportError:
            pass
    distro = conf.get("DISTRO") or get_default_distro()
    return distro, conf.get("WSL_USER") or get_wsl_user(distro)


def _wsl(distro: str, script: str, timeout: float = 60.0) -> tuple[int, str]:
    r = subprocess.run(["wsl.exe", "-d", distro, "-u", "root", "--", "bash", "-s"], input=script.encode("utf-8"),
                       capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode, r.stdout.decode("utf-8", "replace")


def scan_wsl(pid: int) -> list[dict[str, Any]]:
    if not WSL_ENABLED:
        return []
    pid = int(pid)
    try:
        distro, user = _wsl_params(pid)
        code, out = _wsl(distro, f"""
U='{user}'; ID={pid}; UIDN=$(id -u "$U" 2>/dev/null || echo 1000)
for k in wsl_launcher:/usr/local/bin/claude-gui-$ID wsl_launcher:/usr/local/bin/claude-cli-$ID \\
         wsl_home:/home/$U/.claude-$ID wsl_workdir:/home/$U/WslCli-Profile-$ID wsl_run:/run/user/$UIDN/claude-$ID; do
  [ -e "${{k#*:}}" ] && echo "T ${{k%%:*}} ${{k#*:}}"
done
ps -eo pid=,args= | grep -E -- "(--user-data-dir=|--database=)/home/[^/ ]+/\\.claude-$ID/|/usr/local/bin/claude-(gui|cli)-$ID( |$)" \\
  | grep -v grep | cut -c1-140 | sed 's/^/P /'
true
""")
    except (OSError, subprocess.SubprocessError, ImportError) as e:
        return [_tail("wsl_unreachable", "wsl.exe", f"{type(e).__name__}: {e}", side="wsl")]
    if code != 0:
        return [_tail("wsl_unreachable", "wsl.exe", f"exit {code}", side="wsl")]
    tails = []
    for line in out.splitlines():
        if line.startswith("T "):
            _t, kind, path = line.split(" ", 2)
            tails.append(_tail(kind, path, side="wsl"))
        elif line.startswith("P "):
            tails.append(_tail("running", line[2:].strip(), "WSL", side="wsl"))
    return tails


def scan(pid: int, shortcuts: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """Everything left of Profile-N; [] = clean, the number can be given out again."""
    return scan_windows(pid, shortcuts) + scan_wsl(pid)


# ── removal ──────────────────────────────────────────────────

def _move_to(backup: Path, path: Path) -> None:
    backup.mkdir(parents=True, exist_ok=True)
    dst = backup / path.name
    if path.is_dir():
        shutil.move(str(path), str(dst))         # same volume: a rename - fails while a process holds the folder
    else:
        shutil.copy2(str(path), str(dst))
        path.unlink()


def _clean_windows(pid: int, tails: list[dict[str, Any]], backup: Path) -> list[dict[str, Any]]:
    failed = []
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for tl in tails:
        by_kind.setdefault(tl["kind"], []).append(tl)
    # credentials before the profile moves: their key is a hash of the profile path
    for tl in by_kind.get("credential", []):
        r = subprocess.run(["cmdkey", f"/delete:{tl['path']}"], capture_output=True)
        if r.returncode != 0:
            failed.append({**tl, "note": f"cmdkey exit {r.returncode}"})
    for kind in ("win_profile", "win_workdir", "agy_home", "agy_workdir", "bat", "vbs", "shortcut"):
        for tl in by_kind.get(kind, []):
            path = Path(tl["path"])
            if not path.exists():
                continue
            sub = backup / ("shortcuts" if kind == "shortcut" else "launchers" if kind in ("bat", "vbs") else "")
            try:
                _move_to(sub, path)
            except OSError as e:
                failed.append({**tl, "note": f"{type(e).__name__}: {e.strerror or e} (занят процессом или нет доступа)"})
    for tl in by_kind.get("skills", []):
        try:
            profile_dir = str(sp.USER_HOME / f".claude-{pid}")
            done = False
            if NEW_CLAUDE.is_dir():
                if str(NEW_CLAUDE) not in sys.path:
                    sys.path.insert(0, str(NEW_CLAUDE))
                try:
                    import remove_vendor_c_socket as rm
                    rm.SKILLS_SOURCES = str(SKILLS_SOURCES)
                    rm.unregister_skills(profile_dir)
                    done = True
                except ImportError:
                    pass
            if not done:
                _unregister_skills_fallback(profile_dir)
        except Exception as e:                          # a foreign file layout: left for the prompt
            failed.append({**tl, "note": f"{type(e).__name__}: {e}"})
    return failed


def _clean_wsl(pid: int, tails: list[dict[str, Any]], backup: Path) -> list[dict[str, Any]]:
    paths = [tl["path"] for tl in tails if tl["side"] == "wsl" and tl["kind"].startswith("wsl_")
             and tl["kind"] != "wsl_unreachable"]
    if not paths or not WSL_ENABLED:
        return []
    allowed = re.compile(rf"^(/usr/local/bin/claude-(gui|cli)-{pid}|/home/[^/]+/(\.claude-{pid}|WslCli-Profile-{pid})"
                         rf"|/run/user/\d+/claude-{pid})$")
    bad = [p for p in paths if not allowed.match(p)]
    if bad:                                              # never rm -rf anything not of Profile-N
        return [_tail("wsl_home", p, "путь не по шаблону Profile-N - не удаляю", side="wsl") for p in bad]
    try:
        distro, user = _wsl_params(pid)
        backup.mkdir(parents=True, exist_ok=True)
        mnt = subprocess.check_output(["wsl.exe", "-d", distro, "wslpath", "-u", str(backup).replace("\\", "/")],
                                      text=True, timeout=30).strip()
        keep = [p for p in paths if p.startswith(f"/home/{user}/")]
        rels = " ".join(f"'{p[len('/home/' + user + '/'):]}'" for p in keep)
        tar = (f"cd /home/{user} && tar -czf '{mnt}/wsl_home.tar.gz' --exclude='*/Cache' --exclude='*/Code Cache' "
               f"--exclude='*/GPUCache' --exclude='*/CacheStorage' {rels} 2>/dev/null; echo TAR=$?") if keep else "echo TAR=0"
        code, out = _wsl(distro, tar, timeout=600)
        if "TAR=0" not in out and "TAR=1" not in out:     # 1 = a file changed while read: fine for a stopped set
            return [_tail(k, p, f"бэкап WSL не удался ({out.strip()[-120:]}) - ничего в WSL не удалено", side="wsl")
                    for k, p in ((tl["kind"], tl["path"]) for tl in tails if tl["path"] in paths)]
        quoted = " ".join(f"'{p}'" for p in paths)
        _wsl(distro, f"rm -rf {quoted}; true")
    except (OSError, subprocess.SubprocessError, ImportError) as e:
        return [_tail("wsl_unreachable", "wsl.exe", f"{type(e).__name__}: {e}", side="wsl")]
    return []


def run(pid: int, clean: bool = True, say: Callable[[str], None] = lambda m: None,
        shortcuts: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """Backup + remove the tails of Profile-N (when clean), then scan again. Result:
    {"state": "clean" | "busy" | "stuck", "tails": [left], "failed": [why], "backup": path or ""}.
    Running processes of set N: nothing is touched (state busy)."""
    pid = int(pid)
    cur = os.path.normcase(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR", "") or "-"))
    tails = scan(pid, shortcuts)
    running = [tl for tl in tails if tl["kind"] == "running"]
    if os.path.normcase(str(sp.USER_HOME / f".claude-{pid}")) == cur:
        running.append(_tail("running", str(sp.USER_HOME / f".claude-{pid}"), "это профиль самого процесса очистки"))
    backup_dir = ""
    failed: list[dict[str, Any]] = []
    if clean and tails and not running:
        backup = BACKUP_ROOT / f"Profile-{pid}_{time.strftime('%Y%m%d-%H%M%S')}"
        say(f"🧹 [SystemProfile] Profile-{pid}: removing {len(tails)} tail(s), backup {backup}")
        failed = _clean_windows(pid, tails, backup) + _clean_wsl(pid, tails, backup)
        backup_dir = str(backup) if backup.exists() else ""
        tails = scan(pid, shortcuts)
    notes = {(f["kind"], f["path"]): f["note"] for f in failed}
    for tl in tails:
        tl["note"] = notes.get((tl["kind"], tl["path"]), tl["note"]) or tl["note"]
    state = "clean" if not tails else "busy" if running else "stuck"
    return {"state": state, "tails": tails, "failed": failed, "backup": backup_dir, "checked_at": int(time.time())}


# ── tails log ────────────────────────────────────────────────

def log_result(pid: int, result: dict[str, Any], reason: str = "") -> None:
    """Append a readable block to the tails log: what is left of Profile-N and why (SPEC 23.4)."""
    if result["state"] == "clean" and not result.get("backup"):
        return
    TAILS_LOG.parent.mkdir(parents=True, exist_ok=True)
    when = time.strftime("%d.%m.%Y %H:%M:%S", time.localtime(result.get("checked_at") or time.time()))
    lines = [f"=== {when} Profile-{pid}: {result['state']}" + (f" ({reason})" if reason else "")]
    if result.get("backup"):
        lines.append(f"  бэкап: {result['backup']}")
    if result["state"] == "clean":
        lines.append(f"  хвостов нет - номер {pid} свободен")
    for tl in result["tails"]:
        lines.append(f"  - [{tl['kind']}] {tl['path']}")
        lines.append(f"      что это: {KINDS.get(tl['kind'], tl['kind'])}")
        if tl.get("note"):
            lines.append(f"      почему осталось: {tl['note']}")
    with open(TAILS_LOG, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n\n")


def read_log(max_lines: int = 400) -> str:
    try:
        lines = TAILS_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-max_lines:])


def cleanup_prompt(retired: list[dict[str, Any]], now: Optional[str] = None) -> str:
    """The prompt for a model to remove the tails safely (Options -> Advanced), from the template."""
    try:
        text = CLEANUP_PROMPT.read_text(encoding="utf-8")
    except OSError:
        return ""
    text = text.split(sp.REPIN_TEMPLATE_CUT, 1)[-1].lstrip("\n")
    stuck = []
    for r in retired:
        stuck.append(f"- Profile-{r['id']}: {r.get('state')}, хвостов: {len(r.get('tails') or [])}")
        for tl in (r.get("tails") or [])[:30]:
            stuck.append(f"    [{tl['kind']}] {tl['path']}" + (f" - {tl['note']}" if tl.get("note") else ""))
    values = {
        "LOG_PATH": str(TAILS_LOG), "SPEC_PATH": str(APP_DIR / "SYSTEM_PROFILE_SPEC.md"),
        "PROJECT_DIR": str(APP_DIR), "BACKUP_ROOT": str(BACKUP_ROOT),
        "STUCK_LIST": "\n".join(stuck) or "- (сейчас заблокированных номеров нет)",
        "DATE": now or time.strftime("%d.%m.%Y %H:%M"),
    }
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    return text


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Tails of a deleted SystemProfile N (SYSTEM_PROFILE_SPEC.md 23).")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--scan", type=int, metavar="N", help="list the tails of Profile-N, change nothing")
    g.add_argument("--clean", type=int, metavar="N", help="backup + remove + scan again")
    g.add_argument("--inventory", type=int, metavar="N",
                   help="parts of an EXISTING Profile-N that its deletion removes (SPEC 7.10), change nothing")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    if a.inventory is not None:
        pid = a.inventory
        if pid not in {p["id"] for p in sp.load()["profiles"]}:
            raise SystemExit(f"[STOP] Profile-{pid} does not exist - use --scan {pid} for its tails")
        parts = scan(pid)
        for tl in parts:
            print(f"[{tl['kind']}] {tl['path']}" + (f" - {tl['note']}" if tl["note"] else ""))
        print(f"[=] Profile-{pid} (exists): {len(parts)} part(s) to remove on delete, backup to {BACKUP_ROOT}")
        return
    pid = a.scan if a.scan is not None else a.clean
    live = {p["id"] for p in sp.load()["profiles"]}
    if pid in live:
        raise SystemExit(f"[STOP] Profile-{pid} exists - its parts are not tails")
    if a.scan is not None:
        tails = scan(pid)
        for tl in tails:
            print(f"[{tl['kind']}] {tl['path']}" + (f" - {tl['note']}" if tl["note"] else ""))
        print(f"[=] Profile-{pid}: {'clean' if not tails else f'{len(tails)} tail(s)'}")
        return
    if not a.yes and input(f"Backup and remove the tails of Profile-{pid}? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("cancelled")
    res = run(pid, say=print)
    log_result(pid, res, "cli")
    for tl in res["tails"]:
        print(f"[left] [{tl['kind']}] {tl['path']}" + (f" - {tl['note']}" if tl["note"] else ""))
    print(f"[=] Profile-{pid}: {res['state']}" + (f", backup {res['backup']}" if res["backup"] else ""))
    print("The GUI releases the number on its next check (Options -> Advanced -> Check again, or restart).")


if __name__ == "__main__":
    main()
