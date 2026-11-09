"""Bridge setup and bridge IP of On-Bridge proxies (SYSTEM_PROFILE_SPEC.md 15.4, 03.11.2026):
the chosen bridge (modal "Bridge setup" from the right click of a proxy / profile card), "Check IP + Bridge",
the bridge part of the cards (green / gray icon, last bridge IP with its date), the bridge history in
ip_history.json (kept after On-Bridge is switched off, 60 days, in backups) and the Пульт профилей."""

import json
import sys
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import ip_history
import profiles_console as pc
import system_profiles as sp
from vless2socks import bridge
from tests.gui_base import _Base

DAY = ip_history.DAY
T0 = 1_790_000_000.0


class PreferredPortsTest(unittest.TestCase):
    def test_choice_first_strict_only_auto_unchanged(self):
        ports = [1191, 1192, 1193]
        self.assertEqual(bridge.preferred_ports(ports, None), ports)
        self.assertEqual(bridge.preferred_ports(ports, 1193), [1193, 1191, 1192])
        self.assertEqual(bridge.preferred_ports(ports, 1193, strict=True), [1193])
        self.assertEqual(bridge.preferred_ports(ports, 1500, strict=True), ports)   # no longer a bridge: auto


class BridgeHistoryStoreTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = Path(tempfile.mkdtemp())
        self.p = mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json")
        self.p.start()
        ip_history.reload()

    def tearDown(self):
        self.p.stop()
        ip_history.reload()

    def test_bridge_checks_merge_and_keep_the_last_ip(self):
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5", "Sweden", bridge_name="SWEDEN 3", now=T0)
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5", "Sweden", now=T0 + 60)
        ip_history.record_bridge(1019, False, 1191, error="timeout", now=T0 + 120)    # keeps the last IP
        e = ip_history.record_bridge(1019, True, 1192, "6.6.6.6", "USA", bridge_name="USA 3", now=T0 + 180)
        self.assertEqual([(r["port"], r["ok"], r["n"]) for r in e["bridge_records"]],
                         [(1191, True, 2), (1191, False, 1), (1192, True, 1)])
        self.assertEqual((e["bridge"]["last_ip"], e["bridge"]["port"], e["bridge"]["name"]), ("6.6.6.6", 1192, "USA 3"))
        self.assertEqual(e["bridge"]["last_ok_at"], T0 + 180)
        self.assertNotIn("last_ip", e)                       # the exit IP part is untouched

    def test_events_and_retention_60_days(self):
        ip_history.record_bridge_event(1019, "on", now=T0)
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5", now=T0)
        ip_history.record_bridge_event(1019, "off", now=T0 + DAY)
        hist = ip_history.bridge_history(1019, now=T0 + DAY)
        self.assertEqual(hist[0].get("event"), "off")                               # newest first
        self.assertEqual(sorted(h.get("event", "check") for h in hist), ["check", "off", "on"])
        self.assertEqual(ip_history.bridge_last(1019)["last_ip"], "5.5.5.5")        # off keeps it
        # 62 days later everything older than 60 days is gone with the next write
        ip_history.record_bridge_event(1019, "on", now=T0 + 62 * DAY)
        e = ip_history.entry(1019)
        self.assertEqual(e["bridge_records"], [])
        self.assertEqual([ev["event"] for ev in e["bridge_events"]], ["on"])
        self.assertEqual(ip_history.bridge_last(1019)["last_ip"], "5.5.5.5")        # the last IP stays


