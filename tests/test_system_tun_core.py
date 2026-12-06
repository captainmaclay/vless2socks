"""System TUN / the main node - the core (build/system_tun_brief.md, 16.11.2026): settings, the chain model, the
port reserve, the node bindings (config_builder), the LeakGuard state. No TUN, no processes."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "mods" / "chains"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import chains_model as cm  # noqa: E402
import settings_manager as sm  # noqa: E402
import subscriptions  # noqa: E402
from vless2socks.xray import config_builder as cb  # noqa: E402

NODES = [{"sid": "P1", "proto": "vless", "port": 1080, "running": False},
         {"sid": "P2", "proto": "vless", "port": 1081, "running": True},
         {"sid": "W1", "proto": "wireguard", "port": 1082, "running": True},
         {"sid": "S1", "proto": "socks5", "port": 1083, "running": True}]


class _Settings(unittest.TestCase):
    """settings.json in a temp dir (the real one is never read or written)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "settings.json"
        p1 = mock.patch.object(sm, "SETTINGS_FILE", path)
        p2 = mock.patch.object(sm, "ROOT_DIR", Path(self.tmp.name))
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        sm._cache = None
        self.addCleanup(setattr, sm, "_cache", None)

    def write(self, **kw):
        sm.save_settings(kw)


class SettingsTest(_Settings):
    def test_defaults_off(self):
        self.assertEqual(sm.get_system_tun(), {"enabled": False, "port": 1888, "tun_name": "v2s-system"})
        self.assertFalse(sm.system_tun_enabled())
        self.assertFalse(cm.system_tun_on())
        self.assertEqual(cm.system_tun_port(), 1888)

    def test_normalize_broken(self):
        self.assertEqual(sm.normalize_system_tun({"enabled": "yes", "port": 80, "tun_name": "bad name!"}),
                         {"enabled": False, "port": 1888, "tun_name": "v2s-system"})
        self.assertEqual(sm.normalize_system_tun({"enabled": True, "port": "2888", "tun_name": "tun-x"}),
                         {"enabled": True, "port": 2888, "tun_name": "tun-x"})
        self.assertEqual(sm.normalize_system_tun({"port": True})["port"], 1888)
        self.assertEqual(sm.normalize_system_tun({"port": 60000})["port"], 1888)     # + 10000 HTTP does not fit

    def test_set_and_validate(self):
        self.write(telegram_proxy_port=9910, system_proxy="127.0.0.1:2015", work_proxy="127.0.0.1:1030")
        got = sm.set_system_tun(enabled=True, port=2777, node_ports=[1080])
        self.assertEqual(got, {"enabled": True, "port": 2777, "tun_name": "v2s-system"})
        self.assertTrue(sm.get_system_tun()["enabled"])
        with self.assertRaisesRegex(ValueError, "TelegramProxy"):
            sm.set_system_tun(port=9910, node_ports=[])
        with self.assertRaisesRegex(ValueError, "System Proxy"):
            sm.set_system_tun(port=2015, node_ports=[])
        with self.assertRaisesRegex(ValueError, "прокси :1080"):
            sm.set_system_tun(port=1080, node_ports=[1080])
        with self.assertRaisesRegex(ValueError, "Введите порт"):
            sm.set_system_tun(port=80, node_ports=[])
        with self.assertRaisesRegex(ValueError, "true/false"):
            sm.set_system_tun(enabled="on")
        with self.assertRaisesRegex(ValueError, "Имя адаптера"):
            sm.set_system_tun(tun_name="v2s system")
        self.assertEqual(sm.get_system_tun()["port"], 2777)                    # a refused change stores nothing

    def test_port_problem_chains_and_busy(self):
        chains = {"chains": [{"id": "chain-1", "name": "A", "port": 1901, "bridge_port": 2001},
                             {"id": "chain-2", "name": "M", "port": 1888, "service": "system_tun"}]}
        self.assertIn("цепочкой A", sm.system_tun_port_problem(1901, node_ports=[], chains=chains, settings={}))
        self.assertIn("мостом цепочки A", sm.system_tun_port_problem(2001, node_ports=[], chains=chains, settings={}))
        self.assertEqual(sm.system_tun_port_problem(1888, node_ports=[], chains=chains, settings={}), "")  # its own
        self.assertIn("занят", sm.system_tun_port_problem(2500, node_ports=[], chains={}, settings={},
                                                          is_free=lambda p: False))
        self.assertEqual(sm.system_tun_port_problem(2500, node_ports=[], chains={}, settings={},
                                                    is_free=lambda p: False, current=2500), "")
        # a proxy whose HTTP port (+10000) is the main node's SOCKS port
        self.assertIn("прокси", sm.system_tun_port_problem(11888 - 10000, node_ports=[1888], chains={}, settings={}))

    def test_reserved_ports(self):
        self.assertEqual(sm.reserved_service_ports(), {1888, 11888})
        self.write(system_tun={"enabled": False, "port": 2888})
        self.assertEqual(sm.reserved_service_ports(), {2888, 12888})
        self.assertEqual(cm.reserved_ports(), {2888, 12888})

    def test_proxy_allocator_skips_reserved(self):
        self.write(system_tun={"port": 1081})
        got = subscriptions.allocate_ports(2, 1080, [], lambda p: True)
        self.assertEqual(got, [1080, 1082])

    def test_app_tun_egress_through_system_tun(self):
        self.assertIsNone(sm.get_setting("app_tun_vpn_clients"))
        self.write(system_tun={"enabled": True, "tun_name": "v2s-system"},
                   app_tun_vpn_clients=[{"name": "X", "interfaces": ["x-tun"]}])
        got = sm.get_setting("app_tun_vpn_clients")
        self.assertEqual(got[0]["name"], "X")
        self.assertEqual(got[-1], {"name": sm.SYSTEM_TUN_CLIENT, "processes": [], "interfaces": ["v2s-system"],
                                   "descriptions": [], "priority": 1})
        from vless2socks import app_tun
        self.assertEqual(app_tun.vpn_clients()[0].name, sm.SYSTEM_TUN_CLIENT)


