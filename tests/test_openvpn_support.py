"""OpenVPN: profile building, openvpn:// links, xray config, management parsing, GUI dialog."""

import base64
import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from vless2socks.config import AppConfig
from vless2socks.openvpn import OpenVPNError, OpenVPNTunnel, build_profile, parse_ovpn
from vless2socks.url import OpenVPNServer, parse_openvpn_url, parse_proxy_url
from vless2socks.xray.config_builder import build_xray_config, describe_config

CA = "-----BEGIN CERTIFICATE-----\nMIIBca\n-----END CERTIFICATE-----"
CERT = "-----BEGIN CERTIFICATE-----\nMIIBcert\n-----END CERTIFICATE-----"
KEY = "-----BEGIN PRIVATE KEY-----\nMIIkey\n-----END PRIVATE KEY-----"
TA = "-----BEGIN OpenVPN Static key V1-----\nabcdef\n-----END OpenVPN Static key V1-----"

INLINE_OVPN = f"""client
dev tun
proto tcp
remote vpn.example.com 443
cipher AES-256-GCM
auth-user-pass
<ca>
{CA}
</ca>
<cert>
{CERT}
</cert>
<key>
{KEY}
</key>
"""

FILES_OVPN = """client
dev tun
remote 203.0.113.7 1194 udp
ca ca.crt
cert client.crt
key client.key
tls-auth ta.key 1
"""


class TestParseOvpn(unittest.TestCase):
    def test_inline_profile(self):
        info = parse_ovpn(INLINE_OVPN)
        self.assertEqual((info.remote, info.port, info.proto), ("vpn.example.com", 443, "tcp"))
        self.assertEqual(info.inline, {"ca", "cert", "key"})
        self.assertTrue(info.auth_user_pass)

    def test_file_references_and_proto_in_remote(self):
        info = parse_ovpn(FILES_OVPN)
        self.assertEqual((info.remote, info.port, info.proto), ("203.0.113.7", 1194, "udp"))
        self.assertEqual(info.files["tls-auth"], "ta.key")
        self.assertFalse(info.auth_user_pass)


class TestBuildProfile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_referenced_files_are_inlined(self):
        src = self.dir / "src"
        src.mkdir()
        for name, body in (("ca.crt", CA), ("client.crt", CERT), ("client.key", KEY), ("ta.key", TA)):
            (src / name).write_text(body, encoding="utf-8")
        prof = build_profile(FILES_OVPN, self.dir / "out", base_dir=src)
        text = prof.read_text(encoding="utf-8")
        self.assertNotIn("\nca ca.crt", text)
        for tag in ("ca", "cert", "key", "tls-auth"):
            self.assertIn(f"<{tag}>", text)
        self.assertIn("key-direction 1", text)
        self.assertEqual(parse_ovpn(text).inline, {"ca", "cert", "key", "tls-auth"})

    def test_missing_referenced_file_is_reported(self):
        with self.assertRaises(OpenVPNError):
            build_profile(FILES_OVPN, self.dir / "out", base_dir=self.dir)

    def test_attachment_replaces_inline_block_and_pkcs12_is_base64(self):
        p12 = self.dir / "client.p12"
        p12.write_bytes(b"\x30\x82binary\x00\xff")
        ca = self.dir / "new_ca.pem"
        ca.write_text(CA.replace("MIIBca", "NEWCA"), encoding="utf-8")
        prof = build_profile(INLINE_OVPN, self.dir / "out", attachments={"ca": ca, "pkcs12": p12},
                             username="user", password="p@ss", key_password="kp")
        text = prof.read_text(encoding="utf-8")
        self.assertEqual(text.count("<ca>"), 1)
        self.assertIn("NEWCA", text)
        self.assertIn(base64.b64encode(b"\x30\x82binary\x00\xff").decode(), text.replace("\n", ""))
        self.assertIn("auth-user-pass auth.txt", text)
        self.assertIn("askpass askpass.txt", text)
        self.assertEqual((self.dir / "out" / "auth.txt").read_text(encoding="utf-8"), "user\np@ss\n")

    def test_resave_without_login_removes_auth_file(self):
        build_profile(INLINE_OVPN, self.dir / "out", username="u", password="p")
        prof = build_profile((self.dir / "out" / "client.ovpn").read_text(encoding="utf-8"), self.dir / "out")
        self.assertFalse((self.dir / "out" / "auth.txt").exists())
        self.assertNotIn("auth-user-pass", prof.read_text(encoding="utf-8"))

    def test_profile_without_ca_is_rejected(self):
        with self.assertRaises(OpenVPNError):
            build_profile("client\nremote a.example 1194\n", self.dir / "out")

    def test_own_runtime_directives_are_dropped(self):
        src = INLINE_OVPN + "management 127.0.0.1 7505\nlog C:\\x.log\n"
        text = build_profile(src, self.dir / "out").read_text(encoding="utf-8")
        self.assertNotIn("management 127.0.0.1", text)
        self.assertNotIn("log C:", text)


