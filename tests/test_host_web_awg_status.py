"""Zone 3 tests: AmneziaWG settings, honest startup/status gate, System TUN bypass,
host_web/proxies + overview API, sandbox parity helpers, and chains_on_demand auto-rotation guard.

All tests are offline and use temp settings / mocks only (no network, no live settings.json, no subprocesses).
"""

from __future__ import annotations

import base64
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auto_rotation
import gui
import host_web
import settings_manager
from host_web import WebError
from host_web import overview as hov
from host_web import proxies as hp
from host_web import settings as hs
from tests.gui_base import _Base
from vless2socks import awg_backends
from vless2socks.url import AmneziaWGServer

PRIV = base64.b64encode(bytes(range(32))).decode()
PUB = base64.b64encode(bytes(range(1, 33))).decode()
AWG_URL = AmneziaWGServer(
    address="198.51.100.50",
    port=51820,
    secret_key=PRIV,
    peer_public_key=PUB,
    local_address=["10.2.0.2/32"],
    dns=["10.2.0.1"],
    awg={"Jc": "3", "Jmin": "1", "Jmax": "3", "S1": "0", "S2": "0", "H1": "1", "H2": "2", "H3": "3", "H4": "4"},
    remark="ProtonAWG",
).to_url()
VLESS_URL = "vless://11111111-2222-4333-8444-555555555555@192.0.2.1:443?type=tcp&security=tls#VlessDemo"


class SettingsManagerAwgTest(unittest.TestCase):
    def test_normalize_awg_engine_and_defaults(self):
        self.assertEqual(settings_manager.AWG_ENGINE_KEY, "awg_engine")
        self.assertEqual(settings_manager.AWG_BIND_KEY, "awg_bind_interface")
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["awg_engine"], "auto")
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["awg_bind_interface"], "")
        for valid in ("auto", "mihomo", "xray-native", "awg-wireproxy"):
            self.assertEqual(settings_manager.normalize_awg_engine(valid), valid)
            self.assertEqual(settings_manager.normalize_awg_engine(f"  {valid.upper()}  "), valid)
        for bad in ("", None, "wireguard", "sing-box", 123):
            self.assertEqual(settings_manager.normalize_awg_engine(bad), "auto")


class HostWebAwgSettingsTest(_Base):
    def setUp(self):
        super().setUp()
        self.patches.append(mock.patch.object(host_web, "_loaded", True))
        self.patches[-1].start()

    def test_settings_get_apply_and_validation(self):
        d = host_web.call(self.app, "settings.get")
        self.assertEqual(d["values"]["awg_engine"], "auto")
        self.assertEqual(d["values"]["awg_bind_interface"], "")
        self.assertEqual(d["meta"]["applied"]["awg_engine"], "now")
        self.assertEqual(d["meta"]["applied"]["awg_bind_interface"], "now")
        self.assertEqual(d["meta"]["awg_engine_choices"], ["auto", "mihomo", "xray-native", "awg-wireproxy"])
        self.assertEqual({b["id"] for b in d["meta"]["awg_engines"]}, {"mihomo", "xray-native", "awg-wireproxy"})

        r = host_web.call(
            self.app,
            "settings.apply",
            {"values": {"awg_engine": "xray-native", "awg_bind_interface": "auto-physical"}},
        )
        self.assertEqual(r["applied"], {"awg_engine": "now", "awg_bind_interface": "now"})
        self.assertEqual(r["values"]["awg_engine"], "xray-native")
        self.assertEqual(r["values"]["awg_bind_interface"], "auto-physical")
        self.assertEqual(settings_manager.get_setting("awg_engine"), "xray-native")
        self.assertEqual(settings_manager.get_setting("awg_bind_interface"), "auto-physical")

        for bad in ("bogus", 42, ""):
            with self.assertRaises(WebError) as cm:
                host_web.call(
                    self.app,
                    "settings.apply",
                    {"values": {"awg_engine": bad, "awg_bind_interface": "Ethernet"}},
                )
            self.assertEqual(cm.exception.code, "bad_args")
        # atomic: interface stayed unchanged
        self.assertEqual(settings_manager.get_setting("awg_bind_interface"), "auto-physical")

        with self.assertRaises(WebError) as cm:
            host_web.call(self.app, "settings.apply", {"values": {"awg_bind_interface": "bad\niface"}})
        self.assertEqual(cm.exception.code, "bad_args")


