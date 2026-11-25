"""Tier-1 Pure-Python AmneziaWG / WireGuard UDP Handshake Prober (Noise_IKpsk2).

Verifies real UDP liveness, RTT, obfuscation parameters, and cryptographic key / PSK match
directly against an AmneziaWG or standard WireGuard server without starting mihomo or xray.

Intended for STOPPED / IDLE nodes (and `--doctor`). Never run against an endpoint with an
already active local WireGuard/AWG tunnel session using the same keypair.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import os
import random
import re
import socket
import string
import struct
import threading
import time
from typing import Any, Optional, Sequence

__all__ = [
    "CONSTRUCTION",
    "IDENTIFIER",
    "LABEL_MAC1",
    "LABEL_COOKIE",
    "SOURCE_AWG_HS",
    "can_probe_handshake",
    "probe_awg_handshake",
    "parse_h_range",
    "render_cps_packet",
    "build_awg_preamble",
    "build_handshake_initiation",
    "verify_handshake_response",
]

CONSTRUCTION = b"Noise_IKpsk2_25519_ChaChaPoly_BLAKE2s"
IDENTIFIER = b"WireGuard v1 zx2c4 Jason@zx2c4.com"
LABEL_MAC1 = b"mac1----"
LABEL_COOKIE = b"cookie--"
SOURCE_AWG_HS = "awg_hs"

_TAI64N_EPOCH_OFFSET = 0x400000000000000A  # 2^62 + 10 (wireguard-go tai64n)
_CPS_TAG_RE = re.compile(r"<(b|rc|rd|r|t|c)(?:\s+([^>]*))?>", re.IGNORECASE)
_ALNUM = (string.ascii_letters + string.digits).encode("ascii")
_DIGITS = string.digits.encode("ascii")
_HPK_KEYS = {"headerprotectionkey", "header_protection_key", "header-protection-key", "hpk"}


def _load_crypto():
    """Lazy-import X25519 and ChaCha20Poly1305 from cryptography."""
    try:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.asymmetric import x25519
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        return x25519, ChaCha20Poly1305, InvalidTag, Encoding, PublicFormat
    except Exception:
        return None


def _hash(data: bytes) -> bytes:
    return hashlib.blake2s(data, digest_size=32).digest()


def _mac(key: bytes, data: bytes) -> bytes:
    return hashlib.blake2s(data, key=key, digest_size=16).digest()


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.blake2s).digest()


def _kdf1(key: bytes, data: bytes) -> bytes:
    t0 = _hmac(key, data)
    return _hmac(t0, b"\x01")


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


def _tai64n(now_ns: Optional[int] = None) -> bytes:
    ns = time.time_ns() if now_ns is None else int(now_ns)
    sec = ns // 1_000_000_000
    nsec = ns % 1_000_000_000
    return struct.pack(">QI", (_TAI64N_EPOCH_OFFSET + sec) & 0xFFFFFFFFFFFFFFFF, nsec & 0xFFFFFFFF)


def _decode_wg_key(raw: str) -> Optional[bytes]:
    text = str(raw or "").strip()
    if not text:
        return None
    text = text.replace(" ", "+")
    rem = len(text) % 4
    if rem:
        text += "=" * (4 - rem)
    for fn in (lambda s: base64.b64decode(s, validate=True), base64.urlsafe_b64decode):
        try:
            data = fn(text)
            if len(data) == 32:
                return data
        except Exception:
            continue
    return None


def _awg_map(awg: Any) -> dict[str, str]:
    if not isinstance(awg, dict):
        return {}
    return {str(k).strip().lower(): str(v).strip() for k, v in awg.items() if str(v or "").strip()}


def _has_hpk(awg: dict[str, str]) -> bool:
    for k in _HPK_KEYS:
        if awg.get(k):
            return True
    return False


def _parse_nonneg_int(raw: Any, default: int = 0, *, maximum: int = 65507) -> int:
    try:
        val = int(str(raw).strip())
    except (TypeError, ValueError):
        return default
    return max(0, min(maximum, val))


def parse_h_range(raw: Any, default: int) -> tuple[int, int]:
    """Parse AWG H1..H4 value: single uint32 or AWG 2.0 'lo-hi' range string."""
    text = str(raw or "").strip()
    if not text:
        return default, default
    if "-" in text:
        lo_s, _, hi_s = text.partition("-")
        try:
            lo = int(lo_s.strip())
            hi = int(hi_s.strip())
            if 0 <= lo <= 0xFFFFFFFF and 0 <= hi <= 0xFFFFFFFF:
                return (lo, hi) if lo <= hi else (hi, lo)
        except ValueError:
            return default, default
        return default, default
    try:
        val = int(text)
        if 0 <= val <= 0xFFFFFFFF:
            return val, val
    except ValueError:
        pass
    return default, default


def render_cps_packet(spec: str, counter: int = 0) -> bytes:
    """Render an AmneziaWG 1.5 / 2.0 CPS signature tag sequence (I1..I5) into raw bytes."""
    out = bytearray()
    ctr = int(counter)
    for m in _CPS_TAG_RE.finditer(str(spec or "")):
        tag = m.group(1).lower()
        arg = (m.group(2) or "").strip()
        if tag == "b":
            hex_s = re.sub(r"\s+", "", arg)
            if hex_s.lower().startswith("0x"):
                hex_s = hex_s[2:]
            if len(hex_s) % 2 == 1:
                hex_s = "0" + hex_s
            try:
                out.extend(bytes.fromhex(hex_s))
            except ValueError:
                continue
        elif tag == "r":
            n = _parse_nonneg_int(arg, 0, maximum=65507)
            if n:
                out.extend(os.urandom(n))
        elif tag == "rc":
            n = _parse_nonneg_int(arg, 0, maximum=65507)
            if n:
                out.extend(bytes(random.choices(_ALNUM, k=n)))
        elif tag == "rd":
            n = _parse_nonneg_int(arg, 0, maximum=65507)
            if n:
                out.extend(bytes(random.choices(_DIGITS, k=n)))
        elif tag == "t":
            out.extend(struct.pack(">I", int(time.time()) & 0xFFFFFFFF))
        elif tag == "c":
            out.extend(struct.pack(">I", ctr & 0xFFFFFFFF))
            ctr += 1
    return bytes(out)


def build_awg_preamble(awg: dict[str, str]) -> list[bytes]:
    """Build CPS packets (I1..I5) followed by Jc random junk packets (Jmin..Jmax)."""
    norm = _awg_map(awg)
    packets: list[bytes] = []
    counter = 0
    for key in ("i1", "i2", "i3", "i4", "i5"):
        spec = norm.get(key, "")
        if spec:
            pkt = render_cps_packet(spec, counter=counter)
            if pkt:
                packets.append(pkt)
                counter += 1

    jc = _parse_nonneg_int(norm.get("jc"), 0, maximum=128)
    if jc > 0:
        jmin = _parse_nonneg_int(norm.get("jmin"), 0, maximum=65507)
        jmax = _parse_nonneg_int(norm.get("jmax"), jmin, maximum=65507)
        if jmax < jmin:
            jmin, jmax = jmax, jmin
        for _ in range(jc):
            size = random.randint(jmin, jmax) if jmax > jmin else jmin
            packets.append(os.urandom(size))
    return packets


def _header_bytes(h_val: int, default_type: int, reserved: Sequence[int]) -> bytes:
    if h_val == default_type and len(reserved) == 3:
        return bytes([default_type & 0xFF, int(reserved[0]) & 0xFF, int(reserved[1]) & 0xFF, int(reserved[2]) & 0xFF])
    return struct.pack("<I", h_val & 0xFFFFFFFF)


def build_handshake_initiation(
    client_priv: bytes,
    server_pub: bytes,
    *,
    h1: int = 1,
    s1: int = 0,
    reserved: Sequence[int] = (),
    sender_index: Optional[int] = None,
    ephemeral_priv: Optional[bytes] = None,
    now_ns: Optional[int] = None,
) -> tuple[bytes, dict[str, Any]]:
    """Build a Noise_IKpsk2 WireGuard / AmneziaWG Type-1 Handshake Initiation (148 + S1 bytes)."""
    crypto = _load_crypto()
    if crypto is None:
        raise RuntimeError("cryptography_unavailable")
    x25519, ChaCha20Poly1305, _InvalidTag, Encoding, PublicFormat = crypto

    s_i = x25519.X25519PrivateKey.from_private_bytes(client_priv)
    s_i_pub = s_i.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    s_r_pub = x25519.X25519PublicKey.from_public_bytes(server_pub)

    e_i = (
        x25519.X25519PrivateKey.from_private_bytes(ephemeral_priv)
        if ephemeral_priv is not None
        else x25519.X25519PrivateKey.generate()
    )
    e_i_pub = e_i.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    idx = random.randint(1, 0xFFFFFFFE) if sender_index is None else (int(sender_index) & 0xFFFFFFFF)

    c = _hash(CONSTRUCTION)
    h = _hash(c + IDENTIFIER)
    h = _hash(h + server_pub)

    # e
    c = _kdf1(c, e_i_pub)
    h = _hash(h + e_i_pub)

    # es
    c, k = _kdf2(c, e_i.exchange(s_r_pub))
    enc_static = ChaCha20Poly1305(k).encrypt(b"\x00" * 12, s_i_pub, h)
    h = _hash(h + enc_static)

    # ss
    c, k = _kdf2(c, s_i.exchange(s_r_pub))
    enc_ts = ChaCha20Poly1305(k).encrypt(b"\x00" * 12, _tai64n(now_ns), h)
    h = _hash(h + enc_ts)

    body = (
        _header_bytes(h1, 1, reserved)
        + struct.pack("<I", idx)
        + e_i_pub
        + enc_static
        + enc_ts
    )
    mac1_key = _hash(LABEL_MAC1 + server_pub)
    mac1 = _mac(mac1_key, body)
    mac2 = b"\x00" * 16
    initiation = body + mac1 + mac2  # 148 bytes

    pad = os.urandom(max(0, int(s1))) if s1 else b""
    state = {
        "sender_index": idx,
        "c": c,
        "h": h,
        "e_priv": e_i,
        "s_priv": s_i,
        "server_pub": server_pub,
        "h1": h1,
    }
    return pad + initiation, state


def verify_handshake_response(
    packet: bytes,
    state: dict[str, Any],
    *,
    psk: bytes = b"",
    s2: int = 0,
    s3: int = 0,
    h2_range: tuple[int, int] = (2, 2),
    h3_range: tuple[int, int] = (3, 3),
    reserved: Sequence[int] = (),
) -> tuple[Optional[bool], str]:
    """Verify an incoming UDP packet against an in-flight Type-1 initiation.

    Returns:
      - ``(True, "ok")``: valid Type-2 Handshake Response with verified Noise_IKpsk2 AEAD
      - ``(True, "cookie_reply")``: valid Type-3 Cookie Reply (server alive & reachable)
      - ``(False, "bad_key_or_psk")``: Type-2 matched receiver_index but Noise AEAD failed
      - ``(None, "ignore")``: unrelated / malformed packet (keep waiting until timeout)
    """
    s2 = max(0, int(s2))
    s3 = max(0, int(s3))
    expected_idx = int(state["sender_index"])

    # Type-2 Handshake Response: 92 + S2 bytes
    if len(packet) == 92 + s2:
        core = packet[s2:]
        msg_type, _sender_r, receiver_r = struct.unpack_from("<III", core, 0)
        h2_ok = h2_range[0] <= msg_type <= h2_range[1]
        if not h2_ok and h2_range == (2, 2) and len(reserved) == 3 and core[0] == 2:
            h2_ok = True
        if h2_ok and receiver_r == expected_idx:
            crypto = _load_crypto()
            if crypto is None:
                return False, "cryptography_unavailable"
            x25519, ChaCha20Poly1305, InvalidTag, _Encoding, _PublicFormat = crypto
            e_r_bytes = core[12:44]
            enc_empty = core[44:60]
            try:
                e_r_pub = x25519.X25519PublicKey.from_public_bytes(e_r_bytes)
                c = _kdf1(state["c"], e_r_bytes)
                h = _hash(state["h"] + e_r_bytes)
                c = _kdf1(c, state["e_priv"].exchange(e_r_pub))
                c = _kdf1(c, state["s_priv"].exchange(e_r_pub))
                psk_32 = psk if len(psk) == 32 else (b"\x00" * 32)
                c, tau, k = _kdf3(c, psk_32)
                h = _hash(h + tau)
                plain = ChaCha20Poly1305(k).decrypt(b"\x00" * 12, enc_empty, h)
                if plain == b"":
                    return True, "ok"
                return False, "bad_key_or_psk"
            except InvalidTag:
                return False, "bad_key_or_psk"
            except Exception:
                return False, "bad_key_or_psk"

    # Type-3 Cookie Reply: 64 + S3 bytes
    if len(packet) == 64 + s3:
        core = packet[s3:]
        msg_type, receiver_r = struct.unpack_from("<II", core, 0)
        h3_ok = h3_range[0] <= msg_type <= h3_range[1]
        if not h3_ok and h3_range == (3, 3) and len(reserved) == 3 and core[0] == 3:
            h3_ok = True
        if h3_ok and receiver_r == expected_idx:
            return True, "cookie_reply"

    return None, "ignore"


def _resolve_server(server_or_url: Any):
    """Extract a WireGuardServer / AmneziaWGServer from an object, config dict, URL, or raw .conf."""
    from .url import WireGuardServer, parse_proxy_url

    if isinstance(server_or_url, WireGuardServer):
        return server_or_url
    raw = ""
    if isinstance(server_or_url, str):
        raw = server_or_url.strip()
    elif isinstance(server_or_url, dict):
        for field in ("url", "conf", "wg_conf", "awg_conf"):
            val = str(server_or_url.get(field) or "").strip()
            if val:
                raw = val
                break
    else:
        cfg = getattr(server_or_url, "cfg", None) or getattr(server_or_url, "config", None)
        if isinstance(cfg, dict):
            return _resolve_server(cfg)
    if not raw:
        return None
    try:
        srv = parse_proxy_url(raw, strict=False)
    except Exception:
        return None
    return srv if isinstance(srv, WireGuardServer) else None


def can_probe_handshake(server_or_url: Any) -> bool:
    """True when server_or_url is a valid WireGuard / AmneziaWG config with 32-byte keys (no AWG3 HPK)."""
    srv = _resolve_server(server_or_url)
    if srv is None:
        return False
    if not getattr(srv, "address", "") or not (1 <= int(getattr(srv, "port", 0) or 0) <= 65535):
        return False
    if _decode_wg_key(getattr(srv, "secret_key", "")) is None:
        return False
    if _decode_wg_key(getattr(srv, "peer_public_key", "")) is None:
        return False
    psk = str(getattr(srv, "preshared_key", "") or "").strip()
    if psk and _decode_wg_key(psk) is None:
        return False
    awg = _awg_map(getattr(srv, "awg", None))
    if _has_hpk(awg):
        return False
    return True


def _is_loopback(ip: str) -> bool:
    try:
        return ipaddress.ip_address(str(ip).strip("[]")).is_loopback
    except ValueError:
        return str(ip).strip().lower() == "localhost"


def _resolve_physical_ip() -> str:
    """IPv4 address of the physical adapter (for bypassing v2s-system TUN), or '' if unavailable."""
    try:
        from .bridge import physical_interface as bridge_physical_ip
        from .winroute import route_print_default
        ip = bridge_physical_ip(route_print_default())
        if ip:
            return str(ip)
    except Exception:
        pass
    return ""


def _resolve_udp_endpoint(host: str, port: int, timeout: float) -> tuple[int, tuple[str, int]] | None:
    try:
        ip = ipaddress.ip_address(str(host).strip("[]"))
        fam = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        return fam, (str(ip), int(port))
    except ValueError:
        pass
    # Hostname resolution bounded by timeout in a daemon thread (getaddrinfo has no timeout of its own)
    box: list = []

    def _lookup() -> None:
        try:
            box.append(socket.getaddrinfo(host, int(port), 0, socket.SOCK_DGRAM))
        except Exception:
            box.append([])

    t = threading.Thread(target=_lookup, daemon=True, name="awg-probe-dns")
    t.start()
    t.join(max(0.05, float(timeout)))
    if not box or not box[0]:
        return None
    infos = box[0]
    # Prefer IPv4 when available for compatibility with physical IPv4 binding
    for fam, _stype, _proto, _canon, sockaddr in infos:
        if fam == socket.AF_INET:
            return fam, (sockaddr[0], int(port))
    fam, _stype, _proto, _canon, sockaddr = infos[0]
    return fam, (sockaddr[0], int(port))


def _probe_direct_udp(
    family: int,
    target_addr: tuple[str, int],
    preamble: list[bytes],
    initiation: bytes,
    state: dict[str, Any],
    *,
    psk: bytes,
    s2: int,
    s3: int,
    h2_range: tuple[int, int],
    h3_range: tuple[int, int],
    reserved: Sequence[int],
    timeout: float,
    bind_ip: str,
) -> tuple[bool, Optional[int], str]:
    sock = socket.socket(family, socket.SOCK_DGRAM)
    try:
        if bind_ip and family == socket.AF_INET and not _is_loopback(target_addr[0]):
            try:
                sock.bind((bind_ip, 0))
            except OSError:
                pass
        for pkt in preamble:
            sock.sendto(pkt, target_addr)
        started = time.perf_counter()
        deadline = started + max(0.05, float(timeout))
        sock.sendto(initiation, target_addr)
        while True:
            left = deadline - time.perf_counter()
            if left <= 0:
                return False, None, "timeout"
            sock.settimeout(left)
            try:
                data, _peer = sock.recvfrom(65535)
            except socket.timeout:
                return False, None, "timeout"
            except OSError as exc:
                return False, None, f"udp_error: {exc}"
            ok, reason = verify_handshake_response(
                data, state, psk=psk, s2=s2, s3=s3,
                h2_range=h2_range, h3_range=h3_range, reserved=reserved,
            )
            if ok is None:
                continue
            ms = max(1, int(round((time.perf_counter() - started) * 1000)))
            return (True, ms, reason) if ok else (False, None, reason)
    except OSError as exc:
        return False, None, f"udp_error: {exc}"
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _probe_via_socks_udp(
    socks_host: str,
    socks_port: int,
    target_host: str,
    target_port: int,
    preamble: list[bytes],
    initiation: bytes,
    state: dict[str, Any],
    *,
    psk: bytes,
    s2: int,
    s3: int,
    h2_range: tuple[int, int],
    h3_range: tuple[int, int],
    reserved: Sequence[int],
    timeout: float,
) -> tuple[bool, Optional[int], str]:
    from .tunnel_probe import pack_socks5_udp, socks5_udp_associate, unpack_socks5_udp

    deadline = time.perf_counter() + max(0.05, float(timeout))
    tcp_sock = None
    udp_sock = None
    try:
        left = deadline - time.perf_counter()
        if left <= 0:
            return False, None, "timeout"
        tcp_sock, relay_host, relay_port, err = socks5_udp_associate(socks_host, int(socks_port), timeout=left)
        if tcp_sock is None:
            return False, None, f"socks_udp_associate: {err}"

        relay_fam = socket.AF_INET6 if ":" in relay_host else socket.AF_INET
        udp_sock = socket.socket(relay_fam, socket.SOCK_DGRAM)
        relay_addr = (relay_host, int(relay_port))

        for pkt in preamble:
            udp_sock.sendto(pack_socks5_udp(target_host, int(target_port), pkt), relay_addr)

        started = time.perf_counter()
        udp_sock.sendto(pack_socks5_udp(target_host, int(target_port), initiation), relay_addr)
        while True:
            left = deadline - time.perf_counter()
            if left <= 0:
                return False, None, "timeout"
            udp_sock.settimeout(left)
            try:
                raw, _peer = udp_sock.recvfrom(65535)
            except socket.timeout:
                return False, None, "timeout"
            except OSError as exc:
                return False, None, f"socks_udp_error: {exc}"
            unpacked = unpack_socks5_udp(raw)
            if unpacked is None:
                continue
            _src_host, _src_port, payload = unpacked
            ok, reason = verify_handshake_response(
                payload, state, psk=psk, s2=s2, s3=s3,
                h2_range=h2_range, h3_range=h3_range, reserved=reserved,
            )
            if ok is None:
                continue
            ms = max(1, int(round((time.perf_counter() - started) * 1000)))
            return (True, ms, reason) if ok else (False, None, reason)
    except OSError as exc:
        return False, None, f"socks_udp_error: {exc}"
    finally:
        if udp_sock is not None:
            try:
                udp_sock.close()
            except OSError:
                pass
        if tcp_sock is not None:
            try:
                tcp_sock.close()
            except OSError:
                pass


def probe_awg_handshake(
    server_or_url: Any,
    *,
    timeout: float = 3.0,
    bind_ip: str = "",
    bypass_tun: bool = True,
    via_socks_port: int = 0,
    via_socks_host: str = "127.0.0.1",
) -> dict[str, Any]:
    """Perform a Tier-1 Noise_IKpsk2 UDP handshake probe against a WireGuard / AmneziaWG server.

    Returns ``{"ok": bool|None, "ms": int|None, "source": "awg_hs", "detail": str, "error": str}``.
    - ``ok=True``: server answered with cryptographically verified Type-2 (``detail="ok"``) or Type-3
      Cookie Reply (``detail="cookie_reply"``).
    - ``ok=None``: probe skipped cleanly (e.g. AWG 3.x ``HeaderProtectionKey`` unsupported).
    - ``ok=False``: probe failed (timeout, bad key/PSK, DNS failure, cryptography unavailable, etc.).
    """
    def _res(ok: Optional[bool], ms: Optional[int], reason: str) -> dict[str, Any]:
        return {
            "ok": ok,
            "ms": ms if ok is True else None,
            "source": SOURCE_AWG_HS,
            "detail": reason,
            "error": "" if ok is True else reason,
        }

    srv = _resolve_server(server_or_url)
    if srv is None:
        return _res(False, None, "invalid_config")

    awg = _awg_map(getattr(srv, "awg", None))
    if _has_hpk(awg):
        return _res(None, None, "awg3_hpk_unsupported")

    if _load_crypto() is None:
        return _res(False, None, "cryptography_unavailable")

    client_priv = _decode_wg_key(getattr(srv, "secret_key", ""))
    server_pub = _decode_wg_key(getattr(srv, "peer_public_key", ""))
    if client_priv is None or server_pub is None:
        return _res(False, None, "invalid_keys")

    psk_str = str(getattr(srv, "preshared_key", "") or "").strip()
    psk = b""
    if psk_str:
        decoded_psk = _decode_wg_key(psk_str)
        if decoded_psk is None:
            return _res(False, None, "invalid_psk")
        psk = decoded_psk

    s1 = _parse_nonneg_int(awg.get("s1"), 0, maximum=4096)
    s2 = _parse_nonneg_int(awg.get("s2"), 0, maximum=4096)
    s3 = _parse_nonneg_int(awg.get("s3"), 0, maximum=4096)
    h1_lo, h1_hi = parse_h_range(awg.get("h1"), 1)
    h2_range = parse_h_range(awg.get("h2"), 2)
    h3_range = parse_h_range(awg.get("h3"), 3)
    h1_val = random.randint(h1_lo, h1_hi) if h1_hi > h1_lo else h1_lo
    reserved = tuple(getattr(srv, "reserved", ()) or ())

    preamble = build_awg_preamble(awg)
    try:
        initiation, state = build_handshake_initiation(
            client_priv, server_pub, h1=h1_val, s1=s1, reserved=reserved
        )
    except Exception as exc:
        return _res(False, None, f"build_error: {exc}")

    if int(via_socks_port or 0) > 0:
        ok, ms, reason = _probe_via_socks_udp(
            via_socks_host,
            int(via_socks_port),
            srv.address,
            int(srv.port),
            preamble,
            initiation,
            state,
            psk=psk,
            s2=s2,
            s3=s3,
            h2_range=h2_range,
            h3_range=h3_range,
            reserved=reserved,
            timeout=timeout,
        )
        return _res(ok, ms, reason)

    resolved = _resolve_udp_endpoint(srv.address, int(srv.port), timeout)
    if resolved is None:
        return _res(False, None, "dns_failed")
    family, target_addr = resolved

    effective_bind = str(bind_ip or "").strip()
    if not effective_bind and bypass_tun and not _is_loopback(target_addr[0]):
        effective_bind = _resolve_physical_ip()

    ok, ms, reason = _probe_direct_udp(
        family,
        target_addr,
        preamble,
        initiation,
        state,
        psk=psk,
        s2=s2,
        s3=s3,
        h2_range=h2_range,
        h3_range=h3_range,
        reserved=reserved,
        timeout=timeout,
        bind_ip=effective_bind,
    )
    return _res(ok, ms, reason)
