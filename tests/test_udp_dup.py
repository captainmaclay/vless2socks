"""udp_dup: duplication over two SOCKS5 UDP paths, dedup of replies, zero loss when one path dies, reconnect, check.

Everything is local: fake SOCKS5 servers (UDP ASSOCIATE relays) on 127.0.0.1 and a fake engarde-server (UDP echo
that, like engarde, answers every client address it has seen). Each test runs its own selector loop (udp_dup.run).
"""

from __future__ import annotations

import asyncio
import socket
import struct
import time

import pytest

from vless2socks import udp_dup as ud


# ── fakes ──────────────────────────────────────────────────────────────────────────────────────────────────────
class _DgramProto(asyncio.DatagramProtocol):
    def __init__(self, on_data):
        self.on_data = on_data

    def datagram_received(self, data, addr):
        self.on_data(data, addr)

    def error_received(self, exc):
        pass


async def _udp(on_data, host="127.0.0.1"):
    loop = asyncio.get_running_loop()
    sock = ud._udp_socket(socket.AF_INET, (host, 0))
    transport, _ = await loop.create_datagram_endpoint(lambda: _DgramProto(on_data), sock=sock)
    return transport, sock.getsockname()


def _parse_socks_udp(data: bytes):
    """-> (host, port, payload) of a client SOCKS5 UDP datagram."""
    atyp = data[3]
    if atyp == 1:
        host, off = socket.inet_ntoa(data[4:8]), 8
    elif atyp == 3:
        n = data[4]
        host, off = data[5:5 + n].decode(), 5 + n
    else:
        host, off = socket.inet_ntop(socket.AF_INET6, data[4:20]), 20
    port = struct.unpack("!H", data[off:off + 2])[0]
    return host, port, data[off + 2:]


class FakeSocks:
    """SOCKS5 with UDP ASSOCIATE. drop=True: the relay swallows every datagram (a path that went silent);
    refuse_udp=True: ASSOCIATE answered with REP=7; user/password: RFC 1929 auth required."""

    def __init__(self, user="", password=""):
        self.user, self.password = user, password
        self.server = None
        self.port = 0
        self.drop = False
        self.refuse_udp = False
        self.associations = 0
        self.relayed = 0
        self._sessions: list = []          # (writer, relay transport)

    async def start(self, port=0):
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", port)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def stop(self):
        """Listener down + every association killed (the node / chain died)."""
        server, self.server = self.server, None
        if server is not None:
            server.close()
        self.kill_sessions()
        if server is not None:
            await server.wait_closed()

    def kill_sessions(self):
        for writer, relay in self._sessions:
            relay.close()
            writer.close()
        self._sessions.clear()

    @property
    def url(self):
        return f"socks5://127.0.0.1:{self.port}"

    async def _handle(self, reader, writer):
        try:
            ver, n = await reader.readexactly(2)
            methods = await reader.readexactly(n)
            if self.user:
                if 2 not in methods:
                    writer.write(b"\x05\xff")
                    return
                writer.write(b"\x05\x02")
                await reader.readexactly(1)
                u = await reader.readexactly((await reader.readexactly(1))[0])
                p = await reader.readexactly((await reader.readexactly(1))[0])
                ok = (u.decode(), p.decode()) == (self.user, self.password)
                writer.write(b"\x01" + (b"\x00" if ok else b"\x01"))
                if not ok:
                    return
            else:
                writer.write(b"\x05\x00")
            ver, cmd, _rsv = await reader.readexactly(3)
            await ud._read_addr(reader)
            if cmd != 3 or self.refuse_udp:
                writer.write(b"\x05\x07\x00" + ud.socks_addr("0.0.0.0", 0))
                await writer.drain()
                return
            state = {"client": None}
            relay_box = {}

            def on_data(data, addr):
                relay = relay_box["t"]
                if self.drop:
                    return
                if state["client"] is None or addr == state["client"]:
                    state["client"] = addr
                    host, port, payload = _parse_socks_udp(data)
                    self.relayed += 1
                    relay.sendto(payload, (host, port))
                elif state["client"] is not None:
                    relay.sendto(ud.udp_header(addr[0], addr[1]) + data, state["client"])

            relay, relay_addr = await _udp(on_data)
            relay_box["t"] = relay
            self._sessions.append((writer, relay))
            self.associations += 1
            writer.write(b"\x05\x00\x00" + ud.socks_addr(*relay_addr))   # 127.0.0.1:<relay>
            await writer.drain()
            await reader.read()                    # the association lives while the TCP connection does
            relay.close()
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            pass
        finally:
            writer.close()


