#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pre-launch IP Verification and Mac UI Notification Toast for Vendor C GUI, CLI, Chrome, and agy.
Self-contained fallback copy inside mods/profiles/ (works on both vless2socks and vless2socksLite
without requiring APP_DIR/new_claude/).

Features:
- Queries actual outgoing IP through the target SOCKS5/HTTP proxy.
- Verifies SystemProfile gate via host IPC NODE_LIST first, falling back to APP_DIR/instances.json.
- Guards against IP leaks (e.g. falling back to base 1015 or direct ISP IP).
- Renders a floating dark-mode notification toast in the bottom-right corner.
- 4.0s display on success with smooth fadeout -> exits 0 (launch permitted).
- 5.0s display on failure with smooth fadeout -> exits 1 (launch blocked).
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

MOD_DIR = Path(__file__).resolve().parent
_FALLBACK_APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else MOD_DIR.parent.parent

for _p in (str(_FALLBACK_APP_DIR), str(MOD_DIR)):
    if _p not in sys.path:
        sys.path.append(_p)
if str(MOD_DIR) in sys.path:
    sys.path.remove(str(MOD_DIR))
sys.path.insert(0, str(MOD_DIR))

try:
    from vless2socks.paths import APP_DIR
except ImportError:
    APP_DIR = _FALLBACK_APP_DIR

VLESS2SOCKS_DIR = str(APP_DIR)

try:
    from geo_ip import fetch_geo_via_socks, extract_country_hint
except ImportError:
    fetch_geo_via_socks = None
    extract_country_hint = None

import host_api  # noqa: E402
import system_profiles  # noqa: E402

HOST_NAME = host_api.HOST_NAME


