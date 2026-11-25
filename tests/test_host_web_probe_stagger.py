"""chain_runtime.probe, 19.11.2026 (py-spy: the chains mod in the kernel, the ephemeral ports near the edge): the
targets one by one (_staggered - the next after PROBE_STAGGER_S of silence or at once when the one before failed;
the third HTTP target only when one of the first two failed or is silent), the TLS handshake on the probe loop
(_tls_probe) - a cancelled one resets its socket at once. Local fake SOCKS5 / TLS servers on 127.0.0.1 (port 0),
no Tk, no network.

The timing checks leave out the time the loop could not run (_LoopLag on the shared probe loop, _Stalls - the time
inside socks_client.hard_close - for a loop of asyncio.run): on a box short of ephemeral ports (19.11.2026: ~15.4k of
16384 taken) the closesocket syscall alone blocks for seconds - a plain loopback socket, no asyncio, measured up to
5.8 s; under 5 test copies at once one hard_close on the probe loop thread blocked for 12 s, the _run_probe guard
(timeout + 10 s) fired, the probe failed as it should. That is the kernel, not the probe's scheduling, which is what
these tests look at.
The same box lets a blocking accept() of the fake server return 1-4 s after the client's connect: a probe that must
succeed gets a wide timeout (WIDE - it ends at the answers anyway), and the step-sensitive checks use a step far
above that noise or check the deadlines themselves (test_dead_path_is_not_seen_later)."""

import asyncio
import datetime
import socket
import ssl
import struct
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

from vless2socks import chain_runtime as cr  # noqa: E402
from vless2socks import socks_client as sc  # noqa: E402

STEP = 0.4                                   # PROBE_STAGGER_S of StaggeredTest (fake coroutines, no sockets)
PROBE_STEP = cr.PROBE_STAGGER_S              # ProbeStaggerTest: the real one (1.25 s) - real loopback sockets, whose
                                             # connect alone takes up to 0.75 s on a box short of ports (module doc)
WIDE = 30.0                                  # the timeout of a probe that must succeed: it ends at the answers,
                                             # the timeout only bounds a box where an accept() lags for seconds
HTTP_OK = {h: (code, text) for h, _p, code, text in cr.PROBE_TARGETS}


def _make_cert(folder: Path) -> tuple[str, str]:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "probe.test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256()))
    cert_path, key_path = folder / "cert.pem", folder / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return str(cert_path), str(key_path)


class FakeSocks5:
    """SOCKS5 on 127.0.0.1:<free port>. modes {host: mode}: "ok" - the right HTTP answer (PROBE_TARGETS) / a TLS
    handshake (port 443), "refuse" - the CONNECT refused at once, "hang" - CONNECT accepted, then silence (for 443:
    the ClientHello is read and never answered). Records (t, host) of each CONNECT and (t, host, how) of each close
    the server saw on a hanging connection ("reset" / "eof"; the client ports in .peers)."""

    def __init__(self, modes: dict, tls_ctx=None):
        self.modes = modes
        self.tls_ctx = tls_ctx
        self.connects: list = []
        self.closes: list = []
        self.peers: list = []
        self.hello = threading.Event()               # a hanging TLS connection got its ClientHello
        self.t0 = time.monotonic()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    @staticmethod
    def _exact(conn, n):
        buf = b""
        while len(buf) < n:
            got = conn.recv(n - len(buf))
            if not got:
                raise OSError("eof")
            buf += got
        return buf

    def _one(self, conn):
        with conn:
            try:
                peer = conn.getpeername()[1]
                self._exact(conn, 3)
                conn.sendall(b"\x05\x00")
                self._exact(conn, 4)
                n = self._exact(conn, 1)[0]
                host = self._exact(conn, n).decode()
                port = struct.unpack("!H", self._exact(conn, 2))[0]
                self.connects.append((time.monotonic() - self.t0, host))
                mode = self.modes.get(host, "hang")
                if mode == "refuse":
                    conn.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
                conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                if mode == "ok" and port == 443:
                    with self.tls_ctx.wrap_socket(conn, server_side=True) as t:
                        t.recv(1)                         # until the client goes
                    return
                if mode == "ok":
                    conn.recv(4096)
                    code, text = HTTP_OK[host]
                    conn.sendall(f"HTTP/1.1 {code} X\r\nContent-Length: {len(text)}\r\n\r\n{text}".encode())
                    return
                if port == 443:                           # hang: read the ClientHello, answer nothing
                    if conn.recv(4096):
                        self.hello.set()
                how = "eof"
                try:
                    while conn.recv(4096):
                        pass
                except ConnectionResetError:
                    how = "reset"
                self.closes.append((time.monotonic() - self.t0, host, how))
                self.peers.append(peer)                         # the client's port (TIME_WAIT check)
            except (OSError, ssl.SSLError, IndexError, struct.error):
                pass

    def asked(self):
        return [h for _t, h in self.connects]

    def close(self):
        self.sock.close()