class FakeEngarde:
    """engarde-server stand-in: every datagram is recorded, its source becomes a client, and the reply b"R" + data
    goes to every client seen (engarde sends server->client traffic over all client links)."""

    def __init__(self):
        self.got: list = []
        self.clients: set = set()
        self.transport = None
        self.addr = None

    async def start(self):
        self.transport, self.addr = await _udp(self._on)
        return self

    def _on(self, data, addr):
        self.got.append((data, addr))
        self.clients.add(addr)
        for c in list(self.clients):
            self.transport.sendto(b"R" + data, c)

    def close(self):
        self.transport.close()


class FakeWG:
    """The local WireGuard: sends to udp_dup, collects what comes back."""

    def __init__(self):
        self.got: list = []
        self.transport = None

    async def start(self):
        self.transport, _ = await _udp(lambda d, a: self.got.append(d))
        return self

    def send(self, data, to):
        self.transport.sendto(data, to)

    def close(self):
        self.transport.close()


async def _until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.01)
    return bool(cond())


async def _stack(n_paths=2, **kw):
    socks = [await FakeSocks().start() for _ in range(n_paths)]
    eng = await FakeEngarde().start()
    specs = [ud.UpstreamSpec.parse(s.url, f"p{i + 1}") for i, s in enumerate(socks)]
    dup = ud.Duplicator(("127.0.0.1", 0), eng.addr, specs, **kw)
    await dup.start()
    assert await dup.wait_all_alive(5.0), dup.stats()
    wg = await FakeWG().start()
    return socks, eng, dup, wg


async def _teardown(socks, eng, dup, wg):
    await dup.close()
    wg.close()
    eng.close()
    for s in socks:
        await s.stop()
    await asyncio.sleep(0.05)                      # the fake servers' handlers see EOF and finish


def _payload(i: int) -> bytes:
    return b"\x04\x00\x00\x00" + struct.pack("!I", i) + b"x" * 40       # WG data-like, unique counter


# ── unit ───────────────────────────────────────────────────────────────────────────────────────────────────────
def test_parse_hostport_and_spec():
    assert ud.parse_hostport("1.2.3.4:5") == ("1.2.3.4", 5)
    assert ud.parse_hostport("[::1]:53") == ("::1", 53)
    assert ud.parse_hostport("vps.example", 59401) == ("vps.example", 59401)
    with pytest.raises(ValueError):
        ud.parse_hostport("host:0")
    s = ud.UpstreamSpec.parse("socks5://u:p%40@127.0.0.1:2000")
    assert (s.host, s.port, s.user, s.password) == ("127.0.0.1", 2000, "u", "p@")
    assert ud.UpstreamSpec.parse("127.0.0.1:1888").port == 1888
    with pytest.raises(ValueError):
        ud.UpstreamSpec.parse("http://127.0.0.1:1")


def test_udp_header_roundtrip():
    for host in ("1.2.3.4", "vps.example.com", "::1"):
        pkt = ud.udp_header(host, 59401) + b"data"
        assert ud.strip_udp_header(pkt) == b"data"
        h, p, payload = _parse_socks_udp(pkt)
        assert (h, p, payload) == (host if host != "::1" else "::1", 59401, b"data")
    assert ud.strip_udp_header(b"\x00\x00\x01\x01" + b"\x00" * 6) is None        # FRAG != 0
    assert ud.strip_udp_header(b"\x00\x00\x00\x09xx") is None                    # bad ATYP
    assert ud.strip_udp_header(b"\x00\x00\x00\x01\x01") is None                  # short


# ── duplication ────────────────────────────────────────────────────────────────────────────────────────────────
def test_every_packet_goes_over_both_paths_and_replies_are_deduplicated():
    async def scenario():
        socks, eng, dup, wg = await _stack()
        try:
            n = 60
            for i in range(n):
                wg.send(_payload(i), dup.local_addr)
                await asyncio.sleep(0.002)
            assert await _until(lambda: len(wg.got) >= n and len(eng.got) >= 2 * n)
            await asyncio.sleep(0.2)                       # late duplicates must still be dropped
            sent = {_payload(i) for i in range(n)}
            # engarde got every packet twice, from two different relays
            by_payload: dict = {}
            for data, addr in eng.got:
                by_payload.setdefault(data, set()).add(addr)
            assert set(by_payload) == sent
            assert all(len(addrs) == 2 for addrs in by_payload.values())
            # WireGuard got every reply exactly once
            assert sorted(wg.got) == sorted(b"R" + p for p in sent)
            st = dup.stats()
            assert st["from_wg"] == n and st["to_wg"] == n and st["unique_replies"] == n
            assert sum(p["dups"] for p in st["paths"]) > 0
            assert all(p["tx_pkts"] == n for p in st["paths"])
            assert socks[0].relayed == n and socks[1].relayed == n
        finally:
            await _teardown(socks, eng, dup, wg)
    ud.run(scenario())


