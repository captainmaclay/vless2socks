"""host_web/mods.py - the Моды tab of the main window web UI (WEB ops "mods.*").

No real mod is started and no socket goes to the app's ports (10196-10199): the mods live in a temp folder, a
"running" mod is a tiny control server on a free ephemeral port, settings.json is a temp file, and the app is a fake
with the methods of gui.VlessApp the ops call (open_mod, _mod_send_action, stores ...) recording the calls.
"""

import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import host_web
import mod_cards
import mod_host
import mod_nodes
import settings_manager
from host_web import WebError
from host_web import mods as hw_mods


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _ControlServer:
    """A mod's control port on a free ephemeral port: one line in, one line out."""

    def __init__(self, replies):
        self.replies = replies
        self.received = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        assert self.port not in (10196, 10197, 10198, 10199)
        self.sock.listen(8)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                data = b""
                try:
                    while not data.endswith(b"\n"):
                        chunk = conn.recv(1024)
                        if not chunk:
                            break
                        data += chunk
                except OSError:
                    pass
                cmd = data.decode("utf-8", "replace").strip()
                self.received.append(cmd)
                reply = self.replies(cmd) if callable(self.replies) else self.replies.get(cmd, "ERR")
                try:
                    conn.sendall((reply + "\n").encode())
                except OSError:
                    pass

    def close(self):
        self.sock.close()


class _Var:
    def __init__(self, v):
        self.v = v

    def set(self, v):
        self.v = v

    def get(self):
        return self.v


class _Inst:
    def __init__(self, sid, port, ip):
        self.cfg = {"sid": sid}
        self.port, self.ip = port, ip

    def ip_view(self):
        return {"ip": self.ip}


class FakeApp:
    """The parts of gui.VlessApp the mods ops use."""

    APPS_MOD_ID = "apps"
    CHAINS_MOD_ID = "chains"

    def __init__(self, mods, enabled_ids=None):
        self._all_mods = list(mods)
        self._mods = [m for m in mods if enabled_ids is None or m.id in enabled_ids]
        self.calls = []
        self._cards = mod_cards.CardsStore()
        self._tags = mod_nodes.NodeTagsStore(None)
        self.mods_notebook = object()
        self._mods_tab_keys = {f"mod:{m.id}": object() for m in self._mods}
        self.__dict__["_mod_autostart_vars"] = {}
        self.nodes = [_Inst("Proxy-1", 1081, "203.0.113.11")]
        self.apps = {"instances": [{"id": "i1", "name": "Приложение1", "apps": [
            {"sys": "discord", "name": "Discord", "exe": "Discord.exe",
             "subs": [{"proto": "vless", "proxies": ["Proxy-1", "Proxy-2"], "auto": True}]}]}]}

    def _installed_mods(self):
        return self._all_mods

    def _mod_cards_store(self):
        return self._cards

    def _node_tags_store(self):
        return self._tags

    def open_mod(self, mod_id):
        self.calls.append(("open_mod", mod_id))

    def open_apps_mod(self, app_sys=""):
        self.calls.append(("open_apps_mod", app_sys))
        return True

    def open_chains_mod(self, chain_id=""):
        self.calls.append(("open_chains_mod", chain_id))
        return True

    def _mod_send_action(self, mod_id, card, action_id, args):
        self.calls.append(("action", mod_id, card, action_id, list(args)))

    def _restore_tab_order(self, nb, keys, setting):
        self.calls.append(("restore_order", setting, settings_manager.get_setting(setting)))

    def _node_by_port(self, port):
        return next((n for n in self.nodes if n.port == int(port)), None)

    def _apps_data(self):
        return self.apps

    def _mod_sections(self, key=None):
        out = []
        for m in self._all_mods:
            c = self._cards.cached(m.id)
            if c and (key is None or c[0]["section"]["key"] == key):
                out.append((m, c[0], self._cards.live(m.id) is not None, c[1]))
        return out

    def _log(self, msg):
        self.calls.append(("log", msg))


