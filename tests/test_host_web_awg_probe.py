"""Unit tests for Tier-1 AmneziaWG/WG Noise_IKpsk2 UDP handshake probe, Tier-2 HTTP+TLS+UDP
SOCKS5 tunnel probes, server_health AWG handling, auto_rotation AWG deduplication, and doctor.py.

100% loopback (127.0.0.1) mocks — zero external network, zero live processes, zero sleeps.
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import os
import shutil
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

import tests  # noqa: F401, E402  (isolated settings)
import auto_rotation as ar  # noqa: E402
import server_health as sh  # noqa: E402
from vless2socks import awg_probe, doctor, tunnel_probe  # noqa: E402
from vless2socks.config import AppConfig  # noqa: E402
from vless2socks.url import AmneziaWGServer, WireGuardServer  # noqa: E402

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa, x25519  # noqa: E402
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402


# ── Helpers: keys & Noise_IKpsk2 loopback mock responder ──────────────────

def _gen_wg_keypair() -> tuple[bytes, str, bytes, str]:
    priv = x25519.X25519PrivateKey.generate()
    priv_b = priv.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    pub_b = priv.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    return priv_b, base64.b64encode(priv_b).decode("ascii"), pub_b, base64.b64encode(pub_b).decode("ascii")


def _b2s(data: bytes) -> bytes:
    return hashlib.blake2s(data, digest_size=32).digest()


def _mac(key: bytes, data: bytes) -> bytes:
    return hashlib.blake2s(data, key=key, digest_size=16).digest()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.blake2s).digest()


def _kdf1(key: bytes, data: bytes) -> bytes:
    return _hmac(_hmac(key, data), b"\x01")


def _kdf2(key: bytes, data: bytes) -> tuple[bytes, bytes]:
    t0 = _hmac(key, data)
    t1 = _hmac(t0, b"\x01")
    t2 = _hmac(t0, t1 + b"\x02")
    return t1, t2


def _kdf3(key: bytes, data: bytes) -> tuple[bytes, bytes, bytes]:
    t0 = _hmac(key, data)
    t1 = _hmac(t0, b"\x01")
    t2 = _hmac(t0, t1 + b"\x02")
    t3 = _hmac(t0, t2 + b"\x03")
    return t1, t2, t3


class MockNoiseResponder:
    """Loopback UDP WireGuard / AmneziaWG Noise_IKpsk2 responder for tests."""

    def __init__(
        self,
        server_priv: bytes,
        *,
        psk: bytes = b"",
        s1: int = 0,
        s2: int = 0,
        s3: int = 0,
        h1_range: tuple[int, int] = (1, 1),
        h2_val: int = 2,
        h3_val: int = 3,
        mode: str = "ok",  # "ok" | "bad_aead" | "cookie" | "silent"
    ):
        self.server_priv = server_priv
        self.s_r = x25519.X25519PrivateKey.from_private_bytes(server_priv)
        self.s_r_pub = self.s_r.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.psk = psk if len(psk) == 32 else (b"\x00" * 32)
        self.s1, self.s2, self.s3 = s1, s2, s3
        self.h1_range, self.h2_val, self.h3_val = h1_range, h2_val, h3_val
        self.mode = mode
        self.received: list[bytes] = []
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.05)
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "MockNoiseResponder":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self.sock.close()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, peer = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                return
            self.received.append(data)
            if self.mode == "silent":
                continue
            if len(data) != 148 + self.s1:
                continue
            core = data[self.s1:]
            msg_type, sender_idx = struct.unpack_from("<II", core, 0)
            if not (self.h1_range[0] <= msg_type <= self.h1_range[1]):
                continue
            # Verify MAC1
            mac1_key = _b2s(awg_probe.LABEL_MAC1 + self.s_r_pub)
            if _mac(mac1_key, core[:116]) != core[116:132]:
                continue
            if self.mode == "cookie":
                cookie_body = struct.pack("<II", self.h3_val, sender_idx) + os.urandom(56)
                self.sock.sendto(os.urandom(self.s3) + cookie_body, peer)
                continue

            # Parse Noise_IKpsk2 Type-1
            e_i_bytes = core[8:40]
            enc_static = core[40:88]
            enc_ts = core[88:116]
            try:
                e_i_pub = x25519.X25519PublicKey.from_public_bytes(e_i_bytes)
                c = _b2s(awg_probe.CONSTRUCTION)
                h = _b2s(c + awg_probe.IDENTIFIER)
                h = _b2s(h + self.s_r_pub)
                c = _kdf1(c, e_i_bytes)
                h = _b2s(h + e_i_bytes)
                c, k = _kdf2(c, self.s_r.exchange(e_i_pub))
                s_i_bytes = ChaCha20Poly1305(k).decrypt(b"\x00" * 12, enc_static, h)
                h = _b2s(h + enc_static)
                s_i_pub = x25519.X25519PublicKey.from_public_bytes(s_i_bytes)
                c, k = _kdf2(c, self.s_r.exchange(s_i_pub))
                _ts = ChaCha20Poly1305(k).decrypt(b"\x00" * 12, enc_ts, h)
                h = _b2s(h + enc_ts)

                # Build Type-2
                e_r = x25519.X25519PrivateKey.generate()
                e_r_bytes = e_r.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
                c = _kdf1(c, e_r_bytes)
                h = _b2s(h + e_r_bytes)
                c = _kdf1(c, e_r.exchange(e_i_pub))
                c = _kdf1(c, e_r.exchange(s_i_pub))
                psk_use = (b"\x99" * 32) if self.mode == "bad_aead" else self.psk
                c, tau, k = _kdf3(c, psk_use)
                h = _b2s(h + tau)
                enc_empty = ChaCha20Poly1305(k).encrypt(b"\x00" * 12, b"", h)
                resp_body = struct.pack("<III", self.h2_val, 0x12345678, sender_idx) + e_r_bytes + enc_empty
                mac1_r = _mac(_b2s(awg_probe.LABEL_MAC1 + s_i_bytes), resp_body)
                resp_pkt = os.urandom(self.s2) + resp_body + mac1_r + (b"\x00" * 16)
                self.sock.sendto(resp_pkt, peer)
            except Exception:
                continue


# ── Helpers: local self-signed TLS cert, Mock DNS, Mock SOCKS5 server ─────

def _make_self_signed_tls_contexts(hostname: str = "tls-test.local") -> tuple[ssl.SSLContext, ssl.SSLContext, Path]:
    tmp = Path(tempfile.mkdtemp(prefix="awg_tls_test_"))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hostname)])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(hostname)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp / "cert.pem"
    key_path = tmp / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(str(cert_path), str(key_path))
    cli_ctx = ssl.create_default_context(cafile=str(cert_path))
    return srv_ctx, cli_ctx, tmp


class MockDnsUdpServer:
    """Loopback UDP DNS server that replies with a valid A-record response matching TXID."""

    def __init__(self, *, silent: bool = False):
        self.silent = silent
        self.queries: list[bytes] = []
        self._stop = threading.Event()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.05)
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "MockDnsUdpServer":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self.sock.close()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, peer = self.sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return
            self.queries.append(data)
            if self.silent or len(data) < 12:
                continue
            txid = data[:2]
            # Standard response header: QR=1, RD=1, RA=1, QDCOUNT=1, ANCOUNT=1
            header = txid + struct.pack(">HHHHH", 0x8180, 1, 1, 0, 0)
            question = data[12:]
            answer = struct.pack(">HHHIH", 0xC00C, 1, 1, 60, 4) + socket.inet_aton("1.2.3.4")
            self.sock.sendto(header + question + answer, peer)


class MockSocks5Server:
    """Loopback SOCKS5 server supporting CONNECT (HTTP/TLS) and UDP ASSOCIATE (RFC 1928)."""

    def __init__(
        self,
        *,
        http_ok: bool = True,
        tls_ctx: ssl.SSLContext | None = None,
        tls_fail: bool = False,
        udp_allow: bool = True,
        udp_drop: bool = False,
    ):
        self.http_ok = http_ok
        self.tls_ctx = tls_ctx
        self.tls_fail = tls_fail
        self.udp_allow = udp_allow
        self.udp_drop = udp_drop
        self._stop = threading.Event()
        self._tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._tcp.bind(("127.0.0.1", 0))
        self._tcp.listen(32)
        self._tcp.settimeout(0.05)
        self.port = self._tcp.getsockname()[1]
        self._threads: list[threading.Thread] = []
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "MockSocks5Server":
        self._accept_thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        self._accept_thread.join(timeout=2.0)
        try:
            self._tcp.close()
        except OSError:
            pass
        for t in self._threads:
            t.join(timeout=1.0)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _addr = self._tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            t = threading.Thread(target=self._handle_client, args=(conn,), daemon=True)
            self._threads.append(t)
            t.start()

    @staticmethod
    def _recv_exact(conn: socket.socket, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError()
            buf += chunk
        return buf

    def _handle_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(2.0)
            hdr = self._recv_exact(conn, 2)
            if hdr[0] != 5:
                return
            _methods = self._recv_exact(conn, hdr[1])
            conn.sendall(b"\x05\x00")

            req = self._recv_exact(conn, 4)
            cmd, atyp = req[1], req[3]
            if atyp == 1:
                dst_host = socket.inet_ntoa(self._recv_exact(conn, 4))
            elif atyp == 3:
                ln = self._recv_exact(conn, 1)[0]
                dst_host = self._recv_exact(conn, ln).decode("latin-1")
            elif atyp == 4:
                dst_host = socket.inet_ntop(socket.AF_INET6, self._recv_exact(conn, 16))
            else:
                return
            dst_port = struct.unpack(">H", self._recv_exact(conn, 2))[0]

            if cmd == 0x03:  # UDP ASSOCIATE
                if not self.udp_allow:
                    conn.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
                self._serve_udp_associate(conn)
                return

            if cmd != 0x01:
                conn.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return

            # CONNECT accepted
            conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack(">H", self.port))

            if dst_port == 443:
                if self.tls_fail or self.tls_ctx is None:
                    # Simulate half-dead tunnel: close/reset TLS immediately
                    conn.close()
                    return
                with self.tls_ctx.wrap_socket(conn, server_side=True) as tls_s:
                    tls_s.settimeout(0.5)
                    try:
                        tls_s.recv(16)
                    except OSError:
                        pass
                return

            # Plain HTTP deep probe target
            req_bytes = conn.recv(4096)
            if not self.http_ok:
                conn.sendall(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
                return
            if b"/generate_204" in req_bytes:
                conn.sendall(b"HTTP/1.1 204 No Content\r\nContent-Length: 0\r\n\r\n")
            elif b"/connecttest.txt" in req_bytes:
                body = b"Microsoft Connect Test"
                conn.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii") + body
                )
            elif b"/hotspot-detect.html" in req_bytes:
                body = b"<HTML><BODY>Success</BODY></HTML>"
                conn.sendall(
                    f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode("ascii") + body
                )
            else:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nOK")
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def _serve_udp_associate(self, tcp_conn: socket.socket) -> None:
        relay = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        upstream = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            relay.bind(("127.0.0.1", 0))
            relay_port = relay.getsockname()[1]
            relay.settimeout(0.05)
            upstream.settimeout(0.05)
            tcp_conn.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack(">H", relay_port))
            tcp_conn.setblocking(False)
            client_addr = None
            while not self._stop.is_set():
                # Check if TCP control channel closed
                try:
                    if tcp_conn.recv(1) == b"":
                        break
                except BlockingIOError:
                    pass
                except OSError:
                    break
                # Client -> Upstream
                try:
                    data, addr = relay.recvfrom(65535)
                    client_addr = addr
                    if not self.udp_drop:
                        unpacked = tunnel_probe.unpack_socks5_udp(data)
                        if unpacked is not None:
                            dh, dp, payload = unpacked
                            upstream.sendto(payload, (dh, dp))
                except socket.timeout:
                    pass
                # Upstream -> Client
                if client_addr is not None:
                    try:
                        resp, src = upstream.recvfrom(65535)
                        relay.sendto(tunnel_probe.pack_socks5_udp(src[0], src[1], resp), client_addr)
                    except socket.timeout:
                        pass
        finally:
            relay.close()
            upstream.close()


# ── Test Suites ───────────────────────────────────────────────────────────

class TestAwgHandshakeProbe(unittest.TestCase):
    def setUp(self):
        self.cli_priv, self.cli_priv_b64, self.cli_pub, self.cli_pub_b64 = _gen_wg_keypair()
        self.srv_priv, self.srv_priv_b64, self.srv_pub, self.srv_pub_b64 = _gen_wg_keypair()
        self.psk = os.urandom(32)
        self.psk_b64 = base64.b64encode(self.psk).decode("ascii")

    def _wg_server(self, port: int, *, psk: str = "", awg: dict | None = None):
        if awg is not None:
            return AmneziaWGServer(
                address="127.0.0.1",
                port=port,
                secret_key=self.cli_priv_b64,
                peer_public_key=self.srv_pub_b64,
                preshared_key=psk,
                awg=awg,
            )
        return WireGuardServer(
            address="127.0.0.1",
            port=port,
            secret_key=self.cli_priv_b64,
            peer_public_key=self.srv_pub_b64,
            preshared_key=psk,
        )

    def test_valid_wireguard_handshake_with_and_without_psk(self):
        for use_psk in (False, True):
            resp = MockNoiseResponder(self.srv_priv, psk=self.psk if use_psk else b"").start()
            try:
                srv = self._wg_server(resp.port, psk=self.psk_b64 if use_psk else "")
                self.assertTrue(awg_probe.can_probe_handshake(srv))
                res = awg_probe.probe_awg_handshake(srv, timeout=1.5, bypass_tun=False)
                self.assertTrue(res["ok"], res)
                self.assertIsInstance(res["ms"], int)
                self.assertGreaterEqual(res["ms"], 1)
                self.assertEqual(res["source"], "awg_hs")
                self.assertEqual(res["detail"], "ok")
                self.assertEqual(res["error"], "")
            finally:
                resp.stop()

    def test_wrong_key_or_psk_fails_aead(self):
        resp = MockNoiseResponder(self.srv_priv, psk=self.psk, mode="bad_aead").start()
        try:
            srv = self._wg_server(resp.port, psk=self.psk_b64)
            res = awg_probe.probe_awg_handshake(srv, timeout=1.5, bypass_tun=False)
            self.assertFalse(res["ok"])
            self.assertIsNone(res["ms"])
            self.assertEqual(res["error"], "bad_key_or_psk")
        finally:
            resp.stop()

    def test_cookie_reply_counts_as_alive(self):
        resp = MockNoiseResponder(self.srv_priv, s3=12, h3_val=5555, mode="cookie").start()
        try:
            srv = self._wg_server(resp.port, awg={"S3": "12", "H3": "5000-6000"})
            res = awg_probe.probe_awg_handshake(srv, timeout=1.5, bypass_tun=False)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["detail"], "cookie_reply")
            self.assertEqual(res["error"], "")
            self.assertIsInstance(res["ms"], int)
        finally:
            resp.stop()

    def test_timeout_on_silent_server(self):
        resp = MockNoiseResponder(self.srv_priv, mode="silent").start()
        try:
            srv = self._wg_server(resp.port)
            res = awg_probe.probe_awg_handshake(srv, timeout=0.15, bypass_tun=False)
            self.assertFalse(res["ok"])
            self.assertIsNone(res["ms"])
            self.assertEqual(res["error"], "timeout")
        finally:
            resp.stop()

    def test_awg_1_5_and_2_0_wire_format_cps_junk_padding_and_h_ranges(self):
        awg_params = {
            "I1": "<b 0xdeadbeef><r 4><rc 3><rd 2><t><c>",
            "I2": "<b 0xcafe>",
            "Jc": "3",
            "Jmin": "10",
            "Jmax": "14",
            "S1": "18",
            "S2": "24",
            "H1": "1000-2000",
            "H2": "3000-4000",
        }
        resp = MockNoiseResponder(
            self.srv_priv,
            s1=18,
            s2=24,
            h1_range=(1000, 2000),
            h2_val=3456,
        ).start()
        try:
            srv = self._wg_server(resp.port, awg=awg_params)
            res = awg_probe.probe_awg_handshake(srv, timeout=1.5, bypass_tun=False)
            self.assertTrue(res["ok"], res)
            # Expect: I1 + I2 + 3 junk + 1 Type-1 initiation = 6 packets total
            self.assertEqual(len(resp.received), 6)
            # Verify I1 starts with 0xdeadbeef and has exact length 4 + 4 + 3 + 2 + 4 + 4 = 21
            self.assertTrue(resp.received[0].startswith(b"\xde\xad\xbe\xef"))
            self.assertEqual(len(resp.received[0]), 21)
            # Verify I2 == 0xcafe
            self.assertEqual(resp.received[1], b"\xca\xfe")
            # Verify 3 junk packets in [10, 14]
            for junk in resp.received[2:5]:
                self.assertTrue(10 <= len(junk) <= 14, len(junk))
            # Verify Type-1 packet length == 148 + S1 and H1 in [1000, 2000]
            init_pkt = resp.received[5]
            self.assertEqual(len(init_pkt), 148 + 18)
            h1_seen = struct.unpack_from("<I", init_pkt, 18)[0]
            self.assertTrue(1000 <= h1_seen <= 2000, h1_seen)
        finally:
            resp.stop()

    def test_awg3_hpk_graceful_skip(self):
        srv = self._wg_server(51820, awg={"HeaderProtectionKey": self.srv_pub_b64, "Jc": "2"})
        self.assertFalse(awg_probe.can_probe_handshake(srv))
        res = awg_probe.probe_awg_handshake(srv, timeout=0.5)
        self.assertIsNone(res["ok"])
        self.assertIsNone(res["ms"])
        self.assertEqual(res["detail"], "awg3_hpk_unsupported")
        self.assertEqual(res["error"], "awg3_hpk_unsupported")

    def test_cryptography_unavailable_graceful(self):
        srv = self._wg_server(51820)
        with mock.patch.object(awg_probe, "_load_crypto", return_value=None):
            res = awg_probe.probe_awg_handshake(srv, timeout=0.5)
        self.assertFalse(res["ok"])
        self.assertIsNone(res["ms"])
        self.assertEqual(res["error"], "cryptography_unavailable")

    def test_awg_handshake_via_socks5_udp_associate(self):
        resp = MockNoiseResponder(self.srv_priv, s1=8, s2=8, h1_range=(700, 700), h2_val=800).start()
        socks = MockSocks5Server(udp_allow=True).start()
        try:
            srv = self._wg_server(resp.port, awg={"S1": "8", "S2": "8", "H1": "700", "H2": "800"})
            res = awg_probe.probe_awg_handshake(srv, timeout=1.5, via_socks_port=socks.port)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["detail"], "ok")
        finally:
            socks.stop()
            resp.stop()

    def test_resolve_udp_endpoint_respects_timeout(self):
        gate = threading.Event()

        def slow_getaddrinfo(*_args, **_kw):
            gate.wait(5.0)
            return []

        started = time.monotonic()
        with mock.patch.object(awg_probe.socket, "getaddrinfo", side_effect=slow_getaddrinfo):
            res = awg_probe._resolve_udp_endpoint("slow-dns.invalid", 51820, timeout=0.1)
        elapsed = time.monotonic() - started
        gate.set()
        self.assertIsNone(res)
        self.assertLess(elapsed, 1.0)


class TestTunnelProbes(unittest.TestCase):
    def setUp(self):
        self.srv_ctx, self.cli_ctx, self.tls_tmp = _make_self_signed_tls_contexts("tls-test.local")

    def tearDown(self):
        shutil.rmtree(self.tls_tmp, ignore_errors=True)

    def test_probe_socks5_udp_success_and_failure(self):
        dns = MockDnsUdpServer().start()
        socks = MockSocks5Server(udp_allow=True).start()
        try:
            ok, ms, msg = tunnel_probe.probe_socks5_udp(
                "127.0.0.1", socks.port, dns_server="127.0.0.1", dns_port=dns.port, timeout=1.5
            )
            self.assertTrue(ok, msg)
            self.assertIsInstance(ms, int)
            self.assertGreaterEqual(ms, 1)
            self.assertIn("UDP DNS OK", msg)
            self.assertEqual(len(dns.queries), 1)
        finally:
            socks.stop()
            dns.stop()

        socks_no_udp = MockSocks5Server(udp_allow=False).start()
        try:
            ok, ms, msg = tunnel_probe.probe_socks5_udp(
                "127.0.0.1", socks_no_udp.port, dns_server="127.0.0.1", dns_port=53, timeout=1.0
            )
            self.assertFalse(ok)
            self.assertIsNone(ms)
            self.assertIn("rejected", msg)
        finally:
            socks_no_udp.stop()

    def test_probe_awg_tunnel_rejects_half_dead_http_ok_tls_fail(self):
        socks = MockSocks5Server(http_ok=True, tls_ctx=self.srv_ctx, tls_fail=True).start()
        try:
            res = tunnel_probe.probe_awg_tunnel(
                socks.port,
                timeout=2.0,
                check_udp=False,
                tls_targets=(("tls-test.local", 443),),
                ssl_context=self.cli_ctx,
            )
            self.assertFalse(res["ok"])
            self.assertTrue(res["tcp_http_ok"])
            self.assertFalse(res["tls_ok"])
            self.assertEqual(res["stage"], "tls")
            self.assertIsNone(res["ms"])
        finally:
            socks.stop()

    def test_probe_awg_tunnel_passes_when_http_and_tls_ok_and_reports_udp(self):
        dns = MockDnsUdpServer().start()
        socks = MockSocks5Server(http_ok=True, tls_ctx=self.srv_ctx, tls_fail=False, udp_allow=True).start()
        try:
            res = tunnel_probe.probe_awg_tunnel(
                socks.port,
                timeout=2.5,
                check_udp=True,
                tls_targets=(("tls-test.local", 443),),
                ssl_context=self.cli_ctx,
                dns_server="127.0.0.1",
                dns_port=dns.port,
            )
            self.assertTrue(res["ok"], res)
            self.assertTrue(res["tcp_http_ok"])
            self.assertTrue(res["tls_ok"])
            self.assertTrue(res["udp_ok"])
            self.assertEqual(res["stage"], "ok")
            self.assertIsInstance(res["ms"], int)
        finally:
            socks.stop()
            dns.stop()

    def test_probe_awg_tunnel_udp_drop_still_reports_tcp_tls_ok_with_udp_false(self):
        socks = MockSocks5Server(http_ok=True, tls_ctx=self.srv_ctx, udp_allow=False).start()
        try:
            res = tunnel_probe.probe_awg_tunnel(
                socks.port,
                timeout=2.0,
                check_udp=True,
                tls_targets=(("tls-test.local", 443),),
                ssl_context=self.cli_ctx,
                dns_server="127.0.0.1",
                dns_port=5353,
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["udp_ok"])
            self.assertIn("UDP", res["error"])
        finally:
            socks.stop()

    def test_probe_socks5_tunnel_require_tls_flag(self):
        socks = MockSocks5Server(http_ok=True, tls_ctx=self.srv_ctx, tls_fail=True).start()
        try:
            # Backwards compatible: require_tls=False passes on HTTP quorum
            ok_plain, _msg = tunnel_probe.probe_socks5_tunnel("127.0.0.1", socks.port, timeout=2.0, deep=True)
            self.assertTrue(ok_plain)
            # With require_tls=True, fails on TLS!
            with mock.patch.object(
                tunnel_probe, "probe_socks5_tls", return_value=(False, None, "TLS timeout")
            ):
                ok_tls, msg_tls = tunnel_probe.probe_socks5_tunnel(
                    "127.0.0.1", socks.port, timeout=2.0, deep=True, require_tls=True
                )
            self.assertFalse(ok_tls)
            self.assertIn("TLS", msg_tls)
        finally:
            socks.stop()


class _FakeInst:
    def __init__(
        self,
        url: str,
        *,
        running: bool = False,
        listen: str = "127.0.0.1:1080",
        healthy: bool = True,
        transitioning: bool = False,
        reserved: bool = False,
        sid: str = "",
    ):
        self.cfg = {"url": url, "listen": listen, "sid": sid or f"Proxy-{id(self)}"}
        self.running = running
        self.healthy = healthy
        self.is_transitioning = transitioning
        self._reserved = reserved

    def get_listen(self):
        h, _, p = self.cfg["listen"].rpartition(":")
        return h, int(p)

    def is_telegram_proxy(self):
        return False

    def is_reserved(self):
        return self._reserved


class TestServerHealthAwg(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="srv_health_awg_"))
        self.store = sh.HealthStore(self.tmp / "server_health.json", debounce_s=60)
        self.checker = sh.AsyncChecker(store=self.store, max_workers=2)
        self.cli_priv, self.cli_priv_b64, _, _ = _gen_wg_keypair()
        self.srv_priv, _, _, self.srv_pub_b64 = _gen_wg_keypair()

    def tearDown(self):
        self.checker.stop(wait=True)
        if self.store._timer is not None:
            self.store._timer.cancel()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _awg_url(self, port: int) -> str:
        return AmneziaWGServer(
            address="127.0.0.1",
            port=port,
            secret_key=self.cli_priv_b64,
            peer_public_key=self.srv_pub_b64,
            awg={"Jc": "2", "Jmin": "4", "Jmax": "8"},
        ).to_url()

    def test_src_awg_is_trusted_ping_source(self):
        self.assertEqual(sh.SRC_AWG, "awg_hs")
        self.assertIn(sh.SRC_AWG, sh.TRUSTED_PING_SOURCES)
        self.store.record("awg://1.2.3.4:51820", True, 55.0, source=sh.SRC_AWG)
        st = self.store.stats("awg://1.2.3.4:51820")
        self.assertEqual(st["avg_ping_ms"], 55.0)
        self.assertEqual(st["ping_source"], "awg_hs")

    def test_check_pool_probes_stopped_awg_and_skips_when_running_same_key(self):
        resp = MockNoiseResponder(self.srv_priv).start()
        done = threading.Event()
        results = []
        try:
            url = self._awg_url(resp.port)
            spec = sh.probe_spec(url)
            self.assertIsNotNone(spec)
            self.assertEqual(spec[0], sh.SRC_AWG)

            stopped = _FakeInst(url, running=False)
            queued = sh.check_pool(
                [stopped],
                on_result=lambda *r: (results.append(r), done.set()),
                checker=self.checker,
                timeout=1.5,
            )
            self.assertEqual(queued, [stopped])
            self.assertTrue(done.wait(timeout=3.0))
            self.assertTrue(results[0][1])
            key = sh.server_key(stopped)
            st = self.store.stats(key)
            self.assertEqual(st["samples"], 1)
            self.assertEqual(st["ping_source"], sh.SRC_AWG)
            self.assertIsNotNone(st["avg_ping_ms"])

            # Now test safety guard: if ANOTHER instance on same key is running (even unhealthy),
            # check_pool must NOT send an external AWG handshake probe!
            resp.received.clear()
            store2 = sh.HealthStore(self.tmp / "s2.json", debounce_s=60)
            checker2 = sh.AsyncChecker(store=store2, max_workers=2)
            try:
                running_unhealthy = _FakeInst(url, running=True, healthy=False)
                stopped_dup = _FakeInst(url, running=False)
                q2 = sh.check_pool([running_unhealthy, stopped_dup], checker=checker2, timeout=1.0)
                self.assertEqual(q2, [])
                self.assertEqual(resp.received, [])
            finally:
                checker2.stop(wait=True)
                if store2._timer is not None:
                    store2._timer.cancel()
        finally:
            resp.stop()

    def test_probe_via_socks_rejects_half_dead_awg(self):
        srv_ctx, _cli_ctx, tls_tmp = _make_self_signed_tls_contexts("tls-test.local")
        socks = MockSocks5Server(http_ok=True, tls_ctx=srv_ctx, tls_fail=True).start()
        try:
            # Running AWG must use probe_awg_tunnel, not PING_TARGETS, so half-dead tunnel fails!
            with mock.patch.object(
                tunnel_probe,
                "probe_awg_tunnel",
                return_value={
                    "ok": False,
                    "tcp_http_ok": True,
                    "tls_ok": False,
                    "udp_ok": None,
                    "ms": None,
                    "stage": "tls",
                    "error": "TLS timeout",
                },
            ) as pat:
                ok, ms = sh.probe_via_socks("127.0.0.1", socks.port, timeout=1.5, proto="amneziawg")
            pat.assert_called_once()
            self.assertFalse(ok)
            self.assertIsNone(ms)
        finally:
            socks.stop()
            shutil.rmtree(tls_tmp, ignore_errors=True)

    def test_check_pool_never_probes_reserved_transitioning_or_extra_running_awg(self):
        resp = MockNoiseResponder(self.srv_priv).start()
        try:
            url = self._awg_url(resp.port)
            key = sh.server_key(url)

            # 1. Chain-reserved AWG (running=False, is_reserved()=True) and a stopped peer sharing its key
            reserved_inst = _FakeInst(url, running=False, reserved=True)
            stopped_same = _FakeInst(url, running=False)
            self.assertEqual(sh.check_pool([reserved_inst, stopped_same], checker=self.checker, timeout=0.5), [])

            # 2. Transitioning AWG (running=False, is_transitioning=True) and a stopped peer sharing its key
            trans_inst = _FakeInst(url, running=False, transitioning=True)
            self.assertEqual(sh.check_pool([trans_inst, stopped_same], checker=self.checker, timeout=0.5), [])

            # 3. Subset probe with extra_running_keys (auto_rotation subset probing)
            self.assertEqual(
                sh.check_pool([stopped_same], checker=self.checker, timeout=0.5, extra_running_keys={key}),
                [],
            )
            self.assertEqual(resp.received, [])

            # 4. Race guard: instance becomes reserved while queued before probe_awg_handshake runs
            gate = threading.Event()
            done = threading.Event()
            raced = _FakeInst(url, running=False, reserved=False)
            orig_probe = awg_probe.probe_awg_handshake
            called = []

            def spy_probe(*a, **k):
                called.append(1)
                return orig_probe(*a, **k)

            blocker = _FakeInst("socks5://127.0.0.1:1080", running=False)
            ch_single = sh.AsyncChecker(store=self.store, max_workers=1)
            try:
                ch_single.submit([blocker], lambda _i: (gate.wait(2.0), None))
                with mock.patch.object(awg_probe, "probe_awg_handshake", side_effect=spy_probe):
                    q = sh.check_pool([raced], on_result=lambda *r: done.set(), checker=ch_single, timeout=0.5)
                    self.assertEqual(q, [raced])
                    raced._reserved = True  # reserved before worker dequeues it
                    gate.set()
                    self.assertTrue(done.wait(timeout=2.0))
                self.assertEqual(called, [])
                self.assertEqual(resp.received, [])
            finally:
                gate.set()
                ch_single.stop(wait=True)
        finally:
            resp.stop()


class TestAutoRotationAwgDedup(unittest.TestCase):
    def _health(self, scores: dict[str, float]):
        return ar.Health(
            key_fn=lambda i: i.cfg["key"],
            stats_fn=lambda _k: {"samples": 10, "consecutive_fails": 0},
            score_fn=lambda k: scores.get(k, 50.0),
        )

    def test_deduplicates_awg_by_server_key_on_fill_and_persisted(self):
        # Proxy-287 and Proxy-296 share endpoint 185.184.195.13:51820; Proxy-301 is a distinct server
        cands = [
            ar.Cand(sid="Proxy-287", kind=ar.AWG, key="awg://185.184.195.13:51820"),
            ar.Cand(sid="Proxy-296", kind=ar.AWG, key="awg://185.184.195.13:51820"),
            ar.Cand(sid="Proxy-301", kind=ar.AWG, key="awg://146.70.246.162:51820"),
            ar.Cand(sid="Proxy-302", kind=ar.AWG, key="awg://212.8.248.176:51820"),
        ]
        h = self._health({
            "awg://185.184.195.13:51820": 90.0,
            "awg://146.70.246.162:51820": 70.0,
            "awg://212.8.248.176:51820": 60.0,
        })
        snap = ar.Snapshot(scope="", cands=cands)
        empty_sc = {"members": {ar.VLESS: [], ar.AWG: []}, "pending": {}, "joined": {}, "last_swap": 0.0}
        plan = ar.compute_plan(snap, empty_sc, set(), {ar.VLESS: 0, ar.AWG: 2}, h, now=1_800_000_000.0)
        self.assertEqual(len(plan.start), 2)
        # Must NOT pick both Proxy-287 and Proxy-296!
        self.assertEqual(plan.start, ["Proxy-287", "Proxy-301"])

        # Persisted state with both duplicates -> self-heals by dropping the duplicate endpoint
        dup_sc = {
            "members": {ar.VLESS: [], ar.AWG: ["Proxy-287", "Proxy-296"]},
            "pending": {},
            "joined": {},
            "last_swap": 0.0,
        }
        plan2 = ar.compute_plan(snap, dup_sc, set(), {ar.VLESS: 0, ar.AWG: 2}, h, now=1_800_000_000.0)
        self.assertIn("Proxy-296", plan2.drop)
        self.assertEqual(plan2.reasons["Proxy-296"], "duplicate_endpoint")
        self.assertEqual(plan2.start, ["Proxy-301"])

    def test_probe_list_includes_stopped_awg_even_when_vless_needs_many_and_dedups_awg(self):
        vless = [ar.Cand(sid=f"V-{i}", kind=ar.VLESS, key=f"vless://10.0.0.{i}:443") for i in range(30)]
        awg = [
            ar.Cand(sid="A-1", kind=ar.AWG, key="awg://185.184.195.13:51820"),
            ar.Cand(sid="A-2", kind=ar.AWG, key="awg://185.184.195.13:51820"),  # duplicate endpoint
            ar.Cand(sid="A-3", kind=ar.AWG, key="awg://146.70.246.162:51820"),
        ]
        h = self._health({})
        empty_sc = {"members": {ar.VLESS: [], ar.AWG: []}, "pending": {}, "joined": {}, "last_swap": 0.0}
        plist = ar.probe_list(vless + awg, empty_sc, {ar.VLESS: 15, ar.AWG: 5}, h)
        self.assertLessEqual(len(plist), ar.MAX_PROBES)
        self.assertIn("A-1", plist)
        self.assertIn("A-3", plist)
        self.assertNotIn("A-2", plist)  # deduplicated by server_key

    def test_snapshot_and_probe_list_exclude_busy_running_and_reserved_awg_keys(self):
        _, cli_priv_b64, _, _ = _gen_wg_keypair()
        _, _, _, srv_pub_b64 = _gen_wg_keypair()
        url_shared = AmneziaWGServer(
            address="185.184.195.13", port=51820, secret_key=cli_priv_b64, peer_public_key=srv_pub_b64,
            awg={"Jc": "2"},
        ).to_url()
        url_other = AmneziaWGServer(
            address="146.70.246.162", port=51820, secret_key=cli_priv_b64, peer_public_key=srv_pub_b64,
            awg={"Jc": "2"},
        ).to_url()
        reserved_awg = _FakeInst(url_shared, running=False, reserved=True, sid="Proxy-287")
        stopped_dup = _FakeInst(url_shared, running=False, sid="Proxy-296")
        stopped_free = _FakeInst(url_other, running=False, sid="Proxy-301")

        h = ar.Health(
            stats_fn=lambda _k: {"samples": 0, "consecutive_fails": 0},
            score_fn=lambda _k: 26.0,
        )
        snap = ar.snapshot([reserved_awg, stopped_dup, stopped_free], "", None, h)
        self.assertIn("awg://185.184.195.13:51820", snap.busy_awg_keys)
        empty_sc = {"members": {ar.VLESS: [], ar.AWG: []}, "pending": {}, "joined": {}, "last_swap": 0.0}
        plist = ar.probe_list(snap.cands, empty_sc, {ar.VLESS: 0, ar.AWG: 2}, h, busy_awg_keys=snap.busy_awg_keys)
        self.assertNotIn("Proxy-296", plist)
        self.assertIn("Proxy-301", plist)


class TestDoctorAmneziaWG(unittest.IsolatedAsyncioTestCase):
    async def test_doctor_uses_udp_handshake_not_tcp_and_runs_awg_tunnel_probe(self):
        cli_priv, cli_priv_b64, _, _ = _gen_wg_keypair()
        srv_priv, _, _, srv_pub_b64 = _gen_wg_keypair()
        resp = MockNoiseResponder(srv_priv).start()
        try:
            srv = AmneziaWGServer(
                address="127.0.0.1",
                port=resp.port,
                secret_key=cli_priv_b64,
                peer_public_key=srv_pub_b64,
                awg={"Jc": "2", "Jmin": "4", "Jmax": "8"},
            )
            cfg = AppConfig(server=srv, listen_host="127.0.0.1", listen_port=0)

            class _FakeBackend:
                engine = "mihomo"

                async def start(self):
                    return 19999

                async def stop(self):
                    pass

                def log_tail(self):
                    return []

            fake_probe = {
                "ok": True,
                "tcp_http_ok": True,
                "tls_ok": True,
                "udp_ok": True,
                "ms": 42,
                "stage": "ok",
                "error": "",
            }
            with mock.patch.object(doctor, "check_tcp", side_effect=AssertionError("TCP must not run for AWG")), \
                    mock.patch("vless2socks.awg_backends.fallback_order", return_value=["mihomo"]), \
                    mock.patch("vless2socks.awg_backends.create_backend", return_value=_FakeBackend()) as cb, \
                    mock.patch("vless2socks.tunnel_probe.probe_awg_tunnel", return_value=fake_probe):
                results = await doctor.run_diagnostics(cfg)

            cb.assert_called_once()
            by_name = {r.name: r for r in results}
            self.assertNotIn("TCP", by_name)
            self.assertIs(by_name["Рукопожатие AmneziaWG (UDP)"].status, doctor.Status.OK)
            self.assertIs(by_name["Запуск AmneziaWG"].status, doctor.Status.OK)
            self.assertIs(by_name["Туннель AmneziaWG (HTTP+TLS)"].status, doctor.Status.OK)
            self.assertIs(by_name["UDP через туннель"].status, doctor.Status.OK)
        finally:
            resp.stop()

    async def test_doctor_skips_backend_when_awg_handshake_fails(self):
        _, cli_priv_b64, _, _ = _gen_wg_keypair()
        srv_priv, _, _, srv_pub_b64 = _gen_wg_keypair()
        resp = MockNoiseResponder(srv_priv, mode="silent").start()
        try:
            srv = AmneziaWGServer(
                address="127.0.0.1",
                port=resp.port,
                secret_key=cli_priv_b64,
                peer_public_key=srv_pub_b64,
            )
            cfg = AppConfig(server=srv, listen_host="127.0.0.1", listen_port=0, connect_timeout=0.15)
            with mock.patch.object(doctor, "check_tcp", side_effect=AssertionError("TCP must not run for AWG")), \
                    mock.patch.object(doctor, "check_awg_run", side_effect=AssertionError("must skip on HS fail")), \
                    mock.patch("vless2socks.awg_probe.probe_awg_handshake", return_value={
                        "ok": False, "ms": None, "source": "awg_hs", "detail": "timeout", "error": "timeout"
                    }):
                results = await doctor.run_diagnostics(cfg)
            by_name = {r.name: r for r in results}
            self.assertNotIn("TCP", by_name)
            self.assertIs(by_name["Рукопожатие AmneziaWG (UDP)"].status, doctor.Status.FAIL)
            self.assertIs(by_name["Запуск AmneziaWG"].status, doctor.Status.SKIP)
            self.assertIs(by_name["Туннель AmneziaWG (HTTP+TLS)"].status, doctor.Status.SKIP)
            self.assertIs(by_name["UDP через туннель"].status, doctor.Status.SKIP)
        finally:
            resp.stop()

    async def test_doctor_explicit_engine_error_not_swallowed_and_forwards_via_and_port_pair(self):
        _, cli_priv_b64, _, _ = _gen_wg_keypair()
        _, _, _, srv_pub_b64 = _gen_wg_keypair()
        srv = AmneziaWGServer(
            address="127.0.0.1",
            port=51820,
            secret_key=cli_priv_b64,
            peer_public_key=srv_pub_b64,
            awg={"S1": "15", "S2": "20", "H1": "100", "H2": "200"},
        )
        # 1. Explicit incompatible --awg-engine xray-native must FAIL, NOT silently fall back to mihomo
        cfg_explicit = AppConfig(
            server=srv,
            listen_host="127.0.0.1",
            listen_port=0,
            bridge_via="127.0.0.1:1099",
            extra={"awg_engine": "xray-native", "bind_interface": "Ethernet"},
        )
        with mock.patch("vless2socks.awg_backends.create_backend", side_effect=AssertionError("must not fallback")):
            res_list = await doctor.check_awg_run(cfg_explicit)
        by_name = {r.name: r for r in res_list}
        self.assertIs(by_name["Запуск AmneziaWG"].status, doctor.Status.FAIL)
        self.assertIn("xray-native", by_name["Запуск AmneziaWG"].detail)
        self.assertIs(by_name["Туннель AmneziaWG (HTTP+TLS)"].status, doctor.Status.SKIP)

        # 2. bridge_via forwarded into check_awg_handshake AND check_awg_run
        with mock.patch("vless2socks.awg_probe.probe_awg_handshake", return_value={
            "ok": True, "ms": 12, "source": "awg_hs", "detail": "ok", "error": ""
        }) as ph:
            hs_res = await doctor.check_awg_handshake(cfg_explicit)
        self.assertIs(hs_res.status, doctor.Status.OK)
        self.assertEqual(ph.call_args.kwargs["via_socks_port"], 1099)
        self.assertEqual(ph.call_args.kwargs["via_socks_host"], "127.0.0.1")
        self.assertFalse(ph.call_args.kwargs["bypass_tun"])

        # 3. _free_port_pair guarantees p + 10000 <= 65535
        for _ in range(5):
            p = doctor._free_port_pair("127.0.0.1", 10000)
            self.assertGreaterEqual(p, 1024)
            self.assertLessEqual(p + 10000, 65535)


if __name__ == "__main__":
    unittest.main()
