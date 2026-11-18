"""Watcher stop-list + back-off pause (node_backoff.py, 18.11.2026) and its web side (host_web proxies.hold /
proxies.holds, the row fields hold / hold_until / hold_text, a user's start clears the pause).

The pure logic runs over fake nodes (no Tk); the ops run over the light Tk app of tests.gui_base._Base (withdrawn root,
temp settings folder -> temp runtime/watcher_backoff.json and logs/watcher.log; no proxy process is started)."""

import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auto_rotation
import gui
import host_web
import ip_history
import node_backoff as nb
import proxy_watcher
from host_web import WebError
from host_web import nodes as hn
from host_web import proxies as hp  # noqa: F401 - registers the proxies.* ops
from tests.gui_base import _Base

VLESS = "vless://11111111-2222-4333-8444-555555555555@192.0.2.1:443?type=tcp&security=tls#Demo"


class FakeNode:
    def __init__(self, sid, port, running=False, healthy=False, system=False):
        self.cfg = {"sid": sid, "name": f"N{port}", "listen": f"127.0.0.1:{port}", "url": VLESS}
        self.running, self.healthy, self.is_transitioning = running, healthy, False
        self._system = system

    def get_display_name(self):
        return self.cfg["name"]

    def get_listen(self):
        return "127.0.0.1", str(self.cfg["listen"].rpartition(":")[2])

    def is_system_proxy(self):
        return self._system

    def is_work_proxy(self):
        return False

    def is_bridge_node(self):
        return False

    def is_telegram_proxy(self):
        return False


