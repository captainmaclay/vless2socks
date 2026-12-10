#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Automatic IP verification and macOS-style toast on launch of any proxied app ("apps").

Monitors processes configured in settings.json["apps"] (apps_model.py) using native Win32
CreateToolhelp32Snapshot (millisecond overhead, zero subprocesses). When a configured app
transitions from 0 -> >=1 processes (a new launch session, deduplicated across Electron/Chromium
child processes and brief updater respawns), resolves its assigned proxy or chain, verifies:

1. Watcher / instance auto-lift / TUN (v2s-system or v2s-apps) are active.
2. The assigned local SOCKS5 port (in fallback order) is listening and reachable.
3. Live outgoing IP through that SOCKS5 port matches the assigned proxy/chain and does not
   leak the direct ISP IP.
4. Displays a non-activating macOS-style dark floating toast in the bottom-right corner
   (green on match, red warning on mismatch / unreachable proxy / disabled TUN).

Works identically in both vless2socks and vless2socksLite (runs inside host gui.py, so it
covers both v2s-system and v2s-apps regardless of whether mods/apps is installed).
"""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import ctypes
from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Callable, Optional

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    from vless2socks.paths import APP_DIR
except Exception:
    APP_DIR = _ROOT

SETTING_KEY = "apps_launch_ip_check"
POLL_INTERVAL_S = 1.5
SESSION_COOLDOWN_S = 10.0
EXIT_GRACE_S = 4.0
LIVE_IP_TIMEOUT_S = 7.0
DIRECT_IP_TIMEOUT_S = 2.0


def _detect_host_name() -> str:
    try:
        if "lite" in str(APP_DIR.name).lower():
            return "vless2socksLite"
    except Exception:
        pass
    try:
        from vless2socks import __title__  # type: ignore[attr-defined]
        if __title__:
            return str(__title__)
    except Exception:
        pass
    return "vless2socks"


HOST_NAME = _detect_host_name()


def is_enabled(get: Optional[Callable[..., Any]] = None) -> bool:
    """settings.json['apps_launch_ip_check'] (defaults to True when key is absent)."""
    try:
        if get is None:
            import settings_manager
            get = settings_manager.get_setting
        val = get(SETTING_KEY, True)
        return True if val is None else bool(val)
    except Exception:
        return True


def is_port_listening(host: str = "127.0.0.1", port: int = 0, timeout: float = 0.35) -> bool:
    if not port or port <= 0 or port >= 65536:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def snapshot_process_pids() -> dict[str, set[int]]:
    """Return {exe_lower: {pid, ...}} via native Win32 CreateToolhelp32Snapshot."""
    if sys.platform != "win32":
        return {}
    from ctypes import wintypes

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    procs: dict[str, set[int]] = {}
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
        if snap in (None, wintypes.HANDLE(-1).value):
            return {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = str(entry.szExeFile or "").strip().lower()
                if name:
                    procs.setdefault(name, set()).add(int(entry.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except (OSError, AttributeError):
        return {}
    return procs


def active_tun_status() -> tuple[bool, str]:
    """Return (tun_running, tun_name): checks v2s-system first, then v2s-apps (task and UAC dirs)."""
    try:
        from vless2socks import system_tun
        st = system_tun.manager().status(probe=False)
        if isinstance(st, dict) and st.get("running"):
            return True, str(st.get("tun") or system_tun.TUN_NAME)
    except Exception:
        pass
    try:
        from vless2socks import app_tun
        for use_task in (True, False):
            st = app_tun.AppTunManager(use_task=use_task).status()
            if getattr(st, "running", False):
                return True, app_tun.TUN_NAME
    except Exception:
        pass
    return False, ""


def _resolve_host_from_url(url: str) -> str:
    if not url:
        return ""
    try:
        clean = url.split("://", 1)[1] if "://" in url else url
        after_at = clean.split("@", 1)[1] if "@" in clean else clean
        hostport = after_at.split("?", 1)[0].split("#", 1)[0]
        if hostport.startswith("["):
            host = hostport.split("]", 1)[0].lstrip("[")
        else:
            host = hostport.split(":", 1)[0]
        host = host.strip().lower()
        if not host:
            return ""
        return socket.gethostbyname(host)
    except Exception:
        return ""


def fetch_live_ip_via_socks(port: int, timeout: float = LIVE_IP_TIMEOUT_S) -> tuple[str, str]:
    """Query live external IP and country via local SOCKS5 port (fresh, uncached).

    Works for both single proxies and multi-hop chains (pure SOCKS5), using hard_close sockets.
    Falls back to HTTP proxy if SOCKS5 fails.
    """
    if not is_port_listening("127.0.0.1", port):
        return "", ""

    endpoints = (
        ("ip-api.com", 80, "/json?fields=status,country,query"),
        ("api.ipify.org", 80, "/?format=json"),
        ("ipwho.is", 80, "/"),
    )

    def _ask_socks(host: str, hport: int, path: str) -> tuple[str, str]:
        from vless2socks.socks_client import http_get_via_socks5

        async def _go():
            return await http_get_via_socks5("127.0.0.1", int(port), host=host, port=hport, path=path, timeout=timeout)

        loop = asyncio.new_event_loop()
        try:
            _status, body = loop.run_until_complete(_go())
        finally:
            loop.close()
        data = json.loads(body)
        if isinstance(data, dict):
            ip = str(data.get("query") or data.get("ip") or "").strip()
            country = str(data.get("country") or "").strip()
            if country == "Unknown":
                country = ""
            if ip:
                return ip, country
        return "", ""

    pool = ThreadPoolExecutor(max_workers=len(endpoints), thread_name_prefix="app-ip-socks")
    try:
        futs = [pool.submit(_ask_socks, h, p, path) for h, p, path in endpoints]
        for fut in as_completed(futs, timeout=timeout + 1.5):
            try:
                ip, country = fut.result()
            except Exception:
                continue
            if ip:
                return ip, country
    except Exception:
        pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # HTTP proxy fallback (for proxies that also expose HTTP CONNECT on the same port)
    try:
        proxy_url = f"http://127.0.0.1:{int(port)}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url}))
        for url in ("http://api.ipify.org?format=json", "http://ip-api.com/json?fields=status,country,query"):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "curl/7.88.1"})
                with opener.open(req, timeout=min(timeout, 4.0)) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                    ip = str(data.get("ip") or data.get("query") or "").strip()
                    country = str(data.get("country") or "").strip()
                    if ip:
                        return ip, "" if country == "Unknown" else country
            except Exception:
                continue
    except Exception:
        pass
    return "", ""


def fetch_direct_ip(timeout: float = DIRECT_IP_TIMEOUT_S) -> str:
    """Query direct ISP IP without proxy (leak guard reference). Returns '' if blocked by firewall."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for url in ("http://api.ipify.org?format=json", "http://ip-api.com/json?fields=query"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "curl/7.88.1"})
            with opener.open(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
                ip = str(data.get("ip") or data.get("query") or "").strip()
                if ip:
                    return ip
        except Exception:
            continue
    return ""


@dataclass
class VerifyResult:
    ok: bool
    app_sys: str
    app_name: str
    exe: str
    port: int = 0
    target_name: str = ""
    detected_ip: str = ""
    expected_ip: str = ""
    country: str = ""
    tun_name: str = ""
    tun_ok: bool = False
    title: str = ""
    detail: str = ""
    checked_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _node_port(node: dict) -> int:
    try:
        if node.get("port") not in (None, ""):
            return int(node["port"])
        listen = str(node.get("listen") or "")
        if ":" in listen:
            return int(listen.rsplit(":", 1)[1])
    except (TypeError, ValueError):
        pass
    return 0


def _resolve_target_meta(
    active_port: int,
    rule,
    nodes: list[dict],
    chains_data: Optional[dict],
    chain_state: Optional[dict],
) -> tuple[str, str, str, str, bool, str]:
    """Resolve (target_name, expected_ip, expected_source, country, is_rotating_chain, pinned_ip)
    for the active port of an app rule."""
    by_sid = {str(n.get("sid") or ""): n for n in nodes if isinstance(n, dict) and n.get("sid")}
    by_port = {_node_port(n): n for n in nodes if isinstance(n, dict) and _node_port(n)}

    # 1. Check if active_port belongs to a chain assigned to this app
    if chains_data and getattr(rule, "chains", None):
        for cid in rule.chains:
            chain = next(
                (c for c in (chains_data.get("chains") or []) if isinstance(c, dict) and c.get("id") == cid),
                None,
            )
            if not chain or int(chain.get("port") or 0) != int(active_port):
                continue
            target_name = str(chain.get("name") or cid)
            st = (chain_state or {}).get(cid) if isinstance(chain_state, dict) else None
            st = st if isinstance(st, dict) else {}
            expected_ip = str(st.get("exit_ip") or "").strip()
            expected_source = "verified_exit" if expected_ip else ""
            country = str(st.get("country") or "").strip()
            if country == "Unknown":
                country = ""
            hops = chain.get("hops") or []
            exit_hop = hops[-1] if hops and isinstance(hops[-1], dict) else {}
            is_rotating = bool(
                exit_hop.get("set")
                or exit_hop.get("sets")
                or exit_hop.get("fast")
                or exit_hop.get("parallel")
                or len(exit_hop.get("pool") or []) > 1
                or len(getattr(rule, "ports", [])) > 1
            )
            pinned_ip = ""
            if exit_hop.get("kind") == "proxy":
                exit_node = by_sid.get(str(exit_hop.get("ref") or ""))
                if exit_node:
                    pinned_ip = str(exit_node.get("expected_ip") or "").strip()
                    if not expected_ip:
                        ip_shown = str(exit_node.get("ip_shown") or exit_node.get("ip") or "").strip()
                        if ip_shown:
                            expected_ip = ip_shown
                            expected_source = "verified_exit"
                        else:
                            resolved = _resolve_host_from_url(str(exit_node.get("url") or ""))
                            if resolved:
                                expected_ip = resolved
                                expected_source = "entry_host"
                    if not country:
                        c = str(exit_node.get("country") or "").strip()
                        if c and c != "Unknown":
                            country = c
            return target_name, expected_ip, expected_source, country, is_rotating, pinned_ip

    # 2. Direct proxy node matching active_port
    node = by_port.get(int(active_port))
    if node is None:
        for sid in getattr(rule, "sids", ()) or ():
            cand = by_sid.get(sid)
            if cand and _node_port(cand) == int(active_port):
                node = cand
                break
    if node is not None:
        target_name = str(node.get("name") or node.get("sid") or f":{active_port}")
        pinned_ip = str(node.get("expected_ip") or "").strip()
        ip_shown = str(node.get("ip_shown") or node.get("ip") or "").strip()
        if pinned_ip:
            expected_ip, expected_source = pinned_ip, "pinned"
        elif ip_shown:
            expected_ip, expected_source = ip_shown, "verified_exit"
        else:
            resolved = _resolve_host_from_url(str(node.get("url") or ""))
            expected_ip = resolved
            expected_source = "entry_host" if resolved else ""
        country = str(node.get("country") or "").strip()
        if country == "Unknown":
            country = ""
        is_rotating = len(getattr(rule, "ports", [])) > 1
        return target_name, expected_ip, expected_source, country, is_rotating, pinned_ip

    return f":{active_port}", "", "", "", len(getattr(rule, "ports", [])) > 1, ""


def verify_app_ip(
    inst_entry: dict,
    app_entry: dict,
    apps_data: dict,
    nodes: list[dict],
    chains_data: Optional[dict] = None,
    chain_state: Optional[dict] = None,
    *,
    tun_status_fn: Callable[[], tuple[bool, str]] = active_tun_status,
    port_listening_fn: Callable[[str, int], bool] = is_port_listening,
    fetch_socks_ip_fn: Callable[[int], tuple[str, str]] = fetch_live_ip_via_socks,
    fetch_direct_ip_fn: Callable[[], str] = fetch_direct_ip,
) -> VerifyResult:
    """Verify TUN routing and live outgoing IP for a configured application."""
    import apps_model

    now = time.time()
    app_sys = str(app_entry.get("sys") or "")
    app_name = str(app_entry.get("name") or app_entry.get("exe") or app_sys)
    exe = str(app_entry.get("exe") or "")

    # 1. Check Watcher / auto / TUN status
    if not apps_data.get("watcher"):
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            tun_ok=False,
            title="TUN приложений выключен",
            detail="Watcher выключен — трафик может идти мимо прокси!",
            checked_at=now,
        )

    if not inst_entry.get("auto", True):
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            tun_ok=False,
            title="Автоподъём выключен",
            detail=f"У «{inst_entry.get('name', 'группы')}» выключен Автоподъём — трафик идёт мимо прокси!",
            checked_at=now,
        )

    tun_up, tun_name = tun_status_fn()
    if not tun_up:
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            tun_ok=False,
            title="TUN не активен!",
            detail="Адаптер v2s-system / v2s-apps не запущен — возможна утечка IP!",
            checked_at=now,
        )

    # 2. Resolve assigned proxy/chain ports
    rules = apps_model.rules(apps_data, nodes, only_auto=False, chains=chains_data)
    rule = next((r for r in rules if any(a.lower() == exe.lower() for a in r.apps)), None)
    if rule is None or not rule.ports:
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            tun_name=tun_name,
            tun_ok=True,
            title="Прокси не назначен",
            detail="Для приложения нет активного прокси или цепочки с портом",
            checked_at=now,
        )

    # Collect listening ports in mihomo fallback order
    listening_ports = [int(p) for p in rule.ports if port_listening_fn("127.0.0.1", int(p))]

    if not listening_ports:
        first_port = int(rule.ports[0])
        target_name, expected_ip, _src, country, _rot, _pin = _resolve_target_meta(
            first_port, rule, nodes, chains_data, chain_state
        )
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=first_port,
            target_name=target_name,
            expected_ip=expected_ip,
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title="Прокси недоступен",
            detail=f"Порт :{first_port} ({target_name}) не слушает — проверьте прокси!",
            checked_at=now,
        )

    # 3. Live IP check across listening ports in fallback order (mirrors mihomo fallback group)
    active_port = listening_ports[0]
    detected_ip, live_country = "", ""
    for cand_port in listening_ports:
        cand_ip, cand_country = fetch_socks_ip_fn(cand_port)
        if cand_ip:
            active_port = cand_port
            detected_ip, live_country = cand_ip, cand_country
            break

    target_name, expected_ip, expected_source, expected_country, is_rotating, pinned_ip = _resolve_target_meta(
        active_port, rule, nodes, chains_data, chain_state
    )
    country = live_country or expected_country

    if not detected_ip:
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=active_port,
            target_name=target_name,
            detected_ip="",
            expected_ip=expected_ip,
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title="Ошибка IP: Недоступен",
            detail=f"Прокси {target_name} (:{active_port}) не отвечает на проверку IP!",
            checked_at=now,
        )

    # 4. Evaluate match + direct ISP leak guard
    if pinned_ip:
        if detected_ip == pinned_ip:
            return VerifyResult(
                ok=True,
                app_sys=app_sys,
                app_name=app_name,
                exe=exe,
                port=active_port,
                target_name=target_name,
                detected_ip=detected_ip,
                expected_ip=pinned_ip,
                country=country,
                tun_name=tun_name,
                tun_ok=True,
                title=f"IP: {detected_ip}" + (f" ({country})" if country else ""),
                detail=f"IP совпадает ({target_name}) · TUN {tun_name}",
                checked_at=now,
            )
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=active_port,
            target_name=target_name,
            detected_ip=detected_ip,
            expected_ip=pinned_ip,
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title=f"Несовпадение IP: {detected_ip}",
            detail=f"Ожидался закреплённый: {pinned_ip} ({target_name})!",
            checked_at=now,
        )

    if expected_ip and detected_ip == expected_ip:
        return VerifyResult(
            ok=True,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=active_port,
            target_name=target_name,
            detected_ip=detected_ip,
            expected_ip=expected_ip,
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title=f"IP: {detected_ip}" + (f" ({country})" if country else ""),
            detail=f"IP совпадает с {target_name} · TUN {tun_name}",
            checked_at=now,
        )

    # Expected IP differs or was not yet cached -> check direct ISP IP to guard against leaks
    direct_ip = ""
    try:
        direct_ip = str(fetch_direct_ip_fn() or "").strip()
    except Exception:
        direct_ip = ""

    if direct_ip and detected_ip == direct_ip:
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=active_port,
            target_name=target_name,
            detected_ip=detected_ip,
            expected_ip=expected_ip or f"прокси {target_name}",
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title=f"Утечка прямого IP: {detected_ip}",
            detail=f"Выходной IP совпадает с прямым ISP! Ожидался {expected_ip or target_name}",
            checked_at=now,
        )

    if expected_ip:
        if expected_source == "entry_host" or is_rotating:
            return VerifyResult(
                ok=True,
                app_sys=app_sys,
                app_name=app_name,
                exe=exe,
                port=active_port,
                target_name=target_name,
                detected_ip=detected_ip,
                expected_ip=expected_ip,
                country=country,
                tun_name=tun_name,
                tun_ok=True,
                title=f"IP: {detected_ip}" + (f" ({country})" if country else ""),
                detail=f"Выход через {target_name} · TUN {tun_name}",
                checked_at=now,
            )
        return VerifyResult(
            ok=False,
            app_sys=app_sys,
            app_name=app_name,
            exe=exe,
            port=active_port,
            target_name=target_name,
            detected_ip=detected_ip,
            expected_ip=expected_ip,
            country=country,
            tun_name=tun_name,
            tun_ok=True,
            title=f"Ошибка IP: {detected_ip}",
            detail=f"Ожидался: {expected_ip} ({target_name})!",
            checked_at=now,
        )

    # No expected IP known beforehand, but live SOCKS5 returned a non-ISP IP
    return VerifyResult(
        ok=True,
        app_sys=app_sys,
        app_name=app_name,
        exe=exe,
        port=active_port,
        target_name=target_name,
        detected_ip=detected_ip,
        expected_ip="",
        country=country,
        tun_name=tun_name,
        tun_ok=True,
        title=f"IP: {detected_ip}" + (f" ({country})" if country else ""),
        detail=f"Прокси {target_name} активен · TUN {tun_name}",
        checked_at=now,
    )


