"""host_web settings.system_tun_*: get / set (the port check, the chain of the main node), the direct set "Главный
узел - прямые" through the facade system_tun_direct (view / refresh / add / remove), the chain flag "Напрямую, мимо
TUN". Temporary settings, a fake host, a replaceable prober: no network, no xray, no TUN."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_model as cm  # noqa: E402
import settings_manager as sm  # noqa: E402
from tests import test_system_tun_core as core  # noqa: E402

VIEW_KEYS = ["alive", "checked", "error", "nodes", "probing", "warning"]
NODE_KEYS = ["checked", "host", "mode", "ms", "name", "ok", "port", "sid"]
ISO = r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$"


class HostWebSystemTunTest(core.HostTickTest):
    """The ops on the fake host of tests.test_system_tun_core.HostTickTest (its own tests are not repeated here)."""

    test_off_nothing_happens = None
    test_on_makes_chain_rebinds_starts_tun_writes_state = None
    test_switch_off_stops_tun = None
    test_node_flag_restart = None

    def setUp(self):
        super().setUp()
        import host_web
        from host_web import settings as hs
        self.hw, self.hs = host_web, hs
        self.app.logs = []
        type(self.app)._log = lambda self_, text, *a, **k: self_.logs.append(text)
        p = mock.patch.object(hs, "port_free", lambda app, port: port != 2500)
        p.start()
        self.addCleanup(p.stop)

    def call(self, name, **args):
        res = self.hw.call(self.app, name, args)
        self.wait()
        return res

    def check_view(self, ds):
        self.assertEqual(sorted(ds), VIEW_KEYS)
        for n in ds["nodes"]:
            self.assertEqual(sorted(n), NODE_KEYS)
            self.assertIn(n["mode"], ("auto", "manual"))
        self.assertIsInstance(ds["probing"], bool)
        self.assertIsInstance(ds["alive"], int)

    def test_get(self):
        d = self.call("settings.system_tun_get")
        self.assertEqual((d["enabled"], d["port"], d["tun_name"], d["state"]), (False, 1888, "v2s-system", "off"))
        self.assertEqual((d["port_min"], d["port_max"], d["chain"], d["problem"]), (1024, 55535, None, ""))
        ds = d["direct_set"]
        self.check_view(ds)
        self.assertEqual(ds["nodes"], [
            {"sid": "P1", "name": "P1", "host": "a.example", "port": 443, "mode": "auto", "ok": None, "ms": None,
             "checked": None},
            {"sid": "P2", "name": "P2", "host": "b.example", "port": 443, "mode": "auto", "ok": None, "ms": None,
             "checked": None}])
        self.assertEqual((ds["probing"], ds["alive"], ds["warning"], ds["error"]), (False, 0, "", ""))
        self.assertRegex(ds["checked"], ISO)
        self.assertEqual((d["probe"]["running"], d["probe"]["asked"], d["candidates"]), (False, 2, []))
        self.assertNotIn("vless://", json.dumps(d))                  # no links, no keys

    def test_settings_get_has_the_direct_set(self):
        got = self.hs.snapshot.__globals__["direct_view"](self.app)
        self.check_view(got)
        with mock.patch.object(self.hs, "values", lambda app: {"reconnect_intervals": "5"}), \
                mock.patch.object(self.hs, "meta", lambda: {}), \
                mock.patch.object(self.hs, "tg_state", lambda app: {}):
            st = self.hs.snapshot(self.app)["system_tun"]
        self.assertEqual({k: st[k] for k in ("enabled", "port", "tun_name")},
                         {"enabled": False, "port": 1888, "tun_name": "v2s-system"})
        self.assertEqual(st["direct_set"], got)

    def test_view_failure_keeps_the_page(self):
        with mock.patch("system_tun_direct.view", side_effect=RuntimeError("сломано")):
            ds = self.hs.direct_view(self.app)
            d = self.call("settings.system_tun_get")
        self.check_view(ds)
        self.assertEqual((ds["nodes"], ds["error"]), ([], "набор прямых недоступен: сломано"))
        self.assertEqual(d["direct_set"], ds)

    def test_set_enable_port_and_refusals(self):
        d = self.call("settings.system_tun_set", values={"enabled": True, "port": 2777})
        self.assertEqual((d["enabled"], d["port"], d["state"], d["problem"]), (True, 2777, "on", ""))
        self.assertEqual(sm.get_system_tun(), {"enabled": True, "port": 2777, "tun_name": "v2s-system"})
        chain = cm.system_tun_chain(self.store["chains"])
        self.assertEqual((chain["port"], d["chain"], d["current"]["sid"]), (2777, chain["id"], "P1"))
        self.check_view(d["direct_set"])
        # the host followed at once; the TUN itself starts on the next tick - once the address of the hop 1 server
        # is known (it goes to the "hosts" of the TUN config; the wait is at most SYSTEM_TUN_IPS_WAIT_S)
        self.mod.start.assert_not_called()
        self.assertEqual(sorted(self.app._system_tun_ips), ["a.example", "b.example"])
        self.app._system_tun_tick()
        self.wait()
        self.mod.start.assert_called_once()
        for bad, code in (({"port": 2500}, "conflict"), ({"port": 1080}, "conflict"), ({"port": 80}, "bad_args"),
                          ({"port": "x"}, "bad_args"), ({"enabled": "yes"}, "bad_args"),
                          ({"tun_name": "bad name"}, "bad_args"), ({"nope": 1}, "bad_args"), ({}, "bad_args")):
            with self.assertRaises(self.hw.WebError) as cmx:
                self.call("settings.system_tun_set", values=bad)
            self.assertEqual(cmx.exception.code, code, bad)
            self.assertTrue(cmx.exception.text)
        self.assertEqual(sm.get_system_tun()["port"], 2777)
        d = self.call("settings.system_tun_set", enabled=False)       # the fields at the top level too
        self.assertEqual((d["enabled"], d["state"]), (False, "off"))

    def test_port_problem_text_is_the_error(self):
        with mock.patch.object(sm, "system_tun_port_problem", return_value="порт 2600 занят: проверка"):
            with self.assertRaises(self.hw.WebError) as cmx:
                self.call("settings.system_tun_set", values={"port": 2600})
        self.assertEqual((cmx.exception.text, cmx.exception.code), ("порт 2600 занят: проверка", "conflict"))
        self.assertEqual(sm.get_system_tun()["port"], 1888)          # nothing stored

    def test_direct_add_remove(self):
        self.app.instances.append(self.inst("P3", "vless", 1084, "c.example"))
        d = self.call("settings.system_tun_get")
        self.assertEqual(d["candidates"], [{"sid": "P3", "name": "P3", "host": "c.example", "port": 443, "ok": None}])
        d = self.call("settings.system_tun_direct_add", sid="P3")
        self.check_view(d["direct_set"])
        self.assertEqual([(n["sid"], n["mode"]) for n in d["direct_set"]["nodes"]],
                         [("P1", "auto"), ("P2", "auto"), ("P3", "manual")])
        self.assertEqual(d["candidates"], [])
        self.assertEqual(cm.direct_set_mode(self.store["chains"], "P3"), "manual")
        d = self.call("settings.system_tun_direct_remove", sid="P1")
        self.assertEqual([n["sid"] for n in d["direct_set"]["nodes"]], ["P2", "P3"])
        self.assertEqual(cm.direct_set_sids(self.store["chains"]), ["P2", "P3"])
        for name, args, code, text in (
                ("direct_add", {"sid": "S1"}, "bad_args", "VLESS"),
                ("direct_add", {"sid": "zz"}, "bad_args", "zz"),
                ("direct_add", {}, "bad_args", "не указан узел"),
                ("direct_remove", {"sid": "P1"}, "not_found", "узла P1 нет в наборе прямых"),
                ("direct_remove", {}, "bad_args", "не указан узел")):
            with self.assertRaises(self.hw.WebError) as cmx:
                self.call(f"settings.system_tun_{name}", **args)
            self.assertEqual(cmx.exception.code, code, (name, args))
            self.assertIn(text, cmx.exception.text)

    def test_facade_errors_become_web_errors(self):
        with mock.patch("system_tun_direct.add", side_effect=OSError("диск")):
            with self.assertRaises(self.hw.WebError) as cmx:
                self.call("settings.system_tun_direct_add", sid="P1")
        self.assertEqual(cmx.exception.text, "набор прямых: диск")

    def test_ops_go_through_the_facade(self):
        view = {"nodes": [], "probing": True, "checked": None, "alive": 0, "warning": "", "error": "x"}
        with mock.patch("system_tun_direct.view", return_value=dict(view, probing=False)) as v, \
                mock.patch("system_tun_direct.refresh", return_value=view) as r, \
                mock.patch("system_tun_direct.add", return_value=view) as a, \
                mock.patch("system_tun_direct.remove", return_value=view) as rm:
            self.assertFalse(self.call("settings.system_tun_get")["direct_set"]["probing"])
            d = self.call("settings.system_tun_direct_refresh")
            self.assertEqual((d["direct_set"], d["started"]), (view, True))
            self.assertEqual(self.call("settings.system_tun_direct_add", sid="P9")["direct_set"], view)
            self.assertEqual(self.call("settings.system_tun_direct_remove", sid="P9")["direct_set"], view)
        v.assert_called_once_with(self.app)
        r.assert_called_once_with(self.app)
        a.assert_called_once_with(self.app, "P9")
        rm.assert_called_once_with(self.app, "P9")

    def test_refresh_and_problem(self):
        self.store["chains"] = cm.empty()
        self.ctl.prober = lambda nodes, t: {n["sid"]: {"ok": False, "ms": None, "error": "таймаут"} for n in nodes}
        d = self.call("settings.system_tun_set", values={"enabled": True})
        self.assertEqual((d["problem"], d["chain"], d["direct_set"]["nodes"]), (cm.NO_DIRECT, None, []))
        self.assertEqual(d["direct_set"]["error"], cm.NO_DIRECT)
        self.assertIn(d["state"], ("problem", "probing"))
        self.assertEqual(self.call("settings.system_tun_get")["state"], "problem")
        self.mod.start.assert_not_called()
        self.ctl.prober = lambda nodes, t: {n["sid"]: {"ok": n["sid"] == "P2", "ms": 30, "error": ""} for n in nodes}
        d = self.call("settings.system_tun_direct_refresh")
        self.assertTrue(d["started"])
        self.assertTrue(d["direct_set"]["probing"])                  # the probe runs in the background
        d = self.call("settings.system_tun_get")
        ds = d["direct_set"]
        self.check_view(ds)
        self.assertEqual([(n["sid"], n["mode"], n["ok"], n["ms"]) for n in ds["nodes"]], [("P2", "auto", True, 30)])
        self.assertRegex(ds["nodes"][0]["checked"], ISO)
        self.assertEqual((ds["probing"], ds["alive"], ds["warning"], ds["error"]), (False, 1, cm.DIRECT_FEW, ""))
        self.assertEqual((d["probe"]["asked"], d["probe"]["alive"], d["probe"]["reason"]), (2, 1, "manual"))
        self.assertEqual((d["problem"], d["warning"]), ("", cm.DIRECT_FEW))    # one alive: no reserve
        self.assertEqual([(c["sid"], c["ok"]) for c in d["candidates"]], [("P1", False)])
        self.assertIsNotNone(d["chain"])

    def test_refresh_without_probe(self):
        with mock.patch("system_tun_direct.prober_of", return_value=None):
            with self.assertRaises(self.hw.WebError) as cmx:
                self.call("settings.system_tun_direct_refresh")
        self.assertEqual((cmx.exception.text, cmx.exception.code), ("проба недоступна", "unsupported"))

    def test_chain_bypass(self):
        data = self.store["chains"]
        ch = cm.new_chain(data, [cm.hop("proxy", "S1")], name="Work")
        d = self.call("settings.system_tun_bypass", chain=ch["id"], on=True)
        self.assertTrue(cm.tun_bypass(cm.find(self.store["chains"], ch["id"])))
        self.check_view(d["direct_set"])
        d = self.call("settings.system_tun_bypass", chain=ch["id"], on=False)
        self.assertFalse(cm.tun_bypass(cm.find(self.store["chains"], ch["id"])))
        with self.assertRaises(self.hw.WebError):
            self.call("settings.system_tun_bypass", chain="chain-99", on=True)
        with self.assertRaises(self.hw.WebError):
            self.call("settings.system_tun_bypass", chain=ch["id"], on="yes")


if __name__ == "__main__":
    unittest.main()