class BackoffLogicTest(unittest.TestCase):
    def setUp(self):
        import shutil
        import tempfile
        import settings_manager
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_backoff_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json")
        p.start()
        self.addCleanup(p.stop)
        nb.reset_cache()
        self.addCleanup(nb.reset_cache)
        nb.set_logger(None)
        self.ok = FakeNode("Proxy-1", 1081, running=True, healthy=True)     # the network works
        self.n = FakeNode("Proxy-9", 1089)

    def fail_starts(self, node, k, t0):
        """k starts, each down again after the grace."""
        t = t0
        for _ in range(k):
            nb.note_start(node, True, now=t)
            node.running = False
            t += nb.START_GRACE_S + 1
            nb.sweep([self.ok, node], now=t)
        return t

    def test_three_failed_starts_pause_with_growing_steps(self):
        t = self.fail_starts(self.n, 2, 1000.0)
        self.assertFalse(nb.is_paused(self.n, now=t), "two failures: no pause yet")
        t = self.fail_starts(self.n, 1, t)
        until = nb.paused_until(self.n, now=t)
        self.assertAlmostEqual(until - t, nb.PAUSE_STEPS_S[0], delta=1)
        self.assertTrue(nb.blocked(self.n, now=t))
        # the pause ends: logged, 3 more tries, then the next step (30 min)
        t = until + 1
        nb.sweep([self.ok, self.n], now=t)
        self.assertFalse(nb.is_paused(self.n, now=t))
        t = self.fail_starts(self.n, 3, t)
        self.assertAlmostEqual(nb.paused_until(self.n, now=t) - t, nb.PAUSE_STEPS_S[1], delta=1)
        log = nb.log_path().read_text(encoding="utf-8")
        self.assertIn("pause: N1089 (Proxy-9 :1089)", log)
        self.assertIn("pause over: N1089", log)
        self.assertIn("start: N1089", log)

    def test_steps_cap_at_the_last(self):
        st = nb.state()
        st.nodes["Proxy-9"] = {"fails": 3, "level": 9, "until": 0.0, "last_start": 0.0, "name": "", "port": 0,
                               "reason": ""}
        nb.sweep([self.ok, self.n], now=5000.0)
        self.assertAlmostEqual(nb.paused_until(self.n, now=5000.0) - 5000.0, nb.PAUSE_STEPS_S[-1], delta=1)

    def test_stable_run_clears_and_manual_start_clears(self):
        t = self.fail_starts(self.n, 3, 1000.0)
        self.assertTrue(nb.is_paused(self.n, now=t))
        self.n.running = self.n.healthy = True
        nb.sweep([self.ok, self.n], now=t)
        nb.sweep([self.ok, self.n], now=t + nb.STABLE_S + 1)
        self.assertFalse(nb.is_paused(self.n, now=t + nb.STABLE_S + 1))
        self.assertNotIn("Proxy-9", nb.state().nodes)
        # manual start
        self.n.running = self.n.healthy = False
        t = self.fail_starts(self.n, 3, t + 1000)
        self.assertTrue(nb.is_paused(self.n, now=t))
        self.assertTrue(nb.manual_start(self.n))
        self.assertFalse(nb.is_paused(self.n))

    def test_no_pause_without_network_or_for_always_watched(self):
        self.ok.running = self.ok.healthy = False
        t = self.fail_starts(self.n, 4, 1000.0)
        self.assertFalse(nb.is_paused(self.n, now=t), "no node runs healthy: the network, not the node")
        self.ok.running = self.ok.healthy = True
        sysn = FakeNode("Proxy-5", 1085, system=True)
        t = self.fail_starts(sysn, 4, t)
        self.assertFalse(nb.is_paused(sysn, now=t), "SystemProxy is never paused automatically")

    def test_running_unhealthy_after_grace_pauses(self):
        t = 1000.0
        for _ in range(3):
            nb.note_start(self.n, True, now=t)
            t += 5
        self.n.running, self.n.healthy = True, False
        nb.sweep([self.ok, self.n], now=t)
        self.assertFalse(nb.is_paused(self.n, now=t), "within the start grace")
        nb.sweep([self.ok, self.n], now=t + nb.START_GRACE_S + 1)
        self.assertTrue(nb.is_paused(self.n, now=t + nb.START_GRACE_S + 1))

    def test_stoplist_file_format_and_reload(self):
        self.assertTrue(nb.set_stoplisted("Proxy-9", True, "N1089", 1089, note="test"))
        self.assertFalse(nb.set_stoplisted("Proxy-9", True))
        data = json.loads(nb.state_path().read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["stoplist"]["Proxy-9"]["port"], 1089)
        nb.reset_cache()
        self.assertTrue(nb.is_stoplisted(self.n))
        self.assertEqual(nb.view(self.n)["hold"], "stop")
        # stop-listed: never paused automatically (nothing to pause - the Watcher leaves it alone)
        t = self.fail_starts(self.n, 4, 1000.0)
        self.assertFalse(nb.is_paused(self.n, now=t))
        self.assertTrue(nb.set_stoplisted("Proxy-9", False))
        self.assertFalse(nb.blocked(self.n))
        self.assertEqual(nb.snapshot()["stoplist"], [])

    def test_plain_counters_not_written(self):
        nb.note_start(self.n, True, now=1.0)
        nb.set_stoplisted("Proxy-2", True)
        data = json.loads(nb.state_path().read_text(encoding="utf-8"))
        self.assertEqual(data["nodes"], {}, "fails without a pause stay in memory")

    def test_watcher_and_rotation_skip_blocked(self):
        with mock.patch.object(proxy_watcher, "scope_ws", return_value=None), \
                mock.patch.object(auto_rotation, "is_enabled", return_value=False):
            self.assertTrue(proxy_watcher.is_watched(self.n, [proxy_watcher.ALL], ws=None))
            nb.set_stoplisted("Proxy-9", True)
            self.assertFalse(proxy_watcher.is_watched(self.n, [proxy_watcher.ALL], ws=None))
            sysn = FakeNode("Proxy-5", 1085, system=True)
            nb.set_stoplisted("Proxy-5", True)
            self.assertFalse(proxy_watcher.is_watched(sysn, [proxy_watcher.ALL], ws=None),
                             "the stop-list wins over always-watched")
            nb.set_stoplisted("Proxy-9", False)
            nb.pause(self.n, 600)
            self.assertFalse(proxy_watcher.is_watched(self.n, [proxy_watcher.ALL], ws=None))
            # Reviver: a paused node is never due
            rv = proxy_watcher.Reviver(clock=lambda: 1e9)
            self.assertEqual(rv.due([self.n], [proxy_watcher.ALL], True), [])

    def test_rotation_snapshot(self):
        a = FakeNode("Proxy-11", 1111)
        b = FakeNode("Proxy-12", 1112, running=True, healthy=True)
        c = FakeNode("Proxy-13", 1113)
        nb.pause(a, 600)
        nb.set_stoplisted("Proxy-12", True)
        with mock.patch.object(auto_rotation, "chain_nodes", return_value=set()), \
                mock.patch.object(auto_rotation, "kind_of_cfg", return_value="vless"):
            snap = auto_rotation.snapshot([a, b, c], "", None, mock.Mock(key=lambda i: i.cfg["sid"]))
        sids = [x.sid for x in snap.cands]
        self.assertEqual(sids, ["Proxy-13"])
        self.assertIn("Proxy-12", snap.pinned, "stop-listed + running: never stopped by the rotation")


