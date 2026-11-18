"""Mod "apps": the control-port command WEB <json> (mods/apps/apps_web.py) for the web view of the main window.
A fake console (no Tk, no TUN, no UAC, no host): the ops read its state, post Tk work through its _ui queue."""

import json
import os
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

if not os.environ.get("V2S_MOD_PORT_APPS"):          # never the running app's 10197
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["V2S_MOD_PORT_APPS"] = str(_s.getsockname()[1])

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "apps"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

import apps_model  # noqa: E402
import apps_web  # noqa: E402


class FakeWatcher:
    def __init__(self, tun=None):
        self.tun = tun

    def snapshot(self):
        return {"result": "kept", "watcher": True, "tun": "running", "msg": "", "error": "", "apps": ["Discord"],
                "host": True, "nodes": [{"sid": "x"}], "retry_in": 0}


class FakeTun:
    def __init__(self):
        self.asked = []

    def traffic_report(self, port, name=""):
        self.asked.append((port, name))
        return SimpleNamespace(tcp=3, udp=2, other=0, recent=["12:00:00 [TCP] Discord.exe -> 1.2.3.4:443"])


def make_console(tun=None):
    data = apps_model.empty()
    inst = apps_model.add_instance(data, "Приложение1")
    app = apps_model.add_app(data, inst["id"], "Discord.exe")
    apps_model.set_proxies(app, "vless", ["Proxy-1", "Proxy-2"])
    data["watcher"] = True
    c = SimpleNamespace(data=data, task="ok", nodes=[{"sid": "Proxy-1", "port": 1081}, {"sid": "Proxy-2", "port": 1082}],
                        chains={"chains": []}, watcher=FakeWatcher(tun), jobs=[], statuses=[], calls=[])
    c._ui = lambda fn: c.jobs.append(fn)
    c.status = lambda text: c.statuses.append(text)
    c.install_task = lambda: c.calls.append("install")
    c.remove_task = lambda ask=None: c.calls.append(("remove", ask()))
    c.update_now = lambda ask=None: c.calls.append(("update", ask()))
    return c, app


def run(c, line, log=None, stale=None):
    return json.loads(apps_web.reply(c, line, log or [], stale=stale))


class WebStateTest(unittest.TestCase):
    def test_state_has_snapshot_task_and_no_nodes(self):
        c, _ = make_console()
        d = run(c, '{"op": "state"}', stale=lambda: True)
        self.assertTrue(d["ok"])
        self.assertTrue(d["watcher"])
        self.assertEqual(d["task"], "ok")
        self.assertEqual(d["snapshot"]["tun"], "running")
        self.assertNotIn("nodes", d["snapshot"])
        self.assertTrue(d["code_stale"])
        self.assertTrue(d["host"])

    def test_status_lines_are_captured_and_still_shown(self):
        c, _ = make_console()
        run(c, '{"op": "state"}')                    # attaches the feed
        c.status("Задача планировщика установлена")
        d = run(c, '{"op": "state"}')
        self.assertEqual([s["text"] for s in d["status"]], ["Задача планировщика установлена"])
        self.assertEqual(c.statuses, ["Задача планировщика установлена"])    # the window still gets it
        attached = c.status
        apps_web.attach(c)
        self.assertIs(c.status, attached)            # attached once

    def test_log_is_numbered_and_incremental(self):
        c, _ = make_console()
        log = ["10:00:01 TUN: Discord -> [1081]", "10:00:02 NODE_START Proxy-1 :1081"]
        d = run(c, '{"op": "log"}', log)
        self.assertEqual([x["text"] for x in d["lines"]], ["TUN: Discord -> [1081]", "NODE_START Proxy-1 :1081"])
        self.assertEqual(d["lines"][0]["ts"], "10:00:01")
        last = d["lines"][-1]["seq"]
        log.append("10:00:03 TUN: stop")
        d = run(c, json.dumps({"op": "log", "args": {"after": last}}), log)
        self.assertEqual([x["text"] for x in d["lines"]], ["TUN: stop"])
        d = run(c, json.dumps({"op": "log", "args": {"after": last + 1}}), log)
        self.assertEqual(d["lines"], [])             # nothing new: LOG is not taken twice


