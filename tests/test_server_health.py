"""server_health: per-server history, latency sources and score / rank, persistence, background checks,
probes (TCP, TLS, SOCKS5 greeting, through the local SOCKS) - sockets mocked, no network."""

import json
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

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
        self.store.record("k", True, 100, ts=now - 30, source="socks")
        self.store.record("k", True, 200, ts=now - 20, source="tls")
        self.store.record("k", False, None, ts=now - 10)
        self.store.record("k", False, 50, ts=now)
        st = self.store.stats("k")
        self.assertEqual(st["samples"], 4)
        self.assertAlmostEqual(st["success_rate"], 0.5)
        self.assertAlmostEqual(st["avg_ping_ms"], 150)
        self.assertEqual(st["ping_samples"], 2)
        self.assertAlmostEqual(st["last_ping_ts"], now - 20)
        self.assertEqual(st["ping_source"], "tls")
        self.assertAlmostEqual(st["last_ok_ts"], now - 20)
        self.assertAlmostEqual(st["last_check_ts"], now)
        self.assertEqual(st["consecutive_fails"], 2)
        empty = self.store.stats("nope")
        self.assertEqual(empty, {"samples": 0, "success_rate": 0.0, "avg_ping_ms": None, "ping_samples": 0,
                                 "last_ping_ts": None, "ping_source": None, "last_ok_ts": None,
                                 "last_check_ts": None, "consecutive_fails": 0})

    def test_untrusted_latency_counts_for_availability_only(self):
        """tcp / unlabelled (GUI sweep, old files) latencies: kept, not in avg_ping_ms nor in the score."""
        for _ in range(10):
            self.store.record("tcp_fake_fast", True, 0.5, source="tcp")      # TUN local stack "to the USA"
            self.store.record("sweep", True, 1.2)                             # no source
            self.store.record("tls_real", True, 150, source="tls")
            self.store.record("no_ping", True, None, source="tcp")
        now = time.time()
        self.assertIsNone(self.store.stats("tcp_fake_fast")["avg_ping_ms"])
        self.assertIsNone(self.store.stats("sweep")["avg_ping_ms"])
        self.assertEqual(self.store.stats("tcp_fake_fast")["success_rate"], 1.0)
        # an untrusted 0.5 ms is the neutral ping part, exactly like no latency at all
        self.assertAlmostEqual(self.store.score("tcp_fake_fast", now), self.store.score("no_ping", now))
        self.assertAlmostEqual(self.store.score("sweep", now), self.store.score("no_ping", now))
        # a real 150 ms beats "no trusted ping" (neutral = 300 ms), the fake 0.5 ms no longer wins
        self.assertGreater(self.store.score("tls_real", now), self.store.score("tcp_fake_fast", now))
        self.assertEqual(self.store.samples("tcp_fake_fast")[0][2], 0.5)            # kept in the history
        self.assertEqual(self.store.samples("tcp_fake_fast", with_source=True)[0][3], "tcp")

    def test_old_file_without_source(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"version": 1, "servers": {
            "vless://a:1": [[1000.0, True, 0.7], [1001.0, True, 80.0, "socks"]]}}), encoding="utf-8")
        store = sh.HealthStore(self.path)
        self.assertEqual(store.samples("vless://a:1", with_source=True),
                         [(1000.0, True, 0.7, ""), (1001.0, True, 80.0, "socks")])
        self.assertEqual(store.stats("vless://a:1")["avg_ping_ms"], 80.0)       # the 0.7 ms of the old file: no

    def test_last_ts_and_attempts(self):
        self.store.record("k", True, 10, ts=100.0, source="socks")
        self.store.record("k", True, None, ts=200.0)
        self.assertEqual(self.store.last_ts("k", "socks"), 100.0)
        self.assertIsNone(self.store.last_ts("k", "tls"))
        self.store.note_attempt("k", "socks", ts=300.0)
        self.assertEqual(self.store.last_ts("k", "socks"), 300.0)
        self.assertEqual(self.store.stats("k")["samples"], 2)                    # an attempt is not a sample

    def test_history_bounded(self):
        for i in range(sh.HISTORY_LEN + 20):
            self.store.record("k", True, i)
        self.assertEqual(self.store.stats("k")["samples"], sh.HISTORY_LEN)

    def test_score_and_rank(self):
        for _ in range(20):
            self.store.record("fast", True, 40, source="socks")
            self.store.record("slow", True, 900, source="tls")
            self.store.record("dead", False, None)
        for i in range(20):
            self.store.record("flaky", i % 2 == 0, 60, source="socks")
        self.store.record("broken_now", True, 40, source="socks")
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
        self.store.record("vless://a:1", True, 12.5, ts=1000.0, source="tls")
        self.store.record("vless://a:1", False, None, ts=1001.0)
        self.store.flush()
        self.assertTrue(self.path.exists())
        again = sh.HealthStore(self.path)
        self.assertEqual(again.samples("vless://a:1"), [(1000.0, True, 12.5), (1001.0, False, None)])
        self.assertEqual(again.samples("vless://a:1", with_source=True)[0][3], "tls")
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
            return item != "vless://bad:1", 33.0, "tls"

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
        port = 1080
        results = []
        checker = sh.AsyncChecker(store=self.store, max_workers=2)
        greet = mock.patch.object(sh, "probe_socks5_greet", return_value=(True, 42.0))
        greet.start()
        try:
            insts = [_Inst(f"socks5://127.0.0.1:{port}"), _Inst(f"socks5://u@127.0.0.1:{port}"),  # same server
                     _Inst("socks5://127.0.0.1:9", running=True),                    # running, no SOCKS: skip
                     _Inst("awg://k@127.0.0.1:4444"),                                              # UDP: skip
                     _Inst("")]
            queued = sh.check_pool(insts, on_result=lambda *r: results.append(r), checker=checker)
            self.assertEqual(queued, [insts[0]])
            _wait(lambda: results)
            self.assertEqual(results[0], (insts[0], True, 42.0))
            key = f"socks5://127.0.0.1:{port}"
            self.assertEqual(self.store.stats(key)["samples"], 1)
            self.assertEqual(self.store.stats(key)["ping_source"], "greet")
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
            greet.stop()


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and not cond():
        time.sleep(0.02)
    return cond()


