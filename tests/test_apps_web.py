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
        from vless2socks import app_tun

        class _Clock:
            def __init__(self):
                self.now = 1000.0

            def __call__(self):
                return self.now

        class _FakeTun:
            def __init__(self):
                self.state = "stopped"
                self.starts = []
                self.stops = 0
                self.fail = None

            def status(self):
                return SimpleNamespace(state=self.state, msg="")

            def start(self, rules):
                if self.fail:
                    raise app_tun.AppTunError(self.fail)
                self.starts.append(rules)
                self.state = "starting"

            def wait_started(self, timeout=30.0):
                self.state = "running"
                return SimpleNamespace(state=self.state, msg="")

            def stop(self, wait=8.0):
                self.stops += 1
                self.state = "stopped"

        class _FakeHost:
            def __init__(self, nodes):
                self.nodes = nodes

            def node_list(self):
                return [dict(n) for n in self.nodes]

            def node_start(self, port):
                return {"ok": True, "running": True}

        nodes = [
            {"sid": "Proxy-1", "port": 1309, "name": "Finland", "proto": "vless",
             "running": True, "transitioning": False},
        ]
        data = apps_model.empty()
        data["watcher"] = True
        inst = apps_model.add_instance(data)
        app = apps_model.add_app(data, inst["id"], "Discord.exe", "Discord")
        apps_model.set_proxies(app, "vless", ["Proxy-1"])

        self.apps_watcher = apps_watcher
        self.data = apps_model.normalize(data)
        self.tun = _FakeTun()
        self.clock = _Clock()
        self.up = False
        self.w = apps_watcher.Watcher(self.tun, _FakeHost(nodes), load=lambda: _json.loads(_json.dumps(self.data)),
                                      clock=self.clock, spawn=lambda fn: fn(), system_tun=lambda: None)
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


class AppsConsoleBootTest(unittest.TestCase):
    """Regression tests for mods/apps/apps_console.py boot safety (no undefined names like leftover `moved`)."""

    def test_apps_console_compiles_without_undefined_names(self):
        import ast
        import builtins
        import symtable

        src_path = MOD_DIR / "apps_console.py"
        src = src_path.read_text(encoding="utf-8")
        tree = ast.parse(src, str(src_path))
        compile(tree, str(src_path), "exec")

        st = symtable.symtable(src, str(src_path), "exec")
        builtin_names = set(dir(builtins)) | {
            "__file__", "__name__", "__doc__", "__package__", "__spec__", "__builtins__", "__class__",
        }
        mod_globals = {
            sym.get_name() for sym in st.get_symbols()
            if sym.is_assigned() or sym.is_imported() or sym.is_namespace() or sym.is_declared_global()
        } | builtin_names

        undef = []

        def _walk(table, prefix=""):
            cur = f"{prefix}.{table.get_name()}" if prefix else table.get_name()
            for sym in table.get_symbols():
                if sym.is_referenced() and not (
                    sym.is_local() or sym.is_free() or sym.is_imported()
                    or sym.is_assigned() or sym.is_parameter() or sym.is_namespace()
                ):
                    if sym.is_global() and sym.get_name() not in mod_globals:
                        undef.append((cur, sym.get_name()))
            for child in table.get_children():
                _walk(child, cur)

        _walk(st)
        self.assertEqual(undef, [], f"Undefined global names in apps_console.py: {undef}")

    def test_apps_console_background_init_clean(self):
        from unittest import mock
        import apps_console

        with mock.patch.dict(sys.modules, {"tkinter": None}), \
                mock.patch.object(apps_console.apps_model, "load", return_value=apps_model.empty()), \
                mock.patch.object(apps_console.AppsConsole, "_load_chains", return_value={"version": 1, "chains": []}), \
                mock.patch.object(apps_console.AppsConsole, "_start_server"), \
                mock.patch.object(apps_console.AppsConsole, "_start_workers"):
            console = apps_console.AppsConsole(background=True, host=mock.MagicMock(), watcher=FakeWatcher())

        self.assertTrue(console.background)
        self.assertFalse(console._quitting)
        self.assertFalse(console._looked_at())
        self.assertEqual(console.control_reply("PING"), "OK")
        self.assertEqual(console.control_reply("VERSION"), apps_console.CODE_STAMP)

    def test_apps_console_show_focus_and_quit_headless(self):
        from unittest import mock
        import apps_console
        from host_web import launch as web_launch

        with mock.patch.object(apps_console.apps_model, "load", return_value=apps_model.empty()), \
                mock.patch.object(apps_console.AppsConsole, "_load_chains", return_value={"version": 1, "chains": []}), \
                mock.patch.object(apps_console.AppsConsole, "_start_server"), \
                mock.patch.object(apps_console.AppsConsole, "_start_workers"):
            console = apps_console.AppsConsole(background=True, host=mock.MagicMock(), watcher=FakeWatcher())
            console._bg = lambda fn, name="": fn()

        with mock.patch.object(web_launch, "open_main_webui", return_value=(True, "ok")) as open_web:
            self.assertEqual(console.control_reply("SHOW"), "OK")
            self.assertEqual(console.control_reply("SHOW_TK"), "OK")
            self.assertEqual(console.control_reply("FOCUS app1"), "OK")
            console.run_jobs()

        self.assertEqual(
            [c.args for c in open_web.call_args_list],
            [(None, "mods/apps"), (None, "mods/apps"), (None, "mods/apps/app1")],
        )

        console.watcher.stop = mock.MagicMock()
        self.assertEqual(console.control_reply("QUIT"), "OK")
        self.assertTrue(console._quitting)
        self.assertEqual(console.control_reply("PING"), "QUITTING")
        console.run_jobs()
        console.watcher.stop.assert_called_once()
        self.assertTrue(console._stop_event.is_set())


