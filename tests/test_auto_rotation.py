"""Auto-Rotation (auto_rotation.py): type classification, choosing N VLESS + M AmneziaWG from the ranked pool,
always-kept flags, replenishment after failures, hysteresis, persistence, and the Watcher integration."""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tests  # noqa: F401  (isolated settings)
import auto_rotation as ar
import proxy_watcher as pw
import settings_manager
from auto_rotation import AWG, VLESS, Cand, Health, Snapshot

NOW = 1_800_000_000.0


class FakeInst:
    def __init__(self, n, kind="vless", running=False, healthy=True, work=False, sysp=False, groups=()):
        url = {"vless": f"vless://u@v{n}.example:443#n{n}", "awg": f"awg://k@a{n}.example:51820#n{n}",
               "socks": f"socks5://s{n}.example:1080", "wg": f"wireguard://k@w{n}.example:51820"}[kind]
        self.cfg = {"sid": f"Proxy-{n}", "listen": f"127.0.0.1:{2000 + n}", "url": url, "groups": list(groups)}
        self.running, self.healthy = running, healthy
        self.is_transitioning = False
        self._manual_stop = False
        self.work, self.sysp = work, sysp

    def is_telegram_proxy(self):
        return False

    def is_system_proxy(self):
        return self.sysp

    def is_work_proxy(self):
        return self.work


class FakeHealth(Health):
    """scores / stats by sid (the key is the sid here)."""

    def __init__(self, scores=None, fails=None, samples=None):
        self.scores, self.fails, self.samples_ = dict(scores or {}), dict(fails or {}), dict(samples or {})
        self.probed = []
        super().__init__(key_fn=ar.member_id, stats_fn=self._stats, score_fn=lambda k: self.scores.get(k, 26.0),
                         probe_fn=lambda insts: self.probed.extend(ar.member_id(i) for i in insts))

    def _stats(self, key):
        return {"samples": self.samples_.get(key, 10), "consecutive_fails": self.fails.get(key, 0)}


def snap_of(insts, health, scope="", attempts=None):
    return ar.snapshot(insts, scope, None, health, attempts=attempts or (lambda i: 0))


def sc(members_v=(), members_a=(), pending=None, joined=None, last_swap=0.0):
    return {"members": {VLESS: list(members_v), AWG: list(members_a)}, "pending": dict(pending or {}),
            "joined": dict(joined or {}), "last_swap": last_swap}


LIM = {VLESS: 2, AWG: 1}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self._orig = settings_manager.SETTINGS_FILE
        settings_manager.SETTINGS_FILE = self.tmp / "settings.json"
        ar.reset_cache()

    def tearDown(self):
        settings_manager.SETTINGS_FILE = self._orig
        ar.reset_cache()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestClassification(Base):
    def test_kinds(self):
        self.assertEqual(ar.kind_of(FakeInst(1, "vless")), VLESS)
        self.assertEqual(ar.kind_of(FakeInst(2, "awg")), AWG)
        self.assertEqual(ar.kind_of_cfg({"url": "amneziawg://k@h:1"}), AWG)
        self.assertEqual(ar.kind_of_cfg({"url": "[Interface]\nPrivateKey = x\nJc = 4\n[Peer]\nEndpoint = h:1"}), AWG)
        self.assertEqual(ar.kind_of(FakeInst(3, "wg")), "")         # plain WireGuard never rotates
        self.assertEqual(ar.kind_of(FakeInst(4, "socks")), "")
        self.assertEqual(ar.kind_of_cfg({}), "")

    def test_settings_defaults_and_clamp(self):
        self.assertFalse(ar.is_enabled())
        self.assertEqual(ar.limits(), {VLESS: 15, AWG: 5})
        self.assertEqual(ar.set_count(VLESS, "7"), 7)
        self.assertEqual(ar.set_count(AWG, -3), 0)
        self.assertEqual(ar.set_count(AWG, 10 ** 6), ar.MAX_COUNT)
        self.assertEqual(ar.set_count(VLESS, "junk"), 7)              # junk keeps the current value
        self.assertEqual(settings_manager.get_setting(ar.VLESS_COUNT_KEY), 7)

    def test_pinned_flags_are_not_candidates(self):
        insts = [FakeInst(1), FakeInst(2, work=True), FakeInst(3, sysp=True), FakeInst(4, "socks")]
        snap = snap_of(insts, FakeHealth())
        self.assertEqual([c.sid for c in snap.cands], ["Proxy-1"])
        self.assertEqual(snap.pinned, {"Proxy-2", "Proxy-3"})