def _manifest(mod_id, **over):
    d = {"id": mod_id, "api": 2, "version": "1.0.0", "name": {"ru": f"Мод {mod_id}", "en": f"Mod {mod_id}"},
         "description": {"ru": "Описание", "en": "About"}, "icon": "🧩", "entry": "main.py"}
    d.update(over)
    return d


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="v2s_hw_mods_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        p = mock.patch.object(settings_manager, "SETTINGS_FILE", self.tmp / "settings.json")
        p.start()
        self.addCleanup(p.stop)
        settings_manager._cache = None
        self.mods_dir = self.tmp / "mods"
        self.mods_dir.mkdir()
        # the manifests below name their own (free, ephemeral) ports: the run's V2S_MOD_PORT_* must not override them
        env = mock.patch.dict(os.environ, {})
        env.start()
        self.addCleanup(env.stop)
        for var in ("V2S_MOD_PORT_CHAINS", "V2S_MOD_PORT_APPS", "V2S_MOD_PORT_PROFILES"):
            os.environ.pop(var, None)
        self.srv = _ControlServer(self._reply)
        self.addCleanup(self.srv.close)
        self.version = "0"
        self.dead_port = _free_port()
        self.make("chains", control_port=self.srv.port, carries_traffic=True, service=True)
        self.make("apps", control_port=self.dead_port, carries_traffic=True)
        self.make("profiles", autostart_setting="profiles_console_autostart")          # no control port
        self.mods = mod_host.discover(self.mods_dir)
        self.app = FakeApp(self.mods)

    def _reply(self, cmd):
        return {"PING": "OK", "VERSION": self.version}.get(cmd, "ERR")

    def make(self, mod_id, **over):
        d = self.mods_dir / mod_id
        d.mkdir()
        (d / "manifest.json").write_text(json.dumps(_manifest(mod_id, **over), ensure_ascii=False), encoding="utf-8")
        (d / "main.py").write_text("print('hi')\n", encoding="utf-8")

    def call(self, op, **args):
        return host_web.call(self.app, op, args)

    def by_id(self, d):
        return {m["id"]: m for m in d["mods"]}


class ListTest(_Base):
    def test_list_fields_order_and_status(self):
        chains = next(m for m in self.mods if m.id == "chains")
        self.version = mod_host.code_stamp(chains)
        d = self.call("mods.list", lang="ru")
        self.assertEqual(d["order"], ["apps", "chains", "profiles"])                 # no saved order: by id
        m = self.by_id(d)
        self.assertEqual(m["chains"]["title"], "Мод chains")
        self.assertEqual(m["chains"]["about"], "Описание")
        self.assertTrue(m["chains"]["web"])
        self.assertTrue(m["apps"]["web"])                                           # web sections: chains, profiles, apps
        self.assertTrue(m["profiles"]["web"])
        self.assertEqual(m["chains"]["running"], True)
        self.assertEqual(m["chains"]["code_stale"], False)
        self.assertEqual(m["apps"]["running"], False)                                # nothing on its port
        self.assertIsNone(m["profiles"]["running"])                                 # no control port
        self.assertEqual(m["profiles"]["autostart"], {"key": "profiles_console_autostart", "value": True})
        self.assertIsNone(m["chains"]["autostart"])
        self.assertTrue(all(x["enabled"] for x in d["mods"]))
        self.assertIn("PING", self.srv.received)
        self.assertEqual(json.loads(json.dumps(d, ensure_ascii=False)), d)           # JSON-clean

    def test_newer_code_is_stale_but_not_restarted(self):
        self.version = "1"                                                           # older than the files
        m = self.by_id(self.call("mods.list"))["chains"]
        self.assertTrue(m["running"])
        self.assertTrue(m["code_stale"])
        self.assertNotIn("QUIT", self.srv.received)
        self.assertNotIn("SHOW", self.srv.received)

    def test_saved_order_and_old_profile_key(self):
        settings_manager.set_setting("mods_tab_order", ["profile", "mod:chains", "mod:gone"])
        self.assertEqual(self.call("mods.list", probe=False)["order"], ["profiles", "chains", "apps"])

    def test_disabled_mod_listed_as_disabled(self):
        self.app = FakeApp(self.mods, enabled_ids={"chains", "profiles"})
        self.assertFalse(self.by_id(self.call("mods.list", probe=False))["apps"]["enabled"])

    def test_cards_liveness(self):
        push = {"api": 2, "mod": "profiles", "section": {"key": "sys:profile", "name": "SP", "cards": []}}
        self.app._cards.put("profiles", mod_cards.parse(json.dumps(push), "profiles"))
        d = self.by_id(self.call("mods.list", probe=False))
        self.assertEqual(d["profiles"]["cards"]["section_key"], "sys:profile")
        self.assertTrue(d["profiles"]["cards"]["live"])
        self.assertIsNone(d["apps"]["cards"])
        st = {m["id"]: m for m in self.call("mods.state")["mods"]}
        self.assertTrue(st["profiles"]["cards_live"])
        sec = self.call("mods.sections", key="sys:profile")["sections"]
        self.assertEqual([s["mod"] for s in sec], ["profiles"])
        self.assertEqual(self.call("mods.sections", key="other")["sections"], [])

    def test_state_rev_follows_settings(self):
        r1 = self.call("mods.state")["rev"]
        settings_manager.set_setting("profiles_console_autostart", False)
        self.assertNotEqual(self.call("mods.state")["rev"], r1)


