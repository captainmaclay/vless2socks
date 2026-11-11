"""AmneziaWG напрямую через физический интерфейс (настройка awg_bind_interface, по умолчанию выключена).

Конфиг mihomo с / без `interface-name`, via (мост) + настройка, разбор вывода PowerShell (виртуальные и физические
адаптеры), ошибка "нет физического интерфейса", приватные копии цепочек (chain_awg). mihomo не запускается.
"""

import asyncio
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from vless2socks import amneziawg as awg
from vless2socks import chain_awg
from vless2socks.url import parse_proxy_url

PRIV = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="
AWG_CONF = f"""[Interface]
PrivateKey = {PRIV}
Address = 10.8.1.2/32
Jc = 4
Jmin = 10
Jmax = 50
S1 = 89
S2 = 34
H1 = 1
H2 = 2
H3 = 3
H4 = 4

[Peer]
PublicKey = {PUB}
AllowedIPs = 0.0.0.0/0
Endpoint = 203.0.113.7:51820
"""
WIFI = "Беспроводная сеть"

#: Вывод _PS_QUERY на машине с Happ (happ-xray держит 0.0.0.0/0 с метрикой 0), нашим v2s-apps и Wi-Fi
NETINFO = json.dumps({
    "routes": [
        {"ifIndex": 45, "InterfaceAlias": "happ-xray", "RouteMetric": 0, "InterfaceMetric": None},
        {"ifIndex": 15, "InterfaceAlias": WIFI, "RouteMetric": 0, "InterfaceMetric": 30},
    ],
    "adapters": [
        {"Name": "vEthernet (FSE HostVnic)", "InterfaceDescription": "Hyper-V Virtual Ethernet Container Adapter",
         "Status": "Up", "ifIndex": 41, "Virtual": True, "HardwareInterface": False},
        {"Name": "Local Area Connection 3", "InterfaceDescription": "Wintun Userspace Tunnel #3",
         "Status": "Disconnected", "ifIndex": 23, "Virtual": True, "HardwareInterface": False},
        {"Name": "OpenVPN TAP-Windows6", "InterfaceDescription": "TAP-Windows Adapter V9", "Status": "Disconnected",
         "ifIndex": 18, "Virtual": True, "HardwareInterface": False},
        {"Name": "v2s-apps", "InterfaceDescription": "Meta Tunnel", "Status": "Up", "ifIndex": 17,
         "Virtual": True, "HardwareInterface": False},
        {"Name": WIFI, "InterfaceDescription": "RZ616 Wi-Fi 6E 160MHz", "Status": "Up", "ifIndex": 15,
         "Virtual": False, "HardwareInterface": True},
        {"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel", "Status": "Up", "ifIndex": 45,
         "Virtual": True, "HardwareInterface": False},
    ],
}, ensure_ascii=False)


def server():
    return parse_proxy_url(AWG_CONF)


def query_of(text):
    return lambda: awg.parse_netinfo(text)


class ConfigTest(unittest.TestCase):
    def test_off_by_default_no_interface(self):
        proxy = awg.build_mihomo_config(server(), 40001)["proxies"][0]
        self.assertNotIn("interface-name", proxy)
        self.assertEqual(awg.resolve_bind_interface(""), "")
        self.assertEqual(awg.resolve_bind_interface("off"), "")

    def test_default_setting_is_off(self):
        import settings_manager
        self.assertEqual(settings_manager.DEFAULT_SETTINGS[awg.BIND_SETTING], "")

    def test_interface_binds_awg_proxy(self):
        cfg = awg.build_mihomo_config(server(), 40001, interface=WIFI)
        self.assertEqual(len(cfg["proxies"]), 1)
        self.assertEqual(cfg["proxies"][0]["interface-name"], WIFI)
        self.assertEqual(cfg["rules"], ["MATCH,awg"])

    def test_via_wins_no_binding(self):
        cfg = awg.build_mihomo_config(server(), 40001, via="127.0.0.1:2003", interface=WIFI)
        proxy = cfg["proxies"][0]
        self.assertEqual(proxy["dialer-proxy"], awg.BRIDGE_PROXY_NAME)
        for p in cfg["proxies"]:
            self.assertNotIn("interface-name", p)          # локальный SOCKS на 127.0.0.1 не через Wi-Fi


