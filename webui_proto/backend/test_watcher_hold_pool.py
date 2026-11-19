"""The Watcher's stop-list / pauses vs. the auto-pick of the chains (bug of 19.11.2026, chain-30 "Резервный узел": a sub
on warpgen-1014511 paused by the Watcher stayed on it - the chains mod kept starting the paused node for the unit, the
donor of hop 1 opened the unit and the next keep closed it again, every donor blamed in turn).

Intended (chains_model.picked_hold): a node the Watcher holds is out of the pool of every hop / unit that picks its
node itself (auto, a dynamic bridge pool, not 🔒) for the time of the hold - never started for it, the hop / unit
moves to another node of its pool; no other node - it waits dead (killswitch / the chain stopped, the donor of the
main node / a reserve chain where the contract gives one) and its stored ref is only the last pick; after the hold the
node is in the pool again (nobody is moved back). A hop the user set (fixed / 🔒) keeps its node.

The fakes of tests.test_chains_failover (no xray, no network, no threads, the clock is the fake one); the hold is a
monkeypatched chains_model.watcher_hold - never the user's runtime/watcher_backoff.json."""

import copy
import importlib.util
import sys
import tempfile
import types
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parents[2]
for _d in (str(_ROOT), str(_ROOT / "mods" / "chains")):
    if _d not in sys.path:
        sys.path.insert(0, _d)

import settings_manager as _sm  # noqa: E402


def _load_tf():
    """tests/test_chains_failover.py by its path: the tests package __init__ needs the GUI's venv (cryptography)."""
    name = "_v2s_test_chains_failover"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, _ROOT / "tests" / "test_chains_failover.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


tf = _load_tf()

cf, cm, cu = tf.cf, tf.chains_model, tf.chains_units


def setup_module(_m=None):
    tf.setUpModule()


def teardown_module(_m=None):
    tf.tearDownModule()


class _Base(tf.RunnerBase):
    """RunnerBase + a hold set: chains_model.watcher_hold answers from `self.held` (sid -> reason)."""

    def setUp(self):
        self.held: dict = {}
        # an own settings_manager (chains_model imports it lazily): never the user's settings.json (as test_donor_watcher)
        settings: dict = {}
        fake = types.ModuleType("settings_manager")
        fake.get_setting = lambda k, d=None: copy.deepcopy(settings.get(k, d))
        fake.set_setting = lambda k, v: settings.__setitem__(k, v)
        fake.SYSTEM_TUN_KEY = getattr(_sm, "SYSTEM_TUN_KEY", "system_tun")
        fake.normalize_system_tun = _sm.normalize_system_tun
        fake.get_system_tun = lambda: _sm.normalize_system_tun(settings.get(fake.SYSTEM_TUN_KEY))
        fake.SETTINGS_FILE = str(Path(tempfile.mkdtemp(prefix="v2s_hold_")) / "settings.json")
        s = mock.patch.dict(sys.modules, {"settings_manager": fake})
        s.start()
        self.addCleanup(s.stop)
        p = mock.patch.object(cm, "watcher_hold", lambda sid, now=None: self.held.get(str(sid or ""), ""))
        p.start()
        self.addCleanup(p.stop)

    def set_node(self, sid, **kw):
        for n in self.host.nodes:
            if n["sid"] == sid:
                n.update(kw)

    def hop1_ref(self):
        return self.chain()["hops"][0]["ref"]

    def unit_ref(self, uid):
        return next(u["ref"] for u in cf.units(self.chain()) if u["id"] == uid)


class TestModel(_Base):
    def test_picked_hold_only_for_a_hop_that_picks_itself(self):
        self.held = {"P1": cm.HOLD_STOP}
        auto = {"kind": "proxy", "ref": "P1", "auto": True, "pool": ["P1", "P2"]}
        assert cm.picked_hold(auto) == cm.HOLD_STOP
        assert cm.picked_hold(dict(auto, lock=True)) == ""                     # 🔒 - the user's
        assert cm.picked_hold({"kind": "proxy", "ref": "P1"}) == ""            # fixed by the user
        assert cm.picked_hold({"kind": "proxy", "ref": "P1", "pool_source": "bridge"}) == cm.HOLD_STOP
        assert cm.picked_hold(dict(auto, ref="P2")) == ""
        assert cm.picked_hold({"kind": "group", "ref": "P1", "auto": True}) == "" and cm.picked_hold(None) == ""