class ModelTest(_Settings):
    def made(self, port=1888):
        data = cm.empty()
        cm.new_chain(data, [cm.hop("proxy", "W1")])
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)     # the direct set: both VLESS work directly
        chain, changed = cm.ensure_system_tun_chain(data, NODES, port=port, enabled=True)
        self.assertTrue(changed)
        return data, chain

    def test_create_first_with_vless_pool(self):
        data, chain = self.made()
        self.assertIs(data["chains"][0], chain)
        self.assertEqual(chain["name"], "Главный узел")
        self.assertEqual(chain["service"], "system_tun")
        self.assertEqual(chain["port"], 1888)
        h = chain["hops"][0]
        self.assertEqual(h["ref"], "P2")                       # a running VLESS proxy first
        self.assertTrue(h["auto"])
        self.assertEqual(h["sets"], [cm.direct_set(data)["id"]])  # only the set "Главный узел - прямые"
        self.assertEqual(h["pool"], ["P2", "P1"])
        self.assertTrue(cm.hop_auto(h))
        self.assertFalse(cm.is_service(chain))                 # not an On-Bridge service chain: editable
        self.assertEqual(cm.can_add(chain, "right", NODES), (True, ""))
        self.assertEqual(cm.system_tun_label(chain), "Главный узел · TUN · :1888")

    def test_not_made_when_off_or_no_vless(self):
        data = cm.empty()
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=False), (None, False))
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True, create=False),
                         (None, False))
        # on, but the direct set is empty (no probe yet / no VLESS): the set is made, the chain is not
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True), (None, True))
        self.assertEqual(cm.ensure_system_tun_chain(data, NODES[2:], port=1888, enabled=True), (None, False))
        self.assertEqual(data["chains"], [])
        self.assertEqual(cm.system_tun_problem(data, NODES), cm.NO_DIRECT)

    def test_once_port_follows_order_kept(self):
        data, chain = self.made()
        again, changed = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        self.assertIs(again, chain)
        self.assertFalse(changed)
        data["chains"].reverse()                               # someone put it last
        _c, changed = cm.ensure_system_tun_chain(data, NODES, port=2999, enabled=False, create=False)
        self.assertTrue(changed)
        self.assertIs(data["chains"][0], chain)
        self.assertEqual(chain["port"], 2999)
        self.assertEqual(len([c for c in data["chains"] if cm.is_system_tun(c)]), 1)

    def test_normalize_first_one_and_port(self):
        data, chain = self.made()
        other = data["chains"][1]
        other["port"] = 1888                                   # another chain on the main node's port
        dup = dict(chain, id="chain-9")                        # a twin: only the first stays the main node
        data["chains"] = [other, dup, chain]
        n = cm.normalize(data)
        mains = [c for c in n["chains"] if cm.is_system_tun(c)]
        self.assertEqual(len(mains), 1)
        self.assertEqual(n["chains"][0]["id"], "chain-9")
        self.assertEqual(n["chains"][0]["port"], 1888)          # outside CHAIN_PORTS: kept
        self.assertEqual(next(c for c in n["chains"] if c["id"] == other["id"])["port"], 0)

    def test_cannot_remove(self):
        data, chain = self.made()
        self.assertFalse(cm.remove_chain(data, chain["id"]))
        self.assertIs(cm.system_tun_chain(data), chain)
        self.assertTrue(cm.remove_chain(data, data["chains"][1]["id"]))

    def test_needed_warm_whatever_the_option(self):
        """17.11.2026: the main node is kept up (its units pick / probe bridges) also while the option is off -
        "off" = no TUN only; the switch-on then needs no start / restart of the chain."""
        data, chain = self.made()
        chain["auto"] = False
        self.assertIn(chain["id"], cm.needed(data, None))
        self.write(system_tun={"enabled": True})
        self.assertIn(chain["id"], cm.needed(data, None))
        chain["auto"] = True
        self.write(system_tun={"enabled": False})
        self.assertIn(chain["id"], cm.needed(data, None))

    def test_allocate_port(self):
        data, chain = self.made(port=1901)
        self.write(system_tun={"enabled": True, "port": 1901})
        other = data["chains"][1]
        self.assertEqual(cm.allocate_port(data, chain["id"], [], lambda p: True), 1901)
        self.assertEqual(cm.allocate_port(data, other["id"], [], lambda p: True), 1900)
        other["port"] = 0
        data["chains"].append({"id": "chain-5", "port": 1900, "hops": []})
        self.assertEqual(cm.allocate_port(data, other["id"], [], lambda p: True), 1902)   # 1901 is reserved
        with self.assertRaisesRegex(RuntimeError, "главного узла"):
            cm.allocate_port(data, chain["id"], [1901], lambda p: True)
        self.write(system_tun={"port": 2000})
        other["bridge_port"] = 0
        self.assertEqual(cm.allocate_bridge_port(data, other["id"], lambda p: True), 2001)

    def test_direct_sids(self):
        data, chain = self.made()
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P2", "P1"])
        chain["hops"].append({"kind": "proxy", "ref": "S1", "socket": True})
        chain["hops"].append({"kind": "proxy", "ref": "W1"})
        # what the main node rides now first (hop 1, the socket hop), then the candidates of hop 1
        self.assertEqual(cm.system_tun_direct_sids(data, NODES), ["P2", "S1", "P1"])
        self.assertEqual(cm.system_tun_current_sids(data), ["P2", "S1"])
        self.assertEqual(cm.system_tun_direct_sids(cm.empty(), NODES), [])

    def test_leakguard_state(self):
        data, chain = self.made()
        servers = {"P1": ("kz1.example", 443), "P2": ("1.2.3.4", 8443)}
        st = cm.leakguard_state(data, {"enabled": True, "port": 1888, "tun_name": "v2s-system"}, servers,
                                xray="C:\\x\\xray.exe", resolve=lambda h: ["5.6.7.8", "5.6.7.8"], nodes=NODES)
        self.assertEqual(st["version"], 1)
        self.assertTrue(st["enabled"])
        self.assertEqual(st["chain"], chain["id"])
        self.assertEqual(st["current"], {"sid": "P2", "host": "1.2.3.4", "port": 8443, "ips": ["5.6.7.8"]})
        self.assertEqual([p["sid"] for p in st["pool"]], ["P2", "P1"])
        self.assertEqual(st["xray"], "C:\\x\\xray.exe")
        self.assertEqual(cm._resolve_a("1.2.3.4"), ["1.2.3.4"])
        off = cm.leakguard_state(cm.empty(), {"enabled": True, "port": 1888, "tun_name": "t"}, {})
        self.assertFalse(off["enabled"])
        self.assertIsNone(off["current"])
        json.dumps(st)


