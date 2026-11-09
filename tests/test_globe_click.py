"""Manual reachability check by a click on a globe (globe_check.py, decision of the user 08.11.2026), host side:
the globes of the Overview cards (proxy cards, the node part of the mod cards) and of the proxy tab.

A click starts the check (the probe is mocked, the check runs inline); while it runs a wheel turns around the globe;
success - green; failure (or a stopped node) - red for a while, then gray (never the old green). A click on the geo
line beside the globe does what it did before (copies the IP). A redraw while the check runs keeps the wheel."""

import shutil
import tempfile
import unittest
from pathlib import Path
from tkinter import ttk
from unittest import mock

import globe_check
import gui
import ip_history
import system_profiles as sp
from tests import helpers
from tests.gui_base import _Base

T0 = 1_760_000_000.0


class _GlobeBase(_Base):
    def setUp(self):
        super().setUp()
        self.htmp = Path(tempfile.mkdtemp(prefix="vless_globe_"))
        self.hp = mock.patch.object(ip_history, "STORE_FILE", self.htmp / "ip_history.json")
        self.hp.start()
        ip_history.reload()
        self.app._globe_thread = self.queue_check       # the check runs when the test says so
        self.app._globe_fail_ms = 50
        self.pending = []
        # room for the whole geo line in every redraw (the withdrawn canvas has no real width)
        self.wp = mock.patch.object(self.app.overview_view, "_current_width", return_value=1400)
        self.wp.start()
        self.node = self.add_proxy(1019, "SystemProxy5")
        self.node.running = True
        self.node.healthy = True

    def tearDown(self):
        with globe_check._lock:
            globe_check._running.clear()            # a check left pending by a test never blocks the next one
        self.app.overview_view._stop_spinners()
        globe = getattr(self.node, "ip_globe_label", None)
        if globe is not None:
            globe.spinner.stop()
        for job in self.app.tk.splitlist(self.app.tk.call("after", "info")):
            self.app.after_cancel(job)              # the red -> gray timers, the coalesced redraws
        self.wp.stop()
        self.hp.stop()
        ip_history.reload()
        shutil.rmtree(self.htmp, ignore_errors=True)
        super().tearDown()

    def queue_check(self, fn):
        self.pending.append(fn)

    def finish_check(self, reachable):
        """Run the queued check with the probe answering ``reachable``, then the Tk callbacks it scheduled."""
        with mock.patch.object(gui, "globe_probe", return_value=reachable) as probe:
            while self.pending:
                self.pending.pop(0)()
        self.app.update()
        return probe

    def wait_idle(self):
        self.app.after(self.app._globe_fail_ms + 30, lambda: None)
        for _ in range(40):
            self.app.update()
            if self.app._globe_state(self.node) == "idle":
                return
            self.app.after(10)
        self.fail("the red globe never went gray again")

    def render(self, *models):
        self.app.overview_view.render(list(models))
        self.app.update_idletasks()

    def globe_fill(self, key):
        cv = self.app.overview_view.canvas
        tag = self.app.overview_view.card_slots[key][0][1]
        return cv.itemcget(cv.find_withtag(f"{tag}globe")[0], "fill")


def fire(widget, script):
    """Call a Tk <Button-1> binding script's Python callback as a click would (no mouse simulation)."""
    name = script.split("[", 1)[1].split()[0]
    widget.tk.call(name, "0", "1", "0", "0", "0", "0", "0", "0", "0", "0", "", "0", "", "0", str(widget), "4",
                   "0", "0", "0")