def _nodes_from_host_or_file() -> tuple:
    """(nodes, error_reason): prefer live host IPC NODE_LIST (never reads raw proxy URLs),
    falling back to APP_DIR/instances.json when the host is not running."""
    try:
        nodes = host_api.HostAPI(timeout=2.0).node_list()
        if nodes is not None:
            return nodes, ""
    except Exception:
        pass
    instances_path = APP_DIR / "instances.json"
    try:
        with open(instances_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data, ""
        return [], "instances.json имеет неверный формат"
    except Exception as e:
        return None, f"instances.json не читается ({e})"


def system_profile_gate(port: int, profile_id=None) -> tuple:
    """(allowed, text) - may a Vendor C set start on this port? Only when a SystemProfile is pinned to the
    port, the node there carries System_Proxy and (when the launcher names its profile) it is that very
    SystemProfile (SYSTEM_PROFILE_SPEC.md I1, I2, 9.2). text: the profile, or why the launch is blocked."""
    try:
        data = system_profiles.load()
    except Exception as e:
        return False, f"system_profiles.json не читается ({e})"
    if profile_id is not None:
        try:
            own = system_profiles.get(data, int(profile_id))
        except (system_profiles.SystemProfileError, ValueError):
            return False, f"нет SystemProfile Profile-{profile_id}"
        if own.get("pinned_port") is None:
            return False, f"Profile-{profile_id} не закреплён ни за каким SystemProxy"
        if own["pinned_port"] != port:
            return False, f"Profile-{profile_id} закреплён за :{own['pinned_port']}, а лаунчер идёт на :{port}"
    profile = system_profiles.profile_for_port(data, port)
    if profile is None:
        return False, f"за портом :{port} не закреплён ни один SystemProfile"
    nodes, err = _nodes_from_host_or_file()
    if nodes is None:
        return False, err
    try:
        node = system_profiles.find_node(nodes, port)
    except system_profiles.SystemProfileError as e:
        return False, f"узел на :{port}: {e.code}"
    if not system_profiles.is_system_proxy(node):
        return False, f"у узла на :{port} нет флага System_Proxy"
    mismatch = system_profiles.sid_mismatch(profile, node)
    if mismatch:
        return False, mismatch
    return True, f"Profile-{profile['id']}"


def is_port_listening(host: str = "127.0.0.1", port: int = 1016, timeout: float = 0.3) -> bool:
    """Fast probe to check if the local proxy port is listening."""
    import socket
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except Exception:
        return False


def get_expected_vless2socks_ip(port: int) -> tuple[str, str]:
    """Finds expected IP and country from host IPC NODE_LIST first, then APP_DIR/instances.json and geo_ip."""
    expected_ip = ""
    country = ""

    # 1. Prefer host IPC NODE_LIST (metadata only, zero secret exposure)
    try:
        nodes = host_api.HostAPI(timeout=2.0).node_list()
        node = host_api.by_port(nodes, port) if nodes else None
        if node is not None:
            expected_ip = str(node.get("ip_shown") or node.get("ip") or "").strip()
            c = str(node.get("country") or "").strip()
            if c and c != "Unknown":
                country = c
    except Exception:
        pass

    # 2. Fallback to instances.json offline hint when host IPC did not provide an IP
    instances_path = APP_DIR / "instances.json"
    if not expected_ip and instances_path.exists():
        try:
            with open(instances_path, "r", encoding="utf-8") as f:
                instances = json.load(f)
            for inst in instances if isinstance(instances, list) else []:
                listen = str(inst.get("listen", ""))
                if listen.endswith(f":{port}"):
                    url = str(inst.get("url", "") or "")
                    if url:
                        if not country and extract_country_hint:
                            try:
                                hint = extract_country_hint(url)
                                if hint.get("country") and hint["country"] != "Unknown":
                                    country = hint["country"]
                            except Exception:
                                pass
                        try:
                            clean_url = url.split("://", 1)[1] if "://" in url else url
                            after_at = clean_url.split("@", 1)[1] if "@" in clean_url else clean_url
                            hostport = after_at.split("?", 1)[0].split("#", 1)[0]
                            host = hostport.split(":")[0].strip().lower()
                            import socket
                            resolved = socket.gethostbyname(host)
                            if resolved:
                                expected_ip = resolved
                        except Exception:
                            pass
                    break
        except Exception:
            pass

    # 3. Query geo_ip via SOCKS if expected_ip is still unknown and port is listening
    if not expected_ip and fetch_geo_via_socks and is_port_listening("127.0.0.1", port):
        try:
            geo_info = fetch_geo_via_socks("127.0.0.1", port, timeout=2.0)
            if geo_info:
                if geo_info.get("ip"):
                    expected_ip = geo_info["ip"]
                if not country and geo_info.get("country"):
                    country = geo_info["country"]
        except Exception:
            pass

    return expected_ip or "", country


LIVE_IP_TIMEOUT_S = 9.0


def fetch_live_proxy_ip(port: int, timeout: float = LIVE_IP_TIMEOUT_S) -> str:
    """Queries external IP through 127.0.0.1:port via HTTP CONNECT or SOCKS."""
    if not is_port_listening("127.0.0.1", port):
        return ""

    proxy_url = f"http://127.0.0.1:{port}"
    proxy_handler = urllib.request.ProxyHandler({
        "http": proxy_url,
        "https": proxy_url,
    })
    opener = urllib.request.build_opener(proxy_handler)

    endpoints = [
        "http://api.ipify.org?format=json",
        "http://ip-api.com/json",
        "https://api.ipify.org?format=json",
    ]

    def ask(url: str) -> str:
        req = urllib.request.Request(url, headers={"User-Agent": "curl/7.88.1"})
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return str(data.get("ip") or data.get("query") or "").strip()

    from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutTimeout
    pool = ThreadPoolExecutor(max_workers=len(endpoints))
    try:
        futures = [pool.submit(ask, u) for u in endpoints]
        for fut in as_completed(futures, timeout=timeout + 1.0):
            try:
                ip = fut.result()
            except Exception:
                continue
            if ip:
                return ip
    except FutTimeout:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    if fetch_geo_via_socks:
        try:
            info = fetch_geo_via_socks("127.0.0.1", port, timeout=timeout)
            if info and info.get("ip"):
                return info["ip"].strip()
        except Exception:
            pass

    return ""


def fetch_direct_ip(timeout: float = 2.0) -> str:
    """Queries the direct ISP IP without any proxy (leak reference)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in ("http://api.ipify.org?format=json", "http://ip-api.com/json"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/7.88.1"})
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                ip = data.get("ip") or data.get("query")
                if ip:
                    return ip.strip()
        except Exception:
            continue
    return ""


def get_pinned_expected_ip(port: int) -> str:
    """Optional strict pin: 'expected_ip' field of the instance in APP_DIR/instances.json."""
    try:
        with open(APP_DIR / "instances.json", "r", encoding="utf-8") as f:
            for inst in json.load(f):
                if str(inst.get("listen", "")).endswith(f":{port}"):
                    return str(inst.get("expected_ip") or "").strip()
    except Exception:
        pass
    return ""


def show_mac_toast(success: bool, app_label: str, detected_ip: str, expected_ip: str, country: str = ""):
    """Renders a sleek macOS-style dark floating notification toast in the bottom-right corner."""
    import tkinter as tk
    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.attributes("-alpha", 0.0)

    bg_color = "#1e1e24"
    border_color = "#3a3a46"
    text_primary = "#f5f5f7"
    tag_bg = "#2a2a35"
    tag_fg = "#0a84ff"
    accent_green = "#30d158"
    accent_red = "#ff453a"

    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    w = 370
    h = 115
    margin_x = 24
    margin_y = 65
    x = sw - w - margin_x
    y = sh - h - margin_y
    root.geometry(f"{w}x{h}+{x}+{y}")

    outer = tk.Frame(root, bg=border_color, padx=1, pady=1)
    outer.pack(fill=tk.BOTH, expand=True)

    inner = tk.Frame(outer, bg=bg_color, padx=14, pady=12)
    inner.pack(fill=tk.BOTH, expand=True)

    top_row = tk.Frame(inner, bg=bg_color)
    top_row.pack(fill=tk.X)

    badge = tk.Label(top_row, text=f"GUI {HOST_NAME}", font=("Segoe UI Variable Text", 8, "bold"),
                     bg=tag_bg, fg=tag_fg, padx=7, pady=2)
    badge.pack(side=tk.LEFT)

    title_lbl = tk.Label(top_row, text=app_label, font=("Segoe UI Variable Text", 9, "bold"),
                         bg=bg_color, fg=text_primary, padx=8)
    title_lbl.pack(side=tk.LEFT)

    mid_row = tk.Frame(inner, bg=bg_color, pady=6)
    mid_row.pack(fill=tk.X)

    status_char = "✓" if success else "✕"
    status_color = accent_green if success else accent_red

    icon_lbl = tk.Label(mid_row, text=status_char, font=("Segoe UI Variable Text", 15, "bold"),
                        bg=bg_color, fg=status_color)
    icon_lbl.pack(side=tk.LEFT, padx=(0, 10))

    if success:
        loc_str = f" ({country})" if country else ""
        main_text = f"IP: {detected_ip}{loc_str}"
        sub_text = f"IP совпадает с {HOST_NAME} · Запуск разрешен"
        sub_color = "#30d158"
    else:
        ip_display = detected_ip if detected_ip else "Недоступен"
        main_text = f"Ошибка IP: {ip_display}"
        sub_text = f"Ожидался: {expected_ip} · Запуск заблокирован!"
        sub_color = "#ff453a"

    msg_lbl = tk.Label(mid_row, text=main_text, font=("Segoe UI Variable Text", 10, "bold"),
                       bg=bg_color, fg=text_primary, anchor="w")
    msg_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)

    bot_lbl = tk.Label(inner, text=sub_text, font=("Segoe UI Variable Text", 8),
                       bg=bg_color, fg=sub_color, anchor="w")
    bot_lbl.pack(fill=tk.X)

    def fade_in(alpha=0.0):
        if alpha < 0.96:
            alpha += 0.12
            root.attributes("-alpha", min(0.96, alpha))
            root.after(15, fade_in, alpha)
        else:
            root.attributes("-alpha", 0.96)
            duration_ms = 4000 if success else 5000
            root.after(duration_ms, fade_out, 0.96)

    def fade_out(alpha):
        if alpha > 0.05:
            alpha -= 0.08
            root.attributes("-alpha", max(0.0, alpha))
            root.after(20, fade_out, alpha)
        else:
            root.destroy()

    root.after(10, fade_in)
    root.mainloop()


def spawn_detached_toast(success: bool, app_label: str, detected_ip: str, expected_ip: str, country: str = ""):
    """Launches the Mac UI toast in an independent detached pythonw process without blocking the caller."""
    py_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(py_dir, "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable

    script_path = os.path.abspath(__file__)
    cmd = [
        pythonw,
        script_path,
        "--show-toast-only",
        "--status", "success" if success else "failure",
        "--app-label", str(app_label),
        "--detected-ip", str(detected_ip or ""),
        "--expected-ip", str(expected_ip or ""),
        "--country", str(country or ""),
    ]

    DETACHED_FLAGS = 0x00000008 | 0x00000200
    try:
        subprocess.Popen(cmd, creationflags=DETACHED_FLAGS, close_fds=True)
    except Exception:
        try:
            subprocess.Popen(cmd)
        except Exception:
            pass


def verify_and_notify(port: int, app_name: str, target_ip_override: str = None, profile_id=None,
                      profile_gate: bool = True) -> int:
    """Performs the check, displays the toast (non-blocking on success), and returns 0 or 1."""
    allowed, gate_text = system_profile_gate(port, profile_id) if profile_gate else (True, "")
    if not allowed:
        print(f"[BLOCKED] SystemProfile: {gate_text}")
        show_mac_toast(success=False, app_label=f"{app_name} ({port})", detected_ip="-",
                       expected_ip=f"SystemProfile: {gate_text}", country="")
        return 1

    pinned_ip = target_ip_override or get_pinned_expected_ip(port)
    if pinned_ip:
        expected_ip = pinned_ip
        country = ""
    else:
        expected_ip, country = get_expected_vless2socks_ip(port)

    detected_ip = fetch_live_proxy_ip(port)

    base_1015_ip, _ = get_expected_vless2socks_ip(1015)
    success = False

    if detected_ip and expected_ip:
        if detected_ip == expected_ip:
            success = True
        elif pinned_ip:
            success = False
        elif port != 1015 and detected_ip in (base_1015_ip, fetch_live_proxy_ip(1015)):
            success = False
        else:
            # Relay/CDN servers exit from a different IP than the resolved entry host
            # (e.g. relay.example.net 198.51.100.1 -> exit 203.0.113.2).
            # Accept only if the exit IP is not the direct ISP IP.
            direct_ip = fetch_direct_ip()
            success = bool(direct_ip) and detected_ip != direct_ip
    elif detected_ip and not expected_ip:
        if port != 1015 and detected_ip == base_1015_ip:
            success = False
        else:
            success = True
    else:
        success = False

    app_label = f"{app_name} ({port})"

    if success:
        try:
            from vendor_c_accounts import sync_vendor_c_account
            sync_vendor_c_account(port)
        except Exception:
            try:
                from claude_accounts import sync_claude_account
                sync_claude_account(port)
            except Exception:
                pass

        spawn_detached_toast(
            success=True,
            app_label=app_label,
            detected_ip=detected_ip,
            expected_ip=expected_ip or f"{HOST_NAME} proxy",
            country=country,
        )
        return 0
    else:
        show_mac_toast(
            success=False,
            app_label=app_label,
            detected_ip=detected_ip,
            expected_ip=expected_ip or f"{HOST_NAME} proxy",
            country=country,
        )
        return 1


def main():
    parser = argparse.ArgumentParser(description="Pre-launch IP verification and Mac UI notification toast.")
    parser.add_argument("--port", type=int, default=1016, help="Proxy socket port (default: 1016)")
    parser.add_argument("--app", default="Vendor C GUI", help="Application name for the notification")
    parser.add_argument("--target-ip", default=None, help="Explicit target IP to check against")
    parser.add_argument("--profile", type=int, default=None,
                        help="SystemProfile id of the launching set (its launcher must go to that profile's pinned port)")
    parser.add_argument("--no-profile-gate", action="store_true",
                        help="plain proxy app (Chrome of a proxy): no SystemProfile gate, IP check and toast only")

    parser.add_argument("--show-toast-only", action="store_true", help="Directly render toast window and exit")
    parser.add_argument("--status", choices=["success", "failure"], default="success")
    parser.add_argument("--app-label", default="Vendor C GUI")
    parser.add_argument("--detected-ip", default="")
    parser.add_argument("--expected-ip", default="")
    parser.add_argument("--country", default="")

    args = parser.parse_args()

    if args.show_toast_only:
        show_mac_toast(
            success=(args.status == "success"),
            app_label=args.app_label,
            detected_ip=args.detected_ip,
            expected_ip=args.expected_ip,
            country=args.country,
        )
        sys.exit(0)

    exit_code = verify_and_notify(
        port=args.port,
        app_name=args.app,
        target_ip_override=args.target_ip,
        profile_id=args.profile,
        profile_gate=not args.no_profile_gate,
    )
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
