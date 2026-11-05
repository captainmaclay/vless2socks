"""The section of mod "profiles" in the Overview (SYSTEM_PROFILE_SPEC.md 8.1, 8.2, 7.8): the real cards of the mod
(mods/profiles/cards.py) drawn by the host - place above the proxies, the live node part, the system category tab,
clicks going back to the mod, a store error. Ported from the pre-stage-4 test_system_profile_gui.py."""

import unittest
from unittest import mock

import gui
import proxy_groups
import store as store_mod
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base
from tests.test_proxy_groups import _buttons, _texts


class SectionTest(_Base):
    def pinned(self, port=1019, name="SystemProxy5", pid=5):
        node = self.add_proxy(port, name)
        d = sp.empty()
        sp.create(d, pid=pid, logical=1)
        sp.pin(d, pid, port, self.nodes())
        helpers.push_cards(self.app, d)
        return node

    def test_profiles_are_above_every_proxy_in_list_and_group_views(self):
        self.add_proxy(1081, "plain", system=False)
        d = sp.empty()
        sp.create(d)
        helpers.push_cards(self.app, d)
        for mode in (proxy_groups.VIEW_LIST, proxy_groups.VIEW_GROUPS):
            self.app.overview_view_mode = mode
            self.app.refresh_overview()
            self.assertLess(self.card_y(helpers.card_key(1)), self.card_y(self.app.instances[0]), mode)

    def test_pinned_node_shown_and_button_asks_the_mod_for_the_change_window(self):
        self.pinned()
        self.app.refresh_overview()
        self.assertIn("SystemProxy: SystemProxy5 :1019", _texts(self.app))
        button = _buttons(self.app, "sp_node", helpers.card_key(5))
        self.assertEqual(len(button), 1)
        with mock.patch.object(self.app, "_mod_send_action") as send:
            self.app.overview_view.invoke(button[0])
        send.assert_called_once_with("profiles", "5", "repin", [5])

    def test_node_state_change_redraws_its_profile_card_on_the_profile_tab(self):
        node = self.pinned()
        self.app.overview_view_mode = proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)
        self.app.refresh_overview()
        self.app.update_idletasks()
        self.assertNotIn(node, self.app.overview_view.card_slots)
        with mock.patch.object(self.app.overview_view, "update_card") as upd:
            self.app.update_overview_card(node)
            self.app.update_idletasks()
        self.assertEqual([c.args[0].key for c in upd.call_args_list], [helpers.card_key(5)])

    def test_profile_tab_shows_only_profiles(self):
        self.add_proxy(1081, "plain", system=False)
        self.app.overview_view_mode = proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)
        self.app.refresh_overview()
        texts = _texts(self.app)
        self.assertIn(gui.t("sp_empty_hint"), texts)
        self.assertNotIn("plain", texts)

    def test_installed_set_shows_on_the_card(self):
        d = sp.empty()
        sp.create(d)
        sp.GUI_VBS_DIR.mkdir()
        (sp.GUI_VBS_DIR / "run_claude_gui_1.vbs").write_text("x")
        helpers.push_cards(self.app, d)
        # the card model, not the canvas: a badge with no room on a narrow card is not drawn (overview_view._draw_card)
        badges = [b[0] for row in self.app._mod_section_rows(True, False) for b in getattr(row, "badges", [])]
        self.assertIn(" GUI ✓ ", badges)
        self.assertIn(" CLI – ", badges)

    def test_right_click_on_a_profile_card_asks_the_mod_for_its_menu(self):
        d = sp.empty()
        sp.create(d)
        helpers.push_cards(self.app, d)
        self.app.refresh_overview()
        self.app.update_idletasks()
        with mock.patch.object(self.app, "_mod_send_action") as send:
            self.app._open_card_context_menu(helpers.card_key(1), 10, 10)
        send.assert_called_once_with("profiles", "1", "context_menu", [1, 10, 10])

    def test_broken_store_shows_its_error_and_is_not_overwritten(self):
        sp.STORE_FILE.write_text("{broken", encoding="utf-8")
        store = store_mod.Store(None)
        data, error = store.read()
        self.assertTrue(error)
        helpers.push_cards(self.app, data, error=error)
        self.app.overview_view_mode = proxy_groups.group_view_mode(proxy_groups.PROFILE_CATEGORY_ID)
        self.app.refresh_overview()
        self.assertTrue(any(t.startswith(gui.t("sp_store_error", error="")[:20]) for t in _texts(self.app)))
        self.app.overview_view_mode = proxy_groups.VIEW_GROUPS   # the common list shows the error too, with no cards
        self.app.refresh_overview()
        self.assertTrue(any(t.startswith(gui.t("sp_store_error", error="")[:20]) for t in _texts(self.app)))
        with self.assertRaises(sp.SystemProfileError):
            store.create()
        self.assertEqual(sp.STORE_FILE.read_text(encoding="utf-8"), "{broken")

    def test_refresh_writes_nothing_into_the_nodes(self):
        node = self.add_proxy(1019, "SystemProxy5")
        before = dict(node.cfg)
        self.app._ipc_on_refresh()
        self.app.update()
        self.assertEqual(node.cfg, before)


if __name__ == "__main__":
    unittest.main()
