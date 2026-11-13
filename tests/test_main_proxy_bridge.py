"""Bridge (vless2socks/bridge.py, SYSTEM_PROFILE_SPEC.md 15): nodes flagged "bridge" reach their
server through a bridge node; plus the end-to-end probe (8.5), the "no egress" state of a
SystemProfile card and the exit-IP warning of a pinned node (02.11.2026)."""

import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import proxy_groups
import settings_manager
import system_profiles as sp
from vless2socks import bridge
import json
import tempfile
from vless2socks.config import load_config
from vless2socks.tunnel_probe import probe_socks5_tunnel
from vless2socks.xray import config_builder
from tests.test_proxy_groups import _buttons, _texts
from tests import helpers
from tests.gui_base import _Base

HAPP_ROUTES_TUN_FIRST = (
    "          0.0.0.0          0.0.0.0         10.6.7.2         10.6.7.1      0\n"
    "          0.0.0.0        128.0.0.0         On-link          10.6.7.1    256\n"
    "          0.0.0.0          0.0.0.0      192.168.1.1     192.168.1.44     30\n"
)
THRONE_ROUTES = (
    "          0.0.0.0          0.0.0.0      192.168.1.1    192.168.1.157     50\n"
    "          0.0.0.0        248.0.0.0       172.19.0.2       172.19.0.1      0\n"
)
VLESS = "vless://11111111-2222-3333-4444-555555555555@ger2.example:443?type=tcp&security=tls&sni=ger2.example#t"


def _config(data: dict):
    """AppConfig the way main.py gets it: from the instance json file."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(data, f)
    try:
        return load_config(f.name)
    finally:
        Path(f.name).unlink()


class BridgeModuleTest(unittest.TestCase):
    def test_ports(self):
        self.assertEqual(bridge.parse_ports("1191, 1192;1193 1194, x, 1191, 70000"), [1191, 1192, 1193, 1194])
        self.assertEqual(bridge.parse_ports([1191, "1192"]), [1191, 1192])
        self.assertEqual(bridge.format_ports([1191, 1192]), "1191, 1192")

    def test_pick_port(self):
        states = {1191: "down", 1192: "starting", 1193: "up", 1194: "up"}
        pick = lambda own, failed: bridge.pick_port([1191, 1192, 1193, 1194], own, failed, states.get)
        self.assertEqual(pick(1019, ()), 1193)              # first that is up
        self.assertEqual(pick(1019, {1193}), 1194)          # the failed one is skipped
        self.assertEqual(pick(1019, {1193, 1194}), 1192)    # only a starting one is left
        self.assertIsNone(pick(1019, {1192, 1193, 1194}))   # down ones never: go direct
        self.assertEqual(pick(1193, ()), 1194)              # never the node itself

    def test_physical_adapter_whatever_the_order(self):
        self.assertEqual(bridge.physical_interface(HAPP_ROUTES_TUN_FIRST), "192.168.1.44")
        self.assertEqual(bridge.physical_interface(THRONE_ROUTES), "192.168.1.157")
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch("vless2socks.winroute.route_print_default", return_value=HAPP_ROUTES_TUN_FIRST):
            self.assertEqual(config_builder.get_physical_gateway_ip(), "192.168.1.44")

    def test_xray_config_with_bridge(self):
        cfg = _config({"url": VLESS, "listen": "127.0.0.1:1019", "bridgeVia": "127.0.0.1:1191"})
        x = config_builder.build_xray_config(cfg)
        proxy = x["outbounds"][0]
        self.assertEqual(proxy["streamSettings"]["sockopt"]["dialerProxy"], bridge.OUTBOUND_TAG)
        self.assertNotIn("sendThrough", proxy)
        hop = next(o for o in x["outbounds"] if o["tag"] == bridge.OUTBOUND_TAG)
        self.assertEqual(hop["settings"]["servers"][0], {"address": "127.0.0.1", "port": 1191})
        # without bridgeVia nothing of it
        plain = config_builder.build_xray_config(_config({"url": VLESS, "listen": "127.0.0.1:1019"}))
        self.assertFalse(any(o.get("tag") == bridge.OUTBOUND_TAG for o in plain["outbounds"]))
        self.assertNotIn("dialerProxy", plain["outbounds"][0].get("streamSettings", {}).get("sockopt", {}))

    def test_killswitch_config_with_bridge_keeps_routing_to_proxy(self):
        cfg = _config({"url": VLESS, "listen": "127.0.0.1:1019", "bridgeVia": "127.0.0.1:1191",
                                   "killswitch": True})
        x = config_builder.build_xray_config(cfg)
        tags = [o["tag"] for o in x["outbounds"]]
        self.assertEqual(tags[0], "proxy")
        self.assertIn(bridge.OUTBOUND_TAG, tags)
        self.assertNotIn(bridge.OUTBOUND_TAG, [r["outboundTag"] for r in x["routing"]["rules"]])

    def test_bridge_is_a_flag_category(self):
        cat = proxy_groups.system_category("sys:bridge")
        self.assertEqual((cat["name"], cat["check"]), ("Bridge", "is_bridge_node"))
        self.assertIn(cat, proxy_groups.FLAG_CATEGORIES)


def _socks_server(answer_data, hijack: bool = False):
    """Local SOCKS5 that accepts CONNECT like xray does (before reaching the upstream). answer_data: True - the
    'upstream' gives every deep target its right answer; a set of host names - only those answer; False - none.
    hijack: every host gets 200 "redirected" (an interceptor / captive portal answering in the upstream's place)."""
    from vless2socks import tunnel_probe
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    right = {h: (code, text) for h, _p, code, text in tunnel_probe.DEEP_TARGETS}

    def serve_one(conn):
        with conn:
            try:
                conn.recv(3)
                conn.sendall(b"\x05\x00")
                head = conn.recv(4)
                if head[3] == 3:
                    host = conn.recv(conn.recv(1)[0]).decode()
                else:
                    host = socket.inet_ntoa(conn.recv(4))
                conn.recv(2)
                conn.sendall(b"\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00")
                data = conn.recv(512)
                if not data.startswith(b"GET"):
                    return
                if hijack:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 10\r\n\r\nredirected")
                elif answer_data is True or (answer_data and host in answer_data):
                    code, text = right.get(host, ("404", ""))
                    conn.sendall(f"HTTP/1.1 {code} X\r\nContent-Length: {len(text)}\r\n\r\n{text}".encode())
            except OSError:
                pass

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=serve_one, args=(conn,), daemon=True).start()
    threading.Thread(target=serve, daemon=True).start()
    return srv


