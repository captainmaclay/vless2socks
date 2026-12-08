"""Focused unit tests for System TUN resilience fixes:
1. Fallback proxy-group for `v2s-main` (`build_config`, `reload`, `gui._system_tun_spec`) + `reload()` hosts debounce.
2. Fast physical network-change wakeup (`net_changed.ts` signal, cold-boot `ERR_NO_EGRESS` preservation, Main/Reserve
   direct/donor proxy prioritization ahead of 30+ unrelated proxies).
3. Direct/donor VLESS inclusion in `gui._system_tun_direct()` (`xray-direct.exe` / `v2s-direct`) with strict LeakGuard
   exclusion of bridge-bound / reserved / explicit `through_main` nodes.

All state is isolated in temporary directories; live `settings.json`, `instances.json`, and running processes are never
read or touched. Compatible with both `unittest` and `pytest`.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_model as cm  # noqa: E402
import gui  # noqa: E402
import settings_manager as sm  # noqa: E402
from vless2socks import app_tun, system_tun as S  # noqa: E402
from vless2socks.xray import config_builder as cb  # noqa: E402

SECRET = "0123456789abcdef0123456789abcdef"
VLESS_URL = "vless://11111111-2222-3333-4444-555555555555@{host}:443?type=tcp&security=tls&sni={host}#{sid}"


def _vless(sid: str, host: str = "") -> str:
    return VLESS_URL.format(host=host or f"{sid.lower()}.example", sid=sid)


def _make_fake_app(tmp_path: Path, mod=None):
    """Construct a lightweight headless FakeApp with all VlessApp `_system_tun_*` methods (no Tk window)."""
    if mod is None:
        mod = mock.Mock()
        mod.status.return_value = {"state": "stopped", "running": False, "error": ""}
        mod.start.return_value = True
        mod.wait_started.return_value = {"state": "running", "running": True, "error": ""}
        mod.reload.return_value = True
        mod.SystemTunSpec = S.SystemTunSpec
        mod.is_no_egress_error = S.is_no_egress_error
        mod._socks_alive = lambda port, timeout=0.05: False
    attrs = {n: v for n, v in vars(gui.VlessApp).items() if "system_tun" in n.lower()}
    attrs["restart_proxies_throttled"] = gui.VlessApp.restart_proxies_throttled
    attrs["clear_node_tun_bypass"] = gui.VlessApp.clear_node_tun_bypass
    attrs["_system_tun_module"] = staticmethod(lambda: mod)
    logs: list[str] = []
    attrs["_log"] = lambda self_, text, *a, **k: logs.append(str(text))
    attrs["_safe_log_app"] = lambda self_, text: logs.append(str(text))
    attrs["after"] = lambda self_, ms, fn=None: fn() if fn else None
    app = type("FakeApp", (), attrs)()
    app.logs = logs
    app.instances = []
    app._chains_runtime_dir = tmp_path / "runtime" / "mods" / "chains"
    return app, mod


def _mk_inst(sid: str, port: int = 1080, *, host: str = "", url: str = "", running: bool = True,
             system_proxy: bool = False, **cfg_extra):
    inst = mock.Mock()
    inst.cfg = {
        "sid": sid,
        "url": url or _vless(sid, host),
        "listen": f"127.0.0.1:{port}",
        **cfg_extra,
    }
    inst.get_listen.return_value = ("127.0.0.1", str(port))
    inst.get_display_name.return_value = sid
    inst.running = running
    inst.is_transitioning = False
    inst._bridge_port = None
    inst._system_tun_mode = None
    inst._system_tun_restart_at = -1e9
    inst.healthy = True
    inst.is_system_proxy.return_value = system_proxy
    inst.is_reserved.return_value = bool(cfg_extra.get("chain_reserve"))
    inst._is_amneziawg.return_value = str(inst.cfg["url"]).lower().startswith(("amneziawg://", "awg://"))
    return inst


class _IsolatedSettingsCase(unittest.TestCase):
    """Redirect settings_manager.SETTINGS_FILE and ROOT_DIR to a temp dir so live files are never touched."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tmp_path = Path(self.tmp.name)
        p1 = mock.patch.object(sm, "SETTINGS_FILE", self.tmp_path / "settings.json")
        p2 = mock.patch.object(sm, "ROOT_DIR", self.tmp_path)
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        sm._cache = None
        self.addCleanup(setattr, sm, "_cache", None)


