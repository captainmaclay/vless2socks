"""host_web/proxies.py + proxies_extra.py, part 2: edge cases of the Прокси tab ops of the main window web UI (what
test_host_web_proxies.py does not cover): scrub / proto / summary helpers, order and listen edges, "Освободить порт",
the Killswitch check, globe busy, check_geo with the bridge flag, WorkSpace take-out, group create edges, the op
registry (danger / tk), the danger token (a temp token file, never the app's runtime one), tokens of the batch /
subscription, OpenVPN form validation. Light Tk app of tests.gui_base._Base: no process, network, IPC, Chrome."""

import base64
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import conf_batch
import gui
import host_web
import ip_history
import proxy_groups
import proxy_watcher
import subscriptions
import workspaces
from host_web import WebError
from host_web import proxies as hp
from host_web import proxies_extra as hx
from tests.gui_base import _Base

UUID = "11111111-2222-4333-8444-555555555555"
VLESS = f"vless://{UUID}@192.0.2.1:443?type=tcp&security=tls#Demo"
PRIV = base64.b64encode(bytes(range(32))).decode()
PUB = base64.b64encode(bytes(range(1, 33))).decode()
SOCKS = "socks5://demo:topsecret@198.51.100.77:1080#S"


class HostWebProxies2Test(_Base):
    def setUp(self):
        super().setUp()
        for p in (mock.patch.object(ip_history, "STORE_FILE", self.tmp / "ip_history.json"),
                  mock.patch.object(host_web, "_loaded", True),
                  mock.patch.object(host_web, "token_path", return_value=self.tmp / "runtime" / "web_token"),
                  mock.patch.object(gui, "is_port_free", return_value=True),
                  mock.patch.object(gui.messagebox, "showinfo"),
                  mock.patch.object(gui.messagebox, "askyesno", return_value=False)):
            p.start()
            self.patches.append(p)
        ip_history.reload()
        self.app._ensure_chrome_instances = mock.Mock()
        self.app._join_shown_workspace = mock.Mock()
        self.p1 = self.add(1081, "NL", VLESS)
        self.p2 = self.add(1082, "SOCKS", SOCKS)
        self.p3 = self.add(1083, "Empty", "")

    def tearDown(self):
        for i in list(self.app.instances):
            i.running = False
        super().tearDown()
        ip_history.reload()

    def add(self, port, name, url=""):
        cfg = {"name": name, "url": url, "listen": f"127.0.0.1:{port}", "order": port - 1080, "sid": f"Proxy-{port - 1080}"}
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        inst.start_async = mock.Mock()
        inst.stop_async = mock.Mock()
        inst.restart_async = mock.Mock()
        self.app.instances.append(inst)
        return inst

    def call(self, op_name, /, **args):
        res = host_web._OPS[op_name]["fn"](self.app, dict(args))
        res.setdefault("ok", True)
        return res

    def refused(self, op_name, code=None, /, **args):
        with self.assertRaises(WebError) as cm:
            self.call(op_name, **args)
        if code:
            self.assertEqual(cm.exception.code, code, cm.exception.text)
        return cm.exception.text

    # ── pure helpers ──
    def test_scrub_masks_links_tokens_keys_and_uuids(self):
        s = hp.scrub(f"up {VLESS} sub https://example.org/sub/TOKEN123?x=1 key {PRIV} id {UUID} wg://abc@h:1 end")
        for secret in (UUID, "TOKEN123", PRIV, "wg://abc"):
            self.assertNotIn(secret, s)
        self.assertIn("vless://***", s)
        self.assertIn("https://example.org/***", s)
        self.assertIn("wg://***", s)
        self.assertTrue(s.endswith("end"))
        self.assertEqual(hp.scrub("plain text 1.2.3.4:443"), "plain text 1.2.3.4:443")
        self.assertEqual(hp.scrub(None), "None")

    def test_proto_of_and_summary_of(self):
        cases = {"VLESS://x": "vless", "socks://h:1": "socks5", "wg://x": "wireguard", "awg://x": "amneziawg",
                 "ovpn://x": "openvpn", " openvpn://x": "openvpn", "vmess://x": "", "": "", None: ""}
        for url, want in cases.items():
            self.assertEqual(hp.proto_of(url), want, repr(url))
        self.assertEqual(hp.summary_of(""), "")
        self.assertIn("(SOCKS5 • no-auth)", hp.summary_of("socks5://198.51.100.5:1080"))
        s = hp.summary_of(SOCKS)
        self.assertIn("user: demo", s)
        self.assertNotIn("topsecret", s)
        self.assertIn("(VLESS • tcp • tls)", hp.summary_of(VLESS))
        self.assertNotIn(UUID, hp.summary_of(VLESS))

    def test_parse_order_edges(self):
        self.assertEqual(hp.parse_order(" 1,25 "), 1.25)
        self.assertEqual(hp.parse_order(0), 0.0)
        for bad in ("nan", "inf", "", "1,2,3", "x"):
            with self.assertRaises(WebError, msg=repr(bad)) as cm:
                hp.parse_order(bad)
            self.assertEqual(cm.exception.code, "bad_args")
        with self.assertRaises(WebError) as cm:
            hp.parse_order("-0.01")
        self.assertIn("отрицательным", cm.exception.text)

    def test_check_listen_edges(self):
        self.assertEqual(hp.check_listen(self.app, self.p3, "", " 1999 "), ("127.0.0.1", 1999))
        self.assertEqual(hp.check_listen(self.app, self.p3, "0.0.0.0", 55535), ("0.0.0.0", 55535))
        self.assertEqual(hp.check_listen(self.app, self.p3, "127.0.0.1", 1083), ("127.0.0.1", 1083))     # its own port
        for host, port in (("a" * 254, 1999), ("a\tb", 1999), ("127.0.0.1", 0), ("127.0.0.1", 55536), ("127.0.0.1", "1e3"), ("127.0.0.1", None)):
            with self.assertRaises(WebError, msg=f"{host!r}:{port!r}") as cm:
                hp.check_listen(self.app, self.p3, host, port)
            self.assertEqual(cm.exception.code, "bad_args")
        # taken: another node's SOCKS port, its HTTP port (+10000), and a port whose HTTP port is another node's SOCKS
        self.add(11090, "High", "")
        for port in (1081, 11082, 1090):
            with self.assertRaises(WebError, msg=port) as cm:
                hp.check_listen(self.app, self.p3, "127.0.0.1", port)
            self.assertEqual(cm.exception.code, "port_taken")

    # ── checks / danger ops ──
    def test_free_port_stops_a_running_node_and_scrubs_the_message(self):
        self.p1.running = True
        self.p1.stop = mock.Mock(side_effect=lambda blocking=False: setattr(self.p1, "running", False))
        G = hp.gui_module(self.app)
        with mock.patch.object(G, "kill_processes_on_port", return_value=(True, f"freed {VLESS}")) as kill:
            r = self.call("proxies.free_port", sid="Proxy-1")
        self.p1.stop.assert_called_once_with(blocking=True)
        self.assertEqual([c.args[0] for c in kill.call_args_list], [1081, 11081])
        self.assertTrue(r["ok_kill"])
        self.assertNotIn(UUID, r["message"])
        self.assertEqual(r["node"]["state"], "stopped")
        with mock.patch.object(G, "kill_processes_on_port", return_value=(False, "Доступ запрещён")):
            r = self.call("proxies.free_port", sid="Proxy-3")
        self.assertEqual((r["ok_kill"], r["message"]), (False, "Доступ запрещён"))
        self.p3.cfg["listen"] = "127.0.0.1:bad"
        self.refused("proxies.free_port", "bad_args", sid="Proxy-3")

    def test_verify_killswitch_globe_busy_and_check_geo_flag(self):
        self.assertIn("Запустите прокси", self.refused("proxies.verify_killswitch", "stopped", sid="Proxy-1"))
        self.p1.running = self.p1.healthy = True
        self.p1.verify_killswitch = mock.Mock()
        r = self.call("proxies.verify_killswitch", sid="Proxy-1")
        self.p1.verify_killswitch.assert_called_once_with(manual=False)
        self.assertEqual(r["node"]["ks_check"]["state"], "running")
        self.app._globe_check_node = mock.Mock(return_value=False)
        self.refused("proxies.globe", "busy", sid="Proxy-1")
        self.app._globe_check_node = mock.Mock(return_value=True)
        self.assertTrue(self.call("proxies.globe", sid="Proxy-1")["started"])
        self.p1.check_geo_now = mock.Mock()
        self.assertTrue(self.call("proxies.check_geo", sid="Proxy-1", with_bridge="true")["started"])
        self.assertTrue(self.call("proxies.check_geo", sid="Proxy-1")["started"])
        self.assertEqual([c.args for c in self.p1.check_geo_now.call_args_list], [(True,), (None,)])
        self.p3.check_geo_now = mock.Mock()
        self.assertFalse(self.call("proxies.check_geo", sid="Proxy-3", with_bridge=0)["started"])
        self.p3.check_geo_now.assert_called_once_with(False)

    def test_unknown_node_is_not_found_everywhere(self):
        for op_name in ("proxies.get", "proxies.log", "proxies.ip_history", "proxies.secret", "proxies.update",
                        "proxies.toggle", "proxies.apply", "proxies.free_port", "proxies.verify_killswitch",
                        "proxies.check_geo", "proxies.globe", "proxies.upstream_form"):
            self.refused(op_name, "not_found", sid="Proxy-99")
        self.refused("proxies.delete_check", "not_found", sids=["Proxy-1", "Proxy-99"])

    # ── WorkSpace / groups ──
    def test_ws_remove_takes_out_of_the_shown_workspace_only(self):
        self.refused("proxies.ws_remove", "bad_args", sids=["Proxy-1"])
        self.app._ws_changed = mock.Mock()
        ws = workspaces.create()
        workspaces.set_proxy(self.p1.cfg, ws["id"], True)
        proxy_watcher.set_scope(ws["id"])
        d = self.call("proxies.delete_check", sids=["Proxy-1"])
        self.assertEqual(d["workspace"], {"id": ws["id"], "name": ws["name"]})
        r = self.call("proxies.ws_remove", sids=["Proxy-1", "Proxy-2"])
        self.assertEqual(r, {"removed": 1, "workspace": {"id": ws["id"], "name": ws["name"]}, "ok": True})
        self.assertEqual(len(self.app.instances), 3)
        self.assertFalse(workspaces.contains(workspaces.get(ws["id"]), self.p1.cfg))

    def test_group_create_edges(self):
        g = self.call("proxies.group_create", name="  Альфа  ")
        self.assertEqual(g["group"]["name"], "Альфа")
        self.assertNotIn("node", g)
        self.assertIn("уже существует", self.refused("proxies.group_create", "taken", name="АЛЬФА"))
        self.refused("proxies.group_create", "bad_args", name="")
        self.refused("proxies.group_create", "not_found", name="Бета", sid="Proxy-99")
        self.assertEqual([x["name"] for x in self.call("proxies.groups")["groups"]], ["Альфа", "Бета"])
        # unknown group ids of a PATCH are dropped
        self.assertEqual(self.call("proxies.update", sid="Proxy-1", groups=[g["group"]["id"], "nope"])["node"]["groups"],
                         [g["group"]["id"]])
        self.assertEqual(proxy_groups.group_ids_of(self.p1.cfg), [g["group"]["id"]])

    def test_meta_follows_the_start_port_setting(self):
        with mock.patch.object(subscriptions, "get_start_port", return_value=2080):
            m = self.call("proxies.meta")
        self.assertEqual(m["start_port"], 2080)
        self.assertIn("vless", m["schemes"])
        self.assertIn("vmess", m["unsupported"])
        self.assertFalse(set(m["schemes"]) & set(m["unsupported"]))

    # ── registry / token ──
    def test_registry_danger_and_tk_flags(self):
        mine = {k: v for k, v in host_web._OPS.items()
                if k.split(".")[0] in ("proxies", "openvpn", "conf_batch", "subscriptions", "onbridge")}
        self.assertEqual(sorted(k for k, v in mine.items() if v["danger"]),
                         ["onbridge.migrate", "openvpn.install", "proxies.export_conf", "proxies.free_port", "proxies.secret"])
        self.assertEqual(sorted(k for k, v in mine.items() if not v["tk"]),
                         ["openvpn.install", "openvpn.status", "proxies.parse_conf"])

    def test_danger_ops_need_the_token(self):
        self.app._ipc_on_gui = lambda fn: fn()
        G = hp.gui_module(self.app)
        with mock.patch.object(G, "kill_processes_on_port", return_value=(True, "ok")) as kill:
            for name, args in (("proxies.free_port", {"sid": "Proxy-1"}), ("proxies.secret", {"sid": "Proxy-1"}),
                               ("onbridge.migrate", {})):
                d = json.loads(host_web.handle(self.app, json.dumps({"op": name, "args": args})))
                self.assertEqual(d.get("code"), "token", name)
                d = json.loads(host_web.handle(self.app, json.dumps({"op": name, "args": args, "token": "wrong"})))
                self.assertEqual(d.get("code"), "token", name)
            kill.assert_not_called()
            tok = host_web.token()
            self.assertTrue((self.tmp / "runtime" / "web_token").is_file())                # the temp file, not the app's
            d = json.loads(host_web.handle(self.app, json.dumps({"op": "proxies.secret", "args": {"sid": "Proxy-1"}, "token": tok})))
        self.assertTrue(d["ok"])
        self.assertEqual(d["url"], VLESS)

    # ── tokens, batch rows, subscription errors ──
    def test_tokens_kind_and_rows_without_links(self):
        t = hx.put_token({"kind": "conf_batch", "items": []})
        self.assertEqual(hx.get_token(t, "conf_batch")["items"], [])
        with self.assertRaises(WebError) as cm:
            hx.get_token(t, "sub")                                                         # another kind
        self.assertEqual(cm.exception.code, "not_found")
        with self.assertRaises(WebError):
            hx.get_token("", "conf_batch")
        items = hx.items_from([{"name": "a", "kind": "wireguard", "url": "wireguard://SECRET@h:1", "endpoint": "h:1"},
                               {"name": "b", "error": f"bad key {PRIV}"}, "junk", None])
        self.assertEqual(len(items), 2)
        rows = hx.batch_rows(items)
        self.assertEqual([(r["badge"], r["checked"], r["type_title"]) for r in rows], [("WG", True, "WireGuard"), ("!", False, "")])
        text = json.dumps(rows)
        self.assertNotIn("SECRET", text)
        self.assertNotIn(PRIV, text)
        t2 = hx.put_token({"kind": "conf_batch", "items": items})
        self.assertIn("не отмечено", self.refused("conf_batch.add", "bad_args", token=t2, items=[1, 5, {"i": -1}]))

    def test_sub_host_and_error_codes(self):
        self.assertEqual(hx.sub_host("https://user:pw@sub.example.org:8443/p/TOKEN?x=1"), "https://sub.example.org:8443")
        self.assertEqual(hx.sub_host("http://example.org"), "http://example.org")
        self.assertEqual(hx.sub_host("http://[bad"), "")
        e = hx.sub_error(subscriptions.SubscriptionError("http_status", "403"))
        self.assertEqual((e.code, e.text), ("sub_http_status", "Сервер подписки ответил HTTP 403."))
        e = hx.sub_error(subscriptions.SubscriptionError("no_ports", "2"))
        self.assertEqual(e.code, "sub_no_ports")
        self.assertIn("не хватает 2", e.text)
        e = hx.sub_error(Exception("boom"))
        self.assertEqual(e.code, "sub_network")
        self.refused("subscriptions.add", "not_found", token="nope")

    def test_openvpn_validation(self):
        with self.assertRaises(WebError) as cm:
            hx.ovpn_validate({"ovpn_text": "  "}, have_profile=False)
        self.assertIn(".ovpn", cm.exception.text)
        hx.ovpn_validate({}, have_profile=True)                                              # a saved profile is kept
        for via in ("host", ":1080", "host:0", "host:70000", "host:x"):
            with self.assertRaises(WebError, msg=via):
                hx.ovpn_validate({"via": via}, have_profile=True)
        hx.ovpn_validate({"via": "127.0.0.1:1081"}, have_profile=True)
        with self.assertRaises(WebError):
            hx.ovpn_validate({"attachments": {"evil": {"b64": "AA=="}}}, have_profile=True)
        with self.assertRaises(WebError):
            hx.ovpn_validate({"attachments": {"ca": {"b64": ""}}}, have_profile=True)
        hx.ovpn_validate({"attachments": {"ca": {"name": "ca.crt", "b64": "AA=="}}}, have_profile=True)


if __name__ == "__main__":
    unittest.main()
