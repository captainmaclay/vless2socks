"""server_health: per-server history, score / rank, persistence, background checks, TCP probe."""

import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import server_health as sh  # noqa: E402


class _Inst:
    def __init__(self, url, running=False):
        self.cfg = {"url": url}
        self.running = running


class TestServerKey(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(sh.server_key("vless://uuid@1.2.3.4:443?security=reality#x"), "vless://1.2.3.4:443")
        self.assertEqual(sh.server_key({"url": "socks://u:p@Host.Example:1080"}), "socks5://host.example:1080")
        self.assertEqual(sh.server_key(_Inst("vless://a@example.com:8443?type=ws#n")), "vless://example.com:8443")
        self.assertEqual(sh.server_key("awg://k@h.example:4444"), "awg://h.example:4444")
        self.assertEqual(sh.server_key(""), "")
        self.assertEqual(sh.server_key({}), "")
        self.assertEqual(sh.server_key(object()), "")

    def test_same_server_same_key(self):
        a = sh.server_key("vless://u1@srv.example:443?security=tls#one")
        b = sh.server_key("vless://u2@srv.example:443?security=reality#two")
        self.assertEqual(a, b)

    def test_wireguard_conf_endpoint(self):
        conf = ("[Interface]\nPrivateKey = cGFzc3dvcmRwYXNzd29yZHBhc3N3b3JkcGFzc3dvcmQ=\nAddress = 10.0.0.2/32\n"
                "[Peer]\nPublicKey = cGFzc3dvcmRwYXNzd29yZHBhc3N3b3JkcGFzc3dvcmQ=\nAllowedIPs = 0.0.0.0/0\n"
                "Endpoint = 5.6.7.8:51820\n")
        self.assertEqual(sh.server_key({"url": conf}), "wg://5.6.7.8:51820")
        self.assertIsNone(sh.probe_target({"url": conf}))           # UDP: no TCP probe

    def test_probe_target(self):
        self.assertEqual(sh.probe_target("socks5://h.example:1080"), ("h.example", 1080))
        self.assertIsNone(sh.probe_target("awg://k@h.example:4444"))


class _TmpStore(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="srv_health_"))
        self.path = self.tmp / "runtime" / "server_health.json"
        self.store = sh.HealthStore(self.path, debounce_s=60)

    def tearDown(self):
        if self.store._timer is not None:
            self.store._timer.cancel()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestStore(_TmpStore):
    def test_record_stats(self):
        now = time.time()
        self.store.record("k", True, 100, ts=now - 30)
        self.store.record("k", True, 200, ts=now - 20)
        self.store.record("k", False, None, ts=now - 10)
        self.store.record("k", False, 50, ts=now)
        st = self.store.stats("k")
        self.assertEqual(st["samples"], 4)
        self.assertAlmostEqual(st["success_rate"], 0.5)
        self.assertAlmostEqual(st["avg_ping_ms"], 150)
        self.assertAlmostEqual(st["last_ok_ts"], now - 20)
        self.assertAlmostEqual(st["last_check_ts"], now)
        self.assertEqual(st["consecutive_fails"], 2)
        empty = self.store.stats("nope")
        self.assertEqual(empty, {"samples": 0, "success_rate": 0.0, "avg_ping_ms": None, "last_ok_ts": None,
                                 "last_check_ts": None, "consecutive_fails": 0})

    def test_history_bounded(self):
        for i in range(sh.HISTORY_LEN + 20):
            self.store.record("k", True, i)
        self.assertEqual(self.store.stats("k")["samples"], sh.HISTORY_LEN)

    def test_score_and_rank(self):
        for _ in range(20):
            self.store.record("fast", True, 40)
            self.store.record("slow", True, 900)
            self.store.record("dead", False, None)
        for i in range(20):
            self.store.record("flaky", i % 2 == 0, 60)
        self.store.record("broken_now", True, 40)
        for _ in range(3):
            self.store.record("broken_now", False, None)
        s = {k: self.store.score(k) for k in ("fast", "slow", "dead", "flaky", "unknown", "broken_now")}
        self.assertGreater(s["fast"], s["slow"])
        self.assertGreater(s["slow"], s["flaky"])
        self.assertGreater(s["unknown"], s["dead"])
        self.assertGreater(s["fast"], s["unknown"])
        self.assertLess(s["broken_now"], s["unknown"])
        self.assertTrue(10 < s["unknown"] < 50, s["unknown"])         # neutral-low
        ranked = self.store.rank(["dead", "unknown", "slow", "fast", "fast"])
        self.assertEqual(ranked, ["fast", "slow", "unknown", "dead"])

    def test_recency_decay(self):
        now = time.time()
        for i in range(10):
            self.store.record("old_bad_new_good", False, None, ts=now - 86400 - i)
            self.store.record("old_good_new_bad", True, 50, ts=now - 86400 - i)
        for i in range(5):
            self.store.record("old_bad_new_good", True, 50, ts=now - i)
            self.store.record("old_good_new_bad", False, None, ts=now - 100 - i)
        self.store.record("old_good_new_bad", True, 50, ts=now)       # no fail streak: decay alone decides
        self.assertGreater(self.store.score("old_bad_new_good"), self.store.score("old_good_new_bad"))

    def test_persistence_roundtrip(self):
        self.store.record("vless://a:1", True, 12.5, ts=1000.0)
        self.store.record("vless://a:1", False, None, ts=1001.0)
        self.store.flush()
        self.assertTrue(self.path.exists())
        again = sh.HealthStore(self.path)
        self.assertEqual(again.samples("vless://a:1"), [(1000.0, True, 12.5), (1001.0, False, None)])
        self.assertEqual(list(self.tmp.joinpath("runtime").glob("*.tmp")), [])

    def test_debounced_save(self):
        store = sh.HealthStore(self.path, debounce_s=0.2)
        store.record("k", True, 1)
        store.record("k", True, 2)
        self.assertFalse(self.path.exists())                          # not written at once
        end = time.monotonic() + 5
        while time.monotonic() < end and not self.path.exists():
            time.sleep(0.05)
        self.assertEqual(sh.HealthStore(self.path).stats("k")["samples"], 2)

    def test_corrupt_file(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for junk in ("{not json", "[1,2,3]", json.dumps({"servers": {"k": [["x"], [1.0, True, None]], 5: []}})):
            self.path.write_text(junk, encoding="utf-8")
            store = sh.HealthStore(self.path)
            self.assertLessEqual(store.stats("k")["samples"], 1)
            store.record("z", True, 1)
            store.flush()
            self.assertEqual(sh.HealthStore(self.path).stats("z")["samples"], 1)

    def test_thread_safe(self):
        def worker(n):
            for i in range(200):
                self.store.record(f"k{i % 5}", i % 3 != 0, i)
                self.store.score(f"k{n}")
        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(self.store.stats(f"k{i}")["samples"] for i in range(5)), 5 * sh.HISTORY_LEN)