# ── macOS-style dark floating notification toast ────────────────────────────────────────────────────────────


def _apply_noactivate_styles(hwnd: int, click_through: bool = False) -> None:
    if sys.platform != "win32" or not hwnd:
        return
    try:
        u32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_NOACTIVATE = 0x08000000
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TRANSPARENT = 0x00000020
        ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
        if click_through:
            ex |= WS_EX_TRANSPARENT
        u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
    except Exception:
        pass


def _capture_hwnd_png(hwnd: int, out_path: str) -> bool:
    """Capture a window via PrintWindow(PW_RENDERFULLCONTENT) into PNG without screen grab."""
    if sys.platform != "win32" or not hwnd:
        return False
    from ctypes import wintypes

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32
    rect = RECT()
    u32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = max(1, rect.right - rect.left), max(1, rect.bottom - rect.top)
    hdc = u32.GetWindowDC(hwnd)
    mem_dc = g32.CreateCompatibleDC(hdc)
    bmp = g32.CreateCompatibleBitmap(hdc, w, h)
    old = g32.SelectObject(mem_dc, bmp)
    try:
        u32.PrintWindow(hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT
        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        buf = (ctypes.c_ubyte * (w * h * 4))()
        g32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        try:
            from PIL import Image
            img = Image.frombuffer("RGBA", (w, h), bytes(buf), "raw", "BGRA", 0, 1)
            img.save(out_path)
            return True
        except ImportError:
            # Minimal stdlib PNG writer (BGRA -> RGB)
            import struct
            import zlib
            raw_rows = bytearray()
            raw_bytes = bytes(buf)
            stride = w * 4
            for y in range(h):
                raw_rows.append(0)
                row = raw_bytes[y * stride:(y + 1) * stride]
                for x in range(0, stride, 4):
                    raw_rows.extend((row[x + 2], row[x + 1], row[x]))

            def _chunk(tag: bytes, payload: bytes) -> bytes:
                return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

            png = (
                b"\x89PNG\r\n\x1a\n"
                + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                + _chunk(b"IDAT", zlib.compress(bytes(raw_rows), 6))
                + _chunk(b"IEND", b"")
            )
            Path(out_path).write_bytes(png)
            return True
    finally:
        g32.SelectObject(mem_dc, old)
        g32.DeleteObject(bmp)
        g32.DeleteDC(mem_dc)
        u32.ReleaseDC(hwnd, hdc)


def show_app_toast(
    success: bool,
    app_label: str,
    main_text: str,
    sub_text: str,
    *,
    badge_text: str = "",
    shot_path: str = "",
) -> None:
    """Render a HiDPI glass floating notification toast in the bottom-right corner without stealing focus."""
    try:
        from vless2socks import toast_ui
        toast_ui.show_toast(
            status="success" if success else "error",
            app_label=app_label,
            main_text=main_text,
            sub_text=sub_text,
            badge_text=badge_text or HOST_NAME,
            duration_ms=4200 if success else 5500,
            position="bottom-right",
            shot_path=shot_path,
        )
    except Exception:
        pass


def spawn_detached_toast(result: VerifyResult, badge_text: str = "") -> None:
    """Spawn the HiDPI glass toast in an independent detached pythonw process (non-blocking)."""
    if sys.platform != "win32":
        return
    app_label = f"{result.app_name} (:{result.port})" if result.port else result.app_name
    main_text = result.title or (f"IP: {result.detected_ip}" if result.ok else "Ошибка IP")
    sub_text = result.detail or ""
    try:
        from vless2socks import toast_ui
        if toast_ui.spawn_toast(
            status="success" if result.ok else "error",
            app_label=app_label,
            main_text=main_text,
            sub_text=sub_text,
            badge_text=badge_text or HOST_NAME,
            duration_ms=4200 if result.ok else 5500,
            position="bottom-right",
        ):
            return
    except Exception:
        pass

    py_dir = os.path.dirname(sys.executable)
    pythonw = os.path.join(py_dir, "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable

    cmd = [
        pythonw,
        os.path.abspath(__file__),
        "--show-toast-only",
        "--status", "success" if result.ok else "failure",
        "--app-label", app_label,
        "--main-text", main_text,
        "--sub-text", sub_text,
        "--badge", badge_text or HOST_NAME,
    ]
    flags = 0x08000000 | 0x00000008 | 0x00000200  # CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    except Exception:
        try:
            subprocess.Popen(cmd, close_fds=True)
        except Exception:
            pass


# ── Background monitor with child-process session deduplication ─────────────────────────────────────────────


class AppLaunchIpGuard:
    """Watches for newly launched applications listed in settings.json['apps'] and verifies their proxy IP.

    Deduplication:
    - Initial poll captures already-running apps without showing toasts.
    - While an app has >= 1 running process, additional child processes (Electron/Chromium/WebView2)
      do not re-trigger checks.
    - When all processes of an exe exit, an EXIT_GRACE_S window absorbs brief updater/relaunch bounces;
      afterward the session closes and the next fresh launch triggers a new check (also bounded by
      SESSION_COOLDOWN_S).
    """

    def __init__(
        self,
        *,
        load_apps: Optional[Callable[[], dict]] = None,
        load_chains: Optional[Callable[[], Optional[dict]]] = None,
        load_chain_state: Optional[Callable[[], dict]] = None,
        load_nodes: Optional[Callable[[], list[dict]]] = None,
        is_enabled_fn: Callable[[], bool] = is_enabled,
        snapshot_procs: Callable[[], dict[str, set[int]]] = snapshot_process_pids,
        tun_status_fn: Callable[[], tuple[bool, str]] = active_tun_status,
        verify_fn: Optional[Callable[..., VerifyResult]] = None,
        notify_fn: Callable[[VerifyResult], Any] = spawn_detached_toast,
        clock: Callable[[], float] = time.monotonic,
        on_log: Optional[Callable[[str], Any]] = None,
        poll_interval_s: float = POLL_INTERVAL_S,
        session_cooldown_s: float = SESSION_COOLDOWN_S,
        exit_grace_s: float = EXIT_GRACE_S,
        run_async: bool = True,
    ) -> None:
        self._load_apps = load_apps or self._default_load_apps
        self._load_chains = load_chains or self._default_load_chains
        self._load_chain_state = load_chain_state or self._default_load_chain_state
        self._load_nodes = load_nodes or self._default_load_nodes
        self._is_enabled = is_enabled_fn
        self._snapshot_procs = snapshot_procs
        self._tun_status_fn = tun_status_fn
        self._verify_fn = verify_fn or verify_app_ip
        self._notify_fn = notify_fn
        self._clock = clock
        self._log = on_log or (lambda _msg: None)
        self.poll_interval_s = max(0.3, float(poll_interval_s))
        self.session_cooldown_s = max(0.0, float(session_cooldown_s))
        self.exit_grace_s = max(0.0, float(exit_grace_s))
        self._run_async = bool(run_async)

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._initialized = False
        self._active_exes: set[str] = set()
        self._active_pids: dict[str, set[int]] = {}
        self._absent_since: dict[str, float] = {}
        self._last_checked: dict[str, float] = {}
        self._in_flight: set[str] = set()
        self._results: dict[str, VerifyResult] = {}

    @staticmethod
    def _default_load_apps() -> dict:
        import apps_model
        return apps_model.load()

    @staticmethod
    def _default_load_chains() -> Optional[dict]:
        try:
            import chains_model
            return chains_model.load()
        except Exception:
            return None

    @staticmethod
    def _default_load_chain_state() -> dict:
        try:
            import chains_model
            return chains_model.load_state()
        except Exception:
            return {}

    @staticmethod
    def _default_load_nodes() -> list[dict]:
        try:
            with open(APP_DIR / "instances.json", "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def recent_results(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: v.to_dict() for k, v in self._results.items()}

    def _monitored_apps(self, apps_data: dict) -> dict[str, tuple[dict, dict]]:
        """Map exe.lower() -> (inst, app) for apps that have at least one configured subgroup."""
        out: dict[str, tuple[dict, dict]] = {}
        for inst in (apps_data or {}).get("instances") or []:
            if not isinstance(inst, dict):
                continue
            for app in inst.get("apps") or []:
                if not isinstance(app, dict):
                    continue
                exe = str(app.get("exe") or "").strip().lower()
                subs = [s for s in (app.get("subs") or []) if isinstance(s, dict) and s.get("proxies")]
                if not exe or not subs or exe in out:
                    continue
                out[exe] = (inst, app)
        return out

    def poll_once(self) -> list[str]:
        """Run one monitoring tick. Returns list of exe names (lower) newly dispatched for IP check."""
        try:
            if not self._is_enabled():
                return []
            apps_data = self._load_apps()
        except Exception:
            return []

        monitored = self._monitored_apps(apps_data)
        if not monitored:
            with self._lock:
                self._active_exes.clear()
                self._active_pids.clear()
                self._absent_since.clear()
                self._initialized = True
            return []

        procs = self._snapshot_procs()
        now = self._clock()
        triggered: list[tuple[str, dict, dict]] = []

        with self._lock:
            # Drop stale state for exes no longer in monitored list
            stale = set(self._active_exes) - set(monitored)
            for s in stale:
                self._active_exes.discard(s)
                self._active_pids.pop(s, None)
                self._absent_since.pop(s, None)

            if not self._initialized:
                for exe_low in monitored:
                    pids = procs.get(exe_low)
                    if pids:
                        self._active_exes.add(exe_low)
                        self._active_pids[exe_low] = set(pids)
                self._initialized = True
                return []

            for exe_low, (inst, app) in monitored.items():
                cur_pids = procs.get(exe_low)
                if cur_pids:
                    self._absent_since.pop(exe_low, None)
                    prev_pids = self._active_pids.get(exe_low)
                    # New session if exe wasn't active OR all previous PIDs exited and a disjoint
                    # new process tree appeared (e.g. user closed & reopened app within 1-3 s).
                    new_session = (exe_low not in self._active_exes) or (
                        bool(prev_pids) and cur_pids.isdisjoint(prev_pids)
                    )
                    self._active_exes.add(exe_low)
                    self._active_pids[exe_low] = set(cur_pids)
                    if new_session:
                        last_t = self._last_checked.get(exe_low, -1e9)
                        if (now - last_t) >= self.session_cooldown_s and exe_low not in self._in_flight:
                            self._last_checked[exe_low] = now
                            self._in_flight.add(exe_low)
                            triggered.append((exe_low, inst, app))
                else:
                    if exe_low in self._active_exes:
                        since = self._absent_since.setdefault(exe_low, now)
                        if (now - since) >= self.exit_grace_s:
                            self._active_exes.discard(exe_low)
                            self._active_pids.pop(exe_low, None)
                            self._absent_since.pop(exe_low, None)

        for exe_low, inst, app in triggered:
            if self._run_async:
                threading.Thread(
                    target=self._run_check,
                    args=(exe_low, inst, app, apps_data),
                    daemon=True,
                    name=f"app-ip-check-{app.get('sys', exe_low)}",
                ).start()
            else:
                self._run_check(exe_low, inst, app, apps_data)

        return [exe_low for exe_low, _, _ in triggered]

    def _run_check(self, exe_low: str, inst: dict, app: dict, apps_data: dict) -> VerifyResult:
        try:
            nodes = self._load_nodes() or []
            chains_data = self._load_chains()
            chain_state = self._load_chain_state() or {}
            res = self._verify_fn(
                inst,
                app,
                apps_data,
                nodes,
                chains_data,
                chain_state,
                tun_status_fn=self._tun_status_fn,
            )
            with self._lock:
                if res.app_sys:
                    self._results[res.app_sys] = res
                self._results[exe_low] = res
            icon = "✅" if res.ok else "⚠️"
            self._log(f"{icon} [App IP] {res.app_name} ({res.exe}): {res.title} — {res.detail}")
            try:
                self._notify_fn(res)
            except Exception as exc:
                self._log(f"⚠️ [App IP] toast error: {exc}")
            return res
        except Exception as exc:
            err_res = VerifyResult(
                ok=False,
                app_sys=str(app.get("sys") or ""),
                app_name=str(app.get("name") or exe_low),
                exe=str(app.get("exe") or exe_low),
                title="Ошибка проверки IP",
                detail=str(exc),
                checked_at=time.time(),
            )
            self._log(f"⚠️ [App IP] {exe_low}: {exc}")
            return err_res
        finally:
            with self._lock:
                self._in_flight.discard(exe_low)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once()
            except Exception as exc:
                self._log(f"⚠️ [App IP] monitor error: {exc}")
            self._stop.wait(self.poll_interval_s)

    def start(self) -> "AppLaunchIpGuard":
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True, name="app-launch-ip-guard")
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="App launch IP verification and macOS-style toast.")
    parser.add_argument("--show-toast-only", action="store_true", help="Render notification toast and exit")
    parser.add_argument("--status", choices=["success", "failure"], default="success")
    parser.add_argument("--app-label", default="Discord (:20102)")
    parser.add_argument("--main-text", default="IP: 203.0.113.10 (Germany)")
    parser.add_argument("--sub-text", default="IP совпадает с прокси · TUN v2s-system")
    parser.add_argument("--badge", default=HOST_NAME)
    parser.add_argument("--shot", default="", help="Render toast invisibly and save PNG screenshot")
    args = parser.parse_args(argv)

    if args.show_toast_only or args.shot:
        if not args.shot:
            try:
                from vless2socks import toast_ui
                toast_ui._enable_dpi_awareness()
            except Exception:
                pass
        show_app_toast(
            success=(args.status == "success"),
            app_label=args.app_label,
            main_text=args.main_text,
            sub_text=args.sub_text,
            badge_text=args.badge,
            shot_path=args.shot,
        )
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