class WebActionsTest(unittest.TestCase):
    def test_task_install_and_remove_go_through_the_ui_queue(self):
        c, _ = make_console()
        self.assertTrue(run(c, '{"op": "task", "args": {"do": "install"}}')["started"])
        self.assertTrue(run(c, '{"op": "task", "args": {"do": "remove"}}')["started"])
        self.assertEqual(c.calls, [])                # nothing on the control thread
        for fn in c.jobs:
            fn()
        self.assertEqual(c.calls, ["install", ("remove", True)])

    def test_task_busy_and_bad_args(self):
        c, _ = make_console()
        c.task = "busy"
        d = run(c, '{"op": "task", "args": {"do": "install"}}')
        self.assertFalse(d["started"])
        d = run(c, '{"op": "task", "args": {"do": "format"}}')
        self.assertFalse(d["ok"])
        self.assertEqual(d["code"], "bad_args")

    def test_traffic_report(self):
        tun = FakeTun()
        c, app = make_console(tun)
        d = run(c, json.dumps({"op": "traffic", "args": {"sys": app["sys"]}}))
        self.assertTrue(d["ok"])
        self.assertEqual((d["tcp"], d["udp"]), (3, 2))
        self.assertEqual(d["ports"], [1081, 1082])
        self.assertEqual(tun.asked, [(1081, f"app-{app['sys']}")])     # two ports: the group of the app

    def test_traffic_without_known_proxies_or_tun(self):
        c, app = make_console(None)
        c.nodes = []
        d = run(c, json.dumps({"op": "traffic", "args": {"sys": app["sys"]}}))
        self.assertEqual(d["ports"], [])
        c.nodes = [{"sid": "Proxy-1", "port": 1081}]
        d = run(c, json.dumps({"op": "traffic", "args": {"sys": app["sys"]}}))
        self.assertEqual(d["ports"], [1081])
        self.assertEqual(d["recent"], [])

    def test_traffic_unknown_app(self):
        c, _ = make_console()
        d = run(c, '{"op": "traffic", "args": {"sys": "nope1"}}')
        self.assertEqual(d["code"], "not_found")

    def test_update_is_posted(self):
        c, _ = make_console()
        self.assertTrue(run(c, '{"op": "update"}')["started"])
        for fn in c.jobs:
            fn()
        self.assertEqual(c.calls, [("update", True)])

    def test_bad_json_and_unknown_op(self):
        c, _ = make_console()
        self.assertEqual(run(c, "{oops")["code"], "bad_args")
        self.assertEqual(run(c, "[1]")["code"], "bad_args")
        self.assertEqual(run(c, '{"op": "format_c"}')["code"], "unknown_op")


class ControlReplyTest(unittest.TestCase):
    def test_control_reply_routes_web(self):
        import apps_console
        c, _ = make_console()
        reply = apps_console.AppsConsole.control_reply(c, 'WEB {"op": "state"}')
        self.assertTrue(json.loads(reply)["ok"])
        self.assertEqual(apps_console.AppsConsole.control_reply(c, "NOPE"), "UNKNOWN")


class NetWaitTest(unittest.TestCase):
    """16.11.2026: after sleep mihomo fails "[TUN] default interface lost by monitor" until the network is back -
    no growing back-off, state net_wait (no error colour), the TUN starts at once when an interface is up."""

    def setUp(self):
        import json as _json
        import apps_watcher
        from tests.test_apps_mod import Clock, FakeHost, FakeTun, NODES, demo_data
        self.apps_watcher = apps_watcher
        self.data = demo_data()
        self.tun = FakeTun()
        self.clock = Clock()
        self.up = False
        self.w = apps_watcher.Watcher(self.tun, FakeHost(NODES), load=lambda: _json.loads(_json.dumps(self.data)),
                                      clock=self.clock, spawn=lambda fn: fn())
        self.w.net_up = lambda: self.up

    def test_net_error_is_recognised(self):
        self.assertTrue(self.apps_watcher.is_net_error("[TUN] default interface lost by monitor"))
        self.assertFalse(self.apps_watcher.is_net_error("mihomo.exe not found"))

    def test_waits_for_the_network_then_starts_at_once(self):
        self.tun.fail = "[TUN] default interface lost by monitor"
        self.assertEqual(self.w.step(), "error")
        snap = self.w.snapshot()
        self.assertTrue(snap["net_wait"])
        self.assertEqual(self.w._fails, 0)                    # no back-off growth
        for _ in range(5):                                    # still no network: no start attempts at all
            self.clock.now += 400
            self.assertEqual(self.w.step(), "net_wait")
        self.assertEqual(self.w._fails, 0)
        self.tun.fail = None
        self.up = True                                        # the network is back: start at once, no back-off
        self.assertEqual(self.w.step(), "started")
        self.assertFalse(self.w.snapshot()["net_wait"])

    def test_other_errors_keep_the_back_off(self):
        self.tun.fail = "mihomo.exe not found"
        self.assertEqual(self.w.step(), "error")
        self.assertFalse(self.w.snapshot().get("net_wait"))
        self.assertEqual(self.w.step(), "backoff")
        self.assertEqual(self.w._fails, 1)


if __name__ == "__main__":
    unittest.main()