class TestChoose(Base):
    def test_best_n_and_m_by_score(self):
        insts = [FakeInst(i) for i in range(1, 6)] + [FakeInst(i, "awg") for i in range(6, 9)]
        h = FakeHealth(scores={"Proxy-1": 10, "Proxy-2": 80, "Proxy-3": 50, "Proxy-4": 90, "Proxy-5": 20,
                               "Proxy-6": 30, "Proxy-7": 70, "Proxy-8": 60})
        plan = ar.compute_plan(snap_of(insts, h), sc(), set(), LIM, h, NOW)
        self.assertEqual(plan.start, ["Proxy-4", "Proxy-2", "Proxy-7"])
        self.assertEqual(plan.promote, [])
        self.assertEqual(plan.kinds["Proxy-7"], AWG)

    def test_running_healthy_adopted_first(self):
        insts = [FakeInst(1), FakeInst(2, running=True), FakeInst(3)]
        h = FakeHealth(scores={"Proxy-1": 90, "Proxy-2": 40, "Proxy-3": 80})
        plan = ar.compute_plan(snap_of(insts, h), sc(), set(), {VLESS: 2, AWG: 0}, h, NOW)
        self.assertEqual(plan.promote, ["Proxy-2"])          # already up and verified: no start needed
        self.assertEqual(plan.start, ["Proxy-1"])

    def test_failing_and_user_stopped_are_not_chosen(self):
        insts = [FakeInst(1), FakeInst(2), FakeInst(3)]
        insts[1]._manual_stop = True
        h = FakeHealth(scores={"Proxy-1": 90, "Proxy-2": 95, "Proxy-3": 10}, fails={"Proxy-1": 3})
        plan = ar.compute_plan(snap_of(insts, h), sc(), set(), {VLESS: 1, AWG: 0}, h, NOW)
        self.assertEqual(plan.start, ["Proxy-3"])