def _time_wait(client_port: int, server_port: int) -> bool:
    """netstat: the client's end 127.0.0.1:client_port -> :server_port is in TIME_WAIT."""
    import re
    import subprocess
    out = subprocess.run(["netstat", "-an", "-p", "TCP"], capture_output=True, text=True, timeout=30).stdout
    return re.search(rf"127\.0\.0\.1:{client_port}\s+127\.0\.0\.1:{server_port}\s+TIME_WAIT", out) is not None


def _run(coro):
    return asyncio.run(coro)


def _wait_until(cond, ceiling: float) -> bool:
    deadline = time.monotonic() + ceiling
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.02)
    return cond()


class _Stalls:
    """Seconds spent inside socks_client.hard_close while patched in (see the module doc): the probe's own time is
    the elapsed time minus .total. hard_close runs on one loop thread at a time here, so a plain sum is enough."""

    def __init__(self, test: unittest.TestCase):
        self._done = 0.0
        self._since = None                                # a hard_close still blocked (the guard can fire meanwhile)
        real = sc.hard_close

        def timed(transport):
            t = self._since = time.monotonic()
            try:
                real(transport)
            finally:
                self._since = None
                self._done += time.monotonic() - t

        p = mock.patch.object(sc, "hard_close", timed)   # chain_runtime imports it at the call: patched there too
        p.start()
        test.addCleanup(p.stop)

    @property
    def total(self) -> float:
        since = self._since
        return self._done + (time.monotonic() - since if since is not None else 0.0)


class _LoopLag:
    """Seconds the shared probe loop could not run (a heartbeat on it, every BEAT): blocked in closesocket, in any other
    call, or the process not scheduled at all - the probe's own time is the elapsed time minus .total. A beat late by
    less than SLACK (the 15.6 ms Windows timer) is not counted; a block still under way is."""

    BEAT, SLACK = 0.05, 0.035

    def __init__(self, test: unittest.TestCase, loop):
        self._late = 0.0
        self._last = time.monotonic()
        self._stop = False

        async def beat():
            while not self._stop:
                await asyncio.sleep(self.BEAT)
                now = time.monotonic()
                over = now - self._last - self.BEAT
                if over > self.SLACK:
                    self._late += over
                self._last = now

        fut = asyncio.run_coroutine_threadsafe(beat(), loop)

        def stop():
            self._stop = True
            fut.cancel()

        test.addCleanup(stop)

    @property
    def total(self) -> float:
        over = time.monotonic() - self._last - self.BEAT
        return self._late + (over if over > self.SLACK else 0.0)


