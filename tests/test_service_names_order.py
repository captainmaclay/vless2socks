"""Service names and card order on the host side (SYSTEM_PROFILE_SPEC.md 21, 22): Proxy-n given once and kept,
drag and drop in the Overview, the shared "sort by default" toggle. The profile side (Profile-N, pins, the launch
gate, the Пульт) is in tests/test_profiles_order.py."""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cards
import gui
import ordering
import service_names
import settings_manager
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base


class ServiceNames(unittest.TestCase):
    def test_new_proxies_get_the_next_free_number(self):
        cfgs = [{"sid": "Proxy-3"}, {}, {"sid": "junk"}]
        self.assertTrue(service_names.ensure_proxy_sids(cfgs))
        self.assertEqual([c["sid"] for c in cfgs], ["Proxy-3", "Proxy-4", "Proxy-5"])

    def test_a_copy_with_anothers_sid_gets_a_new_one(self):
        cfgs = [{"sid": "Proxy-1"}, {"sid": "Proxy-2"}, {"sid": "Proxy-1"}]
        service_names.ensure_proxy_sids(cfgs)
        self.assertEqual([c["sid"] for c in cfgs], ["Proxy-1", "Proxy-2", "Proxy-3"])   # the first keeps it

    def test_existing_names_never_change(self):
        cfgs = [{"sid": "Proxy-7", "name": "a"}, {"sid": "Proxy-2", "name": "b"}]
        self.assertFalse(service_names.ensure_proxy_sids(cfgs))
        cfgs[0]["name"] = "renamed"
        cfgs.reverse()
        self.assertFalse(service_names.ensure_proxy_sids(cfgs))
        self.assertEqual({c["name"]: c["sid"] for c in cfgs}, {"renamed": "Proxy-7", "b": "Proxy-2"})

    def test_shown_name(self):
        self.assertEqual(service_names.shown_name("", "Profile-3"), "Profile-3")
        self.assertEqual(service_names.shown_name("  ", "Profile-3"), "Profile-3")
        self.assertEqual(service_names.shown_name("Работа", "Profile-3"), "Работа")


class Ordering(unittest.TestCase):
    def test_sort_key(self):
        self.assertLess(ordering.sort_key(None, 1, False), ordering.sort_key(None, 2, False))
        self.assertLess(ordering.sort_key(0, 9, False), ordering.sort_key(1, 1, False))       # drag wins
        self.assertLess(ordering.sort_key(5, 1, True), ordering.sort_key(0, 9, True))         # default: number

    def test_reorder_keeps_other_sections_in_place(self):
        shown = ["a", "b", "c", "d", "e"]
        pos = ordering.reorder(shown, ["d", "b", "c"])      # section b, c, d; d dragged on top
        self.assertEqual(sorted(pos, key=pos.get), ["a", "d", "b", "c", "e"])

    def test_reorder_counts_a_key_shown_twice_once(self):
        pos = ordering.reorder(["a", "b", "a", "c"], ["c", "a"])
        self.assertEqual(sorted(pos, key=pos.get), ["c", "b", "a"])

    def test_move(self):
        self.assertEqual(ordering.move(["a", "b", "c"], 0, 2), ["b", "c", "a"])
        self.assertEqual(ordering.move(["a", "b", "c"], 2, 0), ["c", "a", "b"])
        self.assertEqual(ordering.move(["a", "b", "c"], 1, 99), ["a", "c", "b"])


