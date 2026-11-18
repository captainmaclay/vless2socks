"""host_web/overview.py: the Overview ops of the main window web UI over a light Tk app (withdrawn root, temp
settings, no proxies started, no network, no IPC). The rows come from the real Tk model builders."""

import inspect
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
import ordering
import proxy_groups
import proxy_watcher
import settings_manager
import workspaces
from host_web import WebError
from host_web import overview as hov
from tests.test_proxy_groups import _GroupsTestApp, _release_tk

_EXTRA = ["set_watcher_enabled", "toggle_watcher_target", "_sync_watcher_rows", "toggle_auto_rotation",
          "_auto_rotation_cards", "close_watcher_menu", "stop_outside_pool", "_auto_rotation_switched_on",
          "_style_watcher_button", "watcher_refresh", "prompt_reorder_proxy", "prompt_rename_proxy"]


class _App(_GroupsTestApp):
    """The groups test app + the Watcher methods; starts are only recorded."""

    def __init__(self):
        super().__init__()
        self.watcher_targets = [proxy_watcher.ALL]
        self.watcher_enabled = False
        self.watcher_reviver = proxy_watcher.Reviver()
        self._watcher_menu_open = False
        self._watcher_pills = {}
        self.started = []

    def _watcher_tick(self):
        pass

    def _auto_rotation_tick(self):
        pass

    def start_proxies_throttled(self, instances, on_launched=None):
        q = [i for i in instances if not i.running and not i.is_transitioning and not gui.node_reserved(i)]
        self.started.extend(q)
        return len(q)


for _n in _EXTRA:
    if hasattr(gui.VlessApp, _n) and not hasattr(_GroupsTestApp, _n):
        setattr(_App, _n, inspect.getattr_static(gui.VlessApp, _n))


VLESS = "vless://00000000-0000-0000-0000-000000000000@192.0.2.1:443?security=reality#Demo"


class HostWebOverviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hweb_ov_"))
        self.patches = [mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json"),
                        mock.patch.object(gui.messagebox, "showerror"),
                        mock.patch.object(gui.messagebox, "showinfo"),
                        mock.patch.object(gui.messagebox, "askyesno", return_value=False)]
        self.patches.append(mock.patch.object(host_web, "_loaded", True))
        for p in self.patches:
            p.start()
        self.app = _App()
        self.p = [self.add(1081 + i, f"P{i}", url=VLESS if i % 2 == 0 else "socks5://192.0.2.9:1080") for i in range(4)]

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
        """One op of this module through the registry (the other tabs' modules are not loaded: they are theirs)."""
        res = host_web._OPS[op_name]["fn"](self.app, dict(args))
        res.setdefault("ok", True)
        return res

    def cards(self, st):
        return [r for r in st["rows"] if r["kind"] == "card"]

    # ── state / view ──
    def test_state_list_view_has_topology_and_cards_without_secrets(self):
        st = self.call("overview.state")
        kinds = [r["kind"] for r in st["rows"]]
        self.assertEqual(kinds[0], "topology")
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-1", "Proxy-2", "Proxy-3", "Proxy-4"])
        c = self.cards(st)[0]
        self.assertEqual(c["dot"], "down")
        self.assertEqual(c["toggle"]["state"], "start")
        self.assertIn("SOCKS5: 127.0.0.1:1081", c["ports"])
        self.assertEqual(st["view"]["mode"], "list")
        self.assertEqual(st["counts"], {"total": 4, "running": 0})
        text = json.dumps(st, ensure_ascii=False)
        self.assertNotIn("vless://", text)
        self.assertNotIn("socks5://192.0.2.9", text)
        self.assertEqual(st["rows"][0]["stages"][0]["title"], "🖥 host")

    def test_host_ip_masked_unless_revealed(self):
        self.app._host_ip = "198.51.100.7"
        st = self.call("overview.state")
        self.assertEqual(st["rows"][0]["stages"][0]["value"], gui.HOST_IP_MASK)
        self.assertTrue(st["rows"][0]["eye"])
        st = self.call("overview.state", reveal_host_ip=True)
        self.assertEqual(st["rows"][0]["stages"][0]["value"], "198.51.100.7")

    def test_groups_view_sections_unsorted_and_empty_group_hint(self):
        a = self.call("groups.create", name="Alpha", add_sids=["Proxy-1"])["group"]
        self.call("groups.create", name="Empty")
        self.call("overview.view", mode="groups")
        st = self.call("overview.state")
        heads = [(r["name"], r["count"]) for r in st["rows"] if r["kind"] == "header"]
        self.assertEqual(heads[0], ("Alpha", 1))
        self.assertEqual(heads[1], ("Empty", 0))
        self.assertEqual(heads[2][1], 3)                                    # Unsorted
        i = next(n for n, r in enumerate(st["rows"]) if r["kind"] == "header" and r["name"] == "Empty")
        self.assertEqual(st["rows"][i + 1]["kind"], "hint")
        alpha = next(r for r in st["rows"] if r["kind"] == "header" and r["key"] == a["id"])
        self.assertEqual(alpha["menu"], "group")
        self.assertTrue(alpha["renamable"])
        # the Tk view is untouched (own web key)
        self.assertEqual(proxy_groups.get_view_mode(), "list")

    def test_filter_by_type_running_first_and_sort_default(self):
        self.p[3].running = self.p[3].healthy = True
        st = self.call("overview.state")
        self.assertEqual(self.cards(st)[0]["sid"], "Proxy-4")              # running first (default on)
        self.call("overview.view", running_first=False)
        st = self.call("overview.state")
        self.assertEqual(self.cards(st)[0]["sid"], "Proxy-1")
        self.call("overview.view", filter_ref="type:socks5")
        st = self.call("overview.state")
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-2", "Proxy-4"])
        self.assertEqual(st["view"]["filter_target"]["key"], "socks5")
        self.call("overview.view", sort_default=True)
        self.assertTrue(ordering.is_default(settings_manager.get_setting))

    def test_tabs_open_close_order_and_system_category(self):
        g = self.call("groups.create", name="G")["group"]
        r = self.call("overview.tabs", open=["sys:system", g["id"]])
        self.assertEqual([t["id"] for t in r["tabs"]], ["sys:system", g["id"]])
        self.assertEqual(r["view"]["mode"], f"group:{g['id']}")
        self.call("overview.tabs", order=[g["id"], "sys:system"])
        self.call("overview.view", mode="group:sys:system")
        st = self.call("overview.state")
        self.assertEqual(st["rows"][0]["kind"], "header")                 # no topology on a category tab
        self.assertTrue(any(r["kind"] == "hint" for r in st["rows"]))      # no SystemProxy yet
        self.call("overview.set", sids=["Proxy-2"], set={"system_proxy": True})
        st = self.call("overview.state")
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-2"])
        self.assertEqual(st["visible"], ["Proxy-2"])
        r = self.call("overview.tabs", close="sys:system")
        self.assertEqual(r["view"]["mode"], "groups")
        self.assertEqual([t["id"] for t in r["tabs"]], [g["id"]])
        pick = self.call("overview.tab_picker")
        self.assertEqual(next(s for s in pick["system"] if s["id"] == "sys:system")["count"], 1)
        self.assertTrue(pick["groups"][0]["open"])

    def test_bad_view_and_order(self):
        with self.assertRaises(WebError):
            self.call("overview.view", mode="group:nope")
        with self.assertRaises(WebError) as e:
            self.call("overview.set", sids=["Proxy-1"], set={"order": "-1"})
        self.assertIn("отрицательным", e.exception.text)
        with self.assertRaises(WebError):
            self.call("overview.set", sids=["Proxy-1"], set={"order": "abc"})
        self.call("overview.set", sids=["Proxy-1"], set={"order": "1,5"})
        self.assertEqual(self.p[0].cfg["order"], 1.5)

    # ── node settings ──
    def test_set_name_killswitch_flags_groups(self):
        g = self.call("groups.create", name="Grp")["group"]
        r = self.call("overview.set", sids=["Proxy-1", "Proxy-2"], set={"add_group": g["id"]})
        self.assertEqual((r["added"], r["already"]), (2, 0))
        r = self.call("overview.set", sids=["Proxy-1", "Proxy-2"], set={"add_group": g["id"]})
        self.assertEqual((r["added"], r["already"]), (0, 2))
        self.call("overview.set", sids=["Proxy-1"], set={"name": "  Новое  ", "killswitch": True})
        self.assertEqual(self.p[0].cfg["name"], "Новое")
        st = self.call("overview.state")
        c = next(c for c in self.cards(st) if c["sid"] == "Proxy-1")
        self.assertEqual(c["name"], "Новое")
        kinds = [b["kind"] for b in c["badges"]]
        self.assertIn("ks", kinds)
        self.assertIn("group", kinds)                                     # list view: 📁 badge
        self.call("overview.set", sids=["Proxy-1"], set={"clear_groups": True})
        self.assertEqual(proxy_groups.group_ids_of(self.p[0].cfg), [])
        self.call("overview.set", sids=["Proxy-3"], set={"work_proxy": True, "telegram_proxy": True})
        m = self.call("overview.menu", sid="Proxy-3")
        flags = {f["id"]: f["on"] for f in m["flags"]}
        self.assertTrue(flags["sys:work"] and flags["sys:telegram"])
        self.assertFalse(flags["sys:system"])
        self.assertEqual(m["groups"][0]["member"], False)

    def test_system_proxy_off_refused_while_route_locked(self):
        self.call("overview.set", sids=["Proxy-1"], set={"system_proxy": True})
        with mock.patch.object(gui.ProxyInstance, "_route_lock_reason", return_value="закреплён за профилем"):
            r = self.call("overview.set", sids=["Proxy-1"], set={"system_proxy": False})
        self.assertEqual(r["refused"][0]["reason"], "закреплён за профилем")
        self.assertTrue(self.p[0].is_system_proxy())
        gui.messagebox.showerror.assert_not_called()

    def test_start_stop_bulk(self):
        r = self.call("overview.start", sids=["Proxy-1", "Proxy-2"])
        self.assertEqual(r["queued"], 2)
        self.p[0].running = True
        r = self.call("overview.stop", sids=["Proxy-1", "Proxy-2"])
        self.assertEqual(r["stopped"], 1)
        self.p[0].stop_async.assert_called_once()
        r = self.call("overview.start", all=True)
        self.assertEqual(r["queued"], 3)

    def test_reorder_turns_sort_default_off_and_saves_dnd_pos(self):
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, True)
        self.call("overview.view", running_first=False)
        self.call("overview.reorder", keys=["Proxy-3", "Proxy-1", "Proxy-2", "Proxy-4"])
        self.assertFalse(ordering.is_default(settings_manager.get_setting))
        st = self.call("overview.state")
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-3", "Proxy-1", "Proxy-2", "Proxy-4"])
        self.assertGreater(self.app.saved, 0)

    # ── groups ──
    def test_group_errors_rename_and_delete_modes(self):
        a = self.call("groups.create", name="Alpha", add_sids=["Proxy-1", "Proxy-2"])["group"]
        b = self.call("groups.create", name="Beta", add_sids=["Proxy-2"])["group"]
        with self.assertRaises(WebError) as e:
            self.call("groups.create", name="alpha")
        self.assertEqual(e.exception.code, "taken")
        with self.assertRaises(WebError) as e:
            self.call("groups.create", name="   ")
        self.assertEqual(e.exception.code, "bad_args")
        with self.assertRaises(WebError):
            self.call("groups.rename", id=a["id"], name="Beta")
        self.call("groups.rename", id=a["id"], name="Alpha2")
        prev = self.call("groups.delete_preview", id=a["id"])
        self.assertEqual([x["sid"] for x in prev["exclusive"]], ["Proxy-1"])
        self.assertEqual([x["sid"] for x in prev["shared"]], ["Proxy-2"])
        with mock.patch.object(gui.ProxyInstance, "destroy"):
            r = self.call("groups.delete", id=a["id"], mode="with_proxies")
        self.assertEqual(r["deleted_proxies"], ["Proxy-1"])
        self.assertEqual([i.cfg["sid"] for i in self.app.instances], ["Proxy-2", "Proxy-3", "Proxy-4"])
        r = self.call("groups.delete", id=b["id"], mode="only")
        self.assertEqual(r["deleted_proxies"], [])
        self.assertEqual(proxy_groups.load_groups(), [])
        self.assertEqual(len(self.app.instances), 3)

    # ── delete / WorkSpace ──
    def test_delete_preview_and_workspace_remove(self):
        prev = self.call("overview.delete_preview", sids=["Proxy-1", "Proxy-2", "Proxy-3", "Proxy-4"])
        self.assertTrue(prev["last"])
        self.assertIsNone(prev["ws"])
        ws = self.call("overview.ws_create", add_sids=["Proxy-1", "Proxy-2"])["workspace"]
        proxy_watcher.set_scope(ws["id"])
        st = self.call("overview.state")
        self.assertEqual(st["scope"]["id"], ws["id"])
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-1", "Proxy-2"])
        prev = self.call("overview.delete_preview", sids=["Proxy-1"])
        self.assertEqual(prev["ws"]["id"], ws["id"])
        self.call("overview.ws_remove", sids=["Proxy-1"])
        st = self.call("overview.state")
        self.assertEqual([c["sid"] for c in self.cards(st)], ["Proxy-2"])
        self.assertEqual(len(self.app.instances), 4)                    # still in the app
        m = self.call("overview.menu", sid="Proxy-2")
        self.assertTrue(m["workspaces"][0]["member"])
        g = self.call("groups.create", name="WG")["group"]
        self.assertTrue(self.call("overview.ws_set_group", group=g["id"], ws=ws["id"], member=True)["changed"])
        self.assertIn(g["id"], workspaces.get(ws["id"])["groups"])

    # ── Watcher ──
    def test_watcher_state_targets_and_auto_rotation(self):
        g = self.call("groups.create", name="Watched", add_sids=["Proxy-1"])["group"]
        w = self.call("watcher.state")
        self.assertTrue(w["menu"]["all"]["checked"])
        self.assertEqual(w["pills"][0]["key"], proxy_watcher.FLAG_TELEGRAM)
        w = self.call("watcher.target", key=proxy_watcher.group_key(g["id"]))
        self.assertEqual(w["targets"], [proxy_watcher.group_key(g["id"])])
        self.assertFalse(w["menu"]["all"]["checked"])
        w = self.call("watcher.set", enabled=True)
        self.assertTrue(w["enabled"])
        with mock.patch.object(self.app, "after"):
            w = self.call("watcher.auto_rotation", on=True)
        self.assertTrue(w["auto_rotation"]["enabled"])
        self.assertIn("outside", w)
        self.assertFalse(w["menu"]["groups"][0]["checked"])               # greyed while rotating
        with mock.patch.object(self.app, "after"):
            w = self.call("watcher.auto_rotation", on=False)
        self.assertFalse(w["auto_rotation"]["enabled"])
        with self.assertRaises(WebError):
            self.call("watcher.target", key="bogus")

    def test_names_menu_check_ip_rev(self):
        names = self.call("overview.names", sid="Proxy-1")["lines"]
        self.assertEqual(names[0]["value"], "Proxy-1")
        self.assertEqual(names[2]["value"], ":1081")
        r = self.call("overview.check_ip", sids=["Proxy-1"])
        self.assertEqual((r["checked"], r["skipped"]), (0, 1))            # stopped: skipped
        r1 = self.call("overview.rev")["rev"]
        self.p[0].running = True
        self.assertNotEqual(self.call("overview.rev")["rev"], r1)
        with self.assertRaises(WebError) as e:
            self.call("overview.menu", sid="Proxy-99")
        self.assertEqual(e.exception.code, "not_found")

    def test_handle_reply_is_one_json_line(self):
        self.app._ipc_on_gui = lambda fn: fn()          # the real one waits for the Tk loop of the running app
        raw = host_web.handle(self.app, json.dumps({"op": "overview.state", "args": {}}))
        self.assertNotIn("\n", raw)
        d = json.loads(raw)
        self.assertTrue(d["ok"], d)
        raw = host_web.handle(self.app, json.dumps({"op": "groups.create", "args": {"name": ""}}))
        self.assertEqual(json.loads(raw)["code"], "bad_args")


if __name__ == "__main__":
    unittest.main()
