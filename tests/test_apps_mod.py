"""Mod "apps" (mods/apps): the Watcher with fakes, the control protocol, the picker's pure logic and the window
built withdrawn with demo data. No real TUN, UAC, schtasks or host: everything is faked; the mod's control port is a
free one (V2S_MOD_PORT_APPS), the data files are the temp ones of tests/__init__."""

import json
import os
import re
import socket
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

if not os.environ.get("V2S_MOD_PORT_APPS"):          # never the running app's 10197
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["V2S_MOD_PORT_APPS"] = str(_s.getsockname()[1])

MOD_DIR = Path(__file__).resolve().parent.parent / "mods" / "apps"
if str(MOD_DIR) not in sys.path:
    sys.path.insert(0, str(MOD_DIR))

import apps_model  # noqa: E402
import apps_watcher  # noqa: E402
import apps_picker  # noqa: E402
import apps_host  # noqa: E402
import apps_console  # noqa: E402
from vless2socks import app_tun  # noqa: E402


# ── fakes ──
class FakeTun:
    def __init__(self, wait_state="running"):
        self.state = "stopped"
        self.starts = []
        self.stops = 0
        self.fail = None
        self.wait_state = wait_state
        self.reports = []

    def status(self):
        return SimpleNamespace(state=self.state, msg="")

    def start(self, rules):
        if self.fail:
            raise app_tun.AppTunError(self.fail)
        self.starts.append(rules)
        self.state = "starting"

    def wait_started(self, timeout=30.0):
        self.state = self.wait_state
        return SimpleNamespace(state=self.state, msg="" if self.state == "running" else "не поднялся")

    def stop(self, wait=8.0):
        self.stops += 1
        self.state = "stopped"

    def traffic_report(self, port, last=12, name=""):
        self.reports.append((port, name))
        return app_tun.TrafficReport(tcp=3, udp=2, recent=["12:00:00 [UDP] Discord.exe -> 1.2.3.4:5"])


class FakeHost:
    def __init__(self, nodes=None):
        self.nodes = nodes
        self.started = []
        self.refreshed = 0

    def node_list(self):
        return None if self.nodes is None else [dict(n) for n in self.nodes]

    def node_start(self, port):
        self.started.append(port)
        return {"ok": True, "running": True}

    def node_show(self, port):
        return {"ok": True}

    def refresh(self):
        self.refreshed += 1
        return "OK"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def node(sid, port, name, proto="vless", running=True, groups=(), workspaces=(), **kw):
    return dict({"sid": sid, "port": port, "name": name, "running": running, "transitioning": False,
                 "proto": proto, "groups": list(groups), "workspaces": list(workspaces)}, **kw)


NODES = [node("Proxy-1", 1309, "Финляндия", groups=["g1"], workspaces=["ws1"]),
         node("Proxy-2", 1310, "Нидерланды", groups=["g2"]),
         node("Proxy-3", 1311, "WG дом", proto="wireguard", workspaces=["ws1"]),
         node("Proxy-4", 1312, "Германия", running=False, workspaces=["ws1"])]


def demo_data(watcher=True):
    d = apps_model.empty()
    d["watcher"] = watcher
    inst = apps_model.add_instance(d)
    app = apps_model.add_app(d, inst["id"], r"C:\Apps\Discord.exe", "Discord")
    apps_model.set_proxies(app, "vless", ["Proxy-1", "Proxy-2"])
    apps_model.set_proxies(app, "wireguard", ["Proxy-3"])
    app2 = apps_model.add_app(d, inst["id"], "Telegram.exe")
    apps_model.set_proxies(app2, "vless", ["Proxy-4"])
    inst2 = apps_model.add_instance(d, "Игры")
    inst2["auto"] = False
    apps_model.add_app(d, inst2["id"], "discord")           # the same exe in another app: a duplicate warning
    return apps_model.normalize(d)


# ── Watcher ──
class WatcherTest(unittest.TestCase):
    def make(self, data, nodes=NODES):
        self.data = data
        self.tun = FakeTun()
        self.host = FakeHost(nodes)
        self.clock = Clock()
        self.w = apps_watcher.Watcher(self.tun, self.host, load=lambda: json.loads(json.dumps(self.data)),
                                      clock=self.clock, spawn=lambda fn: fn())
        return self.w

    def test_watcher_off_stops_a_tun_of_its_own(self):
        w = self.make(demo_data())
        self.assertEqual(w.step(), "started")
        self.data["watcher"] = False
        self.assertEqual(w.step(), "off")
        self.assertEqual(self.tun.stops, 1)
        self.assertEqual(w.step(), "off")
        self.assertEqual(self.tun.stops, 1)                  # once

    def test_watcher_off_never_touches_a_foreign_tun(self):
        w = self.make(demo_data(watcher=False))
        self.tun.state = "running"
        self.assertEqual(w.step(), "off")
        self.assertEqual((self.tun.stops, self.tun.starts), (0, []))

    def test_rules_start_with_fallback_ports(self):
        w = self.make(demo_data())
        self.assertEqual(w.step(), "started")
        rules = self.tun.starts[0]
        self.assertTrue(all(isinstance(r, app_tun.AppRule) for r in rules))
        discord = next(r for r in rules if r.group == "discord1")
        self.assertEqual(discord.ports, [1309, 1310, 1311])        # vless subgroup, then wireguard, in order
        self.assertEqual(discord.apps, ["Discord.exe"])
        self.assertEqual(discord.target, "app-discord1")
        telegram = next(r for r in rules if r.group == "telegram1")
        self.assertEqual(telegram.ports, [1312])
        self.assertEqual(len(rules), 2)                            # instance without auto is not in the TUN
        self.assertEqual(w.snapshot()["tun"], "running")

    def test_same_signature_no_second_start(self):
        w = self.make(demo_data())
        w.step()
        self.assertEqual(w.step(), "kept")
        self.assertEqual(len(self.tun.starts), 1)
        app = apps_model.find_app(self.data, "discord1")[1]
        apps_model.move(app["subs"], 0, 1)                       # order changed -> new signature -> restart
        self.assertEqual(w.step(), "started")
        self.assertEqual(self.tun.starts[1][0].ports, [1311, 1309, 1310])

    def test_tun_down_is_brought_up_again(self):
        w = self.make(demo_data())
        w.step()
        self.tun.state = "stopped"                               # helper died / network change
        self.assertEqual(w.step(), "started")
        self.assertEqual(len(self.tun.starts), 2)

    def test_host_down_changes_nothing(self):
        w = self.make(demo_data())
        w.step()
        self.host.nodes = None
        self.assertEqual(w.step(), "host_down")
        self.assertEqual((len(self.tun.starts), self.tun.stops), (1, 0))

    def test_no_rules_stops_the_tun(self):
        w = self.make(demo_data())
        w.step()
        for inst in self.data["instances"]:
            inst["auto"] = False
        self.assertEqual(w.step(), "empty")
        self.assertEqual(self.tun.stops, 1)

    def test_stopped_proxy_started_at_most_once_a_minute(self):
        w = self.make(demo_data())
        w.step()
        self.assertEqual(self.host.started, [1312])              # Proxy-4 is stopped
        self.clock.now += 30
        w.step()
        self.assertEqual(self.host.started, [1312])
        self.clock.now += 31
        w.step()
        self.assertEqual(self.host.started, [1312, 1312])

    def test_transitioning_proxy_is_left_alone(self):
        nodes = [dict(n) for n in NODES]
        nodes[3]["transitioning"] = True
        w = self.make(demo_data(), nodes)
        w.step()
        self.assertEqual(self.host.started, [])

    def test_error_backoff(self):
        w = self.make(demo_data())
        self.tun.fail = "запрос прав администратора (UAC) отклонён"
        self.assertEqual(w.step(), "error")
        snap = w.snapshot()
        self.assertIn("UAC", snap["error"])
        self.assertEqual(snap["retry_in"], 30)
        self.clock.now += 10
        self.assertEqual(w.step(), "backoff")
        self.clock.now += 21
        self.assertEqual(w.step(), "error")                      # tried again after 30 s, failed again
        self.assertEqual(w.snapshot()["retry_in"], 60)
        self.tun.fail = None
        self.clock.now += 61
        self.assertEqual(w.step(), "started")
        self.assertEqual(w.snapshot()["error"], "")

    def test_tun_that_does_not_come_up_backs_off(self):
        w = self.make(demo_data())
        self.tun.wait_state = "stopped"
        self.assertEqual(w.step(), "started")
        self.assertTrue(w.snapshot()["error"])
        self.assertEqual(w.step(), "backoff")
        self.assertEqual(len(self.tun.starts), 1)

    def test_set_tun_stops_the_old_one(self):
        w = self.make(demo_data())
        w.step()
        new = FakeTun()
        w.set_tun(new)
        self.assertEqual(self.tun.stops, 1)
        self.assertEqual(w.step(), "started")
        self.assertEqual(len(new.starts), 1)

    def test_make_tun_by_task_state(self):
        self.assertTrue(apps_watcher.make_tun(lambda: "ok").use_task)
        self.assertTrue(apps_watcher.make_tun(lambda: "mihomo_old").use_task)    # the old copy works on, no UAC
        self.assertFalse(apps_watcher.make_tun(lambda: "missing").use_task)
        self.assertFalse(apps_watcher.make_tun(lambda: "outdated").use_task)

    def test_pause_stops_its_tun_and_starts_nothing_until_resume(self):
        w = self.make(demo_data())
        w.step()
        self.assertTrue(w.pause())
        self.assertEqual(self.tun.stops, 1)
        self.host.started.clear()
        self.clock.now += 100                                    # past the gap of NODE_START
        self.assertEqual(w.step(), "paused")
        self.assertEqual(w.step(), "paused")
        self.assertEqual((len(self.tun.starts), self.host.started), (1, []))
        self.assertEqual(w.snapshot()["result"], "paused")
        w.resume()
        self.assertEqual(w.step(), "started")
        self.assertEqual(len(self.tun.starts), 2)

    def test_resume_skips_the_back_off(self):
        w = self.make(demo_data())
        self.tun.fail = "нет"
        self.assertEqual(w.step(), "error")
        self.tun.fail = None
        w.pause()
        w.resume()
        self.assertEqual(w.step(), "started")

    def test_pause_leaves_a_foreign_tun_and_says_so(self):
        w = self.make(demo_data(watcher=False))
        self.tun.state = "running"
        self.assertFalse(w.pause())
        self.assertEqual(self.tun.stops, 0)

    def test_pause_waits_for_stopped(self):
        w = self.make(demo_data())
        w.step()
        slow = self.tun
        slow.stop = lambda wait=8.0: setattr(slow, "state", "running")   # the helper needs a moment
        naps = []

        def nap(seconds):
            naps.append(seconds)
            if len(naps) == 3:
                slow.state = "stopped"
        w.sleep = nap
        self.assertTrue(w.pause())
        self.assertEqual(len(naps), 3)

    def test_pause_gives_up_and_the_tun_stays_its_own(self):
        w = self.make(demo_data())
        w.step()
        self.tun.stop = lambda wait=8.0: None
        w.sleep = lambda s: None
        self.assertFalse(w.pause(wait=0.02))
        self.assertTrue(w._owned)

    def test_pause_lets_a_start_in_progress_finish_before_the_stop(self):
        w = self.make(demo_data())
        w.step()
        w._waiting = True                                        # wait_started is running in its thread
        seen = []

        def nap(seconds):
            seen.append(self.tun.stops)
            w._waiting = False
        w.sleep = nap
        self.assertTrue(w.pause())
        self.assertEqual((seen, self.tun.stops), ([0], 1))

    def test_pause_before_the_manager_is_chosen(self):
        w = apps_watcher.Watcher(None, FakeHost(NODES), load=demo_data, clock=Clock(), spawn=lambda fn: fn())
        self.assertTrue(w.pause())
        self.assertEqual(w.step(), "paused")
        w.resume()

    def test_only_tun_start_of_the_mod_is_in_the_watcher(self):
        """The one TUN start of the mod: `self.tun.start(` in apps_watcher.py, after the data["watcher"] check."""
        hits = {}
        for f in MOD_DIR.glob("*.py"):
            text = f.read_text(encoding="utf-8")
            n = text.count("tun.start(")
            if n:
                hits[f.name] = n
        self.assertEqual(hits, {"apps_watcher.py": 1})
        src = (MOD_DIR / "apps_watcher.py").read_text(encoding="utf-8")
        self.assertLess(src.index('if not data.get("watcher")'), src.index("self.tun.start("))


# ── host client ──
class EgressTun(FakeTun):
    """FakeTun with the egress check of AppTunManager: `problem` - what egress_problem() says, `unsafe` - start()
    refuses like choose_egress (a VPN client is up without its tunnel)."""

    def __init__(self):
        super().__init__()
        self.problem = ""
        self.unsafe = False

    def egress_problem(self):
        return self.problem

    def start(self, rules):
        if self.unsafe:
            self.state = "stopped"                               # the old TUN is already down: never kept on Wi-Fi
            raise app_tun.EgressUnsafe("Happ запущен, а его TUN не поднят")
        super().start(rules)


