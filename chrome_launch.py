#!/usr/bin/env python3
"""Google Chrome instance of a proxy / of a SystemProfile in Windows (SYSTEM_PROFILE_SPEC.md 19).

The source of truth is vless2socks: the port is read at launch time - of the proxy (instances.json) or the
port the SystemProfile is pinned to (system_profiles.json) - and the Chrome instance of THAT port is opened:
user-data-dir %LOCALAPPDATA%\\Google\\Chrome\\Proxy<port> (the same profile as Chrome_Socket_<port>.bat).

Before Chrome starts, verify_and_notify.py checks the exit IP through the port and shows the toast
(bottom right); a failed check blocks the launch. A WorkProxy (flag Work_Proxy - the work network) opens
Chrome without the IP check (user's decision 02.11.2026, SPEC 19.4). A Chrome of this instance already running with another
proxy port is reported and the launch is refused (Chrome would only open a window in the old process).

    python chrome_launch.py --port 1030 [-- URL...]
    python chrome_launch.py --ensure 1234        # create Chrome_Socket_1234.bat + shortcuts if missing
    python chrome_launch.py --chain chain-2 [-- URL...]     # Chrome of a chain (mod "Цепочки", SPEC 19.5)
    python chrome_launch.py --ensure-chain chain-2          # create Chrome_Chain_2.bat + shortcuts if missing

A chain has its OWN Chrome instance (SYSTEM_PROFILE_SPEC.md 19.5): keyed by the chain's service id (chain-N, never
changes or is reused), not by its port - user-data-dir %LOCALAPPDATA%\\Google\\Chrome\\Chain<N>; the chain's port
is read from settings.json "chains" at launch time.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
]
VERIFY = HERE / "new_claude" / "verify_and_notify.py"
INSTANCES = HERE / "instances.json"
BAT_DIRS = [HERE / "proxys", Path(r"C:\MyFiles\Proxy")]          # Chrome_Socket_<port>.bat
INK_DIRS = [HERE / "proxys" / "ink", Path(r"C:\MyFiles\Proxy\ink"), HERE / "proxys"]   # "Chrome Socket <port>.lnk"
# Theme per port, same as setup_helpers/07_generate_chrome_instances.py (icons chrome_<theme>.ico)
SOCKET_THEMES = {1015: "gold", 1016: "gold", 1017: "gold", 1018: "gold", 1019: "gold", 1030: "blue",
                 1020: "purple", 1021: "orange", 1080: "cyan", 1081: "black", 1082: "green", 1083: "red",
                 1084: "cyan", 1085: "pink"}
ROTATION_THEMES = ["cyan", "green", "orange", "purple", "red", "pink", "blue", "gold", "black"]
PROXY_ENV = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


class ChromeLaunchError(Exception):
    pass


def chrome_exe(port: Optional[int] = None) -> str:
    override = os.environ.get("VLESS2SOCKS_CHROME_EXE", "").strip()
    if override and os.path.isfile(override):
        return override
    for p in CHROME_PATHS:
        if os.path.isfile(p):
            if port is not None:
                per_port = os.path.join(os.path.dirname(p), f"chrome_{int(port)}.exe")
                if os.path.isfile(per_port):
                    return per_port
            return p
    raise ChromeLaunchError("chrome.exe не найден")


def user_data_dir(port: int) -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local")),
                        "Google", "Chrome", f"Proxy{int(port)}")


def theme_of(port: int) -> str:
    return SOCKET_THEMES.get(int(port), ROTATION_THEMES[(int(port) - 1080) % len(ROTATION_THEMES)])


def proxy_ports(path: Path = INSTANCES) -> set:
    """Ports of the proxies in vless2socks (instances.json)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    out = set()
    for d in data if isinstance(data, list) else []:
        m = re.search(r":(\d+)$", str(d.get("listen", "")))
        if m:
            out.add(int(m.group(1)))
    return out


def _flag(cfg: dict, *keys) -> Optional[bool]:
    for k in keys:
        if k in cfg:
            return bool(cfg[k])
    return None


def is_work_proxy_cfg(cfg: dict) -> bool:
    """Same rule as ProxyInstance.is_work_proxy: the flag, else port 1030 / "worproxy" in the name."""
    flag = _flag(cfg, "work_proxy", "Work_Proxy")
    if flag is not None:
        return flag
    m = re.search(r":(\d+)$", str(cfg.get("listen", "")))
    return (m is not None and m.group(1) == "1030") or "worproxy" in str(cfg.get("name", "")).lower()