class BindingTest(unittest.TestCase):
    VLESS = "vless://11111111-2222-3333-4444-555555555555@ger2.example:443?type=tcp&security=tls&sni=ger2.example#t"

    def build(self, cfg):
        from vless2socks.config import load_config
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(cfg, f)
        try:
            return cb.build_xray_config(load_config(f.name))
        finally:
            Path(f.name).unlink()

    def test_modes(self):
        self.assertEqual(cb.system_tun_mode({}, enabled=False, direct=False), cb.SYSTEM_TUN_OFF)
        self.assertEqual(cb.system_tun_mode({}, enabled=True, direct=False), cb.SYSTEM_TUN_TUNNEL)
        self.assertEqual(cb.system_tun_mode({"sendThrough": "auto"}, enabled=True, direct=True), cb.SYSTEM_TUN_DIRECT)
        self.assertEqual(cb.system_tun_mode({"sendThrough": "10.0.0.5"}, enabled=True, direct=False),
                         cb.SYSTEM_TUN_EXPLICIT)
        self.assertEqual(cb.effective_send_through(None), "auto")
        self.assertEqual(cb.effective_send_through(cb.SYSTEM_TUN_OFF), "auto")
        self.assertEqual(cb.effective_send_through(cb.SYSTEM_TUN_DIRECT), "direct")
        self.assertEqual(cb.effective_send_through(cb.SYSTEM_TUN_TUNNEL), "none")

    def test_config_send_through(self):
        base = {"url": self.VLESS, "listen": "127.0.0.1:1080"}
        with mock.patch.object(cb, "get_physical_gateway_ip", return_value="192.168.1.10"):
            off = dict(base)
            self.assertEqual(cb.apply_system_tun(off, enabled=False, direct=False), cb.SYSTEM_TUN_OFF)
            self.assertEqual(self.build(off)["outbounds"][0].get("sendThrough"), "192.168.1.10")
            tunnel = dict(base)
            cb.apply_system_tun(tunnel, enabled=True, direct=False)
            self.assertNotIn("sendThrough", self.build(tunnel)["outbounds"][0])
            direct = dict(base)
            cb.apply_system_tun(direct, enabled=True, direct=True)
            self.assertEqual(self.build(direct)["outbounds"][0].get("sendThrough"), "192.168.1.10")
            explicit = dict(base, sendThrough="10.0.0.5")
            self.assertEqual(cb.apply_system_tun(explicit, enabled=True, direct=False), cb.SYSTEM_TUN_EXPLICIT)
            self.assertEqual(self.build(explicit)["outbounds"][0].get("sendThrough"), "10.0.0.5")