class StaggeredTest(unittest.TestCase):
    """_staggered itself, with fake coroutines. The times count from the start of the first maker, inside the loop
    (asyncio.run makes and closes its own sockets: the closesocket stalls of the module doc)."""

    def _makers(self, plan, log):
        # plan: [(delay, result)] - each maker sleeps `delay` then returns `result`
        base: list = []

        def mk(i, delay, result):
            async def go():
                if not base:
                    base.append(time.monotonic())
                log.append((i, time.monotonic() - base[0]))
                try:
                    await asyncio.sleep(delay)
                except asyncio.CancelledError:
                    log.append((i, "cancelled"))
                    raise
                return result
            return go
        return [mk(i, d, r) for i, (d, r) in enumerate(plan)]

    def test_second_waits_for_the_step_while_the_first_is_silent(self):
        log = []
        got = _run(cr._staggered(self._makers([(5, 1.0), (0.05, 2.0), (0.05, 3.0)], log), 1, STEP))
        self.assertEqual(got, [2.0])
        starts = dict(x for x in log if x[1] != "cancelled")
        self.assertGreaterEqual(starts[1], STEP * 0.9)            # not before the step
        self.assertNotIn(2, starts)                               # the second answered: the third never started
        self.assertIn((0, "cancelled"), log)                      # the silent first is cancelled

    def test_a_failure_starts_the_next_at_once(self):
        log = []
        got = _run(cr._staggered(self._makers([(0.05, None), (0.05, True), (5, True)], log), 1, STEP))
        self.assertEqual(got, [True])
        starts = dict(x for x in log if x[1] != "cancelled")
        self.assertLess(starts[1], 0.05 + STEP / 2)               # right after the failure, not after the step
        self.assertNotIn(2, starts)

    def test_quorum_of_two_asks_two_when_both_answer(self):
        log = []
        got = _run(cr._staggered(self._makers([(0.05, 1.0), (0.05, 2.0), (0.05, 3.0)], log), 2, STEP))
        self.assertEqual(got, [1.0, 2.0])
        starts = dict(x for x in log if x[1] != "cancelled")
        self.assertEqual(sorted(starts), [0, 1])                  # the third is not asked
        self.assertLess(starts[1], STEP / 2)                      # the second at once after the first success

    def test_the_third_only_after_a_failure_and_the_quorum_holds(self):
        log = []
        got = _run(cr._staggered(self._makers([(0.05, 1.0), (0.05, None), (0.05, 3.0)], log), 2, STEP))
        self.assertEqual(got, [1.0, 3.0])
        starts = dict(x for x in log if x[1] != "cancelled")
        self.assertLess(starts[2], 0.1 + STEP / 2)
        log = []
        self.assertEqual(_run(cr._staggered(self._makers([(0.05, 1.0), (0.05, None), (0.05, False)], log), 2,
                                            STEP)), [])

    def test_quorum_out_of_reach_ends_early(self):
        log = []

        async def timed():
            t = time.monotonic()
            got = await cr._staggered(self._makers([(0.05, None), (0.05, None), (5, 3.0)], log), 2, STEP)
            return got, time.monotonic() - t

        got, took = _run(timed())
        self.assertEqual(got, [])
        self.assertLess(took, 1.0)                                # not waiting for the silent third
        self.assertIn((2, "cancelled"), log)


