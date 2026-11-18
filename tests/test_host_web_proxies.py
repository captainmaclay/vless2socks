"""host_web/proxies.py + proxies_extra.py: the Прокси tab ops of the main window web UI (WEB "proxies.*",
"conf_batch.*", "subscriptions.*") over the light Tk app of tests.gui_base._Base (withdrawn root, temp settings and
ip_history, no proxy process started - start/stop/restart are mocks, no network, no IPC, no Chrome files)."""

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
import subscriptions
from host_web import WebError
from host_web import proxies as hp
from host_web import proxies_extra as hx
from tests.gui_base import _Base

UUID = "11111111-2222-4333-8444-555555555555"
VLESS = f"vless://{UUID}@192.0.2.1:443?type=tcp&security=tls#Demo"
PRIV = base64.b64encode(bytes(range(32))).decode()
PUB = base64.b64encode(bytes(range(1, 33))).decode()
WG_CONF = (f"[Interface]\nPrivateKey = {PRIV}\nAddress = 10.8.0.2/32\nDNS = 1.1.1.1\n\n[Peer]\nPublicKey = {PUB}\n"
           "Endpoint = 198.51.100.40:51820\nAllowedIPs = 0.0.0.0/0\n")
AWG_CONF = WG_CONF.replace("DNS = 1.1.1.1\n", "DNS = 1.1.1.1\nJc = 4\nJmin = 40\nJmax = 70\nS1 = 20\nH1 = 1\n")
SOCKS = "socks5://demo:topsecret@198.51.100.77:1080#S"


