""""Главный ∥ мост" (parallel_main of a service On-Bridge chain, active-active, 17.11.2026): the front config
(vless2socks.chain_front: via-main + par-<unit> in a roundRobin bal-bridge with fallbackTag block and a
burstObservatory), its API helpers (set_par_bridge / set_via_main / switch(parallel=True)), the model
(chains_model.parallel_main / set_parallel_main / tun_bypass) and the runner (mods/chains/chains_units: only the
bridge participant follows a switch, the main node's health takes via-main out / back, no BLOCK_ERROR while the main
node answers) driven by the Watcher with the fakes of tests/test_chains_failover.py (no threads, no xray).

Run: .venv\\Scripts\\python.exe -m unittest tests.test_chain_front_parallel   (or pytest on this file)
"""

from __future__ import annotations

import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "mods" / "chains"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chains_failover as cf  # noqa: E402
import chains_model  # noqa: E402
import chains_units  # noqa: E402
import vless2socks  # noqa: E402
from tests import test_chains_failover as tf  # noqa: E402 - its fakes (FakeHost / FakeRuntime / RunnerBase)
from vless2socks import chain_front, chain_runtime  # noqa: E402

UNITS = [{"id": "unit-1", "port": 30001, "bridge_port": 30002}, {"id": "unit-2", "port": 30003, "bridge_port": 30004}]
DESTS = [("5.6.7.8", 1080)]
DUP = "vless2socks.dup_vps_model"


def _front(active="unit-1", parallel=None):
    return chain_front.build_front_config(1904, UNITS, active, 40000, 2001, DESTS, parallel=parallel)


def _ob(cfg, tag):
    return next((o for o in cfg["outbounds"] if o["tag"] == tag), None)


def _bal(cfg, tag):
    return next(b for b in cfg["routing"]["balancers"] if b["tag"] == tag)


class _ApiRun:
    """subprocess.run of `xray api ...`: records (args after the binary minus --server, stdin)."""

    def __init__(self, rc=0):
        self.calls, self.rc = [], rc

    def __call__(self, args, **kw):
        self.calls.append((list(args[1:3]) + list(args[4:]), kw.get("input")))
        return types.SimpleNamespace(returncode=self.rc, stderr=b"boom" if self.rc else b"", stdout=b"")