class SystemTunDelegationTest(unittest.TestCase):
    """When v2s-system is active, apps Watcher stops v2s-apps and delegates rules to v2s-system."""

    def test_watcher_delegates_to_system_tun_and_falls_back(self):
        import apps_watcher

        data = apps_model.empty()
        data["watcher"] = True
        inst = apps_model.add_instance(data, "Приложение1")
        app = apps_model.add_app(data, inst["id"], "ktalk.exe")
        apps_model.set_proxies(app, "wireguard", ["Proxy-7"])

        class _FakeTun:
            def __init__(self):
                self.state = "running"
                self.started = []
                self.stopped = 0

            def status(self):
                return SimpleNamespace(state=self.state, msg="")

            def start(self, rules):
                self.started.append(rules)
                self.state = "running"

            def stop(self):
                self.stopped += 1
                self.state = "stopped"

            def wait_started(self, timeout=30.0):
                return self.status()

        class _FakeHost:
            def __init__(self):
                self.refreshes = 0
                self.starts = []

            def node_list(self):
                return [{"sid": "Proxy-7", "port": 1030, "running": False, "transitioning": False}]

            def node_start(self, port):
                self.starts.append(port)

            def refresh(self):
                self.refreshes += 1

        sys_state = [{"state": "running", "tun": "v2s-system"}]
        tun, host = _FakeTun(), _FakeHost()
        w = apps_watcher.Watcher(
            tun, host,
            load=lambda: data,
            chains=lambda: {"chains": []},
            spawn=lambda fn: fn(),
            system_tun=lambda: sys_state[0],
        )

        # 1. System TUN active: stops leftover v2s-apps, still starts needed proxy, notifies host once
        self.assertEqual(w.step(), "delegated")
        self.assertEqual(tun.stopped, 1)
        self.assertEqual(tun.started, [])
        self.assertEqual(host.starts, [1030])
        self.assertEqual(host.refreshes, 1)
        snap = w.snapshot()
        self.assertTrue(snap["delegated"])
        self.assertEqual(snap["tun"], "running")
        self.assertIn("v2s-system", snap["msg"])

        # Same rules again -> no extra refresh
        self.assertEqual(w.step(), "delegated")
        self.assertEqual(host.refreshes, 1)

        # 2. Watcher turned off -> notifies host so v2s-system drops app_rules
        data["watcher"] = False
        self.assertEqual(w.step(), "off")
        self.assertEqual(host.refreshes, 2)
        self.assertFalse(w.snapshot()["delegated"])

        # 3. Watcher back on, System TUN turned off -> falls back to starting v2s-apps
        data["watcher"] = True
        sys_state[0] = None
        self.assertEqual(w.step(), "started")
        self.assertEqual(len(tun.started), 1)
        self.assertFalse(w.snapshot()["delegated"])

    def test_web_traffic_reads_system_tun_when_delegated(self):
        from unittest import mock
        from vless2socks import system_tun

        app_tun_fake = FakeTun()
        sys_tun_fake = FakeTun()
        c, app = make_console(app_tun_fake)
        c.watcher.snapshot = lambda: {
            "result": "delegated", "watcher": True, "tun": "running", "msg": "через системный TUN (v2s-system)",
            "error": "", "apps": ["Discord"], "host": True, "nodes": [], "retry_in": 0, "delegated": True,
        }
        with mock.patch.object(system_tun, "manager", return_value=sys_tun_fake):
            d = run(c, json.dumps({"op": "traffic", "args": {"sys": app["sys"]}}))
        self.assertTrue(d["ok"])
        self.assertEqual((d["tcp"], d["udp"]), (3, 2))
        self.assertEqual(app_tun_fake.asked, [])
        self.assertEqual(sys_tun_fake.asked, [(1081, f"app-{app['sys']}")])


if __name__ == "__main__":
    unittest.main()