class HostWebAwgProxiesOverviewTest(_Base):
    def setUp(self):
        super().setUp()
        for p in (
            mock.patch.object(host_web, "_loaded", True),
            mock.patch.object(gui, "is_port_free", return_value=True),
        ):
            p.start()
            self.patches.append(p)
        self.awg = self._add(1085, "AWG-Node", AWG_URL)
        self.vless = self._add(1086, "VLESS-Node", VLESS_URL)

    def tearDown(self):
        for i in list(self.app.instances):
            i.running = False
        super().tearDown()

    def _add(self, port: int, name: str, url: str) -> gui.ProxyInstance:
        cfg = {
            "name": name,
            "url": url,
            "listen": f"127.0.0.1:{port}",
            "order": port - 1080,
            "sid": f"Proxy-{port - 1080}",
        }
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        inst.start_async = mock.Mock()
        inst.stop_async = mock.Mock()
        inst.restart_async = mock.Mock()
        self.app.instances.append(inst)
        return inst

    def test_honest_state_starting_vs_error_vs_running(self):
        # Stopped initially
        self.assertEqual(hp.state_of(self.awg), "stopped")

        # Running, probe not finished yet -> starting
        self.awg.running = True
        self.awg.healthy = False
        self.awg._awg_probe_done = False
        self.awg.upstream_reason = ""
        self.assertEqual(hp.state_of(self.awg), "starting")

        # Startup probe failed -> honest "error" (never false "starting" forever!)
        self.awg._awg_probe_done = True
        self.awg.awg_active_engine = "mihomo"
        self.awg.upstream_reason = "TLS timeout (www.google.com)"
        self.awg.awg_probe = {
            "ok": False, "tcp_http_ok": True, "tls_ok": False, "udp_ok": None,
            "ms": None, "stage": "tls", "error": f"TLS timeout {PRIV}", "checked_at": 1234.0,
        }
        self.assertEqual(hp.state_of(self.awg), "error")
        d = host_web.call(self.app, "proxies.get", {"sid": "Proxy-5"})["node"]
        self.assertEqual(d["state"], "error")
        self.assertTrue(d["unhealthy"])
        self.assertEqual(d["awg_active_engine"], "mihomo")
        self.assertEqual(d["awg_probe"]["tls_ok"], False)
        self.assertNotIn(PRIV, json.dumps(d))

        # Probe passes -> running
        self.awg.healthy = True
        self.awg.upstream_reason = ""
        self.awg.awg_probe = {
            "ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": True,
            "ms": 35, "stage": "ok", "error": "", "checked_at": 1235.0,
        }
        self.assertEqual(hp.state_of(self.awg), "running")
        d2 = host_web.call(self.app, "proxies.get", {"sid": "Proxy-5"})["node"]
        self.assertFalse(d2["unhealthy"])
        self.assertEqual(d2["awg_probe"]["udp_ok"], True)

        # Non-AWG node keeps empty/None AWG fields
        dv = host_web.call(self.app, "proxies.get", {"sid": "Proxy-6"})["node"]
        self.assertEqual(dv["awg_engine"], "")
        self.assertEqual(dv["awg_active_engine"], "")
        self.assertIsNone(dv["awg_probe"])

    def test_proxies_update_awg_engine(self):
        n = host_web.call(self.app, "proxies.update", {"sid": "Proxy-5", "awg_engine": "xray-native"})["node"]
        self.assertEqual(n["awg_engine"], "xray-native")
        self.assertEqual(self.awg.cfg["awg_engine"], "xray-native")

        n2 = host_web.call(self.app, "proxies.update", {"sid": "Proxy-5", "awg_engine": ""})["node"]
        self.assertEqual(n2["awg_engine"], "")
        self.assertNotIn("awg_engine", self.awg.cfg)

        with self.assertRaises(WebError) as cm:
            host_web.call(self.app, "proxies.update", {"sid": "Proxy-5", "awg_engine": "invalid-engine"})
        self.assertEqual(cm.exception.code, "bad_args")

    def test_overview_rev_and_card_fields(self):
        self.awg.running = True
        self.awg.healthy = False
        self.awg._awg_probe_done = True
        self.awg.awg_active_engine = "mihomo"
        self.awg.upstream_reason = "TLS failed"
        r1 = hov.rev(self.app)
        self.awg.awg_active_engine = "xray-native"
        r2 = hov.rev(self.app)
        self.assertNotEqual(r1, r2)


