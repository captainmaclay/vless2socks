"""Shared loop / bounded pools of geo_ip, tunnel_probe and the IPC server (19.11.2026): the geo lookups reuse one
event loop, the deep tunnel probe and the IPC connections run on bounded pools of reused threads, probe sockets close
with SO_LINGER {on, 0}, the IPC server lets the client close first - and every answer is the same as before.
Own fake servers on 127.0.0.1 port 0 only; the IPC server on a free port, never 10199. No Tk."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
import threading
import time
import unittest
from unittest import mock

import geo_ip
from vless2socks import ipc_server, tunnel_probe
from vless2socks.ipc_server import SingleInstanceIpcServer, send_ipc_command, send_ipc_request
from vless2socks.tunnel_probe import DaemonPool, probe_socks5_tunnel


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _recv_exact(c: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = c.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("eof")
        buf += chunk
    return buf


class FakeSocks:
    """SOCKS5 (no auth) that accepts any CONNECT and lets answer(host, port, conn) talk as the target."""

    def __init__(self, answer=None, greeting_reply=b"\x05\x00"):
        self.answer = answer
        self.greeting_reply = greeting_reply
        self.targets: list = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c: socket.socket):
        try:
            with c:
                c.settimeout(5)
                _recv_exact(c, 3)
                c.sendall(self.greeting_reply)
                if self.greeting_reply != b"\x05\x00":
                    return
                head = _recv_exact(c, 4)
                if head[3] == 1:
                    host = socket.inet_ntoa(_recv_exact(c, 4))
                elif head[3] == 3:
                    host = _recv_exact(c, _recv_exact(c, 1)[0]).decode("idna")
                else:
                    host = "?"
                port = int.from_bytes(_recv_exact(c, 2), "big")
                self.targets.append((host, port))
                c.sendall(b"\x05\x00\x00\x01" + b"\x00" * 6)
                if self.answer:
                    self.answer(host, port, c)
                else:
                    try:
                        c.recv(1024)
                    except OSError:
                        pass
        except (OSError, ConnectionError):
            pass


def _read_http_request(c: socket.socket) -> bytes:
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = c.recv(4096)
        if not chunk:
            break
        buf += chunk
    return buf


def _geo_answer(ip_api_ok=True):
    def answer(host, port, c):
        _read_http_request(c)
        if host == "ip-api.com":
            body = json.dumps({"status": "success" if ip_api_ok else "fail", "country": "Finland",
                               "countryCode": "FI", "city": "Helsinki", "query": "203.0.113.7"})
        else:
            body = json.dumps({"success": True, "ip": "198.51.100.9", "country": "Germany",
                               "country_code": "DE", "city": "Berlin"})
        data = body.encode()
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                  + str(len(data)).encode() + b"\r\n\r\n" + data)
    return answer


def _deep_answer(good=True):
    right = {
        "www.gstatic.com": b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n",
        "www.msftconnecttest.com": b"HTTP/1.1 200 OK\r\nContent-Length: 22\r\n\r\nMicrosoft Connect Test",
        "captive.apple.com": b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n<HTML>Success</HTML>",
    }

    def answer(host, port, c):
        _read_http_request(c)
        if good:
            c.sendall(right.get(host, b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n"))
        else:                                   # the interceptor of 13.11.2026: 301 for everything
            c.sendall(b"HTTP/1.1 301 Moved Permanently\r\nLocation: https://x/\r\nContent-Length: 0\r\n\r\n")
    return answer


def _threads(prefix: str) -> int:
    return sum(1 for t in threading.enumerate() if t.name.startswith(prefix))


class GeoSharedLoop(unittest.TestCase):
    def setUp(self):
        geo_ip._GEO_CACHE.clear()
        self.addCleanup(geo_ip._GEO_CACHE.clear)

    def _fake(self, **kw):
        fake = FakeSocks(_geo_answer(**kw))
        self.addCleanup(fake.close)
        return fake

    def test_one_loop_is_reused_between_calls(self):
        fake = self._fake()
        first = geo_ip.fetch_geo_via_socks("127.0.0.1", fake.port, timeout=3.0)
        self.assertTrue(first["verified"], first)
        self.assertEqual((first["ip"], first["country"], first["country_code"], first["city"], first["flag"]),
                         ("203.0.113.7", "Finland", "FI", "Helsinki", geo_ip.code_to_flag("FI")))
        loop, thread = geo_ip._geo_loop_box["loop"], geo_ip._geo_loop_box["thread"]
        self.assertIsNotNone(loop)
        self.assertTrue(thread.is_alive())
        real_new = asyncio.new_event_loop
        with mock.patch.object(geo_ip.asyncio, "new_event_loop", side_effect=real_new) as made:
            for _ in range(5):
                geo_ip.invalidate_cache("127.0.0.1", fake.port)
                again = geo_ip.fetch_geo_via_socks("127.0.0.1", fake.port, timeout=3.0)
                self.assertTrue(again["verified"])
        self.assertEqual(made.call_count, 0, "no event loop of its own per call")
        self.assertIs(geo_ip._geo_loop_box["loop"], loop)
        self.assertIs(geo_ip._geo_loop_box["thread"], thread)
        self.assertEqual(_threads("geo-ip-loop"), 1)
        self.assertLessEqual(_threads("geo-io"), geo_ip.GEO_IO_THREADS)

    def test_fallback_api_and_cache_as_before(self):
        fake = self._fake(ip_api_ok=False)
        got = geo_ip.fetch_geo_via_socks("127.0.0.1", fake.port, timeout=3.0)
        self.assertTrue(got["verified"])
        self.assertEqual((got["ip"], got["country_code"]), ("198.51.100.9", "DE"))
        hosts = [h for h, _p in fake.targets]
        self.assertEqual(hosts, ["ip-api.com", "ipwho.is"])
        geo_ip.fetch_geo_via_socks("127.0.0.1", fake.port, timeout=3.0)      # from the cache: no new GET
        self.assertEqual(len(fake.targets), 2)

    def test_dead_proxy_is_an_error_not_an_exception(self):
        got = geo_ip.fetch_geo_via_socks("127.0.0.1", _free_port(), timeout=1.0)
        self.assertFalse(got["verified"])
        self.assertTrue(got["error"])

    def test_async_runs_on_a_bounded_pool(self):
        fake = self._fake()
        n = geo_ip.GEO_ASYNC_WORKERS * 2 + 3
        got, done = [], threading.Event()
        lock = threading.Lock()

        def cb(data):
            with lock:
                got.append(data)
                if len(got) == n:
                    done.set()

        for _ in range(n):
            geo_ip.fetch_geo_async("127.0.0.1", fake.port, cb)
        self.assertTrue(done.wait(20), f"{len(got)}/{n} callbacks")
        self.assertTrue(all(d["verified"] for d in got))
        pool = geo_ip._geo_pool()
        self.assertLessEqual(pool.size, geo_ip.GEO_ASYNC_WORKERS)
        self.assertLessEqual(_threads("geo-async"), geo_ip.GEO_ASYNC_WORKERS)
        self.assertIs(geo_ip._geo_pool(), pool)


class TunnelProbe(unittest.TestCase):
    def _fake(self, answer=None, **kw):
        fake = FakeSocks(answer, **kw)
        self.addCleanup(fake.close)
        return fake

    def test_shallow_answers_as_before(self):
        fake = self._fake()
        self.assertEqual(probe_socks5_tunnel("127.0.0.1", fake.port, timeout=2.0), (True, "Tunnel active"))
        self.assertEqual(fake.targets[0], tunnel_probe.TARGETS[0])
        ok, why = probe_socks5_tunnel("127.0.0.1", _free_port(), timeout=1.0)
        self.assertFalse(ok)
        self.assertIn("unreachable", why)

    def test_handshake_rejected(self):
        fake = self._fake(greeting_reply=b"\x05\xff")
        ok, why = probe_socks5_tunnel("127.0.0.1", fake.port, timeout=2.0)
        self.assertFalse(ok)
        self.assertIn("Handshake rejected", why)

    def test_probe_socket_closes_with_linger_zero(self):
        fake = self._fake()
        s, why = tunnel_probe._connect("127.0.0.1", fake.port, "1.1.1.1", 53, 2.0)
        self.assertIsNotNone(s, why)
        with s:
            size = 4 if os.name == "nt" else 8
            onoff, secs = struct.unpack("HH" if os.name == "nt" else "ii",
                                        s.getsockopt(socket.SOL_SOCKET, socket.SO_LINGER, size))
        self.assertEqual((onoff != 0, secs), (True, 0))

    def test_deep_probe_uses_one_bounded_pool(self):
        good = self._fake(_deep_answer(True))
        bad = self._fake(_deep_answer(False))
        pool = tunnel_probe._deep_pool()
        for _ in range(4):
            self.assertEqual(probe_socks5_tunnel("127.0.0.1", good.port, timeout=2.0, deep=True),
                             (True, "Tunnel active (end-to-end)"))
            ok, why = probe_socks5_tunnel("127.0.0.1", bad.port, timeout=2.0, deep=True)
            self.assertFalse(ok)
            self.assertIn("does not answer", why)
        self.assertIs(tunnel_probe._deep_pool(), pool)
        self.assertLessEqual(pool.size, tunnel_probe.DEEP_WORKERS)
        self.assertLessEqual(_threads("tunnel-deep"), tunnel_probe.DEEP_WORKERS)
        # parallel deep probes: all answered, the pool never above its bound
        res, lock = [], threading.Lock()

        def one():
            r = probe_socks5_tunnel("127.0.0.1", good.port, timeout=2.0, deep=True)
            with lock:
                res.append(r)

        ts = [threading.Thread(target=one) for _ in range(15)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(res, [(True, "Tunnel active (end-to-end)")] * 15)
        self.assertLessEqual(pool.size, tunnel_probe.DEEP_WORKERS)


class DaemonPoolBound(unittest.TestCase):
    def test_bounded_reused_daemon_threads(self):
        pool = DaemonPool(3, "t-pool")
        self.addCleanup(pool.shutdown)
        gate = threading.Event()
        running, peak, lock = [0], [0], threading.Lock()

        def task(i):
            with lock:
                running[0] += 1
                peak[0] = max(peak[0], running[0])
            gate.wait(5)
            with lock:
                running[0] -= 1
            return i * 2

        futs = [pool.submit(task, i) for i in range(12)]
        time.sleep(0.2)
        self.assertEqual(pool.size, 3)
        self.assertTrue(futs[-1].cancel(), "a queued task can be dropped")
        gate.set()
        self.assertEqual([f.result(5) for f in futs[:-1]], [i * 2 for i in range(11)])
        self.assertEqual(peak[0], 3)
        self.assertTrue(all(t.daemon for t in threading.enumerate() if t.name.startswith("t-pool")))
        names = {t.name for t in threading.enumerate() if t.name.startswith("t-pool")}
        self.assertEqual(pool.submit(lambda: threading.current_thread().name).result(5) in names, True)
        self.assertEqual(pool.size, 3)

    def test_exception_goes_to_the_future(self):
        pool = DaemonPool(1, "t-pool-exc")
        self.addCleanup(pool.shutdown)
        with self.assertRaises(ZeroDivisionError):
            pool.submit(lambda: 1 / 0).result(5)
        self.assertEqual(pool.submit(lambda: 7).result(5), 7)


class IpcPool(unittest.TestCase):
    def _server(self, **kw):
        port = _free_port()
        server = SingleInstanceIpcServer(port=port, **kw)
        self.assertTrue(server.start())
        self.addCleanup(server.stop)
        self.assertNotEqual(port, 10199)
        return server, port

    def test_answers_as_before(self):
        big = json.dumps({"ok": True, "pad": "x" * 70000})
        calls = []

        def on_command(name, args):
            calls.append((name, args))
            return big

        _server, port = self._server(on_command=on_command, on_other=lambda n, raw: "R " + raw if n == "MINE" else None)
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")
        self.assertEqual(send_ipc_command("SHOW", port=port), "OK")
        self.assertEqual(send_ipc_command("refresh", port=port), "OK")
        self.assertEqual(send_ipc_request("node_set_on_bridge Proxy-5 1", port=port), big)
        self.assertEqual(calls, [("NODE_SET_ON_BRIDGE", ["Proxy-5", "1"])])
        self.assertEqual(send_ipc_request('WEB {"op": "a b"}', port=port), big)
        self.assertEqual(calls[-1], ("WEB", ['{"op": "a b"}']))
        self.assertEqual(send_ipc_command("mine x  y", port=port), "R mine x  y")
        self.assertEqual(send_ipc_command("NOPE", port=port), "UNKNOWN")

    def test_client_closes_first_and_eof_reader_still_gets_the_reply(self):
        _server, port = self._server()
        # a line reader that closes at once: the server is the passive closer
        t0 = time.monotonic()
        for _ in range(20):
            self.assertEqual(send_ipc_command("PING", port=port), "PONG")
        self.assertLess(time.monotonic() - t0, 20 * ipc_server.CLOSE_GRACE_S, "no grace wait when the client closes")
        # a client that reads until the server's close: the reply whole, the close after the grace
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(b"PING\n")
            t0 = time.monotonic()
            buf = b""
            while True:
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
            took = time.monotonic() - t0
        self.assertEqual(buf, b"PONG\n")
        self.assertLess(took, ipc_server.CLOSE_GRACE_S + 2.0)

    def test_connections_run_on_a_bounded_pool(self):
        gate = threading.Event()
        inside, peak, lock = [0], [0], threading.Lock()

        def on_command(name, args):
            with lock:
                inside[0] += 1
                peak[0] = max(peak[0], inside[0])
            gate.wait(10)
            with lock:
                inside[0] -= 1
            return '{"ok": true, "n": %s}' % args[0]

        with mock.patch.object(ipc_server, "IPC_WORKERS", 4):
            server, port = self._server(on_command=on_command)
        res, rlock = {}, threading.Lock()

        def client(i):
            r = send_ipc_request(f"NODE_LIST {i}", port=port, timeout=15)
            with rlock:
                res[i] = r

        ts = [threading.Thread(target=client, args=(i,)) for i in range(10)]
        for t in ts:
            t.start()
        time.sleep(0.6)
        self.assertEqual(server._pool.size, 4)
        self.assertEqual(peak[0], 4)
        gate.set()
        for t in ts:
            t.join(20)
        self.assertEqual(res, {i: '{"ok": true, "n": %d}' % i for i in range(10)})
        self.assertLessEqual(server._pool.size, 4)
        self.assertLessEqual(_threads("IpcClient"), 4)
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")

    def test_stop_and_start_again(self):
        server, port = self._server()
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")
        server.stop()
        self.assertIsNone(send_ipc_command("PING", port=port, timeout=0.5))
        self.assertTrue(server.start())
        self.assertEqual(send_ipc_command("PING", port=port), "PONG")


if __name__ == "__main__":
    unittest.main()
