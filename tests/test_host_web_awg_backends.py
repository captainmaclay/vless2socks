"""Тесты multi-backend AmneziaWG: валидация, движки, конфиги mihomo/wireproxy/xray-native, main.py, загрузчик."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import main as app_main
from tools import get_awg_wireproxy
from vless2socks import amneziawg as awg
from vless2socks import awg_backends
from vless2socks.config import AppConfig
from vless2socks.url import (
    AmneziaWGServer,
    WireGuardServer,
    is_xray_wg_compatible,
    parse_proxy_url,
    validate_awg_params,
)
from vless2socks.xray.binary import find_xray
from vless2socks.xray.config_builder import build_xray_config

PRIV = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="

PROTON_CONF = f"""[Interface]
PrivateKey = {PRIV}
Address = 10.2.0.2/32
DNS = 10.2.0.1
Jc = 3
Jmin = 1
Jmax = 3
S1 = 0
S2 = 0
H1 = 1
H2 = 2
H3 = 3
H4 = 4

[Peer]
PublicKey = {PUB}
AllowedIPs = 0.0.0.0/0
Endpoint = 185.184.195.13:51820
"""

FULL_AWG_CONF = f"""[Interface]
PrivateKey = {PRIV}
Address = 10.8.1.2/32
DNS = 1.1.1.1, 2606:4700:4700::1111
Jc = 4
Jmin = 10
Jmax = 50
S1 = 89
S2 = 34
H1 = 1234-1300
H2 = 2000-2100
H3 = 3000
H4 = 4000
I1 = <b 0x504f5354><rc 8><t>

[Peer]
PublicKey = {PUB}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = 203.0.113.7:4444
"""

AWG3_CONF = f"""[Interface]
PrivateKey = {PRIV}
Address = 10.8.1.2/32
HeaderProtectionKey = abcdef123456=
ContentPaddingAddition = 16