class HostWebProxiesTest(_Base):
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

    # ── reads: no secrets ──
    def test_list_and_detail_carry_no_link_key_or_password(self):
        d = self.call("proxies.list")
        self.assertEqual([r["sid"] for r in d["items"]], ["Proxy-1", "Proxy-2", "Proxy-3"])
        self.assertEqual([r["proto"] for r in d["items"]], ["vless", "socks5", ""])
        n = self.call("proxies.get", sid="Proxy-2")["node"]
        self.assertEqual((n["port"], n["http_port"], n["host"], n["state"]), (1082, 11082, "127.0.0.1", "stopped"))
        self.assertIn("198.51.100.77:1080 (SOCKS5 • user: demo)", n["upstream_summary"])
        text = json.dumps([d, n, self.call("proxies.get", sid="Proxy-1")], ensure_ascii=False)
        for s in (UUID, "topsecret", "vless://", "socks5://"):
            self.assertNotIn(s, text)

    def test_summary_of_a_broken_link_is_not_the_link(self):
        self.assertEqual(hp.summary_of("vless://not-a-valid-link"), "ссылка не разбирается")
        self.assertEqual(hp.summary_of("vmess://abc"), "неподдерживаемая ссылка")

    def test_secret_is_a_danger_op_and_returns_the_link(self):
        self.assertTrue(host_web._OPS["proxies.secret"]["danger"])
        self.assertTrue(host_web._OPS["proxies.export_conf"]["danger"])
        reply = json.loads(host_web.handle(self.app, json.dumps({"op": "proxies.secret", "args": {"sid": "Proxy-1"}})))
        self.assertEqual(reply.get("code"), "token")
        self.assertEqual(self.call("proxies.secret", sid="Proxy-1")["url"], VLESS)

    def test_log_lines_are_scrubbed(self):
        self.p1._log(f"Configured upstream {VLESS} key {PRIV}")
        d = self.call("proxies.log", sid="Proxy-1")
        self.assertTrue(d["lines"])
        self.assertIn("vless://***", d["lines"][-1])
        self.assertNotIn(UUID, json.dumps(d))
        self.assertNotIn(PRIV, json.dumps(d))
        seq = d["seq"]
        self.p1._log("next line")
        self.assertEqual(self.call("proxies.log", sid="Proxy-1", after=seq)["lines"][-1].endswith("next line"), True)

    def test_ip_history_rows(self):
        self.assertEqual(self.call("proxies.ip_history", sid="Proxy-1")["rows"], [])
        ip_history.record(1081, True, ip="203.0.113.5", country="NL", flag="🇳🇱")
        ip_history.record(1081, False, error="timeout")
        rows = self.call("proxies.ip_history", sid="Proxy-1")["rows"]
        self.assertEqual({r["result"] for r in rows}, {"✓", "✗"})
        self.assertIn("203.0.113.5", [r["ip"] for r in rows])

    # ── edits ──
    def test_rename_and_order(self):
        n = self.call("proxies.update", sid="Proxy-3", name="  Новое имя  ")["node"]
        self.assertEqual(n["name"], "Новое имя")
        self.assertEqual(self.call("proxies.update", sid="Proxy-3", order="1,5")["node"]["order"], 1.5)
        self.assertIn("отрицательным", self.refused("proxies.update", "bad_args", sid="Proxy-3", order="-1"))
        self.assertIn("число", self.refused("proxies.update", "bad_args", sid="Proxy-3", order="abc"))
        self.assertGreater(self.app.saved, 0)

    def test_listen_is_validated_strictly(self):
        self.refused("proxies.update", "bad_args", sid="Proxy-3", port="70000")
        self.refused("proxies.update", "bad_args", sid="Proxy-3", port="0")
        self.refused("proxies.update", "bad_args", sid="Proxy-3", host="bad host", port="1999")
        self.assertIn("занят узлом NL", self.refused("proxies.update", "port_taken", sid="Proxy-3", port="11081"))
        n = self.call("proxies.update", sid="Proxy-3", host="127.0.0.1", port="1999")["node"]
        self.assertEqual((n["listen"], n["http_port"]), ("127.0.0.1:1999", 11999))

    def test_flags_killswitch_groups(self):
        n = self.call("proxies.update", sid="Proxy-3", work_proxy=True, telegram_proxy="true", killswitch=True)["node"]
        self.assertEqual((n["work_proxy"], n["telegram_proxy"], n["killswitch"]), (True, True, True))
        g = self.call("proxies.group_create", name="Работа", sid="Proxy-3")
        self.assertEqual(g["node"]["groups"], [g["group"]["id"]])
        self.assertIn("уже существует", self.refused("proxies.group_create", "taken", name="работа"))
        self.refused("proxies.group_create", "bad_args", name="  ")
        self.assertEqual(self.call("proxies.update", sid="Proxy-3", groups=[])["node"]["groups"], [])

    def test_protected_node_locks_listen_system_proxy_and_asks_for_a_new_link(self):
        self.app._node_lock_reason = lambda inst: "закреплён за профилем «Рабочий»" if inst is self.p1 else ""
        self.p1.cfg["system_proxy"] = self.p1.cfg["System_Proxy"] = True
        self.assertEqual(self.call("proxies.get", sid="Proxy-1")["node"]["route_lock"], "закреплён за профилем «Рабочий»")
        self.refused("proxies.update", "locked", sid="Proxy-1", port="1999")
        self.refused("proxies.update", "locked", sid="Proxy-1", system_proxy=False)
        new = VLESS.replace("192.0.2.1", "192.0.2.2")
        self.assertIn("Новая ссылка меняет выходной IP", self.refused("proxies.apply", "pinned", sid="Proxy-1", url=new))
        self.assertEqual(self.p1.cfg["url"], VLESS)
        self.call("proxies.apply", sid="Proxy-1", url=new, confirm_pinned=True)
        self.assertEqual(self.p1.cfg["url"], new)

    # ── start / apply ──
    def test_toggle_and_apply_refuse_empty_and_unsupported_links(self):
        self.assertEqual(self.refused("proxies.toggle", "no_url", sid="Proxy-3"), "Введите ссылку VLESS")
        self.refused("proxies.apply", "no_url", sid="Proxy-3")
        self.assertIn("не поддерживается", self.refused("proxies.apply", "bad_args", sid="Proxy-3", url="vmess://abc"))
        self.assertIn("не поддерживается", self.refused("proxies.apply", "bad_args", sid="Proxy-3", url="trojan://x@a:1"))
        self.p3.start_async.assert_not_called()

    def test_toggle_starts_and_stops(self):
        self.assertEqual(self.call("proxies.toggle", sid="Proxy-1")["action"], "start")
        self.p1.start_async.assert_called_once()
        self.p1.running = True
        self.assertEqual(self.call("proxies.toggle", sid="Proxy-1")["action"], "stop")
        self.p1.stop_async.assert_called_once()

    def test_apply_turns_a_pasted_wireguard_conf_into_a_link_and_restarts_a_running_node(self):
        r = self.call("proxies.apply", sid="Proxy-3", url=WG_CONF)
        self.assertEqual(r["action"], "start")
        self.assertTrue(self.p3.cfg["url"].startswith("wireguard://"))
        self.assertEqual(r["node"]["proto"], "wireguard")
        self.p3.running = True
        self.assertEqual(self.call("proxies.apply", sid="Proxy-3")["action"], "restart")
        self.p3.restart_async.assert_called_once()

    def test_add_takes_a_free_port_and_the_next_order(self):
        n = self.call("proxies.add")["node"]
        self.assertNotIn(n["port"], (1081, 1082, 1083, 11081, 11082, 11083))
        self.assertEqual(n["order"], 4)
        self.assertEqual(n["name"], "Proxy 4")
        self.assertFalse(n["has_url"])
        self.assertEqual(len(self.app.instances), 4)
        self.app._ensure_chrome_instances.assert_called_once()

    # ── upstream editors ──
    def test_upstream_form_masks_and_null_password_keeps_the_saved_one(self):
        f = self.call("proxies.upstream_form", sid="Proxy-2")["form"]
        self.assertEqual(f["proto"], "socks5")
        self.assertTrue(f["fields"]["has_password"])
        self.assertNotIn("topsecret", json.dumps(f))
        self.call("proxies.set_upstream", sid="Proxy-2", proto="socks5",
                  fields={"name": "S", "address": "198.51.100.77", "port": 1090, "username": "demo", "password": None})
        self.assertIn("topsecret", self.p2.cfg["url"])
        self.assertIn(":1090", self.p2.cfg["url"])
        self.assertIn("1-65535", self.refused("proxies.set_upstream", "bad_args", sid="Proxy-2", proto="socks5",
                                              fields={"address": "198.51.100.77", "port": 0}))
        self.refused("proxies.set_upstream", "bad_args", sid="Proxy-2", proto="socks5", link="socks5://broken")

    def test_wireguard_editor_requires_keys_and_detects_amneziawg(self):
        self.assertIn("PrivateKey", self.refused("proxies.set_upstream", "bad_args", sid="Proxy-3", proto="wireguard",
                                                 fields={"public_key": PUB, "address": "198.51.100.4", "port": 51820}))
        self.assertIn("PublicKey", self.refused("proxies.set_upstream", "bad_args", sid="Proxy-3", proto="wireguard",
                                                fields={"private_key": PRIV, "address": "198.51.100.4", "port": 51820}))
        r = self.call("proxies.parse_conf", text=AWG_CONF, kind="wireguard")
        self.assertEqual((r["kind"], r["switched_to_awg"]), ("amneziawg", True))
        self.assertEqual(r["fields"]["private_key"], PRIV)
        self.call("proxies.set_upstream", sid="Proxy-3", proto="amneziawg", fields=r["fields"])
        self.assertTrue(self.p3.cfg["url"].startswith("amneziawg://"))
        form = self.call("proxies.upstream_form", sid="Proxy-3")["form"]
        self.assertTrue(form["fields"]["has_private_key"])
        self.assertNotIn(PRIV, json.dumps(form))
        # a masked key (null) keeps the saved one; .conf export carries it (explicit action)
        f = dict(r["fields"], private_key=None, port=51900)
        self.call("proxies.set_upstream", sid="Proxy-3", proto="amneziawg", fields=f)
        self.assertIn(PRIV, self.call("proxies.export_conf", sid="Proxy-3", fields=f, kind="amneziawg")["text"])
        self.assertIn("51900", self.call("proxies.get", sid="Proxy-3")["node"]["upstream_summary"])

    # ── delete ──
    def test_delete_check_reports_protected_and_last(self):
        self.app._node_lock_reason = lambda inst: "закреплён" if inst is self.p1 else ""
        d = self.call("proxies.delete_check", sids=["Proxy-1", "Proxy-2"])
        self.assertEqual([x["sid"] for x in d["locked"]], ["Proxy-1"])
        self.assertFalse(d["last"])
        self.assertIsNone(d["workspace"])
        self.assertEqual([x["port"] for x in d["names"]], [1081, 1082])
        self.assertTrue(self.call("proxies.delete_check", sids=["Proxy-1", "Proxy-2", "Proxy-3"])["last"])
        self.refused("proxies.ws_remove", "bad_args", sids=["Proxy-2"])

    # ── batch of .conf / subscription: the links never leave the host ──
    def test_conf_batch_rows_have_no_keys_and_the_token_carries_the_links(self):
        items = conf_batch.read_text(WG_CONF + "\n" + WG_CONF.replace("198.51.100.40", "198.51.100.41"))
        raw = [{"source": "", "name": i.name, "kind": i.kind, "provider": i.provider, "url": i.url,
                "endpoint": i.endpoint, "error": i.error} for i in items] + [{"name": "bad", "error": "нет ключа"}]
        d = self.call("conf_batch.read", items=raw)
        self.assertEqual(len(d["rows"]), 3)
        self.assertEqual(d["rows"][2]["badge"], "!")
        self.assertFalse(d["rows"][2]["checked"])
        self.assertNotIn(PRIV, json.dumps(d))
        self.assertNotIn("wireguard://", json.dumps(d))
        got = []
        self.app.add_conf_batch = lambda chosen: got.extend(chosen) or [self.p3]
        self.call("conf_batch.add", token=d["token"], items=[{"i": 0, "name": "Пакет 1"}, {"i": 2}])
        self.assertEqual([(i.name, i.url.startswith("wireguard://")) for i in got], [("Пакет 1", True)])
        self.refused("conf_batch.add", "not_found", token=d["token"], items=[0])     # one use

    def test_subscription_preview_counts_and_add(self):
        lines = [f"vless://{UUID[:-2]}{k:02d}@sub{k}.example.org:443?type=tcp&security=tls#S{k}" for k in range(3)]
        d = self.call("subscriptions.preview", url="https://example.org/sub/TOKEN", lines=lines + [VLESS, "vless://broken"],
                      unsupported_extra=2, route="напрямую")
        self.assertEqual((d["count"], d["duplicates"], d["invalid"], d["unsupported"]), (3, 1, 1, 2))
        self.assertEqual(d["url_host"], "https://example.org")
        self.assertNotIn("TOKEN", json.dumps(d))
        self.app.add_subscription_proxies = mock.Mock(return_value={
            "ports": [1084], "group_id": None, "group_name": "Unsorted", "subscription": {"id": "sub_1"}, "instances": [self.p3]})
        r = self.call("subscriptions.add", token=d["token"], start_after=True)
        self.assertEqual(r["created"], ["Proxy-3"])
        args = self.app.add_subscription_proxies.call_args.args
        self.assertEqual((len(args[1]), args[4]), (3, True))
        e = self.call("subscriptions.preview", url="https://example.org/e", lines=[VLESS])
        self.refused("subscriptions.add", "sub_no_links", token=e["token"])
        self.refused("subscriptions.preview", "sub_bad_url", url="ftp://x")


if __name__ == "__main__":
    unittest.main()