# ── 1. build_config fallback proxy-group ───────────────────────────────────────────────────────────────────


class BuildConfigFallbackGroupTest(unittest.TestCase):
    def test_empty_or_invalid_fallback_ports_keeps_single_socks_proxy(self):
        for fb in ([], [1888], [0, -1, 70000, True, False, "bad", 1888]):
            cfg = S.build_config(S.SystemTunSpec(socks_port=1888, egress="Wi-Fi", fallback_ports=fb))
            socks = [p for p in cfg["proxies"] if p["type"] == "socks5"]
            self.assertEqual(socks, [{
                "name": "v2s-main",
                "type": "socks5",
                "server": "127.0.0.1",
                "port": 1888,
                "udp": True,
            }])
            self.assertNotIn("proxy-groups", cfg)
            self.assertEqual(cfg["rules"][-1], "MATCH,v2s-main")
            self.assertEqual(cfg["dns"]["nameserver"], [
                "https://1.1.1.1/dns-query#v2s-main",
                "https://8.8.8.8/dns-query#v2s-main",
            ])

    def test_fallback_ports_builds_fallback_group_and_preserves_doh_and_app_rules(self):
        spec = S.SystemTunSpec(
            socks_port=1888,
            egress="Wi-Fi",
            fallback_ports=[1914, 1888, 1914, 1889],  # duplicate + primary port filtered out cleanly
            app_rules=[
                app_tun.AppRule(apps=["ktalk.exe"], ports=[1910, 1030], group="ktalk1"),
            ],
        )
        cfg = S.build_config(spec)
        by_name = {p["name"]: p for p in cfg["proxies"]}
        self.assertNotIn("v2s-main", by_name)
        self.assertEqual(by_name["v2s-main-primary"], {
            "name": "v2s-main-primary",
            "type": "socks5",
            "server": "127.0.0.1",
            "port": 1888,
            "udp": True,
        })
        self.assertEqual(by_name["v2s-main-fb-1"]["port"], 1914)
        self.assertEqual(by_name["v2s-main-fb-2"]["port"], 1889)
        self.assertEqual(by_name["v2s-direct"]["interface-name"], "Wi-Fi")

        groups = {g["name"]: g for g in cfg["proxy-groups"]}
        self.assertEqual(groups["v2s-main"], {
            "name": "v2s-main",
            "type": "fallback",
            "proxies": ["v2s-main-primary", "v2s-main-fb-1", "v2s-main-fb-2"],
            "url": "http://www.gstatic.com/generate_204",
            "interval": 10,
            "timeout": 3000,
            "lazy": False,
        })
        self.assertEqual(groups["app-ktalk1"]["proxies"], ["socks-1910", "socks-1030"])

        # Both MATCH and DoH #v2s-main resolve through the fallback proxy-group
        self.assertEqual(cfg["rules"][-1], "MATCH,v2s-main")
        self.assertTrue(all(ns.endswith("#v2s-main") for ns in cfg["dns"]["nameserver"]))


# ── 2. reload() fallback_ports update & hosts-only debounce ───────────────────────────────────────────────


