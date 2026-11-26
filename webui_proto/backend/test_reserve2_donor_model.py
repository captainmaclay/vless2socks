"""chains_model: "Резервный узел 2" (slots) and "Донор прокси вне очереди" (pure functions) - part A of
webui_proto/docs/RESERVE2_DONOR_CONTRACT.md (§1.1, §2.2). No sandbox, no settings: everything is passed in."""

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

_ON2 = {"default_all": True, "reserve2": {"enabled": True, "default_all": True}}


def _px(ref, **kw):
    return dict({"kind": "proxy", "ref": ref}, **kw)


def _world(r2_bypass=True, r1_bypass=True):
    """main (chain-1), R1 (chain-2), R2 (chain-3), an ordinary chain (chain-4)."""
    return {"version": 1, "counter": 4, "chains": [
        {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "auto": True, "port": 1888,
         "hops": [_px("M0"), _px("M1")]},
        dict({"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "auto": True, "port": 1901,
              "hops": [_px("R1a")]}, **({"tun_bypass": True} if r1_bypass else {})),
        dict({"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "auto": True, "port": 1902,
              "hops": [_px("R2a")]}, **({"tun_bypass": True} if r2_bypass else {})),
        {"id": "chain-4", "name": "Обычная", "auto": True, "port": 1903, "hops": [_px("O0"), _px("O1")]},
    ]}


def _ch(d, cid):
    return _cm.find(d, cid)


