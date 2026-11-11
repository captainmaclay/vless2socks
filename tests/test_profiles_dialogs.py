"""dialogs.py of mod "profiles" (MODS_STAGE4_PLAN.md 5.B step 6). A real Tk root that is withdrawn and off screen,
windows built withdrawn (show=False), no focus taken, threads run inline; store on a file of its own, fake host."""

import ast
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

import dialogs as dg
import i18n
import profiles_console as pc
import store as store_mod
import system_profiles as sp

MOD_DIR = Path(pc.__file__).resolve().parent


def node(port, name="N", running=True, system_proxy=True, **kw):
    return {"sid": f"Proxy-{port}", "port": port, "listen": f"127.0.0.1:{port}", "name": name, "running": running,
            "healthy": running, "ip": "1.1.1.1", "country": "Finland", "system_proxy": system_proxy, "order": port, **kw}


class FakeHost:
    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []

    def node_list(self):
        return self.nodes

    def node_show(self, port):
        self.calls.append(("show", port))
        return {"ok": True}

    def node_check_ip(self, port, bridge=False):
        self.calls.append(("check", port, bridge))
        return {"ok": True}

    def node_set_on_bridge(self, sid, on):
        self.calls.append(("bridge", sid, on))
        return {"ok": True}

    def node_bridge_setup(self, port):
        self.calls.append(("setup", port))
        return {"ok": True}


class PureTest(unittest.TestCase):
    def test_keys_of(self):
        self.assertEqual(dg.keys_of([["1", "2"]]), [1, 2])
        self.assertEqual(dg.keys_of(["3"]), [3])

    def test_bridge_flags_from_a_node_dict(self):
        self.assertTrue(dg.is_bridge_node({"bridge_node": True, "bridge": {"via": "x"}}))
        self.assertTrue(dg.is_bridge_node({"bridge": True}))
        self.assertFalse(dg.is_bridge_node({"bridge": {"via": "x"}, "bridge_node": False}))
        self.assertEqual(dg.bridge_part({"bridge": {"via": "x"}}), {"via": "x"})
        self.assertIsNone(dg.bridge_part({"bridge": True}))
        self.assertTrue(dg.shows_bridge({"on_bridge": True, "bridge": {"via": "x"}}))
        self.assertFalse(dg.shows_bridge({"on_bridge": True, "bridge_node": True}))

    def test_candidates_are_free_system_proxies_running_first(self):
        data = {"profiles": [{"id": 1, "pinned_port": 1001}]}
        nodes = [node(1001), node(1002, running=False), node(1003), node(1004, system_proxy=False)]
        self.assertEqual([n["port"] for n in dg.repin_candidates(nodes, data)], [1003, 1002])
        self.assertEqual(dg.repin_candidates(None, data), [])

    def test_texts(self):
        n = node(1001, "SP")
        self.assertEqual(dg.target_text(n), 'Proxy-1001 "SP" (порт 1001, IP 1.1.1.1, Finland)')
        self.assertEqual(dg.node_desc(n), "Proxy-1001 · SP :1001 · 1.1.1.1 · Finland")
        self.assertEqual(dg.current_text({"pinned_port": None}, None), "")
        self.assertIn("порт 1001", dg.current_text({"pinned_port": 1001}, n))

    def test_error_text(self):
        self.assertIn("boom", dg.error_text(sp.SystemProfileError("readonly", "boom")))
        self.assertTrue(dg.error_text(sp.SystemProfileError("host_down")))
        err = store_mod.SetRunning(3, ["claude.exe"])
        self.assertIn("claude.exe", dg.error_text(err))
        self.assertEqual(dg.error_text(ValueError("plain")), "plain")


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tk.Tk()
        cls.root.withdraw()
        cls.root.geometry("10x10+-3000+-3000")

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "system_profiles.json"
        self.nodes = [node(1001, "A"), node(1002, "B"), node(1003, "C", running=False)]
        self.host = FakeHost(self.nodes)
        self.running = []
        self.store = store_mod.Store(self.host, self.path, running=lambda pid: list(self.running),
                                     tails_run=lambda pid, clean=True: {"state": "clean", "tails": [], "failed": [],
                                                                        "backup": "", "checked_at": 1},
                                     quick_scan=lambda pid: [], spawn=lambda fn, name="": fn())
        self.refused = []
        self.d = dg.Dialogs(self.root, self.store, self.host, bg=lambda fn: fn(), ui=lambda fn: fn(),
                            on_refused=lambda: self.refused.append(1), show=False, offscreen=True)
        self.addCleanup(self._close)

    def _close(self):
        for w in list(self.d.last.values()) + [self.d.tails_win]:
            try:
                if w is not None and w.winfo_exists():
                    w.destroy()
            except tk.TclError:
                pass

    def profile(self, port=None):
        p = self.store.create()
        if port is not None:
            self.store.pin(p["id"], port)
        return p["id"]

    def labels(self, menu):
        out = []
        for i in range(menu.index("end") + 1):
            if menu.type(i) != "separator":
                out.append(menu.entrycget(i, "label"))
        return out