class ProbeStaggerTest(unittest.TestCase):
    """probe() through a fake SOCKS5; the TLS part answers by a fake (TlsProbeTest has the real one)."""

    def setUp(self):
        for p in (mock.patch.object(cr, "PROBE_STAGGER_S", PROBE_STEP),
                  mock.patch.object(cr, "_tls_probe", side_effect=self._tls)):
            p.start()
            self.addCleanup(p.stop)
        self.tls_asked = []
        # the shared probe loop free first: a close of the test before may still block it (the module doc)
        loop = cr._shared_probe_loop()
        asyncio.run_coroutine_threadsafe(asyncio.sleep(0), loop).result(120)
        self.stalls = _LoopLag(self, loop)
        # each GET as the client starts it: [(host, started, the deadline it was given)] - the fake server is a thread
        # per connection, under load it sees a CONNECT late (out of step with the client)
        self.gets = []
        real_get = sc.http_get_via_socks5

        self.outcomes = []                                         # (host, seconds, the status line / the error)

        async def get(*a, **k):
            now = time.monotonic()
            self.gets.append((k["host"], now, now + k["timeout"]))
            try:
                got = await real_get(*a, **k)
            except BaseException as e:
                self.outcomes.append((k["host"], round(time.monotonic() - now, 2), repr(e)[:160]))
                raise
            self.outcomes.append((k["host"], round(time.monotonic() - now, 2), got[0][:20]))
            return got

        # the hosts whose CONNECT the client sent (the server's greeting answered: it has accepted the connection)
        self.connect_sent = []
        real_connect = sc._connect

        async def connect(reader, writer, host, port, timeout):
            self.connect_sent.append(host)
            return await real_connect(reader, writer, host, port, timeout)

        for p in (mock.patch.object(sc, "http_get_via_socks5", get),   # probe() imports it at the call
                  mock.patch.object(sc, "_connect", connect)):
            p.start()
            self.addCleanup(p.stop)

    def started(self) -> dict:
        return {h: t for h, t, _until in self.gets}

    async def _tls(self, port, host, timeout):
        self.tls_asked.append(host)
        return True

    def _srv(self, modes):
        srv = FakeSocks5(modes)
        self.addCleanup(srv.close)
        return srv

    def test_healthy_path_asks_two_targets_and_one_real_site(self):
        srv = self._srv({h: "ok" for h in HTTP_OK})
        with mock.patch.object(cr, "PROBE_STAGGER_S", WIDE / 2):    # the third only by a failure, never by a slow box
            ok, ms = cr.probe(srv.port, timeout=WIDE)
        self.assertTrue(ok, self.outcomes)
        self.assertGreaterEqual(ms, 1)
        self.assertEqual(srv.asked(), [h for h, *_r in cr.PROBE_TARGETS[:cr.PROBE_QUORUM]])
        self.assertEqual(self.tls_asked, [cr.REAL_TARGETS[0]])   # before: 3 HTTP + 3 TLS

    def test_first_refused_the_second_at_once(self):
        first, second, third = (h for h, *_r in cr.PROBE_TARGETS)
        srv = self._srv({first: "refuse", second: "ok", third: "ok"})
        step = WIDE / 3                                           # a waited step would show far above the noise
        t = time.monotonic()
        with mock.patch.object(cr, "PROBE_STAGGER_S", step):
            self.assertTrue(cr.probe(srv.port, timeout=WIDE)[0], self.outcomes)
        self.assertLess(time.monotonic() - t - self.stalls.total, step)   # no step waited anywhere
        times = self.started()
        self.assertEqual(set(times), {first, second, third})      # the third: one of the first two failed
        self.assertLess(times[second] - times[first], step / 2)
        self.assertEqual(set(srv.asked()), {first, second, third})

    def test_silent_target_the_third_after_the_step(self):
        first, second, third = (h for h, *_r in cr.PROBE_TARGETS)
        srv = self._srv({first: "ok", second: "hang", third: "ok"})
        self.assertTrue(cr.probe(srv.port, timeout=WIDE)[0], self.outcomes)  # the quorum as before: 2 of 3
        times = self.started()
        self.assertGreaterEqual(times[third] - times[second], PROBE_STEP * 0.9)
        _wait_until(lambda: srv.closes, 5)
        self.assertEqual([c[1] for c in srv.closes], [second])    # the cancelled silent one is closed

    def test_quorum_out_of_reach_fails(self):
        first, second, third = (h for h, *_r in cr.PROBE_TARGETS)
        srv = self._srv({first: "ok", second: "refuse", third: "refuse"})
        t = time.monotonic()
        self.assertEqual(cr.probe(srv.port, timeout=WIDE), (False, None))
        # known at the refusals, not at the deadline
        self.assertLess(time.monotonic() - t - self.stalls.total, WIDE / 3)

    def test_dead_path_is_not_seen_later(self):
        srv = self._srv({})                                        # every target silent
        step, timeout = STEP, 2 * STEP + 6.0                      # the third (after 2 steps) has 6 s to connect
        t = time.monotonic()
        with mock.patch.object(cr, "PROBE_STAGGER_S", step):
            self.assertEqual(cr.probe(srv.port, timeout=timeout), (False, None))
        took = time.monotonic() - t - self.stalls.total
        given = self.gets
        self.assertEqual(len(given), 3)                           # all three started, one by one
        self.assertGreaterEqual(given[2][1] - given[0][1], 2 * step * 0.9)
        for _host, _started, until in given:                      # one deadline: a later start gets less time
            self.assertAlmostEqual(until, t + timeout, delta=0.1)
        self.assertLess(took, timeout + 1.0)                      # not timeout + the steps waited on top
        # every CONNECT the client sent reaches the server (a thread per connection: under load it is seen there late).
        # Not "always 3": on this box a loopback connect / accept now and then lags past any deadline (seen: 2 of the 3
        # never accepted within 6.8 s) - the three were asked all the same (given, above)
        self.assertTrue(_wait_until(lambda: len(srv.connects) >= len(self.connect_sent), 3),
                        (srv.connects, self.connect_sent))
        self.assertEqual(sorted(srv.asked()), sorted(self.connect_sent))
        self.assertEqual(srv.asked()[:1], [cr.PROBE_TARGETS[0][0]])   # the first one at least, at once


