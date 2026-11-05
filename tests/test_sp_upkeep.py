"""Upkeep of tagged nodes (04.11.2026; MODS_CONTRACT.md "Stage 4"): fresh IP checks of the nodes a live mod tags
keep_fresh, a real bridge -> SOCKS5 upstream probe, and On-Bridge auto-rotation to the best bridge
(bridge.best_bridge, gui.App._rotate_bridges)."""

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
import mod_nodes
from vless2socks import bridge
from tests import helpers
from tests.test_main_proxy_bridge import BridgeGuiTest

SOCKS_URL = "socks5://user:pass@upstream.example:8000#up"


def _fake_bridge(answer_upstream: bool):
    """Local SOCKS5 'bridge': accepts CONNECT at once (like xray), then the 'upstream' answers the greeting
    only when answer_upstream. Returns the port; the server thread serves one client."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        c, _ = srv.accept()
        try:
            c.recv(3)
            c.sendall(b"\x05\x00")
            c.recv(262)
            c.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
            c.recv(4)
            if answer_upstream:
                c.sendall(b"\x05\x02")
            else:
                c.close()
        finally:
            srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1]


class BridgeMeasureTest(unittest.TestCase):
    def test_socks_upstream_must_answer(self):
        self.assertTrue(bridge.reaches_server(_fake_bridge(True), "u.example", 8000, tls=False, socks=True, timeout=2))
        # CONNECT accepted but the upstream is silent: used to pass (CONNECT reply alone)
        self.assertFalse(bridge.reaches_server(_fake_bridge(False), "u.example", 8000, tls=False, socks=True,
                                               timeout=2))

    def test_socks_upstream_of_url(self):
        self.assertTrue(bridge.socks_upstream(SOCKS_URL))
        self.assertFalse(bridge.socks_upstream("vless://11111111-2222-3333-4444-555555555555@h.example:443"
                                               "?security=tls&sni=h.example#t"))

    def test_best_bridge_hysteresis(self):
        lat = {1: 1.0, 2: 1.3, 3: 3.0, 4: None}
        self.assertEqual(bridge.best_bridge(lat, current=2), 2)        # a bit slower: stays
        self.assertEqual(bridge.best_bridge(lat, current=3), 1)        # 3x and 2 s slower: moves
        self.assertEqual(bridge.best_bridge(lat, current=4), 1)        # dead: moves
        self.assertEqual(bridge.best_bridge(lat, current=1, preferred=2), 2)   # user's choice works: back to it
        self.assertEqual(bridge.best_bridge(lat, current=1, preferred=3), 1)   # user's choice too slow
        self.assertIsNone(bridge.best_bridge({1: None}, current=1))


class SpRotateTest(BridgeGuiTest):
    def _rotate(self, lat, current=1191):
        n = self.node
        n.cfg["url"] = SOCKS_URL
        n.running, n._bridge_port = True, current
        with mock.patch.object(bridge, "measure_all", return_value=lat) as measure, \
             mock.patch.object(n, "_dispatch_ui", lambda fn: fn()), \
             mock.patch.object(n, "restart") as restart:
            gui.VlessApp._rotate_bridges(self.app, [n])
        return measure, restart

    def test_moves_off_a_dead_bridge(self):
        measure, restart = self._rotate({1191: None, 1192: 1.2})
        self.assertTrue(measure.call_args.kwargs["socks"])
        restart.assert_called_once_with(blocking=False)
        self.assertEqual(self.node._runtime_cfg()["bridgeVia"], "127.0.0.1:1192")

    def test_stays_on_a_working_bridge(self):
        _, restart = self._rotate({1191: 1.4, 1192: 1.1})
        restart.assert_not_called()
        self.assertEqual(self.node._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")

    def test_slow_bridge_swapped_at_most_once_per_cooldown(self):
        _, restart = self._rotate({1191: 6.0, 1192: 1.0})
        restart.assert_called_once()
        self.node._bridge_auto_port = None
        _, restart = self._rotate({1191: 6.0, 1192: 1.0})
        restart.assert_not_called()

    def test_strict_choice_is_left_alone(self):
        self.node.cfg["bridge_pref"], self.node.cfg["bridge_strict"] = 1191, True
        measure, restart = self._rotate({1191: None, 1192: 1.0})
        measure.assert_not_called()
        restart.assert_not_called()

    def test_upkeep_checks_ip_of_every_tagged_node_and_rotates_riders(self):
        n = self.node
        n.running, n._bridge_port = True, 1191
        with mock.patch.object(self.app, "_tagged_upkeep_nodes", create=True, return_value=[n]), \
             mock.patch.object(n, "check_geo_now") as geo, \
             mock.patch.object(gui, "submit_background", lambda fn: fn()), \
             mock.patch.object(self.app, "_rotate_bridges", create=True) as rotate:
            gui.VlessApp._tagged_upkeep(self.app)
        geo.assert_called_once_with()
        rotate.assert_called_once_with([n])


class KeepFreshNodesTest(BridgeGuiTest):
    """Which nodes get the upkeep: tags with keep_fresh of a LIVE mod, running and not in transition."""

    def setUp(self):
        super().setUp()
        self.now = [1000.0]
        self.app._node_tags = mod_nodes.NodeTagsStore(None, clock=lambda: self.now[0])

    def nodes_now(self):
        return gui.VlessApp._tagged_upkeep_nodes(self.app)

    def test_only_running_nodes_tagged_keep_fresh(self):
        other = self.add_proxy(1180, "other", system=False)
        tagged = self.add_proxy(1181, "tagged", system=False)
        helpers.tag_node(self.app, 1019, keep_fresh=True)
        helpers.tag_node(self.app, 1180, keep_fresh=False)
        self.node.running = other.running = True
        self.assertEqual(self.nodes_now(), [self.node])     # 1180: no keep_fresh, 1181: no tag
        self.node.running = False
        self.assertEqual(self.nodes_now(), [])
        self.assertFalse(tagged.running)

    def test_node_in_transition_waits(self):
        helpers.tag_node(self.app, 1019)
        self.node.running = True
        self.node.is_transitioning = True
        self.assertEqual(self.nodes_now(), [])

    def test_upkeep_pauses_while_the_mod_is_not_live_and_the_protection_stays(self):
        helpers.tag_node(self.app, 1019, protected="pinned")
        self.node.running = True
        self.assertEqual(self.nodes_now(), [self.node])
        self.now[0] += mod_nodes.LIVE_SECONDS + 1
        self.assertEqual(self.nodes_now(), [])
        self.assertEqual(self.app._node_lock_reason(self.node), "pinned")     # tags never expire


if __name__ == "__main__":
    unittest.main()
