"""AmneziaWG: разбор .conf / ссылок, конфиг mihomo и xray, туннель, GUI."""

import asyncio
import unittest
from pathlib import Path
from unittest import mock

from vless2socks.backend import XRAY, resolve_backend
from vless2socks.config import AppConfig
from vless2socks.url import (
    AmneziaWGServer,
    WireGuardServer,
    parse_amneziawg_url,
    parse_awg_text,
    parse_proxy_url,
    parse_wireguard_conf,
    server_from_mapping,
)
from vless2socks.xray.config_builder import build_xray_config

PRIV = "aGVsbG9oZWxsb2hlbGxvaGVsbG9oZWxsb2hlbGxvMTI="
PUB = "c2VydmVyc2VydmVyc2VydmVyc2VydmVyc2VydmVyMTI="

AWG_CONF = f"""[Interface]
PrivateKey = {PRIV}
Address = 10.8.1.2/32
DNS = 1.1.1.1, 1.0.0.1
Jc = 4
Jmin = 10
Jmax = 50
S1 = 89
S2 = 34
H1 = 1234-1300
H2 = 2
H3 = 3
H4 = 4
I1 = <b 0x504f5354><rc 8><t>

[Peer]
PublicKey = {PUB}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = 203.0.113.7:4444
PersistentKeepalive = 25
"""


class AmneziaWGParseTest(unittest.TestCase):
    def test_conf_with_obfuscation_is_amneziawg(self):
        srv = parse_proxy_url(AWG_CONF)
        self.assertIsInstance(srv, AmneziaWGServer)
        self.assertEqual(srv.address, "203.0.113.7")
        self.assertEqual(srv.port, 4444)
        self.assertEqual(srv.awg["Jc"], "4")
        self.assertEqual(srv.awg["H1"], "1234-1300")
        self.assertEqual(srv.awg["I1"], "<b 0x504f5354><rc 8><t>")
        self.assertEqual(list(srv.awg)[:3], ["Jc", "Jmin", "Jmax"])  # канон и порядок

    def test_plain_wireguard_conf_stays_wireguard(self):
        plain = "\n".join(line for line in AWG_CONF.splitlines() if not line[:2] in ("Jc", "Jm", "S1", "S2", "H1", "H2", "H3", "H4", "I1"))
        srv = parse_wireguard_conf(plain)
        self.assertIs(type(srv), WireGuardServer)

    def test_url_round_trip(self):
        srv = parse_proxy_url(AWG_CONF)
        url = srv.to_url()
        self.assertTrue(url.startswith("amneziawg://203.0.113.7:4444/"))
        back = parse_proxy_url(url)
        self.assertIsInstance(back, AmneziaWGServer)
        self.assertEqual(back.awg, srv.awg)
        self.assertEqual(back.secret_key, PRIV)
        self.assertEqual(back.dns, ["1.1.1.1", "1.0.0.1"])
        self.assertIsInstance(server_from_mapping({"url": url}), AmneziaWGServer)
        self.assertIsInstance(parse_amneziawg_url("awg://" + url[len("amneziawg://"):]), AmneziaWGServer)

    def test_url_keeps_remark(self):
        srv = parse_proxy_url(AWG_CONF)
        srv.remark = "NL awg"
        back = parse_proxy_url(srv.to_url())
        self.assertEqual(back.remark, "NL awg")
        self.assertEqual(back.awg, srv.awg)

    def test_conf_export_has_obfuscation_in_interface(self):
        conf = parse_proxy_url(AWG_CONF).to_conf()
        iface, _, peer = conf.partition("[Peer]")
        self.assertIn("Jc = 4", iface)
        self.assertIn("I1 = <b 0x504f5354><rc 8><t>", iface)
        self.assertNotIn("Jc", peer)
        self.assertIsInstance(parse_proxy_url(conf), AmneziaWGServer)

    def test_awg_text_ignores_noise_and_case(self):
        params = parse_awg_text("# comment\njc = 3\n\nPrivateKey = x\nS1=15\nbogus = 1\n")
        self.assertEqual(params, {"Jc": "3", "S1": "15"})