class DispatchTest(Base):
    def test_every_action_id_is_known(self):
        self.assertEqual(set(dg.ACTIONS), {
            "create", "logical", "rename", "set_email", "set_manual_ip", "open_component", "service_names", "chrome",
            "repin", "context_menu", "reorder", "bulk_update_wsl_gui", "bulk_delete", "node_menu", "unpin"})

    def test_each_id_calls_its_method_with_the_hosts_args(self):
        cases = [("logical", [3], "prompt_logical", (3,)), ("rename", [3], "prompt_rename", (3,)),
                 ("set_email", [3, "a@b.c"], "set_email", (3, "a@b.c")),
                 ("set_manual_ip", [3, ""], "set_manual_ip", (3, "")),
                 ("open_component", [3, "cli"], "open_component", (3, "cli")),
                 ("service_names", [3], "service_names", (3,)), ("chrome", [3], "chrome", (3,)),
                 ("repin", [3], "repin", (3,)), ("context_menu", [3, 10, 20], "context_menu", (3, 10, 20)),
                 ("reorder", [["2", "1"]], "reorder", ([2, 1],)),
                 ("bulk_update_wsl_gui", [["2"]], "update_wsl_gui", ([2],)),
                 ("bulk_delete", [["2", "1"]], "profile_delete", ([2, 1],)),
                 ("node_menu", [1001, 10, 20], "node_menu", (1001, 10, 20)),
                 ("unpin", [6, 1306, 10, 20], "unpin_flow", (6,))]       # menu item: host appended port, x, y
        for aid, args, method, expected in cases:
            with self.subTest(aid), mock.patch.object(self.d, method) as m:
                self.assertTrue(self.d.dispatch({"card": None, "id": aid, "args": args}))
                m.assert_called_once_with(*expected)

    def test_create(self):
        self.assertTrue(self.d.dispatch({"id": "create", "args": []}))
        self.assertEqual(len(sp.load(self.path)["profiles"]), 1)

    def test_unknown_id_and_bad_args_are_refused_quietly(self):
        self.assertFalse(self.d.dispatch({"id": "nope"}))
        self.assertFalse(self.d.dispatch({"id": "logical", "args": []}))
        self.assertFalse(self.d.dispatch({"id": "logical", "args": ["x"]}))
        self.assertFalse(self.d.dispatch(None))


class EditsTest(Base):
    def test_inline_email(self):
        a = self.profile()
        self.d.set_email(a, "typed@b.c")
        self.assertEqual(sp.shown_email(sp.get(sp.load(self.path), a)), "typed@b.c")

    def test_refused_inline_edit_pushes_the_old_value_again(self):
        a = self.profile()
        self.d.set_manual_ip(a, "not-an-ip")
        self.assertEqual(self.refused, [1])
        self.assertEqual(sp.get(sp.load(self.path), a).get("manual_ip", ""), "")

    def test_prompt_rename(self):
        a = self.profile()
        with mock.patch.object(self.d, "askstring", return_value="Work"):
            self.d.prompt_rename(a)
        self.assertEqual(sp.get(sp.load(self.path), a)["name"], "Work")

    def test_prompt_logical_asks_again_after_a_bad_number(self):
        a = self.profile()
        with mock.patch.object(self.d, "askstring", side_effect=["x", "5"]) as ask, \
             mock.patch.object(sp, "rename_shortcuts"):
            self.d.prompt_logical(a)
        self.assertEqual(ask.call_count, 2)
        self.assertEqual(sp.get(sp.load(self.path), a)["logical"], 5)

    def test_reorder(self):
        a, b = self.profile(), self.profile()
        self.d.reorder([b, a])
        d = sp.load(self.path)
        self.assertLess(sp.get(d, b)["dnd_pos"], sp.get(d, a)["dnd_pos"])

    def test_open_component_missing_shortcut(self):
        a = self.profile()
        with mock.patch.object(sp, "find_shortcut", return_value=None):
            self.assertIsNone(self.d.open_component(a, "cli"))

    def test_chrome_reads_the_port_at_the_click(self):
        a = self.profile(1001)
        import chrome_launch
        with mock.patch.object(chrome_launch, "ensure_instance") as ensure, \
             mock.patch.object(chrome_launch, "launch", return_value="ok") as launch, \
             mock.patch.object(sp, "port_of_profile", return_value=1001):
            self.d.chrome(a)
        ensure.assert_called_once_with(1001)
        self.assertEqual(launch.call_args[0][:2], (1001, a))