class DeepProbeTest(unittest.TestCase):
    def test_dead_upstream_passes_shallow_but_fails_deep(self):
        srv = _socks_server(answer_data=False)
        try:
            port = srv.getsockname()[1]
            self.assertTrue(probe_socks5_tunnel("127.0.0.1", port, timeout=0.5)[0])
            ok, reason = probe_socks5_tunnel("127.0.0.1", port, timeout=0.5, deep=True)
            self.assertFalse(ok)
            self.assertIn("does not answer", reason)
        finally:
            srv.close()

    def test_live_upstream_passes_deep(self):
        srv = _socks_server(answer_data=True)
        try:
            ok, reason = probe_socks5_tunnel("127.0.0.1", srv.getsockname()[1], timeout=0.5, deep=True)
            self.assertTrue(ok, reason)
        finally:
            srv.close()

    def test_half_dead_upstream_fails_deep(self):
        # 13.11.2026: a half-dead AmneziaWG path let only www.gstatic.com through - it passed for hours
        srv = _socks_server(answer_data={"www.gstatic.com"})
        try:
            ok, reason = probe_socks5_tunnel("127.0.0.1", srv.getsockname()[1], timeout=0.5, deep=True)
            self.assertFalse(ok)
            self.assertIn("half-dead", reason)
            self.assertIn("www.gstatic.com", reason)
        finally:
            srv.close()

    def test_quorum_tolerates_one_dead_host(self):
        from vless2socks import tunnel_probe
        hosts = {h for h, *_r in tunnel_probe.DEEP_TARGETS[:tunnel_probe.DEEP_QUORUM]}
        srv = _socks_server(answer_data=hosts)
        try:
            self.assertTrue(probe_socks5_tunnel("127.0.0.1", srv.getsockname()[1], timeout=0.5, deep=True)[0])
        finally:
            srv.close()

    def test_interceptor_answers_do_not_count(self):
        srv = _socks_server(answer_data=False, hijack=True)
        try:
            self.assertFalse(probe_socks5_tunnel("127.0.0.1", srv.getsockname()[1], timeout=0.5, deep=True)[0])
        finally:
            srv.close()


