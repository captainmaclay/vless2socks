"""The Watcher on the real Overview (sandboxed app): button, slide-down menu with
All / flags / groups, status pills, startup and revive decisions.

Starting a proxy is only recorded by the sandbox (start_attempts), never launched."""

import ctypes
import re
import sys
import tkinter as tk
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass

import proxy_watcher as pw
import settings_manager
from proxy_watcher import ALL, FLAG_SYSTEM, FLAG_TELEGRAM, group_key
from tests.layout_audit import audit


class WatcherGuiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.ui_sandbox import Sandbox
        cls.sb = Sandbox(language="ru")
        cls.app = cls.sb.app
        cls.app.deiconify()
        s = float(cls.app.winfo_fpixels("1i")) / 96.0
        cls.app.geometry(f"{int(1280 * s)}x{int(800 * s)}+0+0")
        cls.sb.settle(20)

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()

    def setUp(self):
        self.app.close_watcher_menu()
        self.app.watcher_targets = pw.set_targets([ALL])
        self.app.set_watcher_enabled(False)
        self.sb.start_attempts.clear()
        self.sb.settle(5)

    # helpers
    def open_menu(self):
        self.app.open_watcher_menu()
        self.sb.settle(15)
        return self.app._watcher_rows

    def click_row(self, key):
        row = self.app._watcher_rows[key]
        row.label.event_generate("<Button-1>", x=4, y=4)
        self.sb.settle(5)

    def pill_texts(self):
        return [p.cget("text") for p in self.app._watcher_pills.values()]

    # tests
    def test_button_green_when_on_gray_when_off_and_persisted(self):
        self.assertEqual(self.app.watcher_btn.cget("variant") if hasattr(self.app.watcher_btn, "cget") else None,
                         self.app.watcher_btn._variant)
        self.assertEqual(self.app.watcher_btn._variant, "secondary")
        self.app.watcher_btn.invoke()
        self.assertTrue(self.app.watcher_enabled)
        self.assertEqual(self.app.watcher_btn._variant, "success")
        self.assertEqual(self.app.watcher_arrow._variant, "success")     # the attached arrow follows
        self.assertTrue(settings_manager.get_setting(pw.ENABLED_KEY))
        self.app.watcher_btn.invoke()
        self.assertEqual(self.app.watcher_btn._variant, "secondary")
        self.assertFalse(settings_manager.get_setting(pw.ENABLED_KEY))

    def test_arrow_is_attached_to_the_button(self):
        b, a = self.app.watcher_btn, self.app.watcher_arrow
        gap = a.winfo_rootx() - (b.winfo_rootx() + b.winfo_width())
        self.assertLessEqual(gap, 2)
        self.assertEqual(a.winfo_rooty(), b.winfo_rooty())

    def test_menu_lists_all_flags_and_groups(self):
        rows = self.open_menu()
        self.assertEqual(list(rows)[0], ALL)
        self.assertNotIn(FLAG_SYSTEM, rows)             # SystemProxy / WorkProxy / Bridge / TelegramProxy:
        self.assertNotIn(FLAG_TELEGRAM, rows)           # always watched, no row
        for g in ("g_all", "g_fin", "g_world"):
            self.assertIn(group_key(g), rows)
        self.assertTrue(rows[ALL].checked)
        self.assertFalse(any(r.checked for k, r in rows.items() if k != ALL))
        self.assertEqual(self.app.watcher_arrow.cget("text"), "▴")

    def test_picking_groups_unchecks_all_and_back(self):
        rows = self.open_menu()
        self.click_row(group_key("g_fin"))
        self.assertFalse(rows[ALL].checked)
        self.assertTrue(rows[group_key("g_fin")].checked)
        self.click_row(group_key("g_world"))
        self.assertEqual(self.app.watcher_targets, [group_key("g_fin"), group_key("g_world")])
        self.assertEqual(pw.get_targets(), [group_key("g_fin"), group_key("g_world")])          # persisted
        self.click_row(ALL)
        self.assertTrue(rows[ALL].checked)
        self.assertFalse(rows[group_key("g_fin")].checked or rows[group_key("g_world")].checked)

    def test_menu_closes_on_outside_click_and_escape(self):
        self.open_menu()
        # the bind_all handler itself: a generated key reaches only a window with the real keyboard focus, which the
        # second Tk root of a run does not get (and a background test must not take)
        script = self.app.tk.call("bind", "all", "<Escape>")
        self.app.tk.eval(re.sub(r"%(.)", lambda m: "." if m[1] == "W" else "0", script))
        self.sb.settle(5)
        self.assertFalse(self.app._watcher_menu_open)
        self.open_menu()
        self.app.watcher_arrow.invoke()                  # arrow toggles it closed
        self.assertFalse(self.app._watcher_menu_open)

    def test_menu_fits_its_rows(self):
        rows = self.open_menu()
        win = self.app.watcher_menu_win
        self.sb.settle(20)
        right = win.winfo_rootx() + win.winfo_width()
        for row in rows.values():
            self.assertLessEqual(row.label.winfo_rootx() + row.label.winfo_reqwidth(), right)
        self.assertGreaterEqual(win.winfo_height(), win.winfo_reqheight() - 2)

    def test_pills_flags_always_then_selected_groups(self):
        self.app.watcher_refresh()
        texts = self.pill_texts()
        self.assertTrue(texts[0].startswith("✈ TelegramProxy"))
        self.assertTrue(texts[1].startswith("⚙ SystemProxy"))
        self.assertTrue(texts[2].startswith("💼 WorkProxy"))
        self.assertTrue(texts[3].startswith("🌉 Bridge"))            # bridges: always watched (spec 15)
        self.assertTrue(texts[4].startswith("◉ All"))
        self.open_menu()
        self.click_row(group_key("g_fin"))
        self.click_row(group_key("g_world"))
        texts = self.pill_texts()
        self.assertEqual(len(texts), 6)
        self.assertTrue(texts[4].startswith("📁 Finland"))
        self.assertTrue(texts[5].startswith("📁 World_vless"))

    def test_pills_stay_on_the_button_row_after_the_selection_changes(self):
        self.app.watcher_targets = pw.set_targets([FLAG_TELEGRAM, group_key("g_fin")])
        self.app.watcher_refresh()
        self.sb.settle(15)
        pill = next(iter(self.app._watcher_pills.values()))
        self.assertLessEqual(abs(pill.winfo_rooty() - self.app.watcher_btn.winfo_rooty()), 6)
        # pills are packed into Flow line frames (in_=line): a shown line without pills is a leftover
        lines = [w for w in self.app.watcher_pills_frame.winfo_children()
                 if isinstance(w, tk.Frame) and w.winfo_manager() and not w.pack_slaves()]
        self.assertEqual(lines, [])

    def test_pills_are_separated_from_the_button(self):
        bar = self.app.watcher_bar
        kinds = [type(w).__name__ for w in bar.pack_slaves()]
        self.assertEqual(kinds[:2], ["Frame", "MacDivider"])        # [Watcher ▾] | pills
        pill = next(iter(self.app._watcher_pills.values()))
        self.assertGreater(pill.winfo_rootx(), self.app.watcher_arrow.winfo_rootx() + self.app.watcher_arrow.winfo_width())

    def test_startup_starts_only_watched_and_nothing_when_off(self):
        self.app.watcher_initial_start()
        self.sb.settle(5)
        self.assertEqual(self.sb.start_attempts, [])                 # off
        self.app.watcher_targets = pw.set_targets([group_key("g_fin")])
        self.app.watcher_enabled = True
        self.app.watcher_initial_start()
        self.sb.settle(30)
        # the selected group plus SystemProxy and WorkProxy, which are always watched
        fin = sorted(i.get_listen()[1] for i in self.app.instances
                     if pw.has_url(i.cfg) and ("g_fin" in i.cfg.get("groups", []) or pw.always_watched(i)))
        started = sorted(p for kind, p in self.sb.start_attempts if kind == "start_async")
        self.assertEqual(started, fin)

    def test_reconnect_only_for_watched_proxies(self):
        self.app.watcher_targets = pw.set_targets([FLAG_TELEGRAM])
        self.app.watcher_enabled = True
        tg = next(i for i in self.app.instances if i.is_telegram_proxy())
        other = next(i for i in self.app.instances
                     if not i.is_telegram_proxy() and not pw.always_watched(i) and pw.has_url(i.cfg))
        self.assertTrue(self.app.watcher_allows(tg))
        self.assertFalse(self.app.watcher_allows(other))
        for inst, expect in ((tg, True), (other, False)):
            inst._manual_stop = False
            inst._reconnect_timer_id = None
            inst._schedule_reconnect()
            self.assertEqual(inst._reconnect_timer_id is not None, expect, inst.get_display_name())
            inst._cancel_reconnect()
        self.app.watcher_enabled = False
        tg._schedule_reconnect()
        self.assertIsNone(tg._reconnect_timer_id)

    def test_tick_revives_watched_proxies_after_the_pause(self):
        now = [1000.0]
        self.app.watcher_reviver = pw.Reviver(clock=lambda: now[0])
        settings_manager.set_setting("reconnect_intervals", "10")
        self.app.watcher_targets = pw.set_targets([group_key("g_fin")])
        self.app.watcher_enabled = True
        self.app._watcher_tick()
        self.assertEqual(self.sb.start_attempts, [])                 # first sight: wait a pause
        now[0] += 10
        self.app._watcher_tick()
        self.sb.settle(30)
        fin = sorted(i.get_listen()[1] for i in self.app.instances
                     if pw.has_url(i.cfg) and ("g_fin" in i.cfg.get("groups", []) or pw.always_watched(i)))
        self.assertEqual(sorted(p for _k, p in self.sb.start_attempts), fin)

    def test_deleted_group_leaves_the_selection(self):
        import proxy_groups
        g = proxy_groups.create_group("Temp group")
        self.app.on_groups_changed()
        self.open_menu()
        self.click_row(group_key(g["id"]))
        self.assertEqual(self.app.watcher_targets, [group_key(g["id"])])
        proxy_groups.delete_group(g["id"])
        self.app.on_groups_changed()
        self.assertEqual(self.app.watcher_targets, [ALL])
        self.assertFalse(self.app._watcher_menu_open)

    def test_no_layout_problems_with_many_pills_at_narrow_width(self):
        s = float(self.app.winfo_fpixels("1i")) / 96.0
        self.app.watcher_targets = pw.set_targets([group_key("g_all"), group_key("g_fin"), group_key("g_world")])
        self.app.watcher_refresh()
        for w, h in ((1280, 800), (700, 900), (520, 560)):
            self.app.geometry(f"{int(w * s)}x{int(h * s)}+0+0")
            self.sb.settle(25)
            self.assertEqual(audit(self.app), [], f"{w}x{h}")

    def test_auto_rotation_row_pill_and_options(self):
        import auto_rotation as ar
        try:
            self.open_menu()
            row = self.app._auto_rotation_row
            self.assertFalse(row.checked)
            self.assertEqual(row.hint.cget("text"), f"{ar.get_count('vless')} + {ar.get_count('awg')}")
            row.label.event_generate("<Button-1>", x=4, y=4)
            self.sb.settle(5)
            self.assertTrue(ar.is_enabled())                                  # persisted
            self.assertTrue(row.checked)
            self.assertTrue(self.pill_texts()[-1].startswith("⟳ Auto-Rotation"))
            self.assertFalse(any(t.startswith("◉") for t in self.pill_texts()))
            # the rotation and All / groups are exclusive: the target rows show unchecked (the selection is kept)
            self.assertFalse(self.app._watcher_rows[ALL].checked)
            self.assertEqual(pw.get_targets(), [ALL])
            # Options: the two spinboxes write the counts
            spins = getattr(self.app, "auto_rotation_spins", None)
            if spins:
                spins["vless"].delete(0, "end")
                spins["vless"].insert(0, "9")
                self.assertEqual(ar.get_count("vless"), 9)
        finally:
            self.app.toggle_auto_rotation(False)
            settings_manager.set_setting(ar.VLESS_COUNT_KEY, ar.DEFAULT_VLESS_COUNT)
        self.assertFalse(ar.is_enabled())


