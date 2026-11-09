"""globe_check.py: the manual check by a click on a globe (decision of the user 08.11.2026) - run_check states
(checking -> ok / fail -> idle after fail_ms), a second click while it runs is ignored, an exception is a failure;
GlobeCanvas (a Label-like globe with the wheel) and CanvasSpinner in a withdrawn Tk root (never shown)."""

import re
import threading
import tkinter as tk
import unittest

import globe_check
from globe_check import GlobeCanvas, run_check

COLORS = {"green": "#00ff00", "red": "#ff0000", "muted": "#777777"}


class FakeAnchor:
    """`after` of a widget: the callbacks are kept and run by the test (as the Tk thread would)."""

    def __init__(self, gone: bool = False):
        self.jobs = []
        self.gone = gone

    def after(self, ms, fn):
        if self.gone:
            raise RuntimeError("the window is gone")
        self.jobs.append((ms, fn))

    def run(self, ms=None):
        """Run the first job (with that delay)."""
        for k, (delay, fn) in enumerate(self.jobs):
            if ms is None or delay == ms:
                del self.jobs[k]
                fn()
                return delay
        raise AssertionError(f"no job {ms}: {self.jobs}")


def inline(fn):
    fn()


class RunCheckTest(unittest.TestCase):
    def setUp(self):
        self.states = []
        self.done = []

    def run_one(self, check, key="k", anchor=None, thread=inline, fail_ms=globe_check.FAIL_MS):
        anchor = anchor or FakeAnchor()
        got = run_check(anchor, check, self.states.append, key=key, done=self.done.append, fail_ms=fail_ms,
                        thread=thread)
        self.addCleanup(globe_check._running.discard, key)
        return got, anchor

    def test_ok(self):
        got, anchor = self.run_one(lambda: True)
        self.assertTrue(got)
        self.assertEqual(self.states, ["checking"])
        self.assertTrue(globe_check.busy("k"))                     # until the Tk thread takes the result
        self.assertEqual(anchor.run(0), 0)
        self.assertEqual(self.states, ["checking", "ok"])
        self.assertEqual(self.done, [True])
        self.assertFalse(globe_check.busy("k"))
        self.assertEqual(anchor.jobs, [])                         # no "idle" after a success: it stays green

    def test_fail_then_idle_after_fail_ms(self):
        _, anchor = self.run_one(lambda: 0, fail_ms=1234)
        anchor.run(0)
        self.assertEqual(self.states, ["checking", "fail"])
        self.assertEqual(self.done, [False])
        self.assertEqual(anchor.run(1234), 1234)
        self.assertEqual(self.states, ["checking", "fail", "idle"])

    def test_exception_is_a_failure(self):
        def boom():
            raise OSError("no route")
        _, anchor = self.run_one(boom)
        anchor.run(0)
        self.assertEqual(self.states, ["checking", "fail"])
        self.assertEqual(anchor.jobs[0][0], globe_check.FAIL_MS)

    def test_second_click_while_running_is_ignored(self):
        held = []
        got, anchor = self.run_one(lambda: True, thread=held.append)   # the check has not run yet
        self.assertTrue(got)
        again = run_check(anchor, lambda: True, self.states.append, key="k", thread=inline)
        self.assertFalse(again)
        self.assertEqual(self.states, ["checking"])
        other, _ = self.run_one(lambda: True, key="other")            # another globe: its own check
        self.assertTrue(other)
        held[0]()
        anchor.run(0)
        self.assertEqual(self.states[-1], "ok")
        self.assertTrue(run_check(anchor, lambda: True, self.states.append, key="k", thread=held.append))

    def test_window_gone_releases_the_key(self):
        anchor = FakeAnchor(gone=True)
        run_check(anchor, lambda: True, self.states.append, key="gone", thread=inline)
        self.assertFalse(globe_check.busy("gone"))

    def test_runs_in_a_thread_by_default(self):
        names = []
        event = threading.Event()

        def check():
            names.append(threading.current_thread().name)
            event.set()
            return True
        anchor = FakeAnchor()
        run_check(anchor, check, self.states.append, key="thread")
        self.addCleanup(globe_check._running.discard, "thread")
        self.assertTrue(event.wait(5))
        self.assertEqual(names, ["globe-check"])

    def test_default_key_is_the_anchor(self):
        anchor = FakeAnchor()
        held = []
        self.assertTrue(run_check(anchor, lambda: True, self.states.append, thread=held.append))
        self.addCleanup(globe_check._running.discard, id(anchor))
        self.assertTrue(globe_check.busy(id(anchor)))

    def test_color_of(self):
        self.assertEqual(globe_check.color_of("ok", COLORS), "#00ff00")
        self.assertEqual(globe_check.color_of("fail", COLORS), "#ff0000")
        self.assertEqual(globe_check.color_of("checking", COLORS, idle="#00ff00"), "#00ff00")
        self.assertEqual(globe_check.color_of("idle", COLORS), "#777777")