class BypassTest(_Settings):
    """Addendum 16.11.2026: "Напрямую, мимо TUN" of a node / a chain, bin/xray-direct.exe, system_tun.json direct[]."""

    def data(self):
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        ch = cm.new_chain(data, [cm.hop("proxy", "S1"), cm.hop("proxy", "W1")], name="Work")
        ch["port"] = 1905
        return data, ch

    def test_chain_flag_model(self):
        data, ch = self.data()
        self.assertFalse(cm.tun_bypass(ch))
        self.assertTrue(cm.tun_bypass(cm.system_tun_chain(data)))           # the main node: always
        cm.set_tun_bypass(data, ch["id"], True)
        self.assertTrue(cm.normalize(data)["chains"][1]["tun_bypass"])
        with self.assertRaises(ValueError):
            cm.set_tun_bypass(data, cm.system_tun_chain(data)["id"], False)
        with self.assertRaises(KeyError):
            cm.set_tun_bypass(data, "chain-99", True)
        cm.set_tun_bypass(data, ch["id"], False)
        self.assertNotIn("tun_bypass", cm.normalize(data)["chains"][1])

    def test_bypass_keeps_clone_of_on_load(self):
        """A clone with "Напрямую, мимо TUN": normalize keeps both flags (an elif dropped "clone_of", 17.11.2026)."""
        data, ch = self.data()
        clone = cm.new_chain(data, [cm.hop("proxy", "S1")], name="Work copy")
        clone["clone_of"] = ch["id"]
        cm.set_tun_bypass(data, clone["id"], True)
        got = cm.find(cm.normalize(json.loads(json.dumps(data))), clone["id"])
        self.assertEqual((got.get("tun_bypass"), got.get("clone_of")), (True, ch["id"]))

    def test_plan(self):
        data, ch = self.data()
        self.assertEqual(cm.tun_direct_plan(data, NODES), {"P2": [("main", "P2")], "P1": [("main", "P1")]})
        cm.set_tun_bypass(data, ch["id"], True)
        plan = cm.tun_direct_plan(data, NODES, node_flags=["P1"])
        self.assertEqual(plan["S1"], [("chain", ch["id"])])
        self.assertEqual(plan["W1"], [("chain", ch["id"])])
        self.assertEqual(plan["P1"], [("main", "P1"), ("node", "P1")])

    def test_service_chain_bridges(self):
        nodes = NODES + [{"sid": "B1", "proto": "vless", "port": 1090, "bridge": True},
                         {"sid": "B2", "proto": "vless", "port": 1091, "bridge": True}]
        data = cm.empty()
        sc = cm.make_onbridge_chain(data, "W1", nodes)
        self.assertEqual(cm.tun_direct_plan(data, nodes), {})              # no main node, no bypass: nothing
        sc["tun_bypass"] = True
        plan = cm.tun_direct_plan(data, nodes)
        cur = sc["hops"][0]["ref"]
        # the CURRENT bridge of hop 1 + the node (17.11.2026: not every bridge of the group - those would take the
        # bridges of the other On-Bridge chains past the main node); a switch: the new bridge on the next tick
        self.assertEqual(set(plan), {cur, "W1"})
        self.assertEqual(plan[cur], [("chain", sc["id"])])
        sc["hops"][0]["ref"] = ({"B1", "B2"} - {cur}).pop()
        self.assertEqual(set(cm.tun_direct_plan(data, nodes)), {sc["hops"][0]["ref"], "W1"})

    def test_mode_with_node_flag_and_direct_xray(self):
        cfg = {"tun_bypass": True}
        self.assertEqual(cb.system_tun_mode(cfg, enabled=True, direct=False), cb.SYSTEM_TUN_DIRECT)
        self.assertEqual(cb.system_tun_mode(cfg, enabled=False, direct=False), cb.SYSTEM_TUN_OFF)   # ignored off
        got = dict(cfg)
        cb.apply_system_tun(got, enabled=True, direct=False, direct_xray="C:/b/xray-direct.exe")
        self.assertEqual((got["sendThrough"], got["xrayPath"]), ("auto", "C:/b/xray-direct.exe"))
        own = {"xrayPath": "D:/x.exe"}
        cb.apply_system_tun(own, enabled=True, direct=True, direct_xray="C:/b/xray-direct.exe")
        self.assertEqual(own["xrayPath"], "D:/x.exe")
        tun = {}
        cb.apply_system_tun(tun, enabled=True, direct=False, direct_xray="C:/b/xray-direct.exe")
        self.assertEqual(tun, {"sendThrough": "none"})
        off = {"tun_bypass": True}
        cb.apply_system_tun(off, enabled=False, direct=True, direct_xray="C:/b/xray-direct.exe")
        self.assertEqual(off, {"tun_bypass": True})
        # a change of the flag / the option changes what the node runs: a restart
        self.assertNotEqual(cb.effective_send_through(cb.SYSTEM_TUN_DIRECT), cb.effective_send_through(None))
        self.assertNotEqual(cb.effective_send_through(cb.SYSTEM_TUN_DIRECT),
                            cb.effective_send_through(cb.SYSTEM_TUN_TUNNEL))

    def test_ensure_direct_xray(self):
        d = Path(self.tmp.name)
        src = d / "xray.exe"
        src.write_bytes(b"x" * 1000)
        dst = cb.ensure_direct_xray(src)
        self.assertEqual(dst, d / cb.DIRECT_XRAY_EXE)
        self.assertEqual(dst.read_bytes(), src.read_bytes())
        self.assertEqual(cb.ensure_direct_xray(src), dst)                  # unchanged: cached
        src.write_bytes(b"y" * 1000)                                       # xray updated, same size
        import os
        os.utime(src, ns=(src.stat().st_mtime_ns + 10**9, src.stat().st_mtime_ns + 10**9))
        cb.ensure_direct_xray(src)
        self.assertEqual(dst.read_bytes(), b"y" * 1000)
        self.assertIsNone(cb.ensure_direct_xray(d / "missing.exe"))

    def test_state_direct_list(self):
        data, ch = self.data()
        cm.set_tun_bypass(data, ch["id"], True)
        nodes = [dict(n, name=f"name-{n['sid']}") for n in NODES]
        servers = {"P1": ("a.example", 443), "P2": ("b.example", 443), "S1": ("s.example", 1080),
                   "W1": ("w.example", 51820)}
        st = cm.leakguard_state(data, {"enabled": True, "port": 1888, "tun_name": "v2s-system"}, servers,
                                resolve=lambda h: ["9.9.9.9"], nodes=nodes, node_flags=["P1"],
                                direct_xray="C:/b/xray-direct.exe")
        self.assertEqual(st["direct_xray"], "C:/b/xray-direct.exe")
        rows = {(r["kind"], r["id"], r["sid"]): r for r in st["direct"]}
        self.assertEqual(set(rows), {("main", "P2", "P2"), ("main", "P1", "P1"), ("node", "P1", "P1"),
                                     ("chain", ch["id"], "S1"), ("chain", ch["id"], "W1")})
        r = rows[("chain", ch["id"], "S1")]
        self.assertEqual((r["name"], r["socket"], r["host"], r["port"], r["ips"]),
                         ("Work", 1905, "s.example", 1080, ["9.9.9.9"]))
        r = rows[("node", "P1", "P1")]
        self.assertEqual((r["name"], r["socket"]), ("name-P1", 1080))


class WatcherSyncTest(unittest.TestCase):
    def test_port_follows_setting(self):
        import chains_watcher
        data = cm.empty()
        cm.apply_direct_probe(data, {"P1": True, "P2": True}, NODES)
        chain, _ = cm.ensure_system_tun_chain(data, NODES, port=1888, enabled=True)
        saved = []
        w = chains_watcher.Watcher(host=mock.Mock(), load=lambda: data, save=lambda d: saved.append(d) or d,
                                   load_state=lambda: {}, save_state=lambda s: None, notify=lambda s: None,
                                   system_tun_port=lambda: 2555)
        w._save_data = lambda d: saved.append(d)
        w._sync_system_tun(data, NODES)
        self.assertEqual(chain["port"], 2555)
        self.assertTrue(saved)
        saved.clear()
        w._sync_system_tun(data, NODES)
        self.assertFalse(saved)
        empty = cm.empty()
        w._sync_system_tun(empty, NODES)                       # never made by the Watcher
        self.assertEqual(empty["chains"], [])


