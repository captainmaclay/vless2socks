#!/usr/bin/env python3
"""Give the shortcuts of every SystemProfile the standard names {L}_CLI / {L}_GUI / {L}_WSL_CLI
(L - the logical number, no braces; SYSTEM_PROFILE_SPEC.md 5, user's naming 02.11.2026).

Shortcuts are recognised by what they start, not by their names:
  CLI      - Vendor_C_Socket_<port>.bat / Claude_Socket_<port>.bat of the pinned port
  GUI      - run_claude_gui_<id>.vbs / Vendor_C_GUI_<id>.bat / Claude_GUI_<id>.bat / Claude_GUI_Socket_<port>.bat
  WSL CLI  - Vendor_C_WslCli_<id>.bat
Only the three shortcut folders (Desktop, C:\\MyFiles\\Proxy\\ink, proxys\\ink) are touched; targets stay as they are.
An existing file with the standard name that starts something else blocks that rename (reported, skipped).

    python rename_profile_shortcuts.py          # plan only
    python rename_profile_shortcuts.py --yes    # rename
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "mods", "profiles"))  # moved modules (stage 4)
sys.path.insert(0, HERE)

import system_profiles as sp  # noqa: E402
import remove_vendor_c_socket as rm  # noqa: E402


def kind_of(ref: str, pid: int, port) -> str:
    if re.search(rf"\\Vendor_C_WslCli_{pid}\.bat", ref, re.I):
        return "wslcli"
    if port is not None and re.search(rf"\\(Vendor_C|Claude)_Socket_{port}\.bat", ref, re.I):
        return "cli"
    gui = rf"\\(run_claude_gui_{pid}\.vbs|(Vendor_C|Claude)_GUI_{pid}\.bat" + (rf"|Claude_GUI_Socket_{port}\.bat)" if port else ")")
    if re.search(gui, ref, re.I):
        return "gui"
    return ""


def plan(shortcuts: list, profiles: list) -> list:
    dirs = {os.path.normcase(str(d)) for d in sp.SHORTCUT_DIRS}
    out = []
    for s in shortcuts:
        path = s.get("path") or ""
        if os.path.normcase(os.path.dirname(path)) not in dirs:
            continue
        ref = f"{s.get('target') or ''} {s.get('args') or ''}"
        for p in profiles:
            kind = kind_of(ref, int(p["id"]), p.get("pinned_port"))
            if kind:
                new = os.path.join(os.path.dirname(path), sp.shortcut_name(kind, p["logical"], p["id"]))
                out.append((path, new, f"Profile-{p['id']} {kind}"))
                break
    # One shortcut per standard name and folder: an already standard one wins, then CLI_<port> / GUI_<port> /
    # {L}...-Profile-N; other copies (legacy names) keep their names and are reported as duplicates
    def rank(item):
        base = os.path.basename(item[0])
        if os.path.normcase(item[0]) == os.path.normcase(item[1]):
            return 0
        if re.match(r"^(CLI|GUI)_\d+\.lnk$|^\{\d+\}(Cli|Gui|WslCli)-Profile-\d+\.lnk$", base):
            return 1
        return 2
    best: dict = {}
    for item in sorted(out, key=rank):
        best.setdefault(os.path.normcase(item[1]), item)
    chosen = {id(v) for v in best.values()}
    result = []
    for item in out:
        if os.path.normcase(item[0]) == os.path.normcase(item[1]):
            continue
        result.append(item if id(item) in chosen else (item[0], None, item[2]))
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description="Standard {L}_CLI / {L}_GUI / {L}_WSL_CLI shortcut names for SystemProfiles.")
    ap.add_argument("--yes", action="store_true", help="rename (default: show the plan)")
    a = ap.parse_args()
    profiles = sp.ordered(sp.load())
    todo = plan(rm.scan_shortcuts(), profiles)
    if not todo:
        print("[=] all SystemProfile shortcuts already have the standard names")
        return 0
    done = skipped = dups = 0
    for old, new, what in todo:
        if new is None:
            print(f"  {what:22} {os.path.basename(old)}   [{os.path.dirname(old)}] duplicate - keeps its name")
            dups += 1
            continue
        clash = os.path.exists(new) and os.path.normcase(new) not in {os.path.normcase(o) for o, _, _ in todo}
        mark = "SKIP (name taken by another file)" if clash else ("" if a.yes else "plan")
        print(f"  {what:22} {os.path.basename(old)} -> {os.path.basename(new)}   [{os.path.dirname(old)}] {mark}")
        if clash:
            skipped += 1
            continue
        if a.yes:
            os.rename(old, new)
            done += 1
    if a.yes:
        subprocess.run(["ie4uinit.exe", "-show"], check=False)
        print(f"[+] renamed {done}, skipped {skipped}, duplicates kept {dups}")
    else:
        print(f"[plan] {len(todo) - skipped - dups} to rename, {skipped} blocked, {dups} duplicates keep their names - run with --yes")
    return 0 if not skipped else 1


if __name__ == "__main__":
    sys.exit(main())