class OpenTest(_Base):
    def test_open_is_the_tk_click(self):
        self.assertTrue(self.call("mods.open", id="profiles")["started"])
        self.assertIn(("open_mod", "profiles"), self.app.calls)

    def test_focus_goes_through_the_focus_openers(self):
        self.call("mods.open", id="apps", focus="discord")
        self.call("mods.open", id="chains", focus="c1")
        self.assertIn(("open_apps_mod", "discord"), self.app.calls)
        self.assertIn(("open_chains_mod", "c1"), self.app.calls)
        self.assertNotIn(("open_mod", "apps"), self.app.calls)

    def test_show_mod_tk_wins_when_the_host_has_it(self):
        """SPEC main 15: "Открыть окно мода (Tk)" - always the Tk window (app.show_mod_tk), never open_mod."""
        self.app.show_mod_tk = lambda mod_id, focus="": self.app.calls.append(("show_mod_tk", mod_id, focus))
        self.call("mods.open", id="profiles")
        self.call("mods.open", id="apps", focus="discord")
        self.assertEqual([c for c in self.app.calls if c[0] == "show_mod_tk"],
                         [("show_mod_tk", "profiles", ""), ("show_mod_tk", "apps", "discord")])
        self.assertNotIn(("open_mod", "profiles"), self.app.calls)

    def test_refusals(self):
        with self.assertRaises(WebError) as e:
            self.call("mods.open", id="nope")
        self.assertEqual(e.exception.code, "not_found")
        self.app = FakeApp(self.mods, enabled_ids={"chains"})
        with self.assertRaises(WebError) as e:
            self.call("mods.open", id="apps")
        self.assertEqual(e.exception.code, "disabled")
        with self.assertRaises(WebError) as e:
            self.call("mods.open", id="chains", focus="a\nQUIT")
        self.assertEqual(e.exception.code, "bad_args")
        self.assertEqual([c for c in self.app.calls if c[0].startswith("open")], [])

    def test_handle_json_line(self):
        out = json.loads(host_web.handle(self.app, json.dumps({"op": "mods.open", "args": {"id": "nope"}})))
        self.assertEqual(out, {"ok": False, "error": "мод nope не установлен", "code": "not_found"})