class HealthCounterTest(_Base):
    def test_alive_polls_between_probes_do_not_reset_probe_failures(self):
        node = self.add_proxy(1019, "SystemProxy5")
        node.running, node.healthy = True, True
        node._upstream_failures = 2
        node.apply_health_status(True)
        self.assertEqual(node._upstream_failures, 2)

    def test_deep_probe_for_system_bridged_and_bridge_nodes_only(self):
        node = self.add_proxy(1019, "SystemProxy5")
        plain = self.add_proxy(1180, "plain", system=False)
        flagged = self.add_proxy(1181, "flagged", system=False)
        flagged.cfg["on_bridge"] = True
        hop = self.add_proxy(1191, "bridge", system=False)
        hop.cfg["bridge"] = True
        self.assertEqual([n._deep_probe() for n in (node, plain, flagged, hop)], [True, False, True, True])

    def test_deep_probe_for_amneziawg_and_wireguard_nodes(self):
        # 13.11.2026: mihomo of a dead AmneziaWG server answered CONNECT - the shallow probe said "healthy"
        awg = self.add_proxy(1182, "awg", system=False)
        awg.cfg["url"] = "amneziawg://212.8.253.22:51820/?pk=x&peer_pk=y#NL"
        wg = self.add_proxy(1183, "wg", system=False)
        wg.cfg["url"] = "wireguard://1.2.3.4:51820/?pk=x#WG"
        plain = self.add_proxy(1184, "plain2", system=False)
        self.assertEqual([n._deep_probe() for n in (awg, wg, plain)], [True, True, False])

    def test_system_proxy_node_turns_unhealthy(self):
        node = self.add_proxy(1019, "SystemProxy5")
        node.running, node._start_time = True, 0.0
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_socks5_tunnel", return_value=(False, "no data")) as probe:
            results = []
            for _ in range(gui.SELF_RECOVERY_FAIL_THRESHOLD):
                node._last_tunnel_probe = 0.0
                results.append(node.check_health_sync())
            self.assertEqual(results[-1], False)
            self.assertFalse(node.check_health_sync())         # between probes: still down
        self.assertTrue(probe.call_args.kwargs["deep"])


class ProfileCardEgressTest(_Base):
    def test_card_red_with_no_egress(self):
        node = self.add_proxy(1019, "SystemProxy5")
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        helpers.push_cards(self.app, d)
        node.running, node.healthy = True, False
        node._upstream_failures = gui.SELF_RECOVERY_FAIL_THRESHOLD
        node.cfg["on_bridge"], node._bridge_port = True, 1191
        self.app.refresh_overview()
        self.app.update_idletasks()
        model = self.app._mod_card_models_for(node)[0]
        self.assertEqual(model.dot, gui.C["red"])
        self.assertIn(gui.t("sp_no_egress"), model.ports)
        self.assertIn("↪ :1191", model.ports)
        self.assertIsNotNone(model.on_order)                 # {L} is the place to change the number
        self.assertFalse(any("№" in text for text, _ in model.badges))

    def test_click_on_number_asks_and_sets_it(self):
        d = sp.empty()
        sp.create(d, pid=1)
        sp.create(d, pid=2)
        sp.save(d)
        dlg = self.dialogs()                               # the {L} action of the card is the mod's prompt
        with mock.patch.object(dlg, "askstring", return_value="1"):
            self.assertTrue(dlg.dispatch({"card": "2", "id": "logical", "args": [2]}))
        self.assertEqual({p["id"]: p["logical"] for p in sp.load()["profiles"]}, {1: 2, 2: 1})


