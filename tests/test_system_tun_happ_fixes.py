"""Regression tests for System TUN vs Happ fixes:
1. direct_server_ips -> IP-CIDR,<ip>/32,v2s-direct (prevents xray.exe/pythonw.exe routing loops)
2. MTU sizing (1280 for dual_awg_dual_awg, 1360 for other modes; default 1500 preserved) & reload MTU stability
3. QUIC (UDP :443 -> REJECT) rule option to prevent double-AWG UDP stalls
4. Conflicting foreign TUN / Happ WFP DNS Protection detector
5. Independent fallback ordering & healthy Main TUN chain reserve-only restart deferral
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
CHAINS_MOD = ROOT / "mods" / "chains"
if str(CHAINS_MOD) not in sys.path:
    sys.path.insert(0, str(CHAINS_MOD))

from vless2socks import system_tun as S


class TestSystemTunConfigFixes(unittest.TestCase):
    def test_direct_server_ips_and_block_quic_and_mtu(self):
        spec = S.SystemTunSpec(
            socks_port=1888,
            egress="Wi-Fi",
            direct_programs=[r"C:\proj\vless2socks\bin\xray-direct.exe"],
            direct_server_ips=["144.31.184.132", "192.168.0.1", "10.0.0.1", "179.253.70.15", "bad", "144.31.184.132"],
            mtu=S.TUN_MTU_DUAL_AWG,
            block_quic=True,
        )
        cfg = S.build_config(spec)
        rules = cfg["rules"]
        self.assertIn(f"IP-CIDR,144.31.184.132/32,{S.DIRECT_PROXY},no-resolve", rules)
        self.assertIn(f"IP-CIDR,179.253.70.15/32,{S.DIRECT_PROXY},no-resolve", rules)
        # Private LAN IPs are already covered by LAN_NETS and must not get duplicate /32 rules
        self.assertNotIn(f"IP-CIDR,192.168.0.1/32,{S.DIRECT_PROXY},no-resolve", rules)
        self.assertNotIn(f"IP-CIDR,10.0.0.1/32,{S.DIRECT_PROXY},no-resolve", rules)
        self.assertEqual(rules[-2], S.QUIC_REJECT_RULE)
        self.assertEqual(rules[-1], f"MATCH,{S.MAIN_PROXY}")
        self.assertEqual(cfg["tun"]["mtu"], 1280)

    def test_defaults_preserve_legacy_mtu_and_no_quic_rule(self):
        cfg = S.build_config(S.SystemTunSpec(socks_port=1888, egress="Wi-Fi"))
        self.assertEqual(cfg["tun"]["mtu"], S.TUN_MTU)
        self.assertNotIn(S.QUIC_REJECT_RULE, cfg["rules"])

    def test_reload_preserves_running_mtu_and_applies_quic_and_server_ips(self):
        with tempfile.TemporaryDirectory(prefix="v2s_st_reload_") as td:
            d = Path(td)
            (d / "status.json").write_text(
                json.dumps({"state": "running", "pid": 1234, "ts": int(time.time() * 1000), "msg": ""}),
                encoding="utf-8",
            )
            (d / "spec.json").write_text(
                json.dumps({
                    "socks_port": 1888, "tun_name": "v2s-system", "egress": "Wi-Fi",
                    "started": time.time(), "controller_port": 52323, "controller_secret": "sec",
                    "mtu": 1280,
                }),
                encoding="utf-8",
            )
            captured: list[dict] = []

            def fake_put(url, body, headers, timeout):
                payload = json.loads(json.loads(body.decode("utf-8"))["payload"])
                captured.append(payload)
                return 204, ""

            mgr = S.SystemTunManager(base_dir=d, clock=lambda: 100.0)
            mgr.http_put = fake_put
            ok = mgr.reload(S.SystemTunSpec(
                socks_port=1888,
                direct_server_ips=["144.31.184.101"],
                mtu=1360,  # should stay 1280 from spec.json on hot reload so adapter isn't recreated
                block_quic=True,
            ))
            self.assertTrue(ok)
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0]["tun"]["mtu"], 1280)
            self.assertIn(f"IP-CIDR,144.31.184.101/32,{S.DIRECT_PROXY},no-resolve", captured[0]["rules"])
            self.assertIn(S.QUIC_REJECT_RULE, captured[0]["rules"])


class TestConflictingTunDetector(unittest.TestCase):
    def test_detects_happ_and_ignores_own_and_disconnected(self):
        def fake_query():
            return (
                [
                    {"Name": "v2s-system", "InterfaceDescription": "Meta Tunnel", "Status": "Up"},
                    {"Name": "v2s-apps", "InterfaceDescription": "Meta Tunnel", "Status": "Up"},
                    {"Name": "Wi-Fi", "InterfaceDescription": "Intel Wi-Fi 6", "Status": "Up"},
                    {"Name": "Local Area Connection", "InterfaceDescription": "Wintun Userspace Tunnel", "Status": "Disconnected"},
                    {"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel", "Status": "Up"},
                ],
                [],
            )

        found = S.detect_conflicting_tuns(query=fake_query)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "happ-xray")
        self.assertTrue(found[0]["wfp_dns_risk"])
        warn = S.format_conflict_warning(found)
        self.assertIn("happ-xray", warn)
        self.assertIn("WFP", warn)
        self.assertIn("198.19.0.2", warn)

    def test_status_exposes_conflict_warning(self):
        with tempfile.TemporaryDirectory(prefix="v2s_st_conf_") as td:
            d = Path(td)
            (d / "status.json").write_text(
                json.dumps({"state": "running", "pid": 1234, "ts": int(time.time() * 1000), "msg": ""}),
                encoding="utf-8",
            )
            (d / "spec.json").write_text(
                json.dumps({"socks_port": 1888, "tun_name": "v2s-system", "egress": "Wi-Fi", "started": time.time()}),
                encoding="utf-8",
            )
            mgr = S.SystemTunManager(base_dir=d, clock=lambda: 50.0)
            with mock.patch.object(S, "_socks_alive", return_value=True), \
                 mock.patch.object(S, "detect_conflicting_tuns", return_value=[{"name": "happ-xray", "description": "Happ Tunnel", "wfp_dns_risk": True}]):
                st = mgr.status(probe=True)
            self.assertEqual(len(st["conflict_tuns"]), 1)
            self.assertIn("happ-xray", st["conflict_warning"])


class TestGuiSpecAndFallbackOrdering(unittest.TestCase):
    def test_system_tun_spec_passes_server_ips_mtu_and_block_quic(self):
        import gui

        class DummyApp:
            SYSTEM_TUN_MAX_FALLBACK_PORTS = 2
            instances = []
            _system_tun_ips = {"fi5.un1.cloud": ["144.31.184.132"], "fi1.un1.cloud": ["179.253.70.15"]}

            def _system_tun_module(self):
                return S

            def _system_tun_load_chains_state(self):
                return {}

            def _system_tun_nodes(self):
                return []

        app = DummyApp()
        setting = {"enabled": True, "port": 1888, "tun_name": "v2s-system", "mode": "dual_awg_dual_awg"}
        with mock.patch.object(gui.VlessApp, "_system_tun_extra_domains", return_value=["fi5.un1.cloud", "fi1.un1.cloud", "94.249.225.190"]), \
             mock.patch.object(gui.VlessApp, "_system_tun_app_rules", return_value=[]), \
             mock.patch.object(gui.VlessApp, "_system_tun_fallback_ports", return_value=[]):
            spec = gui.VlessApp._system_tun_spec(app, setting, {}, frozenset())
        self.assertEqual(spec.mtu, 1280)
        self.assertTrue(spec.block_quic)
        self.assertEqual(set(spec.direct_server_ips), {"144.31.184.132", "179.253.70.15", "94.249.225.190"})

        setting_vless = {"enabled": True, "port": 1888, "tun_name": "v2s-system", "mode": "triple_vless_awg"}
        with mock.patch.object(gui.VlessApp, "_system_tun_extra_domains", return_value=[]), \
             mock.patch.object(gui.VlessApp, "_system_tun_app_rules", return_value=[]), \
             mock.patch.object(gui.VlessApp, "_system_tun_fallback_ports", return_value=[]):
            spec2 = gui.VlessApp._system_tun_spec(app, setting_vless, {}, frozenset())
        self.assertEqual(spec2.mtu, 1360)
        self.assertTrue(spec2.block_quic)

    def test_fallback_ports_prioritize_independent_entry_over_shared_donor(self):
        import gui

        class DummyApp:
            SYSTEM_TUN_MAX_FALLBACK_PORTS = 2

            def _system_tun_module(self):
                return S

            def _system_tun_load_chains_state(self):
                return {
                    "c-main2": {"running": True, "ok": True},
                    "c-rsv1": {"running": True, "ok": True},
                    "c-rsv2": {"running": True, "ok": None},  # not proven ok yet
                }

        data = {
            "chains": [
                {"id": "c-main1", "port": 1888, "service": "system_tun", "hops": [{"kind": "proxy", "ref": "Proxy-349"}]},
                {"id": "c-main2", "port": 1889, "service": "system_tun_2", "hops": [{"kind": "proxy", "ref": "Proxy-349"}]},
                {"id": "c-rsv1", "port": 1906, "reserve_node": True, "hops": [{"kind": "proxy", "ref": "Proxy-999"}]},
                {"id": "c-rsv2", "port": 1914, "reserve_node": 2, "hops": [{"kind": "proxy", "ref": "Proxy-888"}]},
            ]
        }
        setting = {"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889, "tun_slot": 1}
        with mock.patch("chains_model.parallel_nodes_enabled", return_value=True), \
             mock.patch("chains_model.reserve_settings", return_value={"enabled": True}), \
             mock.patch.object(S, "_socks_alive", return_value=False):
            ports = gui.VlessApp._system_tun_fallback_ports(DummyApp(), setting, data, 1888)
        # c-rsv1 (1906, independent Proxy-999) MUST come before c-main2 (1889, shared Proxy-349); c-rsv2 (ok=None, dead socks) skipped
        self.assertEqual(ports, [1906, 1889])


class TestMainChainReserveRestartDeferral(unittest.TestCase):
    def test_is_reserve_only_sig_diff(self):
        import chains_watcher as cw

        base_chain = {
            "id": "chain-22",
            "port": 1888,
            "hops": [
                {"kind": "proxy", "ref": "Proxy-349", "parallel": ["Proxy-351"], "parallel_sets": {"Proxy-351": ["set-13"]}},
                {"kind": "proxy", "ref": "Proxy-362", "parallel": ["Proxy-367"], "parallel_sets": {"Proxy-367": ["set-14"]}},
            ],
        }
        rot_chain = {
            "id": "chain-22",
            "port": 1888,
            "hops": [
                {"kind": "proxy", "ref": "Proxy-349", "parallel": ["Proxy-351"], "parallel_sets": {"Proxy-351": ["set-13"]}},
                {"kind": "proxy", "ref": "Proxy-362", "parallel": ["Proxy-368"], "parallel_sets": {"Proxy-368": ["set-14"]}},
            ],
        }
        p1 = cw.Watcher._plain_parts(
            base_chain, 1353, [], 0, 0, 0, ["u1"],
            {"private": ["1:awg://primary", "1:p:Proxy-367:awg://res1"], "parallel_urls": ["1:Proxy-367:awg://res1"]},
        )
        p2 = cw.Watcher._plain_parts(
            rot_chain, 1353, [], 0, 0, 0, ["u2"],
            {"private": ["1:awg://primary", "1:p:Proxy-368:awg://res2"], "parallel_urls": ["1:Proxy-368:awg://res2"]},
        )
        self.assertTrue(cw.Watcher._is_reserve_only_sig_diff(p1, p2))

        # Changing primary private URL or via MUST NOT be classified as reserve-only
        p3 = cw.Watcher._plain_parts(
            base_chain, 1353, [], 0, 0, 0, ["u1"],
            {"private": ["1:awg://primary-NEW", "1:p:Proxy-367:awg://res1"], "parallel_urls": ["1:Proxy-367:awg://res1"]},
        )
        self.assertFalse(cw.Watcher._is_reserve_only_sig_diff(p1, p3))

        p4 = cw.Watcher._plain_parts(
            base_chain, 1355, [], 0, 0, 0, ["u1"],
            {"private": ["1:awg://primary", "1:p:Proxy-367:awg://res1"], "parallel_urls": ["1:Proxy-367:awg://res1"]},
        )
        self.assertFalse(cw.Watcher._is_reserve_only_sig_diff(p1, p4))


if __name__ == "__main__":
    unittest.main()