class AmneziaWGEngineTest(unittest.TestCase):
    def _config(self, **kw):
        srv = parse_proxy_url(AWG_CONF)
        return AppConfig(server=srv, listen_host="127.0.0.1", listen_port=1099, **kw)

    def test_backend_is_xray(self):
        cfg = self._config()
        with mock.patch("vless2socks.backend._locate_xray", return_value=("xray.exe", "26.1")):
            choice = resolve_backend(cfg)
        self.assertEqual(choice.name, XRAY)
        self.assertIn("AmneziaWG", choice.reason)

    def test_xray_outbound_goes_to_mihomo_socks(self):
        cfg = self._config()
        cfg.server.local_socks_port = 45678
        data = build_xray_config(cfg)
        out = data["outbounds"][0]
        self.assertEqual(out["protocol"], "socks")
        self.assertEqual(out["settings"]["servers"][0], {"address": "127.0.0.1", "port": 45678})
        self.assertNotIn("sendThrough", out)  # с физического IP до 127.0.0.1 не достучаться
        self.assertNotIn("wireguard", [o["protocol"] for o in data["outbounds"]])

    def test_mihomo_dials_through_the_bridge(self):
        """08.11.2026: bridgeVia (the chain's bridge port, AmneziaWG as a node hop) -> dialer-proxy via a SOCKS5."""
        from vless2socks.amneziawg import BRIDGE_PROXY_NAME, AmneziaWGTunnel, build_mihomo_config
        plain = build_mihomo_config(parse_proxy_url(AWG_CONF), 40001)
        self.assertEqual(len(plain["proxies"]), 1)
        self.assertNotIn("dialer-proxy", plain["proxies"][0])
        data = build_mihomo_config(parse_proxy_url(AWG_CONF), 40001, via="127.0.0.1:2003")
        wg, hop = data["proxies"]
        self.assertEqual(wg["dialer-proxy"], BRIDGE_PROXY_NAME)
        self.assertEqual(hop, {"name": BRIDGE_PROXY_NAME, "type": "socks5", "server": "127.0.0.1", "port": 2003,
                               "udp": True})
        self.assertEqual(data["rules"], ["MATCH,proxy"] if wg["name"] == "proxy" else [f"MATCH,{wg['name']}"])
        self.assertEqual(wg["mtu"], 1240)
        self.assertEqual(AmneziaWGTunnel(parse_proxy_url(AWG_CONF), via=" 127.0.0.1:2003 ").via, "127.0.0.1:2003")

    def test_mihomo_chained_via_clamps_mtu_for_awg3_padding_and_s4(self):
        from vless2socks.amneziawg import (
            CHAINED_AWG_MAX_MTU,
            CHAINED_AWG_PADDED_MAX_MTU,
            build_mihomo_config,
        )
        # Direct (no via): keeps default 1280 / explicit 1360
        srv_direct = parse_proxy_url(AWG_CONF)
        self.assertEqual(build_mihomo_config(srv_direct, 40010)["proxies"][0]["mtu"], 1280)

        # Chained via without S4 / AWG3 transport padding: clamped to 1240
        srv_plain_chain = parse_proxy_url(AWG_CONF)
        srv_plain_chain.mtu = 1420
        self.assertEqual(
            build_mihomo_config(srv_plain_chain, 40011, via="127.0.0.1:2003")["proxies"][0]["mtu"],
            CHAINED_AWG_MAX_MTU,
        )

        # Explicit smaller MTU (< 1200) is respected
        srv_small = parse_proxy_url(AWG_CONF)
        srv_small.mtu = 1150
        self.assertEqual(build_mihomo_config(srv_small, 40012, via="127.0.0.1:2003")["proxies"][0]["mtu"], 1150)

        # Chained via with S4 > 0 or ContentPaddingAddition or RandomTrailers: clamped to 1200
        for extra_awg in (
            {"S4": "12"},
            {"ContentPaddingAddition": "0-64"},
            {"RandomTrailers": "on"},
        ):
            srv_pad = parse_proxy_url(AWG_CONF)
            srv_pad.mtu = 1280
            srv_pad.awg.update(extra_awg)
            self.assertEqual(
                build_mihomo_config(srv_pad, 40013, via="127.0.0.1:2003")["proxies"][0]["mtu"],
                CHAINED_AWG_PADDED_MAX_MTU,
                extra_awg,
            )

    def test_xray_config_requires_started_tunnel(self):
        with self.assertRaises(ValueError):
            build_xray_config(self._config())

    def test_mihomo_config(self):
        from vless2socks.amneziawg import build_mihomo_config
        data = build_mihomo_config(parse_proxy_url(AWG_CONF), 40001)
        self.assertEqual(data["socks-port"], 40001)
        self.assertEqual(data["bind-address"], "127.0.0.1")
        self.assertFalse(data["allow-lan"])
        proxy = data["proxies"][0]
        self.assertEqual(proxy["type"], "wireguard")
        self.assertTrue(proxy["udp"])
        self.assertEqual(proxy["ip"], "10.8.1.2")
        self.assertEqual((proxy["server"], proxy["port"]), ("203.0.113.7", 4444))
        opt = proxy["amnezia-wg-option"]
        self.assertEqual(opt["jc"], 4)
        self.assertEqual(opt["h1"], "1234-1300")  # диапазон остаётся строкой
        self.assertEqual(opt["i1"], "<b 0x504f5354><rc 8><t>")
        self.assertNotIn("version", opt)  # без ключей 3.x - legacy-реализация
        self.assertEqual(data["rules"], ["MATCH,awg"])

    def test_mihomo_awg3_options(self):
        from vless2socks.amneziawg import amnezia_option
        opt = amnezia_option({"S1": "12", "HeaderProtectionKey": "abc=", "RandomTrailers": "on", "RekeyAfterTime": "100-120"})
        self.assertEqual(opt["version"], 3)
        self.assertIs(opt["random-trailers"], True)
        self.assertEqual(opt["header-protection-key"], "abc=")
        self.assertEqual(opt["rekey-after-time"], "100-120")

    def test_mihomo_accepts_config(self):
        import json
        import subprocess
        import tempfile
        from vless2socks.amneziawg import build_mihomo_config, find_mihomo
        exe = find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен (python tools/get_mihomo.py)")
        with tempfile.TemporaryDirectory() as tmp:
            conf = Path(tmp) / "c.yaml"
            conf.write_text(json.dumps(build_mihomo_config(parse_proxy_url(AWG_CONF), 40002)), encoding="utf-8")
            r = subprocess.run([str(exe), "-t", "-d", tmp, "-f", str(conf)], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", creationflags=0x08000000)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class AmneziaWGTunnelTest(unittest.TestCase):
    """Живой запуск mihomo: SOCKS5 открывается и до рукопожатия с сервером."""

    def test_tunnel_starts_and_stops(self):
        from vless2socks.amneziawg import AmneziaWGTunnel, find_mihomo
        exe = find_mihomo()
        if not exe:
            self.skipTest("mihomo не установлен (python tools/get_mihomo.py)")

        async def scenario():
            srv = parse_proxy_url(AWG_CONF.replace("203.0.113.7:4444", "127.0.0.1:9"))
            tunnel = AmneziaWGTunnel(srv, exe=str(exe))
            port = await tunnel.start()
            try:
                self.assertEqual(srv.local_socks_port, port)
                self.assertFalse(tunnel.done())
                conf_path, work_dir = tunnel.config_path, tunnel.work_dir
                # mihomo уже прочитал конфиг: ключ не лежит на диске, пока работает туннель
                self.assertFalse(conf_path.exists())
            finally:
                await tunnel.stop()
            self.assertTrue(tunnel.done())
            self.assertFalse(work_dir.exists())

        asyncio.run(scenario())


class AmneziaWGGuiTest(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        try:
            self.root = tk.Tk()
            self.root.withdraw()
        except Exception:
            self.skipTest("Tkinter display not available")

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def test_proxy_instance_amneziawg_tab(self):
        import gui
        from tkinter import ttk

        app = self.root
        app.instances = []
        app.save_all = lambda: None
        app.refresh_current_page_tabs = lambda *a, **k: None
        app.refresh_overview = lambda: None
        app.update_tray_icon = lambda: None

        url = parse_proxy_url(AWG_CONF).to_url()
        inst = gui.ProxyInstance(app, {"url": url, "listen": "127.0.0.1:1081"}, 0)
        inst.build_tab_ui(ttk.Notebook(self.root))
        self.assertEqual(inst.proto_var.get(), "amneziawg")
        summary = inst._format_amneziawg_summary()
        self.assertIn("203.0.113.7:4444", summary)
        self.assertIn("AmneziaWG", summary)
        self.assertTrue(inst.amneziawg_container.winfo_manager())
        self.assertFalse(inst.wireguard_container.winfo_manager())

        # переключение на VLESS и обратно: показывается только карточка выбранного протокола
        inst.proto_var.set("vless")
        inst._on_proto_changed()
        self.assertFalse(inst.amneziawg_container.winfo_manager())
        inst.proto_var.set("amneziawg")
        inst._on_proto_changed()  # профиль уже настроен - диалог не открывается
        self.assertTrue(inst.amneziawg_container.winfo_manager())

    def test_paste_awg_conf_into_main_field(self):
        import gui
        from tkinter import ttk

        app = self.root
        app.instances = []
        app.save_all = lambda: None
        app.refresh_current_page_tabs = lambda *a, **k: None
        app.refresh_overview = lambda: None
        app.update_tray_icon = lambda: None

        inst = gui.ProxyInstance(app, {"url": "", "listen": "127.0.0.1:1082"}, 1)
        inst.build_tab_ui(ttk.Notebook(self.root))
        inst.url_entry.delete(0, "end")
        inst.url_entry.insert(0, AWG_CONF)
        with mock.patch.object(inst, "_confirm_pinned_url_change", return_value=True),              mock.patch.object(inst, "start_async"), mock.patch.object(inst, "restart", create=True):
            inst.apply()
        self.assertTrue(inst.cfg["url"].startswith("amneziawg://"))
        self.assertEqual(inst.proto_var.get(), "amneziawg")


if __name__ == "__main__":
    unittest.main()
