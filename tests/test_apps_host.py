"""Host side of the mod "Приложения" (apps_model.py, MODS_CONTRACT.md): the Overview category "📦 Приложения",
the "📦 Приложения ›" cascade of the proxy-card menu, the NODE fields the mod filters by, the move of the old
"TUN для приложений" (cfg "appTun") into the mod, and the atomic write of settings.json. Tk only withdrawn, no
window is shown, menus never pop up (tk_popup is faked), the mod is never started (mod_host faked)."""

import inspect
import json
import os
import threading
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest import mock

import apps_model
import gui
import proxy_groups
import settings_manager
from overview_view import CardModel, HeaderModel, HintModel
from tests.gui_base import _Base

APPS = proxy_groups.APPS_CATEGORY_ID


def _labels(menu):
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) != "separator"]


def _cascade(app, menu, label):
    """The submenu of the cascade entry `label` of `menu`."""
    for i in range(menu.index("end") + 1):
        if menu.type(i) == "cascade" and menu.entrycget(i, "label") == label:
            return app.nametowidget(menu.entrycget(i, "menu"))
    raise AssertionError(f"no cascade {label!r} in {_labels(menu)}")


class _AppsBase(_Base):
    def setUp(self):
        super().setUp()
        # the real background runner (the test app has no UI queue: say() logs nothing)
        self.app._run_bg = gui.VlessApp._run_bg.__get__(self.app)

    def proxy(self, port, name, sid, url="vless://u@h:443", **extra):
        cfg = {"name": name, "url": url, "listen": f"127.0.0.1:{port}", "order": port, "sid": sid, **extra}
        inst = gui.ProxyInstance(self.app, cfg, len(self.app.instances))
        self.app.instances.append(inst)
        return inst

    def apps(self):
        """Приложение1: Discord (VLESS: Proxy-2, Proxy-1; WireGuard: Proxy-3), Telegram (no subgroups)."""
        data = apps_model.empty()
        inst = apps_model.add_instance(data)
        discord = apps_model.add_app(data, inst["id"], "Discord.exe")
        apps_model.set_proxies(discord, "vless", ["Proxy-2", "Proxy-1"])
        apps_model.set_proxies(discord, "wireguard", ["Proxy-3"])
        apps_model.add_app(data, inst["id"], "Telegram.exe")
        return apps_model.save(data)

    def rows(self, mode):
        self.app.overview_view_mode = mode
        self.app.refresh_overview()
        self.app.update_idletasks()
        return self.app.overview_view.rows


class CategoryTest(_AppsBase):
    def test_category_has_no_flag_and_is_last_system_category(self):
        cat = proxy_groups.system_category(APPS)
        self.assertEqual(cat, {"id": "sys:apps", "name": "Приложения", "icon": "📦", "check": ""})
        ids = [i for i in proxy_groups.SYSTEM_IDS if not i.startswith(proxy_groups.TYPE_PREFIX)]
        self.assertEqual(ids[-1], APPS)                                   # the proxy types come after it (08.11.2026)
        self.assertNotIn(cat, proxy_groups.FLAG_CATEGORIES)
        self.assertTrue(proxy_groups.is_system_category(APPS))
        self.assertEqual(apps_model.CATEGORY_ID, APPS)

    def test_members_are_the_proxies_of_the_subgroups_and_follow_settings(self):
        p1, p2, p4 = self.proxy(1081, "a", "Proxy-1"), self.proxy(1082, "b", "Proxy-2"), self.proxy(1084, "d", "Proxy-4")
        self.assertFalse(proxy_groups.in_system_category(APPS, p1))
        data = self.apps()
        self.assertEqual([proxy_groups.in_system_category(APPS, p) for p in (p1, p2, p4)], [True, True, False])
        # the mod changes settings.json: the cached answer follows the file
        apps_model.set_proxies(data["instances"][0]["apps"][0], "vless", ["Proxy-4"])
        apps_model.save(data)
        self.assertEqual([proxy_groups.in_system_category(APPS, p) for p in (p1, p2, p4)], [False, False, True])
        self.assertFalse(proxy_groups.in_system_category(APPS, SimpleNamespace(cfg={})))
        self.assertFalse(proxy_groups.in_system_category(APPS, object()))

    def test_tab_can_be_opened_and_visible_instances_are_members(self):
        p1, _p4 = self.proxy(1081, "a", "Proxy-1"), self.proxy(1084, "d", "Proxy-4")
        self.apps()
        self.assertEqual(proxy_groups.open_group_tabs([APPS]), [APPS])
        self.app.overview_view_mode = proxy_groups.group_view_mode(APPS)
        self.assertEqual(self.app._visible_instances(), [p1])