class HostTickTest(_Settings):
    """gui.VlessApp._system_tun_tick on a fake app (no Tk, no TUN: vless2socks.system_tun is a mock)."""

    URL = "vless://11111111-2222-3333-4444-555555555555@{h}:443?type=tcp&security=tls&sni={h}#t"

    def setUp(self):
        super().setUp()
        import threading
        import gui
        self.gui = gui
        self.store = {"chains": cm.empty()}
        self.mod = mock.Mock()
        self.mod.status.return_value = {"state": "stopped", "running": False, "error": ""}
        self.mod.start.return_value = True
        self.mod.wait_started.return_value = {"state": "running", "running": True, "error": ""}
        self.mod.reload.return_value = True
        self.mod.SystemTunSpec = lambda **kw: kw
        mod = self.mod
        # every method / constant of the System TUN part of the host (static methods stay static)
        attrs = {n: v for n, v in vars(gui.VlessApp).items() if "system_tun" in n.lower()}
        attrs["_system_tun_module"] = staticmethod(lambda: mod)
        attrs["_log"] = lambda self_, text: None
        attrs["_safe_log_app"] = lambda self_, text: None
        attrs["after"] = lambda self_, ms, fn=None: fn() if fn else None
        # the direct probe: no xray, no network - both VLESS "work directly"; probed a moment ago on this network
        from vless2socks import direct_probe
        self.probed = []

        def prober(nodes, timeout):
            self.probed.append([n["sid"] for n in nodes])
            return {n["sid"]: {"ok": True, "ms": 5, "error": ""} for n in nodes}
        state = Path(self.tmp.name) / "probe.json"
        direct_probe.save_state({"at": __import__("time").time(), "net": ["10.0.0.2", "10.0.0.1"], "results": {},
                                 "asked": 2, "alive": 2}, state)
        ctl = direct_probe.Controller(prober=prober, path=state, request=Path(self.tmp.name) / "probe.request",
                                      network=lambda: ("10.0.0.2", "10.0.0.1"))
        self.ctl = ctl
        attrs["_system_tun_prober"] = staticmethod(lambda: ctl)
        self.app = type("FakeApp", (), attrs)()
        cm.apply_direct_probe(self.store["chains"], {"P1": True, "P2": True},
                              [{"sid": "P1", "proto": "vless"}, {"sid": "P2", "proto": "vless"}])
        self.app.instances = [self.inst("P1", "vless", 1080, "a.example"),
                              self.inst("P2", "vless", 1081, "b.example"),
                              self.inst("S1", "socks5", 1083, "c.example", url="socks5://c.example:1080")]
        self.threads = threading
        p1 = mock.patch.object(cm, "load", lambda get=None: cm.normalize(self.store["chains"]))

        def save_merged(base, mine, prefer="theirs", get=None, set_=None):
            self.store["chains"] = cm.normalize(mine)
            return self.store["chains"]
        p2 = mock.patch.object(cm, "save_merged", save_merged)
        p3 = mock.patch.object(cm, "notify", lambda *a, **k: None)
        p4 = mock.patch.object(cm, "_resolve_a", lambda host: ["7.7.7.7"])          # no real DNS
        p5 = mock.patch.object(cb, "ensure_direct_xray", lambda src=None: Path("C:/fake/xray-direct.exe"))
        for x in (p1, p2, p3, p4, p5):
            x.start()
            self.addCleanup(x.stop)

    def inst(self, sid, proto, port, host, url=None):
        i = mock.Mock()
        i.cfg = {"sid": sid, "url": url or self.URL.format(h=host), "listen": f"127.0.0.1:{port}"}
        i.get_listen.return_value = ("127.0.0.1", str(port))
        i.running, i.is_transitioning, i._bridge_port = True, False, None
        i.get_display_name.return_value = sid
        i._system_tun_mode = None
        i._system_tun_restart_at = -1e9
        return i

    def wait(self):
        for t in list(self.threads.enumerate()):
            if t.name.startswith("system-tun"):
                t.join(5)

    def test_off_nothing_happens(self):
        self.app._system_tun_tick()
        self.wait()
        self.mod.start.assert_not_called()
        self.mod.stop.assert_not_called()
        self.assertEqual(self.store["chains"]["chains"], [])
        for i in self.app.instances:
            i.restart_async.assert_not_called()

    def test_on_makes_chain_rebinds_starts_tun_writes_state(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        self.app._system_tun_tick()
        self.wait()
        self.mod.start.assert_not_called()                 # the address of the hop 1 server is not known yet
        self.app._system_tun_tick()                        # ... runtime/system_tun.json resolved it: the TUN starts
        self.wait()
        chain = cm.system_tun_chain(self.store["chains"])
        self.assertIsNotNone(chain)
        self.assertEqual(chain["port"], 1888)
        on, direct = self.app._system_tun_direct()
        self.assertTrue(on)
        self.assertEqual(set(direct), {"P1", "P2"})
        restarted = {i.cfg["sid"] for i in self.app.instances if i.restart_async.called}
        # P2: -> xray-direct, S1: -> no binding (into the TUN); P1 - hop 1 the main node rides NOW, started with the
        # option off (auto = the physical IP, past the TUN already): kept running - the switch-on is seamless
        self.assertEqual(restarted, {"P2", "S1"})
        self.mod.start.assert_called_once()
        spec = self.mod.start.call_args[0][0]
        self.assertEqual(spec["socks_port"], 1888)
        self.assertEqual(spec["direct_programs"], [str(Path("C:/fake/xray-direct.exe"))])
        self.assertEqual(sorted(spec["direct_domains"]), ["a.example", "b.example"])
        self.assertEqual(spec["direct_hosts"], {"a.example": ["7.7.7.7"], "b.example": ["7.7.7.7"]})
        self.mod.wait_started.assert_called_once()
        state = self.mod.write_leakguard_state.call_args[0][0]
        self.assertTrue(state["enabled"])
        self.assertEqual(state["chain"], chain["id"])
        self.assertEqual({p["sid"] for p in state["pool"]}, {"P1", "P2"})
        self.assertEqual(state["direct_xray"], str(Path("C:/fake/xray-direct.exe")))
        self.assertEqual({(r["kind"], r["sid"]) for r in state["direct"]}, {("main", "P1"), ("main", "P2")})
        # a second tick: nothing new (no second restart within the gap, the TUN is not started again)
        for i in self.app.instances:
            i.restart_async.reset_mock()
        self.app._system_tun_tick()
        self.wait()
        self.mod.start.assert_called_once()
        self.assertFalse(any(i.restart_async.called for i in self.app.instances))

    def test_switch_on_keeps_running_units_of_the_main_node(self):
        """17.11.2026 (bug: the switch-on restarted every bridge the warm main node rode - all its units fell into
        killswitch, the TUN blackholed every other chain): a bridge the main node rides NOW, started with the option
        off (mode None / off = auto sendThrough = the physical IP), is NOT restarted on the switch-on, also not after
        the urgent gap; a candidate it does not ride is rebound as before."""
        import time as _t
        p1, p2, s1 = self.app.instances
        p1._system_tun_mode, p2._system_tun_mode, s1._system_tun_mode = None, cb.SYSTEM_TUN_OFF, None
        self.app._system_tun_rebind(True, frozenset({"P1", "P2"}), cb, frozenset({"P1"}))
        self.assertFalse(p1.restart_async.called)            # rides it now, already past the TUN: kept
        self.assertTrue(p2.restart_async.called)             # a candidate: -> xray-direct
        self.assertTrue(s1.restart_async.called)             # -> into the TUN
        p1._system_tun_restart_at = _t.monotonic() - 1e6
        self.app._system_tun_rebind(True, frozenset({"P1", "P2"}), cb, frozenset({"P1"}))
        self.assertFalse(p1.restart_async.called)
        # the main node left P1 (another unit / bridge now): an ordinary direct candidate - rebound after the gap
        self.app._system_tun_rebind(True, frozenset({"P1", "P2"}), cb, frozenset())
        self.assertTrue(p1.restart_async.called)

    def test_rebind_main_hop1_switch_skips_the_gap(self):
        """17.11.2026: a node the main node rides now (system_tun_current_sids) that must go direct is rebound after
        SYSTEM_TUN_URGENT_GAP_S, not SYSTEM_TUN_RESTART_GAP_S (through the TUN it loops into the main node); any
        other node - the usual gap."""
        import time as _t
        p1, p2, s1 = self.app.instances
        for i in (p1, p2, s1):
            i._system_tun_mode = cb.SYSTEM_TUN_TUNNEL
            i._system_tun_restart_at = _t.monotonic() - self.app.SYSTEM_TUN_URGENT_GAP_S - 1   # restarted 9 s ago
        self.app._system_tun_rebind(True, frozenset({"P1", "P2"}), cb, frozenset({"P1"}))
        self.assertTrue(p1.restart_async.called)            # hop 1 of the main node now: at once
        self.assertFalse(p2.restart_async.called)           # a candidate: waits for the usual gap
        self.assertFalse(s1.restart_async.called)           # stays in the TUN
        p1.restart_async.reset_mock()
        self.app._system_tun_rebind(True, frozenset({"P1", "P2"}), cb, frozenset({"P1"}))
        self.assertFalse(p1.restart_async.called)           # a restart on its way is not repeated

    def test_switch_off_stops_tun(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        for _ in range(2):                                 # the second tick starts the TUN (the addresses came)
            self.app._system_tun_tick()
            self.wait()
        self.mod.start.assert_called_once()
        self.write(system_tun={"enabled": False, "port": 1888})
        self.app._system_tun_tick()
        self.wait()
        self.mod.stop.assert_called()
        self.assertIsNotNone(cm.system_tun_chain(self.store["chains"]))     # kept when off

    def test_node_flag_restart(self):
        self.write(system_tun={"enabled": True, "port": 1888})
        s1 = self.app.instances[2]
        s1._system_tun_mode = cb.SYSTEM_TUN_TUNNEL
        for i in self.app.instances[:2]:
            i._system_tun_mode = cb.SYSTEM_TUN_DIRECT
        self.app._system_tun_tick()
        self.wait()
        s1.restart_async.assert_not_called()
        s1.cfg["tun_bypass"] = True
        self.app._system_tun_tick()
        s1.restart_async.assert_called_once()


class HostTunLimitTest(HostTickTest):
    """The TUN supervisor of the host: the limit of start attempts (each one = a UAC prompt), the addresses of the
    direct servers for the "hosts" of the config, the wait for them before the first start, reload of a running
    TUN. The clock is a list cell - no sleeping."""

    test_off_nothing_happens = None
    test_on_makes_chain_rebinds_starts_tun_writes_state = None
    test_switch_off_stops_tun = None
    test_node_flag_restart = None

    STOPPED = {"state": "stopped", "running": False, "error": "UAC отклонён"}
    RUNNING = {"state": "running", "running": True, "error": ""}

    def setUp(self):
        super().setUp()
        self.clock = [1000.0]
        self.logs = []
        cls = type(self.app)
        cls._system_tun_now = staticmethod(lambda: self.clock[0])
        cls._safe_log_app = lambda self_, text: self.logs.append(text)
        cls._log = lambda self_, text: self.logs.append(text)
        self.write(system_tun={"enabled": True, "port": 1888})

    def tick(self, n=1, later=0.0):
        self.clock[0] += later
        for _ in range(n):
            self.app._system_tun_tick()
            self.wait()

    def resolve(self, ips):
        """Another DNS answer; runtime/system_tun.json is due again (its own period is not what is tested)."""
        p = mock.patch.object(cm, "_resolve_a", lambda host: list(ips))
        p.start()
        self.addCleanup(p.stop)
        self.app._system_tun_state_at = -1e9

    def fail(self):
        self.mod.start.return_value = False
        self.mod.status.return_value = dict(self.STOPPED)

    def blocked(self):
        self.fail()
        self.tick(2)
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 2)
        self.assertEqual(self.app._system_tun_start_blocked, "UAC отклонён")

    # 1. the limit of start attempts
    def test_two_failures_block_no_third_start(self):
        self.mod.wait_started.return_value = dict(self.STOPPED, error="TUN не запустился за 30 с")
        self.tick(2)                                       # start() True, the adapter never came up: a failure
        self.assertEqual((self.mod.start.call_count, self.app._system_tun_tries), (1, 1))
        self.assertEqual(self.app._system_tun_start_blocked, "")
        self.tick(3)                                       # within SYSTEM_TUN_RETRY_S: no start
        self.assertEqual(self.mod.start.call_count, 1)
        self.fail()                                        # start() False: a failure too
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 2)
        self.assertEqual(self.app._system_tun_start_blocked, "UAC отклонён")
        for _ in range(4):
            self.tick(2, later=61)
        self.assertEqual(self.mod.start.call_count, 2)     # no third start, no third UAC prompt
        self.assertEqual(len([x for x in self.logs if "больше не запускается" in x]), 1)
        self.assertEqual(len([x for x in self.logs if "попытка 1 из 2" in x]), 1)
        self.mod.stop.assert_not_called()

    def test_block_dropped_by_new_setting(self):
        self.blocked()
        self.write(system_tun={"enabled": True, "port": 1999})
        self.tick()
        self.assertEqual(self.mod.start.call_count, 3)
        self.assertEqual(self.mod.start.call_args[0][0]["socks_port"], 1999)
        self.assertEqual((self.app._system_tun_tries, self.app._system_tun_start_blocked), (1, ""))

    def test_block_dropped_by_another_adapter_name_and_by_off_on(self):
        self.blocked()
        self.write(system_tun={"enabled": True, "port": 1888, "tun_name": "v2s-other"})
        self.tick()
        self.assertEqual(self.mod.start.call_count, 3)
        self.tick(later=61)
        self.assertEqual(self.mod.start.call_count, 4)
        self.assertTrue(self.app._system_tun_start_blocked)
        self.write(system_tun={"enabled": False, "port": 1888, "tun_name": "v2s-other"})
        self.tick()
        self.assertEqual(self.app._system_tun_start_blocked, "")
        self.write(system_tun={"enabled": True, "port": 1888, "tun_name": "v2s-other"})
        self.tick(2)
        self.assertEqual(self.mod.start.call_count, 5)

    def test_block_dropped_by_retry(self):
        self.blocked()
        self.tick(2, later=61)
        self.assertEqual(self.mod.start.call_count, 2)
        self.assertTrue(self.app.system_tun_retry())
        self.assertEqual((self.app._system_tun_tries, self.app._system_tun_start_blocked), (0, ""))
        self.tick()                                        # at once, not after SYSTEM_TUN_RETRY_S
        self.assertEqual(self.mod.start.call_count, 3)
        self.write(system_tun={"enabled": False, "port": 1888})
        self.assertFalse(self.app.system_tun_retry())

    def test_running_drops_count_and_block(self):
        self.fail()
        self.tick(2)
        self.assertEqual(self.app._system_tun_tries, 1)
        self.mod.start.return_value = True                 # the second start works
        self.tick(later=61)
        self.assertEqual((self.mod.start.call_count, self.app._system_tun_tries), (2, 0))
        self.fail()                                        # ... the TUN went down later: two attempts again
        self.tick(later=61)
        self.assertEqual((self.mod.start.call_count, self.app._system_tun_tries), (3, 1))
        self.tick(later=61)
        self.assertTrue(self.app._system_tun_start_blocked)
        self.mod.status.return_value = dict(self.RUNNING)  # blocked, but the TUN is seen running (a late UAC "yes")
        self.tick(later=61)
        self.assertEqual((self.app._system_tun_tries, self.app._system_tun_start_blocked), (0, ""))
        self.assertEqual(self.mod.start.call_count, 4)

    def test_start_of_an_older_setting_is_not_counted(self):
        import threading
        go, entered = threading.Event(), threading.Event()

        def start(spec):
            entered.set()
            go.wait(5)
            return False
        self.mod.start.side_effect = start
        self.mod.status.return_value = dict(self.STOPPED)
        self.tick()
        self.app._system_tun_tick()                        # the start hangs in its thread (the UAC prompt is open)
        self.assertTrue(entered.wait(5))
        self.app.system_tun_retry()                        # a new run of attempts meanwhile
        go.set()
        self.wait()
        self.assertEqual((self.app._system_tun_tries, self.app._system_tun_start_blocked), (0, ""))

    # 2. the addresses of the direct servers
    def test_addresses_kept_when_the_answer_is_empty(self):
        self.tick(2)
        first = self.app._system_tun_ips
        self.assertEqual(first, {"a.example": ["7.7.7.7"], "b.example": ["7.7.7.7"]})
        self.resolve([])                                   # DNS is down: nothing is lost
        self.tick()
        self.assertEqual(self.app._system_tun_ips, {"a.example": ["7.7.7.7"], "b.example": ["7.7.7.7"]})
        self.resolve(["8.8.4.4", "bad", "::1"])            # a new answer replaces, a new dict every time
        self.tick()
        self.assertEqual(self.app._system_tun_ips, {"a.example": ["8.8.4.4"], "b.example": ["8.8.4.4"]})
        self.assertIsNot(self.app._system_tun_ips, first)
        self.assertEqual(first, {"a.example": ["7.7.7.7"], "b.example": ["7.7.7.7"]})
        self.app._system_tun_take_ips({"pool": [{"host": "A.Example.", "ips": []}], "current": None,
                                       "probe": [{"host": "c.example", "ips": ["1.1.1.2"]}, "junk"]})
        self.assertEqual(self.app._system_tun_ips, {"a.example": ["8.8.4.4"], "b.example": ["8.8.4.4"],
                                                    "c.example": ["1.1.1.2"]})

    def test_ip_named_servers_are_left_out(self):
        self.app.instances[1].cfg["url"] = self.URL.format(h="9.9.9.9")
        p = mock.patch.object(cm, "_resolve_a", lambda host: [host] if host[0].isdigit() else ["7.7.7.7"])
        p.start()
        self.addCleanup(p.stop)
        self.tick(2)
        self.assertEqual(self.app._system_tun_ips, {"a.example": ["7.7.7.7"]})
        spec = self.mod.start.call_args[0][0]
        self.assertEqual(spec["direct_hosts"], {"a.example": ["7.7.7.7"]})
        self.assertEqual(sorted(spec["direct_domains"]), ["9.9.9.9", "a.example"])

    def test_old_module_without_direct_hosts(self):
        def old_spec(socks_port, tun_name="", direct_programs=(), egress="", direct_domains=()):
            return {"socks_port": socks_port, "direct_domains": list(direct_domains)}
        self.mod.SystemTunSpec = old_spec
        self.tick(2)
        self.assertEqual(sorted(self.mod.start.call_args[0][0]["direct_domains"]), ["a.example", "b.example"])

    # 3. the first start waits for the address of the hop 1 server
    def test_first_start_waits_for_addresses_at_most_20_s(self):
        self.resolve([])
        self.fail()
        self.tick(3)
        self.tick(2, later=19)
        self.mod.start.assert_not_called()
        self.mod.status.assert_not_called()
        self.assertEqual(getattr(self.app, "_system_tun_tries", 0), 0)       # waiting is not an attempt
        self.tick(later=1.5)
        self.assertEqual(self.mod.start.call_count, 1)                         # 20 s passed: started without them
        self.assertEqual(self.mod.start.call_args[0][0]["direct_hosts"], {})
        self.assertEqual(self.app._system_tun_tries, 1)                        # only the real start counts
        self.assertEqual(len([x for x in self.logs if "не получен за 20 с" in x]), 1)

    def test_no_wait_once_the_address_is_known(self):
        self.tick()
        self.mod.start.assert_not_called()
        self.tick()                                        # the clock did not move
        self.assertEqual(self.mod.start.call_count, 1)

    # 4. a new config to the running TUN
    def started(self):
        self.tick(2)
        self.mod.status.return_value = dict(self.RUNNING)
        self.assertEqual(self.mod.start.call_count, 1)
        self.tick(2)
        self.mod.reload.assert_not_called()                # nothing changed

    def test_reload_on_new_addresses_and_gaps(self):
        self.started()
        self.resolve(["8.8.4.4"])
        self.tick(2)                                       # tick 1: the new addresses; tick 2: reload
        self.assertEqual(self.mod.reload.call_count, 1)
        self.assertEqual(self.mod.reload.call_args[0][0]["direct_hosts"],
                         {"a.example": ["8.8.4.4"], "b.example": ["8.8.4.4"]})
        self.tick(3)
        self.assertEqual(self.mod.reload.call_count, 1)    # applied: not sent again
        self.resolve(["8.8.1.1"])
        self.tick(3, later=20)
        self.assertEqual(self.mod.reload.call_count, 1)    # SYSTEM_TUN_RELOAD_GAP_S
        self.tick(3, later=11)
        self.assertEqual(self.mod.reload.call_count, 2)
        self.assertEqual(self.mod.start.call_count, 1)
        self.mod.stop.assert_not_called()
        self.assertFalse(any("secret" in x.lower() for x in self.logs))

    def test_reload_on_new_server_name(self):
        self.started()
        self.app.instances[2].cfg["tun_bypass"] = True     # S1 goes directly now: its server name joins
        self.tick(2)
        self.assertEqual(self.mod.reload.call_count, 1)
        spec = self.mod.reload.call_args[0][0]
        self.assertEqual(sorted(spec["direct_domains"]), ["a.example", "b.example", "c.example"])

    def test_refused_reload_never_restarts(self):
        self.started()
        self.mod.reload.return_value = False
        self.mod.manager.return_value.error = "TUN запущен без контроллера mihomo (нужен перезапуск)"
        self.resolve(["8.8.4.4"])
        self.tick(2)
        self.assertEqual(self.mod.reload.call_count, 1)
        for _ in range(9):                                 # 9 x 31 s = 279 s: SYSTEM_TUN_RELOAD_RETRY_S not passed
            self.tick(2, later=31)
        self.assertEqual(self.mod.reload.call_count, 1)
        self.tick(2, later=31)                             # 310 s
        self.assertEqual(self.mod.reload.call_count, 2)
        self.assertEqual(self.mod.start.call_count, 1)     # False is never a restart (= UAC)
        self.mod.stop.assert_not_called()
        lines = [x for x in self.logs if "на лету не обновлён" in x]
        self.assertEqual(len(lines), 2)                    # one line per refusal
        self.assertIn("без контроллера", lines[0])
        self.mod.reload.return_value = True
        self.tick(2, later=301)
        self.assertEqual(self.mod.reload.call_count, 3)
        self.tick(3, later=301)
        self.assertEqual(self.mod.reload.call_count, 3)

    def test_no_reload_while_the_tun_is_down(self):
        self.fail()
        self.tick(2)
        self.resolve(["8.8.4.4"])
        self.tick(3)
        self.mod.reload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
