#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Transition of existing Vendor C sets to SystemProfile - DATA ONLY (SYSTEM_PROFILE_SPEC.md 11, step 2).

For every installed set: CLI bat Vendor_C_Socket_<P>.bat with CLAUDE_CONFIG_DIR=...\\.claude-<N> (and, when present,
the WSL launcher claude-gui-<N> on the same port P) -> SystemProfile id N pinned to the System_Proxy node on P.
logical = the number from the node's old "System_Proxy (K профиль)" label when it is set and free, else N;
email = oauthAccount of .claude-<N>\\.claude.json; email_manual = the node's old account label if it differs.

Changes nothing on the network, in shortcuts, Chrome profiles or folders (those are separate steps). Writes only
system_profiles.json (backup of an existing one first). Profiles already there are kept, not overwritten.

    python migrate_system_profiles.py --dry-run
    python migrate_system_profiles.py --yes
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
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.join(PROJ, "mods", "profiles"))  # moved modules (stage 4)
import system_profiles as sp  # noqa: E402

INSTANCES_FILE = os.path.join(PROJ, "instances.json")


def cli_sets():
    """{port: (profile_dir, id)} from the CLI bats."""
    found = {}
    for base in (str(sp.CLI_BAT_DIR), os.path.join(PROJ, "proxys")):
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            m = re.fullmatch(r"(?:Vendor_C|Claude)_Socket_(\d+)\.bat", name)
            if not m or int(m.group(1)) in found:
                continue
            text = open(os.path.join(base, name), encoding="utf-8", errors="replace").read()
            cfg = re.search(r"^set CLAUDE_CONFIG_DIR=(.+?)\s*$", text, re.M)
            pid = re.search(r"\\\.claude-(\d+)$", cfg.group(1)) if cfg else None
            if pid:
                found[int(m.group(1))] = (cfg.group(1), int(pid.group(1)))
    return found


def wsl_launchers(distro):
    """{id: port} of /usr/local/bin/claude-gui-<id> ({} when WSL does not answer)."""
    try:
        r = subprocess.run(["wsl.exe", "-d", distro, "-u", "root", "--", "bash", "-c",
                            "grep -H -oE -- '--proxy-server=\"socks5://127.0.0.1:[0-9]+\"' /usr/local/bin/claude-gui-* 2>/dev/null"],
                           capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return {}
    out = {}
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        m = re.match(r"/usr/local/bin/claude-gui-(\d+):.*:(\d+)\"$", line.strip())
        if m:
            out[int(m.group(1))] = int(m.group(2))
    return out


def profile_email(profile_dir):
    try:
        with open(os.path.join(profile_dir, ".claude.json"), encoding="utf-8") as f:
            return ((json.load(f).get("oauthAccount") or {}).get("emailAddress") or "").strip()
    except (OSError, ValueError):
        return ""


def plan(distro):
    with open(INSTANCES_FILE, encoding="utf-8") as f:
        nodes = json.load(f)
    data = sp.load()
    launchers = wsl_launchers(distro)
    rows, problems = [], []
    used_logical = {p["logical"] for p in data["profiles"]}
    for port, (pdir, pid) in sorted(cli_sets().items()):
        if any(p["id"] == pid for p in data["profiles"]):
            rows.append((pid, port, "keep", "already in system_profiles.json"))
            continue
        try:
            node = sp.find_node(nodes, port)
        except sp.SystemProfileError as e:
            problems.append(f"Profile-{pid} :{port}: {e.code}")
            continue
        if not sp.is_system_proxy(node):
            problems.append(f"Profile-{pid} :{port}: node '{node.get('name')}' has no System_Proxy flag")
            continue
        if pid in launchers and launchers[pid] != port:
            problems.append(f"Profile-{pid}: CLI on :{port} but WSL launcher claude-gui-{pid} on :{launchers[pid]}")
            continue
        label = re.search(r"\((\d+)", str(node.get("system_proxy_label", "")))
        logical = int(label.group(1)) if label else pid
        if logical in used_logical:
            logical = pid if pid not in used_logical else max(used_logical | {0}) + 1
        used_logical.add(logical)
        email = profile_email(pdir)
        manual = str(node.get("account_label", "")).strip()
        rows.append((pid, port, "new", {"logical": logical, "email": email,
                                         "email_manual": manual if manual and manual != email else "",
                                         "node": node.get("name", ""), "gui": pid in launchers}))
    return data, nodes, rows, problems


def main():
    ap = argparse.ArgumentParser(description="Create SystemProfiles for the installed Vendor C sets (data only).")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--distro", default="Ubuntu-24.04")
    a = ap.parse_args()

    data, nodes, rows, problems = plan(a.distro)
    print(f"=== SystemProfile transition (data) -> {sp.STORE_FILE}")
    for pid, port, kind, info in rows:
        if kind == "keep":
            print(f"  = Profile-{pid} :{port} {info}")
        else:
            print(f"  + Profile-{pid}: pinned :{port} ({info['node']}), logical {info['logical']}, "
                  f"email {'yes' if info['email'] else 'no'}, manual label {'yes' if info['email_manual'] else 'no'}, "
                  f"WSL GUI {'yes' if info['gui'] else 'no'}")
    for p in problems:
        print(f"  ! {p}")
    if problems:
        raise SystemExit("[STOP] fix the problems above - nothing written")
    new = [r for r in rows if r[2] == "new"]
    if not new:
        print("[=] nothing to add")
        return
    if a.dry_run:
        print("[dry-run] nothing written")
        return
    if not a.yes and input("Write system_profiles.json? [y/N] ").strip().lower() not in ("y", "yes", "д", "да"):
        raise SystemExit("cancelled")

    for pid, port, _, info in new:
        sp.create(data, pid=pid, logical=info["logical"])
        sp.pin(data, pid, port, nodes)
        sp.set_email(data, pid, info["email"])
        sp.set_email_manual(data, pid, info["email_manual"])
    problems = sp.validate(data, nodes)
    if problems:
        raise SystemExit(f"[STOP] validation: {problems} - nothing written")
    if sp.STORE_FILE.exists():
        backup = f"{sp.STORE_FILE}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
        shutil.copy2(sp.STORE_FILE, backup)
        print(f"[+] backup: {backup}")
    sp.save(data)
    print(f"[SUCCESS] {len(new)} SystemProfile(s) written; next_id {data['next_id']}")


if __name__ == "__main__":
    main()