class TestReplenish(Base):
    def test_failed_member_replaced_by_best_candidate(self):
        insts = [FakeInst(1), FakeInst(2, running=True), FakeInst(3), FakeInst(4)]
        h = FakeHealth(scores={"Proxy-3": 50, "Proxy-4": 70}, fails={"Proxy-1": 3})
        plan = ar.compute_plan(snap_of(insts, h), sc(["Proxy-1", "Proxy-2"]), set(), {VLESS: 2, AWG: 0}, h, NOW)
        self.assertEqual(plan.drop, ["Proxy-1"])
        self.assertEqual(plan.reasons["Proxy-1"], "failed")
        self.assertEqual(plan.start, ["Proxy-4"])

    def test_reviver_gave_up(self):
        insts = [FakeInst(1), FakeInst(2)]
        h = FakeHealth()
        attempts = lambda i: ar.REVIVE_GIVE_UP if i is insts[0] else 0
        plan = ar.compute_plan(snap_of(insts, h, attempts=attempts), sc(["Proxy-1"]), set(),
                               {VLESS: 1, AWG: 0}, h, NOW)
        self.assertEqual(plan.drop, ["Proxy-1"])
        self.assertEqual(plan.start, ["Proxy-2"])

    def test_down_member_below_threshold_stays(self):
        insts = [FakeInst(1), FakeInst(2)]
        h = FakeHealth(fails={"Proxy-1": 1})
        plan = ar.compute_plan(snap_of(insts, h), sc(["Proxy-1"]), set(), {VLESS: 1, AWG: 0}, h, NOW)
        self.assertTrue(plan.empty)

    def test_pending_verified_or_timed_out(self):
        a, b, c = FakeInst(1, running=True), FakeInst(2), FakeInst(3)
        h = FakeHealth()
        pend = {"Proxy-1": NOW - 10, "Proxy-2": NOW - ar.PENDING_TIMEOUT_S - 1}
        plan = ar.compute_plan(snap_of([a, b, c], h), sc(pending=pend), set(), {VLESS: 2, AWG: 0}, h, NOW)
        self.assertIn("Proxy-1", plan.promote)
        self.assertEqual(plan.reasons["Proxy-2"], "pending_failed")
        self.assertEqual(plan.start, ["Proxy-3"])            # the next one is tried

    def test_user_stopped_member_leaves_without_restart(self):
        a, b = FakeInst(1), FakeInst(2)
        a._manual_stop = True
        h = FakeHealth()
        plan = ar.compute_plan(snap_of([a, b], h), sc(["Proxy-1"]), {"Proxy-1"}, {VLESS: 1, AWG: 0}, h, NOW)
        self.assertEqual(plan.reasons["Proxy-1"], "user_stopped")
        self.assertEqual(plan.start, ["Proxy-2"])
        self.assertEqual(plan.stop, [])                       # it is not running

    def test_rotation_started_dropouts_are_stopped_others_not(self):
        a = FakeInst(1, running=True, healthy=False)          # rotation-started, failing while up
        b = FakeInst(2, running=True, healthy=False)          # failing too, but the user started it
        p = FakeInst(3, running=True, work=True)              # pinned: never stopped
        c = FakeInst(4)
        h = FakeHealth(fails={"Proxy-1": 3, "Proxy-2": 3})
        plan = ar.compute_plan(snap_of([a, b, p, c], h), sc(["Proxy-1", "Proxy-2"]), {"Proxy-1", "Proxy-3"},
                               {VLESS: 2, AWG: 0}, h, NOW)
        self.assertEqual(sorted(plan.drop), ["Proxy-1", "Proxy-2"])
        self.assertEqual(plan.stop, ["Proxy-1"])

    def test_lowered_limit_drops_the_worst(self):
        insts = [FakeInst(i, running=True) for i in (1, 2, 3)]
        h = FakeHealth(scores={"Proxy-1": 80, "Proxy-2": 20, "Proxy-3": 60})
        plan = ar.compute_plan(snap_of(insts, h), sc(["Proxy-1", "Proxy-2", "Proxy-3"]), set(),
                               {VLESS: 2, AWG: 0}, h, NOW)
        self.assertEqual(plan.drop, ["Proxy-2"])
        self.assertEqual(plan.reasons["Proxy-2"], "over_limit")

    def test_probe_list_is_economical(self):
        insts = [FakeInst(i) for i in range(1, 20)]
        h = FakeHealth()
        self.assertEqual(len(ar.probe_list(snap_of(insts, h).cands, sc(), {VLESS: 2, AWG: 0}, h)),
                         2 * ar.PROBE_FACTOR)
        full = sc(["Proxy-1", "Proxy-2"])
        self.assertEqual(ar.probe_list(snap_of(insts, h).cands, full, {VLESS: 2, AWG: 0}, h), [])

    def test_engine_probes_then_plans(self):
        settings_manager.set_setting(ar.VLESS_COUNT_KEY, 1)
        settings_manager.set_setting(ar.AWG_COUNT_KEY, 0)
        insts = [FakeInst(1), FakeInst(2)]
        h = FakeHealth(scores={"Proxy-2": 90})
        plan = ar.RotationEngine(h).plan(snap_of(insts, h), NOW)
        self.assertEqual(sorted(h.probed), ["Proxy-1", "Proxy-2"])
        self.assertEqual(plan.start, ["Proxy-2"])


