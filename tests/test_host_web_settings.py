"""host_web shell / Options / Localization / tray ops (host_web/app.py, host_web/settings.py) over a fake app.

The fake borrows the real gui.VlessApp handlers where they are safe (launch at startup with autostart.apply mocked,
start in tray, pin on top, geo block with the mod REFRESH mocked); everything that would touch the registry, WSL,
the Telegram dispatcher, the window or the process is a recorder. settings.json is the tests' temp one
(tests/__init__.py). Tk: one withdrawn root for the variables and entries of the Options tab."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import autostart
import gui
import host_web
import i18n
import settings_manager
from host_web import WebError, call, handle
from host_web import app as shell
from host_web import settings as hs


class FakeInst:
    def __init__(self, sid, running=False, healthy=False, groups=()):
        self.cfg = {"sid": sid, "groups": list(groups)}
        self.running, self.healthy, self.is_transitioning = running, healthy, False


class FakeWatchdog:
    def __init__(self):
        self.enabled = False

    def set_enabled(self, on):
        self.enabled = bool(on)

    def get_state(self):
        return {"enabled": self.enabled, "status": "ok", "detail": "", "failures": 0, "recovering": False}


class FakeDisp:
    def __init__(self, port=9910):
        self.listen_port = port
        self._running = False


class FakeApp:
    # the real Tk handlers (safe with the mocks of setUp)
    _set_launch_at_startup = gui.VlessApp._set_launch_at_startup
    _set_start_minimized_tray = gui.VlessApp._set_start_minimized_tray
    _on_pin_top_toggled = gui.VlessApp._on_pin_top_toggled
    _on_chains_geo_block_toggled = gui.VlessApp._on_chains_geo_block_toggled
    _chains_geo_block_on = gui.VlessApp._chains_geo_block_on
    _on_restart_flags_changed = gui.VlessApp._on_restart_flags_changed

    def __init__(self, root=None):
        self.root = root
        self.calls: list = []
        self.logs: list = []
        self.instances = [FakeInst("Proxy-1", True, True), FakeInst("Proxy-2", True, False), FakeInst("Proxy-3")]
        self._tray_icon = object()
        self._hidden = False
        self._restart_services_busy = False
        self.wsl_watchdog = FakeWatchdog()
        self._mods = []

    # recorders
    def _log(self, msg):
        self.logs.append(msg)

    def _tray_refresh_menu(self):
        self.calls.append("tray_refresh")

    def refresh_overview(self):
        self.calls.append("refresh_overview")

    def _onbridge_refresh_mod(self, removed=()):
        self.calls.append("chains_refresh")

    def _apply_aspect_lock(self, on):
        self.calls.append(("aspect", on))

    def apply_telegram_port(self, raw):
        self.calls.append(("tg_port", int(raw)))
        settings_manager.set_telegram_proxy_port(int(raw))
        return True

    def _apply_language(self, lang=None):
        self.calls.append(("lang", lang))
        i18n.save_language_preference(lang)

    def execute_restart_services(self, only=None):
        self.calls.append(("restart", only))

    def manual_refresh_ui(self):
        self.calls.append("refresh")

    def _do_show(self):
        self.calls.append("show")
        self._hidden = False

    def _hide_to_tray(self):
        self.calls.append("hide")

    def _exit(self):
        self.calls.append("exit")

    def after(self, ms, fn=None, *a):
        self.calls.append(("after", ms))
        if fn is not None:
            fn(*a)

    def set_current_workspace(self, ws_id):
        import proxy_watcher
        proxy_watcher.set_scope(ws_id)
        self.calls.append(("ws", ws_id))

    def _scope_instances(self):
        import proxy_watcher
        import workspaces
        ws = proxy_watcher.scope_ws()
        return workspaces.members(ws, self.instances) if ws is not None else list(self.instances)

    def _onbridge_migrate(self, dry_run=False):
        plan = [{"sid": "Proxy-3", "name": "n3", "port": 1083, "proto": "vless", "pref": "", "pref_port": None,
                 "strict": False, "action": "chain", "why": "", "note": ""}]
        if dry_run:
            return {"ok": True, "dry_run": True, "plan": plan, "backup": "", "chain": 1, "skip": 0}
        self.calls.append("migrate")
        return {"ok": True, "dry_run": False, "plan": plan, "backup": "b", "done": 1, "skip": 0, "errors": 0}

    def open_mod(self, mid):
        self.calls.append(("open_mod", mid))


class HostWebSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hw_settings_"))
        settings_manager.save_settings({})
        self.reg = mock.patch.object(autostart, "apply", side_effect=lambda on: self.reg_calls.append(on) or True)
        self.reg_calls: list = []
        self.patches = [
            self.reg,
            mock.patch.object(autostart, "is_supported", return_value=True),
            mock.patch.object(host_web, "token_path", return_value=self.tmp / "web_token"),
            mock.patch.object(hs, "tg_dispatcher", return_value=FakeDisp()),
            mock.patch.object(hs, "port_free", side_effect=lambda app, p: p != 9050),
        ]
        for p in self.patches:
            p.start()
        self.lang0 = i18n.get_current_language()
        self.app = FakeApp()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        i18n._CURRENT_LANGUAGE = self.lang0

    # ── settings.* ──
    def test_get_shape_and_no_secrets(self):
        d = call(self.app, "settings.get")
        self.assertEqual(d["values"]["proxy_start_port"], 1080)
        self.assertEqual(d["values"]["telegram_proxy_port"], 9910)
        self.assertFalse(d["values"]["start_minimized_tray"])   # DEFAULT_SETTINGS False wins over get_setting(..., True)
        self.assertEqual(d["meta"]["start_port"], {"min": 1024, "max": 55535, "default": 1080})
        self.assertEqual(d["parsed"]["reconnect_intervals"], [10, 15, 30, 60, 120, 180, 30])
        self.assertEqual(d["meta"]["applied"]["start_minimized_tray"], "restart")
        self.assertNotIn("backup_password", json.dumps(d))

    def test_validation_is_atomic(self):
        for bad in (1023, "abc", 55536, True):
            with self.assertRaises(WebError) as e:
                call(self.app, "settings.apply", {"values": {"force_port_takeover": False, "proxy_start_port": bad}})
            self.assertEqual(e.exception.code, "bad_args")
            self.assertIn("1024–55535", e.exception.text)
        self.assertTrue(settings_manager.get_setting("force_port_takeover", True))   # nothing applied
        with self.assertRaises(WebError):
            call(self.app, "settings.apply", {"values": {"nope": 1}})
        with self.assertRaises(WebError):
            call(self.app, "settings.apply", {"values": {"sp_pin_top": "yes"}})

    def test_apply_settings_headless(self):
        d = call(self.app, "settings.apply", {"values": {
            "proxy_start_port": "2000", "force_port_takeover": False, "reconnect_intervals": "5, x, 7",
            "auto_rotation_vless_count": 250, "auto_rotation_awg_count": "3", "sp_pin_top": False}})
        self.assertEqual(d["applied"]["proxy_start_port"], "now")
        self.assertEqual(d["applied"]["sp_pin_top"], "host")
        self.assertEqual(d["values"]["proxy_start_port"], 2000)
        self.assertFalse(d["values"]["force_port_takeover"])
        self.assertEqual(d["parsed"]["reconnect_intervals"], [5, 7])
        self.assertEqual(d["values"]["auto_rotation_vless_count"], 200)
        self.assertEqual(d["values"]["auto_rotation_awg_count"], 3)
        self.assertFalse(settings_manager.get_setting("sp_pin_top", True))
        self.assertIn("refresh_overview", self.app.calls)
        with self.assertRaises(WebError):
            call(self.app, "settings.apply", {"values": {"reconnect_intervals": "x, 0"}})

    def test_geo_block_off_needs_confirm(self):
        with self.assertRaises(WebError) as e:
            call(self.app, "settings.apply", {"values": {"sp_chain_geo_block": False}})
        self.assertEqual(e.exception.code, "confirm")
        self.assertTrue(settings_manager.get_setting("sp_chain_geo_block", True))
        d = call(self.app, "settings.apply", {"values": {"sp_chain_geo_block": False}, "confirm_geo_off": True})
        self.assertFalse(d["values"]["sp_chain_geo_block"])
        self.assertIn("chains_refresh", self.app.calls)
        call(self.app, "settings.apply", {"values": {"sp_chain_geo_block": True}})     # on: no confirm
        self.assertTrue(settings_manager.get_setting("sp_chain_geo_block", True))

    def test_geo_block_without_tab(self):
        call(self.app, "settings.apply", {"values": {"sp_chain_geo_block": False}, "confirm_geo_off": True})
        self.assertIs(settings_manager.get_setting("sp_chain_geo_block", True), False)
        call(self.app, "settings.apply", {"values": {"sp_chain_geo_block": False}, "confirm_geo_off": True})
        self.assertIs(settings_manager.get_setting("sp_chain_geo_block", True), False)   # not toggled back

    def test_launch_at_startup_registry_mocked(self):
        d = call(self.app, "settings.apply", {"values": {"launch_at_startup": True}})
        self.assertEqual(self.reg_calls, [True])                       # autostart.apply (mocked), no real HKCU
        self.assertTrue(settings_manager.get_setting("launch_at_startup", False))
        self.assertIn("tray_refresh", self.app.calls)
        self.assertEqual(d["applied"]["launch_at_startup"], "host")
        with mock.patch.object(autostart, "is_supported", return_value=False):
            with self.assertRaises(WebError):
                call(self.app, "settings.apply", {"values": {"launch_at_startup": False}})

    def test_start_minimized_tray(self):
        d = call(self.app, "settings.apply", {"values": {"start_minimized_tray": False}})
        self.assertEqual(d["applied"], {"start_minimized_tray": "restart"})
        self.assertFalse(settings_manager.get_setting("start_minimized_tray", True))

    def test_tg_port(self):
        with self.assertRaises(WebError) as e:
            call(self.app, "settings.apply", {"values": {"telegram_proxy_port": 80}})
        self.assertIn("1024–65535", e.exception.text)
        with self.assertRaises(WebError) as e:
            call(self.app, "settings.apply", {"values": {"telegram_proxy_port": 9050}})
        self.assertIn("занят", e.exception.text)
        d = call(self.app, "settings.apply", {"values": {"telegram_proxy_port": 9911}})
        self.assertEqual(d["tg_port"], {"state": "applying", "port": 9911})
        self.assertIn(("tg_port", 9911), self.app.calls)
        d = call(self.app, "settings.reset", {"key": "telegram_proxy_port"})
        self.assertEqual(d["values"]["telegram_proxy_port"], 9910)
        self.assertEqual(call(self.app, "settings.tg_link")["url"], "tg://socks?server=127.0.0.1&port=9910")
        d = call(self.app, "settings.reset", {"key": "reconnect_intervals"})
        self.assertEqual(d["values"]["reconnect_intervals"], settings_manager.DEFAULT_RECONNECT_INTERVALS)
        with self.assertRaises(WebError):
            call(self.app, "settings.reset", {"key": "language"})

    def test_restart_flags_and_watchdog(self):
        self.assertFalse(settings_manager.get_setting("restart_wsl", False))
        self.assertFalse(settings_manager.get_setting("wsl_watchdog_enabled", False))
        d = call(self.app, "settings.apply", {"values": {"restart_wsl": True, "wsl_watchdog_enabled": True}})
        self.assertTrue(settings_manager.get_setting("restart_wsl", False))
        self.assertTrue(settings_manager.get_setting("restart_work_proxy", False))
        self.assertTrue(self.app.wsl_watchdog.enabled)
        self.assertTrue(d["values"]["restart_wsl"])
        d = call(self.app, "settings.apply", {"values": {"restart_wsl": False, "wsl_watchdog_enabled": False}})
        self.assertFalse(settings_manager.get_setting("restart_wsl", True))
        self.assertFalse(self.app.wsl_watchdog.enabled)
        self.assertFalse(d["values"]["restart_wsl"])

    def test_onbridge(self):
        p = call(self.app, "settings.onbridge_plan")
        self.assertEqual((p["chain"], p["skip"]), (1, 0))
        self.assertNotIn("migrate", self.app.calls)
        with self.assertRaises(WebError):
            call(self.app, "settings.onbridge_migrate", {})
        d = call(self.app, "settings.onbridge_migrate", {"confirm": True})
        self.assertEqual(d["done"], 1)
        self.assertIn("migrate", self.app.calls)

    # ── localization.* ──
    def test_localization(self):
        i18n._CURRENT_LANGUAGE = "en"
        d = call(self.app, "localization.get")
        self.assertEqual([x["code"] for x in d["languages"]], ["en", "ru"])
        with self.assertRaises(WebError):
            call(self.app, "localization.set", {"lang": "de"})
        d = call(self.app, "localization.set", {"lang": "ru"})
        self.assertEqual(d["lang"], "ru")
        self.assertIn(("lang", "ru"), self.app.calls)
        self.app.calls.clear()
        call(self.app, "localization.set", {"lang": "ru"})                # same language: no rebuild
        self.assertNotIn(("lang", "ru"), self.app.calls)

    # ── tray.* ──
    def test_tray(self):
        d = call(self.app, "tray.get")
        ids = [i["id"] for i in d["items"]]
        self.assertEqual(ids[0], "show")
        self.assertIn("exit", ids)
        mods = next(i for i in d["items"] if i["id"] == "mods")
        self.assertFalse(mods["visible"])                                  # no mods - hidden
        self.assertEqual(d["icon"], "green")
        d = call(self.app, "tray.set", {"values": {"restart_telegram_proxy": False, "launch_at_startup": True}})
        rs = next(i for i in d["items"] if i["id"] == "rs")
        self.assertFalse(next(c for c in rs["children"] if c["id"] == "rs_telegram")["checked"])
        self.assertEqual(self.reg_calls, [True])
        with self.assertRaises(WebError):
            call(self.app, "tray.set", {"values": {"proxy_start_port": 2000}})
        call(self.app, "tray.action", {"id": "restart_telegram"})
        self.assertIn(("restart", "telegram"), self.app.calls)
        with self.assertRaises(WebError):
            call(self.app, "tray.action", {"id": "exit"})
        with self.assertRaises(WebError):
            call(self.app, "tray.action", {"id": "mod:nope"})

    # ── app.* ──
    def test_state(self):
        d = call(self.app, "app.state")
        self.assertEqual(d["counts"]["total"], 3)
        self.assertEqual(d["counts"]["running"], 2)
        self.assertEqual(d["counts"]["healthy"], 1)
        self.assertIsNone(d["workspace"])
        self.assertEqual(d["services"], {"busy": False, "flags": {"wsl": False, "work": True, "system": True,
                                                                   "telegram": True}})
        self.assertEqual(d["watchdog"]["text"], "off")
        self.assertTrue(d["tray"]["supported"])
        self.assertFalse(d["update"]["available"])

    def test_services(self):
        d = call(self.app, "app.services_restart", {})
        self.assertEqual(d["which"], ["work", "system", "telegram"])
        self.assertIn(("restart", None), self.app.calls)
        call(self.app, "app.services_flags", {"flags": {"wsl": False, "work": False, "system": False,
                                                         "telegram": False}})
        with self.assertRaises(WebError) as e:
            call(self.app, "app.services_restart", {})
        self.assertEqual(e.exception.code, "nothing")
        self.assertEqual(call(self.app, "app.services_restart", {"only": "wsl"})["which"], ["wsl"])
        with self.assertRaises(WebError):
            call(self.app, "app.services_restart", {"only": "nope"})
        self.app._restart_services_busy = True
        with self.assertRaises(WebError) as e:
            call(self.app, "app.services_restart", {"only": "wsl"})
        self.assertEqual(e.exception.code, "busy")
        self.assertEqual(settings_manager.get_restart_services_flags()["wsl"], False)

    def test_exit_requires_token_and_confirm(self):
        self.assertNotIn("app.show", host_web.ops())
        self.assertNotIn("app.hide", host_web.ops())
        reply = json.loads(handle(self.app, json.dumps({"op": "app.exit", "args": {"confirm": True}})))
        self.assertEqual(reply["code"], "token")
        self.assertNotIn("exit", self.app.calls)
        tok = host_web.token()
        reply = json.loads(handle(self.app, json.dumps({"op": "app.exit", "args": {}, "token": tok})))
        self.assertFalse(reply["ok"])
        reply = json.loads(handle(self.app, json.dumps({"op": "app.exit", "args": {"confirm": True}, "token": tok})))
        self.assertTrue(reply["ok"])
        self.assertIn("exit", self.app.calls)

    def test_log_ring(self):
        d = call(self.app, "app.log_tail", {})
        self.assertEqual(d, {"lines": [], "next": 0, "ok": True})
        self.app._log("one")
        self.app._log("two")
        d = call(self.app, "app.log_tail", {"after": 0})
        self.assertEqual([x["text"] for x in d["lines"]], ["one", "two"])
        self.assertEqual(self.app.logs, ["one", "two"])                    # the original logger still runs
        d2 = call(self.app, "app.log_tail", {"after": d["lines"][0]["seq"]})
        self.assertEqual([x["text"] for x in d2["lines"]], ["two"])
        shell.ensure_log(self.app)                                         # wrapped once only
        self.app._log("three")
        self.assertEqual(self.app.logs.count("three"), 1)
        for i in range(shell.LOG_MAX + 10):
            self.app._log(f"l{i}")
        d = call(self.app, "app.log_tail", {"limit": 500})
        self.assertEqual(len(d["lines"]), 500)
        self.assertEqual(d["lines"][-1]["text"], f"l{shell.LOG_MAX + 9}")

    def test_log_real_gui_records_on_main_thread_only(self):
        self.app._drain_ui_queue = lambda: None                            # looks like the real GUI
        shell.ensure_log(self.app)
        t = threading.Thread(target=lambda: self.app._log("from worker"))
        t.start()
        t.join()
        self.assertEqual(call(self.app, "app.log_tail")["lines"], [])     # gui._log re-calls it on the GUI thread
        self.app._log("main")
        self.assertEqual([x["text"] for x in call(self.app, "app.log_tail")["lines"]], ["main"])

    def test_workspaces(self):
        import workspaces
        ws = workspaces.create()
        workspaces.set_group(ws["id"], "g1", True)
        self.app.instances[0].cfg["groups"] = ["g1"]
        d = call(self.app, "app.workspace_list")
        self.assertEqual(d["items"][0]["count"], 1)
        d = call(self.app, "app.workspace_set", {"id": ws["id"]})
        self.assertEqual(d["current"], ws["id"])
        st = call(self.app, "app.state")
        self.assertEqual(st["counts"]["total"], 1)
        self.assertEqual(st["workspace"]["id"], ws["id"])
        with self.assertRaises(WebError):
            call(self.app, "app.workspace_set", {"id": "nope"})
        call(self.app, "app.workspace_set", {"id": ""})
        self.assertIsNone(call(self.app, "app.state")["workspace"])

    def test_ops_registered(self):
        names = host_web.ops()
        for n in ("app.state", "app.refresh", "app.exit", "app.log_tail",
                  "app.services_flags", "app.services_restart", "app.workspace_list", "app.workspace_set",
                  "settings.get", "settings.apply", "settings.reset", "settings.tg_link", "settings.onbridge_plan",
                  "settings.onbridge_migrate", "localization.get", "localization.set", "tray.get", "tray.set",
                  "tray.action"):
            self.assertIn(n, names)
        self.assertNotIn("app.show", names)
        self.assertNotIn("app.hide", names)
        self.assertTrue(host_web._OPS["app.exit"]["danger"])

    def test_legacy_tk_keys_removed(self):
        d = call(self.app, "settings.get")
        self.assertNotIn("webui_default", d["values"])
        self.assertNotIn("window_aspect_lock", d["values"])
        for key in ("webui_default", "window_aspect_lock"):
            with self.assertRaises(WebError) as e:
                call(self.app, "settings.apply", {"values": {key: False}})
            self.assertEqual(e.exception.code, "bad_args")


if __name__ == "__main__":
    unittest.main()