class OverviewCardGlobeTest(_GlobeBase):
    def card(self, inst=None):
        inst = inst or self.node
        return self.app._card_model(inst, self.app.instances.index(inst), None)

    def test_click_on_the_globe_starts_the_check_and_the_wheel_turns(self):
        model = self.card()
        self.assertIsNotNone(model.on_globe_click)
        self.assertFalse(model.globe_spin)
        self.render(model)
        self.assertEqual(self.globe_fill(self.node), gui.C["muted"])       # not checked in this run: gray
        self.app.overview_view.rows[0].on_globe_click()                    # what the globe's click binding calls
        self.assertEqual(self.app._globe_state(self.node), "checking")
        self.assertEqual(len(self.pending), 1)
        model = self.card()
        self.assertTrue(model.globe_spin)
        self.assertEqual(model.globe, gui.C["muted"])                       # while it runs: the color it had
        self.render(model)
        self.assertTrue(self.app.overview_view.spinning(self.node))
        # a second click while it runs does nothing
        self.assertFalse(self.app._globe_check_node(self.node))
        self.assertEqual(len(self.pending), 1)

    def test_success_turns_the_globe_green_and_it_stays_green(self):
        self.render(self.card())
        self.app._globe_check_node(self.node)
        probe = self.finish_check(True)
        probe.assert_called_once_with(1019)
        self.assertEqual(self.app._globe_state(self.node), "idle")
        model = self.card()
        self.assertFalse(model.globe_spin)
        self.assertEqual(model.globe, gui.C["green"])
        self.assertTrue(self.node.ip_view()["confirmed"])
        self.render(model)
        self.assertFalse(self.app.overview_view.spinning(self.node))
        self.assertEqual(self.globe_fill(self.node), gui.C["green"])
        self.wait_idle()
        self.assertEqual(self.card().globe, gui.C["green"])                # no "idle" after a success

    def test_failure_is_red_then_gray_not_the_old_green(self):
        self.node._ip_confirmed_at = T0                                    # an earlier IP check passed: green
        self.assertEqual(self.card().globe, gui.C["green"])
        self.render(self.card())
        self.app._globe_check_node(self.node)
        self.finish_check(False)
        self.assertEqual(self.app._globe_state(self.node), "fail")
        model = self.card()
        self.assertEqual(model.globe, gui.C["red"])
        self.assertFalse(model.globe_spin)
        self.app._flush_card_updates()
        self.assertEqual(self.globe_fill(self.node), gui.C["red"])
        self.wait_idle()
        self.assertEqual(self.card().globe, gui.C["muted"])
        self.app._flush_card_updates()
        self.assertEqual(self.globe_fill(self.node), gui.C["muted"])

    def test_a_stopped_node_fails_at_once_without_a_probe(self):
        self.node.running = False
        self.render(self.card())
        self.app._globe_check_node(self.node)
        probe = self.finish_check(True)
        probe.assert_not_called()
        self.assertEqual(self.app._globe_state(self.node), "fail")
        self.assertEqual(self.card().globe, gui.C["red"])
        self.wait_idle()
        self.assertEqual(self.card().globe, gui.C["muted"])

    def test_a_probe_exception_is_a_failure(self):
        self.app._globe_check_node(self.node)
        with mock.patch.object(gui, "globe_probe", side_effect=OSError("refused")):
            self.pending.pop(0)()
        self.app.update()
        self.assertEqual(self.app._globe_state(self.node), "fail")

    def test_the_globe_and_the_geo_line_have_their_own_clicks(self):
        ip_history.record(1019, True, "185.13.159.159", "Germany", "DE", now=T0)
        model = self.card()
        self.render(model)
        cv = self.app.overview_view.canvas
        tag = self.app.overview_view.card_slots[self.node][0][1]
        self.assertIn("<Button-1>", cv.tag_bind(f"{tag}globe"))
        self.assertIn("<Button-1>", cv.tag_bind(f"{tag}geo"))
        # the geo line copies the IP and starts no check
        with mock.patch.object(self.app, "clipboard_append") as clip, mock.patch.object(self.app, "clipboard_clear"):
            self.app.overview_view.rows[0].on_geo_click()
        clip.assert_called_once_with("185.13.159.159")
        self.assertEqual(self.app._globe_state(self.node), "idle")
        self.assertEqual(self.pending, [])
        # the globe starts the check and copies nothing
        with mock.patch.object(self.app, "clipboard_append") as clip, mock.patch.object(self.app, "clipboard_clear"):
            self.app.overview_view.rows[0].on_globe_click()
        clip.assert_not_called()
        self.assertEqual(self.app._globe_state(self.node), "checking")
        # the globe is an active part of the card: a press there never starts a drag
        x, y = cv.coords(cv.find_withtag(f"{tag}globe")[0])
        gw = self.app.overview_view._w(self.app.overview_view.f_small_b, globe_check.GLOBE)
        self.assertTrue(self.app.overview_view._on_active_part(x + gw / 2, y))

    def test_bound_globe_click_runs_the_check(self):
        """The real <Button-1> binding of the globe item (called through Tcl, no mouse) starts the check."""
        self.render(self.card())
        cv = self.app.overview_view.canvas
        tag = self.app.overview_view.card_slots[self.node][0][1]
        script = cv.tag_bind(f"{tag}globe", "<Button-1>")
        fire(cv, script)
        self.assertEqual(self.app._globe_state(self.node), "checking")

    def test_redraws_while_checking_keep_the_wheel_turning(self):
        view = self.app.overview_view
        self.render(self.card())
        self.app._globe_check_node(self.node)
        self.render(self.card())
        self.assertTrue(view.spinning(self.node))
        # the wheel turns
        sp1 = next(iter(view._spinners.values()))
        a0 = sp1.angle
        self.app.after(globe_check.FRAME_MS * 3, lambda: None)
        for _ in range(10):
            self.app.update()
            self.app.after(globe_check.FRAME_MS // 2)
        self.assertNotEqual(sp1.angle, a0)
        # a full redraw and a card update (status change) keep it, from the angle it had
        angle = sp1.angle
        self.render(self.card())
        self.assertTrue(view.spinning(self.node))
        sp2 = next(iter(view._spinners.values()))
        self.assertIn(sp2.angle, ((angle - globe_check.STEP_DEG) % 360, angle))
        self.node.healthy = False                                            # dot yellow: in-place or redraw
        view.update_card(self.card())
        self.assertTrue(view.spinning(self.node))
        self.node.name_changed = True
        self.node.cfg["name"] = "SystemProxy5 renamed"                      # layout change: the card is redrawn
        view.update_card(self.card())
        self.assertTrue(view.spinning(self.node))
        self.assertEqual(len(view._spinners), 1)                             # never two wheels on one card
        arcs = [i for i in view.canvas.find_all() if view.canvas.type(i) == "arc"]
        self.assertEqual(len(arcs), 1)
        # the check ends: the wheel goes away
        self.finish_check(True)
        self.app._flush_card_updates()
        self.assertFalse(view.spinning(self.node))
        self.assertEqual([i for i in view.canvas.find_all() if view.canvas.type(i) in ("arc", "oval")], [])

    def test_wheel_sits_around_the_globe(self):
        view = self.app.overview_view
        self.app._globe_check_node(self.node)
        self.render(self.card())
        cv = view.canvas
        tag = view.card_slots[self.node][0][1]
        gx0, gy0, gx1, gy1 = cv.bbox(cv.find_withtag(f"{tag}globe")[0])
        arc = [i for i in cv.find_all() if cv.type(i) == "arc"][0]
        ax0, ay0, ax1, ay1 = cv.coords(arc)
        self.assertAlmostEqual((ax0 + ax1) / 2, (gx0 + gx1) / 2, delta=3)
        self.assertAlmostEqual((ay0 + ay1) / 2, (gy0 + gy1) / 2, delta=3)
        self.assertIn(tag, cv.gettags(arc))                                  # goes with the card


class ModCardGlobeTest(_GlobeBase):
    def test_node_part_of_a_mod_card_checks_its_node(self):
        d = sp.empty()
        sp.create(d, pid=5, logical=1)
        sp.pin(d, 5, 1019, self.nodes())
        helpers.push_cards(self.app, d)
        self.app.refresh_overview()
        self.app.update_idletasks()
        model = self.app._mod_card_models_for(self.node)[0]
        self.assertIsNotNone(model.on_globe_click)
        self.assertFalse(model.globe_spin)
        model.on_globe_click()
        model = self.app._mod_card_models_for(self.node)[0]
        self.assertTrue(model.globe_spin)
        self.assertEqual(self.app._card_model(self.node, 0, None).globe_spin, True)   # one state per node
        self.finish_check(False)
        self.assertEqual(self.app._mod_card_models_for(self.node)[0].globe, gui.C["red"])
        self.wait_idle()
        self.assertEqual(self.app._mod_card_models_for(self.node)[0].globe, gui.C["muted"])

    def test_no_node_no_globe_click(self):
        part = self.app._node_card_part(None)
        self.assertIsNone(part["globe"])
        self.assertIsNone(part["on_globe_click"])
        self.assertFalse(part["globe_spin"])


class ProxyTabGlobeTest(_GlobeBase):
    def setUp(self):
        super().setUp()
        self.node.build_tab_ui(ttk.Notebook(self.app))
        self.globe = self.node.ip_globe_label

    def test_tab_globe_is_a_globe_canvas_with_the_check_on_click(self):
        self.assertIsInstance(self.globe, globe_check.GlobeCanvas)
        self.assertEqual(self.globe.cget("fg"), gui.C["muted"])
        self.assertIn("<Button-1>", self.globe.widget.bind())
        cmd = self.globe.widget.bind("<Button-1>")
        fire(self.globe.widget, cmd)                                        # the bound click
        self.assertEqual(self.app._globe_state(self.node), "checking")
        self.assertTrue(self.globe.spinner.running)
        self.finish_check(True)
        self.assertFalse(self.globe.spinner.running)
        self.assertEqual(self.globe.cget("fg"), gui.C["green"])

    def test_tab_globe_failure_red_then_gray(self):
        self.node._ip_confirmed_at = T0
        self.node.refresh_ip_labels()
        self.assertEqual(self.globe.cget("fg"), gui.C["green"])
        self.app._globe_check_node(self.node)
        self.assertTrue(self.globe.spinner.running)
        self.assertEqual(self.globe.cget("fg"), gui.C["green"])             # while it runs: the color it had
        self.finish_check(False)
        self.assertFalse(self.globe.spinner.running)
        self.assertEqual(self.globe.cget("fg"), gui.C["red"])
        self.wait_idle()
        self.assertEqual(self.globe.cget("fg"), gui.C["muted"])

    def test_tab_and_card_share_the_check(self):
        model = self.app._card_model(self.node, 0, None)
        model.on_globe_click()
        self.assertTrue(self.globe.spinner.running)
        self.assertFalse(self.app._globe_check_node(self.node))              # the tab click: already running
        self.finish_check(True)
        self.assertEqual(self.globe.cget("fg"), gui.C["green"])
        self.assertEqual(self.app._card_model(self.node, 0, None).globe, gui.C["green"])


class ProbeTest(unittest.TestCase):
    def test_probe_is_generate_204_through_the_local_socks(self):
        async def fake(socks_host, socks_port, host, port, path, timeout):
            calls.append((socks_host, socks_port, host, port, path, timeout))
            return "HTTP/1.1 204 No Content", b""
        calls = []
        with mock.patch("vless2socks.socks_client.http_get_via_socks5", fake):
            self.assertTrue(gui.globe_probe(1019))
        self.assertEqual(calls, [("127.0.0.1", 1019, "www.gstatic.com", 80, "/generate_204", 8.0)])

    def test_probe_fails_on_other_answers_and_errors(self):
        async def ok200(*a, **k):
            return "HTTP/1.1 200 OK", b""

        async def boom(*a, **k):
            raise ConnectionRefusedError

        for fake in (ok200, boom):
            with self.subTest(fake=fake.__name__), mock.patch("vless2socks.socks_client.http_get_via_socks5", fake):
                self.assertFalse(gui.globe_probe(1019, timeout=0.5))


if __name__ == "__main__":
    unittest.main()