class GlobeCanvasTest(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)

    def test_label_like_config_and_cget(self):
        clicks = []
        g = GlobeCanvas(self.root, bg="#111111", fg="#777777", on_click=lambda: clicks.append(1))
        g.pack()
        self.assertEqual(g.cget("fg"), "#777777")
        self.assertEqual(g.cget("foreground"), "#777777")
        g.config(fg="#00ff00", bg="#222222")
        self.assertEqual(g.cget("fg"), "#00ff00")
        self.assertEqual(g.widget.itemcget(g.text, "fill"), "#00ff00")
        self.assertEqual(g.cget("bg"), "#222222")
        g.configure(fg="#ff0000")
        self.assertEqual(g.cget("fg"), "#ff0000")
        self.assertEqual(g.widget.itemcget(g.text, "text"), globe_check.GLOBE)
        self.assertEqual(str(g.widget.cget("cursor")), "hand2")
        script = g.widget.bind("<Button-1>")               # the root is never shown: run the binding as a click
        g.widget.tk.eval(re.sub(r"%.", "0", script))
        self.assertEqual(clicks, [1])
        self.assertTrue(g.winfo_exists())
        plain = GlobeCanvas(self.root, bg="#111111", fg="#777777")
        self.assertEqual(str(plain.widget.cget("cursor")), "")
        self.assertEqual(plain.widget.bind("<Button-1>"), "")

    def test_show(self):
        g = GlobeCanvas(self.root, bg="#111111", fg="#777777")
        g.show("checking", COLORS, idle="#777777")
        self.assertTrue(g.spinner.running)
        self.assertEqual(g.cget("fg"), "#777777")
        self.assertEqual(g.widget.type(g.spinner.item), "arc")
        g.spinner._tick()
        g.show("fail", COLORS)
        self.assertFalse(g.spinner.running)
        self.assertEqual(g.cget("fg"), "#ff0000")
        g.show("idle", COLORS, idle="#777777")
        self.assertEqual(g.cget("fg"), "#777777")
        g.show("ok", COLORS)
        self.assertEqual(g.cget("fg"), "#00ff00")

    def test_destroyed_while_turning(self):
        g = GlobeCanvas(self.root, bg="#111111", fg="#777777")
        g.show("checking", COLORS)
        g.widget.destroy()                                # a redraw of the window
        self.assertFalse(g.spinner.running)
        self.assertFalse(g.winfo_exists())
        g2 = GlobeCanvas(self.root, bg="#111111", fg="#777777")
        g2.show("checking", COLORS)
        g2.destroy()
        self.assertFalse(g2.spinner.running)

    def test_canvas_spinner(self):
        cv = tk.Canvas(self.root, width=50, height=50)
        sp = globe_check.CanvasSpinner(cv, 20, 20, 10, color="#89b4fa")
        sp.start()
        sp.start()                                        # twice: one arc
        self.assertEqual(len(cv.find_withtag(sp.tag)), 1)
        sp.move(30, 30, 12)
        self.assertEqual([round(x) for x in cv.coords(sp.item)], [18, 18, 42, 42])
        before = sp.angle
        sp._tick()
        self.assertNotEqual(sp.angle, before)
        sp.stop()
        self.assertFalse(sp.running)
        self.assertEqual(cv.find_withtag(sp.tag), ())


if __name__ == "__main__":
    unittest.main()
