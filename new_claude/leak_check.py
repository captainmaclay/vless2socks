#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Leak check for Vendor C sets / SystemProfile (SYSTEM_PROFILE_SPEC.md, sections 3 and 14).

For every port: egress IP from Windows through the node as an HTTP proxy (the way CLI goes) and as SOCKS5
(the way Chrome / GUI go), and from WSL through SOCKS5 (the way GUI goes). The node passes when all three
agree, differ from the direct Windows IP, and (with a baseline) match the saved IP. Direct egress from WSL
must be blocked (kernel isolation).

Measuring rules built in: proxy variables are removed from the environment (a CLI window inherits the proxy
of its set), no --noproxy "*" (it also disables an explicit proxy), no empty arguments.

Usage:
    python leak_check.py                          # all System_Proxy nodes from instances.json
    python leak_check.py --ports 1018 1019
    python leak_check.py --save-baseline          # remember current IPs as the reference
    python leak_check.py --baseline               # also compare with the reference
"""

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PROJ_DIR = os.path.dirname(HERE)
INSTANCES_FILE = os.path.join(PROJ_DIR, "instances.json")
BASELINE_FILE = os.path.join(PROJ_DIR, "runtime", "leak_baseline.json")
SERVICE = "https://icanhazip.com"
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")

sys.path.insert(0, HERE)
from add_vendor_c_gui_instance import get_default_distro  # noqa: E402


def clean_env():
    return {k: v for k, v in os.environ.items() if k.lower() not in PROXY_VARS}


def win_ip(*proxy_args):
    """Egress IP seen from Windows; '' when nothing came back."""
    for _ in range(2):   # one retry: a single dropped request is not a verdict
        r = subprocess.run(["curl.exe", "-s", "--max-time", "15", *proxy_args, SERVICE],
                           capture_output=True, text=True, env=clean_env())
        ip = r.stdout.strip()
        if r.returncode == 0 and ip:
            return ip
    return ""


def wsl_ips(distro, ports):
    """{port: ip} through SOCKS5 from WSL, plus 'direct' (must be empty under isolation)."""
    lines = ["for p in direct " + " ".join(str(p) for p in ports) + "; do",
             "  if [ $p = direct ]; then a=''; else a=\"--socks5-hostname 127.0.0.1:$p\"; fi",
             f"  r=$(env -i PATH=/usr/bin:/bin curl -s --max-time 15 $a {SERVICE} 2>/dev/null | tr -d '\\r\\n')",
             "  echo \"$p=$r\"",
             "done"]
    r = subprocess.run(["wsl.exe", "-d", distro, "--", "bash", "-s"], input="\n".join(lines).encode(),
                       capture_output=True)
    out = {}
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


def system_proxy_ports():
    with open(INSTANCES_FILE, encoding="utf-8") as f:
        nodes = json.load(f)
    ports = []
    for n in nodes:
        if n.get("system_proxy") or n.get("System_Proxy"):
            try:
                ports.append(int(str(n.get("listen", "")).rsplit(":", 1)[1]))
            except (IndexError, ValueError):
                pass
    return sorted(ports)


def run(ports, distro, baseline=None):
    direct = win_ip()
    wsl = wsl_ips(distro, ports)
    results, ok = {}, True
    print(f"direct Windows: {direct or '-'}   direct WSL: {wsl.get('direct') or 'blocked'}")
    if wsl.get("direct"):
        ok = False
        print("  [FAIL] WSL reaches the internet directly - kernel isolation is off")
    for p in ports:
        http = win_ip("-x", f"http://127.0.0.1:{p}")
        socks = win_ip("--socks5-hostname", f"127.0.0.1:{p}")
        w = wsl.get(str(p), "")
        problems = []
        if not (http and socks and w):
            problems.append("no answer")
        elif len({http, socks, w}) != 1:
            problems.append("HTTP / SOCKS5 / WSL disagree")
        elif http == direct:
            problems.append("same as direct Windows IP")
        if baseline and str(p) in baseline and http and http != baseline[str(p)]:
            problems.append(f"changed from baseline {baseline[str(p)]}")
        results[p] = http if not problems else None
        ok &= not problems
        print(f"  [{'OK' if not problems else 'FAIL'}] {p}: HTTP {http or '-'} | SOCKS5 {socks or '-'} | WSL {w or '-'}"
              + (f"  <- {'; '.join(problems)}" if problems else ""))
    shared = {}
    for p, ip in results.items():
        if ip:
            shared.setdefault(ip, []).append(p)
    for ip, ps in shared.items():
        if len(ps) > 1:
            print(f"  [WARN] ports {ps} exit with one IP {ip}: their accounts are linked")
    return ok, {str(p): ip for p, ip in results.items() if ip}


def main():
    ap = argparse.ArgumentParser(description="Egress IP / leak check of Vendor C sets (SYSTEM_PROFILE_SPEC.md 14).")
    ap.add_argument("--ports", type=int, nargs="*", help="ports to check (default: all System_Proxy nodes)")
    ap.add_argument("--distro")
    ap.add_argument("--baseline", action="store_true", help=f"compare with {BASELINE_FILE}")
    ap.add_argument("--save-baseline", action="store_true", help="save current IPs as the reference")
    a = ap.parse_args()

    ports = a.ports or system_proxy_ports()
    base = None
    if a.baseline:
        if not os.path.exists(BASELINE_FILE):
            raise SystemExit(f"no baseline yet: run with --save-baseline ({BASELINE_FILE})")
        with open(BASELINE_FILE, encoding="utf-8") as f:
            base = json.load(f)
    ok, ips = run(ports, a.distro or get_default_distro(), base)
    if a.save_baseline:
        if not ok:
            raise SystemExit("[STOP] not saving a baseline from a failed check")
        os.makedirs(os.path.dirname(BASELINE_FILE), exist_ok=True)
        stored = {}
        if os.path.exists(BASELINE_FILE):
            with open(BASELINE_FILE, encoding="utf-8") as f:
                stored = json.load(f)
        stored.update(ips)
        with open(BASELINE_FILE, "w", encoding="utf-8") as f:
            json.dump(stored, f, indent=2)
        print(f"baseline saved: {BASELINE_FILE}")
    print("[SUCCESS] no leaks" if ok else "[FAIL] see above")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