class Reserve2SlotsTest(unittest.TestCase):
    def test_slot_helpers(self):
        self.assertEqual(_cm.RESERVE_IDS, ("@reserve", "@reserve2"))
        self.assertEqual((_cm.reserve_id(1), _cm.reserve_id(2)), ("@reserve", "@reserve2"))
        self.assertRaises(ValueError, _cm.reserve_id, 3)
        self.assertEqual([_cm.slot_of_id(s) for s in ("@reserve", "@reserve2", "x", None)], [1, 2, 0, 0])
        vals = [(True, 1), (2, 2), (1, 0), ("2", 0), (False, 0), (None, 0)]
        for v, slot in vals:
            self.assertEqual(_cm.reserve_slot({"reserve_node": v}), slot, v)
        self.assertTrue(_cm.is_reserve_chain({"reserve_node": 2}))
        d = _world()
        self.assertEqual(_cm.reserve_chain(d)["id"], "chain-2")
        self.assertEqual(_cm.reserve_chain(d, 2)["id"], "chain-3")
        self.assertEqual({k: v["id"] for k, v in _cm.rsvs_of(d).items()}, {1: "chain-2", 2: "chain-3"})
        self.assertEqual(_cm.rsvs_of(d, on={2: False})[2], _cm.RSV_OFF)
        self.assertEqual(_cm.rsvs_of({"chains": []}), {1: False, 2: False})
        self.assertEqual(_cm.hop_parallel_nodes(_px("a", parallel=["@reserve", "@reserve2", "y"])), ["y"])

    def test_reserve_settings(self):
        st = {}
        get = lambda k, d=None: st.get(k, d)  # noqa: E731
        self.assertEqual(_cm.reserve_settings(2, get), {"enabled": False, "stored": False, "default_all": False})
        self.assertEqual(_cm.reserve_settings(1, get), {"enabled": True, "stored": True, "default_all": False})
        st.update(reserve2={"enabled": True, "default_all": True}, reserve_pool={"default_all": True})
        self.assertEqual(_cm.reserve_settings(2, get), {"enabled": True, "stored": True, "default_all": True})
        self.assertTrue(_cm.reserve_settings(1, get)["default_all"])
        st["parallel_nodes"] = False                                  # the common switch of the reserves
        self.assertEqual(_cm.reserve_settings(2, get), {"enabled": False, "stored": True, "default_all": True})
        self.assertFalse(_cm.reserve_settings(1, get)["enabled"])

    def test_normalize_two_slots(self):
        raw = _world()
        raw["chains"][1]["hops"][0]["parallel"] = ["@reserve", "@reserve2"]        # R1: its own id dropped
        raw["chains"][2]["hops"][0]["parallel"] = ["@reserve2", "@reserve"]        # R2: its own id dropped
        raw["chains"][2]["subs"] = [{"id": "unit-2", "ref": "R2b", "hop": _px("R2b", parallel=["@reserve2", "z"]),
                                     "par_own": True}]
        raw["chains"].append({"id": "chain-5", "name": "дубль", "reserve_node": 2, "hops": [_px("D")]})
        raw["chains"].append({"id": "chain-6", "name": "старый", "reserve_node": True, "hops": [_px("E")]})
        n = _cm.normalize(raw)
        flags = {c["id"]: c.get("reserve_node", False) for c in n["chains"]}
        self.assertEqual(flags, {"chain-1": False, "chain-2": True, "chain-3": 2, "chain-4": False,
                                 "chain-5": False, "chain-6": False})
        self.assertEqual(_cm.find(n, "chain-2")["hops"][0]["parallel"], ["@reserve2"])
        self.assertEqual(_cm.find(n, "chain-3")["hops"][0]["parallel"], ["@reserve"])
        self.assertEqual(_cm.find(n, "chain-3")["subs"][0]["hop"]["parallel"], ["z"])
        self.assertIs(type(_cm.find(n, "chain-3")["reserve_node"]), int)
        # the main node / an R1 never become R2
        raw2 = {"chains": [{"id": "chain-1", "service": "system_tun", "reserve_node": 2, "hops": [_px("a")]},
                           {"id": "chain-2", "reserve_node": True, "hops": [_px("b")]}]}
        n2 = _cm.normalize(raw2)
        self.assertEqual([_cm.reserve_slot(c) for c in n2["chains"]], [0, 1])

    def test_remove_ensure_needed(self):
        d = _world()
        self.assertFalse(_cm.remove_chain(d, "chain-2"))
        self.assertFalse(_cm.remove_chain(d, "chain-3"))
        self.assertTrue(_cm.remove_chain(d, "chain-4"))
        e = _cm.empty()
        self.assertEqual(_cm.ensure_reserve_chain(e, enabled=False, slot=2), (None, False))
        r2, made = _cm.ensure_reserve_chain(e, enabled=True, pool={"nodes": ["a"]}, slot=2)
        self.assertTrue(made)
        self.assertEqual((r2["reserve_node"], r2["hops"], r2["tun_bypass"], r2["name"]),
                         (2, [], True, "Резервный узел 2"))
        self.assertEqual(_cm.ensure_reserve_chain(e, enabled=True, slot=2), (r2, False))
        r1, made1 = _cm.ensure_reserve_chain(e, enabled=True, pool={"nodes": ["a"]})          # slot 1 as before
        self.assertTrue(made1 and r1["reserve_node"] is True and r1["hops"] == [_px("a")])
        self.assertEqual(_cm.reserve_chain(e, 2), r2)
        # needed(): R2 runs while reserve_settings(2).enabled and it has a hop
        d = _world()
        with mock.patch.object(_cm, "parallel_nodes_enabled", lambda get=None: True), \
                mock.patch.object(_cm, "system_tun_problem", lambda *_a, **_k: ""), \
                mock.patch.object(_cm, "reserve_settings", lambda slot, get=None: {"enabled": False}):
            self.assertEqual(_cm.needed(d, None), ["chain-1", "chain-2", "chain-4"])
        with mock.patch.object(_cm, "parallel_nodes_enabled", lambda get=None: True), \
                mock.patch.object(_cm, "system_tun_problem", lambda *_a, **_k: ""), \
                mock.patch.object(_cm, "reserve_settings", lambda slot, get=None: {"enabled": True}):
            self.assertEqual(_cm.needed(d, None), ["chain-1", "chain-2", "chain-3", "chain-4"])

    def test_texts(self):
        self.assertEqual(_cm.reserve_text(1, "locked"), _cm.RESERVE_LOCKED)
        self.assertEqual(_cm.reserve_text(1, "off"), _cm.PAR_OFF)
        want2 = {"locked": _cm.RESERVE2_LOCKED, "self": _cm.RESERVE2_SELF, "none": _cm.RESERVE2_NONE,
                 "off": _cm.RESERVE2_OFF, "twice": _cm.RESERVE2_TWICE, "cycle": _cm.RESERVE2_CYCLE,
                 "cycle_off": _cm.RESERVE2_CYCLE_OFF}
        for k, v in want2.items():
            self.assertEqual(_cm.reserve_text(2, k), v)
            self.assertIn("Резервный узел 2", v.replace("Резервному узлу 2", "Резервный узел 2"))
        self.assertEqual(_cm.RESERVE2_LOCKED,
                         "Резервный узел 2 нельзя удалить - выключите «Резервный узел 2» в настройках (⚙)")
        d = _world()
        ordinary = _ch(d, "chain-4")
        # NONE / OFF / SELF / TWICE (the 409 texts of the API)
        self.assertEqual(_cm.parallel_candidate_problem(ordinary, 1, "@reserve2", enabled=True,
                                                        rsvs={2: False}), _cm.RESERVE2_NONE)
        self.assertEqual(_cm.parallel_candidate_problem(ordinary, 1, "@reserve2", enabled=True,
                                                        rsvs=_cm.rsvs_of(d, on={2: False})), _cm.RESERVE2_OFF)
        self.assertEqual(_cm.parallel_candidate_problem(_ch(d, "chain-3"), 0, "@reserve2", enabled=True,
                                                        data=d), _cm.RESERVE2_SELF)
        _cm.add_parallel(ordinary, 1, "@reserve2", enabled=True, data=d)
        self.assertEqual(_cm.parallel_candidate_problem(ordinary, 1, "@reserve2", enabled=True, data=d),
                         _cm.RESERVE2_TWICE)
        self.assertEqual(_cm.parallel_candidate_problem(ordinary, 1, "@reserve2", enabled=False, data=d),
                         _cm.PAR_OFF)
        # the old call (slot 1, rsv only) is unchanged
        self.assertEqual(_cm.parallel_candidate_problem(ordinary, 1, "@reserve", enabled=True, rsv=False),
                         _cm.RESERVE_NONE)
        self.assertEqual(_cm.reserve_member_problem(_ch(d, "chain-2")), _cm.RESERVE_SELF)
        self.assertEqual(_cm.reserve_member_problem(_ch(d, "chain-3")), "")       # R2 may take "@reserve"

    def test_both_reserves_on_one_level(self):
        """One hop of an ordinary chain and one of the main node (no cycle) hold ["@reserve", "@reserve2"]; the same
        in a unit's own list; both count in MAX_PARALLEL."""
        d = _world()
        ordinary, main = _ch(d, "chain-4"), _ch(d, "chain-1")
        for c, i in ((ordinary, 1), (main, 0)):
            _cm.add_parallel(c, i, "@reserve", enabled=True, data=d)
            self.assertEqual(_cm.parallel_candidate_problem(c, i, "@reserve2", enabled=True, data=d), "")
            _cm.add_parallel(c, i, "@reserve2", enabled=True, data=d)
            self.assertEqual(c["hops"][i]["parallel"], ["@reserve", "@reserve2"])
        # the other order and set_parallel
        h = _cm.set_parallel(ordinary, 0, ["@reserve2", "@reserve"], enabled=True, rsvs=_cm.rsvs_of(d), data=d)
        self.assertEqual(h["parallel"], ["@reserve2", "@reserve"])
        # a unit / sub-chain list
        ordinary["unit"] = {"id": "unit-1", "port": 0, "bridge_port": 0}
        ordinary["subs"] = [{"id": "unit-2", "ref": "S", "hop": _px("S", parallel=["@reserve"]), "par_own": True}]
        self.assertEqual(_cf.unit_parallel_problem(ordinary, "unit-2", "@reserve2", enabled=True, data=d), "")
        self.assertEqual(_cf.unit_parallel_problem(ordinary, "unit-2", "@reserve", enabled=True, data=d),
                         _cm.RESERVE_TWICE)
        done, skipped = _cm.apply_reserve(ordinary, unit="unit-2", enabled=True, slot=2, data=d)
        self.assertEqual((done, skipped), ([{"hop": 0, "unit": "unit-2"}], []))
        self.assertEqual(ordinary["subs"][0]["hop"]["parallel"], ["@reserve", "@reserve2"])
        # the limit: both special ids count
        _cm.add_parallel(ordinary, 1, "PX", enabled=True, data=d)
        self.assertEqual(ordinary["hops"][1]["parallel"], ["@reserve", "@reserve2", "PX"])
        with self.assertRaises(ValueError) as e:
            _cm.add_parallel(ordinary, 1, "PY", enabled=True, data=d)
        self.assertEqual(str(e.exception), _cm.PAR_FULL)
        with self.assertRaises(ValueError) as e:
            _cm.set_parallel(ordinary, 1, ["@reserve", "@reserve2", "A", "B"], enabled=True, data=d)
        self.assertEqual(str(e.exception), _cm.PAR_FULL)
        self.assertEqual(ordinary["hops"][1]["parallel"], ["@reserve", "@reserve2", "PX"])
        ordinary["hops"][1]["parallel"] = ["@reserve", "A", "B"]
        done, skipped = _cm.apply_reserve(ordinary, 1, enabled=True, slot=2, data=d)
        self.assertEqual(skipped, [{"hop": 1, "unit": None, "reason": _cm.PAR_FULL}])
        # removing one slot leaves the other
        done, _s = _cm.apply_reserve(main, 0, add=False, slot=1)
        self.assertEqual(main["hops"][0]["parallel"], ["@reserve2"])
        _d, skipped = _cm.apply_reserve(main, 0, add=False, slot=1)
        self.assertEqual(skipped[0]["reason"], "Резервного узла у звена нет")
        _d, skipped = _cm.apply_reserve(main, 1, add=False, slot=2)
        self.assertEqual(skipped[0]["reason"], "Резервного узла 2 у звена нет")

    def test_cycle_r1_r2(self):
        d = _world()
        r1, r2 = _ch(d, "chain-2"), _ch(d, "chain-3")
        self.assertEqual(_cm.reserve_loop(d, r1, 2), "")
        _cm.add_parallel(r1, 0, "@reserve2", enabled=True, data=d)                 # R1 -> R2
        loop = _cm.RESERVE_LOOP.format(path="Резервный узел 2 → Резервный узел → Резервный узел 2")
        self.assertEqual(_cm.reserve_loop(d, r2, 1), loop)
        self.assertEqual(_cm.parallel_candidate_problem(r2, 0, "@reserve", enabled=True, data=d), loop)
        # without data the direct back edge is still seen
        self.assertEqual(_cm.parallel_candidate_problem(r2, 0, "@reserve", enabled=True, rsv=r1), loop)
        with self.assertRaises(ValueError):
            _cm.add_parallel(r2, 0, "@reserve", enabled=True, data=d)
        done, skipped = _cm.apply_reserve(r2, enabled=True, slot=1, data=d)
        self.assertEqual((done, skipped[0]["reason"]), ([], loop))

    def test_cycle_through_main(self):
        d = _world(r2_bypass=False)                                       # R2 rides the main node
        main, r1, r2 = _ch(d, "chain-1"), _ch(d, "chain-2"), _ch(d, "chain-3")
        self.assertEqual(_cm.parallel_candidate_problem(main, 0, "@reserve2", enabled=True, data=d),
                         _cm.RESERVE2_CYCLE)
        _cm.add_parallel(main, 0, "@reserve", enabled=True, data=d)                # main -> R1 (R1 direct): ok
        loop = _cm.RESERVE_LOOP.format(path="Резервный узел → Резервный узел 2 → Главный узел → Резервный узел")
        self.assertEqual(_cm.parallel_candidate_problem(r1, 0, "@reserve2", enabled=True, data=d), loop)
        # R2 direct: R1 -> R2 allowed; then R2 may not ride the main node (main -> R1 -> R2 -> main)
        r2["tun_bypass"] = True
        _cm.add_parallel(r1, 0, "@reserve2", enabled=True, data=d)
        with self.assertRaises(ValueError) as e:
            _cm.set_tun_bypass(d, "chain-3", False)
        self.assertEqual(str(e.exception), _cm.RESERVE_LOOP.format(
            path="Главный узел → Резервный узел → Резервный узел 2 → Главный узел"))
        with self.assertRaises(ValueError) as e:
            _cm.set_parallel_main(d, "chain-3", True)
        self.assertIn("цикл резервов", str(e.exception))
        # direct main -> Rk: the old texts
        with self.assertRaises(ValueError) as e:
            _cm.set_tun_bypass(d, "chain-2", False)
        self.assertEqual(str(e.exception), _cm.RESERVE_CYCLE_OFF)
        main["hops"][1]["parallel"] = ["@reserve2"]
        r1["hops"][0].pop("parallel")
        with self.assertRaises(ValueError) as e:
            _cm.set_parallel_main(d, "chain-3", True)
        self.assertEqual(str(e.exception), _cm.RESERVE2_CYCLE_OFF)
        # nothing reaches R2 from the main node any more: allowed
        main["hops"][1].pop("parallel")
        _cm.set_tun_bypass(d, "chain-3", False)
        self.assertNotIn("tun_bypass", r2)

    def test_default_all(self):
        d = _world()
        ordinary, main, r1, r2 = (_ch(d, c) for c in ("chain-4", "chain-1", "chain-2", "chain-3"))
        both = {0: ["@reserve", "@reserve2"], 1: ["@reserve", "@reserve2"]}
        self.assertEqual(_cm.pool_levels(ordinary, (), None, _ON2, enabled=True, data=d), both)
        self.assertEqual(_cm.pool_levels(main, (), None, _ON2, enabled=True, data=d), both)
        # never for the reserve chains (no automatic cross Р1 <-> Р2)
        self.assertEqual(_cm.pool_levels(r1, (), None, _ON2, enabled=True, data=d), {})
        self.assertEqual(_cm.pool_levels(r2, (), None, _ON2, enabled=True, data=d), {})
        # a level with its own list keeps it
        ordinary["hops"][0]["parallel"] = ["X"]
        self.assertEqual(_cm.pool_levels(ordinary, (), None, _ON2, enabled=True, data=d),
                         {1: ["@reserve", "@reserve2"]})
        # the old call: a pool without "reserve2" - slot 1 only, as before
        self.assertEqual(_cm.pool_levels(ordinary, (), None, {"default_all": True}, enabled=True, rsv=r1),
                         {1: ["@reserve"]})
        # slot 2 switched off / default_all off / parallel_nodes off
        off = {"default_all": True, "reserve2": {"enabled": False, "default_all": True}}
        self.assertEqual(_cm.pool_levels(ordinary, (), None, off, enabled=True, data=d), {1: ["@reserve"]})
        only2 = {"default_all": False, "reserve2": {"enabled": True, "default_all": True}}
        self.assertEqual(_cm.pool_levels(ordinary, (), None, only2, enabled=True, data=d), {1: ["@reserve2"]})
        self.assertEqual(_cm.pool_levels(ordinary, (), None, _ON2, enabled=False, data=d), {})
        # the main node never gets a slot that would close a cycle: R2 rides main
        d2 = _world(r2_bypass=False)
        self.assertEqual(_cm.pool_levels(_ch(d2, "chain-1"), (), None, _ON2, enabled=True, data=d2),
                         {0: ["@reserve"], 1: ["@reserve"]})
        # ... nor through R1 -> R2 -> main
        _ch(d2, "chain-2")["hops"][0]["parallel"] = ["@reserve2"]
        self.assertEqual(_cm.pool_levels(_ch(d2, "chain-1"), (), None, _ON2, enabled=True, data=d2), {})
        with mock.patch.object(_cm, "parallel_nodes_enabled", return_value=True):
            got, pooled = _cm.level_parallel(ordinary, 1, pool=_ON2, data=d)
        self.assertEqual((got, pooled), (["@reserve", "@reserve2"], True))


