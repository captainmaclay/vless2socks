#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Clean removal of everything one socket owns: the Vendor C Code CLI instance on Windows (CLI_<port>)
and the Vendor C Desktop GUI instance in WSL (GUI_<port>) together with its Google Chrome profile(s).
(SystemProfile sets: {L}_CLI / {L}_GUI / {L}_WSL_CLI - shortcuts are found by target, names do not matter.)

Removes only what add_vendor_c_cli_instance.py / add_vendor_c_gui_instance.py created for this socket.
Never touches shared parts (wsl-browser-open, claude-desktop handler, Chrome policy, icons),
the vless2socks node of the socket itself, Chrome_Socket_<port> (Windows Chrome) or the CLI work folder
(the cd /d folder of its launcher: C:\\Vendor-C-Profiles\\Cli-Profile-N for a SystemProfile set,
Downloads\\Vendor_C_<port> otherwise; kept unless --purge-workdir).

Usage:
    python remove_vendor_c_socket.py --port 1019 --dry-run      # inventory and plan only
    python remove_vendor_c_socket.py --port 1019 --yes          # remove (backup first)
    python remove_vendor_c_socket.py --port 1019 --part gui --yes --no-backup
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ_DIR = os.path.dirname(HERE)
PROXY_DIR = r"C:\MyFiles\Proxy"
PROXYS_REPO = os.path.join(PROJ_DIR, "proxys")
HERDR_DIR = r"C:\MyFiles\herdrCenter"
SKILLS_SOURCES = r"C:\myFiles\mainSkill-claude\sources.json"
USER_HOME = os.environ.get("USERPROFILE") or os.path.expanduser("~")
BACKUP_ROOT = os.path.join(USER_HOME, "Documents", "VlessBackups", "sockets")

sys.path.insert(0, HERE)
from add_vendor_c_gui_instance import get_default_distro, get_wsl_user  # noqa: E402

ID_RE = r"[A-Za-z0-9_-]+"


def run_wsl(distro, script, check=False):
    """Runs a bash script as root inside WSL (script goes through stdin, no quoting problems)."""
    r = subprocess.run(["wsl.exe", "-d", distro, "-u", "root", "--", "bash", "-s"],
                       input=script.replace("\r", "").encode("utf-8"), capture_output=True)
    out = r.stdout.decode("utf-8", "replace")
    if check and r.returncode:
        raise RuntimeError(f"WSL script failed ({r.returncode}): {r.stderr.decode('utf-8', 'replace')}")
    return r.returncode, out


def scan_shortcuts():
    """All .lnk in the places the add_* scripts write to (plus repo/Proxy roots for legacy ones)."""
    ps = r"""
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$w = New-Object -ComObject WScript.Shell
$dirs = @([Environment]::GetFolderPath('Desktop'), 'C:\MyFiles\Proxy\ink', 'C:\MyFiles\Proxy',
          'C:\proj\vless2socks\proxys\ink', 'C:\proj\vless2socks\proxys')
$r = foreach ($d in $dirs) { if (Test-Path -LiteralPath $d) {
    Get-ChildItem -LiteralPath $d -Filter *.lnk -File | ForEach-Object {
        $s = $w.CreateShortcut($_.FullName)
        [pscustomobject]@{ path = $_.FullName; target = $s.TargetPath; args = $s.Arguments; icon = $s.IconLocation } } } }
ConvertTo-Json -Compress -InputObject @($r)
"""
    r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], capture_output=True)
    text = r.stdout.decode("utf-8", "replace").strip()
    return json.loads(text) if text else []


def icon_color(icon_location, gui):
    """claude_<color>.ico -> color; plain claude.ico of a GUI shortcut -> terracotta."""
    name = os.path.basename((icon_location or "").split(",")[0]).lower()
    m = re.fullmatch(r"claude_([a-z]+)\.ico", name)
    if m:
        return m.group(1)
    return "terracotta" if gui and name == "claude.ico" else None