class WatcherEgressTest(unittest.TestCase):
    """Watcher step 6: the app-TUN never goes out through Wi-Fi while a VPN client runs (LeakGuard SPEC §11 item 10)."""

    def setUp(self):
        self.data = demo_data()
        self.tun = EgressTun()
        self.clock = Clock()
        self.logs = []
        self.w = apps_watcher.Watcher(self.tun, FakeHost(NODES), load=lambda: json.loads(json.dumps(self.data)),
                                      clock=self.clock, spawn=lambda fn: fn(), log=self.logs.append)

    def test_vpn_tunnel_appeared_restarts_the_tun(self):
        self.assertEqual(self.w.step(), "started")
        self.assertEqual(self.w.step(), "kept")
        self.tun.problem = "поднят TUN Happ - выход TUN Wi-Fi -> happ-xray"
        self.assertEqual(self.w.step(), "started")
        self.assertEqual(len(self.tun.starts), 2)
        self.assertTrue(any("happ-xray" in m and "restart" in m for m in self.logs))
        self.tun.problem = ""
        self.assertEqual(self.w.step(), "kept")

    def test_restart_ignores_the_back_off(self):
        self.w.step()
        self.w._retry_at = self.clock.now + 300
        self.tun.problem = "x"
        self.assertEqual(self.w.step(), "started")

    def test_refused_start_waits_and_retries_when_the_tunnel_is_up(self):
        self.tun.unsafe = True
        with mock.patch.object(app_tun, "vpn_tunnel", return_value=""):
            self.assertEqual(self.w.step(), "error")
            self.assertIn("Happ", self.w.snapshot()["error"])
            self.assertEqual(self.w.step(), "backoff")
        self.tun.unsafe = False
        with mock.patch.object(app_tun, "vpn_tunnel", return_value="happ-xray"):
            self.assertEqual(self.w.step(), "started")          # at once, not after the back-off
        self.assertFalse(self.w._egress_wait)

    def test_physical_egress_with_client_running_is_not_kept(self):
        self.w.step()
        self.tun.problem = "Happ запущен, а выход TUN - Wi-Fi (физический адаптер)"
        self.tun.unsafe = True
        self.assertEqual(self.w.step(), "error")
        self.assertEqual(self.tun.state, "stopped")

    def test_starting_tun_is_not_checked(self):
        self.w.step()
        self.tun.state = "starting"
        self.tun.problem = "x"
        self.assertEqual(self.w.step(), "kept")


class HostApiTest(unittest.TestCase):
    def test_node_list_and_down(self):
        sent = []

        def send(line, timeout):
            sent.append(line)
            return json.dumps({"ok": True, "nodes": [{"sid": "Proxy-1", "port": 1309}]}) if line == "NODE_LIST" else "UNKNOWN"
        h = apps_host.HostAPI(send=send)
        self.assertEqual(h.node_list(), [{"sid": "Proxy-1", "port": 1309}])
        self.assertIsNone(h.node_start(1309))                     # an older host
        self.assertEqual(sent[-1], "NODE_START 1309")
        self.assertIsNone(apps_host.HostAPI(send=lambda l, t: None).node_list())


# ── picker logic ──
class PickerLogicTest(unittest.TestCase):
    def sids(self, nodes):
        return [n["sid"] for n in nodes]

    def test_type_only(self):
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless")), ["Proxy-1", "Proxy-2", "Proxy-4"])
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "wireguard")), ["Proxy-3"])
        self.assertEqual(apps_picker.filter_nodes(NODES, "openvpn"), [])

    def test_selected_first_in_their_order(self):
        got = apps_picker.filter_nodes(NODES, "vless", selected=["Proxy-4", "Proxy-1"])
        self.assertEqual(self.sids(got), ["Proxy-4", "Proxy-1", "Proxy-2"])

    def test_workspace_and_group(self):
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", workspace="ws1")), ["Proxy-1", "Proxy-4"])
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", group="g2")), ["Proxy-2"])
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", workspace="ws1", group="g2")), [])
        # a chosen proxy stays visible whatever the filter says
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", group="g2", selected=["Proxy-1"])),
                         ["Proxy-1", "Proxy-2"])

    def test_search(self):
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", query="нидер")), ["Proxy-2"])
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", query="1312")), ["Proxy-4"])
        self.assertEqual(self.sids(apps_picker.filter_nodes(NODES, "vless", query="proxy-1")), ["Proxy-1"])

    def test_suggest(self):
        nodes = NODES + [node("Proxy-5", 1313, "Германия 2"), node("Proxy-6", 1314, "Новая Германия")]
        self.assertEqual(apps_picker.suggest(nodes, "гер", "vless"), ["Германия", "Германия 2", "Новая Германия"])
        self.assertEqual(apps_picker.suggest(nodes, "", "vless"), [])
        self.assertEqual(apps_picker.suggest(nodes, "wg", "vless"), [])        # other type
        self.assertEqual(apps_picker.suggest(nodes, "wg", "wireguard"), ["WG дом"])
        self.assertEqual(len(apps_picker.suggest(nodes, "a", "", limit=2)), 0)
        self.assertEqual(len(apps_picker.suggest(nodes, "proxy", "", limit=2)), 2)

    def test_old_host_without_types(self):
        old = [{"sid": "Proxy-1", "port": 1309, "name": "A"}, {"sid": "Proxy-3", "port": 1311, "name": "B"}]
        self.assertTrue(apps_picker.legacy_nodes(old))
        self.assertFalse(apps_picker.legacy_nodes(NODES))
        self.assertEqual(self.sids(apps_picker.filter_nodes(old, "vless", workspace="ws1", group="g1")),
                         ["Proxy-1", "Proxy-3"])

    def test_dropped(self):
        self.assertEqual(apps_picker.dropped(["a", "b", "c"], "c", "a"), ["c", "a", "b"])
        self.assertEqual(apps_picker.dropped(["a", "b", "c"], "a", None), ["b", "c", "a"])
        self.assertEqual(apps_picker.dropped(["a", "b"], "x", "a"), ["a", "b"])

    def test_moved(self):
        self.assertEqual(apps_picker.moved(["a", "b", "c"], "c", -1), ["a", "c", "b"])
        self.assertEqual(apps_picker.moved(["a", "b"], "a", -1), ["a", "b"])


def labels(frame) -> list:
    """Texts of the labels in a chip (its globe is a canvas)."""
    return [c.cget("text") for c in frame.winfo_children() if c.winfo_class() == "Label"]


def inline(fn):
    fn()


def fire(widget, sequence: str) -> None:
    """Run the Tk binding of `widget` for `sequence` as a click would (the root is never shown)."""
    import re
    script = widget.bind(sequence)
    assert script, f"no binding {sequence} on {widget}"
    widget.tk.eval(re.sub(r"%.", "0", script))


class AfterJobs:
    """root.after of the console patched: the callbacks are run by the test (as the Tk thread would)."""

    def __init__(self, test, root):
        self.jobs = []
        p = mock.patch.object(root, "after", side_effect=lambda ms, fn=None: self.jobs.append((ms, fn)))
        p.start()
        test.addCleanup(p.stop)

    def run(self, ms=None):
        for k, (delay, fn) in enumerate(self.jobs):
            if ms is None or delay == ms:
                del self.jobs[k]
                fn()
                return
        raise AssertionError(f"no job {ms}")


def _tk_patches(test):
    for p in (mock.patch.object(apps_console.AppsConsole, "_start_server"),
              mock.patch.object(apps_console.AppsConsole, "_start_tray"),
              mock.patch.object(apps_console.AppsConsole, "_start_workers"),
              mock.patch.object(apps_console, "icon_path", return_value=None),
              mock.patch.object(apps_console, "_set_app_id"),
              mock.patch.object(apps_console, "_set_dpi_aware"),
              mock.patch.object(app_tun, "task_state", return_value="missing"),
              mock.patch.object(app_tun, "install_task", side_effect=AssertionError("no UAC in tests")),
              mock.patch.object(app_tun, "uninstall_task", side_effect=AssertionError("no UAC in tests"))):
        p.start()
        test.addCleanup(p.stop)