class FrontConfigTest(unittest.TestCase):
    def test_without_parallel_unchanged(self):
        cfg = _front()
        self.assertEqual(_bal(cfg, "bal-bridge"), {"tag": "bal-bridge", "selector": ["unit-1.b"]})
        self.assertNotIn("burstObservatory", cfg)
        self.assertIsNone(_ob(cfg, "via-main"))
        self.assertFalse(any(o["tag"].startswith("par-") for o in cfg["outbounds"]))

    def test_round_robin_over_main_and_bridge(self):
        cfg = _front(parallel={"main_port": 1888})
        self.assertEqual(_ob(cfg, "via-main")["settings"]["servers"], [{"address": "127.0.0.1", "port": 1888}])
        self.assertEqual(_ob(cfg, "par-unit-1")["settings"]["servers"], [{"address": "127.0.0.1", "port": 30002}])
        self.assertIsNone(_ob(cfg, "par-unit-2"))                 # only the active unit is the bridge participant
        self.assertEqual(cfg["outbounds"][0]["tag"], "block")      # what no rule takes is dropped
        self.assertEqual(_ob(cfg, "bal-bridge-fb"), {"tag": "bal-bridge-fb", "protocol": "loopback",
                                                     "settings": {"inboundTag": "bal-bridge-fb"}})
        self.assertEqual(_bal(cfg, "bal-bridge"), {"tag": "bal-bridge", "selector": ["par-"],
                                                   "strategy": {"type": "random"}, "fallbackTag": "bal-bridge-fb"})
        self.assertEqual(_bal(cfg, "bal-bridge-fb"), {"tag": "bal-bridge-fb", "selector": ["via-main"],
                                                      "strategy": {"type": "random"}, "fallbackTag": "block"})
        self.assertEqual(_bal(cfg, "bal-chain"), {"tag": "bal-chain", "selector": ["unit-1.c"]})
        obs = cfg["burstObservatory"]
        self.assertEqual(obs["subjectSelector"], ["via-main", "par-"])
        self.assertEqual(obs["pingConfig"], {"destination": chain_runtime.PROBE_URL, "interval": "10s",
                                             "sampling": 2, "timeout": "5s"})
        self.assertTrue(chain_runtime.PROBE_URL.startswith("http://www.gstatic.com/"))
        self.assertEqual(chain_front.PAR_PROBE_DEST, ("www.gstatic.com", 80))
        # the 15.7 lock of the public bridge-in stays: only the node's server, else block
        rules = [r for r in cfg["routing"]["rules"] if r["inboundTag"] == ["bridge-in"]]
        self.assertEqual((rules[0]["balancerTag"], rules[0]["ip"], rules[0]["port"]), ("bal-bridge", ["5.6.7.8"], "1080"))
        self.assertEqual(rules[-1], {"type": "field", "inboundTag": ["bridge-in"], "outboundTag": "block"})
        self.assertEqual(chain_front.front_units(cfg), {"unit-1": (30001, 30002), "unit-2": (30003, 30004)})

    def test_variants(self):
        cfg = _front(parallel={"main_port": 0})                   # no main node: the bridge alone
        self.assertIsNone(_ob(cfg, "via-main"))
        self.assertIsNotNone(_ob(cfg, "par-unit-1"))
        self.assertIsNone(_ob(_front(parallel={"main_port": 1888, "main": False}), "via-main"))   # failed: out
        self.assertIsNotNone(_ob(_front(parallel={"main_port": 1888, "bridge": "unit-2"}), "par-unit-2"))
        self.assertIsNotNone(_ob(_front(parallel={"main_port": 1888, "bridge": "nope"}), "par-unit-1"))
        cfg = _front(active=None, parallel={"main_port": 1888})   # all units down: via-main only
        self.assertIsNotNone(_ob(cfg, "via-main"))
        self.assertFalse(any(o["tag"].startswith("par-") for o in cfg["outbounds"]))
        self.assertEqual(_bal(cfg, "bal-chain")["selector"], ["block"])
        plain = chain_front.build_front_config(1904, UNITS, "unit-1", 40000, parallel={"main_port": 1888})
        self.assertNotIn("burstObservatory", plain)               # not node mode: no parallel mode
        self.assertIsNone(_ob(plain, "via-main"))

    def test_signature_has_the_mode_and_the_main_port_only(self):
        base = chain_front.front_signature(1904, 2001, DESTS)
        self.assertEqual(chain_front.front_signature(1904, 2001, DESTS, None), base)
        on = chain_front.front_signature(1904, 2001, DESTS, {"main_port": 1888})
        self.assertNotEqual(on, base)
        self.assertNotEqual(chain_front.front_signature(1904, 2001, DESTS, {"main_port": 1889}), on)
        # the participants change through the API - no restart
        self.assertEqual(chain_front.front_signature(1904, 2001, DESTS,
                                                     {"main_port": 1888, "bridge": "unit-2", "main": False}), on)
        self.assertNotIn(chain_front.front_signature(1904, 2001, DESTS, {"main_port": 0}), (on, base))
        self.assertEqual(chain_front.front_signature(1904, None, DESTS, {"main_port": 1888}),
                         chain_front.front_signature(1904, None, DESTS))