def work_proxy_ports(path: Path = INSTANCES) -> set:
    """Ports of the WorkProxy nodes: their Chrome starts without the IP check (SPEC 19.4)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    out = set()
    for d in data if isinstance(data, list) else []:
        m = re.search(r":(\d+)$", str(d.get("listen", "")))
        if m and is_work_proxy_cfg(d):
            out.add(int(m.group(1)))
    return out


def chrome_args(exe: str, port: int, extra: Optional[list] = None, udd: Optional[str] = None) -> list:
    return [exe, f"--proxy-server=socks5://127.0.0.1:{int(port)}", f"--user-data-dir={udd or user_data_dir(port)}",
            # WebRTC: only proxied UDP - otherwise STUN reveals the real address past the SOCKS proxy
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            "--no-first-run", "--no-default-browser-check", *(extra or [])]


def running_proxy_port(udd: str) -> Optional[int]:
    """Port in --proxy-server of a chrome.exe already running on this user-data-dir; 0 = runs without a
    proxy flag; None = not running. Chrome hands a new launch to that process, ignoring our flags."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name LIKE 'chrome%.exe'\" | "
          "ForEach-Object { $_.CommandLine }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], capture_output=True,
                             text=True, errors="replace", timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    want = os.path.normcase(os.path.normpath(udd))
    for line in out.splitlines():
        m = re.search(r'--user-data-dir="?([^"]+?)"?(\s--|\s*$)', line)
        if not m or os.path.normcase(os.path.normpath(m.group(1).strip())) != want:
            continue
        if "--type=" in line:                      # renderer / gpu children carry no proxy flag
            continue
        p = re.search(r"--proxy-server=\"?socks5://127\.0\.0\.1:(\d+)", line)
        return int(p.group(1)) if p else 0
    return None


def clean_env() -> dict:
    """No HTTP(S)_PROXY / ALL_PROXY / NO_PROXY of the caller: the IP check must measure the port only."""
    return {k: v for k, v in os.environ.items() if k.lower() not in PROXY_ENV}


def python_exe() -> str:
    venv = HERE / ".venv" / "Scripts" / "python.exe"
    if venv.exists():
        return str(venv)
    if not getattr(sys, "frozen", False):
        return sys.executable
    return shutil.which("python") or "python"


def verify(port: int, label: str, profile_id: Optional[int] = None) -> bool:
    """verify_and_notify.py: exit IP through the port + toast bottom right. SystemProfile: also its gate (9.2)."""
    cmd = [python_exe(), str(VERIFY), "--port", str(int(port)), "--app", label]
    cmd += ["--profile", str(int(profile_id))] if profile_id is not None else ["--no-profile-gate"]
    r = subprocess.run(cmd, env=clean_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0


def launch(port: int, profile_id: Optional[int] = None, extra: Optional[list] = None,
           check_ip: Optional[bool] = None, label: str = "") -> str:
    """Check, then start Chrome of the port. Returns a short status; raises ChromeLaunchError when refused.
    check_ip None: checked, except a WorkProxy port (no IP check, SPEC 19.4); False: never; True: always."""
    port = int(port)
    work = profile_id is None and port in work_proxy_ports()
    if check_ip is None:
        check_ip = not work
    if port not in proxy_ports():
        raise ChromeLaunchError(f"в vless2socks нет прокси на :{port}")
    exe = chrome_exe(port)
    other = running_proxy_port(user_data_dir(port))
    if other is not None and other != port:
        raise ChromeLaunchError(f"Chrome Proxy{port} уже открыт с прокси :{other or 'без прокси'} - закройте его окна")
    name = label or (f"Chrome Profile-{profile_id}" if profile_id is not None else "Chrome")
    if check_ip and not verify(port, name, profile_id):
        raise ChromeLaunchError(f"проверка IP через :{port} не пройдена - Chrome не запущен")
    subprocess.Popen(chrome_args(exe, port, extra), env=clean_env(), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return (f"Chrome :{port}" + (" (WorkProxy, без проверки IP)" if work and not check_ip else "")
            + (" (уже открыт - новое окно)" if other == port else ""))


# ── Chrome of a chain (mod "Цепочки", SPEC 19.5) ──
_CHAIN_RE = re.compile(r"chain-(\d+)")


def chain_number(cid: str) -> int:
    m = _CHAIN_RE.fullmatch(str(cid or "").strip())
    if not m:
        raise ChromeLaunchError(f"не id цепочки: {cid!r} (нужно chain-N)")
    return int(m.group(1))


def chain_user_data_dir(cid: str) -> str:
    return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser(r"~\AppData\Local")),
                        "Google", "Chrome", f"Chain{chain_number(cid)}")