# ── donor ──
_NODES = [
    {"sid": "M0", "proto": "vless", "port": 1080, "running": True, "country": "Германия"},
    {"sid": "M1", "proto": "vless", "country": "Германия"},
    {"sid": "A0", "proto": "vless", "port": 1081, "running": True, "country": "Финляндия"},
    {"sid": "A1", "proto": "vless", "country": "Германия"},
    {"sid": "B0", "proto": "vless", "port": 1082, "running": True, "country": "Нидерланды"},
    {"sid": "B1", "proto": "vless", "country": "США"},
    {"sid": "C0", "proto": "vless", "port": 1083, "running": False, "country": "Польша"},
    {"sid": "C1", "proto": "vless", "country": "Германия"},
    {"sid": "W", "proto": "wireguard", "country": "Германия"},
    {"sid": "RS", "proto": "vless", "country": "Германия", "reserved": {"chain": "chain-9", "name": "Копии"}},
    {"sid": "RD", "proto": "vless", "country": "Германия", "chain_bridge": {"chain": "chain-8", "name": "Мост"}},
]


def _donor_world():
    d = {"chains": [
        {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "hops": [_px("M0"), _px("M1")]},
        {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": True,
         "hops": [_px("R0")]},
        {"id": "chain-5", "name": "A", "hops": [_px("A0"), _px("A1")]},
        {"id": "chain-6", "name": "B", "hops": [_px("B0"), _px("B1")]},
        {"id": "chain-7", "name": "C", "hops": [_px("C0"), _px("C1")]},
    ]}
    ok = {"running": True, "ok": True, "hops": [True, True], "par": {}, "units": [], "cands": {}}
    states = {
        "chain-1": {"running": True, "ok": False, "hops": [True, False], "par": {}},
        "chain-5": dict(ok, cands={"1": [{"sid": "A1", "ok": True, "ms": 300}], "0": [{"sid": "A0", "ms": 90}]}),
        "chain-6": dict(ok, cands={"1": [{"sid": "B1", "ok": True, "ms": 50}], "0": [{"sid": "B0", "ms": 40}]}),
        "chain-7": dict(ok, cands={"1": [{"sid": "C1", "ok": True, "ms": 100}], "0": [{"sid": "C0", "ms": 10}]}),
    }
    return d, states


