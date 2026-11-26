"""chains_model + chains_failover: Main + Reserve shared VLESS policy, bridge sharing,
working VLESS discovery, and convergence target selection. Pure unit tests (no live settings/IPC)."""

import copy
import sys
import unittest
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[2]
for _d in (str(_ROOT), str(_ROOT / "mods" / "chains")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import chains_failover as _cf  # noqa: E402
import chains_model as _cm  # noqa: E402


def _sv_px(ref, **kw):
    return dict({"kind": "proxy", "ref": ref}, **kw)


def _sv_nodes():
    return [
        {"sid": "V1", "name": "VLESS-1", "proto": "vless", "port": 1101, "running": True, "country": "Германия"},
        {"sid": "V2", "name": "VLESS-2", "proto": "vless", "port": 1102, "running": True, "country": "Финляндия"},
        {"sid": "V3", "name": "VLESS-3", "proto": "vless", "port": 1103, "running": True, "country": "Нидерланды"},
        {"sid": "V4", "name": "VLESS-4", "proto": "vless", "port": 1104, "running": True, "country": "Швеция"},
        {"sid": "V_STOP", "name": "VLESS-Stop", "proto": "vless", "port": 1105, "running": False, "country": "США"},
        {"sid": "V_NOPORT", "name": "VLESS-NoPort", "proto": "vless", "port": 0, "running": True, "country": "США"},
        {"sid": "V_RU", "name": "VLESS-RU", "proto": "vless", "port": 1106, "running": True, "country": "Россия",
         "flag": "🇷🇺"},
        {"sid": "V_RSV", "name": "VLESS-Rsv", "proto": "vless", "port": 1107, "running": True, "country": "Германия",
         "reserved": {"chain": "chain-99", "name": "Копии"}},
        {"sid": "V_CB", "name": "VLESS-CB", "proto": "vless", "port": 1108, "running": True, "country": "Германия",
         "chain_bridge": {"chain": "chain-98", "name": "Мост"}},
        {"sid": "W1", "name": "WG-1", "proto": "wireguard", "port": 1201, "running": True, "country": "Германия"},
        {"sid": "W2", "name": "WG-2", "proto": "wireguard", "port": 1202, "running": True, "country": "Польша"},
        {"sid": "A1", "name": "AWG-1", "proto": "amneziawg", "port": 1301, "running": True, "country": "Финляндия"},
        {"sid": "O1", "name": "OVPN-1", "proto": "openvpn", "port": 1401, "running": True, "country": "Нидерланды"},
        {"sid": "S1", "name": "SOCKS-1", "proto": "socks5", "port": 1501, "running": True, "country": "США"},
    ]


def _sv_world():
    """Main (chain-1), R1 (chain-2), R2 (chain-3), Ordinary (chain-4), On-Bridge (chain-5)."""
    return {
        "version": 1,
        "counter": 5,
        "sets": [
            {"id": "set-1", "name": "VLESS Fav", "type": "vless", "types": ["vless"],
             "proxies": ["V1", "V2", "V3", "V4", "V_RU"]},
            {"id": "set-2", "name": "WG Fav", "type": "wireguard", "types": ["wireguard"],
             "proxies": ["W1", "W2"]},
            {"id": "set-3", "name": "AWG Fav", "type": "amneziawg", "types": ["amneziawg"],
             "proxies": ["A1"]},
            {"id": "set-4", "name": "OVPN Fav", "type": "openvpn", "types": ["openvpn"],
             "proxies": ["O1"]},
        ],
        "chains": [
            {
                "id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
                "hops": [_sv_px("V1", auto=True, pool=["V1", "V2", "V3"], sets=["set-1"], set="set-1")],
            },
            {
                "id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True,
                "auto": True, "port": 1901,
                "hops": [_sv_px("V2", auto=True, pool=["V2", "V1", "V3"], sets=["set-1"], set="set-1")],
            },
            {
                "id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": True,
                "auto": True, "port": 1902,
                "hops": [_sv_px("V3", auto=True, pool=["V3", "V1", "V2"], sets=["set-1"], set="set-1")],
            },
            {
                "id": "chain-4", "name": "Обычная", "auto": True, "port": 1903,
                "hops": [_sv_px("V4", auto=True, pool=["V4", "V1", "V2", "V3"], sets=["set-1"], set="set-1")],
            },
            {
                "id": "chain-5", "name": "On-Bridge · WG-1", "service": "on_bridge", "node": "W1",
                "node_hop": 1, "exit_node": True, "auto": True, "port": 1904,
                "hops": [
                    _sv_px("V4", auto=True, pool=["V4", "V1"], pool_source="bridge",
                           bridge_src="sets", sets=["set-1"], set="set-1", pool_exclude=[], pref=""),
                    _sv_px("W1"),
                ],
            },
        ],
    }


class SharedVlessPolicyTest(unittest.TestCase):
    def test_constants_and_enabled(self):
        self.assertEqual(_cm.SHARED_VLESS_KEY, "main_reserve_shared_vless")
        self.assertEqual(_cm.SHARED_VLESS_CONVERGE_HOLD_S, 10.0)
        self.assertEqual(_cm.SHARED_VLESS_STAGGER_S, 15.0)
        self.assertEqual(_cm.SHARED_VLESS_SWITCH_TIMEOUT_S, 30.0)
        self.assertEqual(_cm.RESERVE_STABLE_SIGNAL_S, 15.0)

        self.assertTrue(_cm.main_reserve_shared_vless_enabled(lambda k, d=None: d))
        self.assertTrue(_cm.main_reserve_shared_vless_enabled(lambda k, d=None: True))
        self.assertFalse(_cm.main_reserve_shared_vless_enabled(
            lambda k, d=None: False if k == _cm.SHARED_VLESS_KEY else d))

        def _boom(_k, _d=None):
            raise RuntimeError("unreadable")

        self.assertTrue(_cm.main_reserve_shared_vless_enabled(_boom))

    def test_is_main_or_reserve(self):
        d = _sv_world()
        self.assertTrue(_cm.is_main_or_reserve(_cm.find(d, "chain-1")))
        self.assertTrue(_cm.is_main_or_reserve(_cm.find(d, "chain-2")))
        self.assertTrue(_cm.is_main_or_reserve(_cm.find(d, "chain-3")))
        self.assertFalse(_cm.is_main_or_reserve(_cm.find(d, "chain-4")))
        self.assertFalse(_cm.is_main_or_reserve(_cm.find(d, "chain-5")))
        self.assertFalse(_cm.is_main_or_reserve(None))
        self.assertFalse(_cm.is_main_or_reserve({}))

    def test_is_vless_node(self):
        nodes = _sv_nodes() + [{"sid": "V_UP", "proto": "VLESS", "port": 1199, "running": True}]
        self.assertTrue(_cm.is_vless_node(nodes, "V1"))
        self.assertTrue(_cm.is_vless_node(nodes, "V_UP"))
        self.assertFalse(_cm.is_vless_node(nodes, "W1"))
        self.assertFalse(_cm.is_vless_node(nodes, "A1"))
        self.assertFalse(_cm.is_vless_node(nodes, "O1"))
        self.assertFalse(_cm.is_vless_node(nodes, "S1"))
        self.assertFalse(_cm.is_vless_node(nodes, "MISSING"))
        self.assertFalse(_cm.is_vless_node((), "V1"))
        self.assertFalse(_cm.is_vless_node([], "V1"))

    def test_can_share_vless(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")
        r2 = _cm.find(d, "chain-3")
        ordinary = _cm.find(d, "chain-4")
        onb = _cm.find(d, "chain-5")

        self.assertTrue(_cm.can_share_vless(main, r1, "V1", nodes, enabled=True))
        self.assertTrue(_cm.can_share_vless(main, r2, "V2", nodes, enabled=True))
        self.assertTrue(_cm.can_share_vless(r1, r2, "V3", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, r1, "V1", nodes, enabled=False))
        self.assertFalse(_cm.can_share_vless(main, r1, "W1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, r1, "A1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, r1, "O1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, ordinary, "V1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(ordinary, r1, "V1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, onb, "V1", nodes, enabled=True))
        self.assertFalse(_cm.can_share_vless(main, r1, "V1", (), enabled=True))

        with mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: False):
            self.assertFalse(_cm.can_share_vless(main, r1, "V1", nodes))
        with mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: True):
            self.assertTrue(_cm.can_share_vless(main, r1, "V1", nodes))


class SharedVlessBridgesTest(unittest.TestCase):
    def setUp(self):
        p1 = mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "")
        p2 = mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: True)
        p3 = mock.patch.object(_cm, "geo_block_on", lambda get=None: False)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def test_backwards_compat_without_nodes(self):
        d = _sv_world()
        r1 = _cm.find(d, "chain-2")
        holders = _cm.bridge_holders(d, r1)
        self.assertIn("V1", holders)
        self.assertIn("V3", holders)
        self.assertIn("V4", holders)
        self.assertTrue(_cm.bridge_taken(d, r1, "V1").startswith(_cm.BRIDGE_TAKEN))

    def test_main_and_reserves_share_vless_bridges_and_parallels(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")
        r2 = _cm.find(d, "chain-3")
        # Add parallel VLESS and WG on Main hop 1 + a sub-chain with VLESS & parallel VLESS
        main["hops"][0]["parallel"] = ["V3", "W1"]
        main["unit"] = {"id": "unit-1", "port": 1910, "bridge_port": 0}
        main["subs"] = [{
            "id": "unit-2", "ref": "V2", "port": 1911, "bridge_port": 0, "par_own": True,
            "hop": _sv_px("V2", auto=True, pool=["V2", "V1"], sets=["set-1"], set="set-1",
                          parallel=["V3", "A1"]),
        }]

        holders_r1 = _cm.bridge_holders(d, r1, nodes=nodes)
        # Main & R2 VLESS refs, sub refs, and hop-1/sub parallel VLESS nodes are all skipped for R1
        self.assertNotIn("V1", holders_r1)
        self.assertNotIn("V2", holders_r1)
        self.assertNotIn("V3", holders_r1)
        # Non-VLESS parallel bridges on Main stay held!
        self.assertIn("W1", holders_r1)
        self.assertIn("A1", holders_r1)
        # Ordinary chain's VLESS bridge stays held!
        self.assertIn("V4", holders_r1)

        self.assertEqual(_cm.bridge_taken(d, r1, "V1", nodes=nodes), "")
        self.assertEqual(_cm.bridge_taken(d, r2, "V1", nodes=nodes), "")
        self.assertTrue(_cm.bridge_taken(d, r1, "V4", nodes=nodes).startswith(_cm.BRIDGE_TAKEN))

        # pool_candidates passes nodes to bridge_holders
        cands = {c["sid"]: c["why"] for c in _cm.pool_candidates(r1, 0, sids=["V1", "V2", "V3", "V4"],
                                                                 nodes=nodes, data=d)}
        self.assertEqual(cands["V1"], "")
        self.assertEqual(cands["V2"], "")
        self.assertEqual(cands["V3"], "")
        self.assertTrue(cands["V4"].startswith(_cm.BRIDGE_TAKEN))

    def test_non_vless_and_ordinary_remain_strictly_exclusive(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")
        ordinary = _cm.find(d, "chain-4")

        # Ordinary chain NEVER shares VLESS with Main/R1/R2
        holders_ord = _cm.bridge_holders(d, ordinary, nodes=nodes)
        self.assertIn("V1", holders_ord)
        self.assertIn("V2", holders_ord)
        self.assertIn("V3", holders_ord)
        self.assertTrue(_cm.bridge_taken(d, ordinary, "V1", nodes=nodes).startswith(_cm.BRIDGE_TAKEN))
        cands_ord = {c["sid"]: c["why"] for c in _cm.pool_candidates(ordinary, 0, nodes=nodes, data=d)}
        self.assertTrue(cands_ord["V1"].startswith(_cm.BRIDGE_TAKEN))
        self.assertTrue(cands_ord["V2"].startswith(_cm.BRIDGE_TAKEN))
        self.assertTrue(cands_ord["V3"].startswith(_cm.BRIDGE_TAKEN))
        self.assertEqual(cands_ord["V4"], "")

        # WG / AWG / OVPN on Main & R1 stay strictly exclusive even when shared_vless is True
        for sid, set_id in (("W1", "set-2"), ("A1", "set-3"), ("O1", "set-4")):
            d2 = copy.deepcopy(d)
            m2, r1_2 = _cm.find(d2, "chain-1"), _cm.find(d2, "chain-2")
            m2["hops"][0] = _sv_px(sid, auto=True, pool=[sid], sets=[set_id], set=set_id)
            r1_2["hops"][0] = _sv_px(sid, auto=True, pool=[sid], sets=[set_id], set=set_id)
            self.assertIn(sid, _cm.bridge_holders(d2, r1_2, nodes=nodes))
            self.assertTrue(_cm.bridge_taken(d2, r1_2, sid, nodes=nodes).startswith(_cm.BRIDGE_TAKEN))

        # Disabled setting restores strict exclusivity: Main's V1 still blocks R1,
        # while Reserve R1's V2 NEVER blocks Main (strict Main-over-Reserve priority).
        self.assertIn("V1", _cm.bridge_holders(d, r1, nodes=nodes, shared_vless=False))
        with mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: False):
            self.assertIn("V1", _cm.bridge_holders(d, r1, nodes=nodes))
            self.assertTrue(_cm.bridge_taken(d, r1, "V1", nodes=nodes).startswith(_cm.BRIDGE_TAKEN))
            self.assertNotIn("V2", _cm.bridge_holders(d, main, nodes=nodes))
            self.assertIn("V4", _cm.bridge_holders(d, main, nodes=nodes))


class SharedVlessFailoverTest(unittest.TestCase):
    def setUp(self):
        p1 = mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "")
        p2 = mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: True)
        p3 = mock.patch.object(_cm, "geo_block_on", lambda get=None: False)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def test_bridge_pool_and_free_bridge_share_across_peers_not_within_same_chain(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")
        ordinary = _cm.find(d, "chain-4")
        # Only V1 (on Main) and V2 (on R1) in the set for this test
        d["sets"][0]["proxies"] = ["V1", "V2"]
        d["failover"] = {"sets": ["set-1"]}
        main["hops"][0]["pool"] = ["V1", "V2"]
        r1["hops"][0]["pool"] = ["V2", "V1"]
        ordinary["hops"][0]["pool"] = ["V4", "V1", "V2"]

        # Main's bridge_pool sees V2 even though R1 holds V2
        main_pool = [c["sid"] for c in _cf.bridge_pool(main, nodes=nodes, data=d)]
        self.assertEqual(main_pool, ["V1", "V2"])

        # Main can add a sub-chain that takes V2 (shared with R1), distinct from Main's unit-1 (V1)
        sub = _cf.add_sub(main, nodes=nodes, data=d)
        self.assertEqual(sub["ref"], "V2")

        # Main CANNOT add a 3rd unit reusing V1 or V2 (distinct units within the SAME chain preserved!)
        with self.assertRaises(ValueError):
            _cf.add_sub(main, nodes=nodes, data=d)

        # R1 can ALSO add a sub-chain taking V1 (shared with Main), distinct from R1's unit-1 (V2)
        sub_r1 = _cf.add_sub(r1, nodes=nodes, data=d)
        self.assertEqual(sub_r1["ref"], "V1")

        # Ordinary chain CANNOT take V1 or V2 for a sub-chain
        with self.assertRaises(ValueError):
            _cf.add_sub(ordinary, nodes=nodes, data=d)

    def test_failover_non_vless_exclusive_and_geo_unfit_filtered(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")

        # WG bridges: Reserve R1 NEVER blocks Main's bridge_pool, while Main's W1 still blocks R1
        d["failover"] = {"sets": ["set-2"]}
        main["hops"][0] = _sv_px("W1", auto=True, pool=["W1", "W2"], sets=["set-2"], set="set-2")
        r1["hops"][0] = _sv_px("W2", auto=True, pool=["W2", "W1"], sets=["set-2"], set="set-2")
        self.assertEqual([c["sid"] for c in _cf.bridge_pool(main, nodes=nodes, data=d)], ["W1", "W2"])
        self.assertEqual([c["sid"] for c in _cf.bridge_pool(r1, nodes=nodes, data=d)], ["W2"])
        with self.assertRaises(ValueError):
            _cf.add_sub(r1, nodes=nodes, data=d)

        # RU VLESS bridge is still excluded for sub-chains via unit_bridge_unfit
        d2 = _sv_world()
        main2 = _cm.find(d2, "chain-1")
        d2["sets"][0]["proxies"] = ["V1", "V_RU"]
        d2["failover"] = {"sets": ["set-1"]}
        main2["hops"][0]["pool"] = ["V1", "V_RU"]
        with self.assertRaises(ValueError):
            _cf.add_sub(main2, nodes=nodes, data=d2)


class SharedVlessWorkingAndTargetTest(unittest.TestCase):
    def setUp(self):
        p1 = mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "")
        p2 = mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: True)
        p3 = mock.patch.object(_cm, "geo_block_on", lambda get=None: False)
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)

    def test_working_vless_proxies_filtering_sources_and_ranking(self):
        nodes = _sv_nodes()
        d = {
            "chains": [
                {"id": "chain-1", "name": "Главный узел", "service": "system_tun",
                 "hops": [_sv_px("V1")]},
                {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True,
                 "hops": [_sv_px("V2")],
                 "unit": {"id": "unit-1", "port": 1910, "bridge_port": 0},
                 "subs": [{"id": "unit-2", "ref": "V3", "port": 1911, "bridge_port": 0, "hop": _sv_px("V3")}]},
                {"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": True,
                 "hops": [_sv_px("V_STOP"), _sv_px("V4")]},
                {"id": "chain-4", "name": "Обычная-1",
                 "hops": [_sv_px("V4"), _sv_px("W1")]},
                {"id": "chain-5", "name": "Обычная-сломана-конец",
                 "hops": [_sv_px("V1"), _sv_px("V2")]},
                {"id": "chain-6", "name": "Обычная-остановлена",
                 "hops": [_sv_px("V3")]},
                {"id": "chain-7", "name": "Обычная-спецфильтры",
                 "hops": [_sv_px("V_RSV"), _sv_px("V_CB"), _sv_px("W2", reserve=True)]},
            ],
        }
        states = {
            "chain-1": {"running": True, "ok": True, "hops": [True], "ping_ms": 80},
            "chain-2": {
                "running": True, "ok": True, "hops": [True], "active": "unit-1",
                "units": [
                    {"id": "unit-1", "ref": "V2", "ok": True, "active": True, "kill": False, "ms": 55},
                    {"id": "unit-2", "ref": "V3", "ok": True, "active": False, "kill": False, "ms": 95},
                ],
            },
            # Active par row with donor=True on hop 0 -> emits V1 with from_donor=True, skips dead V_STOP!
            "chain-3": {
                "running": True, "ok": True, "hops": [True, True],
                "par": {"0": [{"sid": "V_STOP", "ok": False, "main": True},
                              {"sid": "V1", "ok": True, "active": True, "donor": True, "ms": 35}]},
                "cands": {"1": [{"sid": "V4", "ok": True, "ms": 120}]},
            },
            # Ordinary chain with faster ms on V4 (20ms) vs peer chain-3 (120ms): peer must win deduplication!
            "chain-4": {
                "running": True, "ok": True, "hops": [True, True],
                "cands": {"0": [{"sid": "V4", "ms": 20}], "1": [{"sid": "W1", "ms": 10}]},
            },
            # End-to-end hops[-1] is False -> entire chain skipped
            "chain-5": {"running": True, "ok": True, "hops": [True, False]},
            # Stopped chain -> skipped
            "chain-6": {"running": False, "ok": True, "hops": [True]},
            # Reserved / chain_bridge / hop_reserve -> all filtered out
            "chain-7": {"running": True, "ok": True, "hops": [True, True, True]},
        }

        rows = _cm.working_vless_proxies(d, states, nodes=nodes, skip_cid="chain-1", signaled=["V3"])
        self.assertEqual([r["sid"] for r in rows], ["V3", "V1", "V2", "V4"])

        # Exact schema check
        expected_keys = {"sid", "cid", "name", "hop", "unit", "ms", "peer", "signaled",
                         "from_donor", "port", "running"}
        for r in rows:
            self.assertEqual(set(r.keys()), expected_keys)

        by_sid = {r["sid"]: r for r in rows}
        self.assertTrue(by_sid["V3"]["signaled"])
        self.assertTrue(by_sid["V3"]["peer"])
        self.assertEqual(by_sid["V3"]["unit"], "unit-2")
        self.assertEqual(by_sid["V3"]["ms"], 95)

        self.assertTrue(by_sid["V1"]["from_donor"])
        self.assertEqual(by_sid["V1"]["cid"], "chain-3")
        self.assertEqual(by_sid["V1"]["ms"], 35)

        # V4 deduplicated in favor of peer chain-3 over ordinary chain-4
        self.assertTrue(by_sid["V4"]["peer"])
        self.assertEqual(by_sid["V4"]["cid"], "chain-3")
        self.assertEqual(by_sid["V4"]["hop"], 1)

        # watcher_hold filters out held proxy
        with mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "held" if sid == "V2" else ""):
            rows_held = _cm.working_vless_proxies(d, states, nodes=nodes, skip_cid="chain-1")
            self.assertNotIn("V2", [r["sid"] for r in rows_held])

        # Active par row with @reserve is ignored (RESERVE_IDS)
        states["chain-3"]["par"]["0"] = [{"sid": "V_STOP", "ok": False, "main": True},
                                         {"sid": "@reserve", "ok": True, "active": True, "ms": 15}]
        rows_rsv_id = _cm.working_vless_proxies(d, states, nodes=nodes, skip_cid="chain-1")
        self.assertNotIn("@reserve", [r["sid"] for r in rows_rsv_id])
        self.assertNotIn("V_STOP", [r["sid"] for r in rows_rsv_id])

    def test_working_vless_front_chain_without_hops_array(self):
        nodes = _sv_nodes()
        d = {
            "chains": [
                {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True,
                 "hops": [_sv_px("V2")],
                 "unit": {"id": "unit-1", "port": 1910, "bridge_port": 0},
                 "subs": [{"id": "unit-2", "ref": "V3", "port": 1911, "bridge_port": 0, "hop": _sv_px("V3")}]},
            ]
        }
        # Only active ok unit (no "hops" key) still counts as end-to-end confirmed
        states = {
            "chain-2": {
                "running": True, "ok": True, "active": "unit-2",
                "units": [
                    {"id": "unit-1", "ref": "V2", "ok": False, "active": False, "kill": True, "ms": None},
                    {"id": "unit-2", "ref": "V3", "ok": True, "active": True, "kill": False, "ms": 42},
                ],
            }
        }
        rows = _cm.working_vless_proxies(d, states, nodes=nodes)
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["sid"], rows[0]["unit"], rows[0]["ms"]), ("V3", "unit-2", 42))

    def test_shared_vless_target_pool_preference_and_validation(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        r1 = _cm.find(d, "chain-2")
        ordinary = _cm.find(d, "chain-4")
        # Main hop 0 pool has V1, V2 (NOT V3, NOT V4)
        main["hops"][0]["pool"] = ["V1", "V2"]
        d["sets"][0]["proxies"] = ["V1", "V2"]

        states = {
            "chain-1": {"running": True, "ok": True, "hops": [True], "ping_ms": 90},
            "chain-2": {"running": True, "ok": True, "hops": [True], "ping_ms": 70},
            "chain-3": {"running": True, "ok": True, "hops": [True], "ping_ms": 15},
            "chain-4": {"running": True, "ok": True, "hops": [True], "ping_ms": 10},
        }

        # V2 (in_pool=True, peer=True, 70ms) beats V3 (in_pool=False, signaled=True, 15ms)!
        tgt = _cm.shared_vless_target(d, main, 0, states, nodes=nodes, signaled=["V3"])
        self.assertIsNotNone(tgt)
        expected_keys = {"sid", "from_cid", "from_name", "from_hop", "from_unit", "ms",
                         "peer", "signaled", "from_donor", "in_pool", "port"}
        self.assertEqual(set(tgt.keys()), expected_keys)
        self.assertEqual((tgt["sid"], tgt["from_cid"], tgt["in_pool"], tgt["peer"], tgt["port"]),
                         ("V2", "chain-2", True, True, 1102))

        # Skipping V2 falls back to in_pool=False signaled peer V3 over ordinary V4
        tgt2 = _cm.shared_vless_target(d, main, 0, states, nodes=nodes, signaled=["V3"], skip=["V2"])
        self.assertEqual((tgt2["sid"], tgt2["in_pool"], tgt2["signaled"]), ("V3", False, True))

        # Skipping both V2 and V3 picks ordinary V4 (in_pool=False, peer=False)
        tgt3 = _cm.shared_vless_target(d, main, 0, states, nodes=nodes, skip=["V2", "V3"])
        self.assertEqual((tgt3["sid"], tgt3["in_pool"], tgt3["peer"]), ("V4", False, False))

        # Disabled -> None
        with mock.patch.object(_cm, "main_reserve_shared_vless_enabled", lambda get=None: False):
            self.assertIsNone(_cm.shared_vless_target(d, main, 0, states, nodes=nodes))

        # Non-Main/Non-Reserve -> None
        self.assertIsNone(_cm.shared_vless_target(d, ordinary, 0, states, nodes=nodes))

        # Invalid index / invalid unit -> None
        self.assertIsNone(_cm.shared_vless_target(d, main, 5, states, nodes=nodes))
        self.assertIsNone(_cm.shared_vless_target(d, main, -1, states, nodes=nodes))
        self.assertIsNone(_cm.shared_vless_target(d, main, 0, states, nodes=nodes, unit="unit-99"))

        # Hop 0 requires running=True and port > 0; hop 1 allows stopped VLESS node
        d["chains"].append({"id": "chain-8", "name": "StopSrc", "reserve_node": False,
                            "hops": [_sv_px("V_STOP"), _sv_px("V_NOPORT")]})
        states["chain-8"] = {"running": True, "ok": True, "hops": [True, True],
                             "cands": {"0": [{"sid": "V_STOP", "ms": 5}], "1": [{"sid": "V_NOPORT", "ms": 6}]}}
        self.assertIsNone(_cm.shared_vless_target(d, r1, 0, states, nodes=nodes, skip=["V1", "V3", "V4"]))

        # Multi-hop Main: hop 1 (index=1) CAN pick V_STOP (stopped VLESS dialled through hop 0),
        # and rejects V1 (already at hop 0 -> hop_problem repeat)
        main["hops"].append(_sv_px("V2", auto=True, pool=["V2", "V_STOP"]))
        tgt_h1 = _cm.shared_vless_target(d, main, 1, states, nodes=nodes, skip=["V3", "V4"])
        self.assertEqual((tgt_h1["sid"], tgt_h1["in_pool"]), ("V_STOP", True))
        self.assertIsNone(_cm.shared_vless_target(d, main, 1, states, nodes=nodes, unit="unit-1"))

    def test_shared_vless_target_front_unit_rejects_ru_bridge(self):
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        main["unit"] = {"id": "unit-1", "port": 1910, "bridge_port": 0}
        main["subs"] = [{
            "id": "unit-2", "ref": "V2", "port": 1911, "bridge_port": 0, "par_own": True,
            "hop": _sv_px("V2", auto=True, pool=["V2", "V_RU", "V3"], sets=["set-1"], set="set-1"),
        }]
        d["chains"].append({"id": "chain-9", "name": "RU-Peer", "hops": [_sv_px("V_RU")]})
        states = {
            "chain-9": {"running": True, "ok": True, "hops": [True], "ping_ms": 5},
            "chain-3": {"running": True, "ok": True, "hops": [True], "ping_ms": 40},
        }
        # For a front/unit hop 0, V_RU is rejected by unit_bridge_unfit -> picks V3
        tgt = _cm.shared_vless_target(d, main, 0, states, nodes=nodes, unit="unit-2", signaled=["V_RU"])
        self.assertIsNotNone(tgt)
        self.assertEqual((tgt["sid"], tgt["in_pool"]), ("V3", True))

    def test_working_vless_front_unit_donor_never_leaks_dead_ref(self):
        """P0 #4: when a front unit has a donor in donors['u:<uid>'] (even with ok=None/False),
        never fall back to the unit's dead ref; only emit donor sid when ok is True."""
        nodes = _sv_nodes()
        d = {
            "chains": [
                {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True,
                 "hops": [_sv_px("V1")],
                 "unit": {"id": "unit-1", "port": 1910, "bridge_port": 0},
                 "subs": [{"id": "unit-2", "ref": "V2", "port": 1911, "bridge_port": 0, "hop": _sv_px("V2")}]},
                {"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": True,
                 "hops": [_sv_px("V3")]},
            ]
        }
        # unit-1 has donor V4 with ok=None (not yet confirmed) -> MUST skip unit-1, NOT emit dead V1!
        # unit-2 has donor V3 with ok=True (even if active omitted) -> emits V3 with from_donor=True, NOT dead V2!
        # plain chain-3 has donor V4 on hop 0 with ok=None -> MUST skip hop 0, NOT emit dead V3!
        states = {
            "chain-2": {
                "running": True, "ok": True, "hops": [True], "active": "unit-1",
                "units": [
                    {"id": "unit-1", "ref": "V1", "ok": True, "active": True, "kill": False, "ms": 30},
                    {"id": "unit-2", "ref": "V2", "ok": True, "active": False, "kill": False, "ms": 40},
                ],
                "donor": {
                    "u:unit-1": {"sid": "V4", "ok": None, "active": False, "ms": None},
                    "u:unit-2": {"sid": "V3", "ok": True, "active": None, "ms": 22},
                },
            },
            "chain-3": {
                "running": True, "ok": True, "hops": [True],
                "donor": {"0": {"sid": "V4", "ok": None, "active": False, "ms": None}},
            },
        }
        rows = _cm.working_vless_proxies(d, states, nodes=nodes)
        self.assertEqual([(r["sid"], r["cid"], r["unit"], r["from_donor"], r["ms"]) for r in rows],
                         [("V3", "chain-2", "unit-2", True, 22)])

    def test_shared_vless_target_only_sids_and_geo_problem_on_non_pool(self):
        """P0 #5 + P2: only_sids restricts candidates before ranking (so non-trigger in_pool proxies
        cannot shadow armed/signaled targets), and geo_problem filters out in_pool=False RU/BY nodes."""
        d = _sv_world()
        nodes = _sv_nodes()
        main = _cm.find(d, "chain-1")
        # Main hop 0 pool has V1, V2 (NOT V3); V2 is in_pool=True, V3 is in_pool=False
        main["hops"][0]["pool"] = ["V1", "V2"]
        d["sets"][0]["proxies"] = ["V1", "V2"]
        states = {
            "chain-2": {"running": True, "ok": True, "hops": [True], "ping_ms": 20},
            "chain-3": {"running": True, "ok": True, "hops": [True], "ping_ms": 50},
            "chain-4": {"running": True, "ok": True, "hops": [True], "ping_ms": 10},
        }
        # Without only_sids, in_pool=True V2 wins over non-pool V3
        self.assertEqual(_cm.shared_vless_target(d, main, 0, states, nodes=nodes, signaled=["V3"])["sid"], "V2")
        # With only_sids=["V3"], V2 is filtered out and V3 is selected
        tgt = _cm.shared_vless_target(d, main, 0, states, nodes=nodes, signaled=["V3"], only_sids=["V3"])
        self.assertIsNotNone(tgt)
        self.assertEqual((tgt["sid"], tgt["in_pool"], tgt["signaled"]), ("V3", False, True))
        # Empty only_sids=[] returns None (never falls back to unrestricted pool)
        self.assertIsNone(_cm.shared_vless_target(d, main, 0, states, nodes=nodes, only_sids=[]))

        # geo_problem blocks in_pool=False RU proxy on a SystemProfile chain when geo_block_on is True
        sp_nodes = nodes + [{"sid": "SP_EXIT", "name": "SP", "proto": "vless", "port": 1190,
                             "running": True, "country": "Германия", "system_proxy": True}]
        main["hops"].append(_sv_px("SP_EXIT"))
        d["chains"].append({"id": "chain-9", "name": "RU-Src", "hops": [_sv_px("V_RU")]})
        states_geo = {"chain-9": {"running": True, "ok": True, "hops": [True], "ping_ms": 5}}
        with mock.patch.object(_cm, "geo_block_on", lambda get=None: True):
            self.assertIsNone(_cm.shared_vless_target(d, main, 0, states_geo, nodes=sp_nodes))
            # Non-RU non-pool candidate V3 passes geo_problem
            states_geo["chain-3"] = {"running": True, "ok": True, "hops": [True], "ping_ms": 40}
            tgt_ok = _cm.shared_vless_target(d, main, 0, states_geo, nodes=sp_nodes)
            self.assertIsNotNone(tgt_ok)
            self.assertEqual((tgt_ok["sid"], tgt_ok["in_pool"]), ("V3", False))


if __name__ == "__main__":
    unittest.main()
