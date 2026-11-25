"""socks_client.hard_close, 19.11.2026: the socket of a probe is closed off the asyncio loop thread. On a box short of
ephemeral ports (~15.4k of 16384 taken) closesocket blocks for 1-12 s; inline on the shared probe loop it froze every
probe. Now the handle is detached from its socket object and closed by a small daemon pool (socks_client._Closer).
Checked here: the loop keeps running while a close is slow (a 2 s close simulated by wrapping socks_client._close_fd),
the reset is kept (the server sees a reset, the client's end is not in TIME_WAIT - netstat, as in
test_host_web_probe_stagger.py), one close per handle and no ResourceWarning, the inline fallback, the pool bounds
and a process exit that does not wait for a blocked close. Local sockets on 127.0.0.1 (port 0), no Tk, no network."""

import asyncio
import gc
import socket
import subprocess
import sys
import threading
import time
import unittest
import warnings
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vless2socks import socks_client as sc  # noqa: E402

SLOW = 2.0                        # the simulated closesocket
MAX_LAG = 0.2                     # the loop heartbeat may be late by this much at most while a close is slow


def _time_wait(client_port: int, server_port: int) -> bool:
    """netstat: the client's end 127.0.0.1:client_port -> :server_port is in TIME_WAIT."""
    import re
    out = subprocess.run(["netstat", "-an", "-p", "TCP"], capture_output=True, text=True, timeout=30).stdout
    return re.search(rf"127\.0\.0\.1:{client_port}\s+127\.0\.0\.1:{server_port}\s+TIME_WAIT", out) is not None


def _wait_until(cond, ceiling: float) -> bool:
    deadline = time.monotonic() + ceiling
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.02)
    return cond()


class Server:
    """127.0.0.1:<free port>, a thread per connection: reads until the client goes; records (client port, how) -
    "reset" or "eof"."""

    def __init__(self):
        self.closes: list = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        with conn:
            peer = conn.getpeername()[1]
            how = "eof"
            try:
                while conn.recv(4096):
                    pass
            except ConnectionResetError:
                how = "reset"
            except OSError:
                how = "error"
            self.closes.append((peer, how))

    def how(self, client_port):
        return [h for p, h in self.closes if p == client_port]

    def close(self):
        self.sock.close()


class _CloseLog:
    """Wraps socks_client._close_fd: each (fd, thread name, closed ok) after the real close; `delay` before it."""

    def __init__(self, test, delay: float = 0.0):
        self.calls: list = []
        self.done = threading.Event()

        def wrapped(fd):
            if delay:
                time.sleep(delay)
            ok = True
            try:
                socket.close(fd)          # the real closesocket: an OSError here = the handle was already closed
            except OSError:
                ok = False
            self.calls.append((fd, threading.current_thread().name, ok))
            self.done.set()

        p = mock.patch.object(sc, "_close_fd", wrapped)
        p.start()
        test.addCleanup(p.stop)