class _Running(_Inst):
    """A running proxy: local SOCKS on listen, healthy unless told."""

    def __init__(self, url, listen="127.0.0.1:1015", healthy=True, transitioning=False, telegram=False):
        super().__init__(url, running=True)
        self.cfg["listen"] = listen
        self.healthy, self.is_transitioning, self._tg = healthy, transitioning, telegram

    def get_listen(self):
        h, _, p = self.cfg["listen"].rpartition(":")
        return h, p

    def is_telegram_proxy(self):
        return self._tg


class TestCheckPoolSources(_TmpStore):
    """check_pool picks the probe by the proxy: running - through its local SOCKS; idle TLS / Reality - TLS;
    idle plain - TCP connect (untrusted latency; a local-stack connect is not recorded at all)."""

    def setUp(self):
        super().setUp()
        self.checker = sh.AsyncChecker(store=self.store, max_workers=4)
        self.results = []

    def tearDown(self):
        self.checker.stop(wait=True)
        super().tearDown()

    def pool(self, insts, **kw):
        self.results.clear()
        queued = sh.check_pool(insts, on_result=lambda *r: self.results.append(r), checker=self.checker, **kw)
        _wait(lambda: len(self.results) >= len(queued))
        return queued

    def test_running_measured_through_socks(self):
        run = _Running("vless://u@203.0.113.7:443?security=reality&sni=www.example.com#r", listen="0.0.0.0:1015")
        with mock.patch.object(sh, "probe_via_socks", return_value=(True, 140.0)) as via, \
                mock.patch.object(sh, "probe_tls") as tls:
            self.assertEqual(self.pool([run]), [run])
        via.assert_called_once()
        self.assertEqual(via.call_args.args[:2], ("0.0.0.0", 1015))
        self.assertEqual(via.call_args.kwargs["server_host"], "203.0.113.7")
        tls.assert_not_called()                                         # not probed from outside
        st = self.store.stats("vless://203.0.113.7:443")
        self.assertEqual((st["avg_ping_ms"], st["ping_source"]), (140.0, "socks"))
        # the GUI sweep records the running proxy every few s: the SOCKS probe is rate-limited by its own samples
        self.store.record("vless://203.0.113.7:443", True, 1.0)
        self.assertEqual(sh.check_pool([run], checker=self.checker), [])

    def test_running_failure_not_recorded_but_rate_limited(self):
        run = _Running("vless://u@203.0.113.8:443?security=tls#r")
        with mock.patch.object(sh, "probe_via_socks", return_value=(False, None)):
            self.assertEqual(self.pool([run]), [run])
            self.assertEqual(self.results[0], (run, False, None))
            self.assertEqual(self.store.stats("vless://203.0.113.8:443")["samples"], 0)   # the sweep's job
            self.assertEqual(sh.check_pool([run], checker=self.checker), [])            # attempt noted

    def test_running_not_measurable_skipped(self):
        insts = [_Running("vless://u@203.0.113.9:443#a", healthy=False),
                 _Running("vless://u@203.0.113.10:443#b", transitioning=True),
                 _Running("vless://u@203.0.113.11:443#c", telegram=True),
                 _Running("vless://u@203.0.113.12:443#d", listen="127.0.0.1:x")]
        with mock.patch.object(sh, "probe_via_socks") as via:
            self.assertEqual(sh.check_pool(insts, checker=self.checker), [])
        via.assert_not_called()

    def test_running_wins_over_idle_of_same_server(self):
        idle = _Inst("vless://u2@203.0.113.13:443?security=tls#idle")
        run = _Running("vless://u1@203.0.113.13:443?security=tls#run")
        with mock.patch.object(sh, "probe_via_socks", return_value=(True, 90.0)), \
                mock.patch.object(sh, "probe_tls", return_value=(True, 50.0)) as tls:
            self.assertEqual(self.pool([idle, run]), [run])
        tls.assert_not_called()

    def test_idle_tls_and_plain(self):
        tls_inst = _Inst("vless://u@203.0.113.20:443?security=reality&sni=www.example.com#t")
        plain = _Inst("vless://u@203.0.113.21:8080?security=none#p")
        with mock.patch.object(sh, "probe_tls", return_value=(True, 180.0)) as tls, \
                mock.patch.object(sh, "_tcp_connect", return_value=(45.0, "203.0.113.21")):
            self.assertEqual(len(self.pool([tls_inst, plain])), 2)
        self.assertEqual(tls.call_args.args[:2], ("203.0.113.20", 443))
        self.assertEqual(tls.call_args.kwargs["sni"], "www.example.com")
        self.assertEqual(self.store.stats("vless://203.0.113.20:443")["ping_source"], "tls")
        st = self.store.stats("vless://203.0.113.21:8080")
        self.assertEqual((st["samples"], st["success_rate"], st["avg_ping_ms"]), (1, 1.0, None))   # tcp: no ping
        self.assertEqual(self.store.samples("vless://203.0.113.21:8080", with_source=True)[0][3], "tcp")

    def test_idle_local_stack_connect_not_recorded(self):
        plain = _Inst("vless://u@203.0.113.22:8080?security=none#p")
        with mock.patch.object(sh, "_tcp_connect", return_value=(0.6, "203.0.113.22")):
            self.assertEqual(self.pool([plain]), [plain])
            self.assertEqual(self.store.stats("vless://203.0.113.22:8080")["samples"], 0)
            self.assertEqual(sh.check_pool([plain], checker=self.checker), [])           # attempt noted
        lan = _Inst("vless://u@192.168.1.50:8080?security=none#lan")
        with mock.patch.object(sh, "_tcp_connect", return_value=(0.6, "192.168.1.50")):
            self.pool([lan])
        self.assertEqual(self.store.stats("vless://192.168.1.50:8080")["samples"], 1)      # LAN: that fast is real