class ReloadFallbackAndHostsDebounceTest(_IsolatedSettingsCase):
    def _setup_running_manager(self, clock_cell: list[float]):
        mgr_dir = self.tmp_path / "system-tun"
        mgr_dir.mkdir(parents=True, exist_ok=True)
        mgr = S.SystemTunManager(base_dir=mgr_dir, clock=lambda: clock_cell[0])
        calls: list[dict] = []

        def fake_put(url, body, headers, timeout):
            payload = json.loads(json.loads(body.decode("utf-8"))["payload"])
            calls.append({"url": url, "cfg": payload})
            return 204, ""

        mgr.http_put = fake_put
        (mgr_dir / "spec.json").write_text(json.dumps({
            "socks_port": 1888,
            "tun_name": "v2s-system",
            "egress": "Wi-Fi",
            "started": 1700000000.0,
            "controller_port": 19090,
            "controller_secret": SECRET,
        }), encoding="utf-8")
        (mgr_dir / "status.json").write_text(json.dumps({
            "state": "running",
            "msg": "",
            "pid": 4242,
            "ts": int(time.time() * 1000),
        }), encoding="utf-8-sig")
        return mgr, calls

    def test_reload_updates_fallback_ports_without_uac_and_debounces_hosts_churn(self):
        clock = [100.0]
        mgr, calls = self._setup_running_manager(clock)

        # Initial reload pushes hosts (no fallback ports yet)
        s0 = S.SystemTunSpec(socks_port=1888, direct_hosts={"a.example": ["1.1.1.1"]})
        self.assertIs(mgr.reload(s0), True)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("proxy-groups", calls[-1]["cfg"])

        # 3s later (< RELOAD_HOSTS_COOLDOWN_S = 15s): hosts-only update is debounced (no mihomo hot-reload storm)
        clock[0] = 103.0
        s_hosts_churn = S.SystemTunSpec(
            socks_port=1888,
            direct_hosts={"a.example": ["1.1.1.2"], "b.example": ["2.2.2.2"]},
        )
        self.assertIs(mgr.reload(s_hosts_churn), True)
        self.assertIs(mgr._reload_deferred, True)
        self.assertEqual(len(calls), 1)

        # 1s later (still inside 15s cooldown!): fallback_ports changes -> MUST reload IMMEDIATELY!
        clock[0] = 104.0
        s_fb = S.SystemTunSpec(
            socks_port=1888,
            direct_hosts={"a.example": ["1.1.1.2"], "b.example": ["2.2.2.2"]},
            fallback_ports=[1914, 1889],
        )
        self.assertIs(mgr.reload(s_fb), True)
        self.assertIs(mgr._reload_deferred, False)
        self.assertEqual(len(calls), 2)
        fb_grp = calls[-1]["cfg"]["proxy-groups"][0]
        self.assertEqual(fb_grp["name"], "v2s-main")
        self.assertEqual(fb_grp["proxies"], ["v2s-main-primary", "v2s-main-fb-1", "v2s-main-fb-2"])

        # Another hosts-only churn 2s after fallback reload -> debounced again
        clock[0] = 106.0
        s_hosts_2 = S.SystemTunSpec(
            socks_port=1888,
            direct_hosts={"a.example": ["1.1.1.9"], "b.example": ["2.2.2.2"]},
            fallback_ports=[1914, 1889],
        )
        self.assertIs(mgr.reload(s_hosts_2), True)
        self.assertIs(mgr._reload_deferred, True)
        self.assertEqual(len(calls), 2)

        # Once RELOAD_HOSTS_COOLDOWN_S (15s) passes -> deferred hosts update is sent cleanly
        clock[0] = 104.0 + S.RELOAD_HOSTS_COOLDOWN_S + 0.5
        self.assertIs(mgr.reload(s_hosts_2), True)
        self.assertIs(mgr._reload_deferred, False)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[-1]["cfg"]["hosts"]["a.example"], ["1.1.1.9"])

        # Immediate bypass also works for direct_programs and fallback_ports shrink inside cooldown
        clock[0] += 1.0
        s_prog = S.SystemTunSpec(
            socks_port=1888,
            direct_programs=[r"C:\proj\vless2socks\bin\xray-direct.exe"],
            direct_hosts={"a.example": ["1.1.1.9"], "b.example": ["2.2.2.2"]},
            fallback_ports=[1914],
        )
        self.assertIs(mgr.reload(s_prog), True)
        self.assertEqual(len(calls), 4)
        self.assertEqual(calls[-1]["cfg"]["proxy-groups"][0]["proxies"], ["v2s-main-primary", "v2s-main-fb-1"])

    def test_gui_system_tun_spec_collects_alive_reserve_and_secondary_main_ports(self):
        app, _mod = _make_fake_app(self.tmp_path)
        app.instances = [_mk_inst("V1", 1081), _mk_inst("V2", 1082), _mk_inst("V3", 1083)]
        sm.set_setting(cm.PARALLEL_NODES_KEY, True)
        sm.set_setting(cm.RESERVE2_KEY, {"enabled": True, "default_all": False})

        data = {
            "sets": [],
            "chains": [
                {"id": "chain-22", "name": "Главный узел", "service": "system_tun", "port": 1888,
                 "hops": [{"kind": "proxy", "ref": "V1", "pool": ["V1"]}]},
                {"id": "chain-38", "name": "Главный узел 2", "service": "system_tun_2", "port": 1889,
                 "hops": [{"kind": "proxy", "ref": "V2", "pool": ["V2"]}]},
                {"id": "chain-30", "name": "Резервный узел", "reserve_node": True, "port": 1914,
                 "hops": [{"kind": "proxy", "ref": "V3", "pool": ["V3"]}]},
                {"id": "chain-31", "name": "Резервный узел 2", "reserve_node": 2, "port": 1915,
                 "hops": [{"kind": "proxy", "ref": "V2", "pool": ["V2"]}]},
            ],
        }
        states = {
            "chain-22": {"running": True, "ok": True},
            "chain-30": {"running": True, "ok": True},   # alive Reserve 1 -> included (1914)
            "chain-31": {"running": True, "ok": False},  # failing Reserve 2 -> excluded
            "chain-38": {"running": True, "ok": True},   # alive Secondary Main 2 -> included (1889)
        }
        with mock.patch.object(cm, "load_state", lambda: states):
            setting = {"enabled": True, "port": 1888, "tun_name": "v2s-system",
                       "main2_enabled": True, "port2": 1889, "tun_slot": 1}
            spec = app._system_tun_spec(setting, data, frozenset({"V1", "V2", "V3"}))
            self.assertEqual(spec.socks_port, 1888)
            self.assertEqual(spec.fallback_ports, [1914, 1889])

            # If Reserve 1 is explicitly set to through_main, it is excluded from v2s-main fallback_ports (no loop)
            data["chains"][2]["through_main"] = True
            spec_no_loop = app._system_tun_spec(setting, data, frozenset({"V1", "V2", "V3"}))
            self.assertEqual(spec_no_loop.fallback_ports, [1889])

    def test_gui_reload_tick_pushes_fallback_ports_change_immediately_without_30s_gap(self):
        app, mod = _make_fake_app(self.tmp_path)
        app.instances = [_mk_inst("V1", 1081), _mk_inst("V2", 1082)]
        app._system_tun_running = True
        sm.set_setting(cm.PARALLEL_NODES_KEY, True)

        data = {
            "sets": [],
            "chains": [
                {"id": "chain-22", "name": "Главный узел", "service": "system_tun", "port": 1888,
                 "hops": [{"kind": "proxy", "ref": "V1", "pool": ["V1"]}]},
                {"id": "chain-30", "name": "Резервный узел", "reserve_node": True, "port": 1914,
                 "hops": [{"kind": "proxy", "ref": "V2", "pool": ["V2"]}]},
            ],
        }
        states = {
            "chain-22": {"running": True, "ok": True},
            "chain-30": {"running": False, "ok": False},
        }
        setting = {"enabled": True, "port": 1888, "tun_name": "v2s-system"}
        with mock.patch.object(cm, "load_state", lambda: states):
            init_spec = app._system_tun_spec(setting, data, frozenset({"V1", "V2"}))
            self.assertEqual(init_spec.fallback_ports, [])
            app._system_tun_conf = app._system_tun_conf_sig(init_spec)
            app._system_tun_reload_at = 1000.0  # just reloaded 1s ago (< SYSTEM_TUN_RELOAD_GAP_S = 30s)

            # Reserve 1 comes online 1s later -> fallback_ports changes [] -> [1914] -> reloads immediately!
            states["chain-30"] = {"running": True, "ok": True}
            app._system_tun_reload_tick(mod, setting, data, frozenset({"V1", "V2"}), now=1001.0)
            for t in list(threading.enumerate()):
                if t.name == "system-tun-reload":
                    t.join(5)

        mod.reload.assert_called_once()
        reloaded_spec = mod.reload.call_args[0][0]
        self.assertEqual(reloaded_spec.fallback_ports, [1914])


