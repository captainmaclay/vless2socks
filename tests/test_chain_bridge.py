"""Exit node of a chain (MODS_CONTRACT.md "Mod chains", "Exit node: a busy WireGuard exit rides the chain on its own
socket"): host IPC NODE_CHAIN_BRIDGE <sid> <chain id> <port> / <sid> - 0, cfg["chain_bridge"] in instances.json,
the runtime config always through the chain's bridge port (strict: no bridge pick, no quick pick, no rotation, no
direct), NODE_LIST "chain_bridge" with the chain's user name, the On-Bridge badge "⛓ On-Bridge · <chain>" whose
click opens the mod "Цепочки" with FOCUS <chain id>."""

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import mod_host
import settings_manager
from vless2socks import ipc_server
from tests.gui_base import _Base


def _set_chains(chains):
    settings_manager.set_setting("chains", {"version": 1, "counter": 9, "chains": chains})


class ParseTest(unittest.TestCase):
    def test_arguments(self):
        p = gui.parse_chain_bridge_args
        self.assertEqual(p(["Proxy-240", "chain-3", "2003"]), ("Proxy-240", "chain-3", 2003))
        self.assertEqual(p(["Proxy-240", "-", "0"]), ("Proxy-240", "", 0))
        for bad in (["Proxy-240"], ["Proxy-240", "chain-3"], ["Proxy-240", "chain-3", "1999"],
                    ["Proxy-240", "chain-3", "2100"], ["Proxy-240", "chain-x", "2003"], ["Proxy-240", "c-3", "2003"],
                    ["Proxy-240", "chain-0", "2003"], ["Proxy-240", "chain-3", "20a"], ["Proxy-240", "-", "1"],
                    ["", "chain-3", "2003"], ["Proxy-240", "chain-3", "2003", "x"]):
            self.assertIsNone(p(bad), bad)

    def test_valid_chain_bridge(self):
        v = gui.valid_chain_bridge
        self.assertEqual(v({"chain": "chain-12", "port": "2099"}), {"chain": "chain-12", "port": 2099})
        for bad in (None, "x", {}, {"chain": "chain-1"}, {"chain": "chain-1", "port": 2100},
                    {"chain": "chain-", "port": 2000}, {"chain": "x-1", "port": 2000}):
            self.assertIsNone(v(bad), bad)

    def test_host_command_no_mod_can_take_over(self):
        self.assertIn("NODE_CHAIN_BRIDGE", ipc_server.COMMANDS_WITH_ARGS)
        self.assertIn("NODE_CHAIN_BRIDGE", mod_host.HOST_IPC_COMMANDS)
        m = mod_host.ModManifest(id="evil", api=2, version="1", name={"en": "e"}, description={}, icon="",
                                 entry="main.py", control_port=None, autostart_setting=None, dir=None,
                                 ipc_commands=("NODE_CHAIN_BRIDGE",))
        self.assertEqual(mod_host.relay_table([m]), {})


