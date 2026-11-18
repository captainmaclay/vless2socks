"""app_window --route (webui_proto/backend/app_window.py, 15.11.2026 "the new UI opens by default"): the argument,
the route normalization, the start page and the choice "hand the route to the open window" / "start a new one".
No window, no server, no network: open_window / pick_port / the mutex / HTTP are mocked."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

BACKEND = Path(__file__).resolve().parents[1] / "webui_proto" / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import app_window as aw  # noqa: E402


class RouteArgsTest(unittest.TestCase):
    def test_parse_route(self):
        d = aw.parse(["--app", "main", "--route", "mods/profiles"])
        self.assertEqual((d["app"], d["route"]), ("main", "mods/profiles"))
        self.assertEqual(aw.parse([])["route"], "")
        self.assertEqual(aw.parse(["--app", "main"])["route"], "")

    def test_normalize(self):
        n = aw.normalize_route
        self.assertEqual(n("mods/profiles"), "mods/profiles")
        self.assertEqual(n("#/mods/apps/discord/"), "mods/apps/discord")
        self.assertEqual(n("/main#/mods/chains/chain-8"), "mods/chains/chain-8")
        self.assertEqual(n("overview"), "overview")
        self.assertEqual(n("mods/apps/my%20app"), "mods/apps/my app")
        self.assertEqual(n(""), "")
        self.assertEqual(n(None), "")
        self.assertEqual(n("nosuchtab/x"), "")
        self.assertEqual(n("///"), "")

    def test_start_path(self):
        self.assertEqual(aw.start_path("main"), "/main#/overview")
        self.assertEqual(aw.start_path("main", ""), "/main#/overview")
        self.assertEqual(aw.start_path("main", "mods/profiles"), "/main#/mods/profiles")
        self.assertEqual(aw.start_path("main", "mods/chains/chain-8"), "/main#/mods/chains/chain-8")
        self.assertEqual(aw.start_path("main", "mods/apps/my app"), "/main#/mods/apps/my%20app")
        self.assertEqual(aw.start_path("main", "mods/apps/Дискорд"), "/main#/mods/apps/%D0%94%D0%B8%D1%81%D0%BA%D0%BE%D1%80%D0%B4")
        self.assertEqual(aw.start_path("main", "bad/route"), "/main#/overview")
        self.assertEqual(aw.start_path("chains", "mods/profiles"), "/?view=chains&popout=1")       # --route is for --app main only

    def test_second_start_action(self):
        self.assertEqual(aw.second_start_action("main", "mods/profiles", False), "navigate")
        self.assertEqual(aw.second_start_action("main", "", False), "focus")
        self.assertEqual(aw.second_start_action("main", "bad", False), "focus")
        self.assertEqual(aw.second_start_action("chains", "mods/profiles", False), "focus")
        self.assertEqual(aw.second_start_action("main", "mods/profiles", True), "serve")


class ForwardRouteTest(unittest.TestCase):
    def test_delivered_first_time(self):
        calls = []
        post = lambda url, body: calls.append((url, body)) or {"ok": True, "shells": 2}
        self.assertEqual(aw.forward_route(8765, "#/mods/profiles", post=post, sleep=lambda s: None), 2)
        self.assertEqual(calls, [("http://127.0.0.1:8765/api/main/navigate", {"route": "mods/profiles"})])

    def test_retries_while_the_window_loads(self):
        replies = iter([{"shells": 0}, {"shells": 0}, {"shells": 1}])
        t = [0.0]
        n = aw.forward_route(8765, "overview", wait=5, post=lambda u, b: next(replies),
                             sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual(n, 1)

    def test_gives_up_after_wait(self):
        t = [0.0]
        n = aw.forward_route(8765, "overview", wait=1, post=lambda u, b: {"shells": 0},
                             sleep=lambda s: t.__setitem__(0, t[0] + s), clock=lambda: t[0])
        self.assertEqual(n, 0)

    def test_server_not_answering(self):
        self.assertEqual(aw.forward_route(8765, "overview", post=lambda u, b: None, sleep=lambda s: None), -1)


class RunPathTest(unittest.TestCase):
    """run(): which path a start takes (everything that would open a window / a server is mocked)."""

    def setUp(self):
        self.start0 = aw.START_PATH
        self.p = [mock.patch.object(aw, "_ensure_streams"), mock.patch.object(aw, "_logger")]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in reversed(self.p):
            p.stop()
        aw.set_app("chains")
        aw.START_PATH = self.start0

    def test_open_window_gets_the_route(self):
        with mock.patch.object(aw, "_single_window", return_value=False), \
                mock.patch.object(aw, "_navigate_existing", return_value=True) as nav, \
                mock.patch.object(aw, "_focus_existing", return_value=True) as focus, \
                mock.patch.object(aw, "pick_port") as pick, mock.patch.object(aw, "open_window") as ow:
            rc = aw.run(app="main", route="mods/apps/discord")
        self.assertEqual(rc, 0)
        nav.assert_called_once_with(aw.PORT, "mods/apps/discord")
        focus.assert_called_once()
        pick.assert_not_called()
        ow.assert_not_called()

    def test_route_not_delivered_falls_back_to_focus(self):
        with mock.patch.object(aw, "_single_window", return_value=False), \
                mock.patch.object(aw, "_navigate_existing", return_value=False), \
                mock.patch.object(aw, "_focus_existing", return_value=True) as focus, \
                mock.patch.object(aw, "open_window") as ow:
            self.assertEqual(aw.run(app="main", route="overview"), 0)
        focus.assert_called_once()
        ow.assert_not_called()

    def test_no_route_second_start_only_focuses(self):
        with mock.patch.object(aw, "_single_window", return_value=False), \
                mock.patch.object(aw, "_navigate_existing") as nav, \
                mock.patch.object(aw, "_focus_existing", return_value=True), \
                mock.patch.object(aw, "open_window") as ow:
            self.assertEqual(aw.run(app="main"), 0)
        nav.assert_not_called()
        ow.assert_not_called()

    def test_first_start_opens_on_the_route(self):
        seen = {}
        with mock.patch.object(aw, "_single_window", return_value=True), \
                mock.patch.object(aw, "_navigate_existing") as nav, \
                mock.patch.object(aw, "pick_port", return_value=(8765, True)), \
                mock.patch.object(aw, "open_window", side_effect=lambda port: seen.update(
                    port=port, path=aw.START_PATH, title=aw.TITLE)):
            self.assertEqual(aw.run(app="main", route="mods/chains/chain-8"), 0)
        nav.assert_not_called()
        self.assertEqual(seen, {"port": 8765, "path": "/main#/mods/chains/chain-8", "title": "vless2socks"})

    def test_first_start_bad_route_opens_default(self):
        seen = {}
        with mock.patch.object(aw, "_single_window", return_value=True), \
                mock.patch.object(aw, "pick_port", return_value=(8765, True)), \
                mock.patch.object(aw, "open_window", side_effect=lambda port: seen.update(path=aw.START_PATH)), \
                mock.patch("sys.stderr"):
            aw.run(app="main", route="nosuch")
        self.assertEqual(seen["path"], "/main#/overview")

    def test_navigate_existing_uses_found_server(self):
        with mock.patch.object(aw, "find_server", return_value=8766), \
                mock.patch.object(aw, "forward_route", return_value=1) as fw:
            self.assertTrue(aw._navigate_existing(8765, "overview"))
        fw.assert_called_once_with(8766, "overview")
        with mock.patch.object(aw, "find_server", return_value=None), \
                mock.patch.object(aw, "forward_route") as fw:
            self.assertFalse(aw._navigate_existing(8765, "overview"))
        fw.assert_not_called()
        with mock.patch.object(aw, "find_server", return_value=8765), \
                mock.patch.object(aw, "forward_route", return_value=0):
            self.assertFalse(aw._navigate_existing(8765, "overview"))



class ProfilesAppTests(unittest.TestCase):
    """15.11.2026: --app profiles - the Пульт профилей alone in a compact window on "/profiles"."""

    def setUp(self):
        self.saved = (aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE)

    def tearDown(self):
        aw.TITLE, aw.START_PATH, aw.MUTEX_NAME, aw.SIZE = self.saved

    def test_apps_entry(self):
        self.assertEqual(aw.APPS["profiles"], ("Пульт профилей - vless2socks", "/profiles"))
        self.assertEqual(aw.parse(["--app", "profiles"])["app"], "profiles")

    def test_sizes(self):
        w, h, mw, mh = aw.window_size("profiles")
        self.assertEqual((w, h), (600, 940))
        self.assertLessEqual((mw, mh), (w, h))
        self.assertEqual(aw.window_size("main")[:2], (1300, 820))
        self.assertEqual(aw.window_size("chains")[:2], (1300, 820))

    def test_set_app_is_per_app(self):
        aw.set_app("profiles")
        self.assertEqual((aw.TITLE, aw.START_PATH), aw.APPS["profiles"])
        self.assertEqual(aw.MUTEX_NAME, "Local\\vless2socks-webui-profiles")
        self.assertEqual(aw.SIZE[:2], (600, 940))
        aw.set_app("main")
        self.assertEqual(aw.MUTEX_NAME, "Local\\vless2socks-webui-main")
        self.assertEqual(aw.SIZE[:2], (1300, 820))

    def test_start_path_and_second_start(self):
        self.assertEqual(aw.start_path("profiles", "mods/apps"), "/profiles")     # no route for profiles
        self.assertEqual(aw.second_start_action("profiles", "mods/profiles", False), "focus")

    def test_server_app_serves_main_ui(self):
        """The window of --app profiles attaches to / starts the same server.app (any --app): server.py includes
        main_ui.router (/api/main/*) and its SPA fallback serves /profiles (index.html for any non-API path)."""
        import inspect
        run_src = inspect.getsource(aw.run)
        self.assertIn("server.app", run_src)
        self.assertNotIn('app == "main"', run_src.split("import server", 1)[1])
        srv = (BACKEND / "server.py").read_text(encoding="utf-8")
        self.assertIn("app.include_router(main_ui.router)", srv)
        self.assertIn('@app.get("/{path:path}"', srv)

if __name__ == "__main__":
    unittest.main()


class ChainsPopoutTests(unittest.TestCase):
    """16.11.2026 "поп-аут в отдельном окне цепочек": --app chains - the Цепочки view alone, own title, the size /
    position remembered (GEOMETRY_APPS)."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "runtime" / "webui_windows.json"
        self.env = mock.patch.dict(os.environ, {aw.INSTANCE_ENV: "", aw.OFFSCREEN_ENV: ""})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_apps_entry(self):
        self.assertEqual(aw.APPS["chains"], ("vless2socks — Цепочки", "/?view=chains&popout=1"))
        self.assertIn("chains", aw.GEOMETRY_APPS)

    def test_geometry_roundtrip(self):
        g = {"x": 100, "y": 50, "width": 900, "height": 700}
        self.assertTrue(aw.save_geometry("chains", g, self.path))
        self.assertEqual(aw.load_geometry("chains", self.path, visible=lambda _g: True), g)
        self.assertIsNone(aw.load_geometry("chains", self.path, visible=lambda _g: False))   # monitor gone

    def test_geometry_only_for_listed_apps_and_sane(self):
        self.assertFalse(aw.save_geometry("main", {"x": 0, "y": 0, "width": 900, "height": 700}, self.path))
        self.assertFalse(aw.save_geometry("chains", {"x": 0, "y": 0, "width": 10, "height": 700}, self.path))
        self.assertFalse(aw.save_geometry("chains", {"x": -32000, "y": -32000, "width": 900, "height": 700}, self.path))
        self.assertFalse(aw.save_geometry("chains", None, self.path))
        self.assertIsNone(aw.load_geometry("chains", self.path, visible=lambda _g: True))      # nothing saved

    def test_no_geometry_for_test_windows(self):
        with mock.patch.dict(os.environ, {aw.INSTANCE_ENV: "t1"}):
            self.assertFalse(aw.save_geometry("chains", {"x": 0, "y": 0, "width": 900, "height": 700}, self.path))