class DetectionTest(unittest.TestCase):
    def setUp(self):
        awg.invalidate_interface_cache()
        self.addCleanup(awg.invalidate_interface_cache)

    def test_parse_and_pick_skips_tun(self):
        adapters, routes = awg.parse_netinfo("﻿" + NETINFO)
        self.assertEqual(len(adapters), 6)
        self.assertEqual(len(routes), 2)
        self.assertEqual(awg.pick_physical(adapters, routes), WIFI)

    def test_virtual_classification(self):
        adapters, _ = awg.parse_netinfo(NETINFO)
        virt = {a["Name"]: awg.is_virtual_adapter(a) for a in adapters}
        self.assertFalse(virt[WIFI])
        self.assertTrue(all(v for name, v in virt.items() if name != WIFI))
        # Без флагов Virtual/HardwareInterface - по имени и описанию
        self.assertTrue(awg.is_virtual_adapter({"Name": "v2s-apps"}))
        self.assertTrue(awg.is_virtual_adapter({"Name": "x", "InterfaceDescription": "WireGuard Tunnel"}))
        self.assertFalse(awg.is_virtual_adapter({"Name": "Ethernet", "InterfaceDescription": "Realtek PCIe GbE"}))

    def test_lowest_metric_physical(self):
        text = json.dumps({
            "routes": [{"ifIndex": 2, "RouteMetric": 0, "InterfaceMetric": 50},
                       {"ifIndex": 3, "RouteMetric": 0, "InterfaceMetric": 25}],
            "adapters": [{"Name": "Wi-Fi", "InterfaceDescription": "Intel AX211", "Status": "Up", "ifIndex": 2},
                         {"Name": "Ethernet", "InterfaceDescription": "Realtek PCIe GbE", "Status": "Up",
                          "ifIndex": 3}]})
        self.assertEqual(awg.pick_physical(*awg.parse_netinfo(text)), "Ethernet")

    def test_fallback_physical_adapter_without_route(self):
        # Единственный маршрут по умолчанию - через VPN; физический адаптер поднят
        text = json.dumps({
            "routes": {"ifIndex": 45, "RouteMetric": 0},      # PowerShell отдаёт одиночный объект без массива
            "adapters": [{"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel", "Status": "Up", "ifIndex": 45},
                         {"Name": "Ethernet", "InterfaceDescription": "Realtek", "Status": "Up", "ifIndex": 3,
                          "Virtual": False, "HardwareInterface": True}]})
        self.assertEqual(awg.pick_physical(*awg.parse_netinfo(text)), "Ethernet")

    def test_garbage_and_only_virtual(self):
        self.assertEqual(awg.parse_netinfo(""), ([], []))
        self.assertEqual(awg.parse_netinfo("not json"), ([], []))
        only_vpn = json.dumps({"routes": [{"ifIndex": 45}], "adapters": [
            {"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel", "Status": "Up", "ifIndex": 45},
            {"Name": WIFI, "InterfaceDescription": "RZ616 Wi-Fi", "Status": "Disconnected", "ifIndex": 15}]})
        self.assertEqual(awg.pick_physical(*awg.parse_netinfo(only_vpn)), "")

    def test_auto_resolves_and_caches(self):
        calls = []

        def q():
            calls.append(1)
            return awg.parse_netinfo(NETINFO)
        self.assertEqual(awg.resolve_bind_interface("auto-physical", query=q), WIFI)
        self.assertEqual(awg.resolve_bind_interface("auto-physical", query=q), WIFI)
        self.assertEqual(len(calls), 1)                                 # второй раз из кэша
        awg.invalidate_interface_cache()                                # адаптер пропал -> опрос заново
        self.assertEqual(awg.resolve_bind_interface("auto", query=q), WIFI)
        self.assertEqual(len(calls), 2)

    def test_no_physical_interface_is_an_error(self):
        only_vpn = json.dumps({"routes": [{"ifIndex": 45}], "adapters": [
            {"Name": "happ-xray", "InterfaceDescription": "Happ Tunnel", "Status": "Up", "ifIndex": 45}]})
        with self.assertLogs(awg.log.name, "WARNING"):
            with self.assertRaises(awg.AmneziaWGError) as err:
                awg.resolve_bind_interface("auto-physical", query=query_of(only_vpn))
        self.assertIn("нет физического интерфейса для AWG", str(err.exception))

    def test_explicit_alias(self):
        q = query_of(NETINFO)
        self.assertEqual(awg.resolve_bind_interface(WIFI, query=q), WIFI)
        with self.assertRaises(awg.AmneziaWGError):
            awg.resolve_bind_interface("Ethernet 9", query=q)          # нет такого
        # Опрос не удался - явное имя берётся как есть
        self.assertEqual(awg.resolve_bind_interface("Ethernet", query=lambda: ([], [])), "Ethernet")

    def test_not_windows_is_noop(self):
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(awg.resolve_bind_interface("auto-physical"), "")
            self.assertEqual(awg.physical_interface(), "")

    def test_setting_read(self):
        import settings_manager
        with mock.patch.object(settings_manager, "get_setting", return_value=" auto-physical "):
            self.assertEqual(awg.bind_setting(), "auto-physical")


