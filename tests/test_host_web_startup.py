"""Lean startup (16.11.2026, SYSTEM_PROFILE_SPEC.md 27.7, MODS_CONTRACT.md "Lean startup"): with Auto-Rotation the
Watcher starts / keeps up only the rotation set (N VLESS + M AmneziaWG), the always-watched flags and of the chain
pools only what the chains use now (refs / prefs of hops and units, service nodes, exits) plus
"chains_bridge_reserve" spares per chain; the chains mod starts the next stopped candidates on demand.

Covered: the pure selection (chains_model.start_tiers / needed_nodes with `reserve`, lean_reserve), the startup set
of the Watcher (proxy_watcher.startup_set over fake proxies), the on-demand start of the chains mod (Units.repick of a
unit in killswitch with a silent running pool, Watcher._start_on_demand of a plain chain) and the Options keys of the
web (settings.get / settings.apply: lean_startup, chains_bridge_reserve). settings.json is the tests' temp one."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "mods" / "chains"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import auto_rotation  # noqa: E402
import chains_model  # noqa: E402
import proxy_watcher  # noqa: E402
import settings_manager  # noqa: E402

SET2 = [f"Proxy-{n}" for n in range(30, 50)]               # a favorites set of 20 VLESS bridges
AWG = [f"Proxy-{n}" for n in range(200, 235)]              # 35 AmneziaWG of an auto pool


def service_chain(cid, node, ref, unit_ref, pref="", port=1910):
    hop1 = {"kind": "proxy", "ref": ref, "auto": True, "sets": ["set-2"], "set": "set-2", "pool": list(SET2),
            "pool_source": "bridge", "pool_exclude": [], "pref": pref, "bridge_src": "sets"}
    sub_hop = dict(hop1, ref=unit_ref, pref="")
    return {"id": cid, "name": cid, "auto": True, "service": "on_bridge", "node": node, "port": port + 50,
            "bridge_port": port + 150,
            "hops": [hop1, {"kind": "proxy", "ref": node}],
            "subs": [{"id": "unit-2", "ref": unit_ref, "port": port, "bridge_port": port + 99, "hop": sub_hop}]}


def data_live_like():
    """Shaped as the live config of 16.11.2026: service chains on one favorites set (2 units each), an AmneziaWG chain
    with 3 units on an explicit pool of 35, a locked WireGuard hop with a pool, a stopped (non-auto) chain."""
    chains = [
        {"id": "chain-8", "name": "work.wg", "auto": True,
         "hops": [{"kind": "proxy", "ref": "Proxy-7", "lock": True, "fast": True, "auto": True,
                   "pool": ["Proxy-7", "Proxy-240", "Proxy-241", "Proxy-242"]}]},
        service_chain("chain-13", "Proxy-237", "Proxy-30", "Proxy-31", pref="Proxy-191"),
        service_chain("chain-14", "Proxy-243", "Proxy-32", "Proxy-33", port=1911),
        {"id": "chain-20", "name": "awg", "auto": True, "port": 1990,
         "hops": [{"kind": "proxy", "ref": "Proxy-200", "type": "amneziawg", "auto": True,
                   "sets": ["all:amneziawg"], "set": "all:amneziawg", "pool": list(AWG)}],
         "subs": [{"id": f"unit-{i + 1}", "ref": f"Proxy-20{i}", "port": 1930 + i, "bridge_port": 0,
                   "hop": {"kind": "proxy", "ref": f"Proxy-20{i}", "type": "amneziawg", "auto": True,
                           "sets": ["all:amneziawg"], "set": "all:amneziawg", "pool": list(AWG)}} for i in (1, 2)]},
        {"id": "chain-30", "name": "off", "auto": False,
         "hops": [{"kind": "proxy", "ref": "Proxy-60", "auto": True, "pool": ["Proxy-60", "Proxy-61"]}]},
    ]
    sets = [{"id": "set-2", "name": "VLESS", "type": "vless", "types": ["vless"], "proxies": list(SET2)}]
    return {"version": 1, "chains": chains, "sets": sets}


NO_APPS = {"version": 1, "watcher": False, "instances": []}


class Inst:
    """A proxy as the Watcher sees it (duck typed like gui.ProxyInstance)."""

    def __init__(self, sid, url="vless://x@h:443", system=False, work=False, telegram=False, bridge=False,
                 running=False, reserved=False, chain_bridge=None):
        self.cfg = {"sid": sid, "url": url}
        if reserved:
            self.cfg["chain_reserve"] = {"chain": "chain-99", "name": "r"}
        self._f = dict(system=system, work=work, telegram=telegram, bridge=bridge)
        self.running, self.is_transitioning = running, False
        self._cb = chain_bridge

    def is_system_proxy(self):
        return self._f["system"]

    def is_work_proxy(self):
        return self._f["work"]

    def is_telegram_proxy(self):
        return self._f["telegram"]

    def is_bridge_node(self):
        return self._f["bridge"]

    def chain_bridge(self):
        return self._cb

    def is_reserved(self):
        return "chain_reserve" in self.cfg


def all_insts():
    sids = {"Proxy-7", "Proxy-191", "Proxy-237", "Proxy-243", *SET2, *AWG, "Proxy-240", "Proxy-241", "Proxy-242",
            "Proxy-60", "Proxy-61"}
    sids |= {f"Proxy-{n}" for n in range(100, 140)}         # 40 VLESS for the rotation
    out = []
    for sid in sorted(sids, key=lambda s: int(s.split("-")[1])):
        url = "amneziawg://k@h:51820" if sid in AWG else "vless://x@h:443"
        out.append(Inst(sid, url, system=sid in ("Proxy-237", "Proxy-243"), work=sid == "Proxy-7",
                        bridge=sid == "Proxy-191"))
    return out


# ── the pure selection ──
class LeanSelectionTest(unittest.TestCase):
    def test_full_mode_is_unchanged(self):
        tiers = chains_model.start_tiers(data_live_like(), NO_APPS, [], None)
        self.assertTrue(set(SET2) <= set(tiers))                       # every member of the favorites set
        self.assertTrue(set(AWG) <= set(tiers))                        # every member of the AmneziaWG pool
        self.assertTrue({"Proxy-240", "Proxy-241", "Proxy-242"} <= set(tiers))   # locked hop: pool too (as before)
        self.assertNotIn("Proxy-60", tiers)                            # a chain not kept up: nothing

    def test_lean_takes_refs_units_prefs_and_service_nodes(self):
        tiers = chains_model.start_tiers(data_live_like(), NO_APPS, [], 0)
        self.assertEqual(set(tiers), {"Proxy-7", "Proxy-30", "Proxy-31", "Proxy-191", "Proxy-237",
                                      "Proxy-32", "Proxy-33", "Proxy-243", "Proxy-200", "Proxy-201", "Proxy-202"})
        self.assertEqual(tiers["Proxy-237"], chains_model.TIER_HOP)    # the service node after its bridges
        self.assertEqual(tiers["Proxy-31"], chains_model.TIER_HOP1)

    def test_lean_spares_per_chain_never_shared(self):
        base = set(chains_model.start_tiers(data_live_like(), NO_APPS, [], 0))
        tiers = chains_model.start_tiers(data_live_like(), NO_APPS, [], 2)
        spares = set(tiers) - base
        # chain-13 / chain-14 share set-2: each gets its own 2; chain-20 2 of the AWG pool; locked chain-8 none
        self.assertEqual(spares, {"Proxy-34", "Proxy-35", "Proxy-36", "Proxy-37", "Proxy-203", "Proxy-204"})
        self.assertFalse({"Proxy-240", "Proxy-241", "Proxy-242"} & set(tiers))

    def test_spares_do_not_depend_on_the_instances_asked(self):
        # the Watcher asks for one proxy too (watcher_allows -> is_chain_node([inst])): the same answer as for all
        insts = all_insts()
        full = set(chains_model.start_tiers(data_live_like(), NO_APPS, insts, 1))
        for inst in insts:
            one = set(chains_model.start_tiers(data_live_like(), NO_APPS, [inst], 1))
            self.assertEqual(inst.cfg["sid"] in one, inst.cfg["sid"] in full, inst.cfg["sid"])

    def test_exit_riding_a_chain_is_kept(self):
        insts = all_insts() + [Inst("Proxy-500", chain_bridge={"chain": "chain-13", "port": 2009})]
        tiers = chains_model.start_tiers(data_live_like(), NO_APPS, insts, 1)
        self.assertEqual(tiers["Proxy-500"], chains_model.TIER_EXIT)

    def test_group_hop_keeps_first_and_spares(self):
        apps = {"version": 1, "watcher": True, "instances": [
            {"id": "a1", "auto": True, "apps": [{"sys": "x1", "exe": "x.exe", "subs": [
                {"id": "g1", "proto": "proxy", "proxies": ["Proxy-100", "Proxy-101", "Proxy-102", "Proxy-103"]}]}]}]}
        data = {"version": 1, "sets": [], "chains": [
            {"id": "chain-1", "auto": True, "hops": [{"kind": "group", "ref": "a1/x1/g1"},
                                                     {"kind": "proxy", "ref": "Proxy-120"}]}]}
        with mock.patch.object(chains_model, "_group_sub",
                               return_value=(None, None, apps["instances"][0]["apps"][0]["subs"][0])):
            full = chains_model.start_tiers(data, apps, [], None)
            lean = chains_model.start_tiers(data, apps, [], 1)
        self.assertTrue({"Proxy-100", "Proxy-101", "Proxy-102", "Proxy-103", "Proxy-120"} <= set(full))
        self.assertEqual(set(lean), {"Proxy-100", "Proxy-101", "Proxy-120"})

    def test_lean_reserve_setting(self):
        self.assertEqual(chains_model.lean_reserve(lambda k, d=None: d), chains_model.DEFAULT_LEAN_RESERVE)
        self.assertIsNone(chains_model.lean_reserve({"lean_startup": False}.get))
        self.assertEqual(chains_model.lean_reserve({"chains_bridge_reserve": 3}.get), 3)
        self.assertEqual(chains_model.lean_reserve({"chains_bridge_reserve": 99}.get), chains_model.MAX_LEAN_RESERVE)
        self.assertEqual(chains_model.lean_reserve({"chains_bridge_reserve": -4}.get), 0)
        self.assertEqual(chains_model.lean_reserve({"chains_bridge_reserve": "x"}.get), chains_model.DEFAULT_LEAN_RESERVE)
        self.assertEqual(chains_model.lean_reserve({"chains_bridge_reserve": True}.get), chains_model.DEFAULT_LEAN_RESERVE)

    def test_needed_nodes_follows_the_setting(self):
        settings_manager.save_settings({})
        data = data_live_like()
        self.assertEqual(len(chains_model.needed_nodes([], data, NO_APPS)), 11 + 3)   # default: lean, 1 spare/chain
        settings_manager.set_setting("lean_startup", False)
        self.assertTrue(set(AWG) <= chains_model.needed_nodes([], data, NO_APPS))
        self.assertEqual(len(chains_model.needed_nodes([], data, NO_APPS, reserve=0)), 11)
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["lean_startup"], True)
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["chains_bridge_reserve"], chains_model.DEFAULT_LEAN_RESERVE)


# ── what the Watcher starts at program start ──
class StartupSetTest(unittest.TestCase):
    MEMBERS = {f"Proxy-{n}" for n in range(100, 115)} | {"Proxy-220", "Proxy-221", "Proxy-222", "Proxy-223",
                                                         "Proxy-224"}            # 15 VLESS + 5 AmneziaWG

    def setUp(self):
        settings_manager.save_settings({"auto_rotation_enabled": True, "watcher_enabled": True,
                                        "watcher_targets": ["all"], "chains": data_live_like(), "apps": NO_APPS})
        self.p = mock.patch.object(auto_rotation, "is_member",
                                   side_effect=lambda inst, scope=None, include_pending=False:
                                   inst.cfg["sid"] in self.MEMBERS)
        self.p.start()
        self.addCleanup(self.p.stop)

    def sids(self):
        return {i.cfg["sid"] for i in proxy_watcher.startup_set(all_insts(), ["all"])}

    def test_lean_startup_is_rotation_plus_flags_plus_chain_minimum(self):
        got = self.sids()
        chain_min = {"Proxy-7", "Proxy-30", "Proxy-31", "Proxy-191", "Proxy-237", "Proxy-32", "Proxy-33",
                     "Proxy-243", "Proxy-200", "Proxy-201", "Proxy-202"}
        spares = {"Proxy-34", "Proxy-35", "Proxy-203"}                     # 1 per kept chain with an auto pool
        self.assertEqual(got, self.MEMBERS | chain_min | spares)
        self.assertEqual(len(got), 20 + 11 + 3)

    def test_lean_off_starts_every_pool_member(self):
        settings_manager.set_setting("lean_startup", False)
        got = self.sids()
        self.assertTrue(set(SET2) | set(AWG) <= got)
        self.assertEqual(len(got), 77)                                   # 20 + 35 pool, 15 rotation, 7 more

    def test_running_proxies_are_not_in_the_startup_set(self):
        insts = all_insts()
        for i in insts:
            if i.cfg["sid"] in ("Proxy-30", "Proxy-100"):
                i.running = True
        got = {i.cfg["sid"] for i in proxy_watcher.startup_set(insts, ["all"])}
        self.assertNotIn("Proxy-30", got)
        self.assertNotIn("Proxy-100", got)

    def test_chain_pool_members_outside_lean_set_are_not_revived(self):
        reviver = proxy_watcher.Reviver(clock=lambda: 0.0)
        insts = all_insts()
        lean_out = next(i for i in insts if i.cfg["sid"] == "Proxy-45")        # set-2, neither ref nor spare
        self.assertFalse(proxy_watcher.is_watched(lean_out, ["all"]))
        self.assertNotIn(lean_out, reviver.due(insts, ["all"], True))
        settings_manager.set_setting("lean_startup", False)
        self.assertTrue(proxy_watcher.is_watched(lean_out, ["all"]))


# ── extra startup reserve beyond the model (startup_extra_reserve) ──
class FakeHealth:
    def __init__(self, scores):
        self.scores = scores

    def key(self, inst):
        return inst.cfg["sid"]

    def stats(self, key):
        return {"samples": 9, "consecutive_fails": 3 if key == "dead" else 0}

    def score(self, key):
        return self.scores.get(key, 0.0)


def cand(sid, kind="vless", running=False, healthy=False, key=None, manual=False):
    return auto_rotation.Cand(sid=sid, kind=kind, key=key or sid, running=running, healthy=healthy,
                              manual_stop=manual)


class ExtraReserveTest(unittest.TestCase):
    def snap(self):
        cands = [cand("Proxy-1"), cand("Proxy-2"), cand("Proxy-3", "awg"), cand("Proxy-4"),
                 cand("Proxy-5", running=True, healthy=True),                    # up already: costs nothing
                 cand("Proxy-6", key="dead"),                                     # failing now
                 cand("Proxy-7", manual=True),                                    # stopped by the user
                 cand("Proxy-8", "awg")]
        return auto_rotation.Snapshot(scope="", cands=cands)

    def test_next_best_beyond_the_set_both_kinds(self):
        health = FakeHealth({"Proxy-1": 90, "Proxy-2": 50, "Proxy-3": 80, "Proxy-4": 70, "Proxy-8": 10,
                             "dead": 99, "Proxy-7": 99})
        sc = {"members": {"vless": ["Proxy-1"], "awg": []}, "pending": {"Proxy-4": 1.0}}
        self.assertEqual(auto_rotation.extra_reserve(self.snap(), sc, 2, health), ["Proxy-3", "Proxy-2"])
        self.assertEqual(auto_rotation.extra_reserve(self.snap(), sc, 9, health), ["Proxy-3", "Proxy-2", "Proxy-8"])
        self.assertEqual(auto_rotation.extra_reserve(self.snap(), sc, 0, health), [])

    def test_setting(self):
        get = lambda d: (lambda k, default=None: d.get(k, default))
        self.assertEqual(auto_rotation.get_extra(get({})), 0)
        self.assertEqual(auto_rotation.get_extra(get({"startup_extra_reserve": 4})), 4)
        self.assertEqual(auto_rotation.get_extra(get({"startup_extra_reserve": 500})), auto_rotation.MAX_EXTRA)
        self.assertEqual(auto_rotation.get_extra(get({"startup_extra_reserve": -1})), 0)
        self.assertEqual(auto_rotation.get_extra(get({"startup_extra_reserve": "x"})), 0)
        self.assertEqual(settings_manager.DEFAULT_SETTINGS["startup_extra_reserve"], 0)

    def test_startup_extras_over_live_like_proxies(self):
        settings_manager.save_settings({"auto_rotation_enabled": True, "chains": data_live_like(), "apps": NO_APPS,
                                        "startup_extra_reserve": 3})
        health = FakeHealth({"Proxy-139": 95, "Proxy-138": 90, "Proxy-31": 99, "Proxy-210": 85})
        with mock.patch.object(auto_rotation, "state", return_value=auto_rotation.RotationState()):
            got = auto_rotation.startup_extras(all_insts(), "", None, health)
        # Proxy-31 is a chain unit's bridge (pinned): never part of the reserve
        self.assertEqual(got, ["Proxy-139", "Proxy-138", "Proxy-210"])
        settings_manager.set_setting("startup_extra_reserve", 0)
        self.assertEqual(auto_rotation.startup_extras(all_insts(), "", None, health), [])


# ── on-demand start of the chains mod ──
import chains_failover as cf  # noqa: E402
import chains_units  # noqa: E402
import chains_watcher  # noqa: E402
from tests import test_chains_failover as tf  # noqa: E402

_OLD = {}


def setUpModule():
    _OLD["fails"], _OLD["par"] = cf.FAILS_TO_SWITCH, chains_watcher.PARALLEL
    cf.FAILS_TO_SWITCH = 2
    chains_watcher.PARALLEL = False


def tearDownModule():
    cf.FAILS_TO_SWITCH, chains_watcher.PARALLEL = _OLD["fails"], _OLD["par"]


NODES4 = tf.NODES + [tf.node("Proxy-4", 1264, "Швеция", bridge=True, running=False)]


class OnDemandUnitsTest(tf.RunnerBase):
    def setUp(self):
        settings_manager.save_settings({})
        self.make(nodes=NODES4)
        self.add_subs(2)
        self.w.step()
        self.u.tick(self.cid())

    def kill_running_bridges(self):
        for p in (1262, 1310, 1263):
            self.rt.alive.pop(p, None)
        for _ in range(3):                    # probes every PROBE_EVERY_S, killswitch after FAIL_SPAN_S (f201218)
            self.clock.now += max(chains_units.PROBE_EVERY_S, chains_units.FAIL_SPAN_S / 2) + 1
            self.u.tick(self.cid())

    def test_silent_pool_starts_the_next_stopped_bridge_and_repick_takes_it(self):
        self.kill_running_bridges()
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))
        self.assertIn(1264, self.host.started)                           # NODE_START of Proxy-4
        self.assertTrue(any("starting on demand: Proxy-4" in x and "reason=pool_empty" in x for x in self.logs))
        n = len(self.host.started)
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))             # not shown running yet: no new starts
        self.assertEqual(len(self.host.started), n)
        for nd in self.host.nodes:                                        # the host started it
            if nd["sid"] == "Proxy-4":
                nd["running"] = True
        self.rt.alive[1264] = 40
        self.w.step()                                                     # the units get the fresh NODE_LIST
        self.u.repick(self.cid(), "unit-1")
        line = [x for x in self.logs if "killswitch lifted" in x]
        self.assertTrue(line and "Proxy-4" in line[-1], self.logs[-5:])

    def test_lean_off_starts_nothing_on_demand(self):
        settings_manager.set_setting("lean_startup", False)
        self.kill_running_bridges()
        before = list(self.host.started)
        self.assertFalse(self.u.repick(self.cid(), "unit-1"))
        self.assertEqual(self.host.started, before)

    def test_untried_candidates_first_after_the_gap(self):
        full = [{"sid": "Proxy-4", "port": 1264, "running": False}, {"sid": "Proxy-5", "port": 1265, "running": False},
                {"sid": "Proxy-6", "port": 1266, "running": False}]
        calls = []
        self.w._start_stopped = lambda chain, cands, nodes, apps: calls.append([c[0] for c in cands])
        run = self.u.runs[self.cid()]
        self.u._start_more(run, "unit-1", full, set())
        self.assertEqual(calls, [["Proxy-4", "Proxy-5"]])                # ON_DEMAND_START = 2, pool order
        self.u._start_more(run, "unit-1", full, set())
        self.assertEqual(len(calls), 1)                                   # within the gap: wait
        self.clock.now += chains_units.ON_DEMAND_GAP_S + 1
        self.u._start_more(run, "unit-1", full, {"Proxy-5"})              # Proxy-5 refused lately
        self.assertEqual(calls[-1], ["Proxy-6", "Proxy-4"])               # never tried first


class OnDemandPlainChainTest(tf.RunnerBase):
    def test_plain_chain_without_live_hop1_starts_stopped_pool_members(self):
        settings_manager.save_settings({})
        nodes = [dict(n, running=False) if n["sid"] in ("Proxy-1", "Proxy-2", "Proxy-3") else n for n in tf.NODES]
        nodes.append(tf.node("Proxy-4", 1264, "Швеция", bridge=True, running=False))
        self.make(nodes=nodes)
        self.w.log = self.logs.append
        self.w.step()
        # hop 1 (Proxy-1) is started by _keep_up as before; ON_DEMAND_START more of its pool on demand
        self.assertEqual(self.host.started, [1262, 1310, 1263])
        self.assertTrue(any("starting on demand: Proxy-2, Proxy-3" in x for x in self.logs), self.logs)
        self.w.step()                                                     # not shown running yet: nothing more
        self.assertEqual(self.host.started, [1262, 1310, 1263])

    def test_lean_off_plain_chain_starts_only_hop1(self):
        settings_manager.save_settings({"lean_startup": False})
        nodes = [dict(n, running=False) if n["sid"] in ("Proxy-1", "Proxy-2", "Proxy-3") else n for n in tf.NODES]
        self.make(nodes=nodes)
        self.w.step()
        self.assertEqual(self.host.started, [1262])


# ── Options of the web: lean_startup / chains_bridge_reserve ──
class OptionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tkinter as tk
        from tests import test_host_web_settings as base
        cls.base = base
        cls.root = tk.Tk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        import tempfile

        import autostart
        import host_web
        from host_web import settings as hs
        settings_manager.save_settings({})
        tmp = Path(tempfile.mkdtemp(prefix="v2s_hw_startup_"))
        self.patches = [mock.patch.object(autostart, "is_supported", return_value=True),
                        mock.patch.object(host_web, "token_path", return_value=tmp / "web_token"),
                        mock.patch.object(hs, "tg_dispatcher", return_value=self.base.FakeDisp())]
        for p in self.patches:
            p.start()
        self.app = self.base.FakeApp(self.root)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def call(self, op, args=None):
        from host_web import call
        return call(self.app, op, args or {})

    def test_get_defaults_and_meta(self):
        d = self.call("settings.get")
        self.assertIs(d["values"]["lean_startup"], True)
        self.assertEqual(d["values"]["chains_bridge_reserve"], 1)
        self.assertEqual(d["meta"]["chains_reserve"], {"min": 0, "max": 10, "default": 1})
        self.assertEqual(d["meta"]["applied"]["lean_startup"], "now")
        self.assertEqual(d["meta"]["applied"]["chains_bridge_reserve"], "now")
        self.assertEqual(d["values"]["startup_extra_reserve"], 0)
        self.assertEqual(d["meta"]["extra_reserve"], {"min": 0, "max": 50, "default": 0})
        self.assertEqual(d["meta"]["applied"]["startup_extra_reserve"], "restart")

    def test_apply_extra_reserve(self):
        r = self.call("settings.apply", {"values": {"startup_extra_reserve": 7}})
        self.assertEqual(r["applied"], {"startup_extra_reserve": "restart"})
        self.assertEqual(auto_rotation.get_extra(), 7)
        self.assertTrue(any("startup reserve beyond the model 15+5: 7" in x for x in self.app.logs))
        r = self.call("settings.apply", {"values": {"startup_extra_reserve": 999}})
        self.assertEqual(r["values"]["startup_extra_reserve"], 50)

    def test_apply_off_and_reserve_clamped(self):
        r = self.call("settings.apply", {"values": {"lean_startup": False}})
        self.assertEqual(r["applied"], {"lean_startup": "now"})
        self.assertIs(r["values"]["lean_startup"], False)
        self.assertIs(settings_manager.get_setting("lean_startup", True), False)
        self.assertIsNone(chains_model.lean_reserve())
        self.assertTrue(any("lean startup: off" in x for x in self.app.logs))
        r = self.call("settings.apply", {"values": {"lean_startup": True, "chains_bridge_reserve": 99}})
        self.assertEqual(r["values"]["chains_bridge_reserve"], 10)
        self.assertEqual(chains_model.lean_reserve(), 10)

    def test_validation(self):
        from host_web import WebError
        for bad in ({"lean_startup": "yes"}, {"chains_bridge_reserve": "many"}, {"chains_bridge_reserve": True},
                    {"startup_extra_reserve": "x"}, {"startup_extra_reserve": False}):
            with self.assertRaises(WebError) as e:
                self.call("settings.apply", {"values": dict(bad, force_port_takeover=False)})
            self.assertEqual(e.exception.code, "bad_args")
        self.assertTrue(settings_manager.get_setting("force_port_takeover", True))     # nothing applied
        self.assertEqual(chains_model.lean_reserve(), chains_model.DEFAULT_LEAN_RESERVE)


if __name__ == "__main__":
    unittest.main()