class TestOpenVPNUrl(unittest.TestCase):
    def test_roundtrip(self):
        srv = OpenVPNServer(address="vpn.example.com", port=443, proto="tcp-client",
                            profile=r"C:\p\instances\openvpn\7\client.ovpn", remark="Work VPN", via="127.0.0.1:1015")
        back = parse_openvpn_url(srv.to_url())
        self.assertEqual((back.address, back.port, back.proto, back.profile, back.remark, back.via),
                         ("vpn.example.com", 443, "tcp", srv.profile, "Work VPN", "127.0.0.1:1015"))
        self.assertIsInstance(parse_proxy_url(srv.to_url()), OpenVPNServer)

    def test_bad_via(self):
        with self.assertRaises(Exception):
            OpenVPNServer(address="a", port=1, profile="x", via="localhost")


class TestXrayConfig(unittest.TestCase):
    def _config(self, **kw):
        srv = OpenVPNServer(address="vpn.example.com", port=1194, profile="x.ovpn", **kw)
        return AppConfig(server=srv, listen_host="127.0.0.1", listen_port=1300)

    def test_outbound_bound_to_tunnel_adapter(self):
        cfg = self._config()
        cfg.server.interface = "OpenVPN TAP-Windows6"
        cfg.server.dns = ["10.8.0.1"]
        with mock.patch("vless2socks.xray.config_builder.get_physical_gateway_ip", return_value="192.168.1.5"):
            x = build_xray_config(cfg)
        out = x["outbounds"][0]
        self.assertEqual(out["protocol"], "freedom")
        self.assertEqual(out["streamSettings"]["sockopt"]["interface"], "OpenVPN TAP-Windows6")
        self.assertNotIn("sendThrough", out)  # physical IP would bypass the tunnel
        self.assertEqual(x["dns"]["servers"], ["10.8.0.1"])
        self.assertIn("openvpn", describe_config(x))
        json.dumps(x)

    def test_without_adapter_refuses(self):
        with self.assertRaises(ValueError):
            build_xray_config(self._config())