class PinnedUrlWarningTest(_Base):
    def setUp(self):
        super().setUp()
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.node.cfg["url"] = "vless://old@a:1"
        helpers.tag_node(self.app, 1019, protected="SystemProfile {1} · Profile-5")
        self.node.url_entry = gui.tk.Entry(self.app)
        self.node.url_entry.insert(0, "vless://new@b:2")

    def test_declined_keeps_old_link(self):
        with mock.patch.object(gui.messagebox, "askyesno", return_value=False) as ask:
            self.assertFalse(self.node._confirm_pinned_url_change("vless://new@b:2"))
        ask.assert_called_once()
        self.assertEqual(self.node.url_entry.get(), "vless://old@a:1")

    def test_unconfirmed_typed_link_is_not_saved(self):
        self.assertEqual(self.node.get_config()["url"], "vless://old@a:1")

    def test_confirmed_or_free_node_or_same_link_pass(self):
        with mock.patch.object(gui.messagebox, "askyesno", return_value=True):
            self.assertTrue(self.node._confirm_pinned_url_change("vless://new@b:2"))
        free = self.add_proxy(1180, "free", system=False)
        free.cfg["url"] = "vless://x@c:3"
        with mock.patch.object(gui.messagebox, "askyesno") as ask:
            self.assertTrue(free._confirm_pinned_url_change("vless://y@d:4"))
            self.assertTrue(self.node._confirm_pinned_url_change("vless://old@a:1"))
        ask.assert_not_called()