class FrontApiTest(unittest.TestCase):
    def test_set_par_bridge_adds_the_new_one_first(self):
        run = _ApiRun()
        self.assertTrue(chain_front.set_par_bridge("xray", 40000, "unit-2", 30004, "unit-1", run=run))
        (ado, body), (rmo, _b) = run.calls
        self.assertEqual((ado, rmo), (["api", "ado", "stdin:"], ["api", "rmo", "par-unit-1"]))
        self.assertEqual(json.loads(body), {"outbounds": [chain_front.par_outbound("unit-2", 30004)]})
        run = _ApiRun()                                           # the same unit, its port changed: replaced
        self.assertTrue(chain_front.set_par_bridge("xray", 40000, "unit-2", 30005, "unit-2", run=run))
        self.assertEqual([c[0][1] for c in run.calls], ["rmo", "ado"])
        run = _ApiRun()                                           # none any more: only the old one removed
        self.assertTrue(chain_front.set_par_bridge("xray", 40000, None, 0, "unit-1", run=run))
        self.assertEqual([c[0] for c in run.calls], [["api", "rmo", "par-unit-1"]])
        run = _ApiRun(rc=1)                                       # the ado failed: the old one is NOT removed
        self.assertFalse(chain_front.set_par_bridge("xray", 40000, "unit-2", 30004, "unit-1", run=run))
        self.assertEqual(len(run.calls), 1)
        self.assertIn("rc=1", chain_front.last_error())
        self.assertFalse(chain_front.set_par_bridge("xray", 40000, "unit-2", 0, "unit-1", run=_ApiRun()))

    def test_set_via_main_and_switch(self):
        run = _ApiRun()
        self.assertTrue(chain_front.set_via_main("xray", 40000, 1888, run=run))
        self.assertEqual(run.calls[0][0], ["api", "ado", "stdin:"])
        self.assertEqual(json.loads(run.calls[0][1]), {"outbounds": [chain_front.via_main_outbound(1888)]})
        run = _ApiRun()
        self.assertTrue(chain_front.set_via_main("xray", 40000, None, run=run))
        self.assertEqual(run.calls[0][0], ["api", "rmo", "via-main"])
        run = _ApiRun()                                           # both balancers normally
        self.assertTrue(chain_front.switch("xray", 40000, "unit-2", True, run=run))
        self.assertEqual([c[0][-2:] for c in run.calls], [["bal-chain", "unit-2.c"], ["bal-bridge", "unit-2.b"]])
        run = _ApiRun()                                           # parallel: bal-chain only
        self.assertTrue(chain_front.switch("xray", 40000, "unit-2", True, run=run, parallel=True))
        self.assertEqual([c[0][-2:] for c in run.calls], [["bal-chain", "unit-2.c"]])


class ModelTest(unittest.TestCase):
    @staticmethod
    def _data():
        d = chains_model.empty()
        nodes = [{"sid": "B1", "name": "B1", "proto": "vless", "port": 1200, "running": True, "bridge": True},
                 {"sid": "N1", "name": "N1", "proto": "socks5", "port": 1300, "running": True}]
        chains_model.make_onbridge_chain(d, "N1", nodes)
        d["chains"].append({"id": "chain-90", "name": "plain", "port": 1990,
                            "hops": [{"kind": "proxy", "ref": "B1"}, {"kind": "proxy", "ref": "N1"}]})
        return chains_model.normalize(d)

    def test_flag_only_for_service_onbridge(self):
        d = self._data()
        svc = next(c for c in d["chains"] if chains_model.is_service(c))
        plain = chains_model.find(d, "chain-90")
        self.assertFalse(chains_model.parallel_main(svc) or chains_model.tun_bypass(svc))
        chains_model.set_parallel_main(d, svc["id"], True)
        self.assertTrue(chains_model.parallel_main(svc) and chains_model.tun_bypass(svc))
        with self.assertRaises(ValueError):
            chains_model.set_parallel_main(d, "chain-90", True)
        with self.assertRaises(KeyError):
            chains_model.set_parallel_main(d, "chain-404", True)
        plain["parallel_main"] = True                             # a hand edit: dropped by the sanitizer
        n = chains_model.normalize(json.loads(json.dumps(d)))
        self.assertIs(chains_model.find(n, svc["id"])["parallel_main"], True)
        self.assertNotIn("parallel_main", chains_model.find(n, "chain-90"))
        with self.assertRaises(ValueError):                       # "Прямой режим" off under the mode
            chains_model.set_tun_bypass(d, svc["id"], False)
        chains_model.set_tun_bypass(d, svc["id"], True)
        chains_model.set_parallel_main(d, svc["id"], False)
        chains_model.set_tun_bypass(d, svc["id"], False)
        self.assertFalse(chains_model.parallel_main(svc) or chains_model.tun_bypass(svc))
        self.assertIs(svc["parallel_main"], False)                # an explicit "off": beats the global default
        chains_model.set_parallel_main(d, svc["id"], True)        # its bridge goes direct as the chain's
        plan = chains_model.tun_direct_plan(d, [])
        self.assertIn(("chain", svc["id"]), plan.get(svc["hops"][0]["ref"], []))

    def test_global_default(self):
        """settings "parallel_main_default": a service chain without its own key follows it; its own true / false
        wins (kept by the sanitizer); set_parallel_main(None) - back to the default; a plain chain - never."""
        d = self._data()
        svc = next(c for c in d["chains"] if chains_model.is_service(c))
        plain = chains_model.find(d, "chain-90")
        self.assertNotIn("parallel_main", svc)
        self.assertEqual(chains_model.parallel_main_source(svc), "default")
        self.assertTrue(chains_model.parallel_main(svc, True) and chains_model.tun_bypass(svc, True))
        self.assertFalse(chains_model.parallel_main(svc, False) or chains_model.tun_bypass(svc, False))
        self.assertFalse(chains_model.parallel_main(plain, True) or chains_model.tun_bypass(plain, True))
        settings = {chains_model.PARALLEL_MAIN_DEFAULT_KEY: True}
        get = lambda k, dflt=None: settings.get(k, dflt)          # noqa: E731
        self.assertTrue(chains_model.parallel_main_default(get))
        import settings_manager
        with mock.patch.object(settings_manager, "get_setting", get):
            self.assertTrue(chains_model.parallel_main(svc))      # no `default`: read from the settings
            self.assertFalse(chains_model.parallel_main(plain))
            with self.assertRaises(ValueError):                   # "Прямой режим" off under the default mode
                chains_model.set_tun_bypass(d, svc["id"], False)
            chains_model.set_parallel_main(d, svc["id"], False)   # explicit off beats the default
            self.assertFalse(chains_model.parallel_main(svc))
            self.assertEqual(chains_model.parallel_main_source(svc), "chain")
            n = chains_model.normalize(json.loads(json.dumps(d)))
            self.assertIs(chains_model.find(n, svc["id"])["parallel_main"], False)
            self.assertFalse(chains_model.parallel_main(chains_model.find(n, svc["id"])))
            chains_model.set_parallel_main(d, svc["id"], None)    # reset: follows the default again
            self.assertNotIn("parallel_main", svc)
            self.assertTrue(chains_model.parallel_main(svc))
        settings[chains_model.PARALLEL_MAIN_DEFAULT_KEY] = "yes"  # anything but true - off
        self.assertFalse(chains_model.parallel_main_default(get))
        self.assertFalse(chains_model.parallel_main_default(lambda *a: 1 / 0))


