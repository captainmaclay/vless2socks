"""Reserved exit of a chain (MODS_CONTRACT.md "Fastest favorites with reserved exits"): host IPC
NODE_RESERVE <sid> <chain id> [<chain name>] / <sid> - 0, cfg["chain_reserve"] in instances.json, a running node is
stopped, refusals with the reason (System_Proxy / Work_Proxy / Telegram proxy / own On-Bridge / not WireGuard or
AmneziaWG / another chain), NODE_LIST "reserved", NODE_START / NODE_RESTART refused, every start path of the GUI
blocked (button, start_async / start, restart, reconnect, throttled starts = Start all / group / autostart / the
Watcher, a start already on its way, an orphan on the port), the card badge "🔒 резерв цепочки <name>", the
reserve kept over a restart of the GUI, and the Watcher of the mod "Приложения" skipping reserved proxies."""

import json
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
APPS = ROOT / "mods" / "apps"
if str(APPS) not in sys.path:
    sys.path.insert(0, str(APPS))

import gui
import mod_host
import settings_manager
from vless2socks import ipc_server
from tests.gui_base import _Base

WG = "wireguard://test@192.0.2.1:51820?publickey=x"        # fake: no real key
AWG = "amneziawg://test@192.0.2.2:51820"
VLESS = "vless://00000000-0000-0000-0000-000000000000@192.0.2.3:443"


def _set_chains(chains):
    settings_manager.set_setting("chains", {"version": 1, "counter": 9, "chains": chains})


class ParseTest(unittest.TestCase):
    def test_arguments(self):
        p = gui.parse_node_reserve_args
        self.assertEqual(p(["Proxy-240", "chain-3"]), ("Proxy-240", "chain-3", ""))
        self.assertEqual(p(["Proxy-240", "chain-3", "discord wg exit"]), ("Proxy-240", "chain-3", "discord wg exit"))
        for clear in (["Proxy-240", "-", "0"], ["Proxy-240", "-", "-"], ["Proxy-240", "-"]):
            self.assertEqual(p(clear), ("Proxy-240", "", ""), clear)
        for bad in (["Proxy-240"], [], ["", "chain-3"], ["Proxy-240", "chain-0"], ["Proxy-240", "chain-x"],
                    ["Proxy-240", "c-3"], ["Proxy-240", "-", "1"], ["a", "b", "c", "d"], None):
            self.assertIsNone(p(bad), bad)

    def test_valid(self):
        v = gui.valid_chain_reserve
        self.assertEqual(v({"chain": "chain-12", "name": " x "}), {"chain": "chain-12", "name": "x"})
        self.assertEqual(v({"chain": "chain-1"}), {"chain": "chain-1", "name": ""})
        for bad in (None, "x", {}, {"chain": "chain-"}, {"chain": "x-1"}, {"chain": "chain-0"}):
            self.assertIsNone(v(bad), bad)

    def test_ipc_server_keeps_the_name_with_spaces(self):
        self.assertIn("NODE_RESERVE", ipc_server.COMMANDS_WITH_ARGS)
        self.assertEqual(ipc_server.REST_OF_LINE["NODE_RESERVE"], 3)
        self.assertIn("NODE_RESERVE", mod_host.HOST_IPC_COMMANDS)
        m = mod_host.ModManifest(id="evil", api=2, version="1", name={"en": "e"}, description={}, icon="",
                                 entry="main.py", control_port=None, autostart_setting=None, dir=None,
                                 ipc_commands=("NODE_RESERVE",))
        self.assertEqual(mod_host.relay_table([m]), {})

    def test_ipc_server_end_to_end(self):
        got = []

        def on_command(name, args):
            got.append((name, args))
            return '{"ok": true, "stopped": false}'
        with socket.socket() as s:                       # a free port, never the working 10199
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        srv = ipc_server.SingleInstanceIpcServer(port=port, on_command=on_command)
        self.assertTrue(srv.start())
        self.addCleanup(srv.stop)
        r = ipc_server.send_ipc_command("NODE_RESERVE Proxy-240 chain-3 discord  wg exit", port=port)
        self.assertEqual(json.loads(r), {"ok": True, "stopped": False})
        self.assertEqual(ipc_server.send_ipc_command("node_reserve Proxy-240 - 0", port=port),
                         '{"ok": true, "stopped": false}')
        self.assertEqual(got, [("NODE_RESERVE", ["Proxy-240", "chain-3", "discord  wg exit"]),
                               ("NODE_RESERVE", ["Proxy-240", "-", "0"])])


