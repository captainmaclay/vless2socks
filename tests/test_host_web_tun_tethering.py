"""Unit tests for USB/PdaNet tethering adapter support (tun_allow_tethering_adapters),
SystemTunManager fresh-vs-stale error selection, and gui.py immediate retry on toggle."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import settings_manager as sm  # noqa: E402
from vless2socks import amneziawg as awg  # noqa: E402
from vless2socks import system_tun as S  # noqa: E402

WIFI_DOWN = {
    "Name": "Беспроводная сеть",
    "InterfaceDescription": "RZ616 Wi-Fi 6E 160MHz",
    "Status": "Disconnected",
    "ifIndex": 15,
    "Virtual": False,
    "HardwareInterface": True,
}
WIFI_UP = dict(WIFI_DOWN, Status="Up")
PDANET = {
    "Name": "PdaNet Broadband Connection",
    "InterfaceDescription": "PdaNet Broadband Adapter",
    "Status": "Up",
    "ifIndex": 20,
    "Virtual": True,
    "HardwareInterface": False,
}
RNDIS = {
    "Name": "Ethernet 3",
    "InterfaceDescription": "Remote NDIS based Internet Sharing Device",
    "Status": "Up",
    "ifIndex": 21,
    "Virtual": True,
    "HardwareInterface": False,
}
VPN_VIRTUAL_ADAPTERS = [
    {"Name": "vEthernet (Default Switch)", "InterfaceDescription": "Hyper-V Virtual Ethernet Adapter",
     "Status": "Up", "ifIndex": 30, "Virtual": True, "HardwareInterface": False},
    {"Name": "Local Area Connection 3", "InterfaceDescription": "Wintun Userspace Tunnel #3",
     "Status": "Up", "ifIndex": 31, "Virtual": True, "HardwareInterface": False},
    {"Name": "v2s-apps", "InterfaceDescription": "Meta Tunnel",
     "Status": "Up", "ifIndex": 32, "Virtual": True, "HardwareInterface": False},
    {"Name": "v2s-system", "InterfaceDescription": "Meta Tunnel",
     "Status": "Up", "ifIndex": 33, "Virtual": True, "HardwareInterface": False},
    {"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel",
     "Status": "Up", "ifIndex": 34, "Virtual": True, "HardwareInterface": False},
    {"Name": "OpenVPN TAP-Windows6", "InterfaceDescription": "TAP-Windows Adapter V9",
     "Status": "Up", "ifIndex": 35, "Virtual": True, "HardwareInterface": False},
]


class _TempSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "settings.json"
        p1 = mock.patch.object(sm, "SETTINGS_FILE", path)
        p2 = mock.patch.object(sm, "ROOT_DIR", Path(self.tmp.name))
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        sm._cache = None
        self.addCleanup(setattr, sm, "_cache", None)
        awg.invalidate_interface_cache()
        self.addCleanup(awg.invalidate_interface_cache)


class TetheringSelectionTest(_TempSettings):
    def test_setting_default_and_strict_bool(self):
        self.assertEqual(sm.TUN_ALLOW_TETHERING_KEY, "tun_allow_tethering_adapters")
        self.assertEqual(awg.ALLOW_TETHERING_KEY, "tun_allow_tethering_adapters")
        self.assertIs(sm.DEFAULT_SETTINGS[sm.TUN_ALLOW_TETHERING_KEY], False)
        self.assertFalse(awg.allow_tethering_enabled())
        sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, "true")
        self.assertFalse(awg.allow_tethering_enabled())
        sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, 1)
        self.assertFalse(awg.allow_tethering_enabled())
        sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, True)
        self.assertTrue(awg.allow_tethering_enabled())

    def test_pdanet_with_disconnected_wifi(self):
        adapters = [WIFI_DOWN, PDANET]
        routes = [{"ifIndex": 20, "InterfaceAlias": PDANET["Name"], "RouteMetric": 0, "InterfaceMetric": 25}]
        self.assertEqual(awg.pick_physical(adapters, routes, allow_tethering=False), "")
        self.assertEqual(
            awg.pick_physical(adapters, routes, allow_tethering=True),
            "PdaNet Broadband Connection",
        )

    def test_hardware_always_wins_over_pdanet(self):
        adapters = [PDANET, WIFI_UP]
        # Even if PdaNet has a lower metric route, strict hardware Tier 1 ALWAYS wins
        routes = [
            {"ifIndex": 20, "InterfaceAlias": PDANET["Name"], "RouteMetric": 0, "InterfaceMetric": 5},
            {"ifIndex": 15, "InterfaceAlias": WIFI_UP["Name"], "RouteMetric": 0, "InterfaceMetric": 50},
        ]
        self.assertEqual(awg.pick_physical(adapters, routes, allow_tethering=True), WIFI_UP["Name"])
        # Even when only PdaNet has a default route, an Up hardware adapter still wins Tier 1
        routes_only_pdanet = [{"ifIndex": 20, "InterfaceAlias": PDANET["Name"], "RouteMetric": 0, "InterfaceMetric": 5}]
        self.assertEqual(awg.pick_physical(adapters, routes_only_pdanet, allow_tethering=True), WIFI_UP["Name"])

    def test_vpn_hyperv_wintun_still_rejected_when_tethering_enabled(self):
        routes = [
            {"ifIndex": a["ifIndex"], "InterfaceAlias": a["Name"], "RouteMetric": 0, "InterfaceMetric": 1}
            for a in VPN_VIRTUAL_ADAPTERS
        ]
        for adapter in VPN_VIRTUAL_ADAPTERS:
            self.assertTrue(awg.is_virtual_adapter(adapter, allow_tethering=True), adapter["Name"])
        self.assertEqual(awg.pick_physical(VPN_VIRTUAL_ADAPTERS, routes, allow_tethering=True), "")

    def test_non_vpn_virtual_without_default_route_not_picked(self):
        adapters = [WIFI_DOWN, PDANET, RNDIS]
        self.assertFalse(awg.is_virtual_adapter(PDANET, allow_tethering=True))
        self.assertFalse(awg.is_virtual_adapter(RNDIS, allow_tethering=True))
        # No 0.0.0.0/0 route for PdaNet or RNDIS -> must NOT be picked even with allow_tethering=True
        self.assertEqual(awg.pick_physical(adapters, [], allow_tethering=True), "")
        routes_other = [{"ifIndex": 99, "InterfaceAlias": "Other", "RouteMetric": 0, "InterfaceMetric": 1}]
        self.assertEqual(awg.pick_physical(adapters, routes_other, allow_tethering=True), "")

    def test_lowest_metric_among_tethering_adapters(self):
        adapters = [WIFI_DOWN, PDANET, RNDIS]
        routes = [
            {"ifIndex": 20, "RouteMetric": 10, "InterfaceMetric": 30},
            {"ifIndex": 21, "RouteMetric": 0, "InterfaceMetric": 20},
        ]
        self.assertEqual(awg.pick_physical(adapters, routes, allow_tethering=True), RNDIS["Name"])

    def test_physical_interface_cache_invalidates_on_flag_toggle_and_resolve_bind(self):
        adapters = [WIFI_DOWN, PDANET]
        routes = [{"ifIndex": 20, "InterfaceAlias": PDANET["Name"], "RouteMetric": 0, "InterfaceMetric": 25}]
        calls = []

        def query():
            calls.append(1)
            return adapters, routes

        self.assertEqual(awg.physical_interface(query=query), "")
        sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, True)
        # Flag changed -> cache key mismatch -> immediately re-queries without waiting for TTL
        self.assertEqual(awg.physical_interface(query=query), PDANET["Name"])
        self.assertEqual(len(calls), 2)
        # Same flag -> served from cache
        self.assertEqual(awg.resolve_bind_interface("auto-physical", query=query), PDANET["Name"])
        self.assertEqual(len(calls), 2)
        # Toggle back to False -> immediately returns "" and AWG raises AmneziaWGError
        sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, False)
        self.assertEqual(awg.physical_interface(query=query), "")
        self.assertEqual(len(calls), 3)
        with self.assertRaises(awg.AmneziaWGError):
            awg.resolve_bind_interface("auto-physical", query=query)


class SystemTunErrorFreshnessTest(_TempSettings):
    def setUp(self):
        super().setUp()
        self.dir = Path(self.tmp.name) / "system-tun"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.m = S.SystemTunManager(base_dir=self.dir)

    def _write_status(self, state: str, msg: str, ts_sec: float, pid: int = 0):
        (self.dir / "status.json").write_text(
            json.dumps({"state": state, "msg": msg, "pid": pid, "ts": int(ts_sec * 1000)}),
            encoding="utf-8-sig",
        )

    def test_fresh_self_error_beats_stale_status_json(self):
        now = time.time()
        self._write_status("stopped", "вчерашняя ошибка: пропал Wi-Fi", ts_sec=now - 3600)
        self.m._fail("свежая ошибка запуска")
        st = self.m.status(probe=False)
        self.assertEqual(st["state"], "stopped")
        self.assertEqual(st["error"], "свежая ошибка запуска")

    def test_newer_status_json_beats_older_self_error(self):
        now = time.time()
        self.m._fail("старая ошибка")
        self.m._error_at = now - 60
        self._write_status("stopped", "новая ошибка помощника", ts_sec=now - 5)
        st = self.m.status(probe=False)
        self.assertEqual(st["state"], "stopped")
        self.assertEqual(st["error"], "новая ошибка помощника")

    def test_running_and_successful_start_clear_error_at(self):
        now = time.time()
        self.m._fail("ошибка")
        self.assertGreater(self.m._error_at, 0.0)
        self._write_status("running", "", ts_sec=now, pid=1234)
        st = self.m.status(probe=False)
        self.assertTrue(st["running"])
        self.assertEqual((self.m.error, self.m._error_at), ("", 0.0))

        if os.name == "nt":
            self.m._fail("ошибка до старта")
            with mock.patch.object(awg, "ensure_mihomo", return_value=Path(r"C:\fake\mihomo.exe")), \
                    mock.patch.object(S.ctypes, "windll") as windll:
                windll.shell32.ShellExecuteW.return_value = 42
                ok = self.m.start(S.SystemTunSpec(1888, egress="PdaNet Broadband Connection"))
            self.assertTrue(ok)
            self.assertEqual((self.m.error, self.m._error_at), ("", 0.0))

    def test_start_no_physical_message_includes_hint_only_when_flag_off(self):
        if os.name != "nt":
            self.skipTest("Windows")
        prefix = S.NO_EGRESS_ERROR_PREFIX
        with mock.patch.object(awg, "ensure_mihomo", return_value=Path(r"C:\fake\mihomo.exe")), \
                mock.patch.object(awg, "physical_interface", return_value=""), \
                mock.patch.object(S.ctypes, "windll"):
            self.assertFalse(self.m.start(S.SystemTunSpec(1888)))
            st_off = self.m.status(probe=False)
            err_off = st_off["error"]
            self.assertTrue(err_off.startswith(prefix))
            self.assertIn("PdaNet", err_off)
            self.assertEqual(st_off["error_code"], S.ERR_NO_EGRESS)
            self.assertTrue(S.is_no_egress_error(st_off))

            sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, True)
            self.assertFalse(self.m.start(S.SystemTunSpec(1888)))
            st_on = self.m.status(probe=False)
            err_on = st_on["error"]
            self.assertEqual(err_on, prefix)
            self.assertEqual(st_on["error_code"], S.ERR_NO_EGRESS)
            self.assertTrue(S.is_no_egress_error(st_on))

            # Non-egress failure clears error_code so UAC anti-spam still counts it
            self.m._fail("запрос прав администратора (UAC) отклонён — без них TUN не создать")
            st_uac = self.m.status(probe=False)
            self.assertEqual(st_uac["error_code"], "")
            self.assertFalse(S.is_no_egress_error(st_uac))


class GuiTetheringTickTest(_TempSettings):
    """Minimal FakeApp exercising gui.VlessApp._system_tun_tick & system_tun_retry without Tk or TUN."""

    def setUp(self):
        super().setUp()
        import threading
        import chains_model as cm
        import gui
        from vless2socks import direct_probe
        from vless2socks.xray import config_builder as cb

        self.clock = [1000.0]
        self.store = {"chains": cm.empty()}
        self.mod = mock.Mock()
        self.mod.status.return_value = {"state": "stopped", "running": False, "error": "no physical"}
        self.mod.start.return_value = False
        self.mod.wait_started.return_value = {"state": "stopped", "running": False, "error": "no physical"}
        self.mod.reload.return_value = True
        self.mod.SystemTunSpec = lambda **kw: kw
        mod = self.mod

        self.logs = []
        attrs = {n: v for n, v in vars(gui.VlessApp).items() if "system_tun" in n.lower()}
        attrs["_system_tun_module"] = staticmethod(lambda: mod)
        attrs["_system_tun_now"] = staticmethod(lambda: self.clock[0])
        attrs["_log"] = lambda self_, text: self.logs.append(text)
        attrs["_safe_log_app"] = lambda self_, text: self.logs.append(text)
        attrs["_sync_tg_chains_sig"] = lambda self_, *a, **k: None
        attrs["after"] = lambda self_, ms, fn=None: fn() if fn else None

        state = Path(self.tmp.name) / "probe.json"
        direct_probe.save_state({"at": time.time(), "net": ["10.0.0.2", "10.0.0.1"], "results": {},
                                 "asked": 2, "alive": 2}, state)
        ctl = direct_probe.Controller(
            prober=lambda nodes, t: {n["sid"]: {"ok": True, "ms": 5, "error": ""} for n in nodes},
            path=state, request=Path(self.tmp.name) / "probe.request",
            network=lambda: ("10.0.0.2", "10.0.0.1"),
        )
        attrs["_system_tun_prober"] = staticmethod(lambda: ctl)
        self.app = type("FakeApp", (), attrs)()

        cm.apply_direct_probe(
            self.store["chains"],
            {"P1": True, "P2": True},
            [{"sid": "P1", "proto": "vless"}, {"sid": "P2", "proto": "vless"}],
        )
        url = "vless://11111111-2222-3333-4444-555555555555@{h}:443?type=tcp&security=tls&sni={h}#t"
        self.app.instances = []
        for sid, port, host in (("P1", 1080, "a.example"), ("P2", 1081, "b.example")):
            inst = mock.Mock()
            inst.cfg = {"sid": sid, "url": url.format(h=host), "listen": f"127.0.0.1:{port}"}
            inst.get_listen.return_value = ("127.0.0.1", str(port))
            inst.running, inst.is_transitioning, inst._bridge_port = True, False, None
            inst.get_display_name.return_value = sid
            inst._system_tun_mode = None
            inst._system_tun_restart_at = -1e9
            self.app.instances.append(inst)
        self.threads = threading

        def save_merged(base, mine, prefer="theirs", get=None, set_=None):
            self.store["chains"] = cm.normalize(mine)
            return self.store["chains"]

        for patcher in (
            mock.patch.object(cm, "load", lambda get=None: cm.normalize(self.store["chains"])),
            mock.patch.object(cm, "save_merged", save_merged),
            mock.patch.object(cm, "notify", lambda *a, **k: None),
            mock.patch.object(cm, "_resolve_a", lambda host: ["7.7.7.7"]),
            mock.patch.object(cb, "ensure_direct_xray", lambda src=None: Path("C:/fake/xray-direct.exe")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        sm.save_settings({"system_tun": {"enabled": True, "port": 1888, "mode": "manual"}})

    def wait(self):
        for t in list(self.threads.enumerate()):
            if t.name.startswith("system-tun"):
                t.join(5)

    def tick(self, n: int = 1, later: float = 0.0):
        self.clock[0] += later
        for _ in range(n):
            self.app._system_tun_tick()
            self.wait()

    def test_tethering_toggle_unblocks_invalidates_cache_and_retries_immediately(self):
        self.tick(2)
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 2)
        self.assertTrue(self.app._system_tun_start_blocked)

        with mock.patch.object(awg, "invalidate_interface_cache") as inv:
            sm.set_setting(sm.TUN_ALLOW_TETHERING_KEY, True)
            # Without advancing clock past SYSTEM_TUN_RETRY_S, toggle triggers immediate retry
            self.tick()
        inv.assert_called_once()
        self.assertEqual(self.mod.start.call_count, 3)

    def test_system_tun_retry_invalidates_interface_cache(self):
        with mock.patch.object(awg, "invalidate_interface_cache") as inv:
            self.assertTrue(self.app.system_tun_retry())
        inv.assert_called_once()

    def test_no_egress_at_boot_never_exhausts_uac_tries_and_auto_starts_when_network_arrives(self):
        no_net = {
            "state": "stopped",
            "running": False,
            "error": S.NO_EGRESS_ERROR_PREFIX,
            "error_code": S.ERR_NO_EGRESS,
        }
        self.mod.is_no_egress_error = S.is_no_egress_error
        self.mod.start.return_value = False
        self.mod.status.return_value = dict(no_net)

        # First tick warms IPs, second tick attempts start while Wi-Fi is still down
        self.tick(2)
        self.assertEqual(self.mod.start.call_count, 1)
        self.assertEqual(self.app._system_tun_tries, 0)
        self.assertEqual(self.app._system_tun_start_blocked, "")
        self.assertTrue(self.app._system_tun_waiting_net)

        # Repeated offline retries (every 15s) NEVER burn SYSTEM_TUN_START_TRIES or set start_blocked
        for _ in range(4):
            self.tick(later=16)
        self.assertEqual(self.mod.start.call_count, 5)
        self.assertEqual(self.app._system_tun_tries, 0)
        self.assertEqual(self.app._system_tun_start_blocked, "")
        self.assertTrue(self.app._system_tun_waiting_net)
        # Waiting message logged only once per offline episode (no log spam)
        wait_logs = [x for x in self.logs if "ожидание сети" in x]
        self.assertEqual(len(wait_logs), 1)

        # Network adapter appears -> immediate wakeup without waiting 15s -> TUN starts cleanly
        self.mod.start.return_value = True
        self.mod.wait_started.return_value = {"state": "running", "running": True, "error": "", "error_code": ""}
        self.mod.status.return_value = {"state": "stopped", "running": False, "error": "", "error_code": ""}
        with mock.patch.object(awg, "invalidate_interface_cache") as inv:
            self.assertTrue(self.app._system_tun_on_network_change(None, "10.87.42.181"))
        inv.assert_called_once()
        self.tick()
        self.assertEqual(self.mod.start.call_count, 6)
        self.assertTrue(self.app._system_tun_running)
        self.assertFalse(self.app._system_tun_waiting_net)
        self.assertEqual(self.app._system_tun_start_blocked, "")

    def test_network_change_does_not_unblock_real_uac_rejection(self):
        uac_err = {
            "state": "stopped",
            "running": False,
            "error": "запрос прав администратора (UAC) отклонён — без них TUN не создать",
            "error_code": "",
        }
        self.mod.is_no_egress_error = S.is_no_egress_error
        self.mod.start.return_value = False
        self.mod.status.return_value = dict(uac_err)

        self.tick(2)
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 2)
        self.assertEqual(self.app._system_tun_tries, 2)
        self.assertTrue(self.app._system_tun_start_blocked)
        self.assertFalse(self.app._system_tun_waiting_net)

        # Network IP change must NOT re-trigger UAC prompts after user explicitly rejected UAC
        self.assertFalse(self.app._system_tun_on_network_change("192.168.1.199", "10.87.42.181"))
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 2)


if __name__ == "__main__":
    unittest.main()
