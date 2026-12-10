"""Tests for vless2socks.app_ip_guard (app launch IP check, child-process dedup, leak guard, API)."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parent
REPO = BACKEND.parent.parent
for p in (str(REPO), str(BACKEND)):
    if p not in sys.path:
        sys.path.insert(0, p)

import apps_model  # noqa: E402
from vless2socks.app_ip_guard import AppLaunchIpGuard, VerifyResult, verify_app_ip  # noqa: E402


def _make_apps_and_nodes():
    apps = apps_model.empty()
    apps["watcher"] = True
    inst = apps_model.add_instance(apps, "Приложение1")
    discord = apps_model.add_app(apps, inst["id"], "Discord.exe")
    apps_model.set_proxies(discord, "vless", ["Proxy-1"])
    antigrav = apps_model.add_app(apps, inst["id"], "Antigravity.exe")
    apps_model.put_chain_first(antigrav, "chain-41")
    nodes = [
        {"sid": "Proxy-1", "name": "DE-1", "port": 1081, "running": True, "ip_shown": "45.10.20.30", "country": "Germany"},
        {"sid": "Proxy-2", "name": "NL-exit", "port": 1082, "running": True, "ip_shown": "91.20.30.40", "country": "Netherlands"},
    ]
    chains = {
        "chains": [
            {
                "id": "chain-41",
                "name": "AGY Chain",
                "port": 20141,
                "hops": [{"kind": "proxy", "ref": "Proxy-1"}, {"kind": "proxy", "ref": "Proxy-2"}],
            }
        ]
    }
    chain_state = {"chain-41": {"ok": True, "exit_ip": "91.20.30.40", "country": "Netherlands"}}
    return apps, inst, discord, antigrav, nodes, chains, chain_state


def test_verify_app_ip_match_proxy_and_chain():
    apps, inst, discord, antigrav, nodes, chains, chain_state = _make_apps_and_nodes()

    res = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-system"),
        port_listening_fn=lambda _h, p: p == 1081,
        fetch_socks_ip_fn=lambda p: ("45.10.20.30", "Germany"),
        fetch_direct_ip_fn=lambda: "1.2.3.4",
    )
    assert res.ok is True
    assert res.detected_ip == "45.10.20.30"
    assert res.tun_ok is True
    assert "v2s-system" in res.detail

    res_c = verify_app_ip(
        inst, antigrav, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-system"),
        port_listening_fn=lambda _h, p: p == 20141,
        fetch_socks_ip_fn=lambda p: ("91.20.30.40", "Netherlands"),
        fetch_direct_ip_fn=lambda: "1.2.3.4",
    )
    assert res_c.ok is True
    assert res_c.port == 20141
    assert res_c.detected_ip == "91.20.30.40"

    # Fallback chain: primary port listens but fails IP check -> falls over to healthy 2nd chain
    chains["chains"].append({
        "id": "chain-42",
        "name": "Fallback Chain",
        "port": 20142,
        "hops": [{"kind": "proxy", "ref": "Proxy-1"}],
    })
    chain_state["chain-42"] = {"ok": True, "exit_ip": "45.10.20.30", "country": "Germany"}
    antigrav["subs"] = [{"proto": "chain", "proxies": ["chain-41", "chain-42"]}]
    res_fb = verify_app_ip(
        inst, antigrav, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-system"),
        port_listening_fn=lambda _h, p: p in (20141, 20142),
        fetch_socks_ip_fn=lambda p: ("", "") if p == 20141 else ("45.10.20.30", "Germany"),
        fetch_direct_ip_fn=lambda: "1.2.3.4",
    )
    assert res_fb.ok is True
    assert res_fb.port == 20142
    assert res_fb.target_name == "Fallback Chain"
    assert res_fb.detected_ip == "45.10.20.30"


def test_verify_app_ip_warns_when_tun_or_watcher_off():
    apps, inst, discord, _ag, nodes, chains, chain_state = _make_apps_and_nodes()

    res_no_tun = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (False, ""),
        port_listening_fn=lambda _h, _p: True,
        fetch_socks_ip_fn=lambda _p: ("45.10.20.30", "Germany"),
    )
    assert res_no_tun.ok is False
    assert res_no_tun.tun_ok is False
    assert "TUN" in res_no_tun.title

    apps["watcher"] = False
    res_no_watcher = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-system"),
    )
    assert res_no_watcher.ok is False
    assert "Watcher" in res_no_watcher.detail


def test_verify_app_ip_detects_isp_leak_and_mismatch():
    apps, inst, discord, _ag, nodes, chains, chain_state = _make_apps_and_nodes()

    # Direct ISP leak
    res_leak = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-apps"),
        port_listening_fn=lambda _h, p: p == 1081,
        fetch_socks_ip_fn=lambda _p: ("1.2.3.4", "Russia"),
        fetch_direct_ip_fn=lambda: "1.2.3.4",
    )
    assert res_leak.ok is False
    assert "Утечка" in res_leak.title

    # Mismatch against verified expected_ip
    res_mis = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-apps"),
        port_listening_fn=lambda _h, p: p == 1081,
        fetch_socks_ip_fn=lambda _p: ("88.77.66.55", "France"),
        fetch_direct_ip_fn=lambda: "1.2.3.4",
    )
    assert res_mis.ok is False
    assert "45.10.20.30" in res_mis.detail

    # Proxy port down
    res_down = verify_app_ip(
        inst, discord, apps, nodes, chains, chain_state,
        tun_status_fn=lambda: (True, "v2s-apps"),
        port_listening_fn=lambda _h, _p: False,
    )
    assert res_down.ok is False
    assert "1081" in res_down.detail


def test_guard_child_process_dedup_and_session_lifecycle():
    apps, _inst, _discord, _ag, nodes, chains, chain_state = _make_apps_and_nodes()
    now = [100.0]
    procs = [{"discord.exe": {1001}}]  # Discord already running at startup
    notified: list[VerifyResult] = []

    guard = AppLaunchIpGuard(
        load_apps=lambda: apps,
        load_chains=lambda: chains,
        load_chain_state=lambda: chain_state,
        load_nodes=lambda: nodes,
        is_enabled_fn=lambda: True,
        snapshot_procs=lambda: dict(procs[0]),
        tun_status_fn=lambda: (True, "v2s-system"),
        verify_fn=lambda inst, app, *_a, **_kw: VerifyResult(
            ok=True, app_sys=app["sys"], app_name=app["name"], exe=app["exe"],
            port=20141, detected_ip="91.20.30.40", title="IP: 91.20.30.40", detail="OK",
        ),
        notify_fn=lambda res: notified.append(res),
        clock=lambda: now[0],
        session_cooldown_s=20.0,
        exit_grace_s=4.0,
        run_async=False,
    )

    # Baseline poll: already-running Discord must NOT trigger a toast
    assert guard.poll_once() == []
    assert len(notified) == 0

    # New launch of Antigravity (1st process) -> triggers ONCE
    now[0] = 102.0
    procs[0]["antigravity.exe"] = {2001}
    assert guard.poll_once() == ["antigravity.exe"]
    assert len(notified) == 1

    # Electron spawns 5 child processes -> MUST NOT trigger again
    now[0] = 103.5
    procs[0]["antigravity.exe"] = {2001, 2002, 2003, 2004, 2005, 2006}
    assert guard.poll_once() == []
    assert len(notified) == 1

    # Brief exit (< exit_grace_s) and relaunch -> MUST NOT trigger again
    now[0] = 106.0
    procs[0].pop("antigravity.exe")
    assert guard.poll_once() == []
    now[0] = 108.0
    procs[0]["antigravity.exe"] = {3001}
    assert guard.poll_once() == []
    assert len(notified) == 1

    # Full exit (> exit_grace_s) and relaunch after cooldown -> triggers fresh check
    now[0] = 110.0
    procs[0].pop("antigravity.exe")
    assert guard.poll_once() == []
    now[0] = 115.0  # > 4s absent -> session closes
    assert guard.poll_once() == []
    now[0] = 125.0  # > 20s since 102.0 -> fresh launch triggers
    procs[0]["antigravity.exe"] = {4001}
    assert guard.poll_once() == ["antigravity.exe"]
    assert len(notified) == 2

    # Quick restart of baseline app (PID turnover with NO 0-process gap!) -> triggers immediately
    now[0] = 126.0
    procs[0]["discord.exe"] = {5001, 5002}
    assert guard.poll_once() == ["discord.exe"]
    assert len(notified) == 3

    # Additional child process on same root PID -> MUST NOT re-trigger
    now[0] = 150.0
    procs[0]["discord.exe"] = {5001, 5002, 5003}
    assert guard.poll_once() == []
    assert len(notified) == 3

    # Quick 1s restart after cooldown (disjoint new PIDs) -> triggers immediately
    now[0] = 151.0
    procs[0]["discord.exe"] = {6001}
    assert guard.poll_once() == ["discord.exe"]
    assert len(notified) == 4


def test_mod_apps_launch_ip_check_api_and_verify(tmp_path):
    os.environ["PROTO_DATA_DIR"] = str(tmp_path / "sb_ip_check")
    import server
    server = importlib.reload(server)
    server.configure("sandbox")
    from fastapi.testclient import TestClient

    with TestClient(server.app) as c:
        assert c.post("/api/main/sandbox/reset").status_code == 200
        # Default ON
        assert c.get("/api/main/mod/apps/launch_ip_check").json() == {"enabled": True}
        assert c.get("/api/main/mod/apps/state").json()["launch_ip_check"] is True
        # Invalid body -> 422
        assert c.put("/api/main/mod/apps/launch_ip_check", json={"enabled": "yes"}).status_code == 422
        # Toggle OFF -> ON
        assert c.put("/api/main/mod/apps/launch_ip_check", json={"enabled": False}).json() == {"enabled": False}
        assert c.get("/api/main/mod/apps/state").json()["launch_ip_check"] is False
        assert c.put("/api/main/mod/apps/launch_ip_check", json={"enabled": True}).json() == {"enabled": True}
        # On-demand verify_ip in sandbox
        r = c.post("/api/main/mod/apps/verify_ip", json={"sys": "discord1"})
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True
        assert body["app_sys"] == "discord1"
        assert body["detected_ip"] == "203.0.113.200"
        assert c.post("/api/main/mod/apps/verify_ip", json={"sys": "missing99"}).status_code == 404


def test_toast_ui_render_bgra_slots_and_headless_shot(tmp_path):
    import subprocess
    from vless2socks import toast_ui

    assert toast_ui.normalize_status("ok") == "success"
    assert toast_ui.normalize_status("failure") == "error"
    assert toast_ui.normalize_status("warn") == "warning"
    assert toast_ui.normalize_status("info") == "info"

    s1, t1 = toast_ui._claim_slot()
    s2, t2 = toast_ui._claim_slot()
    try:
        assert s1 != s2
    finally:
        toast_ui._release_slot(t1)
        toast_ui._release_slot(t2)

    host_py = REPO / ".venv" / "Scripts" / "python.exe"
    py_bin = str(host_py) if host_py.exists() else sys.executable
    shot = tmp_path / "glass_toast.png"
    r = subprocess.run(
        [
            py_bin,
            str(REPO / "vless2socks" / "app_ip_guard.py"),
            "--shot", str(shot),
            "--status", "success",
            "--app-label", "Ktalk (:1889)",
            "--main-text", "IP: 144.31.184.101 (Finland)",
            "--sub-text", "IP совпадает с Главный узел 2 · TUN v2s-system",
            "--badge", "vless2socks",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert r.returncode == 0, r.stderr
    assert shot.exists() and shot.stat().st_size > 8000

    try:
        import PIL  # noqa: F401
    except ImportError:
        return

    for st in ("success", "error", "warning", "info"):
        img = toast_ui.render_toast_image(
            st,
            "Ktalk (:1889)",
            "IP: 144.31.184.101 (Finland)",
            "IP совпадает с Главный узел 2 · TUN v2s-system",
            badge_text="vless2socks",
            scale=1.5,
            progress=0.65,
            hover=(st == "info"),
        )
        assert img.mode == "RGBA"
        assert img.size[0] > 500 and img.size[1] > 150
        raw = toast_ui._pil_to_premultiplied_bgra(img)
        assert len(raw) == img.size[0] * img.size[1] * 4
        updated = toast_ui._overlay_progress_bar(img, st, 1.5, 0.25)
        assert updated.size == img.size