# ── the window, withdrawn ──
class ConsoleTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_data(watcher=False))
        self.host = FakeHost(NODES)
        self.tun = FakeTun()
        self.watcher = apps_watcher.Watcher(self.tun, self.host, spawn=lambda fn: fn())
        self.app = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = NODES
        self.app.render()

    def test_built_withdrawn(self):
        self.assertEqual(self.app.root.state(), "withdrawn")
        self.assertEqual(self.app.btn_watcher.cget("text"), "Watcher: выкл")
        self.assertEqual(str(self.app.btn_watcher.cget("relief")), "raised")

    def test_widgets_of_instance_app_and_subgroup(self):
        d = self.app.data
        iid = d["instances"][0]["id"]
        w = self.app.widgets
        for key in (f"inst:{iid}", f"inst_name:{iid}", f"inst_auto:{iid}", f"inst_add:{iid}", f"inst_del:{iid}",
                    "app:discord1", "app_name:discord1", "app_sys:discord1", "app_traffic:discord1",
                    "sub:discord1.vless", "sub_sys:discord1.vless", "sub_pick:discord1.vless",
                    "sub_up:discord1.vless", "sub_down:discord1.vless", "sub_rm:discord1.vless",
                    "sub:discord1.wireguard", "proxy:discord1.vless:Proxy-1", "proxy:discord1.vless:Proxy-2",
                    "add_sub:discord1", "add_instance"):
            self.assertIn(key, w, key)
        self.assertEqual(w["app_sys:discord1"].cget("text").strip(), "discord1")
        self.assertEqual(w["sub_sys:discord1.vless"].cget("text").strip(), "discord1.vless")
        names = labels(w["proxy:discord1.vless:Proxy-1"])
        self.assertIn("Финляндия", names)                     # the user's name of the proxy
        self.assertIn("app_dup:discord1", w)                   # Discord.exe also in discord2
        self.assertIn("app_dup:discord2", w)
        self.assertNotIn("app_dup:telegram1", w)

    def test_watcher_toggle_saves_wakes_and_asks_for_the_task(self):
        self.app.task = "missing"
        asked = []
        with mock.patch.object(self.app, "install_task") as install:
            self.app.toggle_watcher(ask=lambda: asked.append(1) or True)
        install.assert_called_once()
        self.assertEqual(asked, [1])
        self.assertTrue(apps_model.load()["watcher"])
        self.assertEqual(self.app.btn_watcher.cget("text"), "Watcher: вкл")
        self.assertEqual(str(self.app.btn_watcher.cget("relief")), "sunken")
        self.app.task = "ok"
        self.app.toggle_watcher(ask=lambda: self.fail("no question with the task installed"))
        self.assertFalse(apps_model.load()["watcher"])
        self.app.task = "mihomo_old"
        self.app.toggle_watcher(ask=lambda: self.fail("no question: this task works"))
        self.assertTrue(apps_model.load()["watcher"])

    def test_add_sub_type_then_choose(self):
        self.app.choose_type("telegram1", "socks5")
        self.assertIn("pending_pick:telegram1", self.app.widgets)
        calls = []

        def pick(parent, proto, nodes, current, **kw):
            calls.append((proto, list(current)))
            return ["Proxy-9"]
        self.app.open_picker("telegram1", "socks5", pick=pick)
        self.assertEqual(calls, [("socks5", [])])
        app = apps_model.find_app(apps_model.load(), "telegram1")[1]
        self.assertEqual([s["proto"] for s in app["subs"]], ["vless", "socks5"])
        self.assertEqual(app["subs"][1]["proxies"], ["Proxy-9"])
        self.assertNotIn("pending_pick:telegram1", self.app.widgets)
        self.assertIn("sub:telegram1.socks5", self.app.widgets)

    def test_picker_reorders_and_cancel_keeps(self):
        self.app.open_picker("discord1", "vless", pick=lambda *a, **k: ["Proxy-2", "Proxy-1"])
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0]["proxies"], ["Proxy-2", "Proxy-1"])
        self.app.open_picker("discord1", "vless", pick=lambda *a, **k: None)
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0]["proxies"], ["Proxy-2", "Proxy-1"])

    def test_edit_actions(self):
        iid = self.app.data["instances"][0]["id"]
        self.app.add_program(iid, r"D:\x\Steam.exe")
        self.assertIsNotNone(apps_model.find_app(apps_model.load(), "steam1")[1])
        self.app.rename_app("steam1", "  Стим  ")
        self.assertEqual(apps_model.find_app(apps_model.load(), "steam1")[1]["name"], "Стим")
        self.app.move_sub("discord1", "wireguard", -1)
        self.assertEqual([s["proto"] for s in apps_model.find_app(apps_model.load(), "discord1")[1]["subs"]],
                         ["wireguard", "vless"])
        self.app.remove_sub("discord1", "wireguard", ask=lambda: False)
        self.assertEqual(len(apps_model.find_app(apps_model.load(), "discord1")[1]["subs"]), 2)
        self.app.remove_sub("discord1", "wireguard", ask=lambda: True)
        self.assertEqual(len(apps_model.find_app(apps_model.load(), "discord1")[1]["subs"]), 1)
        self.app.set_auto(iid, False)
        self.assertFalse(apps_model.load()["instances"][0]["auto"])
        self.app.delete_app("steam1", ask=lambda: True)
        self.assertIsNone(apps_model.find_app(apps_model.load(), "steam1")[1])
        new = self.app.add_instance()
        self.assertEqual(new["name"], "Приложение3")
        self.app.rename_instance(new["id"], "Браузеры")
        self.assertEqual(apps_model.instance(apps_model.load(), new["id"])["name"], "Браузеры")
        self.app.delete_instance(new["id"], ask=lambda: True)
        self.assertEqual(len(apps_model.load()["instances"]), 2)

    def test_control_protocol(self):
        a = self.app
        self.assertEqual(a.control_reply("PING\n"), "OK")
        self.assertEqual(a.control_reply("VERSION"), apps_console.CODE_STAMP)
        self.assertEqual(a.control_reply("NOPE"), "UNKNOWN")
        with mock.patch.object(a, "show") as show:
            self.assertEqual(a.control_reply("FOCUS telegram1"), "OK")
            a.run_jobs()
        show.assert_called_once()
        self.assertEqual(a.highlight, "telegram1")
        self.assertGreater(int(str(a.widgets["app:telegram1"].cget("highlightthickness"))), 0)
        self.assertEqual(int(str(a.widgets["app:discord1"].cget("highlightthickness"))), 0)
        with mock.patch.object(a, "refresh_once") as again:
            self.assertEqual(a.control_reply('EVENT backup_restored {}'), "OK")
            self.assertEqual(a.control_reply("REFRESH"), "OK")
        self.assertEqual(again.call_count, 2)

    def test_outside_change_is_reloaded(self):
        d = apps_model.load()
        d["instances"][0]["name"] = "Снаружи"
        apps_model.save(d)
        self.app.reload(outside=True)
        self.app.run_jobs()
        self.assertEqual(self.app.data["instances"][0]["name"], "Снаружи")
        self.assertEqual(self.app.widgets[f"inst_name:{d['instances'][0]['id']}"].cget("text"), "Снаружи")

    def test_traffic_report_names_the_group(self):
        shown = []
        with mock.patch.object(apps_console.threading, "Thread") as th:
            th.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            self.app.traffic("discord1", show=lambda title, text: shown.append((title, text)))
            self.app.traffic("telegram1", show=lambda title, text: shown.append((title, text)))
        self.app.run_jobs()
        self.assertEqual(self.tun.reports, [(1309, "app-discord1"), (1312, "")])
        self.assertIn("UDP: 2", shown[0][1])

    def test_tun_lines(self):
        import settings_manager
        settings_manager.set_setting("language", "ru")
        line, color, info = apps_console.tun_lines({"tun": "running", "apps": ["Приложение1 › Discord"]}, True)
        self.assertEqual((line, color), ("TUN: работает", "green"))
        self.assertIn("Discord", info)
        line, color, info = apps_console.tun_lines({"tun": "stopped", "error": "UAC", "retry_in": 30}, True)
        self.assertEqual(color, "red")
        self.assertIn("30", info)
        self.assertIn("Watcher", apps_console.tun_lines({"tun": "stopped"}, False)[2])
        self.assertIn("установки задачи", apps_console.tun_lines({"tun": "stopped", "result": "paused"}, True)[2])

    def test_task_state_is_rechecked_and_the_tun_manager_stays(self):
        from vless2socks import app_tun
        self.app.task = "ok"
        with mock.patch.object(app_tun, "task_state", return_value="outdated"), \
                mock.patch.object(self.app.watcher, "set_tun") as set_tun:
            self.app._recheck_task()
        self.assertEqual(self.app.task, "outdated")
        set_tun.assert_not_called()
        self.app.task = "ok"                                     # a new mihomo came with an update of the program
        with mock.patch.object(app_tun, "task_state", return_value="mihomo_old"), \
                mock.patch.object(self.app.watcher, "set_tun") as set_tun:
            self.app._recheck_task()
        self.assertEqual(self.app.task, "mihomo_old")
        set_tun.assert_not_called()
        self.app.task = "busy"                                   # installing: its own check comes after
        with mock.patch.object(app_tun, "task_state", return_value="ok") as state:
            self.app._recheck_task()
        state.assert_not_called()
        self.assertEqual(self.app.task, "busy")

    def test_rights_buttons_follow_the_task_state(self):
        a = self.app
        for state, shown in (("missing", {a.btn_task_install}), ("ok", {a.btn_task_reinstall, a.btn_task_remove}),
                             ("outdated", {a.btn_task_reinstall, a.btn_task_remove}),
                             ("mihomo_old", {a.btn_task_reinstall, a.btn_task_remove}), ("unknown", set())):
            a.task = state
            a.update_header()
            visible = {b for b in (a.btn_task_install, a.btn_task_reinstall, a.btn_task_remove) if b.winfo_manager()}
            self.assertEqual(visible, shown, state)

    def test_old_mihomo_is_a_hint_with_a_highlighted_button(self):
        a = self.app
        a.task = "mihomo_old"
        a.update_header()
        self.assertIn("Переустановить", a.lbl_task.cget("text"))
        self.assertEqual(a.btn_task_reinstall.cget("fg"), apps_console.C["peach"])
        a.task = "ok"
        a.update_header()
        self.assertEqual(a.btn_task_reinstall.cget("fg"), apps_console.C["subtext"])
        from apps_texts import TEXTS
        for lang in TEXTS:
            for key in ("task_mihomo_old", "task_tun_up", "tun_paused", "sub_grip_tip"):
                self.assertTrue(TEXTS[lang].get(key), (lang, key))

    # ── installing the task while the TUN is up: only fakes, no UAC ──
    def job(self, work, removing=False, state="ok"):
        """_task_job inline; the order of what the Watcher was told goes to `calls`."""
        calls = []
        w = self.app.watcher
        real = {name: getattr(w, name) for name in ("pause", "resume", "set_tun")}

        def spy(name):
            def call(*a, **k):
                calls.append(name)
                return real[name](*a, **k)
            return call

        def job():
            calls.append("work")
            work()
        with mock.patch.object(apps_console.threading, "Thread") as th, \
                mock.patch.object(w, "pause", spy("pause")), mock.patch.object(w, "resume", spy("resume")), \
                mock.patch.object(w, "set_tun", spy("set_tun")), \
                mock.patch.object(app_tun, "task_state", return_value=state):
            th.side_effect = lambda target, **kw: SimpleNamespace(start=target)
            self.app._task_job(job, removing=removing)
        self.app.run_jobs()
        return calls

    def bring_up(self):
        d = apps_model.load()
        d["watcher"] = True
        apps_model.save(d)
        self.assertEqual(self.app.watcher.step(), "started")

    def test_install_stops_the_tun_and_brings_it_back(self):
        self.bring_up()
        during = []
        calls = self.job(lambda: during.append((self.tun.state, self.app.watcher.step())))
        self.assertEqual(calls, ["pause", "work", "set_tun", "resume"])
        self.assertEqual(during, [("stopped", "paused")])
        self.assertEqual(self.tun.stops, 1)
        self.assertEqual(self.app.task, "ok")
        self.assertTrue(self.app.watcher.tun.use_task)           # the new manager, ready before the first step
        self.assertIsNot(self.app.watcher.tun, self.tun)
        self.assertEqual(self.app.lbl_status.cget("text"), "Задача планировщика установлена")

    def test_refused_uac_resumes_too(self):
        self.bring_up()

        def refused():
            raise app_tun.AppTunError("запрос прав администратора (UAC) отклонён")
        calls = self.job(refused, state="mihomo_old")
        self.assertEqual(calls, ["pause", "work", "set_tun", "resume"])
        self.assertIn("отклонён", self.app.lbl_status.cget("text"))
        self.assertEqual(self.app.task, "mihomo_old")
        self.assertTrue(self.app.watcher.tun.use_task)           # the task still works
        self.assertFalse(self.app.watcher._paused)

    def test_tun_that_stays_up_means_no_uac_at_all(self):
        with mock.patch.object(self.app.watcher, "_tun_state", return_value=("running", "")):
            calls = self.job(lambda: self.fail("no UAC for a setup that cannot work"), state="ok")
        self.assertEqual(calls, ["pause", "set_tun", "resume"])
        self.assertIn("не выключился", self.app.lbl_status.cget("text"))
        self.assertFalse(self.app.watcher._paused)

    def test_a_broken_manager_choice_still_resumes(self):
        with mock.patch.object(apps_watcher, "make_tun", side_effect=RuntimeError("x")):
            calls = self.job(lambda: None)
        self.assertEqual(calls, ["pause", "work", "resume"])
        self.assertFalse(self.app.watcher._paused)

    # ── order of the subgroups: drag by ≡ ──
    def rows_at(self, **tops):
        for proto, top in tops.items():
            self.app.widgets[f"sub:discord1.{proto}"] = SimpleNamespace(winfo_rooty=lambda y=top: y,
                                                                        winfo_height=lambda: 20)

    def protos(self):
        return [s["proto"] for s in apps_model.find_app(apps_model.load(), "discord1")[1]["subs"]]

    def test_grip_on_every_subgroup(self):
        grip = self.app.widgets["sub_grip:discord1.vless"]
        self.assertEqual(grip.cget("text"), "≡")
        self.assertEqual(str(grip.cget("cursor")), "sb_v_double_arrow")
        self.assertTrue(grip.bind("<ButtonRelease-1>"))
        self.assertIn("sub_grip:discord1.wireguard", self.app.widgets)
        self.assertIn("sub_grip:telegram1.vless", self.app.widgets)

    def test_grip_release_saves_the_order_of_the_fallback(self):
        ports = lambda: next(r for r in apps_model.rules(apps_model.load(), NODES) if r.group == "discord1").ports
        self.assertEqual(ports(), [1309, 1310, 1311])
        self.rows_at(vless=100, wireguard=130)
        self.app.grip_release("discord1", "wireguard", 90)       # above the first row
        self.assertEqual(self.protos(), ["wireguard", "vless"])
        self.assertEqual(ports(), [1311, 1309, 1310])
        self.assertEqual([s["proto"] for s in self.app.data["instances"][0]["apps"][0]["subs"]], ["wireguard", "vless"])
        self.assertIn("sub:discord1.vless", self.app.widgets)
        self.rows_at(wireguard=100, vless=130)
        self.app.grip_release("discord1", "wireguard", 200)      # below the last row
        self.assertEqual(self.protos(), ["vless", "wireguard"])

    def test_grip_release_among_three(self):
        d = apps_model.load()
        apps_model.set_proxies(apps_model.find_app(d, "discord1")[1], "socks5", ["Proxy-9"])
        apps_model.save(d)
        self.app.reload()
        self.app.run_jobs()
        self.rows_at(vless=100, wireguard=130, socks5=160)
        self.app.grip_release("discord1", "socks5", 135)         # upper half of the second row
        self.assertEqual(self.protos(), ["vless", "socks5", "wireguard"])

    def test_grip_let_go_in_place_changes_nothing(self):
        self.rows_at(vless=100, wireguard=130)
        with mock.patch.object(self.app, "commit") as commit:
            self.app.grip_release("discord1", "vless", 105)
            self.app.grip_release("discord1", "wireguard", 145)
            self.app.grip_release("nobody1", "vless", 105)
        commit.assert_not_called()

    def test_picker_dialog_built_not_shown(self):
        p = apps_picker.ProxyPicker(self.app.root, "vless", NODES, ["Proxy-2"], colors=apps_console.C,
                                    workspaces=[{"id": "ws1", "name": "WorkSpace1"}],
                                    groups=[{"id": "g1", "name": "Работа"}])
        self.addCleanup(p.win.destroy)
        self.assertEqual(p.win.state(), "withdrawn")
        self.assertEqual(list(p.rows), ["Proxy-2", "Proxy-1", "Proxy-4"])
        checks = {sid: next(c for c in row.winfo_children() if hasattr(c, "var")).var.get()
                  for sid, row in p.rows.items()}
        self.assertEqual(checks, {"Proxy-2": True, "Proxy-1": False, "Proxy-4": False})
        p.set_workspace("ws1")
        self.assertEqual(list(p.rows), ["Proxy-2", "Proxy-1", "Proxy-4"])
        p.set_group("g1")
        self.assertEqual(list(p.rows), ["Proxy-2", "Proxy-1"])
        p.toggle("Proxy-1")
        p.move("Proxy-1", -1)
        self.assertEqual(p.selected, ["Proxy-1", "Proxy-2"])
        self.assertEqual(set(p.grips), {"Proxy-1", "Proxy-2"})   # the grip: only on chosen rows
        at = {"Proxy-1": 100, "Proxy-2": 130}
        p.rows = {sid: SimpleNamespace(winfo_rooty=lambda y=y: y, winfo_height=lambda: 20) for sid, y in at.items()}
        p.grip_release("Proxy-1", 200)                           # below the last row
        self.assertEqual(p.selected, ["Proxy-2", "Proxy-1"])
        p.rows = {sid: SimpleNamespace(winfo_rooty=lambda y=y: y, winfo_height=lambda: 20)
                  for sid, y in {"Proxy-2": 100, "Proxy-1": 130}.items()}
        p.grip_release("Proxy-1", 90)                            # above the first row
        self.assertEqual(p.selected, ["Proxy-1", "Proxy-2"])
        p.search_var.set("фин")
        self.assertEqual(p.sugg_items, ["Финляндия"])
        p.ok()
        self.assertEqual(p.result, ["Proxy-1", "Proxy-2"])