class ChainsOnDemandAutoRotationTest(unittest.TestCase):
    def test_busy_reasons_protects_auto_rotation_members(self):
        mod_dir = str(ROOT / "mods" / "chains")
        if mod_dir not in sys.path:
            sys.path.insert(0, mod_dir)
        import chains_on_demand as od

        nodes = [
            {"sid": "Proxy-287", "port": 1340, "running": True, "transitioning": False},
            {"sid": "Proxy-299", "port": 1341, "running": True, "transitioning": False},
        ]
        fake_state = auto_rotation.RotationState(
            {"scopes": {"": {"members": {"awg": ["Proxy-287"], "vless": []}, "pending": {}}}}
        )
        with mock.patch.object(auto_rotation, "is_enabled", return_value=True), \
             mock.patch.object(auto_rotation.RotationState, "load", return_value=fake_state):
            busy = od.busy_reasons(nodes)
            self.assertIn("Proxy-287", busy)
            self.assertEqual(busy["Proxy-287"], "Auto-Rotation")
            self.assertNotIn("Proxy-299", busy)

            wall_t = [1_000_000.0]
            book = od.OnDemandBook(wall=lambda: wall_t[0])
            book.note("Proxy-287", 1340, "chain-22/unit-4")
            book.note("Proxy-299", 1341, "chain-22/unit-4")
            wall_t[0] += od.ON_DEMAND_IDLE_S + 60.0
            stopped_ports = []
            stopped = book.sweep(nodes, busy, lambda p: (stopped_ports.append(p), {"ok": True})[1])
            self.assertEqual(stopped, ["Proxy-299"])
            self.assertEqual(stopped_ports, [1341])

        # When Auto-Rotation is disabled, it does not protect Proxy-287
        with mock.patch.object(auto_rotation, "is_enabled", return_value=False):
            busy_off = od.busy_reasons(nodes)
            self.assertNotIn("Proxy-287", busy_off)


