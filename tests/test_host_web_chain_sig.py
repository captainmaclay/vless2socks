"""Mod "chains" (decision of the user 19.11.2026): the restart signature of a plain chain ignores the stored /
display hop keys (chains_watcher.SIG_SKIP_HOP_KEYS - "pool" after an auto-pick restarted chain-30 a second time), a
real key still changes it; Units._many keeps its results on the shared probe pool (no new pool per call). No Tk."""

import os
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

if not os.environ.get("V2S_MOD_PORT_CHAINS"):        # never the running app's port
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["V2S_MOD_PORT_CHAINS"] = str(_s.getsockname()[1])

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, ROOT / "mods" / "chains"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import chains_units  # noqa: E402
import chains_watcher  # noqa: E402
from vless2socks import chain_runtime  # noqa: E402


def _chain(**hop1):
    first = {"kind": "proxy", "ref": "Proxy-1", "type": "vless", "auto": True, "pool": ["Proxy-1", "Proxy-2"],
             "pool_source": "bridge", "pool_exclude": [], "pref": ""}
    first.update(hop1)
    return {"id": "chain-30", "port": 20030, "hops": [first, {"kind": "proxy", "ref": "Proxy-9", "type": "vless",
                                                              "auto": True, "pool": ["Proxy-9", "Proxy-8"]}]}


def _sig(chain, urls=("vless://a@h:1",), cands=("vless://b@h:2",)):
    return chain_runtime.signature(chains_watcher.sig_chain(chain), 1262, list(urls), candidate_urls=list(cands))


class SigTest(unittest.TestCase):
    def test_pool_does_not_change_signature(self):
        base = _sig(_chain())
        self.assertEqual(base, _sig(_chain(pool=["Proxy-2", "Proxy-1", "Proxy-5"])))
        self.assertEqual(base, _sig(_chain(pool=[])))
        ch = _chain()
        ch["hops"][1]["pool"] = ["Proxy-8"]
        self.assertEqual(base, _sig(ch))
        for k, v in (("pool_exclude", ["Proxy-3"]), ("pref", "Proxy-2"), ("sets", ["s1"]), ("set", "s1"),
                     ("bridge_src", "sets")):
            self.assertEqual(base, _sig(_chain(**{k: v})), k)

    def test_real_keys_change_signature(self):
        base = _sig(_chain())
        self.assertNotEqual(base, _sig(_chain(ref="Proxy-2")))              # the proxy of the hop
        self.assertNotEqual(base, _sig(_chain(type="wireguard")))           # its type
        self.assertNotEqual(base, _sig(_chain(kind="group")))
        self.assertNotEqual(base, _sig(_chain(socket=True)))
        self.assertNotEqual(base, _sig(_chain(lock=True)))
        ch = _chain()
        ch["port"] = 20031                                                 # the chain port
        self.assertNotEqual(base, _sig(ch))
        self.assertNotEqual(base, _sig(_chain(), urls=("vless://c@h:3",)))   # a hop URL
        self.assertNotEqual(base, _sig(_chain(), cands=("vless://d@h:4",)))  # a candidate (hops 2..N pool)

    def test_sig_chain_leaves_chain_as_is(self):
        ch = _chain()
        out = chains_watcher.sig_chain(ch)
        self.assertNotIn("pool", out["hops"][0])
        self.assertEqual(out["hops"][0]["ref"], "Proxy-1")
        self.assertEqual(ch["hops"][0]["pool"], ["Proxy-1", "Proxy-2"])
        self.assertEqual(out["port"], 20030)

    def test_plain_parts_has_no_pool(self):
        parts = chains_watcher.Watcher._plain_parts(chains_watcher.sig_chain(_chain()), 1262, [], 0, 0, 0, [], {})
        self.assertNotIn("pool", parts["hop 1"])
        self.assertIn("ref", parts["hop 1"])

    def test_watcher_signs_the_sig_chain(self):
        import inspect
        src = inspect.getsource(chains_watcher.Watcher)
        self.assertIn("self.rt.signature(sig_chain(chain),", src)
        self.assertIn("self._plain_parts(sig_chain(chain),", src)


class ManyTest(unittest.TestCase):
    def setUp(self):
        chains_units.shutdown_many_pool()
        self.u = chains_units.Units.__new__(chains_units.Units)
        self.u.threads = True
        self.lock = threading.Lock()
        self.now = 0
        self.peak = 0

        def measure(port, target):
            with self.lock:
                self.now += 1
                self.peak = max(self.peak, self.now)
            time.sleep(0.02 + (port % 3) * 0.01)
            with self.lock:
                self.now -= 1
            return {"ok": port % 2 == 0, "port": port, "target": target}
        self.u.measure = measure
        self.u._shared_measure = lambda p, t: {"shared": p}

    def tearDown(self):
        chains_units.shutdown_many_pool()

    def test_results_and_order(self):
        ports = [1305, 1301, 0, 1302, 1301, 1310, 1303]
        res = self.u._many(ports, ("probe", 0), shared=(1310,))
        self.assertEqual(list(res), [1305, 1301, 1302, 1310, 1303])
        self.assertEqual(res[1302], {"ok": True, "port": 1302, "target": ("probe", 0)})
        self.assertEqual(res[1310], {"shared": 1310})
        self.assertEqual(self.u._many([], ("probe", 0)), {})
        self.assertEqual(self.u._many([1400], ("probe", 0))[1400]["port"], 1400)

    def test_window_and_parallel(self):
        ports = list(range(2000, 2020))
        t0 = time.monotonic()
        res = self.u._many(ports, ("probe", 0), workers=4)
        self.assertEqual(list(res), ports)
        self.assertLessEqual(self.peak, 4)
        self.assertGreaterEqual(self.peak, 2)                      # in parallel
        self.assertLess(time.monotonic() - t0, 20 * 0.04)          # faster than one by one

    def test_no_new_pool_per_call(self):
        with mock.patch.object(chains_units, "ThreadPoolExecutor", wraps=chains_units.ThreadPoolExecutor) as tpe:
            for _ in range(5):
                self.u._many([3001, 3002, 3003], ("probe", 0))
            other = chains_units.Units.__new__(chains_units.Units)
            other.threads, other.measure = True, self.u.measure
            other._shared_measure = self.u._shared_measure
            other._many([3004, 3005], ("probe", 0))
        self.assertEqual(tpe.call_count, 1)                        # one shared pool for every call / every Units
        self.assertIs(chains_units._many_pool(), chains_units._MANY_POOL)

    def test_error_raised_and_pool_after_shutdown(self):
        def bad(port, target):
            if port == 4002:
                raise ValueError("boom")
            return port
        self.u.measure = bad
        with self.assertRaises(ValueError):
            self.u._many([4001, 4002, 4003], ("probe", 0))
        chains_units.shutdown_many_pool()
        self.assertIsNone(chains_units._MANY_POOL)
        self.assertEqual(self.u._many([4001, 4003], ("probe", 0)), {4001: 4001, 4003: 4003})   # made again

    def test_no_threads_inline(self):
        self.u.threads = False
        with mock.patch.object(chains_units, "ThreadPoolExecutor") as tpe:
            self.assertEqual(list(self.u._many([5001, 5002], ("probe", 0))), [5001, 5002])
        tpe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