class TestHysteresis(Base):
    def setUp(self):
        super().setUp()
        self.insts = [FakeInst(1, running=True), FakeInst(2)]
        self.limits = {VLESS: 1, AWG: 0}

    def plan(self, member_score, cand_score, held_s, last_swap=0.0):
        h = FakeHealth(scores={"Proxy-1": member_score, "Proxy-2": cand_score})
        state = sc(["Proxy-1"], joined={"Proxy-1": NOW - held_s}, last_swap=last_swap)
        return ar.compute_plan(snap_of(self.insts, h), state, set(), self.limits, h, NOW)

    def test_slightly_better_does_not_churn(self):
        self.assertTrue(self.plan(60, 65, ar.MIN_HOLD_S + 1).empty)

    def test_clearly_better_but_member_too_new(self):
        self.assertTrue(self.plan(40, 90, ar.MIN_HOLD_S - 60).empty)

    def test_clearly_better_and_settled_swaps_once(self):
        plan = self.plan(40, 90, ar.MIN_HOLD_S + 1)
        self.assertEqual(plan.drop, ["Proxy-1"])
        self.assertEqual(plan.reasons["Proxy-1"], "swapped")
        self.assertEqual(plan.start, ["Proxy-2"])

    def test_cooldown(self):
        self.assertTrue(self.plan(40, 90, ar.MIN_HOLD_S + 1, last_swap=NOW - 60).empty)

    def test_margin(self):
        self.assertEqual(ar.swap_margin(10), ar.SWAP_MARGIN_ABS)
        self.assertAlmostEqual(ar.swap_margin(100), 100 * ar.SWAP_MARGIN_REL)


class TestPersistence(Base):
    def test_apply_save_reload(self):
        plan = ar.Plan(promote=["Proxy-1"], start=["Proxy-2"], kinds={"Proxy-1": VLESS, "Proxy-2": AWG})
        ar.RotationEngine.apply("ws_a", plan, NOW)
        self.assertTrue(ar.state_path().is_file())
        self.assertEqual(ar.state_path(), self.tmp / "runtime" / "auto_rotation.json")
        ar.reset_cache()
        st = ar.state()
        self.assertEqual(st.members("ws_a", VLESS), ["Proxy-1"])
        self.assertEqual(st.pending("ws_a"), {"Proxy-2": NOW})
        self.assertEqual(st.started, {"Proxy-2"})
        self.assertTrue(ar.is_member(FakeInst(1), "ws_a"))
        self.assertFalse(ar.is_member(FakeInst(2), "ws_a"))
        self.assertTrue(ar.is_member(FakeInst(2), "ws_a", include_pending=True))
        self.assertFalse(ar.is_member(FakeInst(1), "other_ws"))      # sets are per WorkSpace
        # the pending one verified, then dropped by a swap: last_swap is stamped
        ar.RotationEngine.apply("ws_a", ar.Plan(promote=["Proxy-2"], kinds={"Proxy-2": AWG}), NOW + 1)
        ar.RotationEngine.apply("ws_a", ar.Plan(drop=["Proxy-1"], reasons={"Proxy-1": "swapped"}), NOW + 2)
        ar.reset_cache()
        sc_ = ar.state().scope("ws_a")
        self.assertEqual(sc_["members"], {VLESS: [], AWG: ["Proxy-2"]})
        self.assertEqual(sc_["last_swap"], NOW + 2)

    def test_corrupt_file_is_an_empty_state(self):
        ar.state_path().parent.mkdir(parents=True, exist_ok=True)
        ar.state_path().write_text("{not json", encoding="utf-8")
        self.assertEqual(ar.state().members(""), [])

    def test_stable_plan_after_restart(self):
        insts = [FakeInst(1, running=True), FakeInst(2, running=True), FakeInst(3)]
        h = FakeHealth(scores={"Proxy-1": 50, "Proxy-2": 55, "Proxy-3": 58})
        ar.RotationEngine.apply("", ar.Plan(promote=["Proxy-1", "Proxy-2"],
                                            kinds={"Proxy-1": VLESS, "Proxy-2": VLESS}), NOW)
        ar.reset_cache()                                       # "restart"
        st = ar.state().scope("")
        self.assertTrue(ar.compute_plan(snap_of(insts, h), st, set(), {VLESS: 2, AWG: 0}, h, NOW + 60).empty)