class GuiAwgStartupGateAndFallbackTest(_Base):
    def setUp(self):
        super().setUp()
        self.inst = gui.ProxyInstance(
            self.app,
            {"name": "AWG-1", "url": AWG_URL, "listen": "127.0.0.1:1355", "order": 1, "sid": "Proxy-55"},
            0,
        )
        self.inst.restart_async = mock.Mock()
        self.inst._dispatch_ui = lambda fn: fn()
        self.app.instances.append(self.inst)
        self.app.after = lambda ms, fn=None, *a: fn(*a) if fn is not None else None
        self.app._system_tun_direct = lambda: (False, frozenset())

    def test_reader_parses_engine_and_does_not_mark_awg_green_before_probe(self):
        self.inst.running = True
        self.inst.healthy = False
        called = []
        self.inst._schedule_awg_startup_verify = lambda proc=None: called.append(proc)

        fake_proc = mock.Mock()
        fake_proc.stdout = io.BytesIO(b"AWG_ENGINE=mihomo\n")
        fake_proc.stderr = io.BytesIO("готов: socks5://127.0.0.1:1355\n".encode("utf-8"))
        self.inst.process = fake_proc

        self.inst._reader(fake_proc)
        self.assertEqual(self.inst.awg_active_engine, "mihomo")
        self.assertFalse(self.inst.healthy)
        self.assertFalse(self.inst._awg_probe_done)
        self.assertEqual(len(called), 1)

    def test_verify_awg_startup_success_sets_healthy_and_probe(self):
        self.inst.running = True
        self.inst.healthy = False
        self.inst.awg_active_engine = "mihomo"
        ok_res = {"ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": True, "ms": 48, "stage": "ok", "error": ""}
        with mock.patch.object(gui, "probe_awg_tunnel", return_value=ok_res):
            self.inst._verify_awg_startup()
        self.assertTrue(self.inst.healthy)
        self.assertTrue(self.inst._awg_probe_done)
        self.assertEqual(self.inst.upstream_reason, "")
        self.assertTrue(self.inst.awg_probe["tls_ok"])
        self.assertTrue(self.inst.awg_probe["udp_ok"])
        self.assertIn("checked_at", self.inst.awg_probe)

    def test_verify_awg_startup_failure_triggers_auto_fallback_once(self):
        self.inst.running = True
        self.inst.healthy = False
        self.inst.awg_active_engine = "mihomo"
        fail_res = {
            "ok": False, "tcp_http_ok": True, "tls_ok": False, "udp_ok": None,
            "ms": None, "stage": "tls", "error": "TLS timeout (www.google.com)",
        }
        with mock.patch.object(gui, "probe_awg_tunnel", return_value=fail_res), \
             mock.patch.object(awg_backends, "fallback_order", return_value=["mihomo", "xray-native"]):
            self.inst._verify_awg_startup()
        self.assertFalse(self.inst.healthy)
        self.assertTrue(self.inst._awg_probe_done)
        self.assertIn("TLS timeout", self.inst.upstream_reason)
        self.assertEqual(self.inst._awg_next_engine, "xray-native")
        self.inst.restart_async.assert_called_once()
        self.assertTrue(any("AmneziaWG fallback: mihomo -> xray-native" in ln for ln in self.inst.log_lines))

        # _runtime_cfg consumes _awg_next_engine
        rcfg = self.inst._runtime_cfg()
        self.assertEqual(rcfg["awg_engine"], "xray-native")
        self.assertEqual(self.inst._awg_next_engine, "")

        # Explicit engine does NOT fallback
        self.inst.restart_async.reset_mock()
        self.inst.cfg["awg_engine"] = "mihomo"
        self.inst._awg_fallback_tried.clear()
        with mock.patch.object(gui, "probe_awg_tunnel", return_value=fail_res), \
             mock.patch.object(awg_backends, "fallback_order", return_value=["mihomo", "xray-native"]):
            self.inst._verify_awg_startup()
        self.inst.restart_async.assert_not_called()

    def test_runtime_cfg_system_tun_bypass_for_direct_awg(self):
        # System TUN on, direct AWG (no bridgeVia) -> tun_bypass=True & system_tun_mode="direct"
        self.app._system_tun_direct = lambda: (True, frozenset())
        settings_manager.set_setting("awg_bind_interface", "Wi-Fi")
        rcfg = self.inst._runtime_cfg()
        self.assertTrue(rcfg.get("tun_bypass"))
        self.assertEqual(rcfg.get("system_tun_mode"), "direct")
        self.assertEqual(rcfg.get("bind_interface"), "Wi-Fi")
        self.assertEqual(rcfg.get("awg_engine"), "auto")

        # Behind a bridge -> no tun_bypass forced
        self.inst.cfg.pop("tun_bypass", None)
        self.inst.chain_bridge = lambda: {"chain": "chain-1", "port": 1190}
        rcfg_via = self.inst._runtime_cfg()
        self.assertEqual(rcfg_via.get("bridgeVia"), "127.0.0.1:1190")
        self.assertNotIn("tun_bypass", rcfg_via)

    def test_system_tun_spec_direct_programs_only_for_wireproxy(self):
        from vless2socks import system_tun
        from vless2socks.xray import config_builder
        self.app._system_tun_module = lambda: system_tun
        self.app._system_tun_is_ip = gui.VlessApp._system_tun_is_ip
        spec_fn = gui.VlessApp._system_tun_spec
        fake_dx = Path("C:/fake/xray-direct.exe")

        with mock.patch.object(config_builder, "ensure_direct_xray", return_value=fake_dx):
            # Default (auto / mihomo): direct_programs contains xray-direct.exe only
            spec = spec_fn(self.app, {"port": 1888, "tun_name": "v2s-system"}, {}, frozenset())
            self.assertEqual(spec.direct_programs, [str(fake_dx)])

            # Direct AWG node using awg-wireproxy -> included alongside xray-direct.exe
            self.inst.cfg["awg_engine"] = "awg-wireproxy"
            spec2 = spec_fn(self.app, {"port": 1888, "tun_name": "v2s-system"}, {}, frozenset())
            self.assertEqual(len(spec2.direct_programs), 2)
            self.assertEqual(spec2.direct_programs[0], str(fake_dx))
            self.assertTrue(spec2.direct_programs[1].endswith(awg_backends.WIREPROXY_EXE))

    def test_globe_check_node_uses_probe_awg_tunnel(self):
        self.app._globe_thread = lambda fn: fn()
        self.app._globe_fail_ms = 2000
        self.app._inst_port = gui.VlessApp._inst_port
        self.app._globe_show = gui.VlessApp._globe_show.__get__(self.app, type(self.app))
        self.app._globe_check_node = gui.VlessApp._globe_check_node.__get__(self.app, type(self.app))
        self.app._globe_state = gui.VlessApp._globe_state.__get__(self.app, type(self.app))
        self.inst.running = True
        self.inst.healthy = True

        fail_res = {
            "ok": False, "tcp_http_ok": True, "tls_ok": False, "udp_ok": None,
            "ms": None, "stage": "tls", "error": "TLS error",
        }
        with mock.patch.object(gui, "probe_awg_tunnel", return_value=fail_res):
            self.app._globe_check_node(self.inst)
        self.assertFalse(self.inst.healthy)
        self.assertTrue(self.inst._awg_probe_done)
        self.assertEqual(self.inst._ip_confirmed_at, 0.0)
        self.assertEqual(self.inst.upstream_reason, "TLS error")

        ok_res = {
            "ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": True,
            "ms": 33, "stage": "ok", "error": "",
        }
        with mock.patch.object(gui, "probe_awg_tunnel", return_value=ok_res):
            self.app._globe_check_node(self.inst)
        self.assertTrue(self.inst.healthy)
        self.assertGreater(self.inst._ip_confirmed_at, 0.0)
        self.assertEqual(self.inst.upstream_reason, "")

    def test_start_status_sweep_skips_fake_record_before_awg_probe(self):
        import server_health
        self.inst.running = True
        self.inst.healthy = False
        self.inst._awg_probe_done = False
        self.inst.check_health_sync = lambda timeout=0.6: True
        fake_store = mock.Mock()
        done_ev = threading.Event()
        self.app._status_poll_interval_s = lambda: 5.0
        self.app._apply_poll_results = lambda statuses: done_ev.set()
        self.app._start_status_sweep = gui.VlessApp._start_status_sweep.__get__(self.app, type(self.app))

        with mock.patch.object(server_health, "get_store", return_value=fake_store), \
             mock.patch.object(server_health, "check_pool", return_value=[]):
            self.app._start_status_sweep()
            self.assertTrue(done_ev.wait(timeout=5.0))
        fake_store.record.assert_not_called()

    def test_p0_1_check_health_sync_never_false_greens_dead_awg(self):
        self.inst.running = True
        self.inst.healthy = False
        self.inst._awg_probe_done = True
        self.inst._start_time = time.time() - (gui.STARTUP_GRACE_PERIOD_S + 30.0)
        self.inst._last_tunnel_probe = 0.0
        self.inst._upstream_failures = 1

        fail_res = {
            "ok": False, "tcp_http_ok": True, "tls_ok": False, "udp_ok": None,
            "ms": None, "stage": "tls", "error": "TLS timeout",
        }
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_awg_tunnel", return_value=fail_res):
            alive = self.inst.check_health_sync()
        self.assertFalse(alive)
        self.assertEqual(self.inst._upstream_failures, 2)

        # Exception inside probe also never flips dead AWG to True
        self.inst._last_tunnel_probe = 0.0
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_awg_tunnel", side_effect=RuntimeError("boom")):
            alive2 = self.inst.check_health_sync()
        self.assertFalse(alive2)

    def test_p0_2_no_infinite_recovery_fallback_loop(self):
        # SelfRecovery stop preserves _awg_fallback_tried and _recovery_restart_count
        self.inst._awg_fallback_tried = {"mihomo", "xray-native"}
        self.inst._recovery_restart_count = 1
        self.inst._in_recovery_restart = True
        self.inst._in_awg_fallback = False
        self.inst._on_stop_success("127.0.0.1", 1355)
        self.assertEqual(self.inst._awg_fallback_tried, {"mihomo", "xray-native"})
        self.assertEqual(self.inst._recovery_restart_count, 1)

        # AWG fallback stop preserves _recovery_restart_count and _awg_fallback_tried
        self.inst._recovery_restart_count = 2
        self.inst._in_recovery_restart = False
        self.inst._in_awg_fallback = True
        self.inst._on_stop_success("127.0.0.1", 1355)
        self.assertEqual(self.inst._recovery_restart_count, 2)
        self.assertEqual(self.inst._awg_fallback_tried, {"mihomo", "xray-native"})

        # Unexpected crash in _watcher does NOT clear _awg_fallback_tried
        fake_proc = mock.Mock()
        fake_proc.returncode = 2
        self.inst.process = fake_proc
        self.inst.running = True
        self.inst._manual_stop = False
        self.inst._in_awg_fallback = False
        with mock.patch.object(gui, "free_ports"), mock.patch.object(gui.geo_ip, "invalidate_cache"):
            self.inst._watcher(fake_proc)
        self.assertEqual(self.inst._awg_fallback_tried, {"mihomo", "xray-native"})

        # Manual stop clears both
        self.inst._in_recovery_restart = False
        self.inst._in_awg_fallback = False
        self.inst._on_stop_success("127.0.0.1", 1355)
        self.assertEqual(self.inst._awg_fallback_tried, set())
        self.assertEqual(self.inst._recovery_restart_count, 0)

    def test_p0_4_runtime_cfg_xray_native_direct_and_spec_direct_domains(self):
        from vless2socks import system_tun
        from vless2socks.xray import config_builder

        self.app._system_tun_direct = lambda: (True, frozenset())
        with mock.patch.object(config_builder, "ensure_direct_xray", return_value=Path(r"C:\bin\xray-direct.exe")):
            rcfg = self.inst._runtime_cfg()
        self.assertEqual(rcfg.get("sendThrough"), "auto")
        self.assertEqual(rcfg.get("xrayPath"), r"C:\bin\xray-direct.exe")
        self.assertEqual(self.inst._system_tun_mode, "direct")
        self.assertTrue(rcfg.get("tun_bypass"))
        self.assertTrue(self.inst._awg_tun_bypass_applied)

        # Direct AWG hostname endpoint goes into SystemTunSpec.direct_domains
        host_url = AmneziaWGServer(
            address="awg.example.com", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32"], dns=["10.2.0.1"], awg={"Jc": "3", "Jmin": "1", "Jmax": "3"},
        ).to_url()
        self.inst.cfg["url"] = host_url
        self.app._system_tun_module = lambda: system_tun
        self.app._system_tun_is_ip = gui.VlessApp._system_tun_is_ip
        spec = gui.VlessApp._system_tun_spec(self.app, {"port": 1888, "tun_name": "v2s-system"}, {}, frozenset())
        self.assertIn("awg.example.com", spec.direct_domains)

    def test_p1_1_on_start_success_does_not_clobber_reader_engine(self):
        fake_proc = mock.Mock(pid=9999)
        self.app.request_save = lambda: None
        self.inst.check_geo_now = mock.Mock()
        self.inst.awg_active_engine = "xray-native"
        self.inst._awg_tun_bypass_applied = True
        self.inst._on_start_success(fake_proc)
        self.assertEqual(self.inst.awg_active_engine, "xray-native")
        self.assertTrue(self.inst._awg_tun_bypass_applied)

    def test_p1_2_system_tun_rebind_restarts_direct_awg_on_toggle(self):
        from vless2socks.xray import config_builder

        rebind = gui.VlessApp._system_tun_rebind
        self.app.SYSTEM_TUN_RESTART_GAP_S = 60.0
        self.app.SYSTEM_TUN_URGENT_GAP_S = 5.0
        self.inst.running = True
        self.inst.is_transitioning = False
        self.inst._bridge_port = None

        # Started before System TUN (applied=False), TUN switches ON -> restarts
        self.inst._awg_tun_bypass_applied = False
        self.inst._system_tun_restart_at = -1e9
        rebind(self.app, True, frozenset(), config_builder)
        self.inst.restart_async.assert_called_once()

        # Already applied=True and TUN is ON -> no restart
        self.inst.restart_async.reset_mock()
        self.inst._awg_tun_bypass_applied = True
        self.inst._system_tun_restart_at = -1e9
        rebind(self.app, True, frozenset(), config_builder)
        self.inst.restart_async.assert_not_called()

        # TUN switches OFF while applied=True (and cfg tun_bypass not pinned) -> restarts
        rebind(self.app, False, frozenset(), config_builder)
        self.inst.restart_async.assert_called_once()

        # Bridged AWG node -> skipped
        self.inst.restart_async.reset_mock()
        self.inst._bridge_port = 1190
        self.inst._awg_tun_bypass_applied = False
        self.inst._system_tun_restart_at = -1e9
        rebind(self.app, True, frozenset(), config_builder)
        self.inst.restart_async.assert_not_called()

    def test_p1_6_periodic_awg_probe_preserves_udp_ok(self):
        self.inst.running = True
        self.inst.healthy = True
        self.inst._awg_probe_done = True
        self.inst._start_time = time.time() - (gui.STARTUP_GRACE_PERIOD_S + 30.0)
        self.inst._last_tunnel_probe = 0.0
        self.inst.awg_probe = {
            "ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": True,
            "ms": 40, "stage": "ok", "error": "", "checked_at": 100.0,
        }
        periodic_res = {
            "ok": True, "tcp_http_ok": True, "tls_ok": True, "udp_ok": None,
            "ms": 28, "stage": "ok", "error": "",
        }
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_awg_tunnel", return_value=periodic_res):
            alive = self.inst.check_health_sync()
        self.assertTrue(alive)
        self.assertIs(self.inst.awg_probe["udp_ok"], True)
        self.assertEqual(self.inst.awg_probe["ms"], 28)


if __name__ == "__main__":
    unittest.main()