class DonorModelTest(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "")
        p.start()
        self.addCleanup(p.stop)

    def test_enabled_and_recipient(self):
        self.assertTrue(_cm.donor_enabled(lambda k, d=None: d))
        self.assertFalse(_cm.donor_enabled(lambda k, d=None: False if k == "donor_nodes" else d))
        self.assertEqual((_cm.DONOR_KEY, _cm.DONOR_HOLD_S, _cm.DONOR_RELEASE_S, _cm.DONOR_BAD_S),
                         ("donor_nodes", 6.0, 60.0, 120.0))
        d, _s = _donor_world()
        self.assertEqual([_cm.donor_recipient(c) for c in d["chains"]], [True, True, False, False, False])
        self.assertTrue(_cm.donor_recipient({"reserve_node": 2}))

    def test_sources(self):
        d, states = _donor_world()
        states["chain-6"]["par"] = {"1": [{"sid": "B1", "ok": False, "main": True},
                                          {"sid": "@reserve", "ok": True, "active": True}]}
        states["chain-7"]["par"] = {"1": [{"sid": "C1", "ok": False, "main": True},
                                          {"sid": "X9", "ok": True, "ms": 77, "active": True}]}
        states["chain-5"]["hops"] = [True, False]
        rows = _cm.donor_sources(d, states, _NODES, skip_cid="chain-1")
        got = [(r["cid"], r["hop"], r["sid"], r["ms"], r["mode_hint"]) for r in rows]
        self.assertEqual(got, [("chain-5", 0, "A0", 90, "socket"), ("chain-6", 0, "B0", 40, "socket"),
                               ("chain-7", 0, "C0", 10, "socket"), ("chain-7", 1, "X9", 77, "url")])
        self.assertEqual(rows[0]["country"], "Финляндия")
        states["chain-7"]["ok"] = False
        self.assertNotIn("chain-7", {r["cid"] for r in _cm.donor_sources(d, states, _NODES)})

    def test_pick_ranking(self):
        d, states = _donor_world()
        main = d["chains"][0]
        # the last hop: the same exit country first (A1 DE 300, C1 DE 100, B1 US 50) -> C1
        p = _cm.donor_pick(d, main, 1, _NODES, None, states)
        self.assertEqual((p["sid"], p["from_cid"], p["from_name"], p["from_hop"], p["mode"], p["ms"]),
                         ("C1", "chain-7", "C", 1, "member", 100))
        self.assertEqual(_cm.donor_pick(d, main, 1, _NODES, None, states, skip=["C1"])["sid"], "A1")
        self.assertEqual(_cm.donor_pick(d, main, 1, _NODES, None, states, skip=["C1"], lent=["A1"])["sid"], "B1")
        self.assertIsNone(_cm.donor_pick(d, main, 1, _NODES, None, states, skip=["C1", "A1", "B1"],
                                         lent=["A0", "B0", "C0"]))
        # hop 1: running nodes only (C0 is down), hop 1 sources first, lower ms: B0 (40) over A0 (90); no members -
        # "via"
        p = _cm.donor_pick(d, main, 0, _NODES, None, states)
        self.assertEqual((p["sid"], p["from_hop"], p["mode"]), ("B0", 0, "via"))
        states["chain-1"]["par"] = {"0": [{"sid": "M0", "ok": False, "main": True}, {"sid": "@reserve", "ok": False}]}
        self.assertEqual(_cm.donor_pick(d, main, 0, _NODES, None, states)["mode"], "member")
        # not a recipient
        self.assertIsNone(_cm.donor_pick(d, d["chains"][2], 1, _NODES, None, states))
        # a reserve chain is a recipient too
        self.assertEqual(_cm.donor_pick(d, d["chains"][1], 0, _NODES, None, states)["sid"], "B0")

    def test_problem(self):
        d, _s = _donor_world()
        main = d["chains"][0]
        self.assertEqual(_cm.donor_problem(d["chains"][2], 1, "B1", _NODES, None, d), _cm.DONOR_NOT_RECIPIENT)
        self.assertEqual(_cm.donor_problem(main, 1, "B1", _NODES, None, d), "")
        self.assertEqual(_cm.donor_problem(main, 1, "RS", _NODES, None, d),
                         _cm.DONOR_RESERVED.format(name="Копии"))
        self.assertEqual(_cm.donor_problem(main, 1, "W", _NODES, None, d), _cm.DONOR_WG_URL)
        self.assertIn("едет по цепочке", _cm.donor_problem(main, 1, "RD", _NODES, None, d))
        self.assertEqual(_cm.donor_problem(main, 0, "C0", _NODES, None, d), _cm.DONOR_NOT_RUNNING)
        self.assertEqual(_cm.donor_problem(main, 0, "B0", _NODES, None, d), "")
        # the reserve member checks come first (its own hop 1 proxy)
        base = _cm.parallel_candidate_problem(main, 1, "M0", _NODES, None, enabled=True)
        self.assertTrue(base)
        self.assertEqual(_cm.donor_problem(main, 1, "M0", _NODES, None, d), base)
        self.assertEqual(_cm.donor_problem(main, 1, "@reserve", _NODES, None, d), _cm.DONOR_SPECIAL)
        # the donor bypasses PAR_OFF and MAX_PARALLEL
        main["hops"][1]["parallel"] = ["@reserve", "X1", "X2"]
        with mock.patch.object(_cm, "parallel_nodes_enabled", lambda get=None: False):
            self.assertEqual(_cm.donor_problem(main, 1, "B1", _NODES, None, d), "")
        with mock.patch.object(_cm, "watcher_hold", lambda sid, now=None: "held"):
            self.assertEqual(_cm.donor_problem(main, 1, "B1", _NODES, None, d), "held")

    def test_main_protected_sids_and_reserve_never_borrows_from_main(self):
        """Main 1 & Main 2 proxies (hops, units, parallels) are protected even when Main is dead/killswitch;
        Reserve (R1/R2) never borrows from Main 1/2, donor_problem returns DONOR_MAIN_PROTECTED, and
        _outranks / bridge_holders / tun_held_sids enforce strict Main-over-Reserve priority."""
        d = {"chains": [
            {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "hops": [
                _px("M0", parallel=["@reserve", "MP1"]),
                _px("M1", parallel=["MP2"]),
            ], "unit": {"id": "unit-1"}, "subs": [
                {"id": "unit-2", "ref": "MU2", "hop": _px("MU2", parallel=["@reserve2", "MUP2"])},
            ]},
            {"id": "chain-m2", "name": "Главный узел 2", "service": "system_tun_2", "hops": [
                _px("M2_0", parallel=["M2P1"]),
            ]},
            {"id": "chain-2", "name": "Резервный узел", "reserve_node": True, "tun_bypass": False,
             "hops": [_px("R1a")]},
            {"id": "chain-3", "name": "Резервный узел 2", "reserve_node": 2, "tun_bypass": False,
             "hops": [_px("R2a")]},
            {"id": "chain-5", "name": "Обычная", "hops": [_px("M0"), _px("A1")]},
        ]}
        # 1. main_protected_sids collects all hop refs, unit refs, and parallel members across BOTH Main 1 & Main 2
        prot = _cm.main_protected_sids(d)
        self.assertEqual(prot, {"M0", "M1", "MP1", "MP2", "MU2", "MUP2", "M2_0", "M2P1"})
        self.assertNotIn("@reserve", prot)
        self.assertNotIn("@reserve2", prot)

        nodes = _NODES + [
            {"sid": "M2_0", "proto": "vless", "port": 1090, "running": True, "country": "Германия"},
            {"sid": "R1a", "proto": "vless", "port": 1091, "running": True, "country": "Германия"},
            {"sid": "R2a", "proto": "vless", "port": 1092, "running": True, "country": "Германия"},
            {"sid": "MP1", "proto": "vless", "port": 1093, "running": True, "country": "Германия"},
            {"sid": "MU2", "proto": "vless", "port": 1094, "running": True, "country": "Германия"},
        ]
        # 2. donor_sources(..., exclude_main=True) excludes Main 1 and Main 2
        states = {
            "chain-1": {"running": True, "ok": True, "hops": [True, True], "par": {}, "cands": {}},
            "chain-m2": {"running": True, "ok": True, "hops": [True], "par": {}, "cands": {}},
            "chain-5": {"running": True, "ok": True, "hops": [True, True], "par": {}, "cands": {}},
        }
        all_cids = {r["cid"] for r in _cm.donor_sources(d, states, nodes, exclude_main=False)}
        no_main_cids = {r["cid"] for r in _cm.donor_sources(d, states, nodes, exclude_main=True)}
        self.assertIn("chain-1", all_cids)
        self.assertIn("chain-m2", all_cids)
        self.assertNotIn("chain-1", no_main_cids)
        self.assertNotIn("chain-m2", no_main_cids)
        self.assertIn("chain-5", no_main_cids)

        # 3. donor_problem returns DONOR_MAIN_PROTECTED when Reserve tries ANY Main-protected sid
        # (even if that sid is also on an ordinary chain and even if Main is dead/stopped!)
        r1, r2, main1, main2 = (_ch(d, cid) for cid in ("chain-2", "chain-3", "chain-1", "chain-m2"))
        for sid in ("M0", "M1", "MP1", "MU2", "M2_0"):
            self.assertEqual(_cm.donor_problem(r1, 0, sid, nodes, None, d), _cm.DONOR_MAIN_PROTECTED, sid)
            self.assertEqual(_cm.donor_problem(r2, 0, sid, nodes, None, d), _cm.DONOR_MAIN_PROTECTED, sid)
        # Ordinary proxy A1 is still allowed for Reserve on hop 1
        r1_two = dict(r1, hops=[_px("R1a"), _px("R2a")])
        self.assertEqual(_cm.donor_problem(r1_two, 1, "A1", nodes, None, d), "")

        # 4. donor_pick for R1 and R2 NEVER picks from Main 1 or Main 2 even when Main 1/2 are the ONLY live chains
        only_main_states = {
            "chain-1": {"running": True, "ok": True, "hops": [True, True], "par": {}, "cands": {}},
            "chain-m2": {"running": True, "ok": True, "hops": [True], "par": {}, "cands": {}},
        }
        self.assertIsNone(_cm.donor_pick(d, r1, 0, nodes, None, only_main_states))
        self.assertIsNone(_cm.donor_pick(d, r2, 0, nodes, None, only_main_states))
        # Even if ordinary chain-5 is up on M0 (which is Main 1's hop 0), R1/R2 must NOT pick M0!
        ord_shares_m0 = {
            "chain-1": {"running": False, "ok": False, "hops": [False, False], "par": {}, "cands": {}},
            "chain-5": {"running": True, "ok": True, "hops": [True, True], "par": {}, "cands": {}},
        }
        self.assertIsNone(_cm.donor_pick(d, r1, 0, nodes, None, ord_shares_m0))

        # 5. _outranks, bridge_holders, and tun_held_sids enforce strict Main-over-Reserve priority
        # Reserve has manual (non-favorites) hop 1 -> STILL never outranks Main 1 or Main 2!
        self.assertFalse(_cm._outranks(d, r1, main1))
        self.assertFalse(_cm._outranks(d, r2, main2))
        self.assertTrue(_cm._outranks(d, main1, r1))
        self.assertTrue(_cm._outranks(d, main2, r2))
        # bridge_holders for Main excludes Reserve chains R1 and R2 (even with shared_vless=False)
        h_main1 = _cm.bridge_holders(d, main1, nodes=nodes, shared_vless=False)
        self.assertNotIn("R1a", h_main1)
        self.assertNotIn("R2a", h_main1)
        # bridge_holders for Reserve still includes Main 1 and Main 2 when shared_vless=False
        h_r1 = _cm.bridge_holders(d, r1, nodes=nodes, shared_vless=False)
        self.assertIn("M0", h_r1)
        self.assertIn("M2_0", h_r1)
        # tun_held_sids ignores Reserve chains even when tun_bypass=False
        held = _cm.tun_held_sids(d)
        self.assertNotIn("R1a", held)
        self.assertNotIn("R2a", held)
        self.assertIn("M0", held)  # ordinary chain-5 holds M0 (tun_bypass not set)

    def test_node_hop_pool_candidates_holders_bind_sets_and_next(self):
        """Auto node_hop (AmneziaWG exit): pool_candidates allows NODE_HOP_PROTOS on index==node_index(chain),
        rejects chain_bridge/node_hop_holders/watcher_hold/no-port, bind_sets picks the first free proxy instead of
        colliding on union[0], and next_set_node advances to the next free proxy."""
        import unittest.mock as _mock
        def _mk(sid, proto, port, running=True):
            return {"sid": sid, "name": sid, "proto": proto, "port": port, "running": running}
        nodes = [
            _mk("M0", "amneziawg", 1350),
            _mk("M2_0", "amneziawg", 1351),
            _mk("R1_0", "vless", 1101),
            _mk("R2_0", "vless", 1102),
            _mk("AWG1", "amneziawg", 1371),
            _mk("AWG2", "amneziawg", 1372),
            _mk("AWG3", "amneziawg", 1373),
            _mk("AWG4", "amneziawg", 1374),
            _mk("AWG_NOPORT", "amneziawg", 0, False),
        ]
        # AWG1 is riding Main 1 (chain-1) via chain_bridge; AWG2 is paused by Watcher
        nodes[4]["chain_bridge"] = {"chain": "chain-1", "name": "Главный узел", "port": 2023}
        d = {
            "sets": [{"id": "set-14", "name": "awg_exit", "types": ["amneziawg"],
                      "proxies": ["AWG1", "AWG2", "AWG3", "AWG4", "AWG_NOPORT"]}],
            "chains": [
                {"id": "chain-1", "name": "Главный узел", "service": "system_tun", "exit_node": True, "node_hop": 1,
                 "hops": [_px("M0"), {"kind": "proxy", "ref": "AWG1", "auto": True, "sets": ["set-14"],
                                      "pool": ["AWG1", "AWG2", "AWG3", "AWG4", "AWG_NOPORT"]}]},
                {"id": "chain-m2", "name": "Главный узел 2", "service": "system_tun", "main_slot": 2,
                 "exit_node": True, "node_hop": 1,
                 "hops": [_px("M2_0"), {"kind": "proxy", "ref": "AWG1", "auto": True, "sets": ["set-14"],
                                        "pool": ["AWG1", "AWG2", "AWG3", "AWG4", "AWG_NOPORT"]}]},
                {"id": "chain-r1", "name": "Резервный узел", "reserve_node": True, "exit_node": True, "node_hop": 1,
                 "hops": [_px("R1_0"), {"kind": "proxy", "ref": "AWG4", "auto": True, "sets": ["set-14"],
                                        "pool": ["AWG4", "AWG3"]}]},
            ],
        }
        main1, main2, r1 = (_ch(d, cid) for cid in ("chain-1", "chain-m2", "chain-r1"))
        with _mock.patch.object(_cm, "watcher_hold", side_effect=lambda sid, now=None: "узел на паузе Watcher" if sid == "AWG2" else ""), \
             _mock.patch.object(_cm, "main2_enabled", return_value=True):
            # On Main 2's node_hop (index == 1 == node_index): AWG3 is free, AWG1 rides Main 1, AWG2 on Watcher hold,
            # AWG4 held by Reserve 1 (not picked when free AWG3 exists), AWG_NOPORT has no port.
            cands = {c["sid"]: c["why"] for c in _cm.pool_candidates(main2, 1, nodes=nodes, data=d)}
            self.assertEqual(cands["AWG3"], "")
            self.assertIn("узел уже едет по цепочке", cands["AWG1"])
            self.assertIn("Watcher", cands["AWG2"])
            self.assertIn("узел уже занят цепочкой", cands["AWG4"])
            self.assertEqual(cands["AWG_NOPORT"], "у узла нет порта")

            # Ordinary non-node-hop still rejects AmneziaWG with "автоподбором не берётся"
            plain = {"id": "chain-ord", "hops": [_px("R1_0"), _px("R2_0")]}
            cands_ord = {c["sid"]: c["why"] for c in _cm.pool_candidates(plain, 1, sids=["AWG3"], nodes=nodes, data=d)}
            self.assertIn("автоподбором не берётся", cands_ord["AWG3"])

            # next_set_node on Main 2's node_hop advances straight to free AWG3 (skipping AWG1, AWG2, AWG4)
            self.assertEqual(_cm.next_set_node(d, main2, 1, nodes=nodes), "AWG3")

            # bind_sets on a new chain's AmneziaWG exit picks free AWG3 instead of colliding on union[0] (AWG1)
            r2 = {"id": "chain-r2", "name": "Резервный узел 2", "reserve_node": 2, "exit_node": True, "node_hop": 1,
                  "hops": [_px("R2_0"), _px("M0")]}
            d["chains"].append(r2)
            _cm.bind_sets(d, r2, 1, ["set-14"], nodes=nodes)
            self.assertEqual(r2["hops"][1]["ref"], "AWG3")


if __name__ == "__main__":
    unittest.main()