class TestWatcherIntegration(Base):
    def setUp(self):
        super().setUp()
        self.member, self.pending, self.other = FakeInst(1), FakeInst(2), FakeInst(3)
        self.work, self.sysp = FakeInst(4, work=True), FakeInst(5, "awg", sysp=True)
        self.all = [self.member, self.pending, self.other, self.work, self.sysp]
        ar.RotationEngine.apply("", ar.Plan(promote=["Proxy-1"], start=["Proxy-2"],
                                            kinds={"Proxy-1": VLESS, "Proxy-2": VLESS}), NOW)

    def test_off_keeps_the_old_rules(self):
        self.assertEqual(pw.watched(self.all, [pw.ALL]), self.all)

    def test_on_watches_only_the_set_and_the_pinned(self):
        ar.set_enabled(True)
        self.assertEqual(pw.watched(self.all, [pw.ALL]), [self.member, self.pending, self.work, self.sysp])
        self.assertEqual(pw.startup_set(self.all, [pw.ALL]), [self.member, self.pending, self.work, self.sysp])
        self.assertFalse(pw.is_watched(self.other, [pw.group_key("g1")]))

    def test_reviver_skips_non_members(self):
        ar.set_enabled(True)
        clock = [0.0]
        rv = pw.Reviver(clock=lambda: clock[0])
        rv.due(self.all, [pw.ALL], True)
        clock[0] = 10_000
        self.assertNotIn(self.other, rv.due(self.all, [pw.ALL], True))

    def test_rotation_pill(self):
        ar.set_enabled(True)
        self.member.running = True
        pills = pw.pills(self.all, [pw.ALL], [])
        self.assertEqual(pills[-1].key, ar.PILL_KEY)
        self.assertEqual((pills[-1].up, pills[-1].total), (1, 1))
        self.assertNotIn(pw.ALL, [p.key for p in pills])

    def test_workspace_scope(self):
        import workspaces
        ws = workspaces.create()
        workspaces.set_group(ws["id"], "g1", True)
        inside = FakeInst(7, groups=["g1"])
        outside = FakeInst(8)
        pw.set_scope(ws["id"])
        try:
            ar.set_enabled(True)
            ar.RotationEngine.apply(ws["id"], ar.Plan(promote=["Proxy-7"], kinds={"Proxy-7": VLESS}), NOW)
            self.assertTrue(pw.is_watched(inside, [pw.ALL]))
            self.assertFalse(pw.is_watched(outside, [pw.ALL]))
            snap = ar.snapshot([inside, outside], ws["id"], workspaces.get(ws["id"]), FakeHealth())
            self.assertEqual([c.sid for c in snap.cands], ["Proxy-7"])
        finally:
            pw.set_scope("")


