#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Change the pinned SystemProxy of SystemProfile N (SYSTEM_PROFILE_REPIN_SPEC.md, step 5 "by script").

    python repin_system_profile.py --profile 5 --port 1022 --dry-run    # checks and plan only
    python repin_system_profile.py --profile 5 --port 1022 --yes

What it does (and nothing else):
  1. checks: node on the new port is the only one there, has System_Proxy, is pinned to no SystemProfile, its egress
     IP differs from the direct one; the set's CLI / GUI / Chrome are stopped; this is not the profile of the caller;
  2. backup of everything it changes (Documents\\VlessBackups\\repin\\profile_N_<time>);
  3. pin in vless2socks: through the running GUI (IPC SP_UNPIN / SP_PIN), else in system_profiles.json;
  4. port in the launchers: add_vendor_c_cli_instance.py / add_vendor_c_gui_instance.py --profile N (profiles, WSL home
     and keyring are kept), then removes the old port's bats and SSO routes;
  5. Chrome profile: an old per-port google-chrome-proxy-<old port> becomes google-chrome-profile-N (sign-in kept);
  6. checks of step 6 of the spec; on a failure after step 2 everything is put back.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.join(PROJ, "mods", "profiles"))  # moved modules (stage 4)
import remove_vendor_c_socket as rm  # noqa: E402
import system_profiles as sp  # noqa: E402
from verify_and_notify import system_profile_gate  # noqa: E402
from vless2socks.ipc_server import send_ipc_request  # noqa: E402
from vless2socks.chain_runtime import server_key  # noqa: E402

INSTANCES_FILE = os.path.join(PROJ, "instances.json")
BACKUP_ROOT = os.path.join(rm.USER_HOME, "Documents", "VlessBackups", "repin")
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def gui_call(command):
    """Reply dict of the running GUI, or None when no GUI (or one from before SystemProfile) answers."""
    resp = send_ipc_request(command)
    if resp is None or resp == "UNKNOWN":
        return None
    try:
        return json.loads(resp)
    except ValueError:
        return None


def egress(port=None):
    env = {k: v for k, v in os.environ.items() if k.lower() not in PROXY_VARS}
    args = ["--socks5-hostname", f"127.0.0.1:{port}"] if port else []
    r = subprocess.run(["curl.exe", "-s", "--max-time", "15", *args, "https://icanhazip.com"],
                       capture_output=True, text=True, env=env)
    return r.stdout.strip() if r.returncode == 0 else ""


def resolve_node(spec, nodes):
    """(port, sid) of the node meant by --node: its service name Proxy-n (SPEC 21, the only link key), or its
    port. The user's name is never a key: it changes in the GUI and may repeat."""
    spec = (spec or "").strip()
    by_sid = [n for n in nodes if str(n.get("sid") or "").lower() == spec.lower()]
    if len(by_sid) == 1:
        node = by_sid[0]
    elif spec.isdigit():
        try:
            node = sp.find_node(nodes, int(spec))
        except sp.SystemProfileError as e:
            raise SystemExit(f"[STOP] node :{spec}: {e.code}")
    else:
        raise SystemExit(f"[STOP] no node with service name '{spec}' (give Proxy-n or a port)")
    port = int(str(node.get("listen", "")).rsplit(":", 1)[-1])
    return port, str(node.get("sid") or "")


def preflight(pid, new_port, want_sid=""):
    """Everything known before a change: profile, old/new node, set inventory; STOP on any broken rule."""
    reply = gui_call("GET_SYSTEM_PROFILES")
    data = {"profiles": reply["profiles"]} if reply and reply.get("ok") else sp.load()
    try:
        profile = sp.get(data, pid)
    except sp.SystemProfileError:
        raise SystemExit(f"[STOP] no SystemProfile Profile-{pid}")
    old_port = profile.get("pinned_port")
    if old_port == new_port:
        raise SystemExit(f"[STOP] Profile-{pid} is already pinned to :{new_port}")
    with open(INSTANCES_FILE, encoding="utf-8") as f:
        nodes = json.load(f)
    try:
        node = sp.find_node(nodes, new_port)
    except sp.SystemProfileError as e:
        raise SystemExit(f"[STOP] new port :{new_port}: {e.code}")
    if want_sid and str(node.get("sid") or "") != want_sid:
        raise SystemExit(f"[STOP] on :{new_port} is now {node.get('sid') or 'a proxy without a service name'}, "
                         f"not {want_sid}")
    if not sp.is_system_proxy(node):
        raise SystemExit(f"[STOP] node '{node.get('name')}' on :{new_port} has no System_Proxy flag")
    other = sp.profile_for_port(data, new_port)
    if other is not None:
        raise SystemExit(f"[STOP] :{new_port} is pinned to Profile-{other['id']} (one node - one SystemProfile)")
    cur = os.path.normcase(os.path.abspath(os.environ.get("CLAUDE_CONFIG_DIR", "") or "-"))
    if cur == os.path.normcase(str(sp.USER_HOME / f".claude-{pid}")):
        raise SystemExit(f"[STOP] this process runs in Profile-{pid}: start the agent from another profile")
    via, direct = egress(new_port), egress()
    if not via or via == direct:
        raise SystemExit(f"[STOP] egress via :{new_port} is '{via or 'no answer'}' (direct {direct or '?'})")
    i3_extra(data, pid, node, nodes, via)
    running = sp.running_set_processes(pid)
    if running:
        raise SystemExit("[STOP] the set is running - close it first:\n  " + "\n  ".join(running))
    inv = rm.build_inventory(old_port, "both", pid) if old_port is not None else None
    if inv is not None and inv["errors"]:
        raise SystemExit("[STOP] " + "; ".join(inv["errors"]))
    return {"profile": profile, "old_port": old_port, "node": node, "via": via, "direct": direct, "inv": inv,
            "gui": reply is not None and reply.get("ok")}