class MenusTest(Base):
    def test_service_names(self):
        a = self.profile(1001)
        self.d.service_names(a, 0, 0)
        text = " | ".join(self.labels(self.d.last["service_menu"]))
        self.assertIn(f"Profile-{a}", text)
        self.assertIn("Proxy-1001", text)

    def test_context_menu_of_a_pinned_profile(self):
        a = self.profile(1001)
        menu = self.d._context_menu(a, self.nodes, 0, 0)
        labels = self.labels(menu)
        self.assertTrue(any(i18n.TRANSLATIONS["en"]["sp_ctx_unpin"] in x or
                            i18n.TRANSLATIONS["ru"]["sp_ctx_unpin"] in x for x in labels))
        menu.invoke(2)                                             # "open the node"
        self.assertEqual(self.host.calls, [("show", 1001)])

    def test_context_menu_without_a_node_has_no_node_items(self):
        a = self.profile()
        n = len(self.labels(self.d._context_menu(a, self.nodes, 0, 0)))
        b = self.profile(1002)
        self.assertGreater(len(self.labels(self.d._context_menu(b, self.nodes, 0, 0))), n)

    def test_on_bridge_node_gets_bridge_items(self):
        self.nodes[0].update(on_bridge=True, bridge={"via": "x"}, bridge_node=False)
        a = self.profile(1001)
        menu = self.d._context_menu(a, self.nodes, 0, 0)
        self.assertTrue(any("🌉" in x for x in self.labels(menu)))
        self.d.check_ip(1001, True)
        self.assertIn(("check", 1001, True), self.host.calls)

    def test_openvpn_node_on_bridge_is_gray_with_the_reason(self):
        """SPEC 15.8 A3: OpenVPN cannot ride the bridge of a chain - the item is gray and says why."""
        self.nodes[0].update(proto="openvpn")
        menu = self.d._context_menu(self.profile(1001), self.nodes, 0, 0)
        idx = next(i for i in range(menu.index("end") + 1) if menu.type(i) == "checkbutton"
                   and menu.entrycget(i, "label").startswith("⛓"))
        self.assertEqual(str(menu.entrycget(idx, "state")), "disabled")
        self.assertIn("OpenVPN", menu.entrycget(idx, "label"))

    def test_on_bridge_checkbox_goes_to_the_host(self):
        self.d._on_bridge("Proxy-1001", True)
        self.assertEqual(self.host.calls, [("bridge", "Proxy-1001", True)])

    def test_node_menu_of_a_free_node_pins(self):
        a = self.profile()
        menu = self.d.node_menu(1002, 0, 0)
        menu.invoke(2)                                             # title, separator, the profile
        self.assertEqual(sp.get(sp.load(self.path), a)["pinned_port"], 1002)

    def test_node_menu_create_and_pin(self):
        menu = self.d.node_menu(1002, 0, 0)
        menu.invoke(menu.index("end"))
        d = sp.load(self.path)
        self.assertEqual([p["pinned_port"] for p in d["profiles"]], [1002])

    def test_node_menu_of_a_pinned_node_offers_unpin(self):
        a = self.profile(1001)
        menu = self.d.node_menu(1001, 0, 0)
        with mock.patch.object(self.d, "unpin_flow") as flow:
            menu.invoke(menu.index("end"))
        flow.assert_called_once_with(a)

    def test_node_menu_on_a_broken_store(self):
        self.path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(self.d.node_menu(1001, 0, 0))


class UnpinDeleteTest(Base):
    def test_unpin_flow(self):
        a = self.profile(1001)
        with mock.patch.object(self.d, "ask", return_value=True):
            self.d.unpin_flow(a)
        self.assertIsNone(sp.get(sp.load(self.path), a)["pinned_port"])

    def test_unpin_needs_the_yes(self):
        a = self.profile(1001)
        with mock.patch.object(self.d, "ask", return_value=False):
            self.d.unpin_flow(a)
        self.assertEqual(sp.get(sp.load(self.path), a)["pinned_port"], 1001)

    def test_running_set_stays_pinned(self):
        a = self.profile(1001)
        self.running = ["claude.exe"]
        with mock.patch.object(self.d, "ask") as ask:
            self.d.unpin_flow(a)
        ask.assert_not_called()
        self.assertEqual(sp.get(sp.load(self.path), a)["pinned_port"], 1001)

    def test_delete_flow(self):
        a = self.profile()
        with mock.patch.object(self.d, "ask", return_value=True):
            self.d.delete_flow(a)
        self.assertEqual(sp.load(self.path)["profiles"], [])

    def test_pinned_profile_is_not_deleted(self):
        a = self.profile(1001)
        with mock.patch.object(self.d, "ask") as ask:
            self.d.delete_flow(a)
        ask.assert_not_called()
        self.assertEqual(len(sp.load(self.path)["profiles"]), 1)

    def test_profile_delete_window_is_built(self):
        a = self.profile()
        self.d.profile_delete([a])
        self.assertIsNotNone(self.d.last["profile_delete"])


