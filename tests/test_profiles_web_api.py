"""web_api.py of mod "profiles": WEB <json> of the control port for the main window's web section #/mods/profiles.
Store on a temp file, fake host (no port), fake settings (dict), fake launch / jobs: nothing real is touched."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import store as store_mod
import system_profiles as sp
import web_api

NODES = [{"sid": "Proxy-3", "port": 1015, "listen": "127.0.0.1:1015", "name": "SP1", "running": True, "healthy": True,
          "ip": "1.1.1.1", "country": "Finland", "system_proxy": True, "on_bridge": False, "ip_shown": "1.1.1.1",
          "ip_at": 5, "ip_confirmed": True, "order": 1, "proto": "vless"},
         {"sid": "Proxy-5", "port": 1017, "listen": "127.0.0.1:1017", "name": "SP2", "running": False,
          "healthy": False, "ip": "", "country": "", "system_proxy": True, "order": 2, "proto": "vless"},
         {"sid": "Proxy-6", "port": 1018, "listen": "127.0.0.1:1018", "name": "OVPN", "running": True,
          "healthy": True, "ip": "2.2.2.2", "country": "Germany", "system_proxy": True, "order": 3,
          "proto": "openvpn"},
         {"sid": "Proxy-4", "port": 1016, "listen": "127.0.0.1:1016", "name": "Plain", "running": True,
          "healthy": True, "ip": "", "country": "", "system_proxy": False}]


class FakeHost:
    def __init__(self):
        self.nodes = NODES
        self.calls = []

    def node_list(self):
        return self.nodes

    def node_check_ip(self, port, bridge=False):
        self.calls.append(("check", port, bridge))
        return {"ok": True}

    def node_set_on_bridge(self, sid, on):
        self.calls.append(("onbridge", sid, on))
        return {"ok": False, "error": "nope"} if sid == "bad" else {"ok": True}

    def refresh(self):
        self.calls.append(("refresh",))


class Res:
    ok = True
    lines = ["Ubuntu: Claude Desktop 1 → 2"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "system_profiles.json"
        self.host = FakeHost()
        self.running = []
        self.store = store_mod.Store(self.host, self.path, running=lambda pid: list(self.running),
                                     tails_run=lambda pid, clean=True: {"state": "clean", "tails": []},
                                     quick_scan=lambda pid: [], spawn=lambda fn, name="": None)
        self.settings = {}
        self.launched = []
        self.api = web_api.WebApi(
            self.store, self.host, get_setting=lambda k, d=None: self.settings.get(k, d),
            set_setting=self.settings.__setitem__, launch=lambda p, k: self.launched.append((p["id"], k)) or k,
            spawn=lambda fn: fn(), wsl_restart=lambda: (True, "WSL перезапущен 12:00"),
            wsl_update=lambda pids, log: (log("apt ..."), Res())[1], now=lambda: "14.11.2026 12:00")
        for patch in (mock.patch.object(sp, "installed", return_value=(False, False)),
                      mock.patch.object(sp, "installed_wslcli", return_value=False),
                      mock.patch.object(sp, "gui_launcher_settings", return_value={}),
                      mock.patch.object(sp, "rename_shortcuts", return_value=[]),
                      mock.patch.object(web_api.profile_tails, "read_log", return_value="log line"),
                      mock.patch.object(store_mod.profile_tails, "log_result")):
            patch.start()
            self.addCleanup(patch.stop)
        self.store.create()
        self.store.create()
        self.store.pin(1, 1015)

    def call(self, op, **args):
        return json.loads(self.api.handle(json.dumps({"op": op, "args": args})))


class TestState(Base):
    def test_rows_and_flags(self):
        d = self.call("state")
        self.assertTrue(d["ok"])
        self.assertTrue(d["live"])
        self.assertEqual([r["id"] for r in d["rows"]], [1, 2])
        r1, r2 = d["rows"]
        self.assertEqual((r1["port"], r1["node_sid"], r1["dot"], r1["ip"], r1["country"]), (1015, "Proxy-3", "up", "1.1.1.1", "Finland"))
        self.assertTrue(r1["installed"]["chrome"])
        self.assertEqual((r2["port"], r2["dot"], r2["installed"]["chrome"]), (None, "down", False))
        self.assertEqual(d["buttons"], ["wslcli", "cli", "gui"])
        self.assertFalse(d["sort_default"])
        self.assertTrue(d["desktop_shortcuts"])

    def test_host_down_unknown_dot(self):
        self.host.nodes = None
        d = self.call("state")
        self.assertFalse(d["live"])
        self.assertEqual(d["rows"][0]["dot"], "unknown")

    def test_bad_json_and_unknown_op(self):
        self.assertEqual(json.loads(self.api.handle("{nope"))["code"], "bad_args")
        self.assertEqual(self.call("nope")["code"], "unknown_op")
        self.assertEqual(self.call("__init__")["code"], "unknown_op")


class TestEdits(Base):
    def test_rename_logical_email_ip_agy(self):
        self.assertTrue(self.call("rename", id=2, name=" Мой ")["ok"])
        self.assertTrue(self.call("logical", id=2, value="1")["ok"])           # swapped with Profile-1
        self.assertEqual(self.call("logical", id=2, value="x")["code"], "bad_args")
        self.assertTrue(self.call("email", id=2, text="a@b.c")["ok"])
        self.assertEqual(self.call("manual_ip", id=2, text="999.1.1.1")["code"], "bad_args")
        self.assertTrue(self.call("manual_ip", id=2, text="8.8.8.8")["ok"])
        self.assertTrue(self.call("agy", id=2, on=True)["agy"])
        p = sp.get(sp.load(self.path), 2)
        self.assertEqual((p["name"], p["logical"], p["email_manual"], p["manual_ip"], p.get("agy")), ("Мой", 1, "a@b.c", "8.8.8.8", True))
        self.assertEqual(self.call("rename", id=9, name="x")["code"], "no_profile")

    def test_order_turns_sort_default_off_and_refreshes_host(self):
        self.settings["sort_default"] = True
        d = self.call("order", ids=[2, 1])
        self.assertFalse(d["sort_default"])
        self.assertFalse(self.settings["sort_default"])
        self.assertIn(("refresh",), self.host.calls)
        self.assertEqual([r["id"] for r in self.call("state")["rows"]], [2, 1])
        self.call("sort_default", on=True)
        self.assertEqual([r["id"] for r in self.call("state")["rows"]], [1, 2])

    def test_buttons_and_desktop(self):
        self.assertEqual(self.call("buttons", order=["gui", "x", "cli"])["buttons"], ["gui", "cli", "wslcli"])
        self.assertEqual(self.settings["profiles_console_buttons"], ["gui", "cli", "wslcli"])
        self.call("desktop_shortcuts", on=False)
        self.assertFalse(self.settings[sp.DESKTOP_SHORTCUTS_KEY])

    def test_create_pin_candidates(self):
        c = self.call("candidates")["nodes"]
        self.assertEqual([n["port"] for n in c], [1018, 1017])               # running first, 1015 taken, 1016 not SP
        self.assertTrue(self.call("pin", id=2, port=1017)["ok"])
        self.assertEqual(self.call("pin", id=2, port=1018)["code"], "already_pinned")
        d = self.call("create", port=1018)
        self.assertEqual(d["profile"]["port"], 1018)

    def test_unpin_check_and_running(self):
        d = self.call("unpin_check", id=1)
        self.assertEqual((d["running"], d["port"]), ([], 1015))
        self.running = ["claude.exe"]
        self.assertEqual(self.call("unpin_check", id=1)["running"], ["claude.exe"])
        r = self.call("unpin", id=1)
        self.assertEqual(r["code"], "running")
        self.assertIn("claude.exe", r["error"])
        self.running = []
        self.assertEqual(self.call("unpin", id=1)["old_port"], 1015)
        self.assertEqual(self.call("unpin_check", id=1)["code"], "not_pinned")


class TestNodesLaunchPrompts(Base):
    def test_check_ip_on_bridge(self):
        self.call("check_ip", id=1, bridge=True)
        self.assertIn(("check", 1015, True), self.host.calls)
        self.assertEqual(self.call("check_ip", id=2)["code"], "not_pinned")
        self.assertTrue(self.call("on_bridge", sid="Proxy-3", on=True)["ok"])
        self.assertEqual(self.call("on_bridge", sid="bad", on=True)["code"], "refused")

    def test_launch(self):
        self.assertTrue(self.call("launch", id=1, kind="cli")["ok"])
        self.assertTrue(self.call("launch", id=1, kind="chrome")["ok"])
        self.assertEqual(self.call("launch", id=2, kind="chrome")["code"], "not_pinned")
        self.assertEqual(self.call("launch", id=1, kind="agy")["code"], "bad_args")
        self.assertEqual(self.call("launch", id=1, kind="rm")["code"], "bad_args")
        self.assertEqual(self.launched, [(1, "cli"), (1, "chrome")])

    def test_repin_delete_tails_service_names(self):
        d = self.call("repin", id=1)
        self.assertIn(sp.TARGET_PLACEHOLDER, d["prompt"])
        self.assertTrue(d["install_prompt"])
        d = self.call("repin", id=1, port=1017)
        self.assertNotIn(sp.TARGET_PLACEHOLDER, d["prompt"])
        self.assertIn("Proxy-5", d["target"])
        self.assertEqual(self.call("repin", id=2)["install_prompt"], "")
        d = self.call("delete_prompt", ids=[1, 2])
        self.assertIn("Profile-2", d["prompt"])
        self.assertIn("2 профиля", d["head"])
        self.assertEqual(self.call("delete_prompt", ids=[])["code"], "bad_args")
        t = self.call("tails")
        self.assertEqual((t["lines"], t["log"]), ([], "log line"))
        lines = self.call("service_names", id=1)["lines"]
        self.assertEqual(lines[0]["value"], "Profile-1")
        self.assertIn("Proxy-3", lines[2]["value"])

    def test_install_prompt_builder(self):
        # Pinned profile with a custom subset of components
        d = self.call("install_prompt", id=1, components=["chrome", "claude_win", "agy"], now="09.12.2026 10:36")
        self.assertTrue(d["ok"])
        self.assertTrue(d["ready"])
        self.assertTrue(d["pinned"])
        self.assertEqual(d["port"], 1015)
        self.assertEqual(d["components"], ["claude_win", "agy", "chrome"])
        self.assertEqual(d["labels"], ["Claude-Win", "agy", "Chrome"])
        self.assertIn("add_vendor_c_cli_instance.py", d["prompt"])
        self.assertIn("agy_launch.py", d["prompt"])
        self.assertIn("chrome_launch.py", d["prompt"])
        self.assertIn("--ensure 1015", d["prompt"])
        self.assertNotIn("add_vendor_c_gui_instance.py", d["prompt"])
        self.assertNotIn("add_vendor_c_wslcli_instance.py", d["prompt"])

        # Unpinned profile without target proxy -> placeholder & ready=False
        u = self.call("install_prompt", id=2, components=["claude_gui_wsl", "claude_cli_wsl"])
        self.assertTrue(u["ok"])
        self.assertFalse(u["ready"])
        self.assertFalse(u["pinned"])
        self.assertIn(sp.TARGET_PLACEHOLDER, u["prompt"])
        self.assertIn("add_vendor_c_gui_instance.py", u["prompt"])
        self.assertIn("add_vendor_c_wslcli_instance.py", u["prompt"])
        self.assertNotIn("add_vendor_c_cli_instance.py", u["prompt"])

        # Unpinned profile with target port -> ready=True & target proxy included
        u2 = self.call("install_prompt", id=2, components=["agy"], port=1018)
        self.assertTrue(u2["ok"])
        self.assertTrue(u2["ready"])
        self.assertEqual(u2["port"], 1018)
        self.assertIn("Proxy-6", u2["target"])
        self.assertIn("Proxy-6", u2["prompt"])
        self.assertIn("1018", u2["prompt"])
        self.assertNotIn("leak_check.py", u2["prompt"])

        # Validation errors
        self.assertEqual(self.call("install_prompt", id=1, components=[])["code"], "bad_args")
        self.assertEqual(self.call("install_prompt", id=1, components=["unknown"])["code"], "bad_args")
        self.assertEqual(self.call("install_prompt", id=2, components=["agy"], port=9999)["code"], "not_found")

    def test_jobs(self):
        self.assertFalse(self.call("wsl_gui_confirm", ids=[])["ok_to_run"])
        self.assertEqual(self.call("wsl_gui_update", ids=[1])["code"], "bad_args")      # no GUI installed
        with mock.patch.object(sp, "installed", return_value=(False, True)):
            self.assertTrue(self.call("wsl_gui_confirm", ids=[1])["ok_to_run"])
            job = self.call("wsl_gui_update", ids=[1])["job"]
        d = self.call("job", id=job["id"])["job"]
        self.assertEqual((d["done"], d["ok"], d["lines"]), (True, True, ["apt ..."]))
        job = self.call("wsl_restart")["job"]
        self.assertEqual(self.call("job", id=job["id"])["job"]["result"], ["WSL перезапущен 12:00"])
        self.assertEqual(self.call("job", id="x")["code"], "not_found")


class TestHook(unittest.TestCase):
    def test_console_hook_caches_one_api(self):
        class Console:
            store = object()
            host = FakeHost()
        c = Console()
        with mock.patch.object(web_api, "WebApi") as cls:
            cls.return_value.handle.return_value = '{"ok":true}'
            self.assertEqual(web_api.handle(c, "{}"), '{"ok":true}')
            web_api.handle(c, "{}")
        self.assertEqual(cls.call_count, 1)


if __name__ == "__main__":
    unittest.main()
