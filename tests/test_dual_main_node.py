"""Dual Main Node ("Главный узел" + "Главный узел 2") unit tests:
- settings_manager normalization, validation, port collision, slot=2 gating, reserved_service_ports
- chains_model dual main slots, normalize, ensure_system_tun_chain(slot=2), tun_main_port vs chains_main_port,
  tun_direct_plan / system_tun_direct_sids / system_tun_current_sids, needed(), reserve graph
- chains_watcher _resolve_carrier_via, _parallel_main_port, parallel_members, skipping slot 2 when disabled
- gui _system_tun_spec / _system_tun_supervise / _system_tun_tick dual main routing
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_model as cm  # noqa: E402
import chains_watcher  # noqa: E402
import settings_manager as sm  # noqa: E402

NODES = [
    {"sid": "P1", "proto": "vless", "port": 1080, "running": True, "name": "VLESS 1"},
    {"sid": "P2", "proto": "vless", "port": 1081, "running": True, "name": "VLESS 2"},
    {"sid": "P3", "proto": "vless", "port": 1084, "running": False, "name": "VLESS 3"},
    {"sid": "W1", "proto": "wireguard", "port": 1082, "running": True, "name": "WG 1"},
    {"sid": "S1", "proto": "socks5", "port": 1083, "running": True, "name": "SOCKS 1"},
]


class _TempSettings(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "settings.json"
        p1 = mock.patch.object(sm, "SETTINGS_FILE", path)
        p2 = mock.patch.object(sm, "ROOT_DIR", Path(self.tmp.name))
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        sm._cache = None
        self.addCleanup(setattr, sm, "_cache", None)

    def write(self, **kw):
        sm.save_settings(kw)


class DualMainSettingsTest(_TempSettings):
    def test_defaults_and_normalize(self):
        st = sm.get_system_tun()
        self.assertEqual(
            st,
            {
                "enabled": False,
                "port": 1888,
                "tun_name": "v2s-system",
                "main2_enabled": False,
                "port2": 1889,
                "tun_slot": 1,
                "chains_slot": 1,
            },
        )
        # Slots forced to 1 while main2_enabled is False
        st2 = sm.normalize_system_tun({"main2_enabled": False, "tun_slot": 2, "chains_slot": 2, "port2": 1899})
        self.assertEqual((st2["main2_enabled"], st2["port2"], st2["tun_slot"], st2["chains_slot"]), (False, 1899, 1, 1))
        # Port2 equal to port gets bumped
        bumped = sm.normalize_system_tun({"port": 1889, "port2": 1889})
        self.assertEqual((bumped["port"], bumped["port2"]), (1889, 1890))
        bumped_max = sm.normalize_system_tun({"port": sm.SYSTEM_TUN_PORT_MAX, "port2": sm.SYSTEM_TUN_PORT_MAX})
        self.assertEqual((bumped_max["port"], bumped_max["port2"]), (sm.SYSTEM_TUN_PORT_MAX, 1889))
        # Valid slot 2 when main2_enabled is True
        active = sm.normalize_system_tun({"enabled": True, "main2_enabled": True, "port": 1888, "port2": 1895,
                                          "tun_slot": 2, "chains_slot": 2})
        self.assertEqual((active["tun_slot"], active["chains_slot"], active["port2"]), (2, 2, 1895))

    def test_validation_and_disable_resets_slots(self):
        # Cannot select slot 2 while main2_enabled is False
        with self.assertRaisesRegex(ValueError, "Сначала включите Главный узел 2"):
            sm.set_system_tun(tun_slot=2, node_ports=[])
        with self.assertRaisesRegex(ValueError, "Сначала включите Главный узел 2"):
            sm.set_system_tun(chains_slot=2, node_ports=[])
        # Bad types
        with self.assertRaises(ValueError):
            sm.set_system_tun(main2_enabled="yes")
        with self.assertRaises(ValueError):
            sm.set_system_tun(tun_slot=3)
        with self.assertRaises(ValueError):
            sm.set_system_tun(chains_slot=True)

        # Enable Main 2 and select both slots independently
        got = sm.set_system_tun(main2_enabled=True, port2=1890, tun_slot=2, chains_slot=1, node_ports=[])
        self.assertEqual((got["main2_enabled"], got["port2"], got["tun_slot"], got["chains_slot"]), (True, 1890, 2, 1))

        # Port collision refused in both directions
        with self.assertRaisesRegex(ValueError, "совпадает с портом Главного узла 1"):
            sm.set_system_tun(port2=1888, node_ports=[])
        with self.assertRaisesRegex(ValueError, "совпадает с портом Главного узла 1"):
            sm.set_system_tun(port=1890, node_ports=[])

        # Switch chains_slot=2 as well
        got2 = sm.set_system_tun(chains_slot=2, node_ports=[])
        self.assertEqual((got2["tun_slot"], got2["chains_slot"]), (2, 2))

        # Turning main2_enabled off resets both tun_slot and chains_slot to 1
        off = sm.set_system_tun(main2_enabled=False, node_ports=[])
        self.assertEqual((off["main2_enabled"], off["tun_slot"], off["chains_slot"]), (False, 1, 1))
        self.assertEqual(sm.get_system_tun()["tun_slot"], 1)
        self.assertEqual(sm.get_system_tun()["chains_slot"], 1)

    def test_reserved_service_ports_and_port_problem(self):
        self.assertEqual(sm.reserved_service_ports(), {1888, 11888})
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889})
        self.assertEqual(sm.reserved_service_ports(), {1888, 11888, 1889, 11889})
        self.assertEqual(cm.reserved_ports(), {1888, 11888, 1889, 11889})

        chains = {
            "chains": [
                {"id": "chain-1", "name": "Главный узел", "port": 1888, "service": "system_tun"},
                {"id": "chain-2", "name": "Главный узел 2", "port": 1889, "service": "system_tun_2"},
                {"id": "chain-3", "name": "Work", "port": 1901, "bridge_port": 2001},
            ]
        }
        cfg = {"system_tun": {"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889}}
        # Slot 1 skips system_tun, detects collision with system_tun_2
        self.assertEqual(sm.system_tun_port_problem(1888, node_ports=[], chains=chains, settings=cfg, slot=1), "")
        self.assertIn("Главный узел 2", sm.system_tun_port_problem(1889, node_ports=[], chains=chains, settings=cfg, slot=1))
        # Slot 2 skips system_tun_2, detects collision with system_tun
        self.assertEqual(sm.system_tun_port_problem(1889, node_ports=[], chains=chains, settings=cfg, slot=2), "")
        self.assertIn("Главный узел", sm.system_tun_port_problem(1888, node_ports=[], chains=chains, settings=cfg, slot=2))


class DualMainModelTest(_TempSettings):
    def _setup_two_mains(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True, "P3": True}, NODES)
        c1, ch1 = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        c2, ch2 = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        self.assertTrue(ch1 and ch2)
        return data, c1, c2

    def test_normalize_keeps_both_main_slots_and_strips_disallowed_keys(self):
        data, c1, c2 = self._setup_two_mains()
        other = cm.new_chain(data, [cm.hop("proxy", "W1")], name="Other")
        c1["tun_bypass"] = True
        c1["parallel_main"] = True
        c2["tun_bypass"] = True
        c2["parallel_main"] = True
        # Shuffle order & add a duplicate slot 2
        dup2 = dict(c2, id="chain-99")
        data["chains"] = [other, c2, dup2, c1]

        norm = cm.normalize(json.loads(json.dumps(data)))
        self.assertEqual([cm.main_slot(c) for c in norm["chains"]], [1, 2, 0, 0])
        m1, m2 = norm["chains"][0], norm["chains"][1]
        self.assertEqual((m1["service"], m1["port"]), (cm.SERVICE_SYSTEM_TUN, 1888))
        self.assertEqual((m2["service"], m2["port"]), (cm.SERVICE_SYSTEM_TUN_2, 1889))
        self.assertTrue(cm.is_system_tun(m1) and cm.is_system_tun(m2))
        self.assertFalse(cm.is_service(m1) or cm.is_service(m2))
        for m in (m1, m2):
            self.assertNotIn("tun_bypass", m)
            self.assertNotIn("parallel_main", m)
        self.assertEqual(cm.system_tun_chain(norm)["id"], m1["id"])
        self.assertEqual(cm.system_tun_chain(norm, slot=1)["id"], m1["id"])
        self.assertEqual(cm.system_tun_chain(norm, slot=2)["id"], m2["id"])
        self.assertEqual([c["id"] for c in cm.system_tun_chains(norm)], [m1["id"], m2["id"]])
        self.assertEqual(cm._chain_label(m1), cm.SYSTEM_TUN_NAME)
        self.assertEqual(cm._chain_label(m2), cm.SYSTEM_TUN_2_NAME)
        self.assertFalse(cm.remove_chain(norm, m1["id"]))
        self.assertFalse(cm.remove_chain(norm, m2["id"]))

    def test_ensure_slot2_works_with_empty_direct_set_and_nodes(self):
        data = cm.empty()
        c2, changed = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        self.assertTrue(changed)
        self.assertIsNotNone(c2)
        self.assertEqual((c2["name"], c2["service"], c2["port"], c2["named"]), ("Главный узел 2", "system_tun_2", 1889, True))
        self.assertEqual(c2["hops"][0]["ref"], "P1")

    def test_independent_tun_slot_and_chains_slot_helpers(self):
        data, c1, c2 = self._setup_two_mains()
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1899,
                               "tun_slot": 2, "chains_slot": 1})
        self.assertTrue(cm.main2_enabled())
        self.assertEqual((cm.tun_main_slot(), cm.chains_main_slot()), (2, 1))
        self.assertEqual((cm.tun_main_port(), cm.chains_main_port()), (1899, 1888))
        self.assertIs(cm.tun_main_chain(data), c2)
        self.assertIs(cm.chains_main_chain(data), c1)

        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1899,
                               "tun_slot": 1, "chains_slot": 2})
        self.assertEqual((cm.tun_main_slot(), cm.chains_main_slot()), (1, 2))
        self.assertEqual((cm.tun_main_port(), cm.chains_main_port()), (1888, 1899))
        self.assertIs(cm.tun_main_chain(data), c1)
        self.assertIs(cm.chains_main_chain(data), c2)

        # allocate_port picks port2 for slot 2
        c2["port"] = 0
        self.assertEqual(cm.allocate_port(data, c2["id"], [], lambda p: True), 1899)

    def test_tun_direct_plan_includes_both_main_nodes(self):
        data, c1, c2 = self._setup_two_mains()
        # Give Main 1 and Main 2 distinct user sets / hops so both must be whitelisted
        s1 = cm.new_set(data, "Set1", "vless")
        cm.update_set(data, s1["id"], proxies=["P1"])
        s2 = cm.new_set(data, "Set2", "vless")
        cm.update_set(data, s2["id"], proxies=["P2"])
        c1["hops"][0].update(ref="P1", sets=[s1["id"]], set=s1["id"], pool=["P1"])
        c2["hops"][0].update(ref="P2", sets=[s2["id"]], set=s2["id"], pool=["P2"])
        c2["hops"].append({"kind": "proxy", "ref": "S1", "socket": True})

        cur = cm.system_tun_current_sids(data)
        self.assertEqual(cur, ["P1", "P2", "S1"])
        direct = cm.system_tun_direct_sids(data, NODES)
        self.assertIn("P1", direct)
        self.assertIn("P2", direct)
        self.assertIn("S1", direct)
        plan = cm.tun_direct_plan(data, NODES)
        self.assertIn("P1", plan)
        self.assertIn("P2", plan)
        self.assertIn("S1", plan)

    def test_needed_skips_main2_when_disabled(self):
        data, c1, c2 = self._setup_two_mains()
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": False, "port2": 1889})
        need_off = cm.needed(data, None)
        self.assertIn(c1["id"], need_off)
        self.assertNotIn(c2["id"], need_off)

        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889})
        need_on = cm.needed(data, None)
        self.assertIn(c1["id"], need_on)
        self.assertIn(c2["id"], need_on)

    def test_tun_direct_plan_includes_enabled_reserves_unless_through_main(self):
        nodes = NODES + [
            {"sid": "R1A", "proto": "vless", "port": 1091, "running": True},
            {"sid": "R1B", "proto": "vless", "port": 1092, "running": True},
            {"sid": "R2A", "proto": "vless", "port": 1093, "running": True},
        ]
        data, _c1, _c2 = self._setup_two_mains()
        # Reserve 1 (even without explicit tun_bypass key) and Reserve 2
        r1 = cm.new_chain(data, [{"kind": "proxy", "ref": "R1A", "parallel": ["R1B"]}], name="Резервный узел")
        r1[cm.RESERVE_NODE_KEY] = True
        r1.pop("tun_bypass", None)
        r2 = cm.new_chain(data, [{"kind": "proxy", "ref": "R2A"}], name="Резервный узел 2")
        r2[cm.RESERVE_NODE_KEY] = 2
        r2.pop("tun_bypass", None)
        self.assertTrue(cm.is_reserve(r1))
        self.assertTrue(cm.is_reserve(r2))

        # Slot 1 enabled by default (parallel_nodes=True), slot 2 disabled by default
        self.write(parallel_nodes=True, reserve2={"enabled": False})
        plan1 = cm.tun_direct_plan(data, nodes)
        self.assertIn(("chain", r1["id"]), plan1.get("R1A", []))
        self.assertIn(("chain", r1["id"]), plan1.get("R1B", []))
        self.assertNotIn("R2A", plan1)

        # Enable slot 2 -> R2A included too
        self.write(parallel_nodes=True, reserve2={"enabled": True})
        plan2 = cm.tun_direct_plan(data, nodes)
        self.assertIn(("chain", r2["id"]), plan2.get("R2A", []))

        # Explicitly enable through_main on Reserve 1 -> excluded from tun_direct_plan
        cm.set_through_main(data, r1["id"], True)
        plan3 = cm.tun_direct_plan(data, nodes)
        self.assertNotIn("R1A", plan3)
        self.assertNotIn("R1B", plan3)
        self.assertIn(("chain", r2["id"]), plan3.get("R2A", []))

        # Turn through_main off on Reserve 1 -> direct again
        cm.set_through_main(data, r1["id"], False)
        plan4 = cm.tun_direct_plan(data, nodes)
        self.assertIn(("chain", r1["id"]), plan4.get("R1A", []))


class DualMainWatcherTest(_TempSettings):
    def _make_watcher(self, data):
        return chains_watcher.Watcher(
            host=mock.Mock(),
            load=lambda: data,
            save=lambda d: d,
            load_state=lambda: {},
            save_state=lambda s: None,
            notify=lambda s: None,
        )

    def test_resolve_carrier_and_parallel_main_follow_chains_slot(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        c1, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        c2, _ = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        carrier_chain = {
            "id": "chain-10",
            "name": "On-Bridge · WG 1",
            "service": cm.SERVICE_ONBRIDGE,
            "node": "W1",
            "hops": [{"kind": "proxy", "ref": cm.MAIN_PARALLEL_ID}, {"kind": "proxy", "ref": "W1"}],
            "node_hop": 1,
            "exit_node": True,
        }
        par_chain = {
            "id": "chain-11",
            "name": "Ord",
            "parallel_main": True,
            "hops": [{"kind": "proxy", "ref": "P3"}, {"kind": "proxy", "ref": "S1"}],
            "node_hop": 0,
            "exit_node": False,
        }
        data["chains"].extend([carrier_chain, par_chain])

        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                               "tun_slot": 1, "chains_slot": 2})
        w = self._make_watcher(data)
        w._step_data = data
        via, err = w._resolve_carrier_via(data, carrier_chain)
        self.assertEqual((via, err), (1889, ""))
        self.assertEqual(w._parallel_main_port(par_chain, data, NODES), 1889)
        par = w.parallel_members(par_chain, NODES, None, 0)
        self.assertEqual(par[0][0], (cm.MAIN_PARALLEL_ID, "socket:1889"))

        # Switch chains_slot back to 1 while tun_slot stays 2
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                               "tun_slot": 2, "chains_slot": 1})
        via1, err1 = w._resolve_carrier_via(data, carrier_chain)
        self.assertEqual((via1, err1), (1888, ""))
        self.assertEqual(w._parallel_main_port(par_chain, data, NODES), 1888)
        par1 = w.parallel_members(par_chain, NODES, None, 0)
        self.assertEqual(par1[0][0], (cm.MAIN_PARALLEL_ID, "socket:1888"))

    def test_watcher_skips_main2_when_disabled(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        c1, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        c2, _ = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": False, "port2": 1889})
        w = self._make_watcher(data)
        w.manual.add(c2["id"])  # even manual must not keep Main 2 up while main2_enabled is False
        self.assertIn(c1["id"], w.wanted(data, None))
        self.assertNotIn(c2["id"], w.wanted(data, None))

        # _keep_up stops a running slot 2 chain if main2_enabled is False
        fake_proc = mock.Mock()
        fake_proc.running.return_value = True
        w.procs[c2["id"]] = fake_proc
        w._keep_up(data, c2, NODES, None)
        fake_proc.stop.assert_called_once()
        self.assertFalse(w.state_of(c2["id"]).get("running"))

        # _sync_system_tun updates slot 2 port from settings
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1895})
        saved = []
        w._save_data = saved.append
        w._sync_system_tun(data, NODES)
        self.assertEqual(c2["port"], 1895)
        self.assertTrue(saved)

    def test_reserve_graph_and_main_reach_with_dual_main(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        c1, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        c2, _ = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        r1 = cm.new_chain(data, [cm.hop("proxy", "P3")], name="Резервный узел")
        r1[cm.RESERVE_NODE_KEY] = True
        r1["tun_bypass"] = True
        c2["hops"][0][cm.PARALLEL_KEY] = [cm.RESERVE_ID]

        self.assertTrue(cm.main_uses_reserve(data, slot=1))
        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                               "tun_slot": 1, "chains_slot": 2})
        self.assertTrue(cm._main_reach_problem(data, r1))
        with self.assertRaises(ValueError):
            cm.set_parallel_main(data, r1["id"], True)

    def test_units_main_port_of_follows_chains_slot(self):
        import chains_units

        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        svc_chain = {
            "id": "chain-14",
            "name": "On-Bridge · Discord",
            "service": cm.SERVICE_ONBRIDGE,
            "node": "W1",
            "parallel_main": True,
            "hops": [{"kind": "proxy", "ref": "P3"}, {"kind": "proxy", "ref": "W1"}],
            "node_hop": 1,
            "exit_node": True,
        }
        data["chains"].append(svc_chain)
        w = self._make_watcher(data)
        u = chains_units.Units(w, threads=False)

        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                               "tun_slot": 1, "chains_slot": 2})
        self.assertEqual(u._main_port_of(data, svc_chain), (1889, ""))

        self.write(system_tun={"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                               "tun_slot": 2, "chains_slot": 1})
        self.assertEqual(u._main_port_of(data, svc_chain), (1888, ""))


class DualMainGuiTest(_TempSettings):
    def test_spec_uses_port2_when_tun_slot_is_2(self):
        import gui

        attrs = {n: v for n, v in vars(gui.VlessApp).items() if "system_tun" in n.lower()}
        mod = mock.Mock()
        mod.SystemTunSpec = lambda **kw: kw
        attrs["_system_tun_module"] = staticmethod(lambda: mod)
        app = type("FakeApp", (), attrs)()
        app.instances = []
        data = cm.empty()

        from vless2socks.xray import config_builder as cb

        fake_dx = Path("C:/fake/xray-direct.exe")
        with mock.patch.object(cb, "ensure_direct_xray", return_value=fake_dx):
            setting1 = sm.normalize_system_tun({"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                                                "tun_slot": 1, "chains_slot": 2})
            spec1 = app._system_tun_spec(setting1, data, frozenset())
            self.assertEqual(spec1["socks_port"], 1888)
            self.assertIn(str(fake_dx), spec1["direct_programs"])

            setting2 = sm.normalize_system_tun({"enabled": True, "port": 1888, "main2_enabled": True, "port2": 1889,
                                                "tun_slot": 2, "chains_slot": 1})
            spec2 = app._system_tun_spec(setting2, data, frozenset())
            self.assertEqual(spec2["socks_port"], 1889)
            self.assertIn(str(fake_dx), spec2["direct_programs"])

        # leakguard_state reflects active tun_slot=2 chain & port2
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        c1, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, slot=1)
        c2, _ = cm.ensure_system_tun_chain(data, NODES, port=1889, enabled=True, slot=2)
        servers = {"P1": ("a.example", 443), "P2": ("b.example", 443)}
        st2 = cm.leakguard_state(data, setting2, servers, resolve=lambda h: ["1.2.3.4"], nodes=NODES)
        self.assertEqual((st2["enabled"], st2["port"], st2["chain"]), (True, 1889, c2["id"]))
        self.assertEqual(st2["current"]["sid"], c2["hops"][0]["ref"])
        self.assertEqual({p["sid"] for p in st2["pool"]}, {"P1", "P2"})


if __name__ == "__main__":
    unittest.main()
