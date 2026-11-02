"""Drag and drop of the Overview group tabs (tab_drag.py, SYSTEM_PROFILE_SPEC.md 8.2)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tkinter as tk

import proxy_groups
import tab_drag
from macui import MacTabChip
from tests.test_system_profile_gui import _Base


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.r = tab_drag.ChipReorder(container=None, on_reorder=lambda order: None, gap=6)
        self.sizes = {"a": (100, 30), "b": (80, 30), "c": (120, 30)}

    def test_wraps_like_the_packed_strip(self):
        pos = self.r.layout(["a", "b", "c"], self.sizes, avail=250)
        self.assertEqual(pos, {"a": (0, 0), "b": (106, 0), "c": (0, 36)})       # c does not fit: next line

    def test_dragged_chip_lands_on_the_nearest_slot(self):
        self.r.items = [("a", None), ("b", None), ("c", None)]
        self.r._drag = {"sizes": self.sizes, "avail": 1000}
        self.assertEqual(self.r._best_order("a", 300, 0), ["b", "c", "a"])        # dragged to the far right
        self.assertEqual(self.r._best_order("c", 0, 0), ["c", "a", "b"])          # dragged to the start
        self.assertEqual(self.r._best_order("b", 100, 0), ["a", "b", "c"])        # barely moved: same place


class GuiTest(_Base):
    def test_drop_saves_the_new_order_and_rebuilds(self):
        a, b = proxy_groups.create_group("Alpha"), proxy_groups.create_group("Beta")
        proxy_groups.set_group_tabs([a["id"], "sys:system", b["id"]])
        self.app._group_tabs_frame = tk.Frame(self.app)              # the strip (bare test app has none)
        self.app._rebuild_group_tabs()
        self.assertEqual(list(self.app._group_tab_widgets), [a["id"], "sys:system", b["id"]])
        self.assertEqual([k for k, _ in self.app._tab_reorder.items], [a["id"], "sys:system", b["id"]])
        self.app._on_group_tabs_reordered([b["id"], a["id"], "sys:system"])
        self.assertEqual(proxy_groups.get_group_tabs(), [b["id"], a["id"], "sys:system"])   # saved (settings.json)
        self.assertEqual(list(self.app._group_tab_widgets), [b["id"], a["id"], "sys:system"])

    def test_release_after_a_drag_does_not_open_the_tab(self):
        opened = []
        chip = MacTabChip(self.app, text="Alpha", command=lambda: opened.append(1))
        chip._drag_moved = True
        chip._on_click(type("E", (), {"x": 1})())
        self.assertEqual(opened, [])
        chip._on_click(type("E", (), {"x": 1})())                                # a plain click still opens it
        self.assertEqual(opened, [1])
        chip.destroy()


if __name__ == "__main__":
    unittest.main()