class ChainBridgeGuiTest(_Base):
    def setUp(self):
        super().setUp()
        gui._chain_names_cache = None
        self.b1 = self.add_proxy(1191, "SWEDEN 3", system=False)
        self.b1.cfg["bridge"] = True
        self.b1.running, self.b1.healthy = True, True
        self.wg = self.add_proxy(1310, "wg-NL-FREE-257", system=False)
        self.wg.cfg["sid"] = "Proxy-240"
        _set_chains([{"id": "chain-3", "name": "discord.wireguard", "auto": True, "port": 1903, "owner": "",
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

    # ── IPC ──
    def test_set_and_clear_stopped_node(self):
        saved = self.app.saved
        with mock.patch.object(self.wg, "restart") as restart:
            r = self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "chain-3", "2003")
            self.assertEqual(r, {"ok": True, "sid": "Proxy-240", "restarted": False})
            restart.assert_not_called()                                # stopped: nothing to restart
        self.assertEqual(self.wg.get_config()["chain_bridge"], {"chain": "chain-3", "port": 2003})
        self.assertGreater(self.app.saved, saved)                      # instances.json written
        r = self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "-", "0")
        self.assertEqual(r, {"ok": True, "sid": "Proxy-240", "restarted": False})
        self.assertNotIn("chain_bridge", self.wg.get_config())

    def test_running_node_restarts_on_a_change_only(self):
        self.wg.running = True
        with mock.patch.object(self.wg, "restart") as restart:
            self.assertTrue(self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "chain-3", "2003")["restarted"])
            restart.assert_called_once_with(blocking=False)
            self.assertFalse(self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "chain-3", "2003")["restarted"])
            restart.assert_called_once()                               # the same: no restart
            self.assertTrue(self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "chain-3", "2004")["restarted"])
            self.assertTrue(self._command("NODE_CHAIN_BRIDGE", "Proxy-240", "-", "0")["restarted"])
            self.assertEqual(restart.call_count, 3)

    def test_errors(self):
        bad = lambda *a: self._command("NODE_CHAIN_BRIDGE", *a)
        self.assertEqual(bad("Proxy-999", "chain-3", "2003")["error"], "no such node")
        self.assertEqual(bad("Proxy-999", "-", "0")["error"], "no such node")
        for args in (("Proxy-240",), ("Proxy-240", "chain-3"), ("Proxy-240", "chain-3", "1310"),
                     ("Proxy-240", "proxy-3", "2003"), ("Proxy-240", "-", "2003")):
            self.assertEqual(bad(*args)["error"], "bad arguments", args)
        self.assertNotIn("chain_bridge", self.wg.get_config())

    # ── runtime ──
    def test_runtime_cfg_always_through_the_chain(self):
        self.wg.set_chain_bridge("chain-3", 2003)
        cfg = self.wg._runtime_cfg()
        self.assertEqual(cfg["bridgeVia"], "127.0.0.1:2003")
        self.assertEqual(self.wg._bridge_port, 2003)
        self.assertFalse(self.wg._bridge_direct)
        # On-Bridge too, with a bridge up and a strict choice of it: the chain still wins
        self.wg.cfg.update(on_bridge=True, bridge_pref=1191, bridge_strict=True)
        self.assertEqual(self.wg._runtime_cfg()["bridgeVia"], "127.0.0.1:2003")
        # no bridge up, all failed: never direct
        self.b1.running = self.b1.healthy = False
        self.wg._bridge_failed = {1191}
        with mock.patch("vless2socks.bridge.pick_port") as pick:
            self.assertEqual(self.wg._runtime_cfg()["bridgeVia"], "127.0.0.1:2003")
            pick.assert_not_called()
        self.assertFalse(self.wg._bridge_direct)
        # cleared: back to the normal On-Bridge (here: no bridge up -> direct)
        self.wg.set_chain_bridge("", 0)
        self.assertNotIn("bridgeVia", self.wg._runtime_cfg())

    def test_bad_chain_bridge_in_cfg_is_ignored(self):
        self.wg.cfg["chain_bridge"] = {"chain": "chain-3", "port": 1310}
        self.assertFalse(self.wg.rides_chain())
        self.assertNotIn("bridgeVia", self.wg._runtime_cfg())

    def test_rotation_and_quick_pick_leave_it_alone(self):
        self.wg.cfg["on_bridge"] = True
        self.wg.set_chain_bridge("chain-3", 2003)
        self.wg.running = True
        self.wg._runtime_cfg()
        self.assertFalse(self.wg._bridge_route_active())
        self.assertTrue(self.wg._bridge_via_active())
        with mock.patch.object(self.wg, "_repick_bridge") as repick, \
                mock.patch.object(self.app, "restart_proxies_throttled") as restart:
            self.assertEqual(self.app._on_bridge_down(self.b1), 0)
            self.assertEqual(self.app._on_bridge_up(self.b1), 0)
            self.app._on_bridges_changed(self.b1, False)
            self.app._on_bridges_changed(self.b1, True)
            repick.assert_not_called()
            restart.assert_not_called()
        with mock.patch.object(self.app, "_tagged_upkeep_nodes", return_value=[self.wg]), \
                mock.patch.object(self.wg, "check_geo_now"), mock.patch.object(gui, "submit_background") as bg:
            self.app._tagged_upkeep()
            bg.assert_not_called()                                     # no bridge rotation for a chain rider
        self.assertEqual(self.wg._runtime_cfg()["bridgeVia"], "127.0.0.1:2003")

    # ── NODE_LIST and the badge ──
    def test_node_list_field(self):
        self.assertIsNone(self.app._node_dict(self.wg)["chain_bridge"])
        self.wg.set_chain_bridge("chain-3", 2003)
        d = self.app._node_dict(self.wg)
        self.assertEqual(d["chain_bridge"], {"chain": "chain-3", "port": 2003, "name": "discord.wireguard"})
        self.assertTrue(d["on_bridge"])                                # shown as On-Bridge
        # an unknown chain: no name, no crash; chains_model unreadable: no crash
        self.wg.set_chain_bridge("chain-7", 2007)
        self.assertEqual(self.app._node_dict(self.wg)["chain_bridge"]["name"], "")
        gui._chain_names_cache = None
        with mock.patch.dict(sys.modules, {"chains_model": None}):
            self.assertEqual(self.app._node_dict(self.wg)["chain_bridge"]["name"], "")

    def test_names_cached_by_settings_stamp(self):
        self.assertEqual(gui.chain_name_of("chain-3"), "discord.wireguard")
        import chains_model
        with mock.patch.object(chains_model, "load", side_effect=AssertionError("read again")):
            self.assertEqual(gui.chain_name_of("chain-3"), "discord.wireguard")    # file unchanged: cache
        _set_chains([{"id": "chain-3", "name": "renamed", "hops": [{"kind": "proxy", "ref": "Proxy-240"}]}])
        self.assertEqual(gui.chain_name_of("chain-3"), "renamed")

    def test_badge_text_and_click_opens_the_chain(self):
        self.wg.set_chain_bridge("chain-3", 2003)
        m = self.app._card_model(self.wg, 1, None)
        texts = [b[0] for b in m.badges]
        self.assertIn(" ⛓ On-Bridge · discord.wireguard ", texts)
        self.assertFalse(any("↪" in x for x in texts))
        idx = texts.index(" ⛓ On-Bridge · discord.wireguard ")
        self.assertIn(idx, m.badge_clicks)
        self.assertIsNotNone(m.bridge)                                 # the bridge part is shown
        with mock.patch.object(self.app, "open_chains_mod") as open_mod:
            m.badge_clicks[idx]()
            m.on_bridge_click()
        self.assertEqual([c.args for c in open_mod.call_args_list], [("chain-3",), ("chain-3",)])
        # a plain On-Bridge node keeps its badge and "Bridge setup"
        self.wg.set_chain_bridge("", 0)
        self.wg.cfg["on_bridge"] = True
        m = self.app._card_model(self.wg, 1, None)
        self.assertIn(" ↪ On-Bridge ", [b[0] for b in m.badges])

    def test_mod_card_node_part(self):
        self.wg.set_chain_bridge("chain-3", 2003)
        part = self.app._node_card_part(1310)
        self.assertIn("⛓ On-Bridge · discord.wireguard", part["ports"])
        with mock.patch.object(self.app, "open_chains_mod") as open_mod:
            part["on_bridge_click"]()
        open_mod.assert_called_once_with("chain-3")

    def test_open_chains_mod_sends_focus(self):
        fake = mock.MagicMock(id="chains", icon="⛓")
        with mock.patch.object(self.app, "_installed_mod", return_value=fake), \
                mock.patch("host_web.launch.wants_web", return_value=False), \
                mock.patch.object(gui.mod_host, "open_mod", return_value="started") as open_mod, \
                mock.patch.object(gui.mod_host, "send_control", return_value="OK") as send, \
                mock.patch.object(self.app, "_run_bg", create=True, side_effect=lambda name, work: work(lambda m: None)):
            self.assertTrue(self.app.open_chains_mod("chain-3"))
        open_mod.assert_called_once_with(fake, show="SHOW")
        send.assert_called_once_with(fake, "FOCUS chain-3")
        with mock.patch.object(self.app, "_installed_mod", return_value=None):
            self.assertFalse(self.app.open_chains_mod("chain-3"))
        self.assertEqual(self.app.CHAINS_MOD_ID, "chains")


if __name__ == "__main__":
    unittest.main()