class BridgeGuiTest(_Base):
    def setUp(self):
        super().setUp()
        self.b1 = self.add_proxy(1191, "SWEDEN 3", system=False)
        self.b2 = self.add_proxy(1192, "USA 3", system=False)
        for b in (self.b1, self.b2):
            b.cfg["bridge"] = True
            b.running, b.healthy = True, True
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.node.cfg["on_bridge"] = True

    def _menu_labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]

    def _menu_index(self, menu, label):
        return next(i for i in range(menu.index("end") + 1)
                    if menu.type(i) != "separator" and menu.entrycget(i, "label") == label)

    def test_bridges_are_the_flagged_proxies_in_overview_order(self):
        self.assertEqual(self.app._bridge_ports(), [1191, 1192])
        self.b2.cfg["order"] = 0.5
        self.assertEqual(self.app._bridge_ports(), [1192, 1191])
        self.assertEqual(self.app._bridge_state(1191), "up")
        self.assertIsNone(self.app._bridge_state(1019))                    # not a bridge
        self.assertTrue(proxy_groups.in_system_category("sys:bridge", self.b1))
        self.assertFalse(proxy_groups.in_system_category("sys:bridge", self.node))

    def test_runtime_config_takes_the_first_bridge_that_is_up(self):
        self.assertEqual(self.node._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")
        self.b1.healthy = False
        self.b1.running = False
        self.assertEqual(self.node._runtime_cfg()["bridgeVia"], "127.0.0.1:1192")
        self.assertNotIn("bridgeVia", self.node.get_config())          # never saved
        self.assertTrue(self.node.get_config()["on_bridge"])            # the setting is
        self.b1.cfg["on_bridge"] = True
        self.assertNotIn("bridgeVia", self.b1._runtime_cfg())           # a bridge never goes via a bridge

    def test_failed_bridge_moves_to_next_then_direct(self):
        n = self.node
        n.running, n.healthy, n._start_time = True, True, 0.0
        n.process = mock.Mock(poll=mock.Mock(return_value=None))
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")

        def fail_twice():
            with mock.patch.object(gui, "is_port_alive", return_value=True), \
                 mock.patch.object(gui, "probe_socks5_tunnel", return_value=(False, "no data")), \
                 mock.patch.object(n, "_bridge_pick_async", n._bridge_pick_and_restart), \
                 mock.patch.object(n, "_dispatch_ui", lambda fn: fn()), \
                 mock.patch.object(n, "restart") as restart:
                alive = True
                for _ in range(gui.BRIDGE_FALLBACK_THRESHOLD):
                    n._last_tunnel_probe = 0.0
                    alive = n.check_health_sync()
                self.assertFalse(alive)
                n.apply_health_status(alive)
            restart.assert_called_once_with(blocking=False)
            n._upstream_failures = 0                                  # a restart starts over

        fail_twice()
        self.assertEqual(n._bridge_failed, {1191})
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1192")
        fail_twice()
        self.assertNotIn("bridgeVia", n._runtime_cfg())                 # none left: direct
        self.assertTrue(n._bridge_direct)
        self.assertEqual(n._upstream_fail_limit(), gui.SELF_RECOVERY_FAIL_THRESHOLD)
        self.assertIn(gui.t("topo_fallback_direct", n=1), self.app._topology_row().stages[1][1])
        # a new bridge lets it try again
        b3 = self.add_proxy(1193, "USA 4", system=False)
        b3.running, b3.healthy = True, True
        with mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            b3.set_bridge_node(True)
        self.assertEqual(restart.call_args[0][0], [n])
        self.assertFalse(n._bridge_direct)
        self.assertEqual(n._bridge_failed, set())                     # starts over from the first bridge
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")

    def _sync_pick(self, inst):
        return (mock.patch.object(inst, "_bridge_pick_async", inst._bridge_pick_and_restart),
                mock.patch.object(inst, "_dispatch_ui", lambda fn: fn()))

    def test_quick_pick_skips_bridges_that_do_not_reach_the_server(self):
        b3 = self.add_proxy(1193, "USA 4", system=False)
        b3.cfg["bridge"], b3.running, b3.healthy = True, True, True
        n = self.node
        n.cfg["url"] = "vless://11111111-2222-3333-4444-555555555555@ger2.example:443?type=tcp&security=tls&sni=x.example#t"
        n.running, n._bridge_port = True, 1191
        p1, p2 = self._sync_pick(n)
        with p1, p2, mock.patch.object(bridge, "quick_pick", return_value={1192: False, 1193: True}) as pick, \
             mock.patch.object(n, "restart") as restart:
            n._repick_bridge("no egress")
        self.assertEqual(pick.call_args[0][:3], ([1192, 1193], "ger2.example", 443))
        restart.assert_called_once_with(blocking=False)
        self.assertEqual(n._bridge_failed, {1191, 1192})
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1193")
        self.assertFalse(n._bridge_picking)

    def test_bridge_down_moves_its_riders_at_once(self):
        other = self.add_proxy(1181, "other", system=False)
        other.cfg["on_bridge"] = True
        for inst, via in ((self.node, 1191), (other, 1192)):
            inst.running, inst._bridge_port = True, via
        with mock.patch.object(gui.ProxyInstance, "_repick_bridge") as repick:
            self.assertEqual(self.app._on_bridge_down(self.b1), 1)
        repick.assert_called_once()
        # the bridge turning unhealthy calls it
        b = self.b1
        b.running, b.healthy, b._start_time = True, True, 0.0
        b.process = mock.Mock(poll=mock.Mock(return_value=None))
        with mock.patch.object(self.app, "_on_bridge_down", create=True) as down:
            b.apply_health_status(False)
        down.assert_called_once_with(b)

    def test_on_bridge_proxies_are_probed_every_10_s(self):
        n = self.node
        n.running, n._start_time = True, 0.0
        with mock.patch.object(gui, "is_port_alive", return_value=True), \
             mock.patch.object(gui, "probe_socks5_tunnel", return_value=(True, "ok")) as probe, \
             mock.patch.object(gui.time, "time", return_value=1000.0):
            n._last_tunnel_probe = 1000.0 - gui.BRIDGE_PROBE_INTERVAL_S
            n.check_health_sync()
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(gui.BRIDGE_PROBE_INTERVAL_S, 10.0)

    def test_watcher_always_keeps_bridges_up_and_shows_a_pill(self):
        import proxy_watcher
        plain = self.add_proxy(1180, "plain", system=False)
        self.assertTrue(proxy_watcher.is_watched(self.b1, ["group:x"]))
        self.assertFalse(proxy_watcher.is_watched(plain, ["group:x"]))
        for b in (self.b1, self.b2):
            b.cfg["url"] = "vless://11111111-2222-3333-4444-555555555555@a.example:443#b"
        pills = {p.key: p for p in proxy_watcher.pills(self.app.instances, ["all"], [])}
        self.assertEqual((pills["flag:bridge"].label, pills["flag:bridge"].up, pills["flag:bridge"].total),
                         ("Bridge", 2, 2))

    def _sids(self, *insts):
        for n, inst in enumerate((self.b1, self.b2) + insts, start=1):
            inst.cfg["sid"] = f"Proxy-{n}"

    def test_on_bridge_setting_makes_the_service_chain(self):
        # 15.8 A1: On-Bridge is only a service chain - the classic flag is never set, nothing restarts here
        free = self.add_proxy(1180, "free", system=False)
        self._sids(free)
        free.running = True
        with mock.patch.object(free, "restart") as restart, \
                mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            free.set_on_bridge(True)
        restart.assert_not_called()
        self.assertFalse(free.cfg.get("on_bridge"))
        self.assertTrue(free.has_onbridge_chain())
        with mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            free.set_on_bridge(False)
        self.assertFalse(free.has_onbridge_chain())

    def test_removing_a_bridge_restarts_only_its_users(self):
        other = self.add_proxy(1181, "other", system=False)
        other.cfg["on_bridge"] = True
        for n, via in ((self.node, 1192), (other, 1191)):
            n.running, n._bridge_port = True, via
        with mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            self.b2.set_bridge_node(False)
        self.assertEqual(restart.call_args[0][0], [self.node])
        self.assertEqual(self.app._bridge_ports(), [1191])

    def test_topology_line(self):
        self.node.running, self.node._bridge_port = True, 1191
        self.app._host_ip, self.app._host_ip_at = "109.0.0.1", 1.0
        self.app.refresh_overview()
        texts = _texts(self.app)
        self.assertIn(f"🖥 host {gui.HOST_IP_MASK}", texts)              # hidden until the eye is clicked
        self.assertNotIn("🖥 host 109.0.0.1", texts)
        self.assertIn(f"🌉 Bridge 2/2 · {gui.t('topo_bridge_via', n=1)}", texts)
        self.assertIsNotNone(self.app.overview_view.topology_slot)
        # the eye shows it, a second click hides it again
        eye = _buttons(self.app, "eye", "__topology__")
        self.assertEqual(len(eye), 1)
        self.app.overview_view.invoke(eye[0])
        self.app.update_idletasks()
        self.assertIn("🖥 host 109.0.0.1", _texts(self.app))
        self.app.overview_view.invoke(_buttons(self.app, "eye", "__topology__")[0])
        self.app.update_idletasks()
        self.assertIn(f"🖥 host {gui.HOST_IP_MASK}", _texts(self.app))

    def test_no_eye_before_the_first_measurement(self):
        self.app._host_ip = ""
        self.assertIsNone(self.app._topology_row().eye)

    def test_overview_right_click_sets_bridge_and_on_bridge(self):
        free = self.add_proxy(1193, "USA 4", system=False)
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(free, 0, 0)
        menu = self.app._card_context_menu
        menu.invoke(self._menu_index(menu, "🌉 Bridge"))                  # system group Bridge
        self.assertTrue(free.is_bridge_node())
        self.assertEqual(self.app._bridge_ports(), [1191, 1192, 1193])
        self.assertIn(" 🌉 Bridge ", [b[0] for b in self.app._card_model(free, 0, None).badges])

        # stage 2: "⛓ On-Bridge через цепочку" makes the node's service chain (the classic "↪ On-Bridge" is gone)
        plain = self.add_proxy(1180, "plain", system=False)
        for n, inst in enumerate((self.b1, self.b2, free, plain), start=1):
            inst.cfg["sid"] = f"Proxy-{n}"
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(plain, 0, 0)
        menu = self.app._card_context_menu
        with mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            menu.invoke(self._menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}"))
        self.assertFalse(plain.is_on_bridge())
        self.assertTrue(plain.has_onbridge_chain())
        self.assertIn(" ⛓ On-Bridge · SWEDEN 3 :1191 ", [b[0] for b in self.app._card_model(plain, 0, None).badges])

    def test_on_bridge_item_is_off_for_a_bridge(self):
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(self.b1, 0, 0)
        menu = self.app._card_context_menu
        idx = self._menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}")
        self.assertEqual(str(menu.entrycget(idx, "state")), "disabled")

    def test_proxy_tab_has_bridge_and_on_bridge(self):
        free = self.add_proxy(1180, "free", system=False)
        free.bridge_node_var = gui.tk.BooleanVar(master=self.app, value=False)
        free.on_bridge_var = gui.tk.BooleanVar(master=self.app, value=False)
        free.onbridge_chain_var = gui.tk.BooleanVar(master=self.app, value=False)
        free.set_bridge_node(True)
        self.assertTrue(free.bridge_node_var.get())
        plain = self.add_proxy(1181, "plain", system=False)
        self._sids(free, plain)
        plain.on_bridge_var = gui.tk.BooleanVar(master=self.app, value=False)
        plain.onbridge_chain_var = gui.tk.BooleanVar(master=self.app, value=False)
        with mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            plain.set_on_bridge(True)
        self.assertFalse(plain.on_bridge_var.get())              # the classic flag is never set (15.8 A1)
        self.assertTrue(plain.onbridge_chain_var.get())
        self.assertTrue(gui.t("lbl_bridge") and gui.t("lbl_on_bridge"))

    def test_profile_card_menu_sets_on_bridge_of_its_node(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        sp.save(d)
        self.node.cfg["on_bridge"] = False
        self.node.cfg["sid"] = "Proxy-5"
        dlg = self.dialogs()                               # the mod's menu: NODE_SET_ON_BRIDGE by the node's sid
        menu = dlg._context_menu(5, self.node_list(), 0, 0)
        menu.invoke(self._menu_index(menu, f"⛓ {gui.t('sp_ctx_on_bridge', port=1019)}"))
        dlg.host.node_set_on_bridge.assert_called_once_with("Proxy-5", True)

    def test_selection_menu(self):
        free = self.add_proxy(1180, "free", system=False)
        self._sids(free)
        with mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            self.app._set_on_bridge_many([free, self.b1], True)
            self.assertTrue(free.has_onbridge_chain())              # 15.8 A1: the service chain, never the flag
            self.assertFalse(free.is_on_bridge())
            self.assertFalse(self.b1.has_onbridge_chain())          # a bridge never gets On-Bridge from a bulk action
            self.app._set_on_bridge_many([free], False)
        self.assertFalse(free.has_onbridge_chain())
        self.app._set_bridge_many([free], True)
        self.assertTrue(free.is_bridge_node())

    def test_old_options_list_moves_to_the_flag_once(self):
        b3 = self.add_proxy(1193, "USA 4", system=False)
        settings_manager.set_setting(bridge.SETTING_PORTS, "1193, 1999")
        with mock.patch.object(self.app, "save_all") as save:
            self.app._migrate_bridge_ports()
        save.assert_called_once()
        self.assertTrue(b3.is_bridge_node())
        self.assertEqual(settings_manager.get_setting(bridge.SETTING_PORTS, ""), "")
        self.app._migrate_bridge_ports()                          # nothing left to move

    def test_restart_queue_puts_system_proxy_first(self):
        plain = self.add_proxy(1180, "plain", system=False)
        sysn = self.add_proxy(1018, "SystemProxy4")
        order = []
        for n in (plain, sysn):
            n.restart_async = (lambda callback=None, n=n: (order.append(n), callback and callback()))
        with mock.patch.object(self.app, "after", side_effect=lambda ms, fn=None: fn and fn()):
            self.assertEqual(self.app.restart_proxies_throttled([plain, sysn]), 2)
        self.assertEqual(order, [sysn, plain])


if __name__ == "__main__":
    unittest.main()