# ── 3. Fast physical network-change wakeup & Main/Reserve prioritization ───────────────────────────────────


class NetworkChangeWakeupAndPriorityTest(_IsolatedSettingsCase):
    def test_on_network_change_writes_net_changed_ts_and_preserves_cold_boot_vs_uac_semantics(self):
        import vless2socks.amneziawg as awg

        app, _mod = _make_fake_app(self.tmp_path)
        ts_path = self.tmp_path / "runtime" / "mods" / "chains" / "net_changed.ts"
        self.assertFalse(ts_path.exists())

        # Case A: cold-boot waiting for physical adapter -> wakes immediately, writes net_changed.ts, returns True
        app._system_tun_waiting_net = True
        app._system_tun_check_at = 500.0
        with mock.patch.object(awg, "invalidate_interface_cache") as inv:
            t_before = time.time()
            self.assertIs(app._system_tun_on_network_change(None, "10.87.42.181"), True)
            t_after = time.time()
        inv.assert_called_once()

        self.assertTrue(ts_path.exists())
        val_a = float(ts_path.read_text(encoding="utf-8").strip())
        self.assertTrue(t_before - 1.0 <= val_a <= t_after + 1.0)
        self.assertEqual(list(ts_path.parent.glob("*.tmp")), [])
        self.assertEqual(app._system_tun_check_at, -1e9)

        # Case B: real UAC rejection block -> still signals net_changed.ts for chains_watcher, but NEVER unblocks UAC
        app._system_tun_waiting_net = False
        app._system_tun_start_blocked = "запрос прав администратора (UAC) отклонён — без них TUN не создать"
        app._system_tun_tries = 2
        app._system_tun_check_at = 900.0

        self.assertIs(app._system_tun_on_network_change("192.168.1.199", "10.87.42.181"), False)
        self.assertTrue(app._system_tun_start_blocked.startswith("запрос прав администратора"))
        self.assertEqual(app._system_tun_tries, 2)
        self.assertEqual(app._system_tun_check_at, 900.0)
        val_b = float(ts_path.read_text(encoding="utf-8").strip())
        self.assertGreaterEqual(val_b, val_a)

        # Case C: IO failure writing net_changed.ts is swallowed silently without breaking wakeup
        with mock.patch.object(os, "replace", side_effect=OSError("disk full")):
            app._system_tun_waiting_net = True
            self.assertIs(app._system_tun_on_network_change("10.87.42.181", "192.168.1.50"), True)

    def test_prioritizes_main_and_reserve_direct_donor_proxies_ahead_of_30_unrelated_proxies(self):
        app, _mod = _make_fake_app(self.tmp_path)
        unrelated = [_mk_inst(f"U{i}", 1100 + i) for i in range(35)]
        main_hop = _mk_inst("M_HOP", 1201)
        rsv_hop = _mk_inst("R_HOP", 1202)
        donor_hop = _mk_inst("D_DONOR", 1203)
        direct_cand = _mk_inst("V_CAND", 1204)
        sys_proxy = _mk_inst("SYS_P", 1205, system_proxy=True)

        # Place Main/Reserve/donor proxies at the very END behind 35 unrelated proxies
        app.instances = unrelated + [sys_proxy, direct_cand, donor_hop, rsv_hop, main_hop]

        data = cm.empty()
        cm.apply_direct_probe(
            data,
            {"M_HOP": True, "R_HOP": True, "V_CAND": True},
            [{"sid": s, "proto": "vless"} for s in ("M_HOP", "R_HOP", "V_CAND", "D_DONOR")],
        )
        main_c, _ = cm.ensure_system_tun_chain(data, app._system_tun_nodes(), port=1888, enabled=True, mode="manual")
        main_c["hops"][0]["ref"] = "M_HOP"
        data["chains"].append({
            "id": "chain-30",
            "name": "Резервный узел",
            "reserve_node": True,
            "port": 1914,
            "hops": [{"kind": "proxy", "ref": "R_HOP", "type": "vless", "auto": True, "pool": ["R_HOP"]}],
        })
        states = {
            main_c["id"]: {"running": True, "ok": False, "donor": {"0": {"sid": "D_DONOR", "ok": True}}},
        }
        sm.set_system_tun(enabled=True, port=1888, mode="manual")
        with mock.patch.object(cm, "load", lambda get=None: data), \
                mock.patch.object(cm, "load_cached", lambda: data), \
                mock.patch.object(cm, "load_state", lambda: states):
            # Network switch resets rebind cooldown on Main/Reserve priority sids
            for inst in (main_hop, rsv_hop, donor_hop, direct_cand, unrelated[0]):
                inst._system_tun_restart_at = 9999.0
            app._system_tun_on_network_change("192.168.1.10", "10.0.0.25")
            self.assertEqual(main_hop._system_tun_restart_at, -1e9)
            self.assertEqual(rsv_hop._system_tun_restart_at, -1e9)
            self.assertEqual(donor_hop._system_tun_restart_at, -1e9)
            self.assertEqual(direct_cand._system_tun_restart_at, -1e9)
            self.assertEqual(unrelated[0]._system_tun_restart_at, 9999.0)

            # Throttled restart launches Main/Reserve active & donor proxies BEFORE all 35 unrelated proxies
            restarted_order: list[str] = []
            for inst in app.instances:
                sid = inst.cfg["sid"]
                inst.restart_async.side_effect = lambda callback=None, s=sid: (
                    restarted_order.append(s),
                    callback() if callback else None,
                )

            app.restart_proxies_throttled(list(app.instances))

        first_five = restarted_order[:5]
        self.assertEqual(set(first_five[:3]), {"M_HOP", "R_HOP", "D_DONOR"})
        self.assertEqual(first_five[3], "V_CAND")
        self.assertEqual(first_five[4], "SYS_P")
        self.assertEqual(restarted_order[5:], [f"U{i}" for i in range(35)])