class TunnelTest(unittest.TestCase):
    """AmneziaWGTunnel.start: настройка применяется только без моста; нет интерфейса - AmneziaWGError до mihomo."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_awg_bind_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _start(self, tunnel):
        async def fake_exec(*args, **kw):
            raise OSError("no exec in tests")
        with mock.patch.object(asyncio, "create_subprocess_exec", fake_exec):
            with self.assertRaises(awg.AmneziaWGError):
                asyncio.run(tunnel.start())

    def test_no_interface_fails_before_mihomo(self):
        t = awg.AmneziaWGTunnel(server(), runtime_dir=self.tmp, exe="mihomo.exe", bind_interface="auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface",
                               side_effect=awg.AmneziaWGError(awg.NO_PHYSICAL)) as res, \
             mock.patch.object(asyncio, "create_subprocess_exec") as ex:
            with self.assertRaises(awg.AmneziaWGError) as err:
                asyncio.run(t.start())
        res.assert_called_once_with("auto-physical")
        ex.assert_not_called()
        self.assertIn(awg.NO_PHYSICAL, str(err.exception))

    def test_interface_written_to_config(self):
        written = {}
        real_build = awg.build_mihomo_config

        def spy(*a, **kw):
            cfg = real_build(*a, **kw)
            written.update(cfg)
            return cfg
        t = awg.AmneziaWGTunnel(server(), runtime_dir=self.tmp, exe="mihomo.exe", bind_interface="auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface", return_value=WIFI), \
             mock.patch.object(awg, "build_mihomo_config", side_effect=spy):
            self._start(t)
        self.assertEqual(t.interface, WIFI)
        self.assertEqual(written["proxies"][0]["interface-name"], WIFI)

    def test_via_skips_resolution(self):
        t = awg.AmneziaWGTunnel(server(), runtime_dir=self.tmp, exe="mihomo.exe", via="127.0.0.1:2003",
                                bind_interface="auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface") as res:
            self._start(t)
        res.assert_not_called()
        self.assertEqual(t.interface, "")

    def test_problems_filter(self):
        lines = ['time=1 level=info msg="Start"', 'time=2 level=warning msg="dial udp: timeout"',
                 'time=3 level=error msg="handshake"']
        self.assertEqual(len(awg.mihomo_problems(lines)), 2)


class FakeProc:
    def __init__(self, pid=1):
        self.pid = pid
        self.code = None
        self.terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = 0

    def wait(self, timeout=None):
        return self.code

    def kill(self):
        self.code = -9


class PrivateCopyTest(unittest.TestCase):
    """chain_awg.PrivateAWG тоже слушается настройки: с мостом не привязывается, без моста - к интерфейсу."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_chain_awg_bind_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def popen(self, args, **kw):
        self.proc = FakeProc(pid=778)
        return self.proc

    def make(self, bind):
        return chain_awg.PrivateAWG(self.tmp / "chain-1", "2-0", exe=Path("mihomo.exe"), popen=self.popen,
                                    port_open=lambda port: False, sleep=lambda s: None, bind_interface=bind)

    def url(self):
        return f"amneziawg://{PRIV}:{PUB}@203.0.113.8:51820?address=10.8.1.2/32&jc=4&jmin=10&jmax=50#awg"

    def cfg(self, p):
        return json.loads((p.dir / "config.yaml").read_text(encoding="utf-8"))

    def test_bridge_no_binding(self):
        p = self.make("auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface") as res:
            p.launch(self.url(), 2000, 25011)
        res.assert_not_called()
        proxy = self.cfg(p)["proxies"][0]
        self.assertEqual(proxy["dialer-proxy"], "bridge-hop")
        self.assertNotIn("interface-name", proxy)
        p.stop()

    def test_direct_binds_interface(self):
        p = self.make("auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface", return_value=WIFI):
            p.launch(self.url(), 0, 25012)
        proxy = self.cfg(p)["proxies"][0]
        self.assertEqual(proxy["interface-name"], WIFI)
        self.assertNotIn("dialer-proxy", proxy)
        p.stop()

    def test_direct_no_interface_error(self):
        p = self.make("auto-physical")
        with mock.patch.object(awg, "resolve_bind_interface", side_effect=awg.AmneziaWGError(awg.NO_PHYSICAL)):
            with self.assertRaises(chain_awg.PrivateAWGError) as err:
                p.launch(self.url(), 0, 25013)
        self.assertIn(awg.NO_PHYSICAL, str(err.exception))
        self.assertNotIn(PRIV, str(err.exception))
        self.assertFalse((p.dir / "config.yaml").exists())

    def test_failed_start_logs_mihomo_problems(self):
        p = self.make("")
        p.launch(self.url(), 2000, 25014)
        (p.dir / "mihomo.log").write_text('time=1 level=error msg="dial bridge-hop: refused"\n', encoding="utf-8")
        self.proc.code = 1
        with self.assertLogs(chain_awg.log.name, "WARNING") as logs:
            with self.assertRaises(chain_awg.PrivateAWGError):
                p.wait(timeout=1)
        self.assertIn("refused", "\n".join(logs.output))
        self.assertFalse(p.dir.exists())


if __name__ == "__main__":
    unittest.main()