class SettingsTest(_Base):
    def test_set_order_writes_mod_keys_and_reorders_tk(self):
        d = self.call("mods.set_order", order=["profiles", "chains"])
        self.assertEqual(d["order"], ["profiles", "chains", "apps"])
        self.assertEqual(settings_manager.get_setting("mods_tab_order"), ["mod:profiles", "mod:chains", "mod:apps"])
        self.assertIn(("restore_order", "mods_tab_order", ["mod:profiles", "mod:chains", "mod:apps"]), self.app.calls)

    def test_set_order_refuses_unknown(self):
        with self.assertRaises(WebError) as e:
            self.call("mods.set_order", order=["chains", "x"])
        self.assertEqual(e.exception.code, "bad_args")
        self.assertIsNone(settings_manager.get_setting("mods_tab_order"))

    def test_autostart(self):
        var = _Var(True)
        self.app.__dict__["_mod_autostart_vars"]["profiles"] = var
        self.assertEqual(self.call("mods.set_autostart", id="profiles", on=False),
                         {"ok": True, "key": "profiles_console_autostart", "value": False})
        self.assertIs(settings_manager.get_setting("profiles_console_autostart"), False)
        self.assertFalse(var.get())
        with self.assertRaises(WebError) as e:
            self.call("mods.set_autostart", id="chains", on=True)
        self.assertEqual(e.exception.code, "not_found")
        with self.assertRaises(WebError):
            self.call("mods.set_autostart", id="profiles", on="yes")

    def test_watchdog_get_set_and_kick(self):
        self.assertEqual(self.call("mods.watchdog"), {"ok": True, "on": True})        # default on
        kicked = threading.Event()

        class _Watch:
            def kick(self):
                kicked.set()
                return []
        self.app.__dict__["_service_watch"] = _Watch()
        self.assertEqual(self.call("mods.set_watchdog", on=False), {"ok": True, "on": False, "kicked": False})
        self.assertIs(settings_manager.get_setting(mod_host.WATCHDOG_KEY), False)
        self.assertEqual(self.call("mods.watchdog"), {"ok": True, "on": False})
        self.assertFalse(kicked.is_set())
        self.assertEqual(self.call("mods.set_watchdog", on=True), {"ok": True, "on": True, "kicked": True})
        self.assertTrue(kicked.wait(2))
        self.assertIs(settings_manager.get_setting(mod_host.WATCHDOG_KEY), True)
        with self.assertRaises(WebError) as e:
            self.call("mods.set_watchdog", on="yes")
        self.assertEqual(e.exception.code, "bad_args")

    def test_watchdog_without_a_watch(self):
        self.assertEqual(self.call("mods.set_watchdog", on=True), {"ok": True, "on": True, "kicked": False})


class ActionTest(_Base):
    def test_mod_action_goes_to_mod_send_action(self):
        d = self.call("mods.action", id="profiles", card="1", action={"kind": "mod", "id": "cli", "args": ["1"]},
                      pointer=[10, 20])
        self.assertEqual(d["delivered"], "queued")
        self.assertIn(("action", "profiles", "1", "cli", ["1", 10, 20]), self.app.calls)

    def test_inline_edit_validates_ip(self):
        with self.assertRaises(WebError) as e:
            self.call("mods.action", id="profiles", card="1", action={"kind": "mod", "id": "ip", "args": ["1"]},
                      text="abc", validate="ip")
        self.assertEqual(e.exception.code, "bad_args")
        self.call("mods.action", id="profiles", card="1", action={"kind": "mod", "id": "ip", "args": ["1"]},
                  text=" 1.2.3.4 ", validate="ip")
        self.assertIn(("action", "profiles", "1", "ip", ["1", "1.2.3.4"]), self.app.calls)

    def test_section_action_appends_keys(self):
        self.call("mods.action", id="profiles", section=True, keys=["1", "2"],
                  action={"kind": "mod", "id": "bulk_delete", "args": []})
        self.assertIn(("action", "profiles", None, "bulk_delete", ["1", "2"]), self.app.calls)

    def test_disabled_mod_reported(self):
        settings_manager.set_setting("mods_disabled", ["profiles"])
        d = self.call("mods.action", id="profiles", action={"kind": "mod", "id": "cli", "args": []})
        self.assertEqual(d["delivered"], "disabled")

    def test_host_actions_navigate(self):
        self.assertEqual(self.call("mods.action", id="profiles", action={"kind": "host", "cmd": "view.section",
                                                                          "args": ["sys:profile"]})["navigate"],
                         {"tab": "overview", "section": "sys:profile"})
        self.assertEqual(self.call("mods.action", id="profiles", action={"kind": "host", "cmd": "node.show",
                                                                          "args": [1081]})["navigate"],
                         {"tab": "proxies", "sid": "Proxy-1", "port": 1081})
        self.assertEqual(self.call("mods.action", id="profiles", action={"kind": "host", "cmd": "node.copy_ip",
                                                                          "args": [1081]})["ip"], "203.0.113.11")
        with self.assertRaises(WebError) as e:
            self.call("mods.action", id="profiles", action={"kind": "host", "cmd": "node.show", "args": [9]})
        self.assertEqual(e.exception.code, "not_found")
        with self.assertRaises(WebError) as e:
            self.call("mods.action", id="profiles", action={"kind": "host", "cmd": "rm -rf", "args": [1]})
        self.assertEqual(e.exception.code, "bad_args")
        self.assertFalse([c for c in self.app.calls if c[0] == "action"])