class TlsProbeTest(unittest.TestCase):
    """_tls_probe: a real TLS handshake on the loop; a cancelled one resets its socket at once."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cert, key = _make_cert(Path(cls.tmp.name))
        cls.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.ctx.load_cert_chain(cert, key)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _srv(self, modes):
        srv = FakeSocks5(modes, self.ctx)
        self.addCleanup(srv.close)
        return srv

    def test_handshake_ok_and_refused(self):
        srv = self._srv({"github.com": "ok", "www.microsoft.com": "refuse"})
        self.assertTrue(_run(cr._tls_probe(srv.port, "github.com", WIDE / 2)))
        self.assertFalse(_run(cr._tls_probe(srv.port, "www.microsoft.com", WIDE / 2)))
        self.assertFalse(_run(cr._tls_probe(cr.free_port(), "github.com", 1)))

    def test_cancel_resets_the_socket(self):
        srv = self._srv({"github.com": "hang"})
        stalls = _Stalls(self)

        async def go():
            task = asyncio.ensure_future(cr._tls_probe(srv.port, "github.com", 10))
            for _ in range(1000):                         # an accept() can lag for seconds (module doc)
                if srv.hello.is_set():
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(srv.hello.is_set())                   # the handshake is under way
            cancelled_at = time.monotonic() - srv.t0
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            return cancelled_at

        cancelled_at = _run(go())
        _wait_until(lambda: srv.closes, 5)
        self.assertEqual(len(srv.closes), 1)
        closed_at, _host, _how = srv.closes[0]
        # at once, not at the end of a handshake (its own timeout here is 10 s)
        self.assertLess(closed_at - cancelled_at - stalls.total, 0.5)
        time.sleep(0.2)
        # SO_LINGER {1, 0} + abort: the client's end is reset, not left in TIME_WAIT (a plain close of the side that
        # closes first - the client here - would be)
        self.assertFalse(_time_wait(srv.peers[0], srv.port))

    def test_probe_real_site_staggered_loser_reset(self):
        # the first real site hangs in its handshake, the second answers after the step; the first is reset
        modes = {h: "ok" for h in HTTP_OK}
        modes.update({cr.REAL_TARGETS[0]: "hang", cr.REAL_TARGETS[1]: "ok", cr.REAL_TARGETS[2]: "ok"})
        srv = self._srv(modes)
        # a wider step here: the second handshake (a fresh TLS context on a loaded box) must end within it, or the
        # third is started too - right by _staggered, but not what this test looks at
        with mock.patch.object(cr, "PROBE_STAGGER_S", 2.5):
            self.assertTrue(cr.probe(srv.port, timeout=WIDE)[0])
        asked = srv.asked()
        self.assertIn(cr.REAL_TARGETS[1], asked)
        self.assertNotIn(cr.REAL_TARGETS[2], asked)               # the second answered: the third not asked
        _wait_until(lambda: srv.closes, 5)
        self.assertEqual([h for _t, h, _how in srv.closes], [cr.REAL_TARGETS[0]])
        time.sleep(0.2)
        self.assertFalse(_time_wait(srv.peers[0], srv.port))


if __name__ == "__main__":
    unittest.main()