class _FakeSock:
    """Scripted socket: recv hands out ``answers`` in order (an exception instance is raised)."""

    def __init__(self, answers=()):
        self.answers, self.sent, self.closed = list(answers), [], False

    def settimeout(self, _t):
        pass

    def sendall(self, data):
        self.sent.append(bytes(data))

    def recv(self, n):
        if not self.answers:
            return b""
        got = self.answers.pop(0)
        if isinstance(got, BaseException):
            raise got
        if len(got) > n:
            self.answers.insert(0, got[n:])
            got = got[:n]
        return got

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _rounded(res):
    ok, ms = res
    return ok, (None if ms is None else round(ms, 6))


class _Clock:
    """perf_counter: the given values in order, then the last one."""

    def __init__(self, *values):
        self.values = list(values)

    def __call__(self):
        return self.values.pop(0) if len(self.values) > 1 else self.values[0]


class TestPlausibility(unittest.TestCase):
    def test_is_lan(self):
        for ip in ("192.168.1.1", "10.1.2.3", "172.20.0.1", "127.0.0.1", "169.254.1.1", "::1", "fe80::1",
                   "fd00::5", "::ffff:10.0.0.1", "localhost"):
            self.assertTrue(sh._is_lan(ip), ip)
        for ip in ("8.8.8.8", "203.0.113.5", "198.18.0.7", "198.19.255.1", "100.64.0.1", "2001:db8::1",
                   "example.com", ""):
            self.assertFalse(sh._is_lan(ip), ip)

    def test_plausible_ms(self):
        self.assertIsNone(sh.plausible_ms(0.4, "203.0.113.5"))             # local stack "to the USA"
        self.assertIsNone(sh.plausible_ms(1.9, "198.18.0.9"))              # fake-ip of the app TUN
        self.assertEqual(sh.plausible_ms(2.5, "203.0.113.5"), 2.5)
        self.assertEqual(sh.plausible_ms(0.4, "192.168.1.5"), 0.4)         # LAN: that fast is real
        self.assertIsNone(sh.plausible_ms(None, "8.8.8.8"))