class TestStartupAndExclusion(Base):
    """12.11.2026: with Auto-Rotation on the program start brings up only the set and the always-watched ones -
    never the whole WorkSpace (seen: "Активных: 176"); the rotation and All / groups are exclusive."""

    def setUp(self):
        super().setUp()
        settings_manager.set_setting(ar.VLESS_COUNT_KEY, 2)
        settings_manager.set_setting(ar.AWG_COUNT_KEY, 1)
        self.v = [FakeInst(n) for n in range(1, 7)]
        self.a = [FakeInst(n, "awg") for n in range(11, 14)]
        self.work, self.sysp = FakeInst(20, work=True), FakeInst(21, "socks", sysp=True)
        self.socks = FakeInst(22, "socks")
        self.all = self.v + self.a + [self.work, self.sysp, self.socks]
        self.health = FakeHealth(scores={"Proxy-5": 90, "Proxy-6": 80, "Proxy-12": 70})

    def started(self):
        return sorted(ar.member_id(i) for i in pw.startup_set(self.all, [pw.ALL]))

    def test_empty_persisted_set_starts_the_ranked_set_not_everything(self):
        ar.set_enabled(True)
        self.assertEqual(self.started(), ["Proxy-20", "Proxy-21"])        # before prime: only the pinned
        plan = ar.prime(self.all, "", None, self.health, now=NOW)
        self.assertEqual(sorted(plan.start), ["Proxy-12", "Proxy-5", "Proxy-6"])
        self.assertEqual(self.started(), ["Proxy-12", "Proxy-20", "Proxy-21", "Proxy-5", "Proxy-6"])
        ar.reset_cache()                                                   # persisted
        self.assertEqual(sorted(ar.state().active("")), ["Proxy-12", "Proxy-5", "Proxy-6"])

    def test_persisted_set_is_kept_at_startup(self):
        ar.set_enabled(True)
        ar.RotationEngine.apply("", ar.Plan(promote=["Proxy-1", "Proxy-2", "Proxy-11"],
                                            kinds={"Proxy-1": VLESS, "Proxy-2": VLESS, "Proxy-11": AWG}), NOW)
        plan = ar.prime(self.all, "", None, self.health, now=NOW + 60)
        self.assertEqual(plan.start, [])                                   # full: nothing new
        self.assertEqual(self.started(), ["Proxy-1", "Proxy-11", "Proxy-2", "Proxy-20", "Proxy-21"])

    def test_prime_adopts_running_healthy_first_and_never_stops(self):
        for i in self.v[:4] + self.a:
            i.running = True
        ar.state().started.update({"Proxy-3", "Proxy-4"})
        plan = ar.prime(self.all, "", None, self.health, now=NOW)
        self.assertEqual(plan.start, [])
        self.assertEqual(plan.stop, [])
        self.assertEqual(len(ar.state().members("", VLESS)), 2)
        self.assertEqual(ar.state().members("", AWG), ["Proxy-12"])

    def test_outside_pool_is_the_list_to_stop(self):
        for i in self.all:
            i.running = True
        ar.prime(self.all, "", None, self.health, now=NOW)
        out = sorted(ar.member_id(i) for i in ar.outside_pool(self.all, ""))
        active = ar.state().active("")
        self.assertEqual(len(active), 3)
        # every running one except the pool and the always-watched (work / SystemProxy)
        self.assertEqual(out, sorted(ar.member_id(i) for i in self.all
                                     if ar.member_id(i) not in active and i not in (self.work, self.sysp)))
        self.assertIn("Proxy-22", out)                                     # non-rotating socks: not kept up
        self.v[0].running = False
        self.v[1].is_transitioning = True
        out2 = [ar.member_id(i) for i in ar.outside_pool(self.all, "")]
        self.assertNotIn("Proxy-1", out2)                                  # not running
        self.assertNotIn("Proxy-2", out2)                                  # starting / stopping now

    def test_outside_pool_respects_the_workspace(self):
        import workspaces
        ws = workspaces.create()
        workspaces.set_group(ws["id"], "g1", True)
        inside, outside = FakeInst(30, groups=["g1"]), FakeInst(31)
        inside.running = outside.running = True
        self.assertEqual(ar.outside_pool([inside, outside], ws["id"], workspaces.get(ws["id"])), [inside])

    def test_selection_and_rotation_are_exclusive(self):
        g1, g2 = pw.group_key("g1"), pw.group_key("g2")
        self.assertFalse(pw.shown_checked([pw.ALL], pw.ALL, rotation_on=True))
        self.assertTrue(pw.shown_checked([pw.ALL], pw.ALL, rotation_on=False))
        self.assertFalse(pw.shown_checked([g1], g1, rotation_on=True))
        # a greyed row clicked while rotating: the saved selection comes back with it checked
        self.assertEqual(pw.pick_while_rotating([g1, g2], g1, ["g1", "g2"]), [g1, g2])
        self.assertEqual(pw.pick_while_rotating([g1], g2, ["g1", "g2"]), [g1, g2])
        self.assertEqual(pw.pick_while_rotating([g1], pw.ALL, ["g1"]), [pw.ALL])
        self.assertEqual(pw.pick_while_rotating([pw.ALL], g1, ["g1"]), [g1])



class ChainInst(FakeInst):
    """A proxy with the chain extras of ProxyInstance: an exit riding a chain, a node a chain reserved."""

    def __init__(self, n, kind="vless", cb=None, reserved=False, **kw):
        super().__init__(n, kind, **kw)
        self.cb, self.reserved = cb, reserved

    def chain_bridge(self):
        return self.cb

    def is_reserved(self):
        return self.reserved