class OverviewDragAndDrop(_Base):
    """Drag and drop on the real OverviewView canvas (events called directly: no mouse, no window shown)."""

    def setUp(self):
        super().setUp()
        self.app.overview_view.on_card_reorder = self.app.on_card_reorder
        self.a = self.add_proxy(1081, "Alpha", system=False)
        self.b = self.add_proxy(1082, "Beta", system=False)
        self.c = self.add_proxy(1083, "Gamma", system=False)
        self.app.refresh_overview()
        self.app.update_idletasks()

    def names(self):
        view = self.app.overview_view
        return [r.name for r in view.rows if isinstance(r, gui.CardModel) and not isinstance(r.key, tuple)]

    def drag(self, key, to_key, below=True, x=None):
        view = self.app.overview_view
        y0 = view.card_slots[key][0][0] + view.CARD_H / 2
        ty = view.card_slots[to_key][0][0] + (view.CARD_H * 0.9 if below else view.CARD_H * 0.1)
        x = view.PAD_X + view.px(3) if x is None else x
        view._drag_press(SimpleNamespace(x=x, y=y0))
        view._drag_motion(SimpleNamespace(x=x, y=y0 + view.px(2)))          # below the threshold: no drag
        self.assertFalse(view.dragging())
        view._drag_motion(SimpleNamespace(x=x, y=(y0 + ty) / 2))
        view._drag_motion(SimpleNamespace(x=x, y=ty))
        view._drag_release(SimpleNamespace(x=x, y=ty))
        self.app.update_idletasks()

    def test_drop_saves_the_order_and_turns_default_off(self):
        settings_manager.set_setting(ordering.SORT_DEFAULT_KEY, True)
        self.app.refresh_overview()
        self.app.update_idletasks()
        saved = self.app.saved
        self.drag(self.a, self.c, below=True)
        self.assertEqual(self.names(), ["Beta", "Gamma", "Alpha"])
        self.assertGreater(self.app.saved, saved)
        self.assertFalse(settings_manager.get_setting(ordering.SORT_DEFAULT_KEY, False))
        self.assertEqual([i.cfg["dnd_pos"] for i in (self.b, self.c, self.a)], [0.0, 1.0, 2.0])
        self.assertEqual([i.cfg["name"] for i in self.app.instances], ["Alpha", "Beta", "Gamma"])  # tabs untouched

    def test_default_toggle_shows_numbers_and_keeps_the_drag_order(self):
        self.drag(self.c, self.a, below=False)
        self.assertEqual(self.names(), ["Gamma", "Alpha", "Beta"])
        self.app.toggle_sort_default()
        self.app.update_idletasks()
        self.assertEqual(self.names(), ["Alpha", "Beta", "Gamma"])
        self.app.toggle_sort_default()
        self.app.update_idletasks()
        self.assertEqual(self.names(), ["Gamma", "Alpha", "Beta"])

    def test_press_on_a_button_is_never_a_drag(self):
        view = self.app.overview_view
        tag = next(t for t in view.buttons("groups", self.a))
        x0, y0, x1, y1 = view.canvas.bbox(tag)
        view._drag_press(SimpleNamespace(x=(x0 + x1) / 2, y=(y0 + y1) / 2))
        self.assertIsNone(view._drag)

    def test_cards_never_leave_their_section(self):
        d = sp.empty()
        sp.create(d, pid=1, logical=1)
        sp.create(d, pid=2, logical=2)
        helpers.push_cards(self.app, d)
        settings_manager.set_setting(gui.SP_PIN_TOP_KEY, True)
        self.app.refresh_overview()
        self.app.update_idletasks()
        view = self.app.overview_view
        keys = []
        view.on_card_reorder = keys.append
        p1, p2 = helpers.card_key(1), helpers.card_key(2)
        y0 = view.card_slots[p1][0][0] + view.CARD_H / 2
        far = view.card_slots[self.c][0][0] + view.CARD_H        # pointer over the proxies' section
        x = view.PAD_X + view.px(3)
        view._drag_press(SimpleNamespace(x=x, y=y0))
        view._drag_motion(SimpleNamespace(x=x, y=far))
        view._drag_release()
        self.assertEqual(keys, [[p2, p1]])                       # only the profiles, profile 1 last

    def test_profile_drop_goes_to_the_mod_which_saves_it(self):
        d = sp.empty()
        sp.create(d, pid=1, logical=1)
        sp.create(d, pid=2, logical=2)
        sp.save(d)
        helpers.push_cards(self.app, d)
        self.app.refresh_overview()
        self.app.update_idletasks()
        with mock.patch.object(self.app, "_mod_send_action") as send:
            self.app.on_card_reorder([helpers.card_key(2), helpers.card_key(1)])
        send.assert_called_once_with("profiles", None, "reorder", ["2", "1"])
        self.assertTrue(self.dialogs().dispatch({"card": None, "id": "reorder", "args": ["2", "1"]}))
        self.assertEqual([p["id"] for p in sp.display_ordered(sp.load(), False)], [2, 1])

    def test_unnamed_profile_shows_its_service_name(self):
        d = sp.empty()
        sp.create(d, pid=3, logical=1)
        self.assertEqual(cards.card_of(d["profiles"][0], "ru", lambda p: {})["name"], "Profile-3")
        sp.set_name(d, 3, "Работа")
        self.assertEqual(cards.card_of(d["profiles"][0], "ru", lambda p: {})["name"], "Работа")
        self.assertEqual(sp.get(d, 3)["id"], 3)


if __name__ == "__main__":
    unittest.main()