# ── chains: the mini editor of an application's chain (MODS_CONTRACT "Mod apps: a chain inside an application") ──
import chains_model  # noqa: E402
import chain_strip  # noqa: E402


def _inline_threads(test):
    """apps_console._bg runs its work at once (no thread): the notify / open_mod calls can be checked."""
    p = mock.patch.object(apps_console.threading, "Thread",
                          side_effect=lambda target, **kw: SimpleNamespace(start=target))
    p.start()
    test.addCleanup(p.stop)


class ProxyGlobeTest(unittest.TestCase):
    """The globes of the proxies in the subgroups (were the dots ●): a click - generate_204 through the local port."""

    def setUp(self):
        _tk_patches(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        apps_model.save(demo_data(watcher=False))
        self.host = FakeHost(NODES)
        self.watcher = apps_watcher.Watcher(FakeTun(), self.host, spawn=lambda fn: fn())
        self.app = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = NODES
        self.app.render()
        self.probed = []
        self.alive = {1309}
        self.app.probe = lambda port: (self.probed.append(port), port in self.alive)[1]

    def test_globe_instead_of_the_dot(self):
        import globe_check
        g = self.app.widgets["proxy_globe:discord1.vless:Proxy-1"]
        self.assertIsInstance(g, globe_check.GlobeCanvas)
        self.assertEqual(g.cget("fg"), apps_console.C["green"])            # its node runs
        with mock.patch.object(self.app, "run_globe") as run:
            fire(g.widget, "<Button-1>")
        self.assertEqual(run.call_args[0][0], ("proxy", "Proxy-1"))
        run.call_args[0][1]()                                             # the check it was given
        self.assertEqual(self.probed, [1309])

    def test_click_ok_and_fail(self):
        a = self.app
        jobs = AfterJobs(self, a.root)
        g1 = a.widgets["proxy_globe:discord1.vless:Proxy-1"]
        self.assertTrue(a.run_globe(("proxy", "Proxy-1"), lambda: a.probe_node("Proxy-1"), thread=lambda fn: None))
        self.assertTrue(g1.spinner.running)
        self.assertFalse(a.run_globe(("proxy", "Proxy-1"), lambda: True, thread=inline))   # runs already
        import globe_check
        globe_check._running.discard(("apps", "proxy", "Proxy-1"))
        a.checks.clear()
        a.run_globe(("proxy", "Proxy-1"), lambda: a.probe_node("Proxy-1"), thread=inline)
        jobs.run(0)
        self.assertEqual(g1.cget("fg"), apps_console.C["green"])
        self.assertFalse(g1.spinner.running)
        g2 = a.widgets["proxy_globe:discord1.vless:Proxy-2"]
        a.run_globe(("proxy", "Proxy-2"), lambda: a.probe_node("Proxy-2"), thread=inline)
        jobs.run(0)
        self.assertEqual(self.probed[-1], 1310)
        self.assertEqual(g2.cget("fg"), apps_console.C["red"])
        a.render()                                                        # red survives a redraw
        g2 = a.widgets["proxy_globe:discord1.vless:Proxy-2"]
        self.assertEqual(g2.cget("fg"), apps_console.C["red"])
        jobs.run(globe_check.FAIL_MS)                                     # then gray / green again
        self.assertEqual(g2.cget("fg"), apps_console.C["green"])
        self.assertFalse(a.probe_node("Proxy-99"))                        # unknown proxy: failed, no probe

    def test_running_change_updates_in_place(self):
        a = self.app
        a._nodes_shape = apps_console.nodes_shape(NODES)
        a._nodes_key = apps_console.nodes_key(NODES)
        card = a.widgets["proxy:discord1.vless:Proxy-1"]
        self.host.nodes = [dict(n, running=False) if n["sid"] == "Proxy-1" else n for n in NODES]
        a.fetch_nodes()
        a.run_jobs()
        self.assertIs(a.widgets["proxy:discord1.vless:Proxy-1"], card)    # not redrawn
        self.assertEqual(a.widgets["proxy_globe:discord1.vless:Proxy-1"].cget("fg"), apps_console.C["muted"])
        # a node restarting (NODE_RESTART of a chain exit node: transitioning) or getting a chain bridge - in place
        self.host.nodes = [dict(n, running=False, transitioning=True) if n["sid"] == "Proxy-1" else
                           dict(n, chain_bridge={"chain": "chain-1", "port": 2000, "name": "x"})
                           if n["sid"] == "Proxy-2" else n for n in NODES]
        a.fetch_nodes()
        a.run_jobs()
        self.assertIs(a.widgets["proxy:discord1.vless:Proxy-1"], card)
        self.host.nodes = [n for n in NODES if n["sid"] != "Proxy-2"]     # a proxy gone: redrawn
        a.fetch_nodes()
        a.run_jobs()
        self.assertIsNot(a.widgets["proxy:discord1.vless:Proxy-1"], card)
        self.assertEqual(a.widgets["proxy_globe:discord1.vless:Proxy-2"].cget("fg"), apps_console.C["red"])


class FakeHopPick:
    """apps_picker.pick_hop stand-in: records the calls, answers from a list (None = cancel)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, parent, nodes, problem, current, **kw):
        self.calls.append(dict(kw, problem=problem, current=current))
        return self.answers.pop(0) if self.answers else None


class ChainEditorTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        _inline_threads(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chains_model.save(chains_model.empty())
        apps_model.save(demo_data(watcher=False))
        self.addCleanup(mock.patch.stopall)
        self.notify = mock.patch.object(chains_model, "notify").start()
        self.state = {}
        mock.patch.object(chains_model, "load_state", side_effect=lambda: dict(self.state)).start()
        self.host = FakeHost(NODES)
        self.watcher = apps_watcher.Watcher(FakeTun(), self.host, spawn=lambda fn: fn())
        self.app = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = NODES
        self.app.port_free = lambda port: True          # no real bind of 1900-1999 in tests
        self.app.render()

    def make_chain(self, exit_sid="Proxy-3"):
        pick = FakeHopPick({"kind": "proxy", "ref": exit_sid})
        self.app.toggle_chain("discord1")
        return self.app.chain_add("discord1", "right", pick=pick), pick

    def test_button_on_every_application_and_the_editor_folds(self):
        w = self.app.widgets
        for sys_name in ("discord1", "telegram1", "discord2"):
            self.assertIn(f"app_chain:{sys_name}", w)
            self.assertEqual(w[f"app_chain:{sys_name}"].cget("text"), "⛓ Цепочка")
        self.assertNotIn("chain_editor:discord1", w)
        self.app.toggle_chain("discord1")
        w = self.app.widgets
        self.assertIn("chain_editor:discord1", w)
        strip = w["chain_strip:discord1"]
        self.assertIsInstance(strip, chain_strip.ChainStrip)
        self.assertTrue(strip.compact)
        # a draft: bridge1 = the VLESS group of the application, the exit still empty with ( + )
        self.assertEqual(strip.view.id, "")
        self.assertEqual([(h.role, h.title) for h in strip.view.hops], [("bridge1", "Discord · VLESS")])
        self.assertIn("plus_right", strip.widgets)
        self.assertIn("chain_hint:discord1", w)
        self.assertIn("chain_adv:discord1", w)
        self.app.toggle_chain("discord1")
        self.assertNotIn("chain_editor:discord1", self.app.widgets)

    def test_no_vless_subgroup_draft_is_empty(self):
        self.app.toggle_chain("discord2")
        strip = self.app.widgets["chain_strip:discord2"]
        self.assertEqual(strip.view.hops, [])
        self.assertIn("слева", self.app.widgets["chain_hint:discord2"].cget("text"))

    def test_exit_creates_the_chain_first_in_the_fallback_and_saves_both(self):
        chain, pick = self.make_chain()
        self.assertEqual(chain["id"], "chain-1")
        call = pick.calls[0]
        self.assertEqual(call["protos"], chains_model.CHAIN_PROTOS)          # the exit: CHAIN_PROTOS first
        self.assertEqual(call["groups_items"], [])                           # groups only for hop 1
        # what cannot be the exit is grayed with the reason
        self.assertIn("первым", call["problem"]({"kind": "group", "ref": "discord1.vless"}))
        self.assertEqual(call["problem"]({"kind": "proxy", "ref": "Proxy-3"}), "")
        stored = chains_model.load()["chains"]
        self.assertEqual(len(stored), 1)
        c = stored[0]
        self.assertEqual((c["id"], c["name"], c["owner"], c["port"]), ("chain-1", "discord.wireguard", "discord1", 1900))
        self.assertEqual(c["hops"], [{"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": "Proxy-3"}])
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": ["chain-1"]})
        self.assertEqual([s["proto"] for s in app["subs"]], ["chain", "vless", "wireguard"])
        self.notify.assert_called_with("apps")
        self.assertGreaterEqual(self.host.refreshed, 1)
        # the editor now shows the chain itself; the subgroup row shows its user name
        strip = self.app.widgets["chain_strip:discord1"]
        self.assertEqual((strip.view.id, strip.view.name), ("chain-1", "discord.wireguard"))
        self.assertEqual([h.role for h in strip.view.hops], ["bridge1", "выход"])
        chip = self.app.widgets["chain_item:discord1.chain:chain-1"]
        self.assertIn("discord.wireguard", labels(chip))
        self.assertIn("sub:discord1.chain", self.app.widgets)
        self.assertEqual(self.app.widgets["sub_pick:discord1.chain"].cget("text"), "Изменить…")
        # a second chain of the same app goes first in the same subgroup
        second = self.app.create_chain("discord1", [{"kind": "proxy", "ref": "Proxy-1"}])
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0]["proxies"], [second["id"], "chain-1"])
        self.assertEqual(chains_model.find(chains_model.load(), second["id"])["port"], 1901)

    def test_service_onbridge_chains_are_not_offered(self):
        """On-Bridge via chains (stage 2): the service chain of a node is changed from the Overview only."""
        data = chains_model.load()
        bridged = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES]
        service = chains_model.make_onbridge_chain(data, "Proxy-2", bridged)
        made = chains_model.new_chain(data, [chains_model.hop("proxy", "Proxy-1"), chains_model.hop("proxy", "Proxy-3")],
                                      nodes=NODES)
        chains_model.save(data)
        self.app.chains = chains_model.load()
        ids = [cid for cid, _label, _cur in self.app.chain_choices("discord2")]
        self.assertEqual(ids, [made["id"]])
        self.assertNotIn(service["id"], ids)

    def test_existing_chain_can_be_chosen(self):
        # a chain made in the mod "chains" (no owner); the app discord2 has no VLESS group and no chain yet
        data = chains_model.load()
        made = chains_model.new_chain(data, [chains_model.hop("proxy", "Proxy-1"), chains_model.hop("proxy", "Proxy-3")],
                                      nodes=NODES)
        made["port"] = 1905
        chains_model.save(data)
        self.app.chains = chains_model.load()        # what reload_chains gives on the Tk thread
        self.app.toggle_chain("discord2")
        w = self.app.widgets
        self.assertIn("chain_choose:discord2", w)
        self.assertEqual(w["chain_choose:discord2"].cget("text"), "Выбрать ▾")
        self.assertIn("Выбрать ▾", w["chain_hint:discord2"].cget("text"))
        choices = self.app.chain_choices("discord2")
        self.assertEqual(len(choices), 1)
        cid, label, current = choices[0]
        self.assertEqual(cid, made["id"])
        self.assertFalse(current)
        self.assertIn(made["name"], label)
        self.assertIn("→", label)
        self.assertIn(":1905", label)
        chain = self.app.use_chain("discord2", cid)
        self.assertEqual(chain["id"], cid)
        app = apps_model.find_app(apps_model.load(), "discord2")[1]
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": [cid]})
        self.notify.assert_called_with("apps")
        stored = chains_model.find(chains_model.load(), cid)
        self.assertEqual((stored["hops"], stored["owner"]), (made["hops"], ""))   # the chain itself is not changed
        strip = self.app.widgets["chain_strip:discord2"]
        self.assertEqual(strip.view.id, cid)
        self.assertNotIn("chain_hint:discord2", self.app.widgets)
        self.assertTrue(self.app.chain_choices("discord2")[0][2])                 # now marked as current
        self.assertEqual(self.app.widgets["chain_choose:discord2"].cget("text"), "Другая ▾")
        # an app with its own chain: choosing another one puts it first, the old one stays in the subgroup
        own, _ = self.make_chain()
        self.app.use_chain("discord1", cid)
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0]["proxies"], [cid, own["id"]])
        self.assertIsNone(self.app.use_chain("discord1", "chain-99"))

    def test_exit_node_restart_keeps_the_mini_editor(self):
        # live 08.11.2026: NODE_RESTART of the exit node (transitioning) redrew the window - the exit box blinked
        self.make_chain()
        a = self.app
        a._nodes_shape, a._nodes_key = apps_console.nodes_shape(NODES), apps_console.nodes_key(NODES)
        strip = a.widgets["chain_strip:discord1"]
        box = strip.widgets["hop:1"]
        for nodes in ([dict(n, running=False, transitioning=True) if n["sid"] == "Proxy-3" else n for n in NODES],
                      [dict(n, chain_bridge={"chain": "chain-1", "port": 2000, "name": "x"})
                       if n["sid"] == "Proxy-3" else n for n in NODES],
                      NODES):
            self.host.nodes = nodes
            a.fetch_nodes()
            a.run_jobs()
            self.assertIs(a.widgets["chain_strip:discord1"], strip)
            self.assertIs(strip.widgets["hop:1"], box)
            self.assertEqual(strip.widgets["hop_title:1"].cget("text"), strip.view.hops[1].title)

    def test_subgroup_menu_offers_the_chain(self):
        mb = self.app.widgets["add_sub:discord2"]
        menu = mb.nametowidget(mb.cget("menu"))
        labels_ = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)]
        self.assertIn("⛓ Цепочка…", labels_)
        menu.invoke(labels_.index("⛓ Цепочка…"))
        self.assertIn("chain_editor:discord2", self.app.widgets)

    def test_draft_without_bridge_asks_for_bridge1_first(self):
        pick = FakeHopPick({"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": "Proxy-3"})
        self.app.toggle_chain("discord2")
        chain = self.app.chain_add("discord2", "right", pick=pick)
        self.assertEqual(len(pick.calls), 2)
        first = pick.calls[0]
        self.assertEqual(first["protos"], ())                                  # hop 1: any proto, also groups
        self.assertIn(("discord1.vless", "Приложение1 › Discord · VLESS"), first["groups_items"])
        self.assertEqual(chain["hops"][0], {"kind": "group", "ref": "discord1.vless"})
        app = apps_model.find_app(apps_model.load(), "discord2")[1]
        self.assertEqual(app["subs"], [{"proto": "chain", "proxies": [chain["id"]]}])

    def test_cancelled_exit_creates_nothing(self):
        self.app.toggle_chain("discord1")
        self.assertIsNone(self.app.chain_add("discord1", "right", pick=FakeHopPick(None)))
        self.assertEqual(chains_model.load()["chains"], [])
        self.notify.assert_not_called()

    def test_hops_of_an_existing_chain(self):
        self.make_chain()
        self.notify.reset_mock()
        # the left ( + ) is refused while hop 1 is a group (it can be hop 1 only)
        self.assertIsNone(self.app.chain_add("discord1", "left", pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-1"})))
        # click on the exit: replace
        self.app.chain_replace("discord1", 1, pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-2"}))
        self.assertEqual(chains_model.find(chains_model.load(), "chain-1")["hops"][1]["ref"], "Proxy-2")
        # bridge1 replaced by a proxy, then a new bridge1 on the left
        self.app.chain_replace("discord1", 0, pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-1"}))
        self.app.chain_add("discord1", "left", pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-4"}))
        refs = [h["ref"] for h in chains_model.find(chains_model.load(), "chain-1")["hops"]]
        self.assertEqual(refs, ["Proxy-4", "Proxy-1", "Proxy-2"])
        # right click -> remove; the last hop stays
        menu = self.app.chain_hop_menu("discord1", 0)
        self.assertGreaterEqual(menu.index("end"), 3)
        menu.destroy()
        self.assertTrue(self.app.chain_remove_hop("discord1", 0))
        self.assertTrue(self.app.chain_remove_hop("discord1", 0))
        self.assertFalse(self.app.chain_remove_hop("discord1", 0))
        self.assertEqual([h["ref"] for h in chains_model.find(chains_model.load(), "chain-1")["hops"]], ["Proxy-2"])
        self.assertEqual(self.app.lbl_status.cget("text"), "У цепочки должно остаться хотя бы одно звено")
        self.notify.assert_called_with("apps")

    def test_rename_writes_chains_and_tells_the_chains_mod(self):
        self.make_chain()
        self.notify.reset_mock()
        strip = self.app.widgets["chain_strip:discord1"]
        self.assertIsNotNone(strip.on_rename)
        self.assertEqual(self.app.rename_chain("discord1", "  мой  WG  "), "мой WG")
        self.assertEqual(chains_model.find(chains_model.load(), "chain-1")["name"], "мой WG")
        self.notify.assert_called_once_with("apps")
        self.assertEqual(self.app.widgets["chain_strip:discord1"].view.name, "мой WG")

    def test_names_and_globes_reread_from_chains(self):
        self.make_chain()
        data = chains_model.load()
        chains_model.rename(data, "chain-1", "из мода Цепочки")   # renamed in the other mod
        chains_model.save(data)
        self.app.reload_chains()
        self.app.run_jobs()
        chip = self.app.widgets["chain_item:discord1.chain:chain-1"]
        self.assertIn("из мода Цепочки", labels(chip))
        # only the state changed: the strip is updated in place (no redraw)
        strip = self.app.widgets["chain_strip:discord1"]
        self.state = {"chain-1": {"ok": True, "ping_ms": 412, "ip": "185.184.195.70", "flag": "🇳🇱",
                                  "at": "2026-11-08T01:31:22", "hops": [True, True], "via": 1309}}
        self.app.reload_chains()
        self.app.run_jobs()
        self.assertIs(self.app.widgets["chain_strip:discord1"], strip)
        self.assertTrue(strip.view.ok)
        self.assertIn("412 мс", strip.widgets["total"].cget("text"))
        self.assertEqual(strip.widgets["hop_proto:0"].cget("text"), "VLESS · через :1309")

    def test_globes_of_the_mini_editor_and_the_chain_item(self):
        self.make_chain()
        a = self.app
        jobs = AfterJobs(self, a.root)
        probed = []
        a.probe = lambda port: (probed.append(port), port in (1309, 1900))[1]
        strip = a.widgets["chain_strip:discord1"]
        self.assertIsNotNone(strip.on_globe_click)
        chain = chains_model.find(chains_model.load(), "chain-1")
        port = chain["port"]
        self.state = {"chain-1": {"via": 1310, "running": True}}
        a.reload_chains()
        a.run_jobs()
        a.chain_globe_check("discord1", 0, thread=inline)                 # hop 1: via first, then the group
        jobs.run(0)
        self.assertEqual(probed, [1310, 1309])
        self.assertEqual(strip.widgets["hop_globe:0"].cget("fg"), apps_console.C["green"])
        import mod_host
        m = SimpleNamespace(id="chains", control_port=1)
        with mock.patch.object(mod_host, "find", return_value=m), \
                mock.patch.object(mod_host, "request_control", return_value='{"ok": false}') as ask:
            a.chain_globe_check("discord1", 1, thread=inline)             # hop 2: the mod chains is asked
            jobs.run(0)
        ask.assert_called_once_with(m, "CHECK chain-1 1", timeout=apps_console.CHAINS_CHECK_S)
        self.assertEqual(strip.widgets["hop_globe:1"].cget("fg"), apps_console.C["red"])
        self.assertEqual(a.checks[("chain_hop", "discord1", 1)][0], "fail")
        a.render()                                                        # red survives a redraw
        strip = a.widgets["chain_strip:discord1"]
        self.assertEqual(strip.widgets["hop_globe:1"].cget("fg"), apps_console.C["red"])
        with mock.patch.object(mod_host, "find", return_value=None):      # the mod chains is not installed
            self.assertFalse(a._chains_check("chain-1", 1))
        a.chain_globe_check("discord1", -1, thread=inline)                # the whole chain: its port
        jobs.run(0)
        self.assertEqual(probed[-1], port)
        # the chain item of the chain subgroup: its port too
        dot = a.chain_dots["chain-1"][0]
        a.run_globe(("chain", "chain-1"), lambda: a.probe_chain("chain-1"), thread=inline)
        jobs.run(0)
        self.assertEqual(probed[-1], port)
        self.assertEqual(dot.cget("fg"), apps_console.C["green" if port in (1309, 1900) else "red"])

    def test_draft_chain_globes(self):
        a = self.app
        a.toggle_chain("discord1")
        jobs = AfterJobs(self, a.root)
        a.probe = lambda port: port == 1309
        a.chain_globe_check("discord1", 0, thread=inline)                 # the VLESS group of the app
        jobs.run(0)
        strip = a.widgets["chain_strip:discord1"]
        self.assertEqual(strip.widgets["hop_globe:0"].cget("fg"), apps_console.C["green"])
        a.chain_globe_check("discord1", -1, thread=inline)                # no chain yet: failed at once
        jobs.run(0)
        self.assertEqual(strip.widgets["total_globe"].cget("fg"), apps_console.C["red"])

    def test_advanced_opens_the_chains_mod_and_focuses_the_chain(self):
        self.make_chain()
        m = SimpleNamespace(id="chains", control_port=1, icon="⛓")
        import mod_host
        with mock.patch.object(mod_host, "find", return_value=m) as find, \
                mock.patch.object(mod_host, "open_mod", return_value="started") as open_mod, \
                mock.patch.object(mod_host, "send_control", side_effect=[None, "OK"]) as send, \
                mock.patch.object(apps_console.time, "sleep"):
            self.app.open_chains_mod("discord1")
        find.assert_called_once_with("chains")
        open_mod.assert_called_once_with(m)
        self.assertEqual(send.call_args_list, [mock.call(m, "FOCUS chain-1")] * 2)
        with mock.patch.object(mod_host, "find", return_value=None):
            self.app.open_chains_mod("discord1")
        self.app.run_jobs()
        self.assertEqual(self.app.lbl_status.cget("text"), "Мод \"Цепочки\" не установлен")

    def test_nested_chain_mini_line_opens_the_chains_mod(self):
        """bridge1 rides another chain (its exit node): the mini line "⛓ A: ..." opens the mod chains on chain A."""
        self.make_chain()
        self.app.chain_replace("discord1", 0, pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-1"}))
        data = chains_model.load()
        a = chains_model.new_chain(data, hops=[chains_model.hop("proxy", "Proxy-2"), chains_model.hop("proxy", "Proxy-1")],
                                   name="A", nodes=NODES)
        chains_model.save(data)
        self.app.reload_chains()
        self.app.run_jobs()
        self.app.nodes = [dict(n, chain_bridge={"chain": a["id"], "port": 2000, "name": "A"})
                          if n["sid"] == "Proxy-1" else n for n in NODES]
        self.app.render()
        strip = self.app.widgets["chain_strip:discord1"]
        mini = strip.widgets["hop_nested:0"]
        self.assertTrue(mini.cget("text").startswith("⛓ A: "))
        with mock.patch.object(self.app, "open_chains_mod") as open_:
            mini.tk.eval(re.sub(r"%.", "0", mini.bind("<Button-1>")))       # the click (the root is never shown)
        open_.assert_called_once_with("discord1", chain_id=a["id"])
        m = SimpleNamespace(id="chains", control_port=1, icon="⛓")
        import mod_host
        with mock.patch.object(mod_host, "find", return_value=m), \
                mock.patch.object(mod_host, "open_mod", return_value="started"), \
                mock.patch.object(mod_host, "send_control", return_value="OK") as send:
            self.app.open_chains_mod("discord1", chain_id=a["id"])
        self.assertEqual(send.call_args_list, [mock.call(m, f"FOCUS {a['id']}")])

    def test_watcher_puts_chain_ports_into_the_rules(self):
        self.make_chain()
        data = apps_model.load()
        data["watcher"] = True
        tun = FakeTun()
        host = FakeHost(NODES)
        w = apps_watcher.Watcher(tun, host, load=lambda: data, spawn=lambda fn: fn())
        self.assertEqual(w.step(), "started")
        rule = next(r for r in tun.starts[0] if r.group == "discord1")
        self.assertEqual(rule.ports, [1900, 1309, 1310, 1311])               # the chain first, then the proxies
        self.assertNotIn(1900, host.started)                                 # chains are not started here

    def test_hop_picker_built_not_shown(self):
        nodes = NODES + [node("Proxy-5", 1313, "OVPN", proto="openvpn")]
        base = [{"kind": "group", "ref": "discord1.vless"}, {"kind": "proxy", "ref": ""}]
        problem = lambda hop: chains_model.hop_problem(base, 1, hop, nodes, self.app.data)
        p = apps_picker.HopPicker(self.app.root, nodes, problem, protos=chains_model.CHAIN_PROTOS,
                                  colors=apps_console.C, workspaces=[], groups=[])
        self.addCleanup(lambda: p.win.winfo_exists() and p.win.destroy())
        self.assertEqual(p.win.state(), "withdrawn")
        self.assertEqual(list(p.rows)[-1], "proxy:Proxy-5")                   # grayed ones last
        self.assertIn("своём процессе", p.reasons["proxy:Proxy-5"])
        self.assertEqual(p.proto_items[1:4], [("vless", "VLESS"), ("wireguard", "WireGuard"), ("socks5", "SOCKS5")])
        p.set_proto("wireguard")
        self.assertEqual(list(p.rows), ["proxy:Proxy-3"])
        p.choose({"kind": "proxy", "ref": "Proxy-5"})                          # refused: stays open
        self.assertIsNone(p.hop_result)
        p.choose({"kind": "proxy", "ref": "Proxy-3"})
        self.assertEqual(p.hop_result, {"kind": "proxy", "ref": "Proxy-3"})

    def test_hop_rows_logic(self):
        rows = apps_picker.hop_rows(NODES, lambda h: "нет" if h["ref"] == "Proxy-1" else "",
                                    groups=[("discord1.vless", "Приложение1 › Discord · VLESS")])
        self.assertEqual([r["hop"]["ref"] for r in rows], ["discord1.vless", "Proxy-2", "Proxy-3", "Proxy-4", "Proxy-1"])
        self.assertEqual(rows[-1]["reason"], "нет")
        rows = apps_picker.hop_rows(NODES, lambda h: "", groups=[("discord1.vless", "x")], proto="wireguard")
        self.assertEqual([r["hop"]["ref"] for r in rows], ["Proxy-3"])


import apps_chain_chooser  # noqa: E402


class ChainViewsTest(unittest.TestCase):
    """The picture of a chain from the mod "chains" (VIEWS) and the window of the assembled chains."""

    def setUp(self):
        ChainEditorTest.setUp(self)
        self.calls = []
        self.reply = None
        self.app.views_request = lambda line: (self.calls.append(line), self.reply)[1]

    make_chain = ChainEditorTest.make_chain

    def mod_dict(self, cid="chain-1", lock="user", note="из мода Цепочки", ok=True, name=None, **extra):
        """The view of the card in the mod "chains": view_of of the chain + what only that mod knows."""
        chain = chains_model.find(chains_model.load(), cid)
        d = chain_strip.view_to_dict(chain_strip.view_of(chain, {}, NODES, self.app.data,
                                                         data=chains_model.load()))
        d["hops"][-1].update(lock=lock, note=note)
        d["ok"] = ok
        if name is not None:
            d["name"] = name
        d.update({"service": False, "owner": chain.get("owner", ""), "users": [], "auto": False})
        d.update(extra)
        return d

    def answer(self, *views):
        self.reply = json.dumps({"ok": True, "views": list(views)}, ensure_ascii=False)
        self.app.fetch_views()
        self.app.run_jobs()

    def test_view_of_the_chains_mod_is_drawn_in_place(self):
        self.make_chain()
        a = self.app
        strip = a.widgets["chain_strip:discord1"]
        box = strip.widgets["hop:1"]
        self.assertNotIn("hop_lock:1", strip.widgets)                    # our own view_of: no lock
        self.answer(self.mod_dict())
        self.assertEqual(self.calls, ["VIEWS"])
        self.assertIs(a.widgets["chain_strip:discord1"], strip)           # in place: no redraw, no blinking
        self.assertIs(strip.widgets["hop:1"], box)
        self.assertIn("hop_lock:1", strip.widgets)                        # lock="user" of the mod's card
        self.assertEqual(strip.view.hops[1].note, "из мода Цепочки")
        self.assertTrue(strip.view.ok)
        self.assertEqual(a.chain_dots["chain-1"][0].cget("fg"), apps_console.C["green"])
        # the same answer again: nothing is redrawn
        with mock.patch.object(a, "update_chain_views") as upd:
            self.answer(self.mod_dict())
        upd.assert_not_called()
        # the manual check still shows on the globes of that view
        strip.show_check(1, "fail")
        self.assertEqual(strip.widgets["hop_globe:1"].cget("fg"), apps_console.C["red"])
        # the mini editor is built again (render): the mod's view at once
        a.render()
        self.assertIn("hop_lock:1", a.widgets["chain_strip:discord1"].widgets)

    def test_no_chains_mod_or_an_old_one_falls_back_to_view_of(self):
        self.make_chain()
        a = self.app
        self.answer(self.mod_dict())
        self.assertIn("hop_lock:1", a.widgets["chain_strip:discord1"].widgets)
        for reply in (None, "UNKNOWN", '{"ok": false, "error": "x"}', "{не json"):
            self.answer(self.mod_dict())
            self.reply = reply
            a.fetch_views()
            a.run_jobs()
            strip = a.widgets["chain_strip:discord1"]
            self.assertNotIn("hop_lock:1", strip.widgets, reply)
            self.assertEqual(strip.view.hops[1].note, "", reply)
        a.views_request = mock.Mock(side_effect=OSError("boom"))
        a.chain_views = {"chain-1": self.mod_dict()}
        a._views_json = "-"
        a.fetch_views()
        a.run_jobs()
        self.assertEqual(a.chain_views, {})
        # the real path: the mod "chains" not installed -> no request at all
        a.views_request = None
        import mod_host
        with mock.patch.object(mod_host, "find", return_value=None), \
                mock.patch.object(mod_host, "request_control") as ask:
            self.assertIsNone(a._views_send("VIEWS"))
        ask.assert_not_called()
        m = SimpleNamespace(id="chains", control_port=1)
        with mock.patch.object(mod_host, "find", return_value=m), \
                mock.patch.object(mod_host, "request_control", return_value="UNKNOWN") as ask:
            self.assertEqual(a._views_send("VIEWS"), "UNKNOWN")
        ask.assert_called_once_with(m, "VIEWS", timeout=apps_console.CHAINS_VIEWS_S)

    def test_after_an_edit_here_own_view_until_a_newer_views(self):
        self.make_chain()
        a = self.app
        self.answer(self.mod_dict())
        self.assertEqual(a.widgets["chain_strip:discord1"].view.hops[1].lock, "user")
        # a VIEWS asked BEFORE the change, answered after it, naming the chain as it is now (same name and hops):
        # used - it is about this very chain, and our own view would show the old state.json (09.11.2026)
        self.reply = json.dumps({"ok": True, "views": [self.mod_dict(name="мой WG")]}, ensure_ascii=False)
        a.fetch_views()
        a.rename_chain("discord1", "мой WG")
        a.run_jobs()
        strip = a.widgets["chain_strip:discord1"]
        self.assertEqual(strip.view.name, "мой WG")
        self.assertEqual(strip.view.hops[1].lock, "user")
        # a VIEWS asked after the change but the mod still draws the old chain (old name): our own view stays
        self.answer(self.mod_dict(name="discord.wireguard"))
        self.assertNotEqual(a.widgets["chain_strip:discord1"].view.hops[1].lock, "user")
        self.assertEqual(a.widgets["chain_strip:discord1"].view.name, "мой WG")
        # the mod knows the change: its view again
        self.answer(self.mod_dict())
        strip = a.widgets["chain_strip:discord1"]
        self.assertEqual(strip.view.hops[1].lock, "user")
        self.assertEqual(strip.view.name, "мой WG")
        # a hop replaced here: own view with the new hop, the mod's old hops are not shown
        a.chain_replace("discord1", 1, pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-2"}))
        strip = a.widgets["chain_strip:discord1"]
        self.assertEqual(strip.view.hops[1].ref, "Proxy-2")
        self.assertNotEqual(strip.view.hops[1].lock, "user")
        self.answer(self.mod_dict(name="мой WG") | {"hops": self.mod_dict()["hops"][:1] + [
            dict(self.mod_dict()["hops"][1], ref="Proxy-3")]})
        self.assertEqual(a.widgets["chain_strip:discord1"].view.hops[1].ref, "Proxy-2")
        # changed in the other mod (settings.json): stale until the next VIEWS too
        self.answer(self.mod_dict())
        self.assertEqual(a.widgets["chain_strip:discord1"].view.hops[1].lock, "user")
        data = chains_model.load()
        chains_model.rename(data, "chain-1", "из мода")
        chains_model.save(data)
        a.reload_chains()
        a.run_jobs()
        self.assertIn("chain-1", a._views_stale)
        self.answer(self.mod_dict())
        self.assertNotIn("chain-1", a._views_stale)
        self.assertEqual(a.widgets["chain_strip:discord1"].view.hops[1].lock, "user")

    def made_chains(self):
        data = chains_model.load()
        bridged = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES]
        service = chains_model.make_onbridge_chain(data, "Proxy-2", bridged)
        made = chains_model.new_chain(data, [chains_model.hop("proxy", "Proxy-1"), chains_model.hop("proxy", "Proxy-3")],
                                      nodes=NODES, name="Финка WG")
        chains_model.save(data)
        self.app.chains = chains_model.load()
        return service, made

    def test_chooser_items_and_the_window(self):
        own, _ = self.make_chain()
        service, made = self.made_chains()
        a = self.app
        self.answer(self.mod_dict(own["id"], users=["Приложение1 › Discord"]),
                    self.mod_dict(made["id"], lock="", note=""),
                    dict(self.mod_dict(service["id"], lock="", note=""), service=True))
        items = a.chooser_items("discord1")
        # the service chain is offered too (marked): choosing it gives the app its copy (09.11.2026)
        self.assertEqual([it["id"] for it in items], [own["id"], service["id"], made["id"]])
        self.assertEqual([it["service"] for it in items], [False, True, False])
        items = [it for it in items if not it["service"]]
        first = items[0]
        self.assertEqual(first["owner"], "Приложение1 › Discord")
        self.assertEqual(first["users"], ["Приложение1 › Discord"])
        self.assertEqual(first["view"].hops[1].lock, "user")                          # the mod's picture
        self.assertEqual(items[1]["owner"], "")
        # the window, built (never shown)
        ch = apps_chain_chooser.ChainChooser(a.root, items, own["id"], title="t", colors=apps_console.C)
        self.addCleanup(lambda: ch.win.winfo_exists() and ch.win.destroy())
        self.assertEqual(ch.win.state(), "withdrawn")
        self.assertEqual(list(ch.cards), [own["id"], made["id"]])
        self.assertIn("hop_lock:1", ch.strips[own["id"]].widgets)
        strip = ch.strips[made["id"]]
        self.assertIsNone(strip.on_hop_click)                                         # only to look at
        self.assertIsNone(strip.on_rename)
        self.assertEqual(strip.plus_right.cget("text"), "")
        self.assertIn("используют: Приложение1 › Discord", ch.cards[own["id"]].info.cget("text"))
        self.assertIn("пока никто", ch.cards[made["id"]].info.cget("text"))
        # the current chain is outlined and selected
        self.assertEqual(ch.selected, own["id"])
        self.assertEqual(ch.cards[own["id"]].cget("highlightbackground"), apps_console.C["blue"])
        ch.select(made["id"])
        self.assertEqual(ch.cards[made["id"]].cget("highlightbackground"), apps_console.C["blue"])
        self.assertEqual(ch.cards[own["id"]].cget("highlightbackground"), apps_console.C["peach"])
        # search by name
        ch.search_var.set("финка")
        self.assertEqual([it["id"] for it in ch.visible()], [made["id"]])
        self.assertFalse(ch.cards[own["id"]].winfo_manager())
        ch.search_var.set("нет такой")
        self.assertEqual(ch.visible(), [])
        self.assertEqual(ch.empty.cget("text"), "Ничего не найдено")
        ch.ok()                                                    # the selected one is filtered out: stays open
        self.assertIsNone(ch.result)
        ch.search_var.set("")
        # a double click on its picture chooses and closes
        fire(strip.widgets["hop_title:0"], "<Double-Button-1>")
        self.assertEqual(ch.result, made["id"])
        self.assertFalse(ch.win.winfo_exists())

    def service_chains(self):
        a = self.app
        data = chains_model.load()
        bridged = [dict(n, bridge=n["sid"] == "Proxy-1") for n in NODES]
        wg = chains_model.make_onbridge_chain(data, "Proxy-3", bridged)            # WG дом - WireGuard
        vl = chains_model.make_onbridge_chain(data, "Proxy-2", bridged)            # a VLESS node: also offered
        chains_model.save(data)
        a.chains = chains_model.load()
        return wg, vl

    def subgroup_ids(self, sys_name):
        app = apps_model.find_app(apps_model.load(), sys_name)[1]
        return next((list(s_["proxies"]) for s_ in app["subs"] if s_["proto"] == "chain"), [])

    def assert_no_original_in_subgroups(self, *cids):
        for inst in apps_model.load()["instances"]:
            for app in inst["apps"]:
                for sub in app["subs"]:
                    for cid in cids:
                        self.assertNotIn(cid, sub["proxies"], app["sys"])

    def test_service_chain_is_given_as_the_apps_copy(self):
        """09.11.2026 (the user): an application never uses a service On-Bridge chain itself - only its COPY (an
        ordinary chain, clone_of = the original, owner = the app; the node is a hop via its own socket), so the
        place of the node can be auto-picked among WireGuard, AmneziaWG and others. Two applications - two copies."""
        a = self.app
        wg, vl = self.service_chains()
        items = {it["id"]: it for it in a.chooser_items("discord2")}
        self.assertIn(wg["id"], items)
        self.assertIn(vl["id"], items)                                             # any service chain, not only WG
        self.assertTrue(items[wg["id"]]["service"])
        self.assertEqual((items[wg["id"]]["problem"], items[wg["id"]]["clone"]), ("", ""))
        ch = apps_chain_chooser.ChainChooser(a.root, list(items.values()), "", colors=apps_console.C)
        self.addCleanup(lambda: ch.win.winfo_exists() and ch.win.destroy())
        self.assertIn("служебная On-Bridge · будет создана копия для приложения",
                      ch.cards[wg["id"]].info.cget("text"))
        ch.choose(wg["id"])
        self.assertEqual(ch.result, wg["id"])
        # chosen: a new copy of the app goes first in its subgroup, the original never
        clone = a.use_chain("discord2", wg["id"])
        self.assertNotEqual(clone["id"], wg["id"])
        stored = chains_model.find(chains_model.load(), clone["id"])
        self.assertEqual((stored["clone_of"], stored["owner"]), (wg["id"], "discord2"))
        self.assertFalse(chains_model.is_service(stored))
        self.assertTrue(stored["port"])                                             # its own port
        self.assertEqual(stored["name"], "Discord · WG дом")                        # "<app> · <node>"
        self.assertEqual(stored["hops"][1], {"kind": "proxy", "ref": "Proxy-3", "socket": True})
        self.assertEqual(self.subgroup_ids("discord2"), [clone["id"]])
        self.assertIn("Создана копия служебной цепочки On-Bridge · WG дом", a.lbl_status.cget("text"))
        self.notify.assert_called_with("apps")
        # chosen again (the window shows the service chain with "the app has its copy"): the same copy
        n = len(chains_model.load()["chains"])
        item = {it["id"]: it for it in a.chooser_items("discord2")}[wg["id"]]
        self.assertEqual(item["clone"], stored["name"])
        again = a.choose_chain("discord2", pick=lambda *x, **k: wg["id"])
        self.assertEqual(again["id"], clone["id"])
        self.assertEqual(len(chains_model.load()["chains"]), n)
        self.assertEqual(self.subgroup_ids("discord2"), [clone["id"]])
        self.assertIn("Копия", a.lbl_status.cget("text"))
        # another application takes the same service chain: its own copy
        other = a.use_chain("telegram1", wg["id"])
        self.assertNotIn(other["id"], (wg["id"], clone["id"]))
        self.assertEqual(chains_model.find(chains_model.load(), other["id"])["owner"], "telegram1")
        self.assertEqual(self.subgroup_ids("telegram1"), [other["id"]])
        self.assert_no_original_in_subgroups(wg["id"], vl["id"])
        # the copy is an ordinary chain in the mini editor: renamed and its hops changed as any
        self.assertEqual(a.rename_chain("discord2", "мой WG"), "мой WG")
        self.assertEqual(chains_model.find(chains_model.load(), clone["id"])["name"], "мой WG")
        self.assertEqual(chains_model.find(chains_model.load(), wg["id"])["name"], wg["name"])   # the original kept
        strip = a.widgets["chain_strip:discord2"]
        self.assertEqual(strip.view.id, clone["id"])
        self.assertEqual(strip.view.clone_of, wg["name"])
        self.assertEqual(strip.widgets["clone"].cget("text"), "⧉ копия")              # compact: short
        self.assertIn("Копия цепочки On-Bridge · WG дом", strip.tips["clone"].current_text())
        # a hop via the socket keeps "socket" when its proxy is replaced here
        a.chain_replace("discord2", 1, pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-4"}))
        h = chains_model.find(chains_model.load(), clone["id"])["hops"][1]
        self.assertEqual((h["ref"], h.get("socket")), ("Proxy-4", True))

    def test_saved_service_chain_in_a_subgroup_is_replaced_by_its_copy(self):
        """Data of the version before 09.11.2026: the subgroup of Discord names the service chain itself - replaced
        once by its copy at the same place, on fresh data of both keys; a second run changes nothing."""
        a = self.app
        wg, _vl = self.service_chains()
        own, _ = self.make_chain()                                                 # discord1 has its own chain
        data = apps_model.load()
        app = apps_model.find_app(data, "discord1")[1]
        sub = next(s_ for s_ in app["subs"] if s_["proto"] == "chain")
        sub["proxies"] = [wg["id"], own["id"]]                                     # as the old version saved it
        apps_model.save(data)
        a.reload()
        a.run_jobs()
        ids = self.subgroup_ids("discord1")
        clone = chains_model.clone_of(chains_model.load(), wg["id"], owner="discord1")
        self.assertIsNotNone(clone)
        self.assertEqual(ids, [clone["id"], own["id"]])                            # the same place
        self.assertEqual(a.lbl_status.cget("text"),
                         f'Служебная цепочка {wg["name"]} заменена её копией {clone["name"]} в "Discord"')
        self.assertEqual(a.app_chain(apps_model.find_app(a.data, "discord1")[1])["id"], clone["id"])
        self.assertIn(clone["id"], [c["id"] for c in a.chains["chains"]])
        self.assert_no_original_in_subgroups(wg["id"])
        # idempotent: nothing more to do, no second copy
        n = len(chains_model.load()["chains"])
        self.assertEqual(a.migrate_service_chains(), [])
        self.assertEqual(len(chains_model.load()["chains"]), n)
        # an existing copy of the app is reused (the original put back by hand / by an old window)
        data = apps_model.load()
        sub = next(s_ for s_ in apps_model.find_app(data, "discord1")[1]["subs"] if s_["proto"] == "chain")
        sub["proxies"] = [own["id"], wg["id"], clone["id"]]
        apps_model.save(data)
        moved = a.migrate_service_chains()
        self.assertEqual(len(moved), 1)
        self.assertEqual(self.subgroup_ids("discord1"), [own["id"], clone["id"]])
        self.assertEqual(len(chains_model.load()["chains"]), n)
        # the window started on old data: replaced at once, the line says so
        data = apps_model.load()
        apps_model.find_app(data, "telegram1")[1]["subs"].insert(0, {"proto": "chain", "proxies": [wg["id"]]})
        apps_model.save(data)
        b = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(b.root.destroy)
        self.addCleanup(lambda: b.root.after_cancel(b._jobs_after))
        tg = chains_model.clone_of(chains_model.load(), wg["id"], owner="telegram1")
        self.assertEqual(self.subgroup_ids("telegram1"), [tg["id"]])
        self.assertIn("заменена её копией", b.lbl_status.cget("text"))
        self.assert_no_original_in_subgroups(wg["id"])

    def test_chooser_escape_and_empty(self):
        ch = apps_chain_chooser.ChainChooser(self.app.root, [], "", colors=apps_console.C)
        self.addCleanup(lambda: ch.win.winfo_exists() and ch.win.destroy())
        self.assertIn("( + )", ch.empty.cget("text"))
        self.assertIn("Цепочки", ch.empty.cget("text"))
        fire(ch.win, "<Escape>")
        self.assertIsNone(ch.result)
        self.assertFalse(ch.win.winfo_exists())
        self.assertEqual(apps_chain_chooser.filter_items([{"id": "c1", "name": "Discord WG", "search": "Proxy"}],
                                                         "wg disc"), [{"id": "c1", "name": "Discord WG",
                                                                       "search": "Proxy"}])

    def test_choose_button_opens_the_window_and_uses_the_chain(self):
        _, made = self.made_chains()
        a = self.app
        a.toggle_chain("discord2")
        b = a.widgets["chain_choose:discord2"]
        self.assertEqual(b.cget("text"), "Выбрать ▾")
        calls = []

        def pick(parent, items, current, **kw):
            calls.append((items, current, kw))
            return made["id"]
        a.chain_chooser = pick
        fire(b, "<Button-1>")
        items, current, kw = calls[0]
        self.assertEqual(current, "")
        self.assertEqual([it["id"] for it in items if not it["service"]], [made["id"]])
        self.assertIn("Discord", kw["title"])
        app = apps_model.find_app(apps_model.load(), "discord2")[1]
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": [made["id"]]})
        b = a.widgets["chain_choose:discord2"]
        self.assertEqual(b.cget("text"), "Другая ▾")
        # the current one chosen again / cancelled: nothing changes
        self.notify.reset_mock()
        self.assertIsNone(a.choose_chain("discord2", pick=lambda *x, **k: made["id"]))
        self.assertIsNone(a.choose_chain("discord2", pick=lambda *x, **k: None))
        self.notify.assert_not_called()
        # no assembled chains at all: the button is there, the window says how to make one
        data = chains_model.load()
        data["chains"] = [c for c in data["chains"] if chains_model.is_service(c)]
        chains_model.save(data)
        a.chains = chains_model.load()
        self.assertTrue(all(it["service"] for it in a.chooser_items("discord1")))     # only the service one
        a.toggle_chain("discord1")
        self.assertIn("chain_choose:discord1", a.widgets)


# ── favorites: "⚡ Цепочка из избранного…" and the hop menu of the mini editor (09.11.2026) ──
FAV_NODES = NODES + [node("Proxy-5", 1313, "AWG Польша", proto="amneziawg", running=False),
                     node("Proxy-6", 1314, "WG Латвия", proto="wireguard", running=True),
                     node("Proxy-7", 1315, "WG Эстония", proto="wireguard", running=False)]


class FakeChoose:
    """apps_chain_chooser.pick_set_choice stand-in: answers from a list (None = cancel), records the calls."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, parent, items, **kw):
        self.calls.append(dict(kw, items=[dict(it) for it in items]))
        return self.answers.pop(0) if self.answers else None


class FakeSetPick:
    """chains_picker.SetPicker(...).show() stand-in (never the real dialog): records type_ and the keywords."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, parent, type_, **kw):
        self.calls.append(dict(kw, type_=type_))
        return self.answers.pop(0) if self.answers else None


class FakeConfirm:
    def __init__(self, answer=True):
        self.answer = answer
        self.texts = []

    def __call__(self, text):
        self.texts.append(text)
        return self.answer


def menu_labels(menu) -> list:
    out = []
    for i in range(menu.index("end") + 1):
        if menu.type(i) != "separator":
            out.append(menu.entrycget(i, "label"))
    return out


class FavoritesTest(unittest.TestCase):
    def setUp(self):
        _tk_patches(self)
        _inline_threads(self)
        import settings_manager
        settings_manager.set_setting("language", "ru")
        chains_model.save(chains_model.empty())
        apps_model.save(demo_data(watcher=False))
        self.addCleanup(mock.patch.stopall)
        self.notify = mock.patch.object(chains_model, "notify").start()
        mock.patch.object(chains_model, "load_state", side_effect=lambda: {}).start()
        # the real SetPicker is never built: a call without a fake fails the test
        mock.patch.object(apps_console, "pick_set_dialog", side_effect=AssertionError("no real dialog")).start()
        self.host = FakeHost(FAV_NODES)
        self.watcher = apps_watcher.Watcher(FakeTun(), self.host, spawn=lambda fn: fn())
        self.app = apps_console.AppsConsole(background=True, host=self.host, watcher=self.watcher)
        self.addCleanup(self.app.root.destroy)
        self.addCleanup(lambda: self.app.root.after_cancel(self.app._jobs_after))
        self.app.nodes = FAV_NODES
        self.app.port_free = lambda port: True
        self.app.render()

    def make_sets(self, exit_proxies=("Proxy-3", "Proxy-5", "Proxy-6")):
        data = chains_model.load()
        v = chains_model.new_set(data, "Discord VLESS", "vless", ["Proxy-1", "Proxy-2"])
        w = chains_model.new_set(data, "Discord выход", "wireguard", list(exit_proxies),
                                 types=["wireguard", "amneziawg"])
        chains_model.save(data)
        self.app.chains = chains_model.load()
        return v["id"], w["id"]

    def stored_chain(self, cid):
        return chains_model.find(chains_model.load(), cid)

    def test_button_in_the_mini_editor(self):
        self.app.toggle_chain("discord1")
        b = self.app.widgets["chain_fav:discord1"]
        self.assertEqual(b.cget("text"), "⚡ Цепочка из избранного…")

    def test_wizard_with_existing_sets(self):
        vsid, wsid = self.make_sets()
        choose, confirm = FakeChoose(vsid, wsid), FakeConfirm(True)
        chain = self.app.favorites_chain("discord1", choose=choose, pick=FakeSetPick(), confirm=confirm)
        self.assertIsNotNone(chain)
        # step 1: the VLESS sets (built-in first) with their counts; step 2: WireGuard / AmneziaWG sets
        step1, step2 = choose.calls
        self.assertEqual([(it["id"], it["n"]) for it in step1["items"]], [("all:vless", 3), (vsid, 2)])
        self.assertIn("шаг 1 из 2", step1["title"])
        self.assertEqual(step1["new_label"], "＋ Новое избранное VLESS…")
        self.assertEqual([it["id"] for it in step2["items"]], ["all:wireguard", "all:amneziawg", wsid])
        self.assertEqual(step2["items"][2]["n"], 3)
        self.assertEqual(step2["new_label"], "＋ Новое избранное WireGuard + AmneziaWG…")
        c = self.stored_chain(chain["id"])
        self.assertEqual((c["name"], c["owner"], c["named"]), ("Discord · избранное", "discord1", True))
        self.assertEqual(c["port"], 1900)
        h1, h2 = c["hops"]
        self.assertEqual((h1["kind"], h1["ref"], h1["set"], h1["fast"], h1["auto"]),
                         ("proxy", "Proxy-1", vsid, True, True))
        self.assertEqual(h1["pool"], ["Proxy-1", "Proxy-2"])
        # Proxy-3 is in a subgroup of the app (not reservable): the exit starts from Proxy-5
        self.assertEqual((h2["ref"], h2["set"], h2["fast"], h2["reserve"], h2["auto"]),
                         ("Proxy-5", wsid, True, True, True))
        self.assertTrue(chains_model.hop_reserve(h2) and chains_model.hop_fast(h2) and chains_model.hop_fast(h1))
        # the running Proxy-6 would be stopped by the reserve: asked first
        self.assertEqual(len(confirm.texts), 1)
        self.assertIn("WG Латвия :1314", confirm.texts[0])
        self.assertNotIn("Proxy-3", confirm.texts[0])
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0], {"proto": "chain", "proxies": [chain["id"]]})
        self.assertIn("chain_editor:discord1", self.app.widgets)
        self.assertEqual(self.app.widgets["chain_strip:discord1"].view.id, chain["id"])
        self.notify.assert_called_with("apps")
        self.assertIn("создана из избранного", self.app.lbl_status.cget("text"))

    def test_wizard_creates_new_sets_with_the_set_picker(self):
        pick = FakeSetPick({"name": "Мои VLESS", "proxies": ["Proxy-2"], "types": ["vless"]},
                           {"name": "Мои выходы", "proxies": ["Proxy-7", "Proxy-5"],
                            "types": ["wireguard", "amneziawg"]})
        choose = FakeChoose(apps_console.apps_chain_chooser.NEW_SET, apps_console.apps_chain_chooser.NEW_SET)
        confirm = FakeConfirm(True)
        chain = self.app.favorites_chain("discord1", choose=choose, pick=pick, confirm=confirm)
        self.assertIsNotNone(chain)
        p1, p2 = pick.calls
        self.assertEqual((p1["type_"], p1["types"]), ("vless", ["vless"]))
        self.assertNotIn("reserve_check", p1)
        self.assertEqual((p2["type_"], p2["types"]), ("wireguard", ["wireguard", "amneziawg"]))
        self.assertIs(p2["nodes"], FAV_NODES)
        check = p2["reserve_check"]
        self.assertIn("подгруппе приложения", check("Proxy-3"))
        self.assertEqual(check("Proxy-5"), "")
        self.assertIn("WireGuard / AmneziaWG", check("Proxy-1"))
        data = chains_model.load()
        sets = {s["name"]: s for s in data["sets"]}
        self.assertEqual(sets["Мои VLESS"]["types"], ["vless"])
        self.assertEqual(sets["Мои выходы"]["types"], ["wireguard", "amneziawg"])
        c = chains_model.find(data, chain["id"])
        self.assertEqual([h["ref"] for h in c["hops"]], ["Proxy-2", "Proxy-7"])
        self.assertEqual(c["hops"][1]["set"], sets["Мои выходы"]["id"])
        self.assertEqual(confirm.texts, [])            # nothing running in the pool: no question

    def test_cancelled_set_picker_goes_back_to_the_list(self):
        vsid, wsid = self.make_sets(("Proxy-5",))
        new = apps_console.apps_chain_chooser.NEW_SET
        choose = FakeChoose(new, vsid, wsid)
        chain = self.app.favorites_chain("discord1", choose=choose, pick=FakeSetPick(None), confirm=FakeConfirm())
        self.assertEqual(len(choose.calls), 3)
        self.assertEqual([h["ref"] for h in self.stored_chain(chain["id"])["hops"]], ["Proxy-1", "Proxy-5"])

    def test_cancel_or_no_creates_nothing(self):
        vsid, wsid = self.make_sets()
        before = chains_model.load()
        self.assertIsNone(self.app.favorites_chain("discord1", choose=FakeChoose(None), pick=FakeSetPick()))
        self.assertIsNone(self.app.favorites_chain("discord1", choose=FakeChoose(vsid, None), pick=FakeSetPick()))
        confirm = FakeConfirm(False)
        self.assertIsNone(self.app.favorites_chain("discord1", choose=FakeChoose(vsid, wsid), pick=FakeSetPick(),
                                                   confirm=confirm))
        self.assertEqual(len(confirm.texts), 1)
        self.assertEqual(chains_model.load(), before)
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertNotIn("chain", [s["proto"] for s in app["subs"]])
        self.notify.assert_not_called()

    def test_free_name_and_errors(self):
        vsid, wsid = self.make_sets(("Proxy-5",))
        data = chains_model.load()
        w2 = chains_model.new_set(data, "Второй выход", "wireguard", ["Proxy-7"], types=["wireguard"])["id"]
        chains_model.save(data)
        first = self.app.favorites_chain("discord1", choose=FakeChoose(vsid, wsid), pick=FakeSetPick())
        # a proxy has one reserving chain (the whole pool is held): the same exit set again has nothing free
        n = len(chains_model.load()["chains"])
        self.assertIsNone(self.app.favorites_chain("discord1", choose=FakeChoose(vsid, wsid), pick=FakeSetPick()))
        self.assertEqual(len(chains_model.load()["chains"]), n)
        self.assertIn("Discord выход", self.app.lbl_status.cget("text"))
        self.assertTrue(self.app.lbl_status.cget("text").startswith("Цепочка: "))
        second = self.app.favorites_chain("discord1", choose=FakeChoose(vsid, w2), pick=FakeSetPick())
        self.assertEqual((first["name"], second["name"]), ("Discord · избранное", "Discord · избранное 2"))
        self.assertEqual([self.stored_chain(c["id"])["hops"][1]["ref"] for c in (first, second)],
                         ["Proxy-5", "Proxy-7"])
        app = apps_model.find_app(apps_model.load(), "discord1")[1]
        self.assertEqual(app["subs"][0]["proxies"], [second["id"], first["id"]])
        # an exit set with nothing reservable (a proxy of an app subgroup): the reason, nothing stored
        data = chains_model.load()
        bad = chains_model.new_set(data, "Только подгруппа", "wireguard", ["Proxy-3"], types=["wireguard"])
        chains_model.save(data)
        self.assertIsNone(self.app.favorites_chain("discord1", choose=FakeChoose(vsid, bad["id"]),
                                                   pick=FakeSetPick()))
        self.assertEqual(len(chains_model.load()["chains"]), n + 1)
        self.assertIn("Только подгруппа", self.app.lbl_status.cget("text"))

    def test_another_writer_during_the_dialogs_is_kept(self):
        vsid, wsid = self.make_sets(("Proxy-5",))

        def choose(parent, items, **kw):
            if "шаг 2" in kw["title"]:                 # the mod "chains" stores a chain meanwhile
                data = chains_model.load()
                chains_model.new_chain(data, [chains_model.hop("proxy", "Proxy-4")], name="чужая")
                chains_model.save(data)
                return wsid
            return vsid
        chain = self.app.favorites_chain("discord1", choose=choose, pick=FakeSetPick())
        names = [c["name"] for c in chains_model.load()["chains"]]
        self.assertIn("чужая", names)
        self.assertIn(chain["name"], names)

    def test_set_choice_dialog_built_without_show(self):
        cc = apps_console.apps_chain_chooser
        items = [{"id": "all:vless", "name": "Все VLESS", "n": 3}, {"id": "set-1", "name": "Мои", "n": 2}]
        d = cc.SetChoice(self.app.root, items, head="Шаг", new_label="＋ Новое избранное VLESS…", current="set-1")
        self.assertEqual(d.win.state(), "withdrawn")
        self.assertEqual(d.radios["set-1"].cget("text"), "Мои (2)")
        self.assertEqual(d.var.get(), "set-1")
        d.ok()
        self.assertEqual(d.result, "set-1")
        d = cc.SetChoice(self.app.root, items)
        self.assertEqual(d.var.get(), "all:vless")
        d.new()
        self.assertEqual(d.result, cc.NEW_SET)
        d = cc.SetChoice(self.app.root, [])
        self.assertIsNotNone(d.lbl_empty)
        d.ok()                                          # nothing to choose: stays open
        self.assertIsNone(d.result)
        d.cancel()
        self.assertIsNone(d.result)
        built = []

        class Fake:
            def __init__(self, *a, **kw):
                built.append((a, kw))

            def show(self):
                return "set-1"
        self.assertEqual(cc.pick_set_choice(self.app.root, items, head="h", title="T", factory=Fake), "set-1")
        self.assertEqual(built[0][1]["title"], "T")

    def make_chain(self):
        self.app.toggle_chain("discord1")
        return self.app.chain_add("discord1", "right", pick=FakeHopPick({"kind": "proxy", "ref": "Proxy-6"}))

    def test_hop_menu_items(self):
        vsid, wsid = self.make_sets()
        chain = self.make_chain()
        menu = self.app.chain_hop_menu("discord1", 1)
        labels_ = menu_labels(menu)
        for want in ("Избранное ▸", "⚡ Самый быстрый (по пингу)", "🛡 Резерв"):
            self.assertIn(want, labels_)
        self.assertFalse(any("сокет" in x for x in labels_))   # not in the mini editor (open question)
        sub = self.app.widgets["chain_sets_menu:discord1"]
        sl = menu_labels(sub)
        self.assertEqual(sl[0], "Без избранного (свой пул)")
        self.assertIn("Все WireGuard (3)", sl)
        self.assertIn("Discord выход (2)", sl)              # WireGuard members of a WG + AWG set
        self.assertNotIn("Discord VLESS (2)", sl)
        self.assertEqual(sl[-1], "＋ Новое избранное WireGuard…")
        self.assertEqual(menu.entrycget(menu.index("🛡 Резерв"), "state"), "normal")
        menu.destroy()
        # hop 1 is the VLESS group of the app: no sets, no reserve
        menu = self.app.chain_hop_menu("discord1", 0)
        self.assertEqual(menu.entrycget(menu.index("Избранное ▸"), "state"), "disabled")
        self.assertEqual(menu.entrycget(menu.index("🛡 Резерв"), "state"), "disabled")
        menu.destroy()
        self.assertEqual(chain["hops"][1]["ref"], "Proxy-6")

    def test_hop_menu_actions(self):
        vsid, wsid = self.make_sets()
        chain = self.make_chain()
        cid = chain["id"]
        a = self.app
        # a VLESS set on a WireGuard hop: the ValueError in the status line
        self.assertFalse(a.chain_bind_set("discord1", 1, vsid))
        self.assertTrue(a.lbl_status.cget("text").startswith("Избранное: набор типа VLESS"))
        self.assertTrue(a.chain_bind_set("discord1", 1, wsid))
        h = self.stored_chain(cid)["hops"][1]
        self.assertEqual((h["set"], h["auto"]), (wsid, True))
        self.assertIn("Discord выход", a.lbl_status.cget("text"))
        menu = a.chain_hop_menu("discord1", 1)
        self.assertIn("Избранное: Discord выход ▸", menu_labels(menu))
        menu.destroy()
        self.assertTrue(a.chain_toggle_fast("discord1", 1, True))
        self.assertTrue(self.stored_chain(cid)["hops"][1]["fast"])
        self.assertFalse(a.chain_toggle_fast("discord1", 0, True))     # a group hop
        self.assertIn("быстрейший", a.lbl_status.cget("text"))
        # reserve: the running Proxy-6 is asked; "no" changes nothing
        no = FakeConfirm(False)
        self.assertFalse(a.chain_toggle_reserve("discord1", 1, True, confirm=no))
        self.assertIn("WG Латвия :1314", no.texts[0])
        self.assertFalse(chains_model.hop_reserve(self.stored_chain(cid)["hops"][1]))
        yes = FakeConfirm(True)
        self.assertTrue(a.chain_toggle_reserve("discord1", 1, True, confirm=yes))
        self.assertTrue(chains_model.hop_reserve(self.stored_chain(cid)["hops"][1]))
        self.assertEqual(a.lbl_status.cget("text"), "Звено держит резерв (узлы пула остановлены)")
        self.assertFalse(a.chain_toggle_reserve("discord1", 0, True, confirm=yes))
        self.assertEqual(a.lbl_status.cget("text"), "Цепочка: резервное звено - только звенья 2..N")
        self.assertTrue(a.chain_toggle_reserve("discord1", 1, False))
        self.assertFalse(chains_model.hop_reserve(self.stored_chain(cid)["hops"][1]))
        self.assertTrue(a.chain_bind_set("discord1", 1, ""))
        self.assertNotIn("set", self.stored_chain(cid)["hops"][1])
        self.assertEqual(a.lbl_status.cget("text"), "Звено без избранного (свой пул)")

    def test_new_set_from_the_hop_menu(self):
        chain = self.make_chain()
        a = self.app
        self.assertTrue(a.chain_toggle_reserve("discord1", 1, True, confirm=FakeConfirm(True)))
        pick = FakeSetPick({"name": "Резерв", "proxies": ["Proxy-5", "Proxy-7"], "types": ["wireguard", "amneziawg"]})
        st = a.chain_new_set("discord1", 1, pick=pick)
        call = pick.calls[0]
        self.assertEqual((call["type_"], call["types"]), ("wireguard", ["wireguard", "amneziawg"]))
        self.assertIn("title", call)
        self.assertIn("подгруппе приложения", call["reserve_check"]("Proxy-3"))
        h = self.stored_chain(chain["id"])["hops"][1]
        self.assertEqual(h["set"], st["id"])
        self.assertEqual(st["types"], ["wireguard", "amneziawg"])
        self.assertEqual(a.lbl_status.cget("text"), "Избранное Резерв сохранено (2)")
        # a cancelled dialog: nothing
        self.assertIsNone(a.chain_new_set("discord1", 1, pick=FakeSetPick(None)))
        # a plain hop: one type, no reserve check
        a.chain_toggle_reserve("discord1", 1, False)
        pick = FakeSetPick(None)
        a.chain_new_set("discord1", 1, pick=pick)
        self.assertEqual(pick.calls[0]["types"], ["wireguard"])
        self.assertNotIn("reserve_check", pick.calls[0])


if __name__ == "__main__":
    unittest.main()