class TestChainNodes(Base):
    """12.11.2026: with Auto-Rotation on the nodes the chains kept up need (bridges / hops without the Bridge
    flag, not in the pool) were not watched: the start brought up 56 proxies instead of ~180, the chains sat in
    killswitch for minutes; switching the rotation on offered to stop them. They are pinned now."""

    def setUp(self):
        super().setUp()
        settings_manager.set_setting(ar.VLESS_COUNT_KEY, 1)
        settings_manager.set_setting(ar.AWG_COUNT_KEY, 0)
        settings_manager.set_setting("chains", {"version": 1, "counter": 2, "chains": [
            {"id": "chain-1", "name": "Auto", "auto": True, "port": 1901,
             "hops": [{"kind": "proxy", "ref": "Proxy-2", "pool": ["Proxy-3"]}, {"kind": "proxy", "ref": "Proxy-11"}]},
            {"id": "chain-2", "name": "Manual", "auto": False, "port": 1902,
             "hops": [{"kind": "proxy", "ref": "Proxy-4"}, {"kind": "proxy", "ref": "Proxy-5"}]}]})
        self.v = [ChainInst(n) for n in range(1, 6)]
        self.awg = ChainInst(11, "awg")
        self.exit = ChainInst(6, cb={"chain": "chain-1", "port": 2001})
        self.res = ChainInst(7, reserved=True)
        self.all = self.v + [self.awg, self.exit, self.res]
        self.chain_sids = {"Proxy-2", "Proxy-3", "Proxy-11", "Proxy-6"}
        self.health = FakeHealth(scores={"Proxy-2": 99, "Proxy-1": 50})

    def sids(self, insts):
        return sorted(ar.member_id(i) for i in insts)

    def test_chain_nodes_are_started_and_revived_under_rotation(self):
        ar.set_enabled(True)
        ar.prime(self.all, "", None, self.health, now=NOW)
        self.assertEqual(ar.state().active(""), {"Proxy-1"})               # a chain node never takes a place
        self.assertEqual(self.sids(pw.startup_set(self.all, [pw.ALL])),
                         ["Proxy-1", "Proxy-11", "Proxy-2", "Proxy-3", "Proxy-6"])
        self.assertTrue(pw.is_watched(self.v[1], [pw.ALL]))                # one by one, without chain_sids
        self.assertFalse(pw.is_watched(self.v[3], [pw.ALL]))               # a node of a manual chain: no
        clock = [0.0]
        rv = pw.Reviver(clock=lambda: clock[0])
        rv.due(self.all, [pw.ALL], True)
        clock[0] = 10_000
        self.assertIn(self.v[2], rv.due(self.all, [pw.ALL], True))

    def test_chain_and_reserved_nodes_are_pinned(self):
        self.assertEqual(ar.chain_nodes(self.all), self.chain_sids)
        self.assertEqual({ar.member_id(i) for i in self.all if ar.is_pinned(i)}, self.chain_sids | {"Proxy-7"})
        snap = ar.snapshot(self.all, "", None, self.health)
        self.assertEqual(snap.pinned, self.chain_sids | {"Proxy-7"})
        self.assertEqual(sorted(c.sid for c in snap.cands), ["Proxy-1", "Proxy-4", "Proxy-5"])

    def test_outside_pool_never_offers_chain_or_reserved_nodes(self):
        for i in self.all:
            i.running = True
        ar.prime(self.all, "", None, self.health, now=NOW)
        self.assertEqual(self.sids(ar.outside_pool(self.all, "")), ["Proxy-4", "Proxy-5"])

    def test_rotation_never_stops_a_chain_node_it_started(self):
        ar.RotationEngine.apply("", ar.Plan(promote=["Proxy-2"], kinds={"Proxy-2": VLESS}), NOW)
        ar.state().started.add("Proxy-2")
        self.v[1].running = True
        plan = ar.compute_plan(ar.snapshot(self.all, "", None, self.health), sc(), {"Proxy-2"}, LIM,
                               self.health, NOW)
        self.assertNotIn("Proxy-2", plan.stop)

    def test_off_keeps_the_old_rules(self):
        self.assertEqual(pw.watched(self.all, [pw.group_key("g1")]), [])

if __name__ == "__main__":
    unittest.main()