class OverviewTest(_AppsBase):
    def setUp(self):
        super().setUp()
        self.p1 = self.proxy(1081, "one", "Proxy-1")
        self.p2 = self.proxy(1082, "two", "Proxy-2")
        self.p3 = self.proxy(1083, "three", "Proxy-3", url="wireguard://x")
        self.p4 = self.proxy(1084, "four", "Proxy-4")

    def test_empty_tab_shows_hint(self):
        rows = self.rows(proxy_groups.group_view_mode(APPS))
        heads = [r for r in rows if isinstance(r, HeaderModel)]
        self.assertEqual([h.name for h in heads], ["Приложения"])
        self.assertIn(gui.t("apps_empty_hint"), [r.text for r in rows if isinstance(r, HintModel)])
        self.assertFalse([r for r in rows if isinstance(r, CardModel)])

    def test_tab_has_a_section_per_subgroup_with_cards_in_subgroup_order(self):
        self.apps()
        rows = [r for r in self.rows(proxy_groups.group_view_mode(APPS)) if isinstance(r, (HeaderModel, CardModel))]
        shown = [(r.name, r.count_text) if isinstance(r, HeaderModel) else r.key for r in rows]
        auto = gui.t("apps_sub_auto")
        self.assertEqual(shown, [
            ("Приложение1 › Discord · VLESS", f"(2)   discord1.vless · {auto}"), self.p2, self.p1,
            ("Приложение1 › Discord · WireGuard", f"(1)   discord1.wireguard · {auto}"), self.p3,
        ])
        heads = [r for r in rows if isinstance(r, HeaderModel)]
        self.assertTrue(heads[0].first)
        self.assertIsNone(heads[0].on_rename)                    # names are edited in the mod
        self.assertEqual([h.key for h in heads], ["apps:discord1.vless", "apps:discord1.wireguard"])

    def test_manual_instance_is_marked(self):
        data = self.apps()
        data["instances"][0]["auto"] = False
        apps_model.save(data)
        heads = [r for r in self.rows(proxy_groups.group_view_mode(APPS)) if isinstance(r, HeaderModel)]
        self.assertTrue(heads[0].count_text.endswith(gui.t("apps_sub_manual")))

    def test_groups_view_lists_apps_after_user_groups_only_when_they_have_proxies(self):
        g = proxy_groups.create_group("Alpha")
        self.p4.cfg["groups"] = [g["id"]]
        heads = [r.name for r in self.rows(proxy_groups.VIEW_GROUPS) if isinstance(r, HeaderModel)]
        self.assertFalse([h for h in heads if "›" in h])
        self.apps()
        rows = self.rows(proxy_groups.VIEW_GROUPS)
        heads = [r.name for r in rows if isinstance(r, HeaderModel)]
        self.assertEqual(heads[heads.index("Alpha") + 1:],
                         [gui.t("group_unsorted"), "Приложение1 › Discord · VLESS", "Приложение1 › Discord · WireGuard"])
        # a subgroup with no proxy shown is left out of the common view
        data = apps_model.load()
        apps_model.set_proxies(data["instances"][0]["apps"][0], "wireguard", ["Proxy-99"])
        apps_model.save(data)
        heads = [r.name for r in self.rows(proxy_groups.VIEW_GROUPS) if isinstance(r, HeaderModel)]
        self.assertNotIn("Приложение1 › Discord · WireGuard", heads)

    def test_cards_of_an_application_section_do_not_drag(self):
        self.apps()
        rows = self.rows(proxy_groups.group_view_mode(APPS))
        self.assertTrue(all(r.fixed_order for r in rows if isinstance(r, HeaderModel)))
        view = self.app.overview_view
        y = view.card_slots[self.p2][0][0] + view.CARD_H / 2
        view._drag_press(SimpleNamespace(x=view.PAD_X + view.px(3), y=y))
        self.assertIsNone(view._drag)

    def test_a_group_with_the_proxies_of_an_application_section_still_drags(self):
        self.apps()
        rows = self.rows(proxy_groups.VIEW_GROUPS)
        heads = [r for r in rows if isinstance(r, HeaderModel)]
        self.assertEqual([h.fixed_order for h in heads], [h.key.startswith("apps:") if h.key else False for h in heads])
        self.app.on_card_reorder([self.p1, self.p2])            # the same set as discord1.vless: a drop in the group
        self.assertIn("dnd_pos", self.p1.cfg)
        self.assertIn("dnd_pos", self.p2.cfg)

    def test_picker_counts_proxies_in_applications(self):
        self.apps()
        counts = sum(1 for i in self.app.instances if proxy_groups.in_system_category(APPS, i))
        self.assertEqual(counts, 3)