[Peer]
PublicKey = {PUB}
AllowedIPs = 0.0.0.0/0
Endpoint = 203.0.113.9:51820
"""


def _touch_bins(root: Path, *, mihomo: bool = False, xray: bool = False, wireproxy: bool = False) -> None:
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if mihomo:
        (bin_dir / awg.EXE).write_bytes(b"fake-mihomo")
    if xray:
        xray_name = "xray.exe" if sys.platform == "win32" else "xray"
        (bin_dir / xray_name).write_bytes(b"fake-xray")
    if wireproxy:
        (bin_dir / awg_backends.WIREPROXY_EXE).write_bytes(b"fake-wp")


class AwgValidationAndCompatTest(unittest.TestCase):
    def test_validate_awg_params_valid(self):
        self.assertEqual(validate_awg_params({}), [])
        self.assertEqual(
            validate_awg_params({
                "Jc": "4", "Jmin": "10", "Jmax": "50",
                "S1": "89", "S2": "34", "S3": "0", "S4": "0",
                "H1": "100-200", "H2": "300-400", "H3": "500", "H4": "600",
            }),
            [],
        )
        # Proton FREE: S1=0, S2=0, H1..H4=1..4
        self.assertEqual(
            validate_awg_params({"Jc": "3", "Jmin": "1", "Jmax": "3", "S1": "0", "S2": "0",
                                 "H1": "1", "H2": "2", "H3": "3", "H4": "4"}),
            [],
        )

    def test_validate_awg_params_catches_errors(self):
        errs = validate_awg_params({"Jmin": "60", "Jmax": "10"})
        self.assertTrue(any("Jmin" in e and "Jmax" in e for e in errs))

        errs = validate_awg_params({"Jc": "-1", "S1": "abc"})
        self.assertEqual(len(errs), 2)

        # S1 + 56 == S2 (non-zero)
        errs = validate_awg_params({"S1": "10", "S2": "66"})
        self.assertTrue(any("S1 + 56" in e for e in errs))
        errs = validate_awg_params({"S1": "0", "S2": "56"})
        self.assertTrue(any("S1 + 56" in e for e in errs))

        # H collisions and bad ranges
        errs = validate_awg_params({"H1": "100-200", "H2": "150-250"})
        self.assertTrue(any("пересечение" in e for e in errs))
        errs = validate_awg_params({"H1": "200-100", "H2": "99999999999"})
        self.assertEqual(len(errs), 2)
        errs = validate_awg_params({"H1": "2"})  # пересекается с H2=2 по умолчанию
        self.assertTrue(any("пересечение" in e for e in errs))

    def test_is_xray_wg_compatible(self):
        proton = parse_proxy_url(PROTON_CONF)
        self.assertIsInstance(proton, AmneziaWGServer)
        self.assertTrue(is_xray_wg_compatible(proton))

        plain_wg = WireGuardServer(address="1.2.3.4", port=51820, secret_key=PRIV, peer_public_key=PUB)
        self.assertTrue(is_xray_wg_compatible(plain_wg))

        full_awg = parse_proxy_url(FULL_AWG_CONF)
        self.assertFalse(is_xray_wg_compatible(full_awg))

        awg3 = parse_proxy_url(AWG3_CONF)
        self.assertFalse(is_xray_wg_compatible(awg3))

        # Only non-zero S1 -> False
        s1_only = AmneziaWGServer(address="1.2.3.4", port=51820, secret_key=PRIV, peer_public_key=PUB, awg={"S1": "15"})
        self.assertFalse(is_xray_wg_compatible(s1_only))

        # Non-standard H1 -> False
        h1_custom = AmneziaWGServer(address="1.2.3.4", port=51820, secret_key=PRIV, peer_public_key=PUB, awg={"H1": "99"})
        self.assertFalse(is_xray_wg_compatible(h1_custom))

        # Only I1 -> False
        i1_only = AmneziaWGServer(address="1.2.3.4", port=51820, secret_key=PRIV, peer_public_key=PUB, awg={"I1": "<r 8>"})
        self.assertFalse(is_xray_wg_compatible(i1_only))

    def test_amneziawg_explicit_mtu_1420_preserved_in_url_and_conf(self):
        srv = AmneziaWGServer(
            address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB,
            mtu=1420, awg={"Jc": "3", "Jmin": "1", "Jmax": "3"},
        )
        url = srv.to_url()
        self.assertIn("mtu=1420", url)
        back_url = parse_proxy_url(url)
        self.assertEqual(back_url.mtu, 1420)

        conf = srv.to_conf()
        self.assertIn("MTU = 1420", conf)
        back_conf = parse_proxy_url(conf)
        self.assertEqual(back_conf.mtu, 1420)

        # Unset mtu stays 0 (not emitted)
        srv_unset = AmneziaWGServer(
            address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB,
            awg={"Jc": "3"},
        )
        self.assertNotIn("mtu=", srv_unset.to_url())
        self.assertNotIn("MTU =", srv_unset.to_conf())


class BackendsCapabilityAndFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_awg_backends_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_available_backends_schema_and_detection(self):
        _touch_bins(self.tmp, mihomo=True, xray=True, wireproxy=False)
        items = awg_backends.available_backends(base_dir=self.tmp)
        self.assertEqual([b["id"] for b in items], ["mihomo", "xray-native", "awg-wireproxy"])
        required_keys = {
            "id", "label", "library", "installed", "path",
            "supports_via", "supports_bind", "supports_awg_full", "note",
        }
        by_id = {b["id"]: b for b in items}
        for b in items:
            self.assertEqual(set(b.keys()), required_keys)
        self.assertTrue(by_id["mihomo"]["installed"])
        self.assertTrue(by_id["xray-native"]["installed"])
        self.assertFalse(by_id["awg-wireproxy"]["installed"])
        self.assertIsNone(by_id["awg-wireproxy"]["path"])
        self.assertFalse(by_id["awg-wireproxy"]["supports_via"])
        self.assertFalse(by_id["awg-wireproxy"]["supports_bind"])
        self.assertTrue(by_id["awg-wireproxy"]["supports_awg_full"])
        self.assertFalse(by_id["xray-native"]["supports_awg_full"])
        self.assertTrue(by_id["xray-native"]["supports_via"])
        self.assertFalse(by_id["xray-native"]["supports_bind"])

    def test_engine_supports_rules(self):
        _touch_bins(self.tmp, mihomo=True, xray=True, wireproxy=True)
        proton = parse_proxy_url(PROTON_CONF)
        full_awg = parse_proxy_url(FULL_AWG_CONF)

        ok, _ = awg_backends.engine_supports("xray-native", proton, base_dir=self.tmp)
        self.assertTrue(ok)
        ok, _ = awg_backends.engine_supports("xray-native", proton, bind_interface="auto-physical", base_dir=self.tmp)
        self.assertTrue(ok)
        ok, reason = awg_backends.engine_supports("xray-native", proton, bind_interface="Wi-Fi", base_dir=self.tmp)
        self.assertFalse(ok)
        self.assertIn("интерфейсу по имени", reason)
        ok, reason = awg_backends.engine_supports("xray-native", full_awg, base_dir=self.tmp)
        self.assertFalse(ok)
        self.assertIn("xray-native", reason)

        ok, _ = awg_backends.engine_supports("awg-wireproxy", full_awg, base_dir=self.tmp)
        self.assertTrue(ok)
        ok, reason = awg_backends.engine_supports("awg-wireproxy", full_awg, via="127.0.0.1:1081", base_dir=self.tmp)
        self.assertFalse(ok)
        self.assertIn("via", reason)
        ok, reason = awg_backends.engine_supports("awg-wireproxy", full_awg, bind_interface="Wi-Fi", base_dir=self.tmp)
        self.assertFalse(ok)
        self.assertIn("интерфейс", reason)

    def test_fallback_order_auto_and_explicit(self):
        _touch_bins(self.tmp, mihomo=True, xray=True, wireproxy=True)
        proton = parse_proxy_url(PROTON_CONF)
        full_awg = parse_proxy_url(FULL_AWG_CONF)

        self.assertEqual(
            awg_backends.fallback_order("auto", proton, base_dir=self.tmp),
            ["mihomo", "xray-native", "awg-wireproxy"],
        )
        self.assertEqual(
            awg_backends.fallback_order("auto", full_awg, base_dir=self.tmp),
            ["mihomo", "awg-wireproxy"],
        )
        self.assertEqual(
            awg_backends.fallback_order("auto", proton, via="127.0.0.1:2001", base_dir=self.tmp),
            ["mihomo", "xray-native"],
        )
        self.assertEqual(
            awg_backends.fallback_order("auto", full_awg, bind_interface="Ethernet", base_dir=self.tmp),
            ["mihomo"],
        )
        # Explicit engine: no silent fallback
        self.assertEqual(
            awg_backends.fallback_order("xray-native", proton, base_dir=self.tmp),
            ["xray-native"],
        )
        with self.assertRaises(awg.AmneziaWGError):
            awg_backends.fallback_order("xray-native", full_awg, base_dir=self.tmp)
        with self.assertRaises(awg.AmneziaWGError):
            awg_backends.fallback_order("awg-wireproxy", full_awg, via="127.0.0.1:2001", base_dir=self.tmp)


class MihomoHardenedConfigTest(unittest.TestCase):
    def test_default_mtu_keepalive_ipv6_and_dns_filtering(self):
        srv = parse_proxy_url(FULL_AWG_CONF)
        cfg = awg.build_mihomo_config(srv, 41001)
        proxy = cfg["proxies"][0]

        self.assertEqual(proxy["mtu"], 1280)
        self.assertEqual(proxy["persistent-keepalive"], 25)
        self.assertFalse(cfg["ipv6"])  # local_address IPv4-only
        self.assertTrue(proxy["remote-dns-resolve"])
        # IPv6 DNS dropped when local_address has no IPv6
        self.assertEqual(proxy["dns"], ["1.1.1.1"])
        self.assertNotIn("dns", cfg)  # IP literal endpoint -> no top-level dns block

    def test_ipv6_dns_fallback_and_dual_stack(self):
        srv = AmneziaWGServer(
            address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32"], dns=["2a07:b944::2:1"],
        )
        cfg = awg.build_mihomo_config(srv, 41002)
        self.assertFalse(cfg["ipv6"])
        self.assertEqual(cfg["proxies"][0]["dns"], ["1.1.1.1", "8.8.8.8"])

        srv_v6 = AmneziaWGServer(
            address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32", "fd00::2/128"], dns=["2a07:b944::2:1", "10.2.0.1"],
        )
        cfg_v6 = awg.build_mihomo_config(srv_v6, 41003)
        self.assertTrue(cfg_v6["ipv6"])
        self.assertEqual(cfg_v6["proxies"][0]["dns"], ["2a07:b944::2:1", "10.2.0.1"])

    def test_explicit_mtu_kept_and_oversized_mtu_capped(self):
        srv_ok = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, mtu=1360, keep_alive=30)
        p_ok = awg.build_mihomo_config(srv_ok, 41004)["proxies"][0]
        self.assertEqual(p_ok["mtu"], 1360)
        self.assertEqual(p_ok["persistent-keepalive"], 30)

        srv_big = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, mtu=1500)
        with self.assertLogs(awg.log.name, "WARNING"):
            p_big = awg.build_mihomo_config(srv_big, 41005)["proxies"][0]
        self.assertEqual(p_big["mtu"], 1420)

    def test_chained_via_mtu_clamped_for_encapsulation_and_padding(self):
        srv_plain = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB)
        self.assertEqual(awg.build_mihomo_config(srv_plain, 41013)["proxies"][0]["mtu"], 1280)
        self.assertEqual(awg.build_mihomo_config(srv_plain, 41013, via="127.0.0.1:2003")["proxies"][0]["mtu"], 1240)

        srv_big = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, mtu=1420)
        self.assertEqual(awg.build_mihomo_config(srv_big, 41014, via="127.0.0.1:2003")["proxies"][0]["mtu"], 1240)

        srv_small = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, mtu=1160)
        self.assertEqual(awg.build_mihomo_config(srv_small, 41015, via="127.0.0.1:2003")["proxies"][0]["mtu"], 1160)

        for pad_awg in (
            {"S4": "24"},
            {"ContentPaddingAddition": "16"},
            {"RandomTrailers": "true"},
        ):
            srv_pad = AmneziaWGServer(
                address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, awg=pad_awg,
            )
            self.assertEqual(awg.build_mihomo_config(srv_pad, 41016)["proxies"][0]["mtu"], 1280)
            self.assertEqual(awg.build_mihomo_config(srv_pad, 41016, via="127.0.0.1:2003")["proxies"][0]["mtu"], 1200)

    def test_hostname_endpoint_adds_top_level_dns(self):
        srv = AmneziaWGServer(address="wg.example.com", port=51820, secret_key=PRIV, peer_public_key=PUB)
        cfg = awg.build_mihomo_config(srv, 41006)
        self.assertEqual(
            cfg["dns"],
            {
                "enable": True,
                "enhanced-mode": "normal",
                "use-hosts": True,
                "use-system-hosts": True,
                "nameserver": ["1.1.1.1", "8.8.8.8"],
            },
        )
        self.assertNotIn("hosts", cfg)

    def test_hostname_endpoint_with_resolved_ips_emits_hosts_and_filters_bad_entries(self):
        srv = AmneziaWGServer(address="FI2.Un1corp.Work", port=51820, secret_key=PRIV, peer_public_key=PUB)
        cfg = awg.build_mihomo_config(
            srv,
            41010,
            resolved_ips=["198.51.100.20", "198.51.100.10", "198.51.100.10", "0.0.0.0", "2001:db8::1", "bad-ip", ""],
        )
        self.assertEqual(cfg["hosts"], {"fi2.un1corp.work": ["198.51.100.10", "198.51.100.20"]})
        self.assertTrue(cfg["dns"]["use-hosts"])
        self.assertTrue(cfg["dns"]["use-system-hosts"])

        cfg_only_bad = awg.build_mihomo_config(srv, 41011, resolved_ips=["0.0.0.0", "2001:db8::1", "not-an-ip"])
        self.assertNotIn("hosts", cfg_only_bad)

    def test_ip_literal_endpoint_does_not_emit_hosts(self):
        srv = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB)
        cfg = awg.build_mihomo_config(srv, 41012, resolved_ips=["203.0.113.7"])
        self.assertNotIn("hosts", cfg)
        self.assertNotIn("dns", cfg)

    def test_resolve_server_ipv4_deduplicates_sorts_and_handles_errors(self):
        fake_infos = [
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("198.51.100.20", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("198.51.100.10", 0)),
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("198.51.100.10", 0)),
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("0.0.0.0", 0)),
            (socket.AF_INET6, socket.SOCK_DGRAM, 17, "", ("2001:db8::1", 0, 0, 0)),
        ]
        with mock.patch.object(awg.socket, "getaddrinfo", return_value=fake_infos) as mock_gai:
            self.assertEqual(awg._resolve_server_ipv4("fi2.un1corp.work"), ["198.51.100.10", "198.51.100.20"])
            mock_gai.assert_called_once_with("fi2.un1corp.work", None, socket.AF_INET)

        with mock.patch.object(awg.socket, "getaddrinfo", side_effect=socket.gaierror(11001, "failed")):
            self.assertEqual(awg._resolve_server_ipv4("nonexistent.invalid"), [])

        with mock.patch.object(awg.socket, "getaddrinfo") as mock_gai_empty:
            self.assertEqual(awg._resolve_server_ipv4("   "), [])
            mock_gai_empty.assert_not_called()

    def test_clean_amnezia_option_and_pure_wg_omission(self):
        # All S=0, H=1..4, no I, no Jc -> empty dict -> omitted in mihomo config
        noop = {"S1": "0", "S2": "0", "H1": "1", "H2": "2", "H3": "3", "H4": "4"}
        self.assertEqual(awg.amnezia_option(noop), {})
        srv_noop = AmneziaWGServer(address="203.0.113.7", port=51820, secret_key=PRIV, peer_public_key=PUB, awg=noop)
        self.assertNotIn("amnezia-wg-option", awg.build_mihomo_config(srv_noop, 41007)["proxies"][0])

        # Proton FREE (Jc=3, S1=0, S2=0, H1..H4=1..4): s1/s2 omitted, jc/jmin/jmax kept
        proton = parse_proxy_url(PROTON_CONF)
        opt = awg.amnezia_option(proton)
        self.assertEqual(opt["jc"], 3)
        self.assertEqual(opt["jmin"], 1)
        self.assertEqual(opt["jmax"], 3)
        self.assertNotIn("s1", opt)
        self.assertNotIn("s2", opt)

        # Inverted Jmin/Jmax swapped safely
        with self.assertLogs(awg.log.name, "WARNING"):
            opt_inv = awg.amnezia_option({"Jc": "2", "Jmin": "50", "Jmax": "10"})
        self.assertEqual((opt_inv["jmin"], opt_inv["jmax"]), (10, 50))

    def test_stale_dir_cleanup_one_hour_ttl_and_tunnel_attrs(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_awg_sweep_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        old_dir = tmp / "mihomo-awg-99991"
        fresh_dir = tmp / "mihomo-awg-99992"
        old_dir.mkdir()
        fresh_dir.mkdir()
        old_mtime = time.time() - 7200  # 2h ago (> 1h)
        os.utime(old_dir, (old_mtime, old_mtime))

        t = awg.AmneziaWGTunnel(parse_proxy_url(PROTON_CONF), runtime_dir=tmp)
        self.assertEqual(t.engine, "mihomo")
        self.assertEqual(t.bind_interface_used, "")
        t._sweep_stale_configs()
        self.assertFalse(old_dir.exists())
        self.assertTrue(fresh_dir.exists())

    def test_mihomo_tunnel_start_cancellation_cleans_process_and_config(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_mihomo_cancel_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        fake_exe = tmp / awg.EXE
        fake_exe.write_bytes(b"fake")

        class HangingProc:
            def __init__(self):
                self.returncode = None
                self.terminated = False
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_eof()

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        srv = parse_proxy_url(PROTON_CONF)
        tunnel = awg.AmneziaWGTunnel(srv, runtime_dir=tmp, exe=str(fake_exe), bind_interface="", timeout=5.0)

        async def scenario():
            proc = HangingProc()

            async def fake_spawn(*args, **kwargs):
                return proc

            async def cancel_on_port(*args, **kwargs):
                raise asyncio.CancelledError()

            with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_spawn), \
                 mock.patch.object(awg, "_port_accepts", side_effect=cancel_on_port):
                with self.assertRaises(asyncio.CancelledError):
                    await tunnel.start()
            self.assertTrue(proc.terminated)
            self.assertFalse(tunnel.config_path.exists())
            self.assertFalse(tunnel.work_dir.exists())

        asyncio.run(scenario())

    def test_mihomo_accepts_hardened_proton_and_hostname_configs(self):
        exe = awg.find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен")
        proton = parse_proxy_url(PROTON_CONF)
        proton.address = "wg.example.com"
        cfg = awg.build_mihomo_config(proton, 41009, resolved_ips=["198.51.100.10", "198.51.100.20"])
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "c.yaml"
            p.write_text(json.dumps(cfg), encoding="utf-8")
            r = subprocess.run(
                [str(exe), "-t", "-d", tmp, "-f", str(p)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=0x08000000 if sys.platform == "win32" else 0,
            )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class WireproxyConfigAndBackendTest(unittest.TestCase):
    def test_build_wireproxy_config(self):
        srv = parse_proxy_url(FULL_AWG_CONF)
        text = awg_backends.build_wireproxy_config(srv, 42123)
        self.assertIn("[Interface]", text)
        self.assertIn("MTU = 1280", text)
        self.assertIn("DNS = 1.1.1.1", text)
        self.assertNotIn("2606:4700", text)  # IPv6 DNS dropped on IPv4-only local_address
        self.assertIn("S1 = 89", text)
        self.assertIn("I1 = <b 0x504f5354><rc 8><t>", text)
        self.assertIn("[Peer]", text)
        self.assertIn("PersistentKeepalive = 25", text)
        self.assertIn("[Socks5]\nBindAddress = 127.0.0.1:42123", text)

    def test_build_wireproxy_config_brackets_ipv6_and_rejects_ini_injection(self):
        srv_v6 = AmneziaWGServer(
            address="2001:db8::1", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32", "fd00::2/128"], dns=["1.1.1.1"],
        )
        text = awg_backends.build_wireproxy_config(srv_v6, 42124)
        self.assertIn("Endpoint = [2001:db8::1]:51820", text)

        srv_bad = parse_proxy_url(FULL_AWG_CONF)
        srv_bad.awg["I1"] = "<r 8>\n[TCPClientTunnel]\nBindAddress = 0.0.0.0:9999"
        with self.assertRaises(ValueError):
            awg_backends.build_wireproxy_config(srv_bad, 42125)

    def test_awg_wireproxy_start_cancellation_and_stale_conf_sweep(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_wp_cancel_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        fake_exe = tmp / awg_backends.WIREPROXY_EXE
        fake_exe.write_bytes(b"fake")

        # Stale wireproxy.conf older than 2*timeout is deleted even if dir is < 1h old
        stale_dir = tmp / "awg-wireproxy-111-222"
        stale_dir.mkdir()
        stale_cfg = stale_dir / "wireproxy.conf"
        stale_cfg.write_text("PrivateKey = secret\n", encoding="utf-8")
        old_t = time.time() - 100
        os.utime(stale_cfg, (old_t, old_t))

        class HangingProc:
            def __init__(self):
                self.returncode = None
                self.terminated = False
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_eof()

            def terminate(self):
                self.terminated = True
                self.returncode = 0

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        srv = parse_proxy_url(FULL_AWG_CONF)
        backend = awg_backends.AwgWireproxyBackend(srv, runtime_dir=tmp, exe=str(fake_exe), timeout=2.0)

        async def scenario():
            proc = HangingProc()

            async def fake_spawn(*args, **kwargs):
                return proc

            async def cancel_on_port(*args, **kwargs):
                raise asyncio.CancelledError()

            with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_spawn), \
                 mock.patch.object(awg_backends, "_port_accepts", side_effect=cancel_on_port):
                with self.assertRaises(asyncio.CancelledError):
                    await backend.start()
            self.assertTrue(proc.terminated)
            self.assertFalse(backend.config_path.exists())
            self.assertFalse(backend.work_dir.exists())
            self.assertFalse(stale_cfg.exists())

        asyncio.run(scenario())

    def test_awg_wireproxy_backend_lifecycle_cleans_secrets(self):
        tmp = Path(tempfile.mkdtemp(prefix="v2s_wp_life_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        fake_exe = tmp / awg_backends.WIREPROXY_EXE
        fake_exe.write_bytes(b"fake")

        class FakeProc:
            def __init__(self):
                self.returncode = None
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_eof()

            def terminate(self):
                self.returncode = 0

            def kill(self):
                self.returncode = -9

            async def wait(self):
                return self.returncode

        srv = parse_proxy_url(FULL_AWG_CONF)
        backend = awg_backends.AwgWireproxyBackend(srv, runtime_dir=tmp, exe=str(fake_exe), timeout=2.0)

        async def scenario():
            proc = FakeProc()
            seen_cfg: dict[str, str] = {}

            async def fake_spawn(*args, **kwargs):
                cfg_file = Path(args[2])
                seen_cfg["content"] = cfg_file.read_text(encoding="utf-8")
                return proc

            with mock.patch.object(asyncio, "create_subprocess_exec", side_effect=fake_spawn), \
                 mock.patch.object(awg_backends, "_port_accepts", return_value=True):
                port = await backend.start()
            self.assertEqual(backend.engine, "awg-wireproxy")
            self.assertEqual(backend.local_port, port)
            self.assertEqual(srv.local_socks_port, port)
            self.assertIn(PRIV, seen_cfg["content"])
            # Config with private key must be deleted right after port opens
            self.assertFalse(backend.config_path.exists())
            work_dir = backend.work_dir
            self.assertTrue(work_dir.exists())
            await backend.stop()
            self.assertFalse(work_dir.exists())
            self.assertTrue(backend.done())

        asyncio.run(scenario())


class XrayNativeConfigBuilderTest(unittest.TestCase):
    def test_xray_native_outbound_direct_and_bridge(self):
        proton = parse_proxy_url(PROTON_CONF)
        cfg = AppConfig(server=proton, listen_host="127.0.0.1", listen_port=19101, send_through="192.168.1.55")
        data = build_xray_config(cfg, awg_engine="xray-native")
        out = data["outbounds"][0]
        self.assertEqual(out["protocol"], "wireguard")
        self.assertEqual(out["sendThrough"], "192.168.1.55")
        self.assertTrue(out["settings"]["noKernelTun"])
        self.assertEqual(out["settings"]["mtu"], 1280)
        self.assertEqual(out["settings"]["domainStrategy"], "ForceIPv4")
        self.assertEqual(out["settings"]["peers"][0]["keepAlive"], 25)
        self.assertEqual(data["dns"], {"servers": ["10.2.0.1"], "queryStrategy": "UseIPv4"})
        fm = out["streamSettings"]["finalmask"]["udp"]
        self.assertEqual(fm[0]["type"], "noise")
        self.assertEqual(len(fm[0]["settings"]["noise"]), 3)  # Jc = 3

        # Dual-stack IPv6 endpoint + hostname DNS localhost rule
        srv_v6 = AmneziaWGServer(
            address="2001:db8::9", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32", "fd00::2/128"], dns=["2606:4700:4700::1111", "1.1.1.1"],
            awg={"Jc": "2", "Jmin": "1", "Jmax": "3"},
        )
        data_v6 = build_xray_config(AppConfig(server=srv_v6, listen_port=19104), awg_engine="xray-native")
        out_v6 = data_v6["outbounds"][0]
        self.assertEqual(out_v6["settings"]["domainStrategy"], "ForceIP")
        self.assertEqual(out_v6["settings"]["peers"][0]["endpoint"], "[2001:db8::9]:51820")
        self.assertEqual(data_v6["dns"]["queryStrategy"], "UseIP")
        self.assertEqual(data_v6["dns"]["servers"], ["2606:4700:4700::1111", "1.1.1.1"])

        srv_host = parse_proxy_url(PROTON_CONF)
        srv_host.address = "wg.example.com"
        srv_host.dns = ["2a07:b944::2:1"]  # IPv6 DNS dropped on IPv4-only -> fallback 1.1.1.1/8.8.8.8
        data_host = build_xray_config(AppConfig(server=srv_host, listen_port=19105), awg_engine="xray-native")
        self.assertEqual(
            data_host["dns"],
            {
                "servers": [
                    {"address": "localhost", "domains": ["full:wg.example.com"]},
                    "1.1.1.1",
                    "8.8.8.8",
                ],
                "queryStrategy": "UseIPv4",
            },
        )

        # With via bridge -> dialerProxy = bridge-hop and bridge outbound added
        cfg_via = AppConfig(server=proton, listen_host="127.0.0.1", listen_port=19102, bridge_via="127.0.0.1:2081")
        cfg_via.extra["awg_engine"] = "xray-native"  # picked up without kwarg (as XrayProcess does!)
        data_via = build_xray_config(cfg_via)
        out_via = data_via["outbounds"][0]
        self.assertEqual(out_via["protocol"], "wireguard")
        self.assertNotIn("sendThrough", out_via)
        self.assertEqual(out_via["streamSettings"]["sockopt"]["dialerProxy"], "bridge-hop")
        self.assertTrue(any(o.get("tag") == "bridge-hop" for o in data_via["outbounds"]))

    def test_xray_native_rejects_incompatible_and_external_keeps_socks(self):
        full_awg = parse_proxy_url(FULL_AWG_CONF)
        cfg = AppConfig(server=full_awg, listen_host="127.0.0.1", listen_port=19103)
        with self.assertRaises(ValueError):
            build_xray_config(cfg, awg_engine="xray-native")

        # External backend (mihomo / awg-wireproxy) keeps socks upstream untouched
        full_awg.local_socks_port = 43210
        for eng in ("", "mihomo", "awg-wireproxy"):
            data = build_xray_config(cfg, awg_engine=eng)
            self.assertEqual(data["outbounds"][0]["protocol"], "socks")
            self.assertEqual(data["outbounds"][0]["settings"]["servers"][0]["port"], 43210)

    def test_xray_exe_accepts_native_awg_configs(self):
        try:
            xray_exe = find_xray()
        except FileNotFoundError:
            self.skipTest("xray.exe не установлен")

        proton = parse_proxy_url(PROTON_CONF)
        proton_host = parse_proxy_url(PROTON_CONF)
        proton_host.address = "wg.example.com"
        proton_v6 = AmneziaWGServer(
            address="2001:db8::9", port=51820, secret_key=PRIV, peer_public_key=PUB,
            local_address=["10.2.0.2/32", "fd00::2/128"], dns=["1.1.1.1"],
            awg={"Jc": "2", "Jmin": "1", "Jmax": "3"},
        )
        configs = [
            ("direct", AppConfig(server=proton, listen_host="127.0.0.1", listen_port=19110, send_through="none")),
            ("bridge", AppConfig(server=proton, listen_host="127.0.0.1", listen_port=19111, bridge_via="127.0.0.1:2081")),
            ("hostname", AppConfig(server=proton_host, listen_host="127.0.0.1", listen_port=19112, send_through="none")),
            ("ipv6", AppConfig(server=proton_v6, listen_host="127.0.0.1", listen_port=19113, send_through="none")),
        ]
        for label, app_cfg in configs:
            data = build_xray_config(app_cfg, awg_engine="xray-native")
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
                json.dump(data, f)
                cfg_path = Path(f.name)
            try:
                r = subprocess.run(
                    [str(xray_exe), "run", "-test", "-c", str(cfg_path)],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
                    creationflags=0x08000000 if sys.platform == "win32" else 0,
                )
                self.assertEqual(r.returncode, 0, f"{label}: {r.stdout}\n{r.stderr}")
            finally:
                cfg_path.unlink(missing_ok=True)


class MainEngineSelectionAndFallbackTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_main_awg_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        _touch_bins(self.tmp, mihomo=True, xray=True, wireproxy=True)

    def test_cli_flags_and_raw_config_options(self):
        parser = app_main.build_parser()
        args = parser.parse_args(["--awg-engine", "xray-native", "--tun-bypass", "--bind-interface", "Wi-Fi"])
        cfg = AppConfig(server=parse_proxy_url(PROTON_CONF))
        app_main._apply_awg_options(cfg, args=args, raw_cfg={})
        self.assertEqual(cfg.extra["awg_engine"], "xray-native")
        self.assertTrue(cfg.extra["tun_bypass"])
        self.assertEqual(cfg.extra["bind_interface"], "Wi-Fi")

        cfg2 = AppConfig(server=parse_proxy_url(PROTON_CONF))
        app_main._apply_awg_options(
            cfg2, args=None, raw_cfg={"awg_engine": "mihomo", "system_tun_mode": "direct"},
        )
        self.assertEqual(cfg2.extra["awg_engine"], "mihomo")
        self.assertTrue(cfg2.extra["tun_bypass"])

    def test_auto_fallback_mihomo_to_xray_native_and_stdout_marker(self):
        proton = parse_proxy_url(PROTON_CONF)
        cfg = AppConfig(server=proton)
        cfg.extra["awg_engine"] = "auto"

        started: list[str] = []

        class FailingMihomo(awg_backends.AwgBackend):
            engine = "mihomo"
            async def start(self) -> int:
                started.append("mihomo")
                raise awg.AmneziaWGError("mihomo crashed")
            async def stop(self) -> None:
                pass

        def fake_create(eng, srv, **kw):
            if eng == "mihomo":
                return FailingMihomo(srv)
            started.append(eng)
            return awg_backends.XrayNativeBackend(srv)

        buf = io.StringIO()
        with mock.patch.object(awg_backends, "create_backend", side_effect=fake_create), \
             contextlib.redirect_stdout(buf):
            backend = asyncio.run(app_main.start_awg_backend(cfg, base_dir=self.tmp))

        self.assertEqual(started, ["mihomo", "xray-native"])
        self.assertEqual(backend.engine, "xray-native")
        self.assertTrue(backend.is_in_process)
        self.assertEqual(cfg.extra["awg_engine"], "xray-native")
        self.assertIn("AWG_ENGINE=xray-native", buf.getvalue())

    def test_tun_bypass_passes_bind_auto_to_mihomo_and_does_not_block_wireproxy(self):
        full_awg = parse_proxy_url(FULL_AWG_CONF)
        cfg = AppConfig(server=full_awg)
        cfg.extra["awg_engine"] = "mihomo"
        cfg.extra["tun_bypass"] = True

        captured_bind: list[str | None] = []

        class OkBackend(awg_backends.AwgBackend):
            def __init__(self, srv, eng):
                super().__init__(srv)
                self.engine = eng
            async def start(self) -> int:
                self.local_port = 44556
                return 44556
            async def stop(self) -> None:
                pass

        def fake_create(eng, srv, **kw):
            captured_bind.append(kw.get("bind_interface"))
            return OkBackend(srv, eng)

        buf = io.StringIO()
        with mock.patch.object(awg, "physical_interface") as phys_mock, \
             mock.patch.object(awg_backends, "create_backend", side_effect=fake_create), \
             contextlib.redirect_stdout(buf):
            backend = asyncio.run(app_main.start_awg_backend(cfg, base_dir=self.tmp))

        # No duplicate pre-call to physical_interface(); mihomo gets BIND_AUTO directly
        phys_mock.assert_not_called()
        self.assertEqual(captured_bind, [awg.BIND_AUTO])
        self.assertEqual(backend.engine, "mihomo")
        self.assertIn("AWG_ENGINE=mihomo", buf.getvalue())

        # tun_bypass=True must NOT reject awg-wireproxy (System TUN excludes awg-wireproxy.exe by process name)
        cfg_wp = AppConfig(server=full_awg)
        cfg_wp.extra["awg_engine"] = "awg-wireproxy"
        cfg_wp.extra["tun_bypass"] = True
        captured_bind.clear()
        buf_wp = io.StringIO()
        with mock.patch.object(awg_backends, "create_backend", side_effect=fake_create), \
             contextlib.redirect_stdout(buf_wp):
            backend_wp = asyncio.run(app_main.start_awg_backend(cfg_wp, base_dir=self.tmp))
        self.assertEqual(backend_wp.engine, "awg-wireproxy")
        self.assertEqual(captured_bind, [None])
        self.assertIn("AWG_ENGINE=awg-wireproxy", buf_wp.getvalue())

        # Explicit user bind_interface MUST still reject awg-wireproxy
        cfg_wp_explicit = AppConfig(server=full_awg)
        cfg_wp_explicit.extra["awg_engine"] = "awg-wireproxy"
        cfg_wp_explicit.extra["bind_interface"] = "Ethernet"
        with self.assertRaises(awg.AmneziaWGError):
            asyncio.run(app_main.start_awg_backend(cfg_wp_explicit, base_dir=self.tmp))

    def test_explicit_engine_does_not_silently_fallback(self):
        proton = parse_proxy_url(PROTON_CONF)
        cfg = AppConfig(server=proton)
        cfg.extra["awg_engine"] = "mihomo"

        class FailingMihomo(awg_backends.AwgBackend):
            engine = "mihomo"
            async def start(self) -> int:
                raise awg.AmneziaWGError("mihomo failed")
            async def stop(self) -> None:
                pass

        with mock.patch.object(awg_backends, "create_backend", side_effect=lambda eng, srv, **kw: FailingMihomo(srv)):
            with self.assertRaises(awg.AmneziaWGError):
                asyncio.run(app_main.start_awg_backend(cfg, base_dir=self.tmp))


class GetAwgWireproxyToolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_get_wp_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_pick_asset_and_parse_checksums(self):
        release = {
            "tag_name": "v2.1.0",
            "assets": [
                {"name": "awg-wireproxy_2.1.0_linux_amd64.tar.gz", "browser_download_url": "https://x/linux"},
                {"name": "awg-wireproxy_2.1.0_windows_amd64.zip", "browser_download_url": "https://x/win.zip"},
                {"name": "checksums.txt", "browser_download_url": "https://x/checksums.txt"},
            ],
        }
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(get_awg_wireproxy, "_arch_tokens", return_value=("amd64", "x86_64", "x64")):
            asset, csum = get_awg_wireproxy.pick_asset(release)
        self.assertEqual(asset["name"], "awg-wireproxy_2.1.0_windows_amd64.zip")
        self.assertEqual(csum["name"], "checksums.txt")

        digest = "a" * 64
        txt = f"{'b'*64}  awg-wireproxy_2.1.0_linux_amd64.tar.gz\n{digest}  awg-wireproxy_2.1.0_windows_amd64.zip\n"
        self.assertEqual(get_awg_wireproxy.parse_checksums(txt, "awg-wireproxy_2.1.0_windows_amd64.zip"), digest)

    def test_install_verifies_sha256_and_check_flag(self):
        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, "w") as zf:
            zf.writestr("awg-wireproxy.exe", b"MZ-fake-awg-wireproxy-binary")
        zip_bytes = zbuf.getvalue()
        good_sha = hashlib.sha256(zip_bytes).hexdigest()

        release = {
            "tag_name": "v2.1.0",
            "assets": [
                {
                    "name": "awg-wireproxy_2.1.0_windows_amd64.zip",
                    "browser_download_url": "https://example.invalid/win.zip",
                    "digest": f"sha256:{good_sha}",
                }
            ],
        }

        def fake_fetch(url, timeout=60.0):
            if "api.github.com" in url:
                return json.dumps(release).encode("utf-8")
            return zip_bytes

        # Before install: --check returns 1
        self.assertEqual(get_awg_wireproxy.main(["--check", "--dest", str(self.tmp)]), 1)

        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(get_awg_wireproxy, "_arch_tokens", return_value=("amd64", "x86_64", "x64")), \
             mock.patch.object(get_awg_wireproxy, "fetch", side_effect=fake_fetch):
            installed = get_awg_wireproxy.install(dest=self.tmp)
        self.assertTrue(installed.is_file())
        self.assertEqual(installed.read_bytes(), b"MZ-fake-awg-wireproxy-binary")
        self.assertEqual(get_awg_wireproxy.main(["--check", "--dest", str(self.tmp)]), 0)

        # Bad SHA-256 raises DownloadError
        release["assets"][0]["digest"] = "sha256:" + ("0" * 64)
        with mock.patch.object(sys, "platform", "win32"), \
             mock.patch.object(get_awg_wireproxy, "_arch_tokens", return_value=("amd64", "x86_64", "x64")), \
             mock.patch.object(get_awg_wireproxy, "fetch", side_effect=fake_fetch):
            with self.assertRaises(get_awg_wireproxy.DownloadError):
                get_awg_wireproxy.install(dest=self.tmp)


if __name__ == "__main__":
    unittest.main()