class TestAnswerProbes(unittest.TestCase):
    """probe_tls / probe_socks5_greet: connect + first answer of the server, timed from connect start."""

    def run_probe(self, fn, sock, ip="203.0.113.5", end=100.150, **kw):
        with mock.patch.object(sh, "_connect", return_value=iter([(sock, ip, 100.0)])), \
                mock.patch.object(sh.time, "perf_counter", _Clock(end)):
            return _rounded(fn("srv.example", 443, **kw))

    def test_tls_server_hello(self):
        sock = _FakeSock([b"\x16\x03\x03\x00\x7a\x02"])
        self.assertEqual(self.run_probe(sh.probe_tls, sock, sni="www.example.com"), (True, 150.0))
        hello = sock.sent[0]
        self.assertEqual(hello[:2], b"\x16\x03")                          # a TLS handshake record
        self.assertIn(b"www.example.com", hello)                          # SNI of the Reality camouflage
        self.assertTrue(sock.closed)

    def test_tls_alert_counts_and_sni_falls_back_to_host(self):
        sock = _FakeSock([b"\x15\x03\x01\x00\x02"])
        self.assertEqual(self.run_probe(sh.probe_tls, sock), (True, 150.0))
        self.assertIn(b"srv.example", sock.sent[0])

    def test_tls_local_stack_answer_time_dropped(self):
        sock = _FakeSock([b"\x16\x03\x03"])
        self.assertEqual(self.run_probe(sh.probe_tls, sock, end=100.0008), (True, None))
        sock = _FakeSock([b"\x16\x03\x03"])
        ok, ms = self.run_probe(sh.probe_tls, sock, ip="192.168.1.9", end=100.0008)
        self.assertTrue(ok)
        self.assertAlmostEqual(ms, 0.8, places=3)

    def test_tls_no_answer(self):
        for answers in ([socket.timeout("t")], [b""], [b"HTTP/1.1 400"], [ConnectionResetError()]):
            self.assertEqual(self.run_probe(sh.probe_tls, _FakeSock(answers)), (False, None), answers)
        with mock.patch.object(sh, "_connect", return_value=iter([])):
            self.assertEqual(sh.probe_tls("srv.example", 443), (False, None))     # does not connect

    def test_socks5_greet(self):
        sock = _FakeSock([b"\x05\x00"])
        self.assertEqual(self.run_probe(sh.probe_socks5_greet, sock, end=100.080), (True, 80.0))
        self.assertEqual(sock.sent[0][:1], b"\x05")
        self.assertEqual(self.run_probe(sh.probe_socks5_greet, _FakeSock([b"\x16\x03"])), (False, None))

    def test_client_hello_is_real(self):
        hello = sh._client_hello("a.example")
        self.assertEqual(hello[0], 0x16)
        self.assertEqual(hello[5], 0x01)                                  # handshake type: ClientHello