class MenuTest(_AppsBase):
    def setUp(self):
        super().setUp()
        self.p1 = self.proxy(1081, "one", "Proxy-1")
        self.p4 = self.proxy(1084, "four", "Proxy-4")
        self.popup = mock.patch.object(tk.Menu, "tk_popup", lambda *a, **k: None)
        self.popup.start()

    def tearDown(self):
        self.popup.stop()
        super().tearDown()

    def card_submenu(self, inst):
        self.app._open_card_context_menu(inst, 0, 0)
        return _cascade(self.app, self.app._card_context_menu, f"📦 {gui.t('ctx_apps')}")

    def test_member_lines_then_open_mod(self):
        self.apps()
        sub = self.card_submenu(self.p1)
        self.assertEqual(_labels(sub), ["Приложение1 › Discord · VLESS (#2)", gui.t("ctx_apps_open_mod")])
        with mock.patch.object(self.app, "open_apps_mod") as open_mod:
            sub.invoke(0)
            sub.invoke(sub.index("end"))
        self.assertEqual([c.args for c in open_mod.call_args_list], [("discord1",), ()])

    def test_not_a_member(self):
        self.apps()
        sub = self.card_submenu(self.p4)
        self.assertEqual(_labels(sub), [gui.t("ctx_apps_not_member"), gui.t("ctx_apps_open_mod")])
        self.assertEqual(str(sub.entrycget(0, "state")), tk.DISABLED)

    def test_old_tun_submenu_is_gone(self):
        self.app._open_card_context_menu(self.p1, 0, 0)
        labels = _labels(self.app._card_context_menu)
        self.assertFalse([lb for lb in labels if "TUN" in lb])
        self.assertFalse(hasattr(gui.VlessApp, "_app_tun_submenu"))
        for name in ("app_tun_apps", "set_app_tun_apps", "toggle_app_tun", "show_app_tun_report",
                     "app_tun_state", "app_tun_report_text", "_refresh_app_tun_ui", "_app_tun_port"):
            self.assertFalse(hasattr(gui.ProxyInstance, name), name)

    def test_category_menu_on_tab_chip_and_section_header(self):
        self.apps()
        for key in (APPS, "apps:discord1.vless"):
            self.app._open_group_context_menu(key, 0, 0)
            labels = _labels(self.app._apps_context_menu)
            self.assertEqual(labels, ["📦 " + gui.t("ctx_apps"), "Приложение1 › Discord (3)", "      VLESS: 2",
                                      "      WireGuard: 1", "Приложение1 › Telegram (0)", gui.t("ctx_apps_open_mod")])
        with mock.patch.object(self.app, "open_apps_mod") as open_mod:
            self.app._apps_context_menu.invoke(2)               # 0 title, 1 separator
        open_mod.assert_called_once_with("discord1")

    def test_category_menu_without_applications(self):
        self.app._open_group_context_menu(APPS, 0, 0)
        self.assertEqual(_labels(self.app._apps_context_menu),
                         ["📦 " + gui.t("ctx_apps"), gui.t("ctx_apps_none"), gui.t("ctx_apps_open_mod")])

    def test_picker_row_of_the_category_has_the_right_click_menu(self):
        with mock.patch.object(gui.GroupTabPickerDialog, "_regrab", lambda self: None),                 mock.patch.object(gui, "_center_over", lambda *a, **k: None):
            dlg = gui.GroupTabPickerDialog(self.app)
        try:
            dlg.withdraw()
            rows = [w for w in dlg.rows_frame.winfo_children() if isinstance(w, tk.Frame) and w.winfo_children()]
            apps_rows = [w for w in rows if "📦" in str(w.winfo_children()[0].cget("text"))]
            self.assertEqual(len(apps_rows), 1)
            for w in (apps_rows[0], *apps_rows[0].winfo_children()):
                self.assertTrue(w.bind("<Button-3>"))
            for row in rows:
                if row is not apps_rows[0]:
                    self.assertFalse(row.bind("<Button-3>"))
        finally:
            dlg.destroy()


