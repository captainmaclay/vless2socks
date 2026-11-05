"""The SystemProfile line and badges of a proxy card (SYSTEM_PROFILE_SPEC.md 8.3): since stage 4 of the mods they
are node tags of mod "profiles" (MODS_CONTRACT.md "Stage 4"), built by mods/profiles/node_tags.py and drawn by the
host; the old labels of the node (system_proxy_label, account_label) and any guess by the port are never shown."""

import unittest

import gui
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base


class CardLineTest(_Base):
    def card(self, pinned=True, tags=True):
        inst = self.add_proxy(1018, "node")
        inst.cfg.update({"url": "socks5://h:1", "system_proxy_label": "System_Proxy (9 профиль)",
                         "account_label": "old@label"})
        d = sp.empty()
        if pinned:
            sp.create(d, pid=4, logical=2)
            sp.pin(d, 4, 1018, self.nodes())
            sp.set_email(d, 4, "acc4@example.com")
        if tags:
            helpers.push_tags(self.app, d)
        return self.app._card_model(inst, 0, None)

    def test_pinned_node_shows_its_profile(self):
        model = self.card()
        self.assertIn("SystemProfile {2} · Profile-4: acc4@example.com", model.ports)
        self.assertIn((" 🧩 SystemProfile {2} · Profile-4 ", gui.C["yellow"]), model.badges)
        for old in ("old@label", "9 профиль", "Vendor C ["):
            self.assertNotIn(old, model.ports + " ".join(b[0] for b in model.badges))
        self.assertEqual(model.badge_edits, {})            # edits live on the SystemProfile card

    def test_unpinned_system_proxy_gets_the_default_tag(self):
        model = self.card(pinned=False)
        self.assertIn("SystemProxy · " + gui.t("sp_not_pinned"), model.ports)

    def test_without_any_mod_tags_the_card_has_no_profile_line(self):
        model = self.card(pinned=False, tags=False)
        self.assertNotIn("SystemProfile", model.ports)
        self.assertNotIn("SystemProxy ·", model.ports)
        self.assertFalse(any("🧩" in b[0] for b in model.badges))


if __name__ == "__main__":
    unittest.main()