class BridgeSetupGuiTest(_Base):
    def setUp(self):
        super().setUp()
        self.b1 = self.add_proxy(1191, "SWEDEN 3", system=False)
        self.b2 = self.add_proxy(1192, "USA 3", system=False)
        for b in (self.b1, self.b2):
            b.cfg["bridge"] = True
            b.running, b.healthy = True, True
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.node.cfg["on_bridge"] = True
        ip_history.STORE_FILE.write_text(json.dumps(ip_history.empty()), encoding="utf-8")   # a clean history
        ip_history.reload()

    def _labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]

    def test_choice_puts_the_bridge_first_strict_goes_direct(self):
        n = self.node
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")
        with mock.patch.object(n, "restart") as restart:
            self.assertTrue(n.set_bridge_choice(1192))
            restart.assert_not_called()                                 # stopped: nothing to restart
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1192")
        self.assertEqual((n.get_config()["bridge_pref"], n.get_config()["bridge_strict"]), (1192, False))
        # the chosen bridge failed: the others follow (not strict) ...
        n._bridge_failed = {1192}
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")
        # ... strict: straight to direct
        n.set_bridge_choice(1192, strict=True)
        n._bridge_failed = {1192}
        self.assertNotIn("bridgeVia", n._runtime_cfg())
        self.assertTrue(n._bridge_direct)
        # auto again removes the choice from the config
        self.assertTrue(n.set_bridge_choice(None))
        self.assertNotIn("bridge_pref", n.get_config())
        self.assertFalse(n.set_bridge_choice(None))                       # unchanged
        events = [ev["event"] for ev in ip_history.entry(1019)["bridge_events"]]
        self.assertEqual(events, ["choice", "choice", "choice"])

    def test_running_proxy_restarts_through_the_chosen_bridge(self):
        n = self.node
        n.running = True
        with mock.patch.object(n, "restart") as restart:
            n.set_bridge_choice(1192)
        restart.assert_called_once_with(blocking=False)

    def test_menus_have_bridge_setup_and_check_ip_bridge_only_for_on_bridge(self):
        captured = []
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda m, *a: captured.append(m)):
            self.app._open_card_context_menu(self.node, 0, 0)
            self.app._open_card_context_menu(self.b1, 0, 0)
        on_bridge, plain = (self._labels(m) for m in captured)
        self.assertIn(f"🌉 {gui.t('ctx_bridge_setup')}", on_bridge)
        self.assertIn(f"🌐🌉 {gui.t('ctx_check_ip_bridge')}", on_bridge)
        self.assertIn(f"🌐 {gui.t('ctx_check_ip')}", on_bridge)               # the plain one stays
        self.assertNotIn(f"🌉 {gui.t('ctx_bridge_setup')}", plain)           # a bridge is not On-Bridge

    def test_profile_card_menu_has_bridge_setup_of_the_pinned_node(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        sp.save(d)
        dlg = self.dialogs()                               # the menu of mod "profiles" (mods/profiles/dialogs.py)
        labels = self._labels(dlg._context_menu(5, self.node_list(), 0, 0))
        self.assertIn(f"🌉 {gui.t('ctx_bridge_setup')}", labels)
        self.assertIn(f"🌐🌉 {gui.t('ctx_check_ip_bridge')}", labels)
        self.node.cfg["on_bridge"] = False
        self.assertNotIn(f"🌉 {gui.t('ctx_bridge_setup')}", self._labels(dlg._context_menu(5, self.node_list(), 0, 0)))

    def test_modal_lists_bridges_and_saves_the_choice(self):
        dlg = self.app.open_bridge_setup(self.node, show=False)
        try:
            self.assertEqual(set(dlg.radios), {"auto", "1191", "1192"})
            self.assertEqual(dlg.choice_var.get(), "auto")
            self.assertEqual(str(dlg.strict_check.cget("state")), "disabled")    # no strict for auto
            dlg.choice_var.set("1192")
            self.assertEqual(str(dlg.strict_check.cget("state")), "normal")
            dlg.strict_var.set(True)
            self.assertEqual(dlg.selected(), (1192, True))
            dlg.save()
        finally:
            try:
                dlg.destroy()
            except Exception:
                pass
        self.assertEqual(self.node.bridge_choice(), (1192, True))
        dlg = self.app.open_bridge_setup(self.node, show=False)
        self.assertEqual((dlg.choice_var.get(), dlg.strict_var.get()), ("1192", True))
        dlg.destroy()
        self.assertIsNone(self.app.open_bridge_setup(self.b1, show=False))       # bridges have no setup

    def test_check_ip_bridge_records_bridge_ip_and_turns_icon_green(self):
        n = self.node
        n.running = True
        n._runtime_cfg()                                                     # picks :1191
        self.assertEqual(gui.bridge_color_of(n), gui.C["muted"])
        geo = {"ip": "5.5.5.5", "country": "Sweden", "flag": "🇸🇪", "verified": True}
        with mock.patch.object(gui.geo_ip, "fetch_geo_via_socks", return_value=geo) as fetch, \
             mock.patch.object(gui, "submit_background", lambda fn, *a: fn(*a)), \
             mock.patch.object(n, "_dispatch_ui", lambda fn: fn()), \
             mock.patch.object(gui.ProxyInstance, "check_geo_now", autospec=True,
                               side_effect=lambda self_, with_bridge=None: with_bridge and self_.check_bridge_ip_now()):
            self.assertEqual(self.app._check_ip_many([n], with_bridge=True), 1)
        fetch.assert_called_once_with("127.0.0.1", 1191)
        self.assertEqual(gui.bridge_color_of(n), gui.C["green"])
        v = n.bridge_view()
        self.assertEqual((v["ip"], v["via"], v["checked_port"], v["checked_name"]), ("5.5.5.5", 1191, 1191, "SWEDEN 3"))
        self.assertIn("5.5.5.5", n.bridge_summary())
        self.assertTrue(n.bridge_summary().startswith(":1191"))
        # the card model carries the bridge part
        m = self.app._card_model(n, self.app.instances.index(n), None)
        self.assertEqual(m.bridge, gui.C["green"])
        self.assertIn("5.5.5.5", m.bridge_text)
        self.assertIsNotNone(m.on_bridge_click)
        self.assertIsNone(self.app._card_model(self.b1, self.app.instances.index(self.b1), None).bridge)
        # a stop: gray again, the last bridge IP is still shown
        n.running = False
        self.assertEqual(gui.bridge_color_of(n), gui.C["muted"])
        self.assertIn("5.5.5.5", n.bridge_summary())
        # On-Bridge off keeps the history
        with mock.patch.object(n, "restart"):
            n.set_on_bridge(False)
        self.assertEqual(ip_history.bridge_last(1019)["last_ip"], "5.5.5.5")
        self.assertEqual(ip_history.entry(1019)["bridge_events"][-1]["event"], "off")

    def test_plain_check_ip_does_not_check_the_bridge(self):
        n = self.node
        n.running = True
        n._runtime_cfg()
        with mock.patch.object(gui.ProxyInstance, "check_geo_now", autospec=True) as geo:
            self.app._check_ip_many([n])
        self.assertEqual(geo.call_args.kwargs, {"with_bridge": False})

    def test_bridge_check_without_a_bridge_in_use_does_nothing(self):
        n = self.node
        n.running = False
        with mock.patch.object(gui.geo_ip, "fetch_geo_via_socks") as fetch:
            self.assertFalse(n.check_bridge_ip_now())
        fetch.assert_not_called()

    def test_node_list_gives_the_mod_the_bridge_part_and_checks(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        sp.save(d)
        n = self.node
        n.running = True
        n._runtime_cfg()
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5", bridge_name="SWEDEN 3")
        node = next(x for x in self._command("NODE_LIST")["nodes"] if x["port"] == 1019)
        self.assertTrue(node["on_bridge"])
        self.assertEqual((node["bridge"]["ip"], node["bridge"]["via"], node["bridge"]["confirmed"]),
                         ("5.5.5.5", 1191, False))
        # the mod answers GET_SYSTEM_PROFILES with the same part (external scripts see the old shape)
        r = json.loads(self.dialogs().store.handle_ipc("GET_SYSTEM_PROFILES"))
        self.assertEqual(r["profiles"][0]["node"]["bridge"]["ip"], "5.5.5.5")
        with mock.patch.object(self.app, "_check_ip_many") as check:
            self.assertTrue(self._command("NODE_CHECK_IP", "1019", "bridge")["ok"])
            self.assertTrue(self._command("NODE_CHECK_IP", "1019")["ok"])
        self.assertEqual([c.kwargs for c in check.call_args_list], [{"with_bridge": True}, {"with_bridge": False}])
        n.cfg["on_bridge"] = False
        self.assertEqual(self._command("NODE_CHECK_IP", "1019", "bridge")["error"], "node is not On-Bridge")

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

    def test_ipc_node_set_on_bridge_by_service_name(self):
        """Stage 2 (On-Bridge via chains): NODE_SET_ON_BRIDGE - the SystemProfile card's item - makes / removes the
        node's service chain; nothing restarts here (the mod chains moves the node)."""
        n = self.node
        n.cfg["on_bridge"] = False
        n.cfg["sid"], self.b1.cfg["sid"], self.b2.cfg["sid"] = "Proxy-237", "Proxy-121", "Proxy-122"
        n.running = True
        with mock.patch.object(n, "restart") as restart, \
                mock.patch.object(gui.mod_host, "send_control", return_value="OK"):
            r = self._command("NODE_SET_ON_BRIDGE", "Proxy-237", "1")
            self.assertTrue(r["ok"], r)
            self.assertEqual((r["on_bridge"], r["restarting"]), (True, False))
            self.assertTrue(r["chain"].startswith("chain-"))
            r = self._command("NODE_SET_ON_BRIDGE", "Proxy-237", "1")
            self.assertEqual((r["ok"], r["on_bridge"]), (True, True))      # already on: the same chain
            restart.assert_not_called()
            self.assertTrue(n.has_onbridge_chain())
            r = self._command("NODE_SET_ON_BRIDGE", "Proxy-237", "0")
            self.assertEqual((r["ok"], r["on_bridge"]), (True, False))
        self.assertFalse(n.has_onbridge_chain())
        self.assertFalse(n.get_config().get("on_bridge"))
        bad = lambda *a: self._command("NODE_SET_ON_BRIDGE", *a)
        self.assertEqual(bad("Proxy-999", "1")["error"], "no such node")
        self.assertEqual(bad("Proxy-121", "1")["error"], "node is a bridge")
        self.assertEqual(bad("Proxy-237", "yes")["error"], "bad arguments")
        self.assertEqual(bad("Proxy-237")["error"], "bad arguments")
        self.b2.cfg["sid"] = "Proxy-237"
        self.assertEqual(bad("Proxy-237", "0")["error"], "sid is not unique")

    def test_node_started_before_the_bridges_goes_back_to_a_bridge(self):
        """03.11.2026: after the GUI start an On-Bridge node came up before any bridge, went direct and stayed
        direct (Proxy-237, Proxy-6). Now the first bridge that is up takes it back; a node whose bridges
        failed it stays direct (15)."""
        n = self.node
        for b in (self.b1, self.b2):
            b.running, b.healthy = False, False                 # bridges not started yet
        n.running = True
        self.assertNotIn("bridgeVia", n._runtime_cfg())
        self.assertTrue(n._bridge_direct and n._bridge_direct_wait)
        with mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            self.assertEqual(self.app._on_bridge_up(self.b1), 0)          # b1 not up yet: nothing
            self.b1.running, self.b1.healthy = True, True
            self.assertEqual(self.app._on_bridge_up(self.b1), 1)
            restart.assert_called_once_with([n])
        self.assertFalse(n._bridge_direct)
        self.assertEqual(n._runtime_cfg()["bridgeVia"], "127.0.0.1:1191")
        # bridges failed this node -> direct by decision, no way back on a bridge coming up
        n._bridge_failed = {1191, 1192}
        n._runtime_cfg()
        self.assertTrue(n._bridge_direct)
        self.assertFalse(n._bridge_direct_wait)
        with mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            self.assertEqual(self.app._on_bridge_up(self.b1), 0)
            restart.assert_not_called()

    def test_node_still_starting_is_retried_later(self):
        n = self.node
        for b in (self.b1, self.b2):
            b.running, b.healthy = False, False
        n.running = True
        n._runtime_cfg()
        self.b1.running, self.b1.healthy = True, True
        n.is_transitioning = True
        with mock.patch.object(self.app, "restart_proxies_throttled") as restart,                 mock.patch.object(self.app, "after") as after:
            self.assertEqual(self.app._on_bridge_up(self.b1), 0)
            restart.assert_not_called()
            after.assert_called_once()                           # tried again a bit later
        self.assertTrue(n._bridge_direct_wait)

    def test_ip_history_dialog_shows_bridge_rows(self):
        ip_history.record(1019, True, "9.9.9.9", "Germany")
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5", "Sweden", bridge_name="SWEDEN 3")
        ip_history.record_bridge_event(1019, "off")
        dlg = gui.IpHistoryDialog(self.app, self.node, show=False)
        try:
            results = [r[3] for r in dlg.rows]
            self.assertIn("✓", results)
            self.assertIn("🌉✓", results)
            self.assertTrue(any(gui.t("ip_bridge_event_off") in r[5] for r in dlg.rows))
        finally:
            dlg.destroy()

    def test_bridge_history_travels_in_backups_and_restores(self):
        import backup_manager
        import tempfile
        ip_history.record_bridge(1019, True, 1191, "5.5.5.5")
        ip_history.record_bridge_event(1019, "off")
        with zipfile.ZipFile(__import__("io").BytesIO(backup_manager.create_backup_archive())) as zf:
            data = json.loads(zf.read("ip_history.json"))
        self.assertEqual(data["proxies"]["1019"]["bridge"]["last_ip"], "5.5.5.5")
        out = Path(tempfile.mkdtemp())
        hbak = backup_manager.export_encrypted_backup("Pwd-12345!", out)
        ip_history.STORE_FILE.write_text(json.dumps(ip_history.empty()), encoding="utf-8")
        ip_history.reload()
        self.assertEqual(ip_history.bridge_last(1019), {})
        backup_manager.restore_encrypted_backup(hbak, "Pwd-12345!")
        self.assertEqual(ip_history.bridge_last(1019)["last_ip"], "5.5.5.5")
        self.assertEqual(ip_history.entry(1019)["bridge_events"][-1]["event"], "off")


class ConsoleBridgeTest(unittest.TestCase):
    NODE = {"name": "SystemProxy5", "running": True, "healthy": True, "ip": "", "ip_shown": "9.9.9.9",
            "ip_at": T0, "ip_confirmed": False, "country": "Germany", "on_bridge": True,
            "bridge": {"via": 1191, "ip": "5.5.5.5", "at": T0, "port": 1191, "name": "SWEDEN 3",
                       "confirmed": True, "direct": False, "summary": ":1191 · 5.5.5.5 · 01.09.26 10:00"}}

    def test_row_carries_ip_and_bridge(self):
        row = pc.row_of({"id": 5, "logical": 1, "pinned_port": 1019, "node": self.NODE}, live=True)
        self.assertEqual(row["ip"], "9.9.9.9")                      # last confirmed when none checked now
        self.assertTrue(row["on_bridge"])
        self.assertTrue(row["bridge"]["confirmed"])
        self.assertEqual(pc.bridge_line(row), ":1191 · 5.5.5.5 · 01.09.26 10:00")
        plain = pc.row_of({"id": 6, "logical": 2, "pinned_port": 1020,
                           "node": dict(self.NODE, on_bridge=False)}, live=True)
        self.assertIsNone(plain["bridge"])

    def test_check_ip_commands(self):
        host = mock.MagicMock()
        host.node_check_ip.return_value = {"ok": True}
        data = {"version": 1, "profiles": [{"id": 5, "logical": 1, "name": "", "pinned_port": 1019}]}
        load = lambda: data
        self.assertEqual(pc.check_ip(5, True, host=host, load=load), "")
        self.assertEqual(pc.check_ip(5, False, host=host, load=load), "")
        self.assertEqual([c.args for c in host.node_check_ip.call_args_list], [(1019, True), (1019, False)])
        host.node_check_ip.return_value = None                     # the host is down
        self.assertEqual(pc.check_ip(5, True, host=host, load=load), "vless2socks не запущен")


if __name__ == "__main__":
    unittest.main()