class OpenModTest(_AppsBase):
    def setUp(self):
        super().setUp()
        web = mock.patch("host_web.launch.wants_web", return_value=False)    # the Tk path (SPEC main 15)
        web.start()
        self.addCleanup(web.stop)

    def test_open_and_focus_run_off_the_tk_thread(self):
        manifest = SimpleNamespace(id="apps", icon="📦")
        done = threading.Event()
        seen = {}

        def open_mod(m, show="SHOW"):
            seen["thread"] = threading.current_thread()
            return "started"

        def send(m, line, timeout=1.0):
            seen.setdefault("lines", []).append(line)
            done.set()
            return "OK"

        with mock.patch.object(self.app, "_installed_mod", return_value=manifest) as found, \
                mock.patch.object(gui.mod_host, "open_mod", side_effect=open_mod), \
                mock.patch.object(gui.mod_host, "send_control", side_effect=send):
            self.assertTrue(self.app.open_apps_mod("discord1"))
            self.assertTrue(done.wait(5))
        found.assert_called_once_with("apps")
        self.assertIsNot(seen["thread"], threading.main_thread())
        self.assertEqual(seen["lines"], ["FOCUS discord1"])

    def test_focus_waits_for_a_mod_that_is_starting(self):
        manifest = SimpleNamespace(id="apps", icon="📦")
        done = threading.Event()
        replies = iter([None, None, "OK"])

        def send(m, line, timeout=1.0):
            reply = next(replies)
            if reply:
                done.set()
            return reply

        with mock.patch.object(self.app, "_installed_mod", return_value=manifest), \
                mock.patch.object(gui.VlessApp, "APPS_FOCUS_PAUSE_S", 0.01), \
                mock.patch.object(self.app, "APPS_FOCUS_PAUSE_S", 0.01, create=True), \
                mock.patch.object(gui.mod_host, "open_mod", return_value="started"), \
                mock.patch.object(gui.mod_host, "send_control", side_effect=send) as sc:
            self.app.open_apps_mod("discord1")
            self.assertTrue(done.wait(5))
        self.assertEqual(sc.call_count, 3)

    def test_without_focus_only_opens(self):
        manifest = SimpleNamespace(id="apps", icon="📦")
        done = threading.Event()
        with mock.patch.object(self.app, "_installed_mod", return_value=manifest), \
                mock.patch.object(gui.mod_host, "open_mod", side_effect=lambda m, show="SHOW": done.set() or "shown"), \
                mock.patch.object(gui.mod_host, "send_control") as sc:
            self.app.open_apps_mod()
            self.assertTrue(done.wait(5))
        sc.assert_not_called()

    def test_missing_mod_is_logged(self):
        logged = []
        with mock.patch.object(self.app, "_installed_mod", return_value=None), \
                mock.patch.object(self.app, "_log", side_effect=logged.append), \
                mock.patch.object(gui.mod_host, "open_mod") as open_mod:
            self.assertFalse(self.app.open_apps_mod("discord1"))
        open_mod.assert_not_called()
        self.assertTrue(any(gui.t("apps_mod_missing") in m for m in logged))