class TestManagementParsing(unittest.TestCase):
    def test_lines(self):
        t = OpenVPNTunnel(Path("x.ovpn"))
        t._handle_line(">LOG:1793349066,,PUSH: Received control message: 'PUSH_REPLY,dhcp-option DNS 10.244.254.254,dhcp-option DNS 8.8.8.8,route-gateway 10.244.233.38'")
        t._handle_line(">LOG:1793349066,,tap-windows6 device [OpenVPN TAP-Windows6] opened")
        t._handle_line(">STATE:1793349066,CONNECTED,SUCCESS,10.244.233.37,219.100.37.180,443,,")
        self.assertEqual(t.state.interface, "OpenVPN TAP-Windows6")
        self.assertEqual(t.state.dns, ["10.244.254.254", "8.8.8.8"])
        self.assertEqual(t.state.local_ip, "10.244.233.37")
        self.assertTrue(t._connected.is_set())

    def test_dco_device_and_auth_failure(self):
        t = OpenVPNTunnel(Path("x.ovpn"))
        t._handle_line(">LOG:1,,ovpn-dco device [OpenVPN Data Channel Offload] opened")
        t._handle_line(">PASSWORD:Verification Failed: 'Auth'")
        self.assertEqual(t.state.interface, "OpenVPN Data Channel Offload")
        self.assertIn("AUTH_FAILED", t._error)

    def test_options_keep_system_routes_and_dns(self):
        opts = " ".join(OpenVPNTunnel(Path("x.ovpn"), via="127.0.0.1:1015")._options(5555))
        for needle in ("--route-nopull", "--management-client", "ignore block-outside-dns",
                       "ignore redirect-gateway", "ignore dhcp-option", "vpn_gateway 9999",
                       "--socks-proxy 127.0.0.1 1015"):
            self.assertIn(needle, opts)


class TestOpenVPNDialog(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.root.destroy()
        self.tmp.cleanup()

    def test_paste_and_save(self):
        import gui
        from openvpn_dialog import open_openvpn_dialog
        saved = []
        dest = Path(self.tmp.name) / "openvpn" / "5"
        with mock.patch.object(tk.Toplevel, "grab_set"):
            open_openvpn_dialog(self.root, gui.C, {"url": ""}, dest, saved.append)
        dlg = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)][-1]
        self.root.clipboard_clear()
        self.root.clipboard_append(INLINE_OVPN)
        self._named(dlg, "ovpn_paste").invoke()
        self._named(dlg, "ovpn_user").insert(0, "alice")
        save = self._named(dlg, "ovpn_save")
        with mock.patch("openvpn_dialog.messagebox") as mb:
            save.invoke()
            self.assertFalse(mb.showerror.called, mb.showerror.call_args)
        self.assertEqual(len(saved), 1)
        srv = saved[0]
        self.assertEqual((srv.address, srv.port, srv.proto), ("vpn.example.com", 443, "tcp"))
        self.assertTrue(Path(srv.profile).is_file())
        self.assertEqual((dest / "auth.txt").read_text(encoding="utf-8").splitlines()[0], "alice")

    def test_proxy_tab_shows_openvpn(self):
        import gui
        from tkinter import ttk
        app = self.root
        app.instances = []
        app.save_all = app.refresh_current_page_tabs = app.refresh_overview = app.update_tray_icon = lambda *a, **k: None
        url = OpenVPNServer(address="vpn.example.com", port=443, proto="tcp", profile="x.ovpn",
                            remark="Office").to_url()
        inst = gui.ProxyInstance(app, {"url": url, "listen": "127.0.0.1:1301"}, 0)
        inst.build_tab_ui(ttk.Notebook(self.root))
        self.assertEqual(inst.proto_var.get(), "openvpn")
        self.assertIn("vpn.example.com:443/tcp", inst.openvpn_summary_lbl.cget("text"))
        inst.proto_var.set("vless")
        inst._on_proto_changed()
        self.root.update_idletasks()
        self.assertFalse(inst.openvpn_container.winfo_manager())
        with mock.patch.object(inst, "open_openvpn_dialog") as dlg:
            inst.proto_var.set("openvpn")
            inst._on_proto_changed()
            dlg.assert_not_called()  # already configured: no dialog popping up
        self.assertEqual(inst.openvpn_container.winfo_manager(), "pack")
        self.assertEqual(inst.get_config()["url"], url)

    def _all(self, w, cls):
        out = []
        for c in w.winfo_children():
            if isinstance(c, cls):
                out.append(c)
            out.extend(self._all(c, cls))
        return out

    def _named(self, w, name):
        return next(c for c in self._all(w, tk.Widget) if str(c).endswith("." + name))


if __name__ == "__main__":
    unittest.main()