class ReserveGuiTest(_Base):
    def setUp(self):
        super().setUp()
        gui._chain_names_cache = None
        self.wg = self.add_proxy(1310, "wg-NL-FREE-257", system=False)
        self.wg.cfg.update(sid="Proxy-240", url=WG)
        self.awg = self.add_proxy(1311, "awg-1", system=False)
        self.awg.cfg.update(sid="Proxy-241", url=AWG)
        _set_chains([{"id": "chain-3", "name": "discord.fast", "auto": True, "port": 1903, "owner": "",
                      "hops": [{"kind": "proxy", "ref": "Proxy-121"}, {"kind": "proxy", "ref": "Proxy-240"}]}])

    def _command(self, name, *args):
        """_ipc_on_command as the IPC thread calls it, the GUI thread pumping."""
        box = {}
        worker = threading.Thread(target=lambda: box.setdefault("r", self.app._ipc_on_command(name, list(args))))
        worker.start()
        while worker.is_alive():
            while self.app.from_threads:
                func, fargs = self.app.from_threads.pop(0)
                func(*fargs)
            self.app.update()
            worker.join(0.01)
        return json.loads(box["r"])

    # ── IPC NODE_RESERVE ──
    def test_reserve_stopped_node_and_release(self):
        saved = self.app.saved
        with mock.patch.object(self.wg, "stop_async") as stop:
            r = self._command("NODE_RESERVE", "Proxy-240", "chain-3", "discord.fast")
            stop.assert_not_called()
        self.assertEqual(r, {"ok": True, "sid": "Proxy-240", "stopped": False})
        self.assertEqual(self.wg.get_config()["chain_reserve"], {"chain": "chain-3", "name": "discord.fast"})
        self.assertGreater(self.app.saved, saved)                      # instances.json written
        self.assertEqual(self.wg.reserve_reason(), "зарезервирован цепочкой discord.fast")
        with mock.patch.object(self.wg, "start_async") as start:
            r = self._command("NODE_RESERVE", "Proxy-240", "-", "0")
            start.assert_not_called()                                  # released: not started by itself
        self.assertEqual(r, {"ok": True, "sid": "Proxy-240", "stopped": False})
        self.assertNotIn("chain_reserve", self.wg.get_config())
        self.assertTrue(self._command("NODE_RESERVE", "Proxy-240", "-", "-")["ok"])   # twice: still ok

    def test_reserve_stops_a_running_node(self):
        self.awg.running = True
        self.awg._should_run = True
        with mock.patch.object(self.awg, "stop_async") as stop:
            r = self._command("NODE_RESERVE", "Proxy-241", "chain-3")
            stop.assert_called_once_with()
        self.assertEqual(r, {"ok": True, "sid": "Proxy-241", "stopped": True})
        self.assertFalse(self.awg._should_run)
        # the name at reserve time is kept on a repeat without a name; the live chain name wins in texts
        self.assertEqual(self.awg.reserve_reason(), "зарезервирован цепочкой discord.fast")

    def test_reserve_while_starting_rechecks(self):
        self.wg.is_transitioning = True
        with mock.patch.object(self.wg, "stop_async") as stop, \
                mock.patch.object(self.wg, "_reserve_recheck") as recheck:
            self.assertTrue(self._command("NODE_RESERVE", "Proxy-240", "chain-3")["stopped"])
            stop.assert_not_called()
            recheck.assert_called_once()

    def test_a_start_on_its_way_is_stopped_when_it_lands(self):
        self.wg.cfg["chain_reserve"] = {"chain": "chain-3", "name": ""}
        proc = mock.MagicMock(pid=4242)
        with mock.patch.object(self.wg, "stop_async") as stop, mock.patch.object(self.wg, "check_geo_now"), \
                mock.patch.object(self.app, "request_save", create=True):
            self.wg._on_start_success(proc)
            stop.assert_called_once()

    def test_refusals(self):
        bad = lambda sid: self._command("NODE_RESERVE", sid, "chain-3")["error"]
        sp = self.add_proxy(1015, "System Proxy", system=True)
        sp.cfg.update(sid="Proxy-1", url=WG)
        self.assertIn("System_Proxy", bad("Proxy-1"))
        wp = self.add_proxy(1030, "work", system=False)
        wp.cfg.update(sid="Proxy-2", url=WG, work_proxy=True)
        self.assertIn("Work_Proxy", bad("Proxy-2"))
        tg = self.add_proxy(1500, "tg", system=False)
        tg.cfg.update(sid="Proxy-3", url=WG, telegram_proxy=True)
        self.assertIn("Telegram proxy", bad("Proxy-3"))
        vl = self.add_proxy(1600, "vless", system=False)
        vl.cfg.update(sid="Proxy-4", url=VLESS)
        self.assertIn("WireGuard / AmneziaWG", bad("Proxy-4"))
        with mock.patch.object(gui.ProxyInstance, "has_onbridge_chain", return_value=True):
            self.assertIn("On-Bridge", bad("Proxy-240"))
        # a WireGuard / AmneziaWG node that rides a chain as its exit (decision of the user 09.11.2026)
        with mock.patch.object(gui.ProxyInstance, "chain_bridge", return_value={"chain": "chain-9", "port": 1262}):
            self.assertIn("едет по цепочке", bad("Proxy-240"))
        self.assertFalse(self.wg.is_reserved())
        # another chain holds it
        self.assertTrue(self._command("NODE_RESERVE", "Proxy-240", "chain-3")["ok"])
        r = self._command("NODE_RESERVE", "Proxy-240", "chain-5", "other")
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"], "уже зарезервирован цепочкой discord.fast")
        self.assertEqual(self.wg.chain_reserve()["chain"], "chain-3")
        for p in (sp, wp, tg, vl):
            self.assertFalse(p.is_reserved())
        # errors of the arguments / the node
        self.assertEqual(self._command("NODE_RESERVE", "Proxy-999", "chain-3")["error"], "no such node")
        for args in (("Proxy-240",), ("Proxy-240", "chain-x"), ("Proxy-240", "-", "1")):
            self.assertEqual(self._command("NODE_RESERVE", *args)["error"], "bad arguments", args)

    # ── NODE_LIST, NODE_START / NODE_RESTART ──
    def test_node_list_field(self):
        self.assertIsNone(self.app._node_dict(self.wg)["reserved"])
        self.wg.set_chain_reserve("chain-3", "старое имя")
        self.assertEqual(self.app._node_dict(self.wg)["reserved"], {"chain": "chain-3", "name": "discord.fast"})
        with self.assertRaises(ValueError):                                # another chain: refused
            self.wg.set_chain_reserve("chain-7", "без цепочки")
        self.assertEqual(self.wg.chain_reserve()["chain"], "chain-3")
        self.wg.set_chain_reserve("")
        self.wg.set_chain_reserve("chain-7", "без цепочки")
        self.assertEqual(self.app._node_dict(self.wg)["reserved"], {"chain": "chain-7", "name": "без цепочки"})
        self.assertEqual(self.app._onbridge_nodes()[0]["reserved"]["chain"], "chain-7")

    def test_node_start_and_restart_refused(self):
        self.wg.set_chain_reserve("chain-3")
        with mock.patch.object(self.wg, "start_async") as start, \
                mock.patch.object(self.wg, "restart_async") as restart:
            for cmd in ("NODE_START", "NODE_RESTART"):
                r = self._command(cmd, "1310")
                self.assertEqual(r["ok"], False, cmd)
                self.assertEqual(r["error"], "зарезервирован цепочкой discord.fast")
            start.assert_not_called()
            restart.assert_not_called()
        self.awg.running = True
        with mock.patch.object(self.awg, "stop_async") as stop:              # NODE_STOP still works for others
            self.assertTrue(self._command("NODE_STOP", "1311")["ok"])
            stop.assert_called_once()

    # ── start paths of the GUI ──
    def test_start_paths_blocked(self):
        self.wg.set_chain_reserve("chain-3")
        cb = mock.MagicMock()
        with mock.patch.object(gui, "submit_lifecycle") as submit, \
                mock.patch.object(gui.subprocess, "Popen") as popen, \
                mock.patch.object(gui.messagebox, "showinfo") as info, \
                mock.patch.object(gui.messagebox, "showwarning"):
            self.wg.start_async(callback=cb)
            cb.assert_called_once_with(False)
            self.wg.start(blocking=True)                     # _start_internal
            self.wg.start(blocking=False)
            self.wg.restart(blocking=True)
            self.wg.restart(blocking=False)
            self.wg.restart_async(callback=cb)
            self.wg._do_reconnect()                          # auto-reconnect
            info.assert_not_called()                         # quiet paths: log + status only
            self.wg.toggle_async()                           # the Start button / card menu
            self.wg.toggle(blocking=True)
            self.assertEqual(info.call_count, 2)
            self.assertIn("зарезервирован цепочкой discord.fast", info.call_args.args[1])
            submit.assert_not_called()
            popen.assert_not_called()
        self.assertFalse(self.wg.running)
        self.assertFalse(self.wg._should_run)
        self.assertIn("🔒", self.wg.status_label.cget("text") if self.wg.status_label else "🔒")

    def test_throttled_starts_skip_reserved(self):
        """Start all / a group's start / autostart / the Watcher's start-up all go through start_proxies_throttled."""
        self.wg.set_chain_reserve("chain-3")
        logs = []
        with mock.patch.object(self.app, "_log", side_effect=logs.append), \
                mock.patch.object(gui.ProxyInstance, "start_async") as start:
            n = gui.VlessApp.start_proxies_throttled(self.app, [self.wg, self.awg])
            self.app.update()
        self.assertEqual(n, 1)
        self.assertEqual(start.call_count, 1)
        self.assertTrue(any("wg-NL-FREE-257" in m and "резерв" in m for m in logs))
        # autostart at GUI start
        with mock.patch.object(self.app, "start_proxies_throttled", create=True, return_value=0) as thr, \
                mock.patch.object(self.app, "refresh_overview"):
            gui.VlessApp.autostart_configured_proxies(self.app)
        self.assertIn(self.wg, thr.call_args.args[0])         # handed over, then left out inside (above)

    def test_watcher_never_revives_reserved(self):
        self.app.watcher_enabled = True
        self.app.watcher_targets = ["all"]
        with mock.patch.object(gui.proxy_watcher, "is_watched", return_value=True):
            self.assertTrue(gui.VlessApp.watcher_allows(self.app, self.wg))
            self.wg.set_chain_reserve("chain-3")
            self.assertFalse(gui.VlessApp.watcher_allows(self.app, self.wg))
        self.app.watcher_allows = lambda i: gui.VlessApp.watcher_allows(self.app, i)
        with mock.patch.object(self.app, "after") as after:
            self.wg._manual_stop = False
            self.wg._schedule_reconnect()
            after.assert_not_called()

    def test_watcher_tick_filters_reserved(self):
        self.wg.set_chain_reserve("chain-3")
        self.app.watcher_enabled = True
        self.app.watcher_targets = ["all"]
        self.app.watcher_reviver = mock.MagicMock()
        self.app.watcher_reviver.due.return_value = [self.wg, self.awg]
        with mock.patch.object(self.app, "start_proxies_throttled", create=True) as thr:
            try:
                gui.VlessApp._watcher_tick(self.app)
            except Exception:
                pass                                         # the rest of the tick needs a full app
        self.assertEqual(thr.call_args.args[0], [self.awg])

    def test_power_recovery_does_not_start_reserved(self):
        self.wg.set_chain_reserve("chain-3")
        self.wg._should_run = True                           # even if a flag were left over
        with mock.patch.object(gui, "submit_lifecycle") as submit:
            self.wg.restart(blocking=False)
            submit.assert_not_called()

    def test_orphan_on_the_port_of_a_reserved_node_is_freed(self):
        self.wg.set_chain_reserve("chain-3")
        self.wg._manual_stop = False
        with mock.patch.object(gui, "free_ports") as free, \
                mock.patch.object(gui.threading, "Thread") as th:
            self.wg.apply_health_status(True)
            th.return_value.start.assert_called_once()
        self.assertFalse(self.wg.running)                    # not adopted as running

    # ── card ──
    def test_card_badge_and_click(self):
        self.wg.set_chain_reserve("chain-3")
        m = self.app._card_model(self.wg, 1, None)
        texts = [b[0] for b in m.badges]
        self.assertIn(" 🔒 резерв цепочки discord.fast ", texts)
        idx = texts.index(" 🔒 резерв цепочки discord.fast ")
        with mock.patch.object(self.app, "open_chains_mod") as open_mod:
            m.badge_clicks[idx]()
        open_mod.assert_called_once_with("chain-3")
        self.assertIn("🔒 резерв цепочки discord.fast", self.app._node_card_part(1310)["ports"])
        self.wg.set_chain_reserve("")
        m = self.app._card_model(self.wg, 1, None)
        self.assertFalse(any("🔒" in b[0] for b in m.badges))

    # ── persist ──
    def test_reserve_survives_a_restart_of_the_gui(self):
        tmp = Path(tempfile.mkdtemp(prefix="vless_reserve_"))
        try:
            with mock.patch.object(gui, "INSTANCES_FILE", tmp / "instances.json"):
                self.wg.set_chain_reserve("chain-3", "discord.fast")
                gui.save_instances([i.get_config() for i in self.app.instances])
                cfgs = gui.load_instances()
            cfg = next(c for c in cfgs if c.get("sid") == "Proxy-240")
            self.assertEqual(cfg["chain_reserve"], {"chain": "chain-3", "name": "discord.fast"})
            again = gui.ProxyInstance(self.app, cfg, 99)
            self.assertTrue(again.is_reserved())
            with mock.patch.object(gui, "submit_lifecycle") as submit:
                again.start_async()
                submit.assert_not_called()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class AppsWatcherTest(unittest.TestCase):
    def test_reserved_nodes_are_not_started_nor_in_the_rules(self):
        import apps_watcher
        nodes = [{"sid": "Proxy-240", "port": 1310, "running": False, "transitioning": False,
                  "reserved": {"chain": "chain-3", "name": "x"}},
                 {"sid": "Proxy-241", "port": 1311, "running": False, "transitioning": False, "reserved": None}]
        self.assertEqual([n["sid"] for n in apps_watcher.usable_nodes(nodes)], ["Proxy-241"])
        host = mock.MagicMock()
        host.node_list.return_value = nodes
        w = apps_watcher.Watcher(tun=mock.MagicMock(), host=host, load=lambda: {}, chains=lambda: None,
                                 clock=lambda: 1000.0, spawn=lambda fn: None)
        with mock.patch.object(apps_watcher.apps_model, "needed_sids", return_value=["Proxy-240", "Proxy-241"]):
            w._start_stopped({}, nodes)
        host.node_start.assert_called_once_with(1311)
        seen = {}

        def fake_rules(data, nodes, chains=None):
            seen["sids"] = [n["sid"] for n in nodes]
            return []
        w.load = lambda: {"watcher": True, "instances": []}
        with mock.patch.object(apps_watcher.apps_model, "rules", side_effect=fake_rules), \
                mock.patch.object(apps_watcher.apps_model, "needed_sids", return_value=[]):
            w.tun.status.return_value = mock.MagicMock(state="stopped", msg="")
            self.assertEqual(w.step(), "empty")
        self.assertEqual(seen["sids"], ["Proxy-241"])


if __name__ == "__main__":
    unittest.main()