class AutoRotationGuiTest(unittest.TestCase):
    """12.11.2026: Auto-Rotation on -> the start brings up only the rotation set and the always-watched proxies
    (not the whole WorkSpace), the menu shows the rotation and All / groups as exclusive, switching it on offers
    to stop the running proxies outside the pool."""

    @classmethod
    def setUpClass(cls):
        from tests.ui_sandbox import Sandbox
        cls.sb = Sandbox(language="ru")
        cls.app = cls.sb.app
        cls.sb.settle(10)

    @classmethod
    def tearDownClass(cls):
        cls.sb.close()

    def setUp(self):
        import auto_rotation as ar
        self.ar = ar
        self.app.close_watcher_menu()
        self.app.set_watcher_enabled(False)
        ar.set_enabled(False)
        ar.reset_cache()
        try:
            ar.state_path().unlink()
        except OSError:
            pass
        ar.reset_cache()
        settings_manager.set_setting(ar.VLESS_COUNT_KEY, 3)
        settings_manager.set_setting(ar.AWG_COUNT_KEY, 0)
        self.app.watcher_targets = pw.set_targets([ALL])
        self.sb.start_attempts.clear()
        self.stopped = []
        gui = self.sb.gui
        self._stop = gui.ProxyInstance.stop_async
        gui.ProxyInstance.stop_async = lambda inst, callback=None: self.stopped.append(inst.get_listen()[1])
        self.app._auto_rotation_loop_on = True             # no 20 s rotation loop in these tests

    def tearDown(self):
        self.sb.gui.ProxyInstance.stop_async = self._stop
        for i in self.app.instances:
            i.running = False
        self.ar.set_enabled(False)
        self.app.close_watcher_menu()
        self.app.set_watcher_enabled(False)
        settings_manager.set_setting(self.ar.VLESS_COUNT_KEY, self.ar.DEFAULT_VLESS_COUNT)
        settings_manager.set_setting(self.ar.AWG_COUNT_KEY, self.ar.DEFAULT_AWG_COUNT)

    def pinned_ports(self):
        return {i.get_listen()[1] for i in self.app.instances if pw.has_url(i.cfg) and pw.always_watched(i)}

    def test_startup_with_rotation_starts_only_pool_and_always_watched(self):
        self.ar.set_enabled(True)
        self.app.watcher_enabled = True
        self.app.watcher_initial_start()                   # no persisted set yet: ranked now, not "all"
        self.sb.settle(30)
        started = {p for kind, p in self.sb.start_attempts if kind == "start_async"}
        rotatable = [i for i in self.app.instances if pw.has_url(i.cfg) and not pw.always_watched(i)]
        self.assertGreater(len(rotatable), 3)
        active = self.ar.state().active(pw.get_scope())
        self.assertEqual(len(active), 3)
        pool = {i.get_listen()[1] for i in rotatable if self.ar.member_id(i) in active}
        self.assertEqual(started, self.pinned_ports() | pool)
        # the next start: the persisted set again, nothing else
        self.sb.start_attempts.clear()
        self.ar.reset_cache()
        self.app.watcher_initial_start()
        self.sb.settle(30)
        self.assertEqual({p for kind, p in self.sb.start_attempts if kind == "start_async"},
                         self.pinned_ports() | pool)

    def test_menu_rotation_and_selection_are_exclusive_and_restored(self):
        g_fin, g_world = group_key("g_fin"), group_key("g_world")
        self.app.watcher_targets = pw.set_targets([g_fin])
        self.app.open_watcher_menu()
        self.sb.settle(10)
        rows = self.app._watcher_rows
        self.app._auto_rotation_row.label.event_generate("<Button-1>", x=4, y=4)
        self.sb.settle(5)
        self.assertTrue(self.ar.is_enabled())
        self.assertTrue(self.app._auto_rotation_row.checked)
        self.assertFalse(any(r.checked for r in rows.values()))
        self.assertTrue(all(r.dimmed for r in rows.values()))
        self.assertEqual(rows[g_fin].hint.cget("text"), "не действует при Авто-ротации")
        self.assertEqual(pw.get_targets(), [g_fin])                       # the selection is kept
        # off again: the saved selection comes back
        self.app._auto_rotation_row.label.event_generate("<Button-1>", x=4, y=4)
        self.sb.settle(5)
        self.assertFalse(self.ar.is_enabled())
        self.assertTrue(rows[g_fin].checked and not rows[ALL].checked)
        self.assertFalse(rows[g_fin].dimmed)
        self.assertNotEqual(rows[g_fin].hint.cget("text"), "не действует при Авто-ротации")
        # a greyed group clicked while rotating: rotation off, the group joins the saved selection
        self.app.toggle_auto_rotation(True)
        rows[g_world].label.event_generate("<Button-1>", x=4, y=4)
        self.sb.settle(5)
        self.assertFalse(self.ar.is_enabled())
        self.assertFalse(self.app._auto_rotation_row.checked)
        self.assertEqual(self.app.watcher_targets, [g_fin, g_world])
        self.assertTrue(rows[g_fin].checked and rows[g_world].checked)
        # "All" clicked while rotating: rotation off, All alone
        self.app.toggle_auto_rotation(True)
        rows[ALL].label.event_generate("<Button-1>", x=4, y=4)
        self.sb.settle(5)
        self.assertFalse(self.ar.is_enabled())
        self.assertEqual(self.app.watcher_targets, [ALL])

    def run_switch_on(self, answer):
        asked = []
        self.app._ask_stop_outside_pool = lambda n, pool: asked.append((n, pool)) or answer
        self.app.AR_STOP_BATCH = 2
        self.app.AR_STOP_GAP_MS = 1
        try:
            for i in self.app.instances:
                if pw.has_url(i.cfg):
                    i.running, i.healthy = True, True
            self.app.set_watcher_enabled(True)
            self.app.toggle_auto_rotation(True)
            self.sb.settle(30)
        finally:
            del self.app._ask_stop_outside_pool
            del self.app.AR_STOP_BATCH, self.app.AR_STOP_GAP_MS
        return asked

    def test_switch_on_offers_to_stop_outside_the_pool(self):
        asked = self.run_switch_on(True)
        active = self.ar.state().active(pw.get_scope())
        self.assertEqual(len(active), 3)                                  # running healthy ones adopted
        outside = {i.get_listen()[1] for i in self.app.instances
                   if pw.has_url(i.cfg) and not pw.always_watched(i) and self.ar.member_id(i) not in active}
        self.assertEqual(asked, [(len(outside), 3)])
        self.assertEqual(set(self.stopped), outside)                      # all of them, in batches
        self.assertFalse(set(self.stopped) & self.pinned_ports())        # never the always-watched
        self.assertEqual(self.sb.start_attempts, [])                      # the set was running already

    def test_switch_on_no_leaves_them_running_unwatched(self):
        asked = self.run_switch_on(False)
        self.assertEqual(len(asked), 1)
        self.assertEqual(self.stopped, [])
        active = self.ar.state().active(pw.get_scope())
        other = next(i for i in self.app.instances if pw.has_url(i.cfg) and not pw.always_watched(i)
                     and self.ar.member_id(i) not in active)
        self.assertFalse(self.app.watcher_allows(other))
    def with_chain_nodes(self):
        """Two rotatable proxies become the hops of an auto chain (no Bridge flag, outside the pool, 12.11.2026)."""
        nodes = [i for i in self.app.instances if pw.has_url(i.cfg) and not pw.always_watched(i)][-2:]
        old, old_chains = [(i, i.cfg.get("sid")) for i in nodes], settings_manager.get_setting("chains", None)
        for n, i in enumerate(nodes):
            i.cfg["sid"] = i.cfg.get("sid") or f"Proxy-chain-{n}"
        settings_manager.set_setting("chains", {"version": 1, "counter": 1, "chains": [
            {"id": "chain-1", "name": "Auto", "auto": True, "port": 1901,
             "hops": [{"kind": "proxy", "ref": nodes[0].cfg["sid"]}, {"kind": "proxy", "ref": nodes[1].cfg["sid"]}]}]})

        def undo():
            settings_manager.set_setting("chains", old_chains)
            for i, sid in old:
                if sid is None:
                    i.cfg.pop("sid", None)
        self.addCleanup(undo)
        return {i.get_listen()[1] for i in nodes}

    def test_startup_with_rotation_starts_the_chain_nodes(self):
        chain_ports = self.with_chain_nodes()
        self.ar.set_enabled(True)
        self.app.watcher_enabled = True
        self.app.watcher_initial_start()
        self.sb.settle(30)
        started = {p for kind, p in self.sb.start_attempts if kind == "start_async"}
        active = self.ar.state().active(pw.get_scope())
        pool = {i.get_listen()[1] for i in self.app.instances if self.ar.member_id(i) in active}
        self.assertEqual(len(active), 3)
        self.assertFalse(pool & chain_ports)                              # chain nodes take no place
        self.assertEqual(started, self.pinned_ports() | pool | chain_ports)

    def test_switch_on_never_offers_to_stop_the_chain_nodes(self):
        chain_ports = self.with_chain_nodes()
        self.run_switch_on(True)
        self.assertTrue(self.stopped)
        self.assertFalse(set(self.stopped) & chain_ports)


if __name__ == "__main__":
    unittest.main()