class AppsTest(_Base):
    def test_memberships_and_summary(self):
        d = self.call("mods.apps_memberships", sid="Proxy-2")
        self.assertEqual([(x["title"], x["position"]) for x in d["memberships"]],
                         [("Приложение1 › Discord · VLESS", 2)])
        self.assertEqual(self.call("mods.apps_memberships", sid="Proxy-9")["memberships"], [])
        self.assertEqual(sorted(self.call("mods.apps_memberships")["by_sid"]), ["Proxy-1", "Proxy-2"])
        s = self.call("mods.apps_summary")["apps"]
        self.assertEqual(s[0]["sys"], "discord")
        self.assertEqual(s[0]["n"], 2)


class WindowTest(_Base):
    """mods.window (POST /api/main/mods/profiles/window, 15.11.2026): the Пульт профилей in its own web window."""

    def test_open_mod_window_of_the_host(self):
        self.app.open_mod_window = lambda mod_id: self.app.calls.append(("open_mod_window", mod_id)) or True
        d = self.call("mods.window", id="profiles")
        self.assertEqual((d["started"], d["id"]), (True, "profiles"))
        self.assertEqual(self.app.calls, [("open_mod_window", "profiles")])

    def test_fallback_launches_the_profiles_window(self):
        from host_web import launch
        with mock.patch.object(launch, "open_main_webui", return_value=(True, "")) as om:
            self.assertTrue(self.call("mods.window", id="profiles")["started"])
        om.assert_called_once()
        self.assertEqual(om.call_args.kwargs.get("window"), "profiles")

    def test_refusals(self):
        for mod_id, code in (("apps", "unsupported"), ("nope", "not_found")):
            with self.assertRaises(WebError) as e:
                self.call("mods.window", id=mod_id)
            self.assertEqual(e.exception.code, code)
        self.app = FakeApp(self.mods, enabled_ids={"chains"})
        with self.assertRaises(WebError) as e:
            self.call("mods.window", id="profiles")
        self.assertEqual(e.exception.code, "disabled")

    def test_registered_on_the_tk_thread(self):
        self.assertTrue(host_web._OPS["mods.window"]["tk"])
        self.assertFalse(host_web._OPS["mods.window"]["danger"])


class RegistryTest(unittest.TestCase):
    def test_ops_registered_and_flags(self):
        names = host_web.ops()
        for n in ("mods.list", "mods.state", "mods.open", "mods.set_order", "mods.set_autostart", "mods.action",
                  "mods.apps_memberships", "mods.apps_summary", "mods.sections", "mods.watchdog", "mods.set_watchdog"):
            self.assertIn(n, names)
        spec = host_web._OPS
        self.assertFalse(spec["mods.list"]["tk"])          # PING never on the Tk thread
        self.assertFalse(spec["mods.state"]["tk"])
        self.assertTrue(spec["mods.open"]["tk"])
        self.assertFalse(spec["mods.set_watchdog"]["tk"])  # the kick PINGs / starts: never on the Tk thread


if __name__ == "__main__":
    unittest.main()