class _ParHandler(tf.FakeHandler):
    def set_par_bridge(self, xray, api_port, new_uid, new_bridge_port=0, old_uid=None):
        self.calls.append(("par", api_port, new_uid, new_bridge_port, old_uid))
        return self.ok

    def set_via_main(self, xray, api_port, main_port):
        self.calls.append(("via", api_port, main_port))
        return self.ok


class ParallelRunnerTest(tf.RunnerBase):
    """chains_units in the parallel mode (a SOCKS5 node: the probes are handshakes with its server 5.6.7.8:1080)."""

    def setUp(self):
        data = tf.service_chains()
        chains_model.set_parallel_main(data, data["chains"][0]["id"], True)
        self.make(chains=chains_model.normalize(data))
        self.handler = _ParHandler()
        self.u._handler = self.handler
        self.u._main_port = lambda d, c: (1888, "")
        self.rt.alive[1888] = 20                                  # the main node's socket answers
        self.add_subs(1)
        self.w.step()

    def calls(self, kind):
        return [c for c in self.handler.calls if c[0] == kind]

    def par(self):
        return self.state()["parallel"]

    def test_starts_the_parallel_front(self):
        cid = self.cid()
        front = self.front_cfg()
        self.assertEqual(_bal(front, "bal-bridge"), {"tag": "bal-bridge", "selector": ["par-"],
                                                     "strategy": {"type": "random"}, "fallbackTag": "bal-bridge-fb"})
        self.assertEqual(_bal(front, "bal-bridge-fb"), {"tag": "bal-bridge-fb", "selector": ["via-main"],
                                                        "strategy": {"type": "random"}, "fallbackTag": "block"})
        self.assertEqual(_ob(front, "via-main")["settings"]["servers"][0]["port"], 1888)
        u1 = cf.units(self.chain())[0]
        self.assertEqual(_ob(front, "par-unit-1")["settings"]["servers"][0]["port"], u1["bridge_port"])
        # the units' bridge-in lets the observatory's probe through; the front's own lock - only the node's server
        self.assertEqual(self.unit_cfg("unit-1")["dests"], {1: [("5.6.7.8", 1080), ("www.gstatic.com", 80)]})
        self.assertEqual(self.u.runs[cid].build["dests"], [("5.6.7.8", 1080)])
        self.u.tick(cid)
        st = self.state()
        self.assertIs(st["ok"], True)
        self.assertEqual((self.par()["main"]["alive"], self.par()["main"]["ms"]), (True, 20))
        self.assertEqual(self.par()["bridge"], {"alive": True, "ms": 50, "unit_id": "unit-1"})
        self.assertTrue(any(m[0] == 1888 and m[1:] == ("5.6.7.8", 1080, True) for m in self.measured))

    def test_switch_changes_only_the_bridge_participant(self):
        cid = self.cid()
        api = self.u.runs[cid].api_port
        del self.rt.alive[1262]                                   # the bridge of unit-1 dies
        for _ in range(cf.FAILS_TO_SWITCH):
            self.u.tick(cid)
        self.assertEqual(self.switches[-1], (api, "unit-2", False))     # bal-chain only, never bo of bal-bridge
        bp2 = next(u["bridge_port"] for u in cf.units(self.chain()) if u["id"] == "unit-2")
        self.assertEqual(self.calls("par"), [("par", api, "unit-2", bp2, "unit-1")])
        self.assertEqual(self.calls("via"), [])                   # via-main untouched
        self.assertEqual((self.fronts(), self.host.restarts), (1, []))
        self.u.tick(cid)
        self.assertEqual(self.par()["bridge"]["unit_id"], "unit-2")

    def test_main_node_out_after_three_failures_and_back(self):
        cid = self.cid()
        api = self.u.runs[cid].api_port
        del self.rt.alive[1888]
        for _ in range(chains_units.MAIN_FAILS_OUT - 1):
            self.u.tick(cid)
        self.assertEqual(self.calls("via"), [])
        self.assertIsNot(self.par()["main"]["alive"], False)
        self.u.tick(cid)
        self.assertEqual(self.calls("via"), [("via", api, None)])
        self.assertIs(self.par()["main"]["alive"], False)
        self.assertIs(self.state()["ok"], True)                   # the bridge carries alone
        self.rt.alive[1888] = 25
        self.u.tick(cid)
        self.assertEqual(self.calls("via")[-1], ("via", api, 1888))
        self.assertEqual((self.par()["main"]["alive"], self.par()["main"]["ms"]), (True, 25))
        self.assertEqual(self.fronts(), 1)

    def test_no_block_error_while_the_main_node_answers(self):
        cid = self.cid()
        for p in (1262, 1310, 1263):
            self.rt.alive.pop(p, None)
        for _ in range(cf.FAILS_TO_SWITCH + 1):
            self.u.tick(cid)
        self.assertIsNone(self.u.runs[cid].front_target)         # bal-chain in block
        st = self.state()
        self.assertIs(st["ok"], True)
        self.assertFalse(st["error"])
        self.assertIs(self.par()["main"]["alive"], True)
        del self.rt.alive[1888]                                   # and now the main node too: as before
        for _ in range(chains_units.MAIN_FAILS_OUT):
            self.u.tick(cid)
        st = self.state()
        self.assertIs(st["ok"], False)
        self.assertTrue(st["error"])

    def test_mode_off_restarts_the_front_plain(self):
        cid = self.cid()
        chains_model.set_parallel_main(self.data, cid, False)
        self.data = chains_model.normalize(self.data)
        self.w.check()
        self.w.step()
        front = self.front_cfg()
        self.assertEqual(self.fronts(), 2)
        self.assertNotIn("burstObservatory", front)
        self.assertEqual(_bal(front, "bal-bridge")["selector"], ["unit-1.b"])
        self.assertEqual(self.unit_cfg("unit-1")["dests"], {1: [("5.6.7.8", 1080)]})
        self.u.tick(cid)
        self.assertIsNone(self.state().get("parallel"))


