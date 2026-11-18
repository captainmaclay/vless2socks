"""host_web/overview.py, part 2: edge cases and refusals of the Overview ops of the main window web UI (what
test_host_web_overview.py does not cover): order parsing edges, bad / unknown arguments of every op (bad_args /
not_found, nothing changed), WorkSpace ops, reserved nodes in the delete preview, the menu of a bridge, the op
registry (no danger op, tk flags), no secrets with a password link. Same light Tk app (withdrawn root, temp
settings, nothing started, no network, no IPC)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import host_web
import proxy_groups
import proxy_watcher
import settings_manager
import workspaces
from host_web import WebError
from host_web import overview as hov
from tests.test_host_web_overview import _App
from tests.test_proxy_groups import _release_tk

VLESS = "vless://00000000-0000-0000-0000-000000000000@192.0.2.1:443?security=reality#Demo"
SOCKS_PW = "socks5://demo:TopSecretPw77@192.0.2.9:1080#S"


class HostWebOverview2Test(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hweb_ov2_"))
        self.patches = [mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json"),
                        mock.patch.object(gui.messagebox, "showerror"),
                        mock.patch.object(gui.messagebox, "showinfo"),
                        mock.patch.object(gui.messagebox, "askyesno", return_value=False),
                        mock.patch.object(host_web, "_loaded", True)]
        for p in self.patches:
            p.start()
        self.app = _App()
        self.p = [self.add(1081 + i, f"P{i}", url=VLESS if i % 2 == 0 else SOCKS_PW) for i in range(4)]

    def tearDown(self):
        for i in list(self.app.instances):
            i.running = False
        try:
            self.app.destroy()
        except Exception:
            pass
        _release_tk(self)
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, port, name, url=""):
        cfg = {"name": name, "url": url, "listen": f"127.0.0.1:{port}", "order": port - 1080,
               "sid": f"Proxy-{port - 1080}"}
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        inst.start_async = mock.Mock()
        inst.stop_async = mock.Mock()
        self.app.instances.append(inst)
        return inst

    def call(self, op_name, **args):
        res = host_web._OPS[op_name]["fn"](self.app, dict(args))
        res.setdefault("ok", True)
        return res

    def refused(self, op_name, code=None, **args):
        with self.assertRaises(WebError) as cm:
            self.call(op_name, **args)
        if code:
            self.assertEqual(cm.exception.code, code, cm.exception.text)
        return cm.exception.text

    def cards(self, st):
        return [r for r in st["rows"] if r["kind"] == "card"]

    # ── order parsing ──
    def test_parse_order_edges(self):
        self.assertEqual(hov.parse_order(" 2,5 "), 2.5)
        self.assertEqual(hov.parse_order("0"), 0.0)
        self.assertEqual(hov.parse_order(3), 3.0)
        for bad in ("nan", "inf", "-inf", "", None, "1,2,3", "abc"):
            with self.assertRaises(WebError, msg=repr(bad)) as cm:
                hov.parse_order(bad)
            self.assertEqual(cm.exception.code, "bad_args")
            self.assertIn("корректное число", cm.exception.text)
        with self.assertRaises(WebError) as cm:
            hov.parse_order("-0.1")
        self.assertIn("отрицательным", cm.exception.text)

    # ── refusals change nothing ──
    def test_set_refusals_bad_args_and_not_found(self):
        for sids in ([], "Proxy-1", None):
            self.refused("overview.set", "bad_args", sids=sids, set={"killswitch": True})
        self.refused("overview.set", "not_found", sids=["Proxy-99"], set={"killswitch": True})
        self.refused("overview.set", "bad_args", sids=["Proxy-1"], set={})
        self.refused("overview.set", "bad_args", sids=["Proxy-1"], set="name")
        self.refused("overview.set", "not_found", sids=["Proxy-1"], set={"group": {"id": "nope", "member": True}})
        self.refused("overview.set", "not_found", sids=["Proxy-1"], set={"add_group": "nope"})
        self.refused("overview.set", "not_found", sids=["Proxy-1"], set={"workspace": {"id": "nope", "member": True}})
        self.refused("overview.set", "bad_args", sids=["Proxy-1"], set={"order": "nan"})
        self.assertFalse(self.p[0].cfg.get("killswitch", False))
        self.assertEqual(self.p[0].cfg["order"], 1)
        self.assertEqual(self.app.saved, 0)

    def test_name_is_stripped_and_cut(self):
        self.call("overview.set", sids=["Proxy-2"], set={"name": "  " + "Я" * 250 + "  "})
        self.assertEqual(self.p[1].cfg["name"], "Я" * 200)

    def test_group_ops_unknown_and_bad_mode(self):
        self.refused("groups.rename", "not_found", id="nope", name="X")
        self.refused("groups.delete_preview", "not_found", id="nope")
        self.refused("groups.delete", "not_found", id="nope", mode="only")
        g = self.call("groups.create", name="G", add_sids=["Proxy-1", "Proxy-3"])
        self.assertEqual(g["added"], 2)
        self.refused("groups.delete", "bad_args", id=g["group"]["id"], mode="bogus")
        self.assertIsNotNone(proxy_groups.get_group(g["group"]["id"]))
        self.refused("groups.create", "not_found", name="H", add_sids=["Proxy-99"])
        lst = self.call("groups.list")
        self.assertEqual([(x["name"], x["count"]) for x in lst["groups"]], [("G", 2), ("H", 0)])
        self.assertTrue(lst["suggest"])
        self.refused("groups.rename", "taken", id=g["group"]["id"], name="h")

    def test_view_and_tabs_refusals(self):
        self.refused("overview.view", "bad_args", mode="bogus")
        self.refused("overview.view", "bad_args", mode="group:nope")
        self.refused("overview.tabs", "bad_args", open=["nope"])
        self.assertEqual(self.call("overview.state")["view"]["mode"], "list")
        pick = self.call("overview.tab_picker")
        self.assertEqual(set(pick), {"system", "types", "groups", "ok"})
        for row in pick["system"] + pick["types"]:
            self.assertEqual(set(row) >= {"id", "title", "icon", "count", "open"}, True, row)
        self.assertFalse(any(r["open"] for r in pick["system"]))

    def test_reorder_refusals(self):
        self.refused("overview.reorder", "bad_args", keys=[])
        self.refused("overview.reorder", "not_found", keys=["Proxy-1", "Proxy-99"])
        self.assertEqual(self.app.saved, 0)

    def test_node_ops_unknown_sid(self):
        for op_name in ("overview.menu", "overview.names", "overview.globe", "overview.chrome", "overview.mod_menu"):
            self.refused(op_name, "not_found", sid="Proxy-99", idx=0)
        self.refused("overview.check_ip", "not_found", sids=["Proxy-99"])
        self.refused("overview.delete_preview", "bad_args", sids=[])
        self.refused("overview.ws_remove", "bad_args", sids=[])

    def test_mod_menu_without_items_and_unknown_mod(self):
        self.refused("overview.mod_menu", "not_found", sid="Proxy-1", idx=0)
        self.refused("overview.mod_menu", "not_found", sid="Proxy-1", idx=-1)
        self.refused("overview.mod_action", "not_found", mod="nomod", ref="button:x")
        self.assertEqual(self.call("overview.menu", sid="Proxy-1")["mod_items"], [])

    # ── WorkSpace ──
    def test_workspace_ops(self):
        self.assertEqual(self.call("overview.ws_list")["current"], "")
        self.refused("overview.ws_remove", "bad_args", sids=["Proxy-1"])           # no WorkSpace shown
        self.refused("overview.ws_set_proxies", "not_found", sids=["Proxy-1"], ws="nope", member=True)
        self.refused("overview.ws_create", "not_found", add_group="nope")
        ws = self.call("overview.ws_create", add_sids=["Proxy-1"])["workspace"]
        self.assertRegex(ws["name"], r"^WorkSpace\d+$")
        g = self.call("groups.create", name="WG", add_sids=["Proxy-3"])["group"]
        self.refused("overview.ws_set_group", "not_found", group="nope", ws=ws["id"], member=True)
        self.refused("overview.ws_set_group", "not_found", group=g["id"], ws="nope", member=True)
        self.assertTrue(self.call("overview.ws_set_group", group=g["id"], ws=ws["id"], member=True)["changed"])
        proxy_watcher.set_scope(ws["id"])
        lst = self.call("overview.ws_list")
        self.assertEqual(lst["current"], ws["id"])
        self.assertEqual(lst["workspaces"][0]["groups"], [g["id"]])
        st = self.call("overview.state")
        self.assertEqual(sorted(c["sid"] for c in self.cards(st)), ["Proxy-1", "Proxy-3"])
        self.assertEqual(st["counts"]["total"], 2)
        self.call("overview.ws_set_proxies", sids=["Proxy-2"], ws=ws["id"], member=True)
        self.assertIn("Proxy-2", [c["sid"] for c in self.cards(self.call("overview.state"))])
        self.call("overview.ws_set_proxies", sids=["Proxy-2"], ws=ws["id"], member=False)
        self.assertNotIn("Proxy-2", [c["sid"] for c in self.cards(self.call("overview.state"))])
        menu = self.call("overview.menu", sid="Proxy-1")
        self.assertEqual([(w["id"], w["member"]) for w in menu["workspaces"]], [(ws["id"], True)])
        self.assertEqual(workspaces.get(ws["id"])["name"], ws["name"])

    # ── delete preview ──
    def test_delete_preview_reserved_and_locked(self):
        with mock.patch.object(gui.ProxyInstance, "is_reserved", lambda inst: inst is self.p[1]), \
                mock.patch.object(gui.ProxyInstance, "reserve_reason", lambda inst: "зарезервирован цепочкой Офис"):
            self.app._node_lock_reason = lambda inst: "закреплён" if inst is self.p[0] else ""
            d = self.call("overview.delete_preview", sids=["Proxy-1", "Proxy-2", "Proxy-3"])
        self.assertEqual([x["sid"] for x in d["items"]], ["Proxy-1", "Proxy-2", "Proxy-3"])
        self.assertEqual(d["locked"], [{"sid": "Proxy-1", "name": "P0", "port": 1081, "reason": "закреплён"}])
        self.assertEqual(d["reserved"], [{"sid": "Proxy-2", "name": "P1", "port": 1082, "reason": "зарезервирован цепочкой Офис"}])
        self.assertFalse(d["last"])
        self.assertIsNone(d["ws"])

    # ── card menu ──
    def test_menu_flags_and_a_bridge_cannot_use_on_bridge(self):
        m = self.call("overview.menu", sid="Proxy-2")
        self.assertEqual([f["id"] for f in m["flags"]], [c["id"] for c in proxy_groups.FLAG_CATEGORIES])
        self.assertFalse(m["onbridge"]["on"])
        self.assertFalse(m["onbridge"]["disabled"])
        self.call("overview.set", sids=["Proxy-2"], set={"bridge": True})
        m = self.call("overview.menu", sid="Proxy-2")
        self.assertTrue(next(f for f in m["flags"] if f["id"] == "sys:bridge")["on"])
        self.assertTrue(m["onbridge"]["disabled"])
        self.assertEqual(m["classic_migrate_n"], 0)
        self.assertEqual(m["killswitch"], False)
        self.assertEqual(m["apps"], [])

    def test_watcher_unknown_target_and_stop_outside_with_nothing(self):
        for key in ("", "group:", "bogus", "ws:"):
            self.refused("watcher.target", "bad_args", key=key)
        self.assertEqual(self.call("watcher.state")["targets"], [proxy_watcher.ALL])
        # the test app lacks the VlessApp class constant used by stop_outside_pool
        with mock.patch.object(_App, "AR_STOP_BATCH", getattr(gui.VlessApp, "AR_STOP_BATCH", 6), create=True):
            self.assertEqual(self.call("watcher.stop_outside")["stopping"], 0)

    # ── registry / secrets ──
    def test_registry_no_danger_op_and_tk_flags(self):
        mine = {k: v for k, v in host_web._OPS.items() if k.split(".")[0] in ("overview", "groups", "watcher")}
        for name in ("overview.state", "overview.set", "overview.menu", "overview.migrate", "groups.delete",
                     "watcher.auto_rotation", "overview.mod_action", "overview.ws_create"):
            self.assertIn(name, mine)
        self.assertEqual([k for k, v in mine.items() if v["danger"]], [])
        self.assertEqual([k for k, v in mine.items() if not v["tk"]], ["overview.tg_link"])

    def test_no_password_or_link_in_any_reply(self):
        self.call("groups.create", name="G", add_sids=["Proxy-2"])
        gid = proxy_groups.load_groups()[0]["id"]
        replies = [self.call("overview.state"), self.call("overview.state", reveal_host_ip=True),
                   self.call("overview.menu", sid="Proxy-2"), self.call("overview.names", sid="Proxy-2"),
                   self.call("overview.delete_preview", sids=["Proxy-2", "Proxy-4"]),
                   self.call("groups.delete_preview", id=gid), self.call("groups.list"), self.call("watcher.state"),
                   self.call("overview.tab_picker")]
        self.call("overview.view", mode="groups")
        replies.append(self.call("overview.state"))
        text = json.dumps(replies, ensure_ascii=False)
        for s in ("TopSecretPw77", "socks5://", "vless://", "00000000-0000-0000-0000-000000000000"):
            self.assertNotIn(s, text)

    def test_handle_unknown_op_and_bad_json(self):
        self.app._ipc_on_gui = lambda fn: fn()
        d = json.loads(host_web.handle(self.app, json.dumps({"op": "overview.nope", "args": {}})))
        self.assertFalse(d["ok"])
        self.assertEqual(d["code"], "unknown_op")
        d = json.loads(host_web.handle(self.app, "{not json"))
        self.assertFalse(d["ok"])
        d = json.loads(host_web.handle(self.app, json.dumps({"op": "overview.set", "args": {"sids": ["Proxy-99"], "set": {"name": "x"}}})))
        self.assertEqual(d["code"], "not_found")


if __name__ == "__main__":
    unittest.main()