def wsl_inventory(distro, wsl_user, port):
    script = f"""
P={port}; U={wsl_user}
for f in /usr/local/bin/claude-gui-*; do
    [[ "$f" =~ /claude-gui-{ID_RE}$ ]] || continue
    grep -qF -- "--proxy-server=\\"socks5://127.0.0.1:$P\\"" "$f" || continue
    echo "LAUNCHER=$f"
    grep -m1 -E '^export HOME=' "$f" | sed 's/^export HOME=/HOME=/; s/"//g'
done
[ -d "/home/$U/.config/google-chrome-proxy-$P" ] && echo "STRAY_CHROME=/home/$U/.config/google-chrome-proxy-$P"
grep -lx "$P" /tmp/claude-sso-routes/nonce-* 2>/dev/null | sed 's/^/SSO=/'
true
"""
    _, out = run_wsl(distro, script)
    inv = {"launchers": [], "homes": [], "stray_chrome": None, "sso": []}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k == "LAUNCHER":
            inv["launchers"].append(v)
        elif k == "HOME":
            inv["homes"].append(v)
        elif k == "STRAY_CHROME":
            inv["stray_chrome"] = v
        elif k == "SSO":
            inv["sso"].append(v)
    return inv


def wsl_home_details(distro, home, instance_id, wsl_user):
    """Existing pieces of a GUI instance: home, Chrome profiles, runtime dir, running processes."""
    script = f"""
H='{home}'; ID='{instance_id}'; U={wsl_user}; UIDN=$(id -u $U)
[ -d "$H" ] && echo "HOME_DIR=$H"
ls -d "$H"/.config/google-chrome-proxy-* "$H"/.config/google-chrome-profile-* 2>/dev/null | sed 's/^/CHROME=/'
[ -d "/run/user/$UIDN/claude-$ID" ] && echo "RUN_DIR=/run/user/$UIDN/claude-$ID"
ps -eo pid=,args= | grep -E -- "(--user-data-dir=|--database=)$H/|/usr/local/bin/claude-gui-$ID( |$)" | grep -v grep | sed 's/^ */PROC=/' | cut -c1-160
[ "$ID" = 1 ] && cmp -s /usr/local/bin/claude-gui /usr/local/bin/claude-gui-1 && echo "ALIAS=/usr/local/bin/claude-gui"
true
"""
    _, out = run_wsl(distro, script)
    d = {"home_dir": None, "chrome": [], "run_dir": None, "procs": [], "alias": None}
    for line in out.splitlines():
        k, _, v = line.partition("=")
        if k == "HOME_DIR":
            d["home_dir"] = v
        elif k == "CHROME":
            d["chrome"].append(v)
        elif k == "RUN_DIR":
            d["run_dir"] = v
        elif k == "PROC":
            d["procs"].append(v)
        elif k == "ALIAS":
            d["alias"] = v
    return d


def parse_cli_bat(port):
    """CLAUDE_CONFIG_DIR and work folder from Vendor_C_Socket_<port>.bat (or the legacy Claude_Socket_<port>.bat)."""
    for name in (f"Vendor_C_Socket_{port}.bat", f"Claude_Socket_{port}.bat"):
        for base in (PROXY_DIR, PROXYS_REPO):
            p = os.path.join(base, name)
            if os.path.exists(p):
                text = open(p, encoding="utf-8", errors="replace").read()
                cfg = re.search(r"^set CLAUDE_CONFIG_DIR=(.+?)\s*$", text, re.M)
                wd = re.search(r'^cd /d "(.+?)"\s*$', text, re.M)
                return (cfg.group(1) if cfg else None), (wd.group(1) if wd else None)
    return None, None


