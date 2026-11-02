"""The "Vendor C [N]: email" line under a System Proxy card follows the badges the user edits."""

import tkinter as tk
import unittest
from unittest import mock

import gui
from gui import vendor_c_display

DETECTED = {"account_num": 1, "email": "acc1@example.com", "logged_in": True}


class VendorCDisplayTest(unittest.TestCase):
    def test_badges_win_over_detection(self):
        cfg = {"system_proxy_label": "System_Proxy (4 профиль)", "account_label": "acc4@example.com"}
        self.assertEqual(vendor_c_display(1018, cfg, DETECTED), (4, "acc4@example.com", True))

    def test_without_badges_detection_is_used(self):
        self.assertEqual(vendor_c_display(1018, {}, DETECTED), (1, "acc1@example.com", True))

    def test_number_outside_parentheses_and_partial_override(self):
        cfg = {"system_proxy_label": "Profile 7"}
        self.assertEqual(vendor_c_display(1018, cfg, DETECTED)[0], 7)
        cfg = {"system_proxy_label": "Main profile"}          # no number: keep the detected one
        self.assertEqual(vendor_c_display(1018, cfg, DETECTED)[0], 1)

    def test_not_logged_in(self):
        info = {"account_num": 2, "email": "", "logged_in": False}
        self.assertEqual(vendor_c_display(1016, {}, info), (2, "Не авторизован", False))
        self.assertEqual(vendor_c_display(1016, {"account_label": "a@b.c"}, info), (2, "a@b.c", True))


class CardLineTest(unittest.TestCase):
    """A SystemProxy card shows its SystemProfile (SYSTEM_PROFILE_SPEC.md 8.3), not the old labels / port guess."""

    def card(self, profile):
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        inst = gui.ProxyInstance(root, {"url": "socks5://h:1", "listen": "127.0.0.1:1018", "system_proxy": True,
                                        "system_proxy_label": "System_Proxy (9 профиль)",
                                        "account_label": "old@label"}, 3)
        app = mock.MagicMock()
        app._selection_mode = False
        app._sp_profile_of.return_value = profile
        app._sp_title = lambda p: gui.VlessApp._sp_title(app, p)
        app._sp_node_line = lambda i, p=None: gui.VlessApp._sp_node_line(app, i, p)
        with mock.patch.object(gui, "get_vendor_c_account_for_port", return_value=dict(DETECTED)) as detect:
            model = gui.VlessApp._card_model(app, inst, 0, None)
        detect.assert_not_called()
        return model

    def test_pinned_node_shows_its_profile(self):
        profile = {"id": 4, "logical": 2, "name": "", "pinned_port": 1018, "email": "acc4@example.com", "email_manual": ""}
        model = self.card(profile)
        self.assertIn("SystemProfile {2} · Profile-4: acc4@example.com", model.ports)
        self.assertIn((" 🧩 SystemProfile {2} · Profile-4 ", gui.C["yellow"]), model.badges)
        for old in ("acc1@", "old@label", "9 профиль", "Vendor C ["):
            self.assertNotIn(old, model.ports + " ".join(b[0] for b in model.badges))
        self.assertEqual(model.badge_edits, {})            # edits live on the SystemProfile card now

    def test_unpinned_node(self):
        model = self.card(None)
        self.assertIn("SystemProxy · " + gui.t("sp_not_pinned"), model.ports)


if __name__ == "__main__":
    unittest.main()
