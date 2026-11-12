"""Overview: the whole WorkSpace shown, running proxies above the others (user 12.11.2026, ordering.running_first).

Running-first is the first key of the card order: inside the running and the stopped part the user's order (drag
positions / # / sort by type) stays; the groups view keeps it inside every group. A start / stop re-sorts with one
coalesced redraw; a drop is saved in the user's order (running-first is never written to dnd_pos)."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import gui
import ordering
import proxy_groups
import proxy_watcher
import settings_manager
import workspaces
from tests.gui_base import _Base


class RunningFirstHelper(unittest.TestCase):
    def test_running_first_is_stable(self):
        on = {"b", "d"}
        self.assertEqual(ordering.running_first("abcde", on.__contains__), ["b", "d", "a", "c", "e"])

    def test_nothing_or_everything_running_keeps_the_order(self):
        self.assertEqual(ordering.running_first("abc", lambda k: False), list("abc"))
        self.assertEqual(ordering.running_first("abc", lambda k: True), list("abc"))

    def test_every_item_kept(self):
        items = list(range(200))
        out = ordering.running_first(items, lambda k: k % 7 == 0)
        self.assertEqual(sorted(out), items)
        self.assertEqual(out[:29], [k for k in items if k % 7 == 0])

    def test_default_on_and_toggle(self):
        store = {}
        self.assertTrue(ordering.is_running_first(lambda k, d: store.get(k, d)))
        store[ordering.RUNNING_FIRST_KEY] = False
        self.assertFalse(ordering.is_running_first(lambda k, d: store.get(k, d)))

    def test_groups_keep_running_first_inside_each_group(self):
        groups = [{"id": "g1", "name": "G1"}, {"id": "g2", "name": "G2"}]
        member = {"a": ["g1"], "b": ["g2"], "c": ["g1"], "d": ["g2"], "e": []}
        on = {"c", "d"}
        pool = ordering.running_first("abcde", on.__contains__)
        sections = proxy_groups.partition(pool, groups, member.get)
        self.assertEqual([(g["id"] if g else None, m) for g, m in sections],
                         [("g1", ["c", "a"]), ("g2", ["d", "b"]), (None, ["e"])])

    def test_drop_order_back_in_the_user_order(self):
        on = {"c"}
        base = ["a", "b", "c", "d"]                         # the user's order; shown: c, a, b, d
        # "d" dragged above "a" among the stopped ones: c, d, a, b
        new = ordering.drop_order(["c", "d", "a", "b"], base, on.__contains__)
        self.assertEqual(new, ["d", "a", "c", "b"])         # c keeps its own place among the user's order
        self.assertEqual(ordering.running_first(new, on.__contains__), ["c", "d", "a", "b"])   # as dropped

    def test_drop_order_unchanged_drop_is_the_base(self):
        on = {"b", "d"}
        base = ["a", "b", "c", "d"]
        shown = ordering.running_first(base, on.__contains__)
        self.assertEqual(ordering.drop_order(shown, base, on.__contains__), base)


class RunningFirstOverview(_Base):
    """The real _render_overview / _flush_card_updates / on_card_reorder on a withdrawn Tk root."""

    def setUp(self):
        super().setUp()
        self.app.overview_view.on_card_reorder = self.app.on_card_reorder
        self.p = [self.add_proxy(1201 + i, f"P{i}", system=False) for i in range(6)]

    def names(self):
        self.app.update_idletasks()
        return [r.name for r in self.app.overview_view.rows
                if isinstance(r, gui.CardModel) and not isinstance(r.key, tuple)]

    def render(self, mode=proxy_groups.VIEW_LIST):
        self.app.overview_view_mode = mode
        self.app._render_overview()
        return self.names()

    def test_list_running_first_whole_list(self):
        self.p[3].running = True
        self.p[5].running = True
        self.assertEqual(self.render(), ["P3", "P5", "P0", "P1", "P2", "P4"])

    def test_toggle_off_keeps_the_user_order(self):
        self.p[4].running = True
        settings_manager.set_setting(ordering.RUNNING_FIRST_KEY, False)
        self.assertEqual(self.render(), [f"P{i}" for i in range(6)])

    def test_whole_workspace_running_first(self):
        ws = workspaces.create()
        g = proxy_groups.create_group("Fin")
        workspaces.set_group(ws["id"], g["id"], True)
        for i in (0, 2, 4):
            proxy_groups.add_group_ref(self.p[i].cfg, g["id"])   # in the WorkSpace through the group
        workspaces.set_proxy(self.p[5].cfg, ws["id"], True)      # and one by itself
        proxy_watcher.set_scope(ws["id"])
        self.p[4].running = True
        self.p[1].running = True                                 # running, but not in the WorkSpace
        self.assertEqual(self.render(), ["P4", "P0", "P2", "P5"])
        # groups view: running first inside the group, the single proxy in Unsorted
        self.assertEqual(self.render(proxy_groups.VIEW_GROUPS), ["P4", "P0", "P2", "P5"])
        self.p[5].running = True
        self.p[4].running = False
        self.assertEqual(self.render(proxy_groups.VIEW_GROUPS), ["P0", "P2", "P4", "P5"])

    def test_groups_view_running_first_in_each_group(self):
        g1, g2 = proxy_groups.create_group("A"), proxy_groups.create_group("B")
        for i in (0, 1, 2):
            proxy_groups.add_group_ref(self.p[i].cfg, g1["id"])
        for i in (3, 4, 5):
            proxy_groups.add_group_ref(self.p[i].cfg, g2["id"])
        self.p[2].running = True
        self.p[5].running = True
        self.assertEqual(self.render(proxy_groups.VIEW_GROUPS), ["P2", "P0", "P1", "P5", "P3", "P4"])

    def test_start_resorts_with_one_redraw(self):
        self.render()
        calls = []
        real = self.app.refresh_overview
        self.app.refresh_overview = lambda: (calls.append(1), real())
        self.p[2].running = True
        self.p[4].running = True
        self.app.update_overview_card(self.p[2])
        self.app.update_overview_card(self.p[4])
        self.app.update_idletasks()                        # the pending flush (and its redraw) runs
        self.assertEqual(calls, [1])                       # a burst of starts: one coalesced redraw
        self.app.update()
        self.assertEqual(self.names(), ["P2", "P4", "P0", "P1", "P3", "P5"])
        # a state change that keeps the place (health, IP) is an in-place card update, no re-sort
        calls.clear()
        self.app.update_overview_card(self.p[2])
        self.app.update_idletasks()                        # the pending flush (and its redraw) runs
        self.assertEqual(calls, [])

    def test_drop_is_saved_in_the_user_order(self):
        self.p[3].running = True
        self.render()                                      # P3, P0, P1, P2, P4, P5
        keys = [self.p[3], self.p[5], self.p[0], self.p[1], self.p[2], self.p[4]]   # P5 dropped below P3
        self.app.on_card_reorder(keys)
        self.app.update()
        self.assertEqual(self.names(), ["P3", "P5", "P0", "P1", "P2", "P4"])
        self.p[3].running = False                          # stopped: back to its own place in the user's order
        self.assertEqual(self.render(), ["P5", "P0", "P1", "P3", "P2", "P4"])


if __name__ == "__main__":
    unittest.main()