class MainPortTest(tf.RunnerBase):
    def test_loop_guard(self):
        self.make(chains=tf.service_chains())
        chain = self.chain()
        with mock.patch.object(chains_model, "system_tun_on", lambda get=None: True), \
                mock.patch.object(chains_model, "system_tun_port", lambda get=None: 1888), \
                mock.patch.object(chains_model, "system_tun_chain", lambda data: {"id": "c-main"}):
            with mock.patch.object(chains_model, "system_tun_current_sids", lambda data: ["Proxy-1"]):
                self.assertEqual(self.u._main_port_of(self.data, chain), (1888, ""))
            with mock.patch.object(chains_model, "system_tun_current_sids", lambda data: [chain["node"]]):
                port, why = self.u._main_port_of(self.data, chain)
                self.assertEqual(port, 0)
                self.assertIn("loop", why)
        with mock.patch.object(chains_model, "system_tun_on", lambda get=None: False):
            self.assertEqual(self.u._main_port_of(self.data, chain)[0], 0)


def _fake_dup(fn):
    fake = types.ModuleType(DUP)
    fake.bridge_extra_dests = fn
    return fake


class BridgeExtraDestsTest(tf.RunnerBase):
    """vless2socks.dup_vps_model.bridge_extra_dests(chain) (another module): (host, port) pairs or "host:port";
    missing / failing - none."""

    def _with(self, fake):
        saved_mod, saved_attr = sys.modules.get(DUP), getattr(vless2socks, "dup_vps_model", None)

        def restore():
            if saved_mod is None:
                sys.modules.pop(DUP, None)
            else:
                sys.modules[DUP] = saved_mod
            if saved_attr is None:
                if hasattr(vless2socks, "dup_vps_model"):
                    delattr(vless2socks, "dup_vps_model")
            else:
                vless2socks.dup_vps_model = saved_attr
        self.addCleanup(restore)
        sys.modules[DUP] = fake
        vless2socks.dup_vps_model = fake

    def test_normalized(self):
        if not (ROOT / "vless2socks" / "dup_vps_model.py").is_file() and DUP not in sys.modules:
            self.assertEqual(chains_units.bridge_extra_dests({"id": "c"}), [])      # missing: none
        self._with(_fake_dup(lambda chain: ["9.9.9.9:443", ("Dup.Example", "8443"), "[2001:db8::1]:51820", "bad",
                                            ("x", 0), "9.9.9.9:443"]))
        self.assertEqual(chains_units.bridge_extra_dests({"id": "c"}),
                         [("9.9.9.9", 443), ("dup.example", 8443), ("2001:db8::1", 51820)])
        sys.modules[DUP].bridge_extra_dests = lambda chain: 1 / 0
        self.assertEqual(chains_units.bridge_extra_dests({"id": "c"}), [])

    def test_units_front_and_units_get_them(self):
        self._with(_fake_dup(lambda chain: [("9.9.9.9", 443)]))
        self.make(chains=tf.service_chains())
        self.add_subs(1)
        self.w.step()
        self.assertEqual(self.u.runs[self.cid()].build["dests"], [("5.6.7.8", 1080), ("9.9.9.9", 443)])
        self.assertEqual(self.unit_cfg("unit-1")["dests"], {1: [("5.6.7.8", 1080), ("9.9.9.9", 443)]})
        rules = [r for r in self.front_cfg()["routing"]["rules"] if r["inboundTag"] == ["bridge-in"]]
        self.assertIn(("9.9.9.9", "443"), [(r.get("ip", [None])[0], r.get("port")) for r in rules])

    def test_plain_onbridge_chain_gets_the_hook_and_the_probe_dest(self):
        """A service chain WITHOUT sub-chains (no front, chains_watcher._keep_up): its bridge-in lock gets the dup
        VPS servers and, in the parallel mode, www.gstatic.com:80."""
        self._with(_fake_dup(lambda chain: [("9.9.9.9", 443)]))
        data = tf.service_chains()
        chains_model.set_parallel_main(data, data["chains"][0]["id"], True)
        self.make(chains=chains_model.normalize(data))
        self.w.step()
        cfg = self.rt.config(self.cid())
        self.assertIsNotNone(cfg, self.logs)
        self.assertEqual(cfg["dests"], {1: [("5.6.7.8", 1080), ("www.gstatic.com", 80), ("9.9.9.9", 443)]})


if __name__ == "__main__":
    unittest.main()