class HardCloseTest(unittest.TestCase):

    def setUp(self):
        self.srv = Server()
        self.addCleanup(self.srv.close)

    async def _open(self):
        reader, writer = await asyncio.open_connection("127.0.0.1", self.srv.port)
        writer.write(b"x")
        await writer.drain()
        port = writer.get_extra_info("sockname")[1]
        return reader, writer, port

    def _assert_reset(self, port):
        self.assertTrue(_wait_until(lambda: self.srv.how(port), 15), self.srv.closes)
        self.assertEqual(self.srv.how(port), ["reset"])
        time.sleep(0.2)
        self.assertFalse(_time_wait(port, self.srv.port))

    def test_loop_not_blocked_while_close_is_slow(self):
        log = _CloseLog(self, delay=SLOW)

        async def go():
            _r, writer, port = await self._open()
            raw = writer.transport._sock
            lag = 0.0
            last = time.monotonic()
            t0 = time.monotonic()
            sc.hard_close(writer.transport)
            self.assertEqual(raw.fileno(), -1)                 # the transport sees the socket gone at once
            await writer.wait_closed()
            while time.monotonic() - t0 < SLOW + 0.3:          # the heartbeat over the whole slow close
                await asyncio.sleep(0.02)
                now = time.monotonic()
                lag = max(lag, now - last - 0.02)
                last = now
            return port, lag

        port, lag = asyncio.run(go())
        self.assertLess(lag, MAX_LAG)
        self.assertTrue(log.done.wait(10))
        self.assertEqual(len(log.calls), 1)
        _fd, thread, ok = log.calls[0]
        self.assertTrue(thread.startswith("hard-close-"), thread)   # off the loop thread
        self.assertTrue(ok)                                         # the handle was still open: nobody closed it
        self._assert_reset(port)

    def test_shared_probe_loop_not_blocked(self):
        from vless2socks import chain_runtime as cr
        _CloseLog(self, delay=SLOW)
        loop = cr._shared_probe_loop()

        async def go():
            _r, writer, port = await self._open()
            beat = {"lag": 0.0, "stop": False}

            async def heartbeat():
                last = time.monotonic()
                while not beat["stop"]:
                    await asyncio.sleep(0.02)
                    now = time.monotonic()
                    beat["lag"] = max(beat["lag"], now - last - 0.02)
                    last = now

            hb = asyncio.ensure_future(heartbeat())
            await asyncio.sleep(0.05)
            sc.hard_close(writer.transport)
            await writer.wait_closed()
            await asyncio.sleep(SLOW + 0.3)
            beat["stop"] = True
            await hb
            return port, beat["lag"]

        port, lag = asyncio.run_coroutine_threadsafe(go(), loop).result(60)
        self.assertLess(lag, MAX_LAG)
        self._assert_reset(port)

    def test_one_close_no_resource_warning(self):
        log = _CloseLog(self)

        async def go():
            _r, writer, port = await self._open()
            tr = writer.transport
            sc.hard_close(tr)
            sc.hard_close(tr)                                   # as _tls_probe does: the second does nothing
            await writer.wait_closed()
            await asyncio.sleep(0.05)
            return port, tr

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            port, tr = asyncio.run(go())
            self.assertTrue(log.done.wait(10))
            self.assertIsNone(tr._sock)                          # connection_lost ran, its close was a no-op
            del tr
            gc.collect()
        self.assertEqual([str(w.message) for w in caught if issubclass(w.category, ResourceWarning)], [])
        time.sleep(0.2)
        self.assertEqual(len(log.calls), 1)
        self.assertTrue(log.calls[0][2])
        self._assert_reset(port)

    def test_selector_loop_one_close_reset(self):
        """The same on a SelectorEventLoop (the non-Windows default): abort() drops the reader by the cached fd before
        the detach, connection_lost's close is a no-op, the closer thread does the one close, the server sees a reset."""
        log = _CloseLog(self, delay=0.5)

        async def go():
            _r, writer, port = await self._open()
            tr = writer.transport
            fd = tr._sock_fd
            sc.hard_close(tr)
            self.assertEqual(tr._sock.fileno(), -1)
            self.assertNotIn(fd, [k.fd for k in asyncio.get_running_loop()._selector.get_map().values()])
            await writer.wait_closed()
            await asyncio.sleep(0.05)
            self.assertIsNone(tr._sock)
            return port, fd

        loop = asyncio.SelectorEventLoop()
        try:
            port, fd = loop.run_until_complete(go())
        finally:
            loop.close()
        self.assertTrue(log.done.wait(10))
        self.assertEqual(len(log.calls), 1)
        self.assertEqual(log.calls[0][0], fd)
        self.assertTrue(log.calls[0][1].startswith("hard-close-"), log.calls[0][1])
        self.assertTrue(log.calls[0][2])
        self._assert_reset(port)

    def test_inline_fallback_no_closer(self):
        log = _CloseLog(self)

        async def go():
            _r, writer, port = await self._open()
            raw = writer.transport._sock
            with mock.patch.object(sc, "_closer", return_value=None):
                sc.hard_close(writer.transport)
            self.assertEqual(raw.fileno(), -1)                  # closed inline
            await writer.wait_closed()
            return port

        port = asyncio.run(go())
        self.assertEqual(log.calls, [])
        self._assert_reset(port)

    def test_inline_fallback_queue_full(self):
        log = _CloseLog(self)

        async def go():
            _r, writer, port = await self._open()
            with mock.patch.object(sc._Closer, "submit", return_value=False):
                sc.hard_close(writer.transport)
            self.assertEqual(len(log.calls), 1)                 # closed here, on the caller's thread, at once
            self.assertEqual(log.calls[0][1], threading.current_thread().name)
            self.assertTrue(log.calls[0][2])
            await writer.wait_closed()
            return port

        port = asyncio.run(go())
        self._assert_reset(port)

    def test_inline_fallback_no_detach(self):
        closed = []

        class Raw:
            def fileno(self):
                return -1 if closed else 7

            def close(self):
                closed.append(True)

        class Tr:
            _sock = Raw()

            def get_extra_info(self, _name):
                return None

            def abort(self):
                pass

        with mock.patch.object(sc, "_close_fd") as cf:
            sc.hard_close(Tr())
            sc.hard_close(Tr())
        self.assertEqual(closed, [True])
        cf.assert_not_called()


class CloserTest(unittest.TestCase):
    """_Closer itself, with a fake close (no real handles)."""

    def test_bounded_threads_and_queue(self):
        gate = threading.Event()
        seen = []

        def fake(fd):
            seen.append(fd)
            gate.wait(10)

        with mock.patch.object(sc, "_close_fd", fake):
            c = sc._Closer(2, 3)
            self.assertTrue(c.submit(1))
            self.assertTrue(_wait_until(lambda: seen == [1], 5))
            self.assertTrue(c.submit(2))
            self.assertTrue(_wait_until(lambda: seen == [1, 2], 5))
            self.assertTrue(all(c.submit(fd) for fd in (3, 4, 5)))  # both busy: queued, no third thread
            self.assertFalse(c.submit(6))                            # the queue full: the caller closes it
            self.assertEqual(len(c._threads), 2)
            self.assertTrue(all(t.daemon for t in c._threads))
            gate.set()
            self.assertTrue(_wait_until(lambda: sorted(seen) == [1, 2, 3, 4, 5], 5))

    def test_a_close_that_raises_is_ignored(self):
        seen = []

        def fake(fd):
            seen.append(fd)
            raise OSError("boom")

        with mock.patch.object(sc, "_close_fd", fake):
            c = sc._Closer(1, 4)
            self.assertTrue(c.submit(1))
            self.assertTrue(c.submit(2))
            self.assertTrue(_wait_until(lambda: seen == [1, 2], 5))
            self.assertTrue(c._threads[0].is_alive())

    def test_exit_does_not_wait_for_a_blocked_close(self):
        code = ("import sys, time; sys.path.insert(0, %r)\n"
                "from vless2socks import socks_client as sc\n"
                "sc._close_fd = lambda fd: time.sleep(60)\n"
                "c = sc._closer(); assert c.submit(123456)\n"
                "time.sleep(0.3); print('bye')\n") % str(ROOT)
        t = time.monotonic()
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("bye", out.stdout)
        self.assertLess(time.monotonic() - t, 20)


if __name__ == "__main__":
    unittest.main()