def build_inventory(port, part="both", id_hint=None, distro=None):
    """Everything the socket owns, plus the parameters needed to install it again."""
    distro = distro or get_default_distro()
    wsl_user = get_wsl_user(distro)
    inv = {"port": port, "distro": distro, "wsl_user": wsl_user, "id": None, "errors": [],
           "cli": {"files": [], "shortcuts": [], "profile": None, "workdir": None, "color": None, "name": None},
           "gui": {"files": [], "shortcuts": [], "launchers": [], "home": None, "details": None,
                   "stray_chrome": None, "sso": [], "color": None, "name": None}}

    ids = set()
    cfg_dir, workdir = parse_cli_bat(port)
    if cfg_dir:
        m = re.search(rf"\\\.claude-({ID_RE})$", cfg_dir)
        if m:
            ids.add(m.group(1))
        inv["cli"]["profile"], inv["cli"]["workdir"] = cfg_dir, workdir

    w = wsl_inventory(distro, wsl_user, port)
    for launcher, home in zip(w["launchers"], w["homes"]):
        ids.add(launcher.rsplit("claude-gui-", 1)[1])
        inv["gui"]["home"] = home
    inv["gui"]["launchers"] = w["launchers"]
    inv["gui"]["stray_chrome"], inv["gui"]["sso"] = w["stray_chrome"], w["sso"]

    if id_hint:
        ids.add(str(id_hint))
    if len(ids) > 1:
        inv["errors"].append(f"socket {port} is bound to several ids {sorted(ids)} (CLI bat / WSL launchers / --id) - resolve by hand")
    if len(w["launchers"]) > 1:
        inv["errors"].append(f"several WSL launchers use socket {port}: {w['launchers']}")
    inv["id"] = next(iter(ids)) if len(ids) == 1 else None
    iid = inv["id"]

    if iid and not inv["gui"]["home"]:
        inv["gui"]["home"] = f"/home/{wsl_user}/.claude-{iid}"
    if inv["gui"]["home"] and not re.fullmatch(rf"/home/[^/]+/\.claude-{ID_RE}", inv["gui"]["home"]):
        inv["errors"].append(f"unexpected GUI home {inv['gui']['home']} - not removing it")
    if iid and not inv["cli"]["profile"]:
        cand = os.path.join(USER_HOME, f".claude-{iid}")
        inv["cli"]["profile"] = cand if os.path.isdir(cand) else None

    # Windows files of each part
    cli_names = [f"Vendor_C_Socket_{port}.bat", f"Claude_Socket_{port}.bat"]
    # WSL CLI Claude N (SYSTEM_PROFILE_SPEC.md 18) shares the WSL home of the GUI: it goes with the GUI part
    gui_names = [f"Claude_GUI_Socket_{port}.bat"] + ([f"Vendor_C_GUI_{iid}.bat", f"Claude_GUI_{iid}.bat",
                                                      f"Vendor_C_WslCli_{iid}.bat"] if iid else [])
    for key, names in (("cli", cli_names), ("gui", gui_names)):
        for n in names:
            for base in (PROXY_DIR, PROXYS_REPO):
                p = os.path.join(base, n)
                if os.path.exists(p):
                    inv[key]["files"].append(p)
    if iid:
        vbs = os.path.join(HERDR_DIR, f"run_claude_gui_{iid}.vbs")
        if os.path.exists(vbs):
            inv["gui"]["files"].append(vbs)

    # Shortcuts: matched by what they start, not by their (possibly custom) names
    cli_re = re.compile(rf"\\(Vendor_C|Claude)_Socket_{port}\.bat", re.I)
    gui_re = re.compile(rf"\\(run_claude_gui_{re.escape(iid)}\.vbs|(Vendor_C|Claude)_GUI_{re.escape(iid)}\.bat|Vendor_C_WslCli_{re.escape(iid)}\.bat|Claude_GUI_Socket_{port}\.bat)" if iid
                        else rf"\\Claude_GUI_Socket_{port}\.bat", re.I)
    for s in scan_shortcuts():
        ref = f"{s.get('target') or ''} {s.get('args') or ''}"
        for key, rx, gui in (("cli", cli_re, False), ("gui", gui_re, True)):
            if rx.search(ref):
                inv[key]["shortcuts"].append(s["path"])
                inv[key]["color"] = inv[key]["color"] or icon_color(s.get("icon"), gui)
                stem = os.path.splitext(os.path.basename(s["path"]))[0]
                default = f"{'GUI' if gui else 'CLI'}_{port}"
                if stem != default and not inv[key]["name"]:
                    inv[key]["name"] = stem

    if iid and inv["gui"]["home"]:
        inv["gui"]["details"] = wsl_home_details(distro, inv["gui"]["home"], iid, wsl_user)

    if part == "cli":
        inv["gui"] = None
    elif part == "gui":
        inv["cli"] = None
    return inv


def is_empty(inv):
    cli, gui = inv["cli"], inv["gui"]
    has_cli = bool(cli and (cli["files"] or cli["shortcuts"] or cli["profile"]))
    d = (gui or {}).get("details") or {}
    has_gui = bool(gui and (gui["files"] or gui["shortcuts"] or gui["launchers"] or gui["stray_chrome"]
                            or gui["sso"] or d.get("home_dir") or d.get("run_dir")))
    return not (has_cli or has_gui)


