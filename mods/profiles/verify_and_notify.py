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


def _format_toast_texts(success: bool, detected_ip: str, expected_ip: str, country: str = "") -> tuple:
    if success:
        loc_str = f" ({country})" if country else ""
        return f"IP: {detected_ip}{loc_str}", f"IP совпадает с {HOST_NAME} · Запуск разрешен"
    ip_display = detected_ip if detected_ip else "Недоступен"
    return f"Ошибка IP: {ip_display}", f"Ожидался: {expected_ip} · Запуск заблокирован!"


def show_mac_toast(success: bool, app_label: str, detected_ip: str, expected_ip: str, country: str = ""):
    """Renders a HiDPI glass floating notification toast in the bottom-right corner."""
    main_text, sub_text = _format_toast_texts(success, detected_ip, expected_ip, country)
    try:
        from vless2socks import toast_ui
        toast_ui._enable_dpi_awareness()
        toast_ui.show_toast(
            status="success" if success else "error",
            app_label=str(app_label or ""),
            main_text=main_text,
            sub_text=sub_text,
            badge_text=f"GUI {HOST_NAME}",
            duration_ms=4200 if success else 5200,
            position="bottom-right",
        )
    except Exception:
        pass


def spawn_detached_toast(success: bool, app_label: str, detected_ip: str, expected_ip: str, country: str = ""):
    """Launches the HiDPI glass toast in an independent detached pythonw process without blocking the caller."""
    main_text, sub_text = _format_toast_texts(success, detected_ip, expected_ip, country)
    try:
        from vless2socks import toast_ui
        if toast_ui.spawn_toast(
            status="success" if success else "error",
            app_label=str(app_label or ""),
            main_text=main_text,
            sub_text=sub_text,
            badge_text=f"GUI {HOST_NAME}",
            duration_ms=4200 if success else 5200,
            position="bottom-right",
        ):
            return
    except Exception:
        pass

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

    DETACHED_FLAGS = 0x08000000 | 0x00000008 | 0x00000200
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
