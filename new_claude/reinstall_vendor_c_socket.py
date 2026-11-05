#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Clean reinstall of one socket: clean removal (remove_vendor_c_socket.py), then a fresh install of
CLI_<port> (add_vendor_c_cli_instance.py) and GUI_<port> (add_vendor_c_gui_instance.py) with the same
instance id, icon colors and shortcut names, then checks that the set works through this socket only.
The fresh profiles are empty: sign in again in CLI_<port> and GUI_<port> (GUI sign-in opens Chrome of this socket).
A socket pinned to SystemProfile N is reinstalled with --profile N: shortcuts {L}_CLI / {L}_GUI / {L}_WSL_CLI.

Usage:
    python reinstall_vendor_c_socket.py --port 1019 --dry-run
    python reinstall_vendor_c_socket.py --port 1019 --yes
    python reinstall_vendor_c_socket.py --port 1022 --id 6 --color green --yes   # nothing installed yet: id is required
"""

import argparse
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import remove_vendor_c_socket as rm  # noqa: E402
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mods", "profiles"))  # moved modules (stage 4)
import system_profiles as sp  # noqa: E402
from add_vendor_c_cli_instance import PORT_THEMES as CLI_THEMES  # noqa: E402
from add_vendor_c_gui_instance import PORT_THEMES as GUI_THEMES  # noqa: E402


def install_params(inv, a):
    """Parameters of the new set: explicit flags > what was installed > the add_* scripts' defaults."""
    iid = a.id or inv["id"]
    if not iid:
        raise SystemExit(f"[STOP] nothing of socket {a.port} is installed - pass --id")
    cli, gui = inv["cli"] or {}, inv["gui"] or {}
    params = {
        "id": str(iid),
        "cli_color": a.cli_color or a.color or cli.get("color") or CLI_THEMES.get(a.port, ("purple", ""))[0],
        "gui_color": a.gui_color or a.color or gui.get("color") or GUI_THEMES.get(a.port, ("purple", ""))[0],
        "cli_name": a.cli_name or cli.get("name"),
        "gui_name": a.gui_name or gui.get("name"),
        "profile": None,
    }
    # A SystemProfile pinned to the port: the set is installed for it (--profile N): its id, {L}_CLI / {L}_GUI names
    try:
        profile = sp.profile_for_port(sp.load(), a.port)
    except (sp.SystemProfileError, OSError, ValueError) as e:
        raise SystemExit(f"[STOP] system_profiles.json: {e}")
    if profile is not None:
        if str(profile["id"]) != params["id"]:
            raise SystemExit(f"[STOP] :{a.port} is pinned to Profile-{profile['id']}, but the set here is id {params['id']}")
        sp_params = sp.set_params(profile["id"])
        params.update(profile=sp_params, cli_name=a.cli_name or sp_params["cli_shortcut"],
                      gui_name=a.gui_name or sp_params["gui_shortcut"])
    return params


def verify(port, p, distro, part):
    """Fresh set is wired to this socket: launcher, Chrome profile mapping, CLI bat and profile, egress via the socket."""
    ok = True

    def check(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'OK' if cond else 'FAIL'}] {msg}")

    inv = rm.build_inventory(port, part, p["id"], distro)
    home = f"/home/{inv['wsl_user']}/.claude-{p['id']}"
    if part in ("both", "gui"):
        check(inv["gui"]["launchers"] == [f"/usr/local/bin/claude-gui-{p['id']}"], f"WSL launcher claude-gui-{p['id']} uses socket {port}")
        check(inv["gui"]["home"] == home, f"GUI home {home}")
        # the same lookup wsl-browser-open does when Claude opens a browser: HOME -> socket -> Chrome profile
        _, out = rm.run_wsl(distro, f"""
eval "$(sed -n '/^GUI_BIN_DIR=/p;/^port_by_home()/,/^}}/p' /usr/local/bin/wsl-browser-open)"
port_by_home '{home}'
""")
        check(out.strip() == str(port), f"wsl-browser-open maps {home} -> socket {out.strip() or '?'} -> Chrome profile {home}/.config/google-chrome-proxy-{port}")
        gui_lnk = f"{p['gui_name'] or f'GUI_{port}'}.lnk"
        check(any(os.path.basename(s).lower() == gui_lnk.lower() for s in inv["gui"]["shortcuts"]), f"shortcut {gui_lnk}")
    if part in ("both", "cli"):
        check(any(f.endswith(f"Vendor_C_Socket_{port}.bat") for f in inv["cli"]["files"]), f"CLI bat Vendor_C_Socket_{port}.bat")
        check(inv["cli"]["profile"] and os.path.isdir(inv["cli"]["profile"]), f"CLI profile {inv['cli']['profile']}")
        check(inv["cli"]["shortcuts"], f"CLI shortcut(s): {', '.join(os.path.basename(s) for s in inv['cli']['shortcuts'])}")
    # Clean env: run from a CLI window, HTTP(S)_PROXY / ALL_PROXY of that session would turn "direct" into
    # "through another socket". Never --noproxy "*": it also disables the explicit --socks5-hostname proxy.
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")}
    r = subprocess.run(["curl.exe", "-s", "--max-time", "15", "--socks5-hostname", f"127.0.0.1:{port}", "https://icanhazip.com"],
                       capture_output=True, text=True, env=env)
    direct = subprocess.run(["curl.exe", "-s", "--max-time", "10", "https://icanhazip.com"],
                            capture_output=True, text=True, env=env).stdout.strip()
    via = r.stdout.strip()
    check(r.returncode == 0 and via and via != direct, f"egress through socket {port}: {via or 'no answer'} (direct IP {direct or '?'})")
    return ok