def print_plan(inv):
    print(f"=== Socket {inv['port']}: instance id {inv['id'] or '?'} (WSL {inv['distro']}, user {inv['wsl_user']}) ===")
    for e in inv["errors"]:
        print(f"[!] {e}")
    cli = inv["cli"]
    if cli is not None:
        print("CLI (Windows):")
        for p in cli["files"] + cli["shortcuts"]:
            print(f"  - {p}")
        if cli["profile"]:
            print(f"  - profile {cli['profile']} (tokens .credentials.json, history, sessions, settings)")
            print(f"  - skills registration ~/{os.path.basename(cli['profile'])} in {SKILLS_SOURCES}")
        print(f"  - account of the SystemProfile on :{inv['port']} -> not signed in (the SystemProfile itself stays)")
        if cli["workdir"]:
            print(f"  = kept: work folder {cli['workdir']} (--purge-workdir to remove)")
    gui = inv["gui"]
    if gui is not None:
        d = gui.get("details") or {}
        print("GUI (WSL + Windows launchers):")
        for p in gui["files"] + gui["shortcuts"] + gui["launchers"]:
            print(f"  - {p}")
        if d.get("alias"):
            print(f"  - {d['alias']} (copy of claude-gui-1)")
        if d.get("home_dir"):
            print(f"  - {d['home_dir']} (Claude profile, keyring, Chrome profiles: {', '.join(os.path.basename(c) for c in d['chrome']) or 'none yet'})")
        if d.get("run_dir"):
            print(f"  - {d['run_dir']}")
        if gui["stray_chrome"]:
            print(f"  - {gui['stray_chrome']} (Chrome profile of this socket outside the instance home)")
        for s in gui["sso"]:
            print(f"  - {s}")
        for p in d.get("procs", []):
            print(f"  ! running, will be stopped: {p}")
    print("Shared parts are kept: wsl-browser-open, claude-desktop handler, Chrome policy, icons, "
          f"Chrome_Socket_{inv['port']}, the vless2socks node of the socket.")


def credential_targets(profile):
    """Windows Credential Manager keys 'Claude Code-credentials-<sha256(config dir)[:8]>' of this profile, if any."""
    variants = {profile, profile.lower(), profile.replace("\\", "/"), profile.lower().replace("\\", "/")}
    hashes = {hashlib.sha256(v.encode("utf-8")).hexdigest()[:8] for v in variants}
    out = subprocess.run(["cmdkey", "/list"], capture_output=True).stdout.decode("utf-8", "replace")
    found = []
    for m in re.finditer(r"target=(Claude Code-credentials-([0-9a-f]{8}))", out):
        if m.group(2) in hashes:
            found.append(m.group(1))
    return found


def unregister_skills(profile_dir):
    if not os.path.exists(SKILLS_SOURCES):
        return False
    entry = "~/" + os.path.basename(profile_dir)
    text = open(SKILLS_SOURCES, encoding="utf-8").read()
    cfg = json.loads(text)
    if entry not in cfg.get("claude_homes", []):
        return False
    homes = [h for h in cfg["claude_homes"] if h != entry]
    sys.path.insert(0, os.path.join(os.path.dirname(SKILLS_SOURCES), "tools"))
    from add_profile import rewrite_homes   # the same layout-keeping rewrite add_profile.py registers with
    new_text = rewrite_homes(text, homes)
    if new_text is None or json.loads(new_text)["claude_homes"] != homes:
        print(f"[!] {SKILLS_SOURCES}: claude_homes not found as a plain list - remove {entry} by hand")
        return False
    with open(SKILLS_SOURCES, "w", encoding="utf-8") as f:
        f.write(new_text)
    return True


def clear_profile_email(port):
    """The CLI profile is gone: its SystemProfile (kept - it is the instance's identity) shows "not signed in".
    vendor_c_sync reads the (now missing) profile of the SystemProfile pinned to the port; no SystemProfile -
    nothing is written."""
    sys.path.insert(0, PROJ_DIR)
    sys.path.insert(0, os.path.join(PROJ_DIR, "mods", "profiles"))  # moved modules (stage 4)
    import vendor_c_accounts as vca
    vca.sync_vendor_c_account(port)