class TestProbeViaSocks(unittest.TestCase):
    """probe_via_socks: the time from the CONNECT to the answer of the target through the server."""

    OK_REPLY = b"\x05\x00\x00\x01" + bytes(6)

    def run_via(self, socks, end=100.120, server_host="203.0.113.5", starts=(100.0,)):
        conns = iter(socks)
        with mock.patch.object(sh.socket, "create_connection", side_effect=lambda *a, **k: next(conns)), \
                mock.patch.object(sh.time, "perf_counter", _Clock(*starts, end)):
            return _rounded(sh.probe_via_socks("0.0.0.0", 1015, timeout=1.0, server_host=server_host))

    def test_http_answer(self):
        s = _FakeSock([b"\x05\x00", self.OK_REPLY, b"HTTP/1.1 301 Moved"])
        self.assertEqual(self.run_via([s]), (True, 120.0))
        self.assertEqual(s.sent[0], b"\x05\x01\x00")
        self.assertEqual(s.sent[1][:4], b"\x05\x01\x00\x01")
        self.assertTrue(s.sent[2].startswith(b"HEAD / HTTP/1.1"))

    def test_rejected_target_tries_next(self):
        bad = _FakeSock([b"\x05\x00", b"\x05\x05\x00\x01" + bytes(6)])
        dns = _FakeSock([b"\x05\x00", self.OK_REPLY, b"\x00\x2b\x56\x32"])     # DNS over TCP, same query id
        self.assertEqual(self.run_via([bad, dns], starts=(99.0, 100.0)), (True, 120.0))

    def test_no_answer_through_tunnel(self):
        socks = [_FakeSock([b"\x05\x00", self.OK_REPLY, socket.timeout("t")]) for _ in range(3)]
        self.assertEqual(self.run_via(socks), (False, None))

    def test_greeting_refused(self):
        self.assertEqual(self.run_via([_FakeSock([b"\x05\xff"])]), (False, None))

    def test_implausible_time_dropped(self):
        s = _FakeSock([b"\x05\x00", self.OK_REPLY, b"HTTP/1.1 200"])
        self.assertEqual(self.run_via([s], end=100.0005), (True, None))
        s = _FakeSock([b"\x05\x00", self.OK_REPLY, b"HTTP/1.1 200"])
        ok, ms = self.run_via([s], end=100.0005, server_host="192.168.1.2")
        self.assertTrue(ok)
        self.assertAlmostEqual(ms, 0.5, places=3)

    def test_local_socks_down(self):
        with mock.patch.object(sh.socket, "create_connection", side_effect=ConnectionRefusedError()):
            self.assertEqual(sh.probe_via_socks("127.0.0.1", 1015, timeout=0.5), (False, None))


class TestProbeSpec(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(sh.probe_spec("vless://u@1.2.3.4:443?security=reality&sni=www.example.com#x"),
                         ("tls", "1.2.3.4", 443, "www.example.com"))
        self.assertEqual(sh.probe_spec("vless://u@h.example:80?security=none#p")[0], "tcp")
        self.assertEqual(sh.probe_spec("socks5://u:p@h.example:1080")[0], "greet")
        self.assertEqual(sh.probe_spec("trojan://p@h.example:443?sni=a.example")[0], "tls")
        self.assertIsNone(sh.probe_spec("awg://k@h.example:4444"))
        self.assertIsNone(sh.probe_spec(""))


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