class TestAsyncChecker(_TmpStore):
    def test_dedup_and_callback(self):
        gate = threading.Event()
        calls, results = [], []
        lock = threading.Lock()

        def check(item):
            with lock:
                calls.append(item)
            gate.wait(5)
            return item != "vless://bad:1", 33.0

        checker = sh.AsyncChecker(store=self.store, on_result=lambda *r: results.append(r), max_workers=4)
        try:
            first = checker.submit(["vless://ok:1", "vless://bad:1"], check)
            again = checker.submit(["vless://ok:1", "vless://bad:1", "vless://ok:2"], check)
            self.assertEqual(first, ["vless://ok:1", "vless://bad:1"])
            self.assertEqual(again, ["vless://ok:2"])                  # the two in flight dropped
            gate.set()
            end = time.monotonic() + 5
            while time.monotonic() < end and len(results) < 3:
                time.sleep(0.02)
            self.assertEqual(sorted(calls), ["vless://bad:1", "vless://ok:1", "vless://ok:2"])
            self.assertIn(("vless://ok:1", True, 33.0), results)
            self.assertIn(("vless://bad:1", False, None), results)    # no latency for a failure
            self.assertEqual(self.store.stats("vless://ok:1")["avg_ping_ms"], 33.0)
            self.assertEqual(self.store.stats("vless://bad:1")["consecutive_fails"], 1)
            end = time.monotonic() + 2
            while time.monotonic() < end and checker.in_flight():
                time.sleep(0.02)
            self.assertEqual(checker.submit(["vless://ok:1"], check), ["vless://ok:1"])   # free again
        finally:
            gate.set()
            checker.stop(wait=True)

    def test_bounded_parallelism_and_errors(self):
        active = peak = 0
        lock = threading.Lock()
        done = []

        def check(item):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            if item.endswith(":3"):
                raise RuntimeError("boom")
            return True, 1.0

        checker = sh.AsyncChecker(store=self.store, on_result=lambda *r: done.append(r), max_workers=2)
        try:
            checker.submit([f"socks5://h:{i}" for i in range(8)], check)
            end = time.monotonic() + 5
            while time.monotonic() < end and len(done) < 8:
                time.sleep(0.02)
            self.assertEqual(len(done), 8)
            self.assertLessEqual(peak, 2)
            self.assertIn(("socks5://h:3", False, None), done)
        finally:
            checker.stop(wait=True)

    def test_check_pool(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = srv.getsockname()[1]
        results = []
        checker = sh.AsyncChecker(store=self.store, max_workers=2)
        try:
            insts = [_Inst(f"socks5://127.0.0.1:{port}"), _Inst(f"socks5://u@127.0.0.1:{port}"),  # same server
                     _Inst("socks5://127.0.0.1:9", running=True),                                  # running: skip
                     _Inst("awg://k@127.0.0.1:4444"),                                              # UDP: skip
                     _Inst("")]
            queued = sh.check_pool(insts, on_result=lambda *r: results.append(r), checker=checker)
            self.assertEqual(queued, [insts[0]])
            end = time.monotonic() + 5
            while time.monotonic() < end and not results:
                time.sleep(0.02)
            self.assertEqual(results[0][0], insts[0])
            self.assertTrue(results[0][1])
            key = f"socks5://127.0.0.1:{port}"
            self.assertEqual(self.store.stats(key)["samples"], 1)
            # checked recently: skipped by the rate limit
            self.assertEqual(sh.check_pool(insts, checker=checker), [])
            # cap per cycle, longest unchecked first
            many = [_Inst(f"socks5://10.255.0.{i}:1") for i in range(1, 10)]
            self.store.record("socks5://10.255.0.1:1", True, 1, ts=time.time() - 10_000)
            picked = sh.check_pool(many, checker=checker, max_per_cycle=3, timeout=0.2)
            self.assertEqual(len(picked), 3)
            self.assertNotIn(many[0], picked)                          # oldest check goes after never-checked
        finally:
            checker.stop(wait=True)
            srv.close()


class TestProbeTcp(unittest.TestCase):
    def test_open_and_closed(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            ms = sh.probe_tcp("127.0.0.1", port, timeout=2.0)
            self.assertIsNotNone(ms)
            self.assertGreaterEqual(ms, 0.0)
            self.assertLess(ms, 2000.0)
        finally:
            srv.close()
        closed = socket.socket()
        closed.bind(("127.0.0.1", 0))
        free_port = closed.getsockname()[1]
        closed.close()
        self.assertIsNone(sh.probe_tcp("127.0.0.1", free_port, timeout=1.0))
        self.assertIsNone(sh.probe_tcp("no-such-host.invalid", 80, timeout=1.0))


class TestSingletons(unittest.TestCase):
    def test_get_store_singleton(self):
        self.assertIs(sh.get_store(), sh.get_store())
        self.assertIsInstance(sh.get_store(), sh.HealthStore)


if __name__ == "__main__":
    unittest.main()