def remove_tree(path):
    def onerror(func, p, _):
        os.chmod(p, 0o700)
        func(p)
    shutil.rmtree(path, onerror=onerror)


def remove_socket(inv, backup=True, purge_workdir=False):
    port, iid, distro, wsl_user = inv["port"], inv["id"], inv["distro"], inv["wsl_user"]
    cli, gui = inv["cli"], inv["gui"]
    ts = time.strftime("%Y%m%d-%H%M%S")
    backup_dir = os.path.join(BACKUP_ROOT, f"socket_{port}_{ts}")

    # 1. The CLI profile must not be in use: rename first (fails while a CLI session holds files) - nothing changed yet
    cli_trash = None
    if cli and cli["profile"] and os.path.isdir(cli["profile"]):
        cli_trash = f"{cli['profile']}.removing-{ts}"
        try:
            os.rename(cli["profile"], cli_trash)
        except OSError as e:
            raise SystemExit(f"[STOP] {cli['profile']} is in use ({e}). Close CLI_{port} and run again - nothing was removed.")

    # 2. Stop the GUI instance and every Chrome of this socket/home
    d = (gui or {}).get("details") or {}
    home = gui["home"] if gui else None
    if gui and iid and home:
        run_wsl(distro, f"""
H='{home}'; ID='{iid}'; P={port}; U={wsl_user}; UIDN=$(id -u $U)
pkill -9 -f "/usr/local/bin/claude-gui-$ID( |$)"
pkill -9 -f "/usr/local/bin/claude-cli-$ID( |$)"
pkill -9 -f -- "$H/.local/share/claude/"
pkill -9 -f -- "--user-data-dir=$H/"
pkill -9 -f -- "--database=$H/"
pkill -9 -f -- "-socket /run/user/$UIDN/claude-$ID/"
pkill -9 -f -- "--user-data-dir=/home/$U/.config/google-chrome-proxy-$P( |$)"
sleep 1; true
""")

    # 3. Backup (Windows profile as zip, WSL home as tar.gz without browser caches)
    if backup and (cli_trash or d.get("home_dir") or (gui and gui["stray_chrome"])):
        os.makedirs(backup_dir, exist_ok=True)
        if cli_trash:
            shutil.make_archive(os.path.join(backup_dir, f"windows_{os.path.basename(cli['profile'])}"), "zip", cli_trash)
        wsl_items = [x for x in (d.get("home_dir"), gui and gui["stray_chrome"]) if x]
        if d.get("home_dir") and iid:                 # the WSL CLI work folder (SPEC 18), if any
            _code, out = run_wsl(distro, f"[ -d /home/{wsl_user}/WslCli-Profile-{iid} ] && echo YES")
            if "YES" in out:
                wsl_items.append(f"/home/{wsl_user}/WslCli-Profile-{iid}")
        if wsl_items:
            mnt = subprocess.check_output(["wsl.exe", "-d", distro, "wslpath", "-u", backup_dir.replace("\\", "/")],
                                          text=True).strip()
            rels = " ".join(f"'{x[len('/home/' + wsl_user + '/'):]}'" for x in wsl_items)
            code, out = run_wsl(distro, f"""
cd /home/{wsl_user} && tar -czf '{mnt}/wsl_home.tar.gz' \\
  --exclude='*/Cache' --exclude='*/Code Cache' --exclude='*/GPUCache' --exclude='*/CacheStorage' {rels} 2>&1 | grep -v 'socket ignored' ; echo "TAR=${{PIPESTATUS[0]}}"
""")
            if "TAR=0" not in out and "TAR=1" not in out:   # 1 = files changed while reading, fine for a stopped instance
                raise SystemExit(f"[STOP] WSL backup failed: {out.strip()} - nothing was removed in WSL"
                                 + (f"; restore the CLI profile: rename {cli_trash} back" if cli_trash else ""))
        print(f"[+] Backup: {backup_dir}")

    # 4. Windows: CLI
    if cli:
        for p in cli["files"] + cli["shortcuts"]:
            os.remove(p) if os.path.exists(p) else None
        if cli_trash:
            for target in credential_targets(cli["profile"]):
                subprocess.run(["cmdkey", f"/delete:{target}"], capture_output=True)
                print(f"[+] Credential Manager: removed {target}")
            remove_tree(cli_trash)
            if unregister_skills(cli["profile"]):
                print(f"[+] Skills: ~/{os.path.basename(cli['profile'])} removed from claude_homes (publish with the skills-push skill)")
        clear_profile_email(port)
        if purge_workdir and cli["workdir"] and os.path.isdir(cli["workdir"]):
            remove_tree(cli["workdir"])
        print(f"[+] CLI_{port} removed")

    # 5. Windows launchers of the GUI, then WSL
    if gui:
        for p in gui["files"] + gui["shortcuts"]:
            os.remove(p) if os.path.exists(p) else None
        if iid and home:
            run_wsl(distro, f"""
H='{home}'; ID='{iid}'; P={port}; U={wsl_user}; UIDN=$(id -u $U)
{'rm -f /usr/local/bin/claude-gui' if d.get('alias') else ''}
rm -f "/usr/local/bin/claude-gui-$ID" "/usr/local/bin/claude-cli-$ID"
rm -rf "$H" "/run/user/$UIDN/claude-$ID" "/home/$U/.config/google-chrome-proxy-$P" "/home/$U/WslCli-Profile-$ID"
grep -lx "$P" /tmp/claude-sso-routes/nonce-* 2>/dev/null | xargs -r rm -f
[ "$(cut -d' ' -f1 /tmp/claude-sso-routes/last 2>/dev/null)" = "$P" ] && rm -f /tmp/claude-sso-routes/last
true
""", check=True)
        elif gui["stray_chrome"]:
            run_wsl(distro, f"rm -rf '{gui['stray_chrome']}'", check=True)
        subprocess.run(["ie4uinit.exe", "-show"], capture_output=True)
        print(f"[+] GUI_{port} removed (launcher, WSL home with Chrome profiles, runtime dir, Windows launchers)")
    return backup_dir if backup else None