def chain_of(cid: str, load=None) -> dict:
    """The chain record from settings.json "chains" (chains_model.load); refused when there is none / no port."""
    chain_number(cid)
    import chains_model
    chain = chains_model.find((load or chains_model.load)(), cid)
    if chain is None:
        raise ChromeLaunchError(f"нет цепочки {cid} в vless2socks")
    if not chain.get("port"):
        raise ChromeLaunchError(f"у цепочки {chain.get('name') or cid} ещё нет порта - запустите её")
    return chain


def launch_chain(cid: str, extra: Optional[list] = None, check_ip: bool = True, label: str = "", load=None) -> str:
    """Check, then start the Chrome instance of the chain `cid` through its port (read now). Returns a short status;
    raises ChromeLaunchError when refused (no chain / port, the instance open with another proxy, IP check)."""
    chain = chain_of(cid, load)
    port = int(chain["port"])
    name = label or f"Chrome ⛓ {chain.get('name') or cid}"
    exe = chrome_exe(port)
    udd = chain_user_data_dir(cid)
    other = running_proxy_port(udd)
    if other is not None and other != port:
        raise ChromeLaunchError(f"Chrome {os.path.basename(udd)} уже открыт с прокси :{other or 'без прокси'}"
                                f" - закройте его окна")
    if check_ip and not verify(port, name):
        raise ChromeLaunchError(f"проверка IP через цепочку :{port} не пройдена - Chrome не запущен")
    subprocess.Popen(chrome_args(exe, port, extra, udd=udd), env=clean_env(), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
    return f"{name} :{port}" + (" (уже открыт - новое окно)" if other == port else "")


def chain_bat_content(cid: str) -> str:
    n = chain_number(cid)
    return ("@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f":: Google Chrome of the chain chain-{n} (its port is read at launch) - IP check + toast first\r\n"
            f'start "" pythonw "C:\\MyFiles\\vless2socks\\chrome_launch.py" --chain chain-{n} -- %*\r\n')


def ensure_chain_instance(cid: str, force_bat: bool = False) -> list:
    """Create what is missing of the Chrome instance of the chain: Chrome_Chain_<N>.bat in both bat folders,
    "Chrome Chain <N>.lnk" in the shortcut folders (icon chrome_<theme>.ico, theme by N). Returns created paths."""
    n = chain_number(cid)
    made = []
    bat_name = f"Chrome_Chain_{n}.bat"
    for d in BAT_DIRS:
        bat = d / bat_name
        if force_bat or not bat.exists():
            d.mkdir(parents=True, exist_ok=True)
            bat.write_text(chain_bat_content(cid), encoding="utf-8", newline="")
            made.append(str(bat))
    theme = ROTATION_THEMES[n % len(ROTATION_THEMES)]
    lnks = []
    for d in INK_DIRS:
        lnk = d / f"Chrome Chain {n}.lnk"
        if lnk.exists():
            continue
        base = d.parent if d.name == "ink" else d
        ico = base / "ico" / f"chrome_{theme}.ico"
        if not ico.exists():
            _make_icon(theme, ico)
        lnks.append((lnk, base / bat_name, base, ico))
    if lnks:
        from vless2socks.ink.shortcuts import create_or_update_shortcut
        for lnk, bat, wd, ico in lnks:
            if create_or_update_shortcut(lnk, bat, working_dir=wd, icon_path=ico if ico.exists() else None):
                made.append(str(lnk))
    return made


# ── Chrome instance files of a port: bat + shortcuts (SPEC 19.3) ──
def bat_content(port: int) -> str:
    port = int(port)
    return ("@echo off\r\n"
            "chcp 65001 >nul\r\n"
            f":: Google Chrome via SOCKS5 socket 127.0.0.1:{port} - IP check + toast first (chrome_launch.py)\r\n"
            f'start "" pythonw "C:\\MyFiles\\vless2socks\\chrome_launch.py" --port {port} -- %*\r\n')


def ensure_instance(port: int, force_bat: bool = False) -> list:
    """Create what is missing of the Chrome instance of `port`: Chrome_Socket_<port>.bat in both bat folders,
    "Chrome Socket <port>.lnk" in the shortcut folders (icon chrome_<theme>.ico). Returns created paths."""
    port = int(port)
    made = []
    bat_name = f"Chrome_Socket_{port}.bat"
    for d in BAT_DIRS:
        bat = d / bat_name
        if force_bat or not bat.exists():
            d.mkdir(parents=True, exist_ok=True)
            bat.write_text(bat_content(port), encoding="utf-8", newline="")
            made.append(str(bat))
    theme = theme_of(port)
    lnks = []
    for d in INK_DIRS:
        lnk = d / f"Chrome Socket {port}.lnk"
        if lnk.exists():
            continue
        base = d.parent if d.name == "ink" else d
        ico = base / "ico" / f"chrome_{theme}.ico"
        if not ico.exists():
            _make_icon(theme, ico)
        lnks.append((lnk, base / bat_name, base, ico))
    if lnks:
        from vless2socks.ink.shortcuts import create_or_update_shortcut
        for lnk, bat, wd, ico in lnks:
            if create_or_update_shortcut(lnk, bat, working_dir=wd, icon_path=ico if ico.exists() else None):
                made.append(str(lnk))
    return made


def rewrite_bats(dirs=None, backup_root: Optional[Path] = None) -> tuple:
    """Old Chrome_Socket_<port>.bat (direct chrome.exe start, no IP check) -> bat_content(port).
    Every old file is copied to backups/chrome_bats_<time>/<folder>/ first."""
    import time
    backup = backup_root or (HERE / "backups" / f"chrome_bats_{time.strftime('%Y%m%d_%H%M%S')}")
    n = 0
    for i, d in enumerate(dirs or BAT_DIRS):
        for bat in sorted(Path(d).glob("Chrome_Socket_*.bat")):
            m = re.fullmatch(r"Chrome_Socket_(\d+)\.bat", bat.name)
            if not m:
                continue
            new = bat_content(int(m.group(1)))
            if bat.read_bytes() == new.encode("utf-8"):
                continue
            dst = backup / f"{i}_{Path(d).name}"
            dst.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bat, dst / bat.name)
            bat.write_text(new, encoding="utf-8", newline="")
            n += 1
    return n, backup


