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


if __name__ == "__main__":
    unittest.main()