# ── 4. _system_tun_direct() direct/donor inclusion & LeakGuard bridge-bound exclusion ──────────────────────


class SystemTunDirectAndLeakGuardInvariantsTest(_IsolatedSettingsCase):
    def test_includes_direct_and_donor_vless_while_strictly_excluding_bridge_bound_nodes(self):
        app, mod = _make_fake_app(self.tmp_path)

        # Direct & donor proxies that MUST run via xray-direct.exe (v2s-direct):
        v_main = _mk_inst("V_MAIN", 1081, host="main.example")
        v_direct_set = _mk_inst("V_DSET", 1082, host="dset.example")
        v_rsv_cand = _mk_inst("V_RSV_CAND", 1083, host="rsvcand.example")
        v_hop1_donor = _mk_inst("V_HOP1_DONOR", 1084, host="hop1donor.example")
        v_mem_donor = _mk_inst("V_MEM_DONOR", 1085, host="memdonor.example")
        v_bridge_grp = _mk_inst("V_BRIDGE_GRP", 1086, host="bridgegrp.example", bridge=True)
        v_node_bypass = _mk_inst("V_BYPASS", 1087, host="bypass.example", tun_bypass=True)

        # Nodes that MUST NEVER be in direct (LeakGuard / TUN invariants):
        e_on_bridge = _mk_inst("E_ON_BRIDGE", 1091, host="exit-ob.example", on_bridge=True, tun_bypass=True)
        e_chain_bridge = _mk_inst(
            "E_CHAIN_BRIDGE", 1092, host="exit-cb.example",
            chain_bridge={"chain": "chain-10", "port": 2005},
        )
        e_bridge_port = _mk_inst("E_BPORT", 1093, host="exit-bp.example")
        e_bridge_port._bridge_port = 2006
        e_onbridge_svc = _mk_inst("E_OB_SVC", 1094, host="exit-svc.example")
        e_reserved = _mk_inst(
            "E_RESERVED", 1095, host="exit-rsv.example",
            chain_reserve={"chain": "chain-22", "name": "Главный узел"},
        )
        e_hop2_only = _mk_inst("E_HOP2_EXIT", 1096, host="exit-hop2.example")
        v_explicit_tm = _mk_inst("V_THROUGH_MAIN", 1097, host="tm.example")
        v_unverified_idle = _mk_inst("V_ISP_BLOCKED", 1098, host="blocked.example")

        app.instances = [
            v_main, v_direct_set, v_rsv_cand, v_hop1_donor, v_mem_donor, v_bridge_grp, v_node_bypass,
            e_on_bridge, e_chain_bridge, e_bridge_port, e_onbridge_svc, e_reserved, e_hop2_only,
            v_explicit_tm, v_unverified_idle,
        ]
        nodes = app._system_tun_nodes()

        data = cm.empty()
        # Even if an exit node accidentally landed in direct_set, bridge-bound exclusion must still strip it!
        cm.apply_direct_probe(
            data,
            {"V_MAIN": True, "V_DSET": True, "E_OB_SVC": True},
            nodes,
        )
        data["chains"] = [
            {
                "id": "chain-22",
                "name": "Главный узел",
                "service": "system_tun",
                "auto": True,
                "port": 1888,
                "hops": [
                    {"kind": "proxy", "ref": "V_MAIN", "type": "vless", "auto": True, "pool": ["V_MAIN"]},
                    {"kind": "proxy", "ref": "E_RESERVED", "type": "amneziawg", "reserve": True,
                     "pool": ["E_RESERVED"]},
                ],
            },
            {
                "id": "chain-30",
                "name": "Резервный узел",
                "reserve_node": True,
                "auto": True,
                "port": 1914,
                "hops": [
                    {"kind": "proxy", "ref": "V_MAIN", "type": "vless", "auto": True,
                     "pool": ["V_MAIN", "V_RSV_CAND"]},
                ],
            },
            {
                "id": "chain-10",
                "name": "On-Bridge · E_OB_SVC",
                "service": "on_bridge",
                "node": "E_OB_SVC",
                "port": 1920,
                "bridge_port": 2005,
                "hops": [
                    {"kind": "proxy", "ref": "V_HOP1_DONOR", "type": "vless", "pool": ["V_HOP1_DONOR"]},
                    {"kind": "proxy", "ref": "E_OB_SVC", "type": "vless", "pool": ["E_OB_SVC"]},
                ],
            },
            {
                "id": "chain-11",
                "name": "TwoHop",
                "port": 1921,
                "hops": [
                    {"kind": "proxy", "ref": "V_HOP1_DONOR", "type": "vless", "pool": ["V_HOP1_DONOR"]},
                    {"kind": "proxy", "ref": "E_HOP2_EXIT", "type": "vless", "pool": ["E_HOP2_EXIT"]},
                ],
            },
            {
                "id": "chain-12",
                "name": "ExplicitThroughMain",
                "port": 1922,
                "through_main": True,
                "hops": [
                    {"kind": "proxy", "ref": "V_THROUGH_MAIN", "type": "vless", "pool": ["V_THROUGH_MAIN"]},
                ],
            },
        ]
        states = {
            "chain-22": {
                "running": True,
                "ok": True,
                "donor": {"0": {"sid": "V_MEM_DONOR", "ok": True}},
            },
        }
        sm.set_system_tun(enabled=True, port=1888, mode="manual")
        with mock.patch.object(cm, "load", lambda get=None: data), \
                mock.patch.object(cm, "load_cached", lambda: data), \
                mock.patch.object(cm, "load_state", lambda: states), \
                mock.patch.object(cm, "_resolve_a", lambda host: ["198.51.100.10"]), \
                mock.patch.object(cb, "ensure_direct_xray", lambda src=None: Path(r"C:\fake\bin\xray-direct.exe")):
            on, direct = app._system_tun_direct()
            self.assertIs(on, True)

            expected_direct = {
                "V_MAIN",
                "V_DSET",
                "V_RSV_CAND",
                "V_HOP1_DONOR",
                "V_MEM_DONOR",
                "V_BRIDGE_GRP",
                "V_BYPASS",
            }
            forbidden_sids = {
                "E_ON_BRIDGE",
                "E_CHAIN_BRIDGE",
                "E_BPORT",
                "E_OB_SVC",
                "E_RESERVED",
                "E_HOP2_EXIT",
                "V_THROUGH_MAIN",
                "V_ISP_BLOCKED",
            }
            self.assertEqual(set(direct), expected_direct)
            self.assertTrue(set(direct).isdisjoint(forbidden_sids))

            # Verify apply_system_tun binds direct/donor proxies to xray-direct.exe and others to tunnel mode
            donor_cfg = dict(v_hop1_donor.cfg)
            mode_donor = cb.apply_system_tun(
                donor_cfg,
                enabled=on,
                direct=("V_HOP1_DONOR" in direct),
                direct_xray=r"C:\fake\bin\xray-direct.exe",
            )
            self.assertEqual(mode_donor, cb.SYSTEM_TUN_DIRECT)
            self.assertEqual(donor_cfg["xrayPath"], r"C:\fake\bin\xray-direct.exe")
            self.assertEqual(donor_cfg["sendThrough"], "auto")

            exit_cfg = dict(e_onbridge_svc.cfg)
            mode_exit = cb.apply_system_tun(
                exit_cfg,
                enabled=on,
                direct=("E_OB_SVC" in direct),
                direct_xray=r"C:\fake\bin\xray-direct.exe",
            )
            self.assertEqual(mode_exit, cb.SYSTEM_TUN_TUNNEL)
            self.assertNotIn("xrayPath", exit_cfg)
            self.assertEqual(exit_cfg["sendThrough"], "none")

            # Verify LeakGuard state written by _system_tun_state includes extra direct/donor proxies and ZERO exits
            setting = sm.get_system_tun()
            app._system_tun_state(setting, data, nodes, direct=direct)
            for t in list(threading.enumerate()):
                if t.name == "system-tun-state":
                    t.join(5)

        mod.write_leakguard_state.assert_called_once()
        lg_state = mod.write_leakguard_state.call_args[0][0]
        lg_direct_sids = {row["sid"] for row in lg_state["direct"]}
        self.assertTrue(expected_direct.issubset(lg_direct_sids))
        self.assertTrue(lg_direct_sids.isdisjoint(forbidden_sids))


if __name__ == "__main__":
    unittest.main()