def test_one_path_killed_mid_stream_loses_nothing():
    async def scenario():
        socks, eng, dup, wg = await _stack()
        try:
            n = 120
            for i in range(n):
                if i == 40:
                    await socks[0].stop()                 # path 1 dies hard (listener + association)
                wg.send(_payload(i), dup.local_addr)
                await asyncio.sleep(0.003)
            assert await _until(lambda: len(wg.got) >= n)
            await asyncio.sleep(0.1)
            assert sorted(wg.got) == sorted(b"R" + _payload(i) for i in range(n))
            assert not dup.paths[0].alive and dup.paths[1].alive
            assert dup.paths[0].stats.failures >= 1
        finally:
            await _teardown(socks, eng, dup, wg)
    ud.run(scenario())


def test_silent_path_loses_nothing_and_is_reconnected_when_stale():
    async def scenario():
        socks, eng, dup, wg = await _stack(stale_s=0.4)
        try:
            socks[0].drop = True                           # UDP black hole, TCP stays up
            n = 80
            for i in range(n):
                wg.send(_payload(i), dup.local_addr)
                await asyncio.sleep(0.01)
            assert await _until(lambda: len(wg.got) >= n)
            assert sorted(wg.got) == sorted(b"R" + _payload(i) for i in range(n))
            # silent for > stale_s with traffic -> reconnect (a new association)
            assert await _until(lambda: socks[0].associations >= 2, 5.0)
            assert "no reply" in dup.paths[0].stats.last_error or dup.paths[0].stats.connects >= 2
        finally:
            await _teardown(socks, eng, dup, wg)
    ud.run(scenario())


def test_path_reconnects_after_its_proxy_comes_back():
    async def scenario():
        socks, eng, dup, wg = await _stack()
        try:
            port = socks[0].port
            t0 = time.monotonic()
            await socks[0].stop()
            # the control connection's EOF takes the path down at once (asyncio.wait FIRST_COMPLETED, not the 1 s tick)
            assert await _until(lambda: not dup.paths[0].alive, 3.0)
            assert time.monotonic() - t0 < 0.5
            wg.send(_payload(1), dup.local_addr)           # still delivered through path 2
            assert await _until(lambda: len(wg.got) == 1)
            await socks[0].start(port)                     # the node is back on the same port
            assert await _until(lambda: dup.paths[0].alive, 6.0), dup.stats()
            assert dup.paths[0].stats.connects == 2
            eng.got.clear()
            wg.send(_payload(2), dup.local_addr)
            assert await _until(lambda: len(eng.got) >= 2)
            assert len({addr for _d, addr in eng.got}) == 2    # both paths carry again
            assert await _until(lambda: len(wg.got) == 2)
        finally:
            await _teardown(socks, eng, dup, wg)
    ud.run(scenario())


def test_no_path_up_counts_drops_and_auth_path_works():
    async def scenario():
        auth = await FakeSocks("user", "pw").start()
        bad = await FakeSocks("user", "pw").start()
        eng = await FakeEngarde().start()
        specs = [ud.UpstreamSpec.parse(f"socks5://user:pw@127.0.0.1:{auth.port}", "ok"),
                 ud.UpstreamSpec.parse(f"socks5://user:WRONG@127.0.0.1:{bad.port}", "bad")]
        dup = ud.Duplicator(("127.0.0.1", 0), eng.addr, specs)
        await dup.start()
        wg = await FakeWG().start()
        try:
            assert await dup.wait_any_alive(5.0)
            assert await _until(lambda: dup.paths[1].stats.failures >= 1)
            assert "auth" in dup.paths[1].stats.last_error and not dup.paths[1].alive
            wg.send(_payload(7), dup.local_addr)
            assert await _until(lambda: wg.got == [b"R" + _payload(7)])
        finally:
            await _teardown([auth, bad], eng, dup, wg)

        # nothing up: the packet is counted as dropped, not queued
        eng2 = await FakeEngarde().start()
        dead = ud.Duplicator(("127.0.0.1", 0), eng2.addr, [ud.UpstreamSpec.parse("127.0.0.1:1", "dead")],
                             connect_timeout=0.5)
        await dead.start()
        wg2 = await FakeWG().start()
        try:
            wg2.send(b"x", dead.local_addr)
            assert await _until(lambda: dead.dropped_no_path == 1)
            assert eng2.got == []
        finally:
            await _teardown([], eng2, dead, wg2)
    ud.run(scenario())


def test_wg_handshake_rtt_is_measured_per_path():
    async def scenario():
        socks, eng, dup, wg = await _stack()
        try:
            init = bytes([ud.WG_HANDSHAKE_INIT]) + b"\x00" * (ud.WG_INIT_LEN - 1)
            # a handshake response as it arrives from a relay (the fake engarde only echoes)
            wg.send(init, dup.local_addr)
            assert await _until(lambda: len(wg.got) >= 1)
            resp = bytes([ud.WG_HANDSHAKE_RESP]) + b"\x01" * (ud.WG_RESP_LEN - 1)
            dup._reply(dup.paths[1], resp)
            assert dup.paths[1].stats.rtt_ms is not None and dup.paths[1].stats.rtt_ms >= 0
            assert dup.stats()["paths"][1]["rtt_ms"] is not None
        finally:
            await _teardown(socks, eng, dup, wg)
    ud.run(scenario())