class HostWebHoldTest(_Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json"),
                  mock.patch.object(host_web, "_loaded", True),
                  mock.patch.object(host_web, "token_path", return_value=self.tmp / "runtime" / "web_token"),
                  mock.patch.object(gui, "is_port_free", return_value=True)):
            p.start()
            self.patches.append(p)
        ip_history.reload()
        nb.reset_cache()
        nb.set_logger(None)
        self.app.watcher_reviver = proxy_watcher.Reviver()
        self.app.watcher_enabled = False
        self.app.watcher_hold_set = types.MethodType(gui.VlessApp.watcher_hold_set, self.app)
        self.p1 = self.add(1081, "NL")
        self.p2 = self.add(1082, "DE")

    def tearDown(self):
        for i in list(self.app.instances):
            i.running = False
        super().tearDown()
        nb.reset_cache()
        ip_history.reload()

    def add(self, port, name):
        cfg = {"name": name, "url": VLESS, "listen": f"127.0.0.1:{port}", "order": port - 1080,
               "sid": f"Proxy-{port - 1080}"}
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        inst.start_async = mock.Mock()
        inst.stop_async = mock.Mock()
        inst.restart_async = mock.Mock()
        self.app.instances.append(inst)
        return inst

    def call(self, op_name, /, **args):
        return host_web._OPS[op_name]["fn"](self.app, dict(args))

    def test_row_fields_and_hold_ops(self):
        rows = {r["sid"]: r for r in self.call("proxies.list")["items"]}
        self.assertEqual((rows["Proxy-1"]["hold"], rows["Proxy-1"]["hold_until"], rows["Proxy-1"]["hold_text"]),
                         ("", 0, ""))
        d = self.call("proxies.hold", sid="Proxy-1", action="stop")
        self.assertEqual(d["node"]["hold"], "stop")
        self.assertTrue(nb.is_stoplisted("Proxy-1"))
        self.assertEqual(nb.state().stoplist["Proxy-1"]["port"], 1081)
        d = self.call("proxies.hold", sid="Proxy-2", action="pause")
        self.assertEqual(d["node"]["hold"], "pause")
        self.assertRegex(d["node"]["hold_text"], r"^\d\d:\d\d$")
        self.assertGreater(d["node"]["hold_until"], 0)
        holds = self.call("proxies.holds")
        self.assertEqual([e["sid"] for e in holds["stoplist"]], ["Proxy-1"])
        self.assertEqual([e["sid"] for e in holds["paused"]], ["Proxy-2"])
        self.assertEqual(self.call("proxies.hold", sid="Proxy-2", action="unpause")["node"]["hold"], "")
        self.assertEqual(self.call("proxies.hold", sid="Proxy-1", action="unstop")["node"]["hold"], "")
        with self.assertRaises(WebError) as cm:
            self.call("proxies.hold", sid="Proxy-1", action="bogus")
        self.assertEqual(cm.exception.code, "bad_args")
        with self.assertRaises(WebError):
            self.call("proxies.hold", sid="Proxy-99", action="stop")
        log = nb.log_path().read_text(encoding="utf-8")
        self.assertIn("stop-list +: NL (Proxy-1 :1081)", log)
        self.assertIn("pause cleared: DE", log)

    def test_user_start_clears_pause_keeps_stoplist(self):
        nb.pause(self.p1, 600)
        self.call("proxies.toggle", sid="Proxy-1")
        self.p1.start_async.assert_called_once()
        self.assertFalse(nb.is_paused(self.p1))
        nb.pause(self.p2, 600)
        nb.set_stoplisted("Proxy-2", True)
        hn.nodes_start(self.app, {"sid": "Proxy-2"})
        self.assertFalse(nb.is_paused(self.p2))
        self.assertTrue(nb.is_stoplisted(self.p2), "a manual start keeps the stop-list")

    def test_start_hooks_count_tries_and_exit_logged(self):
        self.p1._backoff_note_start(True)
        self.p1._backoff_note_start(False)
        self.assertEqual(nb.state().nodes["Proxy-1"]["fails"], 2)
        nb.set_stoplisted("Proxy-1", True)
        self.assertTrue(self.p1._backoff_blocked())
        log = nb.log_path().read_text(encoding="utf-8")
        self.assertIn("start: NL (Proxy-1 :1081)", log)
        self.assertIn("start failed: NL", log)


if __name__ == "__main__":
    unittest.main()
