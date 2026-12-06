"""Unit tests for UdpBridgeMux, PrivateAWG multi-entry mux integration, and chains_watcher wiring."""

from __future__ import annotations

import json
import select
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vless2socks import chain_awg
from vless2socks.udp_bridge_mux import (
    DEFAULT_BAD_COOLDOWN_S,
    DEFAULT_BLACKHOLE_MIN_TX,
    DEFAULT_BLACKHOLE_TIMEOUT_S,
    UDP_SOCKET_BUF_BYTES,
    UdpBridgeMux,
    _configure_udp_socket,
    parse_socks5_udp_dest,
)


def _build_socks5_udp_pkt(ip: str, port: int, payload: bytes) -> bytes:
    return b"\x00\x00\x00\x01" + socket.inet_aton(ip) + struct.pack("!H", port) + payload


class _MockSocks5UdpServer:
    """In-memory mock SOCKS5 UDP ASSOCIATE echo server with controllable fault modes."""

    def __init__(self, tag: str) -> None:
        self.tag = tag
        self._lock = threading.Lock()
        self._mode = "ok"  # "ok" | "hard_down" | "blackhole"
        self._stop = threading.Event()
        self._srv: Optional[socket.socket] = None
        self._socks: set[socket.socket] = set()
        self.port = 0
        self.rx_payloads: list[bytes] = []
        self.assoc_count = 0

    def start(self) -> int:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(32)
        s.settimeout(0.1)
        self.port = s.getsockname()[1]
        self._srv = s
        threading.Thread(target=self._accept_loop, daemon=True).start()
        return self.port

    def set_mode(self, mode: str) -> None:
        srv_close = None
        reopen = False
        with self._lock:
            old = self._mode
            self._mode = mode
            if mode == "hard_down":
                srv_close = self._srv
                self._srv = None
            elif old == "hard_down":
                reopen = True
        if srv_close is not None:
            try:
                srv_close.close()
            except OSError:
                pass
        if mode == "hard_down":
            self._kill_active()
        if reopen:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.port))
            s.listen(32)
            s.settimeout(0.1)
            with self._lock:
                self._srv = s

    def _kill_active(self) -> None:
        with self._lock:
            socks = list(self._socks)
            self._socks.clear()
        for s in socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            srv = self._srv
            self._srv = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        self._kill_active()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            with self._lock:
                srv = self._srv
            if srv is None:
                time.sleep(0.03)
                continue
            try:
                cli, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                time.sleep(0.03)
                continue
            threading.Thread(target=self._handle, args=(cli,), daemon=True).start()

    def _handle(self, cli: socket.socket) -> None:
        with self._lock:
            self._socks.add(cli)
        udp = None
        try:
            cli.settimeout(2.0)
            hdr = cli.recv(16)
            if not hdr or hdr[0] != 5:
                return
            cli.sendall(b"\x05\x00")
            req = cli.recv(64)
            if len(req) < 4 or req[1] != 3:
                return
            with self._lock:
                self.assoc_count += 1
            udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            udp.bind(("127.0.0.1", 0))
            uport = udp.getsockname()[1]
            with self._lock:
                self._socks.add(udp)
            cli.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack("!H", uport))
            cli.settimeout(None)
            while not self._stop.is_set():
                with self._lock:
                    if self._mode == "hard_down":
                        return
                r, _, _ = select.select([cli, udp], [], [], 0.05)
                for s in r:
                    if s is cli:
                        if not cli.recv(64):
                            return
                    elif s is udp:
                        pkt, addr = udp.recvfrom(65535)
                        with self._lock:
                            mode = self._mode
                            self.rx_payloads.append(pkt[10:])
                        if mode == "ok":
                            # Echo back with server tag prefix in payload
                            reply = pkt[:10] + f"{self.tag}:".encode("ascii") + pkt[10:]
                            udp.sendto(reply, addr)
        except OSError:
            pass
        finally:
            for s in (cli, udp):
                if s is not None:
                    with self._lock:
                        self._socks.discard(s)
                    try:
                        s.close()
                    except OSError:
                        pass