def test_dedup_ring_is_bounded():
    async def scenario():
        eng = await FakeEngarde().start()
        dup = ud.Duplicator(("127.0.0.1", 0), eng.addr, [ud.UpstreamSpec.parse("127.0.0.1:1")], dedup_size=4)
        path = dup.paths[0]
        for i in range(10):
            dup._reply(path, bytes([i]))
        assert len(dup._seen) == 4 and len(dup._ring) == 4
        dup._reply(path, bytes([9]))                       # recent: a duplicate
        assert path.stats.dups == 1
        dup._reply(path, bytes([0]))                       # forgotten: delivered again
        assert path.stats.first == 11
        eng.close()
    ud.run(scenario())


# ── check (DNS through each path) ─────────────────────────────────────────────────────────────────────────────
class FakeDNS:
    def __init__(self):
        self.transport = None
        self.addr = None

    async def start(self):
        self.transport, self.addr = await _udp(self._on)
        return self

    def _on(self, data, addr):
        qid = data[:2]
        question = data[12:]
        answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("93.184.215.14")
        self.transport.sendto(qid + b"\x81\x80" + struct.pack("!HHHH", 1, 1, 0, 0) + question + answer, addr)

    def close(self):
        self.transport.close()


def test_dns_query_parse_roundtrip():
    q = ud.dns_query("example.com", 0x1234)
    assert q[:2] == b"\x12\x34" and b"\x07example\x03com\x00" in q
    resp = b"\x12\x34\x81\x80" + struct.pack("!HHHH", 1, 1, 0, 0) + q[12:] + \
        b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton("1.2.3.4")
    assert ud._parse_dns_answers(resp) == ["1.2.3.4"]
    assert ud._parse_dns_answers(b"\x00" * 5) == []


def test_check_path_ok_and_fail():
    async def scenario():
        dns = await FakeDNS().start()
        good = await FakeSocks().start()
        refuse = await FakeSocks().start()
        refuse.refuse_udp = True
        silent = await FakeSocks().start()
        silent.drop = True
        try:
            ok = await ud.check_path(ud.UpstreamSpec.parse(good.url, "good"), dns.addr, timeout=2.0)
            assert ok["ok"] and ok["answers"] == ["93.184.215.14"] and ok["rtt_ms"] is not None, ok
            r = await ud.check_path(ud.UpstreamSpec.parse(refuse.url, "refuse"), dns.addr, timeout=2.0)
            assert not r["ok"] and "REP=7" in r["error"], r
            s = await ud.check_path(ud.UpstreamSpec.parse(silent.url, "silent"), dns.addr, timeout=0.6, tries=2)
            assert not s["ok"] and "no DNS reply" in s["error"], s
            d = await ud.check_path(ud.UpstreamSpec.parse("127.0.0.1:1", "dead"), dns.addr, timeout=1.0)
            assert not d["ok"] and d["error"], d
        finally:
            dns.close()
            for s in (good, refuse, silent):
                await s.stop()
    ud.run(scenario())


def test_check_cli(capsys):
    """`python -m vless2socks.udp_dup check` against local fakes: exit 0 when every path passes UDP, 1 otherwise.
    The fakes live in a thread of their own (main() runs its own loop)."""
    import threading
    box: dict = {}
    ready = threading.Event()
    stop = threading.Event()

    def serve():
        async def body():
            box["dns"] = await FakeDNS().start()
            box["good"] = await FakeSocks().start()
            box["bad"] = await FakeSocks().start()
            box["bad"].refuse_udp = True
            ready.set()
            while not stop.is_set():
                await asyncio.sleep(0.02)
            box["dns"].close()
            await box["good"].stop()
            await box["bad"].stop()
        ud.run(body())

    th = threading.Thread(target=serve, daemon=True)
    th.start()
    assert ready.wait(5)
    try:
        dns = f"127.0.0.1:{box['dns'].addr[1]}"
        rc = ud.main(["check", "--upstream", box["good"].url, "--dns", dns, "--timeout", "2", "--json"])
        out = capsys.readouterr().out
        assert rc == 0 and out.startswith("OK"), out
        rc = ud.main(["check", "--upstream", box["good"].url, "--upstream", box["bad"].url, "--dns", dns,
                      "--timeout", "2"])
        out = capsys.readouterr().out
        assert rc == 1 and "FAIL" in out and "OK" in out, out
    finally:
        stop.set()
        th.join(5)