def keyed(nodes):
    """instances.json entries with "server_key" (a hash of the server host:port, the link stays here)."""
    return [dict(n, server_key=server_key(str(n.get("url") or ""))) for n in nodes]


def i3_extra(data, pid, node, nodes, via):
    """I3 beyond the port (decision of the user 10.11.2026): STOP when a node pinned to another profile dials the
    same server or exits with the same IP (measured now through its port); a WARN for other nodes on the same
    server (duplicates)."""
    nodes_k = keyed(nodes)
    node_k = dict(node, server_key=server_key(str(node.get("url") or "")))
    clash = sp.i3_conflict(data, pid, node_k, nodes_k)
    if clash is not None:
        raise SystemExit(f"[STOP] I3: {clash[0]} - {clash[1]} (one IP / server - one SystemProfile)")
    for q in data["profiles"]:
        if q["id"] == int(pid) or q.get("pinned_port") is None:
            continue
        ip = egress(q["pinned_port"])
        if ip and ip == via:
            raise SystemExit(f"[STOP] I3: egress {via} via :{q['pinned_port']} of Profile-{q['id']} is the same "
                             f"(one IP - one SystemProfile)")
    twins = sp.server_twins(node_k, nodes_k)
    if twins:
        print(f"[WARN] the same server as {node.get('sid') or node.get('name')}: {', '.join(twins)} "
              f"(do not pin them to other profiles)")


def print_plan(pid, new_port, f):
    inv, old = f["inv"], f["old_port"]
    print(f"=== Profile-{pid} ({{{f['profile']['logical']}}}): SystemProxy :{old if old is not None else '-'} -> "
          f"{f['node'].get('sid') or '?'} \"{f['node'].get('name')}\" :{new_port}")
    print(f"  egress IP of the account: {'old node' if old else '-'} -> {f['via']} (direct {f['direct']})")
    print(f"  pin through: {'running GUI (IPC)' if f['gui'] else 'system_profiles.json (GUI not running)'}")
    if inv:
        for p in (inv["cli"] or {}).get("files", []) + (inv["gui"] or {}).get("files", []):
            if f"_{old}.bat" in p:
                print(f"  - {p}")
        print(f"  ~ launchers rewritten for :{new_port}: Vendor_C_Socket_{new_port}.bat, claude-gui-{pid}, run_claude_gui_{pid}.vbs, shortcuts")
    print(f"  = kept: {sp.USER_HOME / f'.claude-{pid}'}, WSL home .claude-{pid}, keyring, Chrome sign-in")