def _make_icon(theme: str, out: Path) -> None:
    try:
        from vless2socks.ink.icon_engine import generate_chrome_icon
        out.parent.mkdir(parents=True, exist_ok=True)
        generate_chrome_icon(theme, out)
    except Exception:
        pass                                          # no icon: the shortcut takes chrome.exe's own


def main() -> int:
    ap = argparse.ArgumentParser(description="Chrome of a vless2socks proxy / SystemProfile with an IP check.")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--port", type=int)
    g.add_argument("--ensure", type=int, metavar="PORT", help="create the Chrome instance files of PORT if missing")
    g.add_argument("--chain", metavar="CHAIN_ID", help="Chrome of a chain (chain-N) through its port")
    g.add_argument("--ensure-chain", metavar="CHAIN_ID", help="create the Chrome instance files of a chain if missing")
    g.add_argument("--rewrite-bats", action="store_true",
                   help="rewrite every existing Chrome_Socket_<port>.bat to the checked template (old ones -> backup)")
    ap.add_argument("--no-check", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("extra", nargs="*", help="URLs / Chrome args")
    a = ap.parse_args()
    try:
        if a.rewrite_bats:
            n, backup = rewrite_bats()
            print(f"[+] {n} Chrome bats rewritten, old ones in {backup}")
            return 0
        if a.ensure:
            made = ensure_instance(a.ensure)
            print("\n".join(made) or f"[=] Chrome instance :{a.ensure} already exists")
            return 0
        if a.ensure_chain:
            made = ensure_chain_instance(a.ensure_chain)
            print("\n".join(made) or f"[=] Chrome instance of {a.ensure_chain} already exists")
            return 0
        if a.chain:
            print("[+] " + launch_chain(a.chain, a.extra, check_ip=not a.no_check))
            return 0
        print("[+] " + launch(a.port, None, a.extra, check_ip=False if a.no_check else None))
        return 0
    except ChromeLaunchError as e:
        print(f"[BLOCKED] {e}")
        if "проверка IP" not in str(e):               # IP failure is toasted already
            toast_failure(f"Chrome ⛓ {a.chain}" if a.chain else f"Chrome :{a.port}", str(e))
        return 1


def toast_failure(label: str, text: str) -> None:
    """The bat starts us with pythonw: no console, so a refusal is shown as the same toast (bottom right)."""
    try:
        subprocess.Popen([python_exe(), str(VERIFY), "--show-toast-only", "--status", "failure",
                          "--app-label", label, "--detected-ip", "-", "--expected-ip", text],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        pass


if __name__ == "__main__":
    sys.exit(main())