def _open_client_udp_assoc(mux_port: int) -> tuple[socket.socket, socket.socket, tuple[str, int]]:
    tcp = socket.create_connection(("127.0.0.1", mux_port), timeout=2.0)
    tcp.settimeout(2.0)
    tcp.sendall(b"\x05\x01\x00")
    assert tcp.recv(2) == b"\x05\x00"
    tcp.sendall(b"\x05\x03\x00\x01\x00\x00\x00\x00\x00\x00")
    rep = tcp.recv(10)
    assert len(rep) == 10 and rep[1] == 0
    uport = struct.unpack("!H", rep[8:10])[0]
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    udp.settimeout(1.5)
    return tcp, udp, ("127.0.0.1", uport)


class UdpBridgeMuxTest(unittest.TestCase):
    def test_parse_socks5_udp_dest(self) -> None:
        pkt4 = _build_socks5_udp_pkt("185.183.33.11", 51820, b"hello")
        self.assertEqual(parse_socks5_udp_dest(pkt4), ("185.183.33.11", 51820))

        dom = b"Awg.Example.Com"
        pkt3 = b"\x00\x00\x00\x03" + bytes([len(dom)]) + dom + struct.pack("!H", 443) + b"x"
        self.assertEqual(parse_socks5_udp_dest(pkt3), ("awg.example.com", 443))

        # Fragmented packet rejected
        pkt_frag = b"\x00\x00\x01\x01" + socket.inet_aton("1.2.3.4") + struct.pack("!H", 53) + b"x"
        self.assertIsNone(parse_socks5_udp_dest(pkt_frag))

    def test_allowed_dests_fail_closed_15_7(self) -> None:
        s0 = _MockSocks5UdpServer("S0")
        s1 = _MockSocks5UdpServer("S1")
        s0.start()
        s1.start()
        mux = UdpBridgeMux([s0.port, s1.port], allowed_dests=[("185.183.33.11", 51820)])
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            # Disallowed destination must be silently dropped
            udp.sendto(_build_socks5_udp_pkt("1.1.1.1", 53, b"leak"), dst)
            time.sleep(0.15)
            self.assertEqual(s0.rx_payloads, [])
            self.assertEqual(mux.stats()["udp_blocked"], 1)

            # Allowed destination passes
            udp.sendto(_build_socks5_udp_pkt("185.183.33.11", 51820, b"wg1"), dst)
            resp, _ = udp.recvfrom(4096)
            self.assertEqual(resp[10:], b"S0:wg1")
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()
            s1.stop()

    def test_hard_failover_r0_to_r1_to_r2_without_dropping_client_assoc(self) -> None:
        s0, s1, s2 = _MockSocks5UdpServer("S0"), _MockSocks5UdpServer("S1"), _MockSocks5UdpServer("S2")
        for s in (s0, s1, s2):
            s.start()
        switches: list[tuple[int, int, str]] = []
        mux = UdpBridgeMux(
            [s0.port, s1.port, s2.port],
            allowed_dests=[("185.183.33.11", 51820)],
            bad_cooldown_s=5.0,
            failback_interval_s=30.0,
            on_switch=lambda a, b, r: switches.append((a, b, r)),
        )
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)

            # Baseline on S0
            udp.sendto(pkt(b"p1"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S0:p1")

            # Hard drop S0 -> mux transparently switches to S1 (same client tcp/udp!)
            s0.set_mode("hard_down")
            time.sleep(0.25)
            # Drain any replayed packet from S1 if already arrived, then send fresh p2
            udp.settimeout(0.15)
            try:
                while True:
                    udp.recvfrom(4096)
            except socket.timeout:
                pass
            udp.settimeout(1.5)
            udp.sendto(pkt(b"p2"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S1:p2")
            self.assertEqual(mux.active_port, s1.port)

            # Cascade hard drop S1 -> mux switches to S2
            s1.set_mode("hard_down")
            time.sleep(0.25)
            udp.settimeout(0.15)
            try:
                while True:
                    udp.recvfrom(4096)
            except socket.timeout:
                pass
            udp.settimeout(1.5)
            udp.sendto(pkt(b"p3"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S2:p3")
            self.assertEqual(mux.active_port, s2.port)
            self.assertGreaterEqual(len(switches), 2)
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            for s in (s0, s1, s2):
                s.stop()

    def test_silent_blackhole_failover_and_make_before_break_failback(self) -> None:
        s0, s1 = _MockSocks5UdpServer("S0"), _MockSocks5UdpServer("S1")
        s0.start()
        s1.start()
        probe_ok = {"allow": False}
        mux = UdpBridgeMux(
            [s0.port, s1.port],
            allowed_dests=[("185.183.33.11", 51820)],
            blackhole_timeout_s=0.45,
            blackhole_min_tx=3,
            bad_cooldown_s=0.6,
            failback_interval_s=0.5,
            failback_probe=lambda port, _t: port == s0.port and probe_ok["allow"],
        )
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)

            # Baseline on S0
            udp.sendto(pkt(b"init"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S0:init")

            # Idle gap > blackhole_timeout_s with 0 replies after a trailing packet must NOT falsely switch
            time.sleep(0.6)
            udp.sendto(pkt(b"after-idle"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S0:after-idle")
            self.assertEqual(mux.active_port, s0.port)

            # Inject silent blackhole on S0 -> send 3 packets over ~0.6s -> must fail over to S1
            s0.set_mode("blackhole")
            for i in range(4):
                udp.sendto(pkt(f"bh{i}".encode()), dst)
                time.sleep(0.2)
            # Mux should now be on S1 and replay/forward packets through S1
            deadline = time.monotonic() + 2.0
            got_s1 = False
            while time.monotonic() < deadline:
                udp.sendto(pkt(b"after-bh"), dst)
                try:
                    data = udp.recvfrom(4096)[0][10:]
                    if data.startswith(b"S1:"):
                        got_s1 = True
                        break
                except socket.timeout:
                    pass
            self.assertTrue(got_s1, f"expected failover to S1, stats={mux.stats()}")
            self.assertEqual(mux.active_port, s1.port)

            # Restore S0 and allow failback probe -> make-before-break return to S0
            s0.set_mode("ok")
            probe_ok["allow"] = True
            deadline = time.monotonic() + 3.0
            got_s0 = False
            while time.monotonic() < deadline:
                time.sleep(0.25)
                udp.sendto(pkt(b"fb"), dst)
                try:
                    data = udp.recvfrom(4096)[0][10:]
                    if data.startswith(b"S0:"):
                        got_s0 = True
                        break
                except socket.timeout:
                    pass
            self.assertTrue(got_s0, f"expected failback to S0, stats={mux.stats()}")
            self.assertEqual(mux.active_port, s0.port)
            self.assertGreaterEqual(mux.stats()["failbacks"], 1)
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()
            s1.stop()

    def test_private_awg_launch_with_via_ports_uses_mux_and_stops_cleanly(self) -> None:
        awg_url = (
            "amneziawg://AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=@185.183.33.11:51820"
            "?publickey=BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB=&address=10.2.0.2/32"
        )
        seen_cfg: dict = {}

        class _FakeProc:
            pid = 43210

            def poll(self):
                return None

            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

            def kill(self):
                pass

        with tempfile.TemporaryDirectory() as td:
            chain_dir = Path(td) / "chain-test"

            def _fake_popen(cmd, **_kw):
                cfg_path = Path(cmd[cmd.index("-f") + 1])
                seen_cfg.update(json.loads(cfg_path.read_text(encoding="utf-8")))
                return _FakeProc()

            pawg = chain_awg.PrivateAWG(
                chain_dir,
                "2-0",
                exe=Path("mihomo.exe"),
                popen=_fake_popen,
                port_open=lambda _p: True,
            )
            try:
                pawg.launch(awg_url, 2023, 55111, via_ports=[1106, 1121, 1122])
                self.assertIsNotNone(pawg.mux)
                self.assertTrue(pawg.mux.running())
                self.assertEqual(pawg.mux.upstreams, [1106, 1121, 1122])
                bridge = next(p for p in seen_cfg["proxies"] if p["name"] == "bridge-hop")
                self.assertEqual(bridge["port"], pawg.mux.listen_port)
                mux_ref = pawg.mux
            finally:
                pawg.stop()
            self.assertIsNone(pawg.mux)
            self.assertFalse(mux_ref.running())

    def test_udp_sockets_configured_4mb_nonblocking_and_cleaned_up(self) -> None:
        self.assertEqual(DEFAULT_BLACKHOLE_TIMEOUT_S, 6.0)
        self.assertGreaterEqual(DEFAULT_BLACKHOLE_MIN_TX, 6)
        self.assertEqual(DEFAULT_BAD_COOLDOWN_S, 30.0)
        self.assertEqual(UDP_SOCKET_BUF_BYTES, 4 * 1024 * 1024)

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("127.0.0.1", 0))
            _configure_udp_socket(s)
            self.assertEqual(s.gettimeout(), 0.0)
            self.assertGreaterEqual(s.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF), 256 * 1024)
            self.assertGreaterEqual(s.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF), 256 * 1024)
        finally:
            s.close()

        s0 = _MockSocks5UdpServer("S0")
        s0.start()
        mux = UdpBridgeMux([s0.port], allowed_dests=[("185.183.33.11", 51820)])
        mport = mux.start()
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            udp.sendto(_build_socks5_udp_pkt("185.183.33.11", 51820, b"chk"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S0:chk")
            udp.close()
            tcp.close()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and mux._active_socks:
                time.sleep(0.03)
            self.assertEqual(len(mux._active_socks), 0)
        finally:
            mux.stop()
            s0.stop()

    def test_survives_transient_udp_oserrors_without_closing_client_assoc(self) -> None:
        from unittest import mock as umock

        def _win_err(code: int, msg: str) -> OSError:
            e = OSError(code, msg)
            e.winerror = code
            return e

        real_socket_cls = socket.socket

        class _FaultyClientUdpSocket(real_socket_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.recv_errs: list[OSError] = []
                self.send_errs: list[OSError] = []

            def recvfrom(self, bufsize: int, *args):
                if self.recv_errs:
                    raise self.recv_errs.pop(0)
                return super().recvfrom(bufsize, *args)

            def sendto(self, data: bytes, *args):
                if self.send_errs:
                    raise self.send_errs.pop(0)
                return super().sendto(data, *args)

        faulty_holder: list[_FaultyClientUdpSocket] = []

        def _socket_factory(family=socket.AF_INET, sock_type=socket.SOCK_STREAM, *args, **kwargs):
            if (
                sock_type == socket.SOCK_DGRAM
                and not faulty_holder
                and threading.current_thread().name.startswith("udp-mux-cli-")
            ):
                sk = _FaultyClientUdpSocket(family, sock_type, *args, **kwargs)
                faulty_holder.append(sk)
                return sk
            return real_socket_cls(family, sock_type, *args, **kwargs)

        s0 = _MockSocks5UdpServer("S0")
        s0.start()
        mux = UdpBridgeMux([s0.port], allowed_dests=[("185.183.33.11", 51820)])
        mport = mux.start()
        tcp = udp = None
        try:
            with umock.patch("vless2socks.udp_bridge_mux.socket.socket", side_effect=_socket_factory):
                tcp, udp, dst = _open_client_udp_assoc(mport)
            self.assertEqual(len(faulty_holder), 1)
            faulty_cli = faulty_holder[0]

            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)
            udp.sendto(pkt(b"warm"), dst)
            self.assertEqual(udp.recvfrom(4096)[0][10:], b"S0:warm")

            # 1) Inject transient sendto errors (WSAECONNRESET 10054, WSAENOBUFS 10055) on udp_cli
            faulty_cli.send_errs.extend([
                _win_err(10054, "WSAECONNRESET"),
                _win_err(10055, "WSAENOBUFS"),
            ])
            udp.settimeout(0.15)
            for d in range(2):
                udp.sendto(pkt(f"drop-{d}".encode()), dst)
                with self.assertRaises(socket.timeout):
                    udp.recvfrom(4096)
            self.assertEqual(len(faulty_cli.send_errs), 0)

            # 2) Inject transient recvfrom errors (10054, 10055, 10040, 10035) on udp_cli; packets stay queued in OS!
            udp.settimeout(2.0)
            faulty_cli.recv_errs.extend([
                _win_err(10054, "WSAECONNRESET"),
                _win_err(10055, "WSAENOBUFS"),
                _win_err(10040, "WSAEMSGSIZE"),
                BlockingIOError(10035, "WSAEWOULDBLOCK"),
            ])
            for k in range(5):
                udp.sendto(pkt(f"keep-{k}".encode()), dst)
                resp, _ = udp.recvfrom(4096)
                self.assertEqual(resp[10:], f"S0:keep-{k}".encode())
            self.assertEqual(len(faulty_cli.recv_errs), 0)

            # Client TCP control socket must STILL be open (no EOF)!
            tcp.settimeout(0.1)
            with self.assertRaises(socket.timeout):
                data = tcp.recv(16)
                self.assertNotEqual(data, b"")
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()

    def test_batch_drains_burst_without_packet_loss(self) -> None:
        s0 = _MockSocks5UdpServer("S0")
        s0.start()
        mux = UdpBridgeMux([s0.port], allowed_dests=[("185.183.33.11", 51820)])
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
            burst_n = 120
            for i in range(burst_n):
                udp.sendto(_build_socks5_udp_pkt("185.183.33.11", 51820, f"b{i:03d}".encode() + b"x" * 900), dst)
            received = set()
            deadline = time.monotonic() + 3.0
            udp.settimeout(0.5)
            while len(received) < burst_n and time.monotonic() < deadline:
                data, _ = udp.recvfrom(4096)
                received.add(data[10:17])
            self.assertEqual(len(received), burst_n)
            st = mux.stats()
            self.assertEqual(st["udp_tx"], burst_n)
            self.assertEqual(st["udp_rx"], burst_n)
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()

    def test_exponential_failback_cooldown_stops_ping_pong(self) -> None:
        s0, s1 = _MockSocks5UdpServer("S0"), _MockSocks5UdpServer("S1")
        s0.start()
        s1.start()
        # Simulate chain-38 failure mode: S0 passes TCP /generate_204 probe, but blackholes UDP!
        s0.set_mode("blackhole")
        mux = UdpBridgeMux(
            [s0.port, s1.port],
            allowed_dests=[("185.183.33.11", 51820)],
            blackhole_timeout_s=0.3,
            blackhole_min_tx=2,
            bad_cooldown_s=0.2,
            max_bad_cooldown_s=4.0,
            failback_interval_s=0.5,
            failback_probe=lambda port, _t: port == s0.port,
        )
        mport = mux.start()
        tcp = udp = None
        try:
            tcp, udp, dst = _open_client_udp_assoc(mport)
            pkt = lambda body: _build_socks5_udp_pkt("185.183.33.11", 51820, body)

            # Drive traffic until 2 post-failback blackhole strikes accumulate (capped at 5s wall-clock):
            # initial S0->S1 (cooldown 0.2s), failback #1 S1->S0 -> blackhole (strike 1 -> cooldown 0.5s),
            # failback #2 S1->S0 -> blackhole (strike 2 -> cooldown 0.2 * 2.5**2 = 1.25s!)
            deadline = time.monotonic() + 5.0
            udp.settimeout(0.05)
            i = 0
            while time.monotonic() < deadline and mux.stats()["failback_strikes"].get(0, 0) < 2:
                udp.sendto(pkt(f"p{i}".encode()), dst)
                i += 1
                try:
                    while True:
                        udp.recvfrom(4096)
                except (socket.timeout, BlockingIOError):
                    pass
                time.sleep(0.04)

            st = mux.stats()
            self.assertGreaterEqual(st["failback_strikes"].get(0, 0), 2, f"stats={st}")
            with mux._lock:
                rem_cooldown = mux._bad_until.get(0, 0.0) - time.monotonic()
            # Strike >= 2 gives cooldown >= 0.2 * (2.5**2) = 1.25s (far above flat 0.2s!)
            self.assertGreater(rem_cooldown, 0.6, f"expected exponential cooldown, got {rem_cooldown:.3f}s, stats={st}")
        finally:
            for x in (udp, tcp):
                if x:
                    x.close()
            mux.stop()
            s0.stop()
            s1.stop()


if __name__ == "__main__":
    unittest.main()