def main():
    ap = argparse.ArgumentParser(description="Clean reinstall of CLI_<port> (Windows) and GUI_<port> (WSL) with its Chrome profile.")
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--id", help="instance id (required only if nothing of the socket is installed)")
    ap.add_argument("--part", choices=["both", "cli", "gui"], default="both")
    ap.add_argument("--color", help="icon color for both (default: the colors that were installed)")
    ap.add_argument("--cli-color")
    ap.add_argument("--gui-color")
    ap.add_argument("--cli-name", help="custom CLI shortcut name (default: as installed, else CLI_<port>)")
    ap.add_argument("--gui-name", help="custom GUI shortcut name (GUI_<port> is always created too)")
    ap.add_argument("--distro")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--no-backup", action="store_true")
    ap.add_argument("--force-current", action="store_true", help="allow reinstalling the profile of the running Claude session")
    a = ap.parse_args()

    inv = rm.build_inventory(a.port, a.part, a.id, a.distro)
    rm.print_plan(inv)
    if inv["errors"]:
        raise SystemExit("[STOP] fix the problems above first - nothing was changed")
    p = install_params(inv, a)
    cur = os.path.normcase(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR", "") or "-"))
    prof = inv["cli"] and inv["cli"]["profile"]
    if prof and os.path.normcase(os.path.abspath(prof)) == cur and not a.force_current:
        raise SystemExit(f"[STOP] {prof} is the profile of this very Claude session - run from another profile (or --force-current)")
    print(f"Then install: id {p['id']}, CLI color {p['cli_color']} name {p['cli_name'] or f'CLI_{a.port}'}, "
          f"GUI color {p['gui_color']} name {p['gui_name'] or f'GUI_{a.port}'} (part: {a.part})")
    if a.dry_run:
        print("[dry-run] nothing changed")
        return
    if not a.yes and input(f"Reinstall socket {a.port} from scratch? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("cancelled")

    had_wslcli = bool(p["profile"]) and str(p["id"]).isdigit() and sp.wslcli_bat(int(p["id"])).exists()
    if not rm.is_empty(inv):
        rm.remove_socket(inv, backup=not a.no_backup)
        left = rm.build_inventory(a.port, a.part, p["id"], inv["distro"])
        if not rm.is_empty(left):
            rm.print_plan(left)
            raise SystemExit("[STOP] clean removal left something, not installing over it")
        print(f"[+] Socket {a.port}: clean removal done")

    py = sys.executable
    if a.part in ("both", "cli"):
        target = ["--profile", p["id"]] if p["profile"] else ["--id", p["id"], "--port", str(a.port)]
        cmd = [py, os.path.join(HERE, "add_vendor_c_cli_instance.py"), *target, "--color", p["cli_color"]]
        subprocess.check_call(cmd + (["--name", p["cli_name"]] if p["cli_name"] else []))
    if a.part in ("both", "gui"):
        target = ["--profile", p["id"]] if p["profile"] else ["--id", p["id"], "--port", str(a.port)]
        cmd = [py, os.path.join(HERE, "add_vendor_c_gui_instance.py"), *target,
               "--color", p["gui_color"], "--distro", inv["distro"]]
        subprocess.check_call(cmd + (["--name", p["gui_name"]] if p["gui_name"] else []))
        if p["profile"] and had_wslcli:
            # WSL CLI Claude N lives in the GUI's WSL home: it went with the GUI part, put it back (SPEC 18)
            subprocess.check_call([py, os.path.join(HERE, "add_vendor_c_wslcli_instance.py"), "--profile", p["id"],
                                   "--distro", inv["distro"]])

    print(f"=== Checks for socket {a.port} ===")
    if not verify(a.port, p, inv["distro"], a.part):
        raise SystemExit("[!] reinstall finished with failed checks, see above")
    print(f"[SUCCESS] Socket {a.port} reinstalled. Sign in again: {p['cli_name'] or f'CLI_{a.port}'} (/login) and "
          f"{p['gui_name'] or f'GUI_{a.port}'} (Google sign-in opens Chrome of socket {a.port}).")


if __name__ == "__main__":
    main()