class TestPlainHop1(_Base):
    def test_held_running_ref_is_left_for_another_pool_node(self):
        """A live, running held ref of an auto hop 1: no longer used - the hop takes another pool node."""
        self.make()
        assert self.w.step() == "done" and self.hop1_ref() == "Proxy-1"
        self.held = {"Proxy-1": cm.HOLD_STOP}
        self.w.check(self.cid())
        self.w.step()
        assert self.hop1_ref() in ("Proxy-2", "Proxy-3"), self.logs[-5:]
        assert any("auto-pick hop 1: Proxy-1 ->" in x for x in self.w_logs()), self.w_logs()[-8:]

    def test_held_stopped_ref_is_never_started(self):
        """A stopped held ref of an auto hop 1 is not started (NODE_START) by the chains mod - another node is taken."""
        nodes = [dict(n) for n in tf.NODES]
        nodes[0]["running"] = False                                           # Proxy-1 :1262 stopped
        self.make(nodes=nodes)
        self.held = {"Proxy-1": f"{cm.HOLD_PAUSE} до 14:20"}
        self.w.step()
        assert 1262 not in self.host.started
        assert self.hop1_ref() in ("Proxy-2", "Proxy-3")

    def test_only_held_node_in_the_pool_waits_dead_then_comes_back(self):
        """No other node in the pool: the chain is stopped (never kept on the held node), the error says why, the ref
        stays (the last pick); the hold over - the node is in the pool again and the chain runs through it."""
        d = tf.plain_chains()
        d["chains"][0]["hops"][0]["pool"] = ["Proxy-1"]
        self.make(chains=cm.normalize(d))
        assert self.w.step() == "done" and self.w.is_running(self.cid())
        self.held = {"Proxy-1": cm.HOLD_STOP}
        self.host.started.clear()
        self.w.check(self.cid())
        self.w.step()
        assert not self.w.is_running(self.cid())
        st = self.w.state_of(self.cid())
        assert "вне пула автоподбора" in (st.get("error") or ""), st
        assert self.hop1_ref() == "Proxy-1" and 1262 not in self.host.started
        assert any("reason=watcher_hold" in x for x in self.w_logs())
        self.held = {}
        self.clock.now += 3600
        self.w.check(self.cid())
        self.w.step()
        assert self.w.is_running(self.cid()) and self.hop1_ref() == "Proxy-1"

    def test_users_hop_keeps_its_held_node(self):
        """A hop 1 the user fixed (no auto) / pinned 🔒: the held node stays (contract of 18.11.2026)."""
        for hop in ({"kind": "proxy", "ref": "Proxy-1"},
                    {"kind": "proxy", "ref": "Proxy-1", "auto": True, "lock": True, "pool": list(tf.POOL)}):
            d = tf.plain_chains()
            d["chains"][0]["hops"][0] = hop
            self.make(chains=cm.normalize(d))
            self.held = {"Proxy-1": cm.HOLD_STOP}
            self.w.step()
            assert self.w.is_running(self.cid()) and self.hop1_ref() == "Proxy-1", hop

    def w_logs(self):
        return [str(x) for x in getattr(self, "_wlogs", [])]

    def make(self, *a, **kw):
        w = super().make(*a, **kw)
        self._wlogs = []
        old = w.log
        w.log = lambda m: (self._wlogs.append(m), old(m))[1]
        return w


class TestUnits(_Base):
    def _make_with_sub(self, nodes=None):
        self.make(nodes=nodes or tf.NODES)
        self.add_subs(1)
        assert [u["ref"] for u in cf.units(self.chain())] == ["Proxy-1", "Proxy-2"]
        return self.chain()

    def test_sub_on_a_held_bridge_moves_to_another_and_never_starts_it(self):
        """The bug: a sub of an auto pool on a held (stopped) bridge - the mod started it for the unit and the unit
        stayed on it. Now: never started, killswitch with the reason, the re-pick takes a free pool bridge."""
        nodes = [dict(n) for n in tf.NODES]
        nodes[1]["running"] = False                                           # Proxy-2 :1310 stopped
        self._make_with_sub(nodes)
        self.held = {"Proxy-2": f"{cm.HOLD_PAUSE} до 02:52"}
        assert cu._unit_hold(self.chain(), "unit-2").startswith(cm.HOLD_PAUSE)
        assert cu._unit_hold(self.chain(), "unit-1") == ""
        self.w.step()
        cid = self.cid()
        assert 1310 not in self.host.started
        run = self.u.runs[cid]
        h = run.health["unit-2"]
        assert h.kill and "вне пула" in h.error, h.error
        assert self.u.repick(cid, "unit-2")
        assert self.unit_ref("unit-2") == "Proxy-3" and not run.health["unit-2"].kill
        assert 1310 not in self.host.started
        # the hold is over: the node is in the pool again, nobody is moved back
        self.held = {}
        self.w.check(cid)
        self.w.step()
        assert self.unit_ref("unit-2") == "Proxy-3"

    def test_only_held_bridge_unit_waits_dead_without_starting_it(self):
        """No free bridge besides the held one (Proxy-1 is the other unit's, Proxy-3 held too): the unit stays in
        killswitch, says why, the held nodes are never started; the stored ref is the last pick only."""
        nodes = [dict(n) for n in tf.NODES]
        nodes[1]["running"] = False
        self._make_with_sub(nodes)
        self.held = {"Proxy-2": cm.HOLD_STOP, "Proxy-3": cm.HOLD_STOP}
        self.w.step()
        cid = self.cid()
        assert not self.u.repick(cid, "unit-2")
        h = self.u.runs[cid].health["unit-2"]
        assert h.kill and "Proxy-2: " + cm.HOLD_STOP in h.error, h.error
        assert self.unit_ref("unit-2") == "Proxy-2"
        assert not {1310, 1263} & set(self.host.started)

    def test_unit_opened_by_the_donor_is_not_closed_again_for_its_held_bridge(self):
        """The donor of hop 1 opened the unit (no unit eligible) while its own bridge is held: the next keep leaves it
        open (19.11.2026: it was closed on every keep - "bridge_gone" - and each donor rotated as "не отвечает")."""
        self._make_with_sub()
        self.held = {"Proxy-2": cm.HOLD_STOP, "Proxy-3": cm.HOLD_STOP}
        self.w.step()
        cid = self.cid()
        h = self.u.runs[cid].health["unit-2"]
        assert h.kill
        donors = {(cid, "u:unit-2"): {"sid": "D0"}}
        self.w._donor_of = lambda c, k: donors.get((c, k))
        h.kill, h.fails, h.ok, h.error = False, 0, None, ""                   # Units._donor_tick opened it
        self.w.check(cid)
        self.w.step()
        assert not self.u.runs[cid].health["unit-2"].kill
        # without the donor: closed again as before
        donors.clear()
        self.w.check(cid)
        self.w.step()
        assert self.u.runs[cid].health["unit-2"].kill