class NodeFieldsTest(_AppsBase):
    def test_proto_groups_workspaces(self):
        g1, g2 = proxy_groups.create_group("G1"), proxy_groups.create_group("G2")
        settings_manager.set_setting("workspaces", [
            {"id": "ws_a", "number": 1, "name": "A", "groups": [g1["id"]]},
            {"id": "ws_b", "number": 2, "name": "B", "groups": []},
            {"id": "ws_c", "number": 3, "name": "C", "groups": [g2["id"]]},
        ])
        v = self.proxy(1081, "v", "Proxy-1", groups=[g1["id"], g2["id"]], workspaces=["ws_b"],
                       workspaces_excluded=["ws_c"])
        w = self.proxy(1082, "w", "Proxy-2", url="wireguard://k@h:51820")
        e = self.proxy(1083, "e", "Proxy-3", url="")
        nv, nw, ne = (self.app._node_dict(i) for i in (v, w, e))
        self.assertEqual((nv["proto"], nw["proto"], ne["proto"]), ("vless", "wireguard", ""))
        self.assertEqual(nv["groups"], [g1["id"], g2["id"]])
        self.assertEqual(nw["groups"], [])
        self.assertEqual(nv["workspaces"], ["ws_a", "ws_b"])    # through G1, by itself; G2's ws_c excluded
        self.assertEqual(nw["workspaces"], [])
        json.dumps(nv, ensure_ascii=False)


class MigrationTest(_AppsBase):
    def test_app_tun_moves_to_the_mod_once(self):
        a = self.proxy(1081, "Мой VLESS", "Proxy-1", appTun="Discord.exe, telegram")
        b = self.proxy(1082, "пусто", "Proxy-2", appTun="")
        c = self.proxy(1083, "без поля", "Proxy-3")
        saved = self.app.saved
        self.assertEqual(self.app._apps_migrate_legacy(), 2)
        for inst in (a, b, c):
            self.assertNotIn("appTun", inst.cfg)
        self.assertEqual(self.app.saved, saved + 1)
        data = apps_model.load()
        self.assertEqual([i["name"] for i in data["instances"]], ["TUN: Мой VLESS"])
        self.assertEqual([(x["sys"], x["exe"]) for x in data["instances"][0]["apps"]],
                         [("discord1", "Discord.exe"), ("telegram1", "telegram.exe")])
        self.assertEqual(apps_model.memberships(data)["Proxy-1"][0].title, "TUN: Мой VLESS › Discord · VLESS")
        # second start: nothing to move, nothing written
        self.assertEqual(self.app._apps_migrate_legacy(), 0)
        self.assertEqual(self.app.saved, saved + 1)
        self.assertEqual(apps_model.load(), data)

    def test_failed_save_keeps_the_field(self):
        a = self.proxy(1081, "x", "Proxy-1", appTun="Discord.exe")
        with mock.patch.object(apps_model, "save", side_effect=OSError("disk")):
            self.assertEqual(self.app._apps_migrate_legacy(), 0)
        self.assertEqual(a.cfg["appTun"], "Discord.exe")

    def test_load_saved_data_runs_the_migration(self):
        self.assertIn("self._apps_migrate_legacy()", inspect.getsource(gui.VlessApp._load_saved_data))


class AtomicSettingsTest(_AppsBase):
    def test_write_goes_through_a_temp_file(self):
        path = settings_manager.SETTINGS_FILE
        settings_manager.save_settings({"a": 1, "текст": "да"})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"a": 1, "текст": "да"})
        self.assertTrue(path.read_text(encoding="utf-8").endswith("}\n"))
        self.assertEqual(sorted(p.name for p in path.parent.iterdir() if p.name.startswith("settings.json")),
                         ["settings.json"])
        self.assertEqual(settings_manager.get_setting("a"), 1)

    def test_replace_retried_on_permission_error(self):
        path = settings_manager.SETTINGS_FILE
        real = os.replace
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError("busy")
            return real(src, dst)

        with mock.patch.object(settings_manager.os, "replace", side_effect=flaky), \
                mock.patch.object(settings_manager.time, "sleep") as sleep:
            settings_manager.save_settings({"b": 2})
        self.assertEqual(len(calls), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(sleep.call_args.args, (settings_manager._REPLACE_PAUSE,))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"b": 2})

    def test_file_kept_whole_when_replace_keeps_failing(self):
        path = settings_manager.SETTINGS_FILE
        settings_manager.save_settings({"old": True})
        with mock.patch.object(settings_manager.os, "replace", side_effect=PermissionError("busy")), \
                mock.patch.object(settings_manager.time, "sleep"):
            settings_manager.save_settings({"new": True})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"old": True})
        self.assertEqual([p.name for p in path.parent.iterdir() if p.name.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
