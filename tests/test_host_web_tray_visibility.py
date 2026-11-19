"""app_window: the window hidden to tray hides its WebView2 too (19.11.2026, CPU: the main window in the tray took
~2.3% CPU + 6 MB/s I/O - Form.Hide() left CoreWebView2Controller.IsVisible True, the page kept rendering). The X
hides the control (controller IsVisible False), every show path shows it again before / with the form's Show();
minimized windows and pywebview's hidden start are not touched. No window: WinForms objects are fakes that model
WebView2.OnVisibleChanged (IsVisible = Visible) and a child's Visible reading False under a hidden parent."""

from __future__ import annotations

import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1] / "webui_proto" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import app_window as aw  # noqa: E402

REAL_CONTROLLER = aw._controller


class FakeController:
    def __init__(self):
        self.IsVisible = True


class FakeWebView:
    """WinForms WebView2: own visible state; Visible = own state and the parent's. Set: when the effective Visible
    differs from the value -> OnVisibleChanged (controller.IsVisible = Visible); equal (e.g. False on a child of a
    hidden form) -> only the own state bit, the controller is not told (the real SetVisibleCore)."""

    def __init__(self, form):
        self.form, self.own, self.sets, self.ctl = form, True, 0, FakeController()

    @property
    def Parent(self):
        return self.form

    @property
    def is_visible(self):
        return self.ctl.IsVisible

    @property
    def Visible(self):
        return self.own and self.form.shown

    @Visible.setter
    def Visible(self, v):
        self.sets += 1
        v = bool(v)
        changed = v != self.Visible
        self.own = v
        if changed:
            self.ctl.IsVisible = self.Visible        # WebView2.OnVisibleChanged

    def parent_visible_changed(self):
        if self.Visible:                             # WinForms: only a child that is Visible after the change
            self.ctl.IsVisible = True


class FakeForm:
    def __init__(self):
        self.shown, self.minimized = True, False
        self.webview = FakeWebView(self)
        self.visible_changed = []

    @property
    def Visible(self):
        return self.shown

    def _set(self, v):
        if v == self.shown:
            return
        self.shown = v
        for h in self.visible_changed:              # Control.OnVisibleChanged: handlers first, then the children
            h(self, None)
        if v:
            self.webview.parent_visible_changed()

    def Show(self):
        self._set(True)

    def Hide(self):
        self._set(False)


def make(state=None):
    f = FakeForm()
    win = types.SimpleNamespace(native=f)
    st = {"kick": threading.Event(), "quit": False} if state is None else state
    f.visible_changed.append(lambda _s, _a: aw._on_visible_changed(win, st))
    return win, f, st


def close(win, st):
    args = types.SimpleNamespace(CloseReason="UserClosing", Cancel=False)
    with mock.patch.object(aw, "APP", "main"), mock.patch.object(aw, "_controller", lambda wv: wv.ctl):
        aw._on_form_closing(win, st, args)
    return args


class _Patched(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(aw, "_controller", lambda wv: wv.ctl)
        p.start()
        self.addCleanup(p.stop)


class WebVisibleTest(_Patched):
    def test_none_and_no_change(self):
        self.assertFalse(aw.web_visible(None, True))
        self.assertFalse(aw.web_visible(None, False))
        _w, f, _s = make()
        self.assertFalse(aw.web_visible(f.webview, True))     # already visible: not touched
        self.assertEqual(f.webview.sets, 0)

    def test_visible_set_on_hidden_form_does_not_reach_the_controller(self):
        """Why the hide goes BEFORE Form.Hide() (19.11.2026 sandbox: hidden after the form -> page stayed visible)."""
        f = FakeForm()
        f.Hide()
        f.webview.Visible = False
        self.assertTrue(f.webview.is_visible)
        self.assertTrue(aw.web_visible(f.webview, False))     # the direct controller fallback
        self.assertFalse(f.webview.is_visible)

    def test_controller_unavailable(self):
        f = FakeForm()
        self.assertTrue(aw.web_visible(f.webview, False, controller=lambda _wv: None))
        self.assertFalse(f.webview.is_visible)                # via OnVisibleChanged (form shown)
        self.assertIsNone(REAL_CONTROLLER(object()))           # no .NET object: None, no exception


class TrayHideShowTest(_Patched):
    def test_x_hides_the_controller(self):
        win, f, st = make()
        args = close(win, st)
        self.assertTrue(args.Cancel)
        self.assertFalse(f.Visible)
        self.assertFalse(f.webview.is_visible)                # the page gets visibilityState 'hidden'
        self.assertTrue(st["tray"])

    def test_form_hide_alone_left_it_visible(self):
        """The bug: Form.Hide() without the fix - the controller stays IsVisible True."""
        f = FakeForm()
        f.Hide()
        self.assertTrue(f.webview.is_visible)

    def test_bring_up_shows_it_again(self):
        win, f, st = make()
        close(win, st)
        st["kick"].clear()
        with mock.patch.dict("os.environ", {aw.OFFSCREEN_ENV: "1"}), \
                mock.patch.dict(sys.modules, {"webview": types.ModuleType("webview"),
                                              "webview.platforms": types.ModuleType("webview.platforms"),
                                              "webview.platforms.winforms": types.SimpleNamespace(
                                                  WinForms=types.SimpleNamespace(FormWindowState=types.SimpleNamespace(
                                                      Minimized="min", Normal="normal"))),
                                              }):
            f.WindowState = "normal"
            aw._bring_up(win)
        self.assertTrue(f.Visible)
        self.assertTrue(f.webview.is_visible)
        self.assertTrue(f.webview.own)
        self.assertFalse(st["tray"])

    def test_any_other_show_path_shows_it_again(self):
        """pywebview show() / an outside ShowWindow: only the form is shown - VisibleChanged brings the control."""
        win, f, st = make()
        close(win, st)
        st["kick"].clear()
        f.Show()
        self.assertTrue(f.webview.is_visible)
        self.assertTrue(st["kick"].is_set())                  # surface watch looks right away
        self.assertFalse(st["tray"])

    def test_hidden_start_is_not_touched(self):
        """pywebview hidden=True: Show + Hide of the form before the page loads - the control is not hidden."""
        win, f, st = make()
        f.Hide()
        self.assertTrue(f.webview.own)
        self.assertEqual(f.webview.sets, 0)
        f.Show()
        self.assertTrue(f.webview.is_visible)

    def test_minimize_not_touched(self):
        win, f, st = make()
        f.minimized = True                                    # minimized: the form stays Visible, no VisibleChanged
        self.assertTrue(f.webview.is_visible)
        self.assertEqual(f.webview.sets, 0)

    def test_quit_closes_without_hiding(self):
        win, f, st = make()
        st["quit"] = True
        args = close(win, st)
        self.assertFalse(args.Cancel)
        self.assertTrue(f.Visible)
        self.assertEqual(f.webview.sets, 0)

    def test_recreated_while_in_tray_is_hidden(self):
        """_hook of a new WebView2 (recreated after BrowserProcessExited) while the window is in the tray."""
        win, f, st = make()
        close(win, st)
        new = FakeWebView(f)
        new.CoreWebView2 = mock.MagicMock()
        f.webview = new
        f.Handle = types.SimpleNamespace(ToInt64=lambda: 1)
        st.update(wv=None)
        aw._hook(win, st)
        self.assertFalse(new.is_visible)                      # hidden form: the controller set directly
        f.Show()
        self.assertTrue(new.is_visible)


if __name__ == "__main__":
    unittest.main()