def backup(pid, old_port, distro):
    target = os.path.join(BACKUP_ROOT, f"profile_{pid}_{time.strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(target)
    files = []
    if old_port is not None:
        for base in (str(sp.CLI_BAT_DIR), os.path.join(PROJ, "proxys")):
            for name in (f"Vendor_C_Socket_{old_port}.bat", f"Claude_Socket_{old_port}.bat", f"Claude_GUI_Socket_{old_port}.bat"):
                files.append(os.path.join(base, name))
    files.append(str(sp.GUI_VBS_DIR / f"run_claude_gui_{pid}.vbs"))
    files.append(str(sp.wslcli_bat(pid)))
    try:
        logical = sp.get(sp.load(), pid)["logical"]
    except Exception:
        logical = None
    # its shortcuts: {L}_CLI / {L}_GUI / {L}_WSL_CLI, and old CLI_<port> / GUI_<port>
    names = rf"^{logical}_(CLI|GUI|WSL_CLI)\.lnk$|" if logical is not None else ""
    for d in sp.SHORTCUT_DIRS:
        if d.is_dir():
            files += [str(p) for p in d.iterdir() if re.search(rf"{names}^(CLI|GUI)_{old_port}\.lnk$", p.name)]
    saved = []
    for i, src in enumerate(files):
        if os.path.exists(src):
            dst = os.path.join(target, f"{i:02d}_{os.path.basename(src)}")
            shutil.copy2(src, dst)
            saved.append((src, dst))
    shutil.copy2(sp.STORE_FILE, os.path.join(target, "system_profiles.json"))
    code, out = rm.run_wsl(distro, f"cat /usr/local/bin/claude-gui-{pid} 2>/dev/null")
    if out:
        with open(os.path.join(target, f"claude-gui-{pid}"), "w", encoding="utf-8", newline="\n") as f:
            f.write(out)
    with open(os.path.join(target, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(saved, f, indent=1)
    return target, saved


def set_pin(pid, port, old_port, use_gui, want_sid=""):
    """Unpin old, pin new; via the GUI when it runs (it owns the file), else in the file. The pin is by port
    (SP_PIN), so afterwards the recorded pinned_sid must be the node's service name (SPEC 21.2)."""
    _set_pin(pid, port, old_port, use_gui)
    if want_sid:
        reply = gui_call("GET_SYSTEM_PROFILES") if use_gui else None
        data = {"profiles": reply["profiles"]} if reply and reply.get("ok") else sp.load()
        got = str(sp.get(data, pid).get("pinned_sid") or "")
        if got != want_sid:
            raise RuntimeError(f"pinned_sid is '{got}', expected {want_sid}")


def _set_pin(pid, port, old_port, use_gui):
    if use_gui:
        if old_port is not None:
            r = gui_call(f"SP_UNPIN {pid}")
            if not (r and r.get("ok")):
                raise RuntimeError(f"GUI refused unpin: {r}")
        r = gui_call(f"SP_PIN {pid} {port}")
        if not (r and r.get("ok")):
            raise RuntimeError(f"GUI refused pin: {r}")
        return
    with open(INSTANCES_FILE, encoding="utf-8") as f:
        nodes = json.load(f)
    data = sp.load()
    sp.unpin(data, pid)
    sp.pin(data, pid, port, keyed(nodes))
    sp.save(data)


def main():
    ap = argparse.ArgumentParser(description="Change the pinned SystemProxy of a SystemProfile (SYSTEM_PROFILE_REPIN_SPEC.md).")
    ap.add_argument("--profile", type=int, required=True)
    target = ap.add_mutually_exclusive_group(required=True)
    target.add_argument("--node", help="service name Proxy-n of the new SystemProxy node (or its port)")
    target.add_argument("--port", type=int, help="port of the new SystemProxy node")
    ap.add_argument("--distro", default="Ubuntu-24.04")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    pid = a.profile
    with open(INSTANCES_FILE, encoding="utf-8") as fh:
        new_port, want_sid = resolve_node(a.node if a.node else str(a.port), json.load(fh))

    f = preflight(pid, new_port, want_sid)
    print_plan(pid, new_port, f)
    if a.dry_run:
        print("[dry-run] nothing changed")
        return
    if not a.yes and input("Change the SystemProxy? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("cancelled")

    old_port, inv = f["old_port"], f["inv"]
    target, saved = backup(pid, old_port, a.distro)
    print(f"[+] backup: {target}")
    cli_installed = bool(inv and inv["cli"] and inv["cli"]["files"]) or (sp.USER_HOME / f".claude-{pid}").is_dir()
    gui_installed = bool(inv and inv["gui"] and inv["gui"]["launchers"]) or (sp.GUI_VBS_DIR / f"run_claude_gui_{pid}.vbs").exists()
    wslcli_installed = sp.wslcli_bat(pid).exists()          # WSL CLI Claude N (SYSTEM_PROFILE_SPEC.md 18)
    try:
        set_pin(pid, new_port, old_port, f["gui"], want_sid)
        print(f"[+] Profile-{pid} pinned to :{new_port}")
        py = sys.executable
        if cli_installed:
            color = (inv["cli"]["color"] if inv and inv["cli"] else None) or "gold"
            subprocess.check_call([py, os.path.join(HERE, "add_vendor_c_cli_instance.py"), "--profile", str(pid), "--color", color])
        if gui_installed:
            color = (inv["gui"]["color"] if inv and inv["gui"] else None) or "gold"
            subprocess.check_call([py, os.path.join(HERE, "add_vendor_c_gui_instance.py"), "--profile", str(pid),
                                   "--color", color, "--distro", a.distro])
        if wslcli_installed:                                  # launcher and bat on the new port
            subprocess.check_call([py, os.path.join(HERE, "add_vendor_c_wslcli_instance.py"), "--profile", str(pid),
                                   "--distro", a.distro])
        if old_port is not None:
            for src, _ in saved:
                if re.search(rf"_{old_port}\.(bat|lnk)$", src) and os.path.exists(src):
                    os.remove(src)
            for s in rm.scan_shortcuts():                # shortcuts that still start the old port's bat
                if re.search(rf"\\(Vendor_C|Claude)_Socket_{old_port}\.bat", f"{s.get('target')} {s.get('args')}") \
                        and os.path.exists(s["path"]):
                    os.remove(s["path"])
        rm.run_wsl(a.distro, f"""
H=$(grep -m1 -E '^export HOME=' /usr/local/bin/claude-gui-{pid} | cut -d'"' -f2)
grep -lx "{old_port}" /tmp/claude-sso-routes/nonce-* 2>/dev/null | xargs -r rm -f
[ "$(cut -d' ' -f1 /tmp/claude-sso-routes/last 2>/dev/null)" = "{old_port}" ] && rm -f /tmp/claude-sso-routes/last
if [ -n "$H" ] && [ -d "$H/.config/google-chrome-proxy-{old_port}" ] && [ ! -e "$H/.config/google-chrome-profile-{pid}" ]; then
    mv "$H/.config/google-chrome-proxy-{old_port}" "$H/.config/google-chrome-profile-{pid}"
fi
true
""")
    except (Exception, SystemExit) as e:
        print(f"[!] failed after backup: {e} - putting things back")
        for src, dst in saved:
            shutil.copy2(dst, src)
        if not f["gui"]:
            shutil.copy2(os.path.join(target, "system_profiles.json"), sp.STORE_FILE)
        else:
            gui_call(f"SP_UNPIN {pid}")
            if old_port is not None:
                gui_call(f"SP_PIN {pid} {old_port}")
        launcher = os.path.join(target, f"claude-gui-{pid}")
        if os.path.exists(launcher):
            mnt = subprocess.check_output(["wsl.exe", "-d", a.distro, "wslpath", "-u", launcher.replace("\\", "/")], text=True).strip()
            rm.run_wsl(a.distro, f"install -m 755 -o root -g root '{mnt}' /usr/local/bin/claude-gui-{pid}")
        raise SystemExit(f"[STOP] rolled back to :{old_port}; backup kept in {target}")

    print(f"=== Checks for Profile-{pid} on :{new_port} ===")
    ok = True

    def check(cond, msg):
        nonlocal ok
        ok &= bool(cond)
        print(f"  [{'OK' if cond else 'FAIL'}] {msg}")

    _, launcher = rm.run_wsl(a.distro, f"grep -oE '127\\.0\\.0\\.1:[0-9]+' /usr/local/bin/claude-gui-{pid} | sort -u")
    if gui_installed:
        # SOCKS5 :Pb and the node's own HTTP inbound :Pb+10000 (add_vendor_c_gui_instance.py http_port) - nothing else
        found = set(launcher.split())
        allowed = {f"127.0.0.1:{new_port}", f"127.0.0.1:{new_port + 10000}"}
        check(f"127.0.0.1:{new_port}" in found and found <= allowed,
              f"claude-gui-{pid} uses only :{new_port} / HTTP :{new_port + 10000} ({' '.join(sorted(found))})")
    if cli_installed:
        bat = sp.CLI_BAT_DIR / f"Vendor_C_Socket_{new_port}.bat"
        text = bat.read_text(encoding="utf-8", errors="replace") if bat.exists() else ""
        check(f"--profile {pid}" in text and f".claude-{pid}" in text, f"{bat.name}: profile {pid}, verify with --profile")
    if old_port is not None:
        left = [n for base in (str(sp.CLI_BAT_DIR), os.path.join(PROJ, "proxys")) for n in os.listdir(base)
                if re.fullmatch(rf"(Vendor_C|Claude|Claude_GUI)_Socket_{old_port}\.bat", n)]
        check(not left, f"no bats of the old port :{old_port} ({', '.join(left) or 'none'})")
    _, chrome = rm.run_wsl(a.distro, f"ls -d /home/*/.claude-{pid}/.config/google-chrome-* 2>/dev/null")
    if gui_installed:
        check(f"google-chrome-profile-{pid}" in chrome or not chrome.strip(), f"Chrome profile: {' '.join(chrome.split()) or 'none yet'}")
    check(system_profile_gate(new_port, pid)[0], f"launch gate :{new_port} for Profile-{pid}")
    if old_port is not None:
        check(not system_profile_gate(old_port, pid)[0], f"launch of Profile-{pid} through :{old_port} is blocked")
    via = egress(new_port)
    check(via and via != egress(), f"egress via :{new_port}: {via or 'no answer'}")
    if not ok:
        raise SystemExit(f"[!] checks failed - see above; backup: {target}")
    print(f"[SUCCESS] Profile-{pid} now goes through :{new_port}. Start it with its shortcuts; sign-ins are kept.")


if __name__ == "__main__":
    main()