def main():
    ap = argparse.ArgumentParser(description="Clean removal of CLI_<port> (Windows) and GUI_<port> (WSL) with its Chrome profiles.")
    ap.add_argument("--port", type=int, required=True, help="SOCKS5 port of the instance, e.g. 1019")
    ap.add_argument("--id", help="instance id, only to confirm/resolve (normally taken from the CLI bat and the WSL launcher)")
    ap.add_argument("--part", choices=["both", "cli", "gui"], default="both")
    ap.add_argument("--distro", help="WSL distribution (auto-detected)")
    ap.add_argument("--dry-run", action="store_true", help="show inventory and plan, change nothing")
    ap.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    ap.add_argument("--no-backup", action="store_true", help="skip backup to Documents\\VlessBackups\\sockets")
    ap.add_argument("--purge-workdir", action="store_true", help="also remove the CLI work folder (cd /d of the launcher: Cli-Profile-N or Downloads\\Vendor_C_<port>)")
    ap.add_argument("--force-current", action="store_true", help="allow removing the profile of the running Claude session")
    a = ap.parse_args()

    inv = build_inventory(a.port, a.part, a.id, a.distro)
    print_plan(inv)
    if inv["errors"]:
        raise SystemExit("[STOP] fix the problems above first - nothing was removed")
    if is_empty(inv):
        print(f"[=] Nothing of socket {a.port} is installed")
        return
    cur = os.path.normcase(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR", "") or "-"))
    prof = inv["cli"] and inv["cli"]["profile"]
    if prof and os.path.normcase(os.path.abspath(prof)) == cur and not a.force_current:
        raise SystemExit(f"[STOP] {prof} is the profile of this very Claude session - run from another profile (or --force-current)")
    if a.dry_run:
        print("[dry-run] nothing changed")
        return
    if not a.yes and input(f"Remove everything above for socket {a.port}? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("cancelled")

    remove_socket(inv, backup=not a.no_backup, purge_workdir=a.purge_workdir)
    left = build_inventory(a.port, a.part, inv["id"], inv["distro"])
    if is_empty(left):
        print(f"[SUCCESS] Socket {a.port}: clean, nothing of the instance is left")
    else:
        print_plan(left)
        raise SystemExit("[!] something is left, see above")


if __name__ == "__main__":
    main()
