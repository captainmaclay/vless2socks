"""Inline edit of overview card badges: an emptied badge falls back to its default text and
the badge stays visible and editable however the edit ends."""

import tkinter as tk
import unittest
from types import SimpleNamespace

from overview_view import Button, CardModel, OverviewView

PALETTE = {"bg": "#1e1e2e", "card": "#262637", "overlay": "#313244", "hover": "#45475a", "text": "#cdd6f4",
           "subtext": "#a6adc8", "muted": "#6c7086", "blue": "#89b4fa", "green": "#a6e3a1", "red": "#f38ba8",
           "yellow": "#f9e2af", "teal": "#94e2d5", "peach": "#fab387", "surface": "#181825", "border": "#45475a",
           "purple": "#cba6f7", "orange": "#fab387"}
DEFAULT = "acc1@example.com"


class BadgeInlineEditTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.cv = tk.Canvas(self.root, width=1400, height=300)
        self.view = OverviewView(self.cv, PALETTE)
        self.label = ""
        self.view.render([self._model()])
        self.root.update()

    def tearDown(self):
        self.root.destroy()

    def _model(self) -> CardModel:
        shown = self.label or DEFAULT

        def on_rename(text, _blur):
            # the app's contract (_set_badge_label): empty or default text -> default label
            text = text.strip()
            self.label = "" if text == DEFAULT else text
            self.root.after_idle(lambda: self.view.update_card(self._model()))
            return True

        return CardModel(key="p", dot="#0f0", order_text="#182", name="SystemProxy5", ports="SOCKS5: 127.0.0.1:1019",
                         geo="Finland", geo_fg="#fff", badges=[(" ⚙️ System_Proxy ", "#ff0"), (f" 👤 {shown} ", "#fa8")],
                         badge_edits={1: (shown, on_rename)},
                         buttons=[Button("Stop", lambda: None, name="toggle", width_labels=("Stop", "Start"))])

    def _badge(self):
        for item in self.cv.find_all():
            if self.cv.type(item) == "text" and any(t.endswith("badge1") for t in self.cv.gettags(item)):
                return item
        self.fail("badge text not drawn")

    def _double_click(self):
        """What the badge's <Double-Button-1> binding does."""
        item = self._badge()
        x, y = self.cv.coords(item)
        value, on_rename = self._model().badge_edits[1]
        self.view._start_edit(SimpleNamespace(name=value, on_rename=on_rename), x, y, item, self.view.f_badge)
        self.root.update()
        self.assertIsNotNone(self.view.editor)
        return self.view.editor

    def _assert_badge_shows(self, text):
        self.root.update()
        item = self._badge()
        self.assertIn(self.cv.itemcget(item, "state"), ("", "normal"))
        self.assertIn(text, self.cv.itemcget(item, "text"))
        self.assertFalse([i for i in self.cv.find_all() if self.cv.type(i) == "window"])

    def test_cleared_badge_returns_to_default(self):
        entry = self._double_click()
        entry.delete(0, tk.END)
        self.view._editor_finish(True)    # what <Return> does
        self._assert_badge_shows(DEFAULT)
        self.assertIsNone(self.view.editor)

    def test_second_double_click_saves_first_edit_and_stays_editable(self):
        entry = self._double_click()
        entry.delete(0, tk.END)
        entry = self._double_click()             # canvas clicks do not take the focus: no FocusOut
        self.assertEqual(entry.get(), DEFAULT)
        entry.delete(0, tk.END)
        entry.insert(0, "x@y.z")
        self.view._editor_finish(True)    # what <Return> does
        self._assert_badge_shows("x@y.z")
        self.assertEqual(self.label, "x@y.z")

    def test_click_beside_the_editor_saves_it(self):
        entry = self._double_click()
        entry.delete(0, tk.END)
        entry.insert(0, "new@mail.com")
        self.view._on_click(SimpleNamespace(x=5, y=5))
        self._assert_badge_shows("new@mail.com")
        self.assertIsNone(self.view.editor)

    def test_real_double_click_opens_editor(self):
        """Both the badge's <Double-Button-1> and the canvas' <Button-1> see the 2nd press:
        the editor it opens must survive it. Needs a mapped canvas: invisible (alpha 0),
        never activated, so nothing shows up on the user's screen."""
        self.root.attributes("-alpha", 0.0)
        self.root.overrideredirect(True)
        self.root.geometry("1400x300+0+0")
        self.cv.pack()
        self.root.deiconify()
        self.root.update()
        self.view.render([self._model()])
        self.root.update()
        x, y = (int(v) for v in self.cv.coords(self._badge()))
        x += 20
        self.cv.event_generate("<Enter>", x=x, y=y)
        self.cv.event_generate("<Motion>", x=x, y=y)
        for _ in range(2):
            self.cv.event_generate("<ButtonPress-1>", x=x, y=y)
            self.cv.event_generate("<ButtonRelease-1>", x=x, y=y)
        self.root.update()
        self.assertIsNotNone(self.view.editor, "double click did not open the badge editor")
        self.assertEqual(self.view.editor.get(), DEFAULT)
        # a later single click beside it still saves and closes
        self.view.editor.delete(0, tk.END)
        self.view.editor.insert(0, "z@z.z")
        self.cv.event_generate("<Motion>", x=1300, y=280)
        self.cv.event_generate("<ButtonPress-1>", x=1300, y=280)
        self.root.update()
        self.assertIsNone(self.view.editor)
        self._assert_badge_shows("z@z.z")

    def test_escape_restores_badge(self):
        entry = self._double_click()
        entry.delete(0, tk.END)
        self.view._editor_finish(False)   # what <Escape> does
        self._assert_badge_shows(DEFAULT)


if __name__ == "__main__":
    unittest.main()