class RepinWindowTest(Base):
    def test_prompt_needs_a_target(self):
        a = self.profile(1001)
        win = self.d.open_repin(a, self.nodes)
        self.assertEqual(str(win.sp_copy_button.cget("state")), "disabled")
        self.assertIn(sp.TARGET_PLACEHOLDER, win.sp_prompt)
        win.sp_set_target(self.nodes[1])
        self.assertEqual(str(win.sp_copy_button.cget("state")), "normal")
        self.assertNotIn(sp.TARGET_PLACEHOLDER, win.sp_prompt)
        self.assertIn(dg.target_text(self.nodes[1]), win.sp_prompt)

    def test_window_changes_nothing_itself(self):
        a = self.profile(1001)
        before = self.path.read_bytes()
        win = self.d.open_repin(a, self.nodes)
        win.sp_set_target(self.nodes[1])
        self.assertEqual(self.path.read_bytes(), before)

    def test_picker_lists_free_nodes_and_a_stopped_one_cannot_be_picked(self):
        a = self.profile(1001)
        win = self.d.open_repin(a, self.nodes)
        picked = []
        cands = dg.repin_candidates(self.nodes, self.store.read()[0])
        dlg = self.d.open_picker(win, cands, picked.append)
        self.assertEqual([n["port"] for n in dlg.sp_rows.values()], [1002, 1003])
        dlg.sp_var.set("n1")                                       # stopped
        dlg.sp_on_select()
        self.assertEqual(str(dlg.sp_ok.cget("state")), "disabled")
        dlg.sp_choose()
        self.assertEqual(picked, [])
        dlg.sp_var.set("n0")
        dlg.sp_on_select()
        dlg.sp_choose()
        self.assertEqual([n["port"] for n in picked], [1002])

    def test_picker_pages(self):
        win = self.d.open_repin(self.profile(), self.nodes)
        cands = [node(2000 + i) for i in range(dg.PICK_PAGE + 1)]
        dlg = self.d.open_picker(win, cands, lambda n: None)
        self.assertTrue(dlg.sp_page_label.cget("text"))
        dlg.sp_go(1)
        self.assertEqual(len([w for w in dlg.sp_body.winfo_children() if isinstance(w, tk.Radiobutton)]), 1)


class TailsWindowTest(Base):
    def test_window_shows_locked_numbers_and_follows_the_store(self):
        win = self.d.open_tails()
        self.assertEqual(win.status.cget("text"), dg.t("tails_none"))

        def lock(d):
            sp.lock_id(d, 7, "stuck", [{"kind": "dir", "path": "x", "side": "windows", "note": ""}])
        self.store.change(lock)
        self.d.refresh_tails()
        self.assertIn("7", win.status.cget("text"))
        self.assertIs(self.d.open_tails(), win)                    # one window

    def test_refresh_with_no_window_is_harmless(self):
        self.d.refresh_tails()


class I18nKeysTest(unittest.TestCase):
    """5.E 10: every literal key the mod reads exists in the mod's texts or the host's i18n, in both languages."""

    def keys(self):
        out = set()
        for f in MOD_DIR.glob("*.py"):
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if not isinstance(n, ast.Call) or not n.args:
                    continue
                name = getattr(n.func, "id", "") or getattr(n.func, "attr", "")
                first = n.args[0]
                if name in ("t", "tr") and isinstance(first, ast.Constant) and isinstance(first.value, str):
                    out.add((f.name, first.value))
        return out

    def test_every_key_exists(self):
        import texts
        keys = self.keys()
        self.assertGreater(len(keys), 50)
        missing = [(f, k, lang) for f, k in keys for lang in texts.LANGS if not texts.has(k, lang)]
        self.assertEqual(missing, [])

    def test_mod_texts_have_both_languages(self):
        import texts
        self.assertEqual(set(texts.TEXTS["ru"]), set(texts.TEXTS["en"]))


if __name__ == "__main__":
    unittest.main()
