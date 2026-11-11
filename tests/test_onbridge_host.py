"""On-Bridge via chains, the host side (stage 2, build/onbridge_chains_brief.md "Хост gui.py"): NODE_LIST "bridge",
the card menu "⛓ On-Bridge через цепочку" (the node's service chain in settings "chains", REFRESH to the mod chains
in a background thread - never chains_model.notify from the GUI thread), the bridge setup window (onbridge_dialog),
the card badge, the selection menu, NODE_SET_ON_BRIDGE / NODE_BRIDGE_SETUP of the SystemProfile card, the topology
line, Check IP + bridge, the proxy tab flag, the move of the classic On-Bridge (menu + IPC ONBRIDGE_MIGRATE)."""

import json
import shutil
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

import chains_model
import gui
import mod_host
import onbridge_dialog
import onbridge_migrate
import settings_manager
from vless2socks import ipc_server
from tests.gui_base import _Base

VLESS = "vless://11111111-2222-3333-4444-555555555555@nl.example:443?type=tcp&security=tls#t"


class _OnBridgeBase(_Base):
    def setUp(self):
        super().setUp()
        gui.onbridge_reset_cache()
        self.b1 = self.add_proxy(1191, "SWEDEN 3", system=False)
        self.b2 = self.add_proxy(1192, "USA 3", system=False)
        for n, b in enumerate((self.b1, self.b2), start=1):
            b.cfg.update(bridge=True, sid=f"Proxy-{n}", url=VLESS)
            b.running, b.healthy = True, True
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.node.cfg.update(sid="Proxy-5", url=VLESS)
        self.sent = []                                   # (thread is main, mod id, line)
        self.send = mock.patch.object(gui.mod_host, "send_control", side_effect=self._send)
        self.send.start()
        self.answer = "OK"
        # the host must never call chains_model.notify (from the GUI thread it sends IPC to this very host)
        self.notify = mock.patch.object(chains_model, "notify", side_effect=AssertionError("notify from the host"))
        self.notify.start()

    def tearDown(self):
        self.notify.stop()
        self.send.stop()
        gui.onbridge_reset_cache()
        super().tearDown()

    def _send(self, m, line, timeout=1.0):
        self.sent.append((threading.current_thread() is threading.main_thread(), m.id, line))
        return self.answer

    def pump(self, until=lambda: False, seconds=3.0):
        """Run the GUI thread's queue until `until()` or the time is up (the background REFRESH)."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            while self.app.from_threads:
                func, fargs = self.app.from_threads.pop(0)
                func(*fargs)
            self.app.update()
            if until():
                return True
            time.sleep(0.01)
        return until()

    def chains(self):
        return chains_model.load()

    def command(self, name, *args):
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

    def menu_labels(self, menu):
        return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]

    def menu_index(self, menu, label):
        return next(i for i in range(menu.index("end") + 1)
                    if menu.type(i) != "separator" and menu.entrycget(i, "label") == label)

    def card_menu(self, inst):
        with mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_card_context_menu(inst, 0, 0)
        return self.app._card_context_menu


class NodeListTest(_OnBridgeBase):
    def test_bridge_flag_and_service_chain_in_node_list(self):
        d = {n["sid"]: n for n in self.node_list()}
        self.assertIs(d["Proxy-1"]["bridge"], True)
        self.assertIs(d["Proxy-5"]["bridge"], False)
        self.assertIsNone(d["Proxy-5"]["onbridge_chain"])
        self.app._onbridge_set_many([self.node], True)
        d = {n["sid"]: n for n in self.node_list()}
        cid = self.node.onbridge_chain()["id"]
        self.assertEqual(d["Proxy-5"]["onbridge_chain"], cid)
        self.assertTrue(d["Proxy-5"]["on_bridge"])          # the SystemProfile card ticks its On-Bridge item by it


class CardMenuTest(_OnBridgeBase):
    def test_on_makes_the_service_chain_and_refreshes_the_mod_in_the_background(self):
        self.node.cfg.update(on_bridge=True, bridge_pref=1192)          # classic On-Bridge with USA 3 chosen
        menu = self.card_menu(self.node)
        labels = self.menu_labels(menu)
        self.assertIn(f"⛓ {gui.t('ctx_onbridge_chain')}", labels)
        self.assertNotIn(f"↪ {gui.t('ctx_on_bridge')}", labels)       # the classic item is not offered
        self.assertIn(f"⛓ {gui.t('onbridge_migrate_btn', n=1)}", labels)   # still classic: the move is offered
        saved = self.app.saved
        menu.invoke(self.menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}"))
        chain = chains_model.onbridge_chain(self.chains(), "Proxy-5")
        self.assertIsNotNone(chain)
        self.assertEqual(chain["name"], "On-Bridge · SystemProxy5")
        self.assertEqual((chain["hops"][0]["ref"], chain["hops"][0]["pref"]), ("Proxy-2", "Proxy-2"))
        self.assertEqual(chain["hops"][1]["ref"], "Proxy-5")
        self.assertFalse(self.node.is_on_bridge())                   # the classic route is replaced ...
        self.assertEqual(self.node.cfg["bridge_pref"], 1192)          # ... its choice kept for a roll back
        self.assertGreater(self.app.saved, saved)
        self.assertTrue(self.pump(lambda: self.sent))
        self.assertEqual(self.sent, [(False, "chains", "REFRESH")])   # not from the GUI thread
        # the card: badge with the bridge now, the menu ticked, the classic move no longer offered for it
        badges = [b[0] for b in self.app._card_model(self.node, 0, None).badges]
        self.assertIn(" ⛓ On-Bridge · USA 3 :1192 ", badges)
        menu = self.card_menu(self.node)
        idx = self.menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}")
        self.assertTrue(menu._vars[1].get())
        self.assertNotIn(f"⛓ {gui.t('onbridge_migrate_btn', n=0)}", self.menu_labels(menu))
        self.assertEqual(str(menu.entrycget(idx, "state")), "normal")

    def test_off_removes_it_and_a_silent_mod_leaves_the_bridge_port_here(self):
        self.app._onbridge_set_many([self.node], True)
        cid = self.node.onbridge_chain()["id"]
        self.node.cfg["chain_bridge"] = {"chain": cid, "port": 2003}      # the mod applied it
        self.assertTrue(self.pump(lambda: self.sent))
        self.answer = None                                               # the mod does not answer now
        with mock.patch.object(self.node, "restart"):
            menu = self.card_menu(self.node)
            menu.invoke(self.menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}"))
            self.assertIsNone(chains_model.onbridge_chain(self.chains(), "Proxy-5"))
            self.assertTrue(self.pump(lambda: not self.node.rides_chain()))
        self.assertNotIn("chain_bridge", self.node.cfg)

    def test_answering_mod_clears_the_bridge_port_itself(self):
        self.app._onbridge_set_many([self.node], True)
        cid = self.node.onbridge_chain()["id"]
        self.node.cfg["chain_bridge"] = {"chain": cid, "port": 2003}
        self.app._onbridge_set_many([self.node], False)
        self.assertTrue(self.pump(lambda: len(self.sent) == 2))
        self.pump(seconds=0.2)
        self.assertTrue(self.node.rides_chain())                          # the Watcher of the mod does it

    def test_bridge_cannot_and_awg_gets_the_reason(self):
        menu = self.card_menu(self.b1)
        idx = self.menu_index(menu, f"⛓ {gui.t('ctx_onbridge_chain')}")
        self.assertEqual(str(menu.entrycget(idx, "state")), "disabled")
        res = self.app._onbridge_set_many([self.b1], True)
        self.assertEqual((res["changed"], res["errors"]), ([], []))
        awg = self.add_proxy(1400, "awg-1", system=False)
        awg.cfg.update(sid="Proxy-9", url="openvpn://x")
        res = self.app._onbridge_set_many([awg], True)
        self.assertEqual(res["changed"], [])
        self.assertIn("OpenVPN", res["errors"][0][1])
        self.assertIsNone(chains_model.onbridge_chain(self.chains(), "Proxy-9"))
        nosid = self.add_proxy(1401, "nosid", system=False)
        self.assertTrue(self.app._onbridge_set_many([nosid], True)["errors"])
        self.assertEqual(self.sent, [])                                   # nothing saved: no REFRESH

    def test_no_bridges_at_all(self):
        for b in (self.b1, self.b2):
            b.cfg["bridge"] = False
        res = self.app._onbridge_set_many([self.node], True)
        self.assertEqual(res["changed"], [])
        self.assertIn("Bridge", res["errors"][0][1])

    def test_mod_not_installed_is_logged(self):
        logs = []
        with mock.patch.object(self.app, "_installed_mod", return_value=None), \
                mock.patch.object(self.app, "_log", side_effect=logs.append):
            self.app._onbridge_set_many([self.node], True)
        self.assertTrue(any(gui.t("chains_mod_missing") in x for x in logs), logs)
        self.assertTrue(self.node.has_onbridge_chain())

    def test_selection_menu_switches_many(self):
        free = self.add_proxy(1180, "free", system=False)
        free.cfg.update(sid="Proxy-7", url=VLESS)
        with mock.patch.object(self.app, "selected_proxies", return_value=[self.node, free, self.b1]), \
                mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_bulk_group_menu(self.app.bulk_group_btn)
        menu = [w for w in self.app.winfo_children() if isinstance(w, gui.tk.Menu)][-1]
        labels = self.menu_labels(menu)
        on = f"⛓ {gui.t('ctx_onbridge_chain_on_many', n=3)}"
        off = f"⛓ {gui.t('ctx_onbridge_chain_off_many', n=3)}"
        self.assertIn(on, labels)
        self.assertIn(off, labels)
        self.assertNotIn(f"↪ {gui.t('ctx_on_bridge_on_many', n=3)}", labels)
        menu.invoke(self.menu_index(menu, on))
        self.assertTrue(self.node.has_onbridge_chain() and free.has_onbridge_chain())
        self.assertFalse(self.b1.has_onbridge_chain())                    # a bridge is skipped
        menu.invoke(self.menu_index(menu, off))
        self.assertFalse(self.node.has_onbridge_chain() or free.has_onbridge_chain())


class BridgeSetupTest(_OnBridgeBase):
    def setUp(self):
        super().setUp()
        self.app._onbridge_set_many([self.node], True)
        self.cid = self.node.onbridge_chain()["id"]

    def test_click_on_the_bridge_part_and_menu_open_the_new_window(self):
        click = self.app._bridge_click_of(self.node)
        self.assertIsNotNone(click)
        with mock.patch.object(self.app, "_onbridge_open_dialog") as dlg:
            click()
            dlg.assert_called_once_with(self.node)
        menu = self.card_menu(self.node)
        with mock.patch.object(self.app, "_onbridge_open_dialog") as dlg:
            menu.invoke(self.menu_index(menu, f"🌉 {gui.t('ctx_bridge_setup')}"))
            dlg.assert_called_once()
        d = self.app.open_bridge_setup(self.node, show=False)
        self.assertIsInstance(d, onbridge_dialog.OnBridgeDialog)
        self.assertNotIsInstance(d, gui.BridgeSetupDialog)
        d.destroy()

    def test_node_bridge_setup_of_the_profile_card(self):
        with mock.patch.object(self.app, "_do_show", create=True), \
                mock.patch.object(self.app, "_onbridge_open_dialog") as dlg:
            r = self.command("NODE_BRIDGE_SETUP", "1019")
        self.assertTrue(r["ok"], r)
        dlg.assert_called_once_with(self.node, show=True)

    def test_window_pool_pref_and_save(self):
        d = self.app._onbridge_open_dialog(self.node, show=False)
        self.assertEqual(list(d.pool_vars), ["Proxy-1", "Proxy-2"])
        self.assertTrue(all(v.get() for v in d.pool_vars.values()))
        self.assertEqual(d.pref_var.get(), "")
        self.assertIn(gui.t("onbridge_now_mark"), d.radios["Proxy-1"].cget("text"))   # the bridge now
        d.pref_var.set("Proxy-2")
        d.pool_vars["Proxy-1"].set(False)
        d._on_pool("Proxy-1")
        self.assertEqual(d.selected(), ("Proxy-2", ["Proxy-1"]))
        d.pool_vars["Proxy-2"].set(False)                # the preferred one unticked -> auto
        d._on_pool("Proxy-2")
        self.assertEqual(d.pref_var.get(), "")
        self.assertEqual(str(d.btn_save.cget("state")), "disabled")      # nothing left in the pool
        self.assertFalse(d.save())
        d.pref_var.set("Proxy-2")                        # preferring it ticks it again
        self.assertTrue(d.pool_vars["Proxy-2"].get())
        self.assertEqual(str(d.btn_save.cget("state")), "normal")
        self.assertTrue(d.save())
        hop1 = chains_model.onbridge_chain(self.chains(), "Proxy-5")["hops"][0]
        self.assertEqual((hop1["pref"], hop1["pool_exclude"], hop1["ref"]), ("Proxy-2", ["Proxy-1"], "Proxy-2"))
        self.assertTrue(self.pump(lambda: len(self.sent) == 2))          # REFRESH after the save too
        self.assertIn(" ⛓ On-Bridge · USA 3 :1192 ", [b[0] for b in self.app._card_model(self.node, 0, None).badges])

    def test_advanced_opens_the_chain_in_the_mod(self):
        d = self.app._onbridge_open_dialog(self.node, show=False)
        with mock.patch.object(self.app, "open_chains_mod") as open_mod:
            d.advanced()
        open_mod.assert_called_once_with(self.cid)

    def test_window_render(self):
        """The window drawn off screen (no focus): it fits its content."""
        d = self.app._onbridge_open_dialog(self.node, show=False)
        d.update_idletasks()
        self.assertGreater(d.winfo_reqwidth(), 250)
        self.assertGreater(d.winfo_reqheight(), 150)
        d.destroy()

    def test_badge_click_opens_the_setup(self):
        m = self.app._card_model(self.node, 0, None)
        idx = next(i for i, b in enumerate(m.badges) if b[0].startswith(" ⛓ On-Bridge"))
        with mock.patch.object(self.app, "_onbridge_open_dialog") as dlg:
            m.badge_clicks[idx]()
        dlg.assert_called_once_with(self.node)

    def test_new_bridge_refreshes_the_mod(self):
        self.pump(lambda: self.sent)
        self.sent.clear()
        free = self.add_proxy(1193, "USA 4", system=False)
        free.cfg["sid"] = "Proxy-8"
        free.set_bridge_node(True)
        self.assertTrue(self.pump(lambda: self.sent))
        self.assertEqual(self.sent[0][1:], ("chains", "REFRESH"))
        d = self.app._onbridge_open_dialog(self.node, show=False)
        self.assertIn("Proxy-8", d.pool_vars)                              # in the pool by itself
        d.destroy()


class OverviewTest(_OnBridgeBase):
    def test_topology_counts_the_service_chains(self):
        self.node.cfg["on_bridge"] = True
        row = self.app._topology_row()
        self.assertIn(gui.t("topo_bridge_via", n=0), row.stages[1][1])
        self.app._onbridge_set_many([self.node], True)
        row = self.app._topology_row()
        self.assertIn(gui.t("topo_bridge_via", n=1), row.stages[1][1])
        self.assertIsNone(row.button)

    def test_profile_card_node_line(self):
        self.app._onbridge_set_many([self.node], True)
        part = self.app._node_card_part(1019)
        self.assertIn("SystemProxy5 :1019 · ⛓ On-Bridge · SWEDEN 3 :1191", part["ports"])
        self.assertIsNotNone(part["on_bridge_click"])

    def test_check_ip_bridge_names_the_bridge_of_the_chain(self):
        self.app._onbridge_set_many([self.node], True)
        cid = self.node.onbridge_chain()["id"]
        self.node.cfg["chain_bridge"] = {"chain": cid, "port": 2003}
        self.node.running = True
        self.node._bridge_port = 2003
        menu = self.card_menu(self.node)
        self.assertIn(f"🌐🌉 {gui.t('ctx_check_ip_bridge')}", self.menu_labels(menu))
        with mock.patch.object(gui, "submit_background", side_effect=lambda fn, *a: fn(*a)), \
                mock.patch.object(gui.geo_ip, "fetch_geo_via_socks",
                                  return_value={"verified": True, "ip": "5.6.7.8", "country": "SE", "flag": ""}) as geo, \
                mock.patch.object(gui.ip_history, "record_bridge") as rec, \
                mock.patch.object(self.node, "_dispatch_ui"), mock.patch.object(self.node, "_safe_log"):
            self.assertTrue(self.node.check_bridge_ip_now())
        # SPEC 15.7: the chain's bridge port reaches only the node's server - the bridge IP is fetched through the
        # own socket of hop 1 (the bridge SWEDEN 3 :1191), recorded under the bridge port the node rides
        geo.assert_called_once_with("127.0.0.1", 1191)
        self.assertEqual(rec.call_args.args[2], 2003)
        self.assertEqual(rec.call_args.kwargs["bridge_name"], "⛓ On-Bridge · SWEDEN 3 :1191")

    def test_check_ip_bridge_not_through_the_closed_bridge_port(self):
        """SPEC 15.7: hop 1 of the chain is not running - no socket to check through; the closed bridge port of the
        chain is never used for it."""
        self.app._onbridge_set_many([self.node], True)
        cid = self.node.onbridge_chain()["id"]
        self.node.cfg["chain_bridge"] = {"chain": cid, "port": 2003}
        self.node.running = True
        self.node._bridge_port = 2003
        with mock.patch.object(gui, "chain_bridge_measure_port", return_value=None), \
                mock.patch.object(gui.geo_ip, "fetch_geo_via_socks") as geo, \
                mock.patch.object(self.node, "_log"):
            self.assertFalse(self.node.check_bridge_ip_now())
        geo.assert_not_called()

    def test_proxy_tab_flag(self):
        self.node.onbridge_chain_var = gui.tk.BooleanVar(master=self.app, value=False)
        self.app._onbridge_set_many([self.node], True)
        self.assertTrue(self.node.onbridge_chain_var.get())
        self.app._onbridge_set_many([self.node], False)
        self.assertFalse(self.node.onbridge_chain_var.get())
        self.assertTrue(gui.t("lbl_onbridge_chain"))


class SystemProfileTest(_OnBridgeBase):
    def test_node_set_on_bridge_makes_the_chain(self):
        r = self.command("NODE_SET_ON_BRIDGE", "Proxy-5", "1")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["on_bridge"], r["restarting"]), (True, False))
        self.assertEqual(r["chain"], self.node.onbridge_chain()["id"])
        self.assertEqual(self.command("NODE_SET_ON_BRIDGE", "Proxy-1", "1")["error"], "node is a bridge")
        r = self.command("NODE_SET_ON_BRIDGE", "Proxy-5", "0")
        self.assertEqual((r["ok"], r["on_bridge"], r["chain"]), (True, False, ""))


class MigrateTest(_OnBridgeBase):
    def setUp(self):
        super().setUp()
        self.tmp2 = Path(tempfile.mkdtemp(prefix="vless_onbridge_mig_"))
        self.inst_file = self.tmp2 / "instances.json"
        self.inst_file.write_text("[]", encoding="utf-8")
        settings_manager.set_setting("x", 1)
        self.p = [mock.patch.object(gui, "INSTANCES_FILE", self.inst_file),
                  mock.patch.object(onbridge_migrate, "BACKUP_ROOT", self.tmp2 / "backups")]
        for p in self.p:
            p.start()
        self.node.cfg.update(on_bridge=True, bridge_pref=1192, bridge_strict=True)
        self.other = self.add_proxy(1020, "other")
        self.other.cfg.update(sid="Proxy-6", url=VLESS, on_bridge=True)
        self.awg = self.add_proxy(1400, "awg-1", system=False)
        self.awg.cfg.update(sid="Proxy-9", url="openvpn://x", on_bridge=True)

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        shutil.rmtree(self.tmp2, ignore_errors=True)
        super().tearDown()

    def test_confirmation_window_then_move(self):
        d = self.app._onbridge_migrate_flow(show=False)
        self.assertIsInstance(d, onbridge_dialog.MigrateDialog)
        self.assertEqual(len(d.rows), 3)
        self.assertIn("USA 3", d.rows[0])                               # the classic choice -> first bridge
        self.assertIn("OpenVPN", d.rows[2])
        self.assertEqual(d.btn_go.cget("text"), gui.t("onbridge_migrate_btn_go", n=2))
        self.assertEqual(self.app.saved, 0)
        with mock.patch.object(self.node, "restart") as r1, mock.patch.object(self.other, "restart") as r2:
            self.assertTrue(d.confirm())
            r1.assert_not_called()
            r2.assert_not_called()                                       # nothing restarts here
        self.assertEqual(self.app.saved, 1)                                # instances.json via save_all
        self.assertFalse(self.node.is_on_bridge() or self.other.is_on_bridge())
        self.assertTrue(self.node.cfg.get("on_bridge_migrated"))
        self.assertEqual(self.node.cfg["bridge_pref"], 1192)                # kept for a roll back
        self.assertTrue(self.awg.is_on_bridge())                           # skipped
        data = self.chains()
        self.assertEqual(chains_model.onbridge_chain(data, "Proxy-5")["hops"][0]["pref"], "Proxy-2")
        self.assertIsNotNone(chains_model.onbridge_chain(data, "Proxy-6"))
        backups = list((self.tmp2 / "backups").iterdir())
        self.assertEqual(len(backups), 1)
        self.assertTrue((backups[0] / "instances.json").is_file())
        self.assertTrue(self.pump(lambda: self.sent))
        self.assertEqual(self.app._onbridge_classic_count(), 1)             # only the OpenVPN one is left

    def test_cancel_moves_nothing(self):
        d = self.app._onbridge_migrate_flow(show=False)
        d.destroy()
        self.assertTrue(self.node.is_on_bridge())
        self.assertEqual(self.chains()["chains"], [])
        self.assertFalse((self.tmp2 / "backups").exists())

    def test_ipc_dry_run_then_move(self):
        self.assertIn("ONBRIDGE_MIGRATE", ipc_server.COMMANDS_WITH_ARGS)
        self.assertIn("ONBRIDGE_MIGRATE", mod_host.HOST_IPC_COMMANDS)
        r = self.command("ONBRIDGE_MIGRATE", "--dry-run")
        self.assertTrue(r["ok"] and r["dry_run"], r)
        self.assertEqual((r["chain"], r["skip"]), (2, 1))
        self.assertTrue(self.node.is_on_bridge())
        self.assertEqual(self.chains()["chains"], [])
        self.assertEqual(self.command("ONBRIDGE_MIGRATE", "--now")["error"], "bad arguments")
        r = self.command("ONBRIDGE_MIGRATE")
        self.assertTrue(r["ok"], r)
        self.assertEqual((r["done"], r["skip"], r["errors"]), (2, 1, 0))
        self.assertTrue(Path(r["backup"]).is_dir())
        self.assertFalse(self.node.is_on_bridge())
        r = self.command("ONBRIDGE_MIGRATE")                                # again: nothing to move
        self.assertEqual((r["ok"], r["done"]), (True, 0))

    def test_backup_failure_moves_nothing(self):
        with mock.patch.object(onbridge_migrate, "backup", side_effect=OSError("disk full")):
            r = self.app._onbridge_migrate()
        self.assertFalse(r["ok"])
        self.assertTrue(self.node.is_on_bridge())
        self.assertEqual(self.chains()["chains"], [])

    def test_options_and_selection_offer_the_move(self):
        with mock.patch.object(self.app, "selected_proxies", return_value=[self.node]), \
                mock.patch.object(gui.tk.Menu, "tk_popup", lambda *a, **k: None):
            self.app._open_bulk_group_menu(self.app.bulk_group_btn)
        menu = [w for w in self.app.winfo_children() if isinstance(w, gui.tk.Menu)][-1]
        self.assertIn(f"⛓ {gui.t('onbridge_migrate_btn', n=3)}", self.menu_labels(menu))
        self.assertTrue(gui.t("onbridge_migrate_menu") and gui.t("opt_onbridge_title"))


class SpGeoBlockOptionTest(unittest.TestCase):
    """Options: "Цепочки SystemProfile: никогда не через российские и белорусские IP" - on by default, off only
    after the warning."""

    def fake(self, value):
        import tkinter as tk
        app = mock.Mock()
        app._chains_geo_block_on = lambda: gui.VlessApp._chains_geo_block_on(app)
        app.chains_geo_block_var = mock.Mock()
        app.chains_geo_block_var.get.return_value = value
        return app

    def test_default_on_and_off_needs_the_warning(self):
        import settings_manager
        settings_manager.set_setting("sp_chain_geo_block", True)
        self.assertTrue(gui.VlessApp._chains_geo_block_on(mock.Mock()))
        app = self.fake(False)
        self.assertFalse(gui.VlessApp._on_chains_geo_block_toggled(app, ask=lambda: False))   # "No"
        app.chains_geo_block_var.set.assert_called_with(True)
        self.assertTrue(settings_manager.get_setting("sp_chain_geo_block", True))
        self.assertTrue(gui.VlessApp._on_chains_geo_block_toggled(app, ask=lambda: True))     # "Yes"
        self.assertFalse(settings_manager.get_setting("sp_chain_geo_block", True))
        app._onbridge_refresh_mod.assert_called()
        on = self.fake(True)
        self.assertTrue(gui.VlessApp._on_chains_geo_block_toggled(on, ask=lambda: self.fail("no warning to switch on")))
        self.assertTrue(settings_manager.get_setting("sp_chain_geo_block", True))
        self.assertTrue(settings_manager.DEFAULT_SETTINGS["sp_chain_geo_block"])


if __name__ == "__main__":
    unittest.main()
