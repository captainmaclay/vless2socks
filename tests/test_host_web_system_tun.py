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
        self.write(system_tun={"enabled": False, "port": 1888, "mode": "manual"})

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
        st_got = sm.get_system_tun()
        self.assertEqual({k: st_got[k] for k in ("enabled", "port", "tun_name")},
                         {"enabled": True, "port": 2777, "tun_name": "v2s-system"})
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

    def test_system_tun_build_config_with_app_rules(self):
        from vless2socks import app_tun, system_tun

        plain = system_tun.build_config(system_tun.SystemTunSpec(socks_port=1888, egress="Wi-Fi"))
        self.assertNotIn("proxy-groups", plain)

        spec = system_tun.SystemTunSpec(
            socks_port=1888,
            egress="Wi-Fi",
            app_rules=[
                app_tun.AppRule(apps=["ktalk.exe"], ports=[1910, 1030], group="ktalk1"),
                app_tun.AppRule(apps=["Discord.exe"], ports=[1905], group="discord7"),
            ],
        )
        cfg = system_tun.build_config(spec)
        proxy_map = {p["name"]: p for p in cfg["proxies"]}
        self.assertEqual(proxy_map["socks-1910"]["port"], 1910)
        self.assertEqual(proxy_map["socks-1030"]["port"], 1030)
        self.assertEqual(proxy_map["socks-1905"]["port"], 1905)
        self.assertEqual(cfg["proxy-groups"][0]["name"], "app-ktalk1")
        self.assertEqual(cfg["proxy-groups"][0]["proxies"], ["socks-1910", "socks-1030"])
        rules = cfg["rules"]
        idx_ktalk = rules.index("PROCESS-NAME,ktalk.exe,app-ktalk1")
        idx_disc = rules.index("PROCESS-NAME,Discord.exe,socks-1905")
        idx_match = rules.index("MATCH,v2s-main")
        self.assertLess(idx_ktalk, idx_match)
        self.assertLess(idx_disc, idx_match)

    def test_system_tun_reloads_app_rules_immediately(self):
        import apps_model

        self.app._sync_tg_chains_sig = lambda *a, **k: None
        d = self.call("settings.system_tun_set", values={"enabled": True, "port": 1888})
        self.assertEqual(d["state"], "on")
        self.app._system_tun_tick()
        self.wait()
        self.mod.start.assert_called_once()
        self.mod.status.return_value = {"state": "running", "running": True, "error": ""}
        self.app._system_tun_tick()
        self.wait()
        self.mod.reload.assert_not_called()

        # Enable apps watcher with ktalk.exe -> P2 (port 1081): triggers immediate reload without waiting 30s gap
        adata = apps_model.empty()
        adata["watcher"] = True
        inst = apps_model.add_instance(adata, "Приложение1")
        app = apps_model.add_app(adata, inst["id"], "ktalk.exe")
        apps_model.set_proxies(app, "vless", ["P2"])
        apps_model.save(adata)

        self.app._system_tun_tick()
        self.wait()
        self.assertEqual(self.mod.reload.call_count, 1)
        reloaded_rules = self.mod.reload.call_args[0][0]["app_rules"]
        self.assertEqual(len(reloaded_rules), 1)
        self.assertEqual((reloaded_rules[0].apps, reloaded_rules[0].ports), (["ktalk.exe"], [1081]))

        # Turning apps watcher off clears app_rules immediately
        adata["watcher"] = False
        apps_model.save(adata)
        self.app._system_tun_tick()
        self.wait()
        self.assertEqual(self.mod.reload.call_count, 2)
        self.assertEqual(self.mod.reload.call_args[0][0]["app_rules"], [])

    def _awg_url(self, host: str, port: int = 51830) -> str:
        import base64
        from vless2socks.url import AmneziaWGServer

        priv = base64.b64encode(bytes(range(32))).decode()
        pub = base64.b64encode(bytes(range(1, 33))).decode()
        return AmneziaWGServer(
            address=host,
            port=port,
            secret_key=priv,
            peer_public_key=pub,
            local_address=["10.2.0.2/32"],
            dns=["10.2.0.1"],
            awg={"Jc": "3", "Jmin": "1", "Jmax": "3", "S1": "0", "S2": "0", "H1": "1", "H2": "2", "H3": "3", "H4": "4"},
            remark=host,
        ).to_url()

    def test_system_tun_resolves_main_hop2_awg_and_direct_awg_into_hosts(self):
        from vless2socks import system_tun

        self.app._sync_tg_chains_sig = lambda *a, **k: None
        # Hop 2 AWG nodes of Main Node (active bridged node, set-14 pool member, parallel reserve)
        awg_ref = self.inst("AWG1", "amneziawg", 1091, "fi2.un1corp.work", url=self._awg_url("fi2.un1corp.work"))
        awg_ref._bridge_port = 2000  # rides Main Node bridge -> not direct AWG, still must be in hosts!
        awg_pool = self.inst("AWG2", "amneziawg", 1092, "de1.un1corp.work", url=self._awg_url("de1.un1corp.work"))
        awg_pool._bridge_port = 2001
        awg_par = self.inst("AWG3", "amneziawg", 1093, "fi1.un1corp.work", url=self._awg_url("fi1.un1corp.work"))
        awg_par._bridge_port = 2002
        # Standalone direct AWG nodes (domain + IP literal)
        awg_direct = self.inst("AWG4", "amneziawg", 1094, "nl1.un1corp.work", url=self._awg_url("nl1.un1corp.work"))
        awg_ip = self.inst("AWG5", "amneziawg", 1095, "198.51.100.77", url=self._awg_url("198.51.100.77"))
        self.app.instances.extend([awg_ref, awg_pool, awg_par, awg_direct, awg_ip])

        # Pre-create Main Node chain with hop 1 = VLESS direct set and hop 2 = AWG pool (set-14 + parallel)
        data = self.store["chains"]
        nodes = self.app._system_tun_nodes()
        chain, _ = cm.ensure_system_tun_chain(data, nodes, port=1888, enabled=True, mode="manual")
        data.setdefault("sets", []).append({
            "id": "set-14",
            "name": "AWG-corp",
            "type": "amneziawg",
            "types": ["amneziawg"],
            "proxies": ["AWG1", "AWG2"],
        })
        chain["hops"].append({
            "kind": "proxy",
            "ref": "AWG1",
            "type": "amneziawg",
            "auto": True,
            "pool": ["AWG1"],
            "sets": ["set-14"],
            "set": "set-14",
            cm.PARALLEL_KEY: ["AWG3"],
        })
        self.store["chains"] = cm.normalize(data)

        dns_map = {
            "a.example": ["10.1.0.1"],
            "b.example": ["10.1.0.2"],
            "fi2.un1corp.work": ["185.10.0.2"],
            "de1.un1corp.work": ["185.10.0.3"],
            "fi1.un1corp.work": ["185.10.0.4"],
            "nl1.un1corp.work": ["185.10.0.5"],
        }
        with mock.patch.object(cm, "_resolve_a", side_effect=lambda h: list(dns_map.get(h, []))):
            self.write(system_tun={"enabled": True, "port": 1888, "mode": "manual"})
            self.app._system_tun_tick()
            self.wait()
            self.mod.start.assert_not_called()  # tick 1 resolved IPs in background
            self.assertEqual(self.app._system_tun_ips, dns_map)

            self.app._system_tun_tick()
            self.wait()

        self.mod.start.assert_called_once()
        spec_kw = self.mod.start.call_args[0][0]
        self.assertEqual(spec_kw["direct_hosts"], dns_map)
        self.assertEqual(sorted(spec_kw["direct_domains"]), sorted(dns_map))
        self.assertNotIn("198.51.100.77", spec_kw["direct_domains"])
        self.assertNotIn("c.example", spec_kw["direct_domains"])

        # build_config puts every domain in "hosts" and NONE in "nameserver-policy"
        cfg = system_tun.build_config(system_tun.SystemTunSpec(**spec_kw))
        self.assertEqual(cfg.get("hosts"), dns_map)
        self.assertNotIn("nameserver-policy", cfg["dns"])

        # LeakGuard JSON schema stays clean (no non-direct AWG / hop-2 nodes added to direct/pool)
        lg_state = self.mod.write_leakguard_state.call_args[0][0]
        self.assertEqual({r["sid"] for r in lg_state["pool"]}, {"P1", "P2"})
        self.assertEqual({r["sid"] for r in lg_state["direct"]}, {"P1", "P2"})

    def test_system_tun_spec_resolves_missing_direct_domain_on_demand(self):
        from vless2socks import system_tun

        self.app._sync_tg_chains_sig = lambda *a, **k: None
        clock = [2000.0]
        type(self.app)._system_tun_now = staticmethod(lambda: clock[0])
        self.app._system_tun_ips = {"a.example": ["10.1.0.1"], "b.example": ["10.1.0.2"]}

        awg_new = self.inst("AWG_NEW", "amneziawg", 1096, "nl2.un1corp.work", url=self._awg_url("nl2.un1corp.work"))
        awg_fail = self.inst("AWG_FAIL", "amneziawg", 1097, "fail.un1corp.work", url=self._awg_url("fail.un1corp.work"))
        self.app.instances.extend([awg_new, awg_fail])

        calls = []

        def fake_resolve(host):
            calls.append(host)
            return ["185.10.0.9"] if host == "nl2.un1corp.work" else []

        setting = {"enabled": True, "port": 1888, "tun_name": "v2s-system"}
        with mock.patch.object(cm, "_resolve_a", side_effect=fake_resolve):
            spec1 = self.app._system_tun_spec(setting, self.store["chains"], frozenset({"P1", "P2"}))
            self.wait()
            self.assertIn("nl2.un1corp.work", spec1["direct_domains"])
            self.assertNotIn("nl2.un1corp.work", spec1["direct_hosts"])
            self.assertEqual(self.app._system_tun_ips.get("nl2.un1corp.work"), ["185.10.0.9"])

            # Second call picks up the resolved IP into direct_hosts and throttles failed domain
            spec2 = self.app._system_tun_spec(setting, self.store["chains"], frozenset({"P1", "P2"}))
            self.wait()

        self.assertEqual(spec2["direct_hosts"]["nl2.un1corp.work"], ["185.10.0.9"])
        self.assertEqual(calls.count("nl2.un1corp.work"), 1)
        self.assertEqual(calls.count("fail.un1corp.work"), 1)

        cfg = system_tun.build_config(system_tun.SystemTunSpec(**spec2))
        self.assertEqual(cfg["hosts"]["nl2.un1corp.work"], ["185.10.0.9"])
        self.assertNotIn("+.nl2.un1corp.work", cfg["dns"].get("nameserver-policy", {}))

    def test_system_tun_set_dual_awg_auto_enables_and_creates_reserves(self):
        self.app._sync_tg_chains_sig = lambda *a, **k: None
        self.app.instances.extend([
            self.inst("P3", "vless", 1084, "c.example"),
            self.inst("AWG1", "amneziawg", 1091, "awg1.example", url=self._awg_url("awg1.example")),
            self.inst("AWG2", "amneziawg", 1092, "awg2.example", url=self._awg_url("awg2.example")),
            self.inst("AWG3", "amneziawg", 1093, "awg3.example", url=self._awg_url("awg3.example")),
        ])
        self.write(parallel_nodes=False, reserve2={"enabled": False, "default_all": False})
        self.call("settings.system_tun_set", values={"enabled": True, "mode": "via_reserve"})
        self.assertTrue(sm.get_setting("parallel_nodes", False))
        self.assertTrue(sm.get_setting("reserve2", {}).get("enabled"))
        data = self.store["chains"]
        r1 = cm.reserve_chain(data, 1)
        r2 = cm.reserve_chain(data, 2)
        m1 = cm.system_tun_chain(data, slot=1)
        self.assertIsNotNone(r1)
        self.assertIsNotNone(r2)
        self.assertIsNotNone(m1)
        self.assertEqual(len(m1["hops"]), 2)
        self.assertEqual(m1["hops"][0]["ref"], "@reserve")
        self.assertEqual(m1["hops"][0].get(cm.PARALLEL_KEY), ["@reserve2"])
        self.assertEqual(m1["hops"][1]["type"], "amneziawg")
        self.assertTrue(m1["hops"][1].get("reserve"))
        m1_awg = {m1["hops"][1]["ref"], *cm.hop_parallel_nodes(m1["hops"][1])}
        for rc in (r1, r2):
            r_sids = {rc["hops"][0]["ref"], *cm.hop_parallel_nodes(rc["hops"][0])}
            self.assertTrue(r_sids.isdisjoint(m1_awg))


if __name__ == "__main__":
    unittest.main()
